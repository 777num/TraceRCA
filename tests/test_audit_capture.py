"""Second independent audit: retain evidence or disclose exact capture loss."""

import json

import pytest

from tracerca.adapters.relyquery import import_relyquery
from tracerca.capture import TraceCollector, sanitize_with_report
from tracerca.demo import SALES_QUESTION, STOCK_QUESTION, run_demo
from tracerca.diagnosis import diagnose


def test_sanitize_reports_lost_list_items_with_original_pointer_and_counts():
    cleaned, losses = sanitize_with_report({"a/b~c": list(range(2001))})
    assert len(cleaned["a/b~c"]) == 2000
    assert losses == [
        {"kind": "list_items", "path": "/a~1b~0c", "original_count": 2001, "retained_count": 2000}
    ]


def test_sanitize_reports_string_mapping_and_depth_limits():
    long_string, losses = sanitize_with_report("x" * 100001)
    assert long_string.endswith("[TRUNCATED]")
    assert losses[0]["kind"] == "string_chars" and losses[0]["original_count"] == 100001
    _, losses = sanitize_with_report({str(n): n for n in range(2001)})
    assert losses[0] == {
        "kind": "mapping_items",
        "path": "",
        "original_count": 2001,
        "retained_count": 2000,
    }
    nested = {"last": True}
    for _ in range(20):
        nested = {"next": nested}
    _, losses = sanitize_with_report(nested)
    assert any(loss["kind"] == "depth_limit" for loss in losses)


def test_collector_marks_truncated_model_messages_in_the_event():
    collector = TraceCollector()
    collector.on_chat_model_start(
        {}, [[{"role": "user", "content": str(i)} for i in range(2001)]], run_id="model-span"
    )
    event = collector.events[0]
    assert len(event.data["inputs"][0]) == 2000
    assert event.data["_capture_truncations"] == [
        {"kind": "list_items", "path": "/inputs/0", "original_count": 2001, "retained_count": 2000}
    ]


def test_callback_records_semantic_parameters_without_client_credentials():
    collector = TraceCollector()
    tools = [
        {
            "type": "function",
            "function": {
                "name": "query",
                "parameters": {"type": "object", "required": ["question"]},
            },
        }
    ]
    collector.on_chat_model_start(
        {"name": "ChatOpenAI"},
        [[{"role": "user", "content": "query"}]],
        run_id="model-span",
        invocation_params={
            "model": "example-model",
            "temperature": 0,
            "tools": tools,
            "api_key": "never-store-this",
            "base_url": "https://private.example",
        },
    )
    data = collector.events[0].data
    assert data["invocation_params"] == {"model": "example-model", "temperature": 0, "tools": tools}
    assert data["invocation_params_capture"]["provided"] is True
    assert "never-store-this" not in json.dumps(data)
    assert "private.example" not in json.dumps(data)


def test_callback_records_limits_applied_to_tool_definitions():
    collector = TraceCollector()
    collector.on_chat_model_start(
        {},
        [[{"role": "user", "content": "query"}]],
        run_id="m",
        invocation_params={"tools": [{"function": {"name": str(i)}} for i in range(2001)]},
    )
    report = collector.events[0].data["_capture_truncations"]
    assert report[0]["path"] == "/invocation_params/tools"
    assert report[0]["original_count"] == 2001
    assert report[0]["retained_count"] == 2000


def test_absent_provider_parameters_are_not_claimed_as_a_complete_request():
    collector = TraceCollector()
    collector.on_chat_model_start({}, [[]], run_id="m")
    assert collector.events[0].data["invocation_params_capture"]["provided"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["success", "unsupported", "wrong_total"])
async def test_unknown_demo_question_does_not_inherit_the_scenario_business_oracle(scenario):
    run = await run_demo(scenario, question="请查询火星当前气温。")
    assert "passed" not in run.assessment
    assert "task_correct" not in run.assessment
    assert run.assessment["scenario_checks"]
    assert run.metadata["assessment_scope"] == "unknown-question"
    assert diagnose(run).task_status == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario,question", [("success", SALES_QUESTION), ("unsupported", STOCK_QUESTION)]
)
async def test_supported_demo_questions_keep_their_authored_oracles(scenario, question):
    run = await run_demo(scenario, question=question)
    assert run.assessment["passed"] is True
    assert diagnose(run).task_status == "passed"


def test_historical_import_preserves_events_or_explicitly_reports_the_loss():
    run = import_relyquery(
        {
            "question": "history",
            "events": [{"type": "sql_node_update", "sql": f"SELECT {i}"} for i in range(2001)],
        }
    )
    if len(run.events) < 2001:
        losses = run.metadata.get("capture_truncations", [])
        assert any(
            loss.get("path") == "/events" and loss.get("original_count") == 2001 for loss in losses
        ), "Historical truncation must be explicit in persistent metadata"
