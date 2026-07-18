from __future__ import annotations

import ssl
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from research_agent.config import Settings
from research_agent.retrieval import QueryPlanner
from research_agent.schemas import Availability, Evidence, ResearchTask, SourceGrade
from research_agent.sources import SourceRegistry, build_default_registry
from research_agent.sources.base import DataQuery, DataSource, SourceProfile
from research_agent.sources.search import (
    BingNewsRssSource,
    SearchApiSource,
    _bing_news_query,
    _build_stratified_evidence,
    _EvidenceBuilder,
)
from research_agent.sources.python_libs import (
    TushareSource,
    _company_relevant_news_result,
    _recent_result,
    _rows_from_frame,
)
from research_agent.sources.base import SourceResult
from research_agent.sources.rest import ItickSource
from research_agent.tools.api_client import ApiClient, ApiClientConfig, ApiClientError
from research_agent.workflow import ResearchWorkflow
from agents.orchestrator.adapters import build_evaluation_inputs
from agents.orchestrator.material_exporter import export_research_materials
from agents.orchestrator.question_parser import QuestionParser
from agents.research.mapper import map_packages_to_evidence
from agents.research.agent import ResearchAgent as ParentResearchAgent
from schemas.project import ProjectInput


class OnlineRetrievalTests(unittest.TestCase):
    def task(self, subject_type: str = "company") -> ResearchTask:
        return ResearchTask.from_dict(
            {
                "task_id": "smic-test",
                "request_id": "smic-request",
                "subject_type": subject_type,
                "subject": "中芯国际" if subject_type == "company" else "半导体",
                "research_questions": ["企业新闻舆情、年报与法律风险如何？"],
                "as_of_date": "2026-07-18",
                "allowed_source_groups": ["financial", "risk", "policy", "news_sentiment"],
                "source_parameters": {
                    "retrieval": {
                        "aliases": ["SMIC"],
                        "chain_leaders": ["中芯国际"],
                        "max_queries": 60,
                        "enable_hyde": False,
                    }
                },
            }
        )

    def test_original_query_order_is_preserved_before_broad_web(self) -> None:
        plans = QueryPlanner().plan(self.task())
        strategies = [item["strategy"] for item in plans]
        self.assertEqual(strategies[:2], ["exact", "synonym"])
        first_community = strategies.index("community")
        first_broker = strategies.index("broker_report")
        first_disclosure = strategies.index("disclosure")
        first_news = strategies.index("news")
        first_step_back = strategies.index("step_back")
        first_broad = strategies.index("company_official")
        self.assertLess(first_community, first_broker)
        self.assertLess(first_broker, first_disclosure)
        self.assertLess(first_disclosure, first_news)
        self.assertLess(first_news, first_step_back)
        self.assertLess(first_step_back, first_broad)
        self.assertIn("annual_report", strategies)
        self.assertIn("regulation", strategies)
        self.assertIn("legal_case", strategies)
        self.assertIn("technology", strategies)

    def test_question_parser_does_not_treat_research_dimensions_as_companies(self) -> None:
        project = QuestionParser().parse(
            "请研究半导体产业链，并分析中芯国际的企业信息、经营情况、新闻舆情、风险及产业链地位",
            use_llm=False,
        )
        self.assertEqual(project.sample_enterprises, ["中芯国际"])

    def test_industry_adds_leader_annual_reports(self) -> None:
        plans = QueryPlanner().plan(self.task("industry"))
        leader = [item for item in plans if item["strategy"] == "leader_annual_report"]
        self.assertTrue(leader)
        self.assertIn("中芯国际", leader[0]["query"])
        strategies = {item["strategy"] for item in plans}
        self.assertTrue(
            {
                "industry_transmission",
                "industry_value_distribution",
                "industry_supply_demand",
                "industry_collaboration",
                "industry_bottleneck",
                "industry_external_environment",
            }
            <= strategies
        )

    def test_bing_rss_parser_keeps_source_url_and_date(self) -> None:
        raw = """<?xml version='1.0' encoding='utf-8'?>
        <rss><channel><item><title>中芯国际发布年报</title>
        <link>https://example.com/smic-report</link>
        <description><![CDATA[<b>营业收入</b>相关报道]]></description>
        <pubDate>Fri, 17 Jul 2026 08:00:00 GMT</pubDate>
        </item></channel></rss>"""
        rows = BingNewsRssSource._parse_rss(raw)
        self.assertEqual(rows[0]["url"], "https://example.com/smic-report")
        self.assertIn("中芯国际", rows[0]["title"])

    def test_bing_rss_parser_unwraps_https_publisher_url(self) -> None:
        raw = """<rss><channel><item><title>中芯国际新闻</title>
        <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3A%2F%2Ffinance.sina.com.cn%2Fsmic.shtml&amp;c=1</link>
        <description>中芯国际经营动态</description></item></channel></rss>"""
        rows = BingNewsRssSource._parse_rss(raw)
        self.assertEqual(rows[0]["url"], "https://finance.sina.com.cn/smic.shtml")

    def test_bing_specialized_query_is_concise_and_keeps_subject(self) -> None:
        query = _bing_news_query(
            {"strategy": "industry_supply_demand", "query": "很长的原始问题"},
            "半导体",
        )
        self.assertIn('"半导体"', query)
        self.assertIn("产能利用率", query)
        self.assertNotIn("很长的原始问题", query)

    def test_bing_exact_query_is_short_and_company_specific(self) -> None:
        query = _bing_news_query(
            {
                "strategy": "exact",
                "query": '"宁德时代" 这是一个不应原样发给RSS的超长研究问题',
            },
            "宁德时代",
        )
        self.assertEqual(query, '"宁德时代" 新闻 经营 2026')
        self.assertNotIn("超长研究问题", query)

    def test_new_energy_tasks_have_correct_symbols_and_no_semiconductor_terms(self) -> None:
        project = ProjectInput(
            project_id="ev-test",
            industry_chain="新能源汽车",
            sample_enterprises=["比亚迪", "宁德时代"],
        )
        tasks = ParentResearchAgent(
            use_llm=False,
            offline=False,
            time_budget_seconds=600,
        )._build_tasks(project)
        industry = tasks[0]
        industry_text = " ".join(
            [*industry["research_questions"], *[
                item["query"]
                for item in QueryPlanner().plan(ResearchTask.from_dict(industry))
            ]]
        )
        for forbidden in ("光刻机", "EDA", "晶圆", "硅片", "封装测试"):
            self.assertNotIn(forbidden, industry_text)
        self.assertIn("动力电池", industry_text)
        self.assertIn("购置税", industry_text)

        companies = {task["subject"]: task for task in tasks[1:]}
        self.assertEqual(
            (companies["比亚迪"]["symbol"], companies["比亚迪"]["market"]),
            ("002594", "SZ"),
        )
        self.assertEqual(
            (companies["宁德时代"]["symbol"], companies["宁德时代"]["market"]),
            ("300750", "SZ"),
        )
        self.assertIn(
            "BYD",
            companies["比亚迪"]["source_parameters"]["retrieval"]["aliases"],
        )
        self.assertIn(
            "CATL",
            companies["宁德时代"]["source_parameters"]["retrieval"]["aliases"],
        )
        self.assertGreaterEqual(companies["比亚迪"]["time_budget_seconds"], 240)

    def test_market_symbol_mapping_for_tushare_and_itick(self) -> None:
        self.assertEqual(TushareSource._ts_code("002594", "SZ"), "002594.SZ")
        self.assertEqual(TushareSource._ts_code("688981.SH", "SZ"), "688981.SH")
        task = self.task()
        query = DataQuery(
            task=task,
            groups=frozenset({"market"}),
            symbol="300750",
            market="SZ",
        )
        source = ItickSource(
            enabled=True,
            base_url="https://api.itick.org",
            market_path="/stock/tick",
            token="test-token",
        )
        self.assertEqual(
            source._market_params(query),
            {"region": "CN", "exchange": "SZ", "code": "300750"},
        )

    def test_baidu_429_stops_remaining_queries(self) -> None:
        class RateLimitedClient:
            calls = 0

            def post_json(self, *args: object, **kwargs: object) -> object:
                self.calls += 1
                raise ApiClientError("API HTTP 429", status_code=429, retryable=True)

        source = SearchApiSource(
            "baidu_search",
            enabled=True,
            token="test-token",
            max_queries=3,
            requests_per_minute=60_000,
        )
        client = RateLimitedClient()
        source.client = client  # type: ignore[assignment]
        result = source.fetch(
            DataQuery(
                task=self.task(),
                groups=frozenset({"news_sentiment"}),
                limit=5,
                search_queries=(
                    {"strategy": "exact", "query": '"中芯国际" 新闻'},
                    {"strategy": "news", "query": '"中芯国际" 风险'},
                ),
            )
        )
        self.assertEqual(result.status, Availability.RATE_LIMITED)
        self.assertEqual(client.calls, 1)

    def test_search_candidate_is_upgraded_to_fulltext(self) -> None:
        profile = SourceProfile(
            source_id="test_search",
            display_name="test",
            groups=frozenset({"news_sentiment"}),
            grade=SourceGrade.B,
            professionalism=70,
            stability=70,
            completeness=70,
            requires_account=False,
            scraping_based=False,
        )
        builder = _EvidenceBuilder(
            "test_search",
            profile,
            crawl_public_pages=False,
            crawl_allowed_hosts=(),
            crawl_max_documents=1,
            timeout_seconds=1,
        )
        builder.crawler = SimpleNamespace(
            fetch=lambda url: SimpleNamespace(
                text="中芯国际年报披露研发投入和资本开支。",
                title="中芯国际年度报告",
                url=url,
                content_type="text/html",
                sha256="a" * 64,
            )
        )
        builder.crawl_max_documents = 1
        evidence = builder.build(
            {
                "url": "https://example.com/smic",
                "title": "中芯国际年报",
                "description": "中芯国际披露年度报告",
                "published_date": "2026-04-01",
            },
            {"strategy": "annual_report", "query": '"中芯国际" 年报'},
            1,
            "中芯国际",
        )
        self.assertIsNotNone(evidence)
        assert evidence is not None
        self.assertEqual(evidence.metadata["evidence_stage"], "fetched_fulltext")
        self.assertEqual(evidence.metadata["group"], "financial")
        self.assertTrue(evidence.metadata["fulltext_verified"])
        self.assertIn("研发投入", evidence.excerpt)

    def test_search_results_are_balanced_across_query_strategies(self) -> None:
        profile = SourceProfile(
            source_id="test_search",
            display_name="test",
            groups=frozenset({"market"}),
            grade=SourceGrade.C,
            professionalism=60,
            stability=60,
            completeness=60,
            requires_account=False,
            scraping_based=False,
        )
        builder = _EvidenceBuilder(
            "test_search",
            profile,
            crawl_public_pages=False,
            crawl_allowed_hosts=(),
            crawl_max_documents=0,
            timeout_seconds=1,
        )
        buckets = [
            (
                {"strategy": "exact", "query": "半导体"},
                [
                    {"url": "https://example.com/a1", "title": "半导体概览1"},
                    {"url": "https://example.com/a2", "title": "半导体概览2"},
                ],
            ),
            (
                {"strategy": "industry_bottleneck", "query": "半导体 卡脖子"},
                [
                    {"url": "https://example.com/b1", "title": "半导体断链风险1"},
                    {"url": "https://example.com/b2", "title": "半导体断链风险2"},
                ],
            ),
        ]
        rows = _build_stratified_evidence(
            builder,
            buckets,
            subject="半导体",
            limit=3,
        )
        self.assertEqual(
            [row.metadata["query_strategy"] for row in rows],
            ["exact", "industry_bottleneck", "exact"],
        )

    def test_registry_keeps_local_intranet_external_order(self) -> None:
        registry = build_default_registry(Settings.from_env())
        rows = registry.describe()
        tiers = {row["source_id"]: row["network_tier"] for row in rows}
        self.assertEqual(tiers["local_server"], 0)
        self.assertEqual(tiers["openbb"], 1)
        self.assertEqual(tiers["baidu_search"], 2)
        self.assertEqual(tiers["bing_news_rss"], 2)

    def test_ssl_eof_is_retried_and_normalized_for_search_post(self) -> None:
        client = ApiClient(
            ApiClientConfig(
                base_url="https://example.com",
                max_retries=2,
                backoff_seconds=0,
                retry_post_on_transport_error=True,
            )
        )
        eof = ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING")
        with patch("urllib.request.urlopen", side_effect=eof) as mocked:
            with self.assertRaises(ApiClientError) as caught:
                client.post_json("/search", payload={"query": "比亚迪 新闻"})
        self.assertEqual(mocked.call_count, 3)
        self.assertTrue(caught.exception.retryable)
        self.assertIn("SSLEOFError", str(caught.exception))

    def test_urlerror_preserves_nested_ssl_error_type(self) -> None:
        wrapped = urllib.error.URLError(
            ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING")
        )
        self.assertEqual(ApiClient._network_error_type(wrapped), "SSLEOFError")

    def test_search_http_client_does_not_retry_429(self) -> None:
        client = ApiClient(
            ApiClientConfig(
                base_url="https://example.com",
                max_retries=2,
                backoff_seconds=0,
                retry_post_on_transport_error=True,
                retry_rate_limit=False,
            )
        )
        limited = urllib.error.HTTPError(
            "https://example.com/search",
            429,
            "rate limited",
            hdrs=None,
            fp=None,
        )
        with patch("urllib.request.urlopen", side_effect=limited) as mocked:
            with self.assertRaises(ApiClientError) as caught:
                client.post_json("/search", payload={"query": "宁德时代"})
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(caught.exception.status_code, 429)

    def test_provider_ssl_failure_does_not_block_keyword_fallback(self) -> None:
        class FailingBaidu(DataSource):
            profile = SourceProfile(
                source_id="baidu_search",
                display_name="百度AI搜索",
                groups=frozenset({"market", "news_sentiment"}),
                grade=SourceGrade.B,
                professionalism=75,
                stability=82,
                completeness=88,
                requires_account=True,
                scraping_based=False,
                network_tier=2,
            )

            def health(self) -> Availability:
                return Availability.AVAILABLE

            def fetch(self, query: DataQuery) -> SourceResult:
                raise ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING")

        class KeywordFallback(DataSource):
            profile = SourceProfile(
                source_id="bing_news_rss",
                display_name="Bing News RSS",
                groups=frozenset({"market", "news_sentiment"}),
                grade=SourceGrade.C,
                professionalism=62,
                stability=55,
                completeness=65,
                requires_account=False,
                scraping_based=False,
                network_tier=2,
            )

            def health(self) -> Availability:
                return Availability.AVAILABLE

            def fetch(self, query: DataQuery) -> SourceResult:
                subject = query.task.subject
                return SourceResult(
                    self.profile.source_id,
                    Availability.AVAILABLE,
                    evidence=[
                        Evidence(
                            evidence_id=f"ev-{subject}",
                            source_id=self.profile.source_id,
                            source_name=self.profile.display_name,
                            source_grade=SourceGrade.C,
                            source_family="search",
                            title=f"{subject}关键词搜索结果",
                            url="https://example.com/news",
                            published_at="2026-07-18",
                            retrieved_at="2026-07-18T00:00:00+00:00",
                            excerpt=f"{subject}在线新闻材料",
                            metadata={"group": "news_sentiment"},
                        )
                    ],
                )

        for subject, subject_type in (
            ("新能源汽车", "industry"),
            ("比亚迪", "company"),
            ("宁德时代", "company"),
        ):
            with self.subTest(subject=subject):
                task = ResearchTask.from_dict(
                    {
                        "task_id": f"test-{subject}",
                        "request_id": f"request-{subject}",
                        "subject_type": subject_type,
                        "subject": subject,
                        "research_questions": [f"{subject}近期新闻和经营情况如何？"],
                        "as_of_date": "2026-07-18",
                        "allowed_source_groups": ["market", "news_sentiment"],
                    }
                )
                query = DataQuery(
                    task=task,
                    groups=frozenset({"market", "news_sentiment"}),
                    search_queries=(
                        {"strategy": "exact", "query": f'"{subject}" 新闻'},
                    ),
                )
                registry = SourceRegistry()
                registry.register(FailingBaidu())
                registry.register(KeywordFallback())
                results = [
                    registry.execute(source, query)
                    for source in registry.select(query)
                ]
                by_source = {item.source_id: item for item in results}
                self.assertEqual(
                    by_source["baidu_search"].status,
                    Availability.TEMPORARILY_UNAVAILABLE,
                )
                self.assertIn("SSLEOFError", by_source["baidu_search"].error or "")
                self.assertEqual(
                    by_source["bing_news_rss"].status,
                    Availability.AVAILABLE,
                )
                self.assertEqual(
                    by_source["bing_news_rss"].evidence[0].title,
                    f"{subject}关键词搜索结果",
                )

    def test_search_snippet_is_discovery_not_validated_coverage(self) -> None:
        lead = Evidence(
            evidence_id="ev-lead",
            source_id="bing_news_rss",
            source_name="Bing News RSS",
            source_grade=SourceGrade.C,
            source_family="search",
            title="中芯国际相关报道",
            url="https://example.com/lead",
            published_at="2026-07-18",
            retrieved_at="2026-07-18T00:00:00+00:00",
            excerpt="搜索结果摘要",
            metadata={
                "group": "news_sentiment",
                "retrieval_candidate": True,
                "fulltext_verified": False,
            },
        )
        discovered, validated = ResearchWorkflow._evidence_groups([lead])
        self.assertEqual(discovered, {"news_sentiment"})
        self.assertEqual(validated, set())

    def test_fetched_fulltext_counts_as_validated_coverage(self) -> None:
        fulltext = Evidence(
            evidence_id="ev-fulltext",
            source_id="brave_search",
            source_name="Brave Search",
            source_grade=SourceGrade.B,
            source_family="search",
            title="中芯国际年度报告",
            url="https://example.com/report.pdf",
            published_at="2026-04-01",
            retrieved_at="2026-07-18T00:00:00+00:00",
            excerpt="已抓取的年度报告正文",
            metadata={
                "group": "financial",
                "retrieval_candidate": True,
                "fulltext_verified": True,
            },
        )
        discovered, validated = ResearchWorkflow._evidence_groups([fulltext])
        self.assertEqual(discovered, {"financial"})
        self.assertEqual(validated, {"financial"})

    def test_python_sdk_rows_are_json_safe(self) -> None:
        rows = _rows_from_frame([{"report_date": date(2026, 3, 31), "ratio": float("nan")}], 5)
        self.assertEqual(rows[0]["report_date"], "2026-03-31")
        self.assertIsNone(rows[0]["ratio"])

    def test_structured_rows_are_filtered_by_research_time(self) -> None:
        evidence = Evidence(
            evidence_id="ev-broker",
            source_id="akshare",
            source_name="AKShare",
            source_grade=SourceGrade.C,
            source_family="akshare",
            title="中芯国际研报",
            url=None,
            published_at="2026-07-18",
            retrieved_at="2026-07-18T00:00:00+00:00",
            excerpt="结构化目录",
            metadata={
                "group": "broker_report",
                "rows": [{"日期": "2026-05-01"}, {"日期": "2021-05-01"}],
            },
        )
        result = _recent_result(
            SourceResult(
                "akshare",
                status=Availability.AVAILABLE,
                evidence=[evidence],
                structured={
                    "broker_report": {
                        "rows": [{"日期": "2026-05-01"}, {"日期": "2021-05-01"}]
                    }
                },
            ),
            group="broker_report",
            as_of_date="2026-07-18",
            max_age_days=730,
        )
        self.assertEqual(result.structured["broker_report"]["rows"], [{"日期": "2026-05-01"}])

    def test_company_news_roundups_are_removed(self) -> None:
        direct = {"新闻标题": "中芯国际发布一季度经营数据", "新闻内容": "中芯国际披露产能利用率。"}
        roundup = {"新闻标题": "电子行业资金流向榜", "新闻内容": "688981 中芯国际，另有多家公司。"}
        evidence = Evidence(
            evidence_id="ev-news",
            source_id="akshare",
            source_name="AKShare",
            source_grade=SourceGrade.C,
            source_family="akshare",
            title="中芯国际新闻",
            url=None,
            published_at="2026-07-18",
            retrieved_at="2026-07-18T00:00:00+00:00",
            excerpt="结构化新闻",
            metadata={"group": "news_sentiment", "rows": [direct, roundup]},
        )
        result = _company_relevant_news_result(
            SourceResult(
                "akshare",
                status=Availability.AVAILABLE,
                evidence=[evidence],
                structured={"news_sentiment": {"rows": [direct, roundup]}},
            ),
            subject="中芯国际",
        )
        self.assertEqual(result.structured["news_sentiment"]["rows"], [direct])

    def test_information_exporter_writes_subject_materials_without_scores(self) -> None:
        project = ProjectInput(
            project_id="p-export",
            industry_chain="半导体",
            sample_enterprises=["中芯国际"],
        )
        package = {
            "task_status": "partial",
            "subject_identity": {
                "subject": "中芯国际",
                "subject_type": "company",
                "subject_id": "company:smic",
            },
            "evidence": [],
            "retrieval_report": {
                "information_coverage": {
                    "subject": "中芯国际",
                    "as_of_date": "2026-07-18",
                    "requirements": [],
                    "missing_or_partial": ["risk_events"],
                }
            },
            "industry_chain_scoring": {"total_score": 99},
            "enterprise_segmentation": {"total_score": 88},
        }
        pack = map_packages_to_evidence(project, [package])
        with TemporaryDirectory() as temp_dir:
            paths = export_research_materials(pack, Path(temp_dir))
            json_path = paths["research_information_company_smic_json"]
            text = json_path.read_text(encoding="utf-8")
            self.assertIn("research_information_and_evidence_not_business_scoring", text)
            self.assertNotIn("industry_chain_scoring", text)
            self.assertNotIn("enterprise_segmentation", text)
            self.assertTrue(paths["research_information_company_smic_md"].exists())

    def test_akshare_broker_rows_are_counted(self) -> None:
        coverage = ResearchWorkflow._broker_coverage(
            {
                "broker_report": [
                    {
                        "rows": [
                            {"机构": "中邮证券", "报告名称": "再上新台阶", "报告PDF链接": "https://example.com/a.pdf"},
                            {"机构": "国信证券", "报告名称": "季度点评", "报告PDF链接": "https://example.com/b.pdf"},
                        ]
                    }
                ]
            }
        )
        self.assertEqual(coverage["report_count"], 2)
        self.assertEqual(coverage["institution_count"], 2)

    def test_partial_company_with_financial_evidence_remains_scoreable(self) -> None:
        project = ProjectInput(
            project_id="p-smic",
            industry_chain="半导体",
            sample_enterprises=["中芯国际"],
        )
        annual_rows = [
            {"metric_name": "calculate_operating_income_total_yoy_growth_ratio", "value": "16.5", "report_name": "2025年报", "report_date": "2025-12-31"},
            {"metric_name": "sale_gross_margin", "value": "21.6", "report_name": "2025年报", "report_date": "2025-12-31"},
            {"metric_name": "assets_debt_ratio", "value": "33.0", "report_name": "2025年报", "report_date": "2025-12-31"},
        ]
        package = {
            "task_status": "partial",
            "subject_identity": {"subject": "中芯国际", "subject_id": "company:smic"},
            "executive_summary": "仍有专利与政策数据缺口。",
            "company_profile": {},
            "source_coverage": {"completed_groups": ["financial", "broker_report"]},
            "evidence": [
                {
                    "evidence_id": "ev-financial",
                    "source_id": "akshare",
                    "source_name": "AKShare",
                    "source_grade": "C",
                    "title": "中芯国际财务指标",
                    "excerpt": "结构化财务指标",
                    "metadata": {"group": "financial", "rows": annual_rows},
                }
            ],
        }
        pack = map_packages_to_evidence(project, [package])
        self.assertNotIn("中芯国际", pack.extras["insufficient_data_enterprises"])
        self.assertIn("revenue_growth", {item.metric for item in pack.cost_data})
        _, corporate = build_evaluation_inputs(project, pack)
        self.assertAlmostEqual(corporate.enterprises[0].revenue_growth or 0, 0.165)
        self.assertFalse(corporate.enterprises[0].extras.get("insufficient_data"))


if __name__ == "__main__":
    unittest.main()
