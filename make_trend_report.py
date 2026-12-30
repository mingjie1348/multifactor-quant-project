"""
生成主策略（V3.2 · Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤）验证回测 HTML 研报与每日预测 JSON（纯内联 SVG，无外部依赖）。
运行：python3 make_trend_report.py
"""
from __future__ import annotations

import json
import os
import shutil

import numpy as np
import pandas as pd

from src.config import RESULTS_DIR
from src.storage import DataStore
from src.strategy import (
    FACTOR_META, RULE_DIMENSIONS, RESONANCE_DIMENSIONS,
    render_factor_table_html,
)

OUT = os.path.join(RESULTS_DIR, 'trend_breakout_v2')
# 可选：本地副本路径（通过 TREND_REPORT_WIN_OUT 指定）；留空则跳过复制。
WIN_OUT = os.environ.get('TREND_REPORT_WIN_OUT', '')

NAV_LABELS = {
    'bench': '全A等权基准',
    'factor_only': '纯因子Top10',
    'trend_base': '+趋势基底',
    'near_high': '+贴近前高',
    'main_no_timing': '无择时对照',
    'main': '主策略(最终)',
}
NAV_COLORS = {
    'bench': '#9A927E',
    'factor_only': '#B08A3E',
    'trend_base': '#6F7F6A',
    'near_high': '#8A7F6B',
    'main_no_timing': '#1F6B52',
    'main': '#B53227',
}
MAIN_LABEL = '主策略-低波缩量突破(最终)'
NO_TIMING_LABEL = '主策略-无择时对照'

REPORT_CSS = r"""
:root{
  --paper:#F3EFE3;--paper-2:#FAF7ED;--ink:#191813;--ink-2:#4B473D;--ink-3:#6B6555;
  --rule:#D4CCB8;--rule-soft:#E4DDCB;--vermilion:#B53227;--vermilion-wash:#F2DCD5;
  --pine:#1F6B52;--pine-wash:#DCE9E1;--ochre:#8A641C;--ochre-wash:#EFE4C9;
  --serif:"Source Han Serif SC","Songti SC","STZhongsong","SimSun",Georgia,serif;
  --sans:"PingFang SC","HarmonyOS Sans SC","Microsoft YaHei","Noto Sans SC",sans-serif;
  --num:"Bahnschrift","DIN Alternate","Roboto Condensed","Arial Narrow",sans-serif;
  --gutter:clamp(12px,2.4vw,24px);
}
*,*::before,*::after{box-sizing:border-box}
html{scroll-padding-top:76px;-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:14.5px;line-height:1.7;overflow-wrap:break-word;font-feature-settings:"tnum" 1}
a{color:inherit}
.wrap{max-width:1180px;margin:0 auto;padding:clamp(16px,2.6vw,30px) var(--gutter) 60px}
header{background:transparent;color:var(--ink);border:0;border-top:3px double var(--ink);border-bottom:1.5px solid var(--ink);border-radius:0;padding:clamp(18px,2.4vw,26px) 0 clamp(12px,1.6vw,16px);margin-bottom:22px}
.hd-kicker{font-size:11px;letter-spacing:.16em;color:var(--ink-3);margin-bottom:8px;text-transform:uppercase}
header h1{margin:0 0 8px;font-family:var(--serif);font-size:clamp(21px,2.2vw,28px);font-weight:700;letter-spacing:.04em;line-height:1.28}
header .meta{font-size:12px;color:var(--ink-3);line-height:1.75}
.tldr{background:var(--paper-2);border:0;border-left:3px solid var(--vermilion);border-radius:0;padding:clamp(14px,2vw,20px) clamp(14px,2.2vw,24px);margin-bottom:22px}
.tldr h2{margin:0 0 10px;font-family:var(--serif);font-size:clamp(17px,1.8vw,20px);letter-spacing:.03em;line-height:1.35}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:0;border-top:1px solid var(--rule);border-bottom:1px solid var(--rule);margin:14px 0 4px}
.kpi{background:transparent;border:0;border-radius:0;padding:10px 12px 10px 0;min-width:0}
.kpi + .kpi{border-left:1px solid var(--rule-soft);padding-left:14px}
.kpi .v{font-family:var(--num);font-size:clamp(20px,2vw,26px);font-weight:500;color:var(--vermilion);line-height:1.15;letter-spacing:.01em}
.kpi .l{font-size:11.5px;color:var(--ink-3);margin-top:2px}
section{background:transparent;border:0;border-top:1px solid var(--rule);border-radius:0;padding:clamp(20px,2.4vw,28px) 0;margin:0;scroll-margin-top:66px}
section:first-of-type{border-top:0;padding-top:6px}
h2.sec{margin:0 0 14px;font-family:var(--serif);font-size:clamp(18px,2.1vw,23px);font-weight:700;letter-spacing:.04em;border:0;border-bottom:1.5px solid var(--ink);padding:0 0 8px;line-height:1.3}
h3{font-family:var(--serif);font-size:15.5px;font-weight:700;margin:20px 0 8px;color:var(--ink);letter-spacing:.03em}
p{margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:12.5px;margin:10px 0}
th,td{padding:8px 9px;border-bottom:1px solid var(--rule-soft);text-align:center;vertical-align:middle}
th{background:transparent;color:var(--ink-3);font-weight:500;font-size:11px;letter-spacing:.04em;white-space:nowrap;border-bottom:1px solid var(--ink)}
td:first-child,th:first-child{text-align:left}
td.mono{font-family:var(--num);font-size:11.5px;text-align:left;color:var(--ink-2)}
tr.hl{background:var(--vermilion-wash);font-weight:600;color:var(--ink)}
tr.hl td{border-bottom-color:var(--rule)}
table.pick td{white-space:nowrap}
.pos{color:var(--vermilion);font-weight:600}
.neg{color:var(--pine);font-weight:600}
.badge{display:inline-block;padding:1px 6px;border:1px solid transparent;border-radius:2px;font-size:11px;white-space:nowrap}
.badge-red{background:var(--vermilion-wash);color:var(--vermilion);border-color:#e3b9b1}
.badge-amber{background:var(--ochre-wash);color:var(--ochre);border-color:#e0cfa6}
.formula{background:var(--paper-2);border:1px dashed var(--rule);border-radius:0;padding:12px 16px;font-family:var(--num);font-size:12.5px;white-space:pre-wrap;overflow-x:auto;line-height:1.75;color:var(--ink-2)}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}
.small{font-size:12px;color:var(--ink-3);line-height:1.75}
.src{font-size:11.5px;color:var(--ink-3);border-top:1px solid var(--rule-soft);padding-top:8px;margin-top:10px;line-height:1.7}
.warn,.warnbox{background:var(--paper-2);border:1px solid var(--rule);border-left:3px solid var(--ochre);border-radius:0;padding:12px 16px}
.warn ul,.warnbox ul{margin:0;padding-left:20px}
.warn li,.warnbox li{margin:6px 0}
.banner,.bann{border-radius:0;padding:12px 16px;margin:0 0 18px;font-size:13px;border:1px solid;border-left-width:3px;line-height:1.65}
.banner.ok,.bann.ok{background:var(--pine-wash);border-color:#b9d6c9;color:var(--pine)}
.banner.bad,.bann.warn,.bann.bad{background:var(--vermilion-wash);border-color:#e0b9b2;color:var(--vermilion)}
.disclaimer{background:var(--paper-2);border:1px solid var(--rule);border-radius:0;padding:14px 18px;font-size:12px;color:var(--ink-3);margin-top:18px;line-height:1.75}
.topbar{position:sticky;top:0;z-index:40;background:var(--paper);border-bottom:1px solid var(--rule)}
.topbar-in{max-width:1180px;margin:0 auto;padding:6px var(--gutter);min-height:54px;display:flex;align-items:center;gap:8px}
.topbar .brand{display:inline-flex;align-items:center;gap:8px;font-family:var(--serif);font-weight:700;color:var(--ink);font-size:14px;letter-spacing:.03em;padding:4px 8px 4px 0;border-radius:0;margin-right:4px;white-space:nowrap;flex:0 0 auto;text-decoration:none}
.topbar .brand::before{content:"衡";display:inline-grid;place-items:center;width:24px;height:24px;border:1.5px solid var(--vermilion);color:var(--vermilion);font-size:14px;line-height:1;border-radius:2px}
.topbar .brand:hover{color:var(--vermilion)}
.navlinks{display:flex;gap:2px;min-width:0;overflow-x:auto;scrollbar-width:none;-ms-overflow-style:none;padding:3px 0}
.navlinks::-webkit-scrollbar{display:none}
.topbar a.nv{font-size:12.5px;color:var(--ink-3);padding:5px 9px;border-radius:0;font-weight:500;white-space:nowrap;flex:0 0 auto;border-bottom:1px solid transparent}
.topbar a.nv:hover{color:var(--ink);border-bottom-color:var(--vermilion);text-decoration:none}
.tscroll{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}
.chart-full{display:block;min-width:0}
.chart-compact{display:none;min-width:0}
.chart-full svg,.chart-compact svg{display:block;max-width:100%;margin:6px 0}
@media(max-width:820px){
  .kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
  .kpi + .kpi{border-left:0;padding-left:0}
  .kpi:nth-child(even){border-left:1px solid var(--rule-soft);padding-left:14px}
  .kpi:nth-child(n+3){border-top:1px solid var(--rule)}
  th,td{padding:7px 8px;font-size:12px}
  table{font-size:12px}
  header h1{font-size:21px}
  .tldr{padding:14px 16px}
}
@media(max-width:720px){
  .chart-full{display:none}
  .chart-compact{display:block}
}
@media(max-width:620px){
  .pickwrap{overflow:visible}
  table.pick{display:block;width:100%}
  table.pick tbody{display:block;width:100%}
  table.pick tr:first-child{display:none}
  table.pick tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px 12px;border:1px solid var(--rule);border-radius:0;padding:10px 12px;margin-bottom:10px;background:var(--paper-2)}
  table.pick td{display:flex;justify-content:space-between;align-items:baseline;gap:8px;border:0;padding:4px 0;text-align:right;white-space:normal;font-size:12.5px}
  table.pick td::before{content:attr(data-label);color:var(--ink-3);font-size:11px;font-weight:500;text-align:left;flex:0 0 auto}
  table.pick td:nth-child(1){display:none}
  table.pick td:last-child{grid-column:1/-1}
  table.pick tr.hl td{background:transparent}
  .wrap{padding-top:12px}
  .formula{font-size:11.5px;padding:10px 12px}
  .topbar .brand{font-size:13px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
@media print{
  .topbar{display:none}
  body{background:#FAF7ED}
  section,.tldr,header{break-inside:avoid}
  .chart-compact{display:none}
  .chart-full{display:block}
}
"""


def pct(x, digits=2):
    return f'{x * 100:.{digits}f}%'


def num(x, digits=2):
    return f'{x:.{digits}f}'


def clean_records(df, name_map):
    """将预测清单 DataFrame 转为可 JSON 序列化的记录列表，并补充股票名称。"""
    if df is None or df.empty:
        return []
    out = []
    for _, row in df.iterrows():
        rec = {}
        for k, v in row.items():
            if isinstance(v, np.integer):
                v = int(v)
            elif isinstance(v, np.floating):
                v = float(v)
                if np.isnan(v) or np.isinf(v):
                    v = None
            elif pd.isna(v):
                v = None
            rec[str(k)] = v
        code = str(rec.get('order_book_id', '')).zfill(6)
        rec.setdefault('name', name_map.get(code, ''))
        out.append(rec)
    return out


def svg_line(dates, series, width=1120, height=330, colors=None, labels=None, bold='main', compact=False):
    """纯内联 SVG 折线图（离线可渲染）；compact=True 为窄屏精简版（窄画布、大字号、图例自动换行）。"""
    colors = colors or NAV_COLORS
    labels = labels or NAV_LABELS
    pad_l, pad_r = (36, 8) if compact else (55, 20)
    pad_b = 26 if compact else 34
    fs = 11.5 if compact else 11
    fs_x = 10.5 if compact else 10
    sw_bold, sw_thin = (2.2, 1.2) if compact else (2.6, 1.3)

    # 图例自动换行排布（先算行数决定顶部留白）
    legend, lx, row = [], pad_l, 0
    for name in series:
        label = labels.get(name, name)
        w = 18 + sum(fs if ord(ch) > 127 else fs * 0.62 for ch in label)
        if lx + w > width - pad_r and lx > pad_l:
            lx, row = pad_l, row + 1
        legend.append((name, label, lx, 6 + row * 16))
        lx += w + 22
    pad_t = 30 + row * 16
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for arr in series.values() for v in arr]
    lo, hi = min(all_v), max(all_v)
    if lo == hi:
        hi = lo + 1

    def X(i): return pad_l + iw * i / max(len(dates) - 1, 1)
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="净值曲线" preserveAspectRatio="xMidYMid meet" style="width:100%;height:auto;background:#FAF7ED">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#E4DDCB" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="{fs}" fill="#6B6555">{val:.2f}</text>')
    step = max(len(dates) // (4 if compact else 7), 1)
    for i in range(0, len(dates), step):
        parts.append(f'<text x="{X(i):.1f}" y="{height-10}" text-anchor="middle" font-size="{fs_x}" fill="#6B6555">{dates[i][:7]}</text>')
    colors = colors or NAV_COLORS
    for name, arr in series.items():
        pts = ' '.join(f'{X(i):.1f},{Y(v):.1f}' for i, v in enumerate(arr))
        sw = sw_bold if name == bold else sw_thin
        parts.append(f'<polyline fill="none" stroke="{colors[name]}" stroke-width="{sw}" stroke-linejoin="round" points="{pts}"/>')
    for name, label, x, y in legend:
        parts.append(f'<rect x="{x:.1f}" y="{y}" width="11" height="4" fill="{colors[name]}"/>')
        parts.append(f'<text x="{x+15:.1f}" y="{y+5}" font-size="{fs}" fill="#4B473D">{label}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def svg_bars(cats, series_list, width=540, height=320, unit='%', compact=False):
    """纯内联 SVG 分组柱状图；compact=True 为窄屏精简版。series_list: [(label, color, values)]"""
    pad_l, pad_r = (34, 6) if compact else (42, 10)
    pad_t, pad_b = (30, 54) if compact else (28, 76)
    fs_t = 11 if compact else 10
    fs_c = 10 if compact else 9.5
    fs_l = 11 if compact else 11
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for _, _, arr in series_list for v in arr]
    lo, hi = min(0, min(all_v)), max(0, max(all_v))
    if lo == hi:
        hi = lo + 1

    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))

    y0 = Y(0)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="柱状图" preserveAspectRatio="xMidYMid meet" style="width:100%;height:auto;background:#FAF7ED">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#E4DDCB"/>')
        parts.append(f'<text x="{pad_l-5}" y="{y+4:.1f}" text-anchor="end" font-size="{fs_t}" fill="#6B6555">{val:.0f}{unit}</text>')
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#B8AF99" stroke-width="1.2"/>')
    n = len(cats)
    gw = iw / max(n, 1)
    ns = len(series_list)
    bw = gw * 0.78 / ns
    for i, cat in enumerate(cats):
        for j, (_, color, arr) in enumerate(series_list):
            v = arr[i]
            x = pad_l + gw * i + gw * 0.11 + j * bw
            y = min(Y(v), y0)
            h = abs(Y(v) - y0)
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(h,0.6):.1f}" fill="{color}"/>')
        tx = pad_l + gw * (i + 0.5)
        ty = height - pad_b + (12 if compact else 14)
        parts.append(f'<text x="{tx:.1f}" y="{ty}" text-anchor="end" '
                     f'transform="rotate(-38 {tx:.1f} {ty})" '
                     f'font-size="{fs_c}" fill="#5a667a">{cat}</text>')
    lx = pad_l
    for label, color, _ in series_list:
        parts.append(f'<rect x="{lx}" y="6" width="11" height="8" fill="{color}"/>')
        parts.append(f'<text x="{lx+15}" y="14" font-size="{fs_l}" fill="#4B473D">{label}</text>')
        lx += 18 + sum(fs_l if ord(ch) > 127 else fs_l * 0.62 for ch in label) + 16
    parts.append('</svg>')
    return ''.join(parts)

def chart_duo(full_svg, compact_svg):
    """桌面版 / 窄屏精简版双 SVG，由 CSS 媒体查询自动切换。"""
    return (f'<div class="chart-full">{full_svg}</div>'
            f'<div class="chart-compact">{compact_svg}</div>')

def build():
    s = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    nav = pd.read_csv(os.path.join(OUT, 'nav_curves.csv'), index_col=0, parse_dates=True)
    ic_is = pd.read_csv(os.path.join(OUT, 'factor_eval_insample.csv'))
    ic_oos = pd.read_csv(os.path.join(OUT, 'factor_eval_oos.csv'))
    latest = pd.read_csv(os.path.join(OUT, 'latest_main.csv'), dtype={'order_book_id': str})
    latest['order_book_id'] = latest['order_book_id'].str.zfill(6)

    store = DataStore()
    inst = store.load_inst_info() if hasattr(store, 'load_inst_info') else store.load_instruments()
    store.close()
    name_map = dict(zip(inst['order_book_id'], inst['code_name']))
    latest['name'] = latest['order_book_id'].map(name_map).fillna('')

    perf = s['performance']
    seg = s['segments']
    ex = s['excess']
    timing = s.get('timing') or {}
    finf = s.get('financial_filter') or {}
    fin_enabled = bool(finf.get('enabled', False))
    fin_roe = float(finf.get('min_annualized_roe', 0.0))
    fin_age = int(finf.get('max_report_age_days', 540))
    fin_pass_latest = finf.get('latest_pass_rate')
    fin_pass_avg = finf.get('rebal_avg_pass_rate')
    fin_latest_pass_n = finf.get('latest_quality_pass')
    fin_latest_base_n = finf.get('latest_base_universe')
    fin_latest_period = finf.get('financials_last_period') or '—'
    fin_rows_n = finf.get('financials_rows') or 0
    fin_codes_n = finf.get('financials_codes') or 0
    fin_roe_txt = '为正（≥0%）' if fin_enabled and fin_roe <= 0 else f'≥ {pct(fin_roe, 0)}'
    fin_rule = finf.get('rule') or (
        f'调仓日 T 仅使用公告日 notice_date < T（公告次一交易日起生效）的最新报告期财报：'
        f'归母净利润 > 0，年化 ROE {fin_roe_txt}，报告期距 T ≤ {fin_age} 天。'
    )
    weighting = s.get('weighting') or {}
    wf_window = int(weighting.get('window', 36))
    wf_min = int(weighting.get('min_periods', 24))
    wf_cap = float(weighting.get('max_weight', 0.25))
    wf_rule = weighting.get('rule') or (
        f'每个调仓日仅用已到期历史 {wf_window} 期（至少 {wf_min} 期）Rank IC 计算 ICIR，'
        f'正部归一化并限制单因子上限 {wf_cap:.0%}，不足 {wf_min} 期等权预热。'
    )
    timing_ok = bool(timing.get('last_ok', True))
    tw = int(timing.get('window', 20))
    thr = timing.get('threshold', -0.10)
    trig = timing.get('last_trigger')
    main = perf[MAIN_LABEL]
    no_timing = perf.get(NO_TIMING_LABEL) or {}
    bench = perf['全A等权基准']
    main_oos = seg[f'{MAIN_LABEL}|OOS_2024_2026']
    no_timing_oos = seg.get(f'{NO_TIMING_LABEL}|OOS_2024_2026') or {}
    bench_oos = seg['全A等权基准|OOS_2024_2026']
    if timing_ok:
        timing_banner = (
            f"<div class='banner ok'><b>风控择时：通过</b> — 全A等权指数近 {tw} 日涨跌幅 "
            f"{pct(trig)} ≥ 阈值 {pct(thr, 0)}，本期按 Top10 信号正常开仓。</div>"
        )
    else:
        timing_banner = (
            f"<div class='banner bad'><b>⚠️ 风控择时提醒：未通过</b> — 全A等权指数近 {tw} 日涨跌幅 "
            f"{pct(trig)} &lt; 阈值 {pct(thr, 0)}，触发急跌熔断，本期不新开仓（空仓观察）；"
            f"下方清单为条件候选观察名单。</div>"
        )

    # 因子 IC 表（权重列显示：最新交易日 / 全回测均值）
    ic_m = ic_is.merge(ic_oos, on='factor', suffixes=('_IS', '_OOS'))
    ic_rows = render_factor_table_html(ic_m, s['factor_groups'])

    # 条件拆解表由 RULE_DIMENSIONS 单一真源生成（与打分层 SCORE_DIMENSIONS 严格区分）
    RULE_DETAILS = {
        'rule_dim_trend': ('趋势向上、突破前高',
                           '收盘价 &gt; MA60 且 MA20 &gt; MA60；收盘价 ≥ 近 60 日最高价 × 0.92',
                           '确认中期趋势基底与突破准备，不追已大幅拉升的标的'),
        'rule_dim_vol': ('放量突破、量价配合',
                         '近 20 日波动 &lt; 前 40 日（VCP 收缩，仅作形态约束）；量比 &lt; 1.5；成交额变异系数低',
                         '用「量能收敛 + 波动收缩」替代「放量追涨」，规避假突破'),
        'rule_dim_tail': ('剔除暴涨暴跌「彩票股」',
                          'skew20 = -20 日收益偏度（权重由 Walk-Forward 逐期确定）',
                          '偏度越低越易出现暴涨透支，负偏度打分显著提升样本内外夏普'),
        'rule_dim_no_chase': ('排除高位接盘',
                              '20 日涨幅 &lt; 35%；20 日内最大单日涨幅 &lt; 8.5%',
                              '抑制暴涨透支与触板买不进的标的'),
        'rule_dim_capital': ('主力承接而非追高',
                             'quiet_bid：收盘位置 5 日均值 × 缩量承接 5 日均值（日线 OHLCV 代理）',
                             '识别温和吸筹，规避 CMF/放量型指标在 A 股短周期的负向信号'),
        'rule_dim_value': ('低估值、排除异常',
                           'BM（账面市值比）参与综合打分并用于共振分级；vp_corr5 归属量价结构维',
                           '价值与稳健性支撑，降低组合回撤（不设 BM 硬门槛，避免误杀中小板 / 创业板成长股）'),
        'rule_dim_exclude': ('排除 ST / 亏损 / 停牌 / 次新',
                             '非 ST/*ST/退市、上市满 180 天、非停牌、收盘价 ≥ 2 元、成交额 ≥ 5000 万、剔除触板',
                             '基础风控（ST 用当前名称近似，见风险提示）'),
        'rule_dim_financial': ('排除亏损、ROE 为负的劣质公司',
                               f'{fin_rule}',
                               '财报公告日 point-in-time 硬过滤，杜绝未来函数；最新通过率 '
                               f'{pct(fin_pass_latest, 1) if fin_pass_latest is not None else "—"}，'
                               f'调仓日均值 {pct(fin_pass_avg, 1) if fin_pass_avg is not None else "—"}'),
        'rule_dim_timing': ('系统性急跌时空仓避险',
                            '全 A 等权指数近 20 日涨跌幅 ≥ -10% 才开新仓；跌破则本期不新开仓（空仓观察）',
                            '避开踩踏式下跌；常态弱势仍保留低波价值防御 alpha'),
    }
    rule_rows = ''.join(
        f'<tr data-dim="{k}"><td>{RULE_DIMENSIONS[k]["label"]}</td>'
        f'<td>{RULE_DETAILS[k][0]}</td><td>{RULE_DETAILS[k][1]}</td>'
        f'<td>{RULE_DETAILS[k][2]}</td></tr>'
        for k in RULE_DIMENSIONS
    )

    # 绩效对比表
    perf_rows = ''
    for label in ['全A等权基准', '主策略-纯因子Top10', '主策略-因子+趋势基底',
                  '主策略-因子+贴近前高', NO_TIMING_LABEL, MAIN_LABEL]:
        if label not in perf:
            continue
        p = perf[label]
        cls = " class='hl'" if label == MAIN_LABEL else ''
        perf_rows += (f"<tr{cls}><td>{label}</td><td>{pct(p['annual_return'])}</td>"
                      f"<td>{num(p['sharpe'])}</td><td>{pct(p['max_drawdown'])}</td>"
                      f"<td>{pct(p['win_rate'])}</td></tr>")

    # 分段绩效表
    seg_rows = ''
    for label in ['全A等权基准', NO_TIMING_LABEL, MAIN_LABEL]:
        a = seg[f'{label}|IS_2013_2023']
        b = seg[f'{label}|OOS_2024_2026']
        cls = " class='hl'" if label == MAIN_LABEL else ''
        seg_rows += (f"<tr{cls}><td>{label}</td>"
                     f"<td>{pct(a['annual_return'])}</td><td>{num(a['sharpe'])}</td><td>{pct(a['max_drawdown'])}</td>"
                     f"<td>{pct(b['annual_return'])}</td><td>{num(b['sharpe'])}</td><td>{pct(b['max_drawdown'])}</td></tr>")

    # 最新选股表
    pick_rows = ''
    for i, (_, r) in enumerate(latest.iterrows(), 1):
        lvl = str(r['resonance'])
        badge = 'badge-red' if '🔥' in lvl else 'badge-amber'
        pick_rows += (
            f"<tr><td>{i}</td><td class='mono' data-label='代码'>{r['order_book_id']}</td><td data-label='名称'>{r['name']}</td>"
            f"<td data-label='板块'>{r.get('board', '—')}</td>"
            f"<td data-label='共振级别'><span class='badge {badge}'>{lvl}</span></td>"
            f"<td data-label='综合分'>{r['score']:.3f}</td><td data-label='收盘价'>{r['close']:.2f}</td>"
            f"<td data-label='距60日高点'>{r['dist_to_60d_high']*100:.1f}%</td><td data-label='量比'>{r['vol_ratio']:.2f}</td>"
            f"<td data-label='20日涨幅'>{r['ret_20']*100:.1f}%</td><td data-label='负偏度'>{r['skew20']:.2f}</td>"
            f"<td data-label='成交额(亿)'>{r['amount_yi']:.2f}</td><td data-label='市值(亿)'>{r['mcap_yi']:.0f}</td></tr>")

    if 'board' in latest.columns and not latest.empty:
        _bm = latest['board'].value_counts()
        board_mix_text = ' / '.join(f'{k} {int(v)} 只' for k, v in _bm.items())
    else:
        board_mix_text = '—'

    # 参数敏感性表
    sens = pd.DataFrame(s['sensitivity'])
    sens_rows = ''
    for _, r in sens.iterrows():
        cls = " class='hl'" if (abs(r['near_high_ratio'] - 0.92) < 1e-6 and abs(r['max_vol_surge'] - 1.5) < 1e-6) else ''
        sens_rows += (f"<tr{cls}><td>{r['near_high_ratio']:.2f}</td><td>{r['max_vol_surge']:.1f}</td>"
                      f"<td>{int(r['periods'])}</td><td>{pct(r['annual_return'])}</td>"
                      f"<td>{num(r['sharpe'])}</td><td>{pct(r['max_drawdown'])}</td></tr>")

    # 图表数据
    nav_sub = nav.iloc[::5]
    nav_dates = [d.strftime('%Y-%m-%d') for d in nav_sub.index]
    nav_series = {k: [round(float(v), 3) for v in nav_sub[k].to_numpy()] for k in NAV_LABELS if k in nav_sub.columns}
    yr = main['yearly']
    years = [str(y) for y in range(2013, 2027)]
    yr_bench = [round(perf['全A等权基准']['yearly'].get(y, 0) * 100, 1) for y in years]
    yr_main = [round(yr.get(y, 0) * 100, 1) for y in years]

    ic_names = ic_m['factor'].tolist()
    ic_is_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_IS']]
    ic_oos_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_OOS']]

    ic_series = [('样本内 IC', '#4B473D', ic_is_v), ('样本外 IC', '#B53227', ic_oos_v)]
    year_series = [('全A等权', '#9A927E', yr_bench), ('主策略', '#B53227', yr_main)]
    nav_svg = chart_duo(
        svg_line(nav_dates, nav_series),
        svg_line(nav_dates, nav_series, width=420, height=290, compact=True),
    )
    ic_svg = chart_duo(
        svg_bars(ic_names, ic_series, width=540, height=330),
        svg_bars(ic_names, ic_series, width=420, height=300, compact=True),
    )
    year_svg = chart_duo(
        svg_bars(years, year_series, width=540, height=330),
        svg_bars(years, year_series, width=420, height=300, compact=True),
    )

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>A股低波缩量突破主策略 V3.2 · 验证回测</title>
<style>
{REPORT_CSS}
</style></head><body>
<div class="topbar"><div class="topbar-in">
<a class="brand" href="../../index.html">← 返回预测总览</a>
<div class="navlinks"><a class="nv" href="#s1">条件拆解</a><a class="nv" href="#s2">因子群</a>
<a class="nv" href="#s3">验证回测</a><a class="nv" href="#s4">最新预测</a><a class="nv" href="#s5">风险提示</a></div>
</div></div>
<div class="wrap">

<header>
<div class="hd-kicker">量衡 QUANT LEDGER · 主策略研报</div>
<h1>A股低波缩量突破主策略 V3.2 · 验证回测</h1>
<div class="meta">数据截止 {s['latest_date']} 收盘 ｜ 回测区间 2013-01-01 ~ {s['latest_date']} ｜ 沪深全 A（非 ST/退市）｜ 来源：本地 DuckDB（AKShare 免费源 + 东方财富财报公告日）</div>
</header>

{timing_banner}

<div class="tldr">
<h2>核心结论（先看这里）</h2>
<p><b>唯一正式策略：8 因子 / 6 维 + 形态硬约束，Walk-Forward 滚动 ICIR 权重，Top 10 等权，10 日调仓/持有。</b>
V3.2 在 V3.1（Walk-Forward 滚动权重替代固定权重）基础上，新增<b>按财报公告日 point-in-time 生效的财务质量硬过滤</b>：
公告日必须严格早于信号日 T，取已公告最新报告期，要求归母净利润 &gt; 0 且年化 ROE {fin_roe_txt}，报告期距 T ≤ {fin_age} 天；不满足或从未披露财报的标的直接剔除（仅作用于选股，不改变基准与因子 IC 口径）。
回看 {wf_window} 期、{wf_min} 期起启用，单因子上限 {pct(wf_cap, 0)}，权重仅使用 T 日及之前已实现数据；
财务过滤最新交易日可交易池通过 {fin_latest_pass_n}/{fin_latest_base_n}（{pct(fin_pass_latest, 1)}），调仓日平均通过率 {pct(fin_pass_avg, 1)}。
全样本年化 <span class="pos">{pct(main['annual_return'])}</span>、
夏普 <b>{num(main['sharpe'])}</b>、最大回撤 <b>{pct(main['max_drawdown'])}</b>；
样本外（2024-01 ~ {s['latest_date']}）年化 <span class="pos">{pct(main_oos['annual_return'])}</span>、
夏普 <b>{num(main_oos['sharpe'])}</b>、最大回撤 <b>{pct(main_oos['max_drawdown'])}</b>，
相对全 A 等权基准（{pct(bench_oos['annual_return'])}）年化超额 <b>{pct(ex['vs_bench_oos']['annual_excess'])}</b>；
并叠加<b>急跌熔断风控择时</b>（全 A 等权指数近 20 日跌幅 ≤ -10% 时本期空仓）：无择时对照年化 {pct(no_timing['annual_return'])} / 夏普 {num(no_timing['sharpe'])} / 回撤 {pct(no_timing['max_drawdown'])}，
含择时后 {pct(main['annual_return'])} / {num(main['sharpe'])} / {pct(main['max_drawdown'])}，
样本外最大回撤由 {pct(no_timing_oos['max_drawdown'])} 收窄至 {pct(main_oos['max_drawdown'])}。</p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(main['annual_return'])}</div><div class="l">全样本年化（2013–2026）</div></div>
<div class="kpi"><div class="v">{num(main['sharpe'])}</div><div class="l">全样本夏普比率</div></div>
<div class="kpi"><div class="v">{pct(main_oos['annual_return'])}</div><div class="l">样本外年化（2024–2026）</div></div>
<div class="kpi"><div class="v">{pct(ex['vs_bench_full']['annual_excess'])}</div><div class="l">相对全A等权年化超额</div></div>
</div>
<p class="small">注：红涨绿跌按 A 股习惯；年化按 242 交易日。回测成本：买入 0.08%（佣金 0.03% + 滑点 0.05%），卖出 0.13%（佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；T 日收盘信号、T+1 开盘成交。</p>
</div>

<section id="s1">
<h2 class="sec">一、条件拆解与组合公式</h2>
<h3>需求拆解（技术面 + 量价 + 尾部风险 + 资金 + 估值 + 排除条件）</h3>
<table>
<tr><th>维度</th><th>原始意图</th><th>转化条件（V3.2）</th><th>作用</th></tr>
{rule_rows}
</table>
<h3>组合公式</h3>
<div class="formula">Score_t = Σ(w_i,t × rank_z(factor_i,t))   [8 因子 / 6 维；w_i,t 由 Walk-Forward 滚动 ICIR 确定]
入选 = (收盘 &gt; MA60) AND (MA20 &gt; MA60) AND (收盘 ≥ 0.92 × 60日最高)
      AND (VCP收缩) AND (20日波动高于同板块中位数) AND (量比 &lt; 1.5)
      AND (20日涨幅 &lt; 35%) AND (20日最大日涨幅 &lt; 8.5%)
      AND (公告日 &lt; T 的最新报告期：归母净利润 &gt; 0 且年化 ROE {fin_roe_txt}，报告期距 T ≤ {fin_age} 天)  # PIT 财务质量硬过滤
      AND (全A等权指数近20日涨跌幅 ≥ -10%)   # 急跌熔断风控择时，跌破则本期空仓
      AND 排除条件(ST/退市/次新/停牌/低价/低流动性/触板)
排序 = Score 降序，取前 10 只等权；核心候选 &lt; 5 只则空仓</div>
<p class="small"><b>财务质量硬过滤（point-in-time）</b>：{fin_rule}
财报数据来自东方财富业绩报表 RPT_LICO_FN_CPD 的 <code>NOTICE_DATE</code>（公告日，而非会被后续季报刷新的 UPDATE_DATE），逐报告期写入 DuckDB <code>financials</code> 表（当前 {fin_rows_n:,} 条 / {fin_codes_n:,} 只股票，最新报告期 {fin_latest_period}）。
计算方式：{finf.get('roe_metric', '')}。公告日严格早于 T，T 日尚未公告的财报绝不使用；历史修正稿按最新披露值回填，存在轻微重述误差。默认门槛为 ROE 为正 + 非亏损（0%）；更严格的 5% / 7% 阈值在对照中仅提升样本外、样本内收益与回撤变差，故未设为默认，可在 <code>FIN_CFG</code> 中调整后重跑验证。</p>
<p class="small"><b>共振分级（resonance_dim_*，与打分 6 维 score_dim_* 独立）</b>：{'、'.join(f"{v['label']}（{v['desc']}）" for v in RESONANCE_DIMENSIONS.values())} 三维同时满足 = 🔥三维共振；满足两维 = ✅双维共振；一维 = 🟡单维达标。</p>
</section>

<section id="s2">
<h2 class="sec">二、主策略因子群 V3.2（8 因子 / 6 维 · Walk-Forward 滚动权重）</h2>
<p>全部因子统一为<b>正向（越大越好）</b>，先做截面百分位排名 + 单位标准差缩放，再按逐期权重合成；单因子 IC 为 10 日持有前向收益（T+1 开盘买入 → T+11 开盘卖出）的 Spearman Rank IC。V3.1 起不再手工固定权重、V3.2 继续沿用：{wf_rule} <code>vcp_squeeze</code> 仅作形态硬约束、不参与打分。</p>
<div class="formula">ICIR_i(T) = mean(IC_i[T-{wf_window} : T]) / std(IC_i[T-{wf_window} : T])
w_i(T)   = max(ICIR_i(T), 0) / Σ max(ICIR_j(T), 0)，单因子上限 {pct(wf_cap, 0)}（超额按比例再分配）
仅纳入「持有期已结束、卖出日 ≤ T」的 IC 观测；不足 {wf_min} 期等权预热；每期重算，无前视</div>
<table>
<tr><th>因子</th><th>维度</th><th>权重（最新/均值）</th><th>定义</th><th>样本内 IC</th><th>样本内 IR</th><th>样本外 IC</th><th>样本外 IR</th><th>IC 正率 IS/OOS</th></tr>
{ic_rows}
</table>
<p class="small">上表权重列为「最新交易日权重 / 全回测期均值（含等权预热期）」；最新的各因子权重见 <code>results/trend_breakout_v2/wf_weights.csv</code>。8 个打分因子在样本内与样本外 IC 全部为正；其中 <b>amount_cv、skew20、vp_corr5</b> 为长期核心贡献，<b>skew20</b> 样本内外 IR 均超过 0.5。已删除与 amount_cv 高度共线的 turnover_stable，并将 <code>vcp_squeeze</code> 归入 CONSTRAINT_FIELDS 仅作形态约束；「波动结构」维打分奖励低波、硬约束要求 σ20 高于同板块中位数，两者为「相对高波 + 波动收缩」组合。</p>
<div class="grid2">
<div><h3>单因子 IC 对比（样本内 vs 样本外）</h3>{ic_svg}</div>
<div><h3>分年度收益对比（%）</h3>{year_svg}</div>
</div>
<p class="src">数据来源：本地 DuckDB（data/market.duckdb，AKShare 免费源：新浪日线 / 百度市净率 / 申万行业 / 交易所列表；东方财富业绩报表公告日），统计截止 {s['latest_date']}；样本内 2013-01-01~2023-12-31，样本外 2024-01-01~{s['latest_date']}。</p>
</section>

<section id="s3">
<h2 class="sec">三、验证回测与条件逐层消融</h2>
<p><b>净值曲线</b>（起点 2013-01-01 = 1.0；精确日度净值见 <code>results/trend_breakout_v2/nav_curves.csv</code>）</p>
{nav_svg}

<h3>风控择时（急跌熔断）规则与效果</h3>
<p class="small"><b>规则</b>：{timing.get('rule', '')}。调仓日通过率 <b>{pct(timing.get('rebal_exposure'), 1)}</b>，历史共跳过 {timing.get('skipped_rebal', 0)} 个调仓日。
对照效果：无择时 {pct(no_timing['annual_return'])} / 夏普 {num(no_timing['sharpe'])} / 回撤 {pct(no_timing['max_drawdown'])} →
含择时 <b>{pct(main['annual_return'])} / 夏普 {num(main['sharpe'])} / 回撤 {pct(main['max_drawdown'])}</b>；
样本外年化 {pct(no_timing_oos.get('annual_return'))} → {pct(main_oos['annual_return'])}，
样本外回撤 {pct(no_timing_oos.get('max_drawdown'))} → {pct(main_oos['max_drawdown'])}。
该机制仅在极端急跌期触发，不改变常态选股；若全 A 指数 20 日跌幅触发阈值，本期发布为空仓提醒。</p>

<h3>全样本绩效对比（2013-01 ~ {s['latest_date']}，10 日调仓 / 持有）</h3>
<table>
<tr><th>策略层</th><th>年化收益</th><th>夏普</th><th>最大回撤</th><th>日胜率</th></tr>
{perf_rows}
</table>

<h3>样本内 / 样本外分段绩效（严格不调参）</h3>
<table>
<tr><th rowspan="2">策略</th><th colspan="3">样本内 2013–2023</th><th colspan="3">样本外 2024–{s['latest_date'][:4]}</th></tr>
<tr><th>年化</th><th>夏普</th><th>回撤</th><th>年化</th><th>夏普</th><th>回撤</th></tr>
{seg_rows}
</table>
<p>主策略样本外相对全 A 等权年化超额 <b>{pct(ex['vs_bench_oos']['annual_excess'])}</b>（IR {num(ex['vs_bench_oos']['information_ratio'])}）；每期换手率 {pct(s['main_turnover'], 1)}（已计入交易成本）。</p>

<h3>参数敏感性（仅样本内，检验稳健性）</h3>
<table>
<tr><th>贴近前高阈值</th><th>量比上限</th><th>有效期数</th><th>年化收益</th><th>夏普</th><th>最大回撤</th></tr>
{sens_rows}
</table>
<p class="small">阈值 0.88~0.92 区间表现稳健；0.96 过严导致样本减少、收益下降。主策略采用事先设定的 0.92 / 1.5，未针对样本外调参。</p>
<p class="src">数据来源与口径：本地 DuckDB（2012-01-01 起加载以保证 60 日指标预热，评估 2013-01-01 起）；成本双边计；基准为同等股票池全 A 等权日度再平衡（未扣成本）。</p>
</section>

<section id="s4">
<h2 class="sec">四、最新交易日预测股票清单（{s['latest_date']} 收盘信号）</h2>
<p>按主策略 V3.2（低波缩量突破准备 + 尾部风险过滤 + Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤 + 急跌熔断风控择时）筛选，共 <b>{len(latest)}</b> 只，按综合得分降序；<b>该清单为模型输出，非买卖建议</b>。</p>
{"<p class='small' style='color:#a12a1e'><b>本次风控择时未通过：</b>以上为条件候选观察名单，本期不新开仓（空仓观察）。</p>" if not timing_ok else ""}
<p class="small">本期板块分布：{board_mix_text}。选股池覆盖沪深主板 / 中小板（002、003）/ 创业板（300、301）/ 科创板（688、689），仅排除北交所。</p>
<table class="pick">
<tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>共振级别</th><th>综合分</th><th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th><th>负偏度</th><th>成交额(亿)</th><th>市值(亿)</th></tr>
{pick_rows}
</table>
<p class="small">说明：清单为「低波 + 量能稳定 + 负偏度 + 高 BM + 贴近前高」组合在当前市场环境下的自然结果，可能存在行业/风格集中暴露，需结合自身风控使用。</p>
<p class="src">数据来源：本地 DuckDB（data/market.duckdb），行情与估值截止 {s['latest_date']} 收盘；共振分级按本文第一节三维判定规则。</p>
</section>

<section id="s5">
<h2 class="sec">五、风险提示</h2>
<div class="warn">
<ul>
<li><b>行业 / 风格集中</b>：低波价值因子拥挤度高，若板块风格切换将产生集中回撤；实盘组合建议自行加入行业分散约束。</li>
<li><b>高换手与成本敏感</b>：每 10 日换手约 {pct(s['main_turnover'], 1)}，当前已扣除约 0.21% 单次往返成本；若滑点扩大至 0.15%/边，超额收益会被明显侵蚀。</li>
<li><b>ST 标记的近似处理</b>：免费数据源不提供完整历史 ST 状态，使用当前证券名称含 ST/退市近似剔除，存在轻微前视与遗漏；若有历史 ST 表（st_flags）应优先切换。</li>
<li><b>财务数据与 point-in-time 边界</b>：公告日取自东方财富 RPT_LICO_FN_CPD 的 NOTICE_DATE，已做到「公告日前不使用」，但财报数值为最新披露口径快照，历史修正/重述未逐版留存，可能带来轻微重述误差；新上市或长期无有效披露（&gt; {fin_age} 天）的标的会被硬过滤剔除。默认门槛（ROE 为正 + 非亏损）较宽松，收紧阈值会明显改变收益路径与回撤。</li>
<li><b>财务过滤与择时叠加</b>：财务硬过滤只作用于选股，基准与因子 IC 仍按原股票池统计；成长策略经同口径 PIT 对照后暂未启用该过滤。</li>
<li><b>样本外长度有限</b>：2024–2026 约 3 年，仅覆盖一轮完整风格切换；2015 年牛市与 2018 年熊市的样本内表现不能完全外推。</li>
<li><b>假共振风险</b>：贴近前高但量能持续萎缩的标的可能陷入久盘下跌，需以「跌破 MA60 或波动重新放大」作为失效边界。</li>
</ul>
</div>
<p><b>后续可研究方向</b>：① 在 PIT 财报基础上加入扣非净利润、经营现金流与 ROE 阈值场景化（区分行业/市值）；② 对 Walk-Forward 回看窗口、单因子上限与权重收缩系数做更长期的滚动样本外监控；③ 检验财务过滤与择时、板块中位数规则的交互影响。</p>
</section>

<div class="disclaimer">
<b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
</div>

</div>
</body></html>"""

    # 导出预测结果 JSON（供 Pages 首页直接展示每日预测股票清单）
    predictions = {
        'date': s.get('latest_date', ''),
        'generated_at': pd.Timestamp.now(tz='Asia/Shanghai').strftime('%Y-%m-%d %H:%M CST'),
        'main': clean_records(latest, name_map),
        'timing_ok': timing_ok,
        'timing_note': (
            f"风控择时通过：全A等权指数近 {tw} 日涨跌幅 {pct(trig)} ≥ 阈值 {pct(thr, 0)}"
            if timing_ok else
            f"风控择时未通过：全A等权指数近 {tw} 日涨跌幅 {pct(trig)} < 阈值 {pct(thr, 0)}，本期不新开仓（空仓观察）"
        ),
        'timing': {
            'rule': timing.get('rule', ''),
            'window': tw,
            'threshold': thr,
            'last_trigger': trig,
            'last_bench': timing.get('last_bench'),
            'rebal_exposure': timing.get('rebal_exposure'),
        },
        'metrics': {
            'annual_return': main['annual_return'],
            'sharpe': main['sharpe'],
            'max_drawdown': main['max_drawdown'],
            'oos_annual_return': main_oos['annual_return'],
            'oos_sharpe': main_oos['sharpe'],
            'oos_max_drawdown': main_oos['max_drawdown'],
            'bench_annual_return': bench['annual_return'],
            'excess_annual': ex['vs_bench_full']['annual_excess'],
        },
    }
    with open(os.path.join(RESULTS_DIR, 'predictions.json'), 'w', encoding='utf-8') as fp:
        json.dump(predictions, fp, ensure_ascii=False, indent=2, default=str)

    html = html.replace('<table class="pick">', '<div class="tscroll pickwrap"><table class="pick">')
    html = html.replace('<table>', '<div class="tscroll"><table>')
    html = html.replace('</table>', '</table></div>')
    out_path = os.path.join(OUT, 'report.html')
    with open(out_path, 'w', encoding='utf-8') as fp:
        fp.write(html)
    if WIN_OUT and os.path.isdir(os.path.dirname(WIN_OUT) or '.'):
        shutil.copyfile(out_path, WIN_OUT)
        print('REPORT_OK', out_path, 'WIN_COPY', WIN_OUT)
    else:
        print('REPORT_OK', out_path)


if __name__ == '__main__':
    build()
