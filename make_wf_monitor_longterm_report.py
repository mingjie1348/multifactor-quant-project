"""生成 Walk-Forward 三参数「更长期滚动样本外监控」专题报告（账簿晨报主题，纯内联 SVG）。

运行：python3 make_wf_monitor_longterm_report.py
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from make_trend_report import REPORT_CSS
from make_wf_monitor_report import svg_line, svg_bars, table

OUT = os.path.join(RESULTS_DIR, 'wf_monitor_longterm')
RED, PINE, OCHRE, GREY, INK2 = '#B53227', '#1F6B52', '#8A641C', '#B8AF99', '#4B473D'
YEARS = list(range(2013, 2027))
REGIMES = [('R13_15', '2013–15'), ('R16_19', '2016–19'),
           ('R20_23', '2020–23'), ('R24_26', '2024–26')]


def pct(x, d=2, sign=False):
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x*100:+.{d}f}%' if sign else f'{x*100:.{d}f}%'


def num(x, d=2, sign=False):
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x:+.{d}f}' if sign else f'{x:.{d}f}'


def cls(x):
    if x is None or not np.isfinite(x) or abs(x) < 1e-9:
        return ''
    return 'pos' if x > 0 else 'neg'


def esc(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def row_of(rows, key):
    return next((r for r in rows if r['key'] == key), None)


def theme_svg(svg):
    """把复用的旧监控 SVG 配色映射到账簿晨报主题。"""
    return (svg.replace('background:#fff', 'background:#FAF7ED')
               .replace('#e8ecf2', '#E4DDCB')
               .replace('#b9c2d0', '#B8AF99')
               .replace('#7c8799', '#6B6555')
               .replace('#40506b', '#4B473D'))


def win_str(r, field, base_key):
    """基线自身相对基线的滚动胜率无意义，显示为基线标记。"""
    if r['key'] == base_key and 'vs_base' in field:
        return '—（基线）'
    return pct(r.get(field), 1)


def main():
    S = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    M, G = S['strategies']['main'], S['strategies']['growth']
    MR, GR = M['configs'], G['configs']
    mb, gb = M['baseline_key'], G['baseline_key']
    m0, g0 = row_of(MR, mb), row_of(GR, gb)
    m_nav = pd.read_csv(os.path.join(OUT, 'main_nav.csv'), index_col=0)
    g_nav = pd.read_csv(os.path.join(OUT, 'growth_nav.csv'), index_col=0)
    m_roll = pd.read_csv(os.path.join(OUT, 'main_rolling3y.csv'), index_col=0)
    g_roll = pd.read_csv(os.path.join(OUT, 'growth_rolling3y.csv'), index_col=0)

    # 主策略窗口扫描
    win_rows = sorted([r for r in MR if r['tag'] == 'scan_window'], key=lambda r: r['window'])
    win_table = table(
        ['回看窗口(期)', '约合年数', '全样本年化', '夏普', '有效ICIR段年化', '1年胜率(vs基线)',
         '3年胜率(vs基线)', '5年胜率(vs等权)', '年度超额胜率', 'NW t'],
        [{'回看窗口(期)': (f'<b>W{r["window"]}</b>' if r['key'] == mb else f'W{r["window"]}'),
          '约合年数': f'{r["window"]/25.2:.1f}',
          '全样本年化': pct(r['annual_return']), '夏普': num(r['sharpe']),
          '有效ICIR段年化': pct(r.get('ICIR_15_26_ann')),
          '1年胜率(vs基线)': win_str(r, 'r1y_win_vs_base', mb),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          '年度超额胜率': pct(r.get('year_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in win_rows])

    # 上限与收缩（单维扫描）
    cap_rows = sorted([r for r in MR if r['tag'] == 'scan_cap'], key=lambda r: r['max_weight'])
    shr_rows = sorted([r for r in MR if r['tag'] == 'scan_shrink'], key=lambda r: r['shrink'])
    c125 = next(r for r in cap_rows if abs(r['max_weight'] - 0.125) < 1e-9)
    c015 = next((r for r in cap_rows if abs(r['max_weight'] - 0.15) < 1e-9), c125)
    c020 = next(r for r in cap_rows if abs(r['max_weight'] - 0.20) < 1e-9)
    cap_table = table(
        ['单因子上限', '全样本年化', '夏普', '有效ICIR段', '3年胜率(vs基线)', '5年胜率(vs等权)', '年度超额胜率', 'NW t'],
        [{'单因子上限': (f'<b>{r["max_weight"]:.3f}</b>' if r['key'] == mb else f'{r["max_weight"]:.3f}'),
          '全样本年化': pct(r['annual_return']), '夏普': num(r['sharpe']),
          '有效ICIR段': pct(r.get('ICIR_15_26_ann')),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', gb if r['strategy'] == 'growth' else mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          '年度超额胜率': pct(r.get('year_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in cap_rows])
    shr_table = table(
        ['收缩系数 λ', '全样本年化', '夏普', '有效ICIR段', '3年胜率(vs基线)', '5年胜率(vs等权)', '年度超额胜率', 'NW t'],
        [{'收缩系数 λ': (f'<b>{r["shrink"]:.2f}</b>' if r['key'] == mb else f'{r["shrink"]:.2f}'),
          '全样本年化': pct(r['annual_return']), '夏普': num(r['sharpe']),
          '有效ICIR段': pct(r.get('ICIR_15_26_ann')),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', gb if r['strategy'] == 'growth' else mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          '年度超额胜率': pct(r.get('year_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in shr_rows])

    # 联合网格稳健区：按 3 年胜率与全样本年化的双条件筛选
    joint = [r for r in MR if r['tag'] == 'joint']
    joint_top = sorted(joint, key=lambda r: -(r.get('r3y_win_vs_base') or 0))[:8]
    joint_table = table(
        ['参数组合', '窗口', '上限', '收缩', '全样本年化', '有效ICIR段', '3年胜率(vs基线)', '5年胜率(vs等权)', 'NW t'],
        [{'参数组合': (f'<b>{esc(r["key"])}</b>' if r['key'] == mb else esc(r['key'])),
          '窗口': r['window'], '上限': f'{r["max_weight"]:.2f}', '收缩': f'{r["shrink"]:.2f}',
          '全样本年化': pct(r['annual_return']), '有效ICIR段': pct(r.get('ICIR_15_26_ann')),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', gb if r['strategy'] == 'growth' else mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in joint_top])

    # 制度块与前后半样本一致性
    regime_svg = theme_svg(svg_bars(
        [lbl for _, lbl in REGIMES],
        [('主策略基线', RED, [m0.get(f'{k}_ex', np.nan) for k, _ in REGIMES]),
         ('成长基线', PINE, [g0.get(f'{k}_ex', np.nan) for k, _ in REGIMES])],
        width=680, height=260))
    consistency_table = table(
        ['分段', '主策略年化', '主策略超额(vs等权)', '主策略夏普', '成长年化', '成长超额(vs等权)', '成长夏普'],
        [{'分段': name, '主策略年化': pct(m0.get(f'{k}_ann')),
          '主策略超额(vs等权)': f'<span class="{cls(m0.get(f"{k}_ex"))}">{pct(m0.get(f"{k}_ex"), 2, True)}</span>',
          '主策略夏普': num(m0.get(f'{k}_sharpe')),
          '成长年化': pct(g0.get(f'{k}_ann')),
          '成长超额(vs等权)': f'<span class="{cls(g0.get(f"{k}_ex"))}">{pct(g0.get(f"{k}_ex"), 2, True)}</span>',
          '成长夏普': num(g0.get(f'{k}_sharpe'))}
         for k, name in REGIMES + [('H1_13_19', '前半 2013–19'),
                                   ('H2_20_26', '后半 2020–26'),
                                   ('ICIR_15_26', '有效 ICIR 段 2015–26')]])

    # 14 年度超额条形图（主策略基线）
    year_svg = theme_svg(svg_bars([str(y)[2:] for y in YEARS],
                        [('主策略年度超额', RED, [m0.get(f'EX{y}', np.nan) for y in YEARS])],
                        width=1120, height=250))

    # 3 年滚动曲线
    nav_dates = list(m_roll.index)
    roll_series = [
        ('主基线 W36/C0.25/S0', RED, m_roll[mb].to_numpy(dtype=float), None),
        ('长窗口 W96/C0.25/S0', OCHRE, m_roll['W96_C0.250_S0.00'].to_numpy(dtype=float), None),
        ('超长窗口 W144/C0.25/S0', INK2, m_roll['W144_C0.250_S0.00'].to_numpy(dtype=float), '6,3'),
        ('强收缩 S0.50', PINE, m_roll['W36_C0.250_S0.50'].to_numpy(dtype=float), '3,3'),
    ]
    roll_series = [(a, b, c, d) for a, b, c, d in roll_series if np.isfinite(c).any()]
    roll_svg = theme_svg(svg_line(nav_dates, roll_series, width=1120, height=290, pct_y=True))

    nav_series = [
        ('主策略基线', RED, m_nav[mb].to_numpy(dtype=float), None),
        ('等权基准', GREY, m_nav['bench'].to_numpy(dtype=float), None),
        ('在线自适应选参', PINE, m_nav['adaptive'].to_numpy(dtype=float), '5,3'),
    ]
    nav_svg = theme_svg(svg_line(list(m_nav.index), nav_series, width=1120, height=280, pct_y=False))

    # 成长策略参数扫描摘要
    g_win = sorted([r for r in GR if r['tag'] == 'scan_window'], key=lambda r: r['window'])
    g_summary = table(
        ['成长回看窗口', '全样本年化', '夏普', '有效ICIR段', '3年胜率(vs基线)', '5年胜率(vs等权)', 'NW t'],
        [{'成长回看窗口': (f'<b>W{r["window"]}</b>' if r['key'] == gb else f'W{r["window"]}'),
          '全样本年化': pct(r['annual_return']), '夏普': num(r['sharpe']),
          '有效ICIR段': pct(r.get('ICIR_15_26_ann')),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', gb if r['strategy'] == 'growth' else mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in g_win])
    g_top = sorted(GR, key=lambda r: -(r['annual_return'] or -9))[:6]
    g_cap_shr = table(
        ['参数组合', '上限', '收缩', '全样本年化', '有效ICIR段', '3年胜率(vs基线)', '5年胜率(vs等权)', 'NW t'],
        [{'参数组合': (f'<b>{esc(r["key"])}</b>' if r['key'] == gb else esc(r['key'])),
          '上限': f'{r["max_weight"]:.2f}', '收缩': f'{r["shrink"]:.2f}',
          '全样本年化': pct(r['annual_return']), '有效ICIR段': pct(r.get('ICIR_15_26_ann')),
          '3年胜率(vs基线)': win_str(r, 'r3y_win_vs_base', gb if r['strategy'] == 'growth' else mb),
          '5年胜率(vs等权)': pct(r.get('r5y_win_vs_bench'), 1),
          'NW t': f'<span class="{cls(r.get("t_nw10"))}">{num(r.get("t_nw10"), 2, True)}</span>'}
         for r in g_top])

    ma, ga = M['adaptive'], G['adaptive']
    adapt_table = table(
        ['策略', '自适应选参年化', '夏普', '相对基线 NW t', '结论'],
        [{'策略': '主策略', '自适应选参年化': pct(ma['annual_return']),
          '夏普': num(ma['sharpe']),
          '相对基线 NW t': f'<span class="{cls(ma["t_nw10_vs_base"])}">{num(ma["t_nw10_vs_base"], 2, True)}</span>',
          '结论': '显著劣于固定基线' if ma['t_nw10_vs_base'] < -1.96 else '无显著增益'},
         {'策略': '成长策略', '自适应选参年化': pct(ga['annual_return']),
          '夏普': num(ga['sharpe']),
          '相对基线 NW t': f'<span class="{cls(ga["t_nw10_vs_base"])}">{num(ga["t_nw10_vs_base"], 2, True)}</span>',
          '结论': '显著劣于固定基线' if ga['t_nw10_vs_base'] < -1.96 else '无显著增益'}])

    best_main = max(MR, key=lambda r: r['annual_return'])
    best_3y = max([r for r in MR if r.get('r3y_win_vs_base', -1) < 0.999],
                  key=lambda r: (r.get('r3y_win_vs_base') or -1, r['annual_return']))

    html = f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Walk-Forward 三参数 · 更长期滚动样本外监控</title>
<style>{REPORT_CSS}</style>
<style>
.chartbox{{background:var(--paper-2);border:1px solid var(--rule-soft);padding:10px;margin:12px 0;overflow-x:auto}}
.chartbox svg{{display:block;max-width:100%;height:auto;margin:0 auto}}
.kpi .l{{line-height:1.5}}
</style></head><body>
<div class="topbar"><div class="topbar-in">
<a class="brand" href="../../index.html">← 返回预测总览</a>
<div class="navlinks">
<a class="nv" href="../wf_monitor/report.html">原 WF 监控</a>
<a class="nv" href="#s1">01 口径</a><a class="nv" href="#s2">02 窗口</a><a class="nv" href="#s3">03 上限与收缩</a>
<a class="nv" href="#s4">04 制度块</a><a class="nv" href="#s5">05 成长对照</a><a class="nv" href="#s6">06 调参检验</a>
<a class="nv" href="#s7">07 风险</a>
</div></div></div>
<div class="wrap">
<header>
<div class="hd-kicker">量衡 QUANT LEDGER · 参数稳定性专题</div>
<h1>Walk-Forward 三参数 · 更长期滚动样本外监控</h1>
<div class="meta">数据区间 {S['data_range'][0]} ~ {S['data_range'][1]}（{S['n_rebal']} 个调仓日） ·
评估起点 {S['eval_start']}（14 个年度 / 4 个制度块） · 有效 ICIR 段 {S['effective_icir_start']} 起 ·
滚动窗口 1 / 3 / 5 年 · 数据源：本地 DuckDB（AKShare 免费源）</div>
</header>

<div class="tldr">
<h2>核心结论</h2>
<p>把评估从 2016 前移到 2013、把回看窗口扩到 144 期（约 12 年）、并把滚动胜率拉长到 3 年与 5 年后，
现行主策略 <b>{mb}</b>（全样本 {pct(m0['annual_return'])}，夏普 {num(m0['sharpe'])}，
3 年/5 年滚动跑赢等权 {pct(m0.get('r3y_win_vs_bench'),1)} / {pct(m0.get('r5y_win_vs_bench'),1)}）
仍是最优的稳健选择之一。<b>三个新发现</b>：① 回看窗口拉长到 48 期以上收益衰减明显
（W48 / W72 / W96 相对基线 NW t={num(row_of(MR,'W48_C0.250_S0.00').get('t_nw10'),2,True)} /
{num(row_of(MR,'W72_C0.250_S0.00').get('t_nw10'),2,True)} / {num(row_of(MR,'W96_C0.250_S0.00').get('t_nw10'),2,True)}，
W120 / W144 仍落后但未达 5% 显著），长记忆不适合本策略；
② 主策略收益集中在前半段（2013–19 {pct(m0.get('H1_13_19_ann'))} vs 2020–26 {pct(m0.get('H2_20_26_ann'))}），
R20–23 制度块超额 {pct(m0.get('R20_23_ex'),2,True)}；
③ 成长策略在 C15% 下加入轻度收缩 S0.20 可升至 {pct(row_of(GR,'W36_C0.150_S0.20')['annual_return'])}
（NW t={num(row_of(GR,'W36_C0.150_S0.20').get('t_nw10'),2,True)}，不显著），列为观察项。
<b>结论：不调参，维持现行 W36 / C0.25 / S0（成长 W36 / C0.15 / S0）。</b></p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(m0['annual_return'])}</div><div class="l">主策略基线全样本年化（2013–26）</div></div>
<div class="kpi"><div class="v">{pct(m0.get('ICIR_15_26_ann'))}</div><div class="l">有效 ICIR 段年化（2015–26）</div></div>
<div class="kpi"><div class="v">{pct(m0.get('r3y_win_vs_bench'),1)}</div><div class="l">3 年滚动超额胜率（vs 等权）</div></div>
<div class="kpi"><div class="v">{num(ma['t_nw10_vs_base'],2,True)}</div><div class="l">在线自适应选参 NW t（vs 基线）</div></div>
</div>
</div>

<section id="s1"><h2 class="sec">01 · 口径与长期扩展</h2>
<p>本专题相对既有 <a href="../results/wf_monitor/report.html">2016–2026 监控</a> 做了五项扩展，
回测口径完全不变（T+1 开盘、10 日持有、双边成本、PIT 财务质量硬过滤、急跌熔断择时；成长策略 Top5 + MA20 择时）：</p>
<table><thead><tr><th>维度</th><th>原监控</th><th>本次长期监控</th></tr></thead><tbody>
<tr><td>评估起点</td><td>2016-01-01（11 年度）</td><td>2013-01-01（14 年度 / 340 调仓日）</td></tr>
<tr><td>回看窗口</td><td>12–72 期（约 0.5–6 年）</td><td>12–144 期（约 0.5–12 年），新增 96 / 120 / 144</td></tr>
<tr><td>滚动评估窗口</td><td>242 日（1 年）</td><td>242 / 726 / 1210 日（1 / 3 / 5 年）+ 滚动夏普</td></tr>
<tr><td>制度分块</td><td>2 年一块（5 块）</td><td>3–4 年一块（4 块）+ 前后半样本 + 有效 ICIR 段</td></tr>
<tr><td>在线调参检验</td><td>2018 起</td><td>2016 起（每年初用过去 3 年已实现净值选参）</td></tr>
</tbody></table>
<div class="warnbox"><b>预热期说明</b>：权重函数要求已到期 IC 不少于 {S['warmup_periods']} 期，
2013 年起前约 2 年为等权预热；超长窗口（96 / 120 / 144 期）在 2015 年前同样处于渐进扩窗阶段。
因此判断「有效 ICIR 段」应以 2015-01-01 之后的 {pct(m0.get('ICIR_15_26_ann'))} 为准，避免把预热期误读为策略表现。</div>
</section>

<section id="s2"><h2 class="sec">02 · 回看窗口：12 → 144 期</h2>
<p>回看窗口决定 ICIR 估计的「记忆长度」。窗口过短易追噪声，过长则对风格切换反应迟钝。
从 12 期一路拉到 144 期，现行 36 期（{pct(m0['annual_return'])}）处于全样本年化与有效 ICIR 段
（{pct(m0.get('ICIR_15_26_ann'))}）的稳健高位；窗口拉长到 48 期以上出现明显衰减：
W48 / W72 / W96 全样本年化 {pct(row_of(MR,'W48_C0.250_S0.00')['annual_return'])} /
{pct(row_of(MR,'W72_C0.250_S0.00')['annual_return'])} /
{pct(row_of(MR,'W96_C0.250_S0.00')['annual_return'])}，
相对基线 NW t 为 {num(row_of(MR,'W48_C0.250_S0.00')['t_nw10'],2,True)} /
{num(row_of(MR,'W72_C0.250_S0.00')['t_nw10'],2,True)} /
{num(row_of(MR,'W96_C0.250_S0.00')['t_nw10'],2,True)}（达 5% 显著）；
W120 / W144 为 {pct(row_of(MR,'W120_C0.250_S0.00')['annual_return'])} /
{pct(row_of(MR,'W144_C0.250_S0.00')['annual_return'])}（t 分别为
{num(row_of(MR,'W120_C0.250_S0.00')['t_nw10'],2,True)} / {num(row_of(MR,'W144_C0.250_S0.00')['t_nw10'],2,True)}，未达显著）。
长期口径下「记忆过长」比「记忆过短」更伤收益。</p>
<div class="tscroll">{win_table}</div>
<h3>3 年滚动年化收益（每 20 交易日采样）</h3>
<div class="chartbox">{roll_svg}</div>
<p class="small">图中 3 年滚动窗口过滤了短期风格扰动；超长窗口（W96 / W144）曲线长期位于基线下方，印证长记忆参数的持续拖累。</p>
</section>

<section id="s3"><h2 class="sec">03 · 单因子上限与权重收缩</h2>
<h3>单因子上限（window=36, shrink=0）</h3>
<div class="tscroll">{cap_table}</div>
<h3>权重收缩系数 λ（window=36, max_weight=0.25）</h3>
<div class="tscroll">{shr_table}</div>
<p>单因子上限各档差异有限：最优为 C0.20 档全样本 {pct(c020['annual_return'])}（NW t={num(c020.get('t_nw10'),2,True)}，较基线 {(c020['annual_return']-m0['annual_return'])*100:+.2f}pp，不显著）；
C0.15 为 {pct(c015['annual_return'])}（t={num(c015.get('t_nw10'),2,True)}，落后但不显著），C0.125 降至 {pct(c125['annual_return'])}（t={num(c125.get('t_nw10'),2,True)}，显著落后）；
C0.35 / C0.50 / C1.00 集中在 {pct(min(r['annual_return'] for r in cap_rows if r['max_weight'] >= 0.35))}–{pct(max(r['annual_return'] for r in cap_rows if r['max_weight'] >= 0.35))}（t 均为负、不显著）。
现行 C0.25 仍处平台区，维持 C0.25。收缩系数 λ 一旦大于 0，全样本年化一律降至
{pct(min(r['annual_return'] for r in shr_rows))}–{pct(max(r['annual_return'] for r in shr_rows))}
（NW t 介于 {num(min(r['t_nw10'] for r in shr_rows),2,True)} ~ {num(max(r['t_nw10'] for r in shr_rows),2,True)}），
多数档位达显著拖累，说明向等权回退会稀释 ICIR 的有效信息，主策略维持 S0。</p>
<h3>三维联合网格：3 年滚动胜率最高 8 组</h3>
<div class="tscroll">{joint_table}</div>
<p class="small">联合网格覆盖 window∈{{36,60,96,120}} × cap∈{{0.15,0.25,0.50}} × shrink∈{{0,0.25,0.50}}，
共 {len(joint)} 组；按 3 年滚动相对基线胜率排序。最高胜率组合 {esc(best_3y['key'])} 的 NW t 仍为
{num(best_3y.get('t_nw10'),2,True)}，不构成统计显著的调参依据。</p>
</section>

<section id="s4"><h2 class="sec">04 · 长制度块与前后半样本一致性</h2>
<p>把 14 年切成 4 个 3–4 年制度块，并做 2013–19 / 2020–26 前后半样本对照，
检验基线收益是否只来自某一段行情。</p>
<div class="chartbox">{regime_svg}</div>
<div class="tscroll">{consistency_table}</div>
<p>主策略基线呈现明显的前后段衰减：前半 2013–19 年化 {pct(m0.get('H1_13_19_ann'))}
（超额 {pct(m0.get('H1_13_19_ex'),2,True)}），后半 2020–26 降至 {pct(m0.get('H2_20_26_ann'))}
（超额 {pct(m0.get('H2_20_26_ex'),2,True)}），其中 R20–23 是唯一跑输等权的制度块
（{pct(m0.get('R20_23_ex'),2,True)}）；R24–26 回升至 {pct(m0.get('R24_26_ex'),2,True)}。
成长策略前后半衰减较缓：前半 2013–19 年化 {pct(g0.get('H1_13_19_ann'))}、后半 2020–26 为 {pct(g0.get('H2_20_26_ann'))}，降幅远小于主策略，仍更均衡。</p>
<h3>主策略基线 14 个年度超额（相对等权基准，百分点）</h3>
<div class="chartbox">{year_svg}</div>
<p class="small">年度超额胜率 {pct(m0.get('year_win_vs_bench'),1)}（{sum(1 for y in YEARS if (m0.get(f'EX{y}') or -9)>0)}/{len(YEARS)} 年），
年度超额中位数 {pct(m0.get('year_ex_median'),2,True)}。</p>
</section>

<section id="s5"><h2 class="sec">05 · 成长策略同口径对照</h2>
<p>成长策略现行基线 <b>{gb}</b>（全样本 {pct(g0['annual_return'])}，夏普 {num(g0['sharpe'])}），
同样在更长窗口与更长期制度块下检验。</p>
<div class="tscroll">{g_summary}</div>
<h3>全样本年化最高 6 组</h3>
<div class="tscroll">{g_cap_shr}</div>
<p class="small">成长池内长窗口（W96–144）同样没有稳定优势，但轻度收缩值得记录：
在 C0.15 下取 S0.20 的全样本年化 {pct(row_of(GR,'W36_C0.150_S0.20')['annual_return'])}
（有效 ICIR 段 {pct(row_of(GR,'W36_C0.150_S0.20').get('ICIR_15_26_ann'))}，
3 年滚动相对基线胜率 {pct(row_of(GR,'W36_C0.150_S0.20').get('r3y_win_vs_base'),1)}），
较现行基线高 {pct(row_of(GR,'W36_C0.150_S0.20')['annual_return'] - g0['annual_return'],2,True)}，
但 NW t={num(row_of(GR,'W36_C0.150_S0.20')['t_nw10'],2,True)} 未达统计显著，
因此仅作低换手观察变体，成长策略默认仍维持 {gb}。</p>
</section>

<section id="s6"><h2 class="sec">06 · 在线自适应选参：更长周期仍无增益</h2>
<p>每年初仅用过去 3 年已实现日收益挑选夏普最高的参数组，下一年持有（无前视）。
把检验起点从 2018 前移到 2016 后，两套策略的自适应净值都大幅落后固定基线。</p>
<div class="tscroll">{adapt_table}</div>
<div class="chartbox">{nav_svg}</div>
<p class="small">净值曲线显示：参数「择优」在样本内追高、在制度切换时反复错配，
长期滚动监控下仍应坚持固定且经过样本外验证的参数。</p>
</section>

<section id="s7"><h2 class="sec">07 · 风险提示与复现</h2>
<div class="warn"><ul>
<li><b>样本长度上限</b>：本地行情自 2012-01-04 起，14 年只覆盖约两轮完整牛熊；144 期回看窗口的有效 ICIR 历史不足，早期结果受渐进扩窗影响。</li>
<li><b>预热与多重检验</b>：前 24 期为等权预热；本专题比较 {len(MR)}（主）+ {len(GR)}（成长）组参数，存在多重比较偏差，任何单一 |t| &lt; 2 的优劣都不应解读为稳定 alpha。</li>
<li><b>数据口径</b>：免费公开源无完整历史 ST 状态（以当前名称近似），行业映射 2013–2018 覆盖偏低；净值含 T+1 开盘成交与双边成本假设，未计冲击成本。</li>
<li><b>结论边界</b>：长期监控支持「维持现行参数、不做在线调参」，不保证未来制度下 W36/C0.25/S0 仍最优。</li>
</ul></div>
<p class="small">复现：<code>run_wf_monitor_longterm.py</code> → <code>make_wf_monitor_longterm_report.py</code>；
核心数据 <code>results/wf_monitor_longterm/summary.json</code>、<code>main_configs.csv</code>、<code>growth_configs.csv</code>、
<code>main_rolling_diag.csv</code>、<code>growth_rolling_diag.csv</code>。</p>
</section>

<div class="disclaimer"><b>数据与免责声明</b>：数据来源为本地 DuckDB（AKShare 免费源：新浪日线 / 百度 PB / 申万行业 / 东方财富财报 / 交易所列表）。以上基于公开数据的量化研究，仅供参考，不构成投资建议。市场有风险，投资需谨慎；过往表现不预示未来收益。</div>
</div></body></html>'''

    dst = os.path.join(OUT, 'report.html')
    with open(dst, 'w', encoding='utf-8') as fp:
        fp.write(html)
    print(f'REPORT_OK {dst} {len(html)} bytes')
    win_path = os.environ.get('WF_LONGTERM_WIN_OUT', '')
    if win_path:
        os.makedirs(win_path, exist_ok=True)
        with open(os.path.join(win_path, 'wf_monitor_longterm_report.html'), 'w', encoding='utf-8') as fp:
            fp.write(html)
        print('WIN_COPY_OK', win_path)


if __name__ == '__main__':
    main()
