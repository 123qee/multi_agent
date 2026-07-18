from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def default_research_data_dir() -> Path:
    """行研运行时落盘目录：放在 output/，避免提交规范禁止的 .data / .cache。

    注意：这与赛题服务器只读数据源 /data（RESEARCH_LOCAL_DATA_DIR）不是同一路径。
    """
    raw = (os.getenv("RESEARCH_AGENT_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path("output") / "research_store"


@dataclass(frozen=True)
class SourceSettings:
    enabled: bool
    token: str | None = None
    base_url: str | None = None
    market_path: str | None = None
    timeout_seconds: float = 15.0
    requests_per_minute: int = 12
    allow_scraping: bool = False
    allowed_hosts: tuple[str, ...] = ()
    max_documents: int = 5
    max_queries: int = 12


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=default_research_data_dir)
    cache_ttl_seconds: int = int(os.getenv("RESEARCH_AGENT_CACHE_TTL", "86400"))
    api_token: str | None = os.getenv("RESEARCH_AGENT_API_TOKEN")
    model_name: str = os.getenv("QWEN_MODEL", "qwen3.7-plus")
    qwen_api_key: str | None = os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    qwen_api_style: str = os.getenv("QWEN_API_STYLE", "chat_completions")
    qwen_base_url: str = os.getenv(
        "QWEN_BASE_URL", "https://one-api-other.nowcoder.com"
    )
    qwen_api_path: str = os.getenv("QWEN_API_PATH", "/v1/chat/completions")
    qwen_timeout_seconds: float = float(os.getenv("QWEN_TIMEOUT_SECONDS", "120"))
    qwen_temperature: float = float(os.getenv("QWEN_TEMPERATURE", "0.1"))
    prompt_version: str = os.getenv("RESEARCH_AGENT_PROMPT_VERSION", "v1")
    workflow_version: str = "v2-retrieval"
    retrieval_minimum_score: float = float(
        os.getenv("RETRIEVAL_MINIMUM_SCORE", "50")
    )
    settlement_required_scope: str = os.getenv(
        "SETTLEMENT_REQUIRED_SCOPE", "settlement:aggregate:read"
    )
    sources: dict[str, SourceSettings] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        qwen_api_style = os.getenv("QWEN_API_STYLE", "chat_completions").strip().lower()
        default_qwen_path = (
            "/v1/chat/completions" if qwen_api_style == "chat_completions" else "/responses"
        )
        public_hosts = tuple(
            host.strip().lower()
            for host in os.getenv(
                "PUBLIC_WEB_ALLOWED_HOSTS",
                (
                    "smic.com,byd.com,bydglobal.com,catl.com,sse.com.cn,szse.cn,bse.cn,cninfo.com.cn,csrc.gov.cn,gov.cn,miit.gov.cn,"
                    "ndrc.gov.cn,samr.gov.cn,court.gov.cn,spp.gov.cn,cnipa.gov.cn,"
                    "xinhuanet.com,people.com.cn,cctv.com,cs.com.cn,stcn.com,cnstock.com,"
                    "yicai.com,21jingji.com,jiemian.com,cls.cn,caixin.com,eastmoney.com,"
                    "dfcfw.com,10jqka.com.cn,sina.com.cn,163.com,qq.com,sohu.com,ifeng.com,"
                    "xueqiu.com,zhihu.com,reuters.com,bloomberg.com,nikkei.com"
                ),
            ).split(",")
            if host.strip()
        )
        # Project collaborators explicitly approved controlled crawling. HTTPS,
        # host allowlists, robots and bounded rates remain mandatory.
        public_crawling_approved = env_bool("PUBLIC_WEB_CRAWLING_APPROVED", True)
        public_crawl_max = int(os.getenv("PUBLIC_WEB_CRAWL_MAX_DOCUMENTS", "12"))
        sources = {
            "mock": SourceSettings(enabled=env_bool("SOURCE_MOCK_ENABLED", False)),
            "local_server": SourceSettings(
                enabled=env_bool("SOURCE_LOCAL_SERVER_ENABLED", True),
                base_url=os.getenv("RESEARCH_LOCAL_DATA_DIR", "/data"),
                requests_per_minute=int(os.getenv("LOCAL_SERVER_RPM", "120")),
            ),
            "akshare": SourceSettings(
                enabled=env_bool("SOURCE_AKSHARE_ENABLED", True),
                requests_per_minute=int(os.getenv("AKSHARE_RPM", "6")),
                allow_scraping=env_bool("AKSHARE_SCRAPING_APPROVED", False),
            ),
            "tushare": SourceSettings(
                enabled=env_bool("SOURCE_TUSHARE_ENABLED", True),
                token=os.getenv("TUSHARE_TOKEN"),
                requests_per_minute=int(os.getenv("TUSHARE_RPM", "30")),
            ),
            "openbb": SourceSettings(
                enabled=env_bool("SOURCE_OPENBB_ENABLED", True),
                base_url=os.getenv("OPENBB_BASE_URL", "http://127.0.0.1:6900"),
                market_path=os.getenv("OPENBB_MARKET_PATH"),
            ),
            "efinance": SourceSettings(
                enabled=env_bool("SOURCE_EFINANCE_ENABLED", True),
                requests_per_minute=int(os.getenv("EFINANCE_RPM", "3")),
                allow_scraping=env_bool("EFINANCE_SCRAPING_APPROVED", False),
            ),
            "itick": SourceSettings(
                enabled=env_bool("SOURCE_ITICK_ENABLED", True),
                token=os.getenv("ITICK_TOKEN"),
                base_url=os.getenv("ITICK_BASE_URL", "https://api.itick.org"),
                market_path=os.getenv("ITICK_MARKET_PATH", "/stock/tick"),
                requests_per_minute=int(os.getenv("ITICK_RPM", "30")),
            ),
            "xtick": SourceSettings(
                enabled=env_bool("SOURCE_XTICK_ENABLED", True),
                token=os.getenv("XTICK_TOKEN"),
                base_url=os.getenv("XTICK_BASE_URL"),
                market_path=os.getenv("XTICK_MARKET_PATH"),
                requests_per_minute=int(os.getenv("XTICK_RPM", "6")),
            ),
            "quantdash": SourceSettings(
                enabled=env_bool("SOURCE_QUANTDASH_ENABLED", True),
                token=os.getenv("QUANTDASH_TOKEN"),
                base_url=os.getenv("QUANTDASH_BASE_URL"),
                market_path=os.getenv("QUANTDASH_MARKET_PATH"),
                requests_per_minute=int(os.getenv("QUANTDASH_RPM", "12")),
            ),
            "nbs": SourceSettings(
                enabled=env_bool("SOURCE_NBS_ENABLED", True),
                base_url=os.getenv("NBS_BASE_URL", "https://data.stats.gov.cn"),
                market_path=os.getenv("NBS_API_PATH", "/easyquery.htm"),
                requests_per_minute=int(os.getenv("NBS_RPM", "6")),
            ),
            "smm": SourceSettings(
                enabled=env_bool("SOURCE_SMM_ENABLED", True),
                token=os.getenv("SMM_API_TOKEN"),
                base_url=os.getenv("SMM_BASE_URL", "https://data.smm.cn"),
                market_path=os.getenv("SMM_API_PATH"),
                requests_per_minute=int(os.getenv("SMM_RPM", "12")),
            ),
            "policy_crawler": SourceSettings(
                enabled=env_bool("SOURCE_POLICY_CRAWLER_ENABLED", True),
                requests_per_minute=int(os.getenv("POLICY_CRAWLER_RPM", "3")),
                allow_scraping=env_bool("POLICY_CRAWLING_APPROVED", True),
                allowed_hosts=tuple(
                    host.strip().lower()
                    for host in os.getenv(
                        "POLICY_ALLOWED_HOSTS",
                        "www.gov.cn,www.ndrc.gov.cn,www.miit.gov.cn,www.pbc.gov.cn,www.nfra.gov.cn,www.stats.gov.cn",
                    ).split(",")
                    if host.strip()
                ),
            ),
            "brave_search": SourceSettings(
                enabled=env_bool("SOURCE_BRAVE_SEARCH_ENABLED", True),
                token=os.getenv("BRAVE_SEARCH_API_KEY"),
                requests_per_minute=int(os.getenv("BRAVE_SEARCH_RPM", "6")),
                timeout_seconds=float(os.getenv("BRAVE_SEARCH_TIMEOUT_SECONDS", "20")),
                allow_scraping=public_crawling_approved,
                allowed_hosts=public_hosts,
                max_documents=public_crawl_max,
                max_queries=int(os.getenv("BRAVE_SEARCH_MAX_QUERIES", "24")),
            ),
            "tavily_search": SourceSettings(
                enabled=env_bool("SOURCE_TAVILY_SEARCH_ENABLED", True),
                token=os.getenv("TAVILY_API_KEY"),
                requests_per_minute=int(os.getenv("TAVILY_SEARCH_RPM", "6")),
                timeout_seconds=float(os.getenv("TAVILY_SEARCH_TIMEOUT_SECONDS", "20")),
                allow_scraping=public_crawling_approved,
                allowed_hosts=public_hosts,
                max_documents=public_crawl_max,
                max_queries=int(os.getenv("TAVILY_SEARCH_MAX_QUERIES", "24")),
            ),
            "baidu_search": SourceSettings(
                enabled=env_bool("SOURCE_BAIDU_SEARCH_ENABLED", True),
                token=os.getenv("BAIDU_AI_SEARCH_API_KEY") or os.getenv("BAIDU_SEARCH_API_KEY"),
                base_url=os.getenv("BAIDU_SEARCH_BASE_URL", "https://qianfan.baidubce.com"),
                market_path=os.getenv("BAIDU_SEARCH_API_PATH", "/v2/ai_search/web_search"),
                requests_per_minute=int(os.getenv("BAIDU_SEARCH_RPM", "6")),
                timeout_seconds=float(os.getenv("BAIDU_SEARCH_TIMEOUT_SECONDS", "30")),
                allow_scraping=public_crawling_approved,
                allowed_hosts=public_hosts,
                max_documents=public_crawl_max,
                max_queries=int(os.getenv("BAIDU_SEARCH_MAX_QUERIES", "8")),
            ),
            "bing_news_rss": SourceSettings(
                enabled=env_bool("SOURCE_BING_NEWS_RSS_ENABLED", True),
                requests_per_minute=int(os.getenv("BING_NEWS_RSS_RPM", "3")),
                timeout_seconds=float(os.getenv("BING_NEWS_RSS_TIMEOUT_SECONDS", "20")),
                allow_scraping=public_crawling_approved,
                allowed_hosts=public_hosts,
                max_documents=public_crawl_max,
                max_queries=int(os.getenv("BING_NEWS_RSS_MAX_QUERIES", "6")),
            ),
        }
        return cls(
            data_dir=default_research_data_dir(),
            cache_ttl_seconds=int(os.getenv("RESEARCH_AGENT_CACHE_TTL", "86400")),
            api_token=os.getenv("RESEARCH_AGENT_API_TOKEN"),
            model_name=os.getenv("QWEN_MODEL", "qwen3.7-plus"),
            qwen_api_key=os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY"),
            qwen_api_style=qwen_api_style,
            qwen_base_url=os.getenv(
                "QWEN_BASE_URL", "https://one-api-other.nowcoder.com"
            ),
            qwen_api_path=os.getenv("QWEN_API_PATH", default_qwen_path),
            qwen_timeout_seconds=float(os.getenv("QWEN_TIMEOUT_SECONDS", "120")),
            qwen_temperature=float(os.getenv("QWEN_TEMPERATURE", "0.1")),
            prompt_version=os.getenv("RESEARCH_AGENT_PROMPT_VERSION", "v1"),
            retrieval_minimum_score=float(os.getenv("RETRIEVAL_MINIMUM_SCORE", "50")),
            settlement_required_scope=os.getenv(
                "SETTLEMENT_REQUIRED_SCOPE", "settlement:aggregate:read"
            ),
            sources=sources,
        )

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
