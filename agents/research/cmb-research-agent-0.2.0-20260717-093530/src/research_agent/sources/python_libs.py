from __future__ import annotations

import hashlib
import importlib
from typing import Any, Callable

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso

from .base import DataQuery, DataSource, SourceProfile, SourceResult


def _rows_from_frame(frame: Any, limit: int) -> list[dict[str, Any]]:
    if hasattr(frame, "head") and hasattr(frame, "to_dict"):
        return frame.head(limit).to_dict(orient="records")
    if isinstance(frame, list):
        return frame[:limit]
    if isinstance(frame, dict):
        return [frame]
    return [{"value": str(frame)}]


class LazyPythonSource(DataSource):
    module_name: str

    def __init__(self, enabled: bool, allow_scraping: bool = False) -> None:
        self.enabled = enabled
        self.allow_scraping = allow_scraping

    def health(self) -> Availability:
        if not self.enabled:
            return Availability.DISABLED
        if self.profile.scraping_based and not self.allow_scraping:
            return Availability.POLICY_BLOCKED
        if importlib.util.find_spec(self.module_name) is None:
            return Availability.TEMPORARILY_UNAVAILABLE
        return Availability.AVAILABLE

    def _call(
        self,
        query: DataQuery,
        title: str,
        call: Callable[[], Any],
        group: str,
    ) -> SourceResult:
        health = self.health()
        if health is not Availability.AVAILABLE:
            return SourceResult(self.profile.source_id, health, error=f"health={health.value}")
        try:
            rows = _rows_from_frame(call(), query.limit)
        except Exception as exc:  # third-party SDK exceptions are not stable
            return SourceResult(
                self.profile.source_id,
                Availability.TEMPORARILY_UNAVAILABLE,
                error=f"{type(exc).__name__}: {exc}",
            )
        digest = hashlib.sha256(repr(rows).encode()).hexdigest()
        evidence = [
            Evidence(
                evidence_id=f"ev_{self.profile.source_id}_{digest[:16]}",
                source_id=self.profile.source_id,
                source_name=self.profile.display_name,
                source_grade=self.profile.grade,
                source_family=self.profile.source_id,
                title=title,
                url=None,
                published_at=query.end_date or query.task.as_of_date,
                retrieved_at=utc_now_iso(),
                excerpt=f"返回 {len(rows)} 条结构化记录",
                metadata={"group": group, "rows": rows, "sdk": self.module_name},
                document_hash=digest,
            )
        ]
        return SourceResult(
            source_id=self.profile.source_id,
            status=Availability.AVAILABLE,
            evidence=evidence,
            structured={group: {"rows": rows}},
        )


class AkshareSource(LazyPythonSource):
    module_name = "akshare"
    profile = SourceProfile(
        source_id="akshare",
        display_name="AKShare",
        groups=frozenset({"market", "financial", "macro"}),
        grade=SourceGrade.C,
        professionalism=55,
        stability=45,
        completeness=75,
        requires_account=False,
        scraping_based=True,
        supports_realtime=True,
        terms_note="研究用途；底层公开网页变化可能导致接口失效",
    )

    def fetch(self, query: DataQuery) -> SourceResult:
        if not query.symbol:
            return SourceResult("akshare", Availability.DEGRADED, error="symbol is required")
        import akshare as ak  # type: ignore

        if "market" in query.groups:
            return self._call(
                query,
                f"AKShare A股历史行情 {query.symbol}",
                lambda: ak.stock_zh_a_hist(
                    symbol=query.symbol,
                    period="daily",
                    start_date=(query.start_date or query.task.as_of_date).replace("-", ""),
                    end_date=(query.end_date or query.task.as_of_date).replace("-", ""),
                    adjust="",
                ),
                "market",
            )
        return SourceResult("akshare", Availability.DEGRADED, error="unsupported group")


class EfinanceSource(LazyPythonSource):
    module_name = "efinance"
    profile = SourceProfile(
        source_id="efinance",
        display_name="efinance",
        groups=frozenset({"market"}),
        grade=SourceGrade.D,
        professionalism=35,
        stability=25,
        completeness=45,
        requires_account=False,
        scraping_based=True,
        experimental=True,
        supports_realtime=True,
        terms_note="依赖网页接口且无正式SLA，默认禁用",
    )

    def fetch(self, query: DataQuery) -> SourceResult:
        if not query.symbol:
            return SourceResult("efinance", Availability.DEGRADED, error="symbol is required")
        import efinance as ef  # type: ignore

        return self._call(
            query,
            f"efinance 历史行情 {query.symbol}",
            lambda: ef.stock.get_quote_history(
                query.symbol,
                beg=(query.start_date or query.task.as_of_date).replace("-", ""),
                end=(query.end_date or query.task.as_of_date).replace("-", ""),
            ),
            "market",
        )


class TushareSource(LazyPythonSource):
    module_name = "tushare"
    profile = SourceProfile(
        source_id="tushare",
        display_name="Tushare Pro",
        groups=frozenset({"market", "financial", "business_registry"}),
        grade=SourceGrade.B,
        professionalism=78,
        stability=80,
        completeness=82,
        requires_account=True,
        scraping_based=False,
        supports_realtime=False,
        terms_note="正式Token与积分门槛，以账号实际权限为准",
    )

    def __init__(self, enabled: bool, token: str | None) -> None:
        super().__init__(enabled=enabled, allow_scraping=False)
        self.token = token

    def health(self) -> Availability:
        if self.enabled and not self.token:
            return Availability.UNAUTHORIZED
        return super().health()

    def fetch(self, query: DataQuery) -> SourceResult:
        if not query.symbol:
            return SourceResult("tushare", Availability.DEGRADED, error="symbol is required")
        import tushare as ts  # type: ignore

        pro = ts.pro_api(self.token)
        ts_code = query.symbol if "." in query.symbol else query.symbol
        return self._call(
            query,
            f"Tushare Pro 日线 {ts_code}",
            lambda: pro.daily(
                ts_code=ts_code,
                start_date=(query.start_date or query.task.as_of_date).replace("-", ""),
                end_date=(query.end_date or query.task.as_of_date).replace("-", ""),
            ),
            "market",
        )
