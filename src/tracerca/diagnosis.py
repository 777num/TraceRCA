"""Deterministic observations with resolvable evidence, not universal causal claims.

The five ``layer`` values describe where a signal was observed. A rule firing is
not proof that fixing that layer would repair the final task. Task acceptance is
reported independently from execution status and tool-level errors.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from tracerca.models import Diagnosis, Evidence, Finding, TraceRun

RULE_VERSION = "1.1"
BUDGET_CODES = {
    "TOOL_CALL_LIMIT",
    "GRAPH_RECURSION_LIMIT",
    "SQL_RECURSION_LIMIT",
    "MODEL_CALL_LIMIT",
    "MODEL_BUDGET_EXCEEDED",
    "CALL_BUDGET_EXCEEDED",
    "CallBudgetExceededError",
    "GraphRecursionError",
    "REQUEST_TIMEOUT",
}
CONTROLLED_CODES = {"NO_BUSINESS_DATA_SOURCE", "UNKNOWN_METRIC"}


def resolve_pointer(document: Any, path: str) -> Any:
    """Resolve an RFC 6901 JSON pointer; reject malformed escapes and indices."""
    if path == "":
        return document
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("A JSON pointer must be empty or start with '/'")
    current = document
    for encoded in path[1:].split("/"):
        if re.search(r"~(?![01])", encoded):
            raise ValueError("Invalid JSON pointer escape")
        token = encoded.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if token not in current:
                raise ValueError(f"JSON pointer member not found: {token}")
            current = current[token]
        elif isinstance(current, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", token):
                raise ValueError("Invalid JSON pointer array index")
            index = int(token)
            if index >= len(current):
                raise ValueError("JSON pointer array index out of range")
            current = current[index]
        else:
            raise ValueError("JSON pointer traverses a scalar value")
    return current


def _payload(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class ToolRecord:
    name: str
    call_id: str | None
    payload: dict[str, Any]
    path: str
    request_key: str | None = None
    retry_of: str | None = None
    span_id: str | None = None


def _canonical_request(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError):
        return None


def _call_requests(run: TraceRun) -> dict[str, str]:
    requests: dict[str, str] = {}
    for message in run.messages:
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("id"), str):
                continue
            if isinstance(call.get("args"), dict):
                key = _canonical_request(call["args"])
                if key is not None:
                    requests[call["id"]] = key
    return requests


def _retry_reference(payload: dict[str, Any]) -> str | None:
    reference = payload.get("retry_of")
    if not isinstance(reference, str) and isinstance(payload.get("data"), dict):
        reference = payload["data"].get("retry_of")
    return reference if isinstance(reference, str) else None


def _capture_gaps(run: TraceRun) -> list[tuple[str, str]]:
    """Return (affected absolute pointer, marker pointer), without guessing gaps."""
    gaps: list[tuple[str, str]] = []
    reports = run.metadata.get("capture_truncations")
    if isinstance(reports, list):
        for entry in reports:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                path = entry["path"]
                gaps.append(
                    (
                        path if path.startswith("/") or not path else "/" + path,
                        "/metadata/capture_truncations",
                    )
                )
    for index, event in enumerate(run.events):
        reports = event.data.get("_capture_truncations")
        if not isinstance(reports, list):
            continue
        for entry in reports:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                local = entry["path"]
                gaps.append(
                    (
                        f"/events/{index}/data" + (local if local.startswith("/") else "/" + local),
                        f"/events/{index}/data/_capture_truncations",
                    )
                )
    return gaps


def _path_affected(path: str, gaps: list[tuple[str, str]]) -> bool:
    return any(
        not affected or path == affected or path.startswith(affected + "/") for affected, _ in gaps
    )


def _ledger_partial(gaps: list[tuple[str, str]]) -> bool:
    # Truncated prompts or tool content do not erase authoritative call IDs.
    # Only gaps affecting the final call/reply ledger relax missing-ID checks.
    pattern = re.compile(
        r"^/messages(?:$|/[0-9]+(?:$|/(?:type|name|tool_call_id)$|"
        r"/tool_calls(?:$|/[0-9]+(?:$|/(?:name|id)$))))"
    )
    return any(not path or pattern.search(path) for path, _ in gaps)


def _same_request(before: ToolRecord, after: ToolRecord) -> bool:
    if before.name != after.name:
        return False
    if after.retry_of and after.retry_of in {before.call_id, before.span_id}:
        return True
    return before.request_key is not None and before.request_key == after.request_key


def tool_records(run: TraceRun) -> list[ToolRecord]:
    """Prefer authoritative final ToolMessages; use callbacks for partial runs."""
    records: list[ToolRecord] = []
    requests = _call_requests(run)
    spans = {
        event.data.get("tool_call_id"): event.span_id
        for event in run.events
        if isinstance(event.data.get("tool_call_id"), str)
    }
    for index, message in enumerate(run.messages):
        if message.get("type") not in {"tool_message", "tool", "ToolMessage"}:
            continue
        payload = _payload(message.get("content"))
        if payload is not None:
            call_id = message.get("tool_call_id")
            call_id = call_id if isinstance(call_id, str) else None
            records.append(
                ToolRecord(
                    str(message.get("name") or "unknown"),
                    call_id,
                    payload,
                    f"/messages/{index}/content",
                    requests.get(call_id),
                    _retry_reference(payload),
                    spans.get(call_id),
                )
            )
    if records:
        return records
    for index, event in enumerate(run.events):
        if event.kind not in {"tool_end", "tool_result"}:
            continue
        data = event.data
        key = "output" if "output" in data else "result"
        payload = _payload(data.get(key))
        if payload is None:
            continue
        if payload.get("type") in {"tool", "tool_message"} or "content" in payload:
            message = payload
            payload = _payload(message.get("content"))
            name = str(message.get("name") or event.name)
            call_id = message.get("tool_call_id")
        else:
            name = str(data.get("name") or event.name)
            call_id = data.get("tool_call_id")
        if payload is not None:
            call_id = call_id if isinstance(call_id, str) else None
            starts = [
                item
                for item in run.events[:index]
                if item.kind == "tool_start"
                and event.span_id is not None
                and item.span_id == event.span_id
            ]
            request = requests.get(call_id)
            if request is None and starts:
                request = _canonical_request(starts[-1].data.get("inputs"))
            records.append(
                ToolRecord(
                    name,
                    call_id,
                    payload,
                    f"/events/{index}/data/{key}",
                    request,
                    _retry_reference(data) or _retry_reference(payload),
                    event.span_id,
                )
            )
    return records


def protocol_check(run: TraceRun) -> tuple[bool | None, dict[str, Any]]:
    """Check the complete call/result ledger when both sides were collected.

    ``None`` means incomplete collection, not successful protocol validation.
    Reused IDs, mismatched names, extra/missing replies all fail the check.
    Replies may arrive in a different order when tools execute concurrently.
    """
    calls: list[tuple[str, str]] = []
    replies: list[tuple[str, str]] = []
    malformed = False
    gaps = _capture_gaps(run)
    partial = _ledger_partial(gaps)
    for message in run.messages:
        if message.get("type") in {"ai_message", "ai", "AIMessage"}:
            raw_calls = message.get("tool_calls", [])
            if not isinstance(raw_calls, list):
                malformed = True
                continue
            for call in raw_calls:
                if not isinstance(call, dict):
                    malformed = True
                    continue
                if not all(isinstance(call.get(key), str) and call[key] for key in ("name", "id")):
                    malformed = True
                calls.append((str(call.get("name", "")), str(call.get("id", ""))))
        if message.get("type") in {"tool_message", "tool", "ToolMessage"}:
            if not all(
                isinstance(message.get(key), str) and message[key]
                for key in ("name", "tool_call_id")
            ):
                malformed = True
            replies.append((str(message.get("name", "")), str(message.get("tool_call_id", ""))))
    details = {"calls": calls, "replies": replies, "ledger_partial": partial}
    if malformed:
        details["malformed_calls"] = True
        return (None if partial else False), details
    if not calls and not replies:
        return None, details
    if not calls:
        return None, details
    identifiers = [identifier for _, identifier in calls]
    reply_ids = [identifier for _, identifier in replies]
    unique = (
        len(set(identifiers)) == len(identifiers)
        and all(identifiers)
        and len(set(reply_ids)) == len(reply_ids)
        and all(reply_ids)
    )
    if partial:
        # A missing counterpart might have been truncated. Known duplicate IDs
        # remain a defect when the IDs themselves were preserved.
        id_gap = any(re.search(r"/(?:id|tool_call_id)$", path) for path, _ in gaps)
        if not unique and not id_gap:
            return False, details
        return None, details
    return bool(unique and Counter(calls) == Counter(replies)), details


def _accepted_task(run: TraceRun) -> str:
    assessment = run.assessment
    if isinstance(assessment.get("task_correct"), bool):
        accepted = assessment["task_correct"]
        facts = assessment.get("factuality")
        if isinstance(facts, dict) and facts.get("passed") is False:
            accepted = False
        return "passed" if accepted else "failed"
    if isinstance(assessment.get("passed"), bool):
        return "passed" if assessment["passed"] else "failed"
    # Successful execution cannot establish business correctness. Equally, an
    # unsupported question can be correctly rejected with an error status.
    return "unknown"


def _finding(
    rule_id: str,
    layer: str,
    title: str,
    explanation: str,
    paths: list[str],
    *,
    is_failure: bool = True,
    recovered: bool = False,
    severity: str = "warning",
    requires_experiment: bool = False,
) -> Finding:
    return Finding(
        rule_id=rule_id,
        layer=layer,
        title=title,
        explanation=explanation,
        evidence=[Evidence(path=path) for path in paths],
        is_failure=is_failure,
        recovered=recovered,
        severity=severity,
        requires_experiment=requires_experiment,
    )


def _has_field(schema: Any, field: str) -> bool:
    # This is an observation about the recorded schema text, not an independent
    # introspection of a live database and not SQL semantic verification.
    text = schema if isinstance(schema, str) else json.dumps(schema, ensure_ascii=False)
    return bool(re.search(rf"(?<![\w]){re.escape(field)}(?![\w])", text, re.IGNORECASE))


def _context_observations(run: TraceRun, task_status: str) -> list[Finding]:
    metadata = run.metadata
    findings: list[Finding] = []
    context_key = next(
        (key for key in ("schema_context", "context_schema") if key in metadata), None
    )
    database_key = next((key for key in ("database_schema", "db_schema") if key in metadata), None)
    fields_key = next(
        (key for key in ("context_required_fields", "required_fields") if key in metadata), None
    )
    if context_key and database_key and fields_key:
        fields = metadata[fields_key]
        if isinstance(fields, list):
            missing = [
                field
                for field in fields
                if isinstance(field, str)
                and _has_field(metadata[database_key], field)
                and not _has_field(metadata[context_key], field)
            ]
            if missing:
                findings.append(
                    _finding(
                        "context.required_field_missing",
                        "context",
                        "记录的上下文缺少所需字段",
                        f"声明为任务所需且出现在数据库快照中的字段未见于模型上下文：{', '.join(missing)}。"
                        "这确认了记录间的差异，不能单凭此差异确定最终失败的根因。",
                        [
                            f"/metadata/{context_key}",
                            f"/metadata/{database_key}",
                            f"/metadata/{fields_key}",
                        ],
                        is_failure=task_status == "failed",
                        requires_experiment=True,
                    )
                )
    context_version = metadata.get("context_schema_version")
    database_version = metadata.get("database_schema_version")
    if (
        context_version is not None
        and database_version is not None
        and context_version != database_version
    ):
        findings.append(
            _finding(
                "context.schema_version_mismatch",
                "context",
                "上下文与数据库快照版本不一致",
                "记录中的 Schema 版本标识不同。应核对采集时间与实际字段差异；"
                "运行后读取的新版本不能证明运行时使用了过期 Schema。",
                ["/metadata/context_schema_version", "/metadata/database_schema_version"],
                is_failure=False,
                requires_experiment=True,
            )
        )
    return findings


def _event_request(run: TraceRun, index: int) -> str | None:
    event = run.events[index]
    if "inputs" in event.data:
        return _canonical_request(event.data["inputs"])
    for earlier_index in range(index - 1, -1, -1):
        earlier = run.events[earlier_index]
        if (
            event.span_id is not None
            and earlier.span_id == event.span_id
            and earlier.kind
            in {
                "tool_start",
                "model_start",
                "llm_start",
            }
        ):
            return _canonical_request(earlier.data.get("inputs"))
    return None


def _successful_end(event: Any) -> bool:
    if event.kind in {"model_end", "llm_end"}:
        return True
    if event.kind not in {"tool_end", "tool_result"}:
        return False
    payload = _payload(event.data.get("output", event.data.get("result")))
    if payload is not None and "content" in payload:
        payload = _payload(payload["content"])
    if payload is not None and payload.get("ok") is False:
        return False
    return True


def _callback_recovered(run: TraceRun, index: int) -> bool:
    event = run.events[index]
    request = _event_request(run, index)
    model_error = event.kind in {"model_error", "llm_error"}
    for later_index in range(index + 1, len(run.events)):
        later = run.events[later_index]
        if not _successful_end(later):
            continue
        if model_error != (later.kind in {"model_end", "llm_end"}):
            continue
        if event.span_id is not None and later.span_id == event.span_id:
            return True
        retry_of = _retry_reference(later.data)
        if retry_of is not None and retry_of == event.span_id:
            return True
        if event.name and later.name == event.name and request is not None:
            if request == _event_request(run, later_index):
                return True
    return False


def diagnose(run: TraceRun) -> Diagnosis:
    """Generate reproducible findings whose evidence resolves in this exact run."""
    task_status = _accepted_task(run)
    findings: list[Finding] = []
    unknown: list[str] = []
    gaps = _capture_gaps(run)
    if gaps:
        unknown.append(
            "采集记录包含显式截断或类型省略标记；诊断只依据保留内容，缺失证据不能视为原始执行缺陷。"
        )
    if _ledger_partial(gaps):
        unknown.append("工具消息或调用 ID 账本存在采集缺口，缺少返回不能直接判为协议失败。")
    if isinstance(run.metadata.get("dropped_events"), int) and run.metadata["dropped_events"] > 0:
        unknown.append("采集器达到事件上限，部分事件未记录；不能完整重建执行过程。")
    records = tool_records(run)
    protocol, _ = protocol_check(run)
    if protocol is False:
        findings.append(
            _finding(
                "tool.protocol_mismatch",
                "tool",
                "工具调用与返回协议不一致",
                "完整消息账本中的名称与调用 ID 不能一一对应、调用结构不合法，或调用 ID 重复。"
                "该结论描述协议事实，不推断模型能力或编排代码的唯一根因。",
                ["/messages"],
                severity="error",
            )
        )
        task_status = "failed"
    elif protocol is None and records:
        unknown.append("未采集完整工具调用账本，不能确认调用 ID 协议是否匹配。")

    for index, message in enumerate(run.messages):
        if message.get("type") not in {"tool_message", "tool", "ToolMessage"}:
            continue
        payload = _payload(message.get("content"))
        declared_contract = (
            run.project == "relyquery" or run.metadata.get("tool_contract") == "ToolResult"
        )
        has_contract = payload is not None and "ok" in payload
        if not declared_contract and not has_contract:
            continue
        invalid = (
            payload is None
            or not isinstance(payload.get("ok"), bool)
            or (
                payload.get("ok") is True
                and (payload.get("error_code") is not None or payload.get("error") is not None)
            )
            or (payload.get("ok") is False and not payload.get("error_code"))
        )
        if invalid:
            content_path = f"/messages/{index}/content"
            if _path_affected(content_path, gaps):
                unknown.append(
                    "工具结果内容曾被截断，不能把保存后的不完整 JSON 直接归为工具契约违规。"
                )
                continue
            findings.append(
                _finding(
                    "tool.invalid_result",
                    "tool",
                    "工具结果不满足已声明的结构化契约",
                    "ToolResult 必须是 JSON 对象并包含布尔 ok；成功结果不能同时携带错误，失败结果必须声明错误码。",
                    [
                        f"/messages/{index}/content"
                        if "content" in message
                        else f"/messages/{index}"
                    ],
                    severity="error",
                )
            )
            task_status = "failed"

    seen_codes: set[str] = set()
    for index, record in enumerate(records):
        payload = record.payload
        if payload.get("ok") is True:
            data = payload.get("data")
            if (
                isinstance(data, dict)
                and "business_sources" in data
                and data["business_sources"] == []
            ):
                findings.append(
                    _finding(
                        "data.false_success",
                        "data",
                        "无业务来源的结果被标为成功",
                        "工具同时报告 ok=true 与 business_sources=[]，不满足该数据查询工具的来源契约。"
                        "SQL 能执行并不证明业务查询成功。",
                        [record.path],
                        severity="error",
                    )
                )
                task_status = "failed"
            continue
        if payload.get("ok") is not False:
            continue
        code = str(payload.get("error_code") or "UNKNOWN_TOOL_ERROR")
        seen_codes.add(code)
        recovered_record = next(
            (
                later
                for later in records[index + 1 :]
                if _same_request(record, later) and later.payload.get("ok") is True
            ),
            None,
        )
        recovered = recovered_record is not None
        paths = [record.path] + ([recovered_record.path] if recovered_record else [])
        is_failure = not recovered and task_status != "passed" and code not in CONTROLLED_CODES
        if code in CONTROLLED_CODES:
            is_failure = task_status == "failed" and not recovered
        severity = "info" if recovered or task_status == "passed" else "warning"
        if code in BUDGET_CODES:
            layer, rule_id, title = (
                "orchestration",
                "orchestration.budget_exhausted",
                "执行触及配置预算",
            )
            detail = "预算耗尽是可观测的停止原因；持续工具失败、循环策略或预算设置均可能参与，不能直接确定编排根因。"
        elif code == "NO_BUSINESS_DATA_SOURCE":
            layer, rule_id, title = "data", "data.no_business_source", "业务来源检查拒绝了查询结果"
            detail = "来源检查未确认有效业务表。对不支持问题的明确拒绝可通过业务验收；不能直接推断数据库数据质量有问题。"
        else:
            layer, rule_id, title = "tool", "tool.reported_error", f"工具报告 {code}"
            detail = "记录确认工具边界报告了错误；错误码本身不能区分上下文、生成内容与依赖环境等潜在原因。"
        if recovered:
            detail += (
                " 后续相同请求参数或显式关联的重试成功，标记为已恢复，不作为未解决的最终失败。"
            )
        elif any(
            later.name == record.name and later.payload.get("ok") is True
            for later in records[index + 1 :]
        ):
            detail += " 后续同名工具成功缺少同一请求的关联证据，不能据此确认本次错误已恢复。"
        findings.append(
            _finding(
                rule_id,
                layer,
                title,
                detail,
                paths,
                is_failure=is_failure,
                recovered=recovered,
                severity=severity,
            )
        )

    if run.error:
        code = run.error
        budget = (
            code in BUDGET_CODES or "budget" in code.casefold() or "recursion" in code.casefold()
        )
        explicit_callback = any(
            event.kind in {"tool_error", "model_error", "llm_error"}
            and (
                event.data.get("error_code") == code
                or (
                    isinstance(event.data.get("error"), dict)
                    and event.data["error"].get("type") == code
                )
            )
            for event in run.events
        )
        if code not in seen_codes and not explicit_callback:
            findings.append(
                _finding(
                    "orchestration.budget_exhausted" if budget else "execution.reported_error",
                    "orchestration" if budget else "tool",
                    "执行触及配置预算" if budget else "运行记录了执行错误",
                    "运行边界记录了停止或错误信息；它不直接确定业务任务是否正确处理，也不证明唯一根因。",
                    ["/error", "/status"],
                    is_failure=task_status != "passed" and code not in CONTROLLED_CODES,
                    severity="info" if task_status == "passed" else "warning",
                )
            )

    # Callback-only failed runs may not have a final state/ToolMessage ledger.
    existing_error_paths = {e.path for finding in findings for e in finding.evidence}
    for index, event in enumerate(run.events):
        if event.kind not in {"tool_error", "model_error", "llm_error"}:
            continue
        path = f"/events/{index}/data"
        if path in existing_error_paths:
            continue
        later_success = _callback_recovered(run, index)
        findings.append(
            _finding(
                "execution.callback_error",
                "model" if event.kind != "tool_error" else "tool",
                "回调记录了执行异常",
                "此处确认执行异常事件；依赖故障与生成内容等原因仍需补证。",
                [path],
                is_failure=not later_success and task_status != "passed",
                recovered=later_success,
                severity="info" if later_success else "warning",
            )
        )

    checks = run.assessment.get("checks", {})
    facts = run.assessment.get("factuality", {})
    factual_failed = isinstance(facts, dict) and facts.get("passed") is False
    business_keys = {
        "database_value",
        "answer_value",
        "scope_in_answer",
        "numeric_oracle",
        "business_correct",
    }
    failed_keys = (
        [key for key, value in checks.items() if value is False] if isinstance(checks, dict) else []
    )
    # A SQL exception has no numeric result, and a protocol error can make an
    # aggregate assessment false. Do not misreport either as a model-output
    # defect just because their absent result also fails the numeric check.
    query_succeeded = any(
        record.name == "query_sales_data" and record.payload.get("ok") is True for record in records
    )
    output_available = run.status == "completed" or query_succeeded
    explicit_fact_checks = facts.get("checks", {}) if isinstance(facts, dict) else {}
    fact_check_failed = isinstance(explicit_fact_checks, dict) and any(
        value is False for value in explicit_fact_checks.values()
    )
    business_output_failed = bool(business_keys.intersection(failed_keys)) and output_available
    factual_output_failed = (
        factual_failed
        and protocol is not False
        and (fact_check_failed or run.status == "completed")
    )
    if factual_output_failed or business_output_failed:
        paths = ["/assessment/checks"] if business_keys.intersection(failed_keys) else []
        if factual_failed:
            paths.append("/assessment/factuality")
        findings.append(
            _finding(
                "model.business_acceptance_failed",
                "model",
                "查询或回答未通过已记录的业务验收",
                "业务数值、口径或事实检查未通过，即使执行状态 completed 也应保留失败。"
                "model 层表示生成产物的检查位置，不等于证明模型能力不足；验收本身也应经人工审核。",
                paths,
                severity="error",
                requires_experiment=True,
            )
        )
        task_status = "failed"
    efficiency = run.assessment.get("efficiency")
    if isinstance(efficiency, dict) and efficiency.get("passed") is False:
        findings.append(
            _finding(
                "orchestration.route_inefficient",
                "orchestration",
                "工具路径未满足效率期望",
                "已记录的实际路径与期望不一致。路径效率与任务正确性分开；有效替代路径应由用例审核确认。",
                ["/assessment/efficiency"],
                is_failure=False,
            )
        )

    findings.extend(_context_observations(run, task_status))
    if task_status == "unknown":
        unknown.append("没有明确的业务验收结论；执行成功或错误码都不能单独证明任务正确性。")
    if task_status == "failed" and not any(finding.is_failure for finding in findings):
        findings.append(
            _finding(
                "acceptance.failed_unattributed",
                "model",
                "业务验收失败，尚不能定位原因",
                "记录声明验收失败，但当前规则没有足够证据把它定位到具体环节。model 仅标记生成产物验收位置。",
                ["/assessment"],
                requires_experiment=True,
            )
        )
        unknown.append("失败已知，具体原因未知；需要更多运行上下文或对照实验。")
    if run.status == "running":
        unknown.append("运行尚未结束，当前诊断是部分证据的快照。")
    document = run.model_dump(mode="json")
    for finding in findings:
        for evidence in finding.evidence:
            resolve_pointer(document, evidence.path)
    return Diagnosis(
        run_id=run.id,
        task_status=task_status,
        findings=findings,
        unknown_reasons=unknown,
        rule_version=RULE_VERSION,
    )
