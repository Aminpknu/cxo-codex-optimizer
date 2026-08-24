from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import get_stage_baselines, import_baseline, initialize_database
from cxo.git_state import GitState
from cxo.models import StageBaseline
from cxo.preflight import MIN_STAGE_RELEVANCE, RankedStage, rank_stages, render_preflight

runner = CliRunner()


def run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def init_repo(path: Path) -> None:
    run(path, "git", "init", "-b", "main")
    run(path, "git", "config", "user.email", "test@example.com")
    run(path, "git", "config", "user.name", "CXO Test")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    run(path, "git", "add", "tracked.txt")
    run(path, "git", "commit", "-m", "initial")


def setup_cxo(path: Path) -> ProjectPaths:
    init_repo(path)
    paths = ProjectPaths(path)
    initialize_database(paths.db_path)
    return paths


def record(stage_id: str, objective: str, project: str = "demo", **kwargs: object) -> StageBaseline:
    return StageBaseline(project=project, stage_id=stage_id, objective=objective, **kwargs)


def test_relevance_is_deterministic_and_prefers_related_stage() -> None:
    prompt = "Implement deterministic preflight context ranking"
    related = record(
        "P3", "Implement deterministic preflight ranking", decisions=["Keep ranking lexical."]
    )
    unrelated = record("P1", "Create a colourful dashboard", decisions=["Use charts."])
    ranked_once = rank_stages(prompt, [unrelated, related], top_k=3)
    ranked_twice = rank_stages(prompt, [unrelated, related], top_k=3)
    assert [item.record.stage_id for item in ranked_once] == ["P3"]
    assert ranked_once == ranked_twice


def test_relevance_filters_weak_matches_and_applies_top_k_after_filtering() -> None:
    prompt = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda strong"
    strong_first = record("A", prompt)
    strong_second = record("B", "alpha beta gamma delta epsilon")
    weak = record("WEAK", "alpha")

    ranked = rank_stages(prompt, [weak, strong_second, strong_first], top_k=1)

    assert MIN_STAGE_RELEVANCE == 0.10
    assert [item.record.stage_id for item in ranked] == ["A"]
    assert all(item.record.stage_id != "WEAK" for item in ranked)


def test_stage_retrieval_is_scoped_to_current_project(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    prompt = "deterministic preflight project retrieval"
    import_baseline(paths.db_path, record("CURRENT", prompt, project=tmp_path.name))
    import_baseline(paths.db_path, record("FOREIGN", prompt, project="semifab-carbon-dispatch"))

    records = get_stage_baselines(paths.db_path, tmp_path.name)

    assert [record.stage_id for record in records] == ["CURRENT"]
    assert rank_stages(prompt, records, top_k=3)[0].record.stage_id == "CURRENT"


def test_preflight_writes_compact_context_and_respects_top_k(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "P2",
            "Implement deterministic lexical preflight",
            project=tmp_path.name,
            status="PASS",
            end_commit="verified-p2",
            decisions=["Use transparent lexical overlap."],
            failed_approaches=["Do not use embeddings."],
            open_questions=["Procedure authoring remains future work."],
        ),
    )
    import_baseline(
        paths.db_path,
        record("P1", "Implement lexical ranking for prompts", project=tmp_path.name, status="PASS"),
    )
    import_baseline(
        paths.db_path,
        record("OLD", "Design a dashboard", project=tmp_path.name, status="PASS"),
    )
    import_baseline(
        paths.db_path,
        record(
            "FOREIGN",
            "Implement deterministic lexical preflight ranking.",
            project="semifab-carbon-dispatch",
            status="PASS",
        ),
    )
    prompt = tmp_path / "next_prompt.md"
    original = "Implement deterministic lexical preflight ranking."
    prompt.write_text(original, encoding="utf-8")

    result = runner.invoke(
        app, ["preflight", str(prompt), "--project", str(tmp_path), "--top-k", "1"]
    )
    assert result.exit_code == 0, result.output
    assert "3 considered, 1 retrieved" in result.output
    latest = paths.preflights_dir / "latest.md"
    assert latest.exists()
    output = latest.read_text(encoding="utf-8")
    assert output.count(original) == 1
    assert "Use transparent lexical overlap." in output
    assert "Do not use embeddings." not in output
    assert "Procedure authoring remains future work." not in output
    assert "OLD" not in output
    assert "FOREIGN" not in output
    assert "## Procedures" not in output
    assert "### P2 (PASS)" in output
    assert "### P1 (PASS)" not in output


def test_distinctive_stage_history_concepts_outrank_generic_telemetry() -> None:
    prompt = (
        "`cxo stage show <STAGE_ID>` read-only detailed stage inspection imported telemetry "
        "project isolation"
    )
    records = [
        record("HISTORY_TELEMETRY", "Fix cxo stages to surface known imported telemetry"),
        record("HISTORY_COMMAND", "Implement a read-only cxo stages project history command"),
        record("GENERIC_ACCOUNT", "Implement a read-only account telemetry command"),
        record("GENERIC_JSON", "Implement per-run JSON telemetry"),
        record("GENERIC_DESKTOP", "Implement Desktop telemetry capture"),
    ]
    ranked = rank_stages(prompt, records, top_k=5)
    ids = [item.record.stage_id for item in ranked]
    assert "HISTORY_TELEMETRY" in ids
    assert "HISTORY_COMMAND" in ids
    assert "GENERIC_ACCOUNT" in ids
    assert ids.index("HISTORY_TELEMETRY") < ids.index("GENERIC_ACCOUNT")
    assert ids.index("HISTORY_COMMAND") < ids.index("GENERIC_ACCOUNT")
    assert [item.record.stage_id for item in rank_stages(prompt, records, top_k=2)] == ids[:2]


def test_render_enforces_history_budget_without_counting_verbatim_task() -> None:
    prompt = r"Keep literal \\n and <STAGE_ID> exactly."
    stages = rank_stages(
        prompt,
        [
            record(
                "B02",
                "Keep literal stage identifiers exactly",
                changed_files=["src/cxo/cli.py", "src/cxo/cli.py"],
                decisions=[
                    "Keep literal stage identifiers exactly",
                    " keep literal stage identifiers exactly ",
                ],
            )
        ],
        top_k=3,
    )
    state = GitState(root="C:/demo", branch="main", commit="abc", dirty=False, changed_files=[])
    output = render_preflight(prompt, state, stages, [], context_budget_chars=256)
    assert output.count(prompt) == 1
    assert "**Historical context:**" in output
    assert "`src/cxo/cli.py`" in output
    assert "## Open questions" not in output
    budget_line = next(
        line for line in output.splitlines() if line.startswith("**Historical context:**")
    )
    assert int(budget_line.split(":** ", 1)[1].split(" /", 1)[0]) <= 256
    assert render_preflight(prompt, state, stages, [], context_budget_chars=256) == output


def test_identical_historical_objective_does_not_duplicate_the_task() -> None:
    prompt = "Implement exact task fidelity."
    state = GitState(root="C:/demo", branch="main", commit="abc", dirty=False, changed_files=[])
    output = render_preflight(
        prompt,
        state,
        [RankedStage(record("S1", prompt), 1.0, ("exact",))],
        [],
    )
    assert output.count(prompt) == 1


def test_context_budget_validation_is_clear(tmp_path: Path) -> None:
    setup_cxo(tmp_path)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Implement deterministic preflight", encoding="utf-8")
    result = runner.invoke(
        app, ["preflight", str(prompt), "--project", str(tmp_path), "--context-budget-chars", "-1"]
    )
    assert result.exit_code != 0
    assert "context budget must be at least" in result.output


def test_preflight_rejects_missing_and_empty_prompt_files(tmp_path: Path) -> None:
    setup_cxo(tmp_path)
    missing = runner.invoke(
        app, ["preflight", str(tmp_path / "missing.md"), "--project", str(tmp_path)]
    )
    assert missing.exit_code != 0
    assert "Prompt file not found" in missing.output

    empty_path = tmp_path / "empty.md"
    empty_path.write_text(" \n", encoding="utf-8")
    empty = runner.invoke(app, ["preflight", str(empty_path), "--project", str(tmp_path)])
    assert empty.exit_code != 0
    assert "Prompt file is empty" in empty.output
