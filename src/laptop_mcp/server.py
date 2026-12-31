"""MCP server assembly, tool registration, HTTP/stdio runner, and CLI."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from laptop_mcp import fs_tools, sys_tools
from laptop_mcp.auth import TokenAuthMiddleware
from laptop_mcp.config import (
    ServerConfig,
    build_allowed_hosts,
    detect_lan_ipv4_addresses,
    load_config,
)

SERVER_INSTRUCTIONS = (
    "Remote Windows laptop administration and optimization MCP server. "
    "Before performing aggressive system cleanup or registry/service modifications, "
    "inspect sys_overview, top_processes, startup_and_tasks, and create a restore point "
    "with create_restore_point."
)


def create_mcp_server() -> MCPServer:
    """Create and register all filesystem, diagnostics, and system tools on an MCPServer."""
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

    return mcp


def build_http_app(cfg: ServerConfig, mcp: MCPServer | None = None) -> ASGIApp:
    """Build the authenticated Streamable HTTP ASGI app for uvicorn."""
    server = mcp or create_mcp_server()

    if cfg.allow_any_host:
        transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        allowed_hosts = build_allowed_hosts(cfg.extra_allowed_hosts)
        transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            validate_host=True,
            validate_origin=False,
        )

    starlette_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=transport_security,
        host=cfg.host,
    )

    return TokenAuthMiddleware(
        app=starlette_app,
        token="" if cfg.no_auth else cfg.token,
        mcp_path="/mcp",
    )


def _print_banner(cfg: ServerConfig) -> None:
    """Print connection URLs and ready-to-paste Antigravity mcp_config.json snippet to stderr."""
    lan_ips = detect_lan_ipv4_addresses()
    primary_ip = lan_ips[0] if lan_ips else "127.0.0.1"
    admin_flag = sys_tools.is_admin()

    path_suffix = f"/s/{cfg.token}/mcp" if (cfg.token and not cfg.no_auth) else "/mcp"
    primary_url = f"http://{primary_ip}:{cfg.port}{path_suffix}"
    local_url = f"http://127.0.0.1:{cfg.port}{path_suffix}"

    snippet = json.dumps(
        {"mcpServers": {"laptop": {"url": primary_url}}},
        indent=2,
    )

    lines = [
        "",
        "=" * 68,
        "  laptop-mcp (Streamable HTTP) is starting",
        "=" * 68,
        f"  Bind address : {cfg.host}:{cfg.port}",
        f"  Admin rights : {'YES (full cleanup ready)' if admin_flag else 'NO (restart as Admin for services/DISM/restore point)'}",
        f"  Local URL    : {local_url}",
        f"  LAN URL      : {primary_url}",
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
        description="Lightweight Windows LAN MCP server for diagnostics and system optimization.",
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


def main(argv: list[str] | None = None) -> None:
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    args = parse_args(argv)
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
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
