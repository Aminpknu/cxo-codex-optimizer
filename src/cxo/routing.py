"""Deterministic, conservative task routing policy (P5A)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from cxo.git_state import GitState
from cxo.models import StageBaseline
from cxo.preflight import rank_stages
from cxo.providers import RouteTier

POLICY_VERSION = "P5A-1"
Confidence = Literal["low", "medium", "high"]

INTERPRETIVE_TERMS = re.compile(
    r"\b(architect(?:ure|ural)?|redesign|improve|recommend|suggest|review|explain|why)\b"
)


def _deterministic_procedure(prompt: str, lower: str, readonly: bool) -> str | None:
    """Recognize only complete, local CXO inspection requests with required arguments."""
    if not readonly or INTERPRETIVE_TERMS.search(lower):
        return None
    if re.search(r"\bcxo\s+status\b", lower):
        return "cxo status"
    if re.search(r"\bcxo\s+providers\b", lower):
        return "cxo providers"
    if re.search(r"\bcxo\s+stages\b", lower):
        return "cxo stages"
    if re.search(r"\b(?:show|report|inspect)\b.*\b(?:cxo\s+)?(?:project\s+)?status\b", lower):
        return "cxo status"
    if re.search(r"\b(?:list|show)\b.*\b(?:configured\s+)?(?:cxo\s+)?providers?\b", lower):
        return "cxo providers"
    if re.search(r"\b(?:list|show)\b.*\b(?:cxo\s+)?stages\b", lower):
        return "cxo stages"

    explicit = re.search(
        r"\bcxo\s+(stage\s+(?:show|compare|validate)|telemetry\s+show)\b(?:\s+([^\s`]+))?",
        lower,
    )
    if explicit:
        operation, first_argument = explicit.groups()
        if operation == "stage show" and first_argument:
            return "cxo stage show"
        if operation == "stage validate" and first_argument:
            return "cxo stage validate"
        if (
            operation == "stage compare"
            and first_argument
            and len(lower.split(first_argument, 1)[1].split())
        ):
            return "cxo stage compare"
        if operation == "telemetry show" and re.search(r"--stage\s+\S+", lower):
            return "cxo telemetry show --stage"

    stage_show = re.search(r"\b(?:show|inspect)\s+(?:cxo\s+)?stage\s+([A-Za-z0-9_.-]+)\b", lower)
    if stage_show:
        return "cxo stage show"
    return None


@dataclass(frozen=True)
class TaskSignals:
    task_length: int
    code_or_repository_intent: bool
    explicit_references: list[str]
    write_or_edit_intent: bool
    read_only_intent: bool
    test_or_debug_intent: bool
    architecture_or_refactor_intent: bool
    high_risk_or_destructive_intent: bool
    ambiguity: bool
    verified_history_count: int
    deterministic_procedure: str | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class RouteDecision:
    tier: RouteTier
    confidence: Confidence
    reasons: list[str]
    escalation_conditions: list[str]
    human_confirmation_recommended: bool
    include_preflight: bool
    suggested_reasoning_effort: Literal["low", "medium", "high"] | None
    candidate_tiers: list[RouteTier]
    rule_hits: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def analyze_task(prompt: str, records: list[StageBaseline]) -> TaskSignals:
    lower = prompt.casefold()
    refs = sorted(
        set(
            re.findall(
                r"`[^`]+`|\b[\w.-]+\.(?:py|md|toml|json|yaml|yml|ts|js)\b"
                r"|\b[A-Za-z_]\w*\(\)",
                prompt,
            )
        )
    )
    flattened_refs = [reference.strip("`") for reference in refs]
    code = bool(
        re.search(
            r"\b(code|repo(?:sitory)?|implement|fix|bug|test|file|function|class|cli)\b", lower
        )
    )
    write = bool(
        re.search(
            r"\b(add|implement|change|edit|modify|fix|create|remove|delete|refactor|write)\b", lower
        )
    )
    readonly = (
        bool(
            re.search(
                r"\b(read[- ]only|inspect|show|list|status|explain|analy[sz]e|report)\b", lower
            )
        )
        and not write
    )
    tests = bool(re.search(r"\b(test|debug|fail(?:ing|ure)?|traceback|error|regression)\b", lower))
    architecture = bool(
        re.search(
            r"\b(architecture|redesign|system[- ]wide|broad refactor|refactor .*all|migrate)\b",
            lower,
        )
    )
    risk = bool(
        re.search(
            r"\b(delete|destructive|reset|force push|production|deploy|credential|secret"
            r"|security|permission)\b",
            lower,
        )
    )
    vague = bool(re.search(r"\b(help|improve|better|somehow|something|etc\.?|as needed)\b", lower))
    ambiguity = (
        vague
        or (len(prompt.strip()) < 30)
        or (write and not refs and not tests and len(prompt) < 90)
    )
    deterministic = _deterministic_procedure(prompt, lower, readonly)
    history = rank_stages(prompt, records, top_k=3)
    return TaskSignals(
        len(prompt),
        code,
        flattened_refs,
        write,
        readonly,
        tests,
        architecture,
        risk,
        ambiguity,
        len(history),
        deterministic,
    )


def recommend(signals: TaskSignals) -> RouteDecision:
    candidates: list[RouteTier] = [
        "deterministic",
        "cheap-local",
        "cheap-coding",
        "codex-luna",
        "codex-terra",
        "codex-sol",
    ]
    reasons: list[str] = []
    rules: list[str] = []
    escalation = ["Escalate if scope, risk, or acceptance criteria change."]
    tier: RouteTier
    confidence: Confidence
    effort: Literal["low", "medium", "high"] | None = None
    human = False
    if signals.high_risk_or_destructive_intent:
        tier, confidence, effort, human = "codex-sol", "high", "high", True
        reasons.append(
            "Destructive or security-sensitive intent must not be down-routed for savings."
        )
        rules.append("high-risk-protection")
        escalation.append(
            "Obtain human confirmation before any destructive or security-sensitive action."
        )
    elif signals.architecture_or_refactor_intent:
        tier, confidence, effort, human = "codex-sol", "medium", "high", True
        reasons.append(
            "Broad architecture or refactor work needs high-end review "
            "and human scope confirmation."
        )
        rules.append("architecture-protection")
    elif signals.deterministic_procedure:
        tier, confidence = "deterministic", "high"
        reasons.append(
            f"The exact local procedure `{signals.deterministic_procedure}` "
            "can satisfy this read-only task."
        )
        rules.append("exact-deterministic-procedure")
    elif not signals.write_or_edit_intent and not signals.code_or_repository_intent:
        tier, confidence = "cheap-local", "high" if not signals.ambiguity else "medium"
        reasons.append(
            "This is bounded drafting, summarization, or classification "
            "rather than repository execution."
        )
        rules.append("bounded-low-risk-noncode")
    elif signals.write_or_edit_intent and (
        signals.explicit_references or signals.test_or_debug_intent
    ):
        tier, confidence = "cheap-coding", "high"
        reasons.append("The code change is bounded by explicit files/symbols or tests.")
        rules.append("bounded-implementation")
    elif signals.test_or_debug_intent:
        tier, confidence, effort = (
            ("codex-terra", "medium", "medium")
            if signals.ambiguity
            else ("codex-luna", "medium", "low")
        )
        reasons.append(
            "Debugging needs repository reasoning; uncertainty prevents cheap-coding down-routing."
        )
        rules.append("debugging")
    else:
        tier, confidence, effort = "codex-luna", "medium", "low"
        reasons.append(
            "Repository work lacks enough bounded acceptance evidence for a cheaper coding route."
        )
        rules.append("conservative-default")
    if signals.ambiguity:
        confidence = "low" if confidence == "medium" else "medium"
        human = True
        reasons.append("Ambiguous wording lowers routing confidence.")
        rules.append("ambiguity")
        escalation.append(
            "Clarify files, acceptance criteria, and allowed side effects before execution."
        )
    return RouteDecision(
        tier,
        confidence,
        reasons,
        escalation,
        human,
        tier != "deterministic",
        effort,
        candidates,
        rules,
    )


def route_payload(
    prompt: str,
    records: list[StageBaseline],
    git: GitState,
    provider_source: str,
    provider_error: str | None,
) -> dict[str, object]:
    signals = analyze_task(prompt, records)
    decision = recommend(signals)
    return {
        "signals": signals.to_dict(),
        "candidate_tiers": decision.candidate_tiers,
        "rule_hits": decision.rule_hits,
        "recommendation": decision.to_dict(),
        "provenance": {
            "project": Path(git.root).name,
            "branch": git.branch,
            "commit": git.commit,
            "working_tree": "dirty" if git.dirty else "clean",
            "routing_policy_version": POLICY_VERSION,
            "provider_config_source": provider_source,
            "provider_config_error": provider_error,
            "external_call_occurred": False,
            "cost": None,
        },
    }
