"""
存储层周级备份、恢复演练与分区演进预案。

不改变核心业务数据：仅把 market.duckdb 与 Parquet 事实层打包成可校验归档，
并在隔离目录解包后调用 ``python -m src.storage validate`` 完成恢复演练。

命令行::
    python scripts/storage_backup.py backup --out /tmp/backup
    python scripts/storage_backup.py restore --archive /tmp/backup/storage_YYYYMMDD.tar.gz --dest /tmp/restore
    python scripts/storage_backup.py plan
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import subprocess
import sys
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.config import DB_PATH, CACHE_DIR  # noqa: E402
from src import storage as st  # noqa: E402

PARQUET_ROOT = st.PARQUET_DIR


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _add_parquet(tar: tarfile.TarFile, root: str, arc_prefix: str):
    """打包 Parquet 事实层，排除硬链接快照与临时目录。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(('.', '_')))
        for fn in sorted(filenames):
            if not fn.endswith('.parquet'):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, '/')
            tar.add(full, arcname=f'{arc_prefix}/{rel}', recursive=False)


def backup(out_dir: str) -> dict:
    """生成带 sha256 清单的周级归档（gzip level 1，避免额外压缩依赖）。"""
    os.makedirs(out_dir, exist_ok=True)
    tag = datetime.date.today().strftime('%Y%m%d')
    archive = os.path.join(out_dir, f'storage_{tag}.tar.gz')
    sha_file = archive + '.sha256'
    t0 = time.time()
    with tarfile.open(archive, 'w:gz', compresslevel=1) as tar:
        if os.path.exists(DB_PATH):
            tar.add(DB_PATH, arcname='market.duckdb', recursive=False)
        if os.path.exists(PARQUET_ROOT):
            _add_parquet(tar, PARQUET_ROOT, 'parquet')
    digest = _sha256(archive)
    with open(sha_file, 'w', encoding='utf-8') as f:
        f.write(f'{digest}  {os.path.basename(archive)}\n')
    size_mb = round(os.path.getsize(archive) / 1048576, 1)
    print(f'[backup] {archive}  {size_mb} MB  sha256={digest}  用时 {time.time() - t0:.1f}s')
    return {'archive': archive, 'sha256': digest, 'size_mb': size_mb,
            'seconds': round(time.time() - t0, 1)}


def restore(archive: str, dest: str) -> dict:
    """校验 sha256 → 解包到隔离目录 → 运行 validate 完成恢复演练。"""
    sha_file = archive + '.sha256'
    if os.path.exists(sha_file):
        expected = open(sha_file, encoding='utf-8').read().split()[0]
        got = _sha256(archive)
        if got != expected:
            raise RuntimeError(f'归档校验失败：{got} != {expected}')
        print(f'[restore] sha256 校验通过：{got}')
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(archive, 'r:gz') as tar:
        try:
            tar.extractall(dest, filter='data')
        except TypeError:  # Python < 3.12
            tar.extractall(dest)
    db_file = os.path.join(dest, 'market.duckdb')
    pq_dir = os.path.join(dest, 'parquet')
    if not os.path.exists(db_file) or not os.path.isdir(pq_dir):
        raise RuntimeError('归档缺少 market.duckdb 或 parquet 目录')
    # 恢复后路径可能变化，仅重绑定 meta 中的目录指针（业务数据不变）
    import duckdb
    con = duckdb.connect(db_file)
    try:
        con.execute("UPDATE meta SET value = ? WHERE key = 'bars_parquet_dir'",
                    [os.path.join(pq_dir, 'bars')])
    finally:
        con.close()
    env = dict(os.environ)
    env['QUANT_DB_PATH'] = db_file
    env['QUANT_PARQUET_DIR'] = pq_dir
    cmd = [sys.executable, '-m', 'src.storage', 'validate']
    res = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    print(res.stdout.strip() or res.stderr.strip())
    if res.returncode != 0:
        raise RuntimeError(f'恢复演练 validate 失败（exit={res.returncode}）：{res.stderr.strip()}')
    print(f'[restore] 恢复演练通过：{dest}')
    return {'dest': dest, 'validated': True}


def plan() -> dict:
    """输出分区演进预案与当前容量阈值判断。"""
    years = st._year_dirs()
    year_sizes = {}
    for y in years:
        d = os.path.join(st.BARS_PARQUET_DIR, f'y={y}')
        year_sizes[y] = round(sum(os.path.getsize(os.path.join(d, f))
                                  for f in os.listdir(d) if f.endswith('.parquet')) / 1048576, 1)
    max_year = max(year_sizes.values()) if year_sizes else 0.0
    store = st.get_store()
    n_codes = len(store.load_instruments())
    n_dates = len(store.get_trading_dates())
    store.close()
    annual_grid = min(242, n_dates) * n_codes
    trigger_year = max_year > 100.0
    trigger_rows = annual_grid > 4_000_000
    print('[plan] 当前分区策略：按年 y=YYYY，ZSTD，row_group=200000')
    print(f'[plan] 年份分区 {len(years)} 个，最大单年 {max_year} MB；'
          f'单年网格约 {min(242, n_dates)} 交易日 x {n_codes} 只 = {annual_grid:,} 行')
    print(f'[plan] 演进触发阈值：单年 >100MB（当前 {max_year} MB）或单年网格 >400 万行'
          f'（当前 {annual_grid:,}），满足={trigger_year or trigger_rows}')
    print('[plan] 触发后预案：PARTITION_BY (y, m) 按月分区；若单股查询 >100ms，'
          '再增加按代码桶 bucket=hash(order_book_id)%N，并同步更新 LAYOUT_CONTRACT / SCHEMA_FINGERPRINT')
    return {'max_year_mb': max_year, 'annual_grid': annual_grid,
            'trigger': trigger_year or trigger_rows, 'year_sizes_mb': year_sizes}


def main(argv=None):
    p = argparse.ArgumentParser(description='存储层周级备份、恢复演练与分区演进预案')
    sub = p.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('backup', help='生成带 sha256 的周级归档')
    b.add_argument('--out', required=True, help='归档输出目录')
    r = sub.add_parser('restore', help='校验并解包归档，执行 validate 恢复演练')
    r.add_argument('--archive', required=True)
    r.add_argument('--dest', required=True)
    sub.add_parser('plan', help='输出分区演进预案与容量阈值')
    args = p.parse_args(argv)
    if args.cmd == 'backup':
        backup(args.out)
    elif args.cmd == 'restore':
        restore(args.archive, args.dest)
    elif args.cmd == 'plan':
        plan()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
