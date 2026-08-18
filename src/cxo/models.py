from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


StageStatus = Literal["PASS", "FAIL", "PARTIAL", "UNKNOWN"]


class UsageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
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


class StageBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str
    stage_id: str
    objective: str
    status: StageStatus = "UNKNOWN"
    start_commit: str | None = None
    end_commit: str | None = None
    changed_files_count: int | None = Field(default=None, ge=0)
    changed_files: list[str] = Field(default_factory=list)
    verification: VerificationRecord = Field(default_factory=VerificationRecord)
    execution: ExecutionRecord = Field(default_factory=ExecutionRecord)
    usage: UsageRecord = Field(default_factory=UsageRecord)
    decisions: list[str] = Field(default_factory=list)
    failed_approaches: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    source_note: str | None = None
