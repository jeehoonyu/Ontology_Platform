import { useCallback, useEffect, useMemo, useState } from "react";
import { Bot, Pencil, Play, Plus, Power, RefreshCw, Star } from "lucide-react";
import { DataTable, EmptyState, ErrorBanner, KeyValueGrid, LoadingState, Panel, StatusBadge } from "../components/data/DataDisplay";
import { serverMessage } from "../lib/serverMessage";
import type { JsonObject, TableRow } from "../types";
import {
  answersAsModel,
  callsOut,
  createModelAgent,
  createProvider,
  defaultModelOf,
  getGatewayCatalog,
  listProjectActionTypes,
  listProjectAgents,
  listProjectObjectTypes,
  listProjectsForModels,
  listProviderRuns,
  listProviders,
  sendTestRequest,
  setAgentDefault,
  updateProvider,
  type GatewayCatalog,
  type GatewayProvider,
  type GatewayRun,
  type OntologyChoice,
  type ProjectAgent,
  type TenancyProjectRow
} from "../api/modelProvidersApi";

/**
 * Language models (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's model gateway providers, created,
 * edited, disabled and tested here instead of by hand (docs/ADDING_A_PROJECT.md, "Connect a language
 * model"), the one the project's agents ask by default, and a model agent that answers through one.
 */

/**
 * What the form asks for each provider type. The types themselves come from the server's catalog, so a
 * type the gateway adds later appears in the picker on its own; this says how to ask for it. `http`
 * types call a URL with the token held in an environment variable, and the server requires both. A
 * type not listed here gets the URL and the variable as optional fields, and anything else it needs
 * goes under "Additional configuration", which is merged into the provider's configuration.
 */
const TYPE_FORMS: Record<string, { http: boolean; required: boolean; hint: string }> = {
  deterministic: { http: false, required: false, hint: "Answers locally from a hash of the request; it calls nothing and costs nothing. Useful for trying the screens." },
  openai_compatible: { http: true, required: true, hint: "Any service that speaks the OpenAI chat-completions API, hosted or on your own machine (Ollama, llama.cpp)." },
  local_http: { http: true, required: true, hint: "A model server on your own machine or network that speaks the OpenAI API. A private address also needs MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS=true on the server." },
  scripted: { http: false, required: false, hint: "Answers written in advance, for tests. Put the script under Additional configuration." },
  replay: { http: false, required: false, hint: "Answers from recorded exchanges, matched by request. Name the recording under Additional configuration." }
};
const typeForm = (type: string) => TYPE_FORMS[type] || { http: true, required: false, hint: "A provider type this screen has no form for yet: fill in what it needs under Additional configuration." };

// The configuration keys the form has fields for; every other key is shown and edited as JSON.
const FORM_KEYS = ["external_calls_enabled", "default_model", "embedding_model", "agent_default"];
const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const TEST_PROMPT = "Reply with the single word: ready.";
const RUNS_FIRST = 10;
const RUNS_MORE = 50;
const RUNS_MAX = 1000;

function splitList(value: string): string[] {
  return value.split(",").map((item) => item.trim()).filter(Boolean);
}

function formatTime(epoch?: number | null): string {
  return epoch ? new Date(epoch * 1000).toLocaleString() : "not recorded";
}

function statusIntent(status: string) {
  if (status === "ACTIVE" || status === "SUCCEEDED") return "success" as const;
  if (status === "DISABLED" || status === "DENIED") return "warning" as const;
  if (status === "FAILED") return "danger" as const;
  return "neutral" as const;
}

interface ProviderDraft {
  id: string;
  display_name: string;
  provider_type: string;
  base_url: string;
  secret_ref: string;
  allowed_models: string;
  default_model: string;
  embedding_model: string;
  external_calls_enabled: boolean;
  allow_sensitive_context: boolean;
  extra: string;
}

const blankDraft = (type: string): ProviderDraft => ({
  id: "", display_name: "", provider_type: type, base_url: "", secret_ref: "", allowed_models: "", default_model: "",
  embedding_model: "", external_calls_enabled: false, allow_sensitive_context: false, extra: "{}"
});

function draftOf(provider: GatewayProvider): ProviderDraft {
  const configuration = provider.configuration || {};
  const extra = Object.fromEntries(Object.entries(configuration).filter(([key]) => !FORM_KEYS.includes(key)));
  return {
    id: provider.id, display_name: provider.display_name, provider_type: provider.provider_type,
    base_url: provider.base_url || "", secret_ref: provider.secret_ref || "", allowed_models: (provider.allowed_models || []).join(", "),
    default_model: typeof configuration.default_model === "string" ? configuration.default_model : "",
    embedding_model: typeof configuration.embedding_model === "string" ? configuration.embedding_model : "",
    external_calls_enabled: configuration.external_calls_enabled === true,
    allow_sensitive_context: provider.policy?.allow_sensitive_context === true,
    extra: JSON.stringify(extra, null, 2)
  };
}

/** The draft as the server takes it, or the sentence that says why it cannot be sent. */
function readDraft(draft: ProviderDraft, policy: JsonObject): { error: string } | { configuration: JsonObject; policy: JsonObject } {
  if (!draft.display_name.trim()) return { error: "Give the provider a name." };
  const form = typeForm(draft.provider_type);
  if (form.required && !draft.base_url.trim()) return { error: "This type calls a URL: enter its base URL." };
  if (form.required && !draft.secret_ref.trim()) return { error: "This type sends a token: enter the name of the environment variable that holds it." };
  if (draft.secret_ref.trim() && !ENV_NAME.test(draft.secret_ref.trim())) {
    return { error: "Enter the name of an environment variable on the server, such as OLLAMA_KEY, not its value." };
  }
  let extra: unknown;
  try {
    extra = JSON.parse(draft.extra.trim() || "{}");
  } catch {
    return { error: "Additional configuration is not valid JSON." };
  }
  if (!extra || typeof extra !== "object" || Array.isArray(extra)) return { error: "Additional configuration must be a JSON object." };
  const configuration: JsonObject = { ...(extra as JsonObject), external_calls_enabled: draft.external_calls_enabled };
  if (draft.default_model.trim()) configuration.default_model = draft.default_model.trim();
  if (draft.embedding_model.trim()) configuration.embedding_model = draft.embedding_model.trim();
  const nextPolicy: JsonObject = { ...policy };
  if (draft.allow_sensitive_context) nextPolicy.allow_sensitive_context = true;
  else delete nextPolicy.allow_sensitive_context;
  return { configuration, policy: nextPolicy };
}

export function ModelProvidersPanel() {
  const [projects, setProjects] = useState<TenancyProjectRow[]>([]);
  const [projectId, setProjectId] = useState("");
  const [catalog, setCatalog] = useState<GatewayCatalog | null>(null);
  const [providers, setProviders] = useState<GatewayProvider[]>([]);
  const [agents, setAgents] = useState<ProjectAgent[]>([]);
  const [objectTypes, setObjectTypes] = useState<OntologyChoice[]>([]);
  const [actionTypes, setActionTypes] = useState<OntologyChoice[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [editing, setEditing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [runs, setRuns] = useState<GatewayRun[]>([]);
  const [runLimit, setRunLimit] = useState(RUNS_FIRST);
  const [runsError, setRunsError] = useState("");
  const [testResult, setTestResult] = useState<{ providerId: string; status: string; text: string } | null>(null);

  const selected = providers.find((item) => item.id === selectedId) || null;
  const agentDefault = providers.find((item) => item.status === "ACTIVE" && item.configuration?.agent_default === true) || null;

  const loadProject = useCallback(async (nextProject: string, preferred = "") => {
    if (!nextProject) { setProviders([]); setAgents([]); setObjectTypes([]); setActionTypes([]); setSelectedId(""); return; }
    const [nextProviders, nextAgents, nextTypes, nextActions] = await Promise.all([
      listProviders(nextProject), listProjectAgents(nextProject), listProjectObjectTypes(nextProject), listProjectActionTypes(nextProject)
    ]);
    setProviders(nextProviders); setAgents(nextAgents); setObjectTypes(nextTypes); setActionTypes(nextActions);
    setSelectedId((current) => [preferred, current].find((id) => id && nextProviders.some((item) => item.id === id)) || nextProviders[0]?.id || "");
  }, []);

  const refresh = useCallback(async (nextProject?: string, preferred?: string) => {
    setLoading(true); setError("");
    try {
      const [nextProjects, nextCatalog] = await Promise.all([listProjectsForModels(), getGatewayCatalog()]);
      setProjects(nextProjects); setCatalog(nextCatalog);
      const chosen = [nextProject, projectId].find((id) => id && nextProjects.some((item) => item.id === id)) || nextProjects[0]?.id || "";
      setProjectId(chosen);
      await loadProject(chosen, preferred);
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
    listProviderRuns(selectedId, runLimit)
      .then((rows) => { if (!cancelled) setRuns(rows); })
      .catch((cause) => { if (!cancelled) setRunsError(serverMessage(cause)); });
    return () => { cancelled = true; };
  }, [selectedId, runLimit, testResult]);

  const act = async (label: string, operation: () => Promise<string | void>) => {
    setBusy(label); setError(""); setNotice("");
    try { setNotice((await operation()) || label); } catch (cause) { setError(serverMessage(cause)); }
    finally { setBusy(""); }
  };

  const changeProject = (next: string) => {
    setProjectId(next); setEditing(false); setTestResult(null); setRunLimit(RUNS_FIRST);
    setLoading(true); setError(""); setNotice("");
    loadProject(next).catch((cause) => setError(serverMessage(cause))).finally(() => setLoading(false));
  };

  const selectProvider = (id: string) => { setSelectedId(id); setEditing(false); setRunLimit(RUNS_FIRST); };

  const types = catalog?.provider_types?.length ? catalog.provider_types : Object.keys(TYPE_FORMS);
  const project = projects.find((item) => item.id === projectId);

  return (
    <>
      <div className="modelops-topbar">
        <label><span>Project</span><select aria-label="Model providers project" value={projectId} onChange={(event) => changeProject(event.target.value)}>
          {!projects.length ? <option value="">No projects</option> : null}
          {projects.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
        </select></label>
        <button aria-label="Refresh language models" title="Refresh" disabled={!!busy} onClick={() => void refresh(projectId, selectedId)}><RefreshCw size={15} /></button>
      </div>
      <ErrorBanner message={error} />
      <div className="inline-success" role="status">{notice}</div>
      {loading ? <LoadingState label="Loading language model providers..." /> : null}
      {project && project.permissions && !project.permissions.includes("administer") && !project.permissions.includes("*") ? (
        <p className="panel-description" role="note">You can see this project's providers. Adding, changing or choosing the default needs administer in {project.display_name || project.id}.</p>
      ) : null}
      <div className="modelops-layout">
        <Panel title="Language model providers" action={<button disabled={!projectId} onClick={() => { setEditing(false); setSelectedId(""); }}><Plus size={15} />New provider</button>}>
          <div className="modelops-resource-list">
            {providers.map((item) => (
              <button key={item.id} className={item.id === selectedId ? "selected" : ""} aria-current={item.id === selectedId ? "true" : undefined} onClick={() => selectProvider(item.id)}>
                <span>
                  <strong>{item.display_name}{item.configuration?.agent_default === true ? " · agent default" : ""}</strong>
                  <small>{item.provider_type} · {defaultModelOf(item) || "no model named"}{item.secret_ref ? ` · ${item.secret_ref}` : ""}</small>
                </span>
                <StatusBadge value={item.status} intent={statusIntent(item.status)} />
              </button>
            ))}
          </div>
          {!providers.length && !loading ? <EmptyState title="No providers in this project" description="Add one to connect a language model. Nothing is called until its external calls are turned on." /> : null}
        </Panel>
        {selected && !editing ? (
          <ProviderDetail provider={selected} busy={busy} onEdit={() => setEditing(true)}
            onDefault={(enabled) => void act(enabled ? "Agent default set" : "Agent default cleared", async () => {
              const result = await setAgentDefault(selected.id, enabled);
              await loadProject(projectId, selected.id);
              if (!enabled) return `${selected.display_name} is no longer the agent default`;
              const moved = result.cleared.length ? ` (it was ${result.cleared.map((id) => providers.find((item) => item.id === id)?.display_name || id).join(", ")})` : "";
              return `${selected.display_name} is now the agent default${moved}.` + (result.calls_out ? "" : " Agents keep their keyword selection until it calls out.");
            })}
            onStatus={(status) => void act(status === "ACTIVE" ? "Provider enabled" : "Provider disabled", async () => {
              await updateProvider(selected.id, { status });
              await loadProject(projectId, selected.id);
              return `${selected.display_name} ${status === "ACTIVE" ? "enabled" : "disabled"}`;
            })} />
        ) : (
          <ProviderForm key={editing && selected ? selected.id : `new-${projectId}`} provider={editing ? selected : null} types={types}
            defaultType={catalog?.default_provider_type || "deterministic"} busy={busy} disabled={!projectId}
            onCancel={editing ? () => setEditing(false) : undefined}
            onError={setError}
            onSubmit={(draft, configuration, policy) => void act(editing ? "Provider saved" : "Provider created", async () => {
              const models = splitList(draft.allowed_models);
              if (editing && selected) {
                await updateProvider(selected.id, { display_name: draft.display_name.trim(), base_url: draft.base_url.trim() || null,
                  secret_ref: draft.secret_ref.trim() || null, allowed_models: models, policy, configuration });
                setEditing(false);
                await loadProject(projectId, selected.id);
                return `${draft.display_name.trim()} saved`;
              }
              const created = await createProvider({ id: draft.id.trim() || undefined, project_id: projectId, display_name: draft.display_name.trim(),
                provider_type: draft.provider_type, base_url: draft.base_url.trim() || null, secret_ref: draft.secret_ref.trim() || null,
                allowed_models: models, policy, configuration });
              await loadProject(projectId, created.id);
              return `${created.display_name} created`;
            })} />
        )}
      </div>
      {selected ? (
        <div className="modelops-layout">
          <TestPanel provider={selected} busy={busy} result={testResult?.providerId === selected.id ? testResult : null}
            onRun={(model, prompt) => void act("Test request sent", async () => {
              try {
                const run = await sendTestRequest(selected, model, prompt);
                const content = typeof run.output?.content === "string" ? run.output.content : "";
                setTestResult({ providerId: selected.id, status: run.status, text: content || "The provider answered with no text." });
                return `Test request ${run.status.toLowerCase()}`;
              } catch (cause) {
                const text = serverMessage(cause);
                setTestResult({ providerId: selected.id, status: "FAILED", text });
                throw cause;
              }
            })} />
          <Panel title="Recent gateway runs">
            <ErrorBanner message={runsError} />
            <DataTable rows={runs.map((run): TableRow => ({
              when: formatTime(run.created_at), model: run.model_name, status: run.status,
              kind: typeof run.input_summary?.kind === "string" ? run.input_summary.kind : "inference",
              by: run.created_by, error: run.error || ""
            }))} empty="No gateway runs for this provider yet. Send a test request to make one." />
            {runs.length >= runLimit ? (
              <p className="table-truncated" role="note">
                Showing the {runs.length.toLocaleString()} most recent runs; older runs are not loaded.
                {runLimit < RUNS_MAX ? <button onClick={() => setRunLimit((limit) => Math.min(RUNS_MAX, limit + RUNS_MORE))}>Load {RUNS_MORE} more</button> : null}
              </p>
            ) : null}
          </Panel>
        </div>
      ) : null}
      <AgentsPanel projectId={projectId} agents={agents} providers={providers} agentDefault={agentDefault}
        objectTypes={objectTypes} actionTypes={actionTypes} busy={busy} onError={setError}
        onCreate={(input) => void act("Model agent created", async () => {
          const { agent, tools } = await createModelAgent({ ...input, project_id: projectId });
          await loadProject(projectId, selectedId);
          const provider = providers.find((item) => item.id === tools.model_provider_id) || agentDefault;
          return `${agent.display_name} created; it answers through ${provider ? provider.display_name : "its keyword selection until the project has an agent default"}`;
        })} />
    </>
  );
}

function ProviderDetail({ provider, busy, onEdit, onDefault, onStatus }: {
  provider: GatewayProvider; busy: string; onEdit: () => void; onDefault: (enabled: boolean) => void; onStatus: (status: "ACTIVE" | "DISABLED") => void;
}) {
  const isDefault = provider.configuration?.agent_default === true;
  const active = provider.status === "ACTIVE";
  const secret = provider.secret_ref
    ? `${provider.secret_ref} (${provider.secret_configured ? "set on the server" : "not set on the server"})`
    : "none";
  return (
    <Panel title={provider.display_name} action={<StatusBadge value={provider.status} intent={statusIntent(provider.status)} />}>
      <KeyValueGrid data={{
        id: provider.id,
        type: provider.provider_type,
        base_url: provider.base_url || "none",
        secret_variable: secret,
        models: (provider.allowed_models || []).join(", ") || "any",
        default_model: defaultModelOf(provider) || "none",
        external_calls: provider.configuration?.external_calls_enabled === true ? "on" : "off",
        sensitive_values_to_model: provider.policy?.allow_sensitive_context === true ? "sent" : "masked",
        agent_default: isDefault ? "yes" : "no",
        updated: formatTime(provider.updated_at)
      }} />
      {isDefault && !answersAsModel(provider) ? <p className="panel-description" role="note">Agents in this project that name no provider ask this one, but it does not call out, so they keep their keyword selection.</p> : null}
      <div className="button-row">
        <button disabled={!!busy} onClick={onEdit}><Pencil size={14} />Edit</button>
        <button disabled={!!busy || (!isDefault && !active)} onClick={() => onDefault(!isDefault)}><Star size={14} />{isDefault ? "Clear agent default" : "Make agent default"}</button>
        <button disabled={!!busy} onClick={() => onStatus(active ? "DISABLED" : "ACTIVE")}><Power size={14} />{active ? "Disable" : "Enable"}</button>
      </div>
    </Panel>
  );
}

function ProviderForm({ provider, types, defaultType, busy, disabled, onCancel, onError, onSubmit }: {
  provider: GatewayProvider | null; types: string[]; defaultType: string; busy: string; disabled: boolean;
  onCancel?: () => void; onError: (message: string) => void;
  onSubmit: (draft: ProviderDraft, configuration: JsonObject, policy: JsonObject) => void;
}) {
  const [draft, setDraft] = useState<ProviderDraft>(() => provider ? draftOf(provider) : blankDraft(types.includes(defaultType) ? defaultType : types[0] || "deterministic"));
  const form = typeForm(draft.provider_type);
  const set = (patch: Partial<ProviderDraft>) => setDraft((current) => ({ ...current, ...patch }));
  const submit = () => {
    const read = readDraft(draft, provider?.policy || {});
    if ("error" in read) { onError(read.error); return; }
    onSubmit(draft, read.configuration, read.policy);
  };
  return (
    <Panel title={provider ? `Edit ${provider.display_name}` : "Add a provider"}>
      <p className="panel-description">{form.hint}</p>
      <div className="form-grid">
        <label><span>Name</span><input aria-label="Provider name" value={draft.display_name} onChange={(event) => set({ display_name: event.target.value })} placeholder="Local Llama" /></label>
        {provider ? (
          <label><span>Type</span><input aria-label="Provider type" value={draft.provider_type} readOnly /></label>
        ) : (
          <label><span>Type</span><select aria-label="Provider type" value={draft.provider_type} onChange={(event) => set({ provider_type: event.target.value })}>
            {types.map((type) => <option key={type} value={type}>{type}</option>)}
          </select></label>
        )}
        {!provider ? <label className="span-2"><span>Id (optional)</span><input aria-label="Provider id" value={draft.id} onChange={(event) => set({ id: event.target.value })} placeholder="local-llama" /></label> : null}
        {form.http ? (
          <>
            <label className="span-2"><span>Base URL{form.required ? "" : " (optional)"}</span><input aria-label="Base URL" value={draft.base_url} onChange={(event) => set({ base_url: event.target.value })} placeholder="http://localhost:11434/v1" /></label>
            <label className="span-2"><span>Secret environment variable{form.required ? "" : " (optional)"}</span><input aria-label="Secret environment variable" aria-describedby="provider-secret-hint" value={draft.secret_ref} autoComplete="off" spellCheck={false} onChange={(event) => set({ secret_ref: event.target.value })} placeholder="OLLAMA_KEY" /></label>
            <p id="provider-secret-hint" className="panel-description span-2">The name of a variable set in the server's environment. The provider stores the name only; the value is never stored, shown or sent here.</p>
          </>
        ) : null}
        <label><span>Allowed models</span><input aria-label="Allowed models" value={draft.allowed_models} onChange={(event) => set({ allowed_models: event.target.value })} placeholder="llama3.1, qwen2.5" /></label>
        <label><span>Default model</span><input aria-label="Default model" value={draft.default_model} onChange={(event) => set({ default_model: event.target.value })} placeholder="llama3.1" /></label>
        <label><span>External calls</span><select aria-label="External calls" value={draft.external_calls_enabled ? "on" : "off"} onChange={(event) => set({ external_calls_enabled: event.target.value === "on" })}>
          <option value="off">Off: never called</option>
          <option value="on">On: the gateway calls it</option>
        </select></label>
        <label><span>Sensitive values</span><select aria-label="Sensitive values" value={draft.allow_sensitive_context ? "sent" : "masked"} onChange={(event) => set({ allow_sensitive_context: event.target.value === "sent" })}>
          <option value="masked">Masked before they reach the model</option>
          <option value="sent">Sent to the model for cleared callers</option>
        </select></label>
        <label className="span-2"><span>Embedding model (optional)</span><input aria-label="Embedding model" value={draft.embedding_model} onChange={(event) => set({ embedding_model: event.target.value })} placeholder="nomic-embed-text" /></label>
        <label className="span-2"><span>Additional configuration (JSON)</span><textarea aria-label="Additional configuration" rows={4} value={draft.extra} spellCheck={false} onChange={(event) => set({ extra: event.target.value })} /></label>
      </div>
      <div className="button-row">
        <button className="primary" disabled={disabled || !!busy || !draft.display_name.trim()} onClick={submit}>{provider ? <><Pencil size={14} />Save changes</> : <><Plus size={14} />Create provider</>}</button>
        {onCancel ? <button disabled={!!busy} onClick={onCancel}>Cancel</button> : null}
      </div>
    </Panel>
  );
}

function TestPanel({ provider, busy, result, onRun }: {
  provider: GatewayProvider; busy: string; result: { status: string; text: string } | null; onRun: (model: string, prompt: string) => void;
}) {
  const [model, setModel] = useState(defaultModelOf(provider));
  const [prompt, setPrompt] = useState(TEST_PROMPT);
  useEffect(() => { setModel(defaultModelOf(provider)); }, [provider.id]);
  const models = provider.allowed_models || [];
  const external = provider.provider_type !== "deterministic";
  return (
    <Panel title="Test request" action={<Play size={16} />}>
      <p className="panel-description">
        {external && !callsOut(provider) && !answersAsModel(provider)
          ? "Its external calls are off, so the gateway records the request and calls nothing."
          : "One short request through the gateway, recorded as one of this provider's runs."}
      </p>
      <div className="form-grid">
        <label className="span-2"><span>Model</span>
          {models.length ? (
            <select aria-label="Test model" value={model} onChange={(event) => setModel(event.target.value)}>
              {models.map((item) => <option key={item} value={item}>{item}</option>)}
            </select>
          ) : <input aria-label="Test model" value={model} onChange={(event) => setModel(event.target.value)} placeholder="model name" />}
        </label>
        <label className="span-2"><span>Prompt</span><textarea aria-label="Test prompt" rows={2} value={prompt} onChange={(event) => setPrompt(event.target.value)} /></label>
      </div>
      <button className="primary" disabled={!!busy || !model.trim() || !prompt.trim()} onClick={() => onRun(model.trim(), prompt.trim())}><Play size={14} />Send test request</button>
      {result ? (
        <div role="region" aria-label="Test result">
          <StatusBadge value={result.status} intent={statusIntent(result.status)} />
          <p>{result.text}</p>
        </div>
      ) : null}
    </Panel>
  );
}

function AgentsPanel({ projectId, agents, providers, agentDefault, objectTypes, actionTypes, busy, onError, onCreate }: {
  projectId: string; agents: ProjectAgent[]; providers: GatewayProvider[]; agentDefault: GatewayProvider | null;
  objectTypes: OntologyChoice[]; actionTypes: OntologyChoice[]; busy: string; onError: (message: string) => void;
  onCreate: (input: { id: string; display_name: string; system_prompt: string; allowed_object_types: string[]; allowed_actions: string[]; model_provider_id: string; model_name: string }) => void;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [providerId, setProviderId] = useState("");
  const [model, setModel] = useState("");
  const [prompt, setPrompt] = useState("");
  const [types, setTypes] = useState<string[]>([]);
  const [actions, setActions] = useState<string[]>([]);
  const chosen = providers.find((item) => item.id === providerId) || (providerId ? null : agentDefault);
  const rows = useMemo(() => agents.map((agent): TableRow => ({
    agent: agent.display_name, id: agent.id,
    reads: (agent.allowed_object_types || []).join(", ") || "every type in the project",
    may_propose: (agent.allowed_actions || []).join(", ") || "nothing"
  })), [agents]);
  const picked = (event: React.ChangeEvent<HTMLSelectElement>) => Array.from(event.target.selectedOptions, (option) => option.value);
  const submit = () => {
    const agentId = (id.trim() || name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, ""));
    if (!agentId) { onError("Give the agent a name or an id made of letters and digits."); return; }
    onCreate({ id: agentId, display_name: name.trim(), system_prompt: prompt.trim(), allowed_object_types: types,
               allowed_actions: actions, model_provider_id: providerId, model_name: model.trim() });
    setName(""); setId(""); setModel(""); setPrompt(""); setTypes([]); setActions([]);
  };
  return (
    <div className="modelops-layout">
      <Panel title="Model agents" action={<Bot size={16} />}>
        <DataTable rows={rows} empty="No agents in this project yet." />
      </Panel>
      <Panel title="Create a model agent">
        <p className="panel-description">The agent answers through the provider below with the ontology tools, reading only the object types it names and proposing only the actions it names; every proposal waits for a person's approval.</p>
        <div className="form-grid">
          <label><span>Name</span><input aria-label="Agent name" value={name} onChange={(event) => setName(event.target.value)} placeholder="Depot analyst" /></label>
          <label><span>Id (optional)</span><input aria-label="Agent id" value={id} onChange={(event) => setId(event.target.value)} placeholder="depot_analyst" /></label>
          <label><span>Provider</span><select aria-label="Agent provider" value={providerId} onChange={(event) => setProviderId(event.target.value)}>
            <option value="">{agentDefault ? `The project's agent default (${agentDefault.display_name})` : "The project's agent default (none set)"}</option>
            {providers.map((item) => <option key={item.id} value={item.id}>{item.display_name}</option>)}
          </select></label>
          <label><span>Model (optional)</span><input aria-label="Agent model" value={model} onChange={(event) => setModel(event.target.value)} placeholder={chosen ? defaultModelOf(chosen) || "provider default" : "provider default"} /></label>
          <label className="span-2"><span>System prompt</span><textarea aria-label="Agent system prompt" rows={3} value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder="You help the depot team find late shipments." /></label>
          <label><span>Object types it reads</span><select aria-label="Agent object types" multiple size={4} value={types} onChange={(event) => setTypes(picked(event))}>
            {objectTypes.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
          </select></label>
          <label><span>Actions it may propose</span><select aria-label="Agent actions" multiple size={4} value={actions} onChange={(event) => setActions(picked(event))}>
            {actionTypes.map((item) => <option key={item.id} value={item.id}>{item.display_name || item.id}</option>)}
          </select></label>
        </div>
        {!chosen ? <p className="panel-description" role="note">With no provider named and no agent default, the agent answers with keyword selection, not a model.</p> : null}
        {chosen && !answersAsModel(chosen) ? <p className="panel-description" role="note">{chosen.display_name} does not call out, so the agent keeps keyword selection until its external calls are on.</p> : null}
        <button className="primary" disabled={!projectId || !!busy || !name.trim()} onClick={submit}><Bot size={14} />Create agent</button>
      </Panel>
    </div>
  );
}
