from __future__ import annotations

import json
import subprocess
from pathlib import Path

from _pytest.monkeypatch import MonkeyPatch
from typer.testing import CliRunner

import cxo.orchestration as orchestration
from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import get_orchestration_runs, initialize_database

runner = CliRunner()


def shell(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def repo(path: Path) -> ProjectPaths:
    shell(path, "git", "init", "-b", "main")
    shell(path, "git", "config", "user.email", "test@example.com")
    shell(path, "git", "config", "user.name", "CXO Test")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    shell(path, "git", "add", "tracked.txt")
    shell(path, "git", "commit", "-m", "initial")
    paths = ProjectPaths(path)
    initialize_database(paths.db_path)
    return paths


def learned_terra(_: Path, __: str) -> dict[str, object]:
    return {
        "policy_version": "P8-1",
        "profiles": [
            {
                "task_class": "bounded-coding",
                "reasoning_effort": "medium",
                "preferred_tier": "codex-terra",
                "confidence": "provisional",
                "matched_case_count": 3,
            }
        ],
    }


def test_bounded_dry_run_is_nonpersistent_and_keeps_learned_preference_advisory(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    paths = repo(tmp_path)
    task = tmp_path / "task.md"
    raw = "Edit `src/cxo/cli.py` and add a focused command field."
    task.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(orchestration, "latest_learning", learned_terra)

    result = runner.invoke(
        app, ["run", str(task), "--project", str(tmp_path), "--dry-run", "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["task_class"] == "bounded-coding"
    assert payload["effective_tier"] == payload["safety_floor"] == "cheap-coding"
    assert payload["learned_preference"] == {
        "preferred_tier": "codex-terra",
        "confidence": "provisional",
        "matched_cases": 3,
        "advisory_only": True,
    }
    assert payload["external_call_occurred"] is False
    assert payload["persisted"] is False
    assert payload["preflight_path"] is None
    assert get_orchestration_runs(paths.db_path, tmp_path.name, 10) == []


def test_bounded_preparation_writes_pf2_and_private_compact_run(tmp_path: Path) -> None:
    paths = repo(tmp_path)
    task = tmp_path / "task.md"
    raw = "Edit `src/cxo/cli.py` and add a focused command field."
    task.write_text(raw, encoding="utf-8")

    result = runner.invoke(app, ["run", str(task), "--project", str(tmp_path), "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["disposition"] == "CODEX_PREPARED"
    assert payload["external_call_occurred"] is False
    assert payload["executed"] is False
    assert payload["preflight_path"] is not None
    assert Path(payload["preflight_path"]).exists()
    rows = get_orchestration_runs(paths.db_path, tmp_path.name, 10)
    assert len(rows) == 1 and rows[0]["run_id"] == payload["run_id"]
    assert raw.encode("utf-8") not in paths.db_path.read_bytes()


def test_deterministic_dry_run_never_executes_or_synthesizes_shell(tmp_path: Path) -> None:
    paths = repo(tmp_path)
    task = tmp_path / "status.md"
    task.write_text(
        "Show the current CXO project status without modifying state.", encoding="utf-8"
    )

    result = runner.invoke(
        app, ["run", str(task), "--project", str(tmp_path), "--dry-run", "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["disposition"] == "DETERMINISTIC_READY"
    assert payload["deterministic_procedure"] == "cxo status"
    assert payload["executed"] is False
    assert payload["external_call_occurred"] is False
    assert get_orchestration_runs(paths.db_path, tmp_path.name, 10) == []


def test_local_execution_is_explicit_and_reuses_p5b_boundary(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    paths = repo(tmp_path)
    paths.providers_path.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "provider_id": "ollama",
                        "model_id": "test",
                        "tier": "cheap-local",
                        "enabled": True,
                        "local": True,
                        "coding_capable": False,
                        "privacy": "local",
                        "endpoint": "http://127.0.0.1:11434",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    task = tmp_path / "summary.md"
    task.write_text("Summarize this release note in one bullet.", encoding="utf-8")
    called = False

    def fake_local(_: Path, __: str) -> dict[str, object]:
        nonlocal called
        called = True
        return {
            "run_id": "local-test-run",
            "provider": "ollama",
            "model": "test",
            "route_tier": "cheap-local",
            "result_status": "ACCEPT",
            "latency_seconds": 0.1,
            "input_tokens": 3,
            "output_tokens": 2,
            "error_category": None,
            "external_call_occurred": False,
            "ollama_called": True,
            "response": "not persisted",
        }

    import cxo.cli as cli

    monkeypatch.setattr(cli, "_local_run_payload", fake_local)
    advisory = runner.invoke(app, ["run", str(task), "--project", str(tmp_path), "--json"])
    assert advisory.exit_code == 0, advisory.output
    assert json.loads(advisory.output)["disposition"] == "LOCAL_AVAILABLE"
    assert called is False
    executed = runner.invoke(
        app, ["run", str(task), "--project", str(tmp_path), "--execute-local", "--json"]
    )
    assert executed.exit_code == 0, executed.output
    payload = json.loads(executed.output)
    assert called is True
    assert payload["disposition"] == "LOCAL_EXECUTED"
    assert payload["external_call_occurred"] is False
    assert "response" not in payload["local_execution"]


def test_run_history_and_show_are_project_scoped(tmp_path: Path) -> None:
    repo(tmp_path)
    task = tmp_path / "task.md"
    task.write_text(
        "Edit `src/cxo/cli.py` and add a focused command field.", encoding="utf-8"
    )
    created = runner.invoke(app, ["run", str(task), "--project", str(tmp_path), "--json"])
    assert created.exit_code == 0, created.output
    run_id = json.loads(created.output)["run_id"]

    history = runner.invoke(app, ["run", "history", "--project", str(tmp_path), "--json"])
    shown = runner.invoke(app, ["run", "show", run_id, "--project", str(tmp_path), "--json"])

    assert history.exit_code == shown.exit_code == 0
    assert [item["run_id"] for item in json.loads(history.output)["runs"]] == [run_id]
    shown_payload = json.loads(shown.output)["run"]
    assert "task" not in shown_payload
    assert shown_payload["task_hash"] != task.read_text(encoding="utf-8")
