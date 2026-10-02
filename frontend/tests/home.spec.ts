import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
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
  apps: Array<{ id: string; label: string; description: string; category: string; icon: string }>;
  default_apps: string[];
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
  await openApp(page, explorer.label);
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

// H7. The sidebar as the original's grouped single-line rows: Search; Recent, Ontology and
// Applications; the APPLICATIONS section; the account at the foot. A row is shown only when
// something is behind it.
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
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.goto("/workspace/decision");
    await expect(page.locator(".shell-section")).toBeVisible();
    await expect(page.locator(".auth-identity")).not.toContainText("Checking session");
    const at = await page.locator(".sidebar").evaluate((sidebar) => {
      const visible = (element: Element) => {
        const box = element.getBoundingClientRect();
        return box.width > 0 && box.height > 0 && getComputedStyle(element).visibility !== "hidden";
      };
      // Every control a person can reach, mapped to its row: a control outside a row is a
      // row the count below would not see.
      const controls = Array.from(sidebar.querySelectorAll<HTMLElement>("button, a[href], [role=button], [tabindex]:not([tabindex='-1'])"))
        .filter((element) => visible(element) && !element.closest(".recent-links, .shell-recent-empty"));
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
    const top = at.rows.filter((row) => !row.section);
    const section = at.rows.filter((row) => row.section);
    expect(top.length, `the sidebar has ${top.length} rows outside the section, more than 11`).toBeLessThanOrEqual(11);
    expect(section.length, `the section has ${section.length} rows, more than the current app and three defaults`).toBeLessThanOrEqual(4);
    for (const row of at.rows) {
      expect.soft(row.name, "a row has no name").not.toBe("");
      expect.soft(row.height, `${row.name} is ${row.height}px tall`).toBeLessThanOrEqual(32);
      // One line: mixed sizes on a line (the account's 12px roles beside its name) start a few
      // pixels apart; a second line starts a line's height (14px or more) below.
      expect.soft(row.spread <= 8 && !row.outside, `${row.name} is not one line inside its row`).toBe(true);
      expect.soft(row.icon, `${row.name} draws no icon`).toBe(true);
    }
    expect(top.slice(0, 4).map((row) => row.name), "the first rows are not Search, Recent, Ontology and Applications")
      .toEqual(["Search and commands", "Recent", "Ontology", "Applications"]);
    await expect(page.locator(".shell-search .shell-hint")).toHaveText("Ctrl K");
    expect(Math.abs(at.gap - 21), `the tools and the section are ${at.gap}px apart, not 21`).toBeLessThanOrEqual(1);
    for (const name of ["Home", "Notifications", "What's New", "Files", "Walkthroughs", "AIP Assist", "Support"]) {
      expect.soft(await page.locator(".sidebar").getByRole("button", { name, exact: true }).or(
        page.locator(".sidebar").getByRole("link", { name, exact: true })).count(),
        `the sidebar shows ${name}, which has nothing behind it`).toBe(0);
    }
  });

  test("the APPLICATIONS section is the current app, then the registry's defaults, marked current", async ({ page }) => {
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

  test("Applications lists every app by category, opens one, and gives focus back", async ({ page }) => {
    await page.goto("/workspace/decision");
    const opener = page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true });
    await opener.click();
    const dialog = page.getByRole("dialog", { name: "Applications" });
    await expect(dialog).toBeVisible();
    const directory = dialog.getByRole("navigation", { name: "Workspaces" });
    expect(await groupsOf(directory), "the directory is not every app under the registry's categories, in order").toEqual(byCategory);
    await expect(directory.getByRole("button", { name: "Decision Intelligence", exact: true })).toHaveAttribute("aria-current", "page");
    expect(await dialog.evaluate((node) => node.contains(document.activeElement)), "focus is not inside the dialog").toBe(true);
    const scan = await new AxeBuilder({ page }).include("[role=dialog]").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    expect(scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id),
      "axe, with Applications open").toEqual([]);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(opener, "Escape did not give focus back to Applications").toBeFocused();

    await opener.click();
    await dialog.getByRole("button", { name: "Vertex", exact: true }).click();
    await expect(dialog, "the dialog stayed open over Vertex").toBeHidden();
    await expect(page).toHaveURL(/\/workspace\/vertex$/);
    await expect(page).toHaveTitle("Vertex · Ontology AIP");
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

  test("Ctrl+K opens no palette over the Applications dialog", async ({ page }) => {
    await page.goto("/workspace/decision");
    await page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Applications" })).toBeVisible();
    await page.keyboard.press("Control+K");
    await page.waitForTimeout(200);
    expect(await page.getByRole("dialog").count(), "the palette opened over the Applications dialog").toBe(1);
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
      for (const app of registry.apps) {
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
