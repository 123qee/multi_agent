"""一线产业知识速查：给 answer.md 写作用的招行对公视角提示。

覆盖策略（任意产业链）：
1. 精修种子（高频链，人工质量最高）
2. 磁盘/内存缓存（曾生成过的链直接复用）
3. LLM 动态生成（有模型时为新链写专属镜头）
4. 启发式脚手架（无模型也能落到对公叙事，永不空）

磁盘缓存目录：output/industry_playbooks/（与运行产物同级，避免 .cache/.data）
对外叙事用金融/产业语言；图结构等仅作内部建模特征。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class IndustryPlaybook:
    """某条产业链的一线解读框架。"""

    chain_key: str
    display_name: str
    key_segments: tuple[str, ...]
    pm_watchpoints: tuple[str, ...]
    dimension_lenses: dict[str, str]
    enterprise_roles: dict[str, str]
    source: str = "curated"  # curated | cache | llm | heuristic


# ---------------------------------------------------------------------------
# 六维：统一的「金融产品语言」底稿（各产业再叠加专属镜头）
# ---------------------------------------------------------------------------

DIMENSION_BANKING_LENS: dict[str, str] = {
    "break_chain_risk": (
        "从供应韧性与授信敞口看：关键原材料/核心零部件是否高度依赖少数供应商；"
        "一旦断供，借款人是否还能按期交货回款。对公动作：摸清前五大供应商集中度、"
        "替代认证周期、是否需要供应链金融或保理对冲断供后的现金流缺口。"
    ),
    "supply_demand_match": (
        "从经营周转看：产能利用率、在手订单、库存周转是否匹配终端需求。"
        "利用率虚高但库存积压 = 虚假繁荣；订单回落但扩产未停 = 去库存压力。"
        "对公动作：结合存货周转、合同负债/预收款判断是否适合扩额或压降经营贷。"
    ),
    "value_distribution": (
        "从定价权与利润留存看：毛利落在链主、部件商还是渠道；"
        "谁能把上游涨价顺价给下游，谁就更能稳住利息覆盖。"
        "对公动作：优先营销利润截留环节的链主做结算、现金管理与链式融资。"
    ),
    "transmission_efficiency": (
        "从现金流传导看：应收账款天数(DSO)、应付天数(DPO)、票据占比。"
        "下游拉长账期会向上游抽血，整链进入紧缩期。"
        "对公动作：账期普遍拉长时收紧敞口，推应收账款融资/商票贴现改善回款。"
    ),
    "enterprise_synergy": (
        "从客户在链上的枢纽地位看：是否掌握订单分配、标准制定或资金结算闸门；"
        "枢纽企业适合作为链式获客入口（1+N）。"
        "对公动作：对枢纽客做总对总合作，向其上下游延伸供应链金融与代发结算。"
    ),
    "external_environment": (
        "从外部冲击看：产业政策、出口管制、关税、补贴退坡、终端刺激政策的净效应。"
        "对公动作：政策利空时提高贷后频率；利好脉冲期重点抢占扩产与设备更新融资。"
    ),
}

_DIM_KEYS = tuple(DIMENSION_BANKING_LENS.keys())
# 运行时缓存：放在 output/（赛题允许的运行产物目录），禁止使用 .cache / .data
_CACHE_DIR = (
    Path(__file__).resolve().parents[1] / "output" / "industry_playbooks"
)
_MEMORY_CACHE: dict[str, IndustryPlaybook] = {}


INDUSTRY_PLAYBOOKS: dict[str, IndustryPlaybook] = {
    "消费电子": IndustryPlaybook(
        chain_key="消费电子",
        display_name="消费电子",
        key_segments=(
            "品牌整机/ODM",
            "精密结构件与组装",
            "声学/光学模组",
            "连接器与线束",
            "芯片与被动元件",
        ),
        pm_watchpoints=(
            "大客户（如手机/VR品牌）订单波动与份额变化",
            "新品导入周期与模组ASP",
            "存货与备货节奏（消费旺季前后）",
            "海外客户回款与汇率敞口",
        ),
        dimension_lenses={
            "break_chain_risk": (
                "关注关键芯片、声学器件、精密模具是否绑定单一海外供应商或单一大客户平台；"
                "消费电子换商往往卡在客户认证与开模周期，不是简单找备选报价。"
            ),
            "supply_demand_match": (
                "对照智能手机/可穿戴/VR出货指引与代工厂稼动率；"
                "旺季备货与淡季去库存错位时，经营贷需求会先升后急跌。"
            ),
            "value_distribution": (
                "品牌与平台客户议价强，组装/部件毛利受压制；"
                "具备垂直整合或稀缺工艺的厂商更能留住利润，适合做重点结算户。"
            ),
            "transmission_efficiency": (
                "大客户账期与VMI备货会占用部件商营运资金；"
                "终端砍单会沿ODM→模组→元件快速传导，需盯合同负债与存货跌价。"
            ),
            "enterprise_synergy": (
                "组装/模组龙头往往是链上订单与资金枢纽；"
                "适合以龙头为锚做1+N供应链金融，向二级供应商渗透。"
            ),
            "external_environment": (
                "关注出口管制、关税、消费刺激及大客户所在国合规要求对出货的影响。"
            ),
        },
        enterprise_roles={
            "立讯精密": "精密制造与组装龙头，偏链上枢纽/大客户深度绑定型",
            "歌尔股份": "声学与精密零组件，偏模组环节、对消费电子与VR景气敏感",
        },
        source="curated",
    ),
    "新能源汽车": IndustryPlaybook(
        chain_key="新能源汽车",
        display_name="新能源汽车",
        key_segments=(
            "整车",
            "动力电池",
            "电驱动与电控",
            "汽车电子/智能驾驶",
            "充电与后市场",
        ),
        pm_watchpoints=(
            "批发/零售销量与库存深度",
            "电池原材料价格与电芯开工率",
            "整车厂压价与账期",
            "补贴/置换政策与出口认证",
        ),
        dimension_lenses={
            "break_chain_risk": (
                "车规级芯片、电池材料、核心电控一旦断供，整车排产直接停线；"
                "替代要走车规认证与PPAP，周期以季度计，授信上应按"
                "「停线→经销商回款→部件商违约」链条压力测试。"
            ),
            "supply_demand_match": (
                "看终端零售、批发与渠道库存；电池厂稼动率与整车排产是否同向。"
                "排产高但终端走弱 = 渠道库存堰塞，随后会出现价格战与回款恶化。"
            ),
            "value_distribution": (
                "整车价格战会向电池与部件传导；掌握电池或稀缺智驾方案的环节更能留利。"
                "对公应区分「能顺价的链主」与「被压价的配套厂」。"
            ),
            "transmission_efficiency": (
                "主机厂延长票据账期是行业常态风险；"
                "部件商若再对外短贷养应收，利息覆盖会迅速变差。"
            ),
            "enterprise_synergy": (
                "整车厂与头部电池厂是链式获客入口；"
                "围绕其经销商、一级供应商做库存融资、票据与应收账款产品。"
            ),
            "external_environment": (
                "关注购置税/置换政策、出口关税与碳足迹、地方政府招商补贴退坡。"
            ),
        },
        enterprise_roles={},
        source="curated",
    ),
    "汽车": IndustryPlaybook(
        chain_key="汽车",
        display_name="汽车（含新能源）",
        key_segments=(
            "整车",
            "动力总成/三电",
            "汽车电子",
            "零部件配套",
            "经销与后市场",
        ),
        pm_watchpoints=(
            "销量与份额",
            "经销商库存与返利",
            "主机厂账期",
            "出口与关税",
        ),
        dimension_lenses={
            "break_chain_risk": (
                "核心零部件（MCU、传感器、特种钢）供应中断会停线；"
                "对公需识别「唯一供应商」借款人及其下游主机厂集中度。"
            ),
            "supply_demand_match": (
                "批发强于零售、库存系数攀升时，经销商与配套厂现金流最先承压。"
            ),
            "value_distribution": (
                "主机厂与平台化供应商议价强；二级配套毛利薄，更依赖账期与规模。"
            ),
            "transmission_efficiency": (
                "票据结算与三方物流仓占用资金；价格战期间回款质量下降快于报表。"
            ),
            "enterprise_synergy": (
                "以主机厂/头部Tier1为锚拓展经销商与二级供应商金融。"
            ),
            "external_environment": (
                "排放法规、出口认证、地方促消费政策是主要外部变量。"
            ),
        },
        enterprise_roles={},
        source="curated",
    ),
    "半导体": IndustryPlaybook(
        chain_key="半导体",
        display_name="半导体",
        key_segments=(
            "设计(Fabless)",
            "晶圆制造(Foundry)",
            "封测",
            "设备与材料",
            "IDM",
        ),
        pm_watchpoints=(
            "产能利用率与book-to-bill",
            "先进制程/成熟制程分化",
            "设备进口与出口管制",
            "库存去化周期",
        ),
        dimension_lenses={
            "break_chain_risk": (
                "光刻/刻蚀等设备与特种气体材料替代极难；"
                "实体清单与出口许可会直接打断扩产与维修备件，属典型授信尾部风险。"
            ),
            "supply_demand_match": (
                "区分消费电子驱动的成熟制程与AI/服务器驱动的先进制程；"
                "一刀切看「半导体景气」会误判客户所在细分。"
            ),
            "value_distribution": (
                "设备与先进制程代工利润厚，封测与成熟制程更卷；"
                "营销资源应向具备稀缺产能或国产替代卡位的客户倾斜。"
            ),
            "transmission_efficiency": (
                "晶圆厂稼动变化向上游设备材料传导有时滞；"
                "库存去化期设备订单会骤降，设备商回款与预收款结构需重点看。"
            ),
            "enterprise_synergy": (
                "Foundry与平台级设计公司是生态枢纽，适合做产业链客群经营。"
            ),
            "external_environment": (
                "出口管制、大基金与地方产业政策、地缘供应链转移是主线。"
            ),
        },
        enterprise_roles={},
        source="curated",
    ),
}

_CHAIN_ALIASES: dict[str, str] = {
    "消费电子": "消费电子",
    "电子": "消费电子",
    "3C": "消费电子",
    "新能源车": "新能源汽车",
    "新能源汽车": "新能源汽车",
    "电动汽车": "新能源汽车",
    "汽车": "汽车",
    "燃油车": "汽车",
    "半导体": "半导体",
    "芯片": "半导体",
    "集成电路": "半导体",
    "集成电路制造": "半导体",
}


def _normalize_chain(industry_chain: str) -> str:
    return (industry_chain or "").strip() or "综合产业"


def _cache_path(chain: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|]+', "_", chain).strip() or "unknown"
    return _CACHE_DIR / f"{safe}.json"


def resolve_curated(industry_chain: str) -> IndustryPlaybook | None:
    """仅匹配人工精修种子。"""
    text = _normalize_chain(industry_chain)
    if text in INDUSTRY_PLAYBOOKS:
        return INDUSTRY_PLAYBOOKS[text]
    for alias, key in _CHAIN_ALIASES.items():
        if alias in text:
            return INDUSTRY_PLAYBOOKS.get(key)
    return None


def resolve_playbook(industry_chain: str) -> IndustryPlaybook | None:
    """兼容旧接口：精修 → 缓存；未命中返回 None。全链请用 ensure_playbook。"""
    text = _normalize_chain(industry_chain)
    curated = resolve_curated(text)
    if curated is not None:
        return curated
    if text in _MEMORY_CACHE:
        return _MEMORY_CACHE[text]
    cached = _load_cached(text)
    if cached is not None:
        _MEMORY_CACHE[text] = cached
        return cached
    return None


def build_heuristic_playbook(
    industry_chain: str,
    enterprises: list[str] | None = None,
) -> IndustryPlaybook:
    """无 LLM 时的通用脚手架：任意产业链都能落到对公叙事框架。"""
    chain = _normalize_chain(industry_chain)
    lenses = {
        "break_chain_risk": (
            f"就「{chain}」而言，识别不可短期替代的关键投入品、核心设备或资质牌照；"
            "集中度过高时按停产→交货违约→回款断裂做授信压力测试。"
        ),
        "supply_demand_match": (
            f"对照「{chain}」终端需求、中游稼动与渠道/成品库存是否同向；"
            "价跌量增或库存积压时，经营贷需求常先升后断。"
        ),
        "value_distribution": (
            f"厘清「{chain}」利润主要留在上游资源、中游制造还是下游品牌/渠道；"
            "优先经营能顺价、毛利稳定的环节做结算与链式融资。"
        ),
        "transmission_efficiency": (
            f"摸清「{chain}」通行结算方式（现金/票期/商业信用）及近年账期变化；"
            "下游拉长账期时，向上游推应收融资并收紧短贷敞口。"
        ),
        "enterprise_synergy": (
            f"找出「{chain}」订单或资金闸门型链主，作为1+N获客入口，"
            "向其供应商、经销商延伸供应链金融与代发结算。"
        ),
        "external_environment": (
            f"跟踪影响「{chain}」的产业政策、环保/安全监管、出口关税与终端刺激；"
            "政策拐点期提高贷后频率并抢占合规扩产融资。"
        ),
    }
    roles = {
        name: (
            f"「{chain}」链上样本企业，需结合其实际环节判断链主/配套/渠道属性"
        )
        for name in (enterprises or [])
        if name
    }
    return IndustryPlaybook(
        chain_key=chain,
        display_name=chain,
        key_segments=(
            f"{chain}·上游原料/核心投入",
            f"{chain}·中游制造加工",
            f"{chain}·下游品牌/渠道/终端",
            "设备与工程服务",
            "物流贸易与配套",
        ),
        pm_watchpoints=(
            f"{chain}终端量价与景气拐点",
            "关键投入品价格与供应集中度",
            "链上账期、票据占比与回款质量",
            "产能利用率与库存周转",
            "产业政策、出口与合规约束",
        ),
        dimension_lenses=lenses,
        enterprise_roles=roles,
        source="heuristic",
    )


def _playbook_to_dict(pb: IndustryPlaybook) -> dict[str, Any]:
    return {
        "chain_key": pb.chain_key,
        "display_name": pb.display_name,
        "key_segments": list(pb.key_segments),
        "pm_watchpoints": list(pb.pm_watchpoints),
        "dimension_lenses": dict(pb.dimension_lenses),
        "enterprise_roles": dict(pb.enterprise_roles),
        "source": pb.source,
    }


def _playbook_from_dict(
    data: dict[str, Any], *, source: str | None = None
) -> IndustryPlaybook:
    lenses = {
        k: str(v)
        for k, v in (data.get("dimension_lenses") or {}).items()
        if k in _DIM_KEYS and v
    }
    chain = str(data.get("display_name") or data.get("chain_key") or "综合产业")
    if len(lenses) < len(_DIM_KEYS):
        fallback = build_heuristic_playbook(chain).dimension_lenses
        for k in _DIM_KEYS:
            lenses.setdefault(k, fallback[k])
    segs = tuple(str(x) for x in (data.get("key_segments") or []) if x)[:8]
    watches = tuple(str(x) for x in (data.get("pm_watchpoints") or []) if x)[:8]
    if not segs or not watches:
        heur = build_heuristic_playbook(chain)
        segs = segs or heur.key_segments
        watches = watches or heur.pm_watchpoints
    roles_raw = data.get("enterprise_roles") or {}
    roles = {str(k): str(v) for k, v in roles_raw.items() if k and v}
    return IndustryPlaybook(
        chain_key=str(data.get("chain_key") or chain),
        display_name=chain,
        key_segments=segs,
        pm_watchpoints=watches,
        dimension_lenses=lenses,
        enterprise_roles=roles,
        source=source or str(data.get("source") or "cache"),
    )


def _load_cached(chain: str) -> IndustryPlaybook | None:
    path = _cache_path(chain)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _playbook_from_dict(data, source="cache")
    except Exception:
        return None


def _save_cached(pb: IndustryPlaybook) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(pb.chain_key).write_text(
            json.dumps(_playbook_to_dict(pb), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _generate_playbook_with_llm(
    industry_chain: str,
    enterprises: list[str] | None,
    llm: Any,
) -> IndustryPlaybook | None:
    """用 LLM 为任意产业链生成一线速查；失败返回 None。"""
    chain = _normalize_chain(industry_chain)
    ents = [e for e in (enterprises or []) if e][:12]
    system = (
        "你是招商银行对公产品经理的产业链顾问。"
        "请为给定产业链输出一线经营速查 JSON，供报告写作使用。"
        "要求：金融/产业语言，禁止图论与算法术语；不要编造具体财务数字。"
        "只输出合法 JSON，不要 markdown。"
    )
    user = {
        "industry_chain": chain,
        "sample_enterprises": ents,
        "schema": {
            "display_name": "string",
            "key_segments": ["上游…", "中游…", "下游…", "最多6个环节"],
            "pm_watchpoints": ["对公最该盯的4-6个经营信号"],
            "dimension_lenses": {
                k: f"用「{chain}」产业具体机制写1-2句，并带对公动作"
                for k in _DIM_KEYS
            },
            "enterprise_roles": {"企业名": "在链上的角色弱先验（非事实断言）"},
        },
        "example_tone": (
            "车企：车规认证/主机厂账期/经销商库存；"
            "消费电子：品牌大客户订单/模组认证/VMI；"
            "请按当前链写同类具象内容。"
        ),
    }
    try:
        raw = llm.chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
            temperature=0.2,
        )
        text = (raw or "").strip()
        if "```" in text:
            m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
            if m:
                text = m.group(1).strip()
        data = json.loads(text)
        if not isinstance(data, dict):
            return None
        data.setdefault("chain_key", chain)
        data.setdefault("display_name", chain)
        roles = data.get("enterprise_roles") or {}
        if ents:
            data["enterprise_roles"] = {
                e: str(
                    roles.get(e)
                    or f"「{chain}」链上样本企业，角色待结合环节确认"
                )
                for e in ents
            }
        return _playbook_from_dict(data, source="llm")
    except Exception:
        return None


def _with_enterprise_roles(
    pb: IndustryPlaybook, enterprises: list[str] | None
) -> IndustryPlaybook:
    if not enterprises:
        return pb
    roles = dict(pb.enterprise_roles)
    changed = False
    for name in enterprises:
        if name and name not in roles:
            roles[name] = (
                f"「{pb.display_name}」链上样本企业，"
                "需结合其实际环节判断链主/配套属性"
            )
            changed = True
    if not changed:
        return pb
    return IndustryPlaybook(
        chain_key=pb.chain_key,
        display_name=pb.display_name,
        key_segments=pb.key_segments,
        pm_watchpoints=pb.pm_watchpoints,
        dimension_lenses=pb.dimension_lenses,
        enterprise_roles=roles,
        source=pb.source,
    )


def ensure_playbook(
    industry_chain: str,
    enterprises: list[str] | None = None,
    *,
    llm: Any = None,
    use_cache: bool = True,
) -> IndustryPlaybook:
    """任意产业链都返回可用 playbook（全链覆盖入口）。

    优先级：精修种子 → 内存/磁盘缓存 → LLM 生成并缓存 → 启发式脚手架。
    """
    chain = _normalize_chain(industry_chain)
    curated = resolve_curated(chain)
    if curated is not None:
        return _with_enterprise_roles(curated, enterprises)

    if use_cache and chain in _MEMORY_CACHE:
        return _with_enterprise_roles(_MEMORY_CACHE[chain], enterprises)

    if use_cache:
        cached = _load_cached(chain)
        if cached is not None:
            _MEMORY_CACHE[chain] = cached
            return _with_enterprise_roles(cached, enterprises)

    if llm is not None:
        generated = _generate_playbook_with_llm(chain, enterprises, llm)
        if generated is not None:
            if use_cache:
                _save_cached(generated)
                _MEMORY_CACHE[chain] = generated
            return generated

    heuristic = build_heuristic_playbook(chain, enterprises)
    if use_cache:
        _save_cached(heuristic)
        _MEMORY_CACHE[chain] = heuristic
    return heuristic


def banking_lens_for_dimension(
    dimension: str,
    industry_chain: str = "",
    *,
    playbook: IndustryPlaybook | None = None,
) -> str:
    """返回某维度的一线金融解读（产业专属优先，否则用通用银行镜头）。"""
    pb = playbook or resolve_playbook(industry_chain)
    base = DIMENSION_BANKING_LENS.get(dimension, "")
    if pb and dimension in pb.dimension_lenses:
        return f"{pb.dimension_lenses[dimension]}（对公通用：{base}）"
    return base


def playbook_brief_for_prompt(
    industry_chain: str,
    enterprises: list[str] | None = None,
    *,
    playbook: IndustryPlaybook | None = None,
    llm: Any = None,
) -> str:
    """生成可嵌入 LLM prompt 的短文案；任意链都有内容。"""
    pb = playbook or ensure_playbook(industry_chain, enterprises, llm=llm)
    lines = [
        f"【产业一线速查：{pb.display_name}】（来源={pb.source}）",
        f"- 关键环节：{' / '.join(pb.key_segments)}",
        f"- 对公盯梢：{'；'.join(pb.pm_watchpoints)}",
    ]
    ents = enterprises or []
    role_bits = []
    for name in ents:
        role = pb.enterprise_roles.get(name)
        if role:
            role_bits.append(f"{name}→{role}")
    if role_bits:
        lines.append(
            "- 样本企业角色提示（常识弱先验，非本次检索事实）："
            + "；".join(role_bits)
        )
    lines.append(
        "- 写作约束：用上述产业环节与对公盯梢展开六维，"
        "禁止图论术语；缺观测证据时明确「不宜直接用于授信」。"
    )
    return "\n".join(lines)
