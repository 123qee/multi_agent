"""主控 Agent：协调路由 → 检索 → 数据清理 → 风险审计 → 景气建模 → 问答报告。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.chain_evaluation import ChainEvaluationAgent
from agents.data_cleaning import DataCleaningAgent
from agents.knowledge_base import KnowledgeBaseAgent
from agents.research import ResearchAgent
from agents.risk_audit import RiskAuditAgent
from agents.router import RouterAgent
from schemas.cleaning import CleanedFeaturePack
from schemas.evaluation import ChainEvaluationOutput
from schemas.project import AgentName, ProjectInput, RouterOutput, TaskStatus
from schemas.risk import EvidencePack, RiskAuditOutput

from .adapters import ReportAdapter, build_evaluation_inputs
from .material_exporter import export_research_materials
from .question_parser import QuestionParser

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_OUTPUT = _ROOT / "output"


class OrchestratorAgent:
    """主控程序 Agent。

    调用链：
    question → 解析 ProjectInput → Router 规划
            → Research 证据包 → KnowledgeBase 兜底丰富
            → DataCleaning → RiskAudit → ChainEvaluation
            → Report/问答 → 写入 output/
    """

    AGENT_NAME = "orchestrator"

    def __init__(
        self,
        *,
        output_dir: str | Path | None = None,
        use_llm: bool = True,
    ) -> None:
        self.output_dir = Path(output_dir) if output_dir else _DEFAULT_OUTPUT
        self.use_llm = use_llm
        self.parser = QuestionParser()
        self.router = RouterAgent(use_llm=use_llm)
        self.research = ResearchAgent(use_llm=use_llm)
        self.knowledge_base = KnowledgeBaseAgent()
        self.data_cleaning = DataCleaningAgent()
        self.risk_audit = RiskAuditAgent(use_llm=use_llm)
        self.chain_eval = ChainEvaluationAgent()
        self.report = ReportAdapter(use_llm=use_llm)

    def run(self, question: str) -> dict[str, Any]:
        """执行完整问答流水线，产物写入 output/，返回结果摘要。"""
        started = datetime.now()
        # 含毫秒，避免批量快测时同一秒 run_id 互相覆盖
        run_id = started.strftime("%Y%m%d_%H%M%S_%f")[:20]
        trace: list[dict[str, Any]] = []

        # 1) 问题解析
        project = self.parser.parse(question, use_llm=self.use_llm)
        trace.append(
            {
                "step": "parse_question",
                "status": "done",
                "project_id": project.project_id,
                "industry_chain": project.industry_chain,
                "enterprises": project.sample_enterprises,
            }
        )

        # 2) 路由规划
        plan = self.router.plan(project)
        trace.append(
            {
                "step": "router_plan",
                "status": "done",
                "phase": plan.global_state.phase,
                "tasks": [t.task_id for t in plan.tasks],
                "summary": plan.execution_plan_summary,
            }
        )

        artifacts: dict[str, Any] = {}
        evidence: EvidencePack | None = None
        cleaned: CleanedFeaturePack | None = None
        risk: RiskAuditOutput | None = None
        evaluation: ChainEvaluationOutput | None = None
        errors: list[str] = []

        # 3) 按 Router 任务顺序调度
        for task in plan.tasks:
            try:
                if task.agent == AgentName.RESEARCH:
                    evidence = self.research.collect(project)
                    artifacts["evidence_pack"] = evidence.model_dump(mode="json")
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="evidence_pack",
                        artifact_value={
                            "status": "ready",
                            "enterprise_count": len(evidence.enterprises),
                            "research_source": (evidence.extras or {}).get("source"),
                        },
                    )
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "enterprises": len(evidence.enterprises),
                            "research_source": (evidence.extras or {}).get("source"),
                            "research_error": getattr(self.research, "last_error", None),
                            "package_count": (evidence.extras or {}).get(
                                "research_package_count"
                            ),
                        }
                    )

                elif task.agent == AgentName.KNOWLEDGE_BASE:
                    kb_out = self.knowledge_base.collect(project, evidence)
                    evidence = kb_out["evidence_pack"]
                    artifacts["evidence_pack"] = evidence.model_dump(mode="json")
                    artifacts["knowledge_context"] = kb_out["knowledge_context"]
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="knowledge_context",
                        artifact_value=kb_out["summary"],
                    )
                    # 同步刷新 evidence_pack 产物元数据
                    plan = plan.model_copy(
                        update={
                            "global_state": plan.global_state.model_copy(
                                update={
                                    "artifacts": {
                                        **plan.global_state.artifacts,
                                        "evidence_pack": {
                                            "status": "ready",
                                            "enterprise_count": len(evidence.enterprises),
                                            "enriched_by": "knowledge_base",
                                            "kb_status": kb_out["summary"].get("status"),
                                        },
                                    }
                                }
                            )
                        }
                    )
                    summary = dict(kb_out["summary"])
                    kb_status = summary.pop("status", None)
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "kb_status": kb_status,
                            **summary,
                        }
                    )

                elif task.agent == AgentName.DATA_CLEANING:
                    if evidence is None:
                        raise RuntimeError("缺少 evidence_pack，无法执行数据清理")
                    cleaned = self.data_cleaning.clean(evidence, project)
                    artifacts["cleaned_features"] = cleaned.model_dump(mode="json")
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="cleaned_features",
                        artifact_value={
                            "feature_count": len(cleaned.features),
                            "enterprise_count": len(cleaned.enterprises),
                            "dimension_hints": len(cleaned.dimension_hints),
                        },
                    )
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "features": len(cleaned.features),
                            "imputation": len(cleaned.imputation_log),
                            "summary": cleaned.summary,
                        }
                    )

                elif task.agent == AgentName.RISK_AUDIT:
                    if evidence is None:
                        raise RuntimeError("缺少 evidence_pack，无法执行风险审计")
                    risk = self.risk_audit.audit(evidence)
                    artifacts["risk_annotations"] = risk.model_dump(mode="json")
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="risk_annotations",
                        artifact_value={
                            "chain_risk_score": risk.chain_risk_score,
                            "annotation_count": len(risk.annotations),
                        },
                    )
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "chain_risk_score": risk.chain_risk_score,
                        }
                    )

                elif task.agent == AgentName.CHAIN_PROSPERITY:
                    if evidence is None:
                        raise RuntimeError("缺少 evidence_pack，无法执行景气建模")
                    industry, corporate = build_evaluation_inputs(
                        project, evidence, risk, cleaned
                    )
                    # 已注入可打分指标的企业从不足名单剔除
                    scored_names = {
                        e.name
                        for e in corporate.enterprises
                        if any(
                            getattr(e, f, None) is not None
                            for f in (
                                "revenue_growth",
                                "gross_margin",
                                "asset_scale",
                                "solvency",
                                "rd_intensity",
                                "supplier_count",
                                "customer_count",
                                "tech_barrier",
                                "market_share",
                                "chain_revenue_share",
                                "order_fulfillment",
                            )
                        )
                    }
                    raw_insufficient = list(
                        (evidence.extras or {}).get("insufficient_data_enterprises")
                        or []
                    )
                    if cleaned is not None:
                        raw_insufficient = [
                            e.name
                            for e in cleaned.enterprises
                            if e.insufficient_data
                        ] or raw_insufficient
                    extras: dict[str, Any] = {
                        "insufficient_data_enterprises": [
                            n for n in raw_insufficient if n not in scored_names
                        ],
                    }
                    if cleaned is not None:
                        extras["chain_metrics"] = dict(cleaned.chain_metrics or {})
                        extras["causality_notes"] = list(cleaned.causality_notes or [])
                        extras["cleaned_dimension_hints"] = [
                            h.model_dump(mode="json") for h in cleaned.dimension_hints
                        ]
                    if risk is not None:
                        model_in = risk.to_model_inputs()
                        extras["risk_weight_by_name"] = model_in.get(
                            "weight_by_target", {}
                        )
                        extras["risk_action_by_name"] = model_in.get(
                            "action_by_target", {}
                        )
                    weights = {"extras": extras}
                    evaluation = self.chain_eval.process(
                        industry, corporate, weights
                    )
                    artifacts["prosperity_scores"] = evaluation.model_dump(mode="json")
                    artifacts["chain_map"] = evaluation.industry_detail.graph_metrics
                    if evaluation.analysis_report is not None:
                        artifacts["analysis_report"] = (
                            evaluation.analysis_report.model_dump(mode="json")
                        )
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="prosperity_scores",
                        artifact_value={
                            "industry_score": evaluation.industry_score,
                            "corporate_count": len(evaluation.corporate_layers),
                        },
                    )
                    plan = plan.model_copy(
                        update={
                            "global_state": plan.global_state.model_copy(
                                update={
                                    "artifacts": {
                                        **plan.global_state.artifacts,
                                        "chain_map": artifacts["chain_map"],
                                    }
                                }
                            )
                        }
                    )
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "industry_score": evaluation.industry_score,
                            "system_alerts": (
                                evaluation.analysis_report.system_alerts
                                if evaluation.analysis_report
                                else []
                            ),
                        }
                    )

                elif task.agent == AgentName.REPORT:
                    qa = self.report.answer(
                        question,
                        project=project,
                        plan_summary=plan.execution_plan_summary,
                        risk=risk,
                        evaluation=evaluation,
                        cleaned=cleaned,
                        artifacts_meta={
                            "keys": list(artifacts.keys()),
                            "phase": plan.global_state.phase,
                        },
                    )
                    artifacts["report_draft"] = qa
                    artifacts["qa_answer"] = qa.get("answer", "")
                    plan = self.router.mark_task_done(
                        plan,
                        task.task_id,
                        artifact_key="report_draft",
                        artifact_value={"ready": True},
                    )
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "done",
                            "answer_source": qa.get("answer_source"),
                        }
                    )

                else:
                    plan = self._mark_skipped(plan, task.task_id)
                    trace.append(
                        {
                            "step": task.task_id,
                            "agent": task.agent.value,
                            "status": "skipped",
                            "reason": "orchestrator 未注册执行器",
                        }
                    )

            except Exception as exc:  # noqa: BLE001
                errors.append(f"{task.task_id}: {exc}")
                trace.append(
                    {
                        "step": task.task_id,
                        "agent": task.agent.value,
                        "status": "failed",
                        "error": str(exc),
                    }
                )
                break

        if "report_draft" not in artifacts:
            qa = self.report.answer(
                question,
                project=project,
                plan_summary=plan.execution_plan_summary,
                risk=risk,
                evaluation=evaluation,
                cleaned=cleaned,
                artifacts_meta={"keys": list(artifacts.keys()), "partial": True},
            )
            artifacts["report_draft"] = qa
            artifacts["qa_answer"] = qa.get("answer", "")
            trace.append(
                {
                    "step": "report_fallback",
                    "status": "done",
                    "note": "前置部分失败或跳过，仍生成问答",
                }
            )

        finished = datetime.now()
        result: dict[str, Any] = {
            "run_id": run_id,
            "question": question,
            "project": project.model_dump(mode="json"),
            "plan_summary": plan.execution_plan_summary,
            "phase": plan.global_state.phase,
            "answer": artifacts.get("qa_answer")
            or (artifacts.get("report_draft") or {}).get("answer", ""),
            "industry_score": evaluation.industry_score if evaluation else None,
            "chain_risk_score": risk.chain_risk_score if risk else None,
            "corporate_layers": [
                {
                    "name": c.name,
                    "score": c.total_score,
                    "layer": c.layer.value,
                    "scored": c.scored,
                    "marketing_tags": c.marketing_tags,
                    "notes": c.notes,
                }
                for c in (evaluation.corporate_layers if evaluation else [])
            ],
            "analysis_report": (
                evaluation.analysis_report.model_dump(mode="json")
                if evaluation and evaluation.analysis_report
                else None
            ),
            "trace": trace,
            "errors": errors,
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": finished.isoformat(timespec="seconds"),
            "duration_sec": round((finished - started).total_seconds(), 2),
        }

        out_paths = self._write_output(
            run_id=run_id,
            question=question,
            result=result,
            plan=plan,
            artifacts=artifacts,
            evidence=evidence,
            cleaned=cleaned,
            risk=risk,
            evaluation=evaluation,
        )
        result["output_files"] = {k: str(v) for k, v in out_paths.items()}
        return result

    @staticmethod
    def _mark_skipped(plan: RouterOutput, task_id: str) -> RouterOutput:
        tasks = []
        for t in plan.tasks:
            if t.task_id == task_id:
                tasks.append(t.model_copy(update={"status": TaskStatus.SKIPPED}))
            else:
                tasks.append(t)
        return plan.model_copy(update={"tasks": tasks})

    def _write_output(
        self,
        *,
        run_id: str,
        question: str,
        result: dict[str, Any],
        plan: RouterOutput,
        artifacts: dict[str, Any],
        evidence: EvidencePack | None,
        cleaned: CleanedFeaturePack | None,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
    ) -> dict[str, Path]:
        run_dir = self.output_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        paths: dict[str, Path] = {}

        answer_path = run_dir / "answer.md"
        answer_body = result.get("answer") or ""
        answer_path.write_text(
            f"# 问答结果\n\n"
            f"**Run ID**: `{run_id}`\n\n"
            f"**问题**: {question}\n\n"
            f"---\n\n{answer_body}\n",
            encoding="utf-8",
        )
        paths["answer_md"] = answer_path

        result_path = run_dir / "result.json"
        result_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        paths["result_json"] = result_path

        plan_path = run_dir / "plan.json"
        plan_path.write_text(
            plan.model_dump_json(indent=2, exclude_none=True),
            encoding="utf-8",
        )
        paths["plan_json"] = plan_path

        if evidence is not None:
            p = run_dir / "evidence_pack.json"
            p.write_text(
                evidence.model_dump_json(indent=2, exclude_none=True),
                encoding="utf-8",
            )
            paths["evidence_pack"] = p
            paths.update(export_research_materials(evidence, run_dir))

        kb_ctx = artifacts.get("knowledge_context")
        if kb_ctx is not None:
            p = run_dir / "knowledge_context.json"
            p.write_text(
                json.dumps(kb_ctx, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            paths["knowledge_context"] = p

        if cleaned is not None:
            p = run_dir / "cleaned_features.json"
            p.write_text(
                cleaned.model_dump_json(indent=2, exclude_none=True),
                encoding="utf-8",
            )
            paths["cleaned_features"] = p

        if risk is not None:
            p = run_dir / "risk_annotations.json"
            p.write_text(
                risk.model_dump_json(indent=2, exclude_none=True),
                encoding="utf-8",
            )
            paths["risk_annotations"] = p

        if evaluation is not None:
            p = run_dir / "prosperity_scores.json"
            p.write_text(
                evaluation.model_dump_json(indent=2, exclude_none=True),
                encoding="utf-8",
            )
            paths["prosperity_scores"] = p

        latest_dir = self.output_dir / "latest"
        latest_dir.mkdir(parents=True, exist_ok=True)
        latest_paths: dict[str, Path] = {}
        for key, src in list(paths.items()):
            dest = latest_dir / src.name
            dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            latest_paths[f"latest_{key}"] = dest
        paths.update(latest_paths)

        index_path = self.output_dir / "index.jsonl"
        with index_path.open("a", encoding="utf-8") as fp:
            fp.write(
                json.dumps(
                    {
                        "run_id": run_id,
                        "question": question,
                        "industry_chain": result.get("project", {}).get(
                            "industry_chain"
                        ),
                        "industry_score": result.get("industry_score"),
                        "dir": str(run_dir),
                        "finished_at": result.get("finished_at"),
                        "errors": result.get("errors"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        paths["index"] = index_path
        return paths
