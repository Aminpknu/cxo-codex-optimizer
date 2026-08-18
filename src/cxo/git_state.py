from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


class GitError(RuntimeError):
    pass


@dataclass(frozen=True)
class GitState:
    root: str
    branch: str | None
    commit: str | None
    dirty: bool
    changed_files: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if check and result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "git command failed"
        raise GitError(message)
    return result.stdout.rstrip("\r\n")


def find_repo_root(start: Path) -> Path:
    root = _git(start, "rev-parse", "--show-toplevel")
    return Path(root).resolve()


def collect_git_state(start: Path) -> GitState:
    root = find_repo_root(start)
    branch = _git(root, "branch", "--show-current", check=False) or None
    commit = _git(root, "rev-parse", "--verify", "HEAD", check=False) or None
    porcelain = _git(root, "status", "--porcelain=v1", "-uall", check=False)
    changed_files: list[str] = []
    for line in porcelain.splitlines():
        if not line:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        changed_files.append(path)
    return GitState(
        root=str(root),
        branch=branch,
        commit=commit,
        dirty=bool(changed_files),
        changed_files=changed_files,
    )
