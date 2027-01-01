"""Integration tests for Remote Control Web App REST API, file transfer, and WebSocket."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path
from typing import Iterator

import httpx
import pytest
import uvicorn
import websockets

from laptop_mcp import input_tools
from laptop_mcp.config import ServerConfig
from laptop_mcp.server import build_http_app

TEST_TOKEN = "webapp-test-token-424242"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def app_server() -> Iterator[tuple[str, int]]:
    port = _free_port()
    cfg = ServerConfig(
        host="127.0.0.1",
        port=port,
        transport="streamable-http",
        token=TEST_TOKEN,
        no_auth=False,
    )
    app = build_http_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        server.should_exit = True
        raise RuntimeError("Web app test server did not start.")

    yield base, port

    server.should_exit = True
    thread.join(timeout=5)


def test_app_assets_and_auth(app_server: tuple[str, int]) -> None:
    base, _ = app_server

    assert httpx.get(f"{base}/app").status_code == 401
    assert httpx.get(f"{base}/api/overview").status_code == 401
    assert httpx.get(f"{base}/static/app.js").status_code == 401

    r_html = httpx.get(f"{base}/s/{TEST_TOKEN}/app")
    assert r_html.status_code == 200
    assert "Laptop Remote" in r_html.text

    r_css = httpx.get(f"{base}/s/{TEST_TOKEN}/static/app.css")
    assert r_css.status_code == 200
    assert "color-scheme" in r_css.text

    r_js = httpx.get(f"{base}/s/{TEST_TOKEN}/static/app.js")
    assert r_js.status_code == 200
    assert "ws/input" in r_js.text

    # Path traversal blocked
    assert httpx.get(f"{base}/s/{TEST_TOKEN}/static/..%2Fserver.py").status_code in (400, 404)


def test_rest_overview_cmd_and_file_transfer(
    app_server: tuple[str, int], tmp_path: Path
) -> None:
    base, _ = app_server
    prefix = f"{base}/s/{TEST_TOKEN}"

    ov = httpx.get(f"{prefix}/api/overview", timeout=20.0)
    assert ov.status_code == 200
    assert ov.json()["ram"]["total_gb"] > 0

    cmd = httpx.post(
        f"{prefix}/api/cmd",
        json={"command": "Write-Output 'Привет WebApp'", "shell": "powershell"},
        timeout=20.0,
    )
    assert cmd.status_code == 200
    assert "Привет WebApp" in cmd.json()["stdout"]

    # Upload -> List -> Read -> Write -> Download -> Delete
    up = httpx.post(
        f"{prefix}/api/files/upload",
        params={"dir": str(tmp_path)},
        files={"file": ("hello.txt", "строка 1\n".encode("utf-8"), "text/plain")},
    )
    assert up.status_code == 200
    uploaded_path = up.json()["path"]

    listed = httpx.get(f"{prefix}/api/files", params={"path": str(tmp_path)})
    assert listed.status_code == 200
    assert any(e["name"] == "hello.txt" for e in listed.json()["entries"])

    rd = httpx.get(f"{prefix}/api/files/read", params={"path": uploaded_path})
    assert rd.status_code == 200
    assert rd.json()["content"] == "строка 1"

    wr = httpx.post(
        f"{prefix}/api/files/write",
        json={"path": uploaded_path, "content": "обновлено\n", "backup": False},
    )
    assert wr.status_code == 200

    dl = httpx.get(f"{prefix}/api/files/download", params={"path": uploaded_path})
    assert dl.status_code == 200
    assert dl.content.decode("utf-8").splitlines() == ["обновлено"]

    rm = httpx.post(f"{prefix}/api/files/delete", json={"path": uploaded_path})
    assert rm.status_code == 200
    assert not Path(uploaded_path).exists()


def test_input_websocket_auth_and_ping(app_server: tuple[str, int]) -> None:
    _, port = app_server

    async def _run() -> None:
        # Unauthorized WebSocket must be rejected
        with pytest.raises(Exception):
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws/input") as ws:
                await ws.recv()

        # Authenticated WebSocket responds to ping
        async with websockets.connect(f"ws://127.0.0.1:{port}/s/{TEST_TOKEN}/ws/input") as ws:
            await ws.send('{"type":"ping","t":123}')
            raw = await asyncio.wait_for(ws.recv(), timeout=3.0)
            assert '"pong"' in raw
            assert "123" in raw

    asyncio.run(_run())


def test_input_tools_coordinate_and_unicode_helpers() -> None:
    assert input_tools._norm_to_abs(-0.5, 1.5) == (0, 65535, 0)
    assert input_tools._norm_to_abs(0.5, 0.5) == (32768, 32768, 0)

    # Multi-monitor virtual desktop mapping: Monitor 1 (1366x768) + Monitor 2 Sony TV (1360x768 at x=1366)
    vdesk = (0, 0, 2726, 768)
    mon2 = (1366, 0, 1360, 768)
    dx_left, dy_top, vflag = input_tools._norm_to_abs(0.0, 0.0, monitor_rect=mon2, virtual_bounds=vdesk)
    assert vflag == input_tools.MOUSEEVENTF_VIRTUALDESK
    assert 32800 <= dx_left <= 32900  # ~50.1% across 2726px virtual desktop
    assert dy_top == 0

    dx_right, dy_bot, _ = input_tools._norm_to_abs(1.0, 1.0, monitor_rect=mon2, virtual_bounds=vdesk)
    assert dx_right == 65535
    assert dy_bot == 65535

    uni = input_tools._unicode_inputs("Привет")
    assert len(uni) == 12  # 6 chars * (keydown + keyup)
    assert input_tools.KEY_TO_VK["enter"] == 0x0D
    assert input_tools.KEY_TO_VK["win"] == 0x5B


def test_monitors_endpoint(app_server: tuple[str, int]) -> None:
    base, _ = app_server
    r = httpx.get(f"{base}/s/{TEST_TOKEN}/api/monitors", timeout=10.0)
    assert r.status_code == 200
    data = r.json()
    assert len(data["monitors"]) >= 1
    assert data["monitors"][0]["index"] == 0
