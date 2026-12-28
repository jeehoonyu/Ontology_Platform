import { useCallback, useEffect, useMemo, useState } from "react";
import { GitCompareArrows, History, PencilLine, Plus, RefreshCw, Rocket, Save } from "lucide-react";
import { DataTable, EmptyState, ErrorBanner, KeyValueGrid, LoadingState, Panel, StatusBadge } from "../components/data/DataDisplay";
import { serverMessage } from "../lib/serverMessage";
import type { JsonValue, TableRow } from "../types";
import {
  defaultModelOf,
  listProjectActionTypes,
  listProjectAgents,
  listProjectObjectTypes,
  listProjectsForModels,
  listProviders,
  type GatewayProvider,
  type OntologyChoice,
  type ProjectAgent,
  type TenancyProjectRow
} from "../api/modelProvidersApi";
import { listEvalSuites, type EvalSuite } from "../api/evalSuitesApi";
import {
  diffVersions,
  getAgentTools,
  getVersion,
  LIST_MAX,
  listAgentFeedback,
  listRunSummaries,
  listVersions,
  recordVersion,
  refusalOf,
  releaseVersion,
  setAgentModel,
  updateAgent,
  type AgentChanges,
  type AgentFeedback,
  type AgentTools,
  type AgentVersion,
  type ReleaseRefusal,
  type RunSummary,
  type VersionChange,
  type VersionDiff,
  type VersionList
} from "../api/agentVersionsApi";
import { AgentRunTrace, type TraceTarget } from "./AgentRunTrace";

/**
 * ModelOps' Agents tab (G5 of PLAN_EVALS_ROUND_2026-12-28): one agent's versions (G1), the current and
 * the released one marked, two versions compared, a version recorded with a note, and a version released
 * on the evidence of a passing model-mode eval run of it; the feedback people gave its runs, by version;
 * and its recent runs, each opening its trace (G2), from which a run can be kept as an eval case. The agent
 * itself is changed in "Edit agent", which says which version the change recorded.
 *
 * It is reached from the tab, from an eval run's version on Agent Evals, and from an answer's Trace in
 * AIP Assist, each of which says which project, agent, version or run to open (`AgentFocus`).
 */

export interface AgentFocus {
  projectId: string;
  agentId: string;
  version?: number | null;
  runId?: string | null;
  /** Changes on every request, so asking for the same place twice opens it twice. */
  key: number;
}

const VERSIONS_FIRST = 20;
const RUNS_FIRST = 20;
const FEEDBACK_FIRST = 20;
const MORE = 50;

const formatTime = (epoch?: number | null) => (epoch ? new Date(epoch * 1000).toLocaleString() : "not recorded");
const show = (value: JsonValue | undefined): string => (value === null || value === undefined ? "none" : typeof value === "string" ? value || "empty" : JSON.stringify(value));
const list = (items?: string[]) => (items?.length ? items.join(", ") : "none");

/** A 409 from release, in plain words: what is missing and what to do about it. */
function refusalWords(refusal: ReleaseRefusal, version: number, current: number | null, suiteName: string): string {
  const latest = refusal.latest_run;
  switch (refusal.reason) {
    case "no_runs":
      return `${suiteName} has never been run. Run it on Agent Evals; a run uses the agent's current version${current ? ` (version ${current})` : ""}.`;
    case "no_run_on_version":
      return `${suiteName} has runs, but none on version ${version}${latest ? ` (its latest run, ${latest.status}, was on version ${latest.agent_version ?? "unknown"})` : ""}. `
        + (version === current ? "Run the suite now: it runs this version." : `A run always uses the current version (${current ?? "unknown"}), so version ${version} needs a passing run made while it was current.`);
    case "no_passing_run_on_version":
      return `No run of ${suiteName} on version ${version} passed (${refusal.runs_on_version ?? 0} run${refusal.runs_on_version === 1 ? "" : "s"} on it). Fix the agent, record a version and run the suite again.`;
    case "suite_not_model_mode":
      return `${suiteName} scores the keyword planner, not the agent's model. Only a model-mode suite can release a version.`;
    case "suite_targets_another_agent":
      return `${suiteName} grades another agent${refusal.target_agent_id ? ` (${refusal.target_agent_id})` : ""}, so it cannot release this one.`;
    case "suite_settings_invalid":
      return `${suiteName}'s settings are not valid, so its runs cannot release a version.`;
    default:
      return refusal.message || "The release was refused.";
  }
}

function changeRows(change: VersionChange): Array<[string, string]> {
  const rows: Array<[string, string]> = [];
  if (change.added?.length) rows.push(["added", list(change.added)]);
  if (change.removed?.length) rows.push(["removed", list(change.removed)]);
  if (change.changed?.length) rows.push(["changed", list(change.changed)]);
  if (change.reordered) rows.push(["order", "the tools were reordered"]);
  return rows;
}

export function AgentVersionsPanel({ focus, onOpenSuites }: { focus: AgentFocus | null; onOpenSuites?: () => void }) {
  const [projects, setProjects] = useState<TenancyProjectRow[]>([]);
  const [projectId, setProjectId] = useState("");
  const [agents, setAgents] = useState<ProjectAgent[]>([]);
  const [suites, setSuites] = useState<EvalSuite[]>([]);
  const [agentId, setAgentId] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [versions, setVersions] = useState<VersionList | null>(null);
  const [versionLimit, setVersionLimit] = useState(VERSIONS_FIRST);
  const [versionsTick, setVersionsTick] = useState(0);
  const [versionsError, setVersionsError] = useState("");
  const [selected, setSelected] = useState<number | null>(null);
  const [detail, setDetail] = useState<AgentVersion | null>(null);
  const [detailError, setDetailError] = useState("");

  const [diff, setDiff] = useState<VersionDiff | null>(null);
  const [diffFrom, setDiffFrom] = useState("");
  const [diffTo, setDiffTo] = useState("");

  const [feedback, setFeedback] = useState<AgentFeedback | null>(null);
  const [feedbackVersion, setFeedbackVersion] = useState("");
  const [feedbackLimit, setFeedbackLimit] = useState(FEEDBACK_FIRST);
  const [feedbackError, setFeedbackError] = useState("");

  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runLimit, setRunLimit] = useState(RUNS_FIRST);
  const [runsTick, setRunsTick] = useState(0);
  const [runsError, setRunsError] = useState("");
  const [versionsKnown, setVersionsKnown] = useState(true);
  const [trace, setTrace] = useState<TraceTarget | null>(null);

  const project = projects.find((item) => item.id === projectId);
  const can = (permission: string) => !project?.permissions || project.permissions.includes(permission) || project.permissions.includes("*") || project.permissions.includes("administer");
  const agent = agents.find((item) => item.id === agentId) || null;
  const agentSuites = useMemo(() => suites.filter((suite) => suite.target_agent_id === agentId), [suites, agentId]);

  const resetAgentViews = () => {
    setVersions(null); setSelected(null); setDetail(null); setDiff(null); setDiffFrom(""); setDiffTo("");
    setFeedback(null); setFeedbackVersion(""); setRuns([]); setTrace(null);
    setVersionLimit(VERSIONS_FIRST); setRunLimit(RUNS_FIRST); setFeedbackLimit(FEEDBACK_FIRST);
  };

  const loadProject = useCallback(async (nextProject: string, preferredAgent = "") => {
    if (!nextProject) { setAgents([]); setSuites([]); setAgentId(""); return; }
    const [nextAgents, nextSuites] = await Promise.all([listProjectAgents(nextProject), listEvalSuites(nextProject)]);
    setAgents(nextAgents); setSuites(nextSuites);
    setAgentId((current) => [preferredAgent, current].find((id) => id && nextAgents.some((item) => item.id === id)) || nextAgents[0]?.id || "");
  }, []);

  const refresh = useCallback(async (nextProject?: string, preferredAgent?: string) => {
    setLoading(true); setError("");
    try {
      const nextProjects = await listProjectsForModels();
      setProjects(nextProjects);
      const chosen = [nextProject, projectId].find((id) => id && nextProjects.some((item) => item.id === id)) || nextProjects[0]?.id || "";
      setProjectId(chosen);
      await loadProject(chosen, preferredAgent);
      setVersionsTick((tick) => tick + 1); setRunsTick((tick) => tick + 1);
    } catch (cause) {
      setError(serverMessage(cause));
    } finally {
      setLoading(false);
    }
  }, [loadProject, projectId]);

  // The first load, and every request to open a place (an eval run's version, an answer's trace).
  useEffect(() => {
    if (focus) {
      resetAgentViews();
      if (focus.version) setSelected(focus.version);
      if (focus.runId) setTrace({ runId: focus.runId, version: focus.version ?? null });
      void refresh(focus.projectId, focus.agentId);
    } else {
      void refresh();
    }
  }, [focus?.key]); // eslint-disable-line react-hooks/exhaustive-deps

  // The agent's versions, newest first.
  useEffect(() => {
    if (!agentId) { setVersions(null); return; }
    let open = true;
    setVersionsError("");
    listVersions(agentId, versionLimit).then((body) => {
      if (!open) return;
      setVersions(body);
      setSelected((current) => current ?? body.current_version);
      setDiffFrom((current) => current || String(body.versions[1]?.version ?? body.current_version));
      setDiffTo((current) => current || String(body.current_version));
    }, (cause) => { if (open) setVersionsError(serverMessage(cause)); });
    return () => { open = false; };
  }, [agentId, versionLimit, versionsTick]);

  // The selected version, with its snapshot.
  useEffect(() => {
    if (!agentId || !selected) { setDetail(null); return; }
    let open = true;
    setDetailError("");
    getVersion(agentId, selected).then((body) => { if (open) setDetail(body); }, (cause) => { if (open) { setDetail(null); setDetailError(serverMessage(cause)); } });
    return () => { open = false; };
  }, [agentId, selected, versionsTick]);

  // Feedback, for every version or one.
  useEffect(() => {
    if (!agentId) { setFeedback(null); return; }
    let open = true;
    setFeedbackError("");
    listAgentFeedback(agentId, feedbackLimit, feedbackVersion ? Number(feedbackVersion) : null)
      .then((body) => { if (open) setFeedback(body); }, (cause) => { if (open) setFeedbackError(serverMessage(cause)); });
    return () => { open = false; };
  }, [agentId, feedbackLimit, feedbackVersion, runsTick]);

  // Recent runs, each with the version it used (the summary carries it).
  useEffect(() => {
    if (!agentId) { setRuns([]); return; }
    let open = true;
    setRunsError("");
    listRunSummaries(agentId, runLimit).then((rows) => {
      if (!open) return;
      setVersionsKnown(rows.every((row) => row.agent_version !== undefined));
      setRuns(rows.map((row) => ({ ...row, agent_version: row.agent_version ?? null })));
    }, (cause) => { if (open) setRunsError(serverMessage(cause)); });
    return () => { open = false; };
  }, [agentId, runLimit, runsTick]);

  const act = async (label: string, operation: () => Promise<string | void>) => {
    setBusy(label); setError(""); setNotice("");
    try { setNotice((await operation()) || label); } catch (cause) { setError(serverMessage(cause)); }
    finally { setBusy(""); }
  };

  const changeProject = (next: string) => {
    setProjectId(next); resetAgentViews(); setLoading(true); setError(""); setNotice("");
    loadProject(next).catch((cause) => setError(serverMessage(cause))).finally(() => setLoading(false));
  };

  const changeAgent = (next: string) => { setAgentId(next); resetAgentViews(); setNotice(""); };

  const openVersion = (version: number) => { setSelected(version); setNotice(`Showing version ${version}`); };

  const current = versions?.current_version ?? null;
  const released = versions?.released_version ?? null;
  const versionOptions = versions?.versions.map((item) => item.version) || [];

  return (
    <>
      <div className="modelops-topbar">
        <label><span>Project</span><select aria-label="Agents project" value={projectId} onChange={(event) => changeProject(event.target.value)}>
          {!projects.length ? <option value="">No projects</option> : null}
          {projects.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
        </select></label>
        <label><span>Agent</span><select aria-label="Agent" value={agentId} onChange={(event) => changeAgent(event.target.value)}>
          {!agents.length ? <option value="">No agents</option> : null}
          {agents.map((item) => <option key={item.id} value={item.id}>{item.display_name} ({item.id})</option>)}
        </select></label>
        <span />
        <button aria-label="Refresh agents" title="Refresh" disabled={!!busy} onClick={() => void refresh(projectId, agentId)}><RefreshCw size={15} /></button>
      </div>
      <ErrorBanner message={error} />
      <div className="inline-success" role="status">{notice}</div>
      {loading ? <LoadingState label="Loading agents..." /> : null}
      {project && !can("publish") ? (
        <p className="panel-description" role="note">
          You can read this project's agents, versions and runs, and rate runs. {can("edit") ? "" : "Recording a version or saving a run as a case needs edit; "}releasing a version needs publish in {project.display_name || project.id}.
        </p>
      ) : null}
      {!loading && !agents.length && projectId ? (
        <EmptyState title="No agents in this project" description="Create a model agent on the Language Models tab; its versions, runs and feedback show here." />
      ) : null}
      {agent ? (
        <>
          <div className="modelops-layout">
            <Panel title="Versions" action={<History size={16} />}>
              <ErrorBanner message={versionsError} />
              <div className="modelops-resource-list">
                {(versions?.versions || []).map((item) => (
                  <button key={item.version} className={item.version === selected ? "selected" : ""} aria-current={item.version === selected ? "true" : undefined} onClick={() => setSelected(item.version)}>
                    <span>
                      <strong>Version {item.version}{item.version === current ? " · current" : ""}{item.version === released ? " · released" : ""}</strong>
                      <small>{item.note || "no note"} · {item.created_by} · {formatTime(item.created_at)}</small>
                    </span>
                    {item.version === released ? <StatusBadge value="released" intent="success" />
                      : item.released ? <StatusBadge value="released before" intent="neutral" />
                      : item.version === current ? <StatusBadge value="current" intent="neutral" /> : <span />}
                  </button>
                ))}
              </div>
              {versions && versions.versions.length >= versionLimit ? (
                <p className="table-truncated" role="note">
                  Showing the {versions.versions.length.toLocaleString()} newest versions; older versions are not loaded.
                  {versionLimit < LIST_MAX ? <button onClick={() => setVersionLimit((limit) => Math.min(LIST_MAX, limit + MORE))}>Load {MORE} more</button> : null}
                </p>
              ) : null}
              <RecordVersion disabled={!!busy || !can("edit")} onRecord={(note) => void act("Version recorded", async () => {
                const row = await recordVersion(agentId, note);
                setSelected(row.version); setVersionsTick((tick) => tick + 1);
                return row.created ? `Version ${row.version} recorded` : `Nothing that decides behaviour changed since version ${row.version}, so no version was recorded.`;
              })} />
            </Panel>
            <VersionDetail version={detail} error={detailError} selected={selected} current={current} released={released} suites={agentSuites}
              busy={busy} canRelease={can("publish")} onOpenSuites={onOpenSuites}
              onRelease={(version, suite, onRefused) => void act("Version released", async () => {
                try {
                  const row = await releaseVersion(agentId, version, suite.id);
                  setVersionsTick((tick) => tick + 1);
                  return `Version ${row.version} released on run ${row.release.eval_run_id} of ${suite.display_name}`;
                } catch (cause) {
                  const refused = refusalOf(cause);
                  if (refused?.status === 409 && typeof refused.detail.reason === "string") {
                    onRefused(refusalWords(refused.detail as unknown as ReleaseRefusal, version, current, suite.display_name),
                              typeof refused.detail.message === "string" ? refused.detail.message : "");
                    return "The release was refused; nothing changed.";
                  }
                  throw cause;
                }
              })} />
          </div>
          <div className="modelops-layout eval-row agent-edit-row">
            <EditAgent agent={agent} projectId={projectId} current={current} canEdit={can("edit")} locked={!!busy}
              onSaved={async (version) => {
                setSelected(version); setVersionsTick((tick) => tick + 1);
                try { setAgents(await listProjectAgents(projectId)); } catch (cause) { setError(serverMessage(cause)); }
              }} />
          </div>
          <div className="modelops-layout eval-row">
            <Panel title="Compare versions" ariaLabel="Version comparison" action={<GitCompareArrows size={16} />}>
              <div className="form-grid">
                <label><span>From version</span><select aria-label="From version" value={diffFrom} onChange={(event) => { setDiffFrom(event.target.value); setDiff(null); }}>
                  {versionOptions.map((item) => <option key={item} value={item}>Version {item}</option>)}
                </select></label>
                <label><span>To version</span><select aria-label="To version" value={diffTo} onChange={(event) => { setDiffTo(event.target.value); setDiff(null); }}>
                  {versionOptions.map((item) => <option key={item} value={item}>Version {item}</option>)}
                </select></label>
              </div>
              <div className="button-row">
                <button disabled={!!busy || !diffFrom || !diffTo} onClick={() => void act("Versions compared", async () => {
                  const result = await diffVersions(agentId, Number(diffFrom), Number(diffTo));
                  setDiff(result);
                  return `Compared version ${diffFrom} with version ${diffTo}`;
                })}><GitCompareArrows size={14} />Compare versions</button>
              </div>
              {diff ? <DiffView diff={diff} /> : <EmptyState inline>Choose two versions and press Compare: each field that decides behaviour and changed is listed with its old and new value.</EmptyState>}
            </Panel>
            <FeedbackPanel feedback={feedback} error={feedbackError} versions={versionOptions} filter={feedbackVersion} limit={feedbackLimit}
              onFilter={(value) => { setFeedbackVersion(value); setFeedbackLimit(FEEDBACK_FIRST); }}
              onMore={() => setFeedbackLimit((limit) => Math.min(LIST_MAX, limit + MORE))} />
          </div>
          <div className="eval-row">
            <Panel title="Recent runs">
              <ErrorBanner message={runsError} />
              {!versionsKnown ? <p className="panel-description" role="note">The version each run used could not be read, so it shows as unknown.</p> : null}
              <div className="eval-run-list agent-run-list">
                {runs.map((run) => (
                  <div className="eval-run-row" key={run.run_id}>
                    <button className={trace?.runId === run.run_id ? "selected" : ""} aria-current={trace?.runId === run.run_id ? "true" : undefined}
                      onClick={() => setTrace({ runId: run.run_id, version: run.agent_version ?? null })}>
                      <span>
                        <strong>{formatTime(run.created_at)} · {typeof run.agent_version === "number" ? `version ${run.agent_version}` : "version unknown"} · {run.prompt_preview || "no prompt"}</strong>
                        <small>
                          Run {run.run_id} · {run.mode === "model" ? `${run.model_name || "model"}, ${run.rounds ?? 0} round${run.rounds === 1 ? "" : "s"}` : "keyword selection"}
                          {` · ${run.tool_call_count} tool call${run.tool_call_count === 1 ? "" : "s"} · ${run.proposal_count} proposal${run.proposal_count === 1 ? "" : "s"}`}
                          {run.answer_hidden ? " · answer hidden from you" : ""}
                        </small>
                      </span>
                      <StatusBadge value={run.error ? "error" : run.decision || "ok"} intent={run.error ? "danger" : "neutral"} />
                    </button>
                  </div>
                ))}
              </div>
              {!runs.length && !runsError ? <EmptyState inline>No runs of this agent yet. Ask it something in AIP Assist, or run an eval suite on it.</EmptyState> : null}
              {runs.length >= runLimit ? (
                <p className="table-truncated" role="note">
                  Showing the {runs.length.toLocaleString()} most recent runs; older runs are not loaded.
                  {runLimit < LIST_MAX ? <button onClick={() => setRunLimit((limit) => Math.min(LIST_MAX, limit + MORE))}>Load {MORE} more</button> : null}
                </p>
              ) : null}
            </Panel>
          </div>
          {trace ? (
            <div className="eval-row">
              <AgentRunTrace target={trace} canEdit={can("edit")} onClose={() => setTrace(null)} onOpenVersion={openVersion} />
            </div>
          ) : null}
        </>
      ) : null}
    </>
  );
}

const sameIds = (a: string[], b: string[]) => [...a].sort().join("\n") === [...b].sort().join("\n");
const choicesWith = (choices: OntologyChoice[], kept: string[]): OntologyChoice[] =>
  [...choices, ...kept.filter((id) => !choices.some((item) => item.id === id)).map((id) => ({ id, display_name: `${id} (not found in this project)` }))];

/**
 * The selected agent's own fields (`PATCH /aip/agents/{id}`) and its model provider and model (`PUT
 * /aip/agents/{id}/tools`, which replaces the whole configuration, so the tools and retrieval are read
 * first and sent back unchanged). Only what was changed is sent. Says which version was recorded.
 */
function EditAgent({ agent, projectId, current, canEdit, locked, onSaved }: {
  agent: ProjectAgent; projectId: string; current: number | null; canEdit: boolean; locked: boolean;
  onSaved: (version: number) => Promise<void>;
}) {
  const [objectTypes, setObjectTypes] = useState<OntologyChoice[]>([]);
  const [actionTypes, setActionTypes] = useState<OntologyChoice[]>([]);
  const [providers, setProviders] = useState<GatewayProvider[]>([]);
  const [tools, setTools] = useState<AgentTools | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [tick, setTick] = useState(0);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [prompt, setPrompt] = useState("");
  const [types, setTypes] = useState<string[]>([]);
  const [actions, setActions] = useState<string[]>([]);
  const [approval, setApproval] = useState(true);
  const [providerId, setProviderId] = useState("");
  const [model, setModel] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // What the agent may choose from, and its model as configured now.
  useEffect(() => {
    let open = true;
    setLoaded(false); setLoadError("");
    Promise.allSettled([listProjectObjectTypes(projectId), listProjectActionTypes(projectId), listProviders(projectId), getAgentTools(agent.id)])
      .then(([typeRows, actionRows, providerRows, config]) => {
        if (!open) return;
        setObjectTypes(typeRows.status === "fulfilled" ? typeRows.value : []);
        setActionTypes(actionRows.status === "fulfilled" ? actionRows.value : []);
        setProviders(providerRows.status === "fulfilled" ? providerRows.value : []);
        setTools(config.status === "fulfilled" ? config.value : null);
        const failed = [typeRows, actionRows, providerRows, config].find((item) => item.status === "rejected");
        if (failed && failed.status === "rejected") setLoadError(`Some choices could not be read: ${serverMessage(failed.reason)}`);
        setLoaded(config.status === "fulfilled");
      });
    return () => { open = false; };
  }, [projectId, agent.id, tick]);

  const baseTypes = useMemo(() => agent.allowed_object_types || [], [agent]);
  const baseActions = useMemo(() => agent.allowed_actions || [], [agent]);
  // The form starts from the agent as it is, again whenever it is read again.
  useEffect(() => {
    setName(agent.display_name || ""); setDescription(agent.description || ""); setPrompt(agent.system_prompt || "");
    setTypes(baseTypes); setActions(baseActions); setApproval(agent.approval_required !== false);
  }, [agent, baseTypes, baseActions]);
  useEffect(() => { setProviderId(tools?.model_provider_id || ""); setModel(tools?.model_name || ""); }, [tools]);
  useEffect(() => { setError(""); setNotice(""); }, [agent.id]);

  const changes: AgentChanges = {};
  if (name.trim() !== (agent.display_name || "")) changes.display_name = name.trim();
  if (description.trim() !== (agent.description || "").trim()) changes.description = description.trim() || null;
  if (prompt.trim() !== (agent.system_prompt || "").trim()) changes.system_prompt = prompt.trim() || null;
  if (!sameIds(types, baseTypes)) changes.allowed_object_types = types;
  if (!sameIds(actions, baseActions)) changes.allowed_actions = actions;
  if (approval !== (agent.approval_required !== false)) changes.approval_required = approval;
  const modelChanged = loaded && (providerId !== (tools?.model_provider_id || "") || model.trim() !== (tools?.model_name || ""));
  const changed = Object.keys(changes).length > 0 || modelChanged;
  const chosen = providers.find((item) => item.id === providerId) || null;
  const picked = (event: React.ChangeEvent<HTMLSelectElement>) => Array.from(event.target.selectedOptions, (option) => option.value);

  const save = async () => {
    if (!name.trim()) { setError("The agent needs a display name."); return; }
    setSaving(true); setError(""); setNotice("");
    let version: number | null = null;
    let created = false;
    try {
      if (Object.keys(changes).length) {
        const updated = await updateAgent(agent.id, changes);
        version = updated.version.version; created = updated.version_created;
      }
      if (modelChanged) {
        const before = version ?? current;
        try {
          const saved = await setAgentModel(agent.id, providerId, model.trim());
          if (typeof saved.agent_version === "number") {
            created = created || (before !== null && saved.agent_version !== before);
            version = saved.agent_version;
          }
        } catch (cause) {
          const words = serverMessage(cause);
          setError(version !== null ? `The agent's fields were saved (version ${version}), but its model was not: ${words}` : words);
          if (version !== null) await onSaved(version);
          setTick((value) => value + 1);
          return;
        }
      }
      if (version !== null) await onSaved(version);
      setTick((value) => value + 1);
      setNotice(version === null ? "Saved."
        : created ? `Saved. Version ${version} recorded.`
        : `Saved. Nothing that decides behaviour changed, so no version was recorded; the agent is still version ${version}.`);
    } catch (cause) {
      setError(serverMessage(cause));
    } finally {
      setSaving(false);
    }
  };

  const disabled = !canEdit || saving || locked;
  return (
    <Panel title="Edit agent" ariaLabel="Edit agent" className="agent-edit-form" action={<PencilLine size={16} />}>
      <p className="panel-description">
        Change {agent.display_name} ({agent.id}). Saving a change to anything that decides behaviour records a new version; the description alone does not.
      </p>
      {!canEdit ? <p className="panel-description" role="note">Editing the agent needs edit in this project.</p> : null}
      <ErrorBanner message={loadError} />
      <div className="form-grid">
        <label><span>Display name</span><input aria-label="Display name" maxLength={200} value={name} disabled={disabled} onChange={(event) => setName(event.target.value)} /></label>
        <label><span>Description (not behaviour)</span><input aria-label="Description" maxLength={4000} value={description} disabled={disabled} onChange={(event) => setDescription(event.target.value)} /></label>
        <label className="span-2"><span>System prompt</span><textarea aria-label="System prompt" maxLength={20000} value={prompt} disabled={disabled} onChange={(event) => setPrompt(event.target.value)} /></label>
        <label><span>Object types it reads</span><select aria-label="Object types it reads" multiple size={4} value={types} disabled={disabled} onChange={(event) => setTypes(picked(event))}>
          {choicesWith(objectTypes, types).map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
        </select></label>
        <label><span>Actions it may propose</span><select aria-label="Actions it may propose" multiple size={4} value={actions} disabled={disabled} onChange={(event) => setActions(picked(event))}>
          {choicesWith(actionTypes, actions).map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
        </select></label>
        <label><span>Model provider</span><select aria-label="Model provider" value={providerId} disabled={disabled || !loaded} onChange={(event) => setProviderId(event.target.value)}>
          <option value="">The project's agent default</option>
          {providers.map((item) => <option key={item.id} value={item.id}>{item.display_name}</option>)}
          {providerId && !providers.some((item) => item.id === providerId) ? <option value={providerId}>{providerId} (not listed)</option> : null}
        </select></label>
        <label><span>Model (optional)</span><input aria-label="Model" maxLength={200} value={model} disabled={disabled || !loaded} onChange={(event) => setModel(event.target.value)}
          placeholder={chosen ? defaultModelOf(chosen) || "provider default" : "provider default"} /></label>
        <label className="span-2 agent-edit-check"><input type="checkbox" aria-label="Approval required" checked={approval} disabled={disabled} onChange={(event) => setApproval(event.target.checked)} />
          Every action it proposes waits for a person's approval</label>
      </div>
      {!loaded && !loadError ? <LoadingState label="Reading the agent's model..." /> : null}
      <div className="button-row">
        <button className="primary" disabled={disabled || !changed} onClick={() => void save()}><Save size={14} />Save agent</button>
        {!changed ? <span className="panel-description">No unsaved changes.</span> : null}
      </div>
      <ErrorBanner message={error} />
      <p className="inline-success" role="status">{notice}</p>
    </Panel>
  );
}

function RecordVersion({ disabled, onRecord }: { disabled: boolean; onRecord: (note: string) => void }) {
  const [note, setNote] = useState("");
  return (
    <div className="agent-record-version">
      <label><span>Note for a new version (optional)</span><input aria-label="Version note" maxLength={2000} value={note} onChange={(event) => setNote(event.target.value)} placeholder="Shorter answers" /></label>
      <button disabled={disabled} onClick={() => { onRecord(note.trim()); setNote(""); }}><Plus size={14} />Record a version</button>
    </div>
  );
}

function VersionDetail({ version, error, selected, current, released, suites, busy, canRelease, onOpenSuites, onRelease }: {
  version: AgentVersion | null; error: string; selected: number | null; current: number | null; released: number | null;
  suites: EvalSuite[]; busy: string; canRelease: boolean; onOpenSuites?: () => void;
  onRelease: (version: number, suite: EvalSuite, onRefused: (words: string, server: string) => void) => void;
}) {
  const [suiteId, setSuiteId] = useState("");
  const [refusal, setRefusal] = useState<{ words: string; server: string } | null>(null);
  useEffect(() => { if (!suites.some((suite) => suite.id === suiteId)) setSuiteId(suites.find((suite) => suite.criteria?.mode === "model")?.id || suites[0]?.id || ""); }, [suites]);
  useEffect(() => { setRefusal(null); }, [selected, suiteId]);
  if (!version) {
    return (
      <Panel title={selected ? `Version ${selected}` : "Version"}>
        <ErrorBanner message={error} />
        {!error ? <LoadingState label="Loading the version..." /> : null}
      </Panel>
    );
  }
  const snapshot = version.snapshot || {};
  const tools = (snapshot.tools || []).map((tool) => (tool && typeof tool === "object" && !Array.isArray(tool) && typeof tool.name === "string" ? tool.name : show(tool)));
  const releases = version.releases.map((item): TableRow => ({
    release: item.sequence, when: formatTime(item.released_at), by: item.released_by, suite: item.eval_suite_id, eval_run: item.eval_run_id
  }));
  const suite = suites.find((item) => item.id === suiteId);
  return (
    <Panel title={`Version ${version.version}`} ariaLabel="Agent version"
      action={version.version === released ? <StatusBadge value="released" intent="success" /> : version.version === current ? <StatusBadge value="current" intent="neutral" /> : undefined}>
      <KeyValueGrid data={{
        name: snapshot.display_name || "none",
        model: [snapshot.model_provider_id || "the project's agent default", snapshot.model_name || "its default model"].join(" · "),
        object_types: list(snapshot.allowed_object_types),
        actions: list(snapshot.allowed_actions),
        approval_required: snapshot.approval_required === false ? "no" : "yes",
        tools: tools.length ? tools.join(", ") : "the ontology tools only",
        note: version.note || "none",
        recorded: `${formatTime(version.created_at)} by ${version.created_by}`,
        snapshot_hash: version.snapshot_hash
      }} />
      <h3 className="eval-subheading">System prompt</h3>
      <p className="eval-answer">{snapshot.system_prompt || "No system prompt."}</p>
      <h3 className="eval-subheading">Releases</h3>
      <DataTable rows={releases} empty="This version has never been released." />
      <h3 className="eval-subheading">Release this version</h3>
      <p className="panel-description">A version is released on a passing run, made on exactly this version, of a model-mode eval suite that grades this agent.</p>
      <div className="form-grid">
        <label className="span-2"><span>Eval suite</span><select aria-label="Release eval suite" value={suiteId} onChange={(event) => setSuiteId(event.target.value)}>
          {!suites.length ? <option value="">No suite grades this agent</option> : null}
          {suites.map((item) => <option key={item.id} value={item.id}>{item.display_name} ({item.criteria?.mode === "model" ? "model" : "keyword"})</option>)}
        </select></label>
      </div>
      {!suites.length ? (
        <div className="panel-description" role="note">
          <p>No eval suite grades this agent yet. Create a model-mode suite for it on Agent Evals and run it.</p>
          {onOpenSuites ? <button onClick={onOpenSuites}>Open Agent Evals</button> : null}
        </div>
      ) : null}
      {!canRelease ? <p className="panel-description" role="note">Releasing a version needs publish in this project.</p> : null}
      <div className="button-row">
        <button className="primary" disabled={!!busy || !suite || !canRelease} onClick={() => { setRefusal(null); if (suite) onRelease(version.version, suite, (words, server) => setRefusal({ words, server })); }}>
          <Rocket size={14} />Release version {version.version}
        </button>
      </div>
      {refusal ? (
        <div className="agent-release-refusal" role="alert">
          <strong>Not released.</strong> {refusal.words}
          {refusal.server ? <small>The server said: {refusal.server}</small> : null}
        </div>
      ) : null}
    </Panel>
  );
}

function DiffView({ diff }: { diff: VersionDiff }) {
  if (diff.same) {
    return <p className="panel-description" role="note">Versions {diff.a.version} and {diff.b.version} are the same in everything that decides behaviour.</p>;
  }
  return (
    <div className="version-diff" aria-label={`Changes from version ${diff.a.version} to version ${diff.b.version}`} role="group">
      <p className="panel-description">{diff.changes.length} field{diff.changes.length === 1 ? "" : "s"} changed from version {diff.a.version} ({diff.a.note || "no note"}) to version {diff.b.version} ({diff.b.note || "no note"}).</p>
      {diff.changes.map((change) => (
        <article key={change.field} className="version-change">
          <h4>{change.field.replace(/_/g, " ")}</h4>
          {changeRows(change).map(([label, value]) => <p key={label}><strong>{label}:</strong> {value}</p>)}
          <dl>
            <div><dt>Before</dt><dd><pre className="trace-json" role="region" tabIndex={0} aria-label={`${change.field} before`}>{show(change.old)}</pre></dd></div>
            <div><dt>After</dt><dd><pre className="trace-json" role="region" tabIndex={0} aria-label={`${change.field} after`}>{show(change.new)}</pre></dd></div>
          </dl>
        </article>
      ))}
    </div>
  );
}

function FeedbackPanel({ feedback, error, versions, filter, limit, onFilter, onMore }: {
  feedback: AgentFeedback | null; error: string; versions: number[]; filter: string; limit: number;
  onFilter: (value: string) => void; onMore: () => void;
}) {
  const rows = (feedback?.feedback || []).map((item): TableRow => ({
    when: formatTime(item.updated_at), version: item.agent_version ?? "unknown", rating: item.rating === 1 ? "up" : "down",
    comment: item.comment || "", by: item.created_by, run: item.run_id
  }));
  return (
    <Panel title="Feedback" ariaLabel="Agent feedback">
      <ErrorBanner message={error} />
      <div className="form-grid">
        <label className="span-2"><span>Version</span><select aria-label="Feedback version" value={filter} onChange={(event) => onFilter(event.target.value)}>
          <option value="">Every version</option>
          {versions.map((item) => <option key={item} value={item}>Version {item}</option>)}
        </select></label>
      </div>
      {feedback ? (
        <p className="agent-feedback-totals" role="note">
          {filter ? `Version ${filter}` : "Every version"}: <StatusBadge value={`${feedback.up} up`} intent="success" /> <StatusBadge value={`${feedback.down} down`} intent={feedback.down ? "danger" : "neutral"} />
        </p>
      ) : null}
      <DataTable rows={rows} empty={filter ? `No feedback on version ${filter} yet.` : "No feedback on this agent's runs yet. Rate an answer in AIP Assist or in a run's trace."} />
      {feedback && feedback.feedback.length >= limit ? (
        <p className="table-truncated" role="note">
          Showing the {feedback.feedback.length.toLocaleString()} newest ratings; the counts above include older ones.
          {limit < LIST_MAX ? <button onClick={onMore}>Load {MORE} more</button> : null}
        </p>
      ) : null}
    </Panel>
  );
}
