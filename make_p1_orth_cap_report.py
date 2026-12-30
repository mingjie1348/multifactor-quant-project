"""
P1 共线正交化 × 维度权重上限 · 独立对照实验报告生成器
=====================================================
读取 results/p1_orth_cap/{params,decision,summary}.json 与 CSV，
生成账簿晨报风格的 results/p1_orth_cap/report.html（纯静态、无 JS、无外部依赖）。

运行：python3 make_p1_orth_cap_report.py
"""
from __future__ import annotations

import html
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from make_trend_report import REPORT_CSS, svg_line
from make_wf_monitor_longterm_report import theme_svg

OUT = os.path.join(RESULTS_DIR, 'p1_orth_cap')
VERMILION = '#B53227'
PINE = '#1F6B52'
OCHRE = '#8A641C'
GREY = '#9A927E'
BLUE = '#4B6478'
COLORS = {'CTRL': VERMILION, 'ORT_RESID': PINE, 'ORT_DROP': OCHRE,
          'DIMCAP30': BLUE, 'ORT_RESID+DIMCAP30': '#6F7F6A',
          'ORT_DROP+DIMCAP30': '#8A7F6B', 'bench': GREY}
LABELS = {'CTRL': '对照组 · 现行主策略 V3.2', 'ORT_RESID': '实验 · 对称残差正交化',
          'ORT_DROP': '实验 · 共线二选一', 'DIMCAP30': '实验 · 维度上限 30%',
          'ORT_RESID+DIMCAP30': '实验 · 正交化 + 维度上限',
          'ORT_DROP+DIMCAP30': '实验 · 二选一 + 维度上限', 'bench': '全 A 等权基准'}


def esc(v) -> str:
    return html.escape('' if v is None else str(v), quote=True)


def pct(x, d=2, sign=False) -> str:
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x * 100:+.{d}f}%' if sign else f'{x * 100:.{d}f}%'


def num(x, d=2, sign=False) -> str:
    if x is None or not np.isfinite(x):
        return '—'
    return f'{x:+.{d}f}' if sign else f'{x:.{d}f}'


def cls(x, positive_good=True) -> str:
    if x is None or not np.isfinite(x) or abs(x) < 1e-9:
        return ''
    good = x > 0 if positive_good else x < 0
    return 'pos' if good else 'neg'


def table(headers, rows, cls_attr='') -> str:
    th = ''.join(f'<th>{esc(h)}</th>' for h in headers)
    body = ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows)
    return f'<div class="tscroll"><table class="{cls_attr}"><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>'


def main():
    with open(os.path.join(OUT, 'params.json'), encoding='utf-8') as fp:
        P = json.load(fp)
    with open(os.path.join(OUT, 'decision.json'), encoding='utf-8') as fp:
        D = json.load(fp)
    with open(os.path.join(OUT, 'summary.json'), encoding='utf-8') as fp:
        S = json.load(fp)
    metrics = pd.read_csv(os.path.join(OUT, 'metrics.csv'))
    diag = pd.read_csv(os.path.join(OUT, 'diagnostics.csv'))
    nav = pd.read_csv(os.path.join(OUT, 'nav.csv'), index_col=0)
    groups = pd.read_csv(os.path.join(OUT, 'groups.csv'))

    adopted = D['adopted_groups']
    keep = D['final_decision'] == 'KEEP_BASELINE'
    banner = ('banner bad' if keep else 'banner ok')
    banner_txt = ('门控结论：全部实验组未通过预设双层验证，主策略 V3.2 保持不变。'
                  if keep else
                  '门控结论：' + '、'.join(adopted) + ' 通过双层验证，进入受控落地流程。')
    pairs = P['collinear_pairs']
    pair_txt = '、'.join(f'{x["a"]} × {x["b"]}（IS 平均 ρ={x["is_mean_corr"]:+.3f}）' for x in pairs) or '未识别到高危共线对'
    g = P['gates']
    ctrl = metrics[(metrics['group'] == 'CTRL') & (metrics['window'] == 'FULL')].iloc[0]
    ctrl_oos = metrics[(metrics['group'] == 'CTRL') & (metrics['window'] == 'OOS')].iloc[0]
    oos_win = f'{P["oos_window"][0]} ~ {P["oos_window"][1]}'

    # 净值曲线（全样本 + 双版本 SVG）
    nav_sub = nav.iloc[::max(len(nav) // 420, 1)]
    dts = [str(x)[:10] for x in nav_sub.index]
    series = {k: [round(float(v), 3) for v in nav_sub[k].to_numpy()]
              for k in LABELS if k in nav_sub.columns}
    nav_full = theme_svg(svg_line(dts, series, width=1120, height=300,
                                  colors=COLORS, labels=LABELS, bold='CTRL'))
    nav_compact = theme_svg(svg_line(dts, series, width=520, height=260, compact=True,
                                     colors=COLORS, labels=LABELS, bold='CTRL'))

    # 01 实验组与对照组
    grp_rows = []
    for _, r in groups.iterrows():
        grp_rows.append([
            f'<b>{esc(r["key"])}</b>',
            f'<span class="badge {"badge-red" if r["role"] == "对照组" else "badge-amber"}">{esc(r["role"])}</span>',
            esc(r['desc']),
            esc('是' if r['dim_cap'] else '否'),
        ])

    # 02 共线诊断
    corr_rows = []
    for x in pairs:
        od = P['orth_diag'].get(f'{x["a"]}|{x["b"]}', {})
        corr_rows.append([
            f'{esc(x["a"])} × {esc(x["b"])}', num(x['is_mean_corr'], 3, True),
            num(od.get('mean_rho_before'), 3, True), num(od.get('mean_abs_rho_after'), 3),
            num(P['orth_joint_ic']['before'], 4), num(P['orth_joint_ic']['after'], 4),
            pct(P['orth_joint_ic']['drop'], 2, True),
        ])
    dim_rows = []
    for _, r in diag.iterrows():
        dim_rows.append([
            f'<b>{esc(r["group"])}</b>', pct(r.get('dim_cap_trigger'), 1),
            pct(r.get('dim_cap_trigger_post'), 1),
            pct(r.get('dim_max_before'), 2), pct(r.get('dim_max_after'), 2),
            num(r.get('mean_eff_factors'), 2), pct(r.get('turnover'), 2),
        ])

    # 03 Layer 1 独立数据集验证
    l1_rows = []
    for _, r in metrics[metrics['window'].isin(['IS', 'OOS'])].iterrows():
        if r['window'] == 'IS':
            continue
        k = r['group']
        m_is = metrics[(metrics['group'] == k) & (metrics['window'] == 'IS')].iloc[0]
        l1_rows.append([
            f'<b>{esc(k)}</b>', esc(r['role']),
            pct(m_is['annual_return']), pct(m_is['diff_vs_ctrl'], 2, True) if k != 'CTRL' else '基线',
            num(m_is['t_nw10_vs_ctrl'], 2, True) if k != 'CTRL' else '—',
            pct(r['annual_return']), pct(r['diff_vs_ctrl'], 2, True) if k != 'CTRL' else '基线',
            f'<span class="{cls(r["t_nw10_vs_ctrl"]) if k != "CTRL" else ""}">{num(r["t_nw10_vs_ctrl"], 2, True) if k != "CTRL" else "—"}</span>',
            num(r['sharpe']), pct(r['max_drawdown']),
        ])

    # 04 Layer 2 稳定性与一致性
    l2_rows = []
    for _, r in diag.iterrows():
        k = r['group']
        reg = ' / '.join(f'{rk}:{pct(r.get(rk + "_diff"), 1, True)}'
                         for rk in ['R13_15', 'R16_19', 'R20_23', 'R24_26']
                         if rk + '_diff' in r and np.isfinite(r[rk + '_diff']))
        l2_rows.append([
            f'<b>{esc(k)}</b>',
            pct(r.get('year_win_vs_ctrl'), 0) if k != 'CTRL' else '—',
            pct(r.get('oos_year_win_vs_ctrl'), 0) if k != 'CTRL' else '—',
            f'{int(r["regime_improve_count"])}/4' if k != 'CTRL' else '—',
            pct(r.get('worst_regime_diff'), 2, True) if k != 'CTRL' else '—',
            pct(r.get('roll3y_win_vs_ctrl'), 0) if k != 'CTRL' else '—',
            pct(r.get('roll3y_median_diff'), 2, True) if k != 'CTRL' else '—',
            pct(r.get('turnover') - float(ctrl['turnover']), 2, True) if k != 'CTRL' else '基线',
            f'<span class="small">{reg}</span>',
        ])

    # 05 门控清单与未通过原因
    gate_rows, fail_blocks = [], []
    for d in D['groups']:
        if d['role'] != '实验组':
            continue
        passes = sum(c['pass'] for c in d['checks'])
        badge = ('badge-red' if d['decision'] == 'ADOPT' else 'badge-amber')
        gate_rows.append([
            f'<b>{esc(d["group"])}</b>',
            f'<span class="badge {badge}">{esc(d["decision"])}</span>',
            f'{passes}/{len(d["checks"])}',
            len(d['reasons']),
            esc('；'.join(d['reasons'][:3]) + ('…' if len(d['reasons']) > 3 else '')) if d['reasons'] else '全部预锁定标准通过',
        ])
        if d['reasons']:
            lis = ''.join(f'<li>{esc(x)}</li>' for x in d['reasons'])
            fail_blocks.append(f'<div class="warnbox"><b>{esc(d["group"])} 未通过原因（共 {len(d["reasons"])} 项）</b><ul>{lis}</ul></div>')

    gate_std_rows = [
        ['L1 开发集', f'IS 年化差 ≥ {pct(g["layer1_is_ann_diff_min"], 1, True)} 且 NW(10) t ≥ {num(g["layer1_is_t_nw10_min"], 2)}'],
        ['L1 独立验证集', f'OOS 年化增益 ≥ {pct(g["layer1_oos_ann_diff_min"], 1, True)}、NW(10) t ≥ {num(g["layer1_oos_t_nw10_min"], 2)}、夏普与回撤不劣化'],
        ['L2 年度一致性', f'全样本年度胜率 ≥ {pct(g["layer2_year_win_min"], 0)}，OOS 年度胜率 ≥ {pct(g["layer2_oos_year_win_min"], 0)}'],
        ['L2 制度块一致性', f'至少 {g["layer2_regime_improve_min"]}/4 块改善，最差块 ≥ {pct(g["layer2_worst_regime_diff_min"], 1, True)}'],
        ['L2 滚动与成本', f'滚动 3 年胜率 ≥ {pct(g["layer2_roll3y_win_min"], 0)}、中位差 &gt; 0、换手上升 ≤ {pct(g["layer2_turnover_diff_max"], 0)}'],
        ['L2-D 结构诊断', f'正交后残差 |ρ| ≤ {num(g["layer2_orth_resid_corr_max"], 2)}、联合 IC 损失 ≤ {pct(g["layer2_orth_ic_drop_max"], 0)}；维度上限触发率 ≥ {pct(g["layer2_dim_cap_trigger_min"], 0)} 且处理后维度权重 ≤ {pct(g["layer2_dim_weight_mean_max"], 0)}'],
    ]
    files = ['params.json', 'decision.json', 'summary.json', 'groups.csv', 'metrics.csv',
             'diagnostics.csv', 'daily_returns.csv', 'nav.csv', 'adopt_patch.json']
    file_links = ' · '.join(f'<a href="{esc(f)}">{esc(f)}</a>' for f in files)

    html_doc = f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>P1 正交化与维度上限对照实验 · 量衡账簿晨报</title>
<style>{REPORT_CSS}</style></head><body>
<div class="topbar"><div class="topbar-in">
  <a class="brand" href="../../index.html">量衡 QUANT LEDGER</a>
  <div class="navlinks">
    <a class="nv" href="../../index.html">首页</a>
    <a class="nv" href="#design">实验设计</a>
    <a class="nv" href="#diag">共线与维度诊断</a>
    <a class="nv" href="#l1">独立验证</a>
    <a class="nv" href="#l2">稳定性</a>
    <a class="nv" href="#gate">门控结论</a>
    <a class="nv" href="#repro">复现</a>
  </div>
</div></div>
<div class="wrap">
<header>
  <div class="hd-kicker">量衡 QUANT LEDGER · P1 因子治理对照实验</div>
  <h1>共线正交化 × 维度权重上限：双层验证门控报告</h1>
  <div class="meta">
    数据区间 {esc(P["data_range"][0])} ~ {esc(P["data_range"][1])}（{P["n_dates"]} 交易日 / {P["n_rebalance"]} 调仓日） ·
    开发集 IS {esc(P["is_window"][0])} ~ {esc(P["is_window"][1])} · 独立验证集 OOS {esc(oos_win)}<br>
    基线：主策略 V3.2（8 因子 / 6 维 / W36-C25%-S0 / PIT 财务硬过滤 / 急跌熔断） ·
    代码版本 <span class="mono">{esc(P["git_head"][:10])}</span>
  </div>
</header>

<div class="{banner}">{banner_txt}</div>

<div class="tldr">
  <h2>一句话结论</h2>
  <p>在完全不改硬约束、PIT 财务过滤、择时与交易成本的前提下，对 {esc(pair_txt)} 做对称残差正交化 /
  二选一，以及对 6 个打分层维度施加 {pct(P["dim_cap"], 0)} 权重上限，共检验 {len(groups)-1} 个实验组。
  对照组 OOS 年化 {pct(ctrl_oos["annual_return"])}、夏普 {num(ctrl_oos["sharpe"])}；
  {("没有实验组同时达到「OOS 年化增益 ≥ +1.0pp 且 NW(10) t ≥ 1.96」与全部稳定性一致性标准，故主策略维持 V3.2 不变。" if keep else
    "通过门控的实验组：" + "、".join(esc(x) for x in adopted) + "，将按受控流程落地并做逐位回归。")}</p>
  <div class="kpis">
    <div class="kpi"><div class="v">{len(groups)-1}</div><div class="l">实验组数量（1 对照组）</div></div>
    <div class="kpi"><div class="v">{len(adopted)}</div><div class="l">通过双层验证并采纳</div></div>
    <div class="kpi"><div class="v">{pct(ctrl["annual_return"])}</div><div class="l">对照组全样本年化</div></div>
    <div class="kpi"><div class="v">{pct(ctrl_oos["annual_return"])}</div><div class="l">对照组 OOS 年化</div></div>
  </div>
</div>

<section id="design"><h2 class="sec">01 · 实验设计与预锁定通过标准</h2>
<p>全部实验组与对照组共用同一份原始因子宽表 <span class="mono">f</span>、截面 rank-z 面板、IC 表、
Walk-Forward 权重基线、PIT 财务过滤、硬约束与择时信号；唯一差异是被检验的处理，
保证「对照组 vs 实验组」为严格单变量对照。正交化只替换综合分输入 <span class="mono">z</span>，
<strong>不修改</strong> <span class="mono">maxret20 / low_vol</span> 在 <span class="mono">cond_no_chase / cond_vcp</span> 中的硬约束口径。</p>
{table(['组别', '角色', '处理说明', '维度上限'], grp_rows)}
<h3>预锁定双层验证标准（运行前写入脚本，不得事后调整）</h3>
{table(['层级', '通过标准'], gate_std_rows)}
</section>

<section id="diag"><h2 class="sec">02 · 共线诊断与维度权重诊断</h2>
<p>高危共线对仅由 <strong>IS 开发集</strong> 逐日截面 rank-z 相关均值识别（阈值 {num(P["corr_threshold"], 2)}），
OOS 数据不参与识别；二选一目标取 IS 期平均 |IC| 较低者（{esc(P["drop_factor"] or '无')}）。
对称残差正交化是满秩线性变换，理论不损失两因子张成空间的联合预测力，下表联合 IC 保留度用于校验实现。</p>
{table(['共线对', 'IS 平均 ρ', '正交前 ρ', '正交后 |ρ|', '联合 |IC| 前', '联合 |IC| 后', '联合 IC 损失'], corr_rows)}
<h3>逐组维度权重与换手</h3>
{table(['组别', '基线超限率', '处理后超限率', '维度最大权重(前)', '维度最大权重(后)', '有效因子数', '换手率'], dim_rows)}
</section>

<section id="l1"><h2 class="sec">03 · Layer 1：独立数据集验证</h2>
<p>开发集 IS 用于识别共线对与确定二选一目标；独立验证集 OOS（{esc(oos_win)}）完全不参与任何规则与参数选择。
显著性采用与持仓期一致的 Newey-West(10) t 检验（对照组日收益差）。</p>
{table(['组别', '角色', 'IS 年化', 'IS 差', 'IS t', 'OOS 年化', 'OOS 差', 'OOS t', 'OOS 夏普', 'OOS 回撤'], l1_rows)}
<div class="chartbox">
  <div class="chart-full">{nav_full}</div>
  <div class="chart-compact">{nav_compact}</div>
</div>
</section>

<section id="l2"><h2 class="sec">04 · Layer 2：稳定性与一致性验证</h2>
<p>检验改善是否来自单一制度块或短期运气：覆盖 14 个年度、4 个多年份制度块、滚动 3 年胜率与换手变化。</p>
{table(['组别', '年度胜率', 'OOS 年度胜率', '制度块改善', '最差制度块', '滚动3年胜率', '滚动3年中位差', '换手差', '分制度块年化差'], l2_rows)}
</section>

<section id="gate"><h2 class="sec">05 · 逐组门控判定与未通过原因</h2>
{table(['组别', '判定', '通过项', '未通过项', '关键未通过原因'], gate_rows)}
{''.join(fail_blocks) if fail_blocks else '<p>无未通过项。</p>'}
<div class="warn">
  <b>落地约束</b>：仅当某一实验组同时通过 Layer 1 独立数据集验证与 Layer 2 稳定性/一致性验证、
  并满足全部预锁定标准时，才允许进入主策略；否则主策略 <span class="mono">src/strategy.py</span> 保持原样（SHA256
  <span class="mono">{esc(D["strategy_sha256"][:16])}</span>，运行前后一致：{'是' if D["strategy_unchanged"] else '否'}）。
</div>
</section>

<section id="repro"><h2 class="sec">06 · 复现与输出清单</h2>
<div class="formula">python3 run_p1_orth_cap_experiment.py
python3 make_p1_orth_cap_report.py</div>
<p class="small">所有关键参数、预锁定标准、IS 相关矩阵、逐日收益与逐组检查明细均已落盘，可用上述命令逐位复现。
最终判定：<b>{esc(D["final_decision"])}</b>；{esc(D["summary"])}</p>
<p class="small">数据与文件：{file_links}</p>
</section>

<div class="disclaimer"><b>数据与免责声明</b>：数据来源为本地 DuckDB / Parquet（AKShare 免费源：新浪日线 / 百度 PB / 申万行业 / 东方财富财报 / 交易所列表）。
以上基于公开数据的量化研究，仅供参考，不构成投资建议。市场有风险，投资需谨慎；过往表现不预示未来收益。</div>
</div></body></html>'''

    out_path = os.path.join(OUT, 'report.html')
    with open(out_path, 'w', encoding='utf-8') as fp:
        fp.write(html_doc)
    print('报告已生成：', out_path, '字节数：', os.path.getsize(out_path))


if __name__ == '__main__':
    main()
