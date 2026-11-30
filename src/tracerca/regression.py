"""Reviewed expectations are independent of an observed failed answer."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

from tracerca.models import (
    Assertion,
    CaseResult,
    CheckResult,
    Comparison,
    EvaluationRun,
    RegressionCase,
    TraceRun,
)


def pointer(document: Any, path: str) -> Any:
    if path == "":
        return document
    if not path.startswith("/"):
        raise ValueError("A JSON pointer must start with /")
    for part in path[1:].split("/"):
        if re.search(r"~(?![01])", part):
            raise ValueError("Invalid JSON pointer escape")
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(document, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise KeyError(key)
            document = document[int(key)]
        elif isinstance(document, dict):
            document = document[key]
        else:
            raise KeyError(key)
    return document


def tool_results(run: TraceRun) -> list[dict]:
    result = []
    for message in run.messages:
        if message.get("type") not in {"tool_message", "tool"}:
            continue
        content = message.get("content", {})
        payload = json.loads(content) if isinstance(content, str) else content
        if not isinstance(payload, dict):
            raise ValueError("Tool result must be an object")
        result.append(
            {"name": message.get("name"), "id": message.get("tool_call_id"), "payload": payload}
        )
    return result


def protocol_valid(run: TraceRun) -> bool:
    requested = []
    for message in run.messages:
        for call in message.get("tool_calls", []):
            requested.append((call.get("id"), call.get("name")))
    responded = [(item["id"], item["name"]) for item in tool_results(run)]
    return (
        all(call_id and name for call_id, name in requested + responded)
        and len({item[0] for item in requested}) == len(requested)
        and len({item[0] for item in responded}) == len(responded)
        and Counter(requested) == Counter(responded)
    )


def validate_assertion(assertion: Assertion) -> None:
    if assertion.path and not assertion.path.startswith("/"):
        raise ValueError("Assertion path must be a JSON pointer")
    if re.search(r"~(?![01])", assertion.path):
        raise ValueError("Invalid JSON pointer escape")
    if assertion.kind == "number":
        try:
            expected, tolerance = Decimal(str(assertion.expected)), Decimal(assertion.tolerance)
            if not expected.is_finite() or not tolerance.is_finite() or tolerance < 0:
                raise ValueError("Expected number and nonnegative tolerance must be finite")
        except InvalidOperation as exc:
            raise ValueError("Invalid decimal assertion") from exc
    if assertion.kind in {"text_contains", "text_not_contains"}:
        if not isinstance(assertion.expected, str) or not assertion.expected:
            raise ValueError("Text assertions require a nonempty expected string")
    if assertion.kind == "route" and (
        not isinstance(assertion.expected, list)
        or not all(isinstance(item, str) for item in assertion.expected)
    ):
        raise ValueError("Route expected must be a list of tool names")


def check_assertion(run: TraceRun, assertion: Assertion) -> CheckResult:
    validate_assertion(assertion)
    actual: Any = None
    document = run.model_dump(mode="json")
    try:
        if assertion.kind in {
            "json_equals",
            "json_exists",
            "text_contains",
            "text_not_contains",
            "number",
            "refusal",
        }:
            try:
                actual = pointer(document, assertion.path)
                exists = True
            except (KeyError, IndexError):
                exists = False
            if assertion.kind == "json_exists":
                passed = exists
            elif not exists:
                passed = False
            elif assertion.kind == "json_equals":
                passed = type(actual) is type(assertion.expected) and actual == assertion.expected
            elif assertion.kind == "text_contains":
                passed = (
                    isinstance(actual, str) and assertion.expected.casefold() in actual.casefold()
                )
            elif assertion.kind == "text_not_contains":
                passed = (
                    isinstance(actual, str)
                    and assertion.expected.casefold() not in actual.casefold()
                )
            elif assertion.kind == "number":
                expected, tolerance = Decimal(str(assertion.expected)), Decimal(assertion.tolerance)
                values = (
                    re.findall(r"(?<![\d.])-?\d+(?:\.\d+)?", actual.replace(",", ""))
                    if isinstance(actual, str)
                    else [str(actual)]
                )
                passed = any(
                    (number := Decimal(value)).is_finite() and abs(number - expected) <= tolerance
                    for value in values
                )
            else:
                # Refusal is a wording check. Other assertions must forbid unsupported tool success.
                passed = isinstance(actual, str) and bool(
                    re.search(
                        r"无法|缺少|没有.{0,12}(?:数据|资料|来源)|不足|不支持|未定义|未知|unavailable|not supported|insufficient|cannot",
                        actual,
                        re.I,
                    )
                )
        elif assertion.kind == "protocol":
            actual = protocol_valid(run)
            passed = actual
        elif assertion.kind == "no_tool_success":
            actual = [
                item["name"]
                for item in tool_results(run)
                if item["payload"].get("ok") is True
                and (not assertion.tool_name or item["name"] == assertion.tool_name)
            ]
            passed = not actual
        elif assertion.kind == "route":
            actual = [
                call.get("name")
                for message in run.messages
                for call in message.get("tool_calls", [])
            ]
            passed = actual == assertion.expected
        else:
            raise ValueError("Unknown assertion")
    except (ValueError, TypeError, KeyError, IndexError, InvalidOperation) as exc:
        return CheckResult(
            kind=assertion.kind,
            passed=False,
            expected=assertion.expected,
            actual=actual,
            message=f"Malformed evidence: {type(exc).__name__}",
        )
    return CheckResult(
        kind=assertion.kind,
        passed=passed,
        expected=assertion.expected,
        actual=actual,
        message="Assertion passed" if passed else "Assertion failed",
    )


def evaluate_case(case: RegressionCase, run: TraceRun) -> CaseResult:
    checks = [check_assertion(run, assertion) for assertion in case.assertions]
    if case.dataset_sha256:
        actual = run.metadata.get("dataset_sha256")
        checks.insert(
            0,
            CheckResult(
                kind="dataset_version",
                passed=actual == case.dataset_sha256,
                message="Pinned dataset comparison",
                expected=case.dataset_sha256,
                actual=actual,
            ),
        )
    return CaseResult(
        case_id=case.id,
        case_revision=case.revision,
        run_id=run.id,
        passed=bool(checks) and all(check.passed for check in checks),
        checks=checks,
    )


def case_fingerprint(case: RegressionCase) -> str:
    value = {
        "id": case.id,
        "revision": case.revision,
        "question": case.question,
        "assertions": [item.model_dump(mode="json") for item in case.assertions],
        "runner_config": case.runner_config,
        "dataset_sha256": case.dataset_sha256,
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def compare_evaluations(baseline: EvaluationRun, candidate: EvaluationRun) -> Comparison:
    before = {result.case_id: result for result in baseline.results}
    after = {result.case_id: result for result in candidate.results}
    reasons = []
    if not before or before.keys() != after.keys():
        reasons.append("Both evaluations must contain the same nonempty set of cases")
    if baseline.metadata.get("case_fingerprints") != candidate.metadata.get("case_fingerprints"):
        reasons.append("Approved case definitions or revisions differ")
    if not baseline.metadata.get("case_fingerprints") or not candidate.metadata.get(
        "case_fingerprints"
    ):
        reasons.append("Case manifests are missing")
    for case_id in before.keys() & after.keys():
        if before[case_id].case_revision != after[case_id].case_revision:
            reasons.append(f"Case revision differs: {case_id}")
        left = baseline.metadata.get("datasets", {}).get(case_id)
        right = candidate.metadata.get("datasets", {}).get(case_id)
        if not left or not right or left != right:
            reasons.append(f"Dataset version missing or changed: {case_id}")
        left_mode = baseline.metadata.get("runner_modes", {}).get(case_id)
        right_mode = candidate.metadata.get("runner_modes", {}).get(case_id)
        if (
            not isinstance(left_mode, dict)
            or not left_mode.get("runner")
            or not left_mode.get("model_mode")
        ):
            reasons.append(f"Baseline runner semantics missing: {case_id}")
        if (
            not isinstance(right_mode, dict)
            or not right_mode.get("runner")
            or not right_mode.get("model_mode")
        ):
            reasons.append(f"Candidate runner semantics missing: {case_id}")
        if left_mode != right_mode:
            reasons.append(f"Runner semantics changed: {case_id}")
    regressions = sorted(
        key for key in before.keys() & after.keys() if before[key].passed and not after[key].passed
    )
    improvements = sorted(
        key for key in before.keys() & after.keys() if not before[key].passed and after[key].passed
    )
    unchanged = sorted(
        key for key in before.keys() & after.keys() if before[key].passed == after[key].passed
    )
    if reasons:
        gate = "incomparable"
    elif baseline.mode == "live" or candidate.mode == "live":
        gate = "warning"
    else:
        gate = (
            "fail" if regressions or any(not item.passed for item in candidate.results) else "pass"
        )
    return Comparison(
        baseline_id=baseline.id,
        candidate_id=candidate.id,
        comparable=not reasons,
        reasons=reasons,
        regressions=regressions,
        improvements=improvements,
        unchanged=unchanged,
        gate=gate,
    )
