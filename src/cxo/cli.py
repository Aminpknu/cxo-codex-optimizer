from __future__ import annotations

import json
from pathlib import Path

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from cxo import __version__
from cxo.config import ProjectPaths, default_config_text
from cxo.database import counts, import_baseline, initialize_database
from cxo.git_state import GitError, collect_git_state, find_repo_root
from cxo.models import StageBaseline

app = typer.Typer(help="CXO — Codex eXecution Optimizer")
baseline_app = typer.Typer(help="Phase-0 baseline commands")
app.add_typer(baseline_app, name="baseline")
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
        paths.procedures_dir,
        paths.prompts_dir,
        paths.baseline_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    if force or not paths.config_path.exists():
        paths.config_path.write_text(default_config_text(root.name), encoding="utf-8")

    initialize_database(paths.db_path)
    console.print(f"[green]Initialized CXO[/green] at {paths.cxo_dir}")
    console.print("Privacy mode: [bold]private[/bold]; third-party cloud providers: [bold]off[/bold]")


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
        table.add_row("Changed files", str(len(git_payload.get("changed_files", []))))
    else:
        table.add_row("Git", f"unavailable: {git_payload['error']}")
    table.add_row("Baseline stages", str(db_counts["stages"]))
    table.add_row("Runs", str(db_counts["runs"]))
    table.add_row("Procedures", str(db_counts["procedures"]))
    console.print(table)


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
