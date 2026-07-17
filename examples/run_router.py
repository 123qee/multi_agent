"""运行总体规划路由 Agent 示例（半导体产业链）。"""

from __future__ import annotations

import sys
from pathlib import Path

# 保证从项目根目录可导入
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.router import RouterAgent
from schemas.project import AgentName, ProjectInput


def main() -> None:
    project = ProjectInput(
        project_id="proj_semiconductor_001",
        industry_chain="半导体",
        sample_enterprises=["中芯国际", "韦尔股份", "北方华创"],
        evaluation_scope="full",
        notes="训练营实证：半导体产业链评估，最终导出 PDF 说明文档",
    )

    router = RouterAgent(use_llm=True)
    plan = router.plan(project)

    print("=" * 60)
    print("执行计划摘要")
    print("=" * 60)
    print(plan.execution_plan_summary)
    print()
    print("阶段:", plan.global_state.phase)
    print()
    print("任务列表:")
    for task in plan.tasks:
        deps = ",".join(task.depends_on) if task.depends_on else "-"
        print(
            f"  [{task.status.value:8}] {task.task_id:28} "
            f"| {task.agent.value:20} | parallel={task.parallel_group or '-':8} "
            f"| deps={deps}"
        )
        print(f"             {task.title}")

    print()
    print("下一步动作:")
    for action in plan.next_actions:
        print(f"  - {action}")

    print()
    print("数据需求条数:", len(plan.data_requirements))
    print("缺口条数:", len(plan.gaps))
    for gap in plan.gaps:
        print(f"  [{gap.severity}] {gap.description}")

    # 模拟检索完成后刷新计划
    print()
    print("=" * 60)
    print("模拟：检索完成 → 刷新可执行任务")
    print("=" * 60)
    plan = router.mark_task_done(
        plan,
        "task_research",
        artifact_key="evidence_pack",
        artifact_value={"status": "ready", "docs": 12},
    )
    print("阶段:", plan.global_state.phase)
    print("下一步:")
    for action in plan.next_actions:
        print(f"  - {action}")

    # 模拟人工退回，要求重跑景气度建模
    print()
    print("=" * 60)
    print("模拟：人工退回，重跑 chain_prosperity")
    print("=" * 60)
    rerun_plan = router.plan(
        project,
        artifacts=plan.global_state.artifacts,
        human_feedback="请重跑 chain_prosperity，六维依据不足",
        force_rerun=[AgentName.CHAIN_PROSPERITY],
    )
    for d in rerun_plan.rerun_decisions:
        if d.should_rerun:
            print(f"  重跑 {d.agent.value}: {d.reason}")

    out_path = ROOT / "examples" / "router_plan_semiconductor.json"
    out_path.write_text(
        plan.model_dump_json(indent=2, exclude_none=True),
        encoding="utf-8",
    )
    print()
    print(f"计划已写入: {out_path}")


if __name__ == "__main__":
    main()
