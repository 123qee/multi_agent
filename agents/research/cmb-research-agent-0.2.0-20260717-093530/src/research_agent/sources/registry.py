from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from research_agent.config import Settings
from research_agent.schemas import Availability, SourceGrade

from .base import DataQuery, DataSource, SourceProfile, SourceResult
from .mock import MockSource
from .local_server import LocalServerSource
from .official import NbsOfficialSource, OfficialPolicySource, SmmOfficialSource
from .python_libs import AkshareSource, EfinanceSource, TushareSource
from .rest import ExperimentalVendorSource, ItickSource, OpenBBSource
from .search import BingNewsRssSource, SearchApiSource


def _is_intranet_host(url_or_host: str | None) -> bool:
    """判断是否内网/实验室网段（含赛题机 8.161.*、回环与 RFC1918）。"""
    if not url_or_host:
        return False
    raw = url_or_host.strip().lower()
    host = urlparse(raw).hostname if "://" in raw else raw.split("/")[0].split(":")[0]
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    if host.startswith("8.161."):  # 赛题实验室网段
        return True
    if host.startswith("10."):
        return True
    if host.startswith("192.168."):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    extra = os.getenv("RESEARCH_INTRANET_HOSTS", "")
    for item in extra.split(","):
        item = item.strip().lower()
        if item and (host == item or host.endswith("." + item) or item in host):
            return True
    return False


def _with_tier(source: DataSource, tier: int) -> DataSource:
    profile = source.profile
    if getattr(profile, "network_tier", None) == tier:
        return source
    try:
        source.profile = replace(profile, network_tier=tier)
    except TypeError:
        # 部分源把 profile 写在类属性上
        object.__setattr__(source, "profile", replace(profile, network_tier=tier))
    return source


@dataclass
class CircuitState:
    consecutive_failures: int = 0
    opened_until: float = 0.0


class SourceRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, DataSource] = {}
        self._rpm: dict[str, int] = {}
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._circuits: dict[str, CircuitState] = defaultdict(CircuitState)
        self._lock = threading.Lock()

    def register(self, source: DataSource, requests_per_minute: int = 12) -> None:
        self._sources[source.profile.source_id] = source
        self._rpm[source.profile.source_id] = max(1, requests_per_minute)

    def describe(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for source in sorted(self._sources.values(), key=lambda item: item.profile.source_id):
            profile = source.profile
            rows.append(
                {
                    "source_id": profile.source_id,
                    "name": profile.display_name,
                    "groups": sorted(profile.groups),
                    "grade": profile.grade.value,
                    "professionalism": profile.professionalism,
                    "stability": profile.stability,
                    "completeness": profile.completeness,
                    "routing_score": round(profile.routing_score, 2),
                    "health": source.health().value,
                    "experimental": profile.experimental,
                    "scraping_based": profile.scraping_based,
                    "network_tier": int(getattr(profile, "network_tier", 2)),
                    "terms_note": profile.terms_note,
                }
            )
        return rows

    def select(self, query: DataQuery) -> list[DataSource]:
        allowed = set(query.task.allowed_source_groups)
        selected: list[DataSource] = []
        for source in self._sources.values():
            if not (source.profile.groups & query.groups):
                continue
            if allowed and not (source.profile.groups & allowed) and source.profile.source_id not in allowed:
                continue
            if source.health() not in {Availability.AVAILABLE, Availability.DEGRADED}:
                continue
            selected.append(source)
        # 严格顺序：本地 /data(0) → 内网(1) → 外网(2)，同档再按 routing_score
        return sorted(
            selected,
            key=lambda item: (
                int(getattr(item.profile, "network_tier", 2)),
                -item.profile.routing_score,
                item.profile.source_id,
            ),
        )

    def execute(self, source: DataSource, query: DataQuery) -> SourceResult:
        source_id = source.profile.source_id
        if self._circuit_open(source_id):
            return SourceResult(
                source_id,
                Availability.TEMPORARILY_UNAVAILABLE,
                error="circuit breaker open",
            )
        if not self._acquire_rate_slot(source_id):
            return SourceResult(source_id, Availability.RATE_LIMITED, error="local rate limit")
        try:
            result = source.fetch(query)
        except Exception as exc:  # noqa: BLE001 - source boundary must isolate providers
            # Never allow one vendor's TLS/SDK/parser failure to abort later
            # keyword sources. Keep the error safe: exception messages may
            # contain request URLs, account names or vendor payload fragments.
            result = SourceResult(
                source_id,
                Availability.TEMPORARILY_UNAVAILABLE,
                error=f"source execution failed: {type(exc).__name__}",
            )
        self._record_result(source_id, result.status)
        return result

    def _circuit_open(self, source_id: str) -> bool:
        state = self._circuits[source_id]
        return state.opened_until > time.monotonic()

    def _acquire_rate_slot(self, source_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            calls = self._calls[source_id]
            while calls and calls[0] <= now - 60:
                calls.popleft()
            if len(calls) >= self._rpm[source_id]:
                return False
            calls.append(now)
            return True

    def _record_result(self, source_id: str, status: Availability) -> None:
        state = self._circuits[source_id]
        if status is Availability.AVAILABLE:
            state.consecutive_failures = 0
            state.opened_until = 0.0
            return
        if status in {
            Availability.TEMPORARILY_UNAVAILABLE,
            Availability.RATE_LIMITED,
        }:
            state.consecutive_failures += 1
            if state.consecutive_failures >= 3:
                state.opened_until = time.monotonic() + 60


def build_default_registry(settings: Settings, fixture_path: Path | None = None) -> SourceRegistry:
    registry = SourceRegistry()
    cfg = settings.sources

    # tier0: 赛题本地 /data + mock
    local_cfg = cfg["local_server"]
    registry.register(
        _with_tier(
            LocalServerSource(
                enabled=local_cfg.enabled,
                data_dir=local_cfg.base_url,
            ),
            0,
        ),
        local_cfg.requests_per_minute,
    )
    registry.register(
        _with_tier(
            MockSource(
                fixture_path,
                enabled=cfg["mock"].enabled or fixture_path is not None,
            ),
            0,
        ),
        cfg["mock"].requests_per_minute,
    )

    # tier1/2: OpenBB 等按 URL 判断内网或外网
    openbb = OpenBBSource(
        enabled=cfg["openbb"].enabled,
        base_url=cfg["openbb"].base_url,
        market_path=cfg["openbb"].market_path,
        token=cfg["openbb"].token,
        timeout_seconds=cfg["openbb"].timeout_seconds,
    )
    registry.register(
        _with_tier(openbb, 1 if _is_intranet_host(cfg["openbb"].base_url) else 2),
        cfg["openbb"].requests_per_minute,
    )

    # tier2: 公网 API / 爬虫（默认外网）
    for source, rpm in (
        (
            TushareSource(cfg["tushare"].enabled, cfg["tushare"].token),
            cfg["tushare"].requests_per_minute,
        ),
        (
            AkshareSource(cfg["akshare"].enabled, cfg["akshare"].allow_scraping),
            cfg["akshare"].requests_per_minute,
        ),
        (
            EfinanceSource(cfg["efinance"].enabled, cfg["efinance"].allow_scraping),
            cfg["efinance"].requests_per_minute,
        ),
        (
            ItickSource(
                enabled=cfg["itick"].enabled,
                base_url=cfg["itick"].base_url,
                market_path=cfg["itick"].market_path,
                token=cfg["itick"].token,
                timeout_seconds=cfg["itick"].timeout_seconds,
            ),
            cfg["itick"].requests_per_minute,
        ),
        (
            NbsOfficialSource(
                enabled=cfg["nbs"].enabled,
                base_url=cfg["nbs"].base_url,
                api_path=cfg["nbs"].market_path,
                timeout_seconds=cfg["nbs"].timeout_seconds,
            ),
            cfg["nbs"].requests_per_minute,
        ),
        (
            SmmOfficialSource(
                enabled=cfg["smm"].enabled,
                base_url=cfg["smm"].base_url,
                api_path=cfg["smm"].market_path,
                token=cfg["smm"].token,
                timeout_seconds=cfg["smm"].timeout_seconds,
            ),
            cfg["smm"].requests_per_minute,
        ),
        (
            OfficialPolicySource(
                enabled=cfg["policy_crawler"].enabled,
                approved=cfg["policy_crawler"].allow_scraping,
                allowed_hosts=cfg["policy_crawler"].allowed_hosts,
                timeout_seconds=cfg["policy_crawler"].timeout_seconds,
            ),
            cfg["policy_crawler"].requests_per_minute,
        ),
    ):
        registry.register(_with_tier(source, 2), rpm)

    for source_id in ("brave_search", "tavily_search", "baidu_search"):
        source_cfg = cfg.get(source_id)
        if source_cfg is None:
            continue
        registry.register(
            _with_tier(
                SearchApiSource(
                    source_id,
                    enabled=source_cfg.enabled,
                    token=source_cfg.token,
                    timeout_seconds=source_cfg.timeout_seconds,
                    crawl_public_pages=source_cfg.allow_scraping,
                    crawl_allowed_hosts=source_cfg.allowed_hosts,
                    crawl_max_documents=source_cfg.max_documents,
                    max_queries=source_cfg.max_queries,
                    requests_per_minute=source_cfg.requests_per_minute,
                    base_url=source_cfg.base_url,
                    api_path=source_cfg.market_path,
                ),
                2,
            ),
            source_cfg.requests_per_minute,
        )

    bing_cfg = cfg["bing_news_rss"]
    registry.register(
        _with_tier(
            BingNewsRssSource(
                enabled=bing_cfg.enabled,
                timeout_seconds=bing_cfg.timeout_seconds,
                max_queries=bing_cfg.max_queries,
                requests_per_minute=bing_cfg.requests_per_minute,
                crawl_public_pages=bing_cfg.allow_scraping,
                crawl_allowed_hosts=bing_cfg.allowed_hosts,
                crawl_max_documents=bing_cfg.max_documents,
            ),
            2,
        ),
        bing_cfg.requests_per_minute,
    )

    for source_id, display_name in (("xtick", "XTick"), ("quantdash", "QuantDash")):
        source_cfg = cfg[source_id]
        tier = 1 if _is_intranet_host(source_cfg.base_url) else 2
        profile = SourceProfile(
            source_id=source_id,
            display_name=display_name,
            groups=frozenset({"market", "financial"}),
            grade=SourceGrade.C,
            professionalism=50,
            stability=40,
            completeness=60,
            requires_account=True,
            scraping_based=False,
            experimental=True,
            supports_realtime=True,
            terms_note="官方能力、HTTPS端点、SLA与再分发授权需人工核验",
            network_tier=tier,
        )
        registry.register(
            ExperimentalVendorSource(
                profile,
                enabled=source_cfg.enabled,
                base_url=source_cfg.base_url,
                market_path=source_cfg.market_path,
                token=source_cfg.token,
                timeout_seconds=source_cfg.timeout_seconds,
            ),
            source_cfg.requests_per_minute,
        )
    return registry
