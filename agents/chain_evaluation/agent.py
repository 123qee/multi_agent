"""产业链景气度与企业价值评价建模子 Agent。

职责：
- 接收上层调度器传入的 IndustryData / CorporateData / WeightsConfig
- 用 networkx 做交易额加权图中心度分析（PageRank + Clustering Coefficient）
- 遵循 prompts.financial_causality 的招行产品因果逻辑
- 输出标准化分层评价 JSON + AnalysisReport
"""

from __future__ import annotations

from typing import Any

import networkx as nx

from prompts.financial_causality import apply_causality_alerts
from schemas.evaluation import (
    AnalysisReport,
    ChainEvaluationOutput,
    CorporateData,
    CorporateDimensionScores,
    CorporateLayer,
    CorporateLayerResult,
    CorporateMetrics,
    CorporatePillarWeights,
    IndustryData,
    IndustryDimensionScores,
    IndustryDimensionWeights,
    IndustryEvaluationResult,
    IndustryScoreDetail,
    WeightsConfig,
)

# 六大维度中文标签
_INDUSTRY_LABELS: dict[str, str] = {
    "break_chain_risk": "断链风险",
    "supply_demand_match": "供需匹配",
    "value_distribution": "价值分配",
    "transmission_efficiency": "传导效率",
    "enterprise_synergy": "企业协同度",
    "external_environment": "外部环境",
}

# 分层 → 对公产品动作标签（对外报告用语，非算法标签）
_LAYER_MARKETING_TAGS: dict[CorporateLayer, list[str]] = {
    CorporateLayer.CORE: [
        "结算归集",
        "供应链金融总对总",
        "上下游批量获客",
        "现金管理综合经营",
    ],
    CorporateLayer.BACKBONE: [
        "重点培育",
        "应收融资/商票贴现",
        "场景共建",
        "结算沉淀提升",
    ],
    CorporateLayer.BASIC: [
        "标准产品包",
        "经营周转支持",
        "账户与现金管理",
        "条件成熟再升级链式合作",
    ],
    CorporateLayer.EDGE: [
        "观察培育",
        "低成本触达",
        "回款改善后再扩额",
        "条件准入",
    ],
    CorporateLayer.INSUFFICIENT: [
        "待补证后再评估",
        "勿按低分层解读",
    ],
}

_DEFAULT_DIM_SCORE = 50.0


class ChainEvaluationAgent:
    """产业链景气度 + 企业分层评价 Agent。

    核心方法：
    - calculate_industry_score：六维加权景气度（总分 100）
    - calculate_corporate_layer：三支柱企业分层
    - process：主入口，支持动态权重注入
    """

    AGENT_NAME = "chain_prosperity"

    def __init__(self, *, default_weights: WeightsConfig | None = None) -> None:
        self.default_weights = default_weights or WeightsConfig()

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------

    def process(
        self,
        industry: IndustryData | dict[str, Any],
        corporate: CorporateData | dict[str, Any] | None = None,
        weights: WeightsConfig | dict[str, Any] | None = None,
    ) -> ChainEvaluationOutput:
        """评价主入口。

        Args:
            industry: 产业链结构化数据
            corporate: 企业集合；可为 None（仅评链）
            weights: 动态权重配置；None 则用实例默认

        Returns:
            ChainEvaluationOutput（可直接 model_dump 为标准 JSON）
        """
        warnings: list[str] = []

        industry_data = self._coerce_industry(industry, warnings)
        corporate_data = self._coerce_corporate(corporate, industry_data, warnings)
        weights_cfg = self._coerce_weights(weights, warnings)

        graph, graph_metrics = self._build_weighted_graph(industry_data, corporate_data, warnings)
        node_centrality = self._compute_centrality(graph, warnings)

        industry_detail = self.calculate_industry_score(
            industry_data,
            weights=weights_cfg.industry,
            graph=graph,
            centrality=node_centrality,
            warnings=warnings,
        )
        industry_detail.graph_metrics = {
            **graph_metrics,
            "avg_clustering": self._avg_clustering(graph),
        }

        corporate_layers = self.calculate_corporate_layer(
            corporate_data,
            weights=weights_cfg.corporate,
            centrality=node_centrality,
            graph=graph,
            extras=weights_cfg.extras,
            warnings=warnings,
        )

        analysis_report = self._build_analysis_report(
            industry_data,
            industry_detail,
            corporate_layers,
            node_centrality,
            extras=weights_cfg.extras,
        )

        summary = self._build_summary(
            industry_data.industry_chain,
            industry_detail.total_score,
            corporate_layers,
            warnings,
            analysis_report=analysis_report,
        )

        return ChainEvaluationOutput(
            project_id=industry_data.project_id or corporate_data.project_id,
            industry_chain=industry_data.industry_chain,
            industry_score=industry_detail.total_score,
            industry_detail=industry_detail,
            corporate_layers=corporate_layers,
            analysis_report=analysis_report,
            weights_used={
                "industry": weights_cfg.industry.normalized(),
                "corporate": weights_cfg.corporate.normalized(),
                "extras": weights_cfg.extras,
            },
            warnings=warnings,
            summary=summary,
        )

    def calculate_weighted_score(
        self,
        dimension_scores: dict[str, float],
        weights_dict: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """灵活加权接口：维度分 × 权重 → 总分。

        若某维度缺失，自动用其余维度均值补全（相关性补全）。
        """
        default_w = IndustryDimensionWeights().normalized()
        wmap = dict(default_w)
        if weights_dict:
            for k, v in weights_dict.items():
                if k in wmap and v is not None:
                    wmap[k] = float(v)
            total_w = sum(wmap.values())
            if total_w > 0:
                wmap = {k: v / total_w for k, v in wmap.items()}

        known = [float(v) for v in dimension_scores.values() if v is not None]
        fill = sum(known) / len(known) if known else _DEFAULT_DIM_SCORE
        imputed: list[str] = []
        resolved: dict[str, float] = {}
        for key in wmap:
            raw = dimension_scores.get(key)
            if raw is None:
                resolved[key] = fill
                imputed.append(key)
            else:
                resolved[key] = float(raw)

        total = sum(resolved[k] * wmap[k] for k in wmap)
        return {
            "total_score": round(min(100.0, max(0.0, total)), 2),
            "resolved_scores": {k: round(v, 2) for k, v in resolved.items()},
            "weights": {k: round(v, 4) for k, v in wmap.items()},
            "imputed_dimensions": imputed,
        }

    # ------------------------------------------------------------------
    # 核心方法 1：产业链景气度
    # ------------------------------------------------------------------

    def calculate_industry_score(
        self,
        industry: IndustryData,
        *,
        weights: IndustryDimensionWeights | None = None,
        graph: nx.DiGraph | None = None,
        centrality: dict[str, dict[str, float]] | None = None,
        warnings: list[str] | None = None,
    ) -> IndustryEvaluationResult:
        """计算六大维度加权景气度，总分 100。

        缺失维度分时，结合图结构与辅助指标做容错推断。
        """
        warnings = warnings if warnings is not None else []
        wmap = (weights or IndustryDimensionWeights()).normalized()
        raw_scores, inferred_flags = self._resolve_industry_dimensions(
            industry, graph=graph, centrality=centrality, warnings=warnings
        )

        details: list[IndustryScoreDetail] = []
        total = 0.0
        for key, weight in wmap.items():
            raw = raw_scores[key]
            weighted = raw * weight
            total += weighted
            details.append(
                IndustryScoreDetail(
                    dimension=key,
                    label=_INDUSTRY_LABELS.get(key, key),
                    raw_score=round(raw, 2),
                    weight=round(weight, 4),
                    weighted_score=round(weighted, 2),
                    inferred=inferred_flags.get(key, False),
                )
            )

        return IndustryEvaluationResult(
            total_score=round(min(100.0, max(0.0, total)), 2),
            dimensions=details,
            graph_metrics={},
        )

    # ------------------------------------------------------------------
    # 核心方法 2：企业分层
    # ------------------------------------------------------------------

    def calculate_corporate_layer(
        self,
        corporate: CorporateData,
        *,
        weights: CorporatePillarWeights | None = None,
        centrality: dict[str, dict[str, float]] | None = None,
        graph: nx.DiGraph | None = None,
        extras: dict[str, Any] | None = None,
        warnings: list[str] | None = None,
    ) -> list[CorporateLayerResult]:
        """综合链上经营(40%)、链上地位(30%)、自身实力(30%)打分并映射分层。"""
        warnings = warnings if warnings is not None else []
        extras = extras or {}
        wmap = (weights or CorporatePillarWeights()).normalized()
        centrality = centrality or {}

        if not corporate.enterprises:
            warnings.append("无企业数据，跳过企业分层评价")
            return []

        # 资产规模归一化基准
        asset_values = [
            e.asset_scale for e in corporate.enterprises if e.asset_scale is not None and e.asset_scale > 0
        ]
        max_asset = max(asset_values) if asset_values else 1.0

        # PageRank 最大归一
        pr_values = [
            centrality.get(e.name, {}).get("pagerank", 0.0) for e in corporate.enterprises
        ]
        max_pr = max(pr_values) if pr_values and max(pr_values) > 0 else 1.0

        results: list[CorporateLayerResult] = []
        insufficient = {
            str(x)
            for x in (extras.get("insufficient_data_enterprises") or [])
            if str(x).strip()
        }
        actions = extras.get("risk_action_by_name") or {}
        if not isinstance(actions, dict):
            actions = {}

        for ent in corporate.enterprises:
            node_c = centrality.get(ent.name, {})
            has_metrics = self._has_observable_metrics(ent)
            # 已有可观测指标时优先打分，不再被历史 insufficient 名单一票否决
            flagged_insufficient = (not has_metrics) and (
                ent.name in insufficient
                or bool((ent.extras or {}).get("insufficient_data"))
                or str(actions.get(ent.name, "")).lower() in {"exclude", "downgrade"}
            )

            # 无真实经营指标：实话实说，不打默认分、不用 0 分伪装边缘层
            if not has_metrics or flagged_insufficient:
                reason = (
                    "数据不足：行研未提供可打分的经营/财务等可观测指标，拒绝给出分层分数，请补证后重评。"
                    if not has_metrics
                    else "数据不足：证据包标记该企业检索结果不可用，拒绝给出分层分数。"
                )
                results.append(
                    CorporateLayerResult(
                        enterprise_id=ent.enterprise_id or ent.name,
                        name=ent.name,
                        total_score=None,
                        layer=CorporateLayer.INSUFFICIENT,
                        scored=False,
                        dimensions=None,
                        pagerank=round(node_c["pagerank"], 6) if "pagerank" in node_c else None,
                        degree_centrality=(
                            round(node_c["degree_centrality"], 4)
                            if "degree_centrality" in node_c
                            else None
                        ),
                        marketing_tags=list(
                            _LAYER_MARKETING_TAGS[CorporateLayer.INSUFFICIENT]
                        ),
                        notes=reason,
                    )
                )
                continue

            perf = self._score_chain_performance(ent)
            position = self._score_chain_position(ent, node_c, max_pr=max_pr, graph=graph)
            strength = self._score_own_strength(ent, max_asset=max_asset)

            total = (
                perf * wmap["chain_performance"]
                + position * wmap["chain_position"]
                + strength * wmap["own_strength"]
            )

            # 风险降权：仅对「有证据 + 有指标」的企业生效
            risk_w = ent.risk_weight
            if "risk_weight_by_name" in extras and isinstance(
                extras["risk_weight_by_name"], dict
            ):
                risk_w = float(extras["risk_weight_by_name"].get(ent.name, risk_w))
            if risk_w <= 0:
                results.append(
                    CorporateLayerResult(
                        enterprise_id=ent.enterprise_id or ent.name,
                        name=ent.name,
                        total_score=None,
                        layer=CorporateLayer.INSUFFICIENT,
                        scored=False,
                        dimensions=CorporateDimensionScores(
                            chain_performance=round(perf, 2),
                            chain_position=round(position, 2),
                            own_strength=round(strength, 2),
                        ),
                        marketing_tags=list(
                            _LAYER_MARKETING_TAGS[CorporateLayer.INSUFFICIENT]
                        ),
                        notes="风险侧建议剔除；本轮不输出伪装低分，请结合证据重评。",
                    )
                )
                continue
            total = total * min(max(risk_w, 0.0), 1.5)
            total = min(100.0, max(0.0, total))

            layer = self._map_layer(total)
            notes_parts: list[str] = []
            if risk_w < 1.0:
                notes_parts.append(f"已应用风险降权系数 {risk_w:.2f}")
            if not node_c:
                notes_parts.append("图中无该节点边，地位分主要依赖自报指标")

            results.append(
                CorporateLayerResult(
                    enterprise_id=ent.enterprise_id or ent.name,
                    name=ent.name,
                    total_score=round(total, 2),
                    layer=layer,
                    scored=True,
                    dimensions=CorporateDimensionScores(
                        chain_performance=round(perf, 2),
                        chain_position=round(position, 2),
                        own_strength=round(strength, 2),
                    ),
                    pagerank=round(node_c["pagerank"], 6) if "pagerank" in node_c else None,
                    degree_centrality=(
                        round(node_c["degree_centrality"], 4)
                        if "degree_centrality" in node_c
                        else None
                    ),
                    marketing_tags=list(_LAYER_MARKETING_TAGS[layer]),
                    notes="；".join(notes_parts),
                )
            )

        results.sort(
            key=lambda r: (r.scored, r.total_score if r.total_score is not None else -1.0),
            reverse=True,
        )
        return results

    @staticmethod
    def _has_observable_metrics(ent: CorporateMetrics) -> bool:
        """是否具备可打分的真实经营/实力指标（默认值不算）。"""
        fields = (
            ent.revenue_growth,
            ent.gross_margin,
            ent.chain_revenue_share,
            ent.order_fulfillment,
            ent.rd_intensity,
            ent.asset_scale,
            ent.solvency,
            ent.tech_barrier,
            ent.supplier_count,
            ent.customer_count,
        )
        return any(v is not None for v in fields)
    # ------------------------------------------------------------------
    # 图构建与中心度（networkx + 交易额权重）
    # ------------------------------------------------------------------

    def _build_weighted_graph(
        self,
        industry: IndustryData,
        corporate: CorporateData,
        warnings: list[str],
    ) -> tuple[nx.DiGraph, dict[str, Any]]:
        G = nx.DiGraph()

        for name in industry.nodes:
            if name:
                G.add_node(str(name))
        for ent in corporate.enterprises:
            if ent.name:
                G.add_node(ent.name)

        edge_count = 0
        amount_missing = 0
        for edge in industry.edges:
            src, tgt = (edge.source or "").strip(), (edge.target or "").strip()
            if not src or not tgt:
                continue
            amount = edge.amount
            if amount is None or amount <= 0:
                # 容错：缺交易额时用 volume，再不行用单位权重 1
                if edge.volume is not None and edge.volume > 0:
                    amount = float(edge.volume)
                else:
                    amount = 1.0
                    amount_missing += 1
            G.add_edge(src, tgt, weight=float(amount), relation=edge.relation or "supply")
            edge_count += 1

        if amount_missing:
            warnings.append(
                f"{amount_missing} 条边缺少有效交易额，已用 volume 或单位权重 1 兜底"
            )
        if edge_count == 0:
            warnings.append("产业链无有效交易边，图中心度将退化为均匀/度指标兜底")

        metrics: dict[str, Any] = {
            "node_count": G.number_of_nodes(),
            "edge_count": G.number_of_edges(),
            "is_weakly_connected": (
                nx.is_weakly_connected(G) if G.number_of_nodes() > 0 and G.number_of_edges() > 0 else False
            ),
            "total_transaction_weight": round(
                sum(d.get("weight", 0.0) for _, _, d in G.edges(data=True)),
                2,
            ),
        }
        return G, metrics

    def _compute_centrality(
        self,
        graph: nx.DiGraph,
        warnings: list[str],
    ) -> dict[str, dict[str, float]]:
        """计算加权 PageRank 与度中心性。"""
        if graph.number_of_nodes() == 0:
            return {}

        try:
            if graph.number_of_edges() > 0:
                try:
                    pagerank = nx.pagerank(graph, weight="weight", alpha=0.85)
                except Exception:
                    # 新版 networkx 可能依赖 scipy/numpy；缺失时用纯 Python 幂迭代
                    pagerank = self._pagerank_python(graph, alpha=0.85)
                    warnings.append(
                        "networkx.pagerank 不可用（可能缺 scipy/numpy），"
                        "已使用纯 Python 交易额加权 PageRank"
                    )
            else:
                pagerank = {n: 1.0 / graph.number_of_nodes() for n in graph.nodes()}
                warnings.append("无边，PageRank 退化为均匀分布")
        except Exception as exc:  # noqa: BLE001 — 图异常时兜底
            warnings.append(f"PageRank 计算失败，回退纯 Python：{exc}")
            pagerank = self._pagerank_python(graph, alpha=0.85)

        try:
            degree = nx.degree_centrality(graph)
        except Exception:
            degree = {n: 0.0 for n in graph.nodes()}

        # 聚类系数（企业协同度）：有向图转无向再算
        clustering: dict[Any, float] = {}
        try:
            if graph.number_of_nodes() > 0:
                undirected = graph.to_undirected()
                clustering = nx.clustering(undirected)
        except Exception:
            clustering = {n: 0.0 for n in graph.nodes()}

        # 加权入度份额（交易额视角的下游重要性）
        in_strength: dict[str, float] = {n: 0.0 for n in graph.nodes()}
        out_strength: dict[str, float] = {n: 0.0 for n in graph.nodes()}
        for u, v, data in graph.edges(data=True):
            w = float(data.get("weight", 1.0))
            out_strength[u] = out_strength.get(u, 0.0) + w
            in_strength[v] = in_strength.get(v, 0.0) + w

        result: dict[str, dict[str, float]] = {}
        for n in graph.nodes():
            result[str(n)] = {
                "pagerank": float(pagerank.get(n, 0.0)),
                "degree_centrality": float(degree.get(n, 0.0)),
                "clustering": float(clustering.get(n, 0.0)),
                "in_strength": float(in_strength.get(n, 0.0)),
                "out_strength": float(out_strength.get(n, 0.0)),
            }
        return result

    @staticmethod
    def _avg_clustering(graph: nx.DiGraph) -> float | None:
        if graph.number_of_nodes() == 0:
            return None
        try:
            return round(float(nx.average_clustering(graph.to_undirected())), 4)
        except Exception:
            return None

    @staticmethod
    def _pagerank_python(
        graph: nx.DiGraph,
        *,
        alpha: float = 0.85,
        max_iter: int = 100,
        tol: float = 1.0e-8,
    ) -> dict[Any, float]:
        """交易额加权 PageRank 的纯 Python 实现（无 numpy 时兜底）。"""
        nodes = list(graph.nodes())
        n = len(nodes)
        if n == 0:
            return {}
        if graph.number_of_edges() == 0:
            return {node: 1.0 / n for node in nodes}

        index = {node: i for i, node in enumerate(nodes)}
        # 出边加权邻接
        out_weight = [0.0] * n
        edges: list[tuple[int, int, float]] = []
        for u, v, data in graph.edges(data=True):
            w = float(data.get("weight", 1.0))
            if w <= 0:
                continue
            ui, vi = index[u], index[v]
            out_weight[ui] += w
            edges.append((ui, vi, w))

        rank = [1.0 / n] * n
        dangling = [i for i, ow in enumerate(out_weight) if ow <= 0]
        teleport = (1.0 - alpha) / n

        for _ in range(max_iter):
            new_rank = [teleport] * n
            dangling_sum = alpha * sum(rank[i] for i in dangling) / n
            for i in range(n):
                new_rank[i] += dangling_sum
            for ui, vi, w in edges:
                if out_weight[ui] > 0:
                    new_rank[vi] += alpha * rank[ui] * (w / out_weight[ui])
            diff = sum(abs(new_rank[i] - rank[i]) for i in range(n))
            rank = new_rank
            if diff < tol:
                break

        return {nodes[i]: rank[i] for i in range(n)}

    # ------------------------------------------------------------------
    # 维度解析与子分算法
    # ------------------------------------------------------------------

    def _resolve_industry_dimensions(
        self,
        industry: IndustryData,
        *,
        graph: nx.DiGraph | None,
        centrality: dict[str, dict[str, float]] | None,
        warnings: list[str],
    ) -> tuple[dict[str, float], dict[str, bool]]:
        dims = industry.dimension_scores or IndustryDimensionScores()
        raw: dict[str, float] = {}
        inferred: dict[str, bool] = {}

        # 1) 断链风险：HHI 越高风险越大 → 得分越低；也可看图连通性
        if dims.break_chain_risk is not None:
            raw["break_chain_risk"] = dims.break_chain_risk
            inferred["break_chain_risk"] = False
        else:
            raw["break_chain_risk"] = self._infer_break_chain(industry, graph)
            inferred["break_chain_risk"] = True
            warnings.append("断链风险维度缺失，已由 HHI/图连通性推断")

        # 2) 供需匹配
        if dims.supply_demand_match is not None:
            raw["supply_demand_match"] = dims.supply_demand_match
            inferred["supply_demand_match"] = False
        else:
            raw["supply_demand_match"] = self._infer_supply_demand(industry)
            inferred["supply_demand_match"] = True
            warnings.append("供需匹配维度缺失，已由产能利用率推断")

        # 3) 价值分配：边权分布均匀度
        if dims.value_distribution is not None:
            raw["value_distribution"] = dims.value_distribution
            inferred["value_distribution"] = False
        else:
            raw["value_distribution"] = self._infer_value_distribution(graph)
            inferred["value_distribution"] = True
            warnings.append("价值分配维度缺失，已由交易额分布推断")

        # 4) 传导效率
        if dims.transmission_efficiency is not None:
            raw["transmission_efficiency"] = dims.transmission_efficiency
            inferred["transmission_efficiency"] = False
        else:
            raw["transmission_efficiency"] = self._infer_transmission(industry, graph)
            inferred["transmission_efficiency"] = True
            warnings.append("传导效率维度缺失，已由库存周转/路径长度推断")

        # 5) 企业协同度：中心度集中 vs 多点协同
        if dims.enterprise_synergy is not None:
            raw["enterprise_synergy"] = dims.enterprise_synergy
            inferred["enterprise_synergy"] = False
        else:
            raw["enterprise_synergy"] = self._infer_synergy(centrality)
            inferred["enterprise_synergy"] = True
            warnings.append("企业协同度维度缺失，已由 PageRank 分布推断")

        # 6) 外部环境
        if dims.external_environment is not None:
            raw["external_environment"] = dims.external_environment
            inferred["external_environment"] = False
        else:
            raw["external_environment"] = (
                float(industry.policy_sentiment)
                if industry.policy_sentiment is not None
                else _DEFAULT_DIM_SCORE
            )
            inferred["external_environment"] = True
            warnings.append("外部环境维度缺失，已用 policy_sentiment 或默认 50")

        return raw, inferred

    @staticmethod
    def _infer_break_chain(industry: IndustryData, graph: nx.DiGraph | None) -> float:
        # HHI 高 → 断链风险高 → 得分低
        if industry.concentration_hhi is not None:
            return max(0.0, min(100.0, (1.0 - industry.concentration_hhi) * 100.0))
        if graph is None or graph.number_of_nodes() == 0:
            return _DEFAULT_DIM_SCORE
        if graph.number_of_edges() == 0:
            return 40.0
        # 弱连通加分；平均度过低扣分
        connected_bonus = 15.0 if nx.is_weakly_connected(graph) else 0.0
        avg_deg = sum(dict(graph.degree()).values()) / max(graph.number_of_nodes(), 1)
        deg_score = min(70.0, avg_deg * 20.0)
        return max(0.0, min(100.0, deg_score + connected_bonus))

    @staticmethod
    def _infer_supply_demand(industry: IndustryData) -> float:
        util = industry.capacity_utilization
        if util is None:
            return _DEFAULT_DIM_SCORE
        # 利用率在 0.7–0.85 最优，过高/过低扣分
        if 0.70 <= util <= 0.85:
            return 90.0 + (0.85 - abs(util - 0.775) / 0.075) * 5.0
        if util < 0.70:
            return max(20.0, util / 0.70 * 75.0)
        # 过高产能紧张
        return max(40.0, 100.0 - (util - 0.85) / 0.15 * 40.0)

    @staticmethod
    def _infer_value_distribution(graph: nx.DiGraph | None) -> float:
        if graph is None or graph.number_of_edges() == 0:
            return _DEFAULT_DIM_SCORE
        # 单边/极少边时 HHI 数学上必然“完美均匀”，属退化图，不给满分
        if graph.number_of_edges() < 2:
            return _DEFAULT_DIM_SCORE
        weights = [float(d.get("weight", 1.0)) for _, _, d in graph.edges(data=True)]
        total = sum(weights)
        if total <= 0:
            return _DEFAULT_DIM_SCORE
        shares = [w / total for w in weights]
        # Herfindahl of edge weights：越均匀越好
        hhi = sum(s * s for s in shares)
        # 边数 n 时均匀 HHI=1/n
        n = len(shares)
        ideal = 1.0 / n
        # 映射：接近 ideal → 高分
        span = max(1e-9, 1.0 - ideal)
        score = (1.0 - (hhi - ideal) / span) * 100.0
        return max(0.0, min(100.0, score))

    @staticmethod
    def _infer_transmission(industry: IndustryData, graph: nx.DiGraph | None) -> float:
        if industry.inventory_turnover is not None:
            # 周转率 4–8 较健康（简化映射）
            t = industry.inventory_turnover
            if t <= 0:
                return 30.0
            return max(0.0, min(100.0, min(t, 12.0) / 12.0 * 100.0))
        if graph is None or graph.number_of_nodes() < 2 or graph.number_of_edges() == 0:
            return _DEFAULT_DIM_SCORE
        # 合成两点一线路径长度恒为 1，会虚高到 100；占位图直接回默认分
        synthetic = bool((industry.extras or {}).get("synthetic_chain_edges"))
        if synthetic or graph.number_of_edges() < 2 or graph.number_of_nodes() < 3:
            return _DEFAULT_DIM_SCORE
        try:
            # 平均最短路径越短，传导越快
            undirected = graph.to_undirected()
            if not nx.is_connected(undirected):
                # 取最大连通分量
                largest = max(nx.connected_components(undirected), key=len)
                undirected = undirected.subgraph(largest).copy()
            if undirected.number_of_nodes() < 2:
                return 45.0
            avg_path = nx.average_shortest_path_length(undirected)
            # 路径 1→100，路径越长分越低
            return max(0.0, min(100.0, 100.0 / max(avg_path, 1.0)))
        except Exception:
            return _DEFAULT_DIM_SCORE

    @staticmethod
    def _infer_synergy(centrality: dict[str, dict[str, float]] | None) -> float:
        if not centrality:
            return _DEFAULT_DIM_SCORE
        prs = [v.get("pagerank", 0.0) for v in centrality.values()]
        if not prs:
            return _DEFAULT_DIM_SCORE
        total = sum(prs) or 1.0
        shares = [p / total for p in prs]
        hhi = sum(s * s for s in shares)
        # 适度集中最好：过散或过垄断都扣分；以 0.15–0.35 为舒适区
        if 0.15 <= hhi <= 0.35:
            pr_score = 85.0
        elif hhi < 0.15:
            pr_score = 60.0 + hhi / 0.15 * 20.0
        else:
            pr_score = max(30.0, 100.0 - (hhi - 0.35) / 0.65 * 70.0)

        # 聚类系数：协同网络越密越好（招行视角：企业协同度）
        clusters = [v.get("clustering", 0.0) for v in centrality.values()]
        avg_c = sum(clusters) / len(clusters) if clusters else 0.0
        cluster_score = max(0.0, min(100.0, avg_c * 100.0))
        return 0.7 * pr_score + 0.3 * cluster_score

    def _score_chain_performance(self, ent: CorporateMetrics) -> float:
        parts: list[float] = []
        if ent.revenue_growth is not None:
            # -20%~+40% → 0–100
            parts.append(self._clamp((ent.revenue_growth + 0.20) / 0.60 * 100.0))
        if ent.gross_margin is not None:
            parts.append(self._clamp(ent.gross_margin / 0.50 * 100.0))
        if ent.chain_revenue_share is not None:
            parts.append(self._clamp(ent.chain_revenue_share * 100.0))
        if ent.order_fulfillment is not None:
            parts.append(self._clamp(ent.order_fulfillment * 100.0))
        return sum(parts) / len(parts) if parts else _DEFAULT_DIM_SCORE

    def _score_chain_position(
        self,
        ent: CorporateMetrics,
        node_c: dict[str, float],
        *,
        max_pr: float,
        graph: nx.DiGraph | None,
    ) -> float:
        parts: list[float] = []

        if "pagerank" in node_c and max_pr > 0:
            parts.append(self._clamp(node_c["pagerank"] / max_pr * 100.0))
        if "degree_centrality" in node_c:
            parts.append(self._clamp(node_c["degree_centrality"] * 100.0))

        if ent.market_share is not None:
            parts.append(self._clamp(ent.market_share / 0.30 * 100.0))

        # 供需连接广度
        link_score_parts: list[float] = []
        if ent.supplier_count is not None:
            link_score_parts.append(min(100.0, ent.supplier_count / 20.0 * 100.0))
        if ent.customer_count is not None:
            link_score_parts.append(min(100.0, ent.customer_count / 20.0 * 100.0))
        if link_score_parts:
            parts.append(sum(link_score_parts) / len(link_score_parts))

        # 图中强度份额
        if graph is not None and node_c:
            strength = node_c.get("in_strength", 0.0) + node_c.get("out_strength", 0.0)
            total_w = sum(
                float(d.get("weight", 0.0)) for _, _, d in graph.edges(data=True)
            )
            if total_w > 0:
                parts.append(self._clamp(strength / total_w * 100.0 * 3))  # 放大头部差异

        return sum(parts) / len(parts) if parts else _DEFAULT_DIM_SCORE

    def _score_own_strength(self, ent: CorporateMetrics, *, max_asset: float) -> float:
        parts: list[float] = []
        if ent.rd_intensity is not None:
            parts.append(self._clamp(ent.rd_intensity / 0.15 * 100.0))
        if ent.asset_scale is not None and max_asset > 0:
            parts.append(self._clamp(ent.asset_scale / max_asset * 100.0))
        if ent.solvency is not None:
            parts.append(self._clamp(ent.solvency * 100.0))
        if ent.tech_barrier is not None:
            parts.append(self._clamp(ent.tech_barrier))
        return sum(parts) / len(parts) if parts else _DEFAULT_DIM_SCORE

    @staticmethod
    def _map_layer(score: float) -> CorporateLayer:
        if score >= 80:
            return CorporateLayer.CORE
        if score >= 60:
            return CorporateLayer.BACKBONE
        if score >= 40:
            return CorporateLayer.BASIC
        return CorporateLayer.EDGE

    @staticmethod
    def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return _DEFAULT_DIM_SCORE
        return max(low, min(high, v))

    # ------------------------------------------------------------------
    # 输入容错
    # ------------------------------------------------------------------

    def _coerce_industry(
        self,
        industry: IndustryData | dict[str, Any],
        warnings: list[str],
    ) -> IndustryData:
        try:
            if isinstance(industry, IndustryData):
                data = industry
            else:
                data = IndustryData.model_validate(industry or {})
        except Exception as exc:
            warnings.append(f"IndustryData 解析失败，使用空壳：{exc}")
            data = IndustryData(industry_chain="未知产业链")

        if not data.industry_chain:
            data.industry_chain = "未知产业链"
            warnings.append("缺少 industry_chain，已填充占位名")
        return data

    def _coerce_corporate(
        self,
        corporate: CorporateData | dict[str, Any] | None,
        industry: IndustryData,
        warnings: list[str],
    ) -> CorporateData:
        if corporate is None:
            # 从链节点生成最小企业壳，便于仅评链时也可跑通
            names = [n for n in industry.nodes if n]
            if names:
                warnings.append("未传入 CorporateData，已用产业链 nodes 生成占位企业")
                return CorporateData(
                    project_id=industry.project_id,
                    industry_chain=industry.industry_chain,
                    enterprises=[CorporateMetrics(name=n) for n in names],
                )
            return CorporateData(
                project_id=industry.project_id,
                industry_chain=industry.industry_chain,
            )
        try:
            if isinstance(corporate, CorporateData):
                data = corporate
            else:
                data = CorporateData.model_validate(corporate)
        except Exception as exc:
            warnings.append(f"CorporateData 解析失败，返回空企业列表：{exc}")
            return CorporateData(
                project_id=industry.project_id,
                industry_chain=industry.industry_chain,
            )
        if not data.industry_chain:
            data.industry_chain = industry.industry_chain
        if not data.project_id:
            data.project_id = industry.project_id
        return data

    def _coerce_weights(
        self,
        weights: WeightsConfig | dict[str, Any] | None,
        warnings: list[str],
    ) -> WeightsConfig:
        if weights is None:
            return self.default_weights
        try:
            if isinstance(weights, WeightsConfig):
                return weights
            return WeightsConfig.model_validate(weights)
        except Exception as exc:
            warnings.append(f"WeightsConfig 无效，回退默认权重：{exc}")
            return self.default_weights

    def _build_analysis_report(
        self,
        industry: IndustryData,
        industry_detail: IndustryEvaluationResult,
        layers: list[CorporateLayerResult],
        centrality: dict[str, dict[str, float]],
        *,
        extras: dict[str, Any],
    ) -> AnalysisReport:
        """Top_Risk_Nodes / High_Value_Targets / System_Alerts（金融因果）。"""
        extras = extras or {}
        chain_metrics = dict(extras.get("chain_metrics") or {})
        if industry.extras:
            for k, v in industry.extras.items():
                chain_metrics.setdefault(k, v)

        dim_scores = {
            d.dimension: d.raw_score for d in industry_detail.dimensions
        }

        # Top_Risk_Nodes：枢纽地位高 + 替代连接少 → 供应/结算断点（对外用金融话术）
        risk_candidates: list[dict[str, Any]] = []
        for name, metrics in centrality.items():
            pr = float(metrics.get("pagerank", 0.0))
            deg = float(metrics.get("degree_centrality", 0.0))
            risk_score = pr * 100.0 * (1.0 - min(deg, 1.0) * 0.5)
            risk_candidates.append(
                {
                    "name": name,
                    "score": round(risk_score, 2),
                    "pagerank": round(pr, 6),
                    "degree_centrality": round(deg, 4),
                    "reason": (
                        "订单/结算枢纽特征明显且可替代路径不足，"
                        "一旦供应或回款中断，相连企业违约传染风险高，建议纳入断链预案"
                        if pr > 0 and deg < 0.4
                        else "链上关键经营节点，需关注大客户/核心供应商集中度与账期弹性"
                    ),
                }
            )
        risk_candidates.sort(key=lambda x: x["score"], reverse=True)
        top_risk = risk_candidates[:3]

        # High_Value_Targets：核心/骨干 + 高 PageRank
        high_value: list[dict[str, Any]] = []
        for c in layers:
            if not c.scored or c.layer in {
                CorporateLayer.EDGE,
                CorporateLayer.INSUFFICIENT,
            }:
                continue
            if c.layer in {CorporateLayer.CORE, CorporateLayer.BACKBONE} or (
                c.total_score is not None and c.total_score >= 60
            ):
                high_value.append(
                    {
                        "name": c.name,
                        "layer": c.layer.value,
                        "score": c.total_score,
                        "pagerank": c.pagerank,
                        "reason": (
                            "链上地位与经营表现兼顾，建议作为优先营销/链主拓展对象"
                            if c.layer == CorporateLayer.CORE
                            else "骨干客群，适合重点培育与场景共建"
                        ),
                    }
                )
        high_value.sort(
            key=lambda x: (x.get("score") is not None, x.get("score") or 0),
            reverse=True,
        )
        high_value = high_value[:8]

        system_alerts = apply_causality_alerts(
            dimension_scores=dim_scores,
            metrics=chain_metrics,
            margin_concentration=chain_metrics.get("margin_concentration"),
            avg_dso_days=chain_metrics.get("avg_dso_days"),
            production_sales_ratio=chain_metrics.get("production_sales_ratio"),
            inventory_turnover=(
                chain_metrics.get("inventory_turnover")
                or industry.inventory_turnover
            ),
        )
        # 清洗阶段预识别的因果线索并入
        for note in extras.get("causality_notes") or []:
            if note and note not in system_alerts:
                system_alerts.append(str(note))

        causality_applied: list[str] = []
        alert_text = "；".join(system_alerts)
        if "传导" in alert_text or "账期" in alert_text or "信贷" in alert_text:
            causality_applied.append("transmission")
        if "利润" in alert_text or "链主" in alert_text:
            causality_applied.append("value_distribution")
        if "经营风险" in alert_text or "供需" in alert_text:
            causality_applied.append("supply_demand")
        if "断链" in alert_text or "支付" in alert_text or "替代" in alert_text:
            causality_applied.append("break_chain")

        return AnalysisReport(
            top_risk_nodes=top_risk,
            high_value_targets=high_value,
            system_alerts=system_alerts,
            causality_applied=causality_applied,
        )

    @staticmethod
    def _build_summary(
        chain_name: str,
        industry_score: float,
        layers: list[CorporateLayerResult],
        warnings: list[str],
        *,
        analysis_report: AnalysisReport | None = None,
    ) -> str:
        counts = {layer: 0 for layer in CorporateLayer}
        for item in layers:
            counts[item.layer] += 1
        _ = warnings  # 容错仅留 JSON 底稿，不进对外摘要
        layer_txt = "、".join(f"{k.value}{v}家" for k, v in counts.items() if v)
        alert_txt = ""
        if analysis_report and analysis_report.system_alerts:
            alert_txt = f"；经营提示：{analysis_report.system_alerts[0]}"
        return (
            f"「{chain_name}」产业链景气偏"
            + (
                "强"
                if industry_score >= 75
                else "稳"
                if industry_score >= 55
                else "弱"
            )
            + f"（综合 {industry_score:.0f} 分）；"
            f"企业分层 {len(layers)} 家"
            + (f"（{layer_txt}）" if layer_txt else "")
            + alert_txt
            + "。"
        )
