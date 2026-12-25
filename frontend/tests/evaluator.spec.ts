import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

// Every workspace app, read from `src/apps.json`: the registry App.tsx builds
// CORE_VIEWS, the sidebar and the command palette from (GOAL_FOUNDATIONS A9). The
// list here was typed by hand and stopped at sixteen, so the seven apps added after
// it -- data-media, automate, security, vertex, fusion, analytics, delivery -- were
// never swept. A route left out goes in EXCLUDED with the reason it is left out.
const registry = JSON.parse(readFileSync(new URL("../src/apps.json", import.meta.url), "utf-8")) as {
  categories: { id: string; label: string }[];
  apps: { id: string; label: string; category: string }[];
  views: { id: string; label: string }[];
};
const EXCLUDED: Record<string, string> = {};
// The apps, and the views the shell draws that are not launcher apps (the search page, GOAL_HOME H3).
const routes = [...registry.apps, ...registry.views].map((app) => app.id).filter((id) => !(id in EXCLUDED));

/**
 * How far `main.workspace` scrolls sideways, and what widens it. The workspace is
 * its own scroll container (`overflow: auto`), so the document does not scroll and
 * `document.documentElement` reads 0 however far the workspace does: at 375px the
 * Control Panel's workspace scrolled 125px while this sweep passed in every project.
 *
 * `widest` says where it goes wrong: the outermost box on the way to the overflow's
 * far edge that something inside sticks out of, and then the deepest elements at
 * that edge. The first is the one to fix; the second can be a grid's stretched
 * siblings rather than the item that sized the track. A subtree that clips or
 * scrolls on its own is not walked into, since nothing in it can widen the workspace.
 */
async function workspaceOverflow(page: Page) {
  return page.evaluate(() => {
    const workspace = document.querySelector("main.workspace") as HTMLElement;
    const overflow = workspace.scrollWidth - workspace.clientWidth;
    if (overflow <= 2) return { overflow, widest: [] as string[] };

    const name = (element: Element) =>
      element.tagName.toLowerCase() +
      [...element.classList].slice(0, 2).map((item) => `.${item}`).join("");
    const pathTo = (element: Element) => {
      const path: string[] = [];
      for (let node: Element | null = element; node && node !== workspace; node = node.parentElement) path.unshift(name(node));
      return path.slice(-5).join(" > ");
    };
    const right = (element: Element) => element.getBoundingClientRect().right;
    // An element's own box, or for one that lets its content spill, how far the
    // content goes: a long word overflows a block without widening the block's box.
    const reach = (element: Element, spills: boolean) => {
      const block = element as HTMLElement;
      const left = element.getBoundingClientRect().left;
      return spills && block.clientWidth > 0 ? Math.max(right(element), left + block.clientLeft + block.scrollWidth) : right(element);
    };
    const reached: { element: Element; right: number }[] = [];
    const walk = (parent: Element) => {
      for (const child of parent.children) {
        const style = getComputedStyle(child);
        if (style.display === "none" || style.position === "fixed") continue;
        const spills = style.overflowX === "visible";
        reached.push({ element: child, right: reach(child, spills) });
        if (spills) walk(child);
      }
    };
    walk(workspace);
    const farthest = Math.max(...reached.map((item) => item.right));
    const atEdge = reached.filter((item) => item.right >= farthest - 1).map((item) => item.element);
    const deepest = atEdge.filter((element) => !atEdge.some((other) => other !== element && element.contains(other)));

    // Down the path to the first element at the edge, the first box whose child
    // ends past it, or, at the end of the path, whose own text runs past it.
    const chain: Element[] = [];
    for (let node: Element | null = deepest[0]; node && node !== workspace; node = node.parentElement) chain.unshift(node);
    const edge = workspace.getBoundingClientRect().left + workspace.clientLeft + workspace.clientWidth;
    let outer: Element = workspace;
    let outerRight = edge;
    let begins = "";
    for (const node of chain) {
      if (right(node) > outerRight + 1) {
        const where = outer === workspace ? "main.workspace" : pathTo(outer);
        begins = `begins in ${where}: ${name(node)} inside it ends ${Math.round(right(node) - outerRight)}px past its edge`;
        break;
      }
      if (getComputedStyle(node).display !== "contents") {
        outer = node;
        outerRight = right(node);
      }
    }
    if (!begins) begins = `begins in ${pathTo(outer)}: its own text runs past its edge`;

    const widest = [begins, ...deepest.slice(0, 3).map((element) => {
      const text = (element.textContent || "").trim().replace(/\s+/g, " ").slice(0, 60);
      return `at the far edge, ${Math.round(farthest - edge)}px out: ${pathTo(element)}${text ? ` "${text}"` : ""}`;
    })];
    return { overflow, widest };
  });
}

for (const route of routes) {
  test(`${route} is aligned, human-readable, and accessible`, async ({ page }, testInfo) => {
    await page.goto(`/workspace/${route}`);
    await expect(page.locator(".app-shell")).toBeVisible();
    await expect(page.locator(".sidebar")).toBeVisible();
    // The workspace draws what its requests return; measure it once they have.
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    await expect(page.locator("body")).not.toContainText("[object Object]");
    await expect(page.locator("pre:visible")).toHaveCount(0);

    const bodyOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(bodyOverflow).toBeLessThanOrEqual(2);
    const workspace = await workspaceOverflow(page);
    expect.soft(workspace.overflow, `main.workspace scrolls ${workspace.overflow}px sideways:\n${workspace.widest.join("\n")}`)
      .toBeLessThanOrEqual(2);

    const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);

    if (["pipeline", "ontology", "object-explorer", "map", "models", "decision", "ops", "workshop", "command-center"].includes(route)) {
      await page.screenshot({ path: `test-results/screenshots/${testInfo.project.name}-${route}.png`, fullPage: true });
    }
  });
}

// The sweep above scans each route as it opens, so a form behind a second tab is never
// scanned: Security's "Projects & Roles" shipped a project picker with no name
// (select-name, critical) that nothing here reached. These two screens keep most of their
// forms behind tabs. The tabs are read from the tab bar, so a tab added later is scanned too.
const tabbedRoutes = [
  { route: "security", bar: "Security & Governance views" },
  { route: "control-panel", bar: "Administration sections" }
];

for (const { route, bar } of tabbedRoutes) {
  test(`every ${route} tab is accessible`, async ({ page }) => {
    await page.goto(`/workspace/${route}`);
    const tabs = page.getByRole("navigation", { name: bar });
    await expect(tabs).toBeVisible();
    const labels = await tabs.getByRole("button").allInnerTexts();
    expect(labels.length, "the tab bar lists no tabs").toBeGreaterThan(1);
    const blocking: string[] = [];
    for (const label of labels) {
      const tab = tabs.getByRole("button", { name: label, exact: true });
      await tab.click();
      await expect(tab).toHaveAttribute("aria-current", "true");
      await expect(page.locator(".loading-state")).toHaveCount(0);
      const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
      blocking.push(...accessibility.violations
        .filter((violation) => violation.impact === "critical" || violation.impact === "serious")
        .map((violation) => `${label}: ${violation.id}: ${violation.help}`));
    }
    expect(blocking, blocking.join("\n")).toEqual([]);
  });
}

test("Security's project grants form is accessible once a project is chosen", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Creates a project; runs once on desktop.");
  // The picker is the only way to the grants table and form, so the tab sweep sees neither.
  const project = `browser_grants_${Date.now()}`;
  const created = await page.request.post("/projects", { data: { id: project, display_name: `Browser grants ${project}` } });
  expect(created.ok(), await created.text()).toBeTruthy();
  await page.goto("/workspace/security");
  await page.getByRole("button", { name: "Projects & Roles", exact: true }).click();
  await page.getByRole("combobox", { name: "Project for role grants" }).selectOption(project);
  const panel = page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Project Role Grants" }) });
  await expect(panel.getByRole("button", { name: "Grant role" })).toBeVisible();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
  expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);
});

// Data & Media's media-set type picker and its two file pickers had no name (select-name and
// label, critical). The sweep reached the type picker at every width, and the file pickers only
// where earlier specs had left a dataset (in a full run, from 1280) and a media set (from 1366)
// behind. The lists are answered here with one of each, so the server keeps nothing
// (GOAL_HOME, the evaluator sweep).
test("Data & Media names its pickers, with a dataset and a media set open", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Once; the pickers are the same at every width.");
  const dataset = { id: "named_pickers", display_name: "Named pickers", kind: "dataset", asset_schema: {}, records: [], created_at: 0 };
  const mediaSet = { id: "named_pickers_media", display_name: "Named pickers media", media_type: "document", created_at: 0 };
  const answers = new Map<string, unknown>([
    ["/data-assets", [dataset]], [`/data-assets/${dataset.id}`, dataset],
    ["/media-sets", [mediaSet]], [`/media-sets/${mediaSet.id}/items`, []],
  ]);
  await page.route((url) => answers.has(url.pathname), (route) => route.request().method() === "GET"
    ? route.fulfill({ json: answers.get(new URL(route.request().url()).pathname) })
    : route.continue());
  await page.goto("/workspace/data-media");
  await expect(page.getByRole("heading", { name: `Records — ${dataset.display_name}`, exact: true }),
    "the answered dataset did not open, so its file picker is not drawn").toBeVisible();
  await expect(page.locator('main.workspace input[type="file"]'),
    "a dataset and a media set are open, and the two file pickers are not both drawn").toHaveCount(2);
  await expect(page.locator(".loading-state")).toHaveCount(0);
  const panel = (title: RegExp) => page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title }) });
  await expect.soft(panel(/^Media Sets \d+$/).locator("select"), "the new media set's type picker is not named New media set type")
    .toHaveAccessibleName("New media set type");
  await expect.soft(panel(/^Upload File$/).locator('input[type="file"]'), "the dataset's file picker is not named Dataset file to upload")
    .toHaveAccessibleName("Dataset file to upload");
  await expect.soft(panel(/^Upload Media Item$/).locator('input[type="file"]'), "the media set's file picker is not named Media file to upload")
    .toHaveAccessibleName("Media file to upload");
  const scan = await new AxeBuilder({ page }).include("main.workspace").withRules(["label", "select-name"]).analyze();
  expect(scan.violations.flatMap((violation) => violation.nodes.map((node) => `${violation.id}: ${node.html.slice(0, 100)}`)),
    "Data & Media draws a picker a screen reader announces with no name").toEqual([]);
});

// Analytics' statistic picker sits in its panel's header with no caption (select-name, critical,
// at every width), and the board runner's note was drawn at 0.75 opacity, 3.58:1 on the panel
// (color-contrast, serious). The sweep read the note only at 1100 and below: from 1101 the
// workspace scrolls inside a shell clipped to the screen, and axe passes text below the clip
// unread, so the note is scrolled to here. No object type is answered, so the page draws no
// chart, as on a fresh database (GOAL_HOME, the evaluator sweep).
test("Analytics names its statistic picker, and its board runner's note reads at AA contrast", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Once; the picker and the note are the same at every width.");
  await page.route((url) => url.pathname === "/object-types", (route) => route.fulfill({ json: [] }));
  await page.goto("/workspace/analytics");
  const panel = (title: string) => page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
  await expect.soft(panel("Single Statistic").locator("select"), "the statistic picker is not named Statistic").toHaveAccessibleName("Statistic");
  await panel("Contour Board Runner").locator("p").first().scrollIntoViewIfNeeded();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  const scan = await new AxeBuilder({ page }).include("main.workspace").withRules(["color-contrast"]).analyze();
  const measured = [...scan.passes, ...scan.violations].filter((rule) => rule.id === "color-contrast")
    .flatMap((rule) => rule.nodes).some((node) => node.html.includes("POST /analytics/contour/apply"));
  expect(measured, "axe did not measure the board runner's note, so this proves nothing").toBe(true);
  expect(scan.violations.flatMap((violation) => violation.nodes.map((node) => `${node.target.join(" ")}: ${node.any[0]?.message ?? ""}`)),
    "text on Analytics reads below AA contrast where it is scrolled to").toEqual([]);
});

// Automate writes its two tables by hand, each in a `.table-wrap` with nothing in it that takes
// focus, and a table is never narrower than 620px, so in half the page each scrolls sideways in a
// box that was no tab stop, unnamed (scrollable-region-focusable, serious). This Chrome makes such
// a scroller a tab stop of its own, so on it the keys reached the box, but a browser that does not
// leaves a keyboard no way to scroll it, and none announced what it held; the box now takes focus,
// is a region and is named, as DataTable's is. The sweep met the list so at 1366 in a full run,
// where trust.spec.ts had made an automation at 1280. This one is the test's own, off so that it
// acts on nothing, and run once so its history is drawn (GOAL_HOME, the evaluator sweep).
test("Automate's tables, which scroll sideways, are named regions a keyboard can scroll", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Makes an automation; runs once on desktop.");
  const name = `Keyboard scroll ${Date.now()}`;
  const created = await page.request.post("/automations", { data: { display_name: name, enabled: false } });
  expect(created.ok(), await created.text()).toBeTruthy();
  const { id } = await created.json() as { id: string };
  const ran = await page.request.post(`/automations/${encodeURIComponent(id)}/run`, { data: { manual: true } });
  expect(ran.ok(), await ran.text()).toBeTruthy();
  await page.goto("/workspace/automate");
  const panel = (title: string) => page.locator("section.panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
  // The oldest automation opens by itself; this one is chosen, so its run history is drawn.
  const row = panel("Automations").locator("tbody tr").filter({ hasText: name });
  await row.click();
  await expect(row, "the test's automation did not open when its row was pressed").toHaveClass(/selected/);
  await expect(panel("Run History").locator("tbody tr"), "the automation's run is not in its history").toHaveCount(1);
  await expect(page.locator(".loading-state")).toHaveCount(0);
  for (const [title, label] of [["Automations", "Automations"], ["Run History", "Run history"]] as const) {
    const wrap = panel(title).locator(".table-wrap");
    expect(await wrap.evaluate((box) => box.scrollWidth - box.clientWidth),
      `the ${title} table fits its box at 1280, so this proves nothing`).toBeGreaterThan(0);
    await expect.soft(wrap, `the ${title} table's scroll box is not a region`).toHaveRole("region");
    await expect.soft(wrap, `the ${title} table's scroll box is not named for what it holds`).toHaveAccessibleName(label);
    // By the keys alone: out to the stop before it, Tab back in, which draws the ring, the arrow
    // key scrolls, and Tab leaves. focus() after the row's click would draw no ring.
    await wrap.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect.soft(wrap, `the ${title} table's scroll box is not in the tab order`).toBeFocused();
    expect.soft(await wrap.evaluate((box) => {
      const ring = getComputedStyle(box);
      return `${ring.outlineStyle} ${ring.outlineWidth} ${ring.outlineColor}`;
    }), `the ${title} table's scroll box, reached by Tab, draws no focus ring`).toBe("solid 2px rgb(23, 107, 143)");
    await page.keyboard.press("ArrowRight");
    await expect.poll(() => wrap.evaluate((box) => box.scrollLeft),
      { message: `the ${title} table does not scroll from the keyboard` }).toBeGreaterThan(0);
    await page.keyboard.press("Tab");
    await expect.soft(wrap, `Tab does not leave the ${title} table's scroll box`).not.toBeFocused();
  }
  const scan = await new AxeBuilder({ page }).include("main.workspace").withRules(["scrollable-region-focusable"]).analyze();
  expect(scan.violations.flatMap((violation) => violation.nodes.map((node) => node.target.join(" "))),
    "Automate draws a scroll box a keyboard cannot reach").toEqual([]);
});

// Data Onboarding's "Latest job" card names the newest import job in 25px type, a third of the
// row wide, and an id has nowhere to break. In a full run truncation-sites.spec.ts made the newest
// one import_window_1791657982059_47 at 1280, after the sweep there, and at 1366 it ran 45px out of
// its card and scrolled the workspace sideways. The page state is answered with that id here
// (GOAL_HOME, the evaluator sweep).
test("Data Onboarding's latest job keeps a long id inside its metric card", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Once, at a width where the id is wider than its card.");
  const id = "import_window_1791657982059_47";
  await page.route((url) => url.pathname === "/ui-state/imports", async (route) => {
    const response = await route.fetch();
    const body = await response.json() as { summary: Record<string, unknown> };
    await route.fulfill({ response, json: { ...body, summary: { ...body.summary, latest_job_id: id } } });
  });
  await page.goto("/workspace/imports");
  await expect(page.locator(".loading-state")).toHaveCount(0);
  const value = page.locator(".workspace-summary-row .metric-card").filter({ hasText: "Latest job" }).locator("strong");
  await expect(value, "the card does not show the id the page state answered").toHaveText(id);
  const unbroken = await value.evaluate((strong) => {
    strong.style.whiteSpace = "nowrap";
    const width = strong.scrollWidth;
    strong.style.whiteSpace = "";
    return { width, box: strong.clientWidth };
  });
  expect(unbroken.width, `the id is ${unbroken.width}px on one line and its card ${unbroken.box}px wide, so this proves nothing`)
    .toBeGreaterThan(unbroken.box);
  const past = await value.evaluate((strong) => strong.scrollWidth - strong.clientWidth);
  expect.soft(past, `the latest job's id runs ${past}px past its card, or is cut at its edge`).toBeLessThanOrEqual(1);
  const workspace = await workspaceOverflow(page);
  expect.soft(workspace.overflow, `main.workspace scrolls ${workspace.overflow}px sideways:\n${workspace.widest.join("\n")}`)
    .toBeLessThanOrEqual(2);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("Object Explorer queries bootstrapped ontology objects and opens a typed profile", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful explorer workflow once on desktop.");
  expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
  await page.goto("/workspace/object-explorer?type=asset");
  await expect(page.getByRole("heading", { name: "Object Explorer" })).toBeVisible();
  const table = page.locator(".explorer-table");
  await expect(table).toBeVisible();
  await expect(table).toContainText("asset_pump_4");
  await table.getByRole("button", { name: "asset_pump_4" }).click();
  const preview = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Object Preview" }) });
  await expect(preview).toContainText("Line 4 Pump");
  await expect(preview).toContainText(/inbound|outbound/);
  await page.getByLabel("Search objects").fill("Chiller");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(table).toContainText("asset_chiller_2");
  await expect(table).not.toContainText("asset_pump_4");
});

test("Operational Map renders ontology features and supports selection and MGRS", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful GIS workflow once on desktop.");
  expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
  await page.goto("/workspace/map");
  await expect(page.getByRole("heading", { name: "Operational Map" })).toBeVisible();
  const map = page.getByLabel("Operational GIS map");
  await expect(map.locator(".leaflet-container")).toBeVisible();
  await expect(map.locator(".leaflet-interactive").first()).toBeVisible();
  await page.locator(".map-feature-list").getByRole("button", { name: /Line 4 Pump/ }).click();
  const selection = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Selection" }) });
  await expect(selection).not.toContainText("Select a feature");
  await page.getByRole("button", { name: "Encode point" }).click();
  await expect(page.getByLabel("MGRS coordinate")).not.toHaveValue("");
});

test("ModelOps completes objective-to-monitor lifecycle through structured controls", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ModelOps lifecycle once on desktop.");
  const suffix = Date.now();
  const baselineId = `browser_model_baseline_${suffix}`;
  const currentId = `browser_model_current_${suffix}`;
  const objectiveName = `Browser Asset Risk ${suffix}`;
  for (const asset of [
    { id: baselineId, display_name: "Browser model baseline", records: [{ temperature: 10, pressure: 20, risk_score: 15 }, { temperature: 12, pressure: 22, risk_score: 17 }] },
    { id: currentId, display_name: "Browser model current", records: [{ temperature: 32, pressure: 60, risk_score: 46 }, { temperature: 34, pressure: 64, risk_score: 49 }] }
  ]) {
    expect((await page.request.post("/data-assets", { data: { ...asset, kind: "dataset", asset_schema: {} } })).ok()).toBeTruthy();
  }

  await page.goto("/workspace/models");
  await page.getByLabel("Objective name").fill(objectiveName);
  await page.getByLabel("Target field").fill("risk_score");
  await page.getByLabel("Feature fields").fill("temperature, pressure");
  await page.getByLabel("Objective input dataset").selectOption(baselineId);
  await page.getByRole("button", { name: "Create objective" }).click();
  await expect(page.getByRole("status")).toContainText("Objective created");
  await expect(page.getByLabel("Selected objective")).toHaveValue(/.+/);

  await page.getByRole("button", { name: "Training", exact: true }).click();
  await page.getByLabel("Training dataset").selectOption(baselineId);
  await page.getByRole("button", { name: "Train model" }).click();
  await expect(page.getByRole("status")).toContainText("Training completed");
  await expect(page.getByLabel("Selected submission")).toHaveValue(/.+/);

  await page.getByRole("button", { name: "Evaluation Gates", exact: true }).click();
  await page.getByLabel("Gate name").fill("mae_gate");
  await page.getByLabel("Gate metric").fill("mae");
  await page.getByLabel("Gate threshold").fill("10");
  await page.getByRole("button", { name: "Add gate" }).click();
  await expect(page.getByRole("status")).toContainText("Evaluation gate created");
  // Training metrics are placeholders: the automatic gate waits for an evaluation on data (D5).
  await page.getByLabel("Evaluation data").selectOption(baselineId);
  await page.getByRole("button", { name: "Evaluate on data" }).click();
  await expect(page.getByRole("status")).toContainText("Evaluated on data");
  await expect(page.locator(".modelops-evaluation-step")).toContainText("mae");
  await page.getByRole("button", { name: "Evaluate all gates" }).click();
  await expect(page.getByRole("status")).toContainText("Evaluation gates executed");
  await expect(page.locator(".modelops-gate-list")).toContainText("approved");

  await page.getByRole("button", { name: "Releases & Deployments", exact: true }).click();
  await page.getByRole("button", { name: "Create release" }).click();
  await expect(page.getByRole("status")).toContainText("Release created");
  await page.getByRole("button", { name: "Start deployment" }).click();
  await expect(page.getByRole("status")).toContainText("Deployment started");
  await expect(page.getByLabel("Selected deployment")).toHaveValue(/.+/);

  await page.getByRole("button", { name: "Monitoring", exact: true }).click();
  await page.getByLabel("Monitor deployment").selectOption({ index: 1 });
  await page.getByLabel("Baseline dataset").selectOption(baselineId);
  await page.getByRole("button", { name: "Create monitor" }).click();
  await expect(page.getByRole("status")).toContainText("Monitor created");
  await page.getByLabel("Current monitor dataset").selectOption(currentId);
  await page.getByRole("button", { name: "Run drift check" }).click();
  await expect(page.getByRole("status")).toContainText("Monitor run completed");
  await expect(page.getByRole("heading", { name: "Latest Drift Evidence" }).locator("xpath=..")).toContainText("FAIL");

  await page.getByRole("button", { name: "Inference Playground", exact: true }).click();
  await page.getByLabel("Record 1 temperature").fill("20");
  await page.getByLabel("Record 1 pressure").fill("30");
  await page.getByRole("button", { name: "Run inference" }).click();
  await expect(page.getByRole("status")).toContainText("Inference completed");
  await expect(page.locator(".modelops-inference-layout")).toContainText("25");
  await expect(page.locator(".modelops-run-history")).toContainText("1 predictions");
});

test("Decision Intelligence evaluates, explains, traces, and simulates ontology objects", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful decision workflow once on desktop.");
  expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
  await page.goto("/workspace/decision");
  await expect(page.getByRole("heading", { name: "Decision Intelligence" })).toBeVisible();
  await page.getByLabel("Decision object type").selectOption("asset");
  await page.getByRole("button", { name: "Bootstrap rules" }).click();
  await expect(page.getByRole("status")).toContainText("Decision defaults created");
  await page.getByRole("button", { name: "Evaluate risk" }).click();
  await expect(page.getByRole("status")).toContainText("Risk evaluation completed");
  await expect(page.getByText("Line 4 Pump", { exact: true })).toBeVisible();
  await page.getByText("Line 4 Pump", { exact: true }).click();
  await page.getByRole("button", { name: "Explain selected object" }).click();
  await expect(page.getByRole("status")).toContainText("Explanation loaded");
  await expect(page.locator(".decision-narrative")).not.toBeEmpty();
  await page.getByRole("button", { name: "Timeline", exact: true }).click();
  await page.getByRole("button", { name: "Load timeline" }).click();
  await expect(page.getByRole("status")).toContainText("Timeline loaded");
  await expect(page.locator(".decision-timeline article").first()).toBeVisible();
  await page.getByRole("button", { name: "Scenario Simulator", exact: true }).click();
  await page.getByRole("button", { name: "Run impact scenario" }).click();
  await expect(page.getByRole("status")).toContainText("Scenario completed");
  await expect(page.getByRole("heading", { name: "Before / After Impact" }).locator("xpath=..")).toContainText("changed");
});

test("Operational Control promotes events through alerts, incidents, runbooks, and inbox", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful Ops workflow once on desktop.");
  await page.goto("/workspace/ops");
  await expect(page.getByRole("heading", { name: "Operational Control Plane" })).toBeVisible();
  await page.getByRole("button", { name: "Alerts", exact: true }).click();
  await page.getByLabel("Alert rule name").fill(`Browser critical rule ${Date.now()}`);
  await page.getByRole("button", { name: "Create rule" }).click();
  await expect(page.getByRole("status")).toContainText("Alert rule created");
  await page.getByLabel("Operational event title").fill("Browser reliability threshold exceeded");
  await page.getByRole("button", { name: "Ingest event" }).click();
  await expect(page.getByRole("status")).toContainText("Operational event ingested");
  await page.getByRole("button", { name: "Evaluate alerts" }).click();
  await expect(page.getByRole("status")).toContainText("Alert rules evaluated");
  await expect(page.locator(".ops-alert-list")).toContainText("Browser reliability threshold exceeded");
  await page.getByRole("button", { name: "Incidents", exact: true }).click();
  await page.getByLabel("Incident name").fill("Browser asset reliability incident");
  await page.getByRole("button", { name: "Open incident" }).click();
  await expect(page.getByRole("status")).toContainText("Incident opened");
  await expect(page.locator(".ops-incident-list")).toContainText("Browser asset reliability incident");
  await page.getByRole("button", { name: "Runbooks", exact: true }).click();
  await page.getByLabel("Runbook name").fill("Browser owner notification");
  await page.getByRole("button", { name: "Create runbook" }).click();
  await expect(page.getByRole("status")).toContainText("Runbook created");
  await page.getByLabel("Runbook incident").selectOption({ label: "Browser asset reliability incident" });
  await page.getByRole("button", { name: "Execute" }).click();
  await expect(page.getByRole("status")).toContainText("Runbook execution completed");
  await page.getByRole("button", { name: "Inbox", exact: true }).click();
  await expect(page.locator(".ops-inbox-list")).toContainText("Reliability review required");
  await page.locator(".ops-inbox-list article").filter({ hasText: "Reliability review required" }).getByRole("button", { name: "Acknowledge" }).click();
  await expect(page.getByRole("status")).toContainText("Notification acknowledged");
});

test("Resolve is offered for every open incident and no resolved or closed one", async ({ page }) => {
  // An incident is open until it is resolved or closed (CLOSED_INCIDENT_STATUSES, ops_control.py).
  // The button used to be off only for RESOLVED, so a CLOSED incident could be resolved again, and
  // a status the screen did not name was treated as open only by accident.
  const incidents = ["OPEN", "TRIAGE", "MITIGATED", "RESOLVED", "CLOSED"].map((status, index) => ({
    id: `stub_incident_${index}`, display_name: `Stub incident ${status}`, severity: "medium", status, owner: null,
    linked_objects: [], alert_ids: [], approval_ids: [], runbook_execution_ids: [], timeline: [], created_at: 1, updated_at: 1
  }));
  await page.route((url) => url.pathname === "/ops/incidents", (route) => route.fulfill({ json: incidents }));
  await page.goto("/workspace/ops");
  await page.getByRole("button", { name: "Incidents", exact: true }).click();
  for (const { display_name, status } of incidents) {
    const resolve = page.locator(".ops-incident-list article").filter({ hasText: display_name }).getByRole("button", { name: "Resolve" });
    if (["RESOLVED", "CLOSED"].includes(status)) await expect(resolve, `Resolve is offered for a ${status} incident`).toBeDisabled();
    else await expect(resolve, `Resolve is withheld from an incident that is still ${status}`).toBeEnabled();
  }
});

test("Cipher operations run as the signed-in caller, with a licence granted on the screen", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Runs once; the channel and licence are stateful.");
  // R15: the forms took a principal to act as, so a caller could borrow anyone's licence, and
  // an encrypt that named nobody checked none. Now the caller is whoever is signed in.
  const channel = `browser_cipher_${Date.now()}`;
  const created = await page.request.post("/cipher/channels", { data: {
    id: channel, display_name: `Browser cipher ${channel}`, mode: "encrypt", key_ref: "kms:browser", require_justification: false
  } });
  expect(created.ok(), await created.text()).toBeTruthy();
  await page.goto("/workspace/security");
  await page.getByRole("button", { name: "Cipher", exact: true }).click();
  const panel = (title: string) => page.locator(".panel").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
  await expect(page.getByLabel(/^Principal \(/), "a form still asks whom to act as").toHaveCount(0);

  const encrypt = panel("Encrypt");
  await encrypt.getByLabel("Channel (encrypt mode)").selectOption(channel);
  await encrypt.getByLabel("Plaintext value").fill("browser secret");
  await encrypt.getByRole("button", { name: "Encrypt", exact: true }).click();
  await expect(page.locator(".error-state"), "an encrypt with no licence was not refused").toContainText("holds no Cipher license");

  const grant = panel("Grant a Licence");
  await expect(grant, "the screen does not say whom the operations run as").toContainText(/run as you \(\S+\)/);
  await grant.getByLabel("Licence channel").selectOption(channel);
  await grant.getByLabel("Licence type").selectOption("data_manager");
  await grant.getByRole("button", { name: "Grant licence" }).click();
  await expect(grant.getByRole("status")).toContainText(`Granted data_manager on ${channel} to`);

  await encrypt.getByRole("button", { name: "Encrypt", exact: true }).click();
  await expect(encrypt, "the caller's own licence did not authorize the encrypt").toContainText(`CIPHER::${channel}::`);
  await encrypt.getByRole("button", { name: "Send to decrypt" }).click();
  const decrypt = panel("Decrypt (justification audited)");
  await decrypt.getByRole("button", { name: "Decrypt", exact: true }).click();
  await expect(decrypt, "the caller's own licence did not authorize the decrypt").toContainText("browser secret");
});

test("a spent approval offers no second run", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Runs once; the reply is served.");
  // R11: an approval runs its action once. The panel offered "Execute approved action" for as
  // long as the approval read APPROVED, and a second press is now refused by the server.
  const spent = {
    id: "spent_approval", action_type_id: "escalate_work_order", requester: "fixture", parameters: {},
    status: "APPROVED", created_at: 1, decided_at: 2, consumed_at: 3, consumed_by_outbox_event_id: "spent-outbox"
  };
  await page.route((url) => url.pathname === "/api/v1/industrial/workflows/asset-reliability/workflow-state", (route) =>
    route.fulfill({ json: { project_id: "default", status: "NOT_CONFIGURED", steps: [], evidence_links: [], summary: { object_count: 0 } } }));
  await page.route((url) => url.pathname === "/ui-state/command-center", async (route) => {
    const response = await route.fetch();
    const body = await response.json() as { summary?: Record<string, unknown>; workflow?: { summary?: Record<string, unknown> } };
    for (const summary of [body.summary, body.workflow?.summary]) {
      if (!summary) continue;
      summary.latest_approval = spent;
      summary.approvals = [spent];
      summary.latest_action = null;
    }
    await route.fulfill({ response, json: body });
  });
  await page.goto("/workspace/command-center");
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Governed Approval and Action", exact: true }) });
  await expect(panel.getByRole("note").filter({ hasText: "has run its action" }), "a spent approval is not said to be spent").toBeVisible();
  await expect(panel.getByRole("button", { name: "Execute approved action" }), "a spent approval still offers a run").toHaveCount(0);
});

test("command palette supports keyboard navigation", async ({ page }) => {
  await page.goto("/workspace/command-center");
  await page.keyboard.press("Control+K");
  const palette = page.getByRole("dialog", { name: "Search workspaces" });
  await expect(palette).toBeVisible();
  await palette.getByPlaceholder("Find a workspace or capability").fill("entity resolution");
  await palette.getByRole("button", { name: /Entity Resolution/ }).click();
  await expect(page).toHaveURL(/\/workspace\/entity-resolution$/);
});

test("command center completes governed triage, approval, action, and report through visible controls", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful no-code operational workflow once on desktop.");
  test.setTimeout(90_000);
  await page.goto("/workspace/command-center");
  await page.locator(".top-actions").getByRole("button", { name: "Start with sample data" }).click();
  const riskPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "High-Risk Assets" }) });
  await expect(riskPanel).toContainText("Line 4 Pump", { timeout: 30_000 });
  await page.locator(".top-actions").getByRole("button", { name: "Run reliability triage" }).click();

  const governance = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Governed Approval and Action" }) });
  await expect(governance).toContainText("PENDING");
  await governance.getByLabel("Decision reason").fill("Browser evaluator reviewed the reliability evidence.");
  await governance.getByRole("button", { name: "Approve action" }).click();
  await expect(governance).toContainText("APPROVED");
  await governance.getByRole("button", { name: "Execute approved action" }).click();
  await expect(governance.getByLabel("Governed action evidence")).toContainText("SUCCESS");
  await expect(page.locator(".stepper button").filter({ hasText: "Execute governed action" })).toContainText("complete");

  const downloadPromise = page.waitForEvent("download");
  await page.locator(".top-actions").getByRole("button", { name: "Export proof report" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("asset-reliability-report.md");
  await expect(page.locator(".stepper button").filter({ hasText: "Export proof report" })).toContainText("complete");
});

test("command center completes Connect-to-Report with a promoted project dataset", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the project-owned Connect-to-Report workflow once on desktop.");
  test.setTimeout(90_000);
  const assetId = `evaluator_industrial_assets_${Date.now()}`;
  const created = await page.request.post("/data-assets", { data: {
    id: assetId,
    project_id: "default",
    display_name: "Evaluator industrial assets",
    kind: "dataset",
    asset_schema: {
      id: "string", name: "string", status: "string", criticality: "string",
      predicted_failure_probability: "number", latitude: "number", longitude: "number"
    },
    records: [
      { id: "evaluator-pump", name: "Evaluator Pump", status: "DEGRADED", criticality: "high", predicted_failure_probability: 0.91, latitude: 37.7924, longitude: -122.4012 },
      { id: "evaluator-chiller", name: "Evaluator Chiller", status: "RUNNING", criticality: "medium", predicted_failure_probability: 0.22, latitude: 37.7893, longitude: -122.4072 }
    ]
  } });
  expect(created.ok(), await created.text()).toBeTruthy();

  await page.goto("/workspace/command-center");
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Use your promoted dataset" }) });
  await panel.getByLabel("Promoted dataset ID").fill(assetId);
  await panel.getByRole("button", { name: "Compile and run workflow" }).click();
  await expect(page.getByText("Your dataset is connected to a project-owned ontology, hydration pipeline, and explainable risk scorecard.")).toBeVisible();
  await expect(panel.locator(".industrial-result-summary")).toContainText("READY");
  await expect(panel.locator(".industrial-result-summary")).toContainText(/1\.\d+\.0/);
  await expect(panel.locator(".industrial-result-summary")).toContainText("2");
  await expect(panel.locator(".industrial-result-summary")).toContainText("1");
  await expect(panel.locator(".industrial-result-summary")).toContainText("Immutable source");
  await expect(panel.locator(".industrial-result-summary")).toContainText(/dataset_snapshot_/);
  await expect(panel.locator(".industrial-result-summary")).toContainText("Execution plan");
  await expect(panel.locator(".industrial-result-summary")).toContainText(/pipeline_plan_/);
  await expect(page.locator(".stepper button").filter({ hasText: "Analyze" })).toContainText("available");

  await page.locator(".top-actions").getByRole("button", { name: "Analyze your highest-risk asset" }).click();
  const governance = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Governed Approval and Action" }) });
  await expect(governance).toContainText("PENDING");
  await expect(governance).toContainText("default__request_asset_inspection");
  await governance.getByLabel("Decision reason").fill("Evaluator reviewed the imported asset evidence.");
  await governance.getByRole("button", { name: "Approve action" }).click();
  await expect(governance).toContainText("APPROVED");
  await governance.getByRole("button", { name: "Execute approved action" }).click();
  await expect(governance.getByLabel("Governed action evidence")).toContainText("SUCCESS");
  await expect(page.locator(".stepper button").filter({ hasText: "Act" })).toContainText("complete");

  const downloadPromise = page.waitForEvent("download");
  await page.locator(".top-actions").getByRole("button", { name: "Export proof report" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("default-asset-reliability-report.md");

  const evaluatorPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Independent evaluator evidence" }) });
  const evidenceButton = evaluatorPanel.getByRole("button", { name: "Export sealed evaluator evidence" });
  await expect(evidenceButton).toBeDisabled();
  await evaluatorPanel.getByLabel("External team ID").fill("browser-external-team");
  await evaluatorPanel.getByLabel("Organization ID").fill("browser-external-org");
  await evaluatorPanel.getByLabel("Deployment ID").fill("browser-deployment-001");
  await evaluatorPanel.getByLabel("Evaluator alias").fill("browser-operator");
  await evaluatorPanel.getByLabel("This team is independent from OntologyOS development.").check();
  await evaluatorPanel.getByLabel("The workflow used this organization's operational data, not the bundled sample scenario.").check();
  await expect(evidenceButton).toBeEnabled();
  const evidenceDownloadPromise = page.waitForEvent("download");
  await evidenceButton.click();
  const evidenceDownload = await evidenceDownloadPromise;
  expect(evidenceDownload.suggestedFilename()).toBe("browser-external-team-ontologyos-evaluation.json");
  await expect(evaluatorPanel.getByRole("status")).toContainText("INCOMPLETE");
  await expect(evaluatorPanel.getByRole("status")).toContainText("oidc authentication required");
  await expect(evaluatorPanel.getByRole("status")).toContainText("own data provenance required");
  await page.screenshot({ path: `test-results/screenshots/${testInfo.project.name}-industrial-connect-to-report.png`, fullPage: true });
});

test("command center monitors background snapshot onboarding", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the background worker workflow once on desktop.");
  test.setTimeout(90_000);
  const assetId = `evaluator_background_assets_${Date.now()}`;
  const created = await page.request.post("/data-assets", { data: {
    id: assetId, project_id: "default", display_name: "Background evaluator assets", kind: "dataset",
    asset_schema: {
      id: "string", name: "string", status: "string", criticality: "string",
      predicted_failure_probability: "number", latitude: "number", longitude: "number"
    },
    records: [
      { id: "background-pump", name: "Background Pump", status: "DEGRADED", criticality: "high", predicted_failure_probability: 0.93, latitude: 37.78, longitude: -122.41 },
      { id: "background-chiller", name: "Background Chiller", status: "RUNNING", criticality: "medium", predicted_failure_probability: 0.18, latitude: 37.79, longitude: -122.40 }
    ]
  } });
  expect(created.ok(), await created.text()).toBeTruthy();

  await page.goto("/workspace/command-center");
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Use your promoted dataset" }) });
  await panel.getByLabel("Promoted dataset ID").fill(assetId);
  await panel.getByLabel("Execution mode").selectOption("background");
  const responsePromise = page.waitForResponse((response) =>
    response.url().includes("/api/v1/industrial/workflows/asset-reliability/onboard") && response.request().method() === "POST"
  );
  await panel.getByRole("button", { name: "Compile and run workflow" }).click();
  const queuedResponse = await responsePromise;
  expect(queuedResponse.status()).toBe(202);
  const queued = await queuedResponse.json() as { resources: { execution_job: string } };
  await expect(panel.getByLabel("Background onboarding status")).toContainText("QUEUED");

  await page.reload();
  await expect(panel.getByLabel("Background onboarding status")).toContainText("QUEUED");

  const worker = await page.request.post("/pipeline-builder/workers/run-next", { data: {
    worker_id: "evaluator-background-worker", job_id: queued.resources.execution_job, lease_seconds: 120
  } });
  expect(worker.ok(), await worker.text()).toBeTruthy();
  await expect(panel.getByLabel("Background onboarding status")).toContainText("SUCCEEDED", { timeout: 15_000 });
  await expect(panel.locator(".industrial-result-summary")).toContainText("2");
  await expect(page.getByText("Background onboarding completed. Snapshot, ontology, risk, and execution evidence are ready.")).toBeVisible();
});

test("responsive workspace navigation stays compact and keyboard operable", async ({ page }, testInfo) => {
  test.skip(!testInfo.project.name.includes("mobile"), "Responsive navigation is exercised in a mobile project.");
  await page.goto("/workspace/ontology");
  const navigation = page.getByRole("navigation", { name: "Workspaces" });
  const menu = page.locator("#primary-navigation");
  const toggle = page.getByRole("button", { name: "Open workspace navigation" });
  await expect(toggle).toBeVisible();
  await expect(menu, "the menu is open before the toggle").toBeHidden();
  await toggle.focus();
  await page.keyboard.press("Enter");
  await expect(navigation).toBeVisible();
  await expect(page.getByRole("button", { name: "Close workspace navigation" })).toBeVisible();
  // GOAL_HOME H7: the menu lists every app by category, in the registry's order.
  const groups = await navigation.locator("[role=group]").evaluateAll((nodes) => nodes.map((group) => ({
    name: document.getElementById(group.getAttribute("aria-labelledby") || "")?.textContent || "",
    apps: Array.from(group.querySelectorAll("button")).map((row) => (row.textContent || "").trim()),
  })));
  expect(groups, "the menu does not list every app by category").toEqual(registry.categories.map((category) => ({
    name: category.label, apps: registry.apps.filter((app) => app.category === category.id).map((app) => app.label),
  })));
  // Escape from a row that leaves with the menu gives focus back to the toggle.
  await navigation.getByRole("button").first().focus();
  await page.keyboard.press("Escape");
  await expect(menu, "Escape left the menu open").toBeHidden();
  await expect(toggle, "Escape did not give focus back to the toggle").toBeFocused();
  await page.keyboard.press("Enter");
  await expect(navigation).toBeVisible();
  await navigation.getByRole("button", { name: /Pipeline Builder/ }).click();
  await expect(page).toHaveURL(/\/workspace\/pipeline$/);
  await expect(menu).toBeHidden();
});

test("builder route transitions release collaboration stream database sessions", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the streaming connection lifecycle stress once on desktop.");
  const suffix = Date.now();
  const builders = [
    { route: "workshop", artifactType: "workshop" },
    { route: "aip", artifactType: "aip_logic" },
    { route: "investigations", artifactType: "investigation_graph" },
    { route: "entity-resolution", artifactType: "entity_resolution" }
  ];
  for (const builder of builders) {
    const response = await page.request.post("/artifacts", { data: {
      id: `stream_lifecycle_${builder.artifactType}_${suffix}`,
      artifact_type: builder.artifactType,
      display_name: `Stream lifecycle ${builder.artifactType} ${suffix}`,
      state: { nodes: [], edges: [] }
    } });
    expect(response.ok()).toBeTruthy();
  }
  for (let cycle = 0; cycle < 5; cycle += 1) {
    for (const builder of builders) {
      await page.goto(`/workspace/${builder.route}`);
      await expect(page.locator(".collaboration-presence")).toBeVisible();
    }
  }
  await page.goto("/workspace/command-center");
  const probes = await Promise.all(Array.from({ length: 20 }, () => page.request.get("/jobs/summary")));
  expect(probes.every((response) => response.ok())).toBeTruthy();
});

test("visual builder reviews and applies a governed change proposal", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful review workflow once on desktop.");
  const suffix = Date.now();
  const artifactId = `browser_review_workshop_${suffix}`;
  const displayName = `Reviewed workshop ${suffix}`;
  const createResponse = await page.request.post("/artifacts", { data: {
    id: artifactId,
    artifact_type: "workshop",
    display_name: displayName,
    state: { nodes: [{
      id: "risk_metric",
      position: { x: 120, y: 100 },
      data: { label: "Risk metric", nodeType: "metric", fields: [] }
    }], edges: [], widgets: [] }
  } });
  expect(createResponse.status()).toBe(201);
  const artifact = await createResponse.json() as { lock_version: number };
  const proposalResponse = await page.request.post(`/api/v1/artifacts/${artifactId}/proposals`, { data: {
    title: "Clarify the risk metric",
    expected_lock_version: artifact.lock_version,
    commands: [{
      command_id: `browser-review-${suffix}`,
      command: "update_node",
      payload: { node_id: "risk_metric", changes: { data: {
        label: "Critical asset risk", nodeType: "metric", fields: []
      } } }
    }]
  } });
  expect(proposalResponse.status()).toBe(201);

  await page.goto("/workspace/workshop");
  await page.getByLabel("Workshop artifact").selectOption({ label: displayName });
  await page.getByRole("tab", { name: /Proposals/ }).click();
  await expect(page.getByText("Clarify the risk metric", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("APPROVED", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByText("APPLIED", { exact: true })).toBeVisible();
  await expect(page.getByText(/Applied reviewed proposal as revision 2/)).toBeVisible();
  await expect(page.getByText("Critical asset risk", { exact: true })).toBeVisible();
});

test("data onboarding previews a live connector with write-only credentials and fetch evidence", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful live connector workflow once on desktop.");
  const server = createServer((request, response) => {
    if (request.headers.authorization !== "Bearer browser-secret") {
      response.writeHead(401).end();
      return;
    }
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify({ records: [
      { asset_id: "browser-live-1", name: "Live Browser Pump", status: "DEGRADED" },
      { asset_id: "browser-live-2", name: "Live Browser Chiller", status: "RUNNING" }
    ] }));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Could not determine connector test server port");
    await page.goto("/workspace/imports");
    await expect(page.getByRole("heading", { name: "Live Connector" })).toBeVisible();
    await page.getByLabel("Source ID").fill(`browser_live_source_${Date.now()}`);
    await page.getByLabel("Base URL").fill(`http://127.0.0.1:${address.port}`);
    await page.getByLabel("Secret (write only)").fill("browser-secret");
    await page.getByRole("button", { name: "Save and Preview" }).click();
    await expect(page.getByText("Live Browser Pump", { exact: true })).toBeVisible();
    // Two records is the whole source: a preview that did not reach its limit says nothing.
    await expect(page.getByRole("note").filter({ hasText: "The preview stops at" })).toHaveCount(0);
    await expect(page.getByText("SUCCEEDED", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Secret (write only)")).toHaveValue("");
    await expect(page.getByRole("row", { name: /s3 AVAILABLE/ })).toBeVisible();
    await expect(page.getByRole("row", { name: /sftp AVAILABLE/ })).toBeVisible();
    await expect(page.getByRole("row", { name: /kafka AVAILABLE/ })).toBeVisible();
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});

test("data onboarding exposes structured S3 configuration without raw credentials", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the structured connector workflow once on desktop.");
  await page.goto("/workspace/imports");
  await page.getByLabel("Adapter").selectOption("s3");
  await expect(page.getByLabel("S3 endpoint URL")).toBeVisible();
  await expect(page.getByLabel("Bucket")).toBeVisible();
  await expect(page.getByLabel("Region")).toBeVisible();
  await expect(page.getByLabel("Object prefix")).toBeVisible();
  await expect(page.getByLabel("Authentication")).toHaveValue("aws");
  await expect(page.getByLabel("Access key ID")).toBeVisible();
  await expect(page.getByLabel("Secret access key (write only)")).toHaveAttribute("type", "password");
  await expect(page.getByLabel("Session token (optional, write only)")).toHaveAttribute("type", "password");
  await expect(page.getByRole("cell", { name: "s3" })).toBeVisible();
  await expect(page.getByRole("row", { name: /s3 AVAILABLE/ })).toBeVisible();
});

test("data onboarding exposes pinned-host SFTP configuration", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the structured connector workflow once on desktop.");
  await page.goto("/workspace/imports");
  await page.getByLabel("Adapter").selectOption("sftp");
  await expect(page.getByLabel("SFTP host")).toBeVisible();
  await expect(page.getByLabel("Port")).toBeVisible();
  await expect(page.getByLabel("Username")).toBeVisible();
  await expect(page.getByLabel("Remote path")).toBeVisible();
  await expect(page.getByLabel("Host key SHA256")).toBeVisible();
  await expect(page.getByLabel("Authentication")).toHaveValue("sftp_password");
  await expect(page.getByLabel("Password", { exact: true })).toHaveAttribute("type", "password");
  await page.getByLabel("Authentication").selectOption("sftp_private_key");
  await expect(page.getByLabel("Private key (write only)")).toBeVisible();
  await expect(page.getByRole("row", { name: /sftp AVAILABLE/ })).toBeVisible();
});

test("data onboarding exposes durable Kafka partition ingestion configuration", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the structured connector workflow once on desktop.");
  await page.goto("/workspace/imports");
  await page.getByLabel("Adapter").selectOption("kafka");
  await expect(page.getByLabel("Bootstrap servers")).toBeVisible();
  await expect(page.getByLabel("Topic")).toBeVisible();
  await expect(page.getByLabel("Security protocol")).toHaveValue("PLAINTEXT");
  await expect(page.getByLabel("Authentication")).toHaveValue("none");
  await page.getByLabel("Security protocol").selectOption("SASL_SSL");
  await expect(page.getByLabel("SASL mechanism")).toBeVisible();
  await expect(page.getByLabel("Authentication")).toHaveValue("kafka_sasl_plain");
  await expect(page.getByLabel("Username")).toBeVisible();
  await expect(page.getByLabel("Password", { exact: true })).toHaveAttribute("type", "password");
  await expect(page.getByRole("row", { name: /kafka AVAILABLE/ })).toBeVisible();
});

test("runtime operations shows durable telemetry, budgets, and SLO controls", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful runtime operations workflow once on desktop.");
  const projectId = `browser-runtime-${Date.now()}`;
  const workerName = `browser-worker-${Date.now()}`;
  const queued = await page.request.post("/jobs", { data: {
    project_id: projectId,
    job_type: "pipeline.preview",
    estimated_compute_seconds: 2,
    estimated_cost_usd: 0.05,
    estimated_records: 10
  } });
  expect(queued.ok()).toBeTruthy();
  const job = await queued.json() as { id: string };
  const claimResponse = await page.request.post("/jobs/claim", { data: { worker_id: workerName, job_id: job.id } });
  const claimed = (await claimResponse.json() as { job: { lease_token: string } }).job;
  await page.request.post(`/jobs/${job.id}/complete`, { data: {
    lease_token: claimed.lease_token,
    result: { compute_seconds: 3, estimated_cost_usd: 0.08, records_out: 12 }
  } });
  await page.request.put("/runtime/observability/budgets", { data: {
    project_id: projectId,
    metric: "executions",
    limit_value: 20,
    window_seconds: 86400,
    enforcement: "HARD",
    enabled: true
  } });
  const sloResponse = await page.request.post("/runtime/observability/slo-policies", { data: {
    project_id: projectId,
    display_name: "Browser availability",
    metric: "availability",
    operator: "gte",
    threshold: 0.99,
    window_seconds: 86400,
    severity: "warning",
    enabled: true
  } });
  const slo = await sloResponse.json() as { id: string };
  await page.request.post(`/runtime/observability/slo-policies/${slo.id}/evaluate`, { data: {} });
  await page.request.put(`/runtime/workers/${workerName}`, { data: {
    project_id: projectId,
    supported_job_types: ["pipeline.preview"],
    max_concurrency: 2,
    labels: { pool: "browser" }
  } });
  await page.request.put(`/runtime/queues/${projectId}`, { data: {
    weight: 2,
    max_concurrency: 5,
    paused: false
  } });

  await page.goto("/workspace/control-panel");
  await page.getByRole("button", { name: "Runtime" }).click();
  await page.getByLabel("Project", { exact: true }).fill(projectId);
  await expect(page.getByRole("heading", { name: "Durable Job Telemetry" })).toBeVisible();
  await expect(page.getByText("pipeline.preview", { exact: true })).toBeVisible();
  await expect(page.getByText("Browser availability", { exact: true })).toBeVisible();
  await expect(page.getByText(workerName, { exact: true })).toBeVisible();
  const fleetPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Worker Fleet" }) });
  await expect(fleetPanel.getByText("ACTIVE", { exact: true })).toBeVisible();
  const queuePanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Queue Policy" }) });
  await expect(queuePanel.getByRole("cell", { name: projectId })).toBeVisible();
  const budgetPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Project Budgets" }) });
  await expect(budgetPanel.getByRole("cell", { name: "executions" })).toBeVisible();
});

test("control panel issues a one-time project worker token and revokes it", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful worker credential workflow once on desktop.");
  const suffix = Date.now();
  const accountId = `browser-worker-${suffix}`;
  await page.goto("/workspace/control-panel");
  await page.getByRole("button", { name: "Auth", exact: true }).click();
  const accountPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Create Worker Service Account" }) });
  await accountPanel.getByLabel("Service account ID").fill(accountId);
  await accountPanel.getByLabel("Display name").fill(`Browser Worker ${suffix}`);
  await accountPanel.getByRole("button", { name: "Create" }).click();
  const tokenPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Issue Project Worker Token" }) });
  await tokenPanel.getByLabel("Service account").selectOption(accountId);
  await tokenPanel.getByLabel("Project ID").fill("default");
  await tokenPanel.getByRole("button", { name: "Issue once" }).click();
  const secretField = tokenPanel.getByLabel("One-time worker token");
  await expect(secretField).toHaveValue(/^tok_.{32,}$/);
  const secret = await secretField.inputValue();
  const apiTokenPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "API Tokens" }) });
  await apiTokenPanel.getByLabel("Token to revoke").selectOption({ label: secret.slice(0, 12) });
  // Exact: since N7d the tokens table is a grid, and its `revoked` column header is a
  // button whose name contains "Revoke".
  await apiTokenPanel.getByRole("button", { name: "Revoke", exact: true }).click();
  // Filtered to this token: in a shared database holding more than forty tokens, the one
  // just issued would otherwise be paged out of sight.
  await apiTokenPanel.locator("details.grid-filters summary").click();
  await apiTokenPanel.getByRole("textbox", { name: "Rows where token_prefix contains", exact: true }).fill(secret.slice(0, 12));
  const revokedTokenRow = apiTokenPanel.getByRole("row").filter({ hasText: secret.slice(0, 12) });
  await expect(revokedTokenRow.getByRole("cell", { name: "true", exact: true })).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Auth", exact: true }).click();
  await expect(page.locator("body")).not.toContainText(secret);
});

test("control panel validates, dry-runs, and restores an integrity-protected snapshot", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful recovery workflow once on desktop.");
  await page.goto("/workspace/control-panel");
  await page.getByRole("button", { name: "Recovery", exact: true }).click();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download snapshot" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/^ontology-platform-.*\.json$/);
  const validationPanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Recovery Validation" }) });
  await expect(validationPanel).toContainText("VALID");
  await expect(validationPanel).toContainText("Resources");
  const controls = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Restore Controls" }) });
  await controls.getByRole("button", { name: "Run dry run" }).click();
  await expect(controls).toContainText("VALIDATED");
  await controls.getByLabel("Type RESTORE to confirm").fill("RESTORE");
  await controls.getByRole("button", { name: "Restore snapshot" }).click();
  await expect(controls).toContainText("IMPORTED");
});

test("control panel exposes human signed-extension onboarding and evidence", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the extension administration acceptance once on desktop.");
  await page.goto("/workspace/control-panel");
  await page.getByRole("button", { name: "Extensions", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Extension Scope" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Vendor Trust Key" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Signed Package" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Active Extensions" })).toBeVisible();
  await expect(page.getByText("signed_sandbox_v1", { exact: true })).toBeVisible();
  await expect(page.getByText("v1", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Register key" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Verify package" })).toBeDisabled();
  await expect(page.locator("body")).not.toContainText("bundle_base64");
});

test("visual builder supports typed configuration, preview, save, and publish", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful builder workflow once on desktop.");
  const source = "metric_" + crypto.randomUUID();
  const dataset = await page.request.post("/data-assets", { data: {
    id: source, display_name: source, records: [{ score: 42 }]
  } });
  expect(dataset.ok()).toBeTruthy();
  const draft = await page.request.post("/artifacts", { data: {
    artifact_type: "workshop", display_name: source, state: { nodes: [], edges: [], widgets: [] }, layout: {}
  } });
  expect(draft.ok()).toBeTruthy();
  await page.goto("/workspace/workshop?artifact=" + (await draft.json()).id);
  const canvas = page.locator(".visual-flow-canvas");
  await expect(canvas).toBeVisible();
  await page.locator(".node-library-list > button").filter({ hasText: "Metric" }).first().click();
  await expect(page.getByRole("heading", { name: "Node settings" })).toBeVisible();
  await page.getByLabel("Data source").fill("asset.risk.score");
  await page.getByLabel("Display label").fill("Asset risk");
  await page.getByLabel("Bind data").selectOption(source);
  await page.getByRole("button", { name: /Save/ }).click();
  await expect(page.locator(".operation-message")).toContainText(/Saved revision/);

  // A revision restore asks before replacing the draft, and Escape writes nothing.
  const history = page.locator("details.version-history").filter({ hasText: "Version history" });
  await history.locator("summary").click();
  const restore = history.locator(".version-row").filter({ hasText: "Revision 1" })
    .getByRole("button", { name: "Restore", exact: true });
  await expect(restore).toBeVisible();
  const restores: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname.endsWith("/versions/1/restore")) restores.push(request.url());
  });
  await restore.click();
  const confirm = page.getByRole("dialog", { name: "Restore revision 1?" });
  await expect(confirm).toBeVisible();
  await expect(confirm).toContainText(/The draft currently holds revision \d+/);
  // A rejected restore keeps the dialog and shows why; Escape then leaves state alone.
  await page.route("**/versions/1/restore", (route) =>
    route.fulfill({ status: 500, json: { detail: "Restore blocked by test." } }));
  await confirm.getByRole("button", { name: "Restore revision 1" }).click();
  await expect(confirm, "a failed restore closed the dialog").toBeVisible();
  await expect(confirm).toContainText("Restore blocked by test.");
  await page.unroute("**/versions/1/restore");
  expect(restores, "a failed restore sent more than one request").toHaveLength(1);
  await page.keyboard.press("Escape");
  await expect(confirm).toBeHidden();
  await page.waitForTimeout(300);
  expect(restores, "closing the restore dialog restored anyway").toHaveLength(1);

  await page.getByRole("button", { name: "Validate graph" }).click();
  const drawer = page.locator(".builder-execution-drawer");
  await expect(drawer).toContainText(/\d+ nodes/);
  // The endpoint returns a structural response; it does not execute. The drawer
  // must not present READY or SUCCEEDED as an execution outcome.
  await expect(drawer).toContainText("Structure check only");
  await expect(drawer).toContainText("Nothing ran");
  await expect(drawer.locator(".preview-row-list")).toContainText("NOT_EXECUTED");
  await expect(drawer).not.toContainText("SUCCEEDED");
  await expect(drawer).not.toContainText("READY");
  await page.getByRole("button", { name: /Publish/ }).click();
  await expect(page.locator(".operation-message")).toContainText(/Published revision/);
});

test("visual builders show collaborators and receive clean remote revisions", async ({ browser }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the multi-user collaboration workflow once on desktop.");
  const contextA = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const contextB = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const pageA = await contextA.newPage();
  const pageB = await contextB.newPage();
  try {
    const suffix = Date.now();
    const created = await pageA.request.post("/artifacts", { data: {
      artifact_type: "workshop",
      display_name: `Collaborative workshop ${suffix}`,
      state: {
        nodes: [{ id: "initial", position: { x: 80, y: 80 }, data: { label: "Initial metric", nodeType: "metric" } }],
        edges: [],
        widgets: []
      }
    } });
    expect(created.ok()).toBeTruthy();
    const artifact = await created.json() as { id: string };

    await Promise.all([pageA.goto("/workspace/workshop"), pageB.goto("/workspace/workshop")]);
    await pageA.getByLabel("Workshop artifact").selectOption(artifact.id);
    await pageB.getByLabel("Workshop artifact").selectOption(artifact.id);
    await expect(pageA.locator(".collaboration-presence")).toContainText("2 editing");
    await expect(pageB.locator(".collaboration-presence")).toContainText("2 editing");
    await expect(pageB.locator(".react-flow__node")).toHaveCount(1);

    await pageA.locator(".node-library-list > button").filter({ hasText: "Metric" }).first().click();
    await pageA.getByRole("button", { name: /Save/ }).click();
    await expect(pageA.locator(".operation-message")).toContainText(/Saved revision/);
    await expect(pageB.locator(".react-flow__node")).toHaveCount(2);
  } finally {
    await contextA.close();
    await contextB.close();
  }
});

test("ontology maps dataset fields with hydrated preview", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ontology mapping workflow once on desktop.");
  await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} });
  await page.goto("/workspace/ontology");
  const mappingPanel = page.locator(".ontology-mapping-panel");
  await expect(mappingPanel.getByRole("heading", { name: "Dataset to Ontology Mapping" })).toBeVisible();
  await mappingPanel.getByLabel("Source dataset").selectOption({ index: 1 });
  await mappingPanel.getByRole("button", { name: "Suggest mappings" }).click();
  await expect(mappingPanel.getByText(/Suggested \d+ compatible field mappings/)).toBeVisible();
  await expect(mappingPanel.getByText(/Hydrated object preview/)).toBeVisible();
});

test("ontology manager publishes and installs a governed package", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the governed package workflow once on desktop.");
  const suffix = Date.now();
  const objectTypeId = `packaged_asset_${suffix}`;
  const displayName = `Packaged Asset ${suffix}`;
  const created = await page.request.post("/object-types", { data: {
    id: objectTypeId,
    display_name: displayName,
    description: "Browser package acceptance type",
    properties: { asset_id: { type: "string", required: true }, status: { type: "string" } }
  } });
  expect(created.ok()).toBeTruthy();

  await page.goto("/workspace/ontology");
  await page.locator(".manager-resource-nav .resource-row").filter({ hasText: displayName }).click();
  const packagePanel = page.locator(".ontology-package-panel");
  await expect(packagePanel).toBeVisible();
  const initialize = packagePanel.getByRole("button", { name: "Initialize workspace" });
  if (await initialize.isVisible()) {
    await initialize.click();
    await expect(packagePanel).toContainText("Package workspace initialized");
  }
  await packagePanel.getByRole("combobox", { name: /^Package/ }).selectOption("");
  await packagePanel.getByRole("button", { name: "Create from selected type" }).click();
  await expect(packagePanel).toContainText("Package created");
  await packagePanel.getByLabel("New version").fill("1.0.0");
  await packagePanel.getByRole("button", { name: "Capture selected type" }).click();
  await expect(packagePanel).toContainText("Captured 1.0.0");
  await packagePanel.getByRole("button", { name: "Publish" }).click();
  await expect(packagePanel).toContainText("Published 1.0.0");
  await packagePanel.getByLabel("Namespace").fill(`browser_${suffix}`);
  await packagePanel.getByRole("button", { name: "Install package" }).click();
  await expect(packagePanel).toContainText("Installed 1.0.0");
});

test("ontology release studio reviews a semantic change before publication", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ontology release workflow once on desktop.");
  const suffix = Date.now();
  const objectTypeId = `release_asset_${suffix}`;
  const displayName = `Release Asset ${suffix}`;
  const created = await page.request.post("/object-types", { data: {
    id: objectTypeId,
    display_name: displayName,
    description: "Browser release acceptance type",
    properties: { asset_id: { type: "string", required: true } }
  } });
  expect(created.ok()).toBeTruthy();

  await page.goto("/workspace/ontology");
  await page.locator(".manager-resource-nav .resource-row").filter({ hasText: displayName }).click();
  await page.getByRole("button", { name: /^releases$/i }).click();
  const studio = page.locator(".ontology-release-studio");
  await expect(studio.getByRole("heading", { name: "Ontology Releases" })).toBeVisible();

  await studio.getByRole("button", { name: "Capture current" }).click();
  await expect(studio.getByRole("status")).toContainText("immutable draft revision");
  const propertyName = `reviewedField${suffix}`;
  await studio.getByLabel("Property API name").fill(propertyName);
  await studio.getByLabel("Reason and description").fill("Browser acceptance evidence for a reviewed additive change.");
  await studio.getByRole("button", { name: "Create change set" }).click();
  await studio.getByRole("button", { name: new RegExp(`^Add ${propertyName}`) }).click();
  await expect(studio.getByText("NON_BREAKING", { exact: true }).first()).toBeVisible();
  await expect(studio.getByRole("heading", { name: "Semantic diff" })).toBeVisible();
  await expect(studio.getByRole("heading", { name: "Migration plan" })).toBeVisible();

  await studio.getByRole("button", { name: "Validate", exact: true }).click();
  await expect(studio.getByRole("button", { name: "Approve", exact: true })).toBeEnabled();
  await studio.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(studio.getByRole("button", { name: "Publish", exact: true })).toBeEnabled();
  await studio.getByRole("button", { name: "Publish", exact: true }).click();
  await expect(studio.getByRole("status")).toContainText("Downstream compatibility has been refreshed");
  await expect(studio.locator(".ontology-revision-history .release-table-row").first()).toBeVisible();

  const consumerId = `browser_release_consumer_${suffix}`;
  const bound = await page.request.post("/api/v1/ontology/contracts/bind", { data: {
    project_id: "default", consumer_kind: "test", consumer_id: consumerId, consumer_version: "1",
    payload: { object_type_id: objectTypeId, properties: [propertyName] }
  } });
  expect(bound.ok()).toBeTruthy();
  await studio.getByRole("button", { name: "Refresh", exact: true }).click();
  const contractHealth = studio.getByRole("region", { name: "Downstream Contract Health" });
  await expect(contractHealth).toContainText(consumerId);
  await expect(contractHealth).toContainText("CURRENT");

  await studio.getByLabel("Operation").selectOption("archive_property");
  await studio.getByLabel("Property API name").fill(propertyName);
  await studio.getByLabel("Reason and description").fill("Browser acceptance for a governed breaking ontology change.");
  await studio.getByRole("button", { name: "Create change set" }).click();
  await studio.getByRole("button", { name: new RegExp(`^Archive ${propertyName}`) }).click();
  await studio.getByRole("button", { name: "Validate", exact: true }).click();
  const affectedConsumers = studio.getByRole("heading", { name: "Affected consumers" }).locator("..");
  await expect(affectedConsumers).toBeVisible();
  await expect(affectedConsumers.getByText(consumerId, { exact: false })).toBeVisible();
  await studio.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(studio.getByRole("button", { name: "Publish", exact: true })).toBeDisabled();
  await studio.getByRole("checkbox", { name: /reviewed the migration plan/i }).check();
  await expect(studio.getByRole("button", { name: "Publish", exact: true })).toBeEnabled();
  await studio.getByRole("button", { name: "Publish", exact: true }).click();
  await expect(studio.getByRole("status")).toContainText("Downstream compatibility has been refreshed");
  await expect(contractHealth).toContainText("FAIL");
  await expect(contractHealth).toContainText("BROKEN");
  await expect(contractHealth).toContainText(consumerId);

  // Restoring an earlier revision asks first, reports a failure in place, and closes
  // only after the server confirms the write.
  const history = studio.locator(".ontology-revision-history");
  const superseded = history.locator(".release-table-row").filter({ hasText: "SUPERSEDED" }).first();
  const restoreButton = superseded.getByRole("button", { name: "Restore", exact: true });
  await expect(restoreButton).toBeEnabled();
  await restoreButton.click();
  const confirm = page.getByRole("dialog", { name: /Restore production from revision \d+\?/ });
  await expect(confirm).toBeVisible();
  await expect(confirm).toContainText(/Production currently serves revision \d+/);
  await page.route("**/ontology/environments/production/rollback", (route) =>
    route.fulfill({ status: 500, json: { detail: "Restore blocked by test." } }));
  await confirm.getByRole("button", { name: /^Restore revision/ }).click();
  await expect(confirm, "a failed restore closed the dialog").toBeVisible();
  await expect(confirm).toContainText("Restore blocked by test.");
  await page.unroute("**/ontology/environments/production/rollback");
  await confirm.getByRole("button", { name: /^Restore revision/ }).click();
  await expect(confirm).toBeHidden();
  await expect(studio.getByRole("status")).toContainText("Production restored from revision");
});

test("ontology health center evaluates, remediates, and simulates policy", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ontology health workflow once on desktop.");
  const suffix = Date.now();
  const objectTypeId = `health_browser_asset_${suffix}`;
  const displayName = `Health Browser Asset ${suffix}`;
  const assetId = `health_browser_dataset_${suffix}`;
  expect((await page.request.post("/object-types", { data: {
    id: objectTypeId, display_name: displayName, description: "Browser health acceptance object",
    properties: { assetId: { type: "string" }, name: { type: "string" } }
  } })).ok()).toBeTruthy();
  expect((await page.request.put(`/ontology/object-types/${objectTypeId}/profile`, { data: {
    api_name: `HealthBrowserAsset${suffix}`, primary_key: "assetId", title_key: "name",
    properties: { assetId: { base_type: "string", required: true }, name: { base_type: "string", required: true } }
  } })).ok()).toBeTruthy();
  expect((await page.request.post("/data-assets", { data: {
    id: assetId, display_name: displayName, kind: "dataset", asset_schema: {}, records: [{ assetId: "HB-1", name: "Browser pump" }]
  } })).ok()).toBeTruthy();
  expect((await page.request.post("/objects", { data: {
    id: `${objectTypeId}_1`, object_type_id: objectTypeId, source_asset_id: assetId,
    properties: { assetId: "HB-1", name: "Browser pump" }
  } })).ok()).toBeTruthy();

  await page.goto("/workspace/ontology");
  await page.locator(".manager-resource-nav .resource-row").filter({ hasText: displayName }).click();
  await page.getByRole("button", { name: /^health center$/i }).click();
  const center = page.locator(".ontology-health-center");
  await expect(center.getByRole("heading", { name: "Ontology Health Center" })).toBeVisible();
  await center.getByRole("button", { name: "Run health check" }).click();
  await expect(center.getByRole("status")).toContainText("Health evaluation completed: WARN");
  await expect(center.getByText("No configured object view", { exact: true })).toBeVisible();
  await center.getByRole("button", { name: "Generate view" }).click();
  await expect(center.getByRole("status")).toContainText("Standard object view generated and published");
  await expect(center.getByText("No configured object view", { exact: true })).toHaveCount(0);
  await center.getByRole("button", { name: "Simulate", exact: true }).click();
  await expect(center.locator(".policy-decision-card")).toContainText("DENY");
  await expect(center.locator(".policy-decision-card")).toContainText("Denied by policy rule");
});

test("ontology schema registry publishes a revision and downloads source and an installable package", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful schema registry workflow once on desktop.");
  const suffix = Date.now();
  const objectTypeId = `registry_browser_asset_${suffix}`;
  const displayName = `Registry Browser Asset ${suffix}`;
  expect((await page.request.post("/object-types", { data: {
    id: objectTypeId, display_name: displayName, description: "Browser registry contract",
    properties: { assetId: { type: "string" }, name: { type: "string" } }
  } })).ok()).toBeTruthy();
  expect((await page.request.put(`/ontology/object-types/${objectTypeId}/profile`, { data: {
    api_name: `RegistryBrowserAsset${suffix}`, primary_key: "assetId", title_key: "name",
    properties: { assetId: { base_type: "string", required: true }, name: { base_type: "string", required: true } }
  } })).ok()).toBeTruthy();
  const createdChange = await page.request.post("/ontology/change-sets", { data: {
    project_id: "default", title: `Registry browser baseline ${suffix}`, changes: []
  } });
  expect(createdChange.ok()).toBeTruthy();
  const change = await createdChange.json();
  expect((await page.request.post(`/ontology/change-sets/${change.id}/validate`)).ok()).toBeTruthy();
  expect((await page.request.post(`/ontology/change-sets/${change.id}/decision`, { data: { approve: true } })).ok()).toBeTruthy();
  const publication = await page.request.post(`/ontology/change-sets/${change.id}/publish`, { data: { environment: "production" } });
  expect(publication.ok()).toBeTruthy();
  const published = await publication.json();
  const revisionId = published.revision.id as string;
  const version = `1.0.${suffix}`;

  await page.goto("/workspace/ontology");
  await page.locator(".manager-resource-nav .resource-row").filter({ hasText: displayName }).click();
  await page.getByRole("button", { name: /^schema registry$/i }).click();
  const registry = page.getByRole("region", { name: "Ontology schema registry" });
  await expect(registry.getByRole("heading", { name: "Schema Registry" })).toBeVisible();
  await registry.getByLabel("Published revision").selectOption(revisionId);
  await registry.getByLabel("Semantic version").fill(version);
  await registry.getByRole("button", { name: "Check compatibility" }).click();
  // Scoped to the registry's own status line: since N7d the compatibility table is a
  // grid, and a grid with rows carries a second `role="status"`, its rows status.
  const registryStatus = registry.locator('.registry-status[role="status"]');
  await expect(registryStatus).toContainText(/Compatibility result: (NON_BREAKING|NO_CHANGE)/);
  await registry.getByRole("button", { name: "Publish registry" }).click();
  await expect(registryStatus).toContainText(`Published production registry version ${version}`);
  await expect(registry.getByRole("button", { name: new RegExp(`${version} production`) })).toBeVisible();
  const sourceDownloadPromise = page.waitForEvent("download");
  await registry.getByRole("button", { name: "TypeScript source" }).click();
  const sourceDownload = await sourceDownloadPromise;
  expect(sourceDownload.suggestedFilename()).toBe("ontology.ts");

  const packageButton = registry.getByRole("button", { name: "Download .tgz" });
  await expect(packageButton).toBeVisible();
  await expect(registry.getByText(/@ontologyos\/default-production/)).toBeVisible();
  const packageDownloadPromise = page.waitForEvent("download");
  await packageButton.click();
  const packageDownload = await packageDownloadPromise;
  expect(packageDownload.suggestedFilename()).toBe(`ontologyos-default-production-${version}.tgz`);
  await expect(registryStatus).toContainText("Downloaded installable @ontologyos/default-production");
});

test("pipeline creates a graph and accepts a dragged node", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful pipeline workflow once on desktop.");
  await page.goto("/workspace/pipeline");
  await page.getByRole("button", { name: "New pipeline" }).click();
  await expect(page.getByText(/Pipeline draft created/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Validate", exact: true })).toBeEnabled();
  const canvas = page.locator(".pipeline-canvas");
  const source = page.getByRole("button", { name: "Input Dataset input" });
  const canvasBox = await canvas.boundingBox();
  const sourceBox = await source.boundingBox();
  expect(canvasBox).not.toBeNull();
  expect(sourceBox).not.toBeNull();

  // A real mouse drag, moved in steps.
  //
  // This used to synthesise `dragstart`/`dragover`/`drop` with a hand-made
  // `DataTransfer`, which proved that handlers with those names existed and
  // nothing about whether a person could drag anything -- and it was the flakiest
  // test in the suite. The palette now drags through `@dnd-kit`, whose pointer
  // sensor waits for 8px of real movement before it activates, so a synthetic
  // event pair cannot start it and the steps below are not decoration.
  await page.mouse.move((sourceBox?.x || 0) + (sourceBox?.width || 0) / 2,
                        (sourceBox?.y || 0) + (sourceBox?.height || 0) / 2);
  await page.mouse.down();
  // The middle of the canvas, not a fixed offset into it. `+360` was inside the
  // canvas until panes made it resizable, and then landed on a panel in the pane
  // beside it -- a coordinate that encodes one layout cannot survive a layout
  // people rearrange.
  const targetX = (canvasBox?.x || 0) + (canvasBox?.width || 0) / 2;
  const targetY = (canvasBox?.y || 0) + (canvasBox?.height || 0) / 3;
  for (let step = 1; step <= 8; step += 1) {
    await page.mouse.move((sourceBox?.x || 0) + ((targetX - (sourceBox?.x || 0)) * step) / 8,
                          (sourceBox?.y || 0) + ((targetY - (sourceBox?.y || 0)) * step) / 8);
  }
  await page.mouse.up();

  await expect(canvas.locator(".pipeline-node")).toHaveCount(1);
  await expect(page.getByText(/Added input_dataset at drop location/)).toBeVisible();
});

test("a new pipeline takes nothing from the last one's late answer", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful pipeline workflow once on desktop.");
  // The test above failed now and then in long runs, with the canvas showing four
  // nodes and then none. The page opens on the pipeline updated last, and its
  // canvas answer selects that pipeline's first node. On a slow server that answer
  // and New pipeline's arrive together, the old one last. This holds both and lets
  // them land in that order, and holds the new pipeline's own canvas until after
  // the drop, which is the long run's timing made certain.
  const older = await (await page.request.post("/pipeline-builder/graphs", { data: {
    display_name: "The pipeline before", description: "", nodes: [], edges: [], parameters: {}, status: "DRAFT"
  } })).json();
  // Updated last is to the second, so a pipeline from the test before can tie with
  // this one and be opened instead. Add a node until this is the one the page opens.
  await expect.poll(async () => {
    expect((await page.request.post(`/pipeline-builder/graphs/${older.id}/nodes`, { data: {
      node_type: "input_dataset", position: { x: 120, y: 120 }, actor: "evaluator"
    } })).ok()).toBeTruthy();
    return (await (await page.request.get("/ui-state/pipeline")).json()).selected_canvas?.graph.id;
  }, { intervals: [1100], timeout: 10_000 }).toBe(older.id);

  const gate = () => {
    let open!: () => void;
    const opened = new Promise<void>((resolve) => (open = resolve));
    return { open, opened };
  };
  const olderSent = gate(), olderLands = gate(), createSent = gate(), createLands = gate(), newCanvasLands = gate();
  let olderHeld = false;
  let createdId = "";
  await page.route("**/ui-state/pipeline/*/canvas*", async (route) => {
    const url = route.request().url();
    if (!olderHeld && url.includes(older.id)) {
      olderHeld = true;
      const response = await route.fetch();
      olderSent.open();
      await olderLands.opened;
      return route.fulfill({ response });
    }
    if (createdId && url.includes(createdId)) {
      await newCanvasLands.opened;
      return route.continue();
    }
    return route.continue();
  });
  await page.route("**/pipeline-builder/graphs", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    const response = await route.fetch();
    createdId = (await response.json()).id;
    createSent.open();
    await createLands.opened;
    return route.fulfill({ response });
  });
  const creates: string[] = [];
  page.on("response", (response) => {
    const request = response.request();
    if (request.method() === "POST" && /\/pipeline-builder\/graphs\/[^/]+\/nodes$/.test(response.url())) {
      creates.push(`${response.status()} from ${JSON.parse(request.postData() || "{}").connect_from_node_id ?? "nothing"}`);
    }
  });

  await page.goto("/workspace/pipeline");
  await olderSent.opened;
  await page.getByRole("button", { name: "New pipeline" }).click();
  await createSent.opened;
  createLands.open();
  olderLands.open();
  await expect(page.getByText(/Pipeline draft created/)).toBeVisible();

  const canvas = page.locator(".pipeline-canvas");
  await expect(canvas.locator(".pipeline-node"), "the new draft shows the last pipeline's node").toHaveCount(0);
  await expect(page.getByRole("button", { name: "Delete node" }),
    "the new draft offers to delete the last pipeline's node").toBeDisabled();

  const source = page.getByRole("button", { name: "Input Dataset input" });
  const canvasBox = await canvas.boundingBox();
  const sourceBox = await source.boundingBox();
  const startX = (sourceBox?.x || 0) + (sourceBox?.width || 0) / 2;
  const startY = (sourceBox?.y || 0) + (sourceBox?.height || 0) / 2;
  const targetX = (canvasBox?.x || 0) + (canvasBox?.width || 0) / 2;
  const targetY = (canvasBox?.y || 0) + (canvasBox?.height || 0) / 3;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  for (let step = 1; step <= 8; step += 1) {
    await page.mouse.move(startX + ((targetX - startX) * step) / 8, startY + ((targetY - startY) * step) / 8);
  }
  await page.mouse.up();

  await expect(canvas.locator(".pipeline-node"), "the drop made no node").toHaveCount(1);
  expect(creates, "the drop connected from the last pipeline's node").toEqual(["200 from nothing"]);
  newCanvasLands.open();
  await expect(page.getByText(/Added input_dataset at drop location/)).toBeVisible();
  await expect(canvas.locator(".pipeline-node")).toHaveCount(1);
});

test("a drop the server refuses says so", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful pipeline workflow once on desktop.");
  // A refused drop threw past its handler: the strip kept `Adding ...` and the
  // canvas kept nothing, so the drop simply did not happen as far as anyone could see.
  await page.route(/\/pipeline-builder\/graphs\/[^/]+\/nodes$/, (route) => route.request().method() === "POST"
    ? route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "Graph is locked for review" }) })
    : route.continue());
  await page.goto("/workspace/pipeline");
  await page.getByRole("button", { name: "New pipeline" }).click();
  await expect(page.getByText(/Pipeline draft created/)).toBeVisible();
  const canvas = page.locator(".pipeline-canvas");
  await expect(canvas.locator(".pipeline-node")).toHaveCount(0);

  const source = page.getByRole("button", { name: "Input Dataset input" });
  const canvasBox = await canvas.boundingBox();
  const sourceBox = await source.boundingBox();
  const startX = (sourceBox?.x || 0) + (sourceBox?.width || 0) / 2;
  const startY = (sourceBox?.y || 0) + (sourceBox?.height || 0) / 2;
  const targetX = (canvasBox?.x || 0) + (canvasBox?.width || 0) / 2;
  const targetY = (canvasBox?.y || 0) + (canvasBox?.height || 0) / 3;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  for (let step = 1; step <= 8; step += 1) {
    await page.mouse.move(startX + ((targetX - startX) * step) / 8, startY + ((targetY - startY) * step) / 8);
  }
  await page.mouse.up();

  await expect(page.locator(".strip-message"), "a refused drop said nothing").toContainText(
    /Could not add input_dataset: .*locked for review/);
  await expect(canvas.locator(".pipeline-node")).toHaveCount(0);
});

test("pipeline preview runs through durable worker evidence", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful Pipeline execution workflow once on desktop.");
  const suffix = Date.now();
  const assetId = `browser_async_asset_${suffix}`;
  const graphId = `browser_async_pipeline_${suffix}`;
  const graphName = `Browser async pipeline ${suffix}`;
  await page.request.post("/data-assets", { data: {
    id: assetId,
    display_name: "Browser async assets",
    kind: "dataset",
    asset_schema: {},
    records: [{ id: "asset-1", risk: 91 }, { id: "asset-2", risk: 35 }]
  } });
  await page.request.post("/pipeline-builder/graphs", { data: {
    id: graphId,
    display_name: graphName,
    nodes: [
      { id: "input", type: "input_dataset", config: { asset_id: assetId } },
      { id: "filter", type: "filter", config: { field: "risk", operator: "gte", value: 80 } },
      { id: "output", type: "dataset_output", config: { asset_id: `${assetId}_output` } }
    ],
    edges: [{ source: "input", target: "filter" }, { source: "filter", target: "output" }]
  } });
  await page.goto("/workspace/pipeline");
  await page.locator(".output-rail .resource-row").filter({ hasText: graphName }).click();
  await expect(page.locator(".workspace-header")).toContainText(graphName);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  const execution = page.locator(".pipeline-execution-state");
  await expect(execution).toContainText("SUCCEEDED");
  await expect(execution.locator("progress")).toHaveAttribute("value", "100");
  await execution.getByText("Execution events").click();
  await expect(execution).toContainText("job.progress");
  await expect(page.locator(".workbench-status-strip")).toContainText(/preview succeeded/i);
});

test("pipeline deploys an immutable snapshot through visible partition-worker controls", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the distributed Pipeline workflow once on desktop.");
  const suffix = Date.now();
  const assetId = `browser_distributed_asset_${suffix}`;
  const graphId = `browser_distributed_pipeline_${suffix}`;
  const graphName = `Browser distributed pipeline ${suffix}`;
  const snapshotRoot = join(tmpdir(), "ontology-platform-snapshots");
  mkdirSync(snapshotRoot, { recursive: true });
  const fixture = mkdtempSync(join(snapshotRoot, "browser-partitions-"));
  try {
    // Fourth place this repository assumed `python` is a command. It is not, on a
    // stock macOS or a modern Linux, and this one surfaced as `spawnSync python
    // ENOENT` -- a test reporting a missing interpreter as a product failure. The
    // repository venv is preferred because it is the only one carrying the pins.
    const pythonCandidates = [
      process.env.PYTHON_BIN,
      "../oms/venv/bin/python",
      "../.venv/bin/python",
    ].filter((candidate): candidate is string => Boolean(candidate));
    const python =
      pythonCandidates.find(
        (candidate) => candidate === process.env.PYTHON_BIN || existsSync(candidate),
      ) ?? "python3";
    execFileSync(python, ["-c", [
      "import pathlib, sys",
      "import pyarrow as pa",
      "import pyarrow.parquet as pq",
      "root = pathlib.Path(sys.argv[1])",
      "root.mkdir(parents=True, exist_ok=True)",
      "for index in range(4):",
      "    rows = [{'asset_id': f'asset-{index}-high', 'score': 90 + index}, {'asset_id': f'asset-{index}-low', 'score': 20 + index}]",
      "    pq.write_table(pa.Table.from_pylist(rows), root / f'part-{index:03d}.parquet', compression='zstd')"
    ].join("\n"), fixture]);
    expect((await page.request.post("/data-assets", { data: {
      id: assetId, display_name: graphName, kind: "dataset", asset_schema: {}, records: []
    } })).ok()).toBeTruthy();
    const registeredResponse = await page.request.post(`/api/v1/datasets/${assetId}/snapshots/register`, { data: {
      storage_uri: pathToFileURL(fixture).href, storage_format: "parquet"
    } });
    const registeredBody = await registeredResponse.text();
    expect(registeredResponse.ok(), registeredBody).toBeTruthy();
    const snapshot = JSON.parse(registeredBody) as { id: string };
    expect((await page.request.post("/pipeline-builder/graphs", { data: {
      id: graphId, display_name: graphName,
      nodes: [
        { id: "input", type: "input_dataset", config: { asset_id: assetId, snapshot_id: snapshot.id } },
        { id: "filter", type: "filter", config: { field: "score", operator: "gte", value: 80 } },
        { id: "output", type: "dataset_output", config: { asset_id: `${assetId}_output` } }
      ],
      edges: [{ source: "input", target: "filter" }, { source: "filter", target: "output" }]
    } })).ok()).toBeTruthy();

    await page.goto("/workspace/pipeline");
    await page.locator(".output-rail .resource-row").filter({ hasText: graphName }).click();
    await page.getByLabel("Engine").selectOption("duckdb");
    await page.getByLabel("Delivery strategy").selectOption("partitioned");
    await page.getByLabel("Maximum partitions").fill("3");
    await page.getByRole("button", { name: "Deploy", exact: true }).click();
    const execution = page.locator(".pipeline-execution-state");
    await expect(execution).toContainText("SUCCEEDED", { timeout: 30_000 });
    await expect(execution).toContainText("partitioned");
    const partitions = execution.getByText("Partition jobs (3)").locator("xpath=..");
    await expect(partitions).toBeVisible();
    await expect(partitions.locator("tbody tr")).toHaveCount(3);
    await expect(partitions.locator("tbody")).toContainText("pipeline.duckdb.partition");
    await expect(partitions.locator("tbody")).not.toContainText("FAILED");

    const jobId = (await execution.locator("dt", { hasText: "job id" }).locator("xpath=following-sibling::dd").textContent())?.trim();
    expect(jobId).toBeTruthy();
    // Ask the job, rather than infer it from the panel. The panel reporting
    // SUCCEEDED means the partition jobs finished; it does not mean the job record
    // queried here has. complete_job writes status and result in one transaction,
    // so SUCCEEDED does imply a readable result -- the faulty step was this test
    // reading the record before it reached that state, on the strength of what the
    // UI said about something else. Flaky on macOS, and it failed both attempts on
    // a slower CI runner, which is the same race arriving reliably.
    let job!: { status: string; result: { row_count: number; output_snapshot: { id: string } } };
    await expect.poll(async () => {
      const response = await page.request.get(`/jobs/${jobId}`);
      if (!response.ok()) return "unreadable";
      job = await response.json();
      return job.status;
    }, { timeout: 30_000 }).toBe("SUCCEEDED");
    expect(job.result.row_count).toBe(4);
    const outputRows = await page.request.post(`/api/v1/dataset-snapshots/${job.result.output_snapshot.id}/query`, { data: {
      fields: ["asset_id", "score"], order_by: "asset_id", limit: 20
    } });
    expect(outputRows.ok()).toBeTruthy();
    expect(((await outputRows.json()) as { rows: unknown[] }).rows).toHaveLength(4);
  } finally {
    rmSync(fixture, { recursive: true, force: true });
  }
});

test("pipeline ontology output previews and persists contract evidence", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ontology contract workflow once on desktop.");
  const suffix = Date.now();
  const assetId = `browser_contract_asset_${suffix}`;
  const objectTypeId = `browser_contract_type_${suffix}`;
  const graphId = `browser_contract_graph_${suffix}`;
  const graphName = `Browser ontology contract ${suffix}`;
  expect((await page.request.post("/data-assets", { data: {
    id: assetId, display_name: graphName, kind: "dataset", asset_schema: {},
    records: [{ asset_id: `BC-${suffix}-1`, name: "Valid asset" }, { asset_id: `BC-${suffix}-2`, name: null }]
  } })).ok()).toBeTruthy();
  expect((await page.request.post("/object-types", { data: {
    id: objectTypeId, display_name: graphName, description: "Browser contract target",
    properties: { assetId: { type: "string" }, name: { type: "string" } }
  } })).ok()).toBeTruthy();
  expect((await page.request.put(`/ontology/object-types/${objectTypeId}/profile`, { data: {
    api_name: `BrowserContract${suffix}`, primary_key: "assetId", title_key: "name",
    properties: { assetId: { base_type: "string", required: true }, name: { base_type: "string", required: true } }
  } })).ok()).toBeTruthy();
  const environmentsResponse = await page.request.get("/ontology/environments?project_id=default");
  expect(environmentsResponse.ok()).toBeTruthy();
  const environments = await environmentsResponse.json() as Array<{ name: string; current_revision_id?: string | null }>;
  const activeRevisionId = environments.find((item) => item.name === "production")?.current_revision_id;
  const contractRelease = await page.request.post("/ontology/change-sets", { data: {
    project_id: "default", title: `Publish ${graphName}`,
    ...(activeRevisionId ? { base_revision_id: activeRevisionId } : {}),
    changes: activeRevisionId ? [{
      operation: "add_object_type",
      resource: {
        id: objectTypeId, display_name: graphName, description: "Browser contract target",
        primary_key: "assetId", title_key: "name", status: "ACTIVE",
        properties: { assetId: { base_type: "string", required: true }, name: { base_type: "string", required: true } }
      }
    }] : []
  } });
  expect(contractRelease.ok()).toBeTruthy();
  const contractChange = await contractRelease.json() as { id: string };
  expect((await page.request.post(`/ontology/change-sets/${contractChange.id}/validate`)).ok()).toBeTruthy();
  expect((await page.request.post(`/ontology/change-sets/${contractChange.id}/decision`, { data: { approve: true } })).ok()).toBeTruthy();
  expect((await page.request.post(`/ontology/change-sets/${contractChange.id}/publish`, { data: { environment: "production" } })).ok()).toBeTruthy();
  expect((await page.request.post("/pipeline-builder/graphs", { data: {
    id: graphId, display_name: graphName, nodes: [
      { id: "input", type: "input_dataset", label: "Contract input", position: { x: 80, y: 120 }, config: { asset_id: assetId } },
      { id: "ontology", type: "ontology_output", label: "Contract ontology output", position: { x: 390, y: 120 }, config: {
        object_type_id: objectTypeId, primary_key: "asset_id",
        property_mapping: { asset_id: "assetId", name: "name" }, write_mode: "upsert",
        on_error: "quarantine", quarantine_asset_id: `${assetId}_quarantine`, source_asset_id: assetId
      } }
    ], edges: [{ source: "input", target: "ontology" }]
  } })).ok()).toBeTruthy();

  await page.goto("/workspace/pipeline");
  await page.locator(".output-rail .resource-row").filter({ hasText: graphName }).click();
  await page.getByRole("button", { name: /Contract ontology output 2 rows ontology_output/ }).click();
  const contract = page.getByRole("region", { name: "Ontology output contract" });
  await expect(contract).toContainText("PARTIAL");
  await expect(contract).toContainText("1 contract issue");
  await expect(contract).toContainText("Required ontology property is missing");
  await page.getByRole("button", { name: "Deploy", exact: true }).click();
  await expect(page.locator(".pipeline-execution-state")).toContainText("SUCCEEDED");
  await expect(page.getByRole("heading", { name: "Ontology Contracts" }).locator("xpath=.." )).toContainText("WARN");
  await expect(page.getByRole("button", { name: new RegExp(`${objectTypeId} ontology PARTIAL`) })).toBeVisible();
  // The latest run's contract names its quarantine dataset, which opens in Data & Media, the view
  // that reads ?dataset= (GOAL_FOUNDATIONS A6); before, the link pointed at the imports view, which
  // reads nothing. The panel shows the preview contract while the node has one, so the node's
  // details are served without it here, and the panel falls back to the latest run's.
  await page.route((url) => url.pathname === `/ui-state/pipeline/${graphId}/nodes/ontology/details`, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    delete body.metadata.ontology_contract;
    await route.fulfill({ response, json: body });
  });
  await page.getByRole("button", { name: /^Contract input/ }).click();
  await page.getByRole("button", { name: /^Contract ontology output/ }).click();
  await expect(contract).toContainText("latest run");
  await expect(contract.getByRole("link", { name: "Open quarantine dataset" }))
    .toHaveAttribute("href", `/workspace/data-media?dataset=${assetId}_quarantine`);
});

test("AIP agent runtime exposes durable policy and citation evidence", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful agent execution workflow once on desktop.");
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const suffix = Date.now();
  const objectTypeId = `browser_incident_${suffix}`;
  const objectId = `browser_incident_object_${suffix}`;
  const actionId = `browser_escalate_${suffix}`;
  const agentId = `browser_agent_${suffix}`;
  await page.request.post("/object-types", { data: {
    id: objectTypeId,
    display_name: "Browser incident",
    properties: { severity: { type: "string" } }
  } });
  await page.request.post("/objects", { data: {
    id: objectId,
    object_type_id: objectTypeId,
    properties: { severity: "critical" }
  } });
  await page.request.post("/action-types", { data: {
    id: actionId,
    display_name: "Browser escalation",
    parameters: { incident_id: { type: "string", required: true } },
    rules: { requires_approval: true }
  } });
  await page.request.post("/agents", { data: {
    id: agentId,
    display_name: `Browser Agent ${suffix}`,
    description: "A governed browser-test agent",
    allowed_object_types: [objectTypeId],
    allowed_actions: [actionId]
  } });
  await page.request.put(`/aip/agents/${agentId}/tools`, { data: {
    tools: [
      { name: "find incident", type: "object_query", object_type_id: objectTypeId, trigger: "incident" },
      { name: "escalate", type: "action", action_type_id: actionId, trigger: "escalate" }
    ],
    retrieval: { ontology: [objectTypeId] }
  } });
  await page.request.post("/artifacts", { data: {
    artifact_type: "aip_logic",
    display_name: `Browser AIP Logic ${suffix}`,
    state: { nodes: [{ id: "query", type: "object_query", position: { x: 120, y: 120 }, data: { nodeType: "object_query", label: "Query incidents" } }], edges: [] }
  } });

  await page.goto("/workspace/aip");
  await expect(page.locator(".app-shell"), pageErrors.join("\n")).toBeVisible();
  await page.waitForTimeout(1000);
  expect(pageErrors).toEqual([]);
  const runtime = page.locator(".agent-runtime-panel");
  await expect(runtime).toBeVisible();
  await runtime.getByLabel("Agent").selectOption(agentId);
  await runtime.getByLabel("Instruction").fill("escalate the critical incident");
  await runtime.getByRole("button", { name: "Add parameter" }).click();
  await runtime.getByLabel("Parameter 1 name").fill("incident_id");
  await runtime.getByLabel("Parameter 1 value").fill(objectId);
  await expect(runtime.getByLabel("Execution mode")).toHaveValue("graph");
  await runtime.getByRole("button", { name: "Run agent" }).click();
  await expect(runtime.locator(".agent-job-state")).toContainText("SUCCEEDED");
  const taskGraph = runtime.getByLabel("Agent task graph");
  await expect(taskGraph).toContainText("2 independently retryable tool stages");
  await expect(taskGraph.locator("tbody tr")).toHaveCount(4);
  await expect(taskGraph).toContainText("Context");
  await expect(taskGraph).toContainText("Synthesis");
  await expect(runtime).toContainText("APPROVAL_REQUIRED");
  await expect(runtime).toContainText("1 objects retrieved");
  await expect(runtime).toContainText("Approval ");
  await expect(runtime.locator(".agent-event-strip")).toContainText("succeeded");
});

test("platform graph supports selection, dragging, and neighborhood exploration", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful graph workflow once on desktop.");
  await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} });
  await page.goto("/workspace/graph");
  const canvas = page.locator(".platform-graph-canvas");
  const firstNode = canvas.locator(".react-flow__node").first();
  await expect(firstNode).toBeVisible();
  await firstNode.click();
  await expect(page.getByRole("button", { name: "Neighbors" })).toBeEnabled();
  const before = await firstNode.boundingBox();
  expect(before).not.toBeNull();
  await page.mouse.move((before?.x || 0) + (before?.width || 0) / 2, (before?.y || 0) + (before?.height || 0) / 2);
  await page.mouse.down();
  await page.mouse.move((before?.x || 0) + (before?.width || 0) / 2 + 120, (before?.y || 0) + (before?.height || 0) / 2 + 80, { steps: 12 });
  await page.mouse.up();
  const after = await firstNode.boundingBox();
  expect(after).not.toBeNull();
  expect(Math.abs((after?.x || 0) - (before?.x || 0)) + Math.abs((after?.y || 0) - (before?.y || 0))).toBeGreaterThan(5);
  await expect(page.getByRole("heading", { name: "Selected Resource" })).toBeVisible();
});

test("ontology relationship designer creates a governed link by connecting ports", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the stateful ontology relationship workflow once on desktop.");
  await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} });
  await page.goto("/workspace/ontology");
  const canvas = page.locator(".ontology-relationship-canvas");
  await expect(canvas).toBeVisible();
  const graphNodes = canvas.locator(".react-flow__node");
  expect(await graphNodes.count()).toBeGreaterThan(1);
  const nodeIds = await graphNodes.evaluateAll((items) => items.map((item) => item.getAttribute("data-id") || "").filter(Boolean));
  const existingLinks = await (await page.request.get("/link-types")).json() as Array<{ source_object_type_id: string; target_object_type_id: string }>;
  const openPair = nodeIds.flatMap((source) => nodeIds.filter((target) => source !== target).map((target) => ({ source, target })))
    .find((pair) => !existingLinks.some((link) => link.source_object_type_id === pair.source && link.target_object_type_id === pair.target));
  expect(openPair).toBeDefined();
  const sourceHandle = canvas.locator(`.react-flow__node[data-id="${openPair?.source}"] .react-flow__handle.source`);
  const targetHandle = canvas.locator(`.react-flow__node[data-id="${openPair?.target}"] .react-flow__handle.target`);
  await sourceHandle.dragTo(targetHandle, { force: true });
  // Scoped to the designer. Since the ontology manager moved onto panes its pane
  // grips have a DndContext of their own, and dnd-kit's live region is a second
  // `role="status"` on the page -- an accessibility region every drag surface
  // carries, and the reason an unscoped `getByRole("status")` became ambiguous.
  await expect(page.locator(".ontology-relationship-designer").getByRole("status"))
    .toContainText("Relationship created and audited");
  await expect(canvas.locator(".react-flow__edge")).not.toHaveCount(0);
  const actionName = `Review asset ${Date.now()}`;
  await page.getByLabel("New action name").fill(actionName);
  await page.getByLabel("New action description").fill("Governed action created through the ontology manager.");
  await page.getByRole("button", { name: "Add action" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Action type created and audited" })).toBeVisible();
});
