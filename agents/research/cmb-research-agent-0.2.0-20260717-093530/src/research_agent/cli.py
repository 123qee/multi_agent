from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import Settings
from .schemas import ResearchTask
from .server import serve
from .workflow import ResearchWorkflow


def _workflow(fixture: str | None) -> ResearchWorkflow:
    return ResearchWorkflow(
        Settings.from_env(),
        fixture_path=Path(fixture) if fixture else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Industry and enterprise research sub-agent")
    parser.add_argument("--fixture", help="Optional offline fixture JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    research = sub.add_parser("research", help="Run one research task from JSON")
    research.add_argument("task_file")

    answer = sub.add_parser("answer", help="Answer from an existing research package JSON")
    answer.add_argument("package_file")
    answer.add_argument("question")

    sub.add_parser("sources", help="List configured data sources")

    server = sub.add_parser("serve", help="Run the dependency-free HTTP server")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)

    args = parser.parse_args()
    workflow = _workflow(args.fixture)
    if args.command == "sources":
        print(json.dumps(workflow.registry.describe(), ensure_ascii=False, indent=2))
        return
    if args.command == "research":
        raw = json.loads(Path(args.task_file).read_text(encoding="utf-8"))
        package = workflow.run(ResearchTask.from_dict(raw))
        print(json.dumps(package.to_dict(), ensure_ascii=False, indent=2, default=str))
        return
    if args.command == "answer":
        from .evaluation import ResearchQuestionAnsweringAgent

        package = json.loads(Path(args.package_file).read_text(encoding="utf-8-sig"))
        result = ResearchQuestionAnsweringAgent().answer(package, args.question)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return
    serve(workflow, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
