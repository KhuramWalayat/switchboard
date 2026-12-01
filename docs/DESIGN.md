# Switchboard: design plan

An operator console for routing tasks to contributors through an unreliable routing engine.

This plan was written and agreed before any code. The README describes what was built; the last section
here lists what changed along the way.

## 1. Stack and shape

- **Backend:** FastAPI + SQLite (stdlib `sqlite3`, explicit SQL, no ORM). Single process.
- **Frontend:** React + TypeScript (Vite), served by FastAPI after `npm run build`.
- **Live updates:** the UI polls one `/api/state` snapshot every ~1.5 s. Timers are computed from
  server timestamps (with clock-skew correction), so a browser refresh loses nothing.
- **Routing engine:** an in-process simulator behind a narrow "external service" interface
  (`submit(request)` → later `on_answer(request_id, result)`), with its own table.

## 2. Domain model

| Entity | Key fields |
|---|---|
| Contributor | name, expertise[], capacity (max concurrent assignments), available |
| Task | title, description, expertise (one area), priority (low / normal / high / urgent), status, version, created_at |
| Routing request | task, round, trigger (submit / auto-retry / operator), sent_at, eligible + excluded snapshot, status (pending / answered / abandoned), the answer, and what we did with it |
| Assignment | task, contributor, source (engine / operator), status, timestamps, reason |
| Event | append-only history: time, actor (operator / engine / contributor / system), type, message |

### Task states

`draft → routing → offered → accepted → in_progress → completed`, and from any non-terminal
state → `needs_attention` (with a reason) or `cancelled`.

| State | Meaning |
|---|---|
| draft | created, not yet submitted |
| routing | waiting on the engine (one or more open requests) |
| needs_attention | no assignee and the system has stopped trying; the reason says why (no match, declined, failed, routing stopped, engine pick no longer valid) |
| offered | offered to a contributor, awaiting their response |
| accepted | contributor accepted; routing for this task is complete |
| in_progress | work started |
| completed / cancelled | terminal |

**Overdue** and **stalled** are derived flags, not states: nothing new has happened, there's
just more reason for doubt.

## 3. Routing behaviour

- **Eligible** = expertise matches, contributor is available, and hasn't declined or failed this
  task. The engine receives the task plus that snapshot (with each contributor's current load;
  open offers count towards load).
- **Simulated engine, per request:** 20% never answer; otherwise answer after 5–20 s with the
  least-loaded eligible contributor who has spare capacity (seeded random tie-break), or
  "no match". Plans are persisted, so behaviour is reproducible and survives restarts.

### Rounds: hedge against silence, not against answers

- A **round** is one effort to find an assignee. It can contain several requests to the engine.
- We never cancel a request (the engine has no cancel); we can only stop listening.
- **The first answer in the active round decides it:**
  - usable match → task offered to that contributor;
  - no match → `needs_attention`;
  - a pick that's no longer valid when it arrives (contributor went away or filled up while the
    request was in flight) → `needs_attention`, with that explanation.
- When a round ends, by an answer or by an operator action, any still-open requests become
  **abandoned**. If one answers later, the answer is recorded in the history ("late answer:
  engine suggested Bob; ignored, Carol was assigned manually 40 s earlier") but never applied.
- This rule is what prevents double assignment and stops late answers from overriding the operator.

### Unresolved-routing policy (shown in the UI)

| Elapsed with no answer in the round | What happens |
|---|---|
| 0–20 s | Routing: normal window, progress bar |
| > 20 s | **Overdue** (amber): "longer than usual; may still answer" |
| 25 s | **One automatic retry:** send another request. The first stays open, and whichever answers first wins |
| retry also > 20 s | **Stalled** (red): goes to the attention queue for the operator to decide |

Overdue or stalled tasks with high or urgent priority are pinned to the top with a banner. Priority affects
ordering and escalation, not engine behaviour. The thresholds are config values.

## 4. Operator interventions (any time)

| Action | When | Effect |
|---|---|---|
| Submit / retry routing | draft, needs_attention: starts a new round. routing: adds a request to the current round | |
| Assign manually | any non-terminal state | ends the round, withdraws any active assignment, and offers the task to the chosen contributor (with a warning if their expertise doesn't match or they declined earlier) |
| Stop routing | routing | ends the round → needs_attention |
| Withdraw assignment | offered, accepted, in_progress | → needs_attention |
| Cancel task | any non-terminal state | ends everything |
| Change priority | any non-terminal state | re-sorts; no engine effect |
| Mark contributor away / available | contributor panel | affects future eligibility and the check on in-flight answers |

**Stale-decision guard:** each operator action carries the task `version` the operator was
looking at. If the task changed in the meantime (e.g. the engine answered while they were
picking someone), the action is rejected with a 409 that says what changed. It is not silently
applied or dropped.

## 5. Recovery (declined, or failed before work begins)

- Contributor responses are simulated with clearly labelled buttons in the task panel: accept,
  decline (reason), fail (unreachable / no-show / ...), start, complete.
- A decline or failure moves the task to `needs_attention` with the reason. Nothing happens
  automatically; the operator decides.
- Retry routing excludes contributors who already declined or failed this task (shown as
  "Excluded: Dana, declined 14:02"). Manual assignment can still pick them, with a warning.

## 6. Concurrency, refresh, restart

- Every state change is one SQLite `BEGIN IMMEDIATE` transaction that re-reads the task, checks
  preconditions, and writes the change together with its event. Engine answers, timers and
  operator actions all go through the same functions, so a race resolves to a single recorded outcome.
- Duplicate or unknown engine answers are ignored (idempotent).
- **Browser refresh:** there's no client state to lose.
- **Server restart:** routing requests stay open, because we can't know whether they died. The
  engine is treated as an external service that kept running: answers that came due while we
  were down are delivered at startup, and hung requests stay hung. The auto-retry policy picks up
  where it left off, since it's driven by stored timestamps. A "server restarted, N requests still open" event is
  recorded, and the UI shows a reconnecting banner while the server is down.

## 7. UI (single-page operator console)

- **Summary strip:** needs attention, routing (overdue / stalled), awaiting acceptance, in
  progress, completed. **Engine health:** requests in flight, oldest open request, median answer
  time, share of requests unanswered.
- **Task table:** priority, title + expertise, status with a live sub-line ("waiting on engine
  34 s · overdue"), time since created, assignee. Sorted with attention-needed tasks first.
- **Task drawer:** a plain-language "what's happening" summary with suggested next actions, the action bar,
  simulated contributor controls, the routing requests (eligible/excluded, answer, how it was
  handled), assignments, and the full timeline.
- **Contributors panel** (expertise, load/capacity, availability) and a global activity feed.
- **Demo scenarios:** create a task with a forced engine behaviour (fast match, slow match, no
  match, never answers, first request never answers, very late answer ~45 s) so each use case can be shown on demand.
  The forced behaviour shows as a small "demo" tag. In random mode the UI has no way to tell slow
  from dead, the same as the operator.

## 8. Seed data

Six contributors across finance, healthcare, data analysis and operations (one away; capacities
1–2), and about eight tasks: drafts ready to route, plus a couple with real history (one completed, one
declined → needs attention). The history is generated through the same service functions.

## 9. Testing

- pytest on the service layer, with a fake engine the tests control: routine flow; a late answer after
  manual assignment; a hedged retry where the original request answers first; first answer decides; a stale
  operator action → 409; a pick that's invalid on arrival; decline → re-route excludes the decliner;
  resuming after a restart; concurrent rounds never exceeding capacity or creating two active assignments.
- API tests for the main endpoints.
- A Playwright smoke run against the real server with short delays, with screenshots reviewed.

## 10. Intentionally left out

Auth and multiple operators (the version check would still protect them); a real
contributor-facing app and notifications; offer-expiry timers (failure is a manual simulated
action); editing a task's expertise after creation; pagination and search; SSE/WebSockets;
schema migrations (delete the DB file to reset); multi-process deployment.

## 11. What changed during the build

- **Nobody eligible means nothing is sent.** If no contributor can take the task, the round ends immediately
  with the reason (e.g. "No eligible contributor for Legal: Farid Haddad (away)"), rather than waiting 5–20 s
  for an answer that can only be "no match".
- **Multi-step decisions carry the version from when the operator started.** While building the task panel it
  became clear that the 1.5 s refresh would quietly update the version inside an open *Assign…* picker. A
  click made after the engine answered would then pass the version check and replace an offer the operator
  never saw. The picker and the withdraw/cancel confirmations now remember the version they were opened
  with, warn when the task moves on, and the server refuses with an explanation.
- **The engine breaks ties on free slots.** Browser testing showed the random tie-break picking a capacity-1
  contributor over a capacity-2 one with the same load, which caused avoidable capacity collisions between
  concurrent rounds. The rule is now: lowest utilisation, then most free slots, then random.
- **The supervisor sleeps before its first tick.** In the restart test, the first policy tick ran a moment
  before an answer that came due during the outage was delivered. It logged "still waiting" just before
  "matched". Sleeping one interval first lets the overdue answers land first.
- **The UI derives overdue and stalled from the live clock.** With the server down, the panel headline
  (using the last snapshot) said "waiting" while the gauge beside it (using live time) said "slower than
  usual". Every label, lamp and gauge now uses one client-side calculation. Reconnect backoff is also capped
  at 3 s, so recovery after a restart is quick.
