"""Authenticated REST API, WebSocket input channel, and Remote Control App routes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from laptop_mcp import fs_tools, input_tools, sys_tools
from laptop_mcp.safety import check_destructive_path, resolve_user_path
from laptop_mcp.screen_tools import list_monitors, stream_manager

logger = logging.getLogger(__name__)

UI_DIR = Path(__file__).parent / "ui"


def _error_json(exc: Exception, status: int = 400) -> JSONResponse:
    if isinstance(exc, PermissionError):
        status = 403
    elif isinstance(exc, FileNotFoundError):
        status = 404
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=status)


async def _parse_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def _app_index(_request: Request) -> Response:
    html_path = UI_DIR / "app.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


async def _static_asset(request: Request) -> Response:
    filename = request.path_params.get("filename", "")
    # Strict basename allowlist: prevents any path traversal
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return JSONResponse({"error": "Invalid asset name"}, status_code=400)
    asset = UI_DIR / filename
    if not asset.is_file():
        return JSONResponse({"error": "Not found"}, status_code=404)
    media = {
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".svg": "image/svg+xml",
    }.get(asset.suffix.lower(), "application/octet-stream")
    return Response(
        content=asset.read_bytes(),
        media_type=media,
        headers={"Cache-Control": "no-cache"},
    )


async def _api_overview(_request: Request) -> JSONResponse:
    try:
        overview = await sys_tools.sys_overview()
        overview["stream"] = stream_manager.status()
        overview["monitors"] = await asyncio.to_thread(list_monitors)
        return JSONResponse(overview)
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_monitors(_request: Request) -> JSONResponse:
    try:
        mons = await asyncio.to_thread(list_monitors)
        return JSONResponse({"monitors": mons, "active_monitor": stream_manager.get_active_monitor()})
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_display_mode(request: Request) -> JSONResponse:
    """Switch Windows multi-monitor topology via DisplaySwitch.exe (Win+P equivalent)."""
    try:
        body = await _parse_json_body(request)
        mode = str(body.get("mode", "")).strip().lower()
        flag_map = {
            "internal": "/internal",
            "external": "/external",
            "extend": "/extend",
            "clone": "/clone",
        }
        if mode not in flag_map:
            raise ValueError(f"Unsupported display mode: {mode!r}. Use internal, external, extend, or clone.")
        res = await sys_tools.run_command(
            f"DisplaySwitch.exe {flag_map[mode]}", shell="cmd", timeout_seconds=15
        )
        await asyncio.sleep(1.2)
        mons = await asyncio.to_thread(list_monitors)
        return JSONResponse({"ok": res["exit_code"] == 0, "mode": mode, "monitors": mons})
    except Exception as exc:
        return _error_json(exc)


async def _api_processes(request: Request) -> JSONResponse:
    try:
        sort_by = request.query_params.get("sort", "memory")
        if sort_by not in ("memory", "cpu", "io"):
            sort_by = "memory"
        limit = int(request.query_params.get("limit", "60"))
        data = await asyncio.to_thread(sys_tools.top_processes, sort_by=sort_by, limit=limit)
        return JSONResponse(data)
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_process_kill(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        pid = int(body["pid"])
        force = bool(body.get("force", True))
        res = await asyncio.to_thread(sys_tools.kill_process, pid=pid, force=force)
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _error_json(exc)


async def _api_startup(_request: Request) -> JSONResponse:
    try:
        data = await sys_tools.startup_and_tasks(include_microsoft_tasks=False)
        return JSONResponse(data)
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_stream_start(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        fps = int(body.get("fps", 60))
        quality = int(body.get("quality", 70))
        max_width = int(body.get("max_width", 1280))
        monitor = int(body.get("monitor", 0))
        backend = str(body.get("backend", "auto"))
        if backend not in ("auto", "dxcam", "mss"):
            backend = "auto"
        info = await asyncio.to_thread(
            stream_manager.start,
            fps=fps,
            quality=quality,
            max_width=max_width,
            monitor=monitor,
            backend=backend,
        )
        return JSONResponse({"ok": True, **info})
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_stream_stop(_request: Request) -> JSONResponse:
    try:
        info = await asyncio.to_thread(stream_manager.stop)
        return JSONResponse({"ok": True, **info})
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_cmd(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        command = str(body.get("command", "")).strip()
        shell = str(body.get("shell", "powershell"))
        if shell not in ("powershell", "cmd"):
            shell = "powershell"
        timeout_seconds = int(body.get("timeout_seconds", 120))
        working_dir = body.get("working_dir") or None
        res = await sys_tools.run_command(
            command=command,
            shell=shell,
            timeout_seconds=timeout_seconds,
            working_dir=working_dir,
        )
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _error_json(exc)


async def _api_files_list(request: Request) -> JSONResponse:
    try:
        raw_path = request.query_params.get("path", "C:\\")
        sort_by = request.query_params.get("sort", "name")
        if sort_by not in ("name", "size", "mtime"):
            sort_by = "name"
        data = await asyncio.to_thread(
            fs_tools.fs_list, path=raw_path, recursive=False, max_entries=500, sort_by=sort_by
        )
        return JSONResponse(data)
    except Exception as exc:
        return _error_json(exc)


async def _api_files_read(request: Request) -> JSONResponse:
    try:
        raw_path = request.query_params.get("path", "")
        data = await asyncio.to_thread(fs_tools.fs_read, path=raw_path, start_line=1, max_lines=1000)
        return JSONResponse(data)
    except Exception as exc:
        return _error_json(exc)


async def _api_files_write(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        res = await asyncio.to_thread(
            fs_tools.fs_write,
            path=str(body["path"]),
            content=str(body.get("content", "")),
            overwrite=True,
            create_dirs=True,
            backup=bool(body.get("backup", True)),
        )
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _error_json(exc)


async def _api_files_delete(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        res = await asyncio.to_thread(
            fs_tools.fs_delete,
            path=str(body["path"]),
            recursive=bool(body.get("recursive", False)),
            dry_run=bool(body.get("dry_run", False)),
        )
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _error_json(exc)


async def _api_files_download(request: Request) -> Response:
    try:
        raw_path = request.query_params.get("path", "")
        target = resolve_user_path(raw_path)
        if not target.is_file():
            return JSONResponse({"error": f"File not found: {target}"}, status_code=404)
        return FileResponse(path=str(target), filename=target.name)
    except Exception as exc:
        return _error_json(exc)


async def _api_files_upload(request: Request) -> JSONResponse:
    try:
        target_dir_raw = request.query_params.get("dir", "")
        target_dir = resolve_user_path(target_dir_raw)
        if not target_dir.is_dir():
            raise NotADirectoryError(f"Target directory does not exist: {target_dir}")

        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "filename"):
            raise ValueError("Missing multipart 'file' field.")

        safe_name = os.path.basename(str(upload.filename or "upload.bin")).strip()
        if not safe_name or safe_name in {".", ".."}:
            raise ValueError("Invalid upload filename.")

        dest = (target_dir / safe_name).resolve()
        blocked = check_destructive_path(dest)
        if blocked:
            raise PermissionError(blocked)

        content = await upload.read()
        dest.write_bytes(content)
        return JSONResponse({"ok": True, "path": str(dest), "size_bytes": len(content)})
    except Exception as exc:
        return _error_json(exc)


async def _api_clipboard_get(_request: Request) -> JSONResponse:
    try:
        data = await asyncio.to_thread(input_tools.clipboard_get)
        return JSONResponse({"ok": True, **data})
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_clipboard_set(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        text = str(body.get("text", ""))
        res = await asyncio.to_thread(input_tools.clipboard_set, text)
        if body.get("paste"):
            await asyncio.to_thread(input_tools.send_hotkey, ["ctrl", "v"])
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _error_json(exc, 500)


async def _api_hotkey(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        keys = body.get("keys")
        if not isinstance(keys, list) or not keys:
            raise ValueError("Expected non-empty 'keys' list.")
        res = await asyncio.to_thread(input_tools.send_hotkey, [str(k) for k in keys])
        return JSONResponse(res)
    except Exception as exc:
        return _error_json(exc)


async def _api_power(request: Request) -> JSONResponse:
    try:
        body = await _parse_json_body(request)
        action = str(body.get("action", "")).strip().lower()
        if action == "reboot":
            res = await sys_tools.run_command("shutdown.exe /r /f /t 3", shell="cmd", timeout_seconds=15)
            return JSONResponse({"ok": res["exit_code"] == 0, "action": action, **res})
        if action == "shutdown":
            res = await sys_tools.run_command("shutdown.exe /s /f /t 3", shell="cmd", timeout_seconds=15)
            return JSONResponse({"ok": res["exit_code"] == 0, "action": action, **res})
        if action == "sleep":
            # Detached so HTTP response returns cleanly before S3 suspend
            ps = (
                "Start-Process powershell -WindowStyle Hidden -ArgumentList "
                "'-NoProfile -Command \"Start-Sleep 1; Add-Type -AssemblyName System.Windows.Forms; "
                "[System.Windows.Forms.Application]::SetSuspendState([System.Windows.Forms.PowerState]::Suspend, $false, $false)\"'"
            )
            res = await sys_tools.run_command(ps, shell="powershell", timeout_seconds=15)
            return JSONResponse({"ok": res["exit_code"] == 0, "action": action})
        if action == "restart_explorer":
            ps = "Stop-Process -Name explorer -Force -ErrorAction SilentlyContinue; Start-Sleep 1; if (-not (Get-Process explorer -ErrorAction SilentlyContinue)) { Start-Process explorer.exe }"
            res = await sys_tools.run_command(ps, shell="powershell", timeout_seconds=20)
            return JSONResponse({"ok": res["exit_code"] == 0, "action": action})
        if action == "clean_temp":
            ps = (
                "Get-ChildItem $env:TEMP, 'C:\\Windows\\Temp' -Force -ErrorAction SilentlyContinue | "
                "Remove-Item -Recurse -Force -ErrorAction SilentlyContinue; "
                "Write-Output ([math]::Round(((Get-PSDrive C).Free / 1GB), 2))"
            )
            res = await sys_tools.run_command(ps, shell="powershell", timeout_seconds=90)
            return JSONResponse({"ok": True, "action": action, "free_c_gb": res["stdout"].strip()})
        raise ValueError(f"Unknown power/maintenance action: {action!r}")
    except Exception as exc:
        return _error_json(exc)


async def _ws_input(websocket: WebSocket) -> None:
    """Low-latency bidirectional WebSocket channel for mouse and keyboard control."""
    await websocket.accept()
    try:
        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            try:
                if kind == "mouse":
                    mon_val = msg.get("monitor")
                    await asyncio.to_thread(
                        input_tools.mouse_action,
                        action=msg.get("action", "move"),
                        x_norm=float(msg.get("x", 0.0)),
                        y_norm=float(msg.get("y", 0.0)),
                        button=msg.get("button", "left"),
                        monitor=int(mon_val) if mon_val is not None else None,
                    )
                elif kind == "scroll":
                    mon_val = msg.get("monitor")
                    await asyncio.to_thread(
                        input_tools.mouse_scroll,
                        delta=int(msg.get("delta", 0)),
                        x_norm=msg.get("x"),
                        y_norm=msg.get("y"),
                        monitor=int(mon_val) if mon_val is not None else None,
                    )
                elif kind == "key":
                    await asyncio.to_thread(
                        input_tools.key_press,
                        key=str(msg.get("key", "")),
                        action=msg.get("action", "press"),
                        ctrl=bool(msg.get("ctrl", False)),
                        alt=bool(msg.get("alt", False)),
                        shift=bool(msg.get("shift", False)),
                        meta=bool(msg.get("meta", False)),
                    )
                elif kind == "text":
                    await asyncio.to_thread(input_tools.type_text, str(msg.get("text", "")))
                elif kind == "hotkey":
                    keys = msg.get("keys") or []
                    if isinstance(keys, list) and keys:
                        await asyncio.to_thread(input_tools.send_hotkey, [str(k) for k in keys])
                elif kind == "ping":
                    await websocket.send_json({"type": "pong", "t": msg.get("t")})
            except Exception as exc:
                await websocket.send_json({"type": "error", "error": str(exc)})
    except WebSocketDisconnect:
        return


def get_routes() -> list[BaseRoute]:
    """Return all Starlette HTTP and WebSocket routes for the Remote Control App."""
    return [
        Route("/app", _app_index, methods=["GET"]),
        Route("/static/{filename:str}", _static_asset, methods=["GET"]),
        Route("/api/overview", _api_overview, methods=["GET"]),
        Route("/api/monitors", _api_monitors, methods=["GET"]),
        Route("/api/display_mode", _api_display_mode, methods=["POST"]),
        Route("/api/processes", _api_processes, methods=["GET"]),
        Route("/api/processes/kill", _api_process_kill, methods=["POST"]),
        Route("/api/startup", _api_startup, methods=["GET"]),
        Route("/api/stream/start", _api_stream_start, methods=["POST"]),
        Route("/api/stream/stop", _api_stream_stop, methods=["POST"]),
        Route("/api/cmd", _api_cmd, methods=["POST"]),
        Route("/api/files", _api_files_list, methods=["GET"]),
        Route("/api/files/read", _api_files_read, methods=["GET"]),
        Route("/api/files/write", _api_files_write, methods=["POST"]),
        Route("/api/files/delete", _api_files_delete, methods=["POST"]),
        Route("/api/files/download", _api_files_download, methods=["GET"]),
        Route("/api/files/upload", _api_files_upload, methods=["POST"]),
        Route("/api/clipboard", _api_clipboard_get, methods=["GET"]),
        Route("/api/clipboard", _api_clipboard_set, methods=["POST"]),
        Route("/api/hotkey", _api_hotkey, methods=["POST"]),
        Route("/api/power", _api_power, methods=["POST"]),
        WebSocketRoute("/ws/input", _ws_input),
    ]
