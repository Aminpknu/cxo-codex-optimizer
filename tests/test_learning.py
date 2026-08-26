from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import (
    connect,
    create_benchmark_case,
    initialize_database,
    insert_benchmark_revalidation,
    insert_benchmark_run,
    insert_local_run,
)
from cxo.learning import build_learning, learning_history, refresh_learning, work_proxy

runner = CliRunner()


def _case(db_path: Path, project: str, name: str) -> None:
    create_benchmark_case(
        db_path,
        project,
        {
            "case_id": name,
            "prompt_hash": (name[0] * 64),
            "prompt_path": str(db_path),
            "starting_commit": "a" * 40,
            "task_class": "bounded-coding",
            "acceptance_commands": ["pytest"],
            "timeout_seconds": 10,
            "reasoning_effort": "medium",
        },
    )


def _run(tier: str, name: str, proxy: int, status: str = "PASS") -> dict[str, object]:
    return {
        "run_id": f"{tier}-{name}",
        "tier": tier,
        "configured_model": tier,
        "actual_model": tier,
        "reasoning_effort": "medium",
        "status": status,
        "duration_seconds": 1.0,
        "event_count": 1,
        "input_tokens": proxy,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
        "acceptance": [],
        "changed_files": [],
        "cleanup_status": "removed",
        "external_call_occurred": True,
    }


def test_work_proxy_requires_every_token_field() -> None:
    assert (
        work_proxy(
            {
                "input_tokens": 10,
                "cached_input_tokens": 3,
                "output_tokens": 2,
                "reasoning_output_tokens": 4,
            }
        )
        == 13
    )
    assert (
        work_proxy(
            {
                "input_tokens": 10,
                "cached_input_tokens": 3,
                "output_tokens": 2,
                "reasoning_output_tokens": None,
            }
        )
        is None
    )


def test_revalidated_pass_is_single_effective_outcome_and_provisional_preference(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "cxo.sqlite3"
    project = "demo"
    initialize_database(db_path)
    for index in range(3):
        name = f"case{index}"
        _case(db_path, project, name)
        insert_benchmark_run(
            db_path,
            project,
            name,
            _run("codex-luna", name, 100, "FAIL" if index == 0 else "PASS"),
        )
        insert_benchmark_run(db_path, project, name, _run("codex-terra", name, 60))
        if index == 0:
            insert_benchmark_revalidation(
                db_path,
                project,
                name,
                {
                    "run_id": f"codex-luna-{name}",
                    "revalidation_status": "PASS",
                    "acceptance": [],
                    "changed_files": [],
                    "allowed_files_ok": True,
                    "reason": "fixed local acceptance",
                    "provenance": {},
                    "external_call_occurred": False,
                },
            )
    payload = build_learning(db_path, project)
    profile = payload["profiles"][0]
    assert profile["per_tier"]["codex-luna"]["effective_successes"] == 3
    assert profile["preferred_tier"] == "codex-terra"
    assert profile["confidence"] == "provisional"
    assert profile["matched_case_count"] == 3
    first = refresh_learning(db_path, project)
    second = refresh_learning(db_path, project)
    assert first["persisted"] is True and second["persisted"] is False
    assert refresh_learning(db_path, project, dry_run=True)["persisted"] is False


def _local_run(run_id: str, status: str) -> dict[str, object]:
    return {
        "run_id": run_id,
        "provider": "ollama",
        "model": "local",
        "route_tier": "cheap-local",
        "route_confidence": "high",
        "prompt_hash": (run_id[0] * 64),
        "result_status": status,
        "external_call_occurred": False,
    }


def test_local_accept_normalizes_to_success_without_benchmark_pairing(tmp_path: Path) -> None:
    db_path = tmp_path / "cxo.sqlite3"
    initialize_database(db_path)
    for run_id, status in (("a-one", "ACCEPT"), ("b-two", "ACCEPT"), ("c-three", "FAIL")):
        insert_local_run(db_path, "demo", _local_run(run_id, status))
    # The same stable local run key remains one underlying event.
    insert_local_run(db_path, "demo", _local_run("a-one", "ACCEPT"))
    payload = build_learning(db_path, "demo")
    profile = payload["profiles"][0]
    stats = profile["per_tier"]["cheap-local"]
    assert profile["matched_case_count"] == 0
    assert stats == {
        "model_attempts": 3,
        "effective_successes": 2,
        "effective_failures": 1,
        "recent_genuine_failure": True,
        "success_rate": 2 / 3,
    }


def _snapshot(db_path: Path, project: str, marker: str, created_at: str) -> None:
    with connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (project,))
        project_id = conn.execute(
            "SELECT project_id FROM projects WHERE name=?", (project,)
        ).fetchone()["project_id"]
        conn.execute(
            """INSERT INTO learning_snapshots(
                   project_id, policy_version, evidence_hash, payload_json, created_at
               )
               VALUES (?, 'P8-1', ?, '{}', ?)""",
            (project_id, marker * 64, created_at),
        )


def test_learning_history_is_qualified_newest_first_and_cli_json_is_valid(tmp_path: Path) -> None:
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    assert learning_history(paths.db_path, tmp_path.name, 10) == []
    _snapshot(paths.db_path, tmp_path.name, "a", "2026-01-01 00:00:00")
    assert [
        item["evidence_hash"] for item in learning_history(paths.db_path, tmp_path.name, 10)
    ] == ["a" * 64]
    _snapshot(paths.db_path, tmp_path.name, "b", "2026-01-02 00:00:00")
    history = learning_history(paths.db_path, tmp_path.name, 10)
    assert [item["evidence_hash"] for item in history] == ["b" * 64, "a" * 64]
    result = runner.invoke(app, ["learning", "history", "--json", "--project", str(tmp_path)])
    assert result.exit_code == 0
    assert [item["evidence_hash"] for item in json.loads(result.output)["snapshots"]] == [
        "b" * 64,
        "a" * 64,
    ]
