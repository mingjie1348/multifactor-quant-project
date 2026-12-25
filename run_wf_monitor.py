"""
Walk-Forward 三参数长期滚动样本外监控
=====================================
监控对象（src/strategy.py 的 walk_forward_weights）：
  1. 回看窗口 window       : 使用最近多少个「已到期」调仓期 IC 估计 ICIR
  2. 单因子上限 max_weight : water-filling 封顶（防止单因子垄断权重）
  3. 权重收缩系数 shrink   : w = (1-λ)·w_ICIR + λ·w_equal，再施加单因子上限

监控方式（区别于单次 IS/OOS 切分）：
  - 每个调仓日的权重严格仅用「卖出日 <= T」的 IC（无前视）；
  - 2016-01-01 ~ 2026-12-23 共 11 个年度滚动 OOS 块 + 5 个多年份制度块；
  - 逐日净值计算滚动 242 交易日（约 1 年）年化收益 / 夏普，跟踪参数漂移与胜率；
  - 全量记录权重集中度（有效因子数、最大权重、权重换手）与 NW(10) 稳健 t 值；
  - 另做「在线自适应选参」对照：每年初仅用过去 3 年已实现净值挑参数，检验调参是否真有增益。

主策略（全A Top10，PIT 财务过滤 + crash 择时）与成长策略（创业板/中小板 Top5，MA20 择时）同口径运行。

运行：python3 run_wf_monitor.py
"""
from __future__ import annotations

import itertools
import json
import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from src.strategy import (
    START_EVAL, CFG, GROWTH_CFG, FIN_CFG, GROWTH_FIN_CFG, FACTOR_NAMES, WF_CFG,
    GROWTH_WF_CFG, load_panels, load_financials, financial_quality_table,
    cs_rank_z, build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, select_stocks, simulate, performance,
    growth_pool, timing_signal,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'wf_monitor')
BASE = {'window': 36, 'max_weight': 0.25, 'shrink': 0.0}

WINDOWS = [12, 24, 36, 48, 60, 72]
CAPS = [0.125, 0.15, 0.20, 0.25, 0.35, 0.50, 1.00]
SHRINKS = [0.0, 0.10, 0.20, 0.30, 0.50, 0.70, 1.00]

# 联合网格（主策略）：在稳健候选区间内做 3 维正交检验
JOINT_WINDOWS = [12, 24, 36, 60]
JOINT_CAPS = [0.15, 0.25, 0.50]
JOINT_SHRINKS = [0.0, 0.25, 0.50]


def cfg_key(c: dict) -> str:
    return f"W{c['window']}_C{c['max_weight']:.3f}_S{c['shrink']:.2f}"


def rebalance_schedule(dates, start=START_EVAL, freq=10):
    d = pd.DatetimeIndex(dates)
    return list(d[d >= pd.Timestamp(start)][::freq])


def equal_weight_bench(raw, inst, cfg, dates, pool=None):
    ret = raw['close'].pct_change(fill_method=None)
    out = np.zeros(len(dates), dtype=np.float64)
    cache = {}
    for i, d in enumerate(dates):
        key = i // cfg['freq']
        if key not in cache:
            u = universe_at(d, raw, inst, cfg)
            cache[key] = u & pool if pool is not None else u
        r = ret.loc[d, cache[key]]
        out[i] = float(r.mean()) if r.notna().any() else 0.0
    nav = pd.Series(np.cumprod(1 + out), index=pd.DatetimeIndex(dates))
    return nav, pd.Series(out, index=nav.index)


def nw_tstat(a: pd.Series, b: pd.Series, lag: int = 10) -> tuple[float, float]:
    d = (a - b).to_numpy(dtype=np.float64)
    d = d[np.isfinite(d)]
    n = len(d)
    if n < 30:
        return float('nan'), float('nan')
    mu = float(d.mean())
    e = d - mu
    var = float((e * e).mean())
    for k in range(1, min(lag, n - 1) + 1):
        var += 2.0 * (1.0 - k / (lag + 1.0)) * float((e[k:] * e[:-k]).mean())
    se = np.sqrt(max(var, 1e-18) / n)
    return mu, mu / se


def ann_from_ret(r: pd.Series) -> float:
    r = r.dropna()
    if len(r) < 2:
        return float('nan')
    return float((1.0 + r).prod() ** (242.0 / len(r)) - 1.0)


def sharpe_from_ret(r: pd.Series) -> float:
    r = r.dropna()
    if len(r) < 20 or float(r.std()) <= 0:
        return float('nan')
    return float(r.mean() / r.std() * np.sqrt(242.0))


def mdd_from_nav(nav: pd.Series) -> float:
    return float((nav / nav.cummax() - 1.0).min())


def weight_diag(wf: pd.DataFrame, decision_dates) -> dict:
    w = wf.reindex(pd.DatetimeIndex(decision_dates)).fillna(1.0 / len(FACTOR_NAMES))
    arr = w.to_numpy(dtype=np.float64)
    eff = 1.0 / np.maximum((arr ** 2).sum(axis=1), 1e-12)
    l1 = np.abs(np.diff(arr, axis=0)).sum(axis=1) / 2.0
    return {
        'mean_eff_factors': float(eff.mean()),
        'min_eff_factors': float(eff.min()),
        'mean_max_weight': float(arr.max(axis=1).mean()),
        'weight_turnover': float(l1.mean()),
        'equal_weight_share': float((np.abs(arr - 1.0 / len(FACTOR_NAMES)).max(axis=1) < 1e-6).mean()),
    }


def build_configs(strat: str) -> list[dict]:
    seen, out = set(), []

    def add(w, c, s, tag):
        cfg = {'window': int(w), 'max_weight': round(float(c), 4), 'shrink': round(float(s), 4)}
        k = cfg_key(cfg)
        if k not in seen:
            seen.add(k)
            cfg['tag'] = tag
            out.append(cfg)

    for w in WINDOWS:
        add(w, BASE['max_weight'], BASE['shrink'], 'scan_window')
    for c in CAPS:
        add(BASE['window'], c, BASE['shrink'], 'scan_cap')
    for s in SHRINKS:
        add(BASE['window'], BASE['max_weight'], s, 'scan_shrink')
    if strat == 'main':
        for w, c, s in itertools.product(JOINT_WINDOWS, JOINT_CAPS, JOINT_SHRINKS):
            add(w, c, s, 'joint')
    return out


def run_strategy_monitor(strat, raw, inst, fin, dates, rebal_dates, decision_dates,
                         f, z, ic, base_wf_cfg, base_cfg, q, bench_nav, timing_ok,
                         pool_arg, t0, base_wf):
    configs = build_configs(strat)
    base_key = cfg_key(base_wf)
    print(f'  [{strat}] 共 {len(configs)} 组参数（含基线 {base_key}）', flush=True)
    rows, daily = [], {}

    for i, c in enumerate(configs, 1):
        wf = walk_forward_weights(ic, decision_dates, dates, base_cfg['hold'],
                                  {**base_wf_cfg, **c})
        comp = composite_score(z, wf)
        u_cache = {}
        sigs = {}
        for d in rebal_dates:
            if not bool(timing_ok.get(d, False)):
                continue
            cand = select_stocks(d, raw, f, z, comp, inst, base_cfg, mode='main',
                                 u_cache=u_cache, pool=pool_arg, quality=q)
            if len(cand) >= base_cfg['min_stocks']:
                sigs[d] = list(cand.index)
        s = simulate(sigs, raw, dates, base_cfg)
        p = performance(s['nav'], s['daily_ret'], f'{strat}_{cfg_key(c)}')
        bench_r = bench_nav.pct_change().reindex(s['daily_ret'].index).fillna(0.0)
        row = {
            'strategy': strat, 'tag': c['tag'], 'key': cfg_key(c),
            'window': c['window'], 'max_weight': c['max_weight'], 'shrink': c['shrink'],
            'annual_return': p['annual_return'], 'sharpe': p['sharpe'],
            'max_drawdown': p['max_drawdown'], 'turnover': s['turnover'],
            'n_periods': len(sigs),
        }
        row.update(weight_diag(wf, rebal_dates))
        # 年度块（2016-2026）
        for yr in range(2016, 2027):
            mask = (s['daily_ret'].index >= f'{yr}-01-01') & (s['daily_ret'].index <= f'{yr}-12-31')
            r = s['daily_ret'][mask]
            b = bench_r[mask]
            if len(r) >= 60:
                row[f'Y{yr}'] = ann_from_ret(r)
                row[f'EX{yr}'] = ann_from_ret(r) - ann_from_ret(b)
        # 多年份制度块
        for bname, b0, b1 in [('R16_17', '2016-01-01', '2017-12-31'),
                              ('R18_19', '2018-01-01', '2019-12-31'),
                              ('R20_21', '2020-01-01', '2021-12-31'),
                              ('R22_23', '2022-01-01', '2023-12-31'),
                              ('R24_26', '2024-01-01', '2026-12-23')]:
            mask = (s['daily_ret'].index >= b0) & (s['daily_ret'].index <= b1)
            r = s['daily_ret'][mask]
            if len(r) >= 60:
                row[f'{bname}_ann'] = ann_from_ret(r)
                row[f'{bname}_sharpe'] = sharpe_from_ret(r)
        rows.append(row)
        daily[cfg_key(c)] = s['daily_ret']
        if i % 8 == 0 or i == len(configs):
            print(f'    [{strat}] {i}/{len(configs)}  {cfg_key(c)}  '
                  f'年化 {p["annual_return"]:.2%} 夏普 {p["sharpe"]:.2f}  用时 {time.time()-t0:.0f}s',
                  flush=True)
    df = pd.DataFrame(rows)
    df.to_csv(os.path.join(OUT_DIR, f'{strat}_configs.csv'), index=False)

    # 与基线的滚动 242 日胜率 / NW(10) 稳健性
    base_r = daily[base_key]
    roll_base = (1.0 + base_r).rolling(242).apply(np.prod, raw=True) - 1.0
    bench_r = bench_nav.pct_change().dropna()
    roll_bench = (1.0 + bench_r).rolling(242).apply(np.prod, raw=True) - 1.0
    diag = []
    for k, r in daily.items():
        roll = (1.0 + r).rolling(242).apply(np.prod, raw=True) - 1.0
        both = roll.dropna().index.intersection(roll_base.dropna().index)
        win = float((roll.loc[both] > roll_base.loc[both]).mean()) if len(both) else float('nan')
        both_b = roll.dropna().index.intersection(roll_bench.dropna().index)
        win_b = float((roll.loc[both_b] > roll_bench.loc[both_b]).mean()) if len(both_b) else float('nan')
        mu, t = nw_tstat(r.reindex(base_r.index).fillna(0.0), base_r, lag=base_cfg['hold'])
        diag.append({'strategy': strat, 'key': k, 'roll12m_win_vs_base': win,
                     'roll12m_win_vs_bench': win_b, 'roll12m_median': float(roll.median()),
                     'roll12m_min': float(roll.min()), 'roll12m_std': float(roll.std()),
                     'daily_diff_bp': mu * 1e4, 't_nw10': t})
    ddf = pd.DataFrame(diag)
    ddf.to_csv(os.path.join(OUT_DIR, f'{strat}_rolling_diag.csv'), index=False)
    df = df.merge(ddf, on=['strategy', 'key'], how='left')
    df.to_csv(os.path.join(OUT_DIR, f'{strat}_configs.csv'), index=False)

    # 在线自适应选参（无前视）：每年初用过去 3 年已实现日收益挑夏普最高参数，下一年持有
    years = list(range(2018, 2027))
    adapt_ret = pd.Series(dtype=np.float64)
    chosen = {}
    for yr in years:
        hist_end = f'{yr-1}-12-31'
        cand_keys, best_sh, best_k = [], -1e9, base_key
        for k, r in daily.items():
            hist = r[(r.index >= f'{yr-4}-01-01') & (r.index <= hist_end)]
            sh = sharpe_from_ret(hist)
            if np.isfinite(sh) and sh > best_sh:
                best_sh, best_k = sh, k
        chosen[yr] = best_k
        nxt = r[(r.index >= f'{yr}-01-01') & (r.index <= f'{yr}-12-31')]
        adapt_ret = pd.concat([adapt_ret, nxt])
    adapt_ann = ann_from_ret(adapt_ret)
    adapt_sh = sharpe_from_ret(adapt_ret)
    adapt_vs_base = nw_tstat(adapt_ret.reindex(base_r.index).fillna(0.0), base_r,
                             lag=base_cfg['hold'])

    # 保存主要参数组的日收益净值（用于报告画图）
    keep = ['W12_C0.250_S0.00', 'W24_C0.250_S0.00', base_key,
            'W36_C0.150_S0.00', 'W60_C0.250_S0.00', 'W72_C0.250_S0.00',
            'W36_C0.125_S0.00', 'W36_C1.000_S0.00',
            'W36_C0.250_S0.30', 'W36_C0.250_S0.50', 'W36_C0.250_S1.00']
    keep = [k for k in keep if k in daily]
    nav_out = pd.DataFrame({k: (1.0 + daily[k]).cumprod() for k in keep})
    nav_out['bench'] = bench_nav
    nav_out['adaptive'] = (1.0 + adapt_ret).cumprod()
    nav_out.to_csv(os.path.join(OUT_DIR, f'{strat}_nav.csv'), float_format='%.6f')

    # 滚动 12M 年化（每 20 交易日采样）用于监控曲线
    roll_cols = ['W12_C0.250_S0.00', 'W24_C0.250_S0.00', base_key, 'W36_C0.150_S0.00',
                 'W60_C0.250_S0.00',
                 'W36_C0.125_S0.00', 'W36_C0.250_S0.50', 'W36_C0.250_S1.00']
    roll_cols = [k for k in roll_cols if k in daily]
    roll_df = pd.DataFrame({k: (1.0 + daily[k]).rolling(242).apply(np.prod, raw=True) - 1.0
                            for k in roll_cols})
    roll_df = roll_df.iloc[::20].dropna(how='all')
    roll_df.to_csv(os.path.join(OUT_DIR, f'{strat}_rolling12m.csv'), float_format='%.6f')

    print(f'  [{strat}] 自适应选参年化 {adapt_ann:.2%} 夏普 {adapt_sh:.2f} '
          f'vs 基线 NW t={adapt_vs_base[1]:+.2f}；年度选择 {chosen}', flush=True)
    return {
        'configs': df.to_dict('records'),
        'adaptive': {'annual_return': adapt_ann, 'sharpe': adapt_sh,
                     't_nw10_vs_base': adapt_vs_base[1], 'chosen': chosen},
        'benchmark_annual': ann_from_ret(bench_r),
    }


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/4 加载数据、计算因子与 IC 表...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    fin = load_financials()
    rebal_dates = rebalance_schedule(dates, START_EVAL, CFG['freq'])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    quality = financial_quality_table(fin, decision_dates, FIN_CFG, codes=raw['close'].columns)
    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    pool = growth_pool(raw['close'].columns)
    pool_cols = pool[pool].index
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    ic_g = factor_ic_table(f, raw, rebal_dates, GROWTH_CFG['hold'], cols=pool_cols)
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日；公共计算 {time.time()-t0:.1f}s', flush=True)

    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, pool=None)
    bench_g, _ = equal_weight_bench(raw, inst, GROWTH_CFG, dates, pool=pool)
    out = {'data_range': [str(dates[0].date()), str(last.date())],
           'baselines': {'main': BASE,
                         'growth': {'window': 36, 'max_weight': 0.15, 'shrink': 0.0}},
           'n_rebal': len(rebal_dates), 'strategies': {}}

    print('2/4 主策略（V3.2）滚动样本外监控...', flush=True)
    out['strategies']['main'] = run_strategy_monitor(
        'main', raw, inst, fin, dates, rebal_dates, decision_dates, f, z, ic_m,
        WF_CFG, CFG, quality, bench_m,
        timing_signal(CFG['market_timing'], bench_m, CFG)[0], None, t0, BASE)

    print('3/4 成长策略（V1.1）滚动样本外监控...', flush=True)
    # 成长策略现行参数为 W36 / C0.15 / S0（GROWTH_WF_CFG），以此作滚动胜率与 NW 检验基线
    g_base = {'window': 36, 'max_weight': 0.15, 'shrink': 0.0}
    out['strategies']['growth'] = run_strategy_monitor(
        'growth', raw, inst, fin, dates, rebal_dates, decision_dates, f, z, ic_g,
        GROWTH_WF_CFG, GROWTH_CFG, None, bench_g,
        timing_signal(GROWTH_CFG['market_timing'], bench_g, GROWTH_CFG)[0], pool, t0, g_base)

    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2, default=str)
    print(f'4/4 监控完成，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    main()
