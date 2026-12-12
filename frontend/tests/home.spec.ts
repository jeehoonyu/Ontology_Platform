import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page, type Request } from "@playwright/test";
import { openApp } from "./shell";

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
  apps: Array<{ id: string; label: string; description: string; category: string; icon: string; create?: string }>;
  views: Array<{ id: string; label: string }>;
  default_apps: string[];
};
// Every page the shell draws: the apps, and the views that are not launcher apps (GOAL_HOME H3).
const VIEWS = [...registry.apps, ...registry.views];

// Recents (H5) and Home (H4): a dataset and a pipeline to open, and the sidebar's list of them.
const stamp = () => `${Date.now()}${Math.floor(Math.random() * 1000)}`;
const listed = (page: Page) => page.locator(".recent-links > a").evaluateAll((links) =>
  links.map((link) => [link.querySelector("span")?.textContent || "", link.querySelector("small")?.textContent || ""]));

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

// The contrast of an element's text on its fill. axe leaves a translucent fill to review, so the
// ratio is worked out here: the fills blended up from the page.
function ratioOnFill(element: Locator, textSelector: string | null, property: "color" | "outlineColor" = "color"): Promise<number> {
  return element.evaluate((node, [selector, which]) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const layers: number[][] = [];
    for (let at: Element | null = node; at; at = at.parentElement) layers.push(rgba(getComputedStyle(at).backgroundColor));
    let [r, g, b] = [255, 255, 255];
    for (const [lr, lg, lb, la = 1] of layers.reverse()) [r, g, b] = [lr * la + r * (1 - la), lg * la + g * (1 - la), lb * la + b * (1 - la)];
    const luminance = (rgb: number[]) => rgb.slice(0, 3).map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4))
      .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const target = selector ? node.querySelector(selector)! : node;
    const text = luminance(rgba(getComputedStyle(target)[which as "color" | "outlineColor"]));
    const fill = luminance([r, g, b]);
    return (Math.max(text, fill) + 0.05) / (Math.min(text, fill) + 0.05);
  }, [textSelector, property] as const);
}

const STAGES = ["Import", "Ontology", "Pipeline", "Risk", "Approval", "Report"];

test.beforeEach(({}, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Runs once; the shell is the same at every width.");
});

// H1. The workflow strip marked Import, Ontology and Pipeline complete on screens that
// had nothing to do with them, and stood above every one. Its job is the walkthrough
// panel's (H12), fed by the server's real step statuses.
test("no workspace shows a workflow strip", async ({ page }) => {
  test.setTimeout(120_000);
  for (const app of VIEWS) {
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
  for (const app of VIEWS) {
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

  // Bare /workspace is Home's (GOAL_HOME H4, decision Z).
  await page.goto("/workspace");
  await expect(page, '/workspace: the tab does not say "Home · Ontology AIP"').toHaveTitle("Home · Ontology AIP");

  // A move inside the app renames the tab without a reload, and Back names the view before.
  const ops = registry.apps.find((app) => app.id === "ops")!;
  const explorer = registry.apps.find((app) => app.id === "object-explorer")!;
  await page.goto("/workspace/ops");
  await openApp(page, explorer.label);
  await expect(page, "the tab kept the last app's name after a move").toHaveTitle(`${explorer.label} · Ontology AIP`);
  await page.goBack();
  await expect(page, "Back did not name the view it returned to").toHaveTitle(`${ops.label} · Ontology AIP`);
});

// H11, the sidebar's half. The sidebar's "Legacy during migration" block listed no views
// and still drew its heading. The legacy shell's one way in is the Account menu's (H10);
// the page headers' links left at H11b.
test("the sidebar holds no legacy block, and the account stays at its foot", async ({ page }) => {
  // Tall enough that the sidebar's entries do not fill it, so the account's place is
  // its own and not only where the list ran out.
  await page.setViewportSize({ width: 1280, height: 2400 });
  await page.goto("/workspace/ops");
  const sidebar = page.locator(".sidebar");
  await expect(sidebar.getByRole("navigation", { name: "Applications" })).toBeVisible();
  const identity = sidebar.locator(".auth-identity");
  await expect(identity).toBeVisible();
  expect(await sidebar.getByText(/legacy/i).count(), "the sidebar names a legacy view or section").toBe(0);
  expect(await sidebar.locator("a[href*='legacy=1']").count(), "the sidebar links to the legacy shell").toBe(0);
  const at = await identity.evaluate((element) => {
    const bar = element.closest(".sidebar") as HTMLElement;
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
  await expect(page.locator(".sidebar")).toBeVisible();
  await page.keyboard.press("Control+k");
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
  const caption = (page: Page) => page.locator(".recent-links > small");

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
    await openApp(page, "Pipeline Builder");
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
    expect(await showAll.evaluate((button) => { const style = getComputedStyle(button); return [style.backgroundColor, style.borderTopWidth]; }),
      "Show all is drawn as a light default button on the dark sidebar").toEqual(["rgba(0, 0, 0, 0)", "0px"]);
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

// H7. The sidebar as the original's grouped single-line rows: Search; Home (H4), Notifications (H8),
// Recent, Ontology and Applications; the APPLICATIONS section; the account at the foot. A row is
// shown only when something is behind it.
test.describe("the sidebar (H7)", () => {
  const label = new Map(registry.apps.map((app) => [app.id, app.label]));
  const defaults = registry.default_apps.map((id) => label.get(id) || id);
  const byCategory = registry.categories.map((category) => ({
    name: category.label, apps: registry.apps.filter((app) => app.category === category.id).map((app) => app.label),
  }));
  const groupsOf = (directory: ReturnType<Page["locator"]>) => directory.locator("[role=group]").evaluateAll((nodes) => nodes.map((group) => ({
    name: document.getElementById(group.getAttribute("aria-labelledby") || "")?.textContent || "",
    apps: Array.from(group.querySelectorAll(".shell-item")).map((row) => (row.textContent || "").trim()),
  })));

  test("the rows are single lines of 32px with an icon and a name: at most eleven, then the section", async ({ page }) => {
    // Five starred apps (GOAL_HOME H13): the section's rows are the current app and those five.
    const starred = ["graph", "map", "models", "ops", "pipeline"];
    await page.route((url) => url.pathname === "/ui-state/favorites", (route) => route.fulfill({
      json: { count: starred.length, favorites: starred.map((id) => ({ kind: "app", id, app_url: `/workspace/${id}` })) } }));
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.goto("/workspace/decision");
    await expect(page.locator(".shell-section .shell-item"), "the section is not the current app and the five favorite apps").toHaveCount(6);
    await expect(page.locator(".auth-identity")).not.toContainText("Checking session");
    const at = await page.locator(".sidebar").evaluate((sidebar) => {
      const visible = (element: Element) => {
        const box = element.getBoundingClientRect();
        return box.width > 0 && box.height > 0 && getComputedStyle(element).visibility !== "hidden";
      };
      // Every control a person can reach, mapped to its row: a control outside a row is a
      // row the count below would not see.
      const controls = Array.from(sidebar.querySelectorAll<HTMLElement>("button, a[href], [role=button], [tabindex]:not([tabindex='-1'])"))
        .filter((element) => visible(element) && !element.closest(".recent-links, .shell-recent-empty, .shell-header"));
      const orphans = controls.filter((element) => !element.closest(".shell-item"))
        .map((element) => element.getAttribute("aria-label") || element.textContent?.trim() || element.tagName);
      const rows = Array.from(sidebar.querySelectorAll<HTMLElement>(".shell-item")).filter(visible).map((row) => {
        const box = row.getBoundingClientRect();
        // What the row holds, not its box: every line of its text sits on one line, inside it.
        const tops: number[] = [];
        let outside = false;
        const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          if (!node.textContent?.trim()) continue;
          const range = document.createRange();
          range.selectNodeContents(node);
          for (const line of Array.from(range.getClientRects())) {
            if (!line.width) continue;
            tops.push(line.top);
            if (line.top < box.top - 1 || line.bottom > box.bottom + 1) outside = true;
          }
        }
        return {
          name: row.getAttribute("aria-label") || (row.innerText || "").replace(/\s+/g, " ").trim(),
          section: Boolean(row.closest(".shell-section")),
          height: Math.round(box.height),
          spread: tops.length ? Math.round(Math.max(...tops) - Math.min(...tops)) : 0,
          outside,
          icon: Boolean(row.querySelector("svg")),
        };
      });
      const tools = sidebar.querySelector(".shell-tools > .shell-item:last-of-type") as HTMLElement;
      const section = sidebar.querySelector(".shell-section") as HTMLElement;
      return { orphans, rows, gap: Math.round(section.getBoundingClientRect().top - tools.getBoundingClientRect().bottom) };
    });
    expect(at.orphans, "a control in the sidebar sits in no row").toEqual([]);
    // The header holds one control, the toggle that collapses the sidebar to its rail (GOAL_HOME H14).
    const headerControls = page.locator(".sidebar .shell-header").locator("button, a[href]");
    await expect(headerControls, "the sidebar's header holds a control other than the rail's toggle").toHaveCount(1);
    await expect(headerControls).toHaveAccessibleName("Collapse sidebar");
    await expect(headerControls).toHaveAttribute("aria-expanded", "true");
    const top = at.rows.filter((row) => !row.section);
    const section = at.rows.filter((row) => row.section);
    expect(top.length, `the sidebar has ${top.length} rows outside the section, more than 11`).toBeLessThanOrEqual(11);
    expect(section.length, `the section has ${section.length} rows, not the current app and the five favorite apps`).toBe(6);
    for (const row of at.rows) {
      expect.soft(row.name, "a row has no name").not.toBe("");
      expect.soft(row.height, `${row.name} is ${row.height}px tall`).toBeLessThanOrEqual(32);
      // One line: mixed sizes on a line start a few pixels apart; a second line starts a
      // line's height (14px or more) below.
      expect.soft(row.spread <= 8 && !row.outside, `${row.name} is not one line inside its row`).toBe(true);
      expect.soft(row.icon, `${row.name} draws no icon`).toBe(true);
    }
    expect(top.slice(0, 6).map((row) => row.name.replace(/, [\d,]+ unacknowledged$/, "")), "the first rows are not Search, Home, Notifications, Recent, Ontology and Applications")
      .toEqual(["Search", "Home", "Notifications", "Recent", "Ontology", "Applications"]);
    await expect(page.locator(".shell-search .shell-hint")).toHaveText("Ctrl J");
    expect(Math.abs(at.gap - 21), `the tools and the section are ${at.gap}px apart, not 21`).toBeLessThanOrEqual(1);
    for (const name of ["What's New", "Files", "Support"]) {
      expect.soft(await page.locator(".sidebar").getByRole("button", { name, exact: true }).or(
        page.locator(".sidebar").getByRole("link", { name, exact: true })).count(),
        `the sidebar shows ${name}, which has nothing behind it`).toBe(0);
    }
    // AIP Assist (GOAL_HOME H15) has its dialog behind it: the foot's first row, above the Walkthrough row.
    const assistRow = page.locator(".shell-foot > .shell-item.shell-assist-row");
    await expect(assistRow).toHaveAccessibleName("AIP Assist");
    expect(await assistRow.evaluate((row) => row === row.parentElement?.firstElementChild && Boolean(row.nextElementSibling?.classList.contains("shell-walkthrough-row"))),
      "the AIP Assist row is not first in the foot, above the Walkthrough row").toBe(true);
    await assistRow.click();
    await expect(page.getByRole("dialog", { name: "AIP Assist" }), "the sidebar shows AIP Assist, which has nothing behind it").toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "AIP Assist" })).toHaveCount(0);
    // The walkthrough (GOAL_HOME H12) has its panel behind it: a row in the foot, above Status, that opens it.
    const walkthroughRow = page.locator(".shell-foot > .shell-item.shell-walkthrough-row");
    await expect(walkthroughRow).toHaveAccessibleName("Walkthrough");
    expect(await walkthroughRow.evaluate((row) => row.nextElementSibling?.classList.contains("shell-status")), "the Walkthrough row is not above Status").toBe(true);
    await walkthroughRow.click();
    await expect(walkthroughRow, "the sidebar shows Walkthrough, which has nothing behind it").toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("complementary", { name: "Walkthrough" })).toBeVisible();
  });

  test("the APPLICATIONS section is the current app, then the registry's defaults when nothing is starred, marked current", async ({ page }) => {
    await page.route((url) => url.pathname === "/ui-state/favorites", (route) => route.fulfill({ json: { count: 0, favorites: [] } }));
    const section = page.locator(".shell-section");
    const names = () => section.locator(".shell-item").evaluateAll((rows) => rows.map((row) => (row.textContent || "").trim()));
    await page.goto("/workspace/decision");
    await expect.poll(names, { message: "decision: the section is not the current app, then the registry's defaults" })
      .toEqual(["Decision Intelligence", ...defaults]);
    await expect(section.locator(".shell-item").first(), "the current app is not marked current").toHaveAttribute("aria-current", "page");
    expect(await page.locator(".sidebar [aria-current]").count(), "more than the current app is marked current").toBe(1);

    await page.goto(`/workspace/${registry.default_apps[0]}`);
    await expect.poll(names, { message: "a default open: the section is not the registry's defaults, each once" }).toEqual(defaults);
    await expect(section.locator(".shell-item").first()).toHaveAttribute("aria-current", "page");

    await page.goto("/workspace/ontology");
    await expect.poll(names, { message: "Ontology Manager shows beside its own row" }).toEqual(defaults);
    await expect(page.locator(".shell-tools .shell-item", { hasText: "Ontology" }), "the Ontology row is not current on its own view")
      .toHaveAttribute("aria-current", "page");

    await section.locator(".shell-item", { hasText: defaults[1] }).click();
    await expect(page).toHaveURL(new RegExp(`/workspace/${registry.default_apps[1]}$`));
    await expect(page).toHaveTitle(`${defaults[1]} · Ontology AIP`);
    await expect(section.locator(".shell-item", { hasText: defaults[1] }), "the current mark did not move").toHaveAttribute("aria-current", "page");
  });

  test("below 1101 the menu holds every app by category, the recents and the account", async ({ page }) => {
    for (const [width, height] of [[1024, 768], [768, 1024], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      const menu = page.locator("#primary-navigation");
      await expect(menu, `${width}px: the menu is open before the toggle`).toBeHidden();
      await page.getByRole("button", { name: "Open workspace navigation" }).click();
      const directory = menu.getByRole("navigation", { name: "Workspaces" });
      await expect(directory).toBeVisible();
      const span = await menu.evaluate((node) => {
        const box = node.getBoundingClientRect();
        const bar = (node.closest(".sidebar") as HTMLElement).getBoundingClientRect();
        return [Math.round(box.left - bar.left), Math.round(bar.right - box.right)];
      });
      expect(span, `${width}px: the menu stops short of the bar's edges`).toEqual([0, 0]);
      const cut = await directory.locator(".shell-label").evaluateAll((labels) => labels
        .filter((label) => label.scrollWidth > label.clientWidth + 1).map((label) => label.textContent));
      expect(cut, `${width}px: app names are cut off in the menu`).toEqual([]);
      expect(await groupsOf(directory), `${width}px: the menu does not list every app by category`).toEqual(byCategory);
      const recents = menu.getByRole("navigation", { name: "Recent" });
      await expect(recents, `${width}px: the recents are not in the menu`).toBeVisible();
      await expect(recents).toContainText("Operational Control");
      await expect(menu.locator(".auth-identity"), `${width}px: the account is not in the menu`).toBeVisible();
      await expect(page.locator(".sidebar").getByRole("button", { name: "Operational Control", exact: true }),
        `${width}px: Operational Control is listed twice in the menu`).toHaveCount(1);
      // From a row that leaves with the menu, so focus has to be given back, not kept.
      await directory.getByRole("button").last().focus();
      await page.keyboard.press("Escape");
      await expect(menu, `${width}px: Escape left the menu open`).toBeHidden();
      await expect(page.getByRole("button", { name: "Open workspace navigation" }),
        `${width}px: Escape did not give focus back to the toggle`).toBeFocused();
    }
  });

  test("Recent folds and unfolds, and its list is H5's", async ({ page }) => {
    await page.goto("/workspace/decision");
    const row = page.locator(".sidebar").getByRole("button", { name: "Recent", exact: true });
    const list = page.getByRole("navigation", { name: "Recent" });
    await expect(row, "the Recent row does not say it is open").toHaveAttribute("aria-expanded", "true");
    await expect(list.getByRole("link", { name: /Decision Intelligence/ })).toBeVisible();
    await row.click();
    await expect(row, "the Recent row does not say it is folded").toHaveAttribute("aria-expanded", "false");
    await expect(list, "folding Recent left its list").toBeHidden();
    await row.click();
    await expect(list).toBeVisible();
  });
});

// H7, after its review. Each of these was found by reading, and failed once with its fix undone.
test.describe("the sidebar (H7), what its review found", () => {
  test("another tab's recents reach this one while Recent is folded, and are kept", async ({ page, context }) => {
    await page.goto("/workspace/decision");
    const row = page.locator(".sidebar").getByRole("button", { name: "Recent", exact: true });
    await row.click();
    await expect(row).toHaveAttribute("aria-expanded", "false");
    const other = await context.newPage();
    await other.goto("/workspace/fusion");
    await expect.poll(() => other.evaluate(() => window.localStorage.getItem("ontology.recents") || ""))
      .toContain("/workspace/fusion");
    // A record here, made while folded, must keep what the other tab wrote.
    await openApp(page, "ModelOps");
    const stored = await page.evaluate(() => (JSON.parse(window.localStorage.getItem("ontology.recents") || "[]") as Array<{ id: string }>).map((entry) => entry.id));
    expect(stored, "this tab's record erased another tab's recent").toContain("fusion");
    await row.click();
    await expect(page.getByRole("navigation", { name: "Recent" }).getByRole("link", { name: /Fusion/ }),
      "another tab's recent did not reach this one").toBeVisible();
    await other.close();
  });

  // The Applications launcher is App's own overlay since H6; Keyboard shortcuts, the Account menu's,
  // is a dialog App does not own, so only blocked()'s check for an open modal keeps the keys out.
  test("Ctrl+K and Ctrl+J open nothing over Keyboard shortcuts, a dialog the shell's overlays do not own", async ({ page }) => {
    await page.goto("/workspace/decision");
    await expect(page.locator(".sidebar .auth-identity")).not.toContainText("Checking session");
    await page.locator(".sidebar .auth-identity").click();
    await page.getByRole("group", { name: "Account" }).getByRole("button", { name: "Keyboard shortcuts" }).click();
    const shortcuts = page.getByRole("dialog", { name: "Keyboard shortcuts" });
    await expect(shortcuts).toBeVisible();
    await page.keyboard.press("Control+K");
    await page.waitForTimeout(200);
    await page.keyboard.press("Control+J");
    await page.waitForTimeout(200);
    expect(await page.getByRole("dialog").count(), "Ctrl+K or Ctrl+J opened over Keyboard shortcuts").toBe(1);
    await expect(shortcuts).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
  });

  test("the rows keep their 32px when the sidebar overflows and scrolls", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.goto("/workspace/decision");
    await page.evaluate(() => window.localStorage.setItem("ontology.recents", JSON.stringify(
      Array.from({ length: 20 }, (_, index) => ({ kind: "dataset", id: `tall_${index}`, label: `Tall ${index}`,
                                                  href: `/workspace/data-media?dataset=tall_${index}` })))));
    await page.reload();
    await page.getByRole("button", { name: /^Show all/ }).click();
    const at = await page.locator(".sidebar").evaluate((sidebar) => ({
      overflow: sidebar.scrollHeight - sidebar.clientHeight,
      short: Array.from(sidebar.querySelectorAll<HTMLElement>(".shell-item"))
        .filter((row) => getComputedStyle(row).display !== "none")
        .map((row) => [row.getAttribute("aria-label") || (row.textContent || "").trim(), Math.round(row.getBoundingClientRect().height)] as const)
        .filter(([, height]) => height !== 32),
    }));
    expect(at.overflow, "the sidebar does not overflow, so nothing is judged").toBeGreaterThan(0);
    expect(at.short, "a row gave up its height to the overflow").toEqual([]);
  });
});

// H9. Nothing stands above a screen but its header: the backend's status is a sidebar row
// whose popover asks for readiness and the job counts when it opens, and a banner shows only
// while the backend cannot be reached.
test.describe("Status and the offline banner (H9)", () => {
  const status = (page: Page) => page.locator(".sidebar").getByRole("button", { name: "Status", exact: true });
  const panel = (page: Page) => page.getByRole("group", { name: "Backend status" });
  const banner = (page: Page) => page.locator(".backend-offline");
  const refuseFetches = (page: Page) => page.route("**/*", (route) =>
    (route.request().resourceType() === "fetch" ? route.abort("connectionrefused") : route.continue()));

  test("nothing stands above a screen's header, on every view", async ({ page }) => {
    test.setTimeout(240_000);
    for (const [width, height] of [[1280, 800], [768, 1024]] as const) {
      await page.setViewportSize({ width, height });
      for (const app of VIEWS) {
        await test.step(`${width}px ${app.id}`, async () => {
          await page.goto(`/workspace/${app.id}`);
          await expect(page.locator("main.workspace > .loading-state")).toHaveCount(0);
          const at = await page.locator("main.workspace").evaluate((main) => {
            const first = main.firstElementChild as HTMLElement | null;
            const box = main.getBoundingClientRect();
            return {
              first: first ? `${first.tagName.toLowerCase()}.${(first.className || "").toString().split(" ").join(".")}` : "(nothing)",
              // A screen's own top: its header bar, the workbench page or the builder shell. A
              // builder with no artifact yet shows its empty state, which has no header to be flush.
              header: Boolean(first?.matches(".page-header, .workbench-page, .visual-builder-shell")),
              empty: Boolean(first?.matches(".visual-builder-empty")),
              top: first ? Math.round(first.getBoundingClientRect().top - box.top - main.clientTop) : -1,
            };
          });
          expect.soft(at.header || at.empty, `${width}px ${app.id}: the workspace starts with ${at.first}, not the screen's header`).toBe(true);
          expect.soft(await banner(page).count(), `${width}px ${app.id}: the offline banner stands above the header while the backend answers`).toBe(0);
          if (at.header) expect.soft(at.top, `${width}px ${app.id}: the header starts ${at.top}px below the workspace's top`).toBe(0);
        });
      }
    }
  });

  test("Status sits above the account, asks for readiness only when opened, and says how many checks pass", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const asked = { readiness: 0, jobs: 0 };
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path === "/project/readiness") asked.readiness += 1;
      if (path === "/jobs/summary") asked.jobs += 1;
    });
    await page.goto("/workspace/decision");
    await expect(page.getByRole("heading", { level: 1, name: "Decision Intelligence" })).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(asked, "the shell asked for readiness or the job counts on load").toEqual({ readiness: 0, jobs: 0 });
    expect(await status(page).evaluate((row) => Boolean(row.closest(".shell-foot")) && Boolean(row.nextElementSibling?.matches(".auth-identity"))),
      "Status is not in the foot, above the account").toBe(true);
    expect(await panel(page).count(), "the popover is open before Status is").toBe(0);

    const readiness = page.waitForResponse((response) => new URL(response.url()).pathname === "/project/readiness");
    const jobs = page.waitForResponse((response) => new URL(response.url()).pathname === "/jobs/summary");
    await status(page).click();
    await expect(status(page)).toHaveAttribute("aria-expanded", "true");
    const body = await (await readiness).json() as { status: string; summary: { pass_count: number; total_count: number } };
    const counts = await (await jobs).json() as { counts: Record<string, number>; active_workers: number };
    expect(asked, "opening Status did not ask once for each").toEqual({ readiness: 1, jobs: 1 });
    await expect(panel(page), "the popover does not say how many checks pass")
      .toContainText(`${body.summary.pass_count} of ${body.summary.total_count} checks pass`);
    await expect(panel(page).locator(".badge").first()).toHaveText(body.status);
    await expect(panel(page)).toContainText(`${counts.counts.RUNNING ?? 0} running`);
    await expect(panel(page)).toContainText(`${counts.active_workers} busy workers`);
    const place = await panel(page).evaluate((node, row) => {
      const box = node.getBoundingClientRect();
      return [Math.round(box.left - row.right), Math.round(box.bottom - row.bottom)];
    }, (await status(page).evaluate((row) => { const box = row.getBoundingClientRect(); return { right: box.right, bottom: box.bottom }; })));
    expect(place, "the popover is not 8px right of Status, level with its foot").toEqual([8, 0]);
    const scan = await new AxeBuilder({ page }).include(".status-popover").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    expect(scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id),
      "axe, with Status open").toEqual([]);

    // From a control that leaves with the panel, so focus has to be given back.
    await panel(page).getByRole("button", { name: "Check again" }).focus();
    await page.keyboard.press("Escape");
    await expect(panel(page)).toBeHidden();
    await expect(status(page), "Escape did not give focus back to Status").toBeFocused();
    await status(page).click();
    await expect.poll(() => asked.readiness, { message: "opening Status again did not ask again" }).toBe(2);
    await panel(page).getByRole("button", { name: "Check again" }).click();
    await expect.poll(() => asked.readiness, { message: "Check again did not ask again" }).toBe(3);
    await page.getByRole("heading", { level: 1, name: "Decision Intelligence" }).click();
    await expect(panel(page), "a press outside left the popover open").toBeHidden();
  });

  test("below 1101 Status is in the menu, and one Escape closes only the popover", async ({ page }) => {
    for (const [width, height] of [[1024, 768], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await page.getByRole("button", { name: "Open workspace navigation" }).click();
      const menu = page.locator("#primary-navigation");
      await expect(menu.getByRole("button", { name: "Status", exact: true })).toBeVisible();
      await menu.getByRole("button", { name: "Status", exact: true }).click();
      await expect(panel(page)).toBeVisible();
      const span = await panel(page).evaluate((node) => {
        const box = node.getBoundingClientRect();
        return box.left >= 0 && box.right <= window.innerWidth && box.top >= 0 && box.bottom <= window.innerHeight;
      });
      expect(span, `${width}px: the popover runs off the screen`).toBe(true);
      const scan = await new AxeBuilder({ page }).include(".status-popover").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
      expect(scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id),
        `${width}px: axe, with Status open`).toEqual([]);
      await panel(page).getByRole("button", { name: "Check again" }).focus();
      await page.keyboard.press("Escape");
      await expect(panel(page)).toBeHidden();
      await expect(menu, `${width}px: one Escape closed the menu with the popover`).toBeVisible();
      await expect(menu.getByRole("button", { name: "Status", exact: true }), `${width}px: Escape did not give focus back to Status`).toBeFocused();
      // Again from the row itself, which stays: its Escape must stop at the popover too.
      await menu.getByRole("button", { name: "Status", exact: true }).click();
      await expect(panel(page)).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(panel(page)).toBeHidden();
      await expect(menu, `${width}px: Escape on Status closed the menu with the popover`).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(page.getByRole("button", { name: "Open workspace navigation" })).toBeFocused();
    }
  });

  test("in the narrow menu the popover keeps its own scroll when it is placed again", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 640 });
    await page.goto("/workspace/ops");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await page.locator("#primary-navigation").getByRole("button", { name: "Status", exact: true }).click();
    await expect(panel(page)).toContainText("checks pass");
    await panel(page).locator("summary", { hasText: "Developer evidence" }).click();
    const before = await panel(page).evaluate((node) => {
      node.scrollTop = node.scrollHeight;
      return node.scrollTop;
    });
    expect(before, "the popover does not scroll, so there is no scroll to keep").toBeGreaterThan(40);
    // A viewport change places it again, as a phone's address bar or keyboard does.
    await page.setViewportSize({ width: 375, height: 630 });
    await page.waitForTimeout(300);
    await expect(panel(page)).toBeVisible();
    expect(await panel(page).evaluate((node) => node.scrollTop), "placing the popover again scrolled it back to its top")
      .toBeGreaterThan(20);
  });

  test("the banner says OFFLINE only while the backend cannot be reached, and goes when it answers", async ({ page }) => {
    for (const [width, height] of [[1280, 800], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/decision");
      await expect(page.getByRole("heading", { level: 1, name: "Decision Intelligence" })).toBeVisible();
      expect(await banner(page).count(), `${width}px: the banner shows while the backend answers`).toBe(0);
      await refuseFetches(page);
      // Something has to ask: Status's popover does.
      if (width < 1101) await page.getByRole("button", { name: "Open workspace navigation" }).click();
      await page.locator(".sidebar").getByRole("button", { name: "Status", exact: true }).click();
      await expect(banner(page), `${width}px: the backend was unreachable and no banner said so`).toBeVisible();
      await expect(banner(page)).toHaveAttribute("role", "alert");
      await expect(banner(page)).toContainText("has not answered since");
      await expect(banner(page).locator(".badge")).toHaveAttribute("data-intent", "danger");
      if (width < 1101) {
        await page.keyboard.press("Escape");
        await page.keyboard.press("Escape");
        await expect(page.locator("#primary-navigation")).toBeHidden();
      } else {
        await page.keyboard.press("Escape");
      }
      const scan = await new AxeBuilder({ page }).include(".backend-offline").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
      expect(scan.violations.map((violation) => violation.id), `${width}px: axe, on the banner`).toEqual([]);
      const retry = banner(page).getByRole("button", { name: "Retry now" });
      await retry.click();
      await page.waitForTimeout(300);
      await expect(banner(page), `${width}px: Retry now cleared the banner while the backend was still unreachable`).toBeVisible();
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await retry.click();
      await expect(banner(page), `${width}px: the banner stayed after the backend answered`).toBeHidden({ timeout: 2_000 });
    }
  });

  test("a 500, a 401 or the backend's own 502 is not offline", async ({ page }) => {
    // A banner raised and then cleared by the probe would be gone before a count: this
    // remembers one ever being drawn.
    await page.addInitScript(() => {
      new MutationObserver(() => {
        if (document.querySelector(".backend-offline")) (window as unknown as { offlineSeen: boolean }).offlineSeen = true;
      }).observe(document, { childList: true, subtree: true });
    });
    const seen = () => page.evaluate(() => Boolean((window as unknown as { offlineSeen?: boolean }).offlineSeen));
    let probes = 0;
    page.on("request", (request) => { if (new URL(request.url()).pathname === "/health/live") probes += 1; });
    await page.route((url) => url.pathname === "/project/readiness", (route) => route.fulfill({ status: 500, body: "held back" }));
    await page.route((url) => url.pathname === "/jobs/summary", (route) => route.fulfill({
      status: 502, contentType: "application/json", body: JSON.stringify({ detail: "Connector fetch failed: held back" }) }));
    await page.goto("/workspace/decision");
    await expect(page.getByRole("heading", { level: 1, name: "Decision Intelligence" })).toBeVisible();
    const probe = page.waitForResponse((response) => new URL(response.url()).pathname === "/health/live", { timeout: 5_000 })
      .catch(() => null);
    await status(page).click();
    await expect(panel(page)).toContainText("Readiness could not be loaded: 500");
    await probe;
    await page.waitForTimeout(200);
    expect(probes, "a 502 was not checked against /health/live, exactly once").toBe(1);
    expect(await seen(), "a 500 or the backend's own 502 raised the offline banner").toBe(false);

    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route((url) => url.pathname === "/project/readiness", (route) => route.fulfill({ status: 401, body: "sign in" }));
    await page.keyboard.press("Escape");
    await status(page).click();
    await expect(panel(page)).toContainText("Readiness could not be loaded: 401");
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(await seen(), "a 401 raised the offline banner").toBe(false);
  });

  test("a readiness answer of the wrong shape takes down Status alone", async ({ page }) => {
    await page.route((url) => url.pathname === "/project/readiness", (route) => route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ status: "READY", checked_at: 0, summary: {}, checks: 5, recommended_actions: [], last_updated: 0 }) }));
    await page.goto("/workspace/decision");
    await status(page).click();
    await expect(page.getByRole("alert").filter({ hasText: "Status failed." }), "the wrong shape did not reach the boundary").toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Decision Intelligence" }), "the screen went with Status").toBeVisible();
    await expect(page.locator(".sidebar")).toBeVisible();
  });

  test("below 1101 the map does not paint over the menu", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto("/workspace/map");
    await expect(page.locator(".leaflet-container").first()).toBeVisible();
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    const directory = page.locator("#primary-navigation").getByRole("navigation", { name: "Workspaces" });
    const rows = directory.getByRole("button");
    const covered = await rows.evaluateAll((buttons) => buttons.filter((button) => {
      const box = button.getBoundingClientRect();
      const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return box.height > 0 && box.bottom < window.innerHeight && !button.contains(top);
    }).map((button) => button.textContent?.trim()));
    expect(covered, "the map paints over rows of the menu").toEqual([]);
  });
});

// H10, H11b. The account is a menu at the sidebar's foot: who is signed in, the keyboard
// shortcuts, the legacy shell (its one way in, now the headers' links are gone), the API
// reference, and the two sign-outs, which local mode has no session to end and says so.
test.describe("the Account menu (H10) and the legacy shell's one way in (H11b)", () => {
  const account = (page: Page) => page.locator(".sidebar .auth-identity");
  const panel = (page: Page) => page.getByRole("group", { name: "Account" });
  const isLogout = (request: Request) => request.method() === "POST" && new URL(request.url()).pathname === "/auth/logout";
  const settled = (page: Page) => expect(account(page)).not.toContainText("Checking session");
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
  // The lines of who is signed in, one per child, so an empty line is a line.
  const whoLines = (page: Page) => panel(page).locator(".account-who").evaluate((who) =>
    Array.from(who.children).map((line) => (line.textContent || "").trim()));
  const focused = (page: Page) => page.evaluate(() => {
    const element = document.activeElement as HTMLElement | null;
    if (!element || element === document.body) return element ? "BODY" : "nothing";
    return `${element.tagName} ${(element.textContent || "").trim().slice(0, 40)}`;
  });

  test("the Account menu lists the name, the roles and its five items at 1280, 1024 and 375, on screen, and Escape gives focus back", async ({ page }) => {
    for (const [width, height] of [[1280, 800], [1024, 768], [375, 812]] as const) {
      await test.step(`${width}px`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/ops");
        await settled(page);
        const narrow = width < 1101;
        const nav = page.locator("#primary-navigation");
        if (narrow) await page.getByRole("button", { name: "Open workspace navigation" }).click();
        expect(await panel(page).count(), `${width}px: the Account menu is open before Account is pressed`).toBe(0);
        await account(page).click();
        await expect(account(page)).toHaveAttribute("aria-expanded", "true");
        await expect(panel(page)).toBeVisible();

        const me = await (await page.request.get("/auth/session")).json() as { display_name: string; email?: string | null; roles: string[] };
        const lines = await whoLines(page);
        expect(lines[0], `${width}px: the Account menu does not name ${me.display_name}`).toBe(me.display_name);
        for (const role of me.roles) {
          expect(lines.at(-1), `${width}px: the Account menu does not list the role ${role}`).toContain(role);
        }
        expect(lines, `${width}px: who is signed in reads otherwise`)
          .toEqual([me.display_name, ...(me.email ? [me.email] : []), `Roles: ${me.roles.join(", ") || "none"}`]);
        await expect(panel(page)).not.toContainText("null");
        await expect(panel(page)).not.toContainText("undefined");

        await expect(panel(page).getByRole("button", { name: "Keyboard shortcuts" })).toHaveCount(1);
        await expect(panel(page).getByRole("link", { name: "Open legacy shell" }), `${width}px: the Account menu has no Open legacy shell`)
          .toHaveAttribute("href", "/workspace/ops?legacy=1");
        const docs = panel(page).getByRole("link", { name: /^Documentation/ });
        await expect(docs).toHaveAttribute("href", "/docs");
        await expect(docs).toHaveAttribute("target", "_blank");
        // Disabled with a reason, at every width the reason has to fit in.
        for (const name of ["Sign out", "Sign out of all sessions"]) {
          const button = panel(page).getByRole("button", { name, exact: true });
          await expect(button, `${width}px: local mode: ${name} is enabled`).toBeDisabled();
          await expect(button, `${width}px: ${name} does not say why it is unavailable`)
            .toHaveAccessibleDescription(/^Local mode signs every request in as .+, so there is no session to end\.$/);
        }

        const at = await panel(page).evaluate((node, row) => {
          const box = node.getBoundingClientRect();
          const note = node.querySelector(".account-note")?.getBoundingClientRect();
          return {
            inside: box.left >= 0 && box.top >= 0 && box.right <= window.innerWidth && box.bottom <= window.innerHeight,
            gap: Math.round(Math.min(Math.abs(box.bottom - row.top), Math.abs(box.top - row.bottom))),
            // The note is read, so it has to be in the panel's view, not scrolled out of it.
            note: Boolean(note && note.top >= box.top && note.bottom <= box.bottom + 0.5 && note.right <= box.right + 0.5),
            scrolls: node.scrollHeight > node.clientHeight,
          };
        }, await account(page).evaluate((row) => { const box = row.getBoundingClientRect(); return { top: box.top, bottom: box.bottom }; }));
        expect(at.inside, `${width}px: the Account menu runs off the screen`).toBe(true);
        expect(Math.abs(at.gap - 8), `${width}px: the Account menu is ${at.gap}px from its row, not 8`).toBeLessThanOrEqual(1);
        expect(at.note && !at.scrolls, `${width}px: the reason the sign-outs are unavailable is cut off`).toBe(true);
        expect(serious(await new AxeBuilder({ page }).include(".menu-panel").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
          `${width}px: axe, with the Account menu open`).toEqual([]);

        // From a control that leaves with the panel, so focus has to be given back.
        await panel(page).getByRole("button", { name: "Keyboard shortcuts" }).focus();
        await page.keyboard.press("Escape");
        await expect(panel(page)).toBeHidden();
        await expect(account(page), `${width}px: Escape did not give focus back to Account`).toBeFocused();
        if (narrow) await expect(nav, `${width}px: one Escape closed the narrow menu with the Account menu`).toBeVisible();
        // From the panel's own text: a press there keeps focus in the menu, so Escape still closes it.
        await account(page).click();
        await panel(page).locator(".account-who strong").click();
        await page.keyboard.press("Escape");
        await expect(panel(page), `${width}px: after a press on the menu's text, Escape left it open`).toBeHidden();
        await expect(account(page), `${width}px: after a press on the menu's text, Escape did not give focus back to Account`).toBeFocused();
        if (narrow) await expect(nav).toBeVisible();
        // Again from the row itself, which stays: its Escape must stop at the panel too.
        await account(page).click();
        await expect(panel(page)).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(panel(page)).toBeHidden();
        if (narrow) {
          await expect(nav, `${width}px: Escape on Account closed the narrow menu with the Account menu`).toBeVisible();
          await page.keyboard.press("Escape");
          await expect(nav).toBeHidden();
          await expect(page.getByRole("button", { name: "Open workspace navigation" })).toBeFocused();
        }
      });
    }
  });

  test("on a landscape phone the Account menu, capped to the room above its row, scrolls and squashes no item", async ({ page }) => {
    await page.setViewportSize({ width: 812, height: 375 });
    await page.goto("/workspace/ops");
    await settled(page);
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await account(page).click();
    await expect(panel(page)).toBeVisible();
    const at = await panel(page).evaluate((node) => ({
      capped: node.scrollHeight > node.clientHeight,
      squashed: Array.from(node.children).filter((child) => child.scrollHeight > child.clientHeight + 1)
        .map((child) => (child.textContent || child.tagName).trim().slice(0, 30)),
      inside: node.getBoundingClientRect().top >= 0 && node.getBoundingClientRect().bottom <= window.innerHeight,
    }));
    expect(at.capped, "the Account menu fits 375px high, so its cap is not being tested").toBe(true);
    expect(at.squashed, "a capped Account menu squashes its items").toEqual([]);
    expect(at.inside, "the capped Account menu runs off the screen").toBe(true);
  });

  test("in local mode the two sign-outs are disabled and say why; the arrow keys skip them and reach the links; choosing a link closes the menu", async ({ page, context }) => {
    // Attached before anything loads, so it sees every request ever sent.
    let logouts = 0;
    page.on("request", (request) => { if (isLogout(request)) logouts += 1; });
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await settled(page);
    const shortcuts = panel(page).getByRole("button", { name: "Keyboard shortcuts" });
    const legacy = panel(page).getByRole("link", { name: "Open legacy shell" });
    const docs = panel(page).getByRole("link", { name: /^Documentation/ });
    await account(page).focus();
    await page.keyboard.press("ArrowDown");
    await expect(shortcuts, "ArrowDown on Account did not open onto Keyboard shortcuts").toBeFocused();
    const order: Array<[string, typeof shortcuts]> = [["Open legacy shell", legacy], ["Documentation", docs], ["Keyboard shortcuts", shortcuts]];
    let from = "Keyboard shortcuts";
    for (const [name, next] of order) {
      await page.keyboard.press("ArrowDown");
      await expect(next, `ArrowDown from ${from} did not reach ${name}`).toBeFocused();
      from = name;
    }
    await page.keyboard.press("End");
    await expect(docs, "End did not reach Documentation, the last item that can be chosen").toBeFocused();
    await page.keyboard.press("Home");
    await expect(shortcuts, "Home did not reach Keyboard shortcuts").toBeFocused();

    for (const name of ["Sign out", "Sign out of all sessions"]) {
      const button = panel(page).getByRole("button", { name, exact: true });
      await expect(button, `local mode: ${name} is enabled`).toBeDisabled();
      await expect(button, `${name} does not say why it is unavailable`)
        .toHaveAccessibleDescription(/Local mode signs every request in as Local Administrator/);
    }
    await expect(panel(page).locator(".account-note")).toBeVisible();
    for (const name of ["Sign out", "Sign out of all sessions"]) {
      await panel(page).getByRole("button", { name, exact: true }).click({ force: true });
    }
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(logouts, "a sign-out sent POST /auth/logout in local mode").toBe(0);

    const href = await docs.getAttribute("href");
    await docs.focus();
    const opened = context.waitForEvent("page");
    await page.keyboard.press("Enter");
    const tab = await opened;
    await expect(tab, "Documentation did not open the API reference in a new tab").toHaveURL(/^http:\/\/[^/]+\/docs$/);
    await tab.close();
    await expect(panel(page), "choosing Documentation left the Account menu open").toBeHidden();
    await expect(account(page), "choosing Documentation did not give focus back to Account").toBeFocused();
    // The link's own href, fetched: the reference is there, not a 404 or the app.
    const reference = await page.request.get(href!);
    expect(reference.status(), "Documentation leads to a 404").toBe(200);
    expect(await reference.text(), "Documentation leads somewhere other than the API reference").toContain("Swagger UI");
  });

  test("with an OIDC session the email shows, Sign out ends this session, Sign out of all sessions ends them all, and a refused sign-out says so", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const oidc = { authenticated: true, principal_id: "u-1", display_name: "Ada Lovelace", email: "ada@example.test" as string | null,
                   roles: ["editor", "viewer"], permissions: [], auth_mode: "oidc" };
    let session = oidc;
    let refuse = false;
    // The server's count of sessions ended: none when the tab's own session had already gone.
    let endsNone = false;
    const bodies: unknown[] = [];
    let logouts = 0;
    page.on("request", (request) => { if (isLogout(request)) logouts += 1; });
    await page.route((url) => url.pathname === "/auth/session", (route) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify(session) }));
    await page.route((url) => url.pathname === "/auth/logout", (route) => {
      const sent = route.request().postDataJSON() as { all_sessions: boolean };
      bodies.push(sent);
      const ended = endsNone ? 0 : sent.all_sessions ? 2 : 1;
      return refuse
        ? route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "held back" }) })
        : route.fulfill({ contentType: "application/json", body: JSON.stringify({ authenticated: false, ended }) });
    });
    await page.route((url) => url.pathname === "/auth/login", (route) =>
      route.fulfill({ contentType: "text/html", body: "<!doctype html><title>Sign in</title><p>Sign-in stub</p>" }));
    const open = async () => {
      await page.goto("/workspace/ops");
      await expect(account(page)).toHaveText("Account");
      await account(page).click();
      await expect(panel(page)).toBeVisible();
    };

    await open();
    await expect(panel(page)).toContainText("ada@example.test");
    await expect(panel(page)).toContainText("Roles: editor, viewer");
    for (const name of ["Sign out", "Sign out of all sessions"]) {
      const button = panel(page).getByRole("button", { name, exact: true });
      await expect(button, `oidc: ${name} is disabled`).toBeEnabled();
      await expect(button, `oidc: ${name} gives local mode's reason`).toHaveAccessibleDescription("");
    }
    await expect(panel(page).locator(".account-note"), "oidc: the menu gives local mode's reason").toHaveCount(0);

    await panel(page).getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(page, "Sign out did not go on to sign-in").toHaveURL(/\/auth\/login$/);
    expect(bodies[0], `Sign out sent ${JSON.stringify(bodies[0])}`).toEqual({ all_sessions: false });

    await open();
    await panel(page).getByRole("button", { name: "Sign out of all sessions", exact: true }).click();
    await expect(page, "Sign out of all sessions did not go on to sign-in").toHaveURL(/\/auth\/login$/);
    expect(bodies[1], `Sign out of all sessions sent ${JSON.stringify(bodies[1])}`).toEqual({ all_sessions: true });
    expect(logouts, "the two sign-outs did not each send POST /auth/logout").toBe(2);

    refuse = true;
    await open();
    await panel(page).getByRole("button", { name: "Sign out", exact: true }).click();
    const failure = page.locator(".shell-foot [role=alert]").filter({ hasText: "Sign out failed" });
    await expect(failure, "a refused sign-out said nothing").toBeVisible();
    await expect(failure).toContainText("still signed in");
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(new URL(page.url()).pathname, "a refused sign-out went on to sign-in with the session still live").toBe("/workspace/ops");

    // In the narrow menu the Account row is the scroll box's last, and the alert comes under it.
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/workspace/ops");
    await expect(account(page)).toHaveText("Account");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await account(page).click();
    await panel(page).getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(failure).toBeVisible();
    const seen = await failure.evaluate((node) => {
      const box = node.getBoundingClientRect();
      const view = (node.closest("#primary-navigation") as HTMLElement).getBoundingClientRect();
      return box.top >= view.top && box.bottom <= view.bottom + 0.5 && box.bottom <= window.innerHeight;
    });
    expect(seen, "375px: a refused sign-out's alert is out of sight in the narrow menu").toBe(true);
    await page.setViewportSize({ width: 1280, height: 800 });
    refuse = false;

    // A tab whose own session had already ended finds none of the others: it says so and stays.
    endsNone = true;
    await open();
    await panel(page).getByRole("button", { name: "Sign out of all sessions", exact: true }).click();
    await expect(page.locator(".shell-foot [role=alert]").filter({ hasText: "No session was ended" }),
      "signing out of all sessions that ended none went on as if it had").toBeVisible();
    expect(new URL(page.url()).pathname).toBe("/workspace/ops");
    endsNone = false;

    session = { ...oidc, email: null };
    await open();
    expect(await whoLines(page), "a session without an email draws an empty email line").toEqual(["Ada Lovelace", "Roles: editor, viewer"]);
  });

  test("Keyboard shortcuts lists Ctrl+J and Ctrl+K everywhere and Pipeline Builder's ten keys, each listed key opens its dialog, and closing it gives focus back to Account", async ({ page }) => {
    const dialog = page.getByRole("dialog", { name: "Keyboard shortcuts" });
    const rowsOf = (table: ReturnType<Page["locator"]>) => table.locator("tbody tr").evaluateAll((trs) =>
      trs.map((tr) => Array.from(tr.querySelectorAll("td")).map((cell) => (cell.textContent || "").trim())));
    for (const [width, height] of [[1280, 800], [375, 812]] as const) {
      await test.step(`${width}px`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/ops");
        await settled(page);
        const narrow = width < 1101;
        if (narrow) await page.getByRole("button", { name: "Open workspace navigation" }).click();
        expect(await dialog.count(), `${width}px: the shortcuts are open before they are asked for`).toBe(0);
        await account(page).click();
        await panel(page).getByRole("button", { name: "Keyboard shortcuts" }).click();
        await expect(dialog, `${width}px: Keyboard shortcuts opened nothing`).toBeVisible();
        await expect(panel(page), `${width}px: the Account menu stayed open under the shortcuts`).toHaveCount(0);

        expect(await rowsOf(dialog.getByRole("table", { name: "Everywhere" })), `${width}px: the shortcuts list more or less than Ctrl+J and Ctrl+K everywhere`)
          .toEqual([["Ctrl+J", "Search"], ["Ctrl+K", "Search workspaces"]]);
        expect((await rowsOf(dialog.getByRole("table", { name: /^Pipeline Builder/ }))).length,
          `${width}px: the shortcuts do not list Pipeline Builder's ten keys`).toBe(10);
        for (let press = 0; press < 3; press += 1) {
          await page.keyboard.press("Tab");
          expect(await dialog.evaluate((node) => node.contains(document.activeElement)), `${width}px: Tab left the shortcuts`).toBe(true);
        }
        expect(serious(await new AxeBuilder({ page }).include(".shortcuts-dialog").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
          `${width}px: axe, on the shortcuts`).toEqual([]);
        const fit = await dialog.evaluate((node) => {
          const box = node.getBoundingClientRect();
          const tables = Array.from(node.querySelectorAll("table")).map((table) => table.getBoundingClientRect());
          return {
            inside: box.left >= 0 && box.top >= 0 && box.right <= window.innerWidth && box.bottom <= window.innerHeight,
            sideways: node.scrollWidth > node.clientWidth || tables.some((table) => table.right > box.right + 0.5),
          };
        });
        expect(fit.inside, `${width}px: the shortcuts dialog runs off the screen`).toBe(true);
        expect(fit.sideways, `${width}px: the shortcuts dialog scrolls sideways`).toBe(false);

        await page.keyboard.press("Escape");
        await expect(dialog).toHaveCount(0);
        await expect(account(page), `${width}px: closing the shortcuts left focus on ${await focused(page)}, not on Account`).toBeFocused();
        if (narrow) await expect(page.locator("#primary-navigation"), `${width}px: closing the shortcuts closed the narrow menu`).toBeVisible();
        await page.keyboard.press("Control+k");
        await expect(page.getByRole("dialog", { name: "Search workspaces" }), "Ctrl+K, listed Everywhere, opened no palette").toBeVisible();
        await page.keyboard.press("Escape");
        await page.keyboard.press("Control+j");
        await expect(page.getByRole("dialog", { name: "Quicksearch" }), "Ctrl+J, listed Everywhere, opened no Quicksearch").toBeVisible();
        await page.keyboard.press("Escape");
        await expect(account(page), `${width}px: closing Quicksearch left focus on ${await focused(page)}, not on Account`).toBeFocused();
        if (narrow) await expect(page.locator("#primary-navigation"), `${width}px: closing Quicksearch closed the narrow menu`).toBeVisible();
      });
    }
  });

  test("no header links to the legacy shell on any view, and the Account menu's Open legacy shell serves it", async ({ page }) => {
    test.setTimeout(180_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const main = page.locator("main.workspace");
    for (const app of VIEWS) {
      await test.step(app.id, async () => {
        await page.goto(`/workspace/${app.id}`);
        await expect(page.locator("main.workspace > .loading-state")).toHaveCount(0);
        // The screen's top drawn first, so a count of 0 is a count of something that was there.
        await expect(main.locator(":is(.page-header, .manager-topbar, .workspace-header, .visual-builder-shell, .visual-builder-empty)").first()).toBeVisible();
        // By where it leads and what it says, not by class: DataMedia's download wears the class.
        expect.soft(await main.locator('a[href*="legacy=1"]').count(), `${app.id}: the header links to the legacy shell`).toBe(0);
        expect.soft(await main.getByRole("link", { name: /legacy/i }).count() + await main.getByRole("button", { name: /legacy/i }).count(),
          `${app.id}: a control on the screen is named Legacy`).toBe(0);
      });
    }
    await page.goto("/workspace/pipeline");
    await settled(page);
    await account(page).click();
    await panel(page).getByRole("link", { name: "Open legacy shell" }).click();
    await expect(page, "Open legacy shell did not ask for the legacy shell of this view").toHaveURL(/\/workspace\/pipeline\?legacy=1$/);
    expect(await page.content(), "Open legacy shell served the React bundle").not.toContain('id="root"');
    await expect(page.locator(".app-shell")).toBeVisible();
  });
});

// H2. Quicksearch: Ctrl+J, or the sidebar's Search row, finds any resource a screen opens. It
// asks GET /search for routes.json's kinds by name, and says "Showing 25 of 30" from the
// server's own total (H2a). Ctrl+K stays the app palette.
test.describe("Quicksearch (H2)", () => {
  const routes = JSON.parse(readFileSync(new URL("../src/routes.json", import.meta.url), "utf-8")) as { kinds: Record<string, unknown> };
  const routed = Object.keys(routes.kinds);
  const qs = (page: Page) => page.getByRole("dialog", { name: "Quicksearch" });
  const field = (page: Page) => qs(page).getByRole("textbox", { name: "Search", exact: true });
  const searchRow = (page: Page) => page.locator(".sidebar").getByRole("button", { name: "Search", exact: true });
  const note = (page: Page) => qs(page).locator(".quicksearch-note");
  const rowLinks = (page: Page) => qs(page).locator("a.quicksearch-row");
  const chip = (page: Page, name: string | RegExp) => qs(page).getByRole("group", { name: "Filter by kind" }).getByRole("button", { name });
  const isSearch = (request: Request) => new URL(request.url()).pathname === "/search";
  const kindsOf = (request: Request) => new URL(request.url()).searchParams.getAll("kind").sort();
  const qOf = (request: Request) => new URL(request.url()).searchParams.get("q");
  // A fresh word on every attempt: never part of a kind's name, so it matches only what is seeded.
  const word = () => `qs${Date.now().toString(36)}${Math.floor(Math.random() * 1e6).toString(36)}`;
  const kebab = (name: string) => name.replace(/([a-z0-9])([A-Z])/g, "$1-$2").replace(/([A-Z])([A-Z][a-z])/g, "$1-$2").toLowerCase();
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
  const hrefOf: Record<string, (id: string) => string> = {
    dataset: (id) => `/workspace/data-media?dataset=${id}`, pipeline_graph: (id) => `/workspace/pipeline?graph=${id}`,
    workshop: (id) => `/workspace/workshop?artifact=${id}`, aip_logic: (id) => `/workspace/aip?artifact=${id}`,
    investigation_graph: (id) => `/workspace/investigations?artifact=${id}`,
    entity_resolution: (id) => `/workspace/entity-resolution?artifact=${id}`,
    object: (id) => `/workspace/object-explorer?type=t&object=${id}`, object_type: (id) => `/workspace/object-explorer?type=${id}`,
  };
  const mockRow = (kind: string, id: string, title: string) => ({ kind, id, title, subtitle: "", url: `/x/${id}`, app_url: hrefOf[kind](id),
                                                                    project_id: "default", score: 10 });
  const answer = (rows: unknown[], total = rows.length, counts: Record<string, number> = {}) =>
    ({ query: "", count: rows.length, total, counts, results: rows });
  const allResults = (page: Page) => qs(page).getByRole("link", { name: /^All results/ });
  async function seed(page: Page, w: string, n: number) {
    for (let start = 1; start <= n; start += 10) {
      const batch = Array.from({ length: Math.min(10, n - start + 1) }, (_, offset) => String(start + offset).padStart(2, "0"));
      const made = await Promise.all(batch.map((pp) => page.request.post("/data-assets", {
        data: { id: `${w}_${pp}`, display_name: `${w}-${pp}`, kind: "dataset", asset_schema: {}, records: [] } })));
      for (const response of made) expect(response.ok(), `seeding ${w}: ${response.status()}`).toBeTruthy();
    }
  }
  async function opened(page: Page, path: string) {
    await page.goto(path);
    await expect(page.locator(".sidebar")).toBeVisible();
    await page.keyboard.press("Control+j");
    await expect(field(page)).toBeFocused();
  }

  test("Ctrl+J loads Quicksearch only when pressed and opens it with its field focused; it opens over no other dialog, and Ctrl+K opens nothing over it", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    // Attached before anything loads, so they see every request ever sent.
    const searches: string[] = [];
    const chunks: string[] = [];
    page.on("request", (request) => {
      if (isSearch(request)) searches.push(request.url());
      if (/\/assets\/Quicksearch-[\w-]+\.js$/.test(new URL(request.url()).pathname)) chunks.push(request.url());
    });
    await page.goto("/workspace/decision");
    await expect(page.getByRole("heading", { level: 1, name: "Decision Intelligence" })).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(await qs(page).count(), "Quicksearch is open before it is asked for").toBe(0);
    expect(chunks, "Quicksearch's code was fetched before anyone asked for it").toEqual([]);
    expect(searches, "the page asked /search before anyone searched").toEqual([]);
    await page.evaluate(() => window.addEventListener("keydown", (event) => {
      if (event.key.toLowerCase() === "j" && event.ctrlKey) (window as unknown as { qsPrevented: boolean }).qsPrevented = event.defaultPrevented;
    }));

    await page.keyboard.press("Control+j");
    await expect(qs(page), "Ctrl+J opened no Quicksearch").toBeVisible();
    await expect(field(page)).toBeFocused();
    expect(chunks.length, "Ctrl+J fetched no Quicksearch chunk: its code rode the route").toBe(1);
    expect(await page.evaluate(() => (window as unknown as { qsPrevented?: boolean }).qsPrevented),
      "Ctrl+J's default was not prevented: Chrome would open Downloads").toBe(true);
    expect(searches, "opening Quicksearch asked /search").toEqual([]);

    await page.keyboard.press("Control+k");
    await page.waitForTimeout(200);
    expect(await page.getByRole("dialog").count(), "Ctrl+K opened a second dialog over Quicksearch").toBe(1);
    await expect(qs(page), "Ctrl+K replaced Quicksearch with the palette").toBeVisible();
    await page.keyboard.press("Escape");
    await expect(qs(page)).toHaveCount(0);

    await page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Applications" })).toBeVisible();
    await page.keyboard.press("Control+j");
    await page.waitForTimeout(200);
    expect(await qs(page).count(), "Quicksearch opened over the Applications dialog").toBe(0);
    await page.keyboard.press("Escape");
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("dialog", { name: "Search workspaces" })).toBeVisible();
    await page.keyboard.press("Control+j");
    await page.waitForTimeout(200);
    expect(await qs(page).count(), "Quicksearch opened over the palette").toBe(0);
    await page.keyboard.press("Escape");

    // Opened from inside the Account menu, which closes as focus leaves it: Account takes focus back.
    const account = page.locator(".sidebar .auth-identity");
    await account.focus();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("group", { name: "Account" }).getByRole("button", { name: "Keyboard shortcuts" })).toBeFocused();
    await page.keyboard.press("Control+j");
    await expect(qs(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(qs(page)).toHaveCount(0);
    await expect(account, "closing Quicksearch opened from the Account menu gave focus to nothing, not to Account").toBeFocused();

    // Ctrl+Shift+J is the browser's console: left alone.
    await page.keyboard.press("Control+Shift+J");
    await page.waitForTimeout(200);
    expect(await qs(page).count(), "Ctrl+Shift+J opened Quicksearch: Shift is the browser's console").toBe(0);
    expect(await page.evaluate(() => (window as unknown as { qsPrevented?: boolean }).qsPrevented),
      "Ctrl+Shift+J's default was prevented").toBe(false);
  });

  test("Ctrl+J opens Quicksearch, which asks for the routed kinds by name, shows a dataset under Datasets, opens it on Enter, and says Showing 25 of 30", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const w = word();
    await seed(page, w, 30);
    const searches: Request[] = [];
    page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
    await opened(page, "/workspace/ops");
    const answered = page.waitForResponse((response) => isSearch(response.request()) && qOf(response.request()) === w);
    await field(page).fill(w);
    const response = await answered;
    expect(kindsOf(response.request()), `Quicksearch asked /search for kinds ${JSON.stringify(kindsOf(response.request()))}, not routes.json's eight`)
      .toEqual([...routed].sort());
    expect(new URL(response.url()).searchParams.get("limit")).toBe("25");
    const body = await response.json() as { count: number; total: number; counts: Record<string, number> };
    expect([body.count, body.total], "the server did not count 30 and send 25").toEqual([25, 30]);
    expect(Object.entries(body.counts).filter(([kind, n]) => kind !== "dataset" && n), "rows of other kinds matched the seeded word").toEqual([]);
    await expect(note(page), "a cut answer did not say Showing 25 of 30").toHaveText(`Showing ${body.count} of ${body.total}`);
    await expect(rowLinks(page)).toHaveCount(25);
    expect(await rowLinks(page).locator("strong").allTextContents())
      .toEqual(Array.from({ length: 25 }, (_, i) => `${w}-${String(i + 1).padStart(2, "0")}`));
    const first = rowLinks(page).first();
    await expect(first.locator(".quicksearch-kind")).toHaveText("Dataset");
    await expect(first.locator("small")).toHaveText("default");
    await expect(first.locator("svg.lucide-database"), "the row does not show the icon of the app it opens").toHaveCount(1);
    const layout = await first.evaluate((row) => {
      const name = row.querySelector("strong")!.getBoundingClientRect();
      const kind = row.querySelector(".quicksearch-kind")!.getBoundingClientRect();
      return kind.left >= name.right && Math.abs((kind.top + kind.bottom) / 2 - (name.top + name.bottom) / 2) < name.height;
    });
    expect(layout, "the kind sits under the icon, not beside the name").toBe(true);
    await expect(allResults(page), "a cut answer offers no All results").toHaveAttribute("href", `/workspace/search?q=${w}`);

    // The arrows move focus between the field and the rows, and scroll nothing on their own.
    const list = qs(page).locator(".quicksearch-results");
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).nth(0), "ArrowDown did not reach the first row").toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).nth(1), "ArrowDown on a row did not move to the next").toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(rowLinks(page).nth(0)).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(field(page), "ArrowUp on the first row did not go back to the field").toBeFocused();
    for (let press = 0; press < 25; press += 1) await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).nth(24)).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(allResults(page), "ArrowDown on the last row did not reach All results").toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(allResults(page), "ArrowDown on All results moved off it").toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(rowLinks(page).nth(24), "ArrowUp on All results did not go back to the last row").toBeFocused();
    const seen = await qs(page).evaluate((dialog) => {
      const box = dialog.querySelector(".quicksearch-results")!;
      const listBox = box.getBoundingClientRect();
      const row = (document.activeElement as HTMLElement).getBoundingClientRect();
      const top = dialog.querySelector(".quicksearch-field")!.getBoundingClientRect();
      const frame = dialog.getBoundingClientRect();
      return { scrolls: box.scrollHeight > box.clientHeight, row: row.top >= listBox.top - 0.5 && row.bottom <= listBox.bottom + 0.5,
               field: top.top >= frame.top - 0.5 && top.bottom <= frame.bottom + 0.5 };
    });
    expect(seen.scrolls, "25 rows do not scroll in their list: the list is not the dialog's flexible part").toBe(true);
    expect(seen.row && seen.field, "the last row, or the field, is out of sight").toBe(true);

    // The Datasets chip asks for datasets alone, and the count holds under it. Its answer starts
    // at the top, where the row Enter opens is, though the list was scrolled to its end.
    expect(await list.evaluate((node) => node.scrollTop), "the list was not scrolled, so its reset proves nothing").toBeGreaterThan(0);
    const before = searches.length;
    await chip(page, "Datasets").click();
    await expect.poll(() => searches.length, { timeout: 3_000, message: "pressing Datasets asked nothing" }).toBe(before + 1);
    expect(kindsOf(searches.at(-1)!), "the Datasets chip asked for other kinds").toEqual(["dataset"]);
    await expect(chip(page, "Datasets")).toHaveAttribute("aria-pressed", "true");
    await expect(note(page)).toHaveText("Showing 25 of 30");
    await expect.poll(() => list.evaluate((node) => node.scrollTop),
      { message: "a new answer kept the old scroll: the first row, which Enter opens, is out of sight" }).toBe(0);
    // The row Enter opens is marked with a bar hover never draws.
    await field(page).focus();
    await rowLinks(page).nth(3).hover();
    const marks = await rowLinks(page).evaluateAll((links) => links.slice(0, 4).map((link) => getComputedStyle(link).boxShadow));
    expect(marks[0].includes("inset") && !marks[3].includes("inset"),
      `the first row's mark (${marks[0]}) is not told from the hovered row's (${marks[3]})`).toBe(true);

    // Typing a dataset's name shows its row under Datasets, and Enter opens it, in this tab.
    await field(page).fill(`${w}-07`);
    await expect(note(page)).toHaveText("1 result");
    await expect(rowLinks(page)).toHaveCount(1);
    await expect(rowLinks(page).locator("strong")).toHaveText(`${w}-07`);
    await expect(rowLinks(page).locator(".quicksearch-kind")).toHaveText("Dataset");
    const href = await rowLinks(page).first().getAttribute("href");
    await page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
    await expect(field(page)).toBeFocused();
    await page.keyboard.press("Control+Enter");
    await page.waitForTimeout(200);
    await expect(qs(page), "a modified Enter in the field opened the first row here").toBeVisible();
    await page.keyboard.press("Enter");
    await expect(qs(page), "Enter in the field opened nothing, or Quicksearch stayed open over Data & Media").toHaveCount(0);
    expect(new URL(page.url()).pathname + new URL(page.url()).search, "Enter opened something other than the row's app_url").toBe(href);
    expect(await page.evaluate(() => (window as unknown as { kept?: boolean }).kept), "opening a result reloaded the page").toBe(true);
    await expect(page.getByRole("heading", { name: `Records — ${w}-07` })).toBeVisible();
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("dialog", { name: "Search workspaces" }), "Ctrl+K no longer opens the palette").toBeVisible();
    await page.keyboard.press("Escape");
  });

  test("each chip asks the server for its kinds, Apps asks nothing and lists the registry, and pressing a pressed chip asks for every routed kind again", async ({ page, context }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const searches: Request[] = [];
    page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
    await opened(page, "/workspace/ops");
    await field(page).fill("governance");
    await expect.poll(() => searches.length, { timeout: 3_000, message: "typing asked nothing" }).toBe(1);
    expect(kindsOf(searches[0])).toEqual([...routed].sort());
    const names = await qs(page).getByRole("group", { name: "Filter by kind" }).getByRole("button").evaluateAll((buttons) =>
      buttons.map((button) => button.getAttribute("aria-label") || (button.textContent || "").trim()));
    expect(names, "the chips are not Apps, Objects, Datasets, Pipelines and More").toEqual(
      ["Apps", "Objects", "Datasets", "Pipelines", "More: Workshop modules, AIP Logic, Investigations, Entity resolution"]);
    const pairs: Array<[string, RegExp, string[]]> = [
      ["Objects", /^Objects$/, ["object", "object_type"]], ["Datasets", /^Datasets$/, ["dataset"]],
      ["Pipelines", /^Pipelines$/, ["pipeline_graph"]], ["More", /^More/, ["aip_logic", "entity_resolution", "investigation_graph", "workshop"]],
    ];
    for (const [label, name, kinds] of pairs) {
      const before = searches.length;
      await chip(page, name).click();
      await expect.poll(() => searches.length, { timeout: 3_000, message: `pressing ${label} asked nothing: the chip does not ask the server` }).toBe(before + 1);
      expect(kindsOf(searches.at(-1)!), `the ${label} chip asked for ${JSON.stringify(kindsOf(searches.at(-1)!))}, not ${JSON.stringify(kinds)}`).toEqual(kinds);
      await expect(chip(page, name)).toHaveAttribute("aria-pressed", "true");
      const borders = [await chip(page, name).evaluate((button) => getComputedStyle(button).borderTopColor),
                       await chip(page, "Apps").evaluate((button) => getComputedStyle(button).borderTopColor)];
      expect(borders[0] !== borders[1], `a pressed ${label} chip has the border of an unpressed one (${borders[0]})`).toBe(true);
      await chip(page, name).click();
      await expect.poll(() => searches.length, { timeout: 3_000, message: `pressing ${label} again asked nothing: it did not ask for every routed kind` }).toBe(before + 2);
      expect(kindsOf(searches.at(-1)!)).toEqual([...routed].sort());
      await expect(chip(page, name)).toHaveAttribute("aria-pressed", "false");
    }

    const label = new Map(registry.categories.map((category) => [category.id, category.label]));
    const governed = registry.apps.filter((app) => `${app.label} ${app.description} ${label.get(app.category)}`.toLowerCase().includes("governance"));
    const before = searches.length;
    await chip(page, "Apps").click();
    await page.waitForTimeout(400);
    expect(searches.length, "the Apps chip asked /search").toBe(before);
    await expect(rowLinks(page)).toHaveCount(governed.length);
    expect(await rowLinks(page).locator("strong").allTextContents()).toEqual(governed.map((app) => app.label));
    for (const [index, app] of governed.entries()) {
      const row = rowLinks(page).nth(index);
      await expect(row.locator(".quicksearch-kind")).toHaveText("App");
      await expect(row.locator("small")).toHaveText(label.get(app.category)!);
      await expect(row.locator(`svg.lucide-${kebab(app.icon)}`), `${app.label} draws no ${app.icon} icon`).toHaveCount(1);
    }
    await expect(note(page)).toHaveText(`${governed.length} ${governed.length === 1 ? "app" : "apps"}`);
    await field(page).focus();
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).first()).toBeFocused();
    // A modified Enter is the link's own: a new tab, and Quicksearch stays.
    const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await page.keyboard.press("Control+Enter");
    await expect(qs(page), "a modified Enter on a row closed Quicksearch").toBeVisible();
    expect(new URL(page.url()).pathname, "a modified Enter on a row moved this tab").toBe("/workspace/ops");
    const popup = await tab;
    expect(popup, "a modified Enter on a row opened no new tab").not.toBeNull();
    await popup?.close();
    await rowLinks(page).first().focus();
    await page.keyboard.press("Enter");
    await expect(qs(page)).toHaveCount(0);
    expect(new URL(page.url()).pathname, "Enter on an app row did not open the app").toBe(`/workspace/${governed[0].id}`);
  });

  test("an empty or blank field asks nothing, a word typed fast asks once, a word nothing holds says No results, and a cleared field shows nothing", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const w = word();
    await seed(page, w, 1);
    const searches: Request[] = [];
    page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
    await opened(page, "/workspace/ops");
    await field(page).evaluate((input) =>
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true, cancelable: true })));
    await expect(qs(page), "an Escape that ends an IME composition closed Quicksearch").toBeVisible();
    await field(page).pressSequentially("   ");
    await page.waitForTimeout(500);
    expect(searches.length, "a blank query asked /search").toBe(0);
    await expect(note(page)).toHaveText("Type to search.");
    await field(page).fill("");
    const none = `${word()}none`;
    const answered = page.waitForResponse((response) => isSearch(response.request()) && qOf(response.request()) === none);
    await field(page).pressSequentially(none, { delay: 40 });
    await answered;
    await page.waitForTimeout(500);
    expect(searches.length, `typing ${none} sent ${searches.length} requests, not one`).toBe(1);
    await expect(note(page)).toHaveText("No results");
    await expect(rowLinks(page)).toHaveCount(0);
    await field(page).fill(w);
    await expect(rowLinks(page)).toHaveCount(1);
    // Safari sends the Enter that commits a composition after compositionend, as keyCode 229.
    await field(page).evaluate((input) =>
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true, cancelable: true })));
    await page.waitForTimeout(300);
    await expect(qs(page), "the Enter that commits an IME composition opened the first row").toBeVisible();
    const asked = searches.length;
    await field(page).fill("");
    await expect(note(page)).toHaveText("Type to search.");
    await expect(rowLinks(page), "a cleared field kept the last answer's rows").toHaveCount(0);
    await page.waitForTimeout(400);
    expect(searches.length, "clearing the field asked /search").toBe(asked);
  });

  test("a late answer for older text never replaces the newer one, Enter opens no row left from before, and a row that leaves with its answer gives focus back to the field", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const held: Array<() => Promise<void>> = [];
    await page.route((url) => url.pathname === "/search", async (route) => {
      const q = new URL(route.request().url()).searchParams.get("q") || "";
      const body = JSON.stringify(answer([mockRow("dataset", `id-${q}`, q)]));
      const send = () => route.fulfill({ contentType: "application/json", body }).catch(() => {});
      if (q === "second") held.push(send);
      else await send();
    });
    await opened(page, "/workspace/ops");
    const names = () => rowLinks(page).locator("strong").allTextContents();
    await field(page).fill("second");
    await expect.poll(() => held.length, { message: "the held request was never sent" }).toBe(1);
    await field(page).fill("third");
    await expect(rowLinks(page).locator("strong")).toHaveText(["third"]);
    await expect(note(page)).toHaveText("1 result");
    await held.shift()!();
    await page.waitForTimeout(300);
    expect(await names(), "an older answer replaced the rows for the newer text").toEqual(["third"]);

    await field(page).fill("first");
    await expect(rowLinks(page).locator("strong")).toHaveText(["first"]);
    await field(page).fill("second");
    await expect.poll(() => held.length).toBe(1);
    await expect(qs(page).locator(".quicksearch-results")).toHaveAttribute("aria-busy", "true");
    await page.keyboard.press("Enter");
    await page.waitForTimeout(200);
    await expect(qs(page), "Enter in the field opened a row left from before while a newer answer was awaited").toBeVisible();
    expect(new URL(page.url()).pathname).toBe("/workspace/ops");
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).first()).toBeFocused();
    expect(serious(await new AxeBuilder({ page }).include(".quicksearch").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
      "axe, with Quicksearch searching").toEqual([]);
    await held.shift()!();
    await expect(rowLinks(page).locator("strong")).toHaveText(["second"]);
    await expect(field(page), "a row that left with the old answer left focus on the page").toBeFocused();
  });

  test("a chunk that fails to load says so inside the dialog, Escape closes it while its code loads, a refused query shows the server's reason, and a failure or no backend says so", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const chunk = /\/assets\/Quicksearch-[\w-]+\.js$/;
    await page.route((url) => chunk.test(url.pathname), (route) => route.abort());
    await page.goto("/workspace/ops");
    await expect(page.locator(".sidebar")).toBeVisible();
    await page.keyboard.press("Control+j");
    await expect(qs(page).getByRole("alert"), "a chunk that failed to load said nothing").toHaveText(/Search could not load/);
    expect(await qs(page).getByRole("button", { name: "Try again" }).count(),
      "a chunk that failed to load offered a Try again that cannot help").toBe(0);
    await expect(page.locator(".sidebar")).toBeVisible();
    await page.keyboard.press("Escape");
    await page.unrouteAll({ behavior: "ignoreErrors" });

    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    await page.route((url) => chunk.test(url.pathname), async (route) => { await gate; await route.continue().catch(() => {}); });
    await page.reload();
    await expect(page.locator(".sidebar")).toBeVisible();
    await page.keyboard.press("Control+j");
    await expect(qs(page).getByText("Loading search...")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(qs(page), "Escape did not close Quicksearch while its code loaded").toHaveCount(0);
    release();
    await page.unrouteAll({ behavior: "ignoreErrors" });

    const words = Array.from({ length: 33 }, (_, n) => `w${n}`).join(" ");
    const message = ((await (await page.request.get(`/search?q=${encodeURIComponent(words)}`)).json()) as { detail: { message: string } }).detail.message;
    await page.keyboard.press("Control+j");
    await expect(field(page)).toBeFocused();
    await field(page).fill(words);
    await expect(qs(page).getByRole("alert"), "the 422 did not show the server's reason").toHaveText(message);
    await expect(rowLinks(page)).toHaveCount(0);
    await page.route((url) => url.pathname === "/search", (route) => route.fulfill({ status: 500, body: "held back" }));
    await field(page).fill("qsfail");
    await expect(qs(page).getByRole("alert"), "a 500 was not called a failure").toHaveText("Search failed: 500 Internal Server Error");
    await chip(page, "Apps").click();
    await expect(qs(page).getByRole("alert"), "the Apps chip showed the last search's failure").toHaveCount(0);
    await chip(page, "Apps").click();
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route((url) => url.pathname === "/search", (route) => route.abort());
    await field(page).fill("qsnone");
    await expect(qs(page).getByRole("alert"), "a request that never reached the backend was not called so").toHaveText("Search could not reach the backend.");
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("the Search row opens Quicksearch at 1280, 1024, 375 and on a landscape phone, on screen, with no sideways scroll, axe-clean, Tab held inside, and Escape gives focus back to the row", async ({ page }) => {
    test.setTimeout(90_000);
    const rows = Array.from({ length: 25 }, (_, i) => mockRow(routed[i % routed.length], `q${i}`, `Q${i}_${"x".repeat(60)}`));
    await page.route((url) => url.pathname === "/search", (route) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify(answer(rows, 30)) }));
    for (const [width, height] of [[1280, 800], [1024, 768], [375, 812], [812, 375]] as const) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/ops");
        await expect(searchRow(page)).toBeVisible();
        expect(await qs(page).count(), `${width}px: Quicksearch is open before it is asked for`).toBe(0);
        await searchRow(page).click();
        await expect(qs(page), `${width}px: the Search row opened no Quicksearch`).toBeVisible();
        await expect(field(page)).toBeFocused();
        await field(page).fill("long");
        await expect(note(page)).toHaveText("Showing 25 of 30");
        await expect(rowLinks(page)).toHaveCount(25);
        const fit = await qs(page).evaluate((dialog) => {
          const frame = dialog.getBoundingClientRect();
          const inside = (box: DOMRect, outer: { left: number; top: number; right: number; bottom: number }) =>
            box.left >= outer.left - 0.5 && box.top >= outer.top - 0.5 && box.right <= outer.right + 0.5 && box.bottom <= outer.bottom + 0.5;
          const screen = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
          const list = dialog.querySelector(".quicksearch-results") as HTMLElement;
          // All results sits under the list, outside its scroll: in sight with the list at its top.
          list.scrollTop = 0;
          const more = dialog.querySelector(".quicksearch-all");
          const all = Boolean(more) && !list.contains(more) && inside(more!.getBoundingClientRect(), frame) && inside(more!.getBoundingClientRect(), screen);
          list.scrollTop = list.scrollHeight;
          const last = Array.from(dialog.querySelectorAll("a.quicksearch-row")).at(-1)!.getBoundingClientRect();
          return {
            onScreen: inside(frame, screen),
            sideways: dialog.scrollWidth > dialog.clientWidth || list.scrollWidth > list.clientWidth,
            chips: Array.from(dialog.querySelectorAll(".quicksearch-chips button")).every((button) => inside(button.getBoundingClientRect(), frame)),
            last: inside(last, list.getBoundingClientRect()) && inside(last, frame),
            all,
          };
        });
        expect(fit.onScreen, `${width}px: Quicksearch runs off the screen`).toBe(true);
        expect(fit.sideways, `${width}px: Quicksearch scrolls sideways`).toBe(false);
        expect(fit.chips, `${width}px: a chip spills out of Quicksearch`).toBe(true);
        expect(fit.last, `${width}px: the last row cannot be scrolled into sight`).toBe(true);
        expect(fit.all, `${width}px: All results is out of sight, or inside the list's scroll`).toBe(true);
        expect(serious(await new AxeBuilder({ page }).include(".quicksearch").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
          `${width}px: axe, with Quicksearch open`).toEqual([]);
        if (width === 1024) {
          const page0 = await page.evaluate(() => ({ y: window.scrollY, room: document.documentElement.scrollHeight - window.innerHeight }));
          const box = (await qs(page).locator(".quicksearch-results").boundingBox())!;
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
          for (let turn = 0; turn < 3; turn += 1) {
            await page.mouse.wheel(0, 2_000);
            await page.waitForTimeout(150);
          }
          await page.keyboard.press("PageDown");
          await page.waitForTimeout(150);
          expect(await page.evaluate(() => window.scrollY), `${width}px: a scroll past the list's end moved the page behind Quicksearch (room ${page0.room}px)`)
            .toBe(page0.y);
        }
        if (width === 1280) {
          await field(page).focus();
          await page.keyboard.press("Shift+Tab");
          await expect(allResults(page), "Shift+Tab from the field left Quicksearch").toBeFocused();
          await page.keyboard.press("Tab");
          await expect(field(page), "Tab from All results did not come back to the field").toBeFocused();
        }
        await page.keyboard.press("Escape");
        await expect(qs(page)).toHaveCount(0);
        await expect(searchRow(page), `${width}px: closing Quicksearch did not give focus back to the Search row`).toBeFocused();
      });
    }
  });

  test("Backspace on a Quicksearch row leaves the platform graph's selected node where it is", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.route((url) => url.pathname === "/search", (route) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify(answer([mockRow("dataset", "kept", "kept")])) }));
    // A dataset of its own, so the graph has a node to keep on a fresh database.
    const kept = word();
    expect((await page.request.post("/data-assets", { data: { id: kept, display_name: kept, kind: "dataset", asset_schema: {}, records: [] } })).ok()).toBeTruthy();
    await page.goto("/workspace/graph");
    const nodes = page.locator(".react-flow__node");
    await expect(nodes.first(), "the platform graph drew no node to keep").toBeVisible({ timeout: 20_000 });
    const count = await nodes.count();
    await nodes.first().click();
    await expect(page.locator(".react-flow__node.selected"), "clicking a node did not select it").toHaveCount(1);
    await page.keyboard.press("Control+j");
    await expect(field(page)).toBeFocused();
    await field(page).fill("kept");
    await expect(rowLinks(page)).toHaveCount(1);
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).first()).toBeFocused();
    await page.keyboard.press("Backspace");
    await page.waitForTimeout(200);
    await expect(nodes, "Backspace on a Quicksearch row deleted the graph's selected node behind it").toHaveCount(count);
    await page.keyboard.press("Escape");
  });

  test("a key pressed in Quicksearch over a builder is Quicksearch's: Backspace and Ctrl+V on a row leave the canvas alone", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.route((url) => url.pathname === "/search", (route) =>
      route.fulfill({ contentType: "application/json", body: JSON.stringify(answer([mockRow("dataset", "kept", "kept")])) }));
    await page.goto("/workspace/workshop");
    const create = page.getByRole("button", { name: "Create draft" });
    await expect(create.or(page.locator(".visual-builder-shell")).first()).toBeVisible();
    if (await create.isVisible()) await create.click();
    await expect(page.locator(".node-library-list button").first()).toBeVisible();
    await page.locator(".node-library-list button").first().click();
    await expect(page.getByRole("button", { name: "Delete node", exact: true })).toBeEnabled();
    const nodes = page.locator(".react-flow__node");
    const count = await nodes.count();
    expect(count, "the builder drew no node to keep").toBeGreaterThan(0);
    // The selected node goes on the builder's clipboard, so a paste that got through would show.
    await page.keyboard.press("Control+c");
    await page.keyboard.press("Control+j");
    await expect(field(page)).toBeFocused();
    await field(page).fill("kept");
    await expect(rowLinks(page)).toHaveCount(1);
    await page.keyboard.press("ArrowDown");
    await expect(rowLinks(page).first()).toBeFocused();
    for (const key of ["Control+v", "Control+d", "Backspace", "Delete"]) {
      await page.keyboard.press(key);
      await page.waitForTimeout(150);
      await expect(nodes, `${key} pressed on a Quicksearch row edited the canvas behind it`).toHaveCount(count);
    }
    await page.keyboard.press("Escape");
    await expect(qs(page)).toHaveCount(0);
  });

  // H3. The search page: every match for a text on a page with a URL. Its kinds count what the
  // server counted, each row links to its route, and Quicksearch's All results opens it.
  test.describe("Search page (H3)", () => {
    const main = (page: Page) => page.locator("main.workspace");
    const box = (page: Page) => main(page).getByRole("searchbox", { name: "Search" });
    const kinds = (page: Page) => main(page).getByRole("navigation", { name: "Kinds" });
    const pageRows = (page: Page) => main(page).locator("a.search-page-row");
    const pageNote = (page: Page) => main(page).locator(".search-page-note");
    // The page's own alert: the offline banner is an alert in the workspace too.
    const pageAlert = (page: Page) => main(page).locator(".search-page-body [role=alert]");
    const facetLink = (page: Page, label: string) =>
      kinds(page).getByRole("link").filter({ has: page.getByText(label, { exact: true }) });
    const facetCounts = (page: Page) => kinds(page).getByRole("link").evaluateAll((links) =>
      links.map((link) => [link.querySelector("span")!.textContent!.trim(), link.querySelector(".search-page-count")!.textContent!.trim()]));
    // The labels a kind is shown by: constants here, so a label bound to the wrong kind fails.
    const LABEL: Record<string, string> = {
      dataset: "Dataset", pipeline_graph: "Pipeline", workshop: "Workshop module", aip_logic: "AIP Logic",
      investigation_graph: "Investigation", entity_resolution: "Entity resolution", object: "Object", object_type: "Object type",
    };
    const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
    const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
    async function post(page: Page, path: string, data: unknown) {
      const response = await page.request.post(path, { data });
      expect(response.ok(), `${path}: ${response.status()} ${await response.text()}`).toBeTruthy();
    }
    // A route that answers /search by its text and kinds, from a table of answers.
    async function answers(page: Page, table: (q: string, kinds: string[]) => unknown | Promise<unknown>) {
      await page.route((url) => url.pathname === "/search", async (route) => {
        const url = new URL(route.request().url());
        const body = await table(url.searchParams.get("q") || "", url.searchParams.getAll("kind").sort());
        await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) }).catch(() => {});
      });
    }

    test("the search page counts each kind as the server does, hides a kind with none, links every row to its route, and a kind asks the server for itself", async ({ page, context }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width: 1280, height: 800 });
      const w = word();
      const source = `searchsrc_${Date.now().toString(36)}`;
      await post(page, "/data-assets", { id: source, display_name: source, kind: "dataset", asset_schema: {}, records: [] });
      await post(page, "/object-types", { id: `${w}_type`, display_name: `${w}_type`, description: "", properties: { name: { type: "string" } } });
      for (const n of [1, 2, 3, 4]) {
        await post(page, "/objects", { id: `${w}_o${n}`, object_type_id: `${w}_type`, source_asset_id: source, properties: { name: `${w} object ${n}` } });
      }
      await seed(page, w, 6);
      for (const n of [1, 2]) await post(page, "/pipeline-builder/graphs", { id: `${w}_g${n}`, display_name: `${w} graph ${n}` });
      for (const n of [1, 2, 3]) await post(page, "/artifacts", { id: `${w}_a${n}`, artifact_type: "aip_logic", display_name: `${w} logic ${n}` });
      for (const n of [1, 2, 3, 4, 5]) await post(page, "/artifacts", { id: `${w}_w${n}`, artifact_type: "workshop", display_name: `${w} module ${n}` });
      const expected = { dataset: 6, pipeline_graph: 2, workshop: 5, aip_logic: 3, investigation_graph: 0, entity_resolution: 0, object: 4, object_type: 1 };
      const truth = await (await page.request.get(`/search?q=${w}&${routed.map((kind) => `kind=${kind}`).join("&")}&limit=250`)).json() as
        { total: number; counts: Record<string, number>; results: Array<{ kind: string; title: string; app_url: string }> };
      expect(truth.counts, `seeding made rows of another kind: ${JSON.stringify(truth.counts)}`).toEqual(expected);

      const searches: Request[] = [];
      page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
      const answered = page.waitForResponse((response) => isSearch(response.request()) && qOf(response.request()) === w);
      await page.goto(`/workspace/search?q=${w}`);
      await answered;
      await expect(pageNote(page)).toHaveText("21 results");
      await page.waitForTimeout(400);
      expect(searches.length, `the page asked /search ${searches.length} times, not once`).toBe(1);
      expect(kindsOf(searches[0]), `the page asked /search for kinds ${JSON.stringify(kindsOf(searches[0]))}, not routes.json's eight`).toEqual([...routed].sort());
      expect(new URL(searches[0].url()).searchParams.get("limit")).toBe("250");
      const listed = [["All kinds", "21"], ...routed.filter((kind) => expected[kind as keyof typeof expected] > 0)
        .map((kind) => [LABEL[kind], String(expected[kind as keyof typeof expected])])];
      expect(await facetCounts(page), "the kinds do not count what the server counted, or a kind with nothing behind it is shown").toEqual(listed);
      await expect(facetLink(page, "All kinds")).toHaveAttribute("aria-current", "page");
      expect(await pageRows(page).evaluateAll((links) => links.map((link) => link.getAttribute("href"))),
        "the rows do not link to their routes, in the server's order").toEqual(truth.results.map((row) => row.app_url));
      expect(await pageRows(page).locator(".search-page-kind").allTextContents()).toEqual(truth.results.map((row) => LABEL[row.kind]));

      // A row opens its place in this tab; a modified click keeps the link's own new tab.
      const first = pageRows(page).filter({ hasText: `${w}-01` });
      const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
      await first.click({ modifiers: ["Control"] });
      const popup = await tab;
      expect(popup, "a modified click on a row opened no new tab").not.toBeNull();
      await popup?.close();
      expect(new URL(page.url()).search, "a modified click on a row moved this tab").toBe(`?q=${w}`);
      const href = await first.getAttribute("href");
      await keep(page);
      await first.click();
      await expect(page.getByRole("heading", { name: `Records — ${w}-01` })).toBeVisible();
      expect(new URL(page.url()).pathname + new URL(page.url()).search, "a row opened something other than its route").toBe(href);
      expect(await kept(page), "opening a row reloaded the page").toBe(true);
      await page.goBack();
      await expect(page).toHaveURL(new RegExp(`/workspace/search\\?q=${w}$`));
      await expect(box(page)).toHaveValue(w);
      await expect(pageNote(page)).toHaveText("21 results");

      // A kind asks the server for itself; the counts beside it stay the server's.
      const before = searches.length;
      await facetLink(page, "Dataset").click();
      await expect.poll(() => searches.length, { timeout: 3_000, message: "pressing Dataset did not ask once, for [dataset]" }).toBe(before + 1);
      expect(kindsOf(searches.at(-1)!), "pressing a kind asked for every kind again").toEqual(["dataset"]);
      await expect(pageNote(page)).toHaveText("6 results");
      expect(await pageRows(page).locator(".search-page-kind").allTextContents()).toEqual(Array(6).fill("Dataset"));
      await expect(facetLink(page, "Dataset")).toHaveAttribute("aria-current", "page");
      await expect(facetLink(page, "Dataset"), "choosing a kind took focus from it").toBeFocused();
      expect(await facetCounts(page), "pressing Dataset changed the other kinds' counts").toEqual(listed);
      const asked = searches.length;
      await facetLink(page, "All kinds").click();
      await expect(pageRows(page)).toHaveCount(21);
      await page.waitForTimeout(400);
      expect(searches.length, "All kinds asked again: the counts answer for this text was not kept").toBe(asked);
    });

    test("Quicksearch's All results opens the search page with the typed text, which lists every match, and gives focus to its field", async ({ page }) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width: 1280, height: 800 });
      const w = word();
      await seed(page, w, 30);
      const searches: Request[] = [];
      page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
      await page.goto("/workspace/ops");
      await searchRow(page).click();
      await field(page).fill(w);
      await expect(note(page)).toHaveText("Showing 25 of 30");
      await expect(allResults(page), "All results links to the page for other text").toHaveAttribute("href", `/workspace/search?q=${w}`);
      await keep(page);
      await allResults(page).click();
      await expect(qs(page), "Quicksearch stayed open over the search page").toHaveCount(0);
      await expect(page, "All results opened another page").toHaveURL(new RegExp(`/workspace/search\\?q=${w}$`));
      expect(await kept(page), "All results reloaded the page").toBe(true);
      await expect(main(page).getByRole("heading", { level: 1, name: "Search" }), "All results opened Home, not the search page").toBeVisible();
      await expect(box(page), "the search page's field does not hold the typed text").toHaveValue(w);
      await expect(box(page), "the search page's field does not have focus").toBeFocused();
      await expect(pageNote(page), "the page does not list all 30 matches").toHaveText("30 results");
      expect(await pageRows(page).locator("strong").allTextContents())
        .toEqual(Array.from({ length: 30 }, (_, i) => `${w}-${String(i + 1).padStart(2, "0")}`));
      expect(new URL(searches.at(-1)!.url()).searchParams.get("limit")).toBe("250");
      expect(await facetCounts(page)).toEqual([["All kinds", "30"], ["Dataset", "30"]]);

      // From the page already open for that text, All results would open nothing: it is not offered.
      await page.keyboard.press("Control+j");
      await field(page).fill(w);
      await expect(note(page)).toHaveText("Showing 25 of 30");
      expect(await allResults(page).count(), "All results offered the page already open").toBe(0);
      await page.keyboard.press("Escape");

      // With the code cached, in the same document: typed spaces are not carried, and Enter on All
      // results gives the page's field focus, after Quicksearch has handed it back to its opener.
      await page.goBack();
      await expect(page).toHaveURL(/\/workspace\/ops$/);
      await searchRow(page).click();
      await field(page).fill(`  ${w}  `);
      await expect(allResults(page), "All results carries the typed spaces").toHaveAttribute("href", `/workspace/search?q=${w}`);
      await allResults(page).focus();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(new RegExp(`/workspace/search\\?q=${w}$`));
      await expect(box(page), "with its code cached, the page's field did not take focus").toBeFocused();
      expect(await kept(page), "a history step or All results reloaded the page").toBe(true);

      // From the search page itself, for other text: the page stays, and its field takes focus.
      await box(page).fill(`${w}none`);
      await box(page).press("Enter");
      await expect(pageNote(page)).toHaveText("No results");
      await searchRow(page).click();
      await field(page).fill(w);
      await allResults(page).focus();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(new RegExp(`/workspace/search\\?q=${w}$`));
      await expect(pageNote(page)).toHaveText("30 results");
      await expect(box(page), "All results from the search page left focus on Quicksearch's opener").toBeFocused();
      // From a kind of that text, All results drops the kind, and the field takes focus too.
      await facetLink(page, "Dataset").click();
      await expect(page).toHaveURL(new RegExp(`/workspace/search\\?q=${w}&kind=dataset$`));
      await searchRow(page).click();
      await field(page).fill(w);
      await allResults(page).click();
      await expect(page).toHaveURL(new RegExp(`/workspace/search\\?q=${w}$`));
      await expect(box(page), "All results from a kind of the same text left focus on Quicksearch's opener").toBeFocused();
      // The page open for that text, however its URL spells it, is not offered either.
      await page.goto(`/workspace/search?kind=&q=${w}&utm=x`);
      await expect(pageNote(page)).toHaveText("30 results");
      await page.keyboard.press("Control+j");
      await field(page).fill(w);
      await expect(note(page)).toHaveText("Showing 25 of 30");
      expect(await allResults(page).count(), "All results offered the page already open, spelled another way").toBe(0);
    });

    test("a cut is stated: the search page says Showing 250 of 1,234 and that there is no next page, its kinds count what the server counted, and Quicksearch offers All results only for a cut answer of its own", async ({ page }) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width: 1280, height: 800 });
      const rows = (kind: string, n: number, prefix: string) => Array.from({ length: n }, (_, i) => mockRow(kind, `${prefix}${i}`, `${prefix}${i}`));
      let release: () => void = () => {};
      const held = new Promise<void>((resolve) => { release = resolve; });
      await answers(page, async (q, asked) => {
        if (q === "cut" && asked.length > 1) return answer(rows("dataset", 250, "cut"), 1234, { dataset: 1200, workshop: 34 });
        if (q === "cut" && asked[0] === "dataset") return answer(rows("dataset", 250, "cutd"), 1200, { dataset: 1200 });
        if (q === "cut" && asked[0] === "workshop") return answer(rows("workshop", 34, "cutw"), 34, { workshop: 34 });
        if (q === "edge25") return answer(rows("dataset", 25, "e"), 25, { dataset: 25 });
        if (q === "edge26") return answer(rows("dataset", 25, "f"), 26, { dataset: 26 });
        if (q === "held") { await held; return answer(rows("dataset", 25, "h"), 26, { dataset: 26 }); }
        return answer([], 0);
      });
      await page.goto("/workspace/search?q=cut");
      await expect(pageNote(page), "a cut answer did not say Showing 250 of 1,234 and that there is no next page")
        .toHaveText("Showing 250 of 1,234, best matches first. Choose a kind or add a word to narrow them; there is no next page.");
      await expect(pageRows(page)).toHaveCount(250);
      expect(await facetCounts(page), "the kinds were counted from the rows sent, not the server's counts")
        .toEqual([["All kinds", "1,234"], ["Dataset", "1,200"], ["Workshop module", "34"]]);
      await facetLink(page, "Dataset").click();
      await expect(pageNote(page)).toHaveText("Showing 250 of 1,200, best matches first. Add a word to narrow them; there is no next page.");
      await facetLink(page, "Workshop module").click();
      await expect(pageNote(page)).toHaveText("34 results");
      await expect(pageRows(page)).toHaveCount(34);

      await page.keyboard.press("Control+j");
      await field(page).fill("edge25");
      await expect(note(page)).toHaveText("25 results");
      expect(await allResults(page).count(), "All results is offered for an answer that was not cut").toBe(0);
      await field(page).fill("edge26");
      await expect(allResults(page), "a cut answer offers no All results").toBeVisible();
      await chip(page, "Apps").click();
      await expect(allResults(page), "All results stayed under the Apps chip").toHaveCount(0);
      await chip(page, "Apps").click();
      await expect(allResults(page)).toBeVisible();
      await field(page).fill("held");
      await page.waitForTimeout(400);
      expect(await allResults(page).count(), "All results stayed while a newer answer was awaited: it would open text left from before").toBe(0);
      release();
      await field(page).fill("edge26");
      await expect(note(page)).toHaveText("Showing 25 of 26");
      const first = await rowLinks(page).first().getAttribute("href");
      await field(page).focus();
      await page.keyboard.press("Enter");
      await expect(qs(page)).toHaveCount(0);
      expect(new URL(page.url()).pathname + new URL(page.url()).search, "Enter in the field opened All results, not the first row (CE)").toBe(first);
    });

    test("the bare search page asks nothing and loads only when opened; a kind no screen opens is named and never sent; a refused search shows the server's reason; a failure, no backend or no match says so, and Search asks again", async ({ page }) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width: 1280, height: 800 });
      const searches: Request[] = [];
      const chunks: string[] = [];
      page.on("request", (request) => {
        if (isSearch(request)) searches.push(request);
        if (/\/assets\/Search-[\w-]+\.js$/.test(new URL(request.url()).pathname)) chunks.push(request.url());
      });
      await page.goto("/workspace/decision");
      await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
      expect(chunks, "the search page's code rode another route").toEqual([]);
      await page.goto("/workspace/search");
      await expect(main(page).getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
      await expect(page).toHaveTitle("Search · Ontology AIP");
      expect(chunks.length, "/workspace/search fetched no Search chunk: its code rode the entry").toBe(1);
      await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
      expect(searches.length, "the bare page asked /search").toBe(0);
      await expect(box(page)).toBeFocused();
      await expect(main(page).getByText("Search every resource")).toBeVisible();
      expect(await kinds(page).count(), "the bare page lists kinds with nothing behind them").toBe(0);
      const recents = await page.evaluate(() => window.localStorage.getItem("ontology.recents") || "[]");
      expect(recents.includes('"search"'), "the search page was recorded as a recent").toBe(false);
      expect(await page.locator(".sidebar [aria-current]").count(), "a sidebar row is marked current on the search page").toBe(0);

      await answers(page, (q, asked) => {
        if (q === "qsevent") return answer([mockRow("dataset", "ev1", "ev1"), mockRow("dataset", "ev2", "ev2")], 2, { dataset: 2 });
        if (q === "qsfacet" && asked.length === 1) throw new Error("held back");
        if (q === "qsfacet") return answer([mockRow("dataset", "fa1", "fa1")], 1, { dataset: 1 });
        return answer([], 0);
      });
      await page.goto("/workspace/search?q=qsevent&kind=event");
      await expect(main(page).getByText('Search has no kind named "event"')).toBeVisible();
      await expect(facetLink(page, "All kinds")).toHaveAttribute("href", "/workspace/search?q=qsevent");
      await expect(main(page).getByRole("link", { name: "Search every kind" }), "a kind no screen opens offers no way to every kind")
        .toHaveAttribute("href", "/workspace/search?q=qsevent");
      await page.waitForTimeout(400);
      const asked = searches.filter((request) => qOf(request) === "qsevent");
      expect(asked.length, `the page asked ${asked.length} times for an unknown kind, not once`).toBe(1);
      expect(kindsOf(asked[0]), "the page sent kind=event to /search").toEqual([...routed].sort());
      expect(await kinds(page).locator("[aria-current]").count(), "a kind is marked current for one no screen opens").toBe(0);
      await box(page).press("Enter");
      await expect(page, "a search kept the kind no screen opens").toHaveURL(/\/workspace\/search\?q=qsevent$/);
      await page.goto("/workspace/search?q=qsempty");
      await expect(pageNote(page)).toHaveText("No results");
      await expect(main(page).getByText('No results for "qsempty"')).toBeVisible();
      expect(await kinds(page).count(), "a text that matches nothing lists kinds with nothing behind them").toBe(0);
      await page.goto("/workspace/search?q=qsempty&kind=dataset");
      await expect(main(page).getByText("Check the spelling, or try another word.")).toBeVisible();
      // A kind no screen opens, for text that matches nothing, lists no kinds and still has its way out.
      await page.goto("/workspace/search?q=qsempty&kind=event");
      await expect(main(page).getByText('Search has no kind named "event"')).toBeVisible();
      expect(await kinds(page).count()).toBe(0);
      await expect(main(page).getByRole("link", { name: "Search every kind" }), "a kind no screen opens, for text that matches nothing, has no way out")
        .toHaveAttribute("href", "/workspace/search?q=qsempty");
      // A failed kind request keeps the kinds beside it, so All kinds is still a way out.
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route((url) => url.pathname === "/search", (route) => {
        const asked = new URL(route.request().url()).searchParams.getAll("kind");
        return asked.length === 1
          ? route.fulfill({ status: 500, body: "held back" })
          : route.fulfill({ contentType: "application/json", body: JSON.stringify(answer([mockRow("dataset", "fa1", "fa1")], 1, { dataset: 1 })) });
      });
      await page.goto("/workspace/search?q=qsfacet&kind=dataset");
      await expect(pageAlert(page)).toContainText("Search failed: 500");
      await expect(kinds(page), "a failed kind request took the kinds with it").toBeVisible();
      await page.unrouteAll({ behavior: "ignoreErrors" });

      const words = Array.from({ length: 33 }, (_, n) => `w${n}`).join(" ");
      const message = ((await (await page.request.get(`/search?q=${encodeURIComponent(words)}`)).json()) as { detail: { message: string } }).detail.message;
      await page.goto(`/workspace/search?q=${encodeURIComponent(words)}`);
      await expect(pageAlert(page), "the 422 did not show the server's reason").toHaveText(message);
      await page.route((url) => url.pathname === "/search", (route) => route.fulfill({ status: 500, body: "held back" }));
      await page.goto("/workspace/search?q=qsfail");
      await expect(pageAlert(page), "a 500 was not called a failure").toHaveText("Search failed: 500 Internal Server Error");
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route((url) => url.pathname === "/search", (route) => route.abort());
      await page.goto("/workspace/search?q=qsnone");
      await expect(pageAlert(page), "a request that never reached the backend was not called so").toHaveText("Search could not reach the backend.");
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await answers(page, () => answer([mockRow("dataset", "back", "back")], 1, { dataset: 1 }));
      await main(page).getByRole("button", { name: "Search" }).click();
      await expect(pageRows(page), "after a failure, Search did not ask again").toHaveCount(1);
      // On a kind no screen opens, the same text drops the kind and still asks again.
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route((url) => url.pathname === "/search", (route) => route.abort());
      await page.goto("/workspace/search?q=qsnone&kind=event");
      await expect(pageAlert(page)).toHaveText("Search could not reach the backend.");
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await answers(page, () => answer([mockRow("dataset", "back", "back")], 1, { dataset: 1 }));
      await main(page).getByRole("button", { name: "Search" }).click();
      await expect(page).toHaveURL(/\/workspace\/search\?q=qsnone$/);
      await expect(pageRows(page), "after a failure on a kind no screen opens, Search did not ask again").toHaveCount(1);
    });

    test("a late answer never replaces a newer one, for a kind or a search, rows from before never show, not even an earlier request's for the same place, a kind with no match stays listed, and a history step that takes the row with focus gives focus to the field", async ({ page }) => {
      await page.setViewportSize({ width: 1280, height: 800 });
      let lateAll = 0;
      let lateDataset = 0;
      let releaseDataset: () => void = () => {};
      const datasetHeld = new Promise<void>((resolve) => { releaseDataset = resolve; });
      let releaseLate: () => void = () => {};
      const lateHeld = new Promise<void>((resolve) => { releaseLate = resolve; });
      let releaseWorkshop: () => void = () => {};
      const workshopHeld = new Promise<void>((resolve) => { releaseWorkshop = resolve; });
      let releaseSlow: () => void = () => {};
      const slowHeld = new Promise<void>((resolve) => { releaseSlow = resolve; });
      let slowAsked = 0;
      const searches: Request[] = [];
      page.on("request", (request) => { if (isSearch(request)) searches.push(request); });
      await answers(page, async (q, asked) => {
        if (q === "late" && asked.length > 1) {
          lateAll += 1;
          if (lateAll === 2) await lateHeld;
          return answer([mockRow("dataset", "late-dataset", "late-dataset"), mockRow("workshop", "late-workshop", "late-workshop")], 2, { dataset: 1, workshop: 1 });
        }
        if (q === "late" && asked[0] === "workshop") { await workshopHeld; return answer([mockRow("workshop", "late-workshop", "late-workshop")], 1, { workshop: 1 }); }
        if (q === "late" && asked[0] === "dataset") {
          lateDataset += 1;
          if (lateDataset === 2) await datasetHeld;
          return answer([mockRow("dataset", "late-dataset", "late-dataset")], 1, { dataset: 1 });
        }
        if (q === "late" && asked[0] === "pipeline_graph") return answer([], 0);
        if (q === "slow") {
          slowAsked += 1;
          if (slowAsked === 1) await slowHeld;
          return answer([mockRow("dataset", "slow-1", "slow-1"), mockRow("dataset", "slow-2", "slow-2"), mockRow("dataset", "slow-3", "slow-3")], 3, { dataset: 3 });
        }
        if (q === "fast") return answer(Array.from({ length: 5 }, (_, i) => mockRow("workshop", `fast-${i}`, `fast-${i}`)), 5, { workshop: 5 });
        return answer([], 0);
      });
      await page.goto("/workspace/search?q=late");
      await expect(facetLink(page, "Workshop module")).toBeVisible();
      await facetLink(page, "Workshop module").click();
      await expect(main(page).getByText("Searching..."), "rows left from before showed while a newer answer was awaited").toBeVisible();
      expect(await pageRows(page).count()).toBe(0);
      await facetLink(page, "Dataset").click();
      await expect(pageRows(page).locator("strong")).toHaveText(["late-dataset"]);
      releaseWorkshop();
      await page.waitForTimeout(300);
      expect(await pageRows(page).locator("strong").allTextContents(), "an older kind's answer replaced the rows for the kind chosen").toEqual(["late-dataset"]);
      await expect(facetLink(page, "Dataset")).toHaveAttribute("aria-current", "page");
      const before = searches.length;
      await facetLink(page, "All kinds").click();
      await expect(pageRows(page)).toHaveCount(2);
      await page.waitForTimeout(400);
      expect(searches.length, "All kinds asked again").toBe(before);
      // An earlier request's rows for this kind never show while its new answer is awaited.
      await facetLink(page, "Dataset").click();
      await expect(main(page).getByText("Searching..."), "an earlier request's rows for this kind showed while its new answer was awaited").toBeVisible();
      expect(await pageRows(page).count()).toBe(0);
      releaseDataset();
      await expect(pageRows(page).locator("strong")).toHaveText(["late-dataset"]);
      // Nor an earlier search's: from the bare page, Back asks again and shows nothing until it answers.
      await facetLink(page, "All kinds").click();
      await expect(pageRows(page)).toHaveCount(2);
      await box(page).fill("");
      await box(page).press("Enter");
      await expect(page).toHaveURL(/\/workspace\/search$/);
      await page.goBack();
      await expect(page).toHaveURL(/\/workspace\/search\?q=late$/);
      await expect(main(page).getByText("Searching..."), "an earlier search's rows showed while its new answer was awaited").toBeVisible();
      expect(await pageRows(page).count()).toBe(0);
      releaseLate();
      await expect(pageRows(page)).toHaveCount(2);

      await box(page).fill("slow");
      await box(page).press("Enter");
      await expect.poll(() => slowAsked).toBe(1);
      await box(page).fill("fast");
      await box(page).press("Enter");
      await expect.poll(() => facetCounts(page)).toEqual([["All kinds", "5"], ["Workshop module", "5"]]);
      releaseSlow();
      await page.waitForTimeout(300);
      expect(await facetCounts(page), "an older search's counts replaced the newer one's").toEqual([["All kinds", "5"], ["Workshop module", "5"]]);
      await pageRows(page).first().focus();
      await page.goBack();
      await expect(page).toHaveURL(/\/workspace\/search\?q=slow$/);
      await expect(pageRows(page).locator("strong")).toHaveText(["slow-1", "slow-2", "slow-3"]);
      await expect(box(page), "a history step took the row with focus, and left focus off the field").toBeFocused();

      // A kind chosen with no match, beside kinds with some: it stays listed and chosen, and points at All kinds.
      await page.goto("/workspace/search?q=late&kind=pipeline_graph");
      await expect(main(page).getByText("Choose All kinds to see its 2 results."), "a kind with no match did not point at All kinds").toBeVisible();
      expect(await facetCounts(page), "the kind chosen, with no match, dropped out of the kinds").toContainEqual(["Pipeline", "0"]);
      await expect(facetLink(page, "Pipeline")).toHaveAttribute("aria-current", "page");
    });

    test("the search page at 1280, 1024, 375 and on a landscape phone: kinds beside the list from 1101 and above it below, no sideways scroll, not even for one long word, axe-clean with results showing, and a kind pointed at legible", async ({ page }) => {
      test.setTimeout(90_000);
      const kindsUsed = ["dataset", "pipeline_graph", "workshop", "aip_logic", "object", "object_type"];
      const rows = Array.from({ length: 30 }, (_, i) => mockRow(kindsUsed[i % kindsUsed.length], `r${i}`, `R${i}_${"x".repeat(80)}`));
      const counts = Object.fromEntries(kindsUsed.map((kind) => [kind, rows.filter((row) => row.kind === kind).length]));
      await answers(page, (q) => (q === "long" ? answer(rows, 30, counts) : answer([], 0)));
      for (const [width, height] of [[1280, 800], [1024, 768], [375, 812], [812, 375]] as const) {
        await test.step(`${width}x${height}`, async () => {
          await page.setViewportSize({ width, height });
          await page.goto("/workspace/search?q=long");
          await expect(pageRows(page)).toHaveCount(30);
          const at = await main(page).evaluate((node) => {
            const facets = node.querySelector(".search-page-facets")!.getBoundingClientRect();
            const list = node.querySelector(".search-page-results")!.getBoundingClientRect();
            const button = node.querySelector(".search-page-form button")!.getBoundingClientRect();
            return {
              facetWidth: Math.round(facets.width), beside: facets.right <= list.left + 0.5, above: facets.bottom <= list.top + 0.5,
              sideways: Math.max(node.scrollWidth - node.clientWidth, document.documentElement.scrollWidth - window.innerWidth),
              button: button.left >= 0 && button.right <= window.innerWidth,
            };
          });
          if (width > 1100) {
            expect(Math.abs(at.facetWidth - 250), `${width}px: the kinds are ${at.facetWidth}px wide, not 250`).toBeLessThanOrEqual(1);
            expect(at.beside, `${width}px: the kinds do not sit beside the list`).toBe(true);
          } else {
            expect(at.above, `${width}px: the kinds do not sit above the list`).toBe(true);
          }
          expect(at.sideways, `${width}px: the search page scrolls sideways`).toBeLessThanOrEqual(2);
          expect(at.button, `${width}px: the Search button is off the screen`).toBe(true);
          expect(serious(await new AxeBuilder({ page }).include("main.workspace").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
            `${width}px: axe, with results showing`).toEqual([]);
          if (width === 1280) {
            // A kind pointed at keeps its count legible on the hover fill. axe leaves a translucent
            // fill to review, so the ratio is worked out here: the fills blended up from the page.
            await facetLink(page, "Dataset").hover();
            const ratio = await ratioOnFill(facetLink(page, "Dataset"), ".search-page-count");
            expect(ratio, `a kind pointed at: its count is ${ratio.toFixed(2)}:1 on the hover fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
          }
        });
      }
      await test.step("375x812, one long word that matches nothing, or a long kind", async () => {
        await page.setViewportSize({ width: 375, height: 812 });
        const long = "customer_orders_daily_snapshot_v2_final_copy";
        for (const [href, title] of [[`/workspace/search?q=${long}`, `No results for "${long}"`],
                                     [`/workspace/search?q=long&kind=${long}`, `Search has no kind named "${long}"`]]) {
          await page.goto(href);
          await expect(main(page).getByText(title)).toBeVisible();
          const sideways = await main(page).evaluate((node) => Math.max(node.scrollWidth - node.clientWidth, document.documentElement.scrollWidth - window.innerWidth));
          expect(sideways, `375px: '${title}' scrolls the page sideways`).toBeLessThanOrEqual(2);
        }
      });
    });
  });
});

// H4. Home, where /workspace arrives (decision Z): the session's name as the one level-1 heading,
// a search pill that opens Quicksearch, Get started, the files this browser opened or the
// projects, and the registry's first eight apps with every one on request.
test.describe("Home (H4)", () => {
  const main = (page: Page) => page.locator("main.workspace");
  const heading = (page: Page) => main(page).getByRole("heading", { level: 1 });
  const pill = (page: Page) => main(page).getByRole("button", { name: "Search apps and resources" });
  const card = (page: Page, name: string) =>
    main(page).locator("section.panel").filter({ has: page.getByRole("heading", { level: 2, name, exact: true }) });
  const recent = (page: Page) => card(page, "Recently opened");
  const toggle = (page: Page, name: string) => recent(page).getByRole("group", { name: "Recently opened" }).getByRole("button", { name, exact: true });
  const homeList = (page: Page) => recent(page).locator(".home-recent a").evaluateAll((links) =>
    links.map((link) => [link.querySelector("span")?.textContent || "", link.querySelector("small")?.textContent || ""]));
  const projectRows = (page: Page) => recent(page).locator(".home-projects li");
  const projectNames = (page: Page) => projectRows(page).locator("strong").allTextContents();
  const tiles = (page: Page) => card(page, "Apps").locator(".home-apps a");
  const appsNote = (page: Page) => card(page, "Apps").locator("[role=note]");
  const homeRow = (page: Page) => page.locator(".sidebar").getByRole("button", { name: "Home", exact: true });
  const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
  const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
  const isPath = (path: string) => (url: URL) => url.pathname === path;
  const ADA = { authenticated: true, principal_id: "ada", display_name: "Ada Lovelace", email: null, roles: ["viewer"], permissions: [], auth_mode: "oidc" };
  const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);

  test("/workspace and /workspace/home open Home: one level-1 heading with the session's name, the session asked once and the URL left as typed; a view the shell does not draw falls back to Home; no name while the session is pending, failed or signed out", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace");
    await expect(heading(page), "/workspace: the heading does not name the session").toHaveText("Welcome back, Local Administrator");

    let asked = 0;
    page.on("request", (request) => { if (new URL(request.url()).pathname === "/auth/session") asked += 1; });
    await page.route(isPath("/auth/session"), (route) => route.fulfill(json(ADA)));
    for (const path of ["/workspace", "/workspace/home", "/workspace/files"]) {
      asked = 0;
      await page.goto(path);
      await expect(heading(page), `${path}: the heading does not name the session`).toHaveText("Welcome back, Ada Lovelace");
      await expect(page, `${path}: the tab does not say "Home · Ontology AIP"`).toHaveTitle("Home · Ontology AIP");
      expect(await page.locator("h1").count(), `${path}: more than one level-1 heading`).toBe(1);
      expect(new URL(page.url()).pathname, `${path}: the URL was rewritten`).toBe(path);
      await page.waitForTimeout(500);
      expect(asked, `${path}: the session was asked ${asked} times`).toBe(1);
    }

    // No name before the session has answered, and none once it has, if it failed or is signed out.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(isPath("/auth/session"), async (route) => { await held; await route.fulfill(json(ADA)).catch(() => {}); });
    await page.goto("/workspace");
    await expect(heading(page)).toHaveText("Welcome back");
    await page.waitForTimeout(300);
    await expect(heading(page), "a name showed while the session was awaited").toHaveText("Welcome back");
    release();
    await expect(heading(page)).toHaveText("Welcome back, Ada Lovelace");
    const answers: Array<[string, ReturnType<typeof json>]> = [
      ["a failed session", json({ detail: "down" }, 500)],
      ["a 401", json({ detail: "Authentication required" }, 401)],
      ["a signed-out session", json({ ...ADA, authenticated: false, display_name: "Anonymous" })],
    ];
    for (const [what, answer] of answers) {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route(isPath("/auth/session"), (route) => route.fulfill(answer));
      const answered = page.waitForResponse((response) => new URL(response.url()).pathname === "/auth/session");
      await page.goto("/workspace");
      await answered;
      await page.waitForTimeout(300);
      await expect(heading(page), `${what}: the heading is not Welcome back`).toHaveText("Welcome back");
    }
  });

  test("Home's code loads only on Home; the search pill opens Quicksearch, whose code loads only then, and Escape gives focus back to the pill, cold and cached", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const chunks = { home: 0, quick: 0 };
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (/\/assets\/Home-[\w-]+\.js$/.test(path)) chunks.home += 1;
      if (/\/assets\/Quicksearch-[\w-]+\.js$/.test(path)) chunks.quick += 1;
    });
    await page.goto("/workspace/decision");
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(chunks.home, "Home's code rode another route").toBe(0);
    await page.goto("/workspace");
    await expect(heading(page)).toContainText("Welcome back");
    expect(chunks.home, "/workspace fetched no Home chunk: its code rode the entry").toBe(1);
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(chunks.quick, "Home fetched Quicksearch's code before the pill was pressed").toBe(0);
    expect(await page.getByRole("dialog").count()).toBe(0);
    const qs = page.getByRole("dialog", { name: "Quicksearch" });
    await pill(page).click();
    await expect(qs, "the pill opened no Quicksearch").toBeVisible();
    await expect(qs.getByRole("textbox", { name: "Search", exact: true })).toBeFocused();
    expect(chunks.quick).toBe(1);
    expect(await page.getByRole("dialog").count(), "the pill opened another dialog with Quicksearch").toBe(1);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(pill(page), "closing Quicksearch did not give focus back to the pill").toBeFocused();
    // Cached, in the same document: Enter on the pill, and Escape gives focus back again.
    await page.keyboard.press("Enter");
    await expect(qs).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(pill(page), "closing Quicksearch, its code cached, did not give focus back to the pill").toBeFocused();
  });

  test("Get started opens the walkthrough in this page: it says what is behind it, the URL stays, and focus moves into the panel, which walks the server's steps", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace");
    const start = card(page, "Get started");
    await expect(start).toContainText("Walk the asset reliability sample, from sample data to a governed action, one step at a time.");
    await expect(start.getByRole("link"), "Get started opened Command Center, not the walkthrough").toHaveCount(0);
    const button = start.getByRole("button", { name: "Open the walkthrough" });
    // Reached by Tab from the pill, its ring sits outside it, not over its text.
    await pill(page).focus();
    await page.keyboard.press("Tab");
    await expect(button).toBeFocused();
    expect(await button.evaluate((node) => getComputedStyle(node).outlineOffset), "Get started's focus ring is drawn over its text").toBe("2px");
    await keep(page);
    await button.click();
    const panel = page.getByRole("complementary", { name: "Walkthrough" });
    await expect(panel, "Get started did not open the walkthrough").toBeVisible();
    await expect(panel).toBeFocused();
    await expect(page).toHaveURL(/\/workspace$/);
    expect(await kept(page), "Get started reloaded the page").toBe(true);
    await expect(panel.getByRole("list", { name: "Steps" }).locator("li"), "the walkthrough does not walk the server's eight steps").toHaveCount(8);
  });

  test("Recently opened is an EmptyState in a clean browser and Home is never a recent; then Files lists the resources opened, newest first, not the apps, and what another tab opens after arrival, each opening its place in this page", async ({ page, context }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace");
    await page.goto("/workspace/home");
    await expect(toggle(page, "Files")).toHaveAttribute("aria-pressed", "true");
    await expect(recent(page).locator(".empty-state-card"), "a clean browser's Files is not an EmptyState").toContainText("No files opened yet");
    expect(await page.evaluate(() => window.localStorage.getItem("ontology.recents")), "Home was recorded as a recent").toBeNull();

    const s = stamp();
    const dataset = await makeDataset(page, s);
    const pipeline = await makePipeline(page, s);
    await page.goto(`/workspace/data-media?dataset=${dataset.id}`);
    await expect.poll(() => listed(page)).toEqual([[dataset.name, "Dataset"]]);
    await page.goto(`/workspace/pipeline?graph=${pipeline.id}`);
    await expect.poll(() => listed(page)).toEqual([[pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);
    await page.goto("/workspace");
    await expect.poll(() => homeList(page), { message: "Home does not list the pipeline then the dataset" })
      .toEqual([[pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);
    await expect(recent(page).locator("[role=note]")).toHaveText("In this browser");

    // An app opened is the sidebar's recent, not a file.
    await keep(page);
    await tiles(page).filter({ hasText: "Decision Intelligence" }).click();
    await expect(page).toHaveURL(/\/workspace\/decision$/);
    expect(await kept(page), "a tile reloaded the page").toBe(true);
    await page.goBack();
    await expect.poll(() => listed(page)).toEqual([["Decision Intelligence", "App"], [pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);
    expect(await homeList(page), "Home lists an app opened as a file").toEqual([[pipeline.name, "Pipeline"], [dataset.name, "Dataset"]]);

    // What another tab opens while Home is open arrives here, first.
    const other = await context.newPage();
    const later = await makeDataset(other, `${s}b`);
    await other.goto(`/workspace/data-media?dataset=${later.id}`);
    await expect.poll(() => listed(other)).toContainEqual([later.name, "Dataset"]);
    await other.close();
    await expect.poll(() => homeList(page).then((rows) => rows[0]), { message: "a file opened after arrival is not listed first on Home" })
      .toEqual([later.name, "Dataset"]);

    // A file opens its place in this page.
    await recent(page).locator(".home-recent a").filter({ hasText: pipeline.name }).click();
    await expect(page, "Home's file did not open its place").toHaveURL(new RegExp(`/workspace/pipeline\\?graph=${pipeline.id}$`));
    expect(await kept(page), "Home's file reloaded the page").toBe(true);
    await page.goBack();
    const first = recent(page).locator(".home-recent a").first();
    await first.hover();
    for (const part of ["span", "small"]) {
      const ratio = await ratioOnFill(first, part);
      expect(ratio, `a file pointed at: its ${part === "span" ? "name" : "kind"} is ${ratio.toFixed(2)}:1 on the hover fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
    }
  });

  test("Projects is asked only when chosen, and leaving it cancels the request; it lists newest created first, a tie by name then id, says Showing 10 of 14 with Show all, opens nothing, and an empty, refused or unreachable answer says so", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    // Days after 1 Sep 2026, unrelated to the names; Charlie and Golf tie, and so do the two Mikes,
    // whose ids run against their order here. Sent in neither name nor creation order.
    const day = (n: number) => Date.UTC(2026, 8, 1, 12) / 1000 + n * 86_400;
    const row = (id: string, name: string, n: number) => ({ id, display_name: name, created_at: day(n), updated_at: day(n), status: "ACTIVE" });
    const stub = [row("a_golf", "Golf", 11), row("p_kilo", "Kilo", 3), row("p_alpha", "Alpha", 7), row("p_juliett", "Juliett", 10),
                  row("p_delta", "Delta", 0), row("z_charlie", "Charlie", 11), row("m2", "Mike", 8), row("p_india", "India", 5),
                  row("p_bravo", "Bravo", 2), row("m1", "Mike", 8), row("p_lima", "Lima", 6), row("p_echo", "Echo", 9),
                  row("p_hotel", "Hotel", 1), row("p_foxtrot", "Foxtrot", 4)];
    let asked = 0;
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    const failed: string[] = [];
    page.on("request", (request) => { if (new URL(request.url()).pathname === "/tenancy/projects") asked += 1; });
    page.on("requestfailed", (request) => { if (new URL(request.url()).pathname === "/tenancy/projects") failed.push(request.failure()?.errorText || ""); });
    await page.route(isPath("/tenancy/projects"), async (route) => {
      if (asked === 1) await held;
      await route.fulfill(json(stub)).catch(() => {});
    });
    await page.goto("/workspace");
    await expect(heading(page)).toContainText("Welcome back");
    await page.waitForTimeout(500);
    expect(asked, "Home asked for projects before Projects was chosen").toBe(0);
    expect(await projectRows(page).count()).toBe(0);

    // Pending: loading, and the toggle keeps focus; leaving it cancels the request.
    await toggle(page, "Projects").click();
    await expect(recent(page).getByText("Loading projects..."), "a pending projects request shows no loading state").toBeVisible();
    await expect(toggle(page, "Projects"), "choosing Projects took focus from it").toBeFocused();
    expect(asked).toBe(1);
    await toggle(page, "Files").click();
    await expect.poll(() => failed.length, { message: "leaving Projects did not cancel its request" }).toBe(1);
    release();

    await toggle(page, "Projects").click();
    await expect(toggle(page, "Projects")).toHaveAttribute("aria-pressed", "true");
    await expect(toggle(page, "Files")).toHaveAttribute("aria-pressed", "false");
    await expect(recent(page).locator("[role=note]"), "a cut list of projects does not say Showing 10 of 14").toHaveText("Showing 10 of 14, newest created first");
    expect(asked).toBe(2);
    const names = await projectNames(page);
    const dayOf = new Map(stub.map((project) => [project.display_name, project.created_at]));
    const days = names.map((name) => dayOf.get(name)!);
    expect(days.every((value, i) => i === 0 || days[i - 1] >= value), `the projects are not newest created first: ${names.join(", ")}`).toBe(true);
    expect(names.indexOf("Charlie") < names.indexOf("Golf"), `two projects created in the same second are not in name order: ${names.join(", ")}`).toBe(true);
    expect(await projectRows(page).filter({ hasText: "Mike" }).locator("small").allTextContents(),
      "two projects with one name and one second are not in id order").toEqual(["m1", "m2"]);
    expect(names).toEqual(["Charlie", "Golf", "Juliett", "Echo", "Mike", "Mike", "Alpha", "Lima", "India", "Foxtrot"]);
    const created = await page.evaluate((seconds) => new Date(seconds * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }), day(11));
    await expect(projectRows(page).first(), "the newest project does not say when it was created").toContainText(`Created ${created}`);
    expect(await recent(page).locator(".home-projects :is(a, button)").count(), "a project row opens something").toBe(0);

    await expect(recent(page).getByRole("button", { name: "Show all 14" }), "the rest of the projects cannot be reached").toBeVisible();
    await recent(page).getByRole("button", { name: "Show all 14" }).click();
    await expect(projectRows(page), "the rest of the projects cannot be reached").toHaveCount(14);
    await expect(recent(page).locator("[role=note]")).toHaveText("14 projects, newest created first");
    await expect(recent(page).getByRole("button", { name: "Show fewer" }), "Show all's button lost focus").toBeFocused();
    await recent(page).getByRole("button", { name: "Show fewer" }).click();
    await expect(projectRows(page)).toHaveCount(10);
    await toggle(page, "Files").click();
    await expect(recent(page).locator(".home-projects")).toHaveCount(0);
    await toggle(page, "Projects").click();
    await expect.poll(() => asked, { message: "choosing Projects again did not ask again" }).toBe(3);

    // One project, none, a refusal and no backend: each says so, inside the card.
    const cases: Array<[string, (route: import("@playwright/test").Route) => Promise<void>, string]> = [
      ["one project", (route) => route.fulfill(json([row("p_one", "One", 1)])), "1 project, newest created first"],
      ["no projects", (route) => route.fulfill(json([])), "No projects"],
      ["a refusal", (route) => route.fulfill(json({ detail: "down" }, 500)), "Projects could not be listed: 500 Internal Server Error"],
      ["no backend", (route) => route.abort("connectionrefused"), "Projects could not be listed: the backend could not be reached."],
    ];
    for (const [what, answer, said] of cases) {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route(isPath("/tenancy/projects"), answer);
      await toggle(page, "Files").click();
      await toggle(page, "Projects").click();
      const where = what === "a refusal" || what === "no backend" ? recent(page).getByRole("alert") : recent(page);
      await expect(where, `${what}: Projects does not say ${said}`).toContainText(said);
    }

    // The server's own answer: the default project, with its creation date.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    const booted = await page.request.post("/tenancy/bootstrap", { data: {} });
    expect(booted.ok(), await booted.text()).toBeTruthy();
    const project = (await booted.json()).project as { id: string; display_name: string; created_at: number };
    await toggle(page, "Files").click();
    await toggle(page, "Projects").click();
    const showAll = recent(page).getByRole("button", { name: /^Show all/ });
    if (await showAll.isVisible().catch(() => false)) await showAll.click();
    const on = await page.evaluate((seconds) => new Date(seconds * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }), project.created_at);
    const served = projectRows(page).filter({ has: page.locator("small", { hasText: new RegExp(`^${project.id}$`) }) });
    await expect(served.locator("strong"), "the server's project is not listed").toHaveText(project.display_name);
    await expect(served.locator("time"), "the server's project is not listed with its creation date").toHaveText(`Created ${on}`);
  });

  test("Apps says 8 of N, with N the registry's length; View all shows every app in place and keeps focus; each tile links to its app, opens it in this page, and a modified click opens a new tab", async ({ page, context }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const n = registry.apps.length;
    await page.goto("/workspace");
    await expect(appsNote(page), `the apps note does not say 8 of ${n}`).toHaveText(`8 of ${n}`);
    await expect(tiles(page), `Home shows ${await tiles(page).count()} apps, not 8`).toHaveCount(8);
    expect(await tiles(page).evaluateAll((links) => links.map((link) => [link.textContent?.trim() || "", link.getAttribute("href") || ""])),
      "the tiles are not the registry's first eight, linked to their apps").toEqual(registry.apps.slice(0, 8).map((app) => [app.label, `/workspace/${app.id}`]));
    await expect(card(page, "Apps").getByRole("button", { name: "View all" }), "the rest of the apps cannot be reached").toBeVisible();
    await card(page, "Apps").getByRole("button", { name: "View all" }).click();
    await expect(tiles(page), "the rest of the apps cannot be reached").toHaveCount(n);
    await expect(appsNote(page)).toHaveText(`All ${n}`);
    expect(await tiles(page).allTextContents()).toEqual(registry.apps.map((app) => app.label));
    const fewer = card(page, "Apps").getByRole("button", { name: "Show fewer" });
    await expect(fewer, "View all's button lost focus").toBeFocused();
    await fewer.click();
    await expect(tiles(page)).toHaveCount(8);

    const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await tiles(page).nth(1).click({ modifiers: ["Control"] });
    const popup = await tab;
    expect(popup, "a modified click on a tile opened no new tab").not.toBeNull();
    await popup?.close();
    expect(new URL(page.url()).pathname, "a modified click on a tile moved this tab").toBe("/workspace");
    await keep(page);
    await tiles(page).nth(2).click();
    await expect(page).toHaveURL(new RegExp(`/workspace/${registry.apps[2].id}$`));
    expect(await kept(page), "a tile reloaded the page").toBe(true);
  });

  test("the Home row is current on Home, opens Home from an app, adds no entry at /workspace, and is in the narrow menu", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await expect(homeRow(page)).toBeVisible();
    expect(await homeRow(page).getAttribute("aria-current"), "the Home row is current on Decision").toBeNull();
    await homeRow(page).click();
    await expect(page).toHaveURL(/\/workspace\/home$/);
    await expect(heading(page)).toContainText("Welcome back");
    await expect(homeRow(page), "the Home row is not current on Home").toHaveAttribute("aria-current", "page");
    expect(await page.locator(".sidebar [aria-current]").count(), "another sidebar row is current on Home").toBe(1);

    // A fresh load, so no history step comes before the count.
    await page.goto("/workspace");
    await expect(heading(page)).toContainText("Welcome back");
    await keep(page);
    const entries = await page.evaluate(() => history.length);
    await homeRow(page).click();
    await page.waitForTimeout(300);
    expect(new URL(page.url()).pathname, "the Home row at /workspace pushed /workspace/home").toBe("/workspace");
    expect(await page.evaluate(() => history.length), "the Home row at /workspace added a history entry").toBe(entries);
    expect(await kept(page)).toBe(true);
    // A view the shell does not draw (the legacy UI's files) draws Home: its row there adds nothing either.
    await page.goto("/workspace/files");
    await expect(homeRow(page)).toHaveAttribute("aria-current", "page");
    const before = await page.evaluate(() => history.length);
    await homeRow(page).click();
    await page.waitForTimeout(300);
    expect(new URL(page.url()).pathname, "the Home row at /workspace/files pushed /workspace/home").toBe("/workspace/files");
    expect(await page.evaluate(() => history.length), "the Home row at /workspace/files added a history entry").toBe(before);

    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/workspace");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await expect(page.locator("#primary-navigation").getByRole("button", { name: "Home", exact: true }),
      "375px: the menu has no Home row, or it is not current on Home").toHaveAttribute("aria-current", "page");
  });

  test("Home at 1280, 1024, 375 and on a landscape phone: four apps to a row above 640 and two below, no sideways scroll with a long name, long files, long projects and favorites, axe-clean with each list showing, and no card with nothing behind it", async ({ page }) => {
    test.setTimeout(120_000);
    const name = `Ada_${"x".repeat(56)}`;
    await page.route(isPath("/auth/session"), (route) => route.fulfill(json({ ...ADA, display_name: name })));
    const projects = Array.from({ length: 12 }, (_, i) => ({ id: `p${i}`, display_name: `P${i}_${"y".repeat(80)}`, created_at: 1_790_000_000 + i, updated_at: 1_790_000_000 + i, status: "ACTIVE" }));
    await page.route(isPath("/tenancy/projects"), (route) => route.fulfill(json(projects)));
    const files = Array.from({ length: 20 }, (_, i) => ({ kind: "dataset", id: `d${i}`, label: `L${i}_${"x".repeat(80)}`, href: `/workspace/data-media?dataset=d${i}` }));
    await page.addInitScript((entries) => window.localStorage.setItem("ontology.recents", JSON.stringify(entries)), files);
    // Every app starred (GOAL_HOME H13): Home's Favorites lists each, after Apps.
    const starred = registry.apps.map((app) => app.id);
    await page.route(isPath("/ui-state/favorites"), (route) => route.fulfill(json({ count: starred.length,
      favorites: starred.map((id) => ({ kind: "app", id, app_url: `/workspace/${id}` })) })));
    const sideways = () => main(page).evaluate((node) => Math.max(node.scrollWidth - node.clientWidth, document.documentElement.scrollWidth - window.innerWidth));
    for (const [width, height] of [[1280, 800], [1024, 768], [375, 812], [812, 375]] as const) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace");
        await expect(heading(page)).toHaveText(`Welcome back, ${name}`);
        await expect(recent(page).locator(".home-recent a")).toHaveCount(20);
        await expect(main(page).getByRole("list", { name: "Favorites" }).getByRole("link"), `${width}px: Home's Favorites is not every starred app`).toHaveCount(starred.length);
        const perRow = await tiles(page).evaluateAll((links) => links.filter((link) => Math.abs(link.getBoundingClientRect().top - links[0].getBoundingClientRect().top) < 1).length);
        expect(perRow, `${width}px: the apps are ${perRow} to a row, not ${width > 640 ? 4 : 2}`).toBe(width > 640 ? 4 : 2);
        expect(await sideways(), `${width}px: Home scrolls sideways`).toBeLessThanOrEqual(2);
        expect(serious(await new AxeBuilder({ page }).include("main.workspace").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
          `${width}px: axe, with files showing`).toEqual([]);
        await toggle(page, "Projects").click();
        await expect(projectRows(page)).toHaveCount(10);
        expect(await sideways(), `${width}px: Home scrolls sideways with projects showing`).toBeLessThanOrEqual(2);
        expect(serious(await new AxeBuilder({ page }).include("main.workspace").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
          `${width}px: axe, with projects showing`).toEqual([]);
        if (width === 1280) {
          expect(await main(page).innerText(), "Home offers something with nothing behind it")
            .not.toMatch(/training|speedrun|community|newsletter|install examples|what's new|get in touch/i);
          // Forced colours drop the pill's shadow ring, its only edge: a border they draw stays.
          await page.emulateMedia({ forcedColors: "active" });
          const edge = await pill(page).evaluate((node) => ({ width: getComputedStyle(node).borderTopWidth, color: getComputedStyle(node).borderTopColor }));
          await page.emulateMedia({ forcedColors: "none" });
          expect(edge.width !== "0px" && edge.color !== "rgba(0, 0, 0, 0)", `with forced colours the pill has no edge: ${JSON.stringify(edge)}`).toBe(true);
        }
      });
    }
  });
});

// H6. The Applications launcher: search, categories with counts, rows, and a details pane with Open
// and, only where the registry says so, Create new. Every expectation is read from apps.json here.
test.describe("the launcher (H6)", () => {
  type App = (typeof registry.apps)[number];
  const launcher = (page: Page) => page.getByRole("dialog", { name: "Applications" });
  const appsRow = (page: Page) => page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true });
  const field = (page: Page) => launcher(page).getByRole("textbox", { name: "Search applications" });
  const categories = (page: Page) => launcher(page).getByRole("group", { name: "Categories" }).getByRole("button");
  const column = (page: Page) => categories(page).evaluateAll((buttons) =>
    buttons.map((button) => [button.querySelector("span")?.textContent?.trim() || "", button.querySelector(".launcher-count")?.textContent?.trim() || ""]));
  const category = (page: Page, label: string) => categories(page).filter({ has: page.getByText(label, { exact: true }) });
  const options = (page: Page) => launcher(page).getByRole("option");
  const option = (page: Page, label: string) => launcher(page).getByRole("option", { name: label, exact: true });
  const names = (page: Page) => options(page).locator("strong").allTextContents();
  const details = (page: Page) => launcher(page).locator(".launcher-details");
  const note = (page: Page) => launcher(page).locator(".launcher-note");
  const openLink = (page: Page, label: string) => launcher(page).getByRole("link", { name: `Open ${label}`, exact: true });
  const catLabel = new Map(registry.categories.map((entry) => [entry.id, entry.label]));
  const byCat = (apps: App[]) => registry.categories.flatMap((entry) => apps.filter((app) => app.category === entry.id));
  // The palette's rule, written out here: label, description and category label hold the text.
  const matching = (text: string) => {
    const query = text.trim().toLowerCase();
    return registry.apps.filter((app) => `${app.label} ${app.description} ${catLabel.get(app.category)}`.toLowerCase().includes(query));
  };
  const expectedColumn = (apps: App[], chosen = "") => [["All apps", String(apps.length)],
    ...registry.categories.filter((entry) => entry.id === chosen || apps.some((app) => app.category === entry.id))
      .map((entry) => [entry.label, String(apps.filter((app) => app.category === entry.id).length)])];
  const kebab = (name: string) => name.replace(/([a-z0-9])([A-Z])/g, "$1-$2").replace(/([A-Z])([A-Z][a-z])/g, "$1-$2").toLowerCase();
  const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
  const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
  const described = (page: Page) => field(page).evaluate((node) =>
    (node.getAttribute("aria-describedby") || "").split(" ").map((id) => document.getElementById(id)?.textContent || "").join(" "));

  test("Applications opens the launcher: All apps N is the registry's length and each category counts its rows, in the registry's order; All apps lists every app once under its category, and a category lists its own and keeps focus", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await appsRow(page).click();
    await expect(field(page)).toBeFocused();
    expect(await column(page), `the column is not All apps ${registry.apps.length} and the registry's categories, each with its count, in order`)
      .toEqual(expectedColumn(registry.apps));
    await expect(category(page, "All apps")).toHaveAttribute("aria-current", "true");
    await expect(launcher(page).getByRole("listbox", { name: "All apps" })).toBeVisible();
    const groups = await launcher(page).getByRole("listbox").locator("[role=group]").evaluateAll((nodes) =>
      nodes.map((group) => document.getElementById(group.getAttribute("aria-labelledby") || "")?.textContent || ""));
    expect(groups, "All apps does not group its rows under the registry's categories, in order").toEqual(registry.categories.map((entry) => entry.label));
    expect(await names(page), "All apps does not list every app once, under its category, in order").toEqual(byCat(registry.apps).map((app) => app.label));
    const shown = await options(page).evaluateAll((rows) => rows.map((row) => ({
      name: row.querySelector("strong")?.textContent || "", icon: row.querySelector("svg")?.getAttribute("class") || "", about: row.querySelector("small")?.textContent || "",
    })));
    for (const app of registry.apps) {
      const row = shown.find((entry) => entry.name === app.label);
      expect.soft((row?.icon || "").split(" "), `${app.id}: the row does not draw its ${app.icon} icon`).toContain(`lucide-${kebab(app.icon)}`);
      expect.soft(row?.about, `${app.id}: the row does not say its description`).toBe(app.description);
    }
    // Counted on the page: the categories add up to All apps, which is the rows shown.
    const counts = (await column(page)).map(([, count]) => Number(count));
    expect(counts.slice(1).reduce((sum, count) => sum + count, 0), "the categories do not add up to All apps").toBe(counts[0]);
    expect(await options(page).count(), "All apps does not count its rows").toBe(counts[0]);
    for (const entry of registry.categories) {
      await category(page, entry.label).click();
      await expect(category(page, entry.label)).toHaveAttribute("aria-current", "true");
      await expect(category(page, entry.label), `choosing ${entry.label} took focus from it`).toBeFocused();
      await expect(launcher(page).getByRole("listbox", { name: entry.label })).toBeVisible();
      expect(await launcher(page).getByRole("listbox").locator("[role=group]").count()).toBe(0);
      expect(await names(page), `${entry.label}: the rows are not its apps, in the registry's order`)
        .toEqual(registry.apps.filter((app) => app.category === entry.id).map((app) => app.label));
      expect(await column(page), `choosing ${entry.label} changed All apps' count`).toEqual(expectedColumn(registry.apps, entry.id));
    }
  });

  test("the field finds what the palette finds; the counts follow the matches, a category with none is left out unless chosen, and a chosen one with none says so; nothing matching draws no list and no Open", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await appsRow(page).click();
    const evidence = matching("evidence");
    expect(evidence.length, "fewer than two apps match evidence, so the step proves little").toBeGreaterThan(1);
    await field(page).fill("evidence");
    expect(await names(page), "“evidence”: the launcher does not list the palette's matches, by category").toEqual(byCat(evidence).map((app) => app.label));
    expect(await column(page), "“evidence”: the categories do not count the matches").toEqual(expectedColumn(evidence));
    await expect(note(page)).toHaveText(`${evidence.length} apps match “evidence”`);

    const piped = matching("pipeline");
    const empty = registry.categories.find((entry) => !piped.some((app) => app.category === entry.id));
    expect(empty, "every category holds a match for pipeline, so the step proves nothing").toBeTruthy();
    const own = registry.apps.filter((app) => app.category === empty!.id);
    await field(page).fill("");
    await category(page, empty!.label).click();
    await expect(note(page)).toHaveText(`${own.length} ${own.length === 1 ? "app" : "apps"} in ${empty!.label}`);
    await field(page).fill("pipeline");
    await expect(category(page, empty!.label), `${empty!.label}, chosen, left the column when nothing in it matched`).toHaveAttribute("aria-current", "true");
    expect(await column(page)).toContainEqual([empty!.label, "0"]);
    expect(await launcher(page).getByRole("listbox").count(), "nothing matches, yet an empty list is drawn").toBe(0);
    expect(await launcher(page).getByRole("link", { name: /^Open / }).count(), "nothing matches, yet the details offer Open").toBe(0);
    await expect(note(page)).toHaveText(`No app in ${empty!.label} matches “pipeline”`);
    await category(page, "All apps").click();
    expect(await names(page)).toEqual(byCat(piped).map((app) => app.label));
    await expect(options(page).first()).toHaveAttribute("aria-selected", "true");
    await expect(details(page).locator("h2")).toHaveText(byCat(piped)[0].label);
    await field(page).fill("  VERTEX ");
    expect(await names(page), "the text was not trimmed and matched without case").toEqual(byCat(matching("vertex")).map((app) => app.label));
    await field(page).fill("zzqx");
    expect(await column(page)).toEqual([["All apps", "0"]]);
    expect(await launcher(page).getByRole("listbox").count()).toBe(0);
    await expect(note(page)).toHaveText("No app matches “zzqx”");
  });

  test("a row selects and shows its app in the details; a choice holds while shown and gives way for good when hidden; the arrows move between the field and the rows; Enter on a row or in the field opens the selected app in this page; Open does, and a modified click opens a new tab", async ({ page, context }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const ordered = byCat(registry.apps);
    const vertex = registry.apps.find((app) => app.id === "vertex")!;
    const fusion = registry.apps.find((app) => app.id === "fusion")!;
    await page.goto("/workspace/decision");
    await keep(page);
    await appsRow(page).click();
    await expect(options(page).first()).toHaveAttribute("aria-selected", "true");
    await expect(details(page).locator("h2")).toHaveText(ordered[0].label);
    expect(await described(page), "the field does not name the app Enter opens").toContain(ordered[0].label);
    for (const app of ordered) {
      await option(page, app.label).click();
      await expect(option(page, app.label), `a click on ${app.label} did not select it`).toHaveAttribute("aria-selected", "true");
      expect(await launcher(page).locator('[role=option][aria-selected="true"]').count(), "more than one row is selected").toBe(1);
      await expect(details(page).locator("h2")).toHaveText(app.label);
      await expect(details(page)).toContainText(catLabel.get(app.category)!);
      await expect(details(page)).toContainText(app.description);
      await expect(openLink(page, app.label), `Open is not a link to /workspace/${app.id}`).toHaveAttribute("href", `/workspace/${app.id}`);
      expect(new URL(page.url()).pathname, `a click on ${app.label} opened it instead of selecting it`).toBe("/workspace/decision");
    }

    const onto = registry.apps.filter((app) => app.category === "ontology");
    await category(page, catLabel.get("ontology")!).click();
    await option(page, onto[2].label).click();
    await field(page).focus();
    await page.keyboard.press("ArrowDown");
    await expect(option(page, onto[2].label), "ArrowDown from the field did not reach the selected row").toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(option(page, onto[3].label)).toBeFocused();
    await expect(option(page, onto[3].label), "the details do not show the row the arrows chose").toHaveAttribute("aria-selected", "true");
    await expect(details(page).locator("h2"), "the details do not show the row the arrows chose").toHaveText(onto[3].label);
    for (let press = 0; press < 3; press += 1) await page.keyboard.press("ArrowUp");
    await expect(option(page, onto[0].label)).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(field(page), "ArrowUp on the first row did not give focus back to the field").toBeFocused();
    await openLink(page, onto[0].label).focus();
    await page.keyboard.press("Shift+Tab");
    await expect(option(page, onto[0].label), "Shift+Tab from Open did not land on the selected row").toBeFocused();

    // A choice the rows hide gives way to their first row for good; one shown in both holds.
    const data = registry.apps.filter((app) => app.category === "data");
    await option(page, onto[2].label).click();
    await category(page, catLabel.get("data")!).click();
    await expect(details(page).locator("h2")).toHaveText(data[0].label);
    await category(page, "All apps").click();
    await expect(details(page).locator("h2"), "a choice the rows hid came back").toHaveText(data[0].label);
    await category(page, catLabel.get("data")!).click();
    await option(page, data[1].label).click();
    await category(page, "All apps").click();
    await expect(details(page).locator("h2"), "choosing All apps dropped the app chosen in Data").toHaveText(data[1].label);
    const piped = byCat(matching("pipeline"));
    await option(page, vertex.label).click();
    await field(page).fill("pipeline");
    await expect(details(page).locator("h2")).toHaveText(piped[0].label);
    await field(page).fill("");
    await expect(details(page).locator("h2"), "a choice the text hid came back").toHaveText(piped[0].label);
    await expect(option(page, vertex.label)).toHaveAttribute("aria-selected", "false");
    // The row Enter opens stays in sight when new text moves the choice: the list keeps no old scroll.
    await option(page, ordered[ordered.length - 2].label).click();
    await option(page, ordered[ordered.length - 2].label).scrollIntoViewIfNeeded();
    await field(page).fill("n");
    const inSight = await launcher(page).evaluate((node) => {
      const list = node.querySelector(".launcher-rows")!.getBoundingClientRect();
      const chosen = node.querySelector('[role="option"][aria-selected="true"]')!.getBoundingClientRect();
      return chosen.top >= list.top - 1 && chosen.bottom <= list.bottom + 1;
    });
    expect(inSight, "new text moved the choice to a row out of sight: the list kept its old scroll").toBe(true);
    await field(page).fill("");
    // The Enter that commits an IME composition opens nothing.
    await field(page).evaluate((input) =>
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true, cancelable: true })));
    await page.waitForTimeout(300);
    await expect(launcher(page), "the Enter that commits an IME composition opened an app").toBeVisible();

    await page.keyboard.press("Escape");
    await expect(launcher(page)).toHaveCount(0);
    await appsRow(page).click();
    await option(page, vertex.label).click();
    await field(page).focus();
    expect(await described(page), "the field does not name the app Enter opens").toContain(vertex.label);
    await page.keyboard.press("Control+Enter");
    await page.waitForTimeout(300);
    expect(new URL(page.url()).pathname, "a modified Enter in the field opened the app here").toBe("/workspace/decision");
    await expect(launcher(page)).toBeVisible();
    await page.keyboard.press("Enter");
    await expect(page, `Enter in the field opened another app, not the selected ${vertex.label}`).toHaveURL(/\/workspace\/vertex$/);
    await expect(launcher(page)).toHaveCount(0);
    expect(await kept(page), "Enter reloaded the page").toBe(true);

    await appsRow(page).click();
    await option(page, fusion.label).click();
    const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await openLink(page, fusion.label).click({ modifiers: ["Control"] });
    const popup = await tab;
    expect(popup, "a modified click on Open opened no new tab").not.toBeNull();
    if (popup) {
      await popup.waitForLoadState().catch(() => {});
      expect(new URL(popup.url()).pathname).toBe("/workspace/fusion");
      await popup.close();
    }
    expect(new URL(page.url()).pathname, "a modified click on Open moved this tab").toBe("/workspace/vertex");
    await expect(launcher(page), "a modified click on Open closed the launcher").toBeVisible();
    await openLink(page, fusion.label).click();
    await expect(page).toHaveURL(/\/workspace\/fusion$/);
    await expect(launcher(page), "the launcher stayed open over Fusion").toHaveCount(0);
    expect(await kept(page), "Open reloaded the page").toBe(true);

    await appsRow(page).click();
    await expect(field(page)).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(options(page).first()).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page, "Enter on a row did not open its app").toHaveURL(new RegExp(`/workspace/${ordered[0].id}$`));
    await expect(launcher(page)).toHaveCount(0);
  });

  test("Create new appears exactly on the apps whose registry entry carries create, linked to it", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await appsRow(page).click();
    for (const app of registry.apps) {
      await option(page, app.label).click();
      await expect(details(page).locator("h2")).toHaveText(app.label);
      expect(await launcher(page).getByText(/Create new/).count(), app.create
        ? `${app.id} carries create, and its details offer no Create new`
        : `${app.id}: the details offer Create new though the registry carries no create`).toBe(app.create ? 1 : 0);
      if (app.create) {
        await expect(launcher(page).getByRole("link", { name: "Create new" }), `${app.id}'s Create new does not link to its create`).toHaveAttribute("href", app.create);
      }
    }
    await field(page).fill("zzqx");
    expect(await launcher(page).getByText(/Create new/).count()).toBe(0);
  });

  test("the launcher's code loads on first open, not before; while it loads the dialog is named, says so, and Escape closes it; a failed chunk says so inside it; Ctrl+K and Ctrl+J open nothing over it; reopened in the same document its field has focus, and Escape gives focus back to the row", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const chunk = /\/assets\/Launcher-[\w-]+\.js$/;
    let chunks = 0;
    page.on("request", (request) => { if (chunk.test(new URL(request.url()).pathname)) chunks += 1; });
    await page.goto("/workspace/decision");
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(await page.getByRole("dialog").count()).toBe(0);
    expect(chunks, "the launcher's code rode the route").toBe(0);
    await appsRow(page).click();
    await expect(field(page), "cold, the launcher's field did not take focus").toBeFocused();
    expect(chunks, "opening Applications fetched no Launcher chunk: its code rode the entry").toBe(1);
    await page.keyboard.press("Control+k");
    await page.waitForTimeout(200);
    await page.keyboard.press("Control+j");
    await page.waitForTimeout(200);
    expect(await page.getByRole("dialog").count(), "Ctrl+K or Ctrl+J closed the launcher, or opened over it").toBe(1);
    await expect(launcher(page)).toBeVisible();
    await expect(field(page)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(appsRow(page), "Escape did not give focus back to Applications").toBeFocused();
    // Cached, in the same document.
    await page.keyboard.press("Enter");
    await expect(field(page), "with its code cached, the launcher's field did not take focus").toBeFocused();
    expect(chunks, "the launcher's code was fetched again").toBe(1);
    await page.keyboard.press("Escape");
    await expect(appsRow(page)).toBeFocused();

    // While its code loads, the dialog is there, named, and closes on Escape.
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(chunk, async (route) => { await held; await route.continue().catch(() => {}); });
    await page.reload();
    await appsRow(page).click();
    await expect(launcher(page).getByText("Loading applications..."), "while its code loaded, no dialog named Applications held the page").toBeVisible();
    await page.keyboard.press("Control+j");
    await page.keyboard.press("Control+k");
    await page.waitForTimeout(200);
    expect(await page.getByRole("dialog").count()).toBe(1);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    release();
    await page.unrouteAll({ behavior: "ignoreErrors" });

    // A chunk that will not load says so inside the dialog, with nothing that could not help.
    await page.route(chunk, (route) => route.abort());
    await page.reload();
    await appsRow(page).click();
    await expect(launcher(page).getByRole("alert"), "a launcher chunk that failed to load said nothing").toContainText("Applications could not load");
    expect(await launcher(page).getByRole("button", { name: "Try again" }).count(), "a launcher chunk that failed to load offered a Try again that cannot help").toBe(0);
    await expect(page.locator(".sidebar")).toBeVisible();
    await page.keyboard.press("Escape");
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("at 1101, 1280 and 1920 the launcher is at most 1300 by 750, on screen, scrolls only inside its columns and never sideways, axe-clean at rest, with a category and with nothing matching; the counts and descriptions reach 4.5:1 on fills axe leaves to review, the ring 3:1; forced colours mark the choices; nothing with nothing behind it", async ({ page }) => {
    test.setTimeout(120_000);
    const scan = async () => serious(await new AxeBuilder({ page }).include(".launcher").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze());
    for (const [width, height] of [[1101, 700], [1280, 800], [1920, 1080]] as const) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/ops");
        await appsRow(page).click();
        await expect(options(page).first()).toBeVisible();
        const at = await launcher(page).evaluate((node) => {
          const box = node.getBoundingClientRect();
          const rows = node.querySelector(".launcher-rows") as HTMLElement;
          const columns = Array.from(node.querySelectorAll<HTMLElement>(".launcher-categories, .launcher-rows, .launcher-details"));
          return {
            width: Math.round(box.width), height: Math.round(box.height),
            inside: box.left >= 0 && box.top >= 0 && box.right <= window.innerWidth && box.bottom <= window.innerHeight,
            whole: node.scrollHeight - node.clientHeight,
            sideways: Math.max(node.scrollWidth - node.clientWidth, ...columns.map((column) => column.scrollWidth - column.clientWidth)),
            listScrolls: rows.scrollHeight > rows.clientHeight + 1,
          };
        });
        const wide = Math.min(1300, width - 32);
        const tall = Math.min(750, height - 32);
        expect(Math.abs(at.width - wide), `${width}px: the launcher is ${at.width}px wide, not ${wide}`).toBeLessThanOrEqual(1);
        expect(Math.abs(at.height - tall), `${width}px: the launcher is ${at.height}px tall, not ${tall}`).toBeLessThanOrEqual(1);
        expect(at.inside, `${width}px: the launcher runs off the screen`).toBe(true);
        expect(at.whole, `${width}px: the launcher scrolls as a whole, not inside its list`).toBeLessThanOrEqual(1);
        expect(at.sideways, `${width}px: the launcher scrolls sideways`).toBeLessThanOrEqual(1);
        if (width === 1101) {
          expect(at.listScrolls, "1101px: the list does not scroll inside the launcher").toBe(true);
          await options(page).last().scrollIntoViewIfNeeded();
          const lastInside = await launcher(page).evaluate((node) => {
            const list = node.querySelector(".launcher-rows")!.getBoundingClientRect();
            const last = Array.from(node.querySelectorAll('[role="option"]')).at(-1)!.getBoundingClientRect();
            return last.top >= list.top - 1 && last.bottom <= list.bottom + 1;
          });
          expect(lastInside, "1101px: the last app, scrolled into view, is not inside the list").toBe(true);
        }
        expect(await scan(), `${width}px: axe, with the launcher open`).toEqual([]);
        if (width !== 1280) return;

        const dataLabel = catLabel.get("data")!;
        await category(page, dataLabel).click();
        expect(await scan(), "1280px: axe, with a category chosen").toEqual([]);
        await field(page).fill("zzqx");
        expect(await scan(), "1280px: axe, with nothing matching").toEqual([]);
        await field(page).fill("");
        await category(page, "All apps").click();
        await page.mouse.move(1, 1);
        const pressed = await ratioOnFill(category(page, "All apps"), ".launcher-count");
        expect(pressed, `the pressed category's count is ${pressed.toFixed(2)}:1 on its fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
        await category(page, dataLabel).hover();
        const hovered = await ratioOnFill(category(page, dataLabel), ".launcher-count");
        expect(hovered, `a hovered category's count is ${hovered.toFixed(2)}:1 on its fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
        await page.mouse.move(1, 1);
        const chosen = launcher(page).locator('[role=option][aria-selected="true"]');
        const selected = await ratioOnFill(chosen, "small");
        expect(selected, `the selected row's description is ${selected.toFixed(2)}:1 on its fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
        await options(page).nth(1).hover();
        const pointed = await ratioOnFill(options(page).nth(1), "small");
        expect(pointed, `a hovered row's description is ${pointed.toFixed(2)}:1 on its fill, under AA's 4.5`).toBeGreaterThanOrEqual(4.5);
        await page.mouse.move(1, 1);
        await field(page).focus();
        await page.keyboard.press("Tab");
        await expect(category(page, "All apps")).toBeFocused();
        const ring = await ratioOnFill(category(page, "All apps"), null, "outlineColor");
        expect(ring, `the ring on the pressed category is ${ring.toFixed(2)}:1, under 3`).toBeGreaterThanOrEqual(3);

        // Forced colours drop the fills: the choices take the system highlight, which a probe shows,
        // and what sits inside them reads in HighlightText. All apps, pressed, has focus from the Tab.
        await page.emulateMedia({ forcedColors: "active" });
        const marks = await launcher(page).evaluate((node) => {
          const probe = document.createElement("span");
          probe.style.cssText = "forced-color-adjust: none; background: Highlight; color: HighlightText";
          node.appendChild(probe);
          const style = (element: Element | null) => (element ? { bg: getComputedStyle(element).backgroundColor, fg: getComputedStyle(element).color } : null);
          const highlight = style(probe);
          probe.remove();
          const buttons = Array.from(node.querySelectorAll('[aria-label="Categories"] button'));
          const pressedButton = buttons.find((button) => button.getAttribute("aria-current") === "true") ?? null;
          const selectedRow = node.querySelector('[role="option"][aria-selected="true"]');
          return {
            highlight,
            pressed: style(pressedButton),
            other: style(buttons.find((button) => !button.getAttribute("aria-current")) ?? null),
            selected: style(selectedRow),
            unselected: style(node.querySelector('[role="option"][aria-selected="false"]')),
            inside: [pressedButton?.querySelector(".launcher-count"), selectedRow?.querySelector("small"), selectedRow?.querySelector("svg")]
              .map((element) => (element ? getComputedStyle(element).color : null)),
            tile: selectedRow?.querySelector(".launcher-tile") ? getComputedStyle(selectedRow.querySelector(".launcher-tile")!).backgroundColor : null,
            ring: pressedButton ? getComputedStyle(pressedButton).outlineColor : null,
          };
        });
        await page.emulateMedia({ forcedColors: "none" });
        expect(marks.inside, "with forced colours the count, description or icon in a highlight is not HighlightText")
          .toEqual([marks.highlight?.fg, marks.highlight?.fg, marks.highlight?.fg]);
        expect(marks.tile, "with forced colours the selected row's tile keeps its dark fill on Highlight").toBe("rgba(0, 0, 0, 0)");
        expect(marks.ring, "with forced colours the ring on the pressed category is not HighlightText").toBe(marks.highlight?.fg);
        expect(marks.pressed, "with forced colours the pressed category looks like the others").toEqual(marks.highlight);
        expect(marks.other?.bg, "with forced colours every category is highlighted").not.toBe(marks.highlight?.bg);
        expect(marks.selected, "with forced colours the selected row looks like the others").toEqual(marks.highlight);
        expect(marks.unselected?.bg, "with forced colours every row is highlighted").not.toBe(marks.highlight?.bg);

        // Nothing with nothing behind it: one field, the categories and rows, Open, and Favorite, which
        // stars the app on the server (H13; favorites.spec.ts holds what it pins).
        expect(await launcher(page).locator("input").count()).toBe(1);
        await expect(launcher(page).getByRole("button", { name: "Favorite" })).toHaveAttribute("aria-pressed", /^(true|false)$/);
        expect(await launcher(page).locator("button").count(), "the launcher holds a button that is not a category, a row or Favorite")
          .toBe(await categories(page).count() + await options(page).count() + 1);
        expect(await launcher(page).locator("a").count(), "the launcher holds a link other than Open").toBe(1);
        expect(await launcher(page).innerText(), "the launcher offers something with nothing behind it")
          .not.toMatch(/\bfilters\b|promoted|documentation|\brecent/i);
      });
    }
  });
});

// H8. Notifications: the row after Home names how many notifications are unacknowledged, from one
// one-row request per page load; its popover lists the newest unacknowledged, says "Showing 20 of
// 57", acknowledges in place, and disables what the server would refuse, with the reason.
test.describe("Notifications (H8)", () => {
  type Asked = { limit: string; unacknowledged: boolean };
  const bell = (page: Page) => page.locator(".sidebar").getByRole("button", { name: /^Notifications(, [\d,]+ unacknowledged)?$/ });
  const popover = (page: Page) => page.getByRole("group", { name: "Notifications", exact: true });
  const items = (page: Page) => popover(page).locator(".notifications-list li");
  const note = (page: Page) => popover(page).locator(".notifications-note");
  const viewAll = (page: Page) => popover(page).getByRole("link", { name: "View all notifications" });
  const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
  const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
  const frame = (page: Page) => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(null))));
  const named = (count: number) => `Notifications, ${count.toLocaleString("en-US")} unacknowledged`;
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
  const REASON = "You can read these notifications, but acknowledging one needs edit permission in its project.";

  type Row = { title?: string; app_url?: string | null; can?: boolean };
  // A mock inbox: `all` notifications, of which `open` are unacknowledged, the newest first. A list asked
  // with unacknowledged=true holds those alone, as the server's does.
  function inbox(all: number, open: number, rows: Row[] = [], can = true) {
    return (limit: number, onlyOpen: boolean) => {
      const total = onlyOpen ? open : all;
      const notifications = Array.from({ length: Math.min(limit, total) }, (_, i) => {
        const n = total - i;
        const row = rows[i] ?? {};
        return {
          id: `h8_${n}`, project_id: "default", severity: "high", title: row.title ?? `Notice ${n}`, message: null, source: "ops",
          subject_type: null, subject_id: null, status: onlyOpen || i < open ? "UNREAD" : "ACKED", created_at: 1_790_000_000 + n,
          acknowledged_at: null, app_url: row.app_url ?? null, can_acknowledge: row.can ?? can,
        };
      });
      return { count: notifications.length, limit, total, unacknowledged: open, notifications };
    };
  }
  async function mockInbox(page: Page, answer: (limit: number, onlyOpen: boolean) => unknown, asked: Asked[] = []) {
    await page.route((url) => url.pathname === "/ops/inbox", (route) => {
      const url = new URL(route.request().url());
      const limit = Number(url.searchParams.get("limit") || 50);
      const onlyOpen = url.searchParams.get("unacknowledged") === "true";
      asked.push({ limit: String(limit), unacknowledged: onlyOpen });
      return route.fulfill({ contentType: "application/json", body: JSON.stringify(answer(limit, onlyOpen)) });
    });
    return asked;
  }
  async function stamp(page: Page, label: string) {
    const s = `${label}_${Date.now()}_${Math.floor(Math.random() * 1e6)}`;
    const made = await page.request.post("/ops/runbooks", { data: { id: `h8_${s}`, display_name: `H8 ${s}`,
      steps: [{ type: "create_notification", title: `H8 stamp ${s}`, severity: "medium" }] } });
    expect(made.ok(), await made.text()).toBeTruthy();
    const ran = await page.request.post(`/ops/runbooks/h8_${s}/execute`, { data: {} });
    expect(ran.ok(), await ran.text()).toBeTruthy();
    return `H8 stamp ${s}`;
  }
  const unacknowledged = async (page: Page) => ((await (await page.request.get("/ops/inbox?limit=1")).json()) as { unacknowledged: number }).unacknowledged;

  test("Notifications is the row after Home: one request of one row per page load names it with the unacknowledged count, none on a move; the list loads, with its code, only when opened and again on each open; a late count never replaces a newer one", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    let chunks = 0;
    page.on("request", (request) => { if (/\/assets\/NotificationsPanel-[\w-]+\.js$/.test(new URL(request.url()).pathname)) chunks += 1; });
    const asked = await mockInbox(page, inbox(5, 3));
    await page.goto("/workspace/decision");
    await expect(page.locator("main.workspace").getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    await expect(bell(page), "the row does not name how many notifications are unacknowledged").toHaveAccessibleName(named(3));
    await expect(bell(page).locator(".shell-unread"), "the row shows no unread dot while 3 are unacknowledged").toHaveCount(1);
    const fit = await bell(page).evaluate((row) => {
      const box = row.getBoundingClientRect();
      const dot = row.querySelector(".shell-unread")!.getBoundingClientRect();
      const home = Array.from(row.parentElement!.children).find((child) => child.textContent?.trim() === "Home");
      return { height: Math.round(box.height), inside: dot.top >= box.top && dot.bottom <= box.bottom && dot.right <= box.right, afterHome: home?.nextElementSibling === row };
    });
    expect(fit.height, `Notifications is ${fit.height}px tall`).toBeLessThanOrEqual(32);
    expect(fit.inside, "the unread dot is not inside Notifications' row").toBe(true);
    expect(fit.afterHome, "Notifications is not the row after Home").toBe(true);
    expect(asked.map((each) => each.limit), "the shell asked for more than the count on load").toEqual(["1"]);
    expect(chunks).toBe(0);
    expect(await popover(page).count()).toBe(0);

    await page.locator(".sidebar").getByRole("button", { name: "Ontology", exact: true }).click();
    await expect(page).toHaveURL(/\/workspace\/ontology/);
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(asked.map((each) => each.limit), "a move asked for the count again").toEqual(["1"]);

    await bell(page).click();
    await expect(bell(page)).toHaveAttribute("aria-expanded", "true");
    await expect(items(page)).toHaveCount(3);
    expect(chunks, "opening Notifications fetched no NotificationsPanel chunk: its code rode the entry").toBe(1);
    expect(asked.map((each) => `${each.limit}${each.unacknowledged ? " open" : ""}`), "opening did not ask for the newest 20 unacknowledged").toEqual(["1", "20 open"]);
    expect(await items(page).locator("strong").allTextContents()).toEqual(["Notice 3", "Notice 2", "Notice 1"]);
    await expect(note(page)).toHaveText("3 unacknowledged, newest first");
    await expect(items(page).getByRole("button", { name: "Acknowledge" })).toHaveCount(3);
    await page.keyboard.press("Escape");
    await expect(popover(page)).toHaveCount(0);
    await expect(bell(page)).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(items(page)).toHaveCount(3);
    expect(asked.length, "opening Notifications again did not ask again").toBe(3);
    expect(chunks).toBe(1);

    // A count held back is answered after a newer one: it never replaces it.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route((url) => url.pathname === "/ops/inbox", async (route) => {
      const url = new URL(route.request().url());
      const limit = Number(url.searchParams.get("limit") || 50);
      if (limit === 1) {
        await held;
        await route.fulfill({ contentType: "application/json", body: JSON.stringify(inbox(12, 9)(1, false)) }).catch(() => {});
        return;
      }
      await route.fulfill({ contentType: "application/json", body: JSON.stringify(inbox(5, 3)(limit, url.searchParams.get("unacknowledged") === "true")) });
    });
    await page.reload();
    await expect(page.locator(".sidebar")).toBeVisible();
    await expect(bell(page), "the row claims a count before any arrived").toHaveAccessibleName("Notifications");
    await expect(bell(page).locator(".shell-unread")).toHaveCount(0);
    await bell(page).click();
    await expect(items(page)).toHaveCount(3);
    await expect(bell(page)).toHaveAccessibleName(named(3));
    const late = page.waitForEvent("requestfinished", (request) => new URL(request.url()).searchParams.get("limit") === "1");
    release();
    await late;
    await frame(page);
    await frame(page);
    expect(await bell(page).getAttribute("aria-label"), "a late count (9) replaced the newer one (3)").toBe(named(3));
  });

  test("seed 57: the popover lists the newest 20 unacknowledged and says Showing 20 of 57; View all opens Ops' inbox in this page, closes the popover and gives focus back to the row", async ({ page, context }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockInbox(page, inbox(60, 57));
    await page.goto("/workspace/ops?tab=command");
    await expect(bell(page)).toHaveAccessibleName(named(57));
    await bell(page).click();
    await expect(items(page)).toHaveCount(20);
    await expect(note(page), "the popover does not say Showing 20 of 57").toHaveText("Showing 20 of 57, newest first");
    await expect(viewAll(page)).toHaveAttribute("href", "/workspace/ops?tab=inbox");
    await keep(page);
    await viewAll(page).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=inbox$/);
    await expect(page.locator(".ops-inbox-list")).toBeVisible();
    await expect(popover(page), "View all left the popover open").toHaveCount(0);
    await expect(bell(page), "View all left focus on BODY, not on Notifications").toBeFocused();
    expect(await kept(page), "View all reloaded the page").toBe(true);
    // From the place already open, it closes too, and focus comes back.
    await bell(page).click();
    await viewAll(page).click();
    await expect(popover(page), "View all to the place already open left the popover open").toHaveCount(0);
    await expect(bell(page)).toBeFocused();
    await bell(page).click();
    const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await viewAll(page).click({ modifiers: ["Control"] });
    const popup = await tab;
    expect(popup, "a modified click on View all opened no new tab").not.toBeNull();
    await popup?.close();
    await expect(popover(page), "a modified click on View all closed the popover").toBeVisible();
  });

  test("a subject the server links opens in this page; one it does not is text; a modified click keeps the popover", async ({ page, context }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockInbox(page, inbox(2, 2, [{ title: "Dataset drift", app_url: "/workspace/data-media?dataset=ds_h8" }, { title: "Runbook finished" }]));
    await page.goto("/workspace/decision");
    await bell(page).click();
    const linked = popover(page).getByRole("link", { name: "Dataset drift" });
    await expect(linked).toHaveAttribute("href", "/workspace/data-media?dataset=ds_h8");
    const plain = items(page).filter({ hasText: "Runbook finished" });
    expect(await plain.getByRole("link").count(), "Runbook finished links somewhere though the server gave it no app_url").toBe(0);
    await expect(plain.locator("strong")).toHaveText("Runbook finished");
    await keep(page);
    await linked.click();
    await expect(page).toHaveURL(/\/workspace\/data-media\?dataset=ds_h8$/);
    await expect(popover(page)).toHaveCount(0);
    await expect(bell(page), "a subject link left focus on BODY").toBeFocused();
    expect(await kept(page), "a subject link reloaded the page").toBe(true);
    await page.goBack();
    await bell(page).click();
    const tab = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await popover(page).getByRole("link", { name: "Dataset drift" }).click({ modifiers: ["Control"] });
    const popup = await tab;
    expect(popup, "a modified click on a subject opened no new tab").not.toBeNull();
    await popup?.close();
    await expect(popover(page)).toBeVisible();
  });

  test("Acknowledge lowers the count on the server and on the row, even after the popover has closed; the notification leaves the list, focus stays in the popover, and Escape still closes it", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const title = await stamp(page, "ack");
    const counted = page.waitForResponse((response) => new URL(response.url()).pathname === "/ops/inbox" && new URL(response.url()).searchParams.get("limit") === "1");
    await page.goto("/workspace/decision");
    const first = (await (await counted).json()) as { unacknowledged: number };
    await expect(bell(page)).toHaveAccessibleName(named(first.unacknowledged));
    await bell(page).click();
    const row = items(page).filter({ hasText: title });
    await expect(row.getByRole("button", { name: "Acknowledge" })).toBeVisible();
    const before = await unacknowledged(page);
    const posts: string[] = [];
    page.on("request", (request) => { if (request.method() === "POST" && /\/ops\/inbox\/[^/]+\/ack$/.test(new URL(request.url()).pathname)) posts.push(request.url()); });
    await row.getByRole("button", { name: "Acknowledge" }).focus();
    await page.keyboard.press("Enter");
    await expect(popover(page).locator(".notifications-done")).toHaveText(`“${title}” acknowledged.`);
    await expect(row, "the acknowledged notification stayed in the list of unacknowledged").toHaveCount(0);
    expect(posts.length, "Acknowledge sent other than one request").toBe(1);
    expect(await page.evaluate(() => document.activeElement?.getAttribute("aria-label")), "after Acknowledge focus fell to BODY").toBe("Notifications");
    const after = await unacknowledged(page);
    expect(after, "the server's count did not fall by one").toBe(before - 1);
    await expect(bell(page), `Acknowledge left the row at ${named(before)}; the server says ${after}`).toHaveAccessibleName(named(after));
    await page.keyboard.press("Escape");
    await expect(popover(page), "Escape after Acknowledge left the popover open").toHaveCount(0);
    await expect(bell(page)).toBeFocused();

    // An acknowledge that answers after the popover has closed still lowers the row.
    const second = await stamp(page, "late");
    await page.reload();
    await expect(bell(page)).toHaveAccessibleName(/unacknowledged$/);
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(/\/ops\/inbox\/[^/]+\/ack$/, async (route) => { await held; await route.continue().catch(() => {}); });
    await bell(page).click();
    const waiting = await unacknowledged(page);
    await items(page).filter({ hasText: second }).getByRole("button", { name: "Acknowledge" }).click();
    await page.keyboard.press("Escape");
    await expect(popover(page)).toHaveCount(0);
    release();
    await expect.poll(() => bell(page).getAttribute("aria-label"), { message: "an acknowledge that answered after the popover closed left the row's count" })
      .toBe(named(waiting - 1));
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("without edit permission Acknowledge is disabled and says why, Tab skips it and a forced click sends nothing; a refused acknowledge says so and stays; a second press while one is in flight sends nothing; a refused count hides the row; a failed or misshapen one claims nothing and takes nothing down", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const posts: string[] = [];
    page.on("request", (request) => { if (request.method() === "POST" && /\/ops\/inbox\/[^/]+\/ack$/.test(new URL(request.url()).pathname)) posts.push(request.url()); });
    await mockInbox(page, inbox(5, 3, [], false));
    await page.goto("/workspace/decision");
    await bell(page).click();
    const buttons = items(page).getByRole("button", { name: "Acknowledge" });
    await expect(buttons).toHaveCount(3);
    for (let i = 0; i < 3; i += 1) {
      await expect(buttons.nth(i), "a notification the server says this session may not acknowledge offers Acknowledge").toBeDisabled();
      await expect(buttons.nth(i), "Acknowledge does not say why it is unavailable").toHaveAccessibleDescription(REASON);
    }
    const reasonInside = await popover(page).evaluate((panel) => {
      const reason = panel.querySelector(".notifications-reason")!.getBoundingClientRect();
      const box = panel.getBoundingClientRect();
      return reason.top >= box.top && reason.bottom <= box.bottom;
    });
    expect(reasonInside, "the reason Acknowledge is unavailable is not in view").toBe(true);
    await bell(page).focus();
    await page.keyboard.press("Tab");
    await expect(viewAll(page), "Tab stopped on a disabled Acknowledge").toBeFocused();
    await buttons.first().click({ force: true });
    await page.waitForTimeout(300);
    expect(posts.length, "a forced click sent an acknowledge").toBe(0);

    // Refused by the server: it says so, and the notification stays, with focus on its button.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockInbox(page, inbox(5, 3));
    await page.route(/\/ops\/inbox\/[^/]+\/ack$/, (route) => route.fulfill({ status: 403, contentType: "application/json", body: JSON.stringify({ detail: "Permission 'edit' is required" }) }));
    await page.reload();
    await bell(page).click();
    const third = items(page).filter({ hasText: "Notice 3" }).getByRole("button", { name: "Acknowledge" });
    await third.click();
    await expect(popover(page).getByRole("alert"), "a refused acknowledge said nothing").toContainText("is still unacknowledged");
    await expect(third).toBeFocused();
    await expect(bell(page)).toHaveAccessibleName(named(3));

    // One at a time: a second press while the first is in flight sends nothing.
    await page.unroute(/\/ops\/inbox\/[^/]+\/ack$/);
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(/\/ops\/inbox\/[^/]+\/ack$/, async (route) => { await held; await route.fulfill({ contentType: "application/json", body: "{}" }).catch(() => {}); });
    posts.length = 0;
    await page.evaluate(() => {
      const button = Array.from(document.querySelectorAll<HTMLButtonElement>(".notifications-list button")).find((each) => !each.disabled)!;
      button.click();
      button.click();
    });
    await page.waitForTimeout(300);
    release();
    await page.waitForTimeout(300);
    expect(posts.length, "a second press sent a second acknowledge").toBe(1);

    // A refused count: nothing is behind the row, so there is none.
    for (const status of [403, 401]) {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route((url) => url.pathname === "/ops/inbox", (route) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ detail: "refused" }) }));
      await page.reload();
      await expect(page.locator("main.workspace").getByRole("heading", { level: 1 }), `a ${status}: the refusal took the whole page down`).toBeVisible();
      await page.waitForTimeout(400);
      expect(await page.locator(".sidebar").getByRole("button", { name: /^Notifications/ }).count(),
        `a ${status}: the row shows though the inbox refused this session: nothing is behind it`).toBe(0);
      // The row drew a hook or two before the refusal and none after: React throws the page away.
      await expect(page.locator("main.workspace").getByRole("heading", { level: 1 }), `a ${status}: the refusal took the whole page down`).toBeVisible();
    }
    // A failed or misshapen count claims nothing and takes nothing down.
    for (const [what, answer] of [["a 500", { status: 500, contentType: "application/json", body: "{}" }],
                                  ["an array", { status: 200, contentType: "application/json", body: "[]" }],
                                  ["an HTML page", { status: 200, contentType: "text/html", body: "<html><body>proxy</body></html>" }]] as const) {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.route((url) => url.pathname === "/ops/inbox", (route) => route.fulfill(answer));
      const answered = page.waitForResponse((response) => new URL(response.url()).pathname === "/ops/inbox");
      await page.reload();
      await answered;
      await frame(page);
      await frame(page);
      await expect(page.locator("main.workspace").getByRole("heading", { level: 1 }), `${what}: a count answer of the wrong shape took the whole page down`).toBeVisible();
      expect(await bell(page).getAttribute("aria-label"), `${what}: the row claims a count after its count failed`).toBe("Notifications");
      expect(await bell(page).locator(".shell-unread").count()).toBe(0);
    }
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route((url) => url.pathname === "/ops/inbox", (route) => route.fulfill({ status: 500, contentType: "application/json", body: "{}" }));
    await page.reload();
    await bell(page).click();
    await expect(popover(page), "a failed list said nothing").toContainText("Notifications could not be loaded: 500");
  });

  test("placed beside the row from 1101 up and inside the narrow menu below, where a move closes the menu too; one Escape closes only it; Status and Notifications are one at a time, and Quicksearch gives focus back to the row; axe-clean; forced colours keep its edge; a misshapen list or a failed chunk takes down only the popover", async ({ page }) => {
    test.setTimeout(120_000);
    await mockInbox(page, inbox(5, 3));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await bell(page).click();
    await expect(items(page)).toHaveCount(3);
    const at = await page.evaluate(() => {
      const row = document.querySelector(".shell-notifications")!.getBoundingClientRect();
      const panel = document.querySelector(".notifications-popover")!.getBoundingClientRect();
      return [Math.round(panel.left - row.right), Math.round(panel.top - row.top)];
    });
    expect(at, "the popover is not 8px right of Notifications, level with its top").toEqual([8, 0]);
    expect(serious(await new AxeBuilder({ page }).include(".notifications-popover").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
      "1280px: axe, with Notifications open").toEqual([]);
    await page.emulateMedia({ forcedColors: "active" });
    const edge = await popover(page).evaluate((panel) => ({ style: getComputedStyle(panel).outlineStyle, color: getComputedStyle(panel).outlineColor }));
    const dot = await bell(page).evaluate((row) => {
      const probe = document.createElement("span");
      probe.style.cssText = "forced-color-adjust: none; background: CanvasText";
      row.appendChild(probe);
      const text = getComputedStyle(probe).backgroundColor;
      probe.remove();
      return { text, dot: getComputedStyle(row.querySelector(".shell-unread")!).backgroundColor };
    });
    await page.emulateMedia({ forcedColors: "none" });
    expect(edge.style === "solid" && edge.color !== "rgba(0, 0, 0, 0)", `with forced colours the popover has no edge: ${JSON.stringify(edge)}`).toBe(true);
    expect(dot.dot, "with forced colours the unread dot has no colour of its own").toBe(dot.text);

    // Status and Notifications, one at a time; Quicksearch over it gives focus back to the row.
    const status = page.locator(".sidebar").getByRole("button", { name: "Status", exact: true });
    await status.click();
    await expect(page.getByRole("group", { name: "Backend status" })).toBeVisible();
    await expect(popover(page)).toHaveCount(0);
    await bell(page).click();
    await expect(page.getByRole("group", { name: "Backend status" }), "Status stayed open under Notifications").toHaveCount(0);
    await items(page).getByRole("button", { name: "Acknowledge" }).first().focus();
    await page.keyboard.press("Control+j");
    await expect(page.getByRole("dialog", { name: "Quicksearch" })).toBeVisible();
    await expect(popover(page)).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(bell(page), "closing Quicksearch left focus on BODY, not on Notifications").toBeFocused();

    // A long list: the panel scrolls, and View all stays in sight at its foot.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockInbox(page, inbox(60, 57));
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.reload();
    await bell(page).click();
    await expect(items(page)).toHaveCount(20);
    const long = await popover(page).evaluate((panel) => {
      const box = panel.getBoundingClientRect();
      const foot = panel.querySelector(".notifications-foot a")!.getBoundingClientRect();
      return { inside: box.top >= 0 && box.bottom <= window.innerHeight, scrolls: panel.scrollHeight > panel.clientHeight,
               foot: foot.top >= box.top && foot.bottom <= box.bottom };
    });
    expect(long.inside, "the popover runs off the screen").toBe(true);
    expect(long.scrolls, "twenty notifications do not scroll in the popover").toBe(true);
    expect(long.foot, "View all is out of sight until the list is scrolled").toBe(true);
    // Tab down from the top, as a keyboard does: each stop it scrolls into view clears the foot.
    // (The last row alone proves nothing: scrolled to the end, it sits above the foot anyway.)
    await popover(page).evaluate((panel) => { panel.scrollTop = 0; });
    await items(page).first().getByRole("button", { name: "Acknowledge" }).focus();
    let covered = "", stops = 0;
    for (; stops < 60; stops++) {
      await page.keyboard.press("Tab");
      const stop = await popover(page).evaluate((panel) => {
        const focused = document.activeElement!;
        if (!panel.contains(focused) || focused.closest(".notifications-foot")) return { end: true, covered: "" };
        const box = focused.getBoundingClientRect(), foot = panel.querySelector(".notifications-foot")!.getBoundingClientRect();
        return { end: false, covered: box.bottom > foot.top + 1 ? `${focused.textContent} at ${Math.round(box.bottom)}, the foot at ${Math.round(foot.top)}` : "" };
      });
      covered = stop.covered;
      if (stop.end || covered) break;
    }
    expect(stops, "Tab never went past the rows in sight").toBeGreaterThan(8);
    expect(covered, "the pinned foot covers the Acknowledge Tab brought into view").toBe("");

    // Narrow: inside the menu, below the row; one Escape closes only it; a move closes the menu too.
    for (const [width, height] of [[1024, 768], [375, 812]] as const) {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await mockInbox(page, inbox(5, 3));
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops?tab=command");
      const toggle = page.getByRole("button", { name: "Open workspace navigation" });
      await toggle.click();
      await expect(page.locator("#primary-navigation").getByRole("button", { name: /^Notifications/ })).toBeVisible();
      await bell(page).click();
      await expect(items(page)).toHaveCount(3);
      const onScreen = await popover(page).evaluate((panel) => { const box = panel.getBoundingClientRect(); return box.left >= 0 && box.right <= window.innerWidth && box.top >= 0; });
      expect(onScreen, `${width}px: the popover is off the screen`).toBe(true);
      expect(serious(await new AxeBuilder({ page }).include(".notifications-popover").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
        `${width}px: axe, with Notifications open`).toEqual([]);
      // From the row, where only the popover's own capture keeps the menu's handler from the key.
      await bell(page).focus();
      await page.keyboard.press("Escape");
      await expect(popover(page)).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Close workspace navigation" }), `${width}px: Escape on Notifications closed the menu with the popover`).toBeVisible();
      await bell(page).click();
      await expect(items(page)).toHaveCount(3);
      await items(page).getByRole("button", { name: "Acknowledge" }).first().focus();
      await page.keyboard.press("Escape");
      await expect(popover(page)).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Close workspace navigation" })).toBeVisible();
      await expect(bell(page)).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("button", { name: "Open workspace navigation" })).toBeFocused();
      // View all from the narrow menu closes it, and the toggle takes focus.
      await page.getByRole("button", { name: "Open workspace navigation" }).click();
      await bell(page).click();
      await viewAll(page).click();
      await expect(page).toHaveURL(/\/workspace\/ops\?tab=inbox$/);
      await expect(popover(page)).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Open workspace navigation" }), `${width}px: View all left the narrow menu open, or focus on BODY`).toBeFocused();
    }

    // A misshapen list, or a chunk that will not load, takes down only the popover.
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockInbox(page, (limit, onlyOpen) => (onlyOpen ? { count: 1, limit, total: 1, unacknowledged: 1, notifications: 5 } : inbox(5, 3)(limit, false)));
    await page.goto("/workspace/decision");
    await bell(page).click();
    await expect(popover(page).getByRole("alert"), "the wrong shape did not reach the boundary").toContainText("Notifications failed");
    await expect(page.locator("main.workspace").getByRole("heading", { level: 1 })).toBeVisible();
    await page.route(/\/assets\/NotificationsPanel-[\w-]+\.js$/, (route) => route.abort());
    await page.reload();
    await bell(page).click();
    await expect(popover(page).getByRole("alert"), "a NotificationsPanel chunk that failed to load said nothing").toContainText("Notifications could not load");
    expect(await popover(page).getByRole("button", { name: "Try again" }).count(), "a NotificationsPanel chunk that failed to load offered a Try again that cannot help").toBe(0);
  });

  test("an acknowledge holds until the list asked again drops it, answers land in order, a popover reopened before an acknowledge lands asks again, focus moved on stays, and the acknowledged line is there before it speaks", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    // The server's inbox, kept here: an acknowledge takes one off; any list can be held.
    let open = ["h8_3", "h8_2", "h8_1"];
    const holds: Array<() => void> = [];
    let holdLists = false;
    let holdAcks = false;
    const posts: string[] = [];
    const listOf = (limit: number) => {
      const notifications = open.slice(0, limit).map((id) => ({ id, project_id: "default", severity: "high", title: `Notice ${id.slice(3)}`, message: null,
        source: "ops", subject_type: null, subject_id: null, status: "UNREAD", created_at: 1_790_000_000 + Number(id.slice(3)), acknowledged_at: null,
        app_url: null, can_acknowledge: true }));
      return { count: notifications.length, limit, total: open.length, unacknowledged: open.length, notifications };
    };
    await page.route((url) => url.pathname === "/ops/inbox", async (route) => {
      const body = JSON.stringify(listOf(Number(new URL(route.request().url()).searchParams.get("limit") || 50)));
      if (holdLists) await new Promise<void>((resolve) => holds.push(resolve));
      await route.fulfill({ contentType: "application/json", body }).catch(() => {});
    });
    await page.route(/\/ops\/inbox\/[^/]+\/ack$/, async (route) => {
      const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
      posts.push(id);
      if (holdAcks) await new Promise<void>((resolve) => holds.push(resolve));
      open = open.filter((each) => each !== id);
      await route.fulfill({ contentType: "application/json", body: "{}" }).catch(() => {});
    });
    const releaseAll = () => { while (holds.length) holds.shift()!(); };
    await page.goto("/workspace/decision");
    await bell(page).click();
    await expect(items(page)).toHaveCount(3);
    await expect(popover(page).locator(".notifications-done"), "the acknowledged line is not there before it speaks").toHaveCount(1);
    await expect(popover(page).locator(".notifications-done")).toHaveText("");

    // Between the acknowledge and the list asked again, it says Acknowledged and offers nothing.
    holdLists = true;
    await items(page).filter({ hasText: "Notice 3" }).getByRole("button", { name: "Acknowledge" }).click();
    await expect(items(page).filter({ hasText: "Notice 3" }).locator(".notifications-sent"), "an acknowledged notification offered Acknowledge again before the list dropped it").toHaveText("Acknowledged");
    expect(await items(page).filter({ hasText: "Notice 3" }).getByRole("button").count()).toBe(0);
    // An older answer never replaces a newer one: acknowledge Notice 2 while Notice 3's re-ask is held.
    await items(page).filter({ hasText: "Notice 2" }).getByRole("button", { name: "Acknowledge" }).click();
    await expect(items(page).filter({ hasText: "Notice 2" }).locator(".notifications-sent")).toHaveText("Acknowledged");
    expect(holds.length, "the two re-asks are not both held").toBe(2);
    holds.pop()!();          // the newer re-ask answers first: only Notice 1
    await expect(items(page)).toHaveCount(1);
    holds.shift()!();        // then the older one, which still holds Notice 2
    await frame(page);
    await page.waitForTimeout(300);
    expect(await items(page).locator("strong").allTextContents(), "an older list replaced the newer one").toEqual(["Notice 1"]);
    holdLists = false;

    // Focus moved on while an acknowledge is in flight stays where it was put.
    open = ["h8_6", "h8_5", "h8_4"];
    await page.keyboard.press("Escape");
    await bell(page).click();
    await expect(items(page)).toHaveCount(3);
    holdAcks = true;
    await items(page).filter({ hasText: "Notice 6" }).getByRole("button", { name: "Acknowledge" }).click();
    await viewAll(page).focus();
    releaseAll();
    await expect(items(page).filter({ hasText: "Notice 6" })).toHaveCount(0);
    await expect(viewAll(page), "an acknowledge pulled focus back from View all").toBeFocused();

    // A popover reopened before an acknowledge lands asks again when it does.
    await items(page).filter({ hasText: "Notice 5" }).getByRole("button", { name: "Acknowledge" }).click();
    await page.keyboard.press("Escape");
    await expect(popover(page)).toHaveCount(0);
    await bell(page).click();
    await expect(items(page)).toHaveCount(2);
    holdAcks = false;
    releaseAll();
    await expect(items(page), "a popover reopened before an acknowledge landed still offers it").toHaveCount(1);
    await expect(items(page).locator("strong")).toHaveText(["Notice 4"]);
    expect(posts.filter((id) => id === "h8_5"), "Notice 5 was acknowledged twice").toHaveLength(1);
  });

  test("none unacknowledged: no dot, and the popover says so; a refused list keeps the row and says so; a popover acknowledge reaches Ops' inbox on screen; a move after the window grows keeps focus on the row", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockInbox(page, inbox(5, 0));
    await page.goto("/workspace/decision");
    await expect(bell(page)).toHaveAccessibleName(named(0));
    expect(await bell(page).locator(".shell-unread").count(), "the dot shows with none unacknowledged").toBe(0);
    await bell(page).click();
    await expect(note(page)).toHaveText("No unacknowledged notifications");
    expect(await items(page).count()).toBe(0);

    // A refusal on the list, while the popover is open, keeps the row: only the row's own count decides.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route((url) => url.pathname === "/ops/inbox", (route) => (new URL(route.request().url()).searchParams.get("limit") === "1"
      ? route.fulfill({ contentType: "application/json", body: JSON.stringify(inbox(5, 3)(1, false)) })
      : route.fulfill({ status: 403, contentType: "application/json", body: JSON.stringify({ detail: "refused" }) })));
    await page.reload();
    await bell(page).click();
    await expect(popover(page), "a refused list said nothing").toContainText("Notifications could not be loaded: 403");
    await expect(bell(page), "a refused list took the row away from under its popover").toHaveAccessibleName(named(3));
    const inset = await popover(page).evaluate((panel) => {
      const box = panel.getBoundingClientRect();
      const banner = panel.querySelector(".state-block")!.getBoundingClientRect();
      return Math.round(banner.left - box.left);
    });
    expect(inset, `the failure sits ${inset}px from the popover's edge`).toBeGreaterThanOrEqual(8);

    // A move from a narrow menu opened before the window grew: the row keeps focus, not a hidden toggle.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await mockInbox(page, inbox(5, 3));
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/workspace/ops?tab=command");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await page.setViewportSize({ width: 1280, height: 800 });
    await bell(page).click();
    await viewAll(page).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=inbox$/);
    await expect(bell(page), "a move after the window grew sent focus to the hidden menu toggle").toBeFocused();

    // An acknowledge in the popover reaches the inbox Operations has on screen.
    await page.unrouteAll({ behavior: "ignoreErrors" });
    const title = await stamp(page, "reach");
    await page.goto("/workspace/ops?tab=inbox");
    const opsRow = page.locator(".ops-inbox-list article").filter({ hasText: title });
    await expect(opsRow.getByRole("button", { name: "Acknowledge" })).toBeEnabled();
    await bell(page).click();
    await items(page).filter({ hasText: title }).getByRole("button", { name: "Acknowledge" }).click();
    await expect(popover(page).locator(".notifications-done")).toHaveText(`“${title}” acknowledged.`);
    await expect(opsRow.getByRole("button", { name: "Acknowledged" }), "Ops' inbox on screen still offers what the popover acknowledged").toBeDisabled();
  });

  test("acknowledging in Ops' inbox lowers the row's count without a request of its own", async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    const title = await stamp(page, "ops");
    const asked: string[] = [];
    page.on("request", (request) => { const url = new URL(request.url()); if (url.pathname === "/ops/inbox") asked.push(url.searchParams.get("limit") || ""); });
    await page.goto("/workspace/ops?tab=inbox");
    await expect(page.locator(".ops-inbox-list article").filter({ hasText: title })).toBeVisible();
    await expect(bell(page)).toHaveAccessibleName(/unacknowledged$/);
    const before = await unacknowledged(page);
    await page.locator(".ops-inbox-list article").filter({ hasText: title }).getByRole("button", { name: "Acknowledge" }).click();
    await expect(page.locator(".inline-success")).toHaveText("Notification acknowledged");
    await expect.poll(() => bell(page).getAttribute("aria-label"), { message: "Ops acknowledged one and the row still says the count before" }).toBe(named(before - 1));
    expect(asked.filter((limit) => limit === "1"), "the row asked for its count again").toHaveLength(1);
  });
});
