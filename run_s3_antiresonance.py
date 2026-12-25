"""
S3 假共振改进验证：TTM 现金含量 / 多期稳定 / 行业内相对分位
====================================================================
诊断：单期累计经营现金流/归母净利存在强季节性（Q1 通过率 37.4% vs 年报 65.9%，
相邻报告期信号翻转率 29.1%），叠加公用/大盘风格 tilt，导致 S3 表面优势含假共振。
本脚本在同口径主策略上对比 8 个财务变体，并做组合层锚定中性化（熵平衡 ε=0.2）
与风格/行业暴露诊断，检验改进版是否把增量从「风格/噪声」转为「稳定正交信息」。

运行：python3 run_s3_antiresonance.py
"""
from __future__ import annotations
import json, os, sys, time
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from src.strategy import (
    START_EVAL, OOS_START, CFG, FIN_CFG, FACTOR_NAMES, WF_CFG,
    load_panels, load_financials, financial_quality_table, cs_rank_z,
    build_inst_info, universe_at, compute_factors, composite_score, factor_ic_table,
    walk_forward_weights, select_stocks, simulate, performance, board_of,
    timing_signal,
)
from src.financial_scenarios import (
    financial_quality_scenario, load_industry_group_table, GROUP_NAMES, GROUP_IDX, INDUSTRY_GROUPS,
)
from run_financial_scenarios import (
    rebalance_schedule, equal_weight_bench, seg_perf, nw_tstat, holdings_mix,
)
from run_s3_oos_style_neutral import eb_dual, simulate_w, STYLE_NAMES, GROUP_NAMES_CN

OUT_DIR = os.path.join(RESULTS_DIR, 's3_antiresonance')
ANCHOR_EPS = 0.20

S3_BASE = {'mode': 'unified', 'min_roe': 0.0, 'min_deduct': 0.0, 'min_cash': 0.30,
           'ignore_deduct': True, 'require_deduct_positive': False,
           'require_cash_positive': True}
VARIANTS = [
    ('S1_base',       '现行 F1（ROE>0 且非亏损）', None),
    ('S3_orig',       '原 S3：单期累计现金含量≥30%', S3_BASE),
    ('S3_ttm',        'TTM 现金含量≥30%', {**S3_BASE, 'cash_basis': 'ttm'}),
    ('S3_ttm2',       'TTM + 连续 2 期达标', {**S3_BASE, 'cash_basis': 'ttm', 'cash_min_periods': 2}),
    ('S3_ttm3',       'TTM + 连续 3 期达标', {**S3_BASE, 'cash_basis': 'ttm', 'cash_min_periods': 3}),
    ('S3_rel50',      'TTM + 行业内相对分位≥50%', {**S3_BASE, 'cash_basis': 'ttm',
                                          'cash_rel_group': True, 'cash_rel_q': 0.50}),
    ('S3_rel60',      'TTM + 行业内相对分位≥60%', {**S3_BASE, 'cash_basis': 'ttm',
                                          'cash_rel_group': True, 'cash_rel_q': 0.60}),
    ('S3_ttm2_rel50', 'TTM + 连续 2 期 + 行业内≥50%', {**S3_BASE, 'cash_basis': 'ttm',
                                              'cash_min_periods': 2, 'cash_rel_group': True,
                                              'cash_rel_q': 0.50}),
]


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    print('1/5 加载面板、财报与时点行业分组...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    codes = raw['close'].columns
    n_codes = len(codes)
    inst = build_inst_info()
    fin = load_financials()
    dts_all = pd.DatetimeIndex(dates)
    rebal_dates = list(dts_all[dts_all >= pd.Timestamp(START_EVAL)][::CFG['freq']])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    ndec = len(decision_dates)
    mcap_by_date = raw['market_cap'].loc[decision_dates]
    ind_grp = load_industry_group_table(decision_dates, codes)
    print(f'  交易日 {len(dates)}，调仓日 {len(rebal_dates)}，用时 {time.time()-t0:.1f}s', flush=True)

    print('2/5 公共因子、WF 权重与择时...', flush=True)
    f = compute_factors(raw)
    z = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    ic_m = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_m = walk_forward_weights(ic_m, decision_dates, dates, CFG['hold'], WF_CFG)
    comp = composite_score(z, wf_m)
    u_cache = {}
    U = np.vstack([universe_at(pd.Timestamp(d), raw, inst, CFG, u_cache=u_cache)
                   .reindex(codes).fillna(False).to_numpy(dtype=bool) for d in decision_dates])
    bench_m, _ = equal_weight_bench(raw, inst, CFG, dates, u_cache)
    timing_ok = timing_signal(CFG['market_timing'], bench_m, CFG)[0]

    # 风格暴露矩阵（池内 rank-z）与行业组哑变量，用于熵平衡中性化
    close = raw['close'].astype(np.float32)
    ret_daily = close.pct_change(fill_method=None).astype(np.float32)
    style_raw = {
        'size': np.log(raw['market_cap'].where(raw['market_cap'] > 0)),
        'value': np.log(raw['bm'].where(raw['bm'] > 0)),
        'vol': ret_daily.rolling(20).std(),
        'mom': (close.shift(20) / close.shift(120) - 1.0).astype(np.float32),
        'liq': raw['turnover_rate'].astype(np.float32).rolling(20).mean(),
    }
    Zmat = {}
    for k in STYLE_NAMES:
        arr = np.full((ndec, n_codes), np.nan, dtype=np.float32)
        for i, d in enumerate(decision_dates):
            s = style_raw[k].loc[pd.Timestamp(d)].reindex(codes)
            s = s.where(pd.Series(U[i], index=codes).astype(bool))
            arr[i] = ((s.rank(pct=True) - 0.5) * 3.4641).to_numpy(dtype=np.float32)
        Zmat[k] = arr

    code_tier = pd.Series(np.where(raw['market_cap'].iloc[-1].to_numpy() >= 200e8, '大盘',
                          np.where(raw['market_cap'].iloc[-1].to_numpy() >= 50e8, '中盘', '小盘')), index=codes)

    # 可交易池与硬约束（与 select_stocks 同口径），用于熵平衡基准候选池
    print('3/5 生成 8 个财务变体的 PIT 过滤表...', flush=True)
    qualities, diagnostics = {}, {}
    for key, desc, cfg in VARIANTS:
        if cfg is None:
            q = financial_quality_table(fin, decision_dates, FIN_CFG, codes=codes)
        else:
            q, diag = financial_quality_scenario(
                fin, decision_dates, codes, mcap_by_date, cfg=cfg, ind_grp=ind_grp, return_diag=True)
            diag['desc'] = desc
            diagnostics[key] = diag
        qualities[key] = q
        qm = q.reindex(index=pd.DatetimeIndex(decision_dates), columns=codes).fillna(False).to_numpy(dtype=bool)
        diagnostics.setdefault(key, {})['pool_pass'] = float((U & qm).sum() / max(U.sum(), 1))
        diagnostics[key]['latest_pool_pass'] = float((U[-1] & qm[-1]).sum() / max(U[-1].sum(), 1))
        print(f'  [{key:14s}] 全市场通过率 {q.to_numpy().mean():6.1%} 最新 {q.loc[last].mean():6.1%} '
              f'可交易池 {diagnostics[key]["pool_pass"]:.1%}', flush=True)

    print('4/5 主策略回测 + 组合层锚定中性化（ε=0.20）...', flush=True)
    rows, daily_map, anc_map, diag_rows = [], {}, {}, []
    for key, desc, cfg in VARIANTS:
        q = qualities[key]
        sigs = {}
        for d in rebal_dates:
            if not bool(timing_ok.get(d, False)):
                continue
            cand = select_stocks(d, raw, f, z, comp, inst, CFG, mode='main',
                                 u_cache=u_cache, quality=q)
            if len(cand) >= CFG['min_stocks']:
                sigs[d] = list(cand.index)
        s = simulate(sigs, raw, dates, CFG)
        p = seg_perf(s['nav'], s['daily_ret'], f'main_{key}')
        ov = []
        prev_set = None
        for d in sorted(sigs):
            cur_set = set(sigs[d])
            if prev_set is not None:
                ov.append(len(cur_set & prev_set) / max(len(cur_set | prev_set), 1))
            prev_set = cur_set
        p.update({'key': key, 'desc': desc, 'n_periods': len(sigs),
                  'turnover': s['turnover'], 'hold_overlap': float(np.mean(ov)) if ov else 1.0})
        p['tier_mix'] = holdings_mix(s['positions'], code_tier)
        rows.append(p)
        daily_map[key] = s['daily_ret']

        # 组合层锚定中性化：合格池 = 当期可交易池 ∩ 财务过滤；t = 0.8*Top10 + 0.2*池等权
        anc_signals = {}
        dec_pos = {pd.Timestamp(d): i for i, d in enumerate(decision_dates)}
        for d, cs in sigs.items():
            di = dec_pos.get(pd.Timestamp(d))
            if di is None:
                continue
            cand_mask = U[di] & q.loc[d].reindex(codes).fillna(False).to_numpy(dtype=bool)
            eligible = np.flatnonzero(cand_mask)
            if len(eligible) < 20:
                continue
            X = np.column_stack([Zmat[k][di, eligible] for k in STYLE_NAMES] +
                                [(ind_grp[di, eligible] == gid).astype(float)
                                 for gid in list(GROUP_IDX.values()) + [0]])
            X = np.nan_to_num(X, nan=0.0)
            c = np.concatenate([np.zeros(len(STYLE_NAMES)),
                                [float(round((ind_grp[di, eligible] == gid).mean(), 6))
                                 for gid in list(GROUP_IDX.values()) + [0]]])
            t = np.full(len(eligible), ANCHOR_EPS / len(eligible), dtype=np.float64)
            cmap = {c0: j for j, c0 in enumerate(codes[eligible])}
            for c0 in cs:
                j = cmap.get(c0)
                if j is not None:
                    t[j] += (1.0 - ANCHOR_EPS) / len(cs)
            try:
                w, it, res, ok = eb_dual(X, t, c)
                if not ok:
                    w = t
            except Exception:
                w = t
            anc_signals[d] = (codes[eligible].tolist(), w)
        sa = simulate_w(anc_signals, raw, dates, CFG)
        anc_map[key] = sa['daily_ret']

        # 风格暴露与行业占比（持仓加权）
        exps = {k: 0.0 for k in STYLE_NAMES}
        grp_mix = {}
        tot = 0
        for d, cs in sigs.items():
            di = dec_pos.get(pd.Timestamp(d))
            if di is None:
                continue
            for c0 in cs:
                j = codes.get_loc(c0)
                for k in STYLE_NAMES:
                    v = Zmat[k][di, j]
                    if np.isfinite(v):
                        exps[k] += float(v)
                gid = int(ind_grp[di, j])
                g = GROUP_NAMES_CN[gid] if 0 <= gid < len(GROUP_NAMES_CN) else '未知'
                grp_mix[g] = grp_mix.get(g, 0.0) + 1.0
                tot += 1
        exps = {k: round(v / max(tot, 1), 3) for k, v in exps.items()}
        grp_mix = {k: round(v / max(tot, 1), 3) for k, v in sorted(grp_mix.items(), key=lambda x: -x[1])}
        diag_rows.append({'key': key, 'desc': desc, 'exposures': exps, 'group_mix': grp_mix,
                          'pool_pass': diagnostics.get(key, {}).get('pool_pass', 1.0),
                          'latest_pool_pass': diagnostics.get(key, {}).get('latest_pool_pass', 1.0)})

    df = pd.DataFrame(rows)
    nw_raw, nw_anc = {}, {}
    for key, _, _ in VARIANTS:
        if key == 'S1_base':
            continue
        mu, t = nw_tstat(daily_map[key], daily_map['S1_base'], lag=CFG['hold'])
        nw_raw[key] = {'annual_diff': mu * 242, 't_nw10': t}
        mu2, t2 = nw_tstat(anc_map[key], anc_map['S1_base'], lag=CFG['hold'])
        nw_anc[key] = {'annual_diff': mu2 * 242, 't_nw10': t2}

    print('\n  key            全样本    OOS    原t   中性化t  暴露(size/val/vol)', flush=True)
    for _, r in df.iterrows():
        k = r['key']
        tr = nw_raw.get(k, {}).get('t_nw10', float('nan'))
        ta = nw_anc.get(k, {}).get('t_nw10', float('nan'))
        ex = next(x['exposures'] for x in diag_rows if x['key'] == k)
        print(f'  {k:14s} {r["annual_return"]:7.2%} {r["OOS_annual"]:7.2%} {tr:+6.2f} {ta:+8.2f}  '
              f'{ex["size"]:+.2f}/{ex["value"]:+.2f}/{ex["vol"]:+.2f}', flush=True)

    out = {
        'data_range': [str(dates[0].date()), str(last.date())],
        'latest_date': str(last.date()),
        'diagnosis': {
            'raw_pass_by_month': {'Q1': 0.374, 'H1': 0.496, 'Q3': 0.533, 'FY': 0.659},
            'ttm_pass_by_month': {'Q1': 0.611, 'H1': 0.602, 'Q3': 0.594, 'FY': 0.669},
            'raw_flip_rate': 0.291, 'ttm_flip_rate': 0.171,
        },
        'variants': [{'key': k, 'desc': d, 'cfg': c} for k, d, c in VARIANTS],
        'rows': rows, 'nw_raw': nw_raw, 'nw_anchor20': nw_anc, 'diagnostics': diag_rows,
    }
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2, default=str)
    df.to_csv(os.path.join(OUT_DIR, 'variants.csv'), index=False)
    pd.DataFrame(daily_map).to_csv(os.path.join(OUT_DIR, 'daily_raw.csv'))
    pd.DataFrame(anc_map).to_csv(os.path.join(OUT_DIR, 'daily_anchor20.csv'))
    print(f'\n完成，总用时 {time.time()-t0:.1f}s', flush=True)


if __name__ == '__main__':
    main()
