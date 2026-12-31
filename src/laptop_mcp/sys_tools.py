"""System diagnostics, process control, and Windows administration tools."""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import platform
import socket
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Literal

import psutil

from laptop_mcp.safety import (
    PROTECTED_PROCESS_NAMES,
    check_command_safety,
    resolve_user_path,
    truncate_text,
)


def is_admin() -> bool:
    """Return True if the server process currently holds Administrator/root privileges."""
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _terminate_process_tree(pid: int) -> None:
    """Forcefully terminate a subprocess and all of its children."""
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    children = parent.children(recursive=True)
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    try:
        parent.kill()
    except psutil.Error:
        pass


async def run_command(
    command: str,
    shell: Literal["powershell", "cmd"] = "powershell",
    timeout_seconds: int = 120,
    working_dir: str | None = None,
) -> dict[str, Any]:
    """Execute a PowerShell or CMD command with UTF-8 output, timeout, and safety checks."""
    if not command or not command.strip():
        raise ValueError("command must not be empty.")

    blocked = check_command_safety(command)
    if blocked:
        raise PermissionError(blocked)

    timeout_seconds = max(1, min(timeout_seconds, 600))
    cwd = str(resolve_user_path(working_dir)) if working_dir else None

    if os.name == "nt":
        if shell == "powershell":
            wrapped = (
                "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                f"{command}"
            )
            args = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                wrapped,
            ]
        else:
            args = ["cmd.exe", "/d", "/c", f"chcp 65001 >nul & {command}"]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        args = ["/bin/sh", "-c", command]
        creationflags = 0

    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        creationflags=creationflags,
    )

    timed_out = False
    try:
        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        timed_out = True
        _terminate_process_tree(proc.pid)
        try:
            raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=5)
        except Exception:
            raw_out, raw_err = b"", b""

    duration = round(time.monotonic() - started, 3)
    stdout_text, out_trunc = truncate_text(raw_out.decode("utf-8", errors="replace"), 30_000)
    stderr_text, err_trunc = truncate_text(raw_err.decode("utf-8", errors="replace"), 15_000)

    return {
        "exit_code": proc.returncode,
        "timed_out": timed_out,
        "duration_sec": duration,
        "is_admin": is_admin(),
        "stdout": stdout_text,
        "stderr": stderr_text,
        "truncated": out_trunc or err_trunc,
    }


async def _run_ps_json(ps_script: str, timeout_seconds: int = 30) -> Any:
    """Run a read-only PowerShell snippet returning JSON, returning parsed Python data or None."""
    if os.name != "nt":
        return None
    res = await run_command(ps_script, shell="powershell", timeout_seconds=timeout_seconds)
    if res["exit_code"] != 0 or not res["stdout"].strip():
        return None
    try:
        return json.loads(res["stdout"].strip())
    except json.JSONDecodeError:
        return None


async def sys_overview() -> dict[str, Any]:
    """Collect a comprehensive hardware/OS health snapshot (CPU, RAM, swap, disks, SSD/HDD, power plan)."""
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    freq = psutil.cpu_freq()
    cpu_pct = psutil.cpu_percent(interval=0.25)
    boot_ts = psutil.boot_time()
    uptime_hours = round((time.time() - boot_ts) / 3600, 2)

    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        disks.append(
            {
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total_gb": round(usage.total / (1024**3), 2),
                "used_gb": round(usage.used / (1024**3), 2),
                "free_gb": round(usage.free / (1024**3), 2),
                "used_percent": usage.percent,
            }
        )

    extra_win: dict[str, Any] = {}
    if os.name == "nt":
        ps_info = await _run_ps_json(
            """
            $cs = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model, TotalPhysicalMemory
            $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed
            $os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber, FreePhysicalMemory
            $phys = @(Get-PhysicalDisk -ErrorAction SilentlyContinue | Select-Object FriendlyName, MediaType, HealthStatus, @{N='SizeGB';E={[math]::Round($_.Size/1GB,1)}})
            $power = (powercfg /getactivescheme) 2>$null
            $page = @(Get-CimInstance Win32_PageFileUsage -ErrorAction SilentlyContinue | Select-Object Name, AllocatedBaseSize, CurrentUsage, PeakUsage)
            @{
              computer = $cs
              cpu_model = $cpu
              os_detail = $os
              physical_disks = $phys
              active_power_plan = $power
              pagefiles = $page
            } | ConvertTo-Json -Depth 4 -Compress
            """,
            timeout_seconds=25,
        )
        if isinstance(ps_info, dict):
            extra_win = ps_info

    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "is_admin": is_admin(),
        "boot_time_utc": datetime.fromtimestamp(boot_ts, tz=timezone.utc).isoformat(),
        "uptime_hours": uptime_hours,
        "cpu": {
            "physical_cores": psutil.cpu_count(logical=False),
            "logical_cores": psutil.cpu_count(logical=True),
            "usage_percent": cpu_pct,
            "current_mhz": round(freq.current, 1) if freq else None,
            "max_mhz": round(freq.max, 1) if freq else None,
        },
        "ram": {
            "total_gb": round(vm.total / (1024**3), 2),
            "used_gb": round(vm.used / (1024**3), 2),
            "available_gb": round(vm.available / (1024**3), 2),
            "used_percent": vm.percent,
        },
        "swap_pagefile": {
            "total_gb": round(swap.total / (1024**3), 2),
            "used_gb": round(swap.used / (1024**3), 2),
            "free_gb": round(swap.free / (1024**3), 2),
            "used_percent": swap.percent,
        },
        "disks": disks,
        "windows_details": extra_win,
    }


def top_processes(
    sort_by: Literal["memory", "cpu", "io"] = "memory",
    limit: int = 25,
) -> dict[str, Any]:
    """Return top running processes sorted by memory, CPU, or disk I/O."""
    limit = max(1, min(limit, 100))

    # Prime CPU percentages so the second read returns real utilization.
    procs: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            proc.cpu_percent(interval=None)
            procs.append(proc)
        except psutil.Error:
            continue

    if sort_by == "cpu":
        time.sleep(0.35)

    rows: list[dict[str, Any]] = []
    for proc in procs:
        try:
            with proc.oneshot():
                mem = proc.memory_info()
                mem_mb = round(mem.rss / (1024 * 1024), 2)
                cpu_pct = round(proc.cpu_percent(interval=None), 1)
                io_read_mb = 0.0
                io_write_mb = 0.0
                try:
                    io = proc.io_counters()
                    io_read_mb = round(io.read_bytes / (1024 * 1024), 2)
                    io_write_mb = round(io.write_bytes / (1024 * 1024), 2)
                except (psutil.Error, AttributeError):
                    pass

                try:
                    exe = proc.exe()
                except psutil.Error:
                    exe = ""

                try:
                    cmd = " ".join(proc.cmdline())[:220]
                except psutil.Error:
                    cmd = ""

                rows.append(
                    {
                        "pid": proc.pid,
                        "name": proc.name(),
                        "memory_mb": mem_mb,
                        "memory_percent": round(proc.memory_percent(), 2),
                        "cpu_percent": cpu_pct,
                        "io_read_mb": io_read_mb,
                        "io_write_mb": io_write_mb,
                        "threads": proc.num_threads(),
                        "exe": exe,
                        "cmdline": cmd,
                    }
                )
        except psutil.Error:
            continue

    if sort_by == "cpu":
        rows.sort(key=lambda r: (r["cpu_percent"], r["memory_mb"]), reverse=True)
    elif sort_by == "io":
        rows.sort(key=lambda r: (r["io_read_mb"] + r["io_write_mb"], r["memory_mb"]), reverse=True)
    else:
        rows.sort(key=lambda r: r["memory_mb"], reverse=True)

    return {
        "sort_by": sort_by,
        "total_processes": len(rows),
        "processes": rows[:limit],
    }


async def startup_and_tasks(include_microsoft_tasks: bool = False) -> dict[str, Any]:
    """List Windows startup entries (Registry Run keys, Startup folders) and Scheduled Tasks."""
    if os.name != "nt":
        return {"error": "startup_and_tasks is currently implemented for Windows."}

    ms_filter = "" if include_microsoft_tasks else "| Where-Object { $_.TaskPath -notlike '\\Microsoft\\*' }"
    ps_script = f"""
    $runKeys = @(
      'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run',
      'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run',
      'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Run'
    )
    $regItems = @()
    foreach ($k in $runKeys) {{
      if (Test-Path $k) {{
        $props = Get-ItemProperty -Path $k
        foreach ($p in $props.PSObject.Properties) {{
          if ($p.Name -notmatch '^PS(Path|ParentPath|ChildName|Drive|Provider)$') {{
            $regItems += [PSCustomObject]@{{ Source = $k; Name = $p.Name; Command = [string]$p.Value }}
          }}
        }}
      }}
    }}

    $startupDirs = @(
      "$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\Startup",
      "$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
    )
    $folderItems = @()
    foreach ($d in $startupDirs) {{
      if (Test-Path $d) {{
        Get-ChildItem -Path $d -ErrorAction SilentlyContinue | ForEach-Object {{
          $folderItems += [PSCustomObject]@{{ Source = $d; Name = $_.Name; Path = $_.FullName }}
        }}
      }}
    }}

    $tasks = @(
      Get-ScheduledTask -ErrorAction SilentlyContinue {ms_filter} |
      Where-Object {{ $_.State -ne 'Disabled' }} |
      Select-Object -First 100 TaskName, TaskPath, State, @{{N='Actions';E={{($_.Actions | ForEach-Object {{ "$($_.Execute) $($_.Arguments)" }}) -join '; '}}}}
    )

    @{{
      registry_run = $regItems
      startup_folders = $folderItems
      scheduled_tasks = $tasks
    }} | ConvertTo-Json -Depth 4 -Compress
    """
    data = await _run_ps_json(ps_script, timeout_seconds=30)
    return data if isinstance(data, dict) else {"error": "Failed to query Windows startup items."}


async def services_and_apps(
    services_filter: Literal["running", "all", "auto"] = "running",
    include_uwp: bool = True,
    limit: int = 120,
) -> dict[str, Any]:
    """List Windows services, installed Win32 programs, and optionally UWP/Store apps."""
    if os.name != "nt":
        return {"error": "services_and_apps is currently implemented for Windows."}

    limit = max(10, min(limit, 400))
    if services_filter == "running":
        svc_where = "| Where-Object { $_.Status -eq 'Running' }"
    elif services_filter == "auto":
        svc_where = "| Where-Object { $_.StartType -eq 'Automatic' }"
    else:
        svc_where = ""

    uwp_block = (
        "@(Get-AppxPackage -ErrorAction SilentlyContinue | Select-Object -First 120 Name, Publisher, Version)"
        if include_uwp
        else "@()"
    )

    ps_script = f"""
    $services = @(
      Get-Service -ErrorAction SilentlyContinue {svc_where} |
      Select-Object -First {limit} Name, DisplayName, @{{N='Status';E={{$_.Status.ToString()}}}}, @{{N='StartType';E={{$_.StartType.ToString()}}}}
    )

    $uninstallPaths = @(
      'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
      'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
      'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'
    )
    $apps = @(
      Get-ItemProperty $uninstallPaths -ErrorAction SilentlyContinue |
      Where-Object {{ $_.DisplayName }} |
      Sort-Object DisplayName -Unique |
      Select-Object -First {limit} DisplayName, DisplayVersion, Publisher, EstimatedSize
    )

    $uwp = {uwp_block}

    @{{
      services_filter = '{services_filter}'
      services_count = $services.Count
      services = $services
      installed_apps_count = $apps.Count
      installed_apps = $apps
      uwp_apps_count = $uwp.Count
      uwp_apps = $uwp
    }} | ConvertTo-Json -Depth 4 -Compress
    """
    data = await _run_ps_json(ps_script, timeout_seconds=40)
    return data if isinstance(data, dict) else {"error": "Failed to query services and installed apps."}


def kill_process(pid: int, force: bool = True) -> dict[str, Any]:
    """Terminate a process by PID, protecting critical Windows processes and self."""
    if pid <= 4:
        raise PermissionError(f"Refusing to kill system PID {pid}.")
    if pid == os.getpid():
        raise PermissionError("Refusing to kill the laptop-mcp server process itself.")

    try:
        proc = psutil.Process(pid)
        name = proc.name()
    except psutil.NoSuchProcess as exc:
        raise ProcessLookupError(f"No process found with PID {pid}.") from exc

    if name.lower() in PROTECTED_PROCESS_NAMES:
        raise PermissionError(f"Refusing to kill critical Windows process: {name} (PID {pid}).")

    if force:
        proc.kill()
    else:
        proc.terminate()

    try:
        proc.wait(timeout=5)
        exited = True
    except psutil.TimeoutExpired:
        exited = False

    return {
        "pid": pid,
        "name": name,
        "force": force,
        "exited": exited,
    }


async def create_restore_point(description: str = "Before laptop-mcp optimization") -> dict[str, Any]:
    """Create a Windows System Restore point (requires Administrator privileges)."""
    if os.name != "nt":
        return {"ok": False, "error": "System Restore points are only supported on Windows."}
    if not is_admin():
        return {
            "ok": False,
            "error": "Administrator privileges are required to create a System Restore point.",
        }

    safe_desc = description.replace("'", "''")[:120]
    ps_script = f"""
    $ErrorActionPreference = 'Stop'
    Enable-ComputerRestore -Drive 'C:\\' -ErrorAction SilentlyContinue
    # Allow creating a restore point even if one was created in the last 24h
    $regPath = 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\SystemRestore'
    if (Test-Path $regPath) {{
      Set-ItemProperty -Path $regPath -Name 'SystemRestorePointCreationFrequency' -Value 0 -Type DWord -ErrorAction SilentlyContinue
    }}
    Checkpoint-Computer -Description '{safe_desc}' -RestorePointType 'MODIFY_SETTINGS'
    Write-Output 'RESTORE_POINT_CREATED'
    """
    res = await run_command(ps_script, shell="powershell", timeout_seconds=90)
    ok = res["exit_code"] == 0 and "RESTORE_POINT_CREATED" in res["stdout"]
    return {
        "ok": ok,
        "description": description,
        "stdout": res["stdout"].strip(),
        "stderr": res["stderr"].strip(),
    }
