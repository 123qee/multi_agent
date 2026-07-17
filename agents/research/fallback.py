"""本地样例证据包兜底（行研外网不可用或结果过稀时）。"""

from __future__ import annotations

from pathlib import Path

from schemas.project import ProjectInput
from schemas.risk import EnterpriseInChain, EvidencePack

_ROOT = Path(__file__).resolve().parents[2]
_EXAMPLES = _ROOT / "examples"

_EVIDENCE_MAP: dict[str, Path] = {
    "半导体": _EXAMPLES / "evidence_pack_semiconductor.json",
    "芯片": _EXAMPLES / "evidence_pack_semiconductor.json",
    "集成电路": _EXAMPLES / "evidence_pack_semiconductor.json",
}


def load_local_evidence(project: ProjectInput) -> EvidencePack:
    """优先加载本地样例；否则生成最小可运行证据包。"""
    path = _EVIDENCE_MAP.get(project.industry_chain)
    if path and path.exists():
        pack = EvidencePack.model_validate_json(path.read_text(encoding="utf-8"))
        return pack.model_copy(
            update={
                "project_id": project.project_id,
                "industry_chain": project.industry_chain,
                "sample_enterprises": project.sample_enterprises
                or pack.sample_enterprises,
                "extras": {
                    **(pack.extras or {}),
                    "source": "local_examples",
                },
            }
        )

    names = project.sample_enterprises or [f"{project.industry_chain}龙头企业"]
    enterprises = [
        EnterpriseInChain(
            enterprise_id=f"ent_{i:03d}",
            name=n,
            industry_chains=[project.industry_chain],
            chain_segments=["关键环节"],
            role="样本",
        )
        for i, n in enumerate(names, start=1)
    ]
    return EvidencePack(
        project_id=project.project_id,
        industry_chain=project.industry_chain,
        sample_enterprises=names,
        enterprises=enterprises,
        regulations=[],
        cost_data=[],
        litigation_penalties=[],
        extras={"source": "synthetic_minimal", "question_notes": project.notes},
    )
