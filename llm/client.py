"""赛题网关 LLM 客户端（OpenAI 兼容 / 通义千问 qwen3.7-plus）。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_ROOT / ".env")

DEFAULT_API_URL = "https://one-api-other.nowcoder.com/v1/chat/completions"
DEFAULT_MODEL = "qwen3.7-plus"


class LLMClient:
    """统一大模型调用：默认通义千问 qwen3.7-plus。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_key_backup: str | None = None,
        api_url: str | None = None,
        model: str | None = None,
        timeout: int = 90,
    ) -> None:
        self.api_key = (api_key or os.getenv("LLM_API_KEY", "")).strip()
        self.api_key_backup = (
            api_key_backup or os.getenv("LLM_API_KEY_BACKUP", "")
        ).strip()
        self.api_url = api_url or os.getenv("LLM_API_URL", DEFAULT_API_URL)
        self.model = model or os.getenv("LLM_MODEL", DEFAULT_MODEL)
        self.timeout = timeout
        self.verify_ssl = os.getenv("LLM_SSL_VERIFY", "true").lower() not in {
            "0",
            "false",
            "no",
        }
        # requests 在部分网络下 SSL 失败时，自动改用 curl
        self.prefer_curl = os.getenv("LLM_PREFER_CURL", "auto").lower()

        if not self.api_key:
            raise ValueError("未配置 LLM_API_KEY，请在 .env 中填写赛题 API Key")

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        model: str | None = None,
    ) -> str:
        """发送 chat/completions，主 key 失败时自动切备用 key。"""
        last_error: Exception | None = None
        keys = [self.api_key]
        if self.api_key_backup and self.api_key_backup != self.api_key:
            keys.append(self.api_key_backup)

        for key in keys:
            try:
                return self._request(
                    key=key,
                    messages=messages,
                    temperature=temperature,
                    model=model or self.model,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue

        raise RuntimeError(f"LLM 调用失败: {last_error}") from last_error

    def _request(
        self,
        *,
        key: str,
        messages: list[dict[str, str]],
        temperature: float,
        model: str,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }

        use_curl = self.prefer_curl == "true" or (
            self.prefer_curl == "auto" and shutil.which("curl.exe")
        )

        if use_curl and self.prefer_curl != "false":
            try:
                return self._request_via_curl(key=key, payload=payload)
            except Exception:
                if self.prefer_curl == "true":
                    raise
                # auto 模式下再尝试 requests

        return self._request_via_requests(key=key, payload=payload)

    def _request_via_requests(self, *, key: str, payload: dict[str, Any]) -> str:
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        response = requests.post(
            self.api_url,
            headers=headers,
            json=payload,
            timeout=self.timeout,
            verify=self.verify_ssl,
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")
        return response.json()["choices"][0]["message"]["content"]

    def _request_via_curl(self, *, key: str, payload: dict[str, Any]) -> str:
        curl_bin = shutil.which("curl.exe") or shutil.which("curl")
        if not curl_bin:
            raise RuntimeError("未找到 curl，无法回退调用")

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".json",
            delete=False,
        ) as fp:
            json.dump(payload, fp, ensure_ascii=False)
            payload_path = fp.name

        try:
            cmd = [
                curl_bin,
                "-sS",
                "-X",
                "POST",
                self.api_url,
                "-H",
                f"Authorization: Bearer {key}",
                "-H",
                "Content-Type: application/json",
                "-H",
                "Accept: application/json",
                "--data-binary",
                f"@{payload_path}",
                "--max-time",
                str(self.timeout),
            ]
            if not self.verify_ssl:
                cmd.append("-k")

            completed = subprocess.run(
                cmd,
                capture_output=True,
                timeout=self.timeout + 10,
            )
            stdout = completed.stdout.decode("utf-8", errors="replace")
            stderr = completed.stderr.decode("utf-8", errors="replace")
            if completed.returncode != 0:
                raise RuntimeError(f"curl 失败: {stderr or stdout}")

            result = json.loads(stdout)
            if "error" in result:
                raise RuntimeError(str(result["error"]))
            return result["choices"][0]["message"]["content"]
        finally:
            Path(payload_path).unlink(missing_ok=True)


def get_llm_client(**kwargs: Any) -> LLMClient:
    return LLMClient(**kwargs)
