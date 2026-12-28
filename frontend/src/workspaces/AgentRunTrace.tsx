import { useEffect, useMemo, useState, type ReactNode } from "react";
import { FlaskConical, Save, ThumbsDown, ThumbsUp, X } from "lucide-react";
import { EmptyState, ErrorBanner, KeyValueGrid, LoadingState, Panel, StatusBadge } from "../components/data/DataDisplay";
import { serverMessage } from "../lib/serverMessage";
import type { JsonObject, JsonValue } from "../types";
import { listEvalSuites, type EvalSuite } from "../api/evalSuitesApi";
import {
  getRunFeedback,
  getRunTrace,
  rateRun,
  unrateRun,
  saveRunAsCase,
  type RunFeedback,
  type RunTrace,
  type ToolResult,
  type TraceStep
} from "../api/agentVersionsApi";

/**
 * One agent run's trace (G5 of PLAN_EVALS_ROUND_2026-12-28, over G2's `GET /aip/agents/runs/{id}/trace`):
 * the request, each model round with its tool calls and proposals in order, the answer and the totals.
 * When the model read sensitive values this reader is not cleared to see, the server hides the answer,
 * the arguments and the parameters, and the panel says so. Below the steps: this person's rating of the
 * run, and "save as eval case", which appends the run to a model-mode suite of the same agent.
 */

const COMMENT_MAX = 2000;

const text = (value: JsonValue | undefined): string => (value === null || value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value));
const num = (value: JsonValue | undefined): number | null => (typeof value === "number" ? value : null);
const ms = (value: JsonValue | number | null | undefined) => (typeof value === "number" ? `${value.toLocaleString()} ms` : "not recorded");
const formatTime = (epoch?: number | null) => (epoch ? new Date(epoch * 1000).toLocaleString() : "not recorded");

function tokens(value: JsonValue | undefined | { input: number | null; output: number | null; total: number | null } | null): string {
  if (!value || typeof value !== "object" || Array.isArray(value)) return "not recorded";
  const entry = value as { input?: JsonValue; output?: JsonValue; total?: JsonValue };
  const part = (label: string, count?: JsonValue) => (typeof count === "number" ? `${count.toLocaleString()} ${label}` : "");
  return [part("in", entry.input), part("out", entry.output), part("total", entry.total)].filter(Boolean).join(", ") || "not recorded";
}

const KIND_LABEL: Record<string, string> = {
  request: "Request", model_round: "Model round", tool_call: "Tool call", proposal: "Proposal", tool_limit: "Tool-call cap",
  stopped: "Stopped early", model_error: "Model error", answer: "Answer"
};

/** A JSON value in full, scrolled in place rather than cut. */
function Json({ value, label }: { value: JsonValue | undefined; label: string }) {
  if (value === "***") return <span className="trace-hidden-value">*** (hidden from you)</span>;
  return <pre className="trace-json" role="region" tabIndex={0} aria-label={label}>{JSON.stringify(value ?? null, null, 2)}</pre>;
}

function Fields({ rows }: { rows: Array<[string, ReactNode] | null | false> }) {
  const shown = rows.filter((row): row is [string, ReactNode] => !!row);
  return (
    <dl className="trace-fields">
      {shown.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
  );
}

/** The ids a tool returned: every one the server listed, and how many it left out. */
function Ids({ result }: { result: ToolResult }) {
  const ids = result.ids || [];
  if (!ids.length) return <>none</>;
  return <>{ids.join(", ")}{result.ids_truncated ? ` and ${result.ids_truncated.toLocaleString()} more, not listed by the server` : ""}</>;
}

function StepBody({ step }: { step: TraceStep }) {
  switch (step.kind) {
    case "request": {
      const retrieval = (step.retrieval && typeof step.retrieval === "object" && !Array.isArray(step.retrieval) ? step.retrieval : {}) as JsonObject;
      return (
        <>
          <p className="trace-text">{text(step.prompt) || "No prompt."}</p>
          <Fields rows={[
            ["Model", [text(step.provider_id), text(step.model_name)].filter(Boolean).join(" · ") || (step.mode === "keyword" ? "none: keyword selection" : "not recorded")],
            ["Sensitive values", text(step.sensitive_context) === "raw" ? "sent to the model (raw)" : text(step.sensitive_context) || "none"],
            ["Retrieved objects", String(num(retrieval.retrieved_object_count) ?? 0)],
            Array.isArray(retrieval.object_types) && retrieval.object_types.length ? ["Object types", retrieval.object_types.map(text).join(", ")] : null,
            step.parameters !== undefined ? ["Parameters", <Json value={step.parameters} label="Request parameters" />] : null
          ]} />
        </>
      );
    }
    case "model_round":
      return (
        <Fields rows={[
          ["Finish reason", text(step.finish_reason) || "not recorded"],
          ["Duration", ms(step.duration_ms)],
          ["Tokens", tokens(step.tokens)],
          ["Tool calls asked", `${num(step.requested_tool_calls) ?? 0} asked, ${num(step.ran_tool_calls) ?? 0} ran`],
          Array.isArray(step.tool_calls) && step.tool_calls.length ? ["Tools", step.tool_calls.map(text).join(", ")] : null,
          step.request_id ? ["Request id", text(step.request_id)] : null
        ]} />
      );
    case "tool_call":
    case "tool_limit": {
      const result = (step.result && typeof step.result === "object" && !Array.isArray(step.result) ? step.result : {}) as ToolResult;
      const counts = [
        typeof result.count === "number" ? `${result.count} matched` : "",
        typeof result.returned === "number" ? `${result.returned} returned` : "",
        typeof result.row_count === "number" ? `${result.row_count} rows` : "",
        typeof result.group_count === "number" ? `${result.group_count} groups` : ""
      ].filter(Boolean).join(", ");
      return (
        <Fields rows={[
          step.kind === "tool_call" ? ["Arguments", <Json value={step.arguments} label={`Arguments of ${text(step.name)}`} />] : null,
          ["Duration", ms(step.duration_ms)],
          step.policy_decision ? ["Policy", text(step.policy_decision)] : null,
          step.is_error ? ["Error", <span className="trace-error">{[result.status, result.error].filter((part) => part !== undefined && part !== "").join(": ") || "failed"}</span>] : null,
          counts ? ["Result", counts] : null,
          ["Result ids", <Ids result={result} />],
          result.citations?.length ? ["Citable", result.citations.join(", ")] : null
        ]} />
      );
    }
    case "proposal":
      return (
        <Fields rows={[
          ["Action", text(step.action_type_id)],
          ["Parameters", <Json value={step.parameters} label={`Parameters of ${text(step.action_type_id)}`} />],
          ["Approval", step.sandboxed ? `sandboxed as ${text(step.sandbox_proposal_id) || "a sandbox proposal"}: no approval request was opened`
            : step.approval_request_id ? `approval request ${text(step.approval_request_id)}` : "no approval request"],
          step.policy_decision ? ["Policy", text(step.policy_decision)] : null
        ]} />
      );
    case "stopped":
      return <p className="trace-error">The tool loop stopped early: {text(step.reason) || "no reason recorded"}.</p>;
    case "model_error":
      return <p className="trace-error">{[text(step.error_type), text(step.message)].filter(Boolean).join(": ") || "The model call failed."}</p>;
    case "answer":
      return (
        <>
          <p className="trace-text">{text(step.text) || "The model gave no words."}</p>
          {Array.isArray(step.citations) && step.citations.length ? <p className="trace-muted">Cites {step.citations.map(text).join(", ")}</p> : null}
        </>
      );
    default:
      return <Json value={step} label={`Step ${step.seq}`} />;
  }
}

function stepTitle(step: TraceStep): string {
  const label = KIND_LABEL[step.kind] || step.kind;
  if (step.kind === "model_round") return `${label} ${text(step.round)}`;
  if (step.kind === "tool_call") return `${label}: ${text(step.name)}`;
  if (step.kind === "proposal") return `${label}: ${text(step.action_type_id)}`;
  return label;
}

function stepBadge(step: TraceStep) {
  if (step.kind === "model_round") return <StatusBadge value={text(step.status) || "unknown"} intent={step.status === "SUCCEEDED" ? "success" : step.status === "FAILED" ? "danger" : "neutral"} />;
  if (step.kind === "tool_call") return <StatusBadge value={step.is_error ? "failed" : "ok"} intent={step.is_error ? "danger" : "success"} />;
  if (step.kind === "tool_limit" || step.kind === "stopped") return <StatusBadge value="cut" intent="warning" />;
  if (step.kind === "model_error") return <StatusBadge value="failed" intent="danger" />;
  if (step.kind === "proposal") return <StatusBadge value={step.sandboxed ? "sandboxed" : "proposed"} intent="neutral" />;
  return null;
}

export interface TraceTarget {
  runId: string;
  /** The version the run used, when the screen that opened it knows; the trace does not carry it. */
  version?: number | null;
}

export function AgentRunTrace({ target, canEdit, onClose, onOpenVersion }: {
  target: TraceTarget; canEdit: boolean; onClose: () => void; onOpenVersion?: (version: number) => void;
}) {
  const [trace, setTrace] = useState<RunTrace | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let open = true;
    setTrace(null); setError(""); setLoading(true);
    getRunTrace(target.runId)
      .then((body) => { if (open) setTrace(body); })
      .catch((cause) => { if (open) setError(serverMessage(cause)); })
      .finally(() => { if (open) setLoading(false); });
    return () => { open = false; };
  }, [target.runId]);

  const totals = trace?.totals;
  return (
    <Panel title={`Trace of run ${target.runId}`} ariaLabel="Run trace" className="trace-panel"
      action={<button aria-label="Close the trace" title="Close the trace" onClick={onClose}><X size={15} /></button>}>
      <ErrorBanner message={error} />
      {loading ? <LoadingState label="Loading the run's trace..." /> : null}
      {trace ? (
        <>
          {trace.hidden ? (
            <p className="trace-hidden" role="note">
              This run read sensitive values you are not cleared to see. Its answer, its tool arguments and its proposals' parameters are hidden from you.
            </p>
          ) : null}
          <KeyValueGrid data={{
            agent: text(trace.request.agent_name) ? `${text(trace.request.agent_name)} (${trace.agent_id})` : trace.agent_id,
            version: typeof target.version === "number" ? `version ${target.version}` : "not known here",
            mode: trace.mode === "model" ? "model" : "keyword selection, no model",
            model: [text(trace.request.provider_id), text(trace.request.model_name)].filter(Boolean).join(" · ") || "none",
            started: formatTime(trace.created_at),
            ended: totals?.stopped ? (totals.stopped === "answered" ? "answered" : `stopped early: ${totals.stopped}`) : trace.mode === "model" ? "not recorded" : "answered",
            rounds: totals?.rounds ?? 0,
            tool_calls: `${totals?.tool_calls ?? 0}${totals?.skipped_tool_calls ? `, ${totals.skipped_tool_calls} dropped by the cap` : ""}`,
            proposals: totals?.proposals ?? 0,
            errors: totals?.errors ?? 0,
            tokens: tokens(totals?.tokens ?? null),
            model_time: ms(totals?.model_time_ms),
            tool_time: ms(totals?.tool_time_ms),
            wall_time: typeof totals?.wall_time_ms === "number" ? ms(totals.wall_time_ms) : typeof totals?.wall_time_seconds === "number" ? `${totals.wall_time_seconds} s` : "not recorded",
            gateway_run: trace.gateway_run ? `${trace.gateway_run.id} · ${trace.gateway_run.status}` : "none",
            decision: trace.policy_decision || "none"
          }} />
          {typeof target.version === "number" && onOpenVersion ? (
            <div className="button-row"><button onClick={() => onOpenVersion(target.version as number)}>Open version {target.version}</button></div>
          ) : null}
          {trace.errors.length ? (
            <ul className="trace-errors" aria-label="Errors">
              {trace.errors.map((item, index) => <li key={index}>{[item.kind, item.tool, item.message || item.reason].filter(Boolean).join(": ")}</li>)}
            </ul>
          ) : null}
          <h3 className="eval-subheading">Steps</h3>
          <ol className="trace-steps" aria-label="Steps">
            {trace.steps.map((step) => (
              <li key={step.seq} className="trace-step" data-kind={step.kind} aria-label={`Step ${step.seq}: ${stepTitle(step)}`}>
                <header>
                  <span className="trace-seq">{step.seq}</span>
                  <strong>{stepTitle(step)}</strong>
                  {typeof step.round === "number" && step.kind !== "model_round" ? <small>round {step.round}</small> : null}
                  {stepBadge(step)}
                </header>
                <StepBody step={step} />
              </li>
            ))}
          </ol>
          {!trace.steps.length ? <EmptyState inline>The run recorded no steps.</EmptyState> : null}
          <RunRating key={`rate-${trace.run_id}`} runId={trace.run_id} />
          <SaveAsCase key={`case-${trace.run_id}`} trace={trace} canEdit={canEdit} />
        </>
      ) : null}
    </Panel>
  );
}

/** This person's rating of the run, the run's counts, and a comment; rating again replaces both. */
function RunRating({ runId }: { runId: string }) {
  const [feedback, setFeedback] = useState<RunFeedback | null>(null);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let open = true;
    setFeedback(null); setError(""); setNotice("");
    getRunFeedback(runId).then((body) => {
      if (!open) return;
      setFeedback(body); setComment(body.mine?.comment || "");
    }, (cause) => { if (open) setError(serverMessage(cause)); });
    return () => { open = false; };
  }, [runId]);

  const mine = feedback?.mine?.rating ?? 0;
  const rate = (rating: 1 | -1, words: string) => {
    if (comment.length > COMMENT_MAX) { setError(`A comment is at most ${COMMENT_MAX.toLocaleString()} characters.`); return; }
    setBusy(true); setError(""); setNotice("");
    rateRun(runId, rating, words.trim() || null)
      .then(() => getRunFeedback(runId))
      .then((body) => {
        setFeedback(body);
        setNotice(`${rating === 1 ? "Thumbs up" : "Thumbs down"} saved${words.trim() ? " with your comment" : ""}.`);
      })
      .catch((cause) => setError(serverMessage(cause)))
      .finally(() => setBusy(false));
  };

  /** Pressing the saved rating again takes it back, with its comment; the other one replaces it. */
  const press = (rating: 1 | -1) => {
    if (mine !== rating) { rate(rating, comment); return; }
    setBusy(true); setError(""); setNotice("");
    unrateRun(runId)
      .then((body) => {
        setFeedback({ run_id: body.run_id, agent_id: body.agent_id, mine: null, up: body.up, down: body.down });
        setComment("");
        setNotice(`Your ${rating === 1 ? "thumbs up" : "thumbs down"} was removed.`);
      })
      .catch((cause) => setError(serverMessage(cause)))
      .finally(() => setBusy(false));
  };

  return (
    <div className="trace-section" role="group" aria-label="Your feedback on this run">
      <h3 className="eval-subheading">Feedback</h3>
      <ErrorBanner message={error} />
      <p className="trace-muted">
        {feedback ? `${feedback.up} up, ${feedback.down} down on this run. ${mine ? `Your rating: ${mine === 1 ? "thumbs up" : "thumbs down"}.` : "You have not rated it."}` : "Reading the run's feedback..."}
      </p>
      <div className="button-row">
        <button aria-pressed={mine === 1} disabled={busy || !feedback} title={mine === 1 ? "Press again to take back your thumbs up" : undefined} onClick={() => press(1)}><ThumbsUp size={14} />Thumbs up</button>
        <button aria-pressed={mine === -1} disabled={busy || !feedback} title={mine === -1 ? "Press again to take back your thumbs down" : undefined} onClick={() => press(-1)}><ThumbsDown size={14} />Thumbs down</button>
      </div>
      <label className="trace-comment"><span>Comment (optional, kept with your rating)</span>
        <textarea aria-label="Feedback comment" rows={2} maxLength={COMMENT_MAX} value={comment} onChange={(event) => setComment(event.target.value)} />
      </label>
      <div className="button-row">
        <button disabled={busy || !mine} onClick={() => rate(mine as 1 | -1, comment)}><Save size={14} />Save comment</button>
        {!mine ? <span className="trace-muted">Rate the run first; the comment is saved with the rating.</span> : null}
      </div>
      <p className="inline-success" role="status">{notice}</p>
    </div>
  );
}

/** Appends the run to a model-mode suite of the same agent, with the expectations chosen here. */
function SaveAsCase({ trace, canEdit }: { trace: RunTrace; canEdit: boolean }) {
  const [suites, setSuites] = useState<EvalSuite[] | null>(null);
  const [suitesError, setSuitesError] = useState("");
  const [suiteId, setSuiteId] = useState("");
  const [caseId, setCaseId] = useState("");
  const [tools, setTools] = useState(true);
  const [proposed, setProposed] = useState(true);
  const [toolArgs, setToolArgs] = useState(false);
  const [phrases, setPhrases] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let open = true;
    setSuites(null); setSuitesError("");
    listEvalSuites(trace.project_id).then((rows) => { if (open) setSuites(rows); }, (cause) => { if (open) setSuitesError(serverMessage(cause)); });
    return () => { open = false; };
  }, [trace.project_id]);

  // The suites a run can join: the same agent's, run through its model (a keyword suite refuses the case).
  const usable = useMemo(() => (suites || []).filter((suite) => suite.target_agent_id === trace.agent_id && suite.criteria?.mode === "model"), [suites, trace.agent_id]);
  useEffect(() => { if (!usable.some((suite) => suite.id === suiteId)) setSuiteId(usable[0]?.id || ""); }, [usable]);

  const save = () => {
    if (!suiteId) { setError("Choose the suite the case goes into."); return; }
    setBusy(true); setError(""); setNotice("");
    const answerContains = phrases.split(",").map((item) => item.trim()).filter(Boolean);
    saveRunAsCase(trace.run_id, suiteId, caseId.trim(), { tools, proposed_action: proposed, tool_args: toolArgs, answer_contains: answerContains })
      .then((saved) => {
        const name = usable.find((suite) => suite.id === saved.suite_id)?.display_name || saved.suite_id;
        const expects = [
          Array.isArray(saved.case.expect_tools) ? `tools ${saved.case.expect_tools.map(text).join(", ")}` : "",
          saved.case.expect_proposed_action ? "the proposed action" : "",
          saved.case.expect_tool_args ? "the tool arguments" : "",
          Array.isArray(saved.case.expect_answer_contains) ? `an answer with ${saved.case.expect_answer_contains.map(text).join(", ")}` : ""
        ].filter(Boolean).join("; ");
        setNotice(`Saved as case ${text(saved.case.id)} of ${name}, which now has ${saved.case_count} case${saved.case_count === 1 ? "" : "s"}. It expects ${expects || "nothing beyond the prompt"}.`);
        setCaseId("");
      })
      .catch((cause) => setError(serverMessage(cause)))
      .finally(() => setBusy(false));
  };

  const keyword = trace.mode !== "model";
  return (
    <div className="trace-section" role="group" aria-label="Save as eval case">
      <h3 className="eval-subheading">Save as eval case</h3>
      <p className="trace-muted">Keeps this run as a test: its prompt becomes a case of a model-mode suite of {trace.agent_id}, expecting what the run did.</p>
      <ErrorBanner message={suitesError || error} />
      {keyword ? <p className="trace-muted" role="note">This run used keyword selection, not a model, so it cannot become a model-mode case.</p> : null}
      {!keyword && suites && !usable.length ? (
        <p className="trace-muted" role="note">No model-mode suite grades {trace.agent_id}. Create one on Agent Evals, then save the run into it.</p>
      ) : null}
      {!canEdit ? <p className="trace-muted" role="note">Saving a case needs edit in this project.</p> : null}
      <div className="trace-case-form">
        <label><span>Suite</span><select aria-label="Suite for the case" value={suiteId} disabled={keyword || !usable.length} onChange={(event) => setSuiteId(event.target.value)}>
          {!usable.length ? <option value="">No model-mode suite</option> : null}
          {usable.map((suite) => <option key={suite.id} value={suite.id}>{suite.display_name} ({suite.id})</option>)}
        </select></label>
        <label><span>Case id (optional)</span><input aria-label="Case id" value={caseId} onChange={(event) => setCaseId(event.target.value)} placeholder={`run-${trace.run_id.slice(0, 12)}`} /></label>
        <label className="trace-check"><input type="checkbox" checked={tools} onChange={(event) => setTools(event.target.checked)} />Expect the tools it called</label>
        <label className="trace-check"><input type="checkbox" checked={proposed} onChange={(event) => setProposed(event.target.checked)} />Expect the action it proposed</label>
        <label className="trace-check"><input type="checkbox" checked={toolArgs} onChange={(event) => setToolArgs(event.target.checked)} />Expect the tool arguments too</label>
        <label><span>Answer contains (comma separated, optional)</span><input aria-label="Answer contains" value={phrases} onChange={(event) => setPhrases(event.target.value)} placeholder="s-17" /></label>
      </div>
      <div className="button-row">
        <button className="primary" disabled={busy || keyword || !usable.length || !canEdit} onClick={save}><FlaskConical size={14} />Save as eval case</button>
      </div>
      <p className="inline-success" role="status">{notice}</p>
    </div>
  );
}
