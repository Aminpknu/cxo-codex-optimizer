from __future__ import annotations

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import import_baseline, initialize_database
from cxo.git_state import GitState
from cxo.models import StageBaseline
from cxo.providers import load_registry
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
