"""
趋势突破因子群与多条件共振选股（V2）
====================================
在 DuckDB 全量 A 股行情基础上重构因子群，并构建「趋势 + 突破 + 量能 + 波动收敛 + 估值」
多维共振选股规则，提供严格的样本内 / 样本外验证回测。

因子群（4 大维度，共 10 个候选因子，全部为正向=越大越好）：
  趋势强度  : trend_mom（跳过近5日的60日动量）、ma_align（MA5/20/60 多头排列）、
              trend_eff（Kaufman 趋势效率）
  突破结构  : breakout_20（收盘相对前20日高点突破幅度）、breakout_60（60日突破）、
              vcp_squeeze（突破前波动收缩度，1 - σ20/σ40）
  量价确认  : vol_surge（量比 log）、vol_price_sync（20日量价同向共振）
  风险价值  : low_vol（低波动）、bm_log（账面市值比）

交易与回测口径（杜绝前视偏差）：
  - T 日收盘用 T 日及之前数据计算因子与信号；T+1 日开盘成交；持有 hold 个交易日；
  - 买入成本 = 佣金 0.03% + 滑点 0.05%；卖出成本 = 佣金 0.03% + 印花税 0.05% + 滑点 0.05%；
  - 股票池：沪深 A 股、非 ST/退市、上市满 180 天、当日成交额 ≥ 5000 万、收盘价 ≥ 2 元、
    非停牌、非一字/涨幅触板不可买入；
  - 分 2013-01-01 ~ 2023-12-31（样本内）与 2024-01-01 ~ 最新（样本外）验证。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

try:
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore

START_EVAL = '2013-01-01'
IS_END = '2023-12-31'
OOS_START = '2024-01-01'

SHANGHAI_SZHEX_PREFIX = ('000', '001', '002', '003', '300', '301',
                         '600', '601', '603', '605', '688', '689')

# 因子群定义：name -> (维度, 说明, 合成权重)
FACTOR_GROUPS = {
    'trend_mom':     ('趋势强度', 'close[t-5]/close[t-60]-1，跳过近5日短期反转', 0.14),
    'ma_align':      ('趋势强度', '0.5*[(MA5-MA20)/MA20 + (MA20-MA60)/MA60]', 0.14),
    'trend_eff':     ('趋势强度', 'Kaufman 趋势效率：|20日涨跌| / Σ|日收益|', 0.10),
    'breakout_20':   ('突破结构', 'close / 前20日最高价 - 1（不含当日）', 0.16),
    'breakout_60':   ('突破结构', 'close / 前60日最高价 - 1（不含当日）', 0.06),
    'vcp_squeeze':   ('突破结构', '1 - 近20日波动/前40日波动（突破前波动收缩）', 0.08),
    'vol_surge':     ('量价确认', 'log(当日量 / 前20日均量)', 0.12),
    'vol_price_sync':('量价确认', '20日 rolling mean(日收益 × 对数量变)', 0.08),
    'low_vol':       ('风险价值', '-20日日收益标准差', 0.06),
    'bm_log':        ('风险价值', 'log(账面市值比 BM)', 0.06),
}
FACTOR_NAMES = list(FACTOR_GROUPS)

# 策略默认参数（样本内确定，样本外不调参）
DEFAULT_CFG = {
    'freq': 5,                 # 每 5 个交易日调仓一次
    'hold': 5,                 # 持有 5 个交易日（T+1 开盘买，T+1+hold 开盘卖）
    'max_stocks': 20,          # 最多持有 20 只
    'min_stocks': 5,           # 核心候选不足 5 只则空仓
    'min_amount': 5e7,         # 成交额门槛 5000 万
    'min_price': 2.0,          # 剔除低价股
    'listed_days': 180,        # 上市满 180 天
    'vol_ratio_min': 1.5,      # 量比门槛
    'breakout_min': 0.0,       # 收盘突破前 20 日高点
    'eff_min': 0.35,           # 趋势效率下限（剔除无序震荡）
    'exclude_limit_up': True,  # 剔除当日触板买不进的股票
    'buy_cost': 0.0008,        # 佣金 0.03% + 滑点 0.05%
    'sell_cost': 0.0013,       # 佣金 0.03% + 印花税 0.05% + 滑点 0.05%
}


def load_panels(start='2012-01-01', end=None, db_path=None):
    """从 DuckDB 读取宽表面板（含前复权换算）。"""
    store = DataStore(db_path or DB_PATH)
    try:
        return store.load_raw_panels(start=start, end=end)
    finally:
        store.close()


def compute_factor_group(raw: dict) -> dict[str, pd.DataFrame]:
    """计算重构后的 10 个因子（均为 float32 宽表，正向=越大越好）。"""
    close = raw['close'].astype(np.float32)
    high = raw['high'].astype(np.float32)
    volume = raw['volume'].astype(np.float32).replace(0, np.nan)
    amount = raw['amount'].astype(np.float32)
    bm = raw['bm'].astype(np.float32)

    ret = close.pct_change(fill_method=None).astype(np.float32)
    ma5 = close.rolling(5).mean()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()

    f: dict[str, pd.DataFrame] = {}
    f['trend_mom'] = (close.shift(5) / close.shift(60) - 1).astype(np.float32)
    f['ma_align'] = (0.5 * ((ma5 - ma20) / ma20 + (ma20 - ma60) / ma60)).astype(np.float32)
    f['trend_eff'] = ((close / close.shift(20) - 1).abs() /
                      (ret.abs().rolling(20).sum() + 1e-8)).astype(np.float32)

    # 突破基准严格排除当日，避免同日 high 造成的自我突破
    f['breakout_20'] = (close / high.shift(1).rolling(20).max() - 1).astype(np.float32)
    f['breakout_60'] = (close / high.shift(1).rolling(60).max() - 1).astype(np.float32)

    # 波动收缩：突破日前 2 天起的近 20 日波动 vs 其前 40 日波动
    v20 = ret.shift(2).rolling(20).std()
    v40 = ret.shift(22).rolling(40).std()
    f['vcp_squeeze'] = (1 - v20 / (v40 + 1e-8)).astype(np.float32)

    f['vol_surge'] = np.log(volume / volume.shift(1).rolling(20).mean()).astype(np.float32)
    vchg = np.log(volume / volume.shift(1))
    f['vol_price_sync'] = (ret * vchg).rolling(20).mean().astype(np.float32)
    f['low_vol'] = (-ret.rolling(20).std()).astype(np.float32)
    f['bm_log'] = np.log(bm.where(bm > 0)).astype(np.float32)

    for k in f:
        f[k] = f[k].replace([np.inf, -np.inf], np.nan)
    return f


def cs_rank_z(df: pd.DataFrame) -> pd.DataFrame:
    """截面百分位排名并缩放到单位标准差（稳健、无极值依赖）。"""
    r = df.rank(axis=1, pct=True)
    return ((r - 0.5) * 3.4641).astype(np.float32)


def forward_return(open_px: pd.DataFrame, close_px: pd.DataFrame, hold: int) -> pd.DataFrame:
    """T 日信号对应的前向收益：T+1 开盘买入 → T+1+hold 收盘卖出。"""
    return (close_px.shift(-(hold + 1)) / open_px.shift(-1) - 1).astype(np.float32)


def rank_ic_series(factor: pd.DataFrame, fwd_ret: pd.DataFrame, dates) -> pd.Series:
    """向量化截面 Spearman Rank IC（跳过有效样本 < 100 的截面）。"""
    fr = factor.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    rr = fwd_ret.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    mask = np.isfinite(fr) & np.isfinite(rr)
    cnt = mask.sum(axis=1)
    a = np.where(mask, fr, 0.0)
    b = np.where(mask, rr, 0.0)
    denom_cnt = np.maximum(cnt, 1)[:, None]
    # 仅对有效样本中心化，缺失位置在中心化后重新置 0（否则缺失位的 -mean 会污染相关性）
    a = np.where(mask, a - a.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    b = np.where(mask, b - b.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    num = (a * b).sum(axis=1)
    den = np.sqrt((a * a).sum(axis=1) * (b * b).sum(axis=1))
    ic = np.divide(num, den, out=np.full(len(dates), np.nan), where=(den > 0) & (cnt >= 100))
    return pd.Series(ic, index=pd.DatetimeIndex(dates))


def evaluate_factors(raw_factors: dict, raw: dict, rebal_dates, hold: int = 5) -> pd.DataFrame:
    """计算各候选因子的 IC 均值 / 标准差 / IR / 正率 / 分 5 组单调性。"""
    fwd = forward_return(raw['open'], raw['close'], hold)
    rows = []
    for name in FACTOR_NAMES:
        ic = rank_ic_series(raw_factors[name], fwd, rebal_dates).dropna()
        if len(ic) < 20:
            continue
        mean_ic, std_ic = float(ic.mean()), float(ic.std())
        ir = mean_ic / std_ic if std_ic > 0 else np.nan
        # 分 5 组平均前向收益（简单单调性检验）
        grp_means = []
        for d in rebal_dates[::5]:  # 抽样以加速
            fs = raw_factors[name].loc[d]
            rs = fwd.loc[d]
            df = pd.concat([fs.rename('f'), rs.rename('r')], axis=1).dropna()
            if len(df) < 200:
                continue
            try:
                g = pd.qcut(df['f'].rank(method='first'), 5, labels=False)
                grp_means.append(df.groupby(g)['r'].mean().to_numpy())
            except ValueError:
                continue
        gm = pd.DataFrame(grp_means).mean().to_numpy() if grp_means else np.full(5, np.nan)
        rows.append({
            'factor': name, 'family': FACTOR_GROUPS[name][0],
            'IC_mean': mean_ic, 'IC_std': std_ic, 'IR': ir,
            'IC_pos_rate': float((ic > 0).mean()), 'n_periods': len(ic),
            'G1': gm[0], 'G2': gm[1], 'G3': gm[2], 'G4': gm[3], 'G5': gm[4],
            'G5_minus_G1': gm[4] - gm[0],
        })
    return pd.DataFrame(rows)


def build_inst_info(db_path=None) -> pd.DataFrame:
    """读取 instruments 并标记 ST / 退市 / 沪深 A 股。"""
    store = DataStore(db_path or DB_PATH)
    try:
        inst = store.load_instruments()
    finally:
        store.close()
    inst = inst.copy()
    inst['listed_date'] = pd.to_datetime(inst['listed_date'])
    inst['delisted_date'] = pd.to_datetime(inst['delisted_date'])
    name = inst['code_name'].fillna('').astype(str)
    inst['is_st'] = name.str.contains('ST|退', case=False, regex=True)
    inst['is_hs_a'] = inst['order_book_id'].astype(str).str.startswith(SHANGHAI_SZHEX_PREFIX)
    return inst.set_index('order_book_id')


def universe_at(date, raw: dict, inst: pd.DataFrame, cfg: dict, u_cache: dict | None = None) -> pd.Series:
    """返回 T 日可交易股票池的布尔 Series（index=all codes）。"""
    ts = pd.Timestamp(date)
    if u_cache is not None and ts in u_cache:
        return u_cache[ts]
    codes = raw['close'].columns
    ld = inst['listed_date'].reindex(codes)
    dd = inst['delisted_date'].reindex(codes)
    ok = (inst['is_hs_a'].reindex(codes).fillna(False) &
          ~inst['is_st'].reindex(codes).fillna(True) &
          (ld.notna()) & ((ts - ld) > pd.Timedelta(days=cfg['listed_days'])) &
          (dd.isna() | (dd > ts)))
    c = raw['close'].loc[ts]
    a = raw['amount'].loc[ts]
    v = raw['volume'].loc[ts]
    ok &= c.notna() & a.notna() & v.notna() & (v > 0) & (a >= cfg['min_amount']) & (c >= cfg['min_price'])
    if cfg.get('exclude_limit_up', True):
        prev_c = (raw['prev_close'] if 'prev_close' in raw else raw['close'].shift(1)).loc[ts]
        ret = c / prev_c - 1
        hi = raw['high'].loc[ts]
        lim = np.where(codes.str.startswith(('300', '301', '688', '689')), 0.195, 0.095)
        limit_up = (ret >= lim) & (c >= hi * 0.999)
        ok &= ~limit_up
    if u_cache is not None:
        u_cache[ts] = ok
    return ok


def composite_score(raw_factors: dict, z_factors: dict) -> pd.DataFrame:
    """按维度权重合成因子群得分（截面 rank-z 加权）。"""
    score = None
    for name, (_, _, w) in FACTOR_GROUPS.items():
        part = z_factors[name] * w
        score = part if score is None else score + part
    return score.astype(np.float32)


def _dim_flags(date, raw, f, z, universe, cfg):
    """计算 T 日各条件维度的达标布尔矩阵（仅对 universe 内股票有效）。"""
    c = raw['close'].loc[date]
    ma20 = (raw['ma20'] if 'ma20' in raw else raw['close'].rolling(20).mean()).loc[date]
    ma60 = (raw['ma60'] if 'ma60' in raw else raw['close'].rolling(60).mean()).loc[date]
    f20 = f['breakout_20'].loc[date]
    eff = f['trend_eff'].loc[date]
    vs = f['vol_surge'].loc[date]
    vp = f['vol_price_sync'].loc[date]
    bm = f['bm_log'].loc[date]
    vcp = f['vcp_squeeze'].loc[date]
    amt = raw['amount'].loc[date]
    mcap = raw['market_cap'].loc[date]
    bm_med = bm[universe].median()

    cond = {
        '趋势': ((f['ma_align'].loc[date] > 0) & (c > ma60) & (f['trend_mom'].loc[date] > 0)),
        '突破': ((f20 > cfg['breakout_min']) & (eff > cfg['eff_min'])),
        '量能': (vs > np.log(cfg['vol_ratio_min'])),
        'VCP': (vcp > 0),
        '量价': (vp > 0),
        '价值': (bm >= bm_med),
        '流动性': (amt >= 1e8),
    }
    # 各维度连续得分（0~1 分位，用于区分同达标股票的强弱）
    pct = {
        '趋势': z['ma_align'].loc[date].rank(pct=True),
        '突破': z['breakout_20'].loc[date].rank(pct=True),
        '量能': z['vol_surge'].loc[date].rank(pct=True),
        'VCP': z['vcp_squeeze'].loc[date].rank(pct=True),
        '量价': z['vol_price_sync'].loc[date].rank(pct=True),
        '价值': z['bm_log'].loc[date].rank(pct=True),
    }
    return cond, pct, mcap, amt


def resonance_score(cond, pct, mcap, amt, universe) -> pd.DataFrame:
    """
    多条件共振评分（满分 100，权重透明）：
      条件达标得分 60%: 趋势 25 + 突破 20 + 量能 15（各按 50% 达标 + 50% 截面分位）
      共振加分 25%    : 趋势+突破+量能三重共振 +15，叠加 VCP +5，叠加价值/量价 +5
      流动性 10%      : 当日成交额截面分位
      市值适配 5%     : 100~500 亿得满分（规避微盘与超大盘）
    """
    idx = mcap.index
    cond_score = 25 * (0.5 * cond['趋势'].astype(float) + 0.5 * pct['趋势'].fillna(0)) + \
                 20 * (0.5 * cond['突破'].astype(float) + 0.5 * pct['突破'].fillna(0)) + \
                 15 * (0.5 * cond['量能'].astype(float) + 0.5 * pct['量能'].fillna(0))
    core = cond['趋势'] & cond['突破'] & cond['量能']
    bonus = 15 * core.astype(float) + \
            5 * (core & cond['VCP']).astype(float) + \
            5 * (core & (cond['价值'] | cond['量价'])).astype(float)
    liq = 10 * amt.rank(pct=True)
    mv_yi = mcap / 1e8
    mv_score = pd.Series(np.where((mv_yi >= 100) & (mv_yi <= 500), 5.0,
                                  np.where((mv_yi >= 50) & (mv_yi <= 1000), 3.0, 1.0)), index=idx)
    total = (cond_score + bonus + liq + mv_score).where(universe)

    # 共振级别（技术=趋势/突破，量能资金=量能/量价，基本面=价值/流动性）
    tech = cond['趋势'] & cond['突破']
    flow = cond['量能'] & cond['量价']
    val = cond['价值'] & cond['流动性']
    dims = tech.astype(int) + flow.astype(int) + val.astype(int)
    level = pd.Series('🟡单维达标', index=idx)
    level[tech & (cond['量价'] == False)] = '⚠️条件冲突'
    level[dims >= 2] = '✅双维共振'
    level[dims >= 3] = '🔥三维共振'
    level = level.where(universe, '')

    return pd.DataFrame({'score': total, 'level': level, 'core': core,
                         **{f'c_{k}': v for k, v in cond.items()}}, index=idx)


def select_at(date, raw, f, z, composite, inst, cfg, mode='core_vcp', u_cache=None):
    """在 T 日按指定模式给出候选股明细 DataFrame。"""
    u = universe_at(date, raw, inst, cfg, u_cache=u_cache)
    if u.sum() < 100:
        return pd.DataFrame()
    cond, pct, mcap, amt = _dim_flags(date, raw, f, z, u, cfg)
    res = resonance_score(cond, pct, mcap, amt, u)
    res['composite'] = composite.loc[date]
    res = res.loc[u]
    if mode == 'core':
        ok = res['core']
    elif mode == 'core_vcp':
        ok = res['core'] & res['c_VCP']
    elif mode == 'core_vcp_val':
        ok = res['core'] & res['c_VCP'] & res['c_价值']
    elif mode == 'score':
        ok = pd.Series(True, index=res.index)
    else:
        raise ValueError(f'unknown mode: {mode}')
    cand = res.loc[ok].sort_values('score', ascending=False)
    cand = cand.head(cfg['max_stocks']).copy()
    cand['close'] = raw['close'].loc[date, cand.index]
    cand['breakout_20'] = f['breakout_20'].loc[date, cand.index]
    cand['vol_surge'] = f['vol_surge'].loc[date, cand.index]
    cand['vcp_squeeze'] = f['vcp_squeeze'].loc[date, cand.index]
    cand['bm_log'] = f['bm_log'].loc[date, cand.index]
    cand['trend_eff'] = f['trend_eff'].loc[date, cand.index]
    cand['amount_yi'] = amt[cand.index] / 1e8
    cand['mcap_yi'] = mcap[cand.index] / 1e8
    cand.index.name = 'order_book_id'
    return cand


def simulate(signals: dict, raw: dict, dates, cfg: dict) -> dict:
    """
    事件驱动日频净值回测：T 日收盘信号 → T+1 开盘买入 → 持有 hold 日 → 开盘卖出。
    返回净值、日收益、每期持仓、换手率与绩效指标。
    """
    open_px = raw['open']
    close_px = raw['close']
    date_pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    daily_ret = np.zeros(n, dtype=np.float64)
    position_records = []
    turnovers = []
    prev_set = set()

    for t_date, codes in signals.items():
        i = date_pos.get(pd.Timestamp(t_date))
        if i is None or i + 1 + cfg['hold'] >= n or not codes:
            continue
        e, x = i + 1, i + 1 + cfg['hold']
        codes = [c for c in codes if c in open_px.columns and c in close_px.columns]
        if not codes:
            continue
        op = open_px.iloc[e][codes].to_numpy(dtype=np.float64)
        cp = close_px.iloc[e][codes].to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            r_entry = cp / op - 1 - cfg['buy_cost']
        valid = np.isfinite(r_entry)
        if not valid.any():
            continue
        codes = [c for c, v in zip(codes, valid) if v]
        op, cp = op[valid], cp[valid]
        daily_ret[e] = float(np.nanmean(r_entry))

        for day in range(e + 1, x):
            c0 = close_px.iloc[day - 1][codes].to_numpy(dtype=np.float64)
            c1 = close_px.iloc[day][codes].to_numpy(dtype=np.float64)
            with np.errstate(divide='ignore', invalid='ignore'):
                r = c1 / c0 - 1
            daily_ret[day] = float(np.nanmean(r)) if np.isfinite(r).any() else 0.0

        c_last = close_px.iloc[x - 1][codes].to_numpy(dtype=np.float64)
        o_exit = open_px.iloc[x][codes].to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            r_exit = o_exit / c_last - 1 - cfg['sell_cost']
        daily_ret[x] = float(np.nanmean(r_exit)) if np.isfinite(r_exit).any() else 0.0

        cur_set = set(codes)
        if prev_set:
            turnovers.append(len(cur_set ^ prev_set) / max(len(cur_set), 1) / 2)
        prev_set = cur_set
        position_records.append({'signal_date': str(pd.Timestamp(t_date).date()),
                                 'entry_date': str(dates[e].date()),
                                 'exit_date': str(dates[x].date()),
                                 'codes': codes})

    nav = pd.Series(np.cumprod(1 + daily_ret), index=pd.DatetimeIndex(dates))
    return {'nav': nav, 'daily_ret': pd.Series(daily_ret, index=nav.index),
            'positions': position_records, 'turnover': float(np.mean(turnovers)) if turnovers else 0.0}


def performance(nav: pd.Series, daily_ret: pd.Series, label='') -> dict:
    """计算常用绩效指标（年化按 242 交易日）。"""
    total_ret = float(nav.iloc[-1] / nav.iloc[0] - 1)
    n_days = len(daily_ret)
    years = n_days / 242
    ann_ret = (1 + total_ret) ** (1 / years) - 1 if years > 0 and total_ret > -1 else np.nan
    ann_vol = float(daily_ret.std() * np.sqrt(242))
    sharpe = float(daily_ret.mean() / daily_ret.std() * np.sqrt(242)) if daily_ret.std() > 0 else np.nan
    peak = nav.cummax()
    mdd = float((nav / peak - 1).min())
    calmar = ann_ret / abs(mdd) if mdd < 0 else np.nan
    win_rate = float((daily_ret > 0).mean())
    return {'label': label, 'start': str(nav.index[0].date()), 'end': str(nav.index[-1].date()),
            'years': round(years, 2), 'total_return': total_ret, 'annual_return': ann_ret,
            'annual_vol': ann_vol, 'sharpe': sharpe, 'max_drawdown': mdd,
            'calmar': calmar, 'win_rate': win_rate}


def yearly_returns(nav: pd.Series) -> dict:
    """分年度收益率（按自然年切分净值）。"""
    out = {}
    for y, g in nav.groupby(nav.index.year):
        out[str(y)] = float(g.iloc[-1] / g.iloc[0] - 1)
    return out


def excess_stats(strat_nav: pd.Series, bench_nav: pd.Series) -> dict:
    """相对基准的年化超额、信息比率与超额最大回撤。"""
    s = strat_nav.pct_change().dropna()
    b = bench_nav.pct_change().dropna()
    common = s.index.intersection(b.index)
    ex = (s.loc[common] - b.loc[common])
    years = len(common) / 242
    cum_ex = float(strat_nav.loc[common[-1]] / strat_nav.loc[common[0]] -
                   bench_nav.loc[common[-1]] / bench_nav.loc[common[0]])
    ann_ex = (1 + cum_ex) ** (1 / years) - 1 if years > 0 and cum_ex > -1 else np.nan
    ir = float(ex.mean() / ex.std() * np.sqrt(242)) if ex.std() > 0 else np.nan
    rel_nav = (1 + ex).cumprod()
    mdd = float((rel_nav / rel_nav.cummax() - 1).min())
    return {'cum_excess': cum_ex, 'annual_excess': ann_ex, 'information_ratio': ir,
            'excess_max_drawdown': mdd}
