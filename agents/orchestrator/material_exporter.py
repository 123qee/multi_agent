"""Export information-first research artifacts without changing agent contracts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from schemas.risk import EvidencePack


_REQUIREMENT_LABELS = {
    "industry_articles": "行业文章与新闻",
    "upstream_materials": "上游材料",
    "upstream_equipment": "上游设备",
    "midstream_manufacturing": "中游设计与晶圆制造",
    "downstream_demand": "封测与下游需求",
    "transmission_efficiency": "传导效率",
    "value_distribution": "价值分配",
    "supply_demand_matching": "供需匹配",
    "enterprise_collaboration": "企业协同度",
    "chain_break_risk": "断链风险",
    "external_environment": "外部环境与政策",
    "leader_annual_reports": "产业链龙头年报",
    "basic_information": "企业基本信息",
    "financial_and_annual_metrics": "财务与定期报告指标",
    "annual_reports": "企业年报",
    "broker_reports": "券商研报",
    "news_sentiment": "新闻舆情",
    "risk_events": "风险事件",
    "policy_regulation": "政策法规",
    "patent_technology": "专利与技术",
    "qualification": "资质认证",
    "chain_position": "链上地位",
    "operating_performance": "链上经营表现",
    "settlement_term_proxies": "公开结算账期代理指标",
    "counterparty_concentration": "客户与供应商集中度",
    "bottleneck_exposure": "卡脖子与断供暴露",
}


def _escape(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def _table(rows: list[dict[str, Any]], columns: list[str]) -> list[str]:
    if not rows:
        return []
    available = [column for column in columns if any(column in row for row in rows)]
    if not available:
        available = list(rows[0])[:6]
    lines = [
        "| " + " | ".join(_escape(column) for column in available) + " |",
        "| " + " | ".join("---" for _ in available) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_escape(row.get(column)) for column in available) + " |"
        for row in rows
    )
    return lines


def _file_stem(subject_type: str, subject: str) -> str:
    aliases = {
        ("industry", "半导体"): "industry_semiconductor",
        ("company", "中芯国际"): "company_smic",
    }
    if (subject_type, subject) in aliases:
        return aliases[(subject_type, subject)]
    clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", subject).strip("_")
    return f"{subject_type}_{clean or 'unknown'}"


def _information_view(package: dict[str, Any]) -> dict[str, Any]:
    audit = package.get("audit_materials") or {}
    return {
        "output_focus": "research_information_and_evidence_not_business_scoring",
        "subject_identity": package.get("subject_identity") or {},
        "executive_summary": package.get("executive_summary"),
        "company_profile": package.get("company_profile") or {},
        "settlement_metrics": package.get("settlement_metrics") or {},
        "industry_policies": package.get("industry_policies") or [],
        "evidence": package.get("evidence") or [],
        "claims": package.get("claims") or [],
        "conflicts": package.get("conflicts") or [],
        "data_gaps": package.get("data_gaps") or [],
        "source_runs": package.get("source_runs") or [],
        "source_coverage": package.get("source_coverage") or {},
        "methodology": package.get("methodology") or {},
        "lineage": package.get("lineage") or {},
        "information_coverage": audit.get("information_coverage")
        or (package.get("retrieval_report") or {}).get("information_coverage")
        or {},
        "retrieval_quality_report": package.get("retrieval_report") or {},
        "created_at": package.get("created_at"),
    }


def _structured_rows_for_markdown(evidence: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    metadata = evidence.get("metadata") or {}
    rows = metadata.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return [], []
    rows = [row for row in rows if isinstance(row, dict)]
    group = str(metadata.get("group") or "")
    if group == "broker_report":
        return rows, ["日期", "机构", "报告名称", "东财评级", "报告PDF链接"]
    if group == "news_sentiment":
        return rows, ["发布时间", "文章来源", "新闻标题", "新闻链接"]
    if group == "business_registry":
        return rows, ["股票代码", "主营业务", "产品类型", "产品名称", "经营范围"]
    if rows and "metric_name" in rows[0]:
        dates = sorted({str(row.get("report_date") or "") for row in rows}, reverse=True)[:2]
        selected = [row for row in rows if str(row.get("report_date") or "") in dates]
        return selected, ["report_date", "report_name", "metric_name", "value", "yoy", "mom"]
    return rows, ["代码", "简称", "公告标题", "公告时间", "公告链接"]


def _markdown(package: dict[str, Any], json_name: str) -> str:
    view = _information_view(package)
    identity = view["subject_identity"]
    subject = str(identity.get("subject") or "未知对象")
    subject_type = str(identity.get("subject_type") or "unknown")
    coverage = view["information_coverage"] or {}
    lines = [
        f"# {subject}研究材料（信息与证据版）",
        "",
        "本材料用于后续风险审计、分层评价和智能问答，内容以事实、来源、时间和数据缺口为主，不提供产业或企业业务评分。",
        "",
        f"- 对象类型：{subject_type}",
        f"- 数据截止日：{coverage.get('as_of_date') or view.get('created_at') or '未标明'}",
        f"- 全量结构化材料：[{json_name}]({json_name})",
        "",
        "## 信息完备度与时效要求",
        "",
    ]
    requirements = coverage.get("requirements") or []
    coverage_rows = [
        {
            "信息需求": _REQUIREMENT_LABELS.get(str(item.get("requirement")), item.get("requirement")),
            "时效窗口": item.get("time_window"),
            "最低材料数": item.get("minimum_materials"),
            "已发现": item.get("discovered_count"),
            "已验证": item.get("validated_count"),
            "状态": item.get("status"),
        }
        for item in requirements
        if isinstance(item, dict)
    ]
    lines.extend(_table(coverage_rows, ["信息需求", "时效窗口", "最低材料数", "已发现", "已验证", "状态"]))
    if coverage.get("settlement_note"):
        lines.extend(["", f"> {coverage['settlement_note']}"])

    lines.extend(["", "## 来源运行情况", ""])
    source_rows = [item for item in view["source_runs"] if isinstance(item, dict)]
    lines.extend(_table(source_rows, ["source_id", "status", "evidence_count", "error"]))
    if not source_rows:
        lines.append("本次运行未记录来源运行明细。")

    lines.extend(["", "## 已取得材料", ""])
    for index, evidence in enumerate(view["evidence"], 1):
        if not isinstance(evidence, dict):
            continue
        metadata = evidence.get("metadata") or {}
        lines.extend(
            [
                f"### {index}. {evidence.get('title') or '未命名材料'}",
                "",
                f"证据ID：`{evidence.get('evidence_id') or ''}`；来源：{evidence.get('source_name') or evidence.get('source_id') or ''}；"
                f"发布日期：{evidence.get('published_at') or '未取得'}；抓取阶段：{metadata.get('evidence_stage') or '结构化接口'}。",
            ]
        )
        if evidence.get("url"):
            lines.append(f"原文链接：{evidence['url']}")
        if metadata.get("query"):
            lines.append(f"检索式：{metadata['query']}（策略：{metadata.get('query_strategy') or '未标明'}）")
        rows, columns = _structured_rows_for_markdown(evidence)
        full_count = len(metadata.get("rows") or []) if isinstance(metadata.get("rows"), list) else 0
        if rows:
            lines.extend(["", *(_table(rows, columns))])
            if full_count > len(rows):
                lines.extend(["", f"上表展示最近两个报告期的 {len(rows)} 条记录；全量 {full_count} 条记录保存在配套 JSON。"])
        excerpt = str(evidence.get("excerpt") or "").strip()
        if len(excerpt) > 40:
            lines.extend(["", "材料正文/摘要：", "", excerpt[:2500]])
            if len(excerpt) > 2500:
                lines.append("\n（正文已截断，完整抓取文本见配套 JSON。）")
        lines.append("")

    gaps = view["data_gaps"]
    missing = coverage.get("missing_or_partial") or []
    lines.extend(["## 待补证信息", ""])
    if missing:
        lines.extend(
            f"- {_REQUIREMENT_LABELS.get(str(item), item)}"
            for item in missing
        )
    for gap in gaps:
        if isinstance(gap, dict):
            lines.append(f"- {gap.get('field') or gap.get('name') or gap.get('reason') or json.dumps(gap, ensure_ascii=False)}")
    if not missing and not gaps:
        lines.append("未记录待补证项。")
    lines.extend(
        [
            "",
            "## 使用边界",
            "",
            "搜索摘要仅用于发现候选；只有结构化接口记录、已抓取全文或可追溯正式文档可作为已验证材料。公开应收应付和周转指标只能代理观察账期，不能替代行内结算流水。需要账号的正式搜索 API 未配置时，新闻、政策、专利和断链风险材料可能不足，必须保留缺口而不能据此下结论。",
            "",
        ]
    )
    return "\n".join(lines)


def export_research_materials(evidence_pack: EvidencePack, run_dir: Path) -> dict[str, Path]:
    """Write one industry document and one document per actual target company package."""
    material_dir = run_dir / "research_materials"
    material_dir.mkdir(parents=True, exist_ok=True)
    packages = evidence_pack.extras.get("research_packages") or []
    paths: dict[str, Path] = {}
    manifest: dict[str, Any] = {
        "output_focus": "research_information_and_evidence_not_business_scoring",
        "industry_chain": evidence_pack.industry_chain,
        "sample_enterprises": evidence_pack.sample_enterprises,
        "packages": [],
    }
    for package in packages:
        if not isinstance(package, dict):
            continue
        identity = package.get("subject_identity") or {}
        subject = str(identity.get("subject") or "")
        subject_type = str(identity.get("subject_type") or "unknown")
        stem = _file_stem(subject_type, subject)
        json_path = material_dir / f"{stem}.json"
        md_path = material_dir / f"{stem}.md"
        view = _information_view(package)
        json_path.write_text(
            json.dumps(view, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        md_path.write_text(_markdown(package, json_path.name), encoding="utf-8")
        paths[f"research_information_{stem}_json"] = json_path
        paths[f"research_information_{stem}_md"] = md_path
        manifest["packages"].append(
            {
                "subject": subject,
                "subject_type": subject_type,
                "markdown": md_path.name,
                "json": json_path.name,
                "information_coverage": view["information_coverage"],
            }
        )
    manifest_path = material_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    paths["research_information_manifest"] = manifest_path
    return paths
