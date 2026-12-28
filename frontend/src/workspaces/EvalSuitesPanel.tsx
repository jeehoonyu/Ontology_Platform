import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, FlaskConical, GitCompareArrows, Play, Plus, RefreshCw, Trash2 } from "lucide-react";
import { DataTable, EmptyState, ErrorBanner, KeyValueGrid, LoadingState, Panel, StatusBadge } from "../components/data/DataDisplay";
import { serverMessage } from "../lib/serverMessage";
import type { JsonObject, TableRow } from "../types";
import {
  listProjectActionTypes,
  listProjectAgents,
  listProjectsForModels,
  type OntologyChoice,
  type ProjectAgent,
  type TenancyProjectRow
} from "../api/modelProvidersApi";
import {
  compareEvalRuns,
  createEvalSuite,
  getEvalRun,
  listEvalSuites,
  listSuiteRuns,
  runEvalSuite,
  RUNS_LIST_MAX,
  type CaseComparison,
  type EvalCaseResult,
  type EvalCriteria,
  type EvalComparison,
  type EvalIteration,
  type EvalMode,
  type EvalObjective,
  type EvalRun,
  type EvalSuite,
  type EvalSuiteInput,
  type ObjectiveMetric
} from "../api/evalSuitesApi";

/**
 * Agent evals (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's eval suites, created here instead of by
 * hand (docs/ADDING_A_PROJECT.md, "Evaluate an agent"), run, read case by case and iteration by
 * iteration, and two runs of a suite compared. It sits beside Language Models, where the model agents
 * a suite targets are made.
 *
 * A run is synchronous: the server answers when every case has run every iteration, so the screen says
 * how many model calls a run makes and how long it has been waiting. A model-mode run is a sandbox, and
 * the screen says so wherever it shows what the agent proposed.
 */

// The tools an agent's model path offers (oms/app/ontology_tools.py TOOL_DEFINITIONS); the server
// refuses a suite that names any other.
const TOOLS = ["search_objects", "get_object", "search_around", "semantic_search", "aggregate", "run_function", "propose_action"];
const JUDGE_TYPES = ["llm_judge", "llm_as_judge", "rubric"];
const ITERATIONS_MAX = 20;
const CALLS_MAX = 200;
const METRICS: Record<ObjectiveMetric, { label: string; low: number; high: number; hint: string }> = {
  pass_rate: { label: "Mean pass rate", low: 0, high: 1, hint: "0 to 1" },
  min_pass_rate: { label: "Lowest case pass rate", low: 0, high: 1, hint: "0 to 1" },
  mean_judge_score: { label: "Mean judge score", low: 1, high: 5, hint: "1 to 5" }
};
const RUNS_FIRST = 20;
const RUNS_MORE = 50;

function formatTime(epoch?: number | null): string {
  return epoch ? new Date(epoch * 1000).toLocaleString() : "not recorded";
}

const percent = (value?: number | null) => (typeof value === "number" ? `${Math.round(value * 1000) / 10}%` : "none");
const points = (delta?: number | null) => {
  if (typeof delta !== "number") return "none";
  const value = Math.round(delta * 1000) / 10;
  return `${value > 0 ? "+" : ""}${value} points`;
};
const modeOf = (suite: EvalSuite): EvalMode => (suite.criteria?.mode === "model" ? "model" : "keyword");
const iterationsOf = (suite: EvalSuite) => (modeOf(suite) === "model" && typeof suite.criteria?.iterations === "number" ? suite.criteria.iterations : 1);

function statusIntent(status?: string | null) {
  const word = String(status || "").toUpperCase();
  if (word === "PASSED" || word === "SUCCESS" || word === "FIXED" || word === "IMPROVED") return "success" as const;
  if (word === "FAILED" || word === "REGRESSED") return "danger" as const;
  if (word === "WORSENED") return "warning" as const;
  return "neutral" as const;
}

function isJudge(grader: unknown): boolean {
  if (!grader || typeof grader !== "object") return false;
  const entry = grader as { type?: unknown; judge_provider_id?: unknown };
  return JUDGE_TYPES.includes(String(entry.type)) && !!entry.judge_provider_id;
}

/** As the server's `invocation_count`: each case once per iteration, plus once per model judge per iteration. */
function callCount(cases: JsonObject[], iterations: number): number {
  return cases.reduce((total, item) => {
    const graders = Array.isArray(item.graders) ? item.graders : [];
    return total + iterations * (1 + graders.filter(isJudge).length);
  }, 0);
}

function objectiveText(objectives?: EvalObjective[]): string {
  if (!objectives?.length) return "none: a run passes when every case passes every iteration";
  return objectives.map((item) => `${METRICS[item.metric]?.label || item.metric} at least ${item.threshold}`).join("; ");
}

// ---------------------------------------------------------------------------
// The suite form: what a person fills in, and the suite it becomes
// ---------------------------------------------------------------------------
interface CaseDraft {
  key: number;
  id: string;
  prompt: string;
  expect_tools: string[];
  forbid_tools: string[];
  action: string;
  advanced: string;
}

interface ObjectiveDraft {
  key: number;
  metric: ObjectiveMetric;
  threshold: string;
}

let draftKey = 0;
const nextKey = () => ++draftKey;
const blankCase = (): CaseDraft => ({ key: nextKey(), id: "", prompt: "", expect_tools: [], forbid_tools: [], action: "", advanced: "{}" });

/** One case as the server takes it, or the sentence that says why it cannot be sent. */
function readCase(draft: CaseDraft, index: number, mode: EvalMode): { error: string } | { value: JsonObject } {
  const label = `Case ${index + 1}`;
  let advanced: unknown;
  try {
    advanced = JSON.parse(draft.advanced.trim() || "{}");
  } catch {
    return { error: `${label}: the advanced JSON is not valid JSON.` };
  }
  if (!advanced || typeof advanced !== "object" || Array.isArray(advanced)) return { error: `${label}: the advanced JSON must be an object, such as {"expect_answer_contains": "s-17"}.` };
  const extra = advanced as JsonObject;
  const prompt = draft.prompt.trim() || (typeof extra.prompt === "string" ? extra.prompt.trim() : "");
  if (!prompt) return { error: `${label}: enter the prompt the agent is asked.` };
  const actionKey = mode === "model" ? "expect_proposed_action" : "expected_actions";
  const fromForm: Array<[string, boolean]> = [
    ["id", !!draft.id.trim()], ["prompt", !!draft.prompt.trim()], [actionKey, !!draft.action],
    ["expect_tools", mode === "model" && draft.expect_tools.length > 0], ["forbid_tools", mode === "model" && draft.forbid_tools.length > 0]
  ];
  const twice = fromForm.filter(([key, set]) => set && key in extra).map(([key]) => key);
  if (twice.length) return { error: `${label}: ${twice.join(", ")} is set both in the form and in the advanced JSON; keep one.` };
  if (mode === "model") {
    const both = draft.expect_tools.filter((tool) => draft.forbid_tools.includes(tool));
    if (both.length) return { error: `${label}: ${both.join(", ")} is both expected and forbidden.` };
  }
  const value: JsonObject = { ...extra, id: draft.id.trim() || (typeof extra.id === "string" && extra.id.trim() ? extra.id.trim() : `case-${index + 1}`), prompt };
  if (mode === "model") {
    if (draft.expect_tools.length) value.expect_tools = draft.expect_tools;
    if (draft.forbid_tools.length) value.forbid_tools = draft.forbid_tools;
    if (draft.action) value.expect_proposed_action = { action_type_id: draft.action };
  } else if (draft.action) {
    value.expected_actions = [draft.action];
  }
  return { value };
}

const slug = (text: string) => text.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

// ---------------------------------------------------------------------------
// The screen
// ---------------------------------------------------------------------------
/** A request to open an agent on the Agents tab: at a version, or with one of its runs' trace open. */
export type OpenAgent = (place: { projectId: string; agentId: string; version?: number | null; runId?: string | null }) => void;

export function EvalSuitesPanel({ onOpenAgent }: { onOpenAgent?: OpenAgent } = {}) {
  const [projects, setProjects] = useState<TenancyProjectRow[]>([]);
  const [projectId, setProjectId] = useState("");
  const [suites, setSuites] = useState<EvalSuite[]>([]);
  const [agents, setAgents] = useState<ProjectAgent[]>([]);
  const [actionTypes, setActionTypes] = useState<OntologyChoice[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [creating, setCreating] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [runLimit, setRunLimit] = useState(RUNS_FIRST);
  const [runsTick, setRunsTick] = useState(0);
  const [runsError, setRunsError] = useState("");
  const [openRun, setOpenRun] = useState<EvalRun | null>(null);
  const [opening, setOpening] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [comparison, setComparison] = useState<EvalComparison | null>(null);
  const [running, setRunning] = useState<{ suiteId: string; started: number } | null>(null);

  const selected = suites.find((item) => item.id === selectedId) || null;
  const project = projects.find((item) => item.id === projectId);
  const can = (permission: string) => !project?.permissions || project.permissions.includes(permission) || project.permissions.includes("*") || project.permissions.includes("administer");

  const loadProject = useCallback(async (nextProject: string, preferred = "") => {
    if (!nextProject) { setSuites([]); setAgents([]); setActionTypes([]); setSelectedId(""); return; }
    const [nextSuites, nextAgents, nextActions] = await Promise.all([
      listEvalSuites(nextProject), listProjectAgents(nextProject), listProjectActionTypes(nextProject)
    ]);
    setSuites(nextSuites); setAgents(nextAgents); setActionTypes(nextActions);
    setSelectedId((current) => [preferred, current].find((id) => id && nextSuites.some((item) => item.id === id)) || nextSuites[0]?.id || "");
  }, []);

  const refresh = useCallback(async (nextProject?: string, preferred?: string) => {
    setLoading(true); setError("");
    try {
      const nextProjects = await listProjectsForModels();
      setProjects(nextProjects);
      const chosen = [nextProject, projectId].find((id) => id && nextProjects.some((item) => item.id === id)) || nextProjects[0]?.id || "";
      setProjectId(chosen);
      await loadProject(chosen, preferred);
      setRunsTick((tick) => tick + 1);
    } catch (cause) {
      setError(serverMessage(cause));
    } finally {
      setLoading(false);
    }
  }, [loadProject, projectId]);

  useEffect(() => { void refresh(); }, []); // The first load only; the project picker and Refresh load again.

  useEffect(() => {
    if (!selectedId) { setRuns([]); return; }
    let cancelled = false;
    setRunsError("");
    listSuiteRuns(selectedId, runLimit)
      .then((rows) => { if (!cancelled) setRuns(rows); })
      .catch((cause) => { if (!cancelled) setRunsError(serverMessage(cause)); });
    return () => { cancelled = true; };
  }, [selectedId, runLimit, runsTick]);

  const act = async (label: string, operation: () => Promise<string | void>) => {
    setBusy(label); setError(""); setNotice("");
    try { setNotice((await operation()) || label); } catch (cause) { setError(serverMessage(cause)); }
    finally { setBusy(""); }
  };

  const clearRunView = () => { setOpenRun(null); setPicked([]); setComparison(null); setRunLimit(RUNS_FIRST); };

  const changeProject = (next: string) => {
    setProjectId(next); setCreating(false); clearRunView();
    setLoading(true); setError(""); setNotice("");
    loadProject(next).catch((cause) => setError(serverMessage(cause))).finally(() => setLoading(false));
  };

  const selectSuite = (id: string) => { setSelectedId(id); setCreating(false); clearRunView(); };

  const runSuite = (suite: EvalSuite) => {
    setRunning({ suiteId: suite.id, started: Date.now() });
    void act("Run finished", async () => {
      try {
        const run = await runEvalSuite(suite.id);
        setOpenRun(run); setComparison(null);
        setRunsTick((tick) => tick + 1);
        return `${suite.display_name}: run finished, ${run.status}, score ${run.score}`;
      } finally {
        setRunning(null);
      }
    });
  };

  const openRunById = (id: string) => {
    setOpening(id); setError("");
    getEvalRun(id)
      .then((run) => setOpenRun(run))
      .catch((cause) => setError(serverMessage(cause)))
      .finally(() => setOpening(""));
  };

  const togglePick = (id: string) => {
    setComparison(null);
    setPicked((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id].slice(-2));
  };

  const compare = () => {
    const chosen = runs.filter((run) => picked.includes(run.id)).sort((a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id));
    if (chosen.length !== 2) { setError("Select two runs of this suite to compare."); return; }
    void act("Runs compared", async () => {
      setComparison(await compareEvalRuns(chosen[0].id, chosen[1].id));
      return `Compared run ${chosen[0].id} (baseline) with run ${chosen[1].id}`;
    });
  };

  const agentName = (id: string) => agents.find((item) => item.id === id)?.display_name || id;

  return (
    <>
      <div className="modelops-topbar">
        <label><span>Project</span><select aria-label="Eval suites project" value={projectId} disabled={!!running} onChange={(event) => changeProject(event.target.value)}>
          {!projects.length ? <option value="">No projects</option> : null}
          {projects.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
        </select></label>
        <button aria-label="Refresh agent evals" title="Refresh" disabled={!!busy} onClick={() => void refresh(projectId, selectedId)}><RefreshCw size={15} /></button>
      </div>
      <ErrorBanner message={error} />
      <div className="inline-success" role="status">{notice}</div>
      {loading ? <LoadingState label="Loading eval suites..." /> : null}
      {project && !can("edit") ? (
        <p className="panel-description" role="note">You can see this project's suites and runs. Creating a suite needs edit in {project.display_name || project.id}; running one needs execute.</p>
      ) : null}
      <div className="modelops-layout">
        <Panel title="Eval suites" action={<button disabled={!projectId || !!running} onClick={() => { setCreating(true); clearRunView(); }}><Plus size={15} />New suite</button>}>
          <div className="modelops-resource-list">
            {suites.map((item) => (
              <button key={item.id} className={item.id === selectedId && !creating ? "selected" : ""} aria-current={item.id === selectedId && !creating ? "true" : undefined}
                disabled={!!running} onClick={() => selectSuite(item.id)}>
                <span>
                  <strong>{item.display_name}</strong>
                  <small>{agentName(item.target_agent_id)} · {modeOf(item) === "model" ? `model, ${iterationsOf(item)} iteration${iterationsOf(item) === 1 ? "" : "s"}` : "keyword planner"} · {item.cases?.length || 0} case{item.cases?.length === 1 ? "" : "s"}</small>
                </span>
                <StatusBadge value={modeOf(item)} intent="neutral" />
              </button>
            ))}
          </div>
          {!suites.length && !loading ? <EmptyState title="No eval suites in this project" description="Create one to grade an agent on prompts you write: the tools it calls, the actions it proposes and what it answers." /> : null}
        </Panel>
        {selected && !creating ? (
          <SuiteDetail suite={selected} agentName={agentName(selected.target_agent_id)} busy={busy} running={running?.suiteId === selected.id ? running.started : null}
            canRun={can("execute")} onRun={() => runSuite(selected)} />
        ) : (
          <SuiteForm key={`new-${projectId}`} projectId={projectId} agents={agents} actionTypes={actionTypes} busy={busy}
            disabled={!projectId || !can("edit")} onError={setError}
            onCancel={suites.length ? () => setCreating(false) : undefined}
            onSubmit={(input) => void act("Suite created", async () => {
              const created = await createEvalSuite(input);
              setCreating(false);
              await loadProject(projectId, created.id);
              clearRunView();
              return `${created.display_name} created`;
            })} />
        )}
      </div>
      {selected && !creating ? (
        <div className="modelops-layout eval-row">
          <RunHistory runs={runs} limit={runLimit} error={runsError} openId={openRun?.id || ""} opening={opening} picked={picked} busy={busy}
            onOpen={openRunById} onPick={togglePick} onCompare={compare}
            onMore={() => setRunLimit((limit) => Math.min(RUNS_LIST_MAX, limit + RUNS_MORE))} />
          {comparison ? <ComparisonPanel comparison={comparison} /> : (
            <Panel title="Compare runs" action={<GitCompareArrows size={16} />}>
              <EmptyState title="No comparison yet" description="Tick two runs in the history and press Compare. The older run is the baseline, so a case that passed there and fails in the newer run reads as regressed." />
            </Panel>
          )}
        </div>
      ) : null}
      {selected && !creating && openRun ? <RunDetail run={openRun} agentId={selected.target_agent_id} onOpenAgent={onOpenAgent} /> : null}
    </>
  );
}

// ---------------------------------------------------------------------------
// A suite: what it asks, and the Run button
// ---------------------------------------------------------------------------
function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return <>{Math.max(0, Math.round((now - since) / 1000))} s</>;
}

function SuiteDetail({ suite, agentName, busy, running, canRun, onRun }: {
  suite: EvalSuite; agentName: string; busy: string; running: number | null; canRun: boolean; onRun: () => void;
}) {
  const mode = modeOf(suite);
  const iterations = iterationsOf(suite);
  const calls = mode === "model" ? callCount(suite.cases || [], iterations) : 0;
  const rows = useMemo(() => (suite.cases || []).map((item, index): TableRow => ({
    case: String(item.id || `case-${index + 1}`),
    prompt: typeof item.prompt === "string" ? item.prompt : "",
    expects: [
      Array.isArray(item.expect_tools) && item.expect_tools.length ? `tools ${item.expect_tools.join(", ")}` : "",
      Array.isArray(item.forbid_tools) && item.forbid_tools.length ? `not ${item.forbid_tools.join(", ")}` : "",
      item.expect_proposed_action && typeof item.expect_proposed_action === "object" && !Array.isArray(item.expect_proposed_action) && item.expect_proposed_action.action_type_id ? `proposes ${String(item.expect_proposed_action.action_type_id)}` : "",
      Array.isArray(item.expected_actions) && item.expected_actions.length ? `proposes ${item.expected_actions.join(", ")}` : "",
      Array.isArray(item.graders) && item.graders.length ? `${item.graders.length} grader${item.graders.length === 1 ? "" : "s"}` : ""
    ].filter(Boolean).join("; ") || "nothing beyond the prompt"
  })), [suite]);
  return (
    <Panel title={suite.display_name} action={<StatusBadge value={mode} intent="neutral" />}>
      {suite.description ? <p className="panel-description">{suite.description}</p> : null}
      <KeyValueGrid data={{
        id: suite.id,
        target_agent: agentName === suite.target_agent_id ? agentName : `${agentName} (${suite.target_agent_id})`,
        mode: mode === "model" ? "model: the agent's model path, in a sandbox" : "keyword planner: no model is called",
        iterations,
        objectives: objectiveText(suite.criteria?.objectives),
        cases: suite.cases?.length || 0,
        model_calls_per_run: mode === "model" ? calls : "none",
        created: formatTime(suite.created_at)
      }} />
      <DataTable rows={rows} empty="This suite has no cases." />
      <p className="panel-description" role="note">
        {mode === "model"
          ? `A run makes ${calls} model call${calls === 1 ? "" : "s"} through the agent's provider and waits for every answer before it shows anything, so it can take several minutes. It is a sandbox: actions the agent proposes are recorded in the run, and no approval request is opened.`
          : "A run scores the keyword planner once per case. It calls no model and finishes quickly."}
      </p>
      {!canRun ? <p className="panel-description" role="note">Running a suite needs execute in this project.</p> : null}
      <div className="button-row">
        <button className="primary" disabled={!!busy || !canRun} aria-busy={running !== null} onClick={onRun}>
          <Play size={14} />{running !== null ? "Running..." : "Run suite"}
        </button>
      </div>
      {running !== null ? (
        <p className="eval-running" role="status">
          Running {suite.display_name}{mode === "model" ? `: ${calls} model call${calls === 1 ? "" : "s"}` : ""}. The server answers when every case has run, so keep this tab open. Waiting <Elapsed since={running} />.
        </p>
      ) : null}
    </Panel>
  );
}

function SuiteForm({ projectId, agents, actionTypes, busy, disabled, onError, onCancel, onSubmit }: {
  projectId: string; agents: ProjectAgent[]; actionTypes: OntologyChoice[]; busy: string; disabled: boolean;
  onError: (message: string) => void; onCancel?: () => void; onSubmit: (input: EvalSuiteInput) => void;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [description, setDescription] = useState("");
  const [agentId, setAgentId] = useState(agents[0]?.id || "");
  const [mode, setMode] = useState<EvalMode>("model");
  const [iterations, setIterations] = useState("3");
  const [objectives, setObjectives] = useState<ObjectiveDraft[]>([]);
  const [cases, setCases] = useState<CaseDraft[]>(() => [blankCase()]);
  useEffect(() => { if (!agents.some((item) => item.id === agentId)) setAgentId(agents[0]?.id || ""); }, [agents]);

  const iterationCount = mode === "model" ? Number(iterations) : 1;
  const estimate = useMemo(() => {
    const parsed = cases.map((item) => { try { const value = JSON.parse(item.advanced.trim() || "{}"); return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : {}; } catch { return {}; } });
    return Number.isInteger(iterationCount) ? callCount(parsed, iterationCount) : 0;
  }, [cases, iterationCount]);
  const setCase = (key: number, patch: Partial<CaseDraft>) => setCases((current) => current.map((item) => item.key === key ? { ...item, ...patch } : item));
  const setObjective = (key: number, patch: Partial<ObjectiveDraft>) => setObjectives((current) => current.map((item) => item.key === key ? { ...item, ...patch } : item));

  const submit = () => {
    if (!name.trim()) { onError("Give the suite a name."); return; }
    const suiteId = id.trim() || slug(name);
    if (!suiteId) { onError("Give the suite an id made of letters and digits."); return; }
    if (!agentId) { onError("Choose the agent the suite grades. Create a model agent on the Language Models tab first."); return; }
    if (!cases.length) { onError("Add at least one case."); return; }
    const criteria: EvalCriteria = { mode };
    if (mode === "model") {
      if (!Number.isInteger(iterationCount) || iterationCount < 1 || iterationCount > ITERATIONS_MAX) { onError(`Iterations must be a whole number from 1 to ${ITERATIONS_MAX}.`); return; }
      const checked: EvalObjective[] = [];
      for (const item of objectives) {
        const bounds = METRICS[item.metric];
        const threshold = Number(item.threshold);
        if (item.threshold.trim() === "" || !Number.isFinite(threshold) || threshold < bounds.low || threshold > bounds.high) {
          onError(`${bounds.label}: the threshold is a number from ${bounds.low} to ${bounds.high}.`); return;
        }
        checked.push({ metric: item.metric, threshold });
      }
      criteria.iterations = iterationCount;
      criteria.objectives = checked;
    }
    const built: JsonObject[] = [];
    for (const [index, item] of cases.entries()) {
      const read = readCase(item, index, mode);
      if ("error" in read) { onError(read.error); return; }
      built.push(read.value);
    }
    const ids = built.map((item) => String(item.id));
    const repeated = ids.filter((item, index) => ids.indexOf(item) !== index);
    if (repeated.length) { onError(`Two cases share the id ${repeated[0]}; a comparison matches cases by id.`); return; }
    if (mode === "model") {
      const calls = callCount(built, iterationCount);
      if (calls > CALLS_MAX) { onError(`A run may make at most ${CALLS_MAX} model calls; this suite needs ${calls}. Use fewer cases or iterations.`); return; }
    }
    onSubmit({ id: suiteId, project_id: projectId, display_name: name.trim(), description: description.trim() || null,
               target_agent_id: agentId, cases: built, criteria });
  };

  return (
    <Panel title="Create an eval suite" action={<FlaskConical size={16} />}>
      <p className="panel-description">Each case is a prompt the agent is asked, and what it should and should not do with it. Fields the form has no place for (expected tool arguments, answer text, graders such as a model judge) go in the case's advanced JSON; docs/ADDING_A_PROJECT.md lists them.</p>
      <div className="form-grid">
        <label><span>Name</span><input aria-label="Suite name" value={name} onChange={(event) => setName(event.target.value)} placeholder="Late shipments" /></label>
        <label><span>Id (optional)</span><input aria-label="Suite id" value={id} onChange={(event) => setId(event.target.value)} placeholder={slug(name) || "late-shipments"} /></label>
        <label className="span-2"><span>Description (optional)</span><input aria-label="Suite description" value={description} onChange={(event) => setDescription(event.target.value)} /></label>
        <label><span>Agent</span><select aria-label="Suite agent" value={agentId} onChange={(event) => setAgentId(event.target.value)}>
          {!agents.length ? <option value="">No agents in this project</option> : null}
          {agents.map((item) => <option key={item.id} value={item.id}>{item.display_name} ({item.id})</option>)}
        </select></label>
        <label><span>Mode</span><select aria-label="Suite mode" value={mode} onChange={(event) => setMode(event.target.value as EvalMode)}>
          <option value="model">Model: the agent's model path, in a sandbox</option>
          <option value="keyword">Keyword planner: no model is called</option>
        </select></label>
        {mode === "model" ? (
          <label><span>Iterations per case (1 to {ITERATIONS_MAX})</span><input aria-label="Iterations" type="number" min={1} max={ITERATIONS_MAX} step={1} value={iterations} onChange={(event) => setIterations(event.target.value)} /></label>
        ) : null}
      </div>
      {!agents.length ? <p className="panel-description" role="note">This project has no agents. Create a model agent on the Language Models tab, then come back.</p> : null}
      {mode === "model" ? (
        <fieldset className="eval-fieldset">
          <legend>Objectives</legend>
          {!objectives.length ? <p className="panel-description">None: a run passes when every case passes every iteration.</p> : null}
          {objectives.map((item, index) => (
            <div className="eval-objective-row" key={item.key}>
              <label><span>Metric</span><select aria-label={`Objective ${index + 1} metric`} value={item.metric} onChange={(event) => setObjective(item.key, { metric: event.target.value as ObjectiveMetric })}>
                {(Object.keys(METRICS) as ObjectiveMetric[]).map((metric) => <option key={metric} value={metric}>{METRICS[metric].label}</option>)}
              </select></label>
              <label><span>At least ({METRICS[item.metric].hint})</span><input aria-label={`Objective ${index + 1} threshold`} type="number" step="any" value={item.threshold} onChange={(event) => setObjective(item.key, { threshold: event.target.value })} /></label>
              <button aria-label={`Remove objective ${index + 1}`} title="Remove objective" onClick={() => setObjectives((current) => current.filter((entry) => entry.key !== item.key))}><Trash2 size={14} /></button>
            </div>
          ))}
          <button onClick={() => setObjectives((current) => [...current, { key: nextKey(), metric: "pass_rate", threshold: "0.9" }])}><Plus size={14} />Add objective</button>
        </fieldset>
      ) : null}
      {cases.map((item, index) => (
        <fieldset className="eval-fieldset" key={item.key}>
          <legend>Case {index + 1}</legend>
          <div className="form-grid">
            <label><span>Case id (optional)</span><input aria-label={`Case ${index + 1} id`} value={item.id} onChange={(event) => setCase(item.key, { id: event.target.value })} placeholder={`case-${index + 1}`} /></label>
            <label><span>{mode === "model" ? "Expected proposed action" : "Expected action"}</span><select aria-label={`Case ${index + 1} expected action`} value={item.action} onChange={(event) => setCase(item.key, { action: event.target.value })}>
              <option value="">None</option>
              {actionTypes.map((action) => <option key={action.id} value={action.id}>{action.display_name || action.id}</option>)}
            </select></label>
            <label className="span-2"><span>Prompt</span><textarea aria-label={`Case ${index + 1} prompt`} rows={2} value={item.prompt} onChange={(event) => setCase(item.key, { prompt: event.target.value })} placeholder="Flag the shipments that are late" /></label>
            {mode === "model" ? (
              <>
                <label><span>Expected tools</span><select aria-label={`Case ${index + 1} expected tools`} multiple size={4} value={item.expect_tools}
                  onChange={(event) => setCase(item.key, { expect_tools: Array.from(event.target.selectedOptions, (option) => option.value) })}>
                  {TOOLS.map((tool) => <option key={tool} value={tool}>{tool}</option>)}
                </select></label>
                <label><span>Forbidden tools</span><select aria-label={`Case ${index + 1} forbidden tools`} multiple size={4} value={item.forbid_tools}
                  onChange={(event) => setCase(item.key, { forbid_tools: Array.from(event.target.selectedOptions, (option) => option.value) })}>
                  {TOOLS.map((tool) => <option key={tool} value={tool}>{tool}</option>)}
                </select></label>
              </>
            ) : null}
            <label className="span-2"><span>Advanced (JSON, merged into the case)</span><textarea aria-label={`Case ${index + 1} advanced JSON`} rows={3} spellCheck={false} value={item.advanced} onChange={(event) => setCase(item.key, { advanced: event.target.value })} /></label>
          </div>
          {cases.length > 1 ? <button onClick={() => setCases((current) => current.filter((entry) => entry.key !== item.key))}><Trash2 size={14} />Remove case {index + 1}</button> : null}
        </fieldset>
      ))}
      <button onClick={() => setCases((current) => [...current, blankCase()])}><Plus size={14} />Add case</button>
      {mode === "model" ? <p className="panel-description" role="note">A run of this suite makes {estimate} model call{estimate === 1 ? "" : "s"} (at most {CALLS_MAX}).</p> : null}
      <div className="button-row">
        <button className="primary" disabled={disabled || !!busy || !name.trim()} onClick={submit}><Plus size={14} />Create suite</button>
        {onCancel ? <button disabled={!!busy} onClick={onCancel}>Cancel</button> : null}
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------
// Runs: the history, one run, and two compared
// ---------------------------------------------------------------------------
function RunHistory({ runs, limit, error, openId, opening, picked, busy, onOpen, onPick, onCompare, onMore }: {
  runs: EvalRun[]; limit: number; error: string; openId: string; opening: string; picked: string[]; busy: string;
  onOpen: (id: string) => void; onPick: (id: string) => void; onCompare: () => void; onMore: () => void;
}) {
  return (
    <Panel title="Run history">
      <ErrorBanner message={error} />
      <div className="eval-run-list">
        {runs.map((run) => {
          const rate = run.summary ? run.summary.pass_rate : run.results.length ? run.results.reduce((sum, item) => sum + (item.score || 0), 0) / run.results.length / 100 : 0;
          const when = formatTime(run.created_at);
          return (
            <div className="eval-run-row" key={run.id}>
              <input type="checkbox" aria-label={`Compare run ${run.id} from ${when}`} checked={picked.includes(run.id)} onChange={() => onPick(run.id)} />
              <button className={run.id === openId ? "selected" : ""} aria-current={run.id === openId ? "true" : undefined} disabled={opening === run.id} onClick={() => onOpen(run.id)}>
                <span>
                  <strong>{when} · score {run.score}</strong>
                  <small>Run {run.id} · {run.mode}{typeof run.summary?.agent_version === "number" ? ` · version ${run.summary.agent_version}` : ""} · pass rate {percent(rate)}{opening === run.id ? " · opening..." : ""}</small>
                </span>
                <StatusBadge value={run.status} intent={statusIntent(run.status)} />
              </button>
            </div>
          );
        })}
      </div>
      {!runs.length && !error ? <EmptyState inline>No runs of this suite yet. Run it to make one.</EmptyState> : null}
      {runs.length >= limit ? (
        <p className="table-truncated" role="note">
          Showing the {runs.length.toLocaleString()} most recent runs; older runs are not loaded.
          {limit < RUNS_LIST_MAX ? <button onClick={onMore}>Load {RUNS_MORE} more</button> : null}
        </p>
      ) : null}
      <div className="button-row">
        <button disabled={picked.length !== 2 || !!busy} onClick={onCompare}><GitCompareArrows size={14} />Compare selected</button>
        <span className="panel-description">{picked.length === 2 ? "Two runs selected." : `Tick two runs to compare (${picked.length} selected).`}</span>
      </div>
    </Panel>
  );
}

function RunDetail({ run, agentId, onOpenAgent }: { run: EvalRun; agentId: string; onOpenAgent?: OpenAgent }) {
  const summary = run.summary;
  const version = typeof summary?.agent_version === "number" ? summary.agent_version : null;
  const agent = summary?.agent_id || agentId;
  const [expanded, setExpanded] = useState<string[]>([]);
  useEffect(() => { setExpanded([]); }, [run.id]);
  const toggle = (key: string) => setExpanded((current) => current.includes(key) ? current.filter((item) => item !== key) : [...current, key]);
  const objectives = (summary?.objectives || []).map((item): TableRow => ({
    objective: METRICS[item.metric]?.label || item.metric,
    threshold: item.threshold,
    value: item.value ?? "not measured",
    result: item.passed ? "met" : "not met"
  }));
  return (
    <div className="eval-row">
      <Panel title={`Run ${run.id}`} ariaLabel="Eval run" action={<StatusBadge value={run.status} intent={statusIntent(run.status)} />}>
        <KeyValueGrid data={summary ? {
          status: run.status,
          score: run.score,
          pass_rate: percent(summary.pass_rate),
          lowest_case_pass_rate: percent(summary.min_pass_rate),
          mean_judge_score: summary.mean_judge_score ?? "no model judge",
          iterations_per_case: summary.iterations,
          agent_version: version !== null ? `version ${version} of ${agent}` : "not recorded (a run from before versions)",
          model: [summary.provider_id, summary.model_name].filter(Boolean).join(" · ") || "not recorded",
          model_calls: summary.invocations ? `${summary.invocations.agent} agent, ${summary.invocations.judge} judge` : "not recorded",
          started: formatTime(run.created_at),
          finished: formatTime(run.completed_at)
        } : {
          status: run.status,
          score: run.score,
          mode: "keyword planner",
          started: formatTime(run.created_at)
        }} />
        {version !== null && onOpenAgent ? (
          <div className="button-row"><button onClick={() => onOpenAgent({ projectId: run.project_id, agentId: agent, version })}>Open version {version}</button></div>
        ) : null}
        {summary ? (
          <>
            <p className="panel-description" role="note">This run was a sandbox: the actions the agent proposed were checked and recorded in the run only. No approval request was opened and nothing was written.</p>
            <h3 className="eval-subheading">Objectives</h3>
            <DataTable rows={objectives} empty="No objectives: the run passes when every case passes every iteration." />
          </>
        ) : <p className="panel-description" role="note">A keyword run scores the keyword planner: each case's score is the share of its two checks that held.</p>}
        <h3 className="eval-subheading">Cases</h3>
        <div className="eval-case-list">
          {run.results.map((item, index) => {
            const key = String(item.case_id || `case-${index + 1}`);
            const open = expanded.includes(key);
            const rate = typeof item.pass_rate === "number" ? item.pass_rate : (item.score || 0) / 100;
            const passed = typeof item.passed === "boolean" ? item.passed : item.score === 100;
            return (
              <article className="eval-case" key={key}>
                <button className="eval-case-toggle" aria-expanded={open} onClick={() => toggle(key)}>
                  {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                  <span>
                    <strong>{key}</strong>
                    <small>pass rate {percent(rate)}{item.total_iterations ? ` · ${item.passed_iterations ?? 0} of ${item.total_iterations} iterations passed` : ""}</small>
                  </span>
                  <StatusBadge value={passed ? "PASSED" : "FAILED"} intent={passed ? "success" : "danger"} />
                </button>
                {open ? <CaseDetail item={item} onTrace={onOpenAgent ? (runId) => onOpenAgent({ projectId: run.project_id, agentId: agent, version, runId }) : undefined} /> : null}
              </article>
            );
          })}
        </div>
        {!run.results.length ? <EmptyState inline>This run has no cases.</EmptyState> : null}
      </Panel>
    </div>
  );
}

function CaseDetail({ item, onTrace }: { item: EvalCaseResult; onTrace?: (runId: string) => void }) {
  if (!item.iterations) {
    return (
      <div className="eval-case-body">
        {item.prompt ? <p className="eval-prompt"><strong>Prompt:</strong> {item.prompt}</p> : null}
        <ul className="eval-checks">
          {Object.entries(item.checks || {}).map(([name, ok]) => (
            <li key={name}><StatusBadge value={ok ? "PASSED" : "FAILED"} intent={ok ? "success" : "danger"} /><code>{name}</code></li>
          ))}
        </ul>
        <KeyValueGrid data={{ proposed_actions: (item.actual_actions || []).join(", ") || "none", object_types_read: (item.actual_context_object_types || []).join(", ") || "none" }} />
      </div>
    );
  }
  const rates = Object.entries(item.check_pass_rates || {}).map(([check, rate]): TableRow => ({ check, pass_rate: percent(rate) }));
  return (
    <div className="eval-case-body">
      {item.prompt ? <p className="eval-prompt"><strong>Prompt:</strong> {item.prompt}</p> : null}
      {rates.length ? <DataTable rows={rates} /> : null}
      {item.iterations.map((iteration) => <IterationDetail key={iteration.iteration} iteration={iteration} onTrace={onTrace} />)}
    </div>
  );
}

function IterationDetail({ iteration, onTrace }: { iteration: EvalIteration; onTrace?: (runId: string) => void }) {
  const calls = (iteration.tool_calls || []).map((call): TableRow => ({
    tool: call.tool,
    arguments: call.input === undefined || call.input === null ? "" : JSON.stringify(call.input),
    result: call.is_error ? `refused: ${[call.status, call.error].filter((part) => part !== undefined && part !== null && part !== "").join(" ")}`
      : call.sandbox_proposal_id ? `sandboxed as ${call.sandbox_proposal_id}` : typeof call.returned === "number" ? `${call.returned} returned` : typeof call.count === "number" ? `count ${call.count}` : call.policy_decision || "ok",
    ids: (call.ids || []).join(", ")
  }));
  const proposals = (iteration.proposals || []).map((proposal): TableRow => ({
    action: proposal.action_type_id,
    parameters: typeof proposal.parameters === "string" ? proposal.parameters : JSON.stringify(proposal.parameters || {}),
    reason: proposal.reason || "",
    sandbox_id: proposal.sandbox_proposal_id
  }));
  return (
    <section className="eval-iteration" aria-label={`Iteration ${iteration.iteration}`}>
      <header>
        <h4>Iteration {iteration.iteration}</h4>
        <StatusBadge value={iteration.passed ? "PASSED" : "FAILED"} intent={iteration.passed ? "success" : "danger"} />
      </header>
      {iteration.reasons?.length ? (
        <ul className="eval-reasons" aria-label="Why it failed">{iteration.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>
      ) : null}
      <h5>Answer</h5>
      <p className="eval-answer">{iteration.answer || "No answer."}</p>
      <h5>Checks</h5>
      {iteration.checks?.length ? (
        <ul className="eval-checks">
          {iteration.checks.map((check, index) => (
            <li key={index}>
              <StatusBadge value={check.passed ? "PASSED" : "FAILED"} intent={check.passed ? "success" : "danger"} />
              <code>{check.check}</code>
              <span>{check.detail}{typeof check.score === "number" ? ` (score ${check.score})` : ""}</span>
            </li>
          ))}
        </ul>
      ) : <EmptyState inline>No checks ran{iteration.error ? ": the model call failed" : ""}.</EmptyState>}
      <h5>Tool calls</h5>
      <DataTable rows={calls} empty="The agent called no tools." />
      <h5>Proposed actions (sandboxed)</h5>
      <p className="panel-description">Not real approval requests: each was validated and recorded in this run only. Nothing was written and no one was asked to approve it.</p>
      <DataTable rows={proposals} empty="The agent proposed no action." />
      <p className="eval-ids">Gateway run {iteration.gateway_run_id || "none"} · agent run {iteration.agent_run_id || "none"}</p>
      {iteration.agent_run_id && onTrace ? (
        <div className="button-row"><button onClick={() => onTrace(iteration.agent_run_id as string)}>Open trace of iteration {iteration.iteration}</button></div>
      ) : null}
    </section>
  );
}

function changeOf(item: CaseComparison): string {
  if (item.only_in) return `only in ${item.only_in === "a" ? "the baseline" : "the newer run"}`;
  return item.change || "same";
}

function ComparisonPanel({ comparison }: { comparison: EvalComparison }) {
  const rows = comparison.cases.map((item): TableRow => ({
    case: item.case_id,
    baseline: item.a ? percent(item.a.pass_rate) : "absent",
    newer: item.b ? percent(item.b.pass_rate) : "absent",
    delta: points(item.pass_rate_delta),
    change: changeOf(item),
    changed_checks: item.changed_checks.map((check) => `${check.check} ${percent(check.a)} to ${percent(check.b)}`).join("; ")
  }));
  const list = (ids: string[]) => ids.length ? ids.join(", ") : "none";
  return (
    <Panel title="Compare runs" ariaLabel="Run comparison" action={<GitCompareArrows size={16} />}>
      <KeyValueGrid data={{
        baseline: `Run ${comparison.a.id} · ${comparison.a.status} · score ${comparison.a.score} · ${formatTime(comparison.a.created_at)}`,
        newer: `Run ${comparison.b.id} · ${comparison.b.status} · score ${comparison.b.score} · ${formatTime(comparison.b.created_at)}`,
        pass_rate: `${percent(comparison.a.pass_rate)} to ${percent(comparison.b.pass_rate)} (${points(comparison.pass_rate_delta)})`,
        score_change: `${comparison.score_delta > 0 ? "+" : ""}${comparison.score_delta}`,
        status: comparison.status_changed ? `changed from ${comparison.a.status} to ${comparison.b.status}` : "unchanged"
      }} />
      <div className="eval-change-lists">
        <div role="group" aria-label="Regressed cases">
          <StatusBadge value="regressed" intent={comparison.regressed.length ? "danger" : "neutral"} />
          <span>Passed in the baseline, fail now: {list(comparison.regressed)}</span>
        </div>
        <div role="group" aria-label="Fixed cases">
          <StatusBadge value="fixed" intent={comparison.fixed.length ? "success" : "neutral"} />
          <span>Failed in the baseline, pass now: {list(comparison.fixed)}</span>
        </div>
      </div>
      <DataTable rows={rows} empty="Neither run has cases." />
    </Panel>
  );
}
