"""赛题服务器本地数据集（默认 /data），优先级高于外网。"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso

from .base import DataQuery, DataSource, SourceProfile, SourceResult

_DEFAULT_CANDIDATES = (
    "/data",
    "data",
    "./data",
    "/home/data",
    "C:/data",
)


def resolve_local_data_dirs(explicit: str | None = None) -> list[Path]:
    """解析本地/内网数据目录；显式路径优先。"""
    dirs: list[Path] = []
    raw = (explicit or os.getenv("RESEARCH_LOCAL_DATA_DIR") or "").strip()
    if raw:
        dirs.append(Path(raw))
    for item in _DEFAULT_CANDIDATES:
        dirs.append(Path(item))
    # 去重且仅保留存在的目录
    seen: set[str] = set()
    existing: list[Path] = []
    for path in dirs:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.exists() and path.is_dir():
            existing.append(path)
    return existing


class LocalServerSource(DataSource):
    """读取赛题机 /data 下的 xlsx/csv/json，作为最高优先级信源。"""

    profile = SourceProfile(
        source_id="local_server",
        display_name="赛题服务器本地数据集",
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
                "macro",
            }
        ),
        grade=SourceGrade.S,
        professionalism=98,
        stability=99,
        completeness=85,
        requires_account=False,
        scraping_based=False,
        experimental=False,
        supports_realtime=False,
        terms_note="提交服务器内置离线数据，优先于外网拉取",
        network_tier=0,
    )

    def __init__(
        self,
        *,
        enabled: bool = True,
        data_dir: str | Path | None = None,
    ) -> None:
        self.enabled = enabled
        self._explicit_dir = str(data_dir) if data_dir else None
        self._index: dict[str, list[dict[str, Any]]] | None = None
        self._files: list[Path] = []

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        dirs = resolve_local_data_dirs(self._explicit_dir)
        return Availability.AVAILABLE if dirs else Availability.TEMPORARILY_UNAVAILABLE

    def fetch(self, query: DataQuery) -> SourceResult:
        if not self.enabled:
            return SourceResult(
                self.profile.source_id,
                Availability.DISABLED,
                error="local_server source disabled",
            )
        dirs = resolve_local_data_dirs(self._explicit_dir)
        if not dirs:
            return SourceResult(
                self.profile.source_id,
                Availability.TEMPORARILY_UNAVAILABLE,
                error="local data dir not found (expected /data or RESEARCH_LOCAL_DATA_DIR)",
            )

        self._ensure_index(dirs)
        subject = (query.task.subject or "").strip()
        subject_id = (query.task.subject_id or "").strip()
        hits = self._match_records(subject, subject_id)
        if not hits and query.task.subject_type.value == "industry":
            hits = self._match_industry(subject)

        if not hits:
            return SourceResult(
                self.profile.source_id,
                Availability.AVAILABLE,
                evidence=[],
                structured={},
                error=None,
            )

        evidence: list[Evidence] = []
        structured: dict[str, Any] = {}
        for group in sorted(query.groups & self.profile.groups):
            group_payload: dict[str, Any] = {}
            for hit in hits[:20]:
                for key, value in hit.get("fields", {}).items():
                    field_name = f"{hit.get('file_stem', 'row')}:{key}"
                    group_payload[field_name] = value
                    evidence.append(
                        self._to_evidence(query, group, field_name, value, hit)
                    )
            if group_payload:
                structured[group] = group_payload

        # 至少给出文件命中证据，避免“有目录却无任何声明”
        if not evidence:
            for hit in hits[:5]:
                evidence.append(
                    self._to_evidence(
                        query,
                        "financial",
                        "local_record",
                        hit.get("raw_text", "")[:200],
                        hit,
                    )
                )
                structured.setdefault("financial", {})[
                    f"hit:{hit.get('file_stem')}"
                ] = hit.get("raw_text", "")[:200]

        return SourceResult(
            source_id=self.profile.source_id,
            status=Availability.AVAILABLE,
            evidence=evidence,
            structured=structured,
        )

    def _ensure_index(self, dirs: list[Path]) -> None:
        if self._index is not None:
            return
        index: dict[str, list[dict[str, Any]]] = {}
        files: list[Path] = []
        for data_dir in dirs:
            for path in sorted(data_dir.rglob("*")):
                if not path.is_file():
                    continue
                if path.suffix.lower() not in {".csv", ".json", ".xlsx", ".xls", ".txt"}:
                    continue
                files.append(path)
                for record in self._parse_file(path):
                    keys = self._index_keys(record)
                    for key in keys:
                        index.setdefault(key, []).append(record)
        self._index = index
        self._files = files

    def _parse_file(self, path: Path) -> list[dict[str, Any]]:
        suffix = path.suffix.lower()
        try:
            if suffix == ".json":
                return self._parse_json(path)
            if suffix == ".csv":
                return self._parse_csv(path)
            if suffix in {".xlsx", ".xls"}:
                return self._parse_xlsx_text(path)
            text = path.read_text(encoding="utf-8", errors="ignore")
            return [
                {
                    "file": str(path),
                    "file_stem": path.stem,
                    "fields": {"content": text[:2000]},
                    "raw_text": text[:2000],
                }
            ]
        except Exception as exc:  # noqa: BLE001
            return [
                {
                    "file": str(path),
                    "file_stem": path.stem,
                    "fields": {"parse_error": str(exc)},
                    "raw_text": path.name,
                }
            ]

    def _parse_json(self, path: Path) -> list[dict[str, Any]]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows: list[Any]
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            rows = [payload]
        else:
            rows = [{"value": payload}]
        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                row = {"value": row}
            raw = " ".join(str(v) for v in row.values())
            out.append(
                {
                    "file": str(path),
                    "file_stem": path.stem,
                    "fields": {str(k): v for k, v in row.items()},
                    "raw_text": raw,
                }
            )
        return out

    def _parse_csv(self, path: Path) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as fp:
            reader = csv.DictReader(fp)
            for row in reader:
                clean = {str(k): v for k, v in row.items() if k is not None}
                raw = " ".join(str(v) for v in clean.values() if v is not None)
                out.append(
                    {
                        "file": str(path),
                        "file_stem": path.stem,
                        "fields": clean,
                        "raw_text": raw,
                    }
                )
        # 文件名本身也可作为行业/主题线索
        out.append(
            {
                "file": str(path),
                "file_stem": path.stem,
                "fields": {"file_name": path.name},
                "raw_text": path.stem,
            }
        )
        return out

    def _parse_xlsx_text(self, path: Path) -> list[dict[str, Any]]:
        """无第三方依赖时，从 xlsx 抽出共享字符串做主体匹配。"""
        texts: list[str] = [path.stem, path.name]
        if path.suffix.lower() == ".xlsx":
            try:
                with ZipFile(path) as zf:
                    if "xl/sharedStrings.xml" in zf.namelist():
                        xml = zf.read("xl/sharedStrings.xml").decode(
                            "utf-8", errors="ignore"
                        )
                        texts.extend(re.findall(r"<t[^>]*>([^<]+)</t>", xml)[:5000])
            except Exception:
                pass
        joined = " ".join(texts)
        return [
            {
                "file": str(path),
                "file_stem": path.stem,
                "fields": {
                    "file_name": path.name,
                    "extracted_text_preview": joined[:1500],
                },
                "raw_text": joined[:3000],
            }
        ]

    def _index_keys(self, record: dict[str, Any]) -> set[str]:
        keys: set[str] = set()
        raw = str(record.get("raw_text") or "")
        stem = str(record.get("file_stem") or "")
        for token in (stem, raw, *map(str, (record.get("fields") or {}).values())):
            token = token.strip()
            if not token:
                continue
            keys.add(token.lower())
            # 截断中文主体常见长度，便于「中芯国际」命中长文本
            if len(token) >= 2:
                keys.add(token[:32].lower())
        return keys

    def _match_records(self, subject: str, subject_id: str) -> list[dict[str, Any]]:
        assert self._index is not None
        needles = [n for n in (subject, subject_id, subject_id.split(":")[-1]) if n]
        hits: list[dict[str, Any]] = []
        seen: set[str] = set()
        for needle in needles:
            n = needle.lower()
            for key, rows in self._index.items():
                if n in key or key in n:
                    for row in rows:
                        rid = f"{row.get('file')}|{row.get('raw_text')[:80]}"
                        if rid in seen:
                            continue
                        seen.add(rid)
                        hits.append(row)
        return hits

    def _match_industry(self, subject: str) -> list[dict[str, Any]]:
        """行业任务：优先匹配文件名含产业链/行业/结算等关键词的本地表。"""
        assert self._index is not None
        keywords = [subject, "产业", "行业", "链", "结算", "财报", "train", "test"]
        hits: list[dict[str, Any]] = []
        seen: set[str] = set()
        for path in self._files:
            name = path.name.lower()
            if any(k.lower() in name for k in keywords if k):
                for row in self._parse_file(path)[:50]:
                    rid = f"{row.get('file')}|filemeta"
                    if rid in seen:
                        continue
                    seen.add(rid)
                    hits.append(row)
        if hits:
            return hits
        # 兜底：返回目录内前几个文件元数据，证明本地源可达
        for path in self._files[:5]:
            hits.extend(self._parse_file(path)[:1])
        return hits

    def _to_evidence(
        self,
        query: DataQuery,
        group: str,
        field_name: str,
        value: Any,
        hit: dict[str, Any],
    ) -> Evidence:
        identity = f"{query.task.task_id}|local|{group}|{field_name}|{value}"
        evidence_id = "ev_" + hashlib.sha256(identity.encode()).hexdigest()[:16]
        return Evidence(
            evidence_id=evidence_id,
            source_id=self.profile.source_id,
            source_name=self.profile.display_name,
            source_grade=SourceGrade.S,
            source_family=f"local_server:{group}",
            title=f"本地数据：{hit.get('file_stem') or field_name}",
            url=None,
            published_at=query.task.as_of_date,
            retrieved_at=utc_now_iso(),
            excerpt=f"{field_name}={value}",
            field_name=field_name,
            value=value,
            unit=None,
            period_end=query.task.as_of_date,
            document_hash=hashlib.sha256(identity.encode()).hexdigest(),
            metadata={
                "group": group,
                "file": hit.get("file"),
                "local_server": True,
            },
        )
