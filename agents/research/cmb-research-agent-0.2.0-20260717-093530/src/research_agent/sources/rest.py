from __future__ import annotations

import hashlib
from typing import Any

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso
from research_agent.tools import ApiClient, ApiClientConfig
from research_agent.tools.api_client import ApiClientError

from .base import DataQuery, DataSource, SourceProfile, SourceResult


class ConfiguredRestSource(DataSource):
    def __init__(
        self,
        profile: SourceProfile,
        *,
        enabled: bool,
        base_url: str | None,
        market_path: str | None,
        token: str | None,
        timeout_seconds: float = 15.0,
        token_header: str = "Authorization",
        token_prefix: str = "Bearer ",
    ) -> None:
        self.profile = profile
        self.enabled = enabled
        self.base_url = base_url.rstrip("/") if base_url else None
        self.market_path = market_path
        self.token = token
        self.timeout_seconds = timeout_seconds
        self.token_header = token_header
        self.token_prefix = token_prefix
        default_headers = (
            {self.token_header: f"{self.token_prefix}{self.token}"} if self.token else {}
        )
        self.client = None
        self.config_error: str | None = None
        if self.base_url:
            try:
                self.client = ApiClient(
                    ApiClientConfig(
                        base_url=self.base_url,
                        timeout_seconds=timeout_seconds,
                        default_headers=default_headers,
                        require_https=profile.experimental or self.base_url.startswith("https://"),
                    )
                )
            except ValueError as exc:
                self.config_error = str(exc)

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        if self.profile.experimental:
            if not self.base_url or not self.base_url.lower().startswith("https://"):
                return Availability.POLICY_BLOCKED
        if not self.client or not self.market_path:
            return Availability.DEGRADED
        if self.profile.requires_account and not self.token:
            return Availability.UNAUTHORIZED
        return Availability.AVAILABLE

    def fetch(self, query: DataQuery) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult(self.profile.source_id, health, error=f"health={health.value}")
        if "market" not in query.groups:
            return SourceResult(
                self.profile.source_id, Availability.DEGRADED, error="unsupported group"
            )
        if not query.symbol or not query.market:
            return SourceResult(
                self.profile.source_id,
                Availability.DEGRADED,
                error="symbol and market are required",
            )
        params = self._market_params(query)
        try:
            response = self.client.get_json(self.market_path or "", params=params)  # type: ignore[union-attr]
            payload = response.data
        except ApiClientError as exc:
            status = {
                401: Availability.UNAUTHORIZED,
                403: Availability.POLICY_BLOCKED,
                429: Availability.RATE_LIMITED,
            }.get(exc.status_code, Availability.TEMPORARILY_UNAVAILABLE)
            return SourceResult(self.profile.source_id, status, error=str(exc))
        digest = hashlib.sha256(repr(payload).encode()).hexdigest()
        evidence = Evidence(
            evidence_id=f"ev_{self.profile.source_id}_{digest[:16]}",
            source_id=self.profile.source_id,
            source_name=self.profile.display_name,
            source_grade=self.profile.grade,
            source_family=self.profile.source_id,
            title=f"{self.profile.display_name} 市场数据 {query.market}:{query.symbol}",
            url=response.url,
            published_at=query.task.as_of_date,
            retrieved_at=utc_now_iso(),
            excerpt="正式 REST API 返回的结构化市场数据",
            metadata={"group": "market", "payload": payload},
            document_hash=digest,
        )
        return SourceResult(
            source_id=self.profile.source_id,
            status=Availability.AVAILABLE,
            evidence=[evidence],
            structured={"market": payload},
        )

    def _market_params(self, query: DataQuery) -> dict[str, Any]:
        return {"region": query.market, "code": query.symbol}


class ItickSource(ConfiguredRestSource):
    def __init__(self, **kwargs: Any) -> None:
        profile = SourceProfile(
            source_id="itick",
            display_name="iTick",
            groups=frozenset({"market"}),
            grade=SourceGrade.B,
            professionalism=78,
            stability=82,
            completeness=80,
            requires_account=True,
            scraping_based=False,
            supports_realtime=True,
            terms_note="正式REST/WebSocket；Token、套餐和再分发权限以合同为准",
        )
        super().__init__(
            profile,
            token_header="token",
            token_prefix="",
            **kwargs,
        )

    def _market_params(self, query: DataQuery) -> dict[str, Any]:
        market = (query.market or "").upper()
        if market in {"SH", "SZ", "BJ"}:
            return {"region": "CN", "exchange": market, "code": query.symbol}
        return {"region": market, "code": query.symbol}


class OpenBBSource(ConfiguredRestSource):
    def __init__(self, **kwargs: Any) -> None:
        profile = SourceProfile(
            source_id="openbb",
            display_name="OpenBB",
            groups=frozenset({"market", "financial", "macro"}),
            grade=SourceGrade.B,
            professionalism=72,
            stability=75,
            completeness=88,
            requires_account=False,
            scraping_based=False,
            terms_note="聚合平台；最终质量、授权和字段取决于实际provider",
        )
        super().__init__(profile, **kwargs)


class ExperimentalVendorSource(ConfiguredRestSource):
    pass
