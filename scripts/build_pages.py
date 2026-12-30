"""从 results/ 构建 GitHub Pages 静态站点（纯标准库，无外部依赖、离线可查看）。

用法：
    python3 scripts/build_pages.py
    python3 scripts/build_pages.py --out site

设计概念：账簿晨报 Ledger Brief（证券报纸 × 会计账簿）
- 结论先行：首屏两句话回答「今天能不能开仓」——主策略风控择时 / 成长策略板块择时；
- 像账簿一样可核对：数字右对齐、等宽数字、触发规则与历史通过率紧随其后；
- 四段式信息流：01 今日决策 → 02 主策略 Top10 + 策略档案 → 03 成长策略观察名单 → 04 研报与数据；
- 完整字段（13 列指标 / 分层绩效 / 全部数据文件）收进 <details>，不干扰第一阅读动线；
- 同时展示主策略 V3.2（Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤）与
  成长板块策略 V1.1（创业板 + 中小板 · Top5）；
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

# 下载区文件名 → 友好名称（按 results/ 下相对路径匹配，未命中的文件回退为原文件名）
FILE_LABELS = {
    "trend_breakout_v2/report.html": "主策略 V3.2 完整验证研报",
    "trend_breakout_v2/latest_main.csv": "最新 Top10 清单 CSV",
    "trend_breakout_v2/latest_vcp_pullback.csv": "回踩观察清单 CSV",
    "trend_breakout_v2/nav_curves.csv": "日度净值曲线 CSV",
    "trend_breakout_v2/wf_weights.csv": "Walk-Forward 逐期权重 CSV",
    "trend_breakout_v2/factor_eval_insample.csv": "因子 IC 样本内 CSV",
    "trend_breakout_v2/factor_eval_oos.csv": "因子 IC 样本外 CSV",
    "trend_breakout_v2/sensitivity_insample.csv": "参数敏感性 CSV",
    "trend_breakout_v2/summary.json": "主策略回测汇总 JSON",
    "growth_board/report.html": "成长策略 V1.1 完整验证研报",
    "growth_board/latest_growth.csv": "最新 Top5 候选 CSV",
    "growth_board/nav_curves.csv": "成长策略日度净值曲线 CSV",
    "growth_board/wf_weights.csv": "成长策略逐期权重 CSV",
    "growth_board/factor_eval_insample.csv": "成长策略因子 IC 样本内 CSV",
    "growth_board/factor_eval_oos.csv": "成长策略因子 IC 样本外 CSV",
    "growth_board/sensitivity_insample.csv": "成长策略参数敏感性 CSV",
    "growth_board/summary.json": "成长策略回测汇总 JSON",
    "predictions.json": "主策略预测 JSON",
    "growth_predictions.json": "成长策略预测 JSON",
    "s3_antiresonance/report.html": "S3 假共振改进验证报告",
    "financial_scenarios/report.html": "PIT 财务场景化对照报告",
    "s3_style_neutral/report.html": "S3 去风格成分报告",
    "s3_oos_style_neutral/report.html": "S3 组合层中性化报告",
    "wf_monitor/report.html": "Walk-Forward 三参数滚动样本外监控",
    "wf_monitor_longterm/report.html": "Walk-Forward 三参数更长期滚动监控",
    "interaction_check/report.html": "三规则交互检验（财务过滤 × 择时 × 板块中位数）",
    "p1_orth_cap/report.html": "P1 共线正交化 × 维度上限双层验证实验",
    "p1_orth_cap/params.json": "P1 实验参数与预锁定通过标准 JSON",
    "p1_orth_cap/decision.json": "P1 双层验证门控判定与未通过原因 JSON",
    "p1_orth_cap/metrics.csv": "P1 各实验组分层绩效指标 CSV",
    "p1_orth_cap/diagnostics.csv": "P1 稳定性与结构诊断 CSV",
    "interaction_check/interaction_tests_main.csv": "交互效应 NW t 检验（主策略）",
    "interaction_check/interaction_tests_growth.csv": "交互效应 NW t 检验（成长策略）",
    "interaction_check/daily_main.csv": "交互组合日收益（主策略）",
    "interaction_check/daily_growth.csv": "交互组合日收益（成长策略）",
}
WEEKDAYS_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _minus(text: str) -> str:
    return text.replace("-", "−")


def pct(x, digits: int = 2) -> str:
    try:
        return _minus(f"{float(x) * 100:.{digits}f}%")
    except (TypeError, ValueError):
        return "—"


def pct_unsigned(x, digits: int = 2) -> str:
    """用于总是负向展示的回撤等字段：去掉多余的正号。"""
    try:
        return _minus(f"{float(x) * 100:.{digits}f}%")
    except (TypeError, ValueError):
        return "—"


def spct(x, digits: int = 1) -> str:
    """带正负号的百分比，负号使用排版减号。"""
    try:
        v = float(x) * 100
        return _minus(f"{v:+.{digits}f}%")
    except (TypeError, ValueError):
        return "—"


def num(x, digits: int = 2) -> str:
    try:
        return _minus(f"{float(x):.{digits}f}")
    except (TypeError, ValueError):
        return "—"


def fmt_int(x) -> str:
    try:
        return f"{float(x):,.0f}"
    except (TypeError, ValueError):
        return "—"


def updown_cls(x) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return ""
    return "up" if v > 0 else ("down" if v < 0 else "")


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
    """读取日度净值曲线 CSV → [(date, {bench/main_no_timing/main/timing_ok})]，纯标准库。"""
    out: list[tuple[str, dict[str, float]]] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fp:
            reader = csv.reader(fp)
            header = next(reader, None)
            if not header:
                return out
            idx = {name.strip(): i for i, name in enumerate(header)}
            keys = {k: idx[k] for k in ("bench", "main_no_timing", "main", "timing_ok") if k in idx}
            if "main" not in keys or "bench" not in keys:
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
# 排版小工具
# ---------------------------------------------------------------------------

def cn_date(date_str: str) -> str:
    """2026-12-23 → 2026年12月23日 · 星期三。"""
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        return f"{d.year}年{d.month}月{d.day}日 · {WEEKDAYS_CN[d.weekday()]}"
    except (TypeError, ValueError):
        return str(date_str or "—")


def thr_text(thr) -> str:
    """阈值的百分比写法：-0.10 → −10%。"""
    try:
        v = float(thr) * 100
        return _minus(f"{v:.0f}%")
    except (TypeError, ValueError):
        return "—"


def board_badge(board: str) -> str:
    board = board or "—"
    return f'<span class="board">{esc(board)}</span>'


def resonance_markup(res: str) -> str:
    raw = str(res or "").replace("🔥", "").replace("✅", "").replace("🟡", "").strip()
    if not raw:
        return '<span class="muted">—</span>'
    if "三维" in raw:
        bars, n = 3, "res--3"
    elif "双维" in raw:
        bars, n = 2, "res--2"
    else:
        bars, n = 1, "res--1"
    icons = "".join("<i></i>" for _ in range(3))
    return f'<span class="res {n}" aria-label="{esc(raw)}">{icons}<span>{esc(raw)}</span></span>'


def score_cell(score, max_score) -> str:
    try:
        sc = float(score or 0)
    except (TypeError, ValueError):
        sc = 0.0
    try:
        mx = float(max_score or 0) or 1.0
    except (TypeError, ValueError):
        mx = 1.0
    width = max(8.0, min(100.0, sc / mx * 100)) if sc > 0 else 0.0
    return (
        f'<td class="c-score"><span class="score-wrap"><span class="score-val">{sc:.3f}</span>'
        f'<span class="meter" aria-hidden="true"><i style="width:{width:.0f}%"></i></span></span></td>'
    )


def max_score(rows: list[dict]) -> float:
    out = 0.0
    for r in rows:
        try:
            out = max(out, float(r.get("score") or 0))
        except (TypeError, ValueError):
            pass
    return out or 1.0


def main_ledger_rows(rows: list[dict]) -> str:
    """主策略账簿表：9 列核心指标（完整 13 列收进 details）。"""
    if not rows:
        return '<tr><td colspan="9" class="empty">暂无预测结果</td></tr>'
    mx = max_score(rows)
    out = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name") or "—")
        board = str(r.get("board") or "—")
        dist = r.get("dist_to_60d_high")
        r20 = r.get("ret_20")
        out.append(
            "<tr>"
            f'<td class="c-rank">{i:02d}</td>'
            f'<td class="c-stock"><b class="name">{name}</b><span class="code">{esc(code)}</span></td>'
            f'<td class="c-board">{board_badge(board)}</td>'
            f"{score_cell(r.get('score'), mx)}"
            f'<td class="c-res">{resonance_markup(str(r.get("resonance") or ""))}</td>'
            f'<td class="c-metric {updown_cls(dist)}" data-label="距60日高">{spct(dist, 2)}</td>'
            f'<td class="c-metric {updown_cls(r20)}" data-label="20日">{spct(r20, 2)}</td>'
            f'<td class="c-metric" data-label="量比">{num(r.get("vol_ratio"), 2)}</td>'
            f'<td class="c-metric" data-label="市值(亿)">{fmt_int(r.get("mcap_yi"))}</td>'
            "</tr>"
        )
    return "\n".join(out)


def growth_ledger_rows(rows: list[dict]) -> str:
    """成长策略账簿表：8 列核心指标。"""
    if not rows:
        return '<tr><td colspan="8" class="empty">本期条件候选为空</td></tr>'
    mx = max_score(rows)
    out = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name") or "—")
        board = str(r.get("board") or "—")
        r20 = r.get("ret_20")
        out.append(
            "<tr>"
            f'<td class="c-rank">{i:02d}</td>'
            f'<td class="c-stock"><b class="name">{name}</b><span class="code">{esc(code)}</span></td>'
            f'<td class="c-board">{board_badge(board)}</td>'
            f"{score_cell(r.get('score'), mx)}"
            f'<td class="c-res">{resonance_markup(str(r.get("resonance") or ""))}</td>'
            f'<td class="c-metric {updown_cls(r20)}" data-label="20日">{spct(r20, 2)}</td>'
            f'<td class="c-metric" data-label="量比">{num(r.get("vol_ratio"), 2)}</td>'
            f'<td class="c-metric" data-label="市值(亿)">{fmt_int(r.get("mcap_yi"))}</td>'
            "</tr>"
        )
    return "\n".join(out)


def full_table(rows: list[dict]) -> str:
    """完整 13 列指标表（details 内，横向滚动查看）。"""
    if not rows:
        return '<p class="note">暂无预测结果</p>'
    ths = [
        ("#", "c-rank"), ("股票", ""), ("板块", ""), ("综合分", "r"), ("共振级别", ""),
        ("收盘价", "r"), ("距60日高点", "r"), ("量比", "r"), ("20日涨幅", "r"),
        ("负偏度", "r"), ("波动收缩", "r"), ("成交额(亿)", "r"), ("市值(亿)", "r"),
    ]
    head = "".join(f'<th class="{cls}" scope="col">{label}</th>' if cls else f'<th scope="col">{label}</th>' for label, cls in ths)
    body = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name") or "—")
        board = str(r.get("board") or "—")
        body.append(
            "<tr>"
            f'<td class="c-rank">{i:02d}</td>'
            f'<td class="c-stock"><b class="name">{name}</b><span class="code">{esc(code)}</span></td>'
            f"<td>{board_badge(board)}</td>"
            f'<td class="r num">{num(r.get("score"), 3)}</td>'
            f'<td>{resonance_markup(str(r.get("resonance") or ""))}</td>'
            f'<td class="r num">{num(r.get("close"), 2)}</td>'
            f'<td class="r num {updown_cls(r.get("dist_to_60d_high"))}">{spct(r.get("dist_to_60d_high"), 1)}</td>'
            f'<td class="r num">{num(r.get("vol_ratio"), 2)}</td>'
            f'<td class="r num {updown_cls(r.get("ret_20"))}">{spct(r.get("ret_20"), 1)}</td>'
            f'<td class="r num">{num(r.get("skew20"), 2)}</td>'
            f'<td class="r num">{num(r.get("vcp_squeeze"), 2)}</td>'
            f'<td class="r num">{num(r.get("amount_yi"), 2)}</td>'
            f'<td class="r num">{fmt_int(r.get("mcap_yi"))}</td>'
            "</tr>"
        )
    return (
        '<div class="tscroll"><table class="datatable">'
        f'<thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
    )


def perf_detail_table(perf: dict, seg: dict, labels: list[str], final_label: str) -> str:
    """分层绩效对比表（全样本 + 样本内外分段）。"""
    body = []
    for label in labels:
        p = perf.get(label)
        if not isinstance(p, dict):
            continue
        a = seg.get(f"{label}|IS_2013_2023") or {}
        b = seg.get(f"{label}|OOS_2024_2026") or {}
        is_final = label == final_label
        mark = ' <span class="final-mark">最终</span>' if is_final else ""
        body.append(
            f'<tr class="{"hl" if is_final else ""}"><td class="l">{esc(label)}{mark}</td>'
            f'<td class="r num {updown_cls(p.get("annual_return"))}">{pct(p.get("annual_return"))}</td>'
            f'<td class="r num">{num(p.get("sharpe"))}</td>'
            f'<td class="r num">{pct_unsigned(p.get("max_drawdown"))}</td>'
            f'<td class="r num">{pct(a.get("annual_return")) if a else "—"}</td>'
            f'<td class="r num {updown_cls(b.get("annual_return"))}">{pct(b.get("annual_return")) if b else "—"}</td>'
            f'<td class="r num">{num(b.get("sharpe"), 2) if b else "—"}</td></tr>'
        )
    if not body:
        return '<p class="note">暂无绩效数据</p>'
    return (
        '<div class="tscroll"><table class="datatable perf">'
        '<thead><tr><th class="l" scope="col">策略层</th><th class="r" scope="col">全样本年化</th>'
        '<th class="r" scope="col">夏普</th><th class="r" scope="col">最大回撤</th>'
        '<th class="r" scope="col">样本内年化</th><th class="r" scope="col">样本外年化</th>'
        '<th class="r" scope="col">样本外夏普</th></tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div>'
    )


def board_line(rows: list[dict], hist_mix: dict, label: str = "本期") -> str:
    """本期板块分布 + 历史累计入选占比，一行式账簿注释。"""
    mix: dict[str, int] = {}
    for r in rows:
        b = str(r.get("board") or "未分类")
        mix[b] = mix.get(b, 0) + 1
    now_txt = " / ".join(f"{esc(k)} {v} 只" for k, v in mix.items()) or "—"
    hist_txt = " / ".join(
        f"{esc(k)} {float((v or {}).get('share', 0)) * 100:.1f}%" for k, v in (hist_mix or {}).items()
    ) or "—"
    return (
        f'<p class="mixline"><b>{esc(label)}板块分布</b> {now_txt}'
        f'<span class="sep">·</span>历史累计入选（2013 起）{hist_txt}</p>'
    )


def sparkline(nav_rows: list[tuple[str, dict[str, float]]], width: int = 360, height: int = 110) -> str:
    """策略档案迷你净值图：主策略（朱砂实线）对比全 A 等权基准（淡墨虚线）。"""
    pts_all = [
        (d, rec) for d, rec in nav_rows
        if d >= "2013-01-01" and rec.get("main") is not None and rec.get("bench") is not None
    ]
    if len(pts_all) < 12:
        return ""
    n = len(pts_all)
    count = min(68, n)
    idxs = sorted({round(i * (n - 1) / (count - 1)) for i in range(count)})
    pts = [pts_all[i] for i in idxs]
    vals = [rec[k] for _, rec in pts for k in ("main", "bench")]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    lo -= span * 0.06
    hi += span * 0.06
    pad = 4.0
    iw, ih = width - pad * 2, height - pad * 2

    def X(i: int) -> float:
        return pad + iw * i / max(len(pts) - 1, 1)

    def Y(v: float) -> float:
        return pad + ih * (1 - (v - lo) / (hi - lo))

    def poly(key: str) -> str:
        return " ".join(f"{X(i):.1f},{Y(rec[key]):.1f}" for i, (_, rec) in enumerate(pts))

    last = pts_all[-1][1]
    aria = (
        f"主策略与全A等权基准净值走势迷你图，起点 1.0，截至 {pts_all[-1][0]}："
        f"主策略 {last['main']:.2f}，基准 {last['bench']:.2f}"
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(aria)}">'
        f'<polyline class="sp-bench" points="{poly("bench")}"/>'
        f'<polyline class="sp-main" points="{poly("main")}"/>'
        "</svg>"
    )


def last_rebalance(nav_rows: list[tuple[str, dict[str, float]]]) -> tuple[str, bool] | None:
    """按 2013 年起每 10 个交易日一次调仓，回推最近调仓日及其择时状态。"""
    dates = [d for d, _ in nav_rows if d >= "2013-01-01"]
    if not dates or not nav_rows:
        return None
    rebs = dates[::10]
    last = nav_rows[-1][0]
    prev = [d for d in rebs if d <= last]
    if not prev:
        return None
    d = prev[-1]
    rec = next((r for dd, r in nav_rows if dd == d), None)
    if rec is None or "timing_ok" not in rec:
        return None
    return d, bool(rec.get("timing_ok"))


def repair_level(nav_rows: list[tuple[str, dict[str, float]]]) -> tuple[float, float] | None:
    """若指数原地不动，下一交易日 MA20 约为多少、需上涨多少才能收回 MA20 上方。"""
    vals = [rec.get("bench") for _, rec in nav_rows if rec.get("bench") is not None]
    if len(vals) < 21:
        return None
    last = vals[-1]
    next_ma = (sum(vals[-19:]) + last) / 20.0
    if last <= 0:
        return None
    return next_ma, next_ma / last - 1.0


# ---------------------------------------------------------------------------
# 样式（账簿晨报设计令牌；WCAG AA 对比度）
# ---------------------------------------------------------------------------

CSS = """
:root{
  --paper:#F3EFE3;
  --paper-2:#FAF7ED;
  --ink:#191813;
  --ink-2:#4B473D;
  --ink-3:#6B6555;
  --rule:#D4CCB8;
  --rule-soft:#E4DDCB;
  --vermilion:#B53227;
  --vermilion-wash:#F2DCD5;
  --pine:#1F6B52;
  --pine-wash:#DCE9E1;
  --ochre:#8A641C;
  --ochre-wash:#EFE4C9;
  --serif:"Source Han Serif SC","Songti SC","STZhongsong","SimSun",Georgia,serif;
  --sans:"PingFang SC","HarmonyOS Sans SC","Microsoft YaHei","Noto Sans SC",sans-serif;
  --num:"Bahnschrift","DIN Alternate","Roboto Condensed","Arial Narrow",sans-serif;
}
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%;scroll-behavior:smooth}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:15px;line-height:1.6;font-feature-settings:"tnum" 1}
a{color:inherit}
button,summary{font:inherit}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.skip{position:absolute;left:12px;top:-60px;background:var(--ink);color:var(--paper);padding:8px 14px;z-index:50;font-size:13px}
.skip:focus{top:12px}
.wrap{width:min(1240px,calc(100% - clamp(32px,6vw,80px)));margin-inline:auto}
.num{font-family:var(--num);font-variant-numeric:tabular-nums;letter-spacing:.01em}
.muted{color:var(--ink-3)}
.up{color:var(--vermilion)}
.down{color:var(--pine)}
:focus-visible{outline:2px solid var(--vermilion);outline-offset:3px}

/* ---------- 刊头 ---------- */
.masthead{position:sticky;top:0;z-index:20;background:var(--paper);border-bottom:1px solid var(--rule)}
.mast-row{display:flex;align-items:center;justify-content:space-between;gap:20px;padding-block:13px}
.brand{display:flex;align-items:center;gap:12px;flex:none;text-decoration:none}
.seal{width:38px;height:38px;border:1.5px solid var(--vermilion);color:var(--vermilion);display:grid;place-items:center;font-family:var(--serif);font-weight:700;font-size:22px;border-radius:2px;line-height:1}
.brand-name{font-family:var(--serif);font-size:20px;font-weight:700;letter-spacing:.14em;display:block;line-height:1.1}
.brand-sub{display:block;font-size:10.5px;letter-spacing:.14em;color:var(--ink-3);margin-top:2px}
.dateline{text-align:center;line-height:1.35}
.dl-cn{font-family:var(--serif);font-size:15px;letter-spacing:.04em}
.dl-note{display:block;font-size:11.5px;color:var(--ink-3);margin-top:2px}
.util{display:flex;gap:20px;font-size:13px;flex:none}
.util a{color:var(--ink-2);text-decoration:none;border-bottom:1px solid transparent;padding-bottom:2px;transition:color .16s ease,border-color .16s ease}
.util a:hover{color:var(--ink);border-color:var(--ink)}

.ticker{border-top:1px solid var(--ink);border-bottom:1px solid var(--ink);background:var(--paper-2)}
.tick-grid{display:flex;align-items:stretch}
.tick-grid>div{display:flex;align-items:baseline;gap:10px;padding:9px 20px;border-left:1px solid var(--rule);white-space:nowrap}
.tick-grid>div:first-child{border-left:0;padding-left:0}
.tk-l{font-size:11.5px;color:var(--ink-3);letter-spacing:.03em}
.tk-v{font-family:var(--num);font-size:16px;font-weight:500;font-variant-numeric:tabular-nums}
.tick-grid .tk-src{margin-left:auto;padding-right:0;font-size:11.5px;color:var(--ink-3);letter-spacing:.02em;white-space:normal;text-align:right}

/* ---------- 版块外壳 ---------- */
section[id]{scroll-margin-top:126px}
.sec{padding-block:clamp(28px,3.6vw,46px)}
.sec + .sec{border-top:1px solid var(--rule)}
.sec-head{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap;border-bottom:1.5px solid var(--ink);padding-bottom:9px;margin-bottom:clamp(18px,2.4vw,28px)}
.sec-kicker{font-family:var(--serif);font-size:clamp(20px,2.2vw,26px);font-weight:700;letter-spacing:.04em;line-height:1.2}
.sec-note{font-size:12.5px;color:var(--ink-3);letter-spacing:.02em}
.sec-note b{font-weight:500;color:var(--ink-2)}

/* ---------- 今日决策 ---------- */
.verdicts{display:grid;grid-template-columns:1.06fr .94fr;gap:0}
.verdict{padding-right:clamp(24px,3.4vw,52px)}
.verdict--wait{border-left:1px solid var(--rule);padding-left:clamp(24px,3.4vw,52px)}
.eyebrow{margin:0 0 10px;font-size:12px;letter-spacing:.06em;color:var(--ink-3)}
.v-line{display:flex;align-items:center;gap:18px;flex-wrap:wrap}
.verdict-title{margin:0;font-family:var(--serif);font-weight:700;font-size:clamp(40px,5vw,62px);line-height:1.08;letter-spacing:.05em}
.verdict--wait .verdict-title{color:var(--ink-2)}
.stamp{flex:none;width:52px;height:52px;display:grid;place-items:center;border:2px solid var(--vermilion);color:var(--vermilion);font-family:var(--serif);font-weight:700;font-size:30px;line-height:1;border-radius:3px;transform:rotate(-4deg);letter-spacing:0}
.stamp--hollow{border:1.5px solid var(--ink-3);color:var(--ink-3);transform:rotate(3deg)}
.v-desc{margin:14px 0 18px;font-size:15.5px;max-width:47ch;color:var(--ink-2)}
.v-desc b{font-weight:500;color:var(--ink)}
.v-facts{list-style:none;margin:0 0 18px;padding:11px 0 0;border-top:1px solid var(--rule);display:grid;grid-template-columns:repeat(3,auto);justify-content:start;gap:8px 28px}
.v-facts li{margin:0}
.v-facts span{display:block;font-size:11.5px;color:var(--ink-3);letter-spacing:.03em}
.v-facts b{font-weight:500;font-size:13.5px;white-space:nowrap}
.textlink{display:inline-flex;align-items:center;gap:6px;font-size:13.5px;font-weight:500;text-decoration:none;border-bottom:1px solid var(--ink);padding-bottom:3px;min-height:34px}
.textlink span{font-family:var(--num);transition:transform .16s ease}
.textlink:hover span{transform:translateY(2px)}

/* ---------- 主策略 ---------- */
.main-grid{display:grid;grid-template-columns:minmax(0,1fr) 292px;gap:clamp(24px,3.4vw,48px);align-items:start}
.table-block{min-width:0}
.ledger{width:100%;border-collapse:collapse;font-size:13.5px}
.ledger th{font-size:11.5px;font-weight:500;color:var(--ink-3);letter-spacing:.05em;text-align:left;padding:0 7px 8px;border-bottom:1px solid var(--ink);white-space:nowrap}
.ledger td{padding:12px 7px;border-bottom:1px solid var(--rule-soft);vertical-align:middle;white-space:nowrap}
.ledger th:first-child,.ledger td:first-child{padding-left:0}
.ledger th:last-child,.ledger td:last-child{padding-right:0}
.ledger .r{text-align:right}
.ledger tbody tr{transition:background .14s ease}
.ledger tbody tr:hover{background:var(--paper-2)}
.ledger td.empty{text-align:center;color:var(--ink-3);padding:26px 8px}
.c-rank{font-family:var(--num);color:var(--ink-3);font-size:12.5px;width:2.4em}
.c-stock .name{display:block;font-family:var(--serif);font-weight:700;font-size:16px;letter-spacing:.03em;line-height:1.3}
.c-stock .code{display:block;font-family:var(--num);font-size:11.5px;color:var(--ink-3);letter-spacing:.07em;margin-top:1px}
.board{display:inline-block;font-size:11.5px;line-height:1.5;padding:1px 6px;border:1px solid var(--rule);color:var(--ink-2);border-radius:2px;letter-spacing:.02em}
.c-score{text-align:right}
.score-wrap{display:inline-flex;align-items:center;gap:6px;justify-content:flex-end}
.score-val{font-family:var(--num);font-size:14.5px;font-weight:500;font-variant-numeric:tabular-nums}
.meter{display:inline-block;width:34px;height:3px;background:var(--rule-soft);overflow:hidden;flex:none}
.meter i{display:block;height:100%;background:var(--ink)}
.c-res{text-align:left;padding-left:14px!important}
.res{display:inline-flex;align-items:center;gap:2.5px;font-size:11.5px;color:var(--ink-2);letter-spacing:.02em}
.res i{width:4px;height:9px;background:var(--ink);display:inline-block}
.res span{margin-left:4px}
.res--2 i:nth-child(3){background:var(--rule)}
.res--1 i:nth-child(2),.res--1 i:nth-child(3){background:var(--rule)}
.c-metric{text-align:right;font-family:var(--num);font-variant-numeric:tabular-nums;font-size:13.5px}
.c-metric.down,.c-metric.up{font-weight:500}

/* 策略档案 */
.rail{border-top:1.5px solid var(--ink);padding-top:14px;min-width:0}
.rail-head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;margin-bottom:10px}
.rail-head h3{margin:0;font-family:var(--serif);font-size:21px;font-weight:700;letter-spacing:.03em;line-height:1.25}
.rail-head .eyebrow{margin-bottom:4px}
.tag{display:inline-block;font-size:11px;line-height:1.5;padding:2px 7px;border:1px solid var(--ink);border-radius:2px;letter-spacing:.04em;white-space:nowrap}
.tag--warn{border-color:var(--ochre);color:var(--ochre);background:var(--ochre-wash)}
.tag--ok{border-color:var(--pine);color:var(--pine);background:var(--pine-wash)}
.kpi2{display:grid;grid-template-columns:1fr 1fr;border-top:1px solid var(--rule-soft);margin-top:4px}
.kpi{padding:11px 0;border-bottom:1px solid var(--rule-soft);min-width:0}
.kpi:nth-child(odd){border-right:1px solid var(--rule-soft);padding-right:12px}
.kpi:nth-child(even){padding-left:14px}
.k-l{display:block;font-size:11.5px;color:var(--ink-3);letter-spacing:.03em}
.k-v{display:block;font-family:var(--num);font-weight:500;font-size:clamp(23px,2.2vw,29px);line-height:1.15;margin:3px 0 1px;font-variant-numeric:tabular-nums}
.k-v small{font-size:.55em;font-weight:400;margin-left:1px}
.k-s{display:block;font-size:11px;color:var(--ink-3)}
.spark{margin:16px 0 4px}
.spark figcaption{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;color:var(--ink-3);margin-bottom:6px;flex-wrap:wrap}
.spark svg{display:block;width:100%;height:auto}
.sp-main{fill:none;stroke:var(--vermilion);stroke-width:1.9;stroke-linejoin:round;stroke-linecap:round}
.sp-bench{fill:none;stroke:var(--ink-3);stroke-width:1.2;stroke-dasharray:4 3;stroke-linejoin:round}
.sp-leg{display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
.sp-leg i{display:inline-block;width:12px;height:0;border-top:2px solid var(--vermilion);margin-left:6px}
.sp-leg i.lb{border-top:1.5px dashed var(--ink-3)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:0 16px;margin:8px 0 0}
.facts div{padding:7px 0;border-bottom:1px solid var(--rule-soft)}
.facts dt{font-size:11.5px;color:var(--ink-3)}
.facts dd{margin:1px 0 0;font-family:var(--num);font-size:14px;font-variant-numeric:tabular-nums}
.pit{margin-top:16px;background:var(--paper-2);border-left:2px solid var(--vermilion);padding:11px 14px}
.pit-k{font-size:11.5px;letter-spacing:.07em;color:var(--vermilion)}
.pit p{margin:5px 0 0;font-size:12.5px;line-height:1.55;color:var(--ink-2)}
.pit-stats{display:flex;gap:14px;flex-wrap:wrap;margin-top:8px;font-size:11.5px;color:var(--ink-3)}
.pit-stats b{font-family:var(--num);font-weight:500;font-size:14px;color:var(--ink);margin-left:3px}
.pit .fine{margin-top:7px;font-size:11px;color:var(--ink-3)}
.mixline{margin:12px 0 0;font-size:11.5px;color:var(--ink-3);line-height:1.7}
.mixline b{font-weight:500;color:var(--ink-2)}
.mixline .sep{margin:0 8px;color:var(--rule)}
.fold{margin-top:14px;border-top:1px solid var(--rule-soft)}
.fold summary{cursor:pointer;padding:11px 0 9px;font-size:12.5px;color:var(--ink-2);letter-spacing:.03em;list-style:none;display:flex;align-items:center;gap:7px}
.fold summary::-webkit-details-marker{display:none}
.fold summary::before{content:"+";font-family:var(--num);color:var(--vermilion);width:10px;font-size:15px;line-height:1}
.fold[open] summary::before{content:"−"}
.fold summary:hover{color:var(--ink)}
.fold-body{padding:2px 0 10px}
.tscroll{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}
.datatable{width:100%;border-collapse:collapse;font-size:12.5px}
.datatable th{font-size:11px;font-weight:500;color:var(--ink-3);letter-spacing:.04em;text-align:left;padding:8px 8px;border-bottom:1px solid var(--ink);white-space:nowrap}
.datatable td{padding:8px 8px;border-bottom:1px solid var(--rule-soft);white-space:nowrap;vertical-align:middle;color:var(--ink-2)}
.datatable th.r,.datatable td.r{text-align:right}
.datatable th.l,.datatable td.l{text-align:left}
.datatable th.c-rank,.datatable td.c-rank{padding-left:0;width:2.4em}
.datatable td.c-stock .name{font-size:13.5px}
.datatable tbody tr.hl td{background:var(--vermilion-wash);color:var(--ink);font-weight:500}
.datatable tbody tr:last-child td{border-bottom-color:var(--rule)}
.final-mark{display:inline-block;margin-left:5px;font-size:10.5px;font-weight:500;padding:1px 5px;border-radius:2px;background:var(--vermilion);color:var(--paper);vertical-align:1px;letter-spacing:.03em}
.note{margin:10px 0 0;font-size:12.5px;color:var(--ink-3);line-height:1.7}
.note b{color:var(--ink-2);font-weight:500}
.fineprint{margin:9px 0 0;font-size:11.5px;color:var(--ink-3);line-height:1.7}

/* ---------- 成长策略 ---------- */
.growth{background:var(--paper-2);border-top:1px solid var(--rule)!important;border-bottom:1px solid var(--rule)}
.growth .sec-head{border-bottom-color:var(--ink-2)}
.g-banner{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap;border:1px solid var(--rule);background:var(--paper);padding:13px 16px;margin-bottom:22px}
.g-banner p{margin:6px 0 0;font-size:13.5px;color:var(--ink-2);max-width:78ch}
.g-banner p b{font-weight:500;color:var(--ink)}
.g-banner .tag{margin-top:2px}
.g-banner .g-margin{font-size:11.5px;color:var(--ink-3);white-space:nowrap;align-self:center}
.g-banner .g-margin b{display:block;font-family:var(--num);font-size:14px;color:var(--ink-2);font-weight:500;margin-top:2px}
.growth-grid{display:grid;grid-template-columns:minmax(0,1fr) 292px;gap:clamp(24px,3.4vw,48px);align-items:start}
.g-rail{border-top:1.5px solid var(--ink-2);padding-top:13px;min-width:0}
.g-rail .kpi2{grid-template-columns:1fr 1fr}
.g-rail .facts{margin-top:2px}
.growth .ledger th{border-bottom-color:var(--ink-2)}
.growth .ledger tbody tr:last-child td{border-bottom-color:var(--rule)}
.growth .datatable th{border-bottom-color:var(--ink-2)}

/* ---------- 研报与数据 ---------- */
.ledger-links{border-top:1.5px solid var(--ink)}
.ll{display:grid;grid-template-columns:46px minmax(0,1fr) auto;align-items:baseline;gap:16px;padding:16px 0;border-bottom:1px solid var(--rule);text-decoration:none;transition:background .16s ease,padding-inline .16s ease}
.ll:hover{background:var(--paper-2);padding-inline:10px}
.ll-num{font-family:var(--num);font-size:13px;color:var(--ink-3);letter-spacing:.06em}
.ll-body b{display:block;font-family:var(--serif);font-size:18px;font-weight:700;letter-spacing:.03em;line-height:1.35}
.ll-body small{display:block;font-size:12.5px;color:var(--ink-3);margin-top:2px}
.ll-go{font-size:12.5px;color:var(--ink-2);white-space:nowrap}
.ll:hover .ll-go{color:var(--ink)}
.morefiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:0 22px;padding-bottom:6px}
.morefiles a{display:flex;justify-content:space-between;align-items:baseline;gap:10px;padding:7px 0;border-bottom:1px solid var(--rule-soft);font-size:12.5px;color:var(--ink-2);text-decoration:none}
.morefiles a:hover{color:var(--ink)}
.morefiles a span{font-family:var(--num);font-size:10.5px;color:var(--ink-3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

/* ---------- 页脚 ---------- */
.foot{border-top:1px solid var(--rule);padding:22px 0 40px}
.foot-row{display:flex;justify-content:space-between;gap:14px 32px;flex-wrap:wrap;font-size:11.5px;color:var(--ink-3);line-height:1.7}
.foot-row p{margin:0;max-width:80ch}
.foot-mark{font-family:var(--serif);letter-spacing:.14em;color:var(--ink-2)}

/* ---------- 自适应 ---------- */
@media (max-width:1040px){
  .main-grid,.growth-grid{grid-template-columns:1fr}
  .rail,.g-rail{margin-top:6px}
  .rail .kpi2{grid-template-columns:repeat(4,1fr)}
  .rail .kpi:nth-child(odd){border-right:0;padding-right:0}
  .rail .kpi:nth-child(even){padding-left:0}
  .rail .kpi{padding:12px 12px 12px 0;border-right:1px solid var(--rule-soft)}
  .rail .kpi:nth-child(4n){border-right:0}
}
@media (max-width:900px){
  .util{display:none}
  .mast-row{flex-wrap:wrap;gap:8px 16px}
  .dateline{text-align:left;order:3;width:100%;display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
  .dl-note{margin-top:0}
  .tick-grid{flex-wrap:wrap}
  .tick-grid .tk-src{margin-left:0;width:100%;padding:0 0 9px;border-left:0;text-align:left}
  .tick-grid>div{padding:8px 16px 8px 0;margin-right:16px;border-left:0;border-right:1px solid var(--rule)}
  .tick-grid>div:nth-child(4){border-right:0}
  .tick-grid>div:first-child{padding-left:0}
  .verdicts{grid-template-columns:1fr}
  .verdict{padding-right:0}
  .verdict--wait{border-left:0;border-top:1px solid var(--rule);margin-top:24px;padding:24px 0 0}
}
@media (max-width:720px){
  body{font-size:14.5px}
  .wrap{width:calc(100% - 32px)}
  section[id]{scroll-margin-top:150px}
  .sec{padding-block:26px}
  .v-facts{grid-template-columns:1fr 1fr;gap:8px 18px}
  .verdict-title{font-size:clamp(38px,11vw,50px)}
  .stamp{width:44px;height:44px;font-size:26px}
  .rail .kpi2{grid-template-columns:1fr 1fr}
  .rail .kpi{border-right:0!important;padding:11px 0!important}
  .rail .kpi:nth-child(odd){border-right:1px solid var(--rule-soft)!important;padding-right:12px!important}
  .rail .kpi:nth-child(even){padding-left:14px!important}
  .g-banner{padding:12px 14px}

  /* 选股表 → 卡片 */
  .ledger{display:block;font-size:13.5px}
  .ledger thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
  .ledger tbody{display:block}
  .ledger tbody tr{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:8px 6px;padding:15px 0 13px;border-bottom:1px solid var(--rule)}
  .ledger tbody td{display:block;padding:0;border:0;white-space:normal;text-align:left;min-width:0}
  .ledger td.c-rank{grid-column:1/2;grid-row:1;align-self:center;font-size:12px}
  .ledger td.c-stock{grid-column:2/10;grid-row:1;min-width:0}
  .ledger td.c-stock .name{font-size:17px}
  .ledger td.c-score{grid-column:10/13;grid-row:1;justify-self:end;align-self:center;text-align:right}
  .ledger td.c-score::before{content:"综合分";display:block;font-family:var(--sans);font-size:10.5px;color:var(--ink-3);letter-spacing:.04em;margin-bottom:2px}
  .ledger td.c-score .score-wrap{display:flex;flex-direction:column;align-items:flex-end;gap:4px}
  .ledger td.c-score .score-val{font-size:15px}
  .ledger td.c-score .meter{width:56px}
  .ledger td.c-board{grid-column:1/4;grid-row:2;align-self:center}
  .ledger td.c-res{grid-column:4/13;grid-row:2;text-align:right;align-self:center;justify-self:end;padding-left:0!important}
  .ledger td.c-metric{grid-column:span 3;grid-row:3;border-top:1px solid var(--rule-soft);padding-top:8px;text-align:left;font-size:14px}
  .growth .ledger td.c-metric{grid-column:span 4}
  .ledger td.c-metric::before{content:attr(data-label);display:block;font-family:var(--sans);font-size:10.5px;color:var(--ink-3);letter-spacing:.03em;margin-bottom:1px}
  .ledger td.c-metric.down,.ledger td.c-metric.up{font-weight:500}
  .growth .ledger tbody tr:last-child td{border-bottom:0}
  .ledger td.empty{display:block;text-align:center}

  .ll{grid-template-columns:32px minmax(0,1fr);gap:10px}
  .ll-go{grid-column:2;justify-self:start}
  .ll-body b{font-size:17px}
  .foot-row{flex-direction:column}
}
@media (max-width:420px){
  .tick-grid>div{padding-right:12px;margin-right:12px}
  .tk-v{font-size:14px}
  .v-facts{grid-template-columns:1fr}
}
@media (prefers-reduced-motion:reduce){
  html{scroll-behavior:auto}
  *,*::before,*::after{transition-duration:.01ms!important;animation-duration:.01ms!important}
}
@media print{
  .masthead{position:static}
  .util,.skip,.textlink{display:none}
  body{background:#fff}
  .fold{display:none}
}
"""


# ---------------------------------------------------------------------------
# 首页渲染
# ---------------------------------------------------------------------------

def render_reports_section(files: list[str]) -> str:
    file_set = set(files)
    shown: set[str] = set()
    rows: list[str] = []

    def add_row(href: str, title: str, small: str, go: str = "阅读 →") -> None:
        shown.add(href)
        rows.append(
            f'<a class="ll" href="{esc(href)}">'
            f'<span class="ll-num">{len(rows) + 1:02d}</span>'
            f'<span class="ll-body"><b>{esc(title)}</b><small>{small}</small></span>'
            f'<span class="ll-go">{esc(go)}</span></a>'
        )

    if "results/trend_breakout_v2/report.html" in file_set:
        add_row(
            "results/trend_breakout_v2/report.html",
            "主策略 V3.2 回测研报",
            "8 因子 6 维 · Walk-Forward 权重 · PIT 财务过滤 · 条件消融 · 分年度表现",
        )
    if "results/growth_board/report.html" in file_set:
        add_row(
            "results/growth_board/report.html",
            "成长策略 V1.1 回测研报",
            "创业板 + 中小板 · 成长池内 WF 权重（15% 上限）· MA20 板块择时",
        )
    if "results/predictions.json" in file_set:
        add_row(
            "results/predictions.json",
            "预测清单 JSON",
            "predictions.json / growth_predictions.json — 程序直读的最新预测与择时状态",
            "查看 →",
        )
    if "results/trend_breakout_v2/nav_curves.csv" in file_set:
        add_row(
            "results/trend_breakout_v2/nav_curves.csv",
            "净值与分层数据",
            "nav_curves.csv / summary.json — 净值曲线、权重、通过率与全部绩效字段",
            "查看 →",
        )
    if "results/s3_antiresonance/report.html" in file_set:
        add_row(
            "results/s3_antiresonance/report.html",
            "S3 假共振改进验证",
            "TTM 现金含量 · 多期稳定 · 行业内相对分位 · 组合层中性化收敛检验",
        )
    if "results/wf_monitor_longterm/report.html" in file_set:
        add_row(
            "results/wf_monitor_longterm/report.html",
            "WF 三参数更长期滚动监控",
            "2013–2026 · 回看窗口 12–144 期 · 1/3/5 年滚动 · 制度块与在线调参检验",
        )
    if "results/interaction_check/report.html" in file_set:
        add_row(
            "results/interaction_check/report.html",
            "三规则交互检验",
            "财务过滤 × 择时 × 同板块中位数 · 2×2×2 全组合 · 主效应与交互 NW t 检验",
        )
    if "results/p1_orth_cap/report.html" in file_set:
        add_row(
            "results/p1_orth_cap/report.html",
            "P1 正交化与维度上限对照实验",
            "共线正交化 / 二选一 / 6 维上限 30% · 独立 OOS + 稳定性双层验证门控",
        )
    if not rows:
        rows.append('<p class="note">暂无可发布的研报与数据文件。</p>')

    more = []
    for f in files:
        if not f.startswith("results/"):
            continue
        rel = f[len("results/"):]
        href = f
        if href in shown:
            continue
        label = FILE_LABELS.get(rel) or rel.split("/")[-1]
        more.append(f'<a href="{esc(href)}">{esc(label)}<span>{esc(rel.split("/")[-1])}</span></a>')
    more_html = ""
    if more:
        more_html = (
            '<details class="fold" style="margin-top:18px"><summary>'
            f'全部数据文件（{len(more)} 个可下载）</summary>'
            f'<div class="fold-body morefiles">{"".join(more)}</div></details>'
        )

    return (
        '<section id="reports" class="sec" aria-labelledby="reports-title">'
        '<div class="sec-head">'
        '<div class="sec-kicker" id="reports-title">04 / 研报与数据</div>'
        '<div class="sec-note">完整口径、逐层消融与可下载原始文件</div>'
        '</div>'
        f'<div class="ledger-links">{"".join(rows)}</div>'
        f"{more_html}"
        "</section>"
    )


def render_growth_section(
    gpred: dict,
    gsummary: dict,
    gnav: list[tuple[str, dict[str, float]]],
) -> str:
    if not gpred and not gsummary:
        return ""
    gpred = gpred or {}
    gsummary = gsummary or {}
    rows = gpred.get("latest") or []
    perf = gsummary.get("performance") or {}
    seg = gsummary.get("segments") or {}
    ex = gsummary.get("excess") or {}
    timing = gsummary.get("timing") or {}
    weighting = gsummary.get("weighting") or {}
    finf = gsummary.get("financial_filter") or {}
    final = perf.get(GROWTH_FINAL_LABEL) or {}
    bench = perf.get(GROWTH_BENCH_LABEL) or {}
    final_oos = seg.get(f"{GROWTH_FINAL_LABEL}|OOS_2024_2026") or {}
    ex_oos = ex.get("vs_bench_oos") or {}
    timing_ok = gpred.get("timing_ok")
    if timing_ok is None:
        timing_ok = timing.get("last_ok", True)
    timing_ok = bool(timing_ok)
    last_bench = timing.get("last_bench")
    last_ma = timing.get("last_ma")
    dev = None
    if last_bench is not None and last_ma not in (None, 0):
        try:
            dev = float(last_bench) / float(last_ma) - 1.0
        except (TypeError, ValueError):
            dev = None
    wf_cap = float(weighting.get("max_weight", 0.15))
    turnover = gsummary.get("main_turnover")
    exposure = timing.get("rebal_exposure")
    oos_ir = ex_oos.get("information_ratio")
    rep = last_rebalance(gnav)
    repair = repair_level(gnav) if not timing_ok else None

    # 决策横幅
    if timing_ok:
        tag = '<span class="tag tag--ok">本期候选 · 可开仓</span>'
        banner_status = "板块择时通过"
        banner_desc = (
            f'等权指数 <b class="num">{float(last_bench):.4f}</b> 高于 MA20 '
            f'<b class="num">{float(last_ma):.4f}</b>（{spct(dev, 2) if dev is not None else "—"}），'
            f'本期按 Top5 信号正常开仓。'
        )
        kicker = "03 / 成长策略 · 本期候选"
        note = "创业板 + 中小板 · Top 5 · 正常开仓"
        extra = ""
    else:
        tag = '<span class="tag tag--warn">观察名单 · 非持仓</span>'
        banner_status = "板块择时未通过"
        banner_desc = (
            f'等权指数 <b class="num">{float(last_bench):.4f}</b> 低于 MA20 '
            f'<b class="num">{float(last_ma):.4f}</b>（{spct(dev, 2) if dev is not None else "—"}）'
            if last_bench is not None and last_ma is not None
            else esc(gpred.get("timing_note") or "板块择时未通过")
        )
        if rep:
            d, ok = rep
            banner_desc += f"；最近调仓日 {d[5:]} {'当时通过' if ok else '亦未通过'}"
        banner_desc += f"。本期不新开仓，以下 {len(rows)} 只仅作观察。"
        kicker = "03 / 成长策略 · 观察名单"
        note = "创业板 + 中小板 · Top 5 · <b>非持仓</b>"
        extra = ""
    margin_html = ""
    if not timing_ok and repair:
        next_ma, need = repair
        margin_html = (
            f'<div class="g-margin">修复参考位<b>约 {next_ma:.3f}（{spct(need, 1)}）</b></div>'
        )

    # 策略档案 KPI
    def kv(label: str, value: str, sub: str, cls: str = "") -> str:
        return (
            f'<div class="kpi"><span class="k-l">{esc(label)}</span>'
            f'<span class="k-v {cls}">{value}</span><span class="k-s">{sub}</span></div>'
        )

    ann = final.get("annual_return")
    oos_ann = final_oos.get("annual_return")
    kpis = "".join([
        kv("全样本年化", f'{pct(ann, 2).replace("%", "")}<small>%</small>', f'基准 {pct(bench.get("annual_return"))}', updown_cls(ann)),
        kv("夏普", num(final.get("sharpe")), f'基准 {num(bench.get("sharpe"))}'),
        kv("最大回撤", f'{pct_unsigned(final.get("max_drawdown")).replace("%", "")}<small>%</small>', f'基准 {pct_unsigned(bench.get("max_drawdown"))}'),
        kv("样本外年化", f'{pct(oos_ann, 2).replace("%", "")}<small>%</small>', "2024–2026", updown_cls(oos_ann)),
    ])

    facts = (
        '<dl class="facts">'
        f'<div><dt>滚动权重上限</dt><dd>{wf_cap:.0%} / 因子</dd></div>'
        f'<div><dt>换手率</dt><dd>{pct(turnover, 1)}</dd></div>'
        f'<div><dt>择时暴露</dt><dd>{pct(exposure, 1)}</dd></div>'
        f'<div><dt>样本外信息比率 IR</dt><dd>{num(oos_ir)}</dd></div>'
        '</dl>'
    )

    fin_enabled = bool(finf.get("enabled", False))
    if fin_enabled:
        pit_html = (
            '<div class="pit">'
            '<span class="pit-k">PIT 财务质量过滤 · 公告日生效</span>'
            f'<p>{esc(finf.get("rule") or "按公告日 point-in-time 生效的 ROE / 非亏损硬过滤。")}</p>'
            '</div>'
        )
    else:
        pit_html = (
            '<div class="pit" style="border-left-color:var(--ochre)">'
            '<span class="pit-k" style="color:var(--ochre)">PIT 财务质量过滤 · 已评估未启用</span>'
            '<p>成长池对照显示启用后会削弱样本内收益与风险调整表现，故默认关闭，仅保留同口径实现。</p>'
            '</div>'
        )

    hist_mix = gsummary.get("board_mix") or {}
    g_fold = (
        '<details class="fold"><summary>完整 13 项指标</summary>'
        f'<div class="fold-body">{full_table(rows)}</div></details>'
        '<details class="fold"><summary>分层绩效对比（全样本 + 样本内外）</summary>'
        f'<div class="fold-body">{perf_detail_table(perf, seg, [GROWTH_BENCH_LABEL, "成长策略-纯因子Top5", "成长策略-因子+趋势基底", "成长策略-因子+贴近前高", GROWTH_NO_TIMING_LABEL, GROWTH_FINAL_LABEL], GROWTH_FINAL_LABEL)}</div></details>'
        '<p class="fineprint">成长板块等权基准 = 同一可交易股票池等权日度再平衡、未扣成本；策略已扣双边成本（买 0.08% / 卖 0.13%）；'
        '样本内 2013–2023、样本外 2024–2026，参数未针对样本外调参。财务质量硬过滤未启用意味着组合可能持有亏损或低 ROE 的成长股。</p>'
    )

    return f"""
<section id="growth" class="growth sec" aria-labelledby="growth-title">
  <div class="sec-head">
    <div class="sec-kicker" id="growth-title">{kicker}</div>
    <div class="sec-note">{note}</div>
  </div>
  <div class="g-banner">
    <div>
      {tag}
      <p><b>{banner_status}</b>：{banner_desc}</p>
    </div>
    {margin_html}
  </div>
  <div class="growth-grid">
    <div class="table-block">
      <table class="ledger">
        <caption class="sr-only">成长策略 {esc(gpred.get('date') or gsummary.get('latest_date') or '')} 本期条件候选 Top5</caption>
        <thead>
          <tr>
            <th class="c-rank" scope="col">#</th><th scope="col">股票</th><th scope="col">板块</th>
            <th class="r" scope="col">综合分</th><th scope="col">共振</th>
            <th class="r" scope="col">20日</th><th class="r" scope="col">量比</th><th class="r" scope="col">市值(亿)</th>
          </tr>
        </thead>
        <tbody>{growth_ledger_rows(rows)}</tbody>
      </table>
      {board_line(rows, hist_mix)}
      {g_fold}
    </div>
    <aside class="g-rail" aria-labelledby="g-rail-title">
      <div class="rail-head">
        <div>
          <p class="eyebrow">策略档案</p>
          <h3 id="g-rail-title">成长策略 V1.1</h3>
        </div>
        <span class="tag">MA20 择时</span>
      </div>
      <div class="kpi2">{kpis}</div>
      {facts}
      {pit_html}
    </aside>
  </div>
</section>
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
    growth_nav_rows = growth_nav_rows or []
    rows = pred.get("main") or []
    metrics = pred.get("metrics") or {}
    perf = summary.get("performance") or {}
    seg = summary.get("segments") or {}
    ex = summary.get("excess") or {}
    timing = summary.get("timing") or {}
    weighting = summary.get("weighting") or {}
    finf = summary.get("financial_filter") or {}
    main_perf = perf.get(MAIN_LABEL) or {}
    bench_perf = perf.get(BENCH_LABEL) or {}
    main_oos = seg.get(f"{MAIN_LABEL}|OOS_2024_2026") or {}
    main_is = seg.get(f"{MAIN_LABEL}|IS_2013_2023") or {}
    bench_oos = seg.get(f"{BENCH_LABEL}|OOS_2024_2026") or {}
    full_ex = ex.get("vs_bench_full") or {}
    oos_ex = ex.get("vs_bench_oos") or {}

    timing_ok = pred.get("timing_ok")
    if timing_ok is None:
        timing_ok = timing.get("last_ok", True)
    timing_ok = bool(timing_ok)
    timing_note = pred.get("timing_note") or (
        "风控择时通过" if timing_ok else "风控择时未通过，本期不新开仓（空仓观察）"
    )
    tw = int(timing.get("window") or 20)
    thr = timing.get("threshold", -0.10)
    trig = timing.get("last_trigger")
    if trig is None:
        trig = (pred.get("timing") or {}).get("last_trigger")
    skipped = timing.get("skipped_rebal", 0)
    exposure = timing.get("rebal_exposure")
    wf_window = weighting.get("window", 36)
    wf_min = weighting.get("min_periods", 24)
    wf_cap = weighting.get("max_weight", 0.25)
    date_label = latest_date or pred.get("date", "") or "—"
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M CST")

    # 派生主策略指标
    ann = main_perf.get("annual_return", metrics.get("annual_return"))
    sharpe = main_perf.get("sharpe", metrics.get("sharpe"))
    mdd = main_perf.get("max_drawdown", metrics.get("max_drawdown"))
    oos_ann = main_oos.get("annual_return", metrics.get("oos_annual_return"))
    oos_sharpe = main_oos.get("sharpe", metrics.get("oos_sharpe"))
    oos_mdd = main_oos.get("max_drawdown", metrics.get("oos_max_drawdown"))
    bench_ann = bench_perf.get("annual_return", metrics.get("bench_annual_return"))
    bench_sharpe = bench_perf.get("sharpe")
    bench_mdd = bench_perf.get("max_drawdown")
    full_excess = full_ex.get("annual_excess")
    full_ir = full_ex.get("information_ratio")
    turnover = summary.get("main_turnover")
    fin_enabled = bool(finf.get("enabled", False))
    latest_pass = finf.get("latest_pass_rate")
    rebal_pass = finf.get("rebal_avg_pass_rate")
    fin_rows = finf.get("financials_rows")
    fin_codes = finf.get("financials_codes")
    fin_period = finf.get("financials_last_period") or "—"
    fin_age = int(finf.get("max_report_age_days", 540))
    fin_roe = float(finf.get("min_annualized_roe", 0.0))
    fin_roe_txt = "为正（≥0%）" if fin_enabled and fin_roe <= 0 else f"≥ {pct(fin_roe, 0)}"

    # ---- 刊头
    masthead = f"""
<header class="masthead">
  <div class="wrap mast-row">
    <div class="brand">
      <span class="seal" aria-hidden="true">衡</span>
      <div>
        <span class="brand-name">量衡</span>
        <span class="brand-sub">QUANT LEDGER · 多因子选股</span>
      </div>
    </div>
    <div class="dateline">
      <span class="dl-cn">{esc(cn_date(date_label))}</span>
      <span class="dl-note">盘后信号 · 收盘后生成</span>
    </div>
    <nav class="util" aria-label="页内导航">
      <a href="#decision">今日决策</a>
      <a href="#main-strategy">主策略</a>
      <a href="#growth">成长策略</a>
      <a href="#reports">研报与数据</a>
    </nav>
  </div>
  <div class="ticker" aria-label="本期关键数字">
    <div class="wrap tick-grid">
      <div><span class="tk-l">全A等权 · {tw}日</span><span class="tk-v {updown_cls(trig)}">{spct(trig, 2)}</span></div>
      <div><span class="tk-l">主策略 · 年化</span><span class="tk-v">{pct(ann, 2)}</span></div>
      <div><span class="tk-l">样本外 · 年化</span><span class="tk-v">{pct(oos_ann, 2)}</span></div>
      <div><span class="tk-l">PIT 财报通过率</span><span class="tk-v">{pct(latest_pass, 1)}</span></div>
      <span class="tk-src">2013–2026 · 含交易成本 · 历史回测非未来收益</span>
    </div>
  </div>
</header>
"""

    # ---- 01 今日决策
    if timing_ok:
        main_title, main_stamp, main_stamp_cls = "正常开仓", "开", ""
        main_desc = (
            f'全 A 等权指数近 {tw} 日 <b class="num up">{spct(trig, 2)}</b>，位于熔断线 '
            f'<b class="num">{thr_text(thr)}</b> 之上，余量 '
            f'<b class="num">{(float(trig) - float(thr)) * 100:.1f}</b> 个百分点。'
        )
    else:
        main_title, main_stamp, main_stamp_cls = "暂不开仓", "候", " stamp--hollow"
        margin = (float(trig) - float(thr)) * 100 if trig is not None else None
        main_desc = (
            f'全 A 等权指数近 {tw} 日 <b class="num down">{spct(trig, 2)}</b>，低于熔断线 '
            f'<b class="num">{thr_text(thr)}</b>'
            + (f'（{margin:.1f} 个百分点）' if margin is not None else "")
            + '，本期不新开仓，下方清单为条件候选观察名单。'
        )
    main_verdict = f"""
      <article class="verdict" aria-labelledby="v-main-title">
        <p class="eyebrow">主策略风控择时 · 全市场 Top 10 · 每 10 个交易日调仓</p>
        <div class="v-line">
          <h3 id="v-main-title" class="verdict-title">{main_title}</h3>
          <span class="stamp{main_stamp_cls}" aria-label="状态：{'通过' if timing_ok else '未通过'}">{main_stamp}</span>
        </div>
        <p class="v-desc">{main_desc}</p>
        <ul class="v-facts">
          <li><span>触发条件</span><b>{tw} 日涨跌 ≥ {thr_text(thr)}</b></li>
          <li><span>历史择时暴露</span><b class="num">{pct(exposure, 1)}</b></li>
          <li><span>跳过调仓</span><b class="num">{int(skipped)} 期</b></li>
        </ul>
        <a class="textlink" href="#main-strategy">查看本期 Top 10 <span aria-hidden="true">↓</span></a>
      </article>
"""

    growth_verdict = ""
    if growth_pred or growth_summary:
        g_ok = growth_pred.get("timing_ok")
        g_timing = growth_summary.get("timing") or {}
        if g_ok is None:
            g_ok = g_timing.get("last_ok", True)
        g_ok = bool(g_ok)
        gb, gm = g_timing.get("last_bench"), g_timing.get("last_ma")
        g_dev = None
        if gb is not None and gm not in (None, 0):
            try:
                g_dev = float(gb) / float(gm) - 1.0
            except (TypeError, ValueError):
                g_dev = None
        if gb is not None and gm is not None:
            if g_ok:
                g_desc = (
                    f'板块等权指数 <b class="num">{float(gb):.4f}</b> 高于 MA20 '
                    f'<b class="num">{float(gm):.4f}</b>（{spct(g_dev, 2) if g_dev is not None else "—"}），本期正常开仓。'
                )
            else:
                g_desc = (
                    f'板块等权指数 <b class="num">{float(gb):.4f}</b> 低于 MA20 '
                    f'<b class="num">{float(gm):.4f}</b>（{spct(g_dev, 2) if g_dev is not None else "—"}），下方仅为观察名单。'
                )
        else:
            g_desc = esc(growth_pred.get("timing_note") or ("板块择时通过" if g_ok else "板块择时未通过"))
        rep = last_rebalance(growth_nav_rows)
        rep_txt = f"{rep[0][5:]} {'通过' if rep[1] else '未通过'}" if rep else "—"
        g_title, g_stamp = ("正常开仓", "开") if g_ok else ("暂不开仓", "候")
        g_stamp_cls = "" if g_ok else " stamp--hollow"
        growth_verdict = f"""
      <article class="verdict verdict--wait" aria-labelledby="v-growth-title">
        <p class="eyebrow">成长策略 · 创业板 + 中小板 · 每 10 个交易日调仓</p>
        <div class="v-line">
          <h3 id="v-growth-title" class="verdict-title">{g_title}</h3>
          <span class="stamp{g_stamp_cls}" aria-label="状态：{'通过' if g_ok else '未通过'}">{g_stamp}</span>
        </div>
        <p class="v-desc">{g_desc}</p>
        <ul class="v-facts">
          <li><span>触发条件</span><b>指数 &gt; MA20</b></li>
          <li><span>最近调仓日</span><b>{esc(rep_txt)}</b></li>
          <li><span>历史择时暴露</span><b class="num">{pct(g_timing.get('rebal_exposure'), 1)}</b></li>
        </ul>
        <a class="textlink" href="#growth">{'查看本期候选' if g_ok else '查看观察名单'} <span aria-hidden="true">↓</span></a>
      </article>
"""

    decision_section = f"""
  <section id="decision" class="sec" aria-labelledby="decision-title">
    <h2 id="decision-title" class="sr-only">今日决策</h2>
    <div class="sec-head">
      <div class="sec-kicker">01 / 今日决策</div>
      <div class="sec-note">先看能不能开仓，再看买什么</div>
    </div>
    <div class="verdicts">{main_verdict}{growth_verdict}</div>
  </section>
"""

    # ---- 02 主策略
    spark = sparkline(nav_rows)
    bench_oos_ann = bench_oos.get("annual_return")
    kpis = "".join([
        f'<div class="kpi"><span class="k-l">全样本年化</span><span class="k-v {updown_cls(ann)}">{pct(ann, 2).replace("%", "")}<small>%</small></span><span class="k-s">基准 {pct(bench_ann)}</span></div>',
        f'<div class="kpi"><span class="k-l">夏普</span><span class="k-v">{num(sharpe)}</span><span class="k-s">基准 {num(bench_sharpe)}</span></div>',
        f'<div class="kpi"><span class="k-l">最大回撤</span><span class="k-v">{pct_unsigned(mdd).replace("%", "")}<small>%</small></span><span class="k-s">基准 {pct_unsigned(bench_mdd)}</span></div>',
        f'<div class="kpi"><span class="k-l">样本外年化</span><span class="k-v {updown_cls(oos_ann)}">{pct(oos_ann, 2).replace("%", "")}<small>%</small></span><span class="k-s">2024–2026</span></div>',
    ])
    spark_html = ""
    if spark:
        spark_html = (
            '<figure class="spark">'
            '<figcaption><span>净值 · 2013–2026</span>'
            '<span class="sp-leg"><i></i>主策略<i class="lb"></i>全A基准</span></figcaption>'
            f"{spark}</figure>"
        )
    facts = (
        '<dl class="facts">'
        f'<div><dt>年化超额 · 相对基准</dt><dd>{spct(full_excess, 2)}</dd></div>'
        f'<div><dt>信息比率 IR</dt><dd>{num(full_ir)}</dd></div>'
        f'<div><dt>样本外夏普</dt><dd>{num(oos_sharpe)}</dd></div>'
        f'<div><dt>样本外最大回撤</dt><dd>{pct_unsigned(oos_mdd)}</dd></div>'
        f'<div><dt>换手率</dt><dd>{pct(turnover, 1)}</dd></div>'
        f'<div><dt>最新交易日</dt><dd>{esc(date_label)}</dd></div>'
        '</dl>'
    )
    if fin_enabled:
        pit_html = (
            '<div class="pit">'
            '<span class="pit-k">PIT 财务质量过滤 · 公告日生效</span>'
            f'<p>仅使用公告日已生效的最新财报：归母净利润 &gt; 0 且年化 ROE {esc(fin_roe_txt)}，'
            f'报告期距今 ≤ {fin_age} 天。</p>'
            '<div class="pit-stats">'
            f'<span>最新通过<b>{pct(latest_pass, 1)}</b></span>'
            f'<span>调仓日均<b>{pct(rebal_pass, 1)}</b></span>'
            '</div>'
            f'<p class="fine">{fmt_int(fin_rows)} 条财报 · {fmt_int(fin_codes)} 只股票 · 最新报告期 {esc(fin_period)}</p>'
            '</div>'
        )
    else:
        pit_html = (
            '<div class="pit" style="border-left-color:var(--ochre)">'
            '<span class="pit-k" style="color:var(--ochre)">PIT 财务质量过滤 · 未启用</span>'
            '<p>当前回测未启用按公告日生效的财务质量硬过滤。</p>'
            '</div>'
        )

    hist_mix = summary.get("board_mix") or {}
    main_fold = (
        '<details class="fold"><summary>完整 13 项指标（收盘价 / 负偏度 / 波动收缩 / 成交额等）</summary>'
        f'<div class="fold-body">{full_table(rows)}</div></details>'
        '<details class="fold"><summary>分层绩效对比（全样本 + 样本内外）</summary>'
        f'<div class="fold-body">{perf_detail_table(perf, seg, [BENCH_LABEL, "主策略-纯因子Top10", "主策略-因子+趋势基底", "主策略-因子+贴近前高", NO_TIMING_LABEL, MAIN_LABEL], MAIN_LABEL)}</div></details>'
        '<p class="fineprint">年化按 242 交易日；成本买入 0.08%（佣金 0.03% + 滑点 0.05%）、卖出 0.13%'
        '（佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；基准为全 A 等权日度再平衡（未扣成本）；'
        '财务硬过滤只作用于选股，不改变基准与因子 IC 口径。'
        f'综合分 = 8 因子 rank-z 加权，权重由 Walk-Forward 滚动 ICIR 逐期确定（回看 {wf_window} 期、至少 {wf_min} 期、'
        f'单因子上限 {pct(wf_cap, 0)}、预热等权）。</p>'
    )

    picks_section = f"""
  <section id="main-strategy" class="sec" aria-labelledby="main-title">
    <div class="sec-head">
      <div class="sec-kicker" id="main-title">02 / 主策略 · 本期 Top 10</div>
      <div class="sec-note">按综合分由高到低 · 等权持有 · 红涨绿跌</div>
    </div>
    <div class="main-grid">
      <div class="table-block">
        <table class="ledger">
          <caption class="sr-only">主策略 {esc(date_label)} 本期 Top 10 股票清单</caption>
          <thead>
            <tr>
              <th class="c-rank" scope="col">#</th><th scope="col">股票</th><th scope="col">板块</th>
              <th class="r" scope="col" title="8 因子 rank-z 加权（Walk-Forward 滚动 ICIR 权重）">综合分</th>
              <th scope="col">共振</th>
              <th class="r" scope="col" title="收盘价 / 近 60 日最高价 − 1">距60日高</th>
              <th class="r" scope="col" title="近 20 个交易日涨跌幅（策略要求 &lt; 35%，不追高）">20日</th>
              <th class="r" scope="col" title="当日成交量 / 过去 5 日均量">量比</th>
              <th class="r" scope="col">市值(亿)</th>
            </tr>
          </thead>
          <tbody>{main_ledger_rows(rows)}</tbody>
        </table>
        {board_line(rows, hist_mix)}
        {main_fold}
      </div>
      <aside class="rail" aria-labelledby="rail-title">
        <div class="rail-head">
          <div>
            <p class="eyebrow">策略档案</p>
            <h3 id="rail-title">主策略 V3.2</h3>
          </div>
          <span class="tag">{'WF + PIT' if fin_enabled else 'WF'}</span>
        </div>
        <div class="kpi2">{kpis}</div>
        {spark_html}
        {facts}
        {pit_html}
      </aside>
    </div>
  </section>
"""

    growth_html = render_growth_section(growth_pred, growth_summary, growth_nav_rows)
    reports_html = render_reports_section(files)

    body = f"""{masthead}
<main id="main-content" class="wrap">
{decision_section}
{picks_section}
{growth_html}
{reports_html}
</main>
<footer class="foot">
  <div class="wrap foot-row">
    <p>历史回测不代表未来收益。以上清单为规则化多因子模型输出，仅作研究记录，不构成任何投资建议或买卖依据；
    数据截至 {esc(date_label)} 收盘，财报按公告日 point-in-time 生效，页面生成 {esc(now)}。</p>
    <p class="foot-mark">量衡 QUANT LEDGER · 每日晨报</p>
  </div>
</footer>
"""
    title = f"量衡 · 每日选股晨报（{date_label}）｜主策略 V3.2 + 成长策略 V1.1"
    doc = (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{esc(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n'
        '<a class="skip" href="#main-content">跳到主要内容</a>\n'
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
