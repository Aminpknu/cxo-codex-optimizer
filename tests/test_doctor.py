from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from typer.testing import CliRunner

import cxo.doctor as doctor_module
from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import initialize_database
from cxo.doctor import DoctorCheck, acquire_doctor_checks

runner = CliRunner()


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def init_repo(path: Path) -> None:
    run(path, "git", "init", "-b", "main")
    run(path, "git", "config", "user.email", "test@example.com")
    run(path, "git", "config", "user.name", "CXO Test")
    (path / ".gitignore").write_text(".cxo/\n", encoding="utf-8")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    run(path, "git", "add", ".gitignore", "tracked.txt")
    run(path, "git", "commit", "-m", "initial")


def fake_run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    if command[1:] == ["--version"]:
        return subprocess.CompletedProcess(command, 0, "codex 1.2.3\n", "")
    if command[1:] == ["app-server", "--help"]:
        return subprocess.CompletedProcess(command, 0, "Codex app-server help\n", "")
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False, timeout=10)


def test_acquire_doctor_checks_is_read_only_and_reports_healthy_project(
    tmp_path: Path, monkeypatch: object
) -> None:
    init_repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    before = paths.db_path.read_bytes()
    monkeypatch.setattr(doctor_module.shutil, "which", lambda _: "codex")  # type: ignore[attr-defined]
    monkeypatch.setattr(doctor_module, "_run", fake_run)  # type: ignore[attr-defined]

    root, checks = acquire_doctor_checks(tmp_path)

    assert root == tmp_path.resolve()
    assert all(check.status == "PASS" for check in checks)
    assert paths.db_path.read_bytes() == before
    assert not (paths.db_path.parent / "cxo.sqlite-wal").exists()


def test_acquire_doctor_checks_reports_missing_codex_as_mandatory_failure(
    tmp_path: Path, monkeypatch: object
) -> None:
    init_repo(tmp_path)
    initialize_database(ProjectPaths(tmp_path).db_path)
    monkeypatch.setattr(doctor_module.shutil, "which", lambda _: None)  # type: ignore[attr-defined]

    _, checks = acquire_doctor_checks(tmp_path)

    codex = next(check for check in checks if check.name == "Codex executable")
    assert (codex.status, codex.mandatory) == ("FAIL", True)
    assert all(check.name != "Codex version" or check.status == "WARN" for check in checks)


def test_database_schema_pending_is_advisory_warning(tmp_path: Path) -> None:
    init_repo(tmp_path)
    db_path = ProjectPaths(tmp_path).db_path
    db_path.parent.mkdir()
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE projects (project_id INTEGER PRIMARY KEY)")

    _, checks = acquire_doctor_checks(tmp_path)

    database = next(check for check in checks if check.name == "CXO database")
    assert (database.status, database.mandatory) == ("WARN", False)


def test_privacy_check_allows_the_deliberately_tracked_gitkeep(tmp_path: Path) -> None:
    init_repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    paths.cxo_dir.mkdir()
    (paths.cxo_dir / ".gitkeep").write_text("", encoding="utf-8")
    run(tmp_path, "git", "add", "-f", ".cxo/.gitkeep")
    run(tmp_path, "git", "commit", "-m", "keep private directory")

    _, checks = acquire_doctor_checks(tmp_path)

    privacy = next(check for check in checks if check.name == "Privacy paths")
    assert privacy.status == "PASS"


def test_doctor_text_and_json_share_acquisition_and_exit_semantics(monkeypatch: object) -> None:
    calls = 0
    checks = [
        DoctorCheck("Python", "PASS", "ok", True),
        DoctorCheck("Git working tree", "WARN", "dirty", False),
    ]

    def acquire(_: Path) -> tuple[Path, list[DoctorCheck]]:
        nonlocal calls
        calls += 1
        return Path("C:/demo"), checks

    monkeypatch.setattr("cxo.cli.acquire_doctor_checks", acquire)  # type: ignore[attr-defined]
    text_result = runner.invoke(app, ["doctor"])
    json_result = runner.invoke(app, ["doctor", "--json"])

    assert text_result.exit_code == 0
    assert "WARN" in text_result.output
    assert json_result.exit_code == 0
    assert json.loads(json_result.output)["checks"] == [check.to_dict() for check in checks]
    assert calls == 2


def test_doctor_exits_nonzero_for_mandatory_failure(monkeypatch: object) -> None:
    monkeypatch.setattr(
        "cxo.cli.acquire_doctor_checks",
        lambda _: (Path("C:/demo"), [DoctorCheck("Codex", "FAIL", "missing", True)]),
    )  # type: ignore[attr-defined]

    result = runner.invoke(app, ["doctor", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.output)["ok"] is False
