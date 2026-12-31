"""Safety guardrails for destructive file, process, and shell operations."""

from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from pathlib import Path

# Normalized lowercase Windows paths that must never be deleted or overwritten directly.
_PROTECTED_EXACT_DIRS: frozenset[str] = frozenset(
    {
        "c:\\windows",
        "c:\\windows\\system32",
        "c:\\windows\\syswow64",
        "c:\\windows\\boot",
        "c:\\windows\\winsxs",
        "c:\\windows\\systemapps",
        "c:\\windows\\servicing",
        "c:\\program files",
        "c:\\program files (x86)",
        "c:\\programdata",
        "c:\\users",
        "c:\\recovery",
        "c:\\system volume information",
        "c:\\$recycle.bin",
    }
)

# Subtrees where deleting/moving arbitrary files is blocked unless under an allowed cache path.
_PROTECTED_PREFIXES: tuple[str, ...] = (
    "c:\\windows\\system32\\",
    "c:\\windows\\syswow64\\",
    "c:\\windows\\boot\\",
    "c:\\windows\\winsxs\\",
)

# Critical Windows processes that must never be killed.
PROTECTED_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "system",
        "system idle process",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "lsaiso.exe",
        "winlogon.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "svchost.exe",
        "memory compression",
    }
)

# Catastrophic command patterns blocked from run_command.
_DANGEROUS_COMMAND_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bformat(\.com)?\s+[a-z]:", re.IGNORECASE), "Disk formatting command blocked"),
    (re.compile(r"\bdiskpart\b", re.IGNORECASE), "Interactive/destructive diskpart command blocked"),
    (
        re.compile(r"\b(rd|rmdir|del|erase)\b[^\r\n]*\s+[a-z]:\\(\s|$|\"|\*)", re.IGNORECASE),
        "Root drive deletion command blocked",
    ),
    (
        re.compile(
            r"\bremove-item\b[^\r\n]*(['\"]?[a-z]:\\(['\"]|\s|$)|\\windows\\system32)",
            re.IGNORECASE,
        ),
        "Critical Windows/root Remove-Item command blocked",
    ),
    (re.compile(r"\bbcdedit\s+/delete\b", re.IGNORECASE), "Boot configuration deletion blocked"),
)


def resolve_user_path(raw_path: str) -> Path:
    """Expand environment variables and user home, returning a resolved Path."""
    if not raw_path or not raw_path.strip():
        raise ValueError("Path must not be empty.")
    expanded = os.path.expanduser(os.path.expandvars(raw_path.strip()))
    return Path(expanded).resolve()


def _normalize_win(path: Path) -> str:
    """Normalize a path string for case-insensitive Windows comparisons."""
    norm = os.path.normpath(str(path)).lower()
    # Keep trailing slash only for drive roots like 'c:\\'
    if len(norm) > 3 and norm.endswith("\\"):
        norm = norm.rstrip("\\")
    return norm


def check_destructive_path(path: Path) -> str | None:
    """Return a rejection reason if deleting/moving/overwriting `path` is unsafe, else None."""
    norm = _normalize_win(path)

    # Reject drive roots (e.g., C:\, D:\) or POSIX root /
    if path.parent == path or (len(norm) <= 3 and norm.endswith(":\\")):
        return f"Refusing destructive operation on drive root: {path}"

    if norm in _PROTECTED_EXACT_DIRS:
        return f"Refusing destructive operation on protected system directory: {path}"

    for prefix in _PROTECTED_PREFIXES:
        if norm.startswith(prefix):
            return f"Refusing destructive operation inside protected Windows subtree: {path}"

    # Protect the current user's profile root folder itself (e.g., C:\Users\name)
    user_home = _normalize_win(Path.home().resolve())
    if norm == user_home:
        return f"Refusing destructive operation on user profile root: {path}"

    return None


def check_command_safety(command: str) -> str | None:
    """Return a rejection reason if a shell command matches a catastrophic pattern."""
    for pattern, reason in _DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(command):
            return reason
    return None


def create_backup(path: Path) -> Path | None:
    """Create a `.bak` copy of an existing file before modifying it."""
    if not path.exists() or not path.is_file():
        return None
    backup_path = path.with_name(f"{path.name}.bak")
    if backup_path.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = path.with_name(f"{path.name}.{stamp}.bak")
    shutil.copy2(path, backup_path)
    return backup_path


def truncate_text(text: str, max_chars: int = 30_000) -> tuple[str, bool]:
    """Truncate text if it exceeds max_chars, returning `(text, was_truncated)`."""
    if len(text) <= max_chars:
        return text, False
    omitted = len(text) - max_chars
    return f"{text[:max_chars]}\n... [truncated {omitted} chars]", True
