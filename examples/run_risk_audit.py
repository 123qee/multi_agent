"""运行风险审计 Agent 示例（消费行研证据包）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.risk_audit import RiskAuditAgent
from schemas.risk import EvidencePack


def main() -> None:
    evidence_path = ROOT / "examples" / "evidence_pack_semiconductor.json"
    pack = EvidencePack.model_validate_json(evidence_path.read_text(encoding="utf-8"))

    # 默认尝试 LLM；不可用时自动规则回退。演示可加 --rules
    use_llm = "--rules" not in sys.argv
    agent = RiskAuditAgent(use_llm=use_llm)
    result = agent.audit(pack)

    print("=" * 60)
    print("风险审计摘要")
    print("=" * 60)
    print(result.summary)
    print(f"整链风险分: {result.chain_risk_score}")
    print(f"model_ready: {result.model_ready}")
    print()
    print("企业风险分:")
    for name, score in result.enterprise_scores.items():
        print(f"  - {name}: {score}")
    print()
    print("风险标注:")
    for ann in result.annotations:
        print(
            f"  [{ann.risk_level.value:8}] {ann.annotation_id} | {ann.target:8} | "
            f"{ann.risk_type.value:12} | score={ann.score:.0f} | "
            f"weight={ann.weight_suggestion:.2f} | action={ann.action.value}"
        )
        print(f"             {ann.summary}")
    print()
    if result.gaps:
        print("缺口:")
        for gap in result.gaps:
            print(f"  [{gap.severity}] {gap.description}")
        print()

    out_path = ROOT / "examples" / "risk_annotations_semiconductor.json"
    out_path.write_text(
        result.model_dump_json(indent=2, exclude_none=True),
        encoding="utf-8",
    )
    print(f"结果已写入: {out_path}")

    # 展示建模侧最小消费视图
    print()
    print("建模消费视图:")
    print(json.dumps(result.to_model_inputs(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
