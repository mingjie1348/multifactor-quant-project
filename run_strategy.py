"""
主策略（V3.1：Walk-Forward 滚动权重 + 急跌熔断择时）全量回测、因子检验与每日预测清单输出
运行：python3 run_strategy.py   （或 python3 main.py）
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
    START_EVAL, IS_END, OOS_START, CFG, FACTOR_GROUPS, FACTOR_NAMES, WF_CFG,
    load_panels, cs_rank_z, build_inst_info, universe_at, simulate, performance,
    yearly_returns, excess_stats, compute_factors, composite_score, evaluate_factors,
    select_stocks, board_of, timing_signal, factor_ic_table, walk_forward_weights,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'trend_breakout_v2')
MODES = ['factor_only', 'trend_base', 'near_high', 'main_no_timing', 'main']
TIMING_MODES = {'main'}  # 仅最终主策略启用急跌熔断择时；其余层为无择时消融对照
LABELS = {
    'factor_only': '主策略-纯因子Top10',
    'trend_base': '主策略-因子+趋势基底',
    'near_high': '主策略-因子+贴近前高',
    'main_no_timing': '主策略-无择时对照',
    'main': '主策略-低波缩量突破(最终)',
}
MAIN_LABEL = LABELS['main']
NO_TIMING_LABEL = LABELS['main_no_timing']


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


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/5 加载面板与预计算...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    cfg = dict(CFG)
    u_cache = {}
    last = pd.Timestamp(dates[-1])
    rebal_dates = rebalance_schedule(dates, START_EVAL, cfg['freq'])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    rb_is = [d for d in rebal_dates if d <= pd.Timestamp(IS_END)]
    rb_oos = [d for d in rebal_dates if d >= pd.Timestamp(OOS_START)]
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日（IS {len(rb_is)} / OOS {len(rb_oos)}），'
          f'用时 {time.time()-t0:.1f}s', flush=True)

    print('2/5 计算主策略因子群、Walk-Forward 权重与 IC/IR...', flush=True)
    f = compute_factors(raw)
    # 仅需在决策日计算截面 rank-z，减少内存
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    ic_table = factor_ic_table(f, raw, rebal_dates, cfg['hold'])
    wf = walk_forward_weights(ic_table, decision_dates, dates, cfg['hold'], WF_CFG)
    wf.to_csv(os.path.join(OUT_DIR, 'wf_weights.csv'), index_label='date', float_format='%.6f')
    wf_latest = wf.loc[last]
    wf_avg = wf.mean()
    print(f'  Walk-Forward 权重（{WF_CFG["method"]}, 回看 {WF_CFG["window"]} 期, 最少 '
          f'{WF_CFG["min_periods"]} 期, 上限 {WF_CFG["max_weight"]:.0%}）最新：'
          + ', '.join(f'{k} {wf_latest[k]:.1%}' for k in FACTOR_NAMES), flush=True)
    comp = composite_score(z, wf)
    ic_is = evaluate_factors(f, raw, rb_is, cfg['hold'])
    ic_oos = evaluate_factors(f, raw, rb_oos, cfg['hold'])
    ic_is.to_csv(os.path.join(OUT_DIR, 'factor_eval_insample.csv'), index=False)
    ic_oos.to_csv(os.path.join(OUT_DIR, 'factor_eval_oos.csv'), index=False)
    print('  样本内（10日持有）:\n', ic_is[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)
    print('  样本外（10日持有）:\n', ic_oos[['factor', 'IC_mean', 'IR', 'IC_pos_rate', 'G5_minus_G1']]
          .round(4).to_string(index=False), flush=True)

    print('3/5 基准、择时信号与条件逐层消融回测...', flush=True)
    bench_nav, bench_ret = equal_weight_bench(raw, inst, cfg, dates, u_cache)
    timing_kind = cfg.get('market_timing', 'crash')
    tw = int(cfg.get('timing_window', 20))
    timing_thr = float(cfg.get('timing_drop_threshold', -0.10))
    timing_ok, timing_trigger, timing_ma = timing_signal(timing_kind, bench_nav, cfg)
    timing_exposure = float(timing_ok.reindex(rebal_dates).fillna(False).mean())
    print(f'  全A等权基准年化 {performance(bench_nav, bench_ret)["annual_return"]:.2%}；'
          f'主策略择时({timing_kind}, {tw}日, 阈值 {timing_thr:.0%}) '
          f'调仓日暴露 {timing_exposure:.1%}', flush=True)
    sims = {}
    for mode in MODES:
        use_timing = mode in TIMING_MODES
        sel_mode = 'main' if mode in ('main_no_timing', 'main') else mode
        sigs = {}
        for d in rebal_dates:
            if use_timing and not bool(timing_ok.get(d, False)):
                continue
            cand = select_stocks(d, raw, f, z, comp, inst, cfg, mode=sel_mode, u_cache=u_cache)
            if len(cand) >= cfg['min_stocks']:
                sigs[d] = list(cand.index)
        sims[mode] = simulate(sigs, raw, dates, cfg)
        print(f'  [{mode}] 有效调仓 {len(sims[mode]["positions"])} 期，'
              f'换手 {sims[mode]["turnover"]:.1%}', flush=True)

    main = sims['main']
    perf = {'全A等权基准': performance(bench_nav, bench_ret, '全A等权基准')}
    perf['全A等权基准']['yearly'] = yearly_returns(bench_nav)
    for mode in MODES:
        p = performance(sims[mode]['nav'], sims[mode]['daily_ret'], LABELS[mode])
        p['yearly'] = yearly_returns(sims[mode]['nav'])
        perf[LABELS[mode]] = p

    split = pd.Timestamp(OOS_START)
    seg = {}
    for label, nav in [('全A等权基准', bench_nav), (NO_TIMING_LABEL, sims['main_no_timing']['nav']),
                       (MAIN_LABEL, main['nav'])]:
        for sname, sub in [('IS_2013_2023', nav[nav.index < split]),
                           ('OOS_2024_2026', nav[nav.index >= split])]:
            seg[f'{label}|{sname}'] = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')

    excess = {
        'vs_bench_full': excess_stats(main['nav'], bench_nav),
        'vs_bench_oos': excess_stats(main['nav'][main['nav'].index >= split],
                                     bench_nav[bench_nav.index >= split]),
    }

    print('4/5 参数敏感性（仅样本内，含择时）...', flush=True)
    sens = []
    for nh in [0.88, 0.92, 0.96]:
        for vs in [1.2, 1.5, 2.0]:
            c = dict(cfg, near_high_ratio=nh, max_vol_surge=vs)
            sigs = {}
            for d in rb_is:
                if not bool(timing_ok.get(d, False)):
                    continue
                cand = select_stocks(d, raw, f, z, comp, inst, c, mode='main', u_cache=u_cache)
                if len(cand) >= c['min_stocks']:
                    sigs[d] = list(cand.index)
            s = simulate(sigs, raw, dates, c)
            p = performance(s['nav'], s['daily_ret'])
            sens.append({'near_high_ratio': nh, 'max_vol_surge': vs, 'periods': len(sigs),
                         'annual_return': p['annual_return'], 'sharpe': p['sharpe'],
                         'max_drawdown': p['max_drawdown']})
    pd.DataFrame(sens).to_csv(os.path.join(OUT_DIR, 'sensitivity_insample.csv'), index=False)

    print('5/5 最新交易日选股与结果保存...', flush=True)
    last = pd.Timestamp(dates[-1])
    latest_ok = bool(timing_ok.get(last, False))
    last_trigger = float(timing_trigger.get(last, np.nan))
    last_ma = (float(timing_ma.get(last, np.nan)) if timing_ma is not None
               and pd.notna(timing_ma.get(last, np.nan)) else None)
    latest = select_stocks(last, raw, f, z, comp, inst, cfg, mode='main', u_cache=u_cache)
    if latest.empty:
        latest = pd.DataFrame(columns=['score', 'board', 'close', 'dist_to_60d_high', 'vol_ratio',
                                       'ret_20', 'vcp_squeeze', 'skew20', 'amount_yi', 'mcap_yi',
                                       'bm_log', 'resonance'])
        latest.index.name = 'order_book_id'
    latest.to_csv(os.path.join(OUT_DIR, 'latest_main.csv'), encoding='utf-8-sig')
    # 兼容旧路径，便于历史脚本与链接平稳过渡
    latest.to_csv(os.path.join(OUT_DIR, 'latest_vcp_pullback.csv'), encoding='utf-8-sig')

    # 板块分布：历史上主策略累计入选的板块占比
    board_all = board_of(raw['close'].columns)
    mix = {}
    for rec in main['positions']:
        for b, n in board_all.reindex(rec['codes']).fillna('其他').value_counts().items():
            mix[b] = mix.get(b, 0) + int(n)
    mix_total = sum(mix.values()) or 1
    board_mix = {k: {'n': v, 'share': round(v / mix_total, 4)} for k, v in sorted(mix.items(), key=lambda x: -x[1])}
    latest_board = {str(k): int(v) for k, v in latest['board'].value_counts().items()} if not latest.empty else {}

    nav_df = pd.DataFrame({'bench': bench_nav})
    for mode in MODES:
        nav_df[mode] = sims[mode]['nav']
    nav_df['timing_ok'] = timing_ok.reindex(nav_df.index).fillna(False).astype(int)
    nav_df.to_csv(os.path.join(OUT_DIR, 'nav_curves.csv'))

    timing_rule = (f'全A等权指数近 {tw} 日涨跌幅 ≥ {timing_thr:.0%} 才开新仓'
                   f'（跌破则本期不新开仓、空仓观察）' if timing_kind == 'crash'
                   else f'全A等权指数收盘 > MA{tw} 才开新仓（跌破则空仓观察）')
    timing_summary = {
        'kind': timing_kind, 'rule': timing_rule, 'window': tw, 'threshold': timing_thr,
        'rebal_exposure': timing_exposure,
        'skipped_rebal': int(sum(1 for d in rebal_dates if not bool(timing_ok.get(d, False)))),
        'last_ok': latest_ok,
        'last_trigger': last_trigger if np.isfinite(last_trigger) else None,
        'last_bench': float(bench_nav.loc[last]),
        'last_ma': last_ma,
    }

    factor_meta = {}
    for k, (family, desc) in FACTOR_GROUPS.items():
        factor_meta[k] = {
            'family': family, 'desc': desc,
            'weight': float(wf_latest[k]),       # 最新交易日权重（兼容旧字段名）
            'latest_weight': float(wf_latest[k]),
            'avg_weight': float(wf_avg[k]),
            'min_weight': float(wf[k].min()),
            'max_weight': float(wf[k].max()),
        }
    weighting = {
        'type': 'walk_forward_rolling_icir',
        'method': WF_CFG['method'],
        'window': int(WF_CFG['window']),
        'min_periods': int(WF_CFG['min_periods']),
        'max_weight': float(WF_CFG['max_weight']),
        'fallback': 'equal_weight',
        'rule': (f'每个调仓日仅使用已到期的历史 {WF_CFG["window"]} 期（至少 '
                 f'{WF_CFG["min_periods"]} 期）10 日持有 Rank IC 计算 ICIR；'
                 f'正部归一化并限制单因子上限 {WF_CFG["max_weight"]:.0%}；'
                 f'不足 {WF_CFG["min_periods"]} 期等权预热。'),
        'latest_date': str(last.date()),
        'latest_weights': {k: float(wf_latest[k]) for k in FACTOR_NAMES},
        'avg_weights': {k: float(wf_avg[k]) for k in FACTOR_NAMES},
        'weight_turnover': float(wf.diff().abs().sum(axis=1).mean() / 2),
    }
    summary = {
        'data_range': [str(dates[0].date()), str(dates[-1].date())],
        'n_dates': len(dates), 'n_rebalance': len(rebal_dates), 'cfg': cfg,
        'timing': timing_summary,
        'weighting': weighting,
        'factor_groups': factor_meta,
        'ic_insample': ic_is.to_dict('records'), 'ic_oos': ic_oos.to_dict('records'),
        'performance': perf, 'segments': seg, 'excess': excess,
        'sensitivity': sens, 'main_turnover': main['turnover'],
        'latest_date': str(last.date()),
        'latest_count': int(len(latest)),
        'board_mix': board_mix, 'latest_board': latest_board,
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    print('\n========== 绩效摘要（2013-01 ~ 最新，10日调仓/持有）==========', flush=True)
    for label, p in perf.items():
        print(f'{label:28s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'最大回撤 {p["max_drawdown"]:7.2%}  胜率 {p["win_rate"]:6.2%}', flush=True)
    print('\n========== 分段绩效 ==========', flush=True)
    for label, p in seg.items():
        print(f'{label:48s} 年化 {p["annual_return"]:7.2%}  夏普 {p["sharpe"]:5.2f}  '
              f'回撤 {p["max_drawdown"]:7.2%}', flush=True)
    print('\n========== 主策略超额 ==========', flush=True)
    for k, v in excess.items():
        print(f'{k:20s} 年化超额 {v["annual_excess"]:7.2%}  IR {v["information_ratio"]:5.2f}', flush=True)
    print(f'\n最新交易日 {last.date()} 择时{"通过" if latest_ok else "未通过(空仓观察)"}，'
          f'主策略条件候选 {len(latest)} 只，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
