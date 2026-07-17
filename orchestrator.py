#!/usr/bin/env python3
"""主控程序 CLI。

用法：
  python orchestrator.py --question "请评估半导体产业链景气度，并对中芯国际、北方华创做企业分层"
  python orchestrator.py -q "新能源车产业链景气如何？"
  python orchestrator.py --question "..." --no-llm --output ./output
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.orchestrator import OrchestratorAgent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="产业链景气度与企业价值评价 — 主控 Agent（问答编排）",
    )
    parser.add_argument(
        "-q",
        "--question",
        required=True,
        help="自然语言问题，例如：请评估半导体产业链景气度并给出企业分层",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=str(ROOT / "output"),
        help="输出目录（默认：./output）",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="禁用 LLM，全程使用规则引擎",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="向 stdout 打印完整 result.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    question = (args.question or "").strip()
    if not question:
        print("错误：--question 不能为空", file=sys.stderr)
        return 2

    agent = OrchestratorAgent(
        output_dir=args.output,
        use_llm=not args.no_llm,
    )
    result = agent.run(question)

    print("=" * 60)
    print("主控 Agent 执行完成")
    print("=" * 60)
    print(f"Run ID       : {result.get('run_id')}")
    print(f"产业链       : {result.get('project', {}).get('industry_chain')}")
    print(f"景气度总分   : {result.get('industry_score')}")
    print(f"整链风险分   : {result.get('chain_risk_score')}")
    print(f"耗时(秒)     : {result.get('duration_sec')}")
    if result.get("errors"):
        print("错误:")
        for err in result["errors"]:
            print(f"  - {err}")
    print()
    print("【问答回答】")
    print(result.get("answer") or "(无回答)")
    print()
    out_files = result.get("output_files") or {}
    print("【输出文件】")
    for key in ("answer_md", "result_json", "plan_json", "prosperity_scores"):
        if key in out_files:
            print(f"  - {key}: {out_files[key]}")
    if "latest_answer_md" in out_files:
        print(f"  - latest: {Path(out_files['latest_answer_md']).parent}")

    if args.json:
        print()
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))

    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
