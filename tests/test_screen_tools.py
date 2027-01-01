"""Tests for on-demand DXcam/mss screen capture and live HTTP viewer endpoints."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Iterator

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from laptop_mcp.config import ServerConfig
from laptop_mcp.screen_tools import stream_manager
from laptop_mcp.server import build_http_app

TEST_TOKEN = "screen-test-token-987654"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def screen_server() -> Iterator[str]:
    stream_manager.stop()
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

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        server.should_exit = True
        raise RuntimeError("Screen test server failed to start.")

    yield base_url

    stream_manager.stop()
    server.should_exit = True
    thread.join(timeout=5)


def test_screen_stream_is_off_by_default_and_auth_protected(screen_server: str) -> None:
    # Unauthorized access rejected
    assert httpx.get(f"{screen_server}/viewer").status_code == 401
    assert httpx.get(f"{screen_server}/stream.mjpeg").status_code == 401
    assert httpx.get(f"{screen_server}/frame.jpg").status_code == 401

    # Viewer HTML loads with token, stream is OFF (409 on frame/stream)
    r_viewer = httpx.get(f"{screen_server}/s/{TEST_TOKEN}/viewer")
    assert r_viewer.status_code == 200
    assert "laptop-mcp" in r_viewer.text

    r_status = httpx.get(f"{screen_server}/s/{TEST_TOKEN}/stream_status.json")
    assert r_status.status_code == 200
    assert r_status.json()["running"] is False

    assert httpx.get(f"{screen_server}/s/{TEST_TOKEN}/frame.jpg").status_code == 409
    assert httpx.get(f"{screen_server}/s/{TEST_TOKEN}/stream.mjpeg").status_code == 409


def test_screen_tools_start_snapshot_frame_stop(screen_server: str) -> None:
    mcp_url = f"{screen_server}/s/{TEST_TOKEN}/mcp"

    async def _run() -> None:
        async with streamable_http_client(mcp_url) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                # One-shot snapshot while stream is OFF
                snap_res = await session.call_tool(
                    "screen_snapshot", {"max_width": 640, "quality": 60, "include_base64": False}
                )
                assert not snap_res.is_error
                snap_data = json.loads(snap_res.content[0].text)
                assert snap_data["backend"] in ("dxcam", "mss")
                assert snap_data["size_kb"] > 1.0

                # Start on-demand stream (up to 120 FPS capable)
                start_res = await session.call_tool(
                    "screen_stream_start", {"fps": 30, "quality": 60, "max_width": 640}
                )
                assert not start_res.is_error
                start_data = json.loads(start_res.content[0].text)
                assert start_data["running"] is True
                assert start_data["backend"] in ("dxcam", "mss")
                assert "/viewer" in start_data["viewer_url"]

                # Fetch a live JPEG frame over authenticated HTTP
                r_frame = httpx.get(f"{screen_server}/s/{TEST_TOKEN}/frame.jpg", timeout=5.0)
                assert r_frame.status_code == 200
                assert r_frame.headers["content-type"] == "image/jpeg"
                assert r_frame.content[:2] == b"\xff\xd8"  # Valid JPEG header

                # Rapid switch between monitor 0 -> -1 -> 0 must never deadlock or 409
                for mon in (0, -1, 0):
                    sw = await session.call_tool(
                        "screen_stream_start", {"monitor": mon, "fps": 30, "quality": 60, "max_width": 640}
                    )
                    assert not sw.is_error
                    r_sw = httpx.get(f"{screen_server}/s/{TEST_TOKEN}/frame.jpg", timeout=5.0)
                    assert r_sw.status_code == 200
                    assert r_sw.content[:2] == b"\xff\xd8"

                # Stop stream and verify 0 overhead state
                stop_res = await session.call_tool("screen_stream_stop", {})
                assert not stop_res.is_error
                stop_data = json.loads(stop_res.content[0].text)
                assert stop_data["running"] is False
                assert stop_data["was_running"] is True

    asyncio.run(_run())
