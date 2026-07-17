from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.parse
from collections import defaultdict
from dataclasses import replace
from datetime import date
from typing import Any, Iterable

from .qwen import QwenGateway
from .schemas import Evidence, ResearchTask, SourceGrade


SYNONYMS = {
    "舆情": ("新闻", "负面", "争议", "风险事件", "监管处罚"),
    "风险": ("处罚", "诉讼", "违约", "事故", "投诉", "经营异常"),
    "研报": ("研究报告", "深度报告", "行业报告", "公司报告", "首次覆盖"),
    "业绩": ("营收", "利润", "盈利", "财报", "业绩预告"),
    "供应链": ("产业链", "上下游", "供应商", "客户", "产能"),
    "专利": ("知识产权", "发明专利", "专利授权", "技术路线"),
}

OFFICIAL_DOMAINS = {
    "gov.cn", "sse.com.cn", "szse.cn", "bse.cn", "cninfo.com.cn",
    "pbc.gov.cn", "nfra.gov.cn", "csrc.gov.cn", "cnipa.gov.cn",
}
PROFESSIONAL_DOMAINS = {
    "xinhuanet.com", "xinhua.org", "people.com.cn", "cs.com.cn",
    "stcn.com", "cnstock.com", "yicai.com", "caixin.com",
}
FINANCE_DOMAINS = {
    "eastmoney.com", "dfcfw.com", "10jqka.com.cn", "sina.com.cn",
    "jrj.com.cn", "hexun.com",
}
COMMUNITY_DOMAINS = {"xueqiu.com", "weibo.com", "zhihu.com"}
TRACKING_KEYS = {"spm", "from", "source", "utm_source", "utm_medium", "utm_campaign"}


def _host(url: str | None) -> str:
    try:
        return (urllib.parse.urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _domain_matches(host: str, domains: set[str]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def canonical_url(url: str | None) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    clean_query = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if key.lower() not in TRACKING_KEYS and not key.lower().startswith("utm_")
    ]
    path = re.sub(r"/{2,}", "/", parsed.path).rstrip("/") or "/"
    return urllib.parse.urlunparse(
        parsed._replace(scheme=parsed.scheme.lower(), netloc=parsed.netloc.lower(), path=path,
                       query=urllib.parse.urlencode(clean_query), fragment="")
    )


def _publication_ordinal(value: str | None) -> int:
    try:
        return date.fromisoformat((value or "")[:10]).toordinal()
    except ValueError:
        return 0


def _terms(text: str) -> set[str]:
    lowered = re.sub(r"\s+", "", text.lower())
    latin = set(re.findall(r"[a-z0-9]{2,}", lowered))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    grams = {chinese[i:i + 2] for i in range(max(0, len(chinese) - 1))}
    return latin | grams


class QueryPlanner:
    """Deterministic expansion plus optional Qwen query rewrite/HyDE."""

    def plan(self, task: ResearchTask, qwen: QwenGateway | None = None) -> list[dict[str, str]]:
        questions = list(task.research_questions)
        aliases = task.source_parameters.get("retrieval", {}).get("aliases", [])
        names = [task.subject, *[str(item) for item in aliases if str(item).strip()]]
        plans: list[dict[str, str]] = []
        for name in names[:4]:
            for question in questions:
                plans.append({"strategy": "exact", "query": f'"{name}" {question}'})
                expanded = question
                for key, values in SYNONYMS.items():
                    if key in question:
                        expanded += " " + " ".join(values)
                plans.append({"strategy": "synonym", "query": f'"{name}" {expanded}'})
            plans.extend(self._vertical_queries(name))
        plans.extend(self._step_back_queries(task.subject, questions))

        retrieval = task.source_parameters.get("retrieval", {})
        if qwen and qwen.enabled and retrieval.get("enable_hyde", True):
            plans.extend(self._llm_plan(task, qwen))
        max_queries = int(retrieval.get("max_queries", 24))
        return self._dedupe(plans)[:max(1, min(max_queries, 60))]

    @staticmethod
    def _vertical_queries(name: str) -> list[dict[str, str]]:
        return [
            {"strategy": "community", "query": f'site:xueqiu.com "{name}" 风险 OR 业绩 OR 争议'},
            {"strategy": "broker_report", "query": f'"{name}" 研报 OR 深度报告 filetype:pdf'},
            {"strategy": "broker_report", "query": f'site:pdf.dfcfw.com "{name}" 研报'},
            {"strategy": "disclosure", "query": f'site:cninfo.com.cn "{name}" 公告 OR 年报'},
            {"strategy": "news", "query": f'"{name}" 新闻 处罚 诉讼 事故 违约'},
        ]

    @staticmethod
    def _step_back_queries(subject: str, questions: list[str]) -> list[dict[str, str]]:
        joined = " ".join(questions)
        dimensions = ["行业趋势 竞争格局", "监管政策 风险", "产业链 上下游"]
        if "专利" in joined or "技术" in joined:
            dimensions.append("技术路线 专利 论文")
        return [
            {"strategy": "step_back", "query": f'"{subject}" {dimension}'}
            for dimension in dimensions
        ]

    @staticmethod
    def _llm_plan(task: ResearchTask, qwen: QwenGateway) -> list[dict[str, str]]:
        prompt = (
            "你是检索规划器。为以下企业研究生成查询改写和HyDE检索提示。"
            "只输出JSON对象，格式为{\"queries\":[字符串],\"hypothetical_document\":字符串}。"
            "查询必须包含主体名，覆盖负面舆情、正式公告、券商研报和反向证据；不得编造事实。\n"
            f"主体：{task.subject}\n问题：{list(task.research_questions)}"
        )
        try:
            result = qwen.synthesize(prompt, reasoning_effort="low")
            text = result.text.strip()
            if text.startswith("```"):
                text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
            payload = json.loads(text)
        except (RuntimeError, json.JSONDecodeError, TypeError):
            return []
        output = [
            {"strategy": "query_rewrite", "query": str(value)}
            for value in payload.get("queries", [])[:8]
            if task.subject in str(value)
        ]
        hypothetical = str(payload.get("hypothetical_document", "")).strip()
        if hypothetical:
            keywords = " ".join(sorted(_terms(hypothetical))[:18])
            output.append({"strategy": "hyde", "query": f'"{task.subject}" {keywords}'})
        return output

    @staticmethod
    def _dedupe(plans: Iterable[dict[str, str]]) -> list[dict[str, str]]:
        seen: set[str] = set()
        output: list[dict[str, str]] = []
        for plan in plans:
            normalized = " ".join(plan["query"].split()).lower()
            if normalized and normalized not in seen:
                seen.add(normalized)
                output.append({**plan, "query": " ".join(plan["query"].split())})
        return output


class RetrievalCleaner:
    """Deduplicates and scores discovery evidence before downstream use."""

    def __init__(self, minimum_score: float = 50.0) -> None:
        self.minimum_score = minimum_score

    def clean(
        self, task: ResearchTask, evidence: list[Evidence]
    ) -> tuple[list[Evidence], dict[str, Any]]:
        ordinary = [item for item in evidence if not item.metadata.get("retrieval_candidate")]
        candidates = [item for item in evidence if item.metadata.get("retrieval_candidate")]
        unique, duplicate_rejections = self._deduplicate(candidates)
        clusters = self._corroboration_clusters(task, unique)
        kept: list[Evidence] = []
        rejected = list(duplicate_rejections)
        score_rows: list[dict[str, Any]] = []
        for item in unique:
            scored, reasons = self._score(task, item, clusters)
            score_rows.append({"evidence_id": item.evidence_id, **scored, "reasons": reasons})
            hard_reject = any(reason.startswith("reject:") for reason in reasons)
            if hard_reject or scored["overall"] < self.minimum_score:
                rejected.append({
                    "evidence_id": item.evidence_id,
                    "url": item.url,
                    "reason": reasons or ["below_minimum_score"],
                    "score": scored["overall"],
                })
                continue
            metadata = dict(item.metadata)
            metadata.update({"retrieval_scores": scored, "cleaning_reasons": reasons})
            metadata["requires_cross_verification"] = (
                scored["consistency"] < 65 or scored["authority"] < 60
            )
            kept.append(replace(item, url=canonical_url(item.url), metadata=metadata))
        kept.sort(
            key=lambda item: (-float(item.metadata["retrieval_scores"]["overall"]), item.evidence_id)
        )
        report = {
            "pipeline_version": "retrieval-v1",
            "weights": {"consistency": 0.20, "timeliness": 0.20,
                        "authority": 0.30, "relevance": 0.30},
            "minimum_score": self.minimum_score,
            "candidate_count": len(candidates),
            "kept_count": len(kept),
            "rejected_count": len(rejected),
            "scores": score_rows,
            "rejected": rejected,
            "limitations": [
                "搜索摘要属于发现材料，不等同于已核验全文",
                "社区内容必须由公告、监管、主流媒体或其他独立来源交叉验证",
                "一致性评分是跨来源文本信号，不是事实真实性证明",
            ],
        }
        return ordinary + kept, report

    @staticmethod
    def _deduplicate(items: list[Evidence]) -> tuple[list[Evidence], list[dict[str, Any]]]:
        selected: dict[str, Evidence] = {}
        rejected: list[dict[str, Any]] = []
        for item in items:
            key = canonical_url(item.url) or hashlib.sha256(
                (item.title + item.excerpt).encode("utf-8")
            ).hexdigest()
            previous = selected.get(key)
            if previous is None:
                selected[key] = item
                continue
            old_rank = int(previous.metadata.get("search_rank", 999))
            new_rank = int(item.metadata.get("search_rank", 999))
            if (new_rank, -_publication_ordinal(item.published_at)) < (
                old_rank, -_publication_ordinal(previous.published_at)
            ):
                selected[key] = item
                duplicate = previous
            else:
                duplicate = item
            rejected.append({"evidence_id": duplicate.evidence_id, "url": duplicate.url,
                             "reason": ["duplicate"]})
        return list(selected.values()), rejected

    @staticmethod
    def _corroboration_clusters(
        task: ResearchTask, items: list[Evidence]
    ) -> dict[str, set[str]]:
        clusters: dict[str, set[str]] = defaultdict(set)
        subject_terms = _terms(task.subject)
        tokens_by_id = {
            item.evidence_id: _terms(item.title + " " + item.excerpt) - subject_terms
            for item in items
        }
        for index, left in enumerate(items):
            left_tokens = tokens_by_id[left.evidence_id]
            for right in items[index + 1:]:
                right_tokens = tokens_by_id[right.evidence_id]
                overlap = left_tokens & right_tokens
                union = left_tokens | right_tokens
                similarity = len(overlap) / max(1, len(union))
                if len(overlap) < 3 or similarity < 0.20:
                    continue
                left_host, right_host = _host(left.url), _host(right.url)
                if left_host and right_host and left_host != right_host:
                    clusters[left.evidence_id].add(right_host)
                    clusters[right.evidence_id].add(left_host)
        return clusters

    def _score(
        self, task: ResearchTask, item: Evidence, clusters: dict[str, set[str]]
    ) -> tuple[dict[str, float], list[str]]:
        reasons: list[str] = []
        host = _host(item.url)
        if not host or not (item.url or "").startswith("https://"):
            reasons.append("reject:invalid_or_non_https_url")
        authority = self._authority(host)
        query_text = task.subject + " " + " ".join(task.research_questions)
        wanted = _terms(query_text)
        present = _terms(item.title + " " + item.excerpt)
        overlap = len(wanted & present) / max(1, min(len(wanted), 30))
        relevance = min(100.0, overlap * 180 + (35 if task.subject in item.title else 0))
        if relevance < 25:
            reasons.append("reject:low_relevance")

        timeliness = 45.0
        if item.published_at:
            try:
                age = (date.fromisoformat(task.as_of_date) - date.fromisoformat(
                    item.published_at[:10]
                )).days
                if age < 0:
                    reasons.append("reject:future_publication_date")
                    timeliness = 0.0
                else:
                    half_life = 180 if item.metadata.get("candidate_type") == "news" else 730
                    timeliness = max(15.0, 100.0 * math.exp(-math.log(2) * age / half_life))
                    max_age = int(task.source_parameters.get("retrieval", {}).get(
                        "max_age_days", 1095
                    ))
                    if age > max_age and not item.metadata.get("historical_context"):
                        reasons.append("reject:stale")
            except ValueError:
                reasons.append("invalid_publication_date")

        corroborating_hosts = set(clusters.get(item.evidence_id, set()))
        consistency = min(95.0, 50.0 + 12.0 * len(corroborating_hosts))
        if _domain_matches(host, COMMUNITY_DOMAINS):
            reasons.append("community_source_requires_cross_verification")
        if not item.published_at:
            reasons.append("publication_date_missing")
        overall = 0.20 * consistency + 0.20 * timeliness + 0.30 * authority + 0.30 * relevance
        return ({
            "consistency": round(consistency, 2),
            "timeliness": round(timeliness, 2),
            "authority": round(authority, 2),
            "relevance": round(relevance, 2),
            "overall": round(overall, 2),
        }, reasons)

    @staticmethod
    def _authority(host: str) -> float:
        if _domain_matches(host, OFFICIAL_DOMAINS) or host.endswith(".gov.cn"):
            return 98.0
        if _domain_matches(host, PROFESSIONAL_DOMAINS):
            return 88.0
        if _domain_matches(host, FINANCE_DOMAINS):
            return 70.0
        if _domain_matches(host, COMMUNITY_DOMAINS):
            return 42.0
        return 55.0
