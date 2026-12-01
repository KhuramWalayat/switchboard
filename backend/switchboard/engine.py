"""A simulated stand-in for the external routing engine.

The app talks to it only through `submit(request)` and the `on_answer` callback, the way it
would talk to a real service (an HTTP call and a webhook). The simulator keeps its own record of
what it will answer and when (`engine_jobs`), so:

* behaviour is reproducible (seeded RNG, plans persisted at submit time);
* an app restart doesn't erase in-flight work. Like a real external engine, it "kept running":
  answers that came due while we were down are delivered on startup, and hung requests stay hung.

Delivery is at-least-once (the job is marked delivered only after the app accepted the answer);
the app's answer handler is idempotent, so a re-delivery is harmless.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import random
import uuid
from collections.abc import Callable
from typing import Any

from .clock import Clock
from .config import Settings
from .db import Database
from .service import EngineRequest

log = logging.getLogger(__name__)

Schedule = Callable[[float, Callable[[], None]], None]
AnswerHandler = Callable[[int, str, "int | None"], Any]


def loop_scheduler(loop: asyncio.AbstractEventLoop) -> Schedule:
    """Run callbacks on the app's event loop, whichever thread asks."""

    def schedule(delay: float, fn: Callable[[], None]) -> None:
        loop.call_soon_threadsafe(loop.call_later, max(0.0, delay), fn)

    return schedule


class SimulatedEngine:
    def __init__(
        self, db: Database, clock: Clock, settings: Settings, schedule: Schedule, rng: random.Random | None = None
    ) -> None:
        self.db = db
        self.clock = clock
        self.settings = settings
        self._schedule = schedule
        self._rng = rng or random.Random(settings.engine_seed)
        self.on_answer: AnswerHandler | None = None

    # ---- the "external service" interface --------------------------------------------------
    def submit(self, request: EngineRequest) -> None:
        plan, delay, contributor_id = self._plan(request)
        now = self.clock.now()
        token = uuid.uuid4().hex
        due_at = None if plan == "hang" else now + delay
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO engine_jobs (request_id, token, task_id, scenario, plan, contributor_id, due_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (request.request_id, token, request.task_id, request.scenario, plan, contributor_id, due_at, now),
            )
        if due_at is not None:
            self._arm(request.request_id, token, delay)

    def resume(self) -> int:
        """Re-arm undelivered answers after a restart. Returns how many were already due."""
        now = self.clock.now()
        with self.db.read() as conn:
            jobs = conn.execute(
                "SELECT request_id, token, due_at FROM engine_jobs WHERE delivered_at IS NULL AND due_at IS NOT NULL"
            ).fetchall()
        already_due = 0
        for job in jobs:
            delay = job["due_at"] - now
            if delay <= 0:
                already_due += 1
            self._arm(job["request_id"], job["token"], max(0.0, delay))
        return already_due

    # ---- internals --------------------------------------------------------------------------
    def _arm(self, request_id: int, token: str, delay: float) -> None:
        self._schedule(delay, functools.partial(self._deliver, request_id, token))

    def _deliver(self, request_id: int, token: str) -> None:
        with self.db.read() as conn:
            job = conn.execute(
                "SELECT plan, contributor_id FROM engine_jobs "
                "WHERE request_id = ? AND token = ? AND delivered_at IS NULL",
                (request_id, token),
            ).fetchone()
        if job is None:  # already delivered, or the data was reset since this timer was armed
            return
        if self.on_answer is not None:
            try:
                self.on_answer(request_id, job["plan"], job["contributor_id"])
            except Exception:
                log.exception("answer for request %s was not accepted; it stays undelivered", request_id)
                return
        with self.db.write() as conn:
            conn.execute(
                "UPDATE engine_jobs SET delivered_at = ? WHERE request_id = ? AND token = ?",
                (self.clock.now(), request_id, token),
            )

    def _plan(self, req: EngineRequest) -> tuple[str, float, int | None]:
        """Decide now what this request will answer, and when (or that it never will)."""
        s, rng = self.settings, self._rng
        lo, hi = s.engine_min_delay, s.engine_max_delay
        scenario = req.scenario
        if scenario == "never":
            return "hang", 0.0, None
        if scenario == "first_hangs" and req.task_attempt == 1:
            return "hang", 0.0, None
        if scenario == "late" and req.task_attempt > 1:
            return "hang", 0.0, None
        if scenario == "random":
            if rng.random() < s.engine_hang_rate:
                return "hang", 0.0, None
            delay = rng.uniform(lo, hi)
        elif scenario == "fast":
            delay = lo
        elif scenario == "slow":
            delay = hi * 0.9
        elif scenario == "no_match":
            return "no_match", lo * 1.2, None
        elif scenario == "first_hangs":
            delay = rng.uniform(lo, lo * 2)
        elif scenario == "late":
            delay = hi * 2.25
        else:
            raise ValueError(f"unknown scenario {scenario!r}")
        pick = self._select(req.eligible)
        return ("match", delay, pick) if pick is not None else ("no_match", delay, None)

    def _select(self, eligible: list[dict[str, Any]]) -> int | None:
        """The matching rule: the least-utilised contributor with spare capacity, preferring the one
        with the most free slots; random tie-break among equals."""
        free = [c for c in eligible if c["load"] < c["capacity"]]
        if not free:
            return None

        def rank(c: dict[str, Any]) -> tuple[float, int]:
            return (c["load"] / c["capacity"], -(c["capacity"] - c["load"]))

        best_rank = min(rank(c) for c in free)
        best = sorted((c for c in free if rank(c) == best_rank), key=lambda c: c["id"])
        return int(self._rng.choice(best)["id"])
