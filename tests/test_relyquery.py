import json
from pathlib import Path

import pytest

from tracerca.adapters.relyquery import capture_relyquery, import_relyquery

REPO = Path(__file__).resolve().parents[2] / "relyquery-agent"


def test_historical_import_preserves_evidence_and_discloses_missing_fields():
    record = {
        "question": "historical question",
        "status": "completed",
        "source": "live",
        "final_response": "answer",
        "messages": [
            {"type": "ai_message", "tool_calls": [{"name": "query", "id": "1", "args": {}}]},
            {
                "type": "tool_message",
                "name": "query",
                "tool_call_id": "1",
                "content": json.dumps({"ok": True, "data": {"rows": [[1]]}}),
            },
        ],
    }
    run = import_relyquery(record)
    assert run.source == "historical"
    assert run.messages == record["messages"]
    assert "model_inputs" in run.metadata["missing_capture_fields"]
    assert run.events[-1].data["output"]["data"]["rows"] == [[1]]
    assert run.metadata["historical_started_at_unknown"] is True


def test_historical_import_redacts_secrets_in_embedded_content():
    run = import_relyquery(
        {"question": "q", "final_response": "Bearer secret123", "api_key": "value"}
    )
    encoded = run.model_dump_json()
    assert "secret123" not in encoded
    assert '"api_key":"value"' not in encoded


@pytest.mark.parametrize("record", [{}, {"question": "q"}, {"question": "q", "messages": "bad"}])
def test_bad_historical_record_is_rejected(record):
    with pytest.raises(ValueError):
        import_relyquery(record)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (REPO / "src/data_agent").exists(), reason="Optional sibling RelyQuery is absent"
)
async def test_actual_relyquery_runs_offline_and_captures_parent_spans_and_inputs():
    pytest.importorskip("langchain_core")
    run = await capture_relyquery(str(REPO))
    assert run.status == "completed", run.error
    assert run.assessment["passed"] is True
    assert "31377.76" in run.final_response
    assert run.metadata["expected_total"] == "31377.76"
    assert any(e.kind == "model_start" and e.data["inputs"] for e in run.events)
    assert any(e.parent_span_id for e in run.events)
    assert any(e.kind == "sql" for e in run.events)
    assert run.metadata["sink_errors"] == 0


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (REPO / "src/data_agent").exists(), reason="Optional sibling RelyQuery is absent"
)
async def test_actual_relyquery_candidate_regresses_sql_scope_without_changing_original():
    pytest.importorskip("langchain_core")
    run = await capture_relyquery(str(REPO), variant="regressed")
    assert run.source == "fault_injection"
    assert run.status == "completed"
    assert run.assessment["passed"] is False
    assert "47915.95" in run.final_response


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (REPO / "src/data_agent").exists(), reason="Optional sibling RelyQuery is absent"
)
async def test_actual_relyquery_refusal_passes_task_but_not_strict_route():
    pytest.importorskip("langchain_core")
    run = await capture_relyquery(str(REPO), scenario="unsupported")
    assert run.error == "NO_BUSINESS_DATA_SOURCE"
    assert run.assessment["passed"] is True
    assert run.assessment["strict_passed"] is False


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (REPO / "src/data_agent").exists(), reason="Optional sibling RelyQuery is absent"
)
async def test_unknown_question_has_protocol_evidence_but_no_invented_business_oracle():
    pytest.importorskip("langchain_core")
    run = await capture_relyquery(str(REPO), question="请分析新客户的季度复购率。")
    assert run.status == "completed"
    assert "passed" not in run.assessment
    assert "task_correct" not in run.assessment
    assert run.assessment["checks"]["protocol"] is True
    assert run.assessment["manual_review_required"] is True
    assert run.metadata["assessment_scope"] == "unknown-question"
    assert len(run.metadata["versions"]["source_sha256"]) == 64
