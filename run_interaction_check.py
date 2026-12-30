"""
财务过滤 × 择时 × 板块中位数规则：2×2×2 全因子交互检验
========================================================
在完全相同的行情、因子群、Walk-Forward 权重与交易成本口径下，对三项规则做全组合交叉：

  F (Financial) : 0=关闭 PIT 财务质量硬过滤 / 1=启用（公告日 notice_date < T，ROE>0 且非亏损）
  T (Timing)    : 0=不择时 / 1=启用（主策略急跌熔断 -10%；成长策略板块 MA20）
  B (BoardMed)  : 0=20日波动与全股票池中位数比较 / 1=与同板块中位数比较（主板/中小板/创业板/科创板）

分别在主策略（全A Top10，crash 择时）与成长策略（创业板+中小板 Top5，MA20 择时）上跑 8 组合，
输出全样本 / 样本内(2013-2023) / 样本外(2024-2026) 绩效、主效应、二阶与三阶交互，
以及 Newey-West(lag=10) 稳健 t 值（持有期 10 日重叠）。

运行：python3 run_interaction_check.py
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
    START_EVAL, IS_END, OOS_START, CFG, GROWTH_CFG, GROWTH_WF_CFG, FIN_CFG,
    FACTOR_NAMES, WF_CFG, load_panels, load_financials, financial_quality_table,
    cs_rank_z, build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, select_stocks, simulate, performance,
    yearly_returns, board_of, growth_pool, timing_signal,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'interaction_check')
COMBOS = list(itertools.product([0, 1], repeat=3))  # (F, T, B)


def rebalance_schedule(dates, start=START_EVAL, freq=10):
    d = pd.DatetimeIndex(dates)
    return list(d[d >= pd.Timestamp(start)][::freq])


def equal_weight_bench(raw, inst, cfg, dates, u_cache, pool=None):
    ret = raw['close'].pct_change(fill_method=None)
    out = np.zeros(len(dates), dtype=np.float64)
    cache = {}
    for i, d in enumerate(dates):
        key = i // cfg['freq']
        if key not in cache:
            u = universe_at(d, raw, inst, cfg, u_cache=u_cache)
            cache[key] = u & pool if pool is not None else u
        r = ret.loc[d, cache[key]]
        out[i] = float(r.mean()) if r.notna().any() else 0.0
    nav = pd.Series(np.cumprod(1 + out), index=pd.DatetimeIndex(dates))
    return nav, pd.Series(out, index=nav.index)


def nw_tstat(a: pd.Series, b: pd.Series, lag: int = 10) -> tuple[float, float]:
    """配对日收益差的 Newey-West 稳健 t 值（lag=持有期）。返回 (mean_diff_daily, t)。"""
    d = (a - b).to_numpy(dtype=np.float64)
    d = d[np.isfinite(d)]
    n = len(d)
    if n < 30:
        return float('nan'), float('nan')
    mu = float(d.mean())
    e = d - mu
    g0 = float((e * e).mean())
    var = g0
    for k in range(1, min(lag, n - 1) + 1):
        gk = float((e[k:] * e[:-k]).mean())
        var += 2.0 * (1.0 - k / (lag + 1.0)) * gk
    se = np.sqrt(max(var, 1e-18) / n)
    return mu, mu / se


def effect_contrasts(rets: dict) -> dict:
    """由 8 个组合的日收益构造主效应/交互效应对比序列（与 compute_effects 口径一致）。"""
    R = lambda f, t, b: rets[f'F{f}T{t}B{b}']
    out = {}
    out['主效应 F 财务过滤'] = sum((R(1, t, b) - R(0, t, b)) for t in (0, 1) for b in (0, 1)) / 4
    out['主效应 T 择时'] = sum((R(f, 1, b) - R(f, 0, b)) for f in (0, 1) for b in (0, 1)) / 4
    out['主效应 B 板块中位数'] = sum((R(f, t, 1) - R(f, t, 0)) for f in (0, 1) for t in (0, 1)) / 4
    out['二阶交互 F×T'] = sum((R(1, 1, b) - R(0, 1, b)) - (R(1, 0, b) - R(0, 0, b)) for b in (0, 1)) / 2
    out['二阶交互 F×B'] = sum((R(1, t, 1) - R(0, t, 1)) - (R(1, t, 0) - R(0, t, 0)) for t in (0, 1)) / 2
    out['二阶交互 T×B'] = sum((R(f, 1, 1) - R(f, 0, 1)) - (R(f, 1, 0) - R(f, 0, 0)) for f in (0, 1)) / 2
    ft_b1 = R(1, 1, 1) - R(0, 1, 1) - R(1, 0, 1) + R(0, 0, 1)
    ft_b0 = R(1, 1, 0) - R(0, 1, 0) - R(1, 0, 0) + R(0, 0, 0)
    out['三阶交互 F×T×B'] = ft_b1 - ft_b0
    return out


def interaction_tests(rets: dict, hold: int = 10) -> list[dict]:
    """对每个效应对比序列做 Newey-West(lag=hold) 均值检验（全样本 / 样本内 / 样本外）。"""
    contrasts = effect_contrasts(rets)
    zero = pd.Series(0.0, index=next(iter(rets.values())).index)
    split = pd.Timestamp(OOS_START)
    rows = []
    for period, mask in [('全样本', zero.index == zero.index),
                         ('样本内', zero.index < split),
                         ('样本外', zero.index >= split)]:
        for name, c in contrasts.items():
            sub = c[mask]
            mu, t = nw_tstat(sub, zero[mask], lag=hold)
            rows.append({'period': period, 'effect': name, 'annual_diff': mu * 242, 't_nw10': t})
    return rows


def seg_perf(nav: pd.Series, daily_ret: pd.Series, label: str) -> dict:
    p = performance(nav, daily_ret, label)
    split = pd.Timestamp(OOS_START)
    for sname, sub in [('IS', nav[nav.index < split]), ('OOS', nav[nav.index >= split])]:
        q = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')
        p[f'{sname}_annual'] = q['annual_return']
        p[f'{sname}_sharpe'] = q['sharpe']
        p[f'{sname}_mdd'] = q['max_drawdown']
    return p


def compute_effects(df: pd.DataFrame) -> list[dict]:
    """对 8 组合做主效应、二阶交互、三阶交互分解（按 period 分组）。"""
    rows = []

    def get(f, t, b, col):
        # 注意：不能用 df.T（DataFrame 转置属性），必须用 df['T']
        m = df[(df['F'] == f) & (df['T'] == t) & (df['B'] == b)]
        return float(m.iloc[0][col]) if len(m) else np.nan

    def avg(col, cond=None):
        vals = [get(f, t, b, col) for f, t, b in COMBOS
                if cond is None or cond(f, t, b)]
        return float(np.mean(vals))

    metrics = ['annual_return', 'sharpe', 'max_drawdown', 'IS_annual', 'OOS_annual',
               'OOS_sharpe', 'OOS_mdd']
    for period, col in [('全样本', 'annual_return'), ('样本内', 'IS_annual'), ('样本外', 'OOS_annual')]:
        for metric_name, metric_col in [(period + '·年化', col),
                                        (period + '·夏普', 'sharpe' if period == '全样本' else
                                         ('IS_sharpe' if period == '样本内' else 'OOS_sharpe'))]:
            # 主效应：另两因素取平均
            rows.append({'period': period, 'metric': metric_name, 'effect': '主效应 F 财务过滤',
                         'value': avg(metric_col, lambda f, t, b: f == 1) - avg(metric_col, lambda f, t, b: f == 0)})
            rows.append({'period': period, 'metric': metric_name, 'effect': '主效应 T 择时',
                         'value': avg(metric_col, lambda f, t, b: t == 1) - avg(metric_col, lambda f, t, b: t == 0)})
            rows.append({'period': period, 'metric': metric_name, 'effect': '主效应 B 板块中位数',
                         'value': avg(metric_col, lambda f, t, b: b == 1) - avg(metric_col, lambda f, t, b: b == 0)})
            # 二阶交互
            df_t1 = avg(metric_col, lambda f, t, b: f == 1 and t == 1) - avg(metric_col, lambda f, t, b: f == 0 and t == 1)
            df_t0 = avg(metric_col, lambda f, t, b: f == 1 and t == 0) - avg(metric_col, lambda f, t, b: f == 0 and t == 0)
            rows.append({'period': period, 'metric': metric_name, 'effect': '二阶交互 F×T',
                         'value': df_t1 - df_t0})
            df_b1 = avg(metric_col, lambda f, t, b: f == 1 and b == 1) - avg(metric_col, lambda f, t, b: f == 0 and b == 1)
            df_b0 = avg(metric_col, lambda f, t, b: f == 1 and b == 0) - avg(metric_col, lambda f, t, b: f == 0 and b == 0)
            rows.append({'period': period, 'metric': metric_name, 'effect': '二阶交互 F×B',
                         'value': df_b1 - df_b0})
            dt_b1 = avg(metric_col, lambda f, t, b: t == 1 and b == 1) - avg(metric_col, lambda f, t, b: t == 0 and b == 1)
            dt_b0 = avg(metric_col, lambda f, t, b: t == 1 and b == 0) - avg(metric_col, lambda f, t, b: t == 0 and b == 0)
            rows.append({'period': period, 'metric': metric_name, 'effect': '二阶交互 T×B',
                         'value': dt_b1 - dt_b0})
            # 三阶交互
            ft_b1 = (avg(metric_col, lambda f, t, b: f == 1 and t == 1 and b == 1)
                     - avg(metric_col, lambda f, t, b: f == 0 and t == 1 and b == 1)
                     - avg(metric_col, lambda f, t, b: f == 1 and t == 0 and b == 1)
                     + avg(metric_col, lambda f, t, b: f == 0 and t == 0 and b == 1))
            ft_b0 = (avg(metric_col, lambda f, t, b: f == 1 and t == 1 and b == 0)
                     - avg(metric_col, lambda f, t, b: f == 0 and t == 1 and b == 0)
                     - avg(metric_col, lambda f, t, b: f == 1 and t == 0 and b == 0)
                     + avg(metric_col, lambda f, t, b: f == 0 and t == 0 and b == 0))
            rows.append({'period': period, 'metric': metric_name, 'effect': '三阶交互 F×T×B',
                         'value': ft_b1 - ft_b0})
    return rows


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/5 加载面板、财务数据与预计算...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    fin = load_financials()
    board_all = board_of(raw['close'].columns)
    rebal_dates = rebalance_schedule(dates, START_EVAL, CFG['freq'])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    quality = financial_quality_table(fin, decision_dates, FIN_CFG, codes=raw['close'].columns)
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日，财报 {len(fin)} 行，'
          f'财务表 {quality.shape}，用时 {time.time()-t0:.1f}s', flush=True)

    print('2/5 公共因子与两套 Walk-Forward 权重...', flush=True)
    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    pool = growth_pool(raw['close'].columns)
    pool_cols = pool[pool].index

    comps, benches, timings = {}, {}, {}
    # 主策略
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_m = walk_forward_weights(ic_m, decision_dates, dates, CFG['hold'], WF_CFG)
    comps['main'] = composite_score(z, wf_m)
    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, {}, pool=None)
    benches['main'] = bench_m
    timings['main'] = timing_signal(CFG['market_timing'], bench_m, CFG)[0]
    # 成长策略
    ic_g = factor_ic_table(f, raw, rebal_dates, GROWTH_CFG['hold'], cols=pool_cols)
    wf_g = walk_forward_weights(ic_g, decision_dates, dates, GROWTH_CFG['hold'], GROWTH_WF_CFG)
    comps['growth'] = composite_score(z, wf_g)
    bench_g, _ = equal_weight_bench(raw, inst, GROWTH_CFG, dates, {}, pool=pool)
    benches['growth'] = bench_g
    timings['growth'] = timing_signal(GROWTH_CFG['market_timing'], bench_g, GROWTH_CFG)[0]
    print(f'  公共计算完成，用时 {time.time()-t0:.1f}s', flush=True)

    out = {'data_range': [str(dates[0].date()), str(dates[-1].date())],
           'latest_date': str(last.date()), 'n_rebal': len(rebal_dates),
           'combos': [{'F': a, 'T': b, 'B': c} for a, b, c in COMBOS], 'strategies': {}}

    for strat in ['main', 'growth']:
        print(f'3/5 [{strat}] 2×2×2 全组合回测...', flush=True)
        base_cfg = dict(CFG if strat == 'main' else GROWTH_CFG)
        comp = comps[strat]
        u_cache = {}
        pool_arg = None if strat == 'main' else pool
        timing_ok = timings[strat]
        bench_nav = benches[strat]
        rows, navs = [], {}
        rets = {}
        for F, T, B in COMBOS:
            cfg = dict(base_cfg, board_rel_high_vol=bool(B))
            q = quality if F else None
            sigs = {}
            cand_counts = []
            for d in rebal_dates:
                if T and not bool(timing_ok.get(d, False)):
                    continue
                cand = select_stocks(d, raw, f, z, comp, inst, cfg, mode='main',
                                     u_cache=u_cache, pool=pool_arg, quality=q)
                cand_counts.append(len(cand))
                if len(cand) >= cfg['min_stocks']:
                    sigs[d] = list(cand.index)
            s = simulate(sigs, raw, dates, cfg)
            p = seg_perf(s['nav'], s['daily_ret'], f'{strat}_F{F}T{T}B{B}')
            p.update({'F': F, 'T': T, 'B': B, 'code': f'F{F}T{T}B{B}',
                      'n_periods': len(sigs), 'turnover': s['turnover'],
                      'avg_candidates': float(np.mean(cand_counts)) if cand_counts else 0.0,
                      'empty_candidate_dates': int(sum(1 for x in cand_counts if x < cfg['min_stocks']))})
            mix = {}
            for rec in s['positions']:
                for b, n in board_all.reindex(rec['codes']).fillna('其他').value_counts().items():
                    mix[b] = mix.get(b, 0) + int(n)
            tot = sum(mix.values()) or 1
            p['board_mix'] = {k: round(v / tot, 4) for k, v in mix.items()}
            rows.append(p)
            navs[p['code']] = s['daily_ret']
            rets[p['code']] = s['daily_ret']
        df = pd.DataFrame(rows)
        df.to_csv(os.path.join(OUT_DIR, f'factorial_{strat}.csv'), index=False)
        pd.DataFrame(rets).to_csv(os.path.join(OUT_DIR, f'daily_{strat}.csv'), index_label='date')
        effects = compute_effects(df)
        pd.DataFrame(effects).to_csv(os.path.join(OUT_DIR, f'effects_{strat}.csv'), index=False)
        itests = interaction_tests(rets, hold=CFG['hold'])
        pd.DataFrame(itests).to_csv(os.path.join(OUT_DIR, f'interaction_tests_{strat}.csv'), index=False)

        # Newey-West 稳健 t 值：现行全开 (1,1,1) 相对逐一关闭单个规则
        full = navs['F1T1B1']
        nw = {}
        for variant, desc in [('F0T1B1', '关闭财务过滤'), ('F1T0B1', '关闭择时'),
                              ('F1T1B0', '关闭板块中位数'), ('F0T0B0', '三项全关')]:
            mu, t = nw_tstat(full, navs[variant], lag=CFG['hold'])
            nw[variant] = {'desc': desc, 'daily_diff': mu, 'annual_diff_approx': mu * 242, 't_nw10': t}
        print('  code       年化     夏普    最大回撤   IS年化   OOS年化  OOS夏普  期数  换手', flush=True)
        for _, r in df.iterrows():
            print(f'  {r["code"]:10s} {r["annual_return"]:7.2%} {r["sharpe"]:6.2f} {r["max_drawdown"]:8.2%} '
                  f'{r["IS_annual"]:8.2%} {r["OOS_annual"]:8.2%} {r["OOS_sharpe"]:7.2f} '
                  f'{int(r["n_periods"]):4d} {r["turnover"]:6.1%}', flush=True)
        print('  --- 主效应 / 交互（全样本年化，pp）---', flush=True)
        for e in effects:
            if e['period'] == '全样本' and e['metric'] == '全样本·年化':
                print(f'  {e["effect"]:20s} {e["value"]*100:+7.2f}pp', flush=True)
        print('  --- NW(10) 稳健性：现行全开 vs 关闭单项 ---', flush=True)
        for k, v in nw.items():
            print(f'  {k} {v["desc"]:14s} 日差 {v["daily_diff"]*1e4:+7.2f}bp  t={v["t_nw10"]:+6.2f}', flush=True)
        print('  --- 主效应 / 交互效应的 NW(10) t 值（年化差 pp）---', flush=True)
        for it in itests:
            print(f'  [{it["period"]}] {it["effect"]:18s} {it["annual_diff"]*100:+7.2f}pp  t={it["t_nw10"]:+6.2f}', flush=True)
        out['strategies'][strat] = {
            'factorial': rows, 'effects': effects, 'nw_vs_full': nw,
            'interaction_tests': itests,
            'timing_exposure': float(timing_ok.reindex(rebal_dates).fillna(False).mean()),
            'timing_kind': base_cfg['market_timing'],
            'bench_annual': performance(bench_nav, bench_nav.pct_change().dropna())['annual_return'],
            'board_mix_full': df[df.code == 'F1T1B1'].iloc[0]['board_mix'],
        }

    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2, default=str)
    print(f'\n交互检验完成，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
