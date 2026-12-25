"""生成 S3 假共振改进报告（账簿晨报主题）。"""
import json, os, sys
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from make_trend_report import REPORT_CSS

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'results', 's3_antiresonance')
WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = json.load(open(os.path.join(HERE, 'summary.json'), encoding='utf-8'))
R = {r['key']: r for r in S['rows']}
D = {d['key']: d for d in S['diagnostics']}


def pct(v, digits=2, sign=False):
    if v is None or pd.isna(v):
        return '—'
    return f'{v*100:+.{digits}f}%' if sign else f'{v*100:.{digits}f}%'


def num(v, digits=2):
    return '—' if v is None or pd.isna(v) else f'{v:+.{digits}f}'


keys = [v['key'] for v in S['variants'] if v['key'] != 'S1_base']
vals = [(k, S['nw_raw'][k]['annual_diff'] * 100, S['nw_anchor20'][k]['annual_diff'] * 100) for k in keys]
BEST_K, BEST_A, BEST_B = max(vals, key=lambda x: x[1])
RAW_T = [S['nw_raw'][k]['t_nw10'] for k in keys]
ANC_T = [S['nw_anchor20'][k]['t_nw10'] for k in keys]

rows_html = []
for v in S['variants']:
    key, desc = v['key'], v['desc']
    r = R[key]
    nr = S['nw_raw'].get(key, {'annual_diff': 0.0, 't_nw10': float('nan')})
    na = S['nw_anchor20'].get(key, {'annual_diff': 0.0, 't_nw10': float('nan')})
    raw_t = '—' if key == 'S1_base' else num(nr['t_nw10'])
    anc_t = '—' if key == 'S1_base' else num(na['t_nw10'])
    cls = ' class="hl"' if key == BEST_K else ''
    rows_html.append(
        f'<tr{cls}><td><b>{key}</b></td><td>{desc}</td>'
        f'<td class="n">{pct(r["annual_return"])}</td><td class="n">{pct(r["IS_annual"])}</td>'
        f'<td class="n">{pct(r["OOS_annual"])}</td><td class="n">{num(r["OOS_sharpe"])}</td>'
        f'<td class="n">{pct(r["OOS_mdd"])}</td><td class="n">{pct(D[key]["pool_pass"], 1)}</td>'
        f'<td class="n">{raw_t}</td><td class="n">{anc_t}</td></tr>')
TABLE = '\n'.join(rows_html)
mx = max(abs(v) for _, a, b in vals for v in (a, b)) or 1.0
bars = []
H = 34
for i, (k, a, b) in enumerate(vals):
    y = 30 + i * H
    ca, cb = ('#B53227' if a >= 0 else '#1F6B52'), ('#8A641C' if b >= 0 else '#1F6B52')
    wa, wb = abs(a) / mx * 170, abs(b) / mx * 170
    xa = 240 if a >= 0 else 240 - wa
    xb = 240 if b >= 0 else 240 - wb
    anc_a = 'start' if a >= 0 else 'end'
    anc_b = 'start' if b >= 0 else 'end'
    txa = xa + wa + 4 if a >= 0 else xa - 4
    txb = xb + wb + 4 if b >= 0 else xb - 4
    bars.append(f'<text x="10" y="{y+14}" font-size="11" fill="#191813">{k}</text>')
    bars.append(f'<rect x="{xa:.1f}" y="{y+2}" width="{wa:.1f}" height="11" fill="{ca}" opacity="0.85"/>')
    bars.append(f'<rect x="{xb:.1f}" y="{y+15}" width="{wb:.1f}" height="11" fill="{cb}" opacity="0.7"/>')
    bars.append(f'<text x="{txa:.1f}" y="{y+11}" font-size="9" text-anchor="{anc_a}" fill="#191813">{a:+.1f}</text>')
    bars.append(f'<text x="{txb:.1f}" y="{y+24}" font-size="9" text-anchor="{anc_b}" fill="#191813">{b:+.1f}</text>')
BARS = '\n'.join(bars)
SVG = f'''<svg viewBox="0 0 480 {30+len(vals)*H+16}" width="100%" style="max-width:620px">
<line x1="240" y1="24" x2="240" y2="{24+len(vals)*H}" stroke="#6B6555" stroke-width="1"/>
<text x="240" y="16" font-size="10" text-anchor="middle" fill="#6B6555">相对 S1_base 年化差 (pp) · 朱砂=原始 / 赭石=中性化</text>
{BARS}</svg>'''

diag = S['diagnosis']
expo_orig = D['S3_orig']['exposures']
expo_best = D[BEST_K]['exposures']
expo_base = D['S1_base']['exposures']
gm_orig = list(D['S3_orig']['group_mix'].items())[:5]
gm_best = list(D[BEST_K]['group_mix'].items())[:5]

html = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>S3 假共振改进验证 · 量衡 QUANT LEDGER</title>
<style>{REPORT_CSS}
table.cmp td,table.cmp th{{padding:7px 8px;font-size:12px}}
table.cmp td.n{{text-align:right;font-variant-numeric:tabular-nums}}
.kpi .s{{font-size:11px;color:var(--ink-3);margin-top:2px;line-height:1.5}}
.seal{{display:inline-block;border:2px solid var(--vermilion);color:var(--vermilion);padding:0 5px;font-family:var(--serif);font-weight:700;font-size:13px}}
.chartbox{{background:var(--paper-2);border:1px solid var(--rule-soft);padding:10px;margin:12px 0;overflow-x:auto}}
</style></head><body>
<div class="topbar"><div class="topbar-in"><a class="brand" href="../../index.html">← 返回预测总览</a>
<div class="navlinks"><a class="nv" href="#s1">01 诊断</a><a class="nv" href="#s2">02 改进</a><a class="nv" href="#s3">03 对照</a><a class="nv" href="#s4">04 结论</a><a class="nv" href="#s5">05 风险</a></div></div></div>
<div class="wrap">
<header><div class="hd-kicker">量衡 QUANT LEDGER · 财务质量专题</div>
<h1>S3 假共振改进验证（PIT 口径修正复核）</h1>
<div class="meta">从「单期现金含量」到「TTM + 行业内相对分位」 · 公告日统一取真实 NOTICE_DATE · 数据截至 {S['latest_date']}</div></header>

<div class="tldr"><h2>核心结论（先看这里）</h2>
<p><b>公告日口径修正后，7 个现金含量变体全样本年化全部低于现行 F1</b>（S1_base {pct(R['S1_base']['annual_return'])}）：相对 S1 的原始年化差介于 {min(v[1] for v in vals):+.1f}pp ~ {max(v[1] for v in vals):+.1f}pp，原始 NW t 全部为负；组合层中性化后亦无一为正。此前「S3_rel60 双口径同向为正、可作为可选排雷入口」的结论已<b>撤回</b>。主策略维持现行 F1（ROE&gt;0 且归母净利润&gt;0），<b>不启用</b>现金含量规则及 TTM / 多期稳定 / 行业内相对分位中的任何变体。</p>
<div class="kpis">
<div class="kpi"><div class="v">{pct(R['S1_base']['annual_return'])}</div><div class="l">现行 F1 全样本年化（基准）</div></div>
<div class="kpi"><div class="v">{pct(R[BEST_K]['annual_return'])}</div><div class="l">相对最好变体 {BEST_K} 全样本年化</div></div>
<div class="kpi"><div class="v">{BEST_A:+.1f}pp</div><div class="l">最佳变体相对 S1 年化差（t={num(S['nw_raw'][BEST_K]['t_nw10'])}）</div></div>
<div class="kpi"><div class="v">{pct(D['S1_base']['pool_pass'],1)}</div><div class="l">S1 可交易池通过率（{BEST_K} {pct(D[BEST_K]['pool_pass'],1)}）</div></div>
</div></div>

<section id="s1"><h2 class="sec">01 · 诊断：季节性伪信号与公告日口径复核</h2>
<p>原 S3 用<strong>单期累计</strong>「经营现金流 / 归母净利润 ≥ 30%」。A 股财报为年初至今累计口径，Q1 现金流天然回笼慢、年报集中回款，同一家公司会因报季切换反复「通过 / 不通过」：</p>
<div class="kpis">
<div class="kpi"><div class="v">{diag['raw_pass_by_month']['Q1']:.1%}</div><div class="l">单期累计 · Q1 通过率</div><div class="s">年报季 {diag['raw_pass_by_month']['FY']:.1%}，相差 {(diag['raw_pass_by_month']['FY']-diag['raw_pass_by_month']['Q1'])*100:.1f}pp</div></div>
<div class="kpi"><div class="v">{diag['ttm_pass_by_month']['Q1']:.1%}~{diag['ttm_pass_by_month']['FY']:.1%}</div><div class="l">TTM 口径 · 四季通过率</div><div class="s">滚动四季消除季节性跳变</div></div>
<div class="kpi"><div class="v">{diag['raw_flip_rate']:.1%} → {diag['ttm_flip_rate']:.1%}</div><div class="l">相邻报告期信号翻转率</div><div class="s">TTM 降低 {(1-diag['ttm_flip_rate']/diag['raw_flip_rate'])*100:.0f}% 无意义翻转</div></div>
<div class="kpi"><div class="v">{S['nw_raw']['S3_orig']['annual_diff']*100:+.1f}pp</div><div class="l">原 S3 全样本相对 S1</div><div class="s">原始 t={num(S['nw_raw']['S3_orig']['t_nw10'])}；中性化后 {S['nw_anchor20']['S3_orig']['annual_diff']*100:+.1f}pp（t={num(S['nw_anchor20']['S3_orig']['t_nw10'])}）</div></div>
</div>
<p>同时，绝对现金含量天然偏向公用稳定、消费医药与低波大盘，使财务条件与既有风格 tilt 高度共线。需要说明的是：上一版（公告日口径修复前）曾观测到原 S3「原始为正、组合层熵平衡中性化后翻负」，据此判断为假共振；<b>公告日统一改为真实 NOTICE_DATE 后，原 S3 的原始口径已直接落后 S1</b>（{S['nw_raw']['S3_orig']['annual_diff']*100:+.1f}pp，t={num(S['nw_raw']['S3_orig']['t_nw10'])}），中性化后仍为负（{S['nw_anchor20']['S3_orig']['annual_diff']*100:+.1f}pp，t={num(S['nw_anchor20']['S3_orig']['t_nw10'])}）。此前观测到的正超额来自扩展接口更新日期污染公告日造成的滞后，而非可交易 alpha。</p></section>

<section id="s2"><h2 class="sec">02 · 三层改进方案（严格 PIT）</h2>
<p>在 <code>src/financial_scenarios.py</code> 中新增可配置选项，默认全部保持历史口径（零回归）：</p>
<ol>
<li><b>TTM 化（<code>cash_basis='ttm'</code>）</b>：TTM(Q1/Q2/Q3) = 本期累计 + 上年全年 − 上年同期累计；TTM(Q4) = 年报累计；生效公告日沿用基础业绩报表真实 <code>NOTICE_DATE</code>（扩展接口公告日为数据更新日期，不采用），杜绝未来信息。</li>
<li><b>多期稳定（<code>cash_min_periods</code>）</b>：要求最近连续 2~3 个已公告报告期均达标，滤除单期偶发回款/应收变动。</li>
<li><b>行业内相对分位（<code>cash_rel_group=True</code>, <code>cash_rel_q</code>）</b>：按决策日、行业经济属性组截面计算现金含量排名分位，替代绝对阈值，剥离「高现金含量 = 公用/大盘」的行业 tilt；金融与科技仍豁免。</li>
</ol></section>

<section id="s3"><h2 class="sec">03 · 八变体同口径对照</h2>
<p>主策略 V3.2 口径（10 日调仓、T+1 开盘含双边成本、Walk-Forward 权重、急跌熔断择时）；中性化列采用组合层锚定 ε=0.20 的 NW t。</p>
<div class="tscroll"><table class="cmp"><thead><tr><th>变体</th><th>说明</th><th>全样本</th><th>IS</th><th>OOS</th><th>OOS夏普</th><th>OOS回撤</th><th>可交易池通过</th><th>原始t</th><th>中性化t</th></tr></thead><tbody>{TABLE}</tbody></table></div>
<div class="chartbox">{SVG}</div>
<p class="small">风格暴露对比（size / value / vol）：S1_base {expo_base['size']:+.2f}/{expo_base['value']:+.2f}/{expo_base['vol']:+.2f}；S3_orig {expo_orig['size']:+.2f}/{expo_orig['value']:+.2f}/{expo_orig['vol']:+.2f}；<b>{BEST_K}</b>（表内高亮行，全样本相对 S1 最高）{expo_best['size']:+.2f}/{expo_best['value']:+.2f}/{expo_best['vol']:+.2f}。行业组占比（前 5）：S3_orig {gm_orig}；{BEST_K} {gm_best}。</p></section>

<section id="s4"><h2 class="sec">04 · 修正口径后的复核结论</h2>
<p><span class="seal">撤</span> <b>撤回上一版「S3_rel60 双口径同向为正、升级为可选排雷入口」的结论。</b>公告日统一取真实 <code>NOTICE_DATE</code> 后，7 个现金含量变体全样本年化全部低于 S1_base 的 {pct(R['S1_base']['annual_return'])}：相对 S1 的原始年化差介于 {min(v[1] for v in vals):+.1f}pp ~ {max(v[1] for v in vals):+.1f}pp，原始 NW t 全部为负（{num(min(RAW_T))} ~ {num(max(RAW_T))}）；组合层中性化后同样无一为正（年化差 {min(v[2] for v in vals):+.1f}pp ~ {max(v[2] for v in vals):+.1f}pp，t={num(min(ANC_T))} ~ {num(max(ANC_T))}）。表内表现相对最好的 <b>{BEST_K}</b> 全样本 {pct(R[BEST_K]['annual_return'])}（较 S1 {BEST_A:+.1f}pp，t={num(S['nw_raw'][BEST_K]['t_nw10'])}），仅样本外 {pct(R[BEST_K]['OOS_annual'])} 较高，但样本内 {pct(R[BEST_K]['IS_annual'])} 明显落后，且统计不显著；此前主推的 S3_rel60 全样本 {pct(R['S3_rel60']['annual_return'])}（{S['nw_raw']['S3_rel60']['annual_diff']*100:+.1f}pp）、OOS 亦降至 {pct(R['S3_rel60']['OOS_annual'])}。</p>
<p><b>成因</b>：旧口径把扩展接口的更新日期当作公告日并取三者较晚者，使扣非与现金流字段的实际可用时间整体滞后约一年，扭曲了 PIT 约束下现金含量规则的生效节奏。改用真实公告日后，原 S3 的表面正超额消失；上一版“TTM + 行业内分位可收敛假共振”的结论因此失去前提——问题不在去噪层，而在公告日口径本身。</p>
<p><b>落地结论</b>：主策略维持现行 F1（<code>ROE&gt;0 且归母净利润&gt;0</code>），<b>不启用</b>现金含量规则及 TTM / 多期稳定 / 行业内相对分位中的任何变体；相关开关保留为研究用途，默认关闭。</p></section>

<section id="s5"><h2 class="sec">05 · 风险提示与复现</h2>
<ul>
<li><b>统计显著性</b>：各变体相对 S1 的 Newey-West t 均为负（原始 {num(min(RAW_T))} ~ {num(max(RAW_T))}；中性化 {num(min(ANC_T))} ~ {num(max(ANC_T))}），无一达 5% 显著；方向一致为负，不存在可升级的候选。</li>
<li><b>池子收缩</b>：高门槛变体把可交易池通过率压到低位（{BEST_K} 仅 {pct(D[BEST_K]['pool_pass'],1)}，S1 为 {pct(D['S1_base']['pool_pass'],1)}），调仓期 {R[BEST_K]['n_periods']} vs {R['S1_base']['n_periods']}，交易机会与样本稳定性均受损。</li>
<li><b>行业分类覆盖</b>：2013–2018 行业映射覆盖有限，无映射股票按独立组处理，行业内相对分位口径受影响。</li>
<li><b>TTM 构造</b>：假定每年四季报告期齐全，缺失期返回 NaN 并视为财报无效；生效公告日沿用基础业绩报表真实 NOTICE_DATE，严格无前视。</li>
<li><b>口径敏感性</b>：本专题结果对财报公告日口径高度敏感（同一批财务数值，公告日晚一年即可把「跑输」变成「小幅跑赢」），任何 PIT 财务结论都应先核对公告日来源。</li>
</ul>
<p class="src">复现：<code>run_s3_antiresonance.py</code> → <code>make_s3_antiresonance_report.py</code>；核心数据 <code>results/s3_antiresonance/summary.json</code>、<code>variants.csv</code>、<code>daily_raw.csv</code>、<code>daily_anchor20.csv</code>。</p></section>

<div class="disclaimer"><b>免责声明</b>：数据来自公开市场与项目回测，仅供研究参考，不构成投资建议。市场有风险，投资需谨慎。</div>
</div>
</body></html>'''
dst = os.path.join(HERE, 'report.html')
open(dst, 'w', encoding='utf-8').write(html)
alt = os.path.join(WORKSPACE, 's3_antiresonance_report.html')
open(alt, 'w', encoding='utf-8').write(html)
print('REPORT_OK', dst, alt)
