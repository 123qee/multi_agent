"""数据清理 Agent 的输入/输出契约。

行研 EvidencePack → DataCleaningAgent → CleanedFeaturePack → 建模消费。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class QuantitativeFeature(BaseModel):
    """单条量化特征（已标准化或可再缩放）。"""

    metric_key: str = Field(..., description="对应 QUANTITATIVE_METRICS 的 key")
    metric_name: str = ""
    dimension: str = Field(
        default="",
        description="建模维度：break_chain_risk / supply_demand_match / ...",
    )
    entity: str = Field(default="", description="企业名或产业链名；空表示整链")
    raw_value: float | None = None
    unit: str = ""
    # 0–1 标准化评分（越高通常表示越健康/越优；断链相关已反向映射为安全度）
    score_01: float | None = Field(default=None, ge=0, le=1)
    inferred: bool = False
    source: str = ""
    notes: str = ""


class DimensionFeatureHint(BaseModel):
    """给建模六维的预清洗提示分（0–100）。"""

    dimension: str
    score_0_100: float | None = Field(default=None, ge=0, le=100)
    confidence: float = Field(default=0.5, ge=0, le=1)
    inferred: bool = True
    supporting_metrics: list[str] = Field(default_factory=list)
    notes: str = ""


class EnterpriseCleanedProfile(BaseModel):
    """单企业清洗后的建模可用画像。"""

    name: str
    enterprise_id: str = ""
    chain_segments: list[str] = Field(default_factory=list)
    # 直接可写入 CorporateMetrics 的字段
    revenue_growth: float | None = None
    gross_margin: float | None = None
    supplier_count: int | None = None
    customer_count: int | None = None
    rd_intensity: float | None = None
    asset_scale: float | None = None
    solvency: float | None = None
    tech_barrier: float | None = None
    market_share: float | None = None
    # 金融特色指标
    dso_days: float | None = Field(default=None, description="应收周转天数")
    dpo_days: float | None = Field(default=None, description="应付周转天数")
    substitution_index: float | None = None
    production_sales_ratio: float | None = None
    demand_deposit_retention: float | None = None
    features_01: dict[str, float] = Field(
        default_factory=dict,
        description="该企业相关指标的 0–1 分",
    )
    insufficient_data: bool = False
    extras: dict[str, Any] = Field(default_factory=dict)


class CleanedFeaturePack(BaseModel):
    """数据清理 Agent 标准输出。"""

    project_id: str = ""
    industry_chain: str
    sample_enterprises: list[str] = Field(default_factory=list)
    # 特征工程主结果
    features: list[QuantitativeFeature] = Field(default_factory=list)
    dimension_hints: list[DimensionFeatureHint] = Field(default_factory=list)
    enterprises: list[EnterpriseCleanedProfile] = Field(default_factory=list)
    # 整链辅助指标（供 IndustryData / 因果告警）
    chain_metrics: dict[str, Any] = Field(
        default_factory=dict,
        description="如 avg_dso_days / margin_dispersion / production_sales_ratio 等",
    )
    # 缺失维度补全说明
    imputation_log: list[str] = Field(default_factory=list)
    dropped_fields: list[str] = Field(
        default_factory=list,
        description="与建模无关或噪声字段的丢弃记录",
    )
    data_gaps: list[str] = Field(default_factory=list)
    causality_notes: list[str] = Field(
        default_factory=list,
        description="清洗阶段识别的因果线索（供建模写 System_Alerts）",
    )
    # 透传：清洗后的轻量 evidence 摘要，供风险审计仍可读原始结构
    evidence_digest: dict[str, Any] = Field(default_factory=dict)
    cleaned_at: datetime = Field(default_factory=datetime.now)
    summary: str = ""

    def dimension_score_map(self) -> dict[str, float]:
        """维度 hint → {dimension: 0-100}。"""
        out: dict[str, float] = {}
        for h in self.dimension_hints:
            if h.score_0_100 is not None:
                out[h.dimension] = float(h.score_0_100)
        return out

    def to_industry_dimension_scores(self) -> dict[str, float | None]:
        keys = (
            "break_chain_risk",
            "supply_demand_match",
            "value_distribution",
            "transmission_efficiency",
            "enterprise_synergy",
            "external_environment",
        )
        m = self.dimension_score_map()
        return {k: m.get(k) for k in keys}
