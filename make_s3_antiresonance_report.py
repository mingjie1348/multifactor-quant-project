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


rows_html = []
for v in S['variants']:
    key, desc = v['key'], v['desc']
    r = R[key]
    nr = S['nw_raw'].get(key, {'annual_diff': 0.0, 't_nw10': float('nan')})
    na = S['nw_anchor20'].get(key, {'annual_diff': 0.0, 't_nw10': float('nan')})
    raw_t = '—' if key == 'S1_base' else num(nr['t_nw10'])
    anc_t = '—' if key == 'S1_base' else num(na['t_nw10'])
    cls = ' class="hl"' if key == 'S3_rel60' else ''
    rows_html.append(
        f'<tr{cls}><td><b>{key}</b></td><td>{desc}</td>'
        f'<td class="n">{pct(r["annual_return"])}</td><td class="n">{pct(r["IS_annual"])}</td>'
        f'<td class="n">{pct(r["OOS_annual"])}</td><td class="n">{num(r["OOS_sharpe"])}</td>'
        f'<td class="n">{pct(r["OOS_mdd"])}</td><td class="n">{pct(D[key]["pool_pass"], 1)}</td>'
        f'<td class="n">{raw_t}</td><td class="n">{anc_t}</td></tr>')
TABLE = '\n'.join(rows_html)

keys = [v['key'] for v in S['variants'] if v['key'] != 'S1_base']
vals = [(k, S['nw_raw'][k]['annual_diff'] * 100, S['nw_anchor20'][k]['annual_diff'] * 100) for k in keys]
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
expo_best = D['S3_rel60']['exposures']
expo_base = D['S1_base']['exposures']
gm_orig = list(D['S3_orig']['group_mix'].items())[:5]
gm_best = list(D['S3_rel60']['group_mix'].items())[:5]

html = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>S3 假共振改进验证 · 量衡 QUANT LEDGER</title>
<style>{REPORT_CSS}
.bann{{background:linear-gradient(135deg,#B53227,#8A641C);color:#FAF7ED}}
table.cmp td,table.cmp th{{padding:6px 8px;font-size:12px}}
table.cmp td.n{{text-align:right;font-variant-numeric:tabular-nums}}
table.cmp tr.hl{{background:#F6ECD8;font-weight:600}}
.kv{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:14px 0}}
.kv div{{border-top:2px solid var(--ink);padding-top:8px}}
.kv .l{{font-size:12px;color:var(--ink-3)}}
.kv .v{{font-size:22px;font-family:var(--num);font-weight:700;color:var(--vermilion)}}
.kv .s{{font-size:11px;color:var(--ink-3)}}
.tscroll{{overflow-x:auto}} .seal{{display:inline-block;border:2px solid var(--vermilion);color:var(--vermilion);padding:0 5px;font-family:var(--serif);font-weight:700;font-size:13px}}
</style></head><body>
<div class="topbar"><div class="wrap"><a class="back" href="../index.html">← 返回预测总览</a>
<nav class="navlinks"><a href="#s1">01 诊断</a><a href="#s2">02 改进</a><a href="#s3">03 对照</a><a href="#s4">04 结论</a><a href="#s5">05 风险</a></nav></div></div>
<header class="wrap"><div class="hd-kicker">量衡 QUANT LEDGER · 财务质量专题</div>
<h1>S3 假共振改进验证</h1>
<p class="sub">从「单期现金含量」到「TTM + 行业内相对分位」 · 数据截至 {S['latest_date']}</p></header>
<main class="wrap">
<section id="s1"><h2>01 假共振诊断：季节性伪信号 + 风格共线</h2>
<p>原 S3 用<strong>单期累计</strong>「经营现金流 / 归母净利润 ≥ 30%」。但 A 股财报为年初至今累计口径，Q1 现金流天然回笼慢、年报集中回款，导致同一家公司仅仅因为报季切换就反复「通过 / 不通过」：</p>
<div class="kv">
<div><div class="l">单期累计 · Q1 通过率</div><div class="v">{diag['raw_pass_by_month']['Q1']:.1%}</div><div class="s">年报季 {diag['raw_pass_by_month']['FY']:.1%}，相差 {(diag['raw_pass_by_month']['FY']-diag['raw_pass_by_month']['Q1'])*100:.1f}pp</div></div>
<div><div class="l">TTM 口径 · 四季通过率</div><div class="v">{diag['ttm_pass_by_month']['Q1']:.1%}~{diag['ttm_pass_by_month']['FY']:.1%}</div><div class="s">滚动四季消除季节性跳变</div></div>
<div><div class="l">相邻报告期信号翻转率</div><div class="v">{diag['raw_flip_rate']:.1%} → {diag['ttm_flip_rate']:.1%}</div><div class="s">TTM 降低 {(1-diag['ttm_flip_rate']/diag['raw_flip_rate'])*100:.0f}% 无意义翻转</div></div>
<div><div class="l">组合层中性化后 S3 增量</div><div class="v">{S['nw_anchor20']['S3_orig']['annual_diff']*100:+.1f}pp</div><div class="s">原始 {S['nw_raw']['S3_orig']['annual_diff']*100:+.1f}pp → 中性化翻负，确认假共振</div></div>
</div>
<p>同时，绝对现金含量天然偏向公用稳定、消费医药与低波大盘，使财务条件与既有风格 tilt 高度共线；组合层熵平衡（锚定 Top10 ε=0.20，配平 5 个风格暴露 + 8 个行业组占比）后，原 S3 的 NW t 由 <b>{num(S['nw_raw']['S3_orig']['t_nw10'])}</b> 转为 <b>{num(S['nw_anchor20']['S3_orig']['t_nw10'])}</b>，增量消失。</p></section>

<section id="s2"><h2>02 三层改进方案（严格 PIT）</h2>
<p>在 <code>src/financial_scenarios.py</code> 中新增可配置选项，默认全部保持历史口径（零回归）：</p>
<ol>
<li><b>TTM 化（<code>cash_basis='ttm'</code>）</b>：TTM(Q1/Q2/Q3) = 本期累计 + 上年全年 − 上年同期累计；TTM(Q4) = 年报累计；生效公告日取三接口较晚者，杜绝未来信息。</li>
<li><b>多期稳定（<code>cash_min_periods</code>）</b>：要求最近连续 2~3 个已公告报告期均达标，滤除单期偶发回款/应收变动。</li>
<li><b>行业内相对分位（<code>cash_rel_group=True</code>, <code>cash_rel_q</code>）</b>：按决策日、行业经济属性组截面计算现金含量排名分位，替代绝对阈值，剥离「高现金含量 = 公用/大盘」的行业 tilt；金融与科技仍豁免。</li>
</ol></section>

<section id="s3"><h2>03 八变体同口径对照</h2>
<p>主策略 V3.2 口径（10 日调仓、T+1 开盘含双边成本、Walk-Forward 权重、急跌熔断择时）；中性化列采用组合层锚定 ε=0.20 的 NW t。</p>
<div class="tscroll"><table class="cmp"><thead><tr><th>变体</th><th>说明</th><th>全样本</th><th>IS</th><th>OOS</th><th>OOS夏普</th><th>OOS回撤</th><th>可交易池通过</th><th>原始t</th><th>中性化t</th></tr></thead><tbody>{TABLE}</tbody></table></div>
<div style="margin:18px 0">{SVG}</div>
<p class="small">风格暴露对比（size / value / vol）：S1_base {expo_base['size']:+.2f}/{expo_base['value']:+.2f}/{expo_base['vol']:+.2f}；S3_orig {expo_orig['size']:+.2f}/{expo_orig['value']:+.2f}/{expo_orig['vol']:+.2f}；<b>S3_rel60</b> {expo_best['size']:+.2f}/{expo_best['value']:+.2f}/{expo_best['vol']:+.2f}。行业组占比（前 5）：S3_orig {gm_orig}；S3_rel60 {gm_best}。</p></section>

<section id="s4"><h2>04 收敛判定与建议</h2>
<p><span class="seal">改</span> <b>S3_rel60（TTM + 行业内相对分位≥60%）</b>是唯一在原始与组合层中性化两个口径下同向为正的变体：
原始 <b>{S['nw_raw']['S3_rel60']['annual_diff']*100:+.1f}pp（t={num(S['nw_raw']['S3_rel60']['t_nw10'])}）</b>，
中性化 <b>{S['nw_anchor20']['S3_rel60']['annual_diff']*100:+.1f}pp（t={num(S['nw_anchor20']['S3_rel60']['t_nw10'])}）</b>，
且风格暴露与 S1 几乎一致（不再靠额外低波/价值 tilt 取胜），样本外回撤 {pct(R['S3_rel60']['OOS_mdd'])}、换手 {pct(R['S3_rel60']['turnover'],1)} 亦低于 S1。
相较之下，单纯 TTM 化（S3_ttm）与连坐多期（S3_ttm2/ttm3）要么全样本拖累、要么中性化翻负，说明<strong>噪声不是唯一问题，绝对阈值带来的风格共线才是假共振主因</strong>。</p>
<p><b>落地建议</b>：把可选轻度排雷入口从原 S3 升级为 S3_rel60：
<code>FIN_CFG['scenario']={{'mode':'unified','min_roe':0.0,'min_deduct':0.0,'min_cash':0.30,'ignore_deduct':True,'require_deduct_positive':False,'cash_basis':'ttm','cash_rel_group':True,'cash_rel_q':0.60}}</code>；
主策略默认仍维持 F1 口径——所有变体 |t| ≤ 0.66，增量属方向性改善、统计上仍不显著，不宜据此默认切换。</p></section>

<section id="s5"><h2>05 风险提示与复现</h2>
<ul>
<li><b>统计显著性</b>：各变体相对 S1 的 Newey-West t 均不显著（|t| ≤ 0.66），S3_rel60 只能视为假共振收敛后的可选项，而非已验证的稳定 alpha。</li>
<li><b>池子收缩</b>：S3_rel60 可交易池通过率 {pct(D['S3_rel60']['pool_pass'],1)}（S1 为 {pct(D['S1_base']['pool_pass'],1)}），会显著减少交易机会，样本外调仓期 285 vs 303。</li>
<li><b>行业分类覆盖</b>：2013–2018 行业映射覆盖有限，无映射股票按独立组处理，行业内相对分位口径受影响。</li>
<li><b>TTM 构造</b>：假定每年四季报告期齐全，缺失期返回 NaN 并视为财报无效；生效公告日取三接口较晚者，严格无前视。</li>
</ul>
<p class="small">复现：<code>run_s3_antiresonance.py</code> → <code>make_s3_antiresonance_report.py</code>；核心数据 <code>results/s3_antiresonance/summary.json</code>、<code>variants.csv</code>、<code>daily_raw.csv</code>、<code>daily_anchor20.csv</code>。</p></section>
</main>
<footer class="wrap">数据来自公开市场与项目回测 · 仅供参考，不构成投资建议 · 本分析由通达信AI智能体生成</footer>
</body></html>'''
dst = os.path.join(HERE, 'report.html')
open(dst, 'w', encoding='utf-8').write(html)
alt = os.path.join(WORKSPACE, 's3_antiresonance_report.html')
open(alt, 'w', encoding='utf-8').write(html)
print('REPORT_OK', dst, alt)
