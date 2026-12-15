import { expect, test } from "@playwright/test";

test("large dashboard uses bounded server results, numeric charts and map drill-down", async ({ page }, info) => {
  test.setTimeout(90000);
  const source = "scale_" + crypto.randomUUID();
  const count = 50000;
  const response = await page.request.post("/data-assets", { data: { id: source, display_name: "Regional sales",
    records: Array.from({ length: count }, (_,i) => ({
      id: "sale_" + i, month: i % 5 + 1, region: i % 2 ? "East" : "West", amount: i % 5 + 1,
      lat: 32 + (i % 200) / 10, lon: -124 + (Math.floor(i/200) % 250) / 5
    })) } });
  expect(response.ok()).toBeTruthy();
  const draft = await page.request.post("/artifacts", { data: {
    artifact_type: "workshop", display_name: "Regional sales", state: { nodes: [], edges: [], widgets: [] }, layout: {}
  } });
  const id = (await draft.json()).id;
  const payloads: any[] = [];
  const full: string[] = [];
  page.on("request", req => { if (new URL(req.url()).pathname.startsWith("/data-assets")) full.push(req.url()); });
  page.on("response", async res => {
    if (res.url().endsWith("/workshop-data/query") && res.ok()) payloads.push(await res.json());
  });
  await page.goto("/workspace/workshop?artifact=" + id);
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  const field = (name: string) => page.getByLabel(name, { exact: true });
  for (const name of ["Chart", "Map", "Metric", "Filter", "Object table"])
    await page.locator(".node-library-list").getByText(name, { exact: true }).click();
  await field("Bind data").selectOption(source);
  await click("Dashboard");
  await field("Chart type").selectOption("line");
  await field("Chart Group by").selectOption("month");
  await field("Chart aggregation").selectOption("sum");
  await field("Chart Measure").selectOption("amount");
  await click("Apply layout");
  await click("Preview");
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator("output")).toHaveText("50000");
  await expect(dialog.locator(".ws-chart circle")).toHaveCount(5);
  await click("Filter month by 2");
  await expect(dialog.locator("output")).toHaveText("10000");
  await dialog.getByRole("button", {name: /Clear Chart/}).click();
  await expect(dialog.locator("output")).toHaveText("50000");
  await expect(dialog.locator(".ws-chart b")).toHaveText(["10,000","20,000","30,000","40,000","50,000"]);
  await expect(dialog.getByText(/geographic cells/)).toBeVisible();
  await expect(dialog.locator(".ws-map .leaflet-interactive").first()).toBeVisible();
  await expect(dialog.locator(".ws-cluster-count").first()).toBeVisible();
  await dialog.locator(".ws-map .leaflet-interactive").first().click({ timeout: 4000 });
  await expect(dialog.getByRole("button", { name: /Zoom to .* records/ })).toBeVisible();
  await dialog.locator(".leaflet-popup-close-button").click();
  await click("Next page");
  await expect(dialog.getByText("sale_100", { exact: true })).toBeVisible();
  await field("Filter column").selectOption("region");
  await field("Filter value").selectOption({ label: "East" });
  await expect(dialog.locator("output")).toHaveText("25000");
  await expect(dialog.locator(".ws-chart b").last()).toHaveText("25,000");
  await expect(dialog.getByText("sale_1", { exact: true })).toBeVisible();
  await dialog.locator(".leaflet-control-zoom-in").click();
  await page.waitForTimeout(350);
  await click("Search this area");
  await expect(dialog.getByText(/in area/)).toBeVisible();
  await expect.poll(() => Object.values<any>(payloads.at(-1).maps)[0].inside).toBeLessThan(25000);
  await click("Fit all");
  await expect(dialog.getByText(/in area/)).toHaveCount(0);
  await dialog.locator(".leaflet-control-zoom-in").click();
  await page.waitForTimeout(350);
  await click("Filter dashboard to map");
  await expect(dialog.locator("output")).not.toHaveText("25000");
  await click("Clear Map area");
  await expect(dialog.locator("output")).toHaveText("25000");
  await expect(dialog.getByText(/in area/)).toHaveCount(0);
  await page.route("https://tile.openstreetmap.org/**", route => route.abort());
  await click("Street layer");
  await expect(dialog.getByText(/Street tiles unavailable/)).toBeVisible();
  await click("Back to editor");
  await click("Dashboard");
  await field("Chart type").selectOption("area");
  await field("Chart aggregation").selectOption("average");
  await click("Apply layout");
  await click("Preview");
  await expect(dialog.locator(".ws-chart polygon")).toHaveCount(1);
  await expect(dialog.locator(".ws-chart b")).toHaveText(["1","2","3","4","5"]);
  await click("Back to editor");
  await click("Dashboard");
  await field("Chart type").selectOption("donut");
  await field("Chart aggregation").selectOption("count");
  await click("Apply layout");
  await click("Publish");
  const href = await page.getByRole("link", { name: "Open published" }).getAttribute("href");
  await page.goto(href!);
  await expect(page.locator(".ws-donut")).toHaveText("50,000");
  expect(full).toEqual([]);
  expect(payloads.length).toBeGreaterThan(4);
  for (const body of payloads) {
    expect(body.rows.length).toBeLessThanOrEqual(100);
    expect(Object.values<any>(body.maps)[0].points.length).toBeLessThanOrEqual(400);
    expect(JSON.stringify(body).length).toBeLessThan(90000);
  }
  console.log(info.project.name, "max response characters", Math.max(...payloads.map(p => JSON.stringify(p).length)));
});
