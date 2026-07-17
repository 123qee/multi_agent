"""主控流水线中的轻量研究 / 报告适配与数据桥接。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from prompts.industry_playbook import (
    banking_lens_for_dimension,
    ensure_playbook,
    playbook_brief_for_prompt,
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
            dimension_scores=dim_from_clean or IndustryDimensionScores(),
            capacity_utilization=chain_metrics.get("production_sales_ratio"),
            inventory_turnover=chain_metrics.get("inventory_turnover"),
            policy_sentiment=chain_metrics.get("policy_sentiment"),
            extras={
                "bridged_from": "evidence_pack",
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
        from prompts.industry_playbook import IndustryPlaybook

        pb: IndustryPlaybook = playbook or ensure_playbook(
            project.industry_chain,
            list(project.sample_enterprises or []),
        )
        lines: list[str] = []
        lines.append(f"【问题】{question}")
        lines.append("")
        lines.append(f"【评估对象】{project.industry_chain}产业链")
        if project.sample_enterprises:
            lines.append(f"【样本企业】{'、'.join(project.sample_enterprises)}")
        lines.append("")
        lines.append(f"【执行计划】{plan_summary}")
        lines.append("")

        if cleaned is not None:
            lines.append("【数据清理】")
            lines.append(f"- 摘要：{cleaned.summary}")
            if cleaned.dimension_hints:
                lines.append("- 六维特征 hint（0–100）：")
                for h in cleaned.dimension_hints:
                    src = "推断/补全" if h.inferred else "观测"
                    lines.append(
                        f"  · {h.dimension}={h.score_0_100}"
                        f"（置信度 {h.confidence:.2f}，来源={src}）"
                    )
            if cleaned.causality_notes:
                lines.append("- 因果线索：")
                for n in cleaned.causality_notes[:5]:
                    lines.append(f"  · {n}")
            if cleaned.data_gaps:
                lines.append("- 数据缺口：")
                for g in cleaned.data_gaps[:5]:
                    lines.append(f"  · {g}")
            lines.append("")

        if risk is not None:
            lines.append("【风险审计】")
            lines.append(f"- 整链风险分：{risk.chain_risk_score}")
            lines.append(f"- 结论摘要：{risk.summary}")
            if risk.annotations:
                lines.append("- 风险标注明细：")
                for ann in risk.annotations[:5]:
                    lines.append(
                        f"  · [{ann.risk_level}/{ann.risk_type}] "
                        f"目标={ann.target}；分={ann.score}；"
                        f"行动={ann.action}；摘要={ann.summary}"
                    )
            if risk.gaps:
                lines.append("- 证据缺口：")
                for g in risk.gaps[:5]:
                    lines.append(
                        f"  · [{g.severity}] {g.description}"
                        + (f"；建议：{g.suggested_action}" if g.suggested_action else "")
                    )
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
            dims = evaluation.industry_detail.dimensions
            if dims:
                lines.append("- 六维得分（含加权贡献）：")
                for d in dims:
                    src = "推断" if getattr(d, "inferred", False) else "观测"
                    lines.append(
                        f"  · {d.label}={d.raw_score}（权重 {d.weight:.4f}，"
                        f"加权 {d.weighted_score}，来源={src}）"
                    )
            lines.append(
                f"- 产业一线框架（来源={pb.source}）："
                f"环节={' / '.join(pb.key_segments[:4])}；"
                f"对公盯梢={pb.pm_watchpoints[0] if pb.pm_watchpoints else '—'}"
            )
            gm = evaluation.industry_detail.graph_metrics or {}
            if gm:
                lines.append(
                    "- 建模内部特征（勿作为对外主叙事）："
                    f"样本企业数 {gm.get('node_count', '—')}，"
                    f"链上关系数 {gm.get('edge_count', '—')}，"
                    f"交易权重合计={gm.get('total_transaction_weight', '—')}"
                )
            if evaluation.warnings:
                lines.append("- 建模容错提示：")
                for w in evaluation.warnings[:8]:
                    lines.append(f"  · {w}")
            lines.append(
                "- 得分一线解读提示（金融/产业机制，供深化，禁止改写成图论科普）："
            )
            lines.extend(
                self._dimension_mechanism_bullets(
                    project.industry_chain, evaluation, playbook=pb
                )
            )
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
                    role = pb.enterprise_roles.get(c.name)
                    if role:
                        lines.append(f"    产业角色提示：{role}")
            report = evaluation.analysis_report
            if report is not None:
                lines.append("【对公因果告警与客户清单】")
                if report.system_alerts:
                    lines.append("- 经营/授信告警：")
                    for a in report.system_alerts:
                        lines.append(f"  · {a}")
                if report.top_risk_nodes:
                    lines.append("- 供应韧性需重点盯梢的客户：")
                    for n in report.top_risk_nodes:
                        lines.append(
                            f"  · {n.get('name')}（分={n.get('score')}）："
                            f"{n.get('reason', '')}"
                        )
                if report.high_value_targets:
                    lines.append("- 优先营销/链式获客对象：")
                    for n in report.high_value_targets[:5]:
                        lines.append(
                            f"  · [{n.get('layer')}] {n.get('name')} "
                            f"分={n.get('score')}；{n.get('reason', '')}"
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
            inferred_n = sum(
                1
                for d in evaluation.industry_detail.dimensions
                if getattr(d, "inferred", False)
            )
            lines.append(
                f"1. {tone}（景气度 {score}；其中 {inferred_n} 个维度为推断分，"
                "解读时需区分「有报表/订单/政策等观测证据」与「缺数兜底」，"
                "对外不要展开内部建模算法）。"
            )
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
        lines.append(
            "4. 解读要求：每个关键分数落到「经营/金融观测（毛利、账期、库存、订单、"
            "供应商集中度、政策）→ 该产业链机制 → 对公授信/营销含义」；"
            "禁止图论科普（连通性、PageRank、聚类系数等），禁止空泛「风险高/景气好」。"
        )
        lines.append("5. 详细结构化结果见同目录 JSON 产物。")
        return {
            "question": question,
            "answer": "\n".join(lines),
            "industry_chain": project.industry_chain,
            "project_id": project.project_id,
        }

    def _dimension_mechanism_bullets(
        self,
        industry_chain: str,
        evaluation: ChainEvaluationOutput,
        *,
        playbook=None,
    ) -> list[str]:
        """为规则草稿补充「分数→金融/产业机制」提示，避免图论空泛措辞。"""
        chain = industry_chain or "该"
        dim_map = {
            d.dimension: d for d in evaluation.industry_detail.dimensions
        }
        bullets: list[str] = []

        def _score(key: str) -> str:
            d = dim_map.get(key)
            if d is None:
                return "—"
            tag = "推断" if getattr(d, "inferred", False) else "观测"
            return f"{d.raw_score}（{tag}）"

        dim_labels = {
            "break_chain_risk": "断链风险（供应韧性/授信敞口）",
            "supply_demand_match": "供需匹配（周转/稼动）",
            "value_distribution": "价值分配（定价权/利润留存）",
            "transmission_efficiency": "传导效率（账期/现金流）",
            "enterprise_synergy": "企业协同度（链上枢纽/获客入口）",
            "external_environment": "外部环境（政策/贸易/终端）",
        }
        for key, label in dim_labels.items():
            lens = banking_lens_for_dimension(key, chain, playbook=playbook)
            bullets.append(f"  · {label}={_score(key)}：{lens}")
        return bullets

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
        context: dict[str, Any] = {
            "industry_chain": project.industry_chain,
            "enterprises": project.sample_enterprises,
            "industry_playbook": playbook_text,
            "playbook_source": pb.source,
            "cleaned_summary": cleaned.summary if cleaned else None,
            "cleaned_dimension_hints": [
                {
                    "dimension": h.dimension,
                    "score": h.score_0_100,
                    "inferred": h.inferred,
                    "confidence": h.confidence,
                }
                for h in (cleaned.dimension_hints if cleaned else [])
            ],
            "causality_notes": cleaned.causality_notes if cleaned else [],
            "risk_summary": risk.summary if risk else None,
            "chain_risk_score": risk.chain_risk_score if risk else None,
            "risk_annotations": [
                {
                    "target": a.target,
                    "risk_type": a.risk_type,
                    "risk_level": a.risk_level,
                    "score": a.score,
                    "action": a.action,
                    "summary": a.summary,
                    "confidence": getattr(a, "confidence", None),
                }
                for a in (risk.annotations if risk else [])
            ],
            "risk_gaps": [
                {
                    "severity": g.severity,
                    "description": g.description,
                    "suggested_action": g.suggested_action,
                }
                for g in (risk.gaps if risk else [])
            ],
            "industry_score": evaluation.industry_score if evaluation else None,
            "eval_summary": evaluation.summary if evaluation else None,
            "dimensions": [
                {
                    "label": d.label,
                    "dimension": d.dimension,
                    "raw_score": d.raw_score,
                    "weight": d.weight,
                    "weighted_score": d.weighted_score,
                    "inferred": getattr(d, "inferred", False),
                    "banking_lens": banking_lens_for_dimension(
                        d.dimension, project.industry_chain, playbook=pb
                    ),
                }
                for d in (
                    evaluation.industry_detail.dimensions if evaluation else []
                )
            ],
            "warnings": evaluation.warnings if evaluation else [],
            "analysis_report": (
                evaluation.analysis_report.model_dump(mode="json")
                if evaluation and evaluation.analysis_report
                else None
            ),
            "layers": [
                {
                    "name": c.name,
                    "score": c.total_score,
                    "layer": c.layer.value,
                    "scored": c.scored,
                    "notes": c.notes,
                    "tags": c.marketing_tags,
                    "role_hint": pb.enterprise_roles.get(c.name),
                }
                for c in (evaluation.corporate_layers if evaluation else [])
            ],
        }
        content = self._llm.chat(
            [
                {
                    "role": "system",
                    "content": (
                        "你是招商银行对公产品经理视角的产业链景气与客户价值分析助手。"
                        "读者是分行/总行对公产品、客户经理与风险同事，不是量化研究员。\n"
                        "写作硬性要求：\n"
                        "1) 中文；先给总分与分层结论，再逐维解释「为什么是这个分」及对公含义。\n"
                        "2) 叙事主轴必须是金融与产业一线语言："
                        "毛利与定价权、应收/应付账期、库存与稼动、大客户集中度、"
                        "供应商可替代性、政策与贸易冲击、链式获客与产品匹配"
                        "（结算、现金管理、供应链金融、商票/保理、经营贷敞口）。\n"
                        "3) 每个分数挂钩：「经营/金融观测 → 该产业链具体机制 → "
                        "授信/贷后/营销动作」。"
                        "必须紧扣用户给出的产业一线速查（环节、盯梢点），"
                        "用该产业真实惯例展开，不要套用其他产业的例子硬套。\n"
                        "4) 严禁对外科普图论或复杂数学："
                        "不要写图连通性、弱连通、PageRank、聚类系数、HHI公式、"
                        "节点数/边数拓扑伪影等。"
                        "若分数来自缺数推断，用「样本关系过少/缺报表与订单证据，"
                        "分数仅供参考、不宜直接用于授信」表述即可。\n"
                        "5) 明确区分 inferred=true（推断/兜底）与观测分；"
                        "小样本导致的虚高分要提示降权。\n"
                        "6) 不要编造未提供的财务数字；可用产业常识解释机制，"
                        "但不得伪造成已检索事实。企业角色提示仅为弱先验。\n"
                        "7) 若企业 scored=false 或 layer=数据不足：必须写"
                        "「数据不足，无法评分」，禁止说成 0 分、边缘层或经营很差。\n"
                        "8) 若有 AnalysisReport：用对公话术转述告警、断链风险客户、"
                        "优先营销对象（账期紧缩、利润截留、供需失衡、供应网关），"
                        "不要保留 System_Alerts 等英文字段名堆砌。\n"
                        "9) 结尾给出可执行建议：补哪些经营证据、对哪类客户推什么产品/如何控额。\n"
                        "10) 可较长、分节；不要输出 JSON。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"用户问题：{question}\n\n"
                        f"{playbook_text}\n\n"
                        f"结构化上下文：{json.dumps(context, ensure_ascii=False)}\n\n"
                        f"规则草稿（含一线机制提示，请深化为对公可读报告，"
                        f"不要复述算法细节）：\n{draft}\n\n"
                        "请给出最终回答。"
                    ),
                },
            ],
            temperature=0.35,
        )
        return content.strip()
