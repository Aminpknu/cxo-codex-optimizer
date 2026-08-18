from __future__ import annotations

import subprocess
from pathlib import Path

from cxo.capture import begin_capture, finish_capture, load_capture, parse_report_sections
from cxo.git_state import GitError
from cxo.database import get_stage_baseline, initialize_database


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def init_repo(path: Path) -> str:
    run(path, "git", "init", "-b", "main")
    run(path, "git", "config", "user.email", "test@example.com")
    run(path, "git", "config", "user.name", "CXO Test")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    run(path, "git", "add", "a.txt")
    run(path, "git", "commit", "-m", "initial")
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_parse_report_sections_is_conservative() -> None:
    text = """# Result
Unstructured claim should not be captured.

## Decisions
* Keep deterministic parsing.
* Do not infer missing telemetry.

## Verification
- Tests: 7 passed
- Ruff passed

## Failed approaches
* Regex over arbitrary prose was rejected.

## Open questions
* Automatic Codex telemetry remains future work.
"""
    parsed = parse_report_sections(text)
    assert parsed.decisions == [
        "Keep deterministic parsing.",
        "Do not infer missing telemetry.",
    ]
    assert parsed.verification_items == ["Tests: 7 passed", "Ruff passed"]
    assert parsed.failed_approaches == ["Regex over arbitrary prose was rejected."]
    assert parsed.open_questions == ["Automatic Codex telemetry remains future work."]


def test_parse_report_sections_accepts_cxo_final_report_style() -> None:
    text = """CXO-P3 Final Report

Verification

\\- `pytest --basetemp C:\\tmp\\cxo-p3-pytest`: `17 passed in 10.54s`
\\- Focused Ruff: `All checks passed!`

Decisions

\\- Used transparent normalized prompt-term coverage with stop-word removal.
\\- Created timestamped non-overwriting artifacts plus `latest.md`.

Failed approaches

`None.`

Open questions

\\- Repository-wide Ruff configuration flags established Typer callback defaults.
"""
    parsed = parse_report_sections(text)
    assert parsed.verification_items == [
        "`pytest --basetemp C:\\tmp\\cxo-p3-pytest`: `17 passed in 10.54s`",
        "Focused Ruff: `All checks passed!`",
    ]
    assert parsed.decisions == [
        "Used transparent normalized prompt-term coverage with stop-word removal.",
        "Created timestamped non-overwriting artifacts plus `latest.md`.",
    ]
    assert parsed.failed_approaches == []
    assert parsed.open_questions == [
        "Repository-wide Ruff configuration flags established Typer callback defaults."
    ]


def test_parse_report_sections_treats_none_open_questions_as_empty() -> None:
    parsed = parse_report_sections("## Open questions\n\n`None.`\n")

    assert parsed.open_questions == []


def test_begin_and_load_capture(tmp_path: Path) -> None:
    start = init_repo(tmp_path)
    stages = tmp_path / ".cxo" / "stages"
    session = begin_capture(tmp_path, stages, "M5 / capture", "Capture a fresh stage")
    loaded = load_capture(stages, "M5 / capture")
    assert session.start_commit == start
    assert loaded.stage_id == "M5 / capture"
    assert loaded.objective == "Capture a fresh stage"


def test_finish_capture_collects_git_and_report_evidence(tmp_path: Path) -> None:
    start = init_repo(tmp_path)
    cxo_dir = tmp_path / ".cxo"
    db_path = cxo_dir / "cxo.sqlite"
    stages = cxo_dir / "stages"
    initialize_database(db_path)
    begin_capture(tmp_path, stages, "M6", "Implement capture")

    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("new\n", encoding="utf-8")
    run(tmp_path, "git", "add", "a.txt", "b.txt")
    run(tmp_path, "git", "commit", "-m", "stage work")

    report = tmp_path / "codex-report.md"
    report.write_text(
        """## Verification
- Tests: 11 passed
- Ruff passed

## Decisions
- Store only structured evidence.

## Open questions
- Usage telemetry is not captured yet.
""",
        encoding="utf-8",
    )
    record = finish_capture(
        root=tmp_path,
        db_path=db_path,
        stages_dir=stages,
        stage_id="M6",
        report_path=report,
        status="PASS",
        model="terra",
        reasoning="medium",
    )
    assert record.start_commit == start
    assert record.end_commit != start
    assert record.changed_files == ["a.txt", "b.txt"]
    assert record.verification.tests == "11 passed"
    assert record.verification.quality_gates == ["Ruff passed"]
    assert record.decisions == ["Store only structured evidence."]
    assert record.open_questions == ["Usage telemetry is not captured yet."]
    assert record.execution.model == "terra"

    stored = get_stage_baseline(db_path, "M6")
    assert stored is not None
    assert stored.changed_files == ["a.txt", "b.txt"]
    assert stored.execution.reasoning == "medium"


def test_finish_capture_includes_dirty_worktree(tmp_path: Path) -> None:
    init_repo(tmp_path)
    cxo_dir = tmp_path / ".cxo"
    db_path = cxo_dir / "cxo.sqlite"
    stages = cxo_dir / "stages"
    initialize_database(db_path)
    begin_capture(tmp_path, stages, "M7", "Capture uncommitted work")
    (tmp_path / "a.txt").write_text("dirty\n", encoding="utf-8")
    report = tmp_path / "report.md"
    report.write_text("## Decisions\n- Keep dirty-file evidence.\n", encoding="utf-8")

    record = finish_capture(
        root=tmp_path,
        db_path=db_path,
        stages_dir=stages,
        stage_id="M7",
        report_path=report,
        status="PARTIAL",
    )
    assert record.changed_files == ["a.txt"]
    assert record.start_commit == record.end_commit

def test_begin_capture_rejects_dirty_worktree(tmp_path: Path) -> None:
    init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("dirty\n", encoding="utf-8")
    stages = tmp_path / ".cxo" / "stages"
    try:
        begin_capture(tmp_path, stages, "M8", "Must begin clean")
    except GitError as exc:
        assert "must be clean" in str(exc)
    else:
        raise AssertionError("dirty capture begin should fail")
