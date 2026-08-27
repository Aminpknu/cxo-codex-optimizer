from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import cast

from cxo.models import (
    ExecutionRecord,
    RunStatus,
    RunTelemetry,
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
    capture_started_at TEXT,
    capture_finished_at TEXT,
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
    cache_write_input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_output_tokens INTEGER,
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

CREATE TABLE IF NOT EXISTS telemetry_runs (
    telemetry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage_id INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    source TEXT,
    role TEXT,
    parent_thread_id TEXT,
    thread_id TEXT,
    session_id TEXT,
    status TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    duration_seconds REAL,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    cache_write_input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_output_tokens INTEGER,
    model_effort_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(stage_id) REFERENCES stages(stage_id) ON DELETE CASCADE,
    UNIQUE(stage_id, source_path)
);

CREATE TABLE IF NOT EXISTS local_runs (
    local_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    run_key TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    route_tier TEXT NOT NULL,
    route_confidence TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    result_status TEXT NOT NULL,
    latency_seconds REAL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    load_duration_ns INTEGER,
    prompt_eval_duration_ns INTEGER,
    eval_duration_ns INTEGER,
    error_category TEXT,
    external_call_occurred INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS local_runs_project_created_idx
ON local_runs(project_id, local_run_id DESC);

CREATE TABLE IF NOT EXISTS routing_decisions (
    routing_decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_key TEXT NOT NULL UNIQUE,
    project_id INTEGER NOT NULL,
    prompt_hash TEXT NOT NULL,
    task_class TEXT NOT NULL,
    baseline_tier TEXT NOT NULL,
    adaptive_tier TEXT NOT NULL,
    effective_tier TEXT NOT NULL,
    confidence TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    safety_floor TEXT NOT NULL,
    adaptive_applied INTEGER NOT NULL,
    external_call_occurred INTEGER NOT NULL DEFAULT 0,
    outcome_status TEXT,
    outcome_ref TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS routing_decisions_project_class_idx
ON routing_decisions(project_id, task_class, effective_tier, routing_decision_id DESC);

CREATE TABLE IF NOT EXISTS benchmark_cases (
    benchmark_case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    case_key TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    prompt_path TEXT NOT NULL,
    starting_commit TEXT NOT NULL,
    task_class TEXT NOT NULL,
    pf2_enabled INTEGER NOT NULL DEFAULT 0,
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    timeout_seconds INTEGER NOT NULL,
    allowed_files_json TEXT NOT NULL DEFAULT '[]',
    reasoning_effort TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project_id, case_key),
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS benchmark_runs (
    benchmark_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_key TEXT NOT NULL UNIQUE,
    benchmark_case_id INTEGER NOT NULL,
    normalized_tier TEXT NOT NULL,
    configured_model TEXT NOT NULL,
    actual_model TEXT,
    reasoning_effort TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_seconds REAL,
    process_exit_code INTEGER,
    event_count INTEGER,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    cache_write_input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_output_tokens INTEGER,
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    changed_files_json TEXT NOT NULL DEFAULT '[]',
    diff_stat TEXT,
    cleanup_status TEXT NOT NULL,
    retained_worktree_path TEXT,
    external_call_occurred INTEGER NOT NULL DEFAULT 1,
    credits REAL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(benchmark_case_id) REFERENCES benchmark_cases(benchmark_case_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS benchmark_runs_case_tier_idx
ON benchmark_runs(benchmark_case_id, normalized_tier, benchmark_run_id DESC);

CREATE TABLE IF NOT EXISTS benchmark_revalidations (
    benchmark_revalidation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    benchmark_run_id INTEGER NOT NULL,
    revalidation_status TEXT NOT NULL,
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    changed_files_json TEXT NOT NULL DEFAULT '[]',
    diff_stat TEXT,
    allowed_files_ok INTEGER NOT NULL,
    reason TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    external_call_occurred INTEGER NOT NULL DEFAULT 0,
    revalidated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(benchmark_run_id) REFERENCES benchmark_runs(benchmark_run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS benchmark_revalidations_run_idx
ON benchmark_revalidations(benchmark_run_id, benchmark_revalidation_id DESC);

CREATE TABLE IF NOT EXISTS learning_snapshots (
    learning_snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    policy_version TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project_id, policy_version, evidence_hash),
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS learning_snapshots_project_idx
ON learning_snapshots(project_id, learning_snapshot_id DESC);

CREATE TABLE IF NOT EXISTS orchestration_runs (
    orchestration_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_key TEXT NOT NULL UNIQUE,
    project_id INTEGER NOT NULL,
    task_hash TEXT NOT NULL,
    task_class TEXT NOT NULL,
    reasoning_effort TEXT,
    baseline_tier TEXT NOT NULL,
    adaptive_tier TEXT NOT NULL,
    effective_tier TEXT NOT NULL,
    safety_floor TEXT NOT NULL,
    learned_preferred_tier TEXT,
    learned_confidence TEXT,
    disposition TEXT NOT NULL,
    provider_availability_json TEXT NOT NULL DEFAULT '{}',
    effective_executable INTEGER NOT NULL DEFAULT 0,
    preflight_path TEXT,
    preflight_hash TEXT,
    external_call_occurred INTEGER NOT NULL DEFAULT 0,
    local_run_key TEXT,
    deterministic_result_json TEXT,
    completion_status TEXT NOT NULL DEFAULT 'UNKNOWN',
    completion_ref TEXT,
    policy_versions_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS orchestration_runs_project_created_idx
ON orchestration_runs(project_id, orchestration_run_id DESC);
"""

_SHA256_HEX = frozenset("0123456789abcdef")


def _require_sha256(value: object) -> str:
    """Reject accidental prompt text at the metadata persistence boundary."""
    if not isinstance(value, str) or len(value) != 64 or not set(value) <= _SHA256_HEX:
        raise ValueError("prompt_hash must be a lowercase SHA-256 hexadecimal digest")
    return value


@dataclass(frozen=True)
class StageSummary:
    """The compact, read-only representation used by ``cxo stages``."""

    stage_id: str
    status: str
    objective: str
    start_commit: str | None
    end_commit: str | None
    model: str | None
    reasoning: str | None
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    measured_telemetry: bool
    capture_finished_at: str | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class StageDetail:
    """A project-scoped detailed stage view for read-only CLI inspection."""

    record: StageBaseline
    model: str | None
    reasoning: str | None
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    reasoning_output_tokens: int | None
    measured_telemetry: bool

    def to_dict(self) -> dict[str, object]:
        record = self.record
        return {
            "stage_id": record.stage_id,
            "status": record.status,
            "objective": record.objective,
            "verification": record.verification.model_dump(mode="json"),
            "start_commit": record.start_commit,
            "end_commit": record.end_commit,
            "changed_files_count": record.changed_files_count,
            "changed_files": record.changed_files,
            "decisions": record.decisions,
            "failed_approaches": record.failed_approaches,
            "open_questions": record.open_questions,
            "execution": {
                "model": self.model,
                "reasoning": self.reasoning,
                "retries": record.execution.retries,
            },
            "usage": {
                "input_tokens": self.input_tokens,
                "cached_input_tokens": self.cached_input_tokens,
                "output_tokens": self.output_tokens,
                "reasoning_output_tokens": self.reasoning_output_tokens,
                "credits": record.usage.credits,
            },
            "measured_telemetry": self.measured_telemetry,
            "imported_telemetry": [
                {
                    "source_path": run.source_path,
                    "source": run.source,
                    "status": run.status,
                    "event_count": run.event_count,
                }
                for run in record.telemetry_runs
            ],
            "source_note": record.source_note,
        }


def _unique_paths(paths: list[str]) -> list[str]:
    """Return file paths once, retaining their first stored order."""
    return list(dict.fromkeys(paths))


def compare_stage_details(left: StageDetail, right: StageDetail) -> dict[str, object]:
    """Build a deterministic comparison from the established detailed-stage views.

    ``StageDetail`` has already applied the conservative imported-telemetry fallback,
    so this function only compares resolved values and never estimates missing data.
    """
    left_payload = left.to_dict()
    right_payload = right.to_dict()
    left_execution = cast(dict[str, object], left_payload["execution"])
    right_execution = cast(dict[str, object], right_payload["execution"])
    left_usage = cast(dict[str, object], left_payload["usage"])
    right_usage = cast(dict[str, object], right_payload["usage"])
    left_verification = cast(dict[str, object], left_payload["verification"])
    right_verification = cast(dict[str, object], right_payload["verification"])

    def relationship(left_value: object, right_value: object) -> str:
        if left_value is None or right_value is None:
            return "unknown"
        return "same" if left_value == right_value else "different"

    left_files = _unique_paths(cast(list[str], left_payload["changed_files"]))
    right_files = _unique_paths(cast(list[str], right_payload["changed_files"]))
    right_file_set = set(right_files)
    left_file_set = set(left_files)
    token_fields = (
        "input_tokens",
        "cached_input_tokens",
        "reasoning_output_tokens",
        "output_tokens",
    )
    token_deltas = {
        field: (
            cast(int, right_usage[field]) - cast(int, left_usage[field])
            if isinstance(left_usage[field], int) and isinstance(right_usage[field], int)
            else None
        )
        for field in token_fields
    }
    return {
        "left": left_payload,
        "right": right_payload,
        "comparison": {
            "status": {
                "relationship": relationship(left_payload["status"], right_payload["status"]),
                "left": left_payload["status"],
                "right": right_payload["status"],
            },
            "model": {
                "relationship": relationship(left_execution["model"], right_execution["model"]),
                "left": left_execution["model"],
                "right": right_execution["model"],
            },
            "reasoning": {
                "relationship": relationship(
                    left_execution["reasoning"], right_execution["reasoning"]
                ),
                "left": left_execution["reasoning"],
                "right": right_execution["reasoning"],
            },
            "tests": {
                "relationship": relationship(
                    left_verification["tests"], right_verification["tests"]
                ),
                "left": left_verification["tests"],
                "right": right_verification["tests"],
            },
            "changed_files": {
                "overlap": [path for path in left_files if path in right_file_set],
                "left_only": [path for path in left_files if path not in right_file_set],
                "right_only": [path for path in right_files if path not in left_file_set],
            },
            "token_deltas": token_deltas,
        },
    }


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _migrate_schema(conn)
    return conn


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Apply additive, idempotent migrations before every CXO database operation."""
    conn.executescript(SCHEMA)

    def ensure(table: str, column: str, definition: str) -> None:
        columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    ensure("usage", "reasoning_output_tokens", "INTEGER")
    ensure("usage", "cache_write_input_tokens", "INTEGER")
    stage_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(stages)")}
    for column in ("capture_started_at", "capture_finished_at"):
        if column not in stage_columns:
            conn.execute(f"ALTER TABLE stages ADD COLUMN {column} TEXT")
    for column, definition in (
        ("source", "TEXT"),
        ("role", "TEXT"),
        ("parent_thread_id", "TEXT"),
        ("cache_write_input_tokens", "INTEGER"),
        ("model_effort_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        ensure("telemetry_runs", column, definition)


def initialize_database(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path):
        pass


def insert_local_run(db_path: Path, project: str, record: dict[str, object]) -> None:
    """Persist metadata-only local execution telemetry; prompt and response are excluded."""
    with connect(db_path) as conn:
        project_id = _get_or_create_project(conn, project)
        record = {**record, "prompt_hash": _require_sha256(record.get("prompt_hash"))}
        conn.execute(
            """INSERT OR IGNORE INTO local_runs(
                project_id, run_key, provider, model, route_tier, route_confidence,
                prompt_hash, result_status, latency_seconds, input_tokens, output_tokens,
                load_duration_ns, prompt_eval_duration_ns, eval_duration_ns, error_category,
                external_call_occurred
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                project_id,
                *(
                    record.get(key)
                    for key in (
                        "run_id",
                        "provider",
                        "model",
                        "route_tier",
                        "route_confidence",
                        "prompt_hash",
                        "result_status",
                        "latency_seconds",
                        "input_tokens",
                        "output_tokens",
                        "load_duration_ns",
                        "prompt_eval_duration_ns",
                        "eval_duration_ns",
                        "error_category",
                        "external_call_occurred",
                    )
                ),
            ),
        )


def get_local_runs(db_path: Path, project: str, limit: int) -> list[dict[str, object]]:
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT run_key, provider, model, route_tier, route_confidence, prompt_hash,
                      result_status, latency_seconds, input_tokens, output_tokens,
                      load_duration_ns, prompt_eval_duration_ns, eval_duration_ns,
                      error_category, external_call_occurred, local_runs.created_at
               FROM local_runs JOIN projects USING(project_id)
               WHERE projects.name = ? ORDER BY local_run_id DESC LIMIT ?""",
            (project, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def insert_orchestration_run(db_path: Path, project: str, record: dict[str, object]) -> None:
    """Persist compact run provenance only; task and model-response bodies are excluded."""
    with connect(db_path) as conn:
        project_id = _get_or_create_project(conn, project)
        task_hash = _require_sha256(record.get("task_hash"))
        conn.execute(
            """INSERT INTO orchestration_runs(
                run_key, project_id, task_hash, task_class, reasoning_effort,
                baseline_tier, adaptive_tier, effective_tier, safety_floor,
                learned_preferred_tier, learned_confidence, disposition,
                provider_availability_json, effective_executable, preflight_path,
                preflight_hash, external_call_occurred, local_run_key,
                deterministic_result_json, completion_status, completion_ref,
                policy_versions_json, provenance_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                record["run_id"], project_id, task_hash, record["task_class"],
                record.get("reasoning_effort"), record["baseline_tier"],
                record["adaptive_tier"], record["effective_tier"], record["safety_floor"],
                record.get("learned_preferred_tier"), record.get("learned_confidence"),
                record["disposition"],
                json.dumps(record.get("provider_availability", {}), sort_keys=True),
                int(bool(record.get("effective_executable", False))), record.get("preflight_path"),
                record.get("preflight_hash"), 0, record.get("local_run_key"),
                json.dumps(record["deterministic_result"], sort_keys=True)
                if record.get("deterministic_result") is not None else None,
                record.get("completion_status", "UNKNOWN"), record.get("completion_ref"),
                json.dumps(record.get("policy_versions", {}), sort_keys=True),
                json.dumps(record.get("provenance", {}), sort_keys=True),
            ),
        )


def update_orchestration_run(
    db_path: Path, project: str, run_key: str, updates: dict[str, object]
) -> bool:
    """Update only explicit compact outcome fields on a project-scoped orchestration run."""
    allowed = {
        "disposition": "disposition",
        "local_run_key": "local_run_key",
        "deterministic_result": "deterministic_result_json",
        "completion_status": "completion_status",
        "completion_ref": "completion_ref",
    }
    assignments: list[str] = []
    values: list[object] = []
    for key, column in allowed.items():
        if key not in updates:
            continue
        assignments.append(f"{column}=?")
        value = updates[key]
        values.append(json.dumps(value, sort_keys=True) if key == "deterministic_result" else value)
    if not assignments:
        return False
    with connect(db_path) as conn:
        cursor = conn.execute(
            f"""UPDATE orchestration_runs SET {', '.join(assignments)}
                WHERE run_key=? AND project_id=(SELECT project_id FROM projects WHERE name=?)""",
            (*values, run_key, project),
        )
    return cursor.rowcount > 0


def get_orchestration_run(db_path: Path, project: str, run_key: str) -> dict[str, object] | None:
    if not db_path.exists():
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT run_key AS run_id, task_hash, task_class, reasoning_effort,
                      baseline_tier, adaptive_tier, effective_tier, safety_floor,
                      learned_preferred_tier, learned_confidence, disposition,
                      provider_availability_json, effective_executable, preflight_path,
                      preflight_hash, external_call_occurred, local_run_key,
                      deterministic_result_json, completion_status, completion_ref,
                      policy_versions_json, provenance_json,
                      orchestration_runs.created_at AS created_at
               FROM orchestration_runs JOIN projects USING(project_id)
               WHERE projects.name=? AND run_key=?""",
            (project, run_key),
        ).fetchone()
    return _orchestration_row(dict(row)) if row is not None else None


def get_orchestration_runs(db_path: Path, project: str, limit: int) -> list[dict[str, object]]:
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT run_key AS run_id, task_hash, task_class, reasoning_effort,
                      baseline_tier, adaptive_tier, effective_tier, safety_floor,
                      learned_preferred_tier, learned_confidence, disposition,
                      provider_availability_json, effective_executable, preflight_path,
                      preflight_hash, external_call_occurred, local_run_key,
                      deterministic_result_json, completion_status, completion_ref,
                      policy_versions_json, provenance_json,
                      orchestration_runs.created_at AS created_at
               FROM orchestration_runs JOIN projects USING(project_id)
               WHERE projects.name=? ORDER BY orchestration_run_id DESC LIMIT ?""",
            (project, limit),
        ).fetchall()
    return [_orchestration_row(dict(row)) for row in rows]


def _orchestration_row(row: dict[str, object]) -> dict[str, object]:
    for key in (
        "provider_availability_json", "deterministic_result_json", "policy_versions_json",
        "provenance_json",
    ):
        value = row.pop(key, None)
        row[key.removesuffix("_json")] = json.loads(str(value)) if value is not None else None
    row["effective_executable"] = bool(row["effective_executable"])
    row["external_call_occurred"] = bool(row["external_call_occurred"])
    return row


def record_routing_decision(db_path: Path, project: str, record: dict[str, object]) -> None:
    """Persist advisory metadata only; callers supply a SHA-256, never prompt text."""
    with connect(db_path) as conn:
        project_id = _get_or_create_project(conn, project)
        record = {**record, "prompt_hash": _require_sha256(record.get("prompt_hash"))}
        conn.execute(
            """INSERT OR IGNORE INTO routing_decisions(
                decision_key, project_id, prompt_hash, task_class, baseline_tier,
                adaptive_tier, effective_tier, confidence, policy_version, evidence_json,
                safety_floor, adaptive_applied, external_call_occurred, outcome_status, outcome_ref
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                record["decision_key"],
                project_id,
                record["prompt_hash"],
                record["task_class"],
                record["baseline_tier"],
                record["adaptive_tier"],
                record["effective_tier"],
                record["confidence"],
                record["policy_version"],
                json.dumps(record["evidence"], sort_keys=True),
                record["safety_floor"],
                int(bool(record["adaptive_applied"])),
                0,
                record.get("outcome_status"),
                record.get("outcome_ref"),
            ),
        )


def _tier_from_model(model: str | None) -> str | None:
    if model is None:
        return None
    lower = model.casefold()
    for tier, token in (("codex-sol", "sol"), ("codex-terra", "terra"), ("codex-luna", "luna")):
        if token in lower:
            return tier
    return "cheap-coding" if "cheap-coding" in lower else None


def routing_evidence(db_path: Path, project: str, task_class: str) -> dict[str, object]:
    """Return conservative, project-scoped structured outcome counts for one class."""
    empty: dict[str, dict[str, object]] = {}
    if not db_path.exists():
        return {
            "task_class": task_class,
            "total_outcomes": 0,
            "by_tier": empty,
            "provenance": ["no initialized CXO database"],
        }
    outcomes: dict[str, list[tuple[str, float | None]]] = {}
    with connect(db_path) as conn:
        # A captured stage links automatically only when its objective exactly matches a
        # recorded prompt hash. Otherwise its outcome remains deliberately unknown.
        stages = conn.execute(
            """SELECT s.external_stage_id, s.objective, s.status, r.model, v.tests,
                      v.quality_gates_json
               FROM stages s JOIN projects p ON p.project_id=s.project_id
               LEFT JOIN runs r ON r.stage_id=s.stage_id
               LEFT JOIN verification v ON v.stage_id=s.stage_id
               WHERE p.name=? ORDER BY s.stage_id DESC""",
            (project,),
        ).fetchall()
        from cxo.routing import analyze_task
        from cxo.routing import task_class as classify_task

        for stage in stages:
            objective = str(stage["objective"])
            if classify_task(analyze_task(objective, [])) != task_class:
                continue
            tier = _tier_from_model(stage["model"])
            if tier is None:
                continue
            quality = json.loads(str(stage["quality_gates_json"] or "[]"))
            verified = bool(stage["tests"]) or bool(quality)
            outcome = "PASS" if stage["status"] == "PASS" and verified else str(stage["status"])
            outcomes.setdefault(tier, []).append((outcome, None))
            prompt_hash = sha256(objective.encode("utf-8")).hexdigest()
            conn.execute(
                """UPDATE routing_decisions SET outcome_status=?, outcome_ref=?
                   WHERE project_id=(SELECT project_id FROM projects WHERE name=?)
                   AND prompt_hash=? AND outcome_status IS NULL""",
                (outcome, f"stage:{stage['external_stage_id']}", project, prompt_hash),
            )
        # P5B local runs are all policy-approved non-coding local tasks, so only use them here.
        if task_class == "low-risk-text":
            rows = conn.execute(
                """SELECT result_status, latency_seconds
                   FROM local_runs JOIN projects USING(project_id)
                   WHERE projects.name=? AND route_tier='cheap-local' ORDER BY local_run_id DESC""",
                (project,),
            ).fetchall()
            outcomes["cheap-local"] = [
                (str(row["result_status"]), row["latency_seconds"]) for row in rows
            ]
        rows = conn.execute(
            """SELECT effective_tier, outcome_status, outcome_ref
               FROM routing_decisions JOIN projects USING(project_id)
               WHERE projects.name=? AND task_class=? AND outcome_status IS NOT NULL
               ORDER BY routing_decision_id DESC""",
            (project, task_class),
        ).fetchall()
        for row in rows:
            # A route decision linked above to a captured stage records provenance for that
            # decision, but the stage itself is already included as an outcome.  Counting it
            # again could let one completed stage satisfy a conservative evidence threshold.
            if str(row["outcome_ref"] or "").startswith("stage:"):
                continue
            outcomes.setdefault(str(row["effective_tier"]), []).append(
                (str(row["outcome_status"]), None)
            )
        benchmark_rows = conn.execute(
            """SELECT br.normalized_tier, br.status, br.duration_seconds, br.actual_model,
                      br.event_count,
                      (SELECT bvr.revalidation_status FROM benchmark_revalidations bvr
                       WHERE bvr.benchmark_run_id=br.benchmark_run_id
                         AND bvr.revalidation_status='PASS'
                       ORDER BY bvr.benchmark_revalidation_id DESC LIMIT 1) AS revalidated_status
               FROM benchmark_runs br
               JOIN benchmark_cases bc ON bc.benchmark_case_id=br.benchmark_case_id
               JOIN projects p ON p.project_id=bc.project_id
               WHERE p.name=? AND bc.task_class=? ORDER BY br.benchmark_run_id DESC""",
            (project, task_class),
        ).fetchall()
        for row in benchmark_rows:
            # Benchmark PASS already means deterministic acceptance passed.  It is separate
            # evidence from captured stages, preserving case/run provenance in its own tables.
            if row["actual_model"] is not None or int(row["event_count"] or 0) > 0:
                outcomes.setdefault(str(row["normalized_tier"]), []).append(
                    (str(row["revalidated_status"] or row["status"]), row["duration_seconds"])
                )
    by_tier: dict[str, dict[str, object]] = {}
    for tier, values in sorted(outcomes.items()):
        success = sum(status in {"PASS", "ACCEPT"} for status, _ in values)
        fail = sum(status == "FAIL" for status, _ in values)
        review = sum(status == "REVIEW" for status, _ in values)
        unknown = len(values) - success - fail - review
        latencies = [latency for _, latency in values if latency is not None]
        by_tier[tier] = {
            "completed_outcomes": success + fail + review,
            "success": success,
            "pass_or_accept": success,
            "fail": fail,
            "review": review,
            "unknown": unknown,
            "success_rate": success / (success + fail + review)
            if success + fail + review
            else None,
            "recent_failure": any(status == "FAIL" for status, _ in values[:3]),
            "average_latency_seconds": sum(latencies) / len(latencies) if latencies else None,
            "median_latency_seconds": median(latencies) if latencies else None,
        }
    return {
        "task_class": task_class,
        "total_outcomes": sum(
            int(item["completed_outcomes"])
            for item in by_tier.values()
            if isinstance(item["completed_outcomes"], int)
        ),
        "by_tier": by_tier,
        "provenance": ["local-run telemetry", "linked route outcomes", "benchmark runs"],
    }


def routing_stats(db_path: Path, project: str) -> dict[str, object]:
    """Aggregate metadata-only routing outcomes; local and Codex tokens deliberately differ."""
    classes = (
        "deterministic-inspection",
        "low-risk-text",
        "bounded-coding",
        "debugging",
        "refactor",
        "architecture",
        "high-risk",
        "ambiguous",
    )
    evidence = {
        task_class: routing_evidence(db_path, project, task_class) for task_class in classes
    }
    local_tokens: dict[str, int | None] = {"input_tokens": None, "output_tokens": None}
    codex_tokens: dict[str, int | None] = {"input_tokens": None, "output_tokens": None}
    if db_path.exists():
        with connect(db_path) as conn:
            local = conn.execute(
                """SELECT SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens
                   FROM local_runs JOIN projects USING(project_id)
                   WHERE projects.name=?""",
                (project,),
            ).fetchone()
            codex = conn.execute(
                """SELECT SUM(u.input_tokens) AS input_tokens, SUM(u.output_tokens) AS output_tokens
                   FROM usage u JOIN runs r USING(run_id) JOIN stages s USING(stage_id)
                   JOIN projects p ON p.project_id=s.project_id WHERE p.name=?""",
                (project,),
            ).fetchone()
            local_tokens = {
                "input_tokens": local["input_tokens"],
                "output_tokens": local["output_tokens"],
            }
            codex_tokens = {
                "input_tokens": codex["input_tokens"],
                "output_tokens": codex["output_tokens"],
            }
    return {
        "project": project,
        "by_task_class": evidence,
        "tokens": {"local_model_tokens": local_tokens, "codex_tokens": codex_tokens},
        "credits": None,
        "external_call_occurred": False,
    }


def create_benchmark_case(
    db_path: Path, project: str, record: dict[str, object]
) -> dict[str, object]:
    """Insert a frozen, metadata-only benchmark case; prompt content stays on disk."""
    required = ("case_id", "prompt_hash", "prompt_path", "starting_commit", "task_class")
    if any(not record.get(key) for key in required):
        raise ValueError("benchmark case is missing required frozen metadata")
    frozen_hash = _require_sha256(record["prompt_hash"])
    with connect(db_path) as conn:
        project_id = _get_or_create_project(conn, project)
        existing = conn.execute(
            "SELECT * FROM benchmark_cases WHERE project_id=? AND case_key=?",
            (project_id, record["case_id"]),
        ).fetchone()
        if existing is not None:
            proposed = {
                "prompt_hash": frozen_hash,
                "starting_commit": record["starting_commit"],
                "task_class": record["task_class"],
                "pf2_enabled": int(bool(record.get("pf2_enabled", False))),
                "acceptance_json": json.dumps(
                    record.get("acceptance_commands", []), sort_keys=True
                ),
                "reasoning_effort": record.get("reasoning_effort", "medium"),
            }
            current = {key: existing[key] for key in proposed}
            if current != proposed:
                raise ValueError("benchmark case already exists with different frozen metadata")
            return _benchmark_case_from_row(existing, project)
        timeout_value = record.get("timeout_seconds", 600)
        if not isinstance(timeout_value, int):
            raise ValueError("benchmark timeout must be an integer")
        conn.execute(
            """INSERT INTO benchmark_cases(
                project_id, case_key, prompt_hash, prompt_path, starting_commit, task_class,
                pf2_enabled, acceptance_json, timeout_seconds, allowed_files_json,
                reasoning_effort, policy_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                project_id,
                record["case_id"],
                frozen_hash,
                record["prompt_path"],
                record["starting_commit"],
                record["task_class"],
                int(bool(record.get("pf2_enabled"))),
                json.dumps(record.get("acceptance_commands", []), sort_keys=True),
                timeout_value,
                json.dumps(record.get("allowed_files", []), sort_keys=True),
                record.get("reasoning_effort", "medium"),
                record.get("policy_version", "P7A"),
            ),
        )
        row = conn.execute(
            "SELECT * FROM benchmark_cases WHERE project_id=? AND case_key=?",
            (project_id, record["case_id"]),
        ).fetchone()
        assert row is not None
        return _benchmark_case_from_row(row, project)


def _benchmark_case_from_row(row: sqlite3.Row, project: str) -> dict[str, object]:
    return {
        "case_id": row["case_key"],
        "project": project,
        "prompt_hash": row["prompt_hash"],
        "prompt_path": row["prompt_path"],
        "starting_commit": row["starting_commit"],
        "task_class": row["task_class"],
        "pf2_enabled": bool(row["pf2_enabled"]),
        "acceptance_commands": json.loads(str(row["acceptance_json"])),
        "timeout_seconds": row["timeout_seconds"],
        "allowed_files": json.loads(str(row["allowed_files_json"])),
        "reasoning_effort": row["reasoning_effort"],
        "policy_version": row["policy_version"],
        "created_at": row["created_at"],
    }


def get_benchmark_case(db_path: Path, project: str, case_id: str) -> dict[str, object] | None:
    if not db_path.exists():
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT bc.* FROM benchmark_cases bc JOIN projects p ON p.project_id=bc.project_id
               WHERE p.name=? AND bc.case_key=?""",
            (project, case_id),
        ).fetchone()
    return _benchmark_case_from_row(row, project) if row is not None else None


def insert_benchmark_run(
    db_path: Path, project: str, case_id: str, record: dict[str, object]
) -> None:
    """Persist concise benchmark evidence; raw prompts/transcripts are intentionally absent."""
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT bc.benchmark_case_id FROM benchmark_cases bc
               JOIN projects p ON p.project_id=bc.project_id
               WHERE p.name=? AND bc.case_key=?""",
            (project, case_id),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown benchmark case: {case_id}")
        conn.execute(
            """INSERT OR IGNORE INTO benchmark_runs(
                run_key, benchmark_case_id, normalized_tier, configured_model, actual_model,
                reasoning_effort, status, duration_seconds, process_exit_code, event_count,
                input_tokens, cached_input_tokens, cache_write_input_tokens, output_tokens,
                reasoning_output_tokens, acceptance_json, changed_files_json, diff_stat,
                cleanup_status, retained_worktree_path, external_call_occurred, credits
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
            (
                record["run_id"],
                int(row["benchmark_case_id"]),
                record["tier"],
                record["configured_model"],
                record.get("actual_model"),
                record["reasoning_effort"],
                record["status"],
                record.get("duration_seconds"),
                record.get("process_exit_code"),
                record.get("event_count"),
                record.get("input_tokens"),
                record.get("cached_input_tokens"),
                record.get("cache_write_input_tokens"),
                record.get("output_tokens"),
                record.get("reasoning_output_tokens"),
                json.dumps(record.get("acceptance", []), sort_keys=True),
                json.dumps(record.get("changed_files", []), sort_keys=True),
                record.get("diff_stat"),
                record["cleanup_status"],
                record.get("retained_worktree_path"),
                int(bool(record.get("external_call_occurred", True))),
            ),
        )


def get_benchmark_run(
    db_path: Path, project: str, case_id: str, run_id: str
) -> dict[str, object] | None:
    """Return one retained benchmark run with append-only revalidation history."""
    if not db_path.exists():
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT br.* FROM benchmark_runs br
               JOIN benchmark_cases bc ON bc.benchmark_case_id=br.benchmark_case_id
               JOIN projects p ON p.project_id=bc.project_id
               WHERE p.name=? AND bc.case_key=? AND br.run_key=?""",
            (project, case_id, run_id),
        ).fetchone()
        if row is None:
            return None
        revalidations = conn.execute(
            """SELECT * FROM benchmark_revalidations WHERE benchmark_run_id=?
               ORDER BY benchmark_revalidation_id""",
            (int(row["benchmark_run_id"]),),
        ).fetchall()
    return _benchmark_run_from_row(row, revalidations)


def insert_benchmark_revalidation(
    db_path: Path, project: str, case_id: str, record: dict[str, object]
) -> None:
    """Append a local-only acceptance overlay without modifying model telemetry."""
    with connect(db_path) as conn:
        row = conn.execute(
            """SELECT br.benchmark_run_id FROM benchmark_runs br
               JOIN benchmark_cases bc ON bc.benchmark_case_id=br.benchmark_case_id
               JOIN projects p ON p.project_id=bc.project_id
               WHERE p.name=? AND bc.case_key=? AND br.run_key=?""",
            (project, case_id, record["run_id"]),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown benchmark run: {record['run_id']}")
        conn.execute(
            """INSERT INTO benchmark_revalidations(
                benchmark_run_id, revalidation_status, acceptance_json, changed_files_json,
                diff_stat, allowed_files_ok, reason, provenance_json, external_call_occurred
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                int(row["benchmark_run_id"]),
                record["revalidation_status"],
                json.dumps(record.get("acceptance", []), sort_keys=True),
                json.dumps(record.get("changed_files", []), sort_keys=True),
                record.get("diff_stat"),
                int(bool(record.get("allowed_files_ok"))),
                record["reason"],
                json.dumps(record.get("provenance", {}), sort_keys=True),
                int(bool(record.get("external_call_occurred", False))),
            ),
        )


def benchmark_results(db_path: Path, project: str, case_id: str) -> list[dict[str, object]]:
    if not db_path.exists():
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT br.* FROM benchmark_runs br
               JOIN benchmark_cases bc ON bc.benchmark_case_id=br.benchmark_case_id
               JOIN projects p ON p.project_id=bc.project_id WHERE p.name=? AND bc.case_key=?
               ORDER BY br.benchmark_run_id""",
            (project, case_id),
        ).fetchall()
        revalidations_by_run = {
            int(row["benchmark_run_id"]): conn.execute(
                """SELECT * FROM benchmark_revalidations WHERE benchmark_run_id=?
                   ORDER BY benchmark_revalidation_id""",
                (int(row["benchmark_run_id"]),),
            ).fetchall()
            for row in rows
        }
    return [
        _benchmark_run_from_row(row, revalidations_by_run[int(row["benchmark_run_id"])])
        for row in rows
    ]


def _benchmark_run_from_row(
    row: sqlite3.Row, revalidations: list[sqlite3.Row] | None = None
) -> dict[str, object]:
    event_count = int(row["event_count"] or 0)
    actual_model = row["actual_model"]
    model_run_evidence = event_count > 0 or actual_model is not None
    stored_status = str(row["status"])
    raw_effective_status = (
        "CLI_ERROR"
        if not model_run_evidence and stored_status in {"FAIL", "ERROR"}
        else stored_status
    )
    overlays = [
        {
            "revalidated_at": item["revalidated_at"],
            "revalidation_status": item["revalidation_status"],
            "acceptance": json.loads(str(item["acceptance_json"])),
            "changed_files": json.loads(str(item["changed_files_json"])),
            "diff_stat": item["diff_stat"],
            "allowed_files_ok": bool(item["allowed_files_ok"]),
            "reason": item["reason"],
            "provenance": json.loads(str(item["provenance_json"])),
            "external_call_occurred": bool(item["external_call_occurred"]),
        }
        for item in (revalidations or [])
    ]
    successful_revalidation = next(
        (item for item in reversed(overlays) if item["revalidation_status"] == "PASS"), None
    )
    effective_status = "PASS" if successful_revalidation is not None else raw_effective_status
    return {
        "run_id": row["run_key"],
        "tier": row["normalized_tier"],
        "configured_model": row["configured_model"],
        "actual_model": actual_model,
        "reasoning_effort": row["reasoning_effort"],
        "status": effective_status,
        "stored_status": stored_status,
        "effective_status": effective_status,
        "revalidated": successful_revalidation is not None,
        "revalidation": successful_revalidation,
        "revalidations": overlays,
        "duration_seconds": row["duration_seconds"],
        "process_exit_code": row["process_exit_code"],
        "event_count": event_count,
        "model_run_evidence": model_run_evidence,
        "input_tokens": row["input_tokens"],
        "cached_input_tokens": row["cached_input_tokens"],
        "cache_write_input_tokens": row["cache_write_input_tokens"],
        "output_tokens": row["output_tokens"],
        "reasoning_output_tokens": row["reasoning_output_tokens"],
        "credits": row["credits"],
        "acceptance": json.loads(str(row["acceptance_json"])),
        "changed_files": json.loads(str(row["changed_files_json"])),
        "changed_file_count": len(json.loads(str(row["changed_files_json"]))),
        "diff_stat": row["diff_stat"],
        "cleanup_status": row["cleanup_status"],
        "retained_worktree_path": row["retained_worktree_path"],
        "external_call_occurred": bool(row["external_call_occurred"]),
        "created_at": row["created_at"],
    }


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
                start_commit, end_commit, capture_started_at, capture_finished_at,
                changed_files_count, source_note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, external_stage_id) DO UPDATE SET
                objective=excluded.objective,
                status=excluded.status,
                start_commit=excluded.start_commit,
                end_commit=excluded.end_commit,
                capture_started_at=excluded.capture_started_at,
                capture_finished_at=excluded.capture_finished_at,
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
                record.capture_started_at,
                record.capture_finished_at,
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
            (
                stage_pk,
                record.execution.model,
                record.execution.reasoning,
                record.execution.retries,
            ),
        )
        assert cursor.lastrowid is not None
        run_id = cursor.lastrowid
        conn.execute(
            """
            INSERT INTO usage(
                run_id, input_tokens, cached_input_tokens, cache_write_input_tokens,
                output_tokens, reasoning_output_tokens, credits
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                record.usage.input_tokens,
                record.usage.cached_input_tokens,
                record.usage.cache_write_input_tokens,
                record.usage.output_tokens,
                record.usage.reasoning_output_tokens,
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


def import_run_telemetry(
    db_path: Path, project: str, stage_id: str, telemetry: RunTelemetry
) -> None:
    """Attach structured telemetry without changing stored Git or stage evidence."""
    with connect(db_path) as conn:
        stage = conn.execute(
            """
            SELECT s.stage_id FROM stages s JOIN projects p ON p.project_id=s.project_id
            WHERE p.name=? AND s.external_stage_id=?
            """,
            (project, stage_id),
        ).fetchone()
        if stage is None:
            raise KeyError(f"No stored stage found for: {stage_id}")
        conn.execute(
            """
            INSERT INTO telemetry_runs(
                stage_id, source_path, source, role, parent_thread_id, thread_id, session_id,
                status, event_count,
                started_at, ended_at, duration_seconds, input_tokens, cached_input_tokens,
                cache_write_input_tokens, output_tokens, reasoning_output_tokens, model_effort_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stage_id, source_path) DO UPDATE SET
                source=excluded.source, role=excluded.role,
                parent_thread_id=excluded.parent_thread_id,
                thread_id=excluded.thread_id, session_id=excluded.session_id,
                status=excluded.status, event_count=excluded.event_count,
                started_at=excluded.started_at, ended_at=excluded.ended_at,
                duration_seconds=excluded.duration_seconds, input_tokens=excluded.input_tokens,
                cached_input_tokens=excluded.cached_input_tokens,
                cache_write_input_tokens=excluded.cache_write_input_tokens,
                output_tokens=excluded.output_tokens,
                reasoning_output_tokens=excluded.reasoning_output_tokens,
                model_effort_json=excluded.model_effort_json
            """,
            (
                int(stage["stage_id"]),
                telemetry.source_path,
                telemetry.source,
                telemetry.role,
                telemetry.parent_thread_id,
                telemetry.thread_id,
                telemetry.session_id,
                telemetry.status,
                telemetry.event_count,
                telemetry.started_at,
                telemetry.ended_at,
                telemetry.duration_seconds,
                telemetry.usage.input_tokens,
                telemetry.usage.cached_input_tokens,
                telemetry.usage.cache_write_input_tokens,
                telemetry.usage.output_tokens,
                telemetry.usage.reasoning_output_tokens,
                json.dumps(telemetry.model_effort_transitions),
            ),
        )


def counts(db_path: Path) -> dict[str, int]:
    if not db_path.exists():
        return {"projects": 0, "stages": 0, "runs": 0, "procedures": 0}
    with connect(db_path) as conn:
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("projects", "stages", "runs", "procedures")
        }


def get_stage_summaries(
    db_path: Path, project: str, *, status: str | None = None, limit: int | None = None
) -> list[StageSummary]:
    """Return compact project-scoped stage history without interpreting missing values.

    Stages with a capture completion timestamp sort newest-first by that timestamp. Older
    records without one fall back to their insertion timestamp and finally SQLite stage ID.
    """
    if not db_path.exists():
        return []
    where = "WHERE p.name = ?"
    parameters: list[object] = [project]
    if status is not None:
        where += " AND s.status = ?"
        parameters.append(status)
    query = f"""
        SELECT
            s.stage_id AS stage_pk, s.external_stage_id, s.status, s.objective,
            s.start_commit, s.end_commit,
            s.capture_finished_at, r.model, r.reasoning,
            u.input_tokens, u.cached_input_tokens, u.output_tokens,
            EXISTS(
                SELECT 1 FROM telemetry_runs tr WHERE tr.stage_id = s.stage_id
            ) AS measured_telemetry
        FROM stages s
        JOIN projects p ON p.project_id = s.project_id
        LEFT JOIN runs r ON r.run_id = (
            SELECT r2.run_id FROM runs r2 WHERE r2.stage_id = s.stage_id
            ORDER BY r2.run_id DESC LIMIT 1
        )
        LEFT JOIN usage u ON u.run_id = r.run_id
        {where}
        ORDER BY
            CASE WHEN s.capture_finished_at IS NULL THEN 1 ELSE 0 END,
            s.capture_finished_at DESC,
            s.created_at DESC,
            s.stage_id DESC
    """
    if limit is not None:
        query += " LIMIT ?"
        parameters.append(limit)
    with connect(db_path) as conn:
        rows = conn.execute(query, parameters).fetchall()
        telemetry_by_stage: dict[int, list[RunTelemetry]] = {}
        if rows:
            placeholders = ", ".join("?" for _ in rows)
            telemetry_rows = conn.execute(
                f"SELECT * FROM telemetry_runs WHERE stage_id IN ({placeholders}) "
                "ORDER BY telemetry_id",
                [int(row["stage_pk"]) for row in rows],
            ).fetchall()
            for telemetry_row in telemetry_rows:
                telemetry_by_stage.setdefault(int(telemetry_row["stage_id"]), []).append(
                    _run_telemetry_from_row(telemetry_row)
                )
    resolved_telemetry = {
        stage_pk: telemetry_summary(telemetry_runs)
        for stage_pk, telemetry_runs in telemetry_by_stage.items()
    }
    return [
        StageSummary(
            stage_id=str(row["external_stage_id"]),
            status=str(row["status"]),
            objective=str(row["objective"]),
            start_commit=row["start_commit"],
            end_commit=row["end_commit"],
            model=row["model"]
            if row["model"] is not None
            else resolved_telemetry.get(int(row["stage_pk"]), (None,) * 6)[0],
            reasoning=row["reasoning"]
            if row["reasoning"] is not None
            else resolved_telemetry.get(int(row["stage_pk"]), (None,) * 6)[1],
            input_tokens=row["input_tokens"]
            if row["input_tokens"] is not None
            else resolved_telemetry.get(int(row["stage_pk"]), (None,) * 6)[2],
            cached_input_tokens=row["cached_input_tokens"]
            if row["cached_input_tokens"] is not None
            else resolved_telemetry.get(int(row["stage_pk"]), (None,) * 6)[3],
            output_tokens=row["output_tokens"]
            if row["output_tokens"] is not None
            else resolved_telemetry.get(int(row["stage_pk"]), (None,) * 6)[4],
            measured_telemetry=bool(row["measured_telemetry"]),
            capture_finished_at=row["capture_finished_at"],
        )
        for row in rows
    ]


def _run_telemetry_from_row(row: sqlite3.Row) -> RunTelemetry:
    """Reconstruct one persisted telemetry record without reading transcript content."""
    return RunTelemetry(
        source_path=str(row["source_path"]),
        source=row["source"],
        role=row["role"],
        parent_thread_id=row["parent_thread_id"],
        thread_id=row["thread_id"],
        session_id=row["session_id"],
        status=cast(RunStatus, str(row["status"])),
        event_count=int(row["event_count"]),
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        duration_seconds=row["duration_seconds"],
        model_effort_transitions=[
            tuple(item) for item in json.loads(str(row["model_effort_json"]))
        ],
        usage=UsageRecord(
            input_tokens=row["input_tokens"],
            cached_input_tokens=row["cached_input_tokens"],
            cache_write_input_tokens=row["cache_write_input_tokens"],
            output_tokens=row["output_tokens"],
            reasoning_output_tokens=row["reasoning_output_tokens"],
        ),
    )


def telemetry_summary(
    telemetry_runs: list[RunTelemetry],
) -> tuple[str | None, str | None, int | None, int | None, int | None, int | None]:
    """Resolve only unambiguous telemetry values using persisted per-run accounting.

    Each telemetry record has already applied its source-specific deduplication before
    persistence. Token fields therefore sum the distinct stored runs exactly once, but
    remain unknown if any run lacks that field. Model and reasoning are exposed only
    when every run reports one unambiguous value for that dimension.
    """
    if not telemetry_runs:
        return None, None, None, None, None, None

    def agreed_transition_value(index: int) -> str | None:
        values: list[str] = []
        for run in telemetry_runs:
            run_values = {
                value
                for transition in run.model_effort_transitions
                for value in [transition[index]]
                if isinstance(value, str)
            }
            if len(run_values) != 1:
                return None
            values.extend(run_values)
        return values[0] if len(set(values)) == 1 else None

    def total(field: str) -> int | None:
        values = [cast(int | None, getattr(run.usage, field)) for run in telemetry_runs]
        if any(value is None for value in values):
            return None
        return sum(value for value in values if value is not None)

    return (
        agreed_transition_value(0),
        agreed_transition_value(1),
        total("input_tokens"),
        total("cached_input_tokens"),
        total("output_tokens"),
        total("reasoning_output_tokens"),
    )


def get_stage_detail(db_path: Path, external_stage_id: str, project: str) -> StageDetail | None:
    """Load one stage and resolve only missing fields through existing telemetry semantics."""
    record = get_stage_baseline(db_path, external_stage_id, project)
    if record is None:
        return None
    (
        telemetry_model,
        telemetry_reasoning,
        telemetry_input,
        telemetry_cached_input,
        telemetry_output,
        telemetry_reasoning_output,
    ) = telemetry_summary(record.telemetry_runs)
    return StageDetail(
        record=record,
        model=record.execution.model if record.execution.model is not None else telemetry_model,
        reasoning=(
            record.execution.reasoning
            if record.execution.reasoning is not None
            else telemetry_reasoning
        ),
        input_tokens=(
            record.usage.input_tokens if record.usage.input_tokens is not None else telemetry_input
        ),
        cached_input_tokens=(
            record.usage.cached_input_tokens
            if record.usage.cached_input_tokens is not None
            else telemetry_cached_input
        ),
        output_tokens=(
            record.usage.output_tokens
            if record.usage.output_tokens is not None
            else telemetry_output
        ),
        reasoning_output_tokens=(
            record.usage.reasoning_output_tokens
            if record.usage.reasoning_output_tokens is not None
            else telemetry_reasoning_output
        ),
        measured_telemetry=bool(record.telemetry_runs),
    )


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
            usage = conn.execute(
                "SELECT * FROM usage WHERE run_id=?", (int(run["run_id"]),)
            ).fetchone()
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

        telemetry_table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telemetry_runs'"
        ).fetchone()
        telemetry_rows = []
        if telemetry_table_exists is not None:
            telemetry_rows = conn.execute(
                "SELECT * FROM telemetry_runs WHERE stage_id=? ORDER BY telemetry_id", (stage_pk,)
            ).fetchall()
        telemetry_runs = [
            RunTelemetry(
                source_path=str(row["source_path"]),
                source=row["source"],
                role=row["role"],
                parent_thread_id=row["parent_thread_id"],
                thread_id=row["thread_id"],
                session_id=row["session_id"],
                status=cast(RunStatus, str(row["status"])),
                event_count=int(row["event_count"]),
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                duration_seconds=row["duration_seconds"],
                model_effort_transitions=[
                    tuple(item) for item in json.loads(str(row["model_effort_json"]))
                ],
                usage=UsageRecord(
                    input_tokens=row["input_tokens"],
                    cached_input_tokens=row["cached_input_tokens"],
                    cache_write_input_tokens=row["cache_write_input_tokens"],
                    output_tokens=row["output_tokens"],
                    reasoning_output_tokens=row["reasoning_output_tokens"],
                ),
            )
            for row in telemetry_rows
        ]

        return StageBaseline(
            project=str(stage["project_name"]),
            stage_id=str(stage["external_stage_id"]),
            objective=str(stage["objective"]),
            status=cast(StageStatus, str(stage["status"])),
            start_commit=stage["start_commit"],
            end_commit=stage["end_commit"],
            capture_started_at=stage["capture_started_at"],
            capture_finished_at=stage["capture_finished_at"],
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
                cache_write_input_tokens=(
                    usage["cache_write_input_tokens"] if usage is not None else None
                ),
                output_tokens=usage["output_tokens"] if usage is not None else None,
                reasoning_output_tokens=(
                    usage["reasoning_output_tokens"] if usage is not None else None
                ),
                credits=usage["credits"] if usage is not None else None,
            ),
            telemetry_runs=telemetry_runs,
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
