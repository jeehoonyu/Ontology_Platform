import { expect, type Page } from "@playwright/test";

// The most recently edited artifact may belong to another test or hold a live lease.
export async function openEmptyBuilder(page: Page, route: "workshop" | "aip") {
  const draft = await page.request.post("/artifacts", { data: {
    artifact_type: route === "aip" ? "aip_logic" : "workshop",
    display_name: "Builder " + crypto.randomUUID(),
    state: { nodes: [], edges: [], widgets: [] }, layout: {}
  } });
  expect(draft.ok()).toBeTruthy();
  await page.goto("/workspace/" + route + "?artifact=" + (await draft.json()).id);
  await expect(page.locator(".visual-builder-shell")).toBeVisible();
}
