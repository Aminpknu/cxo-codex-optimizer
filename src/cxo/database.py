from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from cxo.models import StageBaseline


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS projects (
    project_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stages (
    stage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    external_stage_id TEXT NOT NULL,
    objective TEXT NOT NULL,
    status TEXT NOT NULL,
    start_commit TEXT,
    end_commit TEXT,
    changed_files_count INTEGER,
    source_note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project_id, external_stage_id),
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    model TEXT,
    reasoning TEXT,
    retries INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS usage (
    usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL UNIQUE,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    output_tokens INTEGER,
    credits REAL,
    FOREIGN KEY(run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS verification (
    verification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL UNIQUE,
    tests TEXT,
    quality_gates_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS failures (
    failure_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS open_questions (
    question_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stage_files (
    stage_file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS procedures (
    procedure_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    body_json TEXT NOT NULL,
    confidence REAL,
    successful_uses INTEGER NOT NULL DEFAULT 0,
    UNIQUE(project_id, name),
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize_database(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)


def _get_or_create_project(conn: sqlite3.Connection, name: str) -> int:
    conn.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (name,))
    row = conn.execute("SELECT project_id FROM projects WHERE name = ?", (name,)).fetchone()
    assert row is not None
    return int(row["project_id"])


def import_baseline(db_path: Path, record: StageBaseline) -> None:
    with connect(db_path) as conn:
        project_id = _get_or_create_project(conn, record.project)
        conn.execute(
            """
            INSERT INTO stages(
                project_id, external_stage_id, objective, status,
                start_commit, end_commit, changed_files_count, source_note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, external_stage_id) DO UPDATE SET
                objective=excluded.objective,
                status=excluded.status,
                start_commit=excluded.start_commit,
                end_commit=excluded.end_commit,
                changed_files_count=excluded.changed_files_count,
                source_note=excluded.source_note
            """,
            (
                project_id,
                record.stage_id,
                record.objective,
                record.status,
                record.start_commit,
                record.end_commit,
                record.changed_files_count,
                record.source_note,
            ),
        )
        stage_row = conn.execute(
            "SELECT stage_id FROM stages WHERE project_id=? AND external_stage_id=?",
            (project_id, record.stage_id),
        ).fetchone()
        assert stage_row is not None
        stage_pk = int(stage_row["stage_id"])

        conn.execute("DELETE FROM runs WHERE stage_id=?", (stage_pk,))
        cursor = conn.execute(
            "INSERT INTO runs(stage_id, model, reasoning, retries) VALUES (?, ?, ?, ?)",
            (stage_pk, record.execution.model, record.execution.reasoning, record.execution.retries),
        )
        run_id = int(cursor.lastrowid)
        conn.execute(
            """
            INSERT INTO usage(run_id, input_tokens, cached_input_tokens, output_tokens, credits)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                run_id,
                record.usage.input_tokens,
                record.usage.cached_input_tokens,
                record.usage.output_tokens,
                record.usage.credits,
            ),
        )

        conn.execute("DELETE FROM verification WHERE stage_id=?", (stage_pk,))
        conn.execute(
            "INSERT INTO verification(stage_id, tests, quality_gates_json) VALUES (?, ?, ?)",
            (stage_pk, record.verification.tests, json.dumps(record.verification.quality_gates)),
        )

        for table in ("decisions", "failures", "open_questions", "stage_files"):
            conn.execute(f"DELETE FROM {table} WHERE stage_id=?", (stage_pk,))

        conn.executemany(
            "INSERT INTO decisions(stage_id, text) VALUES (?, ?)",
            [(stage_pk, item) for item in record.decisions],
        )
        conn.executemany(
            "INSERT INTO failures(stage_id, text) VALUES (?, ?)",
            [(stage_pk, item) for item in record.failed_approaches],
        )
        conn.executemany(
            "INSERT INTO open_questions(stage_id, text) VALUES (?, ?)",
            [(stage_pk, item) for item in record.open_questions],
        )
        conn.executemany(
            "INSERT INTO stage_files(stage_id, path) VALUES (?, ?)",
            [(stage_pk, item) for item in record.changed_files],
        )


def counts(db_path: Path) -> dict[str, int]:
    if not db_path.exists():
        return {"projects": 0, "stages": 0, "runs": 0, "procedures": 0}
    with connect(db_path) as conn:
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("projects", "stages", "runs", "procedures")
        }
