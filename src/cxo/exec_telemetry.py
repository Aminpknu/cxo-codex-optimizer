"""Conservative parser for the local ``codex exec --json`` JSONL event stream."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from cxo.models import RunStatus, RunTelemetry, UsageRecord


class TelemetryParseError(ValueError):
    """A JSONL line could not be safely interpreted as JSON."""


def _string(event: dict[str, object], *keys: str) -> str | None:
    for key in keys:
        value = event.get(key)
        if isinstance(value, str):
            return value
    return None


def _timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def parse_exec_jsonl(path: Path) -> RunTelemetry:
    """Parse a JSONL artifact without retaining prompts, output, or reasoning text.

    Completed-turn usage is summed once per turn ID; events without a turn ID are
    deduplicated by their canonical JSON representation. Missing token values stay null.
    """
    event_count = 0
    thread_id: str | None = None
    session_id: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    saw_completed = False
    saw_failed = False
    token_totals: dict[str, int] = {}
    completed_keys: set[str] = set()

    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TelemetryParseError(f"Malformed telemetry JSONL at line {line_number}.") from exc
        if not isinstance(event, dict):
            raise TelemetryParseError(f"Telemetry JSONL line {line_number} is not an object.")
        event_count += 1
        event_type = event.get("type")
        if not isinstance(event_type, str):
            continue
        timestamp = _string(event, "timestamp", "created_at", "createdAt")
        if event_type in {"thread.started", "turn.started"} and started_at is None:
            if _timestamp(timestamp) is not None:
                started_at = timestamp
        if event_type == "thread.started":
            thread_id = thread_id or _string(event, "thread_id", "threadId", "id")
            session_id = session_id or _string(event, "session_id", "sessionId")
        if event_type in {"turn.completed", "turn.failed", "error"}:
            if _timestamp(timestamp) is not None:
                ended_at = timestamp
        if event_type in {"turn.failed", "error"}:
            saw_failed = True
        if event_type != "turn.completed":
            continue
        saw_completed = True
        turn = event.get("turn")
        turn_id = _string(turn, "id") if isinstance(turn, dict) else None
        key = turn_id or json.dumps(event, sort_keys=True, separators=(",", ":"))
        if key in completed_keys:
            continue
        completed_keys.add(key)
        usage = event.get("usage")
        if not isinstance(usage, dict) and isinstance(turn, dict):
            usage = turn.get("usage")
        if not isinstance(usage, dict):
            continue
        for field in (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ):
            value = usage.get(field)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                token_totals[field] = token_totals.get(field, 0) + value

    start = _timestamp(started_at)
    end = _timestamp(ended_at)
    duration = None
    if start is not None and end is not None and end >= start:
        duration = (end - start).total_seconds()
    status: RunStatus = "FAIL" if saw_failed else "SUCCESS" if saw_completed else "UNKNOWN"
    return RunTelemetry(
        source_path=str(path.resolve()),
        thread_id=thread_id,
        session_id=session_id,
        status=status,
        event_count=event_count,
        started_at=started_at,
        ended_at=ended_at,
        duration_seconds=duration,
        usage=UsageRecord(**token_totals),
    )
