"""MCP server assembly, tool registration, live screen viewer routes, and CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp

from laptop_mcp import fs_tools, input_tools, sys_tools, web_app
from laptop_mcp.auth import TokenAuthMiddleware
from laptop_mcp.config import (
    ServerConfig,
    build_allowed_hosts,
    detect_lan_ipv4_addresses,
    load_config,
)
from laptop_mcp.screen_tools import VIEWER_HTML, list_monitors, stream_manager

SERVER_INSTRUCTIONS = (
    "Remote Windows laptop administration, optimization, and on-demand screen viewing MCP server. "
    "Before performing aggressive system cleanup or registry/service modifications, "
    "inspect sys_overview, top_processes, startup_and_tasks, and create a restore point "
    "with create_restore_point. Screen streaming stays OFF by default (0% CPU) until started "
    "with screen_stream_start and should be stopped with screen_stream_stop when done."
)

_ACTIVE_CFG: ServerConfig | None = None


def _stream_urls() -> dict[str, str]:
    """Compute authenticated viewer/MJPEG/snapshot URLs based on active config."""
    cfg = _ACTIVE_CFG
    if cfg is None:
        return {}
    lan_ips = detect_lan_ipv4_addresses()
    ip = lan_ips[0] if lan_ips else "127.0.0.1"
    prefix = f"/s/{cfg.token}" if (cfg.token and not cfg.no_auth) else ""
    base = f"http://{ip}:{cfg.port}{prefix}"
    return {
        "viewer_url": f"{base}/viewer",
        "mjpeg_url": f"{base}/stream.mjpeg",
        "frame_url": f"{base}/frame.jpg",
    }


def create_mcp_server() -> MCPServer:
    """Create and register all filesystem, diagnostics, system, and screen tools."""
    mcp = MCPServer(
        name="laptop-mcp",
        instructions=SERVER_INSTRUCTIONS,
    )

    # --- File system tools ---

    @mcp.tool()
    def fs_list(
        path: str,
        recursive: bool = False,
        max_entries: int = 200,
        sort_by: Literal["name", "size", "mtime"] = "name",
    ) -> dict[str, Any]:
        """List files and subdirectories in a path with sizes and modified timestamps."""
        return fs_tools.fs_list(
            path=path,
            recursive=recursive,
            max_entries=max_entries,
            sort_by=sort_by,
        )

    @mcp.tool()
    def fs_read(
        path: str,
        start_line: int = 1,
        max_lines: int = 400,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        """Read text file contents with line pagination and automatic encoding fallback."""
        return fs_tools.fs_read(
            path=path,
            start_line=start_line,
            max_lines=max_lines,
            encoding=encoding,
        )

    @mcp.tool()
    def fs_write(
        path: str,
        content: str,
        overwrite: bool = True,
        create_dirs: bool = True,
        backup: bool = True,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        """Create or overwrite a text file (creates a .bak backup by default when overwriting)."""
        return fs_tools.fs_write(
            path=path,
            content=content,
            overwrite=overwrite,
            create_dirs=create_dirs,
            backup=backup,
            encoding=encoding,
        )

    @mcp.tool()
    def fs_edit(
        path: str,
        old_text: str,
        new_text: str,
        replace_all: bool = False,
        backup: bool = True,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        """Replace exact text inside an existing file with an automatic .bak backup."""
        return fs_tools.fs_edit(
            path=path,
            old_text=old_text,
            new_text=new_text,
            replace_all=replace_all,
            backup=backup,
            encoding=encoding,
        )

    @mcp.tool()
    def fs_move(src: str, dst: str, overwrite: bool = False) -> dict[str, Any]:
        """Move or rename a file or folder safely."""
        return fs_tools.fs_move(src=src, dst=dst, overwrite=overwrite)

    @mcp.tool()
    def fs_delete(
        path: str,
        recursive: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Delete a file or directory (blocks critical Windows system paths; supports dry_run)."""
        return fs_tools.fs_delete(path=path, recursive=recursive, dry_run=dry_run)

    @mcp.tool()
    def disk_hogs(
        root_path: str = "C:\\",
        top_n: int = 20,
        include_common_caches: bool = True,
    ) -> dict[str, Any]:
        """Scan largest folders/files under root_path plus common Windows temp and browser caches."""
        return fs_tools.disk_hogs(
            root_path=root_path,
            top_n=top_n,
            include_common_caches=include_common_caches,
        )

    # --- Diagnostics & Windows optimization tools ---

    @mcp.tool()
    async def sys_overview() -> dict[str, Any]:
        """Get CPU, RAM, pagefile, disk (SSD vs HDD), active power plan, uptime, and admin status."""
        return await sys_tools.sys_overview()

    @mcp.tool()
    def top_processes(
        sort_by: Literal["memory", "cpu", "io"] = "memory",
        limit: int = 25,
    ) -> dict[str, Any]:
        """List top running processes sorted by memory, CPU, or disk I/O."""
        return sys_tools.top_processes(sort_by=sort_by, limit=limit)

    @mcp.tool()
    async def startup_and_tasks(include_microsoft_tasks: bool = False) -> dict[str, Any]:
        """Inspect Windows Registry Run keys, Startup folders, and active Scheduled Tasks."""
        return await sys_tools.startup_and_tasks(
            include_microsoft_tasks=include_microsoft_tasks
        )

    @mcp.tool()
    async def services_and_apps(
        services_filter: Literal["running", "all", "auto"] = "running",
        include_uwp: bool = True,
        limit: int = 120,
    ) -> dict[str, Any]:
        """List Windows services, installed desktop programs, and preinstalled UWP/Store apps."""
        return await sys_tools.services_and_apps(
            services_filter=services_filter,
            include_uwp=include_uwp,
            limit=limit,
        )

    @mcp.tool()
    def kill_process(pid: int, force: bool = True) -> dict[str, Any]:
        """Terminate a process by PID (protects critical Windows system processes and self)."""
        return sys_tools.kill_process(pid=pid, force=force)

    @mcp.tool()
    async def create_restore_point(
        description: str = "Before laptop-mcp optimization",
    ) -> dict[str, Any]:
        """Create a Windows System Restore point before making system-level changes."""
        return await sys_tools.create_restore_point(description=description)

    @mcp.tool()
    async def run_command(
        command: str,
        shell: Literal["powershell", "cmd"] = "powershell",
        timeout_seconds: int = 120,
        working_dir: str | None = None,
    ) -> dict[str, Any]:
        """Run a PowerShell or CMD command with UTF-8 output, timeout, and destructive-command guards."""
        return await sys_tools.run_command(
            command=command,
            shell=shell,
            timeout_seconds=timeout_seconds,
            working_dir=working_dir,
        )

    # --- On-demand high-FPS screen capture & live streaming tools (OFF by default) ---

    @mcp.tool()
    async def screen_snapshot(
        monitor: int = 0,
        max_width: int = 1280,
        quality: int = 75,
        save_path: str | None = None,
        include_base64: bool = True,
    ) -> dict[str, Any]:
        """Take a single on-demand screenshot (DXcam DXGI with mss fallback) without starting a stream."""
        return await asyncio.to_thread(
            stream_manager.snapshot,
            monitor=monitor,
            max_width=max_width,
            quality=quality,
            save_path=save_path,
            include_base64=include_base64,
        )

    @mcp.tool()
    async def screen_stream_start(
        fps: int = 60,
        quality: int = 70,
        max_width: int = 1280,
        monitor: int = 0,
        backend: Literal["auto", "dxcam", "mss"] = "auto",
    ) -> dict[str, Any]:
        """Start on-demand high-FPS screen capture (up to 120 FPS via DXcam DXGI) and enable /viewer & /stream.mjpeg."""
        info = await asyncio.to_thread(
            stream_manager.start,
            fps=fps,
            quality=quality,
            max_width=max_width,
            monitor=monitor,
            backend=backend,
        )
        info.update(_stream_urls())
        return info

    @mcp.tool()
    async def screen_stream_stop() -> dict[str, Any]:
        """Stop screen capture stream and release DXGI resources to return CPU/RAM overhead to zero."""
        return await asyncio.to_thread(stream_manager.stop)

    @mcp.tool()
    def screen_monitors() -> dict[str, Any]:
        """List all connected monitors (0=Primary, 1=Second/TV, -1=All combined) with resolutions and coordinates."""
        return {"monitors": list_monitors(), "active_monitor": stream_manager.get_active_monitor()}

    @mcp.tool()
    def screen_stream_status() -> dict[str, Any]:
        """Check whether the live screen stream is running, active backend (dxcam/mss), FPS, and viewer URLs."""
        info = stream_manager.status()
        info.update(_stream_urls())
        return info

    # --- Native mouse, keyboard (Unicode/Cyrillic), hotkey, and clipboard tools ---

    @mcp.tool()
    async def mouse_click(
        x_norm: float,
        y_norm: float,
        button: Literal["left", "right", "middle"] = "left",
        action: Literal["click", "dblclick", "move"] = "click",
        monitor: int | None = None,
    ) -> dict[str, Any]:
        """Click or move the mouse at normalized screen coordinates (0.0..1.0) on the chosen monitor (0, 1, or -1)."""
        return await asyncio.to_thread(
            input_tools.mouse_action,
            action=action,
            x_norm=x_norm,
            y_norm=y_norm,
            button=button,
            monitor=monitor,
        )

    @mcp.tool()
    async def type_text(text: str) -> dict[str, Any]:
        """Type Unicode text (Latin, Cyrillic, symbols) into the focused window on the laptop."""
        return await asyncio.to_thread(input_tools.type_text, text)

    @mcp.tool()
    async def send_hotkey(keys: list[str]) -> dict[str, Any]:
        """Press a hotkey chord on the laptop (e.g. ['win', 'r'] or ['ctrl', 'shift', 'esc'])."""
        return await asyncio.to_thread(input_tools.send_hotkey, keys)

    @mcp.tool()
    async def clipboard_get() -> dict[str, Any]:
        """Read text currently stored in the laptop's Windows clipboard."""
        return await asyncio.to_thread(input_tools.clipboard_get)

    @mcp.tool()
    async def clipboard_set(text: str) -> dict[str, Any]:
        """Set text into the laptop's Windows clipboard."""
        return await asyncio.to_thread(input_tools.clipboard_set, text)

    return mcp


async def _viewer_endpoint(_request: Request) -> HTMLResponse:
    return HTMLResponse(VIEWER_HTML)


async def _stream_status_endpoint(_request: Request) -> JSONResponse:
    return JSONResponse(stream_manager.status())


async def _frame_endpoint(_request: Request) -> Response:
    jpeg = await asyncio.to_thread(stream_manager.get_latest_jpeg, wait_timeout=0.5)
    if not jpeg:
        return JSONResponse(
            {"error": "Screen stream is stopped. Call screen_stream_start first."},
            status_code=409,
        )
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def _mjpeg_endpoint(_request: Request) -> Response:
    if not stream_manager.status()["running"]:
        return JSONResponse(
            {"error": "Screen stream is stopped. Call screen_stream_start first."},
            status_code=409,
        )
    return StreamingResponse(
        stream_manager.mjpeg_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )


def build_http_app(cfg: ServerConfig, mcp: MCPServer | None = None) -> ASGIApp:
    """Build the authenticated Streamable HTTP + live screen viewer ASGI app."""
    global _ACTIVE_CFG
    _ACTIVE_CFG = cfg

    server = mcp or create_mcp_server()

    # Host-header DNS rebinding protection is enforced dynamically in TokenAuthMiddleware
    # so Wi-Fi acquiring a DHCP IP *after* Windows logon autostart never causes 421 errors.
    transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    starlette_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=transport_security,
        host=cfg.host,
    )

    starlette_app.router.routes.extend(
        [
            Route("/viewer", _viewer_endpoint, methods=["GET"]),
            Route("/stream_status.json", _stream_status_endpoint, methods=["GET"]),
            Route("/frame.jpg", _frame_endpoint, methods=["GET"]),
            Route("/stream.mjpeg", _mjpeg_endpoint, methods=["GET"]),
            *web_app.get_routes(),
        ]
    )

    return TokenAuthMiddleware(
        app=starlette_app,
        token="" if cfg.no_auth else cfg.token,
        mcp_path="/mcp",
        validate_host=not cfg.allow_any_host,
        extra_allowed_hosts=cfg.extra_allowed_hosts,
    )


def _print_banner(cfg: ServerConfig) -> None:
    """Print connection URLs and ready-to-paste Antigravity mcp_config.json snippet to stderr."""
    lan_ips = detect_lan_ipv4_addresses()
    primary_ip = lan_ips[0] if lan_ips else "127.0.0.1"
    admin_flag = sys_tools.is_admin()

    prefix = f"/s/{cfg.token}" if (cfg.token and not cfg.no_auth) else ""
    primary_url = f"http://{primary_ip}:{cfg.port}{prefix}/mcp"
    app_url = f"http://{primary_ip}:{cfg.port}{prefix}/app"
    viewer_url = f"http://{primary_ip}:{cfg.port}{prefix}/viewer"
    local_url = f"http://127.0.0.1:{cfg.port}{prefix}/mcp"

    snippet = json.dumps(
        {"mcpServers": {"laptop": {"url": primary_url}}},
        indent=2,
    )

    lines = [
        "",
        "=" * 68,
        "  laptop-mcp (Remote Admin App + MCP + 120 FPS Screen) is starting",
        "=" * 68,
        f"  Bind address : {cfg.host}:{cfg.port}",
        f"  Admin rights : {'YES (full cleanup ready)' if admin_flag else 'NO (restart as Admin for services/DISM/restore point)'}",
        f"  Remote App   : {app_url}",
        f"  LAN MCP URL  : {primary_url}",
        f"  Local MCP    : {local_url}",
        f"  Screen View  : {viewer_url}  (OFF until screen_stream_start)",
    ]
    if len(lan_ips) > 1:
        lines.append(f"  Other IPs    : {', '.join(lan_ips[1:])}")
    lines.extend(
        [
            "",
            "  Paste into Antigravity ~/.gemini/config/mcp_config.json:",
            snippet,
            "=" * 68,
            "",
        ]
    )
    print("\n".join(lines), file=sys.stderr, flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        prog="laptop-mcp",
        description="Lightweight Windows LAN MCP server for diagnostics, optimization, and on-demand screen viewing.",
    )
    parser.add_argument(
        "--transport",
        choices=["streamable-http", "stdio"],
        default=None,
        help="MCP transport mode (default: streamable-http).",
    )
    parser.add_argument("--host", default=None, help="Bind host for HTTP mode (default: 0.0.0.0).")
    parser.add_argument("--port", type=int, default=None, help="Bind port for HTTP mode (default: 8765).")
    parser.add_argument("--token", default=None, help="Auth token (default: read/generate in .env).")
    parser.add_argument("--env-file", type=Path, default=None, help="Path to .env file.")
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable token auth (only safe on 127.0.0.1).",
    )
    parser.add_argument(
        "--allow-any-host",
        action="store_true",
        help="Disable Host header allowlist (useful behind tunnels/proxies).",
    )
    return parser.parse_args(argv)


def _ensure_stdio_for_windowless(log_dir: Path | None = None) -> None:
    """When launched under pythonw.exe on Windows, sys.stdout/sys.stderr are None.

    Redirect them to a local server.log (or os.devnull) so logging and uvicorn
    never fail with AttributeError: 'NoneType' object has no attribute 'isatty'.
    """
    import os

    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        target = (log_dir or Path.cwd()) / "server.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = open(target, "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main(argv: list[str] | None = None) -> None:
    """CLI entry point."""
    args = parse_args(argv)
    _ensure_stdio_for_windowless(args.env_file.parent if args.env_file else None)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    cfg = load_config(
        host=args.host,
        port=args.port,
        transport=args.transport,
        token=args.token,
        no_auth=args.no_auth,
        allow_any_host=args.allow_any_host or None,
        env_file=args.env_file,
    )

    mcp = create_mcp_server()
    if cfg.transport == "stdio":
        mcp.run(transport="stdio")
        return

    _print_banner(cfg)
    app = build_http_app(cfg, mcp=mcp)
    try:
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info", use_colors=False)
    finally:
        stream_manager.stop()


if __name__ == "__main__":
    main()
