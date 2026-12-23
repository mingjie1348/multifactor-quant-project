"""
增量更新：行情数据 + 因子（DuckDB）

功能：
1. ``update_factors``：在已有 factor_panel 的基础上，仅对新增交易日重算因子并追加写入：
   - 取写回起点之前 ``max(window) + 5`` 个交易日作为预热窗口（滚动指标需要历史数据），
     在预热窗口上计算原始因子，只对写回起点之后的日期做截面预处理（去极值 / 中性化 / 标准化），
     再调用 ``DataStore.append_factors`` 只写入新日期行；
   - 若行业分类历史有修订且影响已存储因子日期，则从修订日期起一并重算（``meta.factor_recompute_from``）；
   - 因子定义变化（列不一致 / 参数变化 / 面板不完整）时拒绝增量，需全量重算。
2. ``incremental_update``：先增量更新行情（``data_loader.update_market_data``），再增量更新因子。
3. 命令行：
   python -m src.updater                     # 更新行情 + 因子到最新（默认今天）
   python -m src.updater --end-date 2026-12-23
   python -m src.updater --data-only         # 只更新行情
   python -m src.updater --factors-only      # 只更新因子（行情已在库中）
"""

from __future__ import annotations

import os
import sys
import time
import argparse

import pandas as pd

try:
    from src.config import DB_PATH
    from src.storage import DataStore, get_store
    from src.factor_registry import FACTOR_REGISTRY
    from src.factor_preprocess import factor_process
except ImportError:  # 允许直接运行 python src/updater.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import DB_PATH
    from src.storage import DataStore, get_store
    from src.factor_registry import FACTOR_REGISTRY
    from src.factor_preprocess import factor_process


def _factor_max_window(meta) -> int:
    """注册表中所有因子滚动窗口的最大值（决定增量重算需要的预热交易日数）。"""
    windows = [int(m.get('kwargs', {}).get('window', 0) or 0) for m in meta]
    return max(windows) if windows else 0


def update_factors(store: DataStore | None = None, meta: list | None = None,
                   raw_data: dict | None = None, verbose: bool = True) -> dict:
    """
    增量更新预处理因子（只写新增交易日 / 行业修订影响日期的行）。

    参数：
        store: DataStore（默认全局默认库）
        meta: 因子注册表列表（默认 FACTOR_REGISTRY）
        raw_data: 已加载的原始面板字典（可选；main.py 中已全量加载时可直接传入避免重复读库）
        verbose: 是否打印进度
    返回：
        {'updated': bool, 'version', 'rows', 'dates', ...}
    说明：
        - 原始因子在 [calc_start, 最新交易日] 窗口计算，write_start 之后才做预处理与写库；
        - 行情版本与因子版本同步后，``store.factors_ready`` 将返回 True。
    """
    store = store or get_store()
    meta = list(meta or FACTOR_REGISTRY)
    names = [str(m['name']) for m in meta]

    if not store.can_increment_factors(meta):
        raise RuntimeError(
            '当前 factor_panel 不支持增量更新（因子定义/列不一致或面板不完整），'
            '请运行全量计算：python main.py'
        )
    con = store.connect()
    bars_dates = store.get_trading_dates()
    _, factor_end = store.factor_bounds()
    _, bars_end = store.bar_bounds()
    bars_version = store._get_meta(con, 'bars_updated_at')

    new_dates = bars_dates[bars_dates > factor_end] if factor_end is not None else bars_dates
    hint_raw = store._get_meta(con, 'factor_recompute_from')
    hint_ts = pd.Timestamp(hint_raw) if hint_raw else None
    if hint_ts is not None and factor_end is not None and hint_ts > factor_end:
        hint_ts = None  # 修订发生在已存储因子之后，新日期重算即可覆盖

    if len(new_dates) == 0 and hint_ts is None:
        # 无新增交易日：仅把因子版本同步到当前行情版本（例如行情重写但日期未变）
        if bars_version is not None:
            store.sync_factor_version()
        if verbose:
            print('因子已与行情版本对齐，无新增交易日需要计算。')
        return {'updated': False, 'version': bars_version, 'rows': 0, 'dates': 0}

    candidates = []
    if len(new_dates):
        candidates.append(pd.Timestamp(new_dates[0]))
    if hint_ts is not None:
        candidates.append(hint_ts)
    write_start = min(candidates)
    # 写回起点对其到不早于该日期的第一个交易日（用于定位预热窗口）
    first_pos = int(bars_dates.get_loc(bars_dates[bars_dates >= write_start][0]))
    # 预热窗口：覆盖最大滚动窗口，并额外留 30 个交易日缓冲（长停牌股票 pct_change 的 pad 边界等）
    warmup = _factor_max_window(meta) + 30
    calc_start = bars_dates[max(0, first_pos - warmup)]
    if verbose:
        print(f'因子增量更新：写回起点 {write_start:%Y-%m-%d}（首个交易日 '
              f'{bars_dates[first_pos]:%Y-%m-%d}），计算起点 {calc_start:%Y-%m-%d}'
              f'（预热 {warmup} 个交易日），行情版本 {bars_version}')

    # 加载计算窗口的原始面板
    if raw_data is not None:
        raw_win = {k: v.loc[v.index >= calc_start] for k, v in raw_data.items()}
    else:
        raw_win = store.load_raw_panels(start=calc_start)

    # 窗口内计算原始因子（预热期用于滚动窗口）
    factors = {}
    for m in meta:
        args = [raw_win[dep] for dep in m.get('data_deps', [])]
        factors[m['name']] = m['func'](*args, **m.get('kwargs', {}))

    # 只对写回起点之后的日期做截面预处理
    processed = {}
    for name in names:
        df = factors[name]
        df = df.loc[df.index >= write_start]
        if verbose:
            print(f'  处理因子 {name}（{len(df)} 个交易日）...', flush=True)
        processed[name] = factor_process(df, raw_win['market_cap'], raw_win['industry'])
    del factors, raw_win

    stats = store.append_factors(processed, start_date=write_start, meta=meta, verbose=verbose)

    # 清除行业修订提示（本次写回已覆盖）
    if hint_raw is not None:
        store._set_meta(con, {'factor_recompute_from': None})
        con.execute('CHECKPOINT')

    if verbose:
        print(f"因子增量更新完成：写回 {stats['dates'].min().date()} ~ "
              f"{stats['dates'].max().date()} 共 {len(stats['dates'])} 个交易日 / "
              f"{stats['rows']:,} 行，版本 {stats['version']}")
    return {
        'updated': True,
        'version': stats['version'],
        'rows': stats['rows'],
        'dates': len(stats['dates']),
        'dates_start': str(stats['dates'].min().date()),
        'dates_end': str(stats['dates'].max().date()),
        'write_start': str(write_start.date()),
        'calc_start': str(calc_start.date()),
        'bars_end': str(bars_end.date()),
    }


def incremental_update(end_date=None, db_path=None, data_only: bool = False,
                       factors_only: bool = False, max_existing=None, max_new=None,
                       workers=None, verbose: bool = True) -> dict:
    """增量更新入口：行情（可选）→ 因子（可选）。"""
    if data_only and factors_only:
        raise ValueError('--data-only 与 --factors-only 不能同时指定')
    db_path = db_path or DB_PATH
    t0 = time.time()
    info: dict = {}
    if not factors_only:
        from src.data_loader import update_market_data
        info['data'] = update_market_data(
            end_date=end_date, db_path=db_path, max_existing=max_existing,
            max_new=max_new, workers=workers, verbose=verbose)
    if not data_only:
        store = DataStore(db_path)
        try:
            data_info = info.get('data')
            need_factor_check = data_info is None or data_info.get('updated', False)
            if need_factor_check:
                info['factors'] = update_factors(store=store, verbose=verbose)
            else:
                info['factors'] = {'updated': False}
        finally:
            store.close()
    if verbose:
        print(f'增量更新结束，总用时 {time.time() - t0:.1f}s')
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description='增量更新行情与因子（DuckDB）')
    parser.add_argument('--db', default=None, help='DuckDB 路径（默认 config.DB_PATH）')
    parser.add_argument('--end-date', default=None,
                        help='目标结束日期 YYYY-MM-DD（默认今天；行情已包含则自动跳过）')
    parser.add_argument('--data-only', action='store_true', help='只更新行情')
    parser.add_argument('--factors-only', action='store_true', help='只增量计算因子')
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
