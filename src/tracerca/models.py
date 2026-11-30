"""The shared boundary: collectors, API and evaluators exchange these models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def new_id() -> str:
    return uuid4().hex


def utc_now() -> datetime:
    return datetime.now(UTC)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Event(Model):
    id: str = Field(default_factory=new_id, min_length=1, max_length=128)
    sequence: int = Field(default=0, ge=0)
    kind: str = Field(min_length=1, max_length=80)
    timestamp: datetime = Field(default_factory=utc_now)
    span_id: str | None = None
    parent_span_id: str | None = None
    name: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class TraceRun(Model):
    id: str = Field(default_factory=new_id, min_length=1, max_length=128)
    project: str = Field(default="relyquery", min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=8000)
    source: Literal["live", "offline", "historical", "fault_injection", "imported", "replay"] = (
        "imported"
    )
    status: Literal["running", "completed", "error", "cancelled"] = "completed"
    final_response: str = ""
    error: str | None = None
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    messages: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)
    events: list[Event] = Field(default_factory=list, max_length=10000)
    assessment: dict[str, Any] = Field(default_factory=dict)
    replay_of: str | None = None

    @field_validator("messages")
    @classmethod
    def validate_message_types(cls, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for message in messages:
            if "type" in message and not isinstance(message["type"], str):
                raise ValueError("Message type must be a string")
        return messages

    @model_validator(mode="after")
    def unique_events(self) -> TraceRun:
        if len({event.id for event in self.events}) != len(self.events):
            raise ValueError("Event IDs must be unique within a run")
        return self


class Evidence(Model):
    path: str = Field(description="RFC 6901 JSON pointer into the TraceRun JSON")
    note: str = ""


class Finding(Model):
    id: str = Field(default_factory=new_id)
    rule_id: str
    layer: Literal["model", "context", "tool", "orchestration", "data"]
    title: str
    explanation: str
    severity: Literal["info", "warning", "error"] = "warning"
    certainty: Literal["observed", "hypothesis", "validated"] = "observed"
    confidence: Literal["high", "medium", "unknown"] = "high"
    evidence: list[Evidence] = Field(default_factory=list)
    requires_experiment: bool = False
    is_failure: bool = True
    recovered: bool = False


class Diagnosis(Model):
    id: str = Field(default_factory=new_id)
    run_id: str
    generated_at: datetime = Field(default_factory=utc_now)
    task_status: Literal["passed", "failed", "unknown"] = "unknown"
    findings: list[Finding] = Field(default_factory=list)
    hypotheses: list[Finding] = Field(default_factory=list)
    unknown_reasons: list[str] = Field(default_factory=list)
    rule_version: str = "1.1"
    advisor_status: str = "disabled"


class Assertion(Model):
    kind: Literal[
        "json_equals",
        "json_exists",
        "text_contains",
        "text_not_contains",
        "number",
        "refusal",
        "protocol",
        "no_tool_success",
        "route",
    ]
    path: str = "/final_response"
    expected: Any = None
    tolerance: str = "0.01"
    tool_name: str | None = None


class RegressionCase(Model):
    id: str = Field(default_factory=new_id)
    name: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=8000)
    source_run_id: str | None = None
    assertions: list[Assertion] = Field(min_length=1, max_length=100)
    approval: Literal["draft", "approved"] = "draft"
    approved_by: str | None = None
    approved_at: datetime | None = None
    runner_config: dict[str, Any] = Field(
        default_factory=lambda: {"runner": "demo", "scenario": "success"}
    )
    dataset_sha256: str | None = None
    tags: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utc_now)


class CheckResult(Model):
    kind: str
    passed: bool
    message: str
    expected: Any = None
    actual: Any = None


class CaseResult(Model):
    case_id: str
    case_revision: int
    run_id: str | None = None
    passed: bool
    checks: list[CheckResult] = Field(default_factory=list)
    error: str | None = None


class EvaluationRun(Model):
    id: str = Field(default_factory=new_id)
    label: str
    variant: Literal["baseline", "regressed"] = "baseline"
    mode: Literal["offline", "live"] = "offline"
    created_at: datetime = Field(default_factory=utc_now)
    results: list[CaseResult] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Comparison(Model):
    baseline_id: str
    candidate_id: str
    comparable: bool
    reasons: list[str] = Field(default_factory=list)
    regressions: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    gate: Literal["pass", "fail", "warning", "incomparable"]
