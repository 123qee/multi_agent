from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date
from typing import Any, Iterable

from .schemas import (
    Claim,
    ConfidenceBreakdown,
    ConfidenceLevel,
    Evidence,
    SourceGrade,
)


GRADE_AUTHORITY = {
    SourceGrade.S: 100.0,
    SourceGrade.A: 85.0,
    SourceGrade.B: 70.0,
    SourceGrade.C: 45.0,
    SourceGrade.D: 20.0,
}


def _days_old(published_at: str | None, as_of_date: str) -> int | None:
    if not published_at:
        return None
    try:
        return max(0, (date.fromisoformat(as_of_date) - date.fromisoformat(published_at[:10])).days)
    except ValueError:
        return None


def confidence_for_evidence(
    evidence: Iterable[Evidence],
    *,
    as_of_date: str,
    values: Iterable[Any] | None = None,
    directness: float = 90.0,
    entity_match: float = 95.0,
    penalty: float = 0.0,
) -> ConfidenceBreakdown:
    items = list(evidence)
    if not items:
        return ConfidenceBreakdown(
            authority=0,
            independence=0,
            consistency=0,
            timeliness=0,
            directness=0,
            entity_match=0,
            penalty=0,
            score=0,
            level=ConfidenceLevel.UNVERIFIED,
            reasons=("没有证据",),
        )
    authority = max(GRADE_AUTHORITY[item.source_grade] for item in items)
    families = {item.source_family for item in items}
    independence = min(100.0, 45.0 + max(0, len(families) - 1) * 30.0)
    normalized_values = [str(value).strip() for value in values or () if value is not None]
    if len(normalized_values) <= 1:
        consistency = 75.0
    else:
        counts: dict[str, int] = defaultdict(int)
        for value in normalized_values:
            counts[value] += 1
        consistency = max(counts.values()) / len(normalized_values) * 100.0
    ages = [age for item in items if (age := _days_old(item.published_at, as_of_date)) is not None]
    if not ages:
        timeliness = 50.0
    else:
        newest = min(ages)
        timeliness = max(20.0, 100.0 - min(newest, 1460) / 1460 * 80.0)
    score = (
        0.25 * authority
        + 0.20 * independence
        + 0.20 * consistency
        + 0.15 * timeliness
        + 0.10 * directness
        + 0.10 * entity_match
        - penalty
    )
    if len(families) == 1 and items[0].source_grade in {SourceGrade.C, SourceGrade.D}:
        score = min(score, 59.0)
    score = round(max(0.0, min(100.0, score)), 2)
    if score >= 80:
        level = ConfidenceLevel.HIGH
    elif score >= 60:
        level = ConfidenceLevel.MEDIUM
    elif score >= 40:
        level = ConfidenceLevel.LOW
    else:
        level = ConfidenceLevel.UNVERIFIED
    reasons = (
        f"独立来源族={len(families)}",
        f"最高来源等级={min((item.source_grade.value for item in items), default='D')}",
        f"证据数量={len(items)}",
    )
    return ConfidenceBreakdown(
        authority=round(authority, 2),
        independence=round(independence, 2),
        consistency=round(consistency, 2),
        timeliness=round(timeliness, 2),
        directness=round(directness, 2),
        entity_match=round(entity_match, 2),
        penalty=round(penalty, 2),
        score=score,
        level=level,
        reasons=reasons,
    )


def claims_from_evidence(subject: str, as_of_date: str, evidence: list[Evidence]) -> list[Claim]:
    grouped: dict[str, list[Evidence]] = defaultdict(list)
    for item in evidence:
        if item.field_name and item.value is not None:
            grouped[item.field_name].append(item)
    claims: list[Claim] = []
    for field_name, items in sorted(grouped.items()):
        values = [item.value for item in items]
        selected = values[0]
        confidence = confidence_for_evidence(items, as_of_date=as_of_date, values=values)
        conflicts = tuple(sorted({str(value) for value in values if value != selected}))
        identity = f"{subject}|{field_name}|{selected}|{as_of_date}"
        claims.append(
            Claim(
                claim_id="cl_" + hashlib.sha256(identity.encode()).hexdigest()[:16],
                subject=subject,
                predicate=field_name,
                value=selected,
                unit=items[0].unit,
                period=items[0].period_end or as_of_date,
                claim_type="fact",
                evidence_ids=tuple(item.evidence_id for item in items),
                confidence=confidence,
                verification_status="conflicted" if conflicts else "supported",
                conflicts=conflicts,
            )
        )
    return claims

