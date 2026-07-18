from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import Settings


@dataclass(frozen=True)
class ModelResult:
    text: str
    model: str
    response_id: str | None
    usage: dict[str, Any]
    complete: bool


class QwenGateway:
    """Evidence-only model gateway supporting two OpenAI-compatible API styles."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings.qwen_api_key)

    def synthesize(self, prompt: str, *, reasoning_effort: str = "medium") -> ModelResult:
        if not self.settings.qwen_api_key:
            raise RuntimeError("QWEN_API_KEY/DASHSCOPE_API_KEY is not configured")
        style = self.settings.qwen_api_style.strip().lower()
        if style not in {"chat_completions", "responses"}:
            raise RuntimeError(f"unsupported QWEN_API_STYLE: {style}")
        endpoint = (
            self.settings.qwen_base_url.rstrip("/")
            + "/"
            + self.settings.qwen_api_path.lstrip("/")
        )
        if style == "chat_completions":
            payload = {
                "model": self.settings.model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": self.settings.qwen_temperature,
            }
        else:
            payload = {
                "model": self.settings.model_name,
                "input": prompt,
                "temperature": self.settings.qwen_temperature,
                "reasoning": {"effort": reasoning_effort},
                "tool_choice": "none",
            }
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.settings.qwen_api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.settings.qwen_timeout_seconds,
                context=ssl.create_default_context(),
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            safe_message = exc.read(1000).decode("utf-8", errors="replace")
            raise RuntimeError(f"Qwen API HTTP {exc.code}: {safe_message}") from exc
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, ConnectionError) as exc:
            # 检索规划 HyDE 依赖本网关；传输层失败应转为 RuntimeError，避免整次 research 中断
            raise RuntimeError(f"Qwen API network error: {exc}") from exc
        if style == "chat_completions":
            choices = body.get("choices", [])
            first = choices[0] if choices and isinstance(choices[0], dict) else {}
            message = first.get("message", {}) if isinstance(first, dict) else {}
            text = message.get("content", "") if isinstance(message, dict) else ""
            complete = bool(str(text).strip())
        else:
            text_parts: list[str] = []
            for output in body.get("output", []):
                if output.get("type") != "message":
                    continue
                for content in output.get("content", []):
                    if content.get("type") == "output_text":
                        text_parts.append(content.get("text", ""))
            text = "\n".join(text_parts).strip()
            complete = body.get("status") == "completed"
        return ModelResult(
            text=str(text).strip(),
            model=body.get("model", self.settings.model_name),
            response_id=body.get("id"),
            usage=body.get("usage", {}),
            complete=complete,
        )
