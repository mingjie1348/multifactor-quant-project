"""
趋势突破因子群 V2：因子检验 + 样本内/外回测 + 选股输出
运行：python3 run_trend_breakout.py
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR, DB_PATH
from src.storage import DataStore
from src.factor_registry import FACTOR_REGISTRY
from src.trend_breakout import (
    START_EVAL, IS_END, OOS_START, FACTOR_GROUPS, FACTOR_NAMES, DEFAULT_CFG,
    load_panels, compute_factor_group, cs_rank_z, evaluate_factors,
    build_inst_info, universe_at, composite_score, select_at, simulate,
    performance, yearly_returns, excess_stats,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'trend_breakout')


def rebalance_schedule(dates, start=START_EVAL, freq=5):
    d = pd.DatetimeIndex(dates)
    sel = d[d >= pd.Timestamp(start)]
    return list(sel[::freq])


def equal_weight_benchmark(raw, inst, cfg, dates, u_cache=None):
    """全 A 等权基准：每个交易日对可交易股票池取日收益等权（无成本，买入持有近似）。"""
    ret = raw['close'].pct_change(fill_method=None)
    bench = np.zeros(len(dates), dtype=np.float64)
    # 每 5 个交易日刷新一次股票池，避免每日全量计算 instruments
    cache = {}
    for i, d in enumerate(dates):
        key = i // cfg['freq']
        if key not in cache:
            cache[key] = universe_at(d, raw, inst, cfg, u_cache=u_cache)
        u = cache[key]
        r = ret.loc[d, u]
        bench[i] = float(r.mean()) if r.notna().any() else 0.0
    nav = pd.Series(np.cumprod(1 + bench), index=pd.DatetimeIndex(dates))
    return nav, pd.Series(bench, index=nav.index)


def baseline_old_factors(raw, inst, cfg, rebal_dates, dates, u_cache=None):
    """旧 7 因子等权组合（同口径回测，作为对照组）。"""
    store = DataStore(DB_PATH)
    names = [m['name'] for m in FACTOR_REGISTRY]
    try:
        fac = store.load_factors(names, start=START_EVAL)
    finally:
        store.close()
    z = {}
    for m in FACTOR_REGISTRY:
        s = fac[m['name']]
        if m.get('is_negative', False):
            s = -s
        z[m['name']] = cs_rank_z(s)
    comp = sum(z.values())
    comp = comp / len(z)
    signals = {}
    for d in rebal_dates:
        if d not in comp.index:
            continue
        u = universe_at(d, raw, inst, cfg, u_cache=u_cache)
        s = comp.loc[d, u].dropna()
        if len(s) < cfg['min_stocks']:
            continue
        n = max(int(len(s) * 0.10), cfg['min_stocks'])
        signals[d] = list(s.nlargest(min(n, cfg['max_stocks'])).index)
    return simulate(signals, raw, dates, cfg)


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/6 加载 DuckDB 面板...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    u_cache = {}
    dates = list(raw['close'].index)
    print(f'  面板 {len(dates)} 个交易日 × {raw["close"].shape[1]} 只股票，'
          f'区间 {dates[0].date()} ~ {dates[-1].date()}，用时 {time.time()-t0:.1f}s', flush=True)

    print('2/6 计算重构因子群...', flush=True)
    f = compute_factor_group(raw)
    z = {k: cs_rank_z(v) for k, v in f.items()}
    comp = composite_score(f, z)
    inst = build_inst_info()
    cfg = dict(DEFAULT_CFG)
    rebal_dates = rebalance_schedule(dates, START_EVAL, cfg['freq'])
    print(f'  调仓日 {len(rebal_dates)} 个，因子计算累计用时 {time.time()-t0:.1f}s', flush=True)

    print('3/6 因子 IC / IR / 分层检验（5日持有）...', flush=True)
    ic_is = evaluate_factors(f, raw, [d for d in rebal_dates if d <= pd.Timestamp(IS_END)], cfg['hold'])
    ic_oos = evaluate_factors(f, raw, [d for d in rebal_dates if d >= pd.Timestamp(OOS_START)], cfg['hold'])
    ic_is.to_csv(os.path.join(OUT_DIR, 'factor_eval_insample.csv'), index=False)
    ic_oos.to_csv(os.path.join(OUT_DIR, 'factor_eval_oos.csv'), index=False)
    print('  样本内 IC/IR:\n', ic_is[['factor', 'family', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .to_string(index=False), flush=True)
    print('  样本外 IC/IR:\n', ic_oos[['factor', 'family', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .to_string(index=False), flush=True)

    print('4/6 基准与对照组回测...', flush=True)
    bench_nav, bench_dret = equal_weight_benchmark(raw, inst, cfg, dates, u_cache)
    old = baseline_old_factors(raw, inst, cfg, rebal_dates, dates, u_cache)
    print('  全A等权基准与旧7因子组合完成', flush=True)

    print('5/6 趋势突破多条件组合回测（4 个 ablation 版本）...', flush=True)
    results = {}
    modes = ['core', 'core_vcp', 'core_vcp_val', 'score']
    for mode in modes:
        signals = {}
        for d in rebal_dates:
            cand = select_at(d, raw, f, z, comp, inst, cfg, mode=mode, u_cache=u_cache)
            if len(cand) >= cfg['min_stocks']:
                signals[d] = list(cand.index)
        sim = simulate(signals, raw, dates, cfg)
        results[mode] = sim
        print(f'  [{mode}] 期数 {len(sim["positions"])}, 换手 {sim["turnover"]:.2%}', flush=True)

    # 主策略：core_vcp（趋势+突破+量能+波动收缩）
    main = results['core_vcp']
    perf = {}
    for label, sim in [('全A等权基准', {'nav': bench_nav, 'daily_ret': bench_dret}),
                       ('旧7因子等权', old),
                       ('趋势突破-核心三条件', results['core']),
                       ('趋势突破-核心+VCP(主策略)', main),
                       ('趋势突破-核心+VCP+价值', results['core_vcp_val']),
                       ('趋势突破-综合评分Top20', results['score'])]:
        p = performance(sim['nav'], sim['daily_ret'], label)
        p['yearly'] = yearly_returns(sim['nav'])
        perf[label] = p

    # 样本内 / 样本外分段绩效
    split = pd.Timestamp(OOS_START)
    seg = {}
    for label, nav in [('全A等权基准', bench_nav), ('旧7因子等权', old['nav']),
                       ('趋势突破-核心+VCP(主策略)', main['nav'])]:
        for sname, sub in [('IS_2013_2023', nav[nav.index < split]),
                           ('OOS_2024_2026', nav[nav.index >= split])]:
            dret = sub.pct_change().dropna()
            seg[f'{label}|{sname}'] = performance(sub, dret, f'{label}|{sname}')

    # 超额收益（主策略 vs 基准、旧因子）
    excess = {
        'vs_bench_full': excess_stats(main['nav'], bench_nav),
        'vs_bench_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                     bench_nav[bench_nav.index >= split]),
        'vs_old_full': excess_stats(main['nav'], old['nav']),
        'vs_old_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                   old['nav'][old['nav'].index >= split]),
    }

    print('6/6 参数敏感性（样本内）与最新交易日选股...', flush=True)
    sens = []
    is_dates = [d for d in rebal_dates if d <= pd.Timestamp(IS_END)]
    for vr in [1.2, 1.5, 2.0]:
        for eff_min in [0.25, 0.35, 0.45]:
            c = dict(cfg, vol_ratio_min=vr, eff_min=eff_min)
            sigs = {d: list(select_at(d, raw, f, z, comp, inst, c, mode='core_vcp',
                                      u_cache=u_cache).index)
                    for d in is_dates}
            sigs = {d: v for d, v in sigs.items() if len(v) >= c['min_stocks']}
            s = simulate(sigs, raw, dates, c)
            p = performance(s['nav'], s['daily_ret'])
            sens.append({'vol_ratio_min': vr, 'eff_min': eff_min, 'periods': len(sigs),
                         'annual_return': p['annual_return'], 'sharpe': p['sharpe'],
                         'max_drawdown': p['max_drawdown']})
    pd.DataFrame(sens).to_csv(os.path.join(OUT_DIR, 'sensitivity_insample.csv'), index=False)

    # 最新交易日选股清单（核心+VCP 与 综合评分两版）
    last = pd.Timestamp(dates[-1])
    latest = {}
    for mode in ['core_vcp', 'core_vcp_val', 'score']:
        cand = select_at(last, raw, f, z, comp, inst, cfg, mode=mode, u_cache=u_cache)
        cand.to_csv(os.path.join(OUT_DIR, f'latest_{mode}.csv'), encoding='utf-8-sig')
        latest[mode] = cand

    # 保存净值曲线与绩效
    nav_df = pd.DataFrame({'bench': bench_nav, 'old7': old['nav'],
                           'core': results['core']['nav'],
                           'core_vcp': main['nav'],
                           'core_vcp_val': results['core_vcp_val']['nav'],
                           'score': results['score']['nav']})
    nav_df.to_csv(os.path.join(OUT_DIR, 'nav_curves.csv'))

    summary = {
        'data_range': [str(dates[0].date()), str(dates[-1].date())],
        'n_dates': len(dates), 'n_rebalance': len(rebal_dates),
        'cfg': cfg, 'factor_groups': {k: {'family': v[0], 'desc': v[1], 'weight': v[2]}
                                      for k, v in FACTOR_GROUPS.items()},
        'ic_insample': ic_is.to_dict('records'), 'ic_oos': ic_oos.to_dict('records'),
        'performance': perf, 'segments': seg, 'excess': excess,
        'sensitivity': sens, 'main_turnover': main['turnover'],
        'main_positions': main['positions'][-5:],
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    print('\n========== 绩效摘要（全样本 2013-01 ~ 2026-12）==========', flush=True)
    for label, p in perf.items():
        print(f'{label:26s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'最大回撤 {p["max_drawdown"]:7.2%}  胜率 {p["win_rate"]:6.2%}', flush=True)
    print('\n========== 分段绩效 ==========', flush=True)
    for label, p in seg.items():
        print(f'{label:48s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'回撤 {p["max_drawdown"]:7.2%}', flush=True)
    print('\n========== 主策略超额 ==========', flush=True)
    for k, v in excess.items():
        print(f'{k:20s} 年化超额 {v["annual_excess"]:7.2%}  IR {v["information_ratio"]:5.2f}', flush=True)
    print(f'\n最新交易日 {last.date()} 核心+VCP 候选 {len(latest["core_vcp"])} 只，'
          f'总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
