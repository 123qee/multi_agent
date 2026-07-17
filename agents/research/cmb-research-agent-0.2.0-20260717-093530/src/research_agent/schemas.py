from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SubjectType(str, Enum):
    COMPANY = "company"
    INDUSTRY = "industry"
    TECHNOLOGY = "technology"
    PORTFOLIO = "portfolio"


class ResearchDepth(str, Enum):
    SCAN = "scan"
    STANDARD = "standard"
    DEEP = "deep"


class TaskStatus(str, Enum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class Availability(str, Enum):
    AVAILABLE = "available"
    DEGRADED = "degraded"
    UNAUTHORIZED = "unauthorized"
    RATE_LIMITED = "rate_limited"
    POLICY_BLOCKED = "policy_blocked"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    DISABLED = "disabled"
    EXPERIMENTAL = "experimental"


class MissingReason(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    NOT_DISCLOSED = "not_disclosed"
    UNAUTHORIZED = "unauthorized"
    SOURCE_UNAVAILABLE = "source_unavailable"
    PARSING_FAILED = "parsing_failed"
    STALE = "stale"
    CONFLICTED = "conflicted"


class ConfidenceLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNVERIFIED = "unverified"


class SourceGrade(str, Enum):
    S = "S"
    A = "A"
    B = "B"
    C = "C"
    D = "D"


@dataclass(frozen=True)
class ResearchTask:
    task_id: str
    request_id: str
    subject_type: SubjectType
    subject: str
    research_questions: tuple[str, ...]
    as_of_date: str
    depth: ResearchDepth = ResearchDepth.STANDARD
    allowed_source_groups: tuple[str, ...] = ()
    time_budget_seconds: int = 120
    document_budget: int = 100
    token_budget: int | None = None
    force_refresh: bool = False
    output_template: str = "standard"
    trace_level: str = "normal"
    subject_id: str | None = None
    symbol: str | None = None
    market: str | None = None
    settlement_authorization: str | None = None
    source_parameters: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.task_id or not self.request_id:
            raise ValueError("task_id and request_id are required")
        if not self.subject.strip():
            raise ValueError("subject is required")
        if not self.research_questions:
            raise ValueError("research_questions cannot be empty")
        try:
            date.fromisoformat(self.as_of_date)
        except ValueError as exc:
            raise ValueError("as_of_date must be YYYY-MM-DD") from exc
        if self.time_budget_seconds <= 0 or self.document_budget <= 0:
            raise ValueError("budgets must be positive")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ResearchTask":
        data = dict(raw)
        data["subject_type"] = SubjectType(data["subject_type"])
        data["depth"] = ResearchDepth(data.get("depth", "standard"))
        data["research_questions"] = tuple(data.get("research_questions", ()))
        data["allowed_source_groups"] = tuple(data.get("allowed_source_groups", ()))
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    source_id: str
    source_name: str
    source_grade: SourceGrade
    source_family: str
    title: str
    url: str | None
    published_at: str | None
    retrieved_at: str
    excerpt: str
    field_name: str | None = None
    value: Any = None
    unit: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    document_hash: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ConfidenceBreakdown:
    authority: float
    independence: float
    consistency: float
    timeliness: float
    directness: float
    entity_match: float
    penalty: float
    score: float
    level: ConfidenceLevel
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Claim:
    claim_id: str
    subject: str
    predicate: str
    value: Any
    unit: str | None
    period: str | None
    claim_type: str
    evidence_ids: tuple[str, ...]
    confidence: ConfidenceBreakdown
    verification_status: str
    conflicts: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FieldValue:
    name: str
    value: Any = None
    unit: str | None = None
    as_of_date: str | None = None
    evidence_ids: tuple[str, ...] = ()
    missing_reason: MissingReason | None = None
    permission_status: Availability = Availability.AVAILABLE
    calculation_rule_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceRun:
    source_id: str
    status: Availability
    item_count: int
    duration_ms: int
    error: str | None = None
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResearchPackage:
    task_id: str
    request_id: str
    task_status: TaskStatus
    subject_identity: dict[str, Any]
    executive_summary: str
    company_profile: dict[str, FieldValue]
    settlement_metrics: dict[str, FieldValue]
    industry_policies: list[dict[str, Any]]
    evidence: list[Evidence]
    claims: list[Claim]
    source_runs: list[SourceRun]
    source_coverage: dict[str, Any]
    broker_report_coverage: dict[str, Any]
    conflicts: list[dict[str, Any]]
    data_gaps: list[dict[str, Any]]
    methodology: dict[str, Any]
    change_summary: dict[str, Any]
    lineage: dict[str, Any]
    industry_chain_assessment: dict[str, Any] = field(default_factory=dict)
    enterprise_chain_assessment: dict[str, Any] = field(default_factory=dict)
    audit_materials: dict[str, Any] = field(default_factory=dict)
    retrieval_report: dict[str, Any] = field(default_factory=dict)
    industry_chain_scoring: dict[str, Any] = field(default_factory=dict)
    enterprise_segmentation: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ResearchPackage":
        data = dict(raw)
        data["task_status"] = TaskStatus(data["task_status"])
        data["company_profile"] = {
            key: _field_value_from_dict(value) for key, value in data.get("company_profile", {}).items()
        }
        data["settlement_metrics"] = {
            key: _field_value_from_dict(value)
            for key, value in data.get("settlement_metrics", {}).items()
        }
        data["evidence"] = [_evidence_from_dict(item) for item in data.get("evidence", [])]
        data["claims"] = [_claim_from_dict(item) for item in data.get("claims", [])]
        data["source_runs"] = [_source_run_from_dict(item) for item in data.get("source_runs", [])]
        return cls(**data)


def _field_value_from_dict(raw: dict[str, Any]) -> FieldValue:
    data = dict(raw)
    data["evidence_ids"] = tuple(data.get("evidence_ids", ()))
    if data.get("missing_reason"):
        data["missing_reason"] = MissingReason(data["missing_reason"])
    data["permission_status"] = Availability(data.get("permission_status", "available"))
    return FieldValue(**data)


def _evidence_from_dict(raw: dict[str, Any]) -> Evidence:
    data = dict(raw)
    data["source_grade"] = SourceGrade(data["source_grade"])
    return Evidence(**data)


def _confidence_from_dict(raw: dict[str, Any]) -> ConfidenceBreakdown:
    data = dict(raw)
    data["level"] = ConfidenceLevel(data["level"])
    data["reasons"] = tuple(data.get("reasons", ()))
    return ConfidenceBreakdown(**data)


def _claim_from_dict(raw: dict[str, Any]) -> Claim:
    data = dict(raw)
    data["evidence_ids"] = tuple(data.get("evidence_ids", ()))
    data["conflicts"] = tuple(data.get("conflicts", ()))
    data["confidence"] = _confidence_from_dict(data["confidence"])
    return Claim(**data)


def _source_run_from_dict(raw: dict[str, Any]) -> SourceRun:
    data = dict(raw)
    data["status"] = Availability(data["status"])
    return SourceRun(**data)
