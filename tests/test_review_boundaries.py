"""Independent review: approval snapshots and atomic evidence ingestion."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from tracerca.api import create_app
from tracerca.models import Assertion, TraceRun
from tracerca.service import Service
from tracerca.storage import Store


def test_approval_rejects_a_revision_the_reviewer_did_not_see():
    store = Store(":memory:")
    with TestClient(create_app(store=store)) as client:
        run = client.post("/api/capture", json={"scenario": "success"}).json()
        created = client.post(
            f"/api/runs/{run['id']}/cases",
            json={"name": "reviewed version", "assertions": [{"kind": "protocol"}]},
        )
        assert created.status_code == 201
        case_id = created.json()["id"]
        reviewed = client.get(f"/api/cases/{case_id}").json()
        edited = client.put(
            f"/api/cases/{case_id}",
            json={"name": "changed in another tab", "expected_revision": reviewed["revision"]},
        )
        assert edited.status_code == 200
        stale = client.post(
            f"/api/cases/{case_id}/approve",
            json={"reviewer": "human", "expected_revision": reviewed["revision"]},
        )
        assert stale.status_code == 409
        assert client.get(f"/api/cases/{case_id}").json()["approval"] == "draft"
        current = client.post(
            f"/api/cases/{case_id}/approve",
            json={"reviewer": "human", "expected_revision": edited.json()["revision"]},
        )
        assert current.status_code == 200
        assert current.json()["approval"] == "approved"
    store.close()


def test_evaluation_preserves_the_complete_reviewed_definition_after_case_edit():
    store = Store(":memory:")
    service = Service(store)
    run = asyncio.run(service.capture({"runner": "demo", "scenario": "success"}))
    case = service.create_case(
        run.id,
        name="original numeric expectation",
        assertions=[Assertion(kind="number", expected="225.50", tolerance="0.01")],
    )
    case = service.approve_case(case.id, "reviewer")
    evaluation = asyncio.run(service.evaluate([case.id], label="before case edit"))
    original_definition = case.model_dump(mode="json")
    service.edit_case(
        case.id,
        {"assertions": [{"kind": "number", "expected": "500.00", "tolerance": "100"}]},
        expected_revision=case.revision,
    )
    persisted = store.get_evaluation(evaluation.id)
    manifest = persisted.metadata["reviewed_cases"]
    snapshot = (
        manifest[case.id]
        if isinstance(manifest, dict)
        else next(item for item in manifest if item["id"] == case.id)
    )
    assert snapshot == original_definition
    assert snapshot["assertions"][0]["path"] == "/final_response"
    assert snapshot["assertions"][0]["tolerance"] == "0.01"
    assert snapshot["runner_config"] == case.runner_config
    store.close()


@pytest.mark.parametrize("invalid_type", [[], {}])
def test_malformed_import_is_rejected_before_persisting_a_partial_run(invalid_type):
    store = Store(":memory:")
    with TestClient(create_app(store=store), raise_server_exceptions=False) as client:
        response = client.post(
            "/api/runs",
            json={"question": "invalid message schema", "messages": [{"type": invalid_type}]},
        )
        assert response.status_code in {400, 422}, response.text
        assert client.get("/api/runs").json()["total"] == 0
    store.close()


def test_ingest_does_not_commit_evidence_before_diagnosis_validation(monkeypatch):
    import tracerca.diagnosis

    def reject(_run):
        raise ValueError("Invalid evidence")

    monkeypatch.setattr(tracerca.diagnosis, "diagnose", reject)
    store = Store(":memory:")
    service = Service(store)
    with pytest.raises(ValueError, match="Invalid evidence"):
        service.ingest(TraceRun(question="not committed"))
    assert store.list_runs()["total"] == 0
    store.close()
