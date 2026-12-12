import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page, type Route } from "@playwright/test";

/**
 * AIP Assist (GOAL_HOME H15): the sidebar's foot row opens a dialog that says where its answers come from,
 * keyword matching over local metadata with no language model, before anything is asked; Find sends the
 * keywords once to search (`GET /search`, H2a), and each match is a link to its `app_url`, opened in this
 * page. Kind words narrow the kinds asked for. Each claim was run once failing with the part it defends
 * taken away. Most tests stand in for search; the last uses the real server.
 */

const SOURCE = "Answers come from keyword matching over local metadata; no language model is used";
const ROUTED = ["dataset", "pipeline_graph", "workshop", "aip_logic", "investigation_graph", "entity_resolution", "object", "object_type"];
const isSearch = (url: URL) => url.pathname === "/search";
const row = (kind: string, id: string, title: string, href: string) => ({ kind, id, title, app_url: href, project_id: "default" });

/** A stand-in for search: the answer it gives, held, refused or aborted on request, and every ask kept. */
function fakeSearch(page: Page) {
  const state = {
    asks: [] as Array<{ q: string; kinds: string[]; limit: string }>,
    answer: { count: 0, total: 0, counts: {}, results: [] } as unknown,
    hold: false, held: [] as Array<() => Promise<void>>, fail: 0, abort: false,
  };
  const handler = async (route: Route) => {
    const url = new URL(route.request().url());
    state.asks.push({ q: url.searchParams.get("q") || "", kinds: url.searchParams.getAll("kind"), limit: url.searchParams.get("limit") || "" });
    const body = JSON.stringify(state.answer);
    const reply = async () => {
      if (state.abort) { await route.abort(); return; }
      if (state.fail) { await route.fulfill({ status: state.fail, contentType: "application/json", body: JSON.stringify({ detail: "down" }) }); return; }
      await route.fulfill({ contentType: "application/json", body });
    };
    if (state.hold) state.held.push(reply); else await reply();
  };
  void page.route(isSearch, handler);
  return state;
}

const assistRow = (page: Page) => page.locator(".shell-assist-row");
const dialog = (page: Page) => page.getByRole("dialog", { name: "AIP Assist" });
const field = (page: Page) => dialog(page).getByRole("textbox", { name: "AIP Assist keywords" });
const note = (page: Page) => dialog(page).locator(".assist-said");
const alertLine = (page: Page) => dialog(page).locator(".assist-alert");
const matches = (page: Page) => dialog(page).getByRole("list", { name: "Matches" }).getByRole("link");
const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
  scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);

async function openAssist(page: Page) {
  await assistRow(page).click();
  await expect(field(page)).toBeFocused();
}

async function find(page: Page, text: string) {
  await field(page).fill(text);
  await field(page).press("Enter");
}

function ratioOnFill(element: Locator, property: "color" | "outlineColor" = "color"): Promise<number> {
  return element.evaluate((node, which) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const layers: number[][] = [];
    for (let at: Element | null = node; at; at = at.parentElement) layers.push(rgba(getComputedStyle(at).backgroundColor));
    let [r, g, b] = [255, 255, 255];
    for (const [lr, lg, lb, la = 1] of layers.reverse()) [r, g, b] = [lr * la + r * (1 - la), lg * la + g * (1 - la), lb * la + b * (1 - la)];
    const luminance = (rgb: number[]) => rgb.slice(0, 3).map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4))
      .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const fore = luminance(rgba(getComputedStyle(node)[which as "color" | "outlineColor"]));
    const fill = luminance([r, g, b]);
    return (Math.max(fore, fill) + 0.05) / (Math.min(fore, fill) + 0.05);
  }, property);
}

test.describe("AIP Assist (H15)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: each test sets its own widths."));

  test("nothing is asked or loaded until AIP Assist opens; opening loads its code once and asks nothing; each Find sends one request and typing sends none", async ({ page }) => {
    const search = fakeSearch(page);
    const chunks: string[] = [];
    page.on("request", (request) => { if (/\/assets\/Assist-[\w-]+\.js$/.test(request.url())) chunks.push(request.url()); });
    await page.setViewportSize({ width: 1280, height: 800 });
    for (const path of ["/workspace", "/workspace/decision", "/workspace/ops"]) {
      await page.goto(path);
      await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
      expect(search.asks.length, `${path} asked search before AIP Assist was opened`).toBe(0);
      expect(chunks.length, `${path} loaded AIP Assist's code before it was opened`).toBe(0);
    }
    await openAssist(page);
    await expect.poll(() => chunks.length, { message: "opening fetched no Assist chunk: its code rode the entry" }).toBe(1);
    await page.waitForTimeout(300);
    expect(search.asks.length, "opening AIP Assist asked before anything was typed").toBe(0);
    await field(page).pressSequentially("zephyr pump", { delay: 20 });
    await page.waitForTimeout(400);
    expect(search.asks.length, `typing asked search ${search.asks.length} time(s)`).toBe(0);
    await field(page).press("Enter");
    await expect.poll(() => search.asks.length).toBe(1);
    expect(search.asks[0], "Find did not ask search for the keywords, over every routed kind, ten at most").toEqual({ q: "zephyr pump", kinds: ROUTED, limit: "10" });
    await dialog(page).getByRole("button", { name: "Find", exact: true }).click();
    await expect.poll(() => search.asks.length).toBe(2);
    await page.keyboard.press("Escape");
    await openAssist(page);
    expect(chunks.length, "reopening fetched AIP Assist's code again").toBe(1);
  });

  test("it names its source before anything is asked, and to a screen reader too", async ({ page }) => {
    fakeSearch(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    await expect(dialog(page).locator(".assist-source"), "the panel does not say where its answers come from").toHaveText(SOURCE);
    await expect(field(page), "the field does not name the source to a screen reader").toHaveAccessibleDescription(SOURCE);
  });

  test("keywords: words that name nothing are dropped, kind words narrow the kinds, and nothing left asks nothing", async ({ page }) => {
    const search = fakeSearch(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    await find(page, "Where is the pump dataset?");
    await expect.poll(() => search.asks.length).toBe(1);
    expect(search.asks[0], "the keywords sent are not the prompt's less its words that name nothing, or a kind word was matched rather than narrowing the kinds").toEqual({ q: "pump", kinds: ["dataset"], limit: "10" });
    await find(page, "object type for pumps");
    await expect.poll(() => search.asks.length).toBe(2);
    expect(search.asks[1], "\"object type\" did not narrow the kinds to object types").toEqual({ q: "pumps", kinds: ["object_type"], limit: "10" });
    await find(page, "Show me the datasets");
    await page.waitForTimeout(300);
    expect(search.asks.length, "kind words alone asked search for every row of them").toBe(2);
    await expect(note(page)).toHaveText("Nothing to match: name a thing, or a word it holds.");

    // A word the language puts on every object is a word, not a kind.
    await find(page, "constructor pump");
    await expect.poll(() => search.asks.length, { message: "\"constructor pump\" reached no search: a word was read as a kind search refuses" }).toBe(3);
    expect(search.asks[2], "\"constructor\" was read as a kind").toEqual({ q: "constructor pump", kinds: ROUTED, limit: "10" });
    // A word inside the name of a kind asked for would hold for every row of it: it is left out, and named.
    await find(page, "pump data set");
    await expect.poll(() => search.asks.length).toBe(4);
    expect(search.asks[3], "\"set\", inside \"dataset\", was sent: every dataset would match").toEqual({ q: "pump", kinds: ["dataset"], limit: "10" });
    await expect(note(page), "the word left out was not named").toHaveText("No matches for pump; left out as part of a kind's name: set");
    await find(page, "production line");
    await expect.poll(() => search.asks.length).toBe(5);
    expect(search.asks[4].q, "\"line\", inside \"pipeline_graph\", was sent").toBe("production");
    await find(page, "investigation graph for pumps");
    await expect.poll(() => search.asks.length).toBe(6);
    expect(search.asks[5], "\"investigation graph\" was not read as one kind").toEqual({ q: "pumps", kinds: ["investigation_graph"], limit: "10" });
    // Words are split on white space, as search splits them, and trimmed of the punctuation around them.
    await find(page, "O'Brien's pump - valve, हिन्दी डेटा");
    await expect.poll(() => search.asks.length).toBe(7);
    expect(search.asks[6].q, "a word was broken at an apostrophe or a combining mark, or a bare dash was sent").toBe("o'brien's pump valve हिन्दी डेटा");
    // Search reads 32 words of at most 256 characters each, not 256 in all.
    const words = Array.from({ length: 33 }, (_, i) => `zq${String(i).padStart(2, "0")}vrtx`);
    await find(page, words.join(" "));
    await expect.poll(() => search.asks.length).toBe(8);
    expect(search.asks[7].q, "the keywords sent are not search's own bounds, 32 words of at most 256 characters each").toBe(words.slice(0, 32).join(" "));
  });

  test("matches are links to their app_url that open in this page; a modified click opens a new tab", async ({ page, context }) => {
    const search = fakeSearch(page);
    search.answer = { count: 2, total: 2, counts: {}, results: [
      row("dataset", "ds_s3", "Pump readings", "/workspace/data-media?dataset=ds_s3"),
      row("object_type", "ot_s3", "Pump", "/workspace/object-explorer?type=ot_s3")] };
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    await find(page, "pump");
    await expect(matches(page)).toHaveCount(2);
    expect(await matches(page).evaluateAll((links) => links.map((link) => link.getAttribute("href"))), "a match is not a link to its app_url")
      .toEqual(["/workspace/data-media?dataset=ds_s3", "/workspace/object-explorer?type=ot_s3"]);
    await expect(note(page)).toHaveText("2 matches for pump");
    await page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
    const popup = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await matches(page).first().click({ modifiers: ["Control"] });
    const opened = await popup;
    expect(opened, "a Ctrl+click on a match opened no new tab").not.toBeNull();
    await opened!.close();
    await expect(dialog(page), "a Ctrl+click on a match moved this page").toBeVisible();
    await matches(page).first().click();
    await expect(page).toHaveURL(/\/workspace\/data-media\?dataset=ds_s3$/);
    expect(await page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept)), "following a match reloaded the page").toBe(true);
    await expect(dialog(page)).toHaveCount(0);
    await expect(assistRow(page), "following a match left focus elsewhere than its row").toBeFocused();
  });

  test("blank, empty, cut, refused and failed each say so; the lines are there before they speak; answers land in turn", async ({ page }) => {
    const search = fakeSearch(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    await expect(alertLine(page), "the alert line was not there before it spoke").toHaveCount(1);
    await expect(alertLine(page)).toHaveText("");
    await expect(note(page)).toHaveText("");
    await expect(note(page)).toHaveAttribute("aria-live", "polite");
    await dialog(page).getByRole("button", { name: "Find", exact: true }).click();
    await expect(note(page), "Find with nothing typed did nothing and said nothing").toHaveText("Type a name, or a word it holds, then Find.");
    expect(search.asks.length).toBe(0);
    await expect(field(page)).toBeFocused();
    await find(page, "zzqx");
    await expect(note(page), "an answer with no matches did not say so").toHaveText("No matches for zzqx");
    search.answer = { count: 10, total: 40, counts: {}, results: Array.from({ length: 10 }, (_, i) => row("dataset", `d${i}`, `Pump ${i}`, `/workspace/data-media?dataset=d${i}`)) };
    await find(page, "pump");
    await expect(note(page), "a cut answer did not say Showing 10 of 40").toHaveText("Showing 10 of 40 for pump");
    await expect(matches(page)).toHaveCount(10);
    // A new answer starts at its top.
    await dialog(page).locator(".assist-results").evaluate((list) => { list.scrollTop = list.scrollHeight; });
    expect(await dialog(page).locator(".assist-results").evaluate((list) => list.scrollTop), "ten matches did not scroll, so this proves nothing").toBeGreaterThan(0);
    search.answer = { count: 10, total: 40, counts: {}, results: Array.from({ length: 10 }, (_, i) => row("dataset", `v${i}`, `Valve ${i}`, `/workspace/data-media?dataset=v${i}`)) };
    await find(page, "valve");
    await expect(note(page)).toHaveText("Showing 10 of 40 for valve");
    await expect.poll(() => dialog(page).locator(".assist-results").evaluate((list) => list.scrollTop), { message: "a new answer opened where the last was scrolled" }).toBe(0);
    // The note says what the last Find came to: typing after a hint never brings an older answer back.
    await field(page).fill("");
    await dialog(page).getByRole("button", { name: "Find", exact: true }).click();
    await expect(note(page)).toHaveText("Type a name, or a word it holds, then Find.");
    await field(page).press("p");
    await expect(note(page), "typing brought back an older answer's note").toHaveText("Type a name, or a word it holds, then Find.");
    search.answer = { count: 10, total: 40, counts: {}, results: Array.from({ length: 10 }, (_, i) => row("dataset", `d${i}`, `Pump ${i}`, `/workspace/data-media?dataset=d${i}`)) };
    await find(page, "pump");
    await expect(note(page)).toHaveText("Showing 10 of 40 for pump");
    search.fail = 500;
    await find(page, "pump");
    await expect(alertLine(page), "a failed match said nothing").toHaveText("“pump” was not matched: AIP Assist failed: 500 Internal Server Error");
    await expect(matches(page), "a failed match took the last answer away").toHaveCount(10);
    await expect(note(page), "a failure brought back the older answer's note, as if it were its own").toHaveText("");
    search.fail = 0;
    search.abort = true;
    await find(page, "pump");
    await expect(alertLine(page)).toHaveText("“pump” was not matched: AIP Assist could not reach the backend.");
    search.abort = false;
    await find(page, "pump");
    await expect(alertLine(page), "a later answer did not clear the alert").toHaveText("");

    // In turn: A held, B asked and answered, then A lands; B's matches stay.
    search.hold = true;
    await find(page, "alpha");
    await expect.poll(() => search.held.length).toBe(1);
    search.answer = { count: 1, total: 1, counts: {}, results: [row("dataset", "b1", "Beta", "/workspace/data-media?dataset=b1")] };
    await find(page, "beta");
    await expect.poll(() => search.held.length).toBe(2);
    await search.held[1]();
    await expect(matches(page)).toHaveText(["Beta" + "default" + "Dataset"]);
    await search.held[0]();
    await page.waitForTimeout(300);
    await expect(matches(page), "an older answer replaced a newer one").toHaveText(["Beta" + "default" + "Dataset"]);
    await expect(note(page)).toHaveText("1 match for beta");

    // An older ask that fails late says nothing over the newer answer.
    search.held.length = 0;
    await find(page, "alpha");
    await expect.poll(() => search.held.length).toBe(1);
    await find(page, "beta");
    await expect.poll(() => search.held.length).toBe(2);
    await search.held[1]();
    await expect(note(page)).toHaveText("1 match for beta");
    search.fail = 500;
    await search.held[0]();
    await page.waitForTimeout(300);
    search.fail = 0;
    await expect(alertLine(page), "an older ask's failure spoke over the newer answer").toHaveText("");
    await expect(matches(page)).toHaveText(["Beta" + "default" + "Dataset"]);
    await expect(note(page)).toHaveText("1 match for beta");

    // A Find that asks nothing still supersedes an ask in flight, blank or with no keywords.
    for (const [text, said] of [["the", "Nothing to match: name a thing, or a word it holds."], ["", "Type a name, or a word it holds, then Find."]]) {
      search.held.length = 0;
      search.answer = { count: 1, total: 1, counts: {}, results: [row("dataset", "a1", "Alpha", "/workspace/data-media?dataset=a1")] };
      await find(page, "alpha");
      await expect.poll(() => search.held.length).toBe(1);
      await field(page).fill(text);
      await dialog(page).getByRole("button", { name: "Find", exact: true }).click();
      await expect(note(page), `a Find of "${text}" while an ask was held still said Finding...`).toHaveText(said);
      await expect(dialog(page).locator(".assist-results"), `a Find of "${text}" left the list busy with the ask it superseded`).not.toHaveAttribute("aria-busy", "true");
      await search.held[0]();
      await page.waitForTimeout(300);
      await expect(note(page), `the ask a Find of "${text}" superseded landed after it`).toHaveText(said);
      await expect(matches(page).filter({ hasText: "Alpha" }), `the ask a Find of "${text}" superseded drew its matches`).toHaveCount(0);
    }
  });

  test("a chunk that will not load says so inside the dialog, and Escape gives focus back to its row", async ({ page }) => {
    await page.route(/\/assets\/Assist-[\w-]+\.js$/, (route) => route.abort());
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await assistRow(page).click();
    await expect(dialog(page).getByRole("alert"), "a chunk that failed to load said nothing").toHaveText(/AIP Assist could not load/);
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toHaveCount(0);
    await expect(assistRow(page)).toBeFocused();
  });

  test("Enter finds, and an IME composition's or a modified Enter does not; keys typed stay in it over a builder; Ctrl+J and Ctrl+K open nothing over it", async ({ page }) => {
    const search = fakeSearch(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/workshop");
    const create = page.getByRole("button", { name: "Create draft" });
    await expect(create.or(page.locator(".visual-builder-shell")).first()).toBeVisible();
    if (await create.isVisible()) await create.click();
    await page.locator(".node-library-list button").first().click();
    const nodes = page.locator(".react-flow__node");
    const count = await nodes.count();
    expect(count, "the builder drew no node to keep").toBeGreaterThan(0);
    await page.keyboard.press("Control+c");
    await openAssist(page);
    await field(page).fill("pump");
    await field(page).evaluate((input) => {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true }));
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true }));
    });
    await field(page).press("Shift+Enter");
    await page.waitForTimeout(300);
    expect(search.asks.length, "an IME composition's or a modified Enter asked search").toBe(0);
    for (const key of ["Backspace", "Control+v", "Delete"]) {
      await field(page).press(key);
      await page.waitForTimeout(150);
      await expect(nodes, `${key} typed in AIP Assist edited the canvas behind it`).toHaveCount(count);
    }
    for (const key of ["Control+j", "Control+k"]) {
      await page.keyboard.press(key);
      await page.waitForTimeout(200);
      await expect(page.getByRole("dialog"), `${key} opened something over AIP Assist`).toHaveCount(1);
      await expect(dialog(page), `${key} put something in AIP Assist's place`).toBeVisible();
      await expect(field(page), `${key} took focus from AIP Assist's field`).toBeFocused();
    }
  });

  test("Escape and Close give focus back to its row; from the narrow menu a followed match folds the menu and gives focus to its toggle", async ({ page }) => {
    const search = fakeSearch(page);
    search.answer = { count: 1, total: 1, counts: {}, results: [row("dataset", "d1", "Pumps", "/workspace/data-media?dataset=d1")] };
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    for (const close of ["Escape", "Close"] as const) {
      await assistRow(page).focus();
      await page.keyboard.press("Enter");
      await expect(field(page)).toBeFocused();
      if (close === "Escape") await page.keyboard.press("Escape");
      else await dialog(page).getByRole("button", { name: "Close AIP Assist" }).click();
      await expect(dialog(page)).toHaveCount(0);
      await expect(assistRow(page), `${close} left focus elsewhere than the AIP Assist row`).toBeFocused();
    }
    // Opened at 1280 and closed at 1000, where its row is folded into the narrow menu: the menu's toggle takes focus.
    await assistRow(page).click();
    await expect(field(page)).toBeFocused();
    await page.setViewportSize({ width: 1000, height: 800 });
    await expect(assistRow(page), "at 1000 the row still shows, so this proves nothing").toBeHidden();
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName),
      { message: "closed after the width hid its row, AIP Assist left focus on BODY" }).toBe("Open workspace navigation");
    await page.setViewportSize({ width: 1280, height: 800 });
    // At 768, Back folds the menu with focus on one of its rows: its toggle takes focus, not the page.
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/workspace/decision");
    await page.evaluate(() => history.pushState(null, "", location.href));
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await assistRow(page).focus();
    await page.evaluate(() => history.back());
    await expect(page.locator(".sidebar"), "768px: Back left the menu open").not.toHaveClass(/navigation-open/);
    await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName),
      { message: "768px: Back folded the menu under its focused row and focus fell to BODY" }).toBe("Open workspace navigation");
    // At 768 the row is in the narrow menu; a followed match moves the place and folds the menu.
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/workspace/data-media?dataset=d0");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await assistRow(page).click();
    await find(page, "pumps");
    await matches(page).first().click();
    await expect(page).toHaveURL(/dataset=d1$/);
    await expect(page.locator(".sidebar"), "768px: a followed match on the view already open left the menu open").not.toHaveClass(/navigation-open/);
    await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName),
      { message: "768px: following a match folded the menu and focus fell to BODY" }).toBe("Open workspace navigation");
  });

  test("it reads in light and forced colours: contrast worked out, the ring drawn, edges kept, axe-clean open and answered", async ({ page }) => {
    const search = fakeSearch(page);
    search.answer = { count: 2, total: 2, counts: {}, results: [
      row("dataset", "d1", "Pump readings", "/workspace/data-media?dataset=d1"), row("object_type", "t1", "Pump", "/workspace/object-explorer?type=t1")] };
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    expect(serious(await new AxeBuilder({ page }).include(".dialog.assist").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()), "axe, AIP Assist open").toEqual([]);
    expect(await ratioOnFill(dialog(page).locator(".assist-source")), "the source line is under 4.5:1").toBeGreaterThanOrEqual(4.5);
    await find(page, "pump");
    await expect(matches(page)).toHaveCount(2);
    expect(serious(await new AxeBuilder({ page }).include(".dialog.assist").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()), "axe, AIP Assist answered").toEqual([]);
    const first = matches(page).first();
    await first.hover();
    for (const part of ["strong", "small", ".assist-kind"]) {
      expect(await ratioOnFill(first.locator(part)), `a hovered match's ${part} is under 4.5:1`).toBeGreaterThanOrEqual(4.5);
    }
    await field(page).focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    await expect(first).toBeFocused();
    const ring = await first.evaluate((node) => ({ style: getComputedStyle(node).outlineStyle, width: parseFloat(getComputedStyle(node).outlineWidth), focused: node.matches(":focus-visible") }));
    expect(ring.focused && ring.style === "solid" && ring.width >= 2, `a match reached by Tab draws no ring: ${JSON.stringify(ring)}`).toBe(true);
    expect(await ratioOnFill(first, "outlineColor"), "the ring on a hovered match is under 3:1").toBeGreaterThanOrEqual(3);
    // Forced colours draw the transparent edges and keep the ring on a match that holds focus.
    await page.emulateMedia({ forcedColors: "active" });
    const edges = await page.evaluate(() => {
      const edge = (node: Element) => ({ width: parseFloat(getComputedStyle(node).borderTopWidth), style: getComputedStyle(node).borderTopStyle,
        color: getComputedStyle(node).borderTopColor });
      const focused = document.activeElement!;
      return { dialog: edge(document.querySelector(".dialog.assist")!), close: edge(document.querySelector(".assist-close")!),
        ring: { style: getComputedStyle(focused).outlineStyle, width: parseFloat(getComputedStyle(focused).outlineWidth), color: getComputedStyle(focused).outlineColor,
          focused: focused.matches(".assist-row:focus-visible") } };
    });
    await page.emulateMedia({ forcedColors: "none" });
    const drawn = (part: { width: number; style: string; color: string }) =>
      part.width >= 1 && part.style !== "none" && !/^rgba\(\d+, \d+, \d+, 0\)$|^transparent$/.test(part.color);
    expect(drawn(edges.dialog), `with forced colours the dialog has no edge: ${JSON.stringify(edges.dialog)}`).toBe(true);
    expect(drawn(edges.close), `with forced colours Close has no edge: ${JSON.stringify(edges.close)}`).toBe(true);
    expect(edges.ring.focused && edges.ring.width >= 2 && drawn(edges.ring), `with forced colours a match that holds focus draws no ring: ${JSON.stringify(edges.ring)}`).toBe(true);
  });

  test("at short heights the matches keep room for two rows and the dialog scrolls; a match reached by Tab is in view", async ({ page }) => {
    const search = fakeSearch(page);
    search.answer = { count: 10, total: 40, counts: {}, results: Array.from({ length: 10 }, (_, i) => row("dataset", `d${i}`, `Pump ${i}`, `/workspace/data-media?dataset=d${i}`)) };
    // 1280 by 1024 at 400%: the reflow case.
    await page.setViewportSize({ width: 320, height: 256 });
    await page.goto("/workspace/decision");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await assistRow(page).click();
    await expect(field(page)).toBeFocused();
    await find(page, "pump");
    await expect(note(page)).toHaveText("Showing 10 of 40 for pump");
    const list = dialog(page).locator(".assist-results");
    const height = await list.evaluate((node) => node.getBoundingClientRect().height);
    const rows = await matches(page).first().evaluate((node) => node.getBoundingClientRect().height);
    expect(height, `at 320 by 256 the matches have ${height}px, under two rows of ${rows}px`).toBeGreaterThanOrEqual(2 * rows - 1);
    await field(page).focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    await expect(matches(page).first()).toBeFocused();
    const seen = await matches(page).first().evaluate((node) => {
      const box = node.getBoundingClientRect();
      const frame = node.closest(".dialog")!.getBoundingClientRect();
      return box.top >= frame.top - 1 && box.bottom <= frame.bottom + 1 && box.height > 0;
    });
    expect(seen, "a match reached by Tab sits out of sight").toBe(true);
  });

  test("on the real server a dataset is found by keywords naming it and opens in Data & Media", async ({ page }) => {
    const stamp = `${Date.now()}`;
    const name = `Assist probe ${stamp}`;
    // The scenario's datasets first, and the probe in its own project: the dataset list, which lists in the order
    // made, and the default project's readiness, which later specs read, stay as they were.
    expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok(), "the scenario did not bootstrap").toBeTruthy();
    const made = await page.request.post("/data-assets", { data: { id: `assist_probe_${stamp}`, project_id: "h15_assist_probe", display_name: name,
      kind: "dataset", asset_schema: { name: "string" }, records: [{ name: "one" }] } });
    expect(made.ok(), await made.text()).toBeTruthy();
    const truth = await (await page.request.get(`/search?q=${encodeURIComponent(`assist probe ${stamp}`)}&kind=dataset`)).json() as
      { results: Array<{ id: string; app_url: string }> };
    const href = truth.results.find((entry) => entry.id === `assist_probe_${stamp}`)?.app_url;
    expect(href, "search does not find the probe, so this proves nothing").toBeTruthy();
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/decision");
    await openAssist(page);
    await expect(dialog(page).locator(".assist-source")).toHaveText(SOURCE);
    await find(page, `Where is the assist probe ${stamp}?`);
    const link = matches(page).filter({ hasText: name });
    await expect(link, "AIP Assist did not find the dataset its keywords name").toHaveCount(1);
    await expect(link).toHaveAttribute("href", href!);
    await link.click();
    await expect(page).toHaveURL(new RegExp(href!.replace(/[?]/g, "\\?") + "$"));
  });
});
