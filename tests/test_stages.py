from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import import_baseline, import_run_telemetry, initialize_database
from cxo.models import ExecutionRecord, RunTelemetry, StageBaseline, UsageRecord, VerificationRecord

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


def test_stages_fills_null_fields_from_unambiguous_imported_telemetry(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("TELEMETRY", tmp_path.name, status="PASS"))
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "TELEMETRY",
        RunTelemetry(
            source_path="desktop-rollout.jsonl",
            source="Desktop/vscode",
            event_count=38,
            model_effort_transitions=[("gpt-5.6-terra", "medium")],
            usage=UsageRecord(
                input_tokens=2224027,
                cached_input_tokens=2136576,
                output_tokens=12260,
            ),
        ),
    )

    text = runner.invoke(app, ["stages", "--project", str(tmp_path)])
    machine = runner.invoke(app, ["stages", "--project", str(tmp_path), "--json"])

    assert text.exit_code == 0 and machine.exit_code == 0
    summary = json.loads(machine.output)["stages"][0]
    assert summary == {
        "stage_id": "TELEMETRY",
        "status": "PASS",
        "objective": "Implement TELEMETRY",
        "start_commit": None,
        "end_commit": None,
        "model": "gpt-5.6-terra",
        "reasoning": "medium",
        "input_tokens": 2224027,
        "cached_input_tokens": 2136576,
        "output_tokens": 12260,
        "measured_telemetry": True,
        "capture_finished_at": None,
    }
    assert "model=gpt-5.6-terra; reasoning=medium" in text.output
    assert "input=2224027; cached_input=2136576; output=12260" in text.output


def test_stages_keeps_explicit_values_authoritative_without_double_counting(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "AUTHORITATIVE",
            tmp_path.name,
            execution=ExecutionRecord(model="stage-model", reasoning="high"),
            usage=UsageRecord(input_tokens=10, cached_input_tokens=3, output_tokens=4),
        ),
    )
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "AUTHORITATIVE",
        RunTelemetry(
            source_path="desktop-rollout.jsonl",
            event_count=1,
            model_effort_transitions=[("telemetry-model", "low")],
            usage=UsageRecord(input_tokens=100, cached_input_tokens=30, output_tokens=40),
        ),
    )

    result = runner.invoke(app, ["stages", "--project", str(tmp_path), "--json"])

    assert result.exit_code == 0
    summary = json.loads(result.output)["stages"][0]
    assert (summary["model"], summary["reasoning"]) == ("stage-model", "high")
    assert (summary["input_tokens"], summary["cached_input_tokens"], summary["output_tokens"]) == (
        10,
        3,
        4,
    )


def test_stages_requires_complete_agreeing_telemetry_and_remains_project_scoped(
    tmp_path: Path,
) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("AMBIGUOUS", tmp_path.name))
    import_baseline(paths.db_path, record("FOREIGN", "other-project"))
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "AMBIGUOUS",
        RunTelemetry(
            source_path="root.jsonl",
            event_count=1,
            model_effort_transitions=[("gpt-a", "medium")],
            usage=UsageRecord(input_tokens=2, cached_input_tokens=1, output_tokens=3),
        ),
    )
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "AMBIGUOUS",
        RunTelemetry(
            source_path="child.jsonl",
            event_count=1,
            model_effort_transitions=[("gpt-b", "medium")],
            usage=UsageRecord(input_tokens=5, cached_input_tokens=2, output_tokens=None),
        ),
    )

    result = runner.invoke(app, ["stages", "--project", str(tmp_path), "--json"])

    assert result.exit_code == 0
    summaries = json.loads(result.output)["stages"]
    assert [summary["stage_id"] for summary in summaries] == ["AMBIGUOUS"]
    assert summaries[0]["model"] is None
    assert summaries[0]["reasoning"] == "medium"
    assert summaries[0]["input_tokens"] == 7
    assert summaries[0]["cached_input_tokens"] == 3
    assert summaries[0]["output_tokens"] is None


def test_stage_show_renders_complete_stage_and_matches_json(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "DETAIL",
            tmp_path.name,
            status="PASS",
            start_commit="start",
            end_commit="end",
            changed_files_count=1,
            changed_files=["src/cxo/cli.py"],
            verification=VerificationRecord(tests="pytest", quality_gates=["ruff"]),
            execution=ExecutionRecord(model="gpt-5", reasoning="high", retries=0),
            usage=UsageRecord(
                input_tokens=10,
                cached_input_tokens=2,
                output_tokens=4,
                reasoning_output_tokens=1,
                credits=0.5,
            ),
            decisions=["Reuse the database path"],
            failed_approaches=["Do not infer credits"],
            open_questions=["None"],
            source_note="captured report",
        ),
    )

    text = runner.invoke(app, ["stage", "show", "DETAIL", "--project", str(tmp_path)])
    machine = runner.invoke(app, ["stage", "show", "DETAIL", "--project", str(tmp_path), "--json"])

    assert text.exit_code == 0, text.output
    assert machine.exit_code == 0, machine.output
    detail = json.loads(machine.output)["stage"]
    assert detail["execution"] == {"model": "gpt-5", "reasoning": "high", "retries": 0}
    assert detail["usage"]["reasoning_output_tokens"] == 1
    for value in ("DETAIL", "pytest", "ruff", "src/cxo/cli.py", "captured report", "0.5"):
        assert value in text.output


def test_stage_show_uses_complete_imported_fallback_but_keeps_stage_values(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("FALLBACK", tmp_path.name))
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "FALLBACK",
        RunTelemetry(
            source_path="run.jsonl",
            source="codex exec",
            status="SUCCESS",
            event_count=2,
            model_effort_transitions=[("telemetry-model", "medium")],
            usage=UsageRecord(
                input_tokens=12,
                cached_input_tokens=3,
                output_tokens=5,
                reasoning_output_tokens=2,
            ),
        ),
    )
    fallback = runner.invoke(
        app, ["stage", "show", "FALLBACK", "--project", str(tmp_path), "--json"]
    )
    assert fallback.exit_code == 0, fallback.output
    payload = json.loads(fallback.output)["stage"]
    assert payload["execution"]["model"] == "telemetry-model"
    assert payload["usage"]["reasoning_output_tokens"] == 2
    assert payload["imported_telemetry"][0]["source_path"] == "run.jsonl"

    import_baseline(
        paths.db_path,
        record(
            "FALLBACK",
            tmp_path.name,
            execution=ExecutionRecord(model="stored-model", reasoning="high", retries=1),
            usage=UsageRecord(
                input_tokens=1,
                cached_input_tokens=1,
                output_tokens=1,
                reasoning_output_tokens=1,
            ),
        ),
    )
    authoritative = runner.invoke(
        app, ["stage", "show", "FALLBACK", "--project", str(tmp_path), "--json"]
    )
    detail = json.loads(authoritative.output)["stage"]
    assert detail["execution"]["model"] == "stored-model"
    assert detail["usage"]["input_tokens"] == 1


def test_stage_show_preserves_unknowns_and_is_project_scoped_and_read_only(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("UNKNOWN", tmp_path.name))
    import_baseline(paths.db_path, record("FOREIGN", "other-project"))
    with sqlite3.connect(paths.db_path) as connection:
        before = list(connection.iterdump())

    unknown = runner.invoke(app, ["stage", "show", "UNKNOWN", "--project", str(tmp_path), "--json"])
    foreign = runner.invoke(app, ["stage", "show", "FOREIGN", "--project", str(tmp_path)])
    missing = runner.invoke(app, ["stage", "show", "MISSING", "--project", str(tmp_path)])

    assert unknown.exit_code == 0, unknown.output
    detail = json.loads(unknown.output)["stage"]
    assert detail["execution"] == {"model": None, "reasoning": None, "retries": None}
    assert all(value is None for value in detail["usage"].values())
    assert detail["measured_telemetry"] is False
    assert foreign.exit_code != 0 and "No stored stage found for this project" in foreign.output
    assert missing.exit_code != 0 and "No stored stage found for this project" in missing.output
    with sqlite3.connect(paths.db_path) as connection:
        assert list(connection.iterdump()) == before


def test_stage_compare_reports_evidence_deltas_and_matches_json(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "LEFT",
            tmp_path.name,
            status="PASS",
            start_commit="left-start",
            end_commit="left-end",
            changed_files=["shared.py", "left.py", "shared.py"],
            verification=VerificationRecord(tests="pytest -q"),
            execution=ExecutionRecord(model="gpt-5", reasoning="high", retries=1),
            usage=UsageRecord(
                input_tokens=10,
                cached_input_tokens=2,
                reasoning_output_tokens=3,
                output_tokens=4,
                credits=0.5,
            ),
        ),
    )
    import_baseline(
        paths.db_path,
        record(
            "RIGHT",
            tmp_path.name,
            status="FAIL",
            start_commit="right-start",
            end_commit="right-end",
            changed_files=["right.py", "shared.py", "right.py"],
            verification=VerificationRecord(tests="ruff check ."),
            execution=ExecutionRecord(model="gpt-5", reasoning="medium", retries=2),
            usage=UsageRecord(
                input_tokens=15,
                cached_input_tokens=1,
                reasoning_output_tokens=8,
                output_tokens=10,
                credits=0.7,
            ),
        ),
    )

    text = runner.invoke(app, ["stage", "compare", "LEFT", "RIGHT", "--project", str(tmp_path)])
    machine = runner.invoke(
        app, ["stage", "compare", "LEFT", "RIGHT", "--project", str(tmp_path), "--json"]
    )

    assert text.exit_code == 0, text.output
    assert machine.exit_code == 0, machine.output
    payload = json.loads(machine.output)
    comparison = payload["comparison"]
    assert comparison["status"]["relationship"] == "different"
    assert comparison["model"]["relationship"] == "same"
    assert comparison["reasoning"]["relationship"] == "different"
    assert comparison["tests"]["relationship"] == "different"
    assert comparison["changed_files"] == {
        "overlap": ["shared.py"],
        "left_only": ["left.py"],
        "right_only": ["right.py"],
    }
    assert comparison["token_deltas"] == {
        "input_tokens": 5,
        "cached_input_tokens": -1,
        "reasoning_output_tokens": 5,
        "output_tokens": 6,
    }
    for value in ("LEFT vs RIGHT", "right minus left", "shared.py", "left.py", "right.py"):
        assert value in text.output


def test_stage_compare_preserves_authoritative_values_and_unknowns(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "LEFT",
            tmp_path.name,
            execution=ExecutionRecord(model="stored-model", reasoning="high"),
            usage=UsageRecord(input_tokens=1),
        ),
    )
    import_baseline(paths.db_path, record("RIGHT", tmp_path.name))
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "LEFT",
        RunTelemetry(
            source_path="left.jsonl",
            event_count=1,
            model_effort_transitions=[("telemetry-model", "low")],
            usage=UsageRecord(input_tokens=99, output_tokens=4),
        ),
    )
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "RIGHT",
        RunTelemetry(
            source_path="right.jsonl",
            event_count=1,
            model_effort_transitions=[("telemetry-model", "low")],
            usage=UsageRecord(input_tokens=3, output_tokens=7),
        ),
    )

    result = runner.invoke(
        app, ["stage", "compare", "LEFT", "RIGHT", "--project", str(tmp_path), "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["left"]["execution"]["model"] == "stored-model"
    assert payload["right"]["execution"] == {
        "model": "telemetry-model",
        "reasoning": "low",
        "retries": None,
    }
    assert payload["comparison"]["model"]["relationship"] == "different"
    assert payload["comparison"]["token_deltas"] == {
        "input_tokens": 2,
        "cached_input_tokens": None,
        "reasoning_output_tokens": None,
        "output_tokens": 3,
    }


def test_stage_compare_reports_missing_stages_scopes_project_and_does_not_mutate(
    tmp_path: Path,
) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("LEFT", tmp_path.name))
    import_baseline(paths.db_path, record("FOREIGN", "other-project"))
    with sqlite3.connect(paths.db_path) as connection:
        before = list(connection.iterdump())

    missing_left = runner.invoke(
        app, ["stage", "compare", "MISSING", "LEFT", "--project", str(tmp_path)]
    )
    missing_right = runner.invoke(
        app, ["stage", "compare", "LEFT", "FOREIGN", "--project", str(tmp_path)]
    )

    assert missing_left.exit_code != 0
    assert "left stage MISSING" in missing_left.output
    assert missing_right.exit_code != 0
    assert "right stage FOREIGN" in missing_right.output
    with sqlite3.connect(paths.db_path) as connection:
        assert list(connection.iterdump()) == before


def test_stage_validate_reports_pass_warn_fail_json_and_preserves_evidence(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    sha = "a" * 40
    import_baseline(
        paths.db_path,
        record(
            "VALID",
            tmp_path.name,
            status="PASS",
            start_commit=sha,
            end_commit=sha,
            changed_files_count=1,
            changed_files=["src/cxo/cli.py"],
            verification=VerificationRecord(tests="pytest", quality_gates=["ruff"]),
            execution=ExecutionRecord(model="gpt-5", reasoning="high", retries=0),
            usage=UsageRecord(input_tokens=1, cached_input_tokens=1, output_tokens=1, credits=0.1),
        ),
    )
    import_baseline(paths.db_path, record("UNKNOWN", tmp_path.name, status="UNKNOWN"))
    import_baseline(paths.db_path, record("FOREIGN", "other-project"))
    with sqlite3.connect(paths.db_path) as connection:
        before = list(connection.iterdump())

    text = runner.invoke(app, ["stage", "validate", "VALID", "--project", str(tmp_path)])
    machine = runner.invoke(
        app, ["stage", "validate", "VALID", "--project", str(tmp_path), "--json"]
    )
    unknown = runner.invoke(app, ["stage", "validate", "UNKNOWN", "--project", str(tmp_path)])
    foreign = runner.invoke(app, ["stage", "validate", "FOREIGN", "--project", str(tmp_path)])

    assert text.exit_code == 0 and "Overall result: PASS" in text.output
    payload = json.loads(machine.output)
    assert machine.exit_code == 0 and payload["result"] == "PASS"
    assert {check["name"]: check["status"] for check in payload["checks"]}[
        "imported telemetry"
    ] == "PASS"
    assert unknown.exit_code == 0 and "Overall result: WARN" in unknown.output
    assert foreign.exit_code != 0 and "No stored stage found for this project" in foreign.output
    with sqlite3.connect(paths.db_path) as connection:
        assert list(connection.iterdump()) == before


def test_stage_validate_uses_telemetry_fallback_and_rejects_bad_evidence(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(paths.db_path, record("FALLBACK", tmp_path.name, status="PASS"))
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "FALLBACK",
        RunTelemetry(
            source_path="run.jsonl",
            status="SUCCESS",
            event_count=1,
            model_effort_transitions=[("telemetry-model", "medium")],
            usage=UsageRecord(input_tokens=12, cached_input_tokens=3, output_tokens=5),
        ),
    )
    fallback = runner.invoke(
        app, ["stage", "validate", "FALLBACK", "--project", str(tmp_path), "--json"]
    )
    fallback_payload = json.loads(fallback.output)
    assert fallback.exit_code == 0
    assert fallback_payload["stage"]["execution"]["model"] == "telemetry-model"
    assert fallback_payload["stage"]["usage"]["input_tokens"] == 12

    with sqlite3.connect(paths.db_path) as connection:
        connection.execute("UPDATE stages SET status='BROKEN' WHERE external_stage_id='FALLBACK'")
    result = runner.invoke(
        app, ["stage", "validate", "FALLBACK", "--project", str(tmp_path), "--json"]
    )

    assert result.exit_code != 0
    payload = json.loads(result.output)
    assert payload["result"] == "FAIL"
    assert payload["stage"]["execution"]["model"] == "telemetry-model"


def test_stage_validate_keeps_explicit_values_and_fails_duplicate_files(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "AUTHORITATIVE",
            tmp_path.name,
            status="PASS",
            execution=ExecutionRecord(model="stored-model"),
            usage=UsageRecord(input_tokens=1),
        ),
    )
    import_run_telemetry(
        paths.db_path,
        tmp_path.name,
        "AUTHORITATIVE",
        RunTelemetry(
            source_path="run.jsonl",
            event_count=1,
            model_effort_transitions=[("telemetry-model", "low")],
            usage=UsageRecord(input_tokens=99),
        ),
    )
    authoritative = runner.invoke(
        app, ["stage", "validate", "AUTHORITATIVE", "--project", str(tmp_path), "--json"]
    )
    assert json.loads(authoritative.output)["stage"]["execution"]["model"] == "stored-model"
    assert json.loads(authoritative.output)["stage"]["usage"]["input_tokens"] == 1

    import_baseline(
        paths.db_path,
        record(
            "DUPLICATE", tmp_path.name, changed_files_count=1, changed_files=["same.py", "same.py"]
        ),
    )
    duplicate = runner.invoke(app, ["stage", "validate", "DUPLICATE", "--project", str(tmp_path)])
    assert duplicate.exit_code != 0 and "changed files" in duplicate.output
