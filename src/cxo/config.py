from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

CXO_DIRNAME = ".cxo"
DB_FILENAME = "cxo.sqlite"
CONFIG_FILENAME = "config.toml"
PROVIDERS_FILENAME = "providers.json"


@dataclass(frozen=True)
class ProjectPaths:
    root: Path

    @property
    def cxo_dir(self) -> Path:
        return self.root / CXO_DIRNAME

    @property
    def db_path(self) -> Path:
        return self.cxo_dir / DB_FILENAME

    @property
    def config_path(self) -> Path:
        return self.cxo_dir / CONFIG_FILENAME

    @property
    def providers_path(self) -> Path:
        """Private provider metadata only; credentials never belong here."""
        return self.cxo_dir / PROVIDERS_FILENAME

    @property
    def stages_dir(self) -> Path:
        return self.cxo_dir / "stages"

    @property
    def handoffs_dir(self) -> Path:
        return self.cxo_dir / "handoffs"

    @property
    def preflights_dir(self) -> Path:
        return self.cxo_dir / "preflights"

    @property
    def procedures_dir(self) -> Path:
        return self.cxo_dir / "procedures"

    @property
    def prompts_dir(self) -> Path:
        return self.cxo_dir / "prompts"

    @property
    def reports_dir(self) -> Path:
        return self.cxo_dir / "reports"

    @property
    def baseline_dir(self) -> Path:
        return self.cxo_dir / "baseline"

    @property
    def benchmarks_dir(self) -> Path:
        """Private benchmark cases, artifacts, and model metadata."""
        return self.cxo_dir / "benchmarks"

    @property
    def benchmark_cases_dir(self) -> Path:
        return self.benchmarks_dir / "cases"

    @property
    def benchmark_artifacts_dir(self) -> Path:
        return self.benchmarks_dir / "artifacts"

    @property
    def benchmark_models_path(self) -> Path:
        return self.benchmarks_dir / "models.json"


def default_config_text(project_name: str) -> str:
    return f'''project_name = "{project_name}"
privacy_mode = "private"

[baseline]
primary_metric = "codex_credits_per_successful_stage"

[routing]
enabled = false
mode = "shadow"

[providers]
third_party_cloud_enabled = false
'''


def routing_mode(path: Path) -> str:
    """Read the narrow, safe P6A mode setting; malformed or missing means shadow."""
    if not path.exists():
        return "shadow"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        routing = raw.get("routing", {})
        mode = routing.get("mode", "shadow") if isinstance(routing, dict) else "shadow"
        return mode if mode in {"shadow", "adaptive"} else "shadow"
    except (OSError, tomllib.TOMLDecodeError):
        return "shadow"
