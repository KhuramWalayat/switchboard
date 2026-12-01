#!/usr/bin/env python3
"""End-to-end check against a real server, real timers and the real simulated engine.

Starts the backend on a scratch database with every duration scaled down 10x (the engine's
5-20 s window becomes 0.5-2 s), walks through each use case over HTTP, kills and restarts the
server mid-flight, and asserts what the operator would see. Standard library only.

    python scripts/e2e_check.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("E2E_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
SCALE = 0.1
DB = Path(tempfile.mkdtemp()) / "e2e.db"
ENV = dict(
    os.environ,
    SWITCHBOARD_DB=str(DB),
    SWITCHBOARD_PORT=str(PORT),
    SWITCHBOARD_TIME_SCALE=str(SCALE),
    SWITCHBOARD_SUPERVISOR_INTERVAL="0.05",
    SWITCHBOARD_ENGINE_SEED="7",
)
results: list[tuple[bool, str]] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.load(res)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def task(tid: int) -> dict:
    return call("GET", f"/api/tasks/{tid}")[1]


def create(**body) -> int:
    status, d = call("POST", "/api/tasks", {"priority": "normal", **body})
    assert status == 201, d
    return d["task"]["id"]


def wait_for(tid: int, predicate, timeout: float = 8.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        d = task(tid)
        if predicate(d):
            return d
        time.sleep(0.05)
    raise AssertionError(f"task {tid} never reached the expected state; last: {d['task']['status']}")


def check(ok: bool, label: str) -> None:
    results.append((ok, label))
    print(("  ok  " if ok else "  FAIL") + "  " + label)


def start_server() -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, "-m", "switchboard"], cwd=ROOT / "backend", env=ENV,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            call("GET", "/api/meta")
            return proc
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def active_id(d: dict) -> int:
    return d["task"]["assignee"]["assignment_id"]


def main() -> int:
    server = start_server()
    try:
        print("Routine assignment")
        t = create(title="Reconcile revenue", expertise="finance", scenario="fast")
        d = wait_for(t, lambda d: d["task"]["status"] == "offered")
        check(d["assignments"][0]["source"] == "engine", "engine match offered to a finance contributor")
        assignment = active_id(d)
        for action, status in [("accept", "accepted"), ("start", "in_progress"), ("complete", "completed")]:
            call("POST", f"/api/assignments/{assignment}/{action}", {})
            d = wait_for(t, lambda d, s=status: d["task"]["status"] == s, 2)
        check(d["task"]["status"] == "completed", "accepted, started and completed")

        print("Unresolved routing (urgent, engine never answers)")
        t = create(title="Dosing table", expertise="healthcare", priority="urgent", scenario="never")
        d = wait_for(t, lambda d: d["task"]["routing"]["overdue"], 3)
        check(len(d["requests"]) == 1, "marked overdue after the normal window, still one request")
        d = wait_for(t, lambda d: len(d["requests"]) == 2, 3)
        check(d["requests"][1]["trigger"] == "auto_retry" and d["requests"][0]["status"] == "pending",
              "one automatic retry sent; the original stays open")
        d = wait_for(t, lambda d: d["task"]["routing"]["stalled"], 4)
        check(d["task"]["status"] == "routing" and len(d["requests"]) == 2, "stalled for the operator; no third request")

        print("Intervention while routing, then a late answer")
        t = create(title="Covenant model", expertise="finance", priority="high", scenario="late")  # answers at ~4.5 s
        time.sleep(0.5)
        d = task(t)
        dana = next(c["id"] for c in d["candidates"] if c["name"] == "Dana Kowalski")
        status, d = call("POST", f"/api/tasks/{t}/assign", {"expected_version": d["task"]["version"], "contributor_id": dana})
        check(status == 200 and d["task"]["assignee"]["name"] == "Dana Kowalski", "operator assigned Dana while routing")
        d = wait_for(t, lambda d: d["requests"][0]["answered_at"] is not None, 6)
        first = d["requests"][0]
        check(first["handling"] == "ignored_late" and d["task"]["assignee"]["name"] == "Dana Kowalski",
              "the late engine answer was recorded and ignored")

        print("Recovery after a decline")
        call("POST", f"/api/assignments/{active_id(d)}/decline", {"reason": "Not available this week"})
        d = task(t)
        check(d["task"]["status"] == "needs_attention" and "declined" in d["task"]["attention_reason"],
              "decline returns the task to the operator with the reason")
        call("POST", f"/api/tasks/{t}/route", {"expected_version": d["task"]["version"]})
        d = task(t)
        excluded = [e["name"] for e in d["requests"][-1]["excluded"]]
        check("Dana Kowalski" in excluded and d["requests"][-1]["round"] == 2, "re-route leaves out the decliner")

        print("Stale operator decision")
        t = create(title="Safety report", expertise="healthcare", scenario="fast")
        seen = task(t)["task"]["version"]
        wait_for(t, lambda d: d["task"]["status"] == "offered")
        status, body = call("POST", f"/api/tasks/{t}/stop-routing", {"expected_version": seen})
        check(status == 409 and body.get("code") == "stale" and "Engine matched" in body["detail"],
              "acting on an outdated view is refused with an explanation")

        print("Server restart while routing")
        t_slow = create(title="Convertible note", expertise="data_analysis", scenario="slow")  # answers at ~1.8 s
        t_hung = create(title="Silent", expertise="healthcare", scenario="never")
        time.sleep(0.3)
        server.terminate()
        server.wait()
        time.sleep(2.0)  # the slow answer comes due while the server is down
        server = start_server()
        d = wait_for(t_slow, lambda d: d["task"]["status"] == "offered", 3)
        types = [e["type"] for e in d["events"]]
        check(types.index("server_restarted") < types.index("matched"), "answer that came due during downtime applied after restart")
        d = task(t_hung)
        check(d["task"]["status"] == "routing" and d["requests"][0]["status"] == "pending", "silent request still open after restart")
        d = wait_for(t_hung, lambda d: len(d["requests"]) == 2, 3)
        check(d["requests"][1]["trigger"] == "auto_retry", "retry policy resumed from the original send time")

        print("Invariants")
        state = call("GET", "/api/state")[1]
        loads_ok = all(c["load"] <= c["capacity"] for c in state["contributors"])
        check(loads_ok, "no contributor over capacity through engine matches")
    finally:
        server.terminate()
        server.wait()

    failed = [label for ok, label in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
