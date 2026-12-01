# Switchboard

An operator console for routing tasks to people through a routing engine that is sometimes slow and sometimes
silent. Each task needs one area of expertise, and each contributor has one or more. A simulated engine proposes
an assignee in the background. The operator watches, steps in whenever they like, and recovers tasks when an
assignment falls through.

![Operator console: a stalled urgent task](docs/screenshots/console.png)

## Run it

You need Python 3.11+ and Node 20.19+ (tested on Python 3.13 and Node 22).

```bash
./run.sh          # first run installs everything, then open http://localhost:8000
```

Or step by step:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
(cd frontend && npm install && npm run build)
cd backend && python -m switchboard
```

For UI development with hot reload, start the backend as above and run `npm run dev` in `frontend/`
(http://localhost:5173, which proxies `/api`).

State lives in `backend/switchboard.db`. It's created and seeded on first start. To start over, use
**Demo scenarios → Reset demo data**, or delete the file.

| Environment variable | Default | Meaning |
|---|---|---|
| `SWITCHBOARD_TIME_SCALE` | `1` | Multiplies every engine delay and policy threshold (`0.25` makes demos 4× faster) |
| `SWITCHBOARD_ENGINE_HANG_RATE` | `0.2` | Share of requests that never answer |
| `SWITCHBOARD_ENGINE_SEED` | random | Makes the engine's behaviour reproducible |
| `SWITCHBOARD_AUTO_RETRY_AFTER` | `25` | Seconds without an answer before the automatic retry; `0` turns it off |
| `SWITCHBOARD_DB`, `SWITCHBOARD_PORT` | `switchboard.db`, `8000` | |

### Tests

```bash
cd backend && pytest              # 44 tests, ~4 s
python scripts/e2e_check.py       # real server and timers (10x faster), including a restart: 14 checks
```

## Walking through the use cases

Each **Demo scenarios** preset creates a task with a scripted engine response, so every case can be shown on
demand. Tasks created with **New task** use the realistic engine.

1. **Routine assignment.** Choose *Routine match*. The engine answers in about 5 s and the task is offered. In
   the task panel, the simulated contributor buttons take it through *Accept → Start work → Mark complete*.
2. **Unresolved routing.** Choose *Urgent, engine never answers*. The wait gauge turns slow at 20 s (urgent
   work raises a banner), a second request goes out automatically at 25 s, and the task stalls at 45 s. The
   panel says plainly that slow and lost look the same, and lists the choices.
3. **Intervening while routing.** Choose *Very late answer*, then use *Assign…* before about 45 s. When the original
   request finally answers, the history records the answer as late and ignored.
4. **Recovery.** The seeded urgent task *Validate endpoint definitions…* has been declined. The panel shows why.
   *Retry routing* leaves the decliner out; *Assign…* picks someone by hand and shows warnings.
5. **Restart.** Stop the server (Ctrl+C) while something is routing, wait, and start it again. The UI shows the
   outage, reconnects, and each affected task's history explains what happened.
6. **Stale decisions.** Open *Assign…* on a routing task and wait for the engine to answer before clicking. The
   click is refused, with an explanation of what changed.

## Key decisions

### Rounds: hedge against silence, not against answers

The engine can't be cancelled, and a slow request looks exactly like a lost one. So nothing is ever
cancelled; the system only stops listening.

A **routing round** is one attempt to find an assignee, and it can include several requests to the engine.
**The first answer in the active round decides it:** a match becomes an offer, while "no match" or an unusable
pick sends the task to the operator. Requests still open when the round ends are **abandoned**. If one
answers later, its answer is recorded in the history but never applied.

That single rule prevents double assignment, stops a late answer from overriding the operator, and still lets a
slow-but-alive request win after a retry.

![History of a task where the operator stepped in and the engine answered late](docs/screenshots/late-answer.png)

### Unresolved-routing policy

| Time without an answer | Behaviour |
|---|---|
| 0–20 s | Normal: the engine's usual window |
| over 20 s | **Overdue.** Shown in amber; urgent and high-priority tasks raise a banner |
| 25 s | **One automatic retry.** Both requests stay open |
| retry also over 20 s | **Stalled.** The task moves to *Needs you*, and nothing further happens automatically |

Overdue and stalled are derived from timestamps; they aren't stored states. Nothing has actually happened,
there's just more reason for doubt. One automatic retry deals with most silent requests: if 20% of requests go
silent independently, both go silent only 4% of the time. More retries would only delay the moment a person
looks. All thresholds are configurable.

### The engine's pick is checked again when it arrives

The engine chooses from a snapshot taken when the request was sent, which may be 20+ seconds old. Before
offering the task, the system re-checks the pick: still available, still has capacity, hasn't declined this
task. Concurrent rounds that pick the same person therefore can't over-assign them; the task that loses goes to
*Needs you* with the reason. If nobody is eligible at all, nothing is sent to the engine, because the only
possible answer is "no match".

### Operators act on what they saw

Every operator action carries the task version the operator was looking at. Multi-step actions (assign,
withdraw, cancel) carry the version from when the operator *opened* the decision. If the task changed in the
meantime (typically because the engine answered), the server refuses with a 409 that quotes what changed, and
the UI shows the current state. Last-write-wins would silently replace an offer the operator never saw.

### Recovery is a human decision

A decline, or a failure before work begins, moves the task to *Needs you* with the reason; nothing re-routes
automatically. Later routing leaves out anyone who declined or failed this task. Manual assignment can still
pick them, with a warning. Open offers count towards a contributor's capacity.

### Concurrency, refresh and restart

- **One transaction per transition.** Every state change is a single SQLite `BEGIN IMMEDIATE` transaction. It
  re-reads the task, checks preconditions, and writes both the change and the event that explains it. Engine
  callbacks, the policy loop and operator clicks all go through the same functions. A partial unique index
  enforces "at most one active assignment per task" in the database itself.
- **Record before sending.** A request is committed before it goes to the engine. If the process dies in
  between, the request behaves exactly like one that never answers, which the policy already handles.
- **The engine is treated as external.** The simulator keeps its own table of what it will answer and when, so a
  restart doesn't lose in-flight work. Answers that came due during the downtime are delivered at startup, and
  silent requests stay silent. Delivery is at-least-once into an idempotent handler.
- **A time-driven policy.** The supervisor works from stored timestamps, so after a restart it carries on as if
  nothing happened. A "server restarted" event is added to each affected task.
- **A refresh-safe UI.** All state is on the server. The UI polls one snapshot every 1.5 s, computes timers
  against the server's clock, keeps the selected task in the URL, and shows a banner while the server is
  unreachable.

### The simulation

`engine.py` is the only code that knows about delays and silence. For each request: 20% never answer. The
rest answer in 5–20 s, either with the least-busy eligible contributor (on a tie, the one with the most free
slots, then a seeded random pick) or with "no match" when nobody has capacity. Demo scenarios script specific
behaviours per task. The operator's view never reveals the engine's plan; a dashed "Demo:" tag in the task
panel is there only for whoever is watching a demo.

## Architecture

```
frontend/src  (React + TypeScript, Vite)    backend/switchboard  (FastAPI + SQLite)
  App.tsx          lamp bar, filters, banners   api.py      routes, startup/shutdown, serves the UI
  TaskTable.tsx    task list, wait gauge         service.py  the state machine: every transition and rule
  TaskPanel.tsx    situation, actions, history   engine.py   simulated routing engine (external stand-in)
  Overview.tsx     policy, contributors, feed    views.py    read models: snapshot and task detail
  hooks.ts         polling, clock offset         db.py       schema and transactions
                                                 seed.py     demo data, written through the service
```

Tables: `contributors`, `tasks`, `routing_requests`, `assignments`, `events` (the append-only history), and
`engine_jobs`, which belongs to the simulated engine. [`docs/DESIGN.md`](docs/DESIGN.md) is the design plan
agreed before coding, followed by what changed during the build.

## Assumptions

- Each task needs one area of expertise; a contributor can have several. Capacity is how many offers and
  assignments a contributor can hold at once.
- An assignment is an *offer* until the contributor accepts it. That includes manual assignments.
- Contributors respond through simulated buttons in the task panel; there's no contributor app.
- "Fails before work begins" covers an offer that can't be delivered and an accepted assignment that never
  starts (a no-show, for example).
- Usually one operator. The version check still protects several working at once.

## Tradeoffs

- **Polling rather than push.** Simple, and it recovers from restarts on its own. At 1.5 s it's fine for a
  console this size; SSE would cut latency and load.
- **Hedging rather than timeout-and-replace.** Keeping old requests open costs nothing, since only the round's
  first answer counts, and a slow answer can still be used.
- **Refusing stale actions rather than merging them.** In a rare race the operator has to click again, but the
  system never overrides something they didn't see.
- **An in-process simulator.** It sits behind a narrow interface as if it were external, but shares the process
  and the database file. A real engine would be called over HTTP, with a webhook and a reconciliation poll.
- **SQLite with explicit SQL and no ORM.** The transactions are easy to read and reason about, but it isn't
  built for many concurrent writers.

## Intentionally left out

- Authentication and operator identities (events record the role, not the person).
- A contributor-facing app, notifications, and offer expiry timers (failures are reported manually).
- Editing a task's expertise after creation, deleting tasks or contributors, pagination and search.
- Schema migrations: the schema is created at startup, and deleting the database resets it.
- Multi-process deployment, metrics and alerting.

## What I'd work on next

1. Replace the simulator with an HTTP client and a webhook endpoint, with idempotency keys and a
   reconciliation poll for answers lost during downtime.
2. A policy per priority: urgent work stalls sooner and alerts someone. Add offer expiry with escalation.
3. Operator identities, presence on a task ("Sam is looking at this"), and push updates.
4. Property-based tests (Hypothesis) over the state machine, and a load test with hundreds of concurrent
   rounds.
