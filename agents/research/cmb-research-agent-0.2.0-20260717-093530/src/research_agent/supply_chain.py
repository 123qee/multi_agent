from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .schemas import Availability, Evidence, ResearchTask, SubjectType


@dataclass(frozen=True)
class ChainMetricSpec:
    metric_id: str
    dimension: str
    label: str
    unit: str | None
    direction: str
    formula: str
    source_materials: tuple[str, ...]
    critical: bool = False
    internal_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


INDUSTRY_CHAIN_METRICS: tuple[ChainMetricSpec, ...] = (
    ChainMetricSpec(
        "industry.price_pass_through_lag",
        "transmission_efficiency",
        "上中下游价格传导时滞",
        "month",
        "lower_is_better",
        "对上游、中游、下游月度价格指数做滞后相关/事件窗口分析",
        ("国家统计局PPI及生产资料价格", "SMM/行业价格指数", "企业采购与销售单价"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.volume_pass_through_lag",
        "transmission_efficiency",
        "上中下游数量传导时滞",
        "month",
        "lower_is_better",
        "比较原料产量、中游产量/开工率、下游销量/订单的领先滞后期",
        ("国家统计局工业产品产量", "行业协会开工率", "企业订单与销量"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.chain_settlement_term_trend",
        "transmission_efficiency",
        "链上结算账期变化趋势",
        "day",
        "stable_or_lower_is_better",
        "近12个月加权平均账期斜率，并与应收/应付周转天数交叉核对",
        ("行内结算聚合数据", "企业合同账期", "上市公司应收应付及回款披露"),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "industry.stage_margin_dispersion",
        "profit_distribution_balance",
        "各环节利润率离散度",
        "coefficient",
        "lower_is_better",
        "上中下游毛利率或营业利润率标准差/均值，统一会计口径和期间",
        ("上市公司年报/季报", "国家统计局分行业利润", "Wind/研报一致口径"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.stage_profit_hhi",
        "profit_distribution_balance",
        "产业链利润集中度",
        "HHI",
        "lower_is_better",
        "各环节利润额占全链利润额比重平方和",
        ("上市公司财务报表", "国家统计局行业利润", "行业研究报告"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.upstream_midstream_fit",
        "supply_demand_fit",
        "上游供给与中游需求匹配度",
        "ratio",
        "closer_to_one_is_better",
        "可供给量/(中游单位消耗×产量)，校正进口、出口和库存变化",
        ("国家统计局产量与产能利用率", "海关进出口", "SMM库存/产量", "投入产出表"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.midstream_downstream_fit",
        "supply_demand_fit",
        "中游供给与下游需求匹配度",
        "ratio",
        "closer_to_one_is_better",
        "中游有效供给量/下游销量或终端需求量，校正库存变化",
        ("国家统计局工业产量", "终端销量/零售", "行业协会", "企业订单"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.inventory_pressure",
        "supply_demand_fit",
        "全链库存压力",
        "day",
        "lower_is_better",
        "各环节库存周转天数及同比变化，结合价格方向识别主动/被动补库",
        ("国家统计局产成品库存", "上市公司存货", "SMM/行业库存"),
    ),
    ChainMetricSpec(
        "industry.network_edge_density",
        "enterprise_collaboration",
        "链上企业连接密度",
        "ratio",
        "higher_is_better",
        "实际交易边数/理论可连接边数，按企业主体去重",
        ("行内脱敏交易图谱", "经授权供应链平台数据"),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "industry.counterparty_breadth",
        "enterprise_collaboration",
        "链上交易对手广度",
        "count",
        "higher_is_better",
        "链上企业有效收款和付款对手数的中位数及分位数",
        ("行内结算聚合数据", "经授权供应链平台数据"),
        internal_only=True,
    ),
    ChainMetricSpec(
        "industry.chainmaster_dependency",
        "enterprise_collaboration",
        "单一链主依赖度",
        "ratio",
        "lower_is_better",
        "最大链主相关交易金额/链上交易总额，并计算Top5集中度",
        ("行内结算聚合数据", "年报前五大客户/供应商", "企业补充交易台账"),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "industry.import_dependency",
        "disruption_risk",
        "关键投入进口依赖度",
        "ratio",
        "lower_is_better",
        "关键投入进口量/(国内产量+进口量-出口量)",
        ("海关统计", "国家统计局产量", "行业协会"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.import_country_hhi",
        "disruption_risk",
        "关键投入进口来源国集中度",
        "HHI",
        "lower_is_better",
        "各来源国进口金额或数量占比平方和",
        ("海关分国别统计",),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.critical_node_substitutability",
        "disruption_risk",
        "卡脖子节点可替代性",
        "ordinal",
        "higher_is_better",
        "综合合格供应商数量、国产化率、替代验证周期和关键专利/标准集中度",
        ("企业合格供应商名录", "海关数据", "国家知识产权局", "标准/认证", "专家复核"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.export_control_exposure",
        "disruption_risk",
        "出口管制与制裁暴露",
        "count_and_severity",
        "lower_is_better",
        "产品/技术/供应商与出口管制清单、实体清单的命中数量及严重度",
        ("商务部出口管制清单", "境外官方清单", "企业产品与供应商主数据"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.policy_impact_by_stage",
        "external_environment",
        "政策对各环节影响",
        "structured_text",
        "contextual",
        "按上游/中游/下游标注支持、限制、申报条件、有效期和证据",
        ("国务院及部委政策原文", "地方政府政策", "监管规则"),
        critical=True,
    ),
    ChainMetricSpec(
        "industry.external_cost_shock",
        "external_environment",
        "原料、汇率、运价外部冲击",
        "index",
        "lower_is_better",
        "按投入权重合成大宗商品价格、汇率和运输成本同比变化",
        ("SMM/专业价格", "人民银行/外汇管理局", "航运指数", "投入产出表"),
    ),
)


ENTERPRISE_CHAIN_METRICS: tuple[ChainMetricSpec, ...] = (
    ChainMetricSpec(
        "enterprise.node_criticality",
        "chain_position",
        "企业所在节点关键程度",
        "ordinal",
        "higher_is_better",
        "结合节点替代性、供给份额、认证壁垒、关键专利和断供影响评定",
        ("产业链图谱", "市场份额", "客户认证", "专利/标准", "专家复核"),
        critical=True,
    ),
    ChainMetricSpec(
        "enterprise.counterparty_breadth",
        "chain_position",
        "上下游连接广度",
        "count",
        "higher_is_better",
        "近12个月有效付款对手数+收款对手数，关联主体合并去重",
        ("行内结算聚合数据", "经授权交易台账"),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.chain_transaction_share",
        "chain_position",
        "企业链上交易金额占比",
        "ratio",
        "contextual",
        "企业链上交易金额/所处链条同口径交易总额",
        ("行内结算聚合数据", "供应链平台交易数据"),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.network_betweenness",
        "chain_position",
        "企业网络中介中心性",
        "ratio",
        "contextual",
        "企业位于其他节点最短交易路径的比例，使用脱敏图谱计算",
        ("行内脱敏交易图谱",),
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.chain_transaction_12m",
        "chain_operations",
        "近12个月链上交易规模",
        "CNY",
        "higher_is_better",
        "近12个月符合链上主体标签的收付交易金额之和，剔除内部往来",
        ("行内结算聚合数据",),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.chain_transaction_growth",
        "chain_operations",
        "链上交易增长趋势",
        "ratio",
        "higher_is_better",
        "近12个月链上交易额同比及滚动3个月趋势",
        ("行内结算聚合数据",),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.deposit_retention_quality",
        "chain_operations",
        "资金沉淀质量",
        "ratio",
        "higher_is_better",
        "年日均存款/年收款额，并结合月度波动、留存天数和季末冲高识别",
        ("行内存款与结算聚合数据",),
        critical=True,
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.counterparty_concentration",
        "chain_operations",
        "交易对手集中度",
        "ratio_and_HHI",
        "lower_is_better",
        "收款和付款对手Top1、Top5占比及HHI，关联主体合并",
        ("行内结算聚合数据", "年报前五大客户/供应商"),
        critical=True,
    ),
    ChainMetricSpec(
        "enterprise.settlement_activity",
        "own_strength",
        "结算活跃度",
        "days_and_count",
        "higher_is_better",
        "近12个月活跃结算月数、交易天数、笔数及连续性",
        ("行内结算聚合数据",),
        internal_only=True,
    ),
    ChainMetricSpec(
        "enterprise.scale_strength",
        "own_strength",
        "企业规模实力",
        "multi_metric",
        "higher_is_better",
        "营业收入、资产、实收资本、员工数按行业分位数组合，不直接混加原值",
        ("审计财报", "工商登记", "企业年报", "统计行业基准"),
        critical=True,
    ),
    ChainMetricSpec(
        "enterprise.financial_resilience",
        "own_strength",
        "财务韧性",
        "multi_metric",
        "higher_is_better",
        "利润率、经营现金流、杠杆、流动性、应收和存货周转的行业分位数",
        ("审计财报", "上市公司定期报告", "征信/授权财务数据"),
        critical=True,
    ),
    ChainMetricSpec(
        "enterprise.technology_barrier",
        "own_strength",
        "技术与资质壁垒",
        "multi_metric",
        "higher_is_better",
        "有效发明专利、被引、同族、关键标准、研发强度及核心资质综合判断",
        ("国家知识产权局", "论文数据库", "标准平台", "企业资质", "研发披露"),
        critical=True,
    ),
    ChainMetricSpec(
        "enterprise.risk_events",
        "own_strength",
        "资质与风险事件",
        "count_and_severity",
        "lower_is_better",
        "司法、行政处罚、经营异常、失信、重大舆情按严重度和时效聚合",
        ("国家企业信用信息公示", "裁判/执行公开信息", "监管公告", "专业舆情"),
        critical=True,
    ),
)


ALLOWED_SOURCE_SCOPES = {
    "public_official",
    "licensed_professional",
    "internal_settlement",
    "enterprise_provided",
}


def _assessment(
    specs: tuple[ChainMetricSpec, ...],
    observations: list[dict[str, Any]],
    evidence: list[Evidence],
) -> dict[str, Any]:
    evidence_by_id = {item.evidence_id: item for item in evidence}
    by_metric = {
        str(item.get("metric_id")): item
        for item in observations
        if isinstance(item, dict) and item.get("metric_id")
    }
    rows: list[dict[str, Any]] = []
    missing_materials: list[dict[str, Any]] = []
    verified_count = 0
    cross_verified_count = 0
    critical_gaps: list[str] = []
    for spec in specs:
        observation = by_metric.get(spec.metric_id)
        row = spec.to_dict()
        row.update(
            {
                "value": None,
                "period": None,
                "evidence_ids": [],
                "source_scope": None,
                "permission_status": Availability.AVAILABLE.value,
                "audit_status": "missing",
                "score_eligible": False,
                "calculation_rule_version": None,
                "normalized_score": None,
                "normalization_rule": None,
            }
        )
        if observation is not None:
            evidence_ids = [str(item) for item in observation.get("evidence_ids", [])]
            source_scope = str(observation.get("source_scope", ""))
            permission = str(
                observation.get("permission_status", Availability.AVAILABLE.value)
            )
            valid_evidence = [evidence_by_id[item] for item in evidence_ids if item in evidence_by_id]
            families = {item.source_family for item in valid_evidence}
            row.update(
                {
                    "value": observation.get("value"),
                    "period": observation.get("period"),
                    "evidence_ids": evidence_ids,
                    "source_scope": source_scope or None,
                    "permission_status": permission,
                    "calculation_rule_version": observation.get("calculation_rule_version"),
                    "normalized_score": observation.get("normalized_score"),
                    "normalization_rule": observation.get("normalization_rule"),
                }
            )
            if source_scope not in ALLOWED_SOURCE_SCOPES:
                row["audit_status"] = "invalid_source_scope"
            elif spec.internal_only and source_scope != "internal_settlement":
                row["audit_status"] = "invalid_internal_substitution"
            elif permission != Availability.AVAILABLE.value:
                row["audit_status"] = permission
            elif not evidence_ids or len(valid_evidence) != len(evidence_ids):
                row["audit_status"] = "unverified_evidence"
            elif observation.get("value") is None:
                row["audit_status"] = "missing_value"
            elif not isinstance(observation.get("normalized_score"), (int, float)):
                row["audit_status"] = "missing_normalized_score"
            elif not 0 <= float(observation["normalized_score"]) <= 100:
                row["audit_status"] = "invalid_normalized_score"
            elif not str(observation.get("normalization_rule", "")).strip():
                row["audit_status"] = "missing_normalization_rule"
            else:
                row["audit_status"] = (
                    "cross_verified" if len(families) >= 2 else "verified_single_source"
                )
                row["score_eligible"] = True
                verified_count += 1
                if len(families) >= 2:
                    cross_verified_count += 1
        if not row["score_eligible"]:
            missing_materials.append(
                {
                    "metric_id": spec.metric_id,
                    "label": spec.label,
                    "required_materials": list(spec.source_materials),
                    "reason": row["audit_status"],
                    "internal_only": spec.internal_only,
                }
            )
            if spec.critical:
                critical_gaps.append(spec.metric_id)
        rows.append(row)

    total = len(specs)
    coverage = round(verified_count / total, 4) if total else 0.0
    if not critical_gaps and coverage >= 0.7:
        readiness = "ready"
    elif verified_count and coverage >= 0.4:
        readiness = "conditional"
    else:
        readiness = "not_ready"
    dimensions: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        dimensions.setdefault(str(row["dimension"]), []).append(row)
    return {
        "dimensions": dimensions,
        "readiness": {
            "status": readiness,
            "metric_count": total,
            "verified_metric_count": verified_count,
            "cross_verified_metric_count": cross_verified_count,
            "coverage_ratio": coverage,
            "critical_gaps": critical_gaps,
            "score_generated": False,
            "score_block_reason": (
                None if readiness == "ready" else "关键指标或审计证据不足"
            ),
        },
        "missing_materials": missing_materials,
    }


def build_supply_chain_outputs(
    task: ResearchTask,
    evidence: list[Evidence],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    industry_raw = task.source_parameters.get("industry_chain_observations", [])
    enterprise_raw = task.source_parameters.get("enterprise_chain_observations", [])
    industry_observations = industry_raw if isinstance(industry_raw, list) else []
    enterprise_observations = enterprise_raw if isinstance(enterprise_raw, list) else []
    industry = _assessment(INDUSTRY_CHAIN_METRICS, industry_observations, evidence)
    enterprise = (
        _assessment(ENTERPRISE_CHAIN_METRICS, enterprise_observations, evidence)
        if task.subject_type is SubjectType.COMPANY
        else {
            "dimensions": {},
            "readiness": {
                "status": "not_applicable",
                "score_generated": False,
                "score_block_reason": "非企业研究任务",
            },
            "missing_materials": [],
        }
    )
    used_ids = {
        evidence_id
        for assessment in (industry, enterprise)
        for metrics in assessment.get("dimensions", {}).values()
        for metric in metrics
        for evidence_id in metric.get("evidence_ids", [])
        if metric.get("score_eligible")
    }
    evidence_by_id = {item.evidence_id: item for item in evidence}
    materials = [
        {
            "evidence_id": evidence_id,
            "source_id": evidence_by_id[evidence_id].source_id,
            "source_name": evidence_by_id[evidence_id].source_name,
            "source_grade": evidence_by_id[evidence_id].source_grade.value,
            "source_family": evidence_by_id[evidence_id].source_family,
            "title": evidence_by_id[evidence_id].title,
            "url": evidence_by_id[evidence_id].url,
            "published_at": evidence_by_id[evidence_id].published_at,
            "retrieved_at": evidence_by_id[evidence_id].retrieved_at,
            "document_hash": evidence_by_id[evidence_id].document_hash,
        }
        for evidence_id in sorted(used_ids)
        if evidence_id in evidence_by_id
    ]
    audit = {
        "material_count": len(materials),
        "materials": materials,
        "observation_contract_version": "supply-chain-observation-v1",
        "scoring_policy": (
            "仅score_eligible=true的指标可供下游评分；模型推断、无证据企业自报、"
            "无权限结算数据和以公开数据替代internal_only指标均禁止评分"
        ),
        "internal_data_policy": "链上交易与结算指标只能来自经授权的行内聚合接口",
    }
    return industry, enterprise, audit
