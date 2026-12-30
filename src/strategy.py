"""
A股低波缩量突破主策略（V3.2，唯一正式策略）
============================================
仅保留经过样本内（2013~2023）定参、样本外（2024+）验证有效的因子与形态条件：

因子群（8 个正向因子 / 6 大打分维度，按 rank-z 加权合成综合分）：
  趋势质量  : maxret20（-20日最大单日涨幅，抑制暴涨透支）、rev20（-20日涨幅）
  波动结构  : low_vol（-20日日收益标准差）
  尾部风险  : skew20（-20日日收益偏度，剔除「彩票型」暴涨暴跌个股）
  量价结构  : amount_cv（-成交额20日变异系数）、vp_corr5（价量秩相关 5 日均值）
  资金强度  : quiet_bid（收盘位置 × 缩量承接，仅用日线 OHLCV 的主动买盘代理）
  价值支撑  : bm_log（log 账面市值比 BM）

维度命名空间（三套体系互不混用）：
  score_dim_*      : 打分层 6 维，见 SCORE_DIMENSIONS
  resonance_dim_*  : 共振分级 3 维，见 RESONANCE_DIMENSIONS
  rule_dim_*       : 条件/硬约束层维度，见 RULE_DIMENSIONS

V3.1 权重机制（替代 V3.0 固定权重）：
  每个调仓日 T，仅使用 T 时点已到期的历史 10 日持有 Rank IC（T+1 开盘买入 → T+11 开盘卖出，
  到期日 ≤ T 才可用）估计因子权重：
      ICIR_i = mean(IC_i) / std(IC_i)
      raw_w_i = max(ICIR_i, 0)
      权重 = raw_w 归一化，单因子不超过 max_weight（主策略 25%，成长策略 15%）
  回看最近 window=36 个已到期观测且最少 min_periods=24 期；不足 24 期按等权预热；
  若某期全部 ICIR 非正则回落等权。权重每期重算，不使用任何未来信息。

V3.2 财务质量硬过滤（按财报公告日 point-in-time 生效，替代未来函数式财务筛选）：
  对每个调仓日 T，仅使用公告日 notice_date < T（公告后次一交易日起生效）的最新一期财报，
  要求归母净利润 > 0（非亏损）且年化 ROE ≥ min_annualized_roe（默认 0，即 ROE 为正）；
  年化 ROE = 报告期加权 ROE × 年化系数（Q1×4 / H1×2 / Q3×4/3 / 年报×1）；
  若最近有效财报的报告期距 T 超过 max_report_age_days（默认 540 天）或从未披露财报，
  视为不满足硬过滤（剔除）。主策略启用（可在 FIN_CFG 调整阈值，如 5%/7%）；成长策略
  经同口径 PIT 对照验证会明显削弱样本内收益与风险调整表现，故暂不启用（GROWTH_FIN_CFG.enabled=False）。
  财报数据来源：东方财富业绩报表 RPT_LICO_FN_CPD 的 NOTICE_DATE（公告日），
  逐报告期写入 DuckDB financials 表；公告日严格早于信号日 T，杜绝未来信息。
  注：财务数值为最新披露口径快照，历史修正稿可能带入轻微重述误差（见报告风险提示）。

形态硬约束（vcp_squeeze 归入 CONSTRAINT_FIELDS，仅作形态约束，不参与打分）：
  中期趋势基底（close > MA60 且 MA20 > MA60）
  + 贴近 60 日高点（≥ 0.92×）+ 波动收缩 + 不追高（量比 < 1.5、20 日涨幅 < 35%）
  + 股票池过滤（沪深 A 股，含主板 / 中小板 / 创业板 / 科创板，排除北交所；非 ST/退市、
    上市≥180 天、成交额≥5000 万、价≥2 元、剔除涨停）
  + BM ≥ 池中位数 → 综合分 Top 10 等权持有。
  波动门槛按<b>同板块中位数</b>比较（board_rel_high_vol=True，即要求 σ20 高于同板块
  中位数，与 low_vol 打分奖励低波形成「相对高波 + 波动收缩」组合）：中小板 / 创业板
  波动天然高于主板，用全市场中位数会系统性压低其入选；同板块比较保留至今。

交易与回测口径（杜绝前视偏差）：
  T 日收盘用 T 日及之前数据计算因子与信号；T+1 日开盘成交；持有 hold 个交易日；
  买入成本 = 佣金 0.03% + 滑点 0.05%；卖出成本 = 佣金 0.03% + 印花税 0.05% + 滑点 0.05%。

风控择时（crash circuit breaker）：
  主策略在调仓日检查全 A 等权基准指数近 timing_window(20) 日涨跌幅：
  ≥ timing_drop_threshold(-10%) 则正常开新仓；跌破 -10% 则本期不新开仓（空仓观察）。
  极端急跌择时可避开系统性踩踏（当前样本：无择时 15.65% / 夏普 0.84 / 回撤 -28.40% →
  含择时 16.20% / 0.88 / -26.40%，样本外回撤 -16.90% → -14.39%），
  同时保留主策略在常态下跌市的低波防御 alpha。

历史：V3.0 相对 V2.1 的增强（固定权重阶段，同口径 IS/OOS 双重验证）：
  - 加入 skew20（权重 15%）：IS IC +0.0427 / IR 0.53，OOS IC +0.0395 / IR 0.57，
    与原有因子平均 |Spearman| 相关仅 0.257；
  - 持仓由 Top20 收敛至 Top10（提高选股集中度与单票 alpha 含量）；
  - 全样本年化 12.62% → 15.29%，夏普 0.72 → 0.82，最大回撤 -26.21% → -26.18%；
    样本外年化 10.94% → 13.85%，夏普 0.68 → 0.82，样本外回撤 -19.57% → -20.30%。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd

try:
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore
except ImportError:
    sys.path.insert(0, __file__.rsplit('/', 2)[0])
    from src.config import DB_PATH, RESULTS_DIR
    from src.storage import DataStore

START_EVAL = '2013-01-01'
IS_END = '2023-12-31'
OOS_START = '2024-01-01'

SHANGHAI_SZHEX_PREFIX = ('000', '001', '002', '003', '300', '301', '302',
                         '600', '601', '603', '605', '688', '689')

# 板块识别（002/003 原中小板；300/301/302 创业板；688/689 科创板；主板含 000/001/600/601/603/605）
BOARD_PREFIX = {
    '科创板': ('688', '689'),
    '创业板': ('300', '301', '302'),
    '中小板': ('002', '003'),
    '主板': ('000', '001', '600', '601', '603', '605'),
}


def board_of(codes) -> pd.Series:
    """按证券代码前缀返回所属板块（主板 / 中小板 / 创业板 / 科创板 / 其他），保留原索引。"""
    if isinstance(codes, pd.Series):
        idx = codes.index
    elif isinstance(codes, pd.Index):
        idx = codes
    else:
        idx = pd.Index(list(codes))
    s = pd.Series(idx.astype(str), index=idx)
    out = pd.Series('其他', index=idx, dtype='object')
    for name in ('科创板', '创业板', '中小板', '主板'):
        out[s.str.startswith(BOARD_PREFIX[name])] = name
    return out

# ---------------------------------------------------------------------------
# 维度命名空间：三套体系同名异义问题通过内部键前缀彻底隔离，展示层仍用中文 label
# ---------------------------------------------------------------------------
SCORE_DIMENSIONS = {
    'score_dim_trend_quality':    {'label': '趋势质量', 'desc': '抑制暴涨透支与追高'},
    'score_dim_vol_structure':    {'label': '波动结构', 'desc': '20 日收益波动水平（打分奖励低波，硬约束要求相对高波）'},
    'score_dim_tail_risk':        {'label': '尾部风险', 'desc': '剔除彩票型暴涨暴跌个股'},
    'score_dim_pv_structure':     {'label': '量价结构', 'desc': '成交额稳定性与价量秩相关'},
    'score_dim_capital_strength': {'label': '资金强度', 'desc': '日线 OHLCV 主动买盘代理'},
    'score_dim_value_support':    {'label': '价值支撑', 'desc': '账面市值比估值支撑'},
}
RESONANCE_DIMENSIONS = {
    'resonance_dim_technical': {'label': '技术维', 'desc': '趋势基底 + 贴近前高'},
    'resonance_dim_pv':        {'label': '量价维', 'desc': '波动收缩 + 不追高'},
    'resonance_dim_value':     {'label': '价值维', 'desc': 'BM 中位数以上'},
}
RULE_DIMENSIONS = {
    'rule_dim_trend':     {'label': '技术趋势', 'desc': 'MA60 趋势基底 + 贴近 60 日高点'},
    'rule_dim_vol':       {'label': '量能 / 波动', 'desc': 'VCP 收缩 + 同板块相对波动 + 量比'},
    'rule_dim_tail':      {'label': '尾部风险', 'desc': 'skew20 打分（无独立硬门槛）'},
    'rule_dim_no_chase':  {'label': '不追高', 'desc': '20 日涨幅与最大单日涨幅上限'},
    'rule_dim_capital':   {'label': '资金强度', 'desc': 'quiet_bid 打分（无独立硬门槛）'},
    'rule_dim_value':     {'label': '估值 / 质量', 'desc': 'BM 打分 + 共振分级'},
    'rule_dim_exclude':   {'label': '排除条件', 'desc': 'ST / 退市 / 次新 / 停牌 / 低价 / 低流动性 / 触板'},
    'rule_dim_financial': {'label': '财务质量', 'desc': '公告日前视隔离的盈利与 ROE 硬过滤'},
    'rule_dim_timing':    {'label': '风控择时', 'desc': '全 A 等权指数急跌熔断'},
}

# 纯约束字段：在 compute_factors 中计算，但不进入 FACTOR_GROUPS / IC / WF 权重
CONSTRAINT_FIELDS = ('vcp_squeeze',)
CONSTRAINT_META = {
    'vcp_squeeze': {
        'dim_key': 'rule_dim_vol', 'label': 'VCP 波动收缩',
        'formula': '1 - σ20(ret.shift(2)) / σ40(ret.shift(22))',
        'window': '20 / 40（各前移 2 日）', 'source': 'close(前复权)',
        'in_score': False, 'desc': '中期波动收缩形态，仅作硬约束（> 0）',
    },
}

# 因子元数据单一真源：README 因子表、研报因子表、summary.json factor_groups 均由本表派生
FACTOR_META = {
    'maxret20': {
        'dim_key': 'score_dim_trend_quality', 'label': '趋势质量',
        'desc': '-max(20日单日涨幅)，抑制暴涨/涨停透支',
        'formula': '-ret.rolling(20).max()', 'window': '20 日',
        'direction': '正向（对单日最大涨幅取负）', 'source': 'close(前复权)',
        'in_score': True, 'used_in_constraints': True,
        'constraint_note': 'cond_no_chase 要求 > -max_single_day_ret20',
    },
    'rev20': {
        'dim_key': 'score_dim_trend_quality', 'label': '趋势质量',
        'desc': '-20日累计涨幅，避免追高',
        'formula': '1 - close / close.shift(20)', 'window': '20 日',
        'direction': '正向（对 20 日涨幅取负）', 'source': 'close(前复权)',
        'in_score': True, 'used_in_constraints': True,
        'constraint_note': 'cond_no_chase 要求 20 日涨幅 < max_ret20',
    },
    'low_vol': {
        'dim_key': 'score_dim_vol_structure', 'label': '波动结构',
        'desc': '-20日日收益标准差',
        'formula': '-ret.rolling(20).std()', 'window': '20 日',
        'direction': '正向（对 σ20 取负）', 'source': 'close(前复权)',
        'in_score': True, 'used_in_constraints': True,
        'constraint_note': 'cond_vcp 要求 σ20 高于同板块中位数',
    },
    'skew20': {
        'dim_key': 'score_dim_tail_risk', 'label': '尾部风险',
        'desc': '-20日日收益偏度，剔除彩票型个股',
        'formula': '-ret.rolling(20).skew()', 'window': '20 日',
        'direction': '正向（对偏度取负）', 'source': 'close(前复权)',
        'in_score': True, 'used_in_constraints': False, 'constraint_note': '',
    },
    'amount_cv': {
        'dim_key': 'score_dim_pv_structure', 'label': '量价结构',
        'desc': '-20日成交额变异系数（量能稳定）',
        'formula': '-σ20(amount) / (μ20(amount) + 1e-8)', 'window': '20 日',
        'direction': '正向（对变异系数取负）', 'source': 'amount',
        'in_score': True, 'used_in_constraints': False, 'constraint_note': '',
    },
    'vp_corr5': {
        'dim_key': 'score_dim_pv_structure', 'label': '量价结构',
        'desc': '-(rank(close)×rank(volume)) 5日均值',
        'formula': '-(rank_c × rank_v).rolling(5).mean()', 'window': '5 日（截面秩）',
        'direction': '正向（对价量秩相关取负）', 'source': 'close / volume(前复权)',
        'in_score': True, 'used_in_constraints': False, 'constraint_note': '',
    },
    'quiet_bid': {
        'dim_key': 'score_dim_capital_strength', 'label': '资金强度',
        'desc': '收盘位置5日均值 × 缩量承接5日均值',
        'formula': 'mean5(close_pos) × mean5(-log((amount+1)/(前20日均额+1)))',
        'window': '5 日 / 20 日基准', 'direction': '正向',
        'source': 'close / high / low / amount',
        'in_score': True, 'used_in_constraints': False, 'constraint_note': '',
    },
    'bm_log': {
        'dim_key': 'score_dim_value_support', 'label': '价值支撑',
        'desc': 'log(账面市值比 BM = 1/PB)',
        'formula': 'log(bm.where(bm > 0))', 'window': '时点（PB 前向填充）',
        'direction': '正向', 'source': 'bm = 1/PB',
        'in_score': True, 'used_in_constraints': True,
        'constraint_note': 'cond_value 要求 ≥ 可交易池 BM 中位数',
    },
}
# 旧名 -> 新名映射：保证过渡期读取历史 results/*.csv 与旧 summary.json 不中断
FACTOR_NAME_ALIASES = {'rev_20': 'rev20', 'alpha13': 'vp_corr5'}
# 兼容视图：name -> (维度中文名, 说明)，供旧调用方按元组解包
FACTOR_GROUPS = {k: (v['label'], v['desc']) for k, v in FACTOR_META.items()}
FACTOR_NAMES = list(FACTOR_META)
FACTOR_DIM_KEYS = {k: v['dim_key'] for k, v in FACTOR_META.items()}

# 形态/交易硬门槛单一真源（原散落在 select_stocks / universe_at 中的魔数）
HARD_LIMITS = {
    'near_high_ratio': 0.92,      # 收盘 ≥ 近 60 日最高价 × 0.92
    'max_vol_surge': 1.5,         # 突破日量比上限
    'max_ret20': 0.35,            # 20 日涨幅上限
    'max_single_day_ret20': 0.085,  # 20 日内最大单日涨幅上限（等价于 maxret20 > -0.085）
    'limit_up_20cm': 0.195,       # 创业板 / 科创板涨停判定
    'limit_up_10cm': 0.095,       # 主板 / 中小板涨停判定
}

# 财务质量硬过滤（按财报公告日 point-in-time 生效）
FIN_CFG = {
    'enabled': True,             # 主策略启用硬过滤
    'min_annualized_roe': 0.0,   # 年化 ROE 下限（小数；0 表示 ROE 为正）；可调高如 0.05 / 0.07
    'max_report_age_days': 540,  # 最新有效财报报告期距信号日最大天数（约 18 个月）
    'require_positive_profit': True,  # 归母净利润 > 0（非亏损）
    # 可选扩展（默认 None 保持现行 F1 口径，详见 src/financial_scenarios.py）：
    #   'cash_ratio_min': 0.30 → 等价回测 S3_cash：仅叠加「经营现金流/归母净利 ≥ 30%」（金融豁免），
    #                             不额外收紧 ROE 与扣非占比（由 financial_quality_filter 保证口径一致）
    #   'scenario': {'mode': 'scenario', 'tightness': 1.0} → 启用行业×市值场景化阈值
    #               mode 可选 base/unified/industry/mcap/scenario/redflag/redflag_tier
    'cash_ratio_min': None,
    'scenario': None,
}
# 成长策略：同一 PIT 规则经样本内外对照会显著削弱成长池表现（亏损/低 ROE 成长股贡献大），暂不启用
GROWTH_FIN_CFG = {**FIN_CFG, 'enabled': False}

# Walk-Forward 滚动权重配置（主策略）
WF_CFG = {
    'method': 'icir',         # 因子权重 = 滚动 ICIR（mean(IC)/std(IC)）正部归一化
    'window': 36,             # 回看最近 36 个已到期调仓观测（约 1.5 年）
    'min_periods': 24,        # 至少 24 个已到期观测才启用动态权重（约 1 年）；不足则等权预热
    'max_weight': 0.25,       # 单因子权重上限（water-filling 再分配）
    'shrink': 0.0,            # 向等权收缩系数 λ∈[0,1]：w=(1-λ)·w_ICIR + λ·w_equal，再施加单因子上限
}

CFG = {
    'freq': 10,                # 每 10 个交易日（约双周）调仓
    'hold': 10,                # 持有 10 个交易日（T+1 开盘买，T+11 开盘卖）
    'max_stocks': 10,          # 综合分 Top 10 等权
    'min_stocks': 5,           # 核心候选不足 5 只则空仓
    'min_amount': 5e7,         # 成交额门槛 5000 万
    'min_price': 2.0,          # 剔除低价股
    'listed_days': 180,        # 上市满 180 天
    'exclude_limit_up': True,  # 剔除当日触板买不进的股票
    'buy_cost': 0.0008,        # 佣金 0.03% + 滑点 0.05%
    'sell_cost': 0.0013,       # 佣金 0.03% + 印花税 0.05% + 滑点 0.05%
    **HARD_LIMITS,             # near_high_ratio / max_vol_surge / max_ret20 / max_single_day_ret20 / limit_up_*
    'board_rel_high_vol': True,  # σ20 高于同板块中位数（避免系统性压低创业板/中小板）
    'market_timing': 'crash',  # 风控择时：crash=全A等权指数20日跌幅熔断；ma20=指数>MA20（成长策略用）
    'timing_window': 20,       # 择时回看窗口（20 个交易日）
    'timing_drop_threshold': -0.10,  # 急跌熔断阈值：20日涨跌幅 ≤ -10% 时本期不新开仓
}

# ---------------------------------------------------------------------------
# 成长板块策略（独立策略，与主策略共用因子/回测引擎，但股票池、持仓数与风控独立）
#   股票池：创业板（300/301/302）+ 中小板（002/003），仅限深市成长型板块；
#   持仓  ：综合分 Top 5 等权（成长池更小、单票 alpha 更集中，Top5 显著优于 Top10）；
#   择时  ：板块等权指数收盘 > 其 20 日均线时才开新仓，否则空仓（压制成长板块回撤）。
#   因子  ：沿用主策略 8 因子定义；权重在成长池内按同样的 Walk-Forward ICIR 规则滚动确定，
#          但单因子上限收紧至 15%，避免小样本下权重过度集中放大成长股回撤。
# ---------------------------------------------------------------------------
GROWTH_PREFIX = ('300', '301', '302', '002', '003')
GROWTH_WF_CFG = {
    **WF_CFG,
    'max_weight': 0.15,
}
GROWTH_CFG = {
    **CFG,
    'max_stocks': 5,
    'min_stocks': 5,
    'market_timing': 'ma20',   # 成长板块等权指数 > MA20 才开新仓
    'timing_window': 20,
}


def growth_pool(codes) -> pd.Series:
    """成长板块股票池（创业板 300/301/302 + 中小板 002/003），保留原索引。"""
    idx = codes.index if isinstance(codes, pd.Series) else pd.Index(codes)
    s = pd.Series(idx.astype(str), index=idx)
    return s.str.startswith(GROWTH_PREFIX).astype(bool)


def timing_signal(kind: str, index_nav: pd.Series, cfg: dict):
    """生成择时信号（T 日收盘可得，无前视）。

    返回 (timing_ok, trigger, ma)：
      kind='crash' : trigger = 指数近 window 日涨跌幅，timing_ok = trigger >= threshold（急跌熔断，跌破则本期空仓）
      kind='ma20'  : trigger = 指数点位，timing_ok = trigger > 其 MA(window)（趋势择时，成长策略用）
    """
    w = int(cfg.get('timing_window', 20))
    if kind == 'ma20':
        ma = index_nav.rolling(w).mean()
        return index_nav > ma, index_nav, ma
    if kind == 'crash':
        chg = index_nav.pct_change(w)
        thr = float(cfg.get('timing_drop_threshold', -0.10))
        return chg >= thr, chg, None
    raise ValueError(f'unknown market_timing: {kind}')


def load_panels(start='2012-01-01', end=None, db_path=None):
    """从 DuckDB 读取宽表面板（含前复权换算）。"""
    store = DataStore(db_path or DB_PATH)
    try:
        return store.load_raw_panels(start=start, end=end)
    finally:
        store.close()


def load_financials(db_path=None) -> pd.DataFrame:
    """从 DuckDB 读取财报数据（financials 表）。"""
    store = DataStore(db_path or DB_PATH)
    try:
        return store.load_financials()
    finally:
        store.close()


def financial_quality_table(fin: pd.DataFrame, dates, cfg: dict | None = None,
                            codes=None) -> pd.DataFrame:
    """按财报公告日 point-in-time 生成财务质量硬过滤布尔表（行=日期，列=股票代码）。

    规则（严格无前视）：
      - 对日期 T，只考虑公告日 notice_date < T 的财报（公告日次一交易日起生效）；
      - 取其中报告期 report_date 最新的一期（若同报告期有多条取最新公告日）；
      - 要求归母净利润 > 0（非亏损），且年化 ROE ≥ min_annualized_roe；
      - 年化系数：Q1×4、H1×2、Q3×4/3、年报×1；
      - 若报告期距 T 超过 max_report_age_days 或从未有有效财报 → 不通过（False）。
    注意：取最新报告期按 report_date 比较，而不是按 notice_date，避免补发/更正旧报告
    覆盖更新报告期的异常情况；旧报告仅在更新报告生效前有效。
    """
    c = dict(FIN_CFG)
    c.update(cfg or {})
    min_roe = float(c.get('min_annualized_roe', 0.05))
    max_age = int(c.get('max_report_age_days', 540))
    req_profit = bool(c.get('require_positive_profit', True))
    dts = pd.DatetimeIndex(sorted(pd.to_datetime(list(dates))))
    if codes is not None:
        all_codes = list(pd.Index(codes).astype(str))
    elif fin is not None and len(fin):
        all_codes = sorted(fin['order_book_id'].astype(str).unique())
    else:
        all_codes = []
    if fin is None or len(fin) == 0 or len(dts) == 0 or not all_codes:
        return pd.DataFrame(False, index=dts, columns=pd.Index(all_codes, dtype='object'))

    f = fin.dropna(subset=['order_book_id', 'report_date', 'notice_date']).copy()
    f['order_book_id'] = f['order_book_id'].astype(str)
    if codes is not None:
        f = f[f['order_book_id'].isin(set(all_codes))]
    season = f['report_date'].dt.month.map({3: 4.0, 6: 2.0, 9: 4.0 / 3.0, 12: 1.0}).fillna(1.0)
    f['roe_ann'] = pd.to_numeric(f['roe'], errors='coerce') * season / 100.0
    f['nprofit'] = pd.to_numeric(f['net_profit'], errors='coerce')
    ok = f['roe_ann'].notna() & (f['roe_ann'] >= min_roe)
    if req_profit:
        ok &= f['nprofit'].fillna(-np.inf) > 0
    f['ok'] = ok.to_numpy()
    f = f.sort_values(['order_book_id', 'report_date', 'notice_date'])
    f = f.drop_duplicates(subset=['order_book_id', 'report_date'], keep='last')

    code_arr = np.asarray(all_codes, dtype=object)
    col_map = {cde: j for j, cde in enumerate(code_arr)}
    n_d, n_c = len(dts), len(all_codes)
    mat = np.zeros((n_d, n_c), dtype=bool)
    date_ns = dts.to_numpy(dtype='datetime64[ns]')
    all_idx = np.arange(n_d)
    for code, g in f.groupby('order_book_id', sort=False):
        j = col_map.get(code)
        if j is None:
            continue
        filled = np.zeros(n_d, dtype=bool)
        reps = g['report_date'].to_numpy(dtype='datetime64[ns]')
        notices = g['notice_date'].to_numpy(dtype='datetime64[ns]')
        oks = g['ok'].to_numpy(dtype=bool)
        # 按报告期从新到旧填充：较新报告先占用其生效后的全部日期，
        # 较旧报告只填充更新报告尚未生效的空档 → 每天取「已公告的最新报告期」
        for k in np.argsort(reps)[::-1]:
            e = int(np.searchsorted(date_ns, notices[k], side='right'))
            if e >= n_d:
                continue
            free = ~filled[e:]
            if not free.any():
                continue
            idxs = all_idx[e:][free]
            age_days = (date_ns[idxs] - reps[k]) / np.timedelta64(1, 'D')
            mat[idxs, j] = bool(oks[k]) & (age_days <= max_age)
            filled[e:] = True
    return pd.DataFrame(mat, index=dts, columns=pd.Index(all_codes, dtype='object'))


def financial_quality_filter(fin: pd.DataFrame, dates, codes, mcap_by_date: pd.DataFrame,
                             cfg: dict | None = None, db_path=None) -> pd.DataFrame:
    """PIT 财务质量过滤统一入口。

    - cfg 未设置 cash_ratio_min / scenario 时，完全等价于 financial_quality_table（现行 F1 口径）；
    - 设置 cash_ratio_min（如 0.30）时，叠加经营现金流/归母净利下限（金融豁免）；
    - 设置 scenario（如 {'mode': 'scenario', 'tightness': 1.0}）时，启用按行业经济属性与
      市值分档的场景化阈值，行业取 industry_history.start_date 时点映射，市值取 T 日盘后值。
    """
    c = dict(FIN_CFG)
    c.update(cfg or {})
    if c.get('scenario') is None and c.get('cash_ratio_min') is None:
        return financial_quality_table(fin, dates, c, codes=codes)
    from src.financial_scenarios import financial_quality_scenario, load_industry_group_table
    # 仅设置 cash_ratio_min 时严格对齐回测 S3_cash 口径：
    # 只叠加经营现金流/归母净利下限（金融豁免），不额外收紧 ROE 与扣非占比。
    if c.get('scenario') is None:
        sc = {'mode': 'unified', 'min_roe': 0.0, 'min_deduct': 0.0,
              'min_cash': float(c['cash_ratio_min']),
              'ignore_deduct': True, 'require_deduct_positive': False,
              'require_cash_positive': True}
    else:
        sc = dict(c['scenario'])
        if c.get('cash_ratio_min') is not None and 'min_cash' not in sc:
            sc['min_cash'] = float(c['cash_ratio_min'])
    ind_grp = load_industry_group_table(dates, codes, db_path=db_path)
    return financial_quality_scenario(fin, dates, codes, mcap_by_date, cfg=sc, ind_grp=ind_grp)


def cs_rank_z(df: pd.DataFrame) -> pd.DataFrame:
    """截面百分位排名并缩放到单位标准差（稳健、无极值依赖）。"""
    r = df.rank(axis=1, pct=True)
    return ((r - 0.5) * 3.4641).astype(np.float32)


def rank_ic_series(factor: pd.DataFrame, fwd_ret: pd.DataFrame, dates) -> pd.Series:
    """向量化截面 Spearman Rank IC（跳过有效样本 < 100 的截面）。"""
    fr = factor.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    rr = fwd_ret.reindex(dates).rank(axis=1).to_numpy(dtype=np.float64)
    mask = np.isfinite(fr) & np.isfinite(rr)
    cnt = mask.sum(axis=1)
    a = np.where(mask, fr, 0.0)
    b = np.where(mask, rr, 0.0)
    denom_cnt = np.maximum(cnt, 1)[:, None]
    a = np.where(mask, a - a.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    b = np.where(mask, b - b.sum(axis=1, keepdims=True) / denom_cnt, 0.0)
    num = (a * b).sum(axis=1)
    den = np.sqrt((a * a).sum(axis=1) * (b * b).sum(axis=1))
    ic = np.divide(num, den, out=np.full(len(dates), np.nan), where=(den > 0) & (cnt >= 100))
    return pd.Series(ic, index=pd.DatetimeIndex(dates))


def build_inst_info(db_path=None) -> pd.DataFrame:
    """读取 instruments 并标记 ST / 退市 / 沪深 A 股。"""
    store = DataStore(db_path or DB_PATH)
    try:
        inst = store.load_instruments()
    finally:
        store.close()
    inst = inst.copy()
    inst['listed_date'] = pd.to_datetime(inst['listed_date'])
    inst['delisted_date'] = pd.to_datetime(inst['delisted_date'])
    name = inst['code_name'].fillna('').astype(str)
    inst['is_st'] = name.str.contains('ST|退', case=False, regex=True)
    inst['is_hs_a'] = inst['order_book_id'].astype(str).str.startswith(SHANGHAI_SZHEX_PREFIX)
    return inst.set_index('order_book_id')


def universe_at(date, raw: dict, inst: pd.DataFrame, cfg: dict, u_cache: dict | None = None) -> pd.Series:
    """返回 T 日可交易股票池的布尔 Series（index=all codes）。"""
    ts = pd.Timestamp(date)
    if u_cache is not None and ts in u_cache:
        return u_cache[ts]
    codes = raw['close'].columns
    ld = inst['listed_date'].reindex(codes)
    dd = inst['delisted_date'].reindex(codes)
    ok = (inst['is_hs_a'].reindex(codes).fillna(False) &
          ~inst['is_st'].reindex(codes).fillna(True) &
          (ld.notna()) & ((ts - ld) > pd.Timedelta(days=cfg['listed_days'])) &
          (dd.isna() | (dd > ts)))
    c = raw['close'].loc[ts]
    a = raw['amount'].loc[ts]
    v = raw['volume'].loc[ts]
    ok &= c.notna() & a.notna() & v.notna() & (v > 0) & (a >= cfg['min_amount']) & (c >= cfg['min_price'])
    if cfg.get('exclude_limit_up', True):
        prev_c = (raw['prev_close'] if 'prev_close' in raw else raw['close'].shift(1)).loc[ts]
        ret = c / prev_c - 1
        hi = raw['high'].loc[ts]
        lim = np.where(codes.str.startswith(('300', '301', '302', '688', '689')),
                       HARD_LIMITS['limit_up_20cm'], HARD_LIMITS['limit_up_10cm'])
        limit_up = (ret >= lim) & (c >= hi * 0.999)
        ok &= ~limit_up
    if u_cache is not None:
        u_cache[ts] = ok
    return ok


def compute_factors(raw: dict) -> dict[str, pd.DataFrame]:
    """计算主策略 8 个打分因子 + CONSTRAINT_FIELDS（仅形态约束），均为 float32 宽表，正向=越大越好。"""
    c = raw['close'].astype(np.float32)
    h = raw['high'].astype(np.float32)
    low_p = raw['low'].astype(np.float32)
    v = raw['volume'].astype(np.float32).replace(0, np.nan)
    a = raw['amount'].astype(np.float32)
    ret = c.pct_change(fill_method=None).astype(np.float32)

    f: dict[str, pd.DataFrame] = {}
    f['maxret20'] = (-ret.rolling(20).max()).astype(np.float32)
    f['rev20'] = (1 - c / c.shift(20)).astype(np.float32)
    f['low_vol'] = (-ret.rolling(20).std()).astype(np.float32)
    f['skew20'] = (-ret.rolling(20).skew()).astype(np.float32)
    v20 = ret.shift(2).rolling(20).std()
    v40 = ret.shift(22).rolling(40).std()
    f['vcp_squeeze'] = (1 - v20 / (v40 + 1e-8)).astype(np.float32)
    f['amount_cv'] = (-(a.rolling(20).std() / (a.rolling(20).mean() + 1e-8))).astype(np.float32)
    rank_c = c.rank(axis=1)
    rank_v = v.rank(axis=1)
    f['vp_corr5'] = (-(rank_c * rank_v).rolling(5).mean()).astype(np.float32)

    close_pos = ((c - low_p) / (h - low_p).replace(0, np.nan)).fillna(0.5).clip(0, 1)
    quiet_vol = -np.log((a + 1) / (a.shift(1).rolling(20).mean() + 1))
    f['quiet_bid'] = (close_pos.rolling(5).mean() * quiet_vol.rolling(5).mean()).astype(np.float32)

    bm = raw['bm'].astype(np.float32)
    f['bm_log'] = np.log(bm.where(bm > 0)).astype(np.float32)

    for k in f:
        f[k] = f[k].replace([np.inf, -np.inf], np.nan)
    return f


def _cap_weights(w: pd.Series, max_weight: float | None) -> pd.Series:
    """单因子权重上限（water-filling）：超出上限的部分按原比例再分配给未触顶的正权重因子。"""
    w = w.astype(float).copy()
    total = float(w.sum())
    if not np.isfinite(total) or total <= 0:
        return pd.Series(1.0 / len(w), index=w.index)
    w = w / total
    if max_weight is None or max_weight <= 0:
        return w
    n = len(w)
    if max_weight <= 1.0 / n:
        return pd.Series(1.0 / n, index=w.index)
    positive = w > 0
    if max_weight * int(positive.sum()) <= 1.0 + 1e-12:
        # 正权重因子数量不足，上限不可行：在正权重集合内等权
        out = pd.Series(0.0, index=w.index)
        out[positive] = 1.0 / max(int(positive.sum()), 1)
        return out
    for _ in range(100):
        over = w > max_weight + 1e-12
        if not over.any():
            break
        excess = float((w[over] - max_weight).sum())
        w[over] = max_weight
        under = positive & (w < max_weight - 1e-12)
        if not under.any():
            break
        w[under] += excess * (w[under] / w[under].sum())
    return w / w.sum()


def factor_forward_returns(raw: dict, hold: int, cols=None) -> pd.DataFrame:
    """可交易口径的前向收益：信号日 T 收盘 → T+1 开盘买 → 持有 hold 日 → T+1+hold 开盘卖。"""
    fwd = (raw['open'].shift(-(hold + 1)) / raw['open'].shift(-1) - 1).astype(np.float32)
    return fwd[cols] if cols is not None else fwd


def factor_ic_table(f: dict, raw: dict, signal_dates, hold: int, cols=None) -> pd.DataFrame:
    """逐调仓日计算 8 因子 Rank IC 表（行=信号日，列=因子），用于 Walk-Forward 权重估计。"""
    fwd = factor_forward_returns(raw, hold, cols=cols)
    out = {}
    for name in FACTOR_NAMES:
        fac = f[name].loc[signal_dates]
        if cols is not None:
            fac = fac[cols]
        out[name] = rank_ic_series(fac, fwd.loc[signal_dates], signal_dates)
    return pd.DataFrame(out)[FACTOR_NAMES]


def walk_forward_weights(ic: pd.DataFrame, decision_dates, dates, hold: int, cfg: dict) -> pd.DataFrame:
    """Walk-Forward 滚动因子权重（严格无前视）。

    ic: 行=历史信号日、列=因子的 Rank IC（收益已在持有期结束后实现）。
    decision_dates: 需要权重信号的日期（调仓日 + 最新交易日）。
    在日期 T 仅使用「卖出日 <= T」的历史 IC 行；先取最近 window 期，
    按 ICIR = mean(IC)/std(IC) 的正部归一化，并施加单因子权重上限；
    已到期样本不足 min_periods 时使用等权预热，全为非正时回落等权。
    """
    wcfg = dict(WF_CFG)
    wcfg.update(cfg or {})
    window = int(wcfg['window'])
    min_periods = int(wcfg['min_periods'])
    max_weight = float(wcfg.get('max_weight') or 0.0) or None
    shrink = min(max(float(wcfg.get('shrink', 0.0) or 0.0), 0.0), 1.0)
    method = str(wcfg.get('method', 'icir'))
    n_factor = len(FACTOR_NAMES)
    equal = pd.Series(1.0 / n_factor, index=FACTOR_NAMES)

    ic = ic.reindex(columns=FACTOR_NAMES)
    pos = {pd.Timestamp(d): i for i, d in enumerate(dates)}
    maturity = []
    for d in ic.index:
        i = pos.get(pd.Timestamp(d))
        if i is None or i + hold + 1 >= len(dates):
            maturity.append(pd.NaT)
        else:
            maturity.append(pd.Timestamp(dates[i + hold + 1]))
    maturity = pd.Series(pd.to_datetime(maturity), index=ic.index)

    rows = {}
    for d in decision_dates:
        t = pd.Timestamp(d)
        matured = ic.index[(maturity.notna() & (maturity <= t)).to_numpy()]
        if len(matured) >= min_periods:
            sub = ic.loc[matured[-window:]]
            if method == 'icir':
                score = sub.mean() / sub.std(ddof=1).replace(0, np.nan)
            elif method == 'ic':
                score = sub.mean()
            else:
                raise ValueError(f'unknown WF method: {method}')
            score = score.replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(lower=0.0)
            if float(score.sum()) <= 0:
                w = equal.copy()
            else:
                w = _cap_weights(score / float(score.sum()), max_weight)
                if shrink > 0:
                    w = _cap_weights((1.0 - shrink) * w + shrink * equal, max_weight)
        else:
            w = equal.copy()
        rows[t] = w.reindex(FACTOR_NAMES).to_dict()
    return pd.DataFrame.from_dict(rows, orient='index')[FACTOR_NAMES]


def composite_score(z: dict, weights) -> pd.DataFrame:
    """按日期权重合成 8 个 rank-z 因子。

    weights 可以是 DataFrame（index=日期，columns=因子）或 Series（单期权重）。
    """
    if isinstance(weights, pd.Series):
        comp = None
        for name in FACTOR_NAMES:
            part = z[name] * float(weights.get(name, 0.0))
            comp = part if comp is None else comp + part
        return comp.astype(np.float32)
    wdf = weights.reindex(columns=FACTOR_NAMES).astype(np.float32)
    idx = wdf.index
    comp = pd.DataFrame(0.0, index=idx, columns=z[FACTOR_NAMES[0]].columns, dtype=np.float32)
    for name in FACTOR_NAMES:
        comp = comp.add(z[name].loc[idx].mul(wdf[name], axis=0), fill_value=0.0)
    return comp.astype(np.float32)


def evaluate_factors(f: dict, raw: dict, rebal_dates, hold: int, cols=None) -> pd.DataFrame:
    """计算因子 Rank IC / IR / 正率 / 5 组多空差；cols 非空时仅在指定股票池内做截面。"""
    fwd = factor_forward_returns(raw, hold, cols=cols)
    rows = []
    for name in FACTOR_NAMES:
        fac = f[name][cols] if cols is not None else f[name]
        ic = rank_ic_series(fac, fwd, rebal_dates).dropna()
        if len(ic) < 20:
            continue
        mean_ic, std_ic = float(ic.mean()), float(ic.std())
        grp = []
        for d in rebal_dates[::5]:
            df = pd.concat([fac.loc[d].rename('f'), fwd.loc[d].rename('r')], axis=1).dropna()
            if len(df) < 200:
                continue
            try:
                g = pd.qcut(df['f'].rank(method='first'), 5, labels=False)
                grp.append(df.groupby(g)['r'].mean().to_numpy())
            except ValueError:
                continue
        gm = pd.DataFrame(grp).mean().to_numpy() if grp else np.full(5, np.nan)
        rows.append({'factor': name, 'family': FACTOR_META[name]['label'],
                     'IC_mean': mean_ic, 'IC_std': std_ic,
                     'IR': mean_ic / std_ic if std_ic > 0 else np.nan,
                     'IC_pos_rate': float((ic > 0).mean()), 'n_periods': len(ic),
                     'G1': gm[0], 'G2': gm[1], 'G3': gm[2], 'G4': gm[3], 'G5': gm[4],
                     'G5_minus_G1': gm[4] - gm[0]})
    return pd.DataFrame(rows)


def factor_meta_dict(wf_latest=None, wf_avg=None, wf=None) -> dict:
    """从 FACTOR_META 派生 summary.json 的 factor_groups（单一真源）。"""
    out = {}
    for name, m in FACTOR_META.items():
        d = {
            'family': m['label'], 'desc': m['desc'],
            'dim_key': m['dim_key'], 'formula': m['formula'],
            'window': m['window'], 'direction': m['direction'],
            'source': m['source'], 'in_score': m['in_score'],
            'used_in_constraints': m['used_in_constraints'],
        }
        if wf_latest is not None:
            d['weight'] = float(wf_latest[name])
            d['latest_weight'] = float(wf_latest[name])
        if wf_avg is not None:
            d['avg_weight'] = float(wf_avg[name])
        if wf is not None:
            d['min_weight'] = float(wf[name].min())
            d['max_weight'] = float(wf[name].max())
        out[name] = d
    return out


def render_factor_table_html(ic_m: pd.DataFrame, factor_meta: dict) -> str:
    """从 FACTOR_META + 因子 IC / 权重派生研报因子表行（单一真源）。"""
    rows = ''
    for _, r in ic_m.iterrows():
        name = FACTOR_NAME_ALIASES.get(str(r['factor']), str(r['factor']))
        meta = factor_meta.get(name, factor_meta.get(r['factor'], {}))
        m = FACTOR_META[name]
        latest_w = meta.get('latest_weight', meta.get('weight', 0.0))
        avg_w = meta.get('avg_weight', latest_w)
        rows += (f"<tr><td><b>{name}</b></td><td>{m['label']}</td>"
                 f"<td>{latest_w*100:.1f}% / {avg_w*100:.1f}%</td><td class='mono'>{m['desc']}</td>"
                 f"<td class='pos'>{r['IC_mean_IS']:.4f}</td><td>{r['IR_IS']:.2f}</td>"
                 f"<td class='pos'>{r['IC_mean_OOS']:.4f}</td><td>{r['IR_OOS']:.2f}</td>"
                 f"<td>{r['IC_pos_rate_IS']*100:.1f}% / {r['IC_pos_rate_OOS']*100:.1f}%</td></tr>")
    return rows


def render_factor_table_md() -> str:
    """从 FACTOR_META 派生 README Markdown 因子定义表。"""
    lines = ['| 维度（score_dim_*） | 因子 | 定义 | 计算口径 | 窗口 | 方向 | 数据来源 | 打分/约束 |',
             '|---|---|---|---|---|---|---|---|']
    for name, m in FACTOR_META.items():
        role = '打分 + 硬约束' if m['used_in_constraints'] else '仅打分'
        lines.append(f"| {m['label']} (`{m['dim_key']}`) | `{name}` | {m['desc']} | "
                     f"`{m['formula']}` | {m['window']} | {m['direction']} | {m['source']} | {role} |")
    lines.append('')
    lines.append('纯约束字段（不参与打分 / 无 IC / 无权重）：')
    lines.append('')
    lines.append('| 字段 | 维度 | 计算口径 | 窗口 | 用途 |')
    lines.append('|---|---|---|---|---|')
    for name, m in CONSTRAINT_META.items():
        lines.append(f"| `{name}` | {m['label']} (`{m['dim_key']}`) | `{m['formula']}` | "
                     f"{m['window']} | {m['desc']} |")
    return '\n'.join(lines)


def render_dimension_tables_md() -> str:
    """从三套维度命名空间派生 README 维度层级说明。"""
    out = []
    for title, namespace in (('打分层（6 维）', SCORE_DIMENSIONS),
                             ('共振分级层（3 维）', RESONANCE_DIMENSIONS),
                             ('条件 / 硬约束层（9 维）', RULE_DIMENSIONS)):
        out.append(f'**{title}**')
        out.append('')
        out.append('| 内部键 | 展示名 | 含义 |')
        out.append('|---|---|---|')
        for k, v in namespace.items():
            out.append(f"| `{k}` | {v['label']} | {v['desc']} |")
        out.append('')
    return '\n'.join(out)


def select_stocks(date, raw, f, z, comp, inst, cfg, mode='main', u_cache=None, pool=None,
                  quality=None):
    """
    生成选股清单（已按综合分排序）：
      main        : 主策略（趋势基底 + 贴近前高 + 波动收缩/不追高 + 价值 + Top10）
      factor_only : 仅因子群 Top N（消融对照）
      trend_base  : + 中期趋势基底（消融对照）
      near_high   : + 贴近 60 日高点（消融对照）
    pool: 可选的布尔 Series（index=全部代码），用于把股票池限制在指定板块（成长策略）。
    quality: 可选的布尔 DataFrame（index=决策日期，columns=代码），按财报公告日
             point-in-time 生效的财务质量硬过滤；未包含的代码视为不通过。
    """
    u = universe_at(date, raw, inst, cfg, u_cache=u_cache)
    if pool is not None:
        u = u & pool.reindex(u.index).fillna(False).astype(bool)
    if u.sum() < 100:
        return pd.DataFrame()
    c = raw['close'].loc[date]
    c20 = raw['close'].shift(20).loc[date]
    ma20 = raw['ma20'].loc[date]
    ma60 = raw['ma60'].loc[date]
    hi60 = raw['hi60'].loc[date]
    v_ma20 = raw['v_ma20'].loc[date]
    vol_ratio = raw['volume'].loc[date] / v_ma20

    cond_trend = (c > ma60) & (ma20 > ma60)
    cond_near = c >= hi60 * cfg['near_high_ratio']
    lv = f['low_vol'].loc[date]
    # 兼容历史 cfg 中的 board_rel_vol 键；新键 board_rel_high_vol 明确表达「σ20 高于同板块中位数」
    if cfg.get('board_rel_high_vol', cfg.get('board_rel_vol', True)):
        thr = (lv[u].groupby(board_of(lv[u].index)).transform('median')
               .reindex(lv.index).fillna(lv[u].median()))
    else:
        thr = lv[u].median()
    cond_vcp = (f[CONSTRAINT_FIELDS[0]].loc[date] > 0) & (lv > thr)
    cond_no_chase = (vol_ratio < cfg['max_vol_surge']) & \
                    (c / c20 - 1 < cfg['max_ret20']) & \
                    (f['maxret20'].loc[date] > -HARD_LIMITS['max_single_day_ret20'])
    cond_value = f['bm_log'].loc[date] >= f['bm_log'].loc[date][u].median()

    mask = pd.Series(True, index=c.index)
    if mode in ('trend_base', 'near_high', 'main'):
        mask &= cond_trend
    if mode in ('near_high', 'main'):
        mask &= cond_near
    if mode == 'main':
        mask &= cond_vcp & cond_no_chase
    if quality is not None:
        # 财务质量硬过滤作为最终排除项叠加，不改变形态/估值条件的池内中位数基准
        fd = pd.Timestamp(date)
        if fd in quality.index:
            mask &= quality.loc[fd].reindex(mask.index).fillna(False).astype(bool)
        else:
            mask &= False

    s = comp.loc[date].where(u & mask).dropna()
    if len(s) < cfg['min_stocks']:
        return pd.DataFrame()
    cand = s.nlargest(cfg['max_stocks'])
    out = pd.DataFrame({'score': cand})
    out['board'] = board_of(cand.index)
    out['close'] = c[cand.index]
    out['dist_to_60d_high'] = c[cand.index] / hi60[cand.index] - 1
    out['vol_ratio'] = vol_ratio[cand.index]
    out['ret_20'] = c[cand.index] / c20[cand.index] - 1
    out['vcp_squeeze'] = f['vcp_squeeze'].loc[date, cand.index]
    out['skew20'] = f['skew20'].loc[date, cand.index]
    out['amount_yi'] = raw['amount'].loc[date, cand.index] / 1e8
    out['mcap_yi'] = raw['market_cap'].loc[date, cand.index] / 1e8
    out['bm_log'] = f['bm_log'].loc[date, cand.index]
    # 共振分级使用独立命名空间 RESONANCE_DIMENSIONS，与打分层 6 维严格区分
    resonance_hits = {
        'resonance_dim_technical': (cond_trend & cond_near).astype(int)[cand.index],
        'resonance_dim_pv':        (cond_vcp & cond_no_chase).astype(int)[cand.index],
        'resonance_dim_value':     cond_value.astype(int)[cand.index],
    }
    dims = sum(resonance_hits.values())
    out['resonance'] = np.where(dims >= len(RESONANCE_DIMENSIONS), '🔥三维共振',
                       np.where(dims >= 2, '✅双维共振', '🟡单维达标'))
    out.index.name = 'order_book_id'
    return out


def simulate(signals: dict, raw: dict, dates, cfg: dict) -> dict:
    """事件驱动日频净值回测：T 日收盘信号 → T+1 开盘买入 → 持有 hold 日 → 开盘卖出。"""
    open_px = raw['open']
    close_px = raw['close']
    date_pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    daily_ret = np.zeros(n, dtype=np.float64)
    position_records = []
    turnovers = []
    prev_set = set()

    for t_date, codes in signals.items():
        i = date_pos.get(pd.Timestamp(t_date))
        if i is None or i + 1 + cfg['hold'] >= n or not codes:
            continue
        e, x = i + 1, i + 1 + cfg['hold']
        codes = [c for c in codes if c in open_px.columns and c in close_px.columns]
        if not codes:
            continue
        op = open_px.iloc[e][codes].to_numpy(dtype=np.float64)
        cp = close_px.iloc[e][codes].to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            r_entry = cp / op - 1 - cfg['buy_cost']
        valid = np.isfinite(r_entry)
        if not valid.any():
            continue
        codes = [c for c, v in zip(codes, valid) if v]
        op, cp = op[valid], cp[valid]
        daily_ret[e] = float(np.nanmean(r_entry))

        for day in range(e + 1, x):
            c0 = close_px.iloc[day - 1][codes].to_numpy(dtype=np.float64)
            c1 = close_px.iloc[day][codes].to_numpy(dtype=np.float64)
            with np.errstate(divide='ignore', invalid='ignore'):
                r = c1 / c0 - 1
            daily_ret[day] = float(np.nanmean(r)) if np.isfinite(r).any() else 0.0

        c_last = close_px.iloc[x - 1][codes].to_numpy(dtype=np.float64)
        o_exit = open_px.iloc[x][codes].to_numpy(dtype=np.float64)
        with np.errstate(divide='ignore', invalid='ignore'):
            r_exit = o_exit / c_last - 1 - cfg['sell_cost']
        daily_ret[x] = float(np.nanmean(r_exit)) if np.isfinite(r_exit).any() else 0.0

        cur_set = set(codes)
        if prev_set:
            turnovers.append(len(cur_set ^ prev_set) / max(len(cur_set), 1) / 2)
        prev_set = cur_set
        position_records.append({'signal_date': str(pd.Timestamp(t_date).date()),
                                 'entry_date': str(dates[e].date()),
                                 'exit_date': str(dates[x].date()),
                                 'codes': codes})

    nav = pd.Series(np.cumprod(1 + daily_ret), index=pd.DatetimeIndex(dates))
    return {'nav': nav, 'daily_ret': pd.Series(daily_ret, index=nav.index),
            'positions': position_records, 'turnover': float(np.mean(turnovers)) if turnovers else 0.0}


def performance(nav: pd.Series, daily_ret: pd.Series, label='') -> dict:
    """计算常用绩效指标（年化按 242 交易日）。"""
    total_ret = float(nav.iloc[-1] / nav.iloc[0] - 1)
    n_days = len(daily_ret)
    years = n_days / 242
    ann_ret = (1 + total_ret) ** (1 / years) - 1 if years > 0 and total_ret > -1 else np.nan
    ann_vol = float(daily_ret.std() * np.sqrt(242))
    sharpe = float(daily_ret.mean() / daily_ret.std() * np.sqrt(242)) if daily_ret.std() > 0 else np.nan
    peak = nav.cummax()
    mdd = float((nav / peak - 1).min())
    calmar = ann_ret / abs(mdd) if mdd < 0 else np.nan
    win_rate = float((daily_ret > 0).mean())
    return {'label': label, 'start': str(nav.index[0].date()), 'end': str(nav.index[-1].date()),
            'years': round(years, 2), 'total_return': total_ret, 'annual_return': ann_ret,
            'annual_vol': ann_vol, 'sharpe': sharpe, 'max_drawdown': mdd,
            'calmar': calmar, 'win_rate': win_rate}


def yearly_returns(nav: pd.Series) -> dict:
    """分年度收益率（按自然年切分净值）。"""
    out = {}
    for y, g in nav.groupby(nav.index.year):
        out[str(y)] = float(g.iloc[-1] / g.iloc[0] - 1)
    return out


def excess_stats(strat_nav: pd.Series, bench_nav: pd.Series) -> dict:
    """相对基准的年化超额、信息比率与超额最大回撤。"""
    s = strat_nav.pct_change().dropna()
    b = bench_nav.pct_change().dropna()
    common = s.index.intersection(b.index)
    ex = (s.loc[common] - b.loc[common])
    years = len(common) / 242
    cum_ex = float(strat_nav.loc[common[-1]] / strat_nav.loc[common[0]] -
                   bench_nav.loc[common[-1]] / bench_nav.loc[common[0]])
    ann_ex = (1 + cum_ex) ** (1 / years) - 1 if years > 0 and cum_ex > -1 else np.nan
    ir = float(ex.mean() / ex.std() * np.sqrt(242)) if ex.std() > 0 else np.nan
    rel_nav = (1 + ex).cumprod()
    mdd = float((rel_nav / rel_nav.cummax() - 1).min())
    return {'cum_excess': cum_ex, 'annual_excess': ann_ex, 'information_ratio': ir,
            'excess_max_drawdown': mdd}
