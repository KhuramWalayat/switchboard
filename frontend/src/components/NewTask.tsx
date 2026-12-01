import { useEffect, useRef, useState } from "react";
import { ApiError, api, type Meta, type NewTask, type Priority } from "../lib";

export function NewTaskDialog({
  meta,
  onClose,
  onCreated,
}: {
  meta: Meta;
  onClose: () => void;
  onCreated: (id: number, submitted: boolean) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [form, setForm] = useState<NewTask>({
    title: "",
    description: "",
    expertise: meta.areas[0]?.key ?? "finance",
    priority: "normal",
    scenario: "random",
    submit: true,
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const d = ref.current;
    d?.showModal();
    return () => d?.close();
  }, []);

  const save = async (submit: boolean) => {
    if (!form.title.trim()) {
      setError("Give the task a title.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await api.create({ ...form, title: form.title.trim(), submit });
      onCreated(created.task.id, submit);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The server didn't respond. Nothing was created; try again.");
      setBusy(false);
    }
  };

  const scenario = meta.scenarios.find((s) => s.key === form.scenario);

  return (
    <dialog ref={ref} className="dialog" onCancel={onClose} aria-labelledby="new-task-title">
      <form
        method="dialog"
        onSubmit={(e) => {
          e.preventDefault();
          void save(true);
        }}
      >
        <h2 id="new-task-title">New task</h2>
        <label className="field">
          <span>Title</span>
          <input
            autoFocus
            value={form.title}
            maxLength={140}
            onChange={(e) => setForm({ ...form, title: e.target.value })}
            placeholder="What needs doing?"
          />
        </label>
        <label className="field">
          <span>Details</span>
          <textarea
            rows={3}
            value={form.description}
            maxLength={2000}
            onChange={(e) => setForm({ ...form, description: e.target.value })}
            placeholder="Optional context for the contributor"
          />
        </label>
        <div className="field-row">
          <label className="field">
            <span>Expertise needed</span>
            <select value={form.expertise} onChange={(e) => setForm({ ...form, expertise: e.target.value })}>
              {meta.areas.map((a) => (
                <option key={a.key} value={a.key}>
                  {a.label}
                </option>
              ))}
            </select>
          </label>
          <fieldset className="field">
            <legend>Priority</legend>
            <div className="segmented">
              {meta.priorities.map((p) => (
                <label key={p.key} className={form.priority === p.key ? "on" : ""}>
                  <input
                    type="radio"
                    name="priority"
                    value={p.key}
                    checked={form.priority === p.key}
                    onChange={() => setForm({ ...form, priority: p.key as Priority })}
                  />
                  {p.label}
                </label>
              ))}
            </div>
          </fieldset>
        </div>
        <label className="field sim-field">
          <span>Engine behaviour (simulation)</span>
          <select value={form.scenario} onChange={(e) => setForm({ ...form, scenario: e.target.value })}>
            {meta.scenarios.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
          <small>{scenario?.description} The operator view never reveals this; it&rsquo;s here to make demos repeatable.</small>
        </label>
        {error && <p className="form-error">{error}</p>}
        <div className="actions dialog-actions">
          <button className="btn primary" type="submit" disabled={busy}>
            Create and route
          </button>
          <button className="btn" type="button" disabled={busy} onClick={() => save(false)}>
            Save as draft
          </button>
          <button className="btn" type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </form>
    </dialog>
  );
}

interface Preset {
  label: string;
  scenario: string;
  tasks: Omit<NewTask, "scenario" | "submit" | "description">[];
}

const PRESETS: Preset[] = [
  { label: "Routine match", scenario: "fast", tasks: [{ title: "Reconcile monthly revenue figures", expertise: "finance", priority: "normal" }] },
  {
    label: "Urgent, engine never answers",
    scenario: "never",
    tasks: [{ title: "Check the dosing table in a trial protocol", expertise: "healthcare", priority: "urgent" }],
  },
  {
    label: "First request lost",
    scenario: "first_hangs",
    tasks: [{ title: "Segment survey respondents by churn risk", expertise: "data_analysis", priority: "high" }],
  },
  {
    label: "Very late answer",
    scenario: "late",
    tasks: [{ title: "Review a loan covenant model", expertise: "finance", priority: "high" }],
  },
  { label: "No match", scenario: "no_match", tasks: [{ title: "Audit a discharge checklist", expertise: "healthcare", priority: "normal" }] },
  {
    label: "Five tasks at once",
    scenario: "random",
    tasks: [
      { title: "Price a convertible note", expertise: "finance", priority: "high" },
      { title: "Clean a patient-reported outcomes survey", expertise: "healthcare", priority: "normal" },
      { title: "Forecast demand for a spare-parts depot", expertise: "operations", priority: "normal" },
      { title: "Explain a regression model to a client", expertise: "data_analysis", priority: "low" },
      { title: "Benchmark CFO compensation", expertise: "finance", priority: "normal" },
    ],
  },
];

export function DemoMenu({
  meta,
  onCreated,
  onReset,
}: {
  meta: Meta | null;
  onCreated: (id: number) => void;
  onReset: () => Promise<void>;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  const [busy, setBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);

  const close = () => {
    if (ref.current) ref.current.open = false;
    setConfirmReset(false);
  };

  const create = async (p: Preset) => {
    setBusy(true);
    try {
      const results = await Promise.all(p.tasks.map((t) => api.create({ ...t, description: "", scenario: p.scenario, submit: true })));
      onCreated(results[0].task.id);
      close();
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="menu" ref={ref}>
      <summary className="btn ghost">Demo scenarios</summary>
      <div className="menu-panel" role="menu">
        <p className="menu-note">Creates a task with a scripted engine response, so each case can be shown on demand.</p>
        {PRESETS.map((p) => (
          <button key={p.label} role="menuitem" className="menu-item" disabled={busy || !meta} onClick={() => create(p)}>
            <span>{p.label}</span>
            <small>
              {p.tasks.length > 1
                ? "Realistic engine behaviour for each task, all routed at the same moment."
                : meta?.scenarios.find((s) => s.key === p.scenario)?.description}
            </small>
          </button>
        ))}
        <div className="menu-sep" />
        {confirmReset ? (
          <div className="menu-confirm">
            <span>Delete everything and reload the demo data?</span>
            <button
              className="btn small danger-solid"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  await onReset();
                } finally {
                  setBusy(false);
                  close();
                }
              }}
            >
              Reset data
            </button>
            <button className="btn small" onClick={() => setConfirmReset(false)}>
              Keep data
            </button>
          </div>
        ) : (
          <button className="menu-item" role="menuitem" onClick={() => setConfirmReset(true)}>
            <span>Reset demo data…</span>
          </button>
        )}
      </div>
    </details>
  );
}
