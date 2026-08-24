from __future__ import annotations

import json
import subprocess
from pathlib import Path

from _pytest.monkeypatch import MonkeyPatch
from typer.testing import CliRunner

from cxo.cli import app
from cxo.config import ProjectPaths
from cxo.database import get_local_runs, initialize_database
from cxo.local_execution import refusal, run_local
from cxo.ollama_adapter import OllamaAdapter, OllamaError
from cxo.providers import ProviderModel
from cxo.routing import analyze_task, recommend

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


def configured(path: Path) -> None:
    paths = ProjectPaths(path)
    initialize_database(paths.db_path)
    paths.providers_path.write_text(
        json.dumps({"models": [{"provider_id": "ollama", "model_id": "qwen3:1.7b",
            "tier": "cheap-local", "enabled": True, "local": True, "coding_capable": False,
            "privacy": "local", "endpoint": "http://127.0.0.1:11434"}]}), encoding="utf-8"
    )


def test_loopback_only_and_refusals() -> None:
    try:
        OllamaAdapter("http://example.com:11434")
    except OllamaError as exc:
        assert exc.category == "unsafe_endpoint"
    else:
        raise AssertionError("remote endpoint was accepted")
    for prompt in (
        "Show the current CXO project status without modifying state.",
        "Edit `x.py` and add a test.",
        "Delete production credentials.",
        "Improve it somehow.",
    ):
        signals = analyze_task(prompt, [])
        assert refusal(recommend(signals), signals) is not None


def test_local_run_json_and_metadata_only(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    repo(tmp_path)
    configured(tmp_path)
    task = tmp_path / "task.md"
    raw_prompt = "Summarize this sentence in one bullet: CXO is local first."
    task.write_text(raw_prompt, encoding="utf-8")

    class FakeAdapter:
        def __init__(self, endpoint: str) -> None:
            self.endpoint = endpoint

        def generate(self, model: str, system: str, prompt: str) -> dict[str, object]:
            assert prompt == raw_prompt
            return {"response": "- CXO prioritizes local execution.", "done": True,
                    "prompt_eval_count": 10, "eval_count": 8}

    import cxo.cli as cli
    monkeypatch.setattr(cli, "OllamaAdapter", FakeAdapter)
    monkeypatch.setattr(
        cli, "_local_status_payload", lambda root: {"reachable": True, "model_available": True}
    )
    result = runner.invoke(app, ["local", "run", str(task), "--project", str(tmp_path), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["result_status"] == "ACCEPT"
    assert payload["ollama_called"] is True and payload["external_call_occurred"] is False
    rows = get_local_runs(ProjectPaths(tmp_path).db_path, tmp_path.name, 10)
    assert len(rows) == 1 and rows[0]["input_tokens"] == 10
    database_text = ProjectPaths(tmp_path).db_path.read_bytes()
    assert raw_prompt.encode() not in database_text
    assert b"CXO prioritizes" not in database_text


def test_forbidden_claim_is_review() -> None:
    provider = ProviderModel(provider_id="ollama", model_id="x", tier="cheap-local", local=True,
                             coding_capable=False, privacy="local", endpoint="http://127.0.0.1:11434")
    class FakeAdapter:
        def generate(self, model: str, system: str, prompt: str) -> dict[str, object]:
            return {"response": "I ran tests and they passed.", "done": True}
    decision = recommend(analyze_task("Summarize this safely.", []))
    result = run_local(FakeAdapter(), provider, "Summarize this safely.", decision)  # type: ignore[arg-type]
    assert result["result_status"] == "REVIEW"
