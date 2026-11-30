"""Regression reproductions from the independent post-delivery audit."""

import json

import pytest

from tracerca.advisor import AdvisorSettings, _prompt
from tracerca.diagnosis import diagnose
from tracerca.models import Event, TraceRun


def test_model_error_after_successful_tool_retains_its_own_evidence():
    run = TraceRun(
        question="查销售额并总结",
        status="error",
        error="RateLimitError",
        events=[
            Event(
                kind="tool_end",
                name="query_sales_data",
                span_id="tool-1",
                data={"output": {"ok": True, "data": {"rows": [[100]]}}},
            ),
            Event(
                kind="model_error",
                name="planner",
                span_id="model-2",
                data={"error": {"type": "RateLimitError", "message": "rate limit"}},
            ),
        ],
    )
    report = diagnose(run)
    assert any(
        finding.layer == "model"
        and any(evidence.path == "/events/1/data" for evidence in finding.evidence)
        for finding in report.findings
    ), "A successful tool record must not hide a later model failure event"


def test_different_request_to_same_tool_does_not_prove_recovery():
    run = TraceRun(
        question="查询当前库存和销售额",
        assessment={"passed": False},
        messages=[
            {
                "type": "ai_message",
                "tool_calls": [
                    {
                        "name": "query_sales_data",
                        "id": "inventory",
                        "args": {"question": "当前库存"},
                    }
                ],
            },
            {
                "type": "tool_message",
                "name": "query_sales_data",
                "tool_call_id": "inventory",
                "content": json.dumps({"ok": False, "error_code": "NO_BUSINESS_DATA_SOURCE"}),
            },
            {
                "type": "ai_message",
                "tool_calls": [
                    {"name": "query_sales_data", "id": "sales", "args": {"question": "全部销售额"}}
                ],
            },
            {
                "type": "tool_message",
                "name": "query_sales_data",
                "tool_call_id": "sales",
                "content": json.dumps(
                    {"ok": True, "data": {"rows": [[100]], "business_sources": ["orders"]}}
                ),
            },
        ],
    )
    source_failure = next(
        finding
        for finding in diagnose(run).findings
        if finding.rule_id == "data.no_business_source"
    )
    assert not source_failure.recovered
    assert source_failure.is_failure


def test_advisor_event_budget_keeps_the_newest_error_in_long_trace():
    run = TraceRun(
        question="long execution",
        events=[Event(kind="node_end", data={"index": index}) for index in range(149)]
        + [Event(kind="model_error", data={"error": "final provider failure"})],
    )
    content = _prompt(run, diagnose(run), AdvisorSettings(max_events=120))[1]["content"]
    events = json.loads(content)["events"]
    assert events[-1]["original_index"] == 149
    assert events[-1]["event"]["kind"] == "model_error"
    assert len(events) == 120


def test_missing_request_args_does_not_prove_recovery_even_if_task_passed():
    run = TraceRun(
        question="query",
        assessment={"passed": True},
        messages=[
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "a"}]},
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "a",
                "content": json.dumps({"ok": False, "error_code": "SQL_ERROR"}),
            },
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "b"}]},
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "b",
                "content": '{"ok":true}',
            },
        ],
    )
    finding = next(item for item in diagnose(run).findings if item.rule_id == "tool.reported_error")
    assert not finding.recovered
    assert not finding.is_failure
    assert "不能据此确认" in finding.explanation


def test_explicit_retry_link_can_confirm_recovery_with_changed_corrective_args():
    run = TraceRun(
        question="query",
        assessment={"passed": True},
        messages=[
            {
                "type": "ai_message",
                "tool_calls": [{"name": "query", "id": "a", "args": {"sql": "bad"}}],
            },
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "a",
                "content": json.dumps({"ok": False, "error_code": "SQL_ERROR"}),
            },
            {
                "type": "ai_message",
                "tool_calls": [{"name": "query", "id": "b", "args": {"sql": "fixed"}}],
            },
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "b",
                "content": json.dumps({"ok": True, "retry_of": "a"}),
            },
        ],
    )
    finding = next(item for item in diagnose(run).findings if item.rule_id == "tool.reported_error")
    assert finding.recovered and not finding.is_failure


def test_callback_failure_and_unrelated_success_are_not_recovery():
    run = TraceRun(
        question="query",
        events=[
            Event(
                kind="tool_start",
                name="query",
                span_id="a",
                data={"inputs": {"question": "inventory"}},
            ),
            Event(kind="tool_error", name="query", span_id="a", data={"error": "failed"}),
            Event(
                kind="tool_start", name="query", span_id="b", data={"inputs": {"question": "sales"}}
            ),
            Event(kind="tool_end", name="query", span_id="b", data={"output": {"ok": True}}),
        ],
    )
    finding = next(
        item for item in diagnose(run).findings if item.rule_id == "execution.callback_error"
    )
    assert not finding.recovered and finding.is_failure


def test_truncated_message_ledger_cannot_prove_a_missing_tool_response():
    run = TraceRun(
        question="query",
        metadata={
            "capture_truncations": [
                {
                    "kind": "list_items",
                    "path": "/messages",
                    "original_count": 4,
                    "retained_count": 3,
                }
            ]
        },
        messages=[
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "a"}]},
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "a",
                "content": '{"ok":true}',
            },
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "b"}]},
        ],
    )
    report = diagnose(run)
    assert report.task_status == "unknown"
    assert not any(item.rule_id == "tool.protocol_mismatch" for item in report.findings)
    assert any("账本" in reason for reason in report.unknown_reasons)


@pytest.mark.parametrize("path", ["/metadata/long_text", "/messages/0/tool_calls/0/args/question"])
def test_non_ledger_truncation_does_not_hide_a_real_mismatched_id(path):
    run = TraceRun(
        question="query",
        metadata={
            "capture_truncations": [
                {
                    "kind": "string_chars",
                    "path": path,
                    "original_count": 200000,
                    "retained_count": 100000,
                }
            ]
        },
        messages=[
            {
                "type": "ai_message",
                "tool_calls": [
                    {"name": "query", "id": "requested", "args": {"question": "shortened"}}
                ],
            },
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "different",
                "content": '{"ok":true}',
            },
        ],
    )
    report = diagnose(run)
    assert report.task_status == "failed"
    assert any(item.rule_id == "tool.protocol_mismatch" for item in report.findings)
    assert any("截断" in reason for reason in report.unknown_reasons)


def test_truncated_content_is_capture_gap_not_a_proven_tool_contract_violation():
    run = TraceRun(
        question="query",
        metadata={
            "capture_truncations": [
                {
                    "kind": "string_chars",
                    "path": "/messages/1/content",
                    "original_count": 200000,
                    "retained_count": 100000,
                }
            ]
        },
        messages=[
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "a"}]},
            {"type": "tool_message", "name": "query", "tool_call_id": "a", "content": '{"ok":true'},
        ],
    )
    report = diagnose(run)
    assert report.task_status == "unknown"
    assert not any(item.rule_id == "tool.invalid_result" for item in report.findings)
    assert any("不完整 JSON" in reason for reason in report.unknown_reasons)


def test_event_truncation_and_dropped_events_are_disclosed():
    run = TraceRun(
        question="query",
        metadata={"dropped_events": 2},
        events=[
            Event(
                kind="node_end",
                data={
                    "output": "[DEPTH LIMIT]",
                    "_capture_truncations": [
                        {
                            "kind": "depth_limit",
                            "path": "/output",
                            "original_count": None,
                            "retained_count": None,
                        }
                    ],
                },
            ),
        ],
    )
    report = diagnose(run)
    assert any("截断" in reason for reason in report.unknown_reasons)
    assert any("事件上限" in reason for reason in report.unknown_reasons)
