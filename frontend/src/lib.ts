// Types mirror the backend's read models (backend/switchboard/views.py).

export type Status =
  | "draft"
  | "routing"
  | "needs_attention"
  | "offered"
  | "accepted"
  | "in_progress"
  | "completed"
  | "cancelled";
export type Priority = "urgent" | "high" | "normal" | "low";
export type Actor = "operator" | "engine" | "contributor" | "system";

export interface Policy {
  expected_window: number;
  auto_retry_after: number;
  auto_retry_max: number;
  engine_min_delay: number;
  engine_max_delay: number;
  engine_hang_rate: number;
}

export interface Routing {
  round: number;
  started_at: string;
  latest_sent_at: string;
  requests: number;
  open_requests: number[];
  auto_retries_used: number;
  overdue: boolean;
  stalled: boolean;
  next_auto_retry_at: string | null;
}

export interface Assignee {
  assignment_id: number;
  contributor_id: number;
  name: string;
  status: "offered" | "accepted" | "in_progress";
  source: "engine" | "operator";
  offered_at: string;
  responded_at: string | null;
  started_at: string | null;
}

export interface Task {
  id: number;
  title: string;
  description: string;
  expertise: string;
  priority: Priority;
  status: Status;
  attention_reason: string | null;
  scenario: string;
  round: number;
  version: number;
  created_at: string;
  updated_at: string;
  assignee: Assignee | null;
  routing: Routing | null;
  completed_by?: string | null;
  last_event?: { ts: string; actor: Actor; message: string } | null;
}

export interface Contributor {
  id: number;
  name: string;
  expertise: string[];
  capacity: number;
  available: boolean;
  load: number;
  assignments: { task_id: number; task_title: string; status: string }[];
}

export interface EventItem {
  id: number;
  ts: string;
  task_id?: number | null;
  task_title?: string | null;
  actor: Actor;
  type: string;
  message: string;
}

export interface EngineStats {
  in_flight: number;
  oldest_open_sent_at: string | null;
  abandoned_unanswered: number;
  median_answer_seconds: number | null;
  answers_sampled: number;
  missed_window_share: number | null;
  missed_window_sampled: number;
}

export interface Snapshot {
  server_time: string;
  server_started_at: string;
  policy: Policy;
  summary: { by_status: Partial<Record<Status, number>>; overdue: number; stalled: number; needs_attention: number };
  engine: EngineStats;
  tasks: Task[];
  contributors: Contributor[];
  events: EventItem[];
}

export interface RoutingRequest {
  id: number;
  round: number;
  trigger: "submit" | "auto_retry" | "operator_retry";
  status: "pending" | "answered" | "abandoned";
  sent_at: string;
  eligible: { id: number; name: string; load: number; capacity: number }[];
  excluded: { id: number; name: string; reason: string }[];
  abandoned_at: string | null;
  abandon_reason: string | null;
  answered_at: string | null;
  outcome: "match" | "no_match" | null;
  outcome_contributor: { id: number; name: string } | null;
  handling: "applied" | "rejected" | "ignored_late" | null;
  handling_note: string | null;
}

export interface Assignment {
  id: number;
  contributor_id: number;
  contributor_name: string;
  source: "engine" | "operator";
  routing_request_id: number | null;
  status: "offered" | "accepted" | "in_progress" | "completed" | "declined" | "failed" | "withdrawn";
  offered_at: string;
  responded_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  end_reason: string | null;
}

export interface Candidate {
  id: number;
  name: string;
  expertise: string[];
  available: boolean;
  load: number;
  capacity: number;
  matches: boolean;
  is_current: boolean;
  warnings: string[];
}

export interface TaskDetail {
  server_time: string;
  policy: Policy;
  task: Task;
  requests: RoutingRequest[];
  assignments: Assignment[];
  events: EventItem[];
  candidates: Candidate[];
}

export interface Meta {
  areas: { key: string; label: string }[];
  priorities: { key: Priority; label: string }[];
  scenarios: { key: string; label: string; description: string }[];
  policy: Policy;
}

export interface NewTask {
  title: string;
  description: string;
  expertise: string;
  priority: Priority;
  scenario: string;
  submit: boolean;
}

// ---------------------------------------------------------------------------------------------
// API client
// ---------------------------------------------------------------------------------------------
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
  ) {
    super(message);
  }
}

function describeError(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc: [...], msg: "..."}]
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        const field = d.loc?.filter((p) => p !== "body").join(".");
        return field ? `${field}: ${d.msg}` : d.msg;
      })
      .join("; ");
  }
  return fallback;
}

async function call<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    let code: string | undefined;
    try {
      const data = await res.json();
      message = describeError(data.detail, message);
      code = data.code;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message, code);
  }
  return res.json() as Promise<T>;
}

export const api = {
  meta: () => call<Meta>("GET", "/api/meta"),
  state: () => call<Snapshot>("GET", "/api/state"),
  task: (id: number) => call<TaskDetail>("GET", `/api/tasks/${id}`),
  create: (body: NewTask) => call<TaskDetail>("POST", "/api/tasks", body),
  route: (id: number, version: number) => call<TaskDetail>("POST", `/api/tasks/${id}/route`, { expected_version: version }),
  assign: (id: number, version: number, contributorId: number) =>
    call<TaskDetail>("POST", `/api/tasks/${id}/assign`, { expected_version: version, contributor_id: contributorId }),
  stopRouting: (id: number, version: number) =>
    call<TaskDetail>("POST", `/api/tasks/${id}/stop-routing`, { expected_version: version }),
  withdraw: (id: number, version: number) =>
    call<TaskDetail>("POST", `/api/tasks/${id}/withdraw`, { expected_version: version }),
  cancel: (id: number, version: number) => call<TaskDetail>("POST", `/api/tasks/${id}/cancel`, { expected_version: version }),
  priority: (id: number, priority: Priority) => call<TaskDetail>("POST", `/api/tasks/${id}/priority`, { priority }),
  respond: (assignmentId: number, action: "accept" | "decline" | "fail" | "start" | "complete", reason?: string) =>
    call<TaskDetail>("POST", `/api/assignments/${assignmentId}/${action}`, { reason: reason ?? null }),
  availability: (contributorId: number, available: boolean) =>
    call<{ ok: boolean }>("POST", `/api/contributors/${contributorId}/availability`, { available }),
  reset: () => call<{ ok: boolean }>("POST", "/api/admin/reset"),
};

// ---------------------------------------------------------------------------------------------
// Time
// ---------------------------------------------------------------------------------------------
export const ms = (iso: string | null | undefined): number => (iso ? Date.parse(iso) : NaN);

/** Whole-second durations for live timers: 7s, 2m 05s, 1h 04m, 2d 3h. */
export function elapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

/** Durations that have finished: 7.1s, 45s, 2m 05s. */
export function took(seconds: number): string {
  return seconds < 10 ? `${Math.max(0, seconds).toFixed(1)}s` : elapsed(seconds);
}

export const since = (iso: string | null | undefined, now: number): number => (now - ms(iso)) / 1000;

export function clock(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

export function windowText(p: Policy): string {
  const n = (x: number) => (x < 10 ? String(Math.round(x * 100) / 100) : x.toFixed(0));
  return `${n(p.engine_min_delay)}–${n(p.engine_max_delay)}s`;
}

export const secs = (x: number): string => (x < 10 ? `${Math.round(x * 100) / 100}s` : `${Math.round(x)}s`);

// ---------------------------------------------------------------------------------------------
// Vocabulary: how the console talks about state
// ---------------------------------------------------------------------------------------------
export type Lamp = "red" | "amber" | "blue" | "green" | "off" | "done";
export type Bucket = "needs_you" | "engine" | "reply" | "working" | "draft" | "done";

export const AREA_LABELS: Record<string, string> = {
  finance: "Finance",
  healthcare: "Healthcare",
  data_analysis: "Data analysis",
  operations: "Operations",
  legal: "Legal",
};

export const PRIORITY_LABELS: Record<Priority, string> = { urgent: "Urgent", high: "High", normal: "Normal", low: "Low" };
export const PRIORITY_RANK: Record<Priority, number> = { urgent: 0, high: 1, normal: 2, low: 3 };

/**
 * Overdue / stalled, computed from the live clock rather than taken from the last snapshot, so every
 * label, lamp and gauge agrees between polls (and while the server is unreachable).
 */
export function routingNow(r: Routing, p: Policy, now: number) {
  const waited = Math.max(0, (now - ms(r.started_at)) / 1000);
  const sinceLatest = Math.max(0, (now - ms(r.latest_sent_at)) / 1000);
  return {
    waited,
    overdue: waited > p.expected_window,
    stalled: r.next_auto_retry_at === null && sinceLatest > p.expected_window,
  };
}

const stalledNow = (t: Task, p: Policy, now: number) =>
  t.status === "routing" && !!t.routing && routingNow(t.routing, p, now).stalled;

export function bucket(t: Task, p: Policy, now: number): Bucket {
  switch (t.status) {
    case "needs_attention":
      return "needs_you";
    case "routing":
      return stalledNow(t, p, now) ? "needs_you" : "engine";
    case "offered":
      return "reply";
    case "accepted":
    case "in_progress":
      return "working";
    case "draft":
      return "draft";
    default:
      return "done";
  }
}

export const BUCKET_ORDER: Bucket[] = ["needs_you", "engine", "reply", "working", "draft", "done"];

export const BUCKET_LABELS: Record<Bucket, string> = {
  needs_you: "Needs you",
  engine: "Waiting on engine",
  reply: "Awaiting reply",
  working: "Working",
  draft: "Drafts",
  done: "Done",
};

export function lamp(t: Task, p: Policy, now: number): Lamp {
  return ({ needs_you: "red", engine: "amber", reply: "blue", working: "green", draft: "off", done: "done" } as const)[
    bucket(t, p, now)
  ];
}

export function statusLabel(t: Task, p: Policy, now: number): string {
  switch (t.status) {
    case "routing": {
      if (!t.routing) return "Waiting on engine";
      const r = routingNow(t.routing, p, now);
      if (r.stalled) return "Stalled";
      return r.overdue ? "Engine slow" : "Waiting on engine";
    }
    case "needs_attention":
      return "Needs you";
    case "offered":
      return "Awaiting reply";
    case "accepted":
      return "Accepted";
    case "in_progress":
      return "In progress";
    case "completed":
      return "Completed";
    case "cancelled":
      return "Cancelled";
    default:
      return "Draft";
  }
}

export const ACTOR_LABELS: Record<Actor, string> = {
  operator: "Operator",
  engine: "Engine",
  contributor: "Contributor",
  system: "System",
};

export function sortTasks(tasks: Task[], p: Policy, now: number): Task[] {
  return [...tasks].sort((a, b) => {
    const ba = BUCKET_ORDER.indexOf(bucket(a, p, now));
    const bb = BUCKET_ORDER.indexOf(bucket(b, p, now));
    if (ba !== bb) return ba - bb;
    if (bucket(a, p, now) === "done") return ms(b.updated_at) - ms(a.updated_at);
    const pa = PRIORITY_RANK[a.priority];
    const pb = PRIORITY_RANK[b.priority];
    if (pa !== pb) return pa - pb;
    return ms(a.created_at) - ms(b.created_at);
  });
}
