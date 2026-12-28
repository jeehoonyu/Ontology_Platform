import { api, postJson } from "../api";
import type { JsonObject, JsonValue } from "../types";

/**
 * The eval suites screen (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's eval suites, their runs and
 * the comparison of two runs, over the routes docs/ADDING_A_PROJECT.md ("Evaluate an agent") describes.
 *
 * A suite's `criteria` says how it runs: `mode` "keyword" scores the keyword planner once per case;
 * "model" runs each case `iterations` times through the agent's model path, in a sandbox, and the run
 * has a `summary`. A keyword run's `summary` is null and its cases carry the older shape (a 0-100
 * `score` and boolean `checks`).
 */

export type EvalMode = "keyword" | "model";
export type ObjectiveMetric = "pass_rate" | "min_pass_rate" | "mean_judge_score";

export interface EvalObjective {
  metric: ObjectiveMetric;
  threshold: number;
}

export interface EvalCriteria {
  mode?: EvalMode;
  iterations?: number;
  objectives?: EvalObjective[];
}

export interface EvalSuite {
  id: string;
  project_id: string;
  display_name: string;
  description?: string | null;
  target_agent_id: string;
  cases: JsonObject[];
  criteria: EvalCriteria;
  created_at: number;
  updated_at: number;
}

export interface EvalSuiteInput {
  id: string;
  project_id: string;
  display_name: string;
  description?: string | null;
  target_agent_id: string;
  cases: JsonObject[];
  criteria: EvalCriteria;
}

export interface EvalCheck {
  check: string;
  passed: boolean;
  detail: string;
  grader_type?: string;
  requested_type?: string;
  score?: number;
}

export interface EvalToolCall {
  tool: string;
  tool_call_id?: string | null;
  input?: JsonValue;
  policy_decision?: string | null;
  is_error?: boolean;
  ids?: string[];
  status?: number | string | null;
  error?: string | null;
  object_type_id?: string | null;
  count?: number | null;
  returned?: number | null;
  sandbox_proposal_id?: string | null;
}

/** A proposal the agent made inside a run's sandbox: recorded in the run, never an approval request. */
export interface SandboxProposal {
  sandbox_proposal_id: string;
  action_type_id: string;
  project_id?: string;
  parameters?: JsonObject | string;
  reason?: string;
}

export interface EvalIteration {
  iteration: number;
  passed: boolean;
  reasons: string[];
  checks: EvalCheck[];
  answer: string;
  tool_calls: EvalToolCall[];
  proposals: SandboxProposal[];
  gateway_run_id?: string | null;
  agent_run_id?: string | null;
  sensitive_context?: string;
  stopped?: string | null;
  error?: { status?: number; message?: string; run_id?: string | null } | null;
}

/** One case of a run: a model case has `pass_rate` and `iterations`; a keyword case has `score` and boolean `checks`. */
export interface EvalCaseResult {
  case_id?: string | null;
  prompt?: string | null;
  // model mode
  pass_rate?: number;
  passed?: boolean;
  passed_iterations?: number;
  total_iterations?: number;
  check_pass_rates?: Record<string, number>;
  iterations?: EvalIteration[];
  // both
  score?: number;
  // keyword mode
  checks?: Record<string, boolean>;
  actual_actions?: string[];
  actual_context_object_types?: string[];
}

export interface EvalObjectiveResult extends EvalObjective {
  value: number | null;
  passed: boolean;
}

export interface EvalRunSummary {
  mode: EvalMode;
  iterations: number;
  pass_rate: number;
  min_pass_rate: number;
  mean_judge_score: number | null;
  objectives: EvalObjectiveResult[];
  status: string;
  cases: number;
  failed_cases: string[];
  agent_id?: string;
  /** The agent version the run used (G1); runs from before versions have none. */
  agent_version?: number | null;
  provider_id?: string;
  model_name?: string;
  invocations?: { agent: number; judge: number };
  sandbox?: boolean;
}

export interface EvalRun {
  id: string;
  project_id: string;
  suite_id: string;
  status: string;
  score: number;
  mode: EvalMode;
  summary: EvalRunSummary | null;
  results: EvalCaseResult[];
  created_at: number;
  completed_at?: number | null;
}

export type CaseChange = "fixed" | "regressed" | "improved" | "worsened" | "same";

export interface CaseView {
  pass_rate: number;
  passed: boolean;
  checks: Record<string, number>;
}

export interface CaseComparison {
  case_id: string;
  a: CaseView | null;
  b: CaseView | null;
  only_in?: "a" | "b";
  pass_rate_delta: number | null;
  verdict_changed: boolean | null;
  change?: CaseChange;
  changed_checks: Array<{ check: string; a: number | null; b: number | null }>;
}

export interface RunHeadline {
  id: string;
  status: string;
  score: number;
  mode: EvalMode;
  created_at: number;
  pass_rate: number | null;
}

export interface EvalComparison {
  suite_id: string;
  a: RunHeadline;
  b: RunHeadline;
  pass_rate_delta: number;
  score_delta: number;
  status_changed: boolean;
  cases: CaseComparison[];
  regressed: string[];
  fixed: string[];
}

/** The server keeps a suite's run list between 1 and 200. */
export const RUNS_LIST_MAX = 200;

export const listEvalSuites = (projectId: string) =>
  api<EvalSuite[]>(`/eval-suites?project_id=${encodeURIComponent(projectId)}`);

export const createEvalSuite = (body: EvalSuiteInput) => postJson<EvalSuite>("/eval-suites", body);

/** Runs every case now and answers when the run is done: one model call per case per iteration, so it can take minutes. */
export const runEvalSuite = (suiteId: string) =>
  postJson<EvalRun>(`/eval-suites/${encodeURIComponent(suiteId)}/run`, {});

/** The suite's newest runs, at most `limit`. */
export const listSuiteRuns = (suiteId: string, limit: number) =>
  api<{ suite_id: string; runs: EvalRun[] }>(`/eval-suites/${encodeURIComponent(suiteId)}/runs?limit=${limit}`)
    .then((body) => body.runs);

export const getEvalRun = (runId: string) => api<EvalRun>(`/eval-runs/${encodeURIComponent(runId)}`);

/** Two runs of one suite: `a` is the baseline, `b` the run compared with it. */
export const compareEvalRuns = (a: string, b: string) =>
  api<EvalComparison>(`/eval-runs/${encodeURIComponent(a)}/compare/${encodeURIComponent(b)}`);
