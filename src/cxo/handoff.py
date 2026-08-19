from __future__ import annotations

from pathlib import Path

from cxo.models import StageBaseline


def _value(value: object | None) -> str:
    return "unknown" if value is None else str(value)


def _bullets(items: list[str], empty: str = "None recorded.") -> list[str]:
    if not items:
        return [empty]
    return [f"- {item}" for item in items]


def render_handoff(record: StageBaseline) -> str:
    """Render one verified stage record as a compact Markdown handoff."""
    lines: list[str] = [
        "# CXO Handoff",
        "",
        f"**Project:** {record.project}",
        f"**Stage:** {record.stage_id}",
        f"**Status:** {record.status}",
        "",
        "## Objective",
        record.objective,
        "",
        "## Verification",
        f"- Tests: {_value(record.verification.tests)}",
    ]
    lines.extend(f"- Quality gate: {gate}" for gate in record.verification.quality_gates)
    if not record.verification.quality_gates:
        lines.append("- Quality gates: none recorded")

    lines.extend(
        [
            "",
            "## Git checkpoint",
            f"- Start commit: {_value(record.start_commit)}",
            f"- End commit: {_value(record.end_commit)}",
            f"- Changed files count: {_value(record.changed_files_count)}",
        ]
    )
    if record.changed_files:
        lines.append("- Changed files:")
        lines.extend(f"  - `{path}`" for path in record.changed_files)

    lines.extend(["", "## Decisions", *_bullets(record.decisions)])
    lines.extend(
        [
            "",
            "## Failed approaches",
            *_bullets(record.failed_approaches),
            "",
            "## Open questions",
            *_bullets(record.open_questions),
            "",
            "## Execution",
            f"- Model: {_value(record.execution.model)}",
            f"- Reasoning: {_value(record.execution.reasoning)}",
            f"- Retries: {_value(record.execution.retries)}",
            "",
            "## Usage",
            f"- Input tokens: {_value(record.usage.input_tokens)}",
            f"- Cached input tokens: {_value(record.usage.cached_input_tokens)}",
            f"- Output tokens: {_value(record.usage.output_tokens)}",
            f"- Reasoning output tokens: {_value(record.usage.reasoning_output_tokens)}",
            f"- Credits: {_value(record.usage.credits)}",
        ]
    )

    lines.extend(["", "## Imported run telemetry"])
    if not record.telemetry_runs:
        lines.append("None recorded.")
    for run in record.telemetry_runs:
        lines.extend(
            [
                f"- Source: {run.source_path}",
                f"  - Status: {run.status}; events: {run.event_count}",
                f"  - Thread/session: {_value(run.thread_id)} / {_value(run.session_id)}",
                f"  - Duration seconds: {_value(run.duration_seconds)}",
                "  - Tokens (input / cached / output / reasoning): "
                f"{_value(run.usage.input_tokens)} / {_value(run.usage.cached_input_tokens)} / "
                f"{_value(run.usage.output_tokens)} / {_value(run.usage.reasoning_output_tokens)}",
            ]
        )

    if record.source_note:
        lines.extend(["", "## Provenance", record.source_note])

    lines.extend(
        [
            "",
            "---",
            "Generated deterministically from CXO's stored stage evidence. "
            "Unknown fields are preserved as `unknown`; CXO does not infer missing telemetry.",
            "",
        ]
    )
    return "\n".join(lines)


def write_handoff(record: StageBaseline, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_handoff(record), encoding="utf-8")
    return output_path
