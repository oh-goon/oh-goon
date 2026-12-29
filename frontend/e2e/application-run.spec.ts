import { expect, test, type Page } from "@playwright/test";

import { DEFAULT_RUN_ID } from "./fixtures/runIds";
import { APPLICATION_RUN_SCENARIO } from "./fixtures/scenarios";
import { openFixture } from "./helpers/navigation";

async function openApplication(page: Page, label: string) {
  await openFixture(page, "runs", APPLICATION_RUN_SCENARIO);
  const row = page.locator(".history-list").getByRole("button", { name: new RegExp(label) });
  await expect(row).toBeVisible();
  await row.click();
  await expect(page).toHaveURL(new RegExp(`run=${DEFAULT_RUN_ID}`));
  const result = page.locator(".operation-result-heading");
  await expect(result.getByText(label, { exact: true })).toBeVisible();
  const digest = result.locator("small");
  await expect(digest).toHaveText(/^sha256:[a-f0-9]{64}$/);
  return digest.innerText();
}

test("application history preserves the recorded execution when the language changes", async ({ page }) => {
  const original = await openApplication(page, "Independent application");
  await openFixture(page, "settings", APPLICATION_RUN_SCENARIO);
  await page.getByRole("main").getByRole("combobox", { name: "Language", exact: true }).selectOption("sv");
  expect(await openApplication(page, "Fristående applikation")).toBe(original);
});
