from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from cxo.git_state import GitState
from cxo.models import StageBaseline

STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "with",
        "will",
    }
)

# A stage must cover at least 10% of the meaningful terms in the new task. This keeps
# accidental single-term overlap out of the context pack while leaving --top-k as a maximum.
MIN_STAGE_RELEVANCE = 0.10


@dataclass(frozen=True)
class RankedStage:
    record: StageBaseline
    score: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class RankedProcedure:
    name: str
    body: object
    score: float


def terms(text: str) -> set[str]:
    """Return normalized meaningful lexical terms for transparent V1 retrieval."""
    return {
        token
        for token in re.findall(r"[a-z0-9_]+", text.casefold())
        if len(token) > 1 and token not in STOP_WORDS
    }


def _stage_text(record: StageBaseline) -> str:
    return "\n".join(
        [
            record.stage_id,
            record.objective,
            *record.changed_files,
            *record.decisions,
            *record.failed_approaches,
            *record.open_questions,
        ]
    )


def rank_stages(prompt: str, records: list[StageBaseline], top_k: int) -> list[RankedStage]:
    prompt_terms = terms(prompt)
    ranked: list[RankedStage] = []
    for record in records:
        evidence_terms = terms(_stage_text(record))
        matches = tuple(sorted(prompt_terms & evidence_terms))
        if matches:
            score = len(matches) / len(prompt_terms) if prompt_terms else 0.0
            if score < MIN_STAGE_RELEVANCE:
                continue
            ranked.append(RankedStage(record, score, matches))
    return sorted(ranked, key=lambda item: (-item.score, item.record.stage_id))[:top_k]


def rank_procedures(prompt: str, procedures: list[tuple[str, object]]) -> list[RankedProcedure]:
    prompt_terms = terms(prompt)
    ranked: list[RankedProcedure] = []
    for name, body in procedures:
        evidence_terms = terms(f"{name}\n{json.dumps(body, sort_keys=True)}")
        matches = prompt_terms & evidence_terms
        if matches:
            score = len(matches) / len(prompt_terms) if prompt_terms else 0.0
            ranked.append(RankedProcedure(name, body, score))
    return sorted(ranked, key=lambda item: (-item.score, item.name))


def _bullets(items: list[str], empty: str) -> list[str]:
    return [f"- {item}" for item in items] if items else [empty]


def render_preflight(
    prompt: str,
    git_state: GitState,
    stages: list[RankedStage],
    procedures: list[RankedProcedure],
) -> str:
    """Render a compact context pack from verified local evidence only."""
    lines = [
        "# CXO Preflight",
        "",
        f"**Project:** {Path(git_state.root).name}",
        f"**Branch:** {git_state.branch or 'unknown'}",
        f"**Commit:** {git_state.commit or 'unknown'}",
        f"**Working tree:** {'dirty' if git_state.dirty else 'clean'}",
    ]
    if git_state.dirty:
        lines.extend(["**Changed files:**", *[f"- `{path}`" for path in git_state.changed_files]])

    lines.extend(["", "## Original task", prompt, "", "## Relevant previous stages"])
    if not stages:
        lines.append("No relevant previous stages found.")
    for stage in stages:
        lines.extend(
            [
                f"### {stage.record.stage_id} ({stage.record.status})",
                stage.record.objective,
                f"- Relevance: {stage.score:.3f} (matched terms: {', '.join(stage.matched_terms)})",
                f"- Verified Git checkpoint: {stage.record.end_commit or 'unknown'}",
            ]
        )
        if stage.record.decisions:
            lines.extend(["- Decisions:", *[f"  - {item}" for item in stage.record.decisions]])
        if stage.record.failed_approaches:
            lines.extend(
                [
                    "- Failed approaches:",
                    *[f"  - {item}" for item in stage.record.failed_approaches],
                ]
            )
        if stage.record.open_questions:
            lines.extend(
                ["- Open questions:", *[f"  - {item}" for item in stage.record.open_questions]]
            )

    decisions = [item for stage in stages for item in stage.record.decisions]
    failures = [item for stage in stages for item in stage.record.failed_approaches]
    questions = [item for stage in stages for item in stage.record.open_questions]
    lines.extend(["", "## Decisions to reuse", *_bullets(decisions, "None recorded.")])
    lines.extend(["", "## Failed approaches to avoid", *_bullets(failures, "None recorded.")])
    lines.extend(["", "## Open questions", *_bullets(questions, "None recorded.")])
    lines.extend(["", "## Procedures"])
    if not procedures:
        lines.append("No relevant established procedures recorded.")
    else:
        for procedure in procedures:
            lines.extend([f"- {procedure.name}: {json.dumps(procedure.body, sort_keys=True)}"])

    lines.extend(
        [
            "",
            "## Optimized Codex prompt",
            "Use the verified CXO context above when relevant. Reuse verified previous decisions, "
            "avoid documented failed approaches, and begin with the likely relevant scope rather "
            "than rediscovering the repository unnecessarily. Verify current state rather than "
            "blindly trusting potentially stale evidence. Do not change the requested objective.",
            "",
            "### User task (verbatim)",
            prompt,
            "",
        ]
    )
    return "\n".join(lines)


def write_preflight(content: str, destination: Path, latest: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    latest.write_text(content, encoding="utf-8")
