from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from cxo.database import import_baseline
from cxo.git_state import GitError, changed_files_between, collect_git_state
from cxo.models import ExecutionRecord, StageBaseline, StageStatus, UsageRecord, VerificationRecord


class CaptureSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str
    stage_id: str
    objective: str
    start_commit: str | None = None
    started_at: str


class ParsedReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[str] = Field(default_factory=list)
    failed_approaches: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    verification_items: list[str] = Field(default_factory=list)


_SECTION_ALIASES: dict[str, str] = {
    "decision": "decisions",
    "decisions": "decisions",
    "important decision": "decisions",
    "important decisions": "decisions",
    "failed approach": "failed_approaches",
    "failed approaches": "failed_approaches",
    "failures": "failed_approaches",
    "rejected approach": "failed_approaches",
    "rejected approaches": "failed_approaches",
    "open question": "open_questions",
    "open questions": "open_questions",
    "unresolved": "open_questions",
    "unresolved issue": "open_questions",
    "unresolved issues": "open_questions",
    "remaining issue": "open_questions",
    "remaining issues": "open_questions",
    "verification": "verification_items",
    "validation": "verification_items",
    "checks": "verification_items",
    "tests": "verification_items",
}

_PLAIN_SECTION_HEADINGS: dict[str, str] = {
    "verification": "verification_items",
    "decisions": "decisions",
    "failed approaches": "failed_approaches",
    "open questions": "open_questions",
}


def safe_stage_name(stage_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", stage_id.strip()).strip("-.")
    return safe or "stage"


def session_path(stages_dir: Path, stage_id: str) -> Path:
    return stages_dir / f"{safe_stage_name(stage_id)}.capture.json"


def begin_capture(root: Path, stages_dir: Path, stage_id: str, objective: str) -> CaptureSession:
    git_state = collect_git_state(root)
    non_cxo_changes = [
        item for item in git_state.changed_files if not item.replace("\\", "/").startswith(".cxo/")
    ]
    if non_cxo_changes:
        raise GitError(
            "Working tree must be clean before `cxo capture begin` so CXO can attribute "
            "the next changes to this stage."
        )
    session = CaptureSession(
        project=root.name,
        stage_id=stage_id,
        objective=objective,
        start_commit=git_state.commit,
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    target = session_path(stages_dir, stage_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(session.model_dump_json(indent=2), encoding="utf-8")
    return session


def load_capture(stages_dir: Path, stage_id: str) -> CaptureSession:
    target = session_path(stages_dir, stage_id)
    if not target.exists():
        raise FileNotFoundError(f"No active capture found for stage {stage_id!r}")
    return CaptureSession.model_validate_json(target.read_text(encoding="utf-8"))


def _normalize_heading(text: str) -> str:
    text = re.sub(r"^[#\s]+", "", text).strip().lower().rstrip(":")
    return re.sub(r"\s+", " ", text)


def _clean_item(line: str) -> str | None:
    stripped = line.strip()
    stripped = re.sub(r"^(?:\\?[-*+]\s+|\d+[.)]\s+)", "", stripped).strip()
    if not stripped or stripped.startswith("```"):
        return None
    return stripped


def parse_report_sections(text: str) -> ParsedReport:
    """Conservatively extract only explicitly headed report sections.

    CXO does not summarize arbitrary prose here. It only records items under recognized
    Markdown-style headings so evidence is not silently invented or reinterpreted.
    """
    buckets: dict[str, list[str]] = {
        "decisions": [],
        "failed_approaches": [],
        "open_questions": [],
        "verification_items": [],
    }
    current: str | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        heading_match = re.match(r"^#{1,6}\s+(.+?)\s*$", stripped)
        if heading_match:
            current = _SECTION_ALIASES.get(_normalize_heading(heading_match.group(1)))
            continue
        # Some Markdown copy/paste paths normalize headings to their plain text. Accept only
        # exact recognized section names, never arbitrary prose, to retain conservative parsing.
        plain_section = _PLAIN_SECTION_HEADINGS.get(_normalize_heading(stripped))
        if plain_section is not None:
            current = plain_section
            continue
        if current is None:
            continue
        if not stripped:
            continue
        item = _clean_item(raw_line)
        if current in {"failed_approaches", "open_questions"} and item is not None:
            unquoted = item.strip().strip("`").strip().casefold()
            if unquoted in {"none", "none."}:
                continue
        if item is not None and item not in buckets[current]:
            buckets[current].append(item)
    return ParsedReport(**buckets)


def _tests_from_verification(items: list[str]) -> tuple[str | None, list[str]]:
    tests: str | None = None
    gates: list[str] = []
    for item in items:
        match = re.match(r"(?i)^tests?\s*:\s*(.+)$", item)
        if match and tests is None:
            tests = match.group(1).strip()
        else:
            gates.append(item)
    return tests, gates


def finish_capture(
    *,
    root: Path,
    db_path: Path,
    stages_dir: Path,
    stage_id: str,
    report_path: Path,
    status: StageStatus,
    tests: str | None = None,
    quality_gates: list[str] | None = None,
    decisions: list[str] | None = None,
    failed_approaches: list[str] | None = None,
    open_questions: list[str] | None = None,
    model: str | None = None,
    reasoning: str | None = None,
    retries: int | None = None,
    input_tokens: int | None = None,
    cached_input_tokens: int | None = None,
    output_tokens: int | None = None,
    credits: float | None = None,
) -> StageBaseline:
    session = load_capture(stages_dir, stage_id)
    report_text = report_path.read_text(encoding="utf-8")
    parsed = parse_report_sections(report_text)
    git_state = collect_git_state(root)

    committed_files: list[str] = []
    if session.start_commit and git_state.commit:
        try:
            committed_files = changed_files_between(root, session.start_commit, git_state.commit)
        except GitError:
            committed_files = []
    candidates = list(dict.fromkeys([*committed_files, *git_state.changed_files]))
    report_relative: str | None = None
    try:
        report_relative = report_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        pass
    changed_files = [
        item
        for item in candidates
        if not item.replace("\\", "/").startswith(".cxo/")
        and item.replace("\\", "/") != report_relative
    ]

    parsed_tests, parsed_gates = _tests_from_verification(parsed.verification_items)
    merged_gates = list(dict.fromkeys([*(quality_gates or []), *parsed_gates]))
    merged_decisions = list(dict.fromkeys([*parsed.decisions, *(decisions or [])]))
    merged_failures = list(dict.fromkeys([*parsed.failed_approaches, *(failed_approaches or [])]))
    merged_questions = list(dict.fromkeys([*parsed.open_questions, *(open_questions or [])]))

    record = StageBaseline(
        project=session.project,
        stage_id=session.stage_id,
        objective=session.objective,
        status=status,
        start_commit=session.start_commit,
        end_commit=git_state.commit,
        capture_started_at=session.started_at,
        capture_finished_at=datetime.now(timezone.utc).isoformat(),
        changed_files_count=len(changed_files),
        changed_files=changed_files,
        verification=VerificationRecord(tests=tests or parsed_tests, quality_gates=merged_gates),
        execution=ExecutionRecord(model=model, reasoning=reasoning, retries=retries),
        usage=UsageRecord(
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            credits=credits,
        ),
        decisions=merged_decisions,
        failed_approaches=merged_failures,
        open_questions=merged_questions,
        source_note=(
            f"Fresh local CXO capture started {session.started_at}; evidence parsed "
            f"conservatively from {report_path.name}. Full report content was not stored in SQLite."
        ),
    )
    import_baseline(db_path, record)

    receipt = {
        "stage_id": stage_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "report_file": report_path.name,
        "end_commit": git_state.commit,
        "changed_files_count": len(changed_files),
    }
    completed_path = stages_dir / f"{safe_stage_name(stage_id)}.completed.json"
    completed_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    session_path(stages_dir, stage_id).unlink(missing_ok=True)
    return record
