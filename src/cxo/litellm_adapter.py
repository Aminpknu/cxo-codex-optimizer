"""Optional, deliberately dormant LiteLLM boundary for a future execution phase."""

from __future__ import annotations

from importlib.util import find_spec


class LiteLLMUnavailable(RuntimeError):
    pass


def availability() -> bool:
    """Check installation only; do not instantiate clients or perform network I/O."""
    return find_spec("litellm") is not None
