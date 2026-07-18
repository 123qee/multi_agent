from __future__ import annotations

import hashlib
import html
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso
from research_agent.tools import ApiClient, ApiClientConfig, CrawlPolicy, PolicyCrawler
from research_agent.tools.api_client import ApiClientError
from research_agent.tools.crawler import CrawlBlocked

from .base import DataQuery, DataSource, SourceProfile, SourceResult


def _plain_text(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    return " ".join(html.unescape(value).split())


def _published_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if "," in text or "+" in text or "GMT" in text.upper():
            return parsedate_to_datetime(text).date().isoformat()
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else None


def _unwrap_bing_news_url(value: str) -> str:
    """Return the HTTPS publisher URL embedded in Bing RSS redirect links."""
    text = html.unescape(value or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.hostname and parsed.hostname.lower().endswith("bing.com"):
        target = urllib.parse.parse_qs(parsed.query).get("url", [""])[0]
        target = urllib.parse.unquote(target).strip()
        if urllib.parse.urlparse(target).scheme.lower() == "https":
            return target
    return text


def _candidate_type(plan: dict[str, str], url: str, title: str) -> str:
    strategy = plan["strategy"]
    if strategy in {"regulation", "industry_external_environment"}:
        return "legal_regulation"
    if strategy in {"legal_case", "negative_check", "industry_bottleneck", "company_bottleneck"}:
        return "risk_event"
    if strategy == "technology":
        return "technology"
    if strategy in {"financial", "company_operating", "company_settlement_proxy"}:
        return "financial_disclosure"
    if strategy in {"annual_report", "exchange_filing", "leader_annual_report"}:
        return "annual_report"
    if strategy in {
        "chain_leaders",
        "leader_filings",
        "chain_stage_material",
        "chain_stage_equipment",
        "chain_stage_manufacturing",
        "chain_stage_downstream",
        "industry_transmission",
        "industry_value_distribution",
        "industry_supply_demand",
        "industry_collaboration",
        "company_chain_position",
        "company_concentration",
    }:
        return "supply_chain"
    if strategy == "qualification":
        return "qualification"
    if strategy == "company_official":
        return "company_official"
    if strategy == "broker_report" or url.lower().endswith(".pdf"):
        return "broker_report"
    if strategy == "disclosure" or "公告" in title:
        return "disclosure"
    if strategy == "community" or "xueqiu.com" in url:
        return "community_sentiment"
    return "news"


def _evidence_group(candidate_type: str) -> str:
    return {
        "legal_regulation": "policy",
        "risk_event": "risk",
        "technology": "patent",
        "financial_disclosure": "financial",
        "annual_report": "financial",
        "supply_chain": "market",
        "qualification": "qualification",
        "company_official": "business_registry",
        "broker_report": "broker_report",
        "disclosure": "financial",
        "community_sentiment": "news_sentiment",
        "news": "news_sentiment",
    }.get(candidate_type, "news_sentiment")


class _EvidenceBuilder:
    """Upgrade search discovery snippets to controlled full-text evidence when permitted."""

    def __init__(
        self,
        provider: str,
        profile: SourceProfile,
        *,
        crawl_public_pages: bool,
        crawl_allowed_hosts: tuple[str, ...],
        crawl_max_documents: int,
        timeout_seconds: float,
    ) -> None:
        self.provider = provider
        self.profile = profile
        self.crawl_max_documents = max(0, crawl_max_documents)
        self.crawled = 0
        self.crawler = None
        if crawl_public_pages and crawl_allowed_hosts and self.crawl_max_documents:
            self.crawler = PolicyCrawler(
                CrawlPolicy(
                    allowed_hosts=frozenset(crawl_allowed_hosts),
                    timeout_seconds=timeout_seconds,
                    min_interval_seconds=1.0,
                    respect_robots=True,
                    require_https=True,
                    allow_subdomains=True,
                    allow_pdf=True,
                )
            )

    def start_batch(self) -> None:
        """Reset the full-text crawl budget for each independent research task."""
        self.crawled = 0

    def build(
        self,
        row: dict[str, Any],
        plan: dict[str, str],
        rank: int,
        subject: str,
    ) -> Evidence | None:
        url = str(row.get("url", "")).strip()
        title = _plain_text(str(row.get("title", "")))
        excerpt = _plain_text(
            str(row.get("raw_content") or row.get("content") or row.get("description") or "")
        )
        if not url or not title:
            return None

        stage = "search_discovery"
        content_type = None
        crawl_error = None
        document_hash = hashlib.sha256(
            f"{self.provider}|{url}|{title}|{excerpt}".encode("utf-8")
        ).hexdigest()
        raw_content = str(row.get("raw_content") or "").strip()
        if raw_content:
            excerpt = _plain_text(raw_content)[:12000]
            stage = "provider_fulltext"
            document_hash = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()
        elif self._should_crawl(url, title, excerpt, subject):
            try:
                document = self.crawler.fetch(url)  # type: ignore[union-attr]
                self.crawled += 1
                if document.text:
                    excerpt = document.text[:12000]
                    title = document.title or title
                    url = document.url
                    stage = "fetched_fulltext"
                    content_type = document.content_type
                    document_hash = document.sha256
            except (CrawlBlocked, OSError, ValueError) as exc:
                self.crawled += 1
                crawl_error = f"{type(exc).__name__}: {exc}"

        candidate_type = _candidate_type(plan, url, title)
        host = urllib.parse.urlparse(url).hostname or self.provider
        digest = hashlib.sha256(f"{self.provider}|{url}|{title}".encode("utf-8")).hexdigest()
        return Evidence(
            evidence_id=f"ev_{self.provider}_{digest[:16]}",
            source_id=self.provider,
            source_name=self.profile.display_name,
            source_grade=self.profile.grade,
            source_family=f"web:{host.lower()}",
            title=title,
            url=url,
            published_at=_published_date(row.get("published_date") or row.get("page_age")),
            retrieved_at=utc_now_iso(),
            excerpt=excerpt[:12000],
            document_hash=document_hash,
            metadata={
                "group": _evidence_group(candidate_type),
                "candidate_type": candidate_type,
                "retrieval_candidate": True,
                "evidence_stage": stage,
                "query": plan["query"],
                "original_query": plan.get("original_query"),
                "query_strategy": plan["strategy"],
                "search_rank": rank,
                "provider": self.provider,
                "search_endpoint": plan.get("search_endpoint"),
                "content_type": content_type,
                "crawl_error": crawl_error,
                "fulltext_verified": stage in {"provider_fulltext", "fetched_fulltext"},
            },
        )

    def _should_crawl(self, url: str, title: str, excerpt: str, subject: str) -> bool:
        if self.crawler is None or self.crawled >= self.crawl_max_documents:
            return False
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() != "https":
            return False
        combined = title + " " + excerpt
        return subject in combined or subject in urllib.parse.unquote(url)


def _build_stratified_evidence(
    builder: _EvidenceBuilder,
    buckets: list[tuple[dict[str, str], list[dict[str, Any]]]],
    *,
    subject: str,
    limit: int,
) -> list[Evidence]:
    """Round-robin result rows so early broad queries cannot consume the budget."""
    evidence: list[Evidence] = []
    max_rows = max((len(rows) for _, rows in buckets), default=0)
    for row_index in range(max_rows):
        for plan, rows in buckets:
            if row_index >= len(rows):
                continue
            item = builder.build(rows[row_index], plan, row_index + 1, subject)
            if item is not None:
                evidence.append(item)
            if len(evidence) >= limit:
                return evidence
    return evidence


def _bing_news_query(plan: dict[str, str], subject: str) -> str:
    """Use concise strategy-specific queries because Bing RSS degrades on long Chinese prompts."""
    year = str(datetime.now().year)
    suffixes = {
        "exact": f"新闻 经营 {year}",
        "synonym": f"新闻 业绩 风险 {year}",
        "community": f"舆情 争议 业绩 {year}",
        "broker_report": f"研报 深度报告 {year}",
        "disclosure": f"公告 年报 {year}",
        "annual_report": f"年度报告 年报 {year}",
        "exchange_filing": f"交易所 公告 年报 {year}",
        "news": f"新闻 {year}",
        "media": f"新闻 经营动态 {year}",
        "negative_check": f"风险 监管 处罚 {year}",
        "legal_case": f"诉讼 仲裁 处罚 {year}",
        "chain_stage_material": f"上游 原材料 价格 产能 库存 {year}",
        "chain_stage_equipment": f"上游 设备 国产化 交付周期 {year}",
        "chain_stage_manufacturing": f"中游 制造 产能利用率 订单 {year}",
        "chain_stage_downstream": f"下游 需求 出货 库存 {year}",
        "industry_transmission": f"价格 出货 交付周期 账期 {year}",
        "industry_value_distribution": f"上游 中游 下游 毛利率 利润分布 {year}",
        "industry_supply_demand": f"产能利用率 订单 库存 供需 {year}",
        "industry_collaboration": f"客户 供应商 集中度 产业链协同 {year}",
        "industry_bottleneck": f"关键资源 核心技术 出口管制 断链风险 {year}",
        "industry_external_environment": f"工信部 政策 补贴 出口管制 {year}",
        "company_chain_position": f"产业链地位 市场份额 供应商 客户 {year}",
        "company_operating": f"产能利用率 销量 资本开支 毛利率 营收 {year}",
        "company_settlement_proxy": "应收账款 应付账款 周转天数 年报",
        "company_concentration": "前五大客户 前五大供应商 集中度 年报",
        "company_bottleneck": f"关键资源 核心技术 单一来源 供应链中断 {year}",
    }
    strategy = str(plan.get("strategy") or "")
    suffix = suffixes.get(strategy)
    return f'"{subject}" {suffix}' if suffix else str(plan.get("query") or subject)


class SearchApiSource(DataSource):
    def __init__(
        self,
        provider: str,
        *,
        enabled: bool,
        token: str | None,
        timeout_seconds: float = 20.0,
        crawl_public_pages: bool = False,
        crawl_allowed_hosts: tuple[str, ...] = (),
        crawl_max_documents: int = 5,
        max_queries: int = 24,
        requests_per_minute: int = 6,
        base_url: str | None = None,
        api_path: str | None = None,
    ) -> None:
        self.provider = provider
        self.enabled = enabled
        self.token = token
        if provider == "brave_search":
            name, base, path, header = (
                "Brave Search API",
                "https://api.search.brave.com",
                "/res/v1/web/search",
                {"X-Subscription-Token": token or ""},
            )
        elif provider == "tavily_search":
            name, base, path, header = (
                "Tavily Search API",
                "https://api.tavily.com",
                "/search",
                {},
            )
        elif provider == "baidu_search":
            name, base, path, header = (
                "百度AI搜索",
                "https://qianfan.baidubce.com",
                "/v2/ai_search/web_search",
                {
                    "Authorization": f"Bearer {token or ''}",
                    "X-Appbuilder-Authorization": f"Bearer {token or ''}",
                },
            )
        else:
            raise ValueError(f"unsupported search provider: {provider}")
        base = base_url or base
        path = api_path or path
        self.path = path
        self.max_queries = max(1, min(max_queries, 40))
        self.min_query_interval = 60.0 / max(1, requests_per_minute)
        self._query_lock = threading.Lock()
        self._next_query_at = 0.0
        self.profile = SourceProfile(
            source_id=provider,
            display_name=name,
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
                    "news_sentiment",
                }
            ),
            grade=SourceGrade.B,
            professionalism=75,
            stability=82,
            completeness=88,
            requires_account=True,
            scraping_based=False,
            terms_note="正式搜索API负责候选发现；获准页面继续经robots校验抓取全文",
        )
        self.client = ApiClient(
            ApiClientConfig(
                base_url=base,
                timeout_seconds=timeout_seconds,
                max_retries=2,
                default_headers=header,
                require_https=True,
                retry_post_on_transport_error=True,
                retry_rate_limit=False,
            )
        )
        self.builder = _EvidenceBuilder(
            provider,
            self.profile,
            crawl_public_pages=crawl_public_pages,
            crawl_allowed_hosts=crawl_allowed_hosts,
            crawl_max_documents=crawl_max_documents,
            timeout_seconds=timeout_seconds,
        )
        self.include_raw_content = crawl_public_pages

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
            return SourceResult(
                self.profile.source_id,
                Availability.DEGRADED,
                error="search query plan is empty",
            )
        plans = tuple(self._select_plans(plans))
        self.builder.start_batch()
        buckets: list[tuple[dict[str, str], list[dict[str, Any]]]] = []
        failures = 0
        last_error: str | None = None
        terminal_status: Availability | None = None
        per_query = max(1, min(10, query.limit // max(1, len(plans))))
        for plan in plans:
            if not self._wait_for_query_slot(query.deadline_monotonic):
                last_error = "time budget exhausted before next search query"
                terminal_status = Availability.TEMPORARILY_UNAVAILABLE
                break
            try:
                rows = self._search(plan, per_query)
            except ApiClientError as exc:
                failures += 1
                last_error = str(exc)
                if exc.status_code == 429:
                    terminal_status = Availability.RATE_LIMITED
                    break
                continue
            buckets.append((plan, rows))
        evidence = _build_stratified_evidence(
            self.builder,
            buckets,
            subject=query.task.subject,
            limit=query.limit,
        )
        if not evidence and (failures or terminal_status):
            return SourceResult(
                self.profile.source_id,
                terminal_status or Availability.TEMPORARILY_UNAVAILABLE,
                error=(
                    f"all {failures} search calls failed"
                    + (f"; last_error={last_error}" if last_error else "")
                ),
            )
        return SourceResult(
            self.profile.source_id,
            Availability.DEGRADED if terminal_status else Availability.AVAILABLE,
            evidence=evidence[: query.limit],
            structured={"search_discovery": {"candidate_count": len(evidence)}},
            error=last_error if terminal_status else None,
        )

    def _wait_for_query_slot(self, deadline: float | None) -> bool:
        with self._query_lock:
            now = time.monotonic()
            wait_seconds = max(0.0, self._next_query_at - now)
            if deadline is not None and now + wait_seconds >= deadline:
                return False
            if wait_seconds:
                time.sleep(wait_seconds)
            self._next_query_at = time.monotonic() + self.min_query_interval
            return True

    def _select_plans(self, plans: tuple[dict[str, str], ...]) -> list[dict[str, str]]:
        selected: list[dict[str, str]] = []
        seen_strategies: set[str] = set()
        for plan in plans:
            strategy = str(plan.get("strategy") or "")
            if strategy in seen_strategies:
                continue
            seen_strategies.add(strategy)
            selected.append(plan)
            if len(selected) >= self.max_queries:
                return selected
        for plan in plans:
            if plan in selected:
                continue
            selected.append(plan)
            if len(selected) >= self.max_queries:
                break
        return selected

    def _search(self, plan: dict[str, str], count: int) -> list[dict[str, Any]]:
        text = plan["query"]
        if self.provider == "brave_search":
            response = self.client.get_json(
                self.path,
                params={
                    "q": text,
                    "count": min(count, 20),
                    "country": "CN",
                    "search_lang": "zh-hans",
                    "extra_snippets": "true",
                },
            )
            payload = response.data if isinstance(response.data, dict) else {}
            web = payload.get("web", {}) if isinstance(payload, dict) else {}
            return list(web.get("results", [])) if isinstance(web, dict) else []
        if self.provider == "baidu_search":
            response = self.client.post_json(
                self.path,
                payload={
                    "messages": [{"role": "user", "content": text}],
                    "search_source": "baidu_search_v2",
                    "resource_type_filter": [{"type": "web", "top_k": min(count, 20)}],
                    "search_recency_filter": "year",
                    "safe_search": True,
                    "sort": {"priority": "auto"},
                },
            )
            payload = response.data if isinstance(response.data, dict) else {}
            references = payload.get("references", []) if isinstance(payload, dict) else []
            return [
                {
                    "title": item.get("title") or "",
                    "url": item.get("url") or "",
                    "description": item.get("content") or item.get("snippet") or "",
                    "published_date": item.get("date") or item.get("publish_time"),
                }
                for item in references
                if isinstance(item, dict)
            ]
        recent_strategies = {"news", "media", "negative_check", "legal_case"}
        response = self.client.post_json(
            self.path,
            payload={
                "api_key": self.token,
                "query": text,
                "search_depth": "advanced",
                "max_results": min(count, 20),
                "include_answer": False,
                "include_raw_content": self.include_raw_content,
                "topic": "news" if "新闻" in text or "舆情" in text else "general",
                "days": 365 if plan.get("strategy") in recent_strategies else 730,
            },
        )
        payload = response.data if isinstance(response.data, dict) else {}
        return list(payload.get("results", []))


class BingNewsRssSource(DataSource):
    """No-account news RSS fallback; lower priority than formal web-search APIs."""

    profile = SourceProfile(
        source_id="bing_news_rss",
        display_name="Bing News RSS",
        groups=frozenset({"news_sentiment", "risk", "market", "policy"}),
        grade=SourceGrade.C,
        professionalism=62,
        stability=55,
        completeness=65,
        requires_account=False,
        scraping_based=False,
        experimental=True,
        terms_note="公开新闻RSS、无正式SLA；仅用于候选发现，结论仍需全文和独立来源验证",
    )

    def __init__(
        self,
        *,
        enabled: bool,
        timeout_seconds: float = 20.0,
        max_queries: int = 6,
        requests_per_minute: int = 3,
        crawl_public_pages: bool = False,
        crawl_allowed_hosts: tuple[str, ...] = (),
        crawl_max_documents: int = 5,
    ) -> None:
        self.enabled = enabled
        self.max_queries = max(1, min(max_queries, 40))
        self.min_query_interval = 60.0 / max(1, requests_per_minute)
        self._query_lock = threading.Lock()
        self._next_query_at = 0.0
        self.client = ApiClient(
            ApiClientConfig(
                base_url="https://www.bing.com",
                timeout_seconds=timeout_seconds,
                max_retries=2,
                require_https=True,
            )
        )
        self.builder = _EvidenceBuilder(
            "bing_news_rss",
            self.profile,
            crawl_public_pages=crawl_public_pages,
            crawl_allowed_hosts=crawl_allowed_hosts,
            crawl_max_documents=crawl_max_documents,
            timeout_seconds=timeout_seconds,
        )

    def health(self) -> Availability:
        return Availability.AVAILABLE if self.enabled else Availability.DISABLED

    def fetch(self, query: DataQuery) -> SourceResult:
        if not self.enabled:
            return SourceResult("bing_news_rss", Availability.DISABLED, error="disabled")
        allowed_strategies = {
            "exact",
            "synonym",
            "news",
            "step_back",
            "query_rewrite",
            "media",
            "financial",
            "regulation",
            "legal_case",
            "technology",
            "supply_chain",
            "qualification",
            "negative_check",
            "international",
            "company_official",
            "broker_report",
            "disclosure",
            "annual_report",
            "exchange_filing",
            "chain_leaders",
            "leader_filings",
            "leader_annual_report",
            "chain_stage_material",
            "chain_stage_equipment",
            "chain_stage_manufacturing",
            "chain_stage_downstream",
            "industry_transmission",
            "industry_value_distribution",
            "industry_supply_demand",
            "industry_collaboration",
            "industry_bottleneck",
            "industry_external_environment",
            "company_chain_position",
            "company_operating",
            "company_settlement_proxy",
            "company_concentration",
            "company_bottleneck",
        }
        eligible = [p for p in query.search_queries if p.get("strategy") in allowed_strategies]
        plans: list[dict[str, str]] = []
        seen_strategies: set[str] = set()
        for plan in eligible:
            strategy = str(plan.get("strategy") or "")
            if strategy in seen_strategies:
                continue
            seen_strategies.add(strategy)
            plans.append(plan)
        for plan in eligible:
            if plan not in plans:
                plans.append(plan)
        self.builder.start_batch()
        buckets: list[tuple[dict[str, str], list[dict[str, Any]]]] = []
        failures = 0
        last_error: str | None = None
        for plan in plans[: self.max_queries]:
            if not self._wait_for_query_slot(query.deadline_monotonic):
                last_error = "time budget exhausted before next keyword RSS query"
                failures += 1
                break
            endpoint = "/news/search"
            rss_query = _bing_news_query(plan, query.task.subject)
            try:
                response = self.client.get_text(
                    endpoint,
                    params={"q": rss_query, "format": "rss", "setlang": "zh-cn"},
                )
                rows = self._parse_rss(str(response.data))
            except (ApiClientError, ET.ParseError) as exc:
                failures += 1
                last_error = (
                    str(exc) if isinstance(exc, ApiClientError) else type(exc).__name__
                )
                continue
            active_plan = {
                **plan,
                "query": rss_query,
                "original_query": str(plan.get("query") or ""),
                "search_endpoint": endpoint,
            }
            buckets.append((active_plan, rows[:10]))
        evidence = _build_stratified_evidence(
            self.builder,
            buckets,
            subject=query.task.subject,
            limit=query.limit,
        )
        if not evidence and failures:
            return SourceResult(
                "bing_news_rss",
                Availability.TEMPORARILY_UNAVAILABLE,
                error=(
                    f"all {failures} keyword RSS queries failed"
                    + (f"; last_error={last_error}" if last_error else "")
                ),
            )
        return SourceResult(
            "bing_news_rss",
            Availability.AVAILABLE,
            evidence=evidence[: query.limit],
            structured={"search_discovery": {"candidate_count": len(evidence)}},
        )

    def _wait_for_query_slot(self, deadline: float | None) -> bool:
        with self._query_lock:
            now = time.monotonic()
            wait_seconds = max(0.0, self._next_query_at - now)
            if deadline is not None and now + wait_seconds >= deadline:
                return False
            if wait_seconds:
                time.sleep(wait_seconds)
            self._next_query_at = time.monotonic() + self.min_query_interval
            return True

    @staticmethod
    def _parse_rss(raw: str) -> list[dict[str, Any]]:
        root = ET.fromstring(raw)
        rows: list[dict[str, Any]] = []
        for item in root.findall("./channel/item"):
            rows.append(
                {
                    "title": item.findtext("title") or "",
                    "url": _unwrap_bing_news_url(item.findtext("link") or ""),
                    "description": item.findtext("description") or "",
                    "published_date": item.findtext("pubDate") or "",
                }
            )
        return rows
