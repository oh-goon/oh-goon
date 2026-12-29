import { PARALLEL_AGENT_WORK_SCENARIO } from "./parallelAgentWork";

export const APPLICATION_RUN_SCENARIO = "application-run";
export const SHARED_RUN_SUBMIT_RELEASE_EVENT = "oh-goon:e2e:release-shared-run-submit";
export const ARTIFACT_OBSERVATION_REQUEST_EVENT = "oh-goon:e2e:artifact-observation-request";
export const ARTIFACT_OBSERVATION_RELEASE_EVENT = "oh-goon:e2e:release-artifact-observation";
export const ARTIFACT_OBSERVATION_RESPONSE_EVENT = "oh-goon:e2e:artifact-observation-response";
export const CATALOG_REQUEST_EVENT = "oh-goon:e2e:catalog-request";
export const CATALOG_EXPLORE_RELEASE_EVENT = "oh-goon:e2e:release-catalog-exploration";

export interface BrowserFixtureScenarioDefinition {
  readonly blockedRepositoryRole?: "payments";
  readonly holdSubmit?: boolean;
  readonly submitFailureDiagnosticId?: string;
  readonly terminalOutcome?: "failed";
  readonly campaignDecision?: "converged" | "missing" | "not_admitted" | "supervised" | "disabled";
  readonly artifactObservation?: "immediate" | "held";
  readonly catalogExploration?: "held";
  readonly parallelAgentWork?: boolean;
}

export const BROWSER_FIXTURE_SCENARIOS = {
  default: {},
  [APPLICATION_RUN_SCENARIO]: {},
  empty: {},
  scale: {},
  blocked: { blockedRepositoryRole: "payments" },
  "slow-submit": { holdSubmit: true },
  "write-error-submit": { submitFailureDiagnosticId: "fixture-shared-run-rejected" },
  "failed-run": { terminalOutcome: "failed" },
  "agent-campaign": { campaignDecision: "converged" },
  "agent-supervision": { campaignDecision: "supervised" },
  "agent-supervision-disabled": { campaignDecision: "disabled" },
  "agent-campaign-missing": { campaignDecision: "missing" },
  "agent-campaign-not-admitted": { campaignDecision: "not_admitted" },
  "artifact-observation": { artifactObservation: "immediate" },
  "artifact-observation-held": { artifactObservation: "held" },
  "catalog-held": { catalogExploration: "held" },
  [PARALLEL_AGENT_WORK_SCENARIO]: { parallelAgentWork: true },
} satisfies Record<string, BrowserFixtureScenarioDefinition>;

export type BrowserFixtureScenario = keyof typeof BROWSER_FIXTURE_SCENARIOS;

export function browserFixtureScenario(value: string | null): BrowserFixtureScenario {
  return value !== null && Object.hasOwn(BROWSER_FIXTURE_SCENARIOS, value)
    ? value as BrowserFixtureScenario
    : "default";
}

export function scenarioDefinition(scenario: BrowserFixtureScenario): BrowserFixtureScenarioDefinition {
  return BROWSER_FIXTURE_SCENARIOS[scenario];
}

export function waitForFixtureEvent(eventName: string): Promise<void> {
  return new Promise((resolve) => {
    window.addEventListener(eventName, () => resolve(), { once: true });
  });
}
