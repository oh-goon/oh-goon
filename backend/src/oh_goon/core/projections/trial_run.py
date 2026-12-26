"""Privacy-bounded trial observations from a single immutable Run read cut."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.game_tape_run_facts import plan_source_label, step_source_map
from oh_goon.core.game_tape_step_projection import project_steps
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedBuiltinAgentWorkload,
    ResolvedCommandStep,
    ResolvedNativeAgentWorkload,
    ResolvedProviderAgentWorkload,
)
from oh_goon.core.models.fleet_plan_evidence import (
    PlanStepAttemptEvidence,
    PlanStepCancellationEvidence,
)
from oh_goon.core.models.game_tape import GameTapeStepExecution
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_events import (
    ProcessStateUnknownEvent,
    StepCancelledEvent,
    StepFailedEvent,
    StepSkippedEvent,
    StepStartedEvent,
    StepSucceededEvent,
)
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.projections.agent_controls import native_agent_control_mode


def reference(value: str) -> str:
    """Bind the exact opaque UTF-8 bytes without publishing the identifier."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _reference(value: str | None) -> str | None:
    return reference(value) if value is not None else None


def _digest(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"[a-f0-9]{64}", value):
        raise FleetPlanInvalid("Trial evidence contains an invalid digest")
    return value


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise FleetPlanInvalid("Trial evidence requires timezone-aware timestamps")
    return value.astimezone(UTC).isoformat()


def _attempt(item: PlanStepAttemptEvidence | PlanStepCancellationEvidence) -> dict[str, object]:
    completed = item if isinstance(item, PlanStepAttemptEvidence) else None
    supervisor = item.supervisor
    usage = item.model_usage
    # Keep telemetry coverage without exposing producer strings or adding up
    # request counts and cumulative native-thread snapshots as if equivalent.
    return {
        "attempt": completed.attempt if completed else None,
        "cancelled": isinstance(item, PlanStepCancellationEvidence),
        "physical_sha256": _reference(item.physical_execution_id),
        "duration_ms": item.duration_ms,
        "before_sha256": reference(completed.repository_state_before) if completed else None,
        "after_sha256": reference(completed.repository_state_after) if completed else None,
        "observed_returncode": item.observed_returncode
        if isinstance(item, PlanStepAttemptEvidence)
        else item.settlement.observed_returncode,
        "process_quiescent": supervisor.final_process_group_quiescent if supervisor else None,
        "forced_termination": supervisor.forced_termination if supervisor else None,
        "provider_failure": item.provider_failure.kind if item.provider_failure else None,
        "usage": {
            "observations": len(usage.observations),
            "truncated": usage.truncated,
            "reported": sum(row.completeness == "reported" for row in usage.observations),
        }
        if usage
        else None,
    }


def _step(
    selected: ResolvedAgentStep | ResolvedCommandStep,
    recorded: GameTapeStepExecution,
    campaign_timeout: float | None,
) -> dict[str, object]:
    agent = selected if isinstance(selected, ResolvedAgentStep) else None
    workload = agent.workload if agent else None
    native = workload.native_agent if isinstance(workload, ResolvedNativeAgentWorkload) else None
    if native is not None and native.agent not in {"codex", "pi", "opencode"}:
        raise FleetPlanInvalid("Unknown native selection in trial evidence")
    connection = (
        workload.connection
        if isinstance(workload, ResolvedProviderAgentWorkload)
        else (native.connection if native else None)
    )
    model = connection.selection.model if connection else None
    if native and (codex := native.profile.codex_service or native.profile.codex_login):
        model = codex.model
    elif isinstance(workload, ResolvedBuiltinAgentWorkload):
        model = workload.model
    profile_timeout = native.profile.timeout_seconds if native else None
    # This is the configured ceiling. A remaining absolute deadline can
    # shorten a launch. A provider request timeout covers just that request.
    caps = (selected.timeout_seconds, campaign_timeout, profile_timeout)
    claims = recorded.native_agent_observations
    attempts = [_attempt(item) for item in recorded.attempts]
    if recorded.cancellation is not None:
        attempts.append(_attempt(recorded.cancellation))
    return {
        "step_sha256": reference(selected.step_id),
        "kind": "agent" if agent else "command",
        "status": recorded.status.value,
        "started_at": _timestamp(recorded.started_at),
        "finished_at": _timestamp(recorded.finished_at),
        "settlement": {
            "outcome": recorded.settlement.outcome,
            "cleanup": recorded.settlement.cleanup,
            "reason": recorded.settlement.reason,
        },
        "native_agent": native.agent if native else None,
        "native_mode": native_agent_control_mode(native) if native else None,
        "headless": not native.interactive if native else None,
        "task_sha256": _digest(agent.task_sha256) if agent else None,
        "delivery_sha256": _digest(agent.delivery_sha256) if agent else None,
        "handoff_sha256": reference(agent.handoff_identity) if agent else None,
        "implementation_sha256": _digest(native.executable_sha256) if native else None,
        "profile_sha256": reference(native.profile_name) if native else None,
        "inference_profile_sha256": reference(connection.profile) if connection else None,
        "provider_sha256": reference(connection.provider_name) if connection else None,
        "model_sha256": _reference(model),
        "step_timeout_seconds": selected.timeout_seconds,
        "profile_timeout_seconds": profile_timeout,
        "effective_timeout_seconds": min((cap for cap in caps if cap is not None), default=None),
        "request_timeout_seconds": connection.provider.timeout_seconds if connection else None,
        "context_events": sum(event.kind == "context" for claim in claims for event in claim.events)
        if claims
        else None,
        "omitted_observations": sum(claim.omitted_observations for claim in claims)
        if claims
        else None,
        "attempts": attempts,
        "omitted_attempts": 0,
    }


def _recorded_steps(
    detail: FleetRunDetail, target: FleetPlanTarget
) -> tuple[GameTapeStepExecution, ...]:
    """Reject ambiguous data before Game Tape groups operations and Steps by identity."""
    run = detail.run
    repository = run.targets[0]
    positions = {
        step.step_id: (index, step.kind) for index, step in enumerate(target.plan.steps, 1)
    }
    if len(positions) != len(target.plan.steps) or len(detail.operations) > 1:
        raise FleetPlanInvalid("Ambiguous trial operation or Step membership")
    if len(detail.repository_admissions) != 1 or (
        detail.repository_admissions[0].repository_id != repository.repository_id
        or detail.repository_admissions[0].plan_id != target.plan.plan_id
    ):
        raise FleetPlanInvalid("Trial repository admission does not match the Run")
    operation = detail.operations[0] if detail.operations else None
    evidence = operation.evidence if operation else None
    results = evidence.plan.steps if isinstance(evidence, FleetPlanOperationEvidence) else ()
    if operation is not None:
        if (
            operation.provenance.fleet_run_id != run.fleet_run_id
            or operation.repository != repository
            or operation.target != target
        ):
            raise FleetPlanInvalid("Trial operation does not match the Run")
    physical_ids: set[str] = set()
    if isinstance(evidence, FleetPlanOperationEvidence):
        if evidence.plan.plan_id != target.plan.plan_id:
            raise FleetPlanInvalid("Trial execution does not match the Plan")
        previous = 0
        for result in results:
            order, kind = positions.get(result.step_id, (0, ""))
            if order <= previous or result.kind != kind:
                raise FleetPlanInvalid("Trial Step does not match original membership")
            previous = order
            for index, attempt in enumerate(result.attempts, start=1):
                if attempt.attempt != index:
                    raise FleetPlanInvalid("Incomplete or ambiguous trial attempt membership")
                physical = attempt.physical_execution_id
                if physical is not None:
                    if physical in physical_ids:
                        raise FleetPlanInvalid("Ambiguous trial physical execution")
                    physical_ids.add(physical)
    # Game Tape groups events by Step. Do not mix observations from separate
    # operations or accept a lifecycle position that differs from the Plan.
    reported = {result.step_id for result in results}
    operation_id = operation.provenance.operation_id if operation else None
    for event in detail.lifecycle_events:
        if (
            not isinstance(
                event,
                (
                    StepStartedEvent,
                    StepSucceededEvent,
                    StepFailedEvent,
                    StepSkippedEvent,
                    StepCancelledEvent,
                    ProcessStateUnknownEvent,
                ),
            )
            or event.step_id is None
        ):
            continue
        if operation_id is None:
            operation_id = event.operation_id
        if (
            event.fleet_run_id != run.fleet_run_id
            or event.repository_id != repository.repository_id
            or event.operation_id != operation_id
            or event.step_id not in positions
            or positions[event.step_id][0] != event.step_order
        ):
            raise FleetPlanInvalid("Trial lifecycle does not match the original Step")
        if isinstance(event, StepCancelledEvent):
            if event.step_id in reported or (
                event.cancellation and event.cancellation.physical_execution_id in physical_ids
            ):
                raise FleetPlanInvalid("Trial cancellation conflicts with recorded evidence")
            reported.add(event.step_id)
            if event.cancellation and event.cancellation.physical_execution_id:
                physical_ids.add(event.cancellation.physical_execution_id)
    return project_steps(
        run.fleet_run_id,
        repository.repository_id,
        target.plan.steps,
        results,
        step_sources=step_source_map(target.plan),
        source_label=plan_source_label(target),
        terminal=run.status.terminal,
        operation_reason_code=str(operation.outcome.reason_code) if operation else None,
        lifecycle_events=detail.lifecycle_events,
    )


def project_trial_run(detail: FleetRunDetail) -> dict[str, object]:
    """Project every admitted Step (at most 50) and its bounded original attempts."""
    run = detail.run
    target = run.target
    if not isinstance(target, FleetPlanTarget) or len(run.targets) != 1:
        raise FleetPlanInvalid("Trial evidence requires one Fleet Plan repository")
    observed = _recorded_steps(detail, target)
    context = target.agent_repair
    limits = context.limits if context else None
    campaign_timeout = limits.step_timeout_seconds if limits else None
    source = detail.repository_admissions[0].source_authority
    steps = []
    for selected, recorded in zip(target.plan.steps, observed, strict=True):
        if not isinstance(selected, (ResolvedAgentStep, ResolvedCommandStep)):
            raise FleetPlanInvalid("Trial evidence requires Agent and command Steps")
        steps.append(_step(selected, recorded, campaign_timeout))

    return {
        "run_sha256": reference(run.fleet_run_id),
        "execution_sha256": reference(target.identity.digest),
        "repository_sha256": reference(run.targets[0].repository_id),
        "source_sha256": _digest(source.source_snapshot.sha256),
        "subject_sha256": reference(source.subject_instance_id),
        "accepted_at": _timestamp(run.accepted_at),
        "started_at": _timestamp(getattr(run, "started_at", None)),
        "finished_at": _timestamp(getattr(run, "finished_at", None)),
        "cancel_requested_at": _timestamp(getattr(run, "cancel_requested_at", None)),
        "status": run.status.value,
        "outcome": detail.outcome.value,
        "phase": context.phase if context else None,
        "previous_run_sha256": _reference(context.previous_run_id) if context else None,
        "candidate_sha256": _reference(context.candidate_identity) if context else None,
        "scope_sha256": _reference(context.scope_identity) if context else None,
        "campaign_step_timeout_seconds": campaign_timeout,
        "deadline_at": _timestamp(limits.deadline_at) if limits else None,
        "steps": steps,
        "omitted_steps": 0,
    }
