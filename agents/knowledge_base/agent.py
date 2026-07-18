"""知识库子 Agent：离线兜底检索，丰富行研证据包。

定位见 README.md：当联网检索或 LLM 不可用时，提供结构化上下文。
"""

from __future__ import annotations

from typing import Any

from schemas.project import ProjectInput
from schemas.risk import CostItem, EnterpriseInChain, EvidencePack

from . import store


class KnowledgeBaseAgent:
    """产业链/企业离线知识库子 Agent。"""

    AGENT_NAME = "knowledge_base"

    def lookup(self, project: ProjectInput | dict[str, Any]) -> dict[str, Any]:
        """按项目产业链与样本企业检索知识库，返回结构化上下文。"""
        proj = (
            project
            if isinstance(project, ProjectInput)
            else ProjectInput.model_validate(project)
        )
        chain_key = store.normalize_chain_name(proj.industry_chain)
        names = list(proj.sample_enterprises or [])

        if not chain_key:
            return {
                "status": "unsupported_chain",
                "requested_chain": proj.industry_chain,
                "supported_chains": store.supported_chains(),
                "matched_enterprises": store.find_real_enterprises(None, names) if names else [],
                "notes": (
                    "目标产业链不在知识库覆盖范围（仅低空经济/生物医药/"
                    "新能源汽车/半导体/机器人），仅尝试按企业名全库检索。"
                ),
            }

        rating = store.get_chain_rating(chain_key) or {}
        skeleton = store.get_skeleton_summary(chain_key) or {}
        real_ents = store.find_real_enterprises(chain_key, names or None)

        segment_hints: list[str] = []
        for ent in real_ents:
            link = ent.get("所属环节") or {}
            if isinstance(link, dict):
                for k in ("一级板块", "二级板块"):
                    v = link.get(k)
                    if v:
                        segment_hints.append(str(v))
            if ent.get("上中下游"):
                segment_hints.append(str(ent["上中下游"]))

        profiles = store.find_node_profiles(
            chain_key, segment_hints=segment_hints or None, limit=6
        )
        node_codes = [str(p.get("节点代码") or "") for p in profiles]
        anchors = store.find_anchors_for_nodes(chain_key, node_codes, per_node=2)

        dim_scores = rating.get("六维评分") or {}
        return {
            "status": "ok",
            "requested_chain": proj.industry_chain,
            "chain_key": chain_key,
            "snapshot_note": (store.chain_ratings().get("数据快照说明") or ""),
            "generated_at": (store.chain_ratings().get("生成时间") or ""),
            "chain_rating": {
                "综合景气度": rating.get("综合景气度"),
                "综合评价": rating.get("综合评价"),
                "六维评分": {
                    k: {
                        "分数": (v or {}).get("分数") if isinstance(v, dict) else None,
                        "理由": (v or {}).get("理由") if isinstance(v, dict) else None,
                    }
                    for k, v in dim_scores.items()
                },
                "内部统计代理指标": rating.get("内部统计代理指标") or {},
            },
            "skeleton_summary": skeleton,
            "matched_enterprises": real_ents,
            "node_profiles": [
                {
                    "节点代码": p.get("节点代码"),
                    "节点名称": p.get("节点名称"),
                    "上中下游": p.get("上中下游"),
                    "企业数": p.get("企业数"),
                    "分值统计": p.get("分值统计"),
                    "财报覆盖率": p.get("财报覆盖率"),
                    "财务指标": p.get("财务指标"),
                    "结算网络": p.get("结算网络"),
                }
                for p in profiles
            ],
            "anchor_enterprises": anchors,
            "notes": (
                "锚点企业仅含匿名 UID，禁止将 UID 臆测为真实企业名；"
                "真实具名企业请仅引用 matched_enterprises。"
            ),
        }

    def enrich_evidence(
        self,
        evidence: EvidencePack | dict[str, Any] | None,
        project: ProjectInput | dict[str, Any],
    ) -> tuple[EvidencePack, dict[str, Any]]:
        """检索知识库并写入证据包 extras，必要时补企业/成本条目。"""
        proj = (
            project
            if isinstance(project, ProjectInput)
            else ProjectInput.model_validate(project)
        )
        context = self.lookup(proj)

        if evidence is None:
            pack = EvidencePack(
                project_id=proj.project_id,
                industry_chain=proj.industry_chain,
                sample_enterprises=list(proj.sample_enterprises or []),
            )
        elif isinstance(evidence, EvidencePack):
            pack = evidence
        else:
            pack = EvidencePack.model_validate(evidence)

        extras = dict(pack.extras or {})
        extras["knowledge_base"] = context
        extras["knowledge_base_source"] = "agents/knowledge_base/data"

        enterprises = list(pack.enterprises or [])
        existing_names = {e.name for e in enterprises}
        cost_data = list(pack.cost_data or [])

        for ent in context.get("matched_enterprises") or []:
            name = str(ent.get("企业名称") or "").strip()
            if not name:
                continue
            link = ent.get("所属环节") or {}
            segments: list[str] = []
            if isinstance(link, dict):
                for k in ("一级板块", "二级板块"):
                    if link.get(k):
                        segments.append(str(link[k]))
            if ent.get("上中下游"):
                segments.append(str(ent["上中下游"]))

            if name not in existing_names:
                enterprises.append(
                    EnterpriseInChain(
                        enterprise_id=str(ent.get("股票代码") or name),
                        name=name,
                        industry_chains=[
                            context.get("chain_key") or proj.industry_chain
                        ],
                        chain_segments=segments,
                        role=str(ent.get("行业地位") or "")[:80],
                        notes=str(ent.get("主营业务") or "")[:200],
                    )
                )
                existing_names.add(name)

            fin = ent.get("财务数据") or {}
            if isinstance(fin, dict):
                period = str(fin.get("报告期") or "")
                for metric_key, metric_name in (
                    ("毛利率", "毛利率"),
                    ("营业收入同比", "营业收入同比"),
                    ("净利润同比", "净利润同比"),
                ):
                    raw = fin.get(metric_key)
                    if raw is None or raw == "":
                        continue
                    # 多数为定性文本，仍写入便于下游与报告引用
                    cost_data.append(
                        CostItem(
                            item_id=f"kb_{name}_{metric_name}",
                            entity=name,
                            metric=metric_name,
                            value=None,
                            unit="",
                            period=period,
                            source="knowledge_base.real_enterprises",
                            notes=str(raw)[:300],
                        )
                    )

        # 样本企业为空时，用知识库抽样企业补全名单（仅该链）
        sample = list(pack.sample_enterprises or proj.sample_enterprises or [])
        if not sample and context.get("status") == "ok":
            sample = [
                str(e.get("企业名称"))
                for e in (context.get("matched_enterprises") or [])
                if e.get("企业名称")
            ][:6]

        pack = pack.model_copy(
            update={
                "enterprises": enterprises,
                "cost_data": cost_data,
                "sample_enterprises": sample or list(pack.sample_enterprises or []),
                "extras": extras,
            }
        )
        return pack, context

    def collect(
        self,
        project: ProjectInput | dict[str, Any],
        evidence: EvidencePack | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """流水线入口：返回 knowledge_context，并附带 enriched evidence 摘要。"""
        pack, context = self.enrich_evidence(evidence, project)
        return {
            "knowledge_context": context,
            "evidence_pack": pack,
            "summary": {
                "status": context.get("status"),
                "chain_key": context.get("chain_key"),
                "prosperity": (context.get("chain_rating") or {}).get("综合景气度"),
                "matched_enterprise_count": len(context.get("matched_enterprises") or []),
                "node_profile_count": len(context.get("node_profiles") or []),
                "anchor_count": len(context.get("anchor_enterprises") or []),
            },
        }
