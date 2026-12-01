"""Demo data. Task histories are produced by driving the real service with a manual clock, so
seeded timelines look exactly like ones the running system would write."""

from __future__ import annotations

import json

from .clock import ManualClock
from .config import Settings
from .db import Database
from .service import EngineRequest, RoutingService

CONTRIBUTORS = [
    # name, expertise, capacity, available
    ("Amara Okafor", ["finance", "data_analysis"], 2, True),
    ("Ben Hughes", ["healthcare"], 1, True),
    ("Chen Wei", ["data_analysis", "operations"], 2, True),
    ("Dana Kowalski", ["finance"], 1, True),
    ("Elena Rossi", ["healthcare", "data_analysis"], 2, True),
    ("Farid Haddad", ["legal", "operations"], 1, False),
]


class _RecordingEngine:
    """Captures requests instead of answering them; the seed script answers by hand."""

    def __init__(self) -> None:
        self.sent: list[EngineRequest] = []

    def submit(self, request: EngineRequest) -> None:
        self.sent.append(request)

    def last_for(self, task_id: int) -> int:
        return [r for r in self.sent if r.task_id == task_id][-1].request_id


def seed_demo_data(db: Database, settings: Settings, now: float) -> None:
    clock = ManualClock(now)
    engine = _RecordingEngine()
    svc = RoutingService(db, clock, settings, engine)

    with db.write() as conn:
        for name, expertise, capacity, available in CONTRIBUTORS:
            conn.execute(
                "INSERT INTO contributors (name, expertise, capacity, available, created_at) VALUES (?, ?, ?, ?, ?)",
                (name, json.dumps(expertise), capacity, int(available), now - 7 * 86400),
            )
        ids = {row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM contributors")}

    def at(seconds_ago: float) -> None:
        clock.set(now - seconds_ago)

    def active_assignment(task_id: int) -> int:
        with db.read() as conn:
            return conn.execute(
                "SELECT id FROM assignments WHERE task_id = ? AND status IN ('offered', 'accepted', 'in_progress')",
                (task_id,),
            ).fetchone()[0]

    # 1. Routine, finished: matched, accepted, worked, completed.
    t0 = 3 * 3600 + 5 * 60
    at(t0)
    done = svc.create_task(
        title="Benchmark pricing models for a B2B SaaS client",
        description="Compare seat-based and usage-based pricing for a mid-market analytics product.",
        expertise="finance",
        priority="normal",
    )
    at(t0 - 11.4)
    svc.handle_engine_answer(engine.last_for(done), "match", ids["Amara Okafor"])
    at(t0 - 4 * 60)
    svc.contributor_action(active_assignment(done), "accept")
    at(t0 - 12 * 60)
    svc.contributor_action(active_assignment(done), "start")
    at(38 * 60)
    svc.contributor_action(active_assignment(done), "complete")

    # 2. In progress, after the first request was never answered and the automatic retry won.
    t0 = 52 * 60
    at(t0)
    busy = svc.create_task(
        title="Forecast contact-centre staffing for Q1",
        description="Weekly staffing forecast from last year's call volumes and the new opening hours.",
        expertise="operations",
        priority="normal",
    )
    at(t0 - settings.expected_window)
    svc.tick()
    at(t0 - settings.auto_retry_after)
    svc.tick()
    at(t0 - settings.auto_retry_after - 8.2)
    svc.handle_engine_answer(engine.last_for(busy), "match", ids["Chen Wei"])
    at(t0 - 3 * 60)
    svc.contributor_action(active_assignment(busy), "accept")
    at(t0 - 8 * 60)
    svc.contributor_action(active_assignment(busy), "start")

    # 3. Declined: urgent, waiting on an operator decision.
    t0 = 9 * 60
    at(t0)
    declined = svc.create_task(
        title="Validate endpoint definitions in a clinical trial protocol",
        description="Check primary and secondary endpoints against the statistical analysis plan.",
        expertise="healthcare",
        priority="urgent",
    )
    at(t0 - 8.2)
    svc.handle_engine_answer(engine.last_for(declined), "match", ids["Ben Hughes"])
    at(6 * 60)
    svc.contributor_action(
        active_assignment(declined), "decline", "Conflict of interest: advised the trial sponsor last year"
    )

    # 4. Drafts, ready to route live.
    drafts = [
        (14 * 60, "Review a hospital readmissions dataset for coding errors", "healthcare", "high",
         "Spot-check ICD codes and flag implausible length-of-stay values."),
        (11 * 60, "Model cash-runway scenarios for a fintech start-up", "finance", "normal",
         "Three scenarios for the next 18 months based on the latest management accounts."),
        (7 * 60, "Build a cohort retention analysis for a subscription app", "data_analysis", "normal",
         "Monthly cohorts since launch; highlight the effect of the March pricing change."),
        (5 * 60, "Map the returns process at a regional warehouse", "operations", "low",
         "Document each step from receipt to restock and where items wait."),
        (3 * 60, "Summarise data-protection duties for a survey vendor", "legal", "high",
         "What the vendor must do as a processor for a UK research panel."),
    ]
    for seconds_ago, title, expertise, priority, description in drafts:
        at(seconds_ago)
        svc.create_task(title=title, expertise=expertise, priority=priority, description=description, submit=False)
