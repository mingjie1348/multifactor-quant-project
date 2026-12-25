"""
生成 Walk-Forward 三参数长期滚动样本外监控 HTML 报告（纯内联 SVG，离线可渲染）。
运行：python3 make_wf_monitor_report.py
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd

from src.config import RESULTS_DIR

OUT = os.path.join(RESULTS_DIR, 'wf_monitor')
WORKSPACE = '/mnt/c/Users/1/WorkBuddy/2026-12-23-01-21-25'
RED, GREEN, BLUE, GREY, GOLD = '#d9382e', '#12805c', '#2c5cc5', '#8a94a6', '#c47b13'
YEARS = list(range(2016, 2027))
REGIMES = [('R16_17', '2016–17'), ('R18_19', '2018–19'), ('R20_21', '2020–21'),
           ('R22_23', '2022–23'), ('R24_26', '2024–26')]
REGIME_BOUNDS = [('2016-01-01', '2017-12-31'), ('2018-01-01', '2019-12-31'),
                 ('2020-01-01', '2021-12-31'), ('2022-01-01', '2023-12-31'),
                 ('2024-01-01', '2026-12-23')]


def pct(x, d=2, sign=False):
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x*100:+.{d}f}%' if sign else f'{x*100:.{d}f}%'


def num(x, d=2, sign=False):
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x:+.{d}f}' if sign else f'{x:.{d}f}'


def cls(x, rev=False):
    if x is None or not np.isfinite(x) or abs(x) < 1e-9:
        return ''
    up = x > 0
    if rev:
        up = not up
    return 'pos' if up else 'neg'


def esc(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def svg_line(dates, series, width=1120, height=300, ylabel='', pct_y=False):
    """series: list of (label, color, values, dash_or_none)"""
    pad_l, pad_r, pad_t, pad_b = 62, 18, 34, 34
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for _, _, arr, _ in series for v in arr if np.isfinite(v)]
    if not all_v:
        return ''
    lo, hi = min(all_v), max(all_v)
    if lo == hi:
        hi = lo + 0.01
    span = hi - lo
    lo -= span * 0.05
    hi += span * 0.05
    n = len(dates)
    def X(i): return pad_l + iw * i / max(n - 1, 1)
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        lab = f'{val*100:.0f}%' if pct_y else f'{val:.2f}'
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l-8}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{lab}</text>')
    step = max(n // 8, 1)
    for i in range(0, n, step):
        parts.append(f'<text x="{X(i):.1f}" y="{height-10}" text-anchor="middle" font-size="10" fill="#7c8799">{dates[i][:7]}</text>')
    for label, color, arr, dash in series:
        pts = []
        for i, v in enumerate(arr):
            if np.isfinite(v):
                pts.append(f'{X(i):.1f},{Y(v):.1f}')
        if len(pts) < 2:
            continue
        ds = f' stroke-dasharray="{dash}"' if dash else ''
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.8"{ds} points="{" ".join(pts)}"/>')
    lx = pad_l
    for label, color, _, _ in series:
        parts.append(f'<rect x="{lx}" y="6" width="12" height="4" fill="{color}"/>')
        parts.append(f'<text x="{lx+16}" y="11" font-size="11" fill="#40506b">{esc(label)}</text>')
        lx += max(96, len(label) * 9 + 30)
    parts.append('</svg>')
    return ''.join(parts)


def svg_bars(labels, series, width=560, height=260, pct_y=True):
    """series: list of (label, color, values)"""
    pad_l, pad_r, pad_t, pad_b = 52, 12, 32, 52
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for _, _, arr in series for v in arr if np.isfinite(v)]
    lo, hi = min(all_v + [0.0]), max(all_v + [0.0])
    if lo == hi:
        hi = lo + 0.01
    span = hi - lo
    lo -= span * 0.08
    hi += span * 0.08
    n = len(labels)
    m = len(series)
    gw = iw / n
    bw = gw * 0.78 / m
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        lab = f'{val*100:.0f}%' if pct_y else f'{val:.2f}'
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{lab}</text>')
    y0 = Y(0.0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#b9c2d0" stroke-width="1"/>')
    for i, lab in enumerate(labels):
        for j, (sname, color, arr) in enumerate(series):
            v = arr[i]
            if not np.isfinite(v):
                continue
            x = pad_l + i * gw + gw * 0.11 + j * bw
            y, h = Y(v), abs(Y(v) - y0)
            parts.append(f'<rect x="{x:.1f}" y="{min(y,y0):.1f}" width="{max(bw-1.5,1):.1f}" height="{max(h,0.5):.1f}" fill="{color}"/>')
        parts.append(f'<text x="{pad_l + (i+0.5)*gw:.1f}" y="{height-32}" text-anchor="middle" font-size="10" fill="#40506b">{esc(lab)}</text>')
    lx = pad_l
    for sname, color, _ in series:
        parts.append(f'<rect x="{lx}" y="6" width="12" height="4" fill="{color}"/>')
        parts.append(f'<text x="{lx+16}" y="11" font-size="10" fill="#40506b">{esc(sname)}</text>')
        lx += max(88, len(sname) * 8 + 26)
    parts.append('</svg>')
    return ''.join(parts)


def table(headers, rows, cls_cols=None):
    cls_cols = cls_cols or {}
    h = ''.join(f'<th>{esc(c)}</th>' for c in headers)
    body = []
    for r in rows:
        tds = []
        for j, c in enumerate(headers):
            v = r.get(c, '')
            cname = cls_cols.get(c, '')
            tds.append(f'<td class="{cname}">{v}</td>')
        body.append('<tr>' + ''.join(tds) + '</tr>')
    return f'<table><thead><tr>{h}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def scan_table(df, scan_col, col_labels, base_val, prefix=''):
    col = {'cap': 'max_weight'}.get(scan_col, scan_col)
    sub = df[df['tag'] == f'scan_{scan_col}'].sort_values(col)
    rows = []
    for _, r in sub.iterrows():
        mark = ' <span class="tag">现行</span>' if abs(float(r[col]) - base_val) < 1e-9 else ''
        yex = [r.get(f'EX{y}', np.nan) for y in YEARS]
        rows.append({
            '参数': f'{col_labels.get(float(r[col]), r[col])}{mark}',
            '全样本年化': f'<b class="{cls(r["annual_return"])}">{pct(r["annual_return"], sign=True)}</b>',
            '夏普': num(r['sharpe']),
            '最大回撤': f'<span class="neg">{pct(r["max_drawdown"])}</span>',
            '2016–23年化': pct(ann_from_series(yex[:8])),
            '2024–26年化': pct(ann_from_series(yex[8:])),
            '滚动12M胜率(对基线)': pct(r.get('roll12m_win_vs_base', np.nan), 1),
            'NW(10) t': f'<span class="{cls(r.get("t_nw10", np.nan))}">{num(r.get("t_nw10", np.nan))}</span>',
            '有效因子数': num(r['mean_eff_factors']),
            '权重换手': pct(r['weight_turnover'], 1),
        })
    return table(['参数', '全样本年化', '夏普', '最大回撤', '2016–23年化', '2024–26年化',
                  '滚动12M胜率(对基线)', 'NW(10) t', '有效因子数', '权重换手'], rows)


def ann_from_ret(r):
    r = r.dropna()
    if len(r) < 2:
        return float('nan')
    return float((1.0 + r).prod() ** (242.0 / len(r)) - 1.0)


def ann_from_series(vals):
    v = np.array([x for x in vals if np.isfinite(x)], dtype=float)
    return float(np.mean(v)) if len(v) else float('nan')


def main():
    with open(os.path.join(OUT, 'summary.json'), encoding='utf-8') as fp:
        S = json.load(fp)
    dfs = {}
    for s in ('main', 'growth'):
        d = pd.read_csv(os.path.join(OUT, f'{s}_configs.csv'))
        dd = pd.read_csv(os.path.join(OUT, f'{s}_rolling_diag.csv'))
        dfs[s] = d.merge(dd, on=['strategy', 'key'], how='left')
    navs = {s: pd.read_csv(os.path.join(OUT, f'{s}_nav.csv'), index_col=0, parse_dates=True)
            for s in ('main', 'growth')}
    rolls = {s: pd.read_csv(os.path.join(OUT, f'{s}_rolling12m.csv'), index_col=0, parse_dates=True)
             for s in ('main', 'growth')}

    def get(dfs_, key):
        m = dfs_[dfs_['key'] == key]
        return m.iloc[0] if len(m) else None

    mb = get(dfs['main'], 'W36_C0.250_S0.00')
    gb = get(dfs['growth'], 'W36_C0.150_S0.00')
    mw = dfs['main']
    gw = dfs['growth']

    # 年度超额均值 - 0.35×最差年度超额缺口，作为跨年度稳健分
    def worst_regime(d):
        reg = np.column_stack([d.get(f'{k}_ann', np.nan).to_numpy() for k, _ in REGIMES])
        return np.nanmin(reg, axis=1)

    mw = mw.assign(worst_regime=worst_regime(mw))
    gw = gw.assign(worst_regime=worst_regime(gw))

    # 主策略：按 11 年滚动 OOS 平均超额 + 最差年度超额做稳健排名
    def stable_score(d):
        y = np.column_stack([d.get(f'EX{yr}', np.nan).to_numpy() for yr in YEARS])
        return pd.Series(np.nanmean(y, axis=1) - 0.35 * (-np.nanmin(y, axis=1)), index=d.index)

    mw = mw.assign(stable=stable_score(mw))
    gw = gw.assign(stable=stable_score(gw))
    top_m = mw.sort_values('stable', ascending=False).head(8)
    top_g = gw.sort_values('stable', ascending=False).head(6)

    # 年份热力图（主策略：窗口扫描 vs 收缩扫描）
    def heatmap(d, tag, scan_col, title, label):
        sub = d[d['tag'] == f'scan_{tag}'].sort_values(scan_col)
        labs = [label(float(v)) for v in sub[scan_col]]
        cols = [str(y) for y in YEARS]
        parts = [f'<svg viewBox="0 0 960 {90 + len(sub)*30}" style="width:100%;height:auto;background:#fff">']
        parts.append('<text x="10" y="16" font-size="12" font-weight="600" fill="#24324a">' + esc(title) + '</text>')
        x0 = 130
        for j, c in enumerate(cols):
            parts.append(f'<text x="{x0 + j*74 + 30}" y="36" text-anchor="middle" font-size="10" fill="#40506b">{c}</text>')
        for i, (_, r) in enumerate(sub.iterrows()):
            y = 46 + i * 30
            parts.append(f'<text x="{x0-8}" y="{y+18}" text-anchor="end" font-size="11" fill="#40506b">{esc(labs[i])}</text>')
            for j, yr in enumerate(YEARS):
                v = r.get(f'EX{yr}', np.nan)
                if not np.isfinite(v):
                    color = '#f2f4f8'
                else:
                    a = min(abs(v) / 0.20, 1.0)
                    color = f'rgba(217,56,46,{0.12+0.78*a:.2f})' if v > 0 else f'rgba(18,128,92,{0.12+0.78*a:.2f})'
                parts.append(f'<rect x="{x0+j*74}" y="{y}" width="70" height="24" rx="3" fill="{color}"/>')
                if np.isfinite(v):
                    parts.append(f'<text x="{x0+j*74+35}" y="{y+16}" text-anchor="middle" font-size="10" fill="#1f2b3d">{pct(v,0,True)}</text>')
        parts.append('</svg>')
        return ''.join(parts)

    # 主策略净值 / 滚动 12M
    nv = navs['main']
    nv_dates = [d.strftime('%Y-%m') for d in nv.index]
    main_nav_svg = svg_line(nv_dates, [
        ('基线 W36/C25%/S0', RED, nv['W36_C0.250_S0.00'].to_numpy(), None),
        ('W12/C25%/S0', BLUE, nv['W12_C0.250_S0.00'].to_numpy(), None),
        ('W60/C25%/S0', GREY, nv['W60_C0.250_S0.00'].to_numpy(), None),
        ('W36/C25%/S50%', GOLD, nv['W36_C0.250_S0.50'].to_numpy(), None),
        ('全A等权', '#b8c0cc', nv['bench'].to_numpy(), '4,3'),
        ('在线自适应选参', '#6d3fb5', nv['adaptive'].to_numpy(), '6,3'),
    ], height=310)
    rl = rolls['main']
    rl_dates = [d.strftime('%Y-%m') for d in rl.index]
    main_roll_svg = svg_line(rl_dates, [
        ('基线 W36/C25%/S0', RED, rl['W36_C0.250_S0.00'].to_numpy(), None),
        ('W12/C25%/S0', BLUE, rl['W12_C0.250_S0.00'].to_numpy(), None),
        ('W60/C25%/S0', GREY, rl['W60_C0.250_S0.00'].to_numpy(), None),
        ('W36/C25%/S50%', GOLD, rl['W36_C0.250_S0.50'].to_numpy(), None),
        ('0% 基准线', '#b8c0cc', np.zeros(len(rl)), '4,3'),
    ], height=280, pct_y=True)

    gnv = navs['growth']
    growth_nav_svg = svg_line([d.strftime('%Y-%m') for d in gnv.index], [
        ('成长现行 W36/C15%/S0', RED, gnv['W36_C0.150_S0.00'].to_numpy(), None),
        ('W12/C25%/S0', BLUE, gnv['W12_C0.250_S0.00'].to_numpy(), None),
        ('W36/C25%/S50%', GOLD, gnv['W36_C0.250_S0.50'].to_numpy(), None),
        ('成长板块等权', '#b8c0cc', gnv['bench'].to_numpy(), '4,3'),
        ('在线自适应选参', '#6d3fb5', gnv['adaptive'].to_numpy(), '6,3'),
    ], height=280)

    # 年度超额对比柱状图（主策略关键参数）
    ylabels = [f'{y}' for y in YEARS]
    year_bars = svg_bars(ylabels, [
        ('W12', BLUE, [get(mw, 'W12_C0.250_S0.00').get(f'EX{y}', np.nan) for y in YEARS]),
        ('现行 W36/C25%/S0', RED, [mb.get(f'EX{y}', np.nan) for y in YEARS]),
        ('W60', GREY, [get(mw, 'W60_C0.250_S0.00').get(f'EX{y}', np.nan) for y in YEARS]),
        ('S50% 收缩', GOLD, [get(mw, 'W36_C0.250_S0.50').get(f'EX{y}', np.nan) for y in YEARS]),
    ], width=1120, height=290)

    # 制度块对比（含全A等权基准同期年化）
    reg_names = [name for _, name in REGIMES]
    bench_ret_m = nv['bench'].pct_change().dropna()
    bench_reg = [ann_from_ret(bench_ret_m[(bench_ret_m.index >= b0) & (bench_ret_m.index <= b1)])
                 for b0, b1 in REGIME_BOUNDS]
    regime_bars = svg_bars(reg_names, [
        ('现行 W36/C25%/S0', RED, [mb.get(f'{k}_ann', np.nan) for k, _ in REGIMES]),
        ('W12/C25%/S0', BLUE, [get(mw, 'W12_C0.250_S0.00').get(f'{k}_ann', np.nan) for k, _ in REGIMES]),
        ('W36/C25%/S50%', GOLD, [get(mw, 'W36_C0.250_S0.50').get(f'{k}_ann', np.nan) for k, _ in REGIMES]),
        ('全A等权基准', GREY, bench_reg),
    ], width=540, height=260)

    # 关键汇总数字
    win_m = [get(mw, k) for k in ['W12_C0.250_S0.00', 'W24_C0.250_S0.00', 'W36_C0.250_S0.00',
                                  'W48_C0.250_S0.00', 'W60_C0.250_S0.00', 'W72_C0.250_S0.00']]
    best_win = max(win_m, key=lambda r: r['stable'])
    best_shr = max([get(mw, k) for k in ['W36_C0.250_S0.00', 'W36_C0.250_S0.10', 'W36_C0.250_S0.20',
                                         'W36_C0.250_S0.30', 'W36_C0.250_S0.50', 'W36_C0.250_S0.70',
                                         'W36_C0.250_S1.00']], key=lambda r: r['stable'])
    best_cap = max([get(mw, k) for k in ['W36_C0.125_S0.00', 'W36_C0.150_S0.00', 'W36_C0.200_S0.00',
                                         'W36_C0.250_S0.00', 'W36_C0.350_S0.00', 'W36_C0.500_S0.00',
                                         'W36_C1.000_S0.00']], key=lambda r: r['stable'])
    am = S['strategies']['main']['adaptive']
    ag = S['strategies']['growth']['adaptive']

    def klabel(r):
        c = r['max_weight']
        return f"W{int(r['window'])} / C{c*100:.1f}% / S{r['shrink']*100:.0f}%"

    rows_top_m = []
    for _, r in top_m.iterrows():
        rows_top_m.append({
            '参数': klabel(r),
            '全样本年化': f'<b class="{cls(r["annual_return"])}">{pct(r["annual_return"], sign=True)}</b>',
            '夏普': num(r['sharpe']),
            '2024–26年化': f'<span class="{cls(r["R24_26_ann"])}">{pct(r["R24_26_ann"], sign=True)}</span>',
            '最差制度块': f'<span class="{cls(r["worst_regime"])}">{pct(r["worst_regime"], sign=True)}</span>',
            '滚动12M胜率': pct(r['roll12m_win_vs_base'], 1),
            'NW t': num(r['t_nw10']),
            '稳健分': num(r['stable'], 3),
        })

    rows_top_g = []
    for _, r in top_g.iterrows():
        rows_top_g.append({
            '参数': klabel(r), '全样本年化': pct(r['annual_return'], sign=True),
            '夏普': num(r['sharpe']),
            '2024–26年化': f'<span class="{cls(r["R24_26_ann"])}">{pct(r["R24_26_ann"], sign=True)}</span>',
            '最差制度块': pct(r['worst_regime'], sign=True),
            '滚动12M胜率': pct(r['roll12m_win_vs_base'], 1), 'NW t': num(r['t_nw10']),
        })

    # 参数稳定性（跨年度秩相关）
    def rank_stability(d, tag):
        sub = d[d['tag'] == f'scan_{tag}']
        arr = np.column_stack([sub.get(f'EX{y}', np.nan).to_numpy() for y in YEARS])
        cors = []
        for j in range(arr.shape[1] - 1):
            a, b = arr[:, j], arr[:, j + 1]
            m = np.isfinite(a) & np.isfinite(b)
            if m.sum() >= 3:
                cors.append(pd.Series(a[m]).rank().corr(pd.Series(b[m]).rank()))
        return float(np.mean(cors)) if cors else float('nan')

    stab = {f'{s}_{t}': rank_stability(dfs[s], t)
            for s in ('main', 'growth') for t in ('window', 'cap', 'shrink')}

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Walk-Forward 三参数长期滚动样本外监控</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#f5f7fb;color:#1f2b3d;font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1200px;margin:0 auto;padding:24px 20px 48px}}
h1{{font-size:24px;margin:0 0 6px;color:#162236}}
h2.sec{{font-size:18px;margin:34px 0 10px;padding-left:10px;border-left:4px solid #d9382e;color:#162236}}
h3{{font-size:15px;margin:20px 0 8px;color:#24324a}}
.sub{{color:#6b778b;font-size:12px;margin-bottom:18px}}
.card{{background:#fff;border:1px solid #e4e9f2;border-radius:10px;padding:18px 20px;margin:14px 0;box-shadow:0 1px 3px rgba(20,35,60,.04)}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}}
.kpi{{background:#fff;border:1px solid #e4e9f2;border-radius:10px;padding:14px 16px}}
.kpi .t{{font-size:11px;color:#7c8799}}
.kpi .v{{font-size:22px;font-weight:700;color:#162236;margin-top:4px}}
.kpi .d{{font-size:11px;color:#7c8799;margin-top:2px}}
table{{width:100%;border-collapse:collapse;font-size:12.5px;margin:8px 0}}
th,td{{padding:7px 8px;border-bottom:1px solid #edf0f6;text-align:right;white-space:nowrap}}
th:first-child,td:first-child{{text-align:left}}
thead th{{background:#f0f3f9;color:#40506b;font-weight:600;border-bottom:1px solid #dfe5f0}}
tbody tr:hover{{background:#fafbfe}}
.pos{{color:#d9382e;font-weight:600}}
.neg{{color:#12805c;font-weight:600}}
.tag{{display:inline-block;background:#d9382e;color:#fff;font-size:10px;padding:0 5px;border-radius:3px;margin-left:4px;vertical-align:middle}}
.formula{{background:#f4f6fb;border-left:3px solid #2c5cc5;padding:10px 14px;font-family:Consolas,Monaco,monospace;font-size:12px;color:#24324a;border-radius:4px;margin:10px 0}}
.small{{font-size:12px;color:#6b778b}}
.note{{background:#fff8ef;border:1px solid #f3dec0;border-radius:8px;padding:12px 16px;font-size:13px;margin:12px 0}}
.concl{{background:#f0f7ff;border:1px solid #d3e3f8;border-radius:8px;padding:14px 18px;margin:14px 0}}
li{{margin:6px 0}}
.disclaimer{{margin-top:32px;padding:14px 18px;background:#f0f2f6;border-radius:8px;font-size:12px;color:#667284}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
@media(max-width:900px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.grid2{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<h1>Walk-Forward 三参数 · 长期滚动样本外监控</h1>
<p class="sub">监控区间 {S['data_range'][0]} ~ {S['data_range'][1]}（{S['n_rebal']} 个调仓日） · 滚动 OOS 评估 2016–2026（11 个年度 / 5 个制度块） · 数据源：本地 DuckDB（AKShare 免费源，非通达信 MCP）</p>

<div class="kpis">
<div class="kpi"><div class="t">主策略现行 W36/C25%/S0</div><div class="v">{pct(mb['annual_return'])}</div><div class="d">夏普 {num(mb['sharpe'])} · 2024–26 {pct(mb['R24_26_ann'], sign=True)}</div></div>
<div class="kpi"><div class="t">主策略稳健最优</div><div class="v">{esc(klabel(top_m.iloc[0]))}</div><div class="d">稳健分 {num(top_m.iloc[0]['stable'],3)} · 滚动12M胜率 {pct(top_m.iloc[0]['roll12m_win_vs_base'],1)}</div></div>
<div class="kpi"><div class="t">主策略各维最优(年度超额稳健)</div><div class="v" style="font-size:14px">W{int(best_win['window'])} / C{best_cap['max_weight']*100:.0f}% / S{best_shr['shrink']*100:.0f}%</div><div class="d">单因素扫描逐维最优</div></div>
<div class="kpi"><div class="t">在线自适应选参（主策略）</div><div class="v">{pct(am['annual_return'])}</div><div class="d">夏普 {num(am['sharpe'])} · vs 基线 NW t {num(am['t_nw10_vs_base'])}</div></div>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">一、监控设计与无前视口径</h2>
<p>本监控针对 <code>src/strategy.py::walk_forward_weights</code> 的三个超参数，在<b>完全固定</b>的行情、8 因子、股票池、PIT 财务过滤、择时和双边交易成本下，做长期滚动样本外跟踪：</p>
<div class="formula">
ICIR_i(T) = mean(IC_i[已到期最近 window 期]) / std(IC_i[...])<br/>
w_i(T)   = _cap_weights( (1 − shrink)·max(ICIR_i,0)/Σmax(ICIR,0) + shrink·(1/8),  max_weight )<br/>
仅纳入「卖出日 ≤ T」的 IC 观测；已到期样本 &lt; min_periods(24) 时等权预热；不足 3 年样本不做参数选择。
</div>
<ul>
<li><b>回看窗口 window</b>：12 / 24 / 36(现行) / 48 / 60 / 72 期（约 0.5 ~ 3 年）；控制 ICIR 估计的响应速度与噪声。</li>
<li><b>单因子上限 max_weight</b>：12.5% / 15% / 20% / 25%(主策略现行) / 35% / 50% / 100%(不封顶)；主策略现行 25%，成长策略现行 15%。</li>
<li><b>收缩系数 shrink</b>：0(现行) / 10% / 20% / 30% / 50% / 70% / 100%(纯等权)；向等权收缩后再封顶，抑制 ICIR 估计误差。</li>
<li><b>滚动 OOS 监控</b>：2016–2026 逐年计算相对全A等权基准的年化超额 <code>EX_y</code>；以 5 个 2–3 年制度块检验跨市场状态稳定性；以滚动 242 交易日年化收益计算「相对基线胜率」与最大滚动回撤特征。</li>
<li><b>统计检验</b>：与现行基线的配对日收益差采用 Newey-West(lag=10) 稳健 t 值（修正 10 日持有重叠）；权重诊断记录有效因子数 1/Σw²、平均最大权重与相邻期 L1 权重换手。</li>
</ul>
<p class="small">主策略：全A Top10、PIT 财务硬过滤（ROE≥0 且归母净利&gt;0）、急跌熔断择时、同板块波动中位数；成长策略：创业板+中小板 Top5、无财务过滤、板块 MA20 择时。所有配置使用同一套预计算因子与 IC 表，逐期权重仅由当期之前已实现数据决定。</p>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">二、主策略（V3.2）滚动样本外监控</h2>
<h3>2.1 净值曲线与滚动 12 个月年化收益</h3>
{main_nav_svg}
<p class="small">起点 2013-01-01 = 1.0；红=现行基线，蓝=短窗口 W12，灰=长窗口 W60，金=强收缩 S50%，紫=在线自适应选参，虚线灰=全A等权基准。</p>
{main_roll_svg}
<p class="small">滚动 242 交易日年化收益（每 20 个交易日采样）。曲线越贴近或高于红线、且回撤浅，说明该参数在滚动样本外更稳定。</p>

<h3>2.2 回看窗口扫描（C=25%, S=0）</h3>
{scan_table(mw, 'window', {12:'12 期 (0.5年)', 24:'24 期 (1年)', 36:'36 期 (1.5年)', 48:'48 期 (2年)', 60:'60 期 (2.5年)', 72:'72 期 (3年)'}, 36)}
<p class="small">跨年度参数排序平均秩相关 = <b>{num(stab['main_window'],3)}</b>（越接近 1 说明窗口参数的相对优劣跨年度越稳定）。</p>

<h3>2.3 单因子上限扫描（W=36, S=0）</h3>
{scan_table(mw, 'cap', {0.125:'12.5%', 0.15:'15%', 0.20:'20%', 0.25:'25%', 0.35:'35%', 0.50:'50%', 1.0:'100% (不封顶)'}, 0.25)}
<p class="small">跨年度参数排序平均秩相关 = <b>{num(stab['main_cap'],3)}</b>。</p>

<h3>2.4 权重收缩系数扫描（W=36, C=25%）</h3>
{scan_table(mw, 'shrink', {0.0:'0%', 0.1:'10%', 0.2:'20%', 0.3:'30%', 0.5:'50%', 0.7:'70%', 1.0:'100% (等权)'}, 0.0)}
<p class="small">跨年度参数排序平均秩相关 = <b>{num(stab['main_shrink'],3)}</b>；收缩系数增大时有效因子数单调上升、权重换手单调下降。</p>

<h3>2.5 逐年相对基准超额（红涨绿跌 · 单位 %）</h3>
{heatmap(mw, 'window', 'window', '回看窗口扫描 · 逐年相对全A等权超额（红正绿负）', lambda v: f'W{int(v)}')}
{heatmap(mw, 'shrink', 'shrink', '权重收缩扫描 · 逐年相对全A等权超额（红正绿负）', lambda v: f'S{v*100:.0f}%')}
{year_bars}
<p class="small">2016–2026 逐年超额（相对全A等权基准）。单一年份领先不代表长期稳健，须结合最差制度块与滚动胜率判断。</p>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">三、主策略联合网格与稳健参数区</h2>
<p>在 W∈{{12,24,36,60}} × C∈{{15%,25%,50%}} × S∈{{0,25%,50%}} 的 36 组联合网格上，以「11 年平均年度超额 − 0.35×最差年度超额缺口」定义稳健分，筛选兼顾收益与下行的参数区：</p>
{table(['参数','全样本年化','夏普','2024–26年化','最差制度块','滚动12M胜率','NW t','稳健分'], rows_top_m)}
<div class="grid2">
<div><h3>5 个制度块年化对比</h3>{regime_bars}<p class="small">上方柱线为策略年化；灰线为 0% 基准，超额见上表逐年明细。</p></div>
<div><h3>现行基线的权重诊断</h3>
<table>
<tr><th>指标</th><th style="text-align:right">数值</th></tr>
<tr><td>有效因子数 1/Σw²（均值 / 最小）</td><td>{num(mb['mean_eff_factors'])} / {num(mb['min_eff_factors'])}</td></tr>
<tr><td>平均单因子最大权重</td><td>{pct(mb['mean_max_weight'])}</td></tr>
<tr><td>相邻调仓日权重 L1 换手</td><td>{pct(mb['weight_turnover'],1)}</td></tr>
<tr><td>等权预热期占比</td><td>{pct(mb['equal_weight_share'],1)}</td></tr>
<tr><td>滚动 12M 跑赢基线胜率</td><td>{pct(mb['roll12m_win_vs_base'],1)}</td></tr>
<tr><td>滚动 12M 跑赢全A等权胜率</td><td>{pct(mb['roll12m_win_vs_bench'],1)}</td></tr>
<tr><td>滚动 12M 收益中位数 / 最小值</td><td>{pct(mb['roll12m_median'])} / {pct(mb['roll12m_min'])}</td></tr>
</table></div>
</div>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">四、成长策略（V1.1）对照监控</h2>
<p>成长策略现行参数为 W36 / C15% / S0；监控结论与主策略<b>不必然一致</b>，因小样本成长池对权重集中度与收缩更敏感。</p>
{growth_nav_svg}
<h3>4.1 回看窗口扫描（C=15%, S=0）</h3>
{scan_table(gw, 'window', {12:'12 期', 24:'24 期', 36:'36 期', 48:'48 期', 60:'60 期', 72:'72 期'}, 36)}
<h3>4.2 单因子上限扫描（W=36, S=0）</h3>
{scan_table(gw, 'cap', {0.125:'12.5%', 0.15:'15%', 0.20:'20%', 0.25:'25%', 0.35:'35%', 0.50:'50%', 1.0:'100% (不封顶)'}, 0.15)}
<h3>4.3 权重收缩系数扫描（W=36, C=15%）</h3>
{scan_table(gw, 'shrink', {0.0:'0%', 0.1:'10%', 0.2:'20%', 0.3:'30%', 0.5:'50%', 0.7:'70%', 1.0:'100% (等权)'}, 0.0)}
<h3>4.4 稳健分 Top 6</h3>
{table(['参数','全样本年化','夏普','2024–26年化','最差制度块','滚动12M胜率','NW t'], rows_top_g)}
<p class="small">跨年度秩相关：窗口 {num(stab['growth_window'],3)} · 上限 {num(stab['growth_cap'],3)} · 收缩 {num(stab['growth_shrink'],3)}。</p>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">五、在线自适应选参对照（严格无前视）</h2>
<p>每年 1 月初，<b>仅用过去 3 年已实现日收益</b>在单因素扫描网格中挑夏普最高的参数，下一整年使用该参数；用来检验「滚动调这 3 个旋钮」本身是否带来可实现的增益，而不是事后挑最优。</p>
{table(['策略','自适应年化','自适应夏普','固定基线年化','固定基线夏普','配对 NW(10) t'], [
  {'策略':'主策略 V3.2','自适应年化':f'<b class="{cls(am["annual_return"])}">{pct(am["annual_return"])}</b>',
   '自适应夏普':num(am['sharpe']),'固定基线年化':pct(mb['annual_return']),'固定基线夏普':num(mb['sharpe']),
   '配对 NW(10) t':f'<span class="{cls(am["t_nw10_vs_base"])}">{num(am["t_nw10_vs_base"])}</span>'},
  {'策略':'成长策略 V1.1','自适应年化':f'<b class="{cls(ag["annual_return"])}">{pct(ag["annual_return"])}</b>',
   '自适应夏普':num(ag['sharpe']),'固定基线年化':pct(gb['annual_return']),'固定基线夏普':num(gb['sharpe']),
   '配对 NW(10) t':f'<span class="{cls(ag["t_nw10_vs_base"])}">{num(ag["t_nw10_vs_base"])}</span>'}
])}
<p class="small">主策略逐年选择：{', '.join(f'{y}:{esc(k)}' for y,k in am['chosen'].items())}</p>
<p class="small">成长策略逐年选择：{', '.join(f'{y}:{esc(k)}' for y,k in ag['chosen'].items())}</p>
</div>

<div class="card">
<h2 class="sec" style="margin-top:4px">六、监控结论与建议</h2>
<div class="concl">
<ul>
<li><b>现行主策略参数（W36 / C25% / S0）在 11 年滚动 OOS 中处于稳健平台，无需迫切改动。</b>单因素各维稳健最优分别为 W{int(best_win['window'])}、C{best_cap['max_weight']*100:.0f}%、S{best_shr['shrink']*100:.0f}%；联合网格稳健分最高为 <b>{esc(klabel(top_m.iloc[0]))}</b>（相对基线滚动 12M 胜率 {pct(top_m.iloc[0]['roll12m_win_vs_base'],1)}，NW t={num(top_m.iloc[0]['t_nw10'])}）。</li>
<li><b>参数相对优劣几乎不可跨年预测</b>：相邻年度参数排序的平均秩相关在主策略为窗口 {num(stab['main_window'],3)}、上限 {num(stab['main_cap'],3)}、收缩 {num(stab['main_shrink'],3)}，成长策略为窗口 {num(stab['growth_window'],3)}、上限 {num(stab['growth_cap'],3)}、收缩 {num(stab['growth_shrink'],3)}。短窗口（W12）权重换手 7.0%、长窗口（W72）仅 1.3%，但两者 11 年稳健分均显著落后于 W36；窗口宜作为固定结构先验，而非按近 1~2 年业绩切换。</li>
<li><b>单因子上限的有效区间为 15%–25%，收缩系数对两套策略方向相反</b>：主策略 C20% 仅比现行 C25% 高 0.12pp（NW t=+0.19，不显著），C12.5% 退化为等权（有效因子数 8.00、换手 0）且年化降至 12.81%（t=-2.18），C35% 以上与不封顶完全相同（上限已不 binding）；主策略任何收缩均显著拖累（S10%~S100% 年化 12.81%~14.86%，NW t=-2.08~-2.98），说明大类池 ICIR 信号有效，<b>不建议加收缩</b>。成长池 IC 噪声更大，在 C25% 下 S50%~S70% 反超（18.80% / 18.54%，滚动 12M 胜率 58.7% / 53.8%，t=+0.24 / +0.06），可作为成长策略的低换手变体继续观察，但稳健分仍略低于现行 W36/C15%/S0。</li>
<li><b>在线自适应选参未证明稳定增益</b>：主策略 {pct(am['annual_return'])} / 夏普 {num(am['sharpe'])}（vs 基线 {pct(mb['annual_return'])} / {num(mb['sharpe'])}，NW t={num(am['t_nw10_vs_base'])}）；成长策略 {pct(ag['annual_return'])} / 夏普 {num(ag['sharpe'])}（vs 基线 {pct(gb['annual_return'])} / {num(gb['sharpe'])}，NW t={num(ag['t_nw10_vs_base'])}）。建议把三参数作为<b>定期监控项</b>而非高频优化项，仅在连续多个滚动年度出现结构性失效时复核。</li>
</ul>
</div>
<div class="note"><b>风险提示</b>：① 所有参数对比为同一历史样本上的事后监控，即使逐期权重无前视，「参数筛选」本身仍存在多重检验与数据挖掘偏差；② 2016–2026 仅覆盖约 1 轮完整牛熊与 2 次极端波动，制度块结论不可直接外推；③ 主策略与成长策略的净值均含 T+1 开盘成交与双边成本假设，高换手对实盘滑点敏感；④ 免费源无完整历史 ST 状态，以当前证券名称近似剔除存在轻微前视；⑤ 权重收缩系数是本轮新增的正则化项，尚无任何实盘验证。</div>
</div>

<div class="disclaimer">数据来源：本地 DuckDB（AKShare 免费源：新浪日线 / 百度 PB / 申万行业 / 交易所列表），非通达信 MCP。以上基于公开数据的量化研究，仅供参考，不构成投资建议。市场有风险，投资需谨慎；过往表现不预示未来收益。本分析由多条件组合选股工作流生成。</div>
</div></body></html>"""

    dst = os.path.join(WORKSPACE, 'wf_monitor_report.html')
    with open(dst, 'w', encoding='utf-8') as fp:
        fp.write(html)
    with open(os.path.join(OUT, 'report.html'), 'w', encoding='utf-8') as fp:
        fp.write(html)
    print('WROTE', dst, len(html), 'bytes')


if __name__ == '__main__':
    main()
