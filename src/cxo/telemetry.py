"""Parsing and presentation helpers for read-only Codex account telemetry."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict


class RateLimitBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket_id: str | None = None
    name: str | None = None
    used_percent: float | None = None
    window_duration: object | None = None
    resets_at: object | None = None
    reached: bool | None = None


class AccountTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rate_limits: list[RateLimitBucket]
    usage: object | None = None


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _first(data: Mapping[str, object], *keys: str) -> object | None:
    for key in keys:
        if key in data:
            return data[key]
    return None


def _optional_str(value: object | None) -> str | None:
    return value if isinstance(value, str) else None


def _optional_bool(value: object | None) -> bool | None:
    return value if isinstance(value, bool) else None


def _rate_limit_items(response: object) -> list[tuple[str | None, Mapping[str, object]]]:
    root = _mapping(response)
    values = _first(root, "rateLimits", "buckets")
    if values is None:
        values = root
    if isinstance(values, list):
        return [(None, item) for item in values if isinstance(item, Mapping)]
    if isinstance(values, Mapping):
        nested = values.get("buckets")
        if isinstance(nested, list):
            return [(None, item) for item in nested if isinstance(item, Mapping)]
        return [(str(key), item) for key, item in values.items() if isinstance(item, Mapping)]
    return []


def parse_telemetry(rate_limits_response: object, usage_response: object) -> AccountTelemetry:
    """Parse documented fields conservatively; absent data remains ``None``."""
    buckets: list[RateLimitBucket] = []
    for fallback_id, item in _rate_limit_items(rate_limits_response):
        limit = _mapping(item.get("limit"))
        source = {**limit, **item}
        used = _first(source, "usedPercent", "used_percent")
        buckets.append(
            RateLimitBucket(
                bucket_id=_optional_str(_first(source, "id", "bucketId")) or fallback_id,
                name=_optional_str(_first(source, "name", "label", "displayName")),
                used_percent=float(used) if isinstance(used, int | float) else None,
                window_duration=_first(
                    source, "windowDuration", "windowDurationMins", "windowDurationMinutes"
                ),
                resets_at=_first(source, "resetsAt", "resetAt", "resetTimestamp"),
                reached=_optional_bool(_first(source, "reached", "isReached", "rateLimitReached")),
            )
        )
    usage_root = _mapping(usage_response)
    return AccountTelemetry(rate_limits=buckets, usage=usage_root.get("usage", usage_response))


def remaining_percent(used_percent: float | None) -> float | None:
    return max(0.0, min(100.0, 100.0 - used_percent)) if used_percent is not None else None


def format_unknown(value: object | None) -> str:
    return "unknown" if value is None else str(value)


def format_reset_timestamp(value: object | None) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, int | float):
        timestamp = value / 1000 if value > 10_000_000_000 else value
        try:
            return (
                datetime.fromtimestamp(timestamp, tz=UTC)
                .astimezone()
                .isoformat(timespec="seconds")
            )
        except (OverflowError, OSError, ValueError):
            return str(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone().isoformat(timespec="seconds")
        except ValueError:
            pass
    return str(value)


def render_usage_json(telemetry: AccountTelemetry) -> str:
    """Provide an exact machine-readable form without adding inferred values."""
    payload = telemetry.model_dump(mode="json")
    for bucket in payload["rate_limits"]:
        bucket["remaining_percent"] = remaining_percent(bucket["used_percent"])
        bucket["reset_local"] = format_reset_timestamp(bucket["resets_at"])
    return json.dumps(payload, indent=2, default=str)
