"""
PIT 财务质量场景化检验：扣非净利润 / 经营现金流 / ROE 阈值（分行业与市值）
====================================================================
在完全相同的行情、8 因子、Walk-Forward 权重、择时与交易成本口径下，
比较无过滤、现行过滤、单字段增量、统一阈值、仅行业、仅市值、行业×市值完整场景及其严格度变体。

运行：python3 run_financial_scenarios.py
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
    START_EVAL, IS_END, OOS_START, CFG, GROWTH_CFG, GROWTH_WF_CFG, FIN_CFG,
    FACTOR_NAMES, WF_CFG, load_panels, load_financials, financial_quality_table,
    cs_rank_z, build_inst_info, universe_at, compute_factors, composite_score,
    factor_ic_table, walk_forward_weights, select_stocks, simulate, performance,
    yearly_returns, board_of, growth_pool, timing_signal,
)
from src.financial_scenarios import (
    financial_quality_scenario, load_industry_group_table, INDUSTRY_GROUPS,
    GROUP_NAMES, GROUP_IDX, TIER_NAMES, INDUSTRY_BASE, TIER_ADJ,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'financial_scenarios')

# 场景定义：None 表示无财务过滤；dict 为 financial_quality_scenario 的 cfg
SCENARIOS = [
    ('S0_none',        '无财务过滤', None),
    ('S1_base',        '现行(ROE>0且非亏损)', {'mode': 'base'}),
    ('S2_deduct',      '+扣非>0且扣非占比≥50%', {'mode': 'unified', 'min_roe': 0.0,
                                          'min_deduct': 0.50, 'min_cash': None,
                                          'ignore_cash': True}),
    ('S3_cash',        '+经营现金流>0且现金含量≥30%', {'mode': 'unified', 'min_roe': 0.0,
                                              'min_deduct': 0.0, 'min_cash': 0.30,
                                              'ignore_deduct': True, 'require_deduct_positive': False,
                                              'require_cash_positive': True}),
    ('S4_unified',     '统一阈值(ROE≥5%/扣非≥70%/现金≥50%)',
     {'mode': 'unified', 'min_roe': 0.05, 'min_deduct': 0.70, 'min_cash': 0.50}),
    ('S5_industry',    '仅行业场景', {'mode': 'industry'}),
    ('S6_mcap',        '仅市值场景', {'mode': 'mcap'}),
    ('S7_scenario',    '行业×市值完整场景(主推)', {'mode': 'scenario'}),
    ('S8_scen_loose',  '完整场景·宽松(×0.7)', {'mode': 'scenario', 'tightness': 0.70}),
    ('S9_scen_strict', '完整场景·严格(×1.3)', {'mode': 'scenario', 'tightness': 1.30}),
    ('S10_no_cash',    '完整场景·豁免现金含量', {'mode': 'scenario', 'ignore_cash': True}),
    ('S11_no_deduct',  '完整场景·豁免扣非约束', {'mode': 'scenario', 'ignore_deduct': True,
                                          'require_deduct_positive': False}),
    ('S12_all_pos',    '轻量排雷(扣非/现金流/ROE全为正)', {'mode': 'redflag'}),
    ('S13_flag_tier',  '分档排雷(小盘加占比/现金下限)', {'mode': 'redflag_tier'}),
]
BASE_KEY = 'S1_base'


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


def seg_perf(nav: pd.Series, daily_ret: pd.Series, label: str) -> dict:
    p = performance(nav, daily_ret, label)
    split = pd.Timestamp(OOS_START)
    for sname, sub in [('IS', nav[nav.index < split]), ('OOS', nav[nav.index >= split])]:
        q = performance(sub, sub.pct_change().dropna(), f'{label}|{sname}')
        p[f'{sname}_annual'] = q['annual_return']
        p[f'{sname}_sharpe'] = q['sharpe']
        p[f'{sname}_mdd'] = q['max_drawdown']
    return p


def holdings_mix(positions, map_series: pd.Series) -> dict:
    mix = {}
    for rec in positions:
        for b, n in map_series.reindex(rec['codes']).fillna('未知').value_counts().items():
            mix[str(b)] = mix.get(str(b), 0) + int(n)
    tot = sum(mix.values()) or 1
    return {k: round(v / tot, 4) for k, v in sorted(mix.items(), key=lambda x: -x[1])}


def run():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/4 加载面板、扩展财务与时点行业分组...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    codes = raw['close'].columns
    inst = build_inst_info()
    fin = load_financials()
    print(f'  财报 {len(fin):,} 行，扣非非空 {int(fin["deduct_net_profit"].notna().sum()):,}，'
          f'经营现金流非空 {int(fin["operate_cashflow"].notna().sum()):,}', flush=True)
    rebal_dates = rebalance_schedule(dates, START_EVAL, CFG['freq'])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    mcap_by_date = raw['market_cap'].loc[decision_dates]
    ind_grp = load_industry_group_table(decision_dates, codes)
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日；行业组覆盖 '
          f'{float((ind_grp > 0).mean()):.1%}，用时 {time.time()-t0:.1f}s', flush=True)

    print('2/4 公共因子与两套 Walk-Forward 权重...', flush=True)
    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    pool = growth_pool(codes)
    pool_cols = pool[pool].index
    comps, benches, timings = {}, {}, {}
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_m = walk_forward_weights(ic_m, decision_dates, dates, CFG['hold'], WF_CFG)
    comps['main'] = composite_score(z, wf_m)
    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, {}, pool=None)
    benches['main'] = bench_m
    timings['main'] = timing_signal(CFG['market_timing'], bench_m, CFG)[0]
    ic_g = factor_ic_table(f, raw, rebal_dates, GROWTH_CFG['hold'], cols=pool_cols)
    wf_g = walk_forward_weights(ic_g, decision_dates, dates, GROWTH_CFG['hold'], GROWTH_WF_CFG)
    comps['growth'] = composite_score(z, wf_g)
    bench_g, _ = equal_weight_bench(raw, inst, GROWTH_CFG, dates, {}, pool=pool)
    benches['growth'] = bench_g
    timings['growth'] = timing_signal(GROWTH_CFG['market_timing'], bench_g, GROWTH_CFG)[0]
    print(f'  公共计算完成，用时 {time.time()-t0:.1f}s', flush=True)

    # 生成全部场景的 PIT 布尔过滤表
    qualities, diagnostics = {}, {}
    for key, desc, cfg in SCENARIOS:
        if cfg is None:
            qualities[key] = None
            diagnostics[key] = {'pass': 1.0, 'desc': desc}
            continue
        if cfg['mode'] == 'base':
            q = financial_quality_table(fin, decision_dates, FIN_CFG, codes=codes)
            diagnostics[key] = {'pass': float(q.to_numpy().mean()), 'desc': desc,
                                'latest_pass': float(q.loc[last].mean())}
        else:
            q, diag = financial_quality_scenario(
                fin, decision_dates, codes, mcap_by_date, cfg=cfg,
                ind_grp=ind_grp, return_diag=True)
            diag['desc'] = desc
            diag['latest_pass'] = float(q.loc[last].mean())
            diagnostics[key] = diag
        qualities[key] = q
        print(f'  [{key:15s}] 平均通过率 {float(q.to_numpy().mean()):6.1%}，'
              f'最新 {float(q.loc[last].mean()):6.1%}', flush=True)

    # 可交易池口径的通过率诊断（更贴近实际筛选强度）
    u_cache = {}
    u_rebal = {d: universe_at(d, raw, inst, CFG, u_cache=u_cache) for d in rebal_dates}
    u_last = universe_at(last, raw, inst, CFG, u_cache=u_cache)
    for key, q in qualities.items():
        if q is None:
            diagnostics[key]['pool_pass'] = 1.0
            diagnostics[key]['latest_pool_pass'] = 1.0
            continue
        diagnostics[key]['pool_pass'] = float(np.mean([
            float((u_rebal[d] & q.loc[d].reindex(u_rebal[d].index).fillna(False)).sum())
            / max(int(u_rebal[d].sum()), 1) for d in rebal_dates]))
        diagnostics[key]['latest_pool_pass'] = float(
            (u_last & q.loc[last].reindex(u_last.index).fillna(False)).sum()
            / max(int(u_last.sum()), 1))

    out = {
        'data_range': [str(dates[0].date()), str(last.date())],
        'n_dates': len(dates), 'n_rebal': len(rebal_dates),
        'latest_date': str(last.date()), 'base_key': BASE_KEY,
        'scenarios': [{'key': k, 'desc': d, 'cfg': c} for k, d, c in SCENARIOS],
        'thresholds': {
            'industry_base': INDUSTRY_BASE,
            'tier_adj': TIER_ADJ,
            'group_names': GROUP_NAMES,
            'tier_names': TIER_NAMES,
        },
        'diagnostics': diagnostics, 'strategies': {},
    }

    grp_code_to_name = {}
    con = None
    from src.storage import DataStore
    store = DataStore()
    try:
        con = store.connect()
        h = con.execute('SELECT DISTINCT substr(industry_code,1,2) AS l1 FROM industry_history').fetchall()
        for (l1,) in h:
            grp_code_to_name[l1] = GROUP_NAMES.get(INDUSTRY_GROUPS.get(l1, 'OTHER'), '未知')
    finally:
        store.close()
    grp_all = pd.Series(codes.astype(str).map(lambda x: grp_code_to_name.get(x[:2], '未知')), index=codes)
    code_tier = pd.Series(np.where(raw['market_cap'].iloc[-1].to_numpy() >= 200e8, '大盘',
                          np.where(raw['market_cap'].iloc[-1].to_numpy() >= 50e8, '中盘', '小盘')),
                          index=codes)

    for strat in ['main', 'growth']:
        print(f'3/4 [{strat}] {len(SCENARIOS)} 个财务场景回测...', flush=True)
        base_cfg = dict(CFG if strat == 'main' else GROWTH_CFG)
        comp = comps[strat]
        pool_arg = None if strat == 'main' else pool
        timing_ok = timings[strat]
        s_cache = {}
        rows, navs, nav_curves = [], {}, {}
        for key, desc, cfg in SCENARIOS:
            q = qualities[key]
            sigs = {}
            for d in rebal_dates:
                if not bool(timing_ok.get(d, False)):
                    continue
                cand = select_stocks(d, raw, f, z, comp, inst, base_cfg, mode='main',
                                     u_cache=s_cache, pool=pool_arg, quality=q)
                if len(cand) >= base_cfg['min_stocks']:
                    sigs[d] = list(cand.index)
            s = simulate(sigs, raw, dates, base_cfg)
            p = seg_perf(s['nav'], s['daily_ret'], f'{strat}_{key}')
            p.update({'key': key, 'desc': desc, 'n_periods': len(sigs),
                      'turnover': s['turnover']})
            p['group_mix'] = holdings_mix(s['positions'], grp_all)
            p['tier_mix'] = holdings_mix(s['positions'], code_tier)
            rows.append(p)
            navs[key] = s['daily_ret']
            if key in ('S0_none', 'S1_base', 'S4_unified', 'S7_scenario'):
                nav_curves[key] = s['nav']
        if strat == 'main':
            pd.DataFrame(nav_curves).to_csv(os.path.join(OUT_DIR, 'nav_main.csv'))
            pd.DataFrame({'date': [str(d.date()) for d in nav_curves['S1_base'].index]}).to_csv(
                os.path.join(OUT_DIR, 'nav_dates.csv'), index=False)
        df = pd.DataFrame(rows)
        df.to_csv(os.path.join(OUT_DIR, f'{strat}_scenarios.csv'), index=False)
        base_nav = navs[BASE_KEY]
        nw = {}
        for key, _, _ in SCENARIOS:
            if key == BASE_KEY:
                continue
            mu, t = nw_tstat(navs[key], base_nav, lag=CFG['hold'])
            nw[key] = {'daily_diff': mu, 'annual_diff_approx': mu * 242, 't_nw10': t}
        print('  key            年化     夏普    回撤     IS年化   OOS年化  OOS夏普  期数  换手  t(vs现行)', flush=True)
        for _, r in df.iterrows():
            tv = nw.get(r['key'], {}).get('t_nw10', np.nan)
            print(f'  {r["key"]:15s} {r["annual_return"]:7.2%} {r["sharpe"]:6.2f} {r["max_drawdown"]:8.2%} '
                  f'{r["IS_annual"]:8.2%} {r["OOS_annual"]:8.2%} {r["OOS_sharpe"]:7.2f} '
                  f'{int(r["n_periods"]):4d} {r["turnover"]:6.1%} {tv:+6.2f}', flush=True)
        # 最新交易日候选清单（现行 vs 主推场景）
        latest = {}
        for key in (BASE_KEY, 'S7_scenario', 'S0_none'):
            cand = select_stocks(last, raw, f, z, comp, inst, base_cfg, mode='main',
                                 u_cache=s_cache, pool=pool_arg, quality=qualities[key])
            latest[key] = cand.reset_index().to_dict('records') if not cand.empty else []
        out['strategies'][strat] = {
            'rows': rows, 'nw_vs_base': nw, 'latest': latest,
            'bench_annual': performance(benches[strat], benches[strat].pct_change().dropna())['annual_return'],
        }

    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2, default=str)
    print(f'\n场景化检验完成，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    run()
