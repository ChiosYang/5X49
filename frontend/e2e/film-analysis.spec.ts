import { expect, test } from "@playwright/test";
import en from "../messages/en.json";

test("film analysis shows the failure and a successful retry without a reload", async ({ page, request }) => {
  const backend = process.env.E2E_BACKEND!;
  const headers = { "x-e2e-token": process.env.E2E_TOKEN! };
  const fixture = await request.post(`${backend}/__e2e/control`, {
    headers, data: { action: "manual_metadata_fixture" },
  });
  expect(fixture.ok()).toBeTruthy();
  const { film_id: filmId } = await fixture.json();
  try {
    await page.goto(`/en/library/${filmId}`);
    const section = page.locator("#film-analysis");
    // The isolated backend has no provider key. The POST succeeds before the worker fails.
    const accepted = page.waitForResponse(response =>
      response.url().endsWith(`/films/${filmId}/analysis-runs`) && response.request().method() === "POST");
    await section.getByRole("button", { name: en.Genealogy.trigger }).click();
    const workflow = await (await accepted).json();
    expect(workflow.workflow_id).toBeTruthy();
    await expect(section.getByText(en.Genealogy.providerNotConfigured, { exact: true })).toBeVisible({ timeout: 20000 });
    await expect(section.getByRole("button", { name: en.Genealogy.trigger })).toBeEnabled();
    const analysis = await (await request.get(`${backend}/films/${filmId}/analysis`)).json();
    expect(analysis.run.error_code).toBe("analysis_provider_not_configured");

    const configured = await request.post(`${backend}/__e2e/control`, {
      headers, data: { action: "performance_analysis", film_id: filmId },
    });
    expect(configured.ok()).toBeTruthy();
    await section.getByRole("button", { name: en.Genealogy.trigger }).click();
    await expect(section.getByText("Synthetic performance sample.")).toBeVisible({ timeout: 20000 });
    await expect(section.getByText("Model · performance-fixture")).toBeVisible();
    await expect(section.getByText(en.Genealogy.providerNotConfigured)).toHaveCount(0);
  } finally {
    await request.post(`${backend}/__e2e/control`, { headers, data: { action: "restore_analysis_provider" } });
    await request.post(`${backend}/__e2e/control`, { headers, data: { action: "identity_cleanup" } });
  }
});
