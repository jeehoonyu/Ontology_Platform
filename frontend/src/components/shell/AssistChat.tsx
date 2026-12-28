import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import {
  decideApproval, HISTORY_MAX_CHARS, HISTORY_MAX_PAIRS, invokeAgent, listPendingApprovals, rateAnswer, runApproved, unrateAnswer,
  type AgentAnswer, type Citation, type HistoryTurn, type ModelAgent,
} from "../../api/assistApi";
import type { JsonObject } from "../../types";
import { hrefFor, hrefForResource, navigate, navigateHref } from "../../utils/navigation";

/**
 * AIP Assist's chat mode (A5 of PLAN_AIP_ROUND_2026-12-25): one agent that answers through a model,
 * with this project's ontology tools, as the person who asks. Each Send is one turn of
 * `POST /aip/agents/{id}/invoke`; the server keeps no conversation, so the earlier questions and answers
 * travel with it as `history` (H4): the last ten that fit 8,000 characters, the oldest left out first, with
 * a note when any were, and New conversation starts again with none. An answer shows its words, the objects, types, functions and
 * approval requests it cites as links, and a card for each action it proposes. A proposal changes
 * nothing: it is a pending approval request, which a person who may decide it approves or rejects here,
 * and an approved one runs only when Run is pressed (`POST /actions/execute` with its approval).
 */

// Where an answer's Trace opens: ModelOps' Agents tab reads this entry (ModelOps.tsx, AGENT_HANDOFF),
// kept in this tab's session storage because the route table names no param for a run.
const TRACE_HANDOFF = "modelops.open-agent";
const TRACE_HANDOFF_EVENT = "modelops:open-agent";

interface Proposal {
  actionTypeId: string;
  parameters: JsonObject;
  approvalId: string | null;
  // null while it is being read; false when this person may not decide it, or that could not be read.
  canDecide: boolean | null;
  status: string;
  busy: boolean;
  note: string;
  error: string;
}
/** This person's rating of one answer's run, as the server last saved it (0: none yet). */
interface Rating { saved: 0 | 1 | -1; busy: boolean; note: string; error: string }
type Turn =
  | { id: number; role: "user"; text: string }
  | { id: number; role: "assistant"; text: string; citations: Citation[]; objectTypes: Record<string, string>;
      functions: Record<string, { name: string; type: string }>; proposals: Proposal[]; unused: string;
      runId: string | null; version: number | null; rating: Rating };

/** The server's `detail` of a refused or failed request, when its body is JSON. */
function detailOf(problem: unknown): unknown {
  const message = problem instanceof Error ? problem.message : String(problem);
  const answered = /^(\d{3}) ([^:]*):\s*([\s\S]*)$/.exec(message);
  if (!answered) return undefined;
  try {
    return (JSON.parse(answered[3]) as { detail?: unknown }).detail;
  } catch { return undefined; /* not JSON: the status says enough */ }
}

/** What a refused or failed request says: its status and the server's own detail, or that it was not reached. */
export function problemOf(problem: unknown): string {
  const message = problem instanceof Error ? problem.message : String(problem);
  const answered = /^(\d{3}) ([^:]*):/.exec(message);
  if (!answered) return "the backend could not be reached";
  const body = detailOf(problem);
  const detail = typeof body === "string" ? body
    : body && typeof body === "object" && typeof (body as { message?: unknown }).message === "string"
      ? String((body as { message: string }).message) : "";
  return `${answered[1]} ${answered[2]}`.trim() + (detail ? ` (${detail.slice(0, 200)})` : "");
}

/** The approval requests a failed turn left waiting: a model that proposed actions and then failed
 * keeps its proposals, and the server's 502 names them (`approval_request_ids`). */
export function waitingApprovalsOf(problem: unknown): string[] {
  const body = detailOf(problem);
  const ids = body && typeof body === "object" ? (body as { approval_request_ids?: unknown }).approval_request_ids : undefined;
  if (Array.isArray(ids)) return ids.filter((id): id is string => typeof id === "string" && id.length > 0);
  // An error body is kept only to its first 400 characters, which can cut the JSON; the ids come
  // before the error's text, so a whole list is still read from the start of it.
  const message = problem instanceof Error ? problem.message : String(problem);
  const listed = /"approval_request_ids":\s*\[([^\]]*)\]/.exec(message);
  return listed ? [...listed[1].matchAll(/"([^"\\]+)"/g)].map((match) => match[1]) : [];
}

/** What a decision on a proposal came to, in the words of the status the server answered. */
export function decisionNote(status: string): string {
  if (status === "APPROVED") return "Approved. It has not run: press Run to run it.";
  if (status === "REJECTED") return "Rejected. Nothing ran.";
  if (status === "PENDING") return "Your decision was recorded; it still waits for another approval. Nothing ran.";
  return `It is now ${status.toLowerCase().replace(/_/g, " ")}. Nothing ran here.`;
}

/** The ids an answer's tool results tie to an object type, so an object's link can name its type. */
function typesOf(answer: AgentAnswer) {
  const objectTypes: Record<string, string> = {};
  const functions: Record<string, { name: string; type: string }> = {};
  for (const call of answer.tool_calls ?? []) {
    const output = call.output ?? {};
    const type = typeof output.object_type_id === "string" ? output.object_type_id : "";
    if (!type) continue;
    if (typeof output.id === "string") objectTypes[output.id] = type;
    for (const row of Array.isArray(output.rows) ? output.rows : []) {
      if (row && typeof row === "object" && !Array.isArray(row) && typeof row.id === "string") objectTypes[row.id] = type;
    }
    if (typeof output.function_id === "string") {
      functions[output.function_id] = { name: typeof output.display_name === "string" ? output.display_name : output.function_id, type };
    }
  }
  return { objectTypes, functions };
}

/**
 * The conversation so far, as the model reads it before the question: each question with the answer it
 * got, whole, oldest first. Only the last `HISTORY_MAX_PAIRS` that fit `HISTORY_MAX_CHARS` are sent, the
 * oldest left out first; `left` counts the answered questions left out. A question that failed is not
 * in `turns` (it went back to the field), one still waiting has no answer yet, and an answer with no
 * words is not sent (an empty message is refused), so none of them is sent.
 */
export function historyOf(turns: Turn[]): { history: HistoryTurn[]; left: number } {
  const pairs: Array<[HistoryTurn, HistoryTurn]> = [];
  turns.forEach((turn, index) => {
    const next = turns[index + 1];
    if (turn.role === "user" && next?.role === "assistant" && turn.text && next.text) {
      pairs.push([{ role: "user", content: turn.text }, { role: "assistant", content: next.text }]);
    }
  });
  const kept: Array<[HistoryTurn, HistoryTurn]> = [];
  let chars = 0;
  for (let at = pairs.length - 1; at >= 0 && kept.length < HISTORY_MAX_PAIRS; at -= 1) {
    const size = pairs[at][0].content.length + pairs[at][1].content.length;
    if (chars + size > HISTORY_MAX_CHARS) break;
    chars += size;
    kept.unshift(pairs[at]);
  }
  return { history: kept.flat(), left: pairs.length - kept.length };
}

export function AssistChat({ agent, onClose }: { agent: ModelAgent; onClose: () => void }) {
  const sourceId = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const counter = useRef(0);
  const [draft, setDraft] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  const [alert, setAlert] = useState("");
  // Approval requests a failed turn proposed before the model failed: they wait in Approvals.
  const [waiting, setWaiting] = useState<string[]>([]);
  // How many earlier questions the last Send left out of the history it sent (H4).
  const [left, setLeft] = useState(0);

  // Focus comes here when the field it replaced held it; a choice in the picker keeps focus on the picker.
  useEffect(() => {
    const active = document.activeElement;
    if (!active || active === document.body || active.getAttribute("role") === "dialog") field.current?.focus();
  }, []);
  // A new turn, or an answer filling the last one in, is shown at the foot of the conversation.
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [turns]);

  const source = `Answers come from ${agent.model} through ${agent.providerName}, using this project's ontology tools; actions need approval`;

  function patch(turnId: number, index: number, change: Partial<Proposal>) {
    setTurns((all) => all.map((turn) => (turn.id === turnId && turn.role === "assistant"
      ? { ...turn, proposals: turn.proposals.map((item, at) => (at === index ? { ...item, ...change } : item)) }
      : turn)));
  }

  function send() {
    const prompt = draft.trim();
    setAlert("");
    setWaiting([]);
    if (pending) return;
    if (!prompt) { setSaid("Type a question, then Send."); field.current?.focus(); return; }
    const { history, left: cut } = historyOf(turns);
    setLeft(cut);
    const asked = ++counter.current;
    setTurns((all) => [...all, { id: asked, role: "user", text: prompt }]);
    setDraft("");
    setPending(true);
    setSaid(`Asking ${agent.name}...`);
    invokeAgent(agent.id, prompt, history).then((answer) => {
      const id = ++counter.current;
      const proposals: Proposal[] = (answer.proposed_actions ?? []).map((item) => ({
        actionTypeId: item.action_type_id, parameters: item.parameters ?? {}, approvalId: item.approval_request_id ?? null,
        canDecide: item.approval_request_id ? null : false, status: item.approval_request_id ? "PENDING" : "NONE",
        busy: false, note: "", error: "",
      }));
      const unused = answer.llm && !answer.llm.used
        ? `The model was not asked${answer.llm.reason ? `: ${answer.llm.reason}` : ""}. This answer is the agent's keyword selection.` : "";
      setTurns((all) => [...all, { id, role: "assistant", text: answer.answer ?? "", citations: dedupe(answer.citations ?? []),
                                   ...typesOf(answer), proposals, unused, runId: answer.run_id ?? null,
                                   version: typeof answer.agent_version === "number" ? answer.agent_version : null,
                                   rating: { saved: 0, busy: false, note: "", error: "" } }]);
      setPending(false);
      setSaid(`${agent.name} answered.`);
      if (!proposals.some((item) => item.approvalId)) return;
      listPendingApprovals(agent.projectId).then((page) => {
        const rows = new Map(page.approvals.map((row) => [row.id, row]));
        proposals.forEach((item, index) => {
          if (!item.approvalId) return;
          const row = rows.get(item.approvalId);
          // Not among the pending ones: someone decided it already, so it no longer shows as pending here.
          patch(id, index, row ? { canDecide: row.can_decide === true }
            : { canDecide: false, status: "DECIDED", note: "It is no longer pending: it was decided elsewhere. Approvals shows how." });
        });
      }, (problem) => {
        proposals.forEach((item, index) => {
          if (item.approvalId) patch(id, index, { canDecide: false, error: `Whether you may decide it could not be read: ${problemOf(problem)}.` });
        });
      });
    }, (problem) => {
      // The question goes back to the field, to send again; the conversation keeps only what was answered.
      setTurns((all) => all.filter((turn) => turn.id !== asked));
      setDraft((now) => now || prompt);
      setPending(false);
      setSaid("");
      setAlert(`${agent.name} did not answer: ${problemOf(problem)}.`);
      setWaiting(waitingApprovalsOf(problem));
    });
  }

  /** Starts again: the turns go, and the next question is sent with no history. */
  function restart() {
    if (pending) return;
    setTurns([]);
    setLeft(0);
    setAlert("");
    setWaiting([]);
    setSaid("New conversation. Earlier questions are no longer sent.");
    field.current?.focus();
  }

  function decide(turnId: number, index: number, item: Proposal, decision: "APPROVED" | "REJECTED") {
    if (!item.approvalId) return;
    patch(turnId, index, { busy: true, error: "" });
    decideApproval(item.approvalId, decision).then(
      (row) => patch(turnId, index, { busy: false, status: row.status, note: decisionNote(row.status) }),
      (problem) => patch(turnId, index, { busy: false, error: `The decision was not recorded: ${problemOf(problem)}.` }));
  }

  function run(turnId: number, index: number, item: Proposal) {
    if (!item.approvalId) return;
    patch(turnId, index, { busy: true, error: "" });
    runApproved(item.actionTypeId, item.parameters, item.approvalId).then(
      (result) => patch(turnId, index, { busy: false, status: "RAN", note: `Ran: ${result.status}${result.message ? `, ${result.message}` : ""}.` }),
      (problem) => patch(turnId, index, { busy: false, error: `It did not run: ${problemOf(problem)}.` }));
  }

  /** Pressing the saved rating again takes it back; pressing the other one replaces it. */
  function rate(turnId: number, runId: string, rating: 1 | -1, saved: Rating["saved"]) {
    const change = (next: Partial<Rating>) => setTurns((all) => all.map((turn) => (turn.id === turnId && turn.role === "assistant"
      ? { ...turn, rating: { ...turn.rating, ...next } } : turn)));
    change({ busy: true, error: "", note: "" });
    if (saved === rating) {
      unrateAnswer(runId).then(
        () => change({ busy: false, saved: 0, note: "Rating removed." }),
        (problem) => change({ busy: false, error: `Your rating was not removed: ${problemOf(problem)}.` }));
      return;
    }
    rateAnswer(runId, rating).then(
      (saved) => change({ busy: false, saved: saved.rating === -1 ? -1 : 1, note: saved.rating === -1 ? "Thumbs down saved." : "Thumbs up saved." }),
      (problem) => change({ busy: false, error: `Your rating was not saved: ${problemOf(problem)}.` }));
  }

  /** Opens the answer's trace on ModelOps' Agents tab, and closes Assist as a citation's link does. */
  function trace(runId: string, version: number | null) {
    try {
      window.sessionStorage.setItem(TRACE_HANDOFF, JSON.stringify({ projectId: agent.projectId, agentId: agent.id, runId, version, at: Date.now() }));
    } catch {
      setAlert("The trace could not be opened: this browser refused session storage. ModelOps' Agents tab lists the run.");
      return;
    }
    navigate("models");
    window.dispatchEvent(new Event(TRACE_HANDOFF_EVENT));
    onClose();
  }

  function keys(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229
        || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    send();
  }

  function open(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigateHref(href);
    onClose();
  }

  function cite(citation: Citation, turn: Extract<Turn, { role: "assistant" }>) {
    const link = (href: string, words: string) => <a href={href} onClick={(event) => open(event, href)}>{words}</a>;
    if (citation.type === "ontology_object") {
      const type = turn.objectTypes[citation.id];
      return type ? link(hrefForResource("object", citation.id, { type }), `Object ${citation.id}`) : <>Object {citation.id}</>;
    }
    if (citation.type === "object_type") return link(hrefForResource("object_type", citation.id), `Object type ${citation.id}`);
    if (citation.type === "ontology_function") {
      const fn = turn.functions[citation.id];
      return fn ? <>Function {fn.name}, on {link(hrefForResource("object_type", fn.type), `object type ${fn.type}`)}</> : <>Function {citation.id}</>;
    }
    if (citation.type === "approval_request") return link(hrefFor("ops", { tab: "approvals" }), `Approval request ${citation.id}`);
    if (citation.type === "action_type") return <>Action type {citation.id}</>;
    return <>{citation.type} {citation.id}</>;
  }

  return (
    <>
      <p id={sourceId} className="assist-source">{source}</p>
      {turns.length ? (
        <div className="assist-thread">
          <p className="assist-note">
            {left ? `${left === 1 ? "Your oldest question and its answer were" : `Your ${left} oldest questions and their answers were`} left out of what was last sent: ${agent.name} reads the last ${HISTORY_MAX_PAIRS} that fit ${HISTORY_MAX_CHARS.toLocaleString("en")} characters.`
              : `${agent.name} reads this conversation's earlier questions and answers with each new one.`}
          </p>
          <button type="button" onClick={restart} disabled={pending}>New conversation</button>
        </div>
      ) : null}
      <div ref={log} className="assist-log" role="log" aria-label={`Conversation with ${agent.name}`} aria-busy={pending || undefined} tabIndex={0}>
        {turns.map((turn) => (turn.role === "user" ? (
          <div key={turn.id} className="assist-turn assist-turn-user">
            <strong>You</strong>
            <p>{turn.text}</p>
          </div>
        ) : (
          <div key={turn.id} className="assist-turn">
            <strong>{agent.name}</strong>
            <p>{turn.text || "The model gave no words."}</p>
            {turn.unused ? <p className="assist-note">{turn.unused}</p> : null}
            {turn.runId ? (
              <div className="assist-rate" role="group" aria-label={`Rate this answer of ${agent.name}`}>
                <button type="button" aria-label="Thumbs up" title={turn.rating.saved === 1 ? "Take back your thumbs up" : "Thumbs up"} aria-pressed={turn.rating.saved === 1} disabled={turn.rating.busy}
                        onClick={() => rate(turn.id, turn.runId as string, 1, turn.rating.saved)}><ThumbsUp size={14} aria-hidden="true" /></button>
                <button type="button" aria-label="Thumbs down" title={turn.rating.saved === -1 ? "Take back your thumbs down" : "Thumbs down"} aria-pressed={turn.rating.saved === -1} disabled={turn.rating.busy}
                        onClick={() => rate(turn.id, turn.runId as string, -1, turn.rating.saved)}><ThumbsDown size={14} aria-hidden="true" /></button>
                <button type="button" title="Open this answer's trace in ModelOps"
                        onClick={() => trace(turn.runId as string, turn.version)}>Trace</button>
                <span className="assist-note" role="status">{turn.rating.note}</span>
              </div>
            ) : null}
            {turn.rating.error ? <p className="assist-failure" role="alert">{turn.rating.error}</p> : null}
            {turn.citations.length ? (
              <ul className="assist-cites" aria-label="Sources">
                {turn.citations.map((citation) => (
                  <li key={`${citation.type}:${citation.id}`}>{cite(citation, turn)}</li>
                ))}
              </ul>
            ) : null}
            {turn.proposals.map((item, index) => (
              <section key={`${item.approvalId ?? "none"}:${index}`} className="assist-proposal" aria-label={`Proposed action ${item.actionTypeId}`}>
                <h3>Proposed: {item.actionTypeId}</h3>
                {/* Every parameter, as it will run: a cut-off card could hide what the approval approves. */}
                <pre className="assist-params" tabIndex={0} aria-label={`Parameters of ${item.actionTypeId}`}>
                  {JSON.stringify(item.parameters, null, 2)}
                </pre>
                <p className="assist-note">
                  {!item.approvalId ? "No approval request was made, so it cannot run."
                    : item.status === "PENDING" && item.canDecide === null ? "Checking whether you may decide it..."
                    : item.status === "PENDING" && !item.canDecide && !item.error
                      ? <>{item.note || "You may not decide it; it waits for a person who may."} It is listed in{" "}
                          <a href={hrefFor("ops", { tab: "approvals" })} onClick={(event) => open(event, hrefFor("ops", { tab: "approvals" }))}>Approvals</a>.</>
                    : item.note || (item.status === "PENDING" ? "Waiting for approval. Nothing has changed." : "")}
                </p>
                {item.error ? <p className="assist-failure" role="alert">{item.error}</p> : null}
                {item.approvalId && item.status === "PENDING" && item.canDecide ? (
                  <div className="assist-decide">
                    <button type="button" className="primary" disabled={item.busy} onClick={() => decide(turn.id, index, item, "APPROVED")}>Approve</button>
                    <button type="button" disabled={item.busy} onClick={() => decide(turn.id, index, item, "REJECTED")}>Reject</button>
                  </div>
                ) : null}
                {item.approvalId && item.status === "APPROVED" ? (
                  <div className="assist-decide">
                    <button type="button" className="primary" disabled={item.busy} onClick={() => run(turn.id, index, item)}>Run</button>
                  </div>
                ) : null}
              </section>
            ))}
          </div>
        )))}
      </div>
      <p className="assist-alert" role="alert">{alert}</p>
      {waiting.length ? (
        <p className="assist-note">
          {waiting.length === 1 ? "This proposal is" : "These proposals are"} waiting in{" "}
          <a href={hrefFor("ops", { tab: "approvals" })} onClick={(event) => open(event, hrefFor("ops", { tab: "approvals" }))}>Approvals</a>
          : {waiting.join(", ")}. Nothing has changed.
        </p>
      ) : null}
      <p className="assist-said" role="status">{said}</p>
      <div className="assist-field">
        <textarea ref={field} aria-label={`Message to ${agent.name}`} aria-describedby={sourceId} rows={2} maxLength={4000}
                  placeholder="Ask about this project's objects" value={draft}
                  onChange={(event) => setDraft(event.target.value)} onKeyDown={keys} />
        <button type="button" onClick={send} disabled={pending}>Send</button>
      </div>
    </>
  );
}

function dedupe(citations: Citation[]): Citation[] {
  const seen = new Set<string>();
  return citations.filter((citation) => {
    const key = `${citation.type}:${citation.id}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
