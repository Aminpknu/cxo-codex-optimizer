from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from cxo.cli import app
from cxo.database import (
    get_stage_baseline,
    import_baseline,
    import_run_telemetry,
    initialize_database,
)
from cxo.exec_telemetry import TelemetryParseError, parse_exec_jsonl
from cxo.models import StageBaseline

runner = CliRunner()
FIXTURE = Path(__file__).parent / "fixtures" / "codex_exec.jsonl"


def test_parse_exec_jsonl_aggregates_unique_completed_turns() -> None:
    telemetry = parse_exec_jsonl(FIXTURE)

    assert telemetry.thread_id == "thread-1"
    assert telemetry.session_id == "session-1"
    assert telemetry.status == "SUCCESS"
    assert telemetry.event_count == 5
    assert telemetry.duration_seconds == 20
    assert telemetry.usage.input_tokens == 120
    assert telemetry.usage.cached_input_tokens == 25
    assert telemetry.usage.output_tokens == 55
    assert telemetry.usage.reasoning_output_tokens == 10
    assert telemetry.usage.credits is None


def test_parse_exec_jsonl_marks_failed_runs_and_keeps_missing_usage_unknown(tmp_path: Path) -> None:
    source = tmp_path / "failed.jsonl"
    source.write_text(
        '{"type":"thread.started","thread_id":"thread-2"}\n'
        '{"type":"turn.failed"}\n',
        encoding="utf-8",
    )

    telemetry = parse_exec_jsonl(source)

    assert telemetry.status == "FAIL"
    assert telemetry.usage.input_tokens is None


def test_parse_exec_jsonl_reports_malformed_line_number(tmp_path: Path) -> None:
    source = tmp_path / "bad.jsonl"
    source.write_text('{"type":"thread.started"}\nnot json\n', encoding="utf-8")

    with pytest.raises(TelemetryParseError, match="line 2"):
        parse_exec_jsonl(source)


def test_import_attaches_telemetry_without_changing_stage_git_evidence(tmp_path: Path) -> None:
    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    baseline = StageBaseline(
        project="demo",
        stage_id="P4B",
        objective="Import telemetry",
        start_commit="start",
        end_commit="end",
    )
    import_baseline(db, baseline)
    import_run_telemetry(db, "demo", "P4B", parse_exec_jsonl(FIXTURE))

    stored = get_stage_baseline(db, "P4B", "demo")
    assert stored is not None
    assert stored.start_commit == "start"
    assert stored.end_commit == "end"
    assert len(stored.telemetry_runs) == 1
    assert stored.telemetry_runs[0].usage.reasoning_output_tokens == 10


def test_telemetry_commands_import_and_show(tmp_path: Path) -> None:
    runner.invoke(app, ["init", str(tmp_path)])
    paths = tmp_path / ".cxo" / "cxo.sqlite"
    import_baseline(
        paths,
        StageBaseline(project=tmp_path.name, stage_id="P4B", objective="Import telemetry"),
    )

    imported = runner.invoke(
        app, ["telemetry", "import", str(FIXTURE), "--stage", "P4B", "--project", str(tmp_path)]
    )
    shown = runner.invoke(app, ["telemetry", "show", "--stage", "P4B", "--project", str(tmp_path)])

    assert imported.exit_code == 0, imported.output
    assert "credits are not" in imported.output
    assert "inferred" in imported.output
    assert shown.exit_code == 0, shown.output
    assert "120 / 25 / 55 / 10" in shown.output
