import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Sparkles, X } from "lucide-react";
import { api } from "../../api";
import { listModelAgents, type ModelAgent } from "../../api/assistApi";
import { RECENT_KIND_LABEL } from "../../lib/recents";
import { navigateHref, RESOURCE_KINDS, type ResourceKind } from "../../utils/navigation";
import { AssistChat } from "./AssistChat";

/**
 * AIP Assist (GOAL_HOME H15), opened by the sidebar's foot row in App's Dialog, which owns Escape, the
 * focus trap and the opener. It says where its answers come from before anything is asked: keyword
 * matching over local metadata, and no language model. Find, or Enter, sends the keywords once to
 * search (`GET /search`, H2a), which reads only what this person can open and counts every match
 * before it cuts; each match is a link to the screen that opens it, in this page, and a modified click
 * keeps the browser's new tab. One shot, no transcript: the source and the links (FP:386, "what not to
 * copy": an AI chat that answers from keyword matching). Nothing is asked of search when it opens or while typing.
 *
 * Chat mode (A5 of PLAN_AIP_ROUND_2026-12-25): on open it asks which agents answer through a model
 * provider that calls out (`listModelAgents`). With one or more, "Answer with" lists them and keyword
 * matching, the first agent chosen unless keywords were already typed, and the chosen agent answers in
 * `AssistChat`. With none, or when that cannot be read, the panel is keyword matching as before.
 */

export const ASSIST_SOURCE = "Answers come from keyword matching over local metadata; no language model is used";
const ROWS = 10;
// Search's own bounds (platform_core): at most 32 distinct terms, each at most 256 characters.
const MOST_TERMS = 32;
const LONGEST_TERM = 256;
// Words that name no thing; matched, they would list rows that merely hold them.
const STOPWORDS = new Set(("a an and any are as at be by can do does find for from has have how i in is it its me "
  + "my of on or show that the their them there these this those to was what where which who with you your").split(" "));
// Words that name a kind narrow the kinds asked for, rather than match every row of that kind, as search's
// own rule would. A Map, so a word such as "constructor" finds nothing the language put there.
const KIND_WORDS = new Map<string, ResourceKind>([
  ["dataset", "dataset"], ["datasets", "dataset"], ["data", "dataset"],
  ["pipeline", "pipeline_graph"], ["pipelines", "pipeline_graph"], ["graph", "pipeline_graph"], ["graphs", "pipeline_graph"],
  ["workshop", "workshop"], ["workshops", "workshop"], ["logic", "aip_logic"],
  ["investigation", "investigation_graph"], ["investigations", "investigation_graph"],
  ["entity", "entity_resolution"], ["resolution", "entity_resolution"],
  ["object", "object"], ["objects", "object"],
]);
// Two words that name one kind together.
const PAIRS: Record<string, [Set<string>, ResourceKind]> = {
  object: [new Set(["type", "types"]), "object_type"],
  objects: [new Set(["type", "types"]), "object_type"],
  investigation: [new Set(["graph", "graphs"]), "investigation_graph"],
  investigations: [new Set(["graph", "graphs"]), "investigation_graph"],
};

interface Match { kind: ResourceKind; id: string; title: string; app_url: string; project_id: string }
interface Answer { count: number; total: number; results: Match[] }
/** What a Find that was answered came to: the answer, the keywords asked and the words left out. */
interface Told { answer: Answer; terms: string; left: string[] }

/**
 * The keywords a prompt holds, the kinds its kind words name (every routed kind when none), and the words
 * left out as part of a kind's name. Words are split on white space, as search splits them, and trimmed
 * of the punctuation around them. A word inside the name of a kind asked for ("set" in dataset, "line"
 * in pipeline_graph) is left out and named: search would hold it for every row of that kind.
 */
export function keywordsOf(prompt: string): { terms: string[]; kinds: ResourceKind[]; left: string[] } {
  const words = prompt.toLowerCase().split(/\s+/u)
    .map((word) => word.replace(/^[^\p{L}\p{M}\p{N}]+|[^\p{L}\p{M}\p{N}]+$/gu, ""))
    .filter((word) => /[\p{L}\p{N}]/u.test(word));
  const kinds = new Set<ResourceKind>();
  const kept: string[] = [];
  for (let index = 0; index < words.length; index += 1) {
    const word = words[index];
    const pair = Object.hasOwn(PAIRS, word) ? PAIRS[word] : undefined;
    if (pair && pair[0].has(words[index + 1])) { kinds.add(pair[1]); index += 1; continue; }
    const kind = KIND_WORDS.get(word);
    if (kind) { kinds.add(kind); continue; }
    if (!STOPWORDS.has(word) && word.length <= LONGEST_TERM && !kept.includes(word)) kept.push(word);
  }
  const asked = kinds.size ? [...kinds] : [...RESOURCE_KINDS];
  const terms: string[] = [];
  const left: string[] = [];
  for (const word of kept) {
    if (asked.some((name) => name.includes(word))) left.push(word);
    else if (terms.length < MOST_TERMS) terms.push(word);
  }
  return { terms, kinds: asked, left };
}

/** The words left out, named after what was said: "; left out as part of a kind's name: set". */
function leftOut(left: string[]): string {
  return left.length ? `; left out as part of a kind's name: ${left.join(", ")}` : "";
}

/** One search for the keywords over the kinds named, ten at most; the server counts every match before it cuts. */
function matchKeywords(terms: string[], kinds: ResourceKind[]) {
  return api<Answer>(`/search?q=${encodeURIComponent(terms.join(" "))}&${kinds.map((kind) => `kind=${kind}`).join("&")}&limit=${ROWS}`);
}

/** What a refused or failed request says: the status, or that the backend could not be reached. */
function reason(problem: unknown): string {
  const answered = /^(\d{3}) ([^:]*):/.exec(problem instanceof Error ? problem.message : String(problem));
  return answered ? `AIP Assist failed: ${answered[1]} ${answered[2]}`.trim() : "AIP Assist could not reach the backend.";
}

const KEYWORDS = "keywords";

export function Assist({ onClose }: { onClose: () => void }) {
  const pickerId = useId();
  const [agents, setAgents] = useState<ModelAgent[]>([]);
  const [choice, setChoice] = useState(KEYWORDS);
  // Keywords typed, or a choice made, before the agents arrived keep the panel where it is.
  const settled = useRef(false);
  useEffect(() => {
    let open = true;
    listModelAgents().then((found) => {
      if (!open) return;
      setAgents(found);
      if (found.length && !settled.current) setChoice(found[0].id);
    }, () => undefined);
    return () => { open = false; };
  }, []);
  const agent = agents.find((row) => row.id === choice);
  return (
    <>
      <header className="assist-head">
        <h2><Sparkles size={16} aria-hidden="true" />AIP Assist</h2>
        <button type="button" className="assist-close" aria-label="Close AIP Assist" onClick={onClose}><X size={16} aria-hidden="true" /></button>
      </header>
      {agents.length ? (
        <div className="assist-picker">
          <label htmlFor={pickerId}>Answer with</label>
          <select id={pickerId} value={choice} onChange={(event) => { settled.current = true; setChoice(event.target.value); }}>
            {agents.map((row) => (
              <option key={row.id} value={row.id}>{row.name}: {row.model} through {row.providerName} ({row.projectId})</option>
            ))}
            <option value={KEYWORDS}>Keyword matching, no language model</option>
          </select>
        </div>
      ) : null}
      {agent
        ? <AssistChat key={agent.id} agent={agent} onClose={onClose} />
        : <KeywordFind onClose={onClose} onTyped={() => { settled.current = true; }} />}
    </>
  );
}

/** Keyword matching over search (H15), as the panel was before chat mode, and still is without a model agent. */
function KeywordFind({ onClose, onTyped }: { onClose: () => void; onTyped: () => void }) {
  const sourceId = useId();
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const turn = useRef(0);
  const [text, setText] = useState("");
  const [shown, setShown] = useState<Answer | null>(null);
  const [pending, setPending] = useState(false);
  // The note says what the last Find came to, set when it does: typing never brings an old one back.
  // An answer is told ("Showing 10 of 40 for pump"); anything else is said.
  const [said, setSaid] = useState("");
  const [told, setTold] = useState<Told | null>(null);
  const say = (words: string) => { setTold(null); setSaid(words); };
  const [alert, setAlert] = useState("");

  // A match that held focus and left with its answer drops focus to the page: it goes back to the field.
  // A new answer starts at its top.
  useEffect(() => {
    if (document.activeElement === document.body) field.current?.focus();
    if (list.current) list.current.scrollTop = 0;
  }, [shown]);

  function find() {
    const { terms, kinds, left } = keywordsOf(text);
    // Any Find supersedes one in flight, whether or not it asks.
    const mine = ++turn.current;
    setAlert("");
    setPending(false);
    if (!text.trim()) { say("Type a name, or a word it holds, then Find."); field.current?.focus(); return; }
    if (!terms.length) { setShown(null); say(`Nothing to match: name a thing, or a word it holds${leftOut(left)}.`); return; }
    setPending(true);
    say("Finding...");
    const asked = terms.join(", ");
    matchKeywords(terms, kinds).then(
      (answer) => { if (mine === turn.current) { setShown(answer); setPending(false); setTold({ answer, terms: asked, left }); } },
      (problem) => { if (mine === turn.current) { setPending(false); say(""); setAlert(`“${terms.join(" ")}” was not matched: ${reason(problem)}`); } });
  }

  function keys(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229
        || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    find();
  }

  function open(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigateHref(href);
    onClose();
  }

  const answer = told?.answer;
  return (
    <>
      <p id={sourceId} className="assist-source">{ASSIST_SOURCE}</p>
      <div className="assist-field">
        <input ref={field} autoFocus aria-label="AIP Assist keywords" aria-describedby={sourceId} maxLength={2000}
               placeholder="A name, or a word it holds" autoComplete="off" spellCheck={false}
               value={text} onChange={(event) => { onTyped(); setText(event.target.value); }} onKeyDown={keys} />
        <button type="button" onClick={find}>Find</button>
      </div>
      {/* Both there before they speak, so a screen reader hears what each comes to say. */}
      <p className="assist-alert" role="alert">{alert}</p>
      <p className="assist-said" role="note" aria-live="polite">
        {!told || !answer ? said
          : answer.total > answer.count ? <>Showing {answer.count} of {answer.total.toLocaleString()} for {told.terms}{leftOut(told.left)}</>
          : answer.total ? <>{answer.total} {answer.total === 1 ? "match" : "matches"} for {told.terms}{leftOut(told.left)}</>
          : <>No matches for {told.terms}{leftOut(told.left)}</>}
      </p>
      <ul ref={list} className="assist-results" aria-label="Matches" aria-busy={pending || undefined}>
        {(shown?.results ?? []).map((row) => (
          <li key={`${row.kind}:${row.id}`}>
            <a className="assist-row" href={row.app_url} onClick={(event) => open(event, row.app_url)}>
              <strong>{row.title}</strong><small>{row.project_id}</small>
              <span className="assist-kind">{RECENT_KIND_LABEL[row.kind] ?? row.kind}</span>
            </a>
          </li>
        ))}
      </ul>
    </>
  );
}
