import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClientProvider } from "@/app/ApiClientProvider";
import { AppBootstrapProvider } from "@/app/bootstrap/AppBootstrapProvider";
import { FleetRunProvider } from "@/app/FleetRunProvider";
import { CatalogPage } from "@/app/pages/CatalogPage";
import { ReadController } from "@/domain/concurrency/ReadController";
import { CatalogFeature } from "@/features/catalog/CatalogFeature";
import { i18n } from "@/i18n/setup";
import { InMemoryApiClient } from "@test/InMemoryApiClient";
import { FleetRunStatus, GameTapeStatus } from "@generated/enums";
import type { CatalogExploration, CatalogNavigationProfile, FleetRunState, RepositoryIdentity } from "@generated/models";
import { createIncludedFleet } from "../../../e2e/BrowserScaleFixture";
import { CATALOG_FIXTURE_ARTIFACT_SHA, CATALOG_FIXTURE_CANDIDATE, CATALOG_FIXTURE_REFERENCE, CATALOG_FIXTURE_TARGET, catalogFixtureExploration, catalogFixtureNavigationProfile, catalogFixturePreview, catalogFixtureRunDetail } from "../../../e2e/fixtures/catalog";
import { FIXTURE_REPOSITORIES } from "../../../e2e/fixtures/identities";
import { runDetail, runState } from "../../../e2e/fixtures/runProjection";

const primary = FIXTURE_REPOSITORIES.catalog;
const secondary = FIXTURE_REPOSITORIES.web;

async function fixture() {
  const fleet = createIncludedFleet([primary, secondary], "2026-11-06T12:00:00Z");
  const client = new InMemoryApiClient({ fleet });
  const reads = new ReadController();
  const explore = vi.spyOn(client, "catalogExplore").mockImplementation(async (repositoryId) => catalogFixtureExploration(repositoryId === primary.repository_id ? primary : secondary));
  const navigation = vi.spyOn(client, "catalogNavigationProfile").mockImplementation(async (repositoryId, request) => catalogFixtureNavigationProfile(repositoryId === primary.repository_id ? primary : secondary, request));
  const preview = vi.spyOn(client, "catalogPreview").mockImplementation(async (repositoryId) => catalogFixturePreview(repositoryId === primary.repository_id ? primary : secondary));
  const start = vi.spyOn(client, "startCatalogRun");
  const exportArtifact = vi.spyOn(client, "exportRunArtifact");
  const openRun = vi.fn();
  render(<ApiClientProvider client={client} readController={reads}><AppBootstrapProvider><FleetRunProvider>
    <CatalogPage onOpenRun={openRun} onOpenRepositories={vi.fn()} />
  </FleetRunProvider></AppBootstrapProvider></ApiClientProvider>);
  await screen.findByRole("combobox", { name: "Repository" });
  await waitFor(() => expect(screen.getByRole("combobox", { name: "Repository" })).toBeEnabled());
  return { client, reads, explore, navigation, preview, start, exportArtifact, openRun };
}

async function exploreRepository(repository: RepositoryIdentity = primary) {
  fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: repository.repository_id } });
  fireEvent.change(screen.getByRole("textbox", { name: "Search code" }), { target: { value: "submit_order" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Explore repository" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Explore repository" }));
  await screen.findByRole("heading", { name: "Hashmarks evidence" });
}

function fillCandidate() {
  for (const [label, value] of [
    ["Component name", CATALOG_FIXTURE_CANDIDATE.name],
    ["Description", CATALOG_FIXTURE_CANDIDATE.description],
    ["Owner reference", CATALOG_FIXTURE_CANDIDATE.owner],
    ["Languages (comma separated)", CATALOG_FIXTURE_CANDIDATE.languages.join(", ")],
  ]) fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value } });
  fireEvent.change(screen.getByRole("combobox", { name: "Component type" }), { target: { value: CATALOG_FIXTURE_CANDIDATE.type } });
  fireEvent.change(screen.getByRole("combobox", { name: "Lifecycle" }), { target: { value: CATALOG_FIXTURE_CANDIDATE.lifecycle } });
}

async function approveCandidate() {
  await exploreRepository();
  fillCandidate();
  fireEvent.click(screen.getByRole("button", { name: "Preview catalog" }));
  const approval = await screen.findByRole("checkbox", { name: "I approve every displayed value for this observed source." });
  fireEvent.click(approval);
}

function completeRun(client: InMemoryApiClient, status: FleetRunState["status"] = FleetRunStatus.COMPLETED, commandFailed = false) {
  let recorded: ReturnType<typeof runDetail> | undefined;
  vi.spyOn(client, "fleetRunDetail").mockImplementation(async (runId) => {
    if (!recorded || recorded.run.fleet_run_id !== runId) throw new Error("Unrecorded Run selected");
    return recorded;
  });
  return vi.spyOn(client, "startCatalogRun").mockImplementation(async (repositoryId, request) => {
    const repository = repositoryId === primary.repository_id ? primary : secondary;
    const run = runState(request.fleet_run_id, status, [repository], 1, 1, CATALOG_FIXTURE_TARGET);
    recorded = catalogFixtureRunDetail(runDetail(run, commandFailed ? GameTapeStatus.ATTENTION_REQUIRED : status === FleetRunStatus.COMPLETED ? GameTapeStatus.PASSED : status === FleetRunStatus.CANCELLED ? GameTapeStatus.CANCELLED : GameTapeStatus.FAILED, status === FleetRunStatus.FAILED || commandFailed));
    if (commandFailed) {
      run.progress = { total: 1, completed: 1, succeeded: 0, failed: 1, needs_attention: 1 };
      recorded.game_tape.status = GameTapeStatus.ATTENTION_REQUIRED;
      recorded.game_tape.summary = { ...recorded.game_tape.summary, passed: 0, failed: 1, attention_required: 1, passed_steps: 0, failed_steps: 1 };
      const lane = recorded.game_tape.repositories[0];
      const step = lane?.steps?.[0];
      if (!lane || !step) throw new Error("Missing recorded failed command");
      lane.status = GameTapeStatus.FAILED;
      step.status = GameTapeStatus.FAILED;
      step.exit_code = 1;
      step.settlement = { owner: "fleet_step_settlement", outcome: "FAILED", cleanup: "VERIFIED", reason: "FAILED_EXIT", observed_returncode: 1 };
    }
    return { outcome: "saved", causalityRevision: 1, value: run };
  });
}

describe("guided catalog review", () => {
  beforeEach(async () => { window.history.replaceState({}, "", "#catalog"); await i18n.changeLanguage("en"); });

  it("requires explicit discovery and revokes approval whenever candidate values change", async () => {
    const { explore, preview, start } = await fixture();
    expect(explore).not.toHaveBeenCalled();
    await approveCandidate();
    expect(preview).toHaveBeenCalledWith(primary.repository_id, { source_authority: catalogFixtureExploration(primary).source_authority, candidate: CATALOG_FIXTURE_CANDIDATE }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByRole("button", { name: "Generate catalog" })).toBeEnabled();
    fireEvent.change(screen.getByRole("textbox", { name: "Description" }), { target: { value: "Changed after approval" } });
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Generate catalog" })).toBeNull();
    expect(start).not.toHaveBeenCalled();
    expect(screen.getByText("unknown", { exact: true })).toBeTruthy();
    expect(screen.getByText("Observation completeness").nextElementSibling).toHaveTextContent(/^complete$/);
    expect(screen.getByText("Repository-wide coverage").nextElementSibling).toHaveTextContent(/^not-claimed$/);
    expect(screen.getByText(/A commit author is not the catalog owner/)).toBeTruthy();
  });

  it("cannot deliver an old repository response into a new selection", async () => {
    const { explore } = await fixture();
    let release: ((value: CatalogExploration) => void) | undefined;
    explore.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    fireEvent.change(screen.getByRole("textbox", { name: "Search code" }), { target: { value: "submit_order" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Explore repository" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Explore repository" }));
    await waitFor(() => expect(explore).toHaveBeenCalledOnce());
    await exploreRepository(secondary);
    await act(async () => { release?.(catalogFixtureExploration(primary)); });
    expect(screen.getByText("Demo Web Contributor")).toBeTruthy();
    expect(screen.queryByText("Demo Catalog Contributor")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("refuses structurally valid evidence for the wrong repository", async () => {
    const { explore } = await fixture();
    explore.mockResolvedValue(catalogFixtureExploration(secondary));
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    fireEvent.change(screen.getByRole("textbox", { name: "Search code" }), { target: { value: "submit_order" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Explore repository" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Explore repository" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("heading", { name: "Review every exported value" })).toBeNull();
  });

  it("keeps empty, incomplete and unsupported observations visible without inventing an owner", async () => {
    const { explore } = await fixture();
    const observation = catalogFixtureExploration(primary);
    explore.mockResolvedValue({ ...observation, hits: [], relations: [], relationship_status: "unsupported", relationship_message: "No supported relationships were returned.", languages: [], qualification: { ...observation.qualification, completeness: "incomplete", truncated: true, negative_evidence: "not-admissible" }, git_author: { status: "unavailable", message: "Native Git history unavailable" } });
    await exploreRepository();
    expect(screen.getByText(/No matching source was returned/)).toBeTruthy();
    expect(screen.getByText(/No supported relationships were returned/)).toBeTruthy();
    expect(screen.getByText("Native Git history unavailable")).toBeTruthy();
    expect(screen.getByText("Truncated", { exact: true })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Owner reference" })).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Generate catalog" })).toBeNull();
  });

  it("shows file-level evidence without fabricating a symbol or source line", async () => {
    const { explore } = await fixture();
    const observation = catalogFixtureExploration(primary);
    explore.mockResolvedValue({ ...observation, hits: [{ path: "README.md", kind: "file", name: null, qualname: null, signature: null, first_line: null, last_line: null }] });
    await exploreRepository();
    expect(screen.getByText("README.md · File-level evidence; line unavailable")).toBeTruthy();
    expect(screen.queryByText(/README.md:0/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Show calls/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Inspect profile for/ })).toBeNull();
  });

  it("inspects a bounded area without a query and preserves native counts, omissions and unavailable capabilities", async () => {
    const { navigation, explore, start } = await fixture();
    const profile = catalogFixtureNavigationProfile(primary, { path: "src", limit: 1 });
    navigation.mockResolvedValueOnce({ ...profile, selection: { ...profile.selection, eligible_count: 21, omitted_count: 20 }, summary: { ...profile.summary, context_lines: 99 } });
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    fireEvent.change(screen.getByRole("textbox", { name: "Profile area" }), { target: { value: "src" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Target limit" }), { target: { value: "1" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(navigation).toHaveBeenCalledWith(primary.repository_id, { expected_repository_instance_id: profile.repository_instance_id, path: "src", limit: 1 }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByText("Showing 1 of 21 eligible callables; 20 omitted.")).toBeTruthy();
    expect(screen.getAllByText("Context lines")[0]?.nextElementSibling).toHaveTextContent("99");
    for (const label of ["Target language", "Call analysis capability", "Verifier reasons", "Profile coverage"]) expect(screen.getByText(label).nextElementSibling).toHaveTextContent("Not reported");
    expect(screen.getByText("Verification paths omitted: 1.")).toBeTruthy();
    expect(screen.getByText(/Zero observed calls or verification files does not establish their absence/)).toBeTruthy();
    fireEvent.click(screen.getByText("Source, bounds and native evidence"));
    expect(screen.getByText(profile.source_authority.authority_id)).toBeVisible();
    expect(screen.getByText(/compact-native-presentation/)).toBeVisible();
    expect(explore).not.toHaveBeenCalled();
    expect(start).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "Review every exported value" })).toBeNull();
  });

  it.each([
    { label: "a trailing space", path: "area " },
    { label: "a nested trailing nonbreaking space", path: "nested/area\u00a0" },
  ])("preserves a literal profile area with $label", async ({ path }) => {
    const { navigation } = await fixture();
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    fireEvent.change(screen.getByRole("textbox", { name: "Profile area" }), { target: { value: path } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(navigation).toHaveBeenCalledWith(primary.repository_id, { expected_repository_instance_id: catalogFixtureExploration(primary).repository_instance_id, path, limit: 8 }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByText("Selected area").nextElementSibling?.textContent).toBe(path);
  });

  it("submits a blank-only profile path for rejection without inspecting the root", async () => {
    const { navigation } = await fixture();
    const path = " \t\u00a0";
    navigation.mockImplementation(async (_repositoryId, request) => {
      if (request.path === path) throw new Error("Native navigation rejected a blank-only path");
      return catalogFixtureNavigationProfile(primary, request);
    });
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    fireEvent.change(screen.getByRole("textbox", { name: "Profile area" }), { target: { value: path } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("alert");
    expect(navigation).toHaveBeenCalledWith(primary.repository_id, { expected_repository_instance_id: catalogFixtureExploration(primary).repository_instance_id, path, limit: 8 }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
  });

  it("binds a chosen repeated symbol profile to its displayed capture and span and revokes approval", async () => {
    const { navigation, explore, start } = await fixture();
    const observation = catalogFixtureExploration(primary);
    const first = observation.hits[0];
    if (!first) throw new Error("Missing fixture symbol");
    const repeated = { ...first, qualname: "submit_order@L10", first_line: 10, last_line: 12 };
    explore.mockResolvedValueOnce({ ...observation, hits: [first, repeated] });
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order@L10 in src/service.py" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(navigation).toHaveBeenCalledWith(primary.repository_id, {
      expected_repository_instance_id: observation.repository_instance_id,
      expected_source_authority_id: observation.source_authority.authority_id,
      targets: ["src/service.py::submit_order@L10"],
    }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    const panel = within(screen.getByRole("region", { name: "Inspect a navigation profile" }));
    expect(panel.getByText("src/service.py::submit_order@L10", { exact: true })).toBeTruthy();
    expect(panel.getByText("Lines 10–12 · 3 source lines")).toBeTruthy();
    expect(panel.queryByText("src/service.py::submit_order", { exact: true })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(start).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox", { name: "Search code" }), { target: { value: "changed" } });
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
  });

  it.each(["source", "span", "target", "area", "limit", "repository"] as const)("refuses a symbol profile with a mismatched %s", async (mismatch) => {
    const { navigation } = await fixture();
    const profile = catalogFixtureNavigationProfile(primary, { targets: ["src/service.py::submit_order"] });
    const target = profile.targets[0];
    if (!target) throw new Error("Missing fixture profile");
    navigation.mockResolvedValueOnce({
      source: { ...profile, source_authority: catalogFixtureExploration(secondary).source_authority },
      span: { ...profile, targets: [{ ...target, first_line: 10, last_line: 12 }] },
      target: { ...profile, targets: [{ ...target, target: "src/service.py::submit_order@L10" }] },
      area: catalogFixtureNavigationProfile(primary, { path: "src", limit: 1 }),
      limit: { ...profile, selection: { ...profile.selection, limit: 8 } },
      repository: { ...profile, repository: secondary },
    }[mismatch]);
    await exploreRepository();
    fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it.each(["area", "repository"] as const)("cancels a pending profile when the %s changes and discards late delivery", async (change) => {
    const { navigation } = await fixture();
    let release: ((value: CatalogNavigationProfile) => void) | undefined;
    navigation.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    expect(screen.getByRole("button", { name: "Inspecting navigation profile…" })).toBeDisabled();
    const signal = navigation.mock.calls[0]?.[2]?.signal;
    if (change === "area") fireEvent.change(screen.getByRole("textbox", { name: "Profile area" }), { target: { value: "tests" } });
    else fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: secondary.repository_id } });
    expect(signal?.aborted).toBe(true);
    await act(async () => { release?.(catalogFixtureNavigationProfile(primary)); });
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    if (change === "area") expect(screen.getByText(/No targets were returned within this selection/)).toBeTruthy();
    else expect(navigation).toHaveBeenLastCalledWith(secondary.repository_id, { expected_repository_instance_id: catalogFixtureExploration(secondary).repository_instance_id, limit: 8 }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it("repeats the same area inspection and retries a failed read without duplicate requests", async () => {
    const { navigation } = await fixture();
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(navigation).toHaveBeenCalledOnce();

    navigation.mockRejectedValueOnce(new Error("Profile read temporarily unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    expect(navigation).toHaveBeenCalledTimes(2);

    const next = catalogFixtureNavigationProfile(primary);
    navigation.mockResolvedValueOnce({ ...next, summary: { ...next.summary, context_lines: 99 } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getAllByText("Context lines")[0]?.nextElementSibling).toHaveTextContent("99");
    expect(navigation).toHaveBeenCalledTimes(3);
    expect(navigation.mock.calls.map((call) => call[1])).toEqual(Array(3).fill({ expected_repository_instance_id: next.repository_instance_id, limit: 8 }));
  });

  it("supersedes a repeated identical symbol read and rejects its late response", async () => {
    const { reads, explore, navigation } = await fixture();
    let release: ((value: CatalogNavigationProfile) => void) | undefined;
    navigation.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    await exploreRepository();
    const inspect = screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" });
    fireEvent.click(inspect);
    await waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    const firstSignal = navigation.mock.calls[0]?.[2]?.signal;

    const next = catalogFixtureNavigationProfile(primary, { targets: ["src/service.py::submit_order"] });
    navigation.mockResolvedValueOnce({ ...next, summary: { ...next.summary, context_lines: 99 } });
    fireEvent.click(inspect);
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(navigation).toHaveBeenCalledTimes(2);
    expect(firstSignal?.aborted).toBe(true);
    await act(async () => { release?.(next); });
    expect(screen.getAllByText("Context lines")[0]?.nextElementSibling).toHaveTextContent("99");
    expect(screen.queryByRole("alert")).toBeNull();

    let refresh: ((value: CatalogExploration) => void) | undefined;
    explore.mockImplementationOnce(() => new Promise((resolve) => { refresh = resolve; }));
    act(() => reads.invalidate("catalog-exploration"));
    await waitFor(() => expect(explore).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("heading", { name: "Navigation profile evidence" })).toBeTruthy();
    await act(async () => { refresh?.(catalogFixtureExploration(primary)); });
    await screen.findByRole("heading", { name: "Hashmarks evidence" });
    expect(navigation).toHaveBeenCalledTimes(2);
    expect(screen.getAllByText("Context lines")[0]?.nextElementSibling).toHaveTextContent("99");
  });

  it.each(["settled", "pending"] as const)("discards a %s symbol profile when refreshed search evidence has a new capture", async (state) => {
    const { reads, explore, navigation } = await fixture();
    let release: ((value: CatalogNavigationProfile) => void) | undefined;
    if (state === "pending") navigation.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    await exploreRepository();
    fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" }));
    await waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    if (state === "settled") await screen.findByRole("heading", { name: "Navigation profile evidence" });
    const signal = navigation.mock.calls[0]?.[2]?.signal;
    const observation = catalogFixtureExploration(primary);
    const source = { ...observation.source_authority, authority_id: `repository-source-authority-${"a".repeat(64)}`, source_snapshot: { ...observation.source_authority.source_snapshot, sha256: "a".repeat(64) } };
    const hits = observation.hits.map((hit) => ({ ...hit, first_line: 20, last_line: 22 }));
    explore.mockResolvedValueOnce({ ...observation, source_authority: source, hits });
    act(() => reads.invalidate("catalog-exploration"));
    await screen.findByText("src/service.py:20–22");
    if (state === "pending") {
      await waitFor(() => expect(signal?.aborted).toBe(true));
      await act(async () => { release?.(catalogFixtureNavigationProfile(primary, { targets: ["src/service.py::submit_order"] })); });
    }
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();

    const profile = catalogFixtureNavigationProfile(primary, { targets: ["src/service.py::submit_order"] });
    navigation.mockResolvedValueOnce({ ...profile, source_authority: source, targets: profile.targets.map((target) => ({ ...target, first_line: 20, last_line: 22 })) });
    fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(screen.getByText("Lines 20–22 · 3 source lines")).toBeTruthy();
    expect(navigation).toHaveBeenLastCalledWith(primary.repository_id, { expected_repository_instance_id: observation.repository_instance_id, expected_source_authority_id: source.authority_id, targets: ["src/service.py::submit_order"] }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it("discards a symbol profile and approval after failed discovery refresh without reviving them on recovery", async () => {
    const { reads, explore, navigation } = await fixture();
    await exploreRepository();
    fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    fillCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Preview catalog" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "I approve every displayed value for this observed source." }));
    expect(screen.getByRole("button", { name: "Generate catalog" })).toBeEnabled();

    explore.mockRejectedValueOnce(new Error("Discovery refresh failed"));
    act(() => reads.invalidate("catalog-exploration"));
    await screen.findByRole("alert");
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    act(() => { window.dispatchEvent(new Event("online")); });
    await screen.findByRole("heading", { name: "Hashmarks evidence" });
    expect(screen.queryByRole("heading", { name: "Navigation profile evidence" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(navigation).toHaveBeenCalledOnce();
  });

  it("keeps a standalone area profile readable while fleet freshness blocks further inspection", async () => {
    const { client, reads, navigation } = await fixture();
    fireEvent.change(screen.getByRole("combobox", { name: "Repository" }), { target: { value: primary.repository_id } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    client.queueFleetFailure("Fleet refresh unavailable");
    act(() => reads.invalidate("fleet"));
    await screen.findByText("Showing previously loaded data");
    expect(screen.getByRole("heading", { name: "Navigation profile evidence" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Inspect area" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Repository" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Inspect area" })).toBeEnabled());
    expect(screen.getByRole("heading", { name: "Navigation profile evidence" })).toBeTruthy();
    expect(navigation).toHaveBeenCalledOnce();
  });

  it("requests the chosen same-file occurrence, revokes approval and forgets the choice on edit", async () => {
    const { explore, start } = await fixture();
    const observation = catalogFixtureExploration(primary);
    const [first] = observation.hits;
    if (!first || !observation.relationship_qualification) throw new Error("Missing fixture symbol");
    const second = { ...first, qualname: "submit_order@L10", first_line: 10, last_line: 12 };
    const hits = [first, second];
    explore.mockResolvedValueOnce({ ...observation, hits });
    await approveCandidate();
    explore.mockResolvedValueOnce({
      ...observation, hits,
      relationship_qualification: { ...observation.relationship_qualification, target_qualname: second.qualname },
      relations: [{ source_path: second.path, target: "cancel_order", kind: "call", confidence: "static-name" }],
    });
    fireEvent.click(screen.getByRole("button", { name: "Show calls for submit_order@L10 in src/service.py" }));
    await screen.findByText("src/service.py::submit_order@L10");
    expect(explore).toHaveBeenLastCalledWith(primary.repository_id, {
      query: "submit_order", path: second.path, qualname: second.qualname,
      expected_repository_instance_id: observation.repository_instance_id,
      expected_source_authority_id: observation.source_authority.authority_id,
    }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByText("cancel_order")).toBeTruthy();
    expect(screen.queryByText("accepted_status")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(start).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox", { name: "Search code" }), { target: { value: "different" } });
    expect(screen.queryByText("cancel_order")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Explore repository" }));
    await screen.findByText("accepted_status");
    expect(explore).toHaveBeenCalledTimes(3);
    expect(explore.mock.calls[2]?.[1]).toEqual({
      query: "different", path: second.path, expected_repository_instance_id: observation.repository_instance_id,
    });
  });

  it.each(["source", "symbol"] as const)("rejects returned relationships for a different %s", async (mismatch) => {
    const { explore } = await fixture();
    const observation = catalogFixtureExploration(primary);
    if (!observation.relationship_qualification) throw new Error("Missing fixture symbol");
    await exploreRepository();
    explore.mockResolvedValueOnce(mismatch === "source"
      ? { ...observation, source_authority: catalogFixtureExploration(secondary).source_authority }
      : { ...observation, relationship_qualification: { ...observation.relationship_qualification, target_qualname: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Show calls for submit_order in src/service.py" }));
    await screen.findByRole("alert");
    expect(screen.queryByText("accepted_status")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Review every exported value" })).toBeNull();
  });

  it("keeps search limits distinct from native relationship and lifecycle cuts", async () => {
    const { explore } = await fixture();
    explore.mockResolvedValue({ ...catalogFixtureExploration(primary), relationship_qualification: { target_path: "src/service.py", target_qualname: "submit_order", max_depth: 1, call_limit_per_symbol: 8, ref_limit_per_symbol: 8, unresolved_reasons: ["call-limit-reached"], external_or_unindexed_reasons: ["external-target-unindexed"], lifecycle_completeness: "incomplete", lifecycle_truncated: true } });
    await exploreRepository();
    expect(screen.getByText("Search result limits").nextElementSibling).toHaveTextContent(/^Not truncated$/);
    expect(screen.getByText("Calls per symbol limit").nextElementSibling).toHaveTextContent(/^8$/);
    expect(screen.getByText("Lifecycle observation completeness").nextElementSibling).toHaveTextContent(/^incomplete$/);
    expect(screen.getByText("Lifecycle observation limits").nextElementSibling).toHaveTextContent(/^Truncated$/);
    expect(screen.getByText("call-limit-reached")).toBeTruthy();
    expect(screen.getByText("external-target-unindexed")).toBeTruthy();
  });

  it("refuses a preview returned for a different observed source", async () => {
    const { preview } = await fixture();
    preview.mockResolvedValue({ ...catalogFixturePreview(primary), source_authority: catalogFixtureExploration(secondary).source_authority });
    await exploreRepository();
    fillCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Preview catalog" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Generate catalog" })).toBeNull();
  });

  it("generates from exact approved authority and exports only the original recorded artifact", async () => {
    const setup = await fixture();
    const start = completeRun(setup.client);
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByRole("heading", { name: "Export the original retained artifact" });
    const submitted = start.mock.calls[0]?.[1];
    expect(submitted).toMatchObject({ source_authority: catalogFixtureExploration(primary).source_authority, candidate: CATALOG_FIXTURE_CANDIDATE, expected_plan_id: catalogFixturePreview(primary).plan_id, expected_plan_sha256: catalogFixturePreview(primary).plan_sha256, expected_execution_digest: catalogFixturePreview(primary).execution_digest });
    if (!submitted) throw new Error("Missing original submission");
    await waitFor(() => expect(screen.getByRole("button", { name: "Export retained artifact" })).toBeDisabled());
    fireEvent.change(screen.getByRole("textbox", { name: "Export destination" }), { target: { value: "/tmp/catalog-demo/catalog-info.yaml" } });
    setup.exportArtifact.mockResolvedValueOnce({ outcome: "write-error", recovery: "blocked", diagnosticId: "export-conflict" });
    fireEvent.click(screen.getByRole("button", { name: "Export retained artifact" }));
    await screen.findByText(/Export was refused or could not be verified/);
    expect(screen.queryByText("Retained artifact exported")).toBeNull();
    setup.exportArtifact.mockResolvedValueOnce({ outcome: "saved", causalityRevision: 2, value: { status: "exported", fleet_run_id: submitted.fleet_run_id, repository_id: primary.repository_id, step_id: "catalog-generate.catalog", artifact_path: "catalog-info.yaml", destination: "/tmp/catalog-demo/catalog-info.yaml", sha256: CATALOG_FIXTURE_ARTIFACT_SHA, byte_count: 296, reference_id: CATALOG_FIXTURE_REFERENCE, cleanup_status: "failed", cleanup_failure: "STAGING_CLEANUP_FAILED" } });
    fireEvent.click(screen.getByRole("button", { name: "Export retained artifact" }));
    await screen.findByText("Retained artifact exported");
    expect(screen.getByText(/staging cleanup failed/)).toBeTruthy();
    expect(setup.exportArtifact).toHaveBeenLastCalledWith(submitted.fleet_run_id, { repository_id: primary.repository_id, step_id: "catalog-generate.catalog", path: "catalog-info.yaml", destination: "/tmp/catalog-demo/catalog-info.yaml" });
    fireEvent.click(screen.getByRole("button", { name: "Open original Game Tape" }));
    expect(setup.openRun).toHaveBeenCalledWith(submitted.fleet_run_id, primary.repository_id);
  });

  it.each(["path", "limit", "symbol"] as const)("keeps the completed Run and its retained export through profile %s inspection", async (selection) => {
    const setup = await fixture();
    const start = completeRun(setup.client);
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByRole("heading", { name: "Export the original retained artifact" });
    const submitted = start.mock.calls[0]?.[1];
    if (!submitted) throw new Error("Missing original submission");
    const destination = "/tmp/catalog-demo/original-profile-inspection.yaml";
    fireEvent.change(screen.getByRole("textbox", { name: "Export destination" }), { target: { value: destination } });

    if (selection === "symbol") fireEvent.click(screen.getByRole("button", { name: "Inspect profile for submit_order in src/service.py" }));
    else {
      if (selection === "path") fireEvent.change(screen.getByRole("textbox", { name: "Profile area" }), { target: { value: "src" } });
      else fireEvent.change(screen.getByRole("combobox", { name: "Target limit" }), { target: { value: "1" } });
      expect(screen.getByRole("textbox", { name: "Export destination" })).toHaveValue(destination);
      fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
    }
    await screen.findByRole("heading", { name: "Navigation profile evidence" });
    expect(screen.getByRole("textbox", { name: "Export destination" })).toHaveValue(destination);
    expect(screen.queryByRole("checkbox")).toBeNull();
    setup.exportArtifact.mockResolvedValueOnce({ outcome: "saved", causalityRevision: 2, value: { status: "exported", fleet_run_id: submitted.fleet_run_id, repository_id: primary.repository_id, step_id: "catalog-generate.catalog", artifact_path: "catalog-info.yaml", destination, sha256: CATALOG_FIXTURE_ARTIFACT_SHA, byte_count: 296, reference_id: CATALOG_FIXTURE_REFERENCE, cleanup_status: "verified", cleanup_failure: null } });
    fireEvent.click(screen.getByRole("button", { name: "Export retained artifact" }));
    await screen.findByText("Retained artifact exported");
    expect(setup.exportArtifact).toHaveBeenCalledWith(submitted.fleet_run_id, { repository_id: primary.repository_id, step_id: "catalog-generate.catalog", path: "catalog-info.yaml", destination });
    fireEvent.click(screen.getByRole("button", { name: "Open original Game Tape" }));
    expect(setup.openRun).toHaveBeenCalledWith(submitted.fleet_run_id, primary.repository_id);
    expect(start).toHaveBeenCalledOnce();
  });

  it.each([
    { read: "progress", status: FleetRunStatus.RUNNING, detailReads: 1 },
    { read: "initial", status: FleetRunStatus.COMPLETED, detailReads: 2 },
    { read: "refresh", status: FleetRunStatus.COMPLETED, detailReads: 3 },
  ])("reports a failed $read read of original Run evidence and recovers the same artifact", async ({ read, status, detailReads }) => {
    const setup = await fixture();
    const start = completeRun(setup.client, status);
    const detail = vi.mocked(setup.client.fleetRunDetail);
    const events = vi.spyOn(setup.client, "fleetRunEvents");
    if (read === "progress") events.mockRejectedValue(new Error("Lost progress stream"));
    if (read === "initial") detail.mockRejectedValueOnce(new Error("Recorded evidence temporarily unavailable"));
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    const submitted = start.mock.calls[0]?.[1];
    if (!submitted) throw new Error("Missing original submission");
    const destination = "/tmp/catalog-demo/recovered-original.yaml";
    if (read === "refresh") {
      await screen.findByRole("heading", { name: "Export the original retained artifact" });
      fireEvent.click(screen.getByRole("button", { name: "Inspect area" }));
      await screen.findByRole("heading", { name: "Navigation profile evidence" });
      fireEvent.change(screen.getByRole("textbox", { name: "Export destination" }), { target: { value: destination } });
      detail.mockRejectedValueOnce(new Error("Recorded evidence refresh failed"));
      act(() => setup.reads.invalidate("fleet-run-detail"));
    }
    expect(await screen.findByRole("alert")).toHaveTextContent(read === "progress" ? /lost the local progress stream/ : /could not load the selected run details/);
    expect(screen.getByText("Run lifecycle").nextElementSibling).toHaveTextContent(status);
    expect(screen.getByText("Recorded result").nextElementSibling).toHaveTextContent(read === "refresh" ? /^PASSED$/ : /^Unknown$/);
    if (read === "refresh") expect(screen.getByRole("textbox", { name: "Export destination" })).toHaveValue(destination);
    else expect(screen.queryByRole("button", { name: "Export retained artifact" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open original Game Tape" }));
    expect(setup.openRun).toHaveBeenCalledWith(submitted.fleet_run_id, primary.repository_id);

    if (read === "progress") {
      const run = runState(submitted.fleet_run_id, FleetRunStatus.COMPLETED, [primary], 1, 1, CATALOG_FIXTURE_TARGET);
      events.mockResolvedValueOnce({ run, events: [], next_sequence: 0, journal_revision: 10 });
      detail.mockResolvedValue(catalogFixtureRunDetail(runDetail(run, GameTapeStatus.PASSED, false)));
    }
    await act(async () => { window.dispatchEvent(new Event("online")); });
    await screen.findByRole("heading", { name: "Export the original retained artifact" });
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(detail).toHaveBeenCalledTimes(detailReads);
    if (read !== "refresh") fireEvent.change(screen.getByRole("textbox", { name: "Export destination" }), { target: { value: destination } });
    expect(screen.getByRole("textbox", { name: "Export destination" })).toHaveValue(destination);
    expect(detail.mock.calls.every(([runId]) => runId === submitted.fleet_run_id)).toBe(true);
    setup.exportArtifact.mockResolvedValueOnce({ outcome: "saved", causalityRevision: 2, value: { status: "exported", fleet_run_id: submitted.fleet_run_id, repository_id: primary.repository_id, step_id: "catalog-generate.catalog", artifact_path: "catalog-info.yaml", destination, sha256: CATALOG_FIXTURE_ARTIFACT_SHA, byte_count: 296, reference_id: CATALOG_FIXTURE_REFERENCE, cleanup_status: "verified", cleanup_failure: null } });
    fireEvent.click(screen.getByRole("button", { name: "Export retained artifact" }));
    await screen.findByText("Retained artifact exported");
    expect(setup.exportArtifact).toHaveBeenCalledWith(submitted.fleet_run_id, { repository_id: primary.repository_id, step_id: "catalog-generate.catalog", path: "catalog-info.yaml", destination });
    expect(start).toHaveBeenCalledOnce();
  });

  it("does not attribute another completed Run's evidence error to the original catalog Run", async () => {
    const fleet = createIncludedFleet([primary, secondary], "2026-11-06T12:00:00Z");
    const client = new InMemoryApiClient({ fleet });
    vi.spyOn(client, "catalogExplore").mockResolvedValue(catalogFixtureExploration(primary));
    vi.spyOn(client, "catalogPreview").mockResolvedValue(catalogFixturePreview(primary));
    const original = runState("original-catalog-run", FleetRunStatus.COMPLETED, [primary], 1, 1, CATALOG_FIXTURE_TARGET);
    const openRun = vi.fn();
    const originalStatus = { activeRun: null, activeRunDetail: null, activeRunError: null, completedLocalRun: original, completedLocalRunDetail: catalogFixtureRunDetail(runDetail(original, GameTapeStatus.PASSED, false)), completedLocalRunError: null };
    const content = (runStatus: Parameters<typeof CatalogFeature>[0]["runStatus"]) => <ApiClientProvider client={client}><CatalogFeature repositories={fleet.repositories ?? []} fleetFresh onOpenRun={openRun} onOpenRepositories={vi.fn()} runStatus={runStatus} onGenerate={async () => ({ outcome: "saved", causalityRevision: 1, value: original })} onCancel={vi.fn()} /></ApiClientProvider>;
    const view = render(content(originalStatus));
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByRole("heading", { name: "Export the original retained artifact" });
    const other = runState("another-completed-run", FleetRunStatus.COMPLETED, [secondary], 1, 1, CATALOG_FIXTURE_TARGET);
    view.rerender(content({ ...originalStatus, completedLocalRun: other, completedLocalRunDetail: null, completedLocalRunError: "Another Run's evidence could not be read" }));
    const originalRegion = within(screen.getByRole("region", { name: "Original Oh-Goon Run" }));
    expect(originalRegion.getByText(original.fleet_run_id)).toBeTruthy();
    expect(originalRegion.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Another Run's evidence could not be read")).toBeNull();
    fireEvent.click(originalRegion.getByRole("button", { name: "Open original Game Tape" }));
    expect(openRun).toHaveBeenCalledWith(original.fleet_run_id, primary.repository_id);
  });

  it.each([FleetRunStatus.FAILED, FleetRunStatus.CANCELLED])("keeps %s Run evidence available without exposing successful export", async (status) => {
    const setup = await fixture();
    completeRun(setup.client, status);
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByText(/This Run did not produce a successful catalog/);
    expect(screen.getByRole("button", { name: "Open original Game Tape" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Export retained artifact" })).toBeNull();
  });

  it("does not promote completed lifecycle with a failed command into catalog success", async () => {
    const setup = await fixture();
    completeRun(setup.client, FleetRunStatus.COMPLETED, true);
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByText(/This Run did not produce a successful catalog/);
    expect(screen.getByText("Run lifecycle").nextElementSibling).toHaveTextContent(/^COMPLETED$/);
    expect(screen.getByText("Recorded result").nextElementSibling).toHaveTextContent(/^ATTENTION_REQUIRED$/);
    expect(screen.getByRole("button", { name: "Open original Game Tape" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Export retained artifact" })).toBeNull();
  });

  it("requires a new exploration and approval after a refused Run", async () => {
    const setup = await fixture();
    setup.start.mockResolvedValue({ outcome: "stale", diagnosticId: "source-changed" });
    await approveCandidate();
    fireEvent.click(screen.getByRole("button", { name: "Generate catalog" }));
    await screen.findByText(/Run not started/);
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Export retained artifact" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Hashmarks evidence" })).toBeNull();
  });
});
