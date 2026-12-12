import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * The walkthrough (GOAL_HOME H12): a dark panel between the sidebar and the app, fed by the server's
 * own steps (`GET /ui-state/walkthrough`, H12a). Docked from 1680px, it covers the app below that and
 * the app goes inert. Get started and the sidebar's row open it; a step that runs confirms first; a
 * link opens its page in this one; a refusal says why. Each claim was run once failing with the part
 * it defends taken away. The mocked steps carry ids the server never sends (w1 to w8), so a panel
 * that branched on the server's ids would fail.
 */

const registry = JSON.parse(readFileSync(new URL("../src/apps.json", import.meta.url), "utf-8")) as {
  apps: Array<{ id: string }>; views: Array<{ id: string }>;
};
const VIEWS = [...registry.apps, ...registry.views].map((entry) => entry.id);

type Run = { method: "GET" | "POST"; path: string; effect: string; download?: string };
type Step = { id: string; label: string; status: string; href: string | null; run: Run | null; reason: string | null };
const RUNS = {
  sample: { method: "POST", path: "/project/demo/bootstrap", effect: "Writes the sample data into project default." } as Run,
  triage: { method: "POST", path: "/scenarios/asset-reliability/run-triage", effect: "Scores the asset and stages an escalation for approval." } as Run,
  report: { method: "GET", path: "/scenarios/asset-reliability/report?format=markdown", effect: "Downloads the proof report.", download: "asset-reliability-report.md" } as Run,
};
const STEPS = (): Step[] => [
  { id: "w1", label: "Start with sample data", status: "complete", href: "/workspace/command-center", run: RUNS.sample, reason: null },
  { id: "w2", label: "Import or connect data", status: "available", href: "/workspace/imports", run: null, reason: null },
  { id: "w3", label: "Generate ontology", status: "paused", href: "/workspace/ontology", run: null, reason: null },
  { id: "w4", label: "Deliver pipeline", status: "complete", href: "/workspace/pipeline?graph=g1", run: null, reason: null },
  { id: "w5", label: "Run reliability triage", status: "active", href: "/workspace/command-center", run: RUNS.triage, reason: null },
  { id: "w6", label: "Approve governed action", status: "blocked", href: "/workspace/ops?tab=approvals", run: null, reason: "Waits for Run reliability triage." },
  { id: "w7", label: "Execute governed action", status: "blocked", href: "/workspace/command-center", run: null, reason: "Waits for Approve governed action." },
  { id: "w8", label: "Export proof report", status: "blocked", href: null, run: RUNS.report, reason: "Waits for Execute governed action." },
];
const PAGE = (steps = STEPS(), current: string | null = "w5") => ({ scenario_id: "asset_reliability", project_id: "default", title: "Asset reliability: from sample data to a governed action", current_step: current, steps });

/** A stand-in for the walkthrough's routes: the answer it gives now, held or failed on request, and the runs, counted. */
function fakeServer(page: Page) {
  const state = {
    answer: PAGE() as unknown, asks: 0, holdAsks: false, heldAsks: [] as Array<() => Promise<void>>, failAsks: 0, failBody: "",
    runs: [] as Array<{ path: string; method: string; body: unknown }>, holdRuns: false, heldRuns: [] as Array<() => Promise<void>>,
    refuse: 0, refusal: "", afterRun: null as (() => void) | null,
  };
  void page.route((url) => url.pathname === "/ui-state/walkthrough", async (route) => {
    state.asks += 1;
    const body = JSON.stringify(state.answer);
    const reply = () => state.failAsks
      ? route.fulfill({ status: state.failAsks, contentType: "application/json", body: state.failBody || "{\"detail\":\"down\"}" })
      : route.fulfill({ contentType: "application/json", body });
    if (state.holdAsks) state.heldAsks.push(reply); else await reply();
  });
  const isRun = (url: URL) => [RUNS.sample.path, RUNS.triage.path, "/scenarios/asset-reliability/report"].includes(url.pathname);
  void page.route((url) => isRun(url), async (route) => {
    const request = route.request();
    state.runs.push({ path: new URL(request.url()).pathname, method: request.method(), body: request.method() === "POST" ? request.postDataJSON() : null });
    const reply = async () => {
      if (state.refuse) { await route.fulfill({ status: state.refuse, contentType: "application/json", body: JSON.stringify({ detail: state.refusal }) }); return; }
      state.afterRun?.();
      if (request.method() === "GET") await route.fulfill({ contentType: "text/markdown", body: "# Asset reliability report\n" });
      else await route.fulfill({ contentType: "application/json", body: "{\"status\":\"READY\"}" });
    };
    if (state.holdRuns) state.heldRuns.push(reply); else await reply();
  });
  return state;
}

const panel = (page: Page) => page.getByRole("complementary", { name: "Walkthrough" });
const row = (page: Page) => page.locator(".shell-walkthrough-row");
const steps = (page: Page) => panel(page).getByRole("list", { name: "Steps" }).locator("li");
const step = (page: Page, id: string) => panel(page).locator(`li[data-step="${id}"]`);
const getStarted = (page: Page) => page.locator("main.workspace").getByRole("button", { name: "Open the walkthrough" });
const focused = (page: Page) => page.evaluate(() => {
  const active = document.activeElement as HTMLElement | null;
  if (!active || active === document.body) return "BODY";
  return active.dataset.step || active.getAttribute("aria-label") || active.textContent?.trim() || active.tagName;
});
const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
const settle = (page: Page) => page.waitForTimeout(300);
const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
  scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
async function open(page: Page) {
  if ((page.viewportSize()?.width ?? 1280) <= 1100) await page.getByRole("button", { name: "Open workspace navigation" }).click();
  await row(page).click();
  await expect(panel(page)).toBeVisible();
}

// The contrast of an element's text (or outline) on the fills blended up from it.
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

test.describe("the walkthrough (H12)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: each test sets its own widths."));

  test("nothing is asked or loaded until the walkthrough opens, on any view; each open asks once", async ({ page }) => {
    test.setTimeout(180_000);
    const server = fakeServer(page);
    const chunks: string[] = [];
    page.on("request", (request) => { if (/\/assets\/WalkthroughPanel-[\w-]+\.js$/.test(new URL(request.url()).pathname)) chunks.push(request.url()); });
    for (const view of VIEWS) {
      await page.goto(`/workspace/${view}`);
      await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
      expect(server.asks, `${view} asked for the walkthrough before it was opened`).toBe(0);
      expect(chunks, `${view} loaded the walkthrough's code before it was opened`).toHaveLength(0);
    }
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    expect(chunks, "opening fetched no WalkthroughPanel chunk: its code rode the entry").toHaveLength(1);
    expect(server.asks).toBe(1);
    await page.keyboard.press("Escape");
    await expect(panel(page)).toHaveCount(0);
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    await settle(page);
    expect(chunks).toHaveLength(1);
    expect(server.asks, "opening again did not ask again").toBe(2);
  });

  test("Get started opens it; its labels and statuses are the server's, in order, with no segment that has nothing behind it; Escape and Close give focus back; Get started on an open panel focuses it; the row toggles", async ({ page }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace");
    await getStarted(page).click();
    await expect(panel(page)).toBeFocused();
    await expect(steps(page)).toHaveCount(8);
    const shown = await steps(page).evaluateAll((items) => items.map((item) => [
      item.querySelector(".shell-walkthrough-label")?.textContent, item.querySelector(".shell-walkthrough-status")?.textContent]));
    expect(shown.map(([label]) => label), "the steps are not in the server's order").toEqual(STEPS().map((item) => item.label));
    expect(shown.map(([, status]) => status), "the panel says other statuses than the server's").toEqual(STEPS().map((item) => item.status));
    await expect(panel(page).locator('li[aria-current="step"]')).toHaveCount(1);
    await expect(step(page, "w5")).toHaveAttribute("aria-current", "step");
    expect(await panel(page).getByRole("radiogroup").or(panel(page).getByRole("tablist")).count(), "the walkthrough shows a segmented control").toBe(0);
    for (const name of ["Guide", "Overview", "Files"]) {
      expect(await panel(page).getByRole("button", { name, exact: true }).or(panel(page).getByRole("radio", { name, exact: true })).count(),
        `the walkthrough shows ${name}, which has nothing behind it`).toBe(0);
    }
    // Docked, Get started stays in reach: pressed again it brings focus to the panel, not closes it.
    await getStarted(page).focus();
    await getStarted(page).click();
    await expect(panel(page), "Get started closed the open walkthrough").toBeVisible();
    await expect(panel(page)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(panel(page), "Escape left the walkthrough open").toHaveCount(0);
    await expect(getStarted(page), "closing the walkthrough left focus on BODY").toBeFocused();
    await row(page).click();
    await expect(row(page)).toHaveAttribute("aria-expanded", "true");
    await expect(row(page)).toHaveAttribute("aria-controls", "walkthrough");
    await row(page).click();
    await expect(panel(page)).toHaveCount(0);
    await expect(row(page)).toHaveAttribute("aria-expanded", "false");
    await getStarted(page).click();
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();
    await expect(getStarted(page), "Close left focus on BODY").toBeFocused();
  });

  test("docked from 1680, over the app below with the app inert, a sheet at 1100 and below; it scrolls itself; nothing scrolls sideways", async ({ page }) => {
    fakeServer(page);
    for (const [width, height] of [[1920, 1080], [1680, 900], [1600, 900], [1280, 800], [1101, 800], [768, 1024], [375, 812]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await open(page);
      const at = await page.evaluate(() => {
        const aside = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
        const main = document.querySelector("main.workspace") as HTMLElement;
        return { left: Math.round(aside.left), width: Math.round(aside.width), height: Math.round(aside.height),
                 mainLeft: Math.round(main.getBoundingClientRect().left), mainInert: main.inert,
                 sidebarInert: (document.querySelector(".sidebar") as HTMLElement).inert,
                 wide: document.documentElement.scrollWidth <= window.innerWidth };
      });
      expect(at.wide, `${width}px: the page scrolls sideways with the walkthrough open`).toBe(true);
      if (width >= 1680) {
        expect([at.left, at.width, at.mainLeft], `${width}px: the workspace wrapped below the walkthrough, or it is not beside the app`).toEqual([286, 450, 736]);
        expect(at.mainInert, `${width}px: docked, the app went inert`).toBe(false);
      } else if (width > 1100) {
        expect([at.left, at.width, at.mainLeft], `${width}px: the walkthrough is not over the app's left edge`).toEqual([286, 450, 286]);
        expect(at.mainInert, `${width}px: the walkthrough covers the app and the app is not inert`).toBe(true);
      } else {
        expect([at.left, at.width], `${width}px: the walkthrough runs past the viewport, or is not a sheet from the left`).toEqual([0, Math.min(450, width)]);
        expect(at.mainInert && at.sidebarInert, `${width}px: the sheet covers the bar and the app, which are not inert`).toBe(true);
      }
      expect(at.height, `${width}px: the walkthrough is not the screen's height`).toBe(height);
    }
    // Over the app, the panel is over everything the app draws there, its positioned parts and a
    // builder's notice among them: a grid of points across where the panel and the app overlap.
    await page.setViewportSize({ width: 1280, height: 800 });
    for (const [path, ready] of [["/workspace/pipeline", ".pipeline-canvas"], ["/workspace/ontology", ".manager-surface"], ["/workspace/workshop", ".operation-message"]] as const) {
      await page.goto(path);
      if (path === "/workspace/workshop") {
        const draft = page.getByRole("button", { name: "Create draft" });
        await expect(draft.or(page.locator(".visual-builder-panes .pane-host")).first()).toBeVisible();
        if (await draft.isVisible()) await draft.click();
      }
      await expect(page.locator(ready).first(), `${path}: the screen drew nothing to sample`).toBeVisible();
      await open(page);
      const over = await page.evaluate(() => {
        const box = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
        const main = document.querySelector<HTMLElement>("main.workspace")!;
        const app = main.getBoundingClientRect();
        const left = Math.max(box.left, app.left), right = Math.min(box.right, app.right);
        const top = Math.max(box.top, app.top), bottom = Math.min(box.bottom, app.bottom);
        if (right - left < 10 || bottom - top < 10) return { sampled: 0, under: [] as string[] };
        // Hit-testing passes through an inert app, so it is lifted for the sample: what is drawn on top is asked, not what takes clicks.
        const inert = main.inert;
        main.inert = false;
        const under: string[] = [];
        let sampled = 0;
        for (let x = left + 4; x < right; x += 24) {
          for (let y = top + 4; y < bottom; y += 24) {
            sampled += 1;
            const hit = document.elementFromPoint(x, y);
            if (!hit?.closest(".shell-walkthrough")) under.push(`${Math.round(x)},${Math.round(y)} ${hit?.tagName}.${String(hit?.className || "")}`);
          }
        }
        main.inert = inert;
        return { sampled, under: under.slice(0, 5) };
      });
      expect(over.sampled, `1280px ${path}: the walkthrough does not overlap the app, so this proves nothing`).toBeGreaterThan(100);
      expect(over.under, `1280px ${path}: the app draws over the walkthrough`).toEqual([]);
      await page.getByRole("button", { name: "Close the walkthrough" }).click();
    }
    // Every width has a place, a zoomed one between two whole pixels too: the sheet is the rule, and
    // the wider places override it by min-width alone, at the widths App's own queries read.
    const source = readFileSync(new URL("../src/components/shell/Walkthrough.tsx", import.meta.url), "utf-8");
    const queries = [/WALKTHROUGH_BESIDE_BAR = "([^"]+)"/, /WALKTHROUGH_DOCKED = "([^"]+)"/].map((pattern) => source.match(pattern)?.[1]);
    const placed = await page.evaluate(() => {
      const media: string[] = [];
      let base = "";
      const visit = (rules: CSSRuleList, within: string) => {
        for (const rule of Array.from(rules)) {
          if (rule instanceof CSSMediaRule) visit(rule.cssRules, rule.media.mediaText);
          else if (rule instanceof CSSStyleRule && rule.selectorText === ".shell-walkthrough") {
            if (within) media.push(within);
            else base = rule.style.position;
          }
        }
      };
      for (const sheet of Array.from(document.styleSheets)) { try { visit(sheet.cssRules, ""); } catch { /* another origin's */ } }
      return { base, media };
    });
    expect(placed, "the walkthrough's places leave a width with none, or differ from the widths App reads").toEqual({ base: "fixed", media: queries });
  });

  test("a builder's notice is centred over what the panel leaves showing, docked and over the app, never over the panel", async ({ page }) => {
    fakeServer(page);
    for (const [width, height] of [[1920, 1080], [1280, 800], [1101, 800]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/workshop");
      const draft = page.getByRole("button", { name: "Create draft" });
      await expect(draft.or(page.locator(".visual-builder-panes .pane-host")).first()).toBeVisible();
      if (await draft.isVisible()) await draft.click();
      const notice = page.locator(".operation-message");
      await expect(notice, `${width}px: the builder opened without a notice to measure`).toBeVisible();
      await open(page);
      await expect(steps(page)).toHaveCount(8);
      const at = await page.evaluate(() => {
        const box = document.querySelector(".operation-message")!.getBoundingClientRect();
        const cover = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
        return { centre: Math.round(box.left + box.width / 2), shownCentre: Math.round((cover.right + window.innerWidth) / 2),
                 overPanel: box.left < cover.right, past: box.right > window.innerWidth,
                 widest: parseFloat(getComputedStyle(document.querySelector(".operation-message")!).maxWidth), shown: Math.round(window.innerWidth - cover.right) };
      });
      expect(Math.abs(at.centre - at.shownCentre) <= 2 && !at.overPanel && !at.past,
        `${width}px: the notice is centred at ${at.centre}, not over what the panel leaves showing at ${at.shownCentre}, or it stands over the panel or past the window`).toBe(true);
      // This notice is short; a long one keeps to what shows too.
      expect(at.widest, `${width}px: a long notice may be ${at.widest}px wide, past the ${at.shown}px the panel leaves showing`).toBeLessThanOrEqual(at.shown);
    }
  });

  test("a walkthrough taller than the screen scrolls itself to its last step, docked and as a sheet", async ({ page }) => {
    const server = fakeServer(page);
    const many = Array.from({ length: 30 }, (_, i) => ({ id: `m${i}`, label: `Step ${i} of a long walk whose reason wraps`, status: "available",
      href: null, run: null, reason: "Waits for the step before it, which has not been taken yet." }));
    server.answer = PAGE(many, "m0");
    for (const [width, height] of [[1920, 700], [1280, 600], [375, 600]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await open(page);
      await expect(steps(page)).toHaveCount(30);
      const scrolls = await panel(page).evaluate((aside) => aside.scrollHeight > aside.clientHeight + 10);
      expect(scrolls, `${width}x${height}: the walkthrough does not scroll itself; its last steps are out of reach`).toBe(true);
      await steps(page).last().scrollIntoViewIfNeeded();
      const reached = await steps(page).last().evaluate((item) => { const box = item.getBoundingClientRect(); return box.bottom <= window.innerHeight + 1 && box.top >= 0; });
      expect(reached, `${width}x${height}: the last step cannot be scrolled into sight`).toBe(true);
    }
  });

  test("a step's link moves this page; docked the walkthrough stays, covering it closes and focus goes to its row or the toggle; the page already open is said so", async ({ page, context }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    await keep(page);
    const pipelineLink = step(page, "w4").getByRole("link", { name: "Open Deliver pipeline" });
    await pipelineLink.click();
    await expect(page).toHaveURL(/\/workspace\/pipeline\?graph=g1$/);
    expect(await kept(page), "the step's link reloaded the page").toBe(true);
    await expect(panel(page), "docked, the walkthrough closed when its step moved the app").toBeVisible();
    await expect(pipelineLink, "the link lost focus when it moved the app").toBeFocused();
    const popup = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await step(page, "w2").getByRole("link").click({ modifiers: ["Control"] });
    const opened = await popup;
    expect(opened, "a modified click opened no new tab").not.toBeNull();
    await opened!.close();
    // On the page a step names, its link says so.
    await page.goto("/workspace/imports");
    await open(page);
    await expect(step(page, "w2").getByRole("link"), "the step naming the page already open does not say so").toHaveAttribute("aria-current", "page");
    await expect(step(page, "w2").getByRole("link")).toHaveAccessibleName("Open Import or connect data (open)");
    await expect(step(page, "w3").getByRole("link")).not.toHaveAttribute("aria-current", "page");

    // Covering the app, a step's link closes it and focus goes to its row.
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/workspace/ops");
    await open(page);
    await step(page, "w2").getByRole("link").click();
    await expect(page).toHaveURL(/\/workspace\/imports$/);
    await expect(panel(page), "1280px: the walkthrough stayed over the page its step opened").toHaveCount(0);
    await expect(row(page), "1280px: after a step's link focus went elsewhere than the row").toBeFocused();

    // As a sheet, opened from Get started on Home: the link closes it and focus goes to the toggle, not
    // to Get started, which leaves with Home.
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/workspace");
    await getStarted(page).click();
    await expect(panel(page)).toBeVisible();
    await step(page, "w4").getByRole("link").click();
    await expect(page).toHaveURL(/\/workspace\/pipeline\?graph=g1$/);
    await expect(panel(page)).toHaveCount(0);
    await expect.poll(() => focused(page), { message: "768px: a step's link from a sheet opened on Home left focus on BODY" }).toBe("Open workspace navigation");
  });

  test("docked, Close after the page that opened it has gone gives focus to its row", async ({ page }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace");
    await getStarted(page).click();
    await step(page, "w2").getByRole("link").click();
    await expect(page).toHaveURL(/\/workspace\/imports$/);
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();
    await expect.poll(() => focused(page), { message: "closing after the opener left focus on BODY" }).toBe("Walkthrough");
  });

  test("a width that puts the panel over what holds focus gives focus to the panel, not the page", async ({ page }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    // Docked, the app is live: focus goes there, then the window narrows and the panel covers it.
    const opsRefresh = page.locator("main.workspace").getByRole("button", { name: "Refresh" }).first();
    await expect(opsRefresh).toBeEnabled();
    await opsRefresh.focus();
    await expect(opsRefresh, "docked, the app's control took no focus, so this proves nothing").toBeFocused();
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect.poll(() => focused(page), { message: "1920 to 1280: the app went inert under focus and focus fell to BODY" }).toBe("Walkthrough");
    // Over the app, the bar is live: focus goes there, then the window narrows and the sheet covers it.
    await row(page).focus();
    await expect(row(page), "over the app, the bar's row took no focus, so this proves nothing").toBeFocused();
    await page.setViewportSize({ width: 1000, height: 800 });
    await expect.poll(() => focused(page), { message: "1280 to 1000: the bar went inert under focus and focus fell to BODY" }).toBe("Walkthrough");
  });

  test("a step that runs confirms first, sends one request, makes every other Run wait, says what it did; a refusal is said and keeps focus; a step the answer disables keeps focus on its row", async ({ page }) => {
    const server = fakeServer(page);
    const downloads: string[] = [];
    page.on("download", (download) => downloads.push(download.suggestedFilename()));
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    const alert = panel(page).locator(".shell-walkthrough-alert");
    const said = panel(page).locator(".shell-walkthrough-said");
    await expect(said, "the status line was not there before it spoke").toHaveCount(1);
    await expect(said).toHaveText("");
    await expect(alert).toHaveText("");
    await expect(said).toHaveAttribute("role", "status");
    await expect(alert).toHaveAttribute("role", "alert");

    const sampleRun = step(page, "w1").getByRole("button", { name: "Run Start with sample data" });
    await sampleRun.click();
    const confirm = page.getByRole("dialog", { name: "Run “Start with sample data”?" });
    await expect(confirm, "Start with sample data ran without confirming").toBeVisible();
    await expect(confirm).toContainText(RUNS.sample.effect);
    await expect(confirm.getByRole("button", { name: "Cancel" }), "the confirm focuses Run, so Enter runs it").toBeFocused();
    // Over the confirm, the shell's Quicksearch and palette open nothing.
    await page.keyboard.press("Control+j");
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("dialog")).toHaveCount(1);
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(sampleRun).toBeFocused();
    await sampleRun.click();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(panel(page), "Escape in the confirm closed the walkthrough too").toBeVisible();
    await expect(sampleRun).toBeFocused();
    await settle(page);
    expect(server.runs, "a cancelled confirm sent a run").toHaveLength(0);

    server.holdRuns = true;
    await sampleRun.click();
    await confirm.getByRole("button", { name: "Run", exact: true }).click();
    await expect.poll(() => server.runs.length).toBe(1);
    expect(server.runs[0], "the run is not the step's own route, with an empty body").toEqual({ path: RUNS.sample.path, method: "POST", body: {} });
    await expect(sampleRun).toHaveAttribute("aria-disabled", "true");
    await expect(sampleRun).toHaveAttribute("aria-busy", "true");
    await expect(sampleRun, "focus fell to BODY while the run was in flight").toBeFocused();
    await expect(step(page, "w5").getByRole("button"), "another step could run while one was in flight").toBeDisabled();
    // Pressed again while in flight: nothing opens and nothing more is sent.
    await page.keyboard.press("Enter");
    await settle(page);
    await expect(page.getByRole("dialog"), "a Run in flight opened another confirm").toHaveCount(0);
    const asked = server.asks;
    server.holdRuns = false;
    await server.heldRuns.shift()!();
    await expect(said).toHaveText("Ran “Start with sample data”.");
    await expect.poll(() => server.asks, { message: "a run did not ask the walkthrough again" }).toBe(asked + 1);

    // Two presses in one task open one confirm, and a confirmed run sends once.
    await step(page, "w5").getByRole("button").evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
    await expect(page.getByRole("dialog")).toHaveCount(1);
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
    await expect(said).toHaveText("Ran “Run reliability triage”.");
    await settle(page);
    expect(server.runs.filter((run) => run.path === RUNS.triage.path), "two presses sent two runs").toHaveLength(1);

    // A refusal says so, keeps the steps and keeps focus on the Run.
    server.refuse = 403;
    server.refusal = "Permission 'execute' is required";
    const triageRun = step(page, "w5").getByRole("button");
    await triageRun.click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect(alert, "a refused run said nothing").toHaveText("“Run reliability triage” did not run: 403 Forbidden: Permission 'execute' is required");
    await expect(steps(page)).toHaveCount(8);
    await expect(triageRun).toBeFocused();

    // The answer after a run disables the Run it ran: focus goes to its step, not BODY.
    server.refuse = 0;
    server.afterRun = () => {
      const next = STEPS();
      next[4] = { ...next[4], reason: "Needs the execute permission." };
      server.answer = PAGE(next);
    };
    await triageRun.click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    // Landed first: in flight the pressed Run is aria-disabled, which would pass for disabled.
    await expect(said).toHaveText("Ran “Run reliability triage”.");
    await expect(triageRun, "a step the server refuses offers Run").toHaveJSProperty("disabled", true);
    await expect(triageRun).toHaveAccessibleDescription("Needs the execute permission.");
    await expect.poll(() => focused(page), { message: "a step disabled by the answer after its run dropped focus to BODY" }).toBe("w5");

    // The report downloads, under the name the server gives.
    server.afterRun = null;
    const open8 = STEPS();
    open8[7] = { ...open8[7], status: "available", reason: null };
    server.answer = PAGE(open8);
    await panel(page).getByRole("button", { name: "Refresh" }).click();
    await expect(step(page, "w8").getByRole("button")).toBeEnabled();
    const download = page.waitForEvent("download");
    await step(page, "w8").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await download;
    expect(downloads, "the report did not download under the server's name").toContain("asset-reliability-report.md");
  });

  test("a run in flight is the page's: closed and opened again meanwhile, the walkthrough still waits for it and runs nothing else, and a refusal landing after asks nothing; a confirm closed after the answer disabled its Run gives focus to its step", async ({ page }) => {
    const server = fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    server.holdRuns = true;
    await step(page, "w5").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect.poll(() => server.runs.length).toBe(1);
    // The confirm gone, focus is on the step it ran, which no fallback of the dialog's takes away.
    await expect.poll(() => page.evaluate(() => (document.activeElement?.closest("li[data-step]") as HTMLElement | null)?.dataset.step ?? document.activeElement?.tagName),
      { message: "running from the confirm left focus elsewhere than its step" }).toBe("w5");
    // Closed mid-run and opened again: the run is still in flight there.
    await page.keyboard.press("Escape");
    await expect(panel(page)).toHaveCount(0);
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    await expect(step(page, "w5").getByRole("button"), "opened again mid-run, the walkthrough forgot the run in flight").toHaveAttribute("aria-busy", "true");
    await expect(step(page, "w1").getByRole("button"), "opened again mid-run, another step could run beside it").toHaveJSProperty("disabled", true);
    await step(page, "w5").getByRole("button").focus();
    await page.keyboard.press("Enter");
    await settle(page);
    await expect(page.getByRole("dialog"), "opened again mid-run, the Run in flight opened another confirm").toHaveCount(0);
    // It is refused after the panel that ran it has gone: nothing asks for it.
    const asked = server.asks;
    server.refuse = 500;
    server.refusal = "down";
    server.holdRuns = false;
    await server.heldRuns.shift()!();
    await expect(step(page, "w1").getByRole("button"), "the run landed and the walkthrough still waits for it").toBeEnabled();
    await settle(page);
    expect(server.asks, "a run refused after its panel closed asked the walkthrough with no panel to show it").toBe(asked);
    expect(server.runs, "a second run was sent while the first was in flight").toHaveLength(1);

    // The answer disables a Run behind its open confirm: closing the confirm gives focus to its step.
    server.refuse = 0;
    const next = STEPS();
    next[0] = { ...next[0], reason: "Needs the edit permission." };
    server.answer = PAGE(next);
    server.holdAsks = true;
    await panel(page).getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.heldAsks.length).toBe(1);
    await step(page, "w1").getByRole("button").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    server.holdAsks = false;
    await server.heldAsks.shift()!();
    await expect(step(page, "w1").getByRole("button")).toHaveJSProperty("disabled", true);
    await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
    await expect.poll(() => focused(page), { message: "closing a confirm whose Run the answer disabled left focus on BODY" }).toBe("w1");
  });

  test("a run here reaches Command Center and Ops on screen, and theirs reach the walkthrough; each surface asks once after its own action; Command Center shows the approval the server now names", async ({ page }) => {
    test.setTimeout(120_000);
    const server = fakeServer(page);
    const counts: Record<string, number> = {};
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (request.method() === "GET") counts[path] = (counts[path] ?? 0) + 1;
    });
    const count = (path: string) => counts[path] ?? 0;
    await page.route((url) => url.pathname === "/api/v1/industrial/workflows/asset-reliability/workflow-state", (route) =>
      route.fulfill({ json: { project_id: "default", status: "NOT_CONFIGURED", steps: [], evidence_links: [], summary: { object_count: 0 } } }));
    // Command Center's state, with the approval it shows under the test's hand.
    let approvals: Array<Record<string, unknown>> = [{ id: "appr_a", project_id: "default", action_type_id: "escalate_work_order", requester: "x", parameters: {}, status: "PENDING", created_at: 1 }];
    let latest: Record<string, unknown> | null = null;
    const isCommandCenter = (url: URL) => url.pathname === "/ui-state/command-center";
    await page.route(isCommandCenter, async (route) => {
      try {
        const state = await (await route.fetch()).json() as { workflow: { summary: Record<string, unknown> } };
        state.workflow.summary = { ...state.workflow.summary, approvals, latest_approval: latest };
        await route.fulfill({ json: state });
      } catch { /* the page has gone */ }
    });
    await page.route((url) => /^\/approvals\/appr_a\/decision$/.test(url.pathname), (route) =>
      route.fulfill({ json: { id: "appr_a", project_id: "default", action_type_id: "escalate_work_order", requester: "x", parameters: {}, status: "APPROVED", created_at: 1 } }));

    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/command-center");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    // Command Center decides appr_a: it now shows it approved, ready to run.
    const governance = page.locator(".governed-action-panel");
    const walkBefore = count("/ui-state/walkthrough");
    let before = count("/ui-state/command-center");
    await governance.getByRole("button", { name: "Approve action" }).click();
    await expect(governance.getByRole("button", { name: "Execute approved action" }),
      "Command Center's own decision was undone by a second refresh: it asked twice after its own action").toBeVisible();
    // ...and its own action asks the walkthrough again, and asks Command Center once.
    await expect.poll(() => count("/ui-state/walkthrough"), { message: "the walkthrough did not ask again after Command Center decided" }).toBe(walkBefore + 1);
    await settle(page);
    expect(count("/ui-state/command-center"), "Command Center asked twice after its own action").toBe(before + 1);

    // The walkthrough runs triage; the server now names another pending approval.
    approvals = [{ id: "appr_b", project_id: "default", action_type_id: "escalate_work_order", requester: "x", parameters: {}, status: "PENDING", created_at: 2 }];
    before = count("/ui-state/command-center");
    await step(page, "w5").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect.poll(() => count("/ui-state/command-center"), { message: "Command Center did not ask again after the walkthrough ran a step" }).toBe(before + 1);
    await expect(governance.getByRole("button", { name: "Approve action" }), "Command Center still shows the approval it decided, not the one the server names now").toBeVisible();
    await expect(governance).toContainText("PENDING");

    // An approved escalation not yet run comes before a pending approval of another type.
    approvals = [{ id: "other", project_id: "default", action_type_id: "something_else", requester: "x", parameters: {}, status: "PENDING", created_at: 3 }];
    latest = { id: "appr_c", project_id: "default", action_type_id: "escalate_work_order", requester: "x", parameters: {}, status: "APPROVED", created_at: 2, consumed_at: null };
    await page.reload();
    await expect(governance.getByRole("button", { name: "Execute approved action" }),
      "Command Center shows another pending approval where the walkthrough's action step sends the person to execute").toBeVisible();

    // Ops' Approvals asks again after a run here; a decision there asks the walkthrough again, and Ops asks once.
    await page.unroute(isCommandCenter);
    await page.route((url) => url.pathname === "/approvals", (route) => route.fulfill({ json: { count: 1, limit: 500, total: 1,
      approvals: [{ id: "q1", project_id: "default", action_type_id: "type_q1", requester: "x", parameters: {}, status: "PENDING", created_at: 1, can_decide: true }] } }));
    await page.route((url) => /^\/approvals\/q1\/decision$/.test(url.pathname), (route) =>
      route.fulfill({ json: { id: "q1", project_id: "default", action_type_id: "type_q1", requester: "x", parameters: {}, status: "APPROVED", created_at: 1 } }));
    await page.goto("/workspace/ops?tab=approvals");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    const summaryBefore = count("/ops/summary");
    const listBefore = count("/approvals");
    await step(page, "w1").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect.poll(() => count("/ops/summary"), { message: "Ops' approvals did not ask again after the walkthrough ran a step" }).toBe(summaryBefore + 1);
    await expect.poll(() => count("/approvals")).toBe(listBefore + 1);
    await settle(page);
    const walk = count("/ui-state/walkthrough");
    const summaryNow = count("/ops/summary");
    await page.locator(".ops-approval-list article").first().getByRole("button", { name: "Approve" }).click();
    await expect.poll(() => count("/ui-state/walkthrough"), { message: "the walkthrough did not ask again after Ops decided" }).toBe(walk + 1);
    await settle(page);
    expect(count("/ops/summary"), "Ops asked twice after its own decision").toBe(summaryNow + 1);
  });

  test("answers land in turn; a failed read keeps the steps and says so; a refused or empty first answer says so; a chunk that will not load says so and Close still works", async ({ page }) => {
    const server = fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/ops");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    // A Refresh asked before a run answers after the run's newer answer.
    server.holdAsks = true;
    await panel(page).getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.heldAsks.length).toBe(1);
    server.holdAsks = false;
    server.afterRun = () => {
      const next = STEPS();
      next[4] = { ...next[4], status: "complete" };
      server.answer = PAGE(next, "w6");
    };
    await step(page, "w1").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect(step(page, "w5").locator(".shell-walkthrough-status")).toHaveText("complete");
    const stale = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui-state/walkthrough");
    await server.heldAsks.shift()!();
    await stale;
    await settle(page);
    expect(await step(page, "w5").locator(".shell-walkthrough-status").textContent(), "an older answer replaced the newer: triage reads active again").toBe("complete");

    // A re-ask that fails keeps the steps, says so, and leaves focus where it was, on a step's link:
    // asked by a click that moves no focus.
    const alertLine = panel(page).locator(".shell-walkthrough-alert");
    await step(page, "w2").getByRole("link").focus();
    server.failAsks = 500;
    await panel(page).locator(".shell-walkthrough-refresh").evaluate((button: HTMLButtonElement) => button.click());
    await expect(alertLine, "a failed refresh took the steps away, or said nothing").toHaveText(/^The walkthrough could not be refreshed: 500/);
    await expect(steps(page), "a failed refresh took the steps away").toHaveCount(8);
    await expect(step(page, "w2").getByRole("link"), "a failed refresh took focus from the step that held it").toBeFocused();

    // A run refused while reads fail too: both are said, the read's failure not hidden behind the run's.
    server.refuse = 500;
    server.refusal = "down";
    server.afterRun = null;
    await step(page, "w1").getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    await expect(alertLine, "a failed read after a refused run was not said").toHaveText(
      "“Start with sample data” did not run: 500 Internal Server Error: down The walkthrough could not be refreshed: 500 Internal Server Error: down");
    // A Refresh that lands clears both.
    server.refuse = 0;
    server.failAsks = 0;
    await panel(page).getByRole("button", { name: "Refresh" }).click();
    await expect(alertLine, "a run's refusal outlived a Refresh that landed").toHaveText("");

    // A first answer refused, and one without steps.
    server.failAsks = 403;
    server.failBody = JSON.stringify({ detail: { message: "Project permission 'view' is required", project_id: "default" } });
    await page.reload();
    await open(page);
    await expect(panel(page).locator(".shell-walkthrough-alert")).toHaveText("The walkthrough could not be loaded: 403 Forbidden: Project permission 'view' is required");
    server.failAsks = 0;
    server.answer = {};
    await panel(page).getByRole("button", { name: "Refresh" }).click();
    await expect(panel(page).locator(".shell-walkthrough-alert"), "an answer without steps was taken as steps").toHaveText("The walkthrough could not be loaded: the server sent no steps");

    // The code that will not load.
    server.answer = PAGE();
    await page.route(/\/assets\/WalkthroughPanel-[\w-]+\.js$/, (route) => route.abort());
    await page.reload();
    await open(page);
    await expect(panel(page).getByRole("alert"), "a chunk that failed to load said nothing").toHaveText(/The walkthrough could not load/);
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();
    await expect(panel(page)).toHaveCount(0);
  });

  test("keys typed in the walkthrough stay in it: Backspace and Ctrl+V do not reach the canvas behind; Escape closes it; Ctrl+J still opens Quicksearch; over the app, keys typed after a click on what it covers reach nothing there either, and Escape still closes it", async ({ page }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/workspace/workshop");
    const create = page.getByRole("button", { name: "Create draft" });
    await expect(create.or(page.locator(".visual-builder-shell")).first()).toBeVisible();
    if (await create.isVisible()) await create.click();
    await page.locator(".node-library-list button").first().click();
    const deleteNode = page.getByRole("button", { name: "Delete node", exact: true });
    await expect(deleteNode).toBeEnabled();
    const nodes = page.locator(".react-flow__node");
    const count = await nodes.count();
    expect(count, "the builder drew no node to keep").toBeGreaterThan(0);
    await page.keyboard.press("Control+c");
    await open(page);
    await step(page, "w2").getByRole("link").focus();
    for (const key of ["Control+v", "Control+d", "Backspace", "Delete"]) {
      await page.keyboard.press(key);
      await page.waitForTimeout(150);
      await expect(nodes, `${key} pressed in the walkthrough edited the canvas behind it`).toHaveCount(count);
    }
    await page.keyboard.press("Escape");
    await expect(panel(page)).toHaveCount(0);
    await open(page);
    await step(page, "w2").getByRole("link").focus();
    await page.keyboard.press("Control+j");
    await expect(page.getByRole("dialog", { name: "Quicksearch" }), "Ctrl+J in the walkthrough opened nothing").toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();

    // Over the app: a click on the inert app beside the panel leaves focus on the page.
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(deleteNode).toBeEnabled();
    await open(page);
    await page.mouse.click(1000, 400);
    expect(await focused(page), "the click on the covered app did not leave focus on the page, so this proves nothing").toBe("BODY");
    for (const key of ["Backspace", "Delete", "Control+v", "Control+d"]) {
      await page.keyboard.press(key);
      await page.waitForTimeout(150);
      await expect(nodes, `1280px: ${key} typed after a click on the covered app edited its canvas`).toHaveCount(count);
    }
    await page.keyboard.press("Escape");
    await expect(panel(page), "1280px: Escape with focus on the page did not close the walkthrough").toHaveCount(0);
  });

  test("dark tokens, contrast worked out, axe-clean open and confirming; the confirm is the page's light dialog, its words readable; forced colours keep the edge, the current mark and Run's edge", async ({ page }) => {
    fakeServer(page);
    for (const [width, height] of [[1280, 800], [1920, 1080]] as const) {
      await page.setViewportSize({ width, height });
      await page.goto("/workspace/ops");
      await open(page);
      await expect(steps(page)).toHaveCount(8);
      const look = await panel(page).evaluate((aside) => ({ background: getComputedStyle(aside).backgroundColor, width: Math.round(aside.getBoundingClientRect().width) }));
      expect(look, `${width}px: the walkthrough is not the dark 450px panel`).toEqual({ background: "rgb(28, 33, 39)", width: 450 });
      for (const [what, locator, selector] of [
        ["complete", step(page, "w1"), ".shell-walkthrough-status"], ["available", step(page, "w2"), ".shell-walkthrough-status"],
        ["active", step(page, "w5"), ".shell-walkthrough-status"], ["blocked", step(page, "w6"), ".shell-walkthrough-status"],
        ["a reason", step(page, "w6"), ".shell-walkthrough-reason"], ["Open", step(page, "w2"), ".shell-walkthrough-open"],
        ["the eyebrow", panel(page), ".shell-walkthrough-eyebrow"], ["the title", panel(page), ".shell-walkthrough-title"],
      ] as const) {
        const ratio = await ratioOnFill(locator, selector);
        expect(ratio, `${width}px: ${what} reads ${ratio.toFixed(2)}:1 on the panel, under 4.5`).toBeGreaterThanOrEqual(4.5);
      }
      expect(await ratioOnFill(step(page, "w1").getByRole("button"), null), `${width}px: Run's text is under 4.5:1 on its fill`).toBeGreaterThanOrEqual(4.5);
      // The ring is drawn outside Run, over its step: reached by Tab from Close, the first control.
      await panel(page).getByRole("button", { name: "Close the walkthrough" }).focus();
      await page.keyboard.press("Tab");
      await expect(step(page, "w1").getByRole("button")).toBeFocused();
      const ring = await step(page, "w1").evaluate((item) => {
        const button = item.querySelector("button")!;
        const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
        const luminance = (rgb: number[]) => rgb.slice(0, 3).map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4))
          .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
        const a = luminance(rgba(getComputedStyle(button).outlineColor));
        const b = luminance(rgba(getComputedStyle(item.closest(".shell-walkthrough")!).backgroundColor));
        return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      });
      expect(ring, `${width}px: the focus ring reads ${ring.toFixed(2)}:1 on the panel, under 3`).toBeGreaterThanOrEqual(3);
      expect(serious(await new AxeBuilder({ page }).include(".shell-walkthrough").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
        `${width}px: axe, with the walkthrough open`).toEqual([]);
      await step(page, "w1").getByRole("button").click();
      expect(serious(await new AxeBuilder({ page }).include(".shell-walkthrough-confirm").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
        `${width}px: axe, on the confirm`).toEqual([]);
      // axe passes text over the translucent backdrop, so the confirm's words are worked out here.
      const confirmBox = page.locator(".shell-walkthrough-confirm");
      await expect(page.locator(".shell-walkthrough .shell-walkthrough-confirm"), `${width}px: the confirm is drawn inside the panel, in its text and layer`).toHaveCount(0);
      for (const selector of ["h2", "p"]) {
        const ratio = await ratioOnFill(confirmBox, selector);
        expect(ratio, `${width}px: the confirm's ${selector} reads ${ratio.toFixed(2)}:1 on it, under 4.5`).toBeGreaterThanOrEqual(4.5);
      }
      expect(await confirmBox.evaluate((box) => parseFloat(getComputedStyle(box).paddingTop)), `${width}px: the confirm's words run to its edges`).toBeGreaterThanOrEqual(12);
      await page.keyboard.press("Escape");
    }
    await page.emulateMedia({ forcedColors: "active" });
    const edges = await panel(page).evaluate((aside) => ({
      width: parseFloat(getComputedStyle(aside).borderRightWidth), color: getComputedStyle(aside).borderRightColor,
      current: getComputedStyle(aside.querySelector('li[aria-current="step"]')!).borderLeftWidth,
      others: Array.from(aside.querySelectorAll("li:not([aria-current])")).map((item) => getComputedStyle(item).borderLeftWidth),
    }));
    expect(edges.width >= 1 && edges.color !== "rgba(0, 0, 0, 0)", `with forced colours the walkthrough has no edge: ${JSON.stringify(edges)}`).toBe(true);
    expect(edges.current === "3px" && edges.others.every((value) => value === "0px"), "with forced colours the current step is marked by colour alone").toBe(true);
    const runEdge = await step(page, "w1").getByRole("button").evaluate((button) => ({ width: parseFloat(getComputedStyle(button).borderTopWidth), style: getComputedStyle(button).borderTopStyle }));
    expect(runEdge.width >= 1 && runEdge.style !== "none", `with forced colours Run has no edge and reads as a word: ${JSON.stringify(runEdge)}`).toBe(true);
    await step(page, "w1").getByRole("button").focus();
    expect(await step(page, "w1").getByRole("button").evaluate((button) => getComputedStyle(button).outlineStyle), "with forced colours the focused Run has no ring").toBe("solid");
    await page.emulateMedia({ forcedColors: "none" });
    await page.goto("/workspace");
    await getStarted(page).click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  });

  test("the Walkthrough row in the narrow menu folds the menu, and so does Get started with the menu open, so a step's link gives focus to the toggle; Close gives focus to the toggle, or to Get started on Home; at 375 Tab stays in the sheet", async ({ page }) => {
    fakeServer(page);
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/workspace/ops");
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await row(page).click();
    await expect(panel(page)).toBeFocused();
    await expect(page.locator(".sidebar"), "768px: the menu stayed open over the walkthrough").not.toHaveClass(/navigation-open/);
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();
    await expect.poll(() => focused(page), { message: "768px: Close left focus on BODY" }).toBe("Open workspace navigation");
    await page.goto("/workspace");
    await getStarted(page).click();
    await expect(panel(page)).toBeVisible();
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).click();
    await expect(getStarted(page), "768px: on Home, Close did not give focus back to Get started").toBeFocused();
    // Get started reached with the menu open (it does not close as focus leaves it).
    await page.getByRole("button", { name: "Open workspace navigation" }).click();
    await expect(page.locator(".sidebar")).toHaveClass(/navigation-open/);
    await getStarted(page).focus();
    await page.keyboard.press("Enter");
    await expect(panel(page)).toBeVisible();
    await expect(page.locator(".sidebar"), "768px: Get started left the menu open under the sheet").not.toHaveClass(/navigation-open/);
    await step(page, "w2").getByRole("link").click();
    await expect(page).toHaveURL(/\/workspace\/imports$/);
    await expect.poll(() => focused(page), { message: "768px: a step's link after Get started with the menu open left focus on BODY" }).toBe("Open workspace navigation");

    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/workspace/ops");
    await open(page);
    await expect(steps(page)).toHaveCount(8);
    await panel(page).getByRole("button", { name: "Refresh" }).focus();
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => Boolean(document.activeElement?.closest(".shell-walkthrough")) || document.activeElement === document.body),
      "375px: Tab left the walkthrough for a control it covers").toBe(true);
    await panel(page).getByRole("button", { name: "Close the walkthrough" }).focus();
    await page.keyboard.press("Shift+Tab");
    expect(await page.evaluate(() => Boolean(document.activeElement?.closest(".shell-walkthrough")) || document.activeElement === document.body),
      "375px: Shift+Tab left the walkthrough for a control it covers").toBe(true);
  });

  test("the walkthrough walks the server's own steps: triage through its confirm, the approval in Ops' Approvals, and the action step follows", async ({ page }) => {
    test.setTimeout(150_000);
    await page.route((url) => url.pathname === "/api/v1/industrial/workflows/asset-reliability/workflow-state", (route) =>
      route.fulfill({ json: { project_id: "default", status: "NOT_CONFIGURED", steps: [], evidence_links: [], summary: { object_count: 0 } } }));
    expect((await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} })).ok()).toBeTruthy();
    // Every other pending approval decided first, so the steps can differ only by this walk.
    const listed = await (await page.request.get("/approvals?status=PENDING&limit=500")).json() as { approvals: Array<{ id: string; can_decide: boolean }> };
    for (const approval of listed.approvals.filter((item) => item.can_decide)) {
      await page.request.post(`/approvals/${approval.id}/decision`, { data: { actor: "h12", decision: "REJECTED", reason: "H12 walk" } });
    }
    await page.setViewportSize({ width: 1920, height: 1080 });
    const answered = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui-state/walkthrough");
    await page.goto("/workspace/ops");
    await open(page);
    const first = await (await answered).json() as { steps: Array<{ id: string; label: string; status: string; reason: string | null; evidence_id?: string }> };
    const server = await (await page.request.get("/ui-state/command-center")).json() as { workflow: { steps: Array<{ label: string; status: string }> } };
    const drawn = await steps(page).evaluateAll((items) => items.map((item) => [
      item.querySelector(".shell-walkthrough-label")?.textContent, item.querySelector(".shell-walkthrough-status")?.textContent]));
    expect(drawn, "the walkthrough says other steps than Command Center's").toEqual(server.workflow.steps.map((item) => [item.label, item.status]));
    // Earlier tests may have left the escalation approved and run: triage is then done, and may be run again.
    expect(first.steps.find((item) => item.id === "triage")?.reason, "triage cannot be taken by this session").toBeNull();

    // Triage, through the confirm, on the real server.
    const triage = panel(page).getByRole("button", { name: "Run Run reliability triage" });
    const after = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui-state/walkthrough");
    await triage.click();
    await page.getByRole("dialog").getByRole("button", { name: "Run", exact: true }).click();
    const staged = await (await after).json() as { steps: Array<{ id: string; label: string; status: string; evidence_id?: string }> };
    const approval = staged.steps.find((item) => item.id === "approval")!;
    expect(approval.status, "after triage the approval step is not active").toBe("active");
    await expect(step(page, "approval").locator(".shell-walkthrough-status")).toHaveText("active");

    // The approval step opens Ops' Approvals, with that approval in it; approving it moves the walkthrough on.
    await panel(page).getByRole("link", { name: /^Open Approve governed action/ }).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    const mine = page.locator(`.ops-approval-list article[data-approval="${approval.evidence_id}"]`);
    await expect(mine, "Ops' Approvals does not list the approval the walkthrough names").toHaveCount(1);
    const moved = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui-state/walkthrough");
    await mine.getByRole("button", { name: "Approve" }).click();
    await moved;
    await expect(step(page, "action").locator(".shell-walkthrough-status"),
      "the walkthrough still says approval active after Ops decided it").toHaveText("active");
  });
});
