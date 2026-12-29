import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";

import { ApiClientProvider } from "@/app/ApiClientProvider";
import { RunDetail } from "@/features/history/components/RunDetail";
import { FleetRunStatus, GameTapeStatus } from "@generated/enums";
import { runDetail, runState } from "../../../../e2e/fixtures/runProjection";
import { PRIMARY_REPOSITORY } from "../../../../e2e/fixtures/identities";
import { fixtureRunFeedback } from "../../../../e2e/fixtures/runFeedback";
import { InMemoryApiClient } from "../../../../tests/support/InMemoryApiClient";

function renderDetail(detail: ComponentProps<typeof RunDetail>["detail"], onReadmit = vi.fn()) {
  const client = new InMemoryApiClient();
  render(<ApiClientProvider client={client}><RunDetail
    detail={detail} summary={null} actionsDisabled={false}
    onRunAgain={vi.fn()} onReadmit={onReadmit} onOpenRecovery={vi.fn()}
  /></ApiClientProvider>);
  return client;
}

describe("RunDetail receipt download", () => {
  it("shows a Run-owned application without a repository target or rerun action", () => {
    const id = "application-run";
    const detail = runDetail(runState(id, FleetRunStatus.COMPLETED, [PRIMARY_REPOSITORY], 1, 1), GameTapeStatus.PASSED, false);
    const application = { kind: "application" as const, fleet_run_id: id, subject_id: "application-" + "b".repeat(64), execution_digest: "sha256:" + "a".repeat(64) };
    detail.run.targets = [];
    detail.run.repository_scope = { kind: "APPLICATION" };
    detail.operations = [{ ...detail.operations![0]!, repository: application }];
    detail.repository_admissions = [];
    detail.rerun_supported = false;
    detail.feedback = fixtureRunFeedback(id, { recovery_action: "none" });
    renderDetail(detail);
    expect(screen.getByText("Independent application")).toBeVisible();
    expect(screen.getByText(application.execution_digest)).toBeVisible();
    expect(screen.queryByText(PRIMARY_REPOSITORY.path)).toBeNull();
    expect(screen.queryByRole("button", { name: /^Run .* again$/ })).toBeNull();
  });

  it("requests the available receipt for the recorded Run", async () => {
    const runId = "recorded run ?#snow";
    const detail = runDetail(runState(runId, FleetRunStatus.COMPLETED, [PRIMARY_REPOSITORY], 1, 1), GameTapeStatus.PASSED, false);
    detail.game_tape.enforcer_receipt_available = true;
    const client = renderDetail(detail);
    const download = vi.spyOn(client, "downloadEnforcerReceipt").mockRejectedValue(new Error("unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Download enforcer.yml" }));
    expect(download).toHaveBeenCalledWith(runId);
    await screen.findByRole("alert");
  });
});

describe("RunDetail canonical recovery actions", () => {
  it("uses backend readmission guidance instead of interpreting the failure code", () => {
    const detail = runDetail(runState("run-original", FleetRunStatus.FAILED, [PRIMARY_REPOSITORY], 1, 1), GameTapeStatus.FAILED, true);
    detail.feedback = fixtureRunFeedback("run-original", { recovery_action: "readmit-placement" });
    const onReadmit = vi.fn();
    renderDetail(detail, onReadmit);
    fireEvent.click(screen.getByRole("button", { name: "Retry placement" }));
    expect(onReadmit).toHaveBeenCalledWith("run-original");
    expect(screen.queryByRole("button", { name: /^Run .* again$/ })).toBeNull();
  });

  it.each(["denied", "missing", "foreign", "stale"] as const)("does not infer rerun permission when canonical feedback is %s", (condition) => {
    const detail = runDetail(runState("run-original", FleetRunStatus.FAILED, [PRIMARY_REPOSITORY], 1, 1), GameTapeStatus.FAILED, true);
    detail.rerun_supported = true;
    detail.feedback = fixtureRunFeedback(condition === "foreign" ? "another-run" : "run-original", { recovery_action: condition === "denied" ? "none" : "run-same-target" });
    if (condition === "missing") Reflect.deleteProperty(detail, "feedback");
    if (condition === "stale") detail.journal_revision = 204;
    renderDetail(detail);
    expect(screen.queryByRole("button", { name: /^Run .* again$/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry placement" })).toBeNull();
  });
});
