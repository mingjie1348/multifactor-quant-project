"""
趋势突破因子群 V3：行业约束与行业中性化
======================================
V2 主策略（低波缩量突破）在 2026-12-23 的 20 只候选高度集中于银行，暴露出明显的
行业/风格集中度风险。本模块在完全复用 V2 因子群、可交易池、T+1 开盘成交与成本假设的
基础上，引入申万一级行业的 point-in-time 约束，做同口径对照：

  cap_k       : 行业上限——每期每个申万一级行业最多入选 k 只（按共振得分贪心选取）
  neutral     : 行业中性化——在可交易池内按行业对综合得分去均值，再选 Top20
  neutral_cap : 行业中性化 + 行业上限（双约束）

行业标签来自 industry_history（start_date 生效，严格无前视），使用一级行业
（industry 两位代码，38 类）；未知行业单列一类，不参与行业均值估计。
"""
from __future__ import annotations

import os
import duckdb
import numpy as np
import pandas as pd

from src.config import DB_PATH
from src.trend_breakout_v2 import select_v2


def load_industry_map(dates, codes, db_path=None) -> tuple[pd.DataFrame, dict]:
    """
    构建 point-in-time 申万一级行业宽表（int16 编码，0=未知），严格按 start_date 生效。
    返回 (ind_df, code_to_name)，ind_df.index=dates, ind_df.columns=codes。
    """
    con = duckdb.connect(db_path or DB_PATH, read_only=True)
    try:
        hist = con.execute(
            'SELECT order_book_id, start_date, industry FROM industry_history'
        ).df()
    finally:
        con.close()
    hist['start_date'] = pd.to_datetime(hist['start_date'])
    hist = hist.sort_values(['order_book_id', 'start_date'])
    names = sorted(hist['industry'].dropna().unique().tolist())
    name_to_id = {n: i + 1 for i, n in enumerate(names)}
    id_to_name = {i + 1: n for i, n in enumerate(names)}
    hist['iid'] = hist['industry'].map(name_to_id).fillna(0).astype(np.int16)

    di = pd.DatetimeIndex(dates)
    ci = pd.Index(codes)
    mat = np.zeros((len(di), len(ci)), dtype=np.int16)
    dvals = di.values.astype('datetime64[D]')
    pos = {c: j for j, c in enumerate(ci)}
    for code, grp in hist.groupby('order_book_id', sort=False):
        j = pos.get(code)
        if j is None:
            continue
        sv = grp['start_date'].values.astype('datetime64[D]')
        iv = grp['iid'].to_numpy(dtype=np.int16)
        idx = np.searchsorted(sv, dvals, side='right') - 1
        valid = idx >= 0
        mat[valid, j] = iv[idx[valid]]
    return pd.DataFrame(mat, index=di, columns=ci), id_to_name


def neutralize(comp: pd.DataFrame, ind: pd.DataFrame, u: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    在可交易池内按行业对综合得分去均值（行业中性化）。
    u 为与 comp 同形状的 bool 宽表；若为 None 则所有非 0 行业/非 NaN 得分参与。
    未知行业(0)单独去均值，不污染已分类行业。
    """
    vals = comp.to_numpy(dtype=np.float32)
    inds = ind.reindex(index=comp.index, columns=comp.columns).to_numpy(dtype=np.int16)
    ok = np.isfinite(vals)
    if u is not None:
        ok &= u.reindex(index=comp.index, columns=comp.columns).to_numpy(dtype=bool)
    out = np.full(vals.shape, np.nan, dtype=np.float32)
    for k in np.unique(inds):
        m = (inds == k) & ok
        if not m.any():
            continue
        mean = vals[m].mean()
        out[m] = vals[m] - mean
    return pd.DataFrame(out, index=comp.index, columns=comp.columns)


def neutralize_row(score: pd.Series, ind_row: pd.Series, u: pd.Series) -> pd.Series:
    """单日：在可交易池内按行业对综合得分去均值（行业中性化得分）。"""
    v = score.to_numpy(dtype=np.float32)
    k = ind_row.reindex(score.index).fillna(0).to_numpy(dtype=np.int16)
    ok = np.isfinite(v) & u.reindex(score.index).fillna(False).to_numpy(dtype=bool)
    out = np.full(v.shape, np.nan, dtype=np.float32)
    for g in np.unique(k):
        m = (k == g) & ok
        if m.any():
            out[m] = v[m] - v[m].mean()
    return pd.Series(out, index=score.index)


def greedy_cap(scores: pd.Series, ind_row: pd.Series, cap: int, max_stocks: int) -> list[str]:
    """按得分降序贪心选取，每个行业最多 cap 只。"""
    s = scores.dropna().sort_values(ascending=False)
    ind = ind_row.reindex(s.index).fillna(0).astype(int)
    counts: dict[int, int] = {}
    picked: list[str] = []
    for code, val in s.items():
        k = int(ind[code])
        if counts.get(k, 0) >= cap:
            continue
        picked.append(code)
        counts[k] = counts.get(k, 0) + 1
        if len(picked) >= max_stocks:
            break
    return picked


def vcp_pool(date, raw, f, inst, cfg, u_cache=None) -> pd.Series:
    """返回 T 日满足 V2 主策略全部可交易/形态条件的股票池（bool Series）。"""
    from src.trend_breakout import universe_at
    u = universe_at(date, raw, inst, cfg, u_cache=u_cache)
    if u.sum() < 100:
        return pd.Series(False, index=u.index)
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
    return u & cond_trend & cond_near & cond_vcp & cond_no_chase


def select_v3(date, raw, f, z, comp, comp_neu_rows, ind, inst, cfg,
              mode='cap2', u_cache=None) -> pd.DataFrame:
    """
    从 V2 主策略全部满足形态条件的股票中，按行业约束选 cfg['max_stocks'] 只：
      v2_base     : 原始综合分 Top20（与 V2 主策略一致，作对照）
      cap2 / cap3 : 原始综合分 + 每行业最多 2 / 3 只
      neutral     : 行业中性化综合分 Top20
      neutral_cap : 行业中性化综合分 + 每行业最多 cfg['ind_cap'] 只
    """
    ts = pd.Timestamp(date)
    pool = vcp_pool(ts, raw, f, inst, cfg, u_cache=u_cache)
    if pool.sum() < cfg['min_stocks']:
        return pd.DataFrame()
    use_neu = mode in ('neutral', 'neutral_cap')
    neu_row = comp_neu_rows.get(ts) if comp_neu_rows else None
    score = (neu_row if use_neu and neu_row is not None else comp.loc[ts]).where(pool).dropna()
    if len(score) < cfg['min_stocks']:
        return pd.DataFrame()
    ind_row = ind.loc[ts]
    cap = cfg.get('ind_cap', 2)
    if mode in ('cap2', 'cap3', 'neutral_cap'):
        k = 3 if mode == 'cap3' else cap
        picked = greedy_cap(score, ind_row, k, cfg['max_stocks'])
    else:
        picked = list(score.nlargest(cfg['max_stocks']).index)

    c = raw['close'].loc[ts]
    c20 = raw['close'].shift(20).loc[ts]
    hi60 = raw['hi60'].loc[ts]
    v_ma20 = raw['v_ma20'].loc[ts] if 'v_ma20' in raw else raw['volume'].shift(1).rolling(20).mean().loc[ts]
    out = pd.DataFrame({
        'score': score.loc[picked],
        'raw_score': comp.loc[ts, picked],
        'neu_score': neu_row.loc[picked] if neu_row is not None else np.nan,
        'close': c.loc[picked],
        'dist_to_60d_high': c.loc[picked] / hi60.loc[picked] - 1,
        'vol_ratio': raw['volume'].loc[ts, picked] / v_ma20.loc[picked],
        'ret_20': c.loc[picked] / c20.loc[picked] - 1,
        'vcp_squeeze': f['vcp_squeeze'].loc[ts, picked],
        'amount_yi': raw['amount'].loc[ts, picked] / 1e8,
        'mcap_yi': raw['market_cap'].loc[ts, picked] / 1e8,
        'bm_log': f['bm_log'].loc[ts, picked],
        'industry': ind_row.reindex(picked).astype(int),
    })
    out.index.name = 'order_book_id'
    return out.sort_values('score', ascending=False)


def concentration(positions: dict, ind: pd.DataFrame, id_to_name: dict) -> dict:
    """统计持仓的行业集中度：每期最大行业占比、HHI、有效行业数、平均行业数。"""
    max_shares, hhis, eff_n, n_ind = [], [], [], []
    for d, codes in positions.items():
        if not codes:
            continue
        row = ind.loc[pd.Timestamp(d)].reindex(codes).fillna(0).astype(int)
        vc = row.value_counts()
        p = vc.to_numpy(dtype=float) / len(codes)
        max_shares.append(float(p.max()))
        hhis.append(float((p ** 2).sum()))
        eff_n.append(float(1.0 / (p ** 2).sum()))
        n_ind.append(len(vc))
    return {
        'mean_max_industry_share': float(np.mean(max_shares)) if max_shares else np.nan,
        'mean_hhi': float(np.mean(hhis)) if hhis else np.nan,
        'mean_effective_industries': float(np.mean(eff_n)) if eff_n else np.nan,
        'mean_n_industries': float(np.mean(n_ind)) if n_ind else np.nan,
        'n_periods': len(max_shares),
    }


def industry_breakdown(pos: dict, ind: pd.DataFrame, id_to_name: dict) -> pd.Series:
    """统计各申万一级行业在调仓持仓中的累计出现次数。"""
    from collections import Counter
    cnt = Counter()
    for d, codes in pos.items():
        row = ind.loc[pd.Timestamp(d)].reindex(codes).fillna(0).astype(int)
        for k in row:
            cnt[int(k)] += 1
    total = sum(cnt.values()) or 1
    out = pd.Series({('未知' if k == 0 else id_to_name.get(k, str(k))): v / total
                     for k, v in cnt.items()}).sort_values(ascending=False)
    return out
