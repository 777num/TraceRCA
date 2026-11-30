"""Approved runners only: no shell commands, arbitrary module imports or SQL.

The configured integration path belongs to server settings, never a case or an
HTTP request. Replay means re-executing this function, not re-scoring old output.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tracerca.models import Event, TraceRun

_CONFIG_KEYS = {"runner", "scenario", "variant", "mode", "provider"}


def validate_config(config: dict[str, Any]) -> dict[str, str]:
    if not isinstance(config, dict):
        raise ValueError("runner_config must be an object")
    unknown = set(config) - _CONFIG_KEYS
    if unknown:
        raise ValueError("Unsupported runner configuration fields: " + ", ".join(sorted(unknown)))
    if any(not isinstance(value, str) for value in config.values()):
        raise ValueError("Runner configuration values must be strings")
    runner = config.get("runner", "demo")
    if runner not in {"demo", "relyquery"}:
        raise ValueError("Only demo and relyquery runners are supported")
    if config.get("variant", "baseline") not in {"baseline", "regressed"}:
        raise ValueError("variant must be baseline or regressed")
    if config.get("mode", "offline") not in {"offline", "live"}:
        raise ValueError("mode must be offline or live")
    if config.get("provider", "deepseek") not in {"deepseek", "openai", "azure_openai"}:
        raise ValueError("Unsupported model provider")
    if runner == "demo":
        from tracerca.demo import SCENARIOS

        if config.get("scenario", "success") not in SCENARIOS:
            raise ValueError("Unknown demo scenario")
        if config.get("mode", "offline") == "live":
            raise ValueError("The demo runner is always offline")
    else:
        from tracerca.adapters.relyquery import RELYQUERY_SCENARIOS

        if config.get("scenario", "success") not in RELYQUERY_SCENARIOS:
            raise ValueError("Unknown RelyQuery scenario")
    return {
        "runner": runner,
        "scenario": config.get("scenario", "success"),
        "variant": config.get("variant", "baseline"),
        "mode": config.get("mode", "offline"),
        "provider": config.get("provider", "deepseek"),
    }


async def execute(
    config: dict[str, Any],
    *,
    question: str | None = None,
    variant: str = "baseline",
    relyquery_path: str | None = None,
    allow_live: bool = False,
    on_event: Callable[[Event], Any] | None = None,
) -> TraceRun:
    validated = validate_config(config)
    if variant not in {"baseline", "regressed"}:
        raise ValueError("variant must be baseline or regressed")
    # Evaluation supplies its candidate variant explicitly. A saved case cannot
    # override it and silently make a candidate execute baseline behavior.
    if validated["mode"] == "live" and not allow_live:
        raise PermissionError("Live model calls require explicit server/CLI opt-in")
    if validated["runner"] == "demo":
        from tracerca.demo import run_demo

        return await run_demo(validated["scenario"], variant, question=question, on_event=on_event)
    if not relyquery_path:
        raise ValueError("Set TRACERCA_RELYQUERY_PATH before using the RelyQuery runner")
    from tracerca.adapters.relyquery import capture_relyquery

    return await capture_relyquery(
        relyquery_path,
        question=question,
        scenario=validated["scenario"],
        variant=variant,
        live=validated["mode"] == "live",
        provider=validated["provider"],
        on_event=on_event,
    )
