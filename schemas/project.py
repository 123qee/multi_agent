"""共享项目与 Agent 协作契约。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class AgentName(str, Enum):
    """系统内可调度的 Agent。"""

    ROUTER = "router"
    RESEARCH = "research"
    KNOWLEDGE_BASE = "knowledge_base"
    DATA_CLEANING = "data_cleaning"
    RISK_AUDIT = "risk_audit"
    CHAIN_PROSPERITY = "chain_prosperity"
    REPORT = "report"


class TaskStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class ProjectInput(BaseModel):
    """产品经理发起的评估项目输入。"""

    project_id: str = Field(..., description="项目唯一标识")
    industry_chain: str = Field(..., description="产业链名称，如：半导体、新能源车")
    sample_enterprises: list[str] = Field(
        default_factory=list,
        description="样本企业名单；为空则由后续 Agent 建议候选",
    )
    evaluation_scope: str = Field(
        default="full",
        description="评估范围：full / chain_only",
    )
    notes: str = Field(default="", description="补充说明")
    trigger: str = Field(default="project", description="触发方式，默认按项目触发")
    created_at: datetime = Field(default_factory=datetime.now)


class DataRequirement(BaseModel):
    """路由 Agent 输出的数据需求项。"""

    category: str = Field(..., description="数据类别：chain / enterprise / finance / risk / macro")
    name: str = Field(..., description="数据项名称")
    description: str = Field(..., description="用途说明")
    required: bool = True
    target_entities: list[str] = Field(
        default_factory=list,
        description="适用对象：产业链名或企业名",
    )
    suggested_sources: list[str] = Field(default_factory=list)


class AgentTask(BaseModel):
    """路由拆解后的单步任务。"""

    task_id: str
    agent: AgentName
    title: str
    objective: str
    depends_on: list[str] = Field(default_factory=list)
    parallel_group: str | None = Field(
        default=None,
        description="同一 parallel_group 可并行执行",
    )
    inputs_needed: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    priority: int = Field(default=1, ge=1, le=10)


class GapItem(BaseModel):
    """数据或产物缺口。"""

    gap_id: str
    severity: str = Field(..., description="blocking / warning / info")
    description: str
    related_tasks: list[str] = Field(default_factory=list)
    suggested_action: str = ""


class RerunDecision(BaseModel):
    """是否重跑某 Agent 的决策。"""

    agent: AgentName
    should_rerun: bool
    reason: str
    affected_tasks: list[str] = Field(default_factory=list)


class GlobalState(BaseModel):
    """项目全局状态（由路由维护）。"""

    project_id: str
    industry_chain: str
    phase: str = Field(
        default="planning",
        description="planning / collecting / analyzing / reporting / human_review / done",
    )
    completed_agents: list[AgentName] = Field(default_factory=list)
    blocked_agents: list[AgentName] = Field(default_factory=list)
    artifacts: dict[str, Any] = Field(
        default_factory=dict,
        description="已产出产物键值，如 evidence_pack / prosperity_score",
    )
    human_confirmed: bool = False
    last_updated: datetime = Field(default_factory=datetime.now)


class RouterOutput(BaseModel):
    """总体规划路由 Agent 的标准输出。"""

    project: ProjectInput
    execution_plan_summary: str
    tasks: list[AgentTask]
    data_requirements: list[DataRequirement]
    gaps: list[GapItem] = Field(default_factory=list)
    rerun_decisions: list[RerunDecision] = Field(default_factory=list)
    global_state: GlobalState
    next_actions: list[str] = Field(
        default_factory=list,
        description="下一步可立即执行的动作说明",
    )
