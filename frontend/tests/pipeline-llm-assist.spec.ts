import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Pipeline Builder's LLM Assist node asks a model gateway provider (H3 of PLAN_EVALS_ROUND_2026-12-28).
 * Its node form now offers `provider_id` and `model` as pickers, because the server's configuration
 * schema declares them (`widget: "model_provider"` and `"model_name"`): the pipeline's project's
 * active providers that answer as a model, or none (the deterministic stand-in), and the chosen
 * provider's allowed models, or free text when it allows any. The preview pane says what the node's
 * `llm` step did.
 *
 * The pipeline is made and saved through the real API, so the saved configuration is read back from
 * the server. The providers list and the node's preview are stood in for: the first so no provider
 * has to exist, the second so no model is called.
 */

type Provider = {
  id: string; project_id: string; display_name: string; provider_type: string; allowed_models: string[];
  configuration: Record<string, unknown>; status: string; answers_as_model: boolean;
};

const provider = (id: string, display_name: string, changes: Partial<Provider> = {}): Provider => ({
  id, project_id: "default", display_name, provider_type: "openai_compatible", allowed_models: [],
  configuration: { external_calls_enabled: true }, status: "ACTIVE", answers_as_model: true, ...changes,
});

const PROVIDERS: Provider[] = [
  provider("local-llama", "Local Llama", { allowed_models: ["llama3.1", "qwen2.5"], configuration: { external_calls_enabled: true, default_model: "llama3.1" } }),
  provider("hosted-any", "Hosted (any model)"),
  provider("quiet", "Calls off", { configuration: { external_calls_enabled: false }, answers_as_model: false }),
  provider("retired", "Retired", { status: "DISABLED", answers_as_model: false }),
];

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

/** The `llm` step summary the server adds: the stand-in's until the node names a provider. */
function llmStep(config: Record<string, unknown> | null) {
  if (!config?.provider_id) {
    return { mode: "deterministic", note: "deterministic stand-in: no model is called (set provider_id to ask a model gateway provider)" };
  }
  return { mode: "provider", provider_id: config.provider_id, model_name: config.model, max_rows: 2,
           calls: 2, succeeded: 1, failed: 1, not_sent: 1, gateway_run_ids: ["run_1", "run_2"] };
}

async function openLlmPipeline(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  const suffix = `${Date.now()}${Math.floor(Math.random() * 1000)}`;
  const id = `llm_assist_${suffix}`;
  const name = `LLM Assist fixture ${suffix}`;
  const created = await page.request.post("/pipeline-builder/graphs", { data: {
    id, display_name: name,
    nodes: [{ id: "llm", type: "llm_assist", label: "Summarize", position: { x: 80, y: 80 },
              config: { source_fields: ["name"], prompt: "Summarize {name}", target_field: "summary", max_rows: 2 } }],
    edges: [],
  } });
  expect(created.ok(), `the fixture pipeline was not created: ${created.status()}`).toBeTruthy();

  const asked: string[] = [];
  let saved: Record<string, unknown> | null = null;
  await page.route((url) => url.pathname === "/models/gateway/providers", (route) => {
    asked.push(new URL(route.request().url()).searchParams.get("project_id") || "");
    return json(route, { providers: PROVIDERS });
  });
  await page.route((url) => url.pathname === `/pipeline-builder/graphs/${id}/nodes/llm`, async (route) => {
    if (route.request().method() === "PATCH") saved = route.request().postDataJSON().config;
    await route.continue();
  });
  await page.route((url) => url.pathname === `/pipeline-builder/graphs/${id}/nodes/llm/preview`, (route) => json(route, {
    graph_id: id, node_id: "llm", status: "PREVIEW_READY", row_count: 3,
    rows: [{ name: "a", summary: "short" }, { name: "b", summary: null }, { name: "c", summary: null }],
    schema: { fields: [] }, columns: [],
    lineage: { steps: [{ node_id: "llm", type: "llm_assist", records_in: 3, records_out: 3, llm: llmStep(saved) }] },
    metrics: {},
  }));

  await page.goto("/workspace/pipeline");
  await page.getByRole("button", { name: "Reset panes" }).click();
  const outputs = page.getByRole("button", { name: "Pane actions for Outputs" });
  const row = page.locator(".output-rail .resource-row").filter({ hasText: name });
  if (!(await row.isVisible()) && await outputs.count()) await outputs.click();
  await row.click();
  await expect(page.locator(".workspace-header")).toContainText(name);
  await page.locator(".pipeline-canvas .pipeline-node[data-node-id='llm']").click();
  await expect(page.getByLabel("Node label")).toHaveValue("Summarize");
  return { id, asked };
}

/** Presses Save and waits for the server's answer to the node's PATCH. */
async function saveConfiguration(page: Page, graphId: string) {
  const answered = page.waitForResponse((response) => response.request().method() === "PATCH"
    && new URL(response.url()).pathname === `/pipeline-builder/graphs/${graphId}/nodes/llm`);
  await page.getByRole("button", { name: "Save configuration" }).click();
  expect((await answered).ok(), "the node's configuration was not saved").toBeTruthy();
}

test.describe("LLM Assist's provider and model pickers", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the form is the same at every width; the fixtures are stateful."));

  test("picks a provider and one of its models, saves them, and the preview says what the node asked", async ({ page }) => {
    const { id, asked } = await openLlmPipeline(page);
    const providerPicker = page.getByRole("combobox", { name: "Model provider", exact: true });
    const modelPicker = page.getByRole("combobox", { name: "Model", exact: true });

    await expect(providerPicker, "a node with no provider is the stand-in").toHaveValue("");
    await expect(providerPicker.locator("option")).toHaveText(["No provider: deterministic stand-in", "Local Llama", "Hosted (any model)"]);
    expect(asked, "the picker did not ask for the pipeline's project's providers").toContain("default");
    await expect(modelPicker, "with no provider there is no model to choose").toBeDisabled();
    const summary = page.getByRole("note", { name: "LLM Assist summary" });
    await expect(summary).toContainText("deterministic stand-in");

    // A provider that allows any model takes a typed name.
    await providerPicker.selectOption("hosted-any");
    await expect(page.getByRole("textbox", { name: "Model", exact: true })).toBeVisible();

    await providerPicker.selectOption("local-llama");
    await expect(modelPicker.locator("option")).toHaveText(["Provider default (llama3.1)", "llama3.1", "qwen2.5"]);
    await modelPicker.selectOption("qwen2.5");
    await saveConfiguration(page, id);

    const stored = await (await page.request.get(`/pipeline-builder/graphs/${id}`)).json() as {
      nodes: Array<{ id: string; config: Record<string, unknown> }>;
    };
    const config = stored.nodes.find((item) => item.id === "llm")!.config;
    expect(config, "the saved configuration does not name the provider and model").toMatchObject({
      provider_id: "local-llama", model: "qwen2.5", prompt: "Summarize {name}", target_field: "summary", max_rows: 2,
      source_fields: ["name"],
    });

    await expect(providerPicker, "the saved provider is not shown").toHaveValue("local-llama");
    await expect(modelPicker).toHaveValue("qwen2.5");
    await expect(summary).toHaveText(
      "LLM Assist asked local-llama (qwen2.5): 2 calls, 1 succeeded, 1 failed, 1 row not sent (past max_rows 2).");

    // Back to no provider: the model goes with it, and the stand-in is saved.
    await providerPicker.selectOption("");
    await expect(modelPicker).toBeDisabled();
    await saveConfiguration(page, id);
    await expect(summary).toContainText("deterministic stand-in");
    const after = await (await page.request.get(`/pipeline-builder/graphs/${id}`)).json() as {
      nodes: Array<{ id: string; config: Record<string, unknown> }>;
    };
    const cleared = after.nodes.find((item) => item.id === "llm")!.config;
    expect(cleared.provider_id, "choosing no provider kept one").toBeUndefined();
    expect(cleared.model, "choosing no provider kept its model").toBeUndefined();
  });
});
