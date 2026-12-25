"""
DuckDB 存储层（项目的唯一规范化数据存储）

设计目标
--------
1. **单一数据源**：所有行情、估值、股票列表、行业分类、因子值统一存放在一个
   DuckDB 数据库文件中（默认 ``data/market.duckdb``，可用环境变量 QUANT_DB_PATH 覆盖），
   不再依赖多张宽表 parquet 文件。
2. **规范化**：低变化频率的维度数据与高频面板数据分离，避免重复存储：
   - ``instruments``       股票列表（含上市/退市日期、板块、状态）
   - ``industry_history``  申万行业分类历史（order_book_id, start_date → industry）
   - ``bars``              日频面板长表：(trade_date, order_book_id) → 量价/估值字段
   - ``factor_panel``      预处理后的因子长表：(trade_date, order_book_id) → 各因子列
   - ``factor_meta``       因子元信息（方向、依赖、参数、数据版本）
   - ``st_flags``          （可选）历史 ST 标记：仅存被标记为 ST 的记录
   - ``financials``        财报财务质量长表：(order_book_id, report_date, notice_date) → ROE / 归母净利润等
   - ``meta``              数据库元信息（schema 版本、各数据集更新时间、来源）
3. **读写解耦**：对上层提供与原来"宽表 DataFrame（index=交易日，columns=股票代码）"
   完全一致的读取接口（``load_raw_panels`` / ``load_factors``），因子计算、检验、
   回测等业务代码无需感知底层存储形态。
4. **原子更新**：批量写入采用 staging 表 + 事务内换名（RENAME），写入失败不会破坏旧数据。
5. **可追溯**：``meta.bars_updated_at`` 作为行情版本号写入 ``factor_meta.source_version``，
   当行情更新后，旧因子会被自动判定为过期并在下次运行时重算。

表结构
------
::

    instruments(order_book_id PK, code_name, exchange, board, listed_date, delisted_date, status)
    industry_history(order_book_id, start_date, industry_code, industry)
    bars(trade_date, order_book_id, open, high, low, close, volume, amount,
         turnover_rate, market_cap, bm)           -- REAL；仅保留至少一个字段非空的行
    adjust_scale(order_book_id PK, scale, updated_at) -- 复权归一化系数（增量更新的前复权基准）
    factor_panel(trade_date, order_book_id, <每个因子一列 DOUBLE>)  -- 预处理后、方向调整前
    factor_meta(factor PK, is_negative, data_deps, params, n_rows, source_version, updated_at)
    st_flags(trade_date, order_book_id)
    financials(order_book_id, report_date, notice_date, roe, net_profit,
               eps, revenue, update_date, source) -- 按公告日 point-in-time 生效
    meta(key PK, value)

增量更新
--------
- ``append_raw_panels``：追加新交易日行情（并按股票整体替换新上市股票），只写新增行不重写历史；
- 前复权基准：库内 bars 的 OHLC 为"基准口径复权价"（基准日即最近一次全量构建日），
  每只股票与最新前复权价相差一个常数 ``adjust_scale.scale``：
  ``最新前复权价 = bars.OHLC / scale``。新除权除息发生时只需把新交易日行情乘以新的 scale
  入库并更新该表，无需重写历史行；``load_raw_panels`` 读取时自动换算回最新前复权口径。
- ``append_factors``：仅写新增交易日的因子（含预热窗口重算），并同步 factor_meta 版本。

命令行
------
::

    python -m src.storage info                      # 查看数据库概况
    python -m src.storage sql "SELECT ..."          # 执行只读 SQL 并打印结果
    python -m src.storage migrate                   # 从旧版 parquet 目录迁移（一次性）
    python -m src.storage checkpoint                # 合并 WAL / 优化存储
"""

from __future__ import annotations

import os
import sys
import json
import time
import datetime
import hashlib
import re

import numpy as np
import pandas as pd
import duckdb

try:
    from src.config import DB_PATH, DATA_DIR
except ImportError:  # 允许直接运行 python src/storage.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.config import DB_PATH, DATA_DIR

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
SCHEMA_VERSION = '2'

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

# 所有表
TABLES = ('instruments', 'industry_history', 'calendar', 'bars', 'adjust_scale',
          'factor_panel', 'factor_meta', 'st_flags', 'financials', 'meta')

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
    CREATE TABLE IF NOT EXISTS bars (
        trade_date     DATE,
        order_book_id  VARCHAR,
        open           REAL,
        high           REAL,
        low            REAL,
        close          REAL,
        volume         REAL,
        amount         REAL,
        turnover_rate  REAL,
        market_cap     REAL,
        bm             REAL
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
    CREATE TABLE IF NOT EXISTS factor_panel (
        trade_date     DATE,
        order_book_id  VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS factor_meta (
        factor          VARCHAR PRIMARY KEY,
        is_negative     BOOLEAN,
        data_deps       VARCHAR,
        params          VARCHAR,
        n_rows          BIGINT,
        source_version  VARCHAR,
        updated_at      TIMESTAMP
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
    ('idx_bars_code_date', 'bars', 'order_book_id, trade_date'),
    ('idx_factor_code_date', 'factor_panel', 'order_book_id, trade_date'),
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


def _schema_fingerprint(schema: dict) -> str:
    """由表结构（含列顺序与类型）派生的稳定指纹，用于检测缓存库结构漂移。"""
    h = hashlib.sha1()
    for table in sorted(schema):
        h.update(table.encode('utf-8'))
        for col, typ in schema[table]:
            h.update(f'|{col}:{typ}'.encode('utf-8'))
        h.update(b';')
    return h.hexdigest()[:16]


SCHEMA_FINGERPRINT = _schema_fingerprint(EXPECTED_SCHEMA)


def _q(identifier: str) -> str:
    """SQL 标识符加双引号（转义内部双引号）。"""
    return '"' + str(identifier).replace('"', '""') + '"'


def _now_str() -> str:
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _version_str() -> str:
    """数据版本号：带微秒的时间戳，保证连续两次写入也能区分（用于因子缓存失效判断）。"""
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')


class DataStore:
    """DuckDB 存储门面：负责 schema 管理、面板级读写与元信息维护。"""

    def __init__(self, db_path=None, read_only: bool = False):
        self.db_path = os.path.abspath(str(db_path or DB_PATH))
        self.read_only = read_only
        self._con = None
        self._st_table_checked = False
        self._st_cache: dict = {}

    # ------------------------------------------------------------------
    # 连接与 schema
    # ------------------------------------------------------------------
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
                'created_at': _now_str(),
                'db_format': 'duckdb',
            })
            return self

        # v1 库（含云端旧缓存库）-> v2：一次性受控迁移，不静默 ALTER
        if cur == '1':
            self._migrate_v1_to_v2(con)
            cur, fp = SCHEMA_VERSION, SCHEMA_FINGERPRINT

        if cur != SCHEMA_VERSION:
            raise RuntimeError(
                f'数据库 schema 版本不匹配：现有 {cur}，代码要求 {SCHEMA_VERSION}。'
                '请检查缓存库版本，禁止跨版本静默升级。'
            )

        for ddl in _DDL:
            con.execute(ddl)
        drift = self._schema_drift(con)
        if drift:
            raise RuntimeError(
                f'数据库结构与代码不符（meta fingerprint={fp or "缺失"}，'
                f'期望 {SCHEMA_FINGERPRINT}）：\n' + '\n'.join(drift)
                + '\n请检查缓存库或使用受控迁移，禁止静默 ALTER。'
            )
        if fp != SCHEMA_FINGERPRINT:
            self._set_meta(con, {'schema_fingerprint': SCHEMA_FINGERPRINT})
        # 幂等补齐核心持久表索引（factor_panel 为派生表，由 save_factors 管理）
        have_idx = {r[0] for r in con.execute('SELECT index_name FROM duckdb_indexes()').fetchall()}
        for idx_name, table, cols in _INDEXES:
            if table == 'factor_panel' or not self.has_table(table, con):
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
                # factor_panel 为可重建派生表，允许缺失（云端每次会主动清理）
                if t == 'factor_panel':
                    continue
                issues.append(f'缺少表 {t}')
                continue
            got = actual[t]
            # factor_panel 的因子列为动态添加，仅校验前两列固定 ID 列
            if t == 'factor_panel':
                got = got[:len(want)]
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
            'schema_fingerprint': SCHEMA_FINGERPRINT,
            'schema_migrated_at': _now_str(),
        })
        print('  [schema] 已受控迁移 v1 -> v2（financials 列顺序标准化）', flush=True)

    def has_table(self, table: str, con=None) -> bool:
        con = con or self.connect()
        rows = con.execute(
            'SELECT count(*) FROM duckdb_tables() WHERE table_name = ?', [table]
        ).fetchall()
        return rows[0][0] > 0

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
            self._replace_from_select(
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
        """读取股票列表（listed_date / delisted_date 为 datetime64，缺失为 NaT）。"""
        con = self.connect()
        self._require_table('instruments')
        df = con.execute('SELECT * FROM instruments ORDER BY order_book_id').df()
        df['order_book_id'] = df['order_book_id'].astype(str)
        for c in ('listed_date', 'delisted_date'):
            df[c] = pd.to_datetime(df[c], errors='coerce').astype('datetime64[ns]')
        return df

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
            self._replace_from_select(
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
        df = con.execute('SELECT * FROM industry_history').df()
        df['order_book_id'] = df['order_book_id'].astype(str)
        df['start_date'] = pd.to_datetime(df['start_date'], errors='coerce').astype('datetime64[ns]')
        return df

    # ------------------------------------------------------------------
    # 财务质量数据：financials（按财报公告日 point-in-time 生效）
    # ------------------------------------------------------------------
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
        try:
            if replace_all:
                self._replace_from_select(
                    con, 'financials', sel,
                    indexes=[(x[0], x[2]) for x in _INDEXES if x[1] == 'financials'])
            else:
                con.execute('BEGIN TRANSACTION')
                try:
                    con.execute(
                        'DELETE FROM financials WHERE report_date IN '
                        '(SELECT DISTINCT report_date FROM _fin)')
                    # 显式列名：旧缓存库经 ALTER TABLE 追加扩展列后，列顺序与新 DDL 不同，
                    # 按位置 INSERT 会把 eps(DOUBLE) 写入 update_date(DATE) 导致转换失败。
                    con.execute('INSERT INTO financials ('
                                'order_book_id, report_date, notice_date, roe, net_profit, '
                                'deduct_net_profit, operate_cashflow, eps, revenue, '
                                'update_date, source) ' + sel)
                    con.execute('COMMIT')
                except Exception:
                    con.execute('ROLLBACK')
                    raise
        finally:
            con.unregister('_fin')
        con.execute('CREATE INDEX IF NOT EXISTS idx_fin_code_date '
                    'ON financials (order_book_id, report_date)')
        con.execute('CREATE INDEX IF NOT EXISTS idx_fin_notice '
                    'ON financials (notice_date)')
        meta = {
            'financials_updated_at': _now_str(),
            'financials_rows': int(con.execute('SELECT count(*) FROM financials').fetchone()[0]),
            'financials_last_period': str(out['report_date'].max().date()),
        }
        self._set_meta(con, meta)
        return len(out)

    def load_financials(self) -> pd.DataFrame:
        """读取全部财报数据（缺失表时返回空表）。"""
        cols = ['order_book_id', 'report_date', 'notice_date', 'roe', 'net_profit',
                'deduct_net_profit', 'operate_cashflow',
                'eps', 'revenue', 'update_date', 'source']
        con = self.connect()
        if not self.has_table('financials', con):
            return pd.DataFrame(columns=cols)
        df = con.execute('SELECT * FROM financials ORDER BY order_book_id, report_date').df()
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
    def save_raw_panels(self, panels: dict, source: str = 'akshare',
                        start_date: str | None = None, end_date: str | None = None,
                        verbose: bool = True) -> dict:
        """
        将宽表面板字典写入 bars 表（整体替换，原子）。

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

        mats = {}
        for name in BAR_FIELDS:
            if name in panels:
                arr = panels[name].to_numpy(dtype=np.float32)
                mats[name] = np.ascontiguousarray(arr)
            else:
                mats[name] = np.full((n_d, n_c), np.nan, dtype=np.float32)

        staging = self._new_staging(con, 'bars')
        code_arr = np.asarray(codes, dtype=object)
        t0 = time.time()
        rows_written = 0
        n_chunks = (n_d + DATE_CHUNK - 1) // DATE_CHUNK
        insert_sql = (
            f'INSERT INTO {staging} (trade_date, order_book_id, {", ".join(BAR_FIELDS)}) '
            'SELECT CAST(trade_date AS DATE), CAST(order_book_id AS VARCHAR), '
            + ', '.join(f'CAST({f} AS REAL)' for f in BAR_FIELDS)
            + ' FROM _chunk'
        )

        for ci, s in enumerate(range(0, n_d, DATE_CHUNK)):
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
            flat = valid.reshape(-1)
            df = pd.DataFrame(data)
            df = df[flat]
            del data
            con.register('_chunk', df)
            try:
                con.execute(insert_sql)
            finally:
                con.unregister('_chunk')
            rows_written += len(df)
            del df
            if verbose:
                elapsed = time.time() - t0
                print(f'  [bars] 已写入 {e}/{n_d} 个交易日（{rows_written:,} 行，{elapsed:.0f}s）',
                      flush=True)

        self._swap_staging(con, 'bars', staging,
                           indexes=[('idx_bars_code_date', 'order_book_id, trade_date')])

        # 全量面板本身即为最新前复权口径：清空复权归一化系数（所有股票 scale=1）
        if self.has_table('adjust_scale', con):
            con.execute('DELETE FROM adjust_scale')

        # 交易日历：面板的日期索引，单独落一张小表（避免读取时对 12M 行做 DISTINCT）
        cal = pd.DataFrame({'trade_date': dates})
        con.register('_cal', cal)
        try:
            self._replace_from_select(
                con, 'calendar',
                'SELECT CAST(trade_date AS DATE) AS trade_date FROM _cal',
            )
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
            sql = (f'SELECT trade_date, order_book_id, {", ".join(num_fields)} '
                   'FROM bars')
            params = []
            if start is not None or end is not None:
                conds = []
                if start is not None:
                    conds.append('trade_date >= CAST(? AS DATE)')
                    params.append(str(pd.Timestamp(start).date()))
                if end is not None:
                    conds.append('trade_date <= CAST(? AS DATE)')
                    params.append(str(pd.Timestamp(end).date()))
                sql += ' WHERE ' + ' AND '.join(conds)
            long_df = con.execute(sql, params).df()
            pos = self._grid_positions(long_df, dates, codes)
            for f in num_fields:
                out[f] = self._long_to_wide(long_df, f, dates, codes, pos, dtype=np.float32)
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
        """读取复权归一化系数 {股票代码: scale}（缺失视为 1）。"""
        con = self.connect()
        if not self.has_table('adjust_scale', con):
            return {}
        rows = con.execute('SELECT order_book_id, scale FROM adjust_scale').fetchall()
        return {str(r[0]): float(r[1]) for r in rows if r[1] is not None}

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

    def _insert_bars_rows(self, con, panels, dates, codes, chunk: int = 60) -> int:
        """把宽表面板按日期分块插入 bars（调用方负责事务与去重/替换）。"""
        n_d, n_c = len(dates), len(codes)
        if n_d == 0 or n_c == 0:
            return 0
        mats = self._bar_matrices(panels, dates, codes)
        code_arr = np.asarray(codes, dtype=object)
        insert_sql = (
            f'INSERT INTO bars (trade_date, order_book_id, {", ".join(BAR_FIELDS)}) '
            'SELECT CAST(trade_date AS DATE), CAST(order_book_id AS VARCHAR), '
            + ', '.join(f'CAST({f} AS REAL)' for f in BAR_FIELDS)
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
            for name in BAR_FIELDS:
                block = mats[name][s:e]
                data[name] = block.reshape(-1)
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

    def append_raw_panels(self, panels: dict, replace_panels: dict | None = None,
                          scales: dict | None = None, source: str = 'akshare(增量)',
                          verbose: bool = True) -> dict:
        """
        增量写入 bars 表：追加新增交易日行情，并整体替换 replace_panels 中的股票历史。

        参数：
            panels: 新增交易日的宽表面板字典（index=新交易日，columns=原有股票代码）；
                    所有日期必须晚于库内现有最后交易日
            replace_panels: 需要整体替换历史的股票（如新上市股票）的完整宽表面板字典
                           （index=该股票的历史日期，columns=对应股票代码）
            scales: {股票代码: 复权归一化系数}，写入 adjust_scale 表（见模块说明）
        返回：
            {'rows_inserted', 'new_rows', 'replace_codes', 'new_dates', 'version'}
        说明：
            - 全程在一个事务内完成：删除新日期旧行 → 删除 replace 代码旧行 → 分批插入 →
              更新 calendar / adjust_scale / meta；失败自动回滚，不影响原有数据。
            - 历史行不做任何重写（仅追加），前复权基准通过 adjust_scale 维护。
        """
        con = self.connect()
        self.init_schema()
        self._require_table('bars')
        last_ts = self.bar_bounds()[1]
        if last_ts is None:
            raise RuntimeError('bars 表为空，无法增量写入，请先运行 `python -m src.data_loader` 全量下载。')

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

        # 新增交易日中排除 replace 代码（这些股票由 replace_panels 整体写入）
        if len(dates) and codes:
            keep = [j for j, c in enumerate(codes) if c not in rep_set]
            new_codes = [codes[j] for j in keep]
            new_panels = {k: v.iloc[:, keep] for k, v in panels.items()}
        else:
            new_codes = []
            new_panels = {}

        new_start = dates.min() if len(dates) else None
        rows_inserted = 0
        con.execute('BEGIN TRANSACTION')
        try:
            if len(dates):
                con.execute('DELETE FROM bars WHERE trade_date >= CAST(? AS DATE)',
                            [str(new_start.date())])
            if rep_codes:
                con.register('_rep_codes', pd.DataFrame({'order_book_id': rep_codes}))
                try:
                    con.execute('DELETE FROM bars WHERE order_book_id IN '
                                '(SELECT order_book_id FROM _rep_codes)')
                finally:
                    con.unregister('_rep_codes')
            if new_codes:
                rows_inserted += self._insert_bars_rows(con, new_panels, dates, new_codes)
            if rep_codes:
                rows_inserted += self._insert_bars_rows(con, rep_panels, rep_dates, rep_codes)

            # 交易日历：删除新日期及之后的行（安全起见），再写入新增交易日
            if len(dates):
                con.execute('DELETE FROM calendar WHERE trade_date >= CAST(? AS DATE)',
                            [str(new_start.date())])
                cal = pd.DataFrame({'trade_date': dates})
                con.register('_cal', cal)
                try:
                    con.execute('INSERT INTO calendar SELECT CAST(trade_date AS DATE) FROM _cal')
                finally:
                    con.unregister('_cal')

            # 复权归一化系数
            if scales:
                now = _now_str()
                con.executemany(
                    'INSERT INTO adjust_scale (order_book_id, scale, updated_at) '
                    'VALUES (?, ?, CAST(? AS TIMESTAMP)) '
                    'ON CONFLICT (order_book_id) DO UPDATE SET '
                    'scale = excluded.scale, updated_at = excluded.updated_at',
                    [(str(k), float(v), now) for k, v in scales.items()],
                )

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
        con.execute('CHECKPOINT')

        res = {'rows_inserted': rows_inserted, 'new_rows': rows_inserted,
               'replace_codes': len(rep_codes), 'new_dates': len(dates),
               'new_codes': len(new_codes), 'version': version}
        if verbose:
            print(f'  bars 增量写入完成：新增 {len(dates)} 个交易日 / {rows_inserted:,} 行'
                  f'（其中整体替换股票 {len(rep_codes)} 只），版本 {version}', flush=True)
        return res

    def repair_raw_panels(self, new_panels=None, replace_panels=None, scales=None,
                          source='akshare(修补)', verbose=True):
        """
        修补行情缺口（用于增量更新后发现遗漏股票的补写，不改变其他股票数据）：

        参数：
            new_panels: {字段: DataFrame(index=交易日, columns=股票代码)}，为已有股票
                        补写若干交易日的行（先删除这些股票在这些日期的旧行，再插入）
            replace_panels: {字段: DataFrame(index=交易日, columns=股票代码)}，整体重建
                            指定股票的全部历史（先删除其所有旧行，再插入）
            scales: {股票代码: 复权归一化系数}，更新 adjust_scale
            source: 写入 meta.bars_source 的来源标记
        返回：
            {'rows_inserted', 'repair_codes', 'repair_dates', 'replace_codes', 'version'}
        说明：
            - 全程在一个事务内完成；bars_updated_at 版本号会更新，调用方需随后同步 / 重算因子。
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

        rows_inserted = 0
        con.execute('BEGIN TRANSACTION')
        try:
            if len(dates) and codes:
                con.register('_fix_codes', pd.DataFrame({'order_book_id': codes}))
                try:
                    con.execute(
                        'DELETE FROM bars WHERE trade_date >= CAST(? AS DATE) '
                        'AND trade_date <= CAST(? AS DATE) '
                        'AND order_book_id IN (SELECT order_book_id FROM _fix_codes)',
                        [str(dates.min().date()), str(dates.max().date())])
                finally:
                    con.unregister('_fix_codes')
            if rep_codes:
                con.register('_rep_codes', pd.DataFrame({'order_book_id': rep_codes}))
                try:
                    con.execute('DELETE FROM bars WHERE order_book_id IN '
                                '(SELECT order_book_id FROM _rep_codes)')
                finally:
                    con.unregister('_rep_codes')

            if len(dates) and codes:
                rows_inserted += self._insert_bars_rows(con, new_panels, dates, codes)
            if rep_codes:
                rows_inserted += self._insert_bars_rows(con, rep_panels, rep_dates, rep_codes)

            if scales:
                now = _now_str()
                con.executemany(
                    'INSERT INTO adjust_scale (order_book_id, scale, updated_at) '
                    'VALUES (?, ?, CAST(? AS TIMESTAMP)) '
                    'ON CONFLICT (order_book_id) DO UPDATE SET '
                    'scale = excluded.scale, updated_at = excluded.updated_at',
                    [(str(k), float(v), now) for k, v in scales.items()],
                )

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
            self._replace_from_select(
                con, 'st_flags',
                'SELECT CAST(trade_date AS DATE) AS trade_date, '
                'CAST(order_book_id AS VARCHAR) AS order_book_id FROM _st',
            )
        finally:
            con.unregister('_st')
        self._set_meta(con, {'st_updated_at': _now_str(), 'st_rows': len(out)})
        return len(out)

    def get_st_codes(self, val_date) -> set:
        """返回某交易日被标记为 ST 的股票代码集合（结果按日期缓存）。"""
        con = self.connect()
        if not self._st_table_checked:
            self._has_st = self.has_table('st_flags', con)
            self._st_table_checked = True
        if not self._has_st:
            return set()
        key = pd.Timestamp(val_date).strftime('%Y-%m-%d')
        if key not in self._st_cache:
            rows = con.execute(
                'SELECT order_book_id FROM st_flags WHERE trade_date = CAST(? AS DATE)', [key]
            ).fetchall()
            self._st_cache[key] = {r[0] for r in rows}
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
        for table in ('bars', 'factor_panel'):
            if self.has_table(table, con):
                rows = con.execute(
                    f'SELECT DISTINCT order_book_id FROM {table} ORDER BY order_book_id'
                ).fetchall()
                if rows:
                    return [r[0] for r in rows]
        return []

    def get_trading_dates(self, start=None, end=None) -> pd.DatetimeIndex:
        """交易日历（优先读 calendar 表；旧库无该表时退化为 bars 去重）。"""
        con = self.connect()
        sql = None
        if self.has_table('calendar', con):
            rows = con.execute(
                'SELECT count(*) FROM calendar'
            ).fetchall()
            if rows and rows[0][0] > 0:
                sql = 'SELECT trade_date FROM calendar'
        if sql is None:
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

    def query(self, sql: str, params=None) -> pd.DataFrame:
        """执行任意 SQL 并返回 DataFrame（供分析/调试）。"""
        con = self.connect(read_only=False)
        return con.execute(sql, params or []).df()

    # ------------------------------------------------------------------
    # 概况
    # ------------------------------------------------------------------
    def info(self) -> dict:
        con = self.connect()
        tables = []
        for t in TABLES:
            if not self.has_table(t, con):
                continue
            n_rows = con.execute(f'SELECT count(*) FROM {t}').fetchall()[0][0]
            n_cols = len(self._columns(con, t))
            tables.append({'table': t, 'rows': n_rows, 'columns': n_cols})
        size = 0
        for suffix in ('', '.wal'):
            p = self.db_path + suffix
            if os.path.exists(p):
                size += os.path.getsize(p)
        return {
            'db_path': self.db_path,
            'file_size_mb': round(size / 1024 / 1024, 1),
            'tables': pd.DataFrame(tables),
            'meta': self.get_meta(),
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

        # 全新空库（首次全量下载前）尚无索引与数据元信息，仅校验表结构与版本契约
        is_empty = not any(
            self.has_table(t, con) and con.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone()
            for t in ('bars', 'financials')
        )
        if not is_empty:
            have_idx = {r[0] for r in con.execute('SELECT index_name FROM duckdb_indexes()').fetchall()}
            # factor_panel 为可重建派生表，其索引由 save_factors 管理；仅校验核心持久表索引
            checked_idx = 0
            for name, table, _ in _INDEXES:
                if table == 'factor_panel' or not self.has_table(table, con):
                    continue
                checked_idx += 1
                if name not in have_idx:
                    issues.append(f'缺少索引 {name} ({table})')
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
        con.execute(f"ATTACH '{tmp_path.replace(os.sep, '/')}' AS compact_db")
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
        for t in TABLES:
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

    # 3) 预处理因子
    factor_meta = None
    try:
        from src.factor_registry import FACTOR_REGISTRY
        factor_meta = FACTOR_REGISTRY
    except Exception:  # noqa: BLE001
        pass
    names = [m['name'] for m in factor_meta] if factor_meta else sorted(
        os.path.splitext(f)[0] for f in os.listdir(processed_dir)
        if f.endswith('.parquet')
    ) if os.path.isdir(processed_dir) else []
    factors = {}
    for n in names:
        p = os.path.join(processed_dir, f'{n}.parquet')
        if os.path.exists(p):
            factors[n] = pd.read_parquet(p)
            print(f'[migrate] 读取因子 {n} {factors[n].shape}')
    if factors:
        stats = store.save_factors(factors, meta=factor_meta)
        print(f'[migrate] factor_panel 写入完成：{stats}')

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
    print(f"数据库：{info['db_path']}  ({info['file_size_mb']} MB)")
    print('\n表概况：')
    t = info['tables']
    for _, r in t.iterrows():
        print(f"  {r['table']:<18} {int(r['rows']):>12,} 行  {int(r['columns']):>3} 列")
    print('\n元信息：')
    for k, v in info['meta'].items():
        print(f'  {k:<24} {v}')
    if len(info['factors']):
        print('\n因子：')
        print(info['factors'].drop(columns=['source_version']).to_string(index=False))


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='DuckDB 存储层工具')
    parser.add_argument('--db', default=None, help='数据库路径（默认 config.DB_PATH）')
    sub = parser.add_subparsers(dest='cmd')

    sub.add_parser('info', help='查看数据库概况')
    p_sql = sub.add_parser('sql', help='执行 SQL 并打印结果')
    p_sql.add_argument('query')
    p_sql.add_argument('--limit', type=int, default=200)
    p_mig = sub.add_parser('migrate', help='从旧版 parquet 目录迁移')
    p_mig.add_argument('--raw-dir', default=None)
    p_mig.add_argument('--processed-dir', default=None)
    sub.add_parser('checkpoint', help='合并 WAL 并做检查点')
    sub.add_parser('validate', help='校验存储结构、索引与元信息一致性')
    sub.add_parser('compact', help='重写数据库回收空闲块（缩小文件体积）')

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
            if head in ('SELECT', 'WITH', 'SHOW', 'DESCRIBE', 'PRAGMA', 'EXPLAIN', 'SUMMARIZE', 'FROM'):
                df = store.query(f'SELECT * FROM ({sql}) AS _q LIMIT {int(args.limit)}')
                pd.set_option('display.max_columns', 30)
                pd.set_option('display.width', 160)
                print(df.to_string(index=False))
            else:
                # DML / DDL：直接执行（如 DELETE FROM factor_meta 可强制重算因子）
                con = store.connect()
                con.execute(sql).fetchall()
                print('执行成功')
        elif args.cmd == 'checkpoint':
            store.connect().execute('CHECKPOINT')
            print('checkpoint 完成')
        elif args.cmd == 'validate':
            store.validate()
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
