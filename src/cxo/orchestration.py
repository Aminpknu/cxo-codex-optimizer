"""Safe, deterministic planning for ``cxo run`` (P10).

This module connects existing routing, learning, and PF2 components.  It does
not invoke Codex, a cloud provider, or a local provider.
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from cxo.config import ProjectPaths, routing_mode
from cxo.database import (
    get_procedures,
    get_stage_baselines,
    insert_orchestration_run,
    routing_evidence,
)
from cxo.git_state import GitState, collect_git_state
from cxo.learning import build_learning, latest_learning, learned_preference
from cxo.preflight import rank_procedures, rank_stages, render_preflight, write_preflight
from cxo.providers import load_registry
from cxo.routing import analyze_task, route_payload, task_class

POLICY_VERSION = "P10-1"


def _disposition(route: dict[str, object], local_available: bool) -> tuple[str, str]:
    """Return the safe non-executing disposition and one concrete next action."""
    category = str(route["task_class"])
    effective = str(route["effective_tier"])
    if category == "deterministic-inspection":
        return "DETERMINISTIC_READY", "Run the exact known CXO procedure shown below."
    if category in {"high-risk", "architecture", "refactor"}:
        return "BLOCKED_BY_SAFETY", "Confirm scope, then use the prepared PF2 in Codex Desktop."
    if category == "ambiguous":
        return "PLAN_ONLY", "Clarify acceptance criteria before manual Codex execution."
    if effective == "cheap-local":
        if local_available:
            return "LOCAL_AVAILABLE", "Review the route, then rerun with --execute-local to opt in."
        return (
            "PROVIDER_UNAVAILABLE",
            "Configure a loopback-only local Ollama provider or use Codex manually.",
        )
    return "CODEX_PREPARED", "Paste the prepared PF2 preflight into Codex Desktop."


def _preflight_destination(paths: ProjectPaths, prompt_file: Path) -> Path:
    # A task hash makes retries deterministic and avoids timestamp-only collisions.
    suffix = sha256(str(prompt_file.resolve()).encode("utf-8")).hexdigest()[:12]
    return paths.preflights_dir / f"{prompt_file.stem}-{suffix}.md"


def plan_run(
    root: Path,
    prompt_file: Path,
    prompt: str,
    *,
    dry_run: bool,
) -> dict[str, object]:
    """Plan one run and persist only compact metadata when requested.

    PF2 is deliberately written only after all local planning succeeds, so a
    planning error cannot leave a partially persisted run row.
    """
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise ValueError("CXO is not initialized. Run `cxo init` first.")
    state: GitState = collect_git_state(root)
    records = get_stage_baselines(paths.db_path, root.name)
    models, source, config_error = load_registry(paths.providers_path)
    signals = analyze_task(prompt, records)
    category = task_class(signals)
    evidence = routing_evidence(paths.db_path, root.name, category)
    snapshot = latest_learning(paths.db_path, root.name) or build_learning(paths.db_path, root.name)
    baseline_effort = None
    # route_payload keeps the exact P6A policy outcome; learned data cannot change it.
    tentative = route_payload(
        prompt,
        records,
        state,
        source,
        config_error,
        models,
        evidence,
        routing_mode(paths.config_path),
    )
    recommendation = tentative["recommendation"]
    assert isinstance(recommendation, dict)
    effort_raw = recommendation.get("suggested_reasoning_effort")
    effort = str(effort_raw) if effort_raw is not None else baseline_effort
    learned = learned_preference(snapshot, category, effort)
    route = route_payload(
        prompt,
        records,
        state,
        source,
        config_error,
        models,
        evidence,
        routing_mode(paths.config_path),
        learned,
    )
    availability = route["provider_availability"]
    assert isinstance(availability, dict)
    cheap_local = availability.get("cheap-local", {})
    assert isinstance(cheap_local, dict)
    local_available = bool(cheap_local.get("available"))
    disposition, next_action = _disposition(route, local_available)
    preflight_path: str | None = None
    preflight_hash: str | None = None
    needs_preflight = bool(recommendation["include_preflight"]) and disposition in {
        "CODEX_PREPARED",
        "BLOCKED_BY_SAFETY",
        "PLAN_ONLY",
    }
    if needs_preflight and not dry_run:
        stages = rank_stages(prompt, records, top_k=3)
        procedures = rank_procedures(prompt, get_procedures(paths.db_path, root.name))
        rendered = render_preflight(prompt, state, stages, procedures)
        destination = _preflight_destination(paths, prompt_file)
        write_preflight(rendered, destination, paths.preflights_dir / "latest.md")
        preflight_path = str(destination)
        preflight_hash = sha256(rendered.encode("utf-8")).hexdigest()
    learned_summary = {
        "preferred_tier": learned.get("preferred_tier") if learned else None,
        "confidence": learned.get("confidence", "insufficient") if learned else "insufficient",
        "matched_cases": learned.get("matched_case_count", 0) if learned else 0,
        "advisory_only": True,
    }
    payload: dict[str, object] = {
        "run_id": str(uuid4()),
        "project": root.name,
        "task_hash": sha256(prompt.encode("utf-8")).hexdigest(),
        "task_class": route["task_class"],
        "reasoning_effort": effort,
        "baseline_tier": route["baseline_tier"],
        "adaptive_tier": route["adaptive_tier"],
        "effective_tier": route["effective_tier"],
        "safety_floor": route["safety_floor"],
        "learned_preference": learned_summary,
        "disposition": disposition,
        "provider_availability": availability,
        "effective_executable": route["effective_executable"],
        "preflight_required": needs_preflight,
        "preflight_path": preflight_path,
        "preflight_hash": preflight_hash,
        "external_call_occurred": False,
        "executed": False,
        "next_action": next_action,
        "deterministic_procedure": signals.deterministic_procedure,
        "completion_status": "UNKNOWN",
        "dry_run": dry_run,
        "persisted": False,
        "route": route,
        "policy_versions": {
            "orchestration": POLICY_VERSION,
            "routing": route["policy_version"],
            "learning": snapshot.get("policy_version"),
        },
    }
    if not dry_run:
        insert_orchestration_run(
            paths.db_path,
            root.name,
            {
                "run_id": payload["run_id"],
                "task_hash": payload["task_hash"],
                "task_class": payload["task_class"],
                "reasoning_effort": effort,
                "baseline_tier": payload["baseline_tier"],
                "adaptive_tier": payload["adaptive_tier"],
                "effective_tier": payload["effective_tier"],
                "safety_floor": payload["safety_floor"],
                "learned_preferred_tier": learned_summary["preferred_tier"],
                "learned_confidence": learned_summary["confidence"],
                "disposition": disposition,
                "provider_availability": availability,
                "effective_executable": payload["effective_executable"],
                "preflight_path": preflight_path,
                "preflight_hash": preflight_hash,
                "policy_versions": payload["policy_versions"],
                "provenance": {
                    "branch": state.branch,
                    "commit": state.commit,
                    "working_tree": "dirty" if state.dirty else "clean",
                    "provider_config_source": source,
                    "provider_config_error": config_error,
                },
            },
        )
        payload["persisted"] = True
    return payload


def compact_local_result(result: dict[str, object]) -> dict[str, object]:
    """Keep local telemetry separate and do not surface/store a model response here."""
    return {
        key: result.get(key)
        for key in (
            "run_id", "provider", "model", "route_tier", "result_status", "latency_seconds",
            "input_tokens", "output_tokens", "error_category", "external_call_occurred",
        )
    }
