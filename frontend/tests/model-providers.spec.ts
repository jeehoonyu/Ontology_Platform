import { expect, test, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * ModelOps' Language Models tab (N6 of PLAN_EVALS_ROUND_2026-12-28): a project's model gateway providers,
 * created, edited, disabled and tested without calling the API by hand, the project's agent default, the
 * provider's recent gateway runs, and a model agent created on one of them. The secret is shown by its
 * variable's name only. Every route the tab asks is stood in for, and what it sent is kept.
 */

const PROJECT = { id: "depot", organization_id: "org", display_name: "Depot", permissions: ["view", "edit", "execute", "administer"] };
const CATALOG = { provider_types: ["deterministic", "openai_compatible", "local_http"], default_provider_type: "deterministic" };

type Provider = {
  id: string; project_id: string; display_name: string; provider_type: string; base_url: string | null;
  secret_ref: string | null; secret_configured: boolean; allowed_models: string[]; policy: Record<string, unknown>;
  configuration: Record<string, unknown>; status: string; created_at: number; updated_at: number;
};

const llama = (): Provider => ({
  id: "local-llama", project_id: "depot", display_name: "Local Llama", provider_type: "openai_compatible",
  base_url: "http://localhost:11434/v1", secret_ref: "OLLAMA_KEY", secret_configured: true, allowed_models: ["llama3.1"],
  policy: {}, configuration: { external_calls_enabled: true, default_model: "llama3.1" }, status: "ACTIVE", created_at: 1, updated_at: 1,
});
const run = (id: string, status: string, error: string | null = null) => ({
  id, project_id: "depot", provider_id: "local-llama", model_name: "llama3.1", status, request_hash: "h", idempotency_key: null,
  input_summary: { message_count: 1 }, output: status === "SUCCEEDED" ? { content: "ready" } : {}, usage: {}, policy_decision: {},
  trace: [], evidence: [], error, created_by: "local-admin", created_at: 1_798_400_000, completed_at: 1_798_400_001,
});

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

/** Stands in for every route the tab asks, holding the providers and agents it changes. */
function fakeModelRoutes(page: Page, { providers = [llama()], runs = [run("run_1", "SUCCEEDED")] }: { providers?: Provider[]; runs?: ReturnType<typeof run>[] } = {}) {
  const state = {
    providers, runs,
    created: [] as Array<Record<string, unknown>>,
    patches: [] as Array<{ id: string; body: Record<string, unknown> }>,
    defaults: [] as Array<{ id: string; enabled: boolean }>,
    infers: [] as Array<Record<string, unknown>>,
    runLimits: [] as number[],
    agents: [] as Array<Record<string, unknown>>,
    toolConfigs: [] as Array<{ id: string; body: Record<string, unknown> }>,
    inferAnswer: null as null | { status: number; body: unknown },
  };
  void page.route((url) => url.pathname === "/tenancy/projects", (route) => json(route, [PROJECT]));
  void page.route((url) => url.pathname === "/models/gateway/catalog", (route) => json(route, CATALOG));
  void page.route((url) => url.pathname === "/models/gateway/providers", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      state.created.push(body);
      const row: Provider = { ...llama(), ...body, id: body.id || "model_provider_new", secret_configured: false, status: "ACTIVE" };
      state.providers.push(row);
      return json(route, row, 201);
    }
    return json(route, { providers: state.providers });
  });
  void page.route((url) => /^\/models\/gateway\/providers\/[^/]+$/.test(url.pathname), (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop() || "");
    const body = route.request().postDataJSON();
    state.patches.push({ id, body });
    const index = state.providers.findIndex((row) => row.id === id);
    state.providers[index] = { ...state.providers[index], ...body };
    return json(route, state.providers[index]);
  });
  void page.route((url) => /^\/models\/gateway\/providers\/[^/]+\/agent-default$/.test(url.pathname), (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[4]);
    const { enabled } = route.request().postDataJSON();
    state.defaults.push({ id, enabled });
    const cleared: string[] = [];
    state.providers = state.providers.map((row) => {
      if (row.id === id) return { ...row, configuration: { ...row.configuration, agent_default: enabled || undefined } };
      if (enabled && row.configuration.agent_default) { cleared.push(row.id); return { ...row, configuration: { ...row.configuration, agent_default: undefined } }; }
      return row;
    });
    const provider = state.providers.find((row) => row.id === id)!;
    return json(route, { provider, cleared, calls_out: provider.configuration.external_calls_enabled === true });
  });
  void page.route((url) => url.pathname === "/models/gateway/infer", (route) => {
    state.infers.push(route.request().postDataJSON());
    if (state.inferAnswer) return json(route, state.inferAnswer.body, state.inferAnswer.status);
    const made = run(`run_${state.runs.length + 1}`, "SUCCEEDED");
    state.runs.unshift(made);
    return json(route, { ...made, cached: false });
  });
  void page.route((url) => url.pathname === "/models/gateway/runs", (route) => {
    const limit = Number(new URL(route.request().url()).searchParams.get("limit"));
    state.runLimits.push(limit);
    return json(route, { runs: state.runs.slice(0, limit) });
  });
  void page.route((url) => url.pathname === "/agents" && (url.searchParams.get("project_id") === "depot" || !url.search), (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      state.agents.push(body);
      return json(route, { ...body, created_at: 1, updated_at: 1 });
    }
    return json(route, state.agents);
  });
  void page.route((url) => /^\/aip\/agents\/[^/]+\/tools$/.test(url.pathname), (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[3]);
    const body = route.request().postDataJSON();
    state.toolConfigs.push({ id, body });
    return json(route, { agent_id: id, created_at: 1, updated_at: 1, ...body });
  });
  void page.route((url) => url.pathname === "/object-types" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, [{ id: "shipment", display_name: "Shipment", project_id: "depot", properties: {} }]));
  void page.route((url) => url.pathname === "/action-types" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, [{ id: "flag_shipment", display_name: "Flag shipment", project_id: "depot", parameters: {}, rules: {} }]));
  return state;
}

/** The tab's notice, found by what it says: the shell may hold other status lines. */
const notice = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });

const panel = (page: Page, title: string) =>
  page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });

async function openLanguageModels(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/workspace/models");
  await page.getByRole("navigation", { name: "ModelOps lifecycle" }).getByRole("button", { name: "Language Models", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Model providers project" })).toHaveValue("depot");
}

test.describe("ModelOps' Language Models tab (N6)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the tab is the same at every width."));

  test("lists a project's providers, shows the secret by its variable's name, and creates one", async ({ page }) => {
    const routes = fakeModelRoutes(page);
    await openLanguageModels(page);
    const detail = panel(page, "Local Llama");
    await expect(detail, "the provider's secret is not shown by its variable").toContainText("OLLAMA_KEY (set on the server)");
    await expect(detail).toContainText("openai_compatible");

    await page.getByRole("button", { name: "New provider", exact: true }).click();
    const form = panel(page, "Add a provider");
    await form.getByLabel("Provider type").selectOption("openai_compatible");
    await form.getByLabel("Provider name").fill("Hosted model");
    await form.getByLabel("Base URL").fill("https://models.example.com/v1");
    // A value pasted where the variable's name goes is refused before it is sent.
    await form.getByLabel("Secret environment variable").fill("sk-abc 123");
    await form.getByRole("button", { name: "Create provider" }).click();
    await expect(page.locator(".error-state")).toContainText("not its value");
    expect(routes.created, "a secret value was sent").toEqual([]);

    await form.getByLabel("Secret environment variable").fill("HOSTED_KEY");
    await form.getByLabel("Allowed models").fill("small-1, small-2");
    await form.getByLabel("Default model").fill("small-1");
    await form.getByLabel("External calls").selectOption("on");
    await form.getByLabel("Additional configuration").fill('{"max_rounds": 3}');
    await form.getByRole("button", { name: "Create provider" }).click();
    await expect(notice(page, "Hosted model created")).toBeVisible();
    expect(routes.created).toEqual([{
      project_id: "depot", display_name: "Hosted model", provider_type: "openai_compatible", base_url: "https://models.example.com/v1",
      secret_ref: "HOSTED_KEY", allowed_models: ["small-1", "small-2"], policy: {},
      configuration: { max_rounds: 3, external_calls_enabled: true, default_model: "small-1" },
    }]);
    await expect(panel(page, "Hosted model"), "the new provider is not selected").toContainText("HOSTED_KEY (not set on the server)");
  });

  test("edits and disables a provider, makes it the agent default, and says what the server refused", async ({ page }) => {
    const routes = fakeModelRoutes(page);
    await openLanguageModels(page);
    const detail = panel(page, "Local Llama");
    await detail.getByRole("button", { name: "Edit", exact: true }).click();
    const form = panel(page, "Edit Local Llama");
    await expect(form.getByLabel("Provider type"), "an edit offers to change the type").not.toBeEditable();
    await form.getByLabel("Provider name").fill("Llama on the laptop");
    await form.getByLabel("Sensitive values").selectOption("sent");
    await form.getByRole("button", { name: "Save changes" }).click();
    await expect(notice(page, "Llama on the laptop saved")).toBeVisible();
    expect(routes.patches[0]).toMatchObject({ id: "local-llama", body: {
      display_name: "Llama on the laptop", secret_ref: "OLLAMA_KEY", policy: { allow_sensitive_context: true },
      configuration: { external_calls_enabled: true, default_model: "llama3.1" } } });
    expect(routes.patches[0].body.configuration, "the form sent agent_default, which only its own route sets").not.toHaveProperty("agent_default");

    const edited = panel(page, "Llama on the laptop");
    await edited.getByRole("button", { name: "Make agent default" }).click();
    await expect(notice(page, "Llama on the laptop is now the agent default")).toBeVisible();
    expect(routes.defaults).toEqual([{ id: "local-llama", enabled: true }]);
    await expect(edited.getByRole("button", { name: "Clear agent default" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Llama on the laptop · agent default/ })).toBeVisible();

    await edited.getByRole("button", { name: "Disable", exact: true }).click();
    await expect(notice(page, "Llama on the laptop disabled")).toBeVisible();
    expect(routes.patches[1]).toEqual({ id: "local-llama", body: { status: "DISABLED" } });
    await expect(edited.getByText("DISABLED", { exact: true })).toBeVisible();

    // A refusal the form cannot foresee is shown in the server's own words.
    await page.route((url) => url.pathname === "/models/gateway/providers/local-llama", (route) =>
      json(route, { detail: "Model gateway URL must use http or https" }, 422));
    await edited.getByRole("button", { name: "Edit", exact: true }).click();
    const again = panel(page, "Edit Llama on the laptop");
    await again.getByLabel("Base URL").fill("ftp://models.example.com");
    await again.getByRole("button", { name: "Save changes" }).click();
    await expect(page.locator(".error-state")).toContainText("Model gateway URL must use http or https (422)");
    // An empty URL never reaches the server: this type calls one.
    await again.getByLabel("Base URL").fill("");
    await again.getByRole("button", { name: "Save changes" }).click();
    await expect(page.locator(".error-state")).toContainText("This type calls a URL: enter its base URL.");
  });

  test("a test request goes through the gateway and lands in the provider's recent runs, which say when they are cut", async ({ page }) => {
    const many = Array.from({ length: 10 }, (_, index) => run(`old_${index}`, index === 0 ? "FAILED" : "SUCCEEDED", index === 0 ? "timed out" : null));
    const routes = fakeModelRoutes(page, { runs: many });
    await openLanguageModels(page);
    const runs = panel(page, "Recent gateway runs");
    await expect(runs.getByRole("note"), "ten runs loaded with a limit of ten do not say there may be more")
      .toContainText("Showing the 10 most recent runs; older runs are not loaded.");
    await expect(runs).toContainText("timed out");

    const tester = panel(page, "Test request");
    await tester.getByLabel("Test prompt").fill("Say ready.");
    await tester.getByRole("button", { name: "Send test request" }).click();
    await expect(tester.getByRole("region", { name: "Test result" })).toContainText("ready");
    expect(routes.infers[0]).toEqual({ project_id: "depot", provider_id: "local-llama", model_name: "llama3.1",
                                       messages: [{ role: "user", content: "Say ready." }] });
    await runs.getByRole("button", { name: "Load 50 more" }).click();
    await expect.poll(() => routes.runLimits.at(-1)).toBe(60);
    await expect(runs.getByRole("note"), "eleven runs under a limit of sixty still say they are cut").toHaveCount(0);

    routes.inferAnswer = { status: 403, body: { detail: { message: "Model gateway policy denied inference", run_id: "r",
                                                          policy_decision: { reasons: ["Provider is not active"] } } } };
    await tester.getByRole("button", { name: "Send test request" }).click();
    await expect(tester.getByRole("region", { name: "Test result" })).toContainText("Model gateway policy denied inference: Provider is not active (403)");
  });

  test("creates a model agent on a provider, with the types it reads and the actions it may propose", async ({ page }) => {
    const routes = fakeModelRoutes(page);
    await openLanguageModels(page);
    const form = panel(page, "Create a model agent");
    await form.getByLabel("Agent name").fill("Depot analyst");
    await form.getByLabel("Agent provider").selectOption("local-llama");
    await form.getByLabel("Agent system prompt").fill("You help the depot team.");
    await form.getByLabel("Agent object types").selectOption(["shipment"]);
    await form.getByLabel("Agent actions").selectOption(["flag_shipment"]);
    await form.getByRole("button", { name: "Create agent" }).click();
    await expect(notice(page, "Depot analyst created; it answers through Local Llama")).toBeVisible();
    expect(routes.agents).toEqual([{ id: "depot_analyst", display_name: "Depot analyst", project_id: "depot", system_prompt: "You help the depot team.",
                                     allowed_object_types: ["shipment"], allowed_actions: ["flag_shipment"], approval_required: true }]);
    expect(routes.toolConfigs).toEqual([{ id: "depot_analyst", body: { tools: [], retrieval: {}, model_provider_id: "local-llama", model_name: null } }]);
    await expect(panel(page, "Model agents")).toContainText("depot_analyst");
  });

  test("the tab is accessible with a provider open", async ({ page }) => {
    fakeModelRoutes(page);
    await openLanguageModels(page);
    await expect(panel(page, "Local Llama")).toBeVisible();
    await expect(page.locator(".loading-state")).toHaveCount(0);
    const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);
  });
});
