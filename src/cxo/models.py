from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

StageStatus = Literal["PASS", "FAIL", "PARTIAL", "UNKNOWN"]
RunStatus = Literal["SUCCESS", "FAIL", "UNKNOWN"]


class UsageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    cache_write_input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_output_tokens: int | None = Field(default=None, ge=0)
    credits: float | None = Field(default=None, ge=0)


class ExecutionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    reasoning: str | None = None
    retries: int | None = Field(default=None, ge=0)


class VerificationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tests: str | None = None
    quality_gates: list[str] = Field(default_factory=list)


class RunTelemetry(BaseModel):
    """Structured, non-transcript telemetry imported from one Codex JSONL stream."""

    model_config = ConfigDict(extra="forbid")

    source_path: str
    source: str | None = None
    role: str | None = None
    parent_thread_id: str | None = None
    thread_id: str | None = None
    session_id: str | None = None
    status: RunStatus = "UNKNOWN"
    event_count: int = Field(ge=0)
    started_at: str | None = None
    ended_at: str | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    model_effort_transitions: list[tuple[str | None, str | None]] = Field(default_factory=list)
    usage: UsageRecord = Field(default_factory=UsageRecord)


class StageBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str
    stage_id: str
    objective: str
    status: StageStatus = "UNKNOWN"
    start_commit: str | None = None
    end_commit: str | None = None
    capture_started_at: str | None = None
    capture_finished_at: str | None = None
    changed_files_count: int | None = Field(default=None, ge=0)
    changed_files: list[str] = Field(default_factory=list)
    verification: VerificationRecord = Field(default_factory=VerificationRecord)
    execution: ExecutionRecord = Field(default_factory=ExecutionRecord)
    usage: UsageRecord = Field(default_factory=UsageRecord)
    telemetry_runs: list[RunTelemetry] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    failed_approaches: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    source_note: str | None = None
