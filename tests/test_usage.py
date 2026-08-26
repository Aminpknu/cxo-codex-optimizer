from __future__ import annotations

from collections.abc import Mapping

import pytest
from typer.testing import CliRunner

from cxo.app_server import (
    DEFAULT_APP_SERVER_TIMEOUT_SECONDS,
    AppServerClient,
    AppServerError,
    AppServerTimeout,
)
from cxo.cli import app
from cxo.telemetry import AccountTelemetry, parse_telemetry, remaining_percent, render_usage_json

runner = CliRunner()


class FakeTransport:
    def __init__(self, responses: list[Mapping[str, object]]) -> None:
        self.responses = responses
        self.sent: list[Mapping[str, object]] = []

    def send(self, message: Mapping[str, object]) -> None:
        self.sent.append(message)

    def receive(self, timeout: float) -> Mapping[str, object]:
        assert timeout == DEFAULT_APP_SERVER_TIMEOUT_SECONDS
        return self.responses.pop(0)

    def close(self) -> None:
        raise AssertionError("A supplied transport must not be closed by the client")


class TimeoutTransport(FakeTransport):
    def __init__(self) -> None:
        super().__init__([])
        self.closed = 0

    def receive(self, timeout: float) -> Mapping[str, object]:
        raise AppServerTimeout("Timed out waiting for the local Codex App Server.")

    def close(self) -> None:
        self.closed += 1


class ClosableTransport(FakeTransport):
    def __init__(self, responses: list[Mapping[str, object]]) -> None:
        super().__init__(responses)
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_client_performs_handshake_then_only_reads_account_methods() -> None:
    transport = FakeTransport(
        [
            {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "codex"}}},
            {"jsonrpc": "2.0", "id": 2, "result": {"rateLimits": {}}},
            {"jsonrpc": "2.0", "id": 3, "result": {"usage": {}}},
        ]
    )

    with AppServerClient(transport=transport) as client:
        assert client.read_account_telemetry() == ({"rateLimits": {}}, {"usage": {}})

    assert [message["method"] for message in transport.sent] == [
        "initialize",
        "initialized",
        "account/rateLimits/read",
        "account/usage/read",
    ]
    assert transport.sent[0]["params"] == {
        "clientInfo": {"name": "cxo", "version": "0.3.0"},
        "capabilities": {},
    }


def test_startup_timeout_retries_once_with_a_fresh_cleaned_up_process() -> None:
    first = TimeoutTransport()
    second = ClosableTransport(
        [
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {"jsonrpc": "2.0", "id": 2, "result": {"rateLimits": {}}},
            {"jsonrpc": "2.0", "id": 3, "result": {"usage": {}}},
        ]
    )
    attempts = iter([first, second])

    with AppServerClient(
        command=["codex", "app-server"], transport_factory=lambda _: next(attempts)
    ) as client:
        assert client.read_account_telemetry() == ({"rateLimits": {}}, {"usage": {}})

    assert first.closed == 1
    assert second.closed == 1


def test_two_startup_timeouts_return_the_existing_timeout_error_and_clean_up() -> None:
    first = TimeoutTransport()
    second = TimeoutTransport()
    attempts = iter([first, second])

    with pytest.raises(AppServerTimeout, match="Timed out waiting"):
        with AppServerClient(
            command=["codex", "app-server"], transport_factory=lambda _: next(attempts)
        ):
            pass

    assert first.closed == 1
    assert second.closed == 1


def test_non_timeout_initialization_failure_is_not_retried_and_is_cleaned_up() -> None:
    first = ClosableTransport([{"jsonrpc": "2.0", "id": 1, "error": {"code": -32600}}])
    created = 0

    def factory(_: object) -> ClosableTransport:
        nonlocal created
        created += 1
        return first

    with pytest.raises(AppServerError, match="initialization failed"):
        with AppServerClient(command=["codex", "app-server"], transport_factory=factory):
            pass

    assert created == 1
    assert first.closed == 1


def test_client_reports_missing_codex(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cxo.app_server.resolve_codex_executable", lambda: None)

    with pytest.raises(AppServerError, match="not installed"):
        with AppServerClient():
            pass


def test_client_reports_unsupported_account_authentication() -> None:
    transport = FakeTransport(
        [
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {"jsonrpc": "2.0", "id": 2, "error": {"code": -32601}},
        ]
    )

    with AppServerClient(transport=transport) as client:
        with pytest.raises(AppServerError, match="authentication mode"):
            client.read_account_telemetry()


def test_client_keeps_rate_limits_when_account_usage_is_unavailable() -> None:
    transport = FakeTransport(
        [
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {"jsonrpc": "2.0", "id": 2, "result": {"rateLimits": {"primary": {}}}},
            {"jsonrpc": "2.0", "id": 3, "error": {"code": -32601}},
        ]
    )

    with AppServerClient(transport=transport) as client:
        rate_limits, account_usage = client.read_account_telemetry()

    assert rate_limits == {"rateLimits": {"primary": {}}}
    assert account_usage is None


def test_telemetry_parsing_keeps_unknowns_and_all_buckets_separate() -> None:
    telemetry = parse_telemetry(
        {
            "rateLimits": {
                "short": {
                    "name": "Five hour",
                    "usedPercent": 25,
                    "windowDurationMins": 300,
                    "resetsAt": 1_800_000_000,
                    "reached": False,
                },
                "long": {"usedPercent": None, "resetsAt": None},
            }
        },
        {"usage": {"summary": {"requests": 4}, "dailyTokenBuckets": [{"date": "2026-08-19"}]}},
    )

    assert [(bucket.bucket_id, bucket.used_percent) for bucket in telemetry.rate_limits] == [
        ("short", 25.0),
        ("long", None),
    ]
    assert remaining_percent(25) == 75
    assert remaining_percent(None) is None
    rendered = render_usage_json(telemetry)
    assert '"dailyTokenBuckets"' in rendered
    assert '"remaining_percent": 75.0' in rendered
    assert '"used_percent": null' in rendered


def test_usage_command_displays_summary_without_initializing_project(monkeypatch: object) -> None:
    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read_account_telemetry(self) -> tuple[object, object]:
            return (
                {"rateLimits": [{"id": "primary", "usedPercent": 12, "reached": False}]},
                {"usage": {"dailyTokenBuckets": [{"date": "2026-08-19", "tokens": 123}]}},
            )

    monkeypatch.setattr("cxo.cli.AppServerClient", FakeClient)
    result = runner.invoke(app, ["usage", "--json"])

    assert result.exit_code == 0, result.output
    assert '"bucket_id": "primary"' in result.output
    assert '"remaining_percent": 88.0' in result.output
    assert '"dailyTokenBuckets"' in result.output


def test_text_and_json_present_the_same_acquired_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    telemetry = AccountTelemetry(rate_limits=[], usage=None)
    received: list[AccountTelemetry] = []

    monkeypatch.setattr("cxo.cli._acquire_usage_telemetry", lambda: telemetry)
    monkeypatch.setattr("cxo.cli._render_usage_text", lambda value: received.append(value))
    monkeypatch.setattr(
        "cxo.cli.render_usage_json", lambda value: received.append(value) or "{}"
    )

    text_result = runner.invoke(app, ["usage"])
    json_result = runner.invoke(app, ["usage", "--json"])

    assert text_result.exit_code == 0, text_result.output
    assert json_result.exit_code == 0, json_result.output
    assert received == [telemetry, telemetry]
    assert received[0] is received[1]


def test_usage_command_preserves_rate_limits_when_usage_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read_account_telemetry(self) -> tuple[object, object | None]:
            return ({"rateLimits": [{"id": "primary", "usedPercent": 12}]}, None)

    monkeypatch.setattr("cxo.cli.AppServerClient", FakeClient)
    text_result = runner.invoke(app, ["usage"])
    json_result = runner.invoke(app, ["usage", "--json"])

    assert text_result.exit_code == 0, text_result.output
    assert "primary" in text_result.output
    assert "null" in text_result.output
    assert json_result.exit_code == 0, json_result.output
    assert '"bucket_id": "primary"' in json_result.output
    assert '"usage": null' in json_result.output
