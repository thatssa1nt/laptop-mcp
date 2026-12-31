"""End-to-end Streamable HTTP integration tests for laptop-mcp."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path
from typing import Iterator

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from laptop_mcp.config import ServerConfig
from laptop_mcp.server import build_http_app

TEST_TOKEN = "test-secret-token-123456"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def running_server() -> Iterator[tuple[str, int]]:
    port = _free_port()
    cfg = ServerConfig(
        host="127.0.0.1",
        port=port,
        transport="streamable-http",
        token=TEST_TOKEN,
        no_auth=False,
        allow_any_host=False,
    )
    app = build_http_app(cfg)
    uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(uv_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=0.5)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        server.should_exit = True
        raise RuntimeError("Test uvicorn server did not become healthy in time.")

    yield base_url, port

    server.should_exit = True
    thread.join(timeout=5)


def test_health_and_auth_guards(running_server: tuple[str, int]) -> None:
    base_url, _ = running_server

    # /health returns minimal status without auth
    r_health = httpx.get(f"{base_url}/health")
    assert r_health.status_code == 200
    assert r_health.json() == {"status": "ok"}

    # Unauthenticated /mcp is rejected with 401
    r_no_auth = httpx.post(
        f"{base_url}/mcp",
        headers={"Content-Type": "application/json"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r_no_auth.status_code == 401

    # Wrong token path is rejected with 401
    r_bad_path = httpx.post(
        f"{base_url}/s/wrong-token/mcp",
        headers={"Content-Type": "application/json"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r_bad_path.status_code == 401

    # DNS rebinding protection rejects unknown Host headers with 421
    r_bad_host = httpx.post(
        f"{base_url}/s/{TEST_TOKEN}/mcp",
        headers={
            "Host": "evil.attacker.example",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r_bad_host.status_code == 421

    # Dynamic private LAN IP Host header is accepted (resilient to Wi-Fi DHCP after logon)
    r_lan_host = httpx.get(
        f"{base_url}/s/{TEST_TOKEN}/viewer",
        headers={"Host": "192.168.99.99:8765"},
    )
    assert r_lan_host.status_code == 200


def test_streamable_http_secret_path_client_full_flow(
    running_server: tuple[str, int], tmp_path: Path
) -> None:
    base_url, _ = running_server
    endpoint = f"{base_url}/s/{TEST_TOKEN}/mcp"
    probe_file = tmp_path / "mcp_probe.txt"

    async def _exercise() -> None:
        async with streamable_http_client(endpoint) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                expected = {
                    "fs_list",
                    "fs_read",
                    "fs_write",
                    "fs_edit",
                    "fs_move",
                    "fs_delete",
                    "disk_hogs",
                    "sys_overview",
                    "top_processes",
                    "startup_and_tasks",
                    "services_and_apps",
                    "kill_process",
                    "create_restore_point",
                    "run_command",
                }
                assert expected.issubset(tool_names)

                # Call fs_write -> fs_read -> fs_delete over real Streamable HTTP
                write_res = await session.call_tool(
                    "fs_write",
                    {"path": str(probe_file), "content": "hello from mcp\n"},
                )
                assert not write_res.is_error
                assert probe_file.read_text(encoding="utf-8") == "hello from mcp\n"

                read_res = await session.call_tool("fs_read", {"path": str(probe_file)})
                assert not read_res.is_error
                payload = json.loads(read_res.content[0].text)
                assert payload["content"] == "hello from mcp"

                del_res = await session.call_tool("fs_delete", {"path": str(probe_file)})
                assert not del_res.is_error
                assert not probe_file.exists()

    asyncio.run(_exercise())


def test_streamable_http_bearer_header_auth(running_server: tuple[str, int]) -> None:
    base_url, _ = running_server
    endpoint = f"{base_url}/mcp"

    async def _exercise() -> None:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {TEST_TOKEN}"}
        ) as http_client:
            async with streamable_http_client(endpoint, http_client=http_client) as (
                read_stream,
                write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_resp = await session.list_tools()
                    assert len(tools_resp.tools) >= 14

    asyncio.run(_exercise())
