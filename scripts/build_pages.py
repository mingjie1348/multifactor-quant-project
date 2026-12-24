"""从 results/ 构建 GitHub Pages 静态站点（纯标准库，无外部依赖、离线可查看）。

用法：
    python3 scripts/build_pages.py
    python3 scripts/build_pages.py --out site

设计目标：
- 首页以「每日预测股票结果」为主，采用量化看板布局：
  顶部导航 + 深色主视觉（含两套策略的择时状态）→ 本期 KPI → 主策略 Top10 清单（含板块分布条）
  → 主策略净值/回撤曲线与分层绩效 → 成长板块策略（创业板 + 中小板 · Top5）→ 数据与研报下载；
- 同时展示主策略 V3.2（Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤）与
  成长板块策略 V1.1（创业板 + 中小板 · Top5）两套独立策略；
- 只打包 results/ 下的报告（html/png/csv/json），绝不触碰 data/ 下的 DuckDB 与缓存；
- 无外部 CDN/JS 依赖；若 results/ 为空则失败退出，避免空产物覆盖线上已发布的 Pages。
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import shutil
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS = ROOT / "results"
DEFAULT_OUT = ROOT / "site"
ALLOWED_EXT = {".html", ".png", ".csv", ".json", ".svg"}
MAX_FILE_BYTES = 20 * 1024 * 1024  # 单文件上限 20MB，防止误把大文件打进 Pages 产物
MAIN_LABEL = "主策略-低波缩量突破(最终)"
NO_TIMING_LABEL = "主策略-无择时对照"
BENCH_LABEL = "全A等权基准"
GROWTH_FINAL_LABEL = "成长策略-创业板中小板低波突破(最终)"
GROWTH_BENCH_LABEL = "成长板块等权基准"
GROWTH_NO_TIMING_LABEL = "成长策略-无择时对照"

BOARD_CLASS = {"主板": "b-main", "中小板": "b-sme", "创业板": "b-gem", "科创板": "b-star"}
BOARD_COLORS = {"主板": "#2456c7", "中小板": "#6d3fd1", "创业板": "#0e9384", "科创板": "#b46a12"}

# 下载区文件名 → 友好名称（按 results/ 下相对路径匹配，未命中的文件回退为原文件名）
FILE_LABELS = {
    "trend_breakout_v2/report.html": "完整验证研报 HTML",
    "trend_breakout_v2/latest_main.csv": "最新 Top10 清单 CSV",
    "trend_breakout_v2/latest_vcp_pullback.csv": "回踩观察清单 CSV",
    "trend_breakout_v2/nav_curves.csv": "日度净值曲线 CSV",
    "trend_breakout_v2/wf_weights.csv": "Walk-Forward 逐期权重 CSV",
    "trend_breakout_v2/factor_eval_insample.csv": "因子 IC 样本内 CSV",
    "trend_breakout_v2/factor_eval_oos.csv": "因子 IC 样本外 CSV",
    "trend_breakout_v2/sensitivity_insample.csv": "参数敏感性 CSV",
    "trend_breakout_v2/summary.json": "回测汇总 JSON",
    "growth_board/report.html": "完整验证研报 HTML",
    "growth_board/latest_growth.csv": "最新 Top5 候选 CSV",
    "growth_board/nav_curves.csv": "日度净值曲线 CSV",
    "growth_board/wf_weights.csv": "Walk-Forward 逐期权重 CSV",
    "growth_board/factor_eval_insample.csv": "因子 IC 样本内 CSV",
    "growth_board/factor_eval_oos.csv": "因子 IC 样本外 CSV",
    "growth_board/sensitivity_insample.csv": "参数敏感性 CSV",
    "growth_board/summary.json": "回测汇总 JSON",
    "predictions.json": "主策略预测 JSON",
    "growth_predictions.json": "成长策略预测 JSON",
}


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


def fmt_int(x) -> str:
    try:
        return f"{float(x):,.0f}"
    except (TypeError, ValueError):
        return "—"


def perf_cell(x) -> str:
    """A 股习惯：涨为红、跌为绿。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return '<span class="muted">—</span>'
    cls = "up" if v > 0 else ("down" if v < 0 else "")
    return f'<span class="{cls}">{v * 100:.2f}%</span>'


def signed_pct(x, digits: int = 1) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return '<span class="muted">—</span>'
    cls = "up" if v > 0 else ("down" if v < 0 else "muted")
    return f'<span class="{cls}">{v * 100:+.{digits}f}%</span>'


def load_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_csv_records(path: Path) -> list[dict]:
    """兼容无 predictions.json 时从 CSV 读取预测清单。"""
    try:
        with path.open(encoding="utf-8-sig", newline="") as fp:
            return [dict(r) for r in csv.DictReader(fp)]
    except (OSError, ValueError):
        return []


def load_nav(path: Path) -> list[tuple[str, dict[str, float]]]:
    """读取日度净值曲线 CSV → [(date, {bench/main_no_timing/main})]，纯标准库。"""
    out: list[tuple[str, dict[str, float]]] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fp:
            reader = csv.reader(fp)
            header = next(reader, None)
            if not header:
                return out
            idx = {name.strip(): i for i, name in enumerate(header)}
            keys = {k: idx[k] for k in ("bench", "main_no_timing", "main") if k in idx}
            if not keys:
                return out
            for row in reader:
                if not row or not row[0].strip():
                    continue
                rec: dict[str, float] = {}
                ok = True
                for k, i in keys.items():
                    try:
                        rec[k] = float(row[i])
                    except (ValueError, IndexError):
                        ok = False
                        break
                if ok:
                    out.append((row[0].strip(), rec))
    except OSError:
        return []
    return out


def copy_results(results: Path, out: Path) -> tuple[list[str], int]:
    """复制 results/ 下的静态报告文件到 site/results/，返回相对链接列表与总字节数。"""
    dest_root = out / "results"
    if dest_root.exists():
        shutil.rmtree(dest_root)  # 清掉上次构建残留，避免旧文件/临时文件上线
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


# ---------------------------------------------------------------------------
# 小组件
# ---------------------------------------------------------------------------

def _poly_points(xs, ys) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))


def kpi(label: str, value: str, sub: str = "", cls: str = "") -> str:
    return (
        f'<div class="kpi"><div class="k">{esc(label)}</div>'
        f'<div class="v {cls}">{value}</div>'
        f'<div class="s">{sub}</div></div>'
    )


def resonance_badge(res: str) -> str:
    if not res:
        return '<span class="muted">—</span>'
    if "三维" in res:
        cls = "hot"
    elif "双维" in res:
        cls = "warm"
    else:
        cls = "cool"
    return f'<span class="res {cls}">{esc(res)}</span>'


PICK_TH = (
    '<tr>'
    '<th class="c">#</th><th class="l">股票</th><th class="c">板块</th>'
    '<th title="8 因子 rank-z 加权（Walk-Forward 滚动 ICIR 权重）">综合分</th>'
    '<th class="c">共振级别</th>'
    '<th>收盘价</th>'
    '<th title="收盘价 / 近 60 日最高价 − 1，越接近 0 越贴近前高">距60日高点</th>'
    '<th title="当日成交量 / 过去 5 日均量">量比</th>'
    '<th title="近 20 个交易日涨跌幅（策略要求 &lt; 35%，不追高）">20日涨幅</th>'
    '<th title="skew20 = 近 20 日收益偏度，数值越低越受青睐（规避暴涨暴跌彩票股）">负偏度</th>'
    '<th title="vcp_squeeze：20 日波动 &lt; 前 40 日波动时为正值，越大收缩越明显">波动收缩</th>'
    '<th>成交额(亿)</th><th>市值(亿)</th>'
    '</tr>'
)


def prediction_rows(rows: list[dict], empty_msg: str = "暂无预测结果") -> str:
    if not rows:
        return f'<tr><td colspan="13" class="empty">{esc(empty_msg)}</td></tr>'
    try:
        max_score = max(float(r.get("score") or 0) for r in rows) or 1.0
    except (TypeError, ValueError):
        max_score = 1.0
    out = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name") or "—")
        board = str(r.get("board") or "—")
        bcls = BOARD_CLASS.get(board, "b-other")
        try:
            sc = float(r.get("score") or 0)
        except (TypeError, ValueError):
            sc = 0.0
        width = max(6.0, min(100.0, sc / max_score * 100)) if sc > 0 else 0.0
        cells = [
            f'<td class="c rank-cell"><span class="rk{" top" if i <= 3 else ""}">{i}</span></td>',
            f'<td class="l stk-cell" data-label="股票"><div class="stk"><b>{name}</b><span class="code">{esc(code)}</span></div></td>',
            f'<td class="c" data-label="板块"><span class="board {bcls}">{esc(board)}</span></td>',
            f'<td data-label="综合分"><div class="score"><b>{sc:.3f}</b>'
            f'<i class="sbar"><span style="width:{width:.0f}%"></span></i></div></td>',
            f'<td class="c" data-label="共振级别">{resonance_badge(str(r.get("resonance") or ""))}</td>',
            f'<td data-label="收盘价">{num(r.get("close"), 2)}</td>',
            f'<td data-label="距60日高点">{signed_pct(r.get("dist_to_60d_high"))}</td>',
            f'<td data-label="量比">{num(r.get("vol_ratio"), 2)}</td>',
            f'<td data-label="20日涨幅">{signed_pct(r.get("ret_20"))}</td>',
            f'<td data-label="负偏度">{num(r.get("skew20"), 2)}</td>',
            f'<td data-label="波动收缩">{num(r.get("vcp_squeeze"), 2)}</td>',
            f'<td data-label="成交额(亿)">{num(r.get("amount_yi"), 2)}</td>',
            f'<td data-label="市值(亿)">{fmt_int(r.get("mcap_yi"))}</td>',
        ]
        out.append("<tr>" + "".join(cells) + "</tr>")
    return "\n".join(out)


def legend(items: list[tuple[str, str, bool, str]]) -> str:
    """items: [(label, color, dashed, value)]"""
    parts = []
    for label, color, dashed, value in items:
        if dashed:
            sw = (
                '<i class="sw dash" style="color:%s;background:repeating-linear-gradient('
                '90deg,%s 0 4px,transparent 4px 7px)"></i>' % (color, color)
            )
        else:
            sw = f'<i class="sw" style="background:{color}"></i>'
        parts.append(f'<span class="lg">{sw}{esc(label)}<b>{esc(value)}</b></span>')
    return '<div class="legend">' + "".join(parts) + "</div>"


def board_bar(counts: dict[str, int]) -> str:
    total = sum(counts.values())
    if not total:
        return ""
    segs, legs = [], []
    for name, n in counts.items():
        if n <= 0:
            continue
        color = BOARD_COLORS.get(name, "#8a94a6")
        share = n / total * 100
        segs.append(
            f'<span style="width:{share:.2f}%;background:{color}" title="{esc(name)} {n} 只"></span>'
        )
        legs.append(
            f'<span class="lg"><i class="sw" style="background:{color}"></i>{esc(name)} '
            f'<b>{n} 只</b><em>{share:.0f}%</em></span>'
        )
    return f'<div class="mixbar">{"".join(segs)}</div><div class="legend">{"".join(legs)}</div>'


def nav_chart(
    rows: list[tuple[str, dict[str, float]]],
    series: list[dict],
    width: int = 1120,
    height: int = 452,
    with_dd: bool = True,
    oos_start: str = "2024-01-01",
    dd_key: str = "main",
    dd_color: str = "#d33a2c",
    dd_name: str = "主策略",
    compact: bool = False,
) -> str:
    """纯内联 SVG：净值曲线（可叠加样本外区间底色）+ 下方回撤面积图；compact=True 时为窄屏精简版。"""
    rows = [r for r in rows if r[0] >= "2013-01-01"]
    if len(rows) < 2:
        return ""
    n = len(rows)
    step = max(1, n // 520)
    idxs = list(range(0, n, step))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    dates = [rows[i][0] for i in idxs]
    ns = len(idxs)
    fs = 12.5 if compact else 11
    fs_s = 11 if compact else 10.5
    ticks_y = 4 if compact else 5
    if compact:
        pad_l, pad_r = 38, 8
        nav_top = 12
        if with_dd:
            nav_bottom = int(height * 0.58)
            dd_top, dd_bottom = int(height * 0.62), height - 26
        else:
            nav_bottom = height - 28
            dd_top = dd_bottom = 0
        xlabel_y = height - 6
    else:
        pad_l, pad_r = 56, 20
        nav_top = 18
        if with_dd:
            nav_bottom = 292
            dd_top, dd_bottom = 326, height - 34
        else:
            nav_bottom = height - 32
            dd_top = dd_bottom = 0
        xlabel_y = height - 8
    iw = width - pad_l - pad_r
    ih = nav_bottom - nav_top
    fill_id = "navFillC" if compact else "navFill"
    chart_cls = "chart chart-compact" if compact else "chart chart-full"

    def X(k: int) -> float:
        return pad_l + iw * k / max(ns - 1, 1)

    vals_all = []
    for s in series:
        for i in idxs:
            v = rows[i][1].get(s["key"])
            if v is not None:
                vals_all.append(v)
    if not vals_all:
        return ""
    lo, hi = min(vals_all), max(vals_all)
    span = hi - lo or 1.0
    lo -= span * 0.06
    hi += span * 0.06

    def Y(v: float) -> float:
        return nav_top + ih * (1 - (v - lo) / (hi - lo))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="{chart_cls}" role="img" '
        f'aria-label="策略净值与回撤曲线" preserveAspectRatio="xMidYMid meet">'
    ]
    parts.append(
        f'<defs><linearGradient id="{fill_id}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#d33a2c" stop-opacity="0.15"/>'
        '<stop offset="1" stop-color="#d33a2c" stop-opacity="0"/></linearGradient></defs>'
    )

    # 样本外区间底色
    oos_k = next((k for k, d in enumerate(dates) if d >= oos_start), None)
    if oos_k is not None and oos_k < ns - 1:
        x0 = X(oos_k)
        shade_bottom = nav_bottom + (2 if with_dd else 0)
        parts.append(
            f'<rect x="{x0:.1f}" y="{nav_top - 2}" width="{width - pad_r - x0:.1f}" '
            f'height="{shade_bottom - nav_top + 2:.1f}" fill="#eef3ff"/>'
        )
        parts.append(
            f'<line x1="{x0:.1f}" y1="{nav_top - 2}" x2="{x0:.1f}" y2="{shade_bottom:.1f}" '
            f'stroke="#c9d6f3" stroke-width="1" stroke-dasharray="4 4"/>'
        )
        if compact:
            parts.append(
                f'<text x="{width - pad_r - 1:.1f}" y="{nav_top + 14}" text-anchor="end" '
                f'font-size="{fs}" fill="#5f74a8" font-weight="600">'
                f'样本外 {oos_start[2:4]}–{dates[-1][2:4]}</text>'
            )
        else:
            parts.append(
                f'<text x="{x0 + 8:.1f}" y="{nav_top + 14}" font-size="{fs}" fill="#5f74a8" '
                f'font-weight="600">样本外 {oos_start[:4]}–{dates[-1][:4]}</text>'
            )

    # 横向网格 + 纵轴刻度
    for t in range(ticks_y):
        v = lo + (hi - lo) * t / (ticks_y - 1)
        y = Y(v)
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'stroke="#e9edf4" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 7}" y="{y + 4:.1f}" text-anchor="end" font-size="{fs}" '
            f'fill="#7d8aa0">{v:.2f}</text>'
        )

    # 主策略面积
    for s in series:
        if s.get("area"):
            pts = [(X(k), Y(rows[i][1][s["key"]])) for k, i in enumerate(idxs)
                   if rows[i][1].get(s["key"]) is not None]
            if len(pts) > 1:
                area = _poly_points(
                    [p[0] for p in pts] + [pts[-1][0], pts[0][0]],
                    [p[1] for p in pts] + [nav_bottom, nav_bottom],
                )
                parts.append(f'<polygon points="{area}" fill="url(#{fill_id})"/>')

    # 曲线
    for s in series:
        pts = [(X(k), Y(rows[i][1][s["key"]])) for k, i in enumerate(idxs)
               if rows[i][1].get(s["key"]) is not None]
        if len(pts) < 2:
            continue
        dash = f' stroke-dasharray="{s["dash"]}"' if s.get("dash") else ""
        parts.append(
            f'<polyline fill="none" stroke="{s["color"]}" stroke-width="{s.get("width", 1.8)}" '
            f'stroke-linejoin="round" stroke-linecap="round"{dash} '
            f'points="{_poly_points([p[0] for p in pts], [p[1] for p in pts])}"/>'
        )

    # 回撤面板
    if with_dd:
        dd_vals: list[float | None] = []
        peak = float("-inf")
        for _, rec in rows:
            v = rec.get(dd_key)
            if v is None:
                dd_vals.append(None)
                continue
            peak = max(peak, v)
            dd_vals.append(v / peak - 1 if peak > 0 else 0.0)
        sdd = [dd_vals[i] for i in idxs]
        valid = [v for v in sdd if v is not None]
        mn = min(valid + [0.0])
        if mn >= 0:
            mn = -0.01

        def YD(v: float) -> float:
            return dd_top + (dd_bottom - dd_top) * (v / mn)

        parts.append(
            f'<text x="{pad_l}" y="{dd_top - 8}" font-size="{fs}" fill="#7d8aa0" '
            f'font-weight="600">回撤（{esc(dd_name)}）</text>'
        )
        parts.append(
            f'<text x="{width - pad_r}" y="{dd_top - 8}" text-anchor="end" font-size="{fs}" '
            f'fill="#b3392e" font-weight="600">区间最大回撤 {mn * 100:.1f}%</text>'
        )
        pts = [(X(k), YD(v)) for k, v in enumerate(sdd) if v is not None]
        if len(pts) > 1:
            area = _poly_points(
                [p[0] for p in pts] + [pts[-1][0], pts[0][0]],
                [p[1] for p in pts] + [YD(0), YD(0)],
            )
            parts.append(f'<polygon points="{area}" fill="#fbdcd8" fill-opacity="0.9"/>')
            parts.append(
                f'<polyline fill="none" stroke="{dd_color}" stroke-width="1.2" '
                f'stroke-linejoin="round" '
                f'points="{_poly_points([p[0] for p in pts], [p[1] for p in pts])}"/>'
            )
        parts.append(
            f'<line x1="{pad_l}" y1="{YD(0):.1f}" x2="{width - pad_r}" y2="{YD(0):.1f}" '
            f'stroke="#e6c6c2" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 7}" y="{YD(0) + 4:.1f}" text-anchor="end" font-size="{fs_s}" '
            f'fill="#7d8aa0">0%</text>'
        )
        parts.append(
            f'<text x="{pad_l - 7}" y="{YD(mn) + 4:.1f}" text-anchor="end" font-size="{fs_s}" '
            f'fill="#7d8aa0">{mn * 100:.0f}%</text>'
        )

    # 横轴日期（窄屏精简为 3 个刻度）
    if compact:
        x_ticks = sorted(set([0, ns // 2, ns - 1]))
    else:
        x_ticks = list(range(0, ns, max(1, (ns - 1) // 6)))
    for k in x_ticks:
        anchor = "start" if k == 0 else ("end" if k == ns - 1 else "middle")
        parts.append(
            f'<text x="{X(k):.1f}" y="{xlabel_y}" text-anchor="{anchor}" font-size="{fs}" '
            f'fill="#7d8aa0">{dates[k][:7]}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def perf_table(
    perf: dict,
    seg: dict,
    labels: list[str],
    final_label: str,
    pill_cls: str = "",
) -> str:
    rows_html = []
    for label in labels:
        p = perf.get(label)
        if not isinstance(p, dict):
            continue
        a = seg.get(f"{label}|IS_2013_2023") or {}
        b = seg.get(f"{label}|OOS_2024_2026") or {}
        is_final = label == final_label
        mark = f' <span class="pill {pill_cls}">最终</span>' if is_final else ""
        rows_html.append(
            f'<tr class="{"hl" if is_final else ""}"><td class="l" data-label="策略层">{esc(label)}{mark}</td>'
            f'<td data-label="全样本年化">{perf_cell(p.get("annual_return"))}</td>'
            f'<td data-label="夏普"><b>{num(p.get("sharpe"), 2)}</b></td>'
            f'<td data-label="最大回撤">{pct(p.get("max_drawdown"))}</td>'
            f'<td data-label="样本内年化">{perf_cell(a.get("annual_return")) if a else "—"}</td>'
            f'<td data-label="样本外年化">{perf_cell(b.get("annual_return")) if b else "—"}</td>'
            f'<td data-label="样本外夏普">{num(b.get("sharpe"), 2) if b else "—"}</td></tr>'
        )
    if not rows_html:
        rows_html.append('<tr><td colspan="7" class="empty">暂无绩效数据</td></tr>')
    return (
        '<table class="grid"><thead><tr><th class="l">策略层</th><th>全样本年化</th>'
        '<th>夏普</th><th>最大回撤</th><th>样本内年化</th><th>样本外年化</th>'
        f'<th>样本外夏普</th></tr></thead><tbody>{"".join(rows_html)}</tbody></table>'
    )


CSS = """
*,*::before,*::after{box-sizing:border-box}
:root{
  --bg:#f2f5fa;--surface:#fff;--ink:#111c33;--ink2:#2c3a55;--muted:#64748b;--faint:#8b97ab;
  --line:#e2e8f1;--line2:#edf1f7;--blue:#2456c7;--red:#d33a2c;--green:#0f8a5f;
  --amber:#b4690e;--amber-soft:#fff7e8;--violet:#6d3fd1;--violet-soft:#f5f2ff;
  --shadow:0 1px 2px rgba(15,27,51,.04),0 12px 32px -24px rgba(15,27,51,.35);
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
  --gutter:clamp(14px,3vw,24px);
  --maxw:1320px;
  --radius:clamp(14px,1.8vw,18px);
}
html{scroll-behavior:smooth;scroll-padding-top:84px;-webkit-text-size-adjust:100%;text-size-adjust:100%}
html,body{margin:0}
body{background:var(--bg);color:var(--ink);font:14.5px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;overflow-wrap:break-word}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
.muted{color:var(--muted)}
.mono{font-family:var(--mono)}
.topbar{position:sticky;top:0;z-index:50;background:rgba(255,255,255,.88);backdrop-filter:saturate(180%) blur(14px);-webkit-backdrop-filter:saturate(180%) blur(14px);border-bottom:1px solid var(--line)}
.topbar-in{max-width:var(--maxw);margin:0 auto;padding:7px var(--gutter);min-height:58px;display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-weight:750;color:var(--ink);letter-spacing:.2px;white-space:nowrap;flex:0 0 auto}
.brand:hover{text-decoration:none}
.logo{width:28px;height:28px;border-radius:8px;background:linear-gradient(135deg,#1d3f8f,#2f6bff);color:#fff;display:grid;place-items:center;font-size:14px;font-weight:800}
.topnav{display:flex;gap:2px;min-width:0;overflow-x:auto;scrollbar-width:none;-ms-overflow-style:none;flex:0 1 auto}
.topnav::-webkit-scrollbar{display:none}
.topnav a{color:var(--ink2);font-size:13.5px;padding:6px 11px;border-radius:8px;font-weight:550;flex:0 0 auto;white-space:nowrap}
.topnav a:hover{background:#eef2f9;text-decoration:none;color:var(--ink)}
.grow{flex:1 1 auto}
.top-actions{display:flex;gap:8px;align-items:center;flex:0 0 auto;margin-left:auto}
.btn{display:inline-flex;align-items:center;gap:7px;border-radius:10px;padding:9px 15px;font-size:13px;font-weight:650;border:1px solid transparent;transition:.15s ease;white-space:nowrap;cursor:pointer}
.btn:hover{text-decoration:none;transform:translateY(-1px)}
.btn.primary{background:var(--blue);color:#fff;box-shadow:0 8px 20px -12px rgba(36,86,199,.9)}
.btn.primary:hover{background:#1d49ae}
.btn.ghost{background:#fff;color:var(--ink2);border-color:var(--line)}
.btn.ghost:hover{border-color:#c9d4e6;color:var(--blue)}
.btn.light{background:#fff;color:#12244e}
.btn.light:hover{background:#eef3ff}
.btn.outline-light{background:rgba(255,255,255,.08);color:#fff;border-color:rgba(255,255,255,.3)}
.btn.outline-light:hover{background:rgba(255,255,255,.16)}
.btn.sm{padding:7px 12px;font-size:12.5px;border-radius:9px}
.btn.violet{background:var(--violet);color:#fff}
.btn.violet:hover{background:#5c33bd}
.hero{max-width:var(--maxw);margin:clamp(14px,2vw,22px) auto 0;padding:0 var(--gutter)}
.hero-in{position:relative;overflow:hidden;border-radius:clamp(16px,2.2vw,22px);padding:clamp(22px,3vw,38px);color:#fff;background:radial-gradient(900px 420px at 88% -20%,rgba(76,130,255,.55),transparent 65%),radial-gradient(600px 300px at 10% 120%,rgba(124,58,237,.35),transparent 70%),linear-gradient(130deg,#0b1630 0%,#132650 50%,#1b3570 100%);box-shadow:0 30px 60px -34px rgba(13,27,60,.75)}
.hero-in::before{content:"";position:absolute;inset:0;background-image:linear-gradient(rgba(255,255,255,.055) 1px,transparent 1px),linear-gradient(90deg,rgba(255,255,255,.055) 1px,transparent 1px);background-size:40px 40px;-webkit-mask-image:radial-gradient(ellipse at 70% 20%,#000 20%,transparent 78%);mask-image:radial-gradient(ellipse at 70% 20%,#000 20%,transparent 78%);pointer-events:none}
.hero-grid{position:relative;display:grid;grid-template-columns:minmax(0,1.55fr) minmax(290px,.95fr);gap:clamp(20px,3vw,34px);align-items:center}
.eyebrow{display:inline-flex;align-items:center;gap:8px;font-size:11.5px;letter-spacing:1.8px;font-weight:650;color:#9db8f5;text-transform:uppercase}
.eyebrow .dot{width:6px;height:6px;border-radius:50%;background:#5ce0a8;box-shadow:0 0 0 4px rgba(92,224,168,.18);animation:pulse 2.4s infinite}
@keyframes pulse{50%{box-shadow:0 0 0 8px rgba(92,224,168,0)}}
.hero h1{margin:12px 0 10px;font-size:clamp(24px,3.4vw,38px);line-height:1.2;letter-spacing:.5px;font-weight:780}
.hero .lead{margin:0;color:#c6d4ef;font-size:clamp(13px,1.08vw,14px);max-width:640px}
.hero .lead b{color:#fff;font-weight:650}
.hero-meta{display:flex;flex-wrap:wrap;gap:8px 18px;margin-top:18px;color:#a8bce3;font-size:12.5px}
.hero-meta span{display:inline-flex;align-items:center;gap:7px}
.hero-meta i{width:4px;height:4px;border-radius:50%;background:#6f8bc4;display:inline-block}
.hero-actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:24px}
.hero-side{display:flex;flex-direction:column;gap:12px;min-width:0}
.hstat{background:rgba(255,255,255,.075);border:1px solid rgba(255,255,255,.16);border-radius:14px;padding:clamp(11px,1.4vw,14px) clamp(12px,1.6vw,16px);backdrop-filter:blur(6px);display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:12px;align-items:center}
.hstat .ico{width:36px;height:36px;border-radius:10px;display:grid;place-items:center;font-size:16px;font-weight:800;background:rgba(92,224,168,.16);color:#7ef0bd}
.hstat.warn .ico{background:rgba(255,196,84,.16);color:#ffd07a}
.hstat .t{font-size:12px;color:#a9bde3;letter-spacing:.2px}
.hstat .v{font-size:clamp(14px,1.4vw,15px);font-weight:700;color:#fff;margin-top:1px}
.hstat .n{font-size:11.5px;color:#9db0d6;margin-top:2px;line-height:1.5}
.hstat .pill{font-size:11.5px;font-weight:700;padding:4px 10px;border-radius:999px;background:rgba(92,224,168,.16);color:#8af3c3;border:1px solid rgba(92,224,168,.35);white-space:nowrap}
.hstat.warn .pill{background:rgba(255,196,84,.14);color:#ffd07a;border-color:rgba(255,196,84,.4)}
.wrap{max-width:var(--maxw);margin:0 auto;padding:10px var(--gutter) 56px}
.block{margin-top:clamp(24px,3vw,34px)}
.sec-head{display:flex;align-items:flex-end;justify-content:space-between;gap:10px 16px;flex-wrap:wrap;margin-bottom:14px}
.sec-eyebrow{font-size:11px;font-weight:700;letter-spacing:1.6px;color:var(--blue);text-transform:uppercase;margin-bottom:4px}
.sec-head h2{margin:0;font-size:clamp(18px,2vw,22px);font-weight:760;letter-spacing:.2px;line-height:1.3}
.sec-head .tags{display:flex;flex-wrap:wrap;gap:6px}
.tag{display:inline-flex;align-items:center;font-size:11.5px;font-weight:600;padding:4px 9px;border-radius:7px;background:#fff;border:1px solid var(--line);color:var(--ink2)}
.tag.solid{background:var(--blue);color:#fff;border-color:var(--blue)}
.tag.solid.v{background:var(--violet);border-color:var(--violet)}
.tag.soft{background:#eef3ff;border-color:#dbe5fb;color:#2456c7}
.tag.violet{background:var(--violet-soft);border-color:#e0d7ff;color:#5b2fc0}
.kpis{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:clamp(9px,1.2vw,12px)}
.kpis.k4{grid-template-columns:repeat(4,minmax(0,1fr))}
.kpi{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:clamp(11px,1.5vw,15px) clamp(11px,1.5vw,16px) clamp(10px,1.4vw,14px);box-shadow:var(--shadow);position:relative;overflow:hidden;min-width:0}
.kpi::before{content:"";position:absolute;left:0;right:0;top:0;height:3px;background:linear-gradient(90deg,#2f6bff,transparent 85%);opacity:.55}
.kpi .k{font-size:11.5px;color:var(--muted);font-weight:600;letter-spacing:.2px}
.kpi .v{margin:7px 0 4px;font-size:clamp(20px,2vw,25px);font-weight:770;letter-spacing:-.3px;line-height:1.15}
.kpi .v.red{color:var(--red)}
.kpi .v.violet{color:var(--violet)}
.kpi .s{font-size:11.5px;color:var(--muted);line-height:1.5}
.kpi .s b{color:var(--ink2);font-weight:650;white-space:nowrap}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:clamp(16px,2.2vw,22px) clamp(13px,2.4vw,24px);box-shadow:var(--shadow)}
.panel.growth{border-top:4px solid var(--violet);--bar:#7c3aed}
.note{color:var(--muted);font-size:12.5px;line-height:1.75;margin:12px 0 0}
.note b{color:var(--ink2);font-weight:650}
.fineprint{font-size:12px;color:var(--faint);line-height:1.7;margin-top:10px}
.notice{display:flex;gap:10px;align-items:flex-start;border-radius:12px;padding:12px 14px;font-size:13px;margin:0 0 14px;border:1px solid;line-height:1.65}
.notice.ok{background:#effaf4;border-color:#c2ead6;color:#166a4a}
.notice.warn{background:var(--amber-soft);border-color:#f3ddb5;color:#8a5209}
.notice.bad{background:#fff1ee;border-color:#f6cfc8;color:#9c2b1f}
.notice .ni{font-size:15px;line-height:1.4}
.notice b{font-weight:700}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:14px;background:#fff;-webkit-overflow-scrolling:touch}
table.grid{width:100%;border-collapse:collapse;font-size:13px}
table.grid th{background:#f6f8fc;color:#54627a;font-weight:650;font-size:11.5px;letter-spacing:.3px;padding:11px 10px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--line)}
table.grid td{padding:10px 10px;text-align:right;border-bottom:1px solid var(--line2);white-space:nowrap;color:var(--ink2);font-variant-numeric:tabular-nums}
table.grid th.c,table.grid td.c{text-align:center}
table.grid th.l,table.grid td.l{text-align:left}
table.grid tbody tr:last-child td{border-bottom:none}
table.grid tbody tr:hover td{background:#f8faff}
table.grid tr.hl td{background:#fff8f6;font-weight:650;color:var(--ink)}
table.grid tr.hl:hover td{background:#fff4f1}
table.grid td.empty{text-align:center;color:var(--muted);padding:26px}
.rk{display:inline-grid;place-items:center;width:24px;height:24px;border-radius:8px;background:#f0f3f9;color:#586781;font-size:11.5px;font-weight:700}
.rk.top{background:linear-gradient(135deg,#ffe9d6,#ffd6b0);color:#9a4a0a}
.stk{display:flex;flex-direction:column;gap:1px;line-height:1.35}
.stk b{font-size:13.5px;font-weight:680;color:var(--ink);letter-spacing:.1px}
.stk .code{font-family:var(--mono);font-size:11px;color:var(--faint);letter-spacing:.3px}
.board{display:inline-block;font-size:11px;font-weight:650;padding:2px 8px;border-radius:6px;white-space:nowrap}
.b-main{background:#eef3ff;color:#2456c7}
.b-sme{background:#f3efff;color:#6d3fd1}
.b-gem{background:#e9f8f4;color:#0e806f}
.b-star{background:#fdf3e6;color:#a56410}
.b-other{background:#f1f4f9;color:#64748b}
.res{display:inline-block;font-size:11px;font-weight:650;padding:3px 8px;border-radius:7px;white-space:nowrap;border:1px solid transparent}
.res.hot{background:#fff2e8;color:#a8450b;border-color:#ffdcc2}
.res.warm{background:#eef3ff;color:#2456c7;border-color:#d9e4fb}
.res.cool{background:#f3f5f9;color:#5b6b82;border-color:#e6ebf2}
.score{display:flex;flex-direction:column;align-items:flex-end;gap:4px}
.score b{font-weight:700;color:var(--ink);font-size:13px}
.sbar{display:block;width:58px;height:4px;border-radius:99px;background:#eef1f6;overflow:hidden}
.sbar span{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,var(--bar,#d33a2c),#f08a5a)}
.up{color:var(--red);font-weight:650}
.down{color:var(--green);font-weight:650}
.pill{display:inline-block;margin-left:6px;font-size:10.5px;font-weight:700;padding:1px 6px;border-radius:5px;background:var(--red);color:#fff;vertical-align:1px;letter-spacing:.4px}
.pill.v{background:var(--violet)}
.chart-head{display:flex;justify-content:space-between;align-items:center;gap:8px 12px;flex-wrap:wrap;margin-bottom:8px}
.chart-title{font-size:13px;font-weight:700;color:var(--ink2)}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--muted)}
.lg{display:inline-flex;align-items:center;gap:7px;white-space:nowrap}
.lg b{color:var(--ink);font-weight:700;margin-left:2px}
.lg em{font-style:normal;color:var(--faint);margin-left:1px}
.sw{display:inline-block;width:14px;height:3px;border-radius:2px}
.chart-duo{position:relative;min-width:0}
svg.chart{display:block;width:100%;height:auto;margin-top:10px;max-width:100%}
svg.chart.chart-compact{display:none}
.mix{margin-top:14px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:#fbfcfe}
.mixbar{display:flex;height:10px;border-radius:99px;overflow:hidden;background:#eef1f6;gap:2px}
.mixbar span{display:block;height:100%;border-radius:99px}
.mix .legend{margin-top:10px}
.facts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:16px}
.fact{background:#f8fafd;border:1px solid var(--line2);border-radius:12px;padding:11px 14px}
.fact .fk{font-size:11px;color:var(--muted);font-weight:600}
.fact .fv{font-size:16px;font-weight:730;color:var(--ink);margin-top:2px}
.fact .fv small{font-size:11px;color:var(--muted);font-weight:500;margin-left:4px}
.sub-h{font-size:14px;font-weight:720;color:var(--ink);margin:22px 0 10px}
.files{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.fcard{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:16px 18px;box-shadow:var(--shadow);min-width:0}
.fcard h3{margin:0 0 10px;font-size:13px;font-weight:750;color:var(--ink);display:flex;align-items:center;gap:7px}
.fcard h3 i{width:7px;height:7px;border-radius:2px;background:var(--blue);display:inline-block}
.fcard.g h3 i{background:var(--violet)}
.flinks{display:flex;flex-direction:column;gap:4px}
.flinks a{display:flex;justify-content:space-between;gap:10px;align-items:center;font-size:12.5px;color:var(--ink2);padding:6px 8px;border-radius:8px}
.flinks a:hover{background:#f3f6fc;text-decoration:none;color:var(--blue)}
.flinks a span{color:var(--faint);font-size:11px;font-family:var(--mono);flex:0 0 auto}
.disclaimer{margin-top:30px;background:#fffaf0;border:1px solid #f1e0bd;border-radius:14px;padding:16px 20px;font-size:12px;line-height:1.8;color:#6f5a2e}
.disclaimer b{color:#5c4718}
footer{margin-top:18px;color:var(--faint);font-size:12px;display:flex;justify-content:space-between;gap:8px 12px;flex-wrap:wrap}
@media(max-width:1180px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:980px){
  html{scroll-padding-top:104px}
  .hero-grid{grid-template-columns:1fr;gap:20px}
  .topnav{order:3;flex:1 0 100%;margin:0 -6px;padding-bottom:1px}
  .top-actions{margin-left:auto}
}
@media(max-width:900px){.kpis.k4{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:820px){
  .facts{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:720px){
  svg.chart.chart-full{display:none}
  svg.chart.chart-compact{display:block}
  .files{grid-template-columns:1fr}
  .table-wrap.cards{overflow:visible;border:0;background:transparent;border-radius:0}
  .cards table.grid{display:block}
  .cards table.grid thead{display:none}
  .cards table.grid tbody{display:block}
  .cards table.grid tr{position:relative;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px 14px;align-items:baseline;background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 14px 10px;margin-bottom:10px;box-shadow:var(--shadow)}
  .cards table.grid td{display:flex;justify-content:space-between;align-items:baseline;gap:8px;border:0;padding:5px 0;text-align:right;white-space:normal;min-width:0;font-size:13px;line-height:1.5}
  .cards table.grid td::before{content:attr(data-label);flex:0 0 auto;color:var(--muted);font-size:11px;font-weight:600;text-align:left;letter-spacing:.2px}
  .cards table.grid td.rank-cell{position:absolute;top:13px;left:14px;display:block;width:24px;padding:0}
  .cards table.grid td.rank-cell::before{display:none}
  .cards table.grid td.stk-cell{grid-column:1/-1;grid-row:1;display:block;padding:0 0 6px 32px;text-align:left}
  .cards table.grid td.stk-cell::before{display:none}
  .cards table.grid td.stk-cell .stk{flex-direction:row;align-items:baseline;gap:7px;flex-wrap:wrap}
  .cards table.grid td:last-child{grid-column:1/-1}
  .cards table.grid td.empty{display:block;text-align:center;grid-column:1/-1}
  .cards table.grid.perf tr{padding-top:11px}
  .cards table.grid.perf td.l{grid-column:1/-1;display:block;font-weight:750;color:var(--ink);border-bottom:1px dashed var(--line);padding:0 0 7px;margin-bottom:3px;text-align:left;font-size:13.5px}
  .cards table.grid.perf td.l::before{display:none}
  .cards table.grid tr.hl td,.cards table.grid tbody tr:hover td{background:transparent}
  .cards table.grid tr.hl{border-color:#efc7bf;background:#fff8f6}
  .cards table.grid tr.hl td{color:var(--ink)}
}
@media(max-width:700px){
  .kpis,.kpis.k4{grid-template-columns:repeat(2,minmax(0,1fr))}
  body{font-size:14px}
  .hero-in{padding:20px 16px}
  .hero-actions .btn{flex:1 1 auto;justify-content:center}
  .hstat{grid-template-columns:auto minmax(0,1fr)}
  .hstat .pill{grid-column:1/-1;justify-self:start;margin-top:-2px}
  .panel{padding:14px 12px;border-radius:14px}
  .facts{gap:8px}
  .fact{padding:9px 11px}
  .flinks a span{display:none}
}
@media(max-width:420px){
  .kpis{grid-template-columns:1fr}
  .kpi .v{font-size:22px}
  .brand{font-size:13.5px}
  .top-actions .btn{padding:6px 10px;font-size:12px}
}
@media(prefers-reduced-motion:reduce){
  html{scroll-behavior:auto}
  *,*::before,*::after{animation:none!important;transition:none!important}
}
@media print{
  .topbar,.hero-actions{display:none}
  .hero-in,.panel,.kpi,.fcard{box-shadow:none}
  body{background:#fff}
}
"""


# ---------------------------------------------------------------------------
# 首页渲染
# ---------------------------------------------------------------------------

def render_files_section(files: list[str], pred: dict, growth_pred: dict) -> str:
    rel_files = [f[len("results/"):] for f in files if f.startswith("results/")]

    def links_for(prefixes: tuple[str, ...]) -> str:
        items = []
        for rel in rel_files:
            if not rel.startswith(prefixes):
                continue
            label = FILE_LABELS.get(rel) or rel.split("/")[-1]
            items.append(
                f'<a href="results/{esc(rel)}">{esc(label)}<span>{esc(rel.split("/")[-1])}</span></a>'
            )
        return "".join(items) or '<span class="note">暂无文件</span>'

    json_links = []
    if "results/predictions.json" in files:
        json_links.append(
            '<a href="results/predictions.json">主策略预测量与择时状态<span>JSON</span></a>'
        )
    if "results/growth_predictions.json" in files:
        json_links.append(
            '<a href="results/growth_predictions.json">成长策略候选与择时状态<span>JSON</span></a>'
        )
    json_links.append(
        '<a href="results/trend_breakout_v2/latest_main.csv">最新主策略 Top10 清单<span>CSV</span></a>'
    )
    json_links.append(
        '<a href="results/growth_board/latest_growth.csv">最新成长策略候选清单<span>CSV</span></a>'
    )
    docs = ['<a href="README.md">项目说明与完整方法论文档<span>MD</span></a>']
    if any(f == "results/trend_breakout_v2/report.html" for f in files):
        docs.append(
            '<a href="results/trend_breakout_v2/report.html">主策略 V3.2 完整验证研报<span>HTML</span></a>'
        )
    if any(f == "results/growth_board/report.html" for f in files):
        docs.append(
            '<a href="results/growth_board/report.html">成长策略 V1.1 完整验证研报<span>HTML</span></a>'
        )
    return (
        '<div class="files">'
        f'<div class="fcard"><h3><i></i>研报与文档</h3><div class="flinks">{"".join(docs)}</div></div>'
        f'<div class="fcard"><h3><i></i>预测与清单</h3><div class="flinks">{"".join(json_links)}</div></div>'
        f'<div class="fcard"><h3><i></i>主策略数据</h3><div class="flinks">{links_for(("trend_breakout_v2/",))}</div></div>'
        f'<div class="fcard g"><h3><i></i>成长策略数据</h3><div class="flinks">{links_for(("growth_board/",))}</div></div>'
        '</div>'
    )


def growth_timing_brief(gpred: dict, gsummary: dict) -> tuple[bool, str]:
    """成长策略板块择时：返回 (是否通过, 简述)；优先用 MA20 数值拼装，避免文案重复。"""
    timing = (gsummary or {}).get("timing") or {}
    ok = (gpred or {}).get("timing_ok")
    if ok is None:
        ok = timing.get("last_ok", True)
    ok = bool(ok)
    bench, ma = timing.get("last_bench"), timing.get("last_ma")
    if bench is not None and ma is not None:
        op = "&gt;" if float(bench) > float(ma) else "&lt;"
        return ok, f"成长板块等权指数 {float(bench):.3f} {op} MA20 {float(ma):.3f}"
    note = (gpred or {}).get("timing_note") or ("板块择时通过" if ok else "板块择时未通过")
    return ok, esc(note)


def render_growth_section(
    gpred: dict,
    gsummary: dict,
    nav_rows: list[tuple[str, dict[str, float]]],
    files: list[str],
) -> str:
    if not gpred and not gsummary:
        return ""
    gpred = gpred or {}
    gsummary = gsummary or {}
    rows = gpred.get("latest") or []
    metrics = gpred.get("metrics") or {}
    perf = gsummary.get("performance") or {}
    seg = gsummary.get("segments") or {}
    ex = gsummary.get("excess") or {}
    timing_ok, g_brief = growth_timing_brief(gpred, gsummary)
    final = perf.get(GROWTH_FINAL_LABEL) or {}
    final_oos = seg.get(f"{GROWTH_FINAL_LABEL}|OOS_2024_2026") or {}
    ex_oos = (ex.get("vs_bench_oos") or {})

    cards = "".join([
        kpi("成长策略 · 本期条件候选", f"{len(rows)} 只", "Top5 等权 · 10 日调仓 · 收盘信号"),
        kpi("全样本年化", pct(final.get("annual_return") or metrics.get("annual_return")),
            f'夏普 <b>{num(final.get("sharpe") or metrics.get("sharpe"))}</b> · 回撤 '
            f'<b>{pct(final.get("max_drawdown") or metrics.get("max_drawdown"))}</b>', cls="violet"),
        kpi("样本外年化", pct(final_oos.get("annual_return") or metrics.get("oos_annual_return")),
            f'夏普 <b>{num(final_oos.get("sharpe") or metrics.get("oos_sharpe"))}</b> · 回撤 '
            f'<b>{pct(final_oos.get("max_drawdown") or metrics.get("oos_max_drawdown"))}</b>', cls="violet"),
        kpi("样本外年化超额", pct(ex_oos.get("annual_excess") or metrics.get("excess_oos_annual")),
            f'vs 成长板块等权 · IR <b>{num(ex_oos.get("information_ratio"))}</b>', cls="violet"),
    ])

    if timing_ok:
        notice = (
            f'<div class="notice ok"><span class="ni">✅</span><div><b>板块择时通过：</b>'
            f'{g_brief}，本期按 Top5 信号正常开仓。</div></div>'
        )
    else:
        notice = (
            f'<div class="notice warn"><span class="ni">⚠️</span><div><b>板块择时未通过，本期不新开仓（空仓观察）。</b>'
            f'{g_brief}；下方候选表仅作为观察名单，<b>不是本期持仓</b>。</div></div>'
        )

    mix: dict[str, int] = {}
    for r in rows:
        b = str(r.get("board") or "未分类")
        mix[b] = mix.get(b, 0) + 1
    hist_mix = gsummary.get("board_mix") or {}
    hist_txt = " / ".join(
        f"{esc(k)} {float((v or {}).get('share', 0)) * 100:.1f}%" for k, v in hist_mix.items()
    ) or "—"

    chart_html = ""
    if nav_rows:
        last = nav_rows[-1][1]
        lg = legend([
            ("成长策略 V1.1（最终）", "#6d3fd1", False, f'{last.get("main", 0):.2f}'),
            ("成长板块等权基准", "#8a94a6", True, f'{last.get("bench", 0):.2f}'),
        ])
        g_series = [
            {"key": "bench", "color": "#8a94a6", "width": 1.6, "dash": "5 4"},
            {"key": "main", "color": "#6d3fd1", "width": 2.6, "area": True},
        ]
        svg = nav_chart(nav_rows, g_series, width=1120, height=300, with_dd=False)
        svg_c = nav_chart(nav_rows, g_series, width=460, height=250, with_dd=False, compact=True)
        if svg:
            chart_html = (
                '<div class="chart-head" style="margin-top:20px">'
                '<div class="chart-title">净值曲线（起点 = 1.0，含板块 MA20 择时）</div>'
                f'{lg}</div><div class="chart-duo">{svg}{svg_c}</div>'
            )

    gfiles = set(files)
    report_btn = (
        '<a class="btn violet" style="margin-top:16px" '
        'href="results/growth_board/report.html">查看成长策略完整验证研报 →</a>'
        if "results/growth_board/report.html" in gfiles else ""
    )

    return f"""
<div class="block" id="growth">
  <div class="sec-head">
    <div><div class="sec-eyebrow" style="color:var(--violet)">03 · 独立策略</div>
    <h2>成长板块策略 · 每日候选 Top5</h2></div>
    <div class="tags"><span class="tag solid v">V1.1</span><span class="tag violet">创业板 + 中小板</span>
    <span class="tag">Walk-Forward 权重</span><span class="tag">MA20 板块择时</span>
    <span class="tag">PIT 财务过滤：已评估 · 默认未启用</span></div>
  </div>
  <div class="panel growth">
    {notice}
    <p class="note" style="margin-top:0">独立运行在创业板（300/301/302）+ 中小板（002/003）成长池（{fmt_int((gsummary.get('universe') or {}).get('codes'))} 只）：
    沿用同一套 8 因子打分，权重在成长池内按 Walk-Forward 滚动 ICIR 逐期确定；综合分 Top5 等权、10 日调仓；
    并以成长板块等权指数收盘 &gt; 其 MA20 作为板块择时（跌破则空仓）。
    按财报公告日 point-in-time 生效的财务质量硬过滤（ROE / 非亏损）已评估但默认未启用：成长池对照中启用后会明显削弱样本内外表现。</p>
    <div class="kpis k4" style="margin-top:16px">{cards}</div>
    {chart_html}
    <div class="table-wrap cards" style="margin-top:18px"><table class="grid">
      <thead>{PICK_TH}</thead><tbody>{prediction_rows(rows, "本期条件候选为空")}</tbody>
    </table></div>
    <div class="mix">{board_bar(mix)}
      <p class="fineprint" style="margin-top:10px">本期候选板块分布；历史累计入选板块（2013 起）：{hist_txt}。
      条件候选按综合得分降序，择时未通过时仅为观察名单。</p>
    </div>
    <h3 class="sub-h">成长策略绩效对比（2013-01 ~ 至今）</h3>
    <div class="table-wrap cards">{perf_table(perf, seg, [GROWTH_BENCH_LABEL, "成长策略-纯因子Top5", "成长策略-因子+趋势基底", "成长策略-因子+贴近前高", GROWTH_NO_TIMING_LABEL, GROWTH_FINAL_LABEL], GROWTH_FINAL_LABEL, pill_cls="v")}</div>
    <p class="fineprint">成长板块等权基准 = 同一可交易股票池等权日度再平衡、未扣成本；策略已扣双边成本（买 0.08% / 卖 0.13%）；
    样本内 2013–2023、样本外 2024–2026，参数未针对样本外调参。财务质量硬过滤未启用意味着组合可能持有亏损或低 ROE 的成长股。</p>
    {report_btn}
  </div>
</div>
"""


def render_index(
    files: list[str],
    latest_date: str,
    summary: dict,
    pred: dict,
    growth_pred: dict | None = None,
    growth_summary: dict | None = None,
    nav_rows: list[tuple[str, dict[str, float]]] | None = None,
    growth_nav_rows: list[tuple[str, dict[str, float]]] | None = None,
) -> str:
    growth_pred = growth_pred or {}
    growth_summary = growth_summary or {}
    nav_rows = nav_rows or []
    rows = pred.get("main") or []
    metrics = pred.get("metrics") or {}
    perf = summary.get("performance") or {}
    seg = summary.get("segments") or {}
    ex = summary.get("excess") or {}
    timing = summary.get("timing") or {}
    weighting = summary.get("weighting") or {}
    finf = summary.get("financial_filter") or {}
    main_perf = perf.get(MAIN_LABEL) or {}
    main_oos = seg.get(f"{MAIN_LABEL}|OOS_2024_2026") or {}
    main_is = seg.get(f"{MAIN_LABEL}|IS_2013_2023") or {}
    bench_oos = seg.get(f"{BENCH_LABEL}|OOS_2024_2026") or {}
    timing_ok = pred.get("timing_ok")
    if timing_ok is None:
        timing_ok = timing.get("last_ok", True)
    timing_ok = bool(timing_ok)
    timing_note = pred.get("timing_note") or (
        "风控择时通过" if timing_ok else "风控择时未通过，本期不新开仓（空仓观察）"
    )
    tw = timing.get("window") or 20
    thr = timing.get("threshold", -0.10)
    trig = timing.get("last_trigger")
    if trig is None:
        trig = (pred.get("timing") or {}).get("last_trigger")
    trig_txt = pct(trig) if trig is not None else "—"
    skipped = timing.get("skipped_rebal", 0)
    exposure = timing.get("rebal_exposure")
    wf_window = weighting.get("window", 36)
    wf_min = weighting.get("min_periods", 24)
    wf_cap = weighting.get("max_weight", 0.25)

    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M CST")
    generated_at = pred.get("generated_at") or now
    date_label = latest_date or pred.get("date", "") or "—"

    # ---- 顶部导航
    topbar = (
        '<div class="topbar"><div class="topbar-in">'
        '<a class="brand" href="#top"><span class="logo">Q</span>A股量化选股 · 每日预测</a>'
        '<nav class="topnav">'
        '<a href="#overview">本期概览</a><a href="#main-picks">主策略清单</a>'
        '<a href="#performance">净值与绩效</a><a href="#growth">成长策略</a><a href="#files">数据下载</a>'
        '</nav><span class="grow"></span>'
        '<div class="top-actions">'
        '<a class="btn primary sm" href="results/trend_breakout_v2/report.html">主策略研报</a>'
        '</div></div></div>'
    )

    # ---- 主视觉
    if timing_ok:
        main_hstat = (
            f'<div class="hstat"><div class="ico">✓</div><div>'
            f'<div class="t">主策略风控择时 · 急跌熔断</div>'
            f'<div class="v">通过 · 本期按信号开仓</div>'
            f'<div class="n">全A等权近 {tw} 日 {trig_txt} ≥ 阈值 {pct(thr, 0)}</div></div>'
            f'<span class="pill">通过</span></div>'
        )
    else:
        main_hstat = (
            f'<div class="hstat warn"><div class="ico">!</div><div>'
            f'<div class="t">主策略风控择时 · 急跌熔断</div>'
            f'<div class="v">未通过 · 本期空仓观察</div>'
            f'<div class="n">全A等权近 {tw} 日 {trig_txt} &lt; 阈值 {pct(thr, 0)}，清单为条件候选</div></div>'
            f'<span class="pill">未通过</span></div>'
        )
    growth_hstat = ""
    if growth_pred or growth_summary:
        g_ok, g_brief = growth_timing_brief(growth_pred, growth_summary)
        if g_ok:
            growth_hstat = (
                f'<div class="hstat"><div class="ico">✓</div><div>'
                f'<div class="t">成长策略板块择时 · MA20</div>'
                f'<div class="v">通过 · 本期正常开仓</div>'
                f'<div class="n">{g_brief}</div></div>'
                f'<span class="pill">通过</span></div>'
            )
        else:
            growth_hstat = (
                f'<div class="hstat warn"><div class="ico">!</div><div>'
                f'<div class="t">成长策略板块择时 · MA20</div>'
                f'<div class="v">未通过 · 本期空仓观察</div>'
                f'<div class="n">{g_brief}</div></div>'
                f'<span class="pill">未通过</span></div>'
            )

    hero_actions = []
    if "results/trend_breakout_v2/report.html" in files:
        hero_actions.append(
            '<a class="btn light" href="results/trend_breakout_v2/report.html">主策略完整验证研报 →</a>'
        )
    if "results/growth_board/report.html" in files:
        hero_actions.append(
            '<a class="btn outline-light" href="results/growth_board/report.html">成长策略验证研报</a>'
        )
    if "results/predictions.json" in files:
        hero_actions.append(
            '<a class="btn outline-light" href="results/predictions.json">预测数据 JSON</a>'
        )

    hero = f"""
<div class="hero" id="top"><div class="hero-in">
  <div class="hero-grid">
    <div class="hero-main">
      <span class="eyebrow"><i class="dot"></i>DAILY QUANT SIGNAL · 每日自动更新</span>
      <h1>A股量化选股 · 每日预测</h1>
      <p class="lead">双策略独立运行：<b>主策略 V3.2</b>（全市场 · 8 因子 / 6 维 · Walk-Forward 滚动权重 · Top10 等权 · 财报公告日 PIT 财务硬过滤）
      与 <b>成长策略 V1.1</b>（创业板 + 中小板 · Top5 · 板块 MA20 择时）。每日收盘后由 GitHub Actions 自动拉取行情与财报、重算并发布。</p>
      <div class="hero-meta">
        <span><i></i>数据截止 {esc(date_label)} 收盘</span>
        <span><i></i>页面生成 {esc(generated_at)}</span>
        <span><i></i>云端自动重算与发布</span>
      </div>
      <div class="hero-actions">{" ".join(hero_actions)}</div>
    </div>
    <div class="hero-side">{main_hstat}{growth_hstat}</div>
  </div>
</div></div>
"""

    # ---- 概览 KPI
    overview_cards = "".join([
        kpi("主策略 · 本期预测", f"{len(rows)} 只", "Top10 等权 · 10 日调仓"),
        kpi("全样本年化（2013–2026）", pct(main_perf.get("annual_return") or metrics.get("annual_return")),
            f'夏普 <b>{num(main_perf.get("sharpe") or metrics.get("sharpe"))}</b> · 最大回撤 '
            f'<b>{pct(main_perf.get("max_drawdown") or metrics.get("max_drawdown"))}</b>', cls="red"),
        kpi("样本外年化（2024–2026）", pct(main_oos.get("annual_return") or metrics.get("oos_annual_return")),
            f'夏普 <b>{num(main_oos.get("sharpe") or metrics.get("oos_sharpe"))}</b> · 最大回撤 '
            f'<b>{pct(main_oos.get("max_drawdown") or metrics.get("oos_max_drawdown"))}</b>', cls="red"),
        kpi("相对全A等权 · 年化超额", pct((ex.get("vs_bench_full") or {}).get("annual_excess")),
            f'样本外超额 <b>{pct((ex.get("vs_bench_oos") or {}).get("annual_excess"))}</b> · '
            f'IR <b>{num((ex.get("vs_bench_oos") or {}).get("information_ratio"))}</b>', cls="red"),
        kpi("PIT 财务硬过滤通过率", pct(finf.get("latest_pass_rate"), 1),
            f'{fmt_int(finf.get("latest_quality_pass"))} / {fmt_int(finf.get("latest_base_universe"))}'
            f' · 调仓日均值 <b>{pct(finf.get("rebal_avg_pass_rate"), 1)}</b>'),
        kpi("财报数据覆盖", fmt_int(finf.get("financials_rows")),
            f'{fmt_int(finf.get("financials_codes"))} 只 · 最新报告期 '
            f'<b>{esc(finf.get("financials_last_period") or "—")}</b>'),
    ])

    # ---- 主策略清单
    mix: dict[str, int] = {}
    for r in rows:
        b = str(r.get("board") or "未分类")
        mix[b] = mix.get(b, 0) + 1
    hist_mix = summary.get("board_mix") or {}
    hist_txt = " / ".join(
        f"{esc(k)} {float((v or {}).get('share', 0)) * 100:.1f}%" for k, v in hist_mix.items()
    ) or "—"
    main_notice = ""
    if not timing_ok:
        main_notice = (
            f'<div class="notice bad"><span class="ni">⚠️</span><div><b>主策略风控择时未通过：</b>'
            f'{esc(timing_note)}。本期不新开仓，下方清单为条件候选观察名单。</div></div>'
        )
    wf_rule_txt = (
        f'回看 {wf_window} 期、至少 {wf_min} 期、单因子上限 {pct(wf_cap, 0)}、预热等权'
    )
    picks_section = f"""
<div class="block" id="main-picks">
  <div class="sec-head">
    <div><div class="sec-eyebrow">01 · 本期预测</div><h2>主策略 · 每日精选 Top 10</h2></div>
    <div class="tags"><span class="tag solid">V3.2</span><span class="tag soft">PIT 财务硬过滤</span>
    <span class="tag">Walk-Forward 权重</span><span class="tag">Top10 等权</span><span class="tag">10 日调仓</span></div>
  </div>
  <div class="panel" style="--bar:#d33a2c">
    {main_notice}
    <div class="table-wrap cards"><table class="grid">
      <thead>{PICK_TH}</thead><tbody>{prediction_rows(rows)}</tbody>
    </table></div>
    <div class="mix">{board_bar(mix)}
      <p class="fineprint" style="margin-top:10px">本期板块分布；历史累计入选板块（2013 起）：{hist_txt}。</p>
    </div>
    <p class="note"><b>打分与过滤口径：</b>综合分 = 8 因子 rank-z 加权，权重由 Walk-Forward 滚动 ICIR 逐期确定（{wf_rule_txt}），
    不使用未来数据；并叠加按财报公告日 point-in-time 生效的财务质量硬过滤——仅采用公告日
    <b>notice_date &lt; T</b> 的最新报告期财报，要求归母净利润 &gt; 0、年化 ROE ≥ 0%（ROE 为正）、报告期距 T ≤
    {int(finf.get("max_report_age_days", 540))} 天，否则剔除。选股池覆盖沪深主板 / 中小板（002、003）/ 创业板（300、301）/ 科创板（688、689），仅排除北交所；
    红涨绿跌为 A 股习惯。</p>
  </div>
</div>
"""

    # ---- 绩效与净值曲线
    no_timing_ret = (perf.get(NO_TIMING_LABEL) or {}).get("annual_return")
    perf_section = ""
    if perf:
        lg = ""
        chart = ""
        if nav_rows:
            last = nav_rows[-1][1]
            lg = legend([
                ("主策略 V3.2（最终）", "#d33a2c", False, f'{last.get("main", 0):.2f}'),
                ("无择时对照", "#c47b13", True, f'{last.get("main_no_timing", 0):.2f}'),
                ("全A等权基准", "#8a94a6", True, f'{last.get("bench", 0):.2f}'),
            ])
            main_series = [
                {"key": "bench", "color": "#8a94a6", "width": 1.6, "dash": "5 4"},
                {"key": "main_no_timing", "color": "#c47b13", "width": 1.6, "dash": "4 3"},
                {"key": "main", "color": "#d33a2c", "width": 2.6, "area": True},
            ]
            c_full = nav_chart(nav_rows, main_series, width=1120, height=452, with_dd=True)
            c_compact = nav_chart(nav_rows, main_series, width=460, height=336, with_dd=True, compact=True)
            if c_full:
                chart = f'<div class="chart-duo">{c_full}{c_compact}</div>'
        facts = ""
        if ex:
            full_ex = ex.get("vs_bench_full") or {}
            oos_ex = ex.get("vs_bench_oos") or {}
            facts = (
                '<div class="facts">'
                f'<div class="fact"><div class="fk">全样本年化超额</div><div class="fv">{pct(full_ex.get("annual_excess"))}'
                f'<small>IR {num(full_ex.get("information_ratio"))}</small></div></div>'
                f'<div class="fact"><div class="fk">样本外年化超额</div><div class="fv">{pct(oos_ex.get("annual_excess"))}'
                f'<small>IR {num(oos_ex.get("information_ratio"))}</small></div></div>'
                f'<div class="fact"><div class="fk">调仓日择时通过率</div><div class="fv">{pct(exposure, 1)}'
                f'<small>跳过 {skipped} 个调仓日</small></div></div>'
                f'<div class="fact"><div class="fk">每期换手率</div><div class="fv">{pct(summary.get("main_turnover"), 1)}'
                f'<small>已扣双边成本</small></div></div>'
                '</div>'
            )
        seg_txt = (
            f'样本内（2013–2023）年化 {pct(main_is.get("annual_return"))} / 夏普 {num(main_is.get("sharpe"))}，'
            f'样本外（2024–2026）年化 {pct(main_oos.get("annual_return"))} / 夏普 {num(main_oos.get("sharpe"))}；'
            f'无择时对照全样本年化 {pct(no_timing_ret)}，含择时后 {pct(main_perf.get("annual_return"))}。'
        )
        perf_section = f"""
<div class="block" id="performance">
  <div class="sec-head">
    <div><div class="sec-eyebrow">02 · 回测验证</div><h2>主策略净值与分层绩效</h2></div>
    <div class="tags"><span class="tag">2013-01 ~ {esc(date_label)}</span>
    <span class="tag">样本内 2013–2023</span><span class="tag">样本外 2024–2026</span></div>
  </div>
  <div class="panel">
    <div class="chart-head">
      <div class="chart-title">净值曲线（起点 = 1.0）与回撤 · 日频重算、T+1 开盘成交</div>
      {lg}
    </div>
    {chart}
    {facts}
    <h3 class="sub-h">全样本绩效对比</h3>
    <div class="table-wrap cards">{perf_table(perf, seg, [BENCH_LABEL, "主策略-纯因子Top10", "主策略-因子+趋势基底", "主策略-因子+贴近前高", NO_TIMING_LABEL, MAIN_LABEL], MAIN_LABEL)}</div>
    <p class="fineprint">注：{seg_txt} 年化按 242 交易日；成本买入 0.08%（佣金 0.03% + 滑点 0.05%）、卖出 0.13%
    （佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；基准为全 A 等权日度再平衡（未扣成本）；
    财务硬过滤只作用于选股，不改变基准与因子 IC 口径。</p>
  </div>
</div>
"""
    growth_html = render_growth_section(
        growth_pred, growth_summary, growth_nav_rows or [], files
    )
    files_html = render_files_section(files, pred, growth_pred)

    body = f"""
{topbar}
{hero}
<div class="wrap">
  <div class="block" id="overview">
    <div class="sec-head">
      <div><div class="sec-eyebrow">Overview</div><h2>本期概览</h2></div>
      <div class="tags"><span class="tag">主策略 V3.2</span><span class="tag">成长策略 V1.1</span></div>
    </div>
    <div class="kpis">{overview_cards}</div>
    <p class="note">数据截止 <b>{esc(date_label)}</b> 收盘，行情与估值来自 AKShare 免费公开源，财报公告日来自东方财富
    <code>RPT_LICO_FN_CPD</code>（<code>NOTICE_DATE</code>），统一存入本地 DuckDB 并由云端 GitHub Actions 每日增量更新。
    本页所有股票清单均为量化模型输出，仅作研究记录，<b>不构成投资建议</b>。</p>
  </div>
  {picks_section}
  {perf_section}
  {growth_html}
  <div class="block" id="files">
    <div class="sec-head">
      <div><div class="sec-eyebrow">Downloads</div><h2>研报与数据文件</h2></div>
      <div class="tags"><span class="tag">离线可查看</span><span class="tag">纯静态页面</span></div>
    </div>
    {files_html}
  </div>
  <div class="disclaimer"><b>免责声明</b>：以上股票清单与绩效统计为量化模型基于公开历史数据的输出，仅作研究记录，
  <b>不构成任何投资建议或买卖依据</b>。市场有风险，投资需谨慎；过往表现不预示未来收益，任何投资决策应独立判断，
  必要时咨询持牌专业机构。</div>
  <footer><span>数据源：AKShare 免费公开数据源 · 东方财富财报公告日（NOTICE_DATE）· 存储：DuckDB · 云端全自动重算与发布</span>
  <span>页面生成 {esc(now)}</span></footer>
</div>
"""
    title = f"A股量化选股 · 每日预测结果（{date_label}）"
    doc = (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{esc(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n'
        f'{body}\n</body>\n</html>\n'
    )
    return doc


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

    summary = load_json(results / "trend_breakout_v2" / "summary.json")
    pred = load_json(results / "predictions.json")
    if not pred:
        pred = {
            "date": "",
            "main": load_csv_records(results / "trend_breakout_v2" / "latest_main.csv"),
        }
    growth_pred = load_json(results / "growth_predictions.json")
    growth_summary = load_json(results / "growth_board" / "summary.json")
    if not growth_pred and growth_summary:
        growth_pred = {
            "date": growth_summary.get("latest_date", ""),
            "latest": load_csv_records(results / "growth_board" / "latest_growth.csv"),
            "timing_ok": (growth_summary.get("timing") or {}).get("last_ok", False),
            "metrics": {},
        }
    nav_rows = load_nav(results / "trend_breakout_v2" / "nav_curves.csv")
    growth_nav_rows = load_nav(results / "growth_board" / "nav_curves.csv")
    latest_date = pred.get("date") or summary.get("latest_date") or (
        summary.get("data_range") or ["", ""]
    )[-1] or ""

    index_html = render_index(
        files, latest_date, summary, pred, growth_pred, growth_summary, nav_rows, growth_nav_rows
    )
    (out / "index.html").write_text(index_html, encoding="utf-8")
    # 禁止 Jekyll 处理，确保 results/ 下文件原样发布
    (out / ".nojekyll").write_text("", encoding="utf-8")
    leftover = "__ALERT_BANNER__" in index_html or "__CARDS__" in index_html
    if leftover:
        print("ERROR: 首页仍有未替换占位符", file=sys.stderr)
        return 1
    print(
        f"PAGES_BUILD_OK files={len(files) + 2} bytes={total} latest_date={latest_date or 'unknown'} "
        f"predictions={len(pred.get('main') or [])} growth_predictions={len(growth_pred.get('latest') or [])} "
        f"nav_points={len(nav_rows)} out={out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
