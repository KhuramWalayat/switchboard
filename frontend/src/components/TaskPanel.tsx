import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTaskDetail } from "../hooks";
import {
  ACTOR_LABELS,
  AREA_LABELS,
  ApiError,
  PRIORITY_LABELS,
  api,
  clock,
  elapsed,
  lamp,
  ms,
  routingNow,
  secs,
  since,
  statusLabel,
  took,
  windowText,
  type Assignment,
  type Candidate,
  type Lamp as LampKind,
  type Meta,
  type Priority,
  type RoutingRequest,
  type TaskDetail,
} from "../lib";
import { AreaTag, Lamp, LoadMeter, Notice, PriorityTag, WaitGauge, ago } from "./bits";

type Run = (label: string, fn: () => Promise<TaskDetail>, done?: string) => Promise<void>;

// The most recent event of one of these types explains why a task needs the operator.
const ATTENTION_HEADLINES: Record<string, string> = {
  declined: "Declined",
  failed: "Assignment failed before work began",
  no_match: "No match found",
  pick_rejected: "The engine's pick can't be used",
  routing_stopped: "Routing stopped",
  routing_skipped: "Nobody eligible to route to",
  routing_ended: "Nobody eligible to route to",
  withdrawn: "Assignment withdrawn",
};

interface Situation {
  tone: LampKind;
  headline: string;
  body: string;
}

function describe(d: TaskDetail, now: number): Situation {
  const { task: t, policy: p } = d;
  const who = t.assignee?.name ?? "the contributor";
  switch (t.status) {
    case "draft":
      return { tone: "off", headline: "Draft, not submitted", body: "Submit it to start routing, or assign someone directly." };
    case "routing": {
      const r = t.routing!;
      const { waited, overdue, stalled } = routingNow(r, p, now);
      const open = r.open_requests;
      if (stalled)
        return {
          tone: "red",
          headline: "No answer. Your call.",
          body: `${open.length === 1 ? "The request has" : `${open.length} requests have`} waited ${elapsed(waited)} with no answer, and there are no automatic retries left. The engine may be slow or may never answer; there's no way to tell which. Keep waiting, send another request, assign someone directly, or stop routing.`,
        };
      if (open.length > 1)
        return {
          tone: "amber",
          headline: "Retried, still waiting",
          body: `Requests ${open.map((i) => `#${i}`).join(" and ")} are open. The first answer is used; the other request is abandoned, and if it answers later its answer is ignored.`,
        };
      if (overdue)
        return {
          tone: "amber",
          headline: "The engine is slower than usual",
          body:
            `No answer after ${elapsed(waited)}; it usually answers in ${windowText(p)}. It may still answer, or it may never answer.` +
            (r.next_auto_retry_at
              ? ` At ${secs(p.auto_retry_after)} one more request goes out automatically, and this one stays open.`
              : ""),
        };
      return {
        tone: "amber",
        headline: "Waiting for the routing engine",
        body: `Request #${open[0]} went out ${elapsed(waited)} ago. The engine usually answers in ${windowText(p)}.`,
      };
    }
    case "needs_attention": {
      const why = [...d.events].reverse().find((e) => e.type in ATTENTION_HEADLINES);
      return {
        tone: "red",
        headline: why ? ATTENTION_HEADLINES[why.type] : "Needs a decision",
        body: `${t.attention_reason ?? "Routing ended without an assignee"}. Retry routing (anyone who declined or failed is left out), assign someone directly, or cancel the task.`,
      };
    }
    case "offered":
      return {
        tone: "blue",
        headline: `Waiting for ${who} to reply`,
        body: `Offered ${ago(t.assignee?.offered_at, now)} ${t.assignee?.source === "engine" ? "by the engine" : "by an operator"}. Routing for this round is over, so any late engine answers will be ignored. If ${who} declines, the task comes back to you.`,
      };
    case "accepted":
      return { tone: "green", headline: `${who} accepted`, body: "Routing is complete. Waiting for work to start." };
    case "in_progress":
      return {
        tone: "green",
        headline: `${who} is working on it`,
        body: `Started ${ago(t.assignee?.started_at, now)}.`,
      };
    case "completed": {
      const a = d.assignments.find((x) => x.status === "completed");
      return { tone: "done", headline: "Completed", body: a ? `${a.contributor_name} finished it ${ago(a.ended_at, now)}.` : "" };
    }
    default:
      return {
        tone: "done",
        headline: "Cancelled",
        body: "Nothing more will happen. Late engine answers are still recorded in the history.",
      };
  }
}

export function TaskPanel({
  id,
  pulse,
  now,
  meta,
  onClose,
  onChanged,
  notify,
}: {
  id: number;
  pulse: string | undefined;
  now: number;
  meta: Meta | null;
  onClose: () => void;
  onChanged: () => void;
  notify: (text: string) => void;
}) {
  const { detail, missing, reload, accept } = useTaskDetail(id, pulse);
  const top = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // On narrow screens the panel sits below the table; bring it into view when a task is picked.
    if (window.matchMedia("(max-width: 1100px)").matches) top.current?.scrollIntoView({ block: "start" });
  }, []);
  const [error, setError] = useState<{ message: string; stale: boolean } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  // Multi-step decisions remember the task version the operator saw when they *started* deciding,
  // so if the task changes underneath them (e.g. the engine answers) the server rejects the action
  // with an explanation instead of silently overriding what just happened.
  const [picking, setPicking] = useState<number | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "cancel" | "withdraw"; version: number } | null>(null);

  const run: Run = async (label, fn, done) => {
    setBusy(label);
    setError(null);
    try {
      accept(await fn());
      setPicking(null);
      setConfirm(null);
      if (done) notify(done);
    } catch (e) {
      if (e instanceof ApiError) {
        setError({ message: e.message, stale: e.code === "stale" });
        if (e.code === "stale") {
          setPicking(null);
          setConfirm(null);
        }
      } else
        setError({
          message: "No response from the server. The action may not have been applied; this view updates when the connection returns.",
          stale: false,
        });
      void reload();
    } finally {
      setBusy(null);
      onChanged();
    }
  };

  if (missing)
    return (
      <div className="panel">
        <PanelClose onClose={onClose} />
        <p className="empty">Task {id} doesn&rsquo;t exist. It may have been removed by a data reset.</p>
      </div>
    );
  if (!detail)
    return (
      <div className="panel">
        <PanelClose onClose={onClose} />
        <p className="empty">Loading task {id}…</p>
      </div>
    );

  const t = detail.task;
  const s = describe(detail, now);
  const terminal = t.status === "completed" || t.status === "cancelled";
  const scenario = meta?.scenarios.find((x) => x.key === t.scenario);
  const v = t.version;
  const tone = lamp(t, detail.policy, now);

  const routeLabel = t.status === "draft" ? "Submit for routing" : t.status === "routing" ? "Send another request" : "Retry routing";
  const canRoute = ["draft", "needs_attention", "routing"].includes(t.status);
  const routePrimary = t.status === "draft" || t.status === "needs_attention" || (t.status === "routing" && tone === "red");

  return (
    <div className="panel" ref={top}>
      <PanelClose onClose={onClose} />
      <header className="panel-head">
        <div className="panel-status">
          <Lamp kind={tone} pulse={tone === "amber"} />
          <span className={`status-label tone-${tone}`}>{statusLabel(t, detail.policy, now)}</span>
          <span className="muted">Task #{t.id}</span>
        </div>
        <h2>{t.title}</h2>
        {t.description && <p className="panel-desc">{t.description}</p>}
        <div className="panel-facts">
          <AreaTag area={t.expertise} />
          {terminal ? (
            <PriorityTag priority={t.priority} />
          ) : (
            <label className="priority-select">
              <span className="sr-only">Priority</span>
              <select
                value={t.priority}
                disabled={!!busy}
                onChange={(e) =>
                  run("priority", () => api.priority(t.id, e.target.value as Priority), `Priority set to ${PRIORITY_LABELS[e.target.value as Priority]}`)
                }
              >
                {(["urgent", "high", "normal", "low"] as Priority[]).map((p) => (
                  <option key={p} value={p}>
                    {PRIORITY_LABELS[p]} priority
                  </option>
                ))}
              </select>
            </label>
          )}
          <span className="muted" title={new Date(t.created_at).toLocaleString()}>
            Created {ago(t.created_at, now)}
          </span>
          {t.scenario !== "random" && scenario && (
            <span className="tag tag-demo" title={`Simulated engine behaviour for this demo task: ${scenario.description}`}>
              Demo: {scenario.label.toLowerCase()}
            </span>
          )}
        </div>
      </header>

      {error && (
        <Notice tone="red" onDismiss={() => setError(null)}>
          {error.message}
          {error.stale && " The panel now shows the current state."}
        </Notice>
      )}

      <section className={`situation situation-${s.tone}`} aria-live="polite">
        <h3>{s.headline}</h3>
        {t.status === "routing" && t.routing && <WaitGauge routing={t.routing} policy={detail.policy} now={now} />}
        <p>{s.body}</p>
        {!terminal && confirm === null && (
          <div className="actions">
            {canRoute && (
              <button
                className={`btn${routePrimary ? " primary" : ""}`}
                disabled={!!busy}
                onClick={() => run("route", () => api.route(t.id, v), t.status === "routing" ? "Another request sent" : "Routing started")}
              >
                {routeLabel}
              </button>
            )}
            <button
              className="btn"
              disabled={!!busy}
              onClick={() => setPicking((x) => (x === null ? v : null))}
              aria-expanded={picking !== null}
            >
              {t.assignee ? "Reassign…" : "Assign…"}
            </button>
            {t.status === "routing" && (
              <button className="btn" disabled={!!busy} onClick={() => run("stop", () => api.stopRouting(t.id, v), "Routing stopped")}>
                Stop routing
              </button>
            )}
            {t.assignee && (
              <button className="btn" disabled={!!busy} onClick={() => setConfirm({ kind: "withdraw", version: v })}>
                Withdraw…
              </button>
            )}
            <button className="btn danger" disabled={!!busy} onClick={() => setConfirm({ kind: "cancel", version: v })}>
              Cancel task…
            </button>
          </div>
        )}
        {confirm?.kind === "withdraw" && (
          <div className="confirm">
            <p>
              Take the task back from {t.assignee?.name ?? "the contributor"}? It moves to <em>needs you</em>, and nothing is
              re-routed automatically.
            </p>
            <ChangedSince seen={confirm.version} current={v} />
            <div className="actions">
              <button
                className="btn primary"
                disabled={!!busy}
                onClick={() => run("withdraw", () => api.withdraw(t.id, confirm.version), "Assignment withdrawn")}
              >
                Withdraw assignment
              </button>
              <button className="btn" onClick={() => setConfirm(null)}>
                Keep it
              </button>
            </div>
          </div>
        )}
        {confirm?.kind === "cancel" && (
          <div className="confirm">
            <p>
              Cancel this task? Open engine requests are abandoned
              {t.assignee ? ` and ${t.assignee.name}'s assignment is withdrawn` : ""}. This can&rsquo;t be undone.
            </p>
            <ChangedSince seen={confirm.version} current={v} />
            <div className="actions">
              <button
                className="btn danger-solid"
                disabled={!!busy}
                onClick={() => run("cancel", () => api.cancel(t.id, confirm.version), "Task cancelled")}
              >
                Cancel task
              </button>
              <button className="btn" onClick={() => setConfirm(null)}>
                Keep task
              </button>
            </div>
          </div>
        )}
      </section>

      {picking !== null && !terminal && (
        <AssignPicker
          candidates={detail.candidates}
          routing={t.status === "routing"}
          busy={!!busy}
          changed={<ChangedSince seen={picking} current={v} />}
          onPick={(c) => run("assign", () => api.assign(t.id, picking, c.id), `Offered to ${c.name}`)}
          onClose={() => setPicking(null)}
        />
      )}

      {t.assignee && <ContributorResponse detail={detail} busy={!!busy} run={run} />}

      <RoutingHistory requests={detail.requests} now={now} />
      <Assignments assignments={detail.assignments} />
      <section className="block">
        <h3>History</h3>
        <ol className="timeline">
          {detail.events.map((e) => (
            <li key={e.id} className={`ev ev-${e.actor}`}>
              <time dateTime={e.ts} title={new Date(e.ts).toLocaleString()}>
                {clock(e.ts)}
              </time>
              <span className="ev-actor">{ACTOR_LABELS[e.actor]}</span>
              <p>{e.message}</p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}

/** Shown inside an open decision when the task moved on since the operator started it. */
function ChangedSince({ seen, current }: { seen: number; current: number }) {
  if (seen === current) return null;
  return (
    <p className="changed">
      The task changed after you started this (see the summary above). If you go ahead, the server will refuse the action
      and explain what changed; close this and start again to act on the current state.
    </p>
  );
}

function PanelClose({ onClose }: { onClose: () => void }) {
  return (
    <button className="icon-btn panel-close" onClick={onClose} aria-label="Close task and show the overview">
      ×
    </button>
  );
}

function AssignPicker({
  candidates,
  routing,
  busy,
  changed,
  onPick,
  onClose,
}: {
  candidates: Candidate[];
  routing: boolean;
  busy: boolean;
  changed: ReactNode;
  onPick: (c: Candidate) => void;
  onClose: () => void;
}) {
  const [pending, setPending] = useState<Candidate | null>(null);
  return (
    <section className="block picker">
      <div className="block-head">
        <h3>Assign directly</h3>
        <button className="btn small" onClick={onClose}>
          Close
        </button>
      </div>
      <p className="muted">
        The contributor gets an offer and still has to accept it.
        {routing && " This ends the current routing round: open requests are abandoned, and if they answer later the answer is ignored."}
      </p>
      {changed}
      <ul className="candidates">
        {candidates.map((c) => (
          <li key={c.id} className={c.warnings.length ? "has-warnings" : ""}>
            <div className="cand-main">
              <span className="cand-name">{c.name}</span>
              <span className="cand-areas">{c.expertise.map((a) => AREA_LABELS[a] ?? a).join(", ")}</span>
              {c.warnings.length > 0 && <span className="cand-warn">{c.warnings.join("; ")}</span>}
            </div>
            <LoadMeter load={c.load} capacity={c.capacity} />
            {c.is_current ? (
              <span className="muted">Current</span>
            ) : pending?.id === c.id ? (
              <span className="cand-confirm">
                <button className="btn small primary" disabled={busy} onClick={() => onPick(c)}>
                  Assign anyway
                </button>
                <button className="btn small" onClick={() => setPending(null)}>
                  Back
                </button>
              </span>
            ) : (
              <button
                className="btn small"
                disabled={busy}
                onClick={() => (c.warnings.length ? setPending(c) : onPick(c))}
              >
                {c.warnings.length ? "Assign…" : "Offer task"}
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

const DECLINE_REASONS = ["Not available this week", "Conflict of interest", "Outside my expertise"];
const FAIL_REASONS = ["Unreachable", "No-show at kick-off", "Dropped out before starting"];

function ContributorResponse({ detail, busy, run }: { detail: TaskDetail; busy: boolean; run: Run }) {
  const a = detail.task.assignee!;
  const [mode, setMode] = useState<"decline" | "fail" | null>(null);
  const [reason, setReason] = useState("");
  const send = (action: "accept" | "decline" | "fail" | "start" | "complete", done: string, why?: string) =>
    run(action, () => api.respond(a.assignment_id, action, why), done).then(() => {
      setMode(null);
      setReason("");
    });

  return (
    <section className="block sim">
      <div className="block-head">
        <h3>{a.name}&rsquo;s response</h3>
        <span className="sim-flag">Simulated</span>
      </div>
      <p className="muted">Contributors don&rsquo;t have an app in this prototype, so these buttons stand in for {a.name}.</p>
      {mode === null ? (
        <div className="actions">
          {a.status === "offered" && (
            <>
              <button className="btn" disabled={busy} onClick={() => send("accept", `${a.name} accepted`)}>
                Accept
              </button>
              <button className="btn" disabled={busy} onClick={() => setMode("decline")}>
                Decline…
              </button>
            </>
          )}
          {a.status === "accepted" && (
            <button className="btn" disabled={busy} onClick={() => send("start", `${a.name} started work`)}>
              Start work
            </button>
          )}
          {(a.status === "offered" || a.status === "accepted") && (
            <button className="btn" disabled={busy} onClick={() => setMode("fail")}>
              Report failure…
            </button>
          )}
          {a.status === "in_progress" && (
            <button className="btn" disabled={busy} onClick={() => send("complete", `${a.name} completed the task`)}>
              Mark complete
            </button>
          )}
        </div>
      ) : (
        <form
          className="reason-form"
          onSubmit={(e) => {
            e.preventDefault();
            void send(mode, mode === "decline" ? `${a.name} declined` : "Failure reported", reason.trim() || undefined);
          }}
        >
          <div className="chips" role="group" aria-label="Common reasons">
            {(mode === "decline" ? DECLINE_REASONS : FAIL_REASONS).map((r) => (
              <button type="button" key={r} className={`chip${reason === r ? " on" : ""}`} onClick={() => setReason(r)}>
                {r}
              </button>
            ))}
          </div>
          <label>
            <span className="sr-only">Reason</span>
            <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (optional)" maxLength={300} />
          </label>
          <div className="actions">
            <button className="btn primary" type="submit" disabled={busy}>
              {mode === "decline" ? "Send decline" : "Report failure"}
            </button>
            <button className="btn" type="button" onClick={() => setMode(null)}>
              Back
            </button>
          </div>
        </form>
      )}
    </section>
  );
}

const TRIGGERS: Record<RoutingRequest["trigger"], string> = {
  submit: "First request",
  auto_retry: "Automatic retry",
  operator_retry: "Operator retry",
};

function outcome(r: RoutingRequest, now: number): { text: string; tone: string } {
  const waited = (end: string | null) => took((ms(end) - ms(r.sent_at)) / 1000);
  const said = r.outcome === "match" ? `suggested ${r.outcome_contributor?.name}` : "found no match";
  if (r.status === "pending") return { text: `Waiting, ${elapsed(since(r.sent_at, now))} so far.`, tone: "pending" };
  if (r.status === "answered") {
    if (r.handling === "rejected")
      return {
        text: `Answered after ${waited(r.answered_at)}: ${said}, but that pick couldn't be used. ${r.handling_note ?? ""}`,
        tone: "rejected",
      };
    if (r.outcome === "match")
      return { text: `Answered after ${waited(r.answered_at)}: matched ${r.outcome_contributor?.name}, offer sent.`, tone: "applied" };
    return { text: `Answered after ${waited(r.answered_at)}: no match.`, tone: "applied" };
  }
  const abandoned = `Abandoned at ${clock(r.abandoned_at)}: ${r.abandon_reason}.`;
  if (r.answered_at)
    return { text: `${abandoned} Answered late, after ${waited(r.answered_at)} (${said}). Ignored.`, tone: "late" };
  return { text: `${abandoned} No answer so far; if one comes, it will be ignored.`, tone: "abandoned" };
}

function RoutingHistory({ requests, now }: { requests: RoutingRequest[]; now: number }) {
  const rounds = [...new Set(requests.map((r) => r.round))];
  return (
    <section className="block">
      <h3>Routing requests</h3>
      {requests.length === 0 ? (
        <p className="muted">None sent yet.</p>
      ) : (
        rounds.map((round) => (
          <div key={round} className="round">
            {rounds.length > 1 && <h4>Round {round}</h4>}
            <ol className="requests">
              {requests
                .filter((r) => r.round === round)
                .map((r) => {
                  const o = outcome(r, now);
                  return (
                    <li key={r.id} className={`req req-${o.tone}`}>
                      <div className="req-head">
                        <span className="req-id">#{r.id}</span>
                        <span>{TRIGGERS[r.trigger]}</span>
                        <span className="muted">sent {clock(r.sent_at)}</span>
                      </div>
                      <p>{o.text}</p>
                      <details>
                        <summary>Who it could pick</summary>
                        <p className="muted">
                          {r.eligible.map((e) => `${e.name} (${e.load}/${e.capacity} busy)`).join(", ") || "Nobody"}
                          {r.excluded.length > 0 &&
                            `. Left out: ${r.excluded.map((e) => `${e.name}, ${e.reason}`).join("; ")}`}
                          .
                        </p>
                      </details>
                    </li>
                  );
                })}
            </ol>
          </div>
        ))
      )}
    </section>
  );
}

const ASSIGNMENT_STATUS: Record<Assignment["status"], string> = {
  offered: "Offered",
  accepted: "Accepted",
  in_progress: "In progress",
  completed: "Completed",
  declined: "Declined",
  failed: "Failed",
  withdrawn: "Withdrawn",
};

function Assignments({ assignments }: { assignments: Assignment[] }) {
  if (assignments.length === 0) return null;
  return (
    <section className="block">
      <h3>Assignments</h3>
      <ol className="assignments">
        {assignments.map((a) => (
          <li key={a.id}>
            <span className={`chip-status s-${a.status}`}>{ASSIGNMENT_STATUS[a.status]}</span>
            <span className="asg-name">{a.contributor_name}</span>
            <span className="muted">
              {a.source === "engine" ? `engine match, request #${a.routing_request_id}` : "assigned by operator"}, offered{" "}
              {clock(a.offered_at)}
              {a.end_reason ? `. ${a.end_reason[0].toUpperCase()}${a.end_reason.slice(1)}` : ""}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
