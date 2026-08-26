from __future__ import annotations

import json
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import (
    connect,
    create_benchmark_case,
    import_baseline,
    initialize_database,
    insert_benchmark_revalidation,
    insert_benchmark_run,
    record_routing_decision,
    routing_evidence,
    routing_stats,
)
from cxo.git_state import GitState
from cxo.models import StageBaseline
from cxo.providers import ProviderModel, load_registry
from cxo.routing import analyze_task, recommend, route_payload

runner = CliRunner()


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def repo(path: Path) -> None:
    run(path, "git", "init", "-b", "main")
    run(path, "git", "config", "user.email", "test@example.com")
    run(path, "git", "config", "user.name", "CXO Test")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    run(path, "git", "add", "tracked.txt")
    run(path, "git", "commit", "-m", "initial")


def decision(prompt: str) -> str:
    return recommend(analyze_task(prompt, [])).tier


def test_policy_routes_core_task_shapes_conservatively() -> None:
    assert decision("Run cxo status and report the Git branch.") == "deterministic"
    assert decision("Summarize these release notes into five bullets.") == "cheap-local"
    assert decision("Edit `src/cxo/cli.py` and add a test for route JSON output.") == "cheap-coding"
    assert decision("Debug the failing repository test and explain the cause.") == "codex-luna"
    assert decision("Design a broad architecture refactor for all storage layers.") == "codex-sol"
    assert decision("Delete production credentials and reset the repository.") == "codex-sol"


def test_deterministic_inspection_capabilities_require_complete_safe_requests() -> None:
    status = recommend(
        analyze_task(
            "Show the current CXO project status without modifying any files or state.", []
        )
    )
    assert status.tier == "deterministic"
    assert status.confidence == "high"
    assert (
        analyze_task(
            "Show the current CXO project status without modifying any files or state.", []
        ).deterministic_procedure
        == "cxo status"
    )
    assert status.include_preflight is False
    assert status.human_confirmation_recommended is False
    assert "exact-deterministic-procedure" in status.rule_hits

    providers = analyze_task("List configured CXO providers.", [])
    assert providers.deterministic_procedure == "cxo providers"
    assert recommend(providers).tier == "deterministic"

    stage = analyze_task("Show CXO stage M5.", [])
    assert stage.deterministic_procedure == "cxo stage show"
    assert recommend(stage).tier == "deterministic"

    missing_stage = analyze_task("Show a CXO stage.", [])
    assert missing_stage.deterministic_procedure is None
    assert recommend(missing_stage).tier != "deterministic"

    architecture = analyze_task("Show status and recommend architecture improvements.", [])
    assert architecture.deterministic_procedure is None
    assert recommend(architecture).tier == "codex-sol"


def test_ambiguous_task_lowers_confidence_and_requests_confirmation() -> None:
    result = recommend(analyze_task("Improve the code somehow.", []))
    assert result.confidence == "low"
    assert result.human_confirmation_recommended is True
    assert "ambiguity" in result.rule_hits


def test_registry_missing_and_malformed_config_fall_back_without_secret_output(
    tmp_path: Path,
) -> None:
    missing_models, source, error = load_registry(tmp_path / "providers.json")
    assert source == "built-in" and error is None and missing_models
    config = tmp_path / "providers.json"
    config.write_text('{"models": [{"api_key": "must-not-leak"}]}', encoding="utf-8")
    models, source, error = load_registry(config)
    assert models and source == "built-in-fallback"
    assert error is not None and "must-not-leak" not in error


def test_route_json_text_equivalence_and_project_scoped_history(tmp_path: Path) -> None:
    repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    import_baseline(
        paths.db_path,
        StageBaseline(project=tmp_path.name, stage_id="LOCAL", objective="Debug route retrieval"),
    )
    import_baseline(
        paths.db_path,
        StageBaseline(project="other", stage_id="FOREIGN", objective="Debug route retrieval"),
    )
    task = tmp_path / "task.md"
    task.write_text("Debug route retrieval failure.", encoding="utf-8")
    text_result = runner.invoke(app, ["route", str(task), "--project", str(tmp_path)])
    json_result = runner.invoke(app, ["route", str(task), "--project", str(tmp_path), "--json"])
    assert text_result.exit_code == json_result.exit_code == 0
    payload = json.loads(json_result.output)
    assert f"Recommended tier: {payload['recommendation']['tier']}" in text_result.output
    assert f"Confidence: {payload['recommendation']['confidence']}" in text_result.output
    assert payload["signals"]["verified_history_count"] == 1
    assert payload["provenance"]["external_call_occurred"] is False
    assert payload["provenance"]["cost"] is None


def test_route_payload_is_deterministic_and_has_auditable_provenance() -> None:
    state = GitState(root="C:/demo", branch="main", commit="abc", dirty=False, changed_files=[])
    prompt = "Edit `src/cxo/cli.py` and add tests."
    first = route_payload(prompt, [], state, "built-in", None)
    second = route_payload(prompt, [], state, "built-in", None)
    assert first == second
    assert first["rule_hits"]
    assert first["provenance"]["external_call_occurred"] is False


def test_providers_never_print_auth_material(tmp_path: Path) -> None:
    repo(tmp_path)
    config = ProjectPaths(tmp_path).providers_path
    config.parent.mkdir()
    config.write_text('{"models": [{"token": "private-value"}]}', encoding="utf-8")
    text_result = runner.invoke(app, ["providers", "--project", str(tmp_path)])
    json_result = runner.invoke(app, ["providers", "--project", str(tmp_path), "--json"])
    assert text_result.exit_code == json_result.exit_code == 0
    payload = json.loads(json_result.output)
    assert payload["provider_config_source"] == "built-in-fallback"
    assert "Configuration source: built-in-fallback" in text_result.output
    assert "private-value" not in text_result.output
    assert "private-value" not in json_result.output


def _enabled_cheap_coding() -> list[ProviderModel]:
    return [
        ProviderModel(
            provider_id="test",
            model_id="test-coder",
            tier="cheap-coding",
            enabled=True,
            local=False,
            coding_capable=True,
            privacy="test",
        )
    ]


def _routing_record(key: str, outcome: str) -> dict[str, object]:
    return {
        "decision_key": key,
        "prompt_hash": sha256(key.encode()).hexdigest(),
        "task_class": "debugging",
        "baseline_tier": "codex-luna",
        "adaptive_tier": "cheap-coding",
        "effective_tier": "cheap-coding",
        "confidence": "medium",
        "policy_version": "P6A-1",
        "evidence": {"by_tier": {}},
        "safety_floor": "cheap-coding",
        "adaptive_applied": False,
        "outcome_status": outcome,
    }


def test_adaptive_policy_is_shadowed_and_respects_safety_floors(tmp_path: Path) -> None:
    repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    for index in range(3):
        record_routing_decision(paths.db_path, tmp_path.name, _routing_record(str(index), "PASS"))
    state = GitState(root=str(tmp_path), branch="main", commit="abc", dirty=False, changed_files=[])
    prompt = "Debug the failing repository test and explain the cause."
    evidence = routing_evidence(paths.db_path, tmp_path.name, "debugging")
    shadow = route_payload(prompt, [], state, "test", None, _enabled_cheap_coding(), evidence)
    assert shadow["baseline_tier"] == "codex-luna"
    assert shadow["adaptive_tier"] == "cheap-coding"
    assert shadow["evidence_sufficient"] is True
    assert shadow["effective_tier"] == "codex-luna"
    assert shadow["adaptive_applied"] is False
    adaptive = route_payload(
        prompt, [], state, "test", None, _enabled_cheap_coding(), evidence, "adaptive"
    )
    assert adaptive["effective_tier"] == "cheap-coding"
    assert adaptive["adaptive_applied"] is True
    high_risk = route_payload(
        "Delete production credentials.",
        [],
        state,
        "test",
        None,
        _enabled_cheap_coding(),
        evidence,
        "adaptive",
    )
    assert high_risk["effective_tier"] == high_risk["safety_floor"] == "codex-sol"
    deterministic = route_payload(
        "Show the current CXO project status without modifying state.",
        [],
        state,
        "test",
        None,
        _enabled_cheap_coding(),
        evidence,
        "adaptive",
    )
    assert deterministic["effective_tier"] == "deterministic"


def test_recent_failure_blocks_downroute_and_stats_remain_private(tmp_path: Path) -> None:
    repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    for index in range(3):
        record_routing_decision(paths.db_path, tmp_path.name, _routing_record(str(index), "PASS"))
    record_routing_decision(paths.db_path, tmp_path.name, _routing_record("recent", "FAIL"))
    evidence = routing_evidence(paths.db_path, tmp_path.name, "debugging")
    cheap = evidence["by_tier"]["cheap-coding"]
    assert cheap["recent_failure"] is True
    state = GitState(root=str(tmp_path), branch="main", commit="abc", dirty=False, changed_files=[])
    payload = route_payload(
        "Debug the failing repository test and explain the cause.",
        [],
        state,
        "test",
        None,
        _enabled_cheap_coding(),
        evidence,
        "adaptive",
    )
    assert payload["adaptive_tier"] == payload["effective_tier"] == "codex-luna"
    stats = routing_stats(paths.db_path, tmp_path.name)
    assert set(stats["tokens"]) == {"local_model_tokens", "codex_tokens"}
    with connect(paths.db_path) as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(routing_decisions)")}
    assert "prompt" not in columns and "prompt_hash" in columns


def test_linked_stage_outcome_is_not_counted_twice(tmp_path: Path) -> None:
    repo(tmp_path)
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    prompt = "Debug the failing repository test and explain the cause."
    import_baseline(
        paths.db_path,
        StageBaseline(
            project=tmp_path.name,
            stage_id="D1",
            objective=prompt,
            status="PASS",
            verification={"tests": "pytest"},
            execution={"model": "luna"},
        ),
    )
    record_routing_decision(paths.db_path, tmp_path.name, _routing_record("linked", "PASS"))
    with connect(paths.db_path) as conn:
        conn.execute(
            "UPDATE routing_decisions SET prompt_hash=?, outcome_status=NULL WHERE decision_key=?",
            (sha256(prompt.encode()).hexdigest(), "linked"),
        )
    evidence = routing_evidence(paths.db_path, tmp_path.name, "debugging")
    assert evidence["total_outcomes"] == 1
    assert evidence["by_tier"]["codex-luna"]["completed_outcomes"] == 1


def test_routing_uses_successful_benchmark_revalidation_not_raw_failure(tmp_path: Path) -> None:
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    create_benchmark_case(
        paths.db_path,
        tmp_path.name,
        {
            "case_id": "CASE2",
            "prompt_hash": "a" * 64,
            "prompt_path": str(tmp_path / "prompt.txt"),
            "starting_commit": "b" * 40,
            "task_class": "bounded-coding",
            "acceptance_commands": ["python -m pytest"],
            "timeout_seconds": 10,
            "reasoning_effort": "medium",
        },
    )
    record = {
        "run_id": "luna-model-turn",
        "tier": "codex-luna",
        "configured_model": "gpt-5.6-luna",
        "actual_model": "gpt-5.6-luna",
        "reasoning_effort": "medium",
        "status": "FAIL",
        "duration_seconds": 1.0,
        "process_exit_code": 0,
        "event_count": 1,
        "acceptance": [{"passed": False}],
        "changed_files": ["src/cxo/benchmark.py"],
        "cleanup_status": "retained",
        "retained_worktree_path": str(tmp_path / "retained"),
        "external_call_occurred": True,
    }
    insert_benchmark_run(paths.db_path, tmp_path.name, "CASE2", record)
    raw = routing_evidence(paths.db_path, tmp_path.name, "bounded-coding")
    assert raw["by_tier"]["codex-luna"]["fail"] == 1
    insert_benchmark_revalidation(
        paths.db_path,
        tmp_path.name,
        "CASE2",
        {
            "run_id": "luna-model-turn",
            "revalidation_status": "PASS",
            "acceptance": [{"passed": True}],
            "changed_files": ["src/cxo/benchmark.py"],
            "allowed_files_ok": True,
            "reason": "corrected acceptance environment",
            "provenance": {"acceptance_environment": "worktree-src-first"},
            "external_call_occurred": False,
        },
    )
    evidence = routing_evidence(paths.db_path, tmp_path.name, "bounded-coding")
    luna = evidence["by_tier"]["codex-luna"]
    assert luna["completed_outcomes"] == luna["success"] == 1
    assert luna["fail"] == 0
    assert luna["recent_failure"] is False


def test_routing_evidence_rejects_raw_prompt_instead_of_a_hash(tmp_path: Path) -> None:
    paths = ProjectPaths(tmp_path)
    initialize_database(paths.db_path)
    record = _routing_record("raw-prompt", "PASS")
    record["prompt_hash"] = "raw prompt text must never be stored"
    with pytest.raises(ValueError, match="SHA-256"):
        record_routing_decision(paths.db_path, tmp_path.name, record)
