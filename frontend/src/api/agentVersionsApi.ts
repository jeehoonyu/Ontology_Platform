import { api, postJson } from "../api";
import type { JsonObject, JsonValue } from "../types";

/**
 * The Agents tab of ModelOps (G5 of PLAN_EVALS_ROUND_2026-12-28): an agent's versions and their
 * releases (G1), feedback on its runs, its recent runs, and one run's trace with "save as eval case"
 * (G2), over the routes docs/ADDING_A_PROJECT.md describes in "Versions and release" and "Trace a run
 * and keep it as a test". Only ModelOps imports this, so it rides ModelOps' own chunk; Assist has its
 * own two feedback calls in assistApi.ts.
 */

/** The fields a version's snapshot holds, as `agent_versions.SNAPSHOT_FIELDS`. */
export interface VersionSnapshot {
  display_name?: string;
  system_prompt?: string | null;
  allowed_object_types?: string[];
  allowed_actions?: string[];
  approval_required?: boolean;
  tools?: JsonValue[];
  retrieval?: JsonObject;
  model_provider_id?: string | null;
  model_name?: string | null;
}

export interface VersionRelease {
  sequence: number;
  released_at: number;
  released_by: string;
  eval_suite_id: string;
  eval_run_id: string;
}

export interface AgentVersion {
  id: string;
  agent_id: string;
  project_id: string;
  version: number;
  snapshot_hash: string;
  note?: string | null;
  created_by: string;
  created_at: number;
  current?: boolean;
  released: boolean;
  released_at?: number | null;
  released_by?: string | null;
  release_eval_run_id?: string | null;
  release_sequence?: number | null;
  releases: VersionRelease[];
  snapshot?: VersionSnapshot;
}

export interface VersionList {
  agent_id: string;
  project_id: string;
  current_version: number;
  released_version: number | null;
  versions: AgentVersion[];
}

export interface VersionChange {
  field: string;
  old: JsonValue;
  new: JsonValue;
  added?: string[];
  removed?: string[];
  changed?: string[];
  reordered?: boolean;
}

export interface VersionDiff {
  agent_id: string;
  same: boolean;
  a: { version: number; snapshot_hash: string; created_at: number; created_by: string; note?: string | null };
  b: { version: number; snapshot_hash: string; created_at: number; created_by: string; note?: string | null };
  changes: VersionChange[];
}

export interface Feedback {
  id: string;
  agent_id: string;
  project_id: string;
  run_id: string;
  agent_version: number | null;
  rating: 1 | -1;
  comment: string | null;
  created_by: string;
  created_at: number;
  updated_at: number;
  replaced?: boolean;
}

export interface RunFeedback { run_id: string; agent_id: string; mine: Feedback | null; up: number; down: number }
export interface AgentFeedback { agent_id: string; version: number | null; up: number; down: number; feedback: Feedback[] }

export interface RunSummary {
  run_id: string;
  prompt_preview: string;
  created_at: number;
  mode: "model" | "keyword";
  model_name?: string | null;
  rounds?: number | null;
  tool_call_count: number;
  proposal_count: number;
  error: boolean;
  decision?: string | null;
  sensitive_context: string;
  answer_hidden: boolean;
  gateway_run_id?: string | null;
  /** The agent version the run used; null for runs made before versions were recorded. */
  agent_version?: number | null;
}

export interface ToolResult {
  object_type_id?: string;
  count?: number;
  returned?: number;
  row_count?: number;
  group_count?: number;
  status?: number | string;
  error?: string;
  ids?: string[];
  ids_truncated?: number;
  citations?: string[];
  [key: string]: JsonValue | undefined;
}

export type TraceStep = { seq: number; kind: string; round?: number | null } & JsonObject;

export interface TraceTotals {
  rounds: number;
  tool_calls: number;
  skipped_tool_calls: number;
  errors: number;
  proposals: number;
  tokens: { input: number | null; output: number | null; total: number | null } | null;
  model_time_ms: number | null;
  tool_time_ms: number | null;
  wall_time_ms: number | null;
  wall_time_seconds: number | null;
  stopped: string | null;
}

export interface RunTrace {
  run_id: string;
  project_id: string;
  agent_id: string;
  mode: "model" | "keyword";
  created_at: number;
  request: JsonObject;
  steps: TraceStep[];
  proposals: JsonObject[];
  answer: string;
  errors: Array<{ kind: string; message?: string; reason?: string; tool?: string }>;
  totals: TraceTotals;
  gateway_run_id: string | null;
  gateway_run: { id: string; status: string; provider_id: string; model_name: string; stopped?: string | null;
                 created_at: number; completed_at?: number | null; error?: string | null } | null;
  hidden: boolean;
  policy_decision?: string | null;
}

export interface CaseExpect { tools: boolean; proposed_action: boolean; tool_args: boolean; answer_contains: string[] }
export interface SavedCase { suite_id: string; project_id: string; case_count: number; case: JsonObject }

/** The 409 a release refusal answers: why, in the server's words, and what it found. */
export interface ReleaseRefusal {
  reason: string;
  message?: string;
  suite_id?: string;
  target_agent_id?: string;
  mode?: string;
  version?: number;
  runs_on_version?: number;
  latest_run?: { id: string; status: string; agent_version: number | null; created_at: number } | null;
}

/** The server keeps these lists between 1 and 200. */
export const LIST_MAX = 200;

const agentPath = (agentId: string) => `/aip/agents/${encodeURIComponent(agentId)}`;
const runPath = (runId: string) => `/aip/agents/runs/${encodeURIComponent(runId)}`;

export const listVersions = (agentId: string, limit: number) =>
  api<VersionList>(`${agentPath(agentId)}/versions?limit=${limit}`);

export const getVersion = (agentId: string, version: number) =>
  api<AgentVersion>(`${agentPath(agentId)}/versions/${version}`);

/** Records the agent's current configuration with a note; `created: false` when it is the latest version's already. */
export const recordVersion = (agentId: string, note: string) =>
  postJson<AgentVersion & { created: boolean }>(`${agentPath(agentId)}/versions`, { note: note || null });

export const diffVersions = (agentId: string, a: number, b: number) =>
  api<VersionDiff>(`${agentPath(agentId)}/versions/${a}/diff/${b}`);

export const releaseVersion = (agentId: string, version: number, evalSuiteId: string) =>
  postJson<AgentVersion & { release: VersionRelease }>(`${agentPath(agentId)}/versions/${version}/release`, { eval_suite_id: evalSuiteId });

export const listAgentFeedback = (agentId: string, limit: number, version: number | null) =>
  api<AgentFeedback>(`${agentPath(agentId)}/feedback?limit=${limit}${version ? `&version=${version}` : ""}`);

export const getRunFeedback = (runId: string) => api<RunFeedback>(`${runPath(runId)}/feedback`);

/** One rating per person per run: posting again replaces the rating and the comment. */
export const rateRun = (runId: string, rating: 1 | -1, comment: string | null) =>
  postJson<Feedback>(`${runPath(runId)}/feedback`, { rating, comment });

/** Takes back this person's own rating (and comment) of the run; 404 when they have none. */
export const unrateRun = (runId: string) =>
  api<RunFeedback & { removed: boolean }>(`${runPath(runId)}/feedback`, { method: "DELETE" });

/** The agent's own fields that `PATCH /aip/agents/{id}` takes; any left out keep their value. */
export interface AgentChanges {
  display_name?: string;
  description?: string | null;
  system_prompt?: string | null;
  allowed_object_types?: string[];
  allowed_actions?: string[];
  approval_required?: boolean;
}

export interface AgentUpdated {
  id: string;
  display_name: string;
  version: AgentVersion;
  version_created: boolean;
}

/** The agent's tool configuration as `GET /aip/agents/{id}/tools` answers it. */
export interface AgentTools {
  agent_id: string;
  tools: JsonValue[];
  retrieval: JsonObject;
  model_provider_id?: string | null;
  model_name?: string | null;
  agent_version?: number | null;
}

/** Records a version when what decides behaviour changed (`version_created`). */
export const updateAgent = (agentId: string, changes: AgentChanges) =>
  api<AgentUpdated>(agentPath(agentId), { method: "PATCH", body: JSON.stringify(changes) });

/** The agent's tool configuration, or null when it has none yet (the GET answers 404 then). */
export const getAgentTools = (agentId: string) =>
  api<AgentTools>(`${agentPath(agentId)}/tools`).catch((cause: unknown) => {
    if (cause instanceof Error && /^404 /.test(cause.message)) return null;
    throw cause;
  });

/**
 * Sets the agent's model provider and model. The PUT replaces the whole configuration, so the tools and
 * retrieval are read just before and sent back as they are. Answers the agent version it recorded or kept.
 */
export async function setAgentModel(agentId: string, providerId: string | null, modelName: string | null): Promise<AgentTools> {
  const existing = await getAgentTools(agentId);
  return api<AgentTools>(`${agentPath(agentId)}/tools`, {
    method: "PUT",
    body: JSON.stringify({ tools: existing?.tools ?? [], retrieval: existing?.retrieval ?? {},
                           model_provider_id: providerId || null, model_name: modelName || null }),
  });
}

export const listRunSummaries = (agentId: string, limit: number) =>
  api<{ agent_id: string; project_id: string; runs: RunSummary[] }>(`${agentPath(agentId)}/runs/summary?limit=${limit}`)
    .then((body) => body.runs);

export const getRunTrace = (runId: string) => api<RunTrace>(`${runPath(runId)}/trace`);

export const saveRunAsCase = (runId: string, suiteId: string, caseId: string, expect: CaseExpect) =>
  postJson<SavedCase>(`${runPath(runId)}/eval-case`, { suite_id: suiteId, ...(caseId ? { case_id: caseId } : {}), expect });

/** The `detail` object of a refused request (`request()` throws "409 Conflict: {body}"), when it has one. */
export function refusalOf(problem: unknown): { status: number; detail: Record<string, unknown> } | null {
  const message = problem instanceof Error ? problem.message : String(problem);
  const answered = /^(\d{3}) [^:]*:\s*([\s\S]*)$/.exec(message);
  if (!answered) return null;
  try {
    const detail = (JSON.parse(answered[2]) as { detail?: unknown }).detail;
    return detail && typeof detail === "object" && !Array.isArray(detail)
      ? { status: Number(answered[1]), detail: detail as Record<string, unknown> } : null;
  } catch {
    return null;
  }
}
