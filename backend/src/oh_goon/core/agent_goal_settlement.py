"""Reconcile goal decisions and proposed admissions against original Fleet evidence."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from oh_goon.core.agent_campaign_attempts import settled_attempt
from oh_goon.core.agent_goal_progress import (
    goal_context,
    goal_stalled,
    measured_progress,
    require_goal_proposal,
)
from oh_goon.core.agent_provider_failover import minimum_phase_runs, provider_switch_error
from oh_goon.core.agent_review_plan import agent_phase_role
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import (
    AgentGoalIntent,
    AgentGoalProgress,
    AgentGoalProposal,
    goal_check,
)
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignPhase,
    AgentCampaignReadback,
)
from oh_goon.core.models.agent_repair import AgentRepairStopReason as Stop
from oh_goon.core.models.agent_review import (
    AgentAdjudicationRecord,
    AgentReviewRecord,
    decode_agent_record,
)
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan import ResolvedAgentStep, ResolvedCommandStep
from oh_goon.core.models.run import CompletedFleetRun, FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget


def _members(goal: AgentGoalIntent, phase: str) -> tuple[str, ...]:
    if phase == "regression":
        return tuple(check.step_id for check in goal.regression)
    if phase == "verification":
        return tuple(check.step_id for check in goal.verification)
    return {
        "review": goal.review_step_ids,
        "adjudicate": goal.adjudicate_step_ids,
        "repair": goal.repair_step_ids,
    }.get(phase, ())


def _require_goal_target(
    intent: AgentCampaignIntent,
    target: FleetPlanTarget,
    previous: AgentCampaignDecision | None,
    review_pass: int,
    progress: AgentGoalProgress | None,
    proposal: AgentGoalProposal | None,
) -> None:
    goal = intent.goal
    assert goal is not None
    context = target.agent_repair
    phase = intent.initial_phase if previous is None else previous.next_phase
    steps = target.plan.steps
    if context is None or context.phase is None or not phase:
        raise FleetPlanInvalid("Missing goal phase admission")
    if (
        phase != context.phase
        or context.repair_id != intent.campaign_id
        or context.original_execution_digest != intent.original_execution_digest
        or context.max_attempts != intent.maximum_runs
        or context.limits.deadline_at != intent.deadline_at
        or context.limits.step_timeout_seconds != intent.budget.step_timeout_seconds
        or context.write_roots != intent.write_roots
        or context.review_pass != review_pass
        or review_pass > intent.budget.max_attempts
        or context.candidate_identity != (previous or intent).candidate_identity
        or context.scope_identity != (previous or intent).scope_identity
        or tuple(step.step_id for step in steps) != _members(goal, phase)
    ):
        raise FleetPlanInvalid("Goal phase changed the admitted membership, candidate or limits")
    if phase != "regression" and (
        progress is None
        or progress.candidate_identity != context.candidate_identity
        or progress.scope_identity != context.scope_identity
        or (phase == "verification" and progress.unmet)
    ):
        raise FleetPlanInvalid("Goal phase lacks a current candidate measurement")
    if phase in {"regression", "verification"}:
        expected = goal.regression if phase == "regression" else goal.verification
        if tuple(goal_check(s) for s in steps if isinstance(s, ResolvedCommandStep)) != expected:
            raise FleetPlanInvalid("Goal check differs from its original command or order")
        return
    assert progress is not None
    role = {"review": "review", "adjudicate": "adjudication", "repair": "proposal"}[phase]
    if phase == "repair":
        if not isinstance(steps[-1], ResolvedCommandStep):
            raise FleetPlanInvalid("Goal repair requires its independently admitted apply Step")
        steps = steps[:-1]
    expected_context = goal_context(goal, progress, proposal)
    membership = context.observation(
        maximum_review_passes=intent.budget.max_attempts,
        regression=_members(goal, "regression"),
        verification=_members(goal, "verification"),
    )
    for step in steps:
        if (
            not isinstance(step, ResolvedAgentStep)
            or agent_phase_role(step) != role
            or step.task_sha256 != goal.objective_sha256
        ):
            raise FleetPlanInvalid("Goal phase changed its original objective or Agent role")
        data = decode_agent_record(step.review_context or "")
        if (
            json.dumps(data.get("goal"), sort_keys=True, allow_nan=False)
            != json.dumps(expected_context, sort_keys=True, allow_nan=False)
            or json.dumps(data.get("campaign"), sort_keys=True, allow_nan=False)
            != json.dumps(membership, sort_keys=True)
            or data.get("candidate_identity") != context.candidate_identity
            or data.get("scope_identity") != context.scope_identity
            or data.get("write_roots") != list(intent.write_roots)
        ):
            raise FleetPlanInvalid("Goal Agent context differs from measured progress or proposal")


def _goal_reviews(
    detail: FleetRunDetail, target: FleetPlanTarget, goal: AgentGoalIntent
) -> tuple[AgentReviewRecord, ...]:
    from oh_goon.core.agent_campaign_settlement import completed_phase_steps

    context = target.agent_repair
    assert context is not None
    records: list[AgentReviewRecord] = []
    for step in completed_phase_steps(detail, target.plan):
        rows = [o.record for o in step.observations if isinstance(o, AgentReviewObservation)]
        if (
            len(rows) != 1
            or not isinstance(rows[0], AgentReviewRecord)
            or rows[0].reviewer != step.step_id
            or rows[0].candidate_identity != context.candidate_identity
            or rows[0].scope_identity != context.scope_identity
        ):
            raise FleetPlanInvalid("Goal review lacks exact candidate-bound reviewer evidence")
        records.append(rows[0])
    if tuple(r.reviewer for r in records) != goal.review_step_ids:
        raise FleetPlanInvalid("Goal review membership changed")
    return tuple(records)


def _require_adjudication(
    detail: FleetRunDetail, target: FleetPlanTarget, reviews: tuple[AgentReviewRecord, ...]
) -> None:
    from oh_goon.core.agent_campaign_settlement import completed_phase_steps

    context = target.agent_repair
    assert context is not None
    (step,) = completed_phase_steps(detail, target.plan)
    rows = [o.record for o in step.observations if isinstance(o, AgentReviewObservation)]
    if (
        len(rows) != 1
        or not isinstance(rows[0], AgentAdjudicationRecord)
        or rows[0].candidate_identity != context.candidate_identity
        or rows[0].scope_identity != context.scope_identity
        or not any(item.decision == "repair" for item in rows[0].dispositions)
    ):
        raise FleetPlanInvalid("Goal repair lacks a candidate-bound adjudication")
    rows[0].verify(reviews)


def _has_goal_facts(choice: AgentCampaignDecision) -> bool:
    return (
        choice.goal_progress is not None
        or choice.goal_proposal is not None
        or choice.stop_reason is Stop.DECISION_REQUIRED
    )


def goal_history_error(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    *,
    decision: AgentCampaignDecision | None = None,
    target: FleetPlanTarget | None = None,
    now: datetime | None = None,
) -> str | None:
    """Re-prove committed progress at one read cut, optionally checking one new effect."""
    intent = campaign.intent
    if intent is None or intent.goal is None:
        if (decision is not None and _has_goal_facts(decision)) or any(
            isinstance(row.fact, AgentCampaignDecision) and _has_goal_facts(row.fact)
            for row in campaign.records
        ):
            return "Goal evidence requires an originally admitted goal"
        return None
    try:
        _require_goal_history(campaign, details, intent, decision, target, now)
    except FleetPlanInvalid as exc:
        return str(exc)
    except (ValueError, TypeError, RecursionError):
        return "Invalid goal evidence"
    return None


def _require_goal_history(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    intent: AgentCampaignIntent,
    decision: AgentCampaignDecision | None,
    target: FleetPlanTarget | None,
    now: datetime | None,
) -> None:
    from oh_goon.core.agent_campaign_settlement import (
        completed_phase_steps,
        regression_phase_context_error,
        regression_recovery,
    )

    goal = intent.goal
    assert goal is not None
    if not campaign.complete or len(details) != len(campaign.phases):
        raise FleetPlanInvalid("Goal history is incomplete")
    # Apply the same model validation to a supplied historical cut as a fresh intent.
    AgentCampaignIntent.model_validate(intent.model_dump())
    records = campaign.records
    if decision is not None and not isinstance(records[-1].fact, AgentCampaignPhase):
        if campaign.terminal_decision != decision and (
            decision.stop_reason in {None, Stop.CONVERGED, Stop.TEST_PASSED}
            or _has_goal_facts(decision)
        ):
            raise FleetPlanInvalid("Goal decision lacks an undecided phase")
    previous: AgentCampaignDecision | None = None
    progress: AgentGoalProgress | None = None
    proposal: AgentGoalProposal | None = None
    reviews: tuple[AgentReviewRecord, ...] = ()
    seen = {intent.candidate_identity}
    review_pass = 1
    for index, detail in enumerate(details):
        pos = 2 * index + 1
        if pos >= len(records) or not isinstance(phase := records[pos].fact, AgentCampaignPhase):
            raise FleetPlanInvalid("Goal history lacks the expected phase linkage")
        run = detail.run
        selected = run.target
        context = phase.context
        if (
            not isinstance(selected, FleetPlanTarget)
            or selected.agent_repair != context
            or run.fleet_run_id != phase.fleet_run_id
            or phase.execution_digest != selected.execution_digest
            or phase.selected_step_ids != tuple(s.step_id for s in selected.plan.steps)
            or context.attempt != index + 1
            or context.previous_run_id != (details[index - 1].run.fleet_run_id if index else None)
            or context.campaign_revision != records[pos - 1].revision
            or phase.expected_revision != records[pos - 1].revision
            or len(run.targets) != 1
            or run.targets[0].repository_id != intent.repository_id
        ):
            raise FleetPlanInvalid("Goal history changed the admitted Run or its predecessor")
        _require_goal_target(intent, selected, previous, review_pass, progress, proposal)
        if error := regression_phase_context_error(campaign, details, selected):
            raise FleetPlanInvalid(error)
        choice = records[pos + 1].fact if pos + 1 < len(records) else decision
        if choice is None:
            if target is not None:
                raise FleetPlanInvalid("Goal phase lacks a committed advancement")
            if now is not None:
                if context.phase == "regression":
                    progress = measured_progress(goal, progress, detail)
                if now >= intent.deadline_at or (progress and goal_stalled(goal, progress, now)):
                    raise FleetPlanInvalid(
                        "Goal cannot resume after its deadline or no-progress limit"
                    )
            return
        if (
            not isinstance(choice, AgentCampaignDecision)
            or choice.expected_revision != records[pos].revision
            or choice.phase_ordinal != index + 1
            or choice.remaining_runs != intent.maximum_runs - index - 1
        ):
            raise FleetPlanInvalid("Goal decision has a stale predecessor or incorrect budget")
        advancing = choice.stop_reason in {None, Stop.CONVERGED}
        if not advancing and not _has_goal_facts(choice):
            if choice.stop_reason is Stop.TEST_PASSED or index + 1 != len(details):
                raise FleetPlanInvalid(
                    "Goal cannot continue after a stop or claim test-only success"
                )
            return
        if (
            not isinstance(run, CompletedFleetRun)
            or len(detail.operations) != 1
            or detail.operations[0].target != selected
            or detail.operations[0].provenance.fleet_run_id != run.fleet_run_id
            or detail.operations[0].repository != run.targets[0]
        ):
            raise FleetPlanInvalid("Goal progress lacks the original completed child")
        if advancing and (
            run.finished_at >= intent.deadline_at
            or (progress is not None and goal_stalled(goal, progress, run.finished_at))
        ):
            raise FleetPlanInvalid("Goal advancement exceeded the original progress deadline")
        if (
            (choice.goal_progress is not None and context.phase != "regression")
            or (choice.goal_proposal is not None and context.phase != "review")
            or (choice.stop_reason is Stop.DECISION_REQUIRED and context.phase != "review")
        ):
            raise FleetPlanInvalid("Goal decision carries evidence from the wrong phase")
        changed = context.phase == "repair" and choice.provider_switch is None
        if (
            advancing
            and not changed
            and (
                choice.candidate_identity != context.candidate_identity
                or choice.scope_identity != context.scope_identity
            )
        ):
            raise FleetPlanInvalid("Goal candidate changed outside a successful repair")
        if choice.provider_switch is not None:
            if _has_goal_facts(choice) or (
                error := provider_switch_error(campaign, detail, choice)
            ):
                raise FleetPlanInvalid("A provider switch cannot claim goal progress")
            expected = context.phase
        elif context.phase == "regression":
            progress = measured_progress(goal, progress, detail)
            if choice.goal_progress != progress:
                raise FleetPlanInvalid("Goal progress differs from the original measured checks")
            if advancing and (
                goal_stalled(goal, progress, run.finished_at)
                or choice.regression_recovery != regression_recovery(detail)
            ):
                raise FleetPlanInvalid("Goal has stalled or lacks exact regression recovery")
            expected = "verification" if index == 0 and not progress.unmet else "review"
            if index:
                review_pass += 1
        elif context.phase == "review":
            assert progress is not None
            reviews = _goal_reviews(detail, selected, goal)
            proposal = require_goal_proposal(reviews, progress)
            if choice.goal_proposal != proposal:
                raise FleetPlanInvalid("Goal decision differs from the accepted reviewer proposal")
            if proposal.action == "ask" or choice.stop_reason is Stop.DECISION_REQUIRED:
                if proposal.action != "ask" or choice.stop_reason is not Stop.DECISION_REQUIRED:
                    raise FleetPlanInvalid("A goal question must stop for a decision")
            if (
                advancing
                and proposal.action == "repair"
                and review_pass >= intent.budget.max_attempts
            ):
                raise FleetPlanInvalid("Goal repair would exceed its review pass budget")
            expected = "verification" if proposal.action == "verify" else "adjudicate"
        elif context.phase == "adjudicate":
            _require_adjudication(detail, selected, reviews)
            expected = "repair"
        elif context.phase == "repair":
            completed_phase_steps(detail, selected.plan)
            if not choice.candidate_identity or choice.candidate_identity in seen:
                raise FleetPlanInvalid("Goal repair did not produce a new candidate")
            seen.add(choice.candidate_identity)
            expected = "regression"
        else:
            verified = completed_phase_steps(detail, selected.plan)
            if detail.operations[0].resource_settlement != "SETTLED" or any(
                not settled_attempt(step)
                or not step.attempts[0].physical_execution_id
                or step.settlement.reason != "ACCEPTED_EXIT"
                or step.settlement.observed_returncode != 0
                for step in verified
            ):
                raise FleetPlanInvalid(
                    "Goal verification lacks independently settled check results"
                )
            if choice.stop_reason is not Stop.CONVERGED or index + 1 != len(details):
                raise FleetPlanInvalid("Goal completion requires final independent verification")
            return
        if not advancing:
            if index + 1 != len(details):
                raise FleetPlanInvalid("Goal cannot continue after a stop")
            return
        if (
            choice.stop_reason is not None
            or not expected
            or choice.next_phase != expected
            or choice.next_step_ids != _members(goal, expected)
            or choice.remaining_runs < minimum_phase_runs(expected)
        ):
            raise FleetPlanInvalid(
                "Goal decision changed its required next phase or verification budget"
            )
        previous = choice
    if now is not None and (
        now >= intent.deadline_at or (progress is not None and goal_stalled(goal, progress, now))
    ):
        raise FleetPlanInvalid("Goal cannot advance after its deadline or no-progress limit")
    if target is not None:
        _require_goal_target(intent, target, previous, review_pass, progress, proposal)
