"""从 results/ 构建 GitHub Pages 静态站点（纯标准库，无外部依赖）。

用法：
    python3 scripts/build_pages.py
    python3 scripts/build_pages.py --out site

设计目标：
- 只打包 results/ 下的报告（html/png/csv/json），绝不触碰 data/ 下的 DuckDB 与缓存；
- 无外部 CDN/JS 依赖，离线可查看；
- 若 results/ 为空则失败退出，避免空产物覆盖线上已发布的 Pages。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS = ROOT / "results"
DEFAULT_OUT = ROOT / "site"
ALLOWED_EXT = {".html", ".png", ".csv", ".json", ".svg"}
MAX_FILE_BYTES = 20 * 1024 * 1024  # 单文件上限 20MB，防止误把大文件打进 Pages 产物


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def pct(x, digits: int = 2) -> str:
    try:
        return f"{float(x) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def num(x, digits: int = 2) -> str:
    try:
        return f"{float(x):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def load_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def copy_results(results: Path, out: Path) -> tuple[list[str], int]:
    """复制 results/ 下的静态报告文件到 site/results/，返回相对链接列表与总字节数。"""
    dest_root = out / "results"
    copied: list[str] = []
    total = 0
    if not results.is_dir():
        return copied, total
    for src in sorted(results.rglob("*")):
        if not src.is_file() or src.suffix.lower() not in ALLOWED_EXT:
            continue
        if any(part.startswith(".") for part in src.relative_to(results).parts):
            continue
        size = src.stat().st_size
        if size > MAX_FILE_BYTES:
            print(f"SKIP_LARGE {src.relative_to(results)} ({size} bytes)", file=sys.stderr)
            continue
        rel = src.relative_to(results)
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied.append("results/" + rel.as_posix())
        total += size
    return copied, total


def perf_items(summary: dict) -> list[dict]:
    """兼容 V2（performance/segments 为 dict）与 V3（performance 为 list）结构。"""
    perf = summary.get("performance")
    if isinstance(perf, list):
        return [x for x in perf if isinstance(x, dict)]
    if isinstance(perf, dict):
        items = [x for x in perf.values() if isinstance(x, dict)]
        segments = summary.get("segments")
        if isinstance(segments, dict):
            items += [x for x in segments.values() if isinstance(x, dict)]
        return items
    return []


def perf_rows(summary: dict, labels: list[str]) -> str:
    rows = []
    for item in perf_items(summary):
        label = str(item.get("label", ""))
        if labels and label not in labels:
            continue
        cells = [
            esc(label),
            pct(item.get("annual_return")),
            pct(item.get("annual_vol")),
            num(item.get("sharpe")),
            pct(item.get("max_drawdown")),
            num(item.get("calmar")),
            pct(item.get("win_rate")),
        ]
        rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "\n".join(rows)


def card(title: str, value: str, note: str = "") -> str:
    sub = f'<div class="card-note">{esc(note)}</div>' if note else ""
    return (
        f'<div class="card"><div class="card-title">{esc(title)}</div>'
        f'<div class="card-value">{esc(value)}</div>{sub}</div>'
    )


def render_index(files: list[str], latest_date: str, v2: dict, v3: dict) -> str:
    v2_perf = perf_items(v2)
    v2_main = next((p for p in v2_perf if "主策略" in str(p.get("label", "")) and "|" not in str(p.get("label", ""))), {})
    v2_oos = next((p for p in v2_perf if "主策略" in str(p.get("label", "")) and "OOS" in str(p.get("label", ""))), {})
    if not v2_main and v2_perf:
        v2_main = v2_perf[0]

    cards = "".join([
        card("V2 主策略 · 年化收益", pct(v2_main.get("annual_return")),
             f"区间 {v2_main.get('start', '—')} ~ {v2_main.get('end', '—')}"),
        card("V2 主策略 · 夏普比率", num(v2_main.get("sharpe")),
             f"年化波动 {pct(v2_main.get('annual_vol'))}"),
        card("V2 主策略 · 最大回撤", pct(v2_main.get("max_drawdown"))),
        card("样本外年化收益", pct(v2_oos.get("annual_return")),
             f"标签 {v2_oos.get('label', '—')}"),
    ])

    report_link = "results/trend_breakout_v2/report.html"
    has_report = report_link in files
    entry = (
        f'<a class="btn primary" href="{report_link}">查看 V2 完整研报（HTML）</a>'
        if has_report else '<span class="muted">尚未生成 V2 HTML 报告</span>'
    )

    main_labels = ["v2_base", "cap3", "cap2", "neutral", "neutral_cap"]
    rows = perf_rows(v3, main_labels) or perf_rows(v2, [])
    table = (
        "<table><thead><tr><th>策略</th><th>年化收益</th><th>年化波动</th>"
        "<th>夏普</th><th>最大回撤</th><th>Calmar</th><th>胜率</th></tr></thead>"
        f"<tbody>{rows or '<tr><td colspan=7>暂无绩效数据</td></tr>'}</tbody></table>"
    )

    featured = [
        ("回测净值走势", "results/backtest_nav.png"),
        ("IC 分析", "results/ic_plot.png"),
        ("V2 主策略分组累计收益", "results/trend_breakout_v2/group_cumulative.png"),
        ("V3 净值曲线", "results/trend_breakout_v3/nav_curves.csv"),
    ]
    imgs = []
    for title, rel in featured:
        if rel in files and rel.endswith(".png"):
            imgs.append(
                f'<figure><img src="{esc(rel)}" alt="{esc(title)}" loading="lazy">'
                f'<figcaption>{esc(title)}</figcaption></figure>'
            )
    gallery = "\n".join(imgs) or '<p class="muted">暂无图表产物。</p>'

    csv_items = "\n".join(
        f'<li><a href="{esc(f)}">{esc(f)}</a></li>'
        for f in files if f.endswith((".csv", ".json"))
    ) or '<li class="muted">暂无数据文件</li>'

    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M CST")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A股多因子量化选股 · 研究报告</title>
<style>
:root {{ --bg:#f6f8fb; --card:#fff; --ink:#1f2b3d; --muted:#6b7890; --line:#e5eaf2; --accent:#2c5cc5; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; }}
.wrap {{ max-width:1120px; margin:0 auto; padding:36px 24px 64px; }}
header {{ border-bottom:1px solid var(--line); padding-bottom:24px; margin-bottom:28px; }}
h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:.3px; }}
h2 {{ font-size:19px; margin:34px 0 16px; padding-left:10px; border-left:3px solid var(--accent); }}
.sub {{ color:var(--muted); font-size:13px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px 20px; }}
.card-title {{ color:var(--muted); font-size:12px; }}
.card-value {{ font-size:26px; font-weight:650; margin:4px 0; font-variant-numeric:tabular-nums; }}
.card-note {{ color:var(--muted); font-size:11px; }}
.btn {{ display:inline-block; padding:10px 18px; border-radius:8px; text-decoration:none; font-weight:600; }}
.btn.primary {{ background:var(--accent); color:#fff; }}
.btn.ghost {{ background:var(--card); color:var(--accent); border:1px solid var(--line); }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line);
  border-radius:8px; overflow:hidden; font-size:13px; font-variant-numeric:tabular-nums; }}
th,td {{ padding:10px 12px; text-align:right; border-bottom:1px solid var(--line); }}
th:first-child,td:first-child {{ text-align:left; }}
th {{ background:#eef2f8; color:#40506b; font-weight:600; }}
tr:last-child td {{ border-bottom:none; }}
.gallery {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:16px; }}
figure {{ margin:0; background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }}
figure img {{ width:100%; height:auto; display:block; }}
figcaption {{ color:var(--muted); font-size:12px; margin-top:8px; text-align:center; }}
ul {{ columns:2; padding-left:20px; font-size:13px; }}
li {{ margin:4px 0; word-break:break-all; }}
a {{ color:var(--accent); }}
.muted {{ color:var(--muted); }}
.disclaimer {{ margin-top:36px; padding:16px 18px; background:#fff8ec; border:1px solid #f2dfb8;
  border-radius:8px; font-size:12px; color:#6b572e; }}
footer {{ margin-top:24px; color:var(--muted); font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>A股多因子量化选股 · 研究报告</h1>
  <div class="sub">数据截止 {esc(latest_date or '—')} · 页面生成 {esc(now)} · 静态报告由 GitHub Pages 发布</div>
  <p style="margin:18px 0 0">{entry}
    <a class="btn ghost" href="results/trend_breakout_v3/summary.json">V3 指标 JSON</a>
    <a class="btn ghost" href="README.md">项目说明</a>
  </p>
</header>
<h2>核心指标</h2>
<div class="cards">{cards}</div>
<h2>策略绩效对比（V3 行业约束与中性化）</h2>
{table}
<h2>图表预览</h2>
<div class="gallery">{gallery}</div>
<h2>数据与报告文件</h2>
<ul>{csv_items}</ul>
<div class="disclaimer"><b>免责声明</b>：以上内容基于公开数据和量化分析，仅为研究记录，不构成投资建议。
市场有风险，投资需谨慎；过往表现不预示未来收益。任何投资决策应独立判断，必要时咨询持牌专业机构。</div>
<footer>数据源：AKShare 免费公开数据源 · 存储：本地 DuckDB · 重计算在本地完成，Actions 仅做校验与静态发布</footer>
</div>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages site from results/")
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    results = args.results.resolve()
    out = args.out.resolve()
    files, total = copy_results(results, out)
    if not files:
        print("ERROR: results/ 中没有可发布的报告文件，已中止以避免空部署。", file=sys.stderr)
        return 1

    readme = ROOT / "README.md"
    if readme.is_file():
        shutil.copy2(readme, out / "README.md")
        files.append("README.md")

    v2 = load_json(results / "trend_breakout_v2" / "summary.json")
    v3 = load_json(results / "trend_breakout_v3" / "summary.json")
    latest_date = v3.get("latest_date") or v2.get("latest_date") or (
        v2.get("data_range") or ["", ""]
    )[-1] or ""

    (out / "index.html").write_text(render_index(files, latest_date, v2, v3), encoding="utf-8")
    # 禁止 Jekyll 处理，确保 results/ 下划线目录与原始文件原样发布
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"PAGES_BUILD_OK files={len(files) + 2} bytes={total} latest_date={latest_date or 'unknown'} out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
