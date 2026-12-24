"""
成长板块策略（创业板 + 中小板）独立回测、因子检验与每日预测清单输出
====================================================================
运行：python3 run_growth.py

策略要点（与主策略共用 8 因子/回测引擎，但股票池、持仓数与风控独立）：
  - 股票池：创业板（300/301/302）+ 中小板（002/003），剔除 ST/退市/次新/低价/低流动性/触板；
  - 形态条件：同主策略（趋势基底 + 贴近 60 日高点 + VCP 收缩 + 同板块波动中位数 + 不追高）；
  - 持仓：综合分 Top 5 等权（成长池 alpha 更集中，Top5 明显优于 Top10）；
  - 择时：成长板块等权指数收盘 > 其 MA20 才开新仓，否则空仓（压制成长板块回撤）；
  - 交易：T 日收盘信号 → T+1 开盘买入 → 持有 10 日 → 开盘卖出，双边成本同主策略。
输出目录：results/growth_board/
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
    START_EVAL, IS_END, OOS_START, CFG, GROWTH_CFG, GROWTH_PREFIX, FACTOR_GROUPS, load_panels, cs_rank_z,
    build_inst_info, universe_at, simulate, performance, yearly_returns, excess_stats,
    compute_factors, composite_score, evaluate_factors, select_stocks, board_of, growth_pool,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'growth_board')
BENCH_LABEL = '成长板块等权基准'
FINAL_LABEL = '成长策略-创业板中小板低波突破(最终)'
NO_TIMING_LABEL = '成长策略-无择时对照'
LABELS = {
    'factor_only': '成长策略-纯因子Top5',
    'trend_base': '成长策略-因子+趋势基底',
    'near_high': '成长策略-因子+贴近前高',
    'main_no_timing': NO_TIMING_LABEL,
    'main': FINAL_LABEL,
}
MODES = ['factor_only', 'trend_base', 'near_high', 'main_no_timing', 'main']
TIMING_MODES = {'main'}  # 仅最终策略启用板块 MA20 择时；其余层为无择时消融对照


def rebalance_schedule(dates, start=START_EVAL, freq=10):
    d = pd.DatetimeIndex(dates)
    return list(d[d >= pd.Timestamp(start)][::freq])


def growth_benchmark(raw, inst, cfg, dates, pool, u_cache):
    """成长板块等权基准：股票池内等权日度再平衡（未扣成本），并按 10 日缓存股票池状态。"""
    ret = raw['close'].pct_change(fill_method=None)
    out = np.zeros(len(dates), dtype=np.float64)
    cache = {}
    for i, d in enumerate(dates):
        key = i // cfg['freq']
        if key not in cache:
            cache[key] = universe_at(d, raw, inst, cfg, u_cache=u_cache) & pool
        r = ret.loc[d, cache[key]]
        out[i] = float(r.mean()) if r.notna().any() else 0.0
    nav = pd.Series(np.cumprod(1 + out), index=pd.DatetimeIndex(dates))
    return nav, pd.Series(out, index=nav.index)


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
    cfg = dict(GROWTH_CFG)
    u_cache = {}
    pool = growth_pool(raw['close'].columns)
    pool_cols = pool[pool].index

    rebal_dates = rebalance_schedule(dates, START_EVAL, cfg['freq'])
    rb_is = [d for d in rebal_dates if d <= pd.Timestamp(IS_END)]
    rb_oos = [d for d in rebal_dates if d >= pd.Timestamp(OOS_START)]
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日（IS {len(rb_is)} / OOS {len(rb_oos)}），'
          f'成长池 {int(pool.sum())} 只（创业板 {int(pool_cols.str.startswith(("300", "301", "302")).sum())} / '
          f'中小板 {int(pool_cols.str.startswith(("002", "003")).sum())}），用时 {time.time()-t0:.1f}s', flush=True)

    print('2/6 计算 8 因子与成长池内 IC/IR...', flush=True)
    f = compute_factors(raw)
    z = {k: cs_rank_z(v) for k, v in f.items()}
    comp = composite_score(z)
    # 因子本身不依赖股票池，IC 检验时仅保留成长池列（截面在成长池内排序）
    ic_is = evaluate_factors(f, raw, rb_is, cfg['hold'], cols=pool_cols)
    ic_oos = evaluate_factors(f, raw, rb_oos, cfg['hold'], cols=pool_cols)
    ic_is.to_csv(os.path.join(OUT_DIR, 'factor_eval_insample.csv'), index=False)
    ic_oos.to_csv(os.path.join(OUT_DIR, 'factor_eval_oos.csv'), index=False)
    print('  成长池样本内（10日持有）:\n', ic_is[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)
    print('  成长池样本外（10日持有）:\n', ic_oos[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)

    print('3/6 成长板块基准与时段择时序列...', flush=True)
    bench_nav, bench_ret = growth_benchmark(raw, inst, cfg, dates, pool, u_cache)
    tw = cfg['timing_window']
    bench_ma = bench_nav.rolling(tw).mean()
    timing_ok = (bench_nav > bench_ma)  # T 日收盘可得，无前视
    exposure = float(timing_ok.reindex(rebal_dates).fillna(False).mean())
    print(f'  成长基准年化 {performance(bench_nav, bench_ret)["annual_return"]:.2%}，'
          f'调仓日择时通过率 {exposure:.1%}', flush=True)

    print('4/6 消融与最终策略回测...', flush=True)
    sims = {}
    for mode in MODES:
        use_timing = mode in TIMING_MODES
        sel_mode = 'main' if mode == 'main_no_timing' else mode
        sigs = {}
        for d in rebal_dates:
            if use_timing and not bool(timing_ok.get(d, False)):
                continue
            cand = select_stocks(d, raw, f, z, comp, inst, cfg, mode=sel_mode, u_cache=u_cache, pool=pool)
            if len(cand) >= cfg['min_stocks']:
                sigs[d] = list(cand.index)
        sims[mode] = simulate(sigs, raw, dates, cfg)
        print(f'  [{mode}] 有效调仓 {len(sims[mode]["positions"])} 期，'
              f'换手 {sims[mode]["turnover"]:.1%}', flush=True)

    main = sims['main']
    perf = {BENCH_LABEL: performance(bench_nav, bench_ret, BENCH_LABEL)}
    perf[BENCH_LABEL]['yearly'] = yearly_returns(bench_nav)
    for mode in MODES:
        p = performance(sims[mode]['nav'], sims[mode]['daily_ret'], LABELS[mode])
        p['yearly'] = yearly_returns(sims[mode]['nav'])
        perf[LABELS[mode]] = p

    split = pd.Timestamp(OOS_START)
    seg = {}
    for label, nav in [(BENCH_LABEL, bench_nav), (FINAL_LABEL, main['nav']),
                       (NO_TIMING_LABEL, sims['main_no_timing']['nav'])]:
        for sname, sub in [('IS_2013_2023', nav[nav.index < split]),
                           ('OOS_2024_2026', nav[nav.index >= split])]:
            seg[f'{label}|{sname}'] = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')

    excess = {
        'vs_bench_full': excess_stats(main['nav'], bench_nav),
        'vs_bench_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                     bench_nav[bench_nav.index >= split]),
    }

    print('5/6 参数敏感性（仅样本内，含择时）...', flush=True)
    sens = []
    for nh in [0.88, 0.92, 0.96]:
        for vs in [1.2, 1.5, 2.0]:
            c = dict(cfg, near_high_ratio=nh, max_vol_surge=vs)
            sigs = {}
            for d in rb_is:
                if not bool(timing_ok.get(d, False)):
                    continue
                cand = select_stocks(d, raw, f, z, comp, inst, c, mode='main', u_cache=u_cache, pool=pool)
                if len(cand) >= c['min_stocks']:
                    sigs[d] = list(cand.index)
            s = simulate(sigs, raw, dates, c)
            # 仅评估样本内区间
            sub_nav = s['nav'][s['nav'].index < split]
            sub_ret = s['daily_ret'][s['daily_ret'].index < split]
            p = performance(sub_nav, sub_ret)
            sens.append({'near_high_ratio': nh, 'max_vol_surge': vs, 'periods': len(sigs),
                         'annual_return': p['annual_return'], 'sharpe': p['sharpe'],
                         'max_drawdown': p['max_drawdown']})
    pd.DataFrame(sens).to_csv(os.path.join(OUT_DIR, 'sensitivity_insample.csv'), index=False)

    print('6/6 最新交易日选股与结果保存...', flush=True)
    last = pd.Timestamp(dates[-1])
    latest_ok = bool(timing_ok.get(last, False))
    latest = select_stocks(last, raw, f, z, comp, inst, cfg, mode='main', u_cache=u_cache, pool=pool)
    if latest.empty:
        latest = pd.DataFrame(columns=['score', 'board', 'close', 'dist_to_60d_high', 'vol_ratio',
                                       'ret_20', 'vcp_squeeze', 'skew20', 'amount_yi', 'mcap_yi',
                                       'bm_log', 'resonance'])
    latest.index.name = 'order_book_id'
    latest.to_csv(os.path.join(OUT_DIR, 'latest_growth.csv'), encoding='utf-8-sig')

    # 历史板块分布（创业板 / 中小板）
    board_all = board_of(raw['close'].columns)
    mix = {}
    for rec in main['positions']:
        for b, n in board_all.reindex(rec['codes']).fillna('其他').value_counts().items():
            mix[b] = mix.get(b, 0) + int(n)
    mix_total = sum(mix.values()) or 1
    board_mix = {k: {'n': v, 'share': round(v / mix_total, 4)}
                 for k, v in sorted(mix.items(), key=lambda x: -x[1])}
    latest_board = ({str(k): int(v) for k, v in latest['board'].value_counts().items()}
                    if not latest.empty else {})

    nav_df = pd.DataFrame({'bench': bench_nav})
    for mode in MODES:
        nav_df[mode] = sims[mode]['nav']
    nav_df['timing_ok'] = timing_ok.astype(int)
    nav_df.to_csv(os.path.join(OUT_DIR, 'nav_curves.csv'))

    summary = {
        'strategy': '成长板块策略 V1.0（创业板 + 中小板）',
        'data_range': [str(dates[0].date()), str(dates[-1].date())],
        'n_dates': len(dates), 'n_rebalance': len(rebal_dates), 'cfg': cfg,
        'universe': {'prefix': list(GROWTH_PREFIX), 'codes': int(pool.sum()),
                     'boards': {'创业板': int(pool_cols.str.startswith(('300', '301', '302')).sum()),
                                '中小板': int(pool_cols.str.startswith(('002', '003')).sum())}},
        'timing': {'rule': '成长板块等权指数收盘 > 其 MA20 才开新仓',
                   'window': tw, 'rebal_exposure': exposure,
                   'last_ok': latest_ok,
                   'last_bench': float(bench_nav.loc[last]),
                   'last_ma': float(bench_ma.loc[last]) if pd.notna(bench_ma.loc[last]) else None},
        'factor_groups': {k: {'family': v[0], 'desc': v[1], 'weight': v[2]}
                          for k, v in FACTOR_GROUPS.items()},
        'ic_insample': ic_is.to_dict('records'), 'ic_oos': ic_oos.to_dict('records'),
        'performance': perf, 'segments': seg, 'excess': excess,
        'sensitivity': sens, 'main_turnover': main['turnover'],
        'latest_date': str(last.date()), 'latest_count': int(len(latest)),
        'board_mix': board_mix, 'latest_board': latest_board,
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    print('\n========== 成长板块策略绩效（2013-01 ~ 最新，10日调仓/持有）==========', flush=True)
    for label, p in perf.items():
        print(f'{label:34s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'最大回撤 {p["max_drawdown"]:7.2%}  胜率 {p["win_rate"]:6.2%}', flush=True)
    print('\n========== 分段绩效 ==========', flush=True)
    for label, p in seg.items():
        print(f'{label:52s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'回撤 {p["max_drawdown"]:7.2%}', flush=True)
    print('\n========== 相对成长板块等权基准 ==========', flush=True)
    for k, v in excess.items():
        print(f'{k:16s} 年化超额 {v["annual_excess"]:7.2%}  IR {v["information_ratio"]:5.2f}', flush=True)
    print(f'\n最新交易日 {last.date()} 择时{"通过" if latest_ok else "未通过(空仓)"}，'
          f'成长策略候选 {len(latest)} 只，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
