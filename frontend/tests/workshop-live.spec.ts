import { expect, test } from "@playwright/test";

test("Workshop previews the saved dataset and filters all widgets together", async ({ page }) => {
  const id = "orders_" + Date.now();
  const asset = await page.request.post("/data-assets", { data: {
    id, display_name: id, records: [{ id: "A", status: "open" }, { id: "B", status: "closed" }, { id: "C", status: "open" }]
  } });
  expect(asset.ok()).toBeTruthy();
  const draft = await page.request.post("/artifacts", { data: {
    artifact_type: "workshop", display_name: id, state: { nodes: [], edges: [], widgets: [] }, layout: {}
  } });
  expect(draft.ok()).toBeTruthy();
  await page.goto("/workspace/workshop?artifact=" + (await draft.json()).id);
  const preview = page.getByRole("button", { name: "Preview", exact: true });
  const dialog = page.getByRole("dialog");
  const close = page.getByRole("button", { name: "Back to editor" });
  const binding = page.getByLabel("Bind data", { exact: true });
  for (const label of ["Metric", "Filter", "Object table"]) {
    await page.locator(".node-library-list").getByText(label, { exact: true }).click();
  }
  await preview.click();
  await expect(dialog).toContainText("Bind data");
  await close.click();
  await binding.selectOption(id);
  await preview.click();
  await expect(dialog.locator("output")).toHaveText("3");
  await dialog.getByLabel("Filter column").selectOption("status");
  await dialog.getByLabel("Filter value").selectOption({ label: "open" });
  await expect(dialog.locator("output")).toHaveText("2");
  for (const value of ["A", "C"]) await expect(dialog.getByText(value, { exact: true })).toBeVisible();
  await expect(dialog.getByText("B", { exact: true })).toHaveCount(0);
  await close.click();
  await page.reload();
  await expect(binding).toHaveValue(id);
  await page.route("**/workshop-data/query", route => route.fulfill({ json: { display_name: id, rows: [], matched: 0, total: 0, columns: [], choices: {}, charts: {}, maps: {} } }));
  await preview.click();
  await expect(dialog.locator("output")).toHaveText("0");
  await close.click();
  await page.route("**/workshop-data/query", route => route.fulfill({ status: 403, json: { detail: "Access denied" } }));
  await preview.click();
  await expect(dialog.getByRole("alert")).toContainText("Unable to read dataset");
  await expect(dialog.locator("output")).toHaveCount(0);
  await page.unroute("**/workshop-data/query");
  await dialog.getByRole("button", {name: "Retry Metric"}).click();
  await expect(dialog.locator("output")).toHaveText("3");
});
