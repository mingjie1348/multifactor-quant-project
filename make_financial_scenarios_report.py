"""PIT 财务场景化检验报告生成器（纯内联 SVG，离线可渲染）。"""
from __future__ import annotations

import html
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR

OUT = os.path.join(RESULTS_DIR, 'financial_scenarios')
WORKSPACE = '/mnt/c/Users/1/WorkBuddy/2026-12-23-01-21-25'
RED, GREEN, BLUE, GOLD, GREY = '#d9382e', '#17804a', '#2c5cc5', '#c47b13', '#8a94a6'


def esc(s):
    return html.escape(str(s))


def pct(x, d=2, sign=True):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return '—'
    return f'{x*100:+.{d}f}%' if sign else f'{x*100:.{d}f}%'


def num(x, d=2):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return '—'
    return f'{x:.{d}f}'


def cls(x):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return ''
    return 'pos' if x > 0 else ('neg' if x < 0 else '')


def svg_bars(labels, series, width=540, height=270):
    """分组柱状图。series=[(name,color,values)]"""
    pad_l, pad_r, pad_t, pad_b = 48, 12, 30, 52
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for _, _, arr in series for v in arr if np.isfinite(v)]
    lo, hi = (min(all_v + [0.0]), max(all_v + [0.0])) if all_v else (0, 1)
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    lo -= span * 0.08
    hi += span * 0.08
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-6}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val*100:.0f}%</text>')
    y0 = Y(0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width-pad_r}" y2="{y0:.1f}" stroke="#b8c2d2" stroke-width="1.2"/>')
    n = len(labels)
    gw = iw / max(n, 1)
    bw = gw * 0.76 / max(len(series), 1)
    for i, lab in enumerate(labels):
        x0 = pad_l + i * gw + gw * 0.12
        for si, (_, color, arr) in enumerate(series):
            v = arr[i]
            if not np.isfinite(v):
                continue
            y, yb = Y(v), Y(0)
            top, h = min(y, yb), max(abs(y - yb), 0.8)
            parts.append(f'<rect x="{x0+si*bw:.1f}" y="{top:.1f}" width="{max(bw-1.2,1):.1f}" height="{h:.1f}" fill="{color}" rx="1"/>')
        parts.append(f'<text x="{pad_l+(i+0.5)*gw:.1f}" y="{height-32}" text-anchor="middle" font-size="9.5" fill="#5c6b82">{esc(lab)}</text>')
    lx = pad_l
    for name, color, _ in series:
        parts.append(f'<rect x="{lx}" y="5" width="10" height="4" fill="{color}"/>')
        parts.append(f'<text x="{lx+14}" y="10" font-size="10.5" fill="#40506b">{esc(name)}</text>')
        lx += 14 + len(name) * 10 + 14
    parts.append('</svg>')
    return ''.join(parts)


def svg_line(dates, series, width=1120, height=300):
    pad_l, pad_r, pad_t, pad_b = 52, 20, 28, 30
    iw, ih = width - pad_l - pad_r, height - pad_t - pad_b
    all_v = [v for arr in series.values() for v in arr if np.isfinite(v)]
    lo, hi = min(all_v), max(all_v)
    if lo == hi:
        hi = lo + 1
    def X(i): return pad_l + iw * i / max(len(dates) - 1, 1)
    def Y(v): return pad_t + ih * (1 - (v - lo) / (hi - lo))
    parts = [f'<svg viewBox="0 0 {width} {height}" style="width:100%;height:auto;background:#fff">']
    for k in range(5):
        val = lo + (hi - lo) * k / 4
        y = Y(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-pad_r}" y2="{y:.1f}" stroke="#e8ecf2"/>')
        parts.append(f'<text x="{pad_l-8}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="#7c8799">{val:.2f}</text>')
    step = max(len(dates) // 8, 1)
    for i in range(0, len(dates), step):
        parts.append(f'<text x="{X(i):.1f}" y="{height-8}" text-anchor="middle" font-size="10" fill="#7c8799">{dates[i][:7]}</text>')
    for name, arr in series.items():
        color = {'S1_base': BLUE, 'S7_scenario': RED, 'S4_unified': GOLD, 'S0_none': GREY}.get(name, GREY)
        sw = '2.4' if name == 'S7_scenario' else '1.5'
        pts = ' '.join(f'{X(i):.1f},{Y(v):.1f}' for i, v in enumerate(arr) if np.isfinite(v))
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="{sw}" points="{pts}"/>')
    lx = pad_l
    for name, label in [('S1_base', '现行 ROE>0'), ('S4_unified', '统一阈值'),
                        ('S7_scenario', '行业×市值场景'), ('S0_none', '无财务过滤')]:
        color = {'S1_base': BLUE, 'S7_scenario': RED, 'S4_unified': GOLD, 'S0_none': GREY}[name]
        parts.append(f'<rect x="{lx}" y="6" width="12" height="4" fill="{color}"/>')
        parts.append(f'<text x="{lx+16}" y="11" font-size="11" fill="#40506b">{label}</text>')
        lx += 115
    parts.append('</svg>')
    return ''.join(parts)


def table(headers, rows):
    th = ''.join(f'<th>{esc(h)}</th>' for h in headers)
    trs = []
    for r in rows:
        trs.append('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>')
    return f'<div class="tw"><table><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'


def main():
    S = json.load(open(os.path.join(OUT, 'summary.json'), encoding='utf-8'))
    dm, dg = pd.read_csv(os.path.join(OUT, 'main_scenarios.csv')), pd.read_csv(os.path.join(OUT, 'growth_scenarios.csv'))
    diag = S['diagnostics']
    th = S['thresholds']
    rows_m = []
    for _, r in dm.iterrows():
        k = r['key']
        t = S['strategies']['main']['nw_vs_base'].get(k, {}).get('t_nw10', np.nan)
        rows_m.append([
            esc(r['desc']),
            f'<span class="{cls(r["annual_return"])}">{pct(r["annual_return"])}</span>',
            num(r['sharpe']),
            f'<span class="{cls(r["max_drawdown"])}">{pct(r["max_drawdown"])}</span>',
            f'<span class="{cls(r["IS_annual"])}">{pct(r["IS_annual"])}</span>',
            f'<span class="{cls(r["OOS_annual"])}">{pct(r["OOS_annual"])}</span>',
            num(r['OOS_sharpe']),
            f'<span class="{cls(r["OOS_mdd"])}">{pct(r["OOS_mdd"])}</span>',
            pct(diag[k].get('pool_pass', np.nan), 1, False),
            num(t),
        ])
    rows_g = []
    for _, r in dg.iterrows():
        k = r['key']
        t = S['strategies']['growth']['nw_vs_base'].get(k, {}).get('t_nw10', np.nan)
        rows_g.append([
            esc(r['desc']),
            f'<span class="{cls(r["annual_return"])}">{pct(r["annual_return"])}</span>',
            num(r['sharpe']),
            f'<span class="{cls(r["max_drawdown"])}">{pct(r["max_drawdown"])}</span>',
            f'<span class="{cls(r["IS_annual"])}">{pct(r["IS_annual"])}</span>',
            f'<span class="{cls(r["OOS_annual"])}">{pct(r["OOS_annual"])}</span>',
            num(r['OOS_sharpe']),
            f'<span class="{cls(r["OOS_mdd"])}">{pct(r["OOS_mdd"])}</span>',
            pct(diag[k].get('pool_pass', np.nan), 1, False),
            num(t),
        ])
    headers = ['财务场景', '全样本年化', '夏普', '最大回撤', 'IS年化', 'OOS年化', 'OOS夏普', 'OOS回撤', '可交易池通过率', 'NW t<br>vs现行']
    tbl_m = table(headers, rows_m)
    tbl_g = table(headers, rows_g)

    # 阈值表
    tier_names = th['tier_names']
    group_names = th['group_names']
    thr_rows = []
    for gname, base in th['industry_base'].items():
        for tid in (1, 2, 3):
            adj = th['tier_adj'][str(tid)]
            roe = base['roe'] * adj['roe_mul']
            ded = min(0.95, base['deduct'] + adj['deduct_add'])
            cash = None if base['cash'] is None else base['cash'] + adj['cash_add']
            thr_rows.append([
                esc(group_names[gname]), esc(tier_names[str(tid)]),
                pct(roe, 1, False), pct(ded, 0, False),
                '豁免' if cash is None else pct(cash, 0, False),
            ])
    tbl_thr = table(['行业组', '市值档', '年化ROE ≥', '扣非/归母 ≥', '经营现金流/归母 ≥'], thr_rows)

    # 通过率分维度柱状图（S7）
    d7 = diag['S7_scenario']
    by_g = d7.get('by_group', {})
    by_t = d7.get('by_tier', {})
    bar_g = svg_bars([group_names.get(k, k) for k in by_g],
                     [('完整场景通过率', BLUE, list(by_g.values()))], width=540, height=250)
    bar_t = svg_bars([tier_names.get(k, k) for k in by_t],
                     [('完整场景通过率', GOLD, list(by_t.values()))], width=540, height=250)

    # 持仓行业/市值分布（S1 vs S7）
    def mix_rows(strat, key, mix_key):
        d = {r['key']: r for _, r in pd.read_csv(os.path.join(OUT, f'{strat}_scenarios.csv')).iterrows()}
        import ast
        v = d[key][mix_key]
        a = ast.literal_eval(v) if isinstance(v, str) else (v if isinstance(v, dict) else {})
        return a
    gm1, gm7 = mix_rows('main', 'S1_base', 'group_mix'), mix_rows('main', 'S7_scenario', 'group_mix')
    keys = sorted(set(gm1) | set(gm7), key=lambda x: -(gm1.get(x, 0) + gm7.get(x, 0)))
    bar_hold = svg_bars(keys, [
        ('现行过滤', BLUE, [gm1.get(k, 0) for k in keys]),
        ('行业×市值场景', RED, [gm7.get(k, 0) for k in keys]),
    ], width=540, height=270)

    # 最新交易日选股清单对比
    latest = S['strategies']['main']['latest']
    def latest_rows(key):
        out = []
        for i, r in enumerate(latest.get(key, [])[:10], 1):
            out.append([str(i), esc(r['order_book_id']), esc(r.get('board', '')),
                        num(r['score'], 3), num(r['close']), pct(r['ret_20']),
                        num(r['amount_yi']), num(r['mcap_yi'] / 1e4, 2) + '万亿' if r['mcap_yi'] >= 1e4 else num(r['mcap_yi'], 0) + '亿'])
        return out
    lh = ['#', '代码', '板块', '综合分', '收盘', '20日涨幅', '成交额(亿)', '总市值']
    tbl_l1 = table(lh, latest_rows('S1_base'))
    tbl_l7 = table(lh, latest_rows('S7_scenario'))

    # 数据驱动结论
    m = {r['key']: r for _, r in dm.iterrows()}
    g = {r['key']: r for _, r in dg.iterrows()}
    b, s3, s7, s4 = m['S1_base'], m['S3_cash'], m['S7_scenario'], m['S4_unified']
    nw3 = S['strategies']['main']['nw_vs_base']['S3_cash']['t_nw10']
    nw7 = S['strategies']['main']['nw_vs_base']['S7_scenario']['t_nw10']
    g7, gb = g['S7_scenario'], g['S1_base']
    all_keys = [d['key'] for d in S['scenarios']]
    best_m_oos = max(all_keys, key=lambda k: m[k]['OOS_annual'])
    best_g_oos = max(all_keys, key=lambda k: g[k]['OOS_annual'])

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PIT 财务场景化检验 · 扣非 / 经营现金流 / ROE</title>
<style>
:root{{--ink:#1c2940;--sub:#5c6b82;--line:#e3e8f0;--bg:#f6f8fb;--card:#fff;--red:#d9382e;--green:#17804a}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1180px;margin:0 auto;padding:26px 22px 60px}}
header{{background:linear-gradient(135deg,#1e355f,#2c5cc5);color:#fff;border-radius:14px;padding:26px 30px;margin-bottom:18px}}
header h1{{margin:0 0 8px;font-size:24px;letter-spacing:.3px}}header p{{margin:2px 0;opacity:.9;font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:16px 0 22px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}}
.kpi .l{{font-size:12px;color:var(--sub)}}.kpi .v{{font-size:22px;font-weight:700;margin-top:4px}}.kpi .s{{font-size:11px;color:var(--sub);margin-top:2px}}
section{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 24px;margin-bottom:16px}}
h2{{font-size:17px;margin:0 0 12px;padding-left:10px;border-left:4px solid #2c5cc5}}
h3{{font-size:14px;margin:18px 0 8px;color:#2b3d5c}}
p{{margin:8px 0}}.small{{font-size:12px;color:var(--sub)}}
.tw{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:12.5px}}
th,td{{padding:7px 9px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}}
th:first-child,td:first-child{{text-align:left}}thead th{{background:#eef2f9;color:#2b3d5c;font-weight:600;position:sticky;top:0}}
tbody tr:hover{{background:#f9fbff}}.pos{{color:var(--red);font-weight:600}}.neg{{color:var(--green);font-weight:600}}
.grid2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px}}
.concl{{background:#f0f5ff;border:1px solid #d4e2fc;border-radius:10px;padding:14px 18px}}
.concl li{{margin:7px 0}}.disclaimer{{font-size:11.5px;color:var(--sub);margin-top:20px;padding:12px 16px;background:#fff;border:1px dashed #cfd8e6;border-radius:8px}}
</style></head><body><div class="wrap">
<header>
<h1>PIT 财务场景化检验：扣非净利润 · 经营现金流 · ROE 阈值</h1>
<p>数据区间 {esc(S['data_range'][0])} ~ {esc(S['data_range'][1])} · {S['n_rebal']} 个调仓日 · 10 日调仓/持有 · T+1 开盘成交 · 含双边成本</p>
<p>严格 PIT：公告日 notice_date &lt; 信号日 T 生效（统一取业绩报表 <code>RPT_LICO_FN_CPD</code> 的真实 <code>NOTICE_DATE</code>；扩展接口公告日实为数据更新日期，不用于 PIT 判定）；行业取 industry_history.start_date 时点映射；市值取 T 日盘后总市值</p>
</header>
<div class="kpis">
<div class="kpi"><div class="l">扩展财报覆盖</div><div class="v">{diag['S7_scenario'].get('has_fin', np.nan)*100:.1f}%</div><div class="s">扣非与经营现金流按 (代码,报告期) 回填</div></div>
<div class="kpi"><div class="l">现行过滤 · OOS 年化</div><div class="v">{pct(b['OOS_annual'],1,False)}</div><div class="s">ROE&gt;0 且非亏损（夏普 {num(b['OOS_sharpe'])}）</div></div>
<div class="kpi"><div class="l">现金含量规则 · OOS 年化</div><div class="v">{pct(s3['OOS_annual'],1,False)}</div><div class="s">S3_cash：全样本 {pct(s3['annual_return'],1,False)}，NW t={num(nw3)}</div></div>
<div class="kpi"><div class="l">行业×市值维度</div><div class="v">7 × 3</div><div class="s">完整场景 OOS {pct(s7['OOS_annual'],1,False)}，全样本 {pct(s7['annual_return'],1,False)}</div></div>
</div>

<section><h2>一、字段扩展与 PIT 口径</h2>
<p>在原东方财富业绩报表（<code>RPT_LICO_FN_CPD</code>：加权 ROE、归母净利润、EPS、营收、<code>NOTICE_DATE</code>）基础上，按报告期批量补齐两个批量接口：</p>
<ul>
<li><b>扣非归母净利润</b> <code>DEDUCT_PARENT_NETPROFIT</code>（<code>RPT_DMSK_FN_INCOME</code>）→ 衍生 <code>扣非占比 = 扣非归母 / 归母净利润</code>，识别一次性损益与补贴依赖；</li>
<li><b>经营活动现金流净额</b> <code>NETCASH_OPERATE</code>（<code>RPT_DMSK_FN_CASHFLOW</code>）→ 衍生 <code>现金含量 = 经营现金流 / 归母净利润</code>，衡量利润兑现质量；</li>
<li>扩展接口的 <code>NOTICE_DATE</code> 实为数据更新日期（实测普遍晚于首次公告约一年），不能作为 PIT 生效日；生效公告日统一沿用基础业绩报表的真实公告日，杜绝前视；行业按 <code>industry_history.start_date</code> 时点映射，市值用信号日 T 盘后总市值。</li>
</ul>
<p class="small">存储层 DuckDB <code>financials</code> 表按 schema v2 扩展 <code>deduct_net_profit</code>、<code>operate_cashflow</code> 两列（旧 v1 库经受控迁移重建）；<code>src/data_loader.py</code> 的增量更新同步拉取扩展接口。</p>
</section>

<section><h2>二、场景化阈值表（行业基准 × 市值修正）</h2>
<p>阈值由「行业基准 × 市值修正 × 全局严格度」生成：小盘（&lt;50 亿）信息质量较弱故 ROE/扣非/现金要求更严；大盘（&gt;200 亿）ROE 中枢较低故 ROE 门槛下调、现金含量略上调；金融与科技行业豁免现金含量比率（银行放贷计入经营现金流、科技企业研发前置，直接比较会系统性误杀）。</p>
{tbl_thr}
<p class="small">全局严格度 tightness 默认 1.0；宽松版 ×0.7、严格版 ×1.3。所有场景统一要求「最新有效报告期年龄 ≤ 540 天」且「归母净利润 &gt; 0」。</p>
</section>

<section><h2>三、通过率诊断（完整场景 S7）</h2>
<p>完整场景在可交易池上的平均通过率 <b>{pct(diag['S7_scenario'].get('pool_pass', np.nan), 1, False)}</b>，最新交易日 <b>{pct(diag['S7_scenario'].get('latest_pool_pass', np.nan), 1, False)}</b>；现行过滤分别为 {pct(diag['S1_base'].get('pool_pass', np.nan), 1, False)} / {pct(diag['S1_base'].get('latest_pool_pass', np.nan), 1, False)}。</p>
<div class="grid2"><div><h3>按行业经济属性组</h3>{bar_g}</div><div><h3>按市值档</h3>{bar_t}</div></div>
</section>

<section><h2>四、主策略 14 场景对照</h2>
<p>全A Top10、crash 择时、板块中位数波动门槛与 Walk-Forward ICIR 权重全部固定，仅改变财务质量硬过滤规则。NW t 为相对现行过滤（S1_base）的配对日收益差 Newey-West(lag=10) 稳健 t 值。</p>
{tbl_m}
<p><span class="toggle" onclick="toggleNav()">[切换图 / 表]</span><b>净值曲线</b>（起点 2013-01-01 = 1.0，主策略代表场景）</p>
<div id="navChart">{svg_line([str(x)[:10] for x in pd.read_csv(os.path.join(OUT, 'nav_dates.csv'))['date']] if os.path.exists(os.path.join(OUT, 'nav_dates.csv')) else [str(x)[:10] for x in pd.date_range('2013-01-01', '2026-12-23', freq='10D')],
      {k: pd.read_csv(os.path.join(OUT, 'nav_main.csv'))[k].tolist() if os.path.exists(os.path.join(OUT, 'nav_main.csv')) else [] for k in ['S1_base','S4_unified','S7_scenario','S0_none']})}</div>
</section>

<section><h2>五、成长策略 14 场景对照</h2>
<p>创业板 + 中小板 Top5、MA20 择时、单因子上限 15%。此前交互检验已证实成长池对财务过滤敏感，此处进一步检验扣非/现金流/ROE 场景化能否改善该负效应。</p>
{tbl_g}
</section>

<section><h2>六、持仓结构与条件拆解</h2>
<div class="grid2">
<div><h3>主策略持仓行业组分布（现行 vs 完整场景）</h3>{bar_hold}</div>
<div><h3>条件拆解（主策略全样本 / 样本外年化）</h3>
{table(['场景', '全样本', 'OOS', 'OOS夏普'], [
 [esc(r['desc']), f'<span class="{cls(r["annual_return"])}">{pct(r["annual_return"])}</span>',
  f'<span class="{cls(r["OOS_annual"])}">{pct(r["OOS_annual"])}</span>', num(r['OOS_sharpe'])]
 for _, r in dm[dm.key.isin(['S1_base','S2_deduct','S3_cash','S4_unified','S7_scenario','S10_no_cash','S11_no_deduct','S12_all_pos','S13_flag_tier'])].iterrows()])}</div>
</div>
<h3>最新交易日 {esc(S['latest_date'])} 选股清单对比</h3>
<div class="grid2"><div><h4>现行过滤 S1_base</h4>{tbl_l1}</div><div><h4>行业×市值场景 S7_scenario</h4>{tbl_l7}</div></div>
</section>

<section><h2>七、结论与建议</h2>
<div class="concl"><ul>
<li><b>主策略现行 F1（ROE&gt;0 且非亏损）在 14 个场景中仍是全样本最优基准，没有任何额外财务规则能稳定跑赢它。</b>完全不过滤的 S0_none 全样本 {pct(m['S0_none']['annual_return'])}，与现行 {pct(b['annual_return'])} 的 NW t={num(S['strategies']['main']['nw_vs_base']['S0_none']['t_nw10'])}（不显著），但样本外由 {pct(b['OOS_annual'],1,False)} 降至 {pct(m['S0_none']['OOS_annual'],1,False)}；其余场景全样本年化均低于现行：S3_cash {pct(s3['annual_return'])}（NW t={num(nw3)}）、S2_deduct {pct(m['S2_deduct']['annual_return'])}（t={num(S['strategies']['main']['nw_vs_base']['S2_deduct']['t_nw10'])}）、完整场景 S7 {pct(s7['annual_return'])}（t={num(nw7)}）。样本外最高的 S4_unified（{pct(m['S4_unified']['OOS_annual'],1,False)}）与 S7（{pct(s7['OOS_annual'],1,False)}）均以样本内大幅收缩为代价（IS {pct(m['S4_unified']['IS_annual'])} / {pct(s7['IS_annual'])}），不宜外推。</li>
<li><b>公告日口径修复后，现金含量规则（S3_cash）不再具备「优于现行」的证据。</b>主策略全样本 {pct(s3['annual_return'])} vs 现行 {pct(b['annual_return'])}（{abs(s3['annual_return']-b['annual_return'])*100:.2f}pp 落后，NW t={num(nw3)}），最大回撤 {pct(s3['max_drawdown'])} vs {pct(b['max_drawdown'])} 略深；仅样本外 {pct(s3['OOS_annual'],1,False)} vs {pct(b['OOS_annual'],1,False)}（+{abs(s3['OOS_annual']-b['OOS_annual'])*100:.2f}pp，OOS 夏普 {num(s3['OOS_sharpe'])} vs {num(b['OOS_sharpe'])}）略高，统计不显著，且高度集中在近三年防御风格。扣非占比、行业/市值分档、组合场景的负贡献更明显（NW t 均 ≤ −1.77）。</li>
<li><b>成长策略：继续关闭财务硬过滤的证据最强；若合规必须加约束，用 S3_cash 或 S13 作回撤控制而非收益增强。</b>无过滤 S0_none 全样本 {pct(g['S0_none']['annual_return'])}、样本外 {pct(g['S0_none']['OOS_annual'],1,False)}，相对现行 S1_base 的 NW t={num(S['strategies']['growth']['nw_vs_base']['S0_none']['t_nw10'])}；完整场景 S7 降至 {pct(g7['annual_return'])}。在有过滤的变体中，S3_cash（{pct(g['S3_cash']['annual_return'])}，回撤 {pct(g['S3_cash']['max_drawdown'])}）与 S13_flag_tier（{pct(g['S13_flag_tier']['annual_return'])}，回撤 {pct(g['S13_flag_tier']['max_drawdown'])}）收益仍低于现行（{pct(gb['annual_return'])}），但最大回撤显著更浅（现行 {pct(gb['max_drawdown'])}），可作为合规下的回撤约束选项。</li>
<li><b>落地建议：</b>主策略维持现行 F1（<code>ROE&gt;0 且归母净利润&gt;0</code>），<b>不建议</b>切换为 S3_cash/扣非/完整场景；成长策略维持 <code>GROWTH_FIN_CFG.enabled=False</code>。扩展字段与场景化能力保留为监控与研究入口（例如单独观察扣非为负、现金流与利润背离的个股），不作为硬性剔除升级默认策略。所有场景相对现行的 NW t 均未达 5% 显著，任何切换都缺乏统计依据。</li>
</ul></div>
<p class="small">局限：免费东方财富接口仅提供最新披露口径快照，历史更正稿未单独留存；扣非与现金流仅覆盖 2010 年起；2013–2026 样本覆盖的风格周期有限；阈值基于经济先验设定，虽未在样本外调参，但多场景比较仍存在多重检验偏差。</p>
</section>

<div class="disclaimer">免责声明：以上内容基于公开数据与量化研究，仅供参考，不构成投资建议。市场有风险，投资需谨慎；过往表现不预示未来收益。</div>
</div>
<script>
function toggleNav(){{
  var c=document.getElementById('navChart');
  if(c.style.display==='none'){{c.style.display='';}}else{{c.style.display='none';}}
}}
</script>
</body></html>"""
    dst = os.path.join(WORKSPACE, 'financial_scenarios_report.html')
    with open(dst, 'w', encoding='utf-8') as fp:
        fp.write(html_doc)
    with open(os.path.join(OUT, 'report.html'), 'w', encoding='utf-8') as fp:
        fp.write(html_doc)
    print('REPORT_OK', dst, len(html_doc))


if __name__ == '__main__':
    main()
