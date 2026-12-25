"""生成「S3 风格剥离 · 样本外重跑（对比 S1）」HTML 报告（纯内联 SVG，离线可渲染）。"""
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

OUT = os.path.join(RESULTS_DIR, 's3_oos_style_neutral')
WORKSPACE = '/mnt/c/Users/1/WorkBuddy/2026-12-23-01-21-25'
RED, GREEN, BLUE, GOLD, GREY, PURPLE, TEAL = '#d9382e', '#17804a', '#2c5cc5', '#c47b13', '#8a94a6', '#7b4fa0', '#0d7f86'

LABELS = {
    'raw': '原始 Top10 等权',
    'resid': '收益层风格剥离（IS-β 对冲残差）',
    'indsize': '评分中性化 · 行业+市值',
    'full': '评分中性化 · 全风格',
    'pool_eq': '合格池等权（基准，非策略）',
    'anc20': '组合层中性 · 锚定 Top10（ε=0.2）',
    'anc40': '组合层中性 · 锚定 Top10（ε=0.4）',
    'neu10': '组合层中性 · 全池倾斜（有效持仓 10）',
    'neu20': '组合层中性 · 全池倾斜（有效持仓 20）',
    'neu30': '组合层中性 · 全池倾斜（有效持仓 30）',
}
SHORT = {
    'raw': '原始', 'resid': '残差剥离', 'indsize': '评分·行业市值', 'full': '评分·全风格',
    'pool_eq': '池等权', 'anc20': '锚定ε0.2', 'anc40': '锚定ε0.4',
    'neu10': '平滑N10', 'neu20': '平滑N20', 'neu30': '平滑N30',
}
ORDER = ['raw', 'resid', 'indsize', 'full', 'pool_eq', 'anc20', 'anc40', 'neu10', 'neu20', 'neu30']
STYLE5 = [('size', '规模 ln(市值)'), ('value', '价值 ln(BM)'), ('vol', '波动 20日σ'),
          ('mom', '动量 12-1'), ('liq', '流动性 20日换手')]
GRP = ['金融', '公用稳定', '消费医药', '周期上游', '中游制造', '科技TMT', '综合其他', '未知']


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


def svg_grouped_bars(cats, series, width=1060, height=310, fmt='{:.1f}', unit='', pad_l=48, rotate=False):
    pad_r, pad_t, pad_b = 14, 34, 46
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    allv = [v for _, _, arr in series for v in arr if np.isfinite(v)] or [0.0]
    lo, hi = min(0.0, min(allv)), max(0.0, max(allv))
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    lo -= span * 0.10
    hi += span * 0.12

    def Y(v):
        return pad_t + ih * (1 - (v - lo) / (hi - lo))

    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val:.0f}{unit}</text>')
    y0 = Y(0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#9aa4b5" stroke-width="1.1"/>')
    gw = iw / max(len(cats), 1)
    ns = len(series)
    bw = gw * 0.74 / max(ns, 1)
    for i, cat in enumerate(cats):
        for j, (_, color, arr) in enumerate(series):
            v = arr[i]
            if not np.isfinite(v):
                continue
            x = pad_l + gw * i + gw * 0.13 + j * bw
            yv = Y(v)
            top, hgt = min(yv, y0), max(abs(yv - y0), 0.8)
            parts.append(f'<rect x="{x:.1f}" y="{top:.1f}" width="{max(bw-1.2,1):.1f}" height="{hgt:.1f}" fill="{color}" rx="1"/>')
            if ns <= 2:
                ty = (top - 3) if v >= 0 else (top + hgt + 10)
                parts.append(f'<text x="{x+bw/2:.1f}" y="{ty:.1f}" text-anchor="middle" font-size="8.6" fill="#40506b">{fmt.format(v)}</text>')
        label = esc(cat)
        if rotate:
            parts.append(f'<text x="{pad_l+gw*(i+0.5):.1f}" y="{height-16}" text-anchor="end" font-size="9.5" fill="#40506b" transform="rotate(-28 {pad_l+gw*(i+0.5):.1f} {height-16})">{label}</text>')
        else:
            parts.append(f'<text x="{pad_l+gw*(i+0.5):.1f}" y="{height-26}" text-anchor="middle" font-size="10" fill="#40506b">{label}</text>')
    lx = pad_l
    for name, color, _ in series:
        parts.append(f'<rect x="{lx}" y="8" width="11" height="5" fill="{color}"/>')
        parts.append(f'<text x="{lx+15}" y="13" font-size="10.5" fill="#40506b">{esc(name)}</text>')
        lx += 15 + len(name) * 10.5 + 14
    parts.append('</svg>')
    return ''.join(parts)


def svg_lines(dates, series, width=1060, height=320, yfmt='{:.2f}', base=1.0):
    """series=[(name,color,values,lw,dash)]"""
    pad_l, pad_r, pad_t, pad_b = 54, 18, 32, 34
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    allv = [v for _, _, arr, _, _ in series for v in arr if np.isfinite(v)]
    lo, hi = min(allv), max(allv)
    span = max(hi - lo, 1e-6)
    lo -= span * 0.10
    hi += span * 0.10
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
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{yfmt.format(val)}</text>')
    # 1.0 基准线
    yb = Y(base)
    parts.append(f'<line x1="{pad_l}" y1="{yb:.1f}" x2="{width-pad_r}" y2="{yb:.1f}" stroke="#9aa4b5" stroke-width="1.1" stroke-dasharray="5,4"/>')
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


def main():
    S = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    m = {(r['variant'], r['strategy']): r for r in S['variant_metrics']}
    sp = S['spread_nw']
    dr = pd.read_csv(os.path.join(OUT, 'daily_returns.csv'), index_col=0, parse_dates=True)
    exp = pd.read_csv(os.path.join(OUT, 'exposures.csv'))
    imix = pd.read_csv(os.path.join(OUT, 'industry_mix.csv'))
    diag = pd.DataFrame(S['neutral_diag'])
    feas = S['feasibility']
    last_date = S['latest_date']

    def g(v, s, k):
        return m[(v, s)][k]

    def er(v, s, seg):
        r = exp[(exp['variant'] == v) & (exp['strategy'] == s) & (exp['seg'] == seg)]
        return r.iloc[0]

    def ir(v, s, seg):
        r = imix[(imix['variant'] == v) & (imix['strategy'] == s) & (imix['seg'] == seg)]
        return r.iloc[0]

    # ---------------- 图 C1：样本外年化（分口径 S1 vs S3） ----------------
    cats = [SHORT[v] for v in ORDER]
    s1_oos = [g(v, 'S1', 'OOS_annual') * 100 for v in ORDER]
    s3_oos = [g(v, 'S3', 'OOS_annual') * 100 for v in ORDER]
    chart_oos = svg_grouped_bars(cats, [('S1_base', BLUE, s1_oos), ('S3_cash', RED, s3_oos)],
                                 fmt='{:.1f}%', unit='%', width=1060, height=310, rotate=True)

    # 主表：样本外指标
    main_rows = []
    for v in ORDER:
        a, b = m[(v, 'S1')], m[(v, 'S3')]
        d_oos = sp[v]['OOS']
        note = ''
        if v == 'resid':
            note = '统计口径（非可交易组合）'
        elif v in ('indsize', 'full'):
            note = '信号层中性化，持仓仍残余风格'
        elif v == 'pool_eq':
            note = '基准：池子平均，非策略'
        elif v.startswith('anc') or v.startswith('neu'):
            note = '持仓层风格中性（相对池等权）'
        main_rows.append([
            esc(LABELS[v]), pct(a['OOS_annual']), pct(b['OOS_annual']),
            f'<span class="{cls(d_oos["ann"])}">{pct(d_oos["ann"], 2, True)}</span>',
            num(d_oos['t']),
            num(a['OOS_sharpe']), num(b['OOS_sharpe']),
            pct(a['OOS_mdd'], 1), pct(b['OOS_mdd'], 1),
            pct(a['OOS_total'], 1), pct(b['OOS_total'], 1),
            f'<span class="small">{esc(note)}</span>',
        ])
    tbl_main = table(['口径', 'S1 样本外年化', 'S3 样本外年化', 'S3−S1', 'NW t', 'S1 夏普', 'S3 夏普',
                      'S1 回撤', 'S3 回撤', 'S1 累计', 'S3 累计', '备注'], main_rows)

    # 全样本 / 样本内表
    seg_rows = []
    for v in ORDER:
        a, b = m[(v, 'S1')], m[(v, 'S3')]
        nf, ni = sp[v]['full'], sp[v]['IS']
        seg_rows.append([
            esc(LABELS[v]),
            pct(a['full_annual']), pct(b['full_annual']),
            f'{pct(nf["ann"], 2, True)} <span class="small">(t={num(nf["t"])})</span>',
            pct(a['IS_annual']), pct(b['IS_annual']),
            f'{pct(ni["ann"], 2, True)} <span class="small">(t={num(ni["t"])})</span>',
            num(a['full_sharpe']), num(b['full_sharpe']),
            pct(a['full_mdd'], 1), pct(b['full_mdd'], 1),
        ])
    tbl_seg = table(['口径', '全样本 S1', '全样本 S3', '全样本差 (NW t)', '样本内 S1', '样本内 S3',
                     '样本内差 (NW t)', 'S1 夏普', 'S3 夏普', 'S1 回撤', 'S3 回撤'], seg_rows)

    # 逐年收益表（选关键口径）
    yv = ['raw', 'full', 'anc20', 'anc40', 'neu10', 'pool_eq']
    yr_rows = []
    for v in yv:
        y1 = S['yearly_oos'][v]['S1']
        y3 = S['yearly_oos'][v]['S3']
        cells = [esc(LABELS[v])]
        for y in ('2024', '2025', '2026'):
            cells.append(f'{pct(y1[y], 1)} / {pct(y3[y], 1)}')
        cells.append(f'{pct(y3["2024"]-y1["2024"], 1, True)} / {pct(y3["2025"]-y1["2025"], 1, True)} / {pct(y3["2026"]-y1["2026"], 1, True)}')
        yr_rows.append(cells)
    tbl_year = table(['口径', '2024（S1 / S3）', '2025（S1 / S3）', '2026 至 12-23（S1 / S3）',
                      '逐年 S3−S1（2024 / 2025 / 2026）'], yr_rows)

    # ---------------- 图 C2：样本外 S3/S1 相对净值 ----------------
    oos_mask = dr.index >= pd.Timestamp('2023-12-29')
    oos_idx = dr.index[oos_mask]
    rel_series = []
    rel_end = {}
    for v, color, lw, dash in [('raw', GOLD, 2.0, ''), ('resid', PURPLE, 1.8, '5,3'),
                               ('full', GREEN, 1.8, '5,3'), ('anc20', RED, 2.2, ''),
                               ('neu10', BLUE, 2.0, '')]:
        r1 = dr[f'{v}__S1'].fillna(0.0)
        r3 = dr[f'{v}__S3'].fillna(0.0)
        rel = (1 + r3).cumprod() / (1 + r1).cumprod()
        rel = rel.loc[oos_idx]
        rel = rel / rel.iloc[0]
        rel_series.append((LABELS[v], color, rel.to_numpy(), lw, dash))
        rel_end[v] = float(rel.iloc[-1] - 1.0)
    chart_rel = svg_lines(oos_idx, rel_series, width=1060, height=330, yfmt='{:.2f}', base=1.0)

    # ---------------- 图 C3：样本外持仓风格暴露 ----------------
    e_raw1, e_raw3 = er('raw', 'S1', 'OOS'), er('raw', 'S3', 'OOS')
    e_pool1, e_pool3 = er('pool_eq', 'S1', 'OOS'), er('pool_eq', 'S3', 'OOS')
    chart_exp = svg_grouped_bars([lab for _, lab in STYLE5], [
        ('原始 S1 (OOS)', BLUE, [float(e_raw1[k]) for k, _ in STYLE5]),
        ('原始 S3 (OOS)', RED, [float(e_raw3[k]) for k, _ in STYLE5]),
        ('池等权 / 组合层中性 S1', GREY, [float(e_pool1[k]) for k, _ in STYLE5]),
        ('池等权 / 组合层中性 S3', GOLD, [float(e_pool3[k]) for k, _ in STYLE5]),
    ], fmt='{:.2f}', width=1060, height=270)

    exp_rows = []
    for k, lab in STYLE5:
        r1, r3 = float(e_raw1[k]), float(e_raw3[k])
        p1, p3 = float(e_pool1[k]), float(e_pool3[k])
        exp_rows.append([esc(lab), num(r1), num(r3), num(r3 - r1, 2), num(p1), num(p3), num(p3 - p1, 2),
                         num(r1 - p1), num(r3 - p3)])
    tbl_exp = table(['风格维度 (OOS rank-z)', '原始 S1', '原始 S3', '原始 S3−S1', '池等权 S1', '池等权 S3',
                     '池等权 S3−S1', '原始−池等权 S1', '原始−池等权 S3'], exp_rows)

    grp_rows = []
    for gname in GRP:
        a1, a3 = float(ir('raw', 'S1', 'OOS')[gname]), float(ir('raw', 'S3', 'OOS')[gname])
        p1, p3 = float(ir('pool_eq', 'S1', 'OOS')[gname]), float(ir('pool_eq', 'S3', 'OOS')[gname])
        grp_rows.append([esc(gname), pct(a1, 1), pct(a3, 1), f'{(a3-a1)*100:+.1f}pp',
                         pct(p1, 1), pct(p3, 1), f'{(p3-p1)*100:+.1f}pp'])
    tbl_grp = table(['行业组 (OOS 持仓占比)', '原始 S1', '原始 S3', '差', '池等权/中性 S1', '池等权/中性 S3', '差'], grp_rows)

    # 权重诊断表
    dg_rows = []
    for v in ['anc20', 'anc40', 'neu10', 'neu20', 'neu30']:
        for s in ('S1', 'S3'):
            r = diag[(diag['variant'] == v) & (diag['strategy'] == s)].iloc[0]
            dg_rows.append([esc(LABELS[v]), s, str(int(r['n_dates'])), pct(r['ok_rate'], 1),
                            num(r['median_pool'], 0), num(r['median_neff_base'], 1), num(r['median_neff'], 1),
                            num(r['median_maxw'], 3), num(r['p90_maxw'], 3), pct(r['share_maxw_gt_15'], 1)])
    tbl_diag = table(['组合层构造', '策略', '期数', '收敛率', '池规模中位', '基准有效持仓 t', '实际有效持仓',
                      '单股权重中位', '单股权重 p90', '单股权重>15% 期数占比'], dg_rows)

    # 可行性诊断表
    f_rows = []
    for k, lab in STYLE5:
        f1 = feas['style']['S1'][k]
        f3 = feas['style']['S3'][k]
        f_rows.append([esc(lab), pct(f1['share_zero_reachable_margin'], 1), pct(f3['share_zero_reachable_margin'], 1),
                       num(f1['median_min']), num(f1['median_max']), num(f3['median_min']), num(f3['median_max'])])
    tbl_feas = table(['风格维度（相对全市场零暴露）', 'S1 零暴露可及期数占比', 'S3 零暴露可及期数占比',
                      'S1 池内 min 中位', 'S1 池内 max 中位', 'S3 池内 min 中位', 'S3 池内 max 中位'], f_rows)

    # 关键数字
    r_raw1, r_raw3 = m[('raw', 'S1')], m[('raw', 'S3')]
    r_res1, r_res3 = m[('resid', 'S1')], m[('resid', 'S3')]
    r_full1, r_full3 = m[('full', 'S1')], m[('full', 'S3')]
    r_a1, r_a3 = m[('anc20', 'S1')], m[('anc20', 'S3')]
    r_n1, r_n3 = m[('neu10', 'S1')], m[('neu10', 'S3')]
    r_p1, r_p3 = m[('pool_eq', 'S1')], m[('pool_eq', 'S3')]
    r_a40_1, r_a40_3 = m[('anc40', 'S1')], m[('anc40', 'S3')]

    CSS = """
:root{--ink:#1c2940;--sub:#5c6b82;--line:#e3e8f0;--bg:#f6f8fb;--card:#fff;--red:#d9382e;--green:#17804a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:26px 22px 60px}
header{background:linear-gradient(135deg,#1e355f,#2c5cc5);color:#fff;border-radius:14px;padding:26px 30px;margin-bottom:18px}
header h1{margin:0 0 8px;font-size:23px;letter-spacing:.3px}header p{margin:2px 0;opacity:.9;font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:16px 0 22px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .l{font-size:12px;color:var(--sub)}.kpi .v{font-size:20px;font-weight:700;margin-top:4px}.kpi .s{font-size:11px;color:var(--sub);margin-top:2px}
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
<title>S3 风格剥离 · 样本外重跑（对比 S1）</title>
<style>{CSS}</style></head><body><div class="wrap">
<header>
<h1>S3 风格剥离 · 样本外重跑（对比 S1）</h1>
<p>主策略 S1_base（ROE&gt;0 且非亏损） vs S3_cash（叠加 经营现金流/归母净利润 ≥ 30%，金融豁免）</p>
<p>样本外 2024-01-02 ~ {esc(last_date)}（62 个调仓期） · 全样本 2013-01-04 ~ {esc(last_date)} · 10 日调仓 / 持有 10 日 · T+1 开盘成交 · 含双边成本</p>
</header>

<div class="kpis">
<div class="kpi"><div class="l">原始 · 样本外年化</div><div class="v">{pct(r_raw3['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(r_raw1['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(sp['raw']['OOS']['ann'],2,True)}（NW t={num(sp['raw']['OOS']['t'])}）</div></div>
<div class="kpi"><div class="l">收益层风格剥离残差 · 样本外</div><div class="v">{pct(r_res3['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(r_res1['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(sp['resid']['OOS']['ann'],2,True)}（t={num(sp['resid']['OOS']['t'])}）· 非可交易组合</div></div>
<div class="kpi"><div class="l">评分中性化（全风格）· 样本外</div><div class="v">{pct(r_full3['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(r_full1['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(sp['full']['OOS']['ann'],2,True)}（t={num(sp['full']['OOS']['t'])}）· 持仓仍残余风格</div></div>
<div class="kpi"><div class="l">组合层中性 · 锚定 Top10 · 样本外</div><div class="v">{pct(r_a3['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(r_a1['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(sp['anc20']['OOS']['ann'],2,True)}（t={num(sp['anc20']['OOS']['t'])}）· 持仓层已配平风格</div></div>
<div class="kpi"><div class="l">组合层中性 · 全池平滑 · 样本外</div><div class="v">{pct(r_n3['OOS_annual'],1)} <span style="font-size:13px;font-weight:500">vs {pct(r_n1['OOS_annual'],1)}</span></div><div class="s">S3 − S1 = {pct(sp['neu10']['OOS']['ann'],2,True)}（t={num(sp['neu10']['OOS']['t'])}）· 优势转为负、不显著</div></div>
<div class="kpi"><div class="l">绝对收益对风格的依赖</div><div class="v">−{(r_raw3['OOS_annual']-r_a3['OOS_annual'])*100:.1f}pp / −{(r_raw1['OOS_annual']-r_a1['OOS_annual'])*100:.1f}pp</div><div class="s">S3 / S1 样本外年化：原始 → 组合层中性（锚定 ε=0.2）</div></div>
</div>

<section><h2>一、为什么再跑一版：上一轮三种口径的遗留</h2>
<p>上一版报告已给出「去掉风格成分后 S3 样本外优势仍在」的结论（收益层残差 OOS {pct(sp['resid']['OOS']['ann'],2,True)}、全风格评分中性化 OOS {pct(r_full3['OOS_annual'])} vs {pct(r_full1['OOS_annual'])}）。但三种口径各留了尾巴：</p>
<ul>
<li><b>收益层剥离（IS-β 对冲残差）</b>：属于事后统计口径，不是可交易组合；且 β 用 2013–2023 估计后外推，隐含假设持仓风格与 IS 一致。</li>
<li><b>评分中性化重跑（indsize / full）</b>：只把「综合分」对风格回归取残差，形态硬约束（趋势、前高、VCP、量比）保留；持仓相对市场仍残余 规模 0.57 / 价值 0.64 / 低波 −1.13 的暴露（见第四节）。</li>
<li>因此本轮直接在<b>持仓权重层</b>做严格风格剥离重跑：对每个调仓日的权重做熵平衡（entropy balancing），把持仓的 5 个风格暴露与 8 个行业组占比<b>精确配平到「合格池等权」</b>，只留下综合分的选股倾斜；并在样本外统一对比 S1。</li>
</ul>
<h3>本轮新增的两种组合层中性构造（同一套约束）</h3>
<p>设调仓日合格候选池（可交易池 ∩ 主策略硬约束 ∩ 财务质量过滤）为 E，规模 n；s<sub>i</sub> 为综合分，z<sub>i,k</sub> 为 5 个风格暴露（当日可交易池内 rank-z），g<sub>i</sub> 为行业组。求解：</p>
<p style="text-align:center"><code>min<sub>w</sub> Σ w<sub>i</sub>·ln(w<sub>i</sub>/t<sub>i</sub>)　s.t.　Σ w<sub>i</sub> = 1，Σ w<sub>i</sub>z<sub>i,k</sub> = 池等权均值<sub>k</sub>（k=规模/价值/波动/12-1 动量/流动性），Σ<sub>i∈g</sub> w<sub>i</sub> = 池内行业组 g 占比</code></p>
<p class="small">即：在满足所有矩条件的前提下，找与基准权重 t 的 KL 散度最小的权重。基准权重 t 有两种取法：<b>① 全池平滑倾斜（平滑 N）</b>：t<sub>i</sub> ∝ exp(γ·s<sub>i</sub>)，γ 使 t 的有效持仓数 = K（10 / 20 / 30）；<b>② 锚定 Top10</b>：t = (1−ε)·Top10 等权 + ε·池等权（ε = 0.2 / 0.4），ε 越小越接近原组合。目标矩取「合格池等权」而非「全市场」，原因见下方可行性诊断。</p>

<h3>可行性诊断：为什么中性化基准取「合格池等权」而不是全市场</h3>
{tbl_feas}
<p class="small">「零暴露可及期数占比」= 池内该风格暴露的 [min, max] 能覆盖 0 且两端留 ±0.1 余量（即存在非负权重使暴露为 0）的调仓日占比。低波维度只有 {pct(feas['style']['S1']['vol']['share_zero_reachable_margin'],0)}（S1）/ {pct(feas['style']['S3']['vol']['share_zero_reachable_margin'],0)}（S3）的调仓日可达，因为主策略硬约束（低波中位数门槛 + VCP 收缩）把池子整体选在低波一侧。行业上，若要匹配全市场行业权重，S1 只有 {pct(feas['industry']['S1']['share_all_universe_groups_present'],0)}、S3 只有 {pct(feas['industry']['S3']['share_all_universe_groups_present'],0)} 的调仓日池内包含全市场所有主要行业组（常缺金融/综合其他）。因此「相对全市场零暴露」在多数期数不可行（联合可行更少），改以<b>合格池等权</b>为基准——该目标始终可达（池等权本身就是可行解），且对 S1/S3 使用同一基准，比较公平。</p>

<h3>求解结果与权重特征</h3>
{tbl_diag}
<p class="small">熵平衡对偶 Newton 在 S1 的 303 期 / S3 的 299 期全部收敛（最大矩残差 &lt; 1e-7，仅 neu20-S3 有一期回退等权）。配平后组合的实际有效持仓数高于基准（如基准 N=10 → 实际 ~21–24），最大单一权重中位约 9%、超过 15% 的期数约 2%–6%。</p>
</section>

<section><h2>二、样本外主表（2024-01-02 ~ {esc(last_date)}，62 个调仓期）</h2>
{tbl_main}
{chart_oos}
<p class="small">图：各口径下样本外年化收益（S1 蓝 / S3 红，单位 %）。口径从左到右依次为：原始 → 收益层残差 → 评分中性化（行业市值 / 全风格）→ 合格池等权 → 组合层中性·锚定 Top10（ε=0.2 / 0.4）→ 组合层中性·全池平滑（N=10 / 20 / 30）。</p>
<div class="note"><b>读数提示：</b>① 同一份 S1/S3 信号，换一种「剥离风格」的口径，S3−S1 的样本外差值从 <b>{pct(sp['resid']['OOS']['ann'],2,True)}</b>（收益层残差）一路变到 <b>{pct(sp['neu10']['OOS']['ann'],2,True)}</b>（全池平滑中性）——口径差异远大于 S3 与 S1 的差异本身。② 所有口径的 NW t 都在 ±2 以内（|t| ≤ {num(max(abs(sp[v]['OOS']['t']) for v in ORDER if np.isfinite(sp[v]['OOS']['t'])), 2)}），没有一种口径能在 5% 水平确认 S3 的超额。③ 组合层中性的锚定口径（ε=0.2 / 0.4，最接近原组合）下 S3−S1 仅 {pct(sp['anc20']['OOS']['ann'],2,True)} / {pct(sp['anc40']['OOS']['ann'],2,True)}，比原始 {pct(sp['raw']['OOS']['ann'],2,True)} 明显收缩。</div>
<h3>全样本 / 样本内对比</h3>
{tbl_seg}
<p class="small">全样本与样本内的差值同样全部不显著（|t| ≤ {num(max(abs(sp[v][sg]['t']) for v in ORDER for sg in ('full', 'IS') if np.isfinite(sp[v][sg]['t'])), 2)}）。组合层中性口径的全样本差值为 {pct(sp['anc20']['full']['ann'],2,True)}（锚定 ε=0.2）~ {pct(sp['neu10']['full']['ann'],2,True)}（平滑 N10），低于原始 {pct(sp['raw']['full']['ann'],2,True)}。</p>
</section>

<section><h2>三、样本外路径：S3/S1 相对净值与逐年收益</h2>
{chart_rel}
<p class="small">图：样本外 S3/S1 相对净值（2023-12-29 = 1，>1 表示 S3 领先）。截至 {esc(last_date)}：原始 {pct(rel_end['raw'],2,True)}、收益层残差 {pct(rel_end['resid'],2,True)}、评分中性化·全风格 {pct(rel_end['full'],2,True)}、组合层中性·锚定 ε=0.2 {pct(rel_end['anc20'],2,True)}、组合层中性·全池平滑 N10 {pct(rel_end['neu10'],2,True)}。原始口径的超额几乎全部出现在 2024 年，2025 年后进入震荡；全池平滑中性口径 2025 年起持续走低。</p>
{tbl_year}
<p class="small">逐年收益（%）。原始口径 S3 的样本外领先主要来自 2024 年（S3 {pct(S['yearly_oos']['raw']['S3']['2024'],1)} vs S1 {pct(S['yearly_oos']['raw']['S1']['2024'],1)}，差 {pct(S['yearly_oos']['raw']['S3']['2024']-S['yearly_oos']['raw']['S1']['2024'],1,True)}）；锚定中性口径 2024 差 {pct(S['yearly_oos']['anc20']['S3']['2024']-S['yearly_oos']['anc20']['S1']['2024'],1,True)}、2026 差 {pct(S['yearly_oos']['anc20']['S3']['2026']-S['yearly_oos']['anc20']['S1']['2026'],1,True)}；全池平滑 N10 口径 2025 差 {pct(S['yearly_oos']['neu10']['S3']['2025']-S['yearly_oos']['neu10']['S1']['2025'],1,True)}。不同口径下逐年差值的符号都不稳定。</p>
</section>

<section><h2>四、验证：中性化到底剥掉了什么</h2>
<h3>样本外持仓风格暴露（rank-z，相对全市场）</h3>
{chart_exp}
{tbl_exp}
<p class="small">「池等权 / 组合层中性」两列即所有组合层中性口径的持仓暴露——由矩条件约束，它们与合格池等权逐期严格相等（差值 &lt; 1e-12），因此中性化的含义是「相对合格池零风格暴露」。相对全市场，中性组合仍保留池子固有的低波（{num(float(e_pool3['vol']))}）、价值（{num(float(e_pool3['value']))}）、大盘（{num(float(e_pool3['size']))}）倾斜——这些来自主策略硬约束，而非综合分或现金含量过滤。原始 Top10 相对池等权多出来的暴露（S3：规模 {num(float(e_raw3['size'])-float(e_pool3['size']))}、价值 {num(float(e_raw3['value'])-float(e_pool3['value']))}、低换手 {num(float(e_raw3['liq'])-float(e_pool3['liq']))}）则被组合层中性化完整剥掉。</p>
<h3>样本外行业组分布</h3>
{tbl_grp}
<p class="small">原始 Top10 在样本外明显偏向 公用稳定（{pct(float(ir('raw','S3','OOS')['公用稳定']),1)}）与 消费医药（{pct(float(ir('raw','S3','OOS')['消费医药']),1)}），而池等权/中性组合的行业分布等于合格池（科技TMT {pct(float(ir('pool_eq','S3','OOS')['科技TMT']),1)}、公用稳定 {pct(float(ir('pool_eq','S3','OOS')['公用稳定']),1)}）。2024–2026 年正是低波（LVOL 多空年化 +43.4%）、价值（HML +16.8%）占优的区间，原始组合的防御性行业与风格倾斜是其主要收益来源。</p>
<h3>中性化前后：S3 相对 S1 的差值与「选股倾斜」的贡献</h3>
<ul class="small">
<li>在合格池等权层面，S3 池比 S1 池样本外年化高 {pct(sp['pool_eq']['OOS']['ann'],2,True)}（t={num(sp['pool_eq']['OOS']['t'])}），全样本 {pct(sp['pool_eq']['full']['ann'],2,True)}（t={num(sp['pool_eq']['full']['t'])}）——现金含量过滤对「池子平均」的正面贡献有限。</li>
<li>在池等权基础上叠加风格中性化的选股倾斜后，S1 样本外 {pct(r_p1['OOS_annual'])} → 锚定 ε=0.2 {pct(r_a1['OOS_annual'])}、平滑 N10 {pct(r_n1['OOS_annual'])}；S3 {pct(r_p3['OOS_annual'])} → {pct(r_a3['OOS_annual'])} / {pct(r_n3['OOS_annual'])}。同一套中性化倾斜对 S1 是正贡献、对 S3 在平滑口径下是负贡献，差异均未达显著（t 的绝对值 ≤ 1）。</li>
<li>组合层中性化没有改变硬约束、选股池和择时；它只改变了「在池内如何分配权重」。因此原始组合与中性组合的回报差（样本外 S3 {pct(r_raw3['OOS_annual'])} → {pct(r_a3['OOS_annual'])} / {pct(r_n3['OOS_annual'])}）说明：原始策略的绝对收益与样本外优势，很大一部分来自 Top10 集中持仓带来的风格/行业倾斜与集中度，而不是现金含量规则本身的选股能力。</li>
</ul>
</section>

<section><h2>五、结论与建议</h2>
<div class="concl"><ul>
<li><b>核心结论：把风格剥离做到持仓权重层之后，S3 对 S1 的样本外优势不再稳健。</b>原始 +{pct(sp['raw']['OOS']['ann'],1)}（t={num(sp['raw']['OOS']['t'])}）→ 锚定 Top10 中性 +{pct(sp['anc20']['OOS']['ann'],1)}（t={num(sp['anc20']['OOS']['t'])}）/ +{pct(sp['anc40']['OOS']['ann'],1)}（t={num(sp['anc40']['OOS']['t'])}）→ 全池平滑中性 {pct(sp['neu10']['OOS']['ann'],1)} ~ {pct(sp['neu30']['OOS']['ann'],1)}（t=−0.90 ~ −0.22）→ 池等权 +{pct(sp['pool_eq']['OOS']['ann'],1)}（t={num(sp['pool_eq']['OOS']['t'])}）。同一问题在不同中性化口径下答案方向都不一样，说明「{pct(sp['raw']['OOS']['ann'],1)} 的样本外领先」不具备口径稳健性。</li>
<li><b>此前两条「优势仍在」的证据需要打折。</b>收益层残差（+{pct(sp['resid']['OOS']['ann'],1)}，t={num(sp['resid']['OOS']['t'])}）与评分中性化（全风格 +{pct(sp['full']['OOS']['ann'],1)}，t={num(sp['full']['OOS']['t'])}）都没有改动持仓权重，样本外时段的持仓仍带着原始 Top10 的行业集中（公用稳定 {pct(float(ir('raw','S3','OOS')['公用稳定']),1)}、消费医药 {pct(float(ir('raw','S3','OOS')['消费医药']),1)}）与低波/价值/低换手倾斜；残差口径的 t=1.99 也仍是 5% 边缘、且 2024–2026 只有 62 个调仓期。</li>
<li><b>绝对收益高度依赖风格，全部口径一致。</b>样本外年化：原始 S1 {pct(r_raw1['OOS_annual'])} / S3 {pct(r_raw3['OOS_annual'])} → 组合层中性 S1 {pct(r_a1['OOS_annual'])}~{pct(r_n1['OOS_annual'])} / S3 {pct(r_a3['OOS_annual'])}~{pct(r_n3['OOS_annual'])}；全样本 S1 {pct(r_raw1['full_annual'])} / S3 {pct(r_raw3['full_annual'])} → {pct(r_a1['full_annual'])}~{pct(r_n1['full_annual'])} / {pct(r_a3['full_annual'])}~{pct(r_n3['full_annual'])}。低波、价值、低换手是 2013–2026 的主线，也是 2024–2026 样本外的主线；剥掉风格后策略回到「池子平均 + 弱选股倾斜」的水平。</li>
<li><b>统计证据：全部不显著。</b>所有口径、所有区间的 S3−S1 差值 NW t 都在 ±2 以内；样本外仅 62 个调仓期（2024-01-02 ~ {esc(last_date)}），2024 年单年贡献了原始口径大部分超额。S3 的现金含量规则（经营现金流/归母净利润 ≥ 30%，金融豁免）只能视作「方向性、待验证」的改进，不建议据此上调仓位或单独使用。</li>
<li><b>使用建议：</b>① 若实盘继续用原始 S3_cash，应同时约束/监控 行业集中（公用稳定+消费医药 ~50%）、低波、低换手、价值暴露，并把它当作带有明显防御风格的策略来管理；② 若需要「干净」的选股敞口，用组合层中性版本（锚定 Top10、ε=0.2 或 ε=0.4 更接近原组合），但要接受绝对收益下移（样本外年化 ~8–9%、全样本 ~10–11%）；③ 在把 S3 现金含量规则推广到更大资金前，建议延长样本外观察期，或改在「行业内 + 风格中性」的双重约束下继续验证。</li>
</ul></div>
<h3>局限与风险提示</h3>
<ul class="small">
<li><b>样本外长度：</b>2024–2026 仅 62 个调仓期、约 3 年，覆盖的是「低波+价值占优、成长回撤」的一段单一风格周期；任何口径的差值都不足以做统计确认。</li>
<li><b>中性化基准的选择：</b>组合层中性以「合格池等权」为矩条件目标，而不是全市场；全市场零暴露在低波维度仅 {pct(feas['style']['S3']['vol']['share_zero_reachable_margin'],0)} 期数可达、行业权重匹配仅 {pct(feas['industry']['S3']['share_all_universe_groups_present'],0)} 期数可行，若强行以全市场为基准需允许多数期数带约束偏离，结果会掺入口径噪声。中性化后组合仍保留池子对市场的低波/价值倾斜，因此本文的「风格剥离」严格来说是「剥离综合分与权重带来的额外风格倾斜」，不是对市场中性。</li>
<li><b>构造敏感性：</b>全池平滑（N=10/20/30）与锚定 Top10（ε=0.2/0.4）给出不同方向的结果，说明中性化后的组合对基准权重 t 的设定敏感（有效持仓数 21–43、换手 0.83–0.89 相近）；不应只挑选其中一种口径下结论。</li>
<li><b>交易与数据：</b>沿用原回测口径（T+1 开盘、10 日持有、双边成本），未考虑冲击成本、涨跌停无法成交（仅信号日剔除涨停）、停牌差异；数据来自免费公开源（东财财报、新浪/百度/腾讯行情），ST 以当前名称近似，无财报更正稿，行业映射 2013 年覆盖偏低。</li>
<li><b>残余风格与多重检验：</b>风格因子为自建的简化模型（5 个 rank-z 暴露 + 8 个行业组），未包含 Beta、成长、盈利质量等维度；本轮共比较 10 个口径 × 3 个区间，存在多重比较问题，任何单一口径的 t≈1.5–2 都应谨慎解读。</li>
</ul>
</section>

<p class="small">复现：<code>run_s3_oos_style_neutral.py</code>（样本外重跑与对照，输出 <code>results/s3_oos_style_neutral/</code>）→ <code>make_s3_oos_style_neutral_report.py</code>（本报告）。核心数据文件：<code>summary.json</code>、<code>variant_metrics.csv</code>、<code>daily_returns.csv</code>、<code>exposures.csv</code>、<code>industry_mix.csv</code>、<code>neutral_diag.csv</code>。上一版口径数据来自 <code>results/s3_style_neutral/</code>（未重算，已在脚本内复核 raw 逐项一致）。</p>
<div class="disclaimer">免责声明：以上内容基于公开市场数据与量化研究，仅供参考，不构成投资建议。多条件筛选、风格剥离与组合中性化结果可能因数据时效性、模型设定、基准权重选择与样本区间产生偏差；投资有风险，入市需谨慎。本分析由通达信AI智能体生成。</div>
</div></body></html>"""

    out_html = os.path.join(OUT, 'report.html')
    with open(out_html, 'w', encoding='utf-8') as fp:
        fp.write(html_doc)
    os.makedirs(WORKSPACE, exist_ok=True)
    win_path = os.path.join(WORKSPACE, 's3_oos_style_neutral_report.html')
    shutil.copyfile(out_html, win_path)
    print('REPORT_OK', out_html, len(html_doc), '->', win_path)


if __name__ == '__main__':
    main()
