"""
因子预处理模块
包含去极值、标准化、行业市值中性化等函数。
"""

import numpy as np
import pandas as pd
from tqdm import tqdm

def factor_mad_and_norm(df,n=5,min_valid=20):
    """
    对因子DataFrame进行截面MAD去极值和标准化。
    步骤：
        1. 计算每行（截面）的中位数和MAD
        2. 将值限制在 [median - n*MAD, median + n*MAD] 范围内（若MAD=0则不做处理）
        3. 对截面进行z-score标准化（均值0，标准差1）
        4. 若某截面有效样本数少于min_valid，则整行设为NaN
    参数：
        df: DataFrame，index为日期，columns为股票代码，值为因子值
        n: float，MAD倍数，默认5
        min_valid: int，最少有效样本数，默认20
    返回：
        DataFrame，处理后的因子值
    """
    arr = df.values.copy()

    # 1. 截面中位数和MAD
    median = np.nanmedian(arr, axis=1, keepdims=True)
    abs_dev = np.abs(arr - median)
    mad = np.nanmedian(abs_dev, axis=1, keepdims=True)

    # 2. 去极值（Winsorize）
    lower = median - n * mad
    upper = median + n * mad
    # 若MAD为0，则不去极值，直接使用原值
    winsorized_arr = np.where(mad == 0, arr, np.clip(arr, lower, upper))

    # 3. 截面标准化
    mu = np.nanmean(winsorized_arr, axis=1, keepdims=True)
    sigma = np.nanstd(winsorized_arr, axis=1, keepdims=True)
    z_arr = np.where(sigma == 0, np.nan, (winsorized_arr - mu) / sigma)

    # 4. 有效样本数不足的截面设为NaN
    valid_count = (~np.isnan(arr)).sum(axis=1)
    mask_low_sample = valid_count < min_valid
    z_arr[mask_low_sample, :] = np.nan

    res_df = pd.DataFrame(z_arr, index=df.index, columns=df.columns)
    return res_df
    
def factor_norm(df):
    arr = df.values.copy()

    mu = np.nanmean(arr, axis=1, keepdims=True)
    sigma = np.nanstd(arr, axis=1, keepdims=True)
    z_arr = np.where(sigma == 0, np.nan, (arr - mu) / sigma)
    
    res_df = pd.DataFrame(z_arr, index=df.index, columns=df.columns)
    return res_df

def neutralize_fast_numpy(y_series, ln_mcap_series, ind_series, min_valid=20):
    """
    对单个截面进行行业市值中性化（回归取残差）。
    在每个行业内，用因子值对对数市值做一元线性回归，返回残差。
    使用numpy向量化分组计算，避免pandas groupby开销。

    参数：
        y_series: Series，因子值（某一天）
        ln_mcap_series: Series，对数市值（某一天）
        ind_series: Series，行业分类（某一天）
        min_valid: int，最少有效样本数，若小于该值则返回全NaN
    返回：
        Series，残差（与原索引对齐，缺失值仍为NaN）
    """
    # 合并并去除缺失值
    data = pd.DataFrame({
        'y': y_series,
        'x': ln_mcap_series,
        'group': ind_series.astype(str)
    }).dropna()

    if len(data) < min_valid:
        return pd.Series(np.nan, index=y_series.index)

    y = data['y'].values
    x = data['x'].values
    group_labels, group_ids = np.unique(data['group'].values, return_inverse=True)
    n_groups = len(group_labels)
    n = len(y)

    # 组内计数、求和
    counts = np.bincount(group_ids, minlength=n_groups)
    sum_y = np.bincount(group_ids, weights=y, minlength=n_groups)
    sum_x = np.bincount(group_ids, weights=x, minlength=n_groups)

    # 组内均值
    mean_y = sum_y / counts
    mean_x = sum_x / counts

    # 广播回每个样本
    mean_x_group = mean_x[group_ids]
    mean_y_group = mean_y[group_ids]
    x_c = x - mean_x_group
    y_c = y - mean_y_group

    # 组内 x_c^2 和 x_c*y_c 的和
    sum_x_c2 = np.bincount(group_ids, weights=x_c * x_c, minlength=n_groups)
    sum_x_c_y = np.bincount(group_ids, weights=x_c * y_c, minlength=n_groups)

    # beta = sum(x_c*y_c) / sum(x_c^2)，若分母为0则beta=0
    beta = np.divide(sum_x_c_y, sum_x_c2, out=np.zeros_like(sum_x_c_y), where=sum_x_c2 != 0)

    # 残差 = y_c - beta[group] * x_c
    residual = y_c - beta[group_ids] * x_c

    # 构造结果 Series，并填充回原索引
    result = pd.Series(index=data.index, data=residual)
    full = pd.Series(np.nan, index=y_series.index)
    full.update(result)
    return full


def factor_neutralize(factor_df, mcap_df, industry_df):
    """
    对整个因子面板进行行业市值中性化。
    对每个交易日截面调用 neutralize_fast_numpy。
    参数：
        factor_df: DataFrame，因子值，index为日期，columns为股票代码
        mcap_df: DataFrame，市值数据，同上
        industry_df: DataFrame，行业数据，同上
    返回：
        DataFrame，中性化后的因子值
    """
    ln_mcap_df = np.log(mcap_df)
    dates = factor_df.index
    neutral_df = pd.DataFrame(index=dates, columns=factor_df.columns, dtype=float)

    for d in tqdm(dates, desc="Neutralizing"):
        y_s = factor_df.loc[d]
        m_s = ln_mcap_df.loc[d]
        i_s = industry_df.loc[d]
        resid = neutralize_fast_numpy(y_s, m_s, i_s)
        neutral_df.loc[d] = resid

    return neutral_df


def factor_process(df, mcap_df, industry_df):
    """
    完整的因子预处理流程：
    1. MAD去极值 + 标准化
    2. 行业市值中性化（回归取残差）
    3. 再次标准化
    参数：
        df: 原始因子DataFrame
        mcap_df: 市值DataFrame
        industry_df: 行业DataFrame
    返回：
        处理后的因子DataFrame
    """
    df1 = factor_mad_and_norm(df)
    df2 = factor_neutralize(df1, mcap_df, industry_df)
    df3 = factor_norm(df2)
    return df3