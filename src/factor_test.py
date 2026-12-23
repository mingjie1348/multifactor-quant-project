"""
因子检验模块
包含 IC 分析、分组检验、多空组合绩效评估等功能。
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import seaborn as sns
from tqdm import tqdm
from src.utils import get_stocks
def calculate_ic(factor_df_list, factor_names, df_target, rebalance_dates,
                 min_valid=1):
    """
    计算多个因子的 Rank IC 序列。

    参数：
        factor_df_list: list of DataFrame，每个元素为一个因子的面板数据（处理后）
        factor_names: list of str，因子名称，与 factor_df_list 对应
        df_target: DataFrame，未来收益目标（例如 10 日后收益率）
        rebalance_dates: list of pd.Timestamp，调仓日期
        min_valid: int，最少有效样本数，低于此值则 IC 设为 NaN
    返回：
        pd.DataFrame，index 为调仓日期，columns 为因子名，值为 IC
    """
    ic_dict = {}
    for name, df_f in zip(factor_names, factor_df_list):
        ic_list = []
        for rebalance_date in tqdm(rebalance_dates, desc=f"Calculating IC for {name}"):
            # 获取当日股票池（可交易、上市满180天）
            sec_list = get_stocks(rebalance_date)
            if sec_list.empty:
                ic_list.append(np.nan)
                continue
            code_list = sec_list['order_book_id'].tolist()

            # 取因子和目标的交集
            common_codes = list(set(code_list) & set(df_f.columns) & set(df_target.columns))
            if len(common_codes) < min_valid:
                ic_list.append(np.nan)
                continue

            factor_series = df_f.loc[rebalance_date, common_codes]
            target_series = df_target.loc[rebalance_date, common_codes]

            # 合并并去除缺失值
            df_temp = pd.DataFrame({'f': factor_series, 'target': target_series}).dropna()
            if len(df_temp) < min_valid:
                ic_list.append(np.nan)
                continue

            # 计算 Spearman 秩相关系数（Rank IC）
            ic = df_temp['f'].corr(df_temp['target'], method='spearman')
            ic_list.append(ic)

        ic_dict[name] = ic_list

    result_df = pd.DataFrame(ic_dict, index=rebalance_dates)
    return result_df


def plot_ic(result_df, std_bands=1):
    """
    绘制因子 IC 时间序列，并输出统计汇总。

    参数：
        result_df: DataFrame，index 为日期，columns 为因子名，值为 IC
        std_bands: int 或 list，如 1 或 [1,2]，表示绘制均值±N倍标准差的置信带
    返回：
        fig, stats_df
    """
    # 统计量
    mean_ic = result_df.mean()
    std_ic = result_df.std()
    ir = mean_ic / std_ic

    stats_df = pd.DataFrame({
        'Mean': mean_ic,
        'Std': std_ic,
        'IR': ir
    }).round(4)

    print("\n========== IC 统计汇总 ==========")
    print(stats_df)

    # 绘图
    n = len(result_df.columns)
    ncols = min(4, n)
    nrows = (n + ncols - 1) // ncols
    fig, axes = plt.subplots(nrows, ncols, figsize=(4 * ncols, 3 * nrows),
                             sharex=True, sharey=True)
    axes = axes.flatten() if n > 1 else [axes]

    colors = sns.color_palette("husl", n)
    bands = [std_bands] if isinstance(std_bands, (int, float)) else std_bands

    for i, col in enumerate(result_df.columns):
        ax = axes[i]
        y = result_df[col]
        m = mean_ic[col]
        s = std_ic[col]

        ax.plot(y.index, y, color=colors[i], lw=1.2)
        ax.axhline(m, color='red', ls='--', lw=1, alpha=0.7)
        ax.axhline(0, color='gray', ls=':', lw=0.8, alpha=0.5)

        # 置信带（从大到小绘制，外层淡内层深）
        for b in sorted(bands, reverse=True):
            ax.fill_between(y.index,
                            m - b * s,
                            m + b * s,
                            color=colors[i],
                            alpha=0.15 if b == bands[0] else 0.25)

        ax.set_title(f"{col}  (IR={ir[col]:.2f})", fontsize=10)
        ax.grid(True, alpha=0.3)

    # 隐藏多余子图
    for j in range(i + 1, len(axes)):
        axes[j].set_visible(False)

    plt.tight_layout()
    return fig, stats_df


def factor_group_returns(factor_df, target_df, rebalance_dates, n_groups=5):
    """
    计算每个调仓日期的分组等权平均收益。

    参数：
        factor_df: DataFrame，因子面板（已处理）
        target_df: DataFrame，未来收益目标
        rebalance_dates: list of pd.Timestamp，调仓日期
        n_groups: int，分组数，默认5
    返回：
        pd.DataFrame，index 为调仓日期（有效），columns 为 G1..Gn，值为各组平均收益
    """
    group_returns = []
    valid_dates = []
    for date in rebalance_dates:
        factor_s = factor_df.loc[date]
        target_s = target_df.loc[date]
        combined = pd.DataFrame({'factor': factor_s, 'target': target_s}).dropna()
        if combined.empty:
            continue

        # 使用 rank 方法确保总能分成 n_groups 组（处理重复值）
        try:
            # 对因子值进行排名，再用 qcut 按排名分位
            combined['group'] = pd.qcut(combined['factor'].rank(method='first'),
                                        q=n_groups, labels=False)
        except ValueError:
            # 如果数据太少或分布极端导致无法分位，则跳过该日期
            continue

        group_mean = combined.groupby('group')['target'].mean()
        group_returns.append(group_mean)
        valid_dates.append(date)

    group_ret = pd.DataFrame(group_returns, index=valid_dates)
    # 重命名列为 G1..Gn
    group_ret.columns = [f"G{i+1}" for i in range(n_groups)]
    return group_ret


def plot_group_cumulative(group_returns, save_path=None, show=False):
    """
    绘制分组累计收益曲线。

    参数：
        group_returns: DataFrame，index 为日期，columns 为 G1..Gn，值为各期收益
    """
    cum_ret = (1 + group_returns).cumprod() - 1
    fig, ax = plt.subplots(figsize=(12, 6))
    colors = sns.color_palette("husl", len(group_returns.columns))
    for i, col in enumerate(group_returns.columns):
        ax.plot(cum_ret.index, cum_ret[col],
                label=col, color=colors[i], linewidth=1.5)
    ax.axhline(0, color='black', linestyle='--', linewidth=0.8, alpha=0.5)
    ax.set_xlabel('Date')
    ax.set_ylabel('Cumulative Return')
    ax.set_title('Cumulative Returns of Factor Groups')
    ax.legend(loc='upper left')
    ax.grid(True, alpha=0.3)
    if save_path:
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    if show:
        plt.show()
    else:
        plt.close(fig)
    return fig

def long_short_backtest(group_returns, long_group='G5', short_group='G1',
                        risk_free=0.0, periods_per_year=24, save_path=None, show=False):
    """
    多空组合绩效评估。

    参数：
        group_returns: DataFrame，分组收益
        long_group: str，多头组名（默认最高组 'G5'）
        short_group: str，空头组名（默认最低组 'G1'）
        risk_free: float，无风险利率（年化）
        periods_per_year: int，每年调仓次数，用于年化计算（例如 10 天调仓约 24 次）
    返回：
        ls_returns: Series，多空组合每期收益
        perf_df: DataFrame，绩效指标（年化收益、年化波动率、夏普、最大回撤、胜率）
    """
    ls_returns = group_returns[long_group] - group_returns[short_group]

    # 绩效指标
    ann_return = ls_returns.mean() * periods_per_year
    ann_vol = ls_returns.std() * np.sqrt(periods_per_year)
    sharpe = (ann_return - risk_free) / ann_vol if ann_vol != 0 else np.nan
    win_rate = (ls_returns > 0).mean()

    # 最大回撤
    cum_ret = (1 + ls_returns).cumprod()
    running_max = cum_ret.expanding().max()
    drawdown = (cum_ret - running_max) / running_max
    max_dd = drawdown.min()

    perf_df = pd.DataFrame({
        'Total Return': [cum_ret.iloc[-1] - 1],
        'Annual Return': [ann_return],
        'Annual Volatility': [ann_vol],
        'Sharpe Ratio': [sharpe],
        'Win Rate': [win_rate],
        'Max Drawdown': [max_dd],
    })  # 构建绩效表

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 8))
    ax1.plot(cum_ret.index, cum_ret, color='blue', lw=1.5)
    ax1.axhline(1, color='black', ls='--', alpha=0.5)
    ax1.set_ylabel('Cumulative Return')
    ax1.set_title(f'Long-Short ({long_group} - {short_group}) Cumulative Return')
    ax1.grid(alpha=0.3)
    ax2.fill_between(drawdown.index, drawdown, 0, color='red', alpha=0.3)
    ax2.plot(drawdown.index, drawdown, color='red', lw=1)
    ax2.set_ylabel('Drawdown')
    ax2.set_title('Drawdown')
    ax2.grid(alpha=0.3)
    plt.tight_layout()
    if save_path:
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    if show:
        plt.show()
    else:
        plt.close(fig)
    return ls_returns, perf_df, fig