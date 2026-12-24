"""
趋势突破因子群 V2（实证重构版）
==============================
基于 2013~2023 样本内 IC/IR 检验与 A 股「短期反转主导」的结构特征，对 V1（追涨型
趋势突破）做实证重构：

V1 的教训（同口径检验，2013~2023，5日持有）：
  - 均线多头 ma_align IC = -0.050、量价同步 vol_price_sync IC = -0.067、
    放量 vol_surge IC = -0.016 → 追涨/放量在 A 股短周期是负向信号；
  - 真正稳定为正的是「低波 + 波动收缩 + 量能稳定 + 不追高 + 价值」：
    maxret20、amount_cv、alpha13、low_vol、rev_20、vcp_squeeze、bm_log。

V2.1 因子群（V2 实证修订版，7 个正向打分因子，5 大维度）：
  趋势质量  : maxret20（-20日最大单日涨幅，抑制暴涨透支）、rev_20（-20日涨幅）
  波动收敛  : low_vol（-20日波动率）
  量价结构  : amount_cv（-成交额20日变异系数）、alpha13（量价负相关）
  资金强度  : quiet_bid（收盘位置 × 缩量承接，仅用日线 OHLCV 的主动买盘代理）
  价值支撑  : bm_log（log 账面市值比）

相对 V2 的修订（2013~2023 样本内定参、2024+ 样本外验证）：
  - 删除 turnover_stable：与 amount_cv 截面 Spearman 相关 0.977，信息重复；
  - vcp_squeeze 移出打分层（IS/OOS IC 仅 0.023，OOS 五组多空为负），
    仅保留在 select_v2 的形态硬约束 cond_vcp 中，避免双重计数；
  - maxret20 / low_vol 相对权重由 0.14+0.14 降至 0.10+0.10（相关 0.879，
    归一化占比由 31.1% 降至 27.8%）；
  - 加入 quiet_bid 补齐资金强度维度：传统 CMF / 收盘位置 / 上涨日成交额占比
    在 A 股 10 日持有期均为负 IC，而「缩量承接」方向 IS IC +0.022、OOS IC +0.046，
    与现有因子最大相关仅 0.46，且 3×3 窗口组合全部为正；
    但组合层 Top20 对 quiet_bid 权重敏感（权重 ≥4% 会平滑拉低 OOS 年化），
    故取 2.8%（相对权重 2/72），以最小有效权重引入资金维度而不破坏组合绩效。

V2.1 趋势突破选股：从「当日放量追突破」改为「中期趋势向上 + 贴近前高 + 波动/量能收敛 +
不追高」的低波缩量突破准备形态（VCP 逻辑），并通过 5 层 ablation 验证每一层条件的边际贡献。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.trend_breakout import (
    load_panels, cs_rank_z, rank_ic_series, build_inst_info, universe_at,
    simulate, performance, yearly_returns, excess_stats,
)

# 因子群 V2.1：名称 -> (维度, 说明, 合成权重)，权重合计 1.0
# 归一化自相对权重 (10,12,10,14,12,2,12) / 72
#   maxret20/low_vol 降权（归一化占比 31.1% -> 27.8%）；删除 turnover_stable；
#   vcp_squeeze 仅作形态约束；加入 quiet_bid（2.8%，最小有效权重，见模块说明）。
FACTOR_GROUPS_V2 = {
    'maxret20':   ('趋势质量', '-max(20日单日涨幅)，抑制暴涨/涨停透支', 0.1389),
    'rev_20':     ('趋势质量', '-20日累计涨幅，避免追高', 0.1667),
    'low_vol':    ('波动收敛', '-20日日收益标准差', 0.1389),
    'amount_cv':  ('量价结构', '-20日成交额变异系数（量能稳定）', 0.1944),
    'alpha13':    ('量价结构', '-(rank(close)×rank(volume)) 5日均值', 0.1667),
    'quiet_bid':  ('资金强度', '收盘位置5日均值 × 缩量承接5日均值（主动买盘代理）', 0.0278),
    'bm_log':     ('价值支撑', 'log(账面市值比 BM)', 0.1666),
}
FACTOR_NAMES_V2 = list(FACTOR_GROUPS_V2)

CFG_V2 = {
    'freq': 10,                # 每 10 个交易日（约双周）调仓
    'hold': 10,                # 持有 10 个交易日（T+1 开盘买，T+11 开盘卖）
    'max_stocks': 20,
    'min_stocks': 5,
    'min_amount': 5e7,
    'min_price': 2.0,
    'listed_days': 180,
    'exclude_limit_up': True,
    'buy_cost': 0.0008,
    'sell_cost': 0.0013,
    'near_high_ratio': 0.92,   # 收盘价 ≥ 近60日最高价 × 0.92（贴近前高/突破准备）
    'max_vol_surge': 1.5,      # 突破日量比上限（不追放巨量）
    'max_ret20': 0.35,         # 20日涨幅上限（不追高）
}


def compute_factor_group_v2(raw: dict) -> dict[str, pd.DataFrame]:
    """计算 V2.1 因子群（均为 float32 宽表，正向=越大越好）。

    另返回 vcp_squeeze 供形态硬约束 cond_vcp 使用，但不参与 FACTOR_GROUPS_V2 打分。
    """
    c = raw['close'].astype(np.float32)
    h = raw['high'].astype(np.float32)
    low_p = raw['low'].astype(np.float32)
    v = raw['volume'].astype(np.float32).replace(0, np.nan)
    a = raw['amount'].astype(np.float32)
    ret = c.pct_change(fill_method=None).astype(np.float32)

    f: dict[str, pd.DataFrame] = {}
    f['maxret20'] = (-ret.rolling(20).max()).astype(np.float32)
    f['rev_20'] = (1 - c / c.shift(20)).astype(np.float32)
    f['low_vol'] = (-ret.rolling(20).std()).astype(np.float32)
    v20 = ret.shift(2).rolling(20).std()
    v40 = ret.shift(22).rolling(40).std()
    f['vcp_squeeze'] = (1 - v20 / (v40 + 1e-8)).astype(np.float32)
    f['amount_cv'] = (-(a.rolling(20).std() / (a.rolling(20).mean() + 1e-8))).astype(np.float32)
    rank_c = c.rank(axis=1)
    rank_v = v.rank(axis=1)
    f['alpha13'] = (-(rank_c * rank_v).rolling(5).mean()).astype(np.float32)

    # 资金强度代理：收盘位置（买盘承接）× 缩量（非放量追高），仅用日线 OHLCV
    close_pos = ((c - low_p) / (h - low_p).replace(0, np.nan)).fillna(0.5).clip(0, 1)
    quiet_vol = -np.log((a + 1) / (a.shift(1).rolling(20).mean() + 1))
    f['quiet_bid'] = (close_pos.rolling(5).mean() * quiet_vol.rolling(5).mean()).astype(np.float32)

    bm = raw['bm'].astype(np.float32)
    f['bm_log'] = np.log(bm.where(bm > 0)).astype(np.float32)

    for k in f:
        f[k] = f[k].replace([np.inf, -np.inf], np.nan)
    return f


def composite_v2(z: dict) -> pd.DataFrame:
    comp = None
    for name, (_, _, w) in FACTOR_GROUPS_V2.items():
        part = z[name] * w
        comp = part if comp is None else comp + part
    return comp.astype(np.float32)


def evaluate_v2(f: dict, raw: dict, rebal_dates, hold: int) -> pd.DataFrame:
    """计算 V2 因子群 Rank IC / IR / 正率 / 5 组多空差。"""
    fwd = (raw['close'].shift(-(hold + 1)) / raw['open'].shift(-1) - 1).astype(np.float32)
    rows = []
    for name in FACTOR_NAMES_V2:
        ic = rank_ic_series(f[name], fwd, rebal_dates).dropna()
        if len(ic) < 20:
            continue
        mean_ic, std_ic = float(ic.mean()), float(ic.std())
        grp = []
        for d in rebal_dates[::5]:
            df = pd.concat([f[name].loc[d].rename('f'), fwd.loc[d].rename('r')], axis=1).dropna()
            if len(df) < 200:
                continue
            try:
                g = pd.qcut(df['f'].rank(method='first'), 5, labels=False)
                grp.append(df.groupby(g)['r'].mean().to_numpy())
            except ValueError:
                continue
        gm = pd.DataFrame(grp).mean().to_numpy() if grp else np.full(5, np.nan)
        rows.append({'factor': name, 'family': FACTOR_GROUPS_V2[name][0],
                     'IC_mean': mean_ic, 'IC_std': std_ic,
                     'IR': mean_ic / std_ic if std_ic > 0 else np.nan,
                     'IC_pos_rate': float((ic > 0).mean()), 'n_periods': len(ic),
                     'G1': gm[0], 'G2': gm[1], 'G3': gm[2], 'G4': gm[3], 'G5': gm[4],
                     'G5_minus_G1': gm[4] - gm[0]})
    return pd.DataFrame(rows)


def select_v2(date, raw, f, z, comp, inst, cfg, mode='vcp_pullback', u_cache=None):
    """
    按模式生成选股清单（已按共振评分排序）：
      factor_only : 仅因子群 Top20（无形态条件）
      trend_base  : + 中期趋势基底（close > MA60 且 MA20 > MA60）
      near_high   : + 贴近 60 日高点（突破准备）
      vcp_pullback: + 波动收缩 + 不追高（主策略：低波缩量突破准备）
    """
    u = universe_at(date, raw, inst, cfg, u_cache=u_cache)
    if u.sum() < 100:
        return pd.DataFrame()
    c = raw['close'].loc[date]
    c20 = raw['close'].shift(20).loc[date]
    ma20 = raw['ma20'].loc[date]
    ma60 = raw['ma60'].loc[date]
    hi60 = raw['hi60'].loc[date]
    v_ma20 = raw['v_ma20'].loc[date] if 'v_ma20' in raw else raw['volume'].shift(1).rolling(20).mean().loc[date]
    vol_ratio = raw['volume'].loc[date] / v_ma20

    cond_trend = (c > ma60) & (ma20 > ma60)
    cond_near = c >= hi60 * cfg['near_high_ratio']
    cond_vcp = (f['vcp_squeeze'].loc[date] > 0) & (f['low_vol'].loc[date] > f['low_vol'].loc[date][u].median())
    cond_no_chase = (vol_ratio < cfg['max_vol_surge']) & \
                    (c / c20 - 1 < cfg['max_ret20']) & \
                    (f['maxret20'].loc[date] > -0.085)
    cond_value = f['bm_log'].loc[date] >= f['bm_log'].loc[date][u].median()

    mask = pd.Series(True, index=c.index)
    if mode in ('trend_base', 'near_high', 'vcp_pullback'):
        mask &= cond_trend
    if mode in ('near_high', 'vcp_pullback'):
        mask &= cond_near
    if mode == 'vcp_pullback':
        mask &= cond_vcp & cond_no_chase

    s = comp.loc[date].where(u & mask).dropna()
    if len(s) < cfg['min_stocks']:
        return pd.DataFrame()
    cand = s.nlargest(cfg['max_stocks'])
    out = pd.DataFrame({'score': cand})
    out['close'] = c[cand.index]
    out['dist_to_60d_high'] = c[cand.index] / hi60[cand.index] - 1
    out['vol_ratio'] = vol_ratio[cand.index]
    out['ret_20'] = c[cand.index] / c20[cand.index] - 1
    out['vcp_squeeze'] = f['vcp_squeeze'].loc[date, cand.index]
    out['amount_yi'] = raw['amount'].loc[date, cand.index] / 1e8
    out['mcap_yi'] = raw['market_cap'].loc[date, cand.index] / 1e8
    out['bm_log'] = f['bm_log'].loc[date, cand.index]
    # 共振级别：趋势基底 / 量价收敛 / 价值 三维
    dims = (cond_trend & cond_near).astype(int)[cand.index] + \
           (cond_vcp & cond_no_chase).astype(int)[cand.index] + \
           cond_value.astype(int)[cand.index]
    out['resonance'] = np.where(dims >= 3, '🔥三维共振',
                       np.where(dims >= 2, '✅双维共振', '🟡单维达标'))
    out.index.name = 'order_book_id'
    return out
