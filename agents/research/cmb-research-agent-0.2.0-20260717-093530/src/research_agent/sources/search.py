from __future__ import annotations

import hashlib
from typing import Any

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso
from research_agent.tools import ApiClient, ApiClientConfig
from research_agent.tools.api_client import ApiClientError

from .base import DataQuery, DataSource, SourceProfile, SourceResult


class SearchApiSource(DataSource):
    def __init__(self, provider: str, *, enabled: bool, token: str | None,
                 timeout_seconds: float = 20.0) -> None:
        self.provider = provider
        self.enabled = enabled
        self.token = token
        if provider == "brave_search":
            name, base, path, header = (
                "Brave Search API", "https://api.search.brave.com", "/res/v1/web/search",
                {"X-Subscription-Token": token or ""},
            )
        elif provider == "tavily_search":
            name, base, path, header = (
                "Tavily Search API", "https://api.tavily.com", "/search", {},
            )
        else:
            raise ValueError(f"unsupported search provider: {provider}")
        self.path = path
        self.profile = SourceProfile(
            source_id=provider,
            display_name=name,
            groups=frozenset({"news_sentiment", "broker_report", "risk", "policy", "market"}),
            grade=SourceGrade.B,
            professionalism=75,
            stability=82,
            completeness=88,
            requires_account=True,
            scraping_based=False,
            terms_note="正式搜索API仅负责候选发现；结果摘要须清洗并交叉验证",
        )
        self.client = ApiClient(ApiClientConfig(
            base_url=base,
            timeout_seconds=timeout_seconds,
            default_headers=header,
            require_https=True,
        ))

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        return Availability.AVAILABLE if self.token else Availability.UNAUTHORIZED

    def fetch(self, query: DataQuery) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult(self.profile.source_id, health, error=f"health={health.value}")
        plans = query.search_queries
        if not plans:
            return SourceResult(self.profile.source_id, Availability.DEGRADED,
                                error="search query plan is empty")
        evidence: list[Evidence] = []
        failures = 0
        per_query = max(1, min(10, query.limit // max(1, len(plans))))
        for plan in plans:
            try:
                rows = self._search(plan["query"], per_query, query)
            except ApiClientError:
                failures += 1
                continue
            for rank, row in enumerate(rows, 1):
                url = str(row.get("url", ""))
                title = str(row.get("title", "")).strip()
                excerpt = str(row.get("content") or row.get("description") or "").strip()
                if not url or not title:
                    continue
                digest = hashlib.sha256(
                    f"{self.provider}|{url}|{title}".encode("utf-8")
                ).hexdigest()
                published = row.get("published_date") or row.get("page_age")
                candidate_type = self._candidate_type(plan, url, title)
                evidence.append(Evidence(
                    evidence_id=f"ev_{self.provider}_{digest[:16]}",
                    source_id=self.provider,
                    source_name=self.profile.display_name,
                    source_grade=self.profile.grade,
                    source_family=f"web:{url.split('/')[2].lower() if '//' in url else self.provider}",
                    title=title,
                    url=url,
                    published_at=str(published)[:10] if published else None,
                    retrieved_at=utc_now_iso(),
                    excerpt=excerpt[:4000],
                    document_hash=digest,
                    metadata={
                        "group": candidate_type,
                        "candidate_type": candidate_type,
                        "retrieval_candidate": True,
                        "evidence_stage": "search_discovery",
                        "query": plan["query"],
                        "query_strategy": plan["strategy"],
                        "search_rank": rank,
                        "provider": self.provider,
                    },
                ))
        if not evidence and failures:
            return SourceResult(self.profile.source_id, Availability.TEMPORARILY_UNAVAILABLE,
                                error=f"all {failures} search calls failed")
        return SourceResult(
            self.profile.source_id,
            Availability.AVAILABLE,
            evidence=evidence[:query.limit],
            structured={"search_discovery": {"candidate_count": len(evidence)}},
        )

    def _search(self, text: str, count: int, query: DataQuery) -> list[dict[str, Any]]:
        if self.provider == "brave_search":
            response = self.client.get_json(self.path, params={
                "q": text, "count": min(count, 20), "country": "CN",
                "search_lang": "zh-hans", "extra_snippets": "true",
            })
            payload = response.data if isinstance(response.data, dict) else {}
            web = payload.get("web", {}) if isinstance(payload, dict) else {}
            return list(web.get("results", [])) if isinstance(web, dict) else []
        response = self.client.post_json(self.path, payload={
            "api_key": self.token,
            "query": text,
            "search_depth": "advanced",
            "max_results": min(count, 20),
            "include_answer": False,
            "include_raw_content": False,
            "topic": "news" if "新闻" in text or "舆情" in text else "general",
            "days": 1095,
        })
        payload = response.data if isinstance(response.data, dict) else {}
        return list(payload.get("results", []))

    @staticmethod
    def _candidate_type(plan: dict[str, str], url: str, title: str) -> str:
        if plan["strategy"] == "broker_report" or url.lower().endswith(".pdf"):
            return "broker_report"
        if plan["strategy"] == "disclosure" or "公告" in title:
            return "disclosure"
        if plan["strategy"] == "community" or "xueqiu.com" in url:
            return "community_sentiment"
        return "news"
