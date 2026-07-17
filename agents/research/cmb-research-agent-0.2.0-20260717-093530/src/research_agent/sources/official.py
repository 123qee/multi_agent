from __future__ import annotations

import hashlib
import urllib.error
import urllib.parse
from typing import Any

from research_agent.policy import extract_policy_facts, policy_metadata
from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso
from research_agent.tools import ApiClient, ApiClientConfig, CrawlPolicy, PolicyCrawler
from research_agent.tools.api_client import ApiClientError
from research_agent.tools.crawler import CrawlBlocked

from .base import DataQuery, DataSource, SourceProfile, SourceResult


def _api_status(exc: ApiClientError) -> Availability:
    if exc.status_code == 401:
        return Availability.UNAUTHORIZED
    if exc.status_code == 403:
        return Availability.POLICY_BLOCKED
    if exc.status_code == 429:
        return Availability.RATE_LIMITED
    return Availability.TEMPORARILY_UNAVAILABLE


class NbsOfficialSource(DataSource):
    profile = SourceProfile(
        source_id="nbs",
        display_name="国家统计局国家数据",
        groups=frozenset({"macro", "policy"}),
        grade=SourceGrade.S,
        professionalism=100,
        stability=82,
        completeness=82,
        requires_account=False,
        scraping_based=False,
        terms_note="官方发布库；未发现带版本承诺的开放API文档，参数必须显式配置",
    )

    def __init__(
        self, enabled: bool, base_url: str | None, api_path: str | None, timeout_seconds: float
    ) -> None:
        self.enabled = enabled
        self.api_path = api_path
        self.client = (
            ApiClient(
                ApiClientConfig(
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    max_retries=1,
                )
            )
            if base_url
            else None
        )

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        return Availability.AVAILABLE if self.client and self.api_path else Availability.DEGRADED

    def fetch(self, query: DataQuery) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult("nbs", health, error=f"health={health.value}")
        params = query.task.source_parameters.get("nbs")
        if not isinstance(params, dict) or not params:
            return SourceResult(
                "nbs",
                Availability.DEGRADED,
                error="source_parameters.nbs is required; undocumented parameters are not guessed",
            )
        try:
            response = self.client.get_json(self.api_path or "", params=params)  # type: ignore[union-attr]
        except ApiClientError as exc:
            return SourceResult("nbs", _api_status(exc), error=str(exc))
        digest = hashlib.sha256(repr(response.data).encode()).hexdigest()
        evidence = Evidence(
            evidence_id=f"ev_nbs_{digest[:16]}",
            source_id="nbs",
            source_name=self.profile.display_name,
            source_grade=SourceGrade.S,
            source_family="nbs-official",
            title="国家统计局官方数据查询",
            url=response.url,
            published_at=query.task.as_of_date,
            retrieved_at=utc_now_iso(),
            excerpt="国家统计局官方发布库返回的结构化数据",
            document_hash=digest,
            metadata={"group": "macro", "payload": response.data},
        )
        return SourceResult(
            "nbs", Availability.AVAILABLE, [evidence], {"macro": response.data}
        )


class SmmOfficialSource(DataSource):
    profile = SourceProfile(
        source_id="smm",
        display_name="上海有色网SMM数据API",
        groups=frozenset({"market", "macro"}),
        grade=SourceGrade.A,
        professionalism=88,
        stability=86,
        completeness=90,
        requires_account=True,
        scraping_based=False,
        supports_realtime=True,
        terms_note="商业API；完整数据、调用与再分发权限以SMM合同为准",
    )

    def __init__(
        self,
        enabled: bool,
        base_url: str | None,
        api_path: str | None,
        token: str | None,
        timeout_seconds: float,
    ) -> None:
        self.enabled = enabled
        self.api_path = api_path
        self.token = token
        self.client = (
            ApiClient(
                ApiClientConfig(
                    base_url=base_url,
                    timeout_seconds=timeout_seconds,
                    default_headers={"Authorization": f"Bearer {token}"} if token else {},
                )
            )
            if base_url
            else None
        )

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        if not self.token:
            return Availability.UNAUTHORIZED
        if not self.client or not self.api_path:
            return Availability.DEGRADED
        return Availability.AVAILABLE

    def fetch(self, query: DataQuery) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult("smm", health, error=f"health={health.value}")
        params = query.task.source_parameters.get("smm")
        if not isinstance(params, dict) or not params:
            return SourceResult("smm", Availability.DEGRADED, error="source_parameters.smm required")
        try:
            response = self.client.get_json(self.api_path or "", params=params)  # type: ignore[union-attr]
        except ApiClientError as exc:
            return SourceResult("smm", _api_status(exc), error=str(exc))
        digest = hashlib.sha256(repr(response.data).encode()).hexdigest()
        evidence = Evidence(
            evidence_id=f"ev_smm_{digest[:16]}",
            source_id="smm",
            source_name=self.profile.display_name,
            source_grade=SourceGrade.A,
            source_family="smm-official-api",
            title="上海有色网行业数据API",
            url=response.url,
            published_at=query.task.as_of_date,
            retrieved_at=utc_now_iso(),
            excerpt="SMM授权API返回的结构化行业或市场数据",
            document_hash=digest,
            metadata={"group": "macro", "payload": response.data},
        )
        return SourceResult(
            "smm", Availability.AVAILABLE, [evidence], {"macro": response.data}
        )


class OfficialPolicySource(DataSource):
    profile = SourceProfile(
        source_id="policy_crawler",
        display_name="官方政策公开文本",
        groups=frozenset({"policy"}),
        grade=SourceGrade.S,
        professionalism=100,
        stability=70,
        completeness=70,
        requires_account=False,
        scraping_based=True,
        terms_note="只抓取父Agent显式提供、域名白名单允许且robots许可的公开政策URL",
    )

    def __init__(
        self,
        enabled: bool,
        approved: bool,
        allowed_hosts: tuple[str, ...],
        timeout_seconds: float,
    ) -> None:
        self.enabled = enabled
        self.approved = approved
        self.crawler = PolicyCrawler(
            CrawlPolicy(
                allowed_hosts=frozenset(allowed_hosts),
                timeout_seconds=timeout_seconds,
                min_interval_seconds=1.0,
            )
        )

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        if not self.approved:
            return Availability.POLICY_BLOCKED
        return Availability.AVAILABLE

    def fetch(self, query: DataQuery) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult("policy_crawler", health, error=f"health={health.value}")
        urls = query.task.source_parameters.get("policy_urls", [])
        if not isinstance(urls, list) or not urls:
            return SourceResult(
                "policy_crawler", Availability.DEGRADED, error="policy_urls not supplied"
            )
        evidence: list[Evidence] = []
        items: list[dict[str, Any]] = []
        errors: list[str] = []
        for url in urls[: min(query.limit, 20)]:
            try:
                document = self.crawler.fetch(str(url))
            except (CrawlBlocked, urllib.error.URLError) as exc:
                errors.append(f"{url}: {exc}")
                continue
            facts = extract_policy_facts(document.text)
            metadata = policy_metadata(facts)
            evidence_id = f"ev_policy_{document.sha256[:16]}"
            evidence.append(
                Evidence(
                    evidence_id=evidence_id,
                    source_id="policy_crawler",
                    source_name=self.profile.display_name,
                    source_grade=SourceGrade.S,
                    source_family=urllib.parse.urlparse(document.url).netloc,
                    title=document.title or "官方政策文本",
                    url=document.url,
                    published_at=metadata.get("published_date") or metadata.get("formed_date"),
                    retrieved_at=utc_now_iso(),
                    excerpt=document.text[:500],
                    document_hash=document.sha256,
                    metadata={
                        "group": "policy",
                        "text": document.text,
                        "policy_metadata": metadata,
                        "policy_facts": facts,
                    },
                )
            )
            items.append(
                {
                    "title": document.title,
                    "url": document.url,
                    "text": document.text,
                    "evidence_id": evidence_id,
                    "policy_metadata": metadata,
                    "policy_facts": facts,
                }
            )
        status = Availability.AVAILABLE if evidence else Availability.TEMPORARILY_UNAVAILABLE
        return SourceResult(
            "policy_crawler",
            status,
            evidence,
            {"policy": {"items": items}} if items else {},
            error="; ".join(errors) if errors else None,
        )
