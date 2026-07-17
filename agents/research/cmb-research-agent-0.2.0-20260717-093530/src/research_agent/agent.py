from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Settings
from .schemas import ResearchPackage, ResearchTask
from .workflow import ResearchWorkflow
from .evaluation import ResearchQuestionAnsweringAgent


class ResearchAgent:
    """Single facade intended for the parent agent and server entrypoints."""

    def __init__(self, workflow: ResearchWorkflow) -> None:
        self.workflow = workflow
        self.qa_agent = ResearchQuestionAnsweringAgent()

    @classmethod
    def from_env(cls, *, fixture_path: str | Path | None = None) -> "ResearchAgent":
        path = Path(fixture_path) if fixture_path else None
        return cls(ResearchWorkflow(Settings.from_env(), fixture_path=path))

    def research(self, task: ResearchTask | dict[str, Any]) -> ResearchPackage:
        normalized = task if isinstance(task, ResearchTask) else ResearchTask.from_dict(task)
        return self.workflow.run(normalized)

    def research_dict(self, task: dict[str, Any]) -> dict[str, Any]:
        return self.research(task).to_dict()

    def list_tools(self) -> list[dict[str, object]]:
        return self.workflow.registry.describe()

    def answer(
        self, package: ResearchPackage | dict[str, Any], question: str
    ) -> dict[str, Any]:
        payload = package.to_dict() if isinstance(package, ResearchPackage) else package
        return self.qa_agent.answer(payload, question)

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "python": "3.12",
            "model": self.workflow.settings.model_name,
            "qwen_enabled": self.workflow.qwen.enabled,
            "sources": self.list_tools(),
        }


def run_research(task: dict[str, Any], *, fixture_path: str | Path | None = None) -> dict[str, Any]:
    """One-call function for a parent agent that does not need to manage lifecycle."""

    return ResearchAgent.from_env(fixture_path=fixture_path).research_dict(task)
