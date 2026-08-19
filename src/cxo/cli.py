from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from cxo import __version__
from cxo.app_server import AppServerClient, AppServerError
from cxo.capture import begin_capture, finish_capture, safe_stage_name
from cxo.config import ProjectPaths, default_config_text
from cxo.database import (
    counts,
    get_procedures,
    get_stage_baseline,
    get_stage_baselines,
    import_baseline,
    import_run_telemetry,
    initialize_database,
)
from cxo.exec_telemetry import TelemetryParseError, parse_exec_jsonl
from cxo.git_state import GitError, collect_git_state, ensure_local_exclude, find_repo_root
from cxo.handoff import write_handoff
from cxo.models import StageBaseline, StageStatus
from cxo.preflight import rank_procedures, rank_stages, render_preflight, write_preflight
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
app.add_typer(baseline_app, name="baseline")
app.add_typer(capture_app, name="capture")
app.add_typer(telemetry_app, name="telemetry")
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
    ):
        directory.mkdir(parents=True, exist_ok=True)

    if force or not paths.config_path.exists():
        paths.config_path.write_text(default_config_text(root.name), encoding="utf-8")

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
) -> None:
    """Build a local deterministic context pack for the next Codex task."""
    if not prompt_file.exists():
        raise typer.BadParameter(f"Prompt file not found: {prompt_file}")
    if not prompt_file.is_file():
        raise typer.BadParameter(f"Prompt path is not a regular file: {prompt_file}")
    prompt = prompt_file.read_text(encoding="utf-8")
    if not prompt.strip():
        raise typer.BadParameter(f"Prompt file is empty: {prompt_file}")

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
    rendered = render_preflight(prompt, git_state, selected_stages, selected_procedures)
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
        None, "--report", dir_okay=False, help="Codex report file; defaults to .cxo/reports/<stage>.md"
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
