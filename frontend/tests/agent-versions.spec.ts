import { expect, test, type Locator, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * ModelOps' Agents tab and a run's trace (G5 of PLAN_EVALS_ROUND_2026-12-28): an agent's versions with
 * the current and released ones marked, a version recorded, released (refused in plain words, then
 * released), two versions compared, feedback by version, recent runs that say when they are cut, a run's
 * trace (one the reader may not fully see among them), "save as eval case", and from AIP Assist a thumbs
 * up and down on an answer (taken back by pressing it again) and its Trace, and the agent changed in Edit agent. Every route the screens ask of G1 and G2 is stood in for, and
 * what they sent is kept.
 */

const PROJECT = { id: "depot", organization_id: "org", display_name: "Depot", permissions: ["view", "edit", "execute", "publish"] };
const AGENT = { id: "dispatcher", project_id: "depot", display_name: "Dispatcher", allowed_object_types: ["shipment"], allowed_actions: ["flag_shipment"] };
const SUITES = [
  { id: "late", project_id: "depot", display_name: "Late shipments", target_agent_id: "dispatcher", cases: [{ id: "c1", prompt: "Late?" }],
    criteria: { mode: "model", iterations: 2 }, created_at: 1, updated_at: 1 },
  { id: "kw", project_id: "depot", display_name: "Keyword checks", target_agent_id: "dispatcher", cases: [{ id: "k1", prompt: "Late?" }],
    criteria: { mode: "keyword" }, created_at: 1, updated_at: 1 },
];

const snapshot = (prompt: string, actions: string[]) => ({
  display_name: "Dispatcher", system_prompt: prompt, allowed_object_types: ["shipment"], allowed_actions: actions,
  approval_required: true, tools: [], retrieval: {}, model_provider_id: "local-llama", model_name: "llama3",
});
const SNAPSHOTS: Record<number, ReturnType<typeof snapshot>> = {
  1: snapshot("Answer fully.", ["flag_shipment"]),
  2: snapshot("Answer fully.", ["flag_shipment"]),
  3: snapshot("Answer in one line.", ["flag_shipment", "hold_shipment"]),
};
type VersionRow = { version: number; [key: string]: unknown };
const version = (number: number, extra: Record<string, unknown> = {}): VersionRow => ({
  id: `v${number}`, agent_id: "dispatcher", project_id: "depot", version: number, snapshot_hash: `${number}`.repeat(64),
  note: number === 3 ? "shorter answers" : null, created_by: "ana", created_at: 1_798_400_000 + number, released: false,
  released_at: null, released_by: null, release_eval_run_id: null, release_sequence: null, releases: [] as unknown[], ...extra,
});

const run = (id: string, prompt: string, extra: Record<string, unknown> = {}) => ({
  run_id: id, prompt_preview: prompt, created_at: 1_798_400_100, mode: "model", model_name: "llama3", rounds: 3,
  tool_call_count: 2, proposal_count: 1, error: false, decision: "APPROVAL_REQUIRED", sensitive_context: "masked",
  answer_hidden: false, gateway_run_id: "gw_1", ...extra,
});
const RUNS = [
  run("run_a", "Flag the shipments that are late"),
  run("run_h", "Hold the shipments of the secret client", { answer_hidden: true, sensitive_context: "raw" }),
  ...Array.from({ length: 23 }, (_, index) => run(`run_${index + 3}`, `Older question ${index + 3}`, { mode: "keyword", rounds: null, proposal_count: 0 })),
];

const steps = (hidden: boolean) => [
  { seq: 1, kind: "request", prompt: "Flag the shipments that are late", agent_id: "dispatcher", mode: "model", provider_id: "local-llama",
    model_name: "llama3", sensitive_context: hidden ? "raw" : "masked", retrieval: { retrieved_object_count: 5, object_types: ["shipment"], document_count: 0 } },
  { seq: 2, kind: "model_round", round: 1, status: "SUCCEEDED", finish_reason: "tool_calls", request_id: "chatcmpl-1", duration_ms: 812,
    tokens: { input: 1200, output: 40, total: 1240 }, requested_tool_calls: 1, ran_tool_calls: 1, tool_calls: ["search_objects"] },
  { seq: 3, kind: "tool_call", round: 1, index: 0, tool_call_id: "call_1", name: "search_objects", type: "model_tool",
    arguments: hidden ? "***" : { object_type_id: "shipment", filters: { status: "late" } }, duration_ms: 14, is_error: false,
    policy_decision: "ALLOWED", result: { object_type_id: "shipment", count: 5, returned: 2, row_count: 2, ids: ["s-17", "s-21"], ids_truncated: 3, citations: ["s-17", "s-21"] } },
  { seq: 4, kind: "model_round", round: 2, status: "SUCCEEDED", finish_reason: "tool_calls", duration_ms: 500, tokens: null,
    requested_tool_calls: 1, ran_tool_calls: 1, tool_calls: ["propose_action"] },
  { seq: 5, kind: "tool_call", round: 2, index: 1, tool_call_id: "call_2", name: "propose_action", type: "model_tool",
    arguments: hidden ? "***" : { action_type_id: "flag_shipment" }, duration_ms: 17, is_error: true, policy_decision: "DENIED",
    result: { status: 403, error: hidden ? "[hidden]" : "Action not allowed for this agent", ids: [], citations: [] } },
  { seq: 6, kind: "proposal", round: 2, tool_call_id: "call_2", action_type_id: "flag_shipment",
    parameters: hidden ? { shipment_id: "***" } : { shipment_id: "s-17" }, approval_request_id: "ar-9", sandboxed: false,
    sandbox_proposal_id: null, policy_decision: "APPROVAL_REQUIRED", requires_approval: true },
  { seq: 7, kind: "answer", text: hidden ? "[hidden: the model read sensitive values]" : "Shipment [s-17] is late; I proposed flagging it.",
    hidden, citations: ["s-17"] },
];
const trace = (runId: string, hidden: boolean) => ({
  run_id: runId, project_id: "depot", agent_id: "dispatcher", mode: "model", created_at: 1_798_400_100,
  request: { prompt: "Flag the shipments that are late", agent_id: "dispatcher", agent_name: "Dispatcher", mode: "model",
             provider_id: "local-llama", model_name: "llama3", sensitive_context: hidden ? "raw" : "masked" },
  steps: steps(hidden), proposals: [{ action_type_id: "flag_shipment", parameters: { shipment_id: "s-17" } }],
  answer: "Shipment [s-17] is late.", errors: [{ kind: "tool_error", tool: "propose_action", message: "Action not allowed for this agent" }],
  totals: { rounds: 2, tool_calls: 2, skipped_tool_calls: 0, errors: 1, proposals: 1, tokens: { input: 3900, output: 120, total: 4020 },
            model_time_ms: 1312, tool_time_ms: 31, wall_time_ms: 2350, wall_time_seconds: 2, stopped: "answered" },
  gateway_run_id: "gw_1", gateway_run: { id: "gw_1", status: "SUCCEEDED", provider_id: "local-llama", model_name: "llama3", created_at: 1, completed_at: 3 },
  hidden, policy_decision: "APPROVAL_REQUIRED",
});

const feedbackRow = (runId: string, agentVersion: number, rating: 1 | -1, comment: string | null) => ({
  id: `f_${runId}_${agentVersion}`, agent_id: "dispatcher", project_id: "depot", run_id: runId, agent_version: agentVersion, rating, comment,
  created_by: "ana", created_at: 1_798_400_200, updated_at: 1_798_400_200,
});

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
const pathOf = (route: Route) => new URL(route.request().url()).pathname;

/** Stands in for every route of G1 and G2 the screens ask, keeping their state and what was sent. */
function fakeAgentRoutes(page: Page) {
  const state = {
    versions: [version(3), version(2, { released: true, released_at: 1_798_400_050, released_by: "ana", release_sequence: 1,
      release_eval_run_id: "er_1", releases: [{ sequence: 1, released_at: 1_798_400_050, released_by: "ana", eval_suite_id: "late", eval_run_id: "er_1" }] }), version(1)],
    current: 3,
    released: 2 as number | null,
    recorded: [] as Array<Record<string, unknown>>,
    releases: [] as Array<{ version: number; body: Record<string, unknown> }>,
    releaseRefusal: true,
    feedback: [feedbackRow("run_a", 3, 1, "Right shipments"), feedbackRow("run_b", 3, -1, "Missed s-21"), feedbackRow("run_c", 2, 1, null)],
    feedbackQueries: [] as Array<string | null>,
    ratings: [] as Array<{ runId: string; body: Record<string, unknown> }>,
    mine: {} as Record<string, ReturnType<typeof feedbackRow>>,
    runLimits: [] as number[],
    cases: [] as Array<{ runId: string; body: Record<string, unknown> }>,
    invokes: 0,
    removals: [] as string[],
    agent: { ...AGENT, description: "Finds late shipments", system_prompt: "Answer in one line.", approval_required: true } as Record<string, unknown>,
    tools: { agent_id: "dispatcher", tools: [{ name: "late", type: "object_query", object_type_id: "shipment", filters: { status: "late" } }],
             retrieval: { ontology: ["shipment"] }, model_provider_id: "local-llama", model_name: null as string | null, created_at: 1, updated_at: 1 },
    patches: [] as Array<Record<string, unknown>>,
    toolPuts: [] as Array<Record<string, unknown>>,
    patchRefusal: "",
  };
  void page.route((url) => url.pathname === "/tenancy/projects", (route) => json(route, [PROJECT]));
  void page.route((url) => url.pathname === "/agents", (route) => json(route, [state.agent]));
  void page.route((url) => url.pathname === "/aip/agents/dispatcher", (route) => {
    const body = route.request().postDataJSON();
    state.patches.push(body);
    if (state.patchRefusal) return json(route, { detail: state.patchRefusal }, 404);
    state.agent = { ...state.agent, ...body };
    const behaviour = Object.keys(body).some((key) => key !== "description");
    if (behaviour) {
      state.current += 1;
      SNAPSHOTS[state.current] = SNAPSHOTS[3];
      state.versions.unshift(version(state.current));
    }
    return json(route, { ...state.agent, version: state.versions[0], version_created: behaviour });
  });
  void page.route((url) => url.pathname === "/eval-suites", (route) => json(route, SUITES));
  void page.route((url) => url.pathname === "/action-types" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, [{ id: "flag_shipment", display_name: "Flag shipment", project_id: "depot", parameters: {}, rules: {} }]));
  void page.route((url) => url.pathname === "/object-types" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, [{ id: "shipment", display_name: "Shipment", project_id: "depot", properties: {} }]));
  void page.route((url) => url.pathname === "/aip/agents/dispatcher/versions", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      state.recorded.push(body);
      if (state.current === 4) return json(route, { ...version(4, { note: "first note" }), current: true, created: false }, 201);
      state.current = 4;
      SNAPSHOTS[4] = SNAPSHOTS[3];
      state.versions.unshift(version(4, { note: body.note }));
      return json(route, { ...state.versions[0], current: true, snapshot: SNAPSHOTS[4], created: true }, 201);
    }
    return json(route, { agent_id: "dispatcher", project_id: "depot", current_version: state.current, released_version: state.released,
      versions: state.versions.map((row) => ({ ...row, current: row.version === state.current })) });
  });
  void page.route((url) => /^\/aip\/agents\/dispatcher\/versions\/\d+$/.test(url.pathname), (route) => {
    const number = Number(pathOf(route).split("/").pop());
    const row = state.versions.find((item) => item.version === number);
    if (!row) return json(route, { detail: `Agent version ${number} not found` }, 404);
    return json(route, { ...row, current: number === state.current, snapshot: SNAPSHOTS[number] });
  });
  void page.route((url) => /^\/aip\/agents\/dispatcher\/versions\/\d+\/diff\/\d+$/.test(url.pathname), (route) => {
    const parts = pathOf(route).split("/");
    const a = Number(parts[5]);
    const b = Number(parts[7]);
    const head = (number: number) => ({ version: number, snapshot_hash: "h", created_at: 1, created_by: "ana", note: number === 3 ? "shorter answers" : null });
    const changes = a === b ? [] : [
      { field: "system_prompt", old: "Answer fully.", new: "Answer in one line." },
      { field: "allowed_actions", old: ["flag_shipment"], new: ["flag_shipment", "hold_shipment"], added: ["hold_shipment"], removed: [] },
    ];
    return json(route, { agent_id: "dispatcher", same: !changes.length, a: head(a), b: head(b), changes });
  });
  void page.route((url) => /^\/aip\/agents\/dispatcher\/versions\/\d+\/release$/.test(url.pathname), (route) => {
    const number = Number(pathOf(route).split("/")[5]);
    const body = route.request().postDataJSON();
    state.releases.push({ version: number, body });
    if (body.eval_suite_id === "kw") {
      return json(route, { detail: { reason: "suite_not_model_mode", message: "Only a suite that runs the agent's model (criteria mode 'model') can release a version", suite_id: "kw", mode: "keyword" } }, 409);
    }
    if (state.releaseRefusal) {
      return json(route, { detail: { reason: "no_run_on_version", message: "The suite has runs, but none on version 3; run the suite on this version first",
        suite_id: "late", version: number, runs_on_version: 0, latest_run: { id: "er_1", status: "PASSED", agent_version: 2, created_at: 1 } } }, 409);
    }
    const release = { sequence: 2, released_at: 1_798_400_300, released_by: "ana", eval_suite_id: "late", eval_run_id: "er_2" };
    state.released = number;
    state.versions = state.versions.map((row) => row.version === number ? { ...row, released: true, release_sequence: 2, release_eval_run_id: "er_2", releases: [release] } : row);
    return json(route, { ...state.versions.find((row) => row.version === number), release });
  });
  void page.route((url) => url.pathname === "/aip/agents/dispatcher/feedback", (route) => {
    const params = new URL(route.request().url()).searchParams;
    const wanted = params.get("version");
    state.feedbackQueries.push(wanted);
    const rows = state.feedback.filter((row) => !wanted || row.agent_version === Number(wanted));
    return json(route, { agent_id: "dispatcher", version: wanted ? Number(wanted) : null, up: rows.filter((row) => row.rating === 1).length,
      down: rows.filter((row) => row.rating === -1).length, feedback: rows.slice(0, Number(params.get("limit"))) });
  });
  void page.route((url) => url.pathname === "/aip/agents/dispatcher/runs/summary", (route) => {
    const limit = Number(new URL(route.request().url()).searchParams.get("limit"));
    state.runLimits.push(limit);
    return json(route, { agent_id: "dispatcher", project_id: "depot",
      runs: RUNS.slice(0, limit).map((row, index) => ({ ...row, agent_version: index < 2 ? 3 : 1 })) });
  });
  void page.route((url) => /^\/aip\/agents\/runs\/[^/]+\/trace$/.test(url.pathname), (route) => {
    const id = pathOf(route).split("/")[4];
    return json(route, trace(id, id === "run_h"));
  });
  void page.route((url) => /^\/aip\/agents\/runs\/[^/]+\/feedback$/.test(url.pathname), (route) => {
    const id = pathOf(route).split("/")[4];
    if (route.request().method() === "DELETE") {
      state.removals.push(id);
      if (!state.mine[id]) return json(route, { detail: `You have no feedback on agent run '${id}'` }, 404);
      delete state.mine[id];
      return json(route, { run_id: id, agent_id: "dispatcher", removed: true, mine: null, up: 4, down: 1 });
    }
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      state.ratings.push({ runId: id, body });
      const replaced = !!state.mine[id];
      state.mine[id] = feedbackRow(id, 3, body.rating, body.comment);
      return json(route, { ...state.mine[id], replaced });
    }
    const mine = state.mine[id] || null;
    return json(route, { run_id: id, agent_id: "dispatcher", mine, up: 4 + (mine?.rating === 1 ? 1 : 0), down: 1 + (mine?.rating === -1 ? 1 : 0) });
  });
  void page.route((url) => /^\/aip\/agents\/runs\/[^/]+\/eval-case$/.test(url.pathname), (route) => {
    const id = pathOf(route).split("/")[4];
    const body = route.request().postDataJSON();
    state.cases.push({ runId: id, body });
    if (id === "run_h") {
      return json(route, { detail: { message: "the run reads masked values (***) in its tool arguments, proposal parameters; a case built from them would expect ***",
                                     masked: ["tool arguments", "proposal parameters"] } }, 422);
    }
    if (body.case_id === "c1") return json(route, { detail: { message: "case 'c1' already exists in the suite", case_id: "c1" } }, 409);
    return json(route, { suite_id: body.suite_id, project_id: "depot", case_count: 2, case: {
      id: body.case_id || `run-${id}`, prompt: "Flag the shipments that are late", expect_tools: ["search_objects"],
      expect_proposed_action: { action_type_id: "flag_shipment", parameters: { shipment_id: "s-17" } },
      ...(body.expect.answer_contains.length ? { expect_answer_contains: body.expect.answer_contains } : {}),
      citations_from_tools: true, source_run_id: id } }, 201);
  });
  // AIP Assist: the provider that answers, the agent's tools, and one answer naming its run and version.
  void page.route((url) => url.pathname === "/models/gateway/providers", (route) => json(route, { providers: [{
    id: "local-llama", project_id: "depot", display_name: "Local Llama", provider_type: "openai_compatible", status: "ACTIVE",
    allowed_models: ["llama3"], policy: {}, configuration: { external_calls_enabled: true, default_model: "llama3" } }] }));
  void page.route((url) => url.pathname === "/aip/agents/dispatcher/tools", (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      state.toolPuts.push(body);
      state.tools = { ...state.tools, ...body };
      state.current += 1;
      SNAPSHOTS[state.current] = SNAPSHOTS[3];
      state.versions.unshift(version(state.current));
      return json(route, { ...state.tools, agent_version: state.current });
    }
    return json(route, state.tools);
  });
  void page.route((url) => url.pathname === "/aip/agents/dispatcher/invoke", (route) => {
    state.invokes += 1;
    return json(route, { answer: "Shipment s-17 is late [s-17].", run_id: "run_a", agent_version: 3, citations: [], tool_calls: [], proposed_actions: [],
                         llm: { used: true, provider_id: "local-llama", model_name: "llama3" } });
  });
  return state;
}

const panel = (page: Page, title: string) =>
  page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
const notice = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });
const kvRow = (scope: Locator, label: string) =>
  scope.locator(".kv-grid > div").filter({ has: scope.page().locator("dt").getByText(label, { exact: true }) });

async function openAgents(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/workspace/models");
  await page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Agents", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Agents project" })).toHaveValue("depot");
  await expect(page.getByRole("combobox", { name: "Agent", exact: true })).toHaveValue("dispatcher");
  await expect(page.getByText("Loading agents...")).toHaveCount(0);
}

test.describe("ModelOps' Agents tab and a run's trace (G5)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the screens are the same at every width."));

  test("versions: current and released marked, one recorded, a release refused in plain words and then made, two compared", async ({ page }) => {
    const routes = fakeAgentRoutes(page);
    await openAgents(page);
    const versions = panel(page, "Versions");
    await expect(versions.getByRole("button", { name: /^Version 3 · current/ })).toBeVisible();
    await expect(versions.getByRole("button", { name: /^Version 2 · released/ })).toContainText("released");
    const detail = page.getByRole("region", { name: "Agent version" });
    await expect(detail.getByRole("heading", { name: "Version 3" })).toBeVisible();
    await expect(detail).toContainText("Answer in one line.");
    await expect(kvRow(detail, "actions")).toContainText("flag_shipment, hold_shipment");

    // Version 2 shows its release and its prompt.
    await versions.getByRole("button", { name: /^Version 2/ }).click();
    await expect(detail.getByRole("heading", { name: "Version 2" })).toBeVisible();
    await expect(detail).toContainText("Answer fully.");
    await expect(detail).toContainText("er_1");
    await versions.getByRole("button", { name: /^Version 3/ }).click();

    // Release against the keyword suite, then the model suite with no run on this version: each refused, in words.
    await detail.getByLabel("Release eval suite").selectOption("kw");
    await detail.getByRole("button", { name: "Release version 3" }).click();
    await expect(detail.getByRole("alert")).toContainText("Keyword checks scores the keyword planner, not the agent's model. Only a model-mode suite can release a version.");
    await detail.getByLabel("Release eval suite").selectOption("late");
    await expect(detail.getByRole("alert"), "an old refusal stayed after the suite changed").toHaveCount(0);
    await detail.getByRole("button", { name: "Release version 3" }).click();
    const refusal = detail.getByRole("alert");
    await expect(refusal).toContainText("Not released. Late shipments has runs, but none on version 3 (its latest run, PASSED, was on version 2). Run the suite now: it runs this version.");
    await expect(refusal).toContainText("The server said: The suite has runs, but none on version 3");
    await expect(notice(page, "The release was refused; nothing changed.")).toBeVisible();
    expect(routes.releases).toEqual([{ version: 3, body: { eval_suite_id: "kw" } }, { version: 3, body: { eval_suite_id: "late" } }]);

    routes.releaseRefusal = false;
    await detail.getByRole("button", { name: "Release version 3" }).click();
    await expect(notice(page, "Version 3 released on run er_2 of Late shipments")).toBeVisible();
    await expect(versions.getByRole("button", { name: /^Version 3 · current · released/ })).toBeVisible();
    await expect(detail.getByRole("alert")).toHaveCount(0);
    await expect(detail).toContainText("er_2");

    // Record a version with a note; recording again with nothing changed says so.
    await versions.getByLabel("Version note").fill("before the holiday prompt");
    await versions.getByRole("button", { name: "Record a version" }).click();
    await expect(notice(page, "Version 4 recorded")).toBeVisible();
    expect(routes.recorded).toEqual([{ note: "before the holiday prompt" }]);
    await expect(versions.getByRole("button", { name: /^Version 4 · current/ })).toContainText("before the holiday prompt");
    await expect(detail.getByRole("heading", { name: "Version 4" })).toBeVisible();
    await versions.getByRole("button", { name: "Record a version" }).click();
    await expect(notice(page, "Nothing that decides behaviour changed since version 4, so no version was recorded.")).toBeVisible();

    // Compare two versions.
    const compare = page.getByRole("region", { name: "Version comparison" });
    await compare.getByLabel("From version", { exact: true }).selectOption("2");
    await compare.getByLabel("To version", { exact: true }).selectOption("3");
    await compare.getByRole("button", { name: "Compare versions" }).click();
    const changes = compare.getByRole("group", { name: "Changes from version 2 to version 3" });
    await expect(changes).toContainText("2 fields changed from version 2 (no note) to version 3 (shorter answers).");
    await expect(changes.getByLabel("system_prompt before")).toHaveText("Answer fully.");
    await expect(changes.getByLabel("system_prompt after")).toHaveText("Answer in one line.");
    await expect(changes).toContainText("added: hold_shipment");
    await compare.getByLabel("To version", { exact: true }).selectOption("2");
    await compare.getByRole("button", { name: "Compare versions" }).click();
    await expect(compare.getByRole("note")).toHaveText("Versions 2 and 2 are the same in everything that decides behaviour.");
  });

  test("feedback by version, and recent runs with their version that say when they are cut", async ({ page }) => {
    const routes = fakeAgentRoutes(page);
    await openAgents(page);
    const feedback = page.getByRole("region", { name: "Agent feedback" });
    await expect(feedback.getByRole("note")).toContainText("Every version: 2 up 1 down");
    await expect(feedback).toContainText("Right shipments");
    await expect(feedback).toContainText("Missed s-21");
    await feedback.getByLabel("Feedback version").selectOption("2");
    await expect(feedback.getByRole("note")).toContainText("Version 2: 1 up 0 down");
    await expect(feedback).not.toContainText("Missed s-21");
    expect(routes.feedbackQueries.at(-1)).toBe("2");
    await feedback.getByLabel("Feedback version").selectOption("1");
    await expect(feedback).toContainText("No feedback on version 1 yet.");

    const runs = panel(page, "Recent runs");
    await expect(runs.getByRole("button", { name: /version 3 · Flag the shipments that are late/ })).toBeVisible();
    await expect(runs.getByRole("button", { name: /Hold the shipments of the secret client/ })).toContainText("answer hidden from you");
    await expect(runs.getByRole("note"), "twenty runs under a limit of twenty do not say there may be more")
      .toContainText("Showing the 20 most recent runs; older runs are not loaded.");
    await runs.getByRole("button", { name: "Load 50 more" }).click();
    await expect.poll(() => routes.runLimits.at(-1)).toBe(70);
    await expect(runs.getByRole("button", { name: /Older question 25/ })).toBeVisible();
    await expect(runs.getByRole("note")).toHaveCount(0);
  });

  test("a run's trace: rounds, tool calls, proposals and totals; rated; saved as an eval case; and a hidden run says so", async ({ page }) => {
    const routes = fakeAgentRoutes(page);
    await openAgents(page);
    await panel(page, "Recent runs").getByRole("button", { name: /Flag the shipments that are late/ }).click();
    const tracePanel = page.getByRole("region", { name: "Run trace" });
    await expect(tracePanel.getByRole("heading", { name: "Trace of run run_a" })).toBeVisible();
    await expect(kvRow(tracePanel, "version")).toContainText("version 3");
    await expect(kvRow(tracePanel, "tokens")).toContainText("3,900 in, 120 out, 4,020 total");
    const stepsList = tracePanel.getByRole("list", { name: "Steps" });
    await expect(stepsList.getByRole("listitem")).toHaveCount(7);
    await expect(stepsList.getByRole("listitem", { name: "Step 2: Model round 1" })).toContainText("1,240 total");
    const search = stepsList.getByRole("listitem", { name: "Step 3: Tool call: search_objects" });
    await expect(search.getByLabel("Arguments of search_objects")).toContainText('"status": "late"');
    await expect(search).toContainText("14 ms");
    await expect(search, "the cut id list does not say it is cut").toContainText("s-17, s-21 and 3 more, not listed by the server");
    await expect(stepsList.getByRole("listitem", { name: "Step 5: Tool call: propose_action" })).toContainText("403: Action not allowed for this agent");
    await expect(stepsList.getByRole("listitem", { name: "Step 6: Proposal: flag_shipment" })).toContainText("approval request ar-9");
    await expect(stepsList.getByRole("listitem", { name: "Step 7: Answer" })).toContainText("Shipment [s-17] is late; I proposed flagging it.");
    await expect(tracePanel.getByRole("list", { name: "Errors" })).toContainText("tool_error: propose_action: Action not allowed for this agent");

    // Its version opens on the Versions panel.
    await tracePanel.getByRole("button", { name: "Open version 3" }).click();
    await expect(notice(page, "Showing version 3")).toBeVisible();

    // Rated, with a comment; the saved state shows.
    const rating = tracePanel.getByRole("group", { name: "Your feedback on this run" });
    await expect(rating).toContainText("4 up, 1 down on this run. You have not rated it.");
    await expect(rating.getByRole("button", { name: "Save comment" })).toBeDisabled();
    await rating.getByRole("button", { name: "Thumbs up" }).click();
    await expect(rating.getByRole("button", { name: "Thumbs up" })).toHaveAttribute("aria-pressed", "true");
    await expect(rating).toContainText("5 up, 1 down on this run. Your rating: thumbs up.");
    await rating.getByLabel("Feedback comment").fill("Right shipment, too long");
    await rating.getByRole("button", { name: "Save comment" }).click();
    await expect(rating.getByRole("status")).toHaveText("Thumbs up saved with your comment.");
    expect(routes.ratings).toEqual([{ runId: "run_a", body: { rating: 1, comment: null } }, { runId: "run_a", body: { rating: 1, comment: "Right shipment, too long" } }]);

    // Pressing the saved thumb again takes the rating and its comment back.
    await rating.getByRole("button", { name: "Thumbs up" }).click();
    await expect(rating.getByRole("status")).toHaveText("Your thumbs up was removed.");
    await expect(rating.getByRole("button", { name: "Thumbs up" })).toHaveAttribute("aria-pressed", "false");
    await expect(rating).toContainText("4 up, 1 down on this run. You have not rated it.");
    await expect(rating.getByLabel("Feedback comment")).toHaveValue("");
    expect(routes.removals).toEqual(["run_a"]);
    expect(routes.ratings).toHaveLength(2);

    // Save as an eval case: the keyword suite is not offered; a taken id is refused in the server's words.
    const save = tracePanel.getByRole("group", { name: "Save as eval case" });
    const suitePicker = save.getByLabel("Suite for the case");
    await expect(suitePicker.locator("option")).toHaveText(["Late shipments (late)"]);
    await save.getByLabel("Case id").fill("c1");
    await save.getByRole("button", { name: "Save as eval case" }).click();
    await expect(save.locator(".error-state")).toHaveText("case 'c1' already exists in the suite (409)");
    await save.getByLabel("Case id").fill("");
    await save.getByLabel("Expect the tool arguments too").check();
    await save.getByLabel("Answer contains").fill("s-17, late");
    await save.getByRole("button", { name: "Save as eval case" }).click();
    await expect(save.getByRole("status")).toHaveText("Saved as case run-run_a of Late shipments, which now has 2 cases. It expects tools search_objects; the proposed action; an answer with s-17, late.");
    expect(routes.cases.at(-1)).toEqual({ runId: "run_a", body: { suite_id: "late",
      expect: { tools: true, proposed_action: true, tool_args: true, answer_contains: ["s-17", "late"] } } });

    // A run whose model read values this reader may not see: said up front, its arguments and parameters hidden.
    await panel(page, "Recent runs").getByRole("button", { name: /Hold the shipments of the secret client/ }).click();
    await expect(tracePanel.getByRole("heading", { name: "Trace of run run_h" })).toBeVisible();
    await expect(tracePanel.getByRole("note").filter({ hasText: "This run read sensitive values you are not cleared to see." })).toBeVisible();
    await expect(tracePanel.getByRole("listitem", { name: "Step 3: Tool call: search_objects" })).toContainText("*** (hidden from you)");
    await expect(tracePanel.getByRole("listitem", { name: "Step 7: Answer" })).toContainText("[hidden: the model read sensitive values]");
    await tracePanel.getByRole("group", { name: "Save as eval case" }).getByRole("button", { name: "Save as eval case" }).click();
    await expect(tracePanel.locator(".error-state")).toContainText("the run reads masked values (***) in its tool arguments, proposal parameters; a case built from them would expect *** (422)");

    await tracePanel.getByRole("button", { name: "Close the trace" }).click();
    await expect(tracePanel).toHaveCount(0);
  });

  test("an Agent Evals run shows the version it ran on and opens it", async ({ page }) => {
    fakeAgentRoutes(page);
    const evalRun = { id: "er_2", project_id: "depot", suite_id: "late", status: "PASSED", score: 100, mode: "model", created_at: 1_798_400_300,
      completed_at: 1_798_400_301, results: [{ case_id: "c1", prompt: "Late?", pass_rate: 1, passed: true, passed_iterations: 1, total_iterations: 1,
        iterations: [{ iteration: 1, passed: true, reasons: [], checks: [], answer: "s-17", tool_calls: [], proposals: [], agent_run_id: "run_a", gateway_run_id: "gw_1" }] }],
      summary: { mode: "model", iterations: 1, pass_rate: 1, min_pass_rate: 1, mean_judge_score: null, objectives: [], status: "PASSED", cases: 1,
                 failed_cases: [], agent_id: "dispatcher", agent_version: 3, provider_id: "local-llama", model_name: "llama3" } };
    await page.route((url) => url.pathname === "/eval-suites/late/runs", (route) => json(route, { suite_id: "late", runs: [evalRun] }));
    await page.route((url) => url.pathname === "/eval-runs/er_2", (route) => json(route, evalRun));
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/workspace/models");
    await page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Agent Evals", exact: true }).click();
    await page.getByRole("button", { name: /Late shipments/ }).first().click();
    const history = panel(page, "Run history");
    await expect(history).toContainText("version 3");
    await history.getByRole("button", { name: /score 100/ }).click();
    const runView = page.getByRole("region", { name: "Eval run" });
    await expect(kvRow(runView, "agent version")).toContainText("version 3 of dispatcher");
    await runView.getByRole("button", { name: /^c1/ }).click();
    await runView.getByRole("button", { name: "Open trace of iteration 1" }).click();
    await expect(page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Agents", exact: true })).toHaveAttribute("aria-current", "true");
    await expect(page.getByRole("region", { name: "Run trace" }).getByRole("heading", { name: "Trace of run run_a" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Agent version" }).getByRole("heading", { name: "Version 3" })).toBeVisible();
  });

  test("in AIP Assist an answer takes a thumbs up or down, shows the saved one, and its Trace opens on the Agents tab", async ({ page }) => {
    const routes = fakeAgentRoutes(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await page.locator(".shell-assist-row").click();
    const dialog = page.getByRole("dialog", { name: "AIP Assist" });
    await expect(dialog.getByRole("combobox", { name: "Answer with" })).toHaveValue("dispatcher");
    const field = dialog.getByRole("textbox", { name: "Message to Dispatcher" });
    await field.fill("Which shipments are late?");
    await field.press("Enter");
    const log = dialog.getByRole("log", { name: "Conversation with Dispatcher" });
    await expect(log).toContainText("Shipment s-17 is late [s-17].");
    const rate = log.getByRole("group", { name: "Rate this answer of Dispatcher" });
    const up = rate.getByRole("button", { name: "Thumbs up" });
    const down = rate.getByRole("button", { name: "Thumbs down" });
    await expect(up).toHaveAttribute("aria-pressed", "false");
    await up.click();
    await expect(up).toHaveAttribute("aria-pressed", "true");
    await expect(rate.getByRole("status")).toHaveText("Thumbs up saved.");
    await down.click();
    await expect(down).toHaveAttribute("aria-pressed", "true");
    await expect(up).toHaveAttribute("aria-pressed", "false");
    await expect(rate.getByRole("status")).toHaveText("Thumbs down saved.");
    expect(routes.ratings.map((item) => item.body)).toEqual([{ rating: 1, comment: null }, { rating: -1, comment: null }]);

    // Pressing the saved thumbs down again takes it back; pressing it once more rates again.
    await down.click();
    await expect(down).toHaveAttribute("aria-pressed", "false");
    await expect(up).toHaveAttribute("aria-pressed", "false");
    await expect(rate.getByRole("status")).toHaveText("Rating removed.");
    expect(routes.removals).toEqual(["run_a"]);
    await down.click();
    await expect(down).toHaveAttribute("aria-pressed", "true");
    await expect(rate.getByRole("status")).toHaveText("Thumbs down saved.");
    expect(routes.ratings.map((item) => item.body)).toEqual([{ rating: 1, comment: null }, { rating: -1, comment: null }, { rating: -1, comment: null }]);

    // The log keeps its room: the rating row is one short line under the answer.
    const box = await log.boundingBox();
    expect(box?.height ?? 0, "the conversation lost its room").toBeGreaterThan(150);
    const accessibility = await new AxeBuilder({ page }).include(".dialog.assist").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);

    await rate.getByRole("button", { name: "Trace", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(/\/workspace\/models$/);
    await expect(page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Agents", exact: true })).toHaveAttribute("aria-current", "true");
    const tracePanel = page.getByRole("region", { name: "Run trace" });
    await expect(tracePanel.getByRole("heading", { name: "Trace of run run_a" })).toBeVisible();
    await expect(kvRow(tracePanel, "version")).toContainText("version 3");
    await expect(tracePanel.getByRole("group", { name: "Your feedback on this run" })).toContainText("Your rating: thumbs down.");
  });

  test("Edit agent: only what changed is sent, the version it recorded is named, the model keeps the tools, and a refusal is in the server's words", async ({ page }) => {
    const routes = fakeAgentRoutes(page);
    await openAgents(page);
    const edit = page.getByRole("region", { name: "Edit agent" });
    await expect(edit.getByLabel("Display name", { exact: true })).toHaveValue("Dispatcher");
    await expect(edit.getByLabel("Description", { exact: true })).toHaveValue("Finds late shipments");
    await expect(edit.getByLabel("System prompt", { exact: true })).toHaveValue("Answer in one line.");
    await expect(edit.getByLabel("Model provider", { exact: true })).toHaveValue("local-llama");
    await expect(edit.getByLabel("Approval required", { exact: true })).toBeChecked();
    const saveButton = edit.getByRole("button", { name: "Save agent" });
    await expect(saveButton).toBeDisabled();

    // The description alone is not behaviour: saved, and no version recorded.
    await edit.getByLabel("Description", { exact: true }).fill("Finds and flags late shipments");
    await saveButton.click();
    await expect(edit.getByRole("status")).toHaveText("Saved. Nothing that decides behaviour changed, so no version was recorded; the agent is still version 3.");
    expect(routes.patches).toEqual([{ description: "Finds and flags late shipments" }]);
    expect(routes.toolPuts).toEqual([]);

    // The prompt and the actions: one PATCH with those two, version 4 recorded and shown.
    await edit.getByLabel("System prompt", { exact: true }).fill("Answer in two lines.");
    await edit.getByLabel("Actions it may propose", { exact: true }).selectOption([]);
    await edit.getByLabel("Approval required", { exact: true }).uncheck();
    await saveButton.click();
    await expect(edit.getByRole("status")).toHaveText("Saved. Version 4 recorded.");
    expect(routes.patches.at(-1)).toEqual({ system_prompt: "Answer in two lines.", allowed_actions: [], approval_required: false });
    await expect(panel(page, "Versions").getByRole("button", { name: /^Version 4 · current/ })).toBeVisible();
    await expect(page.getByRole("region", { name: "Agent version" }).getByRole("heading", { name: "Version 4" })).toBeVisible();
    await expect(saveButton).toBeDisabled();

    // The model: the tools and retrieval are read and sent back as they are.
    await edit.getByLabel("Model", { exact: true }).fill("llama3.1");
    await saveButton.click();
    await expect(edit.getByRole("status")).toHaveText("Saved. Version 5 recorded.");
    expect(routes.toolPuts).toEqual([{ tools: [{ name: "late", type: "object_query", object_type_id: "shipment", filters: { status: "late" } }],
      retrieval: { ontology: ["shipment"] }, model_provider_id: "local-llama", model_name: "llama3.1" }]);
    expect(routes.patches).toHaveLength(2);

    // A refusal comes back in the server's words, and nothing is said to be saved.
    routes.patchRefusal = "ObjectType 'gone' not found";
    await edit.getByLabel("Display name", { exact: true }).fill("Dispatcher two");
    await saveButton.click();
    await expect(edit.locator(".error-state")).toHaveText("ObjectType 'gone' not found (404)");
    await expect(edit.getByRole("status")).toHaveText("");
  });

  test("the tab is accessible with a trace open", async ({ page }) => {
    fakeAgentRoutes(page);
    await openAgents(page);
    await panel(page, "Recent runs").getByRole("button", { name: /Flag the shipments that are late/ }).click();
    await expect(page.getByRole("region", { name: "Run trace" }).getByRole("list", { name: "Steps" })).toBeVisible();
    await expect(page.locator(".loading-state")).toHaveCount(0);
    const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);
  });
});
