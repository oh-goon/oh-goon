"""Measure milestone progress exclusively from the original independent check Runs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from oh_goon.core.agent_campaign_attempts import plan_steps, settled_attempt
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import (
    AgentGoalIntent,
    AgentGoalProgress,
    AgentGoalProposal,
    goal_check,
)
from oh_goon.core.models.agent_review import AgentReviewRecord
from oh_goon.core.models.fleet_plan import ResolvedCommandStep
from oh_goon.core.models.run import CompletedFleetRun, FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget


def goal_stalled(goal: AgentGoalIntent, progress: AgentGoalProgress, now: datetime) -> bool:
    return (
        progress.stalled_attempts >= goal.policy.max_stalled_attempts
        or (now - progress.last_gain_at).total_seconds() >= goal.policy.max_seconds_without_progress
    )


def measured_progress(
    goal: AgentGoalIntent, previous: AgentGoalProgress | None, detail: FleetRunDetail
) -> AgentGoalProgress:
    from oh_goon.core.agent_campaign_settlement import regression_recovery

    run = detail.run
    target = run.target
    steps = plan_steps(detail)
    if (
        not isinstance(run, CompletedFleetRun)
        or not isinstance(target, FleetPlanTarget)
        or target.agent_repair is None
        or target.agent_repair.phase != "regression"
        or not target.agent_repair.candidate_identity
        or not target.agent_repair.scope_identity
        or (previous is None) != (target.agent_repair.attempt == 1)
        or len(target.plan.steps) != len(goal.regression)
        or any(
            not isinstance(step, ResolvedCommandStep) or goal_check(step) != check
            for step, check in zip(target.plan.steps, goal.regression, strict=True)
        )
        or not steps
        or detail.operations[0].resource_settlement != "SETTLED"
        or detail.operations[0].target != target
        or detail.operations[0].provenance.fleet_run_id != run.fleet_run_id
        or any(
            not settled_attempt(step) or not step.attempts[0].physical_execution_id
            for step in steps
        )
    ):
        raise FleetPlanInvalid("Incomplete or changed goal measurement")
    passed = tuple(
        step.step_id
        for step in steps
        if (
            step.status == "COMPLETED"
            and step.settlement.outcome == "SUCCESS"
            and step.settlement.reason == "ACCEPTED_EXIT"
            and step.settlement.observed_returncode == 0
        )
    )
    unmet = tuple(check.step_id for check in goal.regression if check.step_id not in passed)
    if unmet:
        recovery = regression_recovery(detail)
        if recovery is None or tuple(item.step_id for item in recovery.feedback) != unmet:
            raise FleetPlanInvalid("Goal check failures lack complete native evidence")
    elif detail.outcome.value != "SUCCESS":
        raise FleetPlanInvalid("Goal check Run has no accepted outcome")

    # A recovered check is a useful delta. Only exceeding the strongest
    # previously verified set without losing a check earns more time.
    prior = previous.passed if previous else passed
    best = previous.best_passed if previous else passed
    last_gain = previous.last_gain_at if previous else run.accepted_at
    improved = (
        set(passed) > set(best)
        and set(prior) <= set(passed)
        and (run.finished_at - last_gain).total_seconds() < goal.policy.max_seconds_without_progress
    )
    return AgentGoalProgress(
        fleet_run_id=run.fleet_run_id,
        candidate_identity=target.agent_repair.candidate_identity,
        scope_identity=target.agent_repair.scope_identity,
        baseline_passed=previous.baseline_passed if previous else passed,
        passed=passed,
        unmet=unmet,
        gained=tuple(key for key in passed if key not in prior),
        regressed=tuple(key for key in prior if key not in passed),
        best_passed=passed if improved else best,
        last_gain_at=run.finished_at if improved else last_gain,
        stalled_attempts=0 if improved or previous is None else previous.stalled_attempts + 1,
    )


def require_goal_proposal(
    reviews: tuple[AgentReviewRecord, ...], progress: AgentGoalProgress
) -> AgentGoalProposal:
    proposal = reviews[0].goal_proposal if reviews else None
    if proposal is None or any(item.goal_proposal is not None for item in reviews[1:]):
        raise FleetPlanInvalid("Only the designated goal reviewer must propose a milestone")
    if proposal.action == "repair":
        if (
            reviews[0].verdict != "FINDING"
            or any(r.verdict not in {"FINDING", "CLEAN"} for r in reviews)
            or not set(proposal.check_ids) <= set(progress.unmet)
        ):
            raise FleetPlanInvalid(
                "Select a repair for a measured unmet check and a current finding"
            )
    elif proposal.action == "verify":
        if progress.unmet or any(r.verdict != "CLEAN" for r in reviews):
            raise FleetPlanInvalid(
                "Resolve outstanding checks and review findings before verification"
            )
    elif reviews[0].verdict != "INSUFFICIENT_EVIDENCE":
        raise FleetPlanInvalid("A decision request requires an incomplete review")
    return proposal


def goal_context(
    goal: AgentGoalIntent, progress: AgentGoalProgress, proposal: AgentGoalProposal | None
) -> dict[str, Any]:
    """The task is delivered separately. No proposal can supply new authority."""
    return {
        **progress.model_dump(mode="json"),
        "objective_sha256": goal.objective_sha256,
        "planner_step_id": goal.review_step_ids[0],
        "max_stalled_attempts": goal.policy.max_stalled_attempts,
        "max_seconds_without_progress": goal.policy.max_seconds_without_progress,
        "prior_proposal": proposal.model_dump(mode="json") if proposal is not None else None,
    }
