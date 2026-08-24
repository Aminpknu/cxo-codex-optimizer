"""Provider-neutral metadata registry.  Loading it never contacts a provider."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

RouteTier = Literal[
    "deterministic", "cheap-local", "cheap-coding", "codex-luna", "codex-terra", "codex-sol"
]


class ProviderModel(BaseModel):
    """A configured model's non-secret capability and privacy metadata."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str
    model_id: str
    tier: RouteTier
    enabled: bool = True
    local: bool
    coding_capable: bool
    context_window: int | None = Field(default=None, ge=1)
    input_cost_per_million: float | None = Field(default=None, ge=0)
    output_cost_per_million: float | None = Field(default=None, ge=0)
    privacy: str
    endpoint: str | None = None
    notes: str | None = None


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[ProviderModel] = Field(default_factory=list)


def builtin_registry() -> list[ProviderModel]:
    """Return placeholders, not claims that any external provider is configured."""
    return [
        ProviderModel(
            provider_id="builtin",
            model_id="deterministic",
            tier="deterministic",
            enabled=True,
            local=True,
            coding_capable=False,
            privacy="local",
            notes="Built-in CXO rules.",
        ),
        ProviderModel(
            provider_id="placeholder",
            model_id="cheap-local",
            tier="cheap-local",
            enabled=False,
            local=True,
            coding_capable=False,
            privacy="configuration-dependent",
            notes="Configure a local or low-cost provider before use.",
        ),
        ProviderModel(
            provider_id="placeholder",
            model_id="cheap-coding",
            tier="cheap-coding",
            enabled=False,
            local=False,
            coding_capable=True,
            privacy="configuration-dependent",
            notes="Configure a provider before use.",
        ),
        ProviderModel(
            provider_id="codex",
            model_id="luna",
            tier="codex-luna",
            enabled=False,
            local=False,
            coding_capable=True,
            privacy="Codex account policy",
            notes="Normalized Codex tier placeholder.",
        ),
        ProviderModel(
            provider_id="codex",
            model_id="terra",
            tier="codex-terra",
            enabled=False,
            local=False,
            coding_capable=True,
            privacy="Codex account policy",
            notes="Normalized Codex tier placeholder.",
        ),
        ProviderModel(
            provider_id="codex",
            model_id="sol",
            tier="codex-sol",
            enabled=False,
            local=False,
            coding_capable=True,
            privacy="Codex account policy",
            notes="Normalized Codex tier placeholder.",
        ),
    ]


def default_provider_config_text() -> str:
    """Return an intentionally empty, credential-free configuration template."""
    return json.dumps({"models": []}, indent=2) + "\n"


def load_registry(path: Path) -> tuple[list[ProviderModel], str, str | None]:
    """Load metadata-only config, falling back safely if absent or invalid."""
    if not path.exists():
        return builtin_registry(), "built-in", None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("top-level JSON value must be an object")
        prohibited = {"api_key", "apikey", "token", "password", "secret", "auth"}
        if _contains_prohibited_key(raw, prohibited):
            raise ValueError("provider config must contain metadata only, never credentials")
        config = ProviderConfig.model_validate(raw)
    except (OSError, ValueError, json.JSONDecodeError, ValidationError) as exc:
        return builtin_registry(), "built-in-fallback", str(exc)
    return config.models + builtin_registry(), str(path), None


def _contains_prohibited_key(value: object, prohibited: set[str]) -> bool:
    if isinstance(value, dict):
        return any(
            str(key).casefold() in prohibited or _contains_prohibited_key(item, prohibited)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_prohibited_key(item, prohibited) for item in value)
    return False
