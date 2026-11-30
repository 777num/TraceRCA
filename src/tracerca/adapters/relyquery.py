"""RelyQuery sidecar: historical imports and opt-in real execution capture.

The upstream repository stays untouched. Only the capture command imports it;
ordinary TraceRCA startup has no LangChain or RelyQuery import side effects.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from threading import RLock
from typing import Any

from tracerca import __version__
from tracerca.capture import TraceCollector, sanitize, sanitize_with_report
from tracerca.models import Event, TraceRun, utc_now

_IMPORT_LOCK = RLock()
_LOADED_SOURCE_VERSIONS: dict[str, dict[str, str | None]] = {}
RELYQUERY_SCENARIOS = {"success", "failure", "unsupported", "wrong_total", "budget"}


def _decode(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except ValueError:
            return content
    return content


def import_relyquery(record: dict[str, Any]) -> TraceRun:
    """Import the old run_experiment JSON without inventing missing telemetry.

    Accepted old records are only labelled historical; a user-supplied source
    field cannot upgrade them to independently captured live runs.
    """
    if not isinstance(record, dict):
        raise ValueError("RelyQuery record must be a JSON object")
    if not record.get("question"):
        raise ValueError("RelyQuery record requires question")
    if not any(key in record for key in ("messages", "events", "final_response")):
        raise ValueError("Record has no messages, events or response to import")
    safe, truncations = sanitize_with_report(record)
    messages = safe.get("messages") or []
    if not isinstance(messages, list) or any(not isinstance(item, dict) for item in messages):
        raise ValueError("messages must be a list of objects")
    collector = TraceCollector()
    old_events = safe.get("events") or []
    if not isinstance(old_events, list):
        raise ValueError("events must be a list")
    # Some historical exports omit usage.events; the conversation still carries
    # useful protocol evidence. Such reconstructed events have no original times.
    source_events = old_events or messages
    for item in source_events:
        if not isinstance(item, dict):
            continue
        kind = item.get("type") or item.get("kind") or item.get("event")
        if kind == "ai_message":
            collector.emit("model_end", {"output": item, "historical_timestamp_unknown": True})
        elif kind == "tool_message":
            collector.emit(
                "tool_end",
                {
                    "name": item.get("name"),
                    "tool_call_id": item.get("tool_call_id"),
                    "output": _decode(item.get("content")),
                    "historical_timestamp_unknown": True,
                },
                name=str(item.get("name") or ""),
            )
        elif kind == "sql_node_update":
            collector.emit("sql", {"sql": item.get("sql"), "historical_timestamp_unknown": True})
        else:
            collector.emit("historical", {"record": item, "historical_timestamp_unknown": True})
    status = safe.get("status", "error" if safe.get("error") else "completed")
    if not isinstance(status, str) or status not in {"running", "completed", "error", "cancelled"}:
        status = "error" if safe.get("error") else "completed"
    metadata = {
        "runner": "historical-import",
        "model_mode": "unknown-historical",
        "provider": safe.get("provider"),
        "planner_model": safe.get("planner_model"),
        "sql_model": safe.get("sql_model"),
        "imported_at": utc_now().isoformat(),
        "historical_started_at_unknown": True,
        "missing_capture_fields": [
            "original_event_timestamps",
            "model_inputs",
            "parent_spans",
            "schema_snapshot",
            "dataset_sha256",
            "code_version",
        ],
        "versions": {"tracerca": __version__, "adapter": "relyquery-import-v1"},
        "original_record": safe,
        "capture_truncations": truncations,
    }
    for key in ("input_tokens", "output_tokens", "model_calls", "elapsed_seconds"):
        if key in safe:
            metadata[key] = safe[key]
    assessment = safe.get("assessment") or {}
    if not isinstance(assessment, dict):
        raise ValueError("assessment must be an object")
    return TraceRun(
        project="relyquery",
        question=str(safe["question"]),
        source="historical",
        status=status,
        error=str(safe["error"]) if safe.get("error") else None,
        final_response=str(safe.get("final_response") or ""),
        metadata=metadata,
        messages=messages,
        events=collector.snapshot(),
        assessment=assessment,
        finished_at=utc_now() if status != "running" else None,
    )


def _prepare_import(repo_path: str) -> Path:
    root = Path(repo_path).expanduser().resolve()
    package = root / "src" / "data_agent"
    if not (package / "main_graph" / "graph.py").is_file():
        raise ValueError(
            "Configured RelyQuery path must contain src/data_agent/main_graph/graph.py"
        )
    with _IMPORT_LOCK:
        existing = sys.modules.get("data_agent")
        origin = getattr(existing, "__file__", None)
        if origin and not Path(origin).resolve().is_relative_to(package):
            raise RuntimeError(
                "A different data_agent package is already loaded; restart with the intended repository"
            )
        key = str(root)
        current_fingerprint = _source_fingerprint(root)
        loaded = _LOADED_SOURCE_VERSIONS.get(key)
        if loaded is not None and loaded["source_sha256"] != current_fingerprint:
            raise RuntimeError(
                "RelyQuery source changed after Python modules were loaded; restart the "
                "TraceRCA process before capturing the new version"
            )
        if loaded is None:
            if existing is not None:
                raise RuntimeError(
                    "RelyQuery was imported before the adapter could bind its source version; "
                    "restart the process for verifiable capture"
                )
            loaded = {
                "source_sha256": current_fingerprint,
                "planner_prompt_sha256": _file_hash(root / "src/data_agent/main_graph/prompts.py"),
                "sql_prompt_sha256": _file_hash(root / "src/data_agent/sql_graph/prompts.py"),
                "tools_sha256": _file_hash(root / "src/data_agent/main_graph/tools.py"),
            }
            if _source_fingerprint(root) != current_fingerprint:
                raise RuntimeError(
                    "RelyQuery source changed during import setup; restart and retry"
                )
            _LOADED_SOURCE_VERSIONS[key] = loaded
        source = str(root / "src")
        if source not in sys.path:
            sys.path.insert(0, source)
        importlib.invalidate_caches()
    return root


def _file_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _git_revision(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-c", f"safe.directory={root.as_posix()}", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _source_fingerprint(root: Path) -> str:
    """Hash actual source bytes, including uncommitted changes, never credentials."""
    digest = hashlib.sha256()
    source = root / "src" / "data_agent"
    for path in sorted(source.rglob("*.py")):
        digest.update(path.relative_to(source).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _serialize_messages(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    result = []
    for item in state.get("messages", []) if state else []:
        kind = getattr(item, "type", "")
        if kind == "ai":
            result.append(
                {
                    "type": "ai_message",
                    "content": item.content,
                    "tool_calls": getattr(item, "tool_calls", []),
                }
            )
        elif kind == "tool":
            result.append(
                {
                    "type": "tool_message",
                    "name": item.name,
                    "tool_call_id": item.tool_call_id,
                    "content": item.content,
                }
            )
        elif kind in {"human", "system"}:
            result.append({"type": kind + "_message", "content": item.content})
    return result


def _message_texts(value: Any, path: str = ""):
    """Yield actual serialized message content and its path within callback inputs."""
    if isinstance(value, list):
        for index, item in enumerate(value):
            yield from _message_texts(item, f"{path}/{index}")
    elif isinstance(value, dict):
        if isinstance(value.get("content"), str):
            yield f"{path}/content", value["content"]
        for key, item in value.items():
            if key != "content" and isinstance(item, (dict, list)):
                escaped = str(key).replace("~", "~0").replace("/", "~1")
                yield from _message_texts(item, f"{path}/{escaped}")


def _attach_rendered_schema(run: TraceRun) -> None:
    """Confirm DB schema appears in observed SQL-model inputs, never assume it."""
    database_schema = run.metadata.get("database_schema")
    if not isinstance(database_schema, str) or not database_schema:
        return
    for index, event in enumerate(run.events):
        if event.kind != "model_start" and not (
            event.kind == "node_start" and event.name == "_sql_output"
        ):
            continue
        for relative_path, content in _message_texts(event.data.get("inputs")):
            position = content.find(database_schema)
            if position < 0:
                continue
            # Take the fragment from the observed message. The database snapshot
            # only locates the fragment; it is not substituted for model input.
            rendered = content[position : position + len(database_schema)]
            run.metadata.update(
                {
                    "schema_context": rendered,
                    "context_schema_version": hashlib.sha256(rendered.encode()).hexdigest(),
                    "context_schema_origin": "captured_model_input"
                    if event.kind == "model_start"
                    else "captured_structured_output_input",
                    "schema_context_evidence": f"/events/{index}/data/inputs{relative_path}",
                }
            )
            return
    run.metadata["context_schema_origin"] = "db_introspection_not_rendered"
    run.metadata.setdefault("capture_limitations", []).append(
        "DB introspection was captured, but an exact schema fragment could not be verified "
        "in model inputs; metadata does not claim the rendered context matches the database."
    )


def _model_identity(model: Any) -> dict[str, str]:
    name = getattr(model, "model_name", None) or getattr(model, "model", None)
    if not isinstance(name, str) or not name:
        name = str(getattr(model, "_llm_type", type(model).__name__))
    return {"name": name, "implementation": f"{type(model).__module__}.{type(model).__name__}"}


async def capture_relyquery(
    repo_path: str,
    *,
    question: str | None = None,
    scenario: str = "success",
    variant: str = "baseline",
    live: bool = False,
    provider: str = "deepseek",
    on_event: Callable[[Event], Any] | None = None,
) -> TraceRun:
    """Run the actual original Agent; the default replaces only its models.

    live=True is a spending boundary and must be gated by the caller. This module
    never reads provider configuration unless that explicit argument is true.
    """
    if scenario not in RELYQUERY_SCENARIOS:
        raise ValueError(f"Unsupported RelyQuery scenario: {scenario}")
    if variant not in {"baseline", "regressed"}:
        raise ValueError("variant must be baseline or regressed")
    if provider not in {"deepseek", "openai", "azure_openai"}:
        raise ValueError("Unsupported model provider")
    if live and (variant != "baseline" or scenario in {"wrong_total", "budget"}):
        raise ValueError("Fault-injection variants are available only in offline mode")
    root = _prepare_import(repo_path)
    try:
        from data_agent.app import FAILURE_QUESTION, QUESTION
        from data_agent.evaluation.evaluator import CASES, evaluate, expected_values
        from data_agent.main_graph import MainAgentGraph
        from data_agent.runtime.database import ORDERS_DATA_PATH, sales_database
        from data_agent.runtime.mock_models import create_demo_models
        from data_agent.runtime.models import ExperimentUsage, LiveSettings
        from langsmith import tracing_context
    except ImportError as exc:
        raise RuntimeError(
            "RelyQuery integration dependencies are missing; use its locked environment or install the integration requirements"
        ) from exc
    loaded_versions = dict(_LOADED_SOURCE_VERSIONS[str(root)])
    if _source_fingerprint(root) != loaded_versions["source_sha256"]:
        raise RuntimeError("RelyQuery source changed while importing modules; restart and retry")
    unsupported = scenario in {"unsupported", "failure"}
    question = question or (FAILURE_QUESTION if unsupported else QUESTION)
    # A scenario selects a model script, not a business oracle for arbitrary text.
    # Only explicitly known evaluation questions have source-data expectations.
    known_questions = {case_question: kind for _, case_question, kind in CASES}
    known_questions.update({QUESTION: "delivered_sales", FAILURE_QUESTION: "unsupported"})
    assessment_kind = known_questions.get(question)
    settings = LiveSettings.from_env(provider) if live else None
    secrets = (settings.key, settings.endpoint) if settings else ()
    collector = TraceCollector(on_event=on_event, secrets=secrets)
    started = time.monotonic()
    run = TraceRun(
        project="relyquery",
        question=sanitize(question, secrets),
        status="running",
        source="live"
        if live
        else (
            "fault_injection"
            if variant == "regressed" or scenario in {"wrong_total", "budget"}
            else "offline"
        ),
        metadata={
            "runner": "relyquery",
            "scenario": scenario,
            "variant": variant,
            "model_mode": "live" if live else "offline-scripted",
            "provider": provider if live else "offline",
            "dataset_sha256": _file_hash(ORDERS_DATA_PATH),
            "versions": {
                "tracerca": __version__,
                "adapter": "relyquery-capture-v1",
                "relyquery_commit": _git_revision(root),
                **loaded_versions,
            },
            "capture_limitations": [
                "The schema hook captures DB introspection; model_start/node_start inputs are authoritative for exact rendered context.",
                "Offline SQL structured outputs are Runnable chain events, not provider model generations.",
                "Observed facts and deterministic task checks do not prove a unique root cause.",
            ],
        },
    )
    run.metadata["assessment_scope"] = assessment_kind or "unknown-question"
    if assessment_kind in {"delivered_sales", "all_sales", "count"}:
        expected = str(expected_values()[assessment_kind])
        run.metadata["oracle_kind"] = assessment_kind
        run.metadata["expected_value"] = expected
        run.metadata["expected_count" if assessment_kind == "count" else "expected_total"] = (
            expected
        )
    usage = ExperimentUsage(12, 180)
    collector.emit("run_start", {"source": run.source, "runner": "relyquery"}, span_id=run.id)
    state: dict[str, Any] | None = None
    try:
        # Avoid unrequested third-party tracing even when a developer's shell has
        # LangSmith credentials configured. This is scoped context, not env edits.
        with tracing_context(enabled=False) if tracing_context else nullcontext():
            async with asyncio.timeout(180):
                planner, sql_model = (
                    settings.create_models()
                    if settings
                    else create_demo_models(question, "failure" if unsupported else "success")
                )
                run.metadata["models"] = {
                    "planner": _model_identity(planner),
                    "sql": _model_identity(sql_model),
                }
                run.metadata["planner_model"] = run.metadata["models"]["planner"]["name"]
                run.metadata["sql_model"] = run.metadata["models"]["sql"]["name"]
                if (
                    not live
                    and (variant == "regressed" or scenario == "wrong_total")
                    and not unsupported
                ):
                    sql_model.sql = (
                        "SELECT ROUND(SUM(total_amount),2) AS delivered_sales FROM orders"
                    )
                with sales_database() as db:
                    schema = db.get_table_info(["orders"])
                    captured_at = utc_now().isoformat()
                    run.metadata.update(
                        {
                            "database_schema": schema,
                            "context_required_fields": ["total_amount", "status"],
                            "database_schema_version": hashlib.sha256(schema.encode()).hexdigest(),
                            "context_schema_origin": "db_introspection_not_rendered",
                            "schema_captured_at": captured_at,
                            "database_schema_captured_at": captured_at,
                            "budgets": {
                                "tool_calls": 1 if scenario == "budget" else 4,
                                "main_steps": 12,
                                "sql_steps": 16,
                                "model_calls": 12,
                            },
                        }
                    )
                    collector.emit(
                        "state",
                        {"database_schema": schema, "context_schema_origin": "db_introspection"},
                        span_id=run.id,
                    )
                    agent = MainAgentGraph(
                        planner, sql_model, db, max_tool_calls=1 if scenario == "budget" else 4
                    )
                    state = await agent.run(question, callbacks=[collector, usage])
        run.messages = sanitize(_serialize_messages(state), secrets)
        run.final_response = sanitize(state.get("final_response", ""), secrets)
        run.error = str(state["error"]) if state.get("error") else None
        run.status = "error" if run.error else "completed"
        record = {
            "messages": run.messages,
            "status": run.status,
            "error": run.error,
            "final_response": run.final_response,
        }
        if assessment_kind is not None:
            run.assessment = evaluate(record, assessment_kind)
        else:
            from tracerca.diagnosis import protocol_check

            valid_protocol, _ = protocol_check(run)
            run.assessment = {
                "checks": {"protocol": valid_protocol},
                "manual_review_required": True,
                "method": "Protocol checks only; no reviewed business oracle exists for this question.",
                "unknown_reason": "Unknown question requires a reviewed case with explicit expectations.",
            }
    except TimeoutError:
        run.status, run.error, run.final_response = "error", "REQUEST_TIMEOUT", "请求超时。"
    except asyncio.CancelledError:
        collector.emit(
            "run_end", {"status": "cancelled", "error": "REQUEST_CANCELLED"}, span_id=run.id
        )
        raise
    except Exception as exc:  # noqa: BLE001 - persist a safe boundary error, not client reprs
        run.status, run.error = "error", type(exc).__name__
        run.final_response = "RelyQuery 执行未完成，请检查配置或依赖。"
        collector.emit(
            "run_error",
            {"type": type(exc).__name__, "message": sanitize(str(exc), secrets)},
            span_id=run.id,
        )
    run.finished_at = utc_now()
    run.metadata.update(
        {
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "model_calls": usage.calls,
            "completed_calls": usage.completed,
            "input_tokens": usage.input_tokens if usage.usage_records else None,
            "output_tokens": usage.output_tokens if usage.usage_records else None,
            "dropped_events": collector.dropped_events,
            "sink_errors": collector.sink_errors,
        }
    )
    collector.emit(
        "run_end",
        {"status": run.status, "error": run.error, "assessment": run.assessment},
        span_id=run.id,
    )
    run.events = collector.snapshot()
    _attach_rendered_schema(run)
    return run
