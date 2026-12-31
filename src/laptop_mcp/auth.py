"""ASGI token authentication middleware for Streamable HTTP MCP and live viewer endpoints."""

from __future__ import annotations

import hmac
import json

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_ALLOWED_SUBPATHS: frozenset[str] = frozenset(
    {
        "/mcp",
        "/viewer",
        "/stream.mjpeg",
        "/frame.jpg",
        "/stream_status.json",
    }
)


class TokenAuthMiddleware:
    """Enforce bearer or secret-path token auth while keeping `/health` accessible.

    Accepted forms when `token` is non-empty:
      1. Secret path prefix: `/s/<TOKEN>/mcp` (and `/viewer`, `/stream.mjpeg`, `/frame.jpg`, `/stream_status.json`)
      2. Header auth: `Authorization: Bearer <TOKEN>`
      3. `GET /health` returns minimal `{"status": "ok"}` without exposing host metadata.
    """

    def __init__(self, app: ASGIApp, token: str, mcp_path: str = "/mcp") -> None:
        self.app = app
        self.token = token
        self.mcp_path = mcp_path.rstrip("/") or "/mcp"
        self.allowed_paths = _ALLOWED_SUBPATHS | {self.mcp_path}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET").upper()

        if path == "/health" and method == "GET":
            await self._send_json(send, 200, {"status": "ok"})
            return

        if not self.token:
            await self.app(scope, receive, send)
            return

        # 1. Secret path prefix: /s/<token>/<subpath>
        if path.startswith("/s/"):
            rest = path[3:]
            candidate, sep, remainder = rest.partition("/")
            if sep and hmac.compare_digest(candidate, self.token):
                rewritten = "/" + remainder.rstrip("/")
                if rewritten in self.allowed_paths:
                    new_scope = dict(scope)
                    new_scope["path"] = rewritten
                    new_scope["raw_path"] = rewritten.encode("utf-8")
                    await self.app(new_scope, receive, send)
                    return

        # 2. Standard Authorization: Bearer <token> header
        headers = Headers(scope=scope)
        auth_header = headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()
            if provided and hmac.compare_digest(provided, self.token):
                await self.app(scope, receive, send)
                return

        await self._send_json(
            send,
            401,
            {"error": "Unauthorized", "hint": "Use /s/<token>/mcp or Authorization: Bearer <token>"},
        )

    @staticmethod
    async def _send_json(send: Send, status: int, payload: dict[str, str]) -> None:
        body = json.dumps(payload).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
