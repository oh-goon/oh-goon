"""Vertical Run timeline presentation over canonical owners.

Step rows come from the Game Tape projection (one identity reused by
Flow, Timeline, Logs and the inspector); journal events supply only
the Run spine, event counts and full history. No lifecycle meaning
is re-derived from raw events here.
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
# Canonical Run terminal events; the only states that end observation.
TERMINAL_RUN_EVENTS = frozenset({"RUN_COMPLETED", "RUN_CANCELLED", "RUN_FAILED"})
_KNOWN_EVENT_TYPES = frozenset(member.value for member in FleetRunEventType)
_STEP_EVENT_TYPES = frozenset(
    {
        "STEP_REACHED",
        "STEP_STARTED",
        "STEP_ATTEMPT_CREATED",
        "STEP_SUCCEEDED",
        "STEP_FAILED",
        "STEP_SKIPPED",
        "STEP_CANCELLED",
    }
)
# Only succeeded/failed terminals carry a process returncode in the
# canonical models; skipped/cancelled terminals do not.
_RETURNCODE_TERMINAL_TYPES = frozenset({"STEP_SUCCEEDED", "STEP_FAILED"})
# Observation bounds for --follow retention; the durable Journal keeps
# its original evidence regardless of this observer cap. Measured on
# real payloads: typical events ~0.5 KiB (100k ≈ 48 MiB), but large
# admission payloads ~13 KiB, so a byte bound is required as well.
MAX_RETAINED_EVENTS = 100_000
MAX_RETAINED_BYTES = 256 * 1024 * 1024
# Lineage chain bound for --chain iteration rendering.
MAX_CHAIN_RUNS = 20


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m{remainder:04.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h{minutes:02d}m{remainder:04.1f}s"


def validate_timeline_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strictly validate event dicts before projection; reject, never guess.

    The control plane already types journal events; this guards the
    presentation contract against malformed payloads. Returns the
    events deduplicated by sequence in canonical journal order.
    Conflicting payloads sharing one sequence are rejected.
    """
    by_sequence: dict[int, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("journal event is not an object")
        sequence = event.get("sequence")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("journal event sequence must be a positive integer")
        kind = event.get("event_type")
        if not isinstance(kind, str) or kind not in _KNOWN_EVENT_TYPES:
            raise ValueError(f"unknown journal event type: {kind!r}")
        generated_at = event.get("generated_at")
        if not isinstance(generated_at, str):
            raise ValueError("journal event generated_at must be an ISO timestamp string")
        try:
            parsed = _parse(generated_at)
        except ValueError as exc:
            raise ValueError(f"journal event generated_at is not ISO: {generated_at!r}") from exc
        if parsed.tzinfo is None:
            raise ValueError("journal event generated_at must carry a timezone offset")
        if kind in _STEP_EVENT_TYPES:
            if not isinstance(event.get("step_id"), str) or not event["step_id"]:
                raise ValueError(f"{kind} event requires a step_id")
        if kind in _RETURNCODE_TERMINAL_TYPES and type(event.get("returncode")) is not int:
            raise ValueError(f"{kind} event requires an integer returncode")
        if kind in TERMINAL_RUN_EVENTS and event.get("step_id") is not None:
            raise ValueError(f"{kind} event must not carry a step_id")
        for field in ("returncode", "attempt_number"):
            if field in event and event[field] is not None and type(event[field]) is not int:
                raise ValueError(f"journal event {field} must be an integer or null")
        previous = by_sequence.get(sequence)
        if previous is not None:
            if previous != event:
                raise ValueError(f"conflicting journal payloads for sequence {sequence}")
            continue
        by_sequence[sequence] = event
    return [by_sequence[sequence] for sequence in sorted(by_sequence)]


def _missing_ranges(present: set[int], first: int, last: int) -> list[dict[str, int]]:
    """Compact missing-sequence ranges without enumerating huge gaps."""
    ranges: list[dict[str, int]] = []
    cursor = first
    for sequence in sorted(present):
        if sequence > cursor:
            ranges.append({"from": cursor, "to": sequence - 1})
        cursor = max(cursor, sequence + 1)
    if cursor <= last:
        ranges.append({"from": cursor, "to": last})
    return ranges


def build_run_timeline(
    steps: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    run_status: str | None = None,
    campaign_id: str | None = None,
    lineage: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Project Game Tape steps and journal events into a vertical timeline."""
    ordered = validate_timeline_events(events)
    terminal = next(
        (event for event in reversed(ordered) if event["event_type"] in TERMINAL_RUN_EVENTS),
        None,
    )
    if terminal is not None and any(
        event["event_type"] in TERMINAL_RUN_EVENTS and event["event_type"] != terminal["event_type"]
        for event in ordered
    ):
        raise ValueError("contradictory terminal Run events in journal history")
    if ordered:
        started_at = ordered[0]["generated_at"]
        ended_at = ordered[-1]["generated_at"]
        duration = round((_parse(ended_at) - _parse(started_at)).total_seconds(), 3)
        present = {event["sequence"] for event in ordered}
        missing = _missing_ranges(present, ordered[0]["sequence"], ordered[-1]["sequence"])
    else:
        started_at = ended_at = None
        duration = None
        missing = []
    status = run_status or (
        {"RUN_COMPLETED": "COMPLETED", "RUN_CANCELLED": "CANCELLED", "RUN_FAILED": "FAILED"}.get(
            terminal["event_type"], "IN_PROGRESS"
        )
        if terminal
        else ("UNKNOWN" if not ordered else "IN_PROGRESS")
    )

    step_rows: list[dict[str, Any]] = []
    for step in sorted(steps, key=lambda item: item.get("order", 0)):
        started = step.get("started_at")
        finished = step.get("finished_at")
        duration_ms = step.get("duration_ms")
        if duration_ms is not None:
            seconds = round(duration_ms / 1000, 3)
        elif started and finished:
            seconds = round((_parse(finished) - _parse(started)).total_seconds(), 3)
        else:
            seconds = None
        failure = step.get("failure") or {}
        observation = (step.get("native_agent_observations") or [None])[0] or {}
        attempt_details = []
        for attempt in step.get("attempts", []):
            retry = attempt.get("retry") or {}
            attempt_details.append(
                {
                    "attempt": attempt.get("attempt"),
                    "duration_seconds": (
                        round(attempt["duration_ms"] / 1000, 3)
                        if attempt.get("duration_ms") is not None
                        else None
                    ),
                    "returncode": attempt.get("returncode"),
                    "retry_disposition": retry.get("disposition"),
                    "retry_next_attempt": retry.get("next_attempt"),
                }
            )
        step_rows.append(
            {
                "step_id": step["step_id"],
                "order": step.get("order"),
                "kind": step.get("kind"),
                "status": step["status"],
                "started_at": started,
                "ended_at": finished,
                "duration_seconds": seconds,
                "timeout_seconds": step.get("timeout_seconds"),
                "attempts": step.get("attempt_count", len(step.get("attempts", []))),
                "attempt_details": attempt_details,
                "returncode": step.get("exit_code"),
                "reason": failure.get("reason_code") or step.get("reason"),
                "agent": (
                    f"{observation['agent']}/{observation['profile']}"
                    if observation.get("agent") and observation.get("profile")
                    else None
                ),
                "parallel_with": [],
            }
        )
    # Parallelism: overlapping windows across different steps.
    for index, left in enumerate(step_rows):
        if not left["started_at"] or not left["ended_at"]:
            continue
        for right in step_rows[index + 1 :]:
            if not right["started_at"] or not right["ended_at"]:
                continue
            overlap = (
                min(_parse(left["ended_at"]), _parse(right["ended_at"]))
                - max(_parse(left["started_at"]), _parse(right["started_at"]))
            ).total_seconds()
            if overlap > 0:
                left["parallel_with"].append(right["step_id"])
                right["parallel_with"].append(left["step_id"])

    return {
        "schema": "oh-goon.run-timeline/v1",
        "fleet_run_id": ordered[0].get("fleet_run_id") if ordered else None,
        "status": status,
        "campaign_id": campaign_id,
        "lineage": lineage or {},
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_seconds": duration,
        "steps": step_rows,
        "event_count": len(ordered),
        "collapsed_process_events": sum(
            1 for event in ordered if event["event_type"] in _PROCESS_EVENT_TYPES
        ),
        "incomplete_history": bool(missing),
        "missing_ranges": missing,
        "missing_sequence_count": sum(item["to"] - item["from"] + 1 for item in missing),
    }


def _clock(ts: str) -> str:
    return _parse(ts).strftime("%H:%M:%S.%f")[:-3]


def render_run_timeline(
    timeline: dict[str, Any],
    *,
    show_all: bool,
    events: list[dict[str, Any]],
    show_attempts: bool = False,
) -> str:
    """Render the vertical timeline (Temporal-style) as text."""
    header = (
        f"Run {timeline['fleet_run_id']} — {timeline['status']} · "
        f"{format_duration(timeline['duration_seconds'])}"
        if timeline["duration_seconds"] is not None
        else f"Run {timeline['fleet_run_id']} — {timeline['status']}"
    )
    lines = [header]
    context: list[str] = []
    if timeline.get("campaign_id"):
        context.append(f"campaign {timeline['campaign_id']}")
    for key, label in (
        ("rerun_from_run_id", "rerun of"),
        ("readmitted_from_run_id", "readmitted from"),
    ):
        if timeline.get("lineage", {}).get(key):
            context.append(f"{label} {timeline['lineage'][key]}")
    if context:
        lines.append(f"  {' · '.join(context)}")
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
        if step["duration_seconds"] is not None:
            duration = format_duration(step["duration_seconds"])
        elif step["started_at"] and timeline["ended_at"]:
            elapsed = (_parse(timeline["ended_at"]) - _parse(step["started_at"])).total_seconds()
            duration = f"elapsed {format_duration(elapsed)}"
            if step.get("timeout_seconds"):
                remaining = step["timeout_seconds"] - elapsed
                duration += (
                    f" · limit {format_duration(step['timeout_seconds'])}"
                    f" · remaining {format_duration(max(0.0, remaining))}"
                    if remaining > 0
                    else f" · limit {format_duration(step['timeout_seconds'])} · limit reached"
                )
        else:
            duration = "not reached"
        started = _clock(step["started_at"]) if step["started_at"] else "—"
        extras = ""
        if step.get("agent"):
            extras += f" · {step['agent']}"
        if step.get("reason"):
            extras += f" · {step['reason']}"
        lines.append(
            f"  {started}  ▶ {step['step_id']:<22} {step['status']:<10} {duration:<10} "
            f"rc={step['returncode']}  attempts={step['attempts']}{extras}{parallel}"
        )
        if show_attempts:
            for detail in step.get("attempt_details", []):
                attempt_duration = (
                    format_duration(detail["duration_seconds"])
                    if detail["duration_seconds"] is not None
                    else "—"
                )
                retry = ""
                if detail.get("retry_disposition"):
                    retry = f" · retry {detail['retry_disposition']}"
                    if detail.get("retry_next_attempt"):
                        retry += f" → attempt {detail['retry_next_attempt']}"
                lines.append(
                    f"      attempt {detail['attempt']}  {attempt_duration:<10} "
                    f"rc={detail['returncode']}{retry}"
                )
    remaining = sum(
        1 for step in timeline["steps"] if step["status"] in ("PLANNED", "ADMITTED", "NOT_RUN")
    )
    if remaining:
        lines.append(f"  {remaining} step(s) not yet reached")
    lines.append(
        f"  {timeline['event_count']} events · "
        f"{timeline['collapsed_process_events']} process-lifecycle events collapsed"
    )
    if timeline.get("incomplete_history"):
        ranges = ", ".join(f"{item['from']}–{item['to']}" for item in timeline["missing_ranges"])
        lines.append(
            f"  ⚠ incomplete history: {timeline['missing_sequence_count']} missing "
            f"sequence(s) [{ranges}]"
        )
    return "\n".join(lines)
