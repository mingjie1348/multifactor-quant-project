"""
P1 因子治理 · 共线正交化 × 维度权重上限 · 独立对照实验
=====================================================
目标：检验两项 P1 改进能否在「不改变核心交易/约束/择时口径」的前提下稳定提升主策略，
      并由预设双层验证门控决定是否纳入主策略；任何一组未通过均保持主策略不变。

一、严格单变量对照（全部实验组与对照组共用同一份因子 f、rank-z 面板 z、IC 表、
    Walk-Forward 权重基线、PIT 财务过滤、硬约束、择时信号与交易成本）：
    对照组 CTRL              : 现行主策略 V3.2（8 因子 / 6 维 / W36-C25%-S0 / Top10 / crash 择时）
    实验组 ORT_RESID          : 对 IS 期识别的高危共线因子对做逐日对称残差正交化（仅改打分输入 z）
    实验组 ORT_DROP           : 共线对二选一（剔除 IS 期平均 |IC| 较低者，权重重分配）
    实验组 DIMCAP30           : 打分层 6 维合计权重上限 30%（与单因子上限 25% 迭代收敛）
    实验组 ORT_RESID+DIMCAP30 : 对称残差正交化 + 维度上限 30%
    实验组 ORT_DROP+DIMCAP30  : 二选一 + 维度上限 30%

    注：正交化仅作用于综合分输入 z，不修改 f 中的原始 maxret20 / low_vol，
        因此 cond_no_chase / cond_vcp 等硬约束口径与对照组逐位一致；
        IC 与 WF 权重沿用原始因子口径，保证每组仅改变一个被检验的处理。

二、双层验证协议（阈值在本文件顶部 GATES 中预先锁定，运行后不得事后调整）：
    Layer 1 · 独立数据集验证（Holdout OOS）
      - 开发集 IS：2013-01-01 ~ 2023-12-31（仅用于识别共线对、确定二选一目标）
      - 独立验证集 OOS：2024-01-01 ~ 最新交易日（完全不参与任何规则/参数选择）
      - 要求：IS 不显著劣化 + OOS 年化增益 >= +1.0pp 且 Newey-West(10) t >= 1.96
              + OOS 夏普与最大回撤不劣化。
    Layer 2 · 稳定性与一致性验证
      - 年度胜率 / OOS 年度胜率 / 4 个制度块改善数 / 最差制度块 / 滚动 3 年胜率与中位差 /
        换手率变化，以及结构诊断（共线残差相关、维度上限触发率与实际维度权重）。

三、门控输出：
    - 全部通过 → decision='ADOPT'，输出建议变更清单（adopt_patch.json），由受控流程落地主策略；
    - 任一未通过 → decision='KEEP_BASELINE'，逐条输出未通过原因，主策略文件保持原样。
    本脚本默认只读，不修改 src/strategy.py；可用 --apply 显式请求写入采纳补丁（需先通过门控）。

运行：python3 run_p1_orth_cap_experiment.py
      python3 run_p1_orth_cap_experiment.py --apply   # 仅在门控通过后写入采纳补丁
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.config import RESULTS_DIR
from src.strategy import (
    START_EVAL, CFG, FIN_CFG, FACTOR_NAMES, FACTOR_DIM_KEYS, SCORE_DIMENSIONS, WF_CFG,
    load_panels, load_financials, financial_quality_table, cs_rank_z, build_inst_info,
    compute_factors, composite_score, factor_ic_table, factor_forward_returns,
    rank_ic_series, walk_forward_weights, select_stocks, simulate, performance,
    timing_signal, _cap_weights,
)
from run_wf_monitor import (
    rebalance_schedule, equal_weight_bench, nw_tstat, ann_from_ret,
    sharpe_from_ret, mdd_from_nav, weight_diag,
)

OUT_DIR = os.path.join(RESULTS_DIR, 'p1_orth_cap')
STRATEGY_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src', 'strategy.py')

# ---------------------------------------------------------------------------
# 预先锁定的验证协议与通过标准（禁止事后为凑通过而调整）
# ---------------------------------------------------------------------------
IS_START, IS_END = '2013-01-01', '2023-12-31'
OOS_START = '2024-01-01'
REGIMES = [
    ('R13_15', '2013-01-01', '2015-12-31'),
    ('R16_19', '2016-01-01', '2019-12-31'),
    ('R20_23', '2020-01-01', '2023-12-31'),
    ('R24_26', '2024-01-01', '2026-12-31'),
]
HALVES = [('H1_13_19', '2013-01-01', '2019-12-31'),
          ('H2_20_26', '2020-01-01', '2026-12-31')]
ROLL_WIN = 726  # 滚动 3 年（交易日）

CORR_THRESHOLD = 0.70      # IS 期平均因子相关 >= 0.70 才认定为高危共线对
MAX_COLLINEAR_PAIRS = 2    # 最多处理 2 对，避免过度正交化
DIM_CAP = 0.30             # 打分层 6 维合计权重上限
DIM_CAP_ITERS = 12         # 维度上限 × 单因子上限迭代收敛次数

GATES = {
    'layer1_is_ann_diff_min': -0.005,     # 开发集年化不得劣于对照超过 0.5pp
    'layer1_is_t_nw10_min': -1.00,        # 开发集相对对照 NW(10) t 不得显著为负
    'layer1_oos_ann_diff_min': 0.010,     # 独立验证集年化增益 >= +1.0pp
    'layer1_oos_t_nw10_min': 1.96,        # 独立验证集 NW(10) t >= 1.96（双尾 5%）
    'layer1_oos_sharpe_diff_min': -0.02,  # OOS 夏普不劣化超过 0.02
    'layer1_oos_mdd_diff_min': -0.02,     # OOS 最大回撤不劣化超过 2pp（mdd 为负）
    'layer2_year_win_min': 0.60,          # 全样本逐年胜率 >= 60%
    'layer2_oos_year_win_min': 0.67,      # OOS 逐年胜率 >= 2/3
    'layer2_regime_improve_min': 3,       # 4 个制度块至少 3 块改善
    'layer2_worst_regime_diff_min': -0.010,  # 最差制度块不劣化超过 1.0pp
    'layer2_roll3y_win_min': 0.55,        # 滚动 3 年胜率 >= 55%
    'layer2_roll3y_median_min': 0.0,      # 滚动 3 年年化差中位数 > 0
    'layer2_turnover_diff_max': 0.05,     # 换手率上升不超过 5pp
    'layer2_orth_resid_corr_max': 0.15,   # 正交化后残差相关 <= 0.15
    'layer2_orth_ic_drop_max': 0.20,      # 共线对 IS 平均 |IC| 合计降幅 <= 20%
    'layer2_dim_cap_trigger_min': 0.05,   # 维度上限至少 5% 调仓日触发
    'layer2_dim_weight_mean_max': DIM_CAP + 0.0001,
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def git_head() -> str:
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=os.path.dirname(STRATEGY_PY),
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        return 'unknown'


def mean_abs_corr(z: dict, dates) -> pd.DataFrame:
    """IS 期逐日截面 rank-z 相关矩阵的均值（仅用于开发集识别共线对，无前视）。"""
    mats = []
    for d in dates:
        m = z['maxret20'].loc[d].notna() & z['low_vol'].loc[d].notna()
        if m.sum() < 100:
            continue
        frame = pd.DataFrame({k: z[k].loc[d] for k in FACTOR_NAMES}).loc[m]
        c = frame.corr()
        if c.notna().all().all():
            mats.append(c.to_numpy(dtype=np.float64))
    if not mats:
        return pd.DataFrame(0.0, index=FACTOR_NAMES, columns=FACTOR_NAMES)
    arr = np.mean(mats, axis=0)
    return pd.DataFrame(arr, index=FACTOR_NAMES, columns=FACTOR_NAMES)


def detect_collinear_pairs(z: dict, is_dates, threshold=CORR_THRESHOLD,
                           max_pairs=MAX_COLLINEAR_PAIRS) -> tuple[list[tuple[str, str, float]], pd.DataFrame]:
    """在开发集上数据驱动识别高危共线对（贪心、不共享因子）。"""
    cm = mean_abs_corr(z, is_dates)
    pairs, used = [], set()
    cand = []
    for i, a in enumerate(FACTOR_NAMES):
        for b in FACTOR_NAMES[i + 1:]:
            cand.append((abs(float(cm.loc[a, b])), a, b, float(cm.loc[a, b])))
    for rho, a, b, signed in sorted(cand, reverse=True):
        if rho < threshold or len(pairs) >= max_pairs:
            break
        if a in used or b in used:
            continue
        pairs.append((a, b, signed))
        used.update((a, b))
    return pairs, cm


def orthogonalize_z(z: dict, pairs) -> tuple[dict, dict]:
    """逐日对称正交化（协方差矩阵平方根逆 Σ^(-1/2) 变换），保持两因子对称且严格零相关。

    对单位方差、相关 ρ 的 (a, b)，令
        s = (a + b) / sqrt(2(1+ρ)),  d = (a - b) / sqrt(2(1-ρ))
        a⊥ = (s + d) / sqrt(2),      b⊥ = (s - d) / sqrt(2)
    等价于 a⊥ = α·a + β·b, b⊥ = β·a + α·b，其中
        α = (1/√(1+ρ) + 1/√(1-ρ))/2, β = (1/√(1+ρ) - 1/√(1-ρ))/2，
    满足 corr(a⊥, b⊥) = 2αβ + ρ(α²+β²) = 0（注意简单残差 (a-ρb, b-ρa) 会得 -ρ，并非正交）。
    仅替换共线两列的综合分输入；保留原有 NaN 覆盖，不改变任何硬约束或股票池。
    """
    out = {k: v.copy() for k, v in z.items()}
    diag = {}
    for a, b, _ in pairs:
        rhos, before, after, alpha_beta = [], [], [], []
        for d in z[a].index:
            za, zb = z[a].loc[d], z[b].loc[d]
            m = za.notna() & zb.notna()
            if m.sum() < 100:
                continue
            va, vb = za[m].to_numpy(dtype=np.float64), zb[m].to_numpy(dtype=np.float64)
            rho = float(np.corrcoef(va, vb)[0, 1])
            if not np.isfinite(rho) or abs(rho) >= 0.98:
                continue
            alpha = 0.5 * (1.0 / np.sqrt(1.0 + rho) + 1.0 / np.sqrt(1.0 - rho))
            beta = 0.5 * (1.0 / np.sqrt(1.0 + rho) - 1.0 / np.sqrt(1.0 - rho))
            pa = alpha * va + beta * vb
            pb = beta * va + alpha * vb
            pos = out[a].index.get_loc(d)
            mask_np = m.to_numpy()
            out[a].iloc[pos, mask_np] = pa.astype(np.float32)
            out[b].iloc[pos, mask_np] = pb.astype(np.float32)
            rhos.append(rho)
            before.append(np.corrcoef(va, vb)[0, 1])
            after.append(np.corrcoef(pa, pb)[0, 1])
            alpha_beta.append((alpha, beta))
        ab = np.mean(alpha_beta, axis=0) if alpha_beta else (float('nan'), float('nan'))
        diag[f'{a}|{b}'] = {
            'mean_rho_before': float(np.mean(before)) if before else float('nan'),
            'mean_rho_after': float(np.mean(after)) if after else float('nan'),
            'mean_abs_rho_after': float(np.mean(np.abs(after))) if after else float('nan'),
            'alpha_mean': float(ab[0]), 'beta_mean': float(ab[1]),
            'n_dates': len(before),
        }
    return out, diag


def cap_dimension_weights(w: pd.Series, dim_cap=DIM_CAP, factor_cap=0.25,
                          iters=DIM_CAP_ITERS) -> tuple[pd.Series, dict]:
    """在单因子上限 25% 基础上，对 6 个打分层维度合计权重迭代施加 30% 上限。"""
    dims = np.array([FACTOR_DIM_KEYS[f] for f in w.index])
    unique_dims = list(SCORE_DIMENSIONS)
    w0 = _cap_weights(w, factor_cap)
    base_dim = pd.Series(w0.to_numpy(), index=dims).groupby(level=0).sum().reindex(unique_dims).fillna(0.0)
    trigger = float(base_dim.max() > dim_cap + 1e-9)
    peak_before = float(base_dim.max())

    cur = w0.copy()
    for _ in range(iters):
        dsum = pd.Series(cur.to_numpy(), index=dims).groupby(level=0).sum().reindex(unique_dims).fillna(0.0)
        dc = _cap_weights(dsum, dim_cap)
        scale = (dc.reindex(dims).to_numpy() / np.maximum(dsum.reindex(dims).to_numpy(), 1e-12))
        cur = _cap_weights(cur * scale, factor_cap)
        dsum2 = pd.Series(cur.to_numpy(), index=dims).groupby(level=0).sum().reindex(unique_dims).fillna(0.0)
        if float(dsum2.max()) <= dim_cap + 1e-6:
            break
    final_dim = pd.Series(cur.to_numpy(), index=dims).groupby(level=0).sum().reindex(unique_dims).fillna(0.0)
    return cur, {
        'dim_cap_trigger': trigger,
        'dim_max_before': peak_before,
        'dim_max_after': float(final_dim.max()),
        'dim_weights_after': {k: float(v) for k, v in final_dim.items()},
    }


def joint_ic_check(raw, z_base, z_orth, pairs, is_dates, hold=CFG['hold']) -> dict:
    """对称正交化为满秩线性变换：检验共线对张成空间的联合前向预测 IC 是否保持不变。

    返回 IS 期平均 |IC|（正交前 / 正交后）与联合 IC 损失；理论值应约等于 0。
    """
    if not pairs:
        return {'before': float('nan'), 'after': float('nan'), 'drop': float('nan')}
    a, b, _ = pairs[0]
    fwd = factor_forward_returns(raw, hold)
    before, after = [], []
    for d in is_dates:
        za, zb = z_base[a].loc[d], z_base[b].loc[d]
        pa, pb = z_orth[a].loc[d], z_orth[b].loc[d]
        y = fwd.loc[d]
        m = za.notna() & zb.notna() & pa.notna() & pb.notna() & y.notna()
        if m.sum() < 100:
            continue
        yy = y[m].to_numpy(dtype=np.float64)
        for (x1, x2), buf in [((za[m], zb[m]), before), ((pa[m], pb[m]), after)]:
            X = np.column_stack([np.ones(int(m.sum())), x1.to_numpy(np.float64), x2.to_numpy(np.float64)])
            beta, *_ = np.linalg.lstsq(X, yy, rcond=None)
            pred = X @ beta
            ic = spearmanr(yy, pred).statistic
            if np.isfinite(ic):
                buf.append(abs(float(ic)))
    b_ic, a_ic = float(np.mean(before)), float(np.mean(after))
    return {'before': b_ic, 'after': a_ic, 'drop': 1.0 - a_ic / b_ic if b_ic > 0 else float('nan')}


def build_groups(pairs, drop_factor):
    """返回 (组标签 -> 处理设定)，CTRL 明确标记为对照组，其余为实验组。"""
    has_orth = bool(pairs)
    has_drop = bool(drop_factor)
    specs = [
        {'key': 'CTRL', 'role': '对照组', 'orth': 'none', 'dim_cap': False, 'drop': None,
         'desc': '现行主策略 V3.2（8 因子 / W36-C25%-S0 / 无正交 / 无维度上限）'},
    ]
    if has_orth:
        specs.append({'key': 'ORT_RESID', 'role': '实验组', 'orth': 'symmetric_resid',
                      'dim_cap': False, 'drop': None, 'desc': '高危共线对逐日对称残差正交化（仅打分 z）'})
        specs.append({'key': 'ORT_RESID+DIMCAP30', 'role': '实验组', 'orth': 'symmetric_resid',
                      'dim_cap': True, 'drop': None, 'desc': '对称残差正交化 + 维度上限 30%'})
    if has_drop:
        specs.append({'key': 'ORT_DROP', 'role': '实验组', 'orth': 'drop_one', 'dim_cap': False,
                      'drop': drop_factor, 'desc': f'共线对二选一：剔除 {drop_factor} 并重分配权重'})
        specs.append({'key': 'ORT_DROP+DIMCAP30', 'role': '实验组', 'orth': 'drop_one',
                      'dim_cap': True, 'drop': drop_factor,
                      'desc': f'剔除 {drop_factor} + 维度上限 30%'})
    specs.append({'key': 'DIMCAP30', 'role': '实验组', 'orth': 'none', 'dim_cap': True,
                  'drop': None, 'desc': '6 维合计权重上限 30%（与单因子 25% 迭代收敛）'})
    return specs


def _dim_max(row: pd.Series) -> float:
    return float(max(_dim_sum(row, dk) for dk in SCORE_DIMENSIONS))


def _dim_sum(row, dim_key):
    return float(sum(row[f] for f in FACTOR_NAMES if FACTOR_DIM_KEYS[f] == dim_key))


def apply_weight_treatment(wf_base, spec):
    """按实验设定变换逐日权重；两步可叠加（先二选一，再维度上限），对照组原样返回。"""
    do_drop = spec['orth'] == 'drop_one' and bool(spec['drop'])
    do_dimcap = bool(spec['dim_cap'])
    rows = {}
    for d, row in wf_base.iterrows():
        r = row.copy()
        if do_drop:
            r[spec['drop']] = 0.0
            r = _cap_weights(r, WF_CFG['max_weight'])
        if do_dimcap:
            r, _ = cap_dimension_weights(r)
        rows[d] = r
    wf = pd.DataFrame.from_dict(rows, orient='index')[FACTOR_NAMES] if (do_drop or do_dimcap) else wf_base
    before = wf_base.apply(_dim_max, axis=1)
    after = wf.apply(_dim_max, axis=1)
    d = {
        'dim_cap_trigger': float((before > DIM_CAP + 1e-9).mean()),
        'dim_cap_trigger_post': float((after > DIM_CAP + 1e-9).mean()),
        'dim_max_before': float(before.mean()),
        'dim_max_after': float(after.mean()),
        'dim_weights_after': {k: float(np.mean([_dim_sum(r, k) for _, r in wf.iterrows()]))
                              for k in SCORE_DIMENSIONS},
    }
    return wf, d


def window_metrics(r: pd.Series, bench_nav: pd.Series, ctrl_r: pd.Series | None,
                   start: str, end: str, label: str) -> dict:
    mask = (r.index >= pd.Timestamp(start)) & (r.index <= pd.Timestamp(end))
    rr = r.loc[mask]
    bb = bench_nav.pct_change().reindex(rr.index).fillna(0.0)
    nav = (1.0 + rr).cumprod()
    out = {'window': label, 'start': start, 'end': end, 'n_days': int(len(rr)),
           'annual_return': ann_from_ret(rr), 'sharpe': sharpe_from_ret(rr),
           'max_drawdown': mdd_from_nav(nav), 'bench_ann': ann_from_ret(bb),
           'excess_vs_bench': ann_from_ret(rr) - ann_from_ret(bb)}
    if ctrl_r is not None:
        cr = ctrl_r.reindex(rr.index).fillna(0.0)
        mu, t = nw_tstat(rr, cr, lag=CFG['hold'])
        out.update({'diff_vs_ctrl': out['annual_return'] - ann_from_ret(cr),
                    't_nw10_vs_ctrl': t, 'daily_diff_bp': mu * 1e4,
                    'sharpe_diff_vs_ctrl': out['sharpe'] - sharpe_from_ret(cr),
                    'mdd_diff_vs_ctrl': out['max_drawdown'] - mdd_from_nav((1.0 + cr).cumprod())})
    return out


def run_group(spec, raw, f, z_base, z_orth, wf_base, inst, dates, rebal_dates, decision_dates,
              quality, bench_nav, timing_ok, t0):
    wf, wdiag = apply_weight_treatment(wf_base, spec)
    z_for_comp = z_orth if spec['orth'] == 'symmetric_resid' else z_base
    comp = composite_score(z_for_comp, wf)
    u_cache = {}
    sigs = {}
    for d in rebal_dates:
        if not bool(timing_ok.get(d, False)):
            continue
        cand = select_stocks(d, raw, f, z_for_comp, comp, inst, CFG, mode='main',
                             u_cache=u_cache, quality=quality)
        if len(cand) >= CFG['min_stocks']:
            sigs[d] = list(cand.index)
    s = simulate(sigs, raw, dates, CFG)
    print(f'  [{spec["role"]}] {spec["key"]}: {len(sigs)} 期持仓，'
          f'年化 {s["nav"].iloc[-1] ** (242.0 / len(s["daily_ret"])) - 1:.2%}，'
          f'用时 {time.time()-t0:.0f}s', flush=True)
    return {'daily_ret': s['daily_ret'], 'nav': s['nav'], 'turnover': s['turnover'],
            'n_periods': len(sigs), 'weight_diag': {**weight_diag(wf, decision_dates), **wdiag},
            'wf': wf}


def stability_diag(key: str, r: pd.Series, ctrl_r: pd.Series) -> dict:
    """Layer 2 稳定性/一致性诊断指标（全样本逐年、制度块、滚动 3 年）。"""
    out = {}
    years = sorted({d.year for d in r.index})
    yr_diff = []
    for y in years:
        m = (r.index.year == y)
        yr_diff.append((ann_from_ret(r[m]) - ann_from_ret(ctrl_r.reindex(r.index).fillna(0.0)[m]), y))
    out['years_total'] = len(yr_diff)
    out['year_win_vs_ctrl'] = float(np.mean([d > 0 for d, _ in yr_diff]))
    out['year_ex_median'] = float(np.median([d for d, _ in yr_diff]))
    oos = [(d, y) for d, y in yr_diff if y >= 2024]
    out['oos_years'] = len(oos)
    out['oos_year_win_vs_ctrl'] = float(np.mean([d > 0 for d, _ in oos])) if oos else float('nan')
    out['yearly_diff'] = {str(y): d for d, y in yr_diff}

    reg_diffs = []
    for rk, b0, b1 in REGIMES:
        m = (r.index >= pd.Timestamp(b0)) & (r.index <= pd.Timestamp(b1))
        rd = ann_from_ret(r[m]) - ann_from_ret(ctrl_r.reindex(r.index).fillna(0.0)[m])
        out[f'{rk}_diff'] = rd
        reg_diffs.append(rd)
    out['regime_improve_count'] = int(sum(d > 0 for d in reg_diffs))
    out['worst_regime_diff'] = float(min(reg_diffs))
    out['best_regime_diff'] = float(max(reg_diffs))
    for hk, b0, b1 in HALVES:
        m = (r.index >= pd.Timestamp(b0)) & (r.index <= pd.Timestamp(b1))
        out[f'{hk}_diff'] = ann_from_ret(r[m]) - ann_from_ret(ctrl_r.reindex(r.index).fillna(0.0)[m])

    roll = (1.0 + r).rolling(ROLL_WIN).apply(np.prod, raw=True) - 1.0
    roll_c = (1.0 + ctrl_r.reindex(r.index).fillna(0.0)).rolling(ROLL_WIN).apply(np.prod, raw=True) - 1.0
    both = roll.dropna().index.intersection(roll_c.dropna().index)
    rd = (roll.loc[both] - roll_c.loc[both]) if len(both) else pd.Series(dtype=float)
    out['roll3y_win_vs_ctrl'] = float((rd > 0).mean()) if len(rd) else float('nan')
    out['roll3y_median_diff'] = float(rd.median()) if len(rd) else float('nan')
    out['roll3y_min_diff'] = float(rd.min()) if len(rd) else float('nan')
    return out


def gate_check(spec, m_is, m_oos, stab, wdiag, orth_diag, ic_drop, ctrl_turnover, turnover):
    """按预锁定 GATES 逐条判定；返回 (decision, reasons, checklist)。"""
    checks = []

    def add(layer, name, ok, actual, threshold, direction='>=', fmt='{:.4f}', as_pct=False):
        a_str = fmt.format(actual) if isinstance(actual, (int, float)) and np.isfinite(actual) else str(actual)
        t_str = (f'{threshold * 100:+.2f}%' if as_pct else fmt.format(threshold)) if isinstance(threshold, (int, float)) else str(threshold)
        if as_pct and isinstance(actual, (int, float)) and np.isfinite(actual):
            a_str = f'{actual * 100:+.2f}%'
        checks.append({'layer': layer, 'name': name, 'pass': bool(ok),
                       'actual': actual, 'threshold': threshold, 'direction': direction,
                       'threshold_str': t_str, 'actual_str': a_str})

    # Layer 1：独立数据集验证（收益率类差额按百分比展示）
    add('L1', 'IS_年化差 >= -0.5pp', m_is['diff_vs_ctrl'] >= GATES['layer1_is_ann_diff_min'],
        m_is['diff_vs_ctrl'], GATES['layer1_is_ann_diff_min'], as_pct=True)
    add('L1', 'IS_NW10_t >= -1.00', m_is['t_nw10_vs_ctrl'] >= GATES['layer1_is_t_nw10_min'],
        m_is['t_nw10_vs_ctrl'], GATES['layer1_is_t_nw10_min'])
    add('L1', 'OOS_年化增益 >= +1.0pp', m_oos['diff_vs_ctrl'] >= GATES['layer1_oos_ann_diff_min'],
        m_oos['diff_vs_ctrl'], GATES['layer1_oos_ann_diff_min'], as_pct=True)
    add('L1', 'OOS_NW10_t >= 1.96', m_oos['t_nw10_vs_ctrl'] >= GATES['layer1_oos_t_nw10_min'],
        m_oos['t_nw10_vs_ctrl'], GATES['layer1_oos_t_nw10_min'])
    add('L1', 'OOS_夏普不劣化 > -0.02', m_oos['sharpe_diff_vs_ctrl'] >= GATES['layer1_oos_sharpe_diff_min'],
        m_oos['sharpe_diff_vs_ctrl'], GATES['layer1_oos_sharpe_diff_min'])
    add('L1', 'OOS_回撤不劣化 > -2pp', m_oos['mdd_diff_vs_ctrl'] >= GATES['layer1_oos_mdd_diff_min'],
        m_oos['mdd_diff_vs_ctrl'], GATES['layer1_oos_mdd_diff_min'], as_pct=True)
    # Layer 2：稳定性与一致性验证
    add('L2', '全样本年度胜率 >= 60%', stab['year_win_vs_ctrl'] >= GATES['layer2_year_win_min'],
        stab['year_win_vs_ctrl'], GATES['layer2_year_win_min'], fmt='{:.0%}')
    add('L2', 'OOS 年度胜率 >= 67%', stab['oos_year_win_vs_ctrl'] >= GATES['layer2_oos_year_win_min'],
        stab['oos_year_win_vs_ctrl'], GATES['layer2_oos_year_win_min'], fmt='{:.0%}')
    add('L2', '制度块改善数 >= 3/4', stab['regime_improve_count'] >= GATES['layer2_regime_improve_min'],
        stab['regime_improve_count'], GATES['layer2_regime_improve_min'], fmt='{:d}')
    add('L2', '最差制度块 >= -1.0pp', stab['worst_regime_diff'] >= GATES['layer2_worst_regime_diff_min'],
        stab['worst_regime_diff'], GATES['layer2_worst_regime_diff_min'], as_pct=True)
    add('L2', '滚动3年胜率 >= 55%', stab['roll3y_win_vs_ctrl'] >= GATES['layer2_roll3y_win_min'],
        stab['roll3y_win_vs_ctrl'], GATES['layer2_roll3y_win_min'], fmt='{:.0%}')
    add('L2', '滚动3年中位差 > 0', stab['roll3y_median_diff'] > GATES['layer2_roll3y_median_min'],
        stab['roll3y_median_diff'], GATES['layer2_roll3y_median_min'], as_pct=True)
    add('L2', '换手率上升 <= 5pp', (turnover - ctrl_turnover) <= GATES['layer2_turnover_diff_max'],
        turnover - ctrl_turnover, GATES['layer2_turnover_diff_max'], '<=', as_pct=True)
    # 结构诊断：正交化组
    if spec['orth'] == 'symmetric_resid':
        worst_rho = max((v['mean_abs_rho_after'] for v in orth_diag.values()), default=float('nan'))
        add('L2-D', '正交后残差 |ρ| <= 0.15', worst_rho <= GATES['layer2_orth_resid_corr_max'],
            worst_rho, GATES['layer2_orth_resid_corr_max'], '<=')
        add('L2-D', '共线对联合 IC 损失 <= 20%', ic_drop <= GATES['layer2_orth_ic_drop_max'],
            ic_drop, GATES['layer2_orth_ic_drop_max'], '<=', as_pct=True)
    # 结构诊断：维度上限组
    if spec['dim_cap']:
        add('L2-D', '维度上限触发率 >= 5%', wdiag['dim_cap_trigger'] >= GATES['layer2_dim_cap_trigger_min'],
            wdiag['dim_cap_trigger'], GATES['layer2_dim_cap_trigger_min'], fmt='{:.0%}')
        add('L2-D', '处理后维度最大权重 <= 30%', wdiag['dim_max_after'] <= GATES['layer2_dim_weight_mean_max'],
            wdiag['dim_max_after'], GATES['layer2_dim_weight_mean_max'], '<=', fmt='{:.2%}')

    reasons = [f'[{c["layer"]}] {c["name"]}：实际 {c["actual_str"]}，要求 {c["direction"]} {c["threshold_str"]}'
               for c in checks if not c['pass']]
    return ('ADOPT' if not reasons else 'KEEP_BASELINE'), reasons, checks


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    strategy_sha_before = sha256_file(STRATEGY_PY)
    print('1/5 加载数据、计算因子与 IC 表...', flush=True)
    raw = load_panels(start='2012-01-01')
    raw['ma20'] = raw['close'].rolling(20).mean().astype(np.float32)
    raw['ma60'] = raw['close'].rolling(60).mean().astype(np.float32)
    raw['prev_close'] = raw['close'].shift(1)
    raw['hi60'] = raw['high'].rolling(60).max().astype(np.float32)
    raw['v_ma20'] = raw['volume'].replace(0, np.nan).shift(1).rolling(20).mean().astype(np.float32)
    dates = list(raw['close'].index)
    inst = build_inst_info()
    fin = load_financials()
    rebal_dates = rebalance_schedule(dates, START_EVAL, CFG['freq'])
    last = pd.Timestamp(dates[-1])
    decision_dates = sorted(set(list(rebal_dates) + [last]))
    quality = financial_quality_table(fin, decision_dates, FIN_CFG, codes=raw['close'].columns)
    f = compute_factors(raw)
    z_base = {k: cs_rank_z(f[k].loc[decision_dates]) for k in FACTOR_NAMES}
    is_dates = [pd.Timestamp(d) for d in decision_dates if IS_START <= str(d)[:10] <= IS_END]
    ic = factor_ic_table(f, raw, rebal_dates, CFG['hold'])
    wf_base = walk_forward_weights(ic, decision_dates, dates, CFG['hold'], WF_CFG)
    bench_nav, _ = equal_weight_bench(raw, inst, CFG, dates, pool=None)
    timing_ok = timing_signal(CFG['market_timing'], bench_nav, CFG)[0]
    print(f'  {len(dates)} 交易日，{len(rebal_dates)} 调仓日，数据至 {last.date()}，'
          f'IS {len(is_dates)} 决策日，公共计算 {time.time()-t0:.1f}s', flush=True)

    # 开发集识别共线对与二选一目标（严格不使用 OOS 数据）
    pairs, cm = detect_collinear_pairs(z_base, is_dates)
    print('2/5 IS 期共线对识别：', [(a, b, round(r, 3)) for a, b, r in pairs], flush=True)
    ic_is = ic.reindex([d for d in ic.index if IS_START <= str(d)[:10] <= IS_END])
    drop_factor = None
    if pairs:
        a, b, _ = pairs[0]
        ic_a, ic_b = float(ic_is[a].abs().mean()), float(ic_is[b].abs().mean())
        drop_factor = a if ic_a <= ic_b else b
        print(f'  二选一目标：{drop_factor}（IS 平均 |IC|：{a}={ic_a:.4f}, {b}={ic_b:.4f}）', flush=True)
    z_orth, orth_diag = orthogonalize_z(z_base, pairs)
    joint_ic = joint_ic_check(raw, z_base, z_orth, pairs, is_dates)
    ic_drop = joint_ic['drop']
    print(f'  正交化联合 IC 保留：{joint_ic["before"]:.4f} → {joint_ic["after"]:.4f} '
          f'（损失 {ic_drop:.2%}）', flush=True)

    specs = build_groups(pairs, drop_factor)
    print(f'3/5 运行 {len(specs)} 组对照实验（1 对照组 / {len(specs)-1} 实验组）...', flush=True)
    results = {}
    for spec in specs:
        results[spec['key']] = run_group(
            spec, raw, f, z_base, z_orth, wf_base, inst, dates, rebal_dates, decision_dates,
            quality, bench_nav, timing_ok, t0)

    print('4/5 计算双层验证指标与门控判定...', flush=True)
    ctrl_r = results['CTRL']['daily_ret']
    ctrl_full = performance(results['CTRL']['nav'], ctrl_r, 'CTRL')
    metrics, diag_rows, decisions = [], [], []
    for spec in specs:
        k = spec['key']
        r = results[k]['daily_ret']
        p = performance(results[k]['nav'], r, k)
        stab = stability_diag(k, r, ctrl_r)
        m_full = window_metrics(r, bench_nav, ctrl_r if k != 'CTRL' else None,
                                str(dates[0].date()), str(last.date()), 'FULL')
        m_is = window_metrics(r, bench_nav, ctrl_r if k != 'CTRL' else None, IS_START, IS_END, 'IS')
        m_oos = window_metrics(r, bench_nav, ctrl_r if k != 'CTRL' else None,
                               OOS_START, str(last.date()), 'OOS')
        for wm in (m_full, m_is, m_oos):
            wm.update({'group': k, 'role': spec['role'],
                       'turnover': results[k]['turnover'], 'n_periods': results[k]['n_periods']})
            metrics.append(wm)
        for rk, b0, b1 in REGIMES + HALVES:
            wm = window_metrics(r, bench_nav, ctrl_r if k != 'CTRL' else None, b0, b1, rk)
            wm.update({'group': k, 'role': spec['role'], 'turnover': results[k]['turnover'],
                       'n_periods': results[k]['n_periods']})
            metrics.append(wm)
        wdiag = dict(results[k]['weight_diag'])
        dim_after = wdiag.pop('dim_weights_after', None)
        drow = {'group': k, 'role': spec['role'], 'turnover': results[k]['turnover'], **stab, **wdiag}
        if dim_after:
            for dk, dv in dim_after.items():
                drow['dimw_' + dk] = dv
        diag_rows.append(drow)
        if k == 'CTRL':
            decisions.append({'group': k, 'role': '对照组', 'decision': 'BASELINE',
                              'reasons': [], 'checks': [], 'adopted': False})
            continue
        decision, reasons, checks = gate_check(
            spec, m_is, m_oos, stab, results[k]['weight_diag'], orth_diag, ic_drop,
            results['CTRL']['turnover'], results[k]['turnover'])
        decisions.append({'group': k, 'role': '实验组', 'decision': decision,
                          'reasons': reasons, 'checks': checks, 'adopted': decision == 'ADOPT'})
        print(f'  [{k}] {decision}：IS {m_is["diff_vs_ctrl"]:+.2%} / OOS {m_oos["diff_vs_ctrl"]:+.2%} '
              f'(t={m_oos["t_nw10_vs_ctrl"]:+.2f})，未通过 {len(reasons)} 项', flush=True)

    metrics_df = pd.DataFrame(metrics)
    diag_df = pd.DataFrame(diag_rows)
    metrics_df.to_csv(os.path.join(OUT_DIR, 'metrics.csv'), index=False, float_format='%.6f')
    diag_df.to_csv(os.path.join(OUT_DIR, 'diagnostics.csv'), index=False, float_format='%.6f')
    pd.DataFrame(specs).to_csv(os.path.join(OUT_DIR, 'groups.csv'), index=False)
    daily = pd.DataFrame({k: v['daily_ret'] for k, v in results.items()})
    daily['bench'] = bench_nav.pct_change().reindex(daily.index).fillna(0.0)
    daily.to_csv(os.path.join(OUT_DIR, 'daily_returns.csv'), float_format='%.8f')
    nav = pd.DataFrame({k: (1.0 + v['daily_ret']).cumprod() for k, v in results.items()})
    nav['bench'] = bench_nav
    nav.to_csv(os.path.join(OUT_DIR, 'nav.csv'), float_format='%.6f')

    adopted = [d['group'] for d in decisions if d['adopted']]
    params = {
        'git_head': git_head(), 'strategy_sha256_before': strategy_sha_before,
        'data_range': [str(dates[0].date()), str(last.date())],
        'n_dates': len(dates), 'n_rebalance': len(rebal_dates),
        'is_window': [IS_START, IS_END], 'oos_window': [OOS_START, str(last.date())],
        'regimes': [{'key': k, 'start': a, 'end': b} for k, a, b in REGIMES],
        'baseline': {'strategy': '主策略 V3.2', 'factors': FACTOR_NAMES,
                     'dimensions': list(SCORE_DIMENSIONS), 'wf': WF_CFG,
                     'core_cfg': {k: CFG[k] for k in ('freq', 'hold', 'max_stocks', 'min_stocks',
                                                      'market_timing', 'timing_drop_threshold')},
                     'financial_filter': FIN_CFG},
        'corr_threshold': CORR_THRESHOLD, 'collinear_pairs': [
            {'a': a, 'b': b, 'is_mean_corr': r} for a, b, r in pairs],
        'is_mean_corr_matrix': cm.round(4).to_dict(),
        'drop_factor': drop_factor, 'dim_cap': DIM_CAP,
        'orth_diag': orth_diag, 'orth_joint_ic': joint_ic, 'orth_ic_drop': ic_drop,
        'gates': GATES, 'groups': specs,
        'nw_lag': CFG['hold'], 'roll_window_days': ROLL_WIN,
    }
    with open(os.path.join(OUT_DIR, 'params.json'), 'w', encoding='utf-8') as fp:
        json.dump(params, fp, ensure_ascii=False, indent=2, default=str)

    decision = {
        'final_decision': 'ADOPT' if adopted else 'KEEP_BASELINE',
        'adopted_groups': adopted,
        'strategy_unchanged': strategy_sha_before == sha256_file(STRATEGY_PY),
        'strategy_sha256': strategy_sha_before,
        'groups': decisions,
        'summary': ('通过双层验证的实验组：' + ', '.join(adopted) if adopted else
                    '全部实验组未通过预设双层验证标准，主策略 V3.2 保持不变。'),
    }
    with open(os.path.join(OUT_DIR, 'decision.json'), 'w', encoding='utf-8') as fp:
        json.dump(decision, fp, ensure_ascii=False, indent=2, default=str)

    patch = {
        'status': 'READY_TO_ADOPT' if adopted else 'NO_CHANGE',
        'target_file': 'src/strategy.py',
        'adopted_groups': adopted,
        'notes': ('请先按采纳组做逐位回归与云端全流程验证后再提交；'
                  '本实验脚本不自动修改主策略逻辑。') if adopted else
                 '门控未通过，不生成任何主策略修改补丁；保持现行 V3.2。',
        'gates': GATES,
    }
    with open(os.path.join(OUT_DIR, 'adopt_patch.json'), 'w', encoding='utf-8') as fp:
        json.dump(patch, fp, ensure_ascii=False, indent=2, default=str)

    summary = {'params': params, 'decision': decision,
               'ctrl_full_performance': ctrl_full,
               'metrics': metrics, 'diagnostics': diag_rows}
    with open(os.path.join(OUT_DIR, 'summary.json'), 'w', encoding='utf-8') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2, default=str)

    # 可选 --apply：仅在通过门控时写入采纳记录（不改动 src/strategy.py 核心逻辑）
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='门控通过后生成采纳确认文件（默认不启用）')
    args = ap.parse_args()
    if args.apply:
        if adopted:
            with open(os.path.join(OUT_DIR, 'ADOPT_CONFIRMED.txt'), 'w', encoding='utf-8') as fp:
                fp.write('GATE PASSED: ' + ', '.join(adopted) + '\n')
            print('门控通过，已生成 ADOPT_CONFIRMED.txt；主策略落地仍需受控回归。', flush=True)
        else:
            print('门控未通过，--apply 不执行任何采纳动作；主策略保持不变。', flush=True)

    print(f'5/5 完成，总用时 {time.time()-t0:.1f}s；最终判定：{decision["final_decision"]}；'
          f'主策略文件未改动：{decision["strategy_unchanged"]}', flush=True)


if __name__ == '__main__':
    main()
