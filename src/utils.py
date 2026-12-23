"""
通用工具函数
包含调仓日期生成、股票池筛选等辅助功能。
"""

import os
import datetime
import pandas as pd

from src.storage import get_store

_INSTRUMENTS_CACHE = None


def get_rebalance_dates(trading_dates, start_date, end_date, freq='m'):
    """
    生成调仓日期列表。

    参数：
        trading_dates: list，交易日列表（datetime.date 或 pd.Timestamp）
        start_date: str 或 datetime.date，起始日期
        end_date: str 或 datetime.date，结束日期
        freq: str，调仓频率，支持：
            'm'  : 每月最后一个交易日
            'w'  : 每周最后一个交易日（按ISO周）
            'Nd' : 每N个交易日，例如 '5d', '10d'
    返回：
        list，调仓日期（pd.Timestamp 类型）
    """
    # 统一转换为 datetime.date 便于处理
    if trading_dates and isinstance(trading_dates[0], pd.Timestamp):
        trading_dates = [d.date() for d in trading_dates]
    if isinstance(start_date, str):
        start_date = datetime.datetime.strptime(start_date, '%Y-%m-%d').date()
    if isinstance(end_date, str):
        end_date = datetime.datetime.strptime(end_date, '%Y-%m-%d').date()

    # 过滤范围
    filtered_dates = [d for d in trading_dates if start_date <= d <= end_date]

    rebalance_dates = []

    if freq == 'm':
        # 每月最后一个交易日
        groups = {}
        for d in filtered_dates:
            key = (d.year, d.month)
            groups[key] = d
        rebalance_dates = sorted(groups.values())

    elif freq == 'w':
        # 每周最后一个交易日（ISO周）
        groups = {}
        for d in filtered_dates:
            iso = d.isocalendar()
            key = (iso[0], iso[1])
            groups[key] = d
        rebalance_dates = sorted(groups.values())

    elif freq.endswith('d') and freq[:-1].isdigit():
        n = int(freq[:-1])
        if n <= 0:
            raise ValueError("调仓间隔天数必须为正整数")
        # 从第一个交易日开始，每隔 n 个取一个
        rebalance_dates = filtered_dates[::n]
    else:
        raise ValueError(f"不支持的频率格式: {freq}，请使用 'm', 'w' 或 'Nd'（如 '5d', '10d'）")

    # 转为 pd.Timestamp 列表
    rebalance_ts = [pd.Timestamp(d) for d in rebalance_dates]
    return rebalance_ts


def _load_instruments():
    """加载股票列表（来自 DuckDB instruments 表，由 src/data_loader.py 写入）。"""
    global _INSTRUMENTS_CACHE
    if _INSTRUMENTS_CACHE is not None:
        return _INSTRUMENTS_CACHE

    store = get_store()
    if not store.has_table('instruments'):
        raise RuntimeError(
            'DuckDB 中缺少 instruments 表，请先运行 `python -m src.data_loader` 下载数据。'
        )
    df = store.load_instruments()
    _INSTRUMENTS_CACHE = df
    return df


def get_stocks(val_date, listed_threshold=180):
    """
    获取指定日期的可交易股票池（剔除退市、上市不足指定天数的股票）。

    说明（免费数据源版）：
    - 股票列表与上市/退市日期来自 DuckDB 的 instruments 表（交易所官网列表）。
    - 上市满 listed_threshold 天且当日仍未退市（delisted_date 为空或晚于 val_date）的股票进入池子。
    - 原 rqdatac 版本还会剔除 ST（special_type != 'Normal'）；免费数据源通常不提供历史 ST 标记，
      这里不做 ST 过滤。若 DuckDB 中存在 st_flags 表（trade_date, order_book_id），
      则会自动剔除当日被标记为 ST 的股票。

    参数：
        val_date: str 或 datetime.date 或 pd.Timestamp，调仓日期
        listed_threshold: int，上市天数阈值，默认180天
    返回：
        pd.DataFrame，至少包含 'order_book_id' 列；若为空则返回空 DataFrame
    """
    if isinstance(val_date, pd.Timestamp):
        val_ts = val_date
    elif isinstance(val_date, str):
        val_ts = pd.Timestamp(val_date)
    elif isinstance(val_date, datetime.datetime):
        val_ts = pd.Timestamp(val_date)
    else:
        val_ts = pd.Timestamp(val_date)

    inst = _load_instruments()
    listed_ok = (val_ts - inst['listed_date']) > pd.Timedelta(days=listed_threshold)
    alive = inst['delisted_date'].isna() | (inst['delisted_date'] > val_ts)
    sec_list = inst.loc[listed_ok & alive].copy()

    # 可选：若 DuckDB 中存在历史 ST 标记（st_flags 表），则剔除当日 ST 股票
    if not sec_list.empty:
        st_codes = get_store().get_st_codes(val_ts)
        if st_codes:
            sec_list = sec_list[~sec_list['order_book_id'].isin(st_codes)]

    return sec_list.reset_index(drop=True)
