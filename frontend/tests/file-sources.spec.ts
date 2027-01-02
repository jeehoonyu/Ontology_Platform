import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * Connected files on Data Onboarding (PLAN_FILE_SOURCES_2027-01-01), against the real server: a module's JSON
 * output connected from the browser in one step, its record list shown as a source of its own, the file loaded
 * again after a change, a CSV whose key a later file breaks (the refusal and the row it names shown, nothing
 * changed), and a file disconnected.
 */

/** Made, or already there from a first try of this test (the suite retries once). */
async function created(request: APIRequestContext, path: string, data: unknown) {
  const response = await request.post(path, { data });
  expect([201, 409], `${path}: ${await response.text()}`).toContain(response.status());
}

function signal(asOf: string, history: Array<[string, number]>) {
  return JSON.stringify({ as_of: asOf, score: history.at(-1)![1], regime: "caution",
    history: history.map(([date, score]) => ({ date, score })) });
}

async function chooseFile(page: Page, name: string, text: string) {
  await page.getByLabel("File (CSV, JSON or JSON Lines)").setInputFiles({ name, mimeType: "application/json", buffer: Buffer.from(text) });
}

async function loadAgain(page: Page, source: string, name: string, text: string) {
  const row = page.getByRole("table", { name: "Connected files" }).getByRole("row").filter({ hasText: source }).first();
  const chooser = page.waitForEvent("filechooser");
  await row.getByRole("button", { name: "Load again…" }).click();
  await (await chooser).setFiles({ name, mimeType: "text/plain", buffer: Buffer.from(text) });
}

test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One width: the panel is one component, and the route sweep covers every width."));

test("a module's output file is connected, loaded again, refused when it breaks its key, and disconnected", async ({ page }, testInfo) => {
  const suffix = testInfo.project.name.replace(/[^a-z0-9]/gi, "_");
  const project = `files_${suffix}`;
  // Source ids, like object ids, are unique across the platform: each width's files are named apart.
  const sig = `rate_signal_${suffix}`;
  const lev = `levels_${suffix}`;
  await created(page.request, "/tenancy/organizations", { id: `files_org_${suffix}`, display_name: `Files ${suffix}` });
  await created(page.request, "/tenancy/projects", { id: project, organization_id: `files_org_${suffix}`, display_name: `Files ${suffix}` });

  // A retry starts clean: the first try's files are disconnected.
  const left = await (await page.request.get(`/file-sources?project_id=${project}`)).json();
  for (const source of left.sources ?? []) {
    if (!source.parent_id) await page.request.delete(`/file-sources/${source.id}`);
  }

  await page.goto("/workspace/imports");
  const panel = page.getByRole("region", { name: "Connected files" }).or(page.locator(".file-sources-panel"));
  await expect(panel.getByRole("heading", { name: "Connected files" })).toBeVisible();
  await panel.getByLabel("Project").selectOption(project);
  await expect(panel.getByText("No files connected to this project.")).toBeVisible();
  await expect(panel.getByText(`watch --project ${project}`)).toBeVisible();

  // One step: the record and its history list.
  await chooseFile(page, `${sig}.json`, signal("2026-06-30", [["2026-04-30", 0], ["2026-05-29", -1], ["2026-06-30", 0]]));
  await panel.getByRole("button", { name: `Connect ${sig}.json as ${sig}` }).click();
  const status = panel.getByRole("status");
  await expect(status).toContainText(`${sig}: 1 rows`);
  await expect(status).toContainText(`${sig}_history: 3 rows`);
  const table = panel.getByRole("table", { name: "Connected files" });
  await expect(table.getByRole("row").filter({ hasText: `history in ${sig}` })).toContainText("date");
  await expect(table.getByRole("row").filter({ hasText: `history in ${sig}` })).toContainText(`loads with ${sig}`);
  // The history list is linked to the record it sits in (PLAN_FILE_SOURCES_2027-01-02).
  await expect(panel.getByRole("list", { name: "Links between files" })).toContainText(`${sig}_history in ${sig}`);

  // The file changes: one history row gone, one new, the record's values changed.
  await loadAgain(page, sig, `${sig}.json`, signal("2026-07-31", [["2026-05-29", -1], ["2026-06-30", 0], ["2026-07-31", -1]]));
  await expect(status).toContainText("1 changed");
  await expect(status).toContainText(`${sig}_history: 3 rows`);
  const history = await (await page.request.get(`/file-sources/${sig}_history`)).json();
  // New on a first try; brought back from the first try's retired objects on a retry.
  expect(history.last_counts).toMatchObject({ retired: 1, unchanged: 2 });
  expect(history.last_counts.created + history.last_counts.reactivated).toBe(1);

  // A CSV keyed by its ticker; a later file repeats a ticker, is refused, and changes nothing.
  await chooseFile(page, `${lev}.csv`, "ticker,kind,price\nAAA,support,10.5\nBBB,support,20.25\n");
  await panel.getByLabel("Key columns (optional)").fill("ticker");
  await panel.getByRole("button", { name: `Connect ${lev}.csv as ${lev}` }).click();
  await expect(status).toContainText(`${lev}: 2 rows`);
  await loadAgain(page, lev, `${lev}.csv`, "ticker,kind,price\nAAA,support,11\nAAA,resistance,30\n");
  await expect(status).toContainText("the key does not name one row each");
  await expect(status).toContainText("row 2");
  await expect(table.getByRole("row").filter({ hasText: lev })).toContainText("FAILED");
  const objects = await (await page.request.get(`/objects/${lev}?project_id=${project}`)).json();
  expect(objects.map((row: { properties: { price: number } }) => row.properties.price).sort()).toEqual([10.5, 20.25]);

  const accessibility = await new AxeBuilder({ page }).include(".file-sources-panel").withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  const blocking = accessibility.violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
  expect(blocking, blocking.map((item) => `${item.id}: ${item.help}`).join("\n")).toEqual([]);

  // Disconnecting asks once more, then retires the objects of the source and its list.
  const signalRow = table.getByRole("row").filter({ hasText: sig }).first();
  await signalRow.getByRole("button", { name: "Disconnect…" }).click();
  await signalRow.getByRole("button", { name: "Keep" }).click();
  await expect(signalRow.getByRole("button", { name: "Disconnect…" })).toBeVisible();
  await signalRow.getByRole("button", { name: "Disconnect…" }).click();
  await signalRow.getByRole("button", { name: "Disconnect and retire its objects" }).click();
  await expect(status).toContainText(`Disconnected ${sig}_history, ${sig}; 4 objects retired`);
  await expect(table.getByRole("row").filter({ hasText: sig })).toHaveCount(0);
});
