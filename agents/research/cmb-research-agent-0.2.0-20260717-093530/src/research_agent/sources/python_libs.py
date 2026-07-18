from __future__ import annotations

import hashlib
import importlib
import math
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

from research_agent.schemas import Availability, Evidence, SourceGrade, utc_now_iso

from .base import DataQuery, DataSource, SourceProfile, SourceResult


def _json_safe(value: Any) -> Any:
    """Normalize third-party dataframe values before they enter the public schema."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    scalar = getattr(value, "item", None)
    if callable(scalar):
        try:
            return _json_safe(scalar())
        except (TypeError, ValueError, OverflowError):
            pass
    try:
        if value != value:  # NaN/NaT without importing pandas at module import time
            return None
    except (TypeError, ValueError):
        pass
    return str(value)


def _rows_from_frame(frame: Any, limit: int) -> list[dict[str, Any]]:
    if hasattr(frame, "head") and hasattr(frame, "to_dict"):
        rows = frame.head(limit).to_dict(orient="records")
        return _json_safe(rows)
    if isinstance(frame, list):
        return _json_safe(frame[:limit])
    if isinstance(frame, dict):
        return [_json_safe(frame)]
    return [{"value": _json_safe(frame)}]


def _row_date(row: dict[str, Any]) -> date | None:
    for key in ("report_date", "公告时间", "日期", "发布时间", "date", "publish_time"):
        text = str(row.get(key) or "").strip()[:10]
        if not text:
            continue
        try:
            return date.fromisoformat(text)
        except ValueError:
            continue
    return None


def _recent_result(
    result: SourceResult,
    *,
    group: str,
    as_of_date: str,
    max_age_days: int,
) -> SourceResult:
    payload = result.structured.get(group) if result.structured else None
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return result
    end = date.fromisoformat(as_of_date)
    cutoff = end - timedelta(days=max_age_days)
    filtered = [
        row
        for row in rows
        if isinstance(row, dict)
        and (_row_date(row) is None or cutoff <= _row_date(row) <= end)
    ]
    if not filtered:
        return SourceResult(
            result.source_id,
            Availability.DEGRADED,
            error=f"{group}: no rows within {max_age_days}-day window",
        )
    payload["rows"] = filtered
    for item in result.evidence:
        if item.metadata.get("group") == group:
            item.metadata["rows"] = filtered
            item.metadata["time_window_days"] = max_age_days
            item.metadata["as_of_date"] = as_of_date
    return result


def _company_relevant_news_result(
    result: SourceResult,
    *,
    subject: str,
) -> SourceResult:
    """Remove market roundups that only mention the company in a long ticker list."""
    payload = result.structured.get("news_sentiment") if result.structured else None
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not subject.strip():
        return result
    name = subject.strip()
    filtered: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("新闻标题") or row.get("title") or "")
        body = str(
            row.get("新闻内容")
            or row.get("content")
            or row.get("description")
            or ""
        )
        if name in title or (name in body and body.count(name) >= 2):
            filtered.append(row)
    if not filtered:
        return SourceResult(
            result.source_id,
            Availability.DEGRADED,
            error="news_sentiment: no company-relevant rows after roundup filtering",
        )
    payload["rows"] = filtered
    for item in result.evidence:
        if item.metadata.get("group") == "news_sentiment":
            item.metadata["rows"] = filtered
            item.metadata["relevance_filter"] = "company_name_in_title_or_repeated_in_body"
    return result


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
        groups=frozenset(
            {
                "business_registry",
                "financial",
                "market",
                "macro",
                "broker_report",
                "news_sentiment",
            }
        ),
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
        import akshare as ak  # type: ignore
        if not query.symbol:
            retrieval = query.task.source_parameters.get("retrieval", {})
            leader_symbols = retrieval.get("chain_leader_symbols", {})
            if not isinstance(leader_symbols, dict) or not leader_symbols:
                return SourceResult("akshare", Availability.DEGRADED, error="symbol is required")
            evidence: list[Evidence] = []
            rows_by_leader: list[dict[str, Any]] = []
            errors: list[str] = []
            for leader, symbol in list(leader_symbols.items())[:12]:
                result = self._call(
                    query,
                    f"AKShare 产业链龙头年报公告 {leader} {symbol}",
                    lambda stock_code=str(symbol): ak.stock_zh_a_disclosure_report_cninfo(
                        symbol=stock_code,
                        market="沪深京",
                        category="年报",
                        start_date=(query.start_date or query.task.as_of_date).replace("-", ""),
                        end_date=(query.end_date or query.task.as_of_date).replace("-", ""),
                    ),
                    "financial",
                )
                result = _recent_result(
                    result,
                    group="financial",
                    as_of_date=query.task.as_of_date,
                    max_age_days=730,
                )
                evidence.extend(result.evidence)
                payload = result.structured.get("financial") if result.structured else None
                if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
                    rows_by_leader.append(
                        {"leader": str(leader), "symbol": str(symbol), "rows": payload["rows"]}
                    )
                if result.error:
                    errors.append(f"{leader}: {result.error}")
            return SourceResult(
                "akshare",
                Availability.AVAILABLE if evidence else Availability.TEMPORARILY_UNAVAILABLE,
                evidence=evidence,
                structured={"financial": {"leaders": rows_by_leader}} if rows_by_leader else {},
                error="; ".join(errors) if errors else None,
            )
        calls: list[tuple[str, Callable[[], Any], str]] = []
        if "business_registry" in query.groups:
            calls.extend(
                [
                    (
                        f"AKShare 个股基本信息 {query.symbol}",
                        lambda: ak.stock_individual_info_em(symbol=query.symbol),
                        "business_registry",
                    ),
                    (
                        f"AKShare 主营业务 {query.symbol}",
                        lambda: ak.stock_zyjs_ths(symbol=query.symbol),
                        "business_registry",
                    ),
                ]
            )
        if "financial" in query.groups:
            calls.extend(
                [(
                    f"AKShare 财务指标 {query.symbol}",
                    lambda: ak.stock_financial_abstract_new_ths(
                        symbol=query.symbol, indicator="按报告期"
                    ),
                    "financial",
                ),
                (
                    f"AKShare 年报公告 {query.symbol}",
                    lambda: ak.stock_zh_a_disclosure_report_cninfo(
                        symbol=query.symbol,
                        market="沪深京",
                        category="年报",
                        start_date=(query.start_date or query.task.as_of_date).replace("-", ""),
                        end_date=(query.end_date or query.task.as_of_date).replace("-", ""),
                    ),
                    "financial",
                )]
            )
        if "market" in query.groups:
            calls.append(
                (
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
            )
        if "broker_report" in query.groups:
            calls.append(
                (
                    f"AKShare 个股研报目录 {query.symbol}",
                    lambda: ak.stock_research_report_em(symbol=query.symbol),
                    "broker_report",
                )
            )
        if "news_sentiment" in query.task.allowed_source_groups:
            calls.append(
                (
                    f"AKShare 个股新闻 {query.symbol}",
                    lambda: ak.stock_news_em(symbol=query.symbol),
                    "news_sentiment",
                )
            )
        if not calls:
            return SourceResult("akshare", Availability.DEGRADED, error="unsupported group")

        evidence: list[Evidence] = []
        structured: dict[str, Any] = {}
        errors: list[str] = []
        for title, call, group in calls:
            result = self._call(query, title, call, group)
            if group == "news_sentiment":
                result = _recent_result(
                    result,
                    group=group,
                    as_of_date=query.task.as_of_date,
                    max_age_days=365,
                )
                result = _company_relevant_news_result(
                    result,
                    subject=query.task.subject,
                )
            elif group in {"financial", "broker_report"}:
                result = _recent_result(
                    result,
                    group=group,
                    as_of_date=query.task.as_of_date,
                    max_age_days=730,
                )
            evidence.extend(result.evidence)
            if result.structured:
                existing = structured.get(group)
                payload = result.structured.get(group)
                if existing is None:
                    structured[group] = payload
                else:
                    structured[group] = {"parts": [existing, payload]}
            if result.error:
                errors.append(f"{group}: {result.error}")
        status = Availability.AVAILABLE if evidence else Availability.TEMPORARILY_UNAVAILABLE
        return SourceResult(
            "akshare",
            status,
            evidence=evidence,
            structured=structured,
            error="; ".join(errors) if errors else None,
        )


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
        ts_code = self._ts_code(query.symbol, query.market)

        def load_daily() -> Any:
            frame = None
            for attempt in range(3):
                frame = pro.daily(
                    ts_code=ts_code,
                    start_date=(query.start_date or query.task.as_of_date).replace("-", ""),
                    end_date=(query.end_date or query.task.as_of_date).replace("-", ""),
                )
                if not bool(getattr(frame, "empty", False)):
                    return frame
                if attempt < 2:
                    time.sleep(0.75 * (attempt + 1))
            return frame

        result = self._call(
            query,
            f"Tushare Pro 日线 {ts_code}",
            load_daily,
            "market",
        )
        rows = (result.structured.get("market") or {}).get("rows") if result.structured else None
        if result.status is Availability.AVAILABLE and isinstance(rows, list) and not rows:
            return SourceResult(
                "tushare",
                Availability.DEGRADED,
                error="market: empty response after 3 attempts",
            )
        return result

    @staticmethod
    def _ts_code(symbol: str, market: str | None) -> str:
        if "." in symbol:
            return symbol.upper()
        suffix = (market or "").upper()
        if suffix in {"SH", "SZ", "BJ"}:
            return f"{symbol}.{suffix}"
        return symbol
