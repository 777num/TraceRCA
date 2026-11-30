import httpx
import pytest

from tracerca.advisor import AdvisorSettings
from tracerca.benchmark import (
    BenchmarkItem,
    benchmark,
    benchmark_with_advisor,
    build_demo_benchmark,
    synthetic_items,
)
from tracerca.models import TraceRun


def test_synthetic_benchmark_reports_correlated_families_not_real_accuracy():
    report = benchmark()
    assert report["samples"] == 30
    assert report["scenario_families"] == 10
    assert report["sources"] == {"fault_injection": 30}
    assert report["label_sources"] == {"developer_authored": 30}
    assert report["human_timing"]["seconds"] is None
    rules = report["methods"]["rules"]
    assert rules["overall"]["task_correct"] == 30
    assert rules["overall"]["layer_exact_matches"] == 30
    assert rules["overall"]["false_positives"] == 0
    assert rules["overall"]["reference_validity_rate"] == 1
    assert rules["overall"]["evidence_support_accuracy"] is None
    assert rules["overall"]["abstentions"] == 3
    assert rules["by_split"]["holdout"]["n"] == 9
    assert report["methods"]["error_code"]["overall"]["false_positives"] > 0


def test_family_cannot_leak_across_development_and_holdout():
    items = synthetic_items()[:2]
    items[1] = items[1].model_copy(update={"split": "holdout"})
    with pytest.raises(ValueError, match="families cross"):
        benchmark(items)


def test_duplicate_record_cannot_inflate_count():
    item = synthetic_items()[0]
    with pytest.raises(ValueError, match="same run"):
        benchmark([item, item])


def test_metrics_separate_sources_and_preserve_errors_and_abstentions():
    a = BenchmarkItem(
        run=TraceRun(question="unknown", source="historical"),
        group="a",
        expected_task_status="failed",
        expected_layers=["tool"],
    )
    b = BenchmarkItem(
        run=TraceRun(question="normal", source="offline", assessment={"passed": True}),
        group="b",
        expected_task_status="passed",
    )
    report = benchmark([a, b])
    assert report["methods"]["rules"]["overall"]["task_accuracy"] == 0.5
    assert report["methods"]["rules"]["overall"]["coverage"] == 0.5
    assert (
        report["methods"]["rules"]["by_source"]["historical"]["missed_or_abstained_failures"] == 1
    )
    assert report["methods"]["rules"]["items"][0]["prediction"]["task_status"] == "unknown"


@pytest.mark.asyncio
async def test_disabled_advisor_benchmark_has_same_rule_verdicts_without_network():
    def forbidden(request):
        raise AssertionError("No model calls expected")

    report = await benchmark_with_advisor(
        synthetic_items()[:3], settings=AdvisorSettings(), transport=httpx.MockTransport(forbidden)
    )
    assert report["methods"]["rules_llm"]["overall"]["hypotheses"] == 0
    assert (
        report["methods"]["rules_llm"]["overall"]["task_correct"]
        == report["methods"]["rules"]["overall"]["task_correct"]
    )
    assert all(
        row["prediction"]["advisor_status"] == "disabled"
        for row in report["methods"]["rules_llm"]["items"]
    )


def test_empty_dataset_rejected():
    with pytest.raises(ValueError, match="at least one"):
        benchmark([])


@pytest.mark.asyncio
async def test_actual_demo_benchmark_executes_sql_and_labels_observations():
    items = await build_demo_benchmark()
    assert len(items) == 10
    assert any(item.run.metadata.get("executed_sql") for item in items)
    report = benchmark(items)
    assert report["methods"]["rules"]["overall"]["task_correct"] == 10
    assert report["methods"]["rules"]["overall"]["layer_exact_matches"] == 10
    assert report["methods"]["rules"]["overall"]["abstentions"] == 1
    assert report["sources"]["offline"] == 3
