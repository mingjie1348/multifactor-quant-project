"""从 results/ 构建 GitHub Pages 静态站点（纯标准库，无外部依赖）。

用法：
    python3 scripts/build_pages.py
    python3 scripts/build_pages.py --out site

设计目标：
- 首页以「每日预测股票结果」为主：同时展示主策略 V3.2（Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤）与成长板块策略 V1.1（创业板 + 中小板 · Top5）两套独立策略的预测清单与绩效；
- 只打包 results/ 下的报告（html/png/csv/json），绝不触碰 data/ 下的 DuckDB 与缓存；
- 无外部 CDN/JS 依赖，离线可查看；
- 若 results/ 为空则失败退出，避免空产物覆盖线上已发布的 Pages。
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
    """兼容无 predictions.json 时从 CSV 读取预测清单。"""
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


def prediction_rows(rows: list[dict], empty_msg: str = "暂无预测结果") -> str:
    out = []
    for i, r in enumerate(rows, 1):
        code = str(r.get("order_book_id", "")).zfill(6)
        name = esc(r.get("name", "") or "—")
        res = str(r.get("resonance", "") or "")
        badge = f'<span class="badge">{esc(res)}</span>' if res else ""
        cells = [
            str(i),
            f'<span class="mono">{esc(code)}</span>',
            name,
            esc(r.get("board", "") or "—"),
            num(r.get("score")),
            badge,
            num(r.get("close"), 2),
            signed_pct(r.get("dist_to_60d_high")),
            num(r.get("vol_ratio"), 2),
            signed_pct(r.get("ret_20")),
            num(r.get("skew20"), 2),
            num(r.get("vcp_squeeze"), 2),
            num(r.get("amount_yi"), 2),
            num(r.get("mcap_yi"), 0),
        ]
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "\n".join(out) or f'<tr><td colspan="14" class="muted">{esc(empty_msg)}</td></tr>'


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
.table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:10px; background:var(--card); }
table { width:100%; border-collapse:collapse; font-size:13px; font-variant-numeric:tabular-nums; }
th,td { padding:10px 10px; text-align:right; border-bottom:1px solid var(--line); white-space:nowrap; }
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3),th:nth-child(4),td:nth-child(4),th:nth-child(6),td:nth-child(6) { text-align:left; }
th { background:#eef2f8; color:#40506b; font-weight:600; position:sticky; top:0; }
tr:last-child td { border-bottom:none; }
tbody tr:hover { background:#f8faff; }
tr.hl { background:#fff6f4; font-weight:600; }
.mono { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
.up { color:var(--up); font-weight:600; }
.down { color:var(--down); font-weight:600; }
.badge { display:inline-block; padding:2px 8px; border-radius:6px; background:#fdecec; color:#c62828; font-size:11px; font-weight:600; }
.muted { color:var(--muted); }
ul { columns:2; padding-left:20px; font-size:13px; }
li { margin:4px 0; word-break:break-all; }
a { color:var(--accent); }
.note { color:var(--muted); font-size:12px; margin:8px 0 0; }
.disclaimer { margin-top:36px; padding:16px 18px; background:#fff8ec; border:1px solid #f2dfb8;
  border-radius:8px; font-size:12px; color:#6b572e; }
.alert { border-radius:10px; padding:12px 16px; margin:16px 0 0; font-size:13px; line-height:1.6; }
.alert.danger { background:#fdecea; border:1px solid #f3c2bd; color:#a12a1e; }
.alert.warn { background:#fff6e8; border:1px solid #f0d7ac; color:#8a5a14; }
.alert.ok { background:#eef8f2; border:1px solid #bde3cd; color:#1a6b47; }
footer { margin-top:24px; color:var(--muted); font-size:12px; }
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>__H1__</h1>
  <div class="sub">数据截止 __DATE__ · 页面生成 __NOW__ · 每日由 GitHub Actions 自动更新</div>
  <p style="margin:16px 0 0">__ENTRY__
    <a class="btn ghost" href="results/predictions.json">预测数据 JSON</a>
  </p>
</header>
__ALERT_BANNER__
<h2>本期预测概览</h2>
<div class="cards">__CARDS__</div>
<h2>预测股票结果（主策略 V3.2 · PIT 财务硬过滤 + Walk-Forward 权重 · Top 10）</h2>
<div class="table-wrap"><table><thead><tr>
<th>#</th><th>代码</th><th>名称</th><th>板块</th><th>综合分</th><th>共振</th>
<th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th>
<th>负偏度</th><th>波动收缩</th><th>成交额(亿)</th><th>市值(亿)</th>
</tr></thead><tbody>__PREDICTION_ROWS__</tbody></table></div>
<p class="note">按综合得分降序；选股池覆盖沪深主板 / 中小板（002、003）/ 创业板（300、301）/ 科创板（688、689），仅排除北交所；「共振」为三维共振信号标记；20 日涨幅与距 60 日高点采用 A 股习惯（红涨绿跌）。因子权重由 Walk-Forward 滚动 ICIR 逐期确定（回看 36 期、最少 24 期、单因子上限 25%、预热等权），不使用未来数据；并叠加按财报公告日 point-in-time 生效的财务质量硬过滤（仅用公告日 notice_date &lt; T 的最新报告期财报：归母净利润 &gt; 0、年化 ROE ≥ 0% 即 ROE 为正、报告期距 T ≤ 540 天；不满足或从未披露直接剔除）。</p>
<p class="note">本期板块分布：<b>__BOARD_NOTE__</b></p>
__MAIN_TIMING_NOTE__
<h2>主策略绩效（样本内 2013–2023 / 样本外 2024–至今）</h2>
<div class="table-wrap">__PERF_TABLE__</div>
__GROWTH_SECTION__
<h2>数据与报告文件</h2>
<ul>__FILE_LIST__</ul>
<div class="disclaimer"><b>免责声明</b>：以上股票清单为量化模型基于公开历史数据的输出，仅作研究记录，<b>不构成任何投资建议或买卖依据</b>。
市场有风险，投资需谨慎；过往表现不预示未来收益。任何投资决策应独立判断，必要时咨询持牌专业机构。</div>
<footer>数据源：AKShare 免费公开数据源 · 存储：DuckDB · 云端全自动重算与发布</footer>
</div>
</body>
</html>
"""


def render_growth_section(gpred: dict, gsummary: dict, files: list[str]) -> str:
    """成长板块策略（创业板 + 中小板 · Top5）预测与绩效区块。"""
    if not gpred and not gsummary:
        return ""
    gpred = gpred or {}
    gsummary = gsummary or {}
    rows = gpred.get("latest") or []
    metrics = gpred.get("metrics") or {}
    perf = gsummary.get("performance") or {}
    seg = gsummary.get("segments") or {}
    timing_ok = bool(gpred.get("timing_ok"))
    timing_note = gpred.get("timing_note") or (
        "板块择时通过" if timing_ok else "板块择时未通过，本期不新开仓"
    )
    cards = "".join([
        card("成长策略条件候选", str(len(rows)), "创业板 + 中小板 · Top5 · 10日调仓"),
        card("板块择时（MA20）", "通过" if timing_ok else "未通过",
             "等权指数在 MA20 上方" if timing_ok else "等权指数跌破 MA20 · 空仓观察"),
        card("全样本年化", pct(metrics.get("annual_return")),
             f"夏普 {num(metrics.get('sharpe'), 2)} · 回撤 {pct(metrics.get('max_drawdown'))}"),
        card("样本外年化", pct(metrics.get("oos_annual_return")),
             f"夏普 {num(metrics.get('oos_sharpe'), 2)} · 回撤 {pct(metrics.get('oos_max_drawdown'))}"),
        card("相对基准年化超额", pct(metrics.get("excess_oos_annual") or metrics.get("excess_annual")),
             "样本外 vs 成长板块等权基准"),
    ])

    grow_rows = []
    for label in ["成长板块等权基准", "成长策略-无择时对照", "成长策略-创业板中小板低波突破(最终)"]:
        p = perf.get(label)
        if not isinstance(p, dict):
            continue
        a = seg.get(f"{label}|IS_2013_2023", {})
        b = seg.get(f"{label}|OOS_2024_2026", {})
        cls = " class='hl'" if label.endswith("(最终)") else ""
        grow_rows.append(
            f"<tr{cls}><td>{esc(label)}</td><td>{pct(p.get('annual_return'))}</td>"
            f"<td>{num(p.get('sharpe'), 2)}</td><td>{pct(p.get('max_drawdown'))}</td>"
            f"<td>{pct(a.get('annual_return'))}</td><td>{pct(b.get('annual_return'))}</td>"
            f"<td>{num(b.get('sharpe'), 2)}</td></tr>"
        )
    grow_perf = (
        "<div class='table-wrap'><table><thead><tr><th>策略层</th><th>全样本年化</th><th>夏普</th>"
        "<th>最大回撤</th><th>样本内年化</th><th>样本外年化</th><th>样本外夏普</th></tr></thead>"
        f"<tbody>{''.join(grow_rows) or '<tr><td colspan=7>暂无绩效数据</td></tr>'}</tbody></table></div>"
    )

    mix: dict[str, int] = {}
    for r in rows:
        b = str(r.get("board") or "—")
        mix[b] = mix.get(b, 0) + 1
    board_note = " / ".join(f"{esc(k)} {v} 只" for k, v in mix.items()) or "—"
    banner_bg = "#eef8f2" if timing_ok else "#fff6e8"
    banner_bd = "#bde3cd" if timing_ok else "#f0d7ac"
    banner_fg = "#1a6b47" if timing_ok else "#8a5a14"
    empty_msg = "本期条件候选为空"
    report_link = (
        '<p class="note"><a href="results/growth_board/report.html">查看成长策略完整验证研报 →</a></p>'
        if "results/growth_board/report.html" in files else ""
    )
    return (
        '<h2>成长板块策略 · 每日预测结果（创业板 + 中小板 · Top5）</h2>'
        '<p class="note">独立策略：成长池为创业板（300/301/302）+ 中小板（002/003），沿用同一套 8 因子打分，'
        '权重在成长池内按 Walk-Forward 滚动 ICIR 逐期确定（回看 36 期、最少 24 期、单因子上限 15%、预热等权）；'
        '综合分 Top5 等权、10 日调仓；并以成长板块等权指数 MA20 做板块择时（跌破则空仓）。'
        '财务质量硬过滤（公告日 PIT 的 ROE / 非亏损）已评估但默认未启用：成长池对照中会明显削弱样本内外表现。</p>'
        f'<div class="cards">{cards}</div>'
        f'<p class="note" style="margin-top:12px;padding:10px 12px;border-radius:8px;'
        f'background:{banner_bg};border:1px solid {banner_bd};color:{banner_fg}"><b>择时状态：</b>{esc(timing_note)}</p>'
        '<div class="table-wrap" style="margin-top:12px"><table><thead><tr>'
        '<th>#</th><th>代码</th><th>名称</th><th>板块</th><th>综合分</th><th>共振</th>'
        '<th>收盘价</th><th>距60日高点</th><th>量比</th><th>20日涨幅</th>'
        '<th>负偏度</th><th>波动收缩</th><th>成交额(亿)</th><th>市值(亿)</th>'
        f'</tr></thead><tbody>{prediction_rows(rows, empty_msg)}</tbody></table></div>'
        f'<p class="note">本期候选板块分布：<b>{board_note}</b>'
        + ("（择时未通过时，上表为条件候选观察名单，不是本期持仓）" if not timing_ok else "")
        + '</p>'
        + grow_perf + report_link
    )


def render_index(files: list[str], latest_date: str, summary: dict, pred: dict,
                 growth_pred: dict | None = None, growth_summary: dict | None = None) -> str:
    rows = pred.get("main") or []
    metrics = pred.get("metrics") or {}
    resonance_n = sum(1 for r in rows if "共振" in str(r.get("resonance", "")))
    perf = summary.get("performance") or {}
    seg = summary.get("segments") or {}
    main_perf = perf.get(MAIN_LABEL) or {}
    main_oos = seg.get(f"{MAIN_LABEL}|OOS_2024_2026") or {}
    timing = pred.get("timing") or {}
    timing_ok = pred.get("timing_ok")
    if timing_ok is None:
        timing_ok = timing.get("last_ok", True)
    timing_ok = bool(timing_ok)
    timing_note = pred.get("timing_note") or (
        "风控择时通过" if timing_ok else "风控择时未通过，本期不新开仓（空仓观察）"
    )
    trig = timing.get("last_trigger")
    thr = timing.get("threshold", -0.10)
    tw = timing.get("window", 20)
    trig_txt = pct(trig) if trig is not None else "—"

    cards = "".join([
        card("预测股票数", str(len(rows)), "主策略 V3.2 · 收盘信号"),
        card("主策略风控择时", "通过" if timing_ok else "未通过",
             f"全A等权{tw}日 {trig_txt} · 阈值 {pct(thr, 0)}"),
        card("三维共振", str(resonance_n), "多维度同时触发"),
        card("数据截止", latest_date or "—", "最新完整交易日"),
        card("主策略回测年化", pct(main_perf.get("annual_return") or metrics.get("annual_return")),
             f"夏普 {num(main_perf.get('sharpe') or metrics.get('sharpe'), 2)}"),
        card("样本外年化", pct(main_oos.get("annual_return") or metrics.get("oos_annual_return")),
             f"夏普 {num(main_oos.get('sharpe') or metrics.get('oos_sharpe'), 2)}"),
    ])

    perf_rows = []
    for label in ["全A等权基准", "主策略-纯因子Top10", "主策略-因子+趋势基底",
                  "主策略-因子+贴近前高", NO_TIMING_LABEL, MAIN_LABEL]:
        p = perf.get(label)
        if not isinstance(p, dict):
            continue
        a = seg.get(f"{label}|IS_2013_2023", {})
        b = seg.get(f"{label}|OOS_2024_2026", {})
        cls = " class='hl'" if label == MAIN_LABEL else ""
        perf_rows.append(
            f"<tr{cls}><td>{esc(label)}</td><td>{pct(p.get('annual_return'))}</td>"
            f"<td>{num(p.get('sharpe'), 2)}</td><td>{pct(p.get('max_drawdown'))}</td>"
            f"<td>{pct(a.get('annual_return'))}</td><td>{pct(b.get('annual_return'))}</td>"
            f"<td>{num(b.get('sharpe'), 2)}</td></tr>"
        )
    perf_table = (
        "<table><thead><tr><th>策略层</th><th>全样本年化</th><th>夏普</th><th>最大回撤</th>"
        "<th>样本内年化</th><th>样本外年化</th><th>样本外夏普</th></tr></thead>"
        f"<tbody>{''.join(perf_rows) or '<tr><td colspan=7>暂无绩效数据</td></tr>'}</tbody></table>"
    )

    file_list = "\n".join(
        f'<li><a href="{esc(f)}">{esc(f)}</a></li>'
        for f in files if f.endswith((".csv", ".json"))
    ) or '<li class="muted">暂无数据文件</li>'

    mix: dict[str, int] = {}
    for r in rows:
        b = str(r.get("board") or "—")
        mix[b] = mix.get(b, 0) + 1
    board_note = " / ".join(f"{esc(k)} {v} 只" for k, v in mix.items()) or "—"
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M CST")
    date_label = latest_date or pred.get("date", "")
    entry_links = []
    if "results/trend_breakout_v2/report.html" in files:
        entry_links.append('<a class="btn primary" href="results/trend_breakout_v2/report.html">查看主策略完整回测研报</a>')
    if "results/growth_board/report.html" in files:
        entry_links.append('<a class="btn ghost" href="results/growth_board/report.html">查看成长板块策略研报</a>')

    # 择时提醒：任一策略择时未通过时置顶警示，否则显示通过状态
    alert_parts = []
    if not timing_ok:
        detail = (f"（全A等权指数近 {tw} 日涨跌幅 {trig_txt}，阈值 {pct(thr, 0)}）"
                  if trig is not None else "")
        alert_parts.append(
            f'<div class="alert danger"><b>⚠️ 择时提醒（主策略 · 急跌熔断）：未通过</b> — {esc(timing_note)}{detail}。'
            f'本期主策略不新开仓，下方清单为条件候选观察名单。</div>'
        )
    g_pred = growth_pred or {}
    if g_pred and not bool(g_pred.get("timing_ok", True)):
        g_note = g_pred.get("timing_note") or "成长板块择时未通过，本期不新开仓（空仓观察）"
        alert_parts.append(
            f'<div class="alert warn"><b>⚠️ 择时提醒（成长策略 · MA20）：未通过</b> — {esc(g_note)}。'
            f'本期成长策略不新开仓，成长候选表为观察名单。</div>'
        )
    if not alert_parts:
        alert_parts.append(
            f'<div class="alert ok"><b>✅ 择时状态：</b>主策略急跌熔断通过（全A等权{tw}日 {trig_txt}）；'
            f'成长策略 MA20 择时通过，本期两套策略均按信号正常开仓。</div>'
        )
    alert_banner = "".join(alert_parts)
    main_timing_note = (
        '<p class="note" style="color:#a12a1e"><b>⚠️ 本期主策略风控择时未通过：上表为条件候选观察名单，'
        '本期不新开仓（空仓观察）。</b></p>' if not timing_ok else ""
    )
    replacements = {
        "__ALERT_BANNER__": alert_banner,
        "__MAIN_TIMING_NOTE__": main_timing_note,
        "__TITLE__": f"A股量化选股 · 每日预测结果（{date_label or '—'}）",
        "__H1__": "A股量化选股 · 每日预测结果",
        "__DATE__": esc(date_label or "—"),
        "__NOW__": esc(now),
        "__ENTRY__": " ".join(entry_links),
        "__CARDS__": cards,
        "__PREDICTION_ROWS__": prediction_rows(rows),
        "__BOARD_NOTE__": board_note,
        "__PERF_TABLE__": perf_table,
        "__GROWTH_SECTION__": render_growth_section(growth_pred or {}, growth_summary or {}, files),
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
    latest_date = pred.get("date") or summary.get("latest_date") or (
        summary.get("data_range") or ["", ""]
    )[-1] or ""

    (out / "index.html").write_text(
        render_index(files, latest_date, summary, pred, growth_pred, growth_summary), encoding="utf-8"
    )
    # 禁止 Jekyll 处理，确保 results/ 下划线目录与原始文件原样发布
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"PAGES_BUILD_OK files={len(files) + 2} bytes={total} latest_date={latest_date or 'unknown'} "
          f"predictions={len(pred.get('main') or [])} growth_predictions={len(growth_pred.get('latest') or [])} "
          f"out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
