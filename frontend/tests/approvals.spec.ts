import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

/**
 * Ops' Approvals (GOAL_HOME A10): the open approvals, newest first, asked for when the tab opens,
 * with "N of M" past the server's 500 and Approve and Reject in place. Where the server would refuse
 * (A10a's `can_decide`), they are disabled and one note says why. A decision asks again for the list
 * and for Ops' numbers, and Command Center reads its own again when it opens. Pending approvals and
 * Command Center's open approvals both open the tab. Each claim was run once failing with the part it
 * defends taken away.
 */

test.describe("Ops' approvals (A10)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One width: the tab is one component."));

  const REASON = "Approving or rejecting needs the approve permission, both for your role and in the approval's project.";
  type Row = { id: string; project_id: string; action_type_id: string; requester: string; parameters: Record<string, unknown>;
               status: string; created_at: number; can_decide: boolean };
  const row = (n: number, can = true): Row => ({ id: `q${n}`, project_id: "default", action_type_id: `type_q${n}`, requester: "requester",
                                                  parameters: { asset: `pump_${n}` }, status: "PENDING", created_at: 1_760_000_000 + n, can_decide: can });
  const newest = (n: number, can: (each: number) => boolean = () => true) => Array.from({ length: n }, (_, i) => row(n - i, can(n - i)));

  /** A stand-in for the approvals routes: the list answers what is open when it is asked, a decision
   *  removes its row, and Ops' summary counts what is left. Any of them can be held or failed. */
  function fakeServer(page: Page, rows: Row[], total = rows.length) {
    const state = {
      rows: [...rows], total, lists: [] as string[], posts: [] as Array<{ id: string; body: Record<string, unknown> }>,
      holdLists: false, heldLists: [] as Array<() => Promise<void>>, failLists: 0,
      holdPosts: false, heldPosts: [] as Array<() => Promise<void>>, refuse: 0, decidedElsewhere: false,
      holdSummary: false, heldSummary: [] as Array<() => Promise<void>>, failSummary: 0,
    };
    void page.route((url) => url.pathname === "/approvals", async (route) => {
      state.lists.push(route.request().url());
      const body = { count: state.rows.length, limit: 500, total: state.total, approvals: [...state.rows] };
      const reply = () => state.failLists ? route.fulfill({ status: state.failLists, contentType: "application/json", body: "{\"detail\":\"down\"}" }) : route.fulfill({ json: body });
      if (state.holdLists) state.heldLists.push(reply); else await reply();
    });
    void page.route((url) => /^\/approvals\/[^/]+\/decision$/.test(url.pathname), async (route) => {
      const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[2]);
      const body = route.request().postDataJSON() as Record<string, unknown>;
      state.posts.push({ id, body });
      const reply = async () => {
        if (state.decidedElsewhere) {
          state.rows = state.rows.filter((each) => each.id !== id);
          state.total -= 1;
          await route.fulfill({ status: 400, json: { detail: "ApprovalRequest is already decided" } });
          return;
        }
        if (state.refuse) {
          await route.fulfill({ status: state.refuse, json: { detail: { message: "Project permission 'approve' is required" } } });
          return;
        }
        const found = state.rows.find((each) => each.id === id);
        state.rows = state.rows.filter((each) => each.id !== id);
        state.total -= 1;
        await route.fulfill({ json: { ...found, status: body.decision, reason: body.reason, decided_at: 1_760_000_100 } });
      };
      if (state.holdPosts) state.heldPosts.push(reply); else await reply();
    });
    void page.route((url) => url.pathname === "/ops/summary", async (route) => {
      const pending = state.total;
      // A summary still in flight when the page moves on has nowhere to go.
      const reply = async () => {
        try {
          if (state.failSummary) {
            await route.fulfill({ status: state.failSummary, contentType: "application/json", body: "{\"detail\":\"down\"}" });
            return;
          }
          const response = await route.fetch();
          await route.fulfill({ json: { ...(await response.json()), pending_approvals: pending } });
        } catch { /* the page has gone */ }
      };
      if (state.holdSummary) state.heldSummary.push(reply); else await reply();
    });
    return state;
  }

  const tab = (page: Page, name: string) => page.getByRole("navigation", { name: "Operational control views" }).getByRole("button", { name, exact: true });
  const group = (page: Page) => page.getByRole("group", { name: "Open approvals" });
  const items = (page: Page) => group(page).locator("article");
  const item = (page: Page, id: string) => items(page).filter({ hasText: `type_${id}` });
  const metric = (page: Page, label: string) => page.locator(".ops-metrics .metric-card").filter({ has: page.locator("span", { hasText: new RegExp(`^${label}$`) }) });
  const pendingLink = (page: Page) => metric(page, "Pending approvals").getByRole("link", { name: "Pending approvals" });
  /** Where focus is: an approval's row by its id, a named element by its name, else its tag; BODY when it fell. */
  const focused = (page: Page) => page.evaluate(() => {
    const active = document.activeElement as HTMLElement | null;
    return active === document.body || !active ? "BODY" : active.dataset.approval || active.getAttribute("aria-label") || active.tagName;
  });
  const opsAlert = (page: Page) => page.locator(".ops-error:not(.ops-approvals-error)");
  const tabAlert = (page: Page) => page.locator(".ops-approvals-error");
  const keep = (page: Page) => page.evaluate(() => { (window as unknown as { kept: boolean }).kept = true; });
  const kept = (page: Page) => page.evaluate(() => Boolean((window as unknown as { kept?: boolean }).kept));
  const serious = (scan: { violations: Array<{ id: string; impact?: string | null }> }) =>
    scan.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious").map((violation) => violation.id);
  const settle = (page: Page) => page.waitForTimeout(300);

  test("Approvals asks for open approvals only when its tab opens, lists them newest first, and asks again on each open and on Refresh", async ({ page }) => {
    const server = fakeServer(page, newest(3));
    await page.goto("/workspace/ops");
    await expect(page.getByRole("heading", { name: "Operational Control Plane" })).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(server.lists, "Ops asked for approvals before their tab opened").toHaveLength(0);

    await tab(page, "Approvals").click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    await expect(tab(page, "Approvals")).toHaveAttribute("aria-current", "true");
    await expect(items(page).locator("strong")).toHaveText(["type_q3", "type_q2", "type_q1"]);
    expect(server.lists).toHaveLength(1);
    const asked = new URL(server.lists[0]).searchParams;
    expect([asked.get("status"), asked.get("limit")], "the tab did not ask for the open approvals, 500 at most").toEqual(["PENDING", "500"]);
    await expect(page.locator(".panel").filter({ has: group(page) }).getByRole("note"), "a whole list of 3 says it is cut").toHaveCount(0);

    await tab(page, "Inbox").click();
    await tab(page, "Approvals").click();
    await expect(items(page)).toHaveCount(3);
    expect(server.lists, "opening Approvals again did not ask again").toHaveLength(2);
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.lists.length, { message: "Refresh did not ask for approvals again" }).toBe(3);
  });

  test("Approve decides in place: one request with the reason, every other button waits while it is in flight, the row says Approved until the list drops it, the notice was there before it spoke, Pending approvals asks again, focus that fell goes to the row in its place, and the reason clears unless retyped", async ({ page }) => {
    const server = fakeServer(page, newest(3));
    await page.goto("/workspace/ops?tab=approvals");
    await expect(items(page)).toHaveCount(3);
    await expect(metric(page, "Pending approvals").locator("strong")).toHaveText("3");
    const status = page.getByRole("status");
    await expect(status, "the status line was not there before it spoke").toHaveCount(1);
    await expect(status).toHaveText("");

    await page.getByLabel("Decision reason (optional)").fill("Checked");
    server.holdPosts = true;
    await item(page, "q3").getByRole("button", { name: "Approve" }).focus();
    await page.keyboard.press("Enter");
    await expect.poll(() => server.posts.length).toBe(1);
    await expect(item(page, "q2").getByRole("button", { name: "Approve" }),
      "another row's Approve stayed live while a decision was in flight, so a press there would do nothing").toBeDisabled();
    await expect(item(page, "q3").getByRole("button", { name: "Reject" }),
      "the pressed row's Reject stayed live while its Approve was in flight, so a press there would do nothing").toBeDisabled();
    await expect(item(page, "q3").getByRole("button", { name: "Approve" }), "the pressed Approve does not say it is unavailable while in flight").toHaveAttribute("aria-disabled", "true");
    await expect(item(page, "q3").getByRole("button", { name: "Approve" })).toHaveAttribute("aria-busy", "true");
    await expect(item(page, "q3").getByRole("button", { name: "Approve" }), "the pressed Approve lost focus while it was in flight").toBeFocused();

    server.holdLists = true;
    server.holdPosts = false;
    await server.heldPosts.shift()!();
    await expect(item(page, "q3"), "the decided approval offered Approve again before the list dropped it").toContainText("Approved");
    expect(await item(page, "q3").getByRole("button").count()).toBe(0);
    expect(server.posts[0], "the typed reason was not sent").toEqual({ id: "q3", body: { actor: "ops-workspace", decision: "APPROVED", reason: "Checked" } });
    await expect.poll(() => focused(page), { message: "after a decision focus fell to BODY, or left its row" }).toBe("q3");

    server.holdLists = false;
    for (const reply of server.heldLists.splice(0)) await reply();
    await expect(items(page), "the decided approval is still listed after its decision").toHaveCount(2);
    await expect.poll(() => focused(page), { message: "when the decided row left, focus did not go to the row in its place" }).toBe("q2");
    await expect(metric(page, "Pending approvals").locator("strong"), "Pending approvals still says 3 after a decision; the server says 2").toHaveText("2");
    await expect(status).toHaveText("Approved type_q3");
    await expect(page.getByLabel("Decision reason (optional)"), "the reason typed for one approval stayed for the next").toHaveValue("");

    await item(page, "q2").getByRole("button", { name: "Reject" }).click();
    await expect(status).toHaveText("Rejected type_q2");
    expect(server.posts[1]).toEqual({ id: "q2", body: { actor: "ops-workspace", decision: "REJECTED", reason: null } });

    // A reason typed while a decision is in flight is the next one's, and stays.
    server.rows = newest(6).slice(0, 3);
    server.total = 3;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(items(page)).toHaveCount(3);
    server.holdPosts = true;
    await item(page, "q6").getByRole("button", { name: "Approve" }).click();
    await expect.poll(() => server.heldPosts.length).toBe(1);
    await page.getByLabel("Decision reason (optional)").fill("For the next");
    server.holdPosts = false;
    await server.heldPosts.shift()!();
    await expect(status).toHaveText("Approved type_q6");
    await expect(page.getByLabel("Decision reason (optional)"), "a reason typed while a decision was in flight was wiped when it landed").toHaveValue("For the next");

    await item(page, "q5").getByRole("button", { name: "Approve" }).evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
    await expect(status).toHaveText("Approved type_q5");
    await settle(page);
    expect(server.posts.filter((post) => post.id === "q5"), "two presses in one task sent two decisions").toHaveLength(1);
  });

  test("without approve permission Approve and Reject are disabled and say why, Tab skips them and a forced click sends nothing; a refused decision is spoken, keeps focus and asks again; one decided elsewhere leaves, and focus goes to the row in its place", async ({ page }) => {
    const server = fakeServer(page, newest(3, (n) => n === 1));
    await page.goto("/workspace/ops?tab=approvals");
    await expect(items(page)).toHaveCount(3);
    for (const id of ["q3", "q2"]) {
      for (const name of ["Approve", "Reject"]) {
        const button = item(page, id).getByRole("button", { name });
        await expect(button, "an approval the server says this session may not decide offers Approve").toBeDisabled();
        await expect(button, "Approve does not say why it is unavailable").toHaveAccessibleDescription(REASON);
      }
    }
    await page.getByLabel("Decision reason (optional)").focus();
    await page.keyboard.press("Tab");
    await expect(item(page, "q1").getByRole("button", { name: "Approve" }), "Tab stopped on a disabled Approve").toBeFocused();
    await item(page, "q3").getByRole("button", { name: "Approve" }).click({ force: true });
    await settle(page);
    expect(server.posts, "a forced click sent a decision").toHaveLength(0);

    server.rows = newest(3, () => false);
    await page.reload();
    await expect(items(page)).toHaveCount(3);
    await expect(page.getByLabel("Decision reason (optional)"), "the reason field shows though nothing here can be decided").toHaveCount(0);

    server.rows = newest(3);
    server.refuse = 403;
    await page.reload();
    await expect(items(page)).toHaveCount(3);
    const alert = opsAlert(page);
    await expect(alert, "the place a refusal is spoken was not there before it spoke").toHaveCount(1);
    await expect(alert).toHaveAttribute("role", "alert");
    const before = server.lists.length;
    await item(page, "q3").getByRole("button", { name: "Approve" }).click();
    await expect(alert, "a refused decision was not spoken").toContainText("Project permission 'approve' is required");
    await expect(item(page, "q3").getByRole("button", { name: "Approve" }), "a refused decision moved focus from Approve").toBeFocused();
    await expect.poll(() => server.lists.length, { message: "a refused decision did not ask for the list again" }).toBe(before + 1);

    // Decided elsewhere: the server says so, the list asked again leaves it out, and focus goes on.
    server.refuse = 0;
    server.decidedElsewhere = true;
    await item(page, "q3").getByRole("button", { name: "Approve" }).focus();
    await page.keyboard.press("Enter");
    await expect(alert).toContainText("already decided");
    await expect(item(page, "q3")).toHaveCount(0);
    await expect.poll(() => focused(page), { message: "a refusal whose list left the row out dropped focus to BODY" }).toBe("q2");
  });

  test("answers land in turn: an older list or summary never replaces a newer one, and a tab reopened before a decision lands asks again when it does", async ({ page }) => {
    const server = fakeServer(page, newest(3));
    await page.goto("/workspace/ops?tab=approvals");
    await expect(items(page)).toHaveCount(3);

    // A list asked before a decision answers after it.
    server.holdLists = true;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.heldLists.length).toBe(1);
    server.holdLists = false;
    await expect(page.getByRole("button", { name: "Refresh" })).toBeEnabled();
    await item(page, "q3").getByRole("button", { name: "Approve" }).click();
    await expect(items(page)).toHaveCount(2);
    const stale = page.waitForResponse((response) => new URL(response.url()).pathname === "/approvals");
    await server.heldLists.shift()!();
    await stale;
    await settle(page);
    expect(await item(page, "q3").count(), "an older list replaced the newer one: q3 is offered again").toBe(0);

    // A summary asked before a decision answers after it.
    server.holdSummary = true;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.heldSummary.length).toBe(1);
    server.holdSummary = false;
    await item(page, "q2").getByRole("button", { name: "Approve" }).click();
    await expect(metric(page, "Pending approvals").locator("strong")).toHaveText("1");
    const late = page.waitForResponse((response) => new URL(response.url()).pathname === "/ops/summary");
    await server.heldSummary.shift()!();
    await late;
    await settle(page);
    expect(await metric(page, "Pending approvals").locator("strong").textContent(),
      "an older summary replaced the newer: Pending approvals says 2 after the decision's 1").toBe("1");

    // Away and back while a decision is in flight: the tab mounted when it lands asks again.
    server.rows = newest(3);
    server.total = 3;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(items(page)).toHaveCount(3);
    server.holdPosts = true;
    await item(page, "q1").getByRole("button", { name: "Approve" }).click();
    await expect.poll(() => server.heldPosts.length).toBe(1);
    await tab(page, "Inbox").click();
    await tab(page, "Approvals").click();
    await expect(items(page)).toHaveCount(3);
    server.holdPosts = false;
    await server.heldPosts.shift()!();
    await settle(page);
    await expect(item(page, "q1"), "a tab reopened before a decision landed still offers it").toHaveCount(0);
    expect(server.posts.filter((post) => post.id === "q1")).toHaveLength(1);
  });

  test("Pending approvals and Command Center's open approvals open the Approvals tab in this page; a modified click keeps the browser's", async ({ page, context }) => {
    const server = fakeServer(page, newest(3));
    await page.goto("/workspace/ops?tab=alerts");
    await expect(pendingLink(page)).toHaveAttribute("href", "/workspace/ops?tab=approvals");
    await keep(page);
    const h0 = await page.evaluate(() => history.length);
    await pendingLink(page).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    await expect(tab(page, "Approvals")).toHaveAttribute("aria-current", "true");
    expect(await kept(page), "the link reloaded the page").toBe(true);
    expect(await page.evaluate(() => history.length)).toBe(h0 + 1);
    await expect(pendingLink(page), "following Pending approvals left focus on BODY").toBeFocused();
    await pendingLink(page).click();
    await expect(pendingLink(page), "Pending approvals on its own tab does not say it is the page open").toHaveAttribute("aria-current", "page");
    expect(await page.evaluate(() => history.length), "following Pending approvals on its own tab added an entry").toBe(h0 + 1);
    const popup = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await pendingLink(page).click({ modifiers: ["Control"] });
    const opened = await popup;
    expect(opened, "a modified click on the link opened no new tab").not.toBeNull();
    await expect(opened!).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    await opened!.close();

    server.rows = [];
    server.total = 0;
    await page.reload();
    await expect(metric(page, "Pending approvals").locator("strong")).toHaveText("0");
    await expect(metric(page, "Pending approvals").getByRole("link"), "Pending approvals links to an empty list").toHaveCount(0);

    // Command Center, its industrial workflow unset and its newest approval one of 25.
    await page.route((url) => url.pathname === "/api/v1/industrial/workflows/asset-reliability/workflow-state", (route) =>
      route.fulfill({ json: { project_id: "default", status: "NOT_CONFIGURED", steps: [], evidence_links: [], summary: { object_count: 0 } } }));
    let open = 25;
    await page.route((url) => url.pathname === "/ui-state/command-center", async (route) => {
      try {
        const state = await (await route.fetch()).json() as { workflow: { summary: Record<string, unknown> & { kpis?: Record<string, unknown> } } };
        const approval = { id: "cc_newest", project_id: "default", action_type_id: "cc_type", requester: "requester", parameters: {}, status: "PENDING", created_at: 1_760_000_000 };
        state.workflow.summary = { ...state.workflow.summary, approvals: open ? [approval] : [], latest_approval: null, kpis: { ...(state.workflow.summary.kpis || {}), open_approvals: open } };
        await route.fulfill({ json: state });
      } catch { /* the page has gone */ }
    });
    await page.goto("/workspace/command-center");
    const ccMetric = page.locator(".grid.metrics .metric-card").filter({ has: page.locator("span", { hasText: /^Open approvals$/ }) });
    await expect(ccMetric.locator("strong")).toHaveText("25");
    const note = page.locator(".governed-action-panel").getByRole("note").filter({ hasText: "Showing the newest of" });
    await expect(note.getByRole("link", { name: "Review all in Operational Control" }), "Command Center's newest of 25 does not link to Ops' approvals").toHaveAttribute("href", "/workspace/ops?tab=approvals");
    await expect(ccMetric.getByRole("link", { name: "Open approvals" }), "Command Center's Open approvals does not link to Ops' approvals").toHaveAttribute("href", "/workspace/ops?tab=approvals");
    expect(await note.getByRole("link").evaluate((link) => getComputedStyle(link).textDecorationLine), "the link in Command Center's note is not underlined").toContain("underline");
    expect(serious(await new AxeBuilder({ page }).include(".governed-action-panel").include(".grid.metrics").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()),
      "axe, on Command Center's approval panel and counts").toEqual([]);
    await keep(page);
    await note.getByRole("link").click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    expect(await kept(page), "Command Center's link reloaded the page").toBe(true);
    await page.goBack();
    await expect(ccMetric.locator("strong")).toHaveText("25");
    const second = context.waitForEvent("page", { timeout: 5_000 }).catch(() => null);
    await ccMetric.getByRole("link").click({ modifiers: ["Control"] });
    const tabbed = await second;
    expect(tabbed, "a modified click on Open approvals opened no new tab").not.toBeNull();
    await expect(tabbed!).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    await tabbed!.close();

    // One open: no note, but Open approvals still opens the tab; none: no link.
    open = 1;
    await page.reload();
    await expect(ccMetric.locator("strong")).toHaveText("1");
    await expect(page.locator(".governed-action-panel").getByRole("note").filter({ hasText: "Showing the newest of" })).toHaveCount(0);
    await expect(ccMetric.getByRole("link", { name: "Open approvals" }), "with the note hidden Command Center has no way to the approvals").toHaveCount(1);
    open = 0;
    await page.reload();
    await expect(ccMetric.locator("strong")).toHaveText("0");
    await expect(ccMetric.getByRole("link"), "Open approvals links to an empty list").toHaveCount(0);
  });

  test("loading, a failed list, a failed re-ask and none open each say so inside the tab, and a failed re-ask keeps the list and focus", async ({ page }) => {
    const server = fakeServer(page, newest(3));
    server.holdLists = true;
    await page.goto("/workspace/ops?tab=approvals");
    await expect(page.getByText("Loading approvals...")).toBeVisible();
    await expect(tabAlert(page), "the place the tab's failure is spoken was not there before it spoke").toHaveAttribute("role", "alert");
    server.holdLists = false;
    server.failLists = 500;
    for (const reply of server.heldLists.splice(0)) await reply();
    await expect(tabAlert(page), "a failed approvals list never says so: the tab is still loading").toContainText("Approvals could not be loaded: 500");
    await expect(tab(page, "Approvals")).toBeVisible();
    server.failLists = 0;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(items(page)).toHaveCount(3);

    // The decision lands; the list asked again fails: the list stays, says so, and keeps focus.
    server.failLists = 500;
    await item(page, "q3").getByRole("button", { name: "Approve" }).focus();
    await page.keyboard.press("Enter");
    await expect(tabAlert(page), "a failed re-ask was not spoken").toContainText("Approvals could not be loaded: 500");
    await expect(group(page), "a failed re-ask took the list away").toBeVisible();
    await expect.poll(() => focused(page), { message: "a failed re-ask dropped focus to BODY" }).toBe("q3");

    // A first load that failed: a later refresh keeps the page, the tabs and what is open in them.
    server.failLists = 0;
    server.failSummary = 500;
    await page.reload();
    await expect(opsAlert(page)).toContainText("500");
    await expect(items(page)).toHaveCount(2);
    server.failSummary = 0;
    server.holdSummary = true;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => server.heldSummary.length).toBe(1);
    await settle(page);
    await expect(tab(page, "Approvals"), "a refresh after a failed first load replaced the whole page with its loading state").toBeVisible();
    server.holdSummary = false;
    for (const reply of server.heldSummary.splice(0)) await reply();
    await expect(metric(page, "Pending approvals").locator("strong")).toHaveText("2");

    server.rows = [];
    server.total = 0;
    await page.reload();
    await expect(group(page)).toContainText("No open approvals");
    await expect(page.getByLabel("Decision reason (optional)")).toHaveCount(0);
    await expect(page.locator(".panel").filter({ has: group(page) }).getByRole("note")).toHaveCount(0);
  });

  test("axe-clean; links underlined; forced colours keep the focus edges; at 375 the buttons stack under the row", async ({ page }) => {
    const server = fakeServer(page, newest(3, (n) => n !== 3));
    await page.goto("/workspace/ops?tab=approvals");
    await expect(items(page)).toHaveCount(3);
    expect(serious(await new AxeBuilder({ page }).include(".ops-metrics").include(".panel:has(.ops-approval-list)")
      .withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()), "axe, on the Approvals tab").toEqual([]);
    expect(await pendingLink(page).evaluate((link) => getComputedStyle(link).textDecorationLine), "a link in the metric is not underlined").toContain("underline");

    await page.emulateMedia({ forcedColors: "active" });
    server.holdLists = true;
    await item(page, "q2").getByRole("button", { name: "Approve" }).focus();
    await page.keyboard.press("Enter");
    await expect.poll(() => focused(page)).toBe("q2");
    const edge = await item(page, "q2").evaluate((row) => ({ style: getComputedStyle(row).outlineStyle, color: getComputedStyle(row).outlineColor }));
    expect(edge.style === "solid" && edge.color !== "rgba(0, 0, 0, 0)", `with forced colours the focused row has no edge: ${JSON.stringify(edge)}`).toBe(true);
    server.holdLists = false;
    for (const reply of server.heldLists.splice(0)) await reply();
    await page.emulateMedia({ forcedColors: "none" });

    await page.setViewportSize({ width: 375, height: 812 });
    await page.reload();
    await expect(items(page)).toHaveCount(2);
    const layout = await items(page).first().evaluate((article) => {
      const text = article.querySelector(":scope > span")!.getBoundingClientRect();
      const buttons = article.querySelector(":scope > .button-row")!.getBoundingClientRect();
      return { direction: getComputedStyle(article).flexDirection, below: buttons.top >= text.bottom - 1, wide: document.documentElement.scrollWidth <= window.innerWidth };
    });
    expect(layout.direction === "column" && layout.below, `375px: Approve and Reject do not stack under the approval: ${JSON.stringify(layout)}`).toBe(true);
    expect(layout.wide, "375px: the page scrolls sideways").toBe(true);
  });

  test("a decision in Ops' Approvals asks the server again for Pending approvals and the list, and Command Center, opened before it, reads its open approvals again when it is back", async ({ page }) => {
    // The real server, seeding its own three, so it holds on a fresh database. Other workers stage
    // approvals too, so each count compared is the answer to a request sent after the decision; the
    // exact arithmetic is the mocked tests' above.
    test.setTimeout(120_000);
    const s = `${Date.now()}${Math.floor(Math.random() * 1000)}`;
    const settled = async (response: { ok(): boolean; text(): Promise<string> }, label: string) => {
      const text = await response.text();
      expect(response.ok(), `${label}: ${text.slice(0, 500)}`).toBeTruthy();
      return JSON.parse(text || "null");
    };
    await settled(await page.request.post("/action-types", { data: { id: `a10_${s}`, display_name: `A10 ${s}`, parameters: {}, rules: { requires_approval: true } } }), "action type");
    for (const index of [1, 2, 3]) {
      const staged = await settled(await page.request.post("/actions/execute", { data: { action_type_id: `a10_${s}`, parameters: { n: index }, idempotency_key: `a10_${s}_${index}` } }), `approval ${index}`) as { status: string };
      expect(staged.status, `approval ${index} was not staged`).toBe("REQUIRES_APPROVAL");
    }
    await page.route((url) => url.pathname === "/api/v1/industrial/workflows/asset-reliability/workflow-state", (route) =>
      route.fulfill({ json: { project_id: "default", status: "NOT_CONFIGURED", steps: [], evidence_links: [], summary: { object_count: 0 } } }));
    const counts: number[] = [];
    page.on("response", (response) => {
      if (new URL(response.url()).pathname !== "/ui-state/command-center") return;
      void response.json().then((state: { workflow: { summary: { kpis: { open_approvals: number } } } }) => counts.push(state.workflow.summary.kpis.open_approvals)).catch(() => undefined);
    });
    const posts: string[] = [];
    page.on("request", (request) => { if (request.method() === "POST" && /\/approvals\/[^/]+\/decision$/.test(new URL(request.url()).pathname)) posts.push(request.url()); });

    await page.goto("/workspace/command-center");
    const ccMetric = page.locator(".grid.metrics .metric-card").filter({ has: page.locator("span", { hasText: /^Open approvals$/ }) });
    await expect.poll(() => counts.length).toBeGreaterThan(0);
    await expect(ccMetric.locator("strong")).toHaveText(String(counts[counts.length - 1]));
    await keep(page);
    await ccMetric.getByRole("link", { name: "Open approvals" }).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    expect(await kept(page), "Command Center's Open approvals reloaded the page").toBe(true);
    const mine = items(page).filter({ hasText: `a10_${s}` });
    await expect(mine).toHaveCount(3);

    const summary = page.waitForResponse((response) => new URL(response.url()).pathname === "/ops/summary" && response.request().method() === "GET");
    const list = page.waitForResponse((response) => new URL(response.url()).pathname === "/approvals");
    const read = counts.length;
    await mine.first().getByRole("button", { name: "Approve" }).click();
    const pending = ((await (await summary).json()) as { pending_approvals: number }).pending_approvals;
    await list;
    await expect(metric(page, "Pending approvals").locator("strong"), "Pending approvals did not ask again after the decision").toHaveText(pending.toLocaleString());
    await expect(mine, "the decided approval is still listed after its decision").toHaveCount(2);
    await expect(page.getByRole("status")).toHaveText(`Approved a10_${s}`);
    expect(posts).toHaveLength(1);

    await page.goBack();
    await expect(page).toHaveURL(/\/workspace\/command-center$/);
    await expect.poll(() => counts.length, { message: "Command Center, back after the decision, did not read its open approvals again" }).toBeGreaterThan(read);
    const open = counts[counts.length - 1];
    await expect(ccMetric.locator("strong"), "Command Center shows a count from before the decision").toHaveText(String(open));
    const note = page.locator(".governed-action-panel").getByRole("note").filter({ hasText: "Showing the newest of" });
    await expect(note).toHaveText(`Showing the newest of ${open.toLocaleString()} open approvals. Review all in Operational Control`);
    await note.getByRole("link", { name: "Review all in Operational Control" }).click();
    await expect(page).toHaveURL(/\/workspace\/ops\?tab=approvals$/);
    expect(await kept(page), "Command Center's link reloaded the page").toBe(true);
  });
});
