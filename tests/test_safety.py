"""Unit tests for safety guardrails."""

from __future__ import annotations

from pathlib import Path

import pytest

from laptop_mcp.safety import (
    check_command_safety,
    check_destructive_path,
    create_backup,
    truncate_text,
)


@pytest.mark.parametrize(
    "raw_path",
    [
        "C:\\",
        "D:\\",
        "C:\\Windows",
        "C:\\Windows\\System32",
        "C:\\Windows\\System32\\cmd.exe",
        "C:\\Windows\\SysWOW64\\kernel32.dll",
        "C:\\Windows\\WinSxS\\something",
        "C:\\Program Files",
        "C:\\Users",
    ],
)
def test_check_destructive_path_blocks_critical_paths(raw_path: str) -> None:
    reason = check_destructive_path(Path(raw_path))
    assert reason is not None


def test_check_destructive_path_blocks_user_profile_root() -> None:
    reason = check_destructive_path(Path.home().resolve())
    assert reason is not None


def test_check_destructive_path_allows_temp_and_workspace_files(tmp_path: Path) -> None:
    target = tmp_path / "cache.tmp"
    assert check_destructive_path(target) is None
    assert check_destructive_path(Path("C:\\Windows\\Temp\\old.log")) is None
    assert (
        check_destructive_path(Path("C:\\Windows\\SoftwareDistribution\\Download\\abc")) is None
    )


@pytest.mark.parametrize(
    "cmd",
    [
        "format C: /fs:NTFS",
        "diskpart /s wipe.txt",
        "Remove-Item C:\\ -Recurse -Force",
        "Remove-Item 'C:\\Windows\\System32\\drivers' -Force",
        "bcdedit /delete {current}",
    ],
)
def test_check_command_safety_blocks_catastrophic_commands(cmd: str) -> None:
    assert check_command_safety(cmd) is not None


@pytest.mark.parametrize(
    "cmd",
    [
        "Get-Service | Select-Object -First 5",
        "DISM /Online /Cleanup-Image /CheckHealth",
        "Remove-Item -Path $env:TEMP\\* -Recurse -Force",
    ],
)
def test_check_command_safety_allows_normal_admin_commands(cmd: str) -> None:
    assert check_command_safety(cmd) is None


def test_create_backup_creates_bak_and_timestamped_copy(tmp_path: Path) -> None:
    f = tmp_path / "config.ini"
    f.write_text("v1", encoding="utf-8")

    b1 = create_backup(f)
    assert b1 is not None
    assert b1.name == "config.ini.bak"
    assert b1.read_text(encoding="utf-8") == "v1"

    f.write_text("v2", encoding="utf-8")
    b2 = create_backup(f)
    assert b2 is not None
    assert b2 != b1
    assert b2.read_text(encoding="utf-8") == "v2"


def test_truncate_text() -> None:
    short, flag = truncate_text("hello", max_chars=10)
    assert short == "hello"
    assert flag is False

    long_out, flag2 = truncate_text("x" * 50, max_chars=10)
    assert flag2 is True
    assert "truncated 40 chars" in long_out
