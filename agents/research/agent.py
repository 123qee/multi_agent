"""行研子 Agent 门面：包装 cmb-research-agent，对接主控 EvidencePack 契约。

内部 research_agent 算法不改；仅负责任务组装、调用与结果映射。
"""

from __future__ import annotations

import os
import json
import sys
import uuid
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from schemas.project import ProjectInput
from schemas.risk import EvidencePack

from .fallback import load_local_evidence
from .mapper import map_packages_to_evidence, merge_evidence

_HERE = Path(__file__).resolve().parent
_LIB = _HERE / "cmb-research-agent-0.2.0-20260717-093530" / "src"
_DEFAULT_FIXTURE = _HERE / "fixtures" / "sample_research.json"

_CHAIN_LEADERS = {
    "半导体": ["沪硅产业", "北方华创", "中微公司", "中芯国际", "华虹公司", "长电科技", "通富微电"],
    "新能源汽车": ["赣锋锂业", "天齐锂业", "宁德时代", "亿纬锂能", "比亚迪", "长安汽车"],
    "新能源车": ["赣锋锂业", "天齐锂业", "宁德时代", "亿纬锂能", "比亚迪", "长安汽车"],
}
_CHAIN_LEADER_SYMBOLS = {
    "半导体": {
        "沪硅产业": "688126",
        "北方华创": "002371",
        "中微公司": "688012",
        "中芯国际": "688981",
        "华虹公司": "688347",
        "长电科技": "600584",
        "通富微电": "002156",
    },
    "新能源汽车": {
        "赣锋锂业": "002460",
        "天齐锂业": "002466",
        "宁德时代": "300750",
        "亿纬锂能": "300014",
        "比亚迪": "002594",
        "长安汽车": "000625",
    },
    "新能源车": {
        "赣锋锂业": "002460",
        "天齐锂业": "002466",
        "宁德时代": "300750",
        "亿纬锂能": "300014",
        "比亚迪": "002594",
        "长安汽车": "000625",
    },
}
_CHAIN_STAGES = {
    "半导体": {
        "上游材料": ["沪硅产业"],
        "上游设备": ["北方华创", "中微公司"],
        "中游晶圆制造": ["中芯国际", "华虹公司"],
        "下游封装测试": ["长电科技", "通富微电"],
        "下游应用需求": ["消费电子", "汽车电子", "工业控制", "人工智能算力"],
    },
    "新能源汽车": {
        "上游资源材料": ["锂", "镍", "钴", "石墨", "磷酸铁锂", "电解液", "隔膜"],
        "中游核心部件": ["动力电池", "电驱", "电控", "汽车芯片", "热管理"],
        "中游整车制造": ["乘用车", "商用车", "新能源整车"],
        "下游基础设施与服务": ["充电桩", "换电", "储能", "汽车金融", "售后服务"],
        "下游终端需求": ["国内零售", "出口", "网约车", "物流车", "公共交通"],
    },
    "新能源车": {
        "上游资源材料": ["锂", "镍", "钴", "石墨", "磷酸铁锂", "电解液", "隔膜"],
        "中游核心部件": ["动力电池", "电驱", "电控", "汽车芯片", "热管理"],
        "中游整车制造": ["乘用车", "商用车", "新能源整车"],
        "下游基础设施与服务": ["充电桩", "换电", "储能", "汽车金融", "售后服务"],
        "下游终端需求": ["国内零售", "出口", "网约车", "物流车", "公共交通"],
    },
}

_COMPANY_ALIASES = {
    "中芯国际": ["SMIC", "Semiconductor Manufacturing International Corporation"],
    "中芯国际集成电路制造有限公司": [
        "中芯国际",
        "SMIC",
        "Semiconductor Manufacturing International Corporation",
    ],
    "比亚迪": ["BYD", "比亚迪股份", "比亚迪股份有限公司"],
    "比亚迪股份有限公司": ["比亚迪", "BYD"],
    "宁德时代": ["CATL", "宁德时代新能源科技", "宁德时代新能源科技股份有限公司"],
    "宁德时代新能源科技股份有限公司": ["宁德时代", "CATL"],
}

_LISTED_IDENTITIES = {
    "中芯国际": ("688981", "SH"),
    "中芯国际集成电路制造有限公司": ("688981", "SH"),
    "比亚迪": ("002594", "SZ"),
    "比亚迪股份有限公司": ("002594", "SZ"),
    "宁德时代": ("300750", "SZ"),
    "宁德时代新能源科技股份有限公司": ("300750", "SZ"),
}

_INDUSTRY_QUESTIONS = {
    "新能源汽车": [
        "上游锂镍钴石墨及电池材料、中游动力电池与电驱电控、整车制造、充换电和终端需求的结构及龙头年报信息是什么？",
        "近12个月原材料价格、电池价格、整车价格、销量、订单、库存、交付周期和结算账期如何传导？",
        "近24个月资源材料、电池部件、整车与充换电环节的毛利率、净利率和ROE如何分布，利润是否过度集中？",
        "上游材料供给与电池排产、电池产能与整车销量、整车库存与终端需求是否匹配？",
        "供应商和客户连接、前五大集中度、主机厂与电池厂绑定关系及产业链协同情况如何？",
        "关键矿产、先进电池材料、汽车芯片、海外贸易壁垒和供应链单一来源等断链风险有哪些？",
        "近24个月购置税、以旧换新、双积分、动力电池回收、数据安全、出口和海外本地化政策如何影响各环节？",
    ],
    "新能源车": [
        "上游锂镍钴石墨及电池材料、中游动力电池与电驱电控、整车制造、充换电和终端需求的结构及龙头年报信息是什么？",
        "近12个月原材料价格、电池价格、整车价格、销量、订单、库存、交付周期和结算账期如何传导？",
        "近24个月资源材料、电池部件、整车与充换电环节的毛利率、净利率和ROE如何分布，利润是否过度集中？",
        "上游材料供给与电池排产、电池产能与整车销量、整车库存与终端需求是否匹配？",
        "供应商和客户连接、前五大集中度、主机厂与电池厂绑定关系及产业链协同情况如何？",
        "关键矿产、先进电池材料、汽车芯片、海外贸易壁垒和供应链单一来源等断链风险有哪些？",
        "近24个月购置税、以旧换新、双积分、动力电池回收、数据安全、出口和海外本地化政策如何影响各环节？",
    ],
}

_INDUSTRY_KEYWORDS = {
    "新能源汽车": {
        "materials": "锂 镍 钴 石墨 磷酸铁锂 正极 负极 电解液 隔膜",
        "equipment": "锂电设备 电池产线 充电桩 换电站",
        "manufacturing": "动力电池 电驱 电控 整车制造 产能利用率 排产",
        "downstream": "乘用车 商用车 出口 充电 换电 销量 库存",
        "bottleneck": "关键矿产 汽车芯片 电池材料 贸易壁垒 海外关税 单一来源",
        "policy": "购置税 以旧换新 双积分 电池回收 数据安全 出口 海外本地化",
    },
    "新能源车": {
        "materials": "锂 镍 钴 石墨 磷酸铁锂 正极 负极 电解液 隔膜",
        "equipment": "锂电设备 电池产线 充电桩 换电站",
        "manufacturing": "动力电池 电驱 电控 整车制造 产能利用率 排产",
        "downstream": "乘用车 商用车 出口 充电 换电 销量 库存",
        "bottleneck": "关键矿产 汽车芯片 电池材料 贸易壁垒 海外关税 单一来源",
        "policy": "购置税 以旧换新 双积分 电池回收 数据安全 出口 海外本地化",
    },
}


def _generic_industry_questions(industry: str) -> list[str]:
    return [
        f"「{industry}」上游资源与设备、中游制造、下游应用和服务的结构及龙头年报信息是什么？",
        "近12个月上中下游价格、数量、库存、订单、交付周期和结算账期如何传导？",
        "近24个月各环节毛利率、净利率和ROE如何分布，利润是否过度集中？",
        "上游供给、中游产能与下游订单和终端需求是否匹配？",
        "供应商和客户连接、前五大集中度及产业链协同情况如何？",
        "关键资源、核心技术、单一来源和外部限制等断链风险有哪些？",
        "近24个月产业政策、监管、补贴、税收和外部冲击如何影响各环节？",
    ]


@lru_cache(maxsize=1)
def _tushare_identity_index() -> dict[str, tuple[str, str]]:
    """Resolve common A-share names once; failures remain a safe no-op."""
    token = os.getenv("TUSHARE_TOKEN")
    if not token or os.getenv("SOURCE_TUSHARE_ENABLED", "true").lower() == "false":
        return {}
    try:
        import tushare as ts  # type: ignore

        frame = ts.pro_api(token).stock_basic(
            exchange="",
            list_status="L",
            fields="ts_code,symbol,name,fullname",
        )
    except Exception:  # third-party auth/quota/network errors must not block task creation
        return {}
    output: dict[str, tuple[str, str]] = {}
    if frame is None or not hasattr(frame, "iterrows"):
        return output
    for _, row in frame.iterrows():
        ts_code = str(row.get("ts_code") or "")
        symbol = str(row.get("symbol") or "")
        if not symbol or "." not in ts_code:
            continue
        market = ts_code.rsplit(".", 1)[-1].upper()
        for key in (row.get("name"), row.get("fullname")):
            name = str(key or "").strip()
            if name:
                output[name] = (symbol, market)
    return output


def _listed_identity(name: str) -> tuple[str, str] | None:
    if name in _LISTED_IDENTITIES:
        return _LISTED_IDENTITIES[name]
    raw = os.getenv("RESEARCH_ENTERPRISE_IDENTITIES_JSON", "").strip()
    if raw:
        try:
            configured = json.loads(raw)
            item = configured.get(name) if isinstance(configured, dict) else None
            if isinstance(item, dict) and item.get("symbol") and item.get("market"):
                return str(item["symbol"]), str(item["market"]).upper()
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return _tushare_identity_index().get(name)

if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))


def _ensure_qwen_env() -> None:
    """复用项目 .env 的 LLM_API_KEY，映射到行研包期望的 QWEN_API_KEY。"""
    if not os.getenv("QWEN_API_KEY"):
        for key in ("LLM_API_KEY", "DASHSCOPE_API_KEY"):
            val = os.getenv(key)
            if val:
                os.environ["QWEN_API_KEY"] = val
                break
    if not os.getenv("QWEN_BASE_URL") and os.getenv("LLM_API_URL"):
        # LLM_API_URL 可能是完整 chat/completions，行研只要 base
        url = os.getenv("LLM_API_URL", "")
        if "/v1/" in url:
            os.environ["QWEN_BASE_URL"] = url.split("/v1/")[0]
        else:
            os.environ.setdefault("QWEN_BASE_URL", url.rstrip("/"))
    if not os.getenv("QWEN_MODEL") and os.getenv("LLM_MODEL"):
        os.environ["QWEN_MODEL"] = os.getenv("LLM_MODEL", "qwen3.7-plus")


class ResearchAgent:
    """产业链评估流水线中的资料检索子 Agent。"""

    AGENT_NAME = "research"

    def __init__(
        self,
        *,
        use_llm: bool = True,
        fixture_path: str | Path | None = None,
        offline: bool | None = None,
        time_budget_seconds: int | None = None,
    ) -> None:
        self.use_llm = use_llm
        self.time_budget_seconds = max(
            120,
            int(time_budget_seconds or os.getenv("RESEARCH_TIME_BUDGET_SECONDS", "600")),
        )
        # 默认走 fixture/本地稳数据；设 RESEARCH_LIVE=1 才启用外网实时源
        if offline is None:
            live = os.getenv("RESEARCH_LIVE", "").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
            self.offline = not live
        else:
            self.offline = offline
        self.fixture_path = Path(fixture_path) if fixture_path else _DEFAULT_FIXTURE
        self.last_error: str | None = None
        self.last_packages: list[Any] = []

    def collect(self, project: ProjectInput) -> EvidencePack:
        """执行行研并产出 EvidencePack；失败时回退本地样例。"""
        local = load_local_evidence(project)
        try:
            packages = self._run_research(project)
            self.last_packages = packages
            if not packages:
                local.extras = {
                    **(local.extras or {}),
                    "research_status": "empty",
                    "research_error": self.last_error,
                }
                return local
            mapped = map_packages_to_evidence(project, packages)
            return merge_evidence(local, mapped)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            local.extras = {
                **(local.extras or {}),
                "research_status": "fallback",
                "research_error": self.last_error,
            }
            return local

    def _run_research(self, project: ProjectInput) -> list[Any]:
        _ensure_qwen_env()
        # 三级检索：本地 /data → 内网 → 外网（均可开，顺序由 network_tier 保证）
        os.environ.setdefault("SOURCE_LOCAL_SERVER_ENABLED", "true")

        def _flag(name: str, default: bool) -> bool:
            raw = os.getenv(name)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        allow_intranet = _flag("RESEARCH_INTRANET", True)
        allow_external = _flag("RESEARCH_EXTERNAL", True)

        intranet_keys = (
            "SOURCE_OPENBB_ENABLED",  # 默认 127.0.0.1，属内网
        )
        external_keys = (
            "SOURCE_AKSHARE_ENABLED",
            "SOURCE_TUSHARE_ENABLED",
            "SOURCE_EFINANCE_ENABLED",
            "SOURCE_ITICK_ENABLED",
            "SOURCE_XTICK_ENABLED",
            "SOURCE_QUANTDASH_ENABLED",
            "SOURCE_NBS_ENABLED",
            "SOURCE_SMM_ENABLED",
            "SOURCE_POLICY_CRAWLER_ENABLED",
            "SOURCE_BRAVE_SEARCH_ENABLED",
            "SOURCE_TAVILY_SEARCH_ENABLED",
            "SOURCE_BAIDU_SEARCH_ENABLED",
            "SOURCE_BING_NEWS_RSS_ENABLED",
        )

        if self.offline:
            for key in (*intranet_keys, *external_keys):
                os.environ.setdefault(key, "false")
            os.environ["SOURCE_MOCK_ENABLED"] = "true"
        else:
            for key in intranet_keys:
                os.environ.setdefault(key, "true" if allow_intranet else "false")
            for key in external_keys:
                # 外网源默认打开，但 URL 落在内网网段时 registry 会标成 tier=1
                os.environ.setdefault(key, "true" if allow_external else "false")
            # OpenBB：若用户关外网但开内网，仍应保留
            if allow_intranet and not allow_external:
                os.environ["SOURCE_OPENBB_ENABLED"] = "true"

        from research_agent import ResearchAgent as CmbResearchAgent

        # 在线验证必须排除 fixture，否则样例数据会被误判成真实召回。
        fixture = self.fixture_path if self.offline and self.fixture_path.exists() else None
        agent = CmbResearchAgent.from_env(fixture_path=fixture)

        tasks = self._build_tasks(project)
        packages: list[Any] = []
        errors: list[str] = []
        for task in tasks:
            try:
                packages.append(agent.research(task))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{task.get('subject')}: {exc}")
        if errors:
            self.last_error = "; ".join(errors)
        return packages

    def _build_tasks(self, project: ProjectInput) -> list[dict[str, Any]]:
        today = date.today().isoformat()
        rid = project.project_id or uuid.uuid4().hex[:12]
        chain_leaders = list(
            dict.fromkeys([*_CHAIN_LEADERS.get(project.industry_chain, []), *project.sample_enterprises])
        )
        tasks: list[dict[str, Any]] = [
            {
                "task_id": f"{rid}-industry",
                "request_id": f"{rid}-req-industry",
                "subject_type": "industry",
                "subject": project.industry_chain,
                "subject_id": f"industry:{project.industry_chain}",
                "research_questions": _INDUSTRY_QUESTIONS.get(
                    project.industry_chain,
                    _generic_industry_questions(project.industry_chain),
                ),
                "as_of_date": today,
                "depth": "scan" if self.offline else "standard",
                "allowed_source_groups": [
                    "macro",
                    "policy",
                    "broker_report",
                    "market",
                    "patent",
                    "news_sentiment",
                ],
                "time_budget_seconds": self.time_budget_seconds,
                "document_budget": 50 if self.offline else 400,
                "output_template": "industry_standard",
                "force_refresh": False,
                "source_parameters": {
                    "retrieval": {
                        "max_queries": 50,
                        "enable_hyde": True,
                        "chain_leaders": chain_leaders,
                        "chain_stages": _CHAIN_STAGES.get(project.industry_chain, {}),
                        "chain_leader_symbols": _CHAIN_LEADER_SYMBOLS.get(
                            project.industry_chain, {}
                        ),
                        "industry_keywords": _INDUSTRY_KEYWORDS.get(
                            project.industry_chain, {}
                        ),
                        "max_age_days": 730,
                        "news_max_age_days": 365,
                        "risk_max_age_days": 365,
                        "policy_max_age_days": 730,
                        "annual_report_max_age_days": 730,
                    }
                },
            }
        ]

        # 样本企业按真实名称建任务，禁止把第一家改写成 fixture demo（否则会丢检索主体）
        enterprises = list(project.sample_enterprises)
        if self.offline and not enterprises:
            # 仅当问题未点名企业时，才用 fixture 可命中的样例企业跑通离线链路
            enterprises = ["示例集成电路企业"]

        for i, name in enumerate(enterprises, start=1):
            aliases = _COMPANY_ALIASES.get(name, [])
            listed_identity = _listed_identity(name)
            tasks.append(
                {
                    "task_id": f"{rid}-company-{i:02d}",
                    "request_id": f"{rid}-req-company-{i:02d}",
                    "subject_type": "company",
                    "subject": name,
                    "subject_id": (
                        "demo-company-001"
                        if name in {"示例集成电路企业", "demo-company-001"}
                        else f"company:{name}"
                    ),
                    "symbol": listed_identity[0] if listed_identity else None,
                    "market": listed_identity[1] if listed_identity else None,
                    "research_questions": [
                        f"「{name}」近24个月基本信息、年报财务、产能、订单、资本开支和研发能力如何？",
                        "近12个月有哪些新闻舆情、监管问询、处罚、诉讼、制裁和供应链风险？",
                        f"该企业在「{project.industry_chain}」链上的关键程度、上下游连接广度和市场份额如何？",
                        "应收应付周转天数、合同负债、客户及供应商集中度等结算与协同代理指标如何？",
                    ],
                    "as_of_date": today,
                    "depth": "scan" if self.offline else "standard",
                    "allowed_source_groups": [
                        "business_registry",
                        "financial",
                        "qualification",
                        "risk",
                        "patent",
                        "policy",
                        "broker_report",
                        "market",
                        "news_sentiment",
                    ],
                    "time_budget_seconds": max(
                        240, self.time_budget_seconds // max(1, len(enterprises))
                    ),
                    "document_budget": 40 if self.offline else 250,
                    "output_template": "company_standard",
                    "force_refresh": False,
                    "source_parameters": {
                        "retrieval": {
                            "aliases": aliases,
                            "max_queries": 60,
                            "enable_hyde": True,
                            "max_age_days": 730,
                            "news_max_age_days": 365,
                            "risk_max_age_days": 365,
                            "policy_max_age_days": 730,
                            "annual_report_max_age_days": 730,
                        }
                    },
                }
            )
        return tasks
