import { useCallback, useEffect, useRef, useState } from "react";
import { DemoMenu, NewTaskDialog } from "./components/NewTask";
import { Overview } from "./components/Overview";
import { TaskPanel } from "./components/TaskPanel";
import { TaskTable } from "./components/TaskTable";
import { Lamp } from "./components/bits";
import { useLive, useNow, useSelectedTask, type Live } from "./hooks";
import {
  BUCKET_LABELS,
  BUCKET_ORDER,
  PRIORITY_LABELS,
  api,
  bucket,
  clock,
  elapsed,
  routingNow,
  since,
  sortTasks,
  took,
  windowText,
  type Bucket,
  type Lamp as LampKind,
  type Meta,
  type Snapshot,
} from "./lib";

type Filter = "all" | Bucket;

const BUCKET_LAMP: Record<Bucket, LampKind> = {
  needs_you: "red",
  engine: "amber",
  reply: "blue",
  working: "green",
  draft: "off",
  done: "done",
};

export default function App() {
  const live = useLive();
  const now = useNow(live.offset);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [selected, select] = useSelectedTask();
  const [filter, setFilter] = useState<Filter>("all");
  const [creating, setCreating] = useState(false);
  const [toasts, setToasts] = useState<{ id: number; text: string }[]>([]);
  const toastId = useRef(0);

  const notify = useCallback((text: string) => {
    const id = ++toastId.current;
    setToasts((list) => [...list, { id, text }].slice(-4));
    window.setTimeout(() => setToasts((list) => list.filter((x) => x.id !== id)), 6000);
  }, []);

  useEffect(() => {
    if (!meta && live.connection === "live") api.meta().then(setMeta).catch(() => undefined);
  }, [meta, live.connection]);

  useEffect(() => {
    if (live.restartedAt)
      notify(`The server restarted at ${clock(live.restartedAt)}. Open routing requests were kept and are still being tracked.`);
  }, [live.restartedAt, notify]);

  const state = live.state;

  if (!state) {
    return (
      <div className="app">
        <TopBar live={live} meta={meta} onNew={() => undefined} onCreated={() => undefined} onReset={async () => undefined} />
        <p className="empty boot">
          {live.connection === "lost" ? (
            <>
              Can&rsquo;t reach the Switchboard server. Start it with <code>python -m switchboard</code> in{" "}
              <code>backend/</code>; this page connects as soon as it&rsquo;s up.
            </>
          ) : (
            "Connecting…"
          )}
        </p>
      </div>
    );
  }

  // Everything time-dependent is derived from the live clock, so it stays consistent between polls.
  const p = state.policy;
  const counts = Object.fromEntries(BUCKET_ORDER.map((b) => [b, 0])) as Record<Bucket, number>;
  state.tasks.forEach((t) => (counts[bucket(t, p, now)] += 1));
  const visible = sortTasks(state.tasks.filter((t) => filter === "all" || bucket(t, p, now) === filter), p, now);
  const overdue = (t: (typeof state.tasks)[number]) => t.status === "routing" && !!t.routing && routingNow(t.routing, p, now).overdue;
  const slow = state.tasks.filter((t) => bucket(t, p, now) === "engine" && overdue(t)).length;
  const urgent = state.tasks.filter((t) => (t.priority === "urgent" || t.priority === "high") && overdue(t));

  return (
    <div className="app">
      <TopBar
        live={live}
        meta={meta}
        onNew={() => setCreating(true)}
        onCreated={(id) => {
          select(id);
          live.refresh();
        }}
        onReset={async () => {
          await api.reset();
          select(null);
          live.refresh();
          notify("Demo data reset");
        }}
      />

      {live.connection === "lost" && (
        <div className="banner banner-lost" role="status">
          Can&rsquo;t reach the server. Showing the state as of {clock(state.server_time)}; timers keep counting from it.
          Any action you take now will fail until the connection is back.
        </div>
      )}

      <nav className="lampbar" aria-label="Filter tasks by state">
        {BUCKET_ORDER.map((b) => (
          <button
            key={b}
            className={`lampseg${filter === b ? " on" : ""}${b === "needs_you" && counts[b] ? " alert" : ""}`}
            aria-pressed={filter === b}
            onClick={() => setFilter(filter === b ? "all" : b)}
          >
            <Lamp kind={counts[b] || b === "done" ? BUCKET_LAMP[b] : "off"} pulse={b === "engine" && counts[b] > 0} />
            <span className="lampseg-count">{counts[b]}</span>
            <span className="lampseg-label">
              {BUCKET_LABELS[b]}
              {b === "engine" && slow > 0 && <span className="lampseg-note">{slow} slow</span>}
            </span>
          </button>
        ))}
        <EngineHealth state={state} now={now} />
      </nav>

      {urgent.length > 0 && (
        <div className="banner banner-urgent" role="status">
          <Lamp kind="red" />
          <span>
            {urgent.length === 1
              ? `${PRIORITY_LABELS[urgent[0].priority]} priority, no answer from the engine yet:`
              : `${urgent.length} high-priority tasks have no answer from the engine yet:`}
          </span>
          {urgent.map((t) => (
            <button key={t.id} className="link" onClick={() => select(t.id)}>
              {t.title} ({elapsed(since(t.routing?.started_at, now))})
            </button>
          ))}
        </div>
      )}

      <main className="workspace">
        <section className="tasks-pane" aria-label="Tasks">
          <div className="pane-head">
            <h1>{filter === "all" ? "All tasks" : BUCKET_LABELS[filter]}</h1>
            {filter !== "all" && (
              <button className="link" onClick={() => setFilter("all")}>
                Show all tasks
              </button>
            )}
          </div>
          <TaskTable
            tasks={visible}
            policy={state.policy}
            now={now}
            selected={selected}
            onSelect={select}
            emptyText={filter === "all" ? "No tasks yet. Create one to start routing." : `Nothing in ${BUCKET_LABELS[filter].toLowerCase()} right now.`}
          />
        </section>
        <aside className="side-pane" aria-label={selected !== null ? "Task details" : "Overview"}>
          {selected !== null ? (
            <TaskPanel
              key={selected}
              id={selected}
              pulse={state.server_time}
              now={now}
              meta={meta}
              onClose={() => select(null)}
              onChanged={live.refresh}
              notify={notify}
            />
          ) : (
            <Overview state={state} onSelect={select} onChanged={live.refresh} notify={notify} />
          )}
        </aside>
      </main>

      {creating && meta && (
        <NewTaskDialog
          meta={meta}
          onClose={() => setCreating(false)}
          onCreated={(id, submitted) => {
            setCreating(false);
            select(id);
            live.refresh();
            notify(submitted ? "Task created; routing started" : "Draft saved");
          }}
        />
      )}

      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className="toast">
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
}

function TopBar({
  live,
  meta,
  onNew,
  onCreated,
  onReset,
}: {
  live: Live;
  meta: Meta | null;
  onNew: () => void;
  onCreated: (id: number) => void;
  onReset: () => Promise<void>;
}) {
  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark" aria-hidden="true" />
        Switchboard
      </div>
      <ConnectionState live={live} />
      <div className="topbar-actions">
        <DemoMenu meta={meta} onCreated={onCreated} onReset={onReset} />
        <button className="btn primary" disabled={!meta || live.connection !== "live"} onClick={onNew}>
          New task
        </button>
      </div>
    </header>
  );
}

function ConnectionState({ live }: { live: Live }) {
  if (live.connection === "live")
    return (
      <span className="conn">
        <Lamp kind="green" /> Live
      </span>
    );
  if (live.connection === "connecting")
    return (
      <span className="conn">
        <Lamp kind="off" /> Connecting…
      </span>
    );
  const down = live.lostSince ? elapsed((Date.now() - live.lostSince) / 1000) : null;
  return (
    <span className="conn conn-lost">
      <Lamp kind="red" /> Server unreachable{down ? ` for ${down}` : ""}, retrying
    </span>
  );
}

function EngineHealth({ state, now }: { state: Snapshot; now: number }) {
  const e = state.engine;
  const missed = e.missed_window_share === null ? "–" : `${Math.round(e.missed_window_share * 100)}%`;
  return (
    <div className="engine-health" aria-label="Routing engine health">
      <span className="eh-title">Engine</span>
      <span>
        <b>{e.in_flight}</b> in flight
      </span>
      <span>
        oldest open <b>{e.oldest_open_sent_at ? elapsed(since(e.oldest_open_sent_at, now)) : "–"}</b>
      </span>
      <span>
        median answer <b>{e.median_answer_seconds === null ? "–" : took(e.median_answer_seconds)}</b>
      </span>
      <span title={`Share of the last ${e.missed_window_sampled} requests with no answer inside the usual ${windowText(state.policy)}`}>
        no answer by {Math.round(state.policy.expected_window)}s <b>{missed}</b>
      </span>
    </div>
  );
}
