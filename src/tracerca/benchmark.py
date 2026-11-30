"""Inspectable diagnostic comparisons with source- and family-aware accounting.

This evaluates declared diagnostic labels, not an independently established
causal ground truth. Synthetic examples are explicitly marked as fixtures.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from time import perf_counter
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from tracerca.advisor import AdvisorSettings, advise
from tracerca.diagnosis import BUDGET_CODES, diagnose, resolve_pointer, tool_records
from tracerca.models import Diagnosis, TraceRun

Layer = Literal["model", "context", "tool", "orchestration", "data"]
TaskStatus = Literal["passed", "failed", "unknown"]


class BenchmarkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: TraceRun
    group: str = Field(min_length=1)
    split: Literal["development", "holdout"] = "development"
    expected_task_status: TaskStatus
    expected_layers: list[Layer] = Field(default_factory=list)
    should_abstain: bool = False
    label_source: Literal["developer_authored", "human_reviewed"] = "developer_authored"


def _validate(items: list[BenchmarkItem]) -> None:
    if not items:
        raise ValueError("Benchmark needs at least one labeled item")
    if len(items) > 5000:
        raise ValueError("Benchmark limit is 5000 items")
    if len({item.run.id for item in items}) != len(items):
        raise ValueError("The same run cannot be counted twice")
    splits: dict[str, set[str]] = defaultdict(set)
    for item in items:
        splits[item.group].add(item.split)
    leaked = sorted(group for group, values in splits.items() if len(values) > 1)
    if leaked:
        raise ValueError(
            f"Scenario families cross development/holdout boundary: {', '.join(leaked)}"
        )


def _code_prediction(run: TraceRun) -> dict[str, Any]:
    """Intentionally simple baseline: first error code without business context."""
    code = run.error
    if not code:
        code = next(
            (
                str(item.payload.get("error_code"))
                for item in tool_records(run)
                if item.payload.get("ok") is False and item.payload.get("error_code")
            ),
            None,
        )
    if code:
        layer = (
            "orchestration"
            if code in BUDGET_CODES
            else "data"
            if code == "NO_BUSINESS_DATA_SOURCE"
            else "tool"
        )
        return {
            "task_status": "failed",
            "layers": [layer],
            "abstained": False,
            "evidence_count": 0,
            "valid_references": 0,
            "hypotheses": 0,
        }
    return {
        "task_status": "failed" if run.status == "error" else "passed",
        "layers": [],
        "abstained": False,
        "evidence_count": 0,
        "valid_references": 0,
        "hypotheses": 0,
    }


def _rule_prediction(run: TraceRun, report: Diagnosis) -> dict[str, Any]:
    references = [
        reference
        for finding in report.findings + report.hypotheses
        for reference in finding.evidence
    ]
    valid = 0
    for reference in references:
        try:
            resolve_pointer(run.model_dump(mode="json"), reference.path)
            valid += 1
        except (ValueError, TypeError):
            pass
    return {
        "task_status": report.task_status,
        "layers": sorted({finding.layer for finding in report.findings if finding.is_failure}),
        "abstained": report.task_status == "unknown",
        "evidence_count": len(references),
        "valid_references": valid,
        "hypotheses": len(report.hypotheses),
        "advisor_status": report.advisor_status,
    }


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    correct = sum(row["task_correct"] for row in rows)
    layer_correct = sum(row["layers_correct"] for row in rows)
    negatives = [row for row in rows if row["expected_task_status"] == "passed"]
    false_positives = sum(row["prediction"]["task_status"] == "failed" for row in negatives)
    positives = [row for row in rows if row["expected_task_status"] == "failed"]
    missed = sum(row["prediction"]["task_status"] != "failed" for row in positives)
    expected_abstain = [row for row in rows if row["should_abstain"]]
    abstain_correct = sum(row["prediction"]["abstained"] for row in expected_abstain)
    reference_count = sum(row["prediction"]["evidence_count"] for row in rows)
    valid = sum(row["prediction"]["valid_references"] for row in rows)
    return {
        "n": count,
        "task_correct": correct,
        "task_accuracy": correct / count if count else None,
        "layer_exact_matches": layer_correct,
        "layer_exact_match_rate": layer_correct / count if count else None,
        "normal_cases": len(negatives),
        "false_positives": false_positives,
        "false_positive_rate": false_positives / len(negatives) if negatives else None,
        "failed_cases": len(positives),
        "missed_or_abstained_failures": missed,
        "abstentions": sum(row["prediction"]["abstained"] for row in rows),
        "coverage": sum(not row["prediction"]["abstained"] for row in rows) / count
        if count
        else None,
        "expected_abstentions": len(expected_abstain),
        "correct_abstentions": abstain_correct,
        "abstention_recognition_rate": abstain_correct / len(expected_abstain)
        if expected_abstain
        else None,
        "evidence_references": reference_count,
        "valid_references": valid,
        "reference_validity_rate": valid / reference_count if reference_count else None,
        "evidence_support_accuracy": None,
        "hypotheses": sum(row["prediction"]["hypotheses"] for row in rows),
        "diagnostic_compute_seconds": round(sum(row["compute_seconds"] for row in rows), 6),
    }


def _report(items: list[BenchmarkItem], methods: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label_scope": "declared diagnostic observations, not independent causal ground truth",
        "samples": len(items),
        "scenario_families": len({item.group for item in items}),
        "sources": dict(Counter(item.run.source for item in items)),
        "label_sources": dict(Counter(item.label_source for item in items)),
        "splits": dict(Counter(item.split for item in items)),
        "human_timing": {"status": "not_measured", "seconds": None},
        "limitations": [
            "开发者编写的故障样本用于验证诊断行为，不代表真实失败分布或独立根因准确率。",
            "同一场景家族的变体具有相关性，记录数不能当作独立故障类型数。",
            "证据引用有效率只检查引用存在；证据是否支持解释仍需人工审核。",
            "计算耗时不是人工诊断耗时，也不是 MTTR；本报告没有测量人工定位收益。",
            "LLM 仅增加假设与证据整理，不能改变规则的任务判定；其人工确认收益需单独测量。",
            "声明为 holdout 的开发者样本不是独立标注的盲测集，应在真实外部样本上另行验证。",
        ],
        "methods": {},
    }
    for name, rows in methods.items():
        by_source = {
            source: _summarize([row for row in rows if row["source"] == source])
            for source in sorted({row["source"] for row in rows})
        }
        by_split = {
            split: _summarize([row for row in rows if row["split"] == split])
            for split in sorted({row["split"] for row in rows})
        }
        by_group = {
            group: _summarize([row for row in rows if row["group"] == group])
            for group in sorted({row["group"] for row in rows})
        }
        result["methods"][name] = {
            "overall": _summarize(rows),
            "by_source": by_source,
            "by_split": by_split,
            "by_group": by_group,
            "items": rows,
        }
    return result


def _row(item: BenchmarkItem, prediction: dict[str, Any], duration: float) -> dict[str, Any]:
    return {
        "run_id": item.run.id,
        "group": item.group,
        "split": item.split,
        "source": item.run.source,
        "expected_task_status": item.expected_task_status,
        "expected_layers": sorted(set(item.expected_layers)),
        "should_abstain": item.should_abstain,
        "prediction": prediction,
        "task_correct": prediction["task_status"] == item.expected_task_status,
        "layers_correct": set(prediction["layers"]) == set(item.expected_layers),
        "compute_seconds": round(duration, 6),
    }


def benchmark(items: list[BenchmarkItem] | None = None) -> dict[str, Any]:
    """Compare error-code baseline and rules, preserving every labeled result."""
    items = synthetic_items() if items is None else items
    _validate(items)
    methods: dict[str, list[dict[str, Any]]] = {"error_code": [], "rules": []}
    for item in items:
        started = perf_counter()
        prediction = _code_prediction(item.run)
        methods["error_code"].append(_row(item, prediction, perf_counter() - started))
        started = perf_counter()
        report = diagnose(item.run)
        prediction = _rule_prediction(item.run, report)
        methods["rules"].append(_row(item, prediction, perf_counter() - started))
    return _report(items, methods)


async def benchmark_with_advisor(
    items: list[BenchmarkItem] | None = None,
    *,
    settings: AdvisorSettings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Add advisory output metrics; calls occur only with enabled settings."""
    items = synthetic_items() if items is None else items
    report = benchmark(items)
    rows = []
    for item in items:
        started = perf_counter()
        diagnosis = await advise(
            item.run, diagnose(item.run), settings=settings, transport=transport
        )
        rows.append(_row(item, _rule_prediction(item.run, diagnosis), perf_counter() - started))
    extra = _report(items, {"rules_llm": rows})
    report["methods"]["rules_llm"] = extra["methods"]["rules_llm"]
    return report


def _messages(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, payload in enumerate(payloads):
        result.extend(
            [
                {
                    "type": "ai_message",
                    "tool_calls": [{"name": "query_sales_data", "id": f"call-{index}"}],
                },
                {
                    "type": "tool_message",
                    "name": "query_sales_data",
                    "tool_call_id": f"call-{index}",
                    "content": json.dumps(payload),
                },
            ]
        )
    return result


def synthetic_items() -> list[BenchmarkItem]:
    """Thirty explicitly synthetic records in ten correlated scenario families.

    These diagnostic fixtures do not execute an Agent. For actual execution use
    demo/relyquery runners. The fixture design intentionally includes success,
    correct refusal, recovery and insufficient evidence, not only obvious errors.
    """
    cases: list[tuple[str, dict[str, Any], TaskStatus, list[Layer], bool]] = [
        ("success", {"assessment": {"passed": True}}, "passed", [], False),
        (
            "correct_refusal",
            {
                "status": "error",
                "error": "NO_BUSINESS_DATA_SOURCE",
                "messages": _messages([{"ok": False, "error_code": "NO_BUSINESS_DATA_SOURCE"}]),
                "assessment": {"passed": True},
            },
            "passed",
            [],
            False,
        ),
        (
            "tool_failure",
            {
                "status": "error",
                "error": "SQL_TRANSIENT_ERROR",
                "messages": _messages([{"ok": False, "error_code": "SQL_TRANSIENT_ERROR"}]),
                "assessment": {"passed": False},
            },
            "failed",
            ["tool"],
            False,
        ),
        (
            "budget_stop",
            {"status": "error", "error": "TOOL_CALL_LIMIT", "assessment": {"passed": False}},
            "failed",
            ["orchestration"],
            False,
        ),
        (
            "silent_wrong_value",
            {
                "final_response": "100",
                "assessment": {"passed": False, "checks": {"database_value": False}},
            },
            "failed",
            ["model"],
            False,
        ),
        (
            "protocol_mismatch",
            {
                "messages": [
                    {"type": "ai_message", "tool_calls": [{"name": "query", "id": "requested"}]},
                    {
                        "type": "tool_message",
                        "name": "query",
                        "tool_call_id": "different",
                        "content": '{"ok": true}',
                    },
                ],
                "assessment": {"passed": False},
            },
            "failed",
            ["tool"],
            False,
        ),
        (
            "missing_context",
            {
                "status": "error",
                "error": "SQL_ERROR",
                "metadata": {
                    "schema_context": "orders(amount)",
                    "database_schema": "orders(amount,status)",
                    "context_required_fields": ["status"],
                },
                "assessment": {"passed": False},
            },
            "failed",
            ["context", "tool"],
            False,
        ),
        (
            "version_difference_without_failure",
            {
                "metadata": {"context_schema_version": "v1", "database_schema_version": "v2"},
                "assessment": {"passed": True},
            },
            "passed",
            [],
            False,
        ),
        (
            "recovered_tool_error",
            {
                "messages": _messages(
                    [
                        {"ok": False, "error_code": "SQL_TRANSIENT_ERROR"},
                        {"ok": True, "data": {"rows": [[5]]}},
                    ]
                ),
                "assessment": {"passed": True},
            },
            "passed",
            [],
            False,
        ),
        ("insufficient_evidence", {}, "unknown", [], True),
    ]
    items: list[BenchmarkItem] = []
    holdout_groups = {
        "missing_context",
        "version_difference_without_failure",
        "insufficient_evidence",
    }
    for group, values, expected, layers, abstain in cases:
        for variation in range(3):
            values = {
                **values,
                "metadata": {
                    **values.get("metadata", {}),
                    "fixture_only": True,
                    "execution_mode": "recorded_fixture",
                    "source_note": "developer-authored diagnostic fixture; no Agent or live model execution",
                },
            }
            run = TraceRun(
                question=f"Synthetic {group} diagnostic example {variation + 1}",
                source="fault_injection",
                **values,
            )
            items.append(
                BenchmarkItem(
                    run=run,
                    group=group,
                    split="holdout" if group in holdout_groups else "development",
                    expected_task_status=expected,
                    expected_layers=layers,
                    should_abstain=abstain,
                )
            )
    return items


async def build_demo_benchmark() -> list[BenchmarkItem]:
    """Execute current SQLite demo scenarios and attach declared signal labels.

    Every scenario really executes the current runner. Labels describe expected
    observable diagnostics, not experimentally proven causes. The final partial
    record is a controlled removal of acceptance evidence from a fresh execution.
    """
    from tracerca.demo import run_demo

    labels: dict[str, tuple[TaskStatus, list[Layer]]] = {
        "success": ("passed", []),
        "unsupported": ("passed", []),
        "wrong_total": ("failed", ["model"]),
        "tool_failure": ("failed", ["tool"]),
        "budget": ("failed", ["orchestration"]),
        "protocol": ("failed", ["tool"]),
        "context_missing": ("failed", ["context", "tool"]),
        "schema_stale": ("failed", ["context", "tool"]),
        "recovered": ("passed", []),
    }
    holdout = {"context_missing", "schema_stale", "recovered", "acceptance_omitted"}
    items = []
    for scenario, (status, layers) in labels.items():
        run = await run_demo(scenario)
        items.append(
            BenchmarkItem(
                run=run,
                group=scenario,
                split="holdout" if scenario in holdout else "development",
                expected_task_status=status,
                expected_layers=layers,
            )
        )
    partial = await run_demo("success")
    partial.assessment = {}
    partial.source = "fault_injection"
    partial.metadata["benchmark_mutation"] = (
        "acceptance evidence omitted after a fresh runner execution"
    )
    items.append(
        BenchmarkItem(
            run=partial,
            group="acceptance_omitted",
            split="holdout",
            expected_task_status="unknown",
            expected_layers=[],
            should_abstain=True,
        )
    )
    return items
