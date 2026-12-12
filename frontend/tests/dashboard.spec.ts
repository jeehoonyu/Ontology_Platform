import { expect, test } from "@playwright/test";

test("resize, move, bind, publish and revise a dashboard", async ({ page }, info) => {
  const suffix = crypto.randomUUID();
  const orders = "orders_" + suffix;
  const inventory = "inventory_" + suffix;
  for (const [id, records] of [
    [orders, [{ id: "A", state: "open", y: 49, x: -123 }, { id: "B", state: "closed", y: 40, x: -75 }, { id: "C", state: "open", y: null, x: 0 }]],
    [inventory, [{ id: "item" }]]
  ] as const) {
    const response = await page.request.post("/data-assets", { data: { id, display_name: id, records } });
    expect(response.ok()).toBeTruthy();
  }
  const draft = await page.request.post("/artifacts", { data: {
    artifact_type: "workshop", display_name: "Warehouse overview", state: { nodes: [], edges: [], widgets: [] }, layout: {}
  } });
  const id = (await draft.json()).id;
  await page.goto("/workspace/workshop?artifact=" + id);
  expect((await page.request.get("/artifacts/" + id + "/published")).status()).toBe(404);
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  const field = (name: string) => page.getByLabel(name, { exact: true });
  for (const name of ["Metric", "Filter", "Chart", "Map", "Object table"])
    await page.locator(".node-library-list").getByText(name, { exact: true }).click();
  await field("Bind data").selectOption(orders);
  if (info.project.name === "desktop-1280") {
    await click("Publish");
    await expect(page.getByText(/Choose distinct latitude/)).toBeVisible();
    await expect(page.getByRole("link", { name: "Open published" })).toHaveCount(0);
  }
  await click("Dashboard");
  await click("Add section");
  await field("Section 2 name").fill("Geography");
  await field("Overview width").press("Home");
  for (let i = 0; i < 3; i++) await field("Overview width").press("ArrowRight");
  if (info.project.name === "desktop-1280") {
    const grip = page.getByRole("button", { name: "Resize Geography" });
    await grip.scrollIntoViewIfNeeded();
    const box = (await grip.boundingBox())!;
    await page.mouse.move(box.x + 10, box.y + 10);
    await page.mouse.down();
    await page.mouse.move(box.x - 80, box.y + 50, { steps: 10 });
    await page.mouse.up();
    await expect(field("Geography width")).toHaveValue("5");
    await expect(field("Geography height")).toHaveValue("220");
    await field("Geography width").press("ArrowRight");
  }
  await field("Geography height").press("End");
  await field("Metric dataset").selectOption(inventory);
  await field("Chart Group by").selectOption("state");
  await field("Map Latitude").selectOption("y");
  await field("Map Longitude").selectOption("x");
  if (info.project.name === "desktop-1280") {
    const grip = page.getByRole("button", { name: "Move Map", exact: true });
    const target = page.getByText("Drop here · Geography");
    await grip.scrollIntoViewIfNeeded();
    const a = (await grip.boundingBox())!;
    const b = (await target.boundingBox())!;
    await page.mouse.move(a.x + 12, a.y + 12);
    await page.mouse.down();
    await page.mouse.move(b.x + 24, b.y + 15, { steps: 20 });
    await expect(target.locator("..")).toHaveClass(/over/);
    await page.keyboard.press("Escape");
    await page.mouse.up();
    await expect(field("Map section").locator("option:checked")).toHaveText("Overview");
    await page.mouse.move(a.x + 12, a.y + 12);
    await page.mouse.down();
    await page.mouse.move(b.x + 24, b.y + 15, { steps: 20 });
    await expect(target.locator("..")).toHaveClass(/over/);
    await page.mouse.up();
    // dnd-kit swallows the click immediately following pointer-up.
    await page.waitForTimeout(100);
  } else await field("Map section").selectOption({ label: "Geography" });
  await expect(field("Map section").locator("option:checked")).toHaveText("Geography");
  await click("Apply layout");
  await click("Undo");
  await click("Dashboard");
  await expect(field("Section 2 name")).toHaveCount(0);
  await click("Cancel");
  await click("Redo");
  await click("Preview");
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".ws-map .leaflet-interactive")).toHaveCount(2);
  await expect(dialog.locator("output")).toHaveText("1");
  await expect(dialog.locator(".ws-chart")).toContainText("Count by state");
  await expect(dialog.locator(".ws-section").last()).toContainText("2 mapped · 1 skipped");
  await expect(dialog.locator(".ws-section").last()).toHaveCSS("min-height", "800px");
  await field("Filter column").selectOption("state");
  await field("Filter value").selectOption({ label: "open" });
  await expect(dialog.locator(".ws-map .leaflet-interactive")).toHaveCount(1);
  await expect(dialog.locator(".ws-chart b")).toHaveText("2");
  await expect(dialog.locator("output")).toHaveText("1");
  await click("Back to editor");
  if (info.project.name === "desktop-1280") {
    await page.route("**/artifacts/" + id + "/publish", route =>
      route.fulfill({ status: 403, json: { detail: "Publishing denied" } }), { times: 1 });
    await click("Publish");
    await expect(page.getByText(/Publishing denied/)).toBeVisible();
    await expect(page.getByRole("link", { name: "Open published" })).toHaveCount(0);
  }
  await click("Publish");
  const link = page.getByRole("link", { name: "Open published" });
  await expect(link).toBeVisible();
  const href = (await link.getAttribute("href"))!;
  await page.reload();
  await click("Dashboard");
  await expect(field("Overview width")).toHaveValue("6");
  await expect(field("Metric dataset")).toHaveValue(inventory);
  await field("Section 2 name").fill("Draft only");
  await click("Apply layout");
  await click("Preview");
  await expect(dialog).toContainText("Draft only");
  await click("Back to editor");
  const viewer = await page.context().newPage();
  await viewer.goto(new URL(href, page.url()).href);
  const published = viewer.locator(".ws-published");
  await expect(published).toContainText("Geography");
  await expect(published).not.toContainText("Draft only");
  await expect(published.locator("output")).toHaveText("1");
  await expect(published.locator(".ws-map .leaflet-interactive")).toHaveCount(2);
  await expect(viewer.locator(".visual-builder-shell")).toHaveCount(0);
  await click("Publish");
  await expect(page.getByText(/Published revision/)).toBeVisible();
  await viewer.reload();
  await expect(published).toContainText("Draft only");
});
