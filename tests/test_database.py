from __future__ import annotations

import sqlite3
from pathlib import Path

from cxo.database import counts, get_stage_baseline, import_baseline, initialize_database
from cxo.models import StageBaseline


def test_initialize_and_import_baseline(tmp_path: Path) -> None:
    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    assert counts(db) == {"projects": 0, "stages": 0, "runs": 0, "procedures": 0}

    record = StageBaseline(
        project="demo",
        stage_id="M1",
        objective="Add a deterministic parser",
        status="PASS",
        start_commit="abc",
        end_commit="def",
        changed_files_count=1,
    )
    import_baseline(db, record)
    assert counts(db) == {"projects": 1, "stages": 1, "runs": 1, "procedures": 0}

    # Importing the same stage updates it rather than duplicating it.
    import_baseline(db, record)
    assert counts(db) == {"projects": 1, "stages": 1, "runs": 1, "procedures": 0}


def test_load_stage_baseline_round_trip(tmp_path: Path) -> None:
    from cxo.database import get_stage_baseline

    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    record = StageBaseline(
        project="demo",
        stage_id="M2",
        objective="Verify handoff storage",
        status="PASS",
        verification={"tests": "7 passed", "quality_gates": ["ruff passed"]},
        decisions=["Keep deterministic output."],
        open_questions=["Telemetry unavailable."],
    )
    import_baseline(db, record)
    loaded = get_stage_baseline(db, "M2")
    assert loaded is not None
    assert loaded.stage_id == "M2"
    assert loaded.verification.tests == "7 passed"
    assert loaded.decisions == ["Keep deterministic output."]
    assert loaded.usage.credits is None


def test_pre_p4b_database_is_migrated_before_reading_new_usage_fields(tmp_path: Path) -> None:
    db = tmp_path / "cxo.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE projects (project_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
            CREATE TABLE stages (
                stage_id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL,
                external_stage_id TEXT NOT NULL, objective TEXT NOT NULL, status TEXT NOT NULL,
                start_commit TEXT, end_commit TEXT, changed_files_count INTEGER, source_note TEXT
            );
            CREATE TABLE runs (
                run_id INTEGER PRIMARY KEY, stage_id INTEGER NOT NULL, model TEXT, reasoning TEXT,
                retries INTEGER
            );
            CREATE TABLE usage (
                usage_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL UNIQUE, input_tokens INTEGER,
                cached_input_tokens INTEGER, output_tokens INTEGER, credits REAL
            );
            CREATE TABLE verification (
                verification_id INTEGER PRIMARY KEY, stage_id INTEGER NOT NULL UNIQUE, tests TEXT,
                quality_gates_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE decisions (decision_id INTEGER PRIMARY KEY, stage_id INTEGER, text TEXT);
            CREATE TABLE failures (failure_id INTEGER PRIMARY KEY, stage_id INTEGER, text TEXT);
            CREATE TABLE open_questions (question_id INTEGER PRIMARY KEY, stage_id INTEGER, text TEXT);
            CREATE TABLE stage_files (stage_file_id INTEGER PRIMARY KEY, stage_id INTEGER, path TEXT);
            """
        )
        conn.execute("INSERT INTO projects VALUES (1, 'demo')")
        conn.execute(
            "INSERT INTO stages VALUES (1, 1, 'OLD', 'Historical stage', 'PASS', 'abc', 'def', 2, NULL)"
        )
        conn.execute("INSERT INTO runs VALUES (1, 1, 'old-model', NULL, 1)")
        conn.execute("INSERT INTO usage VALUES (1, 1, 10, 2, 4, NULL)")
        conn.execute("INSERT INTO verification VALUES (1, 1, 'old tests', '[]')")
        conn.execute("INSERT INTO decisions VALUES (1, 1, 'Preserve evidence.')")

    loaded = get_stage_baseline(db, "OLD", "demo")

    assert loaded is not None
    assert loaded.start_commit == "abc"
    assert loaded.end_commit == "def"
    assert loaded.usage.input_tokens == 10
    assert loaded.usage.reasoning_output_tokens is None
    assert loaded.decisions == ["Preserve evidence."]
    with sqlite3.connect(db) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(usage)")}
        assert "reasoning_output_tokens" in columns
        assert conn.execute("SELECT reasoning_output_tokens FROM usage WHERE usage_id=1").fetchone() == (
            None,
        )
        assert conn.execute("SELECT COUNT(*) FROM telemetry_runs").fetchone() == (0,)
