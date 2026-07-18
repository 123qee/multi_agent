"""对外报告口吻：行内投研日报 / 对公业务诊断。

建模分数、算法名、容错兜底只留在 JSON 工作底稿；
answer.md 只写「观点 + 结论 + 行动路径」。
"""

from __future__ import annotations

from typing import Any

# 六维英文 key → 业务主题（对外禁用英文特征名）
DIM_BUSINESS_THEME: dict[str, str] = {
    "break_chain_risk": "供应韧性与断链敞口",
    "supply_demand_match": "供需匹配与去库存压力",
    "value_distribution": "定价权与利润留存",
    "transmission_efficiency": "账期与现金流传导",
    "enterprise_synergy": "链上协同与获客入口",
    "external_environment": "政策贸易与外部环境",
}

# 分数区间 → 业务判断（不出现加权/算法）
DIM_BUSINESS_VERDICT: dict[str, dict[str, str]] = {
    "break_chain_risk": {
        "strong": "关键投入品可替代性尚可，断供对交货回款的冲击相对可控。",
        "mid": "存在一定供应集中度，需摸清前五大供应商与替代认证周期。",
        "weak": "上游关键原材料/设备依赖度偏高，突发断供易导致产能停滞与回款断裂。",
    },
    "supply_demand_match": {
        "strong": "稼动、订单与库存大体同向，经营周转相对健康。",
        "mid": "中游产能与下游订单出现错配迹象，库存压力抬头，宜「压存控新」。",
        "weak": "供需明显失衡、去库存压力突出，经营贷需求易先升后断，应审慎扩额。",
    },
    "value_distribution": {
        "strong": "利润截留环节清晰，链主顺价能力相对稳定，适合做结算与链式融资。",
        "mid": "利润在链上分布不均，需区分能顺价的环节与价格战环节差异化经营。",
        "weak": "价格竞争激烈、顺价能力偏弱，利息覆盖承压，不宜简单按规模扩授信。",
    },
    "transmission_efficiency": {
        "strong": "结算与账期传导相对顺畅，现金流韧性尚可。",
        "mid": "账期有拉长迹象，宜推应收融资/商票贴现，并收紧短贷敞口。",
        "weak": "链条传导受阻，下游支付能力衰减风险上升，应压降敞口并盯梢回款。",
    },
    "enterprise_synergy": {
        "strong": "企业在链上具有较好协同能力，适合作为核心客户批量联动上下游。",
        "mid": "具备一定链上枢纽属性，可择机做总对总与上下游延伸。",
        "weak": "链上协同偏弱，暂不宜作为大规模链式获客入口，先做标准产品渗透。",
    },
    "external_environment": {
        "strong": "政策与终端环境偏友好，可在合规前提下抢占扩产/设备更新融资。",
        "mid": "外部扰动与政策敏感并存，维持现有节奏并提高贷后关注度。",
        "weak": "政策与贸易环境敏感，建议提高贷后频率，严控新增敞口节奏。",
    },
}

RISK_TYPE_CN: dict[str, str] = {
    "legal": "法律风险",
    "compliance": "合规风险",
    "litigation": "涉诉风险",
    "sanction": "制裁/名单风险",
    "reputation": "舆情风险",
    "supply_chain": "供应链风险",
    "cost_anomaly": "成本/盈利异常",
}

RISK_LEVEL_CN: dict[str, str] = {
    "low": "低",
    "medium": "中",
    "high": "高",
    "critical": "重大",
}

RISK_ACTION_CN: dict[str, str] = {
    "none": "维持常规监测",
    "watch": "纳入重点盯梢",
    "downgrade": "建议下调分层/收紧合作",
    "exclude": "建议暂缓新增授信",
}

LAYER_ACTION_HINT: dict[str, str] = {
    "核心": "优先配置资源，做结算归集与供应链金融总对总，向其上下游批量延伸。",
    "骨干": "重点培育，以场景共建和阶梯激励绑定核心结算通道。",
    "基础": "标准产品渗透为主，结合现金流与账期管理逐步加深合作。",
    "边缘": "观察培育、低成本触达，条件成熟再评估准入扩额。",
    "数据不足": "先补经营证据再评估，勿按低分层或零分解读。",
}

REPORT_SYSTEM_PROMPT = """你是招商银行对公条线的「产业链投研日报」执笔人。
读者是分行/总行对公产品经理、客户经理与风险同事——他们只关心：钱给不给、给谁、用什么产品锁定。

【写作硬性要求】
1) 中文；口吻像行内投研日报/业务诊断会纪要：观点 + 结论 + 行动路径。
2) 结构必须接近：
   【{产业链}业务诊断报告】
   总体结论：……
   一、风险预警（重点关注）——诊断结论 + 业务告警 + 授信动作
   二、价值穿透与分层策略——企业分层诊断 + 差异化营销建议（按企业点名写产品动作）
   三、授信盯梢建议——断链/贷后频率/回款节奏
3) 把内部特征翻译成业务动作。例如不要写 enterprise_synergy=80，要写
   「企业在链上具有较好协同能力，适合作为核心客户批量联动上下游」。
4) 严禁出现：PageRank、图论、连通性、聚类系数、加权贡献、置信度、inferred、
   容错/兜底/补全、六维 hint、英文维度名、RiskLevel/RiskAction 枚举名、
   「建模」「算法」「工作底稿」等对业务无感的术语。
5) 不要复述执行计划、数据清理流水线、JSON 路径。分数若需提及，用「景气偏强/中性/偏弱」
   一带而过即可，勿堆砌每个维度的权重与加权分。
6) 每个判断落到可执行动作：审慎扩额 / 压存控新 / 月度盯梢 / 供应链金融 /
   结算归集 / 应收融资 / 现金管理 等。
7) 不要编造未提供的财务数字；可用产业常识解释机制，但不得伪造成已检索事实。
8) 若企业数据不足：写「暂无法分层，待补证」，禁止说成 0 分或经营很差。
9) 篇幅紧凑、分节清晰；不要输出 JSON。
"""


def band_of(score: float | None) -> str:
    if score is None:
        return "mid"
    if score >= 70:
        return "strong"
    if score >= 45:
        return "mid"
    return "weak"


def dim_business_line(dimension: str, score: float | None) -> str:
    theme = DIM_BUSINESS_THEME.get(dimension, "经营观测")
    table = DIM_BUSINESS_VERDICT.get(dimension, {})
    verdict = table.get(band_of(score), "需结合报表与订单持续跟踪。")
    return f"{theme}：{verdict}"


def overall_conclusion(
    industry_score: float | None,
    alerts: list[str],
    *,
    inferred_ratio: float | None = None,
) -> str:
    """一句话总体结论（投研日报开头）。"""
    alert_join = "；".join(alerts[:2]) if alerts else ""
    # 六维大量缺数推断时，禁止把默认/退化图分数叙事成真实景气强弱
    if inferred_ratio is not None and inferred_ratio >= 0.67:
        base = (
            "证据覆盖不足，多数景气维度由缺数推断得到，综合分仅供内部参考，"
            "不宜据此判定景气强弱；建议补齐交易关系与核心财报后再定调合作节奏。"
        )
    elif industry_score is None:
        base = "证据尚不充分，建议先补经营数据再定调合作节奏。"
    elif industry_score >= 75:
        base = "景气度偏强，可对核心/骨干客户优先配置资源，但仍需按分层差异化推进。"
    elif industry_score >= 55:
        base = "景气度平稳，产业链已现经营压力，建议采取「压存控新」的防守策略。"
    elif industry_score >= 40:
        base = "景气偏弱，宜控制敞口、提高贷后频率，以观察培育为主。"
    else:
        base = "景气明显承压，建议严格控新增、压降高风险敞口并加强回款盯梢。"

    if alert_join and "平稳" in alert_join:
        return base
    if any(k in alert_join for k in ("供需", "库存", "经营风险", "审慎扩额")):
        return (
            "景气度平稳但进入「去库存」防守期。当前产业链经营风险已显现，"
            "建议采取「压存控新」策略。"
            if industry_score is not None and 50 <= industry_score < 70
            else base + f" 重点告警：{alert_join}。"
        )
    if any(k in alert_join for k in ("账期", "传导", "收紧")):
        return base + " 账期传导承压，授信上宜收紧短贷并推应收类产品。"
    if alert_join and "相对平稳" not in alert_join:
        return base + f" 关注：{alert_join}。"
    return base


def _soften_risk_summary(summary: str) -> str:
    """把「值=x，基准=y」类底稿改成业务可读表述。"""
    import re

    text = (summary or "").strip()
    m = re.search(
        r"「?(毛利率|净利率|费用率|单位成本)」?相对基准异常"
        r"（值\s*=\s*([0-9.]+)，基准\s*=\s*([0-9.]+)）",
        text,
    )
    if m:
        metric, val, bench = m.group(1), m.group(2), m.group(3)
        return (
            f"当前{metric}约 {val}%，明显低于行业/历史基准线（约 {bench}%），"
            "反映出价格竞争激烈、顺价能力减弱"
        )
    text = text.replace("相对基准异常", "偏离行业/历史基准")
    return text


def risk_annotation_business(ann: Any) -> str:
    """将风险标注转成业务句子，隐藏枚举名。"""
    rtype = getattr(ann, "risk_type", None)
    rlevel = getattr(ann, "risk_level", None)
    action = getattr(ann, "action", None)
    type_s = getattr(rtype, "value", str(rtype or ""))
    level_s = getattr(rlevel, "value", str(rlevel or ""))
    action_s = getattr(action, "value", str(action or ""))
    type_cn = RISK_TYPE_CN.get(type_s, "经营风险")
    level_cn = RISK_LEVEL_CN.get(level_s, "")
    action_cn = RISK_ACTION_CN.get(action_s, "持续关注")
    target = getattr(ann, "target", "") or "相关主体"
    summary = _soften_risk_summary(getattr(ann, "summary", "") or "")
    level_part = f"{level_cn}度" if level_cn else ""
    return (
        f"{target}存在{level_part}{type_cn}："
        f"{summary}。处置建议：{action_cn}。"
    )


def layer_marketing_line(name: str, layer: str, role_hint: str | None = None) -> str:
    hint = LAYER_ACTION_HINT.get(layer, "按标准产品推进并动态复评。")
    # 过滤空泛角色壳子（如「需结合其实际环节判断…」）
    role = ""
    if role_hint and "需结合其实际环节" not in role_hint and "样本企业" not in role_hint:
        role = f"（{role_hint}）"
    return f"{name}{role}：当前分层为「{layer}」。{hint}"


def sanitize_internal_jargon(text: str) -> str:
    """轻度清洗偶发泄漏的内部词（规则稿兜底）。"""
    banned = (
        "PageRank",
        "pagerank",
        "networkx",
        "聚类系数",
        "弱连通",
        "图连通",
        "inferred",
        "enterprise_synergy",
        "break_chain_risk",
        "supply_demand_match",
        "value_distribution",
        "transmission_efficiency",
        "external_environment",
        "RiskLevel",
        "RiskAction",
        "RiskType",
        "System_Alerts",
        "Top_Risk_Nodes",
        "High_Value_Targets",
    )
    out = text
    for b in banned:
        out = out.replace(b, "")
    return out
