"""
主入口：运行唯一正式策略（V3.2 低波缩量突破 · Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤）的因子检验、回测与预测输出。
等价于直接运行 python3 run_strategy.py。
"""
from __future__ import annotations

from run_strategy import run


if __name__ == '__main__':
    run()
