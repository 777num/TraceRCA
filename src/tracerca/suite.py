"""Portable, frozen expectations for running the same cases in two checkouts.

A suite contains reviewed definitions, not captured answers. Loading it never
executes an Agent or grants permission to call a paid model.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from tracerca.models import Model, RegressionCase
from tracerca.regression import validate_assertion
from tracerca.runners import validate_config
from tracerca.storage import Store

MAX_SUITE_BYTES = 8 * 1024 * 1024


class ReviewedSuite(Model):
    schema_version: Literal["1.0"]
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    cases: list[RegressionCase] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def reviewed_definitions(self) -> ReviewedSuite:
        if not self.name.strip():
            raise ValueError("Suite name must not be blank")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("A portable suite must contain distinct case IDs")
        for case in self.cases:
            if not {"id", "revision"} <= case.model_fields_set:
                raise ValueError("Every suite case requires an explicit stable ID and revision")
            if case.approval != "approved" or not (case.approved_by or "").strip():
                raise ValueError("Only explicitly reviewed and approved cases can be exported")
            if case.approved_at is None:
                raise ValueError("Approved cases require a recorded review timestamp")
            if not re.fullmatch(r"[0-9a-f]{64}", case.dataset_sha256 or ""):
                raise ValueError("Each suite case must pin a lowercase SHA-256 dataset version")
            if "runner" not in case.runner_config:
                raise ValueError("A portable case must explicitly select its runner")
            validate_config(case.runner_config)
            for assertion in case.assertions:
                validate_assertion(assertion)
        return self


def load_suite(path: str | Path) -> ReviewedSuite:
    """Read a bounded, explicitly versioned suite without changing its IDs."""
    with Path(path).open("rb") as handle:
        content = handle.read(MAX_SUITE_BYTES + 1)
    if len(content) > MAX_SUITE_BYTES:
        raise ValueError("Suite file exceeds the 8 MiB local import limit")
    return ReviewedSuite.model_validate_json(content.decode("utf-8-sig"))


def save_suite(suite: ReviewedSuite, path: str | Path) -> Path:
    """Write definitions only after revalidating possibly edited model objects."""
    suite = ReviewedSuite.model_validate(suite.model_dump(mode="json"))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(suite.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def install_suite(store: Store, suite: ReviewedSuite) -> list[RegressionCase]:
    """Atomically install reviewed definitions, preserving existing evidence.

    Store performs one transactional preflight: equal approved definitions are
    idempotent, conflicting IDs fail before any case is inserted. Importing a
    suite cannot silently replace the reviewed expectations in a database.
    """
    suite = ReviewedSuite.model_validate(suite.model_dump(mode="json"))
    return store.install_cases(suite.cases)


def export_suite(
    store: Store,
    case_ids: list[str],
    path: str | Path,
    *,
    name: str = "reviewed-regression-suite",
    description: str = "",
) -> ReviewedSuite:
    """Freeze approved current definitions for a future base/head comparison."""
    if not case_ids or len(case_ids) != len(set(case_ids)):
        raise ValueError("Export a nonempty set of distinct approved case IDs")
    suite = ReviewedSuite.model_validate(
        {
            "schema_version": "1.0",
            "name": name,
            "description": description,
            "cases": [store.get_case(case_id).model_dump(mode="json") for case_id in case_ids],
        }
    )
    save_suite(suite, path)
    return suite
