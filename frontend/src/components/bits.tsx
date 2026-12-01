import type { ReactNode } from "react";
import {
  AREA_LABELS,
  PRIORITY_LABELS,
  elapsed,
  ms,
  routingNow,
  secs,
  since,
  windowText,
  type Lamp as LampKind,
  type Policy,
  type Priority,
  type Routing,
} from "../lib";

export function Lamp({ kind, pulse = false, label }: { kind: LampKind; pulse?: boolean; label?: string }) {
  return (
    <span
      className={`lamp lamp-${kind}${pulse ? " pulse" : ""}`}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    />
  );
}

export function AreaTag({ area }: { area: string }) {
  return <span className="tag tag-area">{AREA_LABELS[area] ?? area}</span>;
}

export function PriorityTag({ priority }: { priority: Priority }) {
  return <span className={`tag tag-priority p-${priority}`}>{PRIORITY_LABELS[priority]}</span>;
}

/** Capacity as lamps: one per slot, lit when taken. */
export function LoadMeter({ load, capacity }: { load: number; capacity: number }) {
  const slots = Math.max(capacity, load);
  return (
    <span className="load" role="img" aria-label={`${load} of ${capacity} slots in use`} title={`${load}/${capacity} in use`}>
      {Array.from({ length: slots }, (_, i) => (
        <span key={i} className={`slot${i < load ? " used" : ""}${i >= capacity ? " over" : ""}`} />
      ))}
    </span>
  );
}

/**
 * How long the current round has waited, drawn against what the engine normally does:
 * the shaded band is its usual answer window, the marks are retries (sent / scheduled).
 * It shows doubt as time-against-expectation, never as a guess about the outcome.
 */
export function WaitGauge({ routing, policy, now }: { routing: Routing; policy: Policy; now: number }) {
  const start = ms(routing.started_at);
  const { waited, overdue, stalled } = routingNow(routing, policy, now);
  const win = policy.expected_window;
  const retryAfter = policy.auto_retry_after > 0 ? policy.auto_retry_after : 0;
  const span = Math.max((retryAfter || win) + win, waited * 1.08);
  const pos = (s: number) => `${Math.min(100, Math.max(0, (s / span) * 100))}%`;
  const latestOffset = (ms(routing.latest_sent_at) - start) / 1000;
  const nextRetry = routing.next_auto_retry_at ? (ms(routing.next_auto_retry_at) - start) / 1000 : null;
  const open = routing.open_requests.length;
  const tone = stalled ? "stalled" : overdue ? "late" : "ok";

  let text: string;
  if (stalled) {
    text = `${elapsed(waited)}, no answer from ${open === 1 ? "the request" : `${open} requests`}`;
  } else if (open > 1) {
    text = `${elapsed(waited)}, ${open} requests open, first answer wins`;
  } else if (overdue) {
    const left = nextRetry === null ? null : Math.ceil(nextRetry - waited);
    text =
      left === null
        ? `${elapsed(waited)}, slower than usual`
        : left > 0
          ? `${elapsed(waited)}, slower than usual, retry in ${left}s`
          : `${elapsed(waited)}, retrying now`;
  } else {
    text = `${elapsed(waited)}, usually ${windowText(policy)}`;
  }

  return (
    <span className={`gauge gauge-${tone}`}>
      <span className="gauge-track" role="img" aria-label={`Waiting on the engine: ${text}`}>
        <span
          className="gauge-window"
          style={{ left: pos(policy.engine_min_delay), width: `calc(${pos(policy.engine_max_delay)} - ${pos(policy.engine_min_delay)})` }}
        />
        <span className="gauge-fill" style={{ width: pos(waited) }} />
        {latestOffset > 0.25 && <span className="gauge-mark sent" style={{ left: pos(latestOffset) }} />}
        {nextRetry !== null && <span className="gauge-mark next" style={{ left: pos(nextRetry) }} />}
      </span>
      <span className="gauge-text">{text}</span>
    </span>
  );
}

export function PolicyNote({ policy }: { policy: Policy }) {
  const w = windowText(policy);
  const retry = policy.auto_retry_after > 0;
  return (
    <div className="policy">
      <p>
        The engine usually answers in {w}. About {Math.round(policy.engine_hang_rate * 100)}% of requests never answer,
        and a slow request looks exactly like a lost one.
      </p>
      <p>
        After {secs(policy.expected_window)} a request is marked slow.
        {retry
          ? ` At ${secs(policy.auto_retry_after)} with no answer, one more request goes out automatically. Both stay open and the first answer wins. If that one is silent too, the task stalls and waits for you.`
          : " Automatic retries are off, so slow requests wait for you."}
      </p>
      <p>
        Answers that arrive after a round has ended, because you stepped in or another request answered first, are
        kept in the history but never applied. People who declined or failed a task aren&rsquo;t offered it again by
        routing; you can still assign them by hand.
      </p>
    </div>
  );
}

export function Notice({ tone, children, onDismiss }: { tone: "red" | "amber"; children: ReactNode; onDismiss?: () => void }) {
  return (
    <div className={`notice notice-${tone}`} role="alert">
      <div>{children}</div>
      {onDismiss && (
        <button className="icon-btn" onClick={onDismiss} aria-label="Dismiss">
          ×
        </button>
      )}
    </div>
  );
}

export const ago = (iso: string | null | undefined, now: number) => `${elapsed(since(iso, now))} ago`;
