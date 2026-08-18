from __future__ import annotations

import subprocess
from pathlib import Path

from cxo.git_state import collect_git_state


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
