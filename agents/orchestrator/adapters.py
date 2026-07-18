"""主控流水线中的轻量研究 / 报告适配与数据桥接。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from prompts.industry_playbook import (
    ensure_playbook,
    playbook_brief_for_prompt,
)
from prompts.report_style import (
    REPORT_SYSTEM_PROMPT,
    dim_business_line,
    layer_marketing_line,
    overall_conclusion,
    risk_annotation_business,
    sanitize_internal_jargon,
)
from schemas.cleaning import CleanedFeaturePack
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
    cleaned: CleanedFeaturePack | None = None,
) -> tuple[IndustryData, CorporateData]:
    """将证据包/风险结论/清洗特征桥接为建模 Agent 输入。"""
    chain = project.industry_chain
    industry_path = _INDUSTRY_MAP.get(chain)
    corporate_path = _CORPORATE_MAP.get(chain)

    dim_from_clean: IndustryDimensionScores | None = None
    chain_metrics: dict[str, Any] = {}
    if cleaned is not None:
        # 仅注入较高置信度 / 非纯补全的维度，避免把弱先验当成观测分
        raw: dict[str, float | None] = {
            "break_chain_risk": None,
            "supply_demand_match": None,
            "value_distribution": None,
            "transmission_efficiency": None,
            "enterprise_synergy": None,
            "external_environment": None,
        }
        for h in cleaned.dimension_hints:
            if h.dimension not in raw:
                continue
            if h.score_0_100 is None:
                continue
            if h.inferred and h.confidence < 0.55:
                continue
            raw[h.dimension] = float(h.score_0_100)
        if any(v is not None for v in raw.values()):
            dim_from_clean = IndustryDimensionScores(**raw)
        chain_metrics = dict(cleaned.chain_metrics or {})

    if industry_path and industry_path.exists():
        industry = IndustryData.model_validate_json(
            industry_path.read_text(encoding="utf-8")
        )
        industry = industry.model_copy(
            update={"project_id": project.project_id, "industry_chain": chain}
        )
        # 清洗维度 hint 覆盖样例中的空维度
        if dim_from_clean is not None:
            merged = industry.dimension_scores.model_dump()
            for k, v in dim_from_clean.model_dump().items():
                if v is not None and merged.get(k) is None:
                    merged[k] = v
            industry = industry.model_copy(
                update={
                    "dimension_scores": IndustryDimensionScores(**merged),
                    "capacity_utilization": industry.capacity_utilization
                    or chain_metrics.get("production_sales_ratio"),
                    "inventory_turnover": industry.inventory_turnover
                    or chain_metrics.get("inventory_turnover"),
                    "policy_sentiment": industry.policy_sentiment
                    or chain_metrics.get("policy_sentiment"),
                    "extras": {
                        **(industry.extras or {}),
                        **chain_metrics,
                        "from_data_cleaning": True,
                    },
                }
            )
    else:
        nodes = [e.name for e in evidence.enterprises] or list(
            project.sample_enterprises
        )
        if cleaned is not None and cleaned.enterprises:
            nodes = [e.name for e in cleaned.enterprises] or nodes
        # 顺序链式边仅为拓扑占位，非真实交易图；建模侧应对退化图降权
        edges = [
            ChainEdge(source=nodes[i], target=nodes[i + 1], amount=None)
            for i in range(len(nodes) - 1)
        ]
        industry = IndustryData(
            project_id=project.project_id,
            industry_chain=chain,
            nodes=nodes,
            edges=edges,
            dimension_scores=dim_from_clean or IndustryDimensionScores(),
            capacity_utilization=chain_metrics.get("production_sales_ratio"),
            inventory_turnover=chain_metrics.get("inventory_turnover"),
            policy_sentiment=chain_metrics.get("policy_sentiment"),
            extras={
                "bridged_from": "evidence_pack",
                "synthetic_chain_edges": True,
                "from_data_cleaning": cleaned is not None,
                **chain_metrics,
            },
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
            clean_by_name = {
                e.name: e for e in (cleaned.enterprises if cleaned else [])
            }
            for name in project.sample_enterprises:
                if name in by_name:
                    ent = by_name[name]
                    extras = dict(ent.extras or {})
                    if name in insufficient:
                        extras["insufficient_data"] = True
                    # 用清洗画像补缺字段
                    if name in clean_by_name:
                        ent = _merge_corporate_from_cleaned(ent, clean_by_name[name])
                        extras.update(ent.extras or {})
                    merged.append(ent.model_copy(update={"extras": extras}))
                else:
                    if name in clean_by_name:
                        merged.append(
                            _profile_to_corporate_metrics(clean_by_name[name])
                        )
                    else:
                        merged.append(
                            CorporateMetrics(
                                name=name,
                                risk_weight=1.0,
                                extras={"insufficient_data": True},
                            )
                        )
            # 若本地样例一个都没命中，退回证据包/清洗企业壳
            if any(e.name in by_name for e in merged):
                corporate = corporate.model_copy(update={"enterprises": merged})
            else:
                corporate = _corporate_from_evidence_or_cleaned(
                    project, evidence, cleaned, risk
                )
        elif cleaned is not None and cleaned.enterprises:
            # 无点名企业时，仍用清洗结果增强样例企业指标
            clean_by_name = {e.name: e for e in cleaned.enterprises}
            updated = []
            for ent in corporate.enterprises:
                if ent.name in clean_by_name:
                    updated.append(
                        _merge_corporate_from_cleaned(ent, clean_by_name[ent.name])
                    )
                else:
                    updated.append(ent)
            corporate = corporate.model_copy(update={"enterprises": updated})
    else:
        corporate = _corporate_from_evidence_or_cleaned(
            project, evidence, cleaned, risk
        )

    # 将行研已核验的企业财务指标注入原有 CorporateMetrics，不改变公共 Schema。
    financial_by_entity: dict[str, dict[str, float]] = {}
    for item in evidence.cost_data or []:
        if item.value is None or not item.entity:
            continue
        financial_by_entity.setdefault(item.entity, {})[item.metric] = float(item.value)

    def _lookup_entity_metrics(name: str) -> dict[str, float]:
        if name in financial_by_entity:
            return financial_by_entity[name]
        for key, metrics in financial_by_entity.items():
            if name in key or key in name:
                return metrics
        return {}

    if financial_by_entity and corporate.enterprises:
        enriched: list[CorporateMetrics] = []
        for ent in corporate.enterprises:
            metrics = _lookup_entity_metrics(ent.name)
            if not metrics:
                enriched.append(ent)
                continue
            updates: dict[str, Any] = {}
            for source_metric, target_field in (
                ("revenue_growth", "revenue_growth"),
                ("gross_margin", "gross_margin"),
                ("solvency", "solvency"),
                ("asset_scale", "asset_scale"),
                ("total_assets_2025", "asset_scale"),
                ("total_assets", "asset_scale"),
                ("rd_intensity", "rd_intensity"),
            ):
                if source_metric not in metrics:
                    continue
                # 已有观测值不覆盖
                if getattr(ent, target_field, None) is not None and target_field not in updates:
                    continue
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


def _profile_to_corporate_metrics(profile: Any) -> CorporateMetrics:
    from schemas.cleaning import EnterpriseCleanedProfile

    if not isinstance(profile, EnterpriseCleanedProfile):
        return CorporateMetrics(name=str(getattr(profile, "name", "")))
    return CorporateMetrics(
        enterprise_id=profile.enterprise_id or profile.name,
        name=profile.name,
        revenue_growth=profile.revenue_growth,
        gross_margin=profile.gross_margin,
        supplier_count=profile.supplier_count,
        customer_count=profile.customer_count,
        rd_intensity=profile.rd_intensity,
        asset_scale=profile.asset_scale,
        solvency=profile.solvency,
        tech_barrier=profile.tech_barrier,
        market_share=profile.market_share,
        extras={
            "insufficient_data": profile.insufficient_data,
            "dso_days": profile.dso_days,
            "dpo_days": profile.dpo_days,
            "substitution_index": profile.substitution_index,
            "production_sales_ratio": profile.production_sales_ratio,
            "demand_deposit_retention": profile.demand_deposit_retention,
            "features_01": profile.features_01,
            **(profile.extras or {}),
        },
    )


def _merge_corporate_from_cleaned(
    ent: CorporateMetrics, profile: Any
) -> CorporateMetrics:
    """用清洗画像填补样例企业中的空字段。"""
    updates: dict[str, Any] = {}
    mapping = (
        ("revenue_growth", "revenue_growth"),
        ("gross_margin", "gross_margin"),
        ("supplier_count", "supplier_count"),
        ("customer_count", "customer_count"),
        ("rd_intensity", "rd_intensity"),
        ("asset_scale", "asset_scale"),
        ("solvency", "solvency"),
        ("tech_barrier", "tech_barrier"),
        ("market_share", "market_share"),
    )
    for ent_key, prof_key in mapping:
        if getattr(ent, ent_key) is None and getattr(profile, prof_key, None) is not None:
            updates[ent_key] = getattr(profile, prof_key)
    extras = dict(ent.extras or {})
    if getattr(profile, "insufficient_data", False):
        extras["insufficient_data"] = True
    for k in (
        "dso_days",
        "dpo_days",
        "substitution_index",
        "production_sales_ratio",
        "demand_deposit_retention",
        "features_01",
    ):
        val = getattr(profile, k, None)
        if val is not None:
            extras[k] = val
    updates["extras"] = extras
    return ent.model_copy(update=updates)


def _corporate_from_evidence_or_cleaned(
    project: ProjectInput,
    evidence: EvidencePack,
    cleaned: CleanedFeaturePack | None,
    risk: RiskAuditOutput | None,
) -> CorporateData:
    chain = project.industry_chain
    risk_weights: dict[str, float] = {}
    if risk is not None:
        try:
            model_in = risk.to_model_inputs()
            risk_weights = {
                k: float(v) for k, v in model_in.get("weight_by_target", {}).items()
            }
        except Exception:
            risk_weights = {}

    insufficient = {
        str(x)
        for x in ((evidence.extras or {}).get("insufficient_data_enterprises") or [])
        if str(x).strip()
    }
    if cleaned is not None and cleaned.enterprises:
        ents = []
        for p in cleaned.enterprises:
            m = _profile_to_corporate_metrics(p)
            ents.append(
                m.model_copy(
                    update={"risk_weight": risk_weights.get(p.name, 1.0)}
                )
            )
        return CorporateData(
            project_id=project.project_id,
            industry_chain=chain,
            enterprises=ents,
        )

    ents: list[CorporateMetrics] = []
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
    return CorporateData(
        project_id=project.project_id,
        industry_chain=chain,
        enterprises=ents,
    )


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
        cleaned: CleanedFeaturePack | None = None,
        artifacts_meta: dict[str, Any],
    ) -> dict[str, Any]:
        # 任意产业链先解析一线速查（精修/缓存/LLM/启发式），供规则稿与成稿共用
        playbook = ensure_playbook(
            project.industry_chain,
            list(project.sample_enterprises or []),
            llm=self._llm if self.use_llm else None,
        )
        rule_answer = self._answer_with_rules(
            question,
            project=project,
            plan_summary=plan_summary,
            risk=risk,
            evaluation=evaluation,
            cleaned=cleaned,
            playbook=playbook,
        )
        if self.use_llm and self._llm is not None:
            try:
                llm_answer = self._answer_with_llm(
                    question,
                    project=project,
                    risk=risk,
                    evaluation=evaluation,
                    cleaned=cleaned,
                    draft=rule_answer["answer"],
                    playbook=playbook,
                )
                if llm_answer:
                    rule_answer["answer"] = llm_answer
                    rule_answer["answer_source"] = "llm"
            except Exception:
                rule_answer["answer_source"] = "rules_fallback"
        else:
            rule_answer["answer_source"] = "rules"

        rule_answer["artifacts_meta"] = artifacts_meta
        rule_answer["playbook_source"] = playbook.source
        return rule_answer

    def _answer_with_rules(
        self,
        question: str,
        *,
        project: ProjectInput,
        plan_summary: str,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
        cleaned: CleanedFeaturePack | None = None,
        playbook=None,
    ) -> dict[str, Any]:
        """生成对公可读的业务诊断报告（隐藏建模底稿）。"""
        from prompts.industry_playbook import IndustryPlaybook

        _ = plan_summary  # 执行计划仅供内部调度，不写入对外报告
        pb: IndustryPlaybook = playbook or ensure_playbook(
            project.industry_chain,
            list(project.sample_enterprises or []),
        )
        chain = project.industry_chain or "目标"
        lines: list[str] = []
        lines.append(f"【{chain}产业链业务诊断报告】")
        lines.append("")

        alerts: list[str] = []
        if cleaned and cleaned.causality_notes:
            alerts.extend(cleaned.causality_notes[:3])
        if evaluation and evaluation.analysis_report:
            alerts.extend(evaluation.analysis_report.system_alerts[:3])
        # 去重保序
        seen: set[str] = set()
        uniq_alerts: list[str] = []
        for a in alerts:
            if a and a not in seen:
                seen.add(a)
                uniq_alerts.append(a)

        score = evaluation.industry_score if evaluation else None
        inferred_ratio = None
        if evaluation is not None and evaluation.industry_detail.dimensions:
            dims = evaluation.industry_detail.dimensions
            inferred_ratio = sum(1 for d in dims if d.inferred) / max(len(dims), 1)
        lines.append(
            f"总体结论：{overall_conclusion(score, uniq_alerts, inferred_ratio=inferred_ratio)}"
        )
        if project.sample_enterprises:
            lines.append(f"样本企业：{'、'.join(project.sample_enterprises)}。")
        lines.append("")

        # —— 一、风险预警 ——
        lines.append("一、风险预警（重点关注）")
        lines.append("")
        primary_alert = uniq_alerts[0] if uniq_alerts else "链条运行相对平稳，维持常规监测。"
        lines.append(f"诊断结论：{primary_alert}")
        if len(uniq_alerts) > 1:
            for a in uniq_alerts[1:3]:
                lines.append(f"补充观测：{a}")
        lines.append("")

        # 维度业务解读：优先供需/外部环境/断链作为预警段
        dim_scores = self._dim_score_map(evaluation, cleaned)
        focus_keys = (
            "supply_demand_match",
            "value_distribution",
            "transmission_efficiency",
            "break_chain_risk",
            "external_environment",
        )
        biz_findings = [
            dim_business_line(k, dim_scores.get(k))
            for k in focus_keys
            if dim_scores.get(k) is not None
        ]
        if biz_findings:
            lines.append("业务判断：")
            for f in biz_findings[:4]:
                lines.append(f"- {f}")
            lines.append("")

        if risk is not None and risk.annotations:
            lines.append("业务告警：")
            cost_anns = [
                a
                for a in risk.annotations
                if str(getattr(a.risk_type, "value", a.risk_type)) == "cost_anomaly"
            ]
            other_anns = [a for a in risk.annotations if a not in cost_anns]
            for ann in (cost_anns + other_anns)[:4]:
                lines.append(f"- {risk_annotation_business(ann)}")
            # 授信动作收口
            if cost_anns:
                names = "、".join(dict.fromkeys(a.target for a in cost_anns if a.target))
                lines.append(
                    f"授信动作：对{names or '相关企业'}近期审慎审批新增经营性贷款，"
                    "重点监控合同负债、存货周转与毛利修复情况。"
                )
            elif any(
                str(getattr(a.action, "value", a.action)) in {"watch", "downgrade"}
                for a in risk.annotations
            ):
                lines.append(
                    "授信动作：对触及盯梢/下调的企业提高贷后频率，暂缓激进扩额。"
                )
            lines.append("")
        elif uniq_alerts:
            lines.append(
                "授信动作：将该客群标记为高经营关注，审慎扩额，先压库存风险再谈新增。"
            )
            lines.append("")

        # —— 二、价值穿透与分层 ——
        lines.append("二、价值穿透与分层策略")
        lines.append("")
        synergy = dim_scores.get("enterprise_synergy")
        if synergy is not None:
            lines.append(dim_business_line("enterprise_synergy", synergy))
        if pb.key_segments:
            lines.append(
                "产业链关注环节："
                + " / ".join(pb.key_segments[:4])
                + "。"
            )
        if pb.pm_watchpoints:
            lines.append(f"一线盯梢要点：{pb.pm_watchpoints[0]}。")
        lines.append("")

        if evaluation and evaluation.corporate_layers:
            lines.append("企业分层诊断：")
            for c in evaluation.corporate_layers:
                role = pb.enterprise_roles.get(c.name)
                if not c.scored or c.layer.value == "数据不足":
                    lines.append(
                        f"- {c.name}：暂无法分层，待补齐经营/财务证据后再评；"
                        "勿按低分层或经营很差解读。"
                    )
                else:
                    lines.append(
                        f"- {layer_marketing_line(c.name, c.layer.value, role)}"
                    )
            lines.append("")

            lines.append("差异化营销建议：")
            report = evaluation.analysis_report
            hv_names = {
                str(n.get("name"))
                for n in ((report.high_value_targets if report else []) or [])
                if n.get("name")
            }
            for c in evaluation.corporate_layers:
                if not c.scored or c.layer.value == "数据不足":
                    lines.append(
                        f"- {c.name}：先完成尽调补证（订单、毛利、账期、供应商集中度），"
                        "再匹配产品方案。"
                    )
                    continue
                action = self._enterprise_product_action(
                    c.name, c.layer.value, c.name in hv_names, pb
                )
                lines.append(f"- {c.name}：{action}")
            lines.append("")
        else:
            lines.append(
                "企业分层诊断：本轮未形成可落地的企业分层，建议补样本企业后再做差异化营销。"
            )
            lines.append("")

        # —— 三、授信盯梢 ——
        lines.append("三、授信盯梢建议")
        lines.append("")
        br = dim_scores.get("break_chain_risk")
        ext = dim_scores.get("external_environment")
        if br is not None and br < 55:
            lines.append(
                "断链风险：上游关键投入依赖度偏高，需盯梢是否因突发供应异常导致产能停滞，"
                "特别关注前五大供应商账期与集中度波动。"
            )
        else:
            lines.append(
                "断链风险：供应韧性整体尚可，仍建议例行核验核心供应商替代周期与大客户集中度。"
            )

        if evaluation and evaluation.analysis_report and evaluation.analysis_report.top_risk_nodes:
            names = "、".join(
                str(n.get("name"))
                for n in evaluation.analysis_report.top_risk_nodes[:3]
                if n.get("name")
            )
            if names:
                lines.append(
                    f"重点盯梢客户：{names}——关注大客户/核心供应商集中度与账期弹性。"
                )

        if ext is not None and ext < 40:
            lines.append(
                "授信调整：行业处于政策与贸易环境敏感期，建议将贷后检查从季度提升为月度盯梢，"
                "特别关注大客户回款节奏与出口/补贴政策变化。"
            )
        elif score is not None and score < 55:
            inferred_n = 0
            dim_n = 0
            if evaluation is not None:
                dims = evaluation.industry_detail.dimensions or []
                dim_n = len(dims)
                inferred_n = sum(1 for d in dims if d.inferred)
            if dim_n and inferred_n >= max(1, int(dim_n * 0.67)):
                lines.append(
                    "授信调整：六维多为缺数推断，综合分可信度不足，不宜按「景气偏弱」收紧；"
                    "建议先补交易图/订单与财报核验，再定贷后频率。"
                )
            else:
                lines.append(
                    "授信调整：景气偏弱，建议提高贷后频率至月度，严控新增经营贷，先看回款再谈续作。"
                )
        else:
            lines.append(
                "授信调整：维持现有授信节奏，但对告警客群加密存货与合同负债跟踪；"
                "回款恶化时即时压降短贷敞口。"
            )

        if risk is not None and risk.gaps:
            lines.append("")
            lines.append("待补证据（影响授信判断）：")
            for g in risk.gaps[:3]:
                tip = f"；建议：{g.suggested_action}" if g.suggested_action else ""
                lines.append(f"- {g.description}{tip}")

        body = sanitize_internal_jargon("\n".join(lines))
        return {
            "question": question,
            "answer": body,
            "industry_chain": project.industry_chain,
            "project_id": project.project_id,
        }

    @staticmethod
    def _dim_score_map(
        evaluation: ChainEvaluationOutput | None,
        cleaned: CleanedFeaturePack | None,
    ) -> dict[str, float]:
        out: dict[str, float] = {}
        if evaluation is not None:
            for d in evaluation.industry_detail.dimensions:
                if d.raw_score is not None:
                    out[d.dimension] = float(d.raw_score)
        if cleaned is not None:
            for h in cleaned.dimension_hints:
                if h.dimension not in out and h.score_0_100 is not None:
                    # 低置信补全不进对外主叙事
                    if h.inferred and h.confidence < 0.55:
                        continue
                    out[h.dimension] = float(h.score_0_100)
        return out

    @staticmethod
    def _enterprise_product_action(
        name: str,
        layer: str,
        is_high_value: bool,
        playbook,
    ) -> str:
        """按分层给出产品锁定动作（指挥口令，非算法标签）。"""
        role = (playbook.enterprise_roles or {}).get(name, "")
        if layer == "核心" or is_high_value:
            return (
                "建议作为链式获客入口：推动结算归集与现金管理绑定核心结算通道，"
                "并以供应链金融/保理向其上下游批量延伸。"
                + (f"结合其产业角色（{role}）做总对总方案。" if role else "")
            )
        if layer == "骨干":
            return (
                "侧重场景共建：优先匹配供应链金融与应收类产品，"
                "协助优化上下游账期与现金流传导，逐步提升结算沉淀。"
            )
        if layer == "基础":
            return (
                "标准产品包切入：以经营周转类产品与账户服务为主，"
                "同步辅导其存货与合同负债管理；条件成熟再升级链式合作。"
            )
        if layer == "边缘":
            return "观察培育、低成本触达；回款与毛利改善前不激进扩额。"
        return "待补证后匹配产品方案。"

    def _answer_with_llm(
        self,
        question: str,
        *,
        project: ProjectInput,
        risk: RiskAuditOutput | None,
        evaluation: ChainEvaluationOutput | None,
        cleaned: CleanedFeaturePack | None = None,
        draft: str,
        playbook=None,
    ) -> str:
        assert self._llm is not None
        pb = playbook or ensure_playbook(
            project.industry_chain,
            list(project.sample_enterprises or []),
            llm=self._llm,
        )
        playbook_text = playbook_brief_for_prompt(
            project.industry_chain,
            list(project.sample_enterprises or []),
            playbook=pb,
        )
        dim_scores = self._dim_score_map(evaluation, cleaned)
        # 只给 LLM 业务语义上下文，不塞权重/容错/英文特征名
        context: dict[str, Any] = {
            "industry_chain": project.industry_chain,
            "enterprises": project.sample_enterprises,
            "industry_lens": playbook_text,
            "overall_score_band": (
                "偏强"
                if evaluation and evaluation.industry_score >= 75
                else "平稳"
                if evaluation and evaluation.industry_score >= 55
                else "偏弱"
                if evaluation
                else "未知"
            ),
            "business_dimension_views": [
                dim_business_line(k, v) for k, v in dim_scores.items()
            ],
            "causality_alerts": (
                list(cleaned.causality_notes[:5]) if cleaned else []
            )
            + (
                list(evaluation.analysis_report.system_alerts[:5])
                if evaluation and evaluation.analysis_report
                else []
            ),
            "risk_alerts_business": [
                risk_annotation_business(a)
                for a in (risk.annotations if risk else [])[:6]
            ],
            "watch_clients": [
                {
                    "name": n.get("name"),
                    "reason": n.get("reason"),
                }
                for n in (
                    (evaluation.analysis_report.top_risk_nodes if evaluation and evaluation.analysis_report else [])
                    or []
                )[:5]
            ],
            "priority_clients": [
                {
                    "name": n.get("name"),
                    "layer": n.get("layer"),
                    "reason": n.get("reason"),
                }
                for n in (
                    (evaluation.analysis_report.high_value_targets if evaluation and evaluation.analysis_report else [])
                    or []
                )[:5]
            ],
            "layers": [
                {
                    "name": c.name,
                    "layer": c.layer.value,
                    "scored": c.scored,
                    "product_action": (
                        self._enterprise_product_action(
                            c.name, c.layer.value, False, pb
                        )
                        if c.scored and c.layer.value != "数据不足"
                        else "待补证后再评"
                    ),
                    "role_hint": pb.enterprise_roles.get(c.name),
                }
                for c in (evaluation.corporate_layers if evaluation else [])
            ],
            "pm_watchpoints": list(pb.pm_watchpoints[:4]),
        }
        content = self._llm.chat(
            [
                {
                    "role": "system",
                    "content": REPORT_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": (
                        f"用户问题：{question}\n\n"
                        f"{playbook_text}\n\n"
                        f"业务上下文（已翻译，勿还原成算法术语）："
                        f"{json.dumps(context, ensure_ascii=False)}\n\n"
                        f"规则草稿（请润色为投研日报口吻，可微调结构但必须保留"
                        f"总体结论→风险预警→分层营销→授信盯梢；"
                        f"禁止加入建模/权重/容错细节）：\n{draft}\n\n"
                        "请输出最终业务诊断报告。"
                    ),
                },
            ],
            temperature=0.3,
        )
        return sanitize_internal_jargon(content.strip())
