"""HTTP API and app wiring.

Handlers are `async def` and call the (fast, synchronous) SQLite service directly, so API requests,
engine callbacks and the supervisor all run on one event loop. Each state change is still its own
transaction with precondition checks, so correctness doesn't depend on that scheduling.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .catalog import AREAS, PRIORITIES, scenario_catalog
from .clock import Clock, SystemClock
from .config import Settings
from .db import Database
from .engine import SimulatedEngine, loop_scheduler
from .seed import seed_demo_data
from .service import DomainError, EngineGateway, RoutingService
from .views import policy, state_snapshot, task_detail

log = logging.getLogger(__name__)

Priority = Literal["urgent", "high", "normal", "low"]
EngineFactory = Callable[[Database, Clock, Settings, asyncio.AbstractEventLoop], EngineGateway]


class CreateTaskBody(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    description: str = Field(default="", max_length=2000)
    expertise: str
    priority: Priority = "normal"
    scenario: str = "random"
    submit: bool = True


class VersionBody(BaseModel):
    expected_version: int


class AssignBody(VersionBody):
    contributor_id: int


class ReasonBody(VersionBody):
    reason: str | None = Field(default=None, max_length=300)


class PriorityBody(BaseModel):
    priority: Priority


class ContributorActionBody(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


class AvailabilityBody(BaseModel):
    available: bool


async def run_supervisor(service: RoutingService, interval: float) -> None:
    while True:
        # Sleep first: on startup this lets answers that came due while the server was down be
        # delivered before the policy looks at elapsed times.
        await asyncio.sleep(interval)
        try:
            service.tick()
        except Exception:  # keep the policy loop alive whatever happens
            log.exception("supervisor tick failed")


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    engine_factory: EngineFactory | None = None,
    start_supervisor: bool = True,
    static_dir: Path | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    clock = clock or SystemClock()
    db = Database(settings.db_path)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        db.init_schema()
        if engine_factory is not None:
            engine = engine_factory(db, clock, settings, loop)
        else:
            engine = SimulatedEngine(db, clock, settings, loop_scheduler(loop))
        service = RoutingService(db, clock, settings, engine)
        if hasattr(engine, "on_answer"):
            engine.on_answer = service.handle_engine_answer
        if settings.seed_demo_data and db.is_empty():
            seed_demo_data(db, settings, clock.now())
        answers_due = engine.resume() if hasattr(engine, "resume") else 0
        service.record_startup(answers_due)
        app.state.db, app.state.service, app.state.engine = db, service, engine
        app.state.started_at = clock.now()
        supervisor = asyncio.create_task(run_supervisor(service, settings.supervisor_interval)) if start_supervisor else None
        try:
            yield
        finally:
            if supervisor is not None:
                supervisor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await supervisor
            db.close()

    app = FastAPI(title="Switchboard", version="1.0", lifespan=lifespan)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, **exc.extra})

    def svc(request: Request) -> RoutingService:
        return request.app.state.service

    def detail(task_id: int) -> dict[str, Any]:
        with db.read() as conn:
            return task_detail(conn, settings, clock.now(), task_id)

    # ---- reads ------------------------------------------------------------------------------
    @app.get("/api/meta")
    async def meta() -> dict[str, Any]:
        return {
            "areas": [{"key": k, "label": v} for k, v in AREAS.items()],
            "priorities": [{"key": k, "label": v} for k, v in PRIORITIES.items()],
            "scenarios": scenario_catalog(settings),
            "policy": policy(settings),
        }

    @app.get("/api/state")
    async def state(request: Request) -> dict[str, Any]:
        with db.read() as conn:
            return state_snapshot(conn, settings, clock.now(), request.app.state.started_at)

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: int) -> dict[str, Any]:
        return detail(task_id)

    # ---- operator actions ---------------------------------------------------------------------
    @app.post("/api/tasks", status_code=201)
    async def create_task(body: CreateTaskBody, request: Request) -> dict[str, Any]:
        task_id = svc(request).create_task(
            title=body.title,
            description=body.description,
            expertise=body.expertise,
            priority=body.priority,
            scenario=body.scenario,
            submit=body.submit,
        )
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/route")
    async def route(task_id: int, body: VersionBody, request: Request) -> dict[str, Any]:
        svc(request).route(task_id, body.expected_version)
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/assign")
    async def assign(task_id: int, body: AssignBody, request: Request) -> dict[str, Any]:
        svc(request).assign(task_id, body.contributor_id, body.expected_version)
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/stop-routing")
    async def stop_routing(task_id: int, body: VersionBody, request: Request) -> dict[str, Any]:
        svc(request).stop_routing(task_id, body.expected_version)
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/withdraw")
    async def withdraw(task_id: int, body: ReasonBody, request: Request) -> dict[str, Any]:
        svc(request).withdraw(task_id, body.expected_version, body.reason)
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel(task_id: int, body: ReasonBody, request: Request) -> dict[str, Any]:
        svc(request).cancel(task_id, body.expected_version, body.reason)
        return detail(task_id)

    @app.post("/api/tasks/{task_id}/priority")
    async def set_priority(task_id: int, body: PriorityBody, request: Request) -> dict[str, Any]:
        svc(request).set_priority(task_id, body.priority)
        return detail(task_id)

    @app.post("/api/contributors/{contributor_id}/availability")
    async def availability(contributor_id: int, body: AvailabilityBody, request: Request) -> dict[str, Any]:
        svc(request).set_availability(contributor_id, body.available)
        return {"ok": True}

    # ---- simulated contributor responses --------------------------------------------------------
    @app.post("/api/assignments/{assignment_id}/{action}")
    async def contributor_action(
        assignment_id: int,
        action: Literal["accept", "decline", "fail", "start", "complete"],
        body: ContributorActionBody,
        request: Request,
    ) -> dict[str, Any]:
        svc(request).contributor_action(assignment_id, action, body.reason)
        with db.read() as conn:
            task_id = conn.execute("SELECT task_id FROM assignments WHERE id = ?", (assignment_id,)).fetchone()[0]
        return detail(task_id)

    # ---- demo convenience -----------------------------------------------------------------------
    @app.post("/api/admin/reset")
    async def reset(request: Request) -> dict[str, Any]:
        """Wipe everything and reload the demo data. Engine timers armed before the reset are
        neutralised by their job tokens, so they can't answer requests in the new data set."""
        db.drop_all()
        db.init_schema()
        seed_demo_data(db, settings, clock.now())
        svc(request).record_startup(0)
        return {"ok": True}

    # ---- frontend -------------------------------------------------------------------------------
    dist = static_dir or Path(os.environ.get("SWITCHBOARD_STATIC_DIR", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
    if (dist / "index.html").is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(status_code=404)
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    else:

        @app.get("/", include_in_schema=False)
        async def not_built() -> HTMLResponse:
            return HTMLResponse(
                "<h1>Switchboard API is running</h1><p>The UI isn't built yet: run "
                "<code>npm install && npm run build</code> in <code>frontend/</code>, or use "
                "<code>npm run dev</code> and open http://localhost:5173.</p>"
            )

    return app
