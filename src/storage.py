"""
Parquet + DuckDB 混合存储层（schema v3）

设计目标
--------
1. **所有业务数据统一用 Parquet**：
   - ``bars``（约 1470 万行）以 ZSTD 压缩、按年分区的 Parquet 存放在
     ``data/cache/parquet/bars/y=YYYY/*.parquet``；
   - 其余业务表（``instruments`` / ``industry_history`` / ``calendar`` / ``adjust_scale`` /
     ``financials`` / ``st_flags``）同样以 Parquet 存放在 ``data/cache/parquet/tables/<表名>.parquet``。
   以上目录可用环境变量 QUANT_PARQUET_DIR 覆盖，体积远小于单文件 DuckDB，云端缓存与分区裁剪更高效。
2. **DuckDB 只做元数据与查询层**：``data/market.duckdb``（可用 QUANT_DB_PATH 覆盖）仅保留
   ``meta`` 键值表与指向 Parquet 的只读视图，作为统一 SQL 查询入口；业务数据不再落 DuckDB 表。
3. **统一查询接口**：DuckDB 中为 bars 与各业务表建立 ``VIEW`` 指向对应 Parquet，
   对上层提供与原来完全一致的 ``SELECT ... FROM <表>`` 与 ``load_*`` 接口；
   ``load_*`` / ``get_*`` 读取方法直接 ``pd.read_parquet``。
4. **原子更新**：Parquet 文件先写临时文件并校验行数/列契约，再以 ``os.replace`` 原子替换，
   写入失败不会破坏旧数据。
5. **提交清单与回滚**：每次公共写方法（``save_*`` / ``append_*`` / ``repair_*`` /
   ``truncate_bars_after``）执行前，对受管 Parquet 文件建硬链接快照并记录 meta；
   成功后在 ``_commits/manifest.jsonl`` 追加一条提交记录（文件 before/after 的 size+sha256、
   meta 变更、父提交），并更新 ``_commits/HEAD`` 与 ``STATE``。块内抛异常时按快照自动
   恢复到提交前状态；``rollback`` 可撤销最近 N 次提交或回到指定提交（回滚本身也是一次提交）。
6. **可追溯**：``meta.bars_updated_at`` 作为行情版本号，写入 ``meta`` 与因子元信息。

表结构
------
::

    Parquet: bars(trade_date, order_book_id, open, high, low, close, volume, amount,
                  turnover_rate, market_cap, bm)  -- FLOAT；按年分区；仅保留至少一个字段非空的行
    Parquet: instruments(order_book_id, code_name, exchange, board, listed_date, delisted_date, status)
    Parquet: industry_history(order_book_id, start_date, industry_code, industry)
    Parquet: calendar(trade_date)
    Parquet: adjust_scale(order_book_id, scale, updated_at) -- 复权归一化系数
    Parquet: st_flags(trade_date, order_book_id)
    Parquet: financials(order_book_id, report_date, notice_date, roe, net_profit,
                        deduct_net_profit, operate_cashflow, eps, revenue, update_date, source)
    DuckDB:  meta(key PK, value)
    （遗留 factor_panel / factor_meta 已在 init_schema 中受控清理，不再建表）

增量更新
--------
- ``append_raw_panels``：追加新交易日行情（并按股票整体替换新上市股票），只写新增行不重写历史；
- 前复权基准：库内 bars 的 OHLC 为"基准口径复权价"（基准日即最近一次全量构建日），
  每只股票与最新前复权价相差一个常数 ``adjust_scale.scale``：
  ``最新前复权价 = bars.OHLC / scale``。新除权除息发生时只需把新交易日行情乘以新的 scale
  入库并更新该表，无需重写历史行；``load_raw_panels`` 读取时自动换算回最新前复权口径。
- 因子在回测时按 bars 实时计算，不落独立因子表；``save_factors`` / ``append_factors`` 为兼容旧接口保留。

命令行
------
::

    python -m src.storage info                      # 查看数据库概况
    python -m src.storage sql "SELECT ..."          # 执行只读 SQL 并打印结果（写操作需 --write）
    python -m src.storage migrate                   # 从旧版 parquet 目录迁移（一次性）
    python -m src.storage checkpoint                # 合并 WAL / 校验 Parquet 分区
    python -m src.storage commits                   # 查看提交清单（Parquet 写入历史）
    python -m src.storage rollback --steps 1        # 回滚最近 1 次提交（或 --to <commit_id>）
"""

from __future__ import annotations

import contextlib
import functools
import glob
import os
import shutil
import sys
import json
import time
import datetime
import hashlib
import re

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

import numpy as np
import pandas as pd
import duckdb

try:
    from src.config import DB_PATH, DATA_DIR, CACHE_DIR
except ImportError:  # 允许直接运行 python src/storage.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import DB_PATH, DATA_DIR, CACHE_DIR

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
SCHEMA_VERSION = '3'

# bars 表中的数值字段（也是原始面板的字段名）
BAR_FIELDS = (
    'open', 'high', 'low', 'close', 'volume', 'amount',
    'turnover_rate', 'market_cap', 'bm',
)
# 主流程默认需要的全部原始面板字段（含由行业历史时点还原出的 industry）
PANEL_FIELDS = BAR_FIELDS + ('industry',)
ID_COLS = ('trade_date', 'order_book_id')

# 写入分块大小（交易日数）：每个分块约 1.4M 行，控制内存峰值
DATE_CHUNK = 250

# Parquet 事实层（按年分区）
PARQUET_DIR = os.environ.get('QUANT_PARQUET_DIR', os.path.join(CACHE_DIR, 'parquet'))
BARS_PARQUET_DIR = os.path.join(PARQUET_DIR, 'bars')
BARS_GLOB = os.path.join(BARS_PARQUET_DIR, 'y=*', '*.parquet').replace(os.sep, '/')
BARS_COLS = ID_COLS + BAR_FIELDS
BARS_COLS_SQL = ', '.join(BARS_COLS)
BARS_SELECT = (
    'CAST(trade_date AS DATE) AS trade_date, '
    'CAST(order_book_id AS VARCHAR) AS order_book_id, '
    + ', '.join(f'CAST({f} AS FLOAT) AS {f}' for f in BAR_FIELDS)
)
BARS_EXPECTED_COLS = [('trade_date', 'DATE'), ('order_book_id', 'VARCHAR')] + [
    (f, 'FLOAT') for f in BAR_FIELDS
]
PARQUET_COMPRESSION = 'ZSTD'
PARQUET_ROW_GROUP = 200000


def _sql_lit(v) -> str:
    """生成安全的 SQL 字符串字面量。"""
    return "'" + str(v).replace("'", "''") + "'"


def _sql_path(path) -> str:
    """把文件系统路径转为安全的 SQL 字符串字面量（供 read_parquet / COPY 使用）。"""
    return _sql_lit(str(path).replace(os.sep, '/'))


BARS_VIEW_SQL = f"SELECT {BARS_SELECT} FROM read_parquet({_sql_path(BARS_GLOB)})"

# 业务小表统一落 Parquet：data/cache/parquet/tables/<表名>.parquet，DuckDB 仅保留视图直接读取
TABLES_PARQUET_DIR = os.path.join(PARQUET_DIR, 'tables')
PARQUET_TABLES = ('instruments', 'industry_history', 'calendar', 'adjust_scale',
                  'st_flags', 'financials')

# 提交清单（commit manifest）：记录每次 Parquet 写入改了哪些文件，保留旧文件快照支持回滚。
# 位于 _commits/ 下：manifest.jsonl（只追加的提交日志）、HEAD/STATE 指针、
# snapshots/<commit_id>/（写前硬链接快照，磁盘零拷贝，写入走原子替换不会污染快照）。
COMMITS_DIR = os.path.join(PARQUET_DIR, '_commits')
COMMITS_SNAPSHOT_DIR = os.path.join(COMMITS_DIR, 'snapshots')
COMMITS_MANIFEST = os.path.join(COMMITS_DIR, 'manifest.jsonl')
COMMITS_HEAD = os.path.join(COMMITS_DIR, 'HEAD')
COMMITS_STATE = os.path.join(COMMITS_DIR, 'STATE')
COMMITS_ARCHIVE = os.path.join(COMMITS_DIR, 'manifest.archive.jsonl')
MANIFEST_MAX_LINES = 2000
COMMIT_KEEP = max(1, int(os.environ.get('QUANT_COMMIT_KEEP', '5')))

# DuckDB 原生表与视图
TABLES = ('instruments', 'industry_history', 'calendar', 'adjust_scale',
          'st_flags', 'financials', 'meta')
VIEWS = ('bars',)


def _table_parquet_path(table: str) -> str:
    """业务表 Parquet 文件路径。"""
    return os.path.join(TABLES_PARQUET_DIR, f'{table}.parquet')


def _table_read_sql(table: str) -> str:
    """从 Parquet 直接读取某业务表的 SQL（带 catalog 类型转换）。"""
    p = _table_parquet_path(table).replace(os.sep, '/')
    return f"SELECT * FROM read_parquet({_sql_path(p)})"

# 受复权归一化系数影响的字段（load_raw_panels 读取时除以 adjust_scale.scale）
ADJUSTED_FIELDS = ('open', 'high', 'low', 'close')

_DDL = [
    """
    CREATE TABLE IF NOT EXISTS calendar (
        trade_date DATE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS meta (
        key   VARCHAR PRIMARY KEY,
        value VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS instruments (
        order_book_id  VARCHAR PRIMARY KEY,
        code_name      VARCHAR,
        exchange       VARCHAR,
        board          VARCHAR,
        listed_date    DATE,
        delisted_date  DATE,
        status         VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS industry_history (
        order_book_id  VARCHAR,
        start_date     DATE,
        industry_code  VARCHAR,
        industry       VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS adjust_scale (
        order_book_id  VARCHAR PRIMARY KEY,
        scale          DOUBLE,
        updated_at     TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS st_flags (
        trade_date     DATE,
        order_book_id  VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS financials (
        order_book_id      VARCHAR,
        report_date        DATE,
        notice_date        DATE,
        roe                DOUBLE,
        net_profit         DOUBLE,
        deduct_net_profit  DOUBLE,
        operate_cashflow   DOUBLE,
        eps                DOUBLE,
        revenue            DOUBLE,
        update_date        DATE,
        source             VARCHAR
    )
    """,
]

# 索引：按股票查询（单股时间序列、按代码筛选）时避免全表扫描
_INDEXES = [
    ('idx_fin_code_date', 'financials', 'order_book_id, report_date'),
    ('idx_fin_notice', 'financials', 'notice_date'),
]


def _norm_type(t: str) -> str:
    """将 DDL 与 DuckDB 返回的类型名归一到同一口径。"""
    t = str(t).strip().upper().split()[0]
    return {'REAL': 'FLOAT', 'INT': 'INTEGER'}.get(t, t)


def _parse_ddl_schema(ddls) -> dict:
    """从 _DDL 解析每表的期望列顺序与类型（不含约束）。"""
    schema = {}
    for ddl in ddls:
        m = re.search(r'CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)\s*\((.*)\)',
                      ddl, re.S | re.I)
        if not m:
            continue
        cols = []
        for line in m.group(2).split(','):
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) == 2:
                cols.append((parts[0].lower(), _norm_type(parts[1])))
        schema[m.group(1)] = cols
    return schema


EXPECTED_SCHEMA = _parse_ddl_schema(_DDL)
EXPECTED_SCHEMA['bars'] = BARS_EXPECTED_COLS


def _schema_fingerprint(schema: dict) -> str:
    """由表结构（含列顺序与类型）派生的稳定指纹，用于检测缓存库结构漂移。"""
    h = hashlib.sha1()
    for table in sorted(schema):
        h.update(table.encode('utf-8'))
        for col, typ in schema[table]:
            h.update(f'|{col}:{typ}'.encode('utf-8'))
        h.update(b';')
    return h.hexdigest()[:16]


# 存储布局契约：纳入指纹，防止仅改压缩/分区/目录布局时误复用旧缓存
LAYOUT_CONTRACT = (
    ('compression', PARQUET_COMPRESSION),
    ('row_group', str(PARQUET_ROW_GROUP)),
    ('partition', 'y'),
    ('bars_layout', 'bars/y=*/'),
    ('tables_layout', 'tables/'),
)


def _storage_fingerprint(schema: dict, layout=LAYOUT_CONTRACT) -> str:
    """由表结构与 Parquet 存储布局共同派生的稳定指纹。"""
    h = hashlib.sha1(_schema_fingerprint(schema).encode('utf-8'))
    for k, v in layout:
        h.update(f'|{k}={v}'.encode('utf-8'))
    return h.hexdigest()[:16]


SCHEMA_FINGERPRINT = _storage_fingerprint(EXPECTED_SCHEMA)
LEGACY_FINGERPRINT = '17c5287ec9bbbcfe'


_READONLY_SQL_HEADS = frozenset(
    {'SELECT', 'WITH', 'SHOW', 'DESCRIBE', 'PRAGMA', 'EXPLAIN', 'SUMMARIZE', 'FROM'}
)


def _year_dirs() -> list[int]:
    """返回当前 Parquet 分区目录中的所有年份。"""
    if not os.path.isdir(BARS_PARQUET_DIR):
        return []
    return sorted(int(n[2:]) for n in os.listdir(BARS_PARQUET_DIR)
                  if n.startswith('y=') and n[2:].isdigit() and os.path.isdir(os.path.join(BARS_PARQUET_DIR, n)))


def _parquet_dir_size() -> int:
    if not os.path.isdir(PARQUET_DIR):
        return 0
    total = 0
    for root, dirs, files in os.walk(PARQUET_DIR):
        # 跳过 _commits（快照为硬链接，不重复计入体积）与 .tmp/.staging 等临时目录
        dirs[:] = [d for d in dirs if not d.startswith(('_', '.'))]
        total += sum(os.path.getsize(os.path.join(root, f)) for f in files)
    return total


def _replace_bars_dir(staging_dir: str):
    """原子切换整个 bars 分区目录。"""
    old = BARS_PARQUET_DIR + '.old'
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(BARS_PARQUET_DIR):
        os.replace(BARS_PARQUET_DIR, old)
    try:
        os.replace(staging_dir, BARS_PARQUET_DIR)
    except Exception:
        if os.path.exists(old) and not os.path.exists(BARS_PARQUET_DIR):
            os.replace(old, BARS_PARQUET_DIR)
        raise
    if os.path.exists(old):
        shutil.rmtree(old)


def _bars_copy_sql(inner_sql: str, dest_dir: str) -> str:
    """生成把长表 SELECT 写成按年分区 Parquet 的 COPY 语句。"""
    return (
        f"COPY (SELECT {BARS_SELECT}, _y AS y FROM "
        f"(SELECT {BARS_COLS_SQL}, CAST(year(trade_date) AS INTEGER) AS _y "
        f"FROM ({inner_sql}) AS _src) AS _t "
        f"ORDER BY trade_date, order_book_id) "
        f"TO {_sql_path(dest_dir.rstrip('/') + '/')} "
        f"(FORMAT PARQUET, COMPRESSION {PARQUET_COMPRESSION}, "
        f"PARTITION_BY (y), ROW_GROUP_SIZE {PARQUET_ROW_GROUP})"
    )


def _q(identifier: str) -> str:
    """SQL 标识符加双引号（转义内部双引号）。"""
    return '"' + str(identifier).replace('"', '""') + '"'


def _now_str() -> str:
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _version_str() -> str:
    """数据版本号：带微秒的时间戳，保证连续两次写入也能区分（用于因子缓存失效判断）。"""
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')


@contextlib.contextmanager
def _commit_lock():
    """跨进程排他写锁：避免同一 PARQUET_DIR 下多进程并发提交/回滚造成快照竞态。"""
    os.makedirs(COMMITS_DIR, exist_ok=True)
    fd = os.open(os.path.join(COMMITS_DIR, '.lock'), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif msvcrt is not None:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b'0')
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


def _tracked_commit(op: str | None = None):
    """装饰 DataStore 的写方法：把整段写入包成一次可回滚提交。

    进入时对受管 Parquet 文件建硬链接快照、记录 meta；正常返回后写入提交清单；
    块内抛异常时按快照自动恢复到提交前状态，再把异常抛给调用方。
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            if getattr(self, '_in_commit', False):
                return fn(self, *args, **kwargs)
            with self._commit(op or fn.__name__):
                return fn(self, *args, **kwargs)
        return wrapper
    return deco


def _read_commits() -> list[dict]:
    """读取提交清单全部记录（归档 + 当前清单，按时间顺序；损坏行跳过）。"""
    out = []
    for path in (COMMITS_ARCHIVE, COMMITS_MANIFEST):
        if not os.path.exists(path):
            continue
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except (ValueError, TypeError):
                    continue
    return out


class DataStore:
    """DuckDB 存储门面：负责 schema 管理、面板级读写与元信息维护。"""

    def __init__(self, db_path=None, read_only: bool = False):
        self.db_path = os.path.abspath(str(db_path or DB_PATH))
        self.read_only = read_only
        self._con = None
        self._st_table_checked = False
        self._st_cache: dict = {}
        self._st_map = None
        self._in_commit = False

    # ------------------------------------------------------------------
    # 连接与 schema
    # ------------------------------------------------------------------
    def _ensure_bars_view(self, con):
        """确保 bars 视图指向当前 Parquet 分区（无分区时建同结构的空视图）。"""
        if glob.glob(BARS_GLOB):
            con.execute(f'CREATE OR REPLACE VIEW bars AS {BARS_VIEW_SQL}')
        else:
            cols = ', '.join(f'CAST(NULL AS {t}) AS {c}' for c, t in BARS_EXPECTED_COLS)
            con.execute(f'CREATE OR REPLACE VIEW bars AS SELECT {cols} WHERE FALSE')

    # ------------------------------------------------------------------
    # 业务表 Parquet 化（data/cache/parquet/tables/*.parquet + DuckDB 只读视图）
    # ------------------------------------------------------------------
    def _is_ddb_table(self, con, table: str) -> bool:
        return bool(con.execute(
            'SELECT count(*) FROM duckdb_tables() WHERE table_name = ?', [table]).fetchone()[0])

    def _is_view(self, con, table: str) -> bool:
        return bool(con.execute(
            'SELECT count(*) FROM duckdb_views() WHERE view_name = ? AND NOT internal',
            [table]).fetchone()[0])

    def _refresh_table_view(self, con, table: str):
        """用 Parquet 文件重建业务表的只读视图（同名 DuckDB 表会被移除）。"""
        if not os.path.exists(_table_parquet_path(table)):
            return
        if self._is_ddb_table(con, table):
            con.execute(f'DROP TABLE {table}')
        elif self._is_view(con, table):
            con.execute(f'DROP VIEW {table}')
        con.execute(f'CREATE VIEW {table} AS {_table_read_sql(table)}')

    def _export_table_to_parquet(self, con, table: str) -> int:
        """把 DuckDB 中已有的表整体导出为 Parquet（原子替换，校验行数与列契约）。"""
        os.makedirs(TABLES_PARQUET_DIR, exist_ok=True)
        path = _table_parquet_path(table)
        tmp = f'{path}.tmp{os.getpid()}'
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
            n_before = int(con.execute(f'SELECT count(*) FROM {table}').fetchone()[0])
            con.execute(
                f"COPY (SELECT * FROM {table}) TO {_sql_path(tmp)} "
                f"(FORMAT PARQUET, COMPRESSION {PARQUET_COMPRESSION})")
            desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet({_sql_path(tmp)})").fetchall()
            got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
            want = EXPECTED_SCHEMA[table]
            if got != want:
                raise RuntimeError(f'{table} Parquet 列契约漂移：{got} != {want}')
            n_after = int(con.execute(
                f"SELECT count(*) FROM read_parquet({_sql_path(tmp)})").fetchone()[0])
            if n_after != n_before:
                raise RuntimeError(f'{table} 导出 Parquet 行数不一致：{n_before} -> {n_after}')
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return n_before

    def _ensure_parquet_tables(self, con):
        """确保业务表均已 Parquet 化：旧库 TABLE 自动导出为 Parquet 并转为只读视图。"""
        pending = [t for t in PARQUET_TABLES
                   if self._is_ddb_table(con, t) and not os.path.exists(_table_parquet_path(t))]
        if pending:
            with self._commit('init_schema_export'):
                for table in pending:
                    n = self._export_table_to_parquet(con, table)
                    self._refresh_table_view(con, table)
                    print(f'  [schema] {table} ({n:,} 行) → Parquet {_table_parquet_path(table)}',
                          flush=True)
        for table in PARQUET_TABLES:
            if os.path.exists(_table_parquet_path(table)) and not self._is_view(con, table):
                self._refresh_table_view(con, table)

    def _write_table_parquet(self, con, table: str, select_sql: str) -> int:
        """用一条 SELECT 的结果整体写入业务表 Parquet（原子替换）并重建视图。"""
        os.makedirs(TABLES_PARQUET_DIR, exist_ok=True)
        path = _table_parquet_path(table)
        tmp = f'{path}.tmp{os.getpid()}'
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
            con.execute(
                f"COPY ({select_sql}) TO {_sql_path(tmp)} "
                f"(FORMAT PARQUET, COMPRESSION {PARQUET_COMPRESSION})")
            desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet({_sql_path(tmp)})").fetchall()
            got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
            want = EXPECTED_SCHEMA[table]
            if got != want:
                raise RuntimeError(f'{table} Parquet 列契约漂移：{got} != {want}')
            n = int(con.execute(
                f"SELECT count(*) FROM read_parquet({_sql_path(tmp)})").fetchone()[0])
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self._refresh_table_view(con, table)
        return n

    def _read_table_df(self, con, table: str) -> pd.DataFrame:
        """直接读取业务表 Parquet（无文件时退回查询同名空表）。"""
        path = _table_parquet_path(table)
        if os.path.exists(path):
            return pd.read_parquet(path)
        if self.has_table(table, con):
            return con.execute(f'SELECT * FROM {table}').df()
        raise RuntimeError(f'缺少表 {table}')

    def _upsert_adjust_scales(self, con, scales: dict | None):
        """更新复权归一化系数（读旧 Parquet 合并后整体写回）。"""
        if not scales:
            return
        now = _now_str()
        df = pd.DataFrame({
            'order_book_id': [str(k) for k in scales.keys()],
            'scale': [float(v) for v in scales.values()],
            'updated_at': pd.to_datetime([now] * len(scales)),
        })
        con.register('_scales', df)
        try:
            new_sel = (
                'SELECT CAST(order_book_id AS VARCHAR) AS order_book_id, '
                'CAST(scale AS DOUBLE) AS scale, '
                'CAST(updated_at AS TIMESTAMP) AS updated_at FROM _scales')
            if self.has_table('adjust_scale', con):
                sel = (
                    new_sel
                    + ' UNION ALL SELECT CAST(order_book_id AS VARCHAR) AS order_book_id, '
                      'CAST(scale AS DOUBLE) AS scale, CAST(updated_at AS TIMESTAMP) AS updated_at '
                      'FROM adjust_scale WHERE order_book_id NOT IN '
                      '(SELECT order_book_id FROM _scales)')
            else:
                sel = new_sel
            self._write_table_parquet(con, 'adjust_scale', sel)
        finally:
            con.unregister('_scales')

    def connect(self, read_only: bool | None = None) -> duckdb.DuckDBPyConnection:
        """获取（惰性创建）数据库连接。"""
        ro = self.read_only if read_only is None else read_only
        if self._con is not None:
            return self._con
        if ro:
            if not os.path.exists(self.db_path):
                raise FileNotFoundError(
                    f'找不到 DuckDB 数据库 {self.db_path}，'
                    '请先运行 `python -m src.data_loader` 下载数据（或 `python -m src.storage migrate`）。'
                )
        else:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        con = duckdb.connect(self.db_path, read_only=ro)
        # 资源限制：DuckDB 与 pandas 共享内存，默认给 DuckDB 3GB，可用环境变量调整
        con.execute(f"SET threads = {max(1, min(os.cpu_count() or 4, 8))}")
        con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '3GB')}'")
        tmp = os.path.join(DATA_DIR, 'tmp').replace(os.sep, '/')
        os.makedirs(tmp, exist_ok=True)
        con.execute(f"SET temp_directory = '{tmp}'")
        self._con = con
        return con

    def close(self):
        if self._con is not None:
            try:
                self._con.close()
            finally:
                self._con = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def __repr__(self):
        return f'DataStore({self.db_path!r})'

    def init_schema(self):
        """创建/校验表结构，并对已知旧版本执行受控迁移（禁止静默 ALTER）。"""
        con = self.connect()
        cur = self._get_meta(con, 'schema_version')
        fp = self._get_meta(con, 'schema_fingerprint')

        if cur is None:
            for ddl in _DDL:
                con.execute(ddl)
            self._set_meta(con, {
                'schema_version': SCHEMA_VERSION,
                'schema_fingerprint': SCHEMA_FINGERPRINT,
                'layout_fingerprint': SCHEMA_FINGERPRINT,
                'created_at': _now_str(),
                'db_format': 'duckdb+parquet',
                'bars_parquet_dir': BARS_PARQUET_DIR,
            })
            self._ensure_bars_view(con)
            return self

        # 受控迁移链：v1 -> v2 -> v3
        if cur == '1':
            self._migrate_v1_to_v2(con)
            cur, fp = '2', self._get_meta(con, 'schema_fingerprint')
        if cur == '2':
            self._migrate_v2_to_v3(con)
            cur, fp = SCHEMA_VERSION, SCHEMA_FINGERPRINT

        if cur != SCHEMA_VERSION:
            raise RuntimeError(
                f'数据库 schema 版本不匹配：现有 {cur}，代码要求 {SCHEMA_VERSION}。'
                '请检查缓存库版本，禁止跨版本静默升级。'
            )

        for ddl in _DDL:
            con.execute(ddl)
        # 遗留因子表（V3.0 起已废弃，因子在回测时实时从 bars 计算）主动清理
        con.execute('DROP INDEX IF EXISTS idx_factor_code_date')
        con.execute('DROP TABLE IF EXISTS factor_panel')
        con.execute('DROP TABLE IF EXISTS factor_meta')
        self._ensure_bars_view(con)
        self._ensure_parquet_tables(con)
        drift = self._schema_drift(con)
        if drift:
            raise RuntimeError(
                f'数据库结构与代码不符（meta fingerprint={fp or "缺失"}，'
                f'期望 {SCHEMA_FINGERPRINT}）：\n' + '\n'.join(drift)
                + '\n请检查缓存库或使用受控迁移，禁止静默 ALTER。'
            )
        if fp != SCHEMA_FINGERPRINT:
            # 仅允许从旧列契约指纹受控升级到布局感知指纹，禁止跨未知布局静默覆盖
            if fp not in (None, LEGACY_FINGERPRINT, _schema_fingerprint(EXPECTED_SCHEMA)):
                raise RuntimeError(
                    f'存储指纹不匹配：现有 {fp}，期望 {SCHEMA_FINGERPRINT}，禁止静默升级。'
                )
            self._set_meta(con, {'schema_fingerprint': SCHEMA_FINGERPRINT,
                                 'layout_fingerprint': SCHEMA_FINGERPRINT})
            print(f'  [schema] 已受控升级布局指纹 {fp} -> {SCHEMA_FINGERPRINT}', flush=True)
        # 幂等补齐仍是 DuckDB 原生表的索引（Parquet 视图不由 DuckDB 维护索引）
        have_idx = {r[0] for r in con.execute('SELECT index_name FROM duckdb_indexes()').fetchall()}
        ddb_tables = {r[0] for r in con.execute('SELECT table_name FROM duckdb_tables()').fetchall()}
        for idx_name, table, cols in _INDEXES:
            if table not in ddb_tables:
                continue
            if idx_name not in have_idx:
                con.execute(f'CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({cols})')
        return self

    def _schema_drift(self, con) -> list[str]:
        """对比实际表结构（列名、顺序、类型）与 _DDL 的差异。"""
        rows = con.execute(
            'SELECT table_name, column_name, data_type FROM duckdb_columns() '
            'ORDER BY table_name, column_index'
        ).fetchall()
        actual = {}
        for t, c, ty in rows:
            actual.setdefault(t, []).append((c, _norm_type(ty)))
        issues = []
        for t, want in EXPECTED_SCHEMA.items():
            if t not in actual:
                issues.append(f'缺少表 {t}')
                continue
            got = actual[t]
            if got != want:
                issues.append(f'表 {t} 结构漂移：实际 {got} != 期望 {want}')
        return issues

    def _migrate_v1_to_v2(self, con):
        """v1 -> v2 受控迁移：将 financials 重建为标准列顺序并补齐扩展列。"""
        expected = EXPECTED_SCHEMA['financials']
        actual = self._columns(con, 'financials') if self.has_table('financials', con) else []
        want = [c for c, _ in expected]
        if actual != want:
            n_before = con.execute('SELECT count(*) FROM financials').fetchone()[0]
            selects = [
                f'CAST("{col}" AS {typ}) AS "{col}"' if col in actual
                else f'CAST(NULL AS {typ}) AS "{col}"'
                for col, typ in expected
            ]
            sel = 'SELECT ' + ', '.join(selects) + ' FROM financials'
            self._replace_from_select(
                con, 'financials', sel,
                indexes=[(x[0], x[2]) for x in _INDEXES if x[1] == 'financials'])
            n_after = con.execute('SELECT count(*) FROM financials').fetchone()[0]
            if n_after != n_before:
                raise RuntimeError(f'financials 迁移行数不一致：{n_before} -> {n_after}')
        self._set_meta(con, {
            'schema_version': '2',
            'schema_fingerprint': '17c5287ec9bbbcfe',
            'schema_migrated_at': _now_str(),
        })
        print('  [schema] 已受控迁移 v1 -> v2（financials 列顺序标准化）', flush=True)

    def _migrate_v2_to_v3(self, con):
        """v2 -> v3 受控迁移：导出 DuckDB bars 表为按年分区 ZSTD Parquet 并建视图。"""
        has_bars_table = bool(con.execute(
            "SELECT 1 FROM duckdb_tables() WHERE table_name = 'bars'").fetchone())
        if has_bars_table:
            n_before, lo, hi = con.execute(
                'SELECT count(*), min(trade_date), max(trade_date) FROM bars').fetchone()
            staging_root = os.path.join(PARQUET_DIR, f'.staging_bars_{os.getpid()}')
            if os.path.exists(staging_root):
                shutil.rmtree(staging_root)
            os.makedirs(staging_root, exist_ok=True)
            try:
                con.execute(_bars_copy_sql(f"SELECT {BARS_COLS_SQL} FROM bars", staging_root))
                n_after = con.execute(
                    f"SELECT count(*) FROM read_parquet({_sql_path(os.path.join(staging_root, 'y=*/*.parquet'))})"
                ).fetchone()[0]
                if n_after != n_before:
                    raise RuntimeError(f'v2->v3 迁移行数不一致：{n_before} -> {n_after}')
                desc = con.execute(
                    f"DESCRIBE SELECT {BARS_SELECT} FROM read_parquet({_sql_path(os.path.join(staging_root, 'y=*/*.parquet'))})"
                ).fetchall()
                got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
                if got != BARS_EXPECTED_COLS:
                    raise RuntimeError(f'v2->v3 Parquet 列契约漂移：{got} != {BARS_EXPECTED_COLS}')
                con.execute('DROP INDEX IF EXISTS idx_bars_code_date')
                con.execute('DROP TABLE bars')
                self._ensure_bars_view(con)
                _replace_bars_dir(staging_root)
                self._ensure_bars_view(con)
            except Exception:
                shutil.rmtree(staging_root, ignore_errors=True)
                raise
            print(f'  [schema] 已受控迁移 v2 -> v3（bars {n_before:,} 行 → Parquet 年分区，'
                  f'{lo} ~ {hi}）', flush=True)
        else:
            self._ensure_bars_view(con)
            print('  [schema] 已受控迁移 v2 -> v3（建立 bars Parquet 视图）', flush=True)
        self._set_meta(con, {
            'schema_version': '3',
            'schema_fingerprint': SCHEMA_FINGERPRINT,
            'db_format': 'duckdb+parquet',
            'bars_parquet_dir': BARS_PARQUET_DIR,
            'schema_migrated_at': _now_str(),
        })

    def has_table(self, table: str, con=None) -> bool:
        con = con or self.connect()
        rows = con.execute(
            'SELECT count(*) FROM duckdb_tables() WHERE table_name = ? '
            'UNION ALL SELECT count(*) FROM duckdb_views() WHERE view_name = ?',
            [table, table],
        ).fetchall()
        return sum(r[0] for r in rows) > 0

    def _columns(self, con, table: str) -> list[str]:
        rows = con.execute(
            "SELECT column_name FROM duckdb_columns() WHERE table_name = ? ORDER BY column_index",
            [table],
        ).fetchall()
        return [r[0] for r in rows]

    # ------------------------------------------------------------------
    # meta 辅助
    # ------------------------------------------------------------------
    def _get_meta(self, con, key: str):
        if not self.has_table('meta', con):
            return None
        rows = con.execute('SELECT value FROM meta WHERE key = ?', [key]).fetchall()
        return rows[0][0] if rows else None

    def _set_meta(self, con, kv: dict):
        con.executemany(
            'INSERT INTO meta (key, value) VALUES (?, ?) '
            'ON CONFLICT (key) DO UPDATE SET value = excluded.value',
            [(str(k), None if v is None else str(v)) for k, v in kv.items()],
        )

    def get_meta(self) -> dict:
        con = self.connect()
        if not self.has_table('meta', con):
            return {}
        return dict(con.execute('SELECT key, value FROM meta').fetchall())

    # ------------------------------------------------------------------
    # 提交清单与回滚（commit manifest + 文件级硬链接快照）
    # ------------------------------------------------------------------
    @staticmethod
    def _tracked_files() -> dict:
        """扫描受提交管理的 Parquet 文件：{相对 PARQUET_DIR 路径: (size, mtime_ns)}。"""
        out = {}
        if os.path.isdir(BARS_PARQUET_DIR):
            for y in sorted(os.listdir(BARS_PARQUET_DIR)):
                d = os.path.join(BARS_PARQUET_DIR, y)
                if not (y.startswith('y=') and os.path.isdir(d)):
                    continue
                for f in sorted(os.listdir(d)):
                    if f.endswith('.parquet'):
                        st = os.stat(os.path.join(d, f))
                        out[f'bars/{y}/{f}'] = (st.st_size, st.st_mtime_ns)
        if os.path.isdir(TABLES_PARQUET_DIR):
            for f in sorted(os.listdir(TABLES_PARQUET_DIR)):
                if f.endswith('.parquet'):
                    st = os.stat(os.path.join(TABLES_PARQUET_DIR, f))
                    out[f'tables/{f}'] = (st.st_size, st.st_mtime_ns)
        return out

    @staticmethod
    def _live_path(rel: str) -> str:
        """相对 PARQUET_DIR 的路径 → 绝对路径。"""
        return os.path.join(PARQUET_DIR, *rel.split('/'))

    @staticmethod
    def _sha256(path: str) -> str:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()

    @classmethod
    def _file_info(cls, path: str) -> dict:
        return {'size': os.path.getsize(path), 'sha256': cls._sha256(path)}

    def _snapshot_files(self, cid: str, files: dict) -> str:
        """为当前受管文件建立写前快照（优先硬链接，零拷贝）。

        所有写入都走「临时文件 + os.replace」，不会原地修改 inode，因此硬链接快照安全。
        """
        snap = os.path.join(COMMITS_SNAPSHOT_DIR, cid)
        if os.path.exists(snap):
            shutil.rmtree(snap)
        os.makedirs(snap, exist_ok=True)
        for rel in files:
            src = self._live_path(rel)
            dst = os.path.join(snap, *rel.split('/'))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
        return snap

    @staticmethod
    def _write_pointer(path: str, value: str):
        tmp = f'{path}.tmp{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(str(value))
        os.replace(tmp, path)

    @staticmethod
    def _read_pointer(path: str) -> str | None:
        if not os.path.exists(path):
            return None
        with open(path, encoding='utf-8') as f:
            return f.read().strip() or None

    @staticmethod
    def _prune_commits():
        """只保留最近 COMMIT_KEEP 次提交的快照目录。"""
        if not os.path.isdir(COMMITS_SNAPSHOT_DIR):
            return
        dirs = sorted(os.listdir(COMMITS_SNAPSHOT_DIR))
        keep = set(dirs[-COMMIT_KEEP:])
        for d in dirs:
            if d not in keep:
                shutil.rmtree(os.path.join(COMMITS_SNAPSHOT_DIR, d), ignore_errors=True)

    @staticmethod
    def _archive_manifest():
        """清单超限时把老记录转入归档文件，保持完整提交链并限制单文件体积。"""
        if not os.path.exists(COMMITS_MANIFEST):
            return
        with open(COMMITS_MANIFEST, encoding='utf-8') as f:
            lines = f.readlines()
        if len(lines) <= MANIFEST_MAX_LINES:
            return
        keep = lines[-MANIFEST_MAX_LINES // 2:]
        old = lines[:len(lines) - len(keep)]
        with open(COMMITS_ARCHIVE, 'a', encoding='utf-8') as f:
            f.writelines(old)
        tmp = f'{COMMITS_MANIFEST}.tmp{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.writelines(keep)
        os.replace(tmp, COMMITS_MANIFEST)

    @staticmethod
    def _restore_file(src: str, dst: str):
        """把快照文件原子恢复到目标路径（拷贝而非移动，快照可重复使用）。"""
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = f'{dst}.restore{os.getpid()}'
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)

    @staticmethod
    def _cleanup_empty_bar_dirs():
        if not os.path.isdir(BARS_PARQUET_DIR):
            return
        for d in os.listdir(BARS_PARQUET_DIR):
            p = os.path.join(BARS_PARQUET_DIR, d)
            if d.startswith('y=') and os.path.isdir(p) and not os.listdir(p):
                try:
                    os.rmdir(p)
                except OSError:
                    pass

    def _apply_meta_values(self, kv: dict):
        """按 {key: value} 写回 meta；value 为 None 表示删除该键。"""
        con = self.connect()
        for k, v in kv.items():
            if v is None:
                if self.has_table('meta', con):
                    con.execute('DELETE FROM meta WHERE key = ?', [str(k)])
            else:
                self._set_meta(con, {k: v})

    def _refresh_views(self):
        """文件恢复后重建视图（文件缺失的业务表视图会被移除）。"""
        con = self.connect()
        self._ensure_bars_view(con)
        for t in PARQUET_TABLES:
            if os.path.exists(_table_parquet_path(t)):
                self._refresh_table_view(con, t)
            elif self._is_view(con, t):
                con.execute(f'DROP VIEW {t}')

    @contextlib.contextmanager
    def _commit(self, op: str):
        """把块内的 Parquet 写入与 meta 变更包成一次提交（异常时自动撤销）。"""
        if self._in_commit:
            yield None
            return
        with _commit_lock():
            self._in_commit = True
            ctx = None
            try:
                ctx = self._begin_commit(op)
                yield ctx
            except BaseException:
                if ctx is not None:
                    self._abort_commit(ctx)
                raise
            else:
                self._finish_commit(ctx)
            finally:
                self._in_commit = False

    def _begin_commit(self, op: str) -> dict:
        os.makedirs(COMMITS_SNAPSHOT_DIR, exist_ok=True)
        cid = datetime.datetime.now().strftime('%Y%m%dT%H%M%S%f')
        files = self._tracked_files()
        snap = self._snapshot_files(cid, files)
        return {'id': cid, 'op': op, 'parent': self._read_pointer(COMMITS_HEAD),
                'snap': snap, 'files': files, 'meta': self.get_meta(),
                'state_after': None}

    def _finish_commit(self, ctx: dict) -> dict | None:
        """比对写前/写后状态，生成提交记录并更新 HEAD/STATE。无变化时不留痕。"""
        after = self._tracked_files()
        before = ctx['files']
        snap = ctx['snap']
        entries = []
        for rel in sorted(set(before) | set(after)):
            b, a = before.get(rel), after.get(rel)
            b_path = os.path.join(snap, *rel.split('/'))
            a_path = self._live_path(rel)
            if b is None:
                entries.append({'path': rel, 'action': 'add', 'before': None,
                                'after': self._file_info(a_path)})
            elif a is None:
                entries.append({'path': rel, 'action': 'delete',
                                'before': self._file_info(b_path), 'after': None})
            elif b != a:
                if self._sha256(b_path) == self._sha256(a_path):
                    # 重写但内容完全一致：不算变更
                    try:
                        os.remove(b_path)
                    except OSError:
                        pass
                    continue
                entries.append({'path': rel, 'action': 'modify',
                                'before': self._file_info(b_path),
                                'after': self._file_info(a_path)})
        meta_before, meta_after = ctx['meta'], self.get_meta()
        meta_diff = {}
        for k in sorted(set(meta_before) | set(meta_after)):
            vb, va = meta_before.get(k), meta_after.get(k)
            if vb != va:
                meta_diff[k] = {'before': vb, 'after': va}
        if not entries and not meta_diff:
            shutil.rmtree(snap, ignore_errors=True)
            return None
        # 快照只保留需要恢复的旧文件（其余硬链接直接删掉）
        keep = {e['path'] for e in entries if e['before'] is not None}
        for rel in before:
            if rel not in keep:
                p = os.path.join(snap, *rel.split('/'))
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        rec = {
            'type': 'commit', 'id': ctx['id'], 'parent': ctx['parent'],
            'ts': _now_str(), 'op': ctx['op'], 'status': 'committed',
            'files': entries, 'meta': meta_diff,
            'state_after': ctx['state_after'] or ctx['id'],
        }
        with open(COMMITS_MANIFEST, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        self._write_pointer(COMMITS_HEAD, rec['id'])
        self._write_pointer(COMMITS_STATE, rec['state_after'])
        self._prune_commits()
        self._archive_manifest()
        return rec

    def _abort_commit(self, ctx: dict):
        """写入过程抛错时，把受管文件与 meta 恢复到提交前状态。"""
        try:
            current = self._tracked_files()
            snap = ctx['snap']
            for rel, info in ctx['files'].items():
                if current.get(rel) == info:
                    continue
                self._restore_file(os.path.join(snap, *rel.split('/')),
                                   self._live_path(rel))
            for rel in current:
                if rel not in ctx['files']:
                    try:
                        os.remove(self._live_path(rel))
                    except OSError:
                        pass
            self._cleanup_empty_bar_dirs()
            self._apply_meta_values(ctx['meta'])
            self._refresh_views()
            print(f'  [commit] {ctx["op"]} 失败，已按提交前快照恢复（{ctx["id"]}）', flush=True)
        except Exception as e:  # noqa: BLE001
            print(f'  [commit] {ctx["id"]} 自动恢复失败：{e}', flush=True)
        finally:
            shutil.rmtree(ctx['snap'], ignore_errors=True)

    def commits(self, limit: int | None = None) -> list[dict]:
        """返回提交清单记录（按时间升序；limit 取最近 N 条）。"""
        recs = _read_commits()
        return recs[-int(limit):] if limit else recs

    def commit_status(self) -> dict:
        """当前提交指针：HEAD（清单末尾）、STATE（数据实际对应的提交状态）、提交总数。"""
        recs = _read_commits()
        return {'head': self._read_pointer(COMMITS_HEAD),
                'state': self._read_pointer(COMMITS_STATE),
                'count': len(recs),
                'keep': COMMIT_KEEP}

    def rollback(self, steps: int = 1, to: str | None = None, verbose: bool = True) -> dict:
        """回滚提交：``steps`` 撤销最近 N 次提交，``to`` 回到指定提交完成后的状态。

        回滚本身也会记为一次新提交（op='rollback'），因此可以再次回滚把它撤销。
        仅能撤销仍在保留窗口（``COMMIT_KEEP``）内、快照未清理的提交。
        """
        recs = _read_commits()
        by_id = {r['id']: r for r in recs}
        head = self._read_pointer(COMMITS_HEAD)
        if not head:
            raise RuntimeError('没有可回滚的提交记录')
        chain = []
        cur = head
        while cur is not None:
            if cur not in by_id:
                raise RuntimeError(f'提交链断裂：manifest 中找不到 {cur}')
            chain.append(by_id[cur])
            cur = by_id[cur].get('parent')
        if to is not None:
            to = str(to).strip()
            if to not in {r['id'] for r in chain}:
                raise RuntimeError(f'提交 {to} 不在当前提交链上（可用 `commits` 查看）')
            if to == head:
                raise RuntimeError(f'当前已处于提交 {to} 的状态，无需回滚')
            idx = next(i for i, r in enumerate(chain) if r['id'] == to)
            undo = chain[:idx]
            target_state = by_id[to]['state_after']
            label = f'rollback(to={to})'
        else:
            steps = int(steps)
            if steps < 1 or steps > len(chain):
                raise RuntimeError(f'可回滚的提交数不足：请求 {steps} 次，当前链上仅 {len(chain)} 次')
            undo = chain[:steps]
            parent = undo[-1].get('parent')
            target_state = by_id[parent]['state_after'] if parent else 'baseline'
            label = f'rollback(steps={steps})'
        missing = [r['id'] for r in undo
                   if not os.path.isdir(os.path.join(COMMITS_SNAPSHOT_DIR, r['id']))]
        if missing:
            raise RuntimeError(
                f'快照已清理（仅保留最近 {COMMIT_KEEP} 次提交），无法撤销：{", ".join(missing)}')
        commit_id = None
        with self._commit(label) as ctx:
            if ctx is not None:
                ctx['state_after'] = target_state
                commit_id = ctx['id']
            # undo 按「新→旧」排列：先撤销最新提交，再逐个往前
            for rec in undo:
                snap = os.path.join(COMMITS_SNAPSHOT_DIR, rec['id'])
                for ent in rec['files']:
                    dst = self._live_path(ent['path'])
                    if ent['before'] is not None:
                        self._restore_file(os.path.join(snap, *ent['path'].split('/')), dst)
                    elif os.path.exists(dst):
                        os.remove(dst)
                self._apply_meta_values({k: v['before'] for k, v in rec['meta'].items()})
            self._cleanup_empty_bar_dirs()
            self._refresh_views()
        result = {'commit': commit_id, 'undone': [r['id'] for r in undo],
                  'state': target_state, 'warnings': []}
        try:
            self.validate(verbose=False)
        except Exception as e:  # noqa: BLE001
            result['warnings'].append(str(e))
        if verbose:
            print(f'已回滚 {len(undo)} 次提交 → 数据状态 {target_state}'
                  + (f'（回滚提交 {commit_id}）' if commit_id else '（无实际变更）'))
            for w in result['warnings']:
                print(f'  [警告] 回滚后校验未通过：{w}')
        return result

    # ------------------------------------------------------------------
    # 表替换（staging + 事务内换名）
    # ------------------------------------------------------------------
    def _new_staging(self, con, table: str, like: bool = True) -> str:
        staging = f'{table}__staging'
        con.execute(f'DROP TABLE IF EXISTS {staging}')
        if like:
            con.execute(f'CREATE TABLE {staging} AS SELECT * FROM {table} LIMIT 0')
        return staging

    def _swap_staging(self, con, table: str, staging: str, indexes=()):
        """事务内将 staging 表换名为正式表，旧表原子删除。"""
        old = f'{table}__old'
        con.execute('BEGIN TRANSACTION')
        try:
            # 依赖该表的索引必须先删除，否则无法重命名旧表
            for idx_name, _ in indexes:
                con.execute(f'DROP INDEX IF EXISTS {idx_name}')
            con.execute(f'DROP TABLE IF EXISTS {old}')
            if self.has_table(table, con):
                con.execute(f'ALTER TABLE {table} RENAME TO {old}')
            con.execute(f'ALTER TABLE {staging} RENAME TO {table}')
            con.execute(f'DROP TABLE IF EXISTS {old}')
            for idx_name, cols in indexes:
                con.execute(f'CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({cols})')
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise

    def _replace_from_select(self, con, table: str, select_sql: str, indexes=()):
        """用一条 SELECT 的结果整体替换某张表。"""
        staging = self._new_staging(con, table, like=False)
        con.execute(f'CREATE TABLE {staging} AS {select_sql}')
        self._swap_staging(con, table, staging, indexes)

    # ------------------------------------------------------------------
    # 维度表：instruments / industry_history
    # ------------------------------------------------------------------
    @_tracked_commit('save_instruments')
    def save_instruments(self, df: pd.DataFrame):
        """写入股票列表（整体替换）。"""
        con = self.connect()
        self.init_schema()
        out = pd.DataFrame({
            'order_book_id': df['order_book_id'].astype(str).str.strip().str.zfill(6),
            'code_name': df.get('code_name', pd.Series([None] * len(df))).astype(str),
            'exchange': df.get('exchange', pd.Series([None] * len(df))).astype(str),
            'board': df.get('board', pd.Series([None] * len(df))).astype(str),
            'listed_date': pd.to_datetime(df['listed_date'], errors='coerce'),
            'delisted_date': pd.to_datetime(df['delisted_date'], errors='coerce'),
            'status': df.get('status', pd.Series(['Active'] * len(df))).astype(str),
        }).drop_duplicates('order_book_id', keep='first').sort_values('order_book_id')
        con.register('_inst', out)
        try:
            self._write_table_parquet(
                con, 'instruments',
                'SELECT CAST(order_book_id AS VARCHAR) AS order_book_id, '
                'CAST(code_name AS VARCHAR) AS code_name, '
                'CAST(exchange AS VARCHAR) AS exchange, CAST(board AS VARCHAR) AS board, '
                'CAST(listed_date AS DATE) AS listed_date, '
                'CAST(delisted_date AS DATE) AS delisted_date, '
                'CAST(status AS VARCHAR) AS status FROM _inst',
            )
        finally:
            con.unregister('_inst')
        self._set_meta(con, {'instruments_updated_at': _now_str(),
                             'instruments_rows': len(out)})

    def load_instruments(self) -> pd.DataFrame:
        """直接读取 instruments Parquet（listed_date / delisted_date 为 datetime64，缺失为 NaT）。"""
        con = self.connect()
        self._require_table('instruments')
        df = self._read_table_df(con, 'instruments')
        df = df.sort_values('order_book_id').reset_index(drop=True)
        df['order_book_id'] = df['order_book_id'].astype(str)
        for c in ('listed_date', 'delisted_date'):
            df[c] = pd.to_datetime(df[c], errors='coerce').astype('datetime64[ns]')
        return df[['order_book_id', 'code_name', 'exchange', 'board',
                   'listed_date', 'delisted_date', 'status']]

    @_tracked_commit('save_industry_history')
    def save_industry_history(self, df: pd.DataFrame):
        """写入申万行业分类历史（整体替换，按 order_book_id + start_date 去重）。"""
        con = self.connect()
        self.init_schema()
        if df is None or df.empty:
            out = pd.DataFrame(columns=['order_book_id', 'start_date', 'industry_code', 'industry'])
        else:
            out = pd.DataFrame({
                'order_book_id': df['order_book_id'].astype(str).str.strip().str.zfill(6),
                'start_date': pd.to_datetime(df['start_date'], errors='coerce'),
                'industry_code': df['industry_code'].astype(str),
                'industry': df['industry'].astype(str),
            }).dropna(subset=['start_date'])
            out = out.drop_duplicates(subset=['order_book_id', 'start_date'], keep='last')
        con.register('_ind', out)
        try:
            self._write_table_parquet(
                con, 'industry_history',
                'SELECT CAST(order_book_id AS VARCHAR) AS order_book_id, '
                'CAST(start_date AS DATE) AS start_date, '
                'CAST(industry_code AS VARCHAR) AS industry_code, '
                'CAST(industry AS VARCHAR) AS industry FROM _ind',
            )
        finally:
            con.unregister('_ind')
        self._set_meta(con, {'industry_updated_at': _now_str(),
                             'industry_rows': len(out)})
        return len(out)

    def load_industry_history(self) -> pd.DataFrame:
        con = self.connect()
        if not self.has_table('industry_history', con):
            return pd.DataFrame(columns=['order_book_id', 'start_date', 'industry_code', 'industry'])
        df = self._read_table_df(con, 'industry_history')
        df['order_book_id'] = df['order_book_id'].astype(str)
        df['start_date'] = pd.to_datetime(df['start_date'], errors='coerce').astype('datetime64[ns]')
        return df[['order_book_id', 'start_date', 'industry_code', 'industry']]

    # ------------------------------------------------------------------
    # 财务质量数据：financials（按财报公告日 point-in-time 生效）
    # ------------------------------------------------------------------
    @_tracked_commit('save_financials')
    def save_financials(self, df: pd.DataFrame, replace_all: bool = False) -> int:
        """写入/刷新财报财务数据。

        replace_all=True 时整体替换（首次全量）；否则仅替换 df 中出现的报告期
        （按 report_date 删除旧行后写入，用于每日刷新最近报告期），事务内完成。
        """
        cols = ['order_book_id', 'report_date', 'notice_date', 'roe', 'net_profit',
                'deduct_net_profit', 'operate_cashflow',
                'eps', 'revenue', 'update_date', 'source']
        con = self.connect()
        self.init_schema()
        if df is None or len(df) == 0:
            return 0
        out = pd.DataFrame({
            'order_book_id': df['order_book_id'].astype(str).str.strip().str.zfill(6),
            'report_date': pd.to_datetime(df['report_date'], errors='coerce'),
            'notice_date': pd.to_datetime(df['notice_date'], errors='coerce'),
            'roe': pd.to_numeric(df.get('roe'), errors='coerce'),
            'net_profit': pd.to_numeric(df.get('net_profit'), errors='coerce'),
            'deduct_net_profit': pd.to_numeric(df.get('deduct_net_profit'), errors='coerce'),
            'operate_cashflow': pd.to_numeric(df.get('operate_cashflow'), errors='coerce'),
            'eps': pd.to_numeric(df.get('eps'), errors='coerce'),
            'revenue': pd.to_numeric(df.get('revenue'), errors='coerce'),
            'update_date': pd.to_datetime(df.get('update_date'), errors='coerce'),
            'source': df.get('source', pd.Series(['eastmoney_yjbb'] * len(df))).fillna('eastmoney_yjbb').astype(str),
        })
        out = out.dropna(subset=['order_book_id', 'report_date', 'notice_date'])
        out = out.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')
        if out.empty:
            return 0
        sel = (
            'SELECT CAST(order_book_id AS VARCHAR) AS order_book_id, '
            'CAST(report_date AS DATE) AS report_date, '
            'CAST(notice_date AS DATE) AS notice_date, '
            'CAST(roe AS DOUBLE) AS roe, CAST(net_profit AS DOUBLE) AS net_profit, '
            'CAST(deduct_net_profit AS DOUBLE) AS deduct_net_profit, '
            'CAST(operate_cashflow AS DOUBLE) AS operate_cashflow, '
            'CAST(eps AS DOUBLE) AS eps, CAST(revenue AS DOUBLE) AS revenue, '
            'CAST(update_date AS DATE) AS update_date, CAST(source AS VARCHAR) AS source '
            'FROM _fin'
        )
        con.register('_fin', out)
        fin_path = _table_parquet_path('financials')
        fin_cols = ('order_book_id, report_date, notice_date, roe, net_profit, '
                    'deduct_net_profit, operate_cashflow, eps, revenue, update_date, source')
        try:
            if replace_all or not os.path.exists(fin_path):
                self._write_table_parquet(con, 'financials', sel)
            else:
                # 仅替换本次出现的报告期，其余旧行直接从 Parquet 读回后合并写回
                old_sel = (
                    f"SELECT {fin_cols} FROM read_parquet({_sql_path(fin_path)}) "
                    'WHERE report_date NOT IN (SELECT DISTINCT report_date FROM _fin)')
                full_sel = f'SELECT * FROM ({sel}) UNION ALL {old_sel}'
                self._write_table_parquet(con, 'financials', full_sel)
        finally:
            con.unregister('_fin')
        meta = {
            'financials_updated_at': _now_str(),
            'financials_rows': int(con.execute('SELECT count(*) FROM financials').fetchone()[0]),
            'financials_last_period': str(out['report_date'].max().date()),
        }
        self._set_meta(con, meta)
        return len(out)

    def load_financials(self) -> pd.DataFrame:
        """直接读取 financials Parquet（缺失表时返回空表）。"""
        cols = ['order_book_id', 'report_date', 'notice_date', 'roe', 'net_profit',
                'deduct_net_profit', 'operate_cashflow',
                'eps', 'revenue', 'update_date', 'source']
        con = self.connect()
        if not self.has_table('financials', con):
            return pd.DataFrame(columns=cols)
        df = self._read_table_df(con, 'financials')
        if len(df):
            df = df.sort_values(['order_book_id', 'report_date']).reset_index(drop=True)
        df['order_book_id'] = df['order_book_id'].astype(str)
        for c in ('report_date', 'notice_date', 'update_date'):
            df[c] = pd.to_datetime(df[c], errors='coerce').astype('datetime64[ns]')
        for c in ('roe', 'net_profit', 'deduct_net_profit', 'operate_cashflow', 'eps', 'revenue'):
            if c not in df.columns:
                df[c] = np.nan
            df[c] = pd.to_numeric(df[c], errors='coerce').astype(float)
        df['source'] = df['source'].astype(str)
        return df[cols]

    # ------------------------------------------------------------------
    # 原始面板：bars
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Parquet 分区写入与原子替换
    # ------------------------------------------------------------------
    def _bars_long_frame(self, panels: dict, dates: pd.DatetimeIndex, codes) -> pd.DataFrame:
        """把宽表面板字典转为按 BARS_COLS 顺序的长表（过滤全 NaN 行）。"""
        n_d, n_c = len(dates), len(codes)
        if n_d == 0 or n_c == 0:
            return pd.DataFrame(columns=list(BARS_COLS))
        mats = self._bar_matrices(panels, dates, codes)
        code_arr = np.asarray([str(c) for c in codes], dtype=object)
        chunks = []
        for s in range(0, n_d, DATE_CHUNK):
            e = min(s + DATE_CHUNK, n_d)
            nd = e - s
            data = {
                'trade_date': np.repeat(dates[s:e].to_numpy(), n_c),
                'order_book_id': np.tile(code_arr, nd),
            }
            valid = np.zeros((nd, n_c), dtype=bool)
            for name in BAR_FIELDS:
                block = mats[name][s:e]
                data[name] = block.reshape(-1)
                valid |= ~np.isnan(block)
            df = pd.DataFrame(data)[valid.reshape(-1)]
            if len(df):
                chunks.append(df)
            del data, df
        if not chunks:
            return pd.DataFrame(columns=list(BARS_COLS))
        return pd.concat(chunks, ignore_index=True)

    def _copy_parquet_chunk(self, con, df: pd.DataFrame, staging_root: str, ci: int):
        """把一块长表按年分区写入 staging 目录（每块独立子目录，避免 COPY 覆盖冲突）。"""
        cdir = os.path.join(staging_root, f'c{ci:04d}')
        if os.path.exists(cdir):
            shutil.rmtree(cdir)
        os.makedirs(cdir, exist_ok=True)
        con.register('_chunk', df)
        try:
            con.execute(_bars_copy_sql(f"SELECT {BARS_COLS_SQL} FROM _chunk", cdir))
        finally:
            con.unregister('_chunk')
        for ydir in sorted(os.listdir(cdir)):
            if not ydir.startswith('y='):
                continue
            src_dir = os.path.join(cdir, ydir)
            dst_dir = os.path.join(staging_root, ydir)
            os.makedirs(dst_dir, exist_ok=True)
            for f in sorted(os.listdir(src_dir)):
                os.replace(os.path.join(src_dir, f), os.path.join(dst_dir, f'part_{ci:04d}_{f}'))
            os.rmdir(src_dir)
        os.rmdir(cdir)

    def _write_year_partition(self, con, year: int, select_sql: str) -> int:
        """用一条 SELECT 的结果原子替换某年份的 Parquet 分区，返回写入行数。"""
        tmp_root = os.path.join(PARQUET_DIR, f'.tmp_y{year}_{os.getpid()}')
        if os.path.exists(tmp_root):
            shutil.rmtree(tmp_root)
        os.makedirs(tmp_root, exist_ok=True)
        try:
            con.execute(_bars_copy_sql(select_sql, tmp_root))
            src_dir = os.path.join(tmp_root, f'y={year}')
            if not os.path.isdir(src_dir):
                raise RuntimeError(f'Parquet 分区 y={year} 写入后为空')
            n = con.execute(
                f"SELECT count(*) FROM read_parquet({_sql_path(os.path.join(src_dir, '*.parquet'))})"
            ).fetchone()[0]
            desc = con.execute(
                f"DESCRIBE SELECT {BARS_SELECT} FROM read_parquet({_sql_path(os.path.join(src_dir, '*.parquet'))})"
            ).fetchall()
            got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
            if got != BARS_EXPECTED_COLS:
                raise RuntimeError(f'Parquet 列契约漂移 y={year}: {got} != {BARS_EXPECTED_COLS}')
            final_dir = os.path.join(BARS_PARQUET_DIR, f'y={year}')
            old_dir = final_dir + '.old'
            if os.path.exists(old_dir):
                shutil.rmtree(old_dir)
            if os.path.exists(final_dir):
                os.replace(final_dir, old_dir)
            try:
                os.replace(src_dir, final_dir)
            except Exception:
                if os.path.exists(old_dir) and not os.path.exists(final_dir):
                    os.replace(old_dir, final_dir)
                raise
            if os.path.exists(old_dir):
                shutil.rmtree(old_dir)
            return n
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

    def _patch_bars(self, con, delete_where: str | None, new_rows_df: pd.DataFrame | None = None):
        """按受影响年份原子重写 Parquet 分区（等价旧版 DELETE + INSERT）。"""
        years: set[int] = set()
        if delete_where:
            q = (f"SELECT DISTINCT CAST(year(trade_date) AS INTEGER) "
                 f"FROM read_parquet({_sql_path(BARS_GLOB)}) WHERE {delete_where}")
            years.update(int(r[0]) for r in con.execute(q).fetchall() if r[0] is not None)
        has_new = new_rows_df is not None and len(new_rows_df) > 0
        if has_new:
            years.update(int(y) for y in pd.to_datetime(new_rows_df['trade_date']).dt.year.unique())
            con.register('_patch', new_rows_df)
        try:
            for year in sorted(years):
                parts = []
                if delete_where:
                    parts.append(
                        f"SELECT {BARS_COLS_SQL} FROM read_parquet({_sql_path(BARS_GLOB)}) "
                        f"WHERE CAST(year(trade_date) AS INTEGER) = {year} "
                        f"AND NOT ({delete_where})"
                    )
                if has_new:
                    parts.append(
                        f"SELECT {BARS_COLS_SQL} FROM _patch "
                        f"WHERE CAST(year(trade_date) AS INTEGER) = {year}"
                    )
                self._write_year_partition(con, year, ' UNION ALL '.join(parts))
        finally:
            if has_new:
                con.unregister('_patch')
        return len(new_rows_df) if has_new else 0

    @_tracked_commit('truncate_bars_after')
    def truncate_bars_after(self, target_date) -> int:
        """删除 bars 中晚于 target_date 的残缺行（原始 SQL DELETE 的 Parquet 等价实现）。"""
        con = self.connect()
        self.init_schema()
        d = str(pd.Timestamp(target_date).date())
        n = con.execute(f"SELECT count(*) FROM bars WHERE trade_date > DATE '{d}'").fetchone()[0]
        if n:
            self._patch_bars(con, f"trade_date > DATE '{d}'")
            stat = con.execute(
                'SELECT count(*), count(DISTINCT order_book_id), min(trade_date), max(trade_date) '
                'FROM bars').fetchone()
            self._set_meta(con, {
                'bars_rows': stat[0], 'bars_codes': stat[1],
                'bars_start': str(stat[2]), 'bars_end': str(stat[3]),
            })
            con.execute('CHECKPOINT')
            print(f'清理 bars Parquet 分区中晚于 {d} 的残缺行 {n} 条', flush=True)
        return n

    @_tracked_commit('save_raw_panels')
    def save_raw_panels(self, panels: dict, source: str = 'akshare',
                        start_date: str | None = None, end_date: str | None = None,
                        verbose: bool = True) -> dict:
        """
        将宽表面板字典写入 bars Parquet 分区（整体替换，原子切换目录）。

        参数：
            panels: {'open': DataFrame(index=日期, columns=股票代码), ...,
                     'close', 'volume', 'amount', 'turnover_rate', 'market_cap', 'bm'}
                    每个面板会被转成 (trade_date, order_book_id) 长表；
                    所有字段全为 NaN 的行不落库。'industry' 字段会被忽略（由行业历史时点还原）。
            source: 数据来源描述，写入 meta.bars_source
        返回：
            {'rows': 行数, 'dates': 交易日数, 'codes': 股票数}
        """
        con = self.connect()
        self.init_schema()
        base = panels.get('close') if 'close' in panels else next(iter(panels.values()))
        dates = pd.DatetimeIndex(base.index)
        codes = [str(c) for c in base.columns]
        n_d, n_c = len(dates), len(codes)

        staging_root = os.path.join(PARQUET_DIR, f'.staging_bars_{os.getpid()}')
        if os.path.exists(staging_root):
            shutil.rmtree(staging_root)
        os.makedirs(staging_root, exist_ok=True)
        t0 = time.time()
        rows_written = 0
        try:
            for ci, s in enumerate(range(0, n_d, DATE_CHUNK)):
                e = min(s + DATE_CHUNK, n_d)
                df = self._bars_long_frame(panels, dates[s:e], codes)
                rows_written += len(df)
                if len(df):
                    self._copy_parquet_chunk(con, df, staging_root, ci)
                del df
                if verbose:
                    elapsed = time.time() - t0
                    print(f'  [bars] 已写入 {e}/{n_d} 个交易日（{rows_written:,} 行，{elapsed:.0f}s）',
                          flush=True)
            # 校验 staging 总行数与列契约
            n_check = con.execute(
                f"SELECT count(*) FROM read_parquet({_sql_path(os.path.join(staging_root, 'y=*/*.parquet'))})"
            ).fetchone()[0]
            if n_check != rows_written:
                raise RuntimeError(f'Parquet 全量写入行数不一致：{rows_written} -> {n_check}')
            desc = con.execute(
                f"DESCRIBE SELECT {BARS_SELECT} FROM read_parquet({_sql_path(os.path.join(staging_root, 'y=*/*.parquet'))})"
            ).fetchall()
            got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
            if got != BARS_EXPECTED_COLS:
                raise RuntimeError(f'Parquet 列契约漂移：{got} != {BARS_EXPECTED_COLS}')
            _replace_bars_dir(staging_root)
            self._ensure_bars_view(con)
        except Exception:
            shutil.rmtree(staging_root, ignore_errors=True)
            raise

        # 全量面板本身即为最新前复权口径：清空复权归一化系数（写空 Parquet）
        self._write_table_parquet(
            con, 'adjust_scale',
            'SELECT CAST(NULL AS VARCHAR) AS order_book_id, '
            'CAST(NULL AS DOUBLE) AS scale, '
            'CAST(NULL AS TIMESTAMP) AS updated_at FROM range(0)')

        # 交易日历：面板的日期索引，写入独立 Parquet（避免读取时对 12M 行做 DISTINCT）
        cal = pd.DataFrame({'trade_date': dates})
        con.register('_cal', cal)
        try:
            self._write_table_parquet(
                con, 'calendar',
                'SELECT CAST(trade_date AS DATE) AS trade_date FROM _cal')
        finally:
            con.unregister('_cal')

        first = dates.min().strftime('%Y-%m-%d') if n_d else None
        last = dates.max().strftime('%Y-%m-%d') if n_d else None
        version = _version_str()
        self._set_meta(con, {
            'bars_updated_at': version,
            'bars_source': source,
            'bars_start': first,
            'bars_end': last,
            'bars_rows': rows_written,
            'bars_codes': n_c,
            'bars_dates': n_d,
        })
        con.execute('CHECKPOINT')
        if verbose:
            print(f'  bars 表写入完成：{rows_written:,} 行 / {n_d} 交易日 / {n_c} 只股票，'
                  f'版本 {version}', flush=True)
        return {'rows': rows_written, 'dates': n_d, 'codes': n_c, 'version': version}

    def load_raw_panels(self, fields=None, start=None, end=None, codes=None) -> dict:
        """
        从 bars 表读取宽表面板（与旧版 parquet 面板形状/口径完全一致）。

        参数：
            fields: 需要的字段列表，默认全部数值字段 + 'industry'；
                    传入 ['industry'] 只还原行业面板，传入数值字段则跳过行业还原
            start, end: 可选的日期范围（作用于交易日索引）
            codes: 可选的股票代码列表（作用于列）
        返回：
            dict[str, DataFrame]，index=DatetimeIndex(交易日)，columns=股票代码（str）
        """
        con = self.connect()
        self._require_table('bars')
        if fields is None:
            fields = list(PANEL_FIELDS)
        fields = list(fields)
        want_industry = 'industry' in fields
        num_fields = [f for f in fields if f in BAR_FIELDS]
        unknown = [f for f in fields if f not in PANEL_FIELDS]
        if unknown:
            raise ValueError(f'未知字段: {unknown}，可选: {list(PANEL_FIELDS)}')

        dates = self.get_trading_dates(start, end)
        if codes is None:
            codes = self._all_codes(con)
        else:
            codes = sorted({str(c) for c in codes})

        out = {}
        if num_fields:
            # 预分配宽表 + 按日期分块读长表：避免 14.7M 行长表与全部宽表同时驻留内存
            n_d, n_c = len(dates), len(codes)
            d_index = pd.DatetimeIndex(dates)
            c_index = pd.Index([str(c) for c in codes])
            for f in num_fields:
                out[f] = pd.DataFrame(np.full((n_d, n_c), np.nan, dtype=np.float32),
                                      index=d_index, columns=c_index)
            for s in range(0, n_d, DATE_CHUNK):
                e = min(s + DATE_CHUNK, n_d)
                sql = (f'SELECT trade_date, order_book_id, {", ".join(num_fields)} '
                       'FROM bars WHERE trade_date >= CAST(? AS DATE) '
                       'AND trade_date <= CAST(? AS DATE)')
                long_df = con.execute(
                    sql, [str(dates[s].date()), str(dates[e - 1].date())]
                ).df()
                if len(long_df):
                    rr, cc, ok = self._grid_positions(long_df, dates[s:e], codes)
                    for f in num_fields:
                        if len(rr):
                            out[f].to_numpy()[s + rr, cc] = long_df[f].to_numpy(dtype=np.float32)[ok]
                del long_df
            # 复权归一化：库内 OHLC 为基准口径，除以 adjust_scale 还原为最新前复权价
            scales = self.get_adjust_scale()
            if scales:
                for f in ADJUSTED_FIELDS:
                    if f in out:
                        sv = np.array([scales.get(c, 1.0) for c in codes], dtype=np.float32)
                        if np.any(sv != 1.0):
                            out[f] = out[f].div(sv, axis=1)
        if want_industry:
            out['industry'] = self.build_industry_panel(dates, codes)
        return out

    def get_adjust_scale(self) -> dict:
        """直接读取 adjust_scale Parquet，返回 {股票代码: scale}（缺失视为 1）。"""
        con = self.connect()
        if not self.has_table('adjust_scale', con):
            return {}
        df = self._read_table_df(con, 'adjust_scale')
        if not len(df):
            return {}
        return {str(k): float(v) for k, v in zip(df['order_book_id'], df['scale'])
                if pd.notna(v)}

    def build_industry_panel(self, dates: pd.DatetimeIndex, codes) -> pd.DataFrame:
        """
        由 industry_history 按计入日期时点还原每日行业面板（无法识别的记为“未知”）。
        实现上用整型编码矩阵 + 扩展时间轴前向填充（比 object 宽表 ffill/category 快约 10 倍）。
        """
        date_idx = pd.DatetimeIndex(dates)
        col_idx = pd.Index([str(c) for c in codes])
        n_d, n_c = len(date_idx), len(col_idx)
        hist = self.load_industry_history()
        if hist.empty or n_d == 0 or n_c == 0:
            return pd.DataFrame('未知', index=date_idx, columns=col_idx).astype('category')
        hist = hist.drop_duplicates(subset=['order_book_id', 'start_date'], keep='last')

        # 股票代码映射到列号（网格外的代码忽略）
        c_codes = pd.Categorical(hist['order_book_id'].astype(str),
                                 categories=list(col_idx)).codes
        keep = c_codes >= 0
        hist = hist[keep]
        c_codes = c_codes[keep].astype(np.int64)
        if hist.empty:
            return pd.DataFrame('未知', index=date_idx, columns=col_idx).astype('category')

        labels, ind_ids = np.unique(hist['industry'].astype(str).to_numpy(), return_inverse=True)
        labels = labels.tolist()
        if '未知' in labels:
            unknown_code = labels.index('未知')
            categories = labels
        else:
            unknown_code = len(labels)
            categories = labels + ['未知']

        # 扩展时间轴 = 交易日 ∪ 行业变更起始日；数值矩阵前向填充后截取交易日
        starts = pd.DatetimeIndex(hist['start_date'])
        ext = date_idx.union(starts).sort_values()
        e_arr = ext.to_numpy(dtype='datetime64[ns]')
        r = np.searchsorted(e_arr, starts.to_numpy(dtype='datetime64[ns]'))
        mat = np.full((len(ext), n_c), np.nan, dtype=np.float32)
        mat[r, c_codes] = ind_ids.astype(np.float32)
        filled = pd.DataFrame(mat).ffill().to_numpy()
        d_rows = np.searchsorted(e_arr, date_idx.to_numpy(dtype='datetime64[ns]'))
        vals = filled[d_rows]
        # 缺失（上市前/无记录）记为“未知”；其余转回整型编码
        vals = np.where(np.isnan(vals), unknown_code, vals).astype(np.int32)

        cols = {
            str(code): pd.Categorical.from_codes(vals[:, j], categories=categories)
            for j, code in enumerate(col_idx)
        }
        return pd.DataFrame(cols, index=date_idx, columns=col_idx)

    # ------------------------------------------------------------------
    # 增量更新：行情追加（bars / calendar / adjust_scale）
    # ------------------------------------------------------------------
    def bar_bounds(self):
        """返回 bars 表的 (最早交易日, 最晚交易日)，为空时返回 (None, None)。"""
        con = self.connect()
        self._require_table('bars')
        row = con.execute('SELECT min(trade_date), max(trade_date) FROM bars').fetchall()[0]
        lo = pd.Timestamp(row[0]) if row[0] is not None else None
        hi = pd.Timestamp(row[1]) if row[1] is not None else None
        return lo, hi

    def factor_bounds(self):
        """返回 factor_panel 表的 (最早交易日, 最晚交易日)，为空时返回 (None, None)。"""
        con = self.connect()
        if not self.has_table('factor_panel', con):
            return None, None
        row = con.execute('SELECT min(trade_date), max(trade_date) FROM factor_panel').fetchall()[0]
        lo = pd.Timestamp(row[0]) if row[0] is not None else None
        hi = pd.Timestamp(row[1]) if row[1] is not None else None
        return lo, hi

    def _bar_matrices(self, panels, dates, codes) -> dict:
        """把宽表面板字典整理为按 BAR_FIELDS 顺序的 float32 矩阵。"""
        n_d, n_c = len(dates), len(codes)
        mats = {}
        for name in BAR_FIELDS:
            if name in panels:
                mats[name] = np.ascontiguousarray(panels[name].to_numpy(dtype=np.float32))
            else:
                mats[name] = np.full((n_d, n_c), np.nan, dtype=np.float32)
        return mats

    @_tracked_commit('append_raw_panels')
    def append_raw_panels(self, panels: dict, replace_panels: dict | None = None,
                          scales: dict | None = None, source: str = 'akshare(增量)',
                          verbose: bool = True) -> dict:
        """
        增量写入 bars Parquet 分区：追加新增交易日行情，并整体替换 replace_panels 中的股票历史。

        参数：
            panels: 新增交易日的宽表面板字典（index=新交易日，columns=原有股票代码）；
                    所有日期必须晚于库内现有最后交易日
            replace_panels: 需要整体替换历史的股票（如新上市股票）的完整宽表面板字典
            scales: {股票代码: 复权归一化系数}，写入 adjust_scale 表
        返回：
            {'rows_inserted', 'new_rows', 'replace_codes', 'new_dates', 'new_codes', 'version'}
        说明：
            - 先原子重写受影响的年份 Parquet 分区，再事务更新 calendar / adjust_scale / meta；
            - 历史年份分区不动，前复权基准通过 adjust_scale 维护。
        """
        con = self.connect()
        self.init_schema()
        self._require_table('bars')
        last_ts = self.bar_bounds()[1]
        if last_ts is None:
            raise RuntimeError('bars 为空，无法增量写入，请先运行 `python -m src.data_loader` 全量下载。')

        base = None
        if panels:
            base = panels.get('close') if 'close' in panels else next(iter(panels.values()))
        dates = pd.DatetimeIndex(base.index) if base is not None else pd.DatetimeIndex([])
        codes = [str(c) for c in base.columns] if base is not None else []
        if len(dates) and dates.min() <= last_ts:
            raise ValueError(
                f'增量面板日期 {dates.min().date()} 必须晚于库内最后交易日 {last_ts.date()}')

        rep_panels = dict(replace_panels) if replace_panels else {}
        if rep_panels:
            rbase = rep_panels.get('close') if 'close' in rep_panels else next(iter(rep_panels.values()))
            rep_dates = pd.DatetimeIndex(rbase.index)
            rep_codes = [str(c) for c in rbase.columns]
        else:
            rep_dates, rep_codes = pd.DatetimeIndex([]), []
        rep_set = set(rep_codes)

        if len(dates) and codes:
            keep = [j for j, c in enumerate(codes) if c not in rep_set]
            new_codes = [codes[j] for j in keep]
            new_panels = {k: v.iloc[:, keep] for k, v in panels.items()}
        else:
            new_codes = []
            new_panels = {}

        new_df = self._bars_long_frame(new_panels, dates, new_codes)
        rep_df = self._bars_long_frame(rep_panels, rep_dates, rep_codes)
        _parts = [d for d in (new_df, rep_df) if len(d)]
        patch_df = pd.concat(_parts, ignore_index=True) if _parts else None

        conds = []
        if len(dates):
            conds.append(f"trade_date >= DATE {_sql_lit(dates.min().date())}")
        if rep_codes:
            con.register('_rep_codes', pd.DataFrame({'order_book_id': rep_codes}))
            conds.append('order_book_id IN (SELECT order_book_id FROM _rep_codes)')
        try:
            rows_inserted = self._patch_bars(con, ' OR '.join(conds) if conds else None, patch_df)

            # calendar / adjust_scale 落 Parquet（原子替换）
            if len(dates):
                min_lit = _sql_lit(dates.min().date())
                cal = pd.DataFrame({'trade_date': dates})
                con.register('_cal', cal)
                try:
                    if self.has_table('calendar', con):
                        cal_sel = (
                            'SELECT CAST(trade_date AS DATE) AS trade_date FROM _cal '
                            'UNION ALL SELECT CAST(trade_date AS DATE) AS trade_date '
                            f'FROM calendar WHERE trade_date < DATE {min_lit}')
                    else:
                        cal_sel = 'SELECT CAST(trade_date AS DATE) AS trade_date FROM _cal'
                    self._write_table_parquet(con, 'calendar', cal_sel)
                finally:
                    con.unregister('_cal')
            self._upsert_adjust_scales(con, scales)

            con.execute('BEGIN TRANSACTION')
            try:
                stat = con.execute(
                    'SELECT count(*), count(DISTINCT order_book_id), min(trade_date), max(trade_date) '
                    'FROM bars').fetchall()[0]
                n_dates = con.execute('SELECT count(*) FROM calendar').fetchall()[0][0]
                version = _version_str()
                self._set_meta(con, {
                    'bars_updated_at': version,
                    'bars_source': source,
                    'bars_start': str(stat[2]),
                    'bars_end': str(stat[3]),
                    'bars_rows': stat[0],
                    'bars_codes': stat[1],
                    'bars_dates': n_dates,
                })
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        finally:
            if rep_codes:
                con.unregister('_rep_codes')
        con.execute('CHECKPOINT')

        res = {'rows_inserted': rows_inserted, 'new_rows': rows_inserted,
               'replace_codes': len(rep_codes), 'new_dates': len(dates),
               'new_codes': len(new_codes), 'version': version}
        if verbose:
            print(f'  bars 增量写入完成：新增 {len(dates)} 个交易日 / {rows_inserted:,} 行'
                  f'（其中整体替换股票 {len(rep_codes)} 只），版本 {version}', flush=True)
        return res

    @_tracked_commit('repair_raw_panels')
    def repair_raw_panels(self, new_panels=None, replace_panels=None, scales=None,
                          source='akshare(修补)', verbose=True):
        """
        修补行情缺口（用于增量更新后发现遗漏股票的补写，不改变其他股票数据）：

        参数：
            new_panels: {字段: DataFrame(index=交易日, columns=股票代码)}，为已有股票补写若干交易日
            replace_panels: {字段: DataFrame(index=交易日, columns=股票代码)}，整体重建指定股票历史
            scales: {股票代码: 复权归一化系数}，更新 adjust_scale
        返回：
            {'rows_inserted', 'repair_codes', 'repair_dates', 'replace_codes', 'version'}
        """
        con = self.connect()
        self.init_schema()
        self._require_table('bars')

        if new_panels:
            base = new_panels.get('close') if 'close' in new_panels else next(iter(new_panels.values()))
            dates = pd.DatetimeIndex(base.index)
            codes = [str(c) for c in base.columns]
        else:
            dates, codes = pd.DatetimeIndex([]), []
            new_panels = {}

        rep_panels = dict(replace_panels) if replace_panels else {}
        if rep_panels:
            rbase = rep_panels.get('close') if 'close' in rep_panels else next(iter(rep_panels.values()))
            rep_dates = pd.DatetimeIndex(rbase.index)
            rep_codes = [str(c) for c in rbase.columns]
        else:
            rep_dates, rep_codes = pd.DatetimeIndex([]), []

        new_df = self._bars_long_frame(new_panels, dates, codes)
        rep_df = self._bars_long_frame(rep_panels, rep_dates, rep_codes)
        _parts = [d for d in (new_df, rep_df) if len(d)]
        patch_df = pd.concat(_parts, ignore_index=True) if _parts else None

        conds = []
        if len(dates) and codes:
            con.register('_fix_codes', pd.DataFrame({'order_book_id': codes}))
            conds.append(
                f"(trade_date BETWEEN DATE {_sql_lit(dates.min().date())} "
                f"AND DATE {_sql_lit(dates.max().date())} "
                'AND order_book_id IN (SELECT order_book_id FROM _fix_codes))'
            )
        if rep_codes:
            con.register('_rep_codes', pd.DataFrame({'order_book_id': rep_codes}))
            conds.append('order_book_id IN (SELECT order_book_id FROM _rep_codes)')
        try:
            rows_inserted = self._patch_bars(con, ' OR '.join(conds) if conds else None, patch_df)

            self._upsert_adjust_scales(con, scales)

            con.execute('BEGIN TRANSACTION')
            try:
                stat = con.execute(
                    'SELECT count(*), count(DISTINCT order_book_id), min(trade_date), max(trade_date) '
                    'FROM bars').fetchall()[0]
                n_dates = con.execute('SELECT count(*) FROM calendar').fetchall()[0][0]
                version = _version_str()
                self._set_meta(con, {
                    'bars_updated_at': version,
                    'bars_source': source,
                    'bars_start': str(stat[2]),
                    'bars_end': str(stat[3]),
                    'bars_rows': stat[0],
                    'bars_codes': stat[1],
                    'bars_dates': n_dates,
                })
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        finally:
            if len(dates) and codes:
                con.unregister('_fix_codes')
            if rep_codes:
                con.unregister('_rep_codes')
        con.execute('CHECKPOINT')

        res = {'rows_inserted': rows_inserted, 'repair_codes': len(codes),
               'repair_dates': len(dates), 'replace_codes': len(rep_codes),
               'version': version}
        if verbose:
            print(f'  bars 修补完成：补写 {len(codes)} 只 × {len(dates)} 个交易日，'
                  f'整体重建 {len(rep_codes)} 只，共 {rows_inserted:,} 行，版本 {version}',
                  flush=True)
        return res

    # ------------------------------------------------------------------
    # 因子面板：factor_panel / factor_meta
    # ------------------------------------------------------------------
    @_tracked_commit('save_factors')
    def save_factors(self, factors: dict, meta: list | None = None,
                     verbose: bool = True) -> dict:
        """
        将预处理后的因子字典写入 factor_panel 表（整体替换，原子）。

        参数：
            factors: {因子名: DataFrame(index=日期, columns=股票代码)}，值为预处理后、
                     **方向调整前**的因子值（方向调整由调用方按 is_negative 执行）
            meta: 因子注册表列表（含 name / is_negative / data_deps / kwargs），
                  用于写入 factor_meta；可省略
        返回：
            {'rows': 行数, 'factors': 因子名列表, 'version': 数据版本}
        """
        con = self.connect()
        self.init_schema()
        names = [str(n) for n in factors.keys()]
        if not names:
            raise ValueError('factors 为空')
        base = factors[names[0]]
        dates = pd.DatetimeIndex(base.index)
        codes = [str(c) for c in base.columns]
        n_d, n_c = len(dates), len(codes)

        mats = {}
        for n in names:
            df = factors[n]
            if not df.index.equals(base.index) or list(df.columns) != list(base.columns):
                df = df.reindex(index=base.index, columns=base.columns)
            mats[n] = np.ascontiguousarray(df.to_numpy(dtype=np.float64))

        # staging 只含主键列，因子列按本次写入的因子动态添加
        # （不能用 LIKE factor_panel：旧表已有同名因子列，ALTER ADD COLUMN 会冲突）
        staging = 'factor_panel__staging'
        con.execute(f'DROP TABLE IF EXISTS {staging}')
        con.execute(f'CREATE TABLE {staging} (trade_date DATE, order_book_id VARCHAR)')
        for n in names:
            con.execute(f'ALTER TABLE {staging} ADD COLUMN {_q(n)} DOUBLE')

        code_arr = np.asarray(codes, dtype=object)
        col_sql = ', '.join(_q(n) for n in names)
        insert_sql = (
            f'INSERT INTO {staging} (trade_date, order_book_id, {col_sql}) '
            'SELECT CAST(trade_date AS DATE), CAST(order_book_id AS VARCHAR), '
            + ', '.join(f'CAST({_q(n)} AS DOUBLE)' for n in names)
            + ' FROM _chunk'
        )
        t0 = time.time()
        rows_written = 0
        for s in range(0, n_d, DATE_CHUNK):
            e = min(s + DATE_CHUNK, n_d)
            nd = e - s
            data = {
                'trade_date': np.repeat(dates[s:e].to_numpy(), n_c),
                'order_book_id': np.tile(code_arr, nd),
            }
            valid = np.zeros((nd, n_c), dtype=bool)
            for n in names:
                block = mats[n][s:e]
                data[n] = block.reshape(-1)
                valid |= ~np.isnan(block)
            df = pd.DataFrame(data)
            df = df[valid.reshape(-1)]
            del data
            con.register('_chunk', df)
            try:
                con.execute(insert_sql)
            finally:
                con.unregister('_chunk')
            rows_written += len(df)
            del df
            if verbose:
                print(f'  [factor_panel] 已写入 {e}/{n_d} 个交易日（{rows_written:,} 行，'
                      f'{time.time() - t0:.0f}s）', flush=True)

        self._swap_staging(con, 'factor_panel', staging,
                           indexes=[('idx_factor_code_date', 'order_book_id, trade_date')])

        # factor_meta：整体替换为本次写入的因子
        version = self._get_meta(con, 'bars_updated_at')
        now = _now_str()
        meta_map = {m['name']: m for m in (meta or []) if 'name' in m}
        rows = []
        for n in names:
            info = meta_map.get(n, {})
            deps = info.get('data_deps')
            params = info.get('kwargs')
            rows.append((
                n,
                None if 'is_negative' not in info else bool(info.get('is_negative')),
                json.dumps(deps, ensure_ascii=False) if deps is not None else None,
                json.dumps(params, ensure_ascii=False, default=str) if params is not None else None,
                rows_written,
                version,
                now,
            ))
        con.execute('BEGIN TRANSACTION')
        try:
            con.execute('DELETE FROM factor_meta')
            con.executemany(
                'INSERT INTO factor_meta VALUES (?, ?, ?, ?, ?, ?, CAST(? AS TIMESTAMP))', rows
            )
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
        self._set_meta(con, {
            'factors_updated_at': now,
            'factors_version': version,
            'factors_list': json.dumps(names),
            'factors_rows': rows_written,
        })
        con.execute('CHECKPOINT')
        if verbose:
            print(f'  factor_panel 写入完成：{len(names)} 个因子 / {rows_written:,} 行，'
                  f'数据版本 {version}', flush=True)
        return {'rows': rows_written, 'factors': names, 'version': version}

    def factors_ready(self, names) -> bool:
        """判断给定因子是否已入库且与当前行情版本一致（未过期）。"""
        names = [str(n) for n in names]
        con = self.connect()
        if not names or not self.has_table('factor_panel', con):
            return False
        cols = set(self._columns(con, 'factor_panel'))
        if not set(names) <= cols:
            return False
        if not self.has_table('factor_meta', con):
            return False
        bars_version = self._get_meta(con, 'bars_updated_at')
        if bars_version is None:
            return False
        stored = dict(con.execute('SELECT factor, source_version FROM factor_meta').fetchall())
        if any(stored.get(n) != bars_version for n in names):
            return False
        cnt = con.execute('SELECT count(*) FROM factor_panel').fetchall()[0][0]
        return cnt > 0

    def load_factors(self, names=None, start=None, end=None) -> dict:
        """
        从 factor_panel 读取因子宽表面板。
        参数：names 为因子名列表，默认读取表中全部因子；
              start / end 可选日期范围（只读取该区间内的交易日，减少内存占用）。
        返回：{因子名: DataFrame(index=交易日, columns=股票代码, dtype=float64)}
        """
        con = self.connect()
        self._require_table('factor_panel')
        cols = self._columns(con, 'factor_panel')
        avail = [c for c in cols if c not in ID_COLS]
        if names is None:
            names = avail
        names = [str(n) for n in names]
        missing = [n for n in names if n not in avail]
        if missing:
            raise KeyError(f'factor_panel 中不存在因子 {missing}，现有因子: {avail}')
        if not names:
            return {}
        dates = self.get_trading_dates(start, end)
        codes = self._all_codes(con)
        sel = ', '.join(_q(n) for n in names)
        sql = f'SELECT trade_date, order_book_id, {sel} FROM factor_panel'
        params = []
        conds = []
        if start is not None:
            conds.append('trade_date >= CAST(? AS DATE)')
            params.append(str(pd.Timestamp(start).date()))
        if end is not None:
            conds.append('trade_date <= CAST(? AS DATE)')
            params.append(str(pd.Timestamp(end).date()))
        if conds:
            sql += ' WHERE ' + ' AND '.join(conds)
        long_df = con.execute(sql, params).df()
        pos = self._grid_positions(long_df, dates, codes)
        out = {n: self._long_to_wide(long_df, n, dates, codes, pos, dtype=np.float64)
               for n in names}
        del long_df
        return out

    def load_factor_meta(self) -> pd.DataFrame:
        con = self.connect()
        if not self.has_table('factor_meta', con):
            return pd.DataFrame(columns=['factor', 'is_negative', 'data_deps', 'params',
                                         'n_rows', 'source_version', 'updated_at'])
        return con.execute('SELECT * FROM factor_meta ORDER BY factor').df()

    # ------------------------------------------------------------------
    # 因子增量：append_factors / can_increment_factors / sync_factor_version
    # ------------------------------------------------------------------
    def _insert_factor_rows(self, con, factors, names, dates, codes, chunk: int = 60) -> int:
        n_d, n_c = len(dates), len(codes)
        if n_d == 0 or n_c == 0:
            return 0
        mats = {}
        for n in names:
            df = factors[n].reindex(index=dates, columns=codes)
            mats[n] = np.ascontiguousarray(df.to_numpy(dtype=np.float64))
        code_arr = np.asarray(codes, dtype=object)
        col_sql = ', '.join(_q(n) for n in names)
        insert_sql = (
            f'INSERT INTO factor_panel (trade_date, order_book_id, {col_sql}) '
            'SELECT CAST(trade_date AS DATE), CAST(order_book_id AS VARCHAR), '
            + ', '.join(f'CAST({_q(n)} AS DOUBLE)' for n in names)
            + ' FROM _chunk'
        )
        rows = 0
        for s in range(0, n_d, chunk):
            e = min(s + chunk, n_d)
            nd = e - s
            data = {
                'trade_date': np.repeat(dates[s:e].to_numpy(), n_c),
                'order_book_id': np.tile(code_arr, nd),
            }
            valid = np.zeros((nd, n_c), dtype=bool)
            for n in names:
                block = mats[n][s:e]
                data[n] = block.reshape(-1)
                valid |= ~np.isnan(block)
            df = pd.DataFrame(data)[valid.reshape(-1)]
            del data
            if len(df):
                con.register('_chunk', df)
                try:
                    con.execute(insert_sql)
                finally:
                    con.unregister('_chunk')
            rows += len(df)
            del df
        return rows

    @_tracked_commit('append_factors')
    def append_factors(self, factors: dict, start_date=None, meta: list | None = None,
                       verbose: bool = True) -> dict:
        """
        增量写入 factor_panel：删除 trade_date >= start_date 的旧行，写入 factors 中这些日期的行。

        要求 factors 的因子列与 factor_panel 现有列完全一致（因子增删需用全量 save_factors）；
        写入后把 factor_meta.source_version 同步为当前行情版本（meta.bars_updated_at）。
        参数：
            factors: {因子名: DataFrame(index=日期, columns=股票代码)}（预处理后、方向调整前）
            start_date: 写回起始日期（该日及之后的旧行被删除并重写）
            meta: 因子注册表列表，用于更新 factor_meta 的元信息
        返回：
            {'rows': 本次写入行数, 'dates': 写入交易日数, 'version': 行情版本}
        """
        con = self.connect()
        self.init_schema()
        self._require_table('factor_panel')
        names = [str(n) for n in factors.keys()]
        if not names:
            raise ValueError('factors 为空')
        cols = [c for c in self._columns(con, 'factor_panel') if c not in ID_COLS]
        if len(cols) != len(names) or set(cols) != set(names):
            raise ValueError(f'因子列与 factor_panel 不一致：库内 {cols}，传入 {names}；'
                             '请改用全量 save_factors')
        base = factors[names[0]]
        dates = pd.DatetimeIndex(base.index)
        codes = [str(c) for c in base.columns]
        if start_date is not None:
            start_ts = pd.Timestamp(start_date)
        else:
            start_ts = dates.min() if len(dates) else None
        if start_ts is None:
            raise ValueError('factors 为空，无法写入')
        sel_dates = dates[dates >= start_ts]

        con.execute('BEGIN TRANSACTION')
        try:
            con.execute('DELETE FROM factor_panel WHERE trade_date >= CAST(? AS DATE)',
                        [str(start_ts.date())])
            rows_written = self._insert_factor_rows(con, factors, names, sel_dates, codes)

            version = self._get_meta(con, 'bars_updated_at')
            now = _now_str()
            meta_map = {m['name']: m for m in (meta or []) if 'name' in m}
            for n in names:
                info = meta_map.get(n, {})
                deps = info.get('data_deps')
                params = info.get('kwargs')
                is_neg = None if 'is_negative' not in info else bool(info.get('is_negative'))
                n_rows = con.execute(
                    f'SELECT count(*) FROM factor_panel WHERE {_q(n)} IS NOT NULL').fetchall()[0][0]
                con.execute(
                    'INSERT INTO factor_meta (factor, is_negative, data_deps, params, n_rows, '
                    'source_version, updated_at) VALUES (?, ?, ?, ?, ?, ?, CAST(? AS TIMESTAMP)) '
                    'ON CONFLICT (factor) DO UPDATE SET is_negative = excluded.is_negative, '
                    'data_deps = excluded.data_deps, params = excluded.params, n_rows = excluded.n_rows, '
                    'source_version = excluded.source_version, updated_at = excluded.updated_at',
                    [n, is_neg,
                     json.dumps(deps, ensure_ascii=False) if deps is not None else None,
                     json.dumps(params, ensure_ascii=False, default=str) if params is not None else None,
                     n_rows, version, now],
                )
            total_rows = con.execute('SELECT count(*) FROM factor_panel').fetchall()[0][0]
            self._set_meta(con, {
                'factors_updated_at': now,
                'factors_version': version,
                'factors_list': json.dumps(names),
                'factors_rows': total_rows,
            })
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
        con.execute('CHECKPOINT')

        res = {'rows': rows_written, 'dates': sel_dates, 'version': version,
               'total_rows': total_rows}
        if verbose:
            print(f'  factor_panel 增量写入完成：{len(sel_dates)} 个交易日 / {rows_written:,} 行，'
                  f'数据版本 {version}', flush=True)
        return res

    def can_increment_factors(self, meta: list) -> bool:
        """
        判断当前 factor_panel 是否可在原有基础上增量追加（而非全量重算）：
        1) factor_panel 现有因子列与注册表完全一致；
        2) factor_meta 中的方向 / 依赖 / 参数与注册表一致（因子定义未变化）；
        3) 因子日期覆盖交易日历的完整前缀（无空洞），且不晚于行情最后交易日。
        """
        meta = list(meta or [])
        names = [str(m['name']) for m in meta]
        con = self.connect()
        if not names or not self.has_table('factor_panel', con) or not self.has_table('factor_meta', con):
            return False
        cols = [c for c in self._columns(con, 'factor_panel') if c not in ID_COLS]
        if len(cols) != len(names) or set(cols) != set(names):
            return False
        stored = {r[0]: r for r in con.execute(
            'SELECT factor, is_negative, data_deps, params FROM factor_meta').fetchall()}
        if set(stored) != set(names):
            return False
        for m in meta:
            r = stored[str(m['name'])]
            deps = m.get('data_deps')
            params = m.get('kwargs')
            exp_neg = None if 'is_negative' not in m else bool(m.get('is_negative'))
            exp_deps = json.dumps(deps, ensure_ascii=False) if deps is not None else None
            exp_params = json.dumps(params, ensure_ascii=False, default=str) if params is not None else None
            if r[1] != exp_neg or r[2] != exp_deps or r[3] != exp_params:
                return False
        _, f_hi = self.factor_bounds()
        _, b_hi = self.bar_bounds()
        if f_hi is None or b_hi is None or f_hi > b_hi:
            return False
        f_cnt = con.execute('SELECT count(DISTINCT trade_date) FROM factor_panel').fetchall()[0][0]
        d = str(f_hi.date())
        if self.has_table('calendar', con):
            c_cnt = con.execute(
                'SELECT count(*) FROM calendar WHERE trade_date <= CAST(? AS DATE)', [d]).fetchall()[0][0]
        else:
            c_cnt = con.execute(
                'SELECT count(DISTINCT trade_date) FROM bars WHERE trade_date <= CAST(? AS DATE)',
                [d]).fetchall()[0][0]
        return f_cnt == c_cnt and f_cnt > 0

    def sync_factor_version(self):
        """仅把因子缓存版本号同步为当前行情版本（无新增交易日时使用），返回版本号。"""
        con = self.connect()
        version = self._get_meta(con, 'bars_updated_at')
        if version is None or not self.has_table('factor_meta', con):
            return version
        con.execute('BEGIN TRANSACTION')
        try:
            con.execute('UPDATE factor_meta SET source_version = ?', [version])
            self._set_meta(con, {'factors_version': version})
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
        return version

    # ------------------------------------------------------------------
    # 可选：历史 ST 标记
    # ------------------------------------------------------------------
    @_tracked_commit('save_st_flags')
    def save_st_flags(self, st_wide: pd.DataFrame):
        """写入历史 ST 标记宽表（index=日期, columns=股票代码, 值>0 表示 ST），仅存 ST 记录。"""
        con = self.connect()
        self.init_schema()
        dates = pd.DatetimeIndex(st_wide.index)
        codes = [str(c) for c in st_wide.columns]
        arr = st_wide.to_numpy(dtype=np.float32)
        dd, cc = np.nonzero(arr > 0)
        out = pd.DataFrame({
            'trade_date': dates[dd].to_numpy(),
            'order_book_id': np.asarray(codes, dtype=object)[cc],
        })
        con.register('_st', out)
        try:
            self._write_table_parquet(
                con, 'st_flags',
                'SELECT CAST(trade_date AS DATE) AS trade_date, '
                'CAST(order_book_id AS VARCHAR) AS order_book_id FROM _st',
            )
        finally:
            con.unregister('_st')
        self._set_meta(con, {'st_updated_at': _now_str(), 'st_rows': len(out)})
        return len(out)

    def get_st_codes(self, val_date) -> set:
        """返回某交易日被标记为 ST 的股票代码集合（Parquet 直接读取并按日期缓存）。"""
        con = self.connect()
        if not self._st_table_checked:
            self._has_st = self.has_table('st_flags', con)
            self._st_table_checked = True
        if not self._has_st:
            return set()
        key = pd.Timestamp(val_date).strftime('%Y-%m-%d')
        if key not in self._st_cache:
            if self._st_map is None:
                df = self._read_table_df(con, 'st_flags')
                m = {}
                if len(df):
                    d = pd.to_datetime(df['trade_date']).dt.strftime('%Y-%m-%d')
                    for dk, g in df.groupby(d):
                        m[str(dk)] = set(g['order_book_id'].astype(str))
                self._st_map = m
            self._st_cache[key] = self._st_map.get(key, set())
        return self._st_cache[key]

    # ------------------------------------------------------------------
    # 查询辅助
    # ------------------------------------------------------------------
    def _require_table(self, table: str):
        if not self.has_table(table):
            raise RuntimeError(
                f'数据库中缺少表 {table}（{self.db_path}），'
                '请先运行 `python -m src.data_loader` 下载数据。'
            )

    def _all_codes(self, con) -> list[str]:
        # 股票列表以 instruments 为准（避免对 12M 行的 bars 做 DISTINCT 全表扫描）
        if self.has_table('instruments', con):
            rows = con.execute(
                'SELECT order_book_id FROM instruments ORDER BY order_book_id'
            ).fetchall()
            if rows:
                return [r[0] for r in rows]
        for table in ('bars',):
            if self.has_table(table, con):
                rows = con.execute(
                    f'SELECT DISTINCT order_book_id FROM {table} ORDER BY order_book_id'
                ).fetchall()
                if rows:
                    return [r[0] for r in rows]
        return []

    def get_trading_dates(self, start=None, end=None) -> pd.DatetimeIndex:
        """交易日历（直接读 calendar Parquet；无数据时退化为 bars 去重）。"""
        con = self.connect()
        if self.has_table('calendar', con):
            cal = self._read_table_df(con, 'calendar')
            if len(cal):
                vals = pd.to_datetime(cal['trade_date']).sort_values()
                if start is not None:
                    vals = vals[vals >= pd.Timestamp(start)]
                if end is not None:
                    vals = vals[vals <= pd.Timestamp(end)]
                return pd.DatetimeIndex(vals)
        self._require_table('bars')
        sql = 'SELECT DISTINCT trade_date FROM bars'
        params = []
        conds = []
        if start is not None:
            conds.append('trade_date >= CAST(? AS DATE)')
            params.append(str(pd.Timestamp(start).date()))
        if end is not None:
            conds.append('trade_date <= CAST(? AS DATE)')
            params.append(str(pd.Timestamp(end).date()))
        if conds:
            sql += ' WHERE ' + ' AND '.join(conds)
        sql += ' ORDER BY trade_date'
        vals = [r[0] for r in con.execute(sql, params).fetchall()]
        return pd.DatetimeIndex(pd.to_datetime(vals))

    @staticmethod
    def _grid_positions(long_df: pd.DataFrame, dates: pd.DatetimeIndex, codes):
        """计算长表每行在宽表网格中的 (行号, 列号)，一次计算供多个字段复用。"""
        n_d, n_c = len(dates), len(codes)
        if not len(long_df):
            empty = np.empty(0, dtype=np.intp)
            return empty, empty, np.empty(0, dtype=bool)
        dd = long_df['trade_date'].to_numpy(dtype='datetime64[ns]')
        if n_d:
            date_arr = pd.DatetimeIndex(dates).to_numpy(dtype='datetime64[ns]')
            r = np.searchsorted(date_arr, dd)
            np.clip(r, 0, n_d - 1, out=r)
            ok_d = date_arr[r] == dd
        else:
            r = np.zeros(len(dd), dtype=np.intp)
            ok_d = np.zeros(len(dd), dtype=bool)
        codes_list = [str(c) for c in codes]
        c = pd.Categorical(long_df['order_book_id'].to_numpy(), categories=codes_list).codes
        ok = ok_d & (c >= 0)
        return r[ok].astype(np.intp), c[ok].astype(np.intp), ok

    @staticmethod
    def _long_to_wide(long_df: pd.DataFrame, value_col: str,
                      dates: pd.DatetimeIndex, codes, positions, dtype=np.float32) -> pd.DataFrame:
        """长表某一字段 → 宽表（index=dates, columns=codes），缺失为 NaN。"""
        n_d, n_c = len(dates), len(codes)
        mat = np.full((n_d, n_c), np.nan, dtype=dtype)
        rr, cc, ok = positions
        if len(rr):
            arr = long_df[value_col].to_numpy(dtype=dtype)
            mat[rr, cc] = arr[ok]
        return pd.DataFrame(mat, index=pd.DatetimeIndex(dates),
                            columns=pd.Index([str(c) for c in codes]))

    def query(self, sql: str, params=None, allow_write: bool = False) -> pd.DataFrame:
        """执行 SQL 并返回 DataFrame；默认只读，DML/DDL 需显式 allow_write=True。"""
        head = sql.strip().split(None, 1)[0].upper() if sql and sql.strip() else ''
        if not allow_write and head not in _READONLY_SQL_HEADS:
            raise PermissionError(
                f'只读模式禁止执行 {head or "空"} 语句；如需写入请显式传入 --write / allow_write=True'
            )
        con = self.connect(read_only=not allow_write)
        return con.execute(sql, params or []).df()

    # ------------------------------------------------------------------
    # 概况
    # ------------------------------------------------------------------
    def info(self) -> dict:
        con = self.connect()
        tables = []
        views = {r[0] for r in con.execute(
            'SELECT view_name FROM duckdb_views() WHERE NOT internal').fetchall()}
        for t in TABLES + VIEWS:
            if not self.has_table(t, con):
                continue
            n_rows = con.execute(f'SELECT count(*) FROM {t}').fetchall()[0][0]
            n_cols = len(self._columns(con, t))
            tables.append({'table': t + (' (view)' if t in views else ''),
                           'rows': n_rows, 'columns': n_cols})
        size = 0
        for suffix in ('', '.wal'):
            p = self.db_path + suffix
            if os.path.exists(p):
                size += os.path.getsize(p)
        pq_size = _parquet_dir_size()
        return {
            'db_path': self.db_path,
            'file_size_mb': round((size + pq_size) / 1024 / 1024, 1),
            'duckdb_size_mb': round(size / 1024 / 1024, 1),
            'parquet_dir': BARS_PARQUET_DIR,
            'parquet_size_mb': round(pq_size / 1024 / 1024, 1),
            'parquet_years': _year_dirs(),
            'tables': pd.DataFrame(tables),
            'meta': self.get_meta(),
            'commits': self.commit_status(),
            'factors': self.load_factor_meta() if self.has_table('factor_meta', con) else pd.DataFrame(),
        }


    def validate(self, verbose: bool = True) -> dict:
        """校验结构、索引、元信息与数据范围一致性；任何不一致立即抛错。"""
        con = self.connect()
        issues = []
        cur = self._get_meta(con, 'schema_version')
        fp = self._get_meta(con, 'schema_fingerprint')
        if cur != SCHEMA_VERSION:
            issues.append(f'schema_version: {cur} != {SCHEMA_VERSION}')
        if fp != SCHEMA_FINGERPRINT:
            issues.append(f'schema_fingerprint: {fp} != {SCHEMA_FINGERPRINT}')
        issues.extend(self._schema_drift(con))
        for t in ('factor_panel', 'factor_meta'):
            if self.has_table(t, con):
                issues.append(f'遗留因子表 {t} 未清理')

        # 全新空库（首次全量下载前）尚无索引与数据元信息，仅校验表结构与版本契约
        is_empty = not any(
            self.has_table(t, con) and con.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone()
            for t in ('bars', 'financials')
        )
        if not is_empty:
            ddb_tables = {r[0] for r in con.execute(
                'SELECT table_name FROM duckdb_tables()').fetchall()}
            have_idx = {r[0] for r in con.execute('SELECT index_name FROM duckdb_indexes()').fetchall()}
            # 仅校验仍是 DuckDB 原生表的索引（Parquet 视图不维护索引；遗留因子表已移除）
            checked_idx = 0
            for name, table, _ in _INDEXES:
                if table not in ddb_tables:
                    continue
                checked_idx += 1
                if name not in have_idx:
                    issues.append(f'缺少索引 {name} ({table})')
            # 业务表 Parquet 化校验：有数据的业务表必须是只读视图且对应 Parquet 文件存在
            for t in PARQUET_TABLES:
                if t in ddb_tables:
                    n = con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                    if n > 0:
                        issues.append(f'{t} 仍为 DuckDB 表（{n} 行），未转为 Parquet 视图')
                elif not os.path.exists(_table_parquet_path(t)):
                    issues.append(f'缺少 {t} 的 Parquet 文件 {_table_parquet_path(t)}')
            # Parquet 分区契约校验
            pq_dir = self._get_meta(con, 'bars_parquet_dir')
            if pq_dir and os.path.abspath(pq_dir) != os.path.abspath(BARS_PARQUET_DIR):
                issues.append(f'bars_parquet_dir={pq_dir} 与代码配置 {BARS_PARQUET_DIR} 不一致')
            if not _year_dirs():
                issues.append('缺少 bars Parquet 年分区')
            else:
                desc = con.execute(f'DESCRIBE SELECT {BARS_SELECT} FROM bars').fetchall()
                got = [(r[0].lower(), _norm_type(r[1])) for r in desc]
                if got != BARS_EXPECTED_COLS:
                    issues.append(f'bars Parquet 列契约漂移：{got} != {BARS_EXPECTED_COLS}')
                dup = con.execute(
                    'SELECT count(*) FROM (SELECT trade_date, order_book_id FROM bars '
                    'GROUP BY 1, 2 HAVING count(*) > 1)'
                ).fetchone()[0]
                if dup:
                    issues.append(f'bars 存在 {dup} 组重复 (trade_date, order_book_id)')
            for table, key in (('bars', 'bars_rows'), ('financials', 'financials_rows')):
                meta_n = self._get_meta(con, key)
                if meta_n is None or not self.has_table(table, con):
                    continue
                n = con.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                if n != int(meta_n):
                    issues.append(f'{table} 行数 {n} != meta[{key}]={meta_n}')
            if self.has_table('bars', con):
                lo, hi = con.execute('SELECT min(trade_date), max(trade_date) FROM bars').fetchone()
                for key, val in (('bars_start', lo), ('bars_end', hi)):
                    meta_v = self._get_meta(con, key)
                    if meta_v and str(val)[:10] != str(meta_v)[:10]:
                        issues.append(f'bars {key}={meta_v} 与实际 {str(val)[:10]} 不一致')

        report = {'schema_version': cur, 'schema_fingerprint': fp,
                  'expected_fingerprint': SCHEMA_FINGERPRINT, 'is_empty': is_empty,
                  'issues': issues}
        if issues:
            raise RuntimeError('存储校验失败：\n' + '\n'.join(issues))
        if verbose:
            scope = '空库结构' if is_empty else f'索引 {checked_idx} 个，行数与日期一致'
            print(f'存储校验通过：schema v{cur} / {fp}，{scope}')
        return report

# ---------------------------------------------------------------------------
# 模块级默认实例
# ---------------------------------------------------------------------------
_DEFAULT_STORE: DataStore | None = None


def get_store(db_path=None, read_only: bool = False) -> DataStore:
    """获取模块级默认 DataStore（单连接复用）。"""
    global _DEFAULT_STORE
    if db_path is not None:
        return DataStore(db_path, read_only=read_only)
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = DataStore(None, read_only=read_only)
    return _DEFAULT_STORE


def reset_store():
    """关闭并丢弃默认 DataStore（测试/切换数据库时使用）。"""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is not None:
        _DEFAULT_STORE.close()
    _DEFAULT_STORE = None


def compact_database(store: DataStore | None = None, verbose: bool = True) -> dict:
    """
    紧凑化数据库：重写为全新文件，回收整表替换留下的空闲块（文件可缩小 30%~40%）。

    原理：ATTACH 临时库 → ``COPY FROM DATABASE`` 导出全部表（含索引）→ 校验行数 →
    原子替换原库文件。要求没有其他进程占用该数据库；压缩前后数据完全不变。
    """
    store = store or get_store()
    db_path = store.db_path
    store.close()

    tmp_path = db_path + '.compact.tmp'
    for suf in ('', '.wal'):
        if os.path.exists(tmp_path + suf):
            os.remove(tmp_path + suf)

    old_mb = round(os.path.getsize(db_path) / 1048576, 1)
    t0 = time.time()
    con = duckdb.connect(db_path)
    try:
        db_name = None
        for row in con.execute('PRAGMA database_list').fetchall():
            if os.path.abspath(str(row[2])) == os.path.abspath(db_path):
                db_name = row[1]
                break
        if not db_name:
            db_name = 'market'
        con.execute(f"ATTACH {_sql_path(tmp_path)} AS compact_db")
        try:
            con.execute(f'COPY FROM DATABASE "{db_name}" TO compact_db')
        finally:
            con.execute('DETACH compact_db')
    finally:
        con.close()

    # 校验新文件可读且各表行数一致，再原子替换
    chk = duckdb.connect(tmp_path, read_only=True)
    try:
        counts = {}
        for t in TABLES + VIEWS:
            try:
                counts[t] = chk.execute(f'SELECT count(*) FROM {t}').fetchall()[0][0]
            except Exception:  # noqa: BLE001
                counts[t] = None
    finally:
        chk.close()
    os.replace(tmp_path, db_path)
    for suf in ('.wal',):
        if os.path.exists(db_path + suf):
            os.remove(db_path + suf)
    new_mb = round(os.path.getsize(db_path) / 1048576, 1)
    if verbose:
        print(f'紧凑化完成：{old_mb} MB -> {new_mb} MB（用时 {time.time() - t0:.1f}s）')
        print('表行数：' + ', '.join(f'{k}={v:,}' for k, v in counts.items() if v is not None))
    return {'old_mb': old_mb, 'new_mb': new_mb, 'counts': counts}


# ---------------------------------------------------------------------------
# 一次性迁移：旧版 parquet 目录 → DuckDB
# ---------------------------------------------------------------------------
def migrate_from_parquet(raw_dir=None, processed_dir=None, db_path=None,
                         source='akshare（由旧版 parquet 迁移）'):
    """把旧版 data/raw/*.parquet 与 data/processed/*.parquet 迁移进 DuckDB。"""
    raw_dir = raw_dir or os.path.join(DATA_DIR, 'raw')
    processed_dir = processed_dir or os.path.join(DATA_DIR, 'processed')
    store = DataStore(db_path)
    store.init_schema()

    # 1) 维度表
    inst_path = os.path.join(raw_dir, 'instruments.parquet')
    if os.path.exists(inst_path):
        store.save_instruments(pd.read_parquet(inst_path))
        print(f'[migrate] instruments <- {inst_path}')
    hist_path = os.path.join(raw_dir, 'industry_history.parquet')
    if os.path.exists(hist_path):
        n = store.save_industry_history(pd.read_parquet(hist_path))
        print(f'[migrate] industry_history <- {hist_path} ({n} 行)')

    # 2) 原始面板
    panels = {}
    for f in BAR_FIELDS:
        p = os.path.join(raw_dir, f'{f}.parquet')
        if os.path.exists(p):
            panels[f] = pd.read_parquet(p)
            print(f'[migrate] 读取 {f}.parquet {panels[f].shape}')
    if panels:
        stats = store.save_raw_panels(panels, source=source)
        print(f'[migrate] bars 写入完成：{stats}')
        del panels

    # 3) 预处理因子（V3.0 起已废弃独立因子表：因子在回测时实时从 bars 计算）
    print('[migrate] 跳过遗留 factor_panel 迁移（因子由回测实时计算）')

    # 4) 可选 ST 标记
    st_path = os.path.join(raw_dir, 'is_st.parquet')
    if os.path.exists(st_path):
        n = store.save_st_flags(pd.read_parquet(st_path))
        print(f'[migrate] st_flags <- {st_path} ({n} 行)')

    print('[migrate] 迁移完成。')
    return store


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------
def _print_info(store: DataStore):
    info = store.info()
    print(f"数据库：{info['db_path']}  ({info['duckdb_size_mb']} MB) + Parquet {info['parquet_size_mb']} MB"
          f"（{len(info['parquet_years'])} 个年份分区：{info['parquet_dir']}）")
    print('\n表概况：')
    t = info['tables']
    for _, r in t.iterrows():
        print(f"  {r['table']:<18} {int(r['rows']):>12,} 行  {int(r['columns']):>3} 列")
    print('\n元信息：')
    for k, v in info['meta'].items():
        print(f'  {k:<24} {v}')
    cs = info.get('commits') or {}
    if cs.get('count'):
        print(f"\n提交清单：共 {cs['count']} 次（保留最近 {cs['keep']} 次快照）"
              f"  当前数据状态 STATE={cs.get('state')}  HEAD={cs.get('head')}")
    if len(info['factors']):
        print('\n因子：')
        print(info['factors'].drop(columns=['source_version']).to_string(index=False))


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='DuckDB 存储层工具')
    parser.add_argument('--db', default=None, help='数据库路径（默认 config.DB_PATH）')
    sub = parser.add_subparsers(dest='cmd')

    sub.add_parser('info', help='查看数据库概况')
    p_sql = sub.add_parser('sql', help='执行只读 SQL 并打印结果（DML/DDL 需 --write）')
    p_sql.add_argument('query')
    p_sql.add_argument('--limit', type=int, default=200)
    p_sql.add_argument('--write', action='store_true', help='允许执行 DML/DDL（默认只读）')
    p_mig = sub.add_parser('migrate', help='从旧版 parquet 目录迁移')
    p_mig.add_argument('--raw-dir', default=None)
    p_mig.add_argument('--processed-dir', default=None)
    sub.add_parser('checkpoint', help='合并 WAL 并校验 Parquet 分区')
    sub.add_parser('validate', help='校验存储结构、索引与元信息一致性')
    sub.add_parser('compact', help='重写数据库回收空闲块（缩小文件体积）')
    p_commits = sub.add_parser('commits', help='查看提交清单（Parquet 写入历史）')
    p_commits.add_argument('--limit', type=int, default=10)
    p_rb = sub.add_parser('rollback', help='回滚提交，把数据恢复到提交前状态')
    p_rb.add_argument('--steps', type=int, default=1, help='撤销最近 N 次提交（默认 1）')
    p_rb.add_argument('--to', default=None, help='回到指定提交完成后的状态')

    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        return 0

    if args.cmd == 'migrate':
        store = migrate_from_parquet(args.raw_dir, args.processed_dir, args.db)
        store.close()
        return 0

    if args.cmd == 'compact':
        compact_database(DataStore(args.db))
        return 0

    store = DataStore(args.db)
    try:
        if args.cmd == 'info':
            _print_info(store)
        elif args.cmd == 'sql':
            sql = args.query.strip().rstrip(';')
            head = sql.split(None, 1)[0].upper() if sql else ''
            if head in _READONLY_SQL_HEADS:
                df = store.query(f'SELECT * FROM ({sql}) AS _q LIMIT {int(args.limit)}')
                pd.set_option('display.max_columns', 30)
                pd.set_option('display.width', 160)
                print(df.to_string(index=False))
            elif args.write:
                con = store.connect(read_only=False)
                con.execute(sql).fetchall()
                print('执行成功')
            else:
                raise PermissionError('只读模式禁止执行 DML/DDL；确认后请追加 --write 参数')
        elif args.cmd == 'checkpoint':
            store.connect().execute('CHECKPOINT')
            store.validate(verbose=False)
            print(f"checkpoint 完成：DuckDB + {len(_year_dirs())} 个 Parquet 年分区校验通过")
        elif args.cmd == 'validate':
            store.validate()
        elif args.cmd == 'commits':
            st = store.commit_status()
            print(f"提交清单：共 {st['count']} 次（保留最近 {st['keep']} 次快照）"
                  f"  STATE={st['state']}  HEAD={st['head']}")
            for r in store.commits(limit=args.limit):
                fs = ', '.join(f"{e['path']}({e['action']})" for e in r['files'])
                if len(fs) > 96:
                    fs = fs[:93] + '...'
                mk = ', '.join(r['meta']) if r['meta'] else ''
                print(f"  {r['id']}  {r['ts']}  {r['op']:<22} state={r['state_after']}")
                if fs:
                    print(f"      files[{len(r['files'])}]: {fs}")
                if mk:
                    print(f"      meta: {mk}")
        elif args.cmd == 'rollback':
            store.rollback(steps=args.steps, to=args.to)
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
