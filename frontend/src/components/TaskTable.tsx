import { elapsed, lamp, since, statusLabel, type Policy, type Task } from "../lib";
import { AreaTag, Lamp, PriorityTag, WaitGauge, ago } from "./bits";

function StatusCell({ t, policy, now }: { t: Task; policy: Policy; now: number }) {
  const label = <span className={`status-label tone-${lamp(t, policy, now)}`}>{statusLabel(t, policy, now)}</span>;
  if (t.status === "routing" && t.routing) {
    return (
      <>
        {label}
        <WaitGauge routing={t.routing} policy={policy} now={now} />
      </>
    );
  }
  let sub: string | null = null;
  const who = t.assignee?.name;
  switch (t.status) {
    case "needs_attention":
      sub = t.attention_reason;
      break;
    case "offered":
      sub = `Offered to ${who} ${ago(t.assignee?.offered_at, now)}`;
      break;
    case "accepted":
      sub = `${who} accepted, not started`;
      break;
    case "in_progress":
      sub = `${who}, working for ${elapsed(since(t.assignee?.started_at, now))}`;
      break;
    case "draft":
      sub = "Not submitted";
      break;
    case "completed":
      sub = `${t.completed_by ? `By ${t.completed_by}, ` : ""}${ago(t.updated_at, now)}`;
      break;
    default:
      sub = ago(t.updated_at, now);
  }
  return (
    <>
      {label}
      {sub && <span className="status-sub">{sub}</span>}
    </>
  );
}

export function TaskTable({
  tasks,
  policy,
  now,
  selected,
  onSelect,
  emptyText,
}: {
  tasks: Task[];
  policy: Policy;
  now: number;
  selected: number | null;
  onSelect: (id: number) => void;
  emptyText: string;
}) {
  if (tasks.length === 0) return <p className="empty">{emptyText}</p>;
  return (
    <table className="task-table">
      <thead>
        <tr>
          <th className="col-lamp">
            <span className="sr-only">Signal</span>
          </th>
          <th>Task</th>
          <th className="col-status">Status</th>
          <th className="col-age">Age</th>
          <th className="col-who">Assignee</th>
        </tr>
      </thead>
      <tbody>
        {tasks.map((t) => {
          const k = lamp(t, policy, now);
          return (
            <tr
              key={t.id}
              className={`row-${k}${selected === t.id ? " selected" : ""}`}
              onClick={() => onSelect(t.id)}
            >
              <td className="col-lamp">
                <Lamp kind={k} pulse={k === "amber"} />
              </td>
              <td className="col-task">
                <button className="row-link" onClick={(e) => (e.stopPropagation(), onSelect(t.id))}>
                  {t.title}
                </button>
                <span className="task-tags">
                  <AreaTag area={t.expertise} />
                  <PriorityTag priority={t.priority} />
                </span>
              </td>
              <td className="col-status">
                <StatusCell t={t} policy={policy} now={now} />
              </td>
              <td className="col-age" title={`Created ${new Date(t.created_at).toLocaleString()}`}>
                {elapsed(since(t.created_at, now))}
              </td>
              <td className="col-who">
                {t.assignee ? t.assignee.name : <span className="muted">{t.completed_by ?? "None"}</span>}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
