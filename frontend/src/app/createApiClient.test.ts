import { beforeEach, describe, expect, it, vi } from "vitest";

import { createApiClient } from "@/app/createApiClient";
import { readDownload, readOperation } from "@/app/api/httpTransport";
import { writeOperation } from "@/app/api/mutationTransport";
import { MutationController } from "@/domain/concurrency/MutationController";
import { operations as op } from "@generated/operations";
import { catalogFixturePreview } from "../../e2e/fixtures/catalog";
import { FIXTURE_REPOSITORIES, fixtureRepositoryInstanceId } from "../../e2e/fixtures/identities";
import { CONTINUATION_CAMPAIGN_ID, fixtureAgentContinuation } from "../../e2e/fixtures/agentContinuation";

vi.mock("@/app/api/mutationTransport", () => ({ writeOperation: vi.fn() }));
vi.mock("@/app/api/httpTransport", () => ({ readDownload: vi.fn(), readOperation: vi.fn() }));

const write = vi.mocked(writeOperation);
const read = vi.mocked(readOperation);
const download = vi.mocked(readDownload);

describe("createApiClient write fence transport", () => {
  beforeEach(() => {
    write.mockReset();
    read.mockReset();
    download.mockReset();
    write.mockResolvedValue({ outcome: "saved", value: undefined, causalityRevision: 1 } as never);
  });

  it("downloads both protected artifacts through their generated operation bindings", () => {
    const client = createApiClient(new MutationController());
    void client.downloadEnforcerReceipt("receipt-run");
    void client.downloadSbom("sbom-run");
    expect(download).toHaveBeenNthCalledWith(1, op.get_fleet_run_enforcer_receipt.operationId, { path: { fleet_run_id: "receipt-run" } });
    expect(download).toHaveBeenNthCalledWith(2, op.fleet_sbom.operationId, { path: { fleet_run_id: "sbom-run" } });
  });

  it("transports exact catalog source, candidate and recorded-artifact selections through generated operations", () => {
    const mutations = new MutationController();
    const client = createApiClient(mutations);
    const repositoryId = FIXTURE_REPOSITORIES.catalog.repository_id;
    const observed = catalogFixturePreview(FIXTURE_REPOSITORIES.catalog);
    const options = { signal: new AbortController().signal };
    const exploration = { expected_repository_instance_id: fixtureRepositoryInstanceId(repositoryId), query: "submit_order", path: "src/service.py" };
    const candidate = { source_authority: observed.source_authority, candidate: observed.candidate };
    const submission = { ...candidate, expected_plan_id: observed.plan_id, expected_plan_sha256: observed.plan_sha256, expected_execution_digest: observed.execution_digest, fleet_run_id: "original-catalog-run" };
    const artifact = { repository_id: repositoryId, step_id: "catalog-generate.catalog", path: "catalog-info.yaml", destination: "/tmp/catalog-demo/catalog-info.yaml" };
    void client.catalogExplore(repositoryId, exploration, options);
    void client.catalogPreview(repositoryId, candidate, options);
    void client.startCatalogRun(repositoryId, submission);
    void client.exportRunArtifact("original-catalog-run", artifact);
    expect(read).toHaveBeenNthCalledWith(1, op.catalog_explore.operationId, { path: { repository_id: repositoryId }, body: exploration }, options);
    expect(read).toHaveBeenNthCalledWith(2, op.catalog_preview.operationId, { path: { repository_id: repositoryId }, body: candidate }, options);
    expect(write).toHaveBeenNthCalledWith(1, mutations, "fleet-run", op.catalog_run.operationId, { path: { repository_id: repositoryId }, body: submission });
    expect(write).toHaveBeenNthCalledWith(2, mutations, "fleet-run", op.export_run_artifact.operationId, { path: { fleet_run_id: "original-catalog-run" }, body: artifact });
  });

  it("observes a campaign passively and posts one reviewed control through fleet mutations", () => {
    const mutations = new MutationController();
    const client = createApiClient(mutations);
    const options = { signal: new AbortController().signal };
    const path = { campaign_id: "campaign-scope" };
    const body = { action: "pause" as const, expected_revision: 71, authority_token: "e".repeat(64), request_id: "request-1" };
    void client.agentCampaign(path.campaign_id, options);
    expect(read).toHaveBeenCalledWith(op.get_agent_campaign.operationId, { path }, options);
    expect(write).not.toHaveBeenCalled();
    void client.controlAgentCampaign(path.campaign_id, body);
    expect(write).toHaveBeenCalledWith(mutations, "fleet-run", op.control_agent_campaign.operationId, { path, body });
  });

  it("uses generated continuation operations for exact current inspection and a separate fresh Run request", () => {
    const mutations = new MutationController();
    const client = createApiClient(mutations);
    const options = { signal: new AbortController().signal };
    const request = { new_fleet_run_id: "fresh-continuation", review: fixtureAgentContinuation().review, feedback: "Clarify the regression.", authorize: true };
    void client.inspectAgentContinuation(CONTINUATION_CAMPAIGN_ID, "codex", "current-native", options);
    void client.continueAgentCampaign(CONTINUATION_CAMPAIGN_ID, request);
    expect(read).toHaveBeenCalledWith(op.inspect_agent_continuation.operationId, { path: { campaign_id: CONTINUATION_CAMPAIGN_ID }, query: { implementation: "codex", profile: "current-native" } }, options);
    expect(write).toHaveBeenCalledWith(mutations, "fleet-run", op.continue_agent_campaign.operationId, { path: { campaign_id: CONTINUATION_CAMPAIGN_ID }, body: request });
  });

  it("transports bounded area and exact captured-symbol profiles through the generated read operation", () => {
    const client = createApiClient(new MutationController());
    const repository = FIXTURE_REPOSITORIES.catalog;
    const source = catalogFixturePreview(repository).source_authority;
    const options = { signal: new AbortController().signal };
    const area = { expected_repository_instance_id: fixtureRepositoryInstanceId(repository.repository_id), path: "src", limit: 4 };
    const exact = { expected_repository_instance_id: area.expected_repository_instance_id, expected_source_authority_id: source.authority_id, targets: ["src/service.py::submit_order@L10"] };
    void client.catalogNavigationProfile(repository.repository_id, area, options);
    void client.catalogNavigationProfile(repository.repository_id, exact, options);
    expect(read).toHaveBeenNthCalledWith(1, op.catalog_navigation_profile.operationId, { path: { repository_id: repository.repository_id }, body: area }, options);
    expect(read).toHaveBeenNthCalledWith(2, op.catalog_navigation_profile.operationId, { path: { repository_id: repository.repository_id }, body: exact }, options);
    expect(write).not.toHaveBeenCalled();
  });

  it("keeps ecosystem and scoped package spelling in dependency reads", () => {
    const client = createApiClient(new MutationController());
    const options = { signal: new AbortController().signal };
    void client.dependencyOverview({ packageName: "shared", ecosystem: "pypi" }, options);
    void client.dependencyOverview({ packageName: "shared", ecosystem: "npm" }, options);
    void client.dependencyRepositories({ packageName: "@scope/shared", ecosystem: "npm" }, undefined, undefined, "current", 0, 25, "^1.0.0", "advisory", options);
    void client.dependencySearch("shared", 0, 30, "npm", options);
    expect(read).toHaveBeenNthCalledWith(1, op.dependency_overview.operationId, { path: { package_name: "shared" }, query: { ecosystem: "pypi" } }, options);
    expect(read).toHaveBeenNthCalledWith(2, op.dependency_overview.operationId, { path: { package_name: "shared" }, query: { ecosystem: "npm" } }, options);
    expect(read).toHaveBeenNthCalledWith(3, op.dependency_repositories.operationId, { path: { package_name: "@scope/shared" }, query: { ecosystem: "npm", evidence: "current", offset: 0, limit: 25, version_specifier: "^1.0.0", advisory_id: "advisory" } }, options);
    expect(read).toHaveBeenNthCalledWith(4, op.dependency_search.operationId, { query: { q: "shared", ecosystem: "npm", offset: 0, limit: 30 } }, options);
  });

  it("leaves an unspecified legacy dependency namespace to the backend", () => {
    const client = createApiClient(new MutationController());
    void client.dependencyOverview({ packageName: "shared" });
    expect(read).toHaveBeenCalledWith(op.dependency_overview.operationId, { path: { package_name: "shared" } }, undefined);
  });

  it("requests artifact byte observation only through an explicit read selection", () => {
    const client = createApiClient(new MutationController());
    const options = { signal: new AbortController().signal };
    void client.fleetRunDetail("recorded-run", options);
    void client.fleetRunDetail("recorded-run", options, false);
    void client.fleetRunDetail("recorded-run", options, true);
    expect(read).toHaveBeenNthCalledWith(1, op.get_fleet_run.operationId, { path: { fleet_run_id: "recorded-run" } }, options);
    expect(read).toHaveBeenNthCalledWith(2, op.get_fleet_run.operationId, { path: { fleet_run_id: "recorded-run" } }, options);
    expect(read).toHaveBeenNthCalledWith(3, op.get_fleet_run.operationId, { path: { fleet_run_id: "recorded-run" }, query: { observe_artifacts: true } }, options);
    expect(write).not.toHaveBeenCalled();
  });

  it("transports reviewed Agent selection and nullable caller inputs unchanged", () => {
    const mutations = new MutationController();
    const client = createApiClient(mutations);
    const agent = { implementation: "codex" as const, profile: "native-review", model_profile: null, acceptance: "agentic-review", repository_root: "/work/repos", skill_root: "/work/workflow" };
    void client.startSharedPlanRun("agent-run", "selected", ["repo-a"], "reviewed-plan", "a".repeat(64), `sha256:${"b".repeat(64)}`, { "repo-a": "instance-a" }, { optional: null, explicit: "" }, agent);
    expect(write).toHaveBeenCalledWith(mutations, "fleet-run", op.run_shared_plan.operationId, { body: {
      fleet_run_id: "agent-run", plan_key: "selected", expected_plan_id: "reviewed-plan",
      expected_plan_revision: "a".repeat(64), expected_execution_digest: `sha256:${"b".repeat(64)}`,
      repository_ids: ["repo-a"], repository_instance_ids: { "repo-a": "instance-a" }, inputs: { optional: null, explicit: "" }, agent,
    } });
  });

  it("transports reviewed mutation fences without renaming or dropping them", () => {
    const mutations = new MutationController();
    const client = createApiClient(mutations);

    void client.excludeRepository("repo-a", "instance-a", "maintenance");
    void client.includeRepository("repo-a", "instance-a");
    void client.cancelQueuedAdmission("run-a", 17);
    void client.revokeExecutorTrust("executor-a", 4, 9);
    void client.removeLocation("/work", "a".repeat(64));
    void client.acknowledgeEffect("effect-a", "reviewed", 21);
    void client.cancelFleetRun("run-b");

    expect(write).toHaveBeenNthCalledWith(1, mutations, "repositories", op.exclude_repository.operationId, {
      body: { repository: "repo-a", expected_repository_instance_id: "instance-a", reason: "maintenance" },
    });
    expect(write).toHaveBeenNthCalledWith(2, mutations, "repositories", op.include_repository.operationId, {
      body: { repository: "repo-a", expected_repository_instance_id: "instance-a" },
    });
    expect(write).toHaveBeenNthCalledWith(3, mutations, "fleet-run", op.cancel_queued_admission.operationId, {
      path: { fleet_run_id: "run-a" }, body: { expected_sequence: 17 },
    });
    expect(write).toHaveBeenNthCalledWith(4, mutations, "fleet-run", op.revoke_executor_trust.operationId, {
      path: { executor_id: "executor-a" },
      body: { expected_generation: 4, expected_operational_revision: 9 },
    });
    expect(write).toHaveBeenNthCalledWith(5, mutations, "locations", op.remove_location.operationId, {
      body: { path: "/work", expected_revision: "a".repeat(64) },
    });
    expect(write).toHaveBeenNthCalledWith(6, mutations, "recovery", op.acknowledge_effect.operationId, {
      path: { operation_id: "effect-a" }, body: { note: "reviewed", expected_record_version: 21 },
    });
    expect(write).toHaveBeenNthCalledWith(7, mutations, "fleet-run", op.cancel_fleet_run.operationId, {
      path: { fleet_run_id: "run-b" },
    }, { dispatch: "fleet-run-cancel" });
  });
});
