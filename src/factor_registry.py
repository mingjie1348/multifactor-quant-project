"""
因子注册表：集中管理所有因子的元信息。
每个因子包含：
- name: 因子名称（用于文件保存、结果输出）
- func: 计算函数（来自 factor_calc 模块）
- is_negative: 是否为负向因子（True 表示需要取反）
- kwargs: 传递给计算函数的额外参数（可选）
"""

from src.factor_calc import (
    calc_momentum,
    calc_volatility,
    calc_volume_ratio,
    calc_amihud,
    calc_turnover_ratio,
    calc_alpha13,
    calc_bm_log
)

FACTOR_REGISTRY = [
    {
        'name': 'mom_20',
        'func': calc_momentum,
        'is_negative': True,
        'data_deps': ['close'],
        'kwargs': {'window': 20}
    },
    {
        'name': 'vol',
        'func': calc_volatility,
        'is_negative': True,
        'data_deps': ['close'],
        'kwargs': {'window': 20}
    },
    {
        'name': 'volume_ratio',
        'func': calc_volume_ratio,
        'is_negative': True,
        'data_deps': ['volume'],
        'kwargs': {'window': 20}
    },
    {
        'name': 'amihud',
        'func': calc_amihud,
        'is_negative': False,
        'data_deps': ['close', 'amount'],
        'kwargs': {'window': 20}
    },
    {
        'name': 'turnover_ratio',
        'func': calc_turnover_ratio,
        'is_negative': True,
        'data_deps': ['turnover_rate'],
        'kwargs': {'window': 20}
    },
    {
        'name': 'alpha13',
        'func': calc_alpha13,
        'is_negative': False,
        'data_deps': ['close', 'volume'],
        'kwargs': {'window': 5}
    },
    {
        'name': 'bm_log',
        'func': calc_bm_log,
        'is_negative': False,
        'data_deps': ['bm'],
        'kwargs': {}
    }
]