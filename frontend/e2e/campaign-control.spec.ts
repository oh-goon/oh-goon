import { expect, test } from "@playwright/test";

import { SUPERVISED_RUN_ID } from "./fixtures/campaignControls";
import { gameTapeRegion } from "./helpers/locators";
import { openFixture, openRunFixture } from "./helpers/navigation";

test("Game Tape observes progress and links to a separately confirmed cancellation", async ({ page }) => {
  await openRunFixture(page, { scenario: "agent-supervision", view: "summary" });
  const tape = gameTapeRegion(page);
  const observation = tape.getByRole("region", { name: "Campaign progress" });
  await expect(observation.getByText("Reconcile order totals")).toBeVisible();
  await expect(observation.getByText(SUPERVISED_RUN_ID)).toBeVisible();
  await expect(observation.getByText("Temporary refusal")).toBeVisible();
  await expect(observation.getByText("check-tax")).toBeVisible();
  await expect(observation.getByText("12 s")).toBeVisible();
  await expect(observation.getByText("5 s")).toBeVisible();
  await expect(tape.getByRole("region", { name: "Measured check results" })).toContainText("measured-candidate");
  await expect(tape.getByRole("button", { name: /Review pause|Review cancellation|Confirm cancellation/ })).toHaveCount(0);
  await tape.getByRole("link", { name: "Open original campaign" }).click();
  await expect(page).toHaveURL(/#runs\?campaign=campaign-browser-original$/);
  const controls = page.getByRole("region", { name: "Campaign controls" });
  await controls.getByRole("button", { name: "Review cancellation" }).click();
  await expect(controls.getByRole("heading", { name: "Review cancellation" })).toBeFocused();
  await expect(controls.getByText("verify-orders")).toBeVisible();
  await expect(controls.getByText("5 / 7")).toBeVisible();
  await expect(controls.getByText("src", { exact: true })).toBeVisible();
  await expect(controls.getByRole("textbox")).toHaveCount(0);
  await controls.getByRole("button", { name: "Confirm cancellation" }).click();
  await expect(controls.getByRole("status")).toContainText("Cancellation request recorded. Check cleanup separately.");
  await page.getByRole("button", { name: "Refresh campaign" }).click();
  const status = page.getByRole("region", { name: "Campaign progress" });
  await expect(status.getByText("Cancellation requested", { exact: true })).toBeVisible();
  await expect(status.getByText("Cleanup pending")).toBeVisible();
  await expect(status.getByText("Wait for cleanup confirmation.")).toBeVisible();
  await expect(controls.getByRole("button")).toHaveCount(0);
  await controls.getByText("Recorded control requests").click();
  await expect(controls.getByRole("listitem")).toHaveCount(1);
  await expect(page.locator("main")).not.toContainText("authority_token");
});

test("Disabled supervision keeps the original Run available for inspection and explicit cancellation", async ({ page }) => {
  const route = "runs?campaign=campaign-browser-original";
  await openFixture(page, route, "agent-supervision-disabled");
  const progress = page.getByRole("region", { name: "Campaign progress" });
  await expect(progress.getByText("Supervision disabled")).toBeVisible();
  await expect(progress.getByText(SUPERVISED_RUN_ID)).toBeVisible();
  await expect(progress.getByText("Wait for the active Run to settle.")).toBeVisible();
  const controls = page.getByRole("region", { name: "Campaign controls" });
  await expect(controls.getByRole("button")).toHaveCount(1);
  await controls.getByRole("button", { name: "Review cancellation" }).click();
  await expect(controls.getByText("verify-orders")).toBeVisible();
  await expect(controls.getByText("src", { exact: true })).toBeVisible();
  await page.reload();
  await expect(progress.getByText("Supervision disabled")).toBeVisible();
  await expect(controls.getByRole("button", { name: "Review cancellation" })).toBeEnabled();

  await openFixture(page, "settings");
  await page.getByRole("main").getByRole("combobox", { name: "Language", exact: true }).selectOption("sv");
  await openFixture(page, route, "agent-supervision-disabled");
  await expect(page.getByText("Övervakad körning avstängd")).toBeVisible();
  await expect(page.getByText("Vänta tills den aktiva körningen är avslutad.")).toBeVisible();
  const panel = page.getByRole("region", { name: "Kampanjkontroller" });
  await expect(panel.getByRole("button")).toHaveCount(1);
  await panel.getByRole("button", { name: "Granska avbrott" }).click();
  await panel.getByRole("button", { name: "Bekräfta avbrott" }).click();
  await expect(panel.getByRole("status")).toContainText("Begäran om avbrott registrerad. Kontrollera rensningen separat.");
  // The disabled campaign still polls every five seconds until the active Run settles.
  await expect(page.getByText("Vänta på bekräftelse av rensningen.")).toBeVisible({ timeout: 10_000 });
  await expect(panel.getByRole("button")).toHaveCount(0);
});

test("Campaign review wraps opaque identifiers and preserves controls in Swedish", async ({ page }) => {
  await openFixture(page, "settings");
  await page.getByRole("main").getByRole("combobox", { name: "Language", exact: true }).selectOption("sv");
  await page.setViewportSize({ width: 375, height: 812 });
  await openFixture(page, "runs?campaign=campaign-browser-original", "agent-supervision");
  const controls = page.getByRole("region", { name: "Kampanjkontroller" });
  await controls.getByRole("button", { name: "Granska paus" }).click();
  await expect(controls.getByRole("button", { name: "Bekräfta paus" })).toBeEnabled();
  await expect(page.getByText("Tillfällig avvisning")).toBeVisible();
  await expect(controls.getByText("Godkända skrivsökvägar")).toBeVisible();
  expect(await controls.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await controls.getByRole("button", { name: "Gå tillbaka" }).click();
  await expect(controls.getByRole("button", { name: "Granska paus" })).toBeEnabled();
});
