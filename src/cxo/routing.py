"""Deterministic baseline and evidence-aware advisory routing (P5A/P6A)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from cxo.git_state import GitState
from cxo.models import StageBaseline
from cxo.preflight import rank_stages
from cxo.providers import ProviderModel, RouteTier

POLICY_VERSION = "P6A-1"
Confidence = Literal["low", "medium", "high"]
TaskClass = Literal[
    "deterministic-inspection",
    "low-risk-text",
    "bounded-coding",
    "debugging",
    "refactor",
    "architecture",
    "high-risk",
    "ambiguous",
]
INTERPRETIVE_TERMS = re.compile(
    r"\b(architect(?:ure|ural)?|redesign|improve|recommend|suggest|review|explain|why)\b"
)
DOWN_ROUTE_MIN_OUTCOMES = 3
DOWN_ROUTE_MIN_SUCCESS_RATE = 0.90


def _deterministic_procedure(prompt: str, lower: str, readonly: bool) -> str | None:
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
        r"\bcxo\s+(stage\s+(?:show|compare|validate)|telemetry\s+show)\b(?:\s+([^\s`]+))?", lower
    )
    if explicit:
        operation, first_argument = explicit.groups()
        if operation in {"stage show", "stage validate"} and first_argument:
            return f"cxo {operation}"
        if (
            operation == "stage compare"
            and first_argument
            and len(lower.split(first_argument, 1)[1].split())
        ):
            return "cxo stage compare"
        if operation == "telemetry show" and re.search(r"--stage\s+\S+", lower):
            return "cxo telemetry show --stage"
    return (
        "cxo stage show"
        if re.search(r"\b(?:show|inspect)\s+(?:cxo\s+)?stage\s+([A-Za-z0-9_.-]+)\b", lower)
        else None
    )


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
                r"`[^`]+`|\b[\w.-]+\.(?:py|md|toml|json|yaml|yml|ts|js)\b|\b[A-Za-z_]\w*\(\)",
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
        vague or len(prompt.strip()) < 30 or (write and not refs and not tests and len(prompt) < 90)
    )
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
        len(rank_stages(prompt, records, top_k=3)),
        _deterministic_procedure(prompt, lower, readonly),
    )


def task_class(signals: TaskSignals) -> TaskClass:
    if signals.high_risk_or_destructive_intent:
        return "high-risk"
    if signals.architecture_or_refactor_intent:
        return "architecture" if not signals.write_or_edit_intent else "refactor"
    if signals.deterministic_procedure:
        return "deterministic-inspection"
    if signals.ambiguity:
        return "ambiguous"
    if signals.test_or_debug_intent:
        return "debugging"
    if signals.write_or_edit_intent or signals.code_or_repository_intent:
        return "bounded-coding"
    return "low-risk-text"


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
            "Broad architecture/refactor work needs high-end review and human scope confirmation."
        )
        rules.append("architecture-protection")
    elif signals.deterministic_procedure:
        tier, confidence = "deterministic", "high"
        reasons.append(
            f"Use exact procedure `{signals.deterministic_procedure}` for this read-only task."
        )
        rules.append("exact-deterministic-procedure")
    elif not signals.write_or_edit_intent and not signals.code_or_repository_intent:
        tier, confidence = "cheap-local", "high" if not signals.ambiguity else "medium"
        reasons.append(
            "This is bounded drafting, summarization, or classification; not repository execution."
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


def safety_floor(signals: TaskSignals, baseline: RouteDecision) -> RouteTier:
    category = task_class(signals)
    if category == "deterministic-inspection":
        return "deterministic"
    if category in {"high-risk", "architecture", "refactor"}:
        return "codex-sol"
    if category == "ambiguous":
        return baseline.tier
    if category in {"bounded-coding", "debugging"}:
        return "cheap-coding"
    return "cheap-local"


def provider_availability(models: list[ProviderModel]) -> dict[str, object]:
    tiers: dict[str, list[dict[str, object]]] = {}
    for model in models:
        tiers.setdefault(model.tier, []).append(
            {
                "provider": model.provider_id,
                "model": model.model_id,
                "enabled": model.enabled,
                "local": model.local,
                "coding_capable": model.coding_capable,
            }
        )
    return {
        tier: {"available": any(bool(item["enabled"]) for item in entries), "models": entries}
        for tier, entries in sorted(tiers.items())
    }


def _next_tier(tier: RouteTier) -> RouteTier:
    tiers: list[RouteTier] = [
        "cheap-local",
        "cheap-coding",
        "codex-luna",
        "codex-terra",
        "codex-sol",
    ]
    return tiers[min(tiers.index(tier) + 1, len(tiers) - 1)] if tier in tiers else tier


def _lower_candidate(baseline: RouteTier, category: TaskClass) -> RouteTier | None:
    if category in {"debugging", "bounded-coding"} and baseline in {
        "codex-luna",
        "codex-terra",
        "codex-sol",
    }:
        return "cheap-coding"
    return None


def adaptive_route(
    signals: TaskSignals,
    baseline: RouteDecision,
    evidence: dict[str, object],
    models: list[ProviderModel],
    mode: str,
) -> dict[str, object]:
    category = task_class(signals)
    floor = safety_floor(signals, baseline)
    availability = provider_availability(models)
    by_tier = evidence.get("by_tier", {})
    assert isinstance(by_tier, dict)
    baseline_stats = by_tier.get(baseline.tier, {})
    assert isinstance(baseline_stats, dict)
    bad = int(baseline_stats.get("fail", 0)) + int(baseline_stats.get("review", 0))
    adaptive = baseline.tier
    sufficient = False
    reasons: list[str] = []
    override = False
    confidence: Confidence = baseline.confidence
    if category == "deterministic-inspection":
        reasons.append("Exact deterministic procedure is a hard policy result.")
    elif category in {"high-risk", "architecture", "refactor"}:
        reasons.append("Safety floor forbids adaptive down-routing for this task class.")
    elif category == "ambiguous":
        reasons.append(
            "Ambiguous task requires human confirmation; adaptive down-routing is disabled."
        )
    elif bad >= 2:
        adaptive = _next_tier(baseline.tier)
        reasons.append(f"{bad} comparable FAIL/REVIEW outcomes justify conservative escalation.")
        confidence = "low" if baseline.confidence == "medium" else "medium"
    else:
        candidate = _lower_candidate(baseline.tier, category)
        if candidate is None:
            reasons.append(
                "No lower policy-safe tier is available for this baseline and task class."
            )
        else:
            stats = by_tier.get(candidate, {})
            assert isinstance(stats, dict)
            outcomes = int(stats.get("completed_outcomes", 0))
            successes = int(stats.get("success", 0))
            failures = int(stats.get("fail", 0))
            rate = successes / outcomes if outcomes else None
            sufficient = (
                outcomes >= DOWN_ROUTE_MIN_OUTCOMES
                and rate is not None
                and rate >= DOWN_ROUTE_MIN_SUCCESS_RATE
                and not bool(stats.get("recent_failure", False))
            )
            if sufficient:
                adaptive = candidate
                reasons.append(
                    f"{successes}/{outcomes} comparable successes meet down-route thresholds."
                )
            else:
                reasons.append(
                    f"Insufficient comparative evidence for {candidate}: {successes} success, "
                    f"{failures} FAIL, {outcomes} completed; need >= {DOWN_ROUTE_MIN_OUTCOMES}, "
                    f"success rate >= {DOWN_ROUTE_MIN_SUCCESS_RATE:.2f}, and no recent failure."
                )
    if baseline.tier.startswith("codex-") and not baseline_stats:
        reasons.append(
            "Insufficient comparative Luna/Terra/Sol evidence; CXO does not infer performance."
        )
    if sufficient and confidence == "medium":
        confidence = "high"
    elif bad and confidence == "high":
        confidence = "medium"
    available = availability.get(adaptive, {"available": False})
    assert isinstance(available, dict)
    executable = bool(available["available"])
    if adaptive != baseline.tier and not executable:
        reasons.append(
            f"Adaptive preference {adaptive} is not configured/enabled; it cannot become effective."
        )
    override = mode == "adaptive" and adaptive != baseline.tier and executable
    if category != "low-risk-text" and adaptive == "cheap-local":
        override = False
    if floor == "codex-sol" and adaptive != "codex-sol":
        override = False
    effective = adaptive if override else baseline.tier
    effective_available = availability.get(effective, {"available": False})
    assert isinstance(effective_available, dict)
    if not bool(effective_available["available"]):
        reasons.append(
            f"The effective normalized tier {effective} has no enabled configured provider; "
            "this is advisory only, not an executable route."
        )
    return {
        "task_class": category,
        "baseline_tier": baseline.tier,
        "adaptive_tier": adaptive,
        "effective_tier": effective,
        "adaptive_applied": override,
        "evidence_sufficient": sufficient,
        "evidence": evidence,
        "safety_floor": floor,
        "confidence": confidence,
        "reasons": baseline.reasons + reasons,
        "escalation_conditions": baseline.escalation_conditions,
        "provider_availability": availability,
        "adaptive_executable": executable,
        "effective_executable": bool(effective_available["available"]),
        "policy_mode": mode,
        "policy_version": POLICY_VERSION,
    }


def route_payload(
    prompt: str,
    records: list[StageBaseline],
    git: GitState,
    provider_source: str,
    provider_error: str | None,
    models: list[ProviderModel] | None = None,
    evidence: dict[str, object] | None = None,
    mode: str = "shadow",
    learned: dict[str, object] | None = None,
) -> dict[str, object]:
    signals = analyze_task(prompt, records)
    baseline = recommend(signals)
    adaptive = adaptive_route(
        signals, baseline, evidence or {"by_tier": {}, "total_outcomes": 0}, models or [], mode
    )
    learned_preference = learned or {
        "preferred_tier": None,
        "confidence": "insufficient",
        "advisory_only": True,
        "effective_route_changed": False,
    }
    return {
        "signals": signals.to_dict(),
        "task_class": adaptive["task_class"],
        "candidate_tiers": baseline.candidate_tiers,
        "rule_hits": baseline.rule_hits,
        "recommendation": baseline.to_dict(),
        "baseline_recommendation": baseline.to_dict(),
        **adaptive,
        "learned_preference": learned_preference,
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
