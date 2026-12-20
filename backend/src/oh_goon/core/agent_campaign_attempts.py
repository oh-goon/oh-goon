"""Shared physical attempt and operation checks for phased repair decisions."""

from __future__ import annotations

from oh_goon.core.models.fleet_plan_evidence import (
    FailedPlanStepTeardownEvidence,
    PlanStepExecution,
)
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


def settled_attempt(step: PlanStepExecution) -> bool:
    if (
        step.status not in {"COMPLETED", "FAILED"}
        or step.settlement.cleanup != "VERIFIED"
        or isinstance(step.teardown, FailedPlanStepTeardownEvidence)
        or len(step.attempts) != 1
    ):
        return False
    attempt = step.attempts[0]
    supervisor = attempt.supervisor
    return (
        attempt.attempt == 1
        and supervisor is not None
        and supervisor.final_process_group_quiescent is True
        and supervisor.forced_termination is False
        and supervisor.cleanup_reason == "none"
        and not supervisor.process_group_cleanup_requested
        and (
            attempt.standard_isolation is None
            or attempt.standard_isolation.filesystem_cleanup == "verified"
        )
        and step.settlement.observed_returncode
        == attempt.observed_returncode
        == attempt.returncode
        == getattr(step, "returncode", None)
    )
