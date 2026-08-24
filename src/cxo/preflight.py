from __future__ import annotations

import json
import math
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
MIN_STAGE_RELEVANCE = 0.10
DEFAULT_CONTEXT_BUDGET_CHARS = 3500
MIN_CONTEXT_BUDGET_CHARS = 256
MAX_CONTEXT_BUDGET_CHARS = 100_000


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


def _singular(token: str) -> str:
    """Apply only a conservative plural normalization to lexical tokens."""
    if len(token) > 4 and token.endswith("ies"):
        return f"{token[:-3]}y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def terms(text: str) -> set[str]:
    """Return deterministic, normalized terms, including identifier components."""
    found: set[str] = set()
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_/-]*", text.casefold()):
        for token in re.split(r"[_/-]", raw):
            normalized = _singular(token)
            if len(normalized) > 1 and normalized not in STOP_WORDS:
                found.add(normalized)
    return found


def _emphasized_terms(text: str) -> set[str]:
    """Terms in code spans or identifier-shaped text are more task-specific."""
    emphasized = "\n".join(re.findall(r"`([^`]+)`", text))
    emphasized += "\n" + "\n".join(re.findall(r"\b\w+[_/]\w+\b", text))
    return terms(emphasized)


def _retrieval_text(prompt: str) -> str:
    """Exclude command-preservation and prohibition lists from lexical retrieval.

    Such lists describe compatibility constraints, not the requested implementation
    scope, and otherwise make every previously preserved subsystem look relevant.
    """
    retained: list[str] = []
    skip_bullets = False
    for line in prompt.splitlines():
        stripped = line.strip().casefold()
        if not stripped:
            skip_bullets = False
            retained.append(line)
            continue
        if any(marker in stripped for marker in ("preserve all existing", "must not:")):
            skip_bullets = True
            continue
        if skip_bullets and stripped.startswith("-"):
            continue
        retained.append(line)
    return "\n".join(retained)


def _stage_text(record: StageBaseline) -> str:
    """Use stable scope evidence, not verbose retrospective prose, for ranking."""
    return "\n".join(
        [
            record.stage_id,
            record.objective,
            *record.changed_files,
        ]
    )


def _phrases(text: str) -> set[tuple[str, str]]:
    """Return adjacent normalized lexical pairs for compact concept matching."""
    tokens: list[str] = []
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_/-]*", text.casefold()):
        for token in re.split(r"[_/-]", raw):
            normalized = _singular(token)
            if len(normalized) > 1 and normalized not in STOP_WORDS:
                tokens.append(normalized)
    return set(zip(tokens, tokens[1:], strict=False))


def _idf(records: list[StageBaseline]) -> dict[str, float]:
    frequencies: dict[str, int] = {}
    for record in records:
        for token in terms(_stage_text(record)):
            frequencies[token] = frequencies.get(token, 0) + 1
    return {
        token: math.log((len(records) + 1) / (count + 1)) + 1
        for token, count in frequencies.items()
    }


def _phrase_idf(records: list[StageBaseline]) -> dict[tuple[str, str], float]:
    frequencies: dict[tuple[str, str], int] = {}
    for record in records:
        for phrase in _phrases(record.objective):
            frequencies[phrase] = frequencies.get(phrase, 0) + 1
    return {
        phrase: math.log((len(records) + 1) / (count + 1)) + 1
        for phrase, count in frequencies.items()
    }


def rank_stages(prompt: str, records: list[StageBaseline], top_k: int) -> list[RankedStage]:
    """Rank project-local stages by rarity-weighted lexical coverage."""
    retrieval_text = _retrieval_text(prompt)
    prompt_terms = terms(retrieval_text)
    if not prompt_terms:
        return []
    idf = _idf(records)
    phrase_idf = _phrase_idf(records)
    emphasized = _emphasized_terms(retrieval_text)
    weights = {
        token: idf.get(token, 1.0) * (1.6 if token in emphasized else 1.0) for token in prompt_terms
    }
    possible = sum(weights.values())
    prompt_phrases = _phrases(retrieval_text)
    ranked: list[RankedStage] = []
    for index, record in enumerate(records):
        objective_matches = prompt_terms & terms(record.objective)
        file_matches = prompt_terms & terms("\n".join(record.changed_files))
        matches = tuple(sorted(objective_matches | file_matches))
        phrase_matches = prompt_phrases & _phrases(record.objective)
        evidence = sum(weights[token] for token in objective_matches)
        evidence += 0.35 * sum(weights[token] for token in file_matches - objective_matches)
        evidence += sum(
            (5.0 if set(phrase) <= emphasized else 2.5) * phrase_idf[phrase]
            for phrase in phrase_matches
        )
        coverage = evidence / possible
        if coverage < MIN_STAGE_RELEVANCE:
            continue
        recency = 1.0 + (0.08 * (index + 1) / max(len(records), 1))
        status_preference = 1.05 if record.status == "PASS" else 1.0
        ranked.append(RankedStage(record, coverage * recency * status_preference, matches))
    return sorted(ranked, key=lambda item: (-item.score, item.record.stage_id))[:top_k]


def rank_procedures(prompt: str, procedures: list[tuple[str, object]]) -> list[RankedProcedure]:
    prompt_terms = terms(prompt)
    ranked: list[RankedProcedure] = []
    for name, body in procedures:
        matches = prompt_terms & terms(f"{name}\n{json.dumps(body, sort_keys=True)}")
        if matches:
            ranked.append(RankedProcedure(name, body, len(matches) / len(prompt_terms)))
    return sorted(ranked, key=lambda item: (-item.score, item.name))


def validate_context_budget(value: int) -> int:
    if value < MIN_CONTEXT_BUDGET_CHARS:
        raise ValueError(f"context budget must be at least {MIN_CONTEXT_BUDGET_CHARS} characters")
    if value > MAX_CONTEXT_BUDGET_CHARS:
        raise ValueError(f"context budget must be at most {MAX_CONTEXT_BUDGET_CHARS} characters")
    return value


def _normalize_evidence(text: str) -> str:
    return " ".join(text.casefold().split())


def _relevant_evidence(items: list[str], prompt: str, limit: int = 2) -> list[str]:
    prompt_terms = terms(prompt)
    kept: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = _normalize_evidence(item)
        if prompt in item or normalized in seen or not (terms(item) & prompt_terms):
            continue
        seen.add(normalized)
        kept.append(item)
        if len(kept) == limit:
            break
    return kept


def _compact_objective(objective: str, prompt: str) -> str:
    """Avoid reprinting the raw task from historical evidence."""
    if prompt in objective:
        return "Objective overlaps the current task."
    return objective


def _section(title: str, items: list[str]) -> str:
    return f"## {title}\n" + "\n".join(f"- {item}" for item in items) + "\n"


def _fit_section(parts: list[str], candidate: str, budget: int) -> bool:
    current = "\n".join(parts)
    separator = 1 if current else 0
    if len(current) + separator + len(candidate) <= budget:
        parts.append(candidate)
        return True
    return False


def _historical_context(
    prompt: str, stages: list[RankedStage], procedures: list[RankedProcedure], budget: int
) -> tuple[str, list[str]]:
    """Build whole Markdown sections only, so budget truncation stays well formed."""
    parts: list[str] = []
    selected: list[RankedStage] = []
    for stage in stages:
        record = stage.record
        checkpoint = f"; commit `{record.end_commit}`" if record.end_commit else ""
        candidate = (
            f"### {record.stage_id} ({record.status})\n"
            f"{_compact_objective(record.objective, prompt)}{checkpoint}\n"
        )
        if _fit_section(parts, candidate, budget):
            selected.append(stage)
    files: list[str] = []
    seen_files: set[str] = set()
    for stage in selected:
        for path in stage.record.changed_files:
            if path.casefold() not in seen_files:
                seen_files.add(path.casefold())
                files.append(f"`{path}`")
    if files:
        _fit_section(parts, _section("Likely relevant files", files), budget)
    decisions = _relevant_evidence(
        [item for stage in selected for item in stage.record.decisions], prompt
    )
    failures = _relevant_evidence(
        [item for stage in selected for item in stage.record.failed_approaches], prompt
    )
    if decisions:
        _fit_section(parts, _section("Decisions to reuse", decisions), budget)
    if failures:
        _fit_section(parts, _section("Failed approaches to avoid", failures), budget)
    if procedures:
        item = procedures[0]
        procedure_text = json.dumps(item.body, sort_keys=True, separators=(",", ":"))
        if prompt in procedure_text:
            procedure_text = "stored procedure overlaps the current task"
        _fit_section(
            parts,
            _section(
                "Procedures",
                [f"{item.name}: {procedure_text}"],
            ),
            budget,
        )
    return "\n".join(parts), [stage.record.stage_id for stage in selected]


def render_preflight(
    prompt: str,
    git_state: GitState,
    stages: list[RankedStage],
    procedures: list[RankedProcedure],
    context_budget_chars: int = DEFAULT_CONTEXT_BUDGET_CHARS,
) -> str:
    """Render a compact preflight; the raw task is deliberately appended once."""
    budget = validate_context_budget(context_budget_chars)
    historical, included_stage_ids = _historical_context(prompt, stages, procedures, budget)
    selected_ids = ", ".join(included_stage_ids) if included_stage_ids else "none"
    lines = [
        "# CXO Preflight",
        "",
        f"**Project:** {Path(git_state.root).name}",
        f"**Branch:** {git_state.branch or 'unknown'}",
        f"**Commit:** {git_state.commit or 'unknown'}",
        f"**Working tree:** {'dirty' if git_state.dirty else 'clean'}",
        f"**Selected stages:** {selected_ids}",
        f"**Historical context:** {len(historical)} / {budget} characters",
    ]
    if git_state.dirty and git_state.changed_files:
        lines.extend(
            ["**Working-tree files:**", *[f"- `{path}`" for path in git_state.changed_files]]
        )
    if historical:
        lines.extend(["", "## Relevant previous stages", historical.rstrip()])
    lines.extend(
        [
            "",
            "## Codex task",
            "Reuse verified context when relevant; verify current state; do not blindly trust "
            "stale evidence; do not change the requested objective.",
            "",
            prompt,
            "",
        ]
    )
    return "\n".join(lines)


def write_preflight(content: str, destination: Path, latest: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    latest.write_text(content, encoding="utf-8")
