import { expect, test, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * Security's Marking Grants panel (N6 of PLAN_EVALS_ROUND_2026-12-28): each grant on a marking has a
 * Revoke, which calls `DELETE /markings/{id}/grants/{grant_id}` and shows the server's refusal in its
 * own words (409 for the last manager); a marking no one manages offers "Name a first manager"
 * (`POST /markings/{id}/bootstrap-manager`) to a platform-wide administrator, and says who may when the
 * caller is not one. The markings, their grants and the session are stood in for.
 */

const MARKINGS = [
  { id: "pii", display_name: "PII", category: "PII", description: null, created_at: 1_798_000_000 },
  { id: "legacy", display_name: "Legacy", category: "OLD", description: null, created_at: 1_797_000_000 },
];
const LAST_MANAGER = "This is the marking's last manager grant; grant 'manage' to someone else first";
const ADMIN = { authenticated: true, principal_id: "local-admin", display_name: "Local Administrator", email: null,
                roles: ["administrator"], permissions: ["*"], project_ids: ["*"], auth_mode: "local" };
const ANALYST = { ...ADMIN, principal_id: "u-2", display_name: "Analyst", roles: ["administrator"],
                  permissions: ["view", "edit", "administer"], project_ids: ["depot"] };

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

function fakeMarkingRoutes(page: Page, session: typeof ADMIN) {
  const state = {
    grants: {
      pii: [
        { id: "g_mgr", marking_id: "pii", principal: "local-admin", permission: "manage", created_at: 1_798_000_000 },
        { id: "g_apply", marking_id: "pii", principal: "user:alice", permission: "apply", created_at: 1_798_000_100 },
      ],
      legacy: [] as Array<{ id: string; marking_id: string; principal: string; permission: string; created_at: number }>,
    } as Record<string, Array<{ id: string; marking_id: string; principal: string; permission: string; created_at: number }>>,
    revoked: [] as string[],
    bootstraps: [] as Array<{ marking: string; body: Record<string, unknown> }>,
    bootstrapRefusal: "" as string,
  };
  void page.route((url) => url.pathname === "/auth/session", (route) => json(route, session));
  void page.route((url) => url.pathname === "/markings", (route) =>
    route.request().method() === "GET" ? json(route, MARKINGS) : route.continue());
  void page.route((url) => /^\/markings\/[^/]+\/grants$/.test(url.pathname), (route) => {
    const marking = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[2]);
    return json(route, state.grants[marking] || []);
  });
  void page.route((url) => /^\/markings\/[^/]+\/grants\/[^/]+$/.test(url.pathname), (route) => {
    const [, , marking, , grant] = new URL(route.request().url()).pathname.split("/").map(decodeURIComponent);
    const grants = state.grants[marking];
    const target = grants.find((row) => row.id === grant)!;
    if (target.permission === "manage" && grants.filter((row) => row.permission === "manage").length <= 1) {
      return json(route, { detail: LAST_MANAGER }, 409);
    }
    state.revoked.push(grant);
    state.grants[marking] = grants.filter((row) => row.id !== grant);
    return json(route, { revoked: grant, marking_id: marking });
  });
  void page.route((url) => /^\/markings\/[^/]+\/bootstrap-manager$/.test(url.pathname), (route) => {
    const marking = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[2]);
    const body = route.request().postDataJSON();
    state.bootstraps.push({ marking, body });
    if (state.bootstrapRefusal) return json(route, { detail: state.bootstrapRefusal }, 403);
    const grant = { id: "g_first", marking_id: marking, principal: body.principal || session.principal_id, permission: "manage", created_at: 1_798_500_000 };
    state.grants[marking] = [grant];
    return json(route, grant);
  });
  return state;
}

const grantsPanel = (page: Page) =>
  page.locator("section.panel").filter({ has: page.getByRole("heading", { name: "Marking Grants", exact: true }) });

async function openMarkings(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/workspace/security");
  await expect(grantsPanel(page).getByRole("combobox", { name: "Marking whose grants are shown" })).toHaveValue("pii");
}

test.describe("Security's marking grants (N6)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the panel is the same at every width."));

  test("Revoke removes a grant, and the last manager's refusal is shown in the server's words", async ({ page }) => {
    const routes = fakeMarkingRoutes(page, ADMIN);
    await openMarkings(page);
    const panel = grantsPanel(page);
    const table = panel.getByRole("table", { name: "Grants on PII" });
    await expect(table.getByRole("row")).toHaveCount(3);

    await table.getByRole("button", { name: "Revoke apply grant of user:alice" }).click();
    await expect(panel.getByRole("status")).toContainText("Revoked user:alice's apply grant on PII");
    expect(routes.revoked).toEqual(["g_apply"]);
    await expect(table.getByRole("row"), "the revoked grant is still listed").toHaveCount(2);

    await table.getByRole("button", { name: "Revoke manage grant of local-admin" }).click();
    await expect(panel.locator(".error-state")).toContainText(`${LAST_MANAGER} (409)`);
    expect(routes.revoked, "the last manager was revoked").toEqual(["g_apply"]);
    await expect(table.getByRole("row")).toHaveCount(2);
    await expect(panel.getByRole("button", { name: "Name a first manager" }), "a managed marking offers a first manager").toHaveCount(0);
  });

  test("a platform administrator names a marking's first manager; a refusal is shown", async ({ page }) => {
    const routes = fakeMarkingRoutes(page, ADMIN);
    await openMarkings(page);
    const panel = grantsPanel(page);
    await panel.getByRole("combobox", { name: "Marking whose grants are shown" }).selectOption("legacy");
    await expect(panel.getByRole("note")).toContainText("No one manages Legacy");

    routes.bootstrapRefusal = "Assigning a marking's first manager requires a platform-wide administrator";
    await panel.getByRole("button", { name: "Name a first manager" }).click();
    await expect(panel.locator(".error-state")).toContainText(`${routes.bootstrapRefusal} (403)`);

    routes.bootstrapRefusal = "";
    await panel.getByRole("textbox", { name: "First manager" }).fill("user:bea");
    await panel.getByRole("button", { name: "Name a first manager" }).click();
    await expect(panel.getByRole("status")).toContainText("user:bea now manages Legacy");
    expect(routes.bootstraps).toEqual([{ marking: "legacy", body: {} }, { marking: "legacy", body: { principal: "user:bea" } }]);
    await expect(panel.getByRole("table", { name: "Grants on Legacy" })).toContainText("user:bea");
    await expect(panel.getByRole("button", { name: "Name a first manager" })).toHaveCount(0);
  });

  test("a caller who is not a platform administrator is told who may name the first manager", async ({ page }) => {
    const routes = fakeMarkingRoutes(page, ANALYST);
    await openMarkings(page);
    const panel = grantsPanel(page);
    await panel.getByRole("combobox", { name: "Marking whose grants are shown" }).selectOption("legacy");
    await expect(panel.getByRole("note")).toContainText("Only a platform-wide administrator can name its first manager.");
    await expect(panel.getByRole("button", { name: "Name a first manager" })).toHaveCount(0);
    expect(routes.bootstraps).toEqual([]);
  });

  test("the panel is accessible with a marking no one manages", async ({ page }) => {
    fakeMarkingRoutes(page, ADMIN);
    await openMarkings(page);
    await grantsPanel(page).getByRole("combobox", { name: "Marking whose grants are shown" }).selectOption("legacy");
    await expect(grantsPanel(page).getByRole("button", { name: "Name a first manager" })).toBeVisible();
    await expect(page.locator(".loading-state")).toHaveCount(0);
    const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
    expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);
  });
});
