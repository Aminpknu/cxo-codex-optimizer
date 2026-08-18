from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import import_baseline, initialize_database
from cxo.models import StageBaseline
from cxo.preflight import rank_stages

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


def record(stage_id: str, objective: str, **kwargs: object) -> StageBaseline:
    return StageBaseline(project="demo", stage_id=stage_id, objective=objective, **kwargs)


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


def test_preflight_writes_compact_context_and_respects_top_k(tmp_path: Path) -> None:
    paths = setup_cxo(tmp_path)
    import_baseline(
        paths.db_path,
        record(
            "P2",
            "Implement deterministic lexical preflight",
            status="PASS",
            end_commit="verified-p2",
            decisions=["Use transparent lexical overlap."],
            failed_approaches=["Do not use embeddings."],
            open_questions=["Procedure authoring remains future work."],
        ),
    )
    import_baseline(
        paths.db_path,
        record("P1", "Implement lexical ranking for prompts", status="PASS"),
    )
    import_baseline(paths.db_path, record("OLD", "Design a dashboard", status="PASS"))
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
    assert original in output
    assert "Use transparent lexical overlap." in output
    assert "Do not use embeddings." in output
    assert "Procedure authoring remains future work." in output
    assert "OLD" not in output
    assert "No relevant established procedures recorded." in output
    assert "### P2 (PASS)" in output
    assert "### P1 (PASS)" not in output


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
