from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .config import Settings
from .policy import policy_claims_from_items
from .qwen import QwenGateway
from .retrieval import QueryPlanner, RetrievalCleaner
from .evaluation import MarketingEvaluationCoordinator
from .schemas import (
    Availability,
    FieldValue,
    MissingReason,
    ResearchPackage,
    ResearchTask,
    SourceRun,
    SubjectType,
    TaskStatus,
    utc_now_iso,
)
from .sources import DataQuery, SourceRegistry, build_default_registry
from .storage import SnapshotStore
from .supply_chain import build_supply_chain_outputs
from .verification import claims_from_evidence


COMPANY_GROUPS = frozenset(
    {
        "business_registry",
        "financial",
        "qualification",
        "risk",
        "patent",
        "policy",
        "broker_report",
        "market",
    }
)
INDUSTRY_GROUPS = frozenset({"macro", "policy", "broker_report", "market", "patent"})

SETTLEMENT_FIELDS = (
    "transaction_total_12m",
    "receipt_total_12m",
    "payment_total_12m",
    "average_daily_deposit_12m",
    "receipt_counterparty_count_12m",
    "payment_counterparty_count_12m",
)


class ResearchWorkflow:
    def __init__(
        self,
        settings: Settings | None = None,
        registry: SourceRegistry | None = None,
        fixture_path: Path | None = None,
        store: SnapshotStore | None = None,
        qwen: QwenGateway | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.settings.ensure_directories()
        self.registry = registry or build_default_registry(self.settings, fixture_path)
        self.store = store or SnapshotStore(self.settings.data_dir / "research.db")
        self.qwen = qwen or QwenGateway(self.settings)
        self.query_planner = QueryPlanner()
        self.retrieval_cleaner = RetrievalCleaner(self.settings.retrieval_minimum_score)
        self.evaluation_coordinator = MarketingEvaluationCoordinator()

    def run(self, task: ResearchTask) -> ResearchPackage:
        deadline = time.monotonic() + task.time_budget_seconds
        snapshot_key = self._snapshot_key(task)
        if not task.force_refresh:
            cached = self.store.get(snapshot_key)
            if cached is not None:
                cached["task_id"] = task.task_id
                cached["request_id"] = task.request_id
                cached.setdefault("lineage", {})["cache_hit"] = True
                cached["lineage"]["snapshot_key"] = snapshot_key
                return ResearchPackage.from_dict(cached)

        groups = self._groups_for(task)
        as_of = date.fromisoformat(task.as_of_date)
        query = DataQuery(
            task=task,
            groups=groups,
            symbol=task.symbol,
            market=task.market,
            start_date=(as_of - timedelta(days=365)).isoformat(),
            end_date=task.as_of_date,
            limit=min(task.document_budget, 500),
            deadline_monotonic=deadline,
        )
        all_evidence = []
        structured_by_group: dict[str, list[dict[str, Any]]] = {}
        source_runs: list[SourceRun] = []
        # 按 network_tier 顺序执行：本地 → 内网 → 外网
        selected_sources = self.registry.select(query)
        if any(
            source.profile.source_id in {
                "brave_search",
                "tavily_search",
                "baidu_search",
                "bing_news_rss",
            }
            for source in selected_sources
        ):
            query = replace(
                query,
                search_queries=tuple(self.query_planner.plan(task, self.qwen)),
            )
        short_circuit = os.getenv("RESEARCH_TIER_SHORT_CIRCUIT", "false").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        current_tier: int | None = None
        tier_got_signal = False
        for source in selected_sources:
            if time.monotonic() >= deadline:
                source_runs.append(
                    SourceRun(
                        source_id=source.profile.source_id,
                        status=Availability.TEMPORARILY_UNAVAILABLE,
                        item_count=0,
                        duration_ms=0,
                        error="time budget exhausted before source execution",
                        from_cache=False,
                    )
                )
                continue
            tier = int(getattr(source.profile, "network_tier", 2))
            if current_tier is None:
                current_tier = tier
            if tier != current_tier:
                if short_circuit and tier_got_signal:
                    break
                current_tier = tier
                tier_got_signal = False

            started = time.monotonic()
            result = self.registry.execute(source, query)
            duration_ms = int((time.monotonic() - started) * 1000)
            source_runs.append(
                SourceRun(
                    source_id=source.profile.source_id,
                    status=result.status,
                    item_count=len(result.evidence),
                    duration_ms=duration_ms,
                    error=result.error,
                    from_cache=result.from_cache,
                )
            )
            all_evidence.extend(result.evidence)
            for group, payload in result.structured.items():
                structured_by_group.setdefault(group, []).append(payload)
            if result.evidence or result.structured:
                tier_got_signal = True

        all_evidence, retrieval_report = self.retrieval_cleaner.clean(task, all_evidence)
        retrieval_report["query_plan"] = list(query.search_queries)
        discovery_groups, validated_evidence_groups = self._evidence_groups(all_evidence)
        completed_groups = set(structured_by_group) | validated_evidence_groups

        claims = claims_from_evidence(task.subject, task.as_of_date, all_evidence)
        policy_items = self._policies(structured_by_group)
        claims.extend(
            policy_claims_from_items(
                task.subject,
                task.as_of_date,
                policy_items,
                all_evidence,
            )
        )
        claims.sort(key=lambda claim: (claim.predicate, str(claim.value), claim.claim_id))
        company_profile = self._company_profile(task, structured_by_group, all_evidence)
        settlement_metrics = self._settlement_metrics(task)
        policies = policy_items
        data_gaps = self._data_gaps(groups, completed_groups, settlement_metrics)
        broker_coverage = self._broker_coverage(structured_by_group)
        industry_chain, enterprise_chain, audit_materials = build_supply_chain_outputs(
            task, all_evidence
        )
        information_coverage = self._information_coverage(task, all_evidence)
        retrieval_report["information_coverage"] = information_coverage
        audit_materials["information_coverage"] = information_coverage
        internal_value = task.source_parameters.get("internal_customer_value_score")
        evaluation = self.evaluation_coordinator.run(
            industry_chain,
            enterprise_chain,
            internal_customer_value_score=(
                float(internal_value) if isinstance(internal_value, (int, float)) else None
            ),
        )
        industry_scoring = evaluation["industry_prosperity_agent"]
        enterprise_segmentation = evaluation["enterprise_segmentation_agent"]
        audit_materials["multi_agent_evaluation"] = {
            "orchestration_version": evaluation["orchestration_version"],
            "audit_result": evaluation["audit_agent"],
        }
        status = TaskStatus.COMPLETED if groups <= completed_groups else TaskStatus.PARTIAL
        if not all_evidence and not structured_by_group:
            status = TaskStatus.FAILED
        summary, model_lineage = self._summary(
            task,
            claims,
            data_gaps,
            industry_chain,
            enterprise_chain,
        )
        package = ResearchPackage(
            task_id=task.task_id,
            request_id=task.request_id,
            task_status=status,
            subject_identity={
                "subject_id": task.subject_id,
                "subject": task.subject,
                "subject_type": task.subject_type.value,
                "match_confidence": 1.0 if task.subject_id else 0.7,
            },
            executive_summary=summary,
            company_profile=company_profile,
            settlement_metrics=settlement_metrics,
            industry_policies=policies,
            evidence=all_evidence,
            claims=claims,
            source_runs=source_runs,
            source_coverage=self._source_coverage(
                groups,
                source_runs,
                structured_by_group,
                discovery_groups,
                validated_evidence_groups,
            ),
            broker_report_coverage=broker_coverage,
            conflicts=self._conflicts(claims),
            data_gaps=data_gaps,
            methodology={
                "as_of_date": task.as_of_date,
                "workflow_version": self.settings.workflow_version,
                "prompt_version": self.settings.prompt_version,
                "model_name": self.settings.model_name,
                "model_api_style": self.settings.qwen_api_style,
                "confidence_formula": "0.25A+0.20I+0.20C+0.15T+0.10D+0.10E-P",
                "missing_values_are_not_zero": True,
                "retrieval_cleaning_formula": "0.20C+0.20T+0.30A+0.30R",
            },
            change_summary={"status": "baseline", "changes": []},
            lineage={
                "snapshot_key": snapshot_key,
                "cache_hit": False,
                "source_ids": [run.source_id for run in source_runs],
                "model": model_lineage,
                "created_at": utc_now_iso(),
            },
            industry_chain_assessment=industry_chain,
            enterprise_chain_assessment=enterprise_chain,
            audit_materials=audit_materials,
            retrieval_report=retrieval_report,
            industry_chain_scoring=industry_scoring,
            enterprise_segmentation=enterprise_segmentation,
        )
        self.store.put(snapshot_key, task.task_id, task.subject, package.to_dict())
        return package

    def _snapshot_key(self, task: ResearchTask) -> str:
        stable = {
            "subject_type": task.subject_type.value,
            "subject": task.subject,
            "subject_id": task.subject_id,
            "symbol": task.symbol,
            "market": task.market,
            "questions": sorted(task.research_questions),
            "as_of_date": task.as_of_date,
            "depth": task.depth.value,
            "allowed_source_groups": sorted(task.allowed_source_groups),
            "output_template": task.output_template,
            "settlement_authorization": task.settlement_authorization,
            "source_parameters": task.source_parameters,
            "workflow_version": self.settings.workflow_version,
            "prompt_version": self.settings.prompt_version,
            "model": self.settings.model_name,
            "model_api_style": self.settings.qwen_api_style,
        }
        return SnapshotStore.stable_key(stable)

    @staticmethod
    def _groups_for(task: ResearchTask) -> frozenset[str]:
        return COMPANY_GROUPS if task.subject_type is SubjectType.COMPANY else INDUSTRY_GROUPS

    @staticmethod
    def _company_profile(
        task: ResearchTask,
        structured: dict[str, list[dict[str, Any]]],
        evidence: list[Any],
    ) -> dict[str, FieldValue]:
        if task.subject_type is not SubjectType.COMPANY:
            return {}
        by_field: dict[str, list[Any]] = {}
        for item in evidence:
            if item.field_name:
                by_field.setdefault(item.field_name, []).append(item)
        result: dict[str, FieldValue] = {}
        for group in ("business_registry", "financial", "qualification", "risk", "patent"):
            for payload in structured.get(group, []):
                for name, raw in payload.items():
                    if isinstance(raw, dict) and "value" in raw:
                        value = raw.get("value")
                        unit = raw.get("unit")
                    else:
                        value, unit = raw, None
                    ids = tuple(item.evidence_id for item in by_field.get(name, []))
                    result[name] = FieldValue(
                        name=name,
                        value=value,
                        unit=unit,
                        as_of_date=task.as_of_date,
                        evidence_ids=ids,
                    )
        required = (
            "paid_in_capital",
            "employee_count",
            "registration_duration_months",
            "registered_province",
            "registered_city",
            "industry_section",
            "industry_division",
            "industry_group",
            "industry_class",
            "patent_valid_count",
        )
        for name in required:
            result.setdefault(
                name,
                FieldValue(
                    name=name,
                    as_of_date=task.as_of_date,
                    missing_reason=MissingReason.NOT_DISCLOSED,
                ),
            )
        return result

    def _settlement_metrics(self, task: ResearchTask) -> dict[str, FieldValue]:
        authorized = task.settlement_authorization == self.settings.settlement_required_scope
        reason = MissingReason.SOURCE_UNAVAILABLE if authorized else MissingReason.UNAUTHORIZED
        status = Availability.TEMPORARILY_UNAVAILABLE if authorized else Availability.UNAUTHORIZED
        return {
            name: FieldValue(
                name=name,
                value=None,
                unit="CNY" if "count" not in name else "count",
                as_of_date=task.as_of_date,
                missing_reason=reason,
                permission_status=status,
                calculation_rule_version="settlement-v1",
            )
            for name in SETTLEMENT_FIELDS
        }

    @staticmethod
    def _policies(structured: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
        policies: list[dict[str, Any]] = []
        for payload in structured.get("policy", []):
            if "items" in payload and isinstance(payload["items"], list):
                policies.extend(payload["items"])
            elif payload:
                policies.append(payload)
        return policies

    @staticmethod
    def _broker_coverage(structured: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        reports: list[dict[str, Any]] = []

        def collect(payload: Any) -> None:
            if isinstance(payload, list):
                for item in payload:
                    if isinstance(item, dict):
                        reports.append(item)
                return
            if not isinstance(payload, dict):
                return
            for key in ("items", "rows"):
                if isinstance(payload.get(key), list):
                    collect(payload[key])
            if isinstance(payload.get("parts"), list):
                for part in payload["parts"]:
                    collect(part)

        for payload in structured.get("broker_report", []):
            collect(payload)
        unique: dict[tuple[str, ...], dict[str, Any]] = {}
        for item in reports:
            key = tuple(
                str(item.get(field) or "")
                for field in ("报告PDF链接", "url", "报告名称", "title", "机构", "institution", "日期")
            )
            unique.setdefault(key, item)
        reports = list(unique.values())
        institutions = sorted(
            {
                str(item.get("institution") or item.get("机构") or item.get("证券公司"))
                for item in reports
                if item.get("institution") or item.get("机构") or item.get("证券公司")
            }
        )
        return {
            "report_count": len(reports),
            "institution_count": len(institutions),
            "institutions": institutions,
            "coverage_status": "sufficient" if len(institutions) >= 3 else "insufficient",
        }

    @staticmethod
    def _information_coverage(task: ResearchTask, evidence: list[Any]) -> dict[str, Any]:
        if task.subject_type is SubjectType.COMPANY:
            specifications = {
                "basic_information": (1, "current"),
                "financial_and_annual_metrics": (20, "latest_24_months"),
                "annual_reports": (1, "latest_24_months"),
                "broker_reports": (10, "latest_24_months"),
                "news_sentiment": (20, "latest_12_months"),
                "risk_events": (5, "latest_12_months"),
                "policy_regulation": (3, "latest_24_months_or_effective_basis"),
                "patent_technology": (3, "latest_24_months"),
                "qualification": (1, "current"),
                "chain_position": (5, "latest_24_months"),
                "operating_performance": (5, "latest_24_months"),
                "settlement_term_proxies": (2, "latest_24_months"),
                "counterparty_concentration": (2, "latest_24_months"),
                "bottleneck_exposure": (3, "latest_12_months"),
            }
        else:
            specifications = {
                "industry_articles": (30, "latest_12_months"),
                "upstream_materials": (5, "latest_24_months"),
                "upstream_equipment": (5, "latest_24_months"),
                "midstream_manufacturing": (5, "latest_24_months"),
                "downstream_demand": (5, "latest_24_months"),
                "transmission_efficiency": (5, "latest_24_months"),
                "value_distribution": (5, "latest_24_months"),
                "supply_demand_matching": (5, "latest_24_months"),
                "enterprise_collaboration": (5, "latest_24_months"),
                "chain_break_risk": (5, "latest_12_months"),
                "external_environment": (5, "latest_24_months_or_effective_basis"),
                "leader_annual_reports": (8, "latest_24_months"),
            }
        counters = {
            key: {"discovered_count": 0, "validated_count": 0, "evidence_ids": []}
            for key in specifications
        }

        def add(key: str, item: Any, amount: int, validated: bool) -> None:
            if key not in counters or amount <= 0:
                return
            counters[key]["discovered_count"] += amount
            if validated:
                counters[key]["validated_count"] += amount
            evidence_id = str(getattr(item, "evidence_id", "") or "")
            if evidence_id and evidence_id not in counters[key]["evidence_ids"]:
                counters[key]["evidence_ids"].append(evidence_id)

        for item in evidence:
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            group = str(metadata.get("group") or "")
            strategy = str(metadata.get("query_strategy") or "")
            rows = metadata.get("rows")
            row_count = len(rows) if isinstance(rows, list) else 1
            is_candidate = bool(metadata.get("retrieval_candidate"))
            validated = not is_candidate or bool(metadata.get("fulltext_verified"))
            title = str(getattr(item, "title", "") or "")

            if task.subject_type is SubjectType.COMPANY:
                if group == "business_registry":
                    add("basic_information", item, row_count, validated)
                if group == "financial" and "年报公告" not in title:
                    add("financial_and_annual_metrics", item, row_count, validated)
                if "年报公告" in title or strategy in {"annual_report", "exchange_filing"}:
                    add("annual_reports", item, row_count, validated)
                if group == "broker_report":
                    add("broker_reports", item, row_count, validated)
                if group == "news_sentiment":
                    add("news_sentiment", item, row_count, validated)
                if group == "risk":
                    add("risk_events", item, row_count, validated)
                if group == "policy":
                    add("policy_regulation", item, row_count, validated)
                if group == "patent":
                    add("patent_technology", item, row_count, validated)
                if group == "qualification":
                    add("qualification", item, row_count, validated)
                strategy_map = {
                    "company_chain_position": "chain_position",
                    "company_operating": "operating_performance",
                    "company_settlement_proxy": "settlement_term_proxies",
                    "company_concentration": "counterparty_concentration",
                    "company_bottleneck": "bottleneck_exposure",
                }
                if strategy in strategy_map:
                    add(strategy_map[strategy], item, row_count, validated)
                if group == "financial" and isinstance(rows, list):
                    proxy_rows = [
                        row
                        for row in rows
                        if isinstance(row, dict)
                        and str(row.get("metric_name") or "")
                        in {
                            "receive_accounts_turnover_days",
                            "inventory_turnover_days",
                            "business_cycle",
                        }
                    ]
                    add("settlement_term_proxies", item, len(proxy_rows), validated)
            else:
                if group in {"news_sentiment", "market"} and item.source_id in {
                    "baidu_search",
                    "brave_search",
                    "tavily_search",
                    "bing_news_rss",
                }:
                    add("industry_articles", item, row_count, validated)
                strategy_map = {
                    "chain_stage_material": "upstream_materials",
                    "chain_stage_equipment": "upstream_equipment",
                    "chain_stage_manufacturing": "midstream_manufacturing",
                    "chain_stage_downstream": "downstream_demand",
                    "industry_transmission": "transmission_efficiency",
                    "industry_value_distribution": "value_distribution",
                    "industry_supply_demand": "supply_demand_matching",
                    "industry_collaboration": "enterprise_collaboration",
                    "industry_bottleneck": "chain_break_risk",
                    "industry_external_environment": "external_environment",
                }
                if strategy in strategy_map:
                    add(strategy_map[strategy], item, row_count, validated)
                if "产业链龙头年报公告" in title:
                    add("leader_annual_reports", item, row_count, validated)
                    if "沪硅产业" in title:
                        add("upstream_materials", item, row_count, validated)
                    if "北方华创" in title or "中微公司" in title:
                        add("upstream_equipment", item, row_count, validated)
                    if "中芯国际" in title or "华虹公司" in title:
                        add("midstream_manufacturing", item, row_count, validated)
                    if "长电科技" in title or "通富微电" in title:
                        add("downstream_demand", item, row_count, validated)

        requirements: list[dict[str, Any]] = []
        for key, (minimum, time_window) in specifications.items():
            row = counters[key]
            validated_count = int(row["validated_count"])
            status = (
                "sufficient"
                if validated_count >= minimum
                else "partial"
                if row["discovered_count"] > 0
                else "missing"
            )
            requirements.append(
                {
                    "requirement": key,
                    "minimum_materials": minimum,
                    "time_window": time_window,
                    "discovered_count": row["discovered_count"],
                    "validated_count": validated_count,
                    "status": status,
                    "evidence_ids": row["evidence_ids"],
                }
            )
        return {
            "output_focus": "information_and_evidence_not_scoring",
            "subject": task.subject,
            "as_of_date": task.as_of_date,
            "requirements": requirements,
            "missing_or_partial": [
                row["requirement"] for row in requirements if row["status"] != "sufficient"
            ],
            "settlement_note": (
                "结算账期仅使用年报应收应付及周转指标作为行外代理；没有行内结算授权时不得推断真实结算交易。"
                if task.subject_type is SubjectType.COMPANY
                else "行业账期来自公开年报代理指标，不等同于行内结算流水。"
            ),
        }

    @staticmethod
    def _evidence_groups(evidence: list[Any]) -> tuple[set[str], set[str]]:
        """Separate search discovery leads from evidence that can close a data gap."""
        discovered: set[str] = set()
        validated: set[str] = set()
        for item in evidence:
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            group = metadata.get("group")
            if not isinstance(group, str) or not group:
                continue
            discovered.add(group)
            is_candidate = bool(metadata.get("retrieval_candidate"))
            if not is_candidate or bool(metadata.get("fulltext_verified")):
                validated.add(group)
        return discovered, validated

    @staticmethod
    def _source_coverage(
        groups: frozenset[str],
        runs: list[SourceRun],
        structured: dict[str, list[dict[str, Any]]],
        discovery_groups: set[str],
        validated_evidence_groups: set[str],
    ) -> dict[str, Any]:
        completed_groups = set(structured) | validated_evidence_groups
        return {
            "planned_groups": sorted(groups),
            "structured_groups": sorted(structured),
            "discovery_groups": sorted(discovery_groups),
            "validated_evidence_groups": sorted(validated_evidence_groups),
            "completed_groups": sorted(completed_groups),
            "missing_groups": sorted(groups - completed_groups),
            "source_count": len(runs),
            "available_source_count": sum(run.status is Availability.AVAILABLE for run in runs),
        }

    @staticmethod
    def _data_gaps(
        groups: frozenset[str],
        completed_groups: set[str],
        settlement: dict[str, FieldValue],
    ) -> list[dict[str, Any]]:
        gaps = [
            {"group": group, "reason": MissingReason.SOURCE_UNAVAILABLE.value}
            for group in sorted(groups - completed_groups)
        ]
        if any(item.permission_status is Availability.UNAUTHORIZED for item in settlement.values()):
            gaps.append({"group": "settlement", "reason": MissingReason.UNAUTHORIZED.value})
        return gaps

    @staticmethod
    def _conflicts(claims: list[Any]) -> list[dict[str, Any]]:
        return [
            {"claim_id": claim.claim_id, "values": list(claim.conflicts)}
            for claim in claims
            if claim.conflicts
        ]

    def _summary(
        self,
        task: ResearchTask,
        claims: list[Any],
        data_gaps: list[dict[str, Any]],
        industry_chain: dict[str, Any] | None = None,
        enterprise_chain: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        verified = [
            {
                "claim_id": claim.claim_id,
                "predicate": claim.predicate,
                "value": claim.value,
                "unit": claim.unit,
                "confidence": claim.confidence.score,
                "claim_type": claim.claim_type,
                "evidence_ids": list(claim.evidence_ids),
                "verification_status": claim.verification_status,
            }
            for claim in claims
            if claim.confidence.score >= 60
        ]
        chain_context: list[dict[str, Any]] = []
        for scope, assessment in (
            ("industry", industry_chain or {}),
            ("enterprise", enterprise_chain or {}),
        ):
            for metrics in assessment.get("dimensions", {}).values():
                for metric in metrics:
                    if not metric.get("score_eligible"):
                        continue
                    chain_context.append(
                        {
                            "scope": scope,
                            "metric_id": metric.get("metric_id"),
                            "label": metric.get("label"),
                            "value": metric.get("value"),
                            "unit": metric.get("unit"),
                            "period": metric.get("period"),
                            "evidence_ids": metric.get("evidence_ids", []),
                            "audit_status": metric.get("audit_status"),
                            "formula": metric.get("formula"),
                        }
                    )
        chain_readiness = {
            "industry": (industry_chain or {}).get("readiness", {}),
            "enterprise": (enterprise_chain or {}).get("readiness", {}),
        }
        if not self.qwen.enabled:
            summary = (
                f"{task.subject}：获得 {len(claims)} 条可追溯声明，其中 "
                f"{len(verified)} 条达到中等及以上可信度；"
                f"有 {len(chain_context)} 项链上指标通过审计门槛；"
                f"存在 {len(data_gaps)} 项数据缺口。"
            )
            return summary, {
                "used": False,
                "reason": "QWEN_API_KEY/DASHSCOPE_API_KEY not configured",
            }
        prompt = (
            "你是银行对公研究子Agent的报告生成器。只能使用给定声明，不得新增事实。"
            "政策措施必须区分鼓励、支持、拟实施与强制要求，不得把政策方向写成企业已获得补贴。"
            "单一官方来源只能表述为该文件载明，不得声称已经多源验证。"
            "只能解释score_eligible=true后提供的链上指标，不得补齐缺失指标或自行生成评分。"
            "若readiness不是ready，必须明确说明当前不具备正式评分条件。"
            "用一段中文概括研究结果，明确数据缺口；在相关句末引用claim_id。\n"
            f"主体：{task.subject}\n问题：{list(task.research_questions)}\n"
            f"已验证声明：{json.dumps(verified, ensure_ascii=False)}\n"
            f"可用链上指标：{json.dumps(chain_context, ensure_ascii=False)}\n"
            f"评分准备度：{json.dumps(chain_readiness, ensure_ascii=False)}\n"
            f"数据缺口：{json.dumps(data_gaps, ensure_ascii=False)}"
        )
        try:
            result = self.qwen.synthesize(prompt, reasoning_effort="medium")
            if not result.complete or not result.text:
                raise RuntimeError("incomplete model response")
            return result.text, {
                "used": True,
                "model": result.model,
                "response_id": result.response_id,
                "usage": result.usage,
                "complete": result.complete,
            }
        except RuntimeError as exc:
            summary = (
                f"{task.subject}：获得 {len(claims)} 条可追溯声明；模型生成失败，"
                "已返回确定性摘要。"
            )
            return summary, {"used": False, "error": str(exc)}
