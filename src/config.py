"""
全局配置文件
"""
import os

# 日期设置
START_DATE = '2010-01-01'
END_DATE = '2024-12-31'

# 调仓频率（'10d' 表示每10个交易日）
FREQ = '10d'

# 路径设置
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根目录
DATA_DIR = os.path.join(BASE_DIR, 'data')
# DuckDB 数据库：项目唯一的规范化数据存储（可用环境变量 QUANT_DB_PATH 覆盖）
DB_PATH = os.environ.get('QUANT_DB_PATH') or os.path.join(DATA_DIR, 'market.duckdb')
# 数据下载的分块缓存（断点续传用，可整体删除，不影响已入库数据）
CACHE_DIR = os.path.join(DATA_DIR, 'cache')
RESULTS_DIR = os.path.join(BASE_DIR, 'results')

# 其他参数
N_GROUPS = 5           # 分组数
HORIZON = 10           # 未来收益天数
PERIODS_PER_YEAR = 24  # 每年调仓次数，用于年化
