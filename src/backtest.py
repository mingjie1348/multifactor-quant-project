"""
回测模块
根据复合因子得分构建投资组合，计算策略净值与绩效指标。
"""

import pandas as pd
import numpy as np
import matplotlib.pyplot as plt


def backtest(
    factor_dfs,          # 字典，键为因子名，值为因子DataFrame（index=日期，columns=股票代码）
    close_df,            # 收盘价DataFrame（前复权），index=日期，columns=股票代码
    rebalance_dates,     # 调仓日期列表（datetime.date 或 pd.Timestamp）
    stock_pool_func,     # 函数，输入日期，返回包含股票代码的DataFrame（至少含'order_book_id'列）
    top_pct=0.1,         # 选股比例（取因子得分最高的前top_pct）
    min_stocks=5,        # 最少持有股票数（如果候选少于该数则跳过调仓）
    commission=0.0003,   # 交易佣金（双边，每笔买卖均扣）
    save_path=None       # 净值图保存路径（可选）
):
    """
    简单多因子组合回测：
    - 每个调仓日，将所有因子等权相加得到复合得分
    - 选取得分最高的前 top_pct 股票（数量不少于 min_stocks）
    - 持有至下一个调仓日，以收盘价计算收益，并扣除双边佣金
    - 返回净值序列及绩效指标
    """
    # 确保 rebalance_dates 是 pd.Timestamp 类型
    rebalance_dates = pd.to_datetime(rebalance_dates)
    # 只保留在 close_df.index 范围内的调仓日
    rebalance_dates = [d for d in rebalance_dates if d in close_df.index]
    if len(rebalance_dates) < 2:
        raise ValueError("有效调仓日期少于2个，无法回测")

    # 获取因子名称列表（即传入字典的键）
    factor_list = list(factor_dfs.keys())
    if len(factor_list) == 0:
        raise ValueError("因子字典为空，请至少提供一个因子")

    # 净值序列，索引为所有交易日
    nav_series = pd.Series(index=close_df.index, dtype=float)

    # 第一个调仓日之前的净值设为1
    first_date = rebalance_dates[0]
    nav_series.loc[:first_date] = 1.0

    # 遍历调仓日（从第一个到倒数第二个）
    for i in range(len(rebalance_dates) - 1):
        t_date = rebalance_dates[i]
        next_date = rebalance_dates[i + 1]

        # ---- 获取股票池并转换为代码列表 ----
        pool_df = stock_pool_func(t_date)
        if pool_df is None or pool_df.empty:
            print(f"{t_date} 无股票池，跳过")
            continue
        stock_list = pool_df['order_book_id'].tolist()
        if not stock_list:
            print(f"{t_date} 股票池为空，跳过")
            continue

        # ---- 收集因子数据 ----
        factor_values = {}
        skip_this_date = False
        for fname in factor_list:
            df_factor = factor_dfs[fname]
            if t_date not in df_factor.index:
                print(f"{t_date} 因子 {fname} 数据缺失，跳过")
                skip_this_date = True
                break
            ser = df_factor.loc[t_date]
            ser = ser[~pd.isna(ser)]
            factor_values[fname] = ser
        if skip_this_date:
            continue

        # ---- 合并因子并计算复合得分 ----
        factor_df = pd.DataFrame(factor_values)
        factor_df = factor_df.dropna(how='any')
        if factor_df.empty:
            print(f"{t_date} 无完整因子数据的股票，跳过")
            continue

        factor_df['composite'] = factor_df.sum(axis=1)   # 等权相加

        # 只保留股票池中的股票
        factor_df = factor_df[factor_df.index.isin(stock_list)]
        if factor_df.empty:
            print(f"{t_date} 股票池内无有效因子数据，跳过")
            continue

        # ---- 选取得分最高的前 top_pct ----
        factor_df = factor_df.sort_values('composite', ascending=False)
        n_stocks = max(int(len(factor_df) * top_pct), min_stocks)
        selected = factor_df.index[:n_stocks].tolist()
        if len(selected) < min_stocks:
            selected = factor_df.index[:min_stocks].tolist()
        if not selected:
            print(f"{t_date} 无选中股票，跳过")
            continue

        # ---- 获取价格并计算收益率 ----
        try:
            buy_prices = close_df.loc[t_date, selected]
            sell_prices = close_df.loc[next_date, selected]
        except KeyError:
            print(f"{t_date} 或 {next_date} 收盘价缺失，跳过")
            continue

        # 剔除价格缺失的股票
        valid = buy_prices.notna() & sell_prices.notna()
        buy_prices = buy_prices[valid]
        sell_prices = sell_prices[valid]
        if len(buy_prices) == 0:
            print(f"{t_date} 无有效价格，跳过")
            continue

        # 等权重组合收益（考虑双边佣金）
        total_buy = buy_prices.sum()
        total_sell = sell_prices.sum()
        if total_buy == 0:
            continue
        portfolio_ret = (total_sell * (1 - commission) - total_buy * (1 + commission)) / (total_buy * (1 + commission))

        # ---- 更新净值 ----
        current_nav = nav_series.loc[t_date]
        if pd.isna(current_nav):
            current_nav = nav_series.loc[:t_date].ffill().iloc[-1]
            if pd.isna(current_nav):
                current_nav = 1.0

        new_nav = current_nav * (1 + portfolio_ret)
        nav_series.loc[next_date] = new_nav

        if i % 50 == 0:
            print(f"处理到 {t_date}, 净值: {new_nav:.4f}")

    # 填充净值：调仓日之间用前一个有效值填充
    nav_series = nav_series.ffill()
    nav_series = nav_series.fillna(1.0)

    # ---- 计算绩效 ----
    daily_ret = nav_series.pct_change().dropna()
    total_days = len(daily_ret)
    if total_days == 0:
        return {'nav': nav_series, 'error': '无有效交易记录'}

    total_return = nav_series.iloc[-1] - 1
    years = total_days / 242  # 假设一年242个交易日
    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 else 0
    sharpe = daily_ret.mean() / daily_ret.std() * np.sqrt(242) if daily_ret.std() != 0 else 0
    peak = nav_series.expanding().max()
    drawdown = (nav_series - peak) / peak
    max_drawdown = drawdown.min()

    result = {
        'nav': nav_series,
        'total_return': total_return,
        'annual_return': annual_return,
        'sharpe_ratio': sharpe,
        'max_drawdown': max_drawdown,
        'daily_ret': daily_ret,
        'num_trades': len(rebalance_dates) - 1
    }

    # 绘制净值曲线
    if save_path:
        fig, ax = plt.subplots(figsize=(12, 6))
        nav_series.plot(ax=ax, title='Multi-factor Strategy NAV')
        ax.grid(True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
        plt.close(fig)

    return result