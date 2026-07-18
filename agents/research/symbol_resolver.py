"""企业名 → 证券代码/交易所 动态解析。

优先级：
1. 进程内缓存 / 少量种子表（离线兜底）
2. AKShare A 股代码表（stock_info_a_code_name）
3. Tushare stock_basic（配置了 TUSHARE_TOKEN 时）
4. 可选 LLM 消歧（仅在前几步多候选时）
"""

from __future__ import annotations

import logging
import os
import re
import threading
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

# 少量种子：离线/接口失败时兜底；正常在线以动态查询为准
_SEED_IDENTITIES: dict[str, tuple[str, str]] = {
    "中芯国际": ("688981", "SH"),
    "中芯国际集成电路制造有限公司": ("688981", "SH"),
    "北方华创": ("002371", "SZ"),
    "比亚迪": ("002594", "SZ"),
    "宁德时代": ("300750", "SZ"),
}

_SUFFIXES = ("股份有限公司", "有限责任公司", "有限公司", "集团股份", "集团", "股份", "公司")
_lock = threading.Lock()
_runtime_cache: dict[str, tuple[str, str] | None] = {}


def _normalize_name(name: str) -> str:
    key = (name or "").strip()
    key = re.sub(r"[\s（）()·・]+", "", key)
    for suffix in _SUFFIXES:
        if key.endswith(suffix) and len(key) > len(suffix) + 1:
            key = key[: -len(suffix)]
            break
    return key


def market_from_code(code: str) -> str:
    """按 A 股代码推断交易所；无法识别时默认 SZ。"""
    c = (code or "").strip().upper()
    if "." in c:
        suf = c.rsplit(".", 1)[-1]
        if suf in {"SH", "SS"}:
            return "SH"
        if suf in {"SZ", "ZK"}:
            return "SZ"
        if suf in {"BJ", "BJSE"}:
            return "BJ"
        if suf in {"HK", "HKG"}:
            return "HK"
        c = c.split(".", 1)[0]
    if c.startswith(("5", "6", "9")):
        return "SH"
    if c.startswith(("4", "8")) and len(c) == 6:
        return "BJ"
    return "SZ"


def _strip_code(code: str) -> str:
    c = str(code or "").strip().upper()
    if "." in c:
        c = c.split(".", 1)[0]
    # 去掉市场前缀
    c = re.sub(r"^(SH|SZ|BJ)", "", c)
    return c.zfill(6) if c.isdigit() and len(c) <= 6 else c


@lru_cache(maxsize=1)
def _load_akshare_a_share_map() -> dict[str, str]:
    """name -> code（6 位）。失败返回空表。"""
    try:
        import akshare as ak  # type: ignore

        df = ak.stock_info_a_code_name()
        if df is None or getattr(df, "empty", True):
            return {}
        cols = {str(c).lower(): c for c in df.columns}
        code_col = cols.get("code") or cols.get("证券代码") or list(df.columns)[0]
        name_col = cols.get("name") or cols.get("证券简称") or list(df.columns)[1]
        out: dict[str, str] = {}
        for _, row in df.iterrows():
            code = _strip_code(row[code_col])
            name = str(row[name_col] or "").strip()
            if not code or not name:
                continue
            out[name] = code
            out[_normalize_name(name)] = code
        logger.info("symbol_resolver: loaded %s A-share names from AKShare", len(out))
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("symbol_resolver: AKShare list failed: %s", exc)
        return {}


@lru_cache(maxsize=1)
def _load_tushare_a_share_map() -> dict[str, tuple[str, str]]:
    """name -> (symbol, market)。失败返回空表。"""
    token = (os.getenv("TUSHARE_TOKEN") or "").strip()
    if not token:
        return {}
    try:
        import tushare as ts  # type: ignore

        pro = ts.pro_api(token)
        df = pro.stock_basic(
            exchange="",
            list_status="L",
            fields="ts_code,symbol,name,market,exchange",
        )
        if df is None or getattr(df, "empty", True):
            return {}
        out: dict[str, tuple[str, str]] = {}
        for _, row in df.iterrows():
            name = str(row.get("name") or "").strip()
            symbol = _strip_code(row.get("symbol") or row.get("ts_code") or "")
            ts_code = str(row.get("ts_code") or "")
            market = market_from_code(ts_code or symbol)
            if not name or not symbol:
                continue
            out[name] = (symbol, market)
            out[_normalize_name(name)] = (symbol, market)
        logger.info("symbol_resolver: loaded %s names from Tushare", len(out))
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("symbol_resolver: Tushare stock_basic failed: %s", exc)
        return {}


def _match_in_name_map(name: str, mapping: dict[str, Any]) -> Any | None:
    key = (name or "").strip()
    norm = _normalize_name(key)
    if key in mapping:
        return mapping[key]
    if norm in mapping:
        return mapping[norm]
    # 简称包含匹配（避免过短误伤）
    if len(norm) >= 2:
        hits = []
        for k, v in mapping.items():
            kn = _normalize_name(str(k))
            if not kn or len(kn) < 2:
                continue
            if norm == kn or (norm in kn and len(norm) >= 3) or (kn in norm and len(kn) >= 3):
                hits.append((kn, v))
        if len(hits) == 1:
            return hits[0][1]
        if len(hits) > 1:
            # 优先完全相等长度最接近的
            hits.sort(key=lambda x: (abs(len(x[0]) - len(norm)), len(x[0])))
            # 若最短差距唯一则采用
            best = hits[0]
            if len(hits) == 1 or abs(len(best[0]) - len(norm)) < abs(len(hits[1][0]) - len(norm)):
                return best[1]
    return None


def _llm_pick_code(name: str, candidates: list[tuple[str, str]]) -> tuple[str, str] | None:
    """多候选时用 LLM 选一个；失败返回 None。"""
    if not candidates:
        return None
    if len(candidates) == 1:
        code = candidates[0][1]
        return (code, market_from_code(code))
    try:
        from llm.client import LLMClient

        lines = "\n".join(f"- {code} {n}" for n, code in candidates[:12])
        prompt = (
            f"企业名称：{name}\n候选A股：\n{lines}\n"
            "请只输出最匹配的一只股票的6位代码，不要解释。"
        )
        client = LLMClient()
        text = (client.chat([{"role": "user", "content": prompt}]) or "").strip()
        m = re.search(r"\b(\d{6})\b", text)
        if not m:
            return None
        code = m.group(1)
        for _n, c in candidates:
            if c == code:
                return (c, market_from_code(c))
        return (code, market_from_code(code))
    except Exception as exc:  # noqa: BLE001
        logger.warning("symbol_resolver: LLM disambiguation failed: %s", exc)
        return None


def _llm_resolve_code(name: str) -> tuple[str, str] | None:
    """无行情表时，请 LLM 给出 A 股代码；非上市公司返回 None。"""
    try:
        from llm.client import LLMClient

        prompt = (
            "你是证券代码助手。根据企业中文名给出其主上市 A 股（沪/深/北）6 位代码。"
            "若未在 A 股上市或无法确定，输出 NONE。\n"
            "只输出一行：CODE=<6位数字> 或 CODE=NONE\n"
            f"企业：{name}"
        )
        client = LLMClient()
        text = (client.chat([{"role": "user", "content": prompt}]) or "").strip().upper()
        if "NONE" in text and not re.search(r"\b\d{6}\b", text):
            return None
        m = re.search(r"\b(\d{6})\b", text)
        if not m:
            return None
        code = m.group(1)
        return (code, market_from_code(code))
    except Exception as exc:  # noqa: BLE001
        logger.warning("symbol_resolver: LLM resolve failed: %s", exc)
        return None


def resolve_listed_identity(
    name: str,
    *,
    use_llm: bool = False,
) -> tuple[str, str] | None:
    """解析企业对应 (symbol, market)。查不到返回 None（不编造）。"""
    key = (name or "").strip()
    if not key:
        return None

    with _lock:
        if key in _runtime_cache:
            return _runtime_cache[key]

    def _store(value: tuple[str, str] | None) -> tuple[str, str] | None:
        with _lock:
            _runtime_cache[key] = value
        return value

    # 1) 种子表（离线兜底）
    seed = _SEED_IDENTITIES.get(key) or _SEED_IDENTITIES.get(_normalize_name(key))
    if seed:
        return _store(seed)

    # 2) AKShare A 股代码表
    ak_map = _load_akshare_a_share_map()
    code = _match_in_name_map(key, ak_map)
    if isinstance(code, str) and code:
        return _store((code, market_from_code(code)))

    # 3) Tushare stock_basic
    ts_map = _load_tushare_a_share_map()
    hit = _match_in_name_map(key, ts_map)
    if isinstance(hit, tuple) and len(hit) == 2:
        return _store(hit)

    if not use_llm:
        return _store(None)

    # 4) 多候选消歧（行情表可用时）
    if ak_map:
        norm = _normalize_name(key)
        cands: list[tuple[str, str]] = []
        for n, c in ak_map.items():
            kn = _normalize_name(str(n))
            if norm and (norm in kn or kn in norm) and len(kn) >= 2:
                cands.append((str(n), str(c)))
        seen: set[str] = set()
        uniq: list[tuple[str, str]] = []
        for n, c in cands:
            if c in seen:
                continue
            seen.add(c)
            uniq.append((n, c))
        picked = _llm_pick_code(key, uniq)
        if picked:
            return _store(picked)

    # 5) 行情表不可用时，LLM 直接解析代码并交给行研后续源校验
    llm_hit = _llm_resolve_code(key)
    if llm_hit:
        logger.info("symbol_resolver: LLM resolved %s -> %s", key, llm_hit)
        return _store(llm_hit)

    return _store(None)


def resolve_many(
    names: list[str],
    *,
    use_llm: bool = False,
) -> dict[str, str]:
    """批量解析：企业名 → 证券代码（仅成功项）。"""
    out: dict[str, str] = {}
    for name in names:
        hit = resolve_listed_identity(name, use_llm=use_llm)
        if hit:
            out[name] = hit[0]
    return out
