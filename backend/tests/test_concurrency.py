"""Many tasks in flight at once, answers and interventions in arbitrary order.

A seeded random walk over every operation, checking the invariants after each step, plus one
real-time run of the actual simulator and supervisor on an event loop.
"""

from __future__ import annotations

import asyncio
import json
import random

import pytest

from conftest import make_world
from switchboard.api import run_supervisor
from switchboard.config import Settings
from switchboard.db import Database
from switchboard.engine import SimulatedEngine, loop_scheduler
from switchboard.service import DomainError, RoutingService

ACTIVE = ("offered", "accepted", "in_progress")


def check_invariants(w) -> None:
    for t in w.q("SELECT * FROM tasks"):
        active = w.q(
            "SELECT * FROM assignments WHERE task_id = ? AND status IN ('offered','accepted','in_progress')", t["id"]
        )
        pending = w.q("SELECT * FROM routing_requests WHERE task_id = ? AND status = 'pending'", t["id"])
        if t["status"] in ACTIVE:
            assert len(active) == 1 and active[0]["status"] == t["status"], t
        else:
            assert active == [], t
        if t["status"] == "routing":
            assert pending and all(r["round"] == t["round"] for r in pending), t
        else:
            assert pending == [], t
    for r in w.q("SELECT * FROM routing_requests"):
        if r["status"] == "abandoned":
            assert r["abandoned_at"] is not None and r["abandon_reason"], r
        if r["answered_at"] is not None:
            assert r["handling"] in ("applied", "rejected", "ignored_late"), r
        if r["handling"] == "ignored_late":
            assert r["status"] == "abandoned", r


@pytest.mark.parametrize("seed", range(12))
def test_random_interleavings_preserve_invariants(tmp_path, seed):
    w = make_world(str(tmp_path / f"walk{seed}.db"))
    rng = random.Random(seed)
    areas = ["finance", "healthcare", "data_analysis", "legal"]

    def pick(rows):
        return rng.choice(rows) if rows else None

    for _ in range(250):
        op = rng.choice(["create", "answer", "answer", "answer", "tick", "operator", "contributor", "availability"])
        try:
            if op == "create":
                w.create(rng.choice(areas), priority=rng.choice(["urgent", "high", "normal", "low"]),
                         submit=rng.random() < 0.8)
            elif op == "answer":
                req = pick(w.q("SELECT * FROM routing_requests WHERE answered_at IS NULL"))
                if req:
                    eligible = json.loads(req["eligible"])
                    choice = pick(eligible) if rng.random() < 0.85 else None
                    load_before = None
                    if choice:
                        cap = w.q("SELECT capacity FROM contributors WHERE id = ?", choice["id"])[0]["capacity"]
                        load_before = w.load(choice["name"])
                        result = w.svc.handle_engine_answer(req["id"], "match", choice["id"])
                        if result == "applied":
                            assert load_before < cap  # the engine path never overfills anyone
                    else:
                        w.svc.handle_engine_answer(req["id"], "no_match", None)
            elif op == "tick":
                w.clock.advance(rng.uniform(0, 12))
                w.svc.tick()
            elif op == "operator":
                t = pick(w.q("SELECT * FROM tasks"))
                if t:
                    version = t["version"] if rng.random() < 0.85 else t["version"] - 1  # sometimes stale
                    action = rng.choice(["route", "assign", "stop", "withdraw", "cancel", "priority"])
                    if action == "route":
                        w.svc.route(t["id"], version)
                    elif action == "assign":
                        w.svc.assign(t["id"], rng.choice(list(w.ids.values())), version)
                    elif action == "stop":
                        w.svc.stop_routing(t["id"], version)
                    elif action == "withdraw":
                        w.svc.withdraw(t["id"], version)
                    elif action == "cancel" and rng.random() < 0.3:
                        w.svc.cancel(t["id"], version)
                    elif action == "priority":
                        w.svc.set_priority(t["id"], rng.choice(["urgent", "high", "normal", "low"]))
            elif op == "contributor":
                a = pick(w.q("SELECT * FROM assignments"))
                if a:
                    w.svc.contributor_action(a["id"], rng.choice(["accept", "decline", "fail", "start", "complete"]),
                                             "random")
            elif op == "availability":
                w.svc.set_availability(rng.choice(list(w.ids.values())), rng.random() < 0.7)
        except DomainError:
            pass  # rejected actions are expected; they must leave everything consistent
        check_invariants(w)
    w.db.close()


def test_real_engine_and_supervisor_on_an_event_loop(tmp_path):
    """Twenty tasks routed at once through the real simulator, with sub-second timings."""
    settings = Settings(
        db_path=str(tmp_path / "rt.db"), seed_demo_data=False, engine_min_delay=0.05, engine_max_delay=0.2,
        engine_hang_rate=0.2, engine_seed=11, expected_window=0.25, auto_retry_after=0.3, supervisor_interval=0.02,
    )
    w = make_world(settings.db_path)  # creates schema + contributors
    w.db.close()

    async def main():
        from switchboard.clock import SystemClock

        db = Database(settings.db_path)
        engine = SimulatedEngine(db, SystemClock(), settings, loop_scheduler(asyncio.get_running_loop()))
        svc = RoutingService(db, SystemClock(), settings, engine)
        engine.on_answer = svc.handle_engine_answer
        supervisor = asyncio.create_task(run_supervisor(svc, settings.supervisor_interval))
        for i in range(20):
            svc.create_task(title=f"t{i}", expertise=["finance", "healthcare", "data_analysis"][i % 3])
        await asyncio.sleep(1.5)
        supervisor.cancel()
        with db.read() as conn:
            rows = [dict(r) for r in conn.execute("SELECT status FROM tasks")]
            n_requests = conn.execute("SELECT COUNT(*) FROM routing_requests").fetchone()[0]
        db.close()
        return rows, n_requests

    rows, n_requests = asyncio.run(main())
    statuses = [r["status"] for r in rows]
    assert len(statuses) == 20
    assert n_requests > 20  # some requests hung and were retried automatically
    # Only 6 capacity slots exist (Amara 2, Ben 1, Dana 1, Elena 2), and every snapshot was taken
    # before anyone filled up, so many picks collide: those must be rejected, never over-assigned.
    assert 1 <= statuses.count("offered") <= 6
    assert set(statuses) <= {"offered", "needs_attention", "routing"}
    db = Database(settings.db_path)
    with db.read() as conn:
        over = conn.execute(
            "SELECT c.name, c.capacity, COUNT(a.id) AS load FROM contributors c JOIN assignments a "
            "ON a.contributor_id = c.id AND a.status IN ('offered','accepted','in_progress') "
            "GROUP BY c.id HAVING load > c.capacity"
        ).fetchall()
        assert over == []
        # Anything still routing has used its automatic retry and is waiting on two silent requests.
        for t in conn.execute("SELECT id FROM tasks WHERE status = 'routing'").fetchall():
            n = conn.execute(
                "SELECT COUNT(*) FROM routing_requests WHERE task_id = ? AND status = 'pending'", (t["id"],)
            ).fetchone()[0]
            assert n == 2
    db.close()
