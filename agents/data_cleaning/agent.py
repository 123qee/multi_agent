"""数据清理子 Agent。

根据建模六维需求与用户指定的产业链/企业，对行研 EvidencePack 做：
- 字段筛选与噪声丢弃
- 量化指标挖掘（对照 prompts.financial_causality）
- feature_engineer：统一转为 0–1 评分
- 缺失维度相关性补全
输出 CleanedFeaturePack，供 ChainEvaluationAgent 消费。
"""

from __future__ import annotations

import math
import re
from typing import Any

from prompts.financial_causality import (
    CAUSALITY_RULES,
    DIMENSION_METRIC_MAP,
    QUANTITATIVE_METRICS,
)
from schemas.cleaning import (
    CleanedFeaturePack,
    DimensionFeatureHint,
    EnterpriseCleanedProfile,
    QuantitativeFeature,
)
from schemas.project import ProjectInput
from schemas.risk import CostItem, EvidencePack


_MARGIN_KEYS = ("毛利", "利润率", "净利率", "营业利润", "gross_margin", "gross margin")
_UTIL_KEYS = ("产能", "利用率", "产销", "capacity", "utilization", "order")
_TURNOVER_KEYS = ("周转", "库存", "inventory", "turnover", "dso", "dpo", "账期", "应收", "应付")
_SUPPLIER_KEYS = ("供应商", "supplier")
_ASSET_KEYS = ("total_assets", "asset_scale", "总资产", "资产规模")
_RD_KEYS = ("研发", "rd_intensity", "r&d")
_GROWTH_KEYS = ("revenue_growth", "增速", "同比增长")


def _fv_profile(value: Any) -> Any:
    if isinstance(value, dict):
        return value.get("value", value)
    return value


class DataCleaningAgent:
    """行研数据 → 建模特征 的清理与特征工程 Agent。"""

    AGENT_NAME = "data_cleaning"

    def clean(
        self,
        evidence: EvidencePack | dict[str, Any],
        project: ProjectInput | dict[str, Any] | None = None,
    ) -> CleanedFeaturePack:
        """主入口：按建模维度清理行研证据包。"""
        pack = (
            evidence
            if isinstance(evidence, EvidencePack)
            else EvidencePack.model_validate(evidence)
        )
        if project is None:
            proj = ProjectInput(
                project_id=pack.project_id,
                industry_chain=pack.industry_chain,
                sample_enterprises=list(pack.sample_enterprises or []),
            )
        elif isinstance(project, ProjectInput):
            proj = project
        else:
            proj = ProjectInput.model_validate(project)

        chain = proj.industry_chain or pack.industry_chain
        wanted = self._resolve_enterprises(proj, pack)
        imputation_log: list[str] = []
        dropped: list[str] = []
        gaps: list[str] = []

        # 1) 按目标企业过滤成本/处罚等，丢弃无关噪声
        cost_kept, cost_drop_n = self._filter_cost_data(pack.cost_data, wanted, chain)
        if cost_drop_n:
            dropped.append(f"丢弃与目标企业/产业链无关的成本记录 {cost_drop_n} 条")

        # 2) 企业画像
        enterprises = self._build_enterprise_profiles(
            pack, wanted, cost_kept, gaps
        )

        # 3) 挖掘量化指标 + 特征工程
        features, chain_metrics = self._mine_and_engineer(
            pack,
            enterprises,
            cost_kept,
            chain,
            imputation_log,
            gaps,
        )

        # 4) 六维 hint（含缺失补全）
        dimension_hints = self._build_dimension_hints(
            features, chain_metrics, pack, enterprises, imputation_log
        )

        # 5) 因果线索（清洗阶段预识别，建模侧再正式出 System_Alerts）
        causality_notes = self._preview_causality(chain_metrics, dimension_hints)

        summary = (
            f"「{chain}」数据清理完成：企业 {len(enterprises)} 家，"
            f"量化特征 {len(features)} 条，维度 hint {len(dimension_hints)} 项；"
            f"补全记录 {len(imputation_log)} 条。"
        )

        return CleanedFeaturePack(
            project_id=proj.project_id or pack.project_id,
            industry_chain=chain,
            sample_enterprises=wanted,
            features=features,
            dimension_hints=dimension_hints,
            enterprises=enterprises,
            chain_metrics=chain_metrics,
            imputation_log=imputation_log,
            dropped_fields=dropped,
            data_gaps=gaps,
            causality_notes=causality_notes,
            evidence_digest={
                "enterprise_count": len(pack.enterprises or []),
                "cost_rows_kept": len(cost_kept),
                "litigation_count": len(pack.litigation_penalties or []),
                "regulation_count": len(pack.regulations or []),
                "research_package_count": (pack.extras or {}).get(
                    "research_package_count"
                ),
                "insufficient_data_enterprises": [
                    e.name
                    for e in enterprises
                    if e.insufficient_data
                ],
            },
            summary=summary,
        )

    def feature_engineer(
        self,
        raw_values: dict[str, float | None],
        *,
        metric_key: str,
    ) -> dict[str, float | None]:
        """将原始指标统一映射为 0–1 评分量表。

        对外暴露的标准化接口，供单测与建模侧复用。
        """
        out: dict[str, float | None] = {}
        for entity, value in raw_values.items():
            out[entity] = self._normalize_metric(metric_key, value)
        return out

    # ------------------------------------------------------------------
    # 企业与成本过滤
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_enterprises(project: ProjectInput, pack: EvidencePack) -> list[str]:
        names: list[str] = []
        for n in project.sample_enterprises or []:
            if n and n not in names:
                names.append(n)
        for e in pack.enterprises or []:
            if e.name and e.name not in names:
                names.append(e.name)
        for n in pack.sample_enterprises or []:
            if n and n not in names:
                names.append(n)
        return names

    @staticmethod
    def _filter_cost_data(
        costs: list[CostItem],
        wanted: list[str],
        chain: str,
    ) -> tuple[list[CostItem], int]:
        if not costs:
            return [], 0
        wanted_set = set(wanted)
        kept: list[CostItem] = []
        dropped = 0
        for c in costs:
            entity = (c.entity or "").strip()
            if not entity:
                dropped += 1
                continue
            # 保留：命中目标企业、产业链名、或无企业名单时的全量（链级指标）
            if (
                entity in wanted_set
                or entity == chain
                or chain in entity
                or (not wanted_set and True)
            ):
                kept.append(c)
            else:
                # 模糊包含企业名
                if any(w in entity or entity in w for w in wanted_set):
                    kept.append(c)
                else:
                    dropped += 1
        return kept, dropped

    def _build_enterprise_profiles(
        self,
        pack: EvidencePack,
        wanted: list[str],
        costs: list[CostItem],
        gaps: list[str],
    ) -> list[EnterpriseCleanedProfile]:
        insufficient = {
            str(x)
            for x in ((pack.extras or {}).get("insufficient_data_enterprises") or [])
            if str(x).strip()
        }
        by_name = {e.name: e for e in (pack.enterprises or []) if e.name}
        profiles: list[EnterpriseCleanedProfile] = []

        for name in wanted:
            base = by_name.get(name)
            ent_costs = [c for c in costs if self._entity_match(c.entity, name)]
            profile = EnterpriseCleanedProfile(
                name=name,
                enterprise_id=(base.enterprise_id if base else "") or name,
                chain_segments=list(base.chain_segments) if base else [],
                insufficient_data=(
                    name in insufficient
                    or (base is not None and "数据不足" in (base.notes or ""))
                ),
            )
            self._fill_from_costs(profile, ent_costs)
            self._fill_from_research_extras(profile, pack, name)
            if self._has_any_metric(profile):
                profile.insufficient_data = False
            else:
                gaps.append(f"{name}: 缺少可建模的经营/财务字段")
                profile.insufficient_data = True
            profiles.append(profile)
        return profiles

    @staticmethod
    def _entity_match(entity: str, name: str) -> bool:
        e, n = (entity or "").strip(), (name or "").strip()
        if not e or not n:
            return False
        return e == n or n in e or e in n

    def _fill_from_costs(
        self, profile: EnterpriseCleanedProfile, costs: list[CostItem]
    ) -> None:
        for c in costs:
            metric = (c.metric or "").lower().strip()
            raw_metric = c.metric or ""
            val = c.value
            if val is None:
                continue
            # 精确指标名优先，避免 revenue/asset 被增速/毛利关键词误伤
            if metric == "revenue_growth":
                profile.revenue_growth = val / 100.0 if abs(val) > 1.0 else val
            elif metric == "gross_margin":
                profile.gross_margin = val / 100.0 if val > 1.0 else val
            elif metric == "solvency":
                profile.solvency = val / 100.0 if val > 1.0 else val
            elif metric in {"asset_scale", "total_assets", "total_assets_2025"}:
                profile.asset_scale = float(val)
            elif metric == "rd_intensity":
                profile.rd_intensity = val / 100.0 if val > 1.0 else val
            elif metric == "debt_ratio" and profile.solvency is None:
                ratio = val / 100.0 if val > 1.0 else val
                profile.solvency = max(0.0, min(1.0, 1.0 - ratio))
            elif any(k in raw_metric or k in metric for k in _MARGIN_KEYS):
                profile.gross_margin = val / 100.0 if val > 1.0 else val
            elif any(k in raw_metric or k in metric for k in _GROWTH_KEYS):
                profile.revenue_growth = val / 100.0 if abs(val) > 1.0 else val
            elif any(k in raw_metric or k in metric for k in _RD_KEYS):
                profile.rd_intensity = val / 100.0 if val > 1.0 else val
            elif any(k in raw_metric or k in metric for k in _ASSET_KEYS):
                profile.asset_scale = float(val)
            elif "dso" in metric or "应收" in raw_metric:
                profile.dso_days = float(val)
            elif "dpo" in metric or "应付" in raw_metric:
                profile.dpo_days = float(val)
            elif any(k in raw_metric or k in metric for k in _UTIL_KEYS):
                profile.production_sales_ratio = val / 100.0 if val > 1.5 else val
            elif any(k in raw_metric or k in metric for k in _SUPPLIER_KEYS):
                try:
                    profile.supplier_count = int(val)
                except (TypeError, ValueError):
                    pass

    def _fill_from_research_extras(
        self,
        profile: EnterpriseCleanedProfile,
        pack: EvidencePack,
        name: str,
    ) -> None:
        """从 research_packages / settlement_metrics 等 extras 抽取。"""
        packages = (pack.extras or {}).get("research_packages") or []
        if not isinstance(packages, list):
            return
        for pkg in packages:
            if not isinstance(pkg, dict):
                continue
            identity = pkg.get("subject_identity") or {}
            if isinstance(identity, dict):
                subj = (
                    identity.get("subject")
                    or identity.get("name")
                    or identity.get("display_name")
                )
            else:
                subj = pkg.get("subject")
            if subj and not self._entity_match(str(subj), name):
                # 行业级 package 也可贡献链级，跳过企业字段
                continue
            settle = pkg.get("settlement_metrics") or {}
            if isinstance(settle, dict):
                if profile.dso_days is None and settle.get("dso_days") is not None:
                    profile.dso_days = float(settle["dso_days"])
                if profile.dpo_days is None and settle.get("dpo_days") is not None:
                    profile.dpo_days = float(settle["dpo_days"])
                if profile.demand_deposit_retention is None and settle.get(
                    "demand_deposit_retention"
                ) is not None:
                    profile.demand_deposit_retention = float(
                        settle["demand_deposit_retention"]
                    )
            profile_blob = pkg.get("company_profile") or {}
            if isinstance(profile_blob, dict):
                if profile.gross_margin is None and profile_blob.get("gross_margin") is not None:
                    gm = float(_fv_profile(profile_blob["gross_margin"]))
                    profile.gross_margin = gm / 100.0 if gm > 1.0 else gm
                if profile.revenue_growth is None and profile_blob.get("revenue_growth") is not None:
                    rg = float(_fv_profile(profile_blob["revenue_growth"]))
                    profile.revenue_growth = rg / 100.0 if abs(rg) > 1.0 else rg
                if profile.asset_scale is None:
                    for key in ("asset_scale", "total_assets_2025", "total_assets"):
                        if profile_blob.get(key) is None:
                            continue
                        profile.asset_scale = float(_fv_profile(profile_blob[key]))
                        break
                if profile.solvency is None and profile_blob.get("solvency") is not None:
                    sv = float(_fv_profile(profile_blob["solvency"]))
                    profile.solvency = sv / 100.0 if sv > 1.0 else sv
                if profile.supplier_count is None and profile_blob.get("supplier_count") is not None:
                    profile.supplier_count = int(profile_blob["supplier_count"])
                if profile.customer_count is None and profile_blob.get("customer_count") is not None:
                    profile.customer_count = int(profile_blob["customer_count"])
                if profile.tech_barrier is None and profile_blob.get("tech_barrier") is not None:
                    tb = float(profile_blob["tech_barrier"])
                    profile.tech_barrier = tb if tb <= 100 else min(100.0, tb)
    @staticmethod
    def _has_any_metric(p: EnterpriseCleanedProfile) -> bool:
        return any(
            v is not None
            for v in (
                p.revenue_growth,
                p.gross_margin,
                p.supplier_count,
                p.customer_count,
                p.rd_intensity,
                p.asset_scale,
                p.solvency,
                p.tech_barrier,
                p.market_share,
                p.dso_days,
                p.dpo_days,
                p.substitution_index,
                p.production_sales_ratio,
                p.demand_deposit_retention,
            )
        )

    # ------------------------------------------------------------------
    # 指标挖掘 + 特征工程
    # ------------------------------------------------------------------

    def _mine_and_engineer(
        self,
        pack: EvidencePack,
        enterprises: list[EnterpriseCleanedProfile],
        costs: list[CostItem],
        chain: str,
        imputation_log: list[str],
        gaps: list[str],
    ) -> tuple[list[QuantitativeFeature], dict[str, Any]]:
        features: list[QuantitativeFeature] = []
        chain_metrics: dict[str, Any] = {}

        # --- 替代性系数（断链）---
        sub_scores: list[float] = []
        for ent in enterprises:
            uniqueness = 1.0
            if ent.tech_barrier is not None:
                uniqueness = max(0.1, min(1.0, ent.tech_barrier / 100.0))
            n_sup = ent.supplier_count if ent.supplier_count is not None else None
            if n_sup is None or n_sup <= 0:
                # 缺失时用弱先验，避免假高风险
                raw_sub = None
                score_01 = None
                inferred = True
                imputation_log.append(
                    f"{ent.name}: 缺供应商数量，substitution_index 暂不硬编码高风险"
                )
            else:
                raw_sub = 1.0 / (max(n_sup, 1) * max(uniqueness, 0.05))
                # 映射：系数越高风险越高 → score_01 表示安全度
                score_01 = self._normalize_metric("substitution_index", raw_sub)
                inferred = False
                ent.substitution_index = raw_sub
                if score_01 is not None:
                    ent.features_01["substitution_index"] = score_01
                    sub_scores.append(score_01)

            meta = QUANTITATIVE_METRICS["substitution_index"]
            features.append(
                QuantitativeFeature(
                    metric_key=meta.key,
                    metric_name=meta.name,
                    dimension=meta.dimension,
                    entity=ent.name,
                    raw_value=raw_sub,
                    score_01=score_01,
                    inferred=inferred,
                    source="enterprise_profile",
                    notes=meta.business_logic,
                )
            )
        if sub_scores:
            chain_metrics["avg_break_chain_safety_01"] = sum(sub_scores) / len(sub_scores)
            chain_metrics["max_substitution_index"] = max(
                (e.substitution_index for e in enterprises if e.substitution_index),
                default=None,
            )

        # --- DSO/DPO（传导效率）---
        dso_list = [e.dso_days for e in enterprises if e.dso_days is not None]
        for ent in enterprises:
            meta = QUANTITATIVE_METRICS["dso_dpo_days"]
            raw = ent.dso_days
            score_01 = self._normalize_metric("dso_dpo_days", raw) if raw is not None else None
            if score_01 is not None:
                ent.features_01["dso_dpo_days"] = score_01
            features.append(
                QuantitativeFeature(
                    metric_key=meta.key,
                    metric_name=meta.name,
                    dimension=meta.dimension,
                    entity=ent.name,
                    raw_value=raw,
                    unit="days",
                    score_01=score_01,
                    inferred=raw is None,
                    source="settlement_or_cost",
                    notes=meta.business_logic,
                )
            )
        if dso_list:
            chain_metrics["avg_dso_days"] = sum(dso_list) / len(dso_list)
        else:
            gaps.append("整链缺少 DSO/账期数据，传导效率将依赖图路径或默认补全")

        # --- 利润率离散度（价值分配）---
        margins = [
            e.gross_margin for e in enterprises if e.gross_margin is not None
        ]
        # 也从链级 cost 抽利润率
        for c in costs:
            if any(k in (c.metric or "") for k in _MARGIN_KEYS) and c.value is not None:
                v = c.value / 100.0 if c.value > 1.0 else c.value
                margins.append(v)
        meta = QUANTITATIVE_METRICS["margin_dispersion"]
        if len(margins) >= 2:
            mean = sum(margins) / len(margins)
            var = sum((m - mean) ** 2 for m in margins) / len(margins)
            disp = math.sqrt(var)
            # 集中度：最大利润占比近似
            total_pos = sum(max(m, 0.0) for m in margins) or 1.0
            concentration = max(margins) / total_pos if margins else None
            score_01 = self._normalize_metric("margin_dispersion", disp)
            chain_metrics["margin_dispersion"] = disp
            chain_metrics["margin_concentration"] = concentration
            features.append(
                QuantitativeFeature(
                    metric_key=meta.key,
                    metric_name=meta.name,
                    dimension=meta.dimension,
                    entity=chain,
                    raw_value=disp,
                    score_01=score_01,
                    inferred=False,
                    source="cost_and_profiles",
                    notes=meta.business_logic,
                )
            )
        else:
            gaps.append("利润率样本不足，价值分配离散度无法直接计算")
            imputation_log.append("价值分配：利润率样本<2，将在维度补全阶段用交易边均匀度推断")

        # --- 产销比（供需）---
        psr_vals = [
            e.production_sales_ratio
            for e in enterprises
            if e.production_sales_ratio is not None
        ]
        # 从 cost 再挖产能利用率
        for c in costs:
            if any(k in (c.metric or "").lower() for k in ("产能", "利用率", "util")):
                if c.value is not None:
                    psr_vals.append(c.value / 100.0 if c.value > 1.5 else float(c.value))
        meta = QUANTITATIVE_METRICS["production_sales_ratio"]
        if psr_vals:
            avg_psr = sum(psr_vals) / len(psr_vals)
            chain_metrics["production_sales_ratio"] = avg_psr
            score_01 = self._normalize_metric("production_sales_ratio", avg_psr)
            features.append(
                QuantitativeFeature(
                    metric_key=meta.key,
                    metric_name=meta.name,
                    dimension=meta.dimension,
                    entity=chain,
                    raw_value=avg_psr,
                    score_01=score_01,
                    inferred=False,
                    source="capacity_or_orders",
                    notes=meta.business_logic,
                )
            )
        else:
            gaps.append("缺少产销比/产能利用率，供需匹配将补全")

        # --- 活期沉淀（资金池价值，企业级）---
        meta = QUANTITATIVE_METRICS["demand_deposit_retention"]
        for ent in enterprises:
            raw = ent.demand_deposit_retention
            score_01 = (
                self._normalize_metric("demand_deposit_retention", raw)
                if raw is not None
                else None
            )
            if score_01 is not None:
                ent.features_01["demand_deposit_retention"] = score_01
            features.append(
                QuantitativeFeature(
                    metric_key=meta.key,
                    metric_name=meta.name,
                    dimension=meta.dimension,
                    entity=ent.name,
                    raw_value=raw,
                    score_01=score_01,
                    inferred=raw is None,
                    source="settlement_metrics",
                    notes=meta.business_logic,
                )
            )

        # 库存周转：从 cost 挖
        for c in costs:
            if any(k in (c.metric or "") for k in _TURNOVER_KEYS) and c.value is not None:
                if "库存" in (c.metric or "") or "turnover" in (c.metric or "").lower():
                    chain_metrics["inventory_turnover"] = float(c.value)
                    break

        # 政策情绪：从 extras 粗提
        sentiment = self._extract_policy_sentiment(pack)
        if sentiment is not None:
            chain_metrics["policy_sentiment"] = sentiment

        return features, chain_metrics

    @staticmethod
    def _normalize_metric(metric_key: str, value: float | None) -> float | None:
        """原始值 → 0–1（越高越好/越安全）。"""
        if value is None:
            return None
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None

        if metric_key == "substitution_index":
            # 高替代性系数 = 高断链风险 → 安全分低；典型区间 [0, 2]
            return max(0.0, min(1.0, 1.0 - min(v, 2.0) / 2.0))

        if metric_key == "dso_dpo_days":
            # 账期 30 天优，120 天差（现金流紧缩）
            if v <= 30:
                return 1.0
            if v >= 120:
                return 0.15
            return max(0.15, 1.0 - (v - 30) / 90.0 * 0.85)

        if metric_key == "margin_dispersion":
            # 离散度过高不好（利润截留）；0–0.25 映射
            return max(0.0, min(1.0, 1.0 - min(v, 0.25) / 0.25))

        if metric_key == "production_sales_ratio":
            # 0.8–1.0 最优；<0.8 去库存；>1.0 需求过剩（仍可接受但偏紧张）
            if 0.80 <= v <= 1.05:
                return 0.85 + min(0.15, (1.05 - abs(v - 0.925)) * 0.5)
            if v < 0.80:
                return max(0.2, v / 0.80 * 0.7)
            return max(0.4, 1.0 - (v - 1.05) / 0.5 * 0.4)

        if metric_key == "demand_deposit_retention":
            return max(0.0, min(1.0, v if v <= 1.0 else 1.0))

        if metric_key == "weighted_pagerank":
            return max(0.0, min(1.0, v))

        return max(0.0, min(1.0, v if v <= 1.0 else v / 100.0))

    @staticmethod
    def _extract_policy_sentiment(pack: EvidencePack) -> float | None:
        extras = pack.extras or {}
        if "policy_sentiment" in extras:
            try:
                return float(extras["policy_sentiment"])
            except (TypeError, ValueError):
                pass
        # 法规条数粗代理：有政策覆盖略偏正，但封顶中性偏上
        n_reg = len(pack.regulations or [])
        if n_reg > 0:
            return min(70.0, 50.0 + n_reg * 3.0)
        text = str(extras.get("executive_summary") or extras.get("summary") or "")
        if re.search(r"利好|支持|鼓励|景气|复苏", text):
            return 65.0
        if re.search(r"收紧|制裁|管制|下行|萎缩", text):
            return 40.0
        return None

    # ------------------------------------------------------------------
    # 六维 hint + 缺失补全
    # ------------------------------------------------------------------

    def _build_dimension_hints(
        self,
        features: list[QuantitativeFeature],
        chain_metrics: dict[str, Any],
        pack: EvidencePack,
        enterprises: list[EnterpriseCleanedProfile],
        imputation_log: list[str],
    ) -> list[DimensionFeatureHint]:
        by_dim: dict[str, list[QuantitativeFeature]] = {}
        for f in features:
            if f.dimension:
                by_dim.setdefault(f.dimension, []).append(f)

        hints: list[DimensionFeatureHint] = []

        # break_chain_risk
        hints.append(
            self._hint_from_features(
                "break_chain_risk",
                by_dim.get("break_chain_risk", []),
                chain_metrics,
                imputation_log,
                fallback=None,
            )
        )

        # supply_demand_match
        hints.append(
            self._hint_from_features(
                "supply_demand_match",
                by_dim.get("supply_demand_match", []),
                chain_metrics,
                imputation_log,
                fallback=None,
            )
        )

        # value_distribution
        hints.append(
            self._hint_from_features(
                "value_distribution",
                by_dim.get("value_distribution", []),
                chain_metrics,
                imputation_log,
                fallback=None,
            )
        )

        # transmission_efficiency
        hints.append(
            self._hint_from_features(
                "transmission_efficiency",
                by_dim.get("transmission_efficiency", []),
                chain_metrics,
                imputation_log,
                fallback=None,
            )
        )

        # enterprise_synergy：清洗阶段无图，标记待建模；用企业覆盖度弱先验
        covered = sum(1 for e in enterprises if not e.insufficient_data)
        total = max(len(enterprises), 1)
        syn_fallback = 40.0 + 40.0 * (covered / total)
        hints.append(
            DimensionFeatureHint(
                dimension="enterprise_synergy",
                score_0_100=round(syn_fallback, 2),
                confidence=0.35,
                inferred=True,
                supporting_metrics=["weighted_pagerank"],
                notes="清洗阶段无交易图，协同度由建模 PageRank/聚类系数覆盖；此处为样本覆盖弱先验",
            )
        )
        imputation_log.append(
            "企业协同度：无交易图，已用样本覆盖率弱先验；建模将以 PageRank 覆盖"
        )

        # external_environment
        pol = chain_metrics.get("policy_sentiment")
        if pol is not None:
            hints.append(
                DimensionFeatureHint(
                    dimension="external_environment",
                    score_0_100=float(pol),
                    confidence=0.6,
                    inferred=False,
                    supporting_metrics=[],
                    notes="政策/舆情情绪",
                )
            )
        else:
            # 用其他维度均值补全
            known = [
                h.score_0_100
                for h in hints
                if h.score_0_100 is not None and h.dimension != "external_environment"
            ]
            fill = sum(known) / len(known) if known else 50.0
            hints.append(
                DimensionFeatureHint(
                    dimension="external_environment",
                    score_0_100=round(fill, 2),
                    confidence=0.3,
                    inferred=True,
                    supporting_metrics=[],
                    notes="外部环境缺失，已用其余维度相关性均值补全",
                )
            )
            imputation_log.append(
                f"外部环境缺失，用其余维度均值 {fill:.1f} 补全（交易对手/链内关联代理）"
            )

        # 对仍缺失的维度：用已有维度均值补全
        for h in hints:
            if h.score_0_100 is None:
                known = [
                    x.score_0_100
                    for x in hints
                    if x.score_0_100 is not None and x.dimension != h.dimension
                ]
                fill = sum(known) / len(known) if known else 50.0
                h.score_0_100 = round(fill, 2)
                h.inferred = True
                h.confidence = min(h.confidence, 0.35)
                h.notes = (h.notes + "；" if h.notes else "") + f"缺失已用相关维度均值 {fill:.1f} 补全"
                imputation_log.append(f"{h.dimension} 缺失，相关维度均值补全 → {fill:.1f}")

        return hints

    def _hint_from_features(
        self,
        dimension: str,
        feats: list[QuantitativeFeature],
        chain_metrics: dict[str, Any],
        imputation_log: list[str],
        fallback: float | None,
    ) -> DimensionFeatureHint:
        scores = [f.score_01 for f in feats if f.score_01 is not None]
        supporting = list(
            {f.metric_key for f in feats if f.score_01 is not None}
            | set(DIMENSION_METRIC_MAP.get(dimension, ()))
        )
        if scores:
            avg01 = sum(scores) / len(scores)
            return DimensionFeatureHint(
                dimension=dimension,
                score_0_100=round(avg01 * 100.0, 2),
                confidence=0.75 if not any(f.inferred for f in feats) else 0.55,
                inferred=any(f.inferred for f in feats),
                supporting_metrics=supporting,
                notes="由量化特征聚合",
            )
        # 特殊：传导可用 inventory_turnover
        if dimension == "transmission_efficiency":
            turn = chain_metrics.get("inventory_turnover")
            if isinstance(turn, (int, float)) and turn > 0:
                score = max(0.0, min(100.0, min(float(turn), 12.0) / 12.0 * 100.0))
                imputation_log.append(
                    f"传导效率：无 DSO，已用库存周转 {turn} 代理"
                )
                return DimensionFeatureHint(
                    dimension=dimension,
                    score_0_100=round(score, 2),
                    confidence=0.5,
                    inferred=True,
                    supporting_metrics=["inventory_turnover"],
                    notes="DSO 缺失，库存周转代理",
                )
        if dimension == "supply_demand_match":
            psr = chain_metrics.get("production_sales_ratio")
            if isinstance(psr, (int, float)):
                s01 = self._normalize_metric("production_sales_ratio", float(psr))
                if s01 is not None:
                    return DimensionFeatureHint(
                        dimension=dimension,
                        score_0_100=round(s01 * 100.0, 2),
                        confidence=0.65,
                        inferred=False,
                        supporting_metrics=["production_sales_ratio"],
                        notes="产销比映射",
                    )
        return DimensionFeatureHint(
            dimension=dimension,
            score_0_100=fallback,
            confidence=0.25,
            inferred=True,
            supporting_metrics=supporting,
            notes="观测不足，待补全",
        )

    @staticmethod
    def _preview_causality(
        chain_metrics: dict[str, Any],
        hints: list[DimensionFeatureHint],
    ) -> list[str]:
        notes: list[str] = []
        dim_scores = {
            h.dimension: h.score_0_100
            for h in hints
            if h.score_0_100 is not None
        }
        dso = chain_metrics.get("avg_dso_days")
        if isinstance(dso, (int, float)) and dso >= 90:
            notes.append(CAUSALITY_RULES["transmission"].cause)
        conc = chain_metrics.get("margin_concentration")
        if isinstance(conc, (int, float)) and conc >= 0.70:
            notes.append(CAUSALITY_RULES["value_distribution"].cause)
        psr = chain_metrics.get("production_sales_ratio")
        turn = chain_metrics.get("inventory_turnover")
        if (
            isinstance(psr, (int, float))
            and psr < 0.80
            and isinstance(turn, (int, float))
            and turn < 4
        ):
            notes.append(CAUSALITY_RULES["supply_demand"].cause)
        sub = chain_metrics.get("max_substitution_index")
        if isinstance(sub, (int, float)) and sub >= 0.5:
            notes.append(CAUSALITY_RULES["break_chain"].cause)
        # 维度分过低也记线索
        if dim_scores.get("transmission_efficiency", 100) < 45:
            notes.append("传导效率维度偏低（现金流视角预警）")
        if dim_scores.get("break_chain_risk", 100) < 40:
            notes.append("断链安全分偏低（韧性视角预警）")
        return list(dict.fromkeys(notes))  # 去重保序
