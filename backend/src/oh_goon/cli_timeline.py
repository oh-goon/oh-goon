"""Text rendering of the common Game Tape timeline."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from oh_goon.core.projections.run_timeline import parse_timeline_time


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m{remainder:04.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h{minutes:02d}m{remainder:04.1f}s"


def _clock(ts: str) -> str:
    return parse_timeline_time(ts).strftime("%H:%M:%S.%f")[:-3]


def render_run_timeline(
    timeline: dict[str, Any],
    *,
    show_all: bool,
    events: list[dict[str, Any]],
    show_attempts: bool = False,
    observed_at: datetime | None = None,
) -> str:
    """Render the vertical timeline (Temporal-style) as text.

    For a non-terminal Run, elapsed and remaining time are measured
    against the observation instant, not the last Journal event:
    native agent steps emit no events while working, so anchoring
    to ``ended_at`` would freeze the clock. Terminal Runs render
    only recorded timestamps, so their timing is immutable.
    """
    from datetime import UTC

    active = timeline["status"] not in {"COMPLETED", "CANCELLED", "FAILED"}
    observed = observed_at or datetime.now(UTC)
    if active and timeline.get("started_at"):
        header = (
            f"Run {timeline['fleet_run_id']} — {timeline['status']} · "
            f"{format_duration((observed - parse_timeline_time(timeline['started_at'])).total_seconds())}"
        )
    elif timeline["duration_seconds"] is not None:
        header = (
            f"Run {timeline['fleet_run_id']} — {timeline['status']} · "
            f"{format_duration(timeline['duration_seconds'])}"
        )
    else:
        header = f"Run {timeline['fleet_run_id']} — {timeline['status']}"
    if timeline.get("outcome"):
        header += f" · {timeline['outcome']}"
    lines = [header]
    context: list[str] = []
    if application := timeline.get("application"):
        context.append(f"Application {application['subject']['subject_id']}")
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
    deadline = timeline.get("deadline")
    if deadline:
        remaining = (
            (
                deadline["deadline_at"]
                and (parse_timeline_time(deadline["deadline_at"]) - observed).total_seconds()
            )
            if deadline.get("deadline_at") and active
            else None
        )
        lines.append(
            f"  deadline {deadline['deadline_at']} · step timeout {deadline['step_timeout_seconds']}s"
            + (f" · remaining {format_duration(remaining)}" if remaining is not None else "")
            + f" · verification reserve {deadline['verification_reserve_seconds']}s"
            + f" · settlement reserve {deadline['settlement_reserve_seconds']}s"
            + f" · native inference timeout {deadline['native_inference_timeout']}"
            + f" · provider progress {deadline['provider_progress']}"
        )
    latest = timeline.get("latest_event")
    if latest:
        lines.append(
            f"  latest event #{latest['sequence']} {latest['event_type']} at {latest['generated_at']}"
            + (f" ({latest['step_id']})" if latest.get("step_id") else "")
        )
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
        if timeline.get("windowed"):
            lines.append(
                f"  (recent window only — {timeline['event_count']} events observed; "
                "full history: runs timeline --all without --follow)"
            )
        return "\n".join(lines)
    for step in timeline["steps"]:
        parallel = f"  ∥ {', '.join(step['parallel_with'])}" if step["parallel_with"] else ""
        if step["duration_seconds"] is not None:
            duration = format_duration(step["duration_seconds"])
        elif step["started_at"] and (active or timeline["ended_at"]):
            end_ref = observed if active else parse_timeline_time(timeline["ended_at"])
            elapsed = (end_ref - parse_timeline_time(step["started_at"])).total_seconds()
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
        if step.get("wait_seconds") is not None:
            extras += f" · waited {format_duration(step['wait_seconds'])}"
        label = (
            f"{step['repository_name']}/{step['step_id']}"
            if step.get("repository_name")
            else step["step_id"]
        )
        lines.append(
            f"  {started}  ▶ {label:<22} {step['status']:<10} {duration:<10} "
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
