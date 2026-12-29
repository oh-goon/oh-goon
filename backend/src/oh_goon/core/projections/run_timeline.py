"""Vertical Run timeline presentation over canonical owners.

Step rows come from the Game Tape projection (one identity reused by
Flow, Timeline, Logs and the inspector); journal events supply only
the Run spine, event counts and full history. No lifecycle meaning
is re-derived from raw events here.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from typing import Any

from oh_goon.core.models.game_tape import GameTapeApplicationExecution
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.projections.run_handoff import recorded_application, recorded_run_lineage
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
        "AGENT_ACTIVITY",
        "STEP_SUCCEEDED",
        "STEP_FAILED",
        "STEP_SKIPPED",
        "STEP_CANCELLED",
    }
)
# Only succeeded/failed terminals carry a process returncode in the
# canonical models; skipped/cancelled terminals do not.
_RETURNCODE_TERMINAL_TYPES = frozenset({"STEP_SUCCEEDED", "STEP_FAILED"})
# Lineage chain bound for --chain iteration rendering.
MAX_CHAIN_RUNS = 20
# Bounded diagnostics for noncontiguous history: record at most this
# many missing ranges; the total missing count is always exact.
MAX_MISSING_RANGES = 100


class TimelineWindow:
    """Bounded recent-history window for --follow observation.

    Retains only the first event, the last ``max_events`` events and
    running counters, so observation memory stays constant regardless
    of Run length. Pages are validated on ingest; older history is
    always available from the durable Journal on demand.
    """

    def __init__(self, max_events: int = 200) -> None:
        self._recent: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._first: dict[str, Any] | None = None
        self._last: dict[str, Any] | None = None
        self._event_count = 0
        self._collapsed = 0
        self._missing: list[dict[str, int]] = []
        self._missing_count = 0
        self._last_sequence: int | None = None

    @property
    def after(self) -> int:
        return self._last_sequence or 0

    def ingest(self, page: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Validate and absorb one page; returns newly accepted events.

        Overlapping pages are consumed only for new sequences. A
        retained event re-delivered with a different payload is a
        detected inconsistency; an evicted event cannot be
        re-verified by the observer and is ignored by cursor order.
        """
        fresh: list[dict[str, Any]] = []
        for event in validate_timeline_events(page):
            if self._last_sequence is not None and event["sequence"] <= self._last_sequence:
                retained = self._find_retained(event["sequence"])
                if retained is not None and retained != event:
                    raise ValueError(
                        f"conflicting journal payloads for sequence {event['sequence']}"
                    )
                continue
            if self._last_sequence is not None and event["sequence"] > self._last_sequence + 1:
                if len(self._missing) < MAX_MISSING_RANGES:
                    self._missing.append(
                        {"from": self._last_sequence + 1, "to": event["sequence"] - 1}
                    )
                self._missing_count += event["sequence"] - self._last_sequence - 1
            self._last_sequence = event["sequence"]
            fresh.append(event)
            self._event_count += 1
            if event["event_type"] in _PROCESS_EVENT_TYPES:
                self._collapsed += 1
            if self._first is None:
                self._first = event
            self._last = event
            self._recent.append(event)
        return fresh

    def _find_retained(self, sequence: int) -> dict[str, Any] | None:
        if self._first is not None and self._first["sequence"] == sequence:
            return self._first
        for event in reversed(self._recent):
            if event["sequence"] == sequence:
                return event
            if event["sequence"] < sequence:
                break
        return None

    def snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """(recent events, running history statistics) for one render."""
        events: list[dict[str, Any]] = []
        seen: set[int] = set()
        candidates = ([self._first] if self._first else []) + list(self._recent)
        for event in candidates:
            if event["sequence"] in seen:
                continue
            seen.add(event["sequence"])
            events.append(event)
        stats: dict[str, Any] = {
            "event_count": self._event_count,
            "collapsed_process_events": self._collapsed,
            "incomplete_history": bool(self._missing),
            "missing_ranges": list(self._missing),
            "missing_sequence_count": self._missing_count,
            "started_at": self._first["generated_at"] if self._first else None,
            "ended_at": self._last["generated_at"] if self._last else None,
            "duration_seconds": (
                round(
                    (
                        parse_timeline_time(self._last["generated_at"])
                        - parse_timeline_time(self._first["generated_at"])
                    ).total_seconds(),
                    3,
                )
                if self._first and self._last
                else None
            ),
            "fleet_run_id": self._first.get("fleet_run_id") if self._first else None,
            "windowed": True,
        }
        return events, stats


def parse_timeline_time(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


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
            parsed = parse_timeline_time(generated_at)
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
    history_stats: dict[str, Any] | None = None,
    include_outputs: bool = True,
    include_attempt_details: bool = True,
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project Game Tape steps and journal events into a vertical timeline.

    ``history_stats`` (from a TimelineWindow) supplies spine, counts and
    gap facts computed incrementally; otherwise they are computed from
    the supplied full event list. Output and attempt-detail projections
    are built only when the caller will render them.
    """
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
    if history_stats is not None:
        started_at = history_stats["started_at"]
        ended_at = history_stats["ended_at"]
        duration = history_stats["duration_seconds"]
        missing = history_stats["missing_ranges"]
        event_count = history_stats["event_count"]
        collapsed = history_stats["collapsed_process_events"]
        missing_count = history_stats["missing_sequence_count"]
        fleet_run_id = history_stats["fleet_run_id"]
    elif ordered:
        started_at = ordered[0]["generated_at"]
        ended_at = ordered[-1]["generated_at"]
        duration = round(
            (parse_timeline_time(ended_at) - parse_timeline_time(started_at)).total_seconds(), 3
        )
        present = {event["sequence"] for event in ordered}
        missing = _missing_ranges(present, ordered[0]["sequence"], ordered[-1]["sequence"])
        event_count = len(ordered)
        collapsed = sum(1 for event in ordered if event["event_type"] in _PROCESS_EVENT_TYPES)
        missing_count = sum(item["to"] - item["from"] + 1 for item in missing)
        fleet_run_id = ordered[0].get("fleet_run_id")
    else:
        started_at = ended_at = None
        duration = None
        missing = []
        event_count = 0
        collapsed = 0
        missing_count = 0
        fleet_run_id = None
    status = run_status or "UNKNOWN"

    step_rows: list[dict[str, Any]] = []
    # Each step's timestamps are parsed once here and reused for the
    # duration, waiting and overlap calculations below.
    parsed_bounds: list[tuple[datetime | None, datetime | None]] = []
    for step in sorted(steps, key=lambda item: item.get("order", 0)):
        started = step.get("started_at")
        finished = step.get("finished_at") or step.get("terminal_observed_at")
        parsed_start = parse_timeline_time(started) if started else None
        parsed_end = parse_timeline_time(finished) if finished else None
        parsed_bounds.append((parsed_start, parsed_end))
        duration_ms = step.get("duration_ms")
        if duration_ms is not None:
            seconds = round(duration_ms / 1000, 3)
        elif parsed_start is not None and parsed_end is not None and parsed_end >= parsed_start:
            seconds = round((parsed_end - parsed_start).total_seconds(), 3)
        else:
            seconds = None
        failure = step.get("failure") or {}
        observation = (step.get("native_agent_observations") or [None])[0] or {}
        outputs = []
        for output in step.get("outputs", []) if include_outputs else []:
            retained = output.get("retained_stream") or {}
            source = retained.get("source") or {}
            outputs.append(
                {
                    "name": output.get("name"),
                    "available": retained.get("text") is not None,
                    "text": retained.get("text"),
                    "redacted": retained.get("redacted", False),
                    "byte_count": retained.get("byte_count"),
                    # Publication verifies the entire native stream before
                    # trimming whitespace and applying disclosure policy.
                    "source_byte_count": source.get("byte_count"),
                    "source_line_count": source.get("line_count"),
                }
            )
        attempt_details = []
        for attempt in step.get("attempts", []) if include_attempt_details else []:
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
                **(
                    {
                        "application_id": step["application_id"],
                        "application_execution_id": step["application_execution_id"],
                    }
                    if "application_id" in step
                    else {
                        "repository_id": step.get("repository_id"),
                        "repository_name": step.get("repository_name"),
                        "repository_execution_id": step.get("repository_execution_id"),
                    }
                ),
                "review_verdict": step.get("review_verdict"),
                "step_execution_id": step.get("step_execution_id"),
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
                "outputs": outputs,
                "reason": failure.get("reason_code") or step.get("reason"),
                "agent": (
                    f"{observation['agent']}/{observation['profile']}"
                    if observation.get("agent") and observation.get("profile")
                    else None
                ),
                "parallel_with": [],
                "wait_seconds": None,
            }
        )
    # Waiting: gap between the previous step's recorded end and this
    # step's recorded start. Only recorded timestamps produce a gap;
    # missing or non-positive gaps stay None (never fabricated).
    for index, current in enumerate(step_rows[1:], start=1):
        previous = step_rows[index - 1]
        if current.get("repository_id") != previous.get("repository_id") or current.get(
            "application_id"
        ) != previous.get("application_id"):
            continue
        previous_end = parsed_bounds[index - 1][1]
        current_start = parsed_bounds[index][0]
        if previous_end is not None and current_start is not None:
            gap = (current_start - previous_end).total_seconds()
            if gap > 0:
                current["wait_seconds"] = round(gap, 3)
    # Parallelism: overlapping windows across different steps.
    for index, left in enumerate(step_rows):
        left_start, left_end = parsed_bounds[index]
        if left_start is None or left_end is None:
            continue
        for right_index in range(index + 1, len(step_rows)):
            right_start, right_end = parsed_bounds[right_index]
            if right_start is None or right_end is None:
                continue
            overlap = (min(left_end, right_end) - max(left_start, right_start)).total_seconds()
            if overlap > 0:
                left["parallel_with"].append(
                    step_rows[right_index].get("step_execution_id")
                    or step_rows[right_index]["step_id"]
                )
                step_rows[right_index]["parallel_with"].append(
                    left.get("step_execution_id") or left["step_id"]
                )

    current_step = next((row for row in reversed(step_rows) if row["status"] == "RUNNING"), None)
    latest_event = ordered[-1] if ordered else None
    return {
        "schema": "oh-goon.run-timeline/v1",
        "fleet_run_id": fleet_run_id,
        "status": status,
        "campaign_id": campaign_id,
        "lineage": lineage or {},
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_seconds": duration,
        "steps": step_rows,
        "event_count": event_count,
        "collapsed_process_events": collapsed,
        "incomplete_history": bool(missing),
        "missing_ranges": missing,
        "missing_sequence_count": missing_count,
        "windowed": history_stats is not None,
        # Deadline visibility from the admitted execution limits only;
        # remaining time is computed by the renderer against its
        # observation instant, never by a second deadline authority.
        "deadline": (
            {
                "deadline_at": limits.get("deadline_at"),
                "step_timeout_seconds": limits.get("step_timeout_seconds"),
                "verification_reserve_seconds": limits.get("verification_reserve_seconds", 0.0),
                "settlement_reserve_seconds": limits.get("settlement_reserve_seconds", 0.0),
                "current_step_id": current_step["step_id"] if current_step else None,
                "native_inference_timeout": "unsupported",
                "provider_progress": "unverifiable",
            }
            if limits
            else None
        ),
        "latest_event": (
            {
                "sequence": latest_event.get("sequence"),
                "event_type": latest_event.get("event_type"),
                "generated_at": latest_event.get("generated_at"),
                "step_id": latest_event.get("step_id"),
            }
            if latest_event
            else None
        ),
    }


def project_run_timeline(
    detail: FleetRunDetail,
    events: list[dict[str, Any]],
    *,
    history_stats: dict[str, Any] | None = None,
    include_outputs: bool = True,
    include_attempt_details: bool = True,
) -> dict[str, Any]:
    """Bind all renderers to the same Run, Game Tape and recorded outcome."""
    if any(
        event.get("fleet_run_id", detail.run.fleet_run_id) != detail.run.fleet_run_id
        for event in events
    ):
        raise ValueError("Timeline event belongs to a different Run")
    steps: list[dict[str, Any]] = []
    tape = detail.game_tape
    for execution in tape.executions:
        if isinstance(execution, GameTapeApplicationExecution):
            owner = {
                "application_id": execution.subject.subject_id,
                "application_execution_id": execution.execution_id,
            }
        else:
            owner = {
                "repository_id": execution.repository.repository_id,
                "repository_execution_id": execution.repository_execution_id,
                "repository_name": execution.repository.name,
            }
        for step in execution.steps:
            steps.append(
                {
                    **step.model_dump(mode="json", exclude_computed_fields=True),
                    **owner,
                }
            )
    lineage = {
        key: value
        for key, value in recorded_run_lineage(detail.execution).items()
        if value is not None
    }
    campaign_id = detail.campaign_journal.campaign_id if detail.campaign_journal else None
    bound = detail.run.execution_limits
    limits = bound.model_dump(mode="json") if bound is not None else None

    timeline = build_run_timeline(
        steps,
        events,
        run_status=detail.run.status.value,
        campaign_id=campaign_id,
        lineage=lineage,
        limits=limits,
        history_stats=history_stats,
        include_outputs=include_outputs,
        include_attempt_details=include_attempt_details,
    )
    timeline["fleet_run_id"] = detail.run.fleet_run_id
    timeline.update(recorded_application(tape))
    timeline["terminal"] = detail.run.status.terminal
    timeline["outcome"] = detail.outcome.value
    timeline["game_tape_status"] = tape.status.value
    summary = tape.summary
    timeline["summary"] = {
        "fleet_run_id": detail.run.fleet_run_id,
        "status": detail.run.status.value,
        "outcome": detail.outcome.value,
        "duration_seconds": timeline["duration_seconds"],
        "passed": summary.passed_steps,
        "failed": summary.failed_steps,
        "other": summary.planned_steps - summary.passed_steps - summary.failed_steps,
        "steps": summary.planned_steps,
    }
    return timeline
