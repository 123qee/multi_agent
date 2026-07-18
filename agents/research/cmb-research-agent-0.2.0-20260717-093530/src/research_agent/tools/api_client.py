from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class ApiClientError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


@dataclass(frozen=True)
class ApiClientConfig:
    base_url: str
    timeout_seconds: float = 15.0
    max_retries: int = 2
    backoff_seconds: float = 0.5
    user_agent: str = "cmb-research-agent/0.2 (+controlled-server-research)"
    default_headers: dict[str, str] = field(default_factory=dict)
    require_https: bool = True
    max_response_bytes: int = 10_000_000
    # Search endpoints often use POST for a read-only query. Keep this opt-in so
    # transactional POST APIs are never retried implicitly.
    retry_post_on_transport_error: bool = False
    retry_rate_limit: bool = True

    def __post_init__(self) -> None:
        parsed = urllib.parse.urlparse(self.base_url)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("base_url must be absolute")
        if self.require_https and parsed.scheme.lower() != "https":
            raise ValueError("HTTPS is required for this API")
        if self.timeout_seconds <= 0 or self.max_response_bytes <= 0:
            raise ValueError("timeout and max_response_bytes must be positive")


@dataclass(frozen=True)
class ApiResponse:
    status_code: int
    url: str
    headers: dict[str, str]
    data: Any
    elapsed_ms: int


class ApiClient:
    """Small dependency-free JSON API client with bounded retries and response size."""

    def __init__(self, config: ApiClientConfig) -> None:
        self.config = config

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ApiResponse:
        return self.request_json("GET", path, params=params, headers=headers)

    def post_json(
        self,
        path: str,
        *,
        payload: dict[str, Any],
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ApiResponse:
        return self.request_json("POST", path, params=params, payload=payload, headers=headers)

    def get_text(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ApiResponse:
        """GET bounded UTF text for public RSS/XML endpoints."""
        url = self._build_url(path, params)
        request_headers = {
            "Accept": "application/rss+xml,application/xml,text/xml,text/plain;q=0.9",
            "User-Agent": self.config.user_agent,
            **self.config.default_headers,
            **(headers or {}),
        }
        last_error: ApiClientError | None = None
        for attempt in range(self.config.max_retries + 1):
            started = time.monotonic()
            request = urllib.request.Request(url, headers=request_headers, method="GET")
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.config.timeout_seconds,
                    context=ssl.create_default_context(),
                ) as response:
                    raw = response.read(self.config.max_response_bytes + 1)
                    if len(raw) > self.config.max_response_bytes:
                        raise ApiClientError("response exceeds configured size limit")
                    charset = response.headers.get_content_charset() or "utf-8"
                    try:
                        data = raw.decode(charset)
                    except (LookupError, UnicodeDecodeError) as exc:
                        raise ApiClientError("response is not valid text") from exc
                    return ApiResponse(
                        status_code=response.status,
                        url=self._safe_url(url),
                        headers={key.lower(): value for key, value in response.headers.items()},
                        data=data,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
            except urllib.error.HTTPError as exc:
                retryable = (
                    (exc.code == 429 and self.config.retry_rate_limit)
                    or 500 <= exc.code < 600
                )
                last_error = ApiClientError(
                    f"API HTTP {exc.code}", status_code=exc.code, retryable=retryable
                )
            except (urllib.error.URLError, TimeoutError, ssl.SSLError, ConnectionError) as exc:
                last_error = ApiClientError(
                    f"API network error: {self._network_error_type(exc)}", retryable=True
                )
            if attempt < self.config.max_retries and last_error and last_error.retryable:
                time.sleep(self.config.backoff_seconds * (2**attempt))
                continue
            break
        assert last_error is not None
        raise last_error

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> ApiResponse:
        method = method.upper()
        url = self._build_url(path, params)
        request_headers = {
            "Accept": "application/json",
            "User-Agent": self.config.user_agent,
            **self.config.default_headers,
            **(headers or {}),
        }
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        attempts = (
            self.config.max_retries + 1
            if method == "GET"
            or (method == "POST" and self.config.retry_post_on_transport_error)
            else 1
        )
        last_error: ApiClientError | None = None
        for attempt in range(attempts):
            started = time.monotonic()
            request = urllib.request.Request(
                url, data=body, headers=request_headers, method=method
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.config.timeout_seconds,
                    context=ssl.create_default_context(),
                ) as response:
                    raw = response.read(self.config.max_response_bytes + 1)
                    if len(raw) > self.config.max_response_bytes:
                        raise ApiClientError("response exceeds configured size limit")
                    try:
                        data = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ApiClientError("response is not valid UTF-8 JSON") from exc
                    return ApiResponse(
                        status_code=response.status,
                        url=self._safe_url(url),
                        headers={key.lower(): value for key, value in response.headers.items()},
                        data=data,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
            except urllib.error.HTTPError as exc:
                retryable = (
                    (exc.code == 429 and self.config.retry_rate_limit)
                    or 500 <= exc.code < 600
                )
                last_error = ApiClientError(
                    f"API HTTP {exc.code}", status_code=exc.code, retryable=retryable
                )
            except (urllib.error.URLError, TimeoutError, ssl.SSLError, ConnectionError) as exc:
                last_error = ApiClientError(
                    f"API network error: {self._network_error_type(exc)}", retryable=True
                )
            if attempt + 1 < attempts and last_error and last_error.retryable:
                time.sleep(self.config.backoff_seconds * (2**attempt))
                continue
            break
        assert last_error is not None
        raise last_error

    def _build_url(self, path: str, params: dict[str, Any] | None) -> str:
        base = self.config.base_url.rstrip("/") + "/"
        url = urllib.parse.urljoin(base, path.lstrip("/"))
        parsed_base = urllib.parse.urlparse(base)
        parsed_url = urllib.parse.urlparse(url)
        if parsed_url.netloc != parsed_base.netloc:
            raise ValueError("path cannot change API host")
        if params:
            clean = {key: value for key, value in params.items() if value is not None}
            query = urllib.parse.urlencode(clean, doseq=True)
            url = urllib.parse.urlunparse(parsed_url._replace(query=query))
        return url

    @staticmethod
    def _safe_url(url: str) -> str:
        parsed = urllib.parse.urlparse(url)
        return urllib.parse.urlunparse(parsed._replace(query="", fragment=""))

    @staticmethod
    def _network_error_type(exc: BaseException) -> str:
        """Expose only the transport exception class, never a URL or credential."""
        reason = getattr(exc, "reason", None)
        return type(reason if isinstance(reason, BaseException) else exc).__name__

