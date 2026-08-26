"""Minimal read-only client for the local Codex App Server JSONL protocol."""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from cxo.codex_launcher import CodexLaunchError, codex_command, resolve_codex_executable

DEFAULT_APP_SERVER_TIMEOUT_SECONDS = 15.0


class AppServerError(RuntimeError):
    """Raised when the local Codex App Server cannot satisfy a request."""

class AppServerTimeout(AppServerError):
    """Raised when the local Codex App Server does not respond in time."""



class AccountUsageUnavailable(AppServerError):
    """Raised when the optional account token-usage endpoint is unavailable."""


class JsonlTransport(Protocol):
    def send(self, message: Mapping[str, object]) -> None: ...

    def receive(self, timeout: float) -> Mapping[str, object]: ...

    def close(self) -> None: ...


class _SubprocessJsonlTransport:
    def __init__(self, command: Sequence[str]) -> None:
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise AppServerError("Unable to start the local Codex App Server.") from exc
        if self._process.stdin is None or self._process.stdout is None:
            self.close()
            raise AppServerError("Unable to open the local Codex App Server JSONL transport.")
        self._messages: queue.Queue[Mapping[str, object] | BaseException | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self._process.stdout is not None
        try:
            for line in self._process.stdout:
                if line.strip():
                    decoded = json.loads(line)
                    if isinstance(decoded, dict):
                        self._messages.put(decoded)
            self._messages.put(None)
        except (OSError, json.JSONDecodeError) as exc:
            self._messages.put(exc)

    def send(self, message: Mapping[str, object]) -> None:
        if self._process.poll() is not None:
            raise AppServerError("The local Codex App Server exited before responding.")
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            self._process.stdin.flush()
        except OSError as exc:
            raise AppServerError("Unable to write to the local Codex App Server.") from exc

    def receive(self, timeout: float) -> Mapping[str, object]:
        try:
            message = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise AppServerTimeout("Timed out waiting for the local Codex App Server.") from exc
        if message is None:
            raise AppServerError("The local Codex App Server exited before responding.")
        if isinstance(message, BaseException):
            raise AppServerError(
                "The local Codex App Server returned invalid JSONL output."
            ) from message
        return message

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()


@dataclass
class AppServerClient:
    """Perform the App Server handshake and read stable account endpoints only."""

    command: Sequence[str] | None = None
    timeout: float = DEFAULT_APP_SERVER_TIMEOUT_SECONDS
    transport: JsonlTransport | None = None
    transport_factory: Callable[[Sequence[str]], JsonlTransport] = _SubprocessJsonlTransport

    def __post_init__(self) -> None:
        self._next_id = 1
        self._owns_transport = self.transport is None

    def __enter__(self) -> AppServerClient:
        if self.transport is not None:
            self._initialize()
            return self

        executable = self.command[0] if self.command else resolve_codex_executable()
        if executable is None:
            raise AppServerError(
                "Codex is not installed or is not available on PATH; cannot read account usage."
            )
        try:
            command = list(self.command) if self.command else codex_command(["app-server"])
        except CodexLaunchError as exc:
            raise AppServerError("Unable to start the local Codex App Server.") from exc
        self._start_with_one_timeout_retry(command)
        return self

    def __exit__(self, *_: object) -> None:
        if self._owns_transport and self.transport is not None:
            self.transport.close()

    def _start_with_one_timeout_retry(self, command: Sequence[str]) -> None:
        for attempt in range(2):
            try:
                self._start_and_initialize(command)
                return
            except AppServerTimeout:
                if attempt == 1:
                    raise
        raise AssertionError("App Server retry loop exited unexpectedly")

    def _start_and_initialize(self, command: Sequence[str]) -> None:
        transport = self.transport_factory(command)
        self.transport = transport
        self._next_id = 1
        try:
            self._initialize()
        except BaseException:
            transport.close()
            self.transport = None
            raise

    def _initialize(self) -> None:
        response = self._request(
            "initialize",
            {
                "clientInfo": {"name": "cxo", "version": "0.3.0"},
                "capabilities": {},
            },
        )
        if not isinstance(response, Mapping):
            raise AppServerError("The local Codex App Server initialization response was invalid.")
        assert self.transport is not None
        self.transport.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

    def _request(self, method: str, params: Mapping[str, object] | None = None) -> object:
        assert self.transport is not None
        request_id = self._next_id
        self._next_id += 1
        message: dict[str, object] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = dict(params)
        self.transport.send(message)
        while True:
            response = self.transport.receive(self.timeout)
            if response.get("id") != request_id:
                continue  # Server notifications are allowed on the same JSONL stream.
            if "error" in response:
                if method == "account/usage/read":
                    raise AccountUsageUnavailable(
                        "Codex account token usage is unavailable for the current "
                        "authentication mode."
                    )
                if method.startswith("account/"):
                    raise AppServerError(
                        "Codex account usage is unavailable for the current authentication mode."
                    )
                raise AppServerError("The local Codex App Server initialization failed.")
            if "result" not in response:
                raise AppServerError("The local Codex App Server returned an invalid response.")
            return response["result"]

    def read_account_telemetry(self) -> tuple[object, object | None]:
        """Read rate-limit and usage data without creating a Codex task or turn."""
        rate_limits = self._request("account/rateLimits/read", {})
        try:
            account_usage = self._request("account/usage/read", {})
        except AppServerError:
            account_usage = None
        return rate_limits, account_usage

    def list_project_threads(self, cwd: str) -> object:
        """Read persisted thread metadata only; this never resumes or starts a thread."""
        return self._request("thread/list", {"cwd": cwd, "limit": 100})
