"""Portable suites freeze review semantics across independent stores/checkouts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tracerca.demo import dataset
from tracerca.regression import case_fingerprint, compare_evaluations
from tracerca.service import Service
from tracerca.storage import ConflictError, Store
from tracerca.suite import ReviewedSuite, export_suite, install_suite, load_suite, save_suite

SUITE = Path(__file__).resolve().parents[1] / "examples" / "suites" / "orders.json"


def test_example_suite_pins_independent_data_and_repeats_in_two_stores(tmp_path):
    suite = load_suite(SUITE)
    assert {case.dataset_sha256 for case in suite.cases} == {dataset()[1]}
    stores = [Store(tmp_path / "base.db"), Store(tmp_path / "head.db")]
    try:
        evaluations = []
        for index, store in enumerate(stores):
            cases = install_suite(store, suite)
            evaluations.append(
                asyncio.run(
                    Service(store).evaluate(
                        [case.id for case in cases],
                        label="base" if index == 0 else "head",
                        variant="baseline" if index == 0 else "regressed",
                    )
                )
            )
        before, after = evaluations
        assert all(result.passed for result in before.results)
        assert any(not result.passed for result in after.results)
        assert before.metadata["case_fingerprints"] == after.metadata["case_fingerprints"]
        comparison = compare_evaluations(before, after)
        assert comparison.comparable and comparison.gate == "fail"
        assert set(comparison.regressions) == {case.id for case in suite.cases}
    finally:
        for store in stores:
            store.close()


def test_suite_install_is_idempotent_and_conflicting_batch_is_atomic(tmp_path):
    store = Store(tmp_path / "atomic.db")
    try:
        suite = load_suite(SUITE)
        first = install_suite(store, suite)
        assert [case.id for case in install_suite(store, suite)] == [case.id for case in first]
        assert store.list_cases()["total"] == 2
        data = suite.model_dump(mode="json")
        new_case = {**data["cases"][0], "id": "must-not-be-partially-inserted"}
        changed = {**data["cases"][1], "question": "conflicting reviewed question"}
        data["cases"] = [new_case, changed]
        with pytest.raises(ConflictError):
            install_suite(store, ReviewedSuite.model_validate(data))
        assert store.list_cases()["total"] == 2
    finally:
        store.close()


def test_export_round_trip_preserves_ids_revisions_and_semantic_fingerprints(tmp_path):
    store = Store(tmp_path / "export.db")
    try:
        cases = install_suite(store, load_suite(SUITE))
        target = tmp_path / "reviewed" / "suite.json"
        exported = export_suite(store, [case.id for case in cases], target, name="reviewed export")
        restored = load_suite(target)
        assert restored.name == exported.name
        assert [case_fingerprint(case) for case in restored.cases] == [
            case_fingerprint(case) for case in cases
        ]
        assert [case.revision for case in restored.cases] == [case.revision for case in cases]
    finally:
        store.close()


@pytest.mark.parametrize(
    "mutation",
    [
        lambda data: data.pop("schema_version"),
        lambda data: data.update(schema_version="2.0"),
        lambda data: data["cases"][0].pop("id"),
        lambda data: data["cases"][0].pop("revision"),
        lambda data: data["cases"][0].update(approval="draft"),
        lambda data: data["cases"][0].update(approved_by=""),
        lambda data: data["cases"][0].update(approved_at=None),
        lambda data: data["cases"][0].update(dataset_sha256=None),
        lambda data: data["cases"][0].update(dataset_sha256="unverified-label"),
        lambda data: data["cases"][0].update(runner_config={"runner": "shell"}),
        lambda data: data["cases"][0].update(assertions=[{"kind": "number", "expected": "NaN"}]),
        lambda data: data["cases"].append(data["cases"][0]),
    ],
)
def test_invalid_or_unreviewed_suite_cannot_be_loaded(tmp_path, mutation):
    data = json.loads(SUITE.read_text(encoding="utf-8"))
    mutation(data)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_suite(path)


def test_save_revalidates_mutated_objects_and_does_not_export_drafts(tmp_path):
    suite = load_suite(SUITE)
    suite.cases[0].approval = "draft"
    with pytest.raises(ValueError):
        save_suite(suite, tmp_path / "draft.json")
