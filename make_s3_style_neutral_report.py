"""生成「S3 样本外优势 · 去掉风格成分重跑」HTML 报告（纯内联 SVG，离线可渲染）。"""
from __future__ import annotations

import html
import json
import os
import shutil
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR

OUT = os.path.join(RESULTS_DIR, 's3_style_neutral')
WORKSPACE = '/mnt/c/Users/1/WorkBuddy/2026-12-23-01-21-25'
RED, GREEN, BLUE, GOLD, GREY, PURPLE = '#d9382e', '#17804a', '#2c5cc5', '#c47b13', '#8a94a6', '#7b4fa0'


def esc(s):
    return html.escape(str(s))


def pct(x, d=2, sign=False):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return '—'
    return f'{x*100:+.{d}f}%' if sign else f'{x*100:.{d}f}%'


def num(x, d=2):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return '—'
    return f'{x:.{d}f}'


def cls(x, invert=False):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return ''
    v = -x if invert else x
    return 'pos' if v > 0 else ('neg' if v < 0 else '')


def table(headers, rows, cls_=''):
    h = ''.join(f'<th>{esc(c)}</th>' for c in headers)
    body = []
    for r in rows:
        body.append('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>')
    return f'<div class="tw"><table class="{cls_}"><thead><tr>{h}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def svg_grouped_bars(cats, series, width=560, height=290, fmt='{:.2f}', unit='', pad_l=48):
    """分组柱状图，支持负值。series=[(name,color,values)]"""
    pad_r, pad_t, pad_b = 14, 34, 46
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    allv = [v for _, _, arr in series for v in arr if np.isfinite(v)] or [0.0]
    lo, hi = min(0.0, min(allv)), max(0.0, max(allv))
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    lo -= span * 0.10
    hi += span * 0.10

    def Y(v):
        return pad_t + ih * (1 - (v - lo) / (hi - lo))

    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val:.1f}{unit}</text>')
    y0 = Y(0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#9aa4b5" stroke-width="1.1"/>')
    gw = iw / max(len(cats), 1)
    ns = len(series)
    bw = gw * 0.72 / max(ns, 1)
    for i, cat in enumerate(cats):
        for j, (_, color, arr) in enumerate(series):
            v = arr[i]
            if not np.isfinite(v):
                continue
            x = pad_l + gw * i + gw * 0.14 + j * bw
            yv = Y(v)
            top, hgt = min(yv, y0), max(abs(yv - y0), 0.8)
            parts.append(f'<rect x="{x:.1f}" y="{top:.1f}" width="{max(bw-1.5,1):.1f}" height="{hgt:.1f}" fill="{color}" rx="1"/>')
            if ns <= 2:
                parts.append(f'<text x="{x+bw/2:.1f}" y="{(top-3) if v>=0 else (top+hgt+10):.1f}" text-anchor="middle" font-size="9" fill="#40506b">{fmt.format(v)}</text>')
        parts.append(f'<text x="{pad_l+gw*(i+0.5):.1f}" y="{height-26}" text-anchor="middle" font-size="10.5" fill="#40506b">{esc(cat)}</text>')
    lx = pad_l
    for name, color, _ in series:
        parts.append(f'<rect x="{lx}" y="8" width="11" height="5" fill="{color}"/>')
        parts.append(f'<text x="{lx+15}" y="13" font-size="10.5" fill="#40506b">{esc(name)}</text>')
        lx += 15 + len(name) * 10.5 + 14
    parts.append('</svg>')
    return ''.join(parts)


def svg_lines(dates, series, width=1080, height=330):
    """折线图。series=[(name,color,values,width,dash)]"""
    pad_l, pad_r, pad_t, pad_b = 54, 18, 32, 34
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    allv = [v for _, _, arr, _, _ in series for v in arr if np.isfinite(v)]
    lo, hi = min(allv), max(allv)
    span = max(hi - lo, 1e-6)
    lo -= span * 0.08
    hi += span * 0.08
    n = len(dates)

    def X(i):
        return pad_l + (iw * i / max(n - 1, 1))

    def Y(v):
        return pad_t + ih * (1 - (v - lo) / (hi - lo))

    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val*100:.1f}%</text>')
    # x ticks: 年份/月初
    tick_step = max(n // 6, 1)
    for i in range(0, n, tick_step):
        d = dates[i]
        parts.append(f'<line x1="{X(i):.1f}" y1="{pad_t}" x2="{X(i):.1f}" y2="{height-pad_b}" stroke="#f1f4f9"/>')
        parts.append(f'<text x="{X(i):.1f}" y="{height-12}" text-anchor="middle" font-size="10" fill="#7c8799">{d.strftime("%Y-%m")}</text>')
    if n > 1:
        parts.append(f'<text x="{X(n-1):.1f}" y="{height-12}" text-anchor="end" font-size="10" fill="#7c8799">{dates[-1].strftime("%Y-%m")}</text>')
    for name, color, arr, lw, dash in series:
        pts = ' '.join(f'{X(i):.1f},{Y(v):.1f}' for i, v in enumerate(arr) if np.isfinite(v))
        da = f' stroke-dasharray="{dash}"' if dash else ''
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{lw}"{da} stroke-linejoin="round"/>')
    lx = pad_l
    for name, color, arr, lw, dash in series:
        da = f' stroke-dasharray="{dash}"' if dash else ''
        parts.append(f'<line x1="{lx}" y1="14" x2="{lx+18}" y2="14" stroke="{color}" stroke-width="{lw}"{da}/>')
        parts.append(f'<text x="{lx+22}" y="18" font-size="10.5" fill="#40506b">{esc(name)}</text>')
        lx += 22 + len(name) * 10.5 + 16
    parts.append('</svg>')
    return ''.join(parts)


def svg_hbars(items, width=540, height=250):
    """水平条形图，正=红 负=绿（A股习惯）。items=[(label, value)]"""
    pad_l, pad_r, pad_t, pad_b = 128, 46, 14, 12
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    mx = max(abs(v) for _, v in items)
    mx = mx * 1.18 if mx > 0 else 1

    def X(v):
        return pad_l + iw / 2 + (v / mx) * (iw / 2)

    x0 = X(0)
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    parts.append(f'<line x1="{x0:.1f}" y1="{pad_t}" x2="{x0:.1f}" y2="{height-pad_b}" stroke="#9aa4b5" stroke-width="1.1"/>')
    rh = ih / max(len(items), 1)
    for i, (label, v) in enumerate(items):
        y = pad_t + i * rh + rh * 0.20
        h = rh * 0.58
        x, w = min(X(v), x0), max(abs(X(v) - x0), 0.6)
        color = RED if v >= 0 else GREEN
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{color}" rx="1"/>')
        parts.append(f'<text x="{pad_l-8}" y="{y+h/2+4:.1f}" text-anchor="end" font-size="11" fill="#40506b">{esc(label)}</text>')
        tx = X(v) + (5 if v >= 0 else -5)
        anchor = 'start' if v >= 0 else 'end'
        parts.append(f'<text x="{tx:.1f}" y="{y+h/2+4:.1f}" text-anchor="{anchor}" font-size="10.5" fill="#40506b">{v:+.1f}%</text>')
    parts.append('</svg>')
    return ''.join(parts)


def main():
    S = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    rows = {r['key']: r for r in S['scenario_rows']}
    hdf = pd.read_csv(os.path.join(OUT, 'holdings_style.csv'))
    gdf = pd.read_csv(os.path.join(OUT, 'holdings_group_mix.csv'))
    nav = pd.read_csv(os.path.join(OUT, 'nav_variants.csv'), index_col=0, parse_dates=True)
    sp = pd.read_csv(os.path.join(OUT, 'spread_curves.csv'), parse_dates=['date']).set_index('date')
    sfr = pd.read_csv(os.path.join(OUT, 'style_factor_returns.csv'), index_col=0, parse_dates=True)
    daily = pd.read_csv(os.path.join(OUT, 'daily_returns.csv'), index_col=0, parse_dates=True)

    def hrow(key, seg):
        return hdf[(hdf['key'] == key) & (hdf['seg'] == seg)].iloc[0]

    def grow(key, seg):
        return gdf[(gdf['key'] == key) & (gdf['seg'] == seg)].iloc[0]

    def nw_t(d, lag=10):
        x = pd.Series(d).dropna().to_numpy(dtype=np.float64)
        n = len(x)
        mu = float(x.mean())
        e = x - mu
        var = float((e * e).mean())
        for k in range(1, lag + 1):
            var += 2.0 * (1.0 - k / (lag + 1.0)) * float((e[k:] * e[:-k]).mean())
        return mu * 242.0, mu / np.sqrt(max(var, 1e-18) / n)

    # 原始 S3-S1 主动样本区间 NW
    r_sp = daily['S3_cash_raw'] - daily['S1_base_raw']
    raw_nw = {}
    for seg, lo, hi in [('full', '2013-01-04', '2026-12-23'),
                        ('IS', '2013-01-04', '2023-12-29'),
                        ('OOS', '2024-01-02', '2026-12-23')]:
        mu, t = nw_t(r_sp.loc[lo:hi])
        raw_nw[seg] = {'ann': mu, 't': t}
    resid_nw = S['style_adjusted']['residual_spread_nw']
    comp_diff = {k: S['style_adjusted']['style_component_mean_ann']['S3'][k] -
                    S['style_adjusted']['style_component_mean_ann']['S1'][k]
                 for k in ['full', 'IS', 'OOS']}

    # ---------------- 图 1：持仓风格暴露（OOS） ----------------
    labels5 = ['规模', '价值', '低波σ', '12-1动量', '流动性']
    keys5 = ['size', 'value', 'vol', 'mom', 'liq']
    h_s1, h_s3, h_s3f = hrow('S1_base_raw', 'OOS'), hrow('S3_cash_raw', 'OOS'), hrow('S3_cash_full', 'OOS')
    exp_chart = svg_grouped_bars(labels5, [
        ('S1 原始 (OOS)', BLUE, [float(h_s1[k]) for k in keys5]),
        ('S3 原始 (OOS)', RED, [float(h_s3[k]) for k in keys5]),
        ('S3 全风格评分中性化 (OOS)', GOLD, [float(h_s3f[k]) for k in keys5]),
    ], fmt='{:.2f}')
    exp_rows = []
    for lab, k in zip(['规模 ln(市值)', '价值 ln(BM)', '波动 20日σ', '12-1 动量', '流动性 20日换手'], keys5):
        a_ = hrow('S1_base_raw', 'IS')[k]; b_ = hrow('S3_cash_raw', 'IS')[k]
        a2 = h_s1[k]; b2 = h_s3[k]
        exp_rows.append([esc(lab), num(a_), num(b_), num(b_ - a_),
                         num(a2), num(b2), num(b2 - a2)])
    tbl_exp = table(['风格维度 (rank-z)', 'IS S1', 'IS S3', 'IS 差', 'OOS S1', 'OOS S3', 'OOS 差'], exp_rows)

    # 行业组 / 市值分布 OOS
    g1, g3 = grow('S1_base_raw', 'OOS'), grow('S3_cash_raw', 'OOS')
    grp_rows = []
    for gname in ['公用稳定', '消费医药', '周期上游', '中游制造', '科技TMT', '综合其他', '未知']:
        grp_rows.append([esc(gname), pct(g1[gname], 1), pct(g3[gname], 1),
                         f'{(g3[gname]-g1[gname])*100:+.1f}pp'])
    tbl_grp = table(['行业组 (OOS 持仓占比)', 'S1', 'S3', 'S3−S1'], grp_rows)
    tier_rows = []
    for tname in ['小盘', '中盘', '大盘']:
        tier_rows.append([esc(tname), pct(h_s1[tname], 1), pct(h_s3[tname], 1),
                          f'{(h_s3[tname]-h_s1[tname])*100:+.1f}pp'])
    tbl_tier = table(['市值档 (OOS 持仓占比)', 'S1', 'S3', 'S3−S1'], tier_rows)

    # ---------------- 图 2：样本外风格因子收益 ----------------
    oos_mean = sfr.loc['2024-01-02':'2026-12-23'].mean() * 242.0 * 100.0
    items_f = [
        ('LVOL 低波−高波', float(oos_mean['LVOL'])),
        ('HML 高BM−低BM', float(oos_mean['HML'])),
        ('MKT 等权市场', float(oos_mean['MKT'])),
        ('MOM 12−1动量', float(oos_mean['MOM'])),
        ('SMB 小盘−大盘', float(oos_mean['SMB'])),
        ('LIQ 高换手−低换手', float(oos_mean['LIQ'])),
    ]
    chart_f = svg_hbars(items_f, width=540, height=240)

    # ---------------- 图 3：收益层回归 / 剥离表 ----------------
    reg = S['style_regression']
    reg_rows = []
    for sname, slab in [('S1', 'S1_base'), ('S3', 'S3_cash'), ('spread', 'S3−S1 差')]:
        for seg, seglab in [('full', '全样本'), ('IS', '样本内'), ('OOS', '样本外')]:
            R = reg[sname][seg]
            reg_rows.append([esc(slab), esc(seglab), pct(R['alpha_ann'], 2),
                             num(R['alpha_t']), num(R['r2'], 3)])
    tbl_reg = table(['序列', '区间', '风格 alpha(年化)', 'alpha t (NW)', 'R²(风格解释)'], reg_rows)

    m = S['style_adjusted']['metrics']
    adj_rows = []
    for sname, slab in [('S1', 'S1_base'), ('S3', 'S3_cash')]:
        for tag, tlab in [('raw', '原始'), ('adj', '风格剥离后')]:
            x = m[sname][tag]
            adj_rows.append([esc(slab), esc(tlab), pct(x['annual_return']), pct(x['IS_annual']),
                             pct(x['OOS_annual']), num(x['OOS_sharpe']), pct(x['OOS_mdd'])])
    tbl_adj = table(['策略', '口径', '全样本年化', '样本内年化', '样本外年化', '样本外夏普', '样本外回撤'], adj_rows)

    dec_rows = []
    for seg, seglab in [('full', '全样本 (2013–2026)'), ('IS', '样本内 (2013–2023)'), ('OOS', '样本外 (2024–2026)')]:
        dec_rows.append([
            esc(seglab),
            f'{pct(raw_nw[seg]["ann"], 2, True)} <span class="small">(t={num(raw_nw[seg]["t"])})</span>',
            pct(comp_diff[seg], 2, True),
            f'{pct(resid_nw[seg]["ann"], 2, True)} <span class="small">(t={num(resid_nw[seg]["t"])})</span>',
        ])
    tbl_dec = table(['区间', '原始 S3−S1 差值 (NW t)', '其中：风格成分 (IS beta)',
                     '残差超额 (NW t)'], dec_rows)

    sp_oos = sp.loc['2024-01-02':'2026-12-23'].copy()
    xdates = list(sp_oos.index)
    raw_norm = (sp_oos['raw_spread'] / sp_oos['raw_spread'].iloc[0]).to_numpy()
    style_norm = (sp_oos['style_explained'] / sp_oos['style_explained'].iloc[0]).to_numpy()
    adj_norm = (sp_oos['adj_spread'] / sp_oos['adj_spread'].iloc[0]).to_numpy()
    chart_sp = svg_lines(xdates, [
        ('原始 S3−S1 净值 (OOS)', GOLD, raw_norm, 2.0, ''),
        ('风格剥离后残差 (OOS)', RED, adj_norm, 2.2, ''),
        ('风格成分 (OOS)', GREY, style_norm, 1.6, '4,3'),
    ], width=1060, height=310)

    # ---------------- 图 4：中性化重跑对照 ----------------
    vinfo = [('raw', '原始'), ('indsize', '行业+市值中性化'), ('full', '全风格中性化')]
    oos_chart = svg_grouped_bars([x[1] for x in vinfo], [
        ('S1_base', BLUE, [float(rows[f'S1_base_{v}']['OOS_annual']) * 100 for v, _ in vinfo]),
        ('S3_cash', RED, [float(rows[f'S3_cash_{v}']['OOS_annual']) * 100 for v, _ in vinfo]),
    ], fmt='{:.1f}%', unit='%', width=560, height=290)

    full_chart = svg_grouped_bars([x[1] for x in vinfo], [
        ('S1_base', BLUE, [float(rows[f'S1_base_{v}']['annual_return']) * 100 for v, _ in vinfo]),
        ('S3_cash', RED, [float(rows[f'S3_cash_{v}']['annual_return']) * 100 for v, _ in vinfo]),
    ], fmt='{:.1f}%', unit='%', width=560, height=290)

    scen_rows = []
    for v, _ in vinfo:
        for strat, slab in [('S1_base', 'S1_base'), ('S3_cash', 'S3_cash')]:
            r = rows[f'{strat}_{v}']
            scen_rows.append([esc(slab), esc(dict(vinfo)[v]), pct(r['annual_return']), num(r['sharpe']),
                              pct(r['max_drawdown']), pct(r['IS_annual']), pct(r['OOS_annual']),
                              num(r['OOS_sharpe']), pct(r['OOS_mdd']), str(int(r['n_periods']))])
    tbl_scen = table(['策略', '评分构造', '全样本年化', '夏普', '最大回撤', '样本内', '样本外',
                      'OOS 夏普', 'OOS 回撤', '期数'], scen_rows)

    nwv = S['spread_nw_vs_same_variant_S1']
    nw_rows = []
    for v, vlab in vinfo:
        cells = [esc(vlab)]
        for seg in ['full', 'IS', 'OOS']:
            x = nwv[v][seg]
            cells.append(f'{pct(x["ann"], 2, True)} <span class="small">({num(x["t"])})</span>')
        nw_rows.append(cells)
    tbl_nw = table(['评分构造', '全样本差 (NW t)', '样本内差 (NW t)', '样本外差 (NW t)'], nw_rows)

    # 验证：中性化后持仓风格暴露（OOS）
    ver_rows = []
    for v, vlab in vinfo:
        for strat, slab in [('S1_base', 'S1'), ('S3_cash', 'S3')]:
            row = hrow(f'{strat}_{v}', 'OOS')
            ver_rows.append([esc(slab), esc(vlab)] + [num(row[k]) for k in keys5])
    tbl_ver = table(['策略', '评分构造 (OOS)', '规模', '价值', '波动σ', '12-1动量', '流动性'], ver_rows)

    # OOS 净值曲线（原始 vs 全风格中性化）
    base_date = nav.index[nav.index <= '2023-12-31'][-1]
    noos = nav.loc[nav.index >= '2024-01-02']
    ndates = list(noos.index)

    def norm_c(col):
        return (noos[col] / nav.loc[base_date, col]).to_numpy()

    nav_chart = svg_lines(ndates, [
        ('S1 原始', GREY, norm_c('S1_base_raw'), 1.6, ''),
        ('S3 原始', GOLD, norm_c('S3_cash_raw'), 2.0, ''),
        ('S1 全风格中性化', BLUE, norm_c('S1_base_full'), 1.8, '5,3'),
        ('S3 全风格中性化', RED, norm_c('S3_cash_full'), 2.2, '5,3'),
    ], width=1060, height=310)

    # 关键数字
    s1r, s3r = rows['S1_base_raw'], rows['S3_cash_raw']
    s1i, s3i = rows['S1_base_indsize'], rows['S3_cash_indsize']
    s1f, s3f = rows['S1_base_full'], rows['S3_cash_full']
    cap_oos_raw = s3r['OOS_annual'] - s1r['OOS_annual']
    cap_oos_ind = s3i['OOS_annual'] - s1i['OOS_annual']
    cap_oos_full = s3f['OOS_annual'] - s1f['OOS_annual']
    cap_full_raw = s3r['annual_return'] - s1r['annual_return']
    cap_full_ind = s3i['annual_return'] - s1i['annual_return']
    cap_full_full = s3f['annual_return'] - s1f['annual_return']
    _nk = [k for k in nwv if k != 'raw']
    T_FULL_LO = min(nwv[k]['full']['t'] for k in _nk)
    T_FULL_HI = max(nwv[k]['full']['t'] for k in _nk)
    T_OOS_LO = min(nwv[k]['OOS']['t'] for k in _nk)
    T_OOS_HI = max(nwv[k]['OOS']['t'] for k in _nk)
    _r2s = [d['r2'] * 100 for k, v in reg.items() if k in ('S1', 'S3')
            for d in v.values() if isinstance(d, dict) and 'r2' in d]
    _r2sp = [d['r2'] * 100 for k, v in reg.items() if k == 'spread'
             for d in v.values() if isinstance(d, dict) and 'r2' in d]

    # 风格暴露差异（OOS）
    d_size = float(h_s3['size'] - h_s1['size'])
    d_value = float(h_s3['value'] - h_s1['value'])
    d_vol = float(h_s3['vol'] - h_s1['vol'])

    CSS = """
:root{--ink:#1c2940;--sub:#5c6b82;--line:#e3e8f0;--bg:#f6f8fb;--card:#fff;--red:#d9382e;--green:#17804a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:26px 22px 60px}
header{background:linear-gradient(135deg,#1e355f,#2c5cc5);color:#fff;border-radius:14px;padding:26px 30px;margin-bottom:18px}
header h1{margin:0 0 8px;font-size:23px;letter-spacing:.3px}header p{margin:2px 0;opacity:.9;font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(196px,1fr));gap:12px;margin:16px 0 22px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .l{font-size:12px;color:var(--sub)}.kpi .v{font-size:21px;font-weight:700;margin-top:4px}.kpi .s{font-size:11px;color:var(--sub);margin-top:2px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 24px;margin-bottom:16px}
h2{font-size:17px;margin:0 0 12px;padding-left:10px;border-left:4px solid #2c5cc5}
h3{font-size:14px;margin:18px 0 8px;color:#2b3d5c}
p{margin:8px 0}.small{font-size:12px;color:var(--sub)}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child{text-align:left}thead th{background:#eef2f9;color:#2b3d5c;font-weight:600}
tbody tr:hover{background:#f9fbff}.pos{color:var(--red);font-weight:600}.neg{color:var(--green);font-weight:600}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(430px,1fr));gap:16px}
.concl{background:#f0f5ff;border:1px solid #d4e2fc;border-radius:10px;padding:14px 18px}
.concl li{margin:8px 0}
.note{background:#fff8ec;border:1px solid #f3dfbb;border-radius:8px;padding:10px 14px;font-size:12.5px;color:#6b5320;margin:10px 0}
.disclaimer{font-size:11.5px;color:var(--sub);margin-top:20px;padding:12px 16px;background:#fff;border:1px dashed #cfd8e6;border-radius:8px}
code{background:#f1f4f9;border-radius:3px;padding:1px 4px;font-size:12px}
"""

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>S3 样本外差异 · 去掉风格成分重跑</title>
<style>{CSS}</style></head><body><div class="wrap">
<header>
<h1>S3 样本外差异 · 去掉风格成分重跑</h1>
<p>主策略 S1_base（ROE&gt;0 且非亏损） vs S3_cash（叠加 经营现金流/归母净利润 ≥ 30%，金融豁免）</p>
<p>2013-01-04 ~ {esc(S['latest_date'])} · 10 日调仓 / 持有 10 日 · T+1 开盘成交 · 含双边成本 · 指标口径与上一版财务场景报告一致</p>
</header>

<div class="kpis">
<div class="kpi"><div class="l">原始 · 样本外年化</div><div class="v">{pct(s3r['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(s1r['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(cap_oos_raw,2,True)} · 全样本 {pct(s3r['annual_return'],1)} vs {pct(s1r['annual_return'],1)}</div></div>
<div class="kpi"><div class="l">全风格评分中性化重跑 · OOS</div><div class="v">{pct(s3f['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(s1f['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(cap_oos_full,2,True)}（原始 {pct(cap_oos_raw,2,True)}），中性化后样本外差值转负</div></div>
<div class="kpi"><div class="l">收益层风格剥离 · OOS 残差超额</div><div class="v">{pct(resid_nw['OOS']['ann'],2,True)}</div><div class="s">NW t = {num(resid_nw['OOS']['t'])} · 全样本 {pct(resid_nw['full']['ann'],2,True)} (t={num(resid_nw['full']['t'])})</div></div>
<div class="kpi"><div class="l">风格对 S3−S1 差异的解释力</div><div class="v">R² {num(reg['spread']['full']['r2']*100,1)}% ~ {num(reg['spread']['OOS']['r2']*100,1)}%</div><div class="s">风格回归 spread R²（全样本 ~ OOS）</div></div>
<div class="kpi"><div class="l">全风格中性化后 · 全样本年化</div><div class="v">{pct(s3f['annual_return'],1)} <span style="font-size:13px;font-weight:500">vs {pct(s1f['annual_return'],1)}</span></div><div class="s">较原始各降 {abs(s3f['annual_return']-s3r['annual_return'])*100:.1f} / {abs(s1f['annual_return']-s1r['annual_return'])*100:.1f}pp：绝对收益高度依赖风格</div></div>
</div>

<section><h2>一、方法：如何“去掉风格成分”</h2>
<p>公告日口径修复后，S3_cash 全样本已落后 S1_base（{pct(s3r['annual_return'])} vs {pct(s1r['annual_return'])}），仅样本外仍有小幅正差（{pct(s3r['OOS_annual'])} vs {pct(s1r['OOS_annual'])}，不显著）。本轮把风格成分显式剥离，从两个层面重跑，检验这一点样本外差异是否来自风格：</p>
<ul>
<li><b>收益层（风格剥离）</b>：用日度风格因子多空组合（下表）对 S1 / S3 日收益做时间序列回归（Newey-West lag=10）；
再用<b>样本内 2013–2023 估计</b>的风格 beta 对收益做对冲：<code>adj = r − β_IS·F</code>（保留常数项 alpha，仅剥离市场+风格 beta），重算年化、夏普、回撤与 <code>S3−S1</code> 残差超额的 NW t。用 IS beta 而非全样本 beta，避免 OOS 前视。</li>
<li><b>选股层（评分中性化重跑）</b>：逐调仓日对综合分做截面 OLS 取残差，用残差分数替换原综合分后按原规则重跑 S1 / S3：
  <br>① <b>行业+市值中性化</b>：综合分 ~ 8 个行业组哑变量 + 规模(rank-z)；
  <br>② <b>全风格中性化</b>：综合分 ~ 8 个行业组哑变量 + 规模 + 价值 + 波动 + 12-1 动量 + 流动性（均为 rank-z）。
  <br>形态/趋势基底、贴近前高、VCP 收缩、BM ≥ 中位等硬约束保持不变（因此持仓仍有残余风格，见第四节验证）。</li>
</ul>
<div class="grid2">
<div>
<h3>风格因子定义（A 股惯例方向）</h3>
{table(['维度', '暴露定义（决策日截面）', '多空因子收益（前/后 20% 等权）'], [
 ['规模 Size', 'ln(总市值) rank-z', 'SMB = 小盘 − 大盘'],
 ['价值 Value', 'ln(BM) rank-z', 'HML = 高 BM − 低 BM'],
 ['波动 Vol', '20 日收益率标准差 rank-z', 'LVOL = 低波 − 高波'],
 ['动量 Mom', '12-1 动量 = 20 日前收盘 / 120 日前收盘 − 1', 'MOM = 高 − 低'],
 ['流动性 Liq', '20 日平均换手率 rank-z', 'LIQ = 高换手 − 低换手'],
 ['行业 Industry', '申万一级归 7 大经济属性组', '6 个行业组等权收益 − 全 A 等权（综合其他为基准）'],
])}
<p class="small">样本：可交易池为沪深 A 股（剔除 ST/退市/上市不足 180 天/成交额&lt;5000 万/低价/涨停）；风格暴露在当日可交易池内做百分位 rank-z；因子多空收益按 T−1 收盘暴露排序、T 日收盘收益实现。原始 S1/S3 回测结果与上一版财务场景报告逐项一致（{pct(s1r['annual_return'])} / {pct(s3r['annual_return'])}；OOS {pct(s1r['OOS_annual'])} / {pct(s3r['OOS_annual'])}）。</p>
</div>
<div>
<h3>样本外（2024–2026）风格因子年化多空收益</h3>
{chart_f}
<p class="small">样本外：低波（LVOL +{oos_mean['LVOL']:.1f}%）、价值（HML +{oos_mean['HML']:.1f}%）与低换手（LIQ 为高换手−低换手，{oos_mean['LIQ']:.1f}%）占优；策略本身即“大盘+价值+低波+低换手”暴露。风格因子间相关性较高（LVOL 与 LIQ 相关 −0.94、SMB 与 LIQ 0.73），故不逐项解读单因子 beta，只用整体拟合与残差口径。</p>
</div>
</div>
</section>

<section><h2>二、持仓风格暴露：S1 与 S3 几乎同风格</h2>
<div class="grid2">
<div>
<h3>风格暴露对比（rank-z，样本内 / 样本外均值）</h3>
{tbl_exp}
<p class="small">正值=相对可交易池中位偏向该维度；波动维度为 20 日 σ 暴露，负值代表低波。差值按持仓期逐期配对后取均值。</p>
</div>
<div>
<h3>OOS 持仓暴露：原始 vs 全风格评分中性化</h3>
{exp_chart}
<p class="small">S1 与 S3 风格暴露差异很小：OOS 仅价值暴露低 {abs(d_value):.2f} 个 z（{h_s1['value']:.2f} → {h_s3['value']:.2f}），规模/波动/动量/流动性差均 ≤0.05 z；行业上 S3 更偏消费医药、少中游制造。</p>
</div>
</div>
<h3>行业组与市值分布（OOS）</h3>
<div class="grid2"><div>{tbl_grp}</div><div>{tbl_tier}</div></div>
<p class="small">行业组 OOS 差异：消费医药 +{(g3['消费医药']-g1['消费医药'])*100:.1f}pp、中游制造 {(g3['中游制造']-g1['中游制造'])*100:+.1f}pp；市值档几乎相同（大盘 {pct(h_s1['大盘'],1)} vs {pct(h_s3['大盘'],1)}）。</p>
</section>

<section><h2>三、收益层：风格剥离后，S3 的样本外差值略有扩大（仅 OOS）</h2>
<p>对 S1、S3 及 S3−S1 日收益差做 <code>MKT + SMB + HML + LVOL + MOM + LIQ + 6 个行业组超额</code> 回归（Newey-West lag=10）：风格因子解释了策略收益波动的 <b>{min(_r2s):.0f}%~{max(_r2s):.0f}%</b>，但对 <b>S3−S1 差值仅解释 {min(_r2sp):.1f}%~{max(_r2sp):.1f}%</b>。</p>
{tbl_reg}
<div class="grid2">
<div>
<h3>风格剥离（IS beta 对冲）前后</h3>
{tbl_adj}
<p class="small">风格剥离口径：<code>adj_t = r_t − β_IS·F_t</code>，不使用 2024 年后信息估计 beta。剥离后 S3 样本外年化由 {pct(s3r['OOS_annual'])} 升至 {pct(m['S3']['adj']['OOS_annual'])}，S1 由 {pct(s1r['OOS_annual'])} 降至 {pct(m['S1']['adj']['OOS_annual'])}：S3 的 IS 风格载荷在样本外隐含的风格成分略为拖累（{pct(S['style_adjusted']['style_component_mean_ann']['S3']['OOS'],2,True)} vs S1 {pct(S['style_adjusted']['style_component_mean_ann']['S1']['OOS'],2,True)} / 年）。</p>
</div>
<div>
<h3>S3 − S1 收益差分解（年化均值，NW t）</h3>
{tbl_dec}
<p class="small">残差超额 = 原始差值 − 风格成分（按 IS beta 隐含）。全样本 / IS / OOS 的年化均值口径（日收益均值×242），与复利年化略有差异（原始 OOS 复利差 {pct(cap_oos_raw,2,True)}）。</p>
</div>
</div>
<h3>样本外（2024–2026）S3−S1 累计曲线：原始 vs 风格剥离后残差 vs 风格成分</h3>
{chart_sp}
<p class="small">截至 {esc(S['latest_date'])}，OOS 原始 S3−S1 净值累计 {(raw_norm[-1]-1)*100:+.1f}%，风格剥离后残差累计 {(adj_norm[-1]-1)*100:+.1f}%，风格成分累计 {(style_norm[-1]-1)*100:+.1f}%。</p>
<p><b>结论：</b>去掉风格成分后，S3 的样本外差值反而扩大——残差超额由原始 {pct(raw_nw['OOS']['ann'],2,True)} 升至 {pct(resid_nw['OOS']['ann'],2,True)}（NW t={num(resid_nw['OOS']['t'])}，仍不显著），但全样本残差仅 {pct(resid_nw['full']['ann'],2,True)}（t={num(resid_nw['full']['t'])}），而原始全样本已落后 {pct(raw_nw['full']['ann'],2,True)}（t={num(raw_nw['full']['t'])}）。风格不是这段样本外差值的来源（S3−S1 风格成分 OOS {pct(comp_diff['OOS'],2,True)}）；但口径只支持「样本外略正」，不足以弥补全样本落后。</p>
</section>

<section><h2>四、选股层：评分风格中性化重跑</h2>
<div class="grid2">
<div>
<h3>样本外年化收益：原始 vs 中性化</h3>
{oos_chart}
</div>
<div>
<h3>全样本年化收益：原始 vs 中性化</h3>
{full_chart}
</div>
</div>
<h3>六组对照回测指标</h3>
{tbl_scen}
<h3>S3 − S1 日收益差（年化均值，NW t）</h3>
{tbl_nw}
<h3>中性化重跑后的残余持仓风格暴露（OOS 均值，rank-z）</h3>
{tbl_ver}
<div class="note"><b>注意：</b>评分中性化只剥离了“综合分”中的风格成分；形态硬约束（趋势基底、贴近 60 日高点、VCP 收缩、BM ≥ 中位、量比/涨幅上限）仍保留，导致中性化后持仓依然呈现明显的低波、低换手和一定程度的大盘/价值暴露（波动暴露由 −1.49 收敛至 −1.13，价值由 1.25 降至 0.64，但未归零）。因此该重跑属于<b>信号层中性化</b>，严格意义的风格剥离看第三节的收益层残差口径。</div>
<p><b>重跑结论：</b>① 全风格评分中性化后，S3 样本外 {pct(s3f['OOS_annual'])} vs S1 {pct(s1f['OOS_annual'])}，差值 <b>{pct(cap_oos_full,2,True)}</b>（原始 {pct(cap_oos_raw,2,True)}）；全样本 {pct(s3f['annual_return'])} vs {pct(s1f['annual_return'])}（{pct(cap_full_full,2,True)} vs 原始 {pct(cap_full_raw,2,True)}）。行业+市值中性化下优势更宽（OOS {pct(cap_oos_ind,2,True)}），但该档绝对收益被大盘/行业风格剥离压得最低（S1 OOS 仅 {pct(s1i['OOS_annual'])}）。② 所有中性化档位下 <code>S3−S1</code> 的 NW t 仍不显著（全样本 {num(T_FULL_LO)}~{num(T_FULL_HI)}，OOS {num(T_OOS_LO)}~{num(T_OOS_HI)}），且全样本方向为负。③ 中性化后<b>绝对收益明显下降</b>（全样本 S3 {pct(s3r['annual_return'])}→{pct(s3f['annual_return'])}、S1 {pct(s1r['annual_return'])}→{pct(s1f['annual_return'])}），说明原策略的绝对收益高度依赖风格 tilt；只有收益层残差口径的 OOS 仍为正，全样本并不存在稳健增量。</p>
<h3>样本外净值：原始 vs 全风格中性化（2023-12-29 = 1）</h3>
{nav_chart}
</section>

<section><h2>五、结论与建议</h2>
<div class="concl"><ul>
<li><b>核心结论：修正公告日口径后，S3_cash 全样本已跑输、仅样本外仍有小幅正差；该样本外差值不来自风格，但整体不具备配置价值。</b>① 全样本原始 S3−S1 为 {pct(cap_full_raw,2,True)}（NW t={num(nwv['raw']['full']['t'])}），已落后 S1；仅 OOS {pct(cap_oos_raw,2,True)}（t={num(nwv['raw']['OOS']['t'])}）。② 收益层风格剥离后 OOS 残差 <b>{pct(resid_nw['OOS']['ann'],2,True)}/年</b>（NW t={num(resid_nw['OOS']['t'])}），全样本残差 {pct(resid_nw['full']['ann'],2,True)}/年（t={num(resid_nw['full']['t'])}）；风格仅解释 S3−S1 差值方差的 {num(reg['spread']['full']['r2']*100,1)}%~{num(reg['spread']['OOS']['r2']*100,1)}%，不是样本外差值的来源。③ 全风格评分中性化后 S3 OOS {pct(s3f['OOS_annual'])} vs S1 {pct(s1f['OOS_annual'])}（{pct(cap_oos_full,2,True)}），全样本 {pct(cap_full_full,2,True)}——三口径只支持「样本外方向略正」。</li>
<li><b>策略的绝对收益高度依赖风格，但 S3 并不享有更强的风格顺风。</b>全风格中性化使全样本年化 S1 {pct(s1r['annual_return'])}→{pct(s1f['annual_return'])}、S3 {pct(s3r['annual_return'])}→{pct(s3f['annual_return'])}；样本外分别 {pct(s1r['OOS_annual'])}→{pct(s1f['OOS_annual'])}、{pct(s3r['OOS_annual'])}→{pct(s3f['OOS_annual'])}。收益层风格成分 OOS：S1 {pct(S['style_adjusted']['style_component_mean_ann']['S1']['OOS'],2,True)}、S3 {pct(S['style_adjusted']['style_component_mean_ann']['S3']['OOS'],2,True)} / 年（IS beta 口径）——S3 的风格成分反而更低，其样本外小幅正差来自风格之外的选股/质量过滤，但全样本仍落后。</li>
<li><b>统计证据：全样本为负、样本外未达显著。</b>原始 S3−S1 全样本 NW t={num(nwv['raw']['full']['t'])}（OOS {num(nwv['raw']['OOS']['t'])}）；残差口径全样本 t={num(resid_nw['full']['t'])}（OOS {num(resid_nw['OOS']['t'])}，接近 5% 边缘）；中性化重跑全样本 t={num(T_FULL_LO)}~{num(T_FULL_HI)}、OOS {num(T_OOS_LO)}~{num(T_OOS_HI)}；且 2024–2026 仅 3 年、覆盖风格周期有限。结论：不将 S3 作为现行规则升级，主策略维持 F1；该规则只保留为研究开关。</li>
<li><b>使用建议：</b>不建议实盘启用 S3_cash 或其评分中性化版本；若仅作研究叠加，应同时监控/约束 大盘、价值、低波、低换手 的风格暴露（尤其低波与低换手高度相关 −0.94）；中性化版本需接受全样本绝对收益由 {pct(s3r['annual_return'])} 降至 {pct(s3f['annual_return'])} 的代价。</li>
</ul></div>
<h3>局限与风险提示</h3>
<ul class="small">
<li>风格因子为自建简化模型：等权多空前/后 20% 分位、日度再平衡，未含 Beta、成长、杠杆、盈利质量等维度；因子间高度相关（LVOL 与 LIQ −0.94），单因子 beta 不稳定，文中仅使用整体 R² 与残差。</li>
<li>收益层风格剥离使用 IS（2013–2023）常数 beta 外推 OOS；若持仓风格在样本外发生漂移（如 2024–2026 持仓价值暴露高于样本内），常数 beta 对冲会有偏差。分区间自身 beta 回归的 OOS alpha 为 {pct(reg['spread']['OOS']['alpha_ann'],2,True)}（t={num(reg['spread']['OOS']['alpha_t'])}），结论方向一致但幅度较温和。</li>
<li>评分中性化重跑只中性化综合分，形态硬约束保留了残余风格（见第四节验证），不是零暴露组合；其绝对收益下降还包含选股域变窄/换手变化的影响。</li>
<li>全样本共 {int(s1r['n_periods'])} / {int(s3r['n_periods'])} 个调仓期（样本外 2024–2026 约 62 期），期间仅覆盖一轮大盘价值/低波占优的风格周期；历史规律可能失效。</li>
<li>数据基于免费公开源（东方财富财报接口 + 新浪/腾讯行情），无历史更正稿；ST 以当前名称近似；实盘存在流动性、冲击成本与停牌差异。</li>
</ul>
</section>

<p class="small">复现：<code>run_s3_style_neutral.py</code>（回测与归因，输出 <code>results/s3_style_neutral/</code>）→ <code>make_s3_style_neutral_report.py</code>（本报告）。核心数据文件：<code>summary.json</code>、<code>scenario_rows.csv</code>、<code>holdings_style.csv</code>、<code>style_regression.csv</code>、<code>spread_curves.csv</code>、<code>nav_variants.csv</code>。</p>
<div class="disclaimer">免责声明：以上内容基于公开市场数据与量化研究，仅供参考，不构成投资建议。多条件筛选与风格剥离结果可能因数据时效性、模型设定与样本区间产生偏差；投资有风险，入市需谨慎。</div>
</div></body></html>"""

    out_html = os.path.join(OUT, 'report.html')
    with open(out_html, 'w', encoding='utf-8') as fp:
        fp.write(html_doc)
    os.makedirs(WORKSPACE, exist_ok=True)
    win_path = os.path.join(WORKSPACE, 's3_style_neutral_report.html')
    shutil.copyfile(out_html, win_path)
    print('REPORT_OK', out_html, len(html_doc), '->', win_path)


if __name__ == '__main__':
    main()
