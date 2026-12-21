import type { AgentCampaignControlReceipt, AgentCampaignControlRequest, AgentCampaignOperator, AgentCampaignReadback, AgentCampaignResult, FleetRunDetail } from "@generated/models";

import { CONTINUATION_CAMPAIGN_ID, fixtureStoppedCampaign } from "./agentContinuation";
import type { FixtureRunRegistry } from "./FixtureRunRegistry";
import { fixtureCampaignReadback, fixtureCampaignResultForId, fixtureUnadmittedCampaignResult } from "./gameTape";
import { PRIMARY_REPOSITORY } from "./identities";
import { FIXTURE_FLEET_PLAN_TARGET } from "./plans";
import { DEFAULT_RUN_ID } from "./runIds";
import type { BrowserFixtureScenarioDefinition } from "./scenarios";
import { FIXTURE_NOW } from "./time";

export const SUPERVISED_RUN_ID = "fleet-run-browser-fixture-active";
type Scenario = NonNullable<BrowserFixtureScenarioDefinition["campaignDecision"]>;

function hasActiveRun(scenario: Scenario | undefined) {
  return scenario === "supervised" || scenario === "disabled";
}

function fixtureCampaignJournal(scenario: Scenario, runId = DEFAULT_RUN_ID): AgentCampaignReadback {
  const journal = fixtureCampaignReadback(runId, scenario === "converged", scenario === "not_admitted");
  if (!hasActiveRun(scenario)) return journal;
  const [intent, phase] = journal.records;
  if (intent?.fact.kind !== "intent" || phase?.fact.kind !== "phase") throw new Error("Missing campaign fixture");
  const regression = [{ step_id: "check-cart", digest: "b".repeat(64) }, { step_id: "check-tax", digest: "c".repeat(64) }];
  const verification = [{ step_id: "verify-orders", digest: "d".repeat(64) }];
  intent.fact.initial_phase = "regression";
  intent.fact.maximum_runs = 7;
  intent.fact.initial_step_ids = regression.map((check) => check.step_id);
  intent.fact.goal = {
    policy: { max_stalled_attempts: 2, max_seconds_without_progress: 90 }, objective_sha256: "a".repeat(64),
    files: [...regression, ...verification].map(({ step_id, digest }) => ({ path: step_id, sha256: digest, identity_digest: digest, mode: 493 })),
    regression, verification, review_step_ids: ["review"], adjudicate_step_ids: ["adjudicate"], repair_step_ids: ["repair", "apply"],
  };
  phase.fact.fleet_run_id = DEFAULT_RUN_ID;
  phase.fact.context.phase = "regression";
  phase.fact.selected_step_ids = intent.fact.initial_step_ids;
  journal.records.push({
    session_id: "measured-checks", revision: 3, fact: {
      kind: "decision", decision_id: "observed-gain", campaign_id: journal.campaign_id, expected_revision: 2,
      phase_ordinal: 1, remaining_runs: 6, next_phase: "verification", next_step_ids: ["verify-orders"],
      consumed_runs: [{ fleet_run_id: DEFAULT_RUN_ID, terminal_sequence: 202 }],
      goal_progress: {
        fleet_run_id: DEFAULT_RUN_ID, candidate_identity: "measured-candidate", scope_identity: "complete-review-scope",
        baseline_passed: ["check-cart"], passed: ["check-cart", "check-tax"], best_passed: ["check-cart", "check-tax"],
        gained: ["check-tax"], unmet: [], regressed: [], last_gain_at: FIXTURE_NOW, stalled_attempts: 0,
      },
      goal_proposal: { action: "verify", check_ids: [], milestone: "Agent claims completion" },
    },
  }, {
    session_id: "verification", revision: 4, fact: {
      ...phase.fact, expected_revision: 3, fleet_run_id: SUPERVISED_RUN_ID, selected_step_ids: ["verify-orders"],
      context: { ...phase.fact.context, phase: "verification" },
    },
  });
  return journal;
}

export function fixtureCampaignResult(scenario: Scenario, receipt?: AgentCampaignControlReceipt): AgentCampaignResult {
  const journal = fixtureCampaignJournal(scenario);
  const intent = journal.records[0]?.fact;
  if (intent?.kind !== "intent") throw new Error("Missing campaign intent");
  const result = fixtureUnadmittedCampaignResult(journal.campaign_id);
  const operator: AgentCampaignOperator | null = hasActiveRun(scenario) ? {
    revision: receipt?.revision ?? 4, authority_token: receipt ? null : "e".repeat(64),
    state: receipt ? "cancel_requested" : scenario === "disabled" ? "disabled" : "running",
    allowed_actions: receipt ? [] : scenario === "disabled" ? ["cancel"] : ["pause", "cancel"],
    next_safe_action: receipt ? "await_cleanup" : "await_current_run", cleanup: "pending", controls: receipt ? [receipt] : [],
    active_run_id: SUPERVISED_RUN_ID, current_provider: "orders-backup", switch_reason: "transient_refusal",
    goal_summary: "Reconcile order totals", goal_sha256: "a".repeat(64), last_milestone: "check-tax", last_gain_age_seconds: 12,
    remaining_runs: 5, remaining_seconds: 78, final_candidate: null,
    elapsed_seconds: 42, active_seconds: 24, waiting_seconds: 13, unknown_seconds: 5,
  } : null;
  return {
    ...result, intent, operator, journal_revision: receipt?.revision ?? journal.journal_revision,
    decision_history: journal.records, controller_result: {}, incomplete_reasons: [], unstarted_selection: null,
    result: scenario === "converged" ? "converged" : "incomplete",
    runs: [{ fleet_run_id: DEFAULT_RUN_ID }, ...(operator ? [{ fleet_run_id: SUPERVISED_RUN_ID }] : [])],
  };
}

export class CampaignFixtureApi {
  private cancellation?: AgentCampaignControlReceipt;

  constructor(private readonly scenario: Scenario | undefined, runs: FixtureRunRegistry) {
    if (hasActiveRun(scenario)) {
      runs.register({ runId: SUPERVISED_RUN_ID, targets: [PRIMARY_REPOSITORY], planTarget: FIXTURE_FLEET_PLAN_TARGET, terminalAfterEventReads: 1000 });
    }
  }

  attach(detail: FleetRunDetail) {
    if (!this.scenario) return;
    const campaign = fixtureCampaignJournal(this.scenario, detail.run.fleet_run_id);
    detail.campaign_journal = campaign;
    detail.game_tape.campaign_journal = campaign;
    if (detail.run.fleet_run_id === SUPERVISED_RUN_ID) return;
    for (const repository of detail.game_tape.repositories) {
      for (const step of repository.steps ?? []) {
        step.settlement = { owner: "fleet_step_settlement", outcome: "SUCCESS", cleanup: "VERIFIED", reason: "ACCEPTED_EXIT", observed_returncode: 0 };
      }
    }
  }

  read(campaignId: string) {
    if (this.scenario) {
      const campaign = fixtureCampaignResult(this.scenario, this.cancellation);
      if (campaign.campaign_id === campaignId) return campaign;
    }
    return campaignId === CONTINUATION_CAMPAIGN_ID ? fixtureStoppedCampaign() : fixtureCampaignResultForId(campaignId);
  }

  control(campaignId: string, request: AgentCampaignControlRequest) {
    const campaign = this.read(campaignId);
    if (request.action !== "cancel" || !campaign.operator || request.authority_token !== campaign.operator.authority_token
      || request.expected_revision !== campaign.operator.revision) throw new Error("Unexpected campaign fixture request");
    this.cancellation = { ...request, campaign_id: campaignId, active_run_id: SUPERVISED_RUN_ID, revision: 204, recorded_at: FIXTURE_NOW };
    return this.cancellation;
  }
}
