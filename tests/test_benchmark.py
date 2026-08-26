from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import cxo.benchmark as benchmark
import cxo.codex_launcher as launcher
from cxo.cli import _benchmark_payload
from cxo.config import ProjectPaths
from cxo.database import create_benchmark_case, get_benchmark_case, initialize_database
from cxo.git_state import GitState


def test_case_metadata_is_frozen_and_prompt_stays_out_of_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "cxo.sqlite"
    initialize_database(db_path)
    prompt = "Implement the tiny bounded task."
    record = {
        "case_id": "TINY",
        "prompt_hash": benchmark.prompt_digest(prompt),
        "prompt_path": str(tmp_path / "prompt.txt"),
        "starting_commit": "a" * 40,
        "task_class": "bounded-coding",
        "acceptance_commands": ["python -m pytest"],
        "reasoning_effort": "medium",
    }
    created = create_benchmark_case(db_path, "demo", record)
    assert created["prompt_hash"] == benchmark.prompt_digest(prompt)
    assert get_benchmark_case(db_path, "demo", "TINY") is not None
    with pytest.raises(ValueError, match="different frozen metadata"):
        create_benchmark_case(db_path, "demo", {**record, "starting_commit": "b" * 40})
    assert prompt not in db_path.read_bytes().decode("latin-1")


def test_model_mapping_is_explicit_and_dry_run_never_calls_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ProjectPaths(tmp_path)
    benchmark.set_model_mapping(paths.benchmark_models_path, "codex-luna", "gpt-5.6-luna")
    assert benchmark.load_model_mappings(paths.benchmark_models_path) == {
        "codex-luna": "gpt-5.6-luna"
    }
    prompt_path = tmp_path / "prompt.txt"
    prompt = "Do not modify files. Reply exactly with: SAFE"
    prompt_path.write_text(prompt, encoding="utf-8")
    case = {
        "case_id": "SAFE",
        "prompt_hash": benchmark.prompt_digest(prompt),
        "prompt_path": str(prompt_path),
        "starting_commit": "a" * 40,
        "reasoning_effort": "low",
        "acceptance_commands": ["python -m pytest"],
        "timeout_seconds": 10,
    }
    monkeypatch.setattr(
        benchmark,
        "collect_git_state",
        lambda root: GitState(str(root), "main", "a" * 40, False, []),
    )
    monkeypatch.setattr(benchmark.subprocess, "run", lambda *args, **kwargs: pytest.fail("called"))
    payload = benchmark.run_case(tmp_path, paths, case, "codex-luna", "gpt-5.6-luna", dry_run=True)
    assert payload["external_call_occurred"] is False
    assert payload["dry_run"] is True
    assert payload["prompt_transport"] == "stdin"
    assert payload["prompt_argument"] == "-"
    assert payload["prompt_hash"] == benchmark.prompt_digest(prompt)
    assert payload["prompt_chars"] == len(prompt)


def test_missing_prompt_path_is_a_concise_benchmark_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        benchmark,
        "collect_git_state",
        lambda root: GitState(str(root), "main", "a" * 40, False, []),
    )
    case = {
        "case_id": "MALFORMED",
        "prompt_hash": "0" * 64,
        "starting_commit": "a" * 40,
        "reasoning_effort": "low",
        "acceptance_commands": ["python -m pytest"],
        "timeout_seconds": 10,
    }
    with pytest.raises(benchmark.BenchmarkError, match="missing frozen prompt_path"):
        benchmark.run_case(Path("."), ProjectPaths(Path(".")), case, "codex-luna", "model")


def test_windows_npm_shim_uses_a_narrow_cmd_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    def which(name: str) -> str | None:
        return r"C:\Users\demo\AppData\Roaming\npm\codex.cmd" if name == "codex.cmd" else None

    monkeypatch.setattr(launcher.shutil, "which", which)
    resolved = launcher.resolve_codex_executable(windows=True)
    assert resolved is not None and resolved.endswith("codex.cmd")
    prompt = 'Do not modify paths like `src/cxo`; inspect "quoted" punctuation, not files.'
    arguments = [
        "exec",
        "--model",
        "gpt-5.6-luna",
        "--config",
        "model_reasoning_effort=low",
        "-",
    ]
    command = launcher.codex_command(
        arguments,
        executable=resolved,
        windows=True,
    )
    assert command[:4] == ["cmd.exe", "/d", "/s", "/c"]
    # The single `/c` payload has no private prompt; stdin carries that exact text.
    assert command[4] == subprocess.list2cmdline([resolved, *arguments])
    assert prompt not in command[4]
    assert command[4].endswith(" -")


def test_cli_error_without_events_is_not_model_failure_evidence() -> None:
    payload = _benchmark_payload(
        {"case_id": "SAFE"},
        [
            {
                "tier": "codex-luna",
                "status": "CLI_ERROR",
                "actual_model": None,
                "event_count": 0,
                "model_run_evidence": False,
            }
        ],
    )
    by_tier = payload["by_tier"]
    assert isinstance(by_tier, dict)
    luna = by_tier["codex-luna"]
    assert isinstance(luna, dict)
    assert luna["attempts"] == 1
    assert luna["model_attempts"] == 0
    assert luna["failures"] == 0
    assert luna["infrastructure_errors"] == 1
    assert luna["success_rate"] is None


def test_missing_codex_is_a_clean_benchmark_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        benchmark,
        "codex_command",
        lambda _: (_ for _ in ()).throw(launcher.CodexLaunchError("missing")),
    )
    monkeypatch.setattr(
        benchmark,
        "collect_git_state",
        lambda root: GitState(str(root), "main", "a" * 40, False, []),
    )
    prompt_path = Path(__file__)
    prompt = prompt_path.read_text(encoding="utf-8")
    case = {
        "case_id": "SAFE",
        "prompt_hash": benchmark.prompt_digest(prompt),
        "prompt_path": str(prompt_path),
        "starting_commit": "a" * 40,
        "reasoning_effort": "low",
        "acceptance_commands": ["python -m pytest"],
        "timeout_seconds": 10,
    }
    with pytest.raises(benchmark.BenchmarkLaunchError, match="missing"):
        benchmark.run_case(Path("."), ProjectPaths(Path(".")), case, "codex-luna", "model")


def test_failed_windows_spawn_cleans_worktree_and_returns_no_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt_path = tmp_path / "prompt.txt"
    prompt_path.write_text("safe task", encoding="utf-8")
    case = {
        "case_id": "SAFE",
        "prompt_hash": benchmark.prompt_digest("safe task"),
        "prompt_path": str(prompt_path),
        "starting_commit": "a" * 40,
        "reasoning_effort": "medium",
        "acceptance_commands": ["git diff --quiet"],
        "timeout_seconds": 10,
    }
    cleaned: list[Path] = []
    monkeypatch.setattr(
        benchmark,
        "collect_git_state",
        lambda root: GitState(str(root), "main", "a" * 40, False, []),
    )
    monkeypatch.setattr(benchmark, "codex_command", lambda arguments: ["cmd.exe", *arguments])
    monkeypatch.setattr(
        benchmark,
        "_git",
        lambda cwd, *args, check=True: subprocess.CompletedProcess(
            ["git", *args], 0, "a" * 40 if args[:2] == ("rev-parse", "HEAD") else "", ""
        ),
    )

    def remove_worktree(root: Path, worktree: Path) -> tuple[str, None]:
        del root
        cleaned.append(worktree)
        return "removed", None

    monkeypatch.setattr(
        benchmark,
        "_safe_remove_worktree",
        remove_worktree,
    )
    monkeypatch.setattr(
        benchmark.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError()),
    )
    with pytest.raises(benchmark.BenchmarkLaunchError, match="Unable to start"):
        benchmark.run_case(tmp_path, ProjectPaths(tmp_path), case, "codex-luna", "gpt-5.6-luna")
    assert len(cleaned) == 1


def test_real_run_reports_its_unique_worktree_not_the_dry_run_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt_path = tmp_path / "prompt.txt"
    prompt = 'Do not modify (&) C:\\repo\\path; say "not" exactly.'
    prompt_path.write_text(prompt, encoding="utf-8")
    case = {
        "case_id": "SAFE",
        "prompt_hash": benchmark.prompt_digest(prompt),
        "prompt_path": str(prompt_path),
        "starting_commit": "a" * 40,
        "reasoning_effort": "medium",
        "acceptance_commands": ["git diff --quiet"],
        "timeout_seconds": 10,
    }
    monkeypatch.setattr(
        benchmark,
        "collect_git_state",
        lambda root: GitState(str(root), "main", "a" * 40, False, []),
    )
    monkeypatch.setattr(benchmark, "codex_command", lambda arguments: ["codex", *arguments])
    monkeypatch.setattr(
        benchmark,
        "_git",
        lambda cwd, *args, check=True: subprocess.CompletedProcess(
            ["git", *args], 0, "a" * 40 if args[:2] == ("rev-parse", "HEAD") else "", ""
        ),
    )
    monkeypatch.setattr(
        benchmark, "_safe_remove_worktree", lambda root, worktree: ("removed", None)
    )
    monkeypatch.setattr(
        benchmark,
        "_run_acceptance",
        lambda worktree, commands, timeout: [{"passed": True}],
    )
    captured: dict[str, object] = {}

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.update(kwargs)
        command = args[0]
        assert isinstance(command, list)
        assert command[-1] == "-"
        return subprocess.CompletedProcess(
            command,
            0,
            '{"type":"turn.completed","turn":{"id":"turn"},"usage":{"input_tokens":1}}\n',
            "",
        )

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    payload = benchmark.run_case(
        tmp_path, ProjectPaths(tmp_path), case, "codex-luna", "gpt-5.6-luna"
    )
    assert payload["dry_run"] is False
    assert payload["run_id"] in str(payload["worktree_path"])
    assert not str(payload["worktree_path"]).endswith("DRY-RUN")
    assert payload["cleanup_status"] == "removed"
    assert captured["input"] == prompt
    assert captured["text"] is True
    assert captured["encoding"] == "utf-8"
