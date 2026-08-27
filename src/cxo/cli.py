from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from cxo import __version__
from cxo.app_server import AppServerClient, AppServerError
from cxo.benchmark import (
    BENCHMARK_POLICY_VERSION,
    BenchmarkError,
    freeze_case_prompt,
    load_model_mappings,
    revalidate_run,
    run_case,
    set_model_mapping,
)
from cxo.capture import begin_capture, finish_capture, safe_stage_name
from cxo.config import ProjectPaths, default_config_text, routing_mode
from cxo.database import (
    benchmark_results,
    compare_stage_details,
    counts,
    create_benchmark_case,
    get_benchmark_case,
    get_benchmark_run,
    get_local_runs,
    get_orchestration_run,
    get_orchestration_runs,
    get_procedures,
    get_stage_baseline,
    get_stage_baselines,
    get_stage_detail,
    get_stage_summaries,
    import_baseline,
    import_run_telemetry,
    initialize_database,
    insert_benchmark_revalidation,
    insert_benchmark_run,
    insert_local_run,
    record_routing_decision,
    routing_evidence,
    routing_stats,
    update_orchestration_run,
)
from cxo.desktop_telemetry import (
    DesktopThread,
    descendant_candidate_reason,
    desktop_threads,
    enrich_threads_from_rollouts,
    is_subagent_candidate,
    parse_desktop_rollout,
    rollout_thread_source,
    root_candidate_reason,
    select_root_thread,
)
from cxo.doctor import acquire_doctor_checks, doctor_ok
from cxo.exec_telemetry import TelemetryParseError, parse_exec_jsonl
from cxo.git_state import GitError, collect_git_state, ensure_local_exclude, find_repo_root
from cxo.handoff import write_handoff
from cxo.learning import (
    build_learning,
    latest_learning,
    learned_preference,
    learning_history,
    refresh_learning,
)
from cxo.local_execution import refusal, run_local, selected_ollama
from cxo.models import RunTelemetry, StageBaseline, StageStatus
from cxo.ollama_adapter import OllamaAdapter, OllamaError
from cxo.orchestration import compact_local_result, plan_run
from cxo.preflight import (
    DEFAULT_CONTEXT_BUDGET_CHARS,
    rank_procedures,
    rank_stages,
    render_preflight,
    validate_context_budget,
    write_preflight,
)
from cxo.providers import ProviderConfig, ProviderModel, default_provider_config_text, load_registry
from cxo.routing import analyze_task, provider_availability, recommend, route_payload, task_class
from cxo.stage_validation import validate_stage
from cxo.telemetry import (
    AccountTelemetry,
    format_reset_timestamp,
    format_unknown,
    parse_telemetry,
    remaining_percent,
    render_usage_json,
)

app = typer.Typer(help="CXO — Codex eXecution Optimizer")
baseline_app = typer.Typer(help="Phase-0 baseline commands")
capture_app = typer.Typer(help="Capture fresh staged Codex work")
telemetry_app = typer.Typer(help="Import and view measured Codex exec telemetry")
stage_app = typer.Typer(help="Inspect one stored CXO stage")
local_app = typer.Typer(help="Explicit, local-only non-coding Ollama execution")
routing_app = typer.Typer(help="Evidence-aware advisory routing inspection")
benchmark_app = typer.Typer(help="Explicit isolated Codex tier benchmark calibration")
benchmark_model_app = typer.Typer(help="Credential-free concrete Codex model mappings")
learning_app = typer.Typer(help="Deterministic advisory learning from verified outcomes")
app.add_typer(baseline_app, name="baseline")
app.add_typer(capture_app, name="capture")
app.add_typer(telemetry_app, name="telemetry")
app.add_typer(stage_app, name="stage")
app.add_typer(local_app, name="local")
app.add_typer(routing_app, name="routing")
app.add_typer(benchmark_app, name="benchmark")
benchmark_app.add_typer(benchmark_model_app, name="model")
app.add_typer(learning_app, name="learning")
console = Console()


def _resolve_root(path: Path) -> Path:
    try:
        return find_repo_root(path.resolve())
    except GitError:
        return path.resolve()


@app.command()
def version() -> None:
    """Print the CXO version."""
    typer.echo(__version__)


@app.command()
def doctor(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Check the local CXO/Codex environment without changing it."""
    root, checks = acquire_doctor_checks(path)
    ok = doctor_ok(checks)
    payload = {
        "project_root": str(root),
        "ok": ok,
        "checks": [check.to_dict() for check in checks],
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
    else:
        status_colors = {"PASS": "green", "WARN": "yellow", "FAIL": "red"}
        table = Table(title="CXO Doctor")
        table.add_column("Check")
        table.add_column("Status")
        table.add_column("Detail")
        table.add_column("Hint")
        for check in checks:
            status = f"[{status_colors[check.status]}]{check.status}[/]"
            table.add_row(check.name, status, check.detail, check.hint or "")
        console.print(table)
        console.print("Mandatory failures cause a non-zero exit; WARN checks are advisory.")
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def init(
    path: Path = typer.Argument(Path("."), help="Project directory"),
    force: bool = typer.Option(False, "--force", help="Replace CXO config if it already exists"),
) -> None:
    """Initialize local CXO state for a project."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    paths.cxo_dir.mkdir(parents=True, exist_ok=True)
    for directory in (
        paths.stages_dir,
        paths.handoffs_dir,
        paths.preflights_dir,
        paths.procedures_dir,
        paths.prompts_dir,
        paths.reports_dir,
        paths.baseline_dir,
        paths.benchmark_cases_dir,
        paths.benchmark_artifacts_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    if force or not paths.config_path.exists():
        paths.config_path.write_text(default_config_text(root.name), encoding="utf-8")
    if force or not paths.providers_path.exists():
        paths.providers_path.write_text(default_provider_config_text(), encoding="utf-8")

    initialize_database(paths.db_path)
    try:
        ensure_local_exclude(root)
    except GitError:
        pass
    console.print(f"[green]Initialized CXO[/green] at {paths.cxo_dir}")
    console.print(
        "Privacy mode: [bold]private[/bold]; third-party cloud providers: [bold]off[/bold]"
    )


@app.command()
def status(
    path: Path = typer.Argument(Path("."), help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Show Git state and CXO baseline counts."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    try:
        git_state = collect_git_state(root)
        git_payload: dict[str, object] = git_state.to_dict()
    except GitError as exc:
        git_payload = {"error": str(exc), "root": str(root)}

    db_counts = counts(paths.db_path)
    payload = {
        "project_root": str(root),
        "initialized": paths.db_path.exists(),
        "git": git_payload,
        "database": db_counts,
    }

    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return

    table = Table(title="CXO Project Status")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Project", root.name)
    table.add_row("CXO initialized", "yes" if paths.db_path.exists() else "no")
    if "error" not in git_payload:
        table.add_row("Branch", str(git_payload.get("branch") or "(detached/unborn)"))
        table.add_row("Commit", str(git_payload.get("commit") or "(none)"))
        table.add_row("Working tree", "dirty" if git_payload.get("dirty") else "clean")
        changed_files = git_payload.get("changed_files")
        changed_files_count = len(changed_files) if isinstance(changed_files, list) else 0
        table.add_row("Changed files", str(changed_files_count))
    else:
        table.add_row("Git", f"unavailable: {git_payload['error']}")
    table.add_row("Baseline stages", str(db_counts["stages"]))
    table.add_row("Runs", str(db_counts["runs"]))
    table.add_row("Procedures", str(db_counts["procedures"]))
    console.print(table)


def _terminal_objective(objective: str, maximum: int = 72) -> str:
    """Flatten and truncate a stored objective without splitting terminal output."""
    compact = " ".join(objective.split())
    return compact if len(compact) <= maximum else f"{compact[: maximum - 1]}…"


def _unknown(value: object | None) -> str:
    return "unknown" if value is None else str(value)


def _detail_items(items: list[str]) -> str:
    return "; ".join(items) if items else "unknown"


def _render_stage_detail_text(payload: dict[str, object]) -> None:
    """Render the one acquired stage-detail payload without additional data access."""
    verification = payload["verification"]
    execution = payload["execution"]
    usage = payload["usage"]
    assert isinstance(verification, dict)
    assert isinstance(execution, dict)
    assert isinstance(usage, dict)
    console.print(f"CXO Stage: {payload['stage_id']}")
    console.print(f"Status: {_unknown(payload['status'])}")
    console.print(f"Objective: {_unknown(payload['objective'])}")
    console.print(f"Verification/tests: {_unknown(verification['tests'])}")
    quality_gates = verification["quality_gates"]
    assert isinstance(quality_gates, list)
    console.print(f"Quality gates: {_detail_items([str(item) for item in quality_gates])}")
    console.print(f"Start commit: {_unknown(payload['start_commit'])}")
    console.print(f"End commit: {_unknown(payload['end_commit'])}")
    changed_files = payload["changed_files"]
    assert isinstance(changed_files, list)
    changed_count = _unknown(payload["changed_files_count"])
    changed_files_text = _detail_items([str(item) for item in changed_files])
    console.print(f"Changed files ({changed_count}): {changed_files_text}")
    for label, key in (
        ("Decisions", "decisions"),
        ("Failed approaches", "failed_approaches"),
        ("Open questions", "open_questions"),
    ):
        items = payload[key]
        assert isinstance(items, list)
        console.print(f"{label}: {_detail_items([str(item) for item in items])}")
    console.print(f"Execution model: {_unknown(execution['model'])}")
    console.print(f"Reasoning effort: {_unknown(execution['reasoning'])}")
    console.print(f"Retries: {_unknown(execution['retries'])}")
    console.print(f"Input tokens: {_unknown(usage['input_tokens'])}")
    console.print(f"Cached input tokens: {_unknown(usage['cached_input_tokens'])}")
    console.print(f"Output tokens: {_unknown(usage['output_tokens'])}")
    console.print(f"Reasoning-output tokens: {_unknown(usage['reasoning_output_tokens'])}")
    console.print(f"Credits: {_unknown(usage['credits'])}")
    measured = bool(payload["measured_telemetry"])
    console.print(f"Measured/imported telemetry: {'yes' if measured else 'no'}")
    imported = payload["imported_telemetry"]
    assert isinstance(imported, list)
    summary = [
        f"{_unknown(item.get('source'))} ({item.get('source_path', 'unknown')}): "
        f"status={_unknown(item.get('status'))}; events={_unknown(item.get('event_count'))}"
        for item in imported
        if isinstance(item, dict)
    ]
    console.print(f"Imported telemetry summary: {_detail_items(summary)}")
    console.print(f"Stage provenance/source note: {_unknown(payload['source_note'])}")


def _comparison_value(summary: dict[str, object]) -> str:
    """Format a same/different/unknown comparison fact for terminal output."""
    relation = str(summary["relationship"])
    left = _unknown(summary["left"])
    right = _unknown(summary["right"])
    return f"{relation} ({left} -> {right})"


def _render_compared_stage_text(label: str, payload: dict[str, object]) -> None:
    """Render comparison-stage evidence without another database read."""
    verification = payload["verification"]
    execution = payload["execution"]
    usage = payload["usage"]
    changed_files = payload["changed_files"]
    assert isinstance(verification, dict)
    assert isinstance(execution, dict)
    assert isinstance(usage, dict)
    assert isinstance(changed_files, list)
    console.print(f"{label} stage: {payload['stage_id']} ({_unknown(payload['status'])})")
    console.print(f"  Objective: {_unknown(payload['objective'])}")
    console.print(
        f"  Commits: {_unknown(payload['start_commit'])} -> {_unknown(payload['end_commit'])}"
    )
    console.print(f"  Changed files: {_detail_items([str(item) for item in changed_files])}")
    console.print(f"  Verification/tests: {_unknown(verification['tests'])}")
    console.print(
        f"  Execution: model={_unknown(execution['model'])}; "
        f"reasoning={_unknown(execution['reasoning'])}; retries={_unknown(execution['retries'])}"
    )
    console.print(
        f"  Tokens: input={_unknown(usage['input_tokens'])}; "
        f"cached input={_unknown(usage['cached_input_tokens'])}; "
        f"reasoning output={_unknown(usage['reasoning_output_tokens'])}; "
        f"output={_unknown(usage['output_tokens'])}; credits={_unknown(usage['credits'])}"
    )
    console.print(
        f"  Measured/imported telemetry: {'yes' if bool(payload['measured_telemetry']) else 'no'}"
    )


def _render_stage_comparison_text(payload: dict[str, object]) -> None:
    """Render one already-acquired comparison payload."""
    left = payload["left"]
    right = payload["right"]
    comparison = payload["comparison"]
    assert isinstance(left, dict)
    assert isinstance(right, dict)
    assert isinstance(comparison, dict)
    console.print(f"CXO Stage Comparison: {left['stage_id']} vs {right['stage_id']}")
    for label, key in (
        ("Status", "status"),
        ("Model", "model"),
        ("Reasoning", "reasoning"),
        ("Tests", "tests"),
    ):
        summary = comparison[key]
        assert isinstance(summary, dict)
        console.print(f"{label}: {_comparison_value(summary)}")
    files = comparison["changed_files"]
    deltas = comparison["token_deltas"]
    assert isinstance(files, dict)
    assert isinstance(deltas, dict)
    console.print(
        f"Changed-file overlap: {_detail_items([str(item) for item in files['overlap']])}"
    )
    console.print(
        f"Files only in left: {_detail_items([str(item) for item in files['left_only']])}"
    )
    console.print(
        f"Files only in right: {_detail_items([str(item) for item in files['right_only']])}"
    )
    console.print("Token deltas (right minus left):")
    for label, key in (
        ("Input", "input_tokens"),
        ("Cached input", "cached_input_tokens"),
        ("Reasoning output", "reasoning_output_tokens"),
        ("Output", "output_tokens"),
    ):
        console.print(f"  {label}: {_unknown(deltas[key])}")
    _render_compared_stage_text("Left", left)
    _render_compared_stage_text("Right", right)


@stage_app.command("show")
def stage_show(
    stage_id: str = typer.Argument(..., help="Stored CXO stage ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Show one stored stage without changing project evidence or contacting Codex."""
    root = _resolve_root(path)
    detail = get_stage_detail(ProjectPaths(root).db_path, stage_id, root.name)
    if detail is None:
        raise typer.BadParameter(f"No stored stage found for this project: {stage_id}")
    payload = detail.to_dict()
    if json_output:
        typer.echo(json.dumps({"project_root": str(root), "stage": payload}, indent=2))
        return
    _render_stage_detail_text(payload)


def _render_stage_validation_text(payload: dict[str, object]) -> None:
    """Render an already-acquired validation result."""
    console.print(f"CXO Stage Validation: {payload['stage_id']}")
    console.print(f"Overall result: {payload['result']}")
    table = Table(title="Checks")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Scope")
    table.add_column("Detail")
    colors = {"PASS": "green", "WARN": "yellow", "FAIL": "red"}
    checks = payload["checks"]
    assert isinstance(checks, list)
    for check in checks:
        assert isinstance(check, dict)
        status = str(check["status"])
        table.add_row(
            str(check["name"]),
            f"[{colors[status]}]{status}[/]",
            "mandatory" if check["mandatory"] else "advisory",
            str(check["detail"]),
        )
    console.print(table)
    console.print("Mandatory failures cause FAIL and a non-zero exit; advisory WARN checks do not.")


@stage_app.command("validate")
def stage_validate(
    stage_id: str = typer.Argument(..., help="Stored CXO stage ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Audit one stored stage without migrations, evidence changes, or Codex access."""
    root = _resolve_root(path)
    payload = validate_stage(ProjectPaths(root).db_path, stage_id, root.name)
    if payload is None:
        raise typer.BadParameter(f"No stored stage found for this project: {stage_id}")
    if json_output:
        typer.echo(json.dumps({"project_root": str(root), **payload}, indent=2))
    else:
        _render_stage_validation_text(payload)
    if payload["result"] == "FAIL":
        raise typer.Exit(code=1)


@stage_app.command("compare")
def stage_compare(
    left_stage_id: str = typer.Argument(..., help="Left stored CXO stage ID"),
    right_stage_id: str = typer.Argument(..., help="Right stored CXO stage ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Compare two stored stages without changing evidence or contacting Codex."""
    root = _resolve_root(path)
    db_path = ProjectPaths(root).db_path
    left = get_stage_detail(db_path, left_stage_id, root.name)
    right = get_stage_detail(db_path, right_stage_id, root.name)
    missing = [
        f"{label} stage {stage_id}"
        for label, stage_id, detail in (
            ("left", left_stage_id, left),
            ("right", right_stage_id, right),
        )
        if detail is None
    ]
    if missing:
        raise typer.BadParameter("No stored stage found for this project: " + "; ".join(missing))
    assert left is not None
    assert right is not None
    comparison = compare_stage_details(left, right)
    payload = {"project_root": str(root), **comparison}
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    _render_stage_comparison_text(comparison)


@app.command()
def stages(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    limit: int = typer.Option(20, "--limit", min=1, help="Maximum stages to show"),
    status: str | None = typer.Option(None, "--status", help="Filter to PASS or FAIL"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """List stored CXO stages for one project without changing project evidence."""
    normalized_status = status.upper() if status is not None else None
    if normalized_status not in {None, "PASS", "FAIL"}:
        raise typer.BadParameter("status must be PASS or FAIL", param_hint="--status")
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    records = get_stage_summaries(paths.db_path, root.name, status=normalized_status, limit=limit)
    if json_output:
        typer.echo(
            json.dumps(
                {"project_root": str(root), "stages": [record.to_dict() for record in records]},
                indent=2,
            )
        )
        return
    if not records:
        console.print("No stored CXO stages for this project.")
        return
    console.print("CXO Stage History (newest first)")
    for record in records:
        console.print(
            f"{record.stage_id} ({record.status}): {_terminal_objective(record.objective)}"
        )
        console.print(
            f"  commits: {_unknown(record.start_commit)} -> {_unknown(record.end_commit)}"
        )
        console.print(
            f"  execution: model={_unknown(record.model)}; reasoning={_unknown(record.reasoning)}"
        )
        console.print(
            f"  tokens: input={_unknown(record.input_tokens)}; "
            f"cached_input={_unknown(record.cached_input_tokens)}; "
            f"output={_unknown(record.output_tokens)}"
        )
        console.print(f"  measured telemetry: {'yes' if record.measured_telemetry else 'no'}")


def _acquire_usage_telemetry() -> AccountTelemetry:
    """Acquire once so text and JSON render exactly the same telemetry object."""
    try:
        with AppServerClient() as client:
            rate_limits, account_usage = client.read_account_telemetry()
    except AppServerError as exc:
        raise typer.BadParameter(str(exc)) from exc
    return parse_telemetry(rate_limits, account_usage)


def _render_usage_text(telemetry: AccountTelemetry) -> None:
    table = Table(title="CXO Codex Account Usage")
    table.add_column("Bucket")
    table.add_column("Used")
    table.add_column("Remaining")
    table.add_column("Window")
    table.add_column("Resets (local)")
    table.add_column("Reached")
    if telemetry.rate_limits:
        for bucket in telemetry.rate_limits:
            if bucket.bucket_id and bucket.name:
                label = f"{bucket.bucket_id} ({bucket.name})"
            else:
                label = bucket.bucket_id or bucket.name or "unknown"
            used = "unknown" if bucket.used_percent is None else f"{bucket.used_percent:g}%"
            remaining = remaining_percent(bucket.used_percent)
            remaining_text = "unknown" if remaining is None else f"{remaining:g}%"
            table.add_row(
                label,
                used,
                remaining_text,
                format_unknown(bucket.window_duration),
                format_reset_timestamp(bucket.resets_at),
                format_unknown(bucket.reached),
            )
    else:
        table.add_row("unknown", "unknown", "unknown", "unknown", "unknown", "unknown")
    console.print(table)
    console.print("Account usage summary:")
    console.print_json(json.dumps(telemetry.usage, default=str))
    console.print(
        "Note: quota percentages are not exact token cost and this command does not consume "
        "reset credits."
    )


@app.command()
def usage(
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Read current account telemetry through the local Codex App Server only."""
    telemetry = _acquire_usage_telemetry()
    if json_output:
        typer.echo(render_usage_json(telemetry))
        return
    _render_usage_text(telemetry)


@telemetry_app.command("import")
def telemetry_import(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    stage: str = typer.Option(..., "--stage", help="Stored CXO stage ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Import structured telemetry from a completed ``codex exec --json`` artifact."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    initialize_database(paths.db_path)
    try:
        telemetry = parse_exec_jsonl(file)
        import_run_telemetry(paths.db_path, root.name, stage, telemetry)
    except TelemetryParseError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except KeyError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"[green]Imported CXO telemetry[/green] for {stage}")
    console.print(f"Events: {telemetry.event_count}; status: {telemetry.status}")
    console.print(
        "Completed-turn token fields are summed once per unique turn; credits are not inferred."
    )


@telemetry_app.command("show")
def telemetry_show(
    stage: str = typer.Option(..., "--stage", help="Stored CXO stage ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Show structured telemetry already attached to a stored CXO stage."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    record = get_stage_baseline(paths.db_path, stage, root.name)
    if record is None:
        raise typer.BadParameter(f"No stored stage found for: {stage}")
    table = Table(title=f"CXO Telemetry: {stage}")
    table.add_column("Source")
    table.add_column("Status")
    table.add_column("Events")
    table.add_column("Input / cached / output / reasoning")
    if not record.telemetry_runs:
        table.add_row("unknown", "unknown", "unknown", "unknown")
    for run in record.telemetry_runs:
        table.add_row(
            run.source_path,
            run.status,
            str(run.event_count),
            " / ".join(
                str(value) if value is not None else "unknown"
                for value in (
                    run.usage.input_tokens,
                    run.usage.cached_input_tokens,
                    run.usage.output_tokens,
                    run.usage.reasoning_output_tokens,
                )
            ),
        )
    console.print(table)
    for run in record.telemetry_runs:
        if run.source == "Desktop/vscode":
            transitions = (
                ", ".join(
                    f"{model or 'unknown'}/{effort or 'unknown'}"
                    for model, effort in run.model_effort_transitions
                )
                or "unknown"
            )
            console.print(
                f"Desktop/vscode root/subagent={run.role or 'unknown'}; thread={run.thread_id or 'unknown'}; "
                f"parent={run.parent_thread_id or 'unknown'}; window={run.started_at or 'unknown'}..{run.ended_at or 'unknown'}; "
                f"model/effort={transitions}; cache-write input={run.usage.cache_write_input_tokens if run.usage.cache_write_input_tokens is not None else 'unknown'}; credits=unknown"
            )
    desktop_runs = [run for run in record.telemetry_runs if run.source == "Desktop/vscode"]
    if desktop_runs:
        fields = (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        )

        def totals(role: str | None) -> str:
            selected = [run for run in desktop_runs if role is None or run.role == role]
            values: list[str] = []
            for field in fields:
                numbers = [getattr(run.usage, field) for run in selected]
                total = sum(number for number in numbers if number is not None)
                values.append(
                    f"{field}={total if len(numbers) == sum(number is not None for number in numbers) else 'unknown'}"
                )
            return ", ".join(values)

        console.print(f"Desktop root usage: {totals('root')}")
        console.print(f"Desktop descendant usage: {totals('subagent')}")
        console.print(f"Desktop total stage usage: {totals(None)}; credits=unknown")


@telemetry_app.command("desktop")
def telemetry_desktop(
    stage: str = typer.Option(..., "--stage"),
    thread_id: str | None = typer.Option(None, "--thread-id"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    path: Path = typer.Option(Path("."), "--project"),
) -> None:
    """Read Desktop rollout token metadata; never resume or start a Codex thread."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    record = get_stage_baseline(paths.db_path, stage, root.name)
    if record is None:
        raise typer.BadParameter(f"No stored stage found for: {stage}")
    if not record.capture_started_at or not record.capture_finished_at:
        raise typer.BadParameter("Stage has no complete trustworthy capture window.")
    try:
        with AppServerClient() as client:
            raw = client.list_project_threads(str(root))
    except AppServerError as exc:
        raise typer.BadParameter(str(exc)) from exc
    data = raw.get("data", []) if isinstance(raw, dict) else []
    threads = enrich_threads_from_rollouts(desktop_threads(data, str(root)))
    root_diagnostics: list[tuple[DesktopThread, str]] = []
    root_telemetry_by_id: dict[str, RunTelemetry] = {}
    root_candidates: list[DesktopThread] = []
    for thread in threads:
        rollout_source = thread.thread_source or rollout_thread_source(thread.rollout_path)
        reason = root_candidate_reason(
            thread, record.capture_started_at, record.capture_finished_at, rollout_source
        )
        if reason is not None:
            root_diagnostics.append((thread, reason))
            continue
        root_candidates.append(thread)
        parsed = parse_desktop_rollout(
            thread.rollout_path,
            record.capture_started_at,
            record.capture_finished_at,
            thread.thread_id,
        )
        if parsed.event_count:
            root_telemetry_by_id[thread.thread_id] = parsed
        else:
            root_diagnostics.append((thread, "no eligible token events"))
    try:
        selected = select_root_thread(
            threads if thread_id is not None else root_candidates,
            record.capture_started_at,
            record.capture_finished_at,
            thread_id,
            {key for key, value in root_telemetry_by_id.items() if value.event_count},
        )
    except ValueError as exc:
        if dry_run:
            console.print("Desktop root candidate diagnostics:")
            for thread, reason in root_diagnostics:
                console.print(f"- thread={thread.thread_id}; excluded; reason={reason}")
        raise typer.BadParameter(str(exc)) from exc
    telemetry = root_telemetry_by_id.get(selected.thread_id) or parse_desktop_rollout(
        selected.rollout_path,
        record.capture_started_at,
        record.capture_finished_at,
        selected.thread_id,
    )
    descendants = []
    descendant_diagnostics: list[tuple[DesktopThread, str]] = []
    for child in threads:
        if child.thread_id == selected.thread_id:
            continue
        if not is_subagent_candidate(child):
            continue
        reason = descendant_candidate_reason(
            selected, child, threads, record.capture_started_at, record.capture_finished_at
        )
        if reason is not None:
            descendant_diagnostics.append((child, reason))
            continue
        child_telemetry = parse_desktop_rollout(
            child.rollout_path,
            record.capture_started_at,
            record.capture_finished_at,
            child.thread_id,
            role="subagent",
            parent_thread_id=child.parent_thread_id,
        )
        if child_telemetry.event_count:
            descendants.append(child_telemetry)
            descendant_diagnostics.append((child, "included"))
        else:
            descendant_diagnostics.append((child, "no eligible token events"))
    if not dry_run:
        import_run_telemetry(paths.db_path, root.name, stage, telemetry)
        for child_telemetry in descendants:
            import_run_telemetry(paths.db_path, root.name, stage, child_telemetry)
    if dry_run:

        def usage_text(runs: list[RunTelemetry]) -> str:
            fields = (
                "input_tokens",
                "cached_input_tokens",
                "cache_write_input_tokens",
                "output_tokens",
                "reasoning_output_tokens",
            )
            values: list[str] = []
            for field in fields:
                numbers = [getattr(run.usage, field) for run in runs]
                value = sum(number for number in numbers if number is not None)
                rendered = (
                    value
                    if numbers and all(number is not None for number in numbers)
                    else "unknown"
                )
                values.append(f"{field}={rendered}")
            return ", ".join(values)

        console.print("Desktop telemetry dry run")
        console.print(f"Stage: {stage}")
        console.print(f"Stage window: {record.capture_started_at} .. {record.capture_finished_at}")
        console.print(f"Selected root thread: {selected.thread_id}")
        console.print(f"Source: {telemetry.source or 'unknown'}")
        console.print(
            f"Model/effort transitions: {telemetry.model_effort_transitions or 'unknown'}"
        )
        console.print(f"Root token events: {telemetry.event_count}")
        console.print(f"Root usage: {usage_text([telemetry])}")
        console.print(f"Descendants included: {len(descendants)}")
        console.print(f"Descendant aggregate usage: {usage_text(descendants)}")
        console.print(
            f"Total stage usage: {usage_text([telemetry, *descendants])}; credits=unknown"
        )
        console.print("Per-thread provenance:")
        for run in [telemetry, *descendants]:
            console.print(
                f"- {run.role}: thread={run.thread_id}; parent={run.parent_thread_id or 'none'}; "
                f"events={run.event_count}; source={run.source}; window={run.started_at}..{run.ended_at}"
            )
        console.print(f"Subagent candidates considered: {len(descendant_diagnostics)}")
        for child, reason in descendant_diagnostics:
            console.print(f"- thread={child.thread_id}; reason={reason}")
        console.print("Dry run; no telemetry persisted.")
    else:
        console.print(
            f"Desktop root thread: {selected.thread_id}; descendants included: {len(descendants)}; "
            f"root token events: {telemetry.event_count}"
        )
        console.print("Desktop telemetry imported.")


@app.command()
def handoff(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    stage: str | None = typer.Option(None, "--stage", help="Stored stage ID; defaults to latest"),
    output: Path | None = typer.Option(None, "--output", help="Output Markdown path"),
) -> None:
    """Create a compact, verified Markdown handoff from stored stage evidence."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")

    record = get_stage_baseline(paths.db_path, stage)
    if record is None:
        target = stage or "latest"
        raise typer.BadParameter(f"No stored baseline stage found for: {target}")

    destination = output or (paths.handoffs_dir / f"{safe_stage_name(record.stage_id)}.md")
    destination = destination if destination.is_absolute() else root / destination
    write_handoff(record, destination)
    latest = paths.handoffs_dir / "latest.md"
    if destination.resolve() != latest.resolve():
        write_handoff(record, latest)

    console.print(f"[green]Created CXO handoff[/green] for {record.stage_id}")
    console.print(f"Handoff: {destination}")
    console.print(f"Latest:  {latest}")
    console.print("Paste the contents of latest.md into ChatGPT for next-stage assessment.")


@app.command()
def preflight(
    prompt_file: Path = typer.Argument(..., help="UTF-8 file containing the next Codex task"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    top_k: int = typer.Option(3, "--top-k", min=1, max=10, help="Maximum relevant stages"),
    context_budget_chars: int = typer.Option(
        DEFAULT_CONTEXT_BUDGET_CHARS,
        "--context-budget-chars",
        help="Maximum characters of historical context (task excluded)",
    ),
) -> None:
    """Build a local deterministic context pack for the next Codex task."""
    if not prompt_file.exists():
        raise typer.BadParameter(f"Prompt file not found: {prompt_file}")
    if not prompt_file.is_file():
        raise typer.BadParameter(f"Prompt path is not a regular file: {prompt_file}")
    prompt = prompt_file.read_text(encoding="utf-8")
    if not prompt.strip():
        raise typer.BadParameter(f"Prompt file is empty: {prompt_file}")
    try:
        validate_context_budget(context_budget_chars)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--context-budget-chars") from exc

    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    try:
        git_state = collect_git_state(root)
    except GitError as exc:
        raise typer.BadParameter(f"Unable to inspect Git state: {exc}") from exc

    records = get_stage_baselines(paths.db_path, root.name)
    selected_stages = rank_stages(prompt, records, top_k)
    selected_procedures = rank_procedures(prompt, get_procedures(paths.db_path, root.name))
    rendered = render_preflight(
        prompt, git_state, selected_stages, selected_procedures, context_budget_chars
    )
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    destination = paths.preflights_dir / f"{safe_stage_name(prompt_file.stem)}-{timestamp}.md"
    suffix = 1
    while destination.exists():
        destination = paths.preflights_dir / (
            f"{safe_stage_name(prompt_file.stem)}-{timestamp}-{suffix}.md"
        )
        suffix += 1
    latest = paths.preflights_dir / "latest.md"
    write_preflight(rendered, destination, latest)

    console.print("[green]Created CXO preflight[/green]")
    console.print(f"Historical stages: {len(records)} considered, {len(selected_stages)} retrieved")
    console.print(f"Preflight: {destination}")
    console.print(f"Latest:    {latest}")


def _read_route_prompt(prompt_file: Path) -> str:
    if not prompt_file.exists() or not prompt_file.is_file():
        raise typer.BadParameter(f"Prompt file not found: {prompt_file}")
    prompt = prompt_file.read_text(encoding="utf-8")
    if not prompt.strip():
        raise typer.BadParameter(f"Prompt file is empty: {prompt_file}")
    return prompt


def _render_run_text(payload: dict[str, object]) -> None:
    """Render the user-facing P10 result without exposing database internals."""
    learned = payload["learned_preference"]
    assert isinstance(learned, dict)
    console.print("CXO Run (safe planning; no Codex or cloud call)")
    console.print(f"Run ID: {payload['run_id']}")
    console.print(f"Task class: {payload['task_class']}")
    console.print(f"Baseline tier: {payload['baseline_tier']}")
    console.print(f"Adaptive tier: {payload['adaptive_tier']}")
    console.print(f"Effective route: {payload['effective_tier']}")
    console.print(f"Safety floor: {payload['safety_floor']}")
    console.print(f"Disposition: {payload['disposition']}")
    console.print(
        "Learned Codex evidence (advisory only): "
        f"{learned['preferred_tier'] or 'none'} / {learned['confidence']} "
        f"({learned['matched_cases']} matched cases)"
    )
    console.print(
        f"Effective provider executable: {'yes' if payload['effective_executable'] else 'no'}"
    )
    console.print(f"PF2 required: {'yes' if payload['preflight_required'] else 'no'}")
    if payload["preflight_path"]:
        console.print(f"PF2: {payload['preflight_path']}")
    if payload["deterministic_procedure"]:
        console.print(f"Known deterministic procedure: {payload['deterministic_procedure']}")
    local = payload.get("local_execution")
    if isinstance(local, dict):
        console.print(
            f"Local execution: {local.get('result_status')} "
            f"({local.get('provider') or 'unknown'}/{local.get('model') or 'unknown'})"
        )
    console.print(f"Executed anything: {'yes' if payload['executed'] else 'no'}")
    console.print(
        f"External call occurred: {'yes' if payload['external_call_occurred'] else 'no'}"
    )
    console.print(f"Next action: {payload['next_action']}")


@app.command("run")
def run_task(
    arguments: list[str] = typer.Argument(
        ..., help="Task file, or `show RUN_ID`, `history`, or `complete RUN_ID`"
    ),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan only; write nothing"),
    execute_local: bool = typer.Option(
        False, "--execute-local", help="Explicitly opt into the existing safe local Ollama path"
    ),
    limit: int = typer.Option(20, "--limit", min=1, max=1000, help="History row limit"),
    status: str | None = typer.Option(None, "--status", help="Explicit verified completion status"),
    outcome_ref: str | None = typer.Option(
        None, "--outcome-ref", help="Existing verified stage/local outcome reference"
    ),
) -> None:
    """Prepare a task safely; model execution is never automatic."""
    root = _resolve_root(path)
    action = arguments[0]
    if action == "show":
        if len(arguments) != 2:
            raise typer.BadParameter("Usage: cxo run show RUN_ID")
        _run_show(root, arguments[1], json_output)
        return
    if action == "history":
        if len(arguments) != 1:
            raise typer.BadParameter("Usage: cxo run history")
        _run_history(root, limit, json_output)
        return
    if action == "complete":
        if len(arguments) != 2:
            raise typer.BadParameter("Usage: cxo run complete RUN_ID --status STATUS --outcome-ref REF")
        _run_complete(root, arguments[1], status, outcome_ref)
        return
    if len(arguments) != 1:
        raise typer.BadParameter("cxo run accepts exactly one task file")
    prompt_file = Path(action)
    prompt = _read_route_prompt(prompt_file)
    try:
        payload = plan_run(root, prompt_file, prompt, dry_run=dry_run)
    except (GitError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if execute_local:
        if dry_run:
            payload["next_action"] = "Dry-run never executes local work; rerun without --dry-run."
        elif payload["disposition"] != "LOCAL_AVAILABLE":
            payload["next_action"] = (
                "Local execution was not attempted because this task is not an eligible available "
                "cheap-local route."
            )
        else:
            # This is the existing P5B path, including loopback validation, refusal rules,
            # telemetry separation, and its no-cloud-fallback behavior.
            local_result = _local_run_payload(root, prompt)
            compact = compact_local_result(local_result)
            payload["local_execution"] = compact
            payload["executed"] = bool(local_result.get("ollama_called"))
            payload["disposition"] = "LOCAL_EXECUTED"
            payload["next_action"] = str(
                local_result.get("escalation_advice")
                or "Review the local result manually; CXO will not escalate automatically."
            )
            if payload["persisted"] and isinstance(compact.get("run_id"), str):
                update_orchestration_run(
                    ProjectPaths(root).db_path,
                    root.name,
                    str(payload["run_id"]),
                    {"disposition": "LOCAL_EXECUTED", "local_run_key": compact["run_id"]},
                )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    _render_run_text(payload)


def _run_show(root: Path, run_id: str, json_output: bool) -> None:
    """Show one project-scoped compact orchestration record."""
    record = get_orchestration_run(ProjectPaths(root).db_path, root.name, run_id)
    if record is None:
        raise typer.BadParameter(f"No orchestration run found for this project: {run_id}")
    payload = {"project": root.name, "run": record, "external_call_occurred": False}
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"CXO Run: {record['run_id']}")
    console.print(f"Task hash: {record['task_hash']}")
    console.print(f"Task class: {record['task_class']}")
    console.print(f"Route: {record['effective_tier']} (floor: {record['safety_floor']})")
    console.print(f"Disposition: {record['disposition']}")
    console.print(f"Completion: {record['completion_status']}")
    console.print(f"PF2: {record['preflight_path'] or 'none'}")


def _run_history(root: Path, limit: int, json_output: bool) -> None:
    """List project-scoped compact orchestration attempts."""
    records = get_orchestration_runs(ProjectPaths(root).db_path, root.name, limit)
    payload = {"project": root.name, "runs": records, "external_call_occurred": False}
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print("CXO Run history (metadata only)")
    for record in records:
        console.print(
            f"{record['created_at']} {record['run_id']} {record['task_class']} "
            f"{record['disposition']} completion={record['completion_status']}"
        )


def _run_complete(
    root: Path, run_id: str, status: str | None, outcome_ref: str | None
) -> None:
    """Link a run to explicit existing evidence; it never invents or counts an outcome."""
    if status is None or outcome_ref is None:
        raise typer.BadParameter("--status and --outcome-ref are required for cxo run complete")
    normalized = status.upper()
    if normalized not in {"PASS", "FAIL", "PARTIAL", "UNKNOWN"}:
        raise typer.BadParameter("--status must be PASS, FAIL, PARTIAL, or UNKNOWN")
    if not outcome_ref.startswith(("stage:", "local:")):
        raise typer.BadParameter("--outcome-ref must reference existing stage: or local: evidence")
    changed = update_orchestration_run(
        ProjectPaths(root).db_path,
        root.name,
        run_id,
        {"completion_status": normalized, "completion_ref": outcome_ref},
    )
    if not changed:
        raise typer.BadParameter(f"No orchestration run found for this project: {run_id}")
    console.print("Linked run to explicit underlying evidence. Capture/local outcomes remain authoritative.")


def _render_route_text(payload: dict[str, object]) -> None:
    recommendation = payload["recommendation"]
    provenance = payload["provenance"]
    signals = payload["signals"]
    assert isinstance(recommendation, dict)
    assert isinstance(provenance, dict)
    assert isinstance(signals, dict)
    evidence = payload["evidence"]
    assert isinstance(evidence, dict)
    console.print("CXO Route Advice (advisory only; no task executed)")
    console.print(f"Baseline: {payload['baseline_tier']}")
    console.print(f"Adaptive: {payload['adaptive_tier']}")
    console.print(f"Effective: {payload['effective_tier']}")
    console.print(f"Adaptive applied: {'yes' if payload['adaptive_applied'] else 'no'}")
    console.print(f"Routing mode: {payload['policy_mode']}")
    console.print(f"Task class: {payload['task_class']}")
    console.print(f"Safety floor: {payload['safety_floor']}")
    console.print(f"Evidence sufficient: {'yes' if payload['evidence_sufficient'] else 'no'}")
    console.print(f"Evidence outcomes: {evidence['total_outcomes']}")
    learned = payload.get("learned_preference")
    if isinstance(learned, dict):
        console.print("Learned evidence (advisory only):")
        console.print(
            f"  preferred={learned.get('preferred_tier') or 'none'} "
            f"confidence={learned.get('confidence', 'insufficient')}"
        )
        matched = learned.get("matched", {})
        if isinstance(matched, dict):
            for comparison in matched.values():
                if not isinstance(comparison, dict):
                    continue
                console.print(
                    f"  matched cases={comparison.get('matched_cases')} "
                    f"measured work proxy={comparison.get('aggregate_work_proxy')}"
                )
        console.print("  Routing effect: effective route unchanged.")
    # Preserve this established label for P5A text consumers.
    console.print(f"Recommended tier: {recommendation['tier']}")
    console.print(f"Confidence: {payload['confidence']}")
    console.print("Reasons:")
    route_reasons = payload["reasons"]
    assert isinstance(route_reasons, list)
    for reason in route_reasons:
        console.print(f"- {reason}")
    console.print(
        f"Human confirmation: {'recommended' if recommendation['human_confirmation_recommended'] else 'not required by policy'}"
    )
    console.print(
        f"Include CXO preflight: {'yes' if recommendation['include_preflight'] else 'no'}"
    )
    console.print(
        f"Suggested Codex reasoning: {recommendation['suggested_reasoning_effort'] or 'n/a'}"
    )
    console.print(f"Verified historical matches: {signals['verified_history_count']}")
    console.print("Escalation conditions:")
    for condition in recommendation["escalation_conditions"]:
        console.print(f"- {condition}")
    console.print(f"Provider config: {provenance['provider_config_source']}")
    executable = "yes" if payload["effective_executable"] else "no (advice only)"
    console.print(f"Effective tier executable: {executable}")
    console.print("External provider/model call: no")
    console.print("Cost: unknown (CXO does not infer credits from tokens or route tier.)")


@learning_app.command("refresh")
def learning_refresh_command(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Recompute compact verified-outcome learning without any external call."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    payload = refresh_learning(paths.db_path, root.name, dry_run=dry_run)
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"Learning refresh: {'dry run' if dry_run else 'complete'}")
    console.print(f"Snapshots persisted: {'yes' if payload['persisted'] else 'no'}")
    console.print("External provider/model call: no")


@learning_app.command("show")
def learning_show_command(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    task_class_value: str | None = typer.Option(None, "--task-class"),
    effort: str | None = typer.Option(None, "--effort"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show the latest project-scoped learned profiles."""
    root = _resolve_root(path)
    snapshot = latest_learning(ProjectPaths(root).db_path, root.name)
    raw_profiles = [] if snapshot is None else snapshot.get("profiles", [])
    profiles = raw_profiles if isinstance(raw_profiles, list) else []
    profiles = [item for item in profiles if isinstance(item, dict) and
                (task_class_value is None or item.get("task_class") == task_class_value) and
                (effort is None or item.get("reasoning_effort") == effort)]
    payload = {"project": root.name, "profiles": profiles, "external_call_occurred": False}
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    for profile in profiles:
        console.print(
            f"{profile['task_class']} / {profile['reasoning_effort']}: "
            f"{profile['preferred_tier'] or 'no preference'} ({profile['confidence']})"
        )


@learning_app.command("history")
def learning_history_command(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    limit: int = typer.Option(10, "--limit", min=1),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show compact, append-only learning snapshot provenance."""
    root = _resolve_root(path)
    payload = {"project": root.name, "snapshots": learning_history(ProjectPaths(root).db_path, root.name, limit),
               "external_call_occurred": False}
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    snapshots = payload["snapshots"]
    assert isinstance(snapshots, list)
    for snapshot in snapshots:
        assert isinstance(snapshot, dict)
        console.print(f"{snapshot['created_at']} {snapshot['policy_version']} {snapshot['evidence_hash']}")


@routing_app.command("stats")
def routing_stats_command(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Summarize project-scoped routing evidence without prompts or responses."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    payload = routing_stats(paths.db_path, root.name)
    models, source, error = load_registry(paths.providers_path)
    payload["provider_availability"] = provider_availability(models)
    payload["provider_config_source"] = source
    payload["provider_config_error"] = error
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print("CXO Routing evidence (metadata only; no prompts/responses)")
    by_task_class = payload["by_task_class"]
    assert isinstance(by_task_class, dict)
    for class_name, summary in by_task_class.items():
        assert isinstance(summary, dict)
        console.print(f"{class_name}: {summary['total_outcomes']} completed outcomes")
        by_tier = summary["by_tier"]
        assert isinstance(by_tier, dict)
        for tier, tier_counts in by_tier.items():
            assert isinstance(tier_counts, dict)
            console.print(
                f"  {tier}: success={tier_counts['success']} FAIL={tier_counts['fail']} "
                f"REVIEW={tier_counts['review']} unknown={tier_counts['unknown']}"
            )
    tokens = payload["tokens"]
    assert isinstance(tokens, dict)
    console.print(f"LOCAL MODEL TOKENS: {tokens['local_model_tokens']}")
    console.print(f"CODEX TOKENS: {tokens['codex_tokens']}")
    console.print("Credits: unknown; CXO never infers credits from tokens.")


@app.command()
def providers(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """List normalized provider metadata without reading or printing credentials."""
    root = _resolve_root(path)
    models, source, error = load_registry(ProjectPaths(root).providers_path)
    payload: dict[str, object] = {
        "project": root.name,
        "provider_config_source": source,
        "provider_config_error": error,
        "models": [model.model_dump() for model in models],
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print("CXO Providers (metadata only; no credentials)")
    console.print(f"Configuration source: {source}")
    if error:
        console.print(f"Configuration warning: {error}")
    table = Table()
    table.add_column("Tier")
    table.add_column("Provider/model")
    table.add_column("Enabled")
    table.add_column("Location")
    table.add_column("Coding")
    table.add_column("Privacy")
    for model in models:
        table.add_row(
            model.tier,
            f"{model.provider_id}/{model.model_id}",
            "yes" if model.enabled else "no",
            "local" if model.local else "cloud",
            "yes" if model.coding_capable else "no",
            model.privacy,
        )
    console.print(table)


def _local_status_payload(root: Path) -> dict[str, object]:
    paths = ProjectPaths(root)
    models, source, config_error = load_registry(paths.providers_path)
    provider = selected_ollama(models)
    payload: dict[str, object] = {
        "project": root.name,
        "provider": "ollama",
        "provider_config_source": source,
        "provider_config_error": config_error,
        "configured": provider is not None,
        "execution_enabled": provider is not None,
        "external_call_occurred": False,
        "endpoint": provider.endpoint if provider else None,
        "model": provider.model_id if provider else None,
        "model_available": None,
        "reachable": False,
        "provider_type": "local-ollama",
        "error_category": None,
        "advice": "Run `cxo local configure --model qwen3:1.7b` to explicitly configure local Ollama."
        if provider is None
        else None,
    }
    if provider is None:
        return payload
    try:
        status = OllamaAdapter(provider.endpoint or "").status(provider.model_id)
    except OllamaError as exc:
        payload.update(error_category=exc.category, advice=str(exc))
        return payload
    payload.update(
        reachable=status.reachable,
        model_available=status.model_available,
        error_category=status.error_category,
    )
    if status.error:
        payload["advice"] = f"{status.error} Start Ollama locally, then retry."
    elif not status.model_available:
        payload["advice"] = (
            f"Model `{provider.model_id}` is not installed locally; run `ollama pull {provider.model_id}`."
        )
    else:
        payload["advice"] = "Local-only execution is available for safe cheap-local tasks."
    return payload


@local_app.command("configure")
def local_configure(
    model: str = typer.Option("qwen3:1.7b", "--model", help="Installed Ollama model name"),
    endpoint: str = typer.Option(
        "http://127.0.0.1:11434", "--endpoint", help="Loopback Ollama HTTP endpoint"
    ),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Explicitly configure metadata-only, local Ollama execution."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    try:
        OllamaAdapter(endpoint)  # Validate before any config mutation.
    except OllamaError as exc:
        raise typer.BadParameter(str(exc), param_hint="--endpoint") from exc
    paths.cxo_dir.mkdir(parents=True, exist_ok=True)
    existing: list[ProviderModel] = []
    if paths.providers_path.exists():
        existing, _, error = load_registry(paths.providers_path)
        if error:
            raise typer.BadParameter(
                "Provider configuration is invalid; repair it before configuring."
            )
        existing = [
            item
            for item in existing
            if item.provider_id not in {"builtin", "placeholder", "codex", "ollama"}
        ]
    configured = ProviderModel(
        provider_id="ollama",
        model_id=model,
        tier="cheap-local",
        enabled=True,
        local=True,
        coding_capable=False,
        privacy="local",
        endpoint=endpoint,
    )
    paths.providers_path.write_text(
        ProviderConfig(models=[configured, *existing]).model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    console.print(f"Configured local-only Ollama: {model} at {endpoint}")


@local_app.command("status")
def local_status(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Check configured local Ollama availability without generating text."""
    payload = _local_status_payload(_resolve_root(path))
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print("CXO Local Ollama status (no generation; external/cloud call: no)")
    for label, key in (
        ("Configured", "configured"),
        ("Endpoint", "endpoint"),
        ("Model", "model"),
        ("Reachable", "reachable"),
        ("Model available", "model_available"),
        ("Execution enabled", "execution_enabled"),
    ):
        console.print(f"{label}: {payload[key]}")
    console.print(f"Advice: {payload['advice']}")


def _local_run_payload(root: Path, prompt: str) -> dict[str, object]:
    paths = ProjectPaths(root)
    records = get_stage_baselines(paths.db_path, root.name) if paths.db_path.exists() else []
    state = collect_git_state(root)
    models, source, config_error = load_registry(paths.providers_path)
    route = route_payload(prompt, records, state, source, config_error)
    signals = analyze_task(prompt, records)
    decision = recommend(signals)
    result: dict[str, object] = {
        "route": route,
        "provider": None,
        "model": None,
        "local_only": True,
        "external_call_occurred": False,
        "ollama_called": False,
        "response": None,
        "latency_seconds": None,
        "input_tokens": None,
        "output_tokens": None,
        "result_status": "FAIL",
    }
    reason = refusal(decision, signals)
    if reason:
        result.update(error_category="policy_refusal", escalation_advice=reason)
        if decision.tier == "deterministic":
            result["deterministic_procedure"] = signals.deterministic_procedure
        return result
    provider = selected_ollama(models)
    if provider is None:
        result.update(
            error_category="not_configured",
            escalation_advice="Configure local Ollama explicitly with `cxo local configure`.",
        )
        return result
    status = _local_status_payload(root)
    if not status["reachable"] or not status["model_available"]:
        result.update(
            provider="ollama",
            model=provider.model_id,
            error_category=status["error_category"] or "model_missing",
            escalation_advice=status["advice"],
        )
        return result
    raw = run_local(OllamaAdapter(provider.endpoint or ""), provider, prompt, decision)
    result.update(raw, ollama_called=True, provider="ollama", model=provider.model_id)
    result["escalation_advice"] = (
        "Review this local response manually or escalate to Codex."
        if raw["result_status"] == "REVIEW"
        else "Retry after resolving the local Ollama error; CXO will not fall back to cloud or Codex."
        if raw["result_status"] == "FAIL"
        else None
    )
    if paths.db_path.exists():
        insert_local_run(
            paths.db_path,
            root.name,
            {key: value for key, value in raw.items() if key != "response"},
        )
    return result


@local_app.command("run")
def local_run(
    prompt_file: Path = typer.Argument(..., help="UTF-8 file containing a safe non-coding task"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Explicitly run one policy-approved cheap-local task through loopback Ollama."""
    prompt = _read_route_prompt(prompt_file)
    try:
        payload = _local_run_payload(_resolve_root(path), prompt)
    except GitError as exc:
        raise typer.BadParameter(f"Unable to inspect Git state: {exc}") from exc
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    route_data = payload["route"]
    assert isinstance(route_data, dict)
    recommendation = route_data["recommendation"]
    assert isinstance(recommendation, dict)
    console.print(f"Route recommendation: {recommendation['tier']}")
    console.print(f"Provider/model: {payload['provider'] or 'none'}/{payload['model'] or 'none'}")
    console.print("Local-only execution: yes; external/cloud call: no")
    console.print(f"Local result status: {payload['result_status']}")
    if payload["response"]:
        console.print("Response:")
        console.print(payload["response"])
    console.print(
        f"Latency: {payload['latency_seconds'] if payload['latency_seconds'] is not None else 'unknown'} seconds"
    )
    console.print(
        f"LOCAL MODEL TOKENS: prompt={payload['input_tokens'] or 'unknown'}, output={payload['output_tokens'] or 'unknown'}"
    )
    if payload.get("escalation_advice"):
        console.print(f"Next safe action: {payload['escalation_advice']}")


@local_app.command("history")
def local_history(
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    limit: int = typer.Option(20, "--limit", min=1, max=1000),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
) -> None:
    """Show project-scoped metadata-only local execution telemetry."""
    root = _resolve_root(path)
    rows = get_local_runs(ProjectPaths(root).db_path, root.name, limit)
    payload = {
        "project": root.name,
        "runs": rows,
        "external_call_occurred": False,
        "token_label": "LOCAL MODEL TOKENS",
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print("CXO Local history (metadata only; LOCAL MODEL TOKENS are not Codex credits)")
    for row in rows:
        console.print(
            f"{row['created_at']} {row['result_status']} {row['provider']}/{row['model']} "
            f"prompt={row['input_tokens'] or 'unknown'} output={row['output_tokens'] or 'unknown'}"
        )


def _benchmark_payload(
    case: dict[str, object], results: list[dict[str, object]]
) -> dict[str, object]:
    """Summarize isolated evidence without converting token proxies to credits."""
    tiers: dict[str, dict[str, object]] = {}

    def count(summary: dict[str, object], key: str) -> int:
        value = summary[key]
        return value if isinstance(value, int) else 0

    for row in results:
        tier = str(row["tier"])
        summary = tiers.setdefault(
            tier,
            {
                "attempts": 0,
                "model_attempts": 0,
                "successes": 0,
                "failures": 0,
                "infrastructure_errors": 0,
                "runs": [],
            },
        )
        summary["attempts"] = count(summary, "attempts") + 1
        model_evidence = bool(row.get("model_run_evidence", False))
        if not model_evidence:
            summary["infrastructure_errors"] = count(summary, "infrastructure_errors") + 1
        else:
            summary["model_attempts"] = count(summary, "model_attempts") + 1
        if model_evidence and row["status"] == "PASS":
            summary["successes"] = count(summary, "successes") + 1
        elif model_evidence and row["status"] in {"FAIL", "TIMEOUT"}:
            summary["failures"] = count(summary, "failures") + 1
        cast_runs = summary["runs"]
        assert isinstance(cast_runs, list)
        cast_runs.append(row)
    for summary in tiers.values():
        runs = summary["runs"]
        assert isinstance(runs, list)
        successful = [row for row in runs if isinstance(row, dict) and row["status"] == "PASS"]
        summary["success_rate"] = (
            count(summary, "successes") / count(summary, "model_attempts")
            if count(summary, "model_attempts")
            else None
        )
        summary["successful_runs"] = successful
        summary.pop("runs")
    successful_tiers = [
        (tier, summary) for tier, summary in tiers.items() if count(summary, "successes") > 0
    ]
    sufficient = sum(count(summary, "successes") for _, summary in successful_tiers) >= 3
    return {
        "case": case,
        "runs": results,
        "by_tier": tiers,
        "credits": None,
        "selection": {
            "winner": None,
            "reason": (
                "Comparative evidence is insufficient; at least three successful comparable outcomes are required."
                if not sufficient or len(successful_tiers) < 2
                else "Successful tiers are shown with token/work proxies only; CXO does not declare a credit winner."
            ),
            "strong_evidence": sufficient and len(successful_tiers) >= 2,
        },
    }


@benchmark_model_app.command("set")
def benchmark_model_set(
    tier: str = typer.Argument(..., help="codex-luna, codex-terra, or codex-sol"),
    model: str = typer.Option(..., "--model", help="Explicit concrete Codex model ID"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Configure metadata only; this never reads credentials or calls Codex."""
    root = _resolve_root(path)
    try:
        set_model_mapping(ProjectPaths(root).benchmark_models_path, tier, model)
    except BenchmarkError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"Configured benchmark mapping: {tier} -> {model}")


@benchmark_app.command("init")
def benchmark_init(
    case_id: str = typer.Argument(..., help="Stable benchmark case identifier"),
    prompt_file: Path = typer.Argument(..., exists=True, dir_okay=False, help="UTF-8 task prompt"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    task_class_value: str = typer.Option("bounded-coding", "--task-class"),
    pf2: bool = typer.Option(False, "--pf2", help="Freeze PF2-prepared prompt before any run"),
    accept: list[str] = typer.Option(
        [], "--accept", help="Repeat deterministic acceptance command"
    ),
    timeout_seconds: int = typer.Option(600, "--timeout-seconds", min=1),
    allowed_file: list[str] = typer.Option(
        [], "--allowed-file", help="Optional repeatable changed-file glob"
    ),
    effort: str = typer.Option("medium", "--effort", help="low, medium, or high"),
) -> None:
    """Freeze a private benchmark task, start commit, acceptance, and effort."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    if effort not in {"low", "medium", "high"}:
        raise typer.BadParameter("effort must be low, medium, or high")
    if not accept:
        raise typer.BadParameter("At least one --accept deterministic command is required")
    try:
        state = collect_git_state(root)
    except GitError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if state.dirty or state.commit is None:
        raise typer.BadParameter("A clean repository with a starting commit is required")
    raw_prompt = prompt_file.read_text(encoding="utf-8")
    prepared_prompt = raw_prompt
    if pf2:
        records = get_stage_baselines(paths.db_path, root.name)
        prepared_prompt = render_preflight(
            raw_prompt,
            state,
            rank_stages(raw_prompt, records, top_k=3),
            rank_procedures(raw_prompt, get_procedures(paths.db_path, root.name)),
        )
    try:
        stored_prompt = freeze_case_prompt(paths, case_id, prepared_prompt)
        case = create_benchmark_case(
            paths.db_path,
            root.name,
            {
                "case_id": case_id,
                "prompt_hash": sha256(prepared_prompt.encode("utf-8")).hexdigest(),
                "prompt_path": str(stored_prompt.resolve()),
                "starting_commit": state.commit,
                "task_class": task_class_value,
                "pf2_enabled": pf2,
                "acceptance_commands": accept,
                "timeout_seconds": timeout_seconds,
                "allowed_files": allowed_file,
                "reasoning_effort": effort,
                "policy_version": BENCHMARK_POLICY_VERSION,
            },
        )
    except (BenchmarkError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"Frozen benchmark case: {case['case_id']}")
    console.print(f"Starting commit: {case['starting_commit']}")
    console.print(f"Prompt hash: {case['prompt_hash']}")
    console.print(f"Condition: {'PF2' if case['pf2_enabled'] else 'raw task only'}")


@benchmark_app.command("show")
def benchmark_show(
    case_id: str = typer.Argument(...),
    path: Path = typer.Option(Path("."), "--project"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show frozen case metadata, never the private prompt text."""
    root = _resolve_root(path)
    case = get_benchmark_case(ProjectPaths(root).db_path, root.name, case_id)
    if case is None:
        raise typer.BadParameter(f"No benchmark case found for this project: {case_id}")
    if json_output:
        typer.echo(json.dumps(case, indent=2))
        return
    for key, value in case.items():
        console.print(f"{key}: {value}")


@benchmark_app.command("run")
def benchmark_run(
    case_id: str = typer.Argument(...),
    tier: str = typer.Option(..., "--tier", help="codex-luna, codex-terra, or codex-sol"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Validate plan without a model or persistent result"
    ),
    path: Path = typer.Option(Path("."), "--project"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Explicitly execute one fresh ephemeral Codex benchmark tier in isolation."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    case = get_benchmark_case(paths.db_path, root.name, case_id)
    if case is None:
        raise typer.BadParameter(f"No benchmark case found for this project: {case_id}")
    model = load_model_mappings(paths.benchmark_models_path).get(tier)
    if model is None:
        raise typer.BadParameter(f"Tier {tier} is unavailable; set an explicit model mapping first")
    try:
        payload = run_case(root, paths, case, tier, model, dry_run=dry_run)
    except (BenchmarkError, GitError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not dry_run:
        insert_benchmark_run(paths.db_path, root.name, case_id, payload)
        try:
            refresh_learning(paths.db_path, root.name)
        except Exception as exc:  # pragma: no cover - post-persistence fail-safe
            console.print(f"[yellow]Warning: learning refresh failed: {exc}[/yellow]")
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"Benchmark {'dry run' if dry_run else 'run'}: {case_id} / {tier}")
    console.print(f"Frozen starting commit: {payload['starting_commit']}")
    console.print(f"Model/effort: {model}/{payload['reasoning_effort']}")
    console.print(f"External model call: {'no' if dry_run else 'yes'}")
    console.print(f"Status: {payload.get('status', 'planned')}")
    console.print(f"Cleanup: {payload.get('cleanup_status', 'not started')}")


@benchmark_app.command("results")
def benchmark_results_command(
    case_id: str = typer.Argument(...),
    path: Path = typer.Option(Path("."), "--project"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List stored compact run evidence for one frozen case."""
    root = _resolve_root(path)
    case = get_benchmark_case(ProjectPaths(root).db_path, root.name, case_id)
    if case is None:
        raise typer.BadParameter(f"No benchmark case found for this project: {case_id}")
    payload = {
        "case": case,
        "runs": benchmark_results(ProjectPaths(root).db_path, root.name, case_id),
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"Benchmark results: {case_id}")
    for run in payload["runs"]:
        assert isinstance(run, dict)
        console.print(
            f"{run['run_id']} {run['tier']} stored={run['stored_status']} "
            f"effective={run['effective_status']} duration={run['duration_seconds']}"
        )


@benchmark_app.command("revalidate")
def benchmark_revalidate(
    case_id: str = typer.Argument(...),
    run_id: str = typer.Option(..., "--run-id"),
    path: Path = typer.Option(Path("."), "--project"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Append a zero-model local acceptance revalidation for one retained run."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    case = get_benchmark_case(paths.db_path, root.name, case_id)
    if case is None:
        raise typer.BadParameter(f"No benchmark case found for this project: {case_id}")
    run = get_benchmark_run(paths.db_path, root.name, case_id, run_id)
    if run is None:
        raise typer.BadParameter(f"No benchmark run found for this case: {run_id}")
    try:
        result = revalidate_run(case, run)
    except (BenchmarkError, GitError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    insert_benchmark_revalidation(paths.db_path, root.name, case_id, result)
    try:
        refresh_learning(paths.db_path, root.name)
    except Exception as exc:  # pragma: no cover - post-persistence fail-safe
        console.print(f"[yellow]Warning: learning refresh failed: {exc}[/yellow]")
    updated = get_benchmark_run(paths.db_path, root.name, case_id, run_id)
    assert updated is not None
    payload = {
        "run_id": run_id,
        "stored_status": updated["stored_status"],
        "effective_status": updated["effective_status"],
        "revalidated": updated["revalidated"],
        "revalidation": updated["revalidation"],
        "external_call_occurred": False,
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"Benchmark revalidation: {case_id} / {run_id}")
    console.print(f"Stored status: {payload['stored_status']}")
    console.print(f"Effective status: {payload['effective_status']}")
    console.print("External model call: no")


@benchmark_app.command("compare")
def benchmark_compare(
    case_id: str = typer.Argument(...),
    path: Path = typer.Option(Path("."), "--project"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Compare attempts while excluding failed runs from successful-tier evidence."""
    root = _resolve_root(path)
    case = get_benchmark_case(ProjectPaths(root).db_path, root.name, case_id)
    if case is None:
        raise typer.BadParameter(f"No benchmark case found for this project: {case_id}")
    payload = _benchmark_payload(
        case, benchmark_results(ProjectPaths(root).db_path, root.name, case_id)
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"Benchmark comparison: {case_id} ({'PF2' if case['pf2_enabled'] else 'raw task'})"
    )
    by_tier = payload["by_tier"]
    assert isinstance(by_tier, dict)
    for name, summary in by_tier.items():
        assert isinstance(summary, dict)
        console.print(
            f"{name}: attempts={summary['attempts']} model_attempts={summary['model_attempts']} "
            f"PASS={summary['successes']} FAIL={summary['failures']} "
            f"infrastructure={summary['infrastructure_errors']} rate={summary['success_rate']}"
        )
    selection = payload["selection"]
    assert isinstance(selection, dict)
    console.print(selection["reason"])
    console.print("Credits: unknown; token/work proxies never establish credit savings.")


@app.command()
def route(
    prompt_file: Path = typer.Argument(..., help="UTF-8 file containing the task to advise on"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
    json_output: bool = typer.Option(False, "--json", help="Return machine-readable JSON"),
    explain: bool = typer.Option(
        False, "--explain", help="Normal text output is already explanatory"
    ),
) -> None:
    """Recommend a baseline and evidence-aware tier; this command never executes a task."""
    del explain
    prompt = _read_route_prompt(prompt_file)
    root = _resolve_root(path)
    try:
        state = collect_git_state(root)
    except GitError as exc:
        raise typer.BadParameter(f"Unable to inspect Git state: {exc}") from exc
    paths = ProjectPaths(root)
    records = get_stage_baselines(paths.db_path, root.name) if paths.db_path.exists() else []
    models, source, error = load_registry(paths.providers_path)
    signals = analyze_task(prompt, records)
    evidence = routing_evidence(paths.db_path, root.name, task_class(signals))
    # Fresh advisory evidence is available even before the first explicit persisted refresh.
    snapshot = latest_learning(paths.db_path, root.name) or build_learning(paths.db_path, root.name)
    learned = learned_preference(snapshot, task_class(signals), None)
    payload = route_payload(
        prompt,
        records,
        state,
        source,
        error,
        models,
        evidence,
        routing_mode(paths.config_path),
        learned,
    )
    if paths.db_path.exists():
        record_routing_decision(
            paths.db_path,
            root.name,
            {
                "decision_key": str(uuid4()),
                "prompt_hash": sha256(prompt.encode("utf-8")).hexdigest(),
                "task_class": payload["task_class"],
                "baseline_tier": payload["baseline_tier"],
                "adaptive_tier": payload["adaptive_tier"],
                "effective_tier": payload["effective_tier"],
                "confidence": payload["confidence"],
                "policy_version": payload["policy_version"],
                "evidence": payload["evidence"],
                "safety_floor": payload["safety_floor"],
                "adaptive_applied": payload["adaptive_applied"],
            },
        )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    _render_route_text(payload)


@capture_app.command("begin")
def capture_begin(
    stage: str = typer.Argument(..., help="Stage ID, for example M5"),
    objective: str = typer.Option(..., "--objective", help="What this stage must accomplish"),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Record the Git checkpoint immediately before starting a fresh Codex stage."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    try:
        session = begin_capture(root, paths.stages_dir, stage, objective)
    except GitError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"[green]Started CXO capture[/green] for {stage}")
    console.print(f"Start commit: {session.start_commit or 'unknown'}")
    suggested_report = paths.reports_dir / f"{safe_stage_name(stage)}.md"
    console.print(f"Suggested report file: {suggested_report}")
    console.print(
        "Run the Codex stage, paste its final report into that local file, "
        "then use `cxo capture finish`."
    )


@capture_app.command("finish")
def capture_finish(
    stage: str = typer.Argument(..., help="Stage ID previously passed to `cxo capture begin`"),
    report: Path | None = typer.Option(
        None,
        "--report",
        dir_okay=False,
        help="Codex report file; defaults to .cxo/reports/<stage>.md",
    ),
    status: StageStatus = typer.Option(
        "UNKNOWN", "--status", help="PASS, FAIL, PARTIAL, or UNKNOWN"
    ),
    tests: str | None = typer.Option(
        None, "--tests", help="Verified test summary, e.g. '19 passed'"
    ),
    quality_gate: list[str] | None = typer.Option(
        None, "--quality-gate", help="Repeat for verified quality gates"
    ),
    decision: list[str] | None = typer.Option(
        None, "--decision", help="Repeat to add an explicit decision"
    ),
    failure: list[str] | None = typer.Option(
        None, "--failure", help="Repeat to add a failed/rejected approach"
    ),
    open_question: list[str] | None = typer.Option(
        None, "--open-question", help="Repeat to add an unresolved question"
    ),
    model: str | None = typer.Option(None, "--model"),
    reasoning: str | None = typer.Option(None, "--reasoning"),
    retries: int | None = typer.Option(None, "--retries", min=0),
    input_tokens: int | None = typer.Option(None, "--input-tokens", min=0),
    cached_input_tokens: int | None = typer.Option(None, "--cached-input-tokens", min=0),
    output_tokens: int | None = typer.Option(None, "--output-tokens", min=0),
    credits: float | None = typer.Option(None, "--credits", min=0),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Capture report/Git evidence, store the stage, and create its handoff."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    report_path = report or (paths.reports_dir / f"{safe_stage_name(stage)}.md")
    report_path = report_path if report_path.is_absolute() else root / report_path
    if not report_path.exists() or not report_path.is_file():
        raise typer.BadParameter(
            f"Report file not found: {report_path}. Paste the Codex final report there or use --report."
        )
    try:
        record = finish_capture(
            root=root,
            db_path=paths.db_path,
            stages_dir=paths.stages_dir,
            stage_id=stage,
            report_path=report_path.resolve(),
            status=status,
            tests=tests,
            quality_gates=quality_gate,
            decisions=decision,
            failed_approaches=failure,
            open_questions=open_question,
            model=model,
            reasoning=reasoning,
            retries=retries,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            credits=credits,
        )
    except FileNotFoundError as exc:
        raise typer.BadParameter(str(exc)) from exc

    destination = paths.handoffs_dir / f"{safe_stage_name(record.stage_id)}.md"
    write_handoff(record, destination)
    latest = paths.handoffs_dir / "latest.md"
    write_handoff(record, latest)
    try:
        refresh_learning(paths.db_path, root.name)
    except Exception as exc:  # capture is already safely persisted
        console.print(f"[yellow]Warning: learning refresh failed: {exc}[/yellow]")
    console.print(f"[green]Captured CXO stage[/green] {record.stage_id} ({record.status})")
    console.print(f"Changed files: {record.changed_files_count}")
    console.print(f"Handoff: {latest}")
    console.print("Paste the contents of latest.md into ChatGPT for next-stage assessment.")


@baseline_app.command("import")
def baseline_import(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    path: Path = typer.Option(Path("."), "--project", help="Project directory"),
) -> None:
    """Import one Phase-0 stage record from JSON."""
    root = _resolve_root(path)
    paths = ProjectPaths(root)
    if not paths.db_path.exists():
        raise typer.BadParameter("CXO is not initialized. Run `cxo init` first.")
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        record = StageBaseline.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise typer.BadParameter(f"Invalid baseline JSON: {exc}") from exc
    import_baseline(paths.db_path, record)
    console.print(
        f"[green]Imported baseline stage[/green] {record.stage_id} "
        f"({record.status}) for {record.project}"
    )


if __name__ == "__main__":
    app()
