import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GameTape, GameTapeRepositoryExecution, GameTapeStepExecution } from "@generated/models";
import { GameTapeTimeline } from "@/features/game-tape/components/GameTapeTimeline";

function timelineStep(id: string, order: number, status: string, startMs: number, endMs: number): GameTapeStepExecution {
  return {
    step_execution_id: `run:repo:step:${order}`,
    step_id: id,
    kind: "command",
    order,
    status,
    started_at: new Date(Date.UTC(2026, 7, 22) + startMs).toISOString(),
    finished_at: new Date(Date.UTC(2026, 7, 22) + endMs).toISOString(),
    duration_ms: endMs - startMs,
    attempt_count: 1,
    retry_context: { classification: "NOT_RETRIED", retry_count: 0, linked_retry_count: 0, physical_context_changed: false },
    why: { declaration: "templates/goons/python/tests/goon.yml:10", source_location: { source: "templates/goons/python/tests/goon.yml", line: 10, column: 3 }, reached: true, explanation: "Reached in admitted order." },
  } as GameTapeStepExecution;
}

function timelineTape(): GameTape {
  const repository = {
    repository_execution_id: "run:repository:repo",
    repository: { repository_id: "repo", name: "api", path: "/workspace/api" },
    status: "FAILED",
    fingerprint: {},
    bottleneck_step_id: null,
    bottleneck_percent: null,
    steps: [
      timelineStep("format", 1, "PASSED", 0, 12_000),
      timelineStep("verify.run", 2, "FAILED", 13_000, 75_000),
      timelineStep("audit", 3, "NOT_RUN", 76_000, 96_000),
    ],
  } as unknown as GameTapeRepositoryExecution;
  return {
    fleet_run_id: "run:timeline",
    status: "FAILED",
    receipt: { started_at: new Date(Date.UTC(2026, 7, 22)).toISOString(), finished_at: new Date(Date.UTC(2026, 7, 22) + 100_000).toISOString(), duration_ms: 100_000 },
    team: { repository_count: 1 },
    repositories: [repository],
  } as unknown as GameTape;
}

function ControlledTimeline() {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  return <GameTapeTimeline tape={timelineTape()} selectedId={selectedId} onSelect={setSelectedId} />;
}

describe("GameTapeTimeline keyboard navigation", () => {
  it("moves selection and focus down the lane with ArrowDown and up with ArrowUp", async () => {
    render(<ControlledTimeline />);
    const first = screen.getByRole("button", { name: /format — Passed/ });
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowDown" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /verify\.run — Failed/ })));
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: "ArrowUp" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /format — Passed/ })));
  });

  it("jumps to the lane ends with Home and End and advertises the shortcuts", () => {
    render(<ControlledTimeline />);
    const first = screen.getByRole("button", { name: /format — Passed/ });
    expect(first.getAttribute("aria-keyshortcuts")).toBe("ArrowUp ArrowDown Home End");
    first.focus();
    fireEvent.keyDown(first, { key: "End" });
    expect(screen.getByRole("button", { name: /audit — Not run/ }).className).toContain("game-tape-timeline-row--selected");
    fireEvent.keyDown(screen.getByRole("button", { name: /audit — Not run/ }), { key: "Home" });
    expect(first.className).toContain("game-tape-timeline-row--selected");
  });

  it("pairs each status with an icon glyph and text, never color alone", () => {
    render(<ControlledTimeline />);
    const failedRow = screen.getByRole("button", { name: /verify\.run — Failed/ });
    expect(failedRow.querySelector(".game-tape-status-mark")?.textContent).toBe("×");
    expect(failedRow.querySelector(".game-tape-status-mark")?.getAttribute("data-status")).toBe("FAILED");
    const passedRow = screen.getByRole("button", { name: /format — Passed/ });
    expect(passedRow.querySelector(".game-tape-status-mark")?.textContent).toBe("✓");
  });

  it("renders recorded elapsed gaps between Steps and reports elapsed time before the selected Step", () => {
    render(<ControlledTimeline />);
    const format = screen.getByRole("button", { name: /format — Passed/ });
    const verify = screen.getByRole("button", { name: /verify\.run — Failed/ });
    // format ends at 12s, verify.run starts at 13s: one 1s elapsed gap.
    // The gap states elapsed time only; it does not claim a cause.
    expect(verify.querySelector(".game-tape-timeline-gap")?.getAttribute("data-gap-ms")).toBe("1000");
    expect(format.querySelector(".game-tape-timeline-gap")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /verify\.run — Failed/ }));
    expect(screen.getByText("Elapsed before this Step")).toBeTruthy();
  });

  it("ignores modified arrow keys so browser and assistive shortcuts keep their meaning", () => {
    const onSelect = vi.fn();
    render(<GameTapeTimeline tape={timelineTape()} selectedId={null} onSelect={onSelect} />);
    const first = screen.getByRole("button", { name: /format — Passed/ });
    fireEvent.keyDown(first, { key: "ArrowDown", ctrlKey: true });
    expect(onSelect).not.toHaveBeenCalled();
  });
});
