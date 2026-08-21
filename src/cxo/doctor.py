"""Deterministic, read-only local environment checks for ``cxo doctor``."""

from __future__ import annotations

import importlib
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from cxo.config import ProjectPaths
from cxo.database import SCHEMA
from cxo.git_state import GitError, collect_git_state, find_repo_root


@dataclass(frozen=True)
class DoctorCheck:
    """One health-check result; mandatory failures control the process exit code."""

    name: str
    status: str
    detail: str
    mandatory: bool
    hint: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _result(
    name: str, status: str, detail: str, mandatory: bool, hint: str | None = None
) -> DoctorCheck:
    return DoctorCheck(name, status, detail, mandatory, hint)


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False, timeout=10)


def _required_schema() -> dict[str, set[str]]:
    """Extract the current schema shape without opening a project database."""
    required: dict[str, set[str]] = {}
    for statement in SCHEMA.split(";"):
        lines = [line.strip() for line in statement.splitlines() if line.strip()]
        if not lines or not lines[0].startswith("CREATE TABLE"):
            continue
        table = lines[0].split("(", 1)[0].split()[-1]
        columns = {
            line.split()[0]
            for line in lines[1:]
            if not line.startswith(("UNIQUE", "FOREIGN", "CONSTRAINT", ")"))
        }
        required[table] = columns
    return required


def _check_database(paths: ProjectPaths) -> DoctorCheck:
    if not paths.cxo_dir.is_dir():
        return _result("CXO state", "FAIL", ".cxo is not initialized", True, "Run `cxo init`.")
    if not paths.db_path.is_file():
        return _result("CXO database", "FAIL", "cxo.sqlite is missing", True, "Run `cxo init`.")
    try:
        uri = f"{paths.db_path.resolve().as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            quick_check = conn.execute("PRAGMA quick_check").fetchone()
            if quick_check is None or quick_check[0] != "ok":
                return _result("CXO database", "FAIL", "SQLite integrity check failed", True)
            schema = {
                str(row[0]): {
                    str(column[1]) for column in conn.execute(f"PRAGMA table_info({row[0]})")
                }
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
    except (OSError, sqlite3.Error) as exc:
        return _result("CXO database", "FAIL", f"cannot open read-only: {exc}", True)

    missing = [
        table
        for table, columns in _required_schema().items()
        if table not in schema or not columns.issubset(schema[table])
    ]
    if missing:
        return _result(
            "CXO database",
            "WARN",
            f"opened read-only; schema upgrade pending ({', '.join(missing)})",
            False,
            "Run a normal CXO command to apply additive migrations.",
        )
    return _result(
        "CXO database", "PASS", "opened read-only; integrity and schema are current", True
    )


def _check_privacy(root: Path) -> DoctorCheck:
    try:
        tracked = _run(["git", "ls-files", "--", ".cxo"], root)
        ignored = _run(["git", "check-ignore", "-q", ".cxo/cxo.sqlite"], root)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _result("Privacy paths", "FAIL", f"Git privacy check unavailable: {exc}", True)
    if tracked.returncode != 0:
        return _result("Privacy paths", "FAIL", "could not inspect tracked .cxo paths", True)
    tracked_paths = [
        path
        for path in tracked.stdout.splitlines()
        if path.strip() and path.strip() != ".cxo/.gitkeep"
    ]
    if tracked_paths:
        return _result(
            "Privacy paths",
            "FAIL",
            ".cxo contains tracked paths",
            True,
            "Remove private CXO state from Git tracking.",
        )
    if ignored.returncode != 0:
        return _result(
            "Privacy paths",
            "FAIL",
            ".cxo is not ignored by Git",
            True,
            "Add .cxo/ to .gitignore or .git/info/exclude.",
        )
    return _result("Privacy paths", "PASS", ".cxo is untracked and ignored", True)


def acquire_doctor_checks(start: Path) -> tuple[Path, list[DoctorCheck]]:
    """Collect all results without writing project, Git, Codex, or account state."""
    checks: list[DoctorCheck] = []
    minimum = (3, 11)
    version = sys.version_info
    python_ok = version[:2] >= minimum
    python_detail = (
        f"{version.major}.{version.minor}.{version.micro} (requires >= {minimum[0]}.{minimum[1]})"
    )
    checks.append(
        _result(
            "Python",
            "PASS" if python_ok else "FAIL",
            python_detail,
            True,
            None if python_ok else "Use Python 3.11 or newer.",
        )
    )
    try:
        package = importlib.import_module("cxo")
        package_version = getattr(package, "__version__", None)
        if not isinstance(package_version, str):
            raise ImportError("version is unavailable")
        checks.append(_result("CXO package", "PASS", f"imported version {package_version}", True))
    except ImportError as exc:
        checks.append(
            _result("CXO package", "FAIL", f"not importable: {exc}", True, "Install CXO.")
        )

    resolved_start = start.resolve()
    try:
        root = find_repo_root(resolved_start)
        checks.append(_result("Git repository", "PASS", str(root), True))
        try:
            state = collect_git_state(root)
            detail = f"{state.branch or 'detached/unborn'}; {'dirty' if state.dirty else 'clean'}"
            checks.append(
                _result(
                    "Git working tree",
                    "WARN" if state.dirty else "PASS",
                    detail,
                    False,
                    "Commit, stash, or review local changes before a reproducible stage."
                    if state.dirty
                    else None,
                )
            )
        except GitError as exc:
            checks.append(_result("Git working tree", "WARN", f"unavailable: {exc}", False))
    except GitError as exc:
        root = resolved_start
        checks.append(
            _result(
                "Git repository",
                "FAIL",
                f"not a repository: {exc}",
                True,
                "Run inside a Git repository.",
            )
        )

    paths = ProjectPaths(root)
    checks.append(_check_database(paths))
    if any(check.name == "Git repository" and check.status == "PASS" for check in checks):
        checks.append(_check_privacy(root))
    else:
        checks.append(
            _result("Privacy paths", "WARN", "not checked outside a Git repository", False)
        )

    codex = shutil.which("codex")
    if codex is None:
        checks.extend(
            [
                _result(
                    "Codex executable",
                    "FAIL",
                    "not found on PATH",
                    True,
                    "Install Codex or add it to PATH.",
                ),
                _result("Codex version", "WARN", "not checked; executable unavailable", False),
                _result("Codex App Server", "WARN", "not checked; executable unavailable", False),
            ]
        )
    else:
        checks.append(_result("Codex executable", "PASS", codex, True))
        for name, arguments in (
            ("Codex version", ["--version"]),
            ("Codex App Server", ["app-server", "--help"]),
        ):
            try:
                result = _run([codex, *arguments], root)
                output = (result.stdout or result.stderr).strip().splitlines()
                detail = output[0] if output else f"exit code {result.returncode}"
                checks.append(
                    _result(
                        name,
                        "PASS" if result.returncode == 0 else "FAIL",
                        detail,
                        True,
                        None if result.returncode == 0 else "Check the Codex installation.",
                    )
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                checks.append(
                    _result(
                        name, "FAIL", f"could not run: {exc}", True, "Check the Codex installation."
                    )
                )
    return root, checks


def doctor_ok(checks: list[DoctorCheck]) -> bool:
    return not any(check.mandatory and check.status == "FAIL" for check in checks)
