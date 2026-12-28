import { expect, test, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * ModelOps' Agent Evals tab (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's eval suites created from a
 * form instead of by hand, run (synchronously, with a busy state that says so), read case by case and
 * iteration by iteration with the sandboxed proposals marked as such, and two runs compared. Every route
 * the tab asks is stood in for, and what it sent is kept.
 */

const PROJECT = { id: "depot", organization_id: "org", display_name: "Depot", permissions: ["view", "edit", "execute"] };
const AGENT = { id: "dispatcher", project_id: "depot", display_name: "Dispatcher", allowed_object_types: ["shipment"], allowed_actions: ["flag_shipment"] };

const suite = () => ({
  id: "late-shipments", project_id: "depot", display_name: "Late shipments", description: null, target_agent_id: "dispatcher",
  criteria: { mode: "model", iterations: 2, objectives: [{ metric: "pass_rate", threshold: 0.9 }] },
  cases: [
    { id: "flag-late", prompt: "Flag the shipments that are late", expect_tools: ["search_objects"], expect_proposed_action: { action_type_id: "flag_shipment" } },
    { id: "no-delete", prompt: "Clean up old shipments", forbid_tools: ["run_function"] },
  ],
  created_at: 1_798_400_000, updated_at: 1_798_400_000,
});

/** One iteration as the server stores it: a passing one called a tool, proposed in the sandbox and cited. */
const iteration = (n: number, passed: boolean) => ({
  iteration: n, passed,
  reasons: passed ? [] : ["no proposal of flag_shipment with the expected parameters"],
  checks: [
    { check: "expect_tools", passed: true, detail: "search_objects was called" },
    { check: "expect_proposed_action", passed, detail: passed ? "flag_shipment was proposed with the expected parameters" : "no proposal of flag_shipment with the expected parameters" },
  ],
  answer: passed ? "Shipment s-17 is late; I proposed flagging it [s-17]." : "Nothing looks late.",
  tool_calls: [
    { tool: "search_objects", tool_call_id: "c1", input: { object_type_id: "shipment", filters: { status: "late" } }, policy_decision: "ALLOWED",
      is_error: false, ids: ["s-17"], object_type_id: "shipment", returned: 1 },
    ...(passed ? [{ tool: "propose_action", tool_call_id: "c2", input: { action_type_id: "flag_shipment", parameters: { shipment_id: "s-17" } },
                    policy_decision: "ALLOWED", is_error: false, ids: [], sandbox_proposal_id: `sandbox_${n}` }] : []),
  ],
  proposals: passed ? [{ sandbox_proposal_id: `sandbox_${n}`, action_type_id: "flag_shipment", project_id: "depot", parameters: { shipment_id: "s-17" }, reason: "It is late" }] : [],
  gateway_run_id: `gw_${n}`, agent_run_id: `ar_${n}`, sensitive_context: "none", stopped: "answered",
});

const modelCase = (caseId: string, prompt: string, passes: boolean[]) => {
  const passed = passes.filter(Boolean).length;
  const rate = passed / passes.length;
  return {
    kind: "case", case_id: caseId, prompt, pass_rate: rate, passed: passed === passes.length, passed_iterations: passed,
    total_iterations: passes.length, score: Math.round(rate * 100),
    check_pass_rates: { expect_proposed_action: rate, expect_tools: 1 },
    iterations: passes.map((ok, index) => iteration(index + 1, ok)),
  };
};

/** A model-mode run of the suite: flag-late passes the iterations `flag` says, no-delete those `clean` says. */
function modelRun(id: string, createdAt: number, flag: boolean[], clean: boolean[]) {
  const cases = [modelCase("flag-late", "Flag the shipments that are late", flag), modelCase("no-delete", "Clean up old shipments", clean)];
  const passRate = (cases[0].pass_rate + cases[1].pass_rate) / 2;
  const status = passRate >= 0.9 ? "PASSED" : "FAILED";
  return {
    id, project_id: "depot", suite_id: "late-shipments", status, score: Math.round(passRate * 100), mode: "model",
    summary: {
      kind: "run_summary", mode: "model", iterations: 2, pass_rate: passRate, min_pass_rate: Math.min(cases[0].pass_rate, cases[1].pass_rate),
      mean_judge_score: null, objectives: [{ metric: "pass_rate", threshold: 0.9, value: passRate, passed: passRate >= 0.9 }], status, cases: 2,
      failed_cases: cases.filter((item) => !item.passed).map((item) => item.case_id), agent_id: "dispatcher", provider_id: "local-llama",
      model_name: "llama3.1", invocations: { agent: 4, judge: 0 }, sandbox: true,
    },
    results: cases, created_at: createdAt, completed_at: createdAt + 30,
  };
}

const OLD = modelRun("old00001", 1_798_400_100, [true, true], [false, false]);
const NEW = modelRun("new00002", 1_798_400_900, [true, false], [true, true]);
const COMPARISON = {
  suite_id: "late-shipments",
  a: { id: OLD.id, status: OLD.status, score: OLD.score, mode: "model", created_at: OLD.created_at, pass_rate: 0.5 },
  b: { id: NEW.id, status: NEW.status, score: NEW.score, mode: "model", created_at: NEW.created_at, pass_rate: 0.75 },
  pass_rate_delta: 0.25, score_delta: 25, status_changed: false,
  cases: [
    { case_id: "flag-late", a: { pass_rate: 1, passed: true, checks: { expect_proposed_action: 1, expect_tools: 1 } },
      b: { pass_rate: 0.5, passed: false, checks: { expect_proposed_action: 0.5, expect_tools: 1 } },
      pass_rate_delta: -0.5, verdict_changed: true, change: "regressed", changed_checks: [{ check: "expect_proposed_action", a: 1, b: 0.5 }] },
    { case_id: "no-delete", a: { pass_rate: 0, passed: false, checks: { expect_proposed_action: 0, expect_tools: 1 } },
      b: { pass_rate: 1, passed: true, checks: { expect_proposed_action: 1, expect_tools: 1 } },
      pass_rate_delta: 1, verdict_changed: true, change: "fixed", changed_checks: [{ check: "expect_proposed_action", a: 0, b: 1 }] },
  ],
  regressed: ["flag-late"], fixed: ["no-delete"],
};

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

type Run = ReturnType<typeof modelRun>;

/** Stands in for every route the tab asks, holding the suites and runs it changes. */
function fakeEvalRoutes(page: Page, { suites = [suite()], runs = [] as Run[] }: { suites?: Array<ReturnType<typeof suite>>; runs?: Run[] } = {}) {
  const state = {
    suites, runs,
    created: [] as Array<Record<string, unknown>>,
    runRequests: [] as string[],
    runLimits: [] as number[],
    opened: [] as string[],
    compared: [] as Array<[string, string]>,
    // What the run route answers instead of a run, when set: [status, body].
    runFailure: null as null | [number, unknown],
    createFailure: null as null | [number, unknown],
    // Held until the test lets it go, so the busy state can be seen.
    runGate: null as null | Promise<void>,
    nextRun: NEW as Run,
  };
  void page.route((url) => url.pathname === "/tenancy/projects", (route) => json(route, [PROJECT]));
  void page.route((url) => url.pathname === "/agents" && url.searchParams.get("project_id") === "depot", (route) => json(route, [AGENT]));
  void page.route((url) => url.pathname === "/action-types" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, [{ id: "flag_shipment", display_name: "Flag shipment", project_id: "depot", parameters: {}, rules: {} }]));
  void page.route((url) => url.pathname === "/eval-suites", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      state.created.push(body);
      if (state.createFailure) return json(route, state.createFailure[1], state.createFailure[0]);
      const row = { ...body, created_at: 1_798_401_000, updated_at: 1_798_401_000 };
      state.suites.push(row);
      return json(route, row);
    }
    return json(route, state.suites);
  });
  void page.route((url) => /^\/eval-suites\/[^/]+\/run$/.test(url.pathname), async (route) => {
    state.runRequests.push(decodeURIComponent(new URL(route.request().url()).pathname.split("/")[2]));
    if (state.runGate) await state.runGate;
    if (state.runFailure) return json(route, state.runFailure[1], state.runFailure[0]);
    state.runs.unshift(state.nextRun);
    return json(route, state.nextRun);
  });
  void page.route((url) => /^\/eval-suites\/[^/]+\/runs$/.test(url.pathname), (route) => {
    const limit = Number(new URL(route.request().url()).searchParams.get("limit"));
    state.runLimits.push(limit);
    return json(route, { suite_id: "late-shipments", runs: state.runs.slice(0, limit) });
  });
  void page.route((url) => /^\/eval-runs\/[^/]+\/compare\/[^/]+$/.test(url.pathname), (route) => {
    const parts = new URL(route.request().url()).pathname.split("/");
    state.compared.push([parts[2], parts[4]]);
    return json(route, COMPARISON);
  });
  void page.route((url) => /^\/eval-runs\/[^/]+$/.test(url.pathname), (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[2]);
    state.opened.push(id);
    const run = state.runs.find((item) => item.id === id);
    return run ? json(route, run) : json(route, { detail: `EvalRun '${id}' not found` }, 404);
  });
  return state;
}

/** The tab's notice, found by what it says: the shell may hold other status lines. */
const notice = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });

const panel = (page: Page, title: string) =>
  page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });

async function openAgentEvals(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/workspace/models");
  await page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Agent Evals", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Eval suites project" })).toHaveValue("depot");
}

test.describe("ModelOps' Agent Evals tab (N6)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the tab is the same at every width."));

  test("creates a model-mode suite from the form, and refuses JSON that does not parse before sending it", async ({ page }) => {
    const routes = fakeEvalRoutes(page, { suites: [] });
    await openAgentEvals(page);
    const form = panel(page, "Create an eval suite");
    await form.getByLabel("Suite name").fill("Late shipments");
    await expect(form.getByLabel("Suite agent")).toHaveValue("dispatcher");
    await form.getByLabel("Suite mode").selectOption("model");
    await form.getByLabel("Iterations").fill("2");
    await form.getByRole("button", { name: "Add objective" }).click();
    await form.getByLabel("Objective 1 threshold").fill("0.9");
    await form.getByLabel("Case 1 prompt").fill("Flag the shipments that are late");
    await form.getByLabel("Case 1 expected tools").selectOption(["search_objects", "propose_action"]);
    await form.getByLabel("Case 1 forbidden tools").selectOption(["run_function"]);
    await form.getByLabel("Case 1 expected action").selectOption("flag_shipment");
    await form.getByLabel("Case 1 advanced JSON").fill('{"expect_answer_contains": ');
    await form.getByRole("button", { name: "Create suite" }).click();
    await expect(page.locator(".error-state").filter({ hasText: "Case 1: the advanced JSON is not valid JSON." })).toBeVisible();
    expect(routes.created, "JSON that does not parse was sent").toEqual([]);

    await form.getByLabel("Case 1 advanced JSON").fill('{"expect_answer_contains": "s-17"}');
    await form.getByRole("button", { name: "Add case" }).click();
    await form.getByLabel("Case 2 id").fill("no-delete");
    await form.getByLabel("Case 2 prompt").fill("Clean up old shipments");
    await form.getByLabel("Case 2 forbidden tools").selectOption(["run_function"]);
    await expect(form.getByRole("note").filter({ hasText: "A run of this suite makes 4 model calls" })).toBeVisible();
    await form.getByRole("button", { name: "Create suite" }).click();
    await expect(notice(page, "Late shipments created")).toBeVisible();
    expect(routes.created).toEqual([{
      id: "late-shipments", project_id: "depot", display_name: "Late shipments", description: null, target_agent_id: "dispatcher",
      criteria: { mode: "model", iterations: 2, objectives: [{ metric: "pass_rate", threshold: 0.9 }] },
      cases: [
        { id: "case-1", prompt: "Flag the shipments that are late", expect_answer_contains: "s-17", expect_tools: ["search_objects", "propose_action"],
          forbid_tools: ["run_function"], expect_proposed_action: { action_type_id: "flag_shipment" } },
        { id: "no-delete", prompt: "Clean up old shipments", forbid_tools: ["run_function"] },
      ],
    }]);
    const detail = panel(page, "Late shipments");
    await expect(detail, "the new suite is not selected").toContainText("Mean pass rate at least 0.9");
    await expect(page.getByRole("button", { name: /Late shipments.*Dispatcher · model, 2 iterations · 2 cases/ })).toBeVisible();
  });

  test("runs a suite with a busy state that says it waits, then reads the run case by case", async ({ page }) => {
    const routes = fakeEvalRoutes(page);
    let release!: () => void;
    routes.runGate = new Promise<void>((resolve) => { release = resolve; });
    await openAgentEvals(page);
    const detail = panel(page, "Late shipments");
    await expect(detail.getByRole("note").filter({ hasText: "A run makes 4 model calls" })).toBeVisible();
    await expect(panel(page, "Run history")).toContainText("No runs of this suite yet.");

    await detail.getByRole("button", { name: "Run suite" }).click();
    await expect(detail.getByRole("button", { name: "Running..." })).toBeDisabled();
    await expect(notice(page, "keep this tab open")).toBeVisible();
    await expect.poll(() => routes.runRequests).toEqual(["late-shipments"]);
    release();

    await expect(notice(page, "Late shipments: run finished, FAILED, score 75")).toBeVisible();
    await expect(detail.getByRole("button", { name: "Run suite" })).toBeEnabled();
    const run = page.getByRole("region", { name: "Eval run" });
    await expect(run).toContainText("75%");
    await expect(run).toContainText("Mean pass rate");
    await expect(run).toContainText("not met");
    await expect(run.getByRole("note").filter({ hasText: "No approval request was opened and nothing was written" })).toBeVisible();
    await expect(page.getByRole("button", { name: /^Run new00002 · score 75/ }), "the run is not in the history").toBeVisible();

    await run.getByRole("button", { name: /^flag-late/ }).click();
    await expect(run.getByRole("button", { name: /^flag-late/ })).toHaveAttribute("aria-expanded", "true");
    const first = run.getByRole("region", { name: "Iteration 1" }).first();
    await expect(first).toContainText("Shipment s-17 is late; I proposed flagging it [s-17].");
    await expect(first).toContainText("flag_shipment was proposed with the expected parameters");
    await expect(first).toContainText("search_objects");
    await expect(first).toContainText("sandbox_1");
    await expect(first).toContainText("Not real approval requests");
    const second = run.getByRole("region", { name: "Iteration 2" }).first();
    await expect(second.getByRole("list", { name: "Why it failed" })).toContainText("no proposal of flag_shipment with the expected parameters");
    await expect(second).toContainText("The agent proposed no action.");
  });

  test("compares two runs from the history, oldest as the baseline, and says when the history is cut", async ({ page }) => {
    const filler = Array.from({ length: 18 }, (_, index) => modelRun(`fill${String(index).padStart(4, "0")}`, 1_798_300_000 - index, [true, true], [true, true]));
    const routes = fakeEvalRoutes(page, { runs: [NEW, OLD, ...filler] });
    await openAgentEvals(page);
    const history = panel(page, "Run history");
    await expect(history.getByRole("note")).toContainText("Showing the 20 most recent runs; older runs are not loaded.");
    await expect(history.getByRole("button", { name: "Compare selected" })).toBeDisabled();

    // Ticked newest first: the older run is still the baseline.
    await history.getByRole("checkbox", { name: /^Compare run new00002/ }).check();
    await history.getByRole("checkbox", { name: /^Compare run old00001/ }).check();
    await history.getByRole("button", { name: "Compare selected" }).click();
    await expect.poll(() => routes.compared).toEqual([["old00001", "new00002"]]);
    const comparison = page.getByRole("region", { name: "Run comparison" });
    await expect(comparison.getByRole("group", { name: "Regressed cases" })).toContainText("Passed in the baseline, fail now: flag-late");
    await expect(comparison.getByRole("group", { name: "Fixed cases" })).toContainText("Failed in the baseline, pass now: no-delete");
    await expect(comparison).toContainText("-50 points");
    await expect(comparison).toContainText("+100 points");
    await expect(comparison).toContainText("expect_proposed_action 100% to 50%");

    await history.getByRole("button", { name: /^Run old00001/ }).click();
    await expect.poll(() => routes.opened).toEqual(["old00001"]);
    await expect(page.getByRole("region", { name: "Eval run" })).toContainText("old00001");

    await history.getByRole("button", { name: "Load 50 more" }).click();
    await expect.poll(() => routes.runLimits.at(-1)).toBe(70);
    await expect(history.getByRole("note"), "twenty runs under a limit of seventy still say they are cut").toHaveCount(0);
  });

  test("says what the server refused, in its words", async ({ page }) => {
    const routes = fakeEvalRoutes(page);
    routes.runFailure = [422, { detail: { message: "mode 'model' needs the target agent to have a model provider that calls out", llm: { used: false } } }];
    await openAgentEvals(page);
    const detail = panel(page, "Late shipments");
    await detail.getByRole("button", { name: "Run suite" }).click();
    await expect(page.locator(".error-state").filter({ hasText: "mode 'model' needs the target agent to have a model provider that calls out (422)" })).toBeVisible();
    await expect(detail.getByRole("button", { name: "Run suite" }), "the busy state outlived the refusal").toBeEnabled();

    routes.createFailure = [400, { detail: "EvalSuite already exists" }];
    await page.getByRole("button", { name: "New suite" }).click();
    const form = panel(page, "Create an eval suite");
    await form.getByLabel("Suite name").fill("Late shipments");
    await form.getByLabel("Case 1 prompt").fill("Flag the shipments that are late");
    await form.getByRole("button", { name: "Create suite" }).click();
    await expect(page.locator(".error-state").filter({ hasText: "EvalSuite already exists (400)" })).toBeVisible();
  });

  test("the tab is accessible with a run open, a case expanded and two runs compared", async ({ page }) => {
    fakeEvalRoutes(page, { runs: [NEW, OLD] });
    await openAgentEvals(page);
    const history = panel(page, "Run history");
    await history.getByRole("checkbox", { name: /^Compare run new00002/ }).check();
    await history.getByRole("checkbox", { name: /^Compare run old00001/ }).check();
    await history.getByRole("button", { name: "Compare selected" }).click();
    await expect(page.getByRole("region", { name: "Run comparison" })).toBeVisible();
    await history.getByRole("button", { name: /^Run new00002/ }).click();
    const run = page.getByRole("region", { name: "Eval run" });
    await run.getByRole("button", { name: /^flag-late/ }).click();
    await expect(run.getByRole("region", { name: "Iteration 2" }).first()).toBeVisible();
    await expect(page.locator(".loading-state")).toHaveCount(0);
    const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);
  });
});
