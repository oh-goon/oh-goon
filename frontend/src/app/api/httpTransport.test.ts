import { afterEach, describe, expect, it, vi } from "vitest";

import { bindLocalAccessToken, executeOperation, readOperation } from "@/app/api/httpTransport";
import { createApiClient } from "@/app/createApiClient";
import { MutationController } from "@/domain/concurrency/MutationController";
import { appDiagnosticStore } from "@/domain/diagnostics/appDiagnosticStore";
import { FleetRunStatus, OperationAction } from "@generated/enums";
import { operations } from "@generated/operations";
import { fixtureRepositoryInstanceId, PRIMARY_REPOSITORY } from "../../../e2e/fixtures/identities";
import { FIXTURE_PLANS } from "../../../e2e/fixtures/plans";
import { runState } from "../../../e2e/fixtures/runProjection";

const healthOperation = operations.health.operationId;

afterEach(() => {
  bindLocalAccessToken(null);
  appDiagnosticStore.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("httpTransport retries", () => {
  it("uses the same explicit origin-scoped access header on a retry", async () => {
    vi.useFakeTimers();
    bindLocalAccessToken("retry-token");
    const fetch = vi.fn()
      .mockRejectedValueOnce(new TypeError("disconnected"))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        code: "LOCAL_ACCESS_REQUIRED", kind: "INVALID_REQUEST", message: "Auth failure",
      }), { status: 401 }));
    vi.stubGlobal("fetch", fetch);

    const pending = expect(readOperation(healthOperation, {})).rejects.toMatchObject({
      code: "LOCAL_ACCESS_REQUIRED",
    });
    await vi.runAllTimersAsync();
    await pending;

    expect(fetch).toHaveBeenCalledTimes(2);
    for (const [url, init] of fetch.mock.calls as [string, RequestInit][]) {
      expect(url).toBe("/api/health");
      expect(init).toMatchObject({ credentials: "omit", mode: "same-origin", redirect: "error" });
      expect(new Headers(init.headers).get("X-Oh-Goon-Local-Access")).toBe("retry-token");
    }
  });

  it("keeps an explicitly budgeted long request open beyond the ordinary timeout", async () => {
    vi.useFakeTimers();
    let respond: (response: Response) => void = () => { throw new Error("No request"); };
    let signal: AbortSignal | null = null;
    const fetchMock = vi.fn((_url: string, init: RequestInit) => {
      signal = init.signal ?? null;
      return new Promise<Response>((resolve) => { respond = resolve; });
    });
    vi.stubGlobal("fetch", fetchMock);
    const pending = executeOperation(
      operations.get_fleet_run_enforcer_receipt.operationId,
      { path: { fleet_run_id: "long-request" } }, undefined, { timeoutMs: 60_000 },
    );
    await vi.advanceTimersByTimeAsync(10_001);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(signal!.aborted).toBe(false);
    respond(new Response("receipt", { status: 200 }));
    await expect(pending).resolves.toBe("receipt");
  });

  it("does not issue a retry after the caller aborts during backoff", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("offline"));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const pending = readOperation(healthOperation, {}, { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await vi.runAllTimersAsync();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not dispatch when the caller signal is already aborted", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    controller.abort();

    await expect(readOperation(healthOperation, {}, { signal: controller.signal })).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("Run admission acknowledgements", () => {
  function startSharedRun(client: ReturnType<typeof createApiClient>, runId: string) {
    const plan = FIXTURE_PLANS.require("python-production-quality-security");
    const id = PRIMARY_REPOSITORY.repository_id;
    return client.startSharedPlanRun(
      runId, plan.planKey, [id], plan.sharedPlanId, plan.sha256, `sha256:${plan.sha256}`,
      { [id]: fixtureRepositoryInstanceId(id) },
    );
  }

  function holdUntilAborted() {
    const fetchMock = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    }));
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("propagates a caller cancellation separately from the transport deadline", async () => {
    vi.useFakeTimers();
    const fetchMock = holdUntilAborted();
    const caller = new AbortController();
    const pending = executeOperation(operations.start_fleet_run.operationId, {
      body: { fleet_run_id: "cancelled", action: OperationAction.INIT },
    }, caller.signal);
    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await vi.runAllTimersAsync();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each(["ordinary", "shared"])("reports an unconfirmed %s Run once, without retrying its POST", async (kind) => {
    vi.useFakeTimers();
    const mutations = new MutationController();
    const client = createApiClient(mutations);
    const id = "unconfirmed-" + kind;
    const fetchMock = holdUntilAborted();

    const pending = kind === "ordinary"
      ? client.startFleetRun(id, OperationAction.INIT)
      : startSharedRun(client, id);
    await vi.advanceTimersByTimeAsync(9_999);
    expect(mutations.getSnapshot()).toBe(true);
    const [, request] = fetchMock.mock.calls[0]!;
    expect(request.method).toBe("POST");
    expect(JSON.parse(String(request.body))).toMatchObject({ fleet_run_id: id });
    expect(request.signal!.aborted).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    expect(request.signal!.aborted).toBe(true);
    await vi.runAllTimersAsync();
    await expect(pending).resolves.toMatchObject({ outcome: "write-error", recovery: "refresh" });
    expect(appDiagnosticStore.getSnapshot()[0]?.code).toBe("BACKEND_TIMEOUT");
    expect(mutations.getSnapshot()).toBe(false);
    expect(mutations.causality.current()).toBe(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("accepts a prompt acknowledgement and disarms its deadline", async () => {
    vi.useFakeTimers();
    const run = runState("prompt", FleetRunStatus.RUNNING, [PRIMARY_REPOSITORY], 1, 0);
    const fetchMock = vi.fn(async (_url: string, _init: RequestInit) => Response.json(run, { status: 202 }));
    vi.stubGlobal("fetch", fetchMock);
    const client = createApiClient(new MutationController());
    await expect(startSharedRun(client, run.fleet_run_id)).resolves.toMatchObject({
      outcome: "saved", value: { fleet_run_id: run.fleet_run_id }, causalityRevision: 1,
    });
    await vi.advanceTimersByTimeAsync(10_001);
    expect(fetchMock.mock.calls[0]![1].signal!.aborted).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
