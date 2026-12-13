import { useEffect, useState } from "react";
import { api, ProjectState } from "../api";
import { copyText } from "../clipboard";

/** Above this the single document is likely to strain a local model. */
const LARGE_PROMPT_BYTES = 80_000;

type CopyTarget = "start" | "full";

/**
 * The final deliverable, in two forms: a bundle of small files plus a short
 * starter prompt (one step per agent session, D-048), or everything in a single
 * document for agents with a large context window.
 */
export default function HandoffTab({
  projectId,
  state,
  version,
}: {
  projectId: string;
  state: ProjectState;
  version: number;
}) {
  const [prompt, setPrompt] = useState<string | null>(null);
  const [error, setError] = useState("");
  // Loaded up front, not on click: browsers only allow a clipboard write
  // directly inside the click, not after a network round trip.
  const [start, setStart] = useState<string | null>(null);
  const [startError, setStartError] = useState("");
  const [copied, setCopied] = useState<CopyTarget | null>(null);
  const [copyError, setCopyError] = useState("");

  useEffect(() => {
    if (state !== "COMPLETED") return;
    // `version` bumps every few seconds. Keep the loaded text on screen while
    // refetching: blanking it collapses the page and loses the scroll position.
    // ProjectPage keys this tab by project, so a switch starts empty.
    let live = true;
    api
      .handoffText(projectId)
      .then((text) => {
        if (!live) return;
        setPrompt(text);
        setError("");
      })
      .catch((e) => live && setError(String(e)));
    api
      .bundleStartText(projectId)
      .then((text) => {
        if (!live) return;
        setStart(text);
        setStartError("");
      })
      .catch((e) => live && setStartError(String(e)));
    return () => {
      live = false;
    };
  }, [projectId, state, version]);

  if (state !== "COMPLETED")
    return (
      <p className="text-sm text-slate-500">
        The build prompt is generated once the specification is approved and the task plan is ready.
      </p>
    );

  async function copy(target: CopyTarget, text: string) {
    // copyText() has a fallback for insecure origins (http://<host>:8000),
    // where browsers disable navigator.clipboard entirely.
    if (await copyText(text)) {
      setCopied(target);
      setCopyError("");
      window.setTimeout(() => setCopied(null), 1500);
    } else {
      setCopyError("Your browser blocked clipboard access over plain HTTP. Use the downloads instead; the starter prompt is START-HERE.md in the bundle.");
    }
  }

  const bytes = prompt === null ? 0 : new TextEncoder().encode(prompt).length;
  const primary = "text-sm rounded bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 px-3 py-1 font-medium";
  const secondary = "text-sm rounded border border-slate-700 text-slate-300 hover:bg-slate-800 px-3 py-1";

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h3 className="text-sm font-semibold text-emerald-300">Build bundle</h3>
        <ol className="list-decimal pl-5 text-sm text-slate-400 space-y-1">
          <li>
            Unzip the bundle in the repository your coding agent will work in. If it has a{" "}
            <code>handoff/</code> folder from an earlier build, delete that first.
          </li>
          <li>
            Paste the starter prompt into a fresh agent session. It does one step and stops; repeat in a new session
            until every step is ticked.
          </li>
        </ol>
        <div className="flex flex-wrap gap-2">
          <a href={api.bundleUrl(projectId)} className={primary}>
            Download bundle (.zip)
          </a>
          <button onClick={() => copy("start", start ?? "")} disabled={start === null} className={primary}>
            {copied === "start" ? "Copied" : "Copy starter prompt"}
          </button>
        </div>
        {start === null && startError && <p className="text-sm text-red-400">Could not load the starter prompt: {startError}</p>}
        {copyError && <p className="text-sm text-red-400">{copyError}</p>}
      </section>

      <section className="space-y-3 border-t border-slate-800 pt-4">
        <h3 className="text-sm font-semibold text-slate-300">Everything in one prompt</h3>
        {prompt === null ? (
          error ? (
            <p className="text-sm text-red-400">Could not load the handoff prompt: {error}</p>
          ) : (
            <p className="text-sm text-slate-500">Loading the build prompt…</p>
          )
        ) : (
          <>
            <p className="text-sm text-slate-400">
              {Math.round(bytes / 1000)} KB, roughly {Math.max(1, Math.round(prompt.length / 4000))}k tokens.
            </p>
            {bytes > LARGE_PROMPT_BYTES && (
              <p role="alert" className="text-sm text-amber-300">
                This is large enough to overload a local model. Use the bundle instead.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button onClick={() => copy("full", prompt)} className={secondary}>
                {copied === "full" ? "Copied" : "Copy full prompt"}
              </button>
              <a href={api.handoffUrl(projectId)} className={secondary}>
                Download .md
              </a>
            </div>
            <pre className="whitespace-pre-wrap break-words rounded bg-slate-950 border border-slate-800 p-4 font-mono text-xs leading-relaxed max-h-[70vh] overflow-y-auto">
              {prompt}
            </pre>
          </>
        )}
      </section>
    </div>
  );
}
