import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { ApiClientProvider } from "@/app/ApiClientProvider";
import { writeAppLocation } from "@/app/navigation";
import { CampaignPage } from "@/app/pages/CampaignPage";
import type { ApiClient } from "@/domain/api/ApiClient";
import { InMemoryApiClient } from "@test/InMemoryApiClient";
import { fixtureCampaignResult } from "../../../e2e/fixtures/campaignControls";
import type { AgentCampaignControlReceipt, AgentCampaignControlRequest, AgentCampaignOperator } from "@generated/models";

type Outcome = Awaited<ReturnType<ApiClient["controlAgentCampaign"]>>;
class ControlClient extends InMemoryApiClient {
  campaign = fixtureCampaignResult("supervised");
  submissions: AgentCampaignControlRequest[] = [];
  settle!: (result: Outcome) => void;

  change(values: Partial<AgentCampaignOperator>) {
    this.campaign = { ...this.campaign, operator: { ...this.campaign.operator!, ...values } };
  }
  override async agentCampaign() { return this.campaign; }
  override controlAgentCampaign(id: string, request: AgentCampaignControlRequest): Promise<Outcome> {
    expect(id).toBe(this.campaign.campaign_id);
    this.submissions.push(request);
    return new Promise((resolve) => { this.settle = resolve; });
  }
  receipt(): AgentCampaignControlReceipt {
    return {
      ...this.submissions[0]!, campaign_id: this.campaign.campaign_id, revision: 204,
      active_run_id: this.campaign.operator!.active_run_id, recorded_at: "2026-08-21T16:01:00Z",
    };
  }
}

beforeEach(() => { window.location.hash = "#runs?campaign=campaign-browser-original"; });

async function mount(client: ControlClient) {
  render(<ApiClientProvider client={client}><CampaignPage /></ApiClientProvider>);
  return within(await screen.findByRole("region", { name: "Campaign controls" }));
}
const button = (name: string) => screen.getByRole("button", { name });
const refresh = () => fireEvent.click(button("Refresh campaign"));

describe("Supervised campaign controls", () => {
  it("keeps an admitted Run and its cancellation visible after supervision is disabled", async () => {
    const client = new ControlClient();
    client.change({ state: "disabled", allowed_actions: ["cancel"], next_safe_action: "await_current_run" });
    const panel = await mount(client);
    expect(screen.getByText("Supervision disabled")).toBeVisible();
    expect(screen.getByText("Wait for the active Run to settle.")).toBeVisible();
    expect(panel.getByRole("button", { name: "Review cancellation" })).toBeEnabled();
    expect(panel.queryByRole("button", { name: /pause|resume/i })).toBeNull();
    expect(client.submissions).toEqual([]);
  });

  it("binds a single explicit request to the preview and reads a lost receipt without replay", async () => {
    const client = new ControlClient();
    const panel = await mount(client);
    expect(screen.queryByRole("button", { name: "Confirm cancellation" })).toBeNull();
    expect(screen.getByRole("region", { name: "Measured check results" })).toHaveTextContent("check-tax");
    fireEvent.click(button("Review pause"));
    expect(panel.getByRole("heading", { name: "Review pause" })).toHaveFocus();
    expect(panel.getByText("src")).toBeVisible();
    expect(panel.getByText("verify-orders")).toBeVisible();
    expect(panel.getByText("5 / 7")).toBeVisible();
    expect(panel.queryByRole("textbox")).toBeNull();
    fireEvent.click(button("Go back"));
    fireEvent.click(button("Review cancellation"));
    expect(client.submissions).toEqual([]);
    const confirm = button("Confirm cancellation");
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(client.submissions).toEqual([{
      action: "cancel", expected_revision: 4, authority_token: "e".repeat(64), request_id: expect.stringMatching(/^[a-f0-9-]{36}$/),
    }]);
    expect(button("Review cancellation")).toBeDisabled();
    await act(async () => client.settle({ outcome: "write-error", diagnosticId: "lost", recovery: "retry" }));
    expect(panel.getByText(/Receipt unconfirmed/)).toBeVisible();
    expect(button("Review cancellation")).toBeDisabled();
    const receipt = client.receipt();
    client.change({ controls: [receipt], revision: receipt.revision, state: "cancel_requested", allowed_actions: [], authority_token: null, next_safe_action: "await_cleanup" });
    refresh();
    expect(await screen.findByText("Wait for cleanup confirmation.")).toBeVisible();
    expect(panel.getByRole("status")).toHaveTextContent("Cancellation request recorded");
    expect(screen.getByText("Cleanup pending")).toBeVisible();
    expect(document.body).not.toHaveTextContent(receipt.authority_token);
    expect(window.location.hash).not.toContain(receipt.authority_token);
    expect(panel.queryByRole("button")).toBeNull();
    expect(client.submissions).toHaveLength(1);
    client.change({ cleanup: "verified", active_run_id: null, next_safe_action: "review_history" });
    refresh();
    expect(await screen.findByText("Cleanup verified")).toBeVisible();
  });

  it.each([
    { revision: 5 }, { authority_token: "c".repeat(64) }, { active_run_id: null }, { allowed_actions: ["cancel"] as const },
  ])("rejects a changed preview before sending %j", async (changes) => {
    const client = new ControlClient();
    const panel = await mount(client);
    fireEvent.click(button("Review pause"));
    client.change("allowed_actions" in changes ? { allowed_actions: ["cancel"] } : changes);
    refresh();
    expect(await panel.findByRole("alert")).toHaveTextContent("out of date");
    expect(panel.queryByRole("button", { name: "Confirm pause" })).toBeNull();
    expect(client.submissions).toHaveLength(0);
  });

  it("allows elapsed time to advance but never submits while the campaign selection or read is stale", async () => {
    const client = new ControlClient();
    await mount(client);
    fireEvent.click(button("Review pause"));
    client.change({ remaining_seconds: 31 });
    refresh();
    expect(await screen.findByText("31 s / 120 s")).toBeVisible();
    expect(button("Confirm pause")).toBeEnabled();
    const input = screen.getByLabelText("Campaign");
    fireEvent.change(input, { target: { value: "different" } });
    expect(button("Confirm pause")).toBeDisabled();
    fireEvent.change(input, { target: { value: client.campaign.campaign_id } });
    client.campaign = { ...client.campaign, intent: { ...client.campaign.intent!, campaign_id: "different" } };
    refresh();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(button("Confirm pause")).toBeDisabled();
    expect(client.submissions).toEqual([]);
  });

  it("disables stale consent, then requires a new review to request resume", async () => {
    const client = new ControlClient();
    const panel = await mount(client);
    fireEvent.click(button("Review pause"));
    fireEvent.click(button("Confirm pause"));
    await act(async () => client.settle({ outcome: "stale", diagnosticId: "stale" }));
    expect(panel.getByText(/request conflicted/)).toBeVisible();
    expect(button("Review pause")).toBeDisabled();
    client.change({ state: "paused", allowed_actions: ["resume"], authority_token: "d".repeat(64), revision: 203, active_run_id: null });
    refresh();
    fireEvent.click(await panel.findByRole("button", { name: "Review resume" }));
    expect(panel.getByText(/revalidate the source and original approvals/)).toBeVisible();
    expect(client.submissions).toHaveLength(1);
    fireEvent.click(button("Confirm resume"));
    const request = client.submissions[1]!;
    expect(request).toMatchObject({ action: "resume", expected_revision: 203, authority_token: "d".repeat(64) });
    expect(request.request_id).not.toBe(client.submissions[0]!.request_id);
    await act(async () => client.settle({ outcome: "saved", value: { ...client.receipt(), ...request }, causalityRevision: 1 }));
    expect(panel.getByText(/Resume request recorded/)).toBeVisible();
    expect(button("Review resume")).toBeDisabled();
  });

  it("rejects an unrelated acknowledgment and never assumes cleanup from a receipt", async () => {
    const client = new ControlClient();
    const panel = await mount(client);
    fireEvent.click(button("Review cancellation"));
    fireEvent.click(button("Confirm cancellation"));
    await act(async () => client.settle({ outcome: "saved", value: { ...client.receipt(), request_id: "unrelated" }, causalityRevision: 1 }));
    expect(panel.getByText(/Receipt unconfirmed/)).toBeVisible();
    expect(panel.queryByText(/Cancellation request recorded/)).toBeNull();
    expect(screen.getByText("Cleanup pending")).toBeVisible();
    client.change({ remaining_seconds: 45 });
    refresh();
    expect(await screen.findByText("45 s")).toBeVisible();
    expect(client.submissions).toHaveLength(1);
    fireEvent.click(button("Review cancellation"));
    expect(panel.getByText(/Confirmation reuses/)).toBeVisible();
    fireEvent.click(button("Confirm cancellation"));
    expect(client.submissions).toHaveLength(2);
    expect(client.submissions[1]).toEqual(client.submissions[0]);
    await act(async () => client.settle({ outcome: "saved", value: client.receipt(), causalityRevision: 2 }));
    expect(panel.getByText(/Cancellation request recorded/)).toBeVisible();
    expect(screen.getByText("Cleanup pending")).toBeVisible();
  });

  it("keeps unavailable measurements distinct from zero and withholds controls without a token", async () => {
    const client = new ControlClient();
    client.change({ authority_token: null, goal_summary: null, waiting_seconds: 0, active_seconds: null, final_candidate: "final-identity" });
    const panel = await mount(client);
    expect(panel.queryByRole("button")).toBeNull();
    const status = within(screen.getByRole("region", { name: "Campaign progress" }));
    expect(status.getByText("a".repeat(64))).toBeVisible();
    expect(status.getByText("Active").nextElementSibling).toHaveTextContent("Unknown");
    expect(status.getByText("Waiting").nextElementSibling).toHaveTextContent("0 s");
    expect(status.getByText("final-identity")).toBeVisible();
    expect(client.submissions).toHaveLength(0);
  });

  it("does not claim a late response after the operator has navigated away", async () => {
    const client = new ControlClient();
    const panel = await mount(client);
    fireEvent.click(button("Review pause"));
    fireEvent.click(button("Confirm pause"));
    act(() => writeAppLocation("push", "runs", { campaign: "another" }));
    await act(async () => client.settle({ outcome: "saved", value: client.receipt(), causalityRevision: 1 }));
    expect(panel.queryByText(/Pause request recorded/)).toBeNull();
  });
});
