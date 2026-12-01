"""HTTP layer: seeded state, validation, conflicts and the shape the UI relies on."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import FakeEngine
from switchboard.api import create_app
from switchboard.config import Settings


@pytest.fixture
def client(tmp_path):
    engines: list[FakeEngine] = []

    def factory(db, clock, settings, loop):
        engines.append(FakeEngine())
        return engines[-1]

    app = create_app(
        Settings(db_path=str(tmp_path / "api.db")),
        engine_factory=factory,
        start_supervisor=False,
        static_dir=tmp_path / "no-ui",
    )
    with TestClient(app) as c:
        c.engines = engines
        yield c


def test_seeded_state(client):
    state = client.get("/api/state").json()
    assert len(state["tasks"]) == 8 and len(state["contributors"]) == 6
    statuses = {t["status"] for t in state["tasks"]}
    assert {"draft", "needs_attention", "in_progress", "completed"} <= statuses
    assert state["summary"]["needs_attention"] == 1
    assert state["events"][0]["message"] == "Server started."


def test_create_route_and_detail(client):
    r = client.post("/api/tasks", json={"title": "Check a model", "expertise": "finance", "priority": "high"})
    assert r.status_code == 201
    body = r.json()
    assert body["task"]["status"] == "routing"
    assert body["task"]["routing"]["open_requests"] == [body["requests"][0]["id"]]
    assert body["requests"][0]["eligible"]
    assert client.engines[0].sent[-1].request_id == body["requests"][0]["id"]
    assert any(c["matches"] and not c["warnings"] for c in body["candidates"])


def test_validation_errors(client):
    assert client.post("/api/tasks", json={"title": "x", "expertise": "astrology"}).status_code == 422
    assert client.post("/api/tasks", json={"title": "", "expertise": "finance"}).status_code == 422
    assert client.get("/api/tasks/999").status_code == 404


def test_stale_version_returns_409_with_explanation(client):
    task = client.post("/api/tasks", json={"title": "t", "expertise": "finance"}).json()["task"]
    client.post(f"/api/tasks/{task['id']}/stop-routing", json={"expected_version": task["version"]})
    r = client.post(f"/api/tasks/{task['id']}/assign", json={"expected_version": task["version"], "contributor_id": 1})
    assert r.status_code == 409
    assert r.json()["code"] == "stale"
    assert "Operator stopped routing" in r.json()["detail"]


def test_contributor_actions_and_conflicts(client):
    state = client.get("/api/state").json()
    declined = next(t for t in state["tasks"] if t["status"] == "needs_attention")
    elena = next(c for c in state["contributors"] if c["name"] == "Elena Rossi")
    r = client.post(
        f"/api/tasks/{declined['id']}/assign",
        json={"expected_version": declined["version"], "contributor_id": elena["id"]},
    )
    assert r.status_code == 200
    assignment_id = r.json()["task"]["assignee"]["assignment_id"]
    assert client.post(f"/api/assignments/{assignment_id}/accept", json={}).status_code == 200
    again = client.post(f"/api/assignments/{assignment_id}/accept", json={})
    assert again.status_code == 409 and "already accepted" in again.json()["detail"]
    assert client.post(f"/api/assignments/{assignment_id}/teleport", json={}).status_code == 422


def test_reset_restores_demo_data(client):
    client.post("/api/tasks", json={"title": "extra", "expertise": "finance"})
    assert len(client.get("/api/state").json()["tasks"]) == 9
    assert client.post("/api/admin/reset").json() == {"ok": True}
    assert len(client.get("/api/state").json()["tasks"]) == 8


def test_meta(client):
    meta = client.get("/api/meta").json()
    assert {a["key"] for a in meta["areas"]} >= {"finance", "healthcare", "data_analysis", "operations"}
    assert [s["key"] for s in meta["scenarios"]][0] == "random"
    assert meta["policy"]["auto_retry_after"] == 25.0
