import { api, postJson } from "../api";
import type { AgentDefinition, JsonObject } from "../types";

/**
 * AIP Assist's chat mode (A5 of PLAN_AIP_ROUND_2026-12-25): the agents that answer through a model,
 * an agent's one turn, and the approval of what it proposes. Only Assist imports this, so it rides
 * Assist's own lazy chunk.
 */

interface GatewayProvider {
  id: string;
  project_id: string;
  display_name: string;
  provider_type: string;
  status: string;
  allowed_models: string[];
  configuration: { external_calls_enabled?: boolean; agent_default?: boolean; default_model?: string };
  answers_as_model?: boolean;
}
interface ToolConfig { model_provider_id?: string | null; model_name?: string | null }
type ListedAgent = AgentDefinition & { project_id: string };

/** An agent whose answers come from a model: the provider and model the server would ask. */
export interface ModelAgent {
  id: string;
  name: string;
  projectId: string;
  providerName: string;
  model: string;
}

// How many agents' tool configurations are read at once on open, one request each.
const AGENTS_READ = 12;

/** As the server's `answers_as_model`: a provider that calls out (active, not deterministic, its
 *  external calls enabled), or an active scripted or replay provider, which answers as a model. */
const answersAsModel = (provider: GatewayProvider) =>
  provider.answers_as_model ??
  (provider.status === "ACTIVE" && (["scripted", "replay"].includes(provider.provider_type) ||
    (provider.provider_type !== "deterministic" && provider.configuration?.external_calls_enabled === true)));

/** As the server's `provider_model`: the agent's model, else the provider's default, else its first allowed. */
const modelOf = (provider: GatewayProvider, named?: string | null) =>
  named || provider.configuration?.default_model || provider.allowed_models?.[0] || "its default model";

interface TenancyProject { id: string; permissions?: string[] }

/** Whether this person may run an agent of the project: invoking needs `execute` there. A project
 * the listing does not name (or a listing that could not be read) is not known, and the server decides. */
const runnableIn = (listed: Map<string, string[]> | null, projectId: string) => {
  const permissions = listed?.get(projectId);
  return permissions === undefined || permissions.includes("*") || permissions.includes("execute");
};

/**
 * The agents, in projects this person can open, that would answer through a provider that calls out:
 * the one their tools name, or, naming none, their project's `agent_default`, and that this person may
 * run (`execute` in the agent's project, read from `/tenancy/projects`; a view-only reader would get 403
 * on every question). With no such provider, one request and nothing more. An agent whose configuration
 * cannot be read is left out.
 */
export async function listModelAgents(): Promise<ModelAgent[]> {
  const { providers } = await api<{ providers: GatewayProvider[] }>("/models/gateway/providers");
  const live = new Map(providers.filter(answersAsModel).map((provider) => [provider.id, provider]));
  if (!live.size) return [];
  const listed = await api<TenancyProject[]>("/tenancy/projects").then(
    (rows) => new Map(rows.map((row) => [row.id, row.permissions ?? []])), () => null);
  const projects = new Set([...live.values()].map((provider) => provider.project_id)
    .filter((projectId) => runnableIn(listed, projectId)));
  if (!projects.size) return [];
  // The server's default: the first active provider by id whose configuration says agent_default, if it calls out.
  const fallback = (projectId: string) => {
    const first = providers.filter((row) => row.project_id === projectId && row.status === "ACTIVE")
      .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)).find((row) => row.configuration?.agent_default === true);
    return first && live.get(first.id);
  };
  const agents = (await api<ListedAgent[]>("/agents")).filter((agent) => projects.has(agent.project_id));
  // Every agent in those projects is read, AGENTS_READ at a time, so none is left out of the picker
  // and no more than that many requests are open at once.
  const configs: Array<ToolConfig | null | undefined> = [];
  for (let start = 0; start < agents.length; start += AGENTS_READ) {
    configs.push(...await Promise.all(agents.slice(start, start + AGENTS_READ).map((agent) =>
      api<ToolConfig>(`/aip/agents/${encodeURIComponent(agent.id)}/tools`).then(
        (config) => config as ToolConfig | null,
        // 404: no configuration of its own, so its project's default provider; anything else leaves it out.
        (problem) => (/^404 /.test(problem instanceof Error ? problem.message : "") ? null : undefined)))));
  }
  const found: ModelAgent[] = [];
  agents.forEach((agent, index) => {
    const config = configs[index];
    if (config === undefined) return;
    const provider = config?.model_provider_id ? live.get(config.model_provider_id) : fallback(agent.project_id);
    if (!provider || provider.project_id !== agent.project_id) return;
    found.push({ id: agent.id, name: agent.display_name || agent.id, projectId: agent.project_id,
                 providerName: provider.display_name || provider.id, model: modelOf(provider, config?.model_name) });
  });
  return found;
}

export interface Citation { type: string; id: string }
export interface AgentAnswer {
  answer: string;
  run_id?: string;
  /** The agent version that answered (G1 of PLAN_EVALS_ROUND_2026-12-28). */
  agent_version?: number | null;
  citations?: Citation[];
  tool_calls?: Array<{ tool: string; input?: JsonObject; output?: JsonObject; citations?: Citation[] }>;
  proposed_actions?: Array<{ action_type_id: string; parameters: JsonObject; approval_request_id?: string | null; requires_approval?: boolean }>;
  llm?: { used: boolean; provider_id?: string; model_name?: string; reason?: string };
  /** Whether the model read the earlier turns sent with the question (H4); a keyword agent reads none. */
  history_used?: boolean;
}

/** One earlier message of the conversation, as the invoke route's `history` takes it. */
export interface HistoryTurn { role: "user" | "assistant"; content: string }

/** The server's limits on `history` (`aip_agents.HISTORY_MAX_TURNS` and `HISTORY_MAX_CHARS`):
 *  ten questions with their answers, and 8,000 characters in all. */
export const HISTORY_MAX_PAIRS = 10;
export const HISTORY_MAX_CHARS = 8000;

/** One turn: the question, and the earlier turns of the conversation, oldest first, which a model
 *  agent reads before it (H4). With none, the body names no history. */
export const invokeAgent = (agentId: string, prompt: string, history: HistoryTurn[]) =>
  postJson<AgentAnswer>(`/aip/agents/${encodeURIComponent(agentId)}/invoke`,
    history.length ? { prompt, parameters: {}, history } : { prompt, parameters: {} });

interface ApprovalRow { id: string; status: string; can_decide?: boolean }
/** The open approvals of one project, newest first, each saying whether this person may decide it. */
export const listPendingApprovals = (projectId: string) =>
  api<{ approvals: ApprovalRow[] }>(`/approvals?project_id=${encodeURIComponent(projectId)}&status=PENDING&limit=100`);

/** A decision on an approval request; the server records the session's caller as the actor. */
export const decideApproval = (id: string, decision: "APPROVED" | "REJECTED") =>
  postJson<{ id: string; status: string }>(`/approvals/${encodeURIComponent(id)}/decision`,
    { actor: "aip-assist", decision, reason: null });

/** Runs an approved proposal once; the key is the approval's, so a retry gets the first result back. */
export const runApproved = (actionTypeId: string, parameters: JsonObject, approvalRequestId: string) =>
  postJson<{ status: string; message: string }>("/actions/execute", {
    action_type_id: actionTypeId, parameters, approval_request_id: approvalRequestId,
    actor: "aip-assist", idempotency_key: `aip-assist-${approvalRequestId}`,
  });

/** A thumbs up (1) or down (-1) on one answer's run; rating again replaces it (G1's feedback). */
export const rateAnswer = (runId: string, rating: 1 | -1) =>
  postJson<{ run_id: string; rating: 1 | -1; agent_version: number | null }>(
    `/aip/agents/runs/${encodeURIComponent(runId)}/feedback`, { rating, comment: null });

/** Takes back this person's own rating of the run (404 when they have none). */
export const unrateAnswer = (runId: string) =>
  api<{ run_id: string; removed: boolean }>(`/aip/agents/runs/${encodeURIComponent(runId)}/feedback`, { method: "DELETE" });
