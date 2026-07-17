from __future__ import annotations

from dataclasses import dataclass
from typing import Any


INDUSTRY_DIMENSION_WEIGHTS = {
    "transmission_efficiency": 0.18,
    "profit_distribution_balance": 0.16,
    "supply_demand_fit": 0.20,
    "enterprise_collaboration": 0.16,
    "disruption_risk": 0.18,
    "external_environment": 0.12,
}

ENTERPRISE_DIMENSION_WEIGHTS = {
    "chain_position": 0.35,
    "chain_operations": 0.35,
    "own_strength": 0.30,
}


def _round(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


def _score_dimension(rows: list[dict[str, Any]]) -> dict[str, Any]:
    eligible = [
        row for row in rows
        if row.get("score_eligible") and isinstance(row.get("normalized_score"), (int, float))
    ]
    if not eligible:
        return {"score": None, "metric_count": 0, "contributions": []}
    weight = 1.0 / len(eligible)
    contributions = [
        {
            "metric_id": row["metric_id"],
            "label": row["label"],
            "normalized_score": _round(float(row["normalized_score"])),
            "within_dimension_weight": round(weight, 6),
            "contribution": round(float(row["normalized_score"]) * weight, 4),
            "normalization_rule": row.get("normalization_rule"),
            "evidence_ids": list(row.get("evidence_ids", [])),
            "audit_status": row.get("audit_status"),
        }
        for row in eligible
    ]
    return {
        "score": _round(sum(item["contribution"] for item in contributions)),
        "metric_count": len(eligible),
        "contributions": contributions,
    }


class IndustryProsperityAgent:
    """Scores six audited industry-chain dimensions without model inference."""

    def evaluate(self, assessment: dict[str, Any]) -> dict[str, Any]:
        readiness = assessment.get("readiness", {})
        dimensions = {
            name: {**_score_dimension(assessment.get("dimensions", {}).get(name, [])),
                   "weight": weight}
            for name, weight in INDUSTRY_DIMENSION_WEIGHTS.items()
        }
        missing = [name for name, item in dimensions.items() if item["score"] is None]
        if readiness.get("status") != "ready" or missing:
            return {
                "score": None,
                "grade": "not_scored",
                "score_generated": False,
                "dimensions": dimensions,
                "block_reason": "关键指标、归一化规则或审计证据未达到正式评分条件",
                "critical_gaps": list(readiness.get("critical_gaps", [])),
                "missing_dimensions": missing,
                "weight_version": "industry-chain-weights-v1",
            }
        score = _round(sum(
            float(item["score"]) * float(item["weight"]) for item in dimensions.values()
        ))
        if score >= 80:
            grade = "high_prosperity"
        elif score >= 60:
            grade = "stable_prosperity"
        elif score >= 40:
            grade = "weak_prosperity"
        else:
            grade = "contraction_or_high_risk"
        return {
            "score": score,
            "grade": grade,
            "score_generated": True,
            "dimensions": dimensions,
            "block_reason": None,
            "weight_version": "industry-chain-weights-v1",
            "explanation": (
                "六维加权：传导18%、价值分配16%、供需20%、协同16%、"
                "断链风险18%、外部环境12%；维度内指标当前等权。"
            ),
        }


class EnterpriseSegmentationAgent:
    """Combines enterprise features with industry context and maps bank actions."""

    def evaluate(
        self,
        assessment: dict[str, Any],
        industry_result: dict[str, Any],
        *,
        internal_customer_value_score: float | None = None,
    ) -> dict[str, Any]:
        readiness = assessment.get("readiness", {})
        dimensions = {
            name: {**_score_dimension(assessment.get("dimensions", {}).get(name, [])),
                   "weight": weight}
            for name, weight in ENTERPRISE_DIMENSION_WEIGHTS.items()
        }
        missing = [name for name, item in dimensions.items() if item["score"] is None]
        industry_score = industry_result.get("score")
        if readiness.get("status") != "ready" or missing or industry_score is None:
            return {
                "final_score": None,
                "enterprise_feature_score": None,
                "tier": "not_scored",
                "score_generated": False,
                "dimensions": dimensions,
                "block_reason": "企业关键指标或产业链景气度未达到正式评分条件",
                "critical_gaps": list(readiness.get("critical_gaps", [])),
                "missing_dimensions": missing,
                "weight_version": "enterprise-segmentation-v1",
            }
        feature_score = _round(sum(
            float(item["score"]) * float(item["weight"]) for item in dimensions.values()
        ))
        final_score = _round(feature_score * 0.85 + float(industry_score) * 0.15)
        tier = self._tier(final_score)
        value_match = self._customer_value_match(tier, internal_customer_value_score)
        return {
            "final_score": final_score,
            "enterprise_feature_score": feature_score,
            "industry_context_score": industry_score,
            "coupling": {"enterprise_features": 0.85, "industry_prosperity": 0.15},
            "tier": tier,
            "tier_definition": self._tier_definition(tier),
            "score_generated": True,
            "dimensions": dimensions,
            "internal_customer_value_match": value_match,
            "marketing_strategy": self._marketing_strategy(tier, value_match),
            "weight_version": "enterprise-segmentation-v1",
            "threshold_version": "enterprise-tier-thresholds-user-v1",
        }

    @staticmethod
    def _tier(score: float) -> str:
        if score >= 80:
            return "核心层"
        if score >= 60:
            return "骨干层"
        if score >= 40:
            return "基础层"
        return "边缘层"

    @staticmethod
    def _tier_definition(tier: str) -> str:
        return {
            "核心层": "产业链关键控制节点，对产业链运行具有难替代影响",
            "骨干层": "产业链重要参与者，与核心层深度绑定且经营较稳健",
            "基础层": "常规配套服务企业，有合作基础但并非不可替代",
            "边缘层": "产业链关联较低、规模偏小或合作记录稀疏",
        }[tier]

    @staticmethod
    def _customer_value_match(tier: str, score: float | None) -> dict[str, Any]:
        if score is None:
            return {"status": "unavailable", "reason": "未提供经授权的行内客户价值分"}
        value_score = _round(float(score))
        value_tier = EnterpriseSegmentationAgent._tier(value_score)
        order = {"边缘层": 0, "基础层": 1, "骨干层": 2, "核心层": 3}
        gap = order[tier] - order[value_tier]
        if gap == 0:
            status = "matched"
        elif gap > 0:
            status = "chain_value_leads_internal_value"
        else:
            status = "internal_value_leads_chain_value"
        return {
            "status": status,
            "internal_customer_value_score": value_score,
            "internal_customer_value_tier": value_tier,
            "tier_gap": gap,
        }

    @staticmethod
    def _marketing_strategy(tier: str, value_match: dict[str, Any]) -> dict[str, Any]:
        base = {
            "核心层": {
                "priority": "P1战略经营",
                "actions": ["链主/关键节点综合授信", "产业链结算与现金管理",
                            "上下游批量获客", "跨境与科技金融方案"],
                "risk_control": "持续监测替代性、关键客户集中和断供暴露",
            },
            "骨干层": {
                "priority": "P2重点深耕",
                "actions": ["扩大结算归集", "供应链融资", "工资代发与存款沉淀",
                            "绑定核心企业确权场景"],
                "risk_control": "关注链主依赖、账期拉长和交易对手集中",
            },
            "基础层": {
                "priority": "P3培育提升",
                "actions": ["标准化结算套餐", "普惠融资", "交易活跃度提升",
                            "引导进入核心企业供应商体系"],
                "risk_control": "设置额度与增信条件，跟踪订单和回款连续性",
            },
            "边缘层": {
                "priority": "P4观察维护",
                "actions": ["低成本数字化服务", "基础账户与支付", "保留事件触发式营销"],
                "risk_control": "谨慎新增信用敞口，优先核查真实贸易和持续经营",
            },
        }[tier]
        if value_match.get("status") == "chain_value_leads_internal_value":
            base = {**base, "opportunity": "链上价值高于当前行内价值，列入抢占和提升份额名单"}
        elif value_match.get("status") == "internal_value_leads_chain_value":
            base = {**base, "opportunity": "当前行内贡献较高但链上地位偏弱，侧重存量维护和风险收益复核"}
        return base


class EvidenceAuditAgent:
    def evaluate(self, industry: dict[str, Any], enterprise: dict[str, Any]) -> dict[str, Any]:
        return {
            "industry_ready": industry.get("readiness", {}).get("status") == "ready",
            "enterprise_ready": enterprise.get("readiness", {}).get("status") == "ready",
            "industry_missing_materials": industry.get("missing_materials", []),
            "enterprise_missing_materials": enterprise.get("missing_materials", []),
        }


class MarketingEvaluationCoordinator:
    """Deterministic multi-agent coordinator; every role has a narrow contract."""

    def __init__(self) -> None:
        self.audit_agent = EvidenceAuditAgent()
        self.industry_agent = IndustryProsperityAgent()
        self.enterprise_agent = EnterpriseSegmentationAgent()

    def run(
        self,
        industry: dict[str, Any],
        enterprise: dict[str, Any],
        *,
        internal_customer_value_score: float | None = None,
    ) -> dict[str, Any]:
        audit = self.audit_agent.evaluate(industry, enterprise)
        industry_score = self.industry_agent.evaluate(industry)
        enterprise_score = self.enterprise_agent.evaluate(
            enterprise,
            industry_score,
            internal_customer_value_score=internal_customer_value_score,
        )
        return {
            "audit_agent": audit,
            "industry_prosperity_agent": industry_score,
            "enterprise_segmentation_agent": enterprise_score,
            "orchestration_version": "multi-agent-evaluation-v1",
        }


class ResearchQuestionAnsweringAgent:
    """Evidence-first QA over the structured evaluation package."""

    def answer(self, package: dict[str, Any], question: str) -> dict[str, Any]:
        intent = self._intent(question)
        industry = package.get("industry_chain_scoring", {})
        enterprise = package.get("enterprise_segmentation", {})
        if intent == "industry_prosperity":
            answer = self._industry_answer(industry)
            path = "industry_chain_scoring"
            evidence_ids = self._dimension_evidence(industry)
        elif intent == "enterprise_tier":
            answer = self._tier_answer(enterprise)
            path = "enterprise_segmentation"
            evidence_ids = self._dimension_evidence(enterprise)
        elif intent == "marketing_strategy":
            strategy = enterprise.get("marketing_strategy")
            answer = "尚不具备营销分层条件" if not strategy else (
                f"{strategy['priority']}；建议：{'、'.join(strategy['actions'])}；"
                f"风险控制：{strategy['risk_control']}"
            )
            path = "enterprise_segmentation.marketing_strategy"
            evidence_ids = self._dimension_evidence(enterprise)
        elif intent == "data_completeness":
            audit = package.get("audit_materials", {})
            industry_gaps = package.get("industry_chain_assessment", {}).get(
                "missing_materials", []
            )
            enterprise_gaps = package.get("enterprise_chain_assessment", {}).get(
                "missing_materials", []
            )
            answer = (
                f"当前使用{audit.get('material_count', 0)}份可追溯材料；"
                f"行业缺口{len(industry_gaps)}项，企业缺口{len(enterprise_gaps)}项。"
            )
            path = "audit_materials/missing_materials"
            evidence_ids = [item.get("evidence_id") for item in audit.get("materials", [])]
        else:
            answer = "当前结构化数据不足以可靠回答该问题，请补充问题对应的指标或证据。"
            path = None
            evidence_ids = []
        return {
            "intent": intent,
            "answer": answer,
            "data_path": path,
            "evidence_ids": sorted({item for item in evidence_ids if item}),
            "answer_policy": "structured_evidence_only",
        }

    @staticmethod
    def _intent(question: str) -> str:
        if any(word in question for word in ("资料", "材料", "补齐", "完整", "缺口")):
            return "data_completeness"
        if any(word in question for word in ("营销", "产品", "怎么经营", "客户策略")):
            return "marketing_strategy"
        if any(word in question for word in ("哪一层", "分层", "核心层", "骨干层", "企业得分")):
            return "enterprise_tier"
        if any(word in question for word in ("景气", "产业链得分", "六个维度", "行业得分")):
            return "industry_prosperity"
        return "unknown"

    @staticmethod
    def _industry_answer(result: dict[str, Any]) -> str:
        if result.get("score") is None:
            return f"产业链暂不评分：{result.get('block_reason', '材料不足')}"
        return f"产业链景气度{result['score']}分，等级为{result['grade']}。"

    @staticmethod
    def _tier_answer(result: dict[str, Any]) -> str:
        if result.get("final_score") is None:
            return f"企业暂不分层：{result.get('block_reason', '材料不足')}"
        return (
            f"企业综合得分{result['final_score']}分，属于{result['tier']}；"
            f"{result['tier_definition']}。"
        )

    @staticmethod
    def _dimension_evidence(result: dict[str, Any]) -> list[str]:
        return [
            evidence_id
            for dimension in result.get("dimensions", {}).values()
            for contribution in dimension.get("contributions", [])
            for evidence_id in contribution.get("evidence_ids", [])
        ]
