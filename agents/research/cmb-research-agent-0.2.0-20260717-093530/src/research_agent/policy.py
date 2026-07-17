from __future__ import annotations

import hashlib
import re
from typing import Any

from .schemas import Claim, Evidence
from .verification import confidence_for_evidence


_METADATA_PATTERNS: tuple[tuple[str, str], ...] = (
    ("policy.issuer", r"发文机关[：:]\s*([^\n]+)"),
    ("policy.document_number", r"发文字号[：:]\s*([^\n]+)"),
    ("policy.formed_date", r"成文日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
    ("policy.published_date", r"发布日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
    ("policy.publisher", r"发布机构[：:]\s*([^\n]+)"),
    ("policy.classification", r"分\s*类[：:]\s*([^\n]+)"),
)

_TARGET_WORDS = ("到20", "目标", "建成", "达到", "覆盖", "降低")
_SUPPORT_WORDS = (
    "支持",
    "鼓励",
    "补贴",
    "推动",
    "引导",
    "推广",
    "提供",
    "实施",
    "建设",
)
_APPLICABILITY_WORDS = ("面向", "针对", "适用于", "围绕")
_REQUIREMENT_WORDS = ("应当", "必须", "不得", "严禁", "要求", "责任主体", "时间节点")


def _clean(value: str, limit: int = 360) -> str:
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _sentences(text: str) -> list[str]:
    normalized = text.replace("\r", "\n")
    parts = re.split(r"(?<=[。！？；])|\n+", normalized)
    result: list[str] = []
    seen: set[str] = set()
    for raw in parts:
        sentence = _clean(raw)
        if len(sentence) < 12 or sentence in seen:
            continue
        if sentence.startswith(("首页>", "【返回顶部】", "发布时间：", "相关解读")):
            continue
        seen.add(sentence)
        result.append(sentence)
    return result


def extract_policy_facts(text: str) -> list[dict[str, str]]:
    """Extract auditable policy facts without asking the language model to invent them."""

    facts: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(predicate: str, value: str, claim_type: str) -> None:
        cleaned = _clean(value)
        key = (predicate, cleaned)
        if not cleaned or key in seen:
            return
        seen.add(key)
        facts.append(
            {
                "predicate": predicate,
                "value": cleaned,
                "claim_type": claim_type,
                "excerpt": cleaned,
            }
        )

    for predicate, pattern in _METADATA_PATTERNS:
        match = re.search(pattern, text)
        if match:
            add(predicate, match.group(1), "policy_metadata")

    sentences = _sentences(text)

    def add_matching(
        predicate: str,
        words: tuple[str, ...],
        claim_type: str,
        limit: int,
        *,
        require_year: bool = False,
    ) -> None:
        count = 0
        for sentence in sentences:
            if require_year and not re.search(r"20\d{2}", sentence):
                continue
            if not any(word in sentence for word in words):
                continue
            add(predicate, sentence, claim_type)
            count += 1
            if count >= limit:
                return

    add_matching("policy.target", _TARGET_WORDS, "policy_target", 4, require_year=True)
    add_matching("policy.applicability", _APPLICABILITY_WORDS, "policy_scope", 4)
    add_matching("policy.support_measure", _SUPPORT_WORDS, "policy_measure", 10)
    add_matching("policy.requirement", _REQUIREMENT_WORDS, "policy_requirement", 5)
    return facts


def policy_metadata(facts: list[dict[str, str]]) -> dict[str, str]:
    mapping = {
        "policy.issuer": "issuer",
        "policy.document_number": "document_number",
        "policy.formed_date": "formed_date",
        "policy.published_date": "published_date",
        "policy.publisher": "publisher",
        "policy.classification": "classification",
    }
    return {
        mapping[fact["predicate"]]: fact["value"]
        for fact in facts
        if fact.get("predicate") in mapping
    }


def policy_claims_from_items(
    subject: str,
    as_of_date: str,
    items: list[dict[str, Any]],
    evidence: list[Evidence],
) -> list[Claim]:
    evidence_by_id = {item.evidence_id: item for item in evidence}
    claims: list[Claim] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        evidence_id = str(item.get("evidence_id", ""))
        source_evidence = evidence_by_id.get(evidence_id)
        if source_evidence is None:
            continue
        facts = item.get("policy_facts")
        if not isinstance(facts, list):
            facts = extract_policy_facts(str(item.get("text", "")))
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            predicate = str(fact.get("predicate", "")).strip()
            value = str(fact.get("value", "")).strip()
            identity_key = (evidence_id, predicate, value)
            if not predicate or not value or identity_key in seen:
                continue
            seen.add(identity_key)
            identity = f"{subject}|{evidence_id}|{predicate}|{value}|{as_of_date}"
            confidence = confidence_for_evidence(
                [source_evidence],
                as_of_date=as_of_date,
                values=[value],
                directness=98.0,
                entity_match=92.0,
            )
            claims.append(
                Claim(
                    claim_id="cl_" + hashlib.sha256(identity.encode()).hexdigest()[:16],
                    subject=subject,
                    predicate=predicate,
                    value=value,
                    unit=None,
                    period=source_evidence.published_at or as_of_date,
                    claim_type=str(fact.get("claim_type", "policy_fact")),
                    evidence_ids=(evidence_id,),
                    confidence=confidence,
                    verification_status="supported_single_official_source",
                )
            )
    return sorted(claims, key=lambda claim: (claim.predicate, str(claim.value), claim.claim_id))
