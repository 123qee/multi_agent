"""产业链景气度与企业分层评价的输入/输出契约。

上层调度器 → ChainEvaluationAgent → 标准化分层评价结果。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------


class CorporateLayer(str, Enum):
    """官方企业分层。"""

    CORE = "核心"  # >= 80
    BACKBONE = "骨干"  # 60–79
    BASIC = "基础"  # 40–59
    EDGE = "边缘"  # < 40
    INSUFFICIENT = "数据不足"  # 证据不足，拒绝打分（非真实低分）


# ---------------------------------------------------------------------------
# 权重配置（支持上层动态注入）
# ---------------------------------------------------------------------------


class IndustryDimensionWeights(BaseModel):
    """产业链六大维度权重，默认等权，调用方可覆盖。"""

    break_chain_risk: float = Field(default=1 / 6, ge=0, description="断链风险")
    supply_demand_match: float = Field(default=1 / 6, ge=0, description="供需匹配")
    value_distribution: float = Field(default=1 / 6, ge=0, description="价值分配")
    transmission_efficiency: float = Field(default=1 / 6, ge=0, description="传导效率")
    enterprise_synergy: float = Field(default=1 / 6, ge=0, description="企业协同度")
    external_environment: float = Field(default=1 / 6, ge=0, description="外部环境")

    def normalized(self) -> dict[str, float]:
        raw = self.model_dump()
        total = sum(raw.values())
        if total <= 0:
            n = len(raw)
            return {k: 1.0 / n for k in raw}
        return {k: v / total for k, v in raw.items()}


class CorporatePillarWeights(BaseModel):
    """企业三支柱权重。"""

    chain_performance: float = Field(default=0.40, ge=0, description="链上经营表现")
    chain_position: float = Field(default=0.30, ge=0, description="链上地位")
    own_strength: float = Field(default=0.30, ge=0, description="企业自身实力")

    def normalized(self) -> dict[str, float]:
        raw = self.model_dump()
        total = sum(raw.values())
        if total <= 0:
            return {"chain_performance": 0.4, "chain_position": 0.3, "own_strength": 0.3}
        return {k: v / total for k, v in raw.items()}


class WeightsConfig(BaseModel):
    """评价权重总配置，可由上层 Agent 在 process 时动态传入。"""

    industry: IndustryDimensionWeights = Field(default_factory=IndustryDimensionWeights)
    corporate: CorporatePillarWeights = Field(default_factory=CorporatePillarWeights)
    extras: dict[str, Any] = Field(
        default_factory=dict,
        description="扩展权重因子（如风险降权系数等）",
    )


# ---------------------------------------------------------------------------
# 输入：产业链
# ---------------------------------------------------------------------------


class ChainEdge(BaseModel):
    """产业链交易/供应边，金额作图权重。"""

    source: str = Field(..., description="上游节点（企业或环节）")
    target: str = Field(..., description="下游节点")
    amount: float | None = Field(default=None, ge=0, description="交易额权重")
    volume: float | None = Field(default=None, ge=0, description="交易量（可选）")
    relation: str = Field(default="supply", description="关系类型")


class IndustryDimensionScores(BaseModel):
    """六大维度原始分（0–100）；缺失时由 Agent 从图/规则推断。"""

    break_chain_risk: float | None = Field(
        default=None,
        description="断链风险得分（越高越安全）",
    )
    supply_demand_match: float | None = None
    value_distribution: float | None = None
    transmission_efficiency: float | None = None
    enterprise_synergy: float | None = None
    external_environment: float | None = None

    @field_validator(
        "break_chain_risk",
        "supply_demand_match",
        "value_distribution",
        "transmission_efficiency",
        "enterprise_synergy",
        "external_environment",
        mode="before",
    )
    @classmethod
    def _clip_optional(cls, v: Any) -> Any:
        if v is None or v == "":
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return max(0.0, min(100.0, f))


class IndustryData(BaseModel):
    """产业链结构化输入。"""

    project_id: str = ""
    industry_chain: str
    nodes: list[str] = Field(
        default_factory=list,
        description="链上节点列表（企业或环节名）",
    )
    edges: list[ChainEdge] = Field(
        default_factory=list,
        description="带交易额的供应/交易边",
    )
    dimension_scores: IndustryDimensionScores = Field(
        default_factory=IndustryDimensionScores,
        description="可选的预计算维度分；缺失项由 Agent 推断",
    )
    # 辅助指标（容错推断用）
    concentration_hhi: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="集中度 HHI，越高断链风险越大",
    )
    capacity_utilization: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="产能利用率，用于供需匹配推断",
    )
    inventory_turnover: float | None = Field(
        default=None,
        ge=0,
        description="库存周转率，用于传导效率推断",
    )
    policy_sentiment: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="外部环境/政策情绪分",
    )
    extras: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 输入：企业
# ---------------------------------------------------------------------------


class CorporateMetrics(BaseModel):
    """单企业可观测指标；缺失字段由 Agent 用默认/图指标兜底。"""

    enterprise_id: str = ""
    name: str
    # 链上经营表现
    revenue_growth: float | None = Field(default=None, description="营收增速，小数如 0.12")
    gross_margin: float | None = Field(default=None, description="毛利率，小数如 0.25")
    chain_revenue_share: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="链上收入占比",
    )
    order_fulfillment: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="订单履约率",
    )
    # 链上地位（也可由图中心度覆盖/增强）
    market_share: float | None = Field(default=None, ge=0, le=1)
    supplier_count: int | None = Field(default=None, ge=0)
    customer_count: int | None = Field(default=None, ge=0)
    # 自身实力
    rd_intensity: float | None = Field(default=None, ge=0, description="研发强度")
    asset_scale: float | None = Field(default=None, ge=0, description="资产规模（元）")
    solvency: float | None = Field(default=None, ge=0, le=1, description="偿债能力归一分")
    tech_barrier: float | None = Field(default=None, ge=0, le=100, description="技术壁垒分")
    # 外部注入（如风险审计降权）
    risk_weight: float = Field(default=1.0, ge=0, le=1.5, description="风险侧权重建议")
    extras: dict[str, Any] = Field(default_factory=dict)


class CorporateData(BaseModel):
    """企业集合输入。"""

    project_id: str = ""
    industry_chain: str = ""
    enterprises: list[CorporateMetrics] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dedupe_names(self) -> CorporateData:
        seen: set[str] = set()
        unique: list[CorporateMetrics] = []
        for e in self.enterprises:
            key = (e.name or e.enterprise_id or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(e)
        self.enterprises = unique
        return self


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------


class IndustryScoreDetail(BaseModel):
    """产业链维度得分明细。"""

    dimension: str
    label: str
    raw_score: float
    weight: float
    weighted_score: float
    inferred: bool = Field(default=False, description="是否由规则/图推断（非直接输入）")


class IndustryEvaluationResult(BaseModel):
    total_score: float = Field(..., ge=0, le=100)
    dimensions: list[IndustryScoreDetail] = Field(default_factory=list)
    graph_metrics: dict[str, Any] = Field(
        default_factory=dict,
        description="networkx 图指标摘要",
    )


class CorporateDimensionScores(BaseModel):
    chain_performance: float = Field(..., ge=0, le=100)
    chain_position: float = Field(..., ge=0, le=100)
    own_strength: float = Field(..., ge=0, le=100)


class CorporateLayerResult(BaseModel):
    enterprise_id: str = ""
    name: str
    total_score: float | None = Field(
        default=None,
        description="综合分 0–100；数据不足时为 null，禁止用 0 伪装低分",
    )
    layer: CorporateLayer
    scored: bool = Field(
        default=True,
        description="False 表示证据不足未评分，不应解读为边缘/低分",
    )
    dimensions: CorporateDimensionScores | None = None
    pagerank: float | None = None
    degree_centrality: float | None = None
    marketing_tags: list[str] = Field(
        default_factory=list,
        description="推荐营销策略标签",
    )
    notes: str = ""


class AnalysisReport(BaseModel):
    """建模业务输出：风险节点、高价值客群与景气度告警（招行产品视角）。"""

    top_risk_nodes: list[dict[str, Any]] = Field(
        default_factory=list,
        description="断链风险最高的前 3 个节点：name/score/reason",
    )
    high_value_targets: list[dict[str, Any]] = Field(
        default_factory=list,
        description="结合地位与经营表现，优先营销客户列表",
    )
    system_alerts: list[str] = Field(
        default_factory=list,
        description="对产业链景气度的简短评估建议",
    )
    causality_applied: list[str] = Field(
        default_factory=list,
        description="本轮触发的金融因果律 key",
    )


class ChainEvaluationOutput(BaseModel):
    """ChainEvaluationAgent 标准 JSON 输出。"""

    project_id: str = ""
    industry_chain: str
    industry_score: float = Field(..., ge=0, le=100, description="产业链总体得分")
    industry_detail: IndustryEvaluationResult
    corporate_layers: list[CorporateLayerResult] = Field(default_factory=list)
    analysis_report: AnalysisReport | None = Field(
        default=None,
        description="Top_Risk_Nodes / High_Value_Targets / System_Alerts",
    )
    weights_used: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    summary: str = ""
    evaluated_at: datetime = Field(default_factory=datetime.now)

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
