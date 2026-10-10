import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Locator, type Page, type Route } from "@playwright/test";

/**
 * Favorites (GOAL_HOME H13): starred in the launcher, kept by the server for the signed-in principal
 * (`/ui-state/favorites`, H13a), pinned to the sidebar's APPLICATIONS section and to Home. Asked once
 * per page load into one store; a star is confirmed by the server's answer, one write at a time. Each
 * claim was run once failing with the part it defends taken away. Most tests mock the endpoint; the
 * reload and second-browser test uses the real server and clears what it stars, even after a timeout.
 */

const registry = JSON.parse(readFileSync(new URL("../src/apps.json", import.meta.url), "utf-8")) as {
  apps: Array<{ id: string; label: string }>; default_apps: string[];
};
const LABEL = Object.fromEntries(registry.apps.map((app) => [app.id, app.label]));
const DEFAULTS = registry.default_apps.filter((id) => id !== "ontology").map((id) => LABEL[id]);
const PATH = "/ui-state/favorites";
const isFavorites = (url: URL) => url.pathname === PATH;
const entry = (id: string) => ({ kind: "app", id, app_url: `/workspace/${id}` });

type Write = { kind: string; id: string; starred: boolean };
/** A stand-in for the favorites endpoint: the list it holds, answers held or failed on request, and every request counted. */
function mockFavorites(page: Page, initial: string[]) {
  const state = {
    list: [...initial], gets: 0, puts: [] as Write[], body: null as unknown,
    holdGet: false, heldGets: [] as Array<() => Promise<void>>, failGet: 0,
    holdPut: false, heldPuts: [] as Array<() => Promise<void>>, failPut: 0, abortPut: false,
  };
  const handler = async (route: Route) => {
    const request = route.request();
    if (request.method() === "GET") {
      state.gets += 1;
      const reply = () => (state.failGet
        ? route.fulfill({ status: state.failGet, json: { detail: "down" } })
        : route.fulfill({ json: state.body ?? { count: state.list.length, favorites: state.list.map(entry) } }));
      if (state.holdGet) state.heldGets.push(reply); else await reply();
      return;
    }
    const body = request.postDataJSON() as Write;
    state.puts.push(body);
    const reply = async () => {
      if (state.abortPut) { await route.abort(); return; }
      if (state.failPut) { await route.fulfill({ status: state.failPut, json: { detail: "down" } }); return; }
      state.list = body.starred ? (state.list.includes(body.id) ? state.list : [...state.list, body.id]) : state.list.filter((id) => id !== body.id);
      await route.fulfill({ json: { count: state.list.length, favorites: state.list.map(entry) } });
    };
    if (state.holdPut) state.heldPuts.push(reply); else await reply();
  };
  void page.route(isFavorites, handler);
  return state;
}

/** Unstars every favorite the real server lists for this browser's principal. */
async function clear(request: APIRequestContext) {
  const page = await (await request.get(PATH)).json() as { favorites?: Array<{ kind: string; id: string }> };
  for (const favorite of page.favorites ?? []) await request.put(PATH, { data: { kind: favorite.kind, id: favorite.id, starred: false } });
}

const sectionRows = (page: Page) => page.locator(".shell-section .shell-item");
const sectionNames = (page: Page) => sectionRows(page).evaluateAll((rows) => rows.map((row) => (row.textContent || "").trim()));
const appsRow = (page: Page) => page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true });
const launcher = (page: Page) => page.getByRole("dialog", { name: "Applications" });
const star = (page: Page) => launcher(page).getByRole("button", { name: "Favorite" });
const said = (page: Page) => launcher(page).locator(".favorite-star [role=status]");
const alerted = (page: Page) => launcher(page).locator(".favorite-star [role=alert]");
const homeFavorites = (page: Page) => page.locator("main.workspace").getByRole("list", { name: "Favorites" }).getByRole("link");
const focused = (page: Page) => page.evaluate(() => {
  const active = document.activeElement as HTMLElement | null;
  if (!active || active === document.body) return "BODY";
  return active.getAttribute("aria-label") || active.textContent?.trim() || active.tagName;
});
const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
const settle = (page: Page) => page.waitForTimeout(300);
const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
  scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);

async function openLauncher(page: Page, app?: string) {
  await appsRow(page).click();
  await expect(launcher(page)).toBeVisible();
  if (app) {
    await launcher(page).getByRole("option", { name: LABEL[app] }).click();
    await expect(launcher(page).getByRole("heading", { name: LABEL[app], level: 2 })).toBeVisible();
  }
}

async function goHome(page: Page) {
  await page.locator(".sidebar").getByRole("button", { name: "Home", exact: true }).click();
  await expect(page).toHaveURL(/\/workspace(\/home)?$/);
}

// The contrast of an element's text on the fills blended up from it.
function ratioOnFill(element: Locator, property: "color" | "outlineColor" = "color"): Promise<number> {
  return element.evaluate((node, which) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const layers: number[][] = [];
    for (let at: Element | null = node; at; at = at.parentElement) layers.push(rgba(getComputedStyle(at).backgroundColor));
    let [r, g, b] = [255, 255, 255];
    for (const [lr, lg, lb, la = 1] of layers.reverse()) [r, g, b] = [lr * la + r * (1 - la), lg * la + g * (1 - la), lb * la + b * (1 - la)];
    const luminance = (rgb: number[]) => rgb.slice(0, 3).map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4))
      .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const text = luminance(rgba(getComputedStyle(node)[which as "color" | "outlineColor"]));
    const fill = luminance([r, g, b]);
    return (Math.max(text, fill) + 0.05) / (Math.min(text, fill) + 0.05);
  }, property);
}

test.describe("favorites (H13)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: each test sets its own widths."));

  test("favorites are asked once per page load into one store, none on a move; the section, Home and the launcher read the one answer", async ({ page }) => {
    const server = mockFavorites(page, ["graph", "map"]);
    await page.goto("/workspace/decision");
    await expect(sectionRows(page)).toHaveCount(3);
    expect(server.gets, "the page asked for favorites more than once on load").toBe(1);
    await goHome(page);
    await expect(homeFavorites(page)).toHaveText([LABEL.graph, LABEL.map].map((label) => new RegExp(`^${label}`)));
    await settle(page);
    expect(server.gets, "Home asked for favorites again: 2 requests on one page load, or a move asked again").toBe(1);
    await page.goto("/workspace/decision");
    await expect(sectionRows(page)).toHaveCount(3);
    expect(server.gets, "a page load did not ask for favorites").toBe(2);
    await page.locator(".sidebar").getByRole("button", { name: LABEL.graph }).click();
    await expect(page).toHaveURL(/\/workspace\/graph$/);
    await openLauncher(page, "graph");
    await expect(star(page)).toHaveAttribute("aria-pressed", "true");
    await settle(page);
    expect(server.gets, "a move or opening the launcher asked for favorites again").toBe(2);
  });

  test("the section is the current app, then the favorite apps in the order starred, else the defaults; the current app alone until the answer, nothing on Home, and the answer takes nothing away", async ({ page }) => {
    const server = mockFavorites(page, ["graph", "ops", "ontology"]);
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page), { message: "the section is not the current app, then the favorite apps in the order starred, without Ontology Manager beside its own row" })
      .toEqual([LABEL.decision, LABEL.graph, LABEL.ops]);
    await page.goto("/workspace/ops");
    await expect.poll(() => sectionNames(page), { message: "the current favorite is not first, or is listed twice" }).toEqual([LABEL.ops, LABEL.graph]);
    await expect(sectionRows(page).first()).toHaveAttribute("aria-current", "page");
    server.list = [];
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page), { message: "with no favorite the section is not the current app and the defaults" }).toEqual([LABEL.decision, ...DEFAULTS]);
    server.list = ["graph"];
    await page.reload();
    await expect.poll(() => sectionNames(page), { message: "the section shows defaults beside favorites" }).toEqual([LABEL.decision, LABEL.graph]);
    server.failGet = 500;
    await page.reload();
    await expect.poll(() => sectionNames(page), { message: "a failed read did not leave the defaults" }).toEqual([LABEL.decision, ...DEFAULTS]);

    // Held: the current app alone, and the answer only adds rows below the one that holds focus.
    server.failGet = 0;
    server.list = ["graph", "ops"];
    server.holdGet = true;
    await page.goto("/workspace/ops");
    await expect.poll(() => server.heldGets.length).toBe(1);
    await expect.poll(() => sectionNames(page), { message: "the section drew rows before the favorites answered" }).toEqual([LABEL.ops]);
    await sectionRows(page).first().evaluate((row: HTMLElement) => { row.dataset.held = "yes"; row.focus(); });
    await server.heldGets.shift()!();
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.ops, LABEL.graph]);
    expect(await page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.held), "the answer put a row above the current app, or took the focused row away").toBe("yes");

    // On Home there is no current app: no section until the answer.
    await page.goto("/workspace");
    await expect.poll(() => server.heldGets.length).toBe(1);
    await expect(page.getByRole("navigation", { name: "Applications" }), "Home shows an Applications section with nothing in it").toHaveCount(0);
    await server.heldGets.shift()!();
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.graph, LABEL.ops]);
  });

  test("starring in the launcher is confirmed by the server, one write at a time, focus kept, said in lines there before they speak and kept to their own app; it pins to the sidebar and Home, and unstarring unpins", async ({ page }) => {
    const server = mockFavorites(page, []);
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, ...DEFAULTS]);
    await openLauncher(page, "graph");
    await expect(star(page)).toHaveAttribute("aria-pressed", "false");
    await expect(said(page), "the status line was not there before it spoke").toHaveText("");
    await expect(alerted(page)).toHaveText("");

    // Two presses in one task from idle send one write; in flight the star waits and keeps focus.
    const resting = await star(page).boundingBox();
    server.holdPut = true;
    await star(page).focus();
    await star(page).evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
    await expect.poll(() => server.puts.length, { message: "two presses sent two writes" }).toBe(1);
    expect(server.puts[0], "the star did not send its app").toEqual({ kind: "app", id: "graph", starred: true });
    await expect(star(page), "the star said pinned before the server answered").toHaveAttribute("aria-pressed", "false");
    await expect(star(page), "the star in flight does not say it is busy").toHaveAttribute("aria-busy", "true");
    await expect(star(page), "the star in flight does not say it is unavailable").toHaveAttribute("aria-disabled", "true");
    await expect(star(page), "focus fell to BODY while the star's write was in flight").toBeFocused();
    await settle(page);
    expect(server.puts, "two presses sent two writes").toHaveLength(1);
    server.holdPut = false;
    await server.heldPuts.shift()!();
    await expect(star(page), "the star did not take the server's answer").toHaveAttribute("aria-pressed", "true");
    await expect(said(page)).toHaveText(`${LABEL.graph} is pinned to the sidebar and Home.`);
    await expect(star(page)).toBeFocused();
    const spoken = await star(page).boundingBox();
    expect([spoken?.x, spoken?.y], "the star moved when its line spoke").toEqual([resting?.x, resting?.y]);
    await expect.poll(() => sectionNames(page), { message: "the sidebar did not gain the app the server pinned" }).toEqual([LABEL.decision, LABEL.graph]);

    // Another app's star starts with its own empty lines; while one write is in flight it waits, and says so.
    await launcher(page).getByRole("option", { name: LABEL.map }).click();
    await expect(star(page)).toHaveAttribute("aria-pressed", "false");
    await expect(said(page), "another app's star shows Platform Graph's words").toHaveText("");
    server.holdPut = true;
    await star(page).click();
    await expect.poll(() => server.puts.length).toBe(2);
    await launcher(page).getByRole("option", { name: LABEL.graph }).click();
    await expect(star(page), "another star could write while one was in flight").toHaveAttribute("aria-disabled", "true");
    const waiting = await star(page).evaluate((button) => ({ cursor: getComputedStyle(button).cursor, color: getComputedStyle(button).color }));
    expect(waiting, "a star waiting on another's write looks like one that can be pressed").toEqual({ cursor: "not-allowed", color: "rgb(171, 179, 191)" });
    await star(page).evaluate((button: HTMLButtonElement) => button.click());
    await settle(page);
    expect(server.puts, "another star could write while one was in flight").toHaveLength(2);
    server.holdPut = false;
    await server.heldPuts.shift()!();
    await expect(star(page)).not.toHaveAttribute("aria-disabled", "true");
    await expect(said(page), "a write answered after its star left spoke under another app").toHaveText("");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, LABEL.graph, LABEL.map]);

    // Ontology Manager has its own row: its star says it is pinned to Home only.
    await launcher(page).getByRole("option", { name: LABEL.ontology }).click();
    await star(page).click();
    await expect(said(page), "the star said Ontology Manager joined the sidebar section").toHaveText(`${LABEL.ontology} is pinned to Home; it has its own row in the sidebar.`);
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, LABEL.graph, LABEL.map]);
    await page.keyboard.press("Escape");
    await expect(appsRow(page)).toBeFocused();

    await goHome(page);
    await expect(homeFavorites(page), "Home does not list what was starred").toHaveText([LABEL.graph, LABEL.map, LABEL.ontology].map((label) => new RegExp(`^${label}`)));
    await openLauncher(page, "graph");
    await star(page).click();
    await expect(said(page)).toHaveText(`${LABEL.graph} is no longer pinned.`);
    await expect(star(page)).toHaveAttribute("aria-pressed", "false");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.map]);
  });

  test("a star answered after the launcher closed takes no focus away: the current app's row, the Applications row, or the favorite in its place takes it", async ({ page }) => {
    const server = mockFavorites(page, []);
    const at = () => page.evaluate(() => {
      const active = document.activeElement as HTMLElement | null;
      return !active || active === document.body ? "BODY" : (active.querySelector("span")?.textContent || active.textContent || "").trim();
    });
    // Pressed, closed, and focus taken into the section before the answer lands.
    async function starLate(app: string, focusOn: Locator) {
      await openLauncher(page, app);
      server.holdPut = true;
      await star(page).click();
      await expect.poll(() => server.heldPuts.length).toBe(1);
      await page.keyboard.press("Escape");
      await focusOn.focus();
      await expect(focusOn).toBeFocused();
      server.holdPut = false;
      await server.heldPuts.shift()!();
    }
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, ...DEFAULTS]);
    await starLate("graph", sectionRows(page).filter({ hasText: DEFAULTS[0] }));
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, LABEL.graph]);
    await expect.poll(at, { message: "a star's late answer took the focused section row away and focus fell to BODY" }).toBe(LABEL.decision);

    // On Home there is no current app: the Applications row takes it.
    await page.goto("/workspace");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.graph]);
    await starLate("graph", sectionRows(page).filter({ hasText: LABEL.graph }));
    await expect.poll(() => sectionNames(page)).toEqual(DEFAULTS);
    await expect.poll(at, { message: "on Home a star's late answer took the focused section row away and focus fell to BODY" }).toBe("Applications");

    // Home's Favorites: the favorite in its place takes it, or with the panel gone the last app above it.
    server.list = ["graph", "ops"];
    await page.reload();
    await expect(homeFavorites(page)).toHaveCount(2);
    await starLate("graph", homeFavorites(page).first());
    await expect(homeFavorites(page)).toHaveCount(1);
    await expect.poll(at, { message: "a star's late answer took the focused favorite away and focus fell to BODY" }).toBe(LABEL.ops);
    await starLate("ops", homeFavorites(page).first());
    await expect(homeFavorites(page)).toHaveCount(0);
    const lastApp = await page.locator(".home-apps li:last-child a span").textContent();
    await expect.poll(at, { message: "the last favorite's late unstar dropped focus to BODY" }).toBe(lastApp);
  });

  test("a refused or failed star or read says so and takes nothing away", async ({ page }) => {
    const server = mockFavorites(page, ["graph", "ops"]);
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, LABEL.graph, LABEL.ops]);
    await openLauncher(page, "ops");
    await expect(star(page)).toHaveAttribute("aria-pressed", "true");
    server.failPut = 500;
    await star(page).click();
    await expect(alerted(page), "a refused star said nothing").toHaveText(`${LABEL.ops} was not unpinned: 500 Internal Server Error: down.`);
    await expect(star(page), "a refused star changed the star").toHaveAttribute("aria-pressed", "true");
    await expect(star(page)).toBeFocused();
    await expect(said(page)).toHaveText("");
    expect(await sectionNames(page), "a refused star took the favorites away").toEqual([LABEL.decision, LABEL.graph, LABEL.ops]);
    server.failPut = 0;
    server.abortPut = true;
    await star(page).click();
    await expect(alerted(page)).toHaveText(`${LABEL.ops} was not unpinned: the backend could not be reached.`);
    server.abortPut = false;
    await page.keyboard.press("Escape");

    // Before the answer the launcher offers no star; its lines are there, empty.
    server.holdGet = true;
    await page.reload();
    await expect.poll(() => server.heldGets.length).toBe(1);
    await openLauncher(page, "graph");
    await expect(star(page), "a star was offered before the favorites answered").toHaveCount(0);
    await expect(said(page)).toHaveText("");
    await server.heldGets.shift()!();
    await expect(star(page)).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("Escape");
    server.holdGet = false;

    // A failed read: the defaults, a disabled star that says why, Home says so, and nothing is sent.
    server.failGet = 500;
    await page.reload();
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, ...DEFAULTS]);
    await openLauncher(page, "graph");
    const why = "Favorites could not be loaded: 500 Internal Server Error: down; reload the page to try again";
    await expect(star(page), "a star is offered though favorites could not be loaded").toHaveJSProperty("disabled", true);
    await expect(star(page), "the disabled star does not say why").toHaveAccessibleDescription(why);
    const sent = server.puts.length;
    await star(page).click({ force: true });
    await settle(page);
    expect(server.puts.length, "a star sent a write though favorites could not be loaded").toBe(sent);
    await page.keyboard.press("Escape");
    await goHome(page);
    await expect(page.locator("main.workspace").getByRole("alert").filter({ hasText: "Favorites could not be loaded" })).toHaveText(why);

    // An answer without a list is a failed read; entries that open nothing are dropped.
    server.failGet = 0;
    server.body = { favorites: "x" };
    await page.goto("/workspace/decision");
    await openLauncher(page, "graph");
    await expect(star(page), "an answer without a list was taken as favorites").toHaveAccessibleDescription("Favorites could not be loaded: the server sent no favorites; reload the page to try again");
    await page.keyboard.press("Escape");
    server.body = { count: 3, favorites: [{ kind: "dataset", id: "d1", app_url: "/workspace/data-media?dataset=d1" }, { kind: "app", id: "nope", app_url: "/workspace/nope" }, entry("graph")] };
    await page.reload();
    await expect.poll(() => sectionNames(page), { message: "a misshapen answer drew a favorite that opens nothing" }).toEqual([LABEL.decision, LABEL.graph]);
  });

  test("Home's Favorites lists every favorite in the order starred, after Apps, as links that open in this page; nothing when there are none", async ({ page, context }) => {
    // Starred in an order the alphabet would not give.
    const server = mockFavorites(page, ["graph", "ops"]);
    await page.goto("/workspace");
    await expect(homeFavorites(page)).toHaveCount(2);
    const panels = await page.locator("main.workspace h2").allTextContents();
    expect(panels.at(-1), "Home's Favorites is not last, after Apps, so its arrival moves what is under it").toBe("Favorites");
    expect(await homeFavorites(page).evaluateAll((links) => links.map((link) => Array.from(link.children).map((part) => part.textContent))),
      "Home's favorites are not in the order starred, each an app").toEqual([[LABEL.graph, "App"], [LABEL.ops, "App"]]);
    await keep(page);
    const popup = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await homeFavorites(page).nth(1).click({ modifiers: ["Control"] });
    const opened = await popup;
    expect(opened, "a modified click on a favorite opened no new tab").not.toBeNull();
    await opened!.close();
    await homeFavorites(page).first().click();
    await expect(page).toHaveURL(/\/workspace\/graph$/);
    expect(await kept(page), "a favorite reloaded the page").toBe(true);
    // At 375 the section folds away; Home's Favorites still shows.
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/workspace");
    await expect(homeFavorites(page), "375px: Home's Favorites is gone").toHaveCount(2);
    server.list = [];
    await page.reload();
    await expect(page.locator("main.workspace").getByRole("heading", { name: "Apps" })).toBeVisible();
    await settle(page);
    await expect(page.locator("main.workspace").getByRole("heading", { name: "Favorites" }), "Home shows Favorites with nothing behind it").toHaveCount(0);
  });

  test("the star reads on its fill and in forced colours, and the open launcher is axe-clean with it", async ({ page }) => {
    mockFavorites(page, ["graph"]);
    for (const [width, height] of [[1280, 800], [1920, 1080]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/decision");
      await expect(sectionRows(page)).toHaveCount(2);
      await openLauncher(page, "graph");
      expect(await ratioOnFill(star(page)), `${width}px: Favorite's text is under 4.5:1 on the launcher`).toBeGreaterThanOrEqual(4.5);
      await star(page).hover();
      expect(await ratioOnFill(star(page)), `${width}px: Favorite's text is under 4.5:1 on its hover`).toBeGreaterThanOrEqual(4.5);
      await launcher(page).getByRole("link", { name: `Open ${LABEL.graph}` }).focus();
      await page.keyboard.press("Tab");
      await expect(star(page), `${width}px: Tab from Open does not reach Favorite`).toBeFocused();
      expect(await ratioOnFill(star(page), "outlineColor"), `${width}px: the ring on Favorite is under 3:1`).toBeGreaterThanOrEqual(3);
      expect(serious(await new AxeBuilder({ page }).include(".dialog.launcher").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
        `${width}px: axe, on the launcher with Favorite`).toEqual([]);
      await page.keyboard.press("Escape");
    }
    await page.emulateMedia({ forcedColors: "active" });
    await openLauncher(page, "graph");
    const shape = async () => star(page).evaluate((button) => ({
      fill: getComputedStyle(button.querySelector("svg")!).fill,
      edge: parseFloat(getComputedStyle(button).borderTopWidth), style: getComputedStyle(button).borderTopStyle,
    }));
    const pinned = await shape();
    await launcher(page).getByRole("option", { name: LABEL.map }).click();
    const unpinned = await shape();
    expect(pinned.fill !== "none" && unpinned.fill === "none", `with forced colours a pinned star looks like one that is not: ${JSON.stringify([pinned, unpinned])}`).toBe(true);
    expect(unpinned.edge >= 1 && unpinned.style !== "none", `with forced colours the star has no edge: ${JSON.stringify(unpinned)}`).toBe(true);
    await page.emulateMedia({ forcedColors: "none" });
  });
});

test.describe("favorites on the server (H13)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: it writes the shared database."));
  // The request fixture outlives a page torn down by a timeout, so what this stars is always cleared.
  test.afterEach(async ({ request }) => { await clear(request); });

  test("a favorite survives a reload and a second browser", async ({ page, browser, request }) => {
    await clear(request);
    await page.goto("/workspace/decision");
    await expect.poll(() => sectionNames(page)).toEqual([LABEL.decision, ...DEFAULTS]);
    await openLauncher(page, "graph");
    await star(page).click();
    await expect(said(page)).toHaveText(`${LABEL.graph} is pinned to the sidebar and Home.`);
    await page.keyboard.press("Escape");

    await page.reload();
    await expect.poll(() => sectionNames(page), { message: "the favorite did not survive a reload" }).toEqual([LABEL.decision, LABEL.graph]);
    await openLauncher(page, "graph");
    await expect(star(page)).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("Escape");

    // A second browser: the same local principal, with no storage and no cookies of this one.
    const second = await browser.newContext({ baseURL: test.info().project.use.baseURL, viewport: { width: 1280, height: 800 } });
    try {
      const other = await second.newPage();
      await other.goto("/workspace/decision");
      await expect.poll(() => sectionNames(other), { message: "a second browser did not see the favorite" }).toEqual([LABEL.decision, LABEL.graph]);
      await goHome(other);
      await expect(homeFavorites(other)).toHaveText([new RegExp(`^${LABEL.graph}`)]);
      await openLauncher(other, "graph");
      await star(other).click();
      await expect(said(other)).toHaveText(`${LABEL.graph} is no longer pinned.`);
    } finally {
      await second.close();
    }
    await page.reload();
    await expect.poll(() => sectionNames(page), { message: "an unstar in the second browser did not reach this one on reload" }).toEqual([LABEL.decision, ...DEFAULTS]);
  });
});
