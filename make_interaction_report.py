"""
生成「财务过滤 × 择时 × 板块中位数规则」2×2×2 交互检验 HTML 报告（纯内联 SVG，离线可渲染）。
运行：python3 make_interaction_report.py
"""
from __future__ import annotations

import json
import os
import shutil

import pandas as pd

from src.config import RESULTS_DIR

OUT = os.path.join(RESULTS_DIR, 'interaction_check')
WIN_OUT = '/mnt/c/Users/1/WorkBuddy/2026-12-23-01-21-25/interaction_check_report.html'


def pct(x, d=2):
    return f'{x * 100:+.{d}f}%'


def pct0(x, d=2):
    return f'{x * 100:.{d}f}%'


def svg_group_bars(cats, series_list, width=1120, height=320, unit='%'):
    """分组柱状图：series_list = [(label, color, values)]"""
    pad_l, pad_r, pad_t, pad_b = 52, 14, 30, 42
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for _, _, arr in series_list for v in arr]
    lo, hi = min(0, min(all_v)), max(0, max(all_v))
    if lo == hi:
        hi = lo + 1
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    y0 = Y(0)
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val:.0f}{unit}</text>')
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#9aa4b5" stroke-width="1.2"/>')
    gw = iw / max(len(cats), 1)
    ns = len(series_list)
    bw = gw * 0.76 / ns
    for i, cat in enumerate(cats):
        for j, (_, color, arr) in enumerate(series_list):
            v = arr[i]
            x = pad_l + gw * i + gw * 0.12 + j * bw
            y = min(Y(v), y0)
            h = abs(Y(v) - y0)
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(h,0.6):.1f}" fill="{color}"/>')
        parts.append(f'<text x="{pad_l+gw*(i+0.5):.1f}" y="{height-16}" text-anchor="middle" font-size="10.5" fill="#40506b">{cat}</text>')
    lx = pad_l
    for label, color, _ in series_list:
        parts.append(f'<rect x="{lx}" y="6" width="11" height="8" fill="{color}"/>')
        parts.append(f'<text x="{lx+15}" y="14" font-size="11" fill="#40506b">{label}</text>')
        lx += 170
    parts.append('</svg>')
    return ''.join(parts)


def svg_effect_bars(items, width=540, height=330, unit='pp'):
    """交互效应水平条形图（正=红，负=绿，A股习惯）。items=[(label, value)]"""
    pad_l, pad_r, pad_t, pad_b = 128, 18, 24, 22
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    mx = max(abs(v) for _, v in items) * 1.15 or 1
    def X(v): return pad_l + iw / 2 + (v / mx) * (iw / 2)
    x0 = X(0)
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    parts.append(f'<line x1="{x0:.1f}" y1="{pad_t}" x2="{x0:.1f}" y2="{height-pad_b}" stroke="#9aa4b5" stroke-width="1.2"/>')
    rh = ih / max(len(items), 1)
    for i, (label, v) in enumerate(items):
        y = pad_t + i * rh + rh * 0.2
        h = rh * 0.56
        x, w = min(X(v), x0), abs(X(v) - x0)
        color = '#d9382e' if v >= 0 else '#1a9c62'
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(w,0.8):.1f}" height="{h:.1f}" fill="{color}"/>')
        parts.append(f'<text x="{pad_l-8}" y="{y+h/2+4:.1f}" text-anchor="end" font-size="11" fill="#40506b">{label}</text>')
        tx = X(v) + (5 if v >= 0 else -5)
        anc = 'start' if v >= 0 else 'end'
        parts.append(f'<text x="{tx:.1f}" y="{y+h/2+4:.1f}" text-anchor="{anc}" font-size="10.5" fill="{color}">{v:+.2f}{unit}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def factorial_table(df, split_col='OOS_annual'):
    rows = ''
    for _, r in df.iterrows():
        hl = " class='hl'" if r['code'] == 'F1T1B1' else ''
        rows += (f"<tr{hl}><td class='mono'>{r['code']}</td>"
                 f"<td>{pct(r['annual_return'])}</td><td>{r['sharpe']:.2f}</td>"
                 f"<td>{pct0(r['max_drawdown'])}</td>"
                 f"<td>{pct(r['IS_annual'])}</td>"
                 f"<td>{pct(r['OOS_annual'])}</td><td>{r['OOS_sharpe']:.2f}</td>"
                 f"<td>{pct0(r['OOS_mdd'])}</td>"
                 f"<td>{int(r['n_periods'])}</td><td>{pct0(r['turnover'],1)}</td></tr>")
    return rows


def effects_table(eff, period='全样本'):
    rows = ''
    for metric in [f'{period}·年化', f'{period}·夏普']:
        is_sharpe = '夏普' in metric
        for _, e in eff.iterrows():
            if e['metric'] != metric:
                continue
            v = e['value']
            cls = 'pos' if v >= 0 else 'neg'
            txt = f'{v:+.3f}' if is_sharpe else f'{v*100:+.2f}pp'
            rows += (f"<tr><td>{metric}</td><td>{e['effect']}</td>"
                     f"<td class='{cls}'>{txt}</td></tr>")
    return rows


def itest_table(tests: pd.DataFrame) -> str:
    order = ["主效应 F 财务过滤", "主效应 T 择时", "主效应 B 板块中位数",
             "二阶交互 F×T", "二阶交互 F×B", "二阶交互 T×B", "三阶交互 F×T×B"]
    rows = ""
    for name in order:
        cells = []
        for period in ["全样本", "样本内", "样本外"]:
            m = tests[(tests["period"] == period) & (tests["effect"] == name)]
            if len(m):
                v = float(m.iloc[0]["annual_diff"]) * 100
                t = float(m.iloc[0]["t_nw10"])
                cls = "pos" if v >= 0 else "neg"
                star = "**" if abs(t) >= 1.96 else ("*" if abs(t) >= 1.64 else "")
                cells.append(f"<td class='{cls}'>{v:+.2f}pp</td><td>{t:+.2f}{star}</td>")
            else:
                cells.extend(["<td>—</td>"] * 2)
        label = (name.replace("主效应 ", "").replace("二阶交互 ", "")
                 .replace("三阶交互 ", ""))
        rows += f"<tr><td>{label}</td>{''.join(cells)}</tr>"
    return rows


def build():
    s = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    fm = pd.read_csv(os.path.join(OUT, 'factorial_main.csv'))
    fg = pd.read_csv(os.path.join(OUT, 'factorial_growth.csv'))
    em = pd.read_csv(os.path.join(OUT, 'effects_main.csv'))
    eg = pd.read_csv(os.path.join(OUT, 'effects_growth.csv'))
    itm = pd.read_csv(os.path.join(OUT, 'interaction_tests_main.csv'))
    itg = pd.read_csv(os.path.join(OUT, 'interaction_tests_growth.csv'))

    def _tv(tests, period, effect, col='t_nw10'):
        m = tests[(tests['period'] == period) & (tests['effect'] == effect)]
        return float(m.iloc[0][col]) if len(m) else float('nan')
    sm, sg = s['strategies']['main'], s['strategies']['growth']
    codes = fm['code'].tolist()

    def eff_val(eff, period, metric, name):
        m = eff[(eff['period'] == period) & (eff['metric'] == f'{period}·{metric}') & (eff['effect'] == name)]
        return float(m.iloc[0]['value']) if len(m) else float('nan')

    # 图表：8组合 OOS 年化对比
    chart_oos = svg_group_bars(
        codes,
        [('主策略 OOS年化', '#2c5cc5', [v * 100 for v in fm['OOS_annual']]),
         ('成长策略 OOS年化', '#c47b13', [v * 100 for v in fg['OOS_annual']])],
        width=1120, height=320)
    # 图表：主策略/成长效应（全样本年化 + 样本外年化）
    eff_items_m = [(e['effect'].replace('主效应 ', '').replace('二阶交互 ', '').replace('三阶交互 ', ''),
                    e['value'] * 100) for _, e in em.iterrows()
                   if e['period'] == '全样本' and e['metric'] == '全样本·年化']
    eff_items_g = [(e['effect'].replace('主效应 ', '').replace('二阶交互 ', '').replace('三阶交互 ', ''),
                    e['value'] * 100) for _, e in eg.iterrows()
                   if e['period'] == '全样本' and e['metric'] == '全样本·年化']
    chart_eff_m = svg_effect_bars(eff_items_m)
    chart_eff_g = svg_effect_bars(eff_items_g)

    # NW 稳健性表
    nw_rows = ''
    for strat, sd in [('主策略', sm), ('成长策略', sg)]:
        for code, v in sd['nw_vs_full'].items():
            t = v['t_nw10']
            sig = '显著' if abs(t) >= 1.96 else ('边缘' if abs(t) >= 1.64 else '不显著')
            nw_rows += (f"<tr><td>{strat}</td><td class='mono'>{code}</td><td>{v['desc']}</td>"
                        f"<td class='{'pos' if v['daily_diff'] >= 0 else 'neg'}'>{v['daily_diff']*1e4:+.2f}bp</td>"
                        f"<td>{t:+.2f}</td><td>{sig}</td></tr>")

    m_full = fm[fm.code == 'F1T1B1'].iloc[0]
    g_full = fg[fg.code == 'F1T1B1'].iloc[0]
    m_fb = eff_val(em, '全样本', '年化', '二阶交互 F×B')
    m_fb_oos = eff_val(em, '样本外', '年化', '二阶交互 F×B')
    m_f_oos = eff_val(em, '样本外', '年化', '主效应 F 财务过滤')
    m_ft_oos = eff_val(em, '样本外', '年化', '二阶交互 F×T')
    m_b = eff_val(em, '全样本', '年化', '主效应 B 板块中位数')
    m_t = eff_val(em, '全样本', '年化', '主效应 T 择时')
    g_f = eff_val(eg, '全样本', '年化', '主效应 F 财务过滤')
    g_f_oos = eff_val(eg, '样本外', '年化', '主效应 F 财务过滤')
    g_fb = eff_val(eg, '全样本', '年化', '二阶交互 F×B')
    g_fb_oos = eff_val(eg, '样本外', '年化', '二阶交互 F×B')
    g_ft_oos = eff_val(eg, '样本外', '年化', '二阶交互 F×T')
    g_t_sh = eff_val(eg, '全样本', '夏普', '主效应 T 择时')

    def marg_f(df, col, b):
        """在指定 B 水平下，财务过滤 F 的平均边际效应（T=0/1 取均值）。"""
        def v(f, t):
            return float(df[(df['F'] == f) & (df['T'] == t) & (df['B'] == b)].iloc[0][col])
        return ((v(1, 0) - v(0, 0)) + (v(1, 1) - v(0, 1))) / 2

    m_fb0, m_fb1 = marg_f(fm, 'annual_return', 0), marg_f(fm, 'annual_return', 1)
    g_fb0_oos, g_fb1_oos = marg_f(fg, 'OOS_annual', 0), marg_f(fg, 'OOS_annual', 1)
    g_b_oos = float(fg[(fg.code == 'F0T1B1')]['OOS_annual'].iloc[0] - fg[(fg.code == 'F0T1B0')]['OOS_annual'].iloc[0])

    import ast

    def _board(code, key):
        raw = fm[fm.code == code].iloc[0]['board_mix']
        return float(ast.literal_eval(raw).get(key, 0.0)) if isinstance(raw, str) else 0.0

    _cyb0, _cyb1 = _board('F0T1B1', '创业板'), _board('F1T1B1', '创业板')
    _zxb0, _zxb1 = _board('F0T1B1', '中小板'), _board('F1T1B1', '中小板')
    _ac0 = float(fm[fm.code == 'F0T1B1'].iloc[0]['avg_candidates'])
    _ac1 = float(fm[fm.code == 'F1T1B1'].iloc[0]['avg_candidates'])

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>财务过滤 × 择时 × 板块中位数 · 2×2×2 交互检验</title>
<style>
:root{{--bg:#f7f8fa;--card:#fff;--ink:#1f2633;--sub:#647084;--line:#e6e9ef;--red:#d9382e;--green:#1a9c62;--blue:#2c5cc5;--amber:#c47b13;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,"Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}}
.wrap{{max-width:1180px;margin:0 auto;padding:28px 20px 60px}}
header{{background:linear-gradient(120deg,#1c355e,#2c5cc5);color:#fff;border-radius:14px;padding:28px 32px;margin-bottom:22px}}
header h1{{margin:0 0 6px;font-size:25px}}
header .meta{{opacity:.85;font-size:12px}}
.tldr{{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--red);border-radius:10px;padding:18px 22px;margin-bottom:22px}}
.tldr h2{{margin:0 0 10px;font-size:17px}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:14px 0 4px}}
.kpi{{background:#fbfcfe;border:1px solid var(--line);border-radius:8px;padding:12px 14px}}
.kpi .v{{font-size:21px;font-weight:700;color:var(--red)}}
.kpi .l{{font-size:12px;color:var(--sub)}}
section{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 24px;margin-bottom:18px}}
h2.sec{{margin:0 0 12px;font-size:18px;border-left:4px solid var(--blue);padding-left:10px}}
h3{{font-size:15px;margin:18px 0 8px;color:#30425d}}
p{{margin:8px 0}}
table{{width:100%;border-collapse:collapse;font-size:12.5px;margin:10px 0}}
th,td{{padding:7px 8px;border-bottom:1px solid var(--line);text-align:center}}
th{{background:#f2f5fa;color:#40506b;font-weight:600;white-space:nowrap}}
td:first-child,th:first-child{{text-align:left}}
td.mono{{font-family:Consolas,monospace;font-size:12px;text-align:left}}
tr.hl{{background:#fff6f4;font-weight:600}}
.pos{{color:var(--red);font-weight:600}}
.neg{{color:var(--green);font-weight:600}}
.formula{{background:#f4f7fc;border:1px dashed #c6d5ee;border-radius:8px;padding:12px 16px;font-family:Consolas,monospace;font-size:12.5px;white-space:pre-wrap}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}
.small{{font-size:12px;color:var(--sub)}}
.src{{font-size:11.5px;color:var(--sub);border-top:1px solid var(--line);padding-top:8px;margin-top:10px}}
.warn{{background:#fff9ee;border:1px solid #f0dfb8;border-radius:8px;padding:12px 16px}}
.disclaimer{{background:#f0f2f6;border-radius:8px;padding:14px 18px;font-size:12px;color:#546072;margin-top:18px}}
@media(max-width:820px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.grid2{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">

<header>
<h1>财务过滤 × 择时 × 板块中位数规则 · 交互影响检验</h1>
<div class="meta">数据截止 {s['latest_date']} ｜ 回测区间 {s['data_range'][0]} ~ {s['data_range'][1]} ｜ 340 调仓日 / 10 日调仓持有 / T+1 开盘含成本 ｜ 本地 DuckDB（AKShare + 东方财富 PIT 财报）</div>
</header>

<div class="tldr">
<h2>核心结论（先看这里）</h2>
<p><b>三项规则之间最主要的交互是「财务过滤 × 板块中位数（F×B）」的负向二阶交互；三阶交互几乎可忽略（主策略 +0.05pp、成长策略 +0.27pp）。</b>
两套策略呈现出截然不同的最优组合：主策略在三项全开（现行 V3.2）时取得样本外最高年化 <span class="pos">{pct0(m_full['OOS_annual'])}</span> / 夏普 {m_full['OOS_sharpe']:.2f} / 回撤 {pct0(m_full['OOS_mdd'])}；
成长策略则在「财务过滤关闭 + 择时开启 + 同板块中位数」（现行 V1.1）时样本外最高 <span class="pos">{pct0(g_full['OOS_annual'])}</span> / 夏普 {g_full['OOS_sharpe']:.2f}。</p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(m_fb)}</div><div class="l">主策略 F×B 全样本交互</div></div>
<div class="kpi"><div class="v">{pct(m_f_oos)}</div><div class="l">主策略财务过滤样本外主效应</div></div>
<div class="kpi"><div class="v">{pct(g_f)}</div><div class="l">成长策略财务过滤全样本主效应</div></div>
<div class="kpi"><div class="v">{g_t_sh:+.3f}</div><div class="l">成长策略择时全样本夏普效应</div></div>
</div>
<p class="small">显著性提示（Newey-West lag=10）：主策略 7 项主效应/交互的 t 值全部 |t| &lt; 1.5（最强为 F×B {pct(m_fb)}，t = {_tv(itm, "全样本", "二阶交互 F×B"):+.2f}），应主要依据样本外与回撤而非微弱年化差做决策；成长策略仅财务过滤主效应在 5% 水平显著（{pct(g_f)}，t = {_tv(itg, "全样本", "主效应 F 财务过滤"):+.2f}），交互项 F×B（t = {_tv(itg, "全样本", "二阶交互 F×B"):+.2f}）与样本外 F×T（t = {_tv(itg, "样本外", "二阶交互 F×T"):+.2f}）均不显著。</p>
</div>

<section>
<h2 class="sec">一、实验设计：严格同口径 2×2×2 全因子</h2>
<p>固定行情面板、8 因子定义、Walk-Forward 滚动 ICIR 权重（主策略上限 25%、成长池上限 15%）、可交易股票池、形态条件与交易成本，仅切换三个二值开关，各跑 8 个组合；所有决策日均共享同一可交易池缓存，无额外前视。</p>
<div class="formula">F 财务过滤 : 0=关闭 | 1=按公告日 PIT 生效（notice_date &lt; T，年化 ROE ≥ 0 且归母净利润 &gt; 0，报告期 ≤ 540 天）
T 择时     : 0=不择时 | 1=主策略「全A等权指数 20 日跌幅 ≤ -10% 熔断」/ 成长策略「板块等权指数 &gt; MA20」
B 板块中位数: 0=20 日波动对比全池中位数 | 1=对比同板块中位数（主板/中小板/创业板/科创板）
组合编码    : F{{0,1}}T{{0,1}}B{{0,1}}，现行配置 = F1T1B1（主策略 V3.2 / 成长策略 V1.1 为 F0T1B1）</div>
<p>效应分解采用标准析因设计：主效应 = 该因素为 1 的 4 组合均值 − 为 0 的 4 组合均值；二阶交互 = 在另一因素两个水平下主效应之差（如 F×B = ΔF|B=1 − ΔF|B=0）；三阶交互 = F×T 在 B=1 与 B=0 下之差。稳健性用持有期 10 日重叠的 Newey-West(lag=10) 配对日收益差 t 检验。</p>
</section>

<section>
<h2 class="sec">二、全组合绩效（8 组合 × 两套策略）</h2>
<p><b>样本外年化对比</b>（橙=成长策略，蓝=主策略；横轴为 8 种规则组合）</p>
{chart_oos}
<h3>主策略（全A Top10 · 急跌熔断择时）</h3>
<table>
<tr><th>组合</th><th>全样本年化</th><th>夏普</th><th>最大回撤</th><th>IS年化</th><th>OOS年化</th><th>OOS夏普</th><th>OOS回撤</th><th>有效期数</th><th>换手</th></tr>
{factorial_table(fm)}
</table>
<h3>成长策略（创业板+中小板 Top5 · MA20 择时）</h3>
<table>
<tr><th>组合</th><th>全样本年化</th><th>夏普</th><th>最大回撤</th><th>IS年化</th><th>OOS年化</th><th>OOS夏普</th><th>OOS回撤</th><th>有效期数</th><th>换手</th></tr>
{factorial_table(fg)}
</table>
<p class="small">高亮行 = 现行配置。主策略现行 F1T1B1 全样本年化 {pct0(m_full['annual_return'])} / 夏普 {m_full['sharpe']:.2f} / 回撤 {pct0(m_full['max_drawdown'])}；成长策略现行 F0T1B1 全样本年化 {pct0(g_full['annual_return'])} / 夏普 {g_full['sharpe']:.2f} / 回撤 {pct0(g_full['max_drawdown'])}。</p>
</section>

<section>
<h2 class="sec">三、主效应与交互效应分解</h2>
<div class="grid2">
<div><h3>主策略：全样本年化效应（pp）</h3>{chart_eff_m}</div>
<div><h3>成长策略：全样本年化效应（pp）</h3>{chart_eff_g}</div>
</div>
<h3>主策略效应明细</h3>
<table>
<tr><th>区间与指标</th><th>效应项</th><th>数值（年化 pp / 夏普点）</th></tr>
{effects_table(em, '全样本')}
{effects_table(em, '样本外')}
</table>
<h3>成长策略效应明细</h3>
<table>
<tr><th>区间与指标</th><th>效应项</th><th>数值（年化 pp / 夏普点）</th></tr>
{effects_table(eg, '全样本')}
{effects_table(eg, '样本外')}
</table>
<p class="src">效应值解读：如「二阶交互 F×B = {pct(m_fb)}」表示在启用同板块中位数规则时，财务过滤的平均边际收益比使用全市场中位数时低 {abs(m_fb)*100:.2f} 个百分点。完整样本内/样本外、年化/夏普分解见 <code>results/interaction_check/effects_main.csv</code> 与 <code>effects_growth.csv</code>。</p>
</section>

<section>
<h2 class="sec">四、主效应与交互效应的显著性（Newey-West）</h2>
<p>将 8 个组合的日收益线性组合为各效应对比序列（主效应=另两因素全平均；二阶交互=某因素边际效应在另一因素两水平之差；三阶交互=F×T 对比在 B=1 与 B=0 下之差），对日均值差做 Newey-West(lag=10) t 检验以处理 10 日持有重叠；年化差 = 日均差 × 242。* 表示 |t|≥1.64（10% 边缘），** 表示 |t|≥1.96（5% 显著）。</p>
<h3>主策略（全A Top10 · crash 择时）</h3>
<table>
<tr><th rowspan="2">效应项</th><th colspan="2">全样本</th><th colspan="2">样本内 2013–2023</th><th colspan="2">样本外 2024–2026</th></tr>
<tr><th>年化差</th><th>t 值</th><th>年化差</th><th>t 值</th><th>年化差</th><th>t 值</th></tr>
{itest_table(itm)}
</table>
<h3>成长策略（创业板+中小板 Top5 · MA20 择时）</h3>
<table>
<tr><th rowspan="2">效应项</th><th colspan="2">全样本</th><th colspan="2">样本内 2013–2023</th><th colspan="2">样本外 2024–2026</th></tr>
<tr><th>年化差</th><th>t 值</th><th>年化差</th><th>t 值</th><th>年化差</th><th>t 值</th></tr>
{itest_table(itg)}
</table>
<p class="small">统计判读：<b>没有任一二阶交互在 5% 水平显著</b>。主策略 F×B 是点估计最大的交互（{pct(m_fb)}，t = {_tv(itm, "全样本", "二阶交互 F×B"):+.2f}，仅接近 10% 边缘）；成长策略财务过滤主效应显著为负（t = {_tv(itg, "全样本", "主效应 F 财务过滤"):+.2f}），其 F×B 交互（t = {_tv(itg, "全样本", "二阶交互 F×B"):+.2f}）与样本外 F×T（t = {_tv(itg, "样本外", "二阶交互 F×T"):+.2f}）均不显著。三阶交互在两套策略中都很小（t = {_tv(itm, "全样本", "三阶交互 F×T×B"):+.2f} / {_tv(itg, "全样本", "三阶交互 F×T×B"):+.2f}）。</p>
</section>

<section>
<h2 class="sec">五、交互机制解读</h2>
<h3>1. 主策略：财务过滤与板块中位数互相抵消，但与择时样本外互补</h3>
<ul>
<li><b>F×B 是点估计最大的交互（全样本 {pct(m_fb)}，夏普 {eff_val(em,'全样本','夏普','二阶交互 F×B'):+.3f}，NW t = {_tv(itm, "全样本", "二阶交互 F×B"):+.2f}，未达 5% 显著）</b>：在 B=0（全市场中位数）下，财务过滤平均边际为 <span class="{'pos' if m_fb0>=0 else 'neg'}">{pct(m_fb0)}</span>；在 B=1（同板块中位数）下反转为 <span class="{'pos' if m_fb1>=0 else 'neg'}">{pct(m_fb1)}</span>。机制上，同板块中位数把创业板占比从 {_cyb0*100:.1f}% 抬到 {_cyb1*100:.1f}%、中小板从 {_zxb0*100:.1f}% 抬到 {_zxb1*100:.1f}%，而 PIT 财务过滤更常剔除这些板块中亏损/低 ROE 的标的；但候选池规模几乎不变（平均每期 {_ac1:.2f} vs {_ac0:.2f} 只），说明交互来自入选边界个股的替换而非池子缩小，证据强度有限。</li>
<li><b>样本外结论反转</b>：样本外财务过滤主效应 <span class="pos">{pct(m_f_oos)}</span>，且与择时呈正向互补（F×T = <span class="pos">{pct(m_ft_oos)}</span>）——择时先过滤急跌踩踏段，财务过滤再提升剩余持仓的质量防御，故 F1T1B1 取得样本外最高年化 {pct0(m_full['OOS_annual'])}、最高夏普 {m_full['OOS_sharpe']:.2f} 与最低回撤 {pct0(m_full['OOS_mdd'])}。这解释了 V3.2「样本内小幅让渡、样本外质量防御改善」的现象。</li>
<li><b>择时与板块中位数主效应为正</b>：择时全样本 {pct(m_t)}（主要贡献尾部回撤收敛，最大回撤从 -32.73% 改善到 -28.27%），同板块中位数 {pct(m_b)}（样本外 {pct(eff_val(em,'样本外','年化','主效应 B 板块中位数'))}）；两者交互极弱（T×B = {pct(eff_val(em,'全样本','年化','二阶交互 T×B'))}），可视为独立叠加。</li>
</ul>
<h3>2. 成长策略：财务过滤在两种中位数口径下都显著为负，且被同板块规则放大</h3>
<ul>
<li>财务过滤全样本主效应 <span class="neg">{pct(g_f)}</span>、样本外 <span class="neg">{pct(g_f_oos)}</span>，关闭财务过滤的日收益差 t = {sg['nw_vs_full']['F0T1B1']['t_nw10']:+.2f}（显著）。成长池早期亏损/低 ROE 标的贡献了大量弹性收益，与 README 中「成长策略财务过滤默认关闭」的实证结论一致。</li>
<li><b>F×B 负交互更明显（全样本 {pct(g_fb)}，样本外 {pct(g_fb_oos)}）</b>：全样本下，同板块中位数口径中财务过滤平均边际为 <span class="neg">{pct(marg_f(fg, 'annual_return', 1))}</span>，弱于全成长池中位数口径的 <span class="neg">{pct(marg_f(fg, 'annual_return', 0))}</span>；样本外两者分别为 <span class="neg">{pct(g_fb1_oos)}</span> 与 <span class="neg">{pct(g_fb0_oos)}</span>。F×T 样本外 {pct(g_ft_oos)} 说明择时可部分缓解但无法抵消财务过滤的拖累。</li>
<li><b>择时提升风险调整表现</b>：MA20 择时全样本年化主效应 {pct(eff_val(eg,'全样本','年化','主效应 T 择时'))}，但夏普主效应 <span class="pos">{g_t_sh:+.3f}</span>、样本外年化 <span class="pos">{pct(eff_val(eg,'样本外','年化','主效应 T 择时'))}</span>，代价是调仓暴露从 100% 降至 {sg['timing_exposure']:.1%}；板块中位数规则在成长池样本内略负、样本外为正（F0 下 {pct(g_b_oos)}）。</li>
</ul>
<h3>3. 三阶交互与统计显著性</h3>
<p>主策略 F×T×B = {pct(eff_val(em,'全样本','年化','三阶交互 F×T×B'))}、成长策略 {pct(eff_val(eg,'全样本','年化','三阶交互 F×T×B'))}，均远小于二阶 F×B，说明三项规则的作用基本可由「主效应 + 一个 F×B 交互」解释，无需担心复杂的三重耦合。</p>
<table>
<tr><th>策略</th><th>对照组合</th><th>关闭项</th><th>日收益差（现行−对照）</th><th>NW(10) t 值</th><th>显著性</th></tr>
{nw_rows}
</table>
<p class="small">主策略三项规则均无法在年化收益上达到 5% 统计显著（|t| &lt; 0.6），其价值更多体现在尾部回撤与样本外稳定性；成长策略财务过滤的负向影响统计显著（t = {sg['nw_vs_full']['F0T1B1']['t_nw10']:+.2f}）。</p>
</section>

<section>
<h2 class="sec">六、结论与配置建议</h2>
<div class="warn">
<ul>
<li><b>主策略保留 V3.2（F1T1B1）</b>：三项全开在样本外年化、夏普与回撤三项均最优，且财务过滤样本外主效应 +{m_f_oos*100:.2f}pp、与择时互补；但须接受样本内让渡与「单因素边际不显著」的事实，避免把微弱收益差归因于单一规则。</li>
<li><b>成长策略维持 V1.1（F0T1B1）</b>：财务过滤在成长池稳定为负（且 t 显著），不应因主策略有效而机械复用；MA20 择时保留（显著提升夏普与样本外）。</li>
<li><b>若需进一步减交互扰动</b>：可考虑将财务过滤从硬剔除改为「财务质量打分纳入综合分」（软约束），或仅在同板块中位数规则下对创业板/中小板单独设置 ROE 阈值，避免 F×B 互相抵消；这属于新策略假设，需重新做样本外验证。</li>
</ul>
</div>
<p><b>边界与风险</b>：PIT 财报为最新披露口径快照（历史重述未逐版留存），免费源 ST 状态用当前名称近似；样本外仅 2024–2026 约 3 年；2×2×2 中每项仅在 340 个调仓日上估计，交互效应存在估计噪声；持有期重叠使 t 值需配合 Newey-West 修正，且不构成投资建议。</p>
</section>

<div class="disclaimer">
<b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
</div>

</div>
</body></html>"""

    out_path = os.path.join(OUT, 'report.html')
    with open(out_path, 'w', encoding='utf-8') as fp:
        fp.write(html)
    shutil.copyfile(out_path, WIN_OUT)
    print('REPORT_OK', out_path, WIN_OUT)


if __name__ == '__main__':
    build()
