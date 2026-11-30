import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from tracerca.capture import TraceCollector, sanitize


def test_credentials_are_redacted_without_removing_token_usage():
    value = sanitize(
        {
            "api_key": "private-value",
            "input_tokens": 42,
            "nested": [{"password": "password", "text": "Bearer abcdefghi sk-abcdef12345"}],
            "echo": "private-value",
        },
        ("private-value",),
    )
    assert value["api_key"] == "[REDACTED]"
    assert value["input_tokens"] == 42
    assert "private-value" not in json.dumps(value)
    assert "abcdefghi" not in json.dumps(value)
    assert value["nested"][0]["password"] == "[REDACTED]"


def test_values_are_json_safe_and_client_repr_is_never_used():
    class Client:
        def __repr__(self):
            return "TOP_SECRET_CLIENT_CONFIG"

    value = sanitize({"number": Decimal("2.20"), "client": Client(), "float": float("nan")})
    text = json.dumps(value, allow_nan=False)
    assert "TOP_SECRET_CLIENT_CONFIG" not in text
    assert value["number"] == "2.20"


def test_callbacks_preserve_span_links_inputs_results_and_durations():
    collector = TraceCollector()
    parent, child = uuid4(), uuid4()
    collector.on_chat_model_start(
        {"name": "planner"}, [[{"role": "user", "content": "question"}]], run_id=parent
    )
    collector.on_tool_start(
        {"name": "query"}, '{"question":"question"}', run_id=child, parent_run_id=parent
    )
    output = SimpleNamespace(
        name="query", tool_call_id="call-1", content='{"ok":true,"data":{"rows":[[7]]}}'
    )
    collector.on_tool_end(output, run_id=child, parent_run_id=parent)
    events = collector.snapshot()
    assert events[1].parent_span_id == str(parent)
    assert events[2].data["tool_call_id"] == "call-1"
    assert events[2].data["output"]["data"]["rows"] == [[7]]
    assert events[2].data["duration_ms"] >= 0
    assert events[0].data["inputs"][0][0]["content"] == "question"


def test_concurrent_callbacks_have_unique_monotonic_sequences():
    collector = TraceCollector()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda number: collector.emit("custom", {"n": number}), range(200)))
    events = collector.snapshot()
    assert [event.sequence for event in events] == list(range(1, 201))
    assert len({event.id for event in events}) == 200


def test_capture_limits_and_sink_failure_are_observable_without_breaking_agent():
    def broken_sink(event):
        raise RuntimeError("sink down")

    collector = TraceCollector(on_event=broken_sink, max_events=2)
    collector.emit("start")
    collector.emit("state")
    collector.emit("end")
    assert len(collector.snapshot()) == 2
    assert collector.sink_errors == 2
    assert collector.dropped_events == 1


def test_chain_updates_capture_converted_errors_and_sql():
    collector = TraceCollector()
    collector.on_chain_end(
        {"generated_sql": "SELECT 1", "tool_call_count": 4, "error": "TOOL_CALL_LIMIT"},
        run_id=uuid4(),
    )
    assert [event.kind for event in collector.events] == ["node_end", "sql", "budget"]
    assert collector.events[-1].data["error"] == "TOOL_CALL_LIMIT"
