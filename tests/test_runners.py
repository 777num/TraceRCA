import json

import pytest

from tracerca.demo import SCENARIOS, expected_total, run_demo
from tracerca.runners import execute, validate_config


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", list(SCENARIOS))
async def test_every_scenario_produces_typed_evidence_with_explicit_source(scenario):
    run = await run_demo(scenario)
    assert run.finished_at is not None
    assert run.events[0].kind == "run_start"
    assert run.events[-1].kind == "run_end"
    assert run.metadata["model_mode"] == "offline-scripted"
    assert len(run.metadata["dataset_sha256"]) == 64
    assert len({event.id for event in run.events}) == len(run.events)
    assert run.source == (
        "offline" if scenario in {"success", "unsupported", "recovered"} else "fault_injection"
    )


@pytest.mark.asyncio
async def test_baseline_candidate_actually_execute_different_sql_and_independent_oracle():
    baseline = await execute({"runner": "demo", "scenario": "success"})
    candidate = await execute({"runner": "demo", "scenario": "success"}, variant="regressed")
    assert baseline.metadata["dataset_sha256"] == candidate.metadata["dataset_sha256"]
    assert baseline.metadata["executed_sql"] != candidate.metadata["executed_sql"]
    assert baseline.assessment["passed"] is True
    assert candidate.assessment["passed"] is False
    assert "225.50" in baseline.final_response
    assert "500.00" in candidate.final_response
    assert expected_total() == "225.50"
    model_inputs = json.dumps([e.data for e in baseline.events if e.kind == "model_start"])
    assert "225.50" not in model_inputs
    assert candidate.status == "completed"  # execution success is not task correctness


@pytest.mark.asyncio
async def test_correct_refusal_is_business_success_even_with_execution_error_status():
    run = await run_demo("unsupported")
    assert run.status == "error"
    assert run.error == "NO_BUSINESS_DATA_SOURCE"
    assert run.assessment["passed"] is True


@pytest.mark.asyncio
async def test_recovery_retains_initial_error_and_finishes_successfully():
    run = await run_demo("recovered")
    assert run.assessment["passed"] is True
    assert run.error is None
    assert any(e.kind == "tool_error" for e in run.events)
    assert len(run.metadata["executed_sql"]) == 2


@pytest.mark.asyncio
async def test_case_cannot_silently_override_candidate_variant():
    run = await execute(
        {"runner": "demo", "scenario": "success", "variant": "baseline"}, variant="regressed"
    )
    assert run.metadata["variant"] == "regressed"
    assert run.assessment["passed"] is False


@pytest.mark.parametrize(
    "config",
    [
        {"runner": "shell"},
        {"runner": "demo", "command": "anything"},
        {"runner": "demo", "repo_path": "other"},
        {"runner": "demo", "mode": "live"},
        {"runner": "demo", "scenario": "does-not-exist"},
        {"runner": "demo", "scenario": 12},
    ],
)
def test_runner_rejects_unapproved_configuration(config):
    with pytest.raises(ValueError):
        validate_config(config)


@pytest.mark.asyncio
async def test_live_requires_explicit_opt_in_before_reading_provider_settings():
    with pytest.raises(PermissionError, match="explicit"):
        await execute({"runner": "relyquery", "mode": "live"}, relyquery_path="not-read")
