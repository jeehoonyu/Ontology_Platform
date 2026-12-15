import { expect, test } from "@playwright/test";

test("live studio separates personal panes from published widget positions", async ({page}, info) => {
  test.setTimeout(45000);
  const source = "studio_" + crypto.randomUUID();
  const created = await page.request.post("/data-assets", { data: {
    id: source, display_name: "Studio orders", records: [{ id: "a", status: "open", lat: 49, lng: -123 }, { id: "b", status: "closed", lat: 45, lng: -73 }]
  }});
  expect(created.ok()).toBeTruthy();
  const nodes = ["metric","filter","chart","object_table","map"].map((kind, index) => ({
    id: kind, position: { x: index*220, y: 30 }, data: { label: kind, nodeType: kind, workshopDataset: source }
  }));
  const draft = await page.request.post("/artifacts", {data: { artifact_type: "workshop", display_name: "Studio smoke test",
    state: { nodes, edges: [], widgets: [], dashboard: [
      { id: "a", name: "Summary", width: 12, height: 180, items: ["metric","filter","chart"] },
      { id: "b", name: "Details", width: 12, height: 180, items: ["object_table","map"] }
    ] }, layout: {} }});
  const id = (await draft.json()).id;
  await page.goto("/workspace/workshop?artifact=" + id);
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click({timeout:5000});
  const dialog = page.getByRole("dialog");
  const field = (name: string) => dialog.getByLabel(name, { exact: true });
  const metric = dialog.locator('[data-widget="metric"]');
  const width = field("Widget width");
  const narrow = info.project.name === "mobile-375" || info.project.name === "tablet-768";
  async function open() {
    await click("Live Studio");
    await expect(dialog.locator("output")).toHaveText("2");
    if (narrow) await dialog.getByText("Widget settings",{exact:true}).click();
  }
  await open();
  await expect(dialog.locator(".ws-chart b")).toHaveCount(2);
  await expect(width).toHaveValue("6");
  await width.press("ArrowLeft");
  await expect(width).toHaveValue("5");
  await click("Cancel");
  await open();
  await expect(width).toHaveValue("6");
  if (info.project.name === "desktop-1280") {
    const drag = async (from: {x:number; y:number}, x: number, y:number) => {
      await page.mouse.move(from.x,from.y);
      await page.mouse.down();
      await page.mouse.move(from.x+x,from.y+y,{steps:14});
      await page.mouse.up();
    };
    const inspector = dialog.locator(".studio-inspector");
    const old = (await inspector.boundingBox())!;
    const sash = dialog.locator(".dv-sash").first();
    const pos = (await sash.boundingBox())!;
    await drag({x:pos.x+pos.width/2,y:pos.y+pos.height/2},-55,0);
    await expect.poll(async()=> (await inspector.boundingBox())!.width).toBeGreaterThan(old.width+25);
    await click("Cancel");
    await open();
    await expect.poll(async()=> (await inspector.boundingBox())!.width).toBeGreaterThan(old.width+25);
    await click("Reset studio panes");
    await expect.poll(async()=> (await inspector.boundingBox())!.width).toBeCloseTo(old.width,0);
    await metric.locator(".react-resizable-handle").hover();
    const grip = (await metric.locator(".react-resizable-handle").boundingBox())!;
    await drag({x:grip.x+grip.width/2,y:grip.y+grip.height/2},-120,44);
    await expect(width).toHaveValue("4");
    await expect(field("Widget height")).toHaveValue("5");
    await metric.locator(".ws-live-handle").hover();
    const handle = (await metric.locator(".ws-live-handle").boundingBox())!;
    await drag({x:handle.x+30,y:handle.y+13},68,0);
    await expect(field("Column offset")).toHaveValue("1");
    await field("filter column").selectOption("status");
    await field("filter value").selectOption({label:"open"});
    await expect(metric.locator("output")).toHaveText("1");
    await expect(dialog.locator(".ws-chart b")).toHaveCount(1);
  } else {
    await width.press("ArrowLeft");
    await width.press("ArrowLeft");
  }
  await field("Widget section").selectOption("b");
  await expect(dialog.locator(".ws-section").last().locator("output")).toHaveCount(1);
  await click("Apply changes");
  await click("Undo");
  await open();
  await expect(width).toHaveValue("6");
  await click("Cancel");
  await click("Redo");
  await click("Preview");
  await expect(dialog.locator(".ws-section").last().locator("output")).toHaveText("2");
  await click("Back to editor");
  await page.reload();
  await open();
  await expect(field("Widget section")).toHaveValue("b");
  await expect(width).toHaveValue("4");
  await click("Cancel");
  await click("Publish");
  await expect(page.getByRole("link", {name:"Open published"})).toBeVisible();
  const href = await page.getByRole("link",{name:"Open published"}).getAttribute("href");
  if (info.project.name === "desktop-1280") {
    await open();
    await field("Widget section").selectOption("a");
    await click("Apply changes");
    await click("Save");
    await expect(page.locator(".operation-message")).toContainText("Saved revision");
    await open();
    await expect(field("Widget section")).toHaveValue("a");
    await click("Cancel");
  }
  await page.goto(href!);
  const published = page.locator(".ws-published");
  await expect(published.locator(".ws-section").last().locator("output")).toHaveText("2");
  await expect(published.locator(".ws-live-handle")).toHaveCount(0);
  if (narrow && info.project.name === "mobile-375") await expect(published.locator(".stacked")).toHaveCount(5);
});
