from __future__ import annotations

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import import_baseline, import_run_telemetry, initialize_database
from cxo.models import ExecutionRecord, RunTelemetry, StageBaseline, UsageRecord

runner = CliRunner()


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def setup_cxo(path: Path) -> ProjectPaths:
    run(path, "git", "init", "-b", "main")
    run(path, "git", "config", "user.email", "test@example.com")
    run(path, "git", "config", "user.name", "CXO Test")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    run(path, "git", "add", "tracked.txt")
    run(path, "git", "commit", "-m", "initial")
    paths = ProjectPaths(path)
    initialize_database(paths.db_path)
    return paths


def record(stage_id: str, project: str, **kwargs: object) -> StageBaseline:
    return StageBaseline(
        project=project, stage_id=stage_id, objective="Implement " + stage_id, **kwargs
    )


def test_stages_lists_newest_first_with_known_and_unknown_values(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "OLD", tmp_path.name, status="PASS", capture_finished_at="2026-01-01T00:00:00+00:00"
        ),
    )
    import_baseline(
        paths.db_path,
        record(
            "NEW",
            tmp_path.name,
            status="FAIL",
            start_commit="start",
            end_commit="end",
            capture_finished_at="2026-01-02T00:00:00+00:00",
            execution=ExecutionRecord(model="gpt-5", reasoning="high"),
            usage=UsageRecord(input_tokens=11, cached_input_tokens=3, output_tokens=7),
        ),
    )
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "NEW",
        RunTelemetry(source_path="run.jsonl", status="SUCCESS", event_count=1),
    )

    result = runner.invoke(app, ["stages", "--project", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert result.output.index("NEW") < result.output.index("OLD")
    assert "gpt-5" in result.output
    assert "unknown" in result.output
    assert "yes" in result.output


def test_stages_filters_limit_and_scopes_to_project(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("PASS-1", tmp_path.name, status="PASS"))
    import_baseline(paths.db_path, record("FAIL-1", tmp_path.name, status="FAIL"))
    import_baseline(paths.db_path, record("FOREIGN", "other-project", status="PASS"))

    passed = runner.invoke(app, ["stages", "--project", str(tmp_path), "--status", "PASS"])
    failed = runner.invoke(app, ["stages", "--project", str(tmp_path), "--status", "FAIL"])
    limited = runner.invoke(app, ["stages", "--project", str(tmp_path), "--limit", "1", "--json"])

    assert passed.exit_code == 0 and "PASS-1" in passed.output and "FAIL-1" not in passed.output
    assert "FOREIGN" not in passed.output
    assert failed.exit_code == 0 and "FAIL-1" in failed.output and "PASS-1" not in failed.output
    assert limited.exit_code == 0
    assert len(json.loads(limited.output)["stages"]) == 1


def test_stages_falls_back_to_insertion_order_without_capture_timestamp(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("FIRST", tmp_path.name, status="PASS"))
    import_baseline(paths.db_path, record("SECOND", tmp_path.name, status="PASS"))

    result = runner.invoke(app, ["stages", "--project", str(tmp_path), "--json"])

    assert result.exit_code == 0, result.output
    assert [item["stage_id"] for item in json.loads(result.output)["stages"]] == [
        "SECOND",
        "FIRST",
    ]


def test_stages_text_and_json_share_stage_semantics_and_handle_empty(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    empty = runner.invoke(app, ["stages", "--project", str(tmp_path)])
    assert empty.exit_code == 0
    assert "No stored CXO stages" in empty.output

    import_baseline(paths.db_path, record("ONE", tmp_path.name, status="PASS", start_commit="abc"))
    text = runner.invoke(app, ["stages", "--project", str(tmp_path)])
    machine = runner.invoke(app, ["stages", "--project", str(tmp_path), "--json"])
    payload = json.loads(machine.output)

    assert text.exit_code == 0 and machine.exit_code == 0
    assert payload["stages"][0]["stage_id"] == "ONE"
    assert payload["stages"][0]["input_tokens"] is None
    assert "ONE" in text.output and "abc" in text.output and "unknown" in text.output


def test_stages_rejects_invalid_limit_and_status(tmp_path: Path) -> None:
    setup_cxo(tmp_path)

    invalid_limit = runner.invoke(app, ["stages", "--project", str(tmp_path), "--limit", "0"])
    invalid_status = runner.invoke(
        app, ["stages", "--project", str(tmp_path), "--status", "PARTIAL"]
    )

    assert invalid_limit.exit_code != 0
    assert "Invalid value" in invalid_limit.output
    assert invalid_status.exit_code != 0
    assert "status must be PASS or FAIL" in invalid_status.output
