import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import { ApiClientProvider } from "@/app/ApiClientProvider";
import { SecurityCenter } from "@/features/security/components/SecurityCenter";
import { InMemoryApiClient } from "../../../../tests/support/InMemoryApiClient";

test("downloads the SBOM owned by the latest Run", async () => {
  const client = new InMemoryApiClient();
  const download = vi.spyOn(client, "downloadSbom").mockRejectedValue(new Error("unavailable"));
  const runId = "recorded run ?#snow";
  render(<ApiClientProvider client={client}>
    <SecurityCenter security={null} actionsDisabled={false} onRunRecipe={vi.fn()} onExplorePackage={vi.fn()} sbomRunId={runId} />
  </ApiClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Download latest SBOM bundle" }));
  expect(download).toHaveBeenCalledWith(runId);
  await screen.findByRole("alert");
});
