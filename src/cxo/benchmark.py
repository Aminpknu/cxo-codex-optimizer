"""Explicit, isolated benchmark execution for calibrated Codex tier evidence.

The module deliberately owns no general execution path: callers must create a frozen
case and explicitly request an individual tier run.  Prompts and JSONL transcripts are
private files; SQLite receives only hashes and compact structured measurements.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import uuid4

from cxo.codex_launcher import CodexLaunchError, codex_command
from cxo.config import ProjectPaths
from cxo.exec_telemetry import TelemetryParseError, parse_exec_jsonl
from cxo.git_state import GitError, collect_git_state

BENCHMARK_POLICY_VERSION = "P7A"
Tier = Literal["codex-luna", "codex-terra", "codex-sol"]
VALID_TIERS: tuple[Tier, ...] = ("codex-luna", "codex-terra", "codex-sol")
VALID_EFFORTS = ("low", "medium", "high")


class BenchmarkError(ValueError):
    """A benchmark request is unsafe, incomplete, or cannot be prepared."""


class BenchmarkLaunchError(BenchmarkError):
    """Codex could not be started; no benchmark evidence may be persisted."""


def prompt_digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def load_model_mappings(path: Path) -> dict[str, str]:
    """Read credential-free tier mappings; malformed mappings are unavailable."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    mappings = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(mappings, dict):
        return {}
    return {
        tier: model
        for tier, model in mappings.items()
        if tier in VALID_TIERS and isinstance(model, str) and model.strip()
    }


def set_model_mapping(path: Path, tier: str, model: str) -> None:
    if tier not in VALID_TIERS:
        raise BenchmarkError(f"Unsupported benchmark tier: {tier}")
    if not model.strip():
        raise BenchmarkError("Concrete model ID must not be empty")
    mappings = load_model_mappings(path)
    mappings[tier] = model.strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"models": mappings}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def freeze_case_prompt(paths: ProjectPaths, case_id: str, prompt: str) -> Path:
    """Store one frozen prepared prompt under private CXO state and return its path."""
    if not case_id or any(
        char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
        for char in case_id
    ):
        raise BenchmarkError("case ID may contain only letters, numbers, '.', '_', and '-'")
    destination = paths.benchmark_cases_dir / case_id / "prompt.txt"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.read_text(encoding="utf-8") != prompt:
        raise BenchmarkError(
            "case prompt file already exists with different content; create a new case ID"
        )
    destination.write_text(prompt, encoding="utf-8")
    return destination


def benchmark_worktree_path(root: Path, case_id: str, run_id: str) -> Path:
    """Return an externally located, namespaced path CXO can safely remove later."""
    return root.parent / ".cxo-benchmark-worktrees" / root.name / case_id / run_id


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=False)
    if check and result.returncode != 0:
        raise BenchmarkError(result.stderr.strip() or result.stdout.strip() or "git command failed")
    return result


def _safe_remove_worktree(root: Path, worktree: Path) -> tuple[str, str | None]:
    """Ask Git to remove only the exact CXO-created worktree path."""
    expected_base = (root.parent / ".cxo-benchmark-worktrees" / root.name).resolve()
    try:
        worktree.resolve().relative_to(expected_base)
    except ValueError:
        return "retained", str(worktree)
    result = _git(root, "worktree", "remove", "--force", str(worktree), check=False)
    if result.returncode == 0 and not worktree.exists():
        return "removed", None
    return "retained", str(worktree)


def _summary(value: str | bytes | None, maximum: int = 500) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = (value or "").strip().replace("\x00", "")
    return text[:maximum]


def acceptance_environment(worktree: Path) -> tuple[dict[str, str], dict[str, object]]:
    """Build the isolated environment used only by deterministic acceptance.

    The worktree source directory must win over an editable installation from the
    checkout that launched CXO.  The compact provenance deliberately records no
    inherited environment values.
    """
    environment = os.environ.copy()
    source = (worktree / "src").resolve()
    provenance: dict[str, object] = {
        "cwd": str(worktree),
        "worktree_src_prepend": None,
        "inherited_pythonpath": "PYTHONPATH" in environment,
    }
    if source.is_dir():
        existing = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            f"{source}{os.pathsep}{existing}" if existing else str(source)
        )
        provenance["worktree_src_prepend"] = str(source)
    return environment, provenance


def _run_acceptance(
    worktree: Path, commands: list[str], timeout_seconds: int
) -> list[dict[str, object]]:
    environment, provenance = acceptance_environment(worktree)
    results: list[dict[str, object]] = []
    for command in commands:
        started = time.monotonic()
        try:
            result = subprocess.run(
                command,
                cwd=worktree,
                shell=True,
                text=True,
                capture_output=True,
                env=environment,
                timeout=timeout_seconds,
                check=False,
            )
            results.append(
                {
                    "command": command,
                    "exit_code": result.returncode,
                    "duration_seconds": time.monotonic() - started,
                    "stdout_summary": _summary(result.stdout),
                    "stderr_summary": _summary(result.stderr),
                    "passed": result.returncode == 0,
                    "environment": provenance,
                }
            )
        except subprocess.TimeoutExpired as exc:
            results.append(
                {
                    "command": command,
                    "exit_code": None,
                    "duration_seconds": time.monotonic() - started,
                    "stdout_summary": _summary(exc.stdout),
                    "stderr_summary": _summary(exc.stderr),
                    "passed": False,
                    "timeout": True,
                    "environment": provenance,
                }
            )
    return results


def _changed_files_and_policy(
    worktree: Path, allowed_value: object
) -> tuple[list[str], str, bool]:
    """Recompute the changed-file evidence against frozen allowed-file patterns."""
    changed = [
        line
        for line in _git(worktree, "status", "--porcelain=v1", "-uall").stdout.splitlines()
        if line
    ]
    changed_files = [line[3:].split(" -> ")[-1] for line in changed]
    diff_stat = _git(worktree, "diff", "--stat").stdout.strip()
    allowed = allowed_value if isinstance(allowed_value, list) else []
    if not all(isinstance(pattern, str) for pattern in allowed):
        raise BenchmarkError("case has invalid allowed-file patterns")
    allowed_ok = not allowed or all(
        any(fnmatch.fnmatch(path, pattern) for pattern in allowed) for path in changed_files
    )
    return changed_files, diff_stat, allowed_ok


def _stored_changed_files_and_policy(
    worktree: Path, run: dict[str, object], allowed_value: object
) -> tuple[list[str], bool, dict[str, object]]:
    """Validate immutable model-run paths against a retained filesystem snapshot.

    A cleanup-retained benchmark directory may no longer be registered as a Git
    worktree.  Revalidation therefore never asks Git about that directory: the
    stored changed-file list is the model-run provenance and only those paths are
    inspected in the snapshot.
    """
    changed_value = run.get("changed_files")
    if not isinstance(changed_value, list) or not all(
        isinstance(path, str) for path in changed_value
    ):
        raise BenchmarkError("benchmark run has invalid stored changed-file provenance")
    changed_files = list(changed_value)
    allowed = allowed_value if isinstance(allowed_value, list) else []
    if not all(isinstance(pattern, str) for pattern in allowed):
        raise BenchmarkError("case has invalid allowed-file patterns")
    allowed_ok = not allowed or all(
        any(fnmatch.fnmatch(path, pattern) for pattern in allowed) for path in changed_files
    )
    invalid_paths: list[str] = []
    missing_paths: list[str] = []
    for path in changed_files:
        relative = Path(path)
        if not path or relative.is_absolute() or ".." in relative.parts:
            invalid_paths.append(path)
        elif not (worktree / relative).exists():
            missing_paths.append(path)
    integrity_ok = not invalid_paths and not missing_paths
    return changed_files, allowed_ok, {
        "status": "PASS" if integrity_ok else "FAIL",
        "checked_changed_files": changed_files,
        "missing_changed_files": missing_paths,
        "invalid_changed_files": invalid_paths,
        "snapshot_git_required": False,
    }


def revalidate_run(case: dict[str, object], run: dict[str, object]) -> dict[str, object]:
    """Rerun only frozen local acceptance for a retained benchmark snapshot.

    This intentionally never resolves a Codex launcher or reads model mappings.
    """
    retained = run.get("retained_worktree_path")
    if not isinstance(retained, str) or not retained:
        raise BenchmarkError("benchmark run has no retained worktree to revalidate")
    worktree = Path(retained)
    if not worktree.is_dir():
        raise BenchmarkError(f"retained benchmark worktree is unavailable: {worktree}")
    commands_value = case.get("acceptance_commands")
    timeout = case.get("timeout_seconds")
    if not isinstance(commands_value, list) or not commands_value or not all(
        isinstance(command, str) for command in commands_value
    ):
        raise BenchmarkError("benchmark case needs at least one deterministic acceptance command")
    if not isinstance(timeout, int):
        raise BenchmarkError("case has invalid frozen timeout")
    changed_files, allowed_ok, integrity = _stored_changed_files_and_policy(
        worktree, run, case.get("allowed_files", [])
    )
    acceptance = _run_acceptance(worktree, commands_value, timeout)
    acceptance_ok = bool(acceptance) and all(bool(item["passed"]) for item in acceptance)
    integrity_ok = integrity["status"] == "PASS"
    return {
        "run_id": run["run_id"],
        "revalidation_status": "PASS" if integrity_ok and allowed_ok and acceptance_ok else "FAIL",
        "acceptance": acceptance,
        "changed_files": changed_files,
        "diff_stat": run.get("diff_stat"),
        "allowed_files_ok": allowed_ok,
        "reason": (
            "frozen deterministic acceptance rerun in retained benchmark snapshot"
            if integrity_ok
            else "retained benchmark snapshot does not match stored changed-file provenance"
        ),
        "provenance": {
            "worktree": str(worktree),
            "acceptance_environment": "worktree-src-first",
            "snapshot_integrity": integrity,
        },
        "external_call_occurred": False,
    }


def _actual_model_from_jsonl(path: Path) -> str | None:
    """Best-effort model metadata extraction without retaining event content."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    models: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        for candidate in (event.get("model"), event.get("model_id"), event.get("modelId")):
            if isinstance(candidate, str):
                models.add(candidate)
        turn = event.get("turn")
        if isinstance(turn, dict):
            for candidate in (turn.get("model"), turn.get("model_id"), turn.get("modelId")):
                if isinstance(candidate, str):
                    models.add(candidate)
    return next(iter(models)) if len(models) == 1 else None


def run_case(
    root: Path,
    paths: ProjectPaths,
    case: dict[str, object],
    tier: str,
    model: str,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """Run one fresh Codex benchmark in a detached disposable worktree.

    The dry-run branch deliberately creates no worktree, artifact, database row, or model call.
    """
    if tier not in VALID_TIERS:
        raise BenchmarkError(f"Unsupported benchmark tier: {tier}")
    if not model:
        raise BenchmarkError(f"Tier {tier} has no explicitly configured concrete Codex model")
    state = collect_git_state(root)
    if state.dirty:
        raise BenchmarkError("Main working tree must be clean before a benchmark run")
    starting_commit = str(case["starting_commit"])
    effort = str(case["reasoning_effort"])
    timeout = case.get("timeout_seconds")
    if not isinstance(timeout, int):
        raise BenchmarkError("case has invalid frozen timeout")
    if effort not in VALID_EFFORTS:
        raise BenchmarkError("case has invalid frozen reasoning effort")
    commands_value = case["acceptance_commands"]
    if not isinstance(commands_value, list) or not all(
        isinstance(command, str) for command in commands_value
    ):
        raise BenchmarkError("benchmark case needs at least one deterministic acceptance command")
    commands = commands_value
    if not commands:
        raise BenchmarkError("benchmark case needs at least one deterministic acceptance command")
    prompt_path_value = case.get("prompt_path")
    if not isinstance(prompt_path_value, str) or not prompt_path_value:
        raise BenchmarkError("benchmark case is missing frozen prompt_path")
    prompt_path = Path(prompt_path_value)
    try:
        prompt = prompt_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BenchmarkError(f"frozen benchmark prompt is unavailable: {prompt_path}") from exc
    if prompt_digest(prompt) != case["prompt_hash"]:
        raise BenchmarkError("frozen prompt hash does not match stored case metadata")
    codex_arguments = [
        "exec",
        "--json",
        "--ephemeral",
        "--sandbox",
        "workspace-write",
        "--model",
        model,
        "--config",
        f"model_reasoning_effort={effort}",
        "-",
    ]
    try:
        launcher = codex_command(codex_arguments)
    except CodexLaunchError as exc:
        raise BenchmarkLaunchError(str(exc)) from exc
    worktree = benchmark_worktree_path(root, str(case["case_id"]), "DRY-RUN")
    plan: dict[str, object] = {
        "case": case,
        "tier": tier,
        "configured_model": model,
        "starting_commit": starting_commit,
        "reasoning_effort": effort,
        "worktree_path": str(worktree),
        "real_run_worktree_template": str(
            benchmark_worktree_path(root, str(case["case_id"]), "<unique run ID>")
        ),
        "acceptance_commands": commands,
        "prompt_hash": case["prompt_hash"],
        "estimated_cost": None,
        "external_call_occurred": False,
        "codex_launcher": launcher,
        "prompt_transport": "stdin",
        "prompt_argument": "-",
        "prompt_chars": len(prompt),
        "prompt_bytes": len(prompt.encode("utf-8")),
        "dry_run": dry_run,
    }
    if dry_run:
        return plan

    run_id = str(uuid4())
    worktree = benchmark_worktree_path(root, str(case["case_id"]), run_id)
    plan = {**plan, "worktree_path": str(worktree)}
    artifact_dir = paths.benchmark_artifacts_dir / str(case["case_id"]) / run_id
    transcript_path = artifact_dir / "codex.jsonl"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    _git(root, "worktree", "add", "--detach", str(worktree), starting_commit)
    cleanup_status = "retained"
    retained_path: str | None = str(worktree)
    result: dict[str, object]
    try:
        actual_head = _git(worktree, "rev-parse", "HEAD").stdout.strip()
        if actual_head != starting_commit:
            raise BenchmarkError("isolated worktree HEAD does not equal frozen starting commit")
        started = time.monotonic()
        process_code: int | None = None
        timed_out = False
        try:
            execution = subprocess.run(
                launcher,
                cwd=worktree,
                input=prompt,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            process_code = execution.returncode
            transcript_path.write_text(execution.stdout or "", encoding="utf-8")
            process_stderr = _summary(execution.stderr)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            transcript_path.write_text(_summary(exc.stdout, 100000), encoding="utf-8")
            process_stderr = _summary(exc.stderr)
        except OSError as exc:
            raise BenchmarkLaunchError("Unable to start the local Codex CLI.") from exc
        duration = time.monotonic() - started
        try:
            telemetry = parse_exec_jsonl(transcript_path)
        except TelemetryParseError:
            telemetry = None
        ending_head = _git(worktree, "rev-parse", "HEAD").stdout.strip()
        changed_files, diff_stat, allowed_ok = _changed_files_and_policy(
            worktree, case.get("allowed_files", [])
        )
        acceptance = [] if timed_out else _run_acceptance(worktree, commands, timeout)
        acceptance_ok = bool(acceptance) and all(bool(item["passed"]) for item in acceptance)
        completed = telemetry is not None and telemetry.status == "SUCCESS"
        actual_model = _actual_model_from_jsonl(transcript_path)
        model_run_evidence = telemetry is not None and telemetry.event_count > 0
        if timed_out:
            status = "TIMEOUT" if model_run_evidence else "CLI_ERROR"
        elif process_code != 0 and not model_run_evidence:
            status = "CLI_ERROR"
        elif not completed and not model_run_evidence:
            status = "CLI_ERROR"
        elif ending_head != starting_commit:
            status = "ERROR"
        elif process_code != 0 or not completed:
            status = "FAIL"
        elif not allowed_ok or not acceptance_ok:
            status = "FAIL"
        else:
            status = "PASS"
        result = {
            **plan,
            "run_id": run_id,
            "status": status,
            "duration_seconds": duration,
            "process_exit_code": process_code,
            "process_stderr_summary": process_stderr,
            "actual_model": actual_model,
            "model_run_evidence": model_run_evidence,
            "event_count": telemetry.event_count if telemetry else 0,
            "input_tokens": telemetry.usage.input_tokens if telemetry else None,
            "cached_input_tokens": telemetry.usage.cached_input_tokens if telemetry else None,
            "cache_write_input_tokens": telemetry.usage.cache_write_input_tokens
            if telemetry
            else None,
            "output_tokens": telemetry.usage.output_tokens if telemetry else None,
            "reasoning_output_tokens": telemetry.usage.reasoning_output_tokens
            if telemetry
            else None,
            "acceptance": acceptance,
            "changed_files": changed_files,
            "diff_stat": diff_stat,
            "allowed_files_ok": allowed_ok,
            "external_call_occurred": True,
            "transcript_artifact": str(transcript_path),
            "credits": None,
        }
    except BenchmarkLaunchError:
        raise
    except (BenchmarkError, GitError) as exc:
        result = {
            **plan,
            "run_id": run_id,
            "status": "ERROR",
            "error": str(exc),
            "duration_seconds": None,
            "process_exit_code": None,
            "event_count": 0,
            "acceptance": [],
            "changed_files": [],
            "diff_stat": None,
            "external_call_occurred": False,
            "credits": None,
        }
    finally:
        cleanup_status, retained_path = _safe_remove_worktree(root, worktree)
    result["cleanup_status"] = cleanup_status
    result["retained_worktree_path"] = retained_path
    return result
