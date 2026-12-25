"""
S3 样本外差异 · 去掉风格成分重跑
=================================
按修正后的真实财报公告日（基础业绩报表 NOTICE_DATE）口径，主策略 S3_cash
（经营现金流/归母净利润 >= 30%，金融豁免）全样本年化 13.38% 已落后现行 S1_base 15.86%，
仅样本外 18.28% vs 16.90% 略高且不显著。本脚本把风格成分剥离后重跑，检验这一点样本外
差异是否来自风格：

1) 风格暴露诊断：S1 / S3 持仓在 规模(Size)、价值(BM)、波动(Vol)、12-1 动量(Mom)、
   流动性(20日平均换手, Liq)、申万一级 7 大行业组 上的暴露对比（样本内 / 样本外）。
2) 收益层风格归因：构建日度风格因子（MKT / SMB / HML / LVOL / MOM / LIQ / 6 个行业组超额），
   对 S1、S3 及 S3-S1 日收益作 Newey-West(10) 时间序列回归；再用样本内(IS)估计的风格 beta
   剥离风格成分，重算风格调整后收益、回撤、夏普与残差超额 NW t。
3) 选股层风格中性化重跑：逐调仓日把综合分对「行业组哑变量 + 风格暴露」做截面 OLS 取残差，
   用残差分数替换原综合分重跑 S1 / S3；分两档：
     - indsize：仅行业组 + 规模中性化
     - full   ：行业组 + 规模 + 价值 + 波动 + 12-1 动量 + 流动性 全风格中性化

指标口径与上一版财务场景报告保持一致（2012-01-04 起净值；IS = 2024-01-01 前，
OOS = 2024-01-01 起；分段年化沿用 performance()），原始 S1/S3 数值可与上一版逐项核对。

运行：python3 run_s3_style_neutral.py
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
    START_EVAL, OOS_START, CFG, FIN_CFG, FACTOR_NAMES, WF_CFG,
    load_panels, load_financials, financial_quality_table, cs_rank_z,
    build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, select_stocks, simulate,
    performance, timing_signal, board_of,
)
from src.financial_scenarios import (
    financial_quality_scenario, load_industry_group_table,
    GROUP_NAMES, GROUP_IDX,
)

OUT_DIR = os.path.join(RESULTS_DIR, 's3_style_neutral')
STYLE_NAMES = ['size', 'value', 'vol', 'mom', 'liq']
STYLE_LABELS = {
    'size': '规模 ln(市值)', 'value': '价值 ln(BM)', 'vol': '波动 20日σ',
    'mom': '动量 12-1', 'liq': '流动性 20日换手',
}
GROUP_LIST = list(GROUP_NAMES)                     # FIN, UTIL, CONS, CYC, MFG, TECH, OTHER
GROUP_NAMES_CN = [GROUP_NAMES[g] for g in GROUP_LIST] + ['未知']
INDUSTRY_FACTOR_GROUPS = GROUP_LIST[:6]            # 6 个行业组超额，综合其他为基准
STYLE_FACTORS = ['MKT', 'SMB', 'HML', 'LVOL', 'MOM', 'LIQ'] + \
                ['IND_' + GROUP_NAMES[g] for g in INDUSTRY_FACTOR_GROUPS]

VARIANTS = [
    ('raw',     '原始评分（未中性化）'),
    ('indsize', '行业组 + 市值中性化'),
    ('full',    '全风格中性化（行业+规模+价值+波动+12-1动量+流动性）'),
]
# 质量过滤：与上一版一致
Q_S1 = {'mode': 'base'}
Q_S3 = {'mode': 'unified', 'min_roe': 0.0, 'min_deduct': 0.0, 'min_cash': 0.30,
        'ignore_deduct': True, 'require_deduct_positive': False,
        'require_cash_positive': True}


def equal_weight_bench(raw, inst, cfg, dates, u_cache):
    """与 run_financial_scenarios.py 相同口径的全 A 等权基准（用于择时信号）。"""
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
    return nav, pd.Series(out, index=nav.index)


def seg_perf(nav: pd.Series, daily_ret: pd.Series, label: str) -> dict:
    """与上一版财务场景报告相同口径的全样本 / IS / OOS 指标。"""
    p = performance(nav, daily_ret, label)
    split = pd.Timestamp(OOS_START)
    for sname, sub in [('IS', nav[nav.index < split]), ('OOS', nav[nav.index >= split])]:
        q = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')
        p[f'{sname}_annual'] = q['annual_return']
        p[f'{sname}_sharpe'] = q['sharpe']
        p[f'{sname}_mdd'] = q['max_drawdown']
    return p


def nw_mean_t(d: pd.Series, lag: int = 10):
    """单序列均值（×242 年化）与 Newey-West HAC t。"""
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


def nw_spread(a: pd.Series, b: pd.Series, start=None, end=None, lag: int = 10):
    d = (a - b)
    if start is not None:
        d = d.loc[start:end]
    return nw_mean_t(d, lag)


def ols_nw(y: pd.Series, X: pd.DataFrame, lag: int = 10) -> dict:
    """OLS + Newey-West(lag) HAC 标准误；返回系数、t、R²、alpha 年化。"""
    df = pd.concat([y.rename('y'), X], axis=1).replace([np.inf, -np.inf], np.nan).dropna()
    yv = df['y'].to_numpy(dtype=np.float64)
    xv = df[df.columns[1:]].to_numpy(dtype=np.float64)
    Xd = np.column_stack([np.ones(len(xv)), xv])
    beta, *_ = np.linalg.lstsq(Xd, yv, rcond=None)
    resid = yv - Xd @ beta
    n, k = Xd.shape
    XtX_inv = np.linalg.inv(Xd.T @ Xd)
    S = (Xd * (resid ** 2)[:, None]).T @ Xd
    for l in range(1, min(lag, n - 1) + 1):
        w = 1.0 - l / (lag + 1.0)
        A = Xd[l:] * resid[l:, None]
        B = Xd[:-l] * resid[:-l, None]
        S += w * (A.T @ B + B.T @ A)
    V = XtX_inv @ S @ XtX_inv
    se = np.sqrt(np.diag(V))
    tstat = beta / se
    r2 = 1.0 - float((resid ** 2).sum()) / max(float(((yv - yv.mean()) ** 2).sum()), 1e-18)
    names = ['const'] + list(X.columns)
    return {
        'alpha_ann': float(beta[0] * 242.0), 'alpha_t': float(tstat[0]),
        'r2': r2, 'n': int(n),
        'betas': {nm: float(b) for nm, b in zip(names, beta)},
        'tstats': {nm: float(t) for nm, t in zip(names, tstat)},
    }


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/6 加载面板、复用公共因子与 Walk-Forward 权重...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    codes = raw['close'].columns
    n_codes = len(codes)
    code_pos = {c: j for j, c in enumerate(codes.astype(str))}
    inst = build_inst_info()
    fin = load_financials()

    dts_all = pd.DatetimeIndex(dates)
    rebal_dates = list(dts_all[dts_all >= pd.Timestamp(START_EVAL)][::CFG['freq']])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    dec_pos = {pd.Timestamp(d): i for i, d in enumerate(decision_dates)}
    mcap_by_date = raw['market_cap'].loc[decision_dates]

    u_cache = {}
    u_dec = {pd.Timestamp(d): universe_at(d, raw, inst, CFG, u_cache=u_cache) for d in decision_dates}
    u_arr = np.vstack([u_dec[pd.Timestamp(d)].to_numpy(dtype=bool) for d in decision_dates])
    ind_grp = load_industry_group_table(decision_dates, codes)
    ind_grp_all = load_industry_group_table(dates, codes)

    # 质量过滤表
    q1 = financial_quality_table(fin, decision_dates, FIN_CFG, codes=codes)
    q3, _ = financial_quality_scenario(fin, decision_dates, codes, mcap_by_date,
                                        cfg=Q_S3, ind_grp=ind_grp, return_diag=True)

    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_m = walk_forward_weights(ic_m, decision_dates, dates, CFG['hold'], WF_CFG)
    comp = composite_score(z, wf_m)
    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, u_cache)
    timing_ok = timing_signal(CFG['market_timing'], bench_m, CFG)[0]
    print(f'  面板 {len(dates)} 日 × {n_codes} 股，调仓日 {len(rebal_dates)}，用时 {time.time()-t0:.1f}s', flush=True)

    # ------------------------------------------------------------------
    # 风格暴露（决策日截面 rank-z，仅在当日可交易池 u_dec 内排位）
    # ------------------------------------------------------------------
    print('2/6 计算风格暴露与中性化评分...', flush=True)
    close = raw['close'].astype(np.float32)
    ret_daily = close.pct_change(fill_method=None).astype(np.float32)
    style_raw = {
        'size': np.log(raw['market_cap'].where(raw['market_cap'] > 0)),
        'value': np.log(raw['bm'].where(raw['bm'] > 0)),
        'vol': ret_daily.rolling(20).std(),
        'mom': (close.shift(20) / close.shift(120) - 1.0).astype(np.float32),
        'liq': raw['turnover_rate'].astype(np.float32).rolling(20).mean(),
    }
    exp_arr = {k: np.full((len(decision_dates), n_codes), np.nan, dtype=np.float32)
               for k in STYLE_NAMES}
    for i, d in enumerate(decision_dates):
        t = pd.Timestamp(d)
        u = u_dec[t]
        for k in STYLE_NAMES:
            s = style_raw[k].loc[t].reindex(codes)
            s = s.where(u.reindex(codes).fillna(False))
            r = s.rank(pct=True)
            exp_arr[k][i] = ((r - 0.5) * 3.4641).astype(np.float32).to_numpy()
    exp_df = {k: pd.DataFrame(exp_arr[k], index=pd.DatetimeIndex(decision_dates), columns=codes)
              for k in STYLE_NAMES}

    comp_arr = comp.reindex(index=decision_dates, columns=codes).to_numpy(dtype=np.float32)

    def neutralize(kind: str) -> pd.DataFrame:
        """逐调仓日把综合分对行业组哑变量(+规模等)做截面 OLS 取残差。"""
        out = comp_arr.copy()
        for i, d in enumerate(decision_dates):
            valid = u_arr[i] & np.isfinite(comp_arr[i])
            if int(valid.sum()) < 100:
                continue
            g = ind_grp[i]
            cols = [(g == gg).astype(np.float64) for gg in range(8)]
            extra = ['size'] if kind == 'indsize' else (STYLE_NAMES if kind == 'full' else [])
            for k in extra:
                v = exp_arr[k][i].astype(np.float64).copy()
                v[~np.isfinite(v)] = 0.0
                cols.append(v)
            X = np.column_stack(cols)[valid]
            y = comp_arr[i][valid].astype(np.float64)
            beta, *_ = np.linalg.lstsq(X, y, rcond=None)
            res = y - X @ beta
            row = comp_arr[i].copy()
            row[valid] = res.astype(np.float32)
            out[i] = row
        return pd.DataFrame(out, index=pd.DatetimeIndex(decision_dates), columns=codes)

    comp_indsize = neutralize('indsize')
    comp_full = neutralize('full')
    comp_map = {'raw': comp, 'indsize': comp_indsize, 'full': comp_full}
    print(f'  风格暴露与中性化完成，用时 {time.time()-t0:.1f}s', flush=True)

    # ------------------------------------------------------------------
    # 6 组对照回测：S1 / S3 × (raw / indsize / full)
    # ------------------------------------------------------------------
    print('3/6 重跑 风格中性化对照回测...', flush=True)
    rows, daily_rets, navs, positions_map, profiles = [], {}, {}, {}, {}
    for variant, vdesc in VARIANTS:
        comp_use = comp_map[variant]
        for strat, q in [('S1_base', q1), ('S3_cash', q3)]:
            sigs = {}
            for d in rebal_dates:
                if not bool(timing_ok.get(pd.Timestamp(d), False)):
                    continue
                cand = select_stocks(d, raw, f, z, comp_use, inst, CFG, mode='main',
                                     u_cache=u_cache, quality=q)
                if len(cand) >= CFG['min_stocks']:
                    sigs[pd.Timestamp(d)] = list(cand.index)
            s = simulate(sigs, raw, dates, CFG)
            key = f'{strat}_{variant}'
            p = seg_perf(s['nav'], s['daily_ret'], key)
            p.update({'key': key, 'variant': variant, 'variant_desc': vdesc,
                      'strategy': strat, 'n_periods': len(sigs), 'turnover': s['turnover']})
            rows.append(p)
            daily_rets[key] = s['daily_ret']
            navs[key] = s['nav']
            positions_map[key] = s['positions']
            print(f'  [{key:16s}] 全样本 {p["annual_return"]:.2%} 夏普 {p["sharpe"]:.2f} '
                  f'IS {p["IS_annual"]:.2%} OOS {p["OOS_annual"]:.2%} 期数 {len(sigs)}', flush=True)

    df_rows = pd.DataFrame(rows)
    df_rows.to_csv(os.path.join(OUT_DIR, 'scenario_rows.csv'), index=False)
    pd.DataFrame(navs).to_csv(os.path.join(OUT_DIR, 'nav_variants.csv'))
    pd.DataFrame(daily_rets).to_csv(os.path.join(OUT_DIR, 'daily_returns.csv'))

    # ------------------------------------------------------------------
    # 持仓风格暴露画像 + 行业/板块/市值分布
    # ------------------------------------------------------------------
    print('4/6 统计持仓风格暴露...', flush=True)
    tier_edges = [50e8, 200e8]

    def holdings_profile(positions):
        recs = []
        for rec in positions:
            dt = pd.Timestamp(rec['signal_date'])
            cs = list(rec['codes'])
            i = dec_pos.get(dt)
            if i is None:
                continue
            idx = [code_pos[c] for c in cs if c in code_pos]
            if not idx:
                continue
            row = {'date': dt}
            for k in STYLE_NAMES:
                vals = exp_arr[k][i, idx]
                row[k] = float(np.nanmean(vals)) if np.isfinite(vals).any() else np.nan
            gv = ind_grp[i, idx]
            for gcode in range(8):
                row[GROUP_NAMES_CN[gcode]] = float((gv == gcode).mean())
            bd = board_of(pd.Index([codes[j] for j in idx]))
            for b in ['主板', '中小板', '创业板', '科创板', '其他']:
                row['板块_' + b] = float((bd == b).mean())
            mv = raw['market_cap'].loc[dt, [codes[j] for j in idx]].to_numpy(dtype=np.float64)
            row['小盘'] = float((mv < tier_edges[0]).mean())
            row['中盘'] = float(((mv >= tier_edges[0]) & (mv < tier_edges[1])).mean())
            row['大盘'] = float((mv >= tier_edges[1]).mean())
            recs.append(row)
        return pd.DataFrame(recs)

    hold_rows, group_rows = [], []
    for key, pos in positions_map.items():
        hp = holdings_profile(pos)
        if not len(hp):
            continue
        hp['seg'] = np.where(hp['date'] < pd.Timestamp(OOS_START), 'IS', 'OOS')
        profiles[key] = hp
        aggcols = STYLE_NAMES + [c for c in hp.columns if c.startswith('板块_')] + ['小盘', '中盘', '大盘']
        for seg, sub in hp.groupby('seg'):
            rec = {'key': key, 'seg': seg, 'n_periods': int(len(sub))}
            for c in aggcols:
                rec[c] = float(sub[c].mean())
            hold_rows.append(rec)
        rec_all = {'key': key, 'seg': 'ALL', 'n_periods': int(len(hp))}
        for c in aggcols:
            rec_all[c] = float(hp[c].mean())
        hold_rows.append(rec_all)
        # 行业组暴露（7 组 + 未知）
        for seg, sub in hp.groupby('seg'):
            rec = {'key': key, 'seg': seg}
            for c in GROUP_NAMES_CN:
                rec[c] = float(sub[c].mean())
            group_rows.append(rec)
    df_hold = pd.DataFrame(hold_rows)
    df_hold.to_csv(os.path.join(OUT_DIR, 'holdings_style.csv'), index=False)
    df_group = pd.DataFrame(group_rows)
    df_group.to_csv(os.path.join(OUT_DIR, 'holdings_group_mix.csv'), index=False)

    # ------------------------------------------------------------------
    # 日度风格因子收益（仅在 u_dec 之外的全交易日构建，用于收益归因）
    # ------------------------------------------------------------------
    print('5/6 构建日度风格因子收益并做收益层归因...', flush=True)
    us = np.zeros((len(dates), n_codes), dtype=bool)
    for i, d in enumerate(dates):
        us[i] = universe_at(d, raw, inst, CFG, u_cache=u_cache).to_numpy(dtype=bool)
    ret_np = ret_daily.to_numpy()
    exp_np = {k: style_raw[k].to_numpy(dtype=np.float32) for k in STYLE_NAMES}
    N = len(dates)
    F = np.full((N, len(STYLE_FACTORS)), np.nan, dtype=np.float64)
    for i in range(1, N):
        valid = us[i - 1] & np.isfinite(ret_np[i])
        n = int(valid.sum())
        if n < 100:
            continue
        r = ret_np[i]
        mkt = float(r[valid].mean())
        F[i, 0] = mkt
        for j, k in enumerate(STYLE_NAMES):
            e = exp_np[k][i - 1]
            m = valid & np.isfinite(e)
            nm = int(m.sum())
            if nm < 100:
                continue
            ev = e[m]
            rv = r[m]
            order = np.argsort(ev, kind='mergesort')
            k20 = max(int(nm * 0.2), 1)
            k80 = min(int(nm * 0.8), nm - 1)
            lo = float(rv[order[:k20]].mean())
            hi = float(rv[order[k80:]].mean())
            if k == 'size':
                F[i, 1] = lo - hi      # SMB: 小盘 - 大盘
            elif k == 'value':
                F[i, 2] = hi - lo      # HML: 高BM - 低BM
            elif k == 'vol':
                F[i, 3] = lo - hi      # LVOL: 低波 - 高波
            elif k == 'mom':
                F[i, 4] = hi - lo      # MOM: 高动量 - 低动量
            elif k == 'liq':
                F[i, 5] = hi - lo      # LIQ: 高换手 - 低换手
        g = ind_grp_all[i - 1]
        for gi, gname in enumerate(INDUSTRY_FACTOR_GROUPS):
            gid = GROUP_IDX[gname]
            mg = valid & (g == gid)
            if int(mg.sum()) >= 30:
                F[i, 6 + gi] = float(r[mg].mean()) - mkt
    F_df = pd.DataFrame(F, index=pd.DatetimeIndex(dates), columns=STYLE_FACTORS)
    F_df.to_csv(os.path.join(OUT_DIR, 'style_factor_returns.csv'))
    F_filled = F_df.fillna(0.0)

    r_s1 = daily_rets['S1_base_raw']
    r_s3 = daily_rets['S3_cash_raw']
    r_sp = r_s3 - r_s1
    segs = {
        'full': ('2013-01-04', str(last.date())),
        'IS':   ('2013-01-04', '2023-12-29'),
        'OOS':  ('2024-01-02', str(last.date())),
    }
    reg_out = {}
    for sname, series in [('S1', r_s1), ('S3', r_s3), ('spread', r_sp)]:
        reg_out[sname] = {}
        for seg, (lo, hi) in segs.items():
            sub = series.copy()
            sub.loc[(sub.index < pd.Timestamp(lo)) | (sub.index > pd.Timestamp(hi))] = np.nan
            reg_out[sname][seg] = ols_nw(sub, F_df[STYLE_FACTORS], lag=CFG['hold'])
    # 回归结果展平保存
    reg_rows = []
    for sname in ('S1', 'S3', 'spread'):
        for seg in ('full', 'IS', 'OOS'):
            r = reg_out[sname][seg]
            for nm in ['const'] + STYLE_FACTORS:
                reg_rows.append({'series': sname, 'segment': seg, 'term': nm,
                                 'beta': r['betas'][nm], 't': r['tstats'][nm],
                                 'alpha_ann': r['alpha_ann'], 'alpha_t': r['alpha_t'],
                                 'r2': r['r2'], 'n': r['n']})
    pd.DataFrame(reg_rows).to_csv(os.path.join(OUT_DIR, 'style_regression.csv'), index=False)

    # IS 估计风格 beta → 剥离风格后的残差收益
    def beta_vec(sname):
        b = reg_out[sname]['IS']['betas']
        return np.array([b[k] for k in STYLE_FACTORS], dtype=np.float64)

    def style_component(sname):
        return pd.Series(F_filled[STYLE_FACTORS].to_numpy(dtype=np.float64) @ beta_vec(sname),
                         index=F_df.index)

    adj_series = {
        'S1': r_s1 - style_component('S1'),
        'S3': r_s3 - style_component('S3'),
        'spread': r_sp - pd.Series(F_filled[STYLE_FACTORS].to_numpy(dtype=np.float64) @ beta_vec('spread'),
                                   index=F_df.index),
    }
    style_sp_series = pd.Series(F_filled[STYLE_FACTORS].to_numpy(dtype=np.float64) @ beta_vec('spread'),
                                index=F_df.index)
    # 风格剥离后指标（沿用同一 seg_perf / nav 口径；2012 按空仓填充）
    style_adj_metrics = {}
    for sname in ('S1', 'S3', 'spread'):
        raw_s = {'S1': r_s1, 'S3': r_s3, 'spread': r_sp}[sname]
        adj_s = adj_series[sname]
        both = {}
        for tag, series in [('raw', raw_s), ('adj', adj_s)]:
            series = series.reindex(pd.DatetimeIndex(dates)).fillna(0.0)
            nav = pd.Series(np.cumprod(1.0 + series.to_numpy()), index=pd.DatetimeIndex(dates))
            both[tag] = seg_perf(nav, series, f'{sname}_{tag}')
        style_adj_metrics[sname] = both
    # 残差 spread 的 NW t（全样本 / IS / OOS）
    adj_sp = adj_series['spread'].reindex(pd.DatetimeIndex(dates)).fillna(0.0)
    zero = pd.Series(0.0, index=pd.DatetimeIndex(dates))
    resid_spread_nw = {}
    for seg, (lo, hi) in {'full': ('2013-01-04', str(last.date())),
                          'IS': ('2013-01-04', '2023-12-29'),
                          'OOS': ('2024-01-02', str(last.date()))}.items():
        mu, t = nw_spread(adj_sp, zero, start=lo, end=hi)
        resid_spread_nw[seg] = {'ann': mu, 't': t}

    # 各构造下 S3-S1 日收益差 NW t
    spread_nw = {}
    for variant, _ in VARIANTS:
        a = daily_rets[f'S3_cash_{variant}']
        b = daily_rets[f'S1_base_{variant}']
        spread_nw[variant] = {}
        for seg, (lo, hi) in {'full': ('2012-01-04', str(last.date())),
                              'IS': ('2012-01-04', '2023-12-31'),
                              'OOS': ('2024-01-01', str(last.date()))}.items():
            mu, t = nw_spread(a, b, start=lo, end=hi)
            spread_nw[variant][seg] = {'ann': mu, 't': t}

    # 保存 spread 曲线（归一化累计，用于图表）
    sp_curve = pd.DataFrame({
        'date': [str(pd.Timestamp(d).date()) for d in dates],
        'raw_spread': np.cumprod(1.0 + r_sp.reindex(pd.DatetimeIndex(dates)).fillna(0.0).to_numpy()),
        'style_explained': np.cumprod(1.0 + style_sp_series.reindex(pd.DatetimeIndex(dates)).fillna(0.0).to_numpy()),
        'adj_spread': np.cumprod(1.0 + adj_sp.to_numpy()),
    })
    sp_curve.to_csv(os.path.join(OUT_DIR, 'spread_curves.csv'), index=False)

    # ------------------------------------------------------------------
    # 汇总输出
    # ------------------------------------------------------------------
    summary = {
        'data_range': [str(dates[0].date()), str(last.date())],
        'latest_date': str(last.date()),
        'sample_def': {'full': '2012-01-04 起净值（与上一版同口径）',
                       'IS': '2024-01-01 前', 'OOS': '2024-01-01 起'},
        'style_defs': {
            'size': 'ln(总市值) 截面rank-z',
            'value': 'ln(BM) 截面rank-z',
            'vol': '20日收益率标准差 截面rank-z',
            'mom': '12-1动量 = 20日前收盘/120日前收盘 - 1',
            'liq': '20日平均换手率 截面rank-z',
            'industry': '申万一级行业按经济属性归入7组（金融/公用稳定/消费医药/周期上游/中游制造/科技TMT/综合其他）',
            'style_factors': STYLE_FACTORS,
        },
        'neutralization': {
            'indsize': '逐调仓日 综合分 ~ 8个行业组哑变量 + size(rank-z) 截面OLS残差',
            'full': '逐调仓日 综合分 ~ 8个行业组哑变量 + size + value + vol + mom + liq(rank-z) 截面OLS残差',
        },
        'variants': [{'key': v, 'desc': d} for v, d in VARIANTS],
        'scenario_rows': rows,
        'spread_nw_vs_same_variant_S1': spread_nw,
        'style_adjusted': {
            'method': 'IS(2013-01-04~2023-12-29) 估计风格 beta；adj = r - beta*F（保留alpha，对冲MKT+风格）',
            'metrics': style_adj_metrics,
            'residual_spread_nw': resid_spread_nw,
            'style_component_mean_ann': {
                s: {seg: float((style_component(s).loc[lo:hi].mean()) * 242.0)
                    for seg, (lo, hi) in segs.items()} for s in ('S1', 'S3')
            },
        },
        'holdings_style': hold_rows,
        'holdings_group_mix': group_rows,
        'style_regression': reg_out,
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)
    print(f'6/6 完成，输出 {OUT_DIR}，总用时 {time.time()-t0:.1f}s', flush=True)

    # 控制台摘要
    print('\n=== 对照回测 ===')
    for r in rows:
        print(f'{r["key"]:16s} 全样本 {r["annual_return"]:.2%} 夏普 {r["sharpe"]:.2f} '
              f'回撤 {r["max_drawdown"]:.2%} IS {r["IS_annual"]:.2%} OOS {r["OOS_annual"]:.2%} '
              f'OOS夏普 {r["OOS_sharpe"]:.2f} 期数 {int(r["n_periods"])}')
    print('\n=== S3-S1 差 (NW t) ===')
    for v, d in spread_nw.items():
        print(v, {k: (round(x['ann'] * 100, 2), round(x['t'], 2)) for k, x in d.items()})
    print('\n=== 风格调整 (IS beta) ===')
    for s in ('S1', 'S3', 'spread'):
        for tag in ('raw', 'adj'):
            m = style_adj_metrics[s][tag]
            print(f'{s:6s} {tag:3s} 全样本 {m["annual_return"]:.2%} OOS {m["OOS_annual"]:.2%} '
                  f'OOS夏普 {m["OOS_sharpe"]:.2f} 回撤 {m["max_drawdown"]:.2%}')
    print('residual spread NW:', {k: (round(x['ann'] * 100, 2), round(x['t'], 2)) for k, x in resid_spread_nw.items()})


if __name__ == '__main__':
    main()
