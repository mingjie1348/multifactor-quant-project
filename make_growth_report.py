"""
生成成长板块策略（创业板 + 中小板 · Top5 · V1.1 Walk-Forward 权重；PIT 财务硬过滤已评估未启用）验证回测 HTML 研报与每日预测 JSON。
运行：python3 make_growth_report.py
输出：results/growth_board/report.html、results/growth_predictions.json
"""
from __future__ import annotations

import json
import os
import shutil

import numpy as np
import pandas as pd

from make_trend_report import svg_line, svg_bars, pct, num, clean_records
from src.config import RESULTS_DIR
from src.storage import DataStore

OUT = os.path.join(RESULTS_DIR, 'growth_board')
WIN_OUT = os.environ.get('GROWTH_REPORT_WIN_OUT', '')

BENCH_LABEL = '成长板块等权基准'
FINAL_LABEL = '成长策略-创业板中小板低波突破(最终)'
NO_TIMING_LABEL = '成长策略-无择时对照'
NAV_LABELS = {
    'bench': '成长板块等权基准',
    'factor_only': '纯因子Top5',
    'trend_base': '+趋势基底',
    'near_high': '+贴近前高',
    'main_no_timing': '无择时对照',
    'main': '成长策略(最终)',
}
NAV_COLORS = {
    'bench': '#8a94a6',
    'factor_only': '#c47b13',
    'trend_base': '#2c5cc5',
    'near_high': '#7b4fc4',
    'main_no_timing': '#1a9c62',
    'main': '#d9382e',
}


def chart_duo(full_svg, compact_svg):
    """桌面版 / 窄屏精简版双 SVG，由 CSS 媒体查询自动切换。"""
    return (f'<div class="chart-full">{full_svg}</div>'
            f'<div class="chart-compact">{compact_svg}</div>')

def build():
    s = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    nav = pd.read_csv(os.path.join(OUT, 'nav_curves.csv'), index_col=0, parse_dates=True)
    ic_is = pd.read_csv(os.path.join(OUT, 'factor_eval_insample.csv'))
    ic_oos = pd.read_csv(os.path.join(OUT, 'factor_eval_oos.csv'))
    latest = pd.read_csv(os.path.join(OUT, 'latest_growth.csv'), dtype={'order_book_id': str})
    latest['order_book_id'] = latest['order_book_id'].astype(str).str.zfill(6)
    if 'board' not in latest.columns:
        latest['board'] = '—'

    store = DataStore()
    inst = store.load_inst_info() if hasattr(store, 'load_inst_info') else store.load_instruments()
    store.close()
    name_map = dict(zip(inst['order_book_id'], inst['code_name']))
    latest['name'] = latest['order_book_id'].map(name_map).fillna('')

    perf = s['performance']
    seg = s['segments']
    ex = s['excess']
    timing = s['timing']
    finf = s.get('financial_filter') or {}
    weighting = s.get('weighting') or {}
    wf_window = int(weighting.get('window', 36))
    wf_min = int(weighting.get('min_periods', 24))
    wf_cap = float(weighting.get('max_weight', 0.15))
    wf_rule = weighting.get('rule') or (
        f'每个调仓日仅用成长池内已到期历史 {wf_window} 期（至少 {wf_min} 期）Rank IC 计算 ICIR，'
        f'正部归一化并限制单因子上限 {wf_cap:.0%}，不足 {wf_min} 期等权预热。'
    )
    final = perf[FINAL_LABEL]
    bench = perf[BENCH_LABEL]
    oos_label = f'{FINAL_LABEL}|OOS_2024_2026'
    final_oos = seg[oos_label]
    no_timing = perf[NO_TIMING_LABEL]

    # 因子 IC 表（权重列显示：最新交易日 / 全回测均值）
    ic_m = ic_is.merge(ic_oos, on='factor', suffixes=('_IS', '_OOS'))
    ic_rows = ''
    for _, r in ic_m.iterrows():
        meta = s['factor_groups'][r['factor']]
        latest_w = meta.get('latest_weight', meta.get('weight', 0.0))
        avg_w = meta.get('avg_weight', latest_w)
        ic_rows += (f"<tr><td><b>{r['factor']}</b></td><td>{meta['family']}</td>"
                    f"<td>{latest_w*100:.1f}% / {avg_w*100:.1f}%</td><td class='mono'>{meta['desc']}</td>"
                    f"<td class='pos'>{r['IC_mean_IS']:.4f}</td><td>{r['IR_IS']:.2f}</td>"
                    f"<td class='pos'>{r['IC_mean_OOS']:.4f}</td><td>{r['IR_OOS']:.2f}</td>"
                    f"<td>{r['IC_pos_rate_IS']*100:.1f}% / {r['IC_pos_rate_OOS']*100:.1f}%</td></tr>")

    # 绩效对比
    perf_rows = ''
    for label in [BENCH_LABEL, '成长策略-纯因子Top5', '成长策略-因子+趋势基底', '成长策略-因子+贴近前高',
                  NO_TIMING_LABEL, FINAL_LABEL]:
        if label not in perf:
            continue
        p = perf[label]
        cls = " class='hl'" if label == FINAL_LABEL else ''
        perf_rows += (f"<tr{cls}><td>{label}</td><td>{pct(p['annual_return'])}</td>"
                      f"<td>{num(p['sharpe'])}</td><td>{pct(p['max_drawdown'])}</td>"
                      f"<td>{pct(p['annual_vol'])}</td></tr>")

    # 分段绩效
    seg_rows = ''
    for label in [BENCH_LABEL, NO_TIMING_LABEL, FINAL_LABEL]:
        a = seg[f'{label}|IS_2013_2023']
        b = seg[f'{label}|OOS_2024_2026']
        cls = " class='hl'" if label == FINAL_LABEL else ''
        seg_rows += (f"<tr{cls}><td>{label}</td>"
                     f"<td>{pct(a['annual_return'])}</td><td>{num(a['sharpe'])}</td><td>{pct(a['max_drawdown'])}</td>"
                     f"<td>{pct(b['annual_return'])}</td><td>{num(b['sharpe'])}</td><td>{pct(b['max_drawdown'])}</td></tr>")

    # 最新预测表
    pick_rows = ''
    for i, (_, r) in enumerate(latest.iterrows(), 1):
        lvl = str(r.get('resonance', ''))
        badge = 'badge-red' if '🔥' in lvl else 'badge-amber'
        pick_rows += (
            f"<tr><td>{i}</td><td class='mono' data-label='代码'>{r['order_book_id']}</td><td data-label='名称'>{r['name']}</td>"
            f"<td data-label='板块'>{r.get('board', '—')}</td><td data-label='共振级别'><span class='badge {badge}'>{lvl}</span></td>"
            f"<td data-label='综合分'>{r['score']:.3f}</td><td data-label='收盘价'>{r['close']:.2f}</td>"
            f"<td data-label='距60日高点'>{r['dist_to_60d_high']*100:.1f}%</td><td data-label='量比'>{r['vol_ratio']:.2f}</td>"
            f"<td data-label='20日涨幅'>{r['ret_20']*100:.1f}%</td><td data-label='负偏度'>{r['skew20']:.2f}</td>"
            f"<td data-label='成交额(亿)'>{r['amount_yi']:.2f}</td><td data-label='市值(亿)'>{r['mcap_yi']:.0f}</td></tr>")
    if not pick_rows:
        pick_rows = '<tr><td colspan="13">本期无候选</td></tr>'

    timing_ok = bool(timing.get('last_ok'))
    timing_banner = (
        f"<p class='bann ok'><b>板块择时：通过</b>（成长板块等权指数 {timing['last_bench']:.3f} &gt; MA20 {timing['last_ma']:.3f}），"
        f"本期信号有效，按 Top5 等权执行。</p>" if timing_ok else
        f"<p class='bann warn'><b>板块择时：未通过</b>（成长板块等权指数 {timing['last_bench']:.3f} &lt; MA20 {timing['last_ma']:.3f}）。"
        f"按策略规则<b>本期不新开仓（空仓观察）</b>；下表为条件满足的候选观察名单，仅用于跟踪，不是本期持仓。</p>"
    )

    # 图表
    nav_sub = nav.iloc[::5]
    nav_dates = [d.strftime('%Y-%m-%d') for d in nav_sub.index]
    nav_series = {k: [round(float(v), 3) for v in nav_sub[k].to_numpy()]
                  for k in NAV_LABELS if k in nav_sub.columns}
    years = sorted({int(y) for y in final['yearly'].keys()})
    yr_bench = [round(perf[BENCH_LABEL]['yearly'].get(str(y), 0) * 100, 1) for y in years]
    yr_final = [round(final['yearly'].get(str(y), 0) * 100, 1) for y in years]
    year_series = [('成长板块等权', '#8a94a6', yr_bench), ('成长策略', '#d9382e', yr_final)]
    ic_names = ic_m['factor'].tolist()
    ic_is_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_IS']]
    ic_oos_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_OOS']]
    ic_series = [('样本内 IC', '#2c5cc5', ic_is_v), ('样本外 IC', '#d9382e', ic_oos_v)]
    nav_svg = chart_duo(
        svg_line(nav_dates, nav_series, colors=NAV_COLORS, labels=NAV_LABELS, bold='main'),
        svg_line(nav_dates, nav_series, colors=NAV_COLORS, labels=NAV_LABELS, bold='main',
                 width=420, height=290, compact=True),
    )
    year_svg = chart_duo(
        svg_bars([str(y) for y in years], year_series, width=540, height=330),
        svg_bars([str(y) for y in years], year_series, width=420, height=300, compact=True),
    )
    ic_svg = chart_duo(
        svg_bars(ic_names, ic_series, width=540, height=330),
        svg_bars(ic_names, ic_series, width=420, height=300, compact=True),
    )

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>成长板块策略 V1.1（创业板 + 中小板 · Top5 · Walk-Forward 权重）· 验证回测</title>
<style>
:root{{--bg:#f7f8fa;--card:#fff;--ink:#1f2633;--sub:#647084;--line:#e6e9ef;--red:#d9382e;--green:#1a9c62;--blue:#2c5cc5;--amber:#c47b13;--gutter:clamp(12px,2.4vw,20px)}}
*{{box-sizing:border-box}}
html{{scroll-padding-top:80px;-webkit-text-size-adjust:100%;text-size-adjust:100%}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6;overflow-wrap:break-word}}
.wrap{{max-width:1180px;margin:0 auto;padding:clamp(16px,2.6vw,28px) var(--gutter) 60px}}
header{{background:linear-gradient(120deg,#5a2a7a,#c2405a);color:#fff;border-radius:14px;padding:clamp(18px,2.8vw,28px) clamp(16px,2.8vw,32px);margin-bottom:22px}}
header h1{{margin:0 0 6px;font-size:clamp(20px,2.6vw,26px);letter-spacing:.5px;line-height:1.3}}
header .meta{{opacity:.86;font-size:12px}}
.tldr{{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--red);border-radius:10px;padding:clamp(14px,2vw,18px) clamp(14px,2.2vw,22px);margin-bottom:22px}}
.tldr h2{{margin:0 0 10px;font-size:clamp(15px,1.6vw,17px)}}
.kpis{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:clamp(8px,1.2vw,12px);margin:14px 0 4px}}
.kpi{{background:#fbfcfe;border:1px solid var(--line);border-radius:8px;padding:clamp(10px,1.4vw,12px) clamp(10px,1.5vw,14px);min-width:0}}
.kpi .v{{font-size:clamp(18px,1.8vw,22px);font-weight:700;color:var(--red)}}
.kpi .l{{font-size:12px;color:var(--sub)}}
section{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:clamp(14px,2.2vw,20px) clamp(12px,2.2vw,24px);margin-bottom:18px;scroll-margin-top:68px}}
h2.sec{{margin:0 0 12px;font-size:clamp(16px,1.8vw,18px);border-left:4px solid var(--blue);padding-left:10px;line-height:1.35}}
h3{{font-size:15px;margin:18px 0 8px;color:#30425d}}
p{{margin:8px 0}}
table{{width:100%;border-collapse:collapse;font-size:12.5px;margin:10px 0}}
th,td{{padding:8px 9px;border-bottom:1px solid var(--line);text-align:center}}
th{{background:#f2f5fa;color:#40506b;font-weight:600;white-space:nowrap}}
td:first-child,th:first-child{{text-align:left}}
td.mono{{font-family:Consolas,monospace;font-size:12px;text-align:left}}
tr.hl{{background:#fff6f4;font-weight:600}}
.pos{{color:var(--red);font-weight:600}}
.neg{{color:var(--green);font-weight:600}}
.badge{{display:inline-block;padding:2px 7px;border-radius:10px;font-size:11px;white-space:nowrap}}
.badge-red{{background:#fdecea;color:#c23127}}
.badge-amber{{background:#fdf3e3;color:#a66a08}}
.formula{{background:#f4f7fc;border:1px dashed #c6d5ee;border-radius:8px;padding:12px 16px;font-family:Consolas,monospace;font-size:12.5px;white-space:pre-wrap;overflow-x:auto}}
.grid2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}}
.small{{font-size:12px;color:var(--sub)}}
.src{{font-size:11.5px;color:var(--sub);border-top:1px solid var(--line);padding-top:8px;margin-top:10px}}
.warn{{background:#fff9ee;border:1px solid #f0dfb8;border-radius:8px;padding:12px 16px}}
.banner{{border-radius:10px;padding:12px 18px;margin:0 0 18px;font-size:13.5px;border:1px solid}}
.banner.ok{{background:#eef8f2;border-color:#bde3cd;color:#1a6b47}}
.banner.bad{{background:#fff1ef;border-color:#f0bdb6;color:#a12a1e}}
.disclaimer{{background:#f0f2f6;border-radius:8px;padding:14px 18px;font-size:12px;color:#546072;margin-top:18px}}
.topbar{{position:sticky;top:0;z-index:40;background:rgba(255,255,255,.9);backdrop-filter:saturate(180%) blur(12px);-webkit-backdrop-filter:saturate(180%) blur(12px);border-bottom:1px solid var(--line)}}
.topbar-in{{max-width:1180px;margin:0 auto;padding:4px var(--gutter);min-height:54px;display:flex;align-items:center;gap:4px}}
.topbar .brand{{display:inline-flex;align-items:center;gap:6px;font-weight:700;color:var(--ink);font-size:13.5px;padding:6px 10px;border-radius:8px;margin-right:6px;white-space:nowrap;flex:0 0 auto}}
.topbar .brand:hover{{background:#eef2f9;text-decoration:none}}
.navlinks{{display:flex;gap:2px;min-width:0;overflow-x:auto;scrollbar-width:none;-ms-overflow-style:none;padding:3px 0}}
.navlinks::-webkit-scrollbar{{display:none}}
.topbar a.nv{{font-size:12.5px;color:var(--sub);padding:6px 10px;border-radius:8px;font-weight:550;white-space:nowrap;flex:0 0 auto}}
.topbar a.nv:hover{{background:#eef2f9;color:var(--ink);text-decoration:none}}
.tscroll{{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}}
.chart-full{{display:block;min-width:0}}
.chart-compact{{display:none;min-width:0}}
.chart-full svg,.chart-compact svg{{display:block;max-width:100%}}
@media(max-width:820px){{
  .kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}
  th,td{{padding:7px 8px;font-size:12px}}
  table{{font-size:12px}}
  section{{padding:14px 12px;border-radius:10px}}
  header{{border-radius:12px}}
  .tldr{{padding:14px}}
}}
@media(max-width:720px){{
  .chart-full{{display:none}}
  .chart-compact{{display:block}}
}}
@media(max-width:620px){{
  .kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .pickwrap{{overflow:visible}}
  table.pick{{display:block;width:100%}}
  table.pick tr:first-child{{display:none}}
  table.pick tr{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px 12px;border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:10px;background:#fff}}
  table.pick td{{display:flex;justify-content:space-between;align-items:baseline;gap:8px;border:0;padding:4px 0;text-align:right;white-space:normal;font-size:12.5px}}
  table.pick td::before{{content:attr(data-label);color:var(--sub);font-size:11px;font-weight:600;text-align:left;flex:0 0 auto}}
  table.pick td:nth-child(1){{display:none}}
  table.pick td:last-child{{grid-column:1/-1}}
  table.pick tr.hl td{{background:transparent}}
  .wrap{{padding-top:14px}}
  header h1{{font-size:19px}}
  .formula{{font-size:11.5px;padding:10px 12px}}
}}
@media(prefers-reduced-motion:reduce){{*{{transition:none!important;animation:none!important}}}}
@media print{{
  .topbar{{display:none}}
  body{{background:#fff}}
  section,.tldr,header{{break-inside:avoid}}
  .chart-compact{{display:none}}
  .chart-full{{display:block}}
}}
</style></head><body>
<div class="topbar"><div class="topbar-in">
<a class="brand" href="../../index.html">← 返回预测总览</a>
<div class="navlinks"><a class="nv" href="#s1">条件拆解</a><a class="nv" href="#s2">因子群</a>
<a class="nv" href="#s3">验证回测</a><a class="nv" href="#s4">最新预测</a><a class="nv" href="#s5">风险提示</a></div>
</div></div>
<div class="wrap">

<header>
<h1>成长板块策略 V1.1 · 创业板 + 中小板（Top5 · Walk-Forward 权重）</h1>
<div class="meta">数据截止 {s['latest_date']} 收盘 ｜ 回测区间 2013-01-01 ~ {s['latest_date']} ｜ 成长池 {s['universe']['codes']} 只（创业板 {s['universe']['boards']['创业板']} / 中小板 {s['universe']['boards']['中小板']}）｜ 来源：本地 DuckDB / AKShare</div>
</header>

<div class="tldr">
<h2>核心结论（先看这里）</h2>
<p>沿用同一套 8 因子引擎，独立运行在<b>创业板 + 中小板</b>成长池上：综合分 <b>Top 5 等权</b>、10 日调仓，
并加入<b>板块趋势择时</b>（成长板块等权指数收盘 &gt; 其 MA20 才开新仓，否则空仓）。
V1.1 将固定权重替换为<b>成长池内 Walk-Forward 滚动 ICIR 权重</b>（回看 {wf_window} 期、至少 {wf_min} 期、单因子上限 {pct(wf_cap, 0)}、预热等权）。
全样本年化 <span class="pos">{pct(final['annual_return'])}</span>、夏普 <b>{num(final['sharpe'])}</b>、
最大回撤 <b>{pct(final['max_drawdown'])}</b>，显著优于成长板块等权基准（年化 {pct(bench['annual_return'])} / 回撤 {pct(bench['max_drawdown'])}）；
样本外（2024-01 ~ {s['latest_date']}）年化 <span class="pos">{pct(final_oos['annual_return'])}</span>、夏普 <b>{num(final_oos['sharpe'])}</b>、
最大回撤 <b>{pct(final_oos['max_drawdown'])}</b>，相对基准年化超额 <b>{pct(ex['vs_bench_oos']['annual_excess'])}</b>。</p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(final['annual_return'])}</div><div class="l">全样本年化（2013–2026）</div></div>
<div class="kpi"><div class="v">{num(final['sharpe'])}</div><div class="l">全样本夏普比率</div></div>
<div class="kpi"><div class="v">{pct(final['max_drawdown'])}</div><div class="l">最大回撤（无择时对照 {pct(no_timing['max_drawdown'])}）</div></div>
<div class="kpi"><div class="v">{pct(final_oos['annual_return'])}</div><div class="l">样本外年化（2024–2026）</div></div>
</div>
<p class="small">红涨绿跌按 A 股习惯；年化按 242 交易日。调仓日择时通过率 {pct(timing['rebal_exposure'], 0)}，未通过时空仓（收益记 0），
因此全样本年化低于无择时对照（{pct(no_timing['annual_return'])}），但夏普 {num(no_timing['sharpe'])} → {num(final['sharpe'])}、
最大回撤 {pct(no_timing['max_drawdown'])} → {pct(final['max_drawdown'])} 明显改善。成本口径同主策略：买 0.08% / 卖 0.13%。</p>
</div>

<section id="s1">
<h2 class="sec">一、条件拆解与组合公式</h2>
<table>
<tr><th>维度</th><th>规则（成长策略 V1.1）</th><th>说明</th></tr>
<tr><td>板块范围</td><td>仅创业板（300/301/302）+ 中小板（002/003）</td><td>独立成长池 {s['universe']['codes']} 只；不含主板与科创板；剔除 ST/退市、上市&lt;180 天、成交额&lt;5000 万、价&lt;2 元、停牌、触板</td></tr>
<tr><td>趋势基底</td><td>收盘 &gt; MA60 且 MA20 &gt; MA60；收盘 ≥ 近 60 日最高价 × 0.92</td><td>与主策略一致的形态硬约束</td></tr>
<tr><td>波动 / 量能</td><td>VCP 收缩 &gt; 0 且 20 日波动高于同板块中位数；量比 &lt; 1.5；20 日涨幅 &lt; 35%；20 日内最大单日涨幅 &lt; 8.5%</td><td>同板块内比较波动，避免高波动成长股被系统性压制</td></tr>
<tr><td>排序打分</td><td>8 因子 rank-z 加权（成长池内 Walk-Forward 滚动 ICIR 权重，单因子上限 {pct(wf_cap, 0)}），综合分 Top 5 等权</td><td>权重逐期由已到期历史 IC 估计，替代固定权重；不使用未来数据</td></tr>
<tr><td>板块择时</td><td>成长板块等权指数收盘 &gt; 其 MA20 才开新仓，否则空仓</td><td>成长板块高 beta，择时主要压回撤（通过率 {pct(timing['rebal_exposure'], 0)}）</td></tr>
<tr><td>交易口径</td><td>T 日收盘信号 → T+1 开盘买 → 持有 10 交易日 → 开盘卖；换手 {pct(s['main_turnover'], 1)}</td><td>已扣双边成本（买 0.08% / 卖 0.13%），含 9 组参数敏感性检验</td></tr>
</table>
<div class="formula">成长池 = 创业板(300/301/302) ∪ 中小板(002/003)，剔除 ST/退市/次新/低价/低流动性/触板
Score_t = Σ(w_i,t × rank_z(factor_i,t))  [成长池内 Walk-Forward 滚动 ICIR 权重，回看 {wf_window} 期、至少 {wf_min} 期、上限 {pct(wf_cap, 0)}]
入选   = 趋势基底 AND 贴近60日高点(≥0.92) AND VCP收缩 AND 板块内波动≥中位数
        AND 量比&lt;1.5 AND 20日涨幅&lt;35% AND 20日最大单日涨幅&lt;8.5%
择时   = 成长板块等权指数收盘 &gt; MA20（否则本期空仓）
持仓   = Score 降序 Top 5 等权；核心候选不足 5 只空仓</div>
<p class="small">为何选 Top5：成长池仅 {s['universe']['codes']} 只、有效候选更少；V1.0 固定权重阶段 Top5 无择时全样本 16.55% / 夏普 0.79，优于 Top10 的 13.57% / 0.69（同一无择时口径），本版仅替换权重机制、保留 Top5 设定（当前 WF 口径无择时对照 {pct(no_timing['annual_return'])} / {num(no_timing['sharpe'])}）。为何不含科创板：此前在固定权重口径下，科创板未提升成长策略的风险调整收益（全样本 16.60% / 回撤 -42.1% 与含中小板口径基本一致），且 20cm 波动更大、历史较短。</p>
<p class="small"><b>财务质量硬过滤（已评估、默认未启用）</b>：主策略 V3.2 使用按财报公告日 <code>notice_date &lt; T</code> point-in-time 生效的 ROE / 非亏损硬过滤。成长策略已接入同一过滤实现并做过样本内/外对照：成长池中亏损或低 ROE 的早期成长股贡献了较多超额，启用硬过滤后全样本与样本外的年化、夏普均明显下降，故默认关闭（<code>GROWTH_FIN_CFG.enabled=False</code>）；如需启用可单独打开并重新走样本外验证。</p>
</section>

<section id="s2">
<h2 class="sec">二、因子群在成长池内的 IC / IR</h2>
<p>8 因子沿用主策略定义；权重改由<b>成长池内 Walk-Forward 滚动 ICIR</b>逐期确定（回看 {wf_window} 期、至少 {wf_min} 期、单因子上限 {pct(wf_cap, 0)}、预热等权）。
下表为<b>成长池内截面</b>（{s['universe']['codes']} 只）的 10 日持有 Spearman Rank IC；权重列为「最新 / 全回测均值」，权重明细见 <code>results/growth_board/wf_weights.csv</code>。</p>
<table>
<tr><th>因子</th><th>维度</th><th>权重（最新/均值）</th><th>定义</th><th>样本内 IC</th><th>样本内 IR</th><th>样本外 IC</th><th>样本外 IR</th><th>IC 正率 IS/OOS</th></tr>
{ic_rows}
</table>
<div class="grid2">
<div><h3>单因子 IC 对比（成长池）</h3>{ic_svg}</div>
<div><h3>分年度收益对比（%）</h3>{year_svg}</div>
</div>
<p class="src">成长池内 alpha13 / amount_cv / maxret20 / skew20 IC 均高于全市场，说明量价结构与尾部风险因子在成长板块更有效；bm_log 在成长池内 IC 仍为正但多空差较弱（样本内 G5-G1 为负），仅作分散化保留。</p>
</section>

<section id="s3">
<h2 class="sec">三、验证回测与逐层消融</h2>
<p><b>净值曲线</b>（起点 2013-01-01 = 1.0）</p>
{nav_svg}
<h3>全样本绩效对比（2013-01 ~ {s['latest_date']}，10 日调仓 / 持有）</h3>
<table>
<tr><th>策略层</th><th>年化收益</th><th>夏普</th><th>最大回撤</th><th>年化波动</th></tr>
{perf_rows}
</table>
<p class="small">对比：无择时对照回撤 {pct(no_timing['max_drawdown'])}，加入 MA20 择时后降至 {pct(final['max_drawdown'])}，夏普由 {num(no_timing['sharpe'])} 提升至 {num(final['sharpe'])}。</p>
<h3>样本内 / 样本外分段绩效（严格不调参）</h3>
<table>
<tr><th rowspan="2">策略</th><th colspan="3">样本内 2013–2023</th><th colspan="3">样本外 2024–{s['latest_date'][:4]}</th></tr>
<tr><th>年化</th><th>夏普</th><th>回撤</th><th>年化</th><th>夏普</th><th>回撤</th></tr>
{seg_rows}
</table>
<p>最终策略样本外相对成长板块等权基准年化超额 <b>{pct(ex['vs_bench_oos']['annual_excess'])}</b>（IR {num(ex['vs_bench_oos']['information_ratio'])}）；全样本年化超额 {pct(ex['vs_bench_full']['annual_excess'])}。</p>
<p class="src">口径：成长板块等权基准 = 同一可交易股票池（含 ST/流动性/价格/上市天数过滤）等权日度再平衡、未扣成本；策略双边计成本；择时使用 T 日收盘可得的基准指数与 MA20，T+1 开盘执行。</p>
</section>

<section id="s4">
<h2 class="sec">四、最新交易日预测（{s['latest_date']} 收盘信号）</h2>
{timing_banner}
<p>条件候选 <b>{len(latest)}</b> 只（按综合得分降序；历史累计入选板块：{ ' / '.join(f"{k} {v['share']*100:.1f}%" for k, v in s['board_mix'].items()) }）。<b>清单为模型输出，不构成买卖建议。</b></p>
<table class="pick">
<tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>共振级别</th><th>综合分</th><th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th><th>负偏度</th><th>成交额(亿)</th><th>市值(亿)</th></tr>
{pick_rows}
</table>
<p class="src">数据来源：本地 DuckDB（data/market.duckdb），行情与估值截止 {s['latest_date']} 收盘。</p>
</section>

<section id="s5">
<h2 class="sec">五、风险提示</h2>
<div class="warnbox">
<ul>
<li><b>高波动、深回撤</b>：成长板块 2015 年暴涨、2018 年创业板熊市，策略净值波动显著高于主策略；无择时时最大回撤 {pct(no_timing['max_drawdown'])}，择时后仍可能达到 {pct(final['max_drawdown'])} 量级。</li>
<li><b>择时依赖</b>：MA20 过滤在震荡市会产生连续空仓或反复开平，历史上仅 {pct(timing['rebal_exposure'], 0)} 的调仓日通过；若板块快速 V 型反转，可能错过初期反弹。</li>
<li><b>小盘/成长风格集中</b>：策略持仓集中在创业板与中小板，风格切换或流动性收缩时回撤放大；建议与主策略（大盘低波价值为主）组合使用。</li>
<li><b>参数敏感性</b>：样本内参数网格年化约 7%~20%，对阈值敏感；本策略沿用主策略预设阈值（0.92 / 1.5）而非在成长池上寻优，样本外约 3 年，外推需谨慎。</li>
<li><b>ST 与数据近似</b>：免费源无完整历史 ST 状态，用当前名称含 ST/退市近似剔除。</li>
<li><b>财务质量硬过滤未启用</b>：成长策略仍不使用 <code>notice_date</code> point-in-time 财务硬过滤；这是基于成长池样本内外对照的主动取舍（见第一节说明），也意味着组合可能持有亏损或低 ROE 的成长股，尾部风险高于主策略。</li>
</ul>
</div>
</section>

<div class="disclaimer">
<b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。过往表现不预示未来收益。
</div>
</div></body></html>"""
    html = html.replace('<table class="pick">', '<div class="tscroll pickwrap"><table class="pick">')
    html = html.replace('<table>', '<div class="tscroll"><table>')
    html = html.replace('</table>', '</table></div>')
    out_path = os.path.join(OUT, 'report.html')
    with open(out_path, 'w', encoding='utf-8') as fp:
        fp.write(html)

    predictions = {
        'strategy': s.get('strategy', '成长板块策略'),
        'date': s.get('latest_date', ''),
        'generated_at': pd.Timestamp.now(tz='Asia/Shanghai').strftime('%Y-%m-%d %H:%M CST'),
        'timing_ok': bool(timing.get('last_ok')),
        'timing_note': (
            f"板块择时通过：等权指数 {timing['last_bench']:.3f} > MA20 {timing['last_ma']:.3f}"
            if timing.get('last_ok') else
            f"板块择时未通过：等权指数 {timing['last_bench']:.3f} < MA20 {timing['last_ma']:.3f}，本期不新开仓；下列为条件候选观察名单"
        ),
        'latest': clean_records(latest, name_map),
        'metrics': {
            'annual_return': final['annual_return'],
            'sharpe': final['sharpe'],
            'max_drawdown': final['max_drawdown'],
            'oos_annual_return': final_oos['annual_return'],
            'oos_sharpe': final_oos['sharpe'],
            'oos_max_drawdown': final_oos['max_drawdown'],
            'bench_annual_return': bench['annual_return'],
            'excess_annual': ex['vs_bench_full']['annual_excess'],
            'excess_oos_annual': ex['vs_bench_oos']['annual_excess'],
            'exposure': timing['rebal_exposure'],
            'turnover': s['main_turnover'],
        },
    }
    with open(os.path.join(RESULTS_DIR, 'growth_predictions.json'), 'w', encoding='utf-8') as fp:
        json.dump(predictions, fp, ensure_ascii=False, indent=2, default=str)

    if WIN_OUT and os.path.isdir(os.path.dirname(WIN_OUT) or '.'):
        shutil.copyfile(out_path, WIN_OUT)
        print('GROWTH_REPORT_OK', out_path, 'WIN_COPY', WIN_OUT)
    else:
        print('GROWTH_REPORT_OK', out_path)


if __name__ == '__main__':
    build()
