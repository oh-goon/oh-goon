"""Passive campaign authority preview over one Journal cut and its original Runs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal

from oh_goon.core.agent_goal_progress import goal_stalled
from oh_goon.core.agent_goal_settlement import goal_history_error
from oh_goon.core.agent_provider_failover import native_review_refusal
from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.models.agent_campaign_control import AgentCampaignOperator
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentRepairStopReason,
)
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedNativeAgentWorkload,
    ResolvedProviderAgentWorkload,
)
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.time import utc_now

_Interval = tuple[datetime, datetime]


def _duration(intervals: list[_Interval]) -> float:
    """Union of observed intervals. For example a pause may overlap backoff."""
    total = 0.0
    previous = None
    for start, end in sorted(intervals):
        if previous is not None:
            start = max(start, previous)
        if end > start:
            total += (end - start).total_seconds()
            previous = end
    return total


def _timing(
    campaign: AgentCampaignReadback, details: Sequence[FleetRunDetail], end: datetime | None
) -> tuple[float | None, float | None, float | None, float | None]:
    intent = campaign.intent
    if intent is None or end is None:
        return None, None, None, None
    start = intent.deadline_at - timedelta(seconds=intent.budget.timeout_seconds)
    if start > end:
        return None, None, None, None
    elapsed = (end - start).total_seconds()
    active: list[_Interval] = []
    waiting: list[_Interval] = []
    finishes: dict[str, datetime] = {}
    previous = start
    for detail in details:
        run = detail.run
        finished = getattr(run, "finished_at", end)
        began = getattr(run, "started_at", None)
        if not previous <= run.accepted_at <= (began or finished) <= finished <= end:
            return elapsed, None, None, elapsed
        previous = finished
        if run.status.terminal:
            finishes[run.fleet_run_id] = finished
        if began is not None:
            waiting.append((run.accepted_at, began))
            active.append((began, finished))
        elif run.status.value == "QUEUED":
            waiting.append((run.accepted_at, finished))
    paused = None
    for control in campaign.controls:
        if control.action == "pause":
            paused = max(start, control.recorded_at)
        elif paused is not None:
            waiting.append((paused, min(end, control.recorded_at)))
            paused = None
    if paused is not None:
        waiting.append((paused, end))
    for row in campaign.records:
        if isinstance(row.fact, AgentCampaignDecision) and (switch := row.fact.provider_switch):
            if switch.fleet_run_id in finishes:
                waiting.append((finishes[switch.fleet_run_id], min(switch.not_before, end)))
    # An admitted Run continues during a pause. Count that overlap as active.
    busy = _duration(active)
    accounted = _duration(active + waiting)
    return elapsed, busy, max(0.0, accounted - busy), max(0.0, elapsed - accounted)


def _provider(step: ResolvedAgentStep) -> str | None:
    workload = step.workload
    if isinstance(workload, ResolvedProviderAgentWorkload):
        connection = workload.connection
    elif isinstance(workload, ResolvedNativeAgentWorkload):
        native = workload.native_agent
        if native.connection is None:
            return native.profile.native_model or native.agent
        connection = native.connection
    else:
        return None
    return redact_diagnostic_text(f"{connection.provider_name}:{connection.profile}")[:144]


def _cleanup(
    details: Sequence[FleetRunDetail],
    unresolved: bool,
) -> Literal["pending", "verified", "unresolved", "not_applicable"]:
    if unresolved:
        return "unresolved"
    if not details:
        return "not_applicable"
    for detail in details:
        if not detail.run.status.terminal:
            return "pending"
        if len(detail.operations) != 1 or detail.operations[0].resource_settlement != "SETTLED":
            return "unresolved"
        evidence = detail.operations[0].evidence
        if (
            not isinstance(evidence, FleetPlanOperationEvidence)
            or not evidence.plan
            or not evidence.plan.steps
        ):
            return "unresolved"
    return "verified"


def campaign_operator(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    *,
    final_candidate: str | None,
    cleanup_unresolved: bool,
    now: datetime | None = None,
) -> AgentCampaignOperator:
    intent = campaign.intent
    assert intent is not None
    now = now or utc_now()
    terminal = campaign.terminal_decision
    control = campaign.controls[-1] if campaign.controls else None
    active_run = next(
        (d.run.fleet_run_id for d in reversed(details) if not d.run.status.terminal), None
    )
    decisions = [r.fact for r in campaign.records if isinstance(r.fact, AgentCampaignDecision)]
    switches = [d.provider_switch for d in decisions if d.provider_switch]
    refusal = native_review_refusal(details[-1]) if details else None
    retry_at = refusal["not_before"] if refusal else None
    if not terminal and switches and isinstance(campaign.records[-1].fact, AgentCampaignDecision):
        retry_at = switches[-1].not_before
    progress = [d.goal_progress for d in decisions if d.goal_progress]
    # A proposal, a restored pass or a stale measurement never becomes a
    # verified milestone. Replay the original check evidence before naming it.
    history_error = goal_history_error(campaign, details) if intent.goal or progress else None
    gain = next(
        (
            g
            for g in reversed(progress)
            if g.gained and not g.stalled_attempts and not history_error
        ),
        None,
    )
    summary = intent.goal_summary
    digest = intent.goal.objective_sha256 if intent.goal else intent.goal_sha256
    current_provider = None
    for detail in reversed(details):
        target = detail.run.target
        if not isinstance(target, FleetPlanTarget):
            continue
        agent = next((s for s in target.plan.steps if isinstance(s, ResolvedAgentStep)), None)
        if agent is None:
            continue
        current_provider = _provider(agent)
        if summary is None:
            goal = next(
                (g for g in detail.feedback.goals if g.sha256 == digest or not digest), None
            )
            if goal is not None:
                summary = goal.summary
                digest = goal.sha256
        break
    if len(switches) < len(intent.provider_labels):
        latest = campaign.records[-1].fact
        if (
            not current_provider
            or not switches
            or (isinstance(latest, AgentCampaignDecision) and latest.provider_switch)
        ):
            current_provider = intent.provider_labels[len(switches)]
    confirmed_cancel = control is not None and control.action == "cancel"
    paused = control is not None and control.action == "pause"
    closed = terminal is not None or (confirmed_cancel and not active_run)
    end: datetime | None = now
    if closed:
        end = max(
            (
                at
                for at in (
                    getattr(details[-1].run, "finished_at", None) if details else None,
                    control.recorded_at if control else None,
                    terminal.recorded_at if terminal else None,
                )
                if at is not None
            ),
            default=None,
        )
    elapsed, busy, waiting, unknown = _timing(campaign, details, end)
    remaining = max(0, intent.maximum_runs - len(campaign.phases))
    seconds = max(0.0, (intent.deadline_at - end).total_seconds()) if end else 0.0
    expired = (
        not remaining
        or not seconds
        or bool(intent.goal and progress and goal_stalled(intent.goal, progress[-1], now))
    )
    cleanup = _cleanup(
        details, cleanup_unresolved or bool(terminal and terminal.unresolved_run_ids)
    )
    actions = campaign.control_actions
    if expired or cleanup == "unresolved" or history_error:
        actions = tuple(a for a in actions if a == "cancel")
    elif active_run:
        actions = tuple(a for a in actions if a != "resume")
    state: Literal["running", "paused", "cancel_requested", "stopped", "unavailable", "disabled"]
    if terminal:
        state = "stopped"
    elif confirmed_cancel:
        state = "cancel_requested"
    elif campaign.supervision_stop_revision is not None:
        state = "disabled"
    elif not campaign.complete or campaign.controller_revision is None:
        state = "unavailable"
    elif paused:
        state = "paused"
    else:
        state = "running"
    if cleanup == "unresolved" or state == "unavailable" or history_error:
        next_action = "inspect_original_runs"
    elif campaign.review_successor_id:
        next_action = "inspect_review_successor"
    elif active_run:
        next_action = "await_cleanup" if confirmed_cancel else "await_current_run"
    elif (
        terminal
        and retry_at
        and retry_at > now
        and terminal.stop_reason == AgentRepairStopReason.REVIEW_INCOMPLETE
    ):
        next_action = "wait_for_retry"
    elif terminal:
        next_action = (
            "review_operator_question"
            if terminal.stop_reason is AgentRepairStopReason.DECISION_REQUIRED
            else "review_history"
        )
    elif state == "disabled":
        next_action = "inspect_original_runs"
    elif confirmed_cancel:
        next_action = "review_history"
    elif expired:
        next_action = "review_limits"
    elif paused:
        next_action = "resume_after_revalidation" if "resume" in actions else "review_limits"
    elif switches and switches[-1].not_before > now:
        next_action = "wait_for_retry"
    else:
        next_action = "await_controller"
    return AgentCampaignOperator(
        revision=campaign.operator_revision,
        authority_token=campaign.operator_token if actions else None,
        state=state,
        allowed_actions=actions,
        next_safe_action=next_action,
        goal_summary=redact_diagnostic_text(summary)[:256] if summary else None,
        goal_sha256=digest,
        active_run_id=active_run,
        last_milestone=", ".join(gain.gained) if gain else None,
        last_gain_age_seconds=max(0.0, (end - gain.last_gain_at).total_seconds())
        if gain and end
        else None,
        remaining_runs=remaining,
        remaining_seconds=seconds,
        current_provider=current_provider,
        review_successor_id=campaign.review_successor_id,
        retry_not_before=retry_at,
        switch_reason=switches[-1].failure.kind
        if switches
        else intent.review_reuse.switch.failure.kind
        if intent.review_reuse
        else None,
        final_candidate=final_candidate,
        elapsed_seconds=elapsed,
        active_seconds=busy,
        waiting_seconds=waiting,
        unknown_seconds=unknown,
        cleanup=cleanup,
        controls=campaign.controls,
    )
