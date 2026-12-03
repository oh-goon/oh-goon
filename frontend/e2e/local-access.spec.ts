import { expect, test } from "@playwright/test";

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
