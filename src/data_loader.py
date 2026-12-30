"""
数据下载与对齐模块（免费数据源版，无需付费账号 / Token）
功能：
1. 从免费公开数据源下载 A 股量价、估值、行业、市值、股票列表等数据
   - 日线行情（不复权 + 前复权）、换手率、流通股本：新浪财经（AKShare stock_zh_a_hist_sina）
   - 账面市值比 BM：百度股市通市净率（AKShare stock_zh_valuation_baidu）→ BM = 1 / PB
   - 行业分类：申万宏源行业分类历史（AKShare stock_industry_clf_hist_sw，含计入日期）
   - 股票列表（含已退市）：上交所 / 深交所 / 北交所官网列表（AKShare）
   - 交易日历：新浪财经（AKShare calendar_trade_date_hist_sina）
   - 退市股流通股本兜底：腾讯证券日线（AKShare stock_zh_a_hist_tx，用 成交量 / 换手率 推算）
   - 财报财务质量：东方财富业绩报表（RPT_LICO_FN_CPD），按报告期批量拉取 归母净利润 /
     加权 ROE / 公告日 NOTICE_DATE，满足按公告日 point-in-time 生效的硬过滤需求
2. 对齐所有面板数据的列（股票代码）和行（交易日期）
3. 写入 DuckDB 数据库（src/storage.py：bars / instruments / industry_history / financials 表），
   分块下载缓存保留在 data/cache/ 下（支持断点续传）
4. 增量更新：``update_market_data`` 仅下载库内最后交易日之后的窗口行情（新上市股票下载全量），
   复权基准变化通过 adjust_scale 记录、不重写历史行，详见函数说明
"""

import os
import sys
import glob
import shutil
import time
import json
import random
import hashlib
import datetime
import warnings

import numpy as np
import pandas as pd

try:
    from src.config import START_DATE, END_DATE, CACHE_DIR, DB_PATH
    from src.storage import DataStore
except ImportError:  # 允许直接运行 python src/data_loader.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import START_DATE, END_DATE, CACHE_DIR, DB_PATH
    from src.storage import DataStore

import akshare as ak

warnings.filterwarnings('ignore', category=FutureWarning)
warnings.filterwarnings('ignore', message='.*新浪财经没有.*股本数据.*')


def _patch_requests_timeout(connect=10, read=45):
    """AKShare 部分接口未显式设置超时；注入默认超时避免云端单线程永久挂起。"""
    try:
        import requests
    except ImportError:
        return
    if getattr(requests.Session.request, '_quant_timeout_patched', False):
        return
    orig_request = requests.Session.request

    def request_with_timeout(self, method, url, **kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = (connect, read)
        return orig_request(self, method, url, **kwargs)

    request_with_timeout._quant_timeout_patched = True
    requests.Session.request = request_with_timeout


_patch_requests_timeout()

# ---------------------------------------------------------------------------
# 下载参数
# ---------------------------------------------------------------------------
CHUNK_SIZE = 20          # 每个缓存分块包含的股票数（更细粒度，缩短尾块与断点续传损失）
MAX_WORKERS = int(os.environ.get('DOWNLOAD_WORKERS', '8'))   # 外层股票并发；每只内部 3 路并行，总在途约 24 请求
RETRY_TIMES = 4          # 单个接口重试次数
RETRY_WAIT = 1.5         # 重试基础等待秒数（指数退避）
PB_INDICATOR = '市净率'   # 百度股市通估值指标

# 分块缓存列（价格 / 量价类，长表）
PRICE_COLUMNS = [
    'code', 'date', 'open', 'high', 'low', 'close',
    'open_qfq', 'high_qfq', 'low_qfq', 'close_qfq',
    'volume', 'amount', 'outstanding_share', 'turnover',
]


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _to_yyyymmdd(date):
    """将 str / date / Timestamp 统一为 'YYYYMMDD' 字符串。"""
    if isinstance(date, str):
        return date.replace('-', '')
    if isinstance(date, (datetime.date, datetime.datetime, pd.Timestamp)):
        return pd.Timestamp(date).strftime('%Y%m%d')
    raise TypeError(f'不支持的日期类型: {type(date)}')


def _sina_symbol(code):
    """6 位股票代码 → 带市场前缀的新浪/腾讯代码（sh/sz/bj）。"""
    if code.startswith('6'):
        return f'sh{code}'
    if code.startswith(('0', '3')):
        return f'sz{code}'
    return f'bj{code}'


def _retry(func, *args, tries=RETRY_TIMES, wait=RETRY_WAIT, **kwargs):
    """带指数退避的接口重试。"""
    last_err = None
    for i in range(tries):
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(wait * (2 ** i) + random.random() * 0.5)
    raise last_err


# ---------------------------------------------------------------------------
# 交易日历 / 股票列表
# ---------------------------------------------------------------------------
def get_trading_dates(start_date, end_date):
    """获取区间内的交易日列表（pd.Timestamp）。数据源：新浪财经交易日历。"""
    cal = _retry(ak.calendar_trade_date_hist_sina)
    days = pd.to_datetime(cal['trade_date'])
    mask = (days >= pd.Timestamp(start_date)) & (days <= pd.Timestamp(end_date))
    return pd.DatetimeIndex(sorted(days[mask].unique()))


def _normalize_code(series):
    return series.astype(str).str.strip().str.zfill(6)


def _fetch_instruments(start_date, end_date):
    """
    构建股票列表（含已退市），数据来源为交易所官网列表。
    返回 DataFrame：order_book_id, code_name, exchange, board, listed_date, delisted_date, status
    只保留 [start_date, end_date] 区间内曾上市交易的 A 股。
    """
    print('获取股票列表（交易所官网列表）...')
    frames = []

    def add(df, code_col, name_col, ipo_col, out_col, exchange, board):
        out = pd.DataFrame({
            'order_book_id': _normalize_code(df[code_col]),
            'code_name': df[name_col].astype(str).str.replace(r'\s+', '', regex=True),
            'exchange': exchange,
            'board': board,
            'listed_date': pd.to_datetime(df[ipo_col], errors='coerce'),
        })
        if out_col is not None and out_col in df.columns:
            out['delisted_date'] = pd.to_datetime(df[out_col], errors='coerce')
        else:
            out['delisted_date'] = pd.NaT
        frames.append(out)

    # 上交所：主板A股 + 科创板
    sh_main = _retry(ak.stock_info_sh_name_code, symbol='主板A股')
    add(sh_main, '证券代码', '证券简称', '上市日期', None, 'sh', '主板')
    sh_star = _retry(ak.stock_info_sh_name_code, symbol='科创板')
    add(sh_star, '证券代码', '证券简称', '上市日期', None, 'sh', '科创板')

    # 深交所：A股列表（主板 + 创业板）
    sz_a = _retry(ak.stock_info_sz_name_code, symbol='A股列表')
    add(sz_a, 'A股代码', 'A股简称', 'A股上市日期', None, 'sz', '深交所A股')

    # 北交所
    bj = _retry(ak.stock_info_bj_name_code)
    add(bj, '证券代码', '证券简称', '上市日期', None, 'bj', '北交所')

    # 已退市 / 暂停上市（上交所、深交所）
    try:
        sh_del = _retry(ak.stock_info_sh_delist, symbol='全部')
        sh_del = sh_del[sh_del['公司代码'].astype(str).str.match(r'^(60|68)\d{4}$')]
        add(sh_del, '公司代码', '公司简称', '上市日期', '暂停上市日期', 'sh', '退市')
    except Exception as e:  # noqa: BLE001
        print(f'  警告：获取上交所退市列表失败：{e}')

    try:
        for symbol in ['终止上市公司', '暂停上市公司']:
            try:
                sz_del = _retry(ak.stock_info_sz_delist, symbol=symbol)
            except Exception:  # noqa: BLE001
                continue
            if sz_del is None or sz_del.empty:
                continue
            code_col = '证券代码' if '证券代码' in sz_del.columns else sz_del.columns[0]
            sz_del = sz_del[sz_del[code_col].astype(str).str.match(r'^(00|30)\d{4}$')]
            date_col = '终止上市日期' if '终止上市日期' in sz_del.columns else sz_del.columns[-1]
            add(sz_del, code_col, '证券简称', '上市日期', date_col, 'sz', '退市')
    except Exception as e:  # noqa: BLE001
        print(f'  警告：获取深交所退市列表失败：{e}')

    inst = pd.concat(frames, ignore_index=True)
    inst = inst.drop_duplicates(subset=['order_book_id'], keep='first')

    # 只保留区间内曾经上市过的股票
    start_ts, end_ts = pd.Timestamp(start_date), pd.Timestamp(end_date)
    overlap = (inst['listed_date'] <= end_ts) & (
        inst['delisted_date'].isna() | (inst['delisted_date'] >= start_ts)
    )
    inst = inst[overlap].copy()
    inst['delisted_date'] = inst['delisted_date'].fillna(pd.NaT)
    inst['status'] = np.where(inst['delisted_date'].isna(), 'Active', 'Delisted')
    inst = inst.sort_values('order_book_id').reset_index(drop=True)
    print(f'  共 {len(inst)} 只股票（其中已退市/暂停上市 {int((inst["status"] == "Delisted").sum())} 只）。')
    return inst


# ---------------------------------------------------------------------------
# 行业分类（申万宏源历史行业分类，一次性全量 + 本地缓存兜底）
# ---------------------------------------------------------------------------
INDUSTRY_CACHE_FILE = os.path.join(CACHE_DIR, 'industry_history.parquet')
INDUSTRY_COLUMNS = ['order_book_id', 'start_date', 'industry_code', 'industry']
INDUSTRY_TIMEOUT = (10, 20)   # (connect, read) 秒；显式收紧 AKShare 默认 (10, 60)
INDUSTRY_RETRIES = 2          # 静态 xls 文件，失败时快速回退缓存，不长时间阻塞增量更新


def _load_industry_cache():
    """读取本地申万行业分类缓存；缺失、为空或列不匹配时返回 None。"""
    if not os.path.exists(INDUSTRY_CACHE_FILE):
        return None
    try:
        df = pd.read_parquet(INDUSTRY_CACHE_FILE)
        if df.empty or not set(INDUSTRY_COLUMNS).issubset(df.columns):
            return None
        return df[INDUSTRY_COLUMNS].reset_index(drop=True)
    except Exception as e:  # noqa: BLE001
        print(f'  警告：读取申万行业缓存失败（{e}）')
        return None


def _save_industry_cache(df):
    """原子写入申万行业分类缓存；写入失败仅告警，不影响主流程。"""
    try:
        os.makedirs(os.path.dirname(INDUSTRY_CACHE_FILE), exist_ok=True)
        tmp = INDUSTRY_CACHE_FILE + '.tmp'
        df[INDUSTRY_COLUMNS].to_parquet(tmp, index=False)
        os.replace(tmp, INDUSTRY_CACHE_FILE)
    except Exception as e:  # noqa: BLE001
        print(f'  警告：写入申万行业缓存失败（{e}）')


def _fetch_industry_history():
    """
    获取申万行业分类历史（含计入日期，可做时点还原）。
    返回 DataFrame：order_book_id, start_date, industry_code, industry
    其中 industry 取行业代码前两位，作为申万一级口径的分组标签。

    成功时原子写入 data/cache/industry_history.parquet；上游超时/失败时回退本地缓存，
    缓存也不可用时返回空表（调用方跳过写库，保留库内已有行业表，不会清空或标“未知”）。
    """
    print('获取行业分类（申万宏源-全部行业分类历史）...')
    try:
        # AKShare 的 http.Session 经 _apply_defaults 填入 config.timeout=(10, 60)，
        # 本模块的 _patch_requests_timeout 只补 None，因此这里临时收紧超时。
        ak_http = None
        try:
            from akshare.utils import http as ak_http
            old_timeout = ak_http.config.timeout
            ak_http.config.timeout = INDUSTRY_TIMEOUT
        except Exception:  # noqa: BLE001
            ak_http = None
        try:
            df = _retry(ak.stock_industry_clf_hist_sw, tries=INDUSTRY_RETRIES)
        finally:
            if ak_http is not None:
                ak_http.config.timeout = old_timeout

        if df is None or df.empty:
            raise RuntimeError('申万行业分类数据为空')
        out = pd.DataFrame({
            'order_book_id': df['symbol'].astype(str).str.strip().str.zfill(6),
            'start_date': pd.to_datetime(df['start_date'], errors='coerce'),
            'industry_code': df['industry_code'].astype(str),
        }).dropna(subset=['start_date'])
        out['industry'] = out['industry_code'].str[:2]  # 一级分组标签
        out = (out.drop_duplicates(subset=['order_book_id', 'start_date'], keep='last')
                  [INDUSTRY_COLUMNS].reset_index(drop=True))
        if out.empty:
            raise RuntimeError('申万行业分类清洗后为空')
        _save_industry_cache(out)
        print(f'  获取到 {out["order_book_id"].nunique()} 只股票、{out.shape[0]} 条行业变更记录（已缓存）。')
        return out
    except Exception as e:  # noqa: BLE001
        cached = _load_industry_cache()
        if cached is not None:
            print(f'  警告：申万行业分类获取失败（{e}），回退本地缓存 '
                  f'{os.path.basename(INDUSTRY_CACHE_FILE)}（{len(cached)} 条），本次不更新行业表。')
            return cached
        print(f'  警告：申万行业分类获取失败（{e}），且无可用缓存，行业表保持库内原值。')
        return pd.DataFrame(columns=INDUSTRY_COLUMNS)


# ---------------------------------------------------------------------------
# 单只股票数据下载
# ---------------------------------------------------------------------------
def _fetch_one(code, start_c, end_c):
    """
    下载单只股票的全部原始数据。
    返回 (price_df, pb_df, err_msg)
    """
    sym = _sina_symbol(code)

    # 三路接口互不依赖，并发拉取以摊薄网络 RTT（增量更新 5000+ 只时收益显著）
    from concurrent.futures import ThreadPoolExecutor

    def _get_raw():
        try:
            return _retry(ak.stock_zh_a_hist_sina, symbol=sym,
                          start_date=start_c, end_date=end_c, adjust='')
        except Exception:  # noqa: BLE001
            return None

    def _get_qfq():
        try:
            return _retry(ak.stock_zh_a_hist_sina, symbol=sym,
                          start_date=start_c, end_date=end_c, adjust='qfq')
        except Exception:  # noqa: BLE001
            return None

    def _get_pb():
        try:
            pb_raw = _retry(ak.stock_zh_valuation_baidu, symbol=code,
                            indicator=PB_INDICATOR, period='全部', tries=3)
            if pb_raw is None or pb_raw.empty:
                return None
            pb_df = pd.DataFrame({
                'date': pd.to_datetime(pb_raw['date']),
                'pb': pd.to_numeric(pb_raw['value'], errors='coerce'),
            }).dropna()
            pb_df = pb_df[(pb_df['date'] >= pd.Timestamp(start_c)) &
                          (pb_df['date'] <= pd.Timestamp(end_c))]
            pb_df = pb_df.drop_duplicates('date').sort_values('date').reset_index(drop=True)
            if pb_df.empty:
                return None
            pb_df.insert(0, 'code', code)
            return pb_df
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_raw = ex.submit(_get_raw)
        f_qfq = ex.submit(_get_qfq)
        f_pb = ex.submit(_get_pb)
        raw = f_raw.result()
        qfq_sina = f_qfq.result()
        pb_df = f_pb.result()

    # 1) 不复权日线：含成交量、成交额、流通股本、换手率
    use_tx = raw is None or raw.empty
    if use_tx:
        # 新浪缺数据的极少数股票（如 CDR 689009）：改用腾讯日线兜底
        raw = _retry(ak.stock_zh_a_hist_tx, symbol=sym, start_date=start_c, end_date=end_c, adjust='')
        if raw is None or raw.empty:
            return None, None, '新浪/腾讯不复权日线均为空'
        raw = raw.copy()
        raw['date'] = pd.to_datetime(raw['date'])
        raw = raw.sort_values('date').reset_index(drop=True)
        for c in ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover']:
            raw[c] = pd.to_numeric(raw[c], errors='coerce')
        # 腾讯不提供流通股本：用 成交量 / 换手率 推算
        os_est = np.where(raw['turnover'] > 0, raw['volume'] / raw['turnover'], np.nan)
        raw['outstanding_share'] = os_est

    raw = raw.copy()
    raw['date'] = pd.to_datetime(raw['date'])
    raw = raw.sort_values('date')
    for c in ['open', 'high', 'low', 'close', 'volume', 'amount', 'outstanding_share', 'turnover']:
        if c not in raw.columns:
            raw[c] = np.nan
        raw[c] = pd.to_numeric(raw[c], errors='coerce')

    # 2) 前复权日线（用于价格类因子）
    qfq = None if use_tx else qfq_sina
    if qfq is None or qfq.empty:
        qfq = _retry(ak.stock_zh_a_hist_tx, symbol=sym, start_date=start_c, end_date=end_c, adjust='qfq')
        if qfq is None or qfq.empty:
            return None, None, '前复权日线为空'
    qfq = qfq.copy()
    qfq['date'] = pd.to_datetime(qfq['date'])
    for c in ['open', 'high', 'low', 'close']:
        qfq[c] = pd.to_numeric(qfq[c], errors='coerce')
    qfq = qfq[['date', 'open', 'high', 'low', 'close']].rename(
        columns={'open': 'open_qfq', 'high': 'high_qfq', 'low': 'low_qfq', 'close': 'close_qfq'}
    )

    df = raw[['date', 'open', 'high', 'low', 'close', 'volume', 'amount',
              'outstanding_share', 'turnover']].merge(qfq, on='date', how='left')

    # 3) 退市股新浪无股本/换手率数据：用腾讯日线 成交量/换手率 推算流通股本，并反推换手率
    if df['outstanding_share'].isna().all():
        try:
            tx = _retry(ak.stock_zh_a_hist_tx, symbol=sym, start_date=start_c, end_date=end_c, adjust='')
            if tx is not None and not tx.empty:
                tx = tx.copy()
                tx['date'] = pd.to_datetime(tx['date'])
                tx['volume'] = pd.to_numeric(tx['volume'], errors='coerce')
                tx['turnover'] = pd.to_numeric(tx['turnover'], errors='coerce')
                tx = tx[(tx['turnover'] > 0) & (tx['volume'] > 0)]
                tx['_os'] = tx['volume'] / tx['turnover']
                tx = tx.groupby('date')['_os'].median()
                df['outstanding_share'] = df['outstanding_share'].fillna(df['date'].map(tx))
        except Exception:  # noqa: BLE001
            pass
    # 用 成交量/流通股本 补齐缺失的换手率（小数口径）
    os_valid = df['outstanding_share'].where(df['outstanding_share'] > 0)
    df['turnover'] = df['turnover'].fillna(df['volume'] / os_valid)

    # 4) 市净率 pb_df 已在三路并发阶段获取（百度股市通，周/双周频历史数据）
    df.insert(0, 'code', code)
    return df.reset_index(drop=True), pb_df, None


def _fetch_one_safe(code, start_c, end_c):
    try:
        return code, _fetch_one(code, start_c, end_c)
    except Exception as e:  # noqa: BLE001
        return code, (None, None, f'{type(e).__name__}: {e}')


# ---------------------------------------------------------------------------
# 分块下载（带本地缓存，可断点续传）
# ---------------------------------------------------------------------------
def _download_chunks(codes, start_date, end_date, cache_dir):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    start_c, end_c = _to_yyyymmdd(start_date), _to_yyyymmdd(end_date)
    price_dir = os.path.join(cache_dir, 'price')
    pb_dir = os.path.join(cache_dir, 'pb')
    os.makedirs(price_dir, exist_ok=True)
    os.makedirs(pb_dir, exist_ok=True)

    chunks = [codes[i:i + CHUNK_SIZE] for i in range(0, len(codes), CHUNK_SIZE)]
    n_chunks = len(chunks)
    failed_all = []
    t_all = time.time()
    done_cached = 0

    for ci, chunk in enumerate(chunks):
        pfile = os.path.join(price_dir, f'chunk_{ci:04d}.parquet')
        bfile = os.path.join(pb_dir, f'chunk_{ci:04d}.parquet')
        if os.path.exists(pfile) and os.path.exists(bfile):
            done_cached += 1
            continue

        t0 = time.time()
        price_parts, pb_parts, failed = [], [], []
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            futs = [ex.submit(_fetch_one_safe, code, start_c, end_c) for code in chunk]
            for fut in as_completed(futs):
                code, (df, pb_df, err) = fut.result()
                if err:
                    failed.append((code, err))
                    continue
                if df is not None and len(df):
                    price_parts.append(df)
                if pb_df is not None and len(pb_df):
                    pb_parts.append(pb_df)

        price_df = (pd.concat(price_parts, ignore_index=True) if price_parts
                    else pd.DataFrame(columns=PRICE_COLUMNS))
        pb_df_all = (pd.concat(pb_parts, ignore_index=True) if pb_parts
                     else pd.DataFrame(columns=['code', 'date', 'pb']))
        price_df.to_parquet(pfile, index=False)
        pb_df_all.to_parquet(bfile, index=False)

        if failed:
            failed_all.extend(failed)
            with open(os.path.join(cache_dir, 'failed_codes.txt'), 'a', encoding='utf-8') as f:
                for code, err in failed:
                    f.write(f'{code}\t{err}\n')

        elapsed = time.time() - t_all
        n_done = ci + 1 - done_cached
        eta = elapsed / max(n_done, 1) * (n_chunks - ci - 1)
        print(f'  [chunk {ci + 1}/{n_chunks}] {len(chunk)} 只股票, 本块 {time.time() - t0:.1f}s, '
              f'失败 {len(failed)}, 已用 {elapsed / 60:.1f}min, 预计剩余 {eta / 60:.1f}min', flush=True)

    if failed_all:
        print(f'  注意：共有 {len(failed_all)} 只股票下载失败，详见 {cache_dir}/failed_codes.txt')
    return failed_all


# ---------------------------------------------------------------------------
# 面板组装
# ---------------------------------------------------------------------------
def _assemble_panels(codes, trade_dates, cache_dir):
    """
    读取分块缓存，组装成宽表面板（index=交易日，columns=股票代码）并返回（不落盘）。
    面板：open/high/low/close(前复权)、volume、amount、turnover_rate(%)、market_cap、bm
    行业面板不在此构建，而是由 DuckDB 中的 industry_history 在读取时按计入日期时点还原。
    """
    print('组装面板数据...')
    n_d, n_c = len(trade_dates), len(codes)
    date_idx = pd.DatetimeIndex(trade_dates)
    col_pos = pd.Index(codes)
    date_pos = pd.Series(np.arange(n_d), index=date_idx)

    def new_mat():
        return np.full((n_d, n_c), np.nan, dtype=np.float32)

    mats = {k: new_mat() for k in
            ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate',
             'market_cap', 'close_raw', 'pb']}

    price_dir = os.path.join(cache_dir, 'price')
    pb_dir = os.path.join(cache_dir, 'pb')
    files = sorted(f for f in os.listdir(price_dir) if f.endswith('.parquet'))
    n_files = len(files)

    for fi, fn in enumerate(files):
        pdf = pd.read_parquet(os.path.join(price_dir, fn))
        if pdf.empty:
            continue
        pdf['date'] = pd.to_datetime(pdf['date'])
        pdf = pdf[pdf['date'].isin(date_pos.index)]
        rows = date_pos.reindex(pdf['date']).to_numpy()
        cols = col_pos.get_indexer(pdf['code'].to_numpy())
        ok = (rows >= 0) & (cols >= 0)
        rows, cols = rows[ok], cols[ok]
        sub = pdf.loc[ok]

        mats['open'][rows, cols] = sub['open_qfq'].to_numpy(dtype=np.float32)
        mats['high'][rows, cols] = sub['high_qfq'].to_numpy(dtype=np.float32)
        mats['low'][rows, cols] = sub['low_qfq'].to_numpy(dtype=np.float32)
        mats['close'][rows, cols] = sub['close_qfq'].to_numpy(dtype=np.float32)
        mats['volume'][rows, cols] = sub['volume'].to_numpy(dtype=np.float32)
        mats['amount'][rows, cols] = sub['amount'].to_numpy(dtype=np.float32)
        # 新浪换手率为小数（0.008351 = 0.8351%），统一转为百分数口径；
        # 极少数缺失（退市股）用 成交量 / 流通股本 补齐后再乘 100
        turn = sub['turnover'].to_numpy(dtype=np.float64)
        vol = sub['volume'].to_numpy(dtype=np.float64)
        os_arr = sub['outstanding_share'].to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            turn_fill = np.where(os_arr > 0, vol / os_arr, np.nan)
        turn = np.where(np.isnan(turn), turn_fill, turn)
        mats['turnover_rate'][rows, cols] = (turn * 100).astype(np.float32)
        # 流通市值 = 流通股本 × 不复权收盘价
        mcap = sub['outstanding_share'].to_numpy(dtype=np.float64) * sub['close'].to_numpy(dtype=np.float64)
        mats['market_cap'][rows, cols] = mcap.astype(np.float32)
        mats['close_raw'][rows, cols] = sub['close'].to_numpy(dtype=np.float32)

        # 市净率：按交易日向前填充（百度估值数据为周/双周频）
        bfile = os.path.join(pb_dir, fn)
        if os.path.exists(bfile):
            bdf = pd.read_parquet(bfile)
            if not bdf.empty:
                bdf['date'] = pd.to_datetime(bdf['date'])
                for code, g in bdf.groupby('code'):
                    j = col_pos.get_indexer([code])[0]
                    if j < 0:
                        continue
                    s = g.set_index('date')['pb'].astype('float64')
                    s = s[~s.index.duplicated(keep='last')]
                    # 与交易日历合并后前向填充
                    s = s.reindex(s.index.union(date_idx)).sort_index().ffill().reindex(date_idx)
                    mats['pb'][:, j] = s.to_numpy(dtype=np.float32)

        if (fi + 1) % 20 == 0 or fi + 1 == n_files:
            print(f'  已组装 {fi + 1}/{n_files} 个分块', flush=True)

    # 账面市值比 BM = 1 / PB（PB<=0 视为无效）；仅在有行情（未停牌）的交易日保留
    pb = mats.pop('pb')
    bm = np.where(pb > 0, 1.0 / pb, np.nan).astype(np.float32)
    bm[~np.isfinite(mats['close'])] = np.nan
    mats.pop('close_raw')

    panels = {}
    for key in ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate', 'market_cap']:
        panels[key] = pd.DataFrame(mats[key], index=date_idx, columns=col_pos)
    panels['bm'] = pd.DataFrame(bm, index=date_idx, columns=col_pos)

    # 按列名排序（与原 rqdatac 版本 align_dataframes 的行为保持一致）
    sorted_cols = sorted(panels['close'].columns.tolist())
    panels = {k: v.reindex(columns=sorted_cols) for k, v in panels.items()}
    return panels


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def download_and_save_all_data(start_date=START_DATE, end_date=END_DATE, db_path=DB_PATH):
    """
    主函数：下载所有数据、对齐面板并写入 DuckDB。
    参数：
        start_date, end_date: 起止日期（str 或 date）
        db_path: DuckDB 数据库路径（默认 config.DB_PATH = data/market.duckdb）
    """
    tag = f'{_to_yyyymmdd(start_date)}_{_to_yyyymmdd(end_date)}'
    cache_dir = os.path.join(CACHE_DIR, tag)
    os.makedirs(cache_dir, exist_ok=True)

    # 1) 交易日历
    print('获取交易日历...')
    trade_dates = get_trading_dates(start_date, end_date)
    print(f'  交易日数量：{len(trade_dates)}')

    # 2) 股票列表（含退市）
    inst = _fetch_instruments(start_date, end_date)
    codes = inst['order_book_id'].tolist()

    # 3) 行业分类历史（申万宏源，含计入日期，读取时按日期时点还原）
    industry_long = _fetch_industry_history()

    # 4) 分块下载（带缓存，可断点续传）
    print(f'开始下载 {len(codes)} 只股票的日线 / 估值数据（{MAX_WORKERS} 线程）...')
    _download_chunks(codes, start_date, end_date, cache_dir)

    # 5) 组装面板
    panels = _assemble_panels(codes, trade_dates, cache_dir)

    # 6) 写入 DuckDB（维度表 + bars，均为整体替换、原子更新）
    print('\n写入 DuckDB 数据库...')
    store = DataStore(db_path)
    store.init_schema()
    store.save_instruments(inst)
    print(f'  instruments 表已写入：{len(inst)} 只股票')
    if not industry_long.empty:
        n = store.save_industry_history(industry_long)
        print(f'  industry_history 表已写入：{n} 条行业变更记录')
    store.save_raw_panels(panels, source='akshare')
    store.close()

    # 7) 财报财务质量（按公告日 point-in-time 生效）
    update_financial_data(end_date=end_date, db_path=db_path)

    print('全部数据下载、对齐、入库完成！')
    return db_path


# ---------------------------------------------------------------------------
# 增量更新：行情
# ---------------------------------------------------------------------------
ADJ_LOOKBACK_DAYS = 15   # 已有股票增量窗口的回看自然日数（用于复权对账与 PB 衔接）
ADJ_REL_TOL = 1e-4       # 前复权价变化判定阈值（相对）


def _industry_changed_from(old, new):
    """比较新旧行业历史，返回最早受影响的计入日期（无变化返回 None）。"""
    cols = ['order_book_id', 'start_date', 'industry_code', 'industry']

    def _norm(df):
        out = pd.DataFrame(columns=cols) if df is None or len(df) == 0 else df[cols].copy()
        out['order_book_id'] = out['order_book_id'].astype(str)
        out['start_date'] = pd.to_datetime(out['start_date'], errors='coerce')
        out['industry_code'] = out['industry_code'].astype(str)
        out['industry'] = out['industry'].astype(str)
        return out

    o, n = _norm(old), _norm(new)
    if o.empty and n.empty:
        return None
    m = o.merge(n, on=['order_book_id', 'start_date'], how='outer',
                suffixes=('_o', '_n'), indicator=True)
    diff = m[(m['_merge'] != 'both') |
             (m['industry_code_o'].fillna('') != m['industry_code_n'].fillna('')) |
             (m['industry_o'].fillna('') != m['industry_n'].fillna(''))]
    if diff.empty:
        return None
    return pd.Timestamp(diff['start_date'].min())


def _build_panels_from_frames(price_data, pb_data, codes, trade_dates,
                              row_scale=None, bm_seed=None, pb_after=None):
    """
    由长表行情 / PB 数据组装宽表面板（增量更新用）。

    参数：
        price_data: 长表 DataFrame 或 DataFrame 列表（列需含 PRICE_COLUMNS）
        pb_data: 长表 DataFrame 或 DataFrame 列表（列 code, date, pb）
        codes: 面板列（股票代码）
        trade_dates: 面板行（交易日 DatetimeIndex）
        row_scale: {code: factor}，对前复权 OHLC 乘以该系数（换算为库内复权基准口径）
        bm_seed: 每只股票在面板起始日之前的 BM 种子（用于 PB 前向填充），Series(index=code)
        pb_after: 只采用该日期之后（不含）的 PB 点（较早的点已由 bm_seed 体现）
    返回：
        面板字典 {open, high, low, close, volume, amount, turnover_rate, market_cap, bm}
    """
    date_idx = pd.DatetimeIndex(trade_dates)
    n_d, n_c = len(date_idx), len(codes)
    col_pos = pd.Index(codes)
    date_arr = date_idx.to_numpy(dtype='datetime64[ns]')
    mats = {k: np.full((n_d, n_c), np.nan, dtype=np.float32) for k in
            ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate',
             'market_cap']}

    if isinstance(price_data, pd.DataFrame):
        pdf = price_data
    elif price_data is not None and len(price_data):
        pdf = pd.concat(price_data, ignore_index=True, copy=False)
    else:
        pdf = None

    if pdf is not None and len(pdf) and n_d:
        d_arr = pd.to_datetime(pdf['date']).to_numpy(dtype='datetime64[ns]')
        r = np.searchsorted(date_arr, d_arr)
        np.clip(r, 0, n_d - 1, out=r)
        ok_d = date_arr[r] == d_arr
        c_all = col_pos.get_indexer(pdf['code'].to_numpy())
        ok = ok_d & (c_all >= 0)
        rows = r[ok]
        cols = c_all[ok]
        if row_scale:
            sc_col = np.array([float(row_scale.get(c, 1.0)) for c in codes], dtype=np.float64)
            sc = sc_col[cols]
        else:
            sc = None
        for src, dst in [('open_qfq', 'open'), ('high_qfq', 'high'),
                         ('low_qfq', 'low'), ('close_qfq', 'close')]:
            v = pd.to_numeric(pdf[src], errors='coerce').to_numpy(dtype=np.float64)[ok]
            if sc is not None:
                v = v * sc
            mats[dst][rows, cols] = v.astype(np.float32)
        mats['volume'][rows, cols] = pd.to_numeric(
            pdf['volume'], errors='coerce').to_numpy(dtype=np.float32)[ok]
        mats['amount'][rows, cols] = pd.to_numeric(
            pdf['amount'], errors='coerce').to_numpy(dtype=np.float32)[ok]
        # 换手率统一为百分数口径；缺失时用 成交量 / 流通股本 补齐
        turn = pd.to_numeric(pdf['turnover'], errors='coerce').to_numpy(dtype=np.float64)[ok]
        vol = pd.to_numeric(pdf['volume'], errors='coerce').to_numpy(dtype=np.float64)[ok]
        os_arr = pd.to_numeric(pdf['outstanding_share'], errors='coerce').to_numpy(dtype=np.float64)[ok]
        raw_close = pd.to_numeric(pdf['close'], errors='coerce').to_numpy(dtype=np.float64)[ok]
        with np.errstate(divide='ignore', invalid='ignore'):
            turn_fill = np.where(os_arr > 0, vol / os_arr, np.nan)
        turn = np.where(np.isnan(turn), turn_fill, turn)
        mats['turnover_rate'][rows, cols] = (turn * 100).astype(np.float32)
        # 流通市值 = 流通股本 × 不复权收盘价
        mats['market_cap'][rows, cols] = (os_arr * raw_close).astype(np.float32)

    # PB：向量化填矩阵（首行放 BM 种子）→ 前向填充 → BM = 1 / PB
    pb_mat = np.full((n_d + 1, n_c), np.nan, dtype=np.float64)
    if bm_seed is not None and len(bm_seed):
        seed = bm_seed.reindex(col_pos).to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            pb_mat[0, :] = np.where(seed > 0, 1.0 / seed, np.nan)
    if isinstance(pb_data, pd.DataFrame):
        bdf = pb_data
    elif pb_data is not None and len(pb_data):
        bdf = pd.concat(pb_data, ignore_index=True, copy=False)
    else:
        bdf = None
    if bdf is not None and len(bdf) and n_d:
        bd = pd.to_datetime(bdf['date']).to_numpy(dtype='datetime64[ns]')
        okb = np.ones(len(bdf), dtype=bool)
        if pb_after is not None:
            okb &= bd > np.datetime64(pd.Timestamp(pb_after).normalize())
        # 非交易日的 PB 点向后生效于下一个交易日（与全量构建的前向填充一致）
        rb = np.searchsorted(date_arr, bd, side='left')
        cb = col_pos.get_indexer(bdf['code'].to_numpy())
        okb &= (rb < n_d) & (cb >= 0)
        if okb.any():
            tmp = pd.DataFrame({
                'r': rb[okb], 'c': cb[okb],
                'pb': pd.to_numeric(bdf['pb'], errors='coerce').to_numpy(dtype=np.float64)[okb],
                'd': bd[okb],
            }).dropna(subset=['pb']).sort_values('d', kind='stable')
            tmp = tmp.drop_duplicates(subset=['r', 'c'], keep='last')
            pb_mat[tmp['r'].to_numpy() + 1, tmp['c'].to_numpy()] = tmp['pb'].to_numpy()
    pb_arr = pd.DataFrame(pb_mat).ffill().to_numpy()[1:]
    bm = np.where(pb_arr > 0, 1.0 / pb_arr, np.nan).astype(np.float32)
    bm[~np.isfinite(mats['close'])] = np.nan

    panels = {k: pd.DataFrame(mats[k], index=date_idx, columns=col_pos)
              for k in ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate',
                        'market_cap']}
    panels['bm'] = pd.DataFrame(bm, index=date_idx, columns=col_pos)
    return panels


def _items_signature(items, end_c):
    """一组下载条目（代码 + 起始日期）与结束日期的指纹，用于校验分块缓存是否可复用。"""
    h = hashlib.sha1()
    h.update(str(end_c).encode())
    for code, start_c in items:
        h.update(f'|{code}:{start_c}'.encode())
    return h.hexdigest()


def _download_items(items, end_c, group_dir, workers, label):
    """
    分块下载一组 (code, start_c) 条目，缓存到 group_dir/{price,pb}/chunk_XXXX.parquet（可断点续传）。

    缓存通过 group_dir/manifest.json 中的条目指纹校验：当条目集合（代码列表 / 起始日期 / 结束日期）
    与上次不一致时（例如上次调试只限制了部分股票、或目标日期已变化），自动清空旧分块重新下载，
    避免复用到与本次条目不对应的陈旧分块造成数据缺口。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    price_dir = os.path.join(group_dir, 'price')
    pb_dir = os.path.join(group_dir, 'pb')
    os.makedirs(price_dir, exist_ok=True)
    os.makedirs(pb_dir, exist_ok=True)

    sig = _items_signature(items, end_c)
    manifest_path = os.path.join(group_dir, 'manifest.json')
    old_sig = None
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, encoding='utf-8') as f:
                old_sig = json.load(f).get('signature')
        except Exception:  # noqa: BLE001
            old_sig = None
    if old_sig != sig:
        if old_sig is not None:
            print(f'  [{label}] 缓存条目与本次不一致，清空旧分块后重新下载开始', flush=True)
        for d in (price_dir, pb_dir):
            for fn in os.listdir(d):
                if fn.endswith('.parquet'):
                    os.remove(os.path.join(d, fn))
        failed_txt = os.path.join(group_dir, 'failed_codes.txt')
        if os.path.exists(failed_txt):
            os.remove(failed_txt)
        with open(manifest_path, 'w', encoding='utf-8') as f:
            json.dump({'signature': sig, 'end_c': str(end_c), 'n_items': len(items),
                       'first_items': [f'{c}:{s}' for c, s in items[:5]]},
                      f, ensure_ascii=False)

    chunks = [items[i:i + CHUNK_SIZE] for i in range(0, len(items), CHUNK_SIZE)]
    n_chunks = len(chunks)
    failed_all = []
    t_all = time.time()
    cached = 0
    for ci, chunk in enumerate(chunks):
        pfile = os.path.join(price_dir, f'chunk_{ci:04d}.parquet')
        bfile = os.path.join(pb_dir, f'chunk_{ci:04d}.parquet')
        if os.path.exists(pfile) and os.path.exists(bfile):
            cached += 1
            continue
        t0 = time.time()
        price_parts, pb_parts, failed = [], [], []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_fetch_one_safe, code, start_c, end_c) for code, start_c in chunk]
            for fut in as_completed(futs):
                code, (df, pb_df, err) = fut.result()
                if err:
                    failed.append((code, err))
                    continue
                if df is not None and len(df):
                    price_parts.append(df)
                if pb_df is not None and len(pb_df):
                    pb_parts.append(pb_df)
        price_df = (pd.concat(price_parts, ignore_index=True) if price_parts
                    else pd.DataFrame(columns=PRICE_COLUMNS))
        pb_df_all = (pd.concat(pb_parts, ignore_index=True) if pb_parts
                     else pd.DataFrame(columns=['code', 'date', 'pb']))
        price_df.to_parquet(pfile, index=False)
        pb_df_all.to_parquet(bfile, index=False)
        if failed:
            failed_all.extend(failed)
            with open(os.path.join(group_dir, 'failed_codes.txt'), 'a', encoding='utf-8') as f:
                for code, err in failed:
                    f.write(f'{code}\t{err}\n')
        elapsed = time.time() - t_all
        n_done = ci + 1 - cached
        eta = elapsed / max(n_done, 1) * (n_chunks - ci - 1)
        print(f'  [{label} {ci + 1}/{n_chunks}] {len(chunk)} 只, 本块 {time.time() - t0:.1f}s, '
              f'失败 {len(failed)}, 已用 {elapsed / 60:.1f}min, 预计剩余 {eta / 60:.1f}min',
              flush=True)
    print(f'  [{label}] 分块完成：{n_chunks} 块，缓存命中 {cached} 块'
          f'（{cached / max(n_chunks, 1) * 100:.1f}%），新下载 {n_chunks - cached} 块，'
          f'总用时 {time.time() - t_all:.1f}s', flush=True)
    if failed_all:
        print(f'  注意：{label} 组共有 {len(failed_all)} 只股票下载失败，'
              f'详见 {group_dir}/failed_codes.txt')
    return failed_all


def _load_cached_frames(group_dir):
    """读取 _download_items 的缓存分块，返回 (price_frames, pb_frames)。"""
    price_frames, pb_frames = [], []
    pdir, bdir = os.path.join(group_dir, 'price'), os.path.join(group_dir, 'pb')
    if not os.path.isdir(pdir):
        return price_frames, pb_frames
    for fn in sorted(f for f in os.listdir(pdir) if f.endswith('.parquet')):
        df = pd.read_parquet(os.path.join(pdir, fn))
        if len(df):
            price_frames.append(df)
        bf = os.path.join(bdir, fn)
        if os.path.exists(bf):
            bdf = pd.read_parquet(bf)
            if len(bdf):
                pb_frames.append(bdf)
    return price_frames, pb_frames


def update_market_data(end_date=None, db_path=DB_PATH, max_existing=None, max_new=None,
                       workers=None, verbose=True):
    """
    增量更新行情数据（bars / instruments / industry_history / calendar）。

    流程：
      1. 读取库内最后交易日 last_date，目标区间 (last_date, end_date]（默认 end_date=今天）
      2. 刷新股票列表（识别新上市、新退市）与申万行业分类历史，整体更新维度表
      3. 已有股票：仅下载 [last_date - ADJ_LOOKBACK_DAYS, end_date] 的窗口行情（含重叠日）
         新上市股票：从上市日（或 START_DATE）起全量下载
      4. 复权对账：用重叠日的前复权收盘价与库内存储价比较，得到新的复权归一化系数
         （期间发生除权除息/送转时该系数变化），新交易日行情按新系数换算后入库；
         历史行不重写，读取时由 adjust_scale 统一换算回最新前复权口径
      5. 组装增量面板，事务内追加写入 bars（新上市股票整体替换其历史），更新日历与元信息

    参数：
        end_date: 目标结束日期（str / date / Timestamp），默认今天
        db_path: DuckDB 路径
        max_existing / max_new: 调试用，限制参与更新的已有 / 新上市股票数量
        workers: 并发线程数，默认 MAX_WORKERS
    返回：
        统计信息 dict（updated=False 表示无需更新）
    """
    store = DataStore(db_path)
    try:
        store.init_schema()
        last_ts = store.bar_bounds()[1]
        if last_ts is None:
            raise RuntimeError('bars 表为空：请先执行全量下载 `python -m src.data_loader`')
        last_ts = pd.Timestamp(last_ts).normalize()
        end_ts = (pd.Timestamp(end_date).normalize() if end_date is not None
                  else pd.Timestamp.today().normalize())
        if end_ts <= last_ts:
            if verbose:
                print(f'库内行情已更新至 {last_ts:%Y-%m-%d}，无需增量更新。')
            return {'updated': False, 'last_date': str(last_ts.date()), 'new_dates': 0}

        # 1) 新交易日
        cal_new = get_trading_dates(
            (last_ts + pd.Timedelta(days=1)).strftime('%Y-%m-%d'), end_ts.strftime('%Y-%m-%d'))
        if len(cal_new) == 0:
            if verbose:
                print('区间内没有新的交易日。')
            return {'updated': False, 'last_date': str(last_ts.date()), 'new_dates': 0}
        if verbose:
            print(f'增量行情：库内最后交易日 {last_ts:%Y-%m-%d} → 目标 {end_ts:%Y-%m-%d}，'
                  f'待更新交易日 {len(cal_new)} 个')

        # 2) 股票列表（含新上市 / 新退市）
        inst_old = store.load_instruments()
        old_ids = set(inst_old['order_book_id'])
        inst_new = _fetch_instruments(START_DATE, end_ts)
        new_ids = sorted(set(inst_new['order_book_id']) - old_ids)
        removed = sorted(old_ids - set(inst_new['order_book_id']))
        if removed:
            keep_old = inst_old[inst_old['order_book_id'].isin(removed)]
            inst_new = (pd.concat([inst_new, keep_old], ignore_index=True)
                        .sort_values('order_book_id').reset_index(drop=True))
            print(f'  警告：新列表缺少 {len(removed)} 只旧股票，已保留旧记录：{removed[:10]}')

        # 3) 行业分类历史
        ind_old = store.load_industry_history()
        ind_new = _fetch_industry_history()
        ind_from = _industry_changed_from(ind_old, ind_new)

        # 4) 待更新代码
        listed = inst_new['listed_date']
        delisted = inst_new['delisted_date']
        active = (listed <= end_ts) & (delisted.isna() | (delisted > last_ts))
        exist_ids = sorted(set(inst_new.loc[active, 'order_book_id']) - set(new_ids))
        if max_existing is not None:
            exist_ids = exist_ids[:int(max_existing)]
        if max_new is not None:
            new_ids = new_ids[:int(max_new)]
        if verbose:
            print(f'  已有股票 {len(exist_ids)} 只（窗口回看），'
                  f'新上市股票 {len(new_ids)} 只（全量）')

        # 5) 下载（分块缓存，可断点续传）
        win_start = last_ts - pd.Timedelta(days=ADJ_LOOKBACK_DAYS)
        win_start_c, end_c = _to_yyyymmdd(win_start), _to_yyyymmdd(end_ts)
        cache_dir = os.path.join(CACHE_DIR, f'inc_{last_ts:%Y%m%d}_{end_ts:%Y%m%d}')
        workers = int(workers or MAX_WORKERS)
        print(f'下载已有股票增量窗口 {win_start:%Y-%m-%d} ~ {end_ts:%Y-%m-%d} ...')
        if exist_ids:
            _download_items([(c, win_start_c) for c in exist_ids], end_c,
                            os.path.join(cache_dir, 'existing'), workers, 'exist')
        if new_ids:
            inst_idx = inst_new.set_index('order_book_id')
            new_items = []
            for c in new_ids:
                ld = inst_idx.at[c, 'listed_date']
                s = pd.Timestamp(ld) if pd.notna(ld) else pd.Timestamp(START_DATE)
                s = max(s.normalize(), pd.Timestamp(START_DATE))
                new_items.append((c, _to_yyyymmdd(s)))
            print(f'下载新上市股票全量历史（{len(new_items)} 只）...')
            _download_items(new_items, end_c, os.path.join(cache_dir, 'replace'),
                            workers, 'new')

        # 6) 复权对账：stored_close = 最新前复权 * scale_prev；ratio = stored / fetched = 新 scale
        exist_price, exist_pb = _load_cached_frames(os.path.join(cache_dir, 'existing'))
        exist_price_df = (pd.concat(exist_price, ignore_index=True, copy=False)
                          if exist_price else pd.DataFrame(columns=PRICE_COLUMNS))
        del exist_price
        exist_pb_df = (pd.concat(exist_pb, ignore_index=True, copy=False)
                       if exist_pb else pd.DataFrame(columns=['code', 'date', 'pb']))
        del exist_pb
        con = store.connect()
        stored_close = con.execute(
            'SELECT order_book_id, trade_date, close FROM bars '
            'WHERE trade_date >= CAST(? AS DATE) AND trade_date <= CAST(? AS DATE) '
            'AND close IS NOT NULL', [str(win_start.date()), str(last_ts.date())]).df()
        ratio_map = {}
        if len(exist_price_df) and len(stored_close):
            stored_close['trade_date'] = pd.to_datetime(stored_close['trade_date'])
            pdate = pd.to_datetime(exist_price_df['date'])
            pm = (pdate <= last_ts) & exist_price_df['close_qfq'].notna()
            ep = pd.DataFrame({
                'code': exist_price_df.loc[pm, 'code'].to_numpy(),
                'date': pdate[pm].to_numpy(),
                'close_qfq': exist_price_df.loc[pm, 'close_qfq'].astype(float).to_numpy(),
            })
            m = ep.merge(stored_close, left_on=['code', 'date'],
                         right_on=['order_book_id', 'trade_date'], how='inner')
            if len(m):
                m = m.sort_values(['code', 'date']).drop_duplicates('code', keep='last')
                ratio = (m['close'].astype(float) /
                         m['close_qfq'].astype(float).replace(0, np.nan))
                ratio_map = dict(zip(m['code'], ratio.dropna()))
        # BM 种子：库内最近 90 天内每只股票最后一个非空 BM（PB 前向填充的起点）
        seed_df = con.execute(
            'SELECT order_book_id, arg_max(bm, trade_date) AS bm FROM bars '
            'WHERE trade_date >= CAST(? AS DATE) AND trade_date <= CAST(? AS DATE) '
            'AND bm IS NOT NULL GROUP BY order_book_id',
            [str((last_ts - pd.Timedelta(days=90)).date()), str(last_ts.date())]).df()
        bm_seed = (seed_df.set_index('order_book_id')['bm'].astype(float)
                   if len(seed_df) else None)

        scale_old = store.get_adjust_scale()
        row_scale, new_scales = {}, {}
        adjusted_codes = []
        for code in exist_ids:
            s_prev = float(scale_old.get(code, 1.0))
            r = ratio_map.get(code)
            if r is not None and pd.notna(r) and abs(float(r) / s_prev - 1.0) > ADJ_REL_TOL:
                s_new = float(r)
                adjusted_codes.append(code)
            else:
                s_new = s_prev
            row_scale[code] = s_new
            if code in scale_old or s_new != 1.0:
                new_scales[code] = s_new
        for code in new_ids:
            new_scales[code] = 1.0
        if verbose and exist_ids:
            print(f'  复权对账：可对账 {len(ratio_map)} / {len(exist_ids)} 只，'
                  f'检测到复权基准变化 {len(adjusted_codes)} 只')

        # 7) 组装新增交易日面板（已有股票）
        dates_new = pd.DatetimeIndex(cal_new)
        panels_new = _build_panels_from_frames(
            exist_price_df, exist_pb_df, exist_ids, dates_new,
            row_scale=row_scale, bm_seed=bm_seed, pb_after=last_ts)
        del exist_price_df, exist_pb_df
        has_data = panels_new['close'].notna().any(axis=1).to_numpy() if len(exist_ids) else np.zeros(len(dates_new), bool)
        if not has_data.any():
            print('  警告：未获取到任何新交易日行情（数据源可能尚未更新），本次不做写入。')
            return {'updated': False, 'last_date': str(last_ts.date()), 'new_dates': 0,
                    'reason': 'no_new_data'}
        if not has_data.all():
            keep_dates = dates_new[has_data]
            panels_new = {k: v.loc[keep_dates] for k, v in panels_new.items()}
            dates_new = keep_dates

        # 8) 新上市股票：全量历史面板
        rep_panels = {}
        if new_ids:
            rep_price, rep_pb = _load_cached_frames(os.path.join(cache_dir, 'replace'))
            dates_full = store.get_trading_dates().append(dates_new).unique().sort_values()
            rep_panels = _build_panels_from_frames(rep_price, rep_pb, new_ids, dates_full)

        # 9) 入库：维度表整体刷新 + bars 增量追加
        if verbose:
            print('写入 DuckDB（增量）...')
        store.save_instruments(inst_new)
        if not ind_new.empty:
            store.save_industry_history(ind_new)
        stats = store.append_raw_panels(panels_new, replace_panels=rep_panels,
                                        scales=new_scales,
                                        source='akshare(增量)', verbose=verbose)

        # 行业历史修订影响已存储因子时，记录因子重算起点（供因子增量更新使用）
        if ind_from is not None:
            factor_end = store.factor_bounds()[1]
            if factor_end is not None and ind_from <= factor_end:
                old_hint = store.get_meta().get('factor_recompute_from')
                hint = ind_from
                if old_hint:
                    hint = min(hint, pd.Timestamp(old_hint))
                con.execute(
                    'INSERT INTO meta (key, value) VALUES (?, ?) '
                    'ON CONFLICT (key) DO UPDATE SET value = excluded.value',
                    ['factor_recompute_from', str(hint.date())]).fetchall()

        info = {
            'updated': True,
            'last_date_before': str(last_ts.date()),
            'end_date': str(end_ts.date()),
            'new_dates': int(len(dates_new)),
            'new_start': str(dates_new.min().date()),
            'new_end': str(dates_new.max().date()),
            'existing_codes': len(exist_ids),
            'new_codes': len(new_ids),
            'adjusted_codes': len(adjusted_codes),
            'industry_changed_from': str(ind_from.date()) if ind_from is not None else None,
            **stats,
        }
        if verbose:
            print(f"行情增量更新完成：新增 {info['new_dates']} 个交易日"
                  f"（{info['new_start']} ~ {info['new_end']}），"
                  f"入库 {stats['rows_inserted']:,} 行，新上市 {len(new_ids)} 只，"
                  f"复权基准变化 {len(adjusted_codes)} 只")
        return info
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 财报财务质量（东方财富业绩报表 RPT_LICO_FN_CPD，含公告日 NOTICE_DATE）
# ---------------------------------------------------------------------------
FIN_API_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
FIN_REPORT_NAME = 'RPT_LICO_FN_CPD'
FIN_COLUMNS = ('SECURITY_CODE,REPORTDATE,NOTICE_DATE,WEIGHTAVG_ROE,'
               'PARENT_NETPROFIT,BASIC_EPS,TOTAL_OPERATE_INCOME,UPDATE_DATE')
FIN_START_PERIOD = '2010-03-31'
FIN_PAGE_SIZE = 500
FIN_WORKERS = int(os.environ.get('FIN_WORKERS', '8'))
FIN_REFRESH_PERIODS = 4   # 每次增量刷新最近 4 个报告期（约 1 年），捕获新披露与修订
FIN_EXT_NAMES = ('RPT_DMSK_FN_INCOME', 'RPT_DMSK_FN_CASHFLOW')
FIN_EXT_COLUMNS = {
    'RPT_DMSK_FN_INCOME': 'SECURITY_CODE,REPORT_DATE,NOTICE_DATE,DEDUCT_PARENT_NETPROFIT',
    'RPT_DMSK_FN_CASHFLOW': 'SECURITY_CODE,REPORT_DATE,NOTICE_DATE,NETCASH_OPERATE',
}
FIN_EXT_WORKERS = int(os.environ.get('FIN_EXT_WORKERS', '14'))

def _later_date(a: pd.Series, b: pd.Series) -> pd.Series:
    """逐行取两列日期的较晚者，始终返回 datetime64[ns]。

    pandas 3.x 下 DataFrame.max(axis=1) 对 dtype 不一致的日期列（如 datetime64
    与含 NaT 的 object）可能返回 float64，导致 DuckDB CAST(... AS DATE) 报
    DOUBLE -> DATE 转换错误；此处先统一转换再按缺失值安全取较晚日期。
    """
    x = pd.to_datetime(a, errors='coerce').astype('datetime64[ns]')
    y = pd.to_datetime(b, errors='coerce').astype('datetime64[ns]')
    return x.where(y.isna() | (x >= y), y).astype('datetime64[ns]')


def _quarter_ends(start, end) -> list[pd.Timestamp]:
    """返回 [start, end] 区间内全部季末日期（03-31 / 06-30 / 09-30 / 12-31）。"""
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    y, q = start.year, (start.month - 1) // 3 + 1
    out = []
    while True:
        m = q * 3
        ts = pd.Timestamp(year=y, month=m, day=1) + pd.offsets.MonthEnd(0)
        if ts > end:
            break
        if ts >= start:
            out.append(ts.normalize())
        q += 1
        if q > 4:
            q, y = 1, y + 1
    return out


def _fin_request(params: dict) -> dict:
    """请求单页东方财富业绩报表（带超时与重试）。"""
    import requests
    last_err = None
    for i in range(RETRY_TIMES):
        try:
            r = requests.get(FIN_API_URL, params=params, timeout=(10, 45))
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(RETRY_WAIT * (2 ** i) + random.random() * 0.5)
    raise last_err


def _fetch_financial_period(period, workers=FIN_WORKERS) -> pd.DataFrame:
    """拉取单个报告期的全部业绩报表记录（并发分页）。"""
    from concurrent.futures import ThreadPoolExecutor
    ds = pd.Timestamp(period).strftime('%Y-%m-%d')
    base = {
        'sortColumns': 'NOTICE_DATE,SECURITY_CODE',
        'sortTypes': '1,1',
        'pageSize': str(FIN_PAGE_SIZE),
        'reportName': FIN_REPORT_NAME,
        'columns': FIN_COLUMNS,
        'filter': f"(REPORTDATE='{ds}')",
    }
    params = dict(base, pageNumber='1')
    j = _fin_request(params)
    res = j.get('result') or {}
    rows = res.get('data') or []
    pages = int(res.get('pages') or 0)
    if pages > 1 and rows:
        def fetch_page(p):
            jj = _fin_request(dict(base, pageNumber=str(p)))
            return (jj.get('result') or {}).get('data') or []
        with ThreadPoolExecutor(max_workers=max(1, min(workers, pages - 1))) as ex:
            for part in ex.map(fetch_page, range(2, pages + 1)):
                rows.extend(part)
    expected = int(res.get('count') or len(rows))
    if len(rows) < expected:
        raise RuntimeError(f'报告期 {ds} 财报拉取不完整：期望 {expected} 条，实际 {len(rows)} 条')
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    needed = ['SECURITY_CODE', 'REPORTDATE', 'NOTICE_DATE', 'WEIGHTAVG_ROE',
              'PARENT_NETPROFIT', 'BASIC_EPS', 'TOTAL_OPERATE_INCOME', 'UPDATE_DATE']
    for c in needed:
        if c not in df.columns:
            df[c] = np.nan
    out = pd.DataFrame({
        'order_book_id': df['SECURITY_CODE'].astype(str).str.strip().str.zfill(6),
        'report_date': pd.to_datetime(df['REPORTDATE'], errors='coerce'),
        'notice_date': pd.to_datetime(df['NOTICE_DATE'], errors='coerce'),
        'roe': pd.to_numeric(df['WEIGHTAVG_ROE'], errors='coerce'),
        'net_profit': pd.to_numeric(df['PARENT_NETPROFIT'], errors='coerce'),
        'eps': pd.to_numeric(df['BASIC_EPS'], errors='coerce'),
        'revenue': pd.to_numeric(df['TOTAL_OPERATE_INCOME'], errors='coerce'),
        'update_date': pd.to_datetime(df['UPDATE_DATE'], errors='coerce'),
        'source': 'eastmoney_yjbb',
    })
    # 只保留沪深 A 股（与策略股票池前缀一致），
    # 注意绝不能用 AKShare 的「最新公告日期」(实为 UPDATE_DATE)，必须用 NOTICE_DATE。
    a_prefix = ('000', '001', '002', '003', '300', '301', '302',
                '600', '601', '603', '605', '688', '689')
    out = out[out['order_book_id'].str.startswith(a_prefix)]
    out = out.dropna(subset=['report_date', 'notice_date'])
    out = out.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')
    return out.reset_index(drop=True)


def _fetch_em_ext_report(report_name: str, periods, workers=FIN_EXT_WORKERS,
                         verbose=True) -> pd.DataFrame:
    """按报告期批量拉取东方财富扩展财报接口（扣非净利润 / 经营现金流）。

    使用 datacenter-web 的 RPT_DMSK_FN_INCOME / RPT_DMSK_FN_CASHFLOW，
    均含 REPORT_DATE 与 NOTICE_DATE，可按报告期全市场分页并发拉取。
    """
    from concurrent.futures import ThreadPoolExecutor

    columns = FIN_EXT_COLUMNS[report_name]
    value_col = ('deduct_net_profit' if report_name == 'RPT_DMSK_FN_INCOME'
                 else 'operate_cashflow')

    def base_params(ds):
        return {
            'sortColumns': 'NOTICE_DATE,SECURITY_CODE',
            'sortTypes': '1,1',
            'pageSize': str(FIN_PAGE_SIZE),
            'reportName': report_name,
            'columns': columns,
            'filter': f"(REPORT_DATE='{ds}')",
        }

    def first_page(p):
        ds = pd.Timestamp(p).strftime('%Y-%m-%d')
        res = (_fin_request(dict(base_params(ds), pageNumber='1')).get('result') or {})
        return ds, res

    if verbose:
        print(f'  {report_name}：拉取 {len(periods)} 个报告期首页...', flush=True)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        first = list(ex.map(first_page, periods))

    a_prefix = ('000', '001', '002', '003', '300', '301', '302',
                '600', '601', '603', '605', '688', '689')
    key = {'deduct_net_profit': 'DEDUCT_PARENT_NETPROFIT',
           'operate_cashflow': 'NETCASH_OPERATE'}[value_col]

    def keep_a(part):
        """按 A 股前缀过滤单页，返回 (过滤后 DataFrame, A 股行数)。"""
        if not len(part):
            return part, 0
        for c in ('SECURITY_CODE', 'REPORT_DATE', 'NOTICE_DATE', key):
            if c not in part.columns:
                part[c] = np.nan
        code = part['SECURITY_CODE'].astype(str).str.strip().str.zfill(6)
        ok = code.str.startswith(a_prefix)
        return part.loc[ok], int(ok.sum())

    frames = []
    tasks = []
    expected_a = {}
    for ds, res in first:
        rows = res.get('data') or []
        pages = int(res.get('pages') or 0)
        kept, n_a = keep_a(pd.DataFrame(rows))
        expected_a[ds] = n_a
        if len(kept):
            frames.append(kept)
        for pg in range(2, pages + 1):
            tasks.append((ds, pg))

    if verbose:
        print(f'  {report_name}：并发拉取 {len(tasks)} 个后续分页...', flush=True)

    def fetch_page(task):
        ds, pg = task
        jj = _fin_request(dict(base_params(ds), pageNumber=str(pg)))
        return ds, keep_a(pd.DataFrame((jj.get('result') or {}).get('data') or []))[0]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for ds, part in ex.map(fetch_page, tasks):
            if len(part):
                expected_a[ds] += len(part)
                frames.append(part)

    if not frames:
        return pd.DataFrame(columns=['order_book_id', 'report_date',
                                     'ext_notice_date', value_col])
    df = pd.concat(frames, ignore_index=True)
    code = df['SECURITY_CODE'].astype(str).str.strip().str.zfill(6)
    out = pd.DataFrame({
        'order_book_id': code,
        'report_date': pd.to_datetime(df['REPORT_DATE'], errors='coerce'),
        'ext_notice_date': pd.to_datetime(df['NOTICE_DATE'], errors='coerce'),
        value_col: pd.to_numeric(df[key], errors='coerce'),
    })
    out = out.dropna(subset=['report_date'])
    out = out.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')
    for ds, exp in expected_a.items():
        got = int((out['report_date'] == pd.Timestamp(ds)).sum())
        if exp > 0 and got < exp * 0.99:
            raise RuntimeError(f'{report_name} 报告期 {ds} 拉取不完整：期望 {exp}，实际 {got}')
    return out.reset_index(drop=True)


def fetch_financial_extended(periods, workers=FIN_EXT_WORKERS, verbose=True) -> pd.DataFrame:
    """拉取扣非归母净利润与经营现金流净额，按 (order_book_id, report_date) 合并。"""
    inc = _fetch_em_ext_report('RPT_DMSK_FN_INCOME', periods, workers=workers, verbose=verbose)
    cf = _fetch_em_ext_report('RPT_DMSK_FN_CASHFLOW', periods, workers=workers, verbose=verbose)
    out = inc.merge(cf, on=['order_book_id', 'report_date'], how='outer')
    # 公告日保留两扩展接口较晚者仅作参考；PIT 生效日以基础财报接口 NOTICE_DATE 为准
    # （RPT_DMSK_FN_* 的 NOTICE_DATE 实为数据更新日期，普遍晚于首次公告约一年）。
    out['ext_notice_date'] = _later_date(out['ext_notice_date_x'], out['ext_notice_date_y'])
    return out[['order_book_id', 'report_date', 'ext_notice_date',
                'deduct_net_profit', 'operate_cashflow']]


def backfill_financial_ext(start=FIN_START_PERIOD, end_date=None, db_path=DB_PATH,
                           workers=FIN_EXT_WORKERS, verbose=True, use_cache=True) -> dict:
    """为现有 financials 表回填扣非净利润与经营现金流（保持原有 ROE/净利等字段不变）。"""
    end_ts = (pd.Timestamp(end_date).normalize() if end_date is not None
              else pd.Timestamp.today().normalize())
    periods = _quarter_ends(start, end_ts)
    store = DataStore(db_path)
    try:
        store.init_schema()
        store.connect()
        base = store.load_financials()
        ext_cache = os.path.join(os.path.dirname(DB_PATH), 'cache', 'fin_ext.parquet')
        if use_cache and os.path.exists(ext_cache):
            if verbose:
                print(f'读取扩展财报缓存 {ext_cache}', flush=True)
            ext = pd.read_parquet(ext_cache)
        else:
            ext = fetch_financial_extended(periods, workers=workers, verbose=verbose)
            os.makedirs(os.path.dirname(ext_cache), exist_ok=True)
            ext.to_parquet(ext_cache, index=False)
        base = base.drop(columns=['deduct_net_profit', 'operate_cashflow'], errors='ignore')
        merged = base.merge(ext, on=['order_book_id', 'report_date'], how='left')
        # 注意：扩展接口 RPT_DMSK_FN_INCOME/CASHFLOW 的 NOTICE_DATE 是数据更新日期
        # 而非首次公告日（实测普遍滞后约一年），不能用于 PIT 生效判断。
        # 公告日沿用主表 RPT_LICO_FN_CPD 的真实 NOTICE_DATE；扣非与现金流随定期报告同日披露。
        merged = merged.drop(columns=['ext_notice_date'])
        for col in ('deduct_net_profit', 'operate_cashflow'):
            merged[col] = pd.to_numeric(merged[col], errors='coerce')
        n = store.save_financials(merged, replace_all=True)
        con = store.connect()
        cov = con.execute(
            'SELECT COUNT(*) FILTER (WHERE deduct_net_profit IS NOT NULL), '
            'COUNT(*) FILTER (WHERE operate_cashflow IS NOT NULL), COUNT(*) FROM financials'
        ).fetchone()
        info = {'rows': int(n), 'deduct_cov': int(cov[0]), 'cashflow_cov': int(cov[1]),
                'total': int(cov[2])}
        if verbose:
            print(f'回填完成：{n:,} 条，扣非覆盖 {cov[0]:,}/{cov[2]:,}，'
                  f'经营现金流覆盖 {cov[1]:,}/{cov[2]:,}', flush=True)
        return info
    finally:
        store.close()


def fetch_financial_reports(periods, workers=FIN_WORKERS, verbose=True) -> pd.DataFrame:
    """拉取指定报告期列表的财报数据并合并。"""
    frames = []
    for i, p in enumerate(periods, 1):
        df = _fetch_financial_period(p, workers=workers)
        if verbose:
            print(f'  财报 {pd.Timestamp(p).date()}：{len(df)} 条'
                  f'（{i}/{len(periods)}）', flush=True)
        if len(df):
            frames.append(df)
    if not frames:
        return pd.DataFrame(columns=['order_book_id', 'report_date', 'notice_date', 'roe',
                                     'net_profit', 'eps', 'revenue', 'update_date', 'source'])
    out = pd.concat(frames, ignore_index=True)
    out = out.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')
    return out.sort_values(['order_book_id', 'report_date']).reset_index(drop=True)


def update_financial_data(end_date=None, db_path=DB_PATH, workers=None, verbose=True) -> dict:
    """增量更新财报财务质量数据（financials 表）。

    - 首次（表为空）：拉取 2010-03-31 至目标季末的全部报告期；
    - 后续：只拉取缺失报告期 + 最近 FIN_REFRESH_PERIODS 个报告期（刷新新披露/修订）；
    - 按 (order_book_id, report_date) 去重，写入时仅替换涉及报告期，事务内原子完成。
    """
    workers = int(workers or FIN_WORKERS)
    end_ts = (pd.Timestamp(end_date).normalize() if end_date is not None
              else pd.Timestamp.today().normalize())
    target_periods = _quarter_ends(FIN_START_PERIOD, end_ts)
    if not target_periods:
        return {'updated': False, 'reason': 'no_period_before_end_date'}
    store = DataStore(db_path)
    try:
        store.init_schema()
        con = store.connect()
        existing = [pd.Timestamp(x[0]) for x in con.execute(
            'SELECT DISTINCT report_date FROM financials ORDER BY report_date').fetchall()
            if x[0] is not None]
        full = len(existing) == 0
        if full:
            periods = target_periods
        else:
            have = set(pd.Timestamp(x).normalize() for x in existing)
            missing = [p for p in target_periods if p.normalize() not in have]
            periods = sorted(set(missing + target_periods[-FIN_REFRESH_PERIODS:]))
        if verbose:
            mode = '全量' if full else '增量'
            print(f'财报数据更新（{mode}）：目标 {target_periods[-1].date()}，'
                  f'本次拉取 {len(periods)} 个报告期', flush=True)
        df = fetch_financial_reports(periods, workers=workers, verbose=verbose)
        if df.empty:
            if full:
                raise RuntimeError('未获取到任何财报数据（请检查东方财富接口或网络）')
            if verbose:
                print('  未获取到财报数据，保持现有表不变。')
            return {'updated': False, 'periods': 0, 'rows': 0}
        ext = fetch_financial_extended(periods, workers=FIN_EXT_WORKERS, verbose=verbose)
        df = df.merge(ext, on=['order_book_id', 'report_date'], how='left')
        # 扩展接口 NOTICE_DATE 为更新日期而非首次公告日，不得覆盖主表真实公告日
        df = df.drop(columns=['ext_notice_date'])
        n = store.save_financials(df, replace_all=full)
        con = store.connect()
        total = int(con.execute('SELECT count(*) FROM financials').fetchone()[0])
        last_period = con.execute('SELECT max(report_date) FROM financials').fetchone()[0]
        info = {'updated': True, 'mode': 'full' if full else 'incremental',
                'periods': len(periods), 'rows_written': int(n), 'rows_total': total,
                'last_period': str(last_period)}
        if verbose:
            print(f"财报数据更新完成：写入 {n:,} 条，表内合计 {total:,} 条，"
                  f"最新报告期 {last_period}", flush=True)
        return info
    finally:
        store.close()


def prune_download_cache(keep_inc: int = 5, drop_full: bool = True) -> dict:
    """清理下载分块缓存：``inc_*`` 仅保留最近 keep_inc 个目录；全量分块目录在成功后删除。

    分块缓存只是断点续传用的中间产物，数据已入库后不再需要；保留最近若干个增量目录
    用于当天失败重跑，避免云端 Actions 缓存被历史分块持续放大。
    """
    removed = []
    incs = sorted(d for d in glob.glob(os.path.join(CACHE_DIR, 'inc_*')) if os.path.isdir(d))
    keep = set(incs[-keep_inc:]) if keep_inc > 0 else set()
    for d in incs:
        if d not in keep:
            shutil.rmtree(d, ignore_errors=True)
            removed.append(os.path.basename(d))
    if drop_full:
        for d in sorted(glob.glob(os.path.join(CACHE_DIR, '[0-9]*_[0-9]*'))):
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
                removed.append(os.path.basename(d))
    return {'removed': removed, 'kept_inc': [os.path.basename(d) for d in incs if d in keep]}


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='全量下载行情与因子数据并写入 DuckDB')
    parser.add_argument('--start-date', default=START_DATE, help='起始日期 YYYY-MM-DD')
    parser.add_argument('--end-date', default=END_DATE, help='结束日期 YYYY-MM-DD（可用当天）')
    parser.add_argument('--db-path', default=DB_PATH, help='DuckDB 文件路径')
    args = parser.parse_args()
    download_and_save_all_data(args.start_date, args.end_date, args.db_path)
