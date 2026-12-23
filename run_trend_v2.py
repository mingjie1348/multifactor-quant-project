"""
趋势突破因子群 V2 验证回测与选股输出
运行：python3 run_trend_v2.py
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
    START_EVAL, IS_END, OOS_START, load_panels, cs_rank_z, build_inst_info,
    universe_at, simulate, performance, yearly_returns, excess_stats,
)
from src.trend_breakout_v2 import (
    FACTOR_GROUPS_V2, FACTOR_NAMES_V2, CFG_V2,
    compute_factor_group_v2, composite_v2, evaluate_v2, select_v2,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'trend_breakout_v2')


def rebalance_schedule(dates, start=START_EVAL, freq=10):
    d = pd.DatetimeIndex(dates)
    return list(d[d >= pd.Timestamp(start)][::freq])


def equal_weight_bench(raw, inst, cfg, dates, u_cache):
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


def old7_baseline(raw, inst, cfg, rebal_dates, dates, u_cache):
    store = DataStore(DB_PATH)
    names = [m['name'] for m in FACTOR_REGISTRY]
    try:
        fac = store.load_factors(names, start=START_EVAL)
    finally:
        store.close()
    z = {m['name']: cs_rank_z(-fac[m['name']] if m.get('is_negative', False) else fac[m['name']])
         for m in FACTOR_REGISTRY}
    comp = sum(z.values()) / len(z)
    signals = {}
    for d in rebal_dates:
        if d not in comp.index:
            continue
        u = universe_at(d, raw, inst, cfg, u_cache=u_cache)
        s = comp.loc[d, u].dropna()
        if len(s) >= cfg['min_stocks']:
            n = max(int(len(s) * 0.10), cfg['min_stocks'])
            signals[d] = list(s.nlargest(min(n, cfg['max_stocks'])).index)
    return simulate(signals, raw, dates, cfg)


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/6 加载面板与预计算...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    cfg = dict(CFG_V2)
    u_cache = {}
    rebal_dates = rebalance_schedule(dates, START_EVAL, cfg['freq'])
    rb_is = [d for d in rebal_dates if d <= pd.Timestamp(IS_END)]
    rb_oos = [d for d in rebal_dates if d >= pd.Timestamp(OOS_START)]
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日（IS {len(rb_is)} / OOS {len(rb_oos)}），'
          f'用时 {time.time()-t0:.1f}s', flush=True)

    print('2/6 计算 V2 因子群与 IC/IR...', flush=True)
    f = compute_factor_group_v2(raw)
    z = {k: cs_rank_z(v) for k, v in f.items()}
    comp = composite_v2(z)
    ic_is = evaluate_v2(f, raw, rb_is, cfg['hold'])
    ic_oos = evaluate_v2(f, raw, rb_oos, cfg['hold'])
    ic_is.to_csv(os.path.join(OUT_DIR, 'factor_eval_insample.csv'), index=False)
    ic_oos.to_csv(os.path.join(OUT_DIR, 'factor_eval_oos.csv'), index=False)
    print('  样本内（10日持有）:\n', ic_is[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)
    print('  样本外（10日持有）:\n', ic_oos[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)

    print('3/6 基准与旧因子群对照...', flush=True)
    bench_nav, bench_ret = equal_weight_bench(raw, inst, cfg, dates, u_cache)
    old = old7_baseline(raw, inst, cfg, rebal_dates, dates, u_cache)

    print('4/6 V2 趋势突破分层 ablation 回测...', flush=True)
    modes = ['factor_only', 'trend_base', 'near_high', 'vcp_pullback']
    sims = {}
    for mode in modes:
        sigs = {}
        for d in rebal_dates:
            cand = select_v2(d, raw, f, z, comp, inst, cfg, mode=mode, u_cache=u_cache)
            if len(cand) >= cfg['min_stocks']:
                sigs[d] = list(cand.index)
        sims[mode] = simulate(sigs, raw, dates, cfg)
        print(f'  [{mode}] 有效调仓 {len(sims[mode]["positions"])} 期，'
              f'换手 {sims[mode]["turnover"]:.1%}', flush=True)

    main = sims['vcp_pullback']
    perf = {}
    for label, s in [('全A等权基准', {'nav': bench_nav, 'daily_ret': bench_ret}),
                     ('旧7因子等权(同频)', old),
                     ('V2-纯因子Top20', sims['factor_only']),
                     ('V2-因子+趋势基底', sims['trend_base']),
                     ('V2-因子+贴近前高', sims['near_high']),
                     ('V2-低波缩量突破(主策略)', main)]:
        p = performance(s['nav'], s['daily_ret'], label)
        p['yearly'] = yearly_returns(s['nav'])
        perf[label] = p

    split = pd.Timestamp(OOS_START)
    seg = {}
    for label, nav in [('全A等权基准', bench_nav), ('旧7因子等权(同频)', old['nav']),
                       ('V2-纯因子Top20', sims['factor_only']['nav']),
                       ('V2-低波缩量突破(主策略)', main['nav'])]:
        for sname, sub in [('IS_2013_2023', nav[nav.index < split]),
                           ('OOS_2024_2026', nav[nav.index >= split])]:
            seg[f'{label}|{sname}'] = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')

    excess = {
        'vs_bench_full': excess_stats(main['nav'], bench_nav),
        'vs_bench_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                     bench_nav[bench_nav.index >= split]),
        'vs_old_full': excess_stats(main['nav'], old['nav']),
        'vs_old_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                   old['nav'][old['nav'].index >= split]),
    }

    print('5/6 参数敏感性（仅样本内）...', flush=True)
    sens = []
    for nh in [0.88, 0.92, 0.96]:
        for vs in [1.2, 1.5, 2.0]:
            c = dict(cfg, near_high_ratio=nh, max_vol_surge=vs)
            sigs = {}
            for d in rb_is:
                cand = select_v2(d, raw, f, z, comp, inst, c, mode='vcp_pullback', u_cache=u_cache)
                if len(cand) >= c['min_stocks']:
                    sigs[d] = list(cand.index)
            s = simulate(sigs, raw, dates, c)
            p = performance(s['nav'], s['daily_ret'])
            sens.append({'near_high_ratio': nh, 'max_vol_surge': vs, 'periods': len(sigs),
                         'annual_return': p['annual_return'], 'sharpe': p['sharpe'],
                         'max_drawdown': p['max_drawdown']})
    pd.DataFrame(sens).to_csv(os.path.join(OUT_DIR, 'sensitivity_insample.csv'), index=False)

    print('6/6 最新交易日选股与结果保存...', flush=True)
    last = pd.Timestamp(dates[-1])
    latest = {}
    for mode in modes:
        cand = select_v2(last, raw, f, z, comp, inst, cfg, mode=mode, u_cache=u_cache)
        cand.to_csv(os.path.join(OUT_DIR, f'latest_{mode}.csv'), encoding='utf-8-sig')
        latest[mode] = cand

    nav_df = pd.DataFrame({'bench': bench_nav, 'old7': old['nav'],
                           'factor_only': sims['factor_only']['nav'],
                           'trend_base': sims['trend_base']['nav'],
                           'near_high': sims['near_high']['nav'],
                           'vcp_pullback': main['nav']})
    nav_df.to_csv(os.path.join(OUT_DIR, 'nav_curves.csv'))

    summary = {
        'data_range': [str(dates[0].date()), str(dates[-1].date())],
        'n_dates': len(dates), 'n_rebalance': len(rebal_dates), 'cfg': cfg,
        'factor_groups': {k: {'family': v[0], 'desc': v[1], 'weight': v[2]}
                          for k, v in FACTOR_GROUPS_V2.items()},
        'ic_insample': ic_is.to_dict('records'), 'ic_oos': ic_oos.to_dict('records'),
        'performance': perf, 'segments': seg, 'excess': excess,
        'sensitivity': sens, 'main_turnover': main['turnover'],
        'latest_date': str(last.date()),
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    print('\n========== 绩效摘要（2013-01 ~ 2026-12，10日调仓/持有）==========', flush=True)
    for label, p in perf.items():
        print(f'{label:24s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'最大回撤 {p["max_drawdown"]:7.2%}  胜率 {p["win_rate"]:6.2%}', flush=True)
    print('\n========== 分段绩效 ==========', flush=True)
    for label, p in seg.items():
        print(f'{label:46s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'回撤 {p["max_drawdown"]:7.2%}', flush=True)
    print('\n========== 主策略超额 ==========', flush=True)
    for k, v in excess.items():
        print(f'{k:20s} 年化超额 {v["annual_excess"]:7.2%}  IR {v["information_ratio"]:5.2f}', flush=True)
    print(f'\n最新交易日 {last.date()} 主策略候选 {len(latest["vcp_pullback"])} 只，'
          f'总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
