import { expect, type Page } from "@playwright/test";

/**
 * Opens an app the way a person does from the sidebar at 1101 and wider: Applications, the app's
 * row in the launcher, then Open (GOAL_HOME H6). Not a spec, so the runner does not collect it.
 */
export async function openApp(page: Page, label: string) {
  await page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true }).click();
  const apps = page.getByRole("dialog", { name: "Applications" });
  await apps.getByRole("option", { name: label, exact: true }).click();
  await apps.getByRole("link", { name: `Open ${label}`, exact: true }).click();
  await expect(apps).toBeHidden();
}
