"""
行情增量更新（DuckDB）

V3.0 起主策略直接在回测时从 bars 计算因子，不再依赖遗留的 factor_panel 表，
因此本模块只负责增量更新行情数据（data_loader.update_market_data）。

命令行：
    python -m src.updater                     # 更新行情到最新（默认今天）
    python -m src.updater --end-date 2026-12-23
    python -m src.updater --data-only         # 兼容旧参数（等价默认行为）
"""

from __future__ import annotations

import os
import sys
import time
import argparse

try:
    from src.config import DB_PATH
except ImportError:  # 允许直接运行 python src/updater.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import DB_PATH


def incremental_update(end_date=None, db_path=None, data_only: bool = True,
                       factors_only: bool = False, max_existing=None, max_new=None,
                       workers=None, verbose: bool = True) -> dict:
    """增量更新行情入口。"""
    if factors_only:
        raise ValueError('V3.0 已移除遗留 factor_panel：主策略因子在回测时由 bars 实时计算，无需单独更新。')
    from src.data_loader import update_market_data
    t0 = time.time()
    info = {'data': update_market_data(
        end_date=end_date, db_path=db_path or DB_PATH, max_existing=max_existing,
        max_new=max_new, workers=workers, verbose=verbose)}
    if verbose:
        print(f'增量更新结束，总用时 {time.time() - t0:.1f}s')
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description='增量更新行情（DuckDB）')
    parser.add_argument('--db', default=None, help='DuckDB 路径（默认 config.DB_PATH）')
    parser.add_argument('--end-date', default=None,
                        help='目标结束日期 YYYY-MM-DD（默认今天；行情已包含则自动跳过）')
    parser.add_argument('--data-only', action='store_true', help='兼容旧参数（默认即只更新行情）')
    parser.add_argument('--factors-only', action='store_true', help='已废弃：V3.0 无独立因子表')
    parser.add_argument('--max-existing', type=int, default=None,
                        help='调试：限制参与更新的已有股票数量')
    parser.add_argument('--max-new', type=int, default=None,
                        help='调试：限制参与更新的新上市股票数量')
    parser.add_argument('--workers', type=int, default=None, help='下载并发线程数')
    args = parser.parse_args(argv)
    incremental_update(
        end_date=args.end_date, db_path=args.db, data_only=args.data_only,
        factors_only=args.factors_only, max_existing=args.max_existing,
        max_new=args.max_new, workers=args.workers)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
