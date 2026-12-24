# A股低波缩量突破主策略（V3.0）+ 成长板块独立策略（V1.0）

## 项目简介

基于中国 A 股日频公开数据构建、并经样本内（2013–2023）定参、样本外（2024–至今）验证的**两套独立选股策略**：

- **主策略 V3.0（全市场）**：8 因子 / 6 维 + 形态硬约束，综合分 Top 10 等权，每 10 个交易日调仓，T+1 开盘成交并计入双边佣金、印花税与滑点。
- **成长板块策略 V1.0（创业板 + 中小板）**：沿用同一套 8 因子引擎，独立股票池、综合分 Top 5 等权，并加入成长板块等权指数 MA20 趋势择时（跌破则空仓观察）。

两套策略每日各自输出预测清单与完整研报，由 GitHub Pages 首页同时展示。

- **数据源**：全部免费、免注册，统一通过 AKShare 获取（新浪财经日线、百度股市通市净率、申万宏源行业分类、交易所股票列表）。
- **数据存储**：单个 DuckDB 库 `data/market.duckdb`（不随仓库上传）；GitHub Actions 按日缓存数据库与下载分块，实现云端全自动重算与 Pages 发布。
- **线上页面**：`https://mingjie1348.github.io/multifactor-quant-project/` —— 每日预测股票结果 + 完整回测研报。

## 项目结构

```
├── data/
│   ├── market.duckdb      # DuckDB 数据库（唯一数据源，不随仓库上传）
│   ├── cache/             # 分块下载缓存（断点续传用，可整体删除）
│   └── tmp/               # DuckDB 溢写临时目录
├── src/
│   ├── config.py          # 全局配置（DB_PATH / CACHE_DIR / 研究窗口）
│   ├── storage.py         # DuckDB 存储层：schema、面板读写、增量追加、CLI
│   ├── data_loader.py     # 数据下载、缓存、面板组装并写入 DuckDB（全量 + 行情增量）
│   ├── updater.py         # 行情增量更新入口（python -m src.updater）
│   └── strategy.py        # 主策略 + 成长池定义：因子群、股票池、选股、IC 与回测引擎
├── results/
│   ├── trend_breakout_v2/ # 主策略回测结果、研报 report.html、nav_curves.csv 等
│   ├── growth_board/      # 成长板块策略回测结果、研报 report.html、nav_curves.csv 等
│   ├── predictions.json   # 主策略每日预测清单（供 Pages 首页展示）
│   └── growth_predictions.json # 成长策略每日预测清单（含板块择时状态）
├── scripts/build_pages.py # 从 results/ 构建纯静态 Pages 站点（双策略）
├── main.py                # 主入口（调用 run_strategy.run）
├── run_strategy.py        # 主策略回测、因子检验与预测输出
├── run_growth.py          # 成长板块策略回测、因子检验与预测输出
├── make_trend_report.py   # 生成主策略 HTML 研报与 predictions.json
├── make_growth_report.py  # 生成成长策略 HTML 研报与 growth_predictions.json
└── .github/workflows/     # ci.yml / daily_research.yml / publish_pages.yml
```

## 环境依赖与运行

- Python 3.9+（开发环境 3.13），依赖见 `requirements.txt`（akshare、duckdb、pandas、numpy 等）。
- 安装：`pip install -r requirements.txt`（国内可用 `-i https://pypi.tuna.tsinghua.edu.cn/simple`）。

首次全量下载并运行（分块缓存支持断点续传，中断后重跑自动跳过已完成分块）：

```bash
python -m src.data_loader        # 全量下载行情/估值/股票列表/行业分类并写入 DuckDB
python main.py                   # 主策略因子检验、分层消融回测、最新预测清单
python run_growth.py             # 成长板块策略因子检验、消融回测、最新预测清单
python make_trend_report.py      # 生成 results/trend_breakout_v2/report.html 与 predictions.json
python make_growth_report.py     # 生成 results/growth_board/report.html 与 growth_predictions.json
python scripts/build_pages.py --out site && python -m http.server 8000 --directory site
```

日常增量更新（只更新行情，主策略因子在回测时由 `bars` 直接计算）：

```bash
python -m src.updater                        # 增量更新行情到最新
python -m src.updater --end-date 2026-12-24  # 指定目标日期
python -m src.storage info                   # 查看数据库状态
```

## 主策略 V3.0

### 8 个打分因子（全部正向=越大越好，权重合计 1.0）

先做截面百分位排名 + 单位标准差缩放（rank-z），再按权重合成综合分。

| 维度 | 因子 | 权重 | 定义 |
|------|------|:--:|------|
| 趋势质量 | `maxret20` / `rev_20` | 0.118 / 0.142 | -20 日最大单日涨幅 / -20 日累计涨幅（抑制暴涨透支与追高） |
| 波动收敛 | `low_vol` | 0.118 | -20 日日收益标准差 |
| 尾部风险 | `skew20` | 0.150 | -20 日日收益偏度（剔除「彩票型」暴涨暴跌个股，V3.0 新增） |
| 量价结构 | `amount_cv` / `alpha13` | 0.165 / 0.142 | -20 日成交额变异系数 / -(rank(close)×rank(volume)) 5 日均值 |
| 资金强度 | `quiet_bid` | 0.024 | 收盘位置 5 日均值 × 缩量承接 5 日均值（仅用日线 OHLCV 的主动买盘代理） |
| 价值支撑 | `bm_log` | 0.142 | log(账面市值比 BM = 1/PB) |

`vcp_squeeze`（1 - σ20/σ40）**仅作形态硬约束，不参与打分**；历史上与 `amount_cv` 截面相关 0.977 的 `turnover_stable`、以及追涨/放量类因子均已移除。

### 选股与交易口径

1. **可交易股票池**：沪深 A 股代码前缀（000/001/002/003/300/301/302/600/601/603/605/688/689），覆盖**主板 / 中小板（002、003）/ 创业板（300、301）/ 科创板**，仅排除北交所；再剔除名称含 ST/退市、上市不满 180 天、当日成交额 < 5000 万、收盘价 < 2 元、停牌及触板不可买入的股票。历史 320 期累计入选：主板 76.7%、中小板 17.7%、创业板 5.2%、科创板 0.5%。
2. **形态硬约束**：收盘 > MA60 且 MA20 > MA60；收盘 ≥ 近 60 日最高价 × 0.92；波动收缩（VCP）且 20 日波动高于**同板块**中位数（中小板 / 创业板波动天然偏高，按板块内比较避免系统性压低其入选；全市场口径下创业板仅 4.6%）；量比 < 1.5、20 日涨幅 < 35%、20 日内最大单日涨幅 < 8.5%；`bm_log` 参与综合打分但不设硬门槛。
3. **排序与成交**：综合分降序取 Top 10 等权；T 日收盘生成信号，T+1 开盘买入，持有 10 个交易日后开盘卖出；买入成本 0.08%（佣金 0.03% + 滑点 0.05%），卖出 0.13%（佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；核心候选不足 5 只则空仓。

### 同口径验证结果（2013-01 ~ 最新，样本外 2024-01 ~ 最新）

| 策略 | 全样本年化 | 夏普 | 最大回撤 | 样本外年化 | 样本外夏普 | 样本外回撤 |
|------|-----------|------|----------|-----------|-----------|-----------|
| 全 A 等权基准 | 4.19% | 0.29 | -68.22% | 1.62% | 0.20 | -34.36% |
| 主策略 V3.0（8 因子 / Top10 / 同板块波动分位） | **15.64%** | **0.83** | **-25.46%** | **13.65%** | **0.81** | **-20.30%** |
| 对照：V3.0 全市场波动中位数口径 | 15.29% | 0.82 | -26.18% | 13.85% | 0.82 | -20.30% |

相对 V2.1（7 因子 / Top20）的全样本年化 12.62% / 夏普 0.72 / 回撤 -26.21%、样本外年化 10.94% / 夏普 0.68，样本内外同步提升且回撤持平。改为同板块波动比较后相对原口径全样本 +0.35pp、回撤再降 0.72pp，样本外 -0.20pp 在噪声范围内。

运行命令：

```bash
python3 run_strategy.py       # 或 python3 main.py：主策略因子检验、分层消融回测、最新选股
python3 run_growth.py         # 成长板块策略因子检验、消融回测、最新选股
python3 make_trend_report.py  # 生成主策略研报与 results/predictions.json
python3 make_growth_report.py # 生成成长策略研报与 results/growth_predictions.json
```

## 成长板块策略 V1.0（创业板 + 中小板 · Top5）

- **股票池**：创业板（300/301/302）+ 中小板（002/003），共 2470 只；不含主板与科创板；同样剔除 ST/退市、上市不足 180 天、成交额 < 5000 万、价格 < 2 元、停牌及触板。
- **形态条件**：与主策略完全一致（收盘 > MA60 且 MA20 > MA60；收盘 ≥ 近 60 日最高 × 0.92；`vcp_squeeze` > 0 且 20 日波动高于同板块中位数；量比 < 1.5；20 日涨幅 < 35%；20 日内最大单日涨幅 < 8.5%）；波动中位数在同板块内比较（创业板 / 中小板各自取中位数）。
- **打分与持仓**：沿用主策略同一套 8 因子与权重（不在成长池上二次调参，降低过拟合）；综合分 **Top 5 等权**（成长池更小、单票 alpha 更集中，Top5 显著优于 Top10）。
- **板块择时**：成长板块等权指数收盘 > 其 MA20 时才开新仓，否则本期空仓；调仓日择时通过率约 55%。
- **交易口径**：同主策略（T 日收盘信号 → T+1 开盘买 → 持有 10 交易日 → 开盘卖，买 0.08% / 卖 0.13%）。
- **为何不含科创板**：科创板在固定权重下未提升策略风险调整收益（全样本 16.60% / 回撤 -42.1%，与含中小板口径基本一致），且 20cm 波动更大、历史较短，暂不纳入。

### 同口径验证结果（2013-01 ~ 最新，样本外 2024-01 ~ 最新）

| 策略 | 全样本年化 | 夏普 | 最大回撤 | 样本外年化 | 样本外夏普 | 样本外回撤 |
|------|-----------|------|----------|-----------|-----------|-----------|
| 成长板块等权基准 | 5.76% | 0.34 | -70.74% | 1.85% | 0.22 | -36.52% |
| 成长策略-无择时对照 | 16.55% | 0.79 | -42.09% | 14.27% | 0.69 | -20.20% |
| **成长策略 V1.0（含 MA20 择时）** | **14.71%** | **0.85** | **-36.04%** | **21.39%** | **1.22** | **-12.77%** |

相对成长板块等权基准：全样本年化超额 13.20%（IR 0.18），样本外年化超额 19.87%（IR 0.47）。加入择时后全样本年化低于无择时对照，但夏普 0.79 → 0.85、最大回撤 -42.09% → -36.04%，样本外年化 14.27% → 21.39%，风险调整后更优。

逐层消融（全样本年化 / 夏普 / 最大回撤）：纯因子 Top5 14.90% / 0.65 / -42.79%；+趋势基底 10.05% / 0.49 / -75.04%；+贴近前高 20.85% / 0.89 / -56.67%；最终形态约束（无择时）16.55% / 0.79 / -42.09%。

> 最新交易日（2026-12-23）成长板块等权指数 2.318 < MA20 2.362，**板块择时未通过 → 本期空仓观察**；`results/growth_board/latest_growth.csv` 与页面列出的是条件候选观察名单（5 只，均为中小板），不是本期持仓。择时通过时该清单即 Top5 等权持仓。
>
> 成长策略高波动（2015 年 +117%、2018 年 -36% 量级），建议与主策略组合使用；详见 `results/growth_board/report.html`。

## 数据存储（DuckDB）

| 表 | 主键/粒度 | 说明 |
|----|-----------|------|
| `bars` | (trade_date, order_book_id) | 日频面板长表：open/high/low/close/volume/amount/turnover_rate/market_cap/bm（前复权口径） |
| `adjust_scale` | order_book_id | 复权归一化系数（增量更新用）：最新前复权价 = OHLC / scale |
| `instruments` | order_book_id | 股票列表（含上市/退市日期与名称） |
| `industry_history` | (order_book_id, start_date) | 申万行业分类历史（按 start_date 时点还原，无前视） |
| `calendar` | trade_date | 交易日历 |
| `meta` | key | schema_version、各表更新时间/行数/来源等 |

- 写入统一采用「staging 表 → 事务内 RENAME 换名」，失败回滚；增量追加在单事务内完成，历史行不重写。
- 环境变量 `QUANT_DB_PATH` 可覆盖默认库路径，`DUCKDB_MEMORY_LIMIT` 可覆盖默认 3GB 内存上限。
- 命令行：`python -m src.storage info` / `sql "..."` / `checkpoint` / `compact` / `migrate`。
- **复权对账**：新浪前复权价以最新交易日为基准，增量更新用重叠日比较库内存储价与新抓取价得到 `scale`，库内历史 OHLC 保持基准口径不重写，读取时按 `OHLC / scale` 还原为最新前复权价。
- 下载接口带指数退避重试（默认 4 次）、分块缓存（每块 40 只股票）；`DOWNLOAD_WORKERS` 控制并发（默认 6，云端 12）。

## GitHub Actions 与 Pages 部署

- `.github/workflows/daily_research.yml`：**云端全自动主链路**。每交易日北京时间 17:30（`cron: 30 9 * * 1-5`）自动运行，也支持手动 `Run workflow`（可勾选 `full_rebuild` 或指定 `end_date`）。
  - 缓存 `data/market.duckdb` + `data/cache`（保留最近 2 份，失败也保存缓存）；首次全量直下到目标日期，此后每日仅增量更新；启动时自动清理遗留的 `factor_panel` / `factor_meta` 表以缩小缓存。
  - 执行链路：`src.data_loader`（仅首次）→ `src.updater` → `main.py` → `run_growth.py` → `make_trend_report.py` → `make_growth_report.py` → `scripts/build_pages.py` → `upload-pages-artifact@v3` + `deploy-pages@v4`；`results/`（含 `trend_breakout_v2/` 与 `growth_board/` 及两份预测 JSON）另存构件 14 天。
  - 失败即终止，`deploy` 不执行，线上 Pages 保留上一版；并发串行、权限最小化。
- `.github/workflows/publish_pages.yml`：轻量发布链路，推送 `results/` 或手动触发时约 20 秒从仓库已有结果构建并发布，不依赖在线数据源。
- `.github/workflows/ci.yml`：push / PR 时秒级语法与站点构建门禁，零第三方依赖。

首次启用：GitHub 仓库 `Settings → Pages → Build and deployment → Source` 选择 **GitHub Actions**。

## 风险提示

- 清单可能存在行业/风格集中（低波价值因子拥挤），板块风格切换会带来集中回撤；实盘建议自行加入行业分散约束。
- 每 10 日换手约 86%，已扣除 0.21% 单次往返成本；滑点扩大会明显侵蚀超额收益。
- 免费源无完整历史 ST 状态，使用当前证券名称含 ST/退市近似剔除；样本外约 3 年，覆盖的风格周期有限。
- 以上内容基于公开数据和量化分析，仅供研究参考，**不构成任何投资建议或买卖依据**。市场有风险，投资需谨慎。
