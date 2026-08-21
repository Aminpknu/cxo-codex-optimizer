from __future__ import annotations

import json
from datetime import datetime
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
from cxo.desktop_telemetry import (
    DesktopThread,
    descendant_candidate_reason,
    descendant_threads,
    enrich_threads_from_rollouts,
    parse_desktop_rollout,
    root_candidate_reason,
    select_root_thread,
)
from cxo.models import StageBaseline

START = "2026-08-19T10:00:00+00:00"
END = "2026-08-19T10:10:00+00:00"
runner = CliRunner()


def _write(path: Path, records: list[dict[str, object]]) -> Path:
    path.write_text("\n".join(json.dumps(record) for record in records), encoding="utf-8")
    return path


def _token(at: str, usage: dict[str, int]) -> dict[str, object]:
    return {
        "type": "event_msg",
        "timestamp": at,
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": usage, "total_token_usage": {"input_tokens": 999999}},
        },
    }


def _session_meta(source: str) -> dict[str, object]:
    return {"type": "session_meta", "payload": {"thread_source": source}}


def test_rollout_uses_windowed_last_usage_only_deduplicates_and_preserves_cache_write(
    tmp_path: Path,
) -> None:
    event = _token(
        "2026-08-19T10:02:00+00:00",
        {
            "input_tokens": 3,
            "cached_input_tokens": 2,
            "cache_write_input_tokens": 4,
            "output_tokens": 5,
        },
    )
    telemetry = parse_desktop_rollout(
        _write(
            tmp_path / "root.jsonl",
            [
                _token("2026-08-19T09:59:00+00:00", {"input_tokens": 100}),
                event,
                event,
                _token("2026-08-19T10:11:00+00:00", {"input_tokens": 100}),
            ],
        ),
        START,
        END,
        "root",
    )
    assert telemetry.event_count == 1
    assert telemetry.usage.input_tokens == 3
    assert telemetry.usage.cache_write_input_tokens == 4
    assert telemetry.usage.output_tokens == 5


def test_models_and_missing_effort_are_preserved_as_transitions(tmp_path: Path) -> None:
    telemetry = parse_desktop_rollout(
        _write(
            tmp_path / "root.jsonl",
            [
                {
                    "type": "turn_context",
                    "timestamp": "2026-08-19T10:01:00+00:00",
                    "model": "gpt-a",
                    "reasoning_effort": "high",
                },
                {
                    "type": "turn_context",
                    "timestamp": "2026-08-19T10:02:00+00:00",
                    "model": "gpt-b",
                },
            ],
        ),
        START,
        END,
        "root",
    )
    assert telemetry.model_effort_transitions == [("gpt-a", "high"), ("gpt-b", None)]


def test_effective_context_established_before_stage_and_changed_inside(tmp_path: Path) -> None:
    telemetry = parse_desktop_rollout(
        _write(
            tmp_path / "root.jsonl",
            [
                {
                    "type": "turn_context",
                    "timestamp": "2026-08-19T09:59:00+00:00",
                    "payload": {"model": "gpt-5.6-terra", "effort": "medium"},
                },
                {
                    "type": "turn_context",
                    "timestamp": "2026-08-19T10:05:00+00:00",
                    "payload": {"model": "gpt-5.6-terra"},
                },
            ],
        ),
        START,
        END,
        "root",
    )
    assert telemetry.model_effort_transitions == [
        ("gpt-5.6-terra", "medium"),
        ("gpt-5.6-terra", None),
    ]


def test_root_selection_and_explicit_override_are_safe(tmp_path: Path) -> None:
    threads = [
        DesktopThread(
            "one",
            tmp_path / "one",
            created_at="2026-08-19T09:00:00+00:00",
            updated_at="2026-08-19T10:01:00+00:00",
        ),
        DesktopThread(
            "two",
            tmp_path / "two",
            created_at="2026-08-19T09:00:00+00:00",
            updated_at="2026-08-19T10:02:00+00:00",
        ),
    ]
    with pytest.raises(ValueError, match="Multiple"):
        select_root_thread(threads, START, END)
    assert select_root_thread(threads, START, END, "two").thread_id == "two"
    with pytest.raises(ValueError, match="No matching"):
        select_root_thread([], START, END)


def test_root_selection_accepts_long_lived_thread_active_in_stage(tmp_path: Path) -> None:
    root = DesktopThread(
        "long-lived",
        tmp_path / "root",
        created_at="2026-08-19T08:00:00+00:00",
        updated_at="2026-08-19T10:05:00+00:00",
    )

    assert select_root_thread([root], START, END).thread_id == "long-lived"


def test_explicit_subagent_is_not_a_root_candidate(tmp_path: Path) -> None:
    subagent = DesktopThread(
        "subagent",
        tmp_path / "subagent",
        thread_source="subagent",
        created_at="2026-08-19T10:01:00+00:00",
        updated_at="2026-08-19T10:02:00+00:00",
    )

    assert root_candidate_reason(subagent, START, END, "user") == "threadSource is subagent"


def test_descendants_follow_only_explicit_root_relationship_once(tmp_path: Path) -> None:
    root = DesktopThread("root", tmp_path / "root")
    children = [
        DesktopThread("a", tmp_path / "a", "root"),
        DesktopThread("b", tmp_path / "b", "a"),
        DesktopThread("other", tmp_path / "other", "unrelated"),
    ]
    assert [thread.thread_id for thread in descendant_threads(root, children)] == ["a", "b"]


def test_rollout_session_meta_supplies_missing_subagent_parent_and_excludes_unrelated_root(
    tmp_path: Path,
) -> None:
    root_path = _write(tmp_path / "root.jsonl", [_session_meta("user")])
    child_path = _write(
        tmp_path / "child.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {"thread_source": "subagent", "parent_thread_id": "root"},
            }
        ],
    )
    other_path = _write(tmp_path / "other.jsonl", [_session_meta("user")])
    threads = enrich_threads_from_rollouts(
        [
            DesktopThread("root", root_path),
            DesktopThread("child", child_path),
            DesktopThread("other-root", other_path),
        ]
    )
    assert [thread.thread_id for thread in descendant_threads(threads[0], threads)] == ["child"]


def test_subagent_diagnostics_do_not_treat_unrelated_user_root_as_candidate(tmp_path: Path) -> None:
    root = DesktopThread("root", tmp_path / "root")
    user_root = DesktopThread("other-root", tmp_path / "other", thread_source="user")
    subagent_without_parent = DesktopThread(
        "subagent", tmp_path / "subagent", thread_source="subagent"
    )
    unrelated_subagent = DesktopThread(
        "other-subagent", tmp_path / "other-subagent", parent_thread_id="other-root"
    )
    assert descendant_candidate_reason(root, user_root, [root, user_root], START, END) is None
    assert (
        descendant_candidate_reason(root, subagent_without_parent, [root, subagent_without_parent], START, END)
        == "ancestry unavailable"
    )
    assert (
        descendant_candidate_reason(root, unrelated_subagent, [root, unrelated_subagent], START, END)
        == "wrong parent/root"
    )


def test_desktop_fields_round_trip_and_old_records_keep_unknown_cache_write(tmp_path: Path) -> None:
    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    import_baseline(
        db,
        StageBaseline(
            project="demo",
            stage_id="P4C",
            objective="test",
            capture_started_at=START,
            capture_finished_at=END,
        ),
    )
    telemetry = parse_desktop_rollout(
        _write(
            tmp_path / "run.jsonl",
            [
                _token(
                    "2026-08-19T10:02:00+00:00", {"input_tokens": 1, "cache_write_input_tokens": 2}
                )
            ],
        ),
        START,
        END,
        "root",
    )
    import_run_telemetry(db, "demo", "P4C", telemetry)
    stored = get_stage_baseline(db, "P4C", "demo")
    assert stored is not None
    assert stored.telemetry_runs[0].source == "Desktop/vscode"
    assert stored.telemetry_runs[0].usage.cache_write_input_tokens == 2
    assert stored.usage.cache_write_input_tokens is None


def test_desktop_dry_run_does_not_mutate_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(app, ["init", str(tmp_path)])
    db = tmp_path / ".cxo" / "cxo.sqlite"
    import_baseline(
        db,
        StageBaseline(
            project=tmp_path.name,
            stage_id="P4C",
            objective="test",
            capture_started_at=START,
            capture_finished_at=END,
        ),
    )
    rollout = _write(
        tmp_path / "root.jsonl",
        [_session_meta("user"), _token("2026-08-19T10:02:00+00:00", {"input_tokens": 1})],
    )
    included = _write(
        tmp_path / "included.jsonl", [_token("2026-08-19T10:03:00+00:00", {"output_tokens": 2})]
    )
    no_events = _write(tmp_path / "no-events.jsonl", [])
    outside = _write(
        tmp_path / "outside.jsonl", [_token("2026-08-19T09:00:00+00:00", {"input_tokens": 9})]
    )
    unrelated = _write(
        tmp_path / "unrelated.jsonl", [_token("2026-08-19T10:04:00+00:00", {"input_tokens": 9})]
    )
    created_seconds = int(datetime.fromisoformat("2026-08-19T08:00:00+00:00").timestamp())
    updated_seconds = int(datetime.fromisoformat("2026-08-19T10:02:00+00:00").timestamp())

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def list_project_threads(self, _cwd: str) -> object:
            return {
                "data": [
                    {
                        "id": "root",
                        "path": str(rollout),
                        "threadSource": None,
                        "source": "vscode",
                        "cwd": str(tmp_path),
                        "createdAt": created_seconds,
                        "updatedAt": updated_seconds,
                    },
                    {
                        "id": "included",
                        "path": str(included),
                        "parentThreadId": "root",
                        "cwd": str(tmp_path),
                        "createdAt": "2026-08-19T10:01:00+00:00",
                        "updatedAt": "2026-08-19T10:03:00+00:00",
                    },
                    {
                        "id": "no-events",
                        "path": str(no_events),
                        "parentThreadId": "root",
                        "cwd": str(tmp_path),
                        "createdAt": "2026-08-19T10:01:00+00:00",
                        "updatedAt": "2026-08-19T10:03:00+00:00",
                    },
                    {
                        "id": "outside",
                        "path": str(outside),
                        "parentThreadId": "root",
                        "cwd": str(tmp_path),
                        "createdAt": "2026-08-19T08:00:00+00:00",
                        "updatedAt": "2026-08-19T09:00:00+00:00",
                    },
                    {
                        "id": "unrelated",
                        "path": str(unrelated),
                        "parentThreadId": "other-root",
                        "cwd": str(tmp_path),
                        "createdAt": "2026-08-19T10:01:00+00:00",
                        "updatedAt": "2026-08-19T10:04:00+00:00",
                    },
                ]
            }

    monkeypatch.setattr("cxo.cli.AppServerClient", FakeClient)
    result = runner.invoke(
        app, ["telemetry", "desktop", "--stage", "P4C", "--dry-run", "--project", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert "Stage: P4C" in result.output
    assert "Selected root thread: root" in result.output
    assert "Root token events: 1" in result.output
    assert "Descendants included: 1" in result.output
    assert "Descendant aggregate usage: input_tokens=unknown" in result.output
    assert "Total stage usage:" in result.output
    assert "Subagent candidates considered: 4" in result.output
    assert "thread=included; reason=included" in result.output
    assert "thread=outside; reason=outside stage window" in result.output
    assert "thread=no-events; reason=no eligible token events" in result.output
    assert "thread=unrelated; reason=wrong parent/root" in result.output
    assert "Dry run; no telemetry persisted." in result.output
    assert get_stage_baseline(db, "P4C", tmp_path.name).telemetry_runs == []  # type: ignore[union-attr]
