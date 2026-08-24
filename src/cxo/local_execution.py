"""Policy enforcement and metadata-only result handling for P5B local runs."""

from __future__ import annotations

from hashlib import sha256
from time import perf_counter
from typing import Literal
from uuid import uuid4

from cxo.ollama_adapter import OllamaAdapter, OllamaError
from cxo.providers import ProviderModel
from cxo.routing import RouteDecision, TaskSignals

LocalResultStatus = Literal["ACCEPT", "REVIEW", "FAIL"]
SYSTEM_INSTRUCTION = (
    "You are a local, non-coding drafting assistant. Answer only the user's bounded task. "
    "Do not claim to edit files, execute commands, run tests, access a repository, or use tools. "
    "Be concise and plainly state uncertainty."
)
FORBIDDEN_CLAIM_TERMS = (
    "i ran", "i executed", "i edited", "i modified", "i changed", "i created a file",
    "i deleted", "tests passed", "i ran tests", "i committed", "i pushed",
)


def selected_ollama(models: list[ProviderModel]) -> ProviderModel | None:
    return next(
        (model for model in models if model.provider_id == "ollama" and model.enabled
         and model.local and model.tier == "cheap-local" and not model.coding_capable
         and model.privacy == "local" and model.endpoint),
        None,
    )


def refusal(decision: RouteDecision, signals: TaskSignals) -> str | None:
    if decision.tier == "deterministic":
        return f"Use the exact deterministic procedure: {signals.deterministic_procedure}."
    if decision.tier == "cheap-coding":
        return "P5B does not execute cheap-coding tasks locally; escalate to cheap-coding/Codex."
    if decision.tier != "cheap-local":
        return f"Local execution refused; the recommended Codex tier is {decision.tier}."
    if (
        signals.high_risk_or_destructive_intent
        or signals.write_or_edit_intent
        or signals.code_or_repository_intent
    ):
        return "Local execution refused: this task has write, repository, or high-risk intent."
    if signals.ambiguity or decision.human_confirmation_recommended:
        return "Local execution refused: clarify the ambiguous task or escalate to Codex."
    return None


def run_local(
    adapter: OllamaAdapter, provider: ProviderModel, prompt: str, decision: RouteDecision
) -> dict[str, object]:
    """Make at most one local generation and return a response-bearing, persistence-safe payload."""
    started = perf_counter()
    output: dict[str, object] = {
        "run_id": str(uuid4()), "provider": "ollama", "model": provider.model_id,
        "route_tier": decision.tier, "route_confidence": decision.confidence,
        "prompt_hash": sha256(prompt.encode("utf-8")).hexdigest(), "external_call_occurred": False,
        "response": None, "result_status": "FAIL", "error_category": None,
        "input_tokens": None, "output_tokens": None, "load_duration_ns": None,
        "prompt_eval_duration_ns": None, "eval_duration_ns": None,
    }
    try:
        raw = adapter.generate(provider.model_id, SYSTEM_INSTRUCTION, prompt)
        response = str(raw["response"]).strip()
        output["response"] = response
        input_count = raw.get("prompt_eval_count")
        output_count = raw.get("eval_count")
        output["input_tokens"] = input_count if isinstance(input_count, int) else None
        output["output_tokens"] = output_count if isinstance(output_count, int) else None
        for key in ("load_duration_ns", "prompt_eval_duration_ns", "eval_duration_ns"):
            source = key.replace("_ns", "")
            output[key] = raw.get(source) if isinstance(raw.get(source), int) else None
        if not response:
            output["error_category"] = "empty_response"
        elif len(response) > 12_000:
            output["result_status"] = "REVIEW"
            output["error_category"] = "response_too_long"
        elif any(term in response.casefold() for term in FORBIDDEN_CLAIM_TERMS):
            output["result_status"] = "REVIEW"
            output["error_category"] = "forbidden_execution_claim"
        else:
            output["result_status"] = "ACCEPT"
    except OllamaError as exc:
        output["error_category"] = exc.category
        output["error"] = str(exc)
    output["latency_seconds"] = round(perf_counter() - started, 6)
    return output
