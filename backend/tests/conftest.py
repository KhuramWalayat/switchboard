from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from switchboard.clock import ManualClock
from switchboard.config import Settings
from switchboard.db import Database
from switchboard.service import EngineRequest, RoutingService

CONTRIBUTORS = [
    # name, expertise, capacity, available
    ("Amara", ["finance", "data_analysis"], 2, True),
    ("Ben", ["healthcare"], 1, True),
    ("Dana", ["finance"], 1, True),
    ("Elena", ["healthcare", "data_analysis"], 2, True),
    ("Farid", ["legal"], 1, False),
]


class FakeEngine:
    """Records requests; tests decide if and when each one is answered."""

    def __init__(self) -> None:
        self.sent: list[EngineRequest] = []

    def submit(self, request: EngineRequest) -> None:
        self.sent.append(request)

    def for_task(self, task_id: int) -> list[EngineRequest]:
        return [r for r in self.sent if r.task_id == task_id]


@dataclass
class World:
    db: Database
    clock: ManualClock
    engine: FakeEngine
    svc: RoutingService
    settings: Settings
    ids: dict[str, int]

    def id(self, name: str) -> int:
        return self.ids[name]

    def q(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def task(self, task_id: int) -> dict[str, Any]:
        return self.q("SELECT * FROM tasks WHERE id = ?", task_id)[0]

    def version(self, task_id: int) -> int:
        return self.task(task_id)["version"]

    def requests(self, task_id: int) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM routing_requests WHERE task_id = ? ORDER BY id", task_id)

    def request(self, request_id: int) -> dict[str, Any]:
        return self.q("SELECT * FROM routing_requests WHERE id = ?", request_id)[0]

    def assignments(self, task_id: int) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM assignments WHERE task_id = ? ORDER BY id", task_id)

    def active(self, task_id: int) -> dict[str, Any] | None:
        rows = self.q(
            "SELECT * FROM assignments WHERE task_id = ? AND status IN ('offered','accepted','in_progress')", task_id
        )
        assert len(rows) <= 1
        return rows[0] if rows else None

    def events(self, task_id: int) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM events WHERE task_id = ? ORDER BY ts, id", task_id)

    def load(self, name: str) -> int:
        return self.q(
            "SELECT COUNT(*) AS n FROM assignments WHERE contributor_id = ? AND status IN ('offered','accepted','in_progress')",
            self.id(name),
        )[0]["n"]

    def answer(self, request_id: int, name: str | None) -> str:
        if name is None:
            return self.svc.handle_engine_answer(request_id, "no_match", None)
        return self.svc.handle_engine_answer(request_id, "match", self.id(name))

    def create(self, expertise: str = "finance", **kw: Any) -> int:
        return self.svc.create_task(title=kw.pop("title", f"{expertise} task"), expertise=expertise, **kw)


def make_world(path: str, **settings_overrides: Any) -> World:
    settings = Settings(db_path=path, seed_demo_data=False, **settings_overrides)
    db = Database(settings.db_path)
    db.init_schema()
    clock = ManualClock()
    engine = FakeEngine()
    svc = RoutingService(db, clock, settings, engine)
    with db.write() as conn:
        for name, expertise, capacity, available in CONTRIBUTORS:
            conn.execute(
                "INSERT INTO contributors (name, expertise, capacity, available, created_at) VALUES (?, ?, ?, ?, ?)",
                (name, json.dumps(expertise), capacity, int(available), clock.now()),
            )
        ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM contributors")}
    return World(db, clock, engine, svc, settings, ids)


@pytest.fixture
def w(tmp_path) -> World:
    world = make_world(str(tmp_path / "test.db"))
    yield world
    world.db.close()
