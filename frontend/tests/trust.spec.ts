import { expect, test, type Page } from "@playwright/test";
import { openApp } from "./shell";

/**
 * What the app must not claim, and what must not take it down.
 * `GOAL_FOUNDATIONS_2026-09-25.md`.
 *
 * A2: browser storage is a convenience. A private window, blocked site data or a
 * full quota makes it throw, and an older build can leave any shape in it. Before
 * A2, five storage calls were unguarded and nothing caught an error thrown by a
 * screen, so React unmounted the whole root: a blank page, sidebar and all.
 *
 * Storage and error handling do not change with the viewport, so these run once,
 * on desktop. Each was run against a build with the thing it defends removed, and
 * failed, before it was believed.
 */

// Every Storage method throws, as it does with site data blocked.
async function blockStorage(page: Page) {
  await page.addInitScript(() => {
    const refuse = () => {
      throw new DOMException("The operation is insecure.", "SecurityError");
    };
    for (const method of ["getItem", "setItem", "removeItem", "clear", "key"]) {
      Object.defineProperty(Storage.prototype, method, { configurable: true, value: refuse });
    }
  });
}

async function shellStands(page: Page, heading: string) {
  await expect(page.locator(".sidebar"), "the sidebar").toBeVisible();
  await expect(page.getByRole("heading", { name: heading, exact: true }).first(), `the ${heading} heading`).toBeVisible();
}

// A builder's collaboration effect reads storage once an artifact exists; its join
// request is the sign that the effect ran without throwing.
async function openBuilderWithArtifact(page: Page, view: string) {
  const joined = page.waitForRequest((request) => /\/artifacts\/[^/]+\/collaboration\/join$/.test(new URL(request.url()).pathname));
  await page.goto(`/workspace/${view}`);
  const create = page.getByRole("button", { name: "Create draft" });
  await expect(create.or(page.locator(".visual-builder-shell")).first()).toBeVisible();
  if (await create.isVisible()) await create.click();
  await joined;
}

test.describe("GOAL_FOUNDATIONS A2", () => {
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Storage and error handling are checked once, on desktop.");
  });

  test("A blocked store leaves every screen standing", async ({ page }) => {
    await blockStorage(page);
    await page.goto("/workspace/command-center");
    await shellStands(page, "Asset Reliability Command Center");

    for (const [view, title] of [["workshop", "Workshop"], ["aip", "AIP Logic"],
                                 ["investigations", "Investigations"], ["entity-resolution", "Entity Resolution"]]) {
      await openBuilderWithArtifact(page, view);
      await shellStands(page, title);
    }

    // Platform Graph reads its saved layout once the overview has loaded, and places
    // the nodes only after that read; the asset scenario gives it nodes to place.
    expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
    await page.goto("/workspace/graph");
    await expect(page.locator(".react-flow__node").first(), "a placed graph node").toBeVisible();
    await shellStands(page, "Platform Graph");
  });

  // Home (GOAL_HOME H4) stands too, and lists a file this page opened though storage throws.
  test("A blocked store leaves Home standing, and Home lists what this page opened", async ({ page }) => {
    await blockStorage(page);
    const s = `${Date.now()}${Math.floor(Math.random() * 1000)}`;
    const dataset = { id: `trust_dataset_${s}`, name: `Trust dataset ${s}` };
    const created = await page.request.post("/data-assets", { data: {
      id: dataset.id, project_id: "default", display_name: dataset.name, kind: "dataset",
      asset_schema: { name: "string" }, records: [{ name: "one" }],
    } });
    expect(created.ok(), await created.text()).toBeTruthy();
    await page.goto("/workspace");
    await shellStands(page, "Welcome back, Local Administrator");
    const recent = page.locator("main.workspace section.panel")
      .filter({ has: page.getByRole("heading", { level: 2, name: "Recently opened", exact: true }) });
    await expect(recent).toContainText("No files opened yet");
    await page.keyboard.press("Control+j");
    const quicksearch = page.getByRole("dialog", { name: "Quicksearch" });
    await quicksearch.getByRole("textbox", { name: "Search", exact: true }).fill(dataset.name);
    await expect(quicksearch.locator("a.quicksearch-row").first()).toContainText(dataset.name);
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(new RegExp(`dataset=${dataset.id}`));
    await expect(page.locator(".recent-links > a").first()).toContainText(dataset.name);
    await page.goBack();
    await expect(recent.locator(".home-recent a").first(), "with storage throwing, Home does not list what this page opened")
      .toContainText(dataset.name);
  });

  // The recents (GOAL_HOME H5), and the list of views before them, alone, which is carried over
  // when there are no recents yet: a corrupt value is no entries, and the one recent is the app
  // just opened.
  const corrupt = ["{bad", "null", "\"x\"", "[{\"kind\":\"app\",\"id\":\"x\",\"label\":\"Off site\",\"href\":\"https://example.com\"}]",
                   "[{\"kind\":\"app\",\"id\":\"not-an-app\",\"label\":\"Not an app\",\"href\":\"/workspace/not-an-app\"}]"];
  for (const [keys, stored] of [...corrupt.map((value) => [["ontology.recents", "ontology.recentViews"], value] as const),
                                ...corrupt.map((value) => [["ontology.recentViews"], value] as const)]) {
    test(`A corrupt recents list is ignored: ${keys.join(" and ")} = ${stored}`, async ({ page }) => {
      await page.addInitScript(([names, value]) => {
        for (const name of names) window.localStorage.setItem(name, value);
      }, [keys, stored] as const);
      await page.goto("/workspace/command-center");
      await shellStands(page, "Asset Reliability Command Center");
      const recents = page.locator(".recent-links > a");
      await expect(recents, "a recent came from a corrupt list").toHaveCount(1);
      await expect(recents).toContainText("Command Center");
    });
  }

  // The boundary: an overview whose nodes are not a list makes Platform Graph throw
  // in its layout effect. The shell stands, the failure names the screen, and the
  // sidebar still navigates.
  test("A screen that throws leaves the shell standing and names itself", async ({ page }) => {
    await page.route((url) => url.pathname === "/graph/overview",
                     (route) => route.fulfill({ json: { nodes: "not a list", edges: [], summary: {} } }));
    await page.goto("/workspace/graph");
    await expect(page.getByRole("alert").filter({ hasText: "Platform Graph failed." }), "the screen's failure").toBeVisible();
    await expect(page.locator(".sidebar"), "the sidebar").toBeVisible();
    await openApp(page, "Command Center");
    await shellStands(page, "Asset Reliability Command Center");
  });

  // GOAL_HOME H12: the walkthrough stands outside every screen's boundary, in one of its own. A step
  // whose label is not text makes it throw; the panel says so, and the sidebar and the screen stand.
  test("A walkthrough that throws stays in its own boundary", async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Once, at one width.");
    await page.route((url) => url.pathname === "/ui-state/walkthrough", (route) => route.fulfill({ json: {
      title: "Bad", current_step: null, steps: [{ id: "x", label: { not: "text" }, status: "available", href: null, run: null, reason: null }] } }));
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/command-center");
    await shellStands(page, "Asset Reliability Command Center");
    await page.locator(".shell-walkthrough-row").click();
    const walkthrough = page.getByRole("complementary", { name: "Walkthrough" });
    await expect(walkthrough.getByRole("alert").filter({ hasText: "Walkthrough failed." }), "a bad walkthrough answer took the shell down").toBeVisible();
    await expect(page.locator(".sidebar"), "the sidebar").toBeVisible();
    await shellStands(page, "Asset Reliability Command Center");
  });

  test("An AIP Assist answer that throws stays in its own boundary", async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Once, at one width.");
    await page.route((url) => url.pathname === "/search", (route) => route.fulfill({ json: {
      count: 1, total: 1, counts: {}, results: [{ kind: "dataset", id: "x", title: { not: "text" }, app_url: "/workspace/data-media?dataset=x", project_id: "p" }] } }));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/command-center");
    await shellStands(page, "Asset Reliability Command Center");
    await page.locator(".shell-assist-row").click();
    const assist = page.getByRole("dialog", { name: "AIP Assist" });
    await assist.getByRole("textbox", { name: "AIP Assist keywords" }).fill("pump");
    await assist.getByRole("textbox", { name: "AIP Assist keywords" }).press("Enter");
    await expect(assist.getByRole("alert").filter({ hasText: "AIP Assist failed." }), "a bad AIP Assist answer took the shell down").toBeVisible();
    await expect(page.locator(".sidebar"), "the sidebar").toBeVisible();
    await shellStands(page, "Asset Reliability Command Center");
  });
});

/**
 * A3: each screen claims only what it does. One test per screen; each checks the
 * screen's words against what its control actually does.
 */
test.describe("GOAL_FOUNDATIONS A3", () => {
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Claims are checked once, on desktop.");
  });

  // a. Neighbors narrows the graph to a node's neighbours among the nodes already
  // loaded; it fetches nothing. So nothing on the page may promise to expand one.
  test("Platform Graph promises only the neighbours it has loaded", async ({ page }) => {
    expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
    await page.goto("/workspace/graph");
    const node = page.locator(".react-flow__node").first();
    await expect(node).toBeVisible();
    await node.click();
    const requested: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/graph/")) requested.push(path);
    });
    await page.getByRole("button", { name: "Neighbors" }).click();
    await expect(page.getByRole("button", { name: "Show all loaded nodes" })).toBeVisible();
    expect(requested, "turning on Neighbors fetches nothing").toEqual([]);
    await expect(page.locator(".page-header"), "the header's promise").not.toContainText(/expand/i);
  });

  // b. An automation created with "Enabled on create" unchecked was never paused,
  // yet it read "paused" in the metric, its row and its detail. The backend has one
  // switch, so the screen names the off state for what it is.
  test("Automate does not call a never-enabled automation paused", async ({ page }) => {
    await page.goto("/workspace/automate");
    await expect(page.getByRole("heading", { name: "Automate", exact: true })).toBeVisible();
    const name = `Created off ${Date.now()}`;
    await page.getByLabel("Display name").fill(name);
    const enabled = page.getByRole("checkbox", { name: "Enabled on create" });
    if (await enabled.isChecked()) await enabled.uncheck();
    await page.getByRole("button", { name: "Create automation" }).click();
    const row = page.locator("tr").filter({ hasText: name });
    await expect(row).toBeVisible();
    await expect(row.locator(".badge").first(), "its row").toHaveText("disabled");
    await expect(page.locator(".metric-card").filter({ hasText: /paused/i }), "a Paused metric").toHaveCount(0);
    await row.click();
    await expect(page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Automation Detail" }) })
      .locator(".badge").first(), "its detail").toHaveText("disabled");
  });

  // c. "Create release" keyed on the submission having trained, not on the gate the
  // Gates tab shows, and its first request marked the submission released before the
  // gated release was refused. A pending manual gate makes a submission ineligible.
  test("ModelOps releases only what its gates allow", async ({ page }) => {
    const suffix = Date.now();
    const assetId = `release_gate_${suffix}`;
    expect((await page.request.post("/data-assets", { data: {
      id: assetId, display_name: "Release gate data", kind: "dataset", asset_schema: {},
      records: [{ temperature: 10, pressure: 20, risk_score: 15 }, { temperature: 30, pressure: 60, risk_score: 45 }],
    } })).ok()).toBeTruthy();
    const objective = await (await page.request.post("/modeling/objectives", { data: {
      display_name: `Release gate ${suffix}`, problem_type: "regression", target_field: "risk_score",
      feature_fields: ["temperature", "pressure"], input_asset_id: assetId,
    } })).json();
    const submission = await (await page.request.post(`/modeling/objectives/${objective.id}/train`,
                                                      { data: { training_dataset_id: assetId } })).json();
    expect((await page.request.post(`/modeling/objectives/${objective.id}/checks`,
                                    { data: { name: "human_review", check_type: "manual" } })).ok()).toBeTruthy();

    const released: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && /\/release(s)?$/.test(new URL(request.url()).pathname)) released.push(request.url());
    });
    await page.goto("/workspace/models");
    await page.getByLabel("Selected objective").selectOption(objective.id);
    await page.getByLabel("Selected submission").selectOption(submission.id);
    await page.getByRole("button", { name: "Releases & Deployments", exact: true }).click();
    await expect(page.getByRole("button", { name: "Create release" }), "Create release, with a gate pending").toBeDisabled();
    await expect(page.getByRole("note").filter({ hasText: "has not passed its gates" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Start deployment" }), "Start deployment").toBeDisabled();
    expect(released, "no release request was sent").toEqual([]);
  });

  // d. The alert-rule form and the test-event form shared one severity and one source:
  // choosing the event's severity changed the rule's, and the event, which had no source
  // field, posted whatever the rule's source input held.
  test("Ops' rule form and test-event form keep their own fields", async ({ page }) => {
    await page.goto("/workspace/ops");
    await page.getByRole("button", { name: "Alerts", exact: true }).click();
    await page.getByLabel("Operational event severity").selectOption("critical");
    await expect(page.getByLabel("Alert minimum severity"), "the rule's minimum severity").toHaveValue("high");
    await page.getByLabel("Alert rule source").fill("rule-only-source");
    const ingested = page.waitForRequest((request) => request.method() === "POST"
      && new URL(request.url()).pathname === "/ops/events/ingest");
    await page.getByLabel("Operational event title").fill(`Own fields ${Date.now()}`);
    await page.getByRole("button", { name: "Ingest event" }).click();
    const body = (await ingested).postDataJSON();
    expect.soft(body.severity, "the event's severity").toBe("critical");
    expect.soft(body.source, "the event's source").toBe("decision");
  });

  // e. Vertex's six layout buttons and its filter changed nothing on the canvas: the
  // mini-graph dropped the server's positions, drew every node on one ellipse, and
  // ignored the filter's fade.
  test("Vertex's layouts move the nodes and its filter fades them", async ({ page }) => {
    expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
    const name = `Layouts ${Date.now()}`;
    expect((await page.request.post("/vertex/graphs", { data: {
      display_name: name, seed_object_ids: ["asset_pump_4", "facility_1"], layout_type: "grid",
    } })).ok()).toBeTruthy();
    await page.goto("/workspace/vertex");
    await page.getByRole("button", { name: new RegExp(`^${name}`) }).click();
    const nodes = page.locator(".mini-graph g");
    await expect(nodes).toHaveCount(2);
    const positions = () => nodes.evaluateAll((groups) => groups.map((group) => group.getAttribute("transform")));
    const layout = page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Layout", exact: true }) });

    await layout.getByRole("button", { name: "grid", exact: true }).click();
    await expect(page.getByText('Layout changed to "grid".')).toBeVisible();
    const grid = await positions();
    await layout.getByRole("button", { name: "radial", exact: true }).click();
    await expect(page.getByText('Layout changed to "radial".')).toBeVisible();
    expect(await positions(), "radial places the nodes differently from grid").not.toEqual(grid);

    const filter = page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Filter (fade non-matching)" }) });
    await filter.getByPlaceholder("status").fill("asset_class");
    await filter.getByRole("combobox").selectOption("exists");
    await filter.getByRole("button", { name: "Apply filter" }).click();
    await expect(page.getByText(/1 matched, 1 faded/)).toBeVisible();
    await expect(page.locator(".mini-graph g.faded"), "the node the filter faded").toHaveCount(1);
  });
});

/**
 * A4: Security's project grants and Control Panel's role grants return 201 and are
 * recorded, but no data read consults them; tenancy memberships scope reads
 * (`oms/test_grants_do_not_govern_reads.py` pins that). Until decision O, each form says so.
 */
test.describe("GOAL_FOUNDATIONS A4", () => {
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "The notes are checked once, on desktop.");
  });

  test("Grant forms say what they govern", async ({ page }) => {
    await page.goto("/workspace/security");
    await page.getByRole("button", { name: "Projects & Roles", exact: true }).click();
    const security = page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Project Role Grants" }) });
    await expect(security.getByRole("note"), "Security's project grants").toContainText("do not govern data access");

    await page.goto("/workspace/control-panel");
    await page.getByRole("button", { name: "Roles", exact: true }).click();
    const control = page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Grant Role" }) });
    await expect(control.getByRole("note"), "Control Panel's role grants").toContainText("do not govern data access");
  });
});
