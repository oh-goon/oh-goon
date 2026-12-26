import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { AgentCampaignResult } from "@generated/models";
import { GameTapeCampaignOverview } from "@/features/game-tape/components/GameTapeCampaignOverview";

function result(overrides: Partial<AgentCampaignResult> = {}): AgentCampaignResult {
  return {
    campaign_id: "campaign-1",
    schema: "oh-goon.agent-campaign-result/v2",
    result: "failed",
    complete: false,
    incomplete_reasons: ["Verification failed in phase repair"],
    journal_revision: 12,
    decision_history: [
      {
        revision: 3,
        session_id: "session-1",
        fact: {
          kind: "phase",
          campaign_id: "campaign-1",
          fleet_run_id: "fleet-1",
          execution_digest: "digest-1",
          expected_revision: 3,
          selected_step_ids: ["verify"],
          context: { phase: "repair", attempt: 2, repair_id: "repair-1", max_attempts: 3, limits: {} as never },
        },
      },
      {
        revision: 4,
        session_id: "session-1",
        fact: {
          kind: "decision",
          campaign_id: "campaign-1",
          decision_id: "decision-1",
          expected_revision: 4,
          phase_ordinal: 2,
          remaining_runs: 1,
          next_phase: "verification",
          stop_reason: null,
        },
      },
    ],
    runs: [{ fleet_run_id: "fleet-1" }],
    initial_candidate: "candidate-a",
    last_admitted_candidate: "candidate-b",
    final_candidate: null,
    operator: {
      state: "running",
      revision: 4,
      goal_summary: "Fix timeline timing",
      current_provider: "opencode",
      active_run_id: "fleet-2",
      remaining_runs: 1,
      remaining_seconds: 600,
      elapsed_seconds: 120,
      active_seconds: 90,
      waiting_seconds: 20,
      unknown_seconds: 10,
      last_gain_age_seconds: null,
      last_milestone: null,
      final_candidate: null,
      goal_sha256: null,
      allowed_actions: [],
      cleanup: "not_applicable",
      controls: [],
      authority_token: null,
      switch_reason: null,
      next_safe_action: "await_current_run",
    },
    intent: null,
    unstarted_selection: null,
    original_execution_digest: null,
    repositories: [],
    reviews: [],
    findings: [],
    adjudications: [],
    repair_attempts: [],
    verification: [],
    controller_result: {},
    claim_authority: "test",
    continuation_authority: "test",
    safe_next_action: "await_current_run",
    ...overrides,
  } as unknown as AgentCampaignResult;
}

describe("GameTapeCampaignOverview", () => {
  it("presents typed campaign facts and keeps Run success distinct from acceptance", () => {
    render(<GameTapeCampaignOverview result={result()} />);
    expect(screen.getByText("Execution overview")).toBeTruthy();
    expect(screen.getByText("Failed")).toBeTruthy();
    expect(screen.getByText("Fix timeline timing")).toBeTruthy();
    expect(screen.getByText("repair · attempt 2")).toBeTruthy();
    expect(screen.getByText("verification")).toBeTruthy();
    expect(screen.getByText("Verification failed in phase repair")).toBeTruthy();
    expect(screen.getByText("candidate-a")).toBeTruthy();
    expect(screen.getByText("candidate-b")).toBeTruthy();
    expect(screen.getByText(/Only committed campaign decisions/)).toBeTruthy();
  });

  it("filters facts by kind even when marker fields disagree with kind", () => {
    const disagreeingHistory = [
      {
        revision: 3,
        session_id: "session-1",
        fact: {
          kind: "phase",
          campaign_id: "campaign-1",
          fleet_run_id: "fleet-1",
          execution_digest: "digest-1",
          expected_revision: 3,
          selected_step_ids: ["verify"],
          context: { phase: "repair", attempt: 2, repair_id: "repair-1", max_attempts: 3, limits: {} as never },
          // Decision marker fields on a phase fact: must not make it a decision.
          decision_id: "bogus-decision",
          next_phase: "bogus-next",
          stop_reason: "bogus-stop",
        },
      },
      {
        revision: 4,
        session_id: "session-1",
        fact: {
          kind: "decision",
          campaign_id: "campaign-1",
          decision_id: "decision-1",
          expected_revision: 4,
          phase_ordinal: 2,
          remaining_runs: 1,
          next_phase: "verification",
          stop_reason: null,
          // Phase marker fields on a decision fact: must not make it a phase.
          context: { phase: "bogus-phase", attempt: 99, repair_id: "repair-1", max_attempts: 3, limits: {} as never },
          execution_digest: "bogus-digest",
        },
      },
    ] as unknown as AgentCampaignResult["decision_history"];
    render(<GameTapeCampaignOverview result={result({ decision_history: disagreeingHistory })} />);
    expect(screen.getByText("repair · attempt 2")).toBeTruthy();
    expect(screen.queryByText(/bogus-phase/)).toBeNull();
    expect(screen.getByText("verification")).toBeTruthy();
    expect(screen.queryByText("bogus-next")).toBeNull();
    expect(screen.queryByText("bogus-stop")).toBeNull();
  });

  it("shows unknown rather than inventing facts when the operator is absent", () => {
    render(<GameTapeCampaignOverview result={result({ operator: null, decision_history: [] })} />);
    expect(screen.getAllByText("Unknown").length).toBeGreaterThan(0);
    expect(screen.queryByText("candidate-a")).toBeTruthy();
  });
});
