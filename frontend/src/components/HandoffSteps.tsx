import { useEffect, useState } from "react";
import { api, HandoffStep } from "../api";
import { copyText } from "../clipboard";

function LoadError({ what, error, onRetry }: { what: string; error: string; onRetry: () => void }) {
  return (
    <p className="text-sm text-red-400">
      Could not load {what}: {error}{" "}
      <button onClick={onRetry} className="underline">
        Try again
      </button>
    </p>
  );
}

/** One step's prompt. Fetched when opened, and not refetched while being read. */
function StepPrompt({ projectId, number }: { projectId: string; number: number }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);

  useEffect(() => {
    let live = true;
    setError("");
    api
      .handoffStepText(projectId, number)
      .then((t) => live && setText(t))
      .catch((e) => live && setError(String(e)));
    return () => {
      live = false;
    };
  }, [projectId, number, attempt]);

  if (error) return <LoadError what="this prompt" error={error} onRetry={() => setAttempt((a) => a + 1)} />;
  if (text === null) return <p className="text-sm text-slate-500">Loading the prompt…</p>;

  async function copy() {
    const ok = await copyText(text ?? "");
    setCopyFailed(!ok);
    if (!ok) return;
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="space-y-2">
      <button onClick={copy} className="text-sm rounded bg-emerald-600 hover:bg-emerald-500 px-3 py-1 font-medium">
        {copied ? "Copied" : `Copy step ${number}`}
      </button>
      {copyFailed && (
        <p className="text-sm text-red-400">Your browser blocked clipboard access. Select the text below and copy it.</p>
      )}
      <pre className="whitespace-pre-wrap break-words rounded bg-slate-950 border border-slate-800 p-4 font-mono text-xs leading-relaxed max-h-[60vh] overflow-y-auto">
        {text}
      </pre>
    </div>
  );
}

/**
 * The build as one prompt per agent session (D-048). Each prompt carries the
 * spec sections it needs, so nothing has to be downloaded. Mounted only while
 * the project is COMPLETED, so a finished change request loads the new steps.
 */
export default function HandoffSteps({ projectId }: { projectId: string }) {
  const [steps, setSteps] = useState<HandoffStep[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const [saveError, setSaveError] = useState("");

  useEffect(() => {
    let live = true;
    setError("");
    api
      .handoffSteps(projectId)
      .then((s) => live && setSteps(s))
      .catch((e) => live && setError(String(e)));
    return () => {
      live = false;
    };
  }, [projectId, attempt]);

  async function setDone(step: HandoffStep, done: boolean) {
    const mark = (value: boolean) =>
      setSteps((all) => all && all.map((s) => (s.key === step.key ? { ...s, done: value } : s)));
    setSaving(step.key);
    setSaveError("");
    mark(done);
    try {
      await api.setHandoffStepDone(projectId, step.key, done);
    } catch (e) {
      mark(!done);
      setSaveError(`Could not save step ${step.number}: ${e}`);
    } finally {
      setSaving(null);
    }
  }

  const doneCount = (steps ?? []).filter((s) => s.done).length;
  const next = (steps ?? []).find((s) => !s.done);

  const group = (kind: HandoffStep["kind"], title: string) => {
    const items = (steps ?? []).filter((s) => s.kind === kind);
    if (items.length === 0) return null;
    return (
      <div className="space-y-1">
        <h4 className="text-xs font-semibold text-slate-400">{title}</h4>
        <ol className="rounded border border-slate-800 divide-y divide-slate-800">
          {items.map((s) => (
            <li key={s.number}>
              <div className="flex items-start hover:bg-slate-800">
                <label className="pl-3 py-2">
                  <input
                    type="checkbox"
                    checked={s.done}
                    disabled={saving !== null}
                    onChange={(e) => setDone(s, e.target.checked)}
                    aria-label={`Step ${s.number} done`}
                    className="h-4 w-4 align-middle accent-emerald-600"
                  />
                </label>
                <button
                  onClick={() => setOpen(open === s.number ? null : s.number)}
                  aria-expanded={open === s.number}
                  className="min-w-0 flex-1 flex items-baseline gap-3 px-3 py-2 text-left text-sm"
                >
                  <span className="w-6 shrink-0 text-right text-slate-500">{s.number}</span>
                  <span className={`min-w-0 flex-1 break-words ${s.done ? "text-slate-500 line-through" : "text-slate-200"}`}>
                    {s.title}
                    {s.note && !s.done && <span className="block text-xs text-amber-300">{s.note}</span>}
                  </span>
                  {s === next && <span className="shrink-0 text-xs font-semibold text-emerald-300">Next</span>}
                  <span className="shrink-0 text-xs text-slate-500">{Math.max(1, Math.round(s.size / 1000))} KB</span>
                </button>
              </div>
              {open === s.number && (
                <div className="px-3 pb-3">
                  <StepPrompt projectId={projectId} number={s.number} />
                </div>
              )}
            </li>
          ))}
        </ol>
      </div>
    );
  };

  return (
    <section className="space-y-3">
      <h3 className="text-sm font-semibold text-emerald-300">Build in steps</h3>
      <p className="text-sm text-slate-400">
        Open a step, copy its prompt, and paste it into a fresh agent session in your project's repository. Go in order,
        start a new session for each step, and tick each one off when the agent has finished it.
      </p>
      {error ? (
        <LoadError what="the steps" error={error} onRetry={() => setAttempt((a) => a + 1)} />
      ) : steps === null ? (
        <p className="text-sm text-slate-500">Loading the steps…</p>
      ) : (
        <>
          <p className="text-sm text-slate-300">
            {doneCount === steps.length ? `All ${steps.length} steps done` : `${doneCount} of ${steps.length} steps done`}
          </p>
          {saveError && <p className="text-sm text-red-400">{saveError}</p>}
          {group("build", "Build")}
          {group("verify", "Check the result")}
        </>
      )}
    </section>
  );
}
