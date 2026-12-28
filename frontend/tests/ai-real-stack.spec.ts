import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

/**
 * The Assist chat, the Language Models tab and the Agent Evals tab against the real stack (N7 of
 * PLAN_EVALS_ROUND_2026-12-28), and an answer's thumbs up and trace (G5). Nothing here is stood in for: the backend the config starts answers
 * every request, and the agent's model is a `scripted` provider (oms/scripted_model.py), which answers
 * from rules in its configuration and calls nothing. Its rules: a question's first round calls
 * `search_objects`, whose result it answers with a citation of the hot pump; a question with MARKER
 * in it proposes the pump's inspection instead, which opens an approval request that this test leaves
 * undecided.
 *
 * Everything is made in a project of its own, with a suffix new to each attempt, so the test is
 * independent of other specs and of its own retry. Its display name sorts last, so a screen that opens
 * on the first project still opens on the one it opened on before. Afterwards the provider stops being
 * the agent default and the approval request is rejected, so the agent is no longer offered in AIP Assist
 * to the specs that run after this one (a scripted provider cannot be disabled through PATCH, which asks
 * every provider but a deterministic one for a base URL).
 *
 * With AI_SCREENSHOT_DIR set, a full-page screenshot of each step is saved there as 01-..., 02-...
 */

const MARKER = "INSPECTPLEASE";
const SHOTS = process.env.AI_SCREENSHOT_DIR || "";

interface Fixture {
  suffix: string;
  project: string;
  projectName: string;
  type: string;
  action: string;
  provider: string;
  providerName: string;
  agent: string;
  agentName: string;
  suite: string;
  suiteName: string;
  hot: string;
}

function fixtureNames(): Fixture {
  const suffix = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  return {
    suffix,
    project: `ai_real_stack_${suffix}`,
    projectName: `zz AI real stack ${suffix}`,
    type: `ai_stack_pump_${suffix}`,
    action: `ai_stack_inspect_${suffix}`,
    provider: `ai_stack_scripted_${suffix}`,
    providerName: `Scripted model ${suffix}`,
    agent: `ai_stack_agent_${suffix}`,
    agentName: `Pump analyst ${suffix}`,
    suite: `ai_stack_suite_${suffix}`,
    suiteName: `Hot pumps ${suffix}`,
    hot: `pump-${suffix}-1`,
  };
}

/** One API call that must answer `status`; it says which call failed and what the server said. */
async function call(request: APIRequestContext, method: "post" | "put" | "get", url: string, data: unknown, status: number) {
  const response = method === "get" ? await request.get(url) : await request[method](url, { data });
  const text = await response.text();
  expect(response.status(), `${method.toUpperCase()} ${url} answered ${response.status()}: ${text.slice(0, 800)}`).toBe(status);
  return text ? JSON.parse(text) : null;
}

/** The project, a pump type with three pumps (one hot), an action the agent may propose, the scripted
 * provider as the project's agent default, a model agent that names no provider (so it asks the default),
 * and a model-mode eval suite of two iterations against it. */
async function buildFixture(request: APIRequestContext, names: Fixture) {
  const org = `ai-real-stack-org-${names.suffix}`;
  await call(request, "post", "/tenancy/organizations", { id: org, display_name: `AI real stack ${names.suffix}` }, 201);
  await call(request, "post", "/tenancy/projects", { id: names.project, organization_id: org, display_name: names.projectName }, 201);
  await call(request, "post", "/object-types", { id: names.type, display_name: "Pump", project_id: names.project,
    properties: { name: { type: "string" }, status: { type: "string" } } }, 200);
  for (const index of [0, 1, 2]) {
    await call(request, "post", "/objects", { id: `pump-${names.suffix}-${index}`, project_id: names.project, object_type_id: names.type,
      properties: { name: `Pump ${index}`, status: index === 1 ? "hot" : "normal" } }, 200);
  }
  await call(request, "post", "/action-types", { id: names.action, display_name: "Inspect pump", project_id: names.project,
    parameters: { pump_id: { type: "string", required: true } },
    rules: { object_mutations: [{ object_type_id: names.type, object_id: "$pump_id", set: { status: "inspect" } }] } }, 200);
  // The first rule that matches answers; the question stays the last user message for the whole tool loop,
  // so the rules on the last tool come before the one on the question.
  const script = [
    { match: { last_tool_name: "propose_action" }, reply: { content: `I proposed an inspection of ${names.hot} [${names.hot}]; it waits for approval.` } },
    { match: { last_tool_name: "search_objects" }, reply: { content: `${names.hot} is the pump running hot [${names.hot}].` } },
    { match: { round: 0, last_user_contains: MARKER }, reply: { tool_calls: [{ name: "propose_action",
      arguments: { action_type_id: names.action, parameters: { pump_id: names.hot }, reason: "It runs hot" } }] } },
    { match: { round: 0 }, reply: { tool_calls: [{ name: "search_objects", arguments: { object_type_id: names.type, filters: { status: "hot" } } }] } },
  ];
  // A scripted provider calls nothing, and the screens still offer its agents: they go by the server's
  // `answers_as_model`, not by external calls being on.
  await call(request, "post", "/models/gateway/providers", { id: names.provider, project_id: names.project, display_name: names.providerName,
    provider_type: "scripted", configuration: { default_model: "scripted-model", script } }, 201);
  const made = await call(request, "post", `/models/gateway/providers/${names.provider}/agent-default`, { enabled: true }, 200);
  expect(made.provider.configuration.agent_default, "the provider did not become the agent default").toBe(true);
  await call(request, "post", "/agents", { id: names.agent, display_name: names.agentName, project_id: names.project,
    allowed_object_types: [names.type], allowed_actions: [names.action] }, 200);
  await call(request, "put", `/aip/agents/${names.agent}/tools`, { tools: [], retrieval: { ontology: [names.type] } }, 200);
  await call(request, "post", "/eval-suites", { id: names.suite, project_id: names.project, display_name: names.suiteName,
    target_agent_id: names.agent, criteria: { mode: "model", iterations: 2 },
    cases: [{ id: "finds-hot", prompt: "Which pump runs hot?", expect_tools: ["search_objects"] }] }, 200);
}

/** Leaves nothing offered or waiting: the default cleared, the open approval requests rejected. */
async function tidy(request: APIRequestContext, names: Fixture) {
  const pending = await request.get(`/approvals?project_id=${encodeURIComponent(names.project)}&status=PENDING&limit=100`);
  if (pending.ok()) {
    for (const row of ((await pending.json()).approvals ?? []) as Array<{ id: string }>) {
      await request.post(`/approvals/${encodeURIComponent(row.id)}/decision`, { data: { actor: "playwright-cleanup", decision: "REJECTED", reason: "test cleanup" } });
    }
  }
  await request.post(`/models/gateway/providers/${names.provider}/agent-default`, { data: { enabled: false } });
}

let shotCount = 0;
/** A full-page screenshot, only when AI_SCREENSHOT_DIR is set. */
async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  shotCount += 1;
  await page.screenshot({ path: join(SHOTS, `${String(shotCount).padStart(2, "0")}-${name}.png`), fullPage: true });
}

const panel = (page: Page, title: string) =>
  page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });

/** One row of a key-value grid, by its exact label (underscores shown as spaces). */
const kvRow = (scope: Locator, label: string) =>
  scope.locator(".kv-grid > div").filter({ has: scope.page().locator("dt").getByText(label, { exact: true }) });

async function openModelOpsTab(page: Page, tab: "Language Models" | "Agent Evals", picker: string, loading: string, project: string) {
  await page.goto("/workspace/models");
  await page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: tab, exact: true }).click();
  // The first load picks the first project; choosing before it is done could be undone by it.
  await expect(page.getByText(loading)).toHaveCount(0, { timeout: 20_000 });
  await page.getByRole("combobox", { name: picker }).selectOption(project);
  await expect(page.getByRole("combobox", { name: picker })).toHaveValue(project);
  await expect(page.getByText(loading)).toHaveCount(0, { timeout: 20_000 });
}

test.describe("AI screens against the real backend and a scripted model (N7)", () => {
  let names: Fixture | null = null;

  test.beforeEach(({}, testInfo) => {
    names = null;
    test.skip(testInfo.project.name !== "desktop-1280", "One project: it builds its own fixture, and the screens are the same at every width.");
  });

  test.afterEach(async ({ request }) => {
    if (names) await tidy(request, names);
  });

  test("Assist answers through the agent with a citation and a proposal; ModelOps lists the provider and runs its eval suite to PASSED", async ({ page, request }) => {
    test.setTimeout(180_000);
    shotCount = 0;
    const fx = fixtureNames();
    names = fx;
    await buildFixture(request, fx);
    await page.setViewportSize({ width: 1280, height: 900 });

    // --- AIP Assist, chat mode ------------------------------------------------------------------
    await page.goto("/workspace/decision");
    await page.locator(".shell-assist-row").click();
    const dialog = page.getByRole("dialog", { name: "AIP Assist" });
    await expect(dialog).toBeVisible();
    const picker = dialog.getByRole("combobox", { name: "Answer with" });
    await expect(picker, "the agent on the scripted default provider is not offered").toBeVisible({ timeout: 20_000 });
    await picker.selectOption(fx.agent);
    await expect(dialog.locator(".assist-source")).toHaveText(
      `Answers come from scripted-model through ${fx.providerName}, using this project's ontology tools; actions need approval`);

    const field = dialog.getByRole("textbox", { name: `Message to ${fx.agentName}` });
    await field.fill("Which pump runs hot?");
    await dialog.getByRole("button", { name: "Send", exact: true }).click();
    const log = dialog.getByRole("log", { name: `Conversation with ${fx.agentName}` });
    await expect(log, "the scripted answer did not arrive").toContainText(`${fx.hot} is the pump running hot [${fx.hot}].`, { timeout: 30_000 });
    await expect(log, "the answer says the model was not asked").not.toContainText("The model was not asked");
    const sources = log.getByRole("list", { name: "Sources" }).first();
    const cited = sources.getByRole("link", { name: `Object ${fx.hot}`, exact: true });
    await expect(cited, "the cited object is not a link to it").toHaveAttribute("href",
      `/workspace/object-explorer?type=${encodeURIComponent(fx.type)}&object=${encodeURIComponent(fx.hot)}`);
    await expect(sources.getByRole("link", { name: `Object type ${fx.type}`, exact: true })).toBeVisible();
    // G5: the answer takes a thumbs up, which the server keeps for its run.
    const firstRating = log.getByRole("group", { name: `Rate this answer of ${fx.agentName}` }).first();
    await firstRating.getByRole("button", { name: "Thumbs up", exact: true }).click();
    await expect(firstRating.getByRole("button", { name: "Thumbs up", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(firstRating.getByRole("status")).toHaveText("Thumbs up saved.");
    await shot(page, "assist-answer");

    await field.fill(`${MARKER} the hot pump`);
    await field.press("Enter");
    const card = log.getByRole("region", { name: `Proposed action ${fx.action}` });
    await expect(card, "the proposal did not arrive").toBeVisible({ timeout: 30_000 });
    await expect(log).toContainText(`I proposed an inspection of ${fx.hot}`);
    await expect(card.getByLabel(`Parameters of ${fx.action}`)).toContainText(`"pump_id": "${fx.hot}"`);
    await expect(card.getByRole("button", { name: "Approve", exact: true }), "the proposal offers no Approve").toBeVisible({ timeout: 15_000 });
    await expect(card.getByRole("button", { name: "Reject", exact: true })).toBeVisible();
    await expect(card).toContainText("Waiting for approval. Nothing has changed.");
    await expect(log.getByRole("link", { name: /^Approval request / })).toHaveAttribute("href", "/workspace/ops?tab=approvals");
    await shot(page, "assist-proposal");
    // Not approved: the pump is as it was.
    const pump = await call(request, "get", `/objects/${fx.type}/${fx.hot}`, null, 200);
    expect(pump.properties.status, "a proposal changed the object").toBe("hot");

    // G5: the first answer's Trace opens ModelOps' Agents tab on its run: the search it made, its answer
    // and the thumbs up given above. Assist closes, as it does when a citation is followed.
    await firstRating.getByRole("button", { name: "Trace", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    const tracePanel = page.getByRole("region", { name: "Run trace" });
    await expect(tracePanel.getByRole("list", { name: "Steps" }), "the answer's trace did not open").toBeVisible({ timeout: 20_000 });
    await expect(tracePanel.getByRole("listitem", { name: /: Tool call: search_objects$/ }).first()).toContainText(fx.hot);
    await expect(tracePanel.getByRole("listitem", { name: /: Answer$/ })).toContainText(`${fx.hot} is the pump running hot`);
    await expect(kvRow(tracePanel, "version")).toContainText(/version \d+/);
    await expect(tracePanel.getByRole("group", { name: "Your feedback on this run" })).toContainText("Your rating: thumbs up.");
    await shot(page, "assist-trace");

    // --- ModelOps: Language Models ----------------------------------------------------------------
    await openModelOpsTab(page, "Language Models", "Model providers project", "Loading language model providers...", fx.project);
    await expect(page.getByRole("button", { name: new RegExp(`${fx.providerName} · agent default`) }),
      "the provider is not listed as the agent default").toBeVisible();
    const detail = panel(page, fx.providerName);
    await expect(kvRow(detail, "type")).toContainText("scripted");
    await expect(kvRow(detail, "default model")).toContainText("scripted-model");
    await expect(kvRow(detail, "agent default")).toContainText("yes");
    await expect(detail.getByRole("button", { name: "Clear agent default" })).toBeVisible();
    // The agent the eval runs against is on the same tab's agent list, with what it may propose.
    const agents = panel(page, "Model agents");
    await expect(agents).toContainText(fx.agentName);
    await expect(agents).toContainText(fx.action);
    await shot(page, "language-models");

    // --- ModelOps: Agent Evals ----------------------------------------------------------------------
    await openModelOpsTab(page, "Agent Evals", "Eval suites project", "Loading eval suites...", fx.project);
    await expect(page.getByRole("button", { name: new RegExp(`${fx.suiteName}.*model, 2 iterations · 1 case`) })).toBeVisible();
    const suite = panel(page, fx.suiteName);
    await expect(suite.getByRole("note").filter({ hasText: "A run makes 2 model calls" })).toBeVisible();
    await suite.getByRole("button", { name: "Run suite" }).click();
    const run = page.getByRole("region", { name: "Eval run" });
    await expect(run, "the run did not finish").toBeVisible({ timeout: 60_000 });
    await expect(page.getByRole("status").filter({ hasText: `${fx.suiteName}: run finished, PASSED, score 100` })).toBeVisible();
    await expect(run.locator(".panel-header .badge")).toHaveText("PASSED");
    await expect(kvRow(run, "pass rate")).toContainText("100%");
    await expect(kvRow(run, "model")).toContainText(`${fx.provider} · scripted-model`);
    await expect(kvRow(run, "model calls")).toContainText("2 agent, 0 judge");
    const kase = run.getByRole("button", { name: /^finds-hot/ });
    await expect(kase).toContainText("PASSED");
    await kase.click();
    const first = run.getByRole("region", { name: "Iteration 1" }).first();
    await expect(first).toContainText(`${fx.hot} is the pump running hot`);
    await expect(first).toContainText("search_objects");
    await shot(page, "eval-run");

    // A second run, and the two compared.
    await suite.getByRole("button", { name: "Run suite" }).click();
    await expect(suite.getByRole("button", { name: "Run suite" })).toBeEnabled({ timeout: 60_000 });
    const history = panel(page, "Run history");
    const ticks = history.getByRole("checkbox", { name: /^Compare run / });
    await expect(ticks).toHaveCount(2, { timeout: 60_000 });
    await ticks.nth(0).check();
    await ticks.nth(1).check();
    await history.getByRole("button", { name: "Compare selected" }).click();
    const comparison = page.getByRole("region", { name: "Run comparison" });
    await expect(comparison).toBeVisible();
    await expect(kvRow(comparison, "pass rate")).toContainText("100% to 100%");
    await shot(page, "eval-compare");
  });
});
