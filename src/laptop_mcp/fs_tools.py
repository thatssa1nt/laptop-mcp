"""File system read/write/edit/delete and disk-usage tools for laptop-mcp."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from laptop_mcp.safety import (
    check_destructive_path,
    create_backup,
    resolve_user_path,
    truncate_text,
)


def _is_link_or_junction(path: Path) -> bool:
    """Return True if path is a symlink or Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(path):
            return True
    except OSError:
        return True
    return False


def _dir_size_bytes(path: Path, max_files: int = 50_000) -> tuple[int, int, bool]:
    """Compute directory size in bytes, file count, and whether scan hit file cap."""
    total = 0
    count = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        isjunction = getattr(os.path, "isjunction", None)
                        if isjunction is not None and isjunction(entry.path):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            count += 1
                            if count >= max_files:
                                return total, count, True
                    except OSError:
                        continue
        except OSError:
            continue
    return total, count, False


def _read_text_auto(path: Path, preferred_encoding: str) -> tuple[str, str]:
    """Read text trying preferred encoding, then common Windows encodings."""
    candidates: list[str] = []
    for enc in (preferred_encoding, "utf-8", "utf-8-sig", "cp1251", "cp866", "latin-1"):
        if enc and enc not in candidates:
            candidates.append(enc)

    raw = path.read_bytes()
    for enc in candidates:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def fs_list(
    path: str,
    recursive: bool = False,
    max_entries: int = 200,
    sort_by: Literal["name", "size", "mtime"] = "name",
) -> dict[str, Any]:
    """List files and subdirectories in `path` with sizes and timestamps."""
    target = resolve_user_path(path)
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {target}")

    max_entries = max(1, min(max_entries, 2000))
    entries: list[dict[str, Any]] = []
    truncated = False

    def _collect(directory: Path) -> None:
        nonlocal truncated
        try:
            with os.scandir(directory) as it:
                for item in it:
                    if len(entries) >= max_entries:
                        truncated = True
                        return
                    try:
                        is_link = item.is_symlink()
                        is_dir = item.is_dir(follow_symlinks=False)
                        st = item.stat(follow_symlinks=False)
                        entries.append(
                            {
                                "name": item.name if not recursive else os.path.relpath(item.path, target),
                                "path": item.path,
                                "type": "symlink" if is_link else ("dir" if is_dir else "file"),
                                "size_bytes": 0 if is_dir else st.st_size,
                                "size_mb": round((0 if is_dir else st.st_size) / (1024 * 1024), 3),
                                "modified": datetime.fromtimestamp(
                                    st.st_mtime, tz=timezone.utc
                                ).isoformat(),
                            }
                        )
                        if recursive and is_dir and not is_link and not _is_link_or_junction(Path(item.path)):
                            _collect(Path(item.path))
                            if truncated:
                                return
                    except OSError:
                        continue
        except PermissionError:
            return

    _collect(target)

    if sort_by == "size":
        entries.sort(key=lambda e: (-e["size_bytes"], e["name"].lower()))
    elif sort_by == "mtime":
        entries.sort(key=lambda e: e["modified"], reverse=True)
    else:
        entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"].lower()))

    return {
        "path": str(target),
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def fs_read(
    path: str,
    start_line: int = 1,
    max_lines: int = 400,
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Read a UTF-8/text file with line-range pagination and encoding auto-fallback."""
    target = resolve_user_path(path)
    if not target.exists():
        raise FileNotFoundError(f"File does not exist: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"Path is not a file: {target}")

    size_bytes = target.stat().st_size
    if size_bytes > 10 * 1024 * 1024:
        raise ValueError(
            f"File is too large ({size_bytes / (1024 * 1024):.1f} MB > 10 MB limit). "
            "Use run_command to inspect large logs."
        )

    text, used_encoding = _read_text_auto(target, encoding)
    lines = text.splitlines()
    total_lines = len(lines)

    start_idx = max(0, start_line - 1)
    max_lines = max(1, min(max_lines, 2000))
    end_idx = min(total_lines, start_idx + max_lines)

    selected = "\n".join(lines[start_idx:end_idx])
    content, char_truncated = truncate_text(selected, max_chars=40_000)

    return {
        "path": str(target),
        "encoding": used_encoding,
        "size_bytes": size_bytes,
        "total_lines": total_lines,
        "start_line": start_idx + 1 if total_lines else 0,
        "end_line": end_idx,
        "truncated": end_idx < total_lines or char_truncated,
        "content": content,
    }


def fs_write(
    path: str,
    content: str,
    overwrite: bool = True,
    create_dirs: bool = True,
    backup: bool = True,
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Write text content to a file with optional parent directory creation and `.bak` backup."""
    target = resolve_user_path(path)
    blocked = check_destructive_path(target)
    if blocked:
        raise PermissionError(blocked)

    existed = target.exists()
    if existed and not overwrite:
        raise FileExistsError(f"File already exists and overwrite=False: {target}")
    if existed and target.is_dir():
        raise IsADirectoryError(f"Target path is a directory: {target}")

    if create_dirs:
        target.parent.mkdir(parents=True, exist_ok=True)

    backup_path = create_backup(target) if (existed and backup) else None
    target.write_text(content, encoding=encoding)

    return {
        "path": str(target),
        "bytes_written": target.stat().st_size,
        "overwrote": existed,
        "backup_path": str(backup_path) if backup_path else None,
    }


def fs_edit(
    path: str,
    old_text: str,
    new_text: str,
    replace_all: bool = False,
    backup: bool = True,
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Replace an exact text snippet inside a file, creating a `.bak` backup by default."""
    if not old_text:
        raise ValueError("old_text must not be empty.")

    target = resolve_user_path(path)
    blocked = check_destructive_path(target)
    if blocked:
        raise PermissionError(blocked)
    if not target.is_file():
        raise FileNotFoundError(f"File does not exist: {target}")

    original, used_encoding = _read_text_auto(target, encoding)
    occurrences = original.count(old_text)
    if occurrences == 0:
        raise ValueError("old_text was not found in the file.")
    if occurrences > 1 and not replace_all:
        raise ValueError(
            f"old_text matched {occurrences} times; pass replace_all=True or provide more context."
        )

    updated = original.replace(old_text, new_text) if replace_all else original.replace(old_text, new_text, 1)
    backup_path = create_backup(target) if backup else None
    write_enc = encoding if used_encoding == "utf-8-replace" else used_encoding
    target.write_text(updated, encoding=write_enc)

    return {
        "path": str(target),
        "replacements": occurrences if replace_all else 1,
        "backup_path": str(backup_path) if backup_path else None,
    }


def fs_move(src: str, dst: str, overwrite: bool = False) -> dict[str, Any]:
    """Move or rename a file or folder safely."""
    src_path = resolve_user_path(src)
    dst_path = resolve_user_path(dst)

    blocked_src = check_destructive_path(src_path)
    if blocked_src:
        raise PermissionError(blocked_src)
    blocked_dst = check_destructive_path(dst_path)
    if blocked_dst:
        raise PermissionError(blocked_dst)

    if not src_path.exists():
        raise FileNotFoundError(f"Source does not exist: {src_path}")
    if dst_path.exists() and not overwrite:
        raise FileExistsError(f"Destination exists and overwrite=False: {dst_path}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists() and overwrite:
        if dst_path.is_dir():
            shutil.rmtree(dst_path)
        else:
            dst_path.unlink()

    moved_to = shutil.move(str(src_path), str(dst_path))
    return {"src": str(src_path), "dst": str(Path(moved_to).resolve())}


def fs_delete(path: str, recursive: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Delete a file or directory with critical-path guardrails and optional dry-run preview."""
    target = resolve_user_path(path)
    blocked = check_destructive_path(target)
    if blocked:
        raise PermissionError(blocked)
    if not target.exists() and not target.is_symlink():
        raise FileNotFoundError(f"Path does not exist: {target}")

    is_dir = target.is_dir() and not _is_link_or_junction(target)
    if is_dir:
        size_bytes, file_count, capped = _dir_size_bytes(target, max_files=100_000)
        if not recursive:
            # Allow deleting empty dir without recursive=True; otherwise refuse
            try:
                has_children = any(target.iterdir())
            except PermissionError as exc:
                raise PermissionError(f"Cannot inspect directory: {target}") from exc
            if has_children:
                raise ValueError(
                    f"Directory is not empty ({file_count} files). Pass recursive=True to delete it."
                )
        if not dry_run:
            shutil.rmtree(target) if recursive else target.rmdir()
        return {
            "path": str(target),
            "type": "dir",
            "dry_run": dry_run,
            "deleted": not dry_run,
            "files_count": file_count,
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "scan_capped": capped,
        }

    size_bytes = 0 if target.is_symlink() else target.stat().st_size
    if not dry_run:
        target.unlink()
    return {
        "path": str(target),
        "type": "file",
        "dry_run": dry_run,
        "deleted": not dry_run,
        "size_mb": round(size_bytes / (1024 * 1024), 3),
    }


def disk_hogs(
    root_path: str = "C:\\",
    top_n: int = 20,
    include_common_caches: bool = True,
) -> dict[str, Any]:
    """Find largest immediate subfolders/files under `root_path` plus common Windows bloat caches."""
    target = resolve_user_path(root_path)
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {target}")

    top_n = max(1, min(top_n, 100))
    items: list[dict[str, Any]] = []

    try:
        with os.scandir(target) as it:
            for entry in it:
                try:
                    if entry.is_symlink():
                        continue
                    p = Path(entry.path)
                    if _is_link_or_junction(p):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        size_bytes, file_count, capped = _dir_size_bytes(p, max_files=30_000)
                        items.append(
                            {
                                "name": entry.name,
                                "path": str(p),
                                "type": "dir",
                                "size_mb": round(size_bytes / (1024 * 1024), 2),
                                "files_scanned": file_count,
                                "capped": capped,
                            }
                        )
                    elif entry.is_file(follow_symlinks=False):
                        sz = entry.stat(follow_symlinks=False).st_size
                        items.append(
                            {
                                "name": entry.name,
                                "path": str(p),
                                "type": "file",
                                "size_mb": round(sz / (1024 * 1024), 2),
                            }
                        )
                except OSError:
                    continue
    except PermissionError as exc:
        raise PermissionError(f"Cannot scan directory: {target}") from exc

    items.sort(key=lambda x: x["size_mb"], reverse=True)

    result: dict[str, Any] = {
        "root_path": str(target),
        "top_items": items[:top_n],
    }

    if include_common_caches and os.name == "nt":
        cache_candidates = [
            ("User Temp", "%TEMP%"),
            ("Windows Temp", "C:\\Windows\\Temp"),
            ("Windows Update Cache", "C:\\Windows\\SoftwareDistribution\\Download"),
            ("Prefetch", "C:\\Windows\\Prefetch"),
            ("Delivery Optimization", "C:\\Windows\\SoftwareDistribution\\DeliveryOptimization"),
            ("Chrome Cache", "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\Default\\Cache"),
            ("Edge Cache", "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data\\Default\\Cache"),
            ("Yandex Cache", "%LOCALAPPDATA%\\Yandex\\YandexBrowser\\User Data\\Default\\Cache"),
            ("CrashDumps", "%LOCALAPPDATA%\\CrashDumps"),
            ("Windows Old", "C:\\Windows.old"),
            ("Hibernation File", "C:\\hiberfil.sys"),
            ("Pagefile", "C:\\pagefile.sys"),
        ]
        caches: list[dict[str, Any]] = []
        for label, raw in cache_candidates:
            expanded = Path(os.path.expandvars(raw))
            if not expanded.exists():
                continue
            try:
                if expanded.is_file():
                    sz = expanded.stat().st_size
                    caches.append(
                        {
                            "label": label,
                            "path": str(expanded),
                            "size_mb": round(sz / (1024 * 1024), 2),
                        }
                    )
                elif expanded.is_dir():
                    sz, count, capped = _dir_size_bytes(expanded, max_files=25_000)
                    caches.append(
                        {
                            "label": label,
                            "path": str(expanded),
                            "size_mb": round(sz / (1024 * 1024), 2),
                            "files_scanned": count,
                            "capped": capped,
                        }
                    )
            except OSError:
                continue
        caches.sort(key=lambda c: c["size_mb"], reverse=True)
        result["common_windows_caches"] = caches

    return result
