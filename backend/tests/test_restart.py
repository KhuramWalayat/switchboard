"""The app restarts while routing is in flight; the (external) engine keeps its own state."""

from __future__ import annotations

import random

from switchboard.engine import SimulatedEngine
from switchboard.service import RoutingService


class FakeScheduler:
    """Collects timers instead of running them; tests fire them explicitly."""

    def __init__(self) -> None:
        self.timers: list[tuple[float, object]] = []

    def __call__(self, delay, fn) -> None:
        self.timers.append((delay, fn))

    def fire_all(self) -> None:
        timers, self.timers = sorted(self.timers, key=lambda t: t[0]), []
        for _, fn in timers:
            fn()


def boot(w, scheduler: FakeScheduler) -> tuple[RoutingService, SimulatedEngine, int]:
    """The same start-up sequence as the app's lifespan handler."""
    engine = SimulatedEngine(w.db, w.clock, w.settings, scheduler, rng=random.Random(1))
    svc = RoutingService(w.db, w.clock, w.settings, engine)
    engine.on_answer = svc.handle_engine_answer
    due = engine.resume()
    svc.record_startup(due)
    return svc, engine, due


def test_restart_keeps_requests_open_and_delivers_answers_that_came_due(w):
    sched1 = FakeScheduler()
    svc, _, _ = boot(w, sched1)
    fast = svc.create_task(title="fast", expertise="finance", scenario="fast")  # answers at +5s
    slow = svc.create_task(title="slow", expertise="finance", scenario="slow")  # answers at +18s
    hung = svc.create_task(title="hung", expertise="healthcare", scenario="never")
    assert [d for d, _ in sched1.timers] == [5.0, 18.0]  # the hung request is never armed

    # The process dies: its timers are gone. Ten seconds pass before it comes back.
    w.clock.advance(10)
    sched2 = FakeScheduler()
    svc2, engine2, due = boot(w, sched2)

    assert due == 1
    assert sorted(round(d, 3) for d, _ in sched2.timers) == [0.0, 8.0]
    for tid in (fast, slow, hung):
        assert w.task(tid)["status"] == "routing"
        assert w.events(tid)[-1]["type"] == "server_restarted"

    sched2.timers.sort(key=lambda t: t[0])
    sched2.timers.pop(0)[1]()  # the answer that came due while we were down
    assert w.task(fast)["status"] == "offered"

    w.clock.advance(8)
    sched2.fire_all()
    assert w.task(slow)["status"] == "offered"

    # The hung request is still open; the retry policy carries on from the original send time.
    assert w.task(hung)["status"] == "routing"
    w.clock.advance(7)  # 25 s after the original request
    svc2.tick()
    assert [r["trigger"] for r in w.requests(hung)] == ["submit", "auto_retry"]


def test_redelivery_after_a_crash_is_harmless(w):
    sched = FakeScheduler()
    svc, engine, _ = boot(w, sched)
    tid = svc.create_task(title="t", expertise="finance", scenario="fast")
    [(_, fn)] = sched.timers
    request_id = w.requests(tid)[0]["id"]
    contributor = w.q("SELECT contributor_id FROM engine_jobs WHERE request_id = ?", request_id)[0]["contributor_id"]

    # The app applied the answer but crashed before the engine marked it delivered.
    w.clock.advance(5)
    assert svc.handle_engine_answer(request_id, "match", contributor) == "applied"

    sched2 = FakeScheduler()
    svc2, engine2, due = boot(w, sched2)
    assert due == 1
    before = w.events(tid)
    sched2.fire_all()  # re-delivered: recognised as a duplicate
    assert w.events(tid) == before
    assert w.q("SELECT delivered_at FROM engine_jobs WHERE request_id = ?", request_id)[0]["delivered_at"] is not None
    assert len(w.assignments(tid)) == 1


def test_timers_from_before_a_data_reset_are_neutralised(w):
    sched = FakeScheduler()
    svc, engine, _ = boot(w, sched)
    svc.create_task(title="t", expertise="finance", scenario="fast")
    w.db.drop_all()
    w.db.init_schema()
    sched.fire_all()  # must not touch the fresh data set (no exception, no rows)
    assert w.q("SELECT COUNT(*) AS n FROM events")[0]["n"] == 0
