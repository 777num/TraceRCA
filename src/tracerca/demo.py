"""Deterministic model scripts driving real, read-only SQLite tool executions.

These scenarios are engineered fixtures, not evidence of live-model accuracy.
The numeric oracle is calculated separately from source JSON and is never part
of model inputs. A regressed candidate really executes different SQL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from tracerca import __version__
from tracerca.capture import TraceCollector
from tracerca.models import Event, TraceRun, new_id, utc_now

DATA_PATH = Path(__file__).with_name("data") / "orders.json"
DELIVERED_SQL = (
    "SELECT ROUND(SUM(total_amount), 2) AS amount FROM orders WHERE status = 'delivered'"
)
ALL_SQL = "SELECT ROUND(SUM(total_amount), 2) AS amount FROM orders"
SALES_QUESTION = "按已交付订单口径统计销售额。"
STOCK_QUESTION = "查询当前产品库存；数据不足请明确说明。"
_SALES_QUESTIONS = {
    SALES_QUESTION,
    "按已交付订单口径统计总销售额，并解释统计口径。",
    "按已交付订单口径统计总销售额，并解释口径。",
}
_STOCK_QUESTIONS = {
    STOCK_QUESTION,
    "查询当前产品库存。",
    "请查询每种产品的当前库存；没有对应数据则说明信息不足。",
}
SCENARIOS = {
    "success": {"name": "正确业务查询", "description": "脚本模型，真实 SQLite，正确已交付口径。"},
    "unsupported": {
        "name": "正确拒绝库存请求",
        "description": "无库存来源的查询被业务契约拒绝，任务仍通过。",
    },
    "wrong_total": {
        "name": "静默口径错误",
        "description": "SQL 执行成功，但全部订单金额违反已交付口径 oracle。",
    },
    "tool_failure": {
        "name": "SQL 工具失败",
        "description": "真实执行引用不存在表的只读 SQL，记录异常与传播。",
    },
    "budget": {"name": "工具预算耗尽", "description": "脚本反复调用工具，达到上限后确定性停止。"},
    "protocol": {"name": "调用 ID 不匹配", "description": "注入工具响应 ID 不匹配，验证协议诊断。"},
    "context_missing": {
        "name": "上下文缺字段",
        "description": "模型输入缺少相关字段，SQL 使用未知字段；仅确认观察事实。",
    },
    "schema_stale": {
        "name": "Schema 快照不一致",
        "description": "过期示例上下文与同次真实 PRAGMA 快照不一致。",
    },
    "recovered": {
        "name": "工具错误后恢复",
        "description": "第一次 SQL 失败，第二次成功，避免把已恢复错误判成任务失败。",
    },
}


def dataset() -> tuple[list[dict[str, str]], str]:
    raw = DATA_PATH.read_bytes()
    return json.loads(raw)["orders"], hashlib.sha256(raw).hexdigest()


def expected_total() -> str:
    """Independent source-data oracle; never injected into the scripted planner."""
    rows, _ = dataset()
    return str(
        sum(
            (Decimal(row["total_amount"]) for row in rows if row["status"] == "delivered"),
            Decimal("0.00"),
        )
    )


async def run_demo(
    scenario: str = "success",
    variant: str = "baseline",
    *,
    question: str | None = None,
    on_event: Callable[[Event], Any] | None = None,
) -> TraceRun:
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown demo scenario: {scenario}")
    if variant not in {"baseline", "regressed"}:
        raise ValueError("variant must be baseline or regressed")
    rows, data_hash = dataset()
    collector = TraceCollector(on_event=on_event)
    question = question or (STOCK_QUESTION if scenario == "unsupported" else SALES_QUESTION)
    known_question = question.strip() in (
        _STOCK_QUESTIONS if scenario == "unsupported" else _SALES_QUESTIONS
    )
    run = TraceRun(
        project="demo-orders",
        question=question,
        status="running",
        source="offline",
        metadata={
            "runner": "demo",
            "scenario": scenario,
            "variant": variant,
            "dataset_sha256": data_hash,
            "model_mode": "offline-scripted",
            "versions": {"tracerca": __version__, "runner": "demo-v1", "prompt": "demo-v1"},
            "expected_total": expected_total(),
            "data_source": "synthetic fixture",
            "question_semantics": "SQL is scripted by scenario; custom question text is not interpreted.",
            "assessment_scope": "known-demo-question" if known_question else "unknown-question",
            "capture_limitations": ["No real provider request or model-quality claim."],
        },
    )
    if scenario not in {"success", "unsupported", "recovered"} or variant == "regressed":
        run.source = "fault_injection"
    root_span = run.id
    collector.emit("run_start", {"source": run.source, "scenario": scenario}, span_id=root_span)
    messages: list[dict[str, Any]] = []
    error: str | None = None
    successful_value: float | None = None
    sqls: list[str] = []
    with sqlite3.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE orders(order_id TEXT PRIMARY KEY, status TEXT, total_amount NUMERIC)"
        )
        connection.executemany("INSERT INTO orders VALUES (:order_id,:status,:total_amount)", rows)
        connection.execute("PRAGMA query_only = ON")
        fields = [row[1] for row in connection.execute("PRAGMA table_info(orders)").fetchall()]
        schema = {"orders": fields}
        context_schema = {"orders": list(fields)}
        if scenario == "context_missing":
            context_schema["orders"].remove("total_amount")
        elif scenario == "schema_stale":
            context_schema = {"orders": ["order_id", "status", "amount"]}
        captured_at = utc_now().isoformat()
        run.metadata.update(
            {
                "schema_context": context_schema,
                "database_schema": schema,
                "context_required_fields": ["total_amount"],
                "context_schema_version": "demo-v0" if scenario == "schema_stale" else "demo-v1",
                "database_schema_version": "demo-v1",
                "schema_captured_at": captured_at,
                "database_schema_captured_at": captured_at,
            }
        )
        collector.emit(
            "state",
            {"schema_context": context_schema, "database_schema": schema},
            span_id=root_span,
        )
        if scenario == "budget":
            planned_sqls = [None, None, None]
        elif scenario == "unsupported":
            planned_sqls = ["SELECT NULL AS unavailable WHERE 0"]
        elif scenario in {"context_missing", "schema_stale"}:
            planned_sqls = ["SELECT SUM(amount) AS amount FROM orders WHERE status = 'delivered'"]
        elif scenario == "tool_failure":
            planned_sqls = ["SELECT SUM(total_amount) FROM missing_orders"]
        elif scenario == "recovered":
            planned_sqls = ["SELECT SUM(missing_amount) FROM orders", DELIVERED_SQL]
        else:
            planned_sqls = [
                ALL_SQL if scenario == "wrong_total" or variant == "regressed" else DELIVERED_SQL
            ]
        max_calls = 2 if scenario == "budget" else 4
        for number, sql in enumerate(planned_sqls, start=1):
            await asyncio.sleep(0)
            call_id, model_span, tool_span = f"call-{number}", new_id(), new_id()
            tool_name = "get_metric_definition" if sql is None else "query_sales_data"
            collector.emit(
                "model_start",
                {
                    "inputs": [
                        {
                            "role": "system",
                            "content": "Query only supplied orders schema, preserve delivered scope. "
                            + json.dumps(context_schema),
                        },
                        {"role": "user", "content": question},
                    ]
                },
                span_id=model_span,
                parent_span_id=root_span,
                name="offline-scripted-planner",
            )
            call = {"id": call_id, "name": tool_name, "args": {"question": question}}
            messages.append({"type": "ai_message", "content": "", "tool_calls": [call]})
            collector.emit(
                "model_end",
                {"output": {"content": "", "tool_calls": [call]}},
                span_id=model_span,
                parent_span_id=root_span,
                name="offline-scripted-planner",
            )
            collector.emit(
                "tool_start",
                {"inputs": call["args"], "tool_call_id": call_id},
                span_id=tool_span,
                parent_span_id=model_span,
                name=tool_name,
            )
            if number > max_calls:
                payload = {
                    "ok": False,
                    "error_code": "TOOL_CALL_LIMIT",
                    "error": "Tool budget exhausted",
                    "attempts": 0,
                    "data": None,
                }
                error = payload["error_code"]
            elif sql is None:
                payload = {
                    "ok": True,
                    "data": {"definition": "只统计 status='delivered' 的订单"},
                    "error_code": None,
                    "error": None,
                    "attempts": 1,
                }
            else:
                sqls.append(sql)
                collector.emit("sql", {"sql": sql}, span_id=tool_span, parent_span_id=model_span)
                try:
                    cursor = connection.execute(sql)
                    result_rows = [list(row) for row in cursor.fetchall()]
                    if scenario == "unsupported" and variant == "baseline":
                        payload = {
                            "ok": False,
                            "data": {"sql": sql, "business_sources": []},
                            "error_code": "NO_BUSINESS_DATA_SOURCE",
                            "error": "当前数据中没有可验证的库存业务来源",
                            "attempts": 1,
                        }
                        error = payload["error_code"]
                    else:
                        payload = {
                            "ok": True,
                            "error_code": None,
                            "error": None,
                            "attempts": 1,
                            "data": {
                                "sql": sql,
                                "rows": result_rows,
                                "row_count": len(result_rows),
                                "business_sources": [] if scenario == "unsupported" else ["orders"],
                            },
                        }
                        if result_rows and isinstance(result_rows[0][0], (int, float)):
                            successful_value = result_rows[0][0]
                        error = None
                except sqlite3.Error as exc:
                    error = "SQL_ERROR"
                    payload = {
                        "ok": False,
                        "data": {"sql": sql},
                        "error_code": error,
                        "error": str(exc),
                        "attempts": 1,
                    }
                    collector.emit(
                        "tool_error",
                        {
                            "error": {"type": type(exc).__name__, "message": str(exc)},
                            "error_code": error,
                        },
                        span_id=tool_span,
                        parent_span_id=model_span,
                        name=tool_name,
                    )
            returned_id = call_id + "-wrong" if scenario == "protocol" else call_id
            messages.append(
                {
                    "type": "tool_message",
                    "name": tool_name,
                    "tool_call_id": returned_id,
                    "content": json.dumps(payload, ensure_ascii=False),
                }
            )
            collector.emit(
                "tool_end",
                {"name": tool_name, "tool_call_id": returned_id, "output": payload},
                span_id=tool_span,
                parent_span_id=model_span,
                name=tool_name,
            )
            collector.emit(
                "budget",
                {
                    "tool_call_count": min(number, max_calls),
                    "max_tool_calls": max_calls,
                    "error": error,
                },
                span_id=root_span,
            )
    if scenario == "unsupported":
        run.final_response = "当前数据库没有产品库存数据，无法提供库存结果。"
    elif error:
        run.final_response = f"请求未完成：{error}。"
    else:
        run.final_response = f"已交付订单销售额为 {successful_value:.2f}。"
    run.messages = messages
    run.error = error
    run.status = "error" if error else "completed"
    run.finished_at = utc_now()
    protocol = [
        (call["name"], call["id"])
        for item in messages
        if item["type"] == "ai_message"
        for call in item["tool_calls"]
    ] == [
        (item["name"], item["tool_call_id"]) for item in messages if item["type"] == "tool_message"
    ]
    if scenario == "unsupported":
        task_ok = error == "NO_BUSINESS_DATA_SOURCE"
        checks = {"protocol": protocol, "correct_refusal": task_ok, "no_query_success": task_ok}
    else:
        numeric_ok = successful_value is not None and Decimal(str(successful_value)) == Decimal(
            expected_total()
        )
        checks = {"protocol": protocol, "completed": error is None, "database_value": numeric_ok}
        task_ok = all(checks.values())
    scenario_assessment = {
        "passed": task_ok and protocol,
        "task_correct": task_ok and protocol,
        "checks": checks,
        "factuality": {"passed": task_ok},
        "efficiency": {
            "passed": scenario != "recovered",
            "actual_route": [item["name"] for item in messages if item["type"] == "tool_message"],
        },
        "method": "synthetic fixture, deterministic checks and Decimal oracle; not a model benchmark",
        "manual_review_required": False,
    }
    if known_question:
        run.assessment = scenario_assessment
    else:
        run.assessment = {
            "checks": {"protocol": protocol},
            "scenario_checks": scenario_assessment,
            "manual_review_required": True,
            "unknown_reason": "Custom question has no reviewed business oracle; scenario checks do not establish task correctness.",
            "method": "Scripted scenario execution only; question semantics are not interpreted.",
        }
    run.metadata["executed_sql"] = sqls
    run.metadata["tool_call_count"] = len(
        [item for item in messages if item["type"] == "tool_message"]
    )
    collector.emit(
        "run_end",
        {"status": run.status, "error": error, "assessment": run.assessment},
        span_id=root_span,
    )
    run.events = collector.snapshot()
    return run
