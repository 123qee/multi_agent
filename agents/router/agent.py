"""总体规划路由 Agent。

职责：
- 接收项目输入并拆解任务
- 规划执行顺序与并行组
- 列出数据需求、识别缺口
- 决定是否重跑下游 Agent
- 维护全局状态并给出下一步动作
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from schemas.project import (
    AgentName,
    AgentTask,
    DataRequirement,
    GapItem,
    GlobalState,
    ProjectInput,
    RerunDecision,
    RouterOutput,
    TaskStatus,
)

from .prompts import PLAN_USER_TEMPLATE, SYSTEM_PROMPT


class RouterAgent:
    """总体规划路由 Agent。

    默认优先调用通义千问（qwen3.7-plus）生成/增强计划；
    LLM 不可用时自动回退到确定性规则引擎。
    """

    AGENT_NAME = AgentName.ROUTER

    # 标准流水线：检索 → 知识库兜底 → 数据清理 → 风险审计 → 建模 → 报告
    PIPELINE_ORDER = (
        AgentName.RESEARCH,
        AgentName.KNOWLEDGE_BASE,
        AgentName.DATA_CLEANING,
        AgentName.RISK_AUDIT,
        AgentName.CHAIN_PROSPERITY,
        AgentName.REPORT,
    )

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        use_llm: bool = True,
    ) -> None:
        from llm.client import DEFAULT_MODEL, get_llm_client

        self.model = model or os.getenv("LLM_MODEL", DEFAULT_MODEL)
        self.use_llm = use_llm
        self._llm = None
        if use_llm:
            try:
                self._llm = get_llm_client(api_key=api_key, model=self.model)
            except ValueError:
                self._llm = None
                self.use_llm = False

    def plan(
        self,
        project: ProjectInput,
        *,
        artifacts: dict[str, Any] | None = None,
        human_feedback: str = "",
        force_rerun: list[AgentName] | None = None,
    ) -> RouterOutput:
        """制定或刷新项目执行计划。"""
        artifacts = artifacts or {}
        force_rerun = force_rerun or []

        if self.use_llm and self._llm is not None:
            try:
                return self._plan_with_llm(
                    project,
                    artifacts=artifacts,
                    human_feedback=human_feedback,
                    force_rerun=force_rerun,
                )
            except Exception:
                # LLM 失败时回退规则计划，保证流程可继续
                pass

        return self._plan_with_rules(
            project,
            artifacts=artifacts,
            human_feedback=human_feedback,
            force_rerun=force_rerun,
        )

    def decide_rerun(
        self,
        project: ProjectInput,
        *,
        artifacts: dict[str, Any],
        failed_agents: list[AgentName] | None = None,
        human_feedback: str = "",
    ) -> list[RerunDecision]:
        """根据缺口、失败与人工反馈，决定重跑哪些 Agent。"""
        failed_agents = failed_agents or []
        decisions: list[RerunDecision] = []

        # 人工反馈中点名的 agent（按枚举 value 匹配）
        named_in_feedback = {
            agent
            for agent in self.PIPELINE_ORDER
            if human_feedback and agent.value in human_feedback
        }
        must_rerun = set(failed_agents) | named_in_feedback

        # research 变更时，下游全部联动刷新
        if AgentName.RESEARCH in must_rerun:
            must_rerun.update(self.PIPELINE_ORDER)

        # 知识库变更 → 清理/风险/建模/报告联动
        if AgentName.KNOWLEDGE_BASE in must_rerun:
            must_rerun.update(
                {
                    AgentName.DATA_CLEANING,
                    AgentName.RISK_AUDIT,
                    AgentName.CHAIN_PROSPERITY,
                    AgentName.REPORT,
                }
            )

        # 清理变更 → 下游建模/报告联动；风险变更 → 建模联动
        if AgentName.DATA_CLEANING in must_rerun:
            must_rerun.add(AgentName.CHAIN_PROSPERITY)
            must_rerun.add(AgentName.REPORT)
        if AgentName.RISK_AUDIT in must_rerun:
            must_rerun.add(AgentName.CHAIN_PROSPERITY)
            must_rerun.add(AgentName.REPORT)
        if AgentName.CHAIN_PROSPERITY in must_rerun:
            must_rerun.add(AgentName.REPORT)

        triggered = set(failed_agents) | named_in_feedback

        for agent in self.PIPELINE_ORDER:
            reason_parts: list[str] = []
            should = agent in must_rerun

            if agent in failed_agents:
                reason_parts.append("执行失败或强制重跑")
            if agent in named_in_feedback:
                reason_parts.append("人工反馈点名重跑")
            if AgentName.RESEARCH in triggered and agent != AgentName.RESEARCH and should:
                reason_parts.append("资料包变更，需联动刷新")
            if (
                agent == AgentName.CHAIN_PROSPERITY
                and should
                and AgentName.RISK_AUDIT in triggered
                and agent not in triggered
            ):
                reason_parts.append("风险结论变更，需重跑建模")
            if (
                agent == AgentName.CHAIN_PROSPERITY
                and should
                and AgentName.DATA_CLEANING in triggered
                and agent not in triggered
            ):
                reason_parts.append("清洗特征变更，需重跑建模")
            if agent == AgentName.REPORT and should and agent not in triggered:
                reason_parts.append("上游分析变更，需重出报告")

            decisions.append(
                RerunDecision(
                    agent=agent,
                    should_rerun=should,
                    reason="；".join(reason_parts) if reason_parts else "无需重跑",
                    affected_tasks=[f"task_{agent.value}"],
                )
            )

        # 若报告已出且人工确认，全部不再重跑
        if artifacts.get("human_confirmed"):
            return [
                RerunDecision(
                    agent=d.agent,
                    should_rerun=False,
                    reason="人工已确认定稿",
                    affected_tasks=d.affected_tasks,
                )
                for d in decisions
            ]

        return decisions

    def next_ready_tasks(self, plan: RouterOutput) -> list[AgentTask]:
        """返回当前可立即启动的任务（依赖已满足且未完成）。"""
        done_ids = {t.task_id for t in plan.tasks if t.status == TaskStatus.DONE}
        ready: list[AgentTask] = []
        for task in plan.tasks:
            if task.status in {TaskStatus.DONE, TaskStatus.SKIPPED, TaskStatus.RUNNING}:
                continue
            if task.status == TaskStatus.BLOCKED:
                continue
            deps_ok = all(dep in done_ids for dep in task.depends_on)
            if deps_ok:
                ready.append(task.model_copy(update={"status": TaskStatus.READY}))
        return ready

    def mark_task_done(
        self,
        plan: RouterOutput,
        task_id: str,
        *,
        artifact_key: str | None = None,
        artifact_value: Any = None,
    ) -> RouterOutput:
        """标记任务完成并更新全局状态。"""
        tasks: list[AgentTask] = []
        completed_agent: AgentName | None = None
        for task in plan.tasks:
            if task.task_id == task_id:
                tasks.append(task.model_copy(update={"status": TaskStatus.DONE}))
                completed_agent = task.agent
            else:
                tasks.append(task)

        artifacts = dict(plan.global_state.artifacts)
        if artifact_key is not None:
            artifacts[artifact_key] = artifact_value

        completed_agents = list(plan.global_state.completed_agents)
        if completed_agent and completed_agent not in completed_agents:
            completed_agents.append(completed_agent)

        phase = self._infer_phase(tasks, artifacts)
        global_state = plan.global_state.model_copy(
            update={
                "phase": phase,
                "completed_agents": completed_agents,
                "artifacts": artifacts,
            }
        )
        next_actions = [
            f"执行任务 {t.task_id}（{t.agent.value}）：{t.title}"
            for t in self.next_ready_tasks(
                plan.model_copy(update={"tasks": tasks, "global_state": global_state})
            )
        ]
        if not next_actions and phase == "human_review":
            next_actions = ["提交产品经理人工确认"]
        if not next_actions and phase == "done":
            next_actions = ["项目已定稿，可归档标准文档"]

        return plan.model_copy(
            update={
                "tasks": tasks,
                "global_state": global_state,
                "next_actions": next_actions,
            }
        )

    # ------------------------------------------------------------------
    # 规则引擎计划
    # ------------------------------------------------------------------

    def _plan_with_rules(
        self,
        project: ProjectInput,
        *,
        artifacts: dict[str, Any],
        human_feedback: str,
        force_rerun: list[AgentName],
    ) -> RouterOutput:
        enterprises = project.sample_enterprises
        chain = project.industry_chain
        include_chain = project.evaluation_scope in {"full", "chain_only"}

        tasks: list[AgentTask] = [
            AgentTask(
                task_id="task_research",
                agent=AgentName.RESEARCH,
                title=f"检索「{chain}」评估所需资料",
                objective="按产业链/企业/成本/法规与风险组装结构化证据包",
                depends_on=[],
                parallel_group=None,
                inputs_needed=["project_input"],
                expected_outputs=["evidence_pack"],
                status=TaskStatus.READY,
                priority=1,
            ),
            AgentTask(
                task_id="task_knowledge_base",
                agent=AgentName.KNOWLEDGE_BASE,
                title=f"离线知识库补全「{chain}」上下文",
                objective=(
                    "读取固化产业链骨架/节点画像/六维评价/真实企业信息，"
                    "在联网检索失败或证据过稀时兜底，并丰富 evidence_pack"
                ),
                depends_on=["task_research"],
                parallel_group=None,
                inputs_needed=["evidence_pack", "project_input"],
                expected_outputs=["knowledge_context", "evidence_pack"],
                status=TaskStatus.PENDING,
                priority=2,
            ),
            AgentTask(
                task_id="task_data_cleaning",
                agent=AgentName.DATA_CLEANING,
                title="按建模维度清理行研数据",
                objective=(
                    "对照六维建模与金融量化指标，对证据包做字段筛选、特征工程（0–1）"
                    "与缺失补全，输出 CleanedFeaturePack 供建模消费"
                ),
                depends_on=["task_knowledge_base"],
                parallel_group=None,
                inputs_needed=["evidence_pack", "project_input"],
                expected_outputs=["cleaned_features"],
                status=TaskStatus.PENDING,
                priority=3,
            ),
            AgentTask(
                task_id="task_risk_audit",
                agent=AgentName.RISK_AUDIT,
                title="风险与合规审计",
                objective=(
                    "基于证据包核验法律、合规、舆情、诉讼处罚等风险；"
                    "输出结构化风险结论（等级/类型/影响对象/建议权重），供建模消费"
                ),
                depends_on=["task_knowledge_base"],
                parallel_group="post_research",
                inputs_needed=["evidence_pack"],
                expected_outputs=["risk_annotations"],
                status=TaskStatus.PENDING,
                priority=3,
            ),
        ]

        if include_chain:
            tasks.append(
                AgentTask(
                    task_id="task_chain_prosperity",
                    agent=AgentName.CHAIN_PROSPERITY,
                    title=f"建模「{chain}」链结构与景气度",
                    objective=(
                        "消费清洗特征与风险结论；"
                        "用 networkx 计算 PageRank/协同度；"
                        "对传导效率、价值分配、供需匹配等打分；"
                        "输出 AnalysisReport（断链节点/高价值客群/因果告警）"
                    ),
                    depends_on=[
                        "task_knowledge_base",
                        "task_data_cleaning",
                        "task_risk_audit",
                    ],
                    parallel_group=None,
                    inputs_needed=[
                        "evidence_pack",
                        "knowledge_context",
                        "cleaned_features",
                        "risk_annotations",
                    ],
                    expected_outputs=[
                        "chain_map",
                        "prosperity_scores",
                        "analysis_report",
                    ],
                    status=TaskStatus.PENDING,
                    priority=4,
                )
            )

        report_inputs = ["risk_annotations", "cleaned_features", "knowledge_context"]
        report_deps = [
            "task_knowledge_base",
            "task_data_cleaning",
            "task_risk_audit",
        ]
        if include_chain:
            report_inputs = [
                "chain_map",
                "prosperity_scores",
                "risk_annotations",
                "cleaned_features",
                "knowledge_context",
            ]
            report_deps.append("task_chain_prosperity")

        tasks.append(
            AgentTask(
                task_id="task_report",
                agent=AgentName.REPORT,
                title="分层评价并生成标准格式文档",
                objective=(
                    "综合清洗特征、链结构、景气度建模（含风险与金融因果）进行分层；"
                    "生成标准格式说明文档写入 output/；提交人工确认"
                ),
                depends_on=report_deps,
                parallel_group=None,
                inputs_needed=report_inputs,
                expected_outputs=["report_draft", "answer_md"],
                status=TaskStatus.PENDING,
                priority=5,
            )
        )

        data_requirements = self._default_data_requirements(project)
        gaps = self._detect_gaps(project, artifacts, tasks)
        rerun_decisions = self.decide_rerun(
            project,
            artifacts=artifacts,
            failed_agents=force_rerun,
            human_feedback=human_feedback,
        )

        # 强制重跑：将对应任务重置为 pending/ready
        if force_rerun:
            tasks = self._apply_force_rerun(tasks, force_rerun)

        phase = self._infer_phase(tasks, artifacts)
        if human_feedback and not artifacts.get("human_confirmed"):
            phase = "analyzing" if force_rerun else phase

        global_state = GlobalState(
            project_id=project.project_id,
            industry_chain=chain,
            phase=phase,
            completed_agents=self._completed_agents_from_artifacts(artifacts),
            blocked_agents=[g for g in self._blocked_by_gaps(gaps)],
            artifacts=artifacts,
            human_confirmed=bool(artifacts.get("human_confirmed")),
        )

        summary = (
            f"针对「{chain}」产业链评估项目，按 "
            f"检索 → 数据清理 → 风险审计 → 景气度建模（含金融因果）→ 分层报告 → 人工确认 "
            f"的顺序执行。"
            f"样本企业：{('、'.join(enterprises) if enterprises else '待补全')}。"
        )

        draft = RouterOutput(
            project=project,
            execution_plan_summary=summary,
            tasks=tasks,
            data_requirements=data_requirements,
            gaps=gaps,
            rerun_decisions=rerun_decisions,
            global_state=global_state,
            next_actions=[],
        )
        ready = self.next_ready_tasks(draft)
        draft.next_actions = [
            f"执行任务 {t.task_id}（{t.agent.value}）：{t.title}" for t in ready
        ]
        if gaps:
            blocking = [g for g in gaps if g.severity == "blocking"]
            if blocking:
                draft.next_actions.insert(
                    0,
                    f"优先补齐 {len(blocking)} 项阻断性数据缺口",
                )
        return draft

    def _default_data_requirements(self, project: ProjectInput) -> list[DataRequirement]:
        chain = project.industry_chain
        ents = project.sample_enterprises or [f"{chain}样本企业（待定）"]
        reqs = [
            DataRequirement(
                category="chain",
                name="产业链图谱与关键环节",
                description="上下游结构、关键节点、协同关系，用于位置权重与传导分析",
                required=True,
                target_entities=[chain],
                suggested_sources=["行业研报", "产业链数据库", "公开招投标"],
            ),
            DataRequirement(
                category="macro",
                name="外部环境与政策信号",
                description="支撑景气度六维中的外部环境、供需匹配",
                required=True,
                target_entities=[chain],
                suggested_sources=["政策文件", "海关/进出口", "行业协会统计"],
            ),
            DataRequirement(
                category="chain",
                name="供需与价格/产能指标",
                description="用于供需匹配、价值分配、断链风险判断",
                required=True,
                target_entities=[chain],
                suggested_sources=["产能利用率", "价格走势", "库存与交期"],
            ),
            DataRequirement(
                category="finance",
                name="成本与关键经营指标",
                description="成本结构、价格/毛利等，支撑景气度与价值分配建模",
                required=True,
                target_entities=list(ents) + [chain],
                suggested_sources=["年报/半年报", "行业成本研报", "公告"],
            ),
            DataRequirement(
                category="finance",
                name="结算账期与资金沉淀指标",
                description=(
                    "DSO/DPO、活期沉淀率等，支撑传导效率与招行资金池价值评估；"
                    "由数据清理 Agent 标准化为 0–1 特征"
                ),
                required=False,
                target_entities=list(ents) + [chain],
                suggested_sources=["行内流水", "ERP 账期", "结算账户"],
            ),
            DataRequirement(
                category="chain",
                name="供应商替代性与产销比",
                description="替代性系数、产销比指数，支撑断链风险与供需匹配建模",
                required=True,
                target_entities=list(ents) + [chain],
                suggested_sources=["供应链披露", "产能利用率", "在手订单"],
            ),
            DataRequirement(
                category="risk",
                name="法律合规与舆情风险信息",
                description="诉讼、处罚、合规事件及适用法规，供风险审计产出结构化结论",
                required=True,
                target_entities=list(ents) + [chain],
                suggested_sources=["法规库", "裁判文书", "监管处罚", "舆情监测"],
            ),
            DataRequirement(
                category="enterprise",
                name="企业所属产业链环节与交易关系",
                description="企业在链上的环节归属、客户/供应商关系，支撑风险映射与链结构建模",
                required=True,
                target_entities=list(ents),
                suggested_sources=["招股书", "供应链披露", "产业链数据库"],
            ),
        ]
        return reqs

    def _detect_gaps(
        self,
        project: ProjectInput,
        artifacts: dict[str, Any],
        tasks: list[AgentTask],
    ) -> list[GapItem]:
        gaps: list[GapItem] = []

        if project.evaluation_scope == "full" and not project.sample_enterprises:
            gaps.append(
                GapItem(
                    gap_id="gap_no_enterprises",
                    severity="warning",
                    description="未指定样本企业，风险映射与链上企业归属需先补名单或由检索 Agent 推荐",
                    related_tasks=["task_research", "task_risk_audit"],
                    suggested_action="补充 3–5 家样本企业（龙头/腰部/关键配套）",
                )
            )

        if "evidence_pack" not in artifacts:
            gaps.append(
                GapItem(
                    gap_id="gap_no_evidence",
                    severity="info",
                    description="尚无证据包，需先执行资料检索 Agent",
                    related_tasks=["task_research"],
                    suggested_action="启动 task_research",
                )
            )

        if "cleaned_features" not in artifacts and "evidence_pack" in artifacts:
            gaps.append(
                GapItem(
                    gap_id="gap_no_cleaned",
                    severity="info",
                    description="尚无清洗特征包，需执行数据清理 Agent",
                    related_tasks=["task_data_cleaning", "task_chain_prosperity"],
                    suggested_action="启动 task_data_cleaning",
                )
            )

        # 报告任务存在但关键分析产物缺失
        needed_for_report = []
        task_ids = {t.task_id for t in tasks}
        if "task_risk_audit" in task_ids:
            needed_for_report.append(("risk_annotations", "task_risk_audit"))
        if "task_chain_prosperity" in task_ids:
            needed_for_report.append(("prosperity_scores", "task_chain_prosperity"))

        for key, related in needed_for_report:
            if key not in artifacts and "evidence_pack" in artifacts:
                gaps.append(
                    GapItem(
                        gap_id=f"gap_missing_{key}",
                        severity="blocking",
                        description=f"缺少报告所需产物：{key}",
                        related_tasks=[related, "task_report"],
                        suggested_action=f"执行或重跑 {related}",
                    )
                )

        # 建模依赖风险结论与清洗特征
        if (
            "task_chain_prosperity" in task_ids
            and "risk_annotations" not in artifacts
            and "evidence_pack" in artifacts
        ):
            gaps.append(
                GapItem(
                    gap_id="gap_risk_before_model",
                    severity="blocking",
                    description="建模依赖风险结论，尚无 risk_annotations",
                    related_tasks=["task_risk_audit", "task_chain_prosperity"],
                    suggested_action="先执行 task_risk_audit",
                )
            )
        if (
            "task_chain_prosperity" in task_ids
            and "cleaned_features" not in artifacts
            and "evidence_pack" in artifacts
        ):
            gaps.append(
                GapItem(
                    gap_id="gap_clean_before_model",
                    severity="blocking",
                    description="建模依赖清洗特征，尚无 cleaned_features",
                    related_tasks=["task_data_cleaning", "task_chain_prosperity"],
                    suggested_action="先执行 task_data_cleaning",
                )
            )

        return gaps

    # ------------------------------------------------------------------
    # LLM 增强（可选）
    # ------------------------------------------------------------------

    def _plan_with_llm(
        self,
        project: ProjectInput,
        *,
        artifacts: dict[str, Any],
        human_feedback: str,
        force_rerun: list[AgentName],
    ) -> RouterOutput:
        """调用外部大模型生成计划，再校验并合并为 RouterOutput。"""
        base = self._plan_with_rules(
            project,
            artifacts=artifacts,
            human_feedback=human_feedback,
            force_rerun=force_rerun,
        )

        user_prompt = PLAN_USER_TEMPLATE.format(
            project_id=project.project_id,
            industry_chain=project.industry_chain,
            sample_enterprises=json.dumps(project.sample_enterprises, ensure_ascii=False),
            evaluation_scope=project.evaluation_scope,
            notes=project.notes or "无",
            artifacts_json=json.dumps(artifacts, ensure_ascii=False, default=str),
            human_feedback=human_feedback or "无",
        )

        content = self._chat(SYSTEM_PROMPT, user_prompt)
        data = self._extract_json(content)

        # 用 LLM 的摘要与 next_actions 增强，任务骨架仍以规则为准（保证可调度）
        summary = data.get("execution_plan_summary") or base.execution_plan_summary
        next_actions = data.get("next_actions") or base.next_actions
        phase = data.get("phase") or base.global_state.phase

        llm_gaps_raw = data.get("gaps", [])
        severity_map = {
            "high": "blocking",
            "critical": "blocking",
            "error": "blocking",
            "medium": "warning",
            "low": "info",
        }
        llm_gaps: list[GapItem] = []
        for g in llm_gaps_raw:
            if isinstance(g, dict):
                sev = str(g.get("severity", "info")).lower()
                g = {**g, "severity": severity_map.get(sev, sev)}
                llm_gaps.append(GapItem(**g))
            else:
                llm_gaps.append(g)
        if not llm_gaps:
            llm_gaps = base.gaps

        return base.model_copy(
            update={
                "execution_plan_summary": summary,
                "gaps": llm_gaps,
                "next_actions": next_actions,
                "global_state": base.global_state.model_copy(update={"phase": phase}),
            }
        )

    def _chat(self, system: str, user: str) -> str:
        if self._llm is None:
            raise RuntimeError("LLM 客户端未初始化")
        return self._llm.chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.2,
            model=self.model,
        )

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        text = text.strip()
        # 去掉思维链/说明文字，只取 JSON 对象
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        if fence:
            text = fence.group(1).strip()
        else:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                text = text[start : end + 1]
        return json.loads(text)

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    @staticmethod
    def _artifact_key(agent: AgentName) -> str | None:
        return {
            AgentName.RESEARCH: "evidence_pack",
            AgentName.KNOWLEDGE_BASE: "knowledge_context",
            AgentName.DATA_CLEANING: "cleaned_features",
            AgentName.RISK_AUDIT: "risk_annotations",
            AgentName.CHAIN_PROSPERITY: "prosperity_scores",
            AgentName.REPORT: "report_draft",
        }.get(agent)

    @staticmethod
    def _completed_agents_from_artifacts(artifacts: dict[str, Any]) -> list[AgentName]:
        mapping = {
            "evidence_pack": AgentName.RESEARCH,
            "knowledge_context": AgentName.KNOWLEDGE_BASE,
            "cleaned_features": AgentName.DATA_CLEANING,
            "risk_annotations": AgentName.RISK_AUDIT,
            "prosperity_scores": AgentName.CHAIN_PROSPERITY,
            "report_draft": AgentName.REPORT,
        }
        return [agent for key, agent in mapping.items() if key in artifacts]

    @staticmethod
    def _blocked_by_gaps(gaps: list[GapItem]) -> list[AgentName]:
        blocked: list[AgentName] = []
        for gap in gaps:
            if gap.severity != "blocking":
                continue
            if "task_report" in gap.related_tasks:
                blocked.append(AgentName.REPORT)
        # 去重
        seen: set[AgentName] = set()
        result: list[AgentName] = []
        for a in blocked:
            if a not in seen:
                seen.add(a)
                result.append(a)
        return result

    @staticmethod
    def _apply_force_rerun(
        tasks: list[AgentTask],
        force_rerun: list[AgentName],
    ) -> list[AgentTask]:
        force_set = set(force_rerun)
        updated: list[AgentTask] = []
        for task in tasks:
            if task.agent in force_set:
                status = TaskStatus.READY if not task.depends_on else TaskStatus.PENDING
                updated.append(task.model_copy(update={"status": status}))
            else:
                updated.append(task)
        return updated

    @staticmethod
    def _infer_phase(tasks: list[AgentTask], artifacts: dict[str, Any]) -> str:
        if artifacts.get("human_confirmed"):
            return "done"
        if "report_draft" in artifacts or "answer_md" in artifacts:
            return "human_review"

        status_map = {t.task_id: t.status for t in tasks}
        if status_map.get("task_research") != TaskStatus.DONE and "evidence_pack" not in artifacts:
            return "collecting"

        analysis_ids = [
            tid
            for tid in (
                "task_knowledge_base",
                "task_data_cleaning",
                "task_risk_audit",
                "task_chain_prosperity",
            )
            if tid in status_map
        ]
        if analysis_ids and not all(
            status_map[tid] == TaskStatus.DONE or RouterAgent._artifact_present(tid, artifacts)
            for tid in analysis_ids
        ):
            return "analyzing"

        if "task_report" in status_map:
            return "reporting"
        return "planning"

    @staticmethod
    def _artifact_present(task_id: str, artifacts: dict[str, Any]) -> bool:
        mapping = {
            "task_research": "evidence_pack",
            "task_knowledge_base": "knowledge_context",
            "task_data_cleaning": "cleaned_features",
            "task_risk_audit": "risk_annotations",
            "task_chain_prosperity": "prosperity_scores",
            "task_report": "report_draft",
        }
        key = mapping.get(task_id)
        return bool(key and key in artifacts)
