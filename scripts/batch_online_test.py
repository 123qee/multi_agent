#!/usr/bin/env python3
"""批量在线测试：10 个问题案例 → 汇总分数 / 数据源 / 推断链。"""

from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.orchestrator import OrchestratorAgent

QUESTIONS: list[dict[str, str]] = [
    {
        "id": "Q01",
        "question": "请评估半导体产业链景气度，并对中芯国际、北方华创做企业分层",
        "focus": "半导体 / 制造+设备",
    },
    {
        "id": "Q02",
        "question": "新能源汽车产业链当前景气如何？请对比亚迪、宁德时代做企业分层评价",
        "focus": "新能源车 / 整车+电池",
    },
    {
        "id": "Q03",
        "question": "请分析光伏产业链景气度与风险，样本企业：隆基绿能、通威股份",
        "focus": "光伏 / 硅片+硅料",
    },
    {
        "id": "Q04",
        "question": "锂电池产业链景气度评估，并对赣锋锂业、天齐锂业做分层",
        "focus": "锂电上游 / 锂资源",
    },
    {
        "id": "Q05",
        "question": "请评估钢铁产业链景气度，样本企业：宝钢股份、河钢股份",
        "focus": "钢铁 / 传统周期",
    },
    {
        "id": "Q06",
        "question": "人工智能算力产业链景气如何？请对寒武纪、海光信息做企业分层",
        "focus": "AI算力 / 芯片",
    },
    {
        "id": "Q07",
        "question": "请评估医药产业链景气度与合规风险，样本企业：恒瑞医药、药明康德",
        "focus": "医药 / 创新药+CXO",
    },
    {
        "id": "Q08",
        "question": "稀土永磁产业链景气度分析，并对北方稀土、金力永磁做企业分层",
        "focus": "稀土永磁 / 资源+磁材",
    },
    {
        "id": "Q09",
        "question": "请评估消费电子产业链景气度，样本企业：立讯精密、歌尔股份",
        "focus": "消费电子 / 精密制造",
    },
    {
        "id": "Q10",
        "question": "储能产业链当前景气度如何？请对阳光电源、亿纬锂能做分层评价",
        "focus": "储能 / 逆变器+电池",
    },
]


def _safe_get(d: dict | None, *keys, default=None):
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return default if cur is None else cur


def extract_case(result: dict, meta: dict) -> dict:
    """从完整 result 抽取分数、数据与因果链所需字段。"""
    evaluation = result.get("evaluation") or {}
    industry_detail = evaluation.get("industry_detail") or {}
    dimensions = industry_detail.get("dimensions") or []
    graph_metrics = industry_detail.get("graph_metrics") or {}

    evidence = result.get("evidence_pack") or {}
    extras = evidence.get("extras") or {}
    enterprises = evidence.get("enterprises") or []
    regulations = evidence.get("regulations") or []
    events = evidence.get("events") or []
    indicators = evidence.get("indicators") or evidence.get("industry_indicators") or []

    risk = result.get("risk_audit") or {}
    annotations = risk.get("annotations") or []
    gaps = risk.get("blocking_gaps") or risk.get("gaps") or []

    # 数据源线索
    sources_hit: list[str] = []
    for key in ("sources_used", "source", "research_source", "queried_sources", "data_sources"):
        val = extras.get(key)
        if isinstance(val, list):
            sources_hit.extend(str(x) for x in val)
        elif isinstance(val, str) and val:
            sources_hit.append(val)
    # 企业级来源
    for ent in enterprises:
        for s in (ent.get("sources") or []):
            if isinstance(s, dict):
                sources_hit.append(s.get("name") or s.get("url") or str(s))
            else:
                sources_hit.append(str(s))
        for metric in (ent.get("metrics") or ent.get("financials") or []):
            if isinstance(metric, dict) and metric.get("source"):
                sources_hit.append(str(metric["source"]))

    # 指标观测值
    observed_metrics: dict = {
        "capacity_utilization": _safe_get(evidence, "capacity_utilization")
        or _safe_get(extras, "capacity_utilization"),
        "concentration_hhi": _safe_get(evidence, "concentration_hhi")
        or _safe_get(extras, "concentration_hhi"),
        "inventory_turnover": _safe_get(evidence, "inventory_turnover")
        or _safe_get(extras, "inventory_turnover"),
        "policy_sentiment": _safe_get(evidence, "policy_sentiment")
        or _safe_get(extras, "policy_sentiment"),
        "enterprise_count": len(enterprises),
        "regulation_count": len(regulations),
        "event_count": len(events),
        "indicator_count": len(indicators) if isinstance(indicators, list) else 0,
        "research_status": extras.get("research_status") or extras.get("status"),
        "research_source": extras.get("source") or extras.get("research_source"),
    }

    # 企业可打分字段覆盖
    enterprise_fields: list[dict] = []
    for ent in enterprises:
        fields_present = []
        for f in (
            "revenue_growth",
            "gross_margin",
            "chain_revenue_share",
            "order_fulfillment",
            "market_share",
            "rd_intensity",
            "asset_scale",
            "solvency",
        ):
            if ent.get(f) is not None:
                fields_present.append(f)
        # nested metrics
        metrics = ent.get("metrics") or {}
        if isinstance(metrics, dict):
            for f, v in metrics.items():
                if v is not None and f not in fields_present:
                    fields_present.append(f)
        enterprise_fields.append(
            {
                "name": ent.get("name") or ent.get("enterprise_name"),
                "fields_present": fields_present,
            }
        )

    layers = evaluation.get("corporate_layers") or result.get("corporate_layers") or []

    return {
        "id": meta["id"],
        "focus": meta["focus"],
        "question": meta["question"],
        "run_id": result.get("run_id"),
        "industry_chain": _safe_get(result, "project", "industry_chain")
        or evaluation.get("industry_chain"),
        "sample_enterprises": _safe_get(result, "project", "sample_enterprises") or [],
        "industry_score": result.get("industry_score") or evaluation.get("industry_score"),
        "chain_risk_score": result.get("chain_risk_score")
        or risk.get("chain_risk_score")
        or risk.get("overall_score"),
        "risk_action": risk.get("action_recommendation") or risk.get("recommended_action"),
        "risk_weight": risk.get("risk_weight_suggestion") or risk.get("suggested_risk_weight"),
        "risk_confidence": risk.get("confidence"),
        "dimensions": [
            {
                "dimension": d.get("dimension"),
                "label": d.get("label"),
                "raw_score": d.get("raw_score"),
                "weight": d.get("weight"),
                "weighted_score": d.get("weighted_score"),
                "inferred": d.get("inferred"),
            }
            for d in dimensions
        ],
        "graph_metrics": graph_metrics,
        "corporate_layers": [
            {
                "name": c.get("name"),
                "total_score": c.get("total_score"),
                "layer": c.get("layer"),
                "scored": c.get("scored"),
                "pagerank": c.get("pagerank"),
                "degree_centrality": c.get("degree_centrality"),
                "dimensions": c.get("dimensions"),
                "notes": c.get("notes"),
            }
            for c in layers
        ],
        "observed_metrics": observed_metrics,
        "sources_hit": sorted(set(sources_hit)),
        "enterprise_fields": enterprise_fields,
        "risk_annotations": [
            {
                "category": a.get("category") or a.get("risk_type"),
                "severity": a.get("severity") or a.get("level"),
                "summary": (a.get("summary") or a.get("description") or "")[:200],
            }
            for a in annotations[:8]
        ],
        "blocking_gaps": [
            g.get("gap_id") or g.get("id") or g.get("code") or str(g) for g in gaps[:8]
        ],
        "warnings": (evaluation.get("warnings") or [])[:12],
        "errors": result.get("errors") or [],
        "duration_sec": result.get("duration_sec"),
        "answer_excerpt": (result.get("answer") or "")[:800],
        "output_dir": result.get("output_dir"),
    }


def main() -> int:
    out_root = ROOT / "output" / "batch_online_test"
    out_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary_path = out_root / f"summary_{stamp}.json"
    report_path = out_root / f"report_{stamp}.md"

    agent = OrchestratorAgent(output_dir=ROOT / "output", use_llm=True)
    cases: list[dict] = []

    print(f"开始批量在线测试，共 {len(QUESTIONS)} 题", flush=True)
    print(f"汇总将写入: {summary_path}", flush=True)

    for i, meta in enumerate(QUESTIONS, 1):
        qid = meta["id"]
        print("\n" + "=" * 70, flush=True)
        print(f"[{i}/{len(QUESTIONS)}] {qid} | {meta['focus']}", flush=True)
        print(f"Q: {meta['question']}", flush=True)
        try:
            result = agent.run(meta["question"])
            case = extract_case(result, meta)
            case["status"] = "ok"
            # 单题落盘
            case_path = out_root / f"{stamp}_{qid}.json"
            case_path.write_text(
                json.dumps(case, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(
                f"→ 景气={case.get('industry_score')} 风险={case.get('chain_risk_score')} "
                f"耗时={case.get('duration_sec')}s run={case.get('run_id')}",
                flush=True,
            )
        except Exception as exc:
            case = {
                **meta,
                "status": "error",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }
            print(f"→ FAIL: {exc}", flush=True)
        cases.append(case)
        # 过程中持续写 summary，避免中断丢结果
        summary_path.write_text(
            json.dumps(
                {"stamp": stamp, "completed": i, "total": len(QUESTIONS), "cases": cases},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    # Markdown 简报（详细因果在对话中展开）
    lines = [
        f"# 批量在线测试简报 `{stamp}`",
        "",
        "| ID | 产业链焦点 | 景气总分 | 风险分 | 耗时(s) | 状态 |",
        "|----|------------|----------|--------|---------|------|",
    ]
    for c in cases:
        lines.append(
            f"| {c.get('id')} | {c.get('focus','')} | {c.get('industry_score','-')} | "
            f"{c.get('chain_risk_score','-')} | {c.get('duration_sec','-')} | {c.get('status')} |"
        )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n完成。summary={summary_path}\nreport={report_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
