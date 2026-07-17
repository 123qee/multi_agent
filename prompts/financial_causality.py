"""产业链建模金融知识参考（指标映射 + 招行产品因果律）。

与 router / risk_audit 提示同属 prompts/：供 DataCleaningAgent 字段挖掘
与 ChainEvaluationAgent 因果告警共用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MetricDefinition:
    """指标量化映射表条目。"""

    key: str
    name: str
    dimension: str
    formula: str
    business_logic: str
    source_hints: tuple[str, ...]


@dataclass(frozen=True)
class CausalityRule:
    """招行产品视角的金融因果律。"""

    key: str
    name: str
    perspective: str
    cause: str
    effect: str
    alert_template: str


# ---------------------------------------------------------------------------
# 一、指标量化映射表
# ---------------------------------------------------------------------------

QUANTITATIVE_METRICS: dict[str, MetricDefinition] = {
    "weighted_pagerank": MetricDefinition(
        key="weighted_pagerank",
        name="链上资金枢纽度（内部特征）",
        dimension="chain_position",
        formula="networkx.pagerank(G, weight='amount')",
        business_logic=(
            "对公解读：该客户是否掌握订单分配或结算闸门，"
            "适合作为1+N链式获客入口；对外报告勿写算法名。"
        ),
        source_hints=("交易流水", "供应链披露", "招投标金额"),
    ),
    "dso_dpo_days": MetricDefinition(
        key="dso_dpo_days",
        name="结算账期周转天数 (DSO/DPO)",
        dimension="transmission_efficiency",
        formula="平均应收账款 / 日均销售额（及应付侧对称）",
        business_logic=(
            "对公解读：账期越长通常话语权越强；下游普遍拉长账期时，"
            "应收融资与敞口压降优先于单纯扩贷。"
        ),
        source_hints=("年报应收账款", "结算流水", "ERP 账期"),
    ),
    "margin_dispersion": MetricDefinition(
        key="margin_dispersion",
        name="营业利润率离散度",
        dimension="value_distribution",
        formula="std(利润率_上游, 利润率_中游, 利润率_下游)",
        business_logic=(
            "对公解读：利润被哪一环截留，就把结算与链式融资重点放在该环节链主。"
        ),
        source_hints=("毛利率/净利率", "分环节成本", "研报估值"),
    ),
    "production_sales_ratio": MetricDefinition(
        key="production_sales_ratio",
        name="产销比指数",
        dimension="supply_demand_match",
        formula="出库订单量 / 产能储备",
        business_logic=(
            "对公解读：>100% 偏需求旺盛可积极经营；"
            "<80% 叠加库存周转下降，标记高经营风险并审慎扩额。"
        ),
        source_hints=("产能利用率", "在手订单", "库存周转"),
    ),
    "substitution_index": MetricDefinition(
        key="substitution_index",
        name="供应可替代性（越低越危险）",
        dimension="break_chain_risk",
        formula="1 / (供应商数量 * 供应独特性)",
        business_logic=(
            "对公解读：独特性高且供应商少 = 断供后停产停贷风险高，"
            "需压力测试回款并考虑供应链金融对冲。"
        ),
        source_hints=("供应商数量", "技术壁垒", "认证绑定"),
    ),
    "demand_deposit_retention": MetricDefinition(
        key="demand_deposit_retention",
        name="活期存款沉淀率",
        dimension="fund_pool_value",
        formula="日均活期余额 / 日均结算流出总额",
        business_logic="对公解读：衡量该户对招行结算与资金沉淀的贡献，优先做现金管理综合经营。",
        source_hints=("行内流水", "结算账户余额", "日均流出"),
    ),
}

# 建模六维 → 应优先挖掘的指标
DIMENSION_METRIC_MAP: dict[str, tuple[str, ...]] = {
    "break_chain_risk": ("substitution_index",),
    "supply_demand_match": ("production_sales_ratio",),
    "value_distribution": ("margin_dispersion",),
    "transmission_efficiency": ("dso_dpo_days",),
    "enterprise_synergy": ("weighted_pagerank",),
    "external_environment": (),  # 政策/舆情，由行研 extras 补
    "chain_position": ("weighted_pagerank", "demand_deposit_retention"),
}


def metric_fields_for_dimension(dimension: str) -> list[MetricDefinition]:
    keys = DIMENSION_METRIC_MAP.get(dimension, ())
    return [QUANTITATIVE_METRICS[k] for k in keys if k in QUANTITATIVE_METRICS]


# ---------------------------------------------------------------------------
# 二、关键金融因果逻辑
# ---------------------------------------------------------------------------

CAUSALITY_RULES: dict[str, CausalityRule] = {
    "transmission": CausalityRule(
        key="transmission",
        name="传导效率逻辑（现金流视角）",
        perspective="现金流",
        cause="结算账期在全链条普遍拉长",
        effect="下游支付能力衰减，产业链进入紧缩期",
        alert_template="链条传导受阻（账期拉长），建议收紧信贷额度并加强回款监控",
    ),
    "value_distribution": CausalityRule(
        key="value_distribution",
        name="价值分配逻辑（定价权视角）",
        perspective="定价权",
        cause="利润集中度过高（单一环节独占 70% 以上利润）",
        effect="该环节具备垄断性，应重点拓展该环节核心企业作为链主",
        alert_template="利润高度集中于局部环节，建议优先营销该环节链主客户",
    ),
    "supply_demand": CausalityRule(
        key="supply_demand",
        name="供需匹配逻辑（周转视角）",
        perspective="周转",
        cause="中游产能远大于下游订单，且库存周转率下降",
        effect="企业经营质效变差，属高经营风险客群",
        alert_template="供需失衡伴周转恶化，建议将该客群标记为高经营风险并审慎扩额",
    ),
    "break_chain": CausalityRule(
        key="break_chain",
        name="断链风险逻辑（韧性视角）",
        perspective="韧性",
        cause="卡脖子节点（技术受限或唯一支付网关）中断",
        effect="相连子企业因资金链断裂产生违约风险",
        alert_template="存在高替代性风险节点，建议识别唯一支付/供应网关并制定断链预案",
    ),
}


def apply_causality_alerts(
    *,
    dimension_scores: dict[str, float],
    metrics: dict[str, Any],
    margin_concentration: float | None = None,
    avg_dso_days: float | None = None,
    production_sales_ratio: float | None = None,
    inventory_turnover: float | None = None,
) -> list[str]:
    """根据因果律与观测/推断指标生成 System_Alerts。"""
    alerts: list[str] = []

    # 传导：账期拉长 或 传导效率分过低
    dso = avg_dso_days if avg_dso_days is not None else metrics.get("avg_dso_days")
    te = dimension_scores.get("transmission_efficiency")
    if (isinstance(dso, (int, float)) and dso >= 90) or (
        isinstance(te, (int, float)) and te < 45
    ):
        alerts.append(CAUSALITY_RULES["transmission"].alert_template)

    # 价值分配：利润集中度 ≥ 70% 或 价值分配分过低
    conc = (
        margin_concentration
        if margin_concentration is not None
        else metrics.get("margin_concentration")
    )
    vd = dimension_scores.get("value_distribution")
    if (isinstance(conc, (int, float)) and conc >= 0.70) or (
        isinstance(vd, (int, float)) and vd < 40
    ):
        alerts.append(CAUSALITY_RULES["value_distribution"].alert_template)

    # 供需：产销比偏低 + 周转下降，或供需分过低
    psr = (
        production_sales_ratio
        if production_sales_ratio is not None
        else metrics.get("production_sales_ratio")
    )
    turn = (
        inventory_turnover
        if inventory_turnover is not None
        else metrics.get("inventory_turnover")
    )
    sd = dimension_scores.get("supply_demand_match")
    if (
        isinstance(psr, (int, float))
        and psr < 0.80
        and isinstance(turn, (int, float))
        and turn < 4.0
    ) or (isinstance(sd, (int, float)) and sd < 40):
        alerts.append(CAUSALITY_RULES["supply_demand"].alert_template)

    # 断链：替代性系数高 或 断链安全分过低
    sub = metrics.get("max_substitution_index")
    br = dimension_scores.get("break_chain_risk")
    if (isinstance(sub, (int, float)) and sub >= 0.5) or (
        isinstance(br, (int, float)) and br < 40
    ):
        alerts.append(CAUSALITY_RULES["break_chain"].alert_template)

    if not alerts:
        alerts.append("链条运行相对平稳，建议维持现有授信节奏并持续监测账期与库存")

    return alerts
