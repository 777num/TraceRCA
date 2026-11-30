"""Thread-safe callback telemetry, independent of storage and the HTTP server.

LangChain is optional: JSON import, the standalone demo and all rule diagnostics
work without it. The original run ID is a span ID; TraceRCA owns the outer run ID.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from threading import RLock
from typing import Any
from uuid import UUID

from tracerca.models import Event

try:
    from langchain_core.callbacks import BaseCallbackHandler
except ImportError:  # pragma: no cover - exercised in minimal Docker installations

    class BaseCallbackHandler:
        """No-op base when the optional LangChain integration is not installed."""


logger = logging.getLogger(__name__)
_SECRET_KEY = re.compile(
    r"^(?:api[_-]?key|authorization|password|passwd|secret|client_secret|"
    r"access[_-]?token|refresh[_-]?token|cookie|set-cookie|credential|credentials)$",
    re.I,
)
_SECRET_STRING = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}|\bBearer\s+[^\s\"'<>]+", re.I)
_INLINE_SECRET = re.compile(
    r"((?:api[_-]?key|password|authorization|access_token|refresh_token)"
    r"[\"']?\s*[:=]\s*[\"']?)([^\s\"',}&]+)",
    re.I,
)


_MODEL_PARAMETER_KEYS = {
    "model",
    "model_name",
    "tools",
    "functions",
    "function_call",
    "tool_choice",
    "response_format",
    "temperature",
    "stop",
    "max_tokens",
    "max_completion_tokens",
    "top_p",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "parallel_tool_calls",
    "reasoning_effort",
}


def sanitize(
    value: Any,
    secrets: tuple[str, ...] = (),
    *,
    _depth: int = 0,
    report: list[dict[str, Any]] | None = None,
    path: str = "",
) -> Any:
    """Return bounded JSON-safe telemetry, redacting known credential fields.

    This is defense in depth, not a general PII classifier. Callers must only
    collect data they are allowed to store. Explicit provider keys are redacted
    even when the provider accidentally echoes them in an exception.
    """

    def omitted(kind: str, original: int | None, retained: int | None) -> None:
        if report is not None:
            report.append(
                {"kind": kind, "path": path, "original_count": original, "retained_count": retained}
            )

    def child_path(key: Any) -> str:
        return path + "/" + str(key).replace("~", "~0").replace("/", "~1")

    if _depth > 16:
        omitted(
            "depth_limit",
            len(value) if isinstance(value, (str, list, tuple, set, Mapping)) else None,
            0,
        )
        return "[DEPTH LIMIT]"
    if isinstance(value, str):
        result = value
        for secret in secrets:
            if secret:
                result = result.replace(secret, "[REDACTED]")
        result = _SECRET_STRING.sub("[REDACTED]", result)
        result = _INLINE_SECRET.sub(r"\1[REDACTED]", result)
        if len(result) > 100_000:
            omitted("string_chars", len(result), 100_000)
            return result[:100_000] + "…[TRUNCATED]"
        return result
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID, Enum)):
        return str(value)
    if isinstance(value, BaseException):
        return {
            "type": type(value).__name__,
            "message": sanitize(
                str(value), secrets, _depth=_depth + 1, report=report, path=child_path("message")
            ),
        }
    if isinstance(value, Mapping):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 2000:
                result["_truncated"] = True
                omitted("mapping_items", len(value), 2000)
                break
            safe_key = str(key)
            result[safe_key] = (
                "[REDACTED]"
                if _SECRET_KEY.search(safe_key)
                else sanitize(
                    item, secrets, _depth=_depth + 1, report=report, path=child_path(safe_key)
                )
            )
        return result
    if isinstance(value, (list, tuple, set)):
        if len(value) > 2000:
            omitted("list_items", len(value), 2000)
        return [
            sanitize(item, secrets, _depth=_depth + 1, report=report, path=child_path(index))
            for index, item in enumerate(list(value)[:2000])
        ]
    if hasattr(value, "model_dump"):
        try:
            return sanitize(
                value.model_dump(mode="json"), secrets, _depth=_depth + 1, report=report, path=path
            )
        except (TypeError, ValueError):
            pass
    # Avoid arbitrary repr(), which can disclose client configs and credentials.
    omitted("unsupported_type", None, 0)
    return {"_type": type(value).__name__}


def sanitize_with_report(
    value: Any,
    secrets: tuple[str, ...] = (),
) -> tuple[Any, list[dict[str, Any]]]:
    """Return redacted data and explicit omissions, with pointers into the input.

    Counts describe retained source items/characters, excluding any marker text.
    Credential redaction is deliberate and does not count as collection loss.
    """
    report: list[dict[str, Any]] = []
    result = sanitize(value, secrets, report=report)
    return result, report


def _tool_data(output: Any) -> dict[str, Any]:
    name, call_id = getattr(output, "name", None), getattr(output, "tool_call_id", None)
    content = getattr(output, "content", output)
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (TypeError, ValueError):
            pass
    return {"name": name, "tool_call_id": call_id, "output": content}


class TraceCollector(BaseCallbackHandler):
    """Collect node/model/tool spans, with paired monotonic durations.

    Sink failures are isolated from the observed Agent. Events remain available
    in memory; sink_errors/dropped_events disclose incomplete capture.
    """

    run_inline = True
    raise_error = False

    def __init__(
        self,
        *,
        on_event: Callable[[Event], Any] | None = None,
        secrets: tuple[str, ...] = (),
        max_events: int = 5000,
    ) -> None:
        if not 1 <= max_events <= 10_000:
            raise ValueError("max_events must be between 1 and 10000")
        self.on_event = on_event
        self.secrets = secrets
        self.max_events = max_events
        self.events: list[Event] = []
        self.dropped_events = 0
        self.sink_errors = 0
        self._lock = RLock()
        self._starts: dict[str, float] = {}
        self._names: dict[str, str] = {}

    def emit(
        self,
        kind: str,
        data: dict[str, Any] | None = None,
        *,
        span_id: Any = None,
        parent_span_id: Any = None,
        name: str = "",
    ) -> Event | None:
        with self._lock:
            if len(self.events) >= self.max_events:
                self.dropped_events += 1
                return None
            cleaned, truncations = sanitize_with_report(data or {}, self.secrets)
            if truncations:
                cleaned["_capture_truncations"] = truncations
            event = Event(
                sequence=len(self.events) + 1,
                kind=kind,
                span_id=str(span_id) if span_id else None,
                parent_span_id=str(parent_span_id) if parent_span_id else None,
                name=sanitize(name, self.secrets),
                data=cleaned,
            )
            self.events.append(event)
            if self.on_event:
                try:
                    self.on_event(event.model_copy(deep=True))
                except Exception:  # noqa: BLE001 - instrumentation cannot break business execution
                    self.sink_errors += 1
                    logger.warning("Trace event sink failed; event retained in collector")
            return event

    def snapshot(self) -> list[Event]:
        with self._lock:
            return [event.model_copy(deep=True) for event in self.events]

    def _start(self, kind: str, inputs: Any, kwargs: dict[str, Any], name: str) -> None:
        run_id = kwargs.get("run_id")
        with self._lock:
            if run_id is not None:
                self._starts[str(run_id)] = time.monotonic()
                self._names[str(run_id)] = name
        data = {
            "inputs": inputs,
            "tags": kwargs.get("tags", []),
            "metadata": kwargs.get("metadata", {}),
        }
        if kind == "model_start":
            parameters = kwargs.get("invocation_params")
            if isinstance(parameters, Mapping):
                # LangChain may supply full client configuration here. Select
                # semantic model parameters before the general redaction step.
                data["invocation_params"] = {
                    key: value for key, value in parameters.items() if key in _MODEL_PARAMETER_KEYS
                }
                data["invocation_params_capture"] = {
                    "provided": True,
                    "policy": "semantic parameter whitelist; credentials excluded",
                    "omitted_fields": [
                        str(key) for key in parameters if key not in _MODEL_PARAMETER_KEYS
                    ],
                }
            else:
                data["invocation_params_capture"] = {
                    "provided": False,
                    "note": "Callback did not supply request parameters; messages alone are not the full provider payload.",
                }
        self.emit(
            kind,
            data,
            span_id=run_id,
            parent_span_id=kwargs.get("parent_run_id"),
            name=name,
        )

    def _end(self, kind: str, data: dict[str, Any], kwargs: dict[str, Any]) -> None:
        run_id = kwargs.get("run_id")
        with self._lock:
            started = self._starts.pop(str(run_id), None)
            name = self._names.pop(str(run_id), "")
        if started is not None:
            data["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        self.emit(kind, data, span_id=run_id, parent_span_id=kwargs.get("parent_run_id"), name=name)

    def on_chat_model_start(self, serialized: dict, messages: list, **kwargs: Any) -> None:
        serialized = serialized or {}
        name = serialized.get("name") or kwargs.get("name") or "chat_model"
        self._start("model_start", messages, kwargs, str(name))

    def on_llm_start(self, serialized: dict, prompts: list[str], **kwargs: Any) -> None:
        self._start("model_start", prompts, kwargs, str((serialized or {}).get("name", "llm")))

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        output: dict[str, Any] = {"generations": [], "usage": {}}
        for batch in getattr(response, "generations", []):
            for item in batch:
                message = getattr(item, "message", None)
                if message is not None:
                    output["generations"].append(
                        {
                            "content": getattr(message, "content", ""),
                            "tool_calls": getattr(message, "tool_calls", []),
                            "usage_metadata": getattr(message, "usage_metadata", None),
                            "response_metadata": getattr(message, "response_metadata", {}),
                        }
                    )
                else:
                    output["generations"].append({"text": getattr(item, "text", "")})
        output["usage"] = getattr(response, "llm_output", None) or {}
        self._end("model_end", output, kwargs)

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        self._end("model_error", {"error": error}, kwargs)

    def on_tool_start(self, serialized: dict, input_str: str, **kwargs: Any) -> None:
        self._start(
            "tool_start",
            kwargs.get("inputs") or input_str,
            kwargs,
            str((serialized or {}).get("name", "tool")),
        )

    def on_tool_end(self, output: Any, **kwargs: Any) -> None:
        self._end("tool_end", _tool_data(output), kwargs)

    def on_tool_error(self, error: BaseException, **kwargs: Any) -> None:
        self._end("tool_error", {"error": error}, kwargs)

    def on_chain_start(self, serialized: dict | None, inputs: Any, **kwargs: Any) -> None:
        name = kwargs.get("name") or (serialized or {}).get("name") or "node"
        self._start("node_start", inputs, kwargs, str(name))

    def on_chain_end(self, outputs: Any, **kwargs: Any) -> None:
        # Preserve state updates, including errors converted into ToolResult values.
        self._end("node_end", {"output": outputs}, kwargs)
        if isinstance(outputs, dict):
            if "generated_sql" in outputs:
                self.emit(
                    "sql",
                    {"sql": outputs["generated_sql"]},
                    span_id=kwargs.get("run_id"),
                    parent_span_id=kwargs.get("parent_run_id"),
                )
            if "tool_call_count" in outputs:
                self.emit(
                    "budget",
                    {"tool_call_count": outputs["tool_call_count"], "error": outputs.get("error")},
                    span_id=kwargs.get("run_id"),
                    parent_span_id=kwargs.get("parent_run_id"),
                )

    def on_chain_error(self, error: BaseException, **kwargs: Any) -> None:
        self._end("node_error", {"error": error}, kwargs)

    def on_retry(self, retry_state: Any, **kwargs: Any) -> None:
        self.emit(
            "retry",
            {"attempt": getattr(retry_state, "attempt_number", None)},
            span_id=kwargs.get("run_id"),
            parent_span_id=kwargs.get("parent_run_id"),
        )

    def on_custom_event(self, name: str, data: Any, **kwargs: Any) -> None:
        self.emit(
            "custom",
            {"value": data},
            name=name,
            span_id=kwargs.get("run_id"),
            parent_span_id=kwargs.get("parent_run_id"),
        )
