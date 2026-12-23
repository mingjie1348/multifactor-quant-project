"""
主流程脚本
运行整个多因子模型：加载数据 -> 计算因子 -> 预处理 -> 因子检验 -> 保存结果
"""

import os
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt

# 导入自定义模块
from src.config import START_DATE, END_DATE, FREQ, RESULTS_DIR, N_GROUPS, PERIODS_PER_YEAR
from src.storage import get_store
from src.factor_calc import (
    calc_momentum,
    calc_volatility,
    calc_volume_ratio,
    calc_amihud,
    calc_turnover_ratio,
    calc_alpha13,
    calc_bm_log
)
from src.factor_preprocess import factor_process
from src.factor_test import (
    calculate_ic,
    plot_ic,
    factor_group_returns,
    plot_group_cumulative,
    long_short_backtest
)
from src.utils import get_rebalance_dates, get_stocks
from src.backtest import backtest
from src.factor_registry import FACTOR_REGISTRY

def ensure_dirs():
    """确保所需目录存在"""
    os.makedirs(RESULTS_DIR, exist_ok=True)


def load_raw_data():
    """从 DuckDB 加载原始面板数据（index=交易日，columns=股票代码）"""
    print("从 DuckDB 加载原始数据...")
    store = get_store()
    data = store.load_raw_panels()
    for name, df in data.items():
        print(f"  已加载 {name}: {df.shape}")
    return data


def prepare_target(df_close, horizon=10):
    """计算未来收益目标：未来 horizon 日收益率"""
    df_close_future = df_close.shift(-horizon)
    df_target = df_close_future / df_close - 1
    return df_target


def main():
    # 1. 确保目录存在
    ensure_dirs()

    # 2. 加载数据（数据库含最新全量行情；研究窗口由 config 的 START_DATE/END_DATE 控制）
    raw_data = load_raw_data()
    if not raw_data:
        print("未加载到任何数据，程序退出。")
        return

    # 3. 因子：与当前行情版本一致的缓存直接加载；行情增量更新后做增量计算；否则全量计算
    store = get_store()
    factor_names = [info['name'] for info in FACTOR_REGISTRY]

    if store.factors_ready(factor_names):
        print("\n检测到 DuckDB 中已有与当前行情版本一致的预处理因子，直接加载（跳过因子计算与预处理）...")
        processed_factors = store.load_factors(factor_names, start=START_DATE, end=END_DATE)
    elif store.can_increment_factors(FACTOR_REGISTRY):
        print("\n检测到行情已增量更新，开始增量计算新增交易日的因子...")
        from src.updater import update_factors
        update_factors(store=store, raw_data=raw_data)
        processed_factors = store.load_factors(factor_names, start=START_DATE, end=END_DATE)
    else:
        print("\nDuckDB 中无可用因子（不存在或因子定义变化），开始全量计算原始因子...")
        factors = {}
        for factor_info in FACTOR_REGISTRY:
            name = factor_info['name']
            func = factor_info['func']
            kwargs = factor_info.get('kwargs', {})
            data_deps = factor_info.get('data_deps', [])
            # 从 raw_data 中按顺序取出所需数据
            args = [raw_data[dep] for dep in data_deps]
            factors[name] = func(*args, **kwargs)

        print("\n因子预处理（去极值、中性化、标准化）...")
        processed_factors = {}
        for name, df in factors.items():
            print(f"  处理因子 {name}...")
            processed_factors[name] = factor_process(df, raw_data['market_cap'], raw_data['industry'])
        # 原始因子释放，降低写库时的内存峰值
        del factors

        # 写入 DuckDB（整体替换 factor_panel，并记录因子元信息与行情版本）
        print("  保存预处理因子到 DuckDB factor_panel...")
        store.save_factors(processed_factors, meta=FACTOR_REGISTRY)
        print("    已保存到 DuckDB（data/market.duckdb -> factor_panel 表）")
        processed_factors = {name: df.loc[START_DATE:END_DATE] for name, df in processed_factors.items()}

    # 根据注册表自动统一因子方向
    for factor_info in FACTOR_REGISTRY:
        name = factor_info['name']
        if factor_info.get('is_negative', False):
            processed_factors[name] = -processed_factors[name]

    # 4. 研究窗口：只使用 config.START_DATE ~ END_DATE 的行情做检验与回测
    df_close = raw_data['close'].loc[START_DATE:END_DATE]
    del raw_data

    # 5. 准备目标收益（未来10日收益率）
    print("\n计算未来10日收益目标...")
    df_target = prepare_target(df_close, horizon=10)

    # 后续 IC 检验、分组检验、回测等使用 processed_factors
    factor_df_list = [processed_factors[name] for name in factor_names]

    # 6. 获取调仓日期（直接使用收盘价面板的交易日索引，无需外部数据接口）
    print("获取调仓日期...")
    trading_dates = df_close.index.tolist()
    rebalance_dates = get_rebalance_dates(trading_dates, START_DATE, END_DATE, freq=FREQ)
    print(f"共 {len(rebalance_dates)} 个调仓日期")

    # 7. 因子 IC 检验
    print("\n计算因子 IC...")
    ic_df = calculate_ic(factor_df_list, factor_names, df_target, rebalance_dates)
    ic_df.to_csv(os.path.join(RESULTS_DIR, "ic_series.csv"))
    print("IC 序列已保存到 results/ic_series.csv")

    # 绘制 IC 图并保存
    ic_fig, ic_stats = plot_ic(ic_df.dropna(), std_bands=[1, 2])
    ic_fig.savefig(os.path.join(RESULTS_DIR, "ic_plot.png"), dpi=150, bbox_inches='tight')
    print("IC 图已保存到 results/ic_plot.png")
    ic_stats.to_csv(os.path.join(RESULTS_DIR, "ic_statistics.csv"))

    # 8. 分组检验和多空检验（对所有因子循环）
    print("\n进行分组检验和多空检验...")
    for name in factor_names:
        print(f"处理因子 {name} ...")
        factor_df = processed_factors[name]

        # 分组检验
        group_ret = factor_group_returns(factor_df, df_target, rebalance_dates, n_groups=N_GROUPS)
        if group_ret.empty:
            print(f"  因子 {name} 分组检验无有效数据，跳过")
            continue

        # 保存分组收益 CSV
        group_ret.to_csv(os.path.join(RESULTS_DIR, f"{name}_group_returns.csv"))

        # 绘制并保存分组累计收益图（关闭窗口）
        fig_group = plot_group_cumulative(
            group_ret,
            save_path=os.path.join(RESULTS_DIR, f"{name}_group_cumulative.png"),
            show=False
        )
        plt.close(fig_group)   # 保险起见再关闭一次

        # 多空组合绩效（同时保存多空净值图）
        ls_ret, perf, fig_ls = long_short_backtest(
            group_ret,
            long_group=f'G{N_GROUPS}',
            short_group='G1',
            periods_per_year=PERIODS_PER_YEAR,
            save_path=os.path.join(RESULTS_DIR, f"{name}_long_short_cumulative.png"),
            show=False
        )
        # 保存多空绩效 CSV
        perf.to_csv(os.path.join(RESULTS_DIR, f"{name}_long_short_performance.csv"), index=False)
        plt.close(fig_ls)     # 关闭多空图

        print(f"  已保存 {name} 的分组收益、分组图、多空绩效、多空净值图")
    print("所有因子检验完成！")
    
    # 9. 简单多因子回测
    print("\n开始回测...")
    from src.backtest import backtest

    # 构建因子字典（使用所有预处理后的因子）
    factor_dfs_for_backtest = processed_factors  # 或选择部分因子

    # 获取调仓日期（与IC检验相同）
    # rebalance_dates 已经在前面计算过了

    # 回测结果
    backtest_result = backtest(
        factor_dfs=factor_dfs_for_backtest,
        close_df=df_close,
        rebalance_dates=rebalance_dates,
        stock_pool_func=get_stocks,   # 从 src.utils 导入
        top_pct=0.1,
        min_stocks=5,
        commission=0.0003,
        save_path=os.path.join(RESULTS_DIR, 'backtest_nav.png')
    )

    # 输出绩效指标
    print(f"总收益率: {backtest_result['total_return']:.2%}")
    print(f"年化收益率: {backtest_result['annual_return']:.2%}")
    print(f"夏普比率: {backtest_result['sharpe_ratio']:.3f}")
    print(f"最大回撤: {backtest_result['max_drawdown']:.2%}")

    # 保存绩效指标到 CSV
    perf_metrics = pd.DataFrame({
        'Total Return': [backtest_result['total_return']],
        'Annual Return': [backtest_result['annual_return']],
        'Sharpe Ratio': [backtest_result['sharpe_ratio']],
        'Max Drawdown': [backtest_result['max_drawdown']],
        'Num Trades': [backtest_result['num_trades']]
    })
    perf_metrics.to_csv(os.path.join(RESULTS_DIR, 'backtest_performance.csv'), index=False)

    print("回测完成，结果已保存。")


if __name__ == "__main__":
    main()