"""HTTP boundary. Business policies live in service.py, not route handlers."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError

from tracerca import __version__
from tracerca.models import Assertion, Model, TraceRun
from tracerca.service import Service, Settings
from tracerca.storage import ConflictError, NotFoundError, Store


class CaptureRequest(Model):
    runner: Literal["demo", "relyquery"] = "demo"
    scenario: str = Field(default="success", max_length=100)
    variant: Literal["baseline", "regressed"] = "baseline"
    question: str | None = Field(default=None, max_length=8000)


class DiagnoseRequest(Model):
    use_llm: bool = False


class ReplayRequest(Model):
    mode: Literal["recorded", "rerun"] = "recorded"
    variant: Literal["baseline", "regressed"] = "baseline"


class CaseRequest(Model):
    name: str = Field(min_length=1, max_length=200)
    assertions: list[Assertion] = Field(min_length=1, max_length=100)
    runner_config: dict | None = None


class ApprovalRequest(Model):
    reviewer: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=1)


class EvaluateRequest(Model):
    label: str = Field(min_length=1, max_length=200)
    case_ids: list[str] = Field(min_length=1, max_length=100)
    variant: Literal["baseline", "regressed"] = "baseline"


def create_app(settings: Settings | None = None, *, store: Store | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        database = store or Store(settings.db_path)
        application.state.service = Service(database, settings)
        application.state.semaphore = asyncio.Semaphore(settings.max_concurrent_runs)
        yield
        if store is None:
            database.close()

    application = FastAPI(
        title="TraceRCA",
        version=__version__,
        lifespan=lifespan,
        description="可核验证据诊断、审核用例与回归门禁。默认离线。",
    )

    def service(request: Request) -> Service:
        return request.app.state.service

    @application.middleware("http")
    async def size_limit(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"}:
            if len(await request.body()) > 8 * 1024 * 1024:
                return JSONResponse(status_code=413, content={"detail": "Body exceeds 8 MiB"})
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            # Local code is edited in place; stale JS can silently drop new form fields.
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(NotFoundError)
    async def missing(_request, exc):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @application.exception_handler(ConflictError)
    async def conflict(_request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @application.exception_handler(ValueError)
    async def invalid(_request, exc):
        from tracerca.capture import sanitize

        return JSONResponse(status_code=400, content={"detail": sanitize(str(exc))})

    @application.exception_handler(RuntimeError)
    async def unavailable(_request, exc):
        from tracerca.capture import sanitize

        return JSONResponse(status_code=503, content={"detail": sanitize(str(exc))})

    @application.exception_handler(RequestValidationError)
    async def validation(_request, exc):
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {key: item[key] for key in ("loc", "msg", "type")} for item in exc.errors()
                ]
            },
        )

    @application.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "version": __version__,
            "live_enabled": False,
            "advisor_enabled": settings.advisor_enabled,
            "note": "HTTP capture is offline; paid capture requires explicit CLI opt-in",
        }

    @application.get("/api/stats")
    async def stats(request: Request):
        return service(request).store.stats()

    @application.get("/api/runs")
    async def runs(
        request: Request,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        project: str | None = None,
        status: str | None = None,
        source: str | None = None,
        q: str | None = None,
    ):
        return service(request).store.list_runs(
            limit=limit, offset=offset, project=project, status=status, source=source, q=q
        )

    @application.post("/api/runs", status_code=201)
    async def ingest(run: TraceRun, request: Request):
        return service(request).ingest(run, external=True)

    @application.post("/api/imports/relyquery", status_code=201)
    async def import_run(record: dict, request: Request):
        from tracerca.adapters.relyquery import import_relyquery

        return service(request).ingest(import_relyquery(record))

    @application.post("/api/capture", status_code=201)
    async def capture(body: CaptureRequest, request: Request):
        async with request.app.state.semaphore:
            return await service(request).capture(
                {"runner": body.runner, "scenario": body.scenario},
                question=body.question,
                variant=body.variant,
            )

    @application.get("/api/scenarios")
    async def scenarios():
        from tracerca.demo import SCENARIOS

        if isinstance(SCENARIOS, dict):
            return {
                "items": [
                    {
                        "id": key,
                        **(
                            value
                            if isinstance(value, dict)
                            else {"name": key, "description": str(value)}
                        ),
                    }
                    for key, value in SCENARIOS.items()
                ]
            }
        return {
            "items": [{"id": value, "name": value, "description": value} for value in SCENARIOS]
        }

    @application.get("/api/runs/{run_id}")
    async def run_detail(run_id: str, request: Request):
        return service(request).store.get_run(run_id)

    @application.get("/api/runs/{run_id}/diagnosis")
    async def diagnosis(run_id: str, request: Request):
        result = service(request).store.get_diagnosis(run_id)
        if result is None:
            result = await service(request).diagnose(run_id)
        return result

    @application.post("/api/runs/{run_id}/diagnose")
    async def rediagnose(run_id: str, body: DiagnoseRequest, request: Request):
        return await service(request).diagnose(run_id, use_llm=body.use_llm)

    @application.get("/api/runs/{run_id}/export")
    async def export(run_id: str, request: Request):
        record = service(request).store.get_run(run_id)
        return JSONResponse(
            content=record.model_dump(mode="json"),
            headers={
                "Content-Disposition": "attachment; filename=trace.json",
            },
        )

    @application.get("/api/runs/{run_id}/replay")
    async def timeline(run_id: str, request: Request):
        run = service(request).store.get_run(run_id)
        return {
            "mode": "timeline",
            "events": [item.model_dump(mode="json") for item in run.events],
            "note": "Historical timeline only. No model, API or SQL is re-executed.",
        }

    @application.post("/api/runs/{run_id}/replay", status_code=201)
    async def replay(run_id: str, body: ReplayRequest, request: Request):
        async with request.app.state.semaphore:
            return await service(request).replay(run_id, mode=body.mode, variant=body.variant)

    @application.get("/api/runs/{run_id}/events")
    async def events(run_id: str, request: Request, after: int = Query(0, ge=0)):
        current = service(request).store.get_run(run_id)
        cursor = request.headers.get("last-event-id", str(after))
        try:
            cursor_value = int(cursor.rsplit(":", 1)[-1])
            if cursor_value < 0:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid event cursor") from exc

        async def stream():
            last = cursor_value
            # The stream replays durable events. A local running snapshot may be polled.
            for _ in range(120):
                if await request.is_disconnected():
                    return
                for event in service(request).store.events_since(run_id, last):
                    last = event["sequence"]
                    yield f"id: {last}\nevent: trace\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                latest = service(request).store.get_run(run_id)
                if latest.status != "running":
                    yield (
                        "event: done\ndata: "
                        + json.dumps({"run_id": current.id, "status": latest.status})
                        + "\n\n"
                    )
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)
            yield 'event: paused\ndata: {"reason":"reconnect with Last-Event-ID"}\n\n'

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post("/api/runs/{run_id}/cases", status_code=201)
    async def create_case(run_id: str, body: CaseRequest, request: Request):
        return service(request).create_case(
            run_id, name=body.name, assertions=body.assertions, runner_config=body.runner_config
        )

    @application.get("/api/cases")
    async def cases(request: Request):
        return service(request).store.list_cases()

    @application.get("/api/cases/{case_id}")
    async def case_detail(case_id: str, request: Request):
        return service(request).store.get_case(case_id)

    @application.put("/api/cases/{case_id}")
    async def edit_case(case_id: str, body: dict, request: Request):
        revision = body.pop("expected_revision", None)
        try:
            return service(request).edit_case(case_id, body, expected_revision=revision)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="Invalid case definition") from exc

    @application.post("/api/cases/{case_id}/approve")
    async def approve_case(case_id: str, body: ApprovalRequest, request: Request):
        return service(request).approve_case(
            case_id, body.reviewer, expected_revision=body.expected_revision
        )

    @application.post("/api/evaluations", status_code=201)
    async def evaluate(body: EvaluateRequest, request: Request):
        async with request.app.state.semaphore:
            return await service(request).evaluate(
                body.case_ids, label=body.label, variant=body.variant
            )

    @application.get("/api/evaluations")
    async def evaluations(request: Request):
        return service(request).store.list_evaluations()

    @application.get("/api/evaluations/{evaluation_id}")
    async def evaluation_detail(evaluation_id: str, request: Request):
        return service(request).store.get_evaluation(evaluation_id)

    @application.get("/api/comparisons")
    async def comparison(request: Request, baseline: str, candidate: str):
        return service(request).compare(baseline, candidate)

    @application.post("/api/demo/seed", status_code=201)
    async def seed(request: Request):
        async with request.app.state.semaphore:
            return await service(request).seed_demo()

    static = Path(__file__).parent / "static"
    if static.exists():
        application.mount("/static", StaticFiles(directory=static), name="static")

    @application.get("/", include_in_schema=False)
    async def index():
        if not (static / "index.html").exists():
            return JSONResponse({"message": "TraceRCA", "docs": "/docs"})
        return FileResponse(static / "index.html")

    return application


app = create_app()
