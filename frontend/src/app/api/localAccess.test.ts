import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { bindLocalAccessToken, readDownload } from "@/app/api/httpTransport";
import { ensureLocalAccess } from "@/app/api/localAccess";
import { operations } from "@generated/operations";

const accessHeader = "X-Oh-Goon-Local-Access";
const storage = new Map<string, string>();

beforeEach(() => {
  window.history.replaceState({}, "", "/");
  storage.clear();
  vi.spyOn(Storage.prototype, "getItem").mockImplementation((key) => storage.get(key) ?? null);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation((key, value) => { storage.set(key, value); });
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation((key) => { storage.delete(key); });
});

afterEach(() => {
  bindLocalAccessToken(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("removes the launch fragment before authenticating and revalidates the token after reload", async () => {
  window.history.replaceState({}, "", "/?view=local#access=synthetic-local-token");
  const fetch = vi.fn((url: string, init: RequestInit) => {
    expect(window.location.hash).toBe("");
    expect(window.location.search).toBe("?view=local");
    expect(url).toBe("/api/local-session");
    expect(init).toMatchObject({
      method: "GET",
      cache: "no-store",
      credentials: "omit",
      mode: "same-origin",
      redirect: "error",
    });
    expect(new Headers(init.headers).get(accessHeader)).toBe("synthetic-local-token");
    return Promise.resolve(new Response(null, { status: 204 }));
  });
  vi.stubGlobal("fetch", fetch);

  await expect(ensureLocalAccess()).resolves.toEqual({ status: "ready" });
  bindLocalAccessToken(null);
  await expect(ensureLocalAccess()).resolves.toEqual({ status: "ready" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

test("a rejected launch capability clears the stored session and removes the fragment", async () => {
  window.history.replaceState({}, "", "/#access=old-token");
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  vi.stubGlobal("fetch", fetch);

  await expect(ensureLocalAccess()).resolves.toEqual({ status: "ready" });
  window.history.replaceState({}, "", "/#access=rejected-token");
  await expect(ensureLocalAccess()).resolves.toEqual({ status: "required" });
  expect(window.location.hash).toBe("");
  await expect(ensureLocalAccess()).resolves.toEqual({ status: "required" });
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(storage.size).toBe(0);
});

test("a verified token authorizes downloads for the current page if browser storage is blocked", async () => {
  window.history.replaceState({}, "", "/#access=page-token");
  vi.mocked(Storage.prototype.setItem).mockImplementation(() => { throw new DOMException("Blocked"); });
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(new Response("receipt", { headers: { "Content-Type": "application/yaml" } }));
  vi.stubGlobal("fetch", fetch);

  await expect(ensureLocalAccess()).resolves.toEqual({ status: "ready" });
  const receipt = await readDownload(operations.get_fleet_run_enforcer_receipt.operationId, { path: { fleet_run_id: "run id" } });
  expect(await receipt.text()).toBe("receipt");
  const [url, init] = fetch.mock.calls[1] as [string, RequestInit];
  expect(url).toBe("/api/fleet/runs/run%20id/enforcer.yml");
  expect(new Headers(init.headers).get(accessHeader)).toBe("page-token");
});
