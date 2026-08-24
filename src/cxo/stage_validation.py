"""Read-only consistency checks for one stored CXO stage."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import cast

from cxo.database import telemetry_summary
from cxo.models import RunStatus, RunTelemetry, UsageRecord

_SHA = re.compile(r"^[0-9a-fA-F]{7,64}$")
_STAGE_STATUSES = {"PASS", "FAIL", "PARTIAL", "UNKNOWN"}
_RUN_STATUSES = {"SUCCESS", "FAIL", "UNKNOWN"}
_TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _read_only_connection(db_path: Path) -> sqlite3.Connection:
    """Open SQLite without migrations or any write capability."""
    connection = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _check(name: str, status: str, detail: str, mandatory: bool) -> dict[str, object]:
    return {"name": name, "status": status, "detail": detail, "mandatory": mandatory}


def _is_nonnegative_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_telemetry(rows: list[sqlite3.Row]) -> tuple[list[RunTelemetry], str | None]:
    parsed: list[RunTelemetry] = []
    for row in rows:
        if row["status"] not in _RUN_STATUSES:
            return [], f"unsupported telemetry status {row['status']!r}"
        if not _is_nonnegative_integer(row["event_count"]):
            return [], "telemetry event_count must be a non-negative integer"
        values = {field: row[field] for field in _TOKEN_FIELDS}
        if any(
            value is not None and not _is_nonnegative_integer(value) for value in values.values()
        ):
            return [], "telemetry token values must be non-negative integers or unknown"
        try:
            transitions = json.loads(str(row["model_effort_json"]))
        except json.JSONDecodeError:
            return [], "telemetry model/effort metadata is not valid JSON"
        if not isinstance(transitions, list) or any(
            not isinstance(item, (list, tuple)) or len(item) != 2 for item in transitions
        ):
            return [], "telemetry model/effort metadata must be a list of pairs"
        parsed.append(
            RunTelemetry(
                source_path=str(row["source_path"]),
                source=cast(str | None, row["source"]),
                status=cast(RunStatus, row["status"]),
                event_count=cast(int, row["event_count"]),
                model_effort_transitions=[tuple(item) for item in transitions],
                usage=UsageRecord(**values),
            )
        )
    return parsed, None


def validate_stage(db_path: Path, external_stage_id: str, project: str) -> dict[str, object] | None:
    """Acquire and validate one project-scoped stage without changing SQLite state.

    Mandatory checks cover stored status, commit shape, changed-file determinism, and
    telemetry structure. Evidence that is simply absent is advisory and remains unknown.
    """
    if not db_path.exists():
        return None
    try:
        with _read_only_connection(db_path) as conn:
            stage = conn.execute(
                """SELECT s.*, p.name AS project_name FROM stages s
                JOIN projects p ON p.project_id=s.project_id
                WHERE p.name=? AND s.external_stage_id=?""",
                (project, external_stage_id),
            ).fetchone()
            if stage is None:
                return None
            stage_pk = int(stage["stage_id"])
            run = conn.execute(
                "SELECT * FROM runs WHERE stage_id=? ORDER BY run_id DESC LIMIT 1", (stage_pk,)
            ).fetchone()
            usage = (
                conn.execute("SELECT * FROM usage WHERE run_id=?", (int(run["run_id"]),)).fetchone()
                if run is not None
                else None
            )
            verification = conn.execute(
                "SELECT * FROM verification WHERE stage_id=?", (stage_pk,)
            ).fetchone()
            files = [
                str(row["path"])
                for row in conn.execute(
                    "SELECT path FROM stage_files WHERE stage_id=? ORDER BY stage_file_id",
                    (stage_pk,),
                )
            ]
            telemetry_rows = conn.execute(
                "SELECT * FROM telemetry_runs WHERE stage_id=? ORDER BY telemetry_id", (stage_pk,)
            ).fetchall()
    except sqlite3.Error:
        return None

    checks: list[dict[str, object]] = []
    status = stage["status"]
    status_ok = status in _STAGE_STATUSES
    checks.append(
        _check(
            "stored status",
            "PASS" if status_ok else "FAIL",
            f"{status!r} is supported" if status_ok else f"unsupported status {status!r}",
            True,
        )
    )
    for label, value in (
        ("start commit", stage["start_commit"]),
        ("end commit", stage["end_commit"]),
    ):
        ok = value is None or (isinstance(value, str) and _SHA.fullmatch(value) is not None)
        checks.append(
            _check(
                label, "PASS" if ok else "FAIL", "unknown" if value is None else str(value), True
            )
        )

    unique_files = list(dict.fromkeys(files))
    count = stage["changed_files_count"]
    file_ok = files == unique_files and all(item.strip() for item in files)
    if count is not None and (not _is_nonnegative_integer(count) or count != len(unique_files)):
        file_ok = False
    checks.append(
        _check(
            "changed files",
            "PASS" if file_ok else "FAIL",
            f"{len(unique_files)} deterministic entries"
            if file_ok
            else "entries must be non-empty, deduplicated, and match the stored count when known",
            True,
        )
    )

    tests = verification["tests"] if verification is not None else None
    gates: list[object] = []
    if verification is not None:
        try:
            parsed_gates = json.loads(str(verification["quality_gates_json"]))
            gates = parsed_gates if isinstance(parsed_gates, list) else []
        except json.JSONDecodeError:
            gates = []
    verification_known = (isinstance(tests, str) and bool(tests.strip())) or bool(gates)
    checks.append(
        _check(
            "verification evidence",
            "PASS" if verification_known else "WARN",
            "tests or quality gates recorded"
            if verification_known
            else "unknown; no conclusive tests or gates stored",
            False,
        )
    )

    explicit_execution = {
        "model": run["model"] if run is not None else None,
        "reasoning": run["reasoning"] if run is not None else None,
        "retries": run["retries"] if run is not None else None,
    }
    explicit_usage = {
        field: usage[field] if usage is not None else None for field in (*_TOKEN_FIELDS, "credits")
    }
    values_ok = (
        (
            explicit_execution["retries"] is None
            or _is_nonnegative_integer(explicit_execution["retries"])
        )
        and all(
            value is None or _is_nonnegative_integer(value)
            for field, value in explicit_usage.items()
            if field != "credits"
        )
        and (
            explicit_usage["credits"] is None or isinstance(explicit_usage["credits"], (int, float))
        )
    )
    checks.append(
        _check(
            "execution and stored tokens",
            "PASS" if values_ok else "FAIL",
            "known values are valid; null values remain unknown"
            if values_ok
            else "retries/tokens must be non-negative or unknown",
            True,
        )
    )

    telemetry_values: tuple[str | None, str | None, int | None, int | None, int | None, int | None]
    telemetry, telemetry_error = _parse_telemetry(telemetry_rows)
    if telemetry_error is not None:
        checks.append(_check("imported telemetry", "FAIL", telemetry_error, True))
        telemetry_values = (None, None, None, None, None, None)
    elif not telemetry:
        checks.append(
            _check(
                "imported telemetry",
                "PASS",
                "no telemetry records available; no telemetry fallback was applied",
                False,
            )
        )
        telemetry_values = (None, None, None, None, None, None)
    else:
        telemetry_values = telemetry_summary(telemetry)
        checks.append(
            _check(
                "imported telemetry",
                "PASS",
                f"{len(telemetry)} record(s); persisted per-run aggregation used "
                "without snapshot summing",
                True,
            )
        )
    resolved_execution = {
        "model": explicit_execution["model"]
        if explicit_execution["model"] is not None
        else telemetry_values[0],
        "reasoning": explicit_execution["reasoning"]
        if explicit_execution["reasoning"] is not None
        else telemetry_values[1],
        "retries": explicit_execution["retries"],
    }
    resolved_usage = {
        "input_tokens": explicit_usage["input_tokens"]
        if explicit_usage["input_tokens"] is not None
        else telemetry_values[2],
        "cached_input_tokens": explicit_usage["cached_input_tokens"]
        if explicit_usage["cached_input_tokens"] is not None
        else telemetry_values[3],
        "output_tokens": explicit_usage["output_tokens"]
        if explicit_usage["output_tokens"] is not None
        else telemetry_values[4],
        "reasoning_output_tokens": explicit_usage["reasoning_output_tokens"]
        if explicit_usage["reasoning_output_tokens"] is not None
        else telemetry_values[5],
        "credits": explicit_usage["credits"],
    }
    # ``reasoning_output_tokens`` is a valid, separately captured detail but is not
    # needed for a complete authoritative stage-level accounting record. Credits also
    # remain independently unknown rather than becoming an inferred usage warning.
    advisory_fields = (
        "model",
        "reasoning",
        "retries",
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
    )
    resolved_values = {**resolved_execution, **resolved_usage}
    unknown_optional = [name for name in advisory_fields if resolved_values[name] is None]
    checks.append(
        _check(
            "unknown optional values",
            "WARN" if unknown_optional else "PASS",
            "unknown: " + ", ".join(unknown_optional)
            if unknown_optional
            else "execution and usage evidence complete",
            False,
        )
    )
    checks.append(
        _check(
            "credits",
            "PASS",
            "explicitly stored"
            if explicit_usage["credits"] is not None
            else "unknown; not inferred from tokens or telemetry",
            False,
        )
    )
    statuses = [str(check["status"]) for check in checks]
    overall = "FAIL" if "FAIL" in statuses else "WARN" if "WARN" in statuses else "PASS"
    return {
        "stage_id": external_stage_id,
        "project": project,
        "result": overall,
        "checks": checks,
        "stage": {
            "stage_id": external_stage_id,
            "status": status,
            "start_commit": stage["start_commit"],
            "end_commit": stage["end_commit"],
            "changed_files": unique_files,
            "changed_files_count": count,
            "verification": {"tests": tests, "quality_gates": gates},
            "execution": resolved_execution,
            "usage": resolved_usage,
            "measured_telemetry": bool(telemetry_rows),
            "imported_telemetry_count": len(telemetry_rows),
        },
    }
