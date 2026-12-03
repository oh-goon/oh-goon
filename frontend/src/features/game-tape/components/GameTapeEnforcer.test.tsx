import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiClientProvider } from "@/app/ApiClientProvider";
import type { GameTape } from "@generated/models";
import { GameTapeEnforcer } from "@/features/game-tape/components/GameTapeEnforcer";
import { InMemoryApiClient } from "../../../../tests/support/InMemoryApiClient";

function renderEnforcer(available: boolean) {
  const client = new InMemoryApiClient();
  render(<ApiClientProvider client={client}><GameTapeEnforcer
    tape={{ fleet_run_id: "recorded run ?#snow", enforcer_receipt_available: available } as GameTape}
  /></ApiClientProvider>);
  return client;
}

describe("GameTapeEnforcer", () => {
  it("saves the authenticated response as the Run's receipt file", async () => {
    const client = renderEnforcer(true);
    const receipt = new Blob(["verified receipt"]);
    vi.spyOn(client, "downloadEnforcerReceipt").mockResolvedValue(receipt);
    const url = "blob:local-receipt";
    const createObjectURL = vi.fn(() => url);
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static override createObjectURL = createObjectURL;
      static override revokeObjectURL = revokeObjectURL;
    });
    const clicked = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicked(this.href, this.download);
    });
    try {
      fireEvent.click(screen.getByRole("button", { name: "Download enforcer.yml" }));
      await waitFor(() => expect(clicked).toHaveBeenCalledWith(url, "recorded run ?#snow-enforcer.yml"));
      expect(createObjectURL).toHaveBeenCalledWith(receipt);
      await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith(url));
    } finally {
      click.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it("requests the available receipt for the displayed Run and reports a failed download", async () => {
    const client = renderEnforcer(true);
    const download = vi.spyOn(client, "downloadEnforcerReceipt").mockRejectedValue(new Error("unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Download enforcer.yml" }));
    expect(download).toHaveBeenCalledWith("recorded run ?#snow");
    expect(await screen.findByRole("alert")).toHaveTextContent("The download failed.");
  });

  it("states when the backend says no receipt exists", () => {
    renderEnforcer(false);
    expect(screen.getByText("This run does not have an Enforcer receipt.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Download enforcer.yml" })).toBeNull();
  });
});
