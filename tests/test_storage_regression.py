"""Policy tests: actual evidence survives restart and reviewed gates reject regressions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from tracerca.models import Assertion, RegressionCase, TraceRun
from tracerca.regression import check_assertion, protocol_valid
from tracerca.service import Service
from tracerca.storage import ConflictError, Store


def test_persistence_conflicts_and_event_order(tmp_path):
    from tracerca.models import Event

    path = tmp_path / "trace.db"
    store = Store(path)
    run = TraceRun(question="persist", events=[Event(kind="sql", data={"sql": "SELECT 1"})])
    store.save_run(run)
    with pytest.raises(ConflictError):
        store.save_run(run)
    store.close()
    reopened = Store(path)
    assert reopened.get_run(run.id).question == "persist"
    assert reopened.events_since(run.id)[0]["sequence"] == 1
    assert reopened.events_since(run.id, 1) == []
    reopened.close()


def test_parallel_writes_do_not_mix_evidence(tmp_path):
    store = Store(tmp_path / "parallel.db")

    def write(index):
        run = TraceRun(question=f"question-{index}")
        store.save_run(run)
        return run.id, run.question

    with ThreadPoolExecutor(max_workers=8) as pool:
        pairs = list(pool.map(write, range(24)))
    assert store.list_runs()["total"] == 24
    assert all(store.get_run(key).question == value for key, value in pairs)
    store.close()


def test_assertions_decimal_refusal_and_protocol():
    run = TraceRun(question="x", final_response="数据只有208条订单，缺少库存数据，无法查询。")
    assert check_assertion(run, Assertion(kind="refusal")).passed
    assert check_assertion(
        run, Assertion(kind="no_tool_success", tool_name="query_sales_data")
    ).passed
    assert check_assertion(run, Assertion(kind="number", expected="208", tolerance="0")).passed
    assert not check_assertion(
        run, Assertion(kind="json_equals", path="/metadata/missing", expected=True)
    ).passed
    run.metadata["flag"] = 1
    assert not check_assertion(
        run, Assertion(kind="json_equals", path="/metadata/flag", expected=True)
    ).passed
    run.messages = [{"type": "ai_message", "tool_calls": [{"id": "a", "name": "query"}]}]
    assert not protocol_valid(run)


def test_draft_approval_revision_and_genuine_gate(tmp_path):
    store = Store(tmp_path / "gate.db")
    service = Service(store)
    result = asyncio.run(service.seed_demo(candidate_variant="regressed"))
    comparison = result["comparison"]
    assert comparison["comparable"] and comparison["gate"] == "fail"
    assert comparison["regressions"]
    baseline = store.get_evaluation(result["baseline_id"])
    candidate = store.get_evaluation(result["candidate_id"])
    assert all(item.passed for item in baseline.results)
    assert all(
        left.run_id != right.run_id
        for left, right in zip(baseline.results, candidate.results, strict=True)
    )
    case_id = result["case_ids"][0]
    old = store.get_case(case_id)
    edited = service.edit_case(case_id, {"name": "revised"}, expected_revision=old.revision)
    assert edited.approval == "draft" and edited.revision == old.revision + 1
    with pytest.raises(ConflictError):
        asyncio.run(service.evaluate([case_id], label="unreviewed"))
    with pytest.raises(ConflictError):
        service.edit_case(case_id, {"name": "stale"}, expected_revision=old.revision)
    service.approve_case(case_id, "test-reviewer")
    changed = asyncio.run(service.evaluate(result["case_ids"], label="new revision"))
    assert service.compare(baseline.id, changed.id).gate == "incomparable"
    store.close()


def test_recorded_replay_never_claims_fresh_execution(tmp_path):
    service = Service(Store(tmp_path / "replay.db"))
    original = asyncio.run(service.capture({"runner": "demo", "scenario": "success"}))
    clone = asyncio.run(service.replay(original.id, mode="recorded"))
    assert clone.source == "replay" and clone.replay_of == original.id
    assert clone.metadata["execution_kind"] == "recorded_replay"
    assert clone.final_response == original.final_response
    with pytest.raises(ValueError):
        service.create_case(clone.id, name="invalid", assertions=[Assertion(kind="protocol")])
    rerun = asyncio.run(service.replay(original.id, mode="rerun", variant="regressed"))
    assert rerun.id != original.id and rerun.replay_of == original.id
    assert rerun.final_response != original.final_response
    service.store.close()


def test_unpinned_case_requires_explicit_dataset_before_approval(tmp_path):
    store = Store(tmp_path / "case.db")
    case = RegressionCase(name="manual", question="x", assertions=[Assertion(kind="protocol")])
    store.save_case(case)
    with pytest.raises(ValueError, match="Pin"):
        Service(store).approve_case(case.id, "reviewer")
    store.close()


def test_generic_import_cannot_silently_become_a_demo_case(tmp_path):
    service = Service(Store(tmp_path / "import.db"))
    run = service.ingest(TraceRun(question="an arbitrary historical business question"))
    with pytest.raises(ValueError, match="explicitly"):
        service.create_case(run.id, name="not a demo", assertions=[Assertion(kind="protocol")])
    service.store.close()


def test_missing_runner_semantics_are_not_comparable(tmp_path):
    service = Service(Store(tmp_path / "manifest.db"))
    ids = asyncio.run(service.seed_demo(candidate_variant="baseline"))
    baseline = service.store.get_evaluation(ids["baseline_id"])
    candidate = service.store.get_evaluation(ids["candidate_id"])
    baseline.metadata.pop("runner_modes")
    candidate.metadata.pop("runner_modes")
    from tracerca.regression import compare_evaluations

    result = compare_evaluations(baseline, candidate)
    assert result.gate == "incomparable"
    assert any("semantics missing" in item for item in result.reasons)
    service.store.close()
