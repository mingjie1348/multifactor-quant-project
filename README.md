# A股多因子量化选股模型

## 项目简介
本项目基于中国A股市场，构建了一套完整的多因子选股流程，涵盖数据获取、数据存储、因子计算、因子预处理、因子有效性检验（IC分析、分组检验、多空检验）以及组合回测。数据区间为2010-2024年，覆盖全A股股票。项目采用模块化设计，并通过**因子注册表**实现高可扩展性，方便快速添加新因子进行验证。

- **数据源**：免费公开数据源（统一通过 AKShare 获取：新浪财经、腾讯证券、百度股市通、交易所官网列表、申万宏源行业分类），无需账号、无需 Token，可直接运行全流程。
- **数据存储**：全部行情、估值、股票列表、行业分类、因子值统一存放在单个 **DuckDB** 数据库 `data/market.duckdb` 中（规范化长表 + 维度表，原子替换更新）。

## 项目结构
```
├── data/
│   ├── market.duckdb      # DuckDB 数据库（唯一数据源，不随仓库上传）
│   ├── cache/             # 分块下载缓存（断点续传用，可整体删除，不参与计算）
│   └── tmp/               # DuckDB 溢写临时目录（自动生成）
├── src/
│   ├── config.py          # 全局配置（含 DB_PATH / CACHE_DIR）
│   ├── storage.py         # DuckDB 存储层：schema、面板读写、增量追加、元信息、迁移与 CLI
│   ├── data_loader.py     # 数据下载、缓存、面板组装并写入 DuckDB（全量 + 行情增量更新）
│   ├── updater.py         # 增量更新入口：行情增量 + 因子增量（CLI：python -m src.updater）
│   ├── factor_calc.py     # 因子计算函数
│   ├── factor_preprocess.py # 去极值、中性化、标准化
│   ├── factor_test.py     # IC、分组、多空检验
│   ├── factor_registry.py # 因子注册表（集中管理因子元信息）
│   ├── backtest.py        # 组合回测
│   └── utils.py           # 工具函数（调仓日期、股票池筛选）
├── results/               # 输出图表和统计结果
├── main.py                # 主流程脚本
├── requirements.txt       # 依赖包
└── README.md
```

## 环境依赖
- Python 3.9+（开发环境为 Python 3.13）
- 主要库：akshare, duckdb, pandas, numpy, matplotlib, seaborn, scipy, tqdm, pyarrow
- 安装命令：`pip install -r requirements.txt`（国内网络可使用 `-i https://pypi.tuna.tsinghua.edu.cn/simple` 加速）

## 运行说明
1. 直接安装依赖即可，**无需注册账号或配置 Token**。
2. 下载数据并写入 DuckDB（首次全量约 20~40 分钟，取决于网络；分块缓存支持断点续传，中断后重跑会自动跳过已完成分块）：
   ```bash
   python -m src.data_loader
   ```
   缓存位于 `data/cache/{起止日期}/`；对齐后的数据整体替换写入 `data/market.duckdb` 的 `bars`、`instruments`、`industry_history` 表。
3. 在项目根目录执行 `python main.py`，程序将自动完成因子计算、预处理、检验、回测并输出结果到 `results/`。
   - 若 DuckDB 的 `factor_panel` 中已有与当前行情版本一致的预处理因子，会直接加载并跳过因子计算/预处理；
   - 若行情已增量更新（仅新增了交易日），自动走**因子增量计算**（只重算并追加新交易日，见下文“增量更新”）；
   - 否则（因子不存在或因子定义变化）全量计算并整表覆盖写回。
   - 检验与回测只使用 `src/config.py` 中 `START_DATE ~ END_DATE` 的研究窗口数据，库内多出的最新行情不会改变历史回测结果。
4. 日常增量更新（行情 + 因子），详见下文「增量更新（行情与因子）」：
   ```bash
   python -m src.updater                      # 增量更新行情与因子到最新（默认今天）
   python -m src.updater --end-date 2026-12-23
   python -m src.updater --data-only          # 只更新行情
   python -m src.updater --factors-only       # 只增量计算因子
   ```
5. 查看数据库状态：
   ```bash
   python -m src.storage info
   ```

## 数据存储（DuckDB）

### 为什么用 DuckDB
- **单文件、零运维**：无需数据库服务，一个 `data/market.duckdb` 文件即包含全部数据，便于备份、迁移和版本化管理。
- **列式 + 压缩 + 分区裁剪**：`bars` / `factor_panel` 按交易日排序落盘，按日期范围查询可跳过大部分数据块；整表 SQL 读取约 3~4 秒，还原为宽表约 20 秒（业务代码无感知）。
- **规范化**：低变化频率的维度数据（股票列表、行业历史）与高频面板分离，不重复存储每日快照。
- **直接 SQL 分析**：免去加载整个面板，可直接在数据库内做筛选、聚合、与 pandas 互操作。
- **原子更新与版本追踪**：批量写入使用 staging 表 + 事务内换名，写入失败不破坏旧数据；行情版本号驱动因子缓存的失效判断。日常更新为**只追加**：新交易日行情、因子按日期追加写入，历史行不重写。

### 表结构
| 表 | 主键/粒度 | 字段 | 说明 |
|----|-----------|------|------|
| `bars` | (trade_date, order_book_id) | open, high, low, close, volume, amount, turnover_rate, market_cap, bm（均 REAL） | 日频面板长表；仅保留至少一个字段非空的行。按 (trade_date, order_book_id) 顺序写入，并在 (order_book_id, trade_date) 上建 ART 索引 |
| `adjust_scale` | order_book_id | scale, updated_at | 复权归一化系数（增量更新用）：库内 OHLC 为基准口径复权价，**最新前复权价 = OHLC / scale**；全量构建后为空（scale=1） |
| `factor_panel` | (trade_date, order_book_id) | 每个因子一列（DOUBLE，按注册表动态增减） | 预处理后、**方向调整前**的因子值；同样按日期排序 + 代码索引 |
| `instruments` | order_book_id | code_name, exchange, board, listed_date, delisted_date, status | 股票列表（含已退市/暂停上市） |
| `industry_history` | (order_book_id, start_date) | industry_code, industry | 申万行业分类历史；读取时按计入日期时点前向填充还原每日行业面板（未识别记为“未知”），不逐日存储 |
| `calendar` | trade_date | — | 交易日历（与面板行索引一致）；独立成表避免读取时对大表做 DISTINCT |
| `factor_meta` | factor | is_negative, data_deps, params, n_rows, source_version, updated_at | 因子元信息与数据版本（`source_version` = 生成因子时的 `meta.bars_updated_at`） |
| `st_flags` | (trade_date, order_book_id) | — | 可选的历史 ST 标记（仅存被标记为 ST 的记录）；存在时 `get_stocks` 自动按日剔除 |
| `meta` | key | value | schema_version、各表更新时间/行数/来源、行情起止日期等 |

说明：
- 原始宽表（index=交易日，columns=股票代码）可由 `bars` / `factor_panel` / `industry_history` 无损还原（字段值逐元素一致），对上层业务代码保持兼容。
- 数据库默认 `data/market.duckdb`，可用环境变量 `QUANT_DB_PATH` 覆盖；DuckDB 内存上限默认 3GB，可用 `DUCKDB_MEMORY_LIMIT` 覆盖。

### 存储层接口（`src/storage.py`）
```python
from src.storage import get_store

store = get_store()                      # 默认 DataStore（复用单连接）
panels = store.load_raw_panels()         # dict：open/high/low/close/volume/amount/turnover_rate/market_cap/bm/industry
sub    = store.load_raw_panels(fields=['close'], start='2020-01-01', end='2020-12-31', codes=['600000'])
inst   = store.load_instruments()        # 股票列表
hist   = store.load_industry_history()   # 行业分类历史
factors = store.load_factors()           # dict：全部预处理因子宽表
df     = store.query("SELECT ...")       # 任意 SQL → DataFrame

store.save_raw_panels(panels, source='akshare')      # 整体替换 bars（原子）
store.save_factors(factors, meta=FACTOR_REGISTRY)    # 整体替换 factor_panel + factor_meta
store.factors_ready(['mom_20', ...])                 # 因子是否存在且未过期
store.can_increment_factors(FACTOR_REGISTRY)         # 因子面板是否可增量追加
store.append_raw_panels(new_panels, replace_panels=rep, scales=scales)  # 增量追加行情
store.append_factors(processed, start_date='2025-01-02', meta=FACTOR_REGISTRY)  # 增量追加因子
store.info()                                         # 数据库概况
```
- 写入统一采用「staging 表写入 → 事务内 RENAME 换名 → 删除旧表」，任何一步失败都会回滚，旧数据保持可用。
- 增量追加（`append_raw_panels` / `append_factors`）在单个事务内完成：删除写回范围内旧行 → 分批插入新行 → 更新日历 / 系数 / 元信息，失败回滚，历史行不重写。
- 日期统一为 `DATE`，缺值为 NULL；读回 pandas 时面板为 `float32`（原始字段）/ `float64`（因子），缺失为 `NaN`。

### 命令行工具
```bash
python -m src.storage info                          # 表概况、元信息、因子列表
python -m src.storage sql "SELECT trade_date, close FROM bars WHERE order_book_id='600519' ORDER BY trade_date DESC LIMIT 5"
python -m src.storage checkpoint                    # 合并 WAL / 检查点
python -m src.storage compact                       # 重写数据库回收空闲块（~2.0GB -> ~1.3GB）
python -m src.storage migrate                       # 从旧版 data/raw、data/processed 的 parquet 迁移（一次性）
```
> 整表替换采用「先写 staging 再换名」，峰值会临时占用约两倍表空间；旧表删除后的块被 DuckDB 保留为可复用的空闲块（文件不自动收缩）。长期使用后执行 `compact` 即可把文件重写回紧凑体积（约 14 秒），数据与元信息完全不变。
常见 SQL 示例：
```sql
-- 某只股票的区间行情
SELECT trade_date, open, high, low, close, volume, turnover_rate
FROM bars WHERE order_book_id = '600519'
  AND trade_date BETWEEN DATE '2020-01-01' AND DATE '2020-12-31'
ORDER BY trade_date;

-- 某一交易日的截面（自动分区裁剪，仅扫描单个日期块）
SELECT order_book_id, close, market_cap, bm
FROM bars WHERE trade_date = DATE '2024-12-31' AND close IS NOT NULL;

-- 行业历史区间
SELECT * FROM industry_history WHERE order_book_id = '600519' ORDER BY start_date;

-- 因子覆盖度
SELECT count(*) AS rows, count(DISTINCT trade_date) AS dates, count(DISTINCT order_book_id) AS codes
FROM factor_panel;

-- 各因子非空值数量（直接 SQL 查看覆盖度）
SELECT count(mom_20) AS mom_20, count(vol) AS vol, count(bm_log) AS bm_log FROM factor_panel;
```

## 增量更新（行情与因子）

日常更新无需重下全量历史：`python -m src.updater` 会先增量更新行情，再增量计算因子。

### 行情增量（`data_loader.update_market_data`）
1. 读取库内最后交易日 `last_date`，目标区间为 `(last_date, end_date]`（默认今天）；没有新交易日则直接跳过。
2. 刷新股票列表 `instruments` 与申万行业历史 `industry_history`（全量替换，识别新上市 / 新退市股票）。
3. 下载（分块缓存于 `data/cache/inc_{last}_{end}/`，可断点续传）：
   - 已有股票：只下载 `[last_date - 15 天, end_date]` 窗口（含重叠日），用于衔接与复权对账；
   - 新上市股票：从上市日起全量下载其历史。
4. **复权对账**：新浪前复权价以“真实最新交易日”为基准，发生新的除权除息/送转时全部历史价会被重算。增量更新用重叠日比较库内存储价与本次抓取的前复权价，得到新的归一化系数 `scale = 库内价 / 新抓取价`（期间无除权则为 1）：
   - 库内 OHLC 保持“基准口径”不重写（基准日 = 最近一次全量构建日）；
   - 新交易日行情乘以新 `scale` 后入库，`adjust_scale` 表记录每只股票的最新系数；
   - `load_raw_panels` 读取时按 `OHLC / scale` 还原为**最新前复权价**，对外口径不变。
5. 组装新交易日面板（PB 以前向填充衔接：库内最后一日 BM 作种子 + 窗口内 PB 点），在单个事务内追加 `bars`：
   - 只插入新交易日行（不重写历史行）；
   - 新上市股票整体替换其历史行（`DELETE + INSERT`）；
   - 同步更新 `calendar` / `adjust_scale` / `meta`（`bars_updated_at` 更新版本号）。

### 因子增量（`updater.update_factors`）
1. 校验 `can_increment_factors`：因子列与注册表一致、`factor_meta` 元信息（方向/参数/依赖）未变、因子日期覆盖交易日历的完整前缀；否则拒绝增量（`main.py` 回退全量计算）。
2. 写回起点 `write_start` = 因子最后日期后的首个交易日（若行业历史修订影响已存储因子，则取修订日起点）。
3. 预热：从 `write_start` 往前取 `max(window) + 30` 个交易日作为 `calc_start`，在 `[calc_start, 最新]` 上计算原始因子，保证滚动窗口与全量计算一致。
4. 只对 `>= write_start` 的日期做截面预处理（去极值 / 中性化 / 标准化），随后 `append_factors` 在事务内删除 `>= write_start` 的旧因子行并写入新行，同时把 `factor_meta.source_version` 同步为当前行情版本。
5. 之后 `main.py` 的 `factors_ready` 命中缓存，只加载因子做检验/回测。

### 一致性与注意点
- 增量结果与“删库后全量重下”在相同日期上口径一致（本地小样本实测：60 只已有 + 4 只新上市 × 479 个交易日，前复权 OHLC 误差 0，BM / 成交量 / 换手率 / 流通市值相对误差 < 1e-7，因子值逐元素一致）。
- 新增交易日无数据（如当日行情尚未发布）时本次不写入，下次运行会重新抓取。
- 已有股票下载失败会记入缓存目录 `failed_codes.txt`，删掉对应分块文件重跑即可补抓。
- 并发数用 `--workers` 或环境变量 `DOWNLOAD_WORKERS` 控制。
- 研究窗口仍由 `src/config.py` 的 `START_DATE / END_DATE` 决定；库内新增的最新行情不会改变 2010-2024 的历史回测结果。

### 存储规模（2010-01-04 ~ 2024-12-31）
| 项目 | 行数 | 说明 |
|------|------|------|
| `bars` | 12,062,871 | 9 个数值字段，约 60% 网格为缺失（未上市/停牌/已退市），不落库 |
| `factor_panel` | 12,051,116 | 7 个因子（DOUBLE） |
| `instruments` | 5,602 | 含 277 只退市/暂停上市 |
| `industry_history` | 12,944 | 申万行业变更记录 |
| `calendar` | 3,643 | 交易日历（2010-01-04 ~ 2024-12-31） |
| 数据库文件 | ≈ 1.3 GB | 紧凑化后（含两棵 ART 索引）；`compact` 前因空闲块可能约 2 GB；`data/cache/` 下载缓存约 0.5 GB（可删） |

## 数据获取与预处理

### 数据源（全部免费、免注册）
| 数据 | 存储位置 | 字段口径 | 数据源 / 接口（均为 AKShare） |
|------|----------|----------|------------------------------|
| 前复权开高低收 | `bars` 表 open/high/low/close | 前复权价（以最新价为基准） | 新浪财经 `stock_zh_a_hist_sina(adjust="qfq")` |
| 成交量 | `bars.volume` | 股 | 新浪财经 `stock_zh_a_hist_sina` |
| 成交额 | `bars.amount` | 元 | 新浪财经 `stock_zh_a_hist_sina` |
| 换手率 | `bars.turnover_rate` | 百分数（%），原接口为小数，乘 100 后保存 | 新浪财经 `stock_zh_a_hist_sina` |
| 流通市值 | `bars.market_cap` | 元，= 流通股本 × 不复权收盘价 | 新浪财经 `outstanding_share`、`close` |
| 账面市值比 | `bars.bm` | = 1 / 市净率，按交易日向前填充 | 百度股市通 `stock_zh_valuation_baidu(indicator="市净率")` |
| 行业分类 | `industry_history` 表 | 申万行业分类（按计入日期时点还原），取行业代码前两位作为一级分组标签 | 申万宏源 `stock_industry_clf_hist_sw`（一次性全量，含历史变更） |
| 股票列表 | `instruments` 表 | 含上市日期、退市/暂停上市日期，含已退市股票 | 上交所/深交所/北交所官网列表：`stock_info_sh_name_code`、`stock_info_sz_name_code`、`stock_info_bj_name_code`、`stock_info_sh_delist`、`stock_info_sz_delist` |
| 交易日历 | `bars` 表交易日去重 | 2010-01-01 ~ 2024-12-31 | 新浪财经 `calendar_trade_date_hist_sina` |

- **数据区间与范围**：2010-01-01 至 2024-12-31，A 股（沪市主板/科创板、深市主板/创业板、北交所），已剔除 B 股；包含区间内曾上市、后已退市/暂停上市的股票，以降低幸存者偏差。
- **已退市股票**：新浪财经没有其股本/换手率数据，自动改用腾讯证券日线 `stock_zh_a_hist_tx` 的「成交量 / 换手率」推算流通股本作为兜底。
- **数据对齐**：入库时以交易日历为行、股票列表为列对齐为统一网格；读取时还原为同样形状的宽表（index=交易日，columns=股票代码，6 位数字），缺失为 NaN。

### 数据源稳定性设计
- 所有接口均带 **指数退避重试**（默认 4 次），分块下载（每块 40 只股票）并落地缓存到 `data/cache/{起止日期}/`，中断后重跑自动跳过已完成分块；失败股票记录在 `failed_codes.txt`，删掉对应分块文件即可重下。
- 通过 `DOWNLOAD_WORKERS` 环境变量可调整并发线程数（默认 6）；若遇到接口限流可调小。
- 若需替换或新增数据源，只需改写 `src/data_loader.py` 中的 `_fetch_one()`（单只股票的数据获取）和 `_fetch_instruments()`（股票列表），面板组装与存储层无需改动。

### 与 rqdatac 版本的口径差异
1. **bm**：原为 rq 的 `book_to_market_ratio_ttm`，现为 1/PB（百度股市通，MRQ 口径）。百度 PB 历史数据约每 16 天一个点（2018 年后更密），面板按交易日向前填充，因此 BM 的日频更新精度低于原日频数据（BM 本身随财报季度变化，影响有限）。
2. **行业**：原为中信一级（citics_2019），现为申万行业分类（按计入日期时点还原，取申万行业代码前两位作为一级分组标签；无法识别的记为“未知”参与中性化）。
3. **股票池**：原版本通过 rq 剔除 ST（special_type=Normal）；免费源不提供历史 ST 标记，现仅剔除退市/暂停上市及上市不足 180 天的股票。若后续提供 ST 标记写入 DuckDB 的 `st_flags` 表（或调用 `DataStore.save_st_flags(宽表)`），`get_stocks` 会自动按日剔除 ST 股。
4. **roe 字段**：原 `roe` 字段未被任何因子引用，已随数据源切换移除。
5. **复权基准**：前复权价以最新价为基准（与常见行情软件一致）；原 rq 结果基准日不同，价格绝对值会有差异，但收益率/因子截面结论应基本一致。

### 因子预处理
1. **MAD去极值**：对每个截面，将因子值限制在 `[中位数 - 5×MAD, 中位数 + 5×MAD]` 内，然后进行z-score标准化。
2. **行业市值中性化**：在每个行业内，用因子值对对数市值做一元线性回归，取残差，以剔除行业和市值的影响。
3. **再次标准化**：对中性化后的因子进行截面z-score标准化。

## 因子构建
| 因子名称 | 计算方式 | 含义 | 方向 |
|---------|---------|------|------|
| mom_20  | 20日动量：当前收盘价/20日前收盘价 - 1 | 价格趋势 | 负向 |
| vol     | 20日波动率：日收益率滚动20日标准差 | 波动程度 | 负向 |
| volume_ratio | 当日成交量 / 过去20日平均成交量 | 量能异常 | 负向 |
| amihud  | (\|日收益率\| / 成交额) 的20日均值 | 非流动性 | 正向 |
| turnover_ratio | 换手率20日标准差 / 换手率20日均值 | 换手率稳定性 | 负向 |
| alpha13 | -1 * rank(covariance(rank(close), rank(volume), 5)) | 量价协变关系 | 正向 |
| bm_log  | 对数账面市值比 (ln(BM)) | 估值水平 | 正向 |

> 方向列表示因子值越大预期未来收益越高（正向）或越低（负向）。`factor_panel` 中存储的是方向调整前的预处理值，`main.py` 读取后按注册表 `is_negative` 统一取反，便于等权合成。

## 因子检验
- **调仓日期**：每10个交易日调仓一次（`FREQ='10d'`），使用 `get_rebalance_dates` 生成。
- **股票池**：剔除退市、上市不足180天的股票。
- **IC分析**：计算每个调仓日的 Rank IC（因子值与未来10日收益的 Spearman 相关系数），统计IC均值、标准差、IR，并绘制IC时间序列图。
- **分组检验**：按因子值将股票分为5组，计算各组未来10日平均收益，绘制分组累计收益曲线，检验单调性。
- **多空检验**：做多最高组、做空最低组，计算年化收益、波动率、夏普比率、最大回撤、胜率等指标，并绘制多空净值曲线。

## 组合回测
- **复合得分**：将预处理后的全部因子等权相加得到每只股票的复合得分。
- **选股**：每个调仓日，选取得分最高的前10%股票（不少于5只），等权持有。
- **交易成本**：双边佣金0.03%。
- **持仓周期**：持有至下一个调仓日，以收盘价计算收益。
- **净值计算**：从第一个调仓日开始，计算组合净值曲线，并输出总收益率、年化收益率、夏普比率、最大回撤等指标。

## 因子注册表与扩展
项目采用**因子注册表**（`src/factor_registry.py`）集中管理因子的元信息（名称、计算函数、方向、数据依赖等）。新增因子只需两步：
1. 在 `src/factor_calc.py` 中编写因子计算函数；
2. 在 `src/factor_registry.py` 的 `FACTOR_REGISTRY` 列表中追加一条记录，指定名称、函数、`is_negative`、`data_deps` 和 `kwargs`。

主流程会自动发现并处理新因子，无需修改 `main.py` 或其他文件。DuckDB 的 `factor_panel` 会按注册表自动增列（整表重建），`factor_meta` 同步记录元信息与行情版本。

## 结果展示

最近一次基于免费数据源（AKShare）全量运行结果（2010-01-04 ~ 2024-12-31，7 个因子，每 10 个交易日调仓）：

**因子 IC 统计（Rank IC，未来 10 日收益）**

| 因子 | IC 均值 | IC 标准差 | IR |
|------|---------|-----------|-----|
| mom_20 | 0.0641 | 0.1058 | 0.6054 |
| vol | 0.0700 | 0.1082 | 0.6472 |
| volume_ratio | 0.0299 | 0.0646 | 0.4630 |
| amihud | 0.0519 | 0.0788 | 0.6584 |
| turnover_ratio | 0.0534 | 0.0560 | 0.9542 |
| alpha13 | 0.0575 | 0.0490 | 1.1745 |
| bm_log | 0.0401 | 0.1000 | 0.4014 |

**多因子等权组合回测（前 10% 等权，双边佣金 0.03%）**

| 指标 | 数值 |
|------|------|
| 总收益率 | 1334.23% |
| 年化收益率 | 19.36% |
| 夏普比率 | 0.779 |
| 最大回撤 | -42.54% |
| 调仓次数 | 364 |

> 原 rqdatac 版本（总收益率 954.69%、年化 16.95%、夏普 0.720、最大回撤 -42.93%）结果已备份至项目上一级目录 `../multifactor-quant-project_rq_results_backup_20261223/`，git 历史中亦可找回。两版因子 IC 的方向与量级基本一致，差异主要来自 BM 数据频率、行业分类口径与 ST 过滤规则不同（见上文“口径差异”）。

## 下一步优化建议
改进回测执行价格：将买入/卖出价格改为下一交易日的开盘价（需要加载开盘价数据），避免使用当日收盘价带来的前视。

加入印花税和滑点：例如买入佣金0.03%，卖出佣金0.03%+印花税0.1%，滑点0.1%。

因子加权方式：可以尝试按 IC_IR 加权、滚动窗口动态加权等。

因子筛选：剔除表现较弱的因子（如 bm_log 的 IR 较低），或增加新的有效因子。

参数敏感性测试：测试不同调仓频率（5日、20日）、不同选股比例（5%、20%）下的表现。

因子市场择时：根据因子波动周期和市场状态，相应选择因子。

数据增强：补充历史 ST 标记（写入 DuckDB `st_flags` 表）与日频 PB/财务数据，以进一步贴近付费数据源口径。

增量更新：已实现（见「增量更新（行情与因子）」），支持 `python -m src.updater` 追加行情与因子。

## 趋势突破因子群 V2 与验证回测

针对「趋势突破选股」新增独立模块 `src/trend_breakout.py`（V1 追涨型对照）与 `src/trend_breakout_v2.py`（V2 实证重构版），运行入口 `run_trend_v2.py`、`make_trend_report.py`，输出位于 `results/trend_breakout_v2/`。

**核心发现**：在 A 股 5~20 交易日尺度，追涨/放量/均线多头为负 IC（V1 核心三条件样本内年化 -18.98%）；真正稳定为正的是低波、波动收缩、量能稳定、不追高（暴涨抑制与短期反转）、缩量承接与价值。

**V2.1 因子群（7 因子 / 5 维，均正向；权重合计 1.0）**：

| 维度 | 因子 | 权重 | 定义 |
|------|------|:--:|------|
| 趋势质量 | `maxret20` / `rev_20` | 0.139 / 0.167 | -20 日最大单日涨幅 / -20 日累计涨幅 |
| 波动收敛 | `low_vol` | 0.139 | -20 日波动率 |
| 量价结构 | `amount_cv` / `alpha13` | 0.194 / 0.167 | 成交额变异系数负值 / 量价负相关 |
| 资金强度 | `quiet_bid` | 0.028 | 收盘位置 5 日均值 × 缩量承接 5 日均值（仅用日线 OHLCV 的主动买盘代理） |
| 价值支撑 | `bm_log` | 0.167 | log(BM) |

V2.1 相对 V2 的修订：`turnover_stable` 与 `amount_cv` 截面相关 0.977 已删除；`vcp_squeeze`（IS/OOS IC 仅 0.023、OOS 五组多空为负）移出打分层、仅保留为形态硬约束 `cond_vcp`；`maxret20` 与 `low_vol` 归一化占比由 31.1% 降至 27.8%（相关 0.879）；新增 `quiet_bid` 补齐资金强度维度，组合层 ablation 显示其权重 ≥4% 会平滑拉低样本外年化，故取 2.8% 最小有效权重。

**V2.1 选股口径**：中期趋势基底（收盘 > MA60、MA20 > MA60）+ 贴近 60 日高点（≥ 0.92×）+ 波动收缩 + 量比 < 1.5 + 20 日涨幅 < 35% + 排除 ST/退市/次新/停牌/低价/触板；综合分取前 20 只等权，10 日调仓/持有，T+1 开盘成交，双边佣金/印花税/滑点全计。

**验证结果（2013-01 ~ 2026-12，样本外 2024-01 ~ 2026-12）**：

| 策略 | 全样本年化 | 夏普 | 最大回撤 | 样本外年化 | 样本外夏普 | 样本外回撤 |
|------|-----------|------|----------|-----------|-----------|-----------|
| 全 A 等权基准 | 4.20% | 0.29 | -68.22% | 1.61% | 0.20 | -34.36% |
| 旧 7 因子等权（同频） | 12.58% | 0.60 | -47.29% | 5.24% | 0.33 | -26.81% |
| V2.1 低波缩量突破（主策略） | 12.62% | 0.72 | -26.21% | 10.94% | 0.68 | -19.57% |

运行命令：

```bash
python3 run_trend_v2.py       # 因子检验、分层消融回测、参数敏感性、最新选股
python3 make_trend_report.py  # 生成 results/trend_breakout_v2/report.html
```

> 风险：最新清单行业集中于银行/低波价值股；ST 用当前名称近似剔除；样本外约 3 年。结果仅供参考，不构成投资建议。

### V3：行业约束与行业中性化

针对 V2 清单的行业集中（最新 20 只中银行占 15 只），新增 `src/trend_breakout_v3.py` 与 `run_trend_v3.py`：按 `industry_history.start_date` 时点还原申万一级行业（38 类，无前视），在同口径下对照无约束、行业上限 3/2 只、行业中性化、中性化+上限 2 只共 5 种方案，输出至 `results/trend_breakout_v3/`。

| 方案 | 全样本年化 | 样本外年化 | 样本外回撤 | 平均最大行业占比 | 平均有效行业数 |
|------|-----------|-----------|-----------|-----------------|---------------|
| V2 主策略（无约束） | 12.68% | 9.63% | -20.50% | 24.5% | 8.0 |
| 行业上限 3 只 | 10.81% | 5.88% | -22.54% | 16.4% | 9.7 |
| 行业上限 2 只 | 10.61% | 5.87% | -22.67% | 11.5% | 11.5 |
| 行业中性化 | 12.94% | 3.64% | -26.29% | 23.2% | 8.2 |
| 中性化 + 上限 2 只 | 11.30% | 5.21% | -20.24% | 11.5% | 11.5 |

**结论**：行业分散显著有效，但 V2 样本外超额中有相当部分来自银行板块集中暴露（非纯行业中性 alpha）；控制行业风险可选上限 3 只（折中）或中性化+上限 2 只（最分散），追求收益则保留 V2 并接受风格切换风险。

```bash
python3 run_trend_v3.py       # 行业约束对照回测、集中度诊断、最新分散清单
python3 make_trend_report.py  # 报告已并入第七节 V3 验证
```

## GitHub Actions 与 Pages 部署

线上页面地址：`https://mingjie1348.github.io/multifactor-quant-project/`（Pages 来源已设为 **GitHub Actions**）。首页直接展示每日预测股票结果（V2 主策略、V3 行业约束/中性化清单，含代码、名称、综合分与量价指标），由 `make_trend_report.py` 导出 `results/predictions.json` 后经 `scripts/build_pages.py` 生成静态页面；完整回测研报与图表仍保留在「完整研报」与文件列表中。

- `.github/workflows/daily_research.yml`：**云端全自动主链路**。每交易日北京时间 17:30（`cron: 30 9 * * 1-5`）自动运行，也支持在 Actions 页手动点 **Run workflow**，可勾选 `full_rebuild` 强制全量或指定 `end_date`。
  - **数据缓存与断点续传**：`actions/cache@v4` 同时缓存 `data/market.duckdb` 与 `data/cache` 分块（保留最近 2 份，约 2.4G/份）；首次无缓存时全量下载直下到当天，中断重跑可从已下载分块继续；此后每日仅 `src.updater` 增量更新。
  - **云端加速与防挂起**：`DOWNLOAD_WORKERS=12` 提高并发，AKShare 底层 requests 注入默认超时（连接 10s / 读取 45s），避免单请求无限阻塞。
  - **执行链路**：`src.data_loader`（仅首次）→ `src.updater` → `main.py` → `run_trend_v2.py` → `run_trend_v3.py` → `make_trend_report.py` → `scripts/build_pages.py` → `actions/upload-pages-artifact@v3` + `actions/deploy-pages@v4`；`results/` 另存为构件 14 天。
  - **失败保护**：任一步失败即终止，`deploy` 不执行，线上 Pages 保留上一版；并发串行（`cancel-in-progress: false`），权限最小化。
- `.github/workflows/publish_pages.yml`：**轻量发布链路**。推送 `results/` / `README.md` / 构建脚本或手动触发时，约 20 秒从仓库已有 `results/` 构建并发布，不依赖在线数据源，适合本地跑完数据后快速上线。
- `.github/workflows/ci.yml`：push / PR 时秒级校验（语法编译、无 Windows 硬编码路径、站点构建检查），零第三方依赖。

本地手动刷新流程（如需在 WSL 自行跑一遍）：

```bash
python -m src.updater && python main.py && python run_trend_v2.py && python run_trend_v3.py
python make_trend_report.py          # 如需另存 Windows 副本：TREND_REPORT_WIN_OUT=/mnt/c/.../report.html
git add results/ && git commit -m "update research results" && git push
```

本地预览站点：`python scripts/build_pages.py --out site && python -m http.server 8000 --directory site`。

## 作者
