import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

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
