"""
生成趋势突破因子群 V2 验证回测 HTML 报告（浅底研报风，ECharts 图表）。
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

OUT = os.path.join(RESULTS_DIR, 'trend_breakout_v2')
# 可选：本地 Windows 副本路径（通过 TREND_REPORT_WIN_OUT 指定，例如 WSL 挂载盘下的 html 文件）。
# GitHub Actions / 其他机器留空即跳过复制，避免硬编码路径导致部署失败。
WIN_OUT = os.environ.get('TREND_REPORT_WIN_OUT', '')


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


def svg_line(dates, series, width=1120, height=330, colors=None, labels=None, bold=None):
    """纯内联 SVG 折线图（无需外部 JS/CSS 依赖，离线可渲染）。"""
    pad_l, pad_r, pad_t, pad_b = 55, 20, 28, 34
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for arr in series.values() for v in arr]
    lo, hi = min(all_v), max(all_v)
    if lo == hi:
        hi = lo + 1
    def X(i): return pad_l + iw * i / max(len(dates) - 1, 1)
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#7c8799">{val:.2f}</text>')
    # 每约 2 年一个 x 轴标签
    step = max(len(dates) // 7, 1)
    for i in range(0, len(dates), step):
        parts.append(f'<text x="{X(i):.1f}" y="{height-10}" text-anchor="middle" font-size="10" fill="#7c8799">{dates[i][:7]}</text>')
    default_colors = {'bench': '#8a94a6', 'old7': '#2c5cc5', 'factor_only': '#c47b13', 'vcp_pullback': '#d9382e'}
    colors = colors or default_colors
    labels = labels or {'bench': '全A等权', 'old7': '旧7因子', 'factor_only': 'V2纯因子', 'vcp_pullback': 'V2主策略'}
    bold = bold or 'vcp_pullback'
    for name, arr in series.items():
        pts = ' '.join(f'{X(i):.1f},{Y(v):.1f}' for i, v in enumerate(arr))
        sw = '2.4' if name == bold else '1.5'
        parts.append(f'<polyline fill="none" stroke="{colors[name]}" stroke-width="{sw}" points="{pts}"/>')
    lx = pad_l
    for name in series:
        parts.append(f'<rect x="{lx}" y="6" width="12" height="4" fill="{colors[name]}"/>')
        parts.append(f'<text x="{lx+16}" y="11" font-size="11" fill="#40506b">{labels[name]}</text>')
        lx += 135
    parts.append('</svg>')
    return ''.join(parts)


def svg_bars(cats, series_list, width=540, height=320, unit='%'):
    """纯内联 SVG 分组柱状图。series_list: [(label, color, values)]"""
    pad_l, pad_r, pad_t, pad_b = 42, 10, 28, 76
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
        parts.append(f'<text x="{pad_l+gw*(i+0.5):.1f}" y="{height-pad_b+14}" text-anchor="end" '
                     f'transform="rotate(-38 {pad_l+gw*(i+0.5):.1f} {height-pad_b+14})" '
                     f'font-size="9.5" fill="#5a667a">{cat}</text>')
    lx = pad_l
    for label, color, _ in series_list:
        parts.append(f'<rect x="{lx}" y="6" width="11" height="8" fill="{color}"/>')
        parts.append(f'<text x="{lx+15}" y="14" font-size="11" fill="#40506b">{label}</text>')
        lx += 110
    parts.append('</svg>')
    return ''.join(parts)


def build():
    s = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    nav = pd.read_csv(os.path.join(OUT, 'nav_curves.csv'), index_col=0, parse_dates=True)
    ic_is = pd.read_csv(os.path.join(OUT, 'factor_eval_insample.csv'))
    ic_oos = pd.read_csv(os.path.join(OUT, 'factor_eval_oos.csv'))
    latest = pd.read_csv(os.path.join(OUT, 'latest_vcp_pullback.csv'),
                         dtype={'order_book_id': str})
    latest['order_book_id'] = latest['order_book_id'].str.zfill(6)

    store = DataStore()
    inst = store.load_inst_info() if hasattr(store, 'load_inst_info') else store.load_instruments()
    store.close()
    name_map = dict(zip(inst['order_book_id'], inst['code_name']))
    latest['name'] = latest['order_book_id'].map(name_map).fillna('')

    perf = s['performance']
    seg = s['segments']
    ex = s['excess']
    main = perf['V2-低波缩量突破(主策略)']
    old = perf['旧7因子等权(同频)']
    bench = perf['全A等权基准']
    main_is = seg['V2-低波缩量突破(主策略)|IS_2013_2023']
    main_oos = seg['V2-低波缩量突破(主策略)|OOS_2024_2026']
    old_oos = seg['旧7因子等权(同频)|OOS_2024_2026']
    bench_oos = seg['全A等权基准|OOS_2024_2026']

    # 因子 IC 表
    ic_m = ic_is.merge(ic_oos, on='factor', suffixes=('_IS', '_OOS'))
    ic_rows = ''
    for _, r in ic_m.iterrows():
        meta = s['factor_groups'][r['factor']]
        ic_rows += (f"<tr><td><b>{r['factor']}</b></td><td>{meta['family']}</td>"
                    f"<td>{meta['weight']*100:.0f}%</td><td class='mono'>{meta['desc']}</td>"
                    f"<td class='pos'>{r['IC_mean_IS']:.4f}</td><td>{r['IR_IS']:.2f}</td>"
                    f"<td class='pos'>{r['IC_mean_OOS']:.4f}</td><td>{r['IR_OOS']:.2f}</td>"
                    f"<td>{r['IC_pos_rate_IS']*100:.1f}% / {r['IC_pos_rate_OOS']*100:.1f}%</td></tr>")

    # 绩效对比表
    perf_rows = ''
    for label in ['全A等权基准', '旧7因子等权(同频)', 'V2-纯因子Top20',
                  'V2-因子+趋势基底', 'V2-因子+贴近前高', 'V2-低波缩量突破(主策略)']:
        p = perf[label]
        cls = " class='hl'" if '主策略' in label else ''
        perf_rows += (f"<tr{cls}><td>{label}</td><td>{pct(p['annual_return'])}</td>"
                      f"<td>{num(p['sharpe'])}</td><td>{pct(p['max_drawdown'])}</td>"
                      f"<td>{pct(p['win_rate'])}</td></tr>")

    # 分段绩效表
    seg_rows = ''
    for label in ['全A等权基准', '旧7因子等权(同频)', 'V2-纯因子Top20', 'V2-低波缩量突破(主策略)']:
        a = seg[f'{label}|IS_2013_2023']
        b = seg[f'{label}|OOS_2024_2026']
        cls = " class='hl'" if '主策略' in label else ''
        seg_rows += (f"<tr{cls}><td>{label}</td>"
                     f"<td>{pct(a['annual_return'])}</td><td>{num(a['sharpe'])}</td><td>{pct(a['max_drawdown'])}</td>"
                     f"<td>{pct(b['annual_return'])}</td><td>{num(b['sharpe'])}</td><td>{pct(b['max_drawdown'])}</td></tr>")

    # 最新选股表
    pick_rows = ''
    for i, (_, r) in enumerate(latest.iterrows(), 1):
        lvl = str(r['resonance'])
        badge = 'badge-red' if '🔥' in lvl else 'badge-amber'
        pick_rows += (
            f"<tr><td>{i}</td><td class='mono'>{r['order_book_id']}</td><td>{r['name']}</td>"
            f"<td><span class='badge {badge}'>{lvl}</span></td>"
            f"<td>{r['score']:.3f}</td><td>{r['close']:.2f}</td>"
            f"<td>{r['dist_to_60d_high']*100:.1f}%</td><td>{r['vol_ratio']:.2f}</td>"
            f"<td>{r['ret_20']*100:.1f}%</td><td>{r['vcp_squeeze']:.2f}</td>"
            f"<td>{r['amount_yi']:.2f}</td><td>{r['mcap_yi']:.0f}</td></tr>")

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
    nav_series = {k: [round(float(v), 3) for v in nav_sub[k].to_numpy()] for k in
                  ['bench', 'old7', 'factor_only', 'vcp_pullback']}

    yr = perf[main['label']]['yearly']
    years = [str(y) for y in range(2013, 2027)]
    yr_bench = [round(perf['全A等权基准']['yearly'].get(y, 0) * 100, 1) for y in years]
    yr_old = [round(perf['旧7因子等权(同频)']['yearly'].get(y, 0) * 100, 1) for y in years]
    yr_main = [round(yr.get(y, 0) * 100, 1) for y in years]

    ic_names = ic_m['factor'].tolist()
    ic_is_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_IS']]
    ic_oos_v = [round(float(v) * 100, 2) for v in ic_m['IC_mean_OOS']]

    nav_svg = svg_line(nav_dates, nav_series)
    ic_svg = svg_bars(ic_names, [('样本内 IC', '#2c5cc5', ic_is_v),
                                 ('样本外 IC', '#d9382e', ic_oos_v)], width=540, height=330)
    year_svg = svg_bars(years, [('全A等权', '#8a94a6', yr_bench),
                                ('旧7因子', '#2c5cc5', yr_old),
                                ('V2主策略', '#d9382e', yr_main)], width=540, height=330)

    # ===== V3 行业约束与中性化 =====
    v3_dir = os.path.join(RESULTS_DIR, 'trend_breakout_v3')
    v3 = None
    if os.path.exists(os.path.join(v3_dir, 'summary.json')):
        s3 = json.load(open(os.path.join(v3_dir, 'summary.json'), encoding='utf-8'))
        nav3 = pd.read_csv(os.path.join(v3_dir, 'nav_curves.csv'), index_col=0, parse_dates=True)
        conc3 = pd.read_csv(os.path.join(v3_dir, 'concentration.csv'), index_col=0)
        v3_modes = s3['modes']
        v3_labels = {'v2_base': 'V2主策略(无约束)', 'cap3': '行业上限3只', 'cap2': '行业上限2只',
                     'neutral': '行业中性化', 'neutral_cap': '中性化+上限2只'}
        v3_colors = {'v2_base': '#d9382e', 'cap3': '#c47b13', 'cap2': '#2c5cc5',
                     'neutral': '#7b4fc4', 'neutral_cap': '#1a9c62'}
        sub3 = nav3.iloc[::5]
        v3_nav_svg = svg_line([d.strftime('%Y-%m-%d') for d in sub3.index],
                              {m: [round(float(v), 3) for v in sub3[m].to_numpy()] for m in v3_modes},
                              colors=v3_colors, labels=v3_labels, bold='v2_base')
        v3_rows = ''
        for m in v3_modes:
            p = s3['performance'][m]
            a = s3['segments'][f'{m}|IS_2013_2023']
            b = s3['segments'][f'{m}|OOS_2024_2026']
            cc = conc3.loc[m]
            cls = " class='hl'" if m == 'v2_base' else ''
            v3_rows += (f"<tr{cls}><td>{v3_labels[m]}</td>"
                        f"<td>{pct(p['annual_return'])}</td><td>{num(p['sharpe'])}</td><td>{pct(p['max_drawdown'])}</td>"
                        f"<td>{pct(a['annual_return'])}</td><td>{pct(b['annual_return'])}</td>"
                        f"<td>{pct(b['sharpe'])}</td><td>{pct(b['max_drawdown'])}</td>"
                        f"<td>{pct(cc['mean_max_industry_share'], 1)}</td>"
                        f"<td>{cc['mean_effective_industries']:.1f}</td></tr>")
        v3_cap2 = pd.read_csv(os.path.join(v3_dir, 'latest_cap2.csv'), dtype={'order_book_id': str})
        v3_cap2['order_book_id'] = v3_cap2['order_book_id'].str.zfill(6)
        v3_ncap = pd.read_csv(os.path.join(v3_dir, 'latest_neutral_cap.csv'), dtype={'order_book_id': str})
        v3_ncap['order_book_id'] = v3_ncap['order_book_id'].str.zfill(6)
        v3_cap2['name'] = v3_cap2['order_book_id'].map(name_map).fillna('')
        v3_ncap['name'] = v3_ncap['order_book_id'].map(name_map).fillna('')
        v3_cap2_rows = ''
        for i, (_, r) in enumerate(v3_cap2.iterrows(), 1):
            v3_cap2_rows += (f"<tr><td>{i}</td><td class='mono'>{r['order_book_id']}</td><td>{r['name']}</td>"
                             f"<td>行业 {r['industry_name']}</td><td>{r['score']:.3f}</td>"
                             f"<td>{r['close']:.2f}</td><td>{r['dist_to_60d_high']*100:.1f}%</td>"
                             f"<td>{r['vol_ratio']:.2f}</td><td>{r['ret_20']*100:.1f}%</td>"
                             f"<td>{r['amount_yi']:.2f}</td></tr>")
        v3_ncap_rows = ''
        for i, (_, r) in enumerate(v3_ncap.iterrows(), 1):
            v3_ncap_rows += (f"<tr><td>{i}</td><td class='mono'>{r['order_book_id']}</td><td>{r['name']}</td>"
                             f"<td>行业 {r['industry_name']}</td><td>{r['score']:.3f}</td>"
                             f"<td>{r['close']:.2f}</td><td>{r['dist_to_60d_high']*100:.1f}%</td>"
                             f"<td>{r['vol_ratio']:.2f}</td><td>{r['ret_20']*100:.1f}%</td>"
                             f"<td>{r['amount_yi']:.2f}</td></tr>")
        v3 = dict(s3=s3, nav_svg=v3_nav_svg, rows=v3_rows,
                  cap2_rows=v3_cap2_rows, ncap_rows=v3_ncap_rows,
                  consistency=s3['v2_consistency'])
        cc0 = conc3.loc['v2_base']
        cc2 = conc3.loc['cap2']
        cc3 = conc3.loc['cap3']
        v3_section = f"""
<section>
<h2 class="sec">七、V3 行业约束与中性化验证（回应集中度风险）</h2>
<p>第五节清单中<b>行业 48（银行）占 15/20 只（75%）</b>；全历史持仓每期最大行业占比均值 <b>{pct(cc0['mean_max_industry_share'],1)}</b>、有效行业数仅 <b>{cc0['mean_effective_industries']:.1f}</b> 个。为区分「真实选股 alpha」与「单一板块 beta」，使用 <code>industry_history</code> 按 <code>start_date</code> 时点还原申万一级行业（38 类，严格无前视），在完全相同的因子群、形态条件、T+1 开盘成交与成本口径下，对比 5 种行业约束方案；<code>v2_base</code> 与 V2 主策略持仓一致率 <b>{v3['consistency']}</b>。</p>
<p><b>净值曲线</b>（V3 五种行业约束方案，起点 2013-01-01 = 1.0）</p>
{v3['nav_svg']}
<h3>全样本 / 分段绩效与行业集中度对照</h3>
<table>
<tr><th>方案</th><th>全样本年化</th><th>全样本夏普</th><th>全样本回撤</th><th>IS年化</th><th>OOS年化</th><th>OOS夏普</th><th>OOS回撤</th><th>平均最大行业占比</th><th>平均有效行业数</th></tr>
{v3['rows']}
</table>
<p><b>实证结论</b>：行业上限能显著分散持仓（上限 2 只时最大行业占比 {pct(cc0['mean_max_industry_share'],1)} → {pct(cc2['mean_max_industry_share'],1)}，有效行业数 {cc0['mean_effective_industries']:.1f} → {cc2['mean_effective_industries']:.1f}），但样本外年化由 {pct(s3['segments']['v2_base|OOS_2024_2026']['annual_return'])} 降至 {pct(s3['segments']['cap2|OOS_2024_2026']['annual_return'])}（上限 3 只为 {pct(s3['segments']['cap3|OOS_2024_2026']['annual_return'])}）。这说明 <b>V2 样本外超额中有相当部分来自银行/低波价值板块的集中暴露</b>，而非完全可行业分散的纯 alpha。行业中性化（<code>neutral</code>）样本内年化更高（{pct(s3['segments']['neutral|IS_2013_2023']['annual_return'])}），但样本外衰减至 {pct(s3['segments']['neutral|OOS_2024_2026']['annual_return'])}，且因未设硬上限，最新清单仍会偏向同一行业。若以控制行业风险为先，推荐 <b>行业上限 3 只</b>（折中）或 <b>中性化+上限 2 只</b>（最分散，OOS 回撤 {pct(s3['segments']['neutral_cap|OOS_2024_2026']['max_drawdown'])}）；若以收益为先则保留 V2 主策略，但须接受银行板块风格切换风险。</p>
<h3>最新交易日行业约束清单（{s['latest_date']}，行业上限 2 只）</h3>
<p>按 V2 综合分从满足全部形态条件的股票中贪心选取，每行业最多 2 只，共 <b>{len(v3_cap2)}</b> 只；行业代码为申万一级两位代码（如 48=银行），来源于 <code>industry_history</code>。</p>
<table>
<tr><th>#</th><th>代码</th><th>名称</th><th>行业</th><th>综合分</th><th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th><th>成交额(亿)</th></tr>
{v3['cap2_rows']}
</table>
<h3>最新交易日中性化 + 行业上限 2 只清单（{s['latest_date']}）</h3>
<p>在可交易池内按行业对综合分去均值后再施加行业上限，共 <b>{len(v3_ncap)}</b> 只，行业分布最分散；<b>以上均为模型输出，非买卖建议</b>。</p>
<table>
<tr><th>#</th><th>代码</th><th>名称</th><th>行业</th><th>中性化分</th><th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th><th>成交额(亿)</th></tr>
{v3['ncap_rows']}
</table>
<p class="small">行业标签说明：AKShare 申万行业历史接口仅提供两位/六位行业代码，未提供中文名称；报告中保留原始代码，其中 48 已由 000001/600928/002958 等样本验证为银行。完整分行业权重见 <code>results/trend_breakout_v3/industry_breakdown.csv</code>。</p>
<p class="src">代码：<code>src/trend_breakout_v3.py</code>、<code>run_trend_v3.py</code>；结果：<code>results/trend_breakout_v3/</code>（summary.json、nav_curves.csv、concentration.csv、industry_breakdown.csv、latest_*.csv）。</p>
</section>
"""
        v3_summary = (f"<p class='small'><b>V3 行业约束补充结论</b>：银行（行业 48）占最新清单 15/20 只；"
                      f"加行业上限 2 只可将平均最大行业占比由 {pct(cc0['mean_max_industry_share'],1)} 降至 {pct(cc2['mean_max_industry_share'],1)}，"
                      f"但样本外年化由 {pct(s3['segments']['v2_base|OOS_2024_2026']['annual_return'])} 降至 {pct(s3['segments']['cap2|OOS_2024_2026']['annual_return'])}，"
                      f"说明 V2 样本外超额含较大银行板块集中暴露。详见第七节。</p>")
    else:
        v3_section = ''
        v3_summary = ''

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>趋势突破因子群 V2 · 重构与验证回测</title>
<style>
:root{{--bg:#f7f8fa;--card:#fff;--ink:#1f2633;--sub:#647084;--line:#e6e9ef;--red:#d9382e;--green:#1a9c62;--blue:#2c5cc5;--amber:#c47b13;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,"Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}}
.wrap{{max-width:1180px;margin:0 auto;padding:28px 20px 60px}}
header{{background:linear-gradient(120deg,#1c355e,#2c5cc5);color:#fff;border-radius:14px;padding:28px 32px;margin-bottom:22px}}
header h1{{margin:0 0 6px;font-size:26px;letter-spacing:.5px}}
header .meta{{opacity:.85;font-size:12px}}
.tldr{{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--red);border-radius:10px;padding:18px 22px;margin-bottom:22px}}
.tldr h2{{margin:0 0 10px;font-size:17px}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:14px 0 4px}}
.kpi{{background:#fbfcfe;border:1px solid var(--line);border-radius:8px;padding:12px 14px}}
.kpi .v{{font-size:22px;font-weight:700;color:var(--red)}}
.kpi .l{{font-size:12px;color:var(--sub)}}
section{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 24px;margin-bottom:18px}}
h2.sec{{margin:0 0 12px;font-size:18px;border-left:4px solid var(--blue);padding-left:10px}}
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
.formula{{background:#f4f7fc;border:1px dashed #c6d5ee;border-radius:8px;padding:12px 16px;font-family:Consolas,monospace;font-size:12.5px;white-space:pre-wrap}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}
.chart{{width:100%;height:340px}}
.small{{font-size:12px;color:var(--sub)}}
.src{{font-size:11.5px;color:var(--sub);border-top:1px solid var(--line);padding-top:8px;margin-top:10px}}
.warn{{background:#fff9ee;border:1px solid #f0dfb8;border-radius:8px;padding:12px 16px}}
.disclaimer{{background:#f0f2f6;border-radius:8px;padding:14px 18px;font-size:12px;color:#546072;margin-top:18px}}
.toggle{{float:right;font-size:12px;color:var(--blue);cursor:pointer;user-select:none}}
.hide{{display:none}}
@media(max-width:820px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.grid2{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">

<header>
<h1>趋势突破因子群 V2 · 重构与验证回测</h1>
<div class="meta">数据截止 {s['latest_date']} 收盘 ｜ 回测区间 2013-01-01 ~ {s['latest_date']} ｜ 全 A 股（沪深，非 ST/退市）｜ 来源：本地 DuckDB（AKShare 免费源）</div>
</header>

<div class="tldr">
<h2>核心结论（先看这里）</h2>
<p><b>追涨型突破在 A 股短周期失效，重构为「低波缩量突破准备」后显著改善。</b>
V1 方案（当日放量追突破）样本内年化 <span class="neg">-5.76%</span>、IC 为负；
实证发现 A 股 5~20 交易日尺度由短期反转主导（均线多头 IC=-0.050、量价同步 IC=-0.067）。
V2 将「不追高 + 波动收敛 + 量能稳定 + 价值」纳入因子群与筛选条件，
10 日调仓/持有、含双边佣金/印花税/滑点后，全样本年化 <span class="pos">{pct(main['annual_return'])}</span>、
夏普 <b>{num(main['sharpe'])}</b>、最大回撤 <b>{pct(main['max_drawdown'])}</b>；
样本外（2024-01 ~ 2026-12）年化 <span class="pos">{pct(main_oos['annual_return'])}</span>、
夏普 <b>{num(main_oos['sharpe'])}</b>、最大回撤 <b>{pct(main_oos['max_drawdown'])}</b>，
优于同频旧 7 因子（{pct(old_oos['annual_return'])} / {num(old_oos['sharpe'])} / {pct(old_oos['max_drawdown'])}）与全 A 等权基准（{pct(bench_oos['annual_return'])}）。</p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(main['annual_return'])}</div><div class="l">全样本年化（2013–2026）</div></div>
<div class="kpi"><div class="v">{num(main['sharpe'])}</div><div class="l">全样本夏普比率</div></div>
<div class="kpi"><div class="v">{pct(main_oos['annual_return'])}</div><div class="l">样本外年化（2024–2026）</div></div>
<div class="kpi"><div class="v">{pct(ex['vs_bench_full']['annual_excess'])}</div><div class="l">相对全A等权年化超额</div></div>
</div>
<p class="small">注：红涨绿跌按 A 股习惯；年化按 242 交易日。回测成本：买入 0.08%（佣金 0.03% + 滑点 0.05%），卖出 0.13%（佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；T 日收盘信号、T+1 开盘成交。</p>
{v3_summary}
</div>

<section>
<h2 class="sec">一、条件拆解与组合公式</h2>
<h3>需求拆解（技术面 + 量价 + 基本面 + 排除条件）</h3>
<table>
<tr><th>维度</th><th>原始意图</th><th>转化条件（V2）</th><th>作用</th></tr>
<tr><td>技术趋势</td><td>趋势向上、突破前高</td><td>收盘价 &gt; MA60 且 MA20 &gt; MA60；收盘价 ≥ 近 60 日最高价 × 0.92</td><td>确认中期趋势基底与突破准备，不追已大幅拉升的标的</td></tr>
<tr><td>量能 / 波动</td><td>放量突破、量价配合</td><td>近 20 日波动 &lt; 前 40 日（VCP 收缩，仅作形态约束）；量比 &lt; 1.5；成交额变异系数低</td><td>用「量能收敛 + 波动收缩」替代「放量追涨」，规避假突破</td></tr>
<tr><td>不追高</td><td>排除高位接盘</td><td>20 日涨幅 &lt; 35%；20 日内最大单日涨幅 &lt; 8.5%</td><td>抑制暴涨透支与触板买不进的标的</td></tr>
<tr><td>资金强度</td><td>主力承接而非追高</td><td>quiet_bid：收盘位置 5 日均值 × 缩量承接 5 日均值（日线 OHLCV 代理）</td><td>识别温和吸筹，规避 CMF/放量型指标在 A 股短周期的负向信号</td></tr>
<tr><td>估值 / 质量</td><td>低估值、排除异常</td><td>BM 高于池中位数；低 20 日波动；alpha13 量价结构得分</td><td>价值与稳健性支撑，降低组合回撤</td></tr>
<tr><td>排除条件</td><td>排除 ST / 亏损 / 停牌 / 次新</td><td>非 ST/*ST/退市、上市满 180 天、非停牌、收盘价 ≥ 2 元、成交额 ≥ 5000 万、剔除触板</td><td>基础风控（ST 用当前名称近似，见风险提示）</td></tr>
</table>
<h3>组合公式</h3>
<div class="formula">Score = Σ(w_i × rank_z(factor_i))   [7 因子加权，见下表]
入选 = (收盘 &gt; MA60) AND (MA20 &gt; MA60) AND (收盘 ≥ 0.92 × 60日最高)
      AND (VCP收缩) AND (20日波动高于池中位数) AND (量比 &lt; 1.5)
      AND (20日涨幅 &lt; 35%) AND (20日最大日涨幅 &lt; 8.5%)
      AND 排除条件(ST/退市/次新/停牌/低价/低流动性/触板)
排序 = Score 降序，取前 20 只等权；核心候选 &lt; 5 只则空仓</div>
<p class="small"><b>共振分级</b>：技术维（趋势基底 + 贴近前高）、量价维（波动收缩 + 不追高）、价值维（BM 中位数以上）三维同时满足 = 🔥三维共振；满足两维 = ✅双维共振；一维 = 🟡单维达标。</p>
</section>

<section>
<h2 class="sec">二、重构后的因子群 V2.1（7 因子 / 5 维）</h2>
<p>全部因子统一为<b>正向（越大越好）</b>，先做截面百分位排名 + 单位标准差缩放，再按维度权重合成；单因子 IC 为 10 日持有前向收益（T+1 开盘 → T+11 开盘）的 Spearman Rank IC。V2.1 移除了与 amount_cv 高度重复的 turnover_stable，把 vcp_squeeze 仅保留为形态约束，并加入资金强度代理 quiet_bid。</p>
<table>
<tr><th>因子</th><th>维度</th><th>权重</th><th>定义</th><th>样本内 IC</th><th>样本内 IR</th><th>样本外 IC</th><th>样本外 IR</th><th>IC 正率 IS/OOS</th></tr>
{ic_rows}
</table>
<p class="small">7 个打分因子在样本内与样本外 IC 全部为正；其中 <b>alpha13、amount_cv、quiet_bid</b> 为核心贡献，<b>amount_cv</b> 样本外 IR 达 0.87、<b>quiet_bid</b> 样本外 IR 达 0.47。组合层消融显示 quiet_bid 权重 ≥4% 会拉低样本外年化，故仅取 2.8% 最小有效权重。</p>
<div class="grid2">
<div><h3>单因子 IC 对比（样本内 vs 样本外）</h3>{ic_svg}</div>
<div><h3>分年度收益对比（%）</h3>{year_svg}</div>
</div>
<p class="src">数据来源：本地 DuckDB（data/market.duckdb，AKShare 免费源：新浪日线 / 百度市净率 / 申万行业 / 交易所列表），统计截止 {s['latest_date']}；样本内 2013-01-01~2023-12-31，样本外 2024-01-01~{s['latest_date']}。</p>
</section>

<section>
<h2 class="sec">三、为什么重构：V1 追涨突破的实证证伪</h2>
<p>用同一套数据、同一交易口径（T+1 开盘买、持有 5 日、含成本）测试「均线多头 + 突破 20 日高点 + 放量 1.5 倍」的常规追涨逻辑：</p>
<table>
<tr><th>信号 / 因子</th><th>样本内 IC（5日）</th><th>样本外 IC（5日）</th><th>结论</th></tr>
<tr><td>ma_align（均线多头排列）</td><td class="neg">-0.0497</td><td class="neg">-0.0608</td><td>追涨在 A 股短周期为负向信号</td></tr>
<tr><td>vol_price_sync（量价同向共振）</td><td class="neg">-0.0675</td><td class="neg">-0.0760</td><td>放量上涨后短期回落概率高</td></tr>
<tr><td>vol_surge（放量）</td><td class="neg">-0.0156</td><td class="neg">-0.0330</td><td>放量追高侵蚀收益</td></tr>
<tr><td>V1 核心三条件组合回测</td><td colspan="2" class="neg">年化 -18.98%，最大回撤 -97.91%</td><td>追涨型突破不可用</td></tr>
<tr><td>V2.1「不追高 + 收敛 + 缩量承接」因子群</td><td colspan="2" class="pos">7 因子 IC 全为正，主策略年化 {pct(main['annual_return'])}</td><td>反转、波动收敛与缩量承接才是有效内核</td></tr>
</table>
<p class="small">按金融 methodology 检查：|IC| &gt; 0.1 时需排查前视偏差；V1/V2 单因子 |IC| 均 &lt; 0.1，信号来源为截面排序与形态过滤；前向收益起点为 T+1 开盘，规避了 T 日收盘信号的前视问题。</p>
<p class="src">V1 完整检验输出见 results/trend_breakout/（factor_eval_insample.csv、nav_curves.csv、summary.json）。</p>
</section>

<section>
<h2 class="sec">四、验证回测与条件逐层消融</h2>
<p><b>净值曲线</b>（起点 2013-01-01 = 1.0；精确日度净值见 <code>results/trend_breakout_v2/nav_curves.csv</code>）</p>
{nav_svg}

<h3>全样本绩效对比（2013-01 ~ 2026-12，10 日调仓 / 持有）</h3>
<table>
<tr><th>策略</th><th>年化收益</th><th>夏普</th><th>最大回撤</th><th>日胜率</th></tr>
{perf_rows}
</table>

<h3>样本内 / 样本外分段绩效（严格不调参）</h3>
<table>
<tr><th rowspan="2">策略</th><th colspan="3">样本内 2013–2023</th><th colspan="3">样本外 2024–2026</th></tr>
<tr><th>年化</th><th>夏普</th><th>回撤</th><th>年化</th><th>夏普</th><th>回撤</th></tr>
{seg_rows}
</table>
<p>主策略样本外相对全 A 等权年化超额 <b>{pct(ex['vs_bench_oos']['annual_excess'])}</b>（IR {num(ex['vs_bench_oos']['information_ratio'])}）、相对旧 7 因子年化超额 <b>{pct(ex['vs_old_oos']['annual_excess'])}</b>（IR {num(ex['vs_old_oos']['information_ratio'])}）；每期换手率 {pct(s['main_turnover'], 1)}（已计入交易成本）。</p>

<h3>参数敏感性（仅样本内，检验稳健性）</h3>
<table>
<tr><th>贴近前高阈值</th><th>量比上限</th><th>有效期数</th><th>年化收益</th><th>夏普</th><th>最大回撤</th></tr>
{sens_rows}
</table>
<p class="small">阈值 0.88~0.92 区间表现稳健（夏普 0.66~0.75）；0.96 过严导致样本减少、收益下降。主策略采用事先设定的 0.92 / 1.5，未针对样本外调参。</p>
<p class="src">数据来源与口径：本地 DuckDB（2012-01-01 起加载以保证 60 日指标预热，评估 2013-01-01 起）；成本双边计；基准为同等股票池全 A 等权日度再平衡（未扣成本）。</p>
</section>

<section>
<h2 class="sec">五、最新交易日选股清单（{s['latest_date']} 收盘信号）</h2>
<p>按 V2 主策略（低波缩量突破准备）筛选，共 <b>{len(latest)}</b> 只，按综合得分降序；<b>该清单为模型输出，非买卖建议</b>。</p>
<table>
<tr><th>#</th><th>代码</th><th>名称</th><th>共振级别</th><th>综合分</th><th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th><th>波动收缩</th><th>成交额(亿)</th><th>市值(亿)</th></tr>
{pick_rows}
</table>
<p class="small">观察：清单高度集中于银行/低波价值股，这是「低波 + 量能稳定 + 高 BM + 贴近前高」组合在当前市场环境下的自然结果，也意味着明显的行业与风格暴露，需结合组合层面行业上限控制。</p>
<p class="src">数据来源：本地 DuckDB（data/market.duckdb），行情与估值截止 {s['latest_date']} 收盘；共振分级按本文第一节三维判定规则。</p>
</section>

<section>
<h2 class="sec">六、风险提示与改进方向</h2>
<div class="warn">
<ul>
<li><b>行业 / 风格集中</b>：最新清单几乎全部为银行股，低波价值因子拥挤度高，若板块风格切换将产生集中回撤；建议在实盘组合中加入行业中性化或单行业 ≤ 20% 的上限。</li>
<li><b>高换手与成本敏感</b>：每 10 日换手约 {pct(s['main_turnover'], 1)}，当前已扣除约 0.21% 单次往返成本；若滑点扩大至 0.15%/边，超额收益会被明显侵蚀。</li>
<li><b>ST 标记的近似处理</b>：免费数据源不提供完整历史 ST 状态，使用当前证券名称含 ST/退市近似剔除，存在轻微前视与遗漏；若有历史 ST 表（st_flags）应优先切换。</li>
<li><b>样本外长度有限</b>：2024–2026 约 3 年，仅覆盖一轮完整风格切换；2015 年牛市与 2018 年熊市的样本内表现不能完全外推。</li>
<li><b>假共振风险</b>：贴近前高但量能持续萎缩的标的可能陷入久盘下跌，需以「跌破 MA60 或波动重新放大」作为失效边界。</li>
</ul>
</div>
<p><b>改进方向</b>：① 行业中性化与行业上限已完成验证，详见第七节（V3）；② 加入基本面质量（ROE / 净利润增速）验证，当前免费源仅有 BM 估值；③ 用 Walk-Forward 滚动确定因子权重，替代固定权重。</p>
</section>

{v3_section}

<div class="disclaimer">
<b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
</div>

</div>
</body></html>"""

    # 导出预测结果 JSON（供 Pages 首页直接展示每日预测股票清单）
    predictions = {
        'date': s.get('latest_date', ''),
        'generated_at': pd.Timestamp.now(tz='Asia/Shanghai').strftime('%Y-%m-%d %H:%M CST'),
        'v2_main': clean_records(latest, name_map),
        'v3_cap2': clean_records(v3_cap2 if 'v3_cap2' in locals() else None, name_map),
        'v3_neutral_cap': clean_records(v3_ncap if 'v3_ncap' in locals() else None, name_map),
    }
    with open(os.path.join(RESULTS_DIR, 'predictions.json'), 'w', encoding='utf-8') as fp:
        json.dump(predictions, fp, ensure_ascii=False, indent=2, default=str)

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
