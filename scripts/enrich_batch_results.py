#!/usr/bin/env python3
"""从各 run 目录重抽完整分数与证据，写入 enriched JSON。"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "output" / "batch_online_test" / "summary_20260718_014313.json"
OUT = ROOT / "output" / "batch_online_test" / "enriched_20260718_014313.json"


def main() -> None:
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    enriched: list[dict] = []

    for c in summary["cases"]:
        rid = c.get("run_id")
        d = ROOT / "output" / rid
        prosper = (
            json.loads((d / "prosperity_scores.json").read_text(encoding="utf-8"))
            if (d / "prosperity_scores.json").exists()
            else {}
        )
        risk = (
            json.loads((d / "risk_annotations.json").read_text(encoding="utf-8"))
            if (d / "risk_annotations.json").exists()
            else {}
        )
        ev = (
            json.loads((d / "evidence_pack.json").read_text(encoding="utf-8"))
            if (d / "evidence_pack.json").exists()
            else {}
        )
        result = (
            json.loads((d / "result.json").read_text(encoding="utf-8"))
            if (d / "result.json").exists()
            else {}
        )
        ann = (risk.get("annotations") or [{}])[0]
        extras = ev.get("extras") or {}
        dims = (prosper.get("industry_detail") or {}).get("dimensions") or []
        gm = (prosper.get("industry_detail") or {}).get("graph_metrics") or {}
        layers = [
            {
                "name": x.get("name"),
                "layer": x.get("layer"),
                "scored": x.get("scored"),
                "total_score": x.get("total_score"),
                "pagerank": x.get("pagerank"),
                "degree_centrality": x.get("degree_centrality"),
            }
            for x in (prosper.get("corporate_layers") or [])
        ]
        err = (extras.get("research_error") or "")[:220]
        enriched.append(
            {
                "id": c["id"],
                "focus": c["focus"],
                "question": c["question"],
                "run_id": rid,
                "industry_chain": prosper.get("industry_chain") or c.get("industry_chain"),
                "sample_enterprises": ev.get("sample_enterprises")
                or c.get("sample_enterprises"),
                "industry_score": prosper.get("industry_score"),
                "dimensions": [
                    {
                        "label": d.get("label"),
                        "raw_score": d.get("raw_score"),
                        "weighted_score": d.get("weighted_score"),
                        "inferred": d.get("inferred"),
                    }
                    for d in dims
                ],
                "graph_metrics": gm,
                "annotation_risk_score": ann.get("score"),
                "annotation_action": ann.get("action"),
                "annotation_weight": ann.get("weight_suggestion"),
                "annotation_confidence": ann.get("confidence"),
                "annotation_summary": ann.get("summary"),
                "chain_risk_score_field": risk.get("chain_risk_score"),
                "model_ready": risk.get("model_ready"),
                "gaps": [
                    {
                        "id": g.get("gap_id"),
                        "sev": g.get("severity"),
                        "desc": (g.get("description") or "")[:160],
                    }
                    for g in (risk.get("gaps") or [])[:5]
                ],
                "research_source": extras.get("source"),
                "research_status": extras.get("research_status"),
                "research_error_short": err,
                "regulations": len(ev.get("regulations") or []),
                "litigation": len(ev.get("litigation_penalties") or []),
                "cost_data": len(ev.get("cost_data") or []),
                "enterprises_in_pack": [e.get("name") for e in (ev.get("enterprises") or [])],
                "warnings": (prosper.get("warnings") or [])[:8],
                "duration_sec": c.get("duration_sec") or result.get("duration_sec"),
                "corporate_layers": layers,
                "result_chain_risk": result.get("chain_risk_score"),
            }
        )

    OUT.write_text(
        json.dumps({"cases": enriched}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        "ID | chain | industry | ann_risk | action | conf | src | status | n/e | sec"
    )
    for e in enriched:
        gm = e["graph_metrics"]
        line = (
            f"{e['id']} | {e['industry_chain']} | {e['industry_score']} | "
            f"{e['annotation_risk_score']} | {e['annotation_action']} | "
            f"{e['annotation_confidence']} | {e['research_source']} | "
            f"{e['research_status']} | {gm.get('node_count')}/{gm.get('edge_count')} | "
            f"{e['duration_sec']}"
        )
        print(line)
    print("saved", OUT)


if __name__ == "__main__":
    main()
