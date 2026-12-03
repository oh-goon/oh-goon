import { expect, test, type Page } from "@playwright/test";

import { gameTapeFlow, gameTapeRegion } from "./helpers/locators";

if (process.env.OH_GOON_PLAYWRIGHT_RUNTIME === "1") {
  registerRuntimeChecks();
} else {
  registerBrowserAccessCheck();
}

function registerBrowserAccessCheck() {
  test("the browser capability survives reload and stays on its launch origin", async ({ page, baseURL }) => {
    const origin = new URL("/", baseURL).origin;
    const otherOrigin = "http://127.0.0.1:39187";
    const token = "synthetic-browser-local-access";
    const sessions: Record<string, string>[] = [];
    const health: Record<string, string>[] = [];
    const neighbors: Record<string, string>[] = [];

    await page.context().route(`${otherOrigin}/api/**`, async (route) => {
      neighbors.push(await route.request().allHeaders());
      await route.fulfill({ contentType: "text/html", body: "<h1>Another local application</h1>" });
    });
    await page.route(`${origin}/api/**`, async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/local-session") {
        const headers = await route.request().allHeaders();
        sessions.push(headers);
        await route.fulfill({ status: headers["x-oh-goon-local-access"] === token ? 204 : 401 });
      } else {
        if (url.pathname === "/api/health") health.push(await route.request().allHeaders());
        await route.fulfill({ status: 302, headers: { Location: `${otherOrigin}/api/redirect` } });
      }
    });

    await page.goto(`/#access=${token}`);
    await expect(page).toHaveURL(`${origin}/`);
    await expect.poll(() => health.length).toBeGreaterThan(0);
    await page.reload();
    await expect.poll(() => sessions.length).toBe(2);
    await expect.poll(() => health.length).toBeGreaterThan(1);
    for (const headers of [...sessions, ...health]) {
      expect(headers["x-oh-goon-local-access"]).toBe(token);
      expect(headers.cookie).toBeUndefined();
    }
    expect(neighbors).toHaveLength(0);

    await page.goto(`${otherOrigin}/api/health`);
    await expect(page.getByRole("heading", { name: "Another local application" })).toBeVisible();
    expect(neighbors).toHaveLength(1);
    expect(neighbors[0]?.["x-oh-goon-local-access"]).toBeUndefined();
    expect(neighbors[0]?.cookie).toBeUndefined();
    expect(await page.evaluate(() => window.sessionStorage.length)).toBe(0);
  });
}

function registerRuntimeChecks() {
  const repositoryPath = process.env.OH_GOON_RUNTIME_REPOSITORY_PATH;
  const runId = process.env.OH_GOON_RUNTIME_RUN_ID;
  const accessToken = process.env.OH_GOON_RUNTIME_ACCESS_TOKEN ?? "";
  const apiAccess = { headers: { "X-Oh-Goon-Local-Access": accessToken } };

  async function openRuntime(page: Page) {
    const ready = page.waitForResponse((response) =>
      new URL(response.url()).pathname === "/api/local-session" && response.status() === 204,
    );
    await page.goto(`/#access=${accessToken}`);
    const session = await ready;
    expect(session.headers()["set-cookie"]).toBeUndefined();
    await expect(page).not.toHaveURL(/#access=/);
    await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  }

  test("production bundle uses the real API and primary navigation", async ({ page, request }) => {
    const errors: string[] = [];
    page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
    page.on("pageerror", (error) => errors.push(error.message));

    const health = await request.get("/api/health", apiAccess);
    expect(health.ok()).toBeTruthy();

    await openRuntime(page);
    const nav = page.getByRole("navigation", { name: "Main navigation" });
    await nav.getByRole("button", { name: "Repositories", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Repositories" })).toBeVisible();
    await nav.getByRole("button", { name: "Scout", exact: true }).click();
    await expect(page).toHaveURL(/#scout/);
    await expect(page.getByRole("heading", { level: 1, name: "The Scout" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Needs Scouting" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Run CI\/CD/i })).toHaveCount(0);

    await nav.getByRole("button", { name: "Runs", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Runs" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: "Runs" })).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("runtime repository location is persisted through the real HTTP API", async ({ request }) => {
    test.skip(repositoryPath === undefined, "acceptance caller did not supply a server-visible repository path");
    const add = await request.post("/api/locations", { ...apiAccess, data: { path: repositoryPath } });
    expect(add.ok()).toBeTruthy();
    const listed = await request.get("/api/locations", apiAccess);
    expect(listed.ok()).toBeTruthy();
    const payload = await listed.json() as { locations: string[] };
    expect(payload.locations).toContain(repositoryPath);
  });

  test("real acceptance run is visible in Game Tape", async ({ page, request }) => {
    test.skip(runId === undefined, "acceptance caller did not supply a real Fleet Run ID");
    const detail = await request.get(`/api/fleet/runs/${runId}`, apiAccess);
    expect(detail.ok()).toBeTruthy();
    const payload = await detail.json() as { outcome: string; game_tape: unknown };
    expect(payload.outcome).toBe("SUCCESS");
    expect(JSON.stringify(payload.game_tape)).toContain("acceptance-step");

    await openRuntime(page);
    await page.goto(`/#runs?run=${runId}`);
    await expect(page.getByRole("heading", { level: 1, name: "Runs" })).toBeVisible();
    await gameTapeRegion(page).getByRole("button", { name: "Steps", exact: true }).click();
    await expect(gameTapeFlow(page).getByRole("button", {
      name: /^Step \d+: acceptance-step — Passed$/,
    })).toBeVisible();
  });
}
