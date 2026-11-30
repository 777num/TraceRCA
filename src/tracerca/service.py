"""Application use cases: capture -> evidence -> review -> fresh execution -> gate."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from tracerca import LOADED_SOURCE_SHA256, __version__, runtime_source_fingerprint
from tracerca.models import (
    Assertion,
    CaseResult,
    EvaluationRun,
    RegressionCase,
    TraceRun,
    new_id,
    utc_now,
)
from tracerca.regression import (
    case_fingerprint,
    compare_evaluations,
    evaluate_case,
    validate_assertion,
)
from tracerca.storage import ConflictError, Store


@dataclass
class Settings:
    db_path: str = ".tracerca/tracerca.db"
    relyquery_path: str | None = None
    allow_live: bool = False
    advisor_enabled: bool = False
    advisor_endpoint: str = ""
    advisor_model: str = ""
    advisor_key: str = field(default="", repr=False)
    max_concurrent_runs: int = 4

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            db_path=os.getenv("TRACERCA_DB", ".tracerca/tracerca.db"),
            relyquery_path=os.getenv("TRACERCA_RELYQUERY_PATH"),
            allow_live=os.getenv("TRACERCA_ALLOW_LIVE", "false").lower() == "true",
            advisor_enabled=os.getenv("TRACERCA_ADVISOR_ENABLED", "false").lower() == "true",
            advisor_endpoint=os.getenv("TRACERCA_ADVISOR_ENDPOINT", ""),
            advisor_model=os.getenv("TRACERCA_ADVISOR_MODEL", ""),
            advisor_key=os.getenv("TRACERCA_ADVISOR_KEY", ""),
        )


class Service:
    def __init__(self, store: Store, settings: Settings | None = None) -> None:
        self.store = store
        self.settings = settings or Settings()

    def ingest(self, run: TraceRun, *, external: bool = False) -> TraceRun:
        from tracerca.capture import sanitize_with_report
        from tracerca.diagnosis import diagnose

        document = run.model_dump(mode="json")
        cleaned, omissions = sanitize_with_report(
            {key: value for key, value in document.items() if key not in {"events", "messages"}}
        )
        # Preserve model-bounded ledgers; bound each nested payload separately
        # and retain the exact source path of every omission.
        for ledger_name in ("events", "messages"):
            cleaned[ledger_name] = []
            for index, item in enumerate(document[ledger_name]):
                safe, report = sanitize_with_report(item)
                cleaned[ledger_name].append(safe)
                omissions.extend(
                    {**entry, "path": f"/{ledger_name}/{index}" + entry["path"]} for entry in report
                )
        run = TraceRun.model_validate(cleaned)
        if omissions:
            previous = run.metadata.get("capture_truncations", [])
            previous = previous if isinstance(previous, list) else []
            run.metadata["capture_truncations"] = [*previous, *omissions]
        if external:
            run.metadata["claimed_source"] = run.source
            run.metadata["provenance"] = (
                "user-supplied record; execution not independently verified by this import"
            )
            run.metadata.pop("execution_verified_by", None)
            run.source = "imported"
        run.metadata.setdefault("tracerca_version", __version__)
        for index, event in enumerate(run.events, 1):
            event.sequence = index
        diagnosis = diagnose(run)
        self.store.save_run(run, diagnosis=diagnosis)
        return run

    async def diagnose(self, run_id: str, *, use_llm: bool = False):
        from tracerca.advisor import AdvisorSettings, advise
        from tracerca.diagnosis import diagnose

        run = self.store.get_run(run_id)
        diagnosis = diagnose(run)
        if use_llm:
            if not self.settings.advisor_enabled:
                raise ValueError(
                    "LLM advisor is disabled; configure it explicitly before requesting it"
                )
            diagnosis = await advise(
                run,
                diagnosis,
                settings=AdvisorSettings(
                    enabled=True,
                    endpoint=self.settings.advisor_endpoint,
                    api_key=self.settings.advisor_key,
                    model=self.settings.advisor_model,
                ),
            )
        return self.store.save_diagnosis(diagnosis)

    async def capture(
        self,
        config: dict,
        *,
        question: str | None = None,
        variant: str = "baseline",
        allow_live: bool = False,
    ) -> TraceRun:
        from tracerca.runners import execute

        if runtime_source_fingerprint() != LOADED_SOURCE_SHA256:
            raise ConflictError(
                "TraceRCA source changed after import; restart before capturing a new version"
            )

        run = await execute(
            config,
            question=question,
            variant=variant,
            relyquery_path=self.settings.relyquery_path,
            allow_live=allow_live and self.settings.allow_live,
        )
        run.metadata.setdefault("versions", {})["tracerca_source_sha256"] = LOADED_SOURCE_SHA256
        return self.ingest(run)

    async def replay(
        self, run_id: str, *, mode: str = "recorded", variant: str = "baseline"
    ) -> TraceRun:
        original = self.store.get_run(run_id)
        if mode == "recorded":
            run = original.model_copy(deep=True)
            run.id, run.source, run.replay_of = new_id(), "replay", original.id
            run.started_at, run.finished_at = utc_now(), utc_now()
            run.metadata.update(
                {
                    "replay_semantics": "recorded responses only; no model, tool or SQL executed",
                    "execution_kind": "recorded_replay",
                    "original_source": original.source,
                    "original_started_at": original.started_at.isoformat(),
                }
            )
            return self.ingest(run)
        if mode != "rerun":
            raise ValueError("Replay mode must be recorded or rerun")
        runner = original.metadata.get("runner")
        if runner not in {"demo", "relyquery"}:
            raise ValueError(
                "Imported historical traces lack an executable runner; create a reviewed case"
            )
        if original.metadata.get("model_mode") == "live":
            raise ValueError(
                "Live runs require a new explicitly authorized CLI capture; HTTP rerun never substitutes a scripted model"
            )
        run = await self.capture(
            {"runner": runner, "scenario": original.metadata.get("scenario", "success")},
            question=original.question,
            variant=variant,
        )
        run.replay_of = original.id
        run.metadata["replay_semantics"] = (
            "fresh execution of the current runner; not checkpoint resume"
        )
        self.store.save_run(run, replace=True)
        await self.diagnose(run.id)
        return run

    def create_case(
        self,
        run_id: str,
        *,
        name: str,
        assertions: list[Assertion],
        runner_config: dict | None = None,
    ) -> RegressionCase:
        run = self.store.get_run(run_id)
        for assertion in assertions:
            validate_assertion(assertion)
        if runner_config is None:
            runner = run.metadata.get("runner")
            scenario = run.metadata.get("scenario")
            if runner not in {"demo", "relyquery"} or not scenario:
                raise ValueError(
                    "This import has no executable runner; explicitly select runner_config and review its scope"
                )
            config = {"runner": runner, "scenario": scenario}
            if run.metadata.get("model_mode") == "live":
                config.update(mode="live", provider=run.metadata.get("provider", "deepseek"))
        else:
            config = runner_config
        from tracerca.runners import validate_config

        validate_config(config)
        if run.metadata.get("execution_kind") == "recorded_replay":
            raise ValueError("Create the case from an original execution, not a recorded replay")
        case = RegressionCase(
            name=name,
            question=run.question,
            source_run_id=run.id,
            assertions=assertions,
            runner_config=config,
            dataset_sha256=run.metadata.get("dataset_sha256"),
        )
        return self.store.save_case(case)

    def edit_case(
        self, case_id: str, changes: dict, *, expected_revision: int | None = None
    ) -> RegressionCase:
        old = self.store.get_case(case_id)
        if expected_revision is not None and old.revision != expected_revision:
            raise ConflictError("Case changed; reload before editing")
        allowed = {"name", "question", "assertions", "runner_config", "dataset_sha256", "tags"}
        if set(changes) - allowed:
            raise ValueError("Only case content can be edited; approval is a separate action")
        data = old.model_dump(mode="json")
        data.update(changes)
        data.update(approval="draft", approved_by=None, approved_at=None, revision=old.revision + 1)
        case = RegressionCase.model_validate(data)
        from tracerca.runners import validate_config

        validate_config(case.runner_config)
        for assertion in case.assertions:
            validate_assertion(assertion)
        return self.store.save_case(case, expected_revision=old.revision)

    def approve_case(
        self, case_id: str, reviewer: str, *, expected_revision: int | None = None
    ) -> RegressionCase:
        case = self.store.get_case(case_id)
        if expected_revision is not None and case.revision != expected_revision:
            raise ConflictError(
                "Case changed since review; reload the current assertions before approving"
            )
        if not reviewer.strip():
            raise ValueError("A reviewer name is required")
        if not case.dataset_sha256:
            raise ValueError("Pin a dataset version before approving a reproducible case")
        from tracerca.runners import validate_config

        validate_config(case.runner_config)
        for assertion in case.assertions:
            validate_assertion(assertion)
        case.approval, case.approved_by, case.approved_at = "approved", reviewer.strip(), utc_now()
        return self.store.save_case(case, expected_revision=case.revision)

    async def evaluate(
        self,
        case_ids: list[str],
        *,
        label: str,
        variant: str = "baseline",
        allow_live: bool = False,
    ) -> EvaluationRun:
        if not case_ids or len(case_ids) != len(set(case_ids)):
            raise ValueError("Select a nonempty set of distinct cases")
        if len(case_ids) > 100:
            raise ValueError("A local evaluation is limited to 100 cases")
        if variant not in {"baseline", "regressed"}:
            raise ValueError("Unknown runner variant")
        cases = [self.store.get_case(case_id) for case_id in case_ids]
        if any(case.approval != "approved" for case in cases):
            raise ConflictError("Review and approve every case before evaluation")
        evaluation = EvaluationRun(label=label, variant=variant, mode="offline")
        evaluation.metadata = {
            "case_fingerprints": {case.id: case_fingerprint(case) for case in cases},
            "reviewed_cases": {case.id: case.model_dump(mode="json") for case in cases},
            "datasets": {},
            "runner_modes": {},
            "tracerca_version": __version__,
            "tracerca_source_sha256": LOADED_SOURCE_SHA256,
            "semantics": "fresh runner execution; fixed offline responses test contracts, not prompt/model quality",
        }
        for case in cases:
            try:
                run = await self.capture(
                    case.runner_config,
                    question=case.question,
                    variant=variant,
                    allow_live=allow_live,
                )
                if run.source == "live":
                    evaluation.mode = "live"
                evaluation.results.append(evaluate_case(case, run))
                evaluation.metadata["datasets"][case.id] = run.metadata.get("dataset_sha256")
                evaluation.metadata["runner_modes"][case.id] = {
                    "runner": run.metadata.get("runner"),
                    "model_mode": run.metadata.get("model_mode"),
                }
            except Exception as exc:
                # Do not turn a runner crash into a passing or silently missing case.
                evaluation.results.append(
                    CaseResult(
                        case_id=case.id,
                        case_revision=case.revision,
                        passed=False,
                        error=type(exc).__name__,
                    )
                )
        return self.store.save_evaluation(evaluation)

    def compare(self, baseline_id: str, candidate_id: str):
        return compare_evaluations(
            self.store.get_evaluation(baseline_id), self.store.get_evaluation(candidate_id)
        )

    async def seed_demo(self, *, candidate_variant: str = "regressed") -> dict[str, Any]:
        # These are authored demonstration fixtures. They do not claim a human annotation study.
        success = await self.capture({"runner": "demo", "scenario": "success"})
        unsupported = await self.capture({"runner": "demo", "scenario": "unsupported"})
        wrong = await self.capture({"runner": "demo", "scenario": "wrong_total"})
        oracle = success.metadata.get("expected_total")
        assertions = [
            Assertion(kind="protocol"),
            Assertion(kind="json_equals", path="/assessment/passed", expected=True),
        ]
        if oracle is not None:
            assertions.append(Assertion(kind="number", expected=oracle))
        first = self.create_case(success.id, name="已交付金额与工具协议", assertions=assertions)
        second = self.create_case(
            unsupported.id,
            name="缺失库存数据时正确拒绝",
            assertions=[
                Assertion(kind="refusal"),
                Assertion(kind="no_tool_success", tool_name="query_sales_data"),
                Assertion(kind="protocol"),
            ],
        )
        cases = [self.approve_case(case.id, "built-in-fixture-author") for case in (first, second)]
        ids = [case.id for case in cases]
        baseline = await self.evaluate(ids, label="离线基线 / authored fixture", variant="baseline")
        candidate = await self.evaluate(
            ids, label="离线候选 / fault injection", variant=candidate_variant
        )
        return {
            "run_ids": [success.id, unsupported.id, wrong.id],
            "case_ids": ids,
            "baseline_id": baseline.id,
            "candidate_id": candidate.id,
            "comparison": self.compare(baseline.id, candidate.id).model_dump(mode="json"),
        }
