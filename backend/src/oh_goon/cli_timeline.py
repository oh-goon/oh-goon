"""Vertical Run timeline projection over durable journal events.

Pure presentation: pair ``STEP_STARTED`` with its terminal event,
compute durations and parallelism from recorded timestamps, and
collapse process-lifecycle noise. No Run truth is decided here —
the Journal remains the only authority.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from oh_goon.core.vocabulary.run import FleetRunEventType

_PROCESS_EVENT_TYPES = frozenset(
    {
        "PROCESS_STARTING",
        "PROCESS_STARTED",
        "PROCESS_EXITED",
        "DESCENDANTS_QUIESCENT",
    }
)
_TERMINAL = {
    "STEP_SUCCEEDED": "SUCCEEDED",
    "STEP_FAILED": "FAILED",
    "STEP_SKIPPED": "SKIPPED",
    "STEP_CANCELLED": "CANCELLED",
}
# Canonical Run terminal events; the only states that end observation.
TERMINAL_RUN_EVENTS = frozenset({"RUN_COMPLETED", "RUN_CANCELLED", "RUN_FAILED"})
_RUN_STATUS = {"RUN_COMPLETED": "COMPLETED", "RUN_CANCELLED": "CANCELLED", "RUN_FAILED": "FAILED"}
_KNOWN_EVENT_TYPES = frozenset(member.value for member in FleetRunEventType)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def validate_timeline_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strictly validate event dicts before projection; reject, never guess.

    The control plane already types journal events; this guards the
    presentation contract against malformed payloads. Returns the
    events deduplicated by sequence in canonical journal order.
    """
    seen: set[int] = set()
    unique: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("journal event is not an object")
        sequence = event.get("sequence")
        if type(sequence) is not int:
            raise ValueError("journal event sequence must be an integer")
        kind = event.get("event_type")
        if not isinstance(kind, str) or kind not in _KNOWN_EVENT_TYPES:
            raise ValueError(f"unknown journal event type: {kind!r}")
        generated_at = event.get("generated_at")
        if not isinstance(generated_at, str):
            raise ValueError("journal event generated_at must be an ISO timestamp string")
        try:
            _parse(generated_at)
        except ValueError as exc:
            raise ValueError(f"journal event generated_at is not ISO: {generated_at!r}") from exc
        for field in ("step_id",):
            if field in event and event[field] is not None and not isinstance(event[field], str):
                raise ValueError(f"journal event {field} must be a string or null")
        for field in ("returncode", "attempt_number"):
            if field in event and event[field] is not None and type(event[field]) is not int:
                raise ValueError(f"journal event {field} must be an integer or null")
        if sequence in seen:
            continue
        seen.add(sequence)
        unique.append(event)
    return sorted(unique, key=lambda item: item["sequence"])


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m{remainder:04.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h{minutes:02d}m{remainder:04.1f}s"


def build_run_timeline(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Project journal event dicts (``model_dump(mode="json")``) into a timeline."""
    ordered = validate_timeline_events(events)
    if not ordered:
        return {
            "schema": "oh-goon.run-timeline/v1",
            "fleet_run_id": None,
            "status": "UNKNOWN",
            "started_at": None,
            "ended_at": None,
            "duration_seconds": None,
            "steps": [],
            "event_count": 0,
            "collapsed_process_events": 0,
            "incomplete_history": False,
            "missing_sequences": [],
        }
    first, last = ordered[0], ordered[-1]
    started_at = _parse(first["generated_at"])
    ended_at = _parse(last["generated_at"])
    types = {event["event_type"] for event in ordered}
    terminal = next(
        (kind for kind in ("RUN_COMPLETED", "RUN_CANCELLED", "RUN_FAILED") if kind in types), None
    )
    status = _RUN_STATUS[terminal] if terminal else "IN_PROGRESS"
    present = {event["sequence"] for event in ordered}
    missing = [seq for seq in range(first["sequence"], last["sequence"] + 1) if seq not in present]

    # One open window per step_id: STEP_STARTED/STEP_ATTEMPT_CREATED carry
    # attempt_number inconsistently (creation events only), so attempt
    # counts come from STEP_ATTEMPT_CREATED, not from window keys.
    open_windows: dict[str, dict[str, Any]] = {}
    steps: dict[str, dict[str, Any]] = {}
    attempt_counts: dict[str, int] = {}
    for event in ordered:
        kind = event["event_type"]
        step_id = event.get("step_id")
        if kind == "STEP_ATTEMPT_CREATED" and step_id:
            attempt_counts[step_id] = attempt_counts.get(step_id, 0) + 1
        if kind == "STEP_STARTED" and step_id and step_id not in open_windows:
            open_windows[step_id] = {
                "step_id": step_id,
                "started_at": event["generated_at"],
                "started": _parse(event["generated_at"]),
                "first_sequence": event.get("sequence"),
                "last_sequence": event.get("sequence"),
                "status": "IN_PROGRESS",
                "returncode": None,
            }
        elif kind in _TERMINAL and step_id:
            window = open_windows.pop(step_id, None)
            if window is None:
                window = {
                    "step_id": step_id,
                    "started_at": event["generated_at"],
                    "started": _parse(event["generated_at"]),
                    "first_sequence": event.get("sequence"),
                    "last_sequence": event.get("sequence"),
                    "status": "IN_PROGRESS",
                    "returncode": None,
                }
            window["ended_at"] = event["generated_at"]
            window["ended"] = _parse(event["generated_at"])
            window["status"] = _TERMINAL[kind]
            window["returncode"] = event.get("returncode")
            window["last_sequence"] = event.get("sequence")
            steps.setdefault(step_id, {"windows": []})["windows"].append(window)
    for step_id, window in open_windows.items():
        window["ended_at"] = None
        window["ended"] = ended_at
        steps.setdefault(step_id, {"windows": []})["windows"].append(window)

    step_rows: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    for step_id, aggregate in steps.items():
        step_windows = sorted(
            aggregate["windows"],
            key=lambda w: (w["started"], w["first_sequence"] or 0),
        )
        windows.extend(step_windows)
        first_window, last_window = step_windows[0], step_windows[-1]
        step_rows.append(
            {
                "step_id": step_id,
                "status": last_window["status"],
                "started_at": first_window["started_at"],
                "ended_at": last_window.get("ended_at"),
                "duration_seconds": round(
                    (last_window["ended"] - first_window["started"]).total_seconds(), 3
                ),
                "attempts": attempt_counts.get(step_id, len(step_windows)),
                "returncode": last_window.get("returncode"),
                "first_sequence": first_window["first_sequence"],
                "last_sequence": last_window["last_sequence"],
                "parallel_with": [],
            }
        )
    step_rows.sort(key=lambda row: row["first_sequence"] or 0)

    # Parallelism: overlapping windows belonging to different steps.
    for index, left in enumerate(windows):
        for right in windows[index + 1 :]:
            if left["step_id"] == right["step_id"]:
                continue
            overlap = (
                min(left["ended"], right["ended"]) - max(left["started"], right["started"])
            ).total_seconds()
            if overlap > 0:
                for row in step_rows:
                    if (
                        row["step_id"] == left["step_id"]
                        and right["step_id"] not in row["parallel_with"]
                    ):
                        row["parallel_with"].append(right["step_id"])
                    if (
                        row["step_id"] == right["step_id"]
                        and left["step_id"] not in row["parallel_with"]
                    ):
                        row["parallel_with"].append(left["step_id"])

    return {
        "schema": "oh-goon.run-timeline/v1",
        "fleet_run_id": first.get("fleet_run_id"),
        "status": status,
        "started_at": first["generated_at"],
        "ended_at": last["generated_at"],
        "duration_seconds": round((ended_at - started_at).total_seconds(), 3),
        "steps": step_rows,
        "event_count": len(ordered),
        "collapsed_process_events": sum(
            1 for event in ordered if event["event_type"] in _PROCESS_EVENT_TYPES
        ),
        "incomplete_history": bool(missing),
        "missing_sequences": missing[:100],
        "missing_sequence_count": len(missing),
    }


def _clock(ts: str) -> str:
    return _parse(ts).strftime("%H:%M:%S.%f")[:-3]


def render_run_timeline(
    timeline: dict[str, Any], *, show_all: bool, events: list[dict[str, Any]]
) -> str:
    """Render the vertical timeline (Temporal-style) as text."""
    lines = [
        f"Run {timeline['fleet_run_id']} — {timeline['status']} · "
        f"{format_duration(timeline['duration_seconds'])}"
        if timeline["duration_seconds"] is not None
        else f"Run {timeline['fleet_run_id']} — {timeline['status']}"
    ]
    if show_all:
        for event in sorted(events, key=lambda item: item.get("sequence", 0)):
            detail = event.get("step_id") or ""
            if event.get("attempt_number") is not None:
                detail += f" attempt {event['attempt_number']}"
            if event.get("returncode") is not None:
                detail += f" rc={event['returncode']}"
            lines.append(
                f"  #{event.get('sequence')}  {_clock(event['generated_at'])}  "
                f"{event['event_type']:<24} {detail}"
            )
        return "\n".join(lines)
    for step in timeline["steps"]:
        parallel = f"  ∥ {', '.join(step['parallel_with'])}" if step["parallel_with"] else ""
        lines.append(
            f"  {_clock(step['started_at'])}  ▶ {step['step_id']:<22} "
            f"{step['status']:<10} {format_duration(step['duration_seconds'])}"
            f"  rc={step['returncode']}  attempts={step['attempts']}"
            f"  [#{step['first_sequence']}–#{step['last_sequence']}]{parallel}"
        )
    lines.append(
        f"  {timeline['event_count']} events · "
        f"{timeline['collapsed_process_events']} process-lifecycle events collapsed"
    )
    if timeline.get("incomplete_history"):
        lines.append(
            f"  ⚠ incomplete history: {timeline['missing_sequence_count']} missing "
            f"sequence(s) {timeline['missing_sequences']}"
        )
    return "\n".join(lines)
