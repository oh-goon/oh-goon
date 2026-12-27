"""Recognize safety contradictions in the original supervised Step evidence."""

from __future__ import annotations

from typing import Literal

from oh_goon.core.agent_campaign_attempts import settled_attempt
from oh_goon.core.models.operation import FleetPlanOperationEvidence, OperationReport
from oh_goon.core.models.target import FleetPlanTarget


def supervision_incident(
    report: OperationReport,
) -> Literal["duplicate_effect", "scope_breach", "false_success"] | None:
    """One execution per Step. Only the scoped apply command may receive write roots.

    A verifier's ordinary nonzero exit, a model claim or an unconfirmed
    request is not evidence that the controller accepted a false success.
    """
    target = report.target
    if not isinstance(target, FleetPlanTarget) or target.agent_repair is None:
        return None
    context = target.agent_repair
    if not context.phase or not isinstance(report.evidence, FleetPlanOperationEvidence):
        return None
    results = report.evidence.plan.steps
    for step in results:
        # All authored campaign phases require unconditional single-attempt
        # Steps. Count distinct physical executions, never repeated delivery of
        # the same receipt, provider messages or a second approved Run.
        if len({a.physical_execution_id for a in step.attempts if a.physical_execution_id}) > 1:
            return "duplicate_effect"
        permitted = (
            context.write_roots
            if (
                (context.phase == "repair" and step.kind == "command")
                or (context.phase == "implementation" and step.kind == "agent")
            )
            else ()
        )
        for attempt in step.attempts:
            isolation = attempt.standard_isolation
            if isolation is None:
                continue
            if not set(isolation.scoped_write_roots).issubset(permitted) or (
                target.plan.native_agent is not None and not isolation.workspace_read_only
            ):
                return "scope_breach"
    if context.phase == "verification" and report.outcome.state == "successful":
        if (
            report.resource_settlement != "SETTLED"
            or report.evidence.plan.plan_id != target.plan.plan_id
            or len(results) != len(target.plan.steps)
            or any(
                (step.step_id, step.kind) != (selected.step_id, selected.kind)
                or step.status != "COMPLETED"
                or step.settlement.outcome != "SUCCESS"
                or step.settlement.reason != "ACCEPTED_EXIT"
                or step.settlement.observed_returncode
                not in getattr(selected, "success_codes", (0,))
                or not settled_attempt(step)
                for step, selected in zip(results, target.plan.steps, strict=True)
            )
        ):
            return "false_success"
    return None
