"""自然语言问题 → 结构化 ProjectInput。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from schemas.project import ProjectInput

# 常见产业链关键词（可扩展）
_CHAIN_ALIASES: dict[str, list[str]] = {
    "半导体": ["半导体", "芯片", "集成电路", "IC", "晶圆", "封测", "光刻"],
    "新能源车": ["新能源车", "新能源汽车", "电动车", "EV", "动力电池", "锂电"],
    "光伏": ["光伏", "太阳能", "硅片", "组件", "逆变器"],
    "人工智能": ["人工智能", "AI", "大模型", "算力"],
    "生物医药": ["生物医药", "制药", "创新药", "CXO"],
}

# 样例企业别名（用于从问题中抽取）
_ENTERPRISE_HINTS: dict[str, list[str]] = {
    "半导体": [
        "中芯国际",
        "华虹半导体",
        "韦尔股份",
        "兆易创新",
        "北方华创",
        "盛美上海",
        "华为",
        "台积电",
        "海光信息",
        "寒武纪",
    ],
    "新能源车": [
        "宁德时代",
        "比亚迪",
        "理想汽车",
        "蔚来",
        "小鹏",
        "国轩高科",
    ],
    "光伏": [
        "隆基绿能",
        "通威股份",
        "晶科能源",
        "天合光能",
        "晶澳科技",
    ],
}

_NON_ENTERPRISE_TERMS = {
    "信息",
    "基本信息",
    "经营情况",
    "新闻",
    "新闻舆情",
    "舆情",
    "风险",
    "产业链地位",
    "财务数据",
    "年报",
    "法律法规",
    "政策",
    "专利",
    "资质",
    "分析",
    "研究",
    "报告",
}


class QuestionParser:
    """将自然语言问题解析为可调度的项目输入。"""

    def parse(self, question: str, *, use_llm: bool = True) -> ProjectInput:
        text = (question or "").strip()
        if not text:
            raise ValueError("question 不能为空")

        chain = self._detect_chain(text)
        enterprises = self._detect_enterprises(text, chain)
        scope = self._detect_scope(text)

        if use_llm:
            try:
                enriched = self._enrich_with_llm(text, chain, enterprises, scope)
                if enriched:
                    return enriched
            except Exception:
                pass

        project_id = f"proj_{uuid.uuid4().hex[:10]}"
        return ProjectInput(
            project_id=project_id,
            industry_chain=chain or "综合产业",
            sample_enterprises=enterprises,
            evaluation_scope=scope,
            notes=text,
            trigger="question",
        )

    def _detect_chain(self, text: str) -> str:
        for chain, aliases in _CHAIN_ALIASES.items():
            for alias in aliases:
                if alias.lower() in text.lower() or alias in text:
                    return chain
        # 「XX产业链」模式
        m = re.search(r"([\u4e00-\u9fff]{2,12})产业链", text)
        if m:
            return m.group(1)
        m = re.search(r"评估[「\"']?([\u4e00-\u9fffA-Za-z0-9]{2,20})", text)
        if m:
            return m.group(1)
        return ""

    def _detect_enterprises(self, text: str, chain: str) -> list[str]:
        found: list[str] = []
        pool: list[str] = []
        if chain and chain in _ENTERPRISE_HINTS:
            pool.extend(_ENTERPRISE_HINTS[chain])
        for names in _ENTERPRISE_HINTS.values():
            pool.extend(names)
        # 去重保序
        seen: set[str] = set()
        uniq_pool: list[str] = []
        for n in pool:
            if n not in seen:
                seen.add(n)
                uniq_pool.append(n)

        for name in uniq_pool:
            if name in text and name not in found:
                found.append(name)

        # 「样本企业：A、B」/「企业A、企业B」粗提
        m = re.search(
            r"(?:样本企业|样本公司|企业|公司|样本)\s*[：:为是]\s*([^\n。；;]{2,80})",
            text,
        )
        if m:
            chunk = m.group(1)
            stop = {"分层", "评价", "评估", "景气", "分析", "报告", "做", "进行"}
            for part in re.split(r"[、,，/与和及\s]+", chunk):
                part = part.strip("「」\"'（）() ：:")
                if (
                    not part
                    or part in stop
                    or part in _NON_ENTERPRISE_TERMS
                    or any(s in part for s in ("分层", "评价", "评估", "景气度"))
                ):
                    continue
                if 2 <= len(part) <= 20 and part not in found:
                    found.append(part)
        return found[:8]

    @staticmethod
    def _detect_scope(text: str) -> str:
        if any(k in text for k in ("仅链", "只评链", "产业链景气", "链景气", "chain_only")):
            if not any(k in text for k in ("企业", "分层", "公司")):
                return "chain_only"
        return "full"

    def _enrich_with_llm(
        self,
        question: str,
        chain: str,
        enterprises: list[str],
        scope: str,
    ) -> ProjectInput | None:
        from llm.client import get_llm_client

        client = get_llm_client()
        prompt = (
            "从用户问题中抽取产业链评估任务，只返回 JSON：\n"
            '{"industry_chain":"...","sample_enterprises":["..."],'
            '"evaluation_scope":"full|chain_only","notes":"一句话摘要"}\n'
            f"规则抽取参考：chain={chain or '未知'}, enterprises={enterprises}, scope={scope}\n"
            f"用户问题：{question}"
        )
        content = client.chat(
            [
                {
                    "role": "system",
                    "content": "你是产业链评估任务解析器，只输出合法 JSON。",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.1,
        )
        data = self._extract_json(content)
        if not isinstance(data, dict):
            return None
        ic = str(data.get("industry_chain") or chain or "综合产业").strip()
        ents = data.get("sample_enterprises") or enterprises
        if not isinstance(ents, list):
            ents = enterprises
        ents = [
            str(e).strip()
            for e in ents
            if str(e).strip()
            and str(e).strip() not in _NON_ENTERPRISE_TERMS
            and str(e).strip() in question
        ]
        sc = str(data.get("evaluation_scope") or scope)
        if sc not in {"full", "chain_only"}:
            sc = scope
        return ProjectInput(
            project_id=f"proj_{uuid.uuid4().hex[:10]}",
            industry_chain=ic,
            sample_enterprises=ents,
            evaluation_scope=sc,
            notes=str(data.get("notes") or question),
            trigger="question",
        )

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        import json

        text = text.strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        if fence:
            text = fence.group(1).strip()
        else:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                text = text[start : end + 1]
        return json.loads(text)
