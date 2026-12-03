import { afterEach, expect, test, vi } from "vitest";

import runtime from "../playwright.runtime.config";

vi.hoisted(() => {
  vi.stubEnv("OH_GOON_PLAYWRIGHT_RUNTIME", undefined);
  vi.stubEnv("OH_GOON_RUNTIME_ACCESS_TOKEN", "synthetic-runtime-browser-token");
  vi.stubEnv("OH_GOON_RUNTIME_URL", "http://127.0.0.1:39188");
});

afterEach(() => {
  vi.unstubAllEnvs();
});

test("runtime browser contexts never inherit a configured local API capability", () => {
  expect(runtime.use?.baseURL).toBe("http://127.0.0.1:39188");
  expect(runtime.use?.extraHTTPHeaders).toBeUndefined();
  for (const project of runtime.projects ?? []) {
    expect(project.use?.extraHTTPHeaders).toBeUndefined();
  }
});
