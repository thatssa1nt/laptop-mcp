"""Unit tests for system diagnostics and command execution tools."""

from __future__ import annotations

import asyncio
import os

import pytest

from laptop_mcp import sys_tools


def test_sys_overview_returns_hardware_metrics() -> None:
    data = asyncio.run(sys_tools.sys_overview())
    assert data["ram"]["total_gb"] > 0
    assert data["cpu"]["logical_cores"] >= 1
    assert isinstance(data["disks"], list)
    assert isinstance(data["is_admin"], bool)


def test_top_processes_memory_and_io() -> None:
    mem_top = sys_tools.top_processes(sort_by="memory", limit=5)
    assert mem_top["total_processes"] >= 1
    assert len(mem_top["processes"]) <= 5
    if len(mem_top["processes"]) >= 2:
        assert mem_top["processes"][0]["memory_mb"] >= mem_top["processes"][1]["memory_mb"]

    io_top = sys_tools.top_processes(sort_by="io", limit=3)
    assert len(io_top["processes"]) <= 3


def test_kill_process_protects_self_and_system_pids() -> None:
    with pytest.raises(PermissionError):
        sys_tools.kill_process(0)
    with pytest.raises(PermissionError):
        sys_tools.kill_process(4)
    with pytest.raises(PermissionError):
        sys_tools.kill_process(os.getpid())


def test_run_command_utf8_and_timeout() -> None:
    res = asyncio.run(sys_tools.run_command("Write-Output 'Привет из PowerShell'", shell="powershell"))
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "Привет из PowerShell" in res["stdout"]

    timed = asyncio.run(
        sys_tools.run_command("Start-Sleep -Seconds 10", shell="powershell", timeout_seconds=1)
    )
    assert timed["timed_out"] is True


def test_run_command_blocks_dangerous_command() -> None:
    with pytest.raises(PermissionError):
        asyncio.run(sys_tools.run_command("format C: /y"))
