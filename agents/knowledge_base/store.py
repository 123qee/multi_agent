"""离线知识库读取与检索。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_DATA_DIR = Path(__file__).resolve().parent / "data"

# 项目内常见简称 → 知识库正式产业链名
_CHAIN_ALIASES: dict[str, str] = {
    "半导体": "半导体产业链",
    "半导体产业链": "半导体产业链",
    "芯片": "半导体产业链",
    "集成电路": "半导体产业链",
    "新能源汽车": "新能源汽车产业链",
    "新能源汽车产业链": "新能源汽车产业链",
    "新能源车": "新能源汽车产业链",
    "新能源车产业链": "新能源汽车产业链",
    "机器人": "机器人产业链",
    "机器人产业链": "机器人产业链",
    "生物医药": "生物医药产业链",
    "生物医药产业链": "生物医药产业链",
    "低空经济": "低空经济产业链",
    "低空经济产业链": "低空经济产业链",
}


def normalize_chain_name(name: str) -> str | None:
    """将项目产业链名映射到知识库正式名称；无法映射则返回 None。"""
    raw = (name or "").strip()
    if not raw:
        return None
    if raw in _CHAIN_ALIASES:
        return _CHAIN_ALIASES[raw]
    # 宽松匹配：去掉「产业链」后缀再试
    bare = raw.removesuffix("产业链")
    if bare in _CHAIN_ALIASES:
        return _CHAIN_ALIASES[bare]
    for alias, canon in _CHAIN_ALIASES.items():
        if alias in raw or raw in alias:
            return canon
    return None


def _load_json(filename: str) -> Any:
    path = _DATA_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"知识库文件缺失: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def chain_ratings() -> dict[str, Any]:
    return _load_json("chain_ratings.json")


@lru_cache(maxsize=1)
def chain_skeleton() -> dict[str, Any]:
    return _load_json("chain_skeleton.json")


@lru_cache(maxsize=1)
def real_enterprises() -> dict[str, Any]:
    return _load_json("real_enterprises.json")


@lru_cache(maxsize=1)
def node_profiles() -> list[dict[str, Any]]:
    data = _load_json("node_profiles.json")
    return data if isinstance(data, list) else list(data)


@lru_cache(maxsize=1)
def anchor_enterprises() -> list[dict[str, Any]]:
    data = _load_json("anchor_enterprises.json")
    return data if isinstance(data, list) else list(data)


@lru_cache(maxsize=1)
def manifest() -> dict[str, Any]:
    return _load_json("manifest.json")


def get_chain_rating(chain_key: str) -> dict[str, Any] | None:
    ratings = chain_ratings().get("产业链评价") or {}
    return ratings.get(chain_key)


def get_skeleton_summary(chain_key: str) -> dict[str, Any] | None:
    sk = chain_skeleton().get(chain_key)
    if not isinstance(sk, dict):
        return None
    nodes = sk.get("节点列表") or []
    # 骨架很大，查询结果只保留摘要 + 一级板块
    return {
        "产业链名称": sk.get("产业链名称") or chain_key,
        "节点总数": sk.get("节点总数"),
        "层级分布": sk.get("层级分布"),
        "上中下游节点分布": sk.get("上中下游节点分布"),
        "一级板块": sk.get("一级板块") or [],
        "节点样本": [
            {
                "节点代码": n.get("节点代码"),
                "节点名称": n.get("节点名称"),
                "层级": n.get("层级"),
                "上中下游": n.get("上中下游"),
            }
            for n in nodes[:20]
        ],
    }


def find_real_enterprises(
    chain_key: str | None,
    names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """按产业链与企业名查找第四层真实企业；names 为空则返回该链全部抽样企业。"""
    info = real_enterprises().get("企业信息") or {}
    if chain_key:
        candidates = list(info.get(chain_key) or [])
    else:
        candidates = []
        for ents in info.values():
            if isinstance(ents, list):
                candidates.extend(ents)

    if not names:
        return candidates

    wanted = {n.strip() for n in names if n and n.strip()}
    hits: list[dict[str, Any]] = []
    for ent in candidates:
        ename = str(ent.get("企业名称") or "")
        if not ename:
            continue
        if ename in wanted or any(w in ename or ename in w for w in wanted):
            hits.append(ent)
    # 若指定了产业链但未命中，再全库补搜一次（企业可能跨链命名）
    if chain_key and names and not hits:
        return find_real_enterprises(None, names)
    return hits


def find_node_profiles(
    chain_key: str,
    *,
    segment_hints: list[str] | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """按产业链取节点画像；可用环节关键词收窄。"""
    profiles = [
        p for p in node_profiles() if p.get("产业链名称") == chain_key
    ]
    if not profiles:
        return []

    hints = [h.strip() for h in (segment_hints or []) if h and h.strip()]
    if hints:
        scored: list[tuple[int, dict[str, Any]]] = []
        for p in profiles:
            name = str(p.get("节点名称") or "")
            path_names = " ".join(
                str(x.get("名称") or "") for x in (p.get("路径") or []) if isinstance(x, dict)
            )
            blob = f"{name} {path_names}"
            score = sum(1 for h in hints if h in blob)
            if score:
                scored.append((score, p))
        scored.sort(key=lambda x: (-x[0], -(x[1].get("企业数") or 0)))
        picked = [p for _, p in scored[:limit]]
        if picked:
            return picked

    # 默认取企业数最多的若干节点
    ranked = sorted(profiles, key=lambda p: -(p.get("企业数") or 0))
    return ranked[:limit]


def find_anchors_for_nodes(
    chain_key: str,
    node_codes: list[str],
    *,
    per_node: int = 2,
) -> list[dict[str, Any]]:
    """取节点下锚点企业（仅 UID，不含真实名称）。"""
    code_set = {c for c in node_codes if c}
    if not code_set:
        return []
    hits: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for a in anchor_enterprises():
        chain = a.get("所属产业链") or a.get("产业链名称")
        if chain != chain_key:
            continue
        code = str(a.get("节点代码") or "")
        if code not in code_set:
            continue
        if counts.get(code, 0) >= per_node:
            continue
        counts[code] = counts.get(code, 0) + 1
        hits.append(
            {
                "客户UID": a.get("客户UID"),
                "节点代码": code,
                "节点名称": a.get("节点名称"),
                "链上分值": a.get("链上分值"),
                "节点内排名": a.get("节点内排名"),
                "推荐理由": a.get("推荐理由"),
                "财务快照": a.get("财务快照"),
                "结算快照": a.get("结算快照"),
            }
        )
    return hits


def supported_chains() -> list[str]:
    return list((chain_ratings().get("产业链评价") or {}).keys())
