import { expect, test } from "@playwright/test";

/**
 * Data Onboarding used to store the generate-draft response as an ImportJob, which
 * made the job id disappear, and it read a transform count no route returns. These
 * fixtures keep the whole response shape and a real transform summary.
 */
test("imports: the generated draft keeps its own ids and reports transform counts", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-1280", "Run the fixture once on desktop.");
  const summary = {
    input_records: 2,
    output_records: 1,
    duplicates_removed: 1,
    warnings: 0
  };
  await page.route("**/imports/csv", (route) => route.fulfill({
    json: {
      id: "job_fixture",
      status: "READY",
      target_dataset_id: "dataset_target",
      schema: {},
      validation_errors: ["Primary key 'asset_id' is not unique"],
      validation: { errors: [] }
    }
  }));
  await page.route("**/imports/jobs/job_fixture/apply-transforms", (route) => route.fulfill({
    json: {
      job: {
        id: "job_fixture",
        status: "READY",
        target_dataset_id: "dataset_target",
        schema: { transform_summary: summary },
        validation: { errors: [] }
      }
    }
  }));
  await page.route("**/imports/jobs/job_fixture", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ json: {
      id: "job_fixture",
      status: "PROMOTED",
      target_dataset_id: "dataset_target",
      schema: { transform_summary: summary },
      validation: { errors: [] }
    } });
  });
  let generationAttempts = 0;
  await page.route("**/imports/jobs/job_fixture/generate-ontology-draft", (route) => {
    generationAttempts += 1;
    if (generationAttempts === 1) {
      return route.fulfill({ status: 500, json: { detail: "Generator unavailable." } });
    }
    return route.fulfill({ json: {
      status: "DRAFT_CREATED",
      job: {
        id: "job_fixture",
        status: "PROMOTED",
        target_dataset_id: "dataset_target",
        schema: { transform_summary: summary },
        validation: { errors: [] }
      },
      dataset: { id: "dataset_promoted", display_name: "Promoted dataset" },
      draft: {
        id: "draft_promoted",
        status: "DRAFT",
        asset_id: "dataset_promoted",
        object_type_id: "type_promoted"
      }
    } });
  });

  await page.goto("/workspace/imports");
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "CSV Import and Transform" }) });
  await expect(panel).toBeVisible();

  await panel.getByRole("button", { name: "Create Job" }).click();
  await expect(panel).toContainText("job_fixture");
  await expect(panel, "the job's validation errors were not shown").toContainText("Primary key 'asset_id' is not unique");
  const row = (label: string) => panel.locator(".kv-grid > div").filter({ hasText: label });
  // A job with no transform says so rather than showing a zero.
  await expect(row("Rows in").locator("dd")).toHaveText("Not transformed");
  await expect(row("Rows out").locator("dd")).toHaveText("Not transformed");

  await panel.getByRole("button", { name: "Apply Transforms" }).click();
  await expect(row("Rows in").locator("dd")).toHaveText("2");
  await expect(row("Rows out").locator("dd")).toHaveText("1");
  await expect(row("Duplicates removed").locator("dd")).toHaveText("1");
  await expect(panel).not.toContainText("Primary key 'asset_id' is not unique");

  // A failed generation reports it, re-reads the job, and does not pretend the draft exists.
  await panel.getByRole("button", { name: "Generate Ontology Draft" }).click();
  const error = page.locator(".error-state");
  await expect(error).toContainText("Draft generation did not complete");
  await expect(error).toContainText("re-read from the server");
  await expect(error).toContainText("Generator unavailable.");
  await expect(panel).toContainText("PROMOTED");
  await expect(panel.locator(".generated-draft")).toHaveCount(0);

  await panel.getByRole("button", { name: "Generate Ontology Draft" }).click();
  const generated = panel.locator(".generated-draft");
  await expect(generated, "the generated draft was not shown").toBeVisible();
  await expect(generated).toContainText("job_fixture");
  await expect(generated).toContainText("dataset_promoted");
  await expect(generated).toContainText("draft_promoted");
  await expect(generated).toContainText("type_promoted");
  await expect(generated).toContainText("saved but not applied");
  await expect(generated).toContainText("did not create");

  // A transform changes the rows the draft describes, so the old draft stops being
  // this job's current draft rather than lingering beside a new transform summary.
  await panel.getByRole("button", { name: "Apply Transforms" }).click();
  await expect(generated, "a draft made before the transform stayed current").toHaveCount(0);

  // A new job starts with no draft too.
  await panel.getByRole("button", { name: "Generate Ontology Draft" }).click();
  await expect(panel.locator(".generated-draft")).toBeVisible();
  await panel.getByRole("button", { name: "Create Job" }).click();
  await expect(panel.locator(".generated-draft"), "a new job inherited the last job's draft").toHaveCount(0);

  await panel.getByRole("button", { name: "Generate Ontology Draft" }).click();
  await panel.locator(".generated-draft").getByRole("button", { name: "Review draft in Ontology Manager" }).click();
  await expect(page).toHaveURL(/\/workspace\/ontology$/);
});
