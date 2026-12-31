"""Unit tests for filesystem MCP tools."""

from __future__ import annotations

from pathlib import Path

import pytest

from laptop_mcp import fs_tools


def test_write_read_edit_move_delete_lifecycle(tmp_path: Path) -> None:
    file_path = tmp_path / "nested" / "notes.txt"

    # Write new file
    w1 = fs_tools.fs_write(str(file_path), "line1\nПривет мир\nline3\n")
    assert w1["overwrote"] is False
    assert w1["backup_path"] is None
    assert file_path.exists()

    # Read with pagination
    r1 = fs_tools.fs_read(str(file_path), start_line=2, max_lines=1)
    assert r1["total_lines"] == 3
    assert r1["content"] == "Привет мир"
    assert r1["truncated"] is True

    # Edit creates backup and replaces exact text
    e1 = fs_tools.fs_edit(str(file_path), "Привет мир", "Готово!")
    assert e1["replacements"] == 1
    assert e1["backup_path"] is not None
    assert Path(e1["backup_path"]).exists()
    assert "Готово!" in file_path.read_text(encoding="utf-8")

    # Overwrite=False raises
    with pytest.raises(FileExistsError):
        fs_tools.fs_write(str(file_path), "nope", overwrite=False)

    # Move
    moved_path = tmp_path / "moved.txt"
    mv = fs_tools.fs_move(str(file_path), str(moved_path))
    assert Path(mv["dst"]).exists()
    assert not file_path.exists()

    # Delete dry_run keeps file
    d_dry = fs_tools.fs_delete(str(moved_path), dry_run=True)
    assert d_dry["dry_run"] is True
    assert d_dry["deleted"] is False
    assert moved_path.exists()

    # Real delete removes file
    d_real = fs_tools.fs_delete(str(moved_path), dry_run=False)
    assert d_real["deleted"] is True
    assert not moved_path.exists()


def test_fs_read_falls_back_to_cp1251(tmp_path: Path) -> None:
    cp_file = tmp_path / "win1251.txt"
    cp_file.write_bytes("Тестовый лог Windows".encode("cp1251"))

    res = fs_tools.fs_read(str(cp_file), encoding="utf-8")
    assert res["encoding"] == "cp1251"
    assert res["content"] == "Тестовый лог Windows"


def test_fs_list_and_disk_hogs(tmp_path: Path) -> None:
    big_dir = tmp_path / "big_folder"
    big_dir.mkdir()
    (big_dir / "blob.bin").write_bytes(b"a" * 200_000)
    (tmp_path / "small.txt").write_text("hi", encoding="utf-8")

    listed = fs_tools.fs_list(str(tmp_path), recursive=True, sort_by="size")
    assert listed["count"] >= 3
    assert listed["entries"][0]["name"].endswith("blob.bin")

    hogs = fs_tools.disk_hogs(str(tmp_path), top_n=5, include_common_caches=False)
    assert hogs["top_items"][0]["name"] == "big_folder"
    assert hogs["top_items"][0]["size_mb"] > 0.15


def test_fs_delete_requires_recursive_for_non_empty_dir(tmp_path: Path) -> None:
    sub = tmp_path / "nonempty"
    sub.mkdir()
    (sub / "a.txt").write_text("1", encoding="utf-8")

    with pytest.raises(ValueError):
        fs_tools.fs_delete(str(sub), recursive=False)

    res = fs_tools.fs_delete(str(sub), recursive=True)
    assert res["deleted"] is True
    assert not sub.exists()
