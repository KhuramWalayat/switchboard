"""Routing rounds: the routine path, unresolved requests, and answers that arrive after the fact."""

from __future__ import annotations

import pytest

from switchboard.service import Conflict
from switchboard.views import routing_summary


def test_routine_assignment_flow(w):
    tid = w.create("finance")
    assert w.task(tid)["status"] == "routing"
    [req] = w.engine.for_task(tid)
    assert {e["name"] for e in req.eligible} == {"Amara", "Dana"}

    w.clock.advance(7)
    assert w.answer(req.request_id, "Dana") == "applied"
    assert w.task(tid)["status"] == "offered"
    a = w.active(tid)
    assert a["contributor_id"] == w.id("Dana") and a["source"] == "engine"

    for action, status in [("accept", "accepted"), ("start", "in_progress"), ("complete", "completed")]:
        w.clock.advance(60)
        w.svc.contributor_action(a["id"], action)
        assert w.task(tid)["status"] == status

    assert [e["type"] for e in w.events(tid)] == [
        "task_created", "routing_started", "matched", "accepted", "started", "completed",
    ]
    assert w.request(req.request_id)["handling"] == "applied"


def test_draft_is_not_routed_until_submitted(w):
    tid = w.create("finance", submit=False)
    assert w.task(tid)["status"] == "draft" and w.engine.sent == []
    w.svc.route(tid, w.version(tid))
    assert w.task(tid)["status"] == "routing" and len(w.engine.for_task(tid)) == 1


def test_late_answer_after_manual_assignment_is_recorded_not_applied(w):
    tid = w.create("healthcare")
    [req] = w.engine.for_task(tid)
    w.clock.advance(30)
    w.svc.assign(tid, w.id("Elena"), w.version(tid))
    assert w.request(req.request_id)["status"] == "abandoned"

    w.clock.advance(15)
    assert w.answer(req.request_id, "Ben") == "ignored_late"

    task, active = w.task(tid), w.active(tid)
    assert task["status"] == "offered"
    assert active["contributor_id"] == w.id("Elena") and active["source"] == "operator"
    r = w.request(req.request_id)
    assert (r["status"], r["outcome"], r["outcome_contributor_id"], r["handling"]) == (
        "abandoned", "match", w.id("Ben"), "ignored_late",
    )
    assert w.load("Ben") == 0
    last = w.events(tid)[-1]
    assert last["type"] == "late_answer_ignored"
    assert "operator assigned Elena manually" in last["message"]


def test_overdue_then_one_automatic_retry_and_the_original_can_still_win(w):
    tid = w.create("finance")
    [r1] = w.engine.for_task(tid)

    w.clock.advance(19.9)
    w.svc.tick()
    assert len(w.engine.for_task(tid)) == 1
    assert "routing_overdue" not in [e["type"] for e in w.events(tid)]

    w.clock.advance(0.1)
    w.svc.tick()
    assert [e["type"] for e in w.events(tid)][-1] == "routing_overdue"

    w.clock.advance(5)
    w.svc.tick()
    r1_, r2 = w.engine.for_task(tid)
    assert w.request(r2.request_id)["trigger"] == "auto_retry"
    assert w.task(tid)["status"] == "routing"

    # The original request was slow, not dead: it answers first and wins.
    w.clock.advance(3)
    assert w.answer(r1.request_id, "Amara") == "applied"
    assert w.active(tid)["contributor_id"] == w.id("Amara")
    assert w.request(r2.request_id)["abandon_reason"] == f"request #{r1.request_id} answered first"

    w.clock.advance(4)
    assert w.answer(r2.request_id, "Dana") == "ignored_late"
    assert w.active(tid)["contributor_id"] == w.id("Amara")
    assert w.load("Dana") == 0


def test_only_one_automatic_retry_then_stalled(w):
    tid = w.create("finance")
    w.clock.advance(25)
    w.svc.tick()
    assert len(w.engine.for_task(tid)) == 2

    w.clock.advance(20.5)
    w.svc.tick()
    w.clock.advance(60)
    w.svc.tick()
    assert len(w.engine.for_task(tid)) == 2  # no third automatic request
    types = [e["type"] for e in w.events(tid)]
    assert types.count("routing_stalled") == 1 and types.count("auto_retry") == 1

    summary = routing_summary(
        [w.q("SELECT * FROM routing_requests WHERE id = ?", r.request_id)[0] for r in w.engine.for_task(tid)],
        w.settings,
        w.clock.now(),
    )
    assert summary["overdue"] and summary["stalled"] and summary["next_auto_retry_at"] is None
    assert w.task(tid)["status"] == "routing"  # still listening: stalled is a flag, not a state


def test_auto_retry_can_be_disabled(tmp_path):
    from conftest import make_world

    w = make_world(str(tmp_path / "x.db"), auto_retry_after=0)
    try:
        tid = w.create("finance")
        w.clock.advance(21)
        w.svc.tick()
        assert len(w.engine.for_task(tid)) == 1
        assert [e["type"] for e in w.events(tid)][-2:] == ["routing_overdue", "routing_stalled"]
    finally:
        w.db.close()


def test_first_answer_decides_even_when_it_is_no_match(w):
    tid = w.create("finance")
    w.clock.advance(25)
    w.svc.tick()
    r1, r2 = w.engine.for_task(tid)

    w.clock.advance(5)
    assert w.answer(r2.request_id, None) == "no_match"
    assert w.task(tid)["status"] == "needs_attention"
    assert "no match" in w.task(tid)["attention_reason"]

    w.clock.advance(5)
    assert w.answer(r1.request_id, "Amara") == "ignored_late"
    assert w.task(tid)["status"] == "needs_attention" and w.active(tid) is None


def test_operator_retry_adds_a_request_to_the_same_round(w):
    tid = w.create("finance")
    v = w.version(tid)
    w.clock.advance(12)
    w.svc.route(tid, v)
    r1, r2 = w.requests(tid)
    assert (r1["round"], r2["round"], r2["trigger"]) == (1, 1, "operator_retry")
    assert w.version(tid) == v  # nothing the operator decides on has changed

    assert w.answer(r2["id"], "Dana") == "applied"
    assert w.request(r1["id"])["status"] == "abandoned"


def test_stale_operator_action_is_rejected_with_an_explanation(w):
    tid = w.create("finance")
    [req] = w.engine.for_task(tid)
    seen_version = w.version(tid)

    w.clock.advance(9)
    w.answer(req.request_id, "Amara")  # engine answers while the operator is choosing someone

    with pytest.raises(Conflict) as err:
        w.svc.assign(tid, w.id("Dana"), seen_version)
    assert err.value.extra["code"] == "stale"
    assert "changed while you were deciding" in err.value.message
    assert "Engine matched Amara" in err.value.message
    assert [a["source"] for a in w.assignments(tid)] == ["engine"]


def test_engine_pick_rejected_when_contributor_filled_up_in_flight(w):
    w.svc.set_availability(w.id("Amara"), False)  # Dana (capacity 1) is the only finance contributor
    t1, t2 = w.create("finance"), w.create("finance")
    [r1], [r2] = w.engine.for_task(t1), w.engine.for_task(t2)
    assert r1.eligible == r2.eligible == [{"id": w.id("Dana"), "name": "Dana", "load": 0, "capacity": 1}]

    w.clock.advance(6)
    assert w.answer(r1.request_id, "Dana") == "applied"
    w.clock.advance(2)
    assert w.answer(r2.request_id, "Dana") == "rejected"

    t = w.task(t2)
    assert t["status"] == "needs_attention"
    assert "reached capacity (1/1) while the request was in flight" in t["attention_reason"]
    assert w.request(r2.request_id)["handling"] == "rejected"
    assert w.load("Dana") == 1


def test_engine_pick_rejected_when_contributor_went_away_in_flight(w):
    tid = w.create("healthcare")
    [req] = w.engine.for_task(tid)
    w.svc.set_availability(w.id("Ben"), False)
    assert w.answer(req.request_id, "Ben") == "rejected"
    assert "marked away while the request was in flight" in w.task(tid)["attention_reason"]


def test_no_eligible_contributors_skips_the_engine(w):
    tid = w.create("legal")
    assert w.engine.sent == []
    t = w.task(tid)
    assert t["status"] == "needs_attention"
    assert t["attention_reason"] == "No eligible contributor for Legal: Farid (away)"


def test_stop_routing_then_retry_ignores_answers_from_the_old_round(w):
    tid = w.create("finance")
    [r1] = w.engine.for_task(tid)
    w.svc.stop_routing(tid, w.version(tid))
    assert w.task(tid)["status"] == "needs_attention"

    w.svc.route(tid, w.version(tid))
    r2 = w.engine.for_task(tid)[-1]
    assert w.task(tid)["round"] == 2

    # Round 1's request answers while round 2 is live: it must not be applied.
    assert w.answer(r1.request_id, "Amara") == "ignored_late"
    assert w.task(tid)["status"] == "routing"
    assert w.answer(r2.request_id, "Dana") == "applied"
    assert w.active(tid)["contributor_id"] == w.id("Dana")


def test_cancel_abandons_open_requests_and_ignores_late_answers(w):
    tid = w.create("finance")
    [req] = w.engine.for_task(tid)
    w.svc.cancel(tid, w.version(tid), "client withdrew the request")
    assert w.task(tid)["status"] == "cancelled"
    assert w.answer(req.request_id, "Amara") == "ignored_late"
    assert w.active(tid) is None


def test_duplicate_and_unknown_answers_are_ignored(w):
    tid = w.create("finance")
    [req] = w.engine.for_task(tid)
    assert w.answer(req.request_id, "Amara") == "applied"
    before = w.events(tid)
    assert w.answer(req.request_id, "Dana") == "duplicate"
    assert w.answer(9999, "Dana") == "unknown"
    assert w.events(tid) == before
    assert w.active(tid)["contributor_id"] == w.id("Amara")
