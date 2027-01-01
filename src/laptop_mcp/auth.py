"""ASGI token authentication & dynamic LAN Host-header guard for HTTP and WebSockets."""

from __future__ import annotations

import hmac
import ipaddress
import json
import socket

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/mcp",
        "/app",
        "/viewer",
        "/stream.mjpeg",
        "/frame.jpg",
        "/stream_status.json",
        "/ws/input",
    }
)

_PREFIX_PATHS: tuple[str, ...] = (
    "/api/",
    "/static/",
)


def _extract_host_without_port(host_header: str) -> str:
    """Extract lowercase hostname/IP from a Host header (handles IPv6 brackets and ports)."""
    raw = host_header.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    host, _, port = raw.rpartition(":")
    if host and port.isascii() and port.isdigit():
        return host
    return raw


def is_allowed_host_header(host_header: str | None, extra_hosts: frozenset[str]) -> bool:
    """Allow localhost, local hostname, private/LAN/VPN IP literals, and explicit allowlist.

    Blocks arbitrary internet domain names (DNS rebinding protection) even when Wi-Fi
    acquires a DHCP IP address *after* the server started at Windows logon.
    """
    if not host_header:
        return False
    host = _extract_host_without_port(host_header)
    if not host:
        return False

    if host in {"localhost", "127.0.0.1", "::1"} or host in extra_hosts:
        return True

    local_names = {socket.gethostname().lower(), socket.getfqdn().lower()}
    if host in local_names:
        return True

    # Allow private/loopback/link-local/VPN IP literals (192.168.x.x, 10.x.x.x, 172.16-31.x.x, 26.x.x.x Radmin)
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return True
        if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.IPv4Network("26.0.0.0/8"):
            return True
        return False
    except ValueError:
        return False


class TokenAuthMiddleware:
    """Enforce Host validation and bearer/secret-path token auth for HTTP and WebSockets."""

    def __init__(
        self,
        app: ASGIApp,
        token: str,
        mcp_path: str = "/mcp",
        *,
        validate_host: bool = True,
        extra_allowed_hosts: list[str] | None = None,
    ) -> None:
        self.app = app
        self.token = token
        self.mcp_path = mcp_path.rstrip("/") or "/mcp"
        self.exact_paths = _EXACT_PATHS | {self.mcp_path}
        self.validate_host = validate_host
        self.extra_allowed_hosts = frozenset(
            _extract_host_without_port(h) for h in (extra_allowed_hosts or []) if h.strip()
        )

    def _is_path_allowed(self, rewritten: str) -> bool:
        if rewritten in self.exact_paths:
            return True
        return any(rewritten.startswith(prefix) for prefix in _PREFIX_PATHS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope["type"]
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET").upper()
        headers = Headers(scope=scope)

        if scope_type == "http" and path == "/health" and method == "GET":
            await self._send_json(send, 200, {"status": "ok"})
            return

        if self.validate_host:
            host_vals = headers.getlist("host")
            if len(host_vals) != 1 or not is_allowed_host_header(
                host_vals[0], self.extra_allowed_hosts
            ):
                if scope_type == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await self._send_json(send, 421, {"error": "Invalid Host header"})
                return

        if not self.token:
            await self.app(scope, receive, send)
            return

        # 1. Secret path prefix: /s/<token>/<subpath>
        if path.startswith("/s/"):
            rest = path[3:]
            candidate, sep, remainder = rest.partition("/")
            if sep and hmac.compare_digest(candidate, self.token):
                rewritten = "/" + remainder.rstrip("/") if remainder.rstrip("/") else "/app"
                if self._is_path_allowed(rewritten):
                    new_scope = dict(scope)
                    new_scope["path"] = rewritten
                    new_scope["raw_path"] = rewritten.encode("utf-8")
                    await self.app(new_scope, receive, send)
                    return

        # 2. Standard Authorization: Bearer <token> header
        auth_header = headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()
            if provided and hmac.compare_digest(provided, self.token):
                await self.app(scope, receive, send)
                return

        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return

        await self._send_json(
            send,
            401,
            {"error": "Unauthorized", "hint": "Use /s/<token>/app, /s/<token>/mcp, or Authorization: Bearer <token>"},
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
