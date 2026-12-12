import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { api, postJson } from "../../api";
import { intentOf, STEP_STATUS } from "../data/intents";
import { Dialog } from "../layout/Dialog";
import { noteRunning, noteWorkflowChanged, runningStep, useRunningStep, useWorkflowGeneration } from "../../lib/workflow";
import { isOpen, navigateHref } from "../../utils/navigation";

/**
 * The walkthrough's steps (GOAL_HOME H12), loaded when the panel first opens: the server's labels,
 * statuses and order (`GET /ui-state/walkthrough`, H12a). A step that runs confirms first, then
 * sends one request; one with a link opens its page in this one; one the server says cannot be
 * taken now shows why, and its Run is disabled. Nothing here names a step: what each offers is in
 * its `run`, `href` and `reason`. It asks on open, on Refresh, and whenever this page changes the
 * workflow (a run here, Command Center, a decision in Ops); an older answer never replaces a newer,
 * and a failed one keeps the steps. A run in flight is the page's (`lib/workflow.ts`), so a panel
 * closed and opened again meanwhile still waits for it.
 */

type Run = { method: "GET" | "POST"; path: string; effect: string; download?: string };
type Step = { id: string; label: string; status: string; href?: string | null; run?: Run | null; reason?: string | null };
type Walkthrough = { title: string; current_step: string | null; steps: Step[] };

/** What a failed request says: the status and the server's detail, or that none answered. */
function said(problem: unknown): string {
  const text = problem instanceof Error ? problem.message : String(problem);
  const answered = /^(\d{3}) ([^:]*):\s*([\s\S]*)$/.exec(text);
  if (!answered) return "the backend could not be reached";
  let detail = answered[3];
  try {
    const body = JSON.parse(detail) as { detail?: unknown };
    const inner = body.detail as { message?: string } | string | undefined;
    detail = typeof inner === "string" ? inner : inner?.message ?? detail;
  } catch { /* not JSON: the text as sent */ }
  return `${answered[1]} ${answered[2]}`.trim() + (detail ? `: ${detail}` : "");
}

const modified = (event: MouseEvent) => event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;

/** Whether a step's link names the page already open, where following it would do nothing. */
function here(href: string): boolean {
  const url = new URL(href, window.location.origin);
  const view = url.pathname.match(/^\/workspace\/([^/]+)$/)?.[1];
  return Boolean(view) && isOpen(view as string, Object.fromEntries(url.searchParams));
}

export function WalkthroughPanel({ onFollowed }: { onFollowed: () => void }) {
  const ids = useId();
  const list = useRef<HTMLOListElement>(null);
  const turn = useRef(0);          // an answer older than the last asked never replaces it
  const mounted = useRef(false);
  const [answer, setAnswer] = useState<{ page?: Walkthrough; error?: string } | null>(null);
  const running = useRunningStep();
  const [confirming, setConfirming] = useState<Step | null>(null);
  const [alert, setAlert] = useState("");
  const [status, setStatus] = useState("");
  const generation = useWorkflowGeneration();

  const ask = useCallback(async () => {
    const mine = ++turn.current;
    try {
      const page = await api<Walkthrough>("/ui-state/walkthrough");
      if (!page || !Array.isArray(page.steps)) throw new Error("the server sent no steps");
      if (mine === turn.current) setAnswer({ page });
    } catch (problem) {
      if (mine !== turn.current) return;
      const why = problem instanceof Error && problem.message === "the server sent no steps" ? problem.message : said(problem);
      setAnswer((before) => ({ page: before?.page, error: why }));
    }
  }, []);
  useEffect(() => { void ask(); }, [ask, generation]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // Where focus was among the steps before this render. If the render takes it away (a Run disabled
  // by the answer after a run, a step the answer no longer holds), the step in its place takes it.
  const held = useRef<{ id: string; index: number } | null>(null);
  // The step whose confirm just closed: focus was in the dialog, not the steps, so the render did
  // not hold it; if the answer disabled that step's Run meanwhile, focus goes to its step.
  const returning = useRef<{ id: string; index: number } | null>(null);
  const holder = list.current && document.activeElement instanceof HTMLElement && list.current.contains(document.activeElement)
    ? document.activeElement.closest<HTMLElement>("li[data-step]") : null;
  if (holder) held.current = { id: holder.dataset.step || "", index: Array.from(list.current?.children || []).indexOf(holder) };
  else if (!list.current?.contains(document.activeElement)) held.current = null;
  useLayoutEffect(() => {
    const was = held.current ?? returning.current;
    returning.current = null;
    // A button the render disabled still holds focus until the browser moves it to the page, a frame
    // later: it counts as fallen now.
    const active = document.activeElement as HTMLButtonElement | null;
    const fallen = !active || active === document.body || active.disabled === true;
    if (!was || !list.current || !fallen) return;
    const rows = Array.from(list.current.querySelectorAll<HTMLElement>(":scope > li[data-step]"));
    (rows.find((row) => row.dataset.step === was.id) ?? rows[Math.min(was.index, rows.length - 1)] ?? list.current).focus({ preventScroll: true });
  });

  async function execute(step: Step) {
    const run = step.run;
    if (!run || runningStep() || !run.path.startsWith("/") || run.path.startsWith("//")) return;
    noteRunning(step.id);
    setAlert("");
    setStatus("");
    try {
      if (run.method === "POST") await postJson(run.path, {});
      else {
        const text = await api<string>(run.path);
        const url = URL.createObjectURL(new Blob([typeof text === "string" ? text : JSON.stringify(text)], { type: "text/markdown" }));
        const link = document.createElement("a");
        link.href = url;
        link.download = run.download || "download";
        link.click();
        URL.revokeObjectURL(url);
      }
      setStatus(`Ran “${step.label}”.`);
      // Every surface on screen asks again, this panel among them.
      noteWorkflowChanged();
    } catch (problem) {
      setAlert(`“${step.label}” did not run: ${said(problem)}`);
      // Closed meanwhile, there is no panel to ask for.
      if (mounted.current) void ask();
    } finally {
      noteRunning("");
    }
  }

  function closeConfirm(step: Step) {
    returning.current = { id: step.id, index: answer?.page?.steps.findIndex((each) => each.id === step.id) ?? 0 };
    setConfirming(null);
  }

  function follow(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (modified(event)) return;
    event.preventDefault();
    navigateHref(href);
    onFollowed();
  }

  const page = answer?.page;
  const failure = answer?.error ? `The walkthrough could not be ${page ? "refreshed" : "loaded"}: ${answer.error}` : "";
  // A run's refusal and a failed read after it are both said: the newer never hides behind the older.
  const spoken = [alert, failure].filter(Boolean).join(" ");
  return (
    <div className="shell-walkthrough-body">
      {page ? <h2 className="shell-walkthrough-title">{page.title}</h2> : null}
      {/* Both there before they speak, so a screen reader hears what each comes to say. */}
      <p className="shell-walkthrough-alert" role="alert">{spoken}</p>
      <p className="shell-walkthrough-said" role="status">{status}</p>
      {!page && !answer?.error ? <p className="shell-walkthrough-loading">Loading steps...</p> : null}
      {page ? (
        <ol ref={list} className="shell-walkthrough-steps" aria-label="Steps">
          {page.steps.map((step, index) => {
            const reasonId = `${ids}-${index}`;
            const pressed = running === step.id;
            return (
              <li key={step.id} data-step={step.id} tabIndex={-1} aria-current={step.id === page.current_step ? "step" : undefined}>
                <span className="shell-walkthrough-number" aria-hidden="true">{index + 1}</span>
                <span className="shell-walkthrough-label">{step.label}</span>
                <span className="shell-walkthrough-status" data-intent={intentOf(STEP_STATUS, step.status)}>{step.status}</span>
                {step.run ? (
                  <button type="button" className="shell-walkthrough-run" aria-label={`Run ${step.label}`}
                          disabled={Boolean(step.reason) || (Boolean(running) && !pressed)} aria-disabled={pressed || undefined} aria-busy={pressed || undefined}
                          aria-describedby={step.reason ? reasonId : undefined}
                          onClick={() => { if (!runningStep()) setConfirming(step); }}>Run</button>
                ) : step.href && !step.reason ? (
                  // The page already open is said so; following it moves nothing, and covering, the panel closes.
                  <a className="shell-walkthrough-open" href={step.href} aria-current={here(step.href) ? "page" : undefined}
                     aria-label={`Open ${step.label}${here(step.href) ? " (open)" : ""}`} onClick={(event) => follow(event, step.href as string)}>
                    Open{here(step.href) ? <span className="shell-walkthrough-here"> (open)</span> : null}
                  </a>
                ) : null}
                {step.reason ? <p id={reasonId} className="shell-walkthrough-reason">{step.reason}</p> : null}
              </li>
            );
          })}
        </ol>
      ) : null}
      <button type="button" className="shell-walkthrough-refresh" onClick={() => { setAlert(""); void ask(); }}>Refresh</button>
      {/* On the page, not in the panel: out of its dark text and, over the app, its layer. */}
      {confirming?.run ? createPortal(
        <Dialog className="shell-walkthrough-confirm" label={`Run “${confirming.label}”?`} onClose={() => closeConfirm(confirming)}>
          <h2>Run “{confirming.label}”?</h2>
          <p>{confirming.run.effect}</p>
          <div className="button-row">
            <button type="button" onClick={() => closeConfirm(confirming)}>Cancel</button>
            <button type="button" className="primary" onClick={() => { const step = confirming; closeConfirm(step); void execute(step); }}>Run</button>
          </div>
        </Dialog>,
        document.body,
      ) : null}
    </div>
  );
}
