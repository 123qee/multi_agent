from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .schemas import ResearchTask
from .workflow import ResearchWorkflow
from .evaluation import ResearchQuestionAnsweringAgent


class ResearchRequestHandler(BaseHTTPRequestHandler):
    workflow: ResearchWorkflow

    server_version = "CMBResearchAgent/0.1"

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        if self.path == "/health":
            self._json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "model": self.workflow.settings.model_name,
                    "qwen_enabled": self.workflow.qwen.enabled,
                },
            )
            return
        if self.path == "/v1/sources":
            self._json(HTTPStatus.OK, {"sources": self.workflow.registry.describe()})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        if self.path not in {"/v1/research", "/v1/qa"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("invalid request body size")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path == "/v1/qa":
                question = str(body.get("question", "")).strip()
                package_payload = body.get("research_package")
                if not question or not isinstance(package_payload, dict):
                    raise ValueError("question and research_package are required")
                result = ResearchQuestionAnsweringAgent().answer(package_payload, question)
            else:
                task = ResearchTask.from_dict(body)
                result = self.workflow.run(task).to_dict()
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request", "detail": str(exc)})
            return
        except Exception as exc:  # keep server boundary from exposing traceback
            self._json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "internal_error", "detail": type(exc).__name__},
            )
            return
        self._json(HTTPStatus.OK, result)

    def log_message(self, format: str, *args: Any) -> None:
        # Avoid writing request bodies or authorization headers to logs.
        super().log_message(format, *args)

    def _authorized(self) -> bool:
        expected = self.workflow.settings.api_token
        if not expected:
            return True
        supplied = self.headers.get("Authorization", "")
        if supplied == f"Bearer {expected}":
            return True
        self._json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return False

    def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def serve(workflow: ResearchWorkflow, host: str = "127.0.0.1", port: int = 8080) -> None:
    handler = type("BoundResearchRequestHandler", (ResearchRequestHandler,), {"workflow": workflow})
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Research Agent listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
