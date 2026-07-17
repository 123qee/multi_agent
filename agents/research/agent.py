"""行研子 Agent 门面：包装 cmb-research-agent，对接主控 EvidencePack 契约。

内部 research_agent 算法不改；仅负责任务组装、调用与结果映射。
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from schemas.project import ProjectInput
from schemas.risk import EvidencePack

from .fallback import load_local_evidence
from .mapper import map_packages_to_evidence, merge_evidence

_HERE = Path(__file__).resolve().parent
_LIB = _HERE / "cmb-research-agent-0.2.0-20260717-093530" / "src"
_DEFAULT_FIXTURE = _HERE / "fixtures" / "sample_research.json"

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
        time_budget_seconds: int = 90,
    ) -> None:
        self.use_llm = use_llm
        self.time_budget_seconds = time_budget_seconds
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

        fixture = self.fixture_path if self.fixture_path.exists() else None
        agent = CmbResearchAgent.from_env(
            fixture_path=fixture if (self.offline or fixture) else None
        )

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
        tasks: list[dict[str, Any]] = [
            {
                "task_id": f"{rid}-industry",
                "request_id": f"{rid}-req-industry",
                "subject_type": "industry",
                "subject": project.industry_chain,
                "subject_id": f"industry:{project.industry_chain}",
                "research_questions": [
                    f"「{project.industry_chain}」产业链结构、供需与政策环境如何？",
                    "有哪些关键合规与监管政策？",
                    "行业景气与价格/产能信号有哪些？",
                ],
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
                "document_budget": 50 if self.offline else 100,
                "output_template": "industry_standard",
                "force_refresh": False,
            }
        ]

        # 样本企业按真实名称建任务，禁止把第一家改写成 fixture demo（否则会丢检索主体）
        enterprises = list(project.sample_enterprises)
        if self.offline and not enterprises:
            # 仅当问题未点名企业时，才用 fixture 可命中的样例企业跑通离线链路
            enterprises = ["示例集成电路企业"]

        for i, name in enumerate(enterprises, start=1):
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
                    "research_questions": [
                        f"「{name}」基本面、财务与科技能力如何？",
                        "有哪些资质、处罚诉讼等风险信号？",
                        f"该企业在「{project.industry_chain}」链上的角色与政策影响？",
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
                        30, self.time_budget_seconds // max(1, len(enterprises))
                    ),
                    "document_budget": 40 if self.offline else 80,
                    "output_template": "company_standard",
                    "force_refresh": False,
                }
            )
        return tasks
