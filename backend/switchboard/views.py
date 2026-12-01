"""Read models for the API: a snapshot of the whole operation, and the full story of one task."""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from .config import Settings
from .service import ACTIVE_ASSIGNMENT, NotFound, assignment_warnings


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def policy(settings: Settings) -> dict[str, Any]:
    return {
        "expected_window": settings.expected_window,
        "auto_retry_after": settings.auto_retry_after,
        "auto_retry_max": settings.auto_retry_max,
        "engine_min_delay": settings.engine_min_delay,
        "engine_max_delay": settings.engine_max_delay,
        "engine_hang_rate": settings.engine_hang_rate,
    }


def routing_summary(reqs: list[sqlite3.Row], settings: Settings, now: float) -> dict[str, Any] | None:
    """Derived view of the active round. Overdue/stalled are computed from time, not stored states."""
    if not reqs:
        return None
    pending = [r for r in reqs if r["status"] == "pending"]
    first_sent = min(r["sent_at"] for r in reqs)
    latest = max(reqs, key=lambda r: (r["sent_at"], r["id"]))
    auto_used = sum(1 for r in reqs if r["trigger"] == "auto_retry")
    retry_left = settings.auto_retry_after > 0 and auto_used < settings.auto_retry_max
    return {
        "round": reqs[0]["round"],
        "started_at": iso(first_sent),
        "latest_sent_at": iso(latest["sent_at"]),
        "requests": len(reqs),
        "open_requests": [r["id"] for r in pending],
        "auto_retries_used": auto_used,
        "overdue": now - first_sent > settings.expected_window,
        "stalled": (not retry_left) and now - latest["sent_at"] > settings.expected_window,
        "next_auto_retry_at": iso(latest["sent_at"] + settings.auto_retry_after) if retry_left else None,
    }


def _assignee(a: sqlite3.Row | None) -> dict[str, Any] | None:
    if a is None:
        return None
    return {
        "assignment_id": a["id"],
        "contributor_id": a["contributor_id"],
        "name": a["contributor_name"],
        "status": a["status"],
        "source": a["source"],
        "offered_at": iso(a["offered_at"]),
        "responded_at": iso(a["responded_at"]),
        "started_at": iso(a["started_at"]),
    }


def _task(t: sqlite3.Row, assignee: sqlite3.Row | None, routing: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": t["id"],
        "title": t["title"],
        "description": t["description"],
        "expertise": t["expertise"],
        "priority": t["priority"],
        "status": t["status"],
        "attention_reason": t["attention_reason"],
        "scenario": t["scenario"],
        "round": t["round"],
        "version": t["version"],
        "created_at": iso(t["created_at"]),
        "updated_at": iso(t["updated_at"]),
        "assignee": _assignee(assignee),
        "routing": routing,
    }


def _engine_stats(conn: sqlite3.Connection, settings: Settings, now: float) -> dict[str, Any]:
    open_row = conn.execute(
        "SELECT COUNT(*) AS n, MIN(sent_at) AS oldest FROM routing_requests WHERE status = 'pending'"
    ).fetchone()
    abandoned_silent = conn.execute(
        "SELECT COUNT(*) FROM routing_requests WHERE status = 'abandoned' AND answered_at IS NULL"
    ).fetchone()[0]
    latencies = [
        r[0]
        for r in conn.execute(
            "SELECT answered_at - sent_at FROM routing_requests WHERE answered_at IS NOT NULL "
            "ORDER BY answered_at DESC LIMIT 50"
        )
    ]
    # Of the last 50 requests old enough to judge, how many got no answer inside the normal window?
    judged = conn.execute(
        "SELECT sent_at, answered_at FROM routing_requests WHERE sent_at <= ? ORDER BY sent_at DESC LIMIT 50",
        (now - settings.expected_window,),
    ).fetchall()
    missed = sum(
        1 for r in judged if r["answered_at"] is None or r["answered_at"] - r["sent_at"] > settings.expected_window
    )
    return {
        "in_flight": open_row["n"],
        "oldest_open_sent_at": iso(open_row["oldest"]),
        "abandoned_unanswered": abandoned_silent,
        "median_answer_seconds": statistics.median(latencies) if latencies else None,
        "answers_sampled": len(latencies),
        "missed_window_share": missed / len(judged) if judged else None,
        "missed_window_sampled": len(judged),
    }


def state_snapshot(
    conn: sqlite3.Connection, settings: Settings, now: float, server_started_at: float
) -> dict[str, Any]:
    tasks = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
    contributors = conn.execute("SELECT * FROM contributors ORDER BY name").fetchall()
    active = conn.execute(
        "SELECT a.*, c.name AS contributor_name, t.title AS task_title FROM assignments a "
        "JOIN contributors c ON c.id = a.contributor_id JOIN tasks t ON t.id = a.task_id "
        "WHERE a.status IN ('offered', 'accepted', 'in_progress') ORDER BY a.id"
    ).fetchall()
    active_by_task = {a["task_id"]: a for a in active}
    active_by_contributor: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for a in active:
        active_by_contributor[a["contributor_id"]].append(a)

    round_reqs: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT r.* FROM routing_requests r JOIN tasks t ON t.id = r.task_id AND t.round = r.round "
        "WHERE t.status = 'routing' ORDER BY r.id"
    ):
        round_reqs[r["task_id"]].append(r)

    last_events = {
        r["task_id"]: r
        for r in conn.execute(
            "SELECT e.task_id, e.ts, e.actor, e.message FROM events e JOIN "
            "(SELECT task_id, MAX(id) AS id FROM events WHERE task_id IS NOT NULL GROUP BY task_id) m ON m.id = e.id"
        )
    }

    completed_by = {
        r["task_id"]: r["name"]
        for r in conn.execute(
            "SELECT a.task_id, c.name FROM assignments a JOIN contributors c ON c.id = a.contributor_id "
            "WHERE a.status = 'completed'"
        )
    }

    task_list = []
    for t in tasks:
        routing = routing_summary(round_reqs.get(t["id"], []), settings, now) if t["status"] == "routing" else None
        item = _task(t, active_by_task.get(t["id"]), routing)
        item["completed_by"] = completed_by.get(t["id"])
        ev = last_events.get(t["id"])
        item["last_event"] = {"ts": iso(ev["ts"]), "actor": ev["actor"], "message": ev["message"]} if ev else None
        task_list.append(item)

    by_status = Counter(t["status"] for t in tasks)
    overdue = sum(1 for t in task_list if t["routing"] and t["routing"]["overdue"])
    stalled = sum(1 for t in task_list if t["routing"] and t["routing"]["stalled"])

    events = conn.execute(
        "SELECT e.id, e.ts, e.task_id, e.actor, e.type, e.message, t.title AS task_title "
        "FROM events e LEFT JOIN tasks t ON t.id = e.task_id ORDER BY e.ts DESC, e.id DESC LIMIT 40"
    ).fetchall()

    return {
        "server_time": iso(now),
        "server_started_at": iso(server_started_at),
        "policy": policy(settings),
        "summary": {
            "by_status": dict(by_status),
            "overdue": overdue,
            "stalled": stalled,
            "needs_attention": by_status.get("needs_attention", 0) + stalled,
        },
        "engine": _engine_stats(conn, settings, now),
        "tasks": task_list,
        "contributors": [
            {
                "id": c["id"],
                "name": c["name"],
                "expertise": json.loads(c["expertise"]),
                "capacity": c["capacity"],
                "available": bool(c["available"]),
                "load": len(active_by_contributor[c["id"]]),
                "assignments": [
                    {"task_id": a["task_id"], "task_title": a["task_title"], "status": a["status"]}
                    for a in active_by_contributor[c["id"]]
                ],
            }
            for c in contributors
        ],
        "events": [
            {
                "id": e["id"],
                "ts": iso(e["ts"]),
                "task_id": e["task_id"],
                "task_title": e["task_title"],
                "actor": e["actor"],
                "type": e["type"],
                "message": e["message"],
            }
            for e in events
        ],
    }


def task_detail(conn: sqlite3.Connection, settings: Settings, now: float, task_id: int) -> dict[str, Any]:
    t = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if t is None:
        raise NotFound(f"Task {task_id} not found")
    contributors = conn.execute("SELECT * FROM contributors ORDER BY name").fetchall()
    names = {c["id"]: c["name"] for c in contributors}
    reqs = conn.execute("SELECT * FROM routing_requests WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
    assignments = conn.execute(
        "SELECT a.*, c.name AS contributor_name FROM assignments a JOIN contributors c ON c.id = a.contributor_id "
        "WHERE a.task_id = ? ORDER BY a.id",
        (task_id,),
    ).fetchall()
    events = conn.execute("SELECT * FROM events WHERE task_id = ? ORDER BY ts, id", (task_id,)).fetchall()
    active = next((a for a in assignments if a["status"] in ACTIVE_ASSIGNMENT), None)
    routing = (
        routing_summary([r for r in reqs if r["round"] == t["round"]], settings, now) if t["status"] == "routing" else None
    )

    loads = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT contributor_id, COUNT(*) FROM assignments "
            "WHERE status IN ('offered', 'accepted', 'in_progress') GROUP BY contributor_id"
        )
    }
    history: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for a in assignments:
        if a["status"] in ("declined", "failed"):
            history[a["contributor_id"]].append(a)
    candidates = []
    for c in contributors:
        load = loads.get(c["id"], 0)
        expertise = json.loads(c["expertise"])
        candidates.append(
            {
                "id": c["id"],
                "name": c["name"],
                "expertise": expertise,
                "available": bool(c["available"]),
                "load": load,
                "capacity": c["capacity"],
                "matches": t["expertise"] in expertise,
                "is_current": active is not None and active["contributor_id"] == c["id"],
                "warnings": assignment_warnings(t, c, load, history[c["id"]]),
            }
        )
    candidates.sort(key=lambda c: (c["is_current"], bool(c["warnings"]), not c["matches"], c["load"], c["name"]))

    return {
        "server_time": iso(now),
        "policy": policy(settings),
        "task": _task(t, active, routing),
        "requests": [
            {
                "id": r["id"],
                "round": r["round"],
                "trigger": r["trigger"],
                "status": r["status"],
                "sent_at": iso(r["sent_at"]),
                "eligible": json.loads(r["eligible"]),
                "excluded": json.loads(r["excluded"]),
                "abandoned_at": iso(r["abandoned_at"]),
                "abandon_reason": r["abandon_reason"],
                "answered_at": iso(r["answered_at"]),
                "outcome": r["outcome"],
                "outcome_contributor": (
                    {"id": r["outcome_contributor_id"], "name": names.get(r["outcome_contributor_id"])}
                    if r["outcome_contributor_id"]
                    else None
                ),
                "handling": r["handling"],
                "handling_note": r["handling_note"],
            }
            for r in reqs
        ],
        "assignments": [
            {
                "id": a["id"],
                "contributor_id": a["contributor_id"],
                "contributor_name": a["contributor_name"],
                "source": a["source"],
                "routing_request_id": a["routing_request_id"],
                "status": a["status"],
                "offered_at": iso(a["offered_at"]),
                "responded_at": iso(a["responded_at"]),
                "started_at": iso(a["started_at"]),
                "ended_at": iso(a["ended_at"]),
                "end_reason": a["end_reason"],
            }
            for a in assignments
        ],
        "events": [
            {"id": e["id"], "ts": iso(e["ts"]), "actor": e["actor"], "type": e["type"], "message": e["message"]}
            for e in events
        ],
        "candidates": candidates,
    }
