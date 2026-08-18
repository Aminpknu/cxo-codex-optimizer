from __future__ import annotations

import subprocess
from pathlib import Path

from cxo.git_state import changed_files_between, collect_git_state, ensure_local_exclude


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def test_collect_git_state_detects_clean_and_dirty(tmp_path: Path) -> None:
    run(tmp_path, "git", "init", "-b", "main")
    run(tmp_path, "git", "config", "user.email", "test@example.com")
    run(tmp_path, "git", "config", "user.name", "CXO Test")
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    run(tmp_path, "git", "add", "a.txt")
    run(tmp_path, "git", "commit", "-m", "initial")

    clean = collect_git_state(tmp_path)
    assert clean.branch == "main"
    assert clean.commit is not None
    assert clean.dirty is False
    assert clean.changed_files == []

    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    dirty = collect_git_state(tmp_path)
    assert dirty.dirty is True
    assert dirty.changed_files == ["a.txt"]

def test_changed_files_between_commits(tmp_path: Path) -> None:
    run(tmp_path, "git", "init", "-b", "main")
    run(tmp_path, "git", "config", "user.email", "test@example.com")
    run(tmp_path, "git", "config", "user.name", "CXO Test")
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    run(tmp_path, "git", "add", "a.txt")
    run(tmp_path, "git", "commit", "-m", "initial")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()
    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("new\n", encoding="utf-8")
    run(tmp_path, "git", "add", "a.txt", "b.txt")
    run(tmp_path, "git", "commit", "-m", "change")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert changed_files_between(tmp_path, base, head) == ["a.txt", "b.txt"]

def test_ensure_local_exclude_hides_cxo_state(tmp_path: Path) -> None:
    run(tmp_path, "git", "init", "-b", "main")
    run(tmp_path, "git", "config", "user.email", "test@example.com")
    run(tmp_path, "git", "config", "user.name", "CXO Test")
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    run(tmp_path, "git", "add", "a.txt")
    run(tmp_path, "git", "commit", "-m", "initial")
    ensure_local_exclude(tmp_path)
    (tmp_path / ".cxo").mkdir()
    (tmp_path / ".cxo" / "state.json").write_text("{}", encoding="utf-8")
    assert collect_git_state(tmp_path).changed_files == []
