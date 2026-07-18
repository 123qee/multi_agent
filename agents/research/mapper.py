"""将 cmb ResearchPackage 映射为下游 EvidencePack（不改行研内部算法）。"""

from __future__ import annotations

import re
from typing import Any

from schemas.project import ProjectInput
from schemas.risk import (
    CostItem,
    EnterpriseInChain,
    EvidencePack,
    LitigationOrPenalty,
    RegulationItem,
)

# 可直接注入 CorporateMetrics 的指标名
_SCORABLE_COST_METRICS = frozenset(
    {
        "revenue_growth",
        "gross_margin",
        "solvency",
        "asset_scale",
        "rd_intensity",
        "debt_ratio",
    }
)

_AKSHARE_METRIC_MAP = {
    "operating_income_total": ("revenue", "CNY", 1.0),
    "parent_holder_net_profit": ("net_profit", "CNY", 1.0),
    "calculate_operating_income_total_yoy_growth_ratio": (
        "revenue_growth",
        "ratio",
        0.01,
    ),
    "sale_gross_margin": ("gross_margin", "ratio", 0.01),
    "assets_debt_ratio": ("debt_ratio", "ratio", 0.01),
    "total_assets": ("asset_scale", "CNY", 1.0),
    "asset_total": ("asset_scale", "CNY", 1.0),
}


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


def _number(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _append_cost(
    cost_data: list[CostItem],
    seen_cost: set[str],
    *,
    subject: str,
    metric: str,
    value: float,
    unit: str = "",
    period: str = "",
    source: str = "",
    notes: str = "",
) -> None:
    item_id = f"{subject}:{metric}:{period or 'na'}"
    if item_id in seen_cost:
        return
    # 同主体同指标仅保留首个（优先结构化）
    bare = f"{subject}:{metric}"
    if any(x.startswith(bare + ":") for x in seen_cost):
        return
    seen_cost.add(item_id)
    cost_data.append(
        CostItem(
            item_id=item_id,
            entity=subject,
            metric=metric,
            value=value,
            unit=unit,
            period=period,
            source=source,
            notes=notes,
        )
    )


def _extract_financials_from_text(text: str) -> dict[str, float]:
    """从财报新闻摘要中抽取可打分财务指标（结构化行缺失时的兜底）。"""
    if not text or len(text) < 20:
        return {}
    out: dict[str, float] = {}

    # 营收增速：窗口内不得夹杂「净利/利润」，避免把利润同比误当营收同比
    growth_match = re.search(
        r"营业总?收入(.{0,36}?)同比(?:增长|变动)?\s*([+-]?\d+(?:\.\d+)?)\s*%",
        text,
    )
    if growth_match and not re.search(r"净利|利润", growth_match.group(1)):
        val = _number(growth_match.group(2))
        if val is not None:
            out["revenue_growth"] = val / 100.0 if abs(val) > 1.0 else val
    if "revenue_growth" not in out:
        for pat in (
            r"营收增速\s*([+-]?\d+(?:\.\d+)?)\s*%",
            r"([+-]?\d+(?:\.\d+)?)\s*%的营收增速",
            r"营收(?:收入)?同比(?:增长|变动)?\s*([+-]?\d+(?:\.\d+)?)\s*%",
        ):
            m = re.search(pat, text)
            if not m:
                continue
            val = _number(m.group(1))
            if val is None:
                continue
            out["revenue_growth"] = val / 100.0 if abs(val) > 1.0 else val
            break

    margin_m = re.search(r"毛利率\s*([+-]?\d+(?:\.\d+)?)\s*%", text)
    if margin_m:
        val = _number(margin_m.group(1))
        if val is not None:
            out["gross_margin"] = val / 100.0 if val > 1.0 else val

    asset_m = re.search(r"总资产\s*([+-]?\d+(?:\.\d+)?)\s*亿", text)
    if asset_m:
        val = _number(asset_m.group(1))
        if val is not None:
            out["asset_scale"] = val * 1e8

    debt_m = re.search(r"资产负债率[^。；\n]{0,12}?([+-]?\d+(?:\.\d+)?)\s*%", text)
    if debt_m:
        val = _number(debt_m.group(1))
        if val is not None:
            ratio = val / 100.0 if val > 1.0 else val
            out["debt_ratio"] = ratio
            out["solvency"] = max(0.0, min(1.0, 1.0 - ratio))

    rd_m = re.search(
        r"研发(?:投入|费用|支出)[^。；\n]{0,40}?占[^。；\n]{0,12}?"
        r"(?:营收|收入|营业收入)?[^。；\n]{0,8}?([+-]?\d+(?:\.\d+)?)\s*%",
        text,
    )
    if rd_m:
        val = _number(rd_m.group(1))
        if val is not None:
            out["rd_intensity"] = val / 100.0 if val > 1.0 else val

    return out


def _text_extract_priority(title: str, excerpt: str) -> int:
    """越高越优先：近年年报 > 年报 > 其它财务新闻。"""
    blob = f"{title}\n{excerpt}"
    score = 0
    if "2025" in blob and ("年报" in blob or "年度报告" in blob):
        score += 30
    elif "年报" in blob or "年度报告" in blob:
        score += 20
    if "季报" in blob or "一季报" in blob or "三季报" in blob:
        score -= 10
    if "2024" in blob and "2025" not in blob:
        score -= 5
    return score


def _rows_from_evidence_metadata(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    rows = metadata.get("rows")
    if isinstance(rows, list):
        return [r for r in rows if isinstance(r, dict)]
    payload = metadata.get("payload")
    if isinstance(payload, dict):
        nested = payload.get("rows") or payload.get("data")
        if isinstance(nested, list):
            return [r for r in nested if isinstance(r, dict)]
        if isinstance(nested, dict) and isinstance(nested.get("rows"), list):
            return [r for r in nested["rows"] if isinstance(r, dict)]
    return []


def _select_financial_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """优先年报；无年报时退回最新一期。"""
    annual = [
        row
        for row in rows
        if "年报" in str(row.get("report_name") or "")
        and "季报" not in str(row.get("report_name") or "")
    ]
    pool = annual or rows
    if not pool:
        return []
    latest_date = max(str(row.get("report_date") or "") for row in pool)
    if latest_date:
        dated = [row for row in pool if str(row.get("report_date") or "") == latest_date]
        if dated:
            return dated
    return pool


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
    evidence_index: list[dict[str, Any]] = []

    seen_ent: set[str] = set()
    seen_reg: set[str] = set()
    seen_cost: set[str] = set()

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

        # 财务 → CostItem（异常检测 + 下游可打分注入）
        profile = raw.get("company_profile") or {}
        if isinstance(profile, dict) and subject:
            profile_metric_aliases = (
                ("revenue_2025", "revenue", "CNY"),
                ("net_profit_2025", "net_profit", "CNY"),
                ("total_assets_2025", "asset_scale", "CNY"),
                ("total_assets", "asset_scale", "CNY"),
                ("revenue_growth", "revenue_growth", "ratio"),
                ("gross_margin", "gross_margin", "ratio"),
                ("solvency", "solvency", "ratio"),
                ("rd_intensity", "rd_intensity", "ratio"),
                ("asset_scale", "asset_scale", "CNY"),
            )
            for src_key, metric, unit in profile_metric_aliases:
                if src_key not in profile:
                    continue
                val = _fv(profile.get(src_key))
                num = _number(val)
                if num is None:
                    continue
                # 比率类：百分数归一
                if metric in {"revenue_growth", "gross_margin", "rd_intensity", "solvency"}:
                    if metric == "revenue_growth" and abs(num) > 1.0:
                        num = num / 100.0
                    elif metric != "revenue_growth" and num > 1.0:
                        num = num / 100.0
                _append_cost(
                    cost_data,
                    seen_cost,
                    subject=subject,
                    metric=metric,
                    value=float(num),
                    unit=unit,
                    period="2025" if "2025" in src_key else "",
                    source="research_agent.company_profile",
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
        text_extract_candidates: list[tuple[int, str, str, str]] = []
        for ev in raw.get("evidence") or []:
            ed = _as_dict(ev) if not isinstance(ev, dict) else ev
            title = str(ed.get("title") or "")
            excerpt = str(ed.get("excerpt") or "")
            family = str(ed.get("source_family") or ed.get("source_id") or "")
            metadata = ed.get("metadata") or {}
            group = str(metadata.get("group") or "") if isinstance(metadata, dict) else ""
            candidate_type = (
                str(metadata.get("candidate_type") or "") if isinstance(metadata, dict) else ""
            )
            fulltext_verified = bool(
                metadata.get("fulltext_verified") if isinstance(metadata, dict) else False
            )
            evidence_index.append(
                {
                    "evidence_id": str(ed.get("evidence_id") or ""),
                    "subject": subject,
                    "title": title,
                    "url": ed.get("url"),
                    "source": str(ed.get("source_name") or family),
                    "source_grade": str(ed.get("source_grade") or ""),
                    "published_at": ed.get("published_at"),
                    "group": group,
                    "candidate_type": candidate_type,
                    "fulltext_verified": fulltext_verified,
                    "excerpt": excerpt[:1000],
                }
            )

            if group == "news_sentiment" and excerpt:
                reputation.append(f"{subject}｜{title}：{excerpt[:350]}")

            # 结构化财务长表 → CostItem → 编排适配器注入企业可打分字段
            rows = (
                _rows_from_evidence_metadata(metadata)
                if isinstance(metadata, dict)
                else []
            )
            if group == "financial" and subject and rows:
                selected = _select_financial_rows(rows)
                period_hint = ""
                if selected:
                    period_hint = str(
                        selected[0].get("report_name")
                        or selected[0].get("report_date")
                        or ""
                    )
                for row in selected:
                    source_name = str(row.get("metric_name") or "")
                    mapping = _AKSHARE_METRIC_MAP.get(source_name)
                    raw_value = _number(row.get("value"))
                    if mapping is None or raw_value is None:
                        continue
                    metric, unit, scale = mapping
                    value = raw_value * scale
                    _append_cost(
                        cost_data,
                        seen_cost,
                        subject=subject,
                        metric=metric,
                        value=value,
                        unit=unit,
                        period=period_hint,
                        source=str(
                            ed.get("source_name") or ed.get("source_id") or "AKShare"
                        ),
                        notes=f"evidence_id={ed.get('evidence_id') or ''}",
                    )
                    if metric == "debt_ratio":
                        _append_cost(
                            cost_data,
                            seen_cost,
                            subject=subject,
                            metric="solvency",
                            value=max(0.0, min(1.0, 1.0 - value)),
                            unit="ratio",
                            period=period_hint,
                            source=str(
                                ed.get("source_name") or ed.get("source_id") or "AKShare"
                            ),
                            notes=(
                                "由 1-资产负债率计算；"
                                f"evidence_id={ed.get('evidence_id') or ''}"
                            ),
                        )

            # 无结构化行时：候选财报新闻，包末按优先级抽取
            if (
                group == "financial"
                and subject
                and subject != project.industry_chain
                and not rows
                and (title or excerpt)
            ):
                text_extract_candidates.append(
                    (
                        _text_extract_priority(title, excerpt),
                        title,
                        excerpt,
                        str(ed.get("source_name") or ed.get("source_id") or "financial_news"),
                    )
                )

        text_extract_candidates.sort(key=lambda x: x[0], reverse=True)
        for _prio, title, excerpt, source_name in text_extract_candidates:
            parsed = _extract_financials_from_text(f"{title}\n{excerpt}")
            if not parsed:
                continue
            for metric, value in parsed.items():
                _append_cost(
                    cost_data,
                    seen_cost,
                    subject=subject,
                    metric=metric,
                    value=float(value),
                    unit="ratio" if metric != "asset_scale" else "CNY",
                    period="text_extract",
                    source=source_name,
                    notes="text_extract",
                )

            if group == "policy" and fulltext_verified and title:
                reg_id = str(ed.get("evidence_id") or title)
                if reg_id not in seen_reg:
                    seen_reg.add(reg_id)
                    regulations.append(
                        RegulationItem(
                            reg_id=reg_id,
                            title=title,
                            jurisdiction="",
                            summary=excerpt[:500],
                            effective_date=str(ed.get("published_at") or ""),
                            source=str(ed.get("url") or ed.get("source_name") or family),
                            related_segments=[project.industry_chain],
                        )
                    )

            risk_text = (title + " " + excerpt + " " + family).lower()
            risk_terms = (
                "penalty",
                "处罚",
                "诉讼",
                "risk",
                "问询",
                "制裁",
                "出口管制",
                "被执行",
                "仲裁",
                "事故",
                "违约",
                "数据安全",
            )
            reliable_risk = fulltext_verified or str(ed.get("source_grade") or "") in {"S", "A"}
            if reliable_risk and any(k in risk_text for k in risk_terms):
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

    # 已抽出可打分财务指标的企业，不得再标为整企数据不足
    entities_with_scorable = {
        str(item.entity)
        for item in cost_data
        if item.entity
        and item.value is not None
        and item.metric in _SCORABLE_COST_METRICS
    }

    # 检索失败/空包的企业也记入缺口名单
    for pkg in raw_packages:
        if not isinstance(pkg, dict):
            continue
        identity = pkg.get("subject_identity") or {}
        subject = str(identity.get("subject") or "")
        status = str(pkg.get("task_status") or "")
        evidence_items = pkg.get("evidence") or []
        evidence_n = len(evidence_items)
        coverage = pkg.get("source_coverage") or {}
        completed = (
            set(coverage.get("completed_groups") or [])
            if isinstance(coverage, dict)
            else set()
        )
        evidence_groups = {
            str((ev.get("metadata") or {}).get("group") or "")
            for ev in evidence_items
            if isinstance(ev, dict)
        }
        usable_core = (completed | evidence_groups) & {
            "business_registry",
            "financial",
            "market",
            "broker_report",
        }
        if subject in entities_with_scorable:
            continue
        if (
            subject
            and subject != project.industry_chain
            and (status in {"failed", "empty"} or evidence_n == 0 or not usable_core)
            and subject not in missing_research
        ):
            # partial 仅代表仍有缺口；已有可用核心经营资料时不能把整家企业判为无数据。
            missing_research.append(subject)

    missing_research = [
        name for name in missing_research if name not in entities_with_scorable
    ]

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
            "reputation_briefs": reputation[:30],
            "research_evidence_index": evidence_index[:500],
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
            "primary_output": "research_information_and_evidence",
            "information_coverage": [
                (p.get("retrieval_report") or {}).get("information_coverage")
                for p in raw_packages
                if isinstance(p, dict)
                and isinstance(p.get("retrieval_report"), dict)
                and (p.get("retrieval_report") or {}).get("information_coverage")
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
