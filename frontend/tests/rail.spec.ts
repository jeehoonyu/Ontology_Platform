import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * The sidebar's rail (GOAL_HOME H14): from 1101 up the header's toggle collapses the sidebar to its
 * icons, by a class, never a breakpoint. Collapsed, every item keeps its name and shows it in a
 * tooltip to its right; it is this browser's choice, read before the first paint; the walkthrough,
 * the notices and the popovers follow the rail's column. Each claim was run once failing with the part
 * it defends taken away.
 */

const registry = JSON.parse(readFileSync(new URL("../src/apps.json", import.meta.url), "utf-8")) as {
  apps: Array<{ id: string; label: string }>;
};
const LABEL = Object.fromEntries(registry.apps.map((app) => [app.id, app.label]));
const STARRED = ["graph", "map", "models", "ops", "pipeline"];
const KEY = "ontology.sidebar.collapsed";

const toggle = (page: Page) => page.locator(".sidebar .shell-collapse");
const sidebar = (page: Page) => page.locator(".sidebar");
const sectionRows = (page: Page) => page.locator(".shell-section .shell-item");
const tooltip = (page: Page) => page.getByRole("tooltip");
const railWidth = (page: Page) => page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--shell-rail-width")));
const widthOf = (page: Page) => sidebar(page).evaluate((node) => node.getBoundingClientRect().width);
const edges = (page: Page) => page.evaluate(() => ({
  sidebarRight: document.querySelector(".sidebar")!.getBoundingClientRect().right,
  mainLeft: document.querySelector("main.workspace")!.getBoundingClientRect().left,
}));
const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
  scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);

/** The rail's items in order: the toggle, the five tools, the section, the four foot rows. */
const expectedItems = (section: string[], foot = "Account") =>
  ["Expand sidebar", "Search", "Home", "Notifications, 3 unacknowledged", "Recent", "Ontology", "Applications", ...section, "AIP Assist", "Walkthrough", "Status", foot];

async function mockShell(page: Page) {
  await page.route((url) => url.pathname === "/ui-state/favorites", (route) => route.fulfill({
    json: { count: STARRED.length, favorites: STARRED.map((id) => ({ kind: "app", id, app_url: `/workspace/${id}` })) } }));
  await page.route((url) => url.pathname === "/ops/inbox", (route) => {
    const limit = Number(new URL(route.request().url()).searchParams.get("limit") || 50);
    return route.fulfill({ json: { count: 0, limit, total: 3, unacknowledged: 3, notifications: [] } });
  });
}

async function ready(page: Page) {
  await expect(sectionRows(page)).toHaveCount(6);
  await expect(page.locator(".shell-notifications")).toHaveAccessibleName("Notifications, 3 unacknowledged");
  await expect(page.locator(".sidebar .auth-identity")).not.toContainText("Checking session");
}

async function collapse(page: Page) {
  await toggle(page).click();
  await expect(toggle(page)).toHaveAccessibleName("Expand sidebar");
  expect(await widthOf(page), "the toggle did not collapse the sidebar to the rail").toBe(await railWidth(page));
}

/** Moves the pointer off an element and back onto its middle, a fresh entry, and says it is there. */
async function freshHover(page: Page, element: Locator) {
  const box = (await element.boundingBox())!;
  await page.mouse.move(box.x + box.width + 400, box.y + box.height / 2);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 4 });
  const on = await element.evaluate((node, [x, y]) => node.contains(document.elementFromPoint(x, y)), [box.x + box.width / 2, box.y + box.height / 2] as const);
  expect(on, "the pointer is not on the item, so this proves nothing").toBe(true);
  await page.waitForTimeout(300);
}

function ratioOnFill(element: Locator, property: "color" | "outlineColor" = "color", textSelector: string | null = null): Promise<number> {
  return element.evaluate((node, [which, selector]) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const layers: number[][] = [];
    for (let at: Element | null = node; at; at = at.parentElement) layers.push(rgba(getComputedStyle(at).backgroundColor));
    let [r, g, b] = [255, 255, 255];
    for (const [lr, lg, lb, la = 1] of layers.reverse()) [r, g, b] = [lr * la + r * (1 - la), lg * la + g * (1 - la), lb * la + b * (1 - la)];
    const luminance = (rgb: number[]) => rgb.slice(0, 3).map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4))
      .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const target = selector ? node.querySelector(selector)! : node;
    const fore = luminance(rgba(getComputedStyle(target)[which as "color" | "outlineColor"]));
    const fill = luminance([r, g, b]);
    return (Math.max(fore, fill) + 0.05) / (Math.min(fore, fill) + 0.05);
  }, [property, textSelector] as const);
}

test.describe("the sidebar's rail (H14)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: each test sets its own widths."));

  test("the header's toggle collapses the sidebar to a rail and back, keeps focus, and is shown only where it acts", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await expect(toggle(page)).toHaveAccessibleName("Collapse sidebar");
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "true");
    const column = await page.evaluate(() => parseFloat(getComputedStyle(document.querySelector(".app-shell")!).getPropertyValue("--shell-sidebar-column")));
    expect(await widthOf(page), "expanded, the sidebar is not its column").toBe(column);
    await toggle(page).evaluate((button: HTMLElement) => { button.dataset.r1 = "yes"; button.focus(); });
    await page.keyboard.press("Enter");
    await expect(toggle(page), "the toggle does not say the sidebar is collapsed").toHaveAccessibleName("Expand sidebar");
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    expect(await page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.r1), "focus fell to BODY when the sidebar collapsed").toBe("yes");
    expect(await widthOf(page), "1280px: the collapsed sidebar is not the rail's width").toBe(await railWidth(page));
    const collapsed = await edges(page);
    expect(Math.abs(collapsed.mainLeft - collapsed.sidebarRight), `1280px: the workspace starts ${Math.round(collapsed.mainLeft - collapsed.sidebarRight)}px right of the rail`).toBeLessThanOrEqual(1);
    await toggle(page).click();
    await expect(toggle(page)).toHaveAccessibleName("Collapse sidebar");
    expect(await page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.r1), "focus left the toggle when the sidebar expanded").toBe("yes");
    expect(await widthOf(page), "1280px: the sidebar did not come back to its column").toBe(column);

    // Below 1101 there is a bar and a menu: a stored collapse changes nothing there.
    for (const [width, height] of [[1100, 800], [768, 1024], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
      await page.goto("/workspace/decision");
      const expanded = await sidebar(page).boundingBox();
      const hiddenLabels = async () => {
        if (await page.getByRole("button", { name: "Open workspace navigation" }).isVisible()) await page.getByRole("button", { name: "Open workspace navigation" }).click();
        return sidebar(page).evaluate((node) => Array.from(node.querySelectorAll(".shell-label"))
          .filter((label) => label.closest(".shell-item")?.getClientRects().length && getComputedStyle(label).display === "none").length);
      };
      const hiddenExpanded = await hiddenLabels();
      await page.evaluate((key) => window.localStorage.setItem(key, "1"), KEY);
      await page.reload();
      expect(await page.evaluate((key) => window.localStorage.getItem(key), KEY)).toBe("1");
      await expect(toggle(page), `${width}px: the bar shows the rail's toggle, which does nothing there`).toBeHidden();
      expect(await sidebar(page).boundingBox(), `${width}px: a stored collapse changed the bar`).toEqual(expanded);
      expect(await hiddenLabels(), `${width}px: the collapsed sidebar hid the menu's labels`).toBe(hiddenExpanded);
    }
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("collapsed, every item is named, its name is its tooltip's text and describes nothing, and no label shows; signed out, Sign in is named too", async ({ page }) => {
    await mockShell(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await ready(page);
    await collapse(page);
    const section = [LABEL.decision, ...STARRED.map((id) => LABEL[id])];
    const expected = expectedItems(section);
    const items = sidebar(page).locator("button, a[href], [role=button], [tabindex]:not([tabindex='-1'])").filter({ visible: true });
    await expect(items, `the rail draws ${await items.count()} items, not the ${expected.length} it lists`).toHaveCount(expected.length);
    for (const [index, name] of expected.entries()) {
      await expect(items.nth(index), `${name} has no accessible name in the rail, or is out of order`).toHaveAccessibleName(name);
      await expect(items.nth(index), `${name} is described by a tooltip that is not its name`).toHaveAccessibleDescription("");
    }
    const drawn = await sidebar(page).evaluate((node) => {
      const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      const shown: string[] = [];
      for (let text = walker.nextNode(); text; text = walker.nextNode()) {
        if (!text.textContent?.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(text);
        if (Array.from(range.getClientRects()).some((rect) => rect.width > 0)) shown.push(text.textContent.trim());
      }
      return { shown, sideways: node.scrollWidth - node.clientWidth };
    });
    expect(drawn.shown, "the rail draws text").toEqual([]);
    expect(drawn.sideways, "the rail scrolls sideways").toBeLessThanOrEqual(0);

    // Signed out, the foot's item is Sign in, named, with its tooltip.
    await page.route((url) => url.pathname === "/auth/session", (route) => route.fulfill({ json: { authenticated: false } }));
    await page.reload();
    const signIn = sidebar(page).getByRole("link", { name: "Sign in", exact: true });
    await expect(signIn, "signed out, the rail's Sign in has no name").toHaveAccessibleName("Sign in");
    await expect(signIn).toHaveAccessibleDescription("");
    await signIn.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(tooltip(page), "Sign in shows no tooltip in the rail").toHaveText("Sign in");
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("collapsed, each item shows its name to its right, by keyboard and when the pointer rests; expanded, and in the narrow menu, none", async ({ page }) => {
    await mockShell(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await ready(page);
    await collapse(page);
    const expected = expectedItems([LABEL.decision, ...STARRED.map((id) => LABEL[id])]);
    // By keyboard: each stop's tooltip says its name, 8px to its right. Reached by the keyboard, so
    // the toggle's focus is :focus-visible.
    await toggle(page).focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    for (const [index, name] of expected.entries()) {
      if (index) await page.keyboard.press("Tab");
      const at = await page.evaluate(() => {
        const active = document.activeElement as HTMLElement;
        const box = active.getBoundingClientRect();
        const tip = document.querySelector("[role=tooltip]")?.getBoundingClientRect();
        return { name: active.getAttribute("aria-label"), gap: tip ? Math.round(tip.left - box.right) : null };
      });
      expect(at.name, `Tab reached ${at.name}, not ${name}`).toBe(name);
      await expect(tooltip(page), `${name} shows no tooltip in the rail`).toHaveText(name);
      expect(at.gap === null ? null : Math.abs(at.gap - 8), `${name}'s tooltip is not 8px to its right`).toBeLessThanOrEqual(1);
    }
    // When the pointer rests on Home, a section row and Status, and gone when it leaves.
    await page.locator("main.workspace").click({ position: { x: 600, y: 400 } });
    for (const row of [sidebar(page).getByRole("button", { name: "Home", exact: true }), sectionRows(page).nth(2), page.locator(".shell-status")]) {
      const name = await row.getAttribute("aria-label");
      await freshHover(page, row);
      await expect(tooltip(page), `${name} shows no tooltip when the pointer rests on it`).toHaveText(name!);
      await page.mouse.move(800, 400);
      await expect(tooltip(page)).toHaveCount(0);
    }
    // Expanded, labels show and no tooltip repeats them.
    await toggle(page).click();
    const home = sidebar(page).getByRole("button", { name: "Home", exact: true });
    await freshHover(page, home);
    await expect(tooltip(page), "Home shows a tooltip beside its own label").toHaveCount(0);
    await home.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(tooltip(page), "Home shows a tooltip beside its own label").toHaveCount(0);
    // At 1024 a stored collapse is the menu, whose rows show their labels: no tooltip.
    await toggle(page).click();
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    const menuHome = sidebar(page).getByRole("button", { name: "Home", exact: true });
    await freshHover(page, menuHome);
    await expect(tooltip(page), "1024px: a menu row shows a tooltip beside its label").toHaveCount(0);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("a rail item's tooltip stays shut while its own popover, menu or panel is open, and one Escape closes one thing", async ({ page }) => {
    await mockShell(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await ready(page);
    await collapse(page);
    // Status: its tooltip by keyboard, then shut while its popover is open, even under a fresh hover.
    const status = page.locator(".shell-status");
    await status.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(tooltip(page)).toHaveText("Status");
    await page.keyboard.press("Enter");
    await expect(page.locator(".status-popover")).toBeVisible();
    await expect(tooltip(page), "Status's tooltip shows over its open popover").toHaveCount(0);
    await freshHover(page, status);
    await expect(tooltip(page), "Status's tooltip shows over its open popover").toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(page.locator(".status-popover")).toHaveCount(0);
    await expect(status).toBeFocused();

    // Account: the menu opened by ArrowDown, then a fresh hover on the row.
    const account = sidebar(page).getByRole("button", { name: "Account", exact: true });
    await account.focus();
    await page.keyboard.press("ArrowDown");
    await expect(page.locator(".menu-panel")).toBeVisible();
    await freshHover(page, account);
    await expect(tooltip(page), "Account's tooltip stayed over its open menu").toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(page.locator(".menu-panel")).toHaveCount(0);

    // Notifications: a fresh hover on the bell with its popover open.
    const bell = page.locator(".shell-notifications");
    await bell.click();
    await expect(page.locator(".notifications-popover")).toBeVisible();
    await freshHover(page, bell);
    await expect(tooltip(page), "Notifications' tooltip shows over its open popover").toHaveCount(0);
    await page.keyboard.press("Escape");

    // The walkthrough, opened by keyboard: the row's tooltip stays shut while the panel is open.
    const row = page.locator(".shell-walkthrough-row");
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("complementary", { name: "Walkthrough" })).toBeVisible();
    await freshHover(page, row);
    await expect(tooltip(page), "the Walkthrough tooltip covers the open walkthrough").toHaveCount(0);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("Recent in the rail expands the sidebar with its list open, keeping focus, by keyboard and by pointer", async ({ page }) => {
    await page.addInitScript(() => window.localStorage.setItem("ontology.recents", JSON.stringify([
      { kind: "dataset", id: "d1", label: "Pumps", href: "/workspace/data-media?dataset=d1" }])));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    const recent = sidebar(page).getByRole("button", { name: "Recent", exact: true });
    const list = sidebar(page).getByRole("navigation", { name: "Recent" });
    const column = await page.evaluate(() => parseFloat(getComputedStyle(document.querySelector(".app-shell")!).getPropertyValue("--shell-sidebar-column")));
    for (const how of ["keyboard", "pointer"] as const) {
      // Folded first, so only the rail's press can open it.
      if (await recent.getAttribute("aria-expanded") === "true") await recent.click();
      await expect(list).toHaveCount(0);
      await collapse(page);
      await expect(recent, "in the rail, Recent says it is expanded though its list cannot show").toHaveAttribute("aria-expanded", "false");
      await recent.evaluate((button: HTMLElement) => { button.dataset.recent = "yes"; });
      if (how === "keyboard") {
        await recent.focus();
        await page.keyboard.press("Enter");
      } else {
        await recent.click();
      }
      await expect(toggle(page), `${how}: Recent in the rail did not expand the sidebar`).toHaveAccessibleName("Collapse sidebar");
      expect(await widthOf(page)).toBe(column);
      await expect(recent, `${how}: Recent in the rail expanded the sidebar with its list folded`).toHaveAttribute("aria-expanded", "true");
      await expect(list).toBeVisible();
      expect(await page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.recent), `${how}: Recent lost focus as the sidebar expanded`).toBe("yes");
      expect(await page.evaluate((key) => window.localStorage.getItem(key), KEY), `${how}: the expanded sidebar was not kept`).toBe("0");
    }
  });

  test("the map follows the rail: collapsing asks for the tiles of the strip it opens", async ({ page }) => {
    const tiles: string[] = [];
    const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");
    await page.route(/tile\.openstreetmap\.org/, (route) => { tiles.push(route.request().url()); return route.fulfill({ contentType: "image/png", body: png }); });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/workspace/map");
    await expect(page.locator(".leaflet-operational-map")).toBeVisible();
    await expect.poll(() => tiles.length).toBeGreaterThan(0);
    await page.waitForTimeout(800);
    const before = tiles.length;
    await collapse(page);
    await expect.poll(() => tiles.length, { message: "collapsing widened the map and asked for none of the tiles it now shows: Leaflet kept its old size" })
      .toBeGreaterThan(before);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("the popovers, the walkthrough and the notices follow the rail's column", async ({ page }) => {
    await mockShell(page);
    await page.route((url) => url.pathname === "/ui-state/walkthrough", (route) => route.fulfill({ json: { scenario_id: "x", project_id: "default", title: "Walk", current_step: null, steps: [] } }));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await ready(page);
    await collapse(page);
    const rail = await railWidth(page);
    for (const [row, panel, edge] of [[".shell-status", ".status-popover", "bottom"], [".shell-notifications", ".notifications-popover", "top"]] as const) {
      await page.locator(row).click();
      await expect(page.locator(panel)).toBeVisible();
      await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
      const placed = () => page.evaluate(([r, p, e]) => {
        const a = document.querySelector(r)!.getBoundingClientRect();
        const b = document.querySelector(p)!.getBoundingClientRect();
        return [Math.round(b.left - a.right), Math.round(b[e as "top" | "bottom"] - a[e as "top" | "bottom"])];
      }, [row, panel, edge] as const);
      await expect.poll(placed, { message: `collapsed: ${panel} is not 8px beside its rail row, level with its ${edge}` }).toEqual([8, 0]);
      expect(serious(await new AxeBuilder({ page }).include(panel).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()), `collapsed: axe on ${panel}`).toEqual([]);
      await page.keyboard.press("Escape");
    }
    // The walkthrough beside the rail, docked, and over the app below 1680.
    for (const [width, height] of [[1920, 1080], [1280, 800], [1101, 800]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await page.locator(".shell-walkthrough-row").click();
      const at = await page.evaluate(() => {
        const aside = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
        const main = document.querySelector("main.workspace") as HTMLElement;
        return [Math.round(aside.left), Math.round(aside.width), Math.round(main.getBoundingClientRect().left), main.inert];
      });
      expect(at, `${width}px collapsed: the walkthrough is not beside the rail`).toEqual(width >= 1680 ? [rail, 450, rail + 450, false] : [rail, 450, rail, true]);
    }
    // A builder's notice, the walkthrough closed: centred over the workspace beside the rail.
    for (const [width, height] of [[1280, 800], [1920, 1080]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/workshop");
      const draft = page.getByRole("button", { name: "Create draft" });
      await expect(draft.or(page.locator(".visual-builder-panes .pane-host")).first()).toBeVisible();
      if (await draft.isVisible()) await draft.click();
      await expect(page.locator(".operation-message")).toBeVisible();
      const closed = await page.evaluate(() => {
        const box = document.querySelector(".operation-message")!.getBoundingClientRect();
        const main = document.querySelector("main.workspace")!.getBoundingClientRect();
        return [Math.round(box.left + box.width / 2), Math.round(main.left + main.width / 2)];
      });
      expect(Math.abs(closed[0] - closed[1]), `${width}px collapsed: the notice is centred at ${closed[0]}, not over the workspace at ${closed[1]}`).toBeLessThanOrEqual(2);
      await page.locator(".shell-walkthrough-row").click();
      const open = await page.evaluate(() => {
        const box = document.querySelector(".operation-message")!.getBoundingClientRect();
        const cover = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
        return [Math.round(box.left + box.width / 2), Math.round((cover.right + window.innerWidth) / 2)];
      });
      expect(Math.abs(open[0] - open[1]), `${width}px collapsed: the notice is centred at ${open[0]}, not over what the panel leaves at ${open[1]}`).toBeLessThanOrEqual(2);
    }
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("collapsed is this browser's: read before the first paint, kept across a reload and a move, costing no request, and nothing but '1' collapses it", async ({ page, browser }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    // The sidebar's first width, read in the commit that draws it, and every width after.
    await page.addInitScript(() => {
      const seen: number[] = [];
      (window as unknown as { railWidths: number[] }).railWidths = seen;
      new MutationObserver((_, observer) => {
        const node = document.querySelector(".sidebar");
        if (!node) return;
        seen.push(node.getBoundingClientRect().width);
        observer.disconnect();
        new ResizeObserver((entries) => entries.forEach((entry) => seen.push(entry.target.getBoundingClientRect().width))).observe(node);
      }).observe(document, { childList: true, subtree: true });
    });
    await page.goto("/workspace/decision");
    await expect(toggle(page)).toHaveAccessibleName("Collapse sidebar");
    // What the page asks for on load has landed, so only the toggle's own requests are counted.
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    let sent = 0;
    const count = () => { sent += 1; };
    page.on("request", count);
    await collapse(page);
    await toggle(page).click();
    await toggle(page).click();
    await page.waitForTimeout(300);
    page.off("request", count);
    expect(sent, `toggling the rail sent ${sent} request(s)`).toBe(0);
    const rail = await railWidth(page);
    await page.reload();
    await expect(toggle(page), "the sidebar opened expanded after a reload").toHaveAccessibleName("Expand sidebar");
    const widths = await page.evaluate(() => (window as unknown as { railWidths: number[] }).railWidths);
    expect(widths.length, "the sidebar's width was never read").toBeGreaterThan(0);
    expect(widths.every((width) => width === rail), `the sidebar drew ${widths.join(", ")}px: the state was read after the first paint`).toBe(true);
    await page.locator(".sidebar").getByRole("button", { name: "Home", exact: true }).click();
    await expect(page).toHaveURL(/\/workspace(\/home)?$/);
    expect(await widthOf(page), "a move lost the rail").toBe(rail);
    expect(await page.evaluate((key) => window.localStorage.getItem(key), KEY)).toBe("1");

    // A fresh browser, and only "1" collapses it.
    const origin = new URL(page.url()).origin;
    for (const [value, collapsed] of [[null, false], ["yes", false], ["true", false], ["1", true]] as const) {
      const context = await browser.newContext({ baseURL: origin, viewport: { width: 1280, height: 800 },
        storageState: value === null ? undefined : { cookies: [], origins: [{ origin, localStorage: [{ name: KEY, value }] }] } });
      try {
        const other = await context.newPage();
        await other.goto("/workspace/decision");
        await expect(toggle(other), `a stored ${JSON.stringify(value)} ${collapsed ? "did not collapse" : "collapsed"} the sidebar`)
          .toHaveAccessibleName(collapsed ? "Expand sidebar" : "Collapse sidebar");
      } finally {
        await context.close();
      }
    }
    // Storage that throws: the shell renders expanded, the toggle collapses the page, and a reload is expanded again.
    const blocked = await browser.newContext({ baseURL: origin, viewport: { width: 1280, height: 800 } });
    try {
      const other = await blocked.newPage();
      await other.addInitScript(() => {
        Object.defineProperty(window, "localStorage", { get() { throw new DOMException("blocked", "SecurityError"); } });
      });
      await other.goto("/workspace/decision");
      await expect(toggle(other), "with storage throwing the shell did not render").toHaveAccessibleName("Collapse sidebar");
      await toggle(other).click();
      await expect(toggle(other)).toHaveAccessibleName("Expand sidebar");
      await other.reload();
      await expect(toggle(other)).toHaveAccessibleName("Collapse sidebar");
    } finally {
      await blocked.close();
    }
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("a width that hides what holds focus gives it to the toggle shown there; a focused row stays focused", async ({ page }) => {
    await page.addInitScript(() => window.localStorage.setItem("ontology.recents", JSON.stringify([
      { kind: "dataset", id: "d1", label: "Pumps", href: "/workspace/data-media?dataset=d1" }])));
    await page.setViewportSize({ width: 1000, height: 800 });
    await page.goto("/workspace/decision");
    await page.evaluate((key) => window.localStorage.setItem(key, "1"), KEY);
    await page.reload();
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    const recent = sidebar(page).getByRole("link", { name: /Pumps/ });
    await recent.focus();
    await expect(recent).toBeFocused();
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName),
      { message: "1280px: the rail hid the focused recent and focus fell to BODY" }).toBe("Expand sidebar");

    await page.setViewportSize({ width: 1000, height: 800 });
    // The menu opened above still reads as open.
    const opener = page.getByRole("button", { name: /workspace navigation$/ });
    if (await opener.getAttribute("aria-expanded") !== "true") await opener.click();
    const home = sidebar(page).getByRole("button", { name: "Home", exact: true });
    await home.evaluate((button: HTMLElement) => { button.dataset.r7 = "yes"; button.focus(); });
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.waitForTimeout(200);
    expect(await page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.r7), "1280px: Home lost focus when the rail's tooltips switched on").toBe("yes");

    await toggle(page).click();
    await toggle(page).focus();
    await page.setViewportSize({ width: 1000, height: 800 });
    await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName),
      { message: "1000px: the bar hid the rail's toggle and focus fell to BODY" }).toMatch(/workspace navigation$/);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("the rail reads on its fills and in forced colours: icons centred, the dot on the bell, rings and tooltips readable, axe-clean", async ({ page }) => {
    await mockShell(page);
    for (const [width, height] of [[1280, 800], [1920, 1080]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/decision");
      await ready(page);
      if (await toggle(page).getAttribute("aria-expanded") === "true") await collapse(page);
      const look = await sidebar(page).evaluate((node) => {
        const rows = Array.from(node.querySelectorAll<HTMLElement>(".shell-item")).filter((row) => row.getClientRects().length);
        const offCentre = rows.map((row) => {
          const box = row.getBoundingClientRect();
          const svg = row.querySelector("svg")?.getBoundingClientRect();
          return { name: row.getAttribute("aria-label"), height: Math.round(box.height),
                   off: svg ? Math.abs(svg.left + svg.width / 2 - (box.left + box.width / 2)) : 0 };
        });
        const bell = node.querySelector(".shell-notifications svg")!.getBoundingClientRect();
        const dot = node.querySelector(".shell-unread")!.getBoundingClientRect();
        const row = node.querySelector(".shell-notifications")!.getBoundingClientRect();
        const tools = node.querySelector(".shell-tools > :last-child")!.getBoundingClientRect();
        const section = node.querySelector(".shell-section")!.getBoundingClientRect();
        return { offCentre, sideways: node.scrollWidth - node.clientWidth,
                 dot: dot.left >= bell.left + bell.width / 2 && dot.top <= bell.top + bell.height / 2 && dot.left >= row.left && dot.right <= row.right,
                 gap: Math.round(section.top - tools.bottom) };
      });
      expect(look.sideways, `${width}px: the rail scrolls sideways by ${look.sideways}px`).toBeLessThanOrEqual(0);
      for (const row of look.offCentre) {
        expect.soft(row.off, `${width}px: ${row.name}'s icon is off its rail row's centre`).toBeLessThanOrEqual(1);
        expect.soft(row.height, `${width}px: ${row.name} is ${row.height}px tall`).toBe(32);
      }
      expect(look.dot, `${width}px: the unread dot is not over the bell's top right corner`).toBe(true);
      expect(Math.abs(look.gap - 21), `${width}px: the tools and the section are ${look.gap}px apart, not 21`).toBeLessThanOrEqual(1);
      const home = sidebar(page).getByRole("button", { name: "Home", exact: true });
      expect(await ratioOnFill(home, "color", "svg"), `${width}px: Home's icon is under 3:1 on the rail`).toBeGreaterThanOrEqual(3);
      await home.focus();
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Tab");
      await home.hover();
      const ring = await home.evaluate((node) => ({ style: getComputedStyle(node).outlineStyle, width: parseFloat(getComputedStyle(node).outlineWidth), focused: node.matches(":focus-visible") }));
      expect(ring.focused && ring.style === "solid" && ring.width >= 2, `${width}px: a rail row reached by Tab draws no ring: ${JSON.stringify(ring)}`).toBe(true);
      expect(await ratioOnFill(home, "outlineColor"), `${width}px: the ring on a hovered rail row is under 3:1`).toBeGreaterThanOrEqual(3);
      await expect(tooltip(page)).toHaveText("Home");
      expect(await ratioOnFill(tooltip(page)), `${width}px: the tooltip's text is under 4.5:1`).toBeGreaterThanOrEqual(4.5);
      expect(serious(await new AxeBuilder({ page }).include(".sidebar").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()), `${width}px: axe on the rail`).toEqual([]);
    }
    await page.emulateMedia({ forcedColors: "active" });
    const current = page.locator('.shell-section .shell-item[aria-current="page"]');
    await current.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(current).toBeFocused();
    const marks = await sidebar(page).evaluate((node) => {
      const probe = document.createElement("div");
      probe.style.cssText = "forced-color-adjust:none;background:Highlight;color:HighlightText;position:fixed;left:-99px";
      document.body.append(probe);
      const highlight = getComputedStyle(probe).backgroundColor;
      const highlightText = getComputedStyle(probe).color;
      probe.remove();
      const current = node.querySelector<HTMLElement>('.shell-section .shell-item[aria-current="page"]')!;
      const other = node.querySelector<HTMLElement>('.shell-section .shell-item:not([aria-current])')!;
      const toggleButton = node.querySelector<HTMLElement>(".shell-collapse")!;
      return { highlight, highlightText, ring: getComputedStyle(current).outlineColor,
               current: getComputedStyle(current).backgroundColor, other: getComputedStyle(other).backgroundColor,
               edge: parseFloat(getComputedStyle(toggleButton).borderTopWidth), style: getComputedStyle(toggleButton).borderTopStyle };
    });
    await page.emulateMedia({ forcedColors: "none" });
    expect(marks.current, "with forced colours the current app is not marked in the rail").toBe(marks.highlight);
    expect(marks.other, "with forced colours every rail row is highlighted").not.toBe(marks.highlight);
    expect(marks.ring, "with forced colours the ring on the current rail row is not the highlight's text").toBe(marks.highlightText);
    expect(marks.edge >= 1 && marks.style !== "none", `with forced colours the toggle has no edge: ${JSON.stringify(marks)}`).toBe(true);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });

  test("a refused sign-out in the rail stands beside it, readable, over no rail item, under the popovers and the Account menu", async ({ page }) => {
    const many = Array.from({ length: 14 }, (_, i) => ({ id: `n${i}`, project_id: "default", recipient: "workspace", severity: "info",
      title: `Notice ${i}`, source: "ops", status: "UNREAD", payload: {}, subject_type: null, subject_id: null, created_at: 1_790_000_000 + i,
      acknowledged_at: null, app_url: null, can_acknowledge: true }));
    await page.route((url) => url.pathname === "/ops/inbox", (route) => {
      const limit = Number(new URL(route.request().url()).searchParams.get("limit") || 50);
      return route.fulfill({ json: { count: Math.min(limit, many.length), limit, total: many.length, unacknowledged: many.length, notifications: many.slice(0, limit) } });
    });
    const oidc = { authenticated: true, principal_id: "u-1", display_name: "Ada Lovelace", email: "ada@example.test", roles: ["viewer"], permissions: [], auth_mode: "oidc" };
    await page.route((url) => url.pathname === "/auth/session", (route) => route.fulfill({ json: oidc }));
    await page.route((url) => url.pathname === "/auth/logout", (route) => route.fulfill({ status: 500, json: { detail: "held back" } }));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await collapse(page);
    await sidebar(page).getByRole("button", { name: "Account", exact: true }).click();
    await page.locator(".menu-panel").getByRole("button", { name: "Sign out", exact: true }).click();
    const failure = page.locator(".account-failure");
    await expect(failure).toBeVisible();
    const rail = await railWidth(page);
    const at = await failure.evaluate((node) => {
      const box = node.getBoundingClientRect();
      const items = Array.from(document.querySelectorAll<HTMLElement>(".sidebar .shell-item, .sidebar .shell-collapse")).filter((item) => item.getClientRects().length);
      const over = items.filter((item) => { const b = item.getBoundingClientRect(); return b.right > box.left && b.left < box.right && b.bottom > box.top && b.top < box.bottom; });
      return { left: box.left, width: box.width, onScreen: box.right <= window.innerWidth && box.bottom <= window.innerHeight && box.top >= 0, over: over.length };
    });
    expect(at.left >= rail + 7 && at.width >= 200 && at.onScreen && at.over === 0,
      `collapsed: a refused sign-out's alert is ${Math.round(at.width)}px wide at ${Math.round(at.left)}, or covers a rail item`).toBe(true);
    // Whatever opens over the foot is drawn over the alert: each one's last item is where it is drawn.
    const reachable = (locator: Locator) => locator.evaluate((node) => {
      const box = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
    });
    await page.locator(".shell-notifications").click();
    const viewAll = page.locator(".notifications-popover").getByRole("link", { name: /View all/ });
    await expect(viewAll).toBeVisible();
    expect(await reachable(viewAll), "collapsed: the refused sign-out's alert is drawn over the Notifications popover").toBe(true);
    await page.keyboard.press("Escape");
    await sidebar(page).getByRole("button", { name: "Account", exact: true }).click();
    const lastItem = page.locator(".menu-panel").getByRole("button", { name: "Sign out of all sessions", exact: true });
    await expect(lastItem).toBeVisible();
    expect(await reachable(lastItem), "collapsed: the refused sign-out's alert is drawn over the Account menu").toBe(true);
    await page.evaluate((key) => window.localStorage.removeItem(key), KEY);
  });
});
