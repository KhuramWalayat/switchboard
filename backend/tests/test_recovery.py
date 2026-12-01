"""Declines, failures before work begins, and operator interventions on assignments."""

from __future__ import annotations

import pytest

from switchboard.service import Conflict


def offered_to(w, expertise: str, name: str) -> tuple[int, int]:
    tid = w.create(expertise)
    w.clock.advance(6)
    assert w.answer(w.engine.for_task(tid)[-1].request_id, name) == "applied"
    return tid, w.active(tid)["id"]


def test_decline_needs_operator_and_reroute_excludes_the_decliner(w):
    tid, aid = offered_to(w, "healthcare", "Ben")
    w.clock.advance(30)
    w.svc.contributor_action(aid, "decline", "on leave this week")

    t = w.task(tid)
    assert t["status"] == "needs_attention"
    assert t["attention_reason"] == "Ben declined: on leave this week"
    assert w.engine.for_task(tid)[-1].request_id == w.requests(tid)[-1]["id"]  # nothing re-sent automatically

    w.svc.route(tid, w.version(tid))
    retry = w.engine.for_task(tid)[-1]
    assert [e["name"] for e in retry.eligible] == ["Elena"]
    assert w.requests(tid)[-1]["round"] == 2
    excluded = w.q("SELECT excluded FROM routing_requests WHERE id = ?", retry.request_id)[0]["excluded"]
    assert "declined this task: on leave this week" in excluded


def test_failure_after_accepting_but_before_starting(w):
    tid, aid = offered_to(w, "finance", "Dana")
    w.svc.contributor_action(aid, "accept")
    w.svc.contributor_action(aid, "fail", "no-show at kick-off")
    t = w.task(tid)
    assert t["status"] == "needs_attention"
    assert t["attention_reason"] == "Assignment to Dana failed after accepting, before starting: no-show at kick-off"
    assert w.assignments(tid)[-1]["status"] == "failed"
    assert w.load("Dana") == 0


def test_contributor_cannot_accept_a_withdrawn_offer(w):
    tid, aid = offered_to(w, "finance", "Dana")
    w.svc.withdraw(tid, w.version(tid), "client changed scope")
    with pytest.raises(Conflict) as err:
        w.svc.contributor_action(aid, "accept")
    assert "already withdrawn" in err.value.message
    assert w.task(tid)["status"] == "needs_attention"
    assert w.events(tid)[-1]["type"] == "contributor_action_rejected"  # kept in the history


def test_manual_reassignment_replaces_the_active_assignment_with_warnings(w):
    tid, aid = offered_to(w, "finance", "Dana")
    w.svc.assign(tid, w.id("Farid"), w.version(tid))
    old, new = w.assignments(tid)
    assert (old["status"], old["end_reason"]) == ("withdrawn", "reassigned to Farid by operator")
    assert (new["status"], new["source"], new["contributor_id"]) == ("offered", "operator", w.id("Farid"))
    message = w.events(tid)[-1]["message"]
    assert "no Finance expertise" in message and "marked away" in message


def test_reassigning_the_current_holder_is_rejected(w):
    tid, _ = offered_to(w, "finance", "Dana")
    with pytest.raises(Conflict):
        w.svc.assign(tid, w.id("Dana"), w.version(tid))


def test_operator_can_withdraw_even_after_work_started(w):
    tid, aid = offered_to(w, "finance", "Amara")
    w.svc.contributor_action(aid, "accept")
    w.svc.contributor_action(aid, "start")
    w.svc.withdraw(tid, w.version(tid))
    assert w.task(tid)["status"] == "needs_attention"
    assert "was in progress" in w.events(tid)[-1]["message"]
