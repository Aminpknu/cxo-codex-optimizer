from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import cxo.benchmark as benchmark
import cxo.codex_launcher as launcher
from cxo.cli import _benchmark_payload
from cxo.config import ProjectPaths
from cxo.database import (
    benchmark_results,
    create_benchmark_case,
    get_benchmark_case,
    get_benchmark_run,
    initialize_database,
    insert_benchmark_revalidation,
    insert_benchmark_run,
)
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
    monkeypatch.setattr(
        benchmark,
        "codex_command",
        lambda arguments: ["codex", *arguments],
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


def test_acceptance_uses_worktree_cwd_and_src_first_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "detached"
    source = worktree / "src"
    source.mkdir(parents=True)
    monkeypatch.setenv("PYTHONPATH", "existing-one" + benchmark.os.pathsep + "existing-two")
    calls: list[dict[str, object]] = []

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        del args
        calls.append(kwargs)
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    results = benchmark._run_acceptance(worktree, ["python -m pytest"], 10)
    environment = calls[0]["env"]
    assert isinstance(environment, dict)
    assert calls[0]["cwd"] == worktree
    assert environment["PYTHONPATH"].split(benchmark.os.pathsep) == [
        str(source.resolve()),
        "existing-one",
        "existing-two",
    ]
    assert results[0]["environment"] == {
        "cwd": str(worktree),
        "worktree_src_prepend": str(source.resolve()),
        "inherited_pythonpath": True,
    }
    assert "existing-one" not in str(results)


def test_acceptance_worktree_package_cannot_be_shadowed_by_existing_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "detached"
    worktree_package = worktree / "src" / "cxo"
    competing_package = tmp_path / "competing" / "cxo"
    worktree_package.mkdir(parents=True)
    competing_package.mkdir(parents=True)
    (worktree_package / "__init__.py").write_text("", encoding="utf-8")
    (competing_package / "__init__.py").write_text("", encoding="utf-8")
    (worktree_package / "benchmark.py").write_text("MARKER = 'worktree'\n", encoding="utf-8")
    (competing_package / "benchmark.py").write_text("MARKER = 'competing'\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "competing"))
    results = benchmark._run_acceptance(
        worktree,
        [
            f'"{sys.executable}" -c '
            '"import cxo.benchmark; assert cxo.benchmark.MARKER == \'worktree\'"'
        ],
        10,
    )
    assert results[0]["passed"] is True


def _stored_run(worktree: Path, status: str = "FAIL") -> dict[str, object]:
    return {
        "run_id": "run-1",
        "tier": "codex-luna",
        "configured_model": "gpt-5.6-luna",
        "actual_model": "gpt-5.6-luna",
        "reasoning_effort": "medium",
        "status": status,
        "duration_seconds": 1.0,
        "process_exit_code": 0,
        "event_count": 2,
        "input_tokens": 11,
        "output_tokens": 7,
        "acceptance": [{"passed": False, "stderr_summary": "old environment"}],
        "changed_files": ["src/cxo/benchmark.py"],
        "diff_stat": "old stat",
        "cleanup_status": "retained",
        "retained_worktree_path": str(worktree),
        "external_call_occurred": True,
    }


def _case_record(tmp_path: Path) -> dict[str, object]:
    return {
        "case_id": "TINY",
        "prompt_hash": "a" * 64,
        "prompt_path": str(tmp_path / "private-prompt.txt"),
        "starting_commit": "b" * 40,
        "task_class": "bounded-coding",
        "acceptance_commands": ["python -m pytest"],
        "timeout_seconds": 10,
        "allowed_files": ["src/cxo/benchmark.py"],
        "reasoning_effort": "medium",
    }


def test_revalidation_supports_non_git_snapshot_and_preserves_raw_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "retained"
    changed_file = worktree / "src" / "cxo" / "benchmark.py"
    changed_file.parent.mkdir(parents=True)
    changed_file.write_text("token_work_proxy = 1\n", encoding="utf-8")
    assert not (worktree / ".git").exists()
    case = _case_record(tmp_path)
    run = _stored_run(worktree)
    monkeypatch.setattr(
        benchmark,
        "codex_command",
        lambda _: pytest.fail("revalidation must not launch Codex"),
    )
    monkeypatch.setattr(
        benchmark,
        "_git",
        lambda *args, **kwargs: pytest.fail("snapshot revalidation must not query Git"),
    )
    acceptance_cwds: list[Path] = []

    def acceptance(worktree: Path, commands: list[str], timeout: int) -> list[dict[str, object]]:
        del commands, timeout
        acceptance_cwds.append(worktree)
        return [{"passed": True}]

    monkeypatch.setattr(
        benchmark,
        "_run_acceptance",
        acceptance,
    )
    result = benchmark.revalidate_run(case, run)
    assert result["revalidation_status"] == "PASS"
    assert result["external_call_occurred"] is False
    assert acceptance_cwds == [worktree]
    assert result["changed_files"] == run["changed_files"]
    provenance = result["provenance"]
    assert isinstance(provenance, dict)
    assert provenance["snapshot_integrity"] == {
        "status": "PASS",
        "checked_changed_files": ["src/cxo/benchmark.py"],
        "missing_changed_files": [],
        "invalid_changed_files": [],
        "snapshot_git_required": False,
    }
    assert run["status"] == "FAIL"
    assert run["input_tokens"] == 11


def test_revalidation_also_supports_registered_worktree_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "retained"
    changed_file = worktree / "src" / "cxo" / "benchmark.py"
    changed_file.parent.mkdir(parents=True)
    changed_file.write_text("token_work_proxy = 1\n", encoding="utf-8")
    (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    monkeypatch.setattr(benchmark, "_run_acceptance", lambda *args: [{"passed": True}])
    result = benchmark.revalidate_run(_case_record(tmp_path), _stored_run(worktree))
    assert result["revalidation_status"] == "PASS"


def test_revalidation_fails_cleanly_for_missing_stored_snapshot_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "retained"
    worktree.mkdir()
    monkeypatch.setattr(benchmark, "_run_acceptance", lambda *args: [{"passed": True}])
    result = benchmark.revalidate_run(_case_record(tmp_path), _stored_run(worktree))
    assert result["revalidation_status"] == "FAIL"
    provenance = result["provenance"]
    assert isinstance(provenance, dict)
    integrity = provenance["snapshot_integrity"]
    assert isinstance(integrity, dict)
    assert integrity["missing_changed_files"] == ["src/cxo/benchmark.py"]


def test_successful_revalidation_effective_status_preserves_raw_history(tmp_path: Path) -> None:
    db_path = tmp_path / "cxo.sqlite"
    initialize_database(db_path)
    case = create_benchmark_case(db_path, "demo", _case_record(tmp_path))
    insert_benchmark_run(db_path, "demo", "TINY", _stored_run(tmp_path / "retained"))
    overlay = {
        "run_id": "run-1",
        "revalidation_status": "PASS",
        "acceptance": [{"passed": True}],
        "changed_files": ["src/cxo/benchmark.py"],
        "diff_stat": "new stat",
        "allowed_files_ok": True,
        "reason": "fixed environment",
        "provenance": {"acceptance_environment": "worktree-src-first"},
        "external_call_occurred": False,
    }
    insert_benchmark_revalidation(db_path, "demo", "TINY", overlay)
    row = get_benchmark_run(db_path, "demo", "TINY", "run-1")
    assert row is not None
    assert row["stored_status"] == "FAIL"
    assert row["effective_status"] == row["status"] == "PASS"
    assert row["revalidated"] is True
    assert row["acceptance"] == _stored_run(tmp_path / "retained")["acceptance"]
    assert row["revalidation"] == row["revalidations"][-1]
    payload = _benchmark_payload(case, benchmark_results(db_path, "demo", "TINY"))
    luna = payload["by_tier"]["codex-luna"]
    assert luna["successes"] == 1
    assert luna["failures"] == 0


def test_missing_retained_worktree_is_a_clean_revalidation_error(tmp_path: Path) -> None:
    with pytest.raises(
        benchmark.BenchmarkError, match="retained benchmark worktree is unavailable"
    ):
        benchmark.revalidate_run(_case_record(tmp_path), _stored_run(tmp_path / "missing"))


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
