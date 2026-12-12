import { expect, test, type Page } from "@playwright/test";

/**
 * A header's tabs stay put when a scrollbar comes or goes: the workspace's, or at 1100 and
 * below the page's.
 *
 * The suite's Chrome draws no scrollbars (`--hide-scrollbars`); Windows draws a 15px one.
 * Above 1100 the workspace scrolls in its own box, so a press between a Control Panel section
 * that fits and one that scrolls took the bar away or brought it back, the header changed
 * width, and the tabs slid 15px under the pointer or, where one row only just held them (at
 * 1190), changed rows. At 1100 and below the shell has no height and the page scrolls instead,
 * and the window's bar did the same. This file draws the scrollbars and holds the box that
 * scrolls in each state its overflow takes -- no bar, as when a section fits, and a bar, as
 * when it scrolls -- so what the sections hold does not decide it.
 * `shell-widths.spec.ts` holds the same tabs whole and in place at every width.
 */
test.use({ launchOptions: { ignoreDefaultArgs: ["--hide-scrollbars"] } });

const SCREENS = [
  { name: "Control Panel", route: "/workspace/control-panel" },
  { name: "Security", route: "/workspace/security" },
];

/**
 * Where the page scrolls: the one-column header (375, 640), and the three tracks at a tablet's
 * widths, half a 1920 screen and 1100. Where the workspace does: the Control Panel's tabs wrap
 * (1101), only just keep one row (1190), and keep it.
 */
const WIDTHS = [375, 640, 768, 960, 1024, 1100, 1101, 1190, 1260, 1280, 1600];

async function readHeader(page: Page, overflowY: "hidden" | "scroll") {
  return page.evaluate((overflow) => {
    const workspace = document.querySelector("main.workspace") as HTMLElement;
    // From 1101 the workspace scrolls in its own box; at 1100 and below the page does.
    const own = window.innerWidth > 1100;
    const scroller = own ? workspace : document.documentElement;
    scroller.style.overflowY = overflow;
    const style = getComputedStyle(workspace);
    const header = document.querySelector(".workspace-header") as HTMLElement;
    const edge = header.getBoundingClientRect();
    const reading = {
      scroller: own ? "workspace" : "page",
      bar: own
        ? workspace.offsetWidth - workspace.clientWidth - parseFloat(style.borderLeftWidth) - parseFloat(style.borderRightWidth)
        : window.innerWidth - document.documentElement.clientWidth,
      height: Math.round(edge.height),
      tabs: Array.from(header.querySelectorAll("nav button")).map((tab) => {
        const box = tab.getBoundingClientRect();
        return { label: tab.textContent || "", x: box.left - edge.left, y: box.top - edge.top };
      }),
    };
    scroller.style.overflowY = "";
    return reading;
  }, overflowY);
}

test.describe("a header's tabs, with the scrollbar the platform draws", () => {
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== "desktop-1280", "Runs once; this test sets every viewport itself.");
  });

  for (const screen of SCREENS) {
    test(`the ${screen.name} header's tabs stay put when a scrollbar comes or goes`, async ({ page }) => {
      for (const width of WIDTHS) {
        await test.step(`${width}px`, async () => {
          await page.setViewportSize({ width, height: 1080 });
          await page.goto(screen.route);
          await expect(page.locator(".workspace-header nav button").first()).toBeVisible();
          await page.evaluate(() => document.fonts.ready.then(() => undefined));
          const fits = await readHeader(page, "hidden");
          const scrolls = await readHeader(page, "scroll");
          expect(scrolls.bar, `${width}px: this browser's scrollbar takes no room, so this proves nothing`)
            .toBeGreaterThan(0);

          const moved = scrolls.tabs
            .map((tab, index) => ({ tab, dx: tab.x - fits.tabs[index].x, dy: tab.y - fits.tabs[index].y }))
            .filter(({ dx, dy }) => Math.abs(dx) > 1 || Math.abs(dy) > 1)
            .map(({ tab, dx, dy }) => `${tab.label} (${Math.round(dx)}, ${Math.round(dy)})`);
          expect.soft(moved, `${width}px: tabs that moved when the ${scrolls.scroller} began to scroll`).toEqual([]);
          expect.soft(scrolls.height, `${width}px: the header went from ${fits.height}px to ${scrolls.height}px`)
            .toBe(fits.height);
        });
      }
    });
  }

  // A dialog sets the root's overflow to hidden, which a stable gutter outlives, and its backdrop,
  // fixed at `inset: 0`, stops short of the gutter: where the gutter is the root's, at 1100 and
  // below, a 15px strip beside the scrim showed the page's ground, and a press there did not
  // close the dialog. The gutter goes while a dialog is up.
  for (const screen of SCREENS) {
    test(`the ${screen.name}'s dialog backdrop reaches the window's edge where the page keeps a gutter`, async ({ page }) => {
      for (const width of [768, 960, 1100]) {
        await test.step(`${width}px`, async () => {
          await page.setViewportSize({ width, height: 1080 });
          await page.goto(screen.route);
          await expect(page.locator(".workspace-header nav button").first()).toBeVisible();
          const kept = await page.evaluate(() => window.innerWidth - document.documentElement.clientWidth);
          expect(kept, `${width}px: the page keeps no gutter for its scrollbar here, so this proves nothing`).toBeGreaterThan(0);
          await page.keyboard.press("Control+k");
          await expect(page.locator(".dialog-backdrop")).toBeVisible();
          const edge = await page.evaluate(() => {
            const hit = document.elementFromPoint(window.innerWidth - 4, window.innerHeight / 2);
            return { covered: Boolean(hit?.closest(".dialog-backdrop")), hit: hit ? hit.tagName.toLowerCase() : "nothing",
                     right: Math.round(document.querySelector(".dialog-backdrop")!.getBoundingClientRect().right), window: window.innerWidth };
          });
          expect.soft(edge.covered, `${width}px: a press at the window's right edge lands on ${edge.hit}, not the dialog's backdrop, ` +
            `which ends at ${edge.right} of ${edge.window}px`).toBe(true);
        });
      }
    });
  }
});
