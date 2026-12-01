"""The task-routing state machine.

Every public method is one database transaction: it re-reads the task, checks that the action is
still valid, writes the change and the event that explains it, and only then (after commit) sends
any new routing requests to the engine. Engine answers, the background supervisor and operator
actions all go through these methods, so concurrent activity always resolves to one recorded
outcome.

Core rules (see docs/DESIGN.md):
* A routing *round* is one effort to find an assignee; it may contain several engine requests.
* The first answer in the active round decides the round. Requests still open when a round ends
  are abandoned; if they answer later, the answer is recorded but never applied.
* We never cancel an engine request (the engine can't be cancelled); we only stop listening.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from .catalog import AREAS, PRIORITIES, SCENARIO_KEYS
from .clock import Clock
from .config import Settings
from .db import Database

log = logging.getLogger(__name__)

ACTIVE_ASSIGNMENT = ("offered", "accepted", "in_progress")
TERMINAL_TASK = ("completed", "cancelled")


# --------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------
class DomainError(Exception):
    status_code = 400

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra


class NotFound(DomainError):
    status_code = 404


class Conflict(DomainError):
    """The action was based on a state that no longer holds (or isn't allowed in the current one)."""

    status_code = 409


class InvalidInput(DomainError):
    status_code = 422


# --------------------------------------------------------------------------------------------
# Engine boundary
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class EngineRequest:
    request_id: int
    task_id: int
    title: str
    expertise: str
    priority: str
    scenario: str
    task_attempt: int  # 1-based: how many requests have ever been sent for this task
    eligible: list[dict[str, Any]]


class EngineGateway(Protocol):
    def submit(self, request: EngineRequest) -> None: ...


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------
def fmt_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 10:
        return f"{seconds:.1f}s"
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, secs = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def fmt_window(lo: float, hi: float) -> str:
    def n(x: float) -> str:
        return f"{x:g}" if x < 10 else f"{x:.0f}"

    return f"{n(lo)}–{n(hi)}s"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def describe_snapshot(eligible: list[dict[str, Any]], excluded: list[dict[str, Any]]) -> str:
    parts = ["Eligible: " + ", ".join(f"{e['name']} ({e['load']}/{e['capacity']})" for e in eligible)]
    if excluded:
        parts.append("excluded: " + ", ".join(f"{e['name']} ({e['reason']})" for e in excluded))
    return "; ".join(parts) + "."


def assignment_warnings(
    task: sqlite3.Row, contributor: sqlite3.Row, load: int, history: list[sqlite3.Row]
) -> list[str]:
    """What an operator should know before assigning this contributor by hand."""
    warnings = []
    if task["expertise"] not in json.loads(contributor["expertise"]):
        warnings.append(f"no {AREAS[task['expertise']]} expertise")
    if not contributor["available"]:
        warnings.append("marked away")
    if load >= contributor["capacity"]:
        warnings.append(f"at capacity ({load}/{contributor['capacity']})")
    for h in history:
        if h["status"] in ("declined", "failed"):
            warnings.append(f"{h['status']} this task earlier" + (f" ({h['end_reason']})" if h["end_reason"] else ""))
    return warnings


# --------------------------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------------------------
class RoutingService:
    def __init__(self, db: Database, clock: Clock, settings: Settings, engine: EngineGateway) -> None:
        self.db = db
        self.clock = clock
        self.settings = settings
        self.engine = engine

    # ---- plumbing ------------------------------------------------------------------------
    @contextmanager
    def _tx(self) -> Iterator[tuple[sqlite3.Connection, list[EngineRequest]]]:
        outbox: list[EngineRequest] = []
        with self.db.write() as conn:
            yield conn, outbox
        # Requests are recorded before they are sent. If sending fails (or the process dies right
        # here) the request simply never answers, a case the retry policy already covers.
        for request in outbox:
            try:
                self.engine.submit(request)
            except Exception:  # pragma: no cover - defensive
                log.exception("could not submit routing request %s", request.request_id)

    @staticmethod
    def _event(
        conn: sqlite3.Connection, now: float, task_id: int | None, actor: str, type_: str, message: str, **data: Any
    ) -> None:
        conn.execute(
            "INSERT INTO events (ts, task_id, actor, type, message, data) VALUES (?, ?, ?, ?, ?, ?)",
            (now, task_id, actor, type_, message, json.dumps(data) if data else None),
        )

    @staticmethod
    def _task(conn: sqlite3.Connection, task_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFound(f"Task {task_id} not found")
        return row

    @staticmethod
    def _contributor(conn: sqlite3.Connection, contributor_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM contributors WHERE id = ?", (contributor_id,)).fetchone()
        if row is None:
            raise NotFound(f"Contributor {contributor_id} not found")
        return row

    @staticmethod
    def _active_assignment(conn: sqlite3.Connection, task_id: int) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT a.*, c.name AS contributor_name FROM assignments a "
            "JOIN contributors c ON c.id = a.contributor_id "
            "WHERE a.task_id = ? AND a.status IN ('offered', 'accepted', 'in_progress')",
            (task_id,),
        ).fetchone()

    @staticmethod
    def _load(conn: sqlite3.Connection, contributor_id: int) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM assignments WHERE contributor_id = ? "
            "AND status IN ('offered', 'accepted', 'in_progress')",
            (contributor_id,),
        ).fetchone()[0]

    @staticmethod
    def _history_with(conn: sqlite3.Connection, task_id: int, contributor_id: int) -> list[sqlite3.Row]:
        return conn.execute(
            "SELECT status, end_reason FROM assignments WHERE task_id = ? AND contributor_id = ? "
            "AND status IN ('declined', 'failed') ORDER BY id",
            (task_id, contributor_id),
        ).fetchall()

    def _check_version(self, conn: sqlite3.Connection, task: sqlite3.Row, expected_version: int | None) -> None:
        if expected_version is None or task["version"] == expected_version:
            return
        last = conn.execute(
            "SELECT message FROM events WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task["id"],)
        ).fetchone()
        latest = f" Latest: {last['message']}" if last else ""
        raise Conflict(
            f"Not applied: the task changed while you were deciding.{latest}",
            code="stale",
            current_version=task["version"],
            current_status=task["status"],
        )

    @staticmethod
    def _set_status(
        conn: sqlite3.Connection,
        task_id: int,
        now: float,
        status: str,
        attention_reason: str | None = None,
        **fields: Any,
    ) -> None:
        sets = ["status = ?", "attention_reason = ?", "version = version + 1", "updated_at = ?"]
        params: list[Any] = [status, attention_reason, now]
        for column, value in fields.items():
            sets.append(f"{column} = ?")
            params.append(value)
        conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", (*params, task_id))

    @staticmethod
    def _abandon_open(conn: sqlite3.Connection, task_id: int, now: float, reason: str) -> list[int]:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM routing_requests WHERE task_id = ? AND status = 'pending' ORDER BY id", (task_id,)
            )
        ]
        if ids:
            conn.execute(
                "UPDATE routing_requests SET status = 'abandoned', abandoned_at = ?, abandon_reason = ? "
                "WHERE task_id = ? AND status = 'pending'",
                (now, reason, task_id),
            )
        return ids

    @staticmethod
    def _abandon_note(ids: list[int]) -> str:
        if not ids:
            return ""
        refs = ", ".join(f"#{i}" for i in ids)
        return f" Open request {refs} abandoned" if len(ids) == 1 else f" Open requests {refs} abandoned"

    @staticmethod
    def _end_assignment(conn: sqlite3.Connection, assignment_id: int, now: float, status: str, reason: str) -> None:
        conn.execute(
            "UPDATE assignments SET status = ?, ended_at = ?, end_reason = ? WHERE id = ?",
            (status, now, reason, assignment_id),
        )

    # ---- eligibility ---------------------------------------------------------------------
    def _eligibility(
        self, conn: sqlite3.Connection, task: sqlite3.Row
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Who the engine may pick: matching expertise, available, and not already declined/failed."""
        loads = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT contributor_id, COUNT(*) FROM assignments "
                "WHERE status IN ('offered', 'accepted', 'in_progress') GROUP BY contributor_id"
            )
        }
        history: dict[int, sqlite3.Row] = {}
        for row in conn.execute(
            "SELECT contributor_id, status, end_reason FROM assignments "
            "WHERE task_id = ? AND status IN ('declined', 'failed') ORDER BY id",
            (task["id"],),
        ):
            history[row["contributor_id"]] = row
        eligible: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for c in conn.execute("SELECT * FROM contributors ORDER BY id"):
            if task["expertise"] not in json.loads(c["expertise"]):
                continue
            entry = {"id": c["id"], "name": c["name"]}
            if c["id"] in history:
                h = history[c["id"]]
                reason = f"{h['status']} this task" + (f": {h['end_reason']}" if h["end_reason"] else "")
                excluded.append({**entry, "reason": reason})
            elif not c["available"]:
                excluded.append({**entry, "reason": "away"})
            else:
                eligible.append({**entry, "load": loads.get(c["id"], 0), "capacity": c["capacity"]})
        return eligible, excluded

    @staticmethod
    def _no_eligible_reason(task: sqlite3.Row, excluded: list[dict[str, Any]]) -> str:
        area = AREAS[task["expertise"]]
        if not excluded:
            return f"No contributor has {area} expertise"
        who = ", ".join(f"{e['name']} ({e['reason']})" for e in excluded)
        return f"No eligible contributor for {area}: {who}"

    def _insert_request(
        self,
        conn: sqlite3.Connection,
        outbox: list[EngineRequest],
        task: sqlite3.Row,
        round_no: int,
        trigger: str,
        now: float,
        eligible: list[dict[str, Any]],
        excluded: list[dict[str, Any]],
    ) -> int:
        cur = conn.execute(
            "INSERT INTO routing_requests (task_id, round, trigger, status, sent_at, eligible, excluded) "
            "VALUES (?, ?, ?, 'pending', ?, ?, ?)",
            (task["id"], round_no, trigger, now, json.dumps(eligible), json.dumps(excluded)),
        )
        request_id = int(cur.lastrowid)
        attempt = conn.execute("SELECT COUNT(*) FROM routing_requests WHERE task_id = ?", (task["id"],)).fetchone()[0]
        outbox.append(
            EngineRequest(
                request_id=request_id,
                task_id=task["id"],
                title=task["title"],
                expertise=task["expertise"],
                priority=task["priority"],
                scenario=task["scenario"],
                task_attempt=attempt,
                eligible=eligible,
            )
        )
        return request_id

    def _open_round(
        self, conn: sqlite3.Connection, outbox: list[EngineRequest], task: sqlite3.Row, now: float, actor: str, how: str
    ) -> None:
        """Start a new routing round for a task that is in draft or needs_attention."""
        new_round = task["round"] + 1
        eligible, excluded = self._eligibility(conn, task)
        if not eligible:
            # The engine could only answer "no match", so don't make anyone wait for it.
            reason = self._no_eligible_reason(task, excluded)
            self._set_status(conn, task["id"], now, "needs_attention", reason, round=new_round)
            self._event(
                conn, now, task["id"], actor, "routing_skipped",
                f"{how}, but nothing was sent to the engine. {reason}.",
                round=new_round, excluded=excluded,
            )
            return
        self._set_status(
            conn, task["id"], now, "routing", None, round=new_round, round_overdue_noted=0, round_stalled_noted=0
        )
        request_id = self._insert_request(conn, outbox, task, new_round, "submit", now, eligible, excluded)
        self._event(
            conn, now, task["id"], actor, "routing_started",
            f"{how}: round {new_round} started, request #{request_id} sent to the engine. "
            f"{describe_snapshot(eligible, excluded)}",
            round=new_round, request_id=request_id, eligible=eligible, excluded=excluded,
        )

    def _hedge(
        self, conn: sqlite3.Connection, outbox: list[EngineRequest], task: sqlite3.Row, now: float, trigger: str
    ) -> int | None:
        """Add one more request to the active round. Returns None if the round had to end instead."""
        eligible, excluded = self._eligibility(conn, task)
        if not eligible:
            reason = self._no_eligible_reason(task, excluded)
            abandoned = self._abandon_open(conn, task["id"], now, "routing ended: no eligible contributors left")
            self._set_status(conn, task["id"], now, "needs_attention", reason)
            self._event(
                conn, now, task["id"], "system", "routing_ended",
                f"Routing stopped: no eligible contributors are left to ask. {reason}."
                f"{self._abandon_note(abandoned)}; a late answer will be recorded, not applied.",
            )
            return None
        return self._insert_request(conn, outbox, task, task["round"], trigger, now, eligible, excluded)

    # ---- operator actions ----------------------------------------------------------------
    def create_task(
        self,
        *,
        title: str,
        expertise: str,
        priority: str = "normal",
        description: str = "",
        scenario: str = "random",
        submit: bool = True,
    ) -> int:
        title = title.strip()
        if not title:
            raise InvalidInput("Title is required")
        if expertise not in AREAS:
            raise InvalidInput(f"Unknown expertise area: {expertise}")
        if priority not in PRIORITIES:
            raise InvalidInput(f"Unknown priority: {priority}")
        if scenario not in SCENARIO_KEYS:
            raise InvalidInput(f"Unknown scenario: {scenario}")
        now = self.clock.now()
        with self._tx() as (conn, outbox):
            cur = conn.execute(
                "INSERT INTO tasks (title, description, expertise, priority, status, scenario, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'draft', ?, ?, ?)",
                (title, description.strip(), expertise, priority, scenario, now, now),
            )
            task_id = int(cur.lastrowid)
            self._event(
                conn, now, task_id, "operator", "task_created",
                f"Task created: {PRIORITIES[priority]} priority, needs {AREAS[expertise]}.",
                scenario=scenario,
            )
            if submit:
                self._open_round(conn, outbox, self._task(conn, task_id), now, "operator", "Submitted for routing")
        return task_id

    def route(self, task_id: int, expected_version: int | None) -> None:
        """Submit a draft, start a fresh round after a dead end, or add a request to a pending round."""
        now = self.clock.now()
        with self._tx() as (conn, outbox):
            task = self._task(conn, task_id)
            self._check_version(conn, task, expected_version)
            status = task["status"]
            if status in ("draft", "needs_attention"):
                how = "Submitted for routing" if status == "draft" else "Operator retried routing"
                self._open_round(conn, outbox, task, now, "operator", how)
            elif status == "routing":
                still_open = [
                    r[0]
                    for r in conn.execute(
                        "SELECT id FROM routing_requests WHERE task_id = ? AND status = 'pending' ORDER BY id",
                        (task_id,),
                    )
                ]
                request_id = self._hedge(conn, outbox, task, now, "operator_retry")
                if request_id is not None:
                    refs = ", ".join(f"#{i}" for i in still_open)
                    self._event(
                        conn, now, task_id, "operator", "routing_retry",
                        f"Operator sent another request (#{request_id}). {refs} still open; "
                        "whichever answers first is used.",
                        request_id=request_id,
                    )
            else:
                raise Conflict(f"Can't route a task that is {status.replace('_', ' ')}.", code="invalid_state")

    def assign(self, task_id: int, contributor_id: int, expected_version: int | None) -> int:
        """Operator picks the contributor. Ends any routing round and replaces any active assignment."""
        now = self.clock.now()
        with self._tx() as (conn, _):
            task = self._task(conn, task_id)
            self._check_version(conn, task, expected_version)
            if task["status"] in TERMINAL_TASK:
                raise Conflict(f"Task is {task['status']}.", code="invalid_state")
            contributor = self._contributor(conn, contributor_id)
            name = contributor["name"]
            active = self._active_assignment(conn, task_id)
            if active is not None and active["contributor_id"] == contributor_id:
                raise Conflict(f"{name} already holds this task.", code="invalid_state")
            warnings = assignment_warnings(
                task, contributor, self._load(conn, contributor_id), self._history_with(conn, task_id, contributor_id)
            )
            notes = []
            if task["status"] == "routing":
                abandoned = self._abandon_open(conn, task_id, now, f"operator assigned {name} manually")
                notes.append(
                    f"Routing round {task['round']} ended.{self._abandon_note(abandoned)}; "
                    "a late answer will be recorded, not applied."
                )
            if active is not None:
                self._end_assignment(conn, active["id"], now, "withdrawn", f"reassigned to {name} by operator")
                notes.append(f"Assignment withdrawn from {active['contributor_name']}.")
            cur = conn.execute(
                "INSERT INTO assignments (task_id, contributor_id, source, status, offered_at) "
                "VALUES (?, ?, 'operator', 'offered', ?)",
                (task_id, contributor_id, now),
            )
            assignment_id = int(cur.lastrowid)
            self._set_status(conn, task_id, now, "offered", None)
            message = f"Operator assigned {name} manually; offer sent."
            if warnings:
                message += f" Assigned despite: {'; '.join(warnings)}."
            if notes:
                message += " " + " ".join(notes)
            self._event(
                conn, now, task_id, "operator", "manual_assignment", message,
                assignment_id=assignment_id, contributor_id=contributor_id, warnings=warnings,
            )
            return assignment_id

    def stop_routing(self, task_id: int, expected_version: int | None) -> None:
        now = self.clock.now()
        with self._tx() as (conn, _):
            task = self._task(conn, task_id)
            self._check_version(conn, task, expected_version)
            if task["status"] != "routing":
                raise Conflict("Task isn't routing.", code="invalid_state")
            abandoned = self._abandon_open(conn, task_id, now, "operator stopped routing")
            self._set_status(conn, task_id, now, "needs_attention", "Routing stopped by operator")
            self._event(
                conn, now, task_id, "operator", "routing_stopped",
                f"Operator stopped routing (round {task['round']}).{self._abandon_note(abandoned)}; "
                "a late answer will be recorded, not applied.",
            )

    def withdraw(self, task_id: int, expected_version: int | None, reason: str | None = None) -> None:
        now = self.clock.now()
        with self._tx() as (conn, _):
            task = self._task(conn, task_id)
            self._check_version(conn, task, expected_version)
            active = self._active_assignment(conn, task_id)
            if active is None:
                raise Conflict("There is no active assignment to withdraw.", code="invalid_state")
            name = active["contributor_name"]
            self._end_assignment(conn, active["id"], now, "withdrawn", reason or "withdrawn by operator")
            attention = f"Operator withdrew the assignment from {name}" + (f": {reason}" if reason else "")
            self._set_status(conn, task_id, now, "needs_attention", attention)
            self._event(
                conn, now, task_id, "operator", "withdrawn",
                f"{attention} (was {active['status'].replace('_', ' ')}).",
                assignment_id=active["id"],
            )

    def cancel(self, task_id: int, expected_version: int | None, reason: str | None = None) -> None:
        now = self.clock.now()
        with self._tx() as (conn, _):
            task = self._task(conn, task_id)
            self._check_version(conn, task, expected_version)
            if task["status"] in TERMINAL_TASK:
                raise Conflict(f"Task is already {task['status']}.", code="invalid_state")
            notes = []
            abandoned = self._abandon_open(conn, task_id, now, "task cancelled")
            if abandoned:
                notes.append(self._abandon_note(abandoned).strip() + "; a late answer will be recorded, not applied.")
            active = self._active_assignment(conn, task_id)
            if active is not None:
                self._end_assignment(conn, active["id"], now, "withdrawn", "task cancelled")
                notes.append(f"Assignment withdrawn from {active['contributor_name']}.")
            self._set_status(conn, task_id, now, "cancelled", None)
            message = "Task cancelled" + (f": {reason}." if reason else ".")
            self._event(conn, now, task_id, "operator", "cancelled", " ".join([message, *notes]))

    def set_priority(self, task_id: int, priority: str) -> None:
        if priority not in PRIORITIES:
            raise InvalidInput(f"Unknown priority: {priority}")
        now = self.clock.now()
        with self._tx() as (conn, _):
            task = self._task(conn, task_id)
            if task["status"] in TERMINAL_TASK:
                raise Conflict(f"Task is {task['status']}.", code="invalid_state")
            if task["priority"] == priority:
                return
            conn.execute("UPDATE tasks SET priority = ?, updated_at = ? WHERE id = ?", (priority, now, task_id))
            self._event(
                conn, now, task_id, "operator", "priority_changed",
                f"Priority changed from {PRIORITIES[task['priority']]} to {PRIORITIES[priority]}.",
            )

    def set_availability(self, contributor_id: int, available: bool) -> None:
        now = self.clock.now()
        with self._tx() as (conn, _):
            c = self._contributor(conn, contributor_id)
            if bool(c["available"]) == available:
                return
            conn.execute("UPDATE contributors SET available = ? WHERE id = ?", (int(available), contributor_id))
            message = f"Operator marked {c['name']} {'available' if available else 'away'}."
            load = self._load(conn, contributor_id)
            if not available and load:
                message += f" They still hold {plural(load, 'active assignment')}."
            self._event(conn, now, None, "operator", "availability_changed", message, contributor_id=contributor_id)

    # ---- simulated contributor responses -------------------------------------------------
    _TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
        "accept": (("offered",), "accepted"),
        "decline": (("offered",), "declined"),
        "fail": (("offered", "accepted"), "failed"),
        "start": (("accepted",), "in_progress"),
        "complete": (("in_progress",), "completed"),
    }

    def contributor_action(self, assignment_id: int, action: str, reason: str | None = None) -> None:
        if action not in self._TRANSITIONS:
            raise InvalidInput(f"Unknown action: {action}")
        allowed, new_status = self._TRANSITIONS[action]
        reason = (reason or "").strip() or None
        now = self.clock.now()
        rejected: str | None = None
        with self._tx() as (conn, _):
            a = conn.execute(
                "SELECT a.*, c.name AS contributor_name FROM assignments a "
                "JOIN contributors c ON c.id = a.contributor_id WHERE a.id = ?",
                (assignment_id,),
            ).fetchone()
            if a is None:
                raise NotFound(f"Assignment {assignment_id} not found")
            name, task_id = a["contributor_name"], a["task_id"]
            if a["status"] not in allowed:
                # A contributor acting on a stale offer is a real-world event worth keeping in the history.
                state = a["status"].replace("_", " ")
                rejected = f"{name} tried to {action}, but the assignment was already {state}" + (
                    f" ({a['end_reason']})" if a["end_reason"] else ""
                ) + ". Nothing changed."
                self._event(
                    conn, now, task_id, "contributor", "contributor_action_rejected", rejected,
                    assignment_id=assignment_id, action=action,
                )
            elif action == "accept":
                conn.execute(
                    "UPDATE assignments SET status = 'accepted', responded_at = ? WHERE id = ?", (now, assignment_id)
                )
                self._set_status(conn, task_id, now, "accepted", None)
                self._event(
                    conn, now, task_id, "contributor", "accepted",
                    f"{name} accepted after {fmt_duration(now - a['offered_at'])}. Routing for this task is complete.",
                    assignment_id=assignment_id,
                )
            elif action == "decline":
                conn.execute(
                    "UPDATE assignments SET status = 'declined', responded_at = ?, ended_at = ?, end_reason = ? "
                    "WHERE id = ?",
                    (now, now, reason, assignment_id),
                )
                attention = f"{name} declined" + (f": {reason}" if reason else "")
                self._set_status(conn, task_id, now, "needs_attention", attention)
                self._event(
                    conn, now, task_id, "contributor", "declined",
                    f"{attention}. {name} won't be offered this task again by routing.",
                    assignment_id=assignment_id,
                )
            elif action == "fail":
                reason = reason or "unspecified"
                was = a["status"]
                conn.execute(
                    "UPDATE assignments SET status = 'failed', ended_at = ?, end_reason = ? WHERE id = ?",
                    (now, reason, assignment_id),
                )
                stage = "after accepting, before starting" if was == "accepted" else "before responding"
                attention = f"Assignment to {name} failed {stage}: {reason}"
                self._set_status(conn, task_id, now, "needs_attention", attention)
                self._event(
                    conn, now, task_id, "contributor", "failed",
                    f"{attention}. {name} won't be offered this task again by routing.",
                    assignment_id=assignment_id,
                )
            elif action == "start":
                conn.execute(
                    "UPDATE assignments SET status = 'in_progress', started_at = ? WHERE id = ?", (now, assignment_id)
                )
                self._set_status(conn, task_id, now, "in_progress", None)
                self._event(conn, now, task_id, "contributor", "started", f"{name} started work.",
                            assignment_id=assignment_id)
            elif action == "complete":
                conn.execute(
                    "UPDATE assignments SET status = 'completed', ended_at = ? WHERE id = ?", (now, assignment_id)
                )
                self._set_status(conn, task_id, now, "completed", None)
                self._event(conn, now, task_id, "contributor", "completed", f"{name} completed the task.",
                            assignment_id=assignment_id)
            else:  # pragma: no cover
                raise AssertionError(new_status)
        if rejected:
            raise Conflict(rejected, code="invalid_state")

    # ---- engine answers ------------------------------------------------------------------
    def _pick_problem(self, conn: sqlite3.Connection, task: sqlite3.Row, c: sqlite3.Row) -> str | None:
        """Re-check the engine's pick against *current* state: it chose from a snapshot."""
        if task["expertise"] not in json.loads(c["expertise"]):
            return f"who has no {AREAS[task['expertise']]} expertise"
        history = self._history_with(conn, task["id"], c["id"])
        if history:
            return f"who already {history[-1]['status']} this task"
        if not c["available"]:
            return "who was marked away while the request was in flight"
        load = self._load(conn, c["id"])
        if load >= c["capacity"]:
            return f"who reached capacity ({load}/{c['capacity']}) while the request was in flight"
        return None

    def handle_engine_answer(self, request_id: int, outcome: str, contributor_id: int | None) -> str:
        """Apply, or record and ignore, an answer from the engine. Idempotent per request."""
        if outcome not in ("match", "no_match"):
            raise InvalidInput(f"Unknown outcome: {outcome}")
        now = self.clock.now()
        with self._tx() as (conn, _):
            req = conn.execute("SELECT * FROM routing_requests WHERE id = ?", (request_id,)).fetchone()
            if req is None:
                log.warning("answer for unknown routing request %s ignored", request_id)
                return "unknown"
            if req["answered_at"] is not None:
                log.info("duplicate answer for routing request %s ignored", request_id)
                return "duplicate"
            task = self._task(conn, req["task_id"])
            contributor = self._contributor(conn, contributor_id) if outcome == "match" and contributor_id else None
            if outcome == "match" and contributor is None:
                outcome = "no_match"
            waited = fmt_duration(now - req["sent_at"])
            said = f"suggested {contributor['name']}" if contributor is not None else "found no match"

            live = req["status"] == "pending" and task["status"] == "routing" and req["round"] == task["round"]
            if not live:
                why = req["abandon_reason"] or f"the task is {task['status'].replace('_', ' ')}"
                ago = f" {fmt_duration(now - req['abandoned_at'])} earlier" if req["abandoned_at"] else ""
                note = f"Ignored: the request was abandoned{ago} ({why})."
                conn.execute(
                    "UPDATE routing_requests SET answered_at = ?, outcome = ?, outcome_contributor_id = ?, "
                    "handling = 'ignored_late', handling_note = ?, status = 'abandoned', "
                    "abandoned_at = COALESCE(abandoned_at, ?), abandon_reason = COALESCE(abandon_reason, ?) "
                    "WHERE id = ?",
                    (now, outcome, contributor_id if contributor is not None else None, note, now, why, request_id),
                )
                self._event(
                    conn, now, task["id"], "engine", "late_answer_ignored",
                    f"Late answer to request #{request_id} after {waited}: the engine {said}. Not applied, because "
                    f"the request was abandoned{ago} ({why}).",
                    request_id=request_id, outcome=outcome, contributor_id=contributor_id,
                )
                return "ignored_late"

            # The first answer in the active round decides the round.
            conn.execute(
                "UPDATE routing_requests SET status = 'answered', answered_at = ?, outcome = ?, "
                "outcome_contributor_id = ? WHERE id = ?",
                (now, outcome, contributor_id if contributor is not None else None, request_id),
            )
            others = self._abandon_open(conn, task["id"], now, f"request #{request_id} answered first")
            others_note = self._abandon_note(others) + ("; it may still answer." if len(others) == 1 else "; they may still answer.") if others else ""

            def handled(handling: str, note: str) -> None:
                conn.execute(
                    "UPDATE routing_requests SET handling = ?, handling_note = ? WHERE id = ?",
                    (handling, note, request_id),
                )

            if contributor is None:
                reason = f"Engine found no match (request #{request_id}, after {waited})"
                handled("applied", "No free eligible contributor.")
                self._set_status(conn, task["id"], now, "needs_attention", reason)
                self._event(conn, now, task["id"], "engine", "no_match", f"{reason}.{others_note}",
                            request_id=request_id)
                return "no_match"

            problem = self._pick_problem(conn, task, contributor)
            if problem is not None:
                reason = f"Engine picked {contributor['name']}, {problem}"
                handled("rejected", f"{contributor['name']} {problem.removeprefix('who ')}.")
                self._set_status(conn, task["id"], now, "needs_attention", reason)
                self._event(
                    conn, now, task["id"], "engine", "pick_rejected",
                    f"Request #{request_id} answered after {waited}. {reason}, so it wasn't applied.{others_note}",
                    request_id=request_id, contributor_id=contributor_id,
                )
                return "rejected"

            cur = conn.execute(
                "INSERT INTO assignments (task_id, contributor_id, source, routing_request_id, status, offered_at) "
                "VALUES (?, ?, 'engine', ?, 'offered', ?)",
                (task["id"], contributor_id, request_id, now),
            )
            handled("applied", f"Offered to {contributor['name']}.")
            self._set_status(conn, task["id"], now, "offered", None)
            self._event(
                conn, now, task["id"], "engine", "matched",
                f"Engine matched {contributor['name']} after {waited} (request #{request_id}); offer sent.{others_note}",
                request_id=request_id, contributor_id=contributor_id, assignment_id=int(cur.lastrowid),
            )
            return "applied"

    # ---- time-driven policy --------------------------------------------------------------
    def tick(self) -> None:
        """Run the unresolved-routing policy: note overdue rounds, send automatic retries, flag stalls."""
        s = self.settings
        now = self.clock.now()
        with self._tx() as (conn, outbox):
            for task in conn.execute("SELECT * FROM tasks WHERE status = 'routing'").fetchall():
                reqs = conn.execute(
                    "SELECT * FROM routing_requests WHERE task_id = ? AND round = ? ORDER BY id",
                    (task["id"], task["round"]),
                ).fetchall()
                pending = [r for r in reqs if r["status"] == "pending"]
                if not pending:  # pragma: no cover - invariant: a routing task always has an open request
                    log.error("task %s is routing with no open request", task["id"])
                    continue
                first_sent = min(r["sent_at"] for r in reqs)
                latest = max(reqs, key=lambda r: (r["sent_at"], r["id"]))
                auto_used = sum(1 for r in reqs if r["trigger"] == "auto_retry")
                retry_left = s.auto_retry_after > 0 and auto_used < s.auto_retry_max

                if not task["round_overdue_noted"] and now - first_sent >= s.expected_window:
                    conn.execute("UPDATE tasks SET round_overdue_noted = 1 WHERE id = ?", (task["id"],))
                    self._event(
                        conn, now, task["id"], "system", "routing_overdue",
                        f"No answer after {fmt_duration(now - first_sent)}, longer than the engine's usual "
                        f"{fmt_window(s.engine_min_delay, s.engine_max_delay)}. Still waiting: "
                        "it may be slow, or it may never answer.",
                    )

                if retry_left and now - latest["sent_at"] >= s.auto_retry_after:
                    request_id = self._hedge(conn, outbox, task, now, "auto_retry")
                    if request_id is not None:
                        refs = ", ".join(f"#{r['id']}" for r in pending)
                        self._event(
                            conn, now, task["id"], "system", "auto_retry",
                            f"No answer {fmt_duration(now - latest['sent_at'])} after request #{latest['id']}, so "
                            f"request #{request_id} was sent automatically. {refs} still open; whichever answers "
                            "first is used.",
                            request_id=request_id,
                        )
                    continue

                if not retry_left and not task["round_stalled_noted"] and now - latest["sent_at"] >= s.expected_window:
                    conn.execute("UPDATE tasks SET round_stalled_noted = 1 WHERE id = ?", (task["id"],))
                    self._event(
                        conn, now, task["id"], "system", "routing_stalled",
                        f"Stalled: no answer from {plural(len(pending), 'open request')} "
                        f"(oldest {fmt_duration(now - first_sent)}) and no automatic retries left. "
                        "Operator decision needed.",
                    )

    # ---- lifecycle ------------------------------------------------------------------------
    def record_startup(self, answers_due: int) -> None:
        """Note a (re)start in the history, so a pause in activity is explainable later."""
        now = self.clock.now()
        with self._tx() as (conn, _):
            previous = conn.execute("SELECT value FROM meta WHERE key = 'server_started_at'").fetchone()
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('server_started_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (repr(now),),
            )
            pending = conn.execute(
                "SELECT task_id, GROUP_CONCAT('#' || id, ', ') AS refs FROM routing_requests "
                "WHERE status = 'pending' GROUP BY task_id"
            ).fetchall()
            offers = conn.execute("SELECT COUNT(*) FROM assignments WHERE status = 'offered'").fetchone()[0]
            if previous is None:
                self._event(conn, now, None, "system", "server_started", "Server started.")
                return
            open_count = sum(len(r["refs"].split(", ")) for r in pending)
            message = (
                f"Server restarted. Kept {plural(open_count, 'open routing request')} and "
                f"{plural(offers, 'offer')} awaiting a response."
            )
            if answers_due:
                message += f" {plural(answers_due, 'engine answer')} came due while the server was down and will be delivered now."
            self._event(conn, now, None, "system", "server_restarted", message)
            for row in pending:
                self._event(
                    conn, now, row["task_id"], "system", "server_restarted",
                    f"Server restarted while this task was routing. Request {row['refs']} kept open: the engine "
                    "may still answer, and the retry policy continues from the original send times.",
                )
