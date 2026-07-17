"""风险审计 Agent。

职责：
- 接收行研证据包（法规、企业及所属产业链、成本、诉讼处罚等）
- 输出结构化风险结论（risk_annotations）
- 供建模 Agent 作为风险维度打分输入
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from schemas.project import GapItem
from schemas.risk import (
    CostItem,
    EnterpriseInChain,
    EvidencePack,
    LitigationOrPenalty,
    RiskAction,
    RiskAnnotation,
    RiskAuditOutput,
    RiskLevel,
    RiskType,
)

from .prompts import AUDIT_USER_TEMPLATE, SYSTEM_PROMPT

_LEVEL_SCORE = {
    RiskLevel.LOW: 20.0,
    RiskLevel.MEDIUM: 45.0,
    RiskLevel.HIGH: 70.0,
    RiskLevel.CRITICAL: 90.0,
}

_LEVEL_WEIGHT = {
    RiskLevel.LOW: 1.0,
    RiskLevel.MEDIUM: 0.9,
    RiskLevel.HIGH: 0.7,
    RiskLevel.CRITICAL: 0.4,
}

_LEVEL_ACTION = {
    RiskLevel.LOW: RiskAction.NONE,
    RiskLevel.MEDIUM: RiskAction.WATCH,
    RiskLevel.HIGH: RiskAction.DOWNGRADE,
    RiskLevel.CRITICAL: RiskAction.EXCLUDE,
}

_SEVERITY_HINT_MAP = {
    "critical": RiskLevel.CRITICAL,
    "high": RiskLevel.HIGH,
    "severe": RiskLevel.HIGH,
    "medium": RiskLevel.MEDIUM,
    "moderate": RiskLevel.MEDIUM,
    "low": RiskLevel.LOW,
    "minor": RiskLevel.LOW,
}


class RiskAuditAgent:
    """风险与合规审计 Agent。

    默认优先调用通义千问增强审计结论；
    LLM 不可用时回退到确定性规则引擎，保证流水线可继续。
    """

    AGENT_NAME = "risk_audit"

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

    def audit(self, evidence: EvidencePack | dict[str, Any]) -> RiskAuditOutput:
        """执行风险审计，返回结构化 risk_annotations。"""
        pack = (
            evidence
            if isinstance(evidence, EvidencePack)
            else EvidencePack.model_validate(evidence)
        )

        if self.use_llm and self._llm is not None:
            try:
                return self._audit_with_llm(pack)
            except Exception:
                pass

        return self._audit_with_rules(pack)

    # ------------------------------------------------------------------
    # 规则引擎
    # ------------------------------------------------------------------

    def _audit_with_rules(self, pack: EvidencePack) -> RiskAuditOutput:
        annotations: list[RiskAnnotation] = []
        gaps = self._detect_gaps(pack)
        idx = 1

        # 1) 诉讼/处罚 → 直接映射为企业风险
        for event in pack.litigation_penalties:
            level = self._level_from_event(event)
            ann = self._make_annotation(
                annotation_id=f"risk_{idx:03d}",
                target=event.entity,
                target_type="enterprise",
                risk_type=(
                    RiskType.LITIGATION
                    if event.event_type == "litigation"
                    else RiskType.COMPLIANCE
                ),
                level=level,
                summary=event.summary or event.title or f"{event.entity}存在{event.event_type}事件",
                evidence_refs=[event.event_id or event.title or event.entity],
                applicable_regulations=[],
                confidence=0.75 if event.source else 0.55,
            )
            annotations.append(ann)
            idx += 1

        entities: list[EnterpriseInChain] = list(pack.enterprises)
        if not entities and pack.sample_enterprises:
            entities = [
                EnterpriseInChain(
                    name=n,
                    industry_chains=[pack.industry_chain],
                )
                for n in pack.sample_enterprises
            ]
        enterprise_names = {e.name for e in entities}

        # 2) 成本异常：偏离基准超过阈值
        for cost in pack.cost_data:
            if self._is_cost_anomaly(cost):
                ann = self._make_annotation(
                    annotation_id=f"risk_{idx:03d}",
                    target=cost.entity,
                    target_type="enterprise" if cost.entity in enterprise_names else "segment",
                    risk_type=RiskType.COST_ANOMALY,
                    level=RiskLevel.MEDIUM,
                    summary=(
                        f"{cost.entity} 的「{cost.metric}」相对基准异常"
                        f"（值={cost.value}，基准={cost.benchmark}）"
                    ),
                    evidence_refs=[cost.item_id or f"{cost.entity}:{cost.metric}"],
                    applicable_regulations=[],
                    confidence=0.65,
                )
                annotations.append(ann)
                idx += 1

        # 3) 法规 × 企业：尚无事件/异常的企业给合规基线关注
        if pack.regulations and entities:
            for ent in entities:
                if any(a.target == ent.name for a in annotations):
                    continue
                related_regs = [
                    r
                    for r in pack.regulations
                    if not r.related_segments
                    or set(r.related_segments) & set(ent.chain_segments)
                    or pack.industry_chain in ent.industry_chains
                ]
                if not related_regs:
                    related_regs = pack.regulations[:2]
                ann = self._make_annotation(
                    annotation_id=f"risk_{idx:03d}",
                    target=ent.name,
                    target_type="enterprise",
                    risk_type=RiskType.COMPLIANCE,
                    level=RiskLevel.LOW,
                    summary=(
                        f"「{ent.name}」需持续符合链上适用法规："
                        f"{'、'.join(r.title for r in related_regs[:3])}"
                    ),
                    evidence_refs=[r.reg_id or r.title for r in related_regs[:3]],
                    applicable_regulations=[r.title for r in related_regs[:3]],
                    confidence=0.6,
                )
                annotations.append(ann)
                idx += 1

        # 4) 企业未标注所属产业链 → 映射缺口
        missing_affiliation = [
            e.name
            for e in pack.enterprises
            if not e.industry_chains and not e.chain_segments
        ]
        if missing_affiliation:
            gaps.append(
                GapItem(
                    gap_id="gap_affiliation",
                    severity="warning",
                    description=(
                        "以下企业缺少产业链/环节归属："
                        + "、".join(missing_affiliation)
                    ),
                    related_tasks=["task_research", "task_risk_audit"],
                    suggested_action="由行研补全企业所属产业链与链上环节",
                )
            )

        # 5) 无任何标注时，至少给出整链基线
        if not annotations:
            level = RiskLevel.LOW if pack.regulations else RiskLevel.MEDIUM
            annotations.append(
                self._make_annotation(
                    annotation_id="risk_001",
                    target=pack.industry_chain,
                    target_type="chain",
                    risk_type=RiskType.COMPLIANCE,
                    level=level,
                    summary=(
                        f"「{pack.industry_chain}」暂无明确诉讼处罚命中；"
                        + (
                            "已登记适用法规，维持常规合规关注。"
                            if pack.regulations
                            else "适用法规不足，风险结论置信度偏低。"
                        )
                    ),
                    evidence_refs=[r.reg_id or r.title for r in pack.regulations[:3]],
                    applicable_regulations=[r.title for r in pack.regulations[:3]],
                    confidence=0.5 if pack.regulations else 0.35,
                )
            )

        enterprise_scores = self._aggregate_enterprise_scores(annotations)
        chain_score = self._aggregate_chain_score(annotations, enterprise_scores)
        model_ready = self._is_model_ready(pack, gaps)
        summary = self._build_summary(pack, annotations, chain_score, gaps)

        return RiskAuditOutput(
            project_id=pack.project_id,
            industry_chain=pack.industry_chain,
            annotations=annotations,
            chain_risk_score=chain_score,
            enterprise_scores=enterprise_scores,
            gaps=gaps,
            summary=summary,
            model_ready=model_ready,
        )

    def _detect_gaps(self, pack: EvidencePack) -> list[GapItem]:
        gaps: list[GapItem] = []

        if not pack.regulations:
            gaps.append(
                GapItem(
                    gap_id="gap_no_regulations",
                    severity="blocking",
                    description="证据包缺少适用法律法规，合规映射无法完成",
                    related_tasks=["task_research", "task_risk_audit"],
                    suggested_action="由行研补全产业链相关法规条目",
                )
            )

        if not pack.enterprises and not pack.sample_enterprises:
            gaps.append(
                GapItem(
                    gap_id="gap_no_enterprises",
                    severity="blocking",
                    description="证据包缺少企业及所属产业链信息",
                    related_tasks=["task_research", "task_risk_audit"],
                    suggested_action="补充样本企业及其链上环节归属",
                )
            )

        if not pack.litigation_penalties and not pack.extras.get("reputation_briefs"):
            gaps.append(
                GapItem(
                    gap_id="gap_no_events",
                    severity="warning",
                    description="暂无诉讼/处罚/舆情事件材料，负面风险覆盖可能不足",
                    related_tasks=["task_research"],
                    suggested_action="补充裁判文书、监管处罚与舆情摘要",
                )
            )

        return gaps

    @staticmethod
    def _level_from_event(event: LitigationOrPenalty) -> RiskLevel:
        hint = (event.severity_hint or "").strip().lower()
        if hint in _SEVERITY_HINT_MAP:
            return _SEVERITY_HINT_MAP[hint]
        if event.amount is not None and event.amount >= 100_000_000:
            return RiskLevel.CRITICAL
        if event.amount is not None and event.amount >= 10_000_000:
            return RiskLevel.HIGH
        if event.event_type in {"penalty", "inquiry"}:
            return RiskLevel.MEDIUM
        return RiskLevel.MEDIUM

    @staticmethod
    def _is_cost_anomaly(cost: CostItem) -> bool:
        if cost.value is None or cost.benchmark is None:
            return False
        if cost.benchmark == 0:
            return abs(cost.value) > 0
        deviation = abs(cost.value - cost.benchmark) / abs(cost.benchmark)
        return deviation >= 0.35

    @staticmethod
    def _make_annotation(
        *,
        annotation_id: str,
        target: str,
        target_type: str,
        risk_type: RiskType,
        level: RiskLevel,
        summary: str,
        evidence_refs: list[str],
        applicable_regulations: list[str],
        confidence: float,
    ) -> RiskAnnotation:
        return RiskAnnotation(
            annotation_id=annotation_id,
            target=target,
            target_type=target_type,
            risk_type=risk_type,
            risk_level=level,
            score=_LEVEL_SCORE[level],
            weight_suggestion=_LEVEL_WEIGHT[level],
            action=_LEVEL_ACTION[level],
            summary=summary,
            evidence_refs=evidence_refs,
            applicable_regulations=applicable_regulations,
            confidence=confidence,
        )

    @staticmethod
    def _aggregate_enterprise_scores(
        annotations: list[RiskAnnotation],
    ) -> dict[str, float]:
        buckets: dict[str, list[float]] = {}
        for ann in annotations:
            if ann.target_type != "enterprise":
                continue
            buckets.setdefault(ann.target, []).append(ann.score)
        return {
            name: round(max(scores), 2)  # 取该企业最高风险分
            for name, scores in buckets.items()
        }

    @staticmethod
    def _aggregate_chain_score(
        annotations: list[RiskAnnotation],
        enterprise_scores: dict[str, float],
    ) -> float:
        chain_anns = [a.score for a in annotations if a.target_type == "chain"]
        candidates = list(enterprise_scores.values()) + chain_anns
        if not candidates:
            candidates = [a.score for a in annotations]
        if not candidates:
            return 0.0
        # 整链分：企业最高分与均值的加权，避免被单点极端值完全主导
        top = max(candidates)
        avg = sum(candidates) / len(candidates)
        return round(0.6 * top + 0.4 * avg, 2)

    @staticmethod
    def _is_model_ready(pack: EvidencePack, gaps: list[GapItem]) -> bool:
        if any(g.severity == "blocking" for g in gaps):
            return False
        has_entities = bool(pack.enterprises or pack.sample_enterprises)
        has_regs = bool(pack.regulations)
        return has_entities and has_regs

    @staticmethod
    def _build_summary(
        pack: EvidencePack,
        annotations: list[RiskAnnotation],
        chain_score: float,
        gaps: list[GapItem],
    ) -> str:
        high = sum(
            1
            for a in annotations
            if a.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}
        )
        gap_n = len(gaps)
        return (
            f"「{pack.industry_chain}」风险审计完成：共 {len(annotations)} 条标注，"
            f"其中高/重大风险 {high} 条；整链风险分 {chain_score}；"
            f"缺口 {gap_n} 项。"
            + (" 存在阻断性缺口，建模前需补证。" if any(g.severity == "blocking" for g in gaps) else " 可供建模作为风险维度输入。")
        )

    # ------------------------------------------------------------------
    # LLM 增强
    # ------------------------------------------------------------------

    def _audit_with_llm(self, pack: EvidencePack) -> RiskAuditOutput:
        base = self._audit_with_rules(pack)

        user_prompt = AUDIT_USER_TEMPLATE.format(
            project_id=pack.project_id,
            industry_chain=pack.industry_chain,
            sample_enterprises=json.dumps(
                pack.sample_enterprises
                or [e.name for e in pack.enterprises],
                ensure_ascii=False,
            ),
            evidence_json=pack.model_dump_json(indent=2),
        )
        content = self._chat(SYSTEM_PROMPT, user_prompt)
        data = self._extract_json(content)

        annotations = self._parse_annotations(data.get("annotations", []))
        if not annotations:
            annotations = base.annotations

        gaps = self._parse_gaps(data.get("gaps", []))
        if not gaps:
            gaps = base.gaps

        enterprise_scores_raw = data.get("enterprise_scores") or {}
        enterprise_scores = {
            str(k): float(v)
            for k, v in enterprise_scores_raw.items()
            if self._is_number(v)
        }
        if not enterprise_scores:
            enterprise_scores = self._aggregate_enterprise_scores(annotations)

        chain_score = data.get("chain_risk_score")
        if not self._is_number(chain_score):
            chain_score = self._aggregate_chain_score(annotations, enterprise_scores)
        else:
            chain_score = float(chain_score)

        model_ready = data.get("model_ready")
        if not isinstance(model_ready, bool):
            model_ready = self._is_model_ready(pack, gaps)

        summary = data.get("summary") or self._build_summary(
            pack, annotations, float(chain_score), gaps
        )

        return RiskAuditOutput(
            project_id=pack.project_id,
            industry_chain=pack.industry_chain,
            annotations=annotations,
            chain_risk_score=round(float(chain_score), 2),
            enterprise_scores=enterprise_scores,
            gaps=gaps,
            summary=str(summary),
            model_ready=model_ready,
        )

    def _parse_annotations(self, raw: list[Any]) -> list[RiskAnnotation]:
        result: list[RiskAnnotation] = []
        for i, item in enumerate(raw, start=1):
            if not isinstance(item, dict):
                continue
            try:
                payload = {
                    "annotation_id": item.get("annotation_id") or f"risk_{i:03d}",
                    "target": item.get("target") or item.get("entity") or "未知对象",
                    "target_type": item.get("target_type") or "enterprise",
                    "risk_type": item.get("risk_type") or RiskType.COMPLIANCE.value,
                    "risk_level": item.get("risk_level") or RiskLevel.MEDIUM.value,
                    "score": float(item.get("score", _LEVEL_SCORE[RiskLevel.MEDIUM])),
                    "weight_suggestion": float(item.get("weight_suggestion", 1.0)),
                    "action": item.get("action") or RiskAction.WATCH.value,
                    "summary": item.get("summary") or "",
                    "evidence_refs": item.get("evidence_refs") or [],
                    "applicable_regulations": item.get("applicable_regulations") or [],
                    "confidence": float(item.get("confidence", 0.6)),
                }
                result.append(RiskAnnotation.model_validate(payload))
            except Exception:
                continue
        return result

    def _parse_gaps(self, raw: list[Any]) -> list[GapItem]:
        severity_map = {
            "high": "blocking",
            "critical": "blocking",
            "error": "blocking",
            "medium": "warning",
            "low": "info",
        }
        gaps: list[GapItem] = []
        for i, g in enumerate(raw, start=1):
            if not isinstance(g, dict):
                continue
            try:
                sev = str(g.get("severity", "info")).lower()
                gaps.append(
                    GapItem(
                        gap_id=g.get("gap_id") or f"gap_llm_{i:03d}",
                        severity=severity_map.get(sev, sev),
                        description=g.get("description") or "",
                        related_tasks=g.get("related_tasks") or ["task_risk_audit"],
                        suggested_action=g.get("suggested_action") or "",
                    )
                )
            except Exception:
                continue
        return gaps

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
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        if fence:
            text = fence.group(1).strip()
        else:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                text = text[start : end + 1]
        return json.loads(text)

    @staticmethod
    def _is_number(value: Any) -> bool:
        try:
            float(value)
            return value is not None and value != ""
        except (TypeError, ValueError):
            return False
