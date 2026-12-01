import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, ms, type Snapshot, type TaskDetail } from "./lib";

export type Connection = "connecting" | "live" | "lost";

export interface Live {
  state: Snapshot | null;
  connection: Connection;
  lostSince: number | null;
  /** server clock minus browser clock, in ms (so timers agree with the server) */
  offset: number;
  /** set when the server's start time changes between polls, i.e. it restarted */
  restartedAt: string | null;
  refresh: () => void;
}

const POLL_MS = 1500;

/** Polls the operation snapshot. All state lives on the server, so a refresh loses nothing. */
export function useLive(): Live {
  const [state, setState] = useState<Snapshot | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [lostSince, setLostSince] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);
  const [restartedAt, setRestartedAt] = useState<string | null>(null);
  const kick = useRef<() => void>(() => undefined);
  const startedAt = useRef<string | null>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    let failures = 0;
    let inflight = false;
    let again = false;

    const poll = async () => {
      if (inflight) {
        again = true;
        return;
      }
      inflight = true;
      window.clearTimeout(timer);
      try {
        const snap = await api.state();
        if (stopped) return;
        const skew = ms(snap.server_time) - Date.now();
        setOffset((prev) => (Math.abs(prev - skew) > 250 ? skew : prev));
        if (startedAt.current && startedAt.current !== snap.server_started_at) setRestartedAt(snap.server_started_at);
        startedAt.current = snap.server_started_at;
        setState(snap);
        setConnection("live");
        setLostSince(null);
        failures = 0;
      } catch {
        if (stopped) return;
        failures += 1;
        setConnection("lost");
        setLostSince((prev) => prev ?? Date.now());
      } finally {
        inflight = false;
        if (!stopped) {
          // Back off gently while the server is down, but not so far that recovery feels slow.
          const delay = again ? 0 : failures ? Math.min(POLL_MS * 2 ** failures, 3000) : POLL_MS;
          again = false;
          timer = window.setTimeout(poll, delay);
        }
      }
    };
    kick.current = () => void poll();
    void poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, []);

  const refresh = useCallback(() => kick.current(), []);
  return { state, connection, lostSince, offset, restartedAt, refresh };
}

/** The current time on the server's clock, re-rendering every `everyMs`. */
export function useNow(offset: number, everyMs = 500): number {
  const [now, setNow] = useState(() => Date.now() + offset);
  useEffect(() => {
    setNow(Date.now() + offset);
    const id = window.setInterval(() => setNow(Date.now() + offset), everyMs);
    return () => window.clearInterval(id);
  }, [offset, everyMs]);
  return now;
}

/** The selected task lives in the URL hash, so a browser refresh keeps it open. */
export function useSelectedTask(): [number | null, (id: number | null) => void] {
  const read = () => {
    const m = window.location.hash.match(/^#task-(\d+)$/);
    return m ? Number(m[1]) : null;
  };
  const [id, setId] = useState<number | null>(read);
  useEffect(() => {
    const onHash = () => setId(read());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const select = useCallback((next: number | null) => {
    const url = window.location.pathname + window.location.search + (next === null ? "" : `#task-${next}`);
    window.history.replaceState(null, "", url);
    setId(next);
  }, []);
  return [id, select];
}

/** One task's full story, refetched whenever the snapshot changes (`pulse`). */
export function useTaskDetail(id: number, pulse: string | undefined) {
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const ticket = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++ticket.current;
    try {
      const d = await api.task(id);
      if (mine === ticket.current) {
        setDetail(d);
        setMissing(false);
      }
    } catch (e) {
      if (mine === ticket.current && e instanceof ApiError && e.status === 404) setMissing(true);
    }
  }, [id]);

  /** Use a fresher detail (e.g. an action's response) and drop any older request still in flight. */
  const accept = useCallback((d: TaskDetail) => {
    ticket.current += 1;
    setDetail(d);
    setMissing(false);
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, pulse]);

  return { detail: detail && detail.task.id === id ? detail : null, missing, reload, accept };
}
