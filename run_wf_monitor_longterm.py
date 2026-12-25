"""
Walk-Forward 三参数 · 更长期滚动样本外监控
=========================================
在 run_wf_monitor.py（2016–2026 / 1 年滚动）基础上做长期扩展：

  1. 评估起点前移至 2013-01-01（START_EVAL），覆盖 2013–2026 共 14 个年度 / 340 个调仓日；
     前 24 个调仓期为 min_periods 等权预热，另标注 2015 起「有效 ICIR 段」。
  2. 回看窗口扩展至 96 / 120 / 144 期（约 8 / 10 / 12 年），检验超长回看是否更稳。
  3. 滚动评估窗口由 242 日（1 年）扩展至 726 日（3 年）与 1210 日（5 年），
     跟踪长期超额胜率、滚动年化与滚动夏普，过滤短期参数漂移。
  4. 多年份制度块改为 2013–15 / 2016–19 / 2020–23 / 2024–26，并做前后半样本一致性检验。
  5. 在线自适应选参前移至 2016 起，检验更长周期下「事后调参」是否仍无增益。

口径与 run_wf_monitor.py 完全一致（T+1 开盘、10 日持有、双边成本、PIT 财务过滤、择时），
权重严格仅用卖出日 <= T 的已到期 IC，无前视。

运行：python3 run_wf_monitor_longterm.py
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
    START_EVAL, CFG, GROWTH_CFG, FIN_CFG, FACTOR_NAMES, WF_CFG, GROWTH_WF_CFG,
    load_panels, load_financials, financial_quality_table, cs_rank_z,
    build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, select_stocks, simulate, performance,
    growth_pool, timing_signal,
)
from run_wf_monitor import (
    cfg_key, rebalance_schedule, equal_weight_bench, nw_tstat,
    ann_from_ret, sharpe_from_ret, mdd_from_nav, weight_diag,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'wf_monitor_longterm')
BASE_MAIN = {'window': 36, 'max_weight': 0.25, 'shrink': 0.0}
BASE_GROWTH = {'window': 36, 'max_weight': 0.15, 'shrink': 0.0}

WINDOWS = [12, 24, 36, 48, 60, 72, 96, 120, 144]
CAPS = [0.125, 0.15, 0.20, 0.25, 0.35, 0.50, 1.00]
SHRINKS = [0.0, 0.10, 0.20, 0.30, 0.50, 0.70, 1.00]
JOINT_WINDOWS = [36, 60, 96, 120]
JOINT_CAPS = [0.15, 0.25, 0.50]
JOINT_SHRINKS = [0.0, 0.25, 0.50]

REGIMES = [
    ('R13_15', '2013-01-01', '2015-12-31'),
    ('R16_19', '2016-01-01', '2019-12-31'),
    ('R20_23', '2020-01-01', '2023-12-31'),
    ('R24_26', '2024-01-01', '2026-12-23'),
]
ROLL_WINDOWS = [242, 726, 1210]   # 1 年 / 3 年 / 5 年
YEARS = list(range(2013, 2027))


def build_configs(strat: str) -> list[dict]:
    seen, out = set(), []

    def add(w, c, s, tag):
        cfg = {'window': int(w), 'max_weight': round(float(c), 4),
               'shrink': round(float(s), 4)}
        k = cfg_key(cfg)
        if k not in seen:
            seen.add(k)
            cfg['tag'] = tag
            out.append(cfg)

    base = BASE_MAIN if strat == 'main' else BASE_GROWTH
    for w in WINDOWS:
        add(w, base['max_weight'], base['shrink'], 'scan_window')
    for c in CAPS:
        add(base['window'], c, base['shrink'], 'scan_cap')
    for s in SHRINKS:
        add(base['window'], base['max_weight'], s, 'scan_shrink')
    if strat == 'main':
        for w, c, s in itertools.product(JOINT_WINDOWS, JOINT_CAPS, JOINT_SHRINKS):
            add(w, c, s, 'joint')
    return out


def roll_stats(r: pd.Series, win: int) -> pd.Series:
    return (1.0 + r).rolling(win).apply(np.prod, raw=True) - 1.0


def roll_sharpe(r: pd.Series, win: int) -> pd.Series:
    return r.rolling(win).mean() / r.rolling(win).std().replace(0, np.nan) * np.sqrt(242.0)


def run_strategy(strat, raw, inst, dates, rebal_dates, decision_dates,
                 f, z, ic, base_wf_cfg, base_cfg, q, bench_nav, timing_ok,
                 pool_arg, t0, base):
    configs = build_configs(strat)
    base_key = cfg_key(base)
    print(f'  [{strat}] 共 {len(configs)} 组参数（基线 {base_key}）', flush=True)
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
        # 2013–2026 年度块（相对基准超额）
        for yr in YEARS:
            mask = (s['daily_ret'].index >= f'{yr}-01-01') & (s['daily_ret'].index <= f'{yr}-12-31')
            r, b = s['daily_ret'][mask], bench_r[mask]
            if len(r) >= 60:
                row[f'Y{yr}'] = ann_from_ret(r)
                row[f'EX{yr}'] = ann_from_ret(r) - ann_from_ret(b)
        # 多年份制度块
        for bname, b0, b1 in REGIMES:
            mask = (s['daily_ret'].index >= b0) & (s['daily_ret'].index <= b1)
            r, b = s['daily_ret'][mask], bench_r[mask]
            if len(r) >= 60:
                row[f'{bname}_ann'] = ann_from_ret(r)
                row[f'{bname}_sharpe'] = sharpe_from_ret(r)
                row[f'{bname}_ex'] = ann_from_ret(r) - ann_from_ret(b)
        # 前后半样本与有效 ICIR 段（2015-01-01 起）
        for bname, b0, b1 in [('H1_13_19', '2013-01-01', '2019-12-31'),
                              ('H2_20_26', '2020-01-01', '2026-12-23'),
                              ('ICIR_15_26', '2015-01-01', '2026-12-23')]:
            mask = (s['daily_ret'].index >= b0) & (s['daily_ret'].index <= b1)
            r, b = s['daily_ret'][mask], bench_r[mask]
            if len(r) >= 60:
                row[f'{bname}_ann'] = ann_from_ret(r)
                row[f'{bname}_sharpe'] = sharpe_from_ret(r)
                row[f'{bname}_ex'] = ann_from_ret(r) - ann_from_ret(b)
        exs = [row[f'EX{yr}'] for yr in YEARS if f'EX{yr}' in row]
        row['year_win_vs_bench'] = float(np.mean([e > 0 for e in exs])) if exs else float('nan')
        row['year_ex_median'] = float(np.median(exs)) if exs else float('nan')
        rows.append(row)
        daily[cfg_key(c)] = s['daily_ret']
        if i % 10 == 0 or i == len(configs):
            print(f'    [{strat}] {i}/{len(configs)} {cfg_key(c)} 年化 {p["annual_return"]:.2%} '
                  f'夏普 {p["sharpe"]:.2f}  用时 {time.time()-t0:.0f}s', flush=True)

    df = pd.DataFrame(rows)
    base_r = daily[base_key]
    bench_r = bench_nav.pct_change().dropna()
    diag = []
    for k, r in daily.items():
        item = {'strategy': strat, 'key': k}
        for win in ROLL_WINDOWS:
            tag = {242: 'r1y', 726: 'r3y', 1210: 'r5y'}[win]
            roll, rb, rbench = roll_stats(r, win), roll_stats(base_r, win), roll_stats(bench_r, win)
            both = roll.dropna().index.intersection(rb.dropna().index)
            both_b = roll.dropna().index.intersection(rbench.dropna().index)
            item[f'{tag}_win_vs_base'] = float((roll.loc[both] > rb.loc[both]).mean()) if len(both) else float('nan')
            item[f'{tag}_win_vs_bench'] = float((roll.loc[both_b] > rbench.loc[both_b]).mean()) if len(both_b) else float('nan')
            item[f'{tag}_median'] = float(roll.median()) if len(roll.dropna()) else float('nan')
            item[f'{tag}_min'] = float(roll.min()) if len(roll.dropna()) else float('nan')
            sh = roll_sharpe(r, win)
            item[f'{tag}_sharpe_median'] = float(sh.median()) if len(sh.dropna()) else float('nan')
        mu, t = nw_tstat(r.reindex(base_r.index).fillna(0.0), base_r, lag=base_cfg['hold'])
        item['daily_diff_bp'] = mu * 1e4
        item['t_nw10'] = t
        diag.append(item)
    ddf = pd.DataFrame(diag)
    ddf.to_csv(os.path.join(OUT_DIR, f'{strat}_rolling_diag.csv'), index=False)
    df = df.merge(ddf, on=['strategy', 'key'], how='left')
    df.to_csv(os.path.join(OUT_DIR, f'{strat}_configs.csv'), index=False)

    # 在线自适应选参（2016 起，每年初用过去 3 年已实现日收益挑夏普最高）
    adapt_ret = pd.Series(dtype=np.float64)
    chosen = {}
    for yr in range(2016, 2027):
        hist_end = f'{yr-1}-12-31'
        best_sh, best_k = -1e9, base_key
        for k, r in daily.items():
            hist = r[(r.index >= f'{yr-4}-01-01') & (r.index <= hist_end)]
            sh = sharpe_from_ret(hist)
            if np.isfinite(sh) and sh > best_sh:
                best_sh, best_k = sh, k
        chosen[str(yr)] = best_k
        adapt_ret = pd.concat([adapt_ret, r[(r.index >= f'{yr}-01-01') & (r.index <= f'{yr}-12-31')]])
    adapt_ann, adapt_sh = ann_from_ret(adapt_ret), sharpe_from_ret(adapt_ret)
    adapt_t = nw_tstat(adapt_ret.reindex(base_r.index).fillna(0.0), base_r,
                       lag=base_cfg['hold'])[1]

    keep = [base_key, 'W12_C0.250_S0.00' if strat == 'main' else 'W12_C0.150_S0.00',
            'W24_C0.250_S0.00' if strat == 'main' else 'W24_C0.150_S0.00',
            'W60_C0.250_S0.00' if strat == 'main' else 'W60_C0.150_S0.00',
            'W96_C0.250_S0.00' if strat == 'main' else 'W96_C0.150_S0.00',
            'W120_C0.250_S0.00' if strat == 'main' else 'W120_C0.150_S0.00',
            'W144_C0.250_S0.00' if strat == 'main' else 'W144_C0.150_S0.00',
            f'W36_C{base["max_weight"]:.3f}_S0.30',
            f'W36_C{base["max_weight"]:.3f}_S0.50',
            f'W36_C{base["max_weight"]:.3f}_S1.00']
    keep = [k for k in dict.fromkeys(keep) if k in daily]
    nav_out = pd.DataFrame({k: (1.0 + daily[k]).cumprod() for k in keep})
    nav_out['bench'] = bench_nav
    nav_out['adaptive'] = (1.0 + adapt_ret).cumprod()
    nav_out.to_csv(os.path.join(OUT_DIR, f'{strat}_nav.csv'), float_format='%.6f')

    roll_cols = [k for k in keep if k != 'adaptive']
    roll_df = pd.DataFrame({k: roll_stats(daily[k], 726) for k in roll_cols})
    roll_df = roll_df.iloc[::20].dropna(how='all')
    roll_df.to_csv(os.path.join(OUT_DIR, f'{strat}_rolling3y.csv'), float_format='%.6f')

    print(f'  [{strat}] 自适应(2016起) 年化 {adapt_ann:.2%} 夏普 {adapt_sh:.2f} '
          f'vs 基线 NW t={adapt_t:+.2f}', flush=True)
    return {
        'configs': df.to_dict('records'),
        'adaptive': {'annual_return': adapt_ann, 'sharpe': adapt_sh,
                     't_nw10_vs_base': adapt_t, 'chosen': chosen},
        'baseline_key': base_key,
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
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日，评估起点 {START_EVAL}；'
          f'公共计算 {time.time()-t0:.1f}s', flush=True)

    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, pool=None)
    bench_g, _ = equal_weight_bench(raw, inst, GROWTH_CFG, dates, pool=pool)
    out = {
        'data_range': [str(dates[0].date()), str(last.date())],
        'eval_start': START_EVAL,
        'effective_icir_start': '2015-01-01',
        'warmup_periods': int(WF_CFG['min_periods']),
        'roll_windows_days': ROLL_WINDOWS,
        'regimes': [{'key': k, 'start': b0, 'end': b1} for k, b0, b1 in REGIMES],
        'baselines': {'main': BASE_MAIN, 'growth': BASE_GROWTH},
        'n_rebal': len(rebal_dates), 'strategies': {},
    }

    print('2/4 主策略（V3.2）长期滚动样本外监控...', flush=True)
    out['strategies']['main'] = run_strategy(
        'main', raw, inst, dates, rebal_dates, decision_dates, f, z, ic_m,
        WF_CFG, CFG, quality, bench_m,
        timing_signal(CFG['market_timing'], bench_m, CFG)[0], None, t0, BASE_MAIN)

    print('3/4 成长策略（V1.1）长期滚动样本外监控...', flush=True)
    out['strategies']['growth'] = run_strategy(
        'growth', raw, inst, dates, rebal_dates, decision_dates, f, z, ic_g,
        GROWTH_WF_CFG, GROWTH_CFG, None, bench_g,
        timing_signal(GROWTH_CFG['market_timing'], bench_g, GROWTH_CFG)[0], pool, t0, BASE_GROWTH)

    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2, default=str)
    print(f'4/4 长期监控完成，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    main()
