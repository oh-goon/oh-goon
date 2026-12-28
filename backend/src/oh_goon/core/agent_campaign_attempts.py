"""Shared physical attempt and operation checks for phased repair decisions."""

from __future__ import annotations

from oh_goon.core.agent_review_plan import retry_safe_agent_step
from oh_goon.core.fleet_plan_retry import retry_decision
from oh_goon.core.models.fleet_plan import ResolvedPlanStep
from oh_goon.core.models.fleet_plan_evidence import (
    FailedPlanStepTeardownEvidence,
    PlanStepAttemptEvidence,
    PlanStepExecution,
)
from oh_goon.core.models.fleet_plan_retry import ScheduledPlanRetryDecisionEvidence
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget


def plan_steps(detail: FleetRunDetail) -> tuple[PlanStepExecution, ...] | None:
    target = detail.run.target
    if (
        not isinstance(target, FleetPlanTarget)
        or detail.run.status.value != "COMPLETED"
        or len(detail.operations) != 1
    ):
        return None
    operation = detail.operations[0]
    evidence = operation.evidence
    if (
        operation.resource_settlement == "UNRESOLVED"
        or not isinstance(evidence, FleetPlanOperationEvidence)
        or evidence.plan is None
        or evidence.plan.plan_id != target.plan.plan_id
        or tuple((step.step_id, step.kind) for step in evidence.plan.steps)
        != tuple((step.step_id, step.kind) for step in target.plan.steps)
    ):
        return None
    return evidence.plan.steps


def retryable_agent_attempt(selected: ResolvedPlanStep, attempt: PlanStepAttemptEvidence) -> bool:
    """Only a typed, transient cause and positive physical proof permit another request."""
    if not retry_safe_agent_step(selected):
        return False
    if (
        not attempt.physical_execution_id
        or attempt.supervisor is None
        or not attempt.supervisor.final_process_group_quiescent
        or attempt.repository_state_after != attempt.repository_state_before
    ):
        return False
    isolation = attempt.standard_isolation
    if (
        isolation is None
        or isolation.filesystem_cleanup != "verified"
        or not isolation.workspace_read_only
        or isolation.scoped_write_roots
    ):
        return False
    failure = attempt.provider_failure
    if failure is not None:
        return (
            failure.kind == "pre_send_unavailable"
            and attempt.supervisor.cleanup_reason == "none"
            and failure.tool_effects != "reported"
        )
    if attempt.failure_kind in ("native_retry_loop", "native_stalled"):
        return attempt.supervisor.cleanup_reason == "cancel"
    return (
        attempt.failure_kind == "native_interrupted" and attempt.supervisor.cleanup_reason == "none"
    )


def authorized_attempts(selected: ResolvedPlanStep, step: PlanStepExecution) -> bool:
    """Check prior retries against the frozen policy again at campaign readback."""
    if len(step.attempts) <= 1:
        return not step.attempts or (
            step.attempts[0].attempt == 1
            and not isinstance(step.attempts[0].retry, ScheduledPlanRetryDecisionEvidence)
        )
    if len(step.attempts) > selected.retry.max_attempts:
        return False
    ids = {a.physical_execution_id for a in step.attempts}
    if not all(ids) or len(ids) != len(step.attempts):
        return False
    for number, attempt in enumerate(step.attempts[:-1], 1):
        if (
            attempt.attempt != number
            or not retryable_agent_attempt(selected, attempt)
            or not isinstance(attempt.retry, ScheduledPlanRetryDecisionEvidence)
            or attempt.retry
            != retry_decision(selected.retry, attempt_number=number, exit_code=attempt.returncode)
        ):
            return False
    last = step.attempts[-1]
    return (
        last.attempt == len(step.attempts)
        and not isinstance(last.retry, ScheduledPlanRetryDecisionEvidence)
        and last.standard_isolation is not None
        and last.standard_isolation.filesystem_cleanup == "verified"
        and last.standard_isolation.workspace_read_only
        and not last.standard_isolation.scoped_write_roots
        and all(
            a.repository_state_before == step.repository_state_before == a.repository_state_after
            for a in step.attempts
        )
    )


def settled_attempt(step: PlanStepExecution, *, selected: ResolvedPlanStep | None = None) -> bool:
    """A natural terminal exit, preceded only by independently authorized retries."""
    if len(step.attempts) > 1 and (selected is None or not authorized_attempts(selected, step)):
        return False
    if (
        step.status not in {"COMPLETED", "FAILED"}
        or step.settlement.cleanup != "VERIFIED"
        or isinstance(step.teardown, FailedPlanStepTeardownEvidence)
        or not step.attempts
    ):
        return False
    last = step.attempts[-1]
    supervisor = last.supervisor
    if (
        last.attempt != len(step.attempts)
        or supervisor is None
        or supervisor.final_process_group_quiescent is not True
        or supervisor.forced_termination is not False
        or supervisor.cleanup_reason != "none"
        or supervisor.process_group_cleanup_requested
        or (
            last.standard_isolation is not None
            and last.standard_isolation.filesystem_cleanup != "verified"
        )
    ):
        return False
    return (
        step.settlement.observed_returncode
        == last.observed_returncode
        == last.returncode
        == getattr(step, "returncode", None)
    )
