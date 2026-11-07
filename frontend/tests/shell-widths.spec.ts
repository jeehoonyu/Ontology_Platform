import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";

/**
 * The screen you get at the width you have. S1 of `GOAL_SHELL_2026-09-23.md`.
 *
 * The pane and movement goals were judged on four widths -- 375, 768, 1280,
 * 1600 -- and a render sweep at the same four. Opened at 1000, 1024 and 1100,
 * the built app was a dark bar with the brand centred in it: two media queries
 * disagree on that band, and neither width the sweep visits is in it. A sweep at
 * four widths is a claim about four widths.
 *
 * So this walks the widths from 320 to 1920, landing on each breakpoint the
 * stylesheet declares and on either side of it, plus 1024 and 1366, which are
 * what real screens are. At every width, on every screen with panes:
 *
 *  1. the workspace begins in the top half of the first viewport -- a first
 *     screen that is mostly sidebar is the defect, not only one that is all of it;
 *  2. the canvas is the widest pane in the pane row, and the pane host fills the
 *     workspace it sits in to within the gutter, so no empty track sits beside it;
 *  3. no pane title is clipped: its `scrollWidth` equals its `clientWidth`.
 *
 * Each width is a soft step, so one run reports every width that fails rather
 * than the first. The list is here, in one place, so the next width is one line.
 */
export const SHELL_WIDTHS = [
  320, 375, 640, 700, 760, 768, 900, 901, 1000, 1024,
  1100, 1101, 1200, 1280, 1366, 1500, 1600, 1920,
];

/**
 * The collapsed copies (GOAL_HOME H14): every describe whose result can depend on the sidebar's
 * width runs again with the sidebar collapsed to its rail, the state this browser keeps, at the widths
 * where the class acts, and at 1100, where a stored collapse must leave the bar as it is. A guard after
 * every load holds that the rail is there, so a copy never measures the expanded shell twice.
 */
const RAIL_KEY = "ontology.sidebar.collapsed";
const titled = (title: string, collapsed: boolean) => (collapsed ? `${title}, with the sidebar collapsed` : title);
const widthsFor = (list: readonly number[], collapsed: boolean) => (collapsed ? [1100, ...list.filter((width) => width >= 1101)] : [...list]);
async function collapseByStorage(page: Page) {
  await page.addInitScript((key) => window.localStorage.setItem(key, "1"), RAIL_KEY);
}
/** True where the rail acts and stands; false at 1100, where it checks the bar and the step ends. */
async function railGuard(page: Page, width: number): Promise<boolean> {
  const at = await page.evaluate(() => {
    const sidebar = document.querySelector(".sidebar")!.getBoundingClientRect();
    const main = document.querySelector("main.workspace")!.getBoundingClientRect();
    // The shell's width, not the root's: where the page keeps its scrollbar's gutter (a header
    // with tabs, at 1100 and below), this browser, which hides its scrollbars, still lays the
    // page out 15px short of the root's clientWidth.
    return { width: sidebar.width, right: sidebar.right, mainLeft: main.left, page: document.querySelector(".app-shell")!.clientWidth,
             rail: parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--shell-rail-width")),
             toggle: Boolean(document.querySelector(".shell-collapse")?.getClientRects().length) };
  });
  if (width <= 1100) {
    expect(!at.toggle && Math.abs(at.width - at.page) <= 1, `${width}px collapsed: the bar is not the expanded bar`).toBe(true);
    return false;
  }
  expect(at.width, `${width}px collapsed: the sidebar is ${Math.round(at.width)}px, not the ${at.rail}px rail: the stored state did nothing, so this sweep would measure the expanded shell`).toBe(at.rail);
  expect(Math.abs(at.mainLeft - at.right), `${width}px collapsed: the workspace starts ${Math.round(at.mainLeft - at.right)}px right of the rail`).toBeLessThanOrEqual(1);
  return true;
}

/** 1024 and 1366 are measured at the height those screens have. */
const heightAt = (width: number) => (width === 1024 || width === 1366 ? 768 : 700);

/** Allowance for the page's own padding and the pane host's borders. */
const GUTTER_PX = 24;

const SCREENS: Array<{ name: string; route: string; canvas: string; surface: string;
                       prepare?: (page: Page) => Promise<void> }> = [
  { name: "pipeline builder", route: "/workspace/pipeline", canvas: "Pipeline", surface: ".pipeline-canvas" },
  { name: "ontology manager", route: "/workspace/ontology", canvas: "Object type", surface: ".manager-surface" },
  {
    name: "workshop",
    route: "/workspace/workshop",
    canvas: "Canvas",
    surface: ".visual-flow-canvas",
    prepare: async (page) => {
      const draft = page.getByRole("button", { name: "Create draft" });
      await expect(draft.or(page.locator(".pane-host")).first()).toBeVisible();
      if (await draft.isVisible()) await draft.click();
    },
  },
];

interface Reading {
  surfaceWidth: number;
  paneContent: number;
  viewportHeight: number;
  workspaceTop: number;
  workspaceContent: number;
  hostWidth: number;
  canvasWidth: number;
  widestOther: { title: string; width: number };
  clipped: Array<{ title: string; scroll: number; client: number }>;
}

async function read(page: Page, canvas: string, surface: string): Promise<Reading> {
  return page.evaluate(([canvasTitle, surfaceSelector]) => {
    window.scrollTo(0, 0);
    const workspace = document.querySelector("main.workspace") as HTMLElement;
    const style = getComputedStyle(workspace);
    const content = workspace.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const host = document.querySelector(".pane-host") as HTMLElement;
    const rowPanes = Array.from(document.querySelectorAll<HTMLElement>(".pane-host-row .pane"));
    const width = (element: HTMLElement) => element.getBoundingClientRect().width;
    const canvasPane = rowPanes.find((pane) => pane.getAttribute("aria-label") === canvasTitle);
    const others = rowPanes.filter((pane) => pane !== canvasPane)
      .map((pane) => ({ title: pane.getAttribute("aria-label") || "", width: width(pane) }))
      .sort((a, b) => b.width - a.width);
    const clipped = Array.from(document.querySelectorAll<HTMLElement>(".pane .pane-header strong"))
      .filter((title) => title.scrollWidth > title.clientWidth)
      .map((title) => ({ title: title.textContent || "", scroll: title.scrollWidth, client: title.clientWidth }));
    // The thing a person works on, inside the pane that holds it. S3 made the pane
    // the widest; the pipeline's canvas then sat in a 236px grid track inside it,
    // with the rest of the pane blank beside it, because the pane was measured and
    // the canvas was not.
    const body = canvasPane?.querySelector(".pane-body") as HTMLElement | null;
    const bodyStyle = body ? getComputedStyle(body) : null;
    const paneContent = body && bodyStyle
      ? body.clientWidth - parseFloat(bodyStyle.paddingLeft) - parseFloat(bodyStyle.paddingRight) : 0;
    const surfaceElement = canvasPane?.querySelector(surfaceSelector) as HTMLElement | null;
    return {
      surfaceWidth: surfaceElement ? width(surfaceElement) : 0,
      paneContent,
      viewportHeight: window.innerHeight,
      workspaceTop: workspace.getBoundingClientRect().top + window.scrollY,
      workspaceContent: content,
      hostWidth: host ? width(host) : 0,
      canvasWidth: canvasPane ? width(canvasPane) : 0,
      widestOther: others[0] || { title: "(none)", width: 0 },
      clipped,
    };
  }, [canvas, surface] as const);
}

for (const collapsed of [false, true]) {
test.describe(titled("every screen with panes, at every width in the list", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  for (const screen of SCREENS) {
    test(`the ${screen.name} holds its layout at every width${collapsed ? ", with the sidebar collapsed" : ""}`, async ({ page }, testInfo) => {
      test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets every viewport itself.");
      test.setTimeout(240_000);
      const bootstrap = await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} });
      expect(bootstrap.ok(), "the scenario did not bootstrap").toBeTruthy();

      await page.setViewportSize({ width: 1280, height: 900 });
      await page.goto(screen.route);
      await screen.prepare?.(page);
      await expect(page.getByRole("button", { name: "Reset panes" })).toBeVisible();
      // The default arrangement is what is judged; a layout left by another test
      // would measure that test's choices.
      await page.getByRole("button", { name: "Reset panes" }).click();

      for (const width of widthsFor(SHELL_WIDTHS, collapsed)) {
        await test.step(`${width}px`, async () => {
          await page.setViewportSize({ width, height: heightAt(width) });
          await page.reload();
          await screen.prepare?.(page);
          await expect(page.locator(".pane-host-row .pane").first()).toBeVisible();
          if (collapsed && !(await railGuard(page, width))) return;
          const tag = collapsed ? `${width}px collapsed` : `${width}px`;
          const at = await read(page, screen.canvas, screen.surface);

          expect.soft(at.workspaceTop,
            `${tag}: the workspace begins at ${at.workspaceTop}px of a ${at.viewportHeight}px first screen`)
            .toBeLessThanOrEqual(at.viewportHeight / 2);

          expect.soft(at.canvasWidth, `${tag}: the ${screen.canvas} pane is not on the screen`).toBeGreaterThan(0);
          expect.soft(at.canvasWidth,
            `${tag}: ${screen.canvas} is ${Math.round(at.canvasWidth)}px, narrower than ` +
            `${at.widestOther.title} at ${Math.round(at.widestOther.width)}px`)
            .toBeGreaterThanOrEqual(at.widestOther.width - 1);
          expect.soft(at.paneContent - at.surfaceWidth,
            `${tag}: the ${screen.canvas} surface is ${Math.round(at.surfaceWidth)}px of the ` +
            `${Math.round(at.paneContent)}px its pane holds; the rest is blank beside it`)
            .toBeLessThanOrEqual(GUTTER_PX);
          expect.soft(at.workspaceContent - at.hostWidth,
            `${tag}: the pane host is ${Math.round(at.hostWidth)}px of ${Math.round(at.workspaceContent)}px ` +
            `the workspace has; the rest is a track nothing fills`)
            .toBeLessThanOrEqual(GUTTER_PX);

          expect.soft(at.clipped,
            `${tag}: pane titles clipped: ` +
            at.clipped.map((clip) => `${clip.title} (${clip.scroll} in ${clip.client})`).join(", "))
            .toEqual([]);
        });
      }
    });
  }
});
}

/**
 * The walkthrough open (GOAL_HOME H12). Where it is docked, from 1680px, it is a column of the
 * shell and each screen keeps S1 in what is left: the same four assertions. 1680 is measured, and
 * tested with the list: docked at 1600 the Workshop's canvas is 254px beside its 310px Inspector.
 * Below that it covers
 * the app, which goes inert while it is open; there the canvas-widest rule is not claimed, and
 * what stays in sight beside the panel is measured and recorded, each pane's width less what the
 * panel covers (decision EW, the owner's).
 */
const DOCKED_FROM = 1680;
const OPEN_WIDTHS = [...SHELL_WIDTHS, DOCKED_FROM].sort((a, b) => a - b);
for (const collapsed of [false, true]) {
test.describe(titled("every screen with panes, with the walkthrough open", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  for (const screen of SCREENS) {
    test(`the ${screen.name} holds its layout with the walkthrough open${collapsed ? ", with the sidebar collapsed" : ""}`, async ({ page }, testInfo) => {
      test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets every viewport itself.");
      test.setTimeout(300_000);
      const bootstrap = await page.request.post("/scenarios/asset-reliability/bootstrap", { data: {} });
      expect(bootstrap.ok(), "the scenario did not bootstrap").toBeTruthy();
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.goto(screen.route);
      await screen.prepare?.(page);
      await page.getByRole("button", { name: "Reset panes" }).click();
      const covered: string[] = [];

      for (const width of widthsFor(OPEN_WIDTHS, collapsed)) {
        await test.step(`${width}px`, async () => {
          await page.setViewportSize({ width, height: heightAt(width) });
          await page.reload();
          await screen.prepare?.(page);
          await expect(page.locator(".pane-host-row .pane").first()).toBeVisible();
          if (collapsed && !(await railGuard(page, width))) return;
          if (width <= 1100) await page.getByRole("button", { name: "Open workspace navigation" }).click();
          await page.locator(".shell-walkthrough-row").click();
          const panel = page.getByRole("complementary", { name: "Walkthrough" });
          await expect(panel).toBeVisible();
          if (width >= DOCKED_FROM) {
            if (collapsed) {
              const beside = await page.evaluate(() => [document.querySelector("main.workspace")!.getBoundingClientRect().left,
                parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--shell-rail-width")) + 450]);
              expect.soft(Math.abs(beside[0] - beside[1]), `${width}px collapsed: the docked walkthrough is not beside the rail`).toBeLessThanOrEqual(1);
            }
            const at = await read(page, screen.canvas, screen.surface);
            expect.soft(at.workspaceTop, `${width}px${collapsed ? " collapsed" : ""} open: the workspace begins at ${at.workspaceTop}px of ${at.viewportHeight}px`)
              .toBeLessThanOrEqual(at.viewportHeight / 2);
            expect.soft(at.canvasWidth,
              `${width}px${collapsed ? " collapsed" : ""} open: ${screen.canvas} is ${Math.round(at.canvasWidth)}px, narrower than ` +
              `${at.widestOther.title} at ${Math.round(at.widestOther.width)}px`)
              .toBeGreaterThanOrEqual(at.widestOther.width - 1);
            expect.soft(at.paneContent - at.surfaceWidth,
              `${width}px${collapsed ? " collapsed" : ""} open: the ${screen.canvas} surface is ${Math.round(at.surfaceWidth)}px of ${Math.round(at.paneContent)}px`)
              .toBeLessThanOrEqual(GUTTER_PX);
            expect.soft(at.workspaceContent - at.hostWidth,
              `${width}px${collapsed ? " collapsed" : ""} open: the pane host is ${Math.round(at.hostWidth)}px of ${Math.round(at.workspaceContent)}px`)
              .toBeLessThanOrEqual(GUTTER_PX);
            expect.soft(at.clipped, `${width}px${collapsed ? " collapsed" : ""} open: pane titles clipped: ` +
              at.clipped.map((clip) => `${clip.title} (${clip.scroll} in ${clip.client})`).join(", ")).toEqual([]);
            return;
          }
          // Covered: the app is inert behind the panel, and what shows beside it is recorded.
          expect.soft(await page.locator("main.workspace").evaluate((main) => main.inert),
            `${width}px: the walkthrough covers the app and the app is not inert, so Tab reaches what it hides`).toBe(true);
          const seen = await page.evaluate((canvasTitle) => {
            const cover = document.querySelector(".shell-walkthrough")!.getBoundingClientRect();
            const visible = (rect: DOMRect) => Math.max(0, rect.width - Math.max(0, Math.min(rect.right, cover.right) - Math.max(rect.left, cover.left)));
            return Array.from(document.querySelectorAll<HTMLElement>(".pane-host-row .pane"))
              .map((pane) => ({ title: pane.getAttribute("aria-label") || "", canvas: pane.getAttribute("aria-label") === canvasTitle,
                                shown: Math.round(visible(pane.getBoundingClientRect())) }));
          }, screen.canvas);
          const canvasShown = seen.find((pane) => pane.canvas)?.shown ?? 0;
          const widest = Math.max(0, ...seen.filter((pane) => !pane.canvas).map((pane) => pane.shown));
          if (canvasShown < widest) covered.push(`${width}: ${screen.canvas} ${canvasShown}px in sight beside ${widest}px`);
        });
      }
      testInfo.annotations.push({ type: collapsed ? "walkthrough-covers-collapsed" : "walkthrough-covers", description: covered.join("; ") || "nothing" });
      console.log(`${collapsed ? "H14" : "H12"} ${screen.name}${collapsed ? " collapsed" : ""}, covered below ${DOCKED_FROM}px: ${covered.join("; ") || "the canvas is the widest in sight at every width"}`);
    });
  }
});
}

/**
 * The full-height pages end at the first screen's bottom. H1 of `GOAL_HOME_2026-10-01.md`.
 *
 * The pipeline page is the viewport's height less what stands above it, and the
 * builders' canvas likewise, and both numbers counted the workflow strip. When the
 * strip went, each was measured again rather than shortened by the strip's height.
 * The pipeline's 142px had been 19px short of what stood above it, so the page ran
 * 19px past the bottom at every height; it was 106px then, and is the screen's whole
 * height since GOAL_HOME H9 took the status bar into the sidebar. The builders' 195px
 * sized a grid track that had held nothing since the canvas moved onto panes, 620 to
 * 885px of empty ground below the panes at every width; the track is gone. The canvas's
 * 330px was 279px after the strip and is 173px after the bar, so on a wide screen it
 * reaches the bottom.
 *
 * From 1101 the workspace scrolls by itself, so the pipeline page meets its bottom at
 * any height its 620px floor allows. The builder is judged at every width.
 */
const TALL_SCREENS = [[1101, 900], [1366, 768], [1920, 1080]] as const;

for (const collapsed of [false, true]) {
test.describe(titled("the full-height pages end at the first screen's bottom", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Runs once; these tests set every viewport themselves.");
  });

  test(titled("the pipeline page meets the bottom of the first screen", collapsed), async ({ page }) => {
    for (const [width, height] of TALL_SCREENS) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/pipeline");
        await expect(page.locator(".pipeline-workbench-page .pane-host-row .pane").first()).toBeVisible();
        if (collapsed) await railGuard(page, width);
        const at = await page.evaluate(() => {
          const workspace = document.querySelector("main.workspace") as HTMLElement;
          const box = (document.querySelector(".pipeline-workbench-page") as HTMLElement).getBoundingClientRect();
          return { past: Math.round(box.bottom - window.innerHeight), scroll: workspace.scrollHeight - workspace.clientHeight };
        });
        expect.soft(Math.abs(at.past),
          `${width}x${height}: the pipeline page ends ${Math.abs(at.past)}px ${at.past > 0 ? "past" : "short of"} the first screen's bottom`)
          .toBeLessThanOrEqual(1);
        expect.soft(at.scroll, `${width}x${height}: the workspace scrolls ${at.scroll}px below the pipeline page`)
          .toBeLessThanOrEqual(1);
      });
    }
  });

  test(titled("the builder ends with its panes at every width, and its canvas reaches the bottom", collapsed), async ({ page }) => {
    test.setTimeout(180_000);
    const open = async () => {
      await page.goto("/workspace/workshop");
      const draft = page.getByRole("button", { name: "Create draft" });
      await expect(draft.or(page.locator(".visual-builder-panes .pane-host")).first()).toBeVisible();
      if (await draft.isVisible()) await draft.click();
      await expect(page.locator(".visual-builder-panes .visual-flow-canvas")).toBeVisible();
    };
    const measure = () => page.evaluate(() => {
      const shell = (document.querySelector(".visual-builder-shell") as HTMLElement).getBoundingClientRect();
      const panes = (document.querySelector(".visual-builder-panes") as HTMLElement).getBoundingClientRect();
      const canvas = (document.querySelector(".visual-builder-panes .visual-flow-canvas") as HTMLElement).getBoundingClientRect();
      return { below: Math.round(shell.bottom - panes.bottom), canvasPast: Math.round(canvas.bottom - window.innerHeight) };
    });

    for (const width of widthsFor(SHELL_WIDTHS, collapsed)) {
      await test.step(`${width}px`, async () => {
        await page.setViewportSize({ width, height: heightAt(width) });
        await open();
        if (collapsed && !(await railGuard(page, width))) return;
        const at = await measure();
        expect.soft(at.below, `${width}px: the builder has ${at.below}px of empty ground below its panes`)
          .toBeLessThanOrEqual(1);
      });
    }

    await test.step("1920x1080", async () => {
      await page.setViewportSize({ width: 1920, height: 1080 });
      await open();
      const at = await measure();
      expect.soft(Math.abs(at.canvasPast),
        `1920x1080: the canvas ends ${Math.abs(at.canvasPast)}px ${at.canvasPast > 0 ? "past" : "short of"} the first screen's bottom`)
        .toBeLessThanOrEqual(2);
    });
  });

  // The notices floated at a fixed height from the top of the window, over the status bar;
  // that height counted the strip, then the bar. With both gone they float at the window's
  // foot, centred over the workspace (GOAL_HOME H9), and each can be dismissed in one press.
  // Measured at seventeen widths from 640 to 1920, a notice covers a control only in a narrow
  // band: from 1101 to about 1150, where the workspace's centre column is the builder canvas's
  // zoom buttons and Ontology Manager's pane splitter, which runs the screen's height; and at
  // 768 on Ontology Manager's health page, over its filter chips. There it covers them until
  // dismissed: that is decision BA, the owner's to settle, and what these tests hold there is
  // the dismissal. A builder says "Live collaboration connected." when it opens, so its notice
  // is there to measure; Ontology Manager's health page says what a check found.
  const COVERS_IN = collapsed ? { builder: [] as number[], ontology: [768] } : { builder: [1101], ontology: [768, 1101] };
  const dismissed = async (page: Page, notice: ReturnType<Page["locator"]>, size: string) => {
    const dismiss = notice.getByRole("button", { name: "Dismiss message" });
    await expect(dismiss, `${size}: the notice has no way to dismiss it`).toBeVisible();
    await dismiss.click();
    await expect(notice, `${size}: the notice cannot be dismissed`).toBeHidden();
  };
  const coveredBy = (notice: ReturnType<Page["locator"]>) => notice.evaluate((element) => {
    const own = element.getBoundingClientRect();
    return Array.from(document.querySelectorAll<HTMLElement>(
      ["button", "select", "input", "a", "[role='tab']", ".react-flow__node"]
        .flatMap((what) => [`main.workspace ${what}`, `.sidebar ${what}`]).join(", ")))
      .filter((control) => !element.contains(control))
      .filter((control) => {
        const box = control.getBoundingClientRect();
        return box.width > 0 && box.height > 0 && box.left < own.right && box.right > own.left
          && box.top < own.bottom && box.bottom > own.top;
      })
      .map((control) => control.getAttribute("aria-label") || control.textContent?.trim() || control.tagName);
  });

  test(titled("Ontology Manager's notice covers no control outside the band, and is dismissed in one press", collapsed), async ({ page }) => {
    const type = `notice_type_${Date.now()}`;
    const created = await page.request.post("/object-types", { data: { id: type, display_name: type, description: "", properties: { name: { type: "string" } } } });
    expect(created.ok(), await created.text()).toBeTruthy();
    for (const [width, height] of ([[768, 1024], [1024, 768], [1101, 900], [1280, 900], [1920, 1080]] as const).filter(([size]) => !collapsed || size >= 1100)) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto(`/workspace/ontology?type=${type}&page=health_center`);
        if (collapsed) await railGuard(page, width);
        await page.getByRole("button", { name: "Run health check" }).click();
        const notice = page.locator(".operation-message");
        await expect(notice, "the health check gave no notice to measure").toContainText("Health evaluation completed");
        if (!COVERS_IN.ontology.includes(width)) {
          const covered = await coveredBy(notice);
          expect.soft(covered, `${width}x${height}: the notice covers ${covered.join(", ")}`).toEqual([]);
        }
        await dismissed(page, notice, `${width}x${height}`);
      });
    }
  });

  test(titled("a builder's notice covers no control outside the band, and is dismissed in one press", collapsed), async ({ page }) => {
    for (const [width, height] of ([[768, 1024], [1024, 768], [1101, 900], [1280, 900], [1920, 1080]] as const).filter(([size]) => !collapsed || size >= 1100)) {
      await test.step(`${width}x${height}`, async () => {
        await page.setViewportSize({ width, height });
        await page.goto("/workspace/workshop");
        if (collapsed) await railGuard(page, width);
        const draft = page.getByRole("button", { name: "Create draft" });
        await expect(draft.or(page.locator(".visual-builder-panes .pane-host")).first()).toBeVisible();
        if (await draft.isVisible()) await draft.click();
        const notice = page.locator(".operation-message");
        await expect(notice, "the builder opened without a notice to measure").toBeVisible();
        if (!COVERS_IN.builder.includes(width)) {
          const covered = await coveredBy(notice);
          expect.soft(covered, `${width}x${height}: the notice covers ${covered.join(", ")}`).toEqual([]);
        }
        await dismissed(page, notice, `${width}x${height}`);
      });
    }
  });
});
}

/**
 * Data & Media does not scroll sideways, and says each upload route whole.
 *
 * Each upload panel names the route it posts to in a `<code>` inside a
 * `.summary-list`, a grid whose one column was `auto`. An auto track grows to its
 * widest item's min-content, and a route has nowhere to break, so with a dataset
 * selected the column was the route plus its paragraph's padding and
 * `main.workspace` scrolled sideways: 31px at 320, 1px at 350, measured 2026-09-26.
 * A media set's id is a 32-character uuid unless it is given one, so its route
 * was wider still: it scrolled the workspace at 1101 too, where the two panels
 * sit side by side, and at 1200 ran out of its panel without scrolling anything.
 * Clipping the route would pass a scroll check and hide the one thing the
 * paragraph is there to say, so the route is read back whole and every line of
 * its text must sit inside the list that holds it.
 */
for (const collapsed of [false, true]) {
test.describe(titled("Data & Media at every width in the list", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  test(titled("does not scroll sideways, and shows each upload route whole", collapsed), async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets every viewport itself.");
    test.setTimeout(240_000);
    const stamp = Date.now();
    const dataset = { id: `sideways_dataset_${stamp}`, name: `Sideways dataset ${stamp}` };
    const mediaSet = { id: randomUUID().replace(/-/g, ""), name: `Sideways media ${stamp}` };
    const created = await page.request.post("/data-assets", { data: {
      id: dataset.id, project_id: "default", display_name: dataset.name, kind: "dataset",
      asset_schema: { name: "string" }, records: [{ name: "one" }],
    } });
    expect(created.ok(), await created.text()).toBeTruthy();
    const createdSet = await page.request.post("/media-sets", { data: {
      id: mediaSet.id, display_name: mediaSet.name, media_type: "document",
    } });
    expect(createdSet.ok(), await createdSet.text()).toBeTruthy();
    const routes = [`/data-assets/${dataset.id}/upload`, `/media-sets/${mediaSet.id}/items/upload`];

    for (const width of widthsFor(SHELL_WIDTHS, collapsed)) {
      await test.step(`${width}px`, async () => {
        await page.setViewportSize({ width, height: heightAt(width) });
        await page.goto("/workspace/data-media");
        if (collapsed && !(await railGuard(page, width))) return;
        // Each section selects its first entry by itself; these are selected by name,
        // and the class is waited for so a click mid-render cannot land on another row.
        for (const name of [dataset.name, mediaSet.name]) {
          const row = page.getByRole("button", { name });
          await row.click();
          await expect(row).toHaveClass(/selected/);
        }
        for (const route of routes) await expect(page.locator("code", { hasText: route })).toBeVisible();

        const at = await page.evaluate((expected) => {
          const workspace = document.querySelector("main.workspace") as HTMLElement;
          const codes = Array.from(workspace.querySelectorAll("code"));
          return {
            overflow: workspace.scrollWidth - workspace.clientWidth,
            routes: expected.map((route) => {
              const code = codes.find((candidate) => candidate.textContent === route);
              if (!code) return { route, whole: false, outside: 0 };
              // The text's own lines, not the element's box: a code clipped to its
              // box would keep its box inside the list and its text past it.
              const text = document.createRange();
              text.selectNodeContents(code);
              const edge = (code.closest(".summary-list") as HTMLElement).getBoundingClientRect().right;
              const rights = Array.from(text.getClientRects()).map((line) => line.right);
              return { route, whole: true, outside: Math.round(Math.max(0, ...rights.map((right) => right - edge))) };
            }),
          };
        }, routes);

        expect.soft(at.overflow, `${width}px: the workspace scrolls ${at.overflow}px sideways`).toBeLessThanOrEqual(0);
        for (const route of at.routes) {
          expect.soft(route.whole, `${width}px: ${route.route} is not on the page whole`).toBe(true);
          expect.soft(route.outside, `${width}px: ${route.route} runs ${route.outside}px past its list`)
            .toBeLessThanOrEqual(0);
        }
      });
    }
  });
});
}

const badge = (page: Page) => page.locator(".workbench-status-strip .badge");
const isPageState = (url: URL) => url.pathname === "/ui-state/pipeline";

/** A pipeline of its own, opened from the Outputs pane with nothing preselected. */
async function openFixture(page: Page, name = `Strip fixture ${Date.now()}`) {
  const suffix = `${Date.now()}`;
  const created = await page.request.post("/pipeline-builder/graphs", { data: {
    id: `strip_fixture_${suffix}`, display_name: name,
    nodes: [{ id: "input", type: "input_dataset", config: {} }], edges: [],
  } });
  expect(created.ok(), `the fixture pipeline was not created: ${created.status()}`).toBeTruthy();
  await page.route(isPageState, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), selected_canvas: null } });
  });
  await page.goto("/workspace/pipeline");
  await expect(badge(page)).toHaveText("No pipeline selected");
  const row = page.locator(".output-rail .resource-row").filter({ hasText: name });
  await expect(row).toBeVisible();
  return { row };
}

/**
 * A badge says what is true. S5 of `GOAL_SHELL_2026-09-23.md`.
 *
 * The pipeline builder's status strip read `canvas?.validation.status || "loading"`,
 * so with no pipeline selected, and after a canvas failed to load, it said loading
 * while nothing was. Each state is reached with a response the test controls,
 * because which pipeline a fresh database selects depends on what earlier tests made.
 */
test.describe("the pipeline status strip says what is true", () => {
  const isCanvas = (url: URL) => /^\/ui-state\/pipeline\/[^/]+\/canvas$/.test(url.pathname);

  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Runs once; the strip is the same at every width.");
  });

  test("with no pipeline selected the strip says so, not loading", async ({ page }) => {
    await page.route(isPageState, async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      await route.fulfill({ response, json: { ...body, selected_canvas: null } });
    });
    await page.goto("/workspace/pipeline");
    await expect(badge(page), "the strip claims something is loading when no pipeline is selected")
      .toHaveText("No pipeline selected");
  });

  test("while the page itself loads the strip says loading, not that nothing is selected", async ({ page }) => {
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(isPageState, async (route) => {
      await held;
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...(await response.json()), selected_canvas: null } });
    });
    await page.goto("/workspace/pipeline");
    await expect(badge(page), "the strip says nothing is selected before it knows").toHaveText("loading");
    release();
    await expect(badge(page)).toHaveText("No pipeline selected");
    // A page-state request still in the handler when the test ends is not this test's.
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("while a canvas loads the strip says loading, and then what the canvas says", async ({ page }) => {
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    let status = "";
    await page.route(isCanvas, async (route) => {
      await held;
      const response = await route.fetch();
      status = (await response.json())?.validation?.status || "";
      await route.fulfill({ response });
    });
    const { row } = await openFixture(page);
    await row.click();
    await expect(badge(page), "a canvas on its way is not said to be loading").toHaveText("loading");

    release();
    await expect.poll(() => status, { message: "the canvas was never requested" }).not.toBe("");
    await expect(badge(page), "the strip still says loading after the canvas arrived").toHaveText(status);
    await expect(badge(page)).not.toHaveText("loading");
    // Selecting the pipeline selects its first node, and that second canvas request can still be
    // in the handler when the test ends: late in a full run its fetch outlived the page, and the
    // disposed response failed a test that had passed. What it would answer is not this test's.
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a canvas that failed to load is not said to be loading", async ({ page }) => {
    await page.route(isCanvas, (route) => route.fulfill({ status: 500, json: { detail: "held back by the test" } }));
    const { row } = await openFixture(page);
    await row.click();
    await expect(badge(page), "a failed canvas still reads as loading").toHaveText("Canvas failed to load");
  });
});

/**
 * The pipeline's name is read whole and stays off the buttons beside it, however long.
 *
 * The header's title is whatever someone named the pipeline. A 150-character name with
 * no spaces kept its full width: from 641 to 1100 and from 1500 it printed over the
 * action buttons, and at the other widths it ran out of the header and was cut, with no
 * ellipsis or anything else to say part of it was gone -- a silent truncation, which
 * `docs/TABLE_TRUNCATION.md` counts as a defect wherever a screen shows part of what it
 * was given. At every width in the list, this reads each line of the name, and the
 * Batch badge after it, against every control in the header's button row and against
 * the header's own box.
 */
for (const collapsed of [false, true]) {
test.describe(titled("the pipeline header keeps a long name whole and off its buttons", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  test(titled("a 150-character name without spaces, at every width in the list", collapsed), async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets every viewport itself.");
    test.setTimeout(120_000);
    const name = `Unbroken${Date.now()}`.padEnd(150, "x");
    const { row } = await openFixture(page, name);
    await row.click();
    const header = page.locator(".pipeline-workbench-page .workspace-header");
    await expect(header.locator("strong")).toHaveText(name);

    for (const width of widthsFor(SHELL_WIDTHS, collapsed)) {
      await test.step(`${width}px`, async () => {
        // A resize, not a reload: the page state is held with nothing selected, so a
        // reload would put the fixture away. The header answers to CSS alone.
        await page.setViewportSize({ width, height: heightAt(width) });
        if (collapsed && !(await railGuard(page, width))) return;
        const at = await header.evaluate((element) => {
          const title = element.querySelector(":scope > div:first-child strong") as HTMLElement;
          const tag = element.querySelector(":scope > div:first-child span") as HTMLElement;
          const range = document.createRange();
          range.selectNodeContents(title);
          const lines = Array.from(range.getClientRects());
          const parts = [...lines.map((line, index) => ({ what: `line ${index + 1} of the name`, box: line })),
                         { what: `the ${tag.textContent} badge`, box: tag.getBoundingClientRect() }];
          const controls = Array.from(element.querySelectorAll(":scope > .button-row :is(button, a)"))
            .map((control) => ({ what: control.textContent?.trim() || "", box: control.getBoundingClientRect() }));
          const meets = (a: DOMRect, b: DOMRect) =>
            a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
          const own = element.getBoundingClientRect();
          const inside = (box: DOMRect) => box.left >= own.left - 0.5 && box.right <= own.right + 0.5
            && box.top >= own.top - 0.5 && box.bottom <= own.bottom + 0.5;
          const edges = (box: DOMRect) => [box.left, box.top, box.right, box.bottom].map(Math.round).join(",");
          return {
            lines: lines.length,
            covered: parts.flatMap((part) => controls.filter((control) => meets(part.box, control.box))
              .map((control) => `${part.what} over ${control.what}`)),
            cut: parts.filter((part) => !inside(part.box))
              .map((part) => `${part.what} at ${edges(part.box)} in a header at ${edges(own)}`),
          };
        });
        expect.soft(at.lines, `${width}px: the name drew no text`).toBeGreaterThan(0);
        expect.soft(at.covered, `${width}px: the name prints over the header's buttons`).toEqual([]);
        expect.soft(at.cut, `${width}px: the name runs out of the header, where it is cut`).toEqual([]);
      });
    }
  });
});
}


// The status bar above the workspace grew when readiness and the job counts landed, and a
// pointer aimed at a node a moment earlier came down beside it: two drag tests failed now and
// then in long runs. Since GOAL_HOME H9 the shell asks for neither while a screen loads, at
// any width, so nothing of the shell's lands above the workspace.
test.describe("the shell asks for no backend status while a screen loads", () => {
  test("the Platform Graph loads with no readiness and no job counts asked for", async ({ page }) => {
    const asked: string[] = [];
    page.on("request", (request) => asked.push(new URL(request.url()).pathname));
    await page.goto("/workspace/graph");
    await expect(page.getByRole("heading", { name: "Platform Graph", exact: true })).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
    expect(asked.filter((path) => path === "/project/readiness" || path === "/jobs/summary"),
      "the shell asked for the backend's status while the Platform Graph loaded").toEqual([]);
  });
});

test.describe("the top bar at a narrow width", () => {
  // At 1100 and below, `.app-shell` is one grid column with `min-height: 100vh`.
  // With no row sizes, a page shorter than the window gave its spare height to
  // both rows, so the top bar stretched: 70px on Ops at 768 where 60 is its
  // content, and 92px once body text went to 14px (GOAL_LOOK U5) made the page
  // shorter. The bar is as tall as its contents, however short the page.
  const WINDOW = 10_000;
  for (const width of [768, 1024, 1100]) {
    test(`is as tall as its contents on a short page at ${width}`, async ({ page }, testInfo) => {
      test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets its own viewport.");
      // Taller than any page, so the page is short whatever earlier tests seeded.
      await page.setViewportSize({ width, height: WINDOW });
      await page.goto("/workspace/ops");
      await expect(page.getByRole("heading", { name: "Operational Control Plane" })).toBeVisible();
      const { bar, content, page: pageHeight } = await page.locator(".sidebar").evaluate((sidebar: HTMLElement) => {
        const style = getComputedStyle(sidebar);
        const tallest = Math.max(...[...sidebar.children].map((child) => (child as HTMLElement).offsetHeight));
        return {
          bar: sidebar.offsetHeight,
          content: Math.round(tallest + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
                              + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth)),
          // Where the content ends, not the workspace: after the fix the workspace
          // row fills the window by design.
          page: Math.max(...[...document.querySelector(".workspace")!.children]
            .map((child) => child.getBoundingClientRect().bottom + window.scrollY)),
        };
      });
      expect(pageHeight, `the content ends at ${pageHeight}px, not above the window's ${WINDOW}, so this proves nothing`)
        .toBeLessThan(WINDOW);
      expect(bar, `the top bar is ${bar}px for ${content}px of contents`).toBeLessThanOrEqual(content + 1);
    });
  }
});

/**
 * A header's tabs, whole and in place, at the width you have.
 *
 * The Control Panel and Security write their own `.workspace-header`: a title, a row of
 * tabs, and a badge or a button, in three grid tracks. The tracks were `minmax(180px, 1fr)
 * minmax(180px, auto) auto` and the tabs could shrink and could not wrap, so wherever the row
 * was wider than its track the tabs were squeezed under their labels and the labels ran over
 * one another: all nine of the Control Panel's at 640 to 768 and at 1101, four at 900 and
 * 1200, Security's at 700 and below. At 375 the three tracks did not fit the header either:
 * each tab was 22px, the Control Panel's workspace scrolled 125px sideways, and its badge sat
 * over the Runtime tab, so the tab could not be pressed. On the Tabs primitive
 * (GOAL_FOUNDATIONS A8) the tabs stopped shrinking and ran on past the bar's edge instead,
 * where a press could not reach them, and the workspace still scrolled 125px at 375; Security's
 * scrolled 97px there, its Refresh button past the edge, and the evaluator sweep failed on both.
 *
 * With the tabs wrapping, the Control Panel's badge, which names the open section and took
 * that name's width, moved them: on the hand-written tabs at 768, pressing Extensions put it in
 * another row, 80px from under the pointer; where they did not wrap, the row slid up to 41px. (A
 * scrollbar that comes and goes moved them too; that is `shell-scrollbars.spec.ts`, since this
 * browser draws none.)
 *
 * At every width visited: the workspace does not scroll sideways; every tab shows its whole
 * label, inside the header's box above and below as well as to either side, where a press lands
 * on it, and no box up to the workspace, its own scroll box included, cuts its focus ring (the
 * tab bar's own scrolling cut it at the top, the bottom and a row's first tab, and from 1101 the
 * workspace's edge cut the top of Security's, whose header sits on it); the tabs take a second
 * row only when the title's track is as narrow as the title, and their rows touch; and each tab,
 * pressed, stays where it was, in a header that keeps its height, with the Control Panel's badge
 * showing, and reading, that section's name alone. At the project's own width each section's
 * requests are let finish, and the workspace does not scroll sideways. Every project visits its
 * own width, and the desktop project every width in the list, and those from 1101 again with the
 * sidebar collapsed to its rail (GOAL_HOME H14), where the workspace is 235px wider.
 */
const TAB_HEADERS = [
  { name: "Control Panel", route: "/workspace/control-panel", badge: true },
  { name: "Security", route: "/workspace/security", badge: false },
];

interface TabsReading {
  sideways: number;
  headerHeight: number;
  navHeight: number;
  /** The title's track past the title's own width, when the tabs sit beside the title. */
  titleSpare: number | null;
  rows: number;
  tabs: Array<{ label: string; x: number; y: number; h: number; text: number; box: number;
                inside: boolean; pressable: boolean; cover: string; ringCut: string }>;
}

async function readTabs(page: Page): Promise<TabsReading> {
  return page.evaluate(() => {
    const workspace = document.querySelector("main.workspace") as HTMLElement;
    const header = document.querySelector(".workspace-header") as HTMLElement;
    // Centred, so the bar a narrow shell pins across the top does not sit over it.
    header.scrollIntoView({ block: "center" });
    const edge = header.getBoundingClientRect();
    const title = header.firstElementChild as HTMLElement;
    const nav = header.querySelector("nav") as HTMLElement;
    const track = title.getBoundingClientRect().width;
    title.style.width = "max-content";
    const own = title.getBoundingClientRect().width;
    title.style.width = "";
    const beside = nav.getBoundingClientRect().left >= title.getBoundingClientRect().right;
    // A focused tab's ring, `--focus-width` drawn `--focus-offset` out, and the boxes that would
    // clip it: each one from the tab bar up to the workspace, the workspace's own scroll box
    // included, that does not let its contents spill. From 1101 the workspace's top is the
    // screen's, so a ring cut there is drawn off the screen.
    const root = getComputedStyle(document.documentElement);
    const ring = parseFloat(root.getPropertyValue("--focus-width")) + parseFloat(root.getPropertyValue("--focus-offset"));
    const clipping: HTMLElement[] = [];
    for (let node = nav as HTMLElement | null; node; node = node === workspace ? null : node.parentElement) {
      const style = getComputedStyle(node);
      if (style.overflowX !== "visible" || style.overflowY !== "visible") clipping.push(node);
    }
    const tabs = Array.from(nav.querySelectorAll<HTMLElement>("button")).map((tab) => {
      const box = tab.getBoundingClientRect();
      const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      const pressable = Boolean(hit && tab.contains(hit));
      const cutBy = clipping.find((node) => {
        const edge = node.getBoundingClientRect();
        const left = edge.left + node.clientLeft;
        const top = edge.top + node.clientTop;
        return box.left - ring < left - 0.5 || box.right + ring > left + node.clientWidth + 0.5
          || box.top - ring < top - 0.5 || box.bottom + ring > top + node.clientHeight + 0.5;
      });
      return {
        label: tab.textContent || "",
        x: box.left - edge.left,
        y: box.top - edge.top,
        h: box.height,
        text: tab.scrollWidth,
        box: tab.clientWidth,
        // Above and below as well: a header of fixed height lets a second row out of its box.
        inside: box.left >= edge.left - 0.5 && box.right <= edge.right + 0.5
          && box.top >= edge.top - 0.5 && box.bottom <= edge.bottom + 0.5,
        pressable,
        cover: pressable ? "" : !hit ? "off the screen"
          : `under ${hit.tagName.toLowerCase()}.${(hit.getAttribute("class") || "").trim().split(/\s+/).join(".")}`,
        ringCut: cutBy ? `${cutBy.tagName.toLowerCase()}.${(cutBy.getAttribute("class") || "").trim().split(/\s+/).join(".")}` : "",
      };
    });
    return {
      sideways: workspace.scrollWidth - workspace.clientWidth,
      headerHeight: Math.round(edge.height),
      navHeight: Math.round(nav.getBoundingClientRect().height),
      titleSpare: beside ? Math.round(track - own) : null,
      rows: new Set(tabs.map((tab) => Math.round(tab.y))).size,
      tabs,
    };
  });
}

for (const collapsed of [false, true]) {
test.describe(titled("a header's tabs, whole and in place, at the width you have", collapsed), () => {
  if (collapsed) test.beforeEach(async ({ page }) => { await collapseByStorage(page); });
  for (const screen of TAB_HEADERS) {
    test(titled(`the ${screen.name} header keeps its tabs whole and in place, and does not scroll sideways`, collapsed), async ({ page }, testInfo) => {
      const own = page.viewportSize()!;
      const sweep = testInfo.project.name === "desktop-1280";
      // The rail acts from 1101, and the desktop project's sweep visits every such width.
      test.skip(collapsed && !sweep, "Runs once with the sidebar collapsed; this test sets every viewport itself.");
      test.setTimeout(sweep ? 240_000 : 60_000);
      // Requests the page has in flight, counted in the page. A section's requests start as the
      // press lands, before its loading state draws, and "networkidle" answers at once after the
      // first time it is reached, so neither says the section has loaded.
      await page.addInitScript(() => {
        const counted = window as unknown as { inFlight: number };
        counted.inFlight = 0;
        const send = window.fetch.bind(window);
        window.fetch = (...args: Parameters<typeof fetch>) => {
          counted.inFlight += 1;
          const done = () => { counted.inFlight -= 1; };
          return send(...args).then((response) => {
            response.clone().arrayBuffer().then(done, done);
            return response;
          }, (error) => { done(); throw error; });
        };
      });

      for (const width of sweep ? widthsFor(SHELL_WIDTHS, collapsed) : [own.width]) {
        await test.step(`${width}px`, async () => {
          if (sweep) await page.setViewportSize(width === own.width ? own : { width, height: heightAt(width) });
          await page.goto(screen.route);
          const nav = page.locator(".workspace-header nav");
          await expect(nav.getByRole("button").first()).toBeVisible();
          if (collapsed && !(await railGuard(page, width))) return;
          const tag = collapsed ? `${width}px collapsed` : `${width}px`;
          // Where the tabs wrap depends on the face they are set in.
          await page.evaluate(() => document.fonts.ready.then(() => undefined));
          const at = await readTabs(page);

          expect.soft(at.sideways, `${tag}: the workspace scrolls ${at.sideways}px sideways`).toBe(0);
          expect.soft(at.tabs.filter((tab) => tab.text > tab.box).map((tab) => `${tab.label} (${tab.text} in ${tab.box})`),
            `${tag}: tabs narrower than their labels`).toEqual([]);
          expect.soft(at.tabs.filter((tab) => !tab.inside).map((tab) => tab.label),
            `${tag}: tabs outside the header's box`).toEqual([]);
          expect.soft(at.tabs.filter((tab) => !tab.pressable).map((tab) => `${tab.label} (${tab.cover})`),
            `${tag}: tabs a press does not land on`).toEqual([]);
          expect.soft(at.tabs.filter((tab) => tab.ringCut).map((tab) => `${tab.label} (by ${tab.ringCut})`),
            `${tag}: tabs whose focus ring is cut`).toEqual([]);
          if (at.rows > 1 && at.titleSpare !== null) {
            expect.soft(at.titleSpare, `${tag}: the tabs take ${at.rows} rows beside a title track ` +
              `${at.titleSpare}px wider than the title`).toBeLessThanOrEqual(1);
          }
          const tall = Math.max(...at.tabs.map((tab) => tab.h));
          expect.soft(at.navHeight, `${tag}: ${at.rows} rows of ${Math.round(tall)}px tabs take ${at.navHeight}px, so the rows do not touch`)
            .toBeLessThanOrEqual(Math.round(at.rows * tall) + 1);

          const labels = at.tabs.map((tab) => tab.label);
          expect(labels.length, "the header drew no tabs to press").toBeGreaterThan(1);
          const settle = width === own.width;
          let before = at;
          for (const label of labels) {
            const was = before.tabs.find((tab) => tab.label === label)!;
            // Reported above as a tab a press does not land on; pressing it would end the sweep.
            if (!was.pressable) continue;
            const tab = nav.getByRole("button", { name: label, exact: true });
            await tab.click({ timeout: 10_000 });
            await expect(tab).toHaveClass(/\bactive\b/);
            if (settle) {
              await page.waitForFunction(() => (window as unknown as { inFlight: number }).inFlight === 0);
              await expect(page.locator(".loading-state")).toHaveCount(0);
            }
            const after = await readTabs(page);
            if (screen.badge) {
              // The badge names the open section alone: the other names hold its width, hidden
              // from sight and from a screen reader.
              const badge = page.locator(".workspace-header > .button-row");
              const shown = await badge.locator(".badge:visible").allTextContents();
              const read = await badge.locator(":scope > :not([aria-hidden='true'])").allTextContents();
              expect.soft({ shown, read }, `${tag}, ${label} open: the badge shows ${shown.join(", ") || "nothing"} ` +
                `and is read as ${read.join(", ") || "nothing"}`).toEqual({ shown: [label], read: [label] });
            }
            const now = after.tabs.find((tab) => tab.label === label)!;
            const moved = Math.round(Math.hypot(now.x - was.x, now.y - was.y));
            expect.soft(moved, `${tag}: ${label}, pressed, moved ${moved}px from under the pointer`).toBeLessThanOrEqual(1);
            expect.soft(after.headerHeight, `${tag}: the header went from ${before.headerHeight}px to ` +
              `${after.headerHeight}px when ${label} was pressed`).toBe(before.headerHeight);
            expect.soft(after.tabs.filter((other) => !other.pressable).map((other) => `${other.label} (${other.cover})`),
              `${tag}, ${label} open: tabs a press does not land on`).toEqual([]);
            if (settle) {
              expect.soft(after.sideways, `${tag}, ${label} open: the workspace scrolls ${after.sideways}px sideways`).toBe(0);
            }
            before = after;
          }
        });
      }
    });
  }
});
}
