import json

import pytest

from tracerca.diagnosis import diagnose, protocol_check, resolve_pointer
from tracerca.models import Event, TraceRun


def tool_messages(payloads, names=None):
    names = names or ["query_sales_data"] * len(payloads)
    result = []
    for index, (payload, name) in enumerate(zip(payloads, names, strict=True)):
        identifier = f"call-{index}"
        result.extend(
            [
                {
                    "type": "ai_message",
                    "tool_calls": [
                        {"name": name, "id": identifier, "args": {"question": "same sales request"}}
                    ],
                },
                {
                    "type": "tool_message",
                    "name": name,
                    "tool_call_id": identifier,
                    "content": json.dumps(payload),
                },
            ]
        )
    return result


def assert_evidence_resolves(run, report):
    for finding in report.findings + report.hypotheses:
        assert finding.evidence
        for reference in finding.evidence:
            resolve_pointer(run.model_dump(mode="json"), reference.path)


def test_json_pointer_supports_escaping_empty_key_and_root():
    document = {"a/b": {"~key": [{"": 42}]}, "~1": "literal"}
    assert resolve_pointer(document, "/a~1b/~0key/0/") == 42
    assert resolve_pointer(document, "/~01") == "literal"
    assert resolve_pointer(document, "") is document


@pytest.mark.parametrize(
    "pointer", ["missing", "/a/~2", "/a/01", "/a/-", "/a/-1", "/a/2", "/a/0/x"]
)
def test_json_pointer_rejects_invalid_or_missing_paths(pointer):
    with pytest.raises(ValueError):
        resolve_pointer({"a": [1]}, pointer)


def test_completed_without_business_oracle_is_unknown():
    run = TraceRun(question="How many orders?", status="completed", final_response="42")
    report = diagnose(run)
    assert report.task_status == "unknown"
    assert report.unknown_reasons
    assert not report.findings


def test_correct_refusal_is_not_failure_even_with_error_status():
    run = TraceRun(
        question="inventory",
        status="error",
        error="NO_BUSINESS_DATA_SOURCE",
        messages=tool_messages([{"ok": False, "error_code": "NO_BUSINESS_DATA_SOURCE"}]),
        assessment={"passed": True, "task_correct": True},
    )
    report = diagnose(run)
    assert report.task_status == "passed"
    assert report.findings[0].rule_id == "data.no_business_source"
    assert not any(item.is_failure for item in report.findings)
    assert_evidence_resolves(run, report)


def test_recovered_error_does_not_become_final_failure():
    run = TraceRun(
        question="sales",
        messages=tool_messages(
            [
                {"ok": False, "error_code": "SQL_TRANSIENT_ERROR"},
                {"ok": True, "data": {"rows": [[5]]}},
            ]
        ),
        assessment={"passed": True},
    )
    report = diagnose(run)
    error = next(item for item in report.findings if item.rule_id == "tool.reported_error")
    assert error.recovered and not error.is_failure
    assert len(error.evidence) == 2
    assert report.task_status == "passed"
    assert_evidence_resolves(run, report)


def test_protocol_mismatch_overrides_claimed_acceptance():
    messages = tool_messages([{"ok": True, "data": {}}])
    messages[-1]["tool_call_id"] = "different"
    run = TraceRun(question="sales", messages=messages, assessment={"passed": True})
    assert protocol_check(run)[0] is False
    report = diagnose(run)
    assert report.task_status == "failed"
    assert any(item.rule_id == "tool.protocol_mismatch" for item in report.findings)
    assert_evidence_resolves(run, report)


def test_partial_import_does_not_invent_missing_call_protocol():
    run = TraceRun(
        question="sales", messages=[tool_messages([{"ok": False, "error_code": "SQL_ERROR"}])[-1]]
    )
    report = diagnose(run)
    assert protocol_check(run)[0] is None
    assert not any(item.rule_id == "tool.protocol_mismatch" for item in report.findings)
    assert any("账本" in reason for reason in report.unknown_reasons)


def test_silent_wrong_answer_is_business_failure():
    run = TraceRun(
        question="delivered sales",
        status="completed",
        final_response="100",
        assessment={
            "passed": False,
            "task_correct": False,
            "checks": {"database_value": False, "answer_value": False},
        },
    )
    report = diagnose(run)
    assert report.task_status == "failed"
    finding = next(
        item for item in report.findings if item.rule_id == "model.business_acceptance_failed"
    )
    assert finding.requires_experiment and finding.certainty == "observed"
    assert "不等于" in finding.explanation
    assert_evidence_resolves(run, report)


def test_efficiency_and_business_acceptance_are_separate():
    run = TraceRun(
        question="sales",
        assessment={
            "passed": False,
            "task_correct": True,
            "efficiency": {
                "passed": False,
                "actual_route": ["definition", "query"],
                "expected_route": ["query"],
            },
        },
    )
    report = diagnose(run)
    assert report.task_status == "passed"
    assert report.findings[0].rule_id == "orchestration.route_inefficient"
    assert not report.findings[0].is_failure


def test_budget_is_an_observation_not_proof_of_orchestration_root_cause():
    run = TraceRun(
        question="sales", status="error", error="TOOL_CALL_LIMIT", assessment={"passed": False}
    )
    report = diagnose(run)
    finding = next(
        item for item in report.findings if item.rule_id == "orchestration.budget_exhausted"
    )
    assert finding.layer == "orchestration"
    assert finding.certainty == "observed"
    assert "不能直接" in finding.explanation or "不证明" in finding.explanation


def test_schema_mismatch_is_a_fact_with_required_experiment():
    run = TraceRun(
        question="sales",
        metadata={
            "schema_context": {"orders": ["order_id", "amount"]},
            "database_schema": {"orders": ["order_id", "amount", "status"]},
            "context_required_fields": ["status"],
            "context_schema_version": "old",
            "database_schema_version": "new",
        },
        assessment={"passed": False},
    )
    report = diagnose(run)
    missing = next(
        item for item in report.findings if item.rule_id == "context.required_field_missing"
    )
    assert missing.requires_experiment and missing.certainty == "observed"
    version = next(
        item for item in report.findings if item.rule_id == "context.schema_version_mismatch"
    )
    assert not version.is_failure
    assert_evidence_resolves(run, report)


def test_schema_field_matching_does_not_confuse_status_with_status_code():
    run = TraceRun(
        question="sales",
        metadata={
            "schema_context": "orders(status_code TEXT)",
            "database_schema": "orders(status TEXT)",
            "context_required_fields": ["status"],
        },
    )
    report = diagnose(run)
    assert any(item.rule_id == "context.required_field_missing" for item in report.findings)


def test_success_without_business_source_is_not_success():
    run = TraceRun(
        question="inventory",
        messages=tool_messages(
            [
                {"ok": True, "data": {"sql": "SELECT 'unavailable'", "business_sources": []}},
            ]
        ),
        assessment={"passed": True},
    )
    report = diagnose(run)
    assert report.task_status == "failed"
    assert any(item.rule_id == "data.false_success" for item in report.findings)


def test_callbacks_provide_partial_tool_evidence_without_messages():
    run = TraceRun(
        question="sales",
        status="error",
        events=[
            Event(
                kind="tool_end",
                name="query",
                data={"output": {"ok": False, "error_code": "SQL_ERROR"}, "tool_call_id": "1"},
            )
        ],
    )
    report = diagnose(run)
    assert report.findings[0].evidence[0].path == "/events/0/data/output"
    assert_evidence_resolves(run, report)


def test_same_error_code_can_have_different_context_observations():
    messages = tool_messages([{"ok": False, "error_code": "SQL_ERROR"}])
    complete = TraceRun(question="sales", messages=messages)
    missing = complete.model_copy(
        update={
            "metadata": {
                "schema_context": "orders(amount)",
                "database_schema": "orders(amount,status)",
                "required_fields": ["status"],
            }
        }
    )
    assert not any(item.layer == "context" for item in diagnose(complete).findings)
    assert any(item.layer == "context" for item in diagnose(missing).findings)


def test_missing_sql_result_does_not_imply_model_output_defect():
    run = TraceRun(
        question="sales",
        status="error",
        error="SQL_ERROR",
        messages=tool_messages([{"ok": False, "error_code": "SQL_ERROR"}]),
        assessment={
            "passed": False,
            "task_correct": False,
            "checks": {"database_value": False},
            "factuality": {"passed": False},
        },
    )
    report = diagnose(run)
    assert {finding.layer for finding in report.findings if finding.is_failure} == {"tool"}


def test_concurrent_tool_replies_may_arrive_out_of_order():
    messages = [
        {"type": "ai_message", "tool_calls": [{"name": "a", "id": "1"}, {"name": "b", "id": "2"}]},
        {"type": "tool_message", "name": "b", "tool_call_id": "2", "content": '{"ok":true}'},
        {"type": "tool_message", "name": "a", "tool_call_id": "1", "content": '{"ok":true}'},
    ]
    run = TraceRun(question="parallel", messages=messages, assessment={"passed": True})
    assert protocol_check(run)[0] is True
    assert diagnose(run).task_status == "passed"


@pytest.mark.parametrize("calls", [None, "invalid", [{"name": "query"}], ["not-an-object"]])
def test_malformed_call_objects_produce_a_finding_instead_of_crashing(calls):
    run = TraceRun(question="query", messages=[{"type": "ai_message", "tool_calls": calls}])
    report = diagnose(run)
    assert report.task_status == "failed"
    assert any(finding.rule_id == "tool.protocol_mismatch" for finding in report.findings)


@pytest.mark.parametrize(
    "content", ["not json", '{"ok":"true"}', '{"ok":true,"error_code":"SQL_ERROR"}']
)
def test_malformed_result_contract_is_reported(content):
    messages = tool_messages([{"ok": True}])
    messages[-1]["content"] = content
    run = TraceRun(question="query", messages=messages, assessment={"passed": True})
    report = diagnose(run)
    assert report.task_status == "failed"
    assert any(finding.rule_id == "tool.invalid_result" for finding in report.findings)
    assert_evidence_resolves(run, report)
