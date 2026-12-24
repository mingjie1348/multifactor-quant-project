"""从 results/ 构建 GitHub Pages 静态站点（纯标准库，无外部依赖）。

用法：
    python3 scripts/build_pages.py
    python3 scripts/build_pages.py --out site

设计目标：
- 首页以「每日预测股票结果」为主：直接展示 V2 主策略与 V3 行业约束的预测清单；
- 只打包 results/ 下的报告（html/png/csv/json），绝不触碰 data/ 下的 DuckDB 与缓存；
- 无外部 CDN/JS 依赖，离线可查看；
- 若 results/ 为空则失败退出，避免空产物覆盖线上已发布的 Pages。
"""
from __future__ import annotations

import argparse
import csv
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


def num(x, digits: int = 3) -> str:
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


def load_csv_records(path: Path) -> list[dict]:
    """兼容旧版 results（无 predictions.json）时从 CSV 读取预测清单。"""
    try:
        with path.open(encoding="utf-8-sig", newline="") as fp:
            return [dict(r) for r in csv.DictReader(fp)]
    except (OSError, ValueError):
        return []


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
            num(item.get("sharpe"), 2),
            pct(item.get("max_drawdown")),
            num(item.get("calmar"), 2),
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


def signed_pct(x, digits: int = 1) -> str:
    """A 股习惯：涨为红、跌为绿。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return '<span class="muted">—</span>'
    cls = "up" if v > 0 else ("down" if v < 0 else "muted")
    return f'<span class="{cls}">{v * 100:+.{digits}f}%</span>'


def prediction_rows(rows: list[dict]) -> str:
    out = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name", "") or "—")
        res = str(r.get("resonance", "") or "")
        badge = f'<span class="badge">{esc(res)}</span>' if res else ""
        ind = esc(r.get("industry_name", "") or "")
        cells = [
            str(i),
            f'<span class="mono">{esc(code)}</span>',
            name,
            num(r.get("score")),
            badge,
            num(r.get("close"), 2),
            signed_pct(r.get("dist_to_60d_high")),
            num(r.get("vol_ratio"), 2),
            signed_pct(r.get("ret_20")),
            num(r.get("vcp_squeeze"), 2),
            num(r.get("amount_yi"), 2),
            num(r.get("mcap_yi"), 0),
            ind,
        ]
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "\n".join(out) or '<tr><td colspan="13" class="muted">暂无预测结果</td></tr>'


def prediction_panel(panel_id: str, rows: list[dict], active: bool = False) -> str:
    cls = "panel active" if active else "panel"
    return (
        f'<div class="{cls}" id="{panel_id}">'
        '<div class="table-wrap"><table><thead><tr>'
        '<th>#</th><th>代码</th><th>名称</th><th>综合分</th><th>共振</th>'
        '<th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th>'
        '<th>波动收缩</th><th>成交额(亿)</th><th>市值(亿)</th><th>行业代码</th>'
        '</tr></thead><tbody>'
        f'{prediction_rows(rows)}'
        '</tbody></table></div></div>'
    )


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg:#f6f8fb; --card:#fff; --ink:#1f2b3d; --muted:#6b7890; --line:#e5eaf2; --accent:#2c5cc5; --up:#c62828; --down:#1b8a5a; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; }
.wrap { max-width:1280px; margin:0 auto; padding:32px 24px 64px; }
header { border-bottom:1px solid var(--line); padding-bottom:22px; margin-bottom:24px; }
h1 { margin:0 0 8px; font-size:28px; letter-spacing:.3px; }
h2 { font-size:19px; margin:32px 0 14px; padding-left:10px; border-left:3px solid var(--accent); }
.sub { color:var(--muted); font-size:13px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:14px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px 20px; }
.card-title { color:var(--muted); font-size:12px; }
.card-value { font-size:26px; font-weight:650; margin:4px 0; font-variant-numeric:tabular-nums; }
.card-note { color:var(--muted); font-size:11px; }
.btn { display:inline-block; padding:9px 16px; border-radius:8px; text-decoration:none; font-weight:600; font-size:13px; }
.btn.primary { background:var(--accent); color:#fff; }
.btn.ghost { background:var(--card); color:var(--accent); border:1px solid var(--line); }
.tabs { display:flex; flex-wrap:wrap; gap:8px; margin:0 0 14px; }
.tab { padding:8px 16px; border:1px solid var(--line); border-radius:8px; background:var(--card);
  color:var(--muted); cursor:pointer; font-size:13px; font-weight:600; }
.tab.active { background:var(--accent); border-color:var(--accent); color:#fff; }
.panel { display:none; }
.panel.active { display:block; }
.table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:10px; background:var(--card); }
table { width:100%; border-collapse:collapse; font-size:13px; font-variant-numeric:tabular-nums; }
th,td { padding:10px 10px; text-align:right; border-bottom:1px solid var(--line); white-space:nowrap; }
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3),th:nth-child(5),td:nth-child(5),th:last-child,td:last-child { text-align:left; }
th { background:#eef2f8; color:#40506b; font-weight:600; position:sticky; top:0; }
tr:last-child td { border-bottom:none; }
tbody tr:hover { background:#f8faff; }
.mono { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
.up { color:var(--up); font-weight:600; }
.down { color:var(--down); font-weight:600; }
.badge { display:inline-block; padding:2px 8px; border-radius:6px; background:#fdecec; color:#c62828; font-size:11px; font-weight:600; }
.muted { color:var(--muted); }
.gallery { display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:16px; }
figure { margin:0; background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }
figure img { width:100%; height:auto; display:block; }
figcaption { color:var(--muted); font-size:12px; margin-top:8px; text-align:center; }
ul { columns:2; padding-left:20px; font-size:13px; }
li { margin:4px 0; word-break:break-all; }
a { color:var(--accent); }
.note { color:var(--muted); font-size:12px; margin:8px 0 0; }
.disclaimer { margin-top:36px; padding:16px 18px; background:#fff8ec; border:1px solid #f2dfb8;
  border-radius:8px; font-size:12px; color:#6b572e; }
footer { margin-top:24px; color:var(--muted); font-size:12px; }
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>__H1__</h1>
  <div class="sub">数据截止 __DATE__ · 页面生成 __NOW__ · 每日由 GitHub Actions 自动更新</div>
  <p style="margin:16px 0 0">__ENTRY__
    <a class="btn ghost" href="results/trend_breakout_v2/report.html">完整回测研报</a>
    <a class="btn ghost" href="results/predictions.json">预测数据 JSON</a>
  </p>
</header>
<h2>本期预测概览</h2>
<div class="cards">__CARDS__</div>
<h2>预测股票结果</h2>
<div class="tabs">__TABS__</div>
__PANELS__
<p class="note">按综合得分降序；「共振」为三维共振信号标记；20 日涨幅与距 60 日高点采用 A 股习惯（红涨绿跌）。</p>
<h2>策略绩效对比（V3 行业约束与中性化）</h2>
<div class="table-wrap">__PERF_TABLE__</div>
<h2>图表预览</h2>
<div class="gallery">__GALLERY__</div>
<h2>数据与报告文件</h2>
<ul>__FILE_LIST__</ul>
<div class="disclaimer"><b>免责声明</b>：以上股票清单为量化模型基于公开历史数据的输出，仅作研究记录，<b>不构成任何投资建议或买卖依据</b>。
市场有风险，投资需谨慎；过往表现不预示未来收益。任何投资决策应独立判断，必要时咨询持牌专业机构。</div>
<footer>数据源：AKShare 免费公开数据源 · 存储：DuckDB · 云端全自动重算与发布</footer>
</div>
<script>
function showPanel(id, btn) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  btn.classList.add('active');
}}
</script>
</body>
</html>
"""


def render_index(files: list[str], latest_date: str, v2: dict, v3: dict, pred: dict) -> str:
    v2_perf = perf_items(v2)
    v2_main = next((p for p in v2_perf if "主策略" in str(p.get("label", "")) and "|" not in str(p.get("label", ""))), {})
    v2_oos = next((p for p in v2_perf if "主策略" in str(p.get("label", "")) and "OOS" in str(p.get("label", ""))), {})
    if not v2_main and v2_perf:
        v2_main = v2_perf[0]

    rows_v2 = pred.get("v2_main") or []
    rows_cap2 = pred.get("v3_cap2") or []
    rows_ncap = pred.get("v3_neutral_cap") or []
    resonance_n = sum(1 for r in rows_v2 if "共振" in str(r.get("resonance", "")))

    cards = "".join([
        card("预测股票数", str(len(rows_v2)), "V2 主策略 · 收盘信号"),
        card("三维共振", str(resonance_n), "多维度同时触发"),
        card("数据截止", latest_date or "—", "最新完整交易日"),
        card("主策略回测年化", pct(v2_main.get("annual_return")), f"夏普 {num(v2_main.get('sharpe'), 2)}"),
        card("样本外年化", pct(v2_oos.get("annual_return")), "OOS 表现"),
    ])

    definitions = [
        ("panel-v2", "V2 主策略", rows_v2, True),
        ("panel-cap2", "V3 行业上限 2 只", rows_cap2, False),
        ("panel-ncap", "V3 中性化 + 行业上限", rows_ncap, False),
    ]
    tabs = "".join(
        f'<button class="tab{" active" if active else ""}" '
        f'onclick="showPanel(\'{pid}\', this)">{esc(label)} ({len(rows)})</button>'
        for pid, label, rows, active in definitions
    )
    panels = "\n".join(prediction_panel(pid, rows, active) for pid, _, rows, active in definitions)

    main_labels = ["v2_base", "cap3", "cap2", "neutral", "neutral_cap"]
    rows = perf_rows(v3, main_labels) or perf_rows(v2, [])
    perf_table = (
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

    file_list = "\n".join(
        f'<li><a href="{esc(f)}">{esc(f)}</a></li>'
        for f in files if f.endswith((".csv", ".json"))
    ) or '<li class="muted">暂无数据文件</li>'

    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M CST")
    date_label = latest_date or pred.get("date", "")
    replacements = {
        "__TITLE__": f"A股量化选股 · 每日预测结果（{date_label or '—'}）",
        "__H1__": "A股量化选股 · 每日预测结果",
        "__DATE__": esc(date_label or "—"),
        "__NOW__": esc(now),
        "__ENTRY__": (
            '<a class="btn primary" href="results/trend_breakout_v2/report.html">查看完整研报</a>'
            if "results/trend_breakout_v2/report.html" in files else ""
        ),
        "__CARDS__": cards,
        "__TABS__": tabs,
        "__PANELS__": panels,
        "__PERF_TABLE__": perf_table,
        "__GALLERY__": gallery,
        "__FILE_LIST__": file_list,
    }
    out = PAGE_TEMPLATE
    for key, val in replacements.items():
        out = out.replace(key, val)
    return out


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
    pred = load_json(results / "predictions.json")
    if not pred:
        pred = {
            "date": "",
            "v2_main": load_csv_records(results / "trend_breakout_v2" / "latest_vcp_pullback.csv"),
            "v3_cap2": load_csv_records(results / "trend_breakout_v3" / "latest_cap2.csv"),
            "v3_neutral_cap": load_csv_records(results / "trend_breakout_v3" / "latest_neutral_cap.csv"),
        }
    latest_date = pred.get("date") or v3.get("latest_date") or v2.get("latest_date") or (
        v2.get("data_range") or ["", ""]
    )[-1] or ""

    (out / "index.html").write_text(render_index(files, latest_date, v2, v3, pred), encoding="utf-8")
    # 禁止 Jekyll 处理，确保 results/ 下划线目录与原始文件原样发布
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"PAGES_BUILD_OK files={len(files) + 2} bytes={total} latest_date={latest_date or 'unknown'} "
          f"predictions={len(pred.get('v2_main') or [])} out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
