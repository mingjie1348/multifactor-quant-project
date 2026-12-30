# A股低波缩量突破主策略（V3.2 · Walk-Forward 权重 + 财报公告日 PIT 财务质量硬过滤 + 急跌熔断择时）+ 成长板块独立策略（V1.1 · Walk-Forward 权重）

## 项目简介

基于中国 A 股日频公开数据构建、并经样本内（2013–2023）定参、样本外（2024–至今）验证的**两套独立选股策略**：

- **主策略 V3.2（全市场）**：8 因子 / 6 维 + 形态硬约束，**Walk-Forward 滚动 ICIR 因子权重**（替代 V3.0 固定权重），并新增**按财报公告日 point-in-time 生效的财务质量硬过滤**（仅使用公告日早于信号日的最新报告期财报：归母净利润 > 0 且年化 ROE 为正 / 可配置阈值，报告期距信号日 ≤ 540 天，否则剔除）；综合分 Top 10 等权，每 10 个交易日调仓，T+1 开盘成交并计入双边佣金、印花税与滑点；并加入**全 A 等权指数 20 日跌幅 ≤ -10% 的急跌熔断风控择时**。
- **成长板块策略 V1.1（创业板 + 中小板）**：沿用同一套 8 因子引擎，独立股票池、成长池内 **Walk-Forward 滚动 ICIR 权重**（单因子上限 15%）、综合分 Top 5 等权，并加入成长板块等权指数 MA20 趋势择时（跌破则空仓观察）。同一 PIT 财务硬过滤代码已接入并完成样本内/外对照，因成长池中亏损/低 ROE 标的贡献较大、启用后收益与夏普明显下降，**默认不启用**（`GROWTH_FIN_CFG.enabled=False`）。

两套策略每日各自输出预测清单、每期权重明细与完整研报，由 GitHub Pages 首页同时展示；**任一策略择时未通过时，页面顶部、研报与每日 Actions 运行摘要会置顶提醒，并把当日清单标注为「观察名单，不代表本期持仓」**。

- **数据源**：全部免费、免注册，行情与估值通过 AKShare 获取（新浪财经日线、百度股市通市净率、申万宏源行业分类、交易所股票列表）；财务质量数据直接调用东方财富业绩报表接口 `RPT_LICO_FN_CPD`，取 `NOTICE_DATE`（公告日）与 `UPDATE_DATE`（更新日）严格区分，避免 AKShare 封装字段「最新公告日期」实为更新日带来的前视。
- **数据存储**：Parquet + DuckDB 架构（schema v3）——所有业务数据以 ZSTD Parquet 落盘：`bars` 按年分区存于 `data/cache/parquet/bars/`（约 324 MB，17 个年份分区），`instruments` / `industry_history` / `calendar` / `adjust_scale` / `financials` / `st_flags` 存于 `data/cache/parquet/tables/<表名>.parquet`；`data/market.duckdb`（约 1.3 MB）只保留 `meta` 元数据表与指向 Parquet 的只读视图，读取直接访问 Parquet（视图用于统一 SQL 查询；均不随仓库上传）；GitHub Actions 按日缓存两者与下载分块，实现云端全自动重算与 Pages 发布。
- **线上页面**：`https://mingjie1348.github.io/multifactor-quant-project/` —— 全自适应「账簿晨报 Ledger Brief」首页（桌面 / 平板 / 手机自动重排）：结论先行（主策略风控择时与成长策略板块择时的「正常开仓 / 暂不开仓」、触发值与阈值余量）→ 主策略 Top10 账簿表 + 策略档案侧栏（KPI、迷你净值图、PIT 通过率）→ 成长策略观察名单与修复参考位 → 研报与数据链接；完整 13 项指标、分层绩效与全部数据文件收进可展开详情；两份完整回测研报页套用同一套设计令牌与吸顶锚点导航。

## 项目结构

```
├── data/
│   ├── market.duckdb      # DuckDB 元数据表 meta + Parquet 只读视图（约 1.3 MB，不随仓库上传）
│   ├── cache/             # 下载分块缓存 + parquet/（bars/ 按年分区 + tables/ 各业务表 Parquet）
│   └── tmp/               # DuckDB 溢写临时目录
├── src/
│   ├── config.py          # 全局配置（DB_PATH / CACHE_DIR / 研究窗口）
│   ├── storage.py         # Parquet + DuckDB 存储层（业务数据全部 Parquet、视图直读、validate、CLI）
│   ├── data_loader.py     # 数据下载、缓存、面板组装并写入 Parquet（全量 + 行情/财报增量）
│   ├── updater.py         # 行情 + 财报增量更新入口（python -m src.updater）
│   └── strategy.py        # 主策略 + 成长池定义：因子群、股票池、PIT 财务过滤、选股、IC 与回测引擎
├── results/
│   ├── trend_breakout_v2/ # 主策略回测结果、研报 report.html、nav_curves.csv、wf_weights.csv 等
│   ├── growth_board/      # 成长板块策略回测结果、研报 report.html、nav_curves.csv、wf_weights.csv 等
│   ├── predictions.json   # 主策略每日预测清单（含急跌熔断择时状态与提醒文案）
│   └── growth_predictions.json # 成长策略每日预测清单（含板块择时状态）
├── scripts/build_pages.py # 从 results/ 构建纯静态 Pages「账簿晨报」首页（今日决策、主策略账簿表与档案侧栏、成长策略观察名单、研报与数据）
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
python -m src.data_loader        # 全量下载行情/估值/股票列表/行业分类/财报并写入 DuckDB
python main.py                   # 主策略因子检验、分层消融回测、最新预测清单
python run_growth.py             # 成长板块策略因子检验、消融回测、最新预测清单
python make_trend_report.py      # 生成 results/trend_breakout_v2/report.html 与 predictions.json
python make_growth_report.py     # 生成 results/growth_board/report.html 与 growth_predictions.json
python scripts/build_pages.py --out site && python -m http.server 8000 --directory site
```

日常增量更新（更新行情 + 财报 financials；主策略因子仍在回测时由 `bars` 直接计算）：

```bash
python -m src.updater                        # 增量更新行情与财报（最近 4 个报告期 + 缺失期）到最新
python -m src.updater --end-date 2026-12-24  # 指定目标日期
python -m src.storage info                   # 查看数据库状态（含 financials 行数）
```

## 主策略 V3.2（Walk-Forward 滚动权重 + 财报公告日 PIT 财务质量硬过滤 + 急跌熔断择时）

### 8 个打分因子与 Walk-Forward 权重

全部因子正向（越大越好）：先做截面百分位排名 + 单位标准差缩放（rank-z），再按逐期权重合成综合分。**V3.1 起已移除手工固定权重**，改为每个调仓日按 Walk-Forward 滚动 ICIR 确定（V3.2 保留该机制，仅新增财务硬过滤）：

- 仅使用已到期的历史 10 日持有 Rank IC（T 日信号、T+1 开盘买、T+11 开盘卖；**卖出日 ≤ T** 才纳入），杜绝前视；
- 取最近 `window=36` 个已到期观测（约 1.5 年），且至少 `min_periods=24` 期；
- `ICIR_i = mean(IC_i) / std(IC_i)`，`w_i = max(ICIR_i, 0) / Σ max(ICIR_j, 0)`；单因子权重上限 **25%**（超出部分按比例再分配给未触顶因子）；
- 已到期样本不足 24 期时采用**等权预热**；若某期全部 ICIR 非正则回落等权；每期重算，不使用任何未来数据。

<!-- FACTOR_TABLE:START -->
| 维度（score_dim_*） | 因子 | 定义 | 计算口径 | 窗口 | 方向 | 数据来源 | 打分/约束 |
|---|---|---|---|---|---|---|---|
| 趋势质量 (`score_dim_trend_quality`) | `maxret20` | -max(20日单日涨幅)，抑制暴涨/涨停透支 | `-ret.rolling(20).max()` | 20 日 | 正向（对单日最大涨幅取负） | close(前复权) | 打分 + 硬约束 |
| 趋势质量 (`score_dim_trend_quality`) | `rev20` | -20日累计涨幅，避免追高 | `1 - close / close.shift(20)` | 20 日 | 正向（对 20 日涨幅取负） | close(前复权) | 打分 + 硬约束 |
| 波动结构 (`score_dim_vol_structure`) | `low_vol` | -20日日收益标准差 | `-ret.rolling(20).std()` | 20 日 | 正向（对 σ20 取负） | close(前复权) | 打分 + 硬约束 |
| 尾部风险 (`score_dim_tail_risk`) | `skew20` | -20日日收益偏度，剔除彩票型个股 | `-ret.rolling(20).skew()` | 20 日 | 正向（对偏度取负） | close(前复权) | 仅打分 |
| 量价结构 (`score_dim_pv_structure`) | `amount_cv` | -20日成交额变异系数（量能稳定） | `-σ20(amount) / (μ20(amount) + 1e-8)` | 20 日 | 正向（对变异系数取负） | amount | 仅打分 |
| 量价结构 (`score_dim_pv_structure`) | `vp_corr5` | -(rank(close)×rank(volume)) 5日均值 | `-(rank_c × rank_v).rolling(5).mean()` | 5 日（截面秩） | 正向（对价量秩相关取负） | close / volume(前复权) | 仅打分 |
| 资金强度 (`score_dim_capital_strength`) | `quiet_bid` | 收盘位置5日均值 × 缩量承接5日均值 | `mean5(close_pos) × mean5(-log((amount+1)/(前20日均额+1)))` | 5 日 / 20 日基准 | 正向 | close / high / low / amount | 仅打分 |
| 价值支撑 (`score_dim_value_support`) | `bm_log` | log(账面市值比 BM = 1/PB) | `log(bm.where(bm > 0))` | 时点（PB 前向填充） | 正向 | bm = 1/PB | 打分 + 硬约束 |

纯约束字段（不参与打分 / 无 IC / 无权重）：

| 字段 | 维度 | 计算口径 | 窗口 | 用途 |
|---|---|---|---|---|
| `vcp_squeeze` | VCP 波动收缩 (`rule_dim_vol`) | `1 - σ20(ret.shift(2)) / σ40(ret.shift(22))` | 20 / 40（各前移 2 日） | 中期波动收缩形态，仅作硬约束（> 0） |
<!-- FACTOR_TABLE:END -->

> 上表由 `src/strategy.py::FACTOR_META` 单一真源生成，运行 `python3 scripts/sync_factor_docs.py` 同步；研报因子表由 `render_factor_table_html()` 从同一元数据生成。每期完整权重见 `results/trend_breakout_v2/wf_weights.csv`（最新 2026-12-30），研报内展示「最新 / 全回测均值」列。历史上与 `amount_cv` 截面相关 0.977 的 `turnover_stable`、以及追涨/放量类因子均已移除；`vcp_squeeze` 归入 `CONSTRAINT_FIELDS`，仅作形态硬约束、不参与打分。

### 维度命名空间（三套体系互不混用）

<!-- DIMENSION_TABLES:START -->
**打分层（6 维）**

| 内部键 | 展示名 | 含义 |
|---|---|---|
| `score_dim_trend_quality` | 趋势质量 | 抑制暴涨透支与追高 |
| `score_dim_vol_structure` | 波动结构 | 20 日收益波动水平（打分奖励低波，硬约束要求相对高波） |
| `score_dim_tail_risk` | 尾部风险 | 剔除彩票型暴涨暴跌个股 |
| `score_dim_pv_structure` | 量价结构 | 成交额稳定性与价量秩相关 |
| `score_dim_capital_strength` | 资金强度 | 日线 OHLCV 主动买盘代理 |
| `score_dim_value_support` | 价值支撑 | 账面市值比估值支撑 |

**共振分级层（3 维）**

| 内部键 | 展示名 | 含义 |
|---|---|---|
| `resonance_dim_technical` | 技术维 | 趋势基底 + 贴近前高 |
| `resonance_dim_pv` | 量价维 | 波动收缩 + 不追高 |
| `resonance_dim_value` | 价值维 | BM 中位数以上 |

**条件 / 硬约束层（9 维）**

| 内部键 | 展示名 | 含义 |
|---|---|---|
| `rule_dim_trend` | 技术趋势 | MA60 趋势基底 + 贴近 60 日高点 |
| `rule_dim_vol` | 量能 / 波动 | VCP 收缩 + 同板块相对波动 + 量比 |
| `rule_dim_tail` | 尾部风险 | skew20 打分（无独立硬门槛） |
| `rule_dim_no_chase` | 不追高 | 20 日涨幅与最大单日涨幅上限 |
| `rule_dim_capital` | 资金强度 | quiet_bid 打分（无独立硬门槛） |
| `rule_dim_value` | 估值 / 质量 | BM 打分 + 共振分级 |
| `rule_dim_exclude` | 排除条件 | ST / 退市 / 次新 / 停牌 / 低价 / 低流动性 / 触板 |
| `rule_dim_financial` | 财务质量 | 公告日前视隔离的盈利与 ROE 硬过滤 |
| `rule_dim_timing` | 风控择时 | 全 A 等权指数急跌熔断 |
<!-- DIMENSION_TABLES:END -->

> 形态与交易硬门槛集中在 `src/strategy.py::HARD_LIMITS`（`near_high_ratio=0.92`、`max_vol_surge=1.5`、`max_ret20=0.35`、`max_single_day_ret20=0.085`、`limit_up_20cm=0.195`、`limit_up_10cm=0.095`）；`CFG` 以其展开并允许覆盖。

### 财务质量硬过滤（按财报公告日 point-in-time 生效，V3.2 新增）

- **数据**：东方财富业绩报表 `RPT_LICO_FN_CPD`，逐报告期（2010Q1–最新，当前 67 期、265,030 条、5,238 只 A 股，最新报告期 2026-09-30）写入 DuckDB `financials` 表；字段含 `report_date`、`notice_date`、`roe`（加权 ROE，%）、`net_profit`（归母净利润）、`eps`、`revenue`、`update_date`。
- **生效时点**：对每个调仓日 T，只考虑公告日 `notice_date < T` 的财报（公告日次一交易日起生效，严格杜绝 T 日尚未公告信息）；公告日取自原始接口 `NOTICE_DATE`，不使用 AKShare 改名后的「最新公告日期」（其实际为 `UPDATE_DATE`，会被后续季报刷新）。
- **选报告期**：在上述已公告财报中取 `report_date` 最新的一期（按报告期而非公告日排序，避免补发/更正旧报告覆盖更新报告期）；同一报告期多条记录取最新公告日。
- **硬过滤条件**：归母净利润 > 0（非亏损）且年化 ROE ≥ `min_annualized_roe`（默认 `0.0`，即 ROE 为正；年化系数 Q1×4 / H1×2 / Q3×4/3 / 年报×1）；最新有效报告期距 T ≤ `max_report_age_days=540` 天；从未披露或超期视为不通过、直接剔除。
- **作用范围**：只作用于选股（主策略），不改变基准与因子 IC 统计口径；历史 ST 使用当前名称近似仍是独立遗留问题。
- **通过率**：最新交易日（2026-12-23）可交易池 3,249 只中通过 2,514 只（77.4%，剔除 735 只）；340 个调仓日平均通过率 86.7%。
- **阈值取舍**：默认采用字面「ROE 为正 + 非亏损」的最宽松硬过滤；更严格的 5% / 7% ROE 阈值经对照仅提升样本外、样本内收益与最大回撤均变差，故不作为默认值，可在 `src/strategy.py` 的 `FIN_CFG` 中修改后重跑验证。财报数值为当前最新披露口径快照，历史修正/重述未按版本留存，存在轻微重述误差（见风险提示）。
- **成长策略**：同一 PIT 过滤实现已接入 `financial_quality_table` / `select_stocks(quality=...)`，但成长池对照显示亏损/低 ROE 成长股贡献了较多超额，启用后全样本与样本外表现均明显下降，故 `GROWTH_FIN_CFG.enabled=False` 默认不启用。

### 选股与交易口径

1. **可交易股票池**：沪深 A 股代码前缀（000/001/002/003/300/301/302/600/601/603/605/688/689），覆盖**主板 / 中小板（002、003）/ 创业板（300、301）/ 科创板**，仅排除北交所；再剔除名称含 ST/退市、上市不满 180 天、当日成交额 < 5000 万、收盘价 < 2 元、停牌及触板不可买入的股票；最后叠加上述 **PIT 财务质量硬过滤**。V3.2 历史累计入选：主板 73.2%、中小板 19.3%、创业板 7.0%、科创板 0.5%。
2. **形态硬约束**：收盘 > MA60 且 MA20 > MA60；收盘 ≥ 近 60 日最高价 × 0.92；波动收缩（`vcp_squeeze > 0`）且 20 日波动 σ20 **高于同板块中位数**（`board_rel_high_vol=True`，与 `low_vol` 打分奖励低波构成「相对高波 + 波动收缩」组合；中小板 / 创业板波动天然偏高，板块内比较避免系统性压低其入选）；量比 < 1.5、20 日涨幅 < 35%、20 日内最大单日涨幅 < 8.5%（阈值见 `HARD_LIMITS`）；`bm_log` 参与综合打分但不设硬门槛。
3. **排序与成交**：综合分降序取 Top 10 等权；T 日收盘生成信号，T+1 开盘买入，持有 10 个交易日后开盘卖出；买入成本 0.08%（佣金 0.03% + 滑点 0.05%），卖出 0.13%（佣金 0.03% + 印花税 0.05% + 滑点 0.05%）；核心候选不足 5 只则空仓。
4. **风控择时（急跌熔断）**：每个调仓日用 T 日收盘可得的全 A 等权指数近 20 日涨跌幅判定：≥ -10% 才开新仓；跌破 -10% 则本期不新开仓（空仓观察）。历史调仓日通过率 93.2%（340 期中跳过 23 期），主要避开 2015 年股灾、2016 年初熔断、2018 年急跌、2024-02 等踩踏段。常规均线择时（MA20/MA60/MA120、宽度择时）经检验均显著拖累主策略收益，未采用。

### 同口径验证结果（2013-01 ~ 最新，样本外 2024-01 ~ 最新）

| 策略 | 全样本年化 | 夏普 | 最大回撤 | 样本外年化 | 样本外夏普 | 样本外回撤 |
|------|-----------|------|----------|-----------|-----------|-----------|
| 全 A 等权基准 | 4.20% | 0.29 | -68.21% | 1.62% | 0.20 | -34.36% |
| 主策略-无择时对照（WF 权重 + PIT 财务过滤） | 15.10% | 0.81 | -32.73% | 16.65% | 0.95 | -18.60% |
| **主策略 V3.2（WF 权重 + PIT 财务过滤 + 急跌熔断择时）** | **15.86%** | **0.86** | **-28.27%** | **16.90%** | **0.98** | **-13.81%** |
| 对照：V3.1 Walk-Forward 权重（含择时，无财务过滤） | 16.20% | 0.88 | -26.40% | 15.55% | 0.91 | -14.39% |
| 对照：V3.0 固定权重（含择时，无财务过滤） | 16.34% | 0.88 | -25.39% | 14.46% | 0.86 | -14.28% |

相对 V3.1：全样本年化 15.86% vs 16.20%（-0.34pp）、夏普 0.86 vs 0.88、最大回撤 -28.27% vs -26.40%（深 1.87pp）；**样本外年化 16.90% vs 15.55%（+1.35pp）、夏普 0.98 vs 0.91、样本外回撤 -13.81% vs -14.39%**。同期样本内（2013–2023）15.42% / 夏普 0.83，低于 V3.1 的 16.16% / 0.86——PIT 财务过滤以样本内小幅让渡换取样本外质量防御与风险调整改善（其中 5%/7% 严格 ROE 阈值样本外更高，但样本内与回撤更差，默认仍取 ROE 为正 + 非亏损的宽松口径）。相对 V3.0 固定权重，V3.2 样本外年化提升 2.44pp、夏普 0.98 vs 0.86。

加入急跌熔断择时后：全样本年化 15.10% → 15.86%、夏普 0.81 → 0.86、最大回撤 -32.73% → -28.27%；样本外年化 16.65% → 16.90%、夏普 0.95 → 0.98、样本外回撤 -18.60% → -13.81%（择时主要改善尾部回撤并略增收益）。此前固定权重阶段阈值敏感性显示：-7%~-15% 区间中 -10% 与 -13% 优于无择时，-11%/-12% 略低，说明该信号对参数并非完全平滑；实盘需接受「极少数急跌期空仓」的规则约束。

运行命令：

```bash
python3 run_strategy.py       # 或 python3 main.py：主策略因子检验、分层消融回测、最新选股
python3 run_growth.py         # 成长板块策略因子检验、消融回测、最新选股
python3 make_trend_report.py  # 生成主策略研报与 results/predictions.json
python3 make_growth_report.py # 生成成长策略研报与 results/growth_predictions.json
```

## 成长板块策略 V1.1（创业板 + 中小板 · Top5 · Walk-Forward 权重；PIT 财务硬过滤已评估未启用）

- **股票池**：创业板（300/301/302）+ 中小板（002/003），共 2470 只；不含主板与科创板；同样剔除 ST/退市、上市不足 180 天、成交额 < 5000 万、价格 < 2 元、停牌及触板。
- **形态条件**：与主策略完全一致（收盘 > MA60 且 MA20 > MA60；收盘 ≥ 近 60 日最高 × 0.92；`vcp_squeeze` > 0 且 20 日波动高于同板块中位数；量比 < 1.5；20 日涨幅 < 35%；20 日内最大单日涨幅 < 8.5%）；波动中位数在同板块内比较（创业板 / 中小板各自取中位数）。
- **打分与权重**：沿用同一套 8 因子定义；V1.1 将固定权重替换为**成长池内 Walk-Forward 滚动 ICIR 权重**（回看 36 期、至少 24 期、正部归一化、单因子上限 **15%**、不足 24 期等权预热），权重由已到期历史 IC 逐期估计，不使用未来数据。
- **持仓**：综合分 **Top 5 等权**（成长池更小、单票 alpha 更集中；Top5 设定沿用，本次仅替换权重机制）。
- **板块择时**：成长板块等权指数收盘 > 其 MA20 时才开新仓，否则本期空仓；调仓日择时通过率 55.0%。
- **交易口径**：同主策略（T 日收盘信号 → T+1 开盘买 → 持有 10 交易日 → 开盘卖，买 0.08% / 卖 0.13%）。
- **为何不含科创板**：此前在固定权重口径下，科创板未提升策略风险调整收益（全样本 16.60% / 回撤 -42.1%，与含中小板口径基本一致），且 20cm 波动更大、历史较短，暂不纳入。
- **财务质量硬过滤（已评估、默认未启用）**：成长策略已接入主策略同一套按公告日 point-in-time 的 `financial_quality_table` / `select_stocks(quality=...)` 实现，但经成长池样本内/外对照，启用后全样本年化、夏普与样本外表现均明显下降（亏损/低 ROE 的早期成长股贡献较多超额；同一 PIT 规则在全样本 2013–2026-12-23 上含择时口径约 18.45% → 14.5% 年化、样本外 25.0% → 19.7%），故 `GROWTH_FIN_CFG.enabled=False` 默认不启用；报告与页面均显式标注，若未来要启用可单独打开并重新验证。

### 同口径验证结果（2013-01 ~ 最新，样本外 2024-01 ~ 最新）

| 策略 | 全样本年化 | 夏普 | 最大回撤 | 样本外年化 | 样本外夏普 | 样本外回撤 |
|------|-----------|------|----------|-----------|-----------|-----------|
| 成长板块等权基准 | 5.76% | 0.34 | -70.74% | 1.85% | 0.22 | -36.52% |
| 成长策略-无择时对照（WF 权重） | 20.33% | 0.93 | -41.53% | 22.32% | 0.96 | -18.36% |
| **成长策略 V1.1（WF 权重 + MA20 择时）** | **18.45%** | **1.03** | **-35.74%** | **25.00%** | **1.30** | **-11.66%** |
| 对照：成长策略 V1.0 固定权重（含择时） | 14.71% | 0.85 | -36.04% | 21.39% | 1.22 | -12.77% |

相对 V1.0 固定权重：全样本年化 18.45% vs 14.71%（+3.74pp）、夏普 1.03 vs 0.85、最大回撤 -35.74% vs -36.04%（略降）；样本外年化 25.00% vs 21.39%（+3.61pp）、夏普 1.30 vs 1.22、回撤 -11.66% vs -12.77%。成长池内滚动权重在收益、夏普与回撤上均优于固定权重版本。

相对成长板块等权基准：全样本年化超额 17.53%（IR 0.29），样本外年化超额 23.57%（IR 0.58）。加入择时后全样本年化低于无择时对照（20.33% → 18.45%），但夏普 0.93 → 1.03、最大回撤 -41.53% → -35.74%；样本外年化 22.32% → 25.00%、夏普 0.96 → 1.30、回撤 -18.36% → -11.66%，风险调整后更优。

逐层消融（V1.1 动态权重口径，全样本年化 / 夏普 / 最大回撤）：纯因子 Top5 10.23% / 0.49 / -54.75%；+趋势基底 9.87% / 0.48 / -74.72%；+贴近前高 21.08% / 0.90 / -55.39%；最终形态约束（无择时）20.33% / 0.93 / -41.53%。

> 最新交易日（2026-12-23）成长板块等权指数 2.318 < MA20 2.362，**板块择时未通过 → 本期空仓观察**；`results/growth_board/latest_growth.csv` 与页面列出的是条件候选观察名单（5 只：4 只中小板 + 1 只创业板），不是本期持仓。择时通过时该清单即 Top5 等权持仓。每期权重见 `results/growth_board/wf_weights.csv`。
>
> 成长策略高波动（2015 年 +117%、2018 年 -36% 量级），建议与主策略组合使用；详见 `results/growth_board/report.html`。

## 数据存储（Parquet + DuckDB，schema v3）

| 表（DuckDB 只读视图，底层为 Parquet） | 主键/粒度 | 说明 |
|----|-----------|------|
| `bars` | (trade_date, order_book_id) | 日频面板长表：open/high/low/close/volume/amount/turnover_rate/market_cap/bm（前复权口径）；按年分区 `data/cache/parquet/bars/y=YYYY/*.parquet`，ZSTD 压缩，14,678,983 行约 324 MB |
| `adjust_scale` | order_book_id | 复权归一化系数（增量更新用）：最新前复权价 = OHLC / scale；`tables/adjust_scale.parquet` |
| `instruments` | order_book_id | 股票列表（含上市/退市日期与名称）；`tables/instruments.parquet` |
| `industry_history` | (order_book_id, start_date) | 申万行业分类历史（按 start_date 时点还原，无前视）；`tables/industry_history.parquet` |
| `financials` | (order_book_id, report_date) | 财报财务质量：`notice_date`（公告日）/ `roe` / `net_profit` / `deduct_net_profit` / `operate_cashflow` / `eps` / `revenue` / `update_date`；用于 PIT 硬过滤（2010Q1–最新 265,030 条、5,238 只 A 股）；`tables/financials.parquet` |
| `st_flags` | (trade_date, order_book_id) | 历史 ST 标记（可选）；`tables/st_flags.parquet` |
| `calendar` | trade_date | 交易日历；`tables/calendar.parquet` |
| `meta`（DuckDB 原生表） | key | schema_version、各表更新时间/行数/来源等（含 `financials_updated_at` / `financials_last_period`） |

- **写入契约**：所有业务数据以 Parquet 落盘，写入统一走「临时文件 → 校验列契约与行数 → `os.replace` 原子替换 → 重建 DuckDB 只读视图」，失败不会破坏旧数据；`bars` 按受影响年份重写分区，历史年份不动；`financials` 增量按报告期整期替换（最近 4 个报告期 + 缺失期），读旧 Parquet 合并后整体写回。
- **直接读取 Parquet**：DuckDB 中 `bars` 与各业务表均为 `CREATE VIEW ... AS SELECT * FROM read_parquet(...)`，SQL 查询透明读取 Parquet；`load_financials` / `load_instruments` / `load_industry_history` / `get_adjust_scale` / `get_trading_dates` / `get_st_codes` 直接 `pd.read_parquet`；旧库（DuckDB 表形态）在 `init_schema` 时自动导出为 Parquet 并转为视图，随后 `compact` 将 DuckDB 收缩到约 1.3 MB。
- **受控迁移与校验**：`SCHEMA_VERSION=3`，指纹由表结构 + Parquet 布局契约（压缩/行组/分区键/目录布局）共同派生，旧列契约指纹仅在 `init_schema` 中受控升级；`python -m src.storage validate` 校验 schema、列契约、分区完整性、主键去重、行数与日期边界一致性，并检查各业务表是否为 Parquet 视图、遗留因子表是否已清理。
- **提交清单与回滚（commit manifest）**：每次公共写入（`save_instruments` / `save_industry_history` / `save_financials` / `save_raw_panels` / `append_raw_panels` / `repair_raw_panels` / `truncate_bars_after` / `save_st_flags` / `save_factors` / `append_factors`，以及 `init_schema` 的旧库 Parquet 导出）执行前，对受管 Parquet 文件建硬链接快照（写磁盘零拷贝，写入均走原子替换不会污染快照）并记录 `meta`；成功后在 `data/cache/parquet/_commits/manifest.jsonl` 追加一条提交记录——列出每个改动文件（`add` / `modify` / `delete`）的 before/after 大小与 sha256、`meta` 键级差异、父提交与 `state_after`，并更新 `_commits/HEAD`、`_commits/STATE` 指针。块内抛异常（如增量写到一半失败）会按快照自动把文件与 `meta` 恢复到提交前状态；`rollback --steps N` 撤销最近 N 次提交，`rollback --to <commit_id>` 回到指定提交完成后的状态（回滚本身也是一次提交，可再次回滚撤销）；快照只保留最近 `QUANT_COMMIT_KEEP`（默认 5）次提交，更早的提交只留历史记录、不可回滚；跨进程 `flock` 排他锁保护提交/回滚，清单超过 2000 行时自动把老记录转入 `manifest.archive.jsonl` 保持完整提交链。`_commits/` 不计入 Parquet 体积、仅随缓存目录保留。
- 财报抓取直连东方财富 `datacenter-web.eastmoney.com`（`RPT_LICO_FN_CPD`），每报告期约 20–30 页并发拉取；本地全量 67 期约 75 秒，日常增量 4 期约数秒；`financials` 只保留沪深 A 股前缀，按 `(order_book_id, report_date)` 去重。
- 环境变量 `QUANT_DB_PATH` / `QUANT_PARQUET_DIR` 可覆盖 DuckDB 与 Parquet 路径，`DUCKDB_MEMORY_LIMIT` 可覆盖默认 3GB 内存上限，`QUANT_COMMIT_KEEP` 可调整快照保留的提交数（默认 5）。
- 命令行：`python -m src.storage info` / `sql "SELECT ..."`（默认只读，DML/DDL 需 `--write`）/ `checkpoint` / `compact` / `migrate` / `commits [--limit N]` / `rollback [--steps N | --to <commit_id>]`。
- **周级备份与分区演进预案**：`scripts/storage_backup.py backup / restore / plan` 负责生成带 sha256 的归档、隔离目录解包后 `validate` 恢复演练，以及输出单年分区容量与演进触发阈值（当前最大单年 30.7 MB、单年网格约 142 万行，未触发；超过 100 MB 或 400 万行时按月分区 `PARTITION_BY (y, m)`，单股查询 >100 ms 再叠加代码桶，并同步更新 `LAYOUT_CONTRACT` 与指纹）。`.github/workflows/weekly_backup.yml` 每周日 18:00（北京时间）恢复最新健康缓存并完成备份 + 恢复演练，归档作为独立 artifact 保留 30 天（周级 RPO ≤7 天）。
- **复权对账**：新浪前复权价以最新交易日为基准，增量更新用重叠日比较库内存储价与新抓取价得到 `scale`，库内历史 OHLC 保持基准口径不重写，读取时按 `OHLC / scale` 还原为最新前复权价。
- 下载接口带指数退避重试（默认 4 次）、分块缓存（每块 20 只股票，可断点续传）；单只股票的不复权日线 / 前复权日线 / 市净率三路并发拉取，以摊薄云端网络 RTT；`DOWNLOAD_WORKERS` 控制外层股票并发（默认 8，云端 8；每只内部 3 路并行，总在途约 24 请求，避免上游限流）。

## GitHub Actions 与 Pages 部署

- `.github/workflows/daily_research.yml`：**云端全自动主链路**。采用单一 cron 源：由 cron-job.org 在每个交易日北京时间 17:30 调用 GitHub Actions `workflow_dispatch` 接口触发（仓库内不保留原生 `schedule`，避免重复运行）；也支持手动 `Run workflow`（可勾选 `full_rebuild` 或指定 `end_date`）。
  - 缓存 `data/cache/parquet` + `data/market.duckdb` + `data/cache`（健康缓存保留最近 2 份；保存前执行 `validate`，仅结构校验通过的缓存才保存，失败态缓存使用 `quant-data-unhealthy-*` 隔离前缀不参与恢复；缓存键绑定 `schema_version`，仅同版本回退，首个 s3 缓存已生成并移除跨版本回退）；恢复后执行受控迁移、`compact` 与 `validate`；首次全量直下到目标日期，此后每日仅增量重写当年 Parquet 分区；`init_schema` 自动清理遗留的 `factor_panel` / `factor_meta` 表。运行摘要输出各阶段耗时，下载分块缓存保留最近 5 个增量目录便于失败重跑复用。
  - 执行链路：`src.data_loader`（仅首次）→ `src.updater`（行情 + 财报增量）→ `main.py`（主策略 Walk-Forward 权重 + PIT 财务硬过滤回测）→ `run_growth.py`（成长池滚动权重回测）→ `make_trend_report.py` → `make_growth_report.py` → **择时提醒与阶段耗时写入运行摘要** → `scripts/build_pages.py` → `upload-pages-artifact@v5`（`include-hidden-files: true`）+ `deploy-pages@v5`；`results/`（含 `trend_breakout_v2/`、`growth_board/`、两份 `wf_weights.csv`、分层结果与预测 JSON）另存构件 14 天。校验步骤会断言 `summary.json` 中 `financial_filter` 已启用且有通过率统计。
  - 失败即终止，`deploy` 不执行，线上 Pages 保留上一版；并发串行、最小权限（仅回写 `results/` 需要 `contents: write`）。
  - 研究完成后自动把更新后的 `results/` 提交回 `main`（`chore: daily research results YYYY-MM-DD`），保持仓库结果与线上 Pages 日期一致；避免后续 push `README.md` / 报告时轻量发布用仓库旧结果覆盖最新日期。
- `.github/workflows/publish_pages.yml`：轻量发布链路，推送 `results/`、`README.md` 或手动触发时约 20 秒从仓库已有结果构建并发布，不依赖在线数据源；因每日任务已回写 `results/`，push 发布与定时发布日期一致。
- `.github/workflows/ci.yml`：push / PR 时秒级语法与站点构建门禁，零第三方依赖。
- **外部触发器凭据安全**：cron-job.org 使用 Fine-grained PAT 仅授权目标仓库 `Actions: Read and write`；PAT 不写入仓库、脚本或日志，建议设置 90 天轮换并开启异常通知，停用外部触发时及时吊销。runner 内置 `GITHUB_TOKEN` 仅授予 `contents` / `pages` / `id-token` / `actions` 所需的最小写入范围。

首次启用：GitHub 仓库 `Settings → Pages → Build and deployment → Source` 选择 **GitHub Actions**。

## 三规则交互检验（财务过滤 × 择时 × 板块中位数）

`run_interaction_check.py` + `make_interaction_report.py` 在固定行情、8 因子、Walk-Forward 权重与成本口径下，对 F（PIT 财务硬过滤）、T（择时）、B（同板块 vs 全池中位数）做 2×2×2 全组合回测（主策略与成长策略各 8 组合），输出 `results/interaction_check/`（`factorial_*.csv`、`effects_*.csv`、`summary.json`、`report.html`）。

| 发现（年化效应 / NW(10) t） | 主策略（全A Top10） | 成长策略（创业板+中小板 Top5） |
|------|-------------------|------------------------------|
| 主效应 F 财务过滤 | 全样本 -0.02pp（t=+0.00）；样本外 +1.11pp（t=+0.69） | 全样本 **-3.81pp（t=-2.16，显著）**、样本外 **-5.44pp（t=-1.69）** |
| 主效应 T 择时 | 全样本 +0.64pp（t=+0.43，回撤 -32.73%→-28.27%） | 夏普 **+0.104**、样本外 +5.56pp（t=+0.44，暴露降至 55.0%） |
| 主效应 B 板块中位数 | 全样本 +0.39pp（t=+0.47）、样本外 +0.61pp（t=+1.31） | 全样本 -0.64pp（t=-0.99）、样本外 +2.43pp（t=+0.97） |
| 二阶交互 F×B（最大点估计） | 全样本 **-0.85pp（t=-1.47）**（F 边际在 B=0 为 +0.42pp、B=1 为 -0.45pp） | 全样本 **-0.93pp（t=-1.38）**、样本外 -4.37pp（t=-1.32） |
| 二阶交互 F×T | 样本外 +0.80pp（t=+1.07，择时与财务互补） | 样本外 +3.65pp（t=+1.43） |
| 三阶交互 F×T×B | +0.05pp（t=+0.86，可忽略） | +0.27pp（t=+0.56，样本外 +1.92pp t=+1.11） |

**结论**：三项规则的作用基本可由「主效应 + 一个 F×B 二阶交互」解释，但**严格 Newey-West(lag=10) 检验下没有任何二阶交互在 5% 水平显著**（最强主策略 F×B t=-1.47，仅接近 10% 边缘）；成长策略只有财务过滤主效应显著为负（t=-2.16）。主策略现行 F1T1B1（V3.2）样本外年化 16.90% / 夏普 0.98 / 回撤 -13.81% 三项均最优，但单因素边际差异均不显著；成长策略财务过滤在两种中位数口径下均显著拖累，维持 F0T1B1（V1.1）不变。

机制补充（`avg_candidates`、`empty_candidate_dates`、`board_mix` 已写入 `factorial_*.csv`）：主策略同板块中位数把创业板占比从 6.8% 抬到 7.0%、中小板 19.1%→19.3%；PIT 财务过滤对候选池规模几乎无损（平均 9.51 vs 9.54 只），F×B 交互来自入选边界个股替换而非池子缩小。逐组合日收益与效应 t 值见 `daily_main.csv` / `daily_growth.csv`、`interaction_tests_main.csv` / `interaction_tests_growth.csv`。

```bash
python3 run_interaction_check.py   # 2×2×2 全组合回测与效应分解
python3 make_interaction_report.py # 生成 results/interaction_check/report.html
```

## Walk-Forward 三参数长期滚动样本外监控

在 `src/strategy.py::walk_forward_weights` 中新增 `shrink` 收缩系数（`w = (1-λ)·w_ICIR + λ·w_equal`，再施加单因子上限；默认 0，完全向后兼容）。对**回看窗口 window（12–72 期）、单因子上限 max_weight（12.5%–100%）、收缩系数 shrink（0–100%）**做 2016–2026 共 11 个年度 / 5 个制度块的长期滚动 OOS 监控（主策略 47 组含联合网格、成长策略 18 组，逐期权重严格无前视）：

| 结论 | 主策略 V3.2（现行 W36/C25%/S0） | 成长策略（该轮窗口/收缩按早期 C25% 口径扫描，现行 C15% 见下节） |
|---|---|---|
| 现行参数 | 15.86% / 夏普 0.86 / 2024–26 17.67%，11 年稳健分第 2（与 C20% 仅差 0.12pp，NW t=+0.19 不显著） | 18.45% / 夏普 1.03，稳健分第 1 |
| 窗口 | W36 最优；W12 换手 7.0%、W72 仅 1.3%，但 W48/60/72 均显著落后（NW t=-1.91~-2.45） | 在 C25% 下 W48 较优；W36 仍为现行稳健核心 |
| 上限 | C20%~C25% 为平台，C12.5% 退化为等权（12.81%，t=-2.18），C35% 以上与不封顶相同 | C15% 明显优于 C20%+（t=-1.97）与 C12.5%（t=-1.29） |
| 收缩 | 任何收缩均显著拖累（S10%~S100% NW t=-2.08~-2.98），**不加收缩** | C25% 下 S50%~S70% 反超（18.80%/18.54%，滚动 12M 胜率 58.7%/53.8%），可作低换手变体观察 |
| 在线自适应选参 | 4.93% / 夏普 0.35（NW t=-3.29） | 9.97% / 夏普 0.66（NW t=-2.96） |

**核心机制**：相邻年度参数排序的平均秩相关接近 0 甚至为负（主策略窗口 -0.097 / 上限 -0.033 / 收缩 -0.171），说明「哪组参数明年更好」几乎不可预测，滚动调参本身带来显著负增益；三参数应作为定期监控的结构先验，而非高频优化项。

```bash
python3 run_wf_monitor.py         # 66 组参数、11 年滚动 OOS 监控与自适应选参对照
python3 make_wf_monitor_report.py # 生成 results/wf_monitor/report.html
```

## PIT 财务场景化扩展（扣非净利润 / 经营现金流 / ROE 分档）

在 `financials` 表补齐两个严格 PIT 字段：扣非归母净利润 `deduct_net_profit`（东方财富 `RPT_DMSK_FN_INCOME::DEDUCT_PARENT_NETPROFIT`）与经营活动现金流净额 `operate_cashflow`（`RPT_DMSK_FN_CASHFLOW::NETCASH_OPERATE`）；PIT 生效日统一沿用基础业绩报表 `RPT_LICO_FN_CPD` 的真实 `NOTICE_DATE`（`notice_date < T`）；扩展接口 `RPT_DMSK_FN_INCOME/CASHFLOW` 的 `NOTICE_DATE` 实为数据更新日期（实测普遍晚于首次公告约一年），不可用于 PIT 判定，因此不覆盖主表公告日。全历史 265,030 行扣非覆盖 96.7%、现金流覆盖 99.8%。`src/data_loader.py::backfill_financial_ext` 支持回填与缓存，增量更新同步拉取。

`src/financial_scenarios.py` 提供场景化阈值引擎：按 `industry_history.start_date` 时点映射把申万一级 38 类归为 7 个经济属性组（金融/公用稳定/消费医药/周期上游/中游制造/科技TMT/综合其他），与 T 日盘后市值三档（小盘 <50 亿 / 中盘 50–200 亿 / 大盘 >200 亿）交叉，由「行业基准 × 市值修正 × 全局严格度」生成 ROE、扣非占比、现金含量阈值；金融与科技豁免现金含量比率。`src/strategy.py::financial_quality_filter` 为统一入口，默认与现行 `financial_quality_table` 逐元素一致，可通过 `FIN_CFG['cash_ratio_min']=0.30` 或 `FIN_CFG['scenario']={'mode':'scenario'}` 启用。

14 场景 × 2 策略同口径回测（10 日调仓、T+1 开盘、含双边成本，NW t 相对现行 F1）核心结论：

| 场景 | 主策略全样本 / OOS | 主策略 NW t | 成长策略全样本 / OOS |
|---|---|---|---|
| S0 无财务过滤 | 16.20% / 15.55% | +0.29 | **18.45% / 25.00%** |
| S1 现行（ROE>0 且非亏损） | 15.86% / 16.90% | — | 14.49% / 19.68% |
| S3 现金含量 ≥30%（金融豁免） | 13.38% / 18.28%（OOS 夏普 1.06） | -1.02 | 13.24% / 21.41%（回撤 -21.05%） |
| S2 扣非占比 ≥50% | 11.95% / 18.27% | -2.44 | 13.51% / 18.72% |
| S7 行业×市值完整场景 | 10.00% / 20.64% | -1.97 | 5.35% / 15.12% |
| S13 分档排雷（小盘加占比/现金下限） | 13.00% / 16.36% | -1.33 | 12.76% / 16.31%（回撤 -23.93%） |

**结论**：公告日口径修正后，14 个场景中没有任何额外财务规则能在全样本稳定优于现行 F1（ROE>0 且非亏损）。S3 现金含量规则全样本 13.38%（落后现行 2.48pp，NW t=-1.02），最大回撤 -28.50% 反而略深，仅在样本外略高（18.28% vs 16.90%，+1.38pp，不显著）；扣非占比（S2 t=-2.44）、行业/市值分档与完整场景（S7 t=-1.97）均为负贡献。样本外较高的 S4/S7 等严格场景均以样本内大幅收缩（7.4%–7.8%）为代价，偏向大盘/价值，不具可外推性。**主策略维持现行 F1**，场景化阈值与扣非/现金流字段只作为可选监控与研究入口，不建议默认启用；`FIN_CFG['cash_ratio_min']`、`FIN_CFG['scenario']` 开关保留但默认关闭。成长策略关闭财务过滤的证据更强（无过滤 S0 18.45% vs S1 14.49%，NW t=+2.22）；若合规必须加约束，可用 S3_cash（回撤 -21.05%）或 S13（-23.93%）作回撤约束，但收益仍低于现行。此前「S3 优于现行」「升级为 S3_rel60」的表述已随公告日口径修正撤回（见下两节）。

```bash
python3 -u -c "from src.data_loader import backfill_financial_ext; print(backfill_financial_ext())"
python3 run_financial_scenarios.py      # 14 场景 × 2 策略对照回测
python3 make_financial_scenarios_report.py # 生成 results/financial_scenarios/report.html
```

## S3 样本外差异：去掉风格成分重跑

公告日口径修正后，S3_cash 全样本已落后现行 S1（13.38% vs 15.86%），仅样本外仍有小幅正差（18.28% vs 16.90%，不显著）。`run_s3_style_neutral.py` 把风格成分显式剥离后重跑（`make_s3_style_neutral_report.py` 生成 `results/s3_style_neutral/report.html`，工作区副本 `s3_style_neutral_report.html`）：

- **收益层（IS-beta 风格剥离）**：日度风格因子 `MKT / SMB / HML / LVOL / MOM(12-1) / LIQ + 6 个行业组超额` 回归（Newey-West lag=10），再用 2013–2023 估计的风格 beta 对冲：`adj = r − β_IS·F`。风格解释策略日收益波动的 41%~53%，但对 **S3−S1 差值仅解释 2.0%~2.9%**；对冲后 S1 全样本 15.86%→13.85%、OOS 16.90%→13.76%，S3 全样本 13.38%→14.28%、OOS 18.28%→19.44%。残差超额 **OOS +4.91%/年（NW t=1.55，未达 5% 显著）**、全样本 +0.38%/年（t=0.16），而原始全样本为 −2.23pp（日均年化口径，t=−1.02）、OOS +1.16pp（t=0.37）。风格成分 OOS：S1 +3.61%/年、S3 −0.15%/年——风格不是样本外差值的来源，反而是小幅拖累。
- **选股层（评分中性化重跑）**：逐调仓日把综合分对 行业组哑变量 + 风格暴露（rank-z）做截面 OLS 取残差后按原规则重跑。全风格中性化（行业+规模+价值+波动+12-1 动量+流动性）后 S1 全样本 15.86%→10.74%、OOS 16.90%→15.08%，S3 全样本 13.38%→8.58%、OOS 18.28%→14.35%（OOS 差值 −0.73pp，全样本 −2.16pp）；仅行业+市值中性化 S1 OOS 2.83% vs S3 7.65%（+4.82pp），全样本 10.59% vs 9.94%。绝对收益全样本分别降约 4.8 / 5.1pp（S3 / S1），说明原策略绝对收益高度依赖风格 tilt。
- **统计与边界**：所有口径 NW t 均不显著（原始全样本 −1.02、OOS +0.37；残差全样本 0.16、OOS 1.55；评分中性化重跑全样本 −1.02~−0.29、OOS −0.20~+1.14），且全样本方向为负。结论：修正口径后 S3 的样本外小幅正差不来自风格，但远不足以弥补全样本落后，**不将 S3 作为现行规则升级**。评分中性化只作用于综合分，趋势/贴前高/VCP/BM≥中位等硬约束仍留残余低波与价值暴露（报告中已验证披露），严格风格中性看收益层残差口径。

```bash
python3 run_s3_style_neutral.py         # 6 组中性化对照回测 + 日度风格归因 → results/s3_style_neutral/
python3 make_s3_style_neutral_report.py # 生成报告并复制到工作区 s3_style_neutral_report.html
```

## S3 风格剥离 · 样本外重跑（组合层中性化，对比 S1）

收益层残差不是可交易组合；评分中性化只换综合分，持仓仍残余 规模 0.72 / 价值 1.26 / 低波 −1.50（OOS 原始）的暴露。本轮 `run_s3_oos_style_neutral.py` 直接在**持仓权重层**做熵平衡（entropy balancing）：逐调仓日对合格候选池（可交易池 ∩ 主策略硬约束 ∩ 财务质量过滤）求与基准权重 `t` 的 KL 散度最小的权重 `w`，矩条件为「5 个风格暴露（规模/价值/波动/12-1 动量/流动性）+ 8 个行业组占比 = 合格池等权」。基准权重两种：① 全池 softmax 倾斜 `t∝exp(γ·score)`，有效持仓数 = 10/20/30（`neu10/20/30`）；② 锚定 Top10 `t=(1−ε)·Top10等权+ε·池等权`，ε=0.2/0.4（`anc20/anc40`）。

- **可行性诊断**：相对全市场零暴露在低波维度仅 76%（S1）/ 70%（S3）的调仓日可达（硬约束把池子选在低波一侧），行业权重匹配全市场仅 65% / 49% 期数可行（常缺金融/综合其他）→ 中性化基准取合格池等权（始终可达）；S1 305 期 / S3 297 期对偶 Newton 全部收敛（矩残差 <1e-7），实际有效持仓数约 21–40、单权重中位约 6–9%。
- **样本外（2024-01-02 ~ 2026-12-23，62 个调仓期）S1 / S3 年化与 S3−S1（NW t）**：原始 16.90% / 18.28%（+1.16%，t=0.37）；收益层残差 13.76% / 19.44%（+4.91%，t=1.55）；评分中性化·全风格 15.08% / 14.35%（−0.98%，t=−0.20）；评分中性化·行业市值 2.83% / 7.65%（+4.43%，t=1.14）；合格池等权（基准）7.30% / 8.72%（+1.23%，t=0.88）；**组合层中性·锚定 ε=0.2 9.80% / 10.90%（+0.91%，t=0.40），ε=0.4 8.90% / 10.12%（+1.04%，t=0.54）；组合层中性·全池平滑 N=10 12.54% / 11.04%（−1.37%，t=−0.52），N=20/30 差 −0.96% / −0.90%（t=−0.44 / −0.46）**。
- **结论**：把风格剥离做到权重层后，S3 对 S1 的样本外正差由 +1.16pp 收缩到 ~+0.9–1.0pp（锚定口径）或转负（平滑口径），与「池等权 +1.23pp」同量级，所有口径 |t|≤1.55 均不显著；样本外绝对收益由 16.9–18.3% 降至 7.3–12.5%，全样本 S1 15.86% / S3 13.38% → 10.0–11.3% / 7.8–8.8%，说明原策略收益高度依赖 Top10 集中持仓带来的低波/价值/低换手与防御性行业倾斜（OOS 公用稳定+消费医药 ~50%）。叠加原始全样本 S3 已落后 S1（−2.48pp），S3 不具配置价值，主策略维持 F1。
- **构造边界**：组合层中性化相对池等权零风格暴露，但相对全市场仍保留池子固有的低波（−1.10）/价值（0.46）/大盘（0.50）/低换手（−0.80）倾斜；结果对基准权重 `t` 的设定敏感（锚定 vs 平滑方向不同），不应只挑单一构造下结论。

```bash
python3 run_s3_oos_style_neutral.py            # 样本外重跑 + 组合层中性化 → results/s3_oos_style_neutral/
python3 make_s3_oos_style_neutral_report.py    # 生成报告并复制到工作区 s3_oos_style_neutral_report.html
```

## S3 假共振改进：TTM + 行业内相对分位（口径修正后复核）

> **口径修正提示**：本节已在财报公告日按真实 `NOTICE_DATE` 修正后重算。修正后原 S3 与全部改进变体全样本均落后 S1，上一版「S3_rel60 双口径同向为正、可作为可选升级入口」的结论**已撤回**。

诊断：原 S3 用单期累计「经营现金流/归母净利润」，存在强季节性（Q1 通过率 37.4% vs 年报 65.9%，相邻报告期信号翻转率 29.1%），且绝对阈值天然偏向公用/消费/低波大盘。旧版（公告日被扩展接口更新日期污染、整体滞后约一年）曾观测到 S3 相对 S1 的 +1.3pp（t=+0.66）→ 中性化 −0.6pp（t=−0.26）的「假共振」；改用真实公告日后，原 S3 的原始口径已直接落后 S1，该现象失去前提。

在 `src/financial_scenarios.py` 新增三层可配置改造（默认全关）：`cash_basis='ttm'`（滚动四季 TTM，Q4 取年报；生效公告日沿用基础业绩报表真实公告日（严格 PIT）、翻转率降至 17.1%）、`cash_min_periods`（连续达标期数）、`cash_rel_group=True` + `cash_rel_q`（行业内相对分位）。

8 变体 × 主策略 V3.2 同口径回测 + 组合层中性化（`run_s3_antiresonance.py` → `make_s3_antiresonance_report.py` → `results/s3_antiresonance/report.html`），**修正口径后**：

| 变体 | 全样本 / OOS | 原始 t | 中性化 t | 判定 |
|---|---|---|---:|---|
| S1 现行 F1 | 15.86% / 16.90% | — | — | 基准 |
| S3_orig 单期累计≥30% | 13.38% / 18.28% | −1.02 | −0.61 | 🔴 全样本落后 |
| S3_ttm 滚动四季≥30% | 12.56% / 19.85% | −1.48 | −1.16 | 🔴 落后 |
| S3_ttm2 / ttm3 连续达标 | 12.24%/19.86% · 10.04%/18.60% | −1.34 / −1.94 | −1.65 / −1.92 | 🔴 越严越差 |
| S3_rel50 行业内≥50% | 12.16% / 13.10% | −1.34 | −1.41 | 🔴 落后 |
| S3_rel60 行业内≥60% | 12.65% / 15.65% | −1.01 | −0.58 | 🔴 落后 |
| S3_ttm2_rel50 | 15.39% / 21.75% | −0.15 | −0.08 | 🔴 全样本仍落后、不显著 |

**结论与落地**：公告日口径修正后，7 个现金含量变体全样本年化全部低于 S1_base（原始年化差 −5.2 ~ −0.5pp，原始 NW t 全部为负 −1.94 ~ −0.15；中性化 t −1.92 ~ −0.08），无一通过；表现相对最好的 `S3_ttm2_rel50`（15.39%，OOS 21.75%）全样本仍落后且不显著，样本内仅 13.74%。**主策略维持现行 F1（ROE>0 且非亏损），不启用现金含量规则及 TTM/多期稳定/行业内分位中的任何变体**，开关保留为研究用途、默认关闭。该专题同时说明：PIT 财务结论对公告日来源高度敏感，公告日晚一年即可把「跑输」变成「小幅跑赢」。

## Walk-Forward 三参数更长期滚动样本外监控（2013–2026）

在既有 2016–2026 监控基础上新增独立长期专题（`run_wf_monitor_longterm.py` → `make_wf_monitor_longterm_report.py` → `results/wf_monitor_longterm/report.html`）：评估起点前移至 `START_EVAL=2013-01-01`（14 个年度 / 340 个调仓日，前 24 期为等权预热，2015 起为有效 ICIR 段），回看窗口扩展至 12–144 期（约 0.5–12 年），滚动评估窗口扩展至 1 / 3 / 5 年，制度块改为 2013–15 / 2016–19 / 2020–23 / 2024–26，在线自适应选参前移至 2016 起。主策略 50 组、成长策略 21 组，口径与现行回测完全一致。

| 结论 | 主策略 V3.2（W36/C25%/S0） | 成长策略 V1.1（W36/C15%/S0） |
|---|---|---|
| 全样本 / 有效 ICIR 段 | 15.86% / 16.13%（夏普 0.86，等权基准 4.20%） | 18.45% / 17.31%（夏普 1.03，等权基准 5.76%） |
| 3 年 / 5 年滚动胜率（vs 等权） | 80.0% / 92.6%；年度超额胜率 57.1%（8/14） | 94.0% / 100.0%；年度超额胜率 64.3%（9/14） |
| 回看窗口 | W36 最优；W48/W72/W96 显著落后（13.99% / 13.04% / 13.45%，NW t=−2.07 / −2.45 / −2.06），W120–144 仍落后但未达显著（t=−1.87 / −1.33） | W36 最优；W48–144 落后 0.8–3.2pp，仅 W72 达显著（t=−2.03），其余 t=−0.74~−1.74 不显著 |
| 单因子上限 | C0.20 名义最高 15.98%（t=+0.19 不显著）；C0.125 显著落后（t=−2.18），C0.35–1.00 为 15.27%–15.33%（t=−0.79~−0.87），维持 C0.25 | C0.15 为各档最高；C0.20 显著落后（t=−1.97），维持 C0.15 |
| 权重收缩 | 任何 λ>0 均拖累（12.81%–14.86%，t=−1.57~−2.98），维持 S0 | **S0.20 达 19.59%（t=+1.50 不显著）**，列为低换手观察项，默认仍 S0 |
| 制度块 / 前后半 | 超额 +6.36 / +31.62 / −5.99 / +16.17pp；H1 29.36% → H2 5.91%，后半明显衰减 | 超额 −3.34 / +18.68 / +6.51 / +23.31pp；H1 22.90% → H2 16.95%，更均衡 |
| 在线自适应选参 | 8.18% / 夏普 0.53（NW t=−2.70），显著劣于固定基线 | 8.59% / 夏普 0.59（NW t=−3.01），显著劣于固定基线 |

**结论**：14 年长期口径仍支持「不调参、不拉长窗口、不加收缩」，维持现行主策略 W36/C25%/S0 与成长策略 W36/C15%/S0；同时暴露主策略收益高度集中在前半段（2013–19 年化 29.36% → 2020–26 年化 5.91%）与 W48–W96 长窗口显著落后两个结构性风险。

```bash
python3 run_wf_monitor_longterm.py         # 14 年滚动监控（约 17 分钟）
python3 make_wf_monitor_longterm_report.py # 生成 results/wf_monitor_longterm/report.html
```

## P1 共线正交化 × 维度权重上限对照实验（双层验证门控）

为验证 P1 因子治理建议，新增独立实验脚本 `run_p1_orth_cap_experiment.py` → `make_p1_orth_cap_report.py` → `results/p1_orth_cap/report.html`，以现行主策略 V3.2 为**对照组**，设置 5 个**实验组**：高危共线对对称残差正交化（`ORT_RESID`）、共线二选一（`ORT_DROP`）、打分层 6 维合计权重上限 30%（`DIMCAP30`）及其两种叠加组合。全部组共用同一份 `f` / `z` / IC 表 / WF 权重基线 / PIT 财务过滤 / 硬约束 / 择时与成本；正交化仅替换综合分输入 `z`，**不改** `maxret20` / `low_vol` 在 `cond_no_chase` / `cond_vcp` 中的硬约束口径。

**双层验证（通过标准在脚本 `GATES` 中预先锁定，运行后不得调整）**：
- Layer 1 独立数据集验证：IS 2013-01-01 ~ 2023-12-31 仅用于识别共线对与二选一目标；独立 OOS 2024-01-01 ~ 2026-12-23 不参与任何规则/参数选择；要求 IS 年化差 ≥ −0.5pp 且 NW(10) t ≥ −1.00，OOS 年化增益 ≥ +1.0pp 且 NW(10) t ≥ 1.96，夏普与回撤不劣化。
- Layer 2 稳定性/一致性验证：全样本年度胜率 ≥ 60%、OOS 年度胜率 ≥ 67%、4 个制度块至少 3 块改善且最差 ≥ −1.0pp、滚动 3 年胜率 ≥ 55% 且中位差 > 0、换手上升 ≤ 5pp；另加结构诊断（正交后残差 |ρ| ≤ 0.15、共线对联合 IC 损失 ≤ 20%，维度上限触发率 ≥ 5% 且处理后维度权重 ≤ 30%）。

IS 期数据驱动识别唯一高危共线对 `maxret20 × low_vol`（平均 ρ=0.832）；二选一目标为 IS 平均 |IC| 较低的 `maxret20`（0.1274 vs `low_vol` 0.1625）。对称正交化采用协方差矩阵平方根逆 Σ^(−1/2) 变换（逐日 α·a + β·b / β·a + α·b），正交后残差 |ρ| 由 0.841 降至 1.3×10⁻¹¹，IS 联合 |IC| 0.1840 → 0.1840（损失 0.00%），实现无信息丢失。对照组 IS / OOS 年化 16.93% / 17.67%（夏普 0.86 / 1.01），与已发布主策略基线逐位一致。

| 实验组 | IS 年化差 | OOS 年化 | OOS 差 | OOS NW(10) t | 未通过项 | 判定 |
|---|---|---|---|---|---|---|
| `CTRL`（对照组 V3.2） | 基线 | 17.67% | 基线 | — | — | 基线 |
| `ORT_RESID` | −0.80% | 16.56% | −1.11% | −0.77 | 11 | 未通过 |
| `ORT_RESID+DIMCAP30` | −0.25% | 18.32% | +0.65% | +0.46 | 6 | 未通过 |
| `ORT_DROP` | −1.32% | 15.40% | −2.26% | −1.16 | 11 | 未通过 |
| `ORT_DROP+DIMCAP30` | −0.45% | 15.17% | −2.50% | −1.33 | 10 | 未通过 |
| `DIMCAP30` | −0.73% | 16.68% | −0.99% | −1.10 | 10 | 未通过 |

维度权重诊断显示基线确有 74.5% 的调仓日出现单维度合计权重 > 30%（均值 34.4%，峰值 50.0%），施加 30% 上限后降至 29.3%（组合组 29.9%），约束确实生效。表现最好的组合 `ORT_RESID+DIMCAP30` 在 OOS 名义增益 +0.65%，但 NW(10) t=+0.46 远未达显著门槛，且全样本年度胜率 53% < 60%、最差制度块 −4.13%、滚动 3 年胜率 52% < 55%，仍被 Layer 2 拒绝；其余实验组 OOS 全部为负。

**门控结论：`KEEP_BASELINE`。全部 5 个实验组未通过预设双层验证标准，逐条未通过原因落盘于 `results/p1_orth_cap/decision.json` 与报告第 05 节；`src/strategy.py` 运行前后 SHA256 一致，主策略 V3.2 保持不变。** 共线本身是「低波 + 抑制暴涨」经济含义的耦合，而非纯噪声；单独正交化或剔除反而削弱 `low_vol` 主效应，维度上限则削掉 WF 高 ICIR 维度的有效集中；即使组合名义 OOS 略正，也缺乏统计显著性与跨制度一致性。

```bash
python3 run_p1_orth_cap_experiment.py    # 约 2.5 分钟，只读，不修改主策略
python3 make_p1_orth_cap_report.py       # 生成 results/p1_orth_cap/report.html
```

## 风险提示

- 清单可能存在行业/风格集中（低波价值因子拥挤），板块风格切换会带来集中回撤；实盘建议自行加入行业分散约束。
- 因子权重由历史已到期 IC 的滚动 ICIR 估计，存在估计噪声、因子轮动与权重切换滞后；V3.2 的 PIT 财务硬过滤在全样本小幅让渡收益与回撤、提升样本外质量防御；成长策略权重上限收紧至 15% 且暂不启用财务硬过滤。
- **PIT 财务过滤边界**：公告日严格取 `NOTICE_DATE` 且只使用 `notice_date < T` 的记录，但数值为最新披露口径快照，历史修正/重述未逐版留存，存在轻微重述误差；默认 ROE 门槛为 0%（为正）+ 非亏损，较宽松；收紧至 5%/7% 会明显提升样本外但样本内与回撤变差；长期无有效披露（> 540 天）或未披露财报的股票会被直接剔除。
- 每 10 日换手约 89.4%（主策略）/ 92.2%（成长策略），已扣除 0.21% 单次往返成本；滑点扩大会明显侵蚀超额收益。
- 免费源无完整历史 ST 状态，使用当前证券名称含 ST/退市近似剔除；样本外约 3 年，覆盖的风格周期有限。
- 以上内容基于公开数据和量化分析，仅供研究参考，**不构成任何投资建议或买卖依据**。市场有风险，投资需谨慎。
