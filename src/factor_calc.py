"""
因子计算模块
包含各类量价因子的计算函数，输入为对齐后的原始数据 DataFrame，输出为因子 DataFrame。
"""
import pandas as pd
import numpy as np

def calc_momentum(df_close,window=20):
    """
    动量因子：当前收盘价 / window日前收盘价 - 1
    参数：
        df_close: DataFrame，收盘价，index为日期，columns为股票代码
        window: int，回看窗口，默认20
    返回：
        DataFrame，动量因子值
    """
    return df_close.pct_change(window)

def calc_volatility(df_close,window=20):
    """
    波动率因子：日收益率滚动window日的标准差
    参数：
        df_close: DataFrame，收盘价
        window: int，滚动窗口，默认20
    返回：
        DataFrame，波动率因子值
    """
    df_ret = df_close.pct_change()
    df_vol = df_ret.rolling(window).std()
    return df_vol

def calc_volume_ratio(df_volume,window=20):
    """
    成交量偏离因子：当日成交量 / 过去window日平均成交量
    参数：
        df_volume: DataFrame，成交量
        window: int，滚动窗口，默认20
    返回：
        DataFrame，成交量比率因子（成交量=0时设为NaN）
    """
    df_volume_clean = df_volume.replace(0,np.nan)
    df_volume_mean = df_volume_clean.rolling(window).mean()
    df_volume_ratio = df_volume_clean / df_volume_mean
    return df_volume_ratio

def calc_amihud(df_close,df_amount,window=20):
    """
    Amihud非流动性因子：|日收益率| / 成交额 的滚动均值
    参数：
        df_close: DataFrame，收盘价
        df_amount: DataFrame，成交额（total_turnover）
        window: int，滚动窗口，默认20
    返回：
        DataFrame，Amihud因子值
    """
    df_ret = df_close.pct_change()
    df_ret_abs = df_ret.abs()
    df_amihud_raw = df_ret_abs / df_amount
    df_amihud = df_amihud_raw.rolling(window).mean()
    return df_amihud

def calc_alpha13(df_close,df_volume,window=5):
    """
    Alpha#13 量价关系因子：-1 * rank(covariance(rank(close), rank(volume), window))
    
    参数：
        df_close: DataFrame，收盘价，index为日期，columns为股票代码
        df_volume: DataFrame，成交量，index为日期，columns为股票代码
        window: int，协方差滚动窗口，默认5
    
    返回：
        DataFrame，Alpha#13因子值
    """
    rank_close = df_close.rank(axis=1)
    rank_volume = df_volume.rank(axis=1)
    cov_df = rank_close.rolling(window).cov(rank_volume)
    alpha = -cov_df.rank(axis=1)
    return alpha

def calc_turnover_ratio(df_turnover_rate,window=20):
    """
    换手率波动因子：-1*换手率滚动window日的标准差 / 均值
    参数：
        df_turnover_rate: DataFrame，换手率
        window: int，滚动窗口，默认20
    返回：
        DataFrame，换手率变异系数因子
    """
    turnover_std = df_turnover_rate.rolling(window).std()
    turnover_mean = df_turnover_rate.rolling(window).mean()
    df_turnover_ratio = turnover_std / turnover_mean
    return df_turnover_ratio

def calc_bm_log(df_bm):
    """
    账面市值比因子取对数
    """
    df_bm_clean = df_bm.where(df_bm > 0)
    return np.log(df_bm_clean)