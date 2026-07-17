"""主控流水线中的轻量研究 / 报告适配与数据桥接。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from schemas.evaluation import (
    ChainEdge,
    ChainEvaluationOutput,
    CorporateData,
    CorporateMetrics,
    IndustryData,
    IndustryDimensionScores,
)
from schemas.project import ProjectInput
from schemas.risk import (
    EvidencePack,
    RiskAuditOutput,
)

_ROOT = Path(__file__).resolve().parents[2]
_EXAMPLES = _ROOT / "examples"

_INDUSTRY_MAP: dict[str, Path] = {
    "半导体": _EXAMPLES / "industry_data_semiconductor.json",
    "芯片": _EXAMPLES / "industry_data_semiconductor.json",
    "集成电路": _EXAMPLES / "industry_data_semiconductor.json",
}

_CORPORATE_MAP: dict[str, Path] = {
    "半导体": _EXAMPLES / "corporate_data_semiconductor.json",
    "芯片": _EXAMPLES / "corporate_data_semiconductor.json",
    "集成电路": _EXAMPLES / "corporate_data_semiconductor.json",
}


def build_evaluation_inputs(
    project: ProjectInput,
    evidence: EvidencePack,
    risk: RiskAuditOutput | None = None,
) -> tuple[IndustryData, CorporateData]:
    """将证据包/风险结论桥接为建模 Agent 输入。"""
    chain = project.industry_chain
    industry_path = _INDUSTRY_MAP.get(chain)
    corporate_path = _CORPORATE_MAP.get(chain)

    if industry_path and industry_path.exists():
        industry = IndustryData.model_validate_json(
            industry_path.read_text(encoding="utf-8")
        )
        industry = industry.model_copy(
            update={"project_id": project.project_id, "industry_chain": chain}
        )
    else:
        nodes = [e.name for e in evidence.enterprises] or list(
            project.sample_enterprises
        )
        # 顺序链式边，缺交易额时由建模侧兜底
        edges = [
            ChainEdge(source=nodes[i], target=nodes[i + 1], amount=None)
            for i in range(len(nodes) - 1)
        ]
        industry = IndustryData(
            project_id=project.project_id,
            industry_chain=chain,
            nodes=nodes,
            edges=edges,
            dimension_scores=IndustryDimensionScores(),
            extras={"bridged_from": "evidence_pack"},
        )

    if corporate_path and corporate_path.exists():
        corporate = CorporateData.model_validate_json(
            corporate_path.read_text(encoding="utf-8")
        )
        corporate = corporate.model_copy(
            update={"project_id": project.project_id, "industry_chain": chain}
        )
        # 若问题点名了企业，优先保留命中集合，否则用全量样例
        if project.sample_enterprises:
            wanted = set(project.sample_enterprises)
            by_name = {e.name: e for e in corporate.enterprises}
            merged: list[CorporateMetrics] = []
            insufficient = {
                str(x)
                for x in ((evidence.extras or {}).get("insufficient_data_enterprises") or [])
                if str(x).strip()
            }
            for name in project.sample_enterprises:
                if name in by_name:
                    ent = by_name[name]
                    extras = dict(ent.extras or {})
                    if name in insufficient:
                        extras["insufficient_data"] = True
                    merged.append(ent.model_copy(update={"extras": extras}))
                else:
                    merged.append(
                        CorporateMetrics(
                            name=name,
                            risk_weight=1.0,
                            extras={"insufficient_data": True},
                        )
                    )
            # 若本地样例一个都没命中，退回证据包企业壳
            if any(e.name in by_name for e in merged):
                corporate = corporate.model_copy(update={"enterprises": merged})
            else:
                corporate = CorporateData(
                    project_id=project.project_id,
                    industry_chain=chain,
                    enterprises=[
                        CorporateMetrics(
                            enterprise_id=e.enterprise_id or e.name,
                            name=e.name,
                            extras={
                                "insufficient_data": e.name in insufficient
                                or "数据不足" in (e.notes or "")
                            },
                        )
                        for e in (evidence.enterprises or [])
                    ]
                    or [
                        CorporateMetrics(
                            name=n,
                            extras={"insufficient_data": True},
                        )
                        for n in project.sample_enterprises
                    ],
                )
    else:
        risk_weights: dict[str, float] = {}
        if risk is not None:
            try:
                model_in = risk.to_model_inputs()
                risk_weights = {
                    k: float(v) for k, v in model_in.get("weight_by_target", {}).items()
                }
            except Exception:
                risk_weights = {}

        ents: list[CorporateMetrics] = []
        insufficient = {
            str(x)
            for x in ((evidence.extras or {}).get("insufficient_data_enterprises") or [])
            if str(x).strip()
        }
        for e in evidence.enterprises or []:
            note = e.notes or ""
            is_insufficient = (
                e.name in insufficient
                or "数据不足" in note
                or "未返回" in note
            )
            ents.append(
                CorporateMetrics(
                    enterprise_id=e.enterprise_id or e.name,
                    name=e.name,
                    risk_weight=risk_weights.get(e.name, 1.0),
                    extras={"insufficient_data": is_insufficient},
                )
            )
        if not ents:
            for n in project.sample_enterprises:
                ents.append(
                    CorporateMetrics(
                        name=n,
                        risk_weight=risk_weights.get(n, 1.0),
                        extras={"insufficient_data": n in insufficient or True},
                    )
                )
        corporate = CorporateData(
            project_id=project.project_id,
            industry_chain=chain,
            enterprises=ents,
        )

    # 将行研已核验的企业财务指标注入原有 CorporateMetrics，不改变公共 Schema。
    financial_by_entity: dict[str, dict[str, float]] = {}
    for item in evidence.cost_data or []:
        if item.value is None or not item.entity:
            continue
        financial_by_entity.setdefault(item.entity, {})[item.metric] = float(item.value)
    if financial_by_entity and corporate.enterprises:
        enriched: list[CorporateMetrics] = []
        for ent in corporate.enterprises:
            metrics = financial_by_entity.get(ent.name, {})
            if not metrics:
                enriched.append(ent)
                continue
            updates: dict[str, Any] = {}
            for source_metric, target_field in (
                ("revenue_growth", "revenue_growth"),
                ("gross_margin", "gross_margin"),
                ("solvency", "solvency"),
            ):
                if source_metric in metrics:
                    updates[target_field] = metrics[source_metric]
            extras = dict(ent.extras or {})
            extras["financial_metrics_from_research"] = sorted(metrics)
            if updates:
                extras["insufficient_data"] = False
            updates["extras"] = extras
            enriched.append(ent.model_copy(update=updates))
        corporate = corporate.model_copy(update={"enterprises": enriched})

    # 风险权重注入到已有企业
    if risk is not None and corporate.enterprises:
        try:
            weights = risk.to_model_inputs().get("weight_by_target", {})
        except Exception:
            weights = {}
        if weights:
            updated = []
            for ent in corporate.enterprises:
                w = weights.get(ent.name)
                if w is not None:
                    updated.append(ent.model_copy(update={"risk_weight": float(w)}))
                else:
                    updated.append(ent)
            corporate = corporate.model_copy(update={"enterprises": updated})

    return industry, corporate


class ReportAdapter:
    """问答与报告生成：综合产物写自然语言回答。"""

    def __init__(self, *, use_llm: bool = True) -> None:
        self.use_llm = use_llm
        self._llm = None
        if use_llm:
            try:
                from llm.client import get_llm_client

                self._llm = get_llm_client()
            except Exception:
                self._llm = None
                self.use_llm = False

    def answer(
        self,
        question: str,
        *,
        project: ProjectInput,
        plan_summary: str,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
        artifacts_meta: dict[str, Any],
    ) -> dict[str, Any]:
        rule_answer = self._answer_with_rules(
            question,
            project=project,
            plan_summary=plan_summary,
            risk=risk,
            evaluation=evaluation,
        )
        if self.use_llm and self._llm is not None:
            try:
                llm_answer = self._answer_with_llm(
                    question,
                    project=project,
                    risk=risk,
                    evaluation=evaluation,
                    draft=rule_answer["answer"],
                )
                if llm_answer:
                    rule_answer["answer"] = llm_answer
                    rule_answer["answer_source"] = "llm"
            except Exception:
                rule_answer["answer_source"] = "rules_fallback"
        else:
            rule_answer["answer_source"] = "rules"

        rule_answer["artifacts_meta"] = artifacts_meta
        return rule_answer

    def _answer_with_rules(
        self,
        question: str,
        *,
        project: ProjectInput,
        plan_summary: str,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
    ) -> dict[str, Any]:
        lines: list[str] = []
        lines.append(f"【问题】{question}")
        lines.append("")
        lines.append(f"【评估对象】{project.industry_chain}产业链")
        if project.sample_enterprises:
            lines.append(f"【样本企业】{'、'.join(project.sample_enterprises)}")
        lines.append("")
        lines.append(f"【执行计划】{plan_summary}")
        lines.append("")

        if risk is not None:
            lines.append("【风险审计】")
            lines.append(f"- 整链风险分：{risk.chain_risk_score}")
            lines.append(f"- 结论摘要：{risk.summary}")
            if risk.enterprise_scores:
                top = sorted(
                    risk.enterprise_scores.items(),
                    key=lambda x: x[1],
                    reverse=True,
                )[:5]
                lines.append(
                    "- 企业风险分："
                    + "；".join(f"{n}={s}" for n, s in top)
                )
            lines.append("")

        if evaluation is not None:
            lines.append("【景气度与企业分层】")
            lines.append(f"- 产业链景气度总分：{evaluation.industry_score}/100")
            lines.append(f"- 摘要：{evaluation.summary}")
            dim_txt = "；".join(
                f"{d.label}{d.raw_score}"
                for d in evaluation.industry_detail.dimensions
            )
            if dim_txt:
                lines.append(f"- 六维得分：{dim_txt}")
            if evaluation.corporate_layers:
                lines.append("- 企业分层：")
                for c in evaluation.corporate_layers:
                    tags = "、".join(c.marketing_tags[:3])
                    if not c.scored or c.layer.value == "数据不足":
                        lines.append(
                            f"  · [数据不足] {c.name} 综合分=无法评分；"
                            f"{c.notes or '行研未提供可打分证据，拒绝用 0 分代替。'}"
                        )
                    else:
                        lines.append(
                            f"  · [{c.layer.value}] {c.name} "
                            f"综合分={c.total_score}；营销标签：{tags}"
                        )
            lines.append("")

        lines.append("【回答要点】")
        if evaluation is not None:
            score = evaluation.industry_score
            if score >= 75:
                tone = "整体景气偏强，可对核心/骨干企业优先配置资源"
            elif score >= 55:
                tone = "景气中性略偏强，建议按分层差异化推进合作"
            else:
                tone = "景气偏弱，宜控制敞口并以观察培育为主"
            lines.append(f"1. {tone}（景气度 {score}）。")
        if risk is not None:
            lines.append(
                f"2. 风险侧整链分 {risk.chain_risk_score}；"
                "对企业总分的降权仅适用于有证据的风险，缺数据企业不做 0 分处理。"
            )
        if evaluation and evaluation.corporate_layers:
            core = [c.name for c in evaluation.corporate_layers if c.layer.value == "核心"]
            backbone = [
                c.name for c in evaluation.corporate_layers if c.layer.value == "骨干"
            ]
            insufficient = [
                c.name
                for c in evaluation.corporate_layers
                if (not c.scored) or c.layer.value == "数据不足"
            ]
            lines.append(
                "3. 分层结果："
                + (f"核心 {('、'.join(core) if core else '无')}；")
                + (f"骨干 {('、'.join(backbone) if backbone else '无')}。"
                   )
                + (
                    f" 数据不足暂未评分：{'、'.join(insufficient)}。"
                    if insufficient
                    else ""
                )
            )
        lines.append("4. 详细结构化结果见同目录 JSON 产物。")
        return {
            "question": question,
            "answer": "\n".join(lines),
            "industry_chain": project.industry_chain,
            "project_id": project.project_id,
        }

    def _answer_with_llm(
        self,
        question: str,
        *,
        project: ProjectInput,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
        draft: str,
    ) -> str:
        assert self._llm is not None
        context = {
            "industry_chain": project.industry_chain,
            "enterprises": project.sample_enterprises,
            "risk_summary": risk.summary if risk else None,
            "chain_risk_score": risk.chain_risk_score if risk else None,
            "industry_score": evaluation.industry_score if evaluation else None,
            "eval_summary": evaluation.summary if evaluation else None,
            "layers": [
                {
                    "name": c.name,
                    "score": c.total_score,
                    "layer": c.layer.value,
                    "scored": c.scored,
                    "notes": c.notes,
                    "tags": c.marketing_tags,
                }
                for c in (evaluation.corporate_layers if evaluation else [])
            ],
        }
        content = self._llm.chat(
            [
                {
                    "role": "system",
                    "content": (
                        "你是产业链景气度与企业价值评价助手。"
                        "基于给定结构化结果回答用户问题，要求：中文、简洁、可执行；"
                        "不要编造未提供的数据；可引用规则草稿中的数字。"
                        "若企业 scored=false 或 layer=数据不足：必须明确写「数据不足，无法评分」，"
                        "禁止把缺失说成 0 分、边缘层或经营很差。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"用户问题：{question}\n\n"
                        f"结构化上下文：{json.dumps(context, ensure_ascii=False)}\n\n"
                        f"规则草稿：\n{draft}\n\n"
                        "请给出最终回答（可分点，不要输出 JSON）。"
                    ),
                },
            ],
            temperature=0.3,
        )
        return content.strip()
