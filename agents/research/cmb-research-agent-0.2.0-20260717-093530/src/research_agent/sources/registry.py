from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from research_agent.config import Settings
from research_agent.schemas import Availability, SourceGrade

from .base import DataQuery, DataSource, SourceProfile, SourceResult
from .mock import MockSource
from .official import NbsOfficialSource, OfficialPolicySource, SmmOfficialSource
from .python_libs import AkshareSource, EfinanceSource, TushareSource
from .rest import ExperimentalVendorSource, ItickSource, OpenBBSource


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
        return sorted(selected, key=lambda item: (-item.profile.routing_score, item.profile.source_id))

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
        result = source.fetch(query)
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
    registry.register(
        MockSource(fixture_path, enabled=cfg["mock"].enabled or fixture_path is not None),
        cfg["mock"].requests_per_minute,
    )
    registry.register(
        TushareSource(cfg["tushare"].enabled, cfg["tushare"].token),
        cfg["tushare"].requests_per_minute,
    )
    registry.register(
        AkshareSource(cfg["akshare"].enabled, cfg["akshare"].allow_scraping),
        cfg["akshare"].requests_per_minute,
    )
    registry.register(
        EfinanceSource(cfg["efinance"].enabled, cfg["efinance"].allow_scraping),
        cfg["efinance"].requests_per_minute,
    )
    registry.register(
        OpenBBSource(
            enabled=cfg["openbb"].enabled,
            base_url=cfg["openbb"].base_url,
            market_path=cfg["openbb"].market_path,
            token=cfg["openbb"].token,
            timeout_seconds=cfg["openbb"].timeout_seconds,
        ),
        cfg["openbb"].requests_per_minute,
    )
    registry.register(
        ItickSource(
            enabled=cfg["itick"].enabled,
            base_url=cfg["itick"].base_url,
            market_path=cfg["itick"].market_path,
            token=cfg["itick"].token,
            timeout_seconds=cfg["itick"].timeout_seconds,
        ),
        cfg["itick"].requests_per_minute,
    )
    registry.register(
        NbsOfficialSource(
            enabled=cfg["nbs"].enabled,
            base_url=cfg["nbs"].base_url,
            api_path=cfg["nbs"].market_path,
            timeout_seconds=cfg["nbs"].timeout_seconds,
        ),
        cfg["nbs"].requests_per_minute,
    )
    registry.register(
        SmmOfficialSource(
            enabled=cfg["smm"].enabled,
            base_url=cfg["smm"].base_url,
            api_path=cfg["smm"].market_path,
            token=cfg["smm"].token,
            timeout_seconds=cfg["smm"].timeout_seconds,
        ),
        cfg["smm"].requests_per_minute,
    )
    registry.register(
        OfficialPolicySource(
            enabled=cfg["policy_crawler"].enabled,
            approved=cfg["policy_crawler"].allow_scraping,
            allowed_hosts=cfg["policy_crawler"].allowed_hosts,
            timeout_seconds=cfg["policy_crawler"].timeout_seconds,
        ),
        cfg["policy_crawler"].requests_per_minute,
    )
    for source_id, display_name in (("xtick", "XTick"), ("quantdash", "QuantDash")):
        source_cfg = cfg[source_id]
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
