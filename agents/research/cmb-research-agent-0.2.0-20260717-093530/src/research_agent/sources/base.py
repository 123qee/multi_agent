from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from research_agent.schemas import Availability, Evidence, ResearchTask, SourceGrade


@dataclass(frozen=True)
class SourceProfile:
    source_id: str
    display_name: str
    groups: frozenset[str]
    grade: SourceGrade
    professionalism: int
    stability: int
    completeness: int
    requires_account: bool
    scraping_based: bool
    experimental: bool = False
    supports_realtime: bool = False
    terms_note: str = ""
    # 0=赛题本地/data  1=内网  2=外网；检索严格按此顺序
    network_tier: int = 2

    @property
    def routing_score(self) -> float:
        return (
            self.professionalism * 0.45
            + self.stability * 0.35
            + self.completeness * 0.20
            - (15 if self.scraping_based else 0)
            - (20 if self.experimental else 0)
            # 同档内再微调；跨档顺序由 network_tier 决定
            - (self.network_tier * 0.01)
        )


@dataclass(frozen=True)
class DataQuery:
    task: ResearchTask
    groups: frozenset[str]
    symbol: str | None = None
    market: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    fields: tuple[str, ...] = ()
    limit: int = 100
    search_queries: tuple[dict[str, str], ...] = ()
    deadline_monotonic: float | None = None


@dataclass
class SourceResult:
    source_id: str
    status: Availability
    evidence: list[Evidence] = field(default_factory=list)
    structured: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    from_cache: bool = False


class DataSource(ABC):
    profile: SourceProfile

    @abstractmethod
    def health(self) -> Availability:
        raise NotImplementedError

    @abstractmethod
    def fetch(self, query: DataQuery) -> SourceResult:
        raise NotImplementedError

