"""将 cmb ResearchPackage 映射为下游 EvidencePack（不改行研内部算法）。"""

from __future__ import annotations

from typing import Any

from schemas.project import ProjectInput
from schemas.risk import (
    CostItem,
    EnterpriseInChain,
    EvidencePack,
    LitigationOrPenalty,
    RegulationItem,
)


def _fv(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get("value")
    return getattr(value, "value", value)


def _as_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    return {}


def map_packages_to_evidence(
    project: ProjectInput,
    packages: list[Any],
) -> EvidencePack:
    """多份行研产物合并为一份风险审计可消费的证据包。"""
    regulations: list[RegulationItem] = []
    enterprises: list[EnterpriseInChain] = []
    cost_data: list[CostItem] = []
    events: list[LitigationOrPenalty] = []
    reputation: list[str] = []
    raw_packages: list[dict[str, Any]] = []

    seen_ent: set[str] = set()
    seen_reg: set[str] = set()

    for pkg in packages:
        raw = _as_dict(pkg)
        raw_packages.append(raw)

        subject = ""
        identity = raw.get("subject_identity") or {}
        if isinstance(identity, dict):
            subject = str(
                identity.get("subject")
                or identity.get("name")
                or identity.get("display_name")
                or ""
            )
        if not subject:
            subject = str(getattr(pkg, "executive_summary", "") or "")[:40]

        summary = str(raw.get("executive_summary") or "")
        if summary:
            reputation.append(summary)

        # 企业归属
        if subject and subject not in seen_ent and subject != project.industry_chain:
            seen_ent.add(subject)
            profile = raw.get("company_profile") or {}
            industry_class = _fv(profile.get("industry_class")) if isinstance(profile, dict) else None
            enterprises.append(
                EnterpriseInChain(
                    enterprise_id=str(
                        (identity or {}).get("subject_id")
                        or f"ent_{len(enterprises)+1:03d}"
                    ),
                    name=subject,
                    industry_chains=[project.industry_chain],
                    chain_segments=[str(industry_class)] if industry_class else ["关键环节"],
                    role="样本",
                    notes=summary[:200],
                )
            )

        # 政策 → 法规
        for i, item in enumerate(raw.get("industry_policies") or []):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("policy_id") or f"policy_{i}")
            reg_id = str(item.get("policy_id") or title)
            if reg_id in seen_reg:
                continue
            seen_reg.add(reg_id)
            regulations.append(
                RegulationItem(
                    reg_id=reg_id,
                    title=title,
                    jurisdiction=str(item.get("issuer") or ""),
                    summary=str(item.get("status") or ""),
                    effective_date=str(item.get("published_at") or ""),
                    source="research_agent.industry_policies",
                    related_segments=[project.industry_chain],
                )
            )

        # 财务 → 成本/经营指标（供异常检测）
        profile = raw.get("company_profile") or {}
        if isinstance(profile, dict) and subject:
            for key in ("revenue_2025", "net_profit_2025", "total_assets_2025"):
                if key not in profile:
                    continue
                val = _fv(profile.get(key))
                if val is None:
                    continue
                unit = None
                field = profile.get(key)
                if isinstance(field, dict):
                    unit = field.get("unit")
                elif hasattr(field, "unit"):
                    unit = field.unit
                cost_data.append(
                    CostItem(
                        item_id=f"{subject}:{key}",
                        entity=subject,
                        metric=key,
                        value=float(val) if isinstance(val, (int, float)) else None,
                        unit=str(unit or ""),
                        period="2025",
                        source="research_agent.company_profile",
                    )
                )

        # 风险计数 → 事件提示
        if isinstance(profile, dict) and subject:
            penalty = _fv(profile.get("active_major_penalty_count"))
            enforce = _fv(profile.get("active_enforcement_count"))
            if isinstance(penalty, (int, float)) and penalty > 0:
                events.append(
                    LitigationOrPenalty(
                        event_id=f"{subject}:penalty",
                        entity=subject,
                        event_type="penalty",
                        title="重大行政处罚（行研汇总）",
                        severity_hint="high" if penalty >= 2 else "medium",
                        summary=f"活跃重大处罚计数={penalty}",
                        source="research_agent.risk",
                    )
                )
            if isinstance(enforce, (int, float)) and enforce > 0:
                events.append(
                    LitigationOrPenalty(
                        event_id=f"{subject}:enforcement",
                        entity=subject,
                        event_type="litigation",
                        title="被执行信息（行研汇总）",
                        severity_hint="medium",
                        summary=f"活跃被执行计数={enforce}",
                        source="research_agent.risk",
                    )
                )

        # evidence 条目中带 risk/penalty 关键词的摘要
        for ev in raw.get("evidence") or []:
            ed = _as_dict(ev) if not isinstance(ev, dict) else ev
            title = str(ed.get("title") or "")
            excerpt = str(ed.get("excerpt") or "")
            family = str(ed.get("source_family") or ed.get("source_id") or "")
            if any(k in (title + excerpt + family).lower() for k in ("penalty", "处罚", "诉讼", "risk")):
                entity = subject or project.industry_chain
                events.append(
                    LitigationOrPenalty(
                        event_id=str(ed.get("evidence_id") or title or entity),
                        entity=entity,
                        event_type="inquiry",
                        title=title or "风险相关证据",
                        summary=excerpt[:300],
                        source=str(ed.get("source_name") or family),
                        severity_hint="medium",
                    )
                )

    # 保证样本企业至少出现在 enterprises；未检索到的标明数据不足，禁止伪装成已评估
    researched_subjects = {
        str((p.get("subject_identity") or {}).get("subject") or "")
        for p in raw_packages
        if isinstance(p, dict)
    }
    missing_research: list[str] = []
    for name in project.sample_enterprises:
        if name not in seen_ent:
            seen_ent.add(name)
            missing_research.append(name)
            enterprises.append(
                EnterpriseInChain(
                    name=name,
                    industry_chains=[project.industry_chain],
                    chain_segments=["关键环节"],
                    role="样本",
                    notes="数据不足：行研未返回该企业的独立检索包或可追溯声明，不可据此打分。",
                )
            )
        elif name not in researched_subjects:
            missing_research.append(name)

    # 检索失败/空包的企业也记入缺口名单
    for pkg in raw_packages:
        if not isinstance(pkg, dict):
            continue
        identity = pkg.get("subject_identity") or {}
        subject = str(identity.get("subject") or "")
        status = str(pkg.get("task_status") or "")
        evidence_n = len(pkg.get("evidence") or [])
        if (
            subject
            and subject != project.industry_chain
            and (status in {"failed", "partial", "empty"} or evidence_n == 0)
            and subject not in missing_research
        ):
            # 有包但无可用证据 → 同样视为数据不足
            missing_research.append(subject)

    return EvidencePack(
        project_id=project.project_id,
        industry_chain=project.industry_chain,
        sample_enterprises=list(project.sample_enterprises),
        regulations=regulations,
        enterprises=enterprises,
        cost_data=cost_data,
        litigation_penalties=events,
        extras={
            "source": "agents.research",
            "research_package_count": len(packages),
            "research_packages": raw_packages,
            "reputation_briefs": reputation[:10],
            "insufficient_data_enterprises": sorted(set(missing_research)),
            "industry_chain_scoring": [
                p.get("industry_chain_scoring")
                for p in raw_packages
                if isinstance(p, dict) and p.get("industry_chain_scoring")
            ],
            "enterprise_segmentation": [
                p.get("enterprise_segmentation")
                for p in raw_packages
                if isinstance(p, dict) and p.get("enterprise_segmentation")
            ],
            "retrieval_reports": [
                p.get("retrieval_report")
                for p in raw_packages
                if isinstance(p, dict) and p.get("retrieval_report")
            ],
        },
    )


def merge_evidence(base: EvidencePack, overlay: EvidencePack) -> EvidencePack:
    """以 overlay 为主合并；overlay 某类为空时保留 base。"""
    return EvidencePack(
        project_id=overlay.project_id or base.project_id,
        industry_chain=overlay.industry_chain or base.industry_chain,
        sample_enterprises=overlay.sample_enterprises or base.sample_enterprises,
        regulations=overlay.regulations or base.regulations,
        enterprises=overlay.enterprises or base.enterprises,
        cost_data=overlay.cost_data or base.cost_data,
        litigation_penalties=overlay.litigation_penalties or base.litigation_penalties,
        extras={
            **(base.extras or {}),
            **(overlay.extras or {}),
            "merged_from_local": True,
            "local_source": (base.extras or {}).get("source"),
        },
    )
