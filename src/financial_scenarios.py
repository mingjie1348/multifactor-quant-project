"""
PIT 财务质量场景化过滤（扣非净利润 / 经营现金流 / ROE 阈值，按行业与市值分档）。

设计原则：
  1. 严格 point-in-time：对信号日 T，只使用公告日 notice_date < T 的最新报告期，
     公告日统一取基础业绩报表 RPT_LICO_FN_CPD 的真实 NOTICE_DATE（扩展接口的
     NOTICE_DATE 实为数据更新日期，不用于 PIT 判定），避免任何未来信息；
  2. 行业分组按申万一级行业代码前两位（来自 industry_history.start_date 时点映射），
     依据财务属性划分为金融/公用稳定/消费医药/周期上游/中游制造/科技TMT/综合其他；
  3. 市值分档用 T 日总市值（盘后可得）：小盘 <50 亿、中盘 50~200 亿、大盘 >200 亿；
  4. 阈值由「行业基准 × 市值修正 × 全局严格度」生成，参数少、经济含义明确、可敏感性检验；
  5. 针对单期累计现金含量的季节性伪信号（Q1 通过率 37.4% vs 年报 65.9%、相邻报告期
     翻转率 29.1%），支持 cash_basis='ttm'（滚动四季 TTM）、cash_min_periods（连续
     达标期数）与 cash_rel_group（行业内相对分位）三层去假共振改造，默认保持原口径。
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.config import DB_PATH
from src.strategy import FIN_CFG

# ---------------------------------------------------------------------------
# 行业经济属性分组（申万一级行业代码前两位 → 财务特征组）
# ---------------------------------------------------------------------------
INDUSTRY_GROUPS: dict[str, str] = {
    # 金融：杠杆经营、现金流口径与其他行业不可比
    '48': 'FIN', '49': 'FIN',
    # 公用/稳定：现金流充沛且可预测
    '41': 'UTIL', '42': 'UTIL', '51': 'UTIL', '74': 'UTIL',
    # 消费/医药：品牌与回款稳定、毛利率与 ROE 中枢高
    '25': 'CONS', '36': 'CONS', '37': 'CONS', '44': 'CONS', '45': 'CONS',
    '75': 'CONS', '76': 'CONS', '77': 'CONS',
    # 周期上游：盈利与现金流周期波动大、资本开支重
    '11': 'CYC', '21': 'CYC', '22': 'CYC', '23': 'CYC', '24': 'CYC',
    '31': 'CYC', '61': 'CYC', '62': 'CYC',
    # 中游制造：设备与工程，回款与订单周期中等
    '26': 'MFG', '32': 'MFG', '33': 'MFG', '34': 'MFG', '35': 'MFG',
    '63': 'MFG', '64': 'MFG', '65': 'MFG',
    # 科技 TMT：研发前置、现金流波动大、一次性收益较多
    '27': 'TECH', '28': 'TECH', '71': 'TECH', '72': 'TECH', '73': 'TECH',
    # 综合/其他
    '43': 'OTHER', '46': 'OTHER', '47': 'OTHER',
}
GROUP_NAMES = {
    'FIN': '金融', 'UTIL': '公用稳定', 'CONS': '消费医药', 'CYC': '周期上游',
    'MFG': '中游制造', 'TECH': '科技TMT', 'OTHER': '综合其他',
}
GROUP_IDX = {g: i + 1 for i, g in enumerate(GROUP_NAMES)}
TIER_NAMES = {1: '小盘', 2: '中盘', 3: '大盘'}

# 行业基准阈值：roe=年化 ROE 下限；deduct=扣非/归母净利下限；cash=经营现金流/归母净利下限
INDUSTRY_BASE = {
    'FIN':   {'roe': 0.060, 'deduct': 0.70, 'cash': None},   # 金融豁免现金含量
    'UTIL':  {'roe': 0.060, 'deduct': 0.75, 'cash': 0.70},
    'CONS':  {'roe': 0.080, 'deduct': 0.80, 'cash': 0.70},
    'CYC':   {'roe': 0.050, 'deduct': 0.70, 'cash': 0.30},
    'MFG':   {'roe': 0.050, 'deduct': 0.70, 'cash': 0.50},
    'TECH':  {'roe': 0.030, 'deduct': 0.60, 'cash': None},   # 科技豁免现金含量
    'OTHER': {'roe': 0.050, 'deduct': 0.70, 'cash': 0.40},
}
# 市值修正：小盘信息质量较低→更严；大盘 ROE 中枢低但现金要求略高
TIER_ADJ = {
    1: {'roe_mul': 1.20, 'deduct_add': 0.05, 'cash_add': 0.10},
    2: {'roe_mul': 1.00, 'deduct_add': 0.00, 'cash_add': 0.00},
    3: {'roe_mul': 0.85, 'deduct_add': 0.00, 'cash_add': 0.05},
}
MCAP_SMALL_YI = 50.0
MCAP_LARGE_YI = 200.0


def scenario_thresholds(group: str, tier: int, tightness: float = 1.0) -> dict:
    """返回给定行业组与市值档的 (roe, deduct, cash) 阈值。"""
    base = INDUSTRY_BASE.get(group, INDUSTRY_BASE['OTHER'])
    adj = TIER_ADJ.get(int(tier), TIER_ADJ[2])
    t = float(tightness)
    roe = base['roe'] * adj['roe_mul'] * t
    deduct = min(0.95, base['deduct'] + adj['deduct_add'] * t)
    cash = None if base['cash'] is None else max(0.0, base['cash'] + adj['cash_add'] * t)
    return {'roe': roe, 'deduct': deduct, 'cash': cash}


def load_industry_group_table(dates, codes, db_path=None) -> np.ndarray:
    """按 industry_history.start_date 生成时点行业组矩阵（int8，0=未知）。"""
    dts = pd.DatetimeIndex(pd.to_datetime(list(dates)))
    code_arr = np.asarray(list(pd.Index(codes).astype(str)), dtype=object)
    col_map = {c: j for j, c in enumerate(code_arr)}
    out = np.zeros((len(dts), len(code_arr)), dtype=np.int8)
    from src.storage import DataStore
    store = DataStore(db_path or DB_PATH)
    try:
        con = store.connect()
        h = con.execute(
            'SELECT order_book_id, start_date, substr(industry_code,1,2) AS l1 '
            'FROM industry_history ORDER BY order_book_id, start_date'
        ).df()
    finally:
        store.close()
    if not len(h):
        return out
    date_ns = dts.to_numpy(dtype='datetime64[ns]')
    h['start'] = pd.to_datetime(h['start_date'], errors='coerce')
    h['grp'] = h['l1'].map(INDUSTRY_GROUPS).map(GROUP_IDX).fillna(0).astype(np.int8)
    for code, g in h.dropna(subset=['start']).groupby('order_book_id', sort=False):
        j = col_map.get(str(code))
        if j is None:
            continue
        starts = g['start'].to_numpy(dtype='datetime64[ns]')
        grps = g['grp'].to_numpy(dtype=np.int8)
        pos = np.searchsorted(date_ns, starts, side='right')
        # 相同生效日取最后一条
        for k in np.argsort(pos, kind='stable'):
            e = int(pos[k])
            if e < len(dts):
                out[e:, j] = grps[k]
    return out


def mcap_tier_table(mcap_by_date: pd.DataFrame, codes) -> np.ndarray:
    """按 T 日总市值（亿元）生成市值档矩阵（int8：1 小盘 / 2 中盘 / 3 大盘 / 0 缺失）。"""
    codes_arr = list(pd.Index(codes).astype(str))
    mat = mcap_by_date.reindex(index=pd.DatetimeIndex(pd.to_datetime(list(mcap_by_date.index))),
                               columns=codes_arr)
    v = mat.to_numpy(dtype=np.float64) / 1e8
    out = np.zeros(v.shape, dtype=np.int8)
    out[np.isfinite(v) & (v > 0)] = 1
    out[np.isfinite(v) & (v >= MCAP_SMALL_YI)] = 2
    out[np.isfinite(v) & (v >= MCAP_LARGE_YI)] = 3
    return out


def _prepare_fin(fin: pd.DataFrame, codes: list[str], max_age: int,
                 cash_basis: str = 'cum'):
    """预计算每期财报的 PIT 指标（年化 ROE、扣非占比、现金含量、年龄）。

    cash_basis='ttm' 时，经营现金流与归母净利润改为滚动四季 TTM：
        TTM(Q1/Q2/Q3) = 本期累计 + 上年全年 − 上年同期累计；TTM(Q4) = 年报累计；
    生效公告日取本期、上年全年、上年同期三者较晚者（严格 PIT），并额外输出
    cash_ttm_lag1 / cash_ttm_lag2 供连续达标期数检验。
    """
    f = fin.dropna(subset=['order_book_id', 'report_date', 'notice_date']).copy()
    f['order_book_id'] = f['order_book_id'].astype(str)
    code_set = set(codes)
    f = f[f['order_book_id'].isin(code_set)]
    if not len(f):
        return None
    season = f['report_date'].dt.month.map({3: 4.0, 6: 2.0, 9: 4.0 / 3.0, 12: 1.0}).fillna(1.0)
    f['roe_ann'] = pd.to_numeric(f['roe'], errors='coerce').to_numpy() * season.to_numpy() / 100.0
    f['nprofit'] = pd.to_numeric(f['net_profit'], errors='coerce')
    f['deduct'] = pd.to_numeric(f.get('deduct_net_profit'), errors='coerce') if 'deduct_net_profit' in f else np.nan
    f['ocf'] = pd.to_numeric(f.get('operate_cashflow'), errors='coerce') if 'operate_cashflow' in f else np.nan
    f['notice_eff'] = f['notice_date']

    if cash_basis == 'ttm':
        f = f.sort_values(['order_book_id', 'report_date', 'notice_date']).reset_index(drop=True)
        g = f.groupby('order_book_id', sort=False)
        m = f['report_date'].dt.month
        y = f['report_date'].dt.year
        # 同代码按报告期排序：shift(3)=上年全年，shift(4)=上年同期
        valid = ((g['report_date'].shift(3).dt.year == y - 1) &
                 (g['report_date'].shift(3).dt.month == 12) &
                 (g['report_date'].shift(4).dt.year == y - 1) &
                 (g['report_date'].shift(4).dt.month == m) & (m != 12))
        for col in ('nprofit', 'ocf', 'deduct'):
            prev_y = g[col].shift(3)
            prev_q = g[col].shift(4)
            ttm = f[col].where(~valid, f[col] + prev_y.fillna(0.0) - prev_q.fillna(0.0))
            f[col + '_ttm'] = ttm
        # 生效公告日取三者较晚者（上年财报若有更正公告晚于本期，也不会引入未来信息）
        n3 = g['notice_date'].shift(3)
        n4 = g['notice_date'].shift(4)
        eff = pd.to_datetime(f['notice_date'], errors='coerce').astype('datetime64[ns]')
        for shifted in (n3, n4):
            sv = pd.to_datetime(shifted, errors='coerce').astype('datetime64[ns]')
            eff = eff.where(sv.isna() | (eff >= sv), sv)
        f['notice_eff'] = eff
        den = f['nprofit_ttm'].where(f['nprofit_ttm'] > 0)
        f['cash_ratio'] = (f['ocf_ttm'] / den).replace([np.inf, -np.inf], np.nan)
        f['cash_ttm_lag1'] = g['cash_ratio'].shift(1).to_numpy()
        f['cash_ttm_lag2'] = g['cash_ratio'].shift(2).to_numpy()
    else:
        den = f['nprofit'].where(f['nprofit'] > 0)
        f['cash_ratio'] = (f['ocf'] / den).replace([np.inf, -np.inf], np.nan)
    f['deduct_ratio'] = (f['deduct'] / f['nprofit'].where(f['nprofit'] > 0)).replace([np.inf, -np.inf], np.nan)
    f = f.sort_values(['order_book_id', 'report_date', 'notice_date'])
    f = f.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')
    return f.reset_index(drop=True)


def financial_quality_scenario(fin: pd.DataFrame, dates, codes, mcap_by_date: pd.DataFrame,
                               cfg: dict | None = None, ind_grp: np.ndarray | None = None,
                               return_diag: bool = False):
    """生成场景化 PIT 财务质量布尔矩阵（行=决策日期，列=股票代码）。

    cfg 支持：
      mode         : 'base' | 'unified' | 'industry' | 'mcap' | 'scenario'
      tightness    : 全局严格度倍率（默认 1.0）
      min_roe      : 统一模式 ROE 下限（默认 0.05）
      min_deduct   : 统一模式扣非占比下限（默认 0.70）
      min_cash     : 统一模式现金含量下限（默认 0.50；None 表示豁免）
      require_deduct_positive : 是否要求扣非净利润 > 0（默认 True）
      require_cash_positive   : 是否要求经营现金流 > 0（默认 False，仅比率门槛）
      max_report_age_days     : 最新报告期最大年龄（默认 540）
      fin_exempt_cash : 金融行业豁免现金含量（默认 True）
    """
    c = dict(FIN_CFG)
    c.update({
        'mode': 'scenario', 'tightness': 1.0,
        'min_roe': 0.05, 'min_deduct': 0.70, 'min_cash': 0.50,
        'require_deduct_positive': True, 'require_cash_positive': False,
        'fin_exempt_cash': True, 'ignore_cash': False, 'ignore_deduct': False,
        # 去假共振选项（默认全部保持历史口径，零回归）
        'cash_basis': 'cum',        # 'cum' 单期累计 | 'ttm' 滚动四季
        'cash_min_periods': 1,      # 连续达标报告期数（>1 滤除单期偶发回款）
        'cash_rel_group': False,    # True：现金含量按行业内相对分位判定（去行业 tilt）
        'cash_rel_q': 0.50,         # 行业内相对分位下限
    })
    c.update(cfg or {})
    mode = c['mode']
    dts = pd.DatetimeIndex(sorted(pd.to_datetime(list(dates))))
    code_arr = np.asarray(list(pd.Index(codes).astype(str)), dtype=object)
    n_d, n_c = len(dts), len(code_arr)
    cols = pd.Index(code_arr, dtype='object')
    if fin is None or len(fin) == 0 or n_d == 0 or n_c == 0:
        empty = pd.DataFrame(False, index=dts, columns=cols)
        return (empty, {}) if return_diag else empty

    f = _prepare_fin(fin, list(code_arr), int(c['max_report_age_days']), cash_basis=c['cash_basis'])
    if f is None:
        empty = pd.DataFrame(False, index=dts, columns=cols)
        return (empty, {}) if return_diag else empty

    # 每格取「notice_date < T 的最新 report_date」对应的财报行索引
    rep_idx = np.full((n_d, n_c), -1, dtype=np.int32)
    date_ns = dts.to_numpy(dtype='datetime64[ns]')
    all_idx = np.arange(n_d)
    col_map = {c: j for j, c in enumerate(code_arr)}
    for code, g in f.groupby('order_book_id', sort=False):
        j = col_map.get(code)
        if j is None:
            continue
        reps = g['report_date'].to_numpy(dtype='datetime64[ns]')
        notices = g['notice_eff'].to_numpy(dtype='datetime64[ns]')
        rows = g.index.to_numpy(dtype=np.int32)
        filled = np.zeros(n_d, dtype=bool)
        for k in np.argsort(reps)[::-1]:
            e = int(np.searchsorted(date_ns, notices[k], side='right'))
            if e >= n_d:
                continue
            free = ~filled[e:]
            if not free.any():
                continue
            idxs = all_idx[e:][free]
            age_days = (date_ns[idxs] - reps[k]) / np.timedelta64(1, 'D')
            ok_row = idxs[age_days <= int(c['max_report_age_days'])]
            rep_idx[ok_row, j] = rows[k]
            filled[e:] = True

    has = rep_idx >= 0
    roe = np.full((n_d, n_c), np.nan, dtype=np.float32)
    dr = np.full((n_d, n_c), np.nan, dtype=np.float32)
    cr = np.full((n_d, n_c), np.nan, dtype=np.float32)
    dpos = np.zeros((n_d, n_c), dtype=bool)
    cpos = np.zeros((n_d, n_c), dtype=bool)
    ppos = np.zeros((n_d, n_c), dtype=bool)
    ii, jj = np.nonzero(has)
    src = rep_idx[ii, jj]
    roe[ii, jj] = f['roe_ann'].to_numpy(dtype=np.float32)[src]
    dr[ii, jj] = f['deduct_ratio'].to_numpy(dtype=np.float32)[src]
    cr[ii, jj] = f['cash_ratio'].to_numpy(dtype=np.float32)[src]
    if c['cash_basis'] == 'ttm' and int(c['cash_min_periods']) > 1:
        cr_lag1 = np.full((n_d, n_c), np.nan, dtype=np.float32)
        cr_lag2 = np.full((n_d, n_c), np.nan, dtype=np.float32)
        for lag, arr in ((1, cr_lag1), (2, cr_lag2)):
            s1 = src - lag
            good = s1 >= 0
            good[good] = (f['order_book_id'].to_numpy(dtype=object)[s1[good]] ==
                          f['order_book_id'].to_numpy(dtype=object)[src[good]])
            arr[ii[good], jj[good]] = f['cash_ratio'].to_numpy(dtype=np.float32)[s1[good]]
    dpos[ii, jj] = f['deduct'].to_numpy(dtype=np.float32)[src] > 0
    cpos[ii, jj] = f['ocf'].to_numpy(dtype=np.float32)[src] > 0
    ppos[ii, jj] = f['nprofit'].to_numpy(dtype=np.float32)[src] > 0

    if ind_grp is None:
        ind_grp = load_industry_group_table(dts, code_arr)
    # 按决策日期对齐市值矩阵：回测传入全量决策日，单日/子集调用时也能保持 (n_d, n_c) 形状
    tier = mcap_tier_table(mcap_by_date.reindex(dts), code_arr)
    t = float(c['tightness'])

    # 默认阈值矩阵（基础模式）
    thr_roe = np.full((n_d, n_c), float(c['min_roe']) * t, dtype=np.float32)
    thr_ded = np.full((n_d, n_c), float(c['min_deduct']), dtype=np.float32)
    thr_cash = np.full((n_d, n_c), float(c['min_cash']) if c['min_cash'] is not None else np.nan,
                       dtype=np.float32)
    exempt = np.zeros((n_d, n_c), dtype=bool)

    if mode == 'base':
        thr_roe.fill(float(FIN_CFG['min_annualized_roe']))
        thr_ded.fill(0.0)
        thr_cash.fill(np.nan)
        exempt[:] = True
    elif mode in ('industry', 'scenario'):
        for gname, gid in GROUP_IDX.items():
            gm = ind_grp == gid
            if mode == 'industry':
                base = INDUSTRY_BASE[gname]
                thr_roe[gm] = base['roe'] * t
                thr_ded[gm] = base['deduct']
                if base['cash'] is None:
                    exempt[gm] = True
                else:
                    thr_cash[gm] = base['cash']
            else:
                for tid in (1, 2, 3):
                    m = gm & (tier == tid)
                    th = scenario_thresholds(gname, tid, t)
                    thr_roe[m] = th['roe']
                    thr_ded[m] = th['deduct']
                    if th['cash'] is None:
                        exempt[m] = True
                    else:
                        thr_cash[m] = th['cash']
    # mode == 'mcap' 仅用 TIER_ADJ 作用于统一阈值
    elif mode == 'mcap':
        for tid in (1, 2, 3):
            m = tier == tid
            adj = TIER_ADJ[tid]
            thr_roe[m] = float(c['min_roe']) * adj['roe_mul'] * t
            thr_ded[m] = min(0.95, float(c['min_deduct']) + adj['deduct_add'] * t)
            thr_cash[m] = float(c['min_cash']) + adj['cash_add'] * t
    elif mode == 'redflag':
        # 轻量排雷：三正（ROE>0、扣非>0、经营现金流>0），无比率门槛、不分档
        thr_roe.fill(0.0)
        thr_ded.fill(np.nan)
        thr_cash.fill(np.nan)
        c['require_cash_positive'] = True
    elif mode == 'redflag_tier':
        # 分档排雷：小盘加扣非/现金比率下限，中盘仅三正，大盘豁免现金流、金融豁免现金流
        for tid, roe0, ded0, cash0 in [(1, 0.02, 0.50, 0.30),
                                        (2, 0.00, np.nan, np.nan),
                                        (3, 0.00, np.nan, np.nan)]:
            m = tier == tid
            thr_roe[m] = roe0 * t
            thr_ded[m] = ded0
            thr_cash[m] = cash0
        exempt[tier == 3] = True
        c['require_cash_positive'] = True
    if c['fin_exempt_cash'] or c['ignore_cash']:
        exempt |= (ind_grp == GROUP_IDX['FIN'])
    if c['ignore_cash']:
        exempt[:] = True
    if c['ignore_deduct']:
        thr_ded.fill(np.nan)

    ok_roe = has & (roe >= thr_roe)
    ok_profit = has & ppos
    ok_ded = (~bool(c['require_deduct_positive'])) | dpos
    ok_ded &= (~has) | np.isnan(thr_ded) | (dr >= thr_ded)
    def _group_pct(arr: np.ndarray) -> np.ndarray:
        # 行业内相对分位：按每个决策日、每个行业组截面计算现金含量排名分位，
        # 剥离「高现金含量 = 公用/消费/大盘」的行业与风格 tilt。
        rel = np.full((n_d, n_c), np.nan, dtype=np.float32)
        for gid in list(GROUP_IDX.values()) + [0]:
            gm = ind_grp == gid
            if not gm.any():
                continue
            vals = np.where(gm, arr, np.nan)
            rk = pd.DataFrame(vals).rank(axis=1, pct=True).to_numpy(dtype=np.float32)
            rel[gm] = rk[gm]
        return rel

    if bool(c['cash_rel_group']):
        cash_pass = _group_pct(cr) >= float(c['cash_rel_q'])
        # 连续达标期数同样按各期所属行业内分位判定
        for lag in range(1, min(int(c['cash_min_periods']), 3)):
            prev = cr_lag1 if lag == 1 else cr_lag2
            cash_pass &= (_group_pct(prev) >= float(c['cash_rel_q']))
    else:
        cash_pass = np.isnan(thr_cash) | (cr >= thr_cash)
        for lag in range(1, min(int(c['cash_min_periods']), 3)):
            prev = cr_lag1 if lag == 1 else cr_lag2
            cash_pass &= (np.isnan(thr_cash) | (prev >= thr_cash))
    ok_cash = exempt | (~has) | cash_pass
    if bool(c['require_cash_positive']):
        ok_cash &= (~exempt) | cpos
    mat = has & ok_profit & ok_roe & ok_ded & ok_cash
    out = pd.DataFrame(mat, index=dts, columns=cols)

    if not return_diag:
        return out
    diag = {
        'has_fin': float(has.mean()), 'pass': float(mat.mean()),
        'fail_roe': float((has & ~ok_roe).mean()),
        'fail_deduct': float((has & ~ok_ded).mean()),
        'fail_cash': float((has & ~ok_cash).mean()),
        'fail_profit': float((has & ~ok_profit).mean()),
        'by_group': {g: float(mat[ind_grp == gid].mean()) if (ind_grp == gid).any() else np.nan
                     for g, gid in GROUP_IDX.items()},
        'by_tier': {TIER_NAMES[tid]: float(mat[tier == tid].mean()) if (tier == tid).any() else np.nan
                    for tid in (1, 2, 3)},
    }
    return out, diag
