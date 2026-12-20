import { expect, test, type Page } from "@playwright/test";

import { FAILED_RUN_ID } from "./fixtures/runIds";
import { gameTapeInspector, gameTapeRegion } from "./helpers/locators";
import { openFixture, openRunFixture } from "./helpers/navigation";

async function expectUnattributedFailure(page: Page, title: string, details: string, structured: string) {
  const panel = gameTapeRegion(page).getByRole("region", { name: title, exact: true });
  await expect(panel.getByText(FAILED_RUN_ID, { exact: true })).toBeVisible();
  await expect(panel.getByText("unknown_execution", { exact: true })).toBeVisible();
  await panel.getByText(details, { exact: true }).click();
  await panel.getByText(structured, { exact: true }).click();
  await expect(panel.locator("pre")).toContainText('"outcome": "FAILED"');
  await expect(panel.locator("pre")).not.toContainText('"provider_failure"');
  await expect(panel).not.toContainText(/transient_refusal|pre_send_unavailable|rate_limit_exceeded/);
  await expect(panel.getByRole("button")).toHaveCount(0);
}

test("A failed Run with native claims and no provider receipt stays unattributed in English and Swedish", async ({ page }) => {
  await openRunFixture(page, { runId: FAILED_RUN_ID });
  await gameTapeRegion(page).getByRole("button", { name: "Jump to Failed Step" }).click();
  const inspector = gameTapeInspector(page);
  await expect(inspector).toHaveAttribute("data-status", "FAILED");
  await expect(inspector.getByRole("region", { name: "Native agent observations" })).toBeVisible();
  await expectUnattributedFailure(page, "Recorded attempt feedback", "Goals, source evidence, budgets and continuation support", "Exact bounded feedback, references and omissions");

  await openFixture(page, "settings");
  await page.getByRole("main").getByRole("combobox", { name: "Language", exact: true }).selectOption("sv");
  await openRunFixture(page, { runId: FAILED_RUN_ID });
  await expectUnattributedFailure(page, "Registrerad återkoppling för försöket", "Mål, källevidens, budget och stöd för fortsättning", "Exakt begränsad återkoppling, referenser och utelämningar");
});
