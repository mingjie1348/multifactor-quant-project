"""
趋势突破因子群 V3：行业约束与行业中性化验证回测
运行：python3 run_trend_v3.py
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
from src.trend_breakout import (
    START_EVAL, IS_END, OOS_START, load_panels, cs_rank_z,
    build_inst_info, universe_at, simulate, performance, yearly_returns, excess_stats,
)
from src.trend_breakout_v2 import (
    CFG_V2, compute_factor_group_v2, composite_v2, select_v2,
)
from src.trend_breakout_v3 import (
    load_industry_map, neutralize_row, select_v3, concentration, industry_breakdown,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'trend_breakout_v3')
MODES = ['v2_base', 'cap3', 'cap2', 'neutral', 'neutral_cap']


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/5 加载面板、因子与行业映射...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    cfg = dict(CFG_V2, ind_cap=2)
    u_cache = {}
    ind, id_to_name = load_industry_map(dates, raw['close'].columns)
    print(f'  {len(dates)} 交易日，{len(id_to_name)} 个一级行业代码，用时 {time.time()-t0:.1f}s', flush=True)

    f = compute_factor_group_v2(raw)
    z = {k: cs_rank_z(v) for k, v in f.items()}
    comp = composite_v2(z)

    dser = pd.DatetimeIndex(dates)
    rebal_dates = list(dser[dser >= pd.Timestamp(START_EVAL)][::cfg['freq']])
    last = pd.Timestamp(dates[-1])
    eval_dates = rebal_dates + [last]

    print('2/5 计算逐期行业中性化得分...', flush=True)
    neu_rows = {}
    for d in eval_dates:
        u = universe_at(d, raw, inst, cfg, u_cache=u_cache)
        neu_rows[pd.Timestamp(d)] = neutralize_row(comp.loc[d], ind.loc[d], u)

    print('3/5 同口径回测与集中度诊断...', flush=True)
    sims, sigs_all, conc_all, br_all = {}, {}, {}, {}
    for mode in MODES:
        sigs = {}
        for d in rebal_dates:
            cand = select_v3(d, raw, f, z, comp, neu_rows, ind, inst, cfg,
                             mode=mode, u_cache=u_cache)
            if len(cand) >= cfg['min_stocks']:
                sigs[pd.Timestamp(d)] = list(cand.index)
        s = simulate(sigs, raw, dates, cfg)
        sims[mode] = s
        sigs_all[mode] = sigs
        conc_all[mode] = concentration(sigs, ind, id_to_name)
        br_all[mode] = industry_breakdown(sigs, ind, id_to_name)
        p = performance(s['nav'], s['daily_ret'], mode)
        print(f'  [{mode:12s}] 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'回撤 {p["max_drawdown"]:7.2%}  换手 {s["turnover"]:6.1%}  '
              f'最大行业占比 {conc_all[mode]["mean_max_industry_share"]:5.1%}  '
              f'有效行业数 {conc_all[mode]["mean_effective_industries"]:4.1f}', flush=True)

    # 核对 v2_base 与 V2 主策略完全一致（防止改写选股逻辑造成偏差）
    v2_sig = {}
    for d in rebal_dates:
        c0 = select_v2(d, raw, f, z, comp, inst, cfg, mode='vcp_pullback', u_cache=u_cache)
        if len(c0) >= cfg['min_stocks']:
            v2_sig[pd.Timestamp(d)] = list(c0.index)
    same = sum(set(v2_sig.get(d, [])) == set(sigs_all['v2_base'].get(d, [])) for d in rebal_dates)
    print(f'  v2_base 与 V2 主策略持仓一致率: {same}/{len(rebal_dates)}', flush=True)

    print('4/5 分段绩效、超额与最新选股...', flush=True)
    split = pd.Timestamp(OOS_START)
    perf, seg = {}, {}
    for mode in MODES:
        p = performance(sims[mode]['nav'], sims[mode]['daily_ret'], mode)
        p['yearly'] = yearly_returns(sims[mode]['nav'])
        perf[mode] = p
        for sname, sub in [('IS_2013_2023', sims[mode]['nav'][sims[mode]['nav'].index < split]),
                           ('OOS_2024_2026', sims[mode]['nav'][sims[mode]['nav'].index >= split])]:
            seg[f'{mode}|{sname}'] = performance(sub, sub.pct_change().dropna(), f'{mode}|{sname}')
    excess = {m: {'vs_v2_full': excess_stats(sims[m]['nav'], sims['v2_base']['nav']),
                  'vs_v2_oos': excess_stats(sims[m]['nav'][sims[m]['nav'].index >= split],
                                            sims['v2_base']['nav'][sims['v2_base']['nav'].index >= split])}
              for m in MODES}

    latest = {}
    for mode in MODES:
        cand = select_v3(last, raw, f, z, comp, neu_rows, ind, inst, cfg,
                         mode=mode, u_cache=u_cache)
        if cand.empty:
            print(f'  警告：{mode} 在最新交易日 {last.date()} 无候选，写出空清单', flush=True)
            cand = pd.DataFrame(columns=['score', 'raw_score', 'neu_score', 'close',
                                         'dist_to_60d_high', 'vol_ratio', 'ret_20',
                                         'vcp_squeeze', 'amount_yi', 'mcap_yi', 'bm_log',
                                         'industry'])
            cand.index.name = 'order_book_id'
        cand['industry_name'] = cand['industry'].map(
            lambda k: '未知' if k == 0 else id_to_name.get(int(k), str(k)))
        cand.to_csv(os.path.join(OUT_DIR, f'latest_{mode}.csv'), encoding='utf-8-sig')
        latest[mode] = cand

    nav_df = pd.DataFrame({m: sims[m]['nav'] for m in MODES})
    nav_df.to_csv(os.path.join(OUT_DIR, 'nav_curves.csv'))
    pd.DataFrame(conc_all).T.to_csv(os.path.join(OUT_DIR, 'concentration.csv'))
    pd.DataFrame({m: br_all[m] for m in MODES}).fillna(0).to_csv(
        os.path.join(OUT_DIR, 'industry_breakdown.csv'))

    summary = {
        'data_range': [str(dates[0].date()), str(dates[-1].date())],
        'latest_date': str(last.date()), 'cfg': cfg, 'modes': MODES,
        'v2_consistency': f'{same}/{len(rebal_dates)}',
        'industry_names': id_to_name,
        'performance': perf, 'segments': seg, 'excess': excess,
        'concentration': conc_all,
        'industry_breakdown': {m: br_all[m].head(12).to_dict() for m in MODES},
        'latest': {m: latest[m].head(20).to_dict('index') for m in MODES},
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    print('\n========== 分段绩效（IS / OOS）==========', flush=True)
    for m in MODES:
        a, b = seg[f'{m}|IS_2013_2023'], seg[f'{m}|OOS_2024_2026']
        print(f'{m:12s} IS 年化 {a["annual_return"]:7.2%} 夏普 {a["sharpe"]:5.2f} 回撤 {a["max_drawdown"]:7.2%} | '
              f'OOS 年化 {b["annual_return"]:7.2%} 夏普 {b["sharpe"]:5.2f} 回撤 {b["max_drawdown"]:7.2%}', flush=True)
    print('\n========== 最新交易日行业分布 ==========', flush=True)
    for m in MODES:
        vc = latest[m]['industry_name'].value_counts()
        print(f'{m:12s} {dict(vc.head(5))}', flush=True)
    print(f'\n总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
