import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

/**
 * One way in: home, search and a shell that joins the apps. `GOAL_HOME_2026-10-01.md`.
 *
 * The shell's own claims, checked on every registered view, so a part of the shell
 * cannot stay on the one screen nobody looked at. These run once, on desktop: the
 * shell is one component at every width, and the widths are `shell-widths.spec.ts`'s.
 * Each was run against a build with the thing it defends put back, and failed.
 */

const registry = JSON.parse(readFileSync(new URL("../src/apps.json", import.meta.url), "utf-8")) as {
  categories: Array<{ id: string; label: string }>;
  apps: Array<{ id: string; label: string; description: string; category: string; icon: string }>;
};

const STAGES = ["Import", "Ontology", "Pipeline", "Risk", "Approval", "Report"];

test.beforeEach(({}, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Runs once; the shell is the same at every width.");
});

// H1. The workflow strip marked Import, Ontology and Pipeline complete on screens that
// had nothing to do with them, and stood above every one. Its job is the walkthrough
// panel's (H12), fed by the server's real step statuses.
test("no workspace shows a workflow strip", async ({ page }) => {
  test.setTimeout(120_000);
  for (const app of registry.apps) {
    await test.step(app.id, async () => {
      await page.goto(`/workspace/${app.id}`);
      // The strip was the shell's, drawn with the sidebar and outside the screen's
      // Suspense, so once the sidebar is up there is nothing more to wait for, and a
      // count that does not retry lets one run name every app that shows it.
      await expect(page.locator(".sidebar")).toBeVisible();
      await expect(page.getByText("Loading visual workspace...")).toHaveCount(0);
      expect.soft(await page.getByRole("navigation", { name: "Evaluator workflow" }).count(),
        `${app.id}: the evaluator workflow strip is on the screen`).toBe(0);
      const strips = await page.locator("main.workspace").evaluate((main, stages) =>
        Array.from(main.querySelectorAll("nav, [role=navigation]"))
          .map((nav) => (nav.textContent || "").replace(/\s+/g, " ").trim())
          .filter((text) => stages.every((stage) => text.includes(stage))), STAGES);
      expect.soft(strips, `${app.id}: a navigation lists the six workflow stages`).toEqual([]);
    });
  }
});

// H16. The tab names the app, from the registry's label, so six open tabs can be told
// apart; and the shell no longer calls itself a "React evaluator shell".
test("every view names itself in the tab", async ({ page }) => {
  test.setTimeout(120_000);
  for (const app of registry.apps) {
    await test.step(app.id, async () => {
      await page.goto(`/workspace/${app.id}`);
      await expect(page.locator(".sidebar")).toBeVisible();
      // A short wait, not the default: the title is set as the shell renders, and a
      // failing view should not cost ten seconds before the next is checked.
      await expect.soft(page, `${app.id}: the tab does not say "${app.label} · Ontology AIP"`)
        .toHaveTitle(`${app.label} · Ontology AIP`, { timeout: 2_000 });
      expect.soft(await page.getByText("React evaluator shell").count(),
        `${app.id}: the shell calls itself a React evaluator shell`).toBe(0);
    });
  }

  // A move inside the app renames the tab without a reload, and Back names the view before.
  const ops = registry.apps.find((app) => app.id === "ops")!;
  const explorer = registry.apps.find((app) => app.id === "object-explorer")!;
  await page.goto("/workspace/ops");
  await page.getByRole("navigation", { name: "Workspaces" }).getByRole("button", { name: new RegExp(`^${explorer.label}`) }).click();
  await expect(page, "the tab kept the last app's name after a move").toHaveTitle(`${explorer.label} · Ontology AIP`);
  await page.goBack();
  await expect(page, "Back did not name the view it returned to").toHaveTitle(`${ops.label} · Ontology AIP`);
});

// H11, the sidebar's half. The sidebar's "Legacy during migration" block listed no views
// and still drew its heading. The legacy shell's one way in is to be the Account menu's
// (H10); the page headers' links are H11's other half.
test("the sidebar holds no legacy block, and the account stays at its foot", async ({ page }) => {
  // Tall enough that the sidebar's entries do not fill it, so the account's place is
  // its own and not only where the list ran out.
  await page.setViewportSize({ width: 1280, height: 2400 });
  await page.goto("/workspace/ops");
  const sidebar = page.locator(".sidebar");
  await expect(sidebar.getByRole("navigation", { name: "Workspaces" })).toBeVisible();
  const identity = sidebar.locator(".auth-identity");
  await expect(identity).toBeVisible();
  expect(await sidebar.getByText(/legacy/i).count(), "the sidebar names a legacy view or section").toBe(0);
  expect(await sidebar.locator("a[href*='legacy=1']").count(), "the sidebar links to the legacy shell").toBe(0);
  const at = await identity.evaluate((element) => {
    const bar = element.parentElement as HTMLElement;
    const style = getComputedStyle(bar);
    const box = element.getBoundingClientRect();
    const own = bar.getBoundingClientRect();
    return {
      spare: Math.round(own.bottom - parseFloat(style.paddingBottom) - box.bottom),
      overflow: bar.scrollHeight - bar.clientHeight,
    };
  });
  expect(at.overflow, "the sidebar's entries fill 2400px, so the account's place cannot be judged").toBe(0);
  expect(at.spare, `the account sits ${at.spare}px above the sidebar's foot`).toBe(0);
});

// H6a. The palette shows each app with its registry icon and category, and a category's
// name finds the apps in it. lucide draws an icon as an svg classed with its name.
test("the palette shows each app's icon and category, from the registry", async ({ page }) => {
  const kebab = (name: string) => name.replace(/([a-z0-9])([A-Z])/g, "$1-$2").replace(/([A-Z])([A-Z][a-z])/g, "$1-$2").toLowerCase();
  const label = new Map(registry.categories.map((category) => [category.id, category.label]));
  await page.goto("/workspace/ops");
  await page.getByRole("button", { name: "Search and commands" }).click();
  const palette = page.getByRole("dialog", { name: "Search workspaces" });
  const rows = palette.locator("div > button");
  await expect(rows).toHaveCount(registry.apps.length);
  const shown = await rows.evaluateAll((buttons) => buttons.map((button) => ({
    name: button.querySelector("strong")?.textContent || "",
    detail: button.querySelector("small")?.textContent || "",
    icon: button.querySelector("svg")?.getAttribute("class") || "",
  })));
  for (const app of registry.apps) {
    const row = shown.find((entry) => entry.name === app.label);
    expect.soft(row, `${app.id}: no palette row`).toBeTruthy();
    if (!row) continue;
    expect.soft(row.icon.split(" "), `${app.id}: the row does not draw its ${app.icon} icon`).toContain(`lucide-${kebab(app.icon)}`);
    expect.soft(row.detail, `${app.id}: the row does not name its category`).toBe(`${label.get(app.category)} · ${app.description}`);
  }

  const governance = registry.apps.filter((app) => app.category === "governance" || `${app.label} ${app.description}`.toLowerCase().includes("governance"));
  await palette.getByPlaceholder("Find a workspace or capability").fill("governance");
  await expect(rows, "a category's name does not find its apps").toHaveCount(governance.length);
  for (const app of governance) await expect(rows.filter({ hasText: app.label })).toHaveCount(1);
});

// H5. Recents are resources, opened in this browser. A resource the URL names is recorded once
// its screen has resolved it; an app, when its view opens naming none. Each test has a fresh
// browser context, so its storage starts empty.
test.describe("recents", () => {
  const stamp = () => `${Date.now()}${Math.floor(Math.random() * 1000)}`;
  const listed = (page: Page) => page.locator(".recent-links > a").evaluateAll((links) =>
    links.map((link) => [link.querySelector("span")?.textContent || "", link.querySelector("small")?.textContent || ""]));
  const caption = (page: Page) => page.locator(".recent-links > small");

  async function makeDataset(page: Page, s: string) {
    const dataset = { id: `recent_dataset_${s}`, name: `Recent dataset ${s}` };
    const created = await page.request.post("/data-assets", { data: {
      id: dataset.id, project_id: "default", display_name: dataset.name, kind: "dataset",
      asset_schema: { name: "string" }, records: [{ name: "one" }],
    } });
    expect(created.ok(), await created.text()).toBeTruthy();
    return dataset;
  }

  async function makePipeline(page: Page, s: string) {
    const pipeline = { id: `recent_pipeline_${s}`, name: `Recent pipeline ${s}` };
    const created = await page.request.post("/pipeline-builder/graphs", { data: {
      id: pipeline.id, display_name: pipeline.name,
      nodes: [{ id: "a", type: "filter", config: {}, position: { x: 40, y: 40 } }], edges: [],
    } });
    expect(created.ok(), await created.text()).toBeTruthy();
    return pipeline;
  }

  test("a dataset then a pipeline opened by URL are listed newest first, in this browser", async ({ page }) => {
    const s = stamp();
    const dataset = await makeDataset(page, s);
    const pipeline = await makePipeline(page, s);
    await page.goto(`/workspace/data-media?dataset=${dataset.id}`);
    await expect.poll(() => listed(page), { message: "the dataset opened by URL is not the one recent" })
      .toEqual([[dataset.name, "Dataset"]]);
    await page.goto(`/workspace/pipeline?graph=${pipeline.id}`);
    await expect.poll(() => listed(page), { message: "the pipeline is not listed above the dataset" })
      .toEqual([[pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);
    await expect(caption(page), "the recents do not say where they are kept").toHaveText("In this browser");

    await page.reload();
    await expect.poll(() => listed(page), { message: "a reload lost the recents" })
      .toEqual([[pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);
    const recent = page.getByRole("navigation", { name: "Recent" }).getByRole("link", { name: new RegExp(dataset.name) });
    await expect(recent, "a recent is not a link to its place").toHaveAttribute("href", `/workspace/data-media?dataset=${dataset.id}`);
    await recent.click();
    await expect(page, "a recent did not open its resource").toHaveURL(new RegExp(`/workspace/data-media\\?dataset=${dataset.id}$`));
    await expect.poll(() => listed(page), { message: "reopening a recent did not move it first" })
      .toEqual([[dataset.name, "Dataset"], [pipeline.name, "Pipeline"]]);
  });

  test("an unknown id and a default selection are not recents; a bare view is its app", async ({ page }) => {
    const s = stamp();
    const dataset = await makeDataset(page, s);
    await page.goto(`/workspace/data-media?dataset=missing_${s}`);
    await expect(page.getByText(`No dataset named "missing_${s}"`)).toBeVisible();
    expect(await page.locator(".recent-links").count(), "an unknown dataset became a recent").toBe(0);

    // Bare, the screen adopts a dataset by itself. That is not something opened.
    // Asked once the adopted dataset has loaded, and not retried: a retry would pass before a
    // wrongly recorded default arrived.
    await page.goto("/workspace/data-media");
    await page.locator("main.workspace").getByRole("button", { name: dataset.name }).waitFor();
    await expect(page.locator(".resource-row.selected").first()).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(await listed(page), "a bare view is not its app, or a default selection became a recent")
      .toEqual([["Data & Media", "App"]]);
  });

  test("the list before H5 is read once, then dropped", async ({ page }) => {
    await page.goto("/workspace/decision");
    await expect.poll(() => listed(page)).toEqual([["Decision Intelligence", "App"]]);
    await page.evaluate(() => {
      window.localStorage.removeItem("ontology.recents");
      window.localStorage.setItem("ontology.recentViews", JSON.stringify(["models", "ops", "not-an-app"]));
    });
    await page.reload();
    await expect.poll(() => listed(page), { message: "the old list's apps were not carried over" })
      .toEqual([["Decision Intelligence", "App"], ["ModelOps", "App"], ["Operational Control", "App"]]);
    expect(await page.evaluate(() => window.localStorage.getItem("ontology.recentViews")), "the old list was kept")
      .toBeNull();

    // Written again beside recents that exist, by an older build in another tab: not carried
    // over a second time, and still dropped.
    await page.evaluate(() => window.localStorage.setItem("ontology.recentViews", JSON.stringify(["fusion"])));
    await page.reload();
    await expect.poll(() => listed(page)).toEqual([["Decision Intelligence", "App"], ["ModelOps", "App"], ["Operational Control", "App"]]);
    expect(await page.evaluate(() => window.localStorage.getItem("ontology.recentViews")),
      "an old list beside the recents was kept").toBeNull();
  });

  test("with storage throwing, the shell stands and the recents live in the page", async ({ page }) => {
    const s = stamp();
    const dataset = await makeDataset(page, s);
    await page.addInitScript(() => {
      const refuse = () => {
        throw new DOMException("The operation is insecure.", "SecurityError");
      };
      for (const method of ["getItem", "setItem", "removeItem", "clear", "key"]) {
        Object.defineProperty(Storage.prototype, method, { configurable: true, value: refuse });
      }
    });
    await page.goto(`/workspace/data-media?dataset=${dataset.id}`);
    await expect(page.locator(".sidebar")).toBeVisible();
    await expect.poll(() => listed(page), { message: "storage that throws lost the recent, or the screen" })
      .toEqual([[dataset.name, "Dataset"]]);
    await page.locator(".sidebar").getByRole("button", { name: /^Pipeline Builder/ }).click();
    await expect.poll(() => listed(page), { message: "a move in the page lost the recents" })
      .toEqual([["Pipeline Builder", "App"], [dataset.name, "Dataset"]]);
    expect(await page.getByText("Data & Media failed.").count(), "a recent's write took the screen down").toBe(0);
  });

  test("the sidebar shows five, says how many are kept, and keeps twenty", async ({ page }) => {
    const views = [["decision", "Decision Intelligence"], ["models", "ModelOps"], ["ops", "Operational Control"],
                   ["map", "Operational Map"], ["fusion", "Fusion"], ["analytics", "Analytics"], ["vertex", "Vertex"]];
    for (const [view, label] of views) {
      await page.goto(`/workspace/${view}`);
      await expect.poll(async () => (await listed(page))[0]?.[0], { message: `${view} was not recorded` }).toBe(label);
    }
    await expect(caption(page), "a cut list does not say it is cut").toHaveText("5 of 7, in this browser");
    expect((await listed(page)).length).toBe(5);
    // The rest can be reached: all seven on request, then five again.
    const showAll = page.getByRole("button", { name: "Show all 7" });
    await expect(showAll, "the rest of the recents cannot be reached").toBeVisible();
    await showAll.click();
    await expect.poll(async () => (await listed(page)).length, { message: "Show all did not show every recent" }).toBe(7);
    await expect(caption(page)).toHaveText("In this browser");
    await page.getByRole("button", { name: "Show fewer" }).click();
    await expect.poll(async () => (await listed(page)).length).toBe(5);

    // Twenty-five well-formed entries in storage: twenty are read. Read at an unknown dataset,
    // which records nothing, so the read alone is judged; then a record keeps twenty too.
    await page.evaluate(() => window.localStorage.setItem("ontology.recents", JSON.stringify(
      Array.from({ length: 25 }, (_, index) => ({ kind: "dataset", id: `stored_${index}`, label: `Stored ${index}`,
                                                  href: `/workspace/data-media?dataset=stored_${index}` })))));
    await page.goto(`/workspace/data-media?dataset=missing_${stamp()}`);
    await expect(caption(page), "more than twenty stored recents are read").toHaveText("5 of 20, in this browser");
    await page.goto("/workspace/fusion");
    await expect.poll(async () => (await listed(page))[0]?.[0]).toBe("Fusion");
    await expect(caption(page), "a record kept more than twenty").toHaveText("5 of 20, in this browser");
  });

  test("an object type, an object and a builder artifact opened by URL are recents", async ({ page }) => {
    const s = stamp();
    const type = { id: `recent_type_${s}`, name: `Recent type ${s}` };
    const object = { id: `recent_object_${s}`, name: `Recent object ${s}` };
    const source = await makeDataset(page, s);
    for (const [path, data] of [
      ["/object-types", { id: type.id, display_name: type.name, description: "", properties: { name: { type: "string" } } }],
      ["/objects", { id: object.id, object_type_id: type.id, source_asset_id: source.id, properties: { name: object.name } }],
    ] as const) {
      const created = await page.request.post(path, { data });
      expect(created.ok(), await created.text()).toBeTruthy();
    }
    const made = await page.request.post("/artifacts", { data: {
      artifact_type: "workshop", display_name: `Recent module ${s}`, state: { nodes: [], edges: [], widgets: [] },
    } });
    expect(made.ok(), await made.text()).toBeTruthy();
    const module = { id: (await made.json() as { id: string }).id, name: `Recent module ${s}` };

    await page.goto(`/workspace/ontology?type=${type.id}`);
    await expect.poll(async () => (await listed(page))[0], { message: "the object type opened by URL is not a recent" })
      .toEqual([type.name, "Object type"]);
    await page.goto(`/workspace/object-explorer?type=${type.id}&object=${object.id}`);
    await expect.poll(async () => (await listed(page))[0], { message: "the object opened by URL is not a recent" })
      .toEqual([object.name, "Object"]);
    await page.goto(`/workspace/workshop?artifact=${module.id}`);
    await expect.poll(() => listed(page), { message: "the module opened by URL is not a recent above the object and its type" })
      .toEqual([[module.name, "Workshop module"], [object.name, "Object"], [type.name, "Object type"]]);

    // An object's place needs its type, and its recent keeps it.
    await page.locator(".recent-links a", { hasText: object.name }).click();
    await expect(page, "the object's recent did not open its type and object")
      .toHaveURL(new RegExp(`/workspace/object-explorer\\?type=${type.id}&object=${object.id}$`));
  });

  // Below 1101 the sidebar's navs are its dropdown menu. The recents are not one of them.
  test("below 1101 the recents do not cover the Workspaces menu", async ({ page }) => {
    for (const [width, height] of [[768, 1024], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await page.getByRole("button", { name: "Open workspace navigation" }).click();
      const first = page.getByRole("navigation", { name: "Workspaces" }).getByRole("button").first();
      await expect(first).toBeVisible();
      const hit = await first.evaluate((button) => {
        const box = button.getBoundingClientRect();
        const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        return button.contains(top) ? "" : (top?.closest("[aria-label]")?.getAttribute("aria-label") || top?.tagName || "nothing");
      });
      expect(hit, `${width}px: the first app in the menu is under ${hit}`).toBe("");
    }
  });
});
