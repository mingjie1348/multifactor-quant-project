"""
从 src/strategy.py 的因子与维度元数据单一真源同步 README 中的因子表与维度命名空间表。
运行：python3 scripts/sync_factor_docs.py
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.strategy import render_dimension_tables_md, render_factor_table_md  # noqa: E402

README = os.path.join(ROOT, 'README.md')
BLOCKS = {
    'FACTOR_TABLE': render_factor_table_md,
    'DIMENSION_TABLES': render_dimension_tables_md,
}


def sync(text: str) -> str:
    for tag, render in BLOCKS.items():
        pat = re.compile(rf'(<!-- {tag}:START -->\n)(.*?)(<!-- {tag}:END -->)', re.S)
        if not pat.search(text):
            raise RuntimeError(f'README 缺少标记块 {tag}:START / {tag}:END')
        body = render().rstrip('\n') + '\n'
        text = pat.sub(lambda m: m.group(1) + body + m.group(3), text, count=1)
    return text


def main() -> None:
    with open(README, encoding='utf-8') as f:
        old = f.read()
    new = sync(old)
    if new == old:
        print('README 因子与维度表已是最新，无需改动')
        return
    with open(README, 'w', encoding='utf-8') as f:
        f.write(new)
    print('README 因子表与维度命名空间表已从 src/strategy.py 同步')


if __name__ == '__main__':
    main()
