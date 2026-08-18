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


def changed_files_between(start: Path, base: str, head: str) -> list[str]:
    """Return committed paths changed between two Git revisions."""
    root = find_repo_root(start)
    output = _git(root, "diff", "--name-only", f"{base}..{head}")
    return [line for line in output.splitlines() if line]

def ensure_local_exclude(start: Path, pattern: str = ".cxo/") -> Path:
    """Add a local-only Git exclude without modifying the repository's .gitignore."""
    root = find_repo_root(start)
    git_path = _git(root, "rev-parse", "--git-path", "info/exclude")
    exclude_path = Path(git_path)
    if not exclude_path.is_absolute():
        exclude_path = root / exclude_path
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if pattern not in lines:
        prefix = "" if not existing or existing.endswith("\n") else "\n"
        exclude_path.write_text(f"{existing}{prefix}{pattern}\n", encoding="utf-8")
    return exclude_path
