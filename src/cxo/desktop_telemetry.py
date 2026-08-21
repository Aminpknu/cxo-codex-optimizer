"""Deterministic, read-only Desktop rollout metadata selection and parsing."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from cxo.models import RunTelemetry, UsageRecord


@dataclass(frozen=True)
class DesktopThread:
    """Only persisted thread metadata; no messages or transcript fields."""

    thread_id: str
    rollout_path: Path
    parent_thread_id: str | None = None
    source: str | None = None
    cwd: str | None = None
    thread_source: str | None = None
    created_at: str | int | float | None = None
    updated_at: str | int | float | None = None


@dataclass(frozen=True)
class RolloutSessionMeta:
    """Safe, non-transcript fields found in a rollout's ``session_meta`` record."""

    thread_source: str | None = None
    parent_thread_id: str | None = None


def _time(value: object) -> datetime | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def desktop_threads(items: Iterable[object], expected_cwd: str | None = None) -> list[DesktopThread]:
    """Convert App Server metadata while ignoring malformed or incomplete items."""
    result: list[DesktopThread] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        thread_id, rollout = item.get("id"), item.get("path")
        if not isinstance(thread_id, str) or not isinstance(rollout, str):
            continue
        parent = item.get("parentThreadId")
        source = item.get("source")
        cwd = item.get("cwd")
        if isinstance(cwd, str) and expected_cwd is not None:
            if Path(cwd).resolve() != Path(expected_cwd).resolve():
                continue
        thread_source = item.get("threadSource") or item.get("thread_source")
        created = item.get("createdAt") or item.get("created_at")
        updated = item.get("updatedAt") or item.get("updated_at")
        result.append(
            DesktopThread(
                thread_id=thread_id,
                rollout_path=Path(rollout),
                parent_thread_id=parent if isinstance(parent, str) and parent.strip() else None,
                source=source if isinstance(source, str) else None,
                cwd=cwd if isinstance(cwd, str) else None,
                thread_source=thread_source if isinstance(thread_source, str) else None,
                created_at=created if isinstance(created, str | int | float) else None,
                updated_at=updated if isinstance(updated, str | int | float) else None,
            )
        )
    return result


def overlaps_window(thread: DesktopThread, start: str, end: str) -> bool:
    """Return whether persisted thread metadata overlaps the capture window."""
    lower, upper = _time(start), _time(end)
    created, updated = _time(thread.created_at), _time(thread.updated_at)
    return (
        lower is not None
        and upper is not None
        and created is not None
        and updated is not None
        and created <= upper
        and updated >= lower
    )


def rollout_thread_source(path: Path) -> str | None:
    """Read only rollout session metadata; never inspect messages or transcript content."""
    return rollout_session_meta(path).thread_source


def rollout_session_meta(path: Path) -> RolloutSessionMeta:
    """Read persisted snake_case session metadata without retaining transcript content."""
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("type") != "session_meta":
            continue
        payload = record.get("payload")
        metadata = payload if isinstance(payload, dict) else record
        source = metadata.get("thread_source") or metadata.get("threadSource")
        parent = metadata.get("parent_thread_id") or metadata.get("parentThreadId")
        return RolloutSessionMeta(
            thread_source=source if isinstance(source, str) else None,
            parent_thread_id=parent if isinstance(parent, str) and parent.strip() else None,
        )
    return RolloutSessionMeta()


def enrich_threads_from_rollouts(threads: Iterable[DesktopThread]) -> list[DesktopThread]:
    """Fill only missing classification/ancestry from each persisted session metadata record."""
    enriched: list[DesktopThread] = []
    for thread in threads:
        metadata = rollout_session_meta(thread.rollout_path)
        enriched.append(
            replace(
                thread,
                parent_thread_id=thread.parent_thread_id or metadata.parent_thread_id,
                thread_source=thread.thread_source or metadata.thread_source,
            )
        )
    return enriched


def root_candidate_reason(
    thread: DesktopThread, start: str, end: str, rollout_source: str | None
) -> str | None:
    """Return a metadata-only reason to exclude a possible Desktop root."""
    if thread.parent_thread_id is not None:
        return "has parent thread"
    if thread.thread_source is not None and thread.thread_source.casefold() in {
        "subagent",
        "sub_agent",
    }:
        return "threadSource is subagent"
    if not overlaps_window(thread, start, end):
        return "outside stage window"
    if rollout_source is not None and rollout_source.casefold() != "user":
        return "rollout thread_source is not user"
    if thread.thread_source is None:
        if thread.source is None or thread.source.casefold() not in {"vscode", "desktop"}:
            return "unset threadSource without accepted client source"
        if rollout_source is None or rollout_source.casefold() != "user":
            return "unset threadSource without rollout user confirmation"
    return None


def select_root_thread(
    threads: Iterable[DesktopThread],
    start: str,
    end: str,
    explicit_id: str | None = None,
    eligible_thread_ids: set[str] | None = None,
) -> DesktopThread:
    """Select exactly one root with metadata overlap; never guess ambiguous ancestry."""
    lower, upper = _time(start), _time(end)
    if lower is None or upper is None:
        raise ValueError("Stage has no complete trustworthy capture window.")
    roots = [thread for thread in threads if thread.parent_thread_id is None]
    if explicit_id is not None:
        roots = [thread for thread in roots if thread.thread_id == explicit_id]
    else:
        roots = [thread for thread in roots if overlaps_window(thread, start, end)]
        if eligible_thread_ids is not None:
            roots = [thread for thread in roots if thread.thread_id in eligible_thread_ids]
    if not roots:
        raise ValueError("No matching Desktop root thread found for this stage.")
    if len(roots) != 1:
        raise ValueError("Multiple Desktop root threads are plausible; pass --thread-id.")
    return roots[0]


def descendant_exclusion_reason(
    root: DesktopThread,
    thread: DesktopThread,
    threads: Iterable[DesktopThread],
    start: str,
    end: str,
) -> str | None:
    """Return metadata-only exclusion reason, or None for a related overlapping descendant."""
    if thread.thread_id == root.thread_id:
        return "root thread"
    related = {candidate.thread_id for candidate in descendant_threads(root, threads)}
    if thread.thread_id not in related:
        return "wrong parent/root"
    if not overlaps_window(thread, start, end):
        return "outside stage window"
    return None


def is_subagent_candidate(thread: DesktopThread) -> bool:
    """Classify actual subagent candidates without using CWD or root heuristics."""
    if thread.parent_thread_id is not None:
        return True
    return thread.thread_source is not None and thread.thread_source.casefold() in {
        "subagent",
        "sub_agent",
    }


def descendant_candidate_reason(
    root: DesktopThread,
    thread: DesktopThread,
    threads: Iterable[DesktopThread],
    start: str,
    end: str,
) -> str | None:
    """Explain one actual subagent candidate, never classifying user roots as descendants."""
    if not is_subagent_candidate(thread):
        return None
    if thread.parent_thread_id is None:
        return "ancestry unavailable"
    return descendant_exclusion_reason(root, thread, threads, start, end)


def descendant_threads(
    root: DesktopThread, threads: Iterable[DesktopThread]
) -> list[DesktopThread]:
    """Walk explicit parent links once; disconnected/ambiguous metadata is excluded."""
    by_parent: dict[str, list[DesktopThread]] = {}
    for thread in threads:
        if thread.parent_thread_id is not None:
            by_parent.setdefault(thread.parent_thread_id, []).append(thread)
    selected: list[DesktopThread] = []
    seen = {root.thread_id}
    pending = [root.thread_id]
    while pending:
        for child in by_parent.get(pending.pop(), []):
            if child.thread_id not in seen:
                seen.add(child.thread_id)
                selected.append(child)
                pending.append(child.thread_id)
    return selected


def parse_desktop_rollout(
    path: Path,
    start: str,
    end: str,
    thread_id: str,
    *,
    role: str = "root",
    parent_thread_id: str | None = None,
) -> RunTelemetry:
    """Parse metadata only, summing distinct in-window ``last_token_usage`` events.

    Cumulative ``total_token_usage`` is deliberately ignored. No message, prompt,
    reasoning, or tool payload is retained.
    """
    lower, upper = _time(start), _time(end)
    if lower is None or upper is None:
        raise ValueError("Stage has no complete trustworthy capture window.")
    totals: dict[str, int] = {}
    seen: set[str] = set()
    contexts: list[tuple[datetime, int, tuple[str | None, str | None]]] = []
    events = 0
    for order, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("type") == "turn_context":
            when = _time(record.get("timestamp"))
            if when is None or when > upper:
                continue
            payload = record.get("payload")
            metadata = payload if isinstance(payload, dict) else record
            model = metadata.get("model")
            effort = (
                metadata.get("reasoning_effort")
                or metadata.get("reasoningEffort")
                or metadata.get("effort")
            )
            transition = (
                model if isinstance(model, str) else None,
                effort if isinstance(effort, str) else None,
            )
            if transition != (None, None):
                contexts.append((when, order, transition))
            continue
        when = _time(record.get("timestamp"))
        if when is None or not lower <= when <= upper:
            continue
        if record.get("type") != "event_msg":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        info = payload.get("info")
        usage = info.get("last_token_usage") if isinstance(info, dict) else None
        if not isinstance(usage, dict):
            continue
        key = json.dumps(
            {"thread": thread_id, "at": record.get("timestamp"), "usage": usage}, sort_keys=True
        )
        if key in seen:
            continue
        seen.add(key)
        events += 1
        for field in (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ):
            value = usage.get(field)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                totals[field] = totals.get(field, 0) + value
    contexts.sort(key=lambda item: (item[0], item[1]))
    starting = [item for item in contexts if item[0] <= lower]
    transitions: list[tuple[str | None, str | None]] = []
    if starting:
        transitions.append(starting[-1][2])
    for when, _, transition in contexts:
        if when > lower and (not transitions or transitions[-1] != transition):
            transitions.append(transition)
    return RunTelemetry(
        source_path=str(path),
        source="Desktop/vscode",
        role=role,
        parent_thread_id=parent_thread_id,
        thread_id=thread_id,
        status="SUCCESS",
        event_count=events,
        started_at=start,
        ended_at=end,
        model_effort_transitions=transitions,
        usage=UsageRecord(**totals),
    )
