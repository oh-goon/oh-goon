import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GameTape, GameTapeEvent } from "@generated/models";
import { GameTapePlayByPlay } from "@/features/game-tape/components/GameTapePlayByPlay";

function event(sequence: number, overrides: Partial<GameTapeEvent> = {}): GameTapeEvent {
  return {
    event_id: `event-${sequence}`,
    authority_sequence: sequence,
    sequence,
    event_type: "STEP_PASSED",
    message: `Step ${sequence} passed`,
    occurred_at: new Date(Date.UTC(2026, 7, 22) + sequence * 1000).toISOString(),
    step_execution_id: `run:repo:step:${sequence}`,
    step_id: `step-${sequence}`,
    step_order: sequence,
    repository_name: "api",
    status: "PASSED",
    ...overrides,
  } as GameTapeEvent;
}

function tapeWith(events: GameTapeEvent[]): GameTape {
  return { play_by_play: events } as unknown as GameTape;
}

describe("GameTapePlayByPlay", () => {
  it("filters in recorded order without reordering and reports the window", () => {
    const events = [event(1), event(2, { message: "verify failed hard", status: "FAILED", event_type: "STEP_FAILED" }), event(3)];
    render(<GameTapePlayByPlay tape={tapeWith(events)} onSelect={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Search events"), { target: { value: "verify" } });
    expect(screen.getByText("verify failed hard")).toBeTruthy();
    expect(screen.queryByText("Step 1 passed")).toBeNull();
    expect(screen.getByText(/Showing 1–1 of 1 events \(3 recorded\)/)).toBeTruthy();
  });

  it("highlights failure events with a distinct class and data status", () => {
    render(
      <GameTapePlayByPlay
        tape={tapeWith([event(1, { status: "FAILED", event_type: "STEP_FAILED", message: "boom" })])}
        onSelect={vi.fn()}
      />,
    );
    const row = screen.getByRole("button", { name: /boom/ });
    expect(row.className).toContain("game-tape-event--failure");
    expect(row.getAttribute("data-status")).toBe("FAILED");
  });

  it("searches all loaded events, including beyond the first rendered page", () => {
    const events = Array.from({ length: 55 }, (_, index) => event(index + 1));
    events[54] = event(55, { message: "needle beyond first page" });
    render(<GameTapePlayByPlay tape={tapeWith(events)} onSelect={vi.fn()} />);
    expect(screen.queryByText("needle beyond first page")).toBeNull();
    fireEvent.change(screen.getByLabelText("Search events"), { target: { value: "needle" } });
    expect(screen.getByText("needle beyond first page")).toBeTruthy();
    expect(screen.getByText(/Showing 1–1 of 1 events \(55 recorded\)/)).toBeTruthy();
  });

  it("bounds rendering to one page and paginates the remainder", () => {
    const events = Array.from({ length: 55 }, (_, index) => event(index + 1));
    render(<GameTapePlayByPlay tape={tapeWith(events)} onSelect={vi.fn()} />);
    expect(screen.getByText(/Showing 1–50 of 55 events/)).toBeTruthy();
    expect(screen.queryByText("Step 55 passed")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText(/Showing 51–55 of 55 events/)).toBeTruthy();
    expect(screen.getByText("Step 55 passed")).toBeTruthy();
  });
});
