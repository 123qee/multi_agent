from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso

from .base import DataQuery, DataSource, SourceProfile, SourceResult


class MockSource(DataSource):
    profile = SourceProfile(
        source_id="mock",
        display_name="离线黄金样本",
        groups=frozenset(
            {
                "business_registry",
                "financial",
                "qualification",
                "risk",
                "patent",
                "policy",
                "broker_report",
                "market",
            }
        ),
        grade=SourceGrade.S,
        professionalism=90,
        stability=100,
        completeness=80,
        requires_account=False,
        scraping_based=False,
        terms_note="仅用于离线测试与回放",
        network_tier=0,
    )

    def __init__(self, fixture_path: Path | None = None, enabled: bool = True) -> None:
        self.fixture_path = fixture_path
        self.enabled = enabled

    def health(self) -> Availability:
        return Availability.AVAILABLE if self.enabled else Availability.DISABLED

    def fetch(self, query: DataQuery) -> SourceResult:
        if not self.enabled:
            return SourceResult("mock", Availability.DISABLED, error="mock source disabled")
        payload = self._load_payload()
        subject_key = query.task.subject_id or query.task.subject
        record = payload.get("subjects", {}).get(subject_key)
        if record is None:
            record = payload.get("default", {})
        evidence: list[Evidence] = []
        structured: dict[str, Any] = {}
        for group in sorted(query.groups & self.profile.groups):
            group_data = record.get(group, {})
            if group_data:
                structured[group] = group_data
                evidence.extend(self._evidence_for_group(query, group, group_data))
        return SourceResult(
            source_id=self.profile.source_id,
            status=Availability.AVAILABLE,
            evidence=evidence,
            structured=structured,
        )

    def _load_payload(self) -> dict[str, Any]:
        if self.fixture_path and self.fixture_path.exists():
            return json.loads(self.fixture_path.read_text(encoding="utf-8"))
        return {"default": {}}

    def _evidence_for_group(
        self, query: DataQuery, group: str, group_data: dict[str, Any]
    ) -> list[Evidence]:
        result: list[Evidence] = []
        for field_name, raw in sorted(group_data.items()):
            if isinstance(raw, dict) and "value" in raw:
                value = raw.get("value")
                unit = raw.get("unit")
                published_at = raw.get("published_at")
                title = raw.get("title", f"离线样本：{group}")
                source_family = raw.get("source_family", f"mock:{group}")
                source_grade = SourceGrade(raw.get("source_grade", "S"))
            else:
                value = raw
                unit = None
                published_at = query.task.as_of_date
                title = f"离线样本：{group}"
                source_family = f"mock:{group}"
                source_grade = SourceGrade.S
            identity = f"{query.task.task_id}|{group}|{field_name}|{value}"
            evidence_id = "ev_" + hashlib.sha256(identity.encode()).hexdigest()[:16]
            result.append(
                Evidence(
                    evidence_id=evidence_id,
                    source_id="mock",
                    source_name=self.profile.display_name,
                    source_grade=source_grade,
                    source_family=source_family,
                    title=title,
                    url=None,
                    published_at=published_at,
                    retrieved_at=utc_now_iso(),
                    excerpt=f"{field_name}={value}",
                    field_name=(field_name if group not in {"policy", "broker_report"} else None),
                    value=value,
                    unit=unit,
                    period_end=query.task.as_of_date,
                    document_hash=hashlib.sha256(identity.encode()).hexdigest(),
                    metadata={"group": group, "fixture": True},
                )
            )
        return result
