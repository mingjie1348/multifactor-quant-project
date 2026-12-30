"""
S3 风格剥离 · 样本外重跑（对比 S1）
====================================
上一版「S3 样本外优势 · 去掉风格成分重跑」给出三种口径，但都留有尾巴：
  - 收益层风格剥离（IS beta 对冲残差）：属于事后统计口径，不是可交易组合；
  - 评分中性化重跑（indsize / full）：只中性化「综合分」，形态硬约束保留，持仓仍残余
    低波/价值/大盘暴露（OOS：规模 0.57、价值 0.64、波动 -1.13）。
本轮把「风格剥离后的 S3」在最严格的持仓（权重）层面重跑一版，并在样本外
（2024-01-02 ~ 最新交易日）统一对比 S1：

  1) 组合层风格中性化（新增，熵平衡权重）：
     逐调仓日，在合格候选池（可交易池 ∩ 主策略硬约束 ∩ 财务质量过滤）内，以
     「等有效持仓数 = TopN」的综合分 softmax 权重 t 为基准，求与 t 的 KL 散度最小、
     且满足以下矩条件的权重 w（entropy balancing，Hainmueller 2012）：
       Σ w_i = 1，Σ w_i·z_{i,k} = 合格池等权均值（k = 规模/价值/波动/12-1 动量/流动性），
       Σ_{i∈g} w_i = 合格池内行业组 g 的占比（8 个经济属性组）。
     即：把持仓的风格与行业暴露精确配平到「合格池等权」，只保留综合分的选股倾斜。
     可行性检验：因主策略硬约束把全部候选的价值暴露锁在 z≥0（BM ≥ 市场的中位数），
     相对「全市场零暴露」在数学上不可达；因此中性化的基准取「合格池等权」，并同时报告
     中性组合相对全市场仍保留的（池子固有的）暴露水平。

  2) 对照口径（全部在样本外同口径重算）：
     raw   原始 Top10 等权
     indsize / full   上一版评分中性化重跑（读上一版 daily_returns.csv 复核）
     resid 收益层 IS-beta 对冲残差（读上一版 F / 回归 beta 复核）
     pool_eq  合格池等权（非策略基准：池子的平均收益，用于剥离「池子风格」贡献）
     neu10 / neu20 / neu30  组合层中性化，有效持仓数目标 10 / 20 / 30（敏感性）

  3) 验证：
     - 中性组合的权重与暴露（相对池 = 0；相对市场 = 池均值）、有效持仓数、最大权重；
     - 「相对市场零暴露」的可行性诊断（各风格维在池内的可达区间）；
     - 样本外逐年收益、S3−S1 日收益差的 Newey-West(10) t 检验。

运行：python3 run_s3_oos_style_neutral.py
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from src.strategy import (
    START_EVAL, OOS_START, CFG, FIN_CFG, WF_CFG, FACTOR_NAMES,
    load_panels, load_financials, financial_quality_table, cs_rank_z,
    build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, performance,
    timing_signal, board_of,
)
from src.financial_scenarios import (
    financial_quality_scenario, load_industry_group_table,
    GROUP_NAMES, GROUP_IDX,
)

OUT_DIR = os.path.join(RESULTS_DIR, 's3_oos_style_neutral')
PREV_DIR = os.path.join(RESULTS_DIR, 's3_style_neutral')
STYLE_NAMES = ['size', 'value', 'vol', 'mom', 'liq']
STYLE_LABELS = {
    'size': '规模 ln(市值)', 'value': '价值 ln(BM)', 'vol': '波动 20日σ',
    'mom': '动量 12-1', 'liq': '流动性 20日换手',
}
GROUP_NAMES_CN = [GROUP_NAMES[g] for g in GROUP_NAMES] + ['未知']
NEU_TILTS = [10, 20, 30]
ANCHOR_EPS = [0.2, 0.4]
Q_S3 = {'mode': 'unified', 'min_roe': 0.0, 'min_deduct': 0.0, 'min_cash': 0.30,
        'ignore_deduct': True, 'require_deduct_positive': False,
        'require_cash_positive': True}


# ---------------------------------------------------------------------------
# 统计工具
# ---------------------------------------------------------------------------
def nw_mean_t(d: pd.Series, lag: int = 10):
    """单序列年化均值（×242）与 Newey-West(lag) t。"""
    x = pd.Series(d).replace([np.inf, -np.inf], np.nan).dropna().to_numpy(dtype=np.float64)
    n = len(x)
    if n < 30:
        return float('nan'), float('nan')
    mu = float(x.mean())
    e = x - mu
    var = float((e * e).mean())
    for k in range(1, min(lag, n - 1) + 1):
        var += 2.0 * (1.0 - k / (lag + 1.0)) * float((e[k:] * e[:-k]).mean())
    return mu * 242.0, mu / np.sqrt(max(var, 1e-18) / n)


def seg_perf(nav: pd.Series, daily_ret: pd.Series, label: str) -> dict:
    """与上一版财务场景报告相同口径：全样本 / IS（2024 前）/ OOS（2024 起）。"""
    p = performance(nav, daily_ret, label)
    split = pd.Timestamp(OOS_START)
    for sname, sub in [('IS', nav[nav.index < split]), ('OOS', nav[nav.index >= split])]:
        q = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')
        p[f'{sname}_annual'] = q['annual_return']
        p[f'{sname}_sharpe'] = q['sharpe']
        p[f'{sname}_mdd'] = q['max_drawdown']
        p[f'{sname}_vol'] = q['annual_vol']
        p[f'{sname}_total'] = q['total_return']
        p[f'{sname}_win'] = q['win_rate']
        p[f'{sname}_calmar'] = q['calmar']
    return p


def metrics_from_ret(r: pd.Series, dates_like: pd.DatetimeIndex, label: str) -> dict:
    r = r.reindex(dates_like).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    nav = pd.Series(np.cumprod(1.0 + r.to_numpy()), index=dates_like)
    return seg_perf(nav, r, label)


def yearly_ret(r: pd.Series, years) -> dict:
    out = {}
    for y in years:
        sub = r[r.index.year == y].dropna()
        out[str(y)] = float(np.prod(1.0 + sub.to_numpy()) - 1.0) if len(sub) else float('nan')
    return out


# ---------------------------------------------------------------------------
# 数值：softmax 倾斜强度 & 熵平衡（对偶 Newton）
# ---------------------------------------------------------------------------
def neff(w) -> float:
    w = np.asarray(w, dtype=np.float64)
    return float(1.0 / np.sum(w * w))


def solve_gamma(s: np.ndarray, target_neff: float) -> float:
    """求 gamma 使 softmax(gamma*(s−max s)) 的有效持仓数 = target_neff。"""
    n = len(s)
    sd = float(np.std(s))
    if n <= target_neff or sd <= 0:
        return 0.0
    lo, hi = 0.0, 60.0 / sd
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        x = (s - s.max()) * mid
        e = np.exp(x)
        w = e / e.sum()
        if neff(w) > target_neff:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def eb_dual(X: np.ndarray, t: np.ndarray, c: np.ndarray, maxit: int = 200, tol: float = 1e-10):
    """min_w KL(w||t) s.t. X'w = c, sum(w)=1. 对偶 Newton + 回溯线搜索。
    返回 (w, iterations, max_abs_gap, ok)。"""
    logt = np.log(np.maximum(t, 1e-300))

    def fobj(lam):
        z = X @ lam + logt
        m = z.max()
        return float(m + np.log(np.exp(z - m).sum()) - lam @ c)

    lam = np.zeros(X.shape[1], dtype=np.float64)
    f0 = fobj(lam)
    it = 0
    for it in range(maxit):
        z = X @ lam + logt
        z = z - z.max()
        w = np.exp(z)
        w = w / w.sum()
        g = X.T @ w - c
        if np.max(np.abs(g)) < tol:
            return w, it, float(np.max(np.abs(g))), True
        H = (X * w[:, None]).T @ X - np.outer(X.T @ w, X.T @ w)
        try:
            step = np.linalg.solve(H + 1e-8 * np.eye(H.shape[0]), g)
        except Exception:
            step = np.linalg.lstsq(H + 1e-6 * np.eye(H.shape[0]), g, rcond=None)[0]
        alpha = 1.0
        moved = False
        for _ in range(50):
            ln = lam - alpha * step
            fn = fobj(ln)
            if np.isfinite(fn) and fn <= f0 - 1e-14:
                lam, f0 = ln, fn
                moved = True
                break
            alpha *= 0.5
        if not moved:
            break
    z = X @ lam + logt
    z = z - z.max()
    w = np.exp(z)
    w = w / w.sum()
    g = X.T @ w - c
    return w, it, float(np.max(np.abs(g))), bool(np.max(np.abs(g)) < 1e-7)


# ---------------------------------------------------------------------------
# 加权回测（与 strategy.simulate 同口径的权重版）
# ---------------------------------------------------------------------------
def simulate_w(signals: dict, raw: dict, dates, cfg: dict) -> dict:
    """signals: {date: (codes, weights)}；T 日收盘信号 → T+1 开盘买入 → 持有 hold 日 → 开盘卖出。
    权重口径为逐日再平衡到目标权重（等权时与 strategy.simulate 的 nanmean 完全一致）。"""
    open_px, close_px = raw['open'], raw['close']
    dp = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    daily = np.zeros(n, dtype=np.float64)
    recs, turns = [], []
    prev = None
    for td, (cs, w) in signals.items():
        i = dp.get(pd.Timestamp(td))
        if i is None or i + 1 + cfg['hold'] >= n or not len(cs):
            continue
        e, x = i + 1, i + 1 + cfg['hold']
        cs = list(cs)
        w = np.asarray(w, dtype=np.float64)
        op = open_px.iloc[e][cs].to_numpy(dtype=np.float64)
        cp = close_px.iloc[e][cs].to_numpy(dtype=np.float64)
        valid = np.isfinite(op) & np.isfinite(cp)
        if not valid.any():
            continue
        cs = [c for c, v in zip(cs, valid) if v]
        ww = w[valid] / w[valid].sum()
        daily[e] = float(np.sum(ww * (cp[valid] / op[valid] - 1.0 - cfg['buy_cost'])))
        for day in range(e + 1, x):
            c0 = close_px.iloc[day - 1][cs].to_numpy(dtype=np.float64)
            c1 = close_px.iloc[day][cs].to_numpy(dtype=np.float64)
            rr = c1 / c0 - 1.0
            ok = np.isfinite(rr)
            daily[day] = float(np.sum(ww[ok] * rr[ok]) / ww[ok].sum()) if ok.any() else 0.0
        c_last = close_px.iloc[x - 1][cs].to_numpy(dtype=np.float64)
        o_exit = open_px.iloc[x][cs].to_numpy(dtype=np.float64)
        rr = o_exit / c_last - 1.0 - cfg['sell_cost']
        ok = np.isfinite(rr)
        daily[x] = float(np.sum(ww[ok] * rr[ok]) / ww[ok].sum()) if ok.any() else 0.0
        cur = {c: float(v) for c, v in zip(cs, ww)}
        if prev is not None:
            keys = set(prev) | set(cur)
            turns.append(sum(abs(cur.get(k, 0.0) - prev.get(k, 0.0)) for k in keys) / 2.0)
        prev = cur
        recs.append({'signal_date': str(pd.Timestamp(td).date()), 'codes': cs, 'weights': ww.tolist()})
    nav = pd.Series(np.cumprod(1.0 + daily), index=pd.DatetimeIndex(dates))
    return {'nav': nav, 'daily_ret': pd.Series(daily, index=nav.index),
            'positions': recs, 'turnover': float(np.mean(turns)) if turns else 0.0}


def equal_weight_bench(raw, inst, cfg, dates, u_cache):
    """与上一版一致的 A 股等权基准（仅用于择时信号）。"""
    ret = raw['close'].pct_change(fill_method=None)
    out = np.zeros(len(dates), dtype=np.float64)
    cache = {}
    for i, d in enumerate(dates):
        key = i // cfg['freq']
        if key not in cache:
            cache[key] = universe_at(d, raw, inst, cfg, u_cache=u_cache)
        r = ret.loc[d, cache[key]]
        out[i] = float(r.mean()) if r.notna().any() else 0.0
    nav = pd.Series(np.cumprod(1 + out), index=pd.DatetimeIndex(dates))
    return nav


# ---------------------------------------------------------------------------
def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/6 加载面板、因子、财务质量与综合分...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    codes = raw['close'].columns
    code_arr = np.asarray(codes.astype(str), dtype=object)
    code_pos_map = {c: j for j, c in enumerate(code_arr)}
    n_codes = len(codes)
    inst = build_inst_info()
    fin = load_financials()

    dts_all = pd.DatetimeIndex(dates)
    rebal_dates = list(dts_all[dts_all >= pd.Timestamp(START_EVAL)][::CFG['freq']])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    dec_pos = {pd.Timestamp(d): i for i, d in enumerate(decision_dates)}
    ndec = len(decision_dates)
    mcap_by_date = raw['market_cap'].loc[decision_dates]

    u_cache = {}
    U = np.vstack([universe_at(pd.Timestamp(d), raw, inst, CFG, u_cache=u_cache)
                   .reindex(codes).fillna(False).to_numpy(dtype=bool) for d in decision_dates])
    ind_grp = load_industry_group_table(decision_dates, codes)          # (ndec, C) int8 0..7

    q1 = financial_quality_table(fin, decision_dates, FIN_CFG, codes=codes)
    q3, _ = financial_quality_scenario(fin, decision_dates, codes, mcap_by_date,
                                       cfg=Q_S3, ind_grp=ind_grp, return_diag=True)
    q1_mat = q1.reindex(index=pd.DatetimeIndex(decision_dates), columns=codes).fillna(False).to_numpy(dtype=bool)
    q3_mat = q3.reindex(index=pd.DatetimeIndex(decision_dates), columns=codes).fillna(False).to_numpy(dtype=bool)

    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_m = walk_forward_weights(ic_m, decision_dates, dates, CFG['hold'], WF_CFG)
    comp = composite_score(z, wf_m).reindex(index=pd.DatetimeIndex(decision_dates), columns=codes)
    bench_m = equal_weight_bench(raw, inst, CFG, dates, u_cache)
    timing_ok = timing_signal(CFG['market_timing'], bench_m, CFG)[0]
    print(f'  面板 {len(dates)} 日 × {n_codes} 股；调仓日 {len(rebal_dates)}；用时 {time.time()-t0:.1f}s', flush=True)

    # ------------------------------------------------------------------
    # 风格暴露（决策日，池内 rank-z，与原报告一致：在当日可交易池内做百分位）
    # ------------------------------------------------------------------
    print('2/6 计算风格暴露与合格候选池...', flush=True)
    close = raw['close'].astype(np.float32)
    ret_daily = close.pct_change(fill_method=None).astype(np.float32)
    style_raw = {
        'size': np.log(raw['market_cap'].where(raw['market_cap'] > 0)),
        'value': np.log(raw['bm'].where(raw['bm'] > 0)),
        'vol': ret_daily.rolling(20).std(),
        'mom': (close.shift(20) / close.shift(120) - 1.0).astype(np.float32),
        'liq': raw['turnover_rate'].astype(np.float32).rolling(20).mean(),
    }
    Zmat = {}
    for k in STYLE_NAMES:
        arr = np.full((ndec, n_codes), np.nan, dtype=np.float32)
        for i, d in enumerate(decision_dates):
            t = pd.Timestamp(d)
            s = style_raw[k].loc[t].reindex(codes)
            s = s.where(pd.Series(U[i], index=codes).astype(bool))
            rk = s.rank(pct=True)
            arr[i] = ((rk - 0.5) * 3.4641).to_numpy(dtype=np.float32)
        Zmat[k] = arr

    def hard_mask(i):
        t = pd.Timestamp(decision_dates[i])
        c = raw['close'].loc[t]
        c20 = raw['close'].shift(20).loc[t]
        ma20 = raw['ma20'].loc[t]
        ma60 = raw['ma60'].loc[t]
        hi60 = raw['hi60'].loc[t]
        vr = raw['volume'].loc[t] / raw['v_ma20'].loc[t]
        cond_trend = (c > ma60) & (ma20 > ma60)
        cond_near = c >= hi60 * CFG['near_high_ratio']
        lv = f['low_vol'].loc[t]
        lv_u = lv[U[i]]
        if CFG.get('board_rel_high_vol', CFG.get('board_rel_vol', True)):
            thr_in = lv_u.groupby(board_of(lv_u.index)).transform('median')
            thr = pd.Series(np.nan, index=codes, dtype=np.float64)
            thr.loc[thr_in.index] = thr_in.to_numpy(dtype=np.float64)
            thr = thr.fillna(float(lv_u.median()))
        else:
            thr = pd.Series(float(lv_u.median()), index=codes)
        cond_vcp = (f['vcp_squeeze'].loc[t] > 0) & (lv > thr)
        cond_no_chase = (vr < CFG['max_vol_surge']) & (c / c20 - 1 < CFG['max_ret20']) & \
                        (f['maxret20'].loc[t] > -0.085)
        hm = (cond_trend & cond_near & cond_vcp & cond_no_chase).reindex(codes).fillna(False)
        return hm.to_numpy(dtype=bool)

    hard_m = np.vstack([hard_mask(i) for i in range(ndec)])
    pool_mats = {'S1': U & hard_m & q1_mat, 'S3': U & hard_m & q3_mat}

    # 行业组占比（全市场可交易池等权）
    q_univ = np.zeros((ndec, 8))
    for i in range(ndec):
        g = ind_grp[i]
        u = U[i]
        cnt = np.array([(u & (g == k)).sum() for k in range(8)], dtype=np.float64)
        q_univ[i] = cnt / max(cnt.sum(), 1.0)

    # ------------------------------------------------------------------
    # 候选池可行性诊断：相对全市场零暴露能否达到？
    # ------------------------------------------------------------------
    feas = {'style': {}, 'industry': {}}
    active = [i for i, d in enumerate(decision_dates)
              if pd.Timestamp(d) in set(pd.Timestamp(x) for x in rebal_dates) and bool(timing_ok.get(pd.Timestamp(d), False))]
    for strat in ('S1', 'S3'):
        cnt_zero_in = {k: 0 for k in STYLE_NAMES}
        cnt_margin = {k: 0 for k in STYLE_NAMES}
        mins = {k: [] for k in STYLE_NAMES}
        maxs = {k: [] for k in STYLE_NAMES}
        n_valid = 0
        ind_all_ok = 0
        ind_miss = np.zeros(8)
        for i in active:
            idx = np.where(pool_mats[strat][i])[0]
            if len(idx) < CFG['min_stocks']:
                continue
            n_valid += 1
            for k in STYLE_NAMES:
                v = Zmat[k][i][idx]
                v = v[np.isfinite(v)]
                if not len(v):
                    continue
                lo, hi = float(v.min()), float(v.max())
                mins[k].append(lo)
                maxs[k].append(hi)
                if lo <= 1e-6 and hi >= -1e-6:
                    cnt_zero_in[k] += 1
                if lo <= -0.1 and hi >= 0.1:
                    cnt_margin[k] += 1
            g = ind_grp[i]
            q = q_univ[i]
            missing = [k for k in range(8) if q[k] >= 0.005 and not (pool_mats[strat][i] & (g == k)).any()]
            for k in missing:
                ind_miss[k] += 1
            if not missing:
                ind_all_ok += 1
        feas['style'][strat] = {
            'n_dates': n_valid,
            **{k: {'share_zero_in_range': cnt_zero_in[k] / max(n_valid, 1),
                   'share_zero_reachable_margin': cnt_margin[k] / max(n_valid, 1),
                   'median_min': float(np.median(mins[k])) if mins[k] else None,
                   'median_max': float(np.median(maxs[k])) if maxs[k] else None}
               for k in STYLE_NAMES},
        }
        feas['industry'][strat] = {
            'n_dates': n_valid,
            'share_all_universe_groups_present': ind_all_ok / max(n_valid, 1),
            'share_dates_missing_group': (ind_miss / max(n_valid, 1)).tolist(),
        }
    print('  可行性诊断完成：', {k: round(v['share_zero_reachable_margin'], 2)
                              for k, v in feas['style']['S3'].items() if isinstance(v, dict)}, flush=True)

    # ------------------------------------------------------------------
    # 生成信号：raw / pool_eq / neu{K} / anc{eps}
    # ------------------------------------------------------------------
    print(' 3/6 生成信号（原始、池等权、熵平衡中性权重）...', flush=True)
    NEU_KEYS = [f'neu{k}' for k in NEU_TILTS] + [f'anc{int(round(e * 100))}' for e in ANCHOR_EPS]
    sig = {name: {'S1': {}, 'S3': {}} for name in ['raw', 'pool_eq'] + NEU_KEYS}
    neu_diag = {strat: [] for strat in ('S1', 'S3')}

    for strat in ('S1', 'S3'):
        for i in active:
            t = pd.Timestamp(decision_dates[i])
            idx = np.where(pool_mats[strat][i])[0]
            n = len(idx)
            if n < CFG['min_stocks']:
                continue
            s = comp.loc[t].to_numpy(dtype=np.float32)[idx]
            s = np.nan_to_num(s, nan=float(np.nanmedian(s)))
            # raw: Top10 等权
            order = np.argsort(-s, kind='stable')[:CFG['max_stocks']]
            sig['raw'][strat][t] = ([codes[j] for j in idx[order]],
                                    np.full(len(order), 1.0 / len(order)))
            # pool_eq
            sig['pool_eq'][strat][t] = ([codes[j] for j in idx], np.full(n, 1.0 / n))
            # 约束矩阵：5 风格 + 池内出现的行业组哑变量；目标 = 合格池等权矩
            g = ind_grp[i]
            cols = [np.nan_to_num(Zmat[k][i][idx].astype(np.float64), nan=0.0) for k in STYLE_NAMES]
            gp = [k for k in range(8) if (g[idx] == k).any()]
            for k in gp:
                cols.append((g[idx] == k).astype(np.float64))
            X = np.column_stack(cols)
            c = X.mean(axis=0)
            # 基准权重 t：A) 全池 softmax 平滑倾斜（有效持仓数 = K）；B) 锚定 Top10 等权 + eps 池等权
            targets = []
            for K in NEU_TILTS:
                gamma = solve_gamma(s, min(K, n))
                tt = np.exp((s - s.max()) * gamma)
                tt = tt / tt.sum()
                targets.append((f'neu{K}', tt, float(gamma)))
            for eps in ANCHOR_EPS:
                tt = np.full(n, eps / n, dtype=np.float64)
                tt[order] += (1.0 - eps) / len(order)
                targets.append((f'anc{int(round(eps * 100))}', tt, float('nan')))
            for vname, tt, gamma in targets:
                w, it, res, ok = eb_dual(X, tt, c)
                if not ok:
                    w = np.full(n, 1.0 / n)
                neu_diag[strat].append({
                    'variant': vname, 'date': str(t.date()), 'n_pool': int(n),
                    'ok': bool(ok), 'iters': int(it), 'resid': float(res),
                    'gamma': gamma, 'neff_base': neff(tt), 'neff': neff(w),
                    'maxw': float(np.max(w)),
                })
                sig[vname][strat][t] = ([codes[j] for j in idx], w)

    diag_rows = []
    for strat in ('S1', 'S3'):
        d = pd.DataFrame(neu_diag[strat])
        for vname, gd in d.groupby('variant'):
            diag_rows.append({
                'variant': vname, 'strategy': strat, 'n_dates': int(len(gd)),
                'ok_rate': float(gd['ok'].mean()),
                'median_pool': float(gd['n_pool'].median()),
                'median_neff_base': float(gd['neff_base'].median()),
                'median_neff': float(gd['neff'].median()),
                'p90_neff': float(gd['neff'].quantile(0.9)),
                'median_maxw': float(gd['maxw'].median()),
                'p90_maxw': float(gd['maxw'].quantile(0.9)),
                'share_maxw_gt_15': float((gd['maxw'] > 0.15).mean()),
                'max_resid': float(gd['resid'].max()),
            })
    diag_df = pd.DataFrame(diag_rows)
    print(diag_df.round(4).to_string(index=False), flush=True)

    # ------------------------------------------------------------------
    # 回测（新构造）+ 上一版口径复核
    # ------------------------------------------------------------------
    print('4/6 回测与对照口径复核...', flush=True)
    dates_idx = pd.DatetimeIndex(dates)
    metrics, rets, navs = {}, {}, {}

    def add_variant(vkey, strat, r: pd.Series):
        col = f'{vkey}__{strat}'
        rr = r.reindex(dates_idx).replace([np.inf, -np.inf], np.nan).fillna(0.0)
        rets[col] = rr
        p = metrics_from_ret(rr, dates_idx, col)
        p['variant'] = vkey
        p['strategy'] = strat
        metrics[col] = p
        navs[col] = pd.Series(np.cumprod(1.0 + rr.to_numpy()), index=dates_idx)

    new_variants = ['raw', 'pool_eq'] + [f'neu{k}' for k in NEU_TILTS] + [f'anc{int(round(e*100))}' for e in ANCHOR_EPS]
    for vkey in new_variants:
        for strat in ('S1', 'S3'):
            s = simulate_w(sig[vkey][strat], raw, dates, CFG)
            add_variant(vkey, strat, s['daily_ret'])
            metrics[f'{vkey}__{strat}']['n_periods'] = int(len(sig[vkey][strat]))
            metrics[f'{vkey}__{strat}']['n_periods_oos'] = int(sum(1 for d in sig[vkey][strat] if d >= pd.Timestamp(OOS_START)))
            metrics[f'{vkey}__{strat}']['turnover'] = float(s['turnover'])
            if strat == 'S1':
                pass

    # 上一版结果：读 daily returns / 风格因子 / 回归 beta
    prev_err = None
    try:
        prev_daily = pd.read_csv(os.path.join(PREV_DIR, 'daily_returns.csv'), index_col=0, parse_dates=True)
        prev_F = pd.read_csv(os.path.join(PREV_DIR, 'style_factor_returns.csv'), index_col=0, parse_dates=True)
        prev_reg = pd.read_csv(os.path.join(PREV_DIR, 'style_regression.csv'))
        style_factors = ['MKT', 'SMB', 'HML', 'LVOL', 'MOM', 'LIQ'] + \
                        ['IND_' + GROUP_NAMES[g] for g in list(GROUP_NAMES)[:6]]
        F_filled = prev_F.reindex(columns=style_factors).fillna(0.0)
        # 评分中性化重跑（上一版）
        for vkey, colmap in [('indsize', {'S1': 'S1_base_indsize', 'S3': 'S3_cash_indsize'}),
                             ('full', {'S1': 'S1_base_full', 'S3': 'S3_cash_full'})]:
            for strat in ('S1', 'S3'):
                r = prev_daily[colmap[strat]].reindex(dates_idx).fillna(0.0)
                add_variant(vkey, strat, r)
        # 收益层风格剥离（IS beta 对冲残差）
        adj = {}
        for strat in ('S1', 'S3'):
            sub = prev_reg[(prev_reg['series'] == strat) & (prev_reg['segment'] == 'IS')]
            sub = sub[sub['term'].isin(style_factors)]
            beta = sub.set_index('term')['beta'].reindex(style_factors).fillna(0.0).to_numpy(dtype=np.float64)
            base = prev_daily['S1_base_raw' if strat == 'S1' else 'S3_cash_raw'].reindex(dates_idx).fillna(0.0)
            style_comp = pd.Series(F_filled[style_factors].to_numpy(dtype=np.float64) @ beta, index=F_filled.index)
            adj[strat] = (base - style_comp.reindex(dates_idx).fillna(0.0)).reindex(dates_idx).fillna(0.0)
        for strat in ('S1', 'S3'):
            col = f'resid__{strat}'
            rr = adj[strat]
            rets[col] = rr
            p = metrics_from_ret(rr, dates_idx, col)
            p['variant'] = 'resid'
            p['strategy'] = strat
            metrics[col] = p
            navs[col] = pd.Series(np.cumprod(1.0 + rr.to_numpy()), index=dates_idx)
        # 复核 raw（与上一版对比）
        for strat, col in [('S1', 'S1_base_raw'), ('S3', 'S3_cash_raw')]:
            r_prev = prev_daily[col].reindex(dates_idx).fillna(0.0)
            p_prev = metrics_from_ret(r_prev, dates_idx, f'prev_{col}')
            p_new = metrics[f'raw__{strat}']
            print(f'  [check] {strat} raw 新/旧 OOS {p_new["OOS_annual"]:.5f} / {p_prev["OOS_annual"]:.5f} ; 全样本 {p_new["annual_return"]:.5f} / {p_prev["annual_return"]:.5f}', flush=True)
    except Exception as e:  # noqa
        prev_err = repr(e)
        print('  [warn] 上一版结果读取失败：', prev_err, flush=True)

    # ------------------------------------------------------------------
    # 持仓暴露验证（按变体 × 策略 × 区间）
    # ------------------------------------------------------------------
    print('5/6 计算持仓暴露与统计检验...', flush=True)
    exp_rows, grp_rows = [], []
    for vkey in ['raw', 'pool_eq'] + [f'neu{k}' for k in NEU_TILTS] + [f'anc{int(round(e*100))}' for e in ANCHOR_EPS]:
        for strat in ('S1', 'S3'):
            recs = []
            for t, (cs, w) in sig[vkey][strat].items():
                i = dec_pos[pd.Timestamp(t)]
                pos = np.array([code_pos_map[c] for c in cs])
                ww = np.asarray(w, dtype=np.float64)
                rec = {'date': pd.Timestamp(t)}
                for k in STYLE_NAMES:
                    vals = Zmat[k][i][pos].astype(np.float64)
                    rec[k] = float(np.nansum(ww * np.nan_to_num(vals, nan=0.0)))
                gvals = ind_grp[i][pos]
                for k in range(8):
                    rec[GROUP_NAMES_CN[k]] = float(ww[gvals == k].sum())
                recs.append(rec)
            hp = pd.DataFrame(recs)
            if not len(hp):
                continue
            hp['seg'] = np.where(hp['date'] >= pd.Timestamp(OOS_START), 'OOS', 'IS')
            for seg, sub in list(hp.groupby('seg')) + [('ALL', hp)]:
                row = {'variant': vkey, 'strategy': strat, 'seg': seg, 'n_periods': int(len(sub))}
                for k in STYLE_NAMES:
                    row[k] = float(sub[k].mean())
                exp_rows.append(row)
                grow = {'variant': vkey, 'strategy': strat, 'seg': seg}
                for cname in GROUP_NAMES_CN:
                    grow[cname] = float(sub[cname].mean())
                grp_rows.append(grow)
    exp_df = pd.DataFrame(exp_rows)
    grp_df = pd.DataFrame(grp_rows)

    # 收益差 NW t
    variant_order = ['raw', 'resid', 'indsize', 'full', 'pool_eq'] + [f'neu{k}' for k in NEU_TILTS] + [f'anc{int(round(e*100))}' for e in ANCHOR_EPS]
    variant_label = {
        'raw': '原始 Top10 等权',
        'resid': '收益层风格剥离（IS beta 对冲）',
        'indsize': '评分中性化（行业+市值）',
        'full': '评分中性化（全风格）',
        'pool_eq': '合格池等权（基准，非策略）',
        **{f'neu{k}': f'组合层中性（熵平衡，有效持仓≈{k}）' for k in NEU_TILTS},
        **{f'anc{int(round(e*100))}': f'组合层中性·锚定 Top10（ε={e:.1f}）' for e in ANCHOR_EPS},
    }
    segs = {'full': ('2013-01-04', str(last.date())),
            'IS': ('2013-01-04', '2023-12-29'),
            'OOS': ('2024-01-02', str(last.date()))}
    spread_nw = {}
    for v in variant_order:
        if f'{v}__S1' not in rets:
            continue
        sp = rets[f'{v}__S3'] - rets[f'{v}__S1']
        spread_nw[v] = {}
        for seg, (lo, hi) in segs.items():
            mu, t = nw_mean_t(sp.loc[lo:hi])
            spread_nw[v][seg] = {'ann': float(mu), 't': float(t)}

    years = [2024, 2025, 2026]
    yearly = {}
    for v in variant_order:
        if f'{v}__S1' not in rets:
            continue
        yearly[v] = {}
        for strat in ('S1', 'S3'):
            r_oos = rets[f'{v}__{strat}'].loc['2024-01-02':]
            yearly[v][strat] = yearly_ret(r_oos, years)

    # OOS 净值曲线（2023-12-29 = 1；含 OOS 区间）
    base_date = dates_idx[dates_idx <= '2023-12-31'][-1]
    oos_nav = {}
    for v in variant_order:
        for strat in ('S1', 'S3'):
            col = f'{v}__{strat}'
            if col not in navs:
                continue
            nv = navs[col]
            sub = nv.loc[base_date:]
            oos_nav[col] = sub / sub.iloc[0]

    # ------------------------------------------------------------------
    # 输出
    # ------------------------------------------------------------------
    print('6/6 保存结果...', flush=True)
    rows_out = []
    for v in variant_order:
        for strat in ('S1', 'S3'):
            col = f'{v}__{strat}'
            if col not in metrics:
                continue
            p = metrics[col]
            rows_out.append({
                'variant': v, 'variant_label': variant_label[v], 'strategy': strat,
                'full_annual': p['annual_return'], 'full_vol': p['annual_vol'], 'full_sharpe': p['sharpe'],
                'full_mdd': p['max_drawdown'], 'full_calmar': p['calmar'],
                'IS_annual': p['IS_annual'], 'IS_sharpe': p['IS_sharpe'], 'IS_mdd': p['IS_mdd'],
                'OOS_annual': p['OOS_annual'], 'OOS_vol': p['OOS_vol'], 'OOS_sharpe': p['OOS_sharpe'],
                'OOS_mdd': p['OOS_mdd'], 'OOS_calmar': p['OOS_calmar'],
                'OOS_total': p['OOS_total'], 'OOS_win': p['OOS_win'],
                'n_periods': p.get('n_periods'), 'n_periods_oos': p.get('n_periods_oos'),
                'turnover': p.get('turnover'),
            })
    df_out = pd.DataFrame(rows_out)
    df_out.to_csv(os.path.join(OUT_DIR, 'variant_metrics.csv'), index=False)
    pd.DataFrame(rets).to_csv(os.path.join(OUT_DIR, 'daily_returns.csv'))
    pd.DataFrame(oos_nav).to_csv(os.path.join(OUT_DIR, 'oos_nav.csv'))
    exp_df.to_csv(os.path.join(OUT_DIR, 'exposures.csv'), index=False)
    grp_df.to_csv(os.path.join(OUT_DIR, 'industry_mix.csv'), index=False)
    diag_df.to_csv(os.path.join(OUT_DIR, 'neutral_diag.csv'), index=False)

    summary = {
        'data_range': [str(dates[0].date()), str(last.date())],
        'latest_date': str(last.date()),
        'sample_def': {'full': '2012-01-04 起（净值），首个调仓 2013-01-04',
                       'IS': '2024-01-01 前', 'OOS': '2024-01-01 起（2024-01-02 起净值）'},
        'method': {
            'neutral_weights': '熵平衡（Hainmueller 2012）：min KL(w||t) s.t. Σw=1, '
                               '风格暴露(5)=合格池等权均值, 行业组占比=合格池等权占比；'
                               't ∝ exp(γ·score)，γ 使 t 的有效持仓数 = min(K, 池规模)。',
            'tilt_targets': NEU_TILTS,
            'anchor_eps': ANCHOR_EPS,
            'anchor_desc': '基础权重 t = (1-eps)*Top10 等权 + eps*池等权，再做熵平衡配平（eps 越小越接近原 Top10 组合）',
            'style_defs': {'size': 'ln(总市值) 池内 rank-z', 'value': 'ln(BM) 池内 rank-z',
                           'vol': '20日收益率标准差 池内 rank-z',
                           'mom': '20日前收盘/120日前收盘−1 池内 rank-z',
                           'liq': '20日平均换手率 池内 rank-z'},
            'industry': '申万一级按经济属性归 7 组 + 未知组（0）',
        },
        'variant_order': variant_order,
        'variant_label': variant_label,
        'variant_metrics': rows_out,
        'spread_nw': spread_nw,
        'yearly_oos': yearly,
        'exposures': exp_rows,
        'industry_mix': grp_rows,
        'neutral_diag': diag_rows,
        'feasibility': feas,
        'prev_err': prev_err,
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)
    print(f'完成，输出 {OUT_DIR}，总用时 {time.time()-t0:.1f}s', flush=True)

    # 控制台摘要
    print('\n=== 样本外（2024-01-02 ~ %s）===' % last.date())
    for v in variant_order:
        a = df_out[(df_out['variant'] == v) & (df_out['strategy'] == 'S1')]
        b = df_out[(df_out['variant'] == v) & (df_out['strategy'] == 'S3')]
        if not len(a) or not len(b):
            continue
        a, b = a.iloc[0], b.iloc[0]
        nw = spread_nw[v]['OOS']
        print(f'{v:8s} S1 OOS {a["OOS_annual"]:.2%} sh {a["OOS_sharpe"]:.2f} mdd {a["OOS_mdd"]:.1%} | '
              f'S3 OOS {b["OOS_annual"]:.2%} sh {b["OOS_sharpe"]:.2f} mdd {b["OOS_mdd"]:.1%} | '
              f'diff {nw["ann"]:.2%} (t={nw["t"]:.2f})')
    print('\n=== 全样本 / 样本内 ===')
    for v in variant_order:
        a = df_out[(df_out['variant'] == v) & (df_out['strategy'] == 'S1')]
        b = df_out[(df_out['variant'] == v) & (df_out['strategy'] == 'S3')]
        if not len(a) or not len(b):
            continue
        a, b = a.iloc[0], b.iloc[0]
        nf, ni = spread_nw[v]['full'], spread_nw[v]['IS']
        print(f'{v:8s} full S1 {a["full_annual"]:.2%} S3 {b["full_annual"]:.2%} diff {nf["ann"]:.2%} (t={nf["t"]:.2f}) | '
              f'IS S1 {a["IS_annual"]:.2%} S3 {b["IS_annual"]:.2%} diff {ni["ann"]:.2%} (t={ni["t"]:.2f})')


if __name__ == '__main__':
    main()
