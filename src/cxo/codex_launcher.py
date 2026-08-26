"""Platform-safe local Codex CLI command construction.

Windows npm installs expose Codex as a ``.cmd`` shim, which cannot be passed
directly to ``subprocess``.  This module keeps the required ``cmd.exe`` boundary
small and builds its sole command string from a tokenized argument list.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path


class CodexLaunchError(RuntimeError):
    """The locally installed Codex CLI cannot be resolved or launched."""


def is_windows() -> bool:
    return os.name == "nt"


def resolve_codex_executable(*, windows: bool | None = None) -> str | None:
    """Resolve Codex deterministically, including Windows npm ``codex.cmd`` shims."""
    windows = is_windows() if windows is None else windows
    candidates = ("codex.cmd", "codex") if windows else ("codex",)
    return next((found for candidate in candidates if (found := shutil.which(candidate))), None)


def codex_command(
    arguments: Sequence[str],
    *,
    executable: str | None = None,
    windows: bool | None = None,
) -> list[str]:
    """Build an argv list for Codex without a broad shell invocation.

    ``cmd.exe`` is used only when the resolved executable is a batch/npm shim.
    Its command payload is generated with ``list2cmdline`` from exact argument
    tokens, preserving spaces and quoting without accepting a caller shell string.
    """
    windows = is_windows() if windows is None else windows
    resolved = executable or resolve_codex_executable(windows=windows)
    if resolved is None:
        raise CodexLaunchError("Codex executable is not installed or available on PATH.")
    command = [resolved, *arguments]
    suffix = Path(resolved).suffix.casefold()
    if windows and suffix in {".cmd", ".bat"}:
        return ["cmd.exe", "/d", "/s", "/c", subprocess.list2cmdline(command)]
    return command
