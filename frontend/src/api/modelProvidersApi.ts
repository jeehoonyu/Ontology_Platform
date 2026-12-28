import { api, postJson } from "../api";
import type { AgentDefinition, JsonObject } from "../types";

/**
 * The model providers screen (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's language-model
 * providers in the model gateway, the project's agent default, a test request through the gateway,
 * the provider's recent gateway runs, and a model agent that answers through one of them.
 *
 * A provider names its secret by an environment variable (`secret_ref`); the server stores and returns
 * the name, and only says whether the variable is set (`secret_configured`). No value travels here.
 */

export interface GatewayProvider {
  id: string;
  project_id: string;
  display_name: string;
  provider_type: string;
  base_url?: string | null;
  secret_ref?: string | null;
  secret_configured?: boolean;
  allowed_models: string[];
  policy: JsonObject;
  configuration: JsonObject & {
    external_calls_enabled?: boolean;
    agent_default?: boolean;
    default_model?: string;
    embedding_model?: string;
  };
  status: string;
  created_at: number;
  updated_at: number;
  calls_out?: boolean;
  answers_as_model?: boolean;
}

export interface GatewayCatalog {
  provider_types: string[];
  default_provider_type: string;
  secret_contract?: string;
  action_contract?: string;
}

export interface GatewayRun {
  id: string;
  project_id: string;
  provider_id: string;
  model_name: string;
  status: string;
  input_summary: JsonObject;
  output: JsonObject;
  usage: JsonObject;
  policy_decision: JsonObject;
  error?: string | null;
  created_by: string;
  created_at: number;
  completed_at?: number | null;
}

export interface ProviderInput {
  id?: string;
  project_id: string;
  display_name: string;
  provider_type: string;
  base_url?: string | null;
  secret_ref?: string | null;
  allowed_models: string[];
  policy: JsonObject;
  configuration: JsonObject;
}

export type ProviderChanges = Partial<Pick<ProviderInput, "display_name" | "base_url" | "secret_ref" | "allowed_models" | "policy" | "configuration">> & {
  status?: "ACTIVE" | "DISABLED";
};

export interface AgentDefaultResult {
  provider: GatewayProvider;
  cleared: string[];
  calls_out: boolean;
}

export interface TenancyProjectRow {
  id: string;
  display_name: string;
  permissions?: string[];
}

export interface OntologyChoice {
  id: string;
  display_name?: string | null;
}

export type ProjectAgent = AgentDefinition & { project_id: string; system_prompt?: string | null };

export interface AgentToolConfig {
  agent_id: string;
  tools: unknown[];
  retrieval: JsonObject;
  model_provider_id?: string | null;
  model_name?: string | null;
}

export interface ModelAgentInput {
  id: string;
  display_name: string;
  project_id: string;
  system_prompt: string;
  allowed_object_types: string[];
  allowed_actions: string[];
  /** Empty: the agent names no provider and asks its project's agent default. */
  model_provider_id: string;
  model_name: string;
}

const path = (id: string) => `/models/gateway/providers/${encodeURIComponent(id)}`;

/** As the server's `calls_out`: active, not deterministic, and its external calls enabled. */
export const callsOut = (provider: GatewayProvider) =>
  provider.calls_out ??
  (provider.status === "ACTIVE" && provider.provider_type !== "deterministic" && provider.configuration?.external_calls_enabled === true);

/** As the server's `answers_as_model`: calls out, or an active scripted or replay provider, which
 *  answers as a model without calling anything. Agents that ask it use the model path. */
export const answersAsModel = (provider: GatewayProvider) =>
  provider.answers_as_model ??
  (callsOut(provider) || (provider.status === "ACTIVE" && ["scripted", "replay"].includes(provider.provider_type)));

/** As the server's `provider_model`: the configured default model, else the first allowed one. */
export const defaultModelOf = (provider: GatewayProvider) =>
  (typeof provider.configuration?.default_model === "string" && provider.configuration.default_model) || provider.allowed_models?.[0] || "";

export const listProjectsForModels = () => api<TenancyProjectRow[]>("/tenancy/projects");

export const getGatewayCatalog = () => api<GatewayCatalog>("/models/gateway/catalog");

export const listProviders = (projectId: string) =>
  api<{ providers: GatewayProvider[] }>(`/models/gateway/providers?project_id=${encodeURIComponent(projectId)}`)
    .then((body) => body.providers);

export const createProvider = (body: ProviderInput) => postJson<GatewayProvider>("/models/gateway/providers", body);

export const updateProvider = (id: string, changes: ProviderChanges) =>
  api<GatewayProvider>(path(id), { method: "PATCH", body: JSON.stringify(changes) });

/** Makes this provider its project's agent default (clearing the others'), or clears it with `false`. */
export const setAgentDefault = (id: string, enabled: boolean) =>
  postJson<AgentDefaultResult>(`${path(id)}/agent-default`, { enabled });

/** One short request through the gateway, recorded as one of the provider's runs. */
export const sendTestRequest = (provider: GatewayProvider, modelName: string, prompt: string) =>
  postJson<GatewayRun & { cached?: boolean }>("/models/gateway/infer", {
    project_id: provider.project_id, provider_id: provider.id, model_name: modelName,
    messages: [{ role: "user", content: prompt }],
  });

/** The provider's newest gateway runs, at most `limit` (the server keeps it between 1 and 1,000). */
export const listProviderRuns = (providerId: string, limit: number) =>
  api<{ runs: GatewayRun[] }>(`/models/gateway/runs?provider_id=${encodeURIComponent(providerId)}&limit=${limit}`)
    .then((body) => body.runs);

export const listProjectAgents = (projectId: string) =>
  api<ProjectAgent[]>(`/agents?project_id=${encodeURIComponent(projectId)}`);

export const listProjectObjectTypes = (projectId: string) =>
  api<OntologyChoice[]>(`/object-types?project_id=${encodeURIComponent(projectId)}`);

export const listProjectActionTypes = (projectId: string) =>
  api<OntologyChoice[]>(`/action-types?project_id=${encodeURIComponent(projectId)}`);

export const getAgentToolConfig = (agentId: string) =>
  api<AgentToolConfig>(`/aip/agents/${encodeURIComponent(agentId)}/tools`);

/**
 * A model agent: the agent definition (the object types it reads and the actions it may propose), then
 * its tool configuration naming the provider and model. If the second step fails the agent exists
 * without a provider, and the error says so.
 */
export async function createModelAgent(input: ModelAgentInput): Promise<{ agent: ProjectAgent; tools: AgentToolConfig }> {
  const agent = await postJson<ProjectAgent>("/agents", {
    id: input.id, display_name: input.display_name, project_id: input.project_id,
    system_prompt: input.system_prompt || null, allowed_object_types: input.allowed_object_types,
    allowed_actions: input.allowed_actions, approval_required: true,
  });
  try {
    const tools = await api<AgentToolConfig>(`/aip/agents/${encodeURIComponent(agent.id)}/tools`, {
      method: "PUT",
      body: JSON.stringify({ tools: [], retrieval: {}, model_provider_id: input.model_provider_id || null,
                             model_name: input.model_name || null }),
    });
    return { agent, tools };
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : String(cause);
    throw new Error(`Agent ${agent.id} was created, but its model could not be set: ${message}`);
  }
}
