import { useState } from "react";
import { ACTOR_LABELS, AREA_LABELS, api, clock, type Snapshot } from "../lib";
import { LoadMeter, PolicyNote } from "./bits";

export function Overview({
  state,
  onSelect,
  onChanged,
  notify,
}: {
  state: Snapshot;
  onSelect: (id: number) => void;
  onChanged: () => void;
  notify: (text: string) => void;
}) {
  const [busy, setBusy] = useState<number | null>(null);

  const toggle = async (id: number, name: string, available: boolean) => {
    setBusy(id);
    try {
      await api.availability(id, available);
      notify(`${name} marked ${available ? "available" : "away"}`);
    } catch {
      notify(`Couldn't update ${name}. Check the connection and try again.`);
    } finally {
      setBusy(null);
      onChanged();
    }
  };

  return (
    <div className="panel overview">
      <section className="block">
        <h3>How routing works here</h3>
        <PolicyNote policy={state.policy} />
      </section>

      <section className="block">
        <h3>Contributors</h3>
        <ul className="people">
          {state.contributors.map((c) => (
            <li key={c.id} className={c.available ? "" : "away"}>
              <div className="person-main">
                <span className="person-name">{c.name}</span>
                <span className="person-areas">{c.expertise.map((a) => AREA_LABELS[a] ?? a).join(", ")}</span>
                {c.assignments.length > 0 && (
                  <span className="person-work">
                    {c.assignments.map((a, i) => (
                      <span key={a.task_id}>
                        {i > 0 && ", "}
                        <button className="link" onClick={() => onSelect(a.task_id)}>
                          {a.task_title}
                        </button>
                      </span>
                    ))}
                  </span>
                )}
              </div>
              <LoadMeter load={c.load} capacity={c.capacity} />
              <button
                className={`switch${c.available ? " on" : ""}`}
                role="switch"
                aria-checked={c.available}
                aria-label={`${c.name} available`}
                disabled={busy === c.id}
                onClick={() => toggle(c.id, c.name, !c.available)}
              >
                {c.available ? "Available" : "Away"}
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="block">
        <h3>Activity</h3>
        <ol className="timeline activity">
          {state.events.map((e) => (
            <li key={e.id} className={`ev ev-${e.actor}`}>
              <time dateTime={e.ts} title={new Date(e.ts).toLocaleString()}>
                {clock(e.ts)}
              </time>
              <span className="ev-actor">{ACTOR_LABELS[e.actor]}</span>
              <p>
                {e.task_id ? (
                  <button className="link ev-task" onClick={() => onSelect(e.task_id!)}>
                    {e.task_title}
                  </button>
                ) : null}
                {e.message}
              </p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
