"""
A股低波缩量突破主策略（V3.0，唯一正式策略）
============================================
仅保留经过样本内（2013~2023）定参、样本外（2024+）验证有效的因子与形态条件：

因子群（8 个正向因子 / 6 大维度，按 rank-z 加权合成综合分）：
  趋势质量  : maxret20（-20日最大单日涨幅，抑制暴涨透支）、rev_20（-20日涨幅）
  波动收敛  : low_vol（-20日日收益标准差）
  尾部风险  : skew20（-20日日收益偏度，剔除「彩票型」暴涨暴跌个股）
  量价结构  : amount_cv（-成交额20日变异系数）、alpha13（量价负相关）
  资金强度  : quiet_bid（收盘位置 × 缩量承接，仅用日线 OHLCV 的主动买盘代理）
  价值支撑  : bm_log（log 账面市值比 BM）

形态硬约束（vcp_squeeze 仅作形态约束，不参与打分）：
  中期趋势基底（close > MA60 且 MA20 > MA60）
  + 贴近 60 日高点（≥ 0.92×）+ 波动收缩 + 不追高（量比 < 1.5、20 日涨幅 < 35%）
  + 股票池过滤（沪深 A 股，含主板 / 中小板 / 创业板 / 科创板，排除北交所；非 ST/退市、
    上市≥180 天、成交额≥5000 万、价≥2 元、剔除涨停）
  + BM ≥ 池中位数 → 综合分 Top 10 等权持有。
  波动收敛门槛按<b>同板块中位数</b>比较（board_rel_vol=True）：中小板 / 创业板波动天然高于主板，
  用全市场中位数会系统性压低其入选；同板块比较后全周期年化 15.29% → 15.64%，夏普 0.82 → 0.83，
  最大回撤 -26.18% → -25.46%，样本外 13.85% → 13.65%（差异在噪声内）。

交易与回测口径（杜绝前视偏差）：
  T 日收盘用 T 日及之前数据计算因子与信号；T+1 日开盘成交；持有 hold 个交易日；
  买入成本 = 佣金 0.03% + 滑点 0.05%；卖出成本 = 佣金 0.03% + 印花税 0.05% + 滑点 0.05%。

风控择时（crash circuit breaker）：
  主策略在调仓日检查全 A 等权基准指数近 timing_window(20) 日涨跌幅：
  ≥ timing_drop_threshold(-10%) 则正常开新仓；跌破 -10% 则本期不新开仓（空仓观察）。
  极端急跌择时可避开系统性踩踏（全样本 15.64%→16.34%、夏普 0.83→0.88、
  样本外回撤 -20.30%→-14.28%），同时保留主策略在常态下跌市的低波防御 alpha。

V3.0 相对 V2.1 的增强（同口径 IS/OOS 双重验证）：
  - 加入 skew20（权重 15%）：IS IC +0.0427 / IR 0.53，OOS IC +0.0395 / IR 0.57，
    与原有因子平均 |Spearman| 相关仅 0.257；
  - 持仓由 Top20 收敛至 Top10（提高选股集中度与单票 alpha 含量）；
  - 全样本年化 12.62% → 15.29%，夏普 0.72 → 0.82，最大回撤 -26.21% → -26.18%；
    样本外年化 10.94% → 13.85%，夏普 0.68 → 0.82，样本外回撤 -19.57% → -20.30%。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd

try:
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore
except ImportError:
    sys.path.insert(0, __file__.rsplit('/', 2)[0])
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore

START_EVAL = '2013-01-01'
IS_END = '2023-12-31'
OOS_START = '2024-01-01'

SHANGHAI_SZHEX_PREFIX = ('000', '001', '002', '003', '300', '301', '302',
                         '600', '601', '603', '605', '688', '689')

# 板块识别（002/003 原中小板；300/301/302 创业板；688/689 科创板；主板含 000/001/600/601/603/605）
BOARD_PREFIX = {
    '科创板': ('688', '689'),
    '创业板': ('300', '301', '302'),
    '中小板': ('002', '003'),
    '主板': ('000', '001', '600', '601', '603', '605'),
}


def board_of(codes) -> pd.Series:
    """按证券代码前缀返回所属板块（主板 / 中小板 / 创业板 / 科创板 / 其他），保留原索引。"""
    if isinstance(codes, pd.Series):
        idx = codes.index
    elif isinstance(codes, pd.Index):
        idx = codes
    else:
        idx = pd.Index(list(codes))
    s = pd.Series(idx.astype(str), index=idx)
    out = pd.Series('其他', index=idx, dtype='object')
    for name in ('科创板', '创业板', '中小板', '主板'):
        out[s.str.startswith(BOARD_PREFIX[name])] = name
    return out

# 主策略因子群：名称 -> (维度, 说明, 合成权重)，权重合计 1.0
# 相对 V2.1 的 7 因子按 0.85 缩放，新增 skew20 权重 0.15
FACTOR_GROUPS = {
    'maxret20':  ('趋势质量', '-max(20日单日涨幅)，抑制暴涨/涨停透支', 0.1181),
    'rev_20':    ('趋势质量', '-20日累计涨幅，避免追高', 0.1417),
    'low_vol':   ('波动收敛', '-20日日收益标准差', 0.1181),
    'skew20':    ('尾部风险', '-20日日收益偏度，剔除彩票型个股', 0.1500),
    'amount_cv': ('量价结构', '-20日成交额变异系数（量能稳定）', 0.1653),
    'alpha13':   ('量价结构', '-(rank(close)×rank(volume)) 5日均值', 0.1417),
    'quiet_bid': ('资金强度', '收盘位置5日均值 × 缩量承接5日均值', 0.0236),
    'bm_log':    ('价值支撑', 'log(账面市值比 BM)', 0.1415),
}
FACTOR_NAMES = list(FACTOR_GROUPS)

CFG = {
    'freq': 10,                # 每 10 个交易日（约双周）调仓
    'hold': 10,                # 持有 10 个交易日（T+1 开盘买，T+11 开盘卖）
    'max_stocks': 10,          # 综合分 Top 10 等权
    'min_stocks': 5,           # 核心候选不足 5 只则空仓
    'min_amount': 5e7,         # 成交额门槛 5000 万
    'min_price': 2.0,          # 剔除低价股
    'listed_days': 180,        # 上市满 180 天
    'exclude_limit_up': True,  # 剔除当日触板买不进的股票
    'buy_cost': 0.0008,        # 佣金 0.03% + 滑点 0.05%
    'sell_cost': 0.0013,       # 佣金 0.03% + 印花税 0.05% + 滑点 0.05%
    'near_high_ratio': 0.92,   # 收盘价 ≥ 近60日最高价 × 0.92（突破准备）
    'max_vol_surge': 1.5,      # 突破日量比上限（不追放巨量）
    'max_ret20': 0.35,         # 20日涨幅上限（不追高）
    'board_rel_vol': True,     # 波动收敛门槛按同板块中位数比较（避免系统性压低创业板/中小板）
    'market_timing': 'crash',  # 风控择时：crash=全A等权指数20日跌幅熔断；ma20=指数>MA20（成长策略用）
    'timing_window': 20,       # 择时回看窗口（20 个交易日）
    'timing_drop_threshold': -0.10,  # 急跌熔断阈值：20日涨跌幅 ≤ -10% 时本期不新开仓
}

# ---------------------------------------------------------------------------
# 成长板块策略（独立策略，与主策略共用因子/回测引擎，但股票池、持仓数与风控独立）
#   股票池：创业板（300/301/302）+ 中小板（002/003），仅限深市成长型板块；
#   持仓  ：综合分 Top 5 等权（成长池更小、单票 alpha 更集中，Top5 显著优于 Top10）；
#   择时  ：板块等权指数收盘 > 其 20 日均线时才开新仓，否则空仓（压制成长板块回撤）。
#   因子  ：沿用主策略 8 因子同一套权重（避免在成长池上二次调参过拟合）。
# ---------------------------------------------------------------------------
GROWTH_PREFIX = ('300', '301', '302', '002', '003')
GROWTH_CFG = {
    **CFG,
    'max_stocks': 5,
    'min_stocks': 5,
    'market_timing': 'ma20',   # 成长板块等权指数 > MA20 才开新仓
    'timing_window': 20,
}


def growth_pool(codes) -> pd.Series:
    """成长板块股票池（创业板 300/301/302 + 中小板 002/003），保留原索引。"""
    idx = codes.index if isinstance(codes, pd.Series) else pd.Index(codes)
    s = pd.Series(idx.astype(str), index=idx)
    return s.str.startswith(GROWTH_PREFIX).astype(bool)


def timing_signal(kind: str, index_nav: pd.Series, cfg: dict):
    """生成择时信号（T 日收盘可得，无前视）。

    返回 (timing_ok, trigger, ma)：
      kind='crash' : trigger = 指数近 window 日涨跌幅，timing_ok = trigger >= threshold（急跌熔断，跌破则本期空仓）
      kind='ma20'  : trigger = 指数点位，timing_ok = trigger > 其 MA(window)（趋势择时，成长策略用）
    """
    w = int(cfg.get('timing_window', 20))
    if kind == 'ma20':
        ma = index_nav.rolling(w).mean()
        return index_nav > ma, index_nav, ma
    if kind == 'crash':
        chg = index_nav.pct_change(w)
        thr = float(cfg.get('timing_drop_threshold', -0.10))
        return chg >= thr, chg, None
    raise ValueError(f'unknown market_timing: {kind}')


def load_panels(start='2012-01-01', end=None, db_path=None):
    """从 DuckDB 读取宽表面板（含前复权换算）。"""
    store = DataStore(db_path or DB_PATH)
    try:
        return store.load_raw_panels(start=start, end=end)
    finally:
        store.close()


def cs_rank_z(df: pd.DataFrame) -> pd.DataFrame:
    """截面百分位排名并缩放到单位标准差（稳健、无极值依赖）。"""
    r = df.rank(axis=1, pct=True)
    return ((r - 0.5) * 3.4641).astype(np.float32)


def rank_ic_series(factor: pd.DataFrame, fwd_ret: pd.DataFrame, dates) -> pd.Series:
    """向量化截面 Spearman Rank IC（跳过有效样本 < 100 的截面）。"""
    fr = factor.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    rr = fwd_ret.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    mask = np.isfinite(fr) & np.isfinite(rr)
    cnt = mask.sum(axis=1)
    a = np.where(mask, fr, 0.0)
    b = np.where(mask, rr, 0.0)
    denom_cnt = np.maximum(cnt, 1)[:, None]
    a = np.where(mask, a - a.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    b = np.where(mask, b - b.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    num = (a * b).sum(axis=1)
    den = np.sqrt((a * a).sum(axis=1) * (b * b).sum(axis=1))
    ic = np.divide(num, den, out=np.full(len(dates), np.nan), where=(den > 0) & (cnt >= 100))
    return pd.Series(ic, index=pd.DatetimeIndex(dates))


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
        lim = np.where(codes.str.startswith(('300', '301', '302', '688', '689')), 0.195, 0.095)
        limit_up = (ret >= lim) & (c >= hi * 0.999)
        ok &= ~limit_up
    if u_cache is not None:
        u_cache[ts] = ok
    return ok


def compute_factors(raw: dict) -> dict[str, pd.DataFrame]:
    """计算主策略 8 个打分因子 + vcp_squeeze（仅形态约束），均为 float32 宽表，正向=越大越好。"""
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
    f['skew20'] = (-ret.rolling(20).skew()).astype(np.float32)
    v20 = ret.shift(2).rolling(20).std()
    v40 = ret.shift(22).rolling(40).std()
    f['vcp_squeeze'] = (1 - v20 / (v40 + 1e-8)).astype(np.float32)
    f['amount_cv'] = (-(a.rolling(20).std() / (a.rolling(20).mean() + 1e-8))).astype(np.float32)
    rank_c = c.rank(axis=1)
    rank_v = v.rank(axis=1)
    f['alpha13'] = (-(rank_c * rank_v).rolling(5).mean()).astype(np.float32)

    close_pos = ((c - low_p) / (h - low_p).replace(0, np.nan)).fillna(0.5).clip(0, 1)
    quiet_vol = -np.log((a + 1) / (a.shift(1).rolling(20).mean() + 1))
    f['quiet_bid'] = (close_pos.rolling(5).mean() * quiet_vol.rolling(5).mean()).astype(np.float32)

    bm = raw['bm'].astype(np.float32)
    f['bm_log'] = np.log(bm.where(bm > 0)).astype(np.float32)

    for k in f:
        f[k] = f[k].replace([np.inf, -np.inf], np.nan)
    return f


def composite_score(z: dict) -> pd.DataFrame:
    """按权重合成 8 个 rank-z 因子。"""
    comp = None
    for name, (_, _, w) in FACTOR_GROUPS.items():
        part = z[name] * w
        comp = part if comp is None else comp + part
    return comp.astype(np.float32)


def evaluate_factors(f: dict, raw: dict, rebal_dates, hold: int, cols=None) -> pd.DataFrame:
    """计算因子 Rank IC / IR / 正率 / 5 组多空差；cols 非空时仅在指定股票池内做截面。"""
    fwd = (raw['close'].shift(-(hold + 1)) / raw['open'].shift(-1) - 1).astype(np.float32)
    if cols is not None:
        fwd = fwd[cols]
    rows = []
    for name in FACTOR_NAMES:
        fac = f[name][cols] if cols is not None else f[name]
        ic = rank_ic_series(fac, fwd, rebal_dates).dropna()
        if len(ic) < 20:
            continue
        mean_ic, std_ic = float(ic.mean()), float(ic.std())
        grp = []
        for d in rebal_dates[::5]:
            df = pd.concat([fac.loc[d].rename('f'), fwd.loc[d].rename('r')], axis=1).dropna()
            if len(df) < 200:
                continue
            try:
                g = pd.qcut(df['f'].rank(method='first'), 5, labels=False)
                grp.append(df.groupby(g)['r'].mean().to_numpy())
            except ValueError:
                continue
        gm = pd.DataFrame(grp).mean().to_numpy() if grp else np.full(5, np.nan)
        rows.append({'factor': name, 'family': FACTOR_GROUPS[name][0],
                     'IC_mean': mean_ic, 'IC_std': std_ic,
                     'IR': mean_ic / std_ic if std_ic > 0 else np.nan,
                     'IC_pos_rate': float((ic > 0).mean()), 'n_periods': len(ic),
                     'G1': gm[0], 'G2': gm[1], 'G3': gm[2], 'G4': gm[3], 'G5': gm[4],
                     'G5_minus_G1': gm[4] - gm[0]})
    return pd.DataFrame(rows)


def select_stocks(date, raw, f, z, comp, inst, cfg, mode='main', u_cache=None, pool=None):
    """
    生成选股清单（已按综合分排序）：
      main        : 主策略（趋势基底 + 贴近前高 + 波动收缩/不追高 + 价值 + Top10）
      factor_only : 仅因子群 Top N（消融对照）
      trend_base  : + 中期趋势基底（消融对照）
      near_high   : + 贴近 60 日高点（消融对照）
    pool: 可选的布尔 Series（index=全部代码），用于把股票池限制在指定板块（成长策略）。
    """
    u = universe_at(date, raw, inst, cfg, u_cache=u_cache)
    if pool is not None:
        u = u & pool.reindex(u.index).fillna(False).astype(bool)
    if u.sum() < 100:
        return pd.DataFrame()
    c = raw['close'].loc[date]
    c20 = raw['close'].shift(20).loc[date]
    ma20 = raw['ma20'].loc[date]
    ma60 = raw['ma60'].loc[date]
    hi60 = raw['hi60'].loc[date]
    v_ma20 = raw['v_ma20'].loc[date]
    vol_ratio = raw['volume'].loc[date] / v_ma20

    cond_trend = (c > ma60) & (ma20 > ma60)
    cond_near = c >= hi60 * cfg['near_high_ratio']
    lv = f['low_vol'].loc[date]
    if cfg.get('board_rel_vol', True):
        thr = (lv[u].groupby(board_of(lv[u].index)).transform('median')
               .reindex(lv.index).fillna(lv[u].median()))
    else:
        thr = lv[u].median()
    cond_vcp = (f['vcp_squeeze'].loc[date] > 0) & (lv > thr)
    cond_no_chase = (vol_ratio < cfg['max_vol_surge']) & \
                    (c / c20 - 1 < cfg['max_ret20']) & \
                    (f['maxret20'].loc[date] > -0.085)
    cond_value = f['bm_log'].loc[date] >= f['bm_log'].loc[date][u].median()

    mask = pd.Series(True, index=c.index)
    if mode in ('trend_base', 'near_high', 'main'):
        mask &= cond_trend
    if mode in ('near_high', 'main'):
        mask &= cond_near
    if mode == 'main':
        mask &= cond_vcp & cond_no_chase

    s = comp.loc[date].where(u & mask).dropna()
    if len(s) < cfg['min_stocks']:
        return pd.DataFrame()
    cand = s.nlargest(cfg['max_stocks'])
    out = pd.DataFrame({'score': cand})
    out['board'] = board_of(cand.index)
    out['close'] = c[cand.index]
    out['dist_to_60d_high'] = c[cand.index] / hi60[cand.index] - 1
    out['vol_ratio'] = vol_ratio[cand.index]
    out['ret_20'] = c[cand.index] / c20[cand.index] - 1
    out['vcp_squeeze'] = f['vcp_squeeze'].loc[date, cand.index]
    out['skew20'] = f['skew20'].loc[date, cand.index]
    out['amount_yi'] = raw['amount'].loc[date, cand.index] / 1e8
    out['mcap_yi'] = raw['market_cap'].loc[date, cand.index] / 1e8
    out['bm_log'] = f['bm_log'].loc[date, cand.index]
    dims = (cond_trend & cond_near).astype(int)[cand.index] + \
           (cond_vcp & cond_no_chase).astype(int)[cand.index] + \
           cond_value.astype(int)[cand.index]
    out['resonance'] = np.where(dims >= 3, '🔥三维共振',
                       np.where(dims >= 2, '✅双维共振', '🟡单维达标'))
    out.index.name = 'order_book_id'
    return out


def simulate(signals: dict, raw: dict, dates, cfg: dict) -> dict:
    """事件驱动日频净值回测：T 日收盘信号 → T+1 开盘买入 → 持有 hold 日 → 开盘卖出。"""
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
