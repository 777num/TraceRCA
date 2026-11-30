"""Independent workflow audit: fresh code, reviewed expectations and provenance."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tracerca.api import create_app
from tracerca.demo import expected_total
from tracerca.models import Assertion
from tracerca.service import Service, Settings
from tracerca.storage import Store


@pytest.mark.parametrize("status", [[], {}, 17, None])
def test_historical_import_untrusted_status_never_raises_unhashable_type(status):
    from tracerca.adapters.relyquery import import_relyquery

    run = import_relyquery(
        {"question": "untrusted status", "status": status, "final_response": "historical answer"}
    )
    assert run.status == "completed"
    failed = import_relyquery(
        {"question": "untrusted status", "status": status, "error": "SQL_ERROR", "messages": []}
    )
    assert failed.status == "error"


@pytest.mark.asyncio
async def test_gate_executes_changed_current_sql_even_with_same_variant(tmp_path, monkeypatch):
    """The gate is not just a special-case comparison of two variant strings."""
    from tracerca import demo

    store = Store(tmp_path / "fresh-code.db")
    try:
        service = Service(store)
        original = await service.capture({"runner": "demo", "scenario": "success"})
        case = service.create_case(
            original.id,
            name="independent expected amount",
            assertions=[Assertion(kind="number", expected=expected_total())],
        )
        service.approve_case(case.id, "audit-reviewer", expected_revision=case.revision)
        baseline = await service.evaluate([case.id], label="before code change")

        # Change the currently executed SQL, while keeping runner/scenario/variant
        # identical. A gate that merely compares recorded output would miss this.
        monkeypatch.setattr(demo, "DELIVERED_SQL", demo.ALL_SQL)
        candidate = await service.evaluate([case.id], label="after code change")

        assert baseline.variant == candidate.variant == "baseline"
        assert baseline.results[0].passed
        assert not candidate.results[0].passed
        assert baseline.results[0].run_id != candidate.results[0].run_id
        assert candidate.results[0].run_id != original.id
        assert service.compare(baseline.id, candidate.id).gate == "fail"
    finally:
        store.close()


def test_imported_case_can_be_pinned_reviewed_and_executed_through_api(tmp_path):
    with TestClient(create_app(Settings(db_path=str(tmp_path / "historical.db")))) as client:
        fresh = client.post("/api/capture", json={"runner": "demo", "scenario": "success"})
        assert fresh.status_code == 201
        dataset_hash = fresh.json()["metadata"]["dataset_sha256"]
        old = client.post(
            "/api/imports/relyquery",
            json={
                "question": "按已交付订单口径统计销售额。",
                "final_response": "历史错误答案，不允许复制为 expected",
                "status": "completed",
            },
        )
        assert old.status_code == 201
        source_id = old.json()["id"]
        created = client.post(
            f"/api/runs/{source_id}/cases",
            json={
                "name": "reviewed historical failure",
                "assertions": [{"kind": "number", "expected": expected_total()}],
                "runner_config": {"runner": "demo", "scenario": "success"},
            },
        )
        assert created.status_code == 201
        case = created.json()
        assert case["dataset_sha256"] is None
        assert (
            client.post(
                f"/api/cases/{case['id']}/approve",
                json={"reviewer": "audit", "expected_revision": case["revision"]},
            ).status_code
            == 400
        )

        edited = client.put(
            f"/api/cases/{case['id']}",
            json={"dataset_sha256": dataset_hash, "expected_revision": case["revision"]},
        )
        assert edited.status_code == 200
        revision = edited.json()["revision"]
        assert (
            client.post(
                f"/api/cases/{case['id']}/approve",
                json={"reviewer": "audit", "expected_revision": case["revision"]},
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/api/cases/{case['id']}/approve",
                json={"reviewer": "audit", "expected_revision": revision},
            ).status_code
            == 200
        )

        evaluation = client.post(
            "/api/evaluations", json={"label": "recomputed", "case_ids": [case["id"]]}
        )
        assert evaluation.status_code == 201
        result = evaluation.json()["results"][0]
        assert result["passed"]
        assert result["run_id"] not in {source_id, fresh.json()["id"]}
        assert client.get(f"/api/runs/{result['run_id']}").json()["source"] == "offline"


def test_relyquery_source_change_is_executed_or_requires_restart(tmp_path):
    """A new disk fingerprint must never describe stale imported Python code."""
    pytest.importorskip("langchain_core")
    source = Path(__file__).resolve().parents[2] / "relyquery-agent"
    if not (source / "src" / "data_agent").is_dir():
        pytest.skip("Optional sibling RelyQuery repository is not installed")
    target = tmp_path / "relyquery"
    shutil.copytree(
        source / "src",
        target / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env", ".env.*"),
    )
    (target / "data").mkdir()
    shutil.copyfile(source / "data" / "sample_sales.json", target / "data" / "sample_sales.json")
    script = r"""
import asyncio
import json
from pathlib import Path
import sys
from tracerca.adapters.relyquery import capture_relyquery

async def check():
    root = Path(sys.argv[1])
    first = await capture_relyquery(str(root), scenario="success")
    assert first.assessment.get("passed"), first.model_dump(mode="json")
    prompt = root / "src" / "data_agent" / "main_graph" / "prompts.py"
    marker = "AUDIT_NEW_PROMPT_MUST_BE_EXECUTED_92174"
    with prompt.open("a", encoding="utf-8") as handle:
        handle.write("\nSYSTEM_PROMPT += " + repr("\n" + marker) + "\n")
    try:
        second = await capture_relyquery(str(root), scenario="success")
    except RuntimeError as error:
        # Failing closed and requesting restart is a valid strategy for a local
        # process that deliberately avoids unsafe module reloading.
        assert any(word in str(error).lower() for word in ("restart", "source", "changed"))
        return
    assert marker in json.dumps([event.data for event in second.events], ensure_ascii=False), {
        "first_source": first.metadata["versions"].get("source_sha256"),
        "second_source": second.metadata["versions"].get("source_sha256"),
        "problem": "recorded new source hash but executed cached old prompt",
    }

asyncio.run(check())
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", script, str(target)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-6000:]
