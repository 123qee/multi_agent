"""风险审计 Agent 的输入/输出契约。

行研产出证据包 → 风险审计产出结构化结论 → 建模作为风险维度消费。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from .project import GapItem


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RiskType(str, Enum):
    LEGAL = "legal"
    COMPLIANCE = "compliance"
    LITIGATION = "litigation"
    SANCTION = "sanction"
    REPUTATION = "reputation"
    SUPPLY_CHAIN = "supply_chain"
    COST_ANOMALY = "cost_anomaly"


class RiskAction(str, Enum):
    """建模侧建议动作。"""

    NONE = "none"
    WATCH = "watch"
    DOWNGRADE = "downgrade"
    EXCLUDE = "exclude"


class RegulationItem(BaseModel):
    """适用法律法规条目。"""

    reg_id: str
    title: str
    jurisdiction: str = Field(default="", description="适用司法/监管辖区")
    summary: str = ""
    effective_date: str = ""
    source: str = ""
    related_segments: list[str] = Field(
        default_factory=list,
        description="相关产业链环节",
    )


class EnterpriseInChain(BaseModel):
    """企业及其所属产业链环节。"""

    enterprise_id: str = ""
    name: str
    industry_chains: list[str] = Field(
        default_factory=list,
        description="所属产业链名称列表",
    )
    chain_segments: list[str] = Field(
        default_factory=list,
        description="在链上的环节，如：设计/制造/封测",
    )
    role: str = Field(default="", description="龙头/腰部/配套等")
    notes: str = ""


class CostItem(BaseModel):
    """成本相关数据（异常时可触发成本异常风险提示）。"""

    item_id: str = ""
    entity: str = Field(..., description="企业名或链环节名")
    metric: str = Field(..., description="如：单位成本、毛利率、费用率")
    value: float | None = None
    unit: str = ""
    period: str = ""
    benchmark: float | None = Field(default=None, description="行业或历史基准")
    source: str = ""
    notes: str = ""


class LitigationOrPenalty(BaseModel):
    """诉讼、处罚、监管事件。"""

    event_id: str = ""
    entity: str
    event_type: str = Field(default="litigation", description="litigation/penalty/inquiry")
    title: str = ""
    date: str = ""
    severity_hint: str = Field(default="", description="来源侧严重程度提示")
    amount: float | None = None
    currency: str = "CNY"
    status: str = ""
    source: str = ""
    summary: str = ""


class EvidencePack(BaseModel):
    """行研 Agent 交给风险审计的结构化证据包。"""

    project_id: str
    industry_chain: str
    sample_enterprises: list[str] = Field(default_factory=list)
    regulations: list[RegulationItem] = Field(default_factory=list)
    enterprises: list[EnterpriseInChain] = Field(default_factory=list)
    cost_data: list[CostItem] = Field(default_factory=list)
    litigation_penalties: list[LitigationOrPenalty] = Field(default_factory=list)
    extras: dict[str, Any] = Field(
        default_factory=dict,
        description="其他补充材料（舆情原文摘要等）",
    )
    collected_at: datetime = Field(default_factory=datetime.now)


class RiskAnnotation(BaseModel):
    """单条结构化风险结论，供建模 Agent 直接消费。"""

    annotation_id: str
    target: str = Field(..., description="企业名或链环节/整链名")
    target_type: str = Field(
        default="enterprise",
        description="enterprise / segment / chain",
    )
    risk_type: RiskType
    risk_level: RiskLevel
    score: float = Field(
        ...,
        ge=0,
        le=100,
        description="风险分，越高风险越大；建模可作风险维度输入",
    )
    weight_suggestion: float = Field(
        default=1.0,
        ge=0,
        le=1.5,
        description="建模权重建议：1=不变，<1 降权，0 建议剔除",
    )
    action: RiskAction = RiskAction.NONE
    summary: str
    evidence_refs: list[str] = Field(
        default_factory=list,
        description="证据引用（法规 id、事件 id、成本项 id 等）",
    )
    applicable_regulations: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0, le=1)


class RiskAuditOutput(BaseModel):
    """风险审计 Agent 标准输出（artifacts['risk_annotations']）。"""

    project_id: str
    industry_chain: str
    annotations: list[RiskAnnotation] = Field(default_factory=list)
    chain_risk_score: float = Field(
        default=0.0,
        ge=0,
        le=100,
        description="整链综合风险分，建模风险维度主输入之一",
    )
    enterprise_scores: dict[str, float] = Field(
        default_factory=dict,
        description="企业 -> 综合风险分",
    )
    gaps: list[GapItem] = Field(default_factory=list)
    summary: str = ""
    model_ready: bool = Field(
        default=False,
        description="是否具备交给建模 Agent 的最低完备性",
    )
    audited_at: datetime = Field(default_factory=datetime.now)

    def to_model_inputs(self) -> dict[str, Any]:
        """建模 Agent 最小消费视图：整链分、企业分、目标权重与动作。"""
        weight_by_target: dict[str, float] = {}
        action_by_target: dict[str, str] = {}
        action_rank = {
            RiskAction.NONE.value: 0,
            RiskAction.WATCH.value: 1,
            RiskAction.DOWNGRADE.value: 2,
            RiskAction.EXCLUDE.value: 3,
        }
        for ann in self.annotations:
            prev_w = weight_by_target.get(ann.target)
            # 取更低权重（更保守）
            if prev_w is None or ann.weight_suggestion < prev_w:
                weight_by_target[ann.target] = ann.weight_suggestion
            prev_a = action_by_target.get(ann.target, RiskAction.NONE.value)
            if action_rank.get(ann.action.value, 0) >= action_rank.get(prev_a, 0):
                action_by_target[ann.target] = ann.action.value

        return {
            "chain_risk_score": self.chain_risk_score,
            "enterprise_scores": dict(self.enterprise_scores),
            "weight_by_target": weight_by_target,
            "action_by_target": action_by_target,
            "annotations": [a.model_dump(mode="json") for a in self.annotations],
            "model_ready": self.model_ready,
            "gaps": [g.model_dump(mode="json") for g in self.gaps],
        }
