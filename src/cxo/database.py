from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import cast

from cxo.models import (
    ExecutionRecord,
    StageBaseline,
    StageStatus,
    UsageRecord,
    VerificationRecord,
)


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
        assert cursor.lastrowid is not None
        run_id = cursor.lastrowid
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


def get_stage_baseline(
    db_path: Path, external_stage_id: str | None = None, project: str | None = None
) -> StageBaseline | None:
    """Load one stored stage, defaulting to the most recently inserted stage."""
    if not db_path.exists():
        return None
    with connect(db_path) as conn:
        if external_stage_id is None:
            stage = conn.execute(
                """
                SELECT s.*, p.name AS project_name
                FROM stages s
                JOIN projects p ON p.project_id = s.project_id
                ORDER BY s.stage_id DESC
                LIMIT 1
                """
            ).fetchone()
        elif project is None:
            stage = conn.execute(
                """
                SELECT s.*, p.name AS project_name
                FROM stages s
                JOIN projects p ON p.project_id = s.project_id
                WHERE s.external_stage_id = ?
                ORDER BY s.stage_id DESC
                LIMIT 1
                """,
                (external_stage_id,),
            ).fetchone()
        else:
            stage = conn.execute(
                """
                SELECT s.*, p.name AS project_name
                FROM stages s
                JOIN projects p ON p.project_id = s.project_id
                WHERE s.external_stage_id = ? AND p.name = ?
                ORDER BY s.stage_id DESC
                LIMIT 1
                """,
                (external_stage_id, project),
            ).fetchone()
        if stage is None:
            return None

        stage_pk = int(stage["stage_id"])
        run = conn.execute(
            "SELECT * FROM runs WHERE stage_id=? ORDER BY run_id DESC LIMIT 1", (stage_pk,)
        ).fetchone()
        usage = None
        if run is not None:
            usage = conn.execute("SELECT * FROM usage WHERE run_id=?", (int(run["run_id"]),)).fetchone()
        verification = conn.execute(
            "SELECT * FROM verification WHERE stage_id=?", (stage_pk,)
        ).fetchone()

        def texts(table: str) -> list[str]:
            return [
                str(row["text"])
                for row in conn.execute(
                    f"SELECT text FROM {table} WHERE stage_id=? ORDER BY rowid", (stage_pk,)
                )
            ]

        files = [
            str(row["path"])
            for row in conn.execute(
                "SELECT path FROM stage_files WHERE stage_id=? ORDER BY stage_file_id", (stage_pk,)
            )
        ]
        quality_gates: list[str] = []
        if verification is not None:
            parsed = json.loads(str(verification["quality_gates_json"]))
            if isinstance(parsed, list):
                quality_gates = [str(item) for item in parsed]

        return StageBaseline(
            project=str(stage["project_name"]),
            stage_id=str(stage["external_stage_id"]),
            objective=str(stage["objective"]),
            status=cast(StageStatus, str(stage["status"])),
            start_commit=stage["start_commit"],
            end_commit=stage["end_commit"],
            changed_files_count=stage["changed_files_count"],
            changed_files=files,
            verification=VerificationRecord(
                tests=verification["tests"] if verification is not None else None,
                quality_gates=quality_gates,
            ),
            execution=ExecutionRecord(
                model=run["model"] if run is not None else None,
                reasoning=run["reasoning"] if run is not None else None,
                retries=run["retries"] if run is not None else None,
            ),
            usage=UsageRecord(
                input_tokens=usage["input_tokens"] if usage is not None else None,
                cached_input_tokens=usage["cached_input_tokens"] if usage is not None else None,
                output_tokens=usage["output_tokens"] if usage is not None else None,
                credits=usage["credits"] if usage is not None else None,
            ),
            decisions=texts("decisions"),
            failed_approaches=texts("failures"),
            open_questions=texts("open_questions"),
            source_note=stage["source_note"],
        )


def get_stage_baselines(db_path: Path, project: str) -> list[StageBaseline]:
    """Load one project's stages in insertion order for deterministic local retrieval."""
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        stage_ids = [
            str(row["external_stage_id"])
            for row in conn.execute(
                """
                SELECT s.external_stage_id
                FROM stages s
                JOIN projects p ON p.project_id = s.project_id
                WHERE p.name = ?
                ORDER BY s.stage_id
                """,
                (project,),
            )
        ]
    return [
        record
        for stage_id in stage_ids
        if (record := get_stage_baseline(db_path, stage_id, project))
    ]


def get_procedures(db_path: Path, project: str) -> list[tuple[str, object]]:
    """Load one project's procedures without interpreting or creating them."""
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT pr.name, pr.body_json
            FROM procedures pr
            JOIN projects p ON p.project_id = pr.project_id
            WHERE p.name = ?
            ORDER BY pr.procedure_id
            """,
            (project,),
        ).fetchall()
    procedures: list[tuple[str, object]] = []
    for row in rows:
        body = json.loads(str(row["body_json"]))
        procedures.append((str(row["name"]), body))
    return procedures
