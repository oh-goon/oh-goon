"""Verify an ordered provider substitution against the original campaign and Run."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from oh_goon.core.agent_campaign_attempts import plan_steps, settled_attempt
from oh_goon.core.agent_provider_routes import native_route_digest, validate_failover_connections
from oh_goon.core.agent_review_plan import (
    REVIEW_PHASE_ROLES,
    agent_phase_role,
    require_native_verification_step,
)
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import AgentConnection
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentProviderSwitch,
    NativeReviewRefusal,
    provider_connection_digest,
)
from oh_goon.core.models.fleet_observation import NativeAgentObservation
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedNativeAgentWorkload,
    ResolvedProviderAgentWorkload,
)
from oh_goon.core.models.provider_failure import matches_provider_selection
from oh_goon.core.models.run import CompletedFleetRun, FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.product_identity import stable_id

_MINIMUM_REMAINING = {"review": 2, "adjudicate": 5, "repair": 4, "regression": 3, "verification": 1}


def minimum_phase_runs(phase: str, *, implement_first: bool = False) -> int:
    """Include the selected phase and the shortest possible verified continuation."""
    if implement_first:
        return {"implementation": 3, "verification": 2, "review": 1}[phase]
    return _MINIMUM_REMAINING[phase]


def _route_index(campaign: AgentCampaignReadback, ordinal: int) -> int:
    # A historical refusal must be checked against its own prefix, including
    # when further providers have failed since this Run settled.
    return sum(
        isinstance(record.fact, AgentCampaignDecision)
        and record.fact.phase_ordinal < ordinal
        and record.fact.provider_switch is not None
        for record in campaign.records
    )


def _phase_connection(target: FleetPlanTarget) -> AgentConnection | None:
    context = target.agent_repair
    if (
        context is None
        or context.phase not in REVIEW_PHASE_ROLES
        or target.plan.native_agent is not None
    ):
        return None
    steps = target.plan.steps
    if context.phase == "repair":
        if len(steps) != 2 or not isinstance(steps[1], ResolvedCommandStep):
            return None
        steps = steps[:1]
    if context.phase == "adjudicate" and len(steps) != 1:
        return None
    connection = None
    for step in steps:
        if (
            not isinstance(step, ResolvedAgentStep)
            or not isinstance(step.workload, ResolvedProviderAgentWorkload)
            or agent_phase_role(step) != REVIEW_PHASE_ROLES[context.phase]
            or step.workload.model is not None
            or (connection is not None and step.workload.connection != connection)
        ):
            return None
        connection = step.workload.connection
    return connection


def provider_route_error(campaign: AgentCampaignReadback, target: FleetPlanTarget) -> str | None:
    """Every phase, including later rounds, must use the exact approved route."""
    intent, context = campaign.intent, target.agent_repair
    if intent is None or not intent.provider_routes:
        return None
    if context is None or context.phase is None:
        return "Provider failover requires an admitted review campaign"
    index = _route_index(campaign, context.attempt)
    if intent.implement_first and context.phase not in {"implementation", "verification", "review"}:
        return "Invalid implementation campaign phase"
    if index and intent.maximum_runs - context.attempt + 1 < minimum_phase_runs(
        context.phase, implement_first=intent.implement_first
    ):
        return "Provider replacement lacks budget for independent verification"
    native = target.plan.native_agent
    if native is not None:
        # Approval covers the read-only review occurrence only. It never
        # redirects a later proposal, adjudication or implementation.
        if context.phase != "review":
            index = 0
        try:
            if (
                index >= len(intent.provider_routes)
                or native_route_digest(native) != intent.provider_routes[index]
                or native.profile.native_model != intent.provider_labels[index]
                or any(
                    isinstance(step, ResolvedAgentStep)
                    and (
                        not isinstance(step.workload, ResolvedNativeAgentWorkload)
                        or step.workload.native_agent != native
                    )
                    for step in target.plan.steps
                )
            ):
                return "Campaign native model differs from its approved route"
        except (FleetPlanInvalid, IndexError):
            return "Campaign native model is not approved"
        if intent.review_reuse and (
            context.phase != "review"
            or native_review_digest(target) != intent.review_reuse.review_digest
        ):
            return "Resumed review differs from the original failed review"
        if context.phase not in {"regression", "verification"}:
            return None
    if context.phase in {"regression", "verification"}:
        try:
            for step in target.plan.steps:
                require_native_verification_step(context.phase, step)
        except FleetPlanInvalid as exc:
            return str(exc)
        return None
    selected = _phase_connection(target)
    if (
        selected is None
        or index >= len(intent.provider_routes)
        or provider_connection_digest(selected) != intent.provider_routes[index]
    ):
        return "Campaign Agent selection differs from the committed provider route"
    try:
        validate_failover_connections(selected, ())
    except FleetPlanInvalid:
        return "Campaign Agent provider is ineligible for failover"
    return None


def superseded_provider_failures(
    campaign: AgentCampaignReadback, details: Sequence[FleetRunDetail]
) -> frozenset[int]:
    """Recheck every physical refusal and immediate successor without rewriting either Run."""
    phases = campaign.phases
    switched: set[int] = set()
    for position, record in enumerate(campaign.records):
        decision = record.fact
        if not isinstance(decision, AgentCampaignDecision) or decision.provider_switch is None:
            continue
        index = decision.phase_ordinal - 1
        if (
            index < 0
            or index in switched
            or index + 1 >= len(phases)
            or position < 1
            or position + 1 >= len(campaign.records)
            or campaign.records[position - 1].fact != phases[index]
            or campaign.records[position + 1].fact != phases[index + 1]
            or decision.expected_revision != campaign.records[position - 1].revision
            or phases[index + 1].context.campaign_revision != record.revision
            or tuple(item.fleet_run_id for item in decision.consumed_runs)
            != tuple(phase.fleet_run_id for phase in phases[: index + 1])
        ):
            raise FleetPlanInvalid("Provider switch lacks its exact predecessor and replacement")
        successor = details[index + 1].run
        if not isinstance(successor.target, FleetPlanTarget):
            raise FleetPlanInvalid("Provider replacement is not an admitted Plan Run")
        if error := provider_replacement_error(
            campaign,
            details[: index + 1],
            decision,
            successor.target,
            successor.fleet_run_id,
            successor.accepted_at,
        ):
            raise FleetPlanInvalid(error)
        switched.add(index)
    if campaign.intent is not None and campaign.intent.provider_routes:
        for phase, detail in zip(phases, details, strict=True):
            target = detail.run.target
            if (
                not isinstance(target, FleetPlanTarget)
                or target.agent_repair != phase.context
                or target.execution_digest != phase.execution_digest
                or detail.run.targets != details[0].run.targets
            ):
                raise FleetPlanInvalid("Provider campaign differs from its admitted authority")
            if error := provider_route_error(campaign, target):
                raise FleetPlanInvalid(error)
    return frozenset(switched)


def native_review_digest(target: FleetPlanTarget) -> str:
    """Everything except the permitted native model and fresh admission bookkeeping."""
    context = target.agent_repair
    if context is None or context.phase != "review" or len(target.plan.steps) != 1:
        raise FleetPlanInvalid("Only an isolated single review can be resumed")
    step = target.plan.steps[0]
    if (
        not isinstance(step, ResolvedAgentStep)
        or not isinstance(step.workload, ResolvedNativeAgentWorkload)
        or step.workload.role != "review"
        or step.workload.native_agent != target.plan.native_agent
    ):
        raise FleetPlanInvalid("A resumed review must retain its native Step")
    data = _phase_authority(target)
    for selected in (
        data["plan"]["native_agent"],
        data["plan"]["steps"][0]["workload"]["native_agent"],
    ):
        selected["profile"].pop("native_model")
    record = data["agent_repair"]
    record.pop("repair_id")
    record.pop("max_attempts")
    record["limits"].pop("deadline_at")
    try:
        prompt = json.loads(step.review_context or "{}")
        budget = prompt["campaign"]
        if (
            budget["run_ordinal"] != context.attempt
            or budget["remaining_runs_after_admission"] != context.max_attempts - context.attempt
            or budget["limits"] != context.limits.model_dump(mode="json")
        ):
            raise FleetPlanInvalid("Review prompt is not bound to its campaign limits")
        for field in ("run_ordinal", "remaining_runs_after_admission", "limits"):
            del budget[field]
    except (TypeError, KeyError, ValueError, RecursionError) as exc:
        raise FleetPlanInvalid("Missing review prompt authority") from exc
    return stable_id("review-reuse", {"selection": data, "context": prompt}).removeprefix(
        "review-reuse-"
    )


def native_review_refusal(detail: FleetRunDetail) -> dict[str, Any] | None:
    """A bounded native signal can trigger a separately authorized read-only review.
    It cannot prove provider rejection, zero usage, or safe replay of a write.
    """
    target = detail.run.target
    steps = plan_steps(detail)
    if (
        not isinstance(target, FleetPlanTarget)
        or target.plan.native_agent is None
        or target.agent_repair is None
        or target.agent_repair.phase != "review"
        or not steps
        or len(steps) != 1
        or len(detail.run.targets) != 1
        or detail.outcome.value != "ATTENTION_REQUIRED"
        or detail.operations[0].resource_settlement != "SETTLED"
        or detail.operations[0].target != target
        or detail.operations[0].repository != detail.run.targets[0]
        or detail.operations[0].provenance.fleet_run_id != detail.run.fleet_run_id
    ):
        return None
    step = steps[0]
    if (
        step.status != "FAILED"
        or step.kind != "agent"
        or step.failure_kind != "native_free_limit_reported"
        or step.settlement.outcome != "FAILED"
        or step.settlement.reason != "FAILED_EXIT"
        or step.returncode != 1
        or not settled_attempt(step, selected=target.plan.steps[0])
        or step.repository_state_before != step.repository_state_after
        or step.outputs
        or step.artifacts
        or len(step.observations) != 1
    ):
        return None
    # Earlier interruptions never supply the terminal refusal or retry delay.
    attempt = step.attempts[-1]
    isolation = attempt.standard_isolation
    native = target.plan.native_agent
    observed = step.observations[-1]
    if (
        not attempt.physical_execution_id
        or attempt.provider_failure
        or attempt.model_usage
        or isolation is None
        or not isolation.workspace_read_only
        or isolation.scoped_write_roots
        or isolation.broker_socket_mounted
        or isolation.host_and_external_ip_networking != "host_unrestricted"
        or not isinstance(observed, NativeAgentObservation)
        or observed.agent != "opencode"
        or observed.profile != native.profile_name
        or observed.occurrence != step.step_id
        or observed.implementation_identity != f"opencode:sha256:{native.executable_sha256}"
        or observed.role != "review"
        or not observed.failed
        or observed.settled
        or observed.omitted_observations
        or any(event.kind == "tool" for event in observed.events)
    ):
        return None
    try:
        native_review_digest(target)
        source = native_route_digest(native)
    except FleetPlanInvalid:
        return None
    if not isinstance(detail.run, CompletedFleetRun):
        return None
    not_before = (
        detail.run.finished_at + timedelta(milliseconds=observed.retry_after_ms)
        if observed.retry_after_ms is not None
        else None
    )
    return dict(
        fleet_run_id=detail.run.fleet_run_id,
        operation_id=detail.operations[0].provenance.operation_id,
        step_id=step.step_id,
        physical_execution_id=attempt.physical_execution_id,
        failure=NativeReviewRefusal(),
        from_digest=source,
        not_before=not_before,
    )


def _eligible_refusal(
    campaign: AgentCampaignReadback, detail: FleetRunDetail
) -> dict[str, Any] | None:
    intent = campaign.intent
    run = detail.run
    target = run.target
    if (
        intent is None
        or not campaign.complete
        or not intent.provider_routes
        or not isinstance(run, CompletedFleetRun)
        or detail.outcome.value != "ATTENTION_REQUIRED"
        or len(run.targets) != 1
        or run.targets[0].repository_id != intent.repository_id
        or not isinstance(target, FleetPlanTarget)
        or target.agent_repair is None
        or provider_route_error(campaign, target)
    ):
        return None
    context = target.agent_repair
    ordinal = context.attempt
    phase = context.phase
    index = _route_index(campaign, ordinal)
    if (
        phase not in REVIEW_PHASE_ROLES
        or ordinal > len(campaign.phases)
        or index + 1 >= len(intent.provider_routes)
        or context.repair_id != campaign.campaign_id
        or context.max_attempts != intent.maximum_runs
        or context.limits.deadline_at != intent.deadline_at
        or context.limits.step_timeout_seconds != intent.budget.step_timeout_seconds
        or context.write_roots != intent.write_roots
        or context.original_execution_digest != intent.original_execution_digest
        or intent.maximum_runs - ordinal
        < minimum_phase_runs(phase, implement_first=intent.implement_first)
    ):
        return None
    original = campaign.phases[ordinal - 1]
    not_before = run.finished_at + timedelta(seconds=2**index)
    steps = plan_steps(detail)
    if (
        not_before >= intent.deadline_at
        or original.context != context
        or original.fleet_run_id != run.fleet_run_id
        or original.execution_digest != target.execution_digest
        or original.selected_step_ids != tuple(step.step_id for step in target.plan.steps)
        or not steps
        or detail.operations[0].target != target
        or detail.operations[0].repository != run.targets[0]
        or detail.operations[0].provenance.fleet_run_id != run.fleet_run_id
    ):
        return None
    first = steps[0]
    if target.plan.native_agent is not None:
        refusal = native_review_refusal(detail)
        if refusal is None:
            return None
        refusal["not_before"] = max(not_before, refusal["not_before"] or not_before)
        refusal["to_digest"] = intent.provider_routes[index + 1]
        return refusal if refusal["not_before"] < intent.deadline_at else None
    if (
        first.status != "FAILED"
        or first.kind != "agent"
        or first.settlement.outcome != "FAILED"
        or first.settlement.reason != "FAILED_EXIT"
        or first.failure_kind is not None
        or first.observations
        or first.returncode != 2
        or not settled_attempt(first)
        or any(
            step.status != "SKIPPED"
            or step.settlement.outcome != "SKIPPED"
            or step.settlement.reason != "NOT_STARTED"
            or step.attempts
            or step.observations
            or step.outputs
            or step.artifacts
            for step in steps[1:]
        )
    ):
        return None
    attempt = first.attempts[0]
    failure = attempt.provider_failure
    connection = _phase_connection(target)
    if (
        not attempt.physical_execution_id
        or attempt.model_usage is not None
        or failure is None
        or failure.kind not in {"pre_send_unavailable", "transient_refusal"}
        or failure.multiple_requests
        or failure.tool_effects != "not_applicable"
        or connection is None
        or not matches_provider_selection(
            failure,
            api=connection.provider.api,
            via_proxy=connection.provider.proxy_url is not None,
        )
    ):
        return None
    return {
        "fleet_run_id": run.fleet_run_id,
        "operation_id": detail.operations[0].provenance.operation_id,
        "step_id": first.step_id,
        "physical_execution_id": attempt.physical_execution_id,
        "failure": failure,
        "from_digest": intent.provider_routes[index],
        "to_digest": intent.provider_routes[index + 1],
        "not_before": not_before,
    }


def provider_switch_for(
    campaign: AgentCampaignReadback, detail: FleetRunDetail, *, successor_run_id: str
) -> AgentProviderSwitch | None:
    """Derive a single-use decision from the exact failed child, never native text."""
    refusal = _eligible_refusal(campaign, detail)
    if refusal is None:
        return None
    target = detail.run.target
    assert isinstance(target, FleetPlanTarget) and target.agent_repair is not None
    if not successor_run_id or any(
        phase.fleet_run_id == successor_run_id
        for phase in campaign.phases[: target.agent_repair.attempt]
    ):
        return None
    return AgentProviderSwitch(successor_run_id=successor_run_id, **refusal)


def provider_switch_error(
    campaign: AgentCampaignReadback, failed: FleetRunDetail, decision: AgentCampaignDecision
) -> str | None:
    switch = decision.provider_switch
    if (
        switch is None
        or provider_switch_for(campaign, failed, successor_run_id=switch.successor_run_id) != switch
    ):
        return "Campaign switch lacks exact settled provider failure evidence"
    target = failed.run.target
    assert isinstance(target, FleetPlanTarget) and target.agent_repair is not None
    context = target.agent_repair
    if (
        decision.phase_ordinal != context.attempt
        or decision.remaining_runs != context.max_attempts - context.attempt
        or decision.next_phase != context.phase
        or decision.next_step_ids != tuple(step.step_id for step in target.plan.steps)
        or decision.candidate_identity != context.candidate_identity
        or decision.scope_identity != context.scope_identity
    ):
        return "Campaign provider switch changed the failed phase or candidate"
    return None


def provider_failure_can_resume(campaign: AgentCampaignReadback, detail: FleetRunDetail) -> bool:
    """A pending refusal can be decided. An earlier refusal needs its own committed switch."""
    if campaign.intent is None:
        return False
    if (
        campaign.phases
        and campaign.records[-1].fact == campaign.phases[-1]
        and (campaign.phases[-1].fleet_run_id == detail.run.fleet_run_id)
    ):
        # A recovered controller can settle a final refusal even if no
        # alternate fits. Only an independently validated switch can advance.
        return (
            native_review_refusal(detail) is not None
            or _eligible_refusal(campaign, detail) is not None
        )
    return any(
        isinstance(record.fact, AgentCampaignDecision)
        and record.fact.provider_switch is not None
        and record.fact.provider_switch.fleet_run_id == detail.run.fleet_run_id
        and provider_switch_error(campaign, detail, record.fact) is None
        for record in campaign.records
    )


def _phase_authority(target: FleetPlanTarget) -> dict[str, Any]:
    # Provider, execution digest, transport references and ordinal are checked
    # separately. Every other selected field must survive replacement verbatim.
    return target.model_dump(
        mode="json",
        exclude_computed_fields=True,
        exclude={
            "identity": True,
            "agent_repair": {"attempt", "previous_run_id", "campaign_revision", "control_revision"},
            "agent_deliveries": {"__all__": {"reference_id"}},
            "plan": {
                "plan_id": True,
                "steps": {"__all__": {"review_context": True, "workload": {"connection"}}},
            },
        },
    )


def _replacement_context(
    previous: ResolvedAgentStep, replacement: ResolvedAgentStep, ordinal: int, maximum: int
) -> bool:
    try:
        original = json.loads(previous.review_context or "")
        limits = original["campaign"]
        if (
            type(limits["run_ordinal"]) is not int
            or limits["run_ordinal"] != ordinal - 1
            or type(limits["remaining_runs_after_admission"]) is not int
            or limits["remaining_runs_after_admission"] != maximum - ordinal + 1
        ):
            return False
        limits["run_ordinal"] = ordinal
        limits["remaining_runs_after_admission"] = maximum - ordinal
        return (
            json.dumps(original, separators=(",", ":"), allow_nan=False)
            == replacement.review_context
        )
    except (TypeError, KeyError, ValueError, RecursionError):
        return False


def provider_replacement_error(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    decision: AgentCampaignDecision,
    target: FleetPlanTarget,
    run_id: str,
    admitted_at: datetime,
) -> str | None:
    """Recheck the original refusal and the exact replacement at the writer cut and readback."""
    previous = details[-1]
    if error := provider_switch_error(campaign, previous, decision):
        return error
    switch = decision.provider_switch
    prior = previous.run.target
    assert switch is not None and isinstance(prior, FleetPlanTarget)
    context = target.agent_repair
    if (
        context is None
        or context.attempt != decision.phase_ordinal + 1
        or context.previous_run_id != previous.run.fleet_run_id
        or run_id != switch.successor_run_id
        or not switch.not_before <= admitted_at < context.limits.deadline_at
    ):
        return "Provider replacement changed its authorized Run, phase, or time bounds"
    if isinstance(switch.failure, NativeReviewRefusal):
        try:
            if (
                target.plan.native_agent is None
                or prior.agent_repair is None
                or native_route_digest(target.plan.native_agent) != switch.to_digest
                or native_review_digest(target) != native_review_digest(prior)
                or context.repair_id != prior.agent_repair.repair_id
                or context.max_attempts != prior.agent_repair.max_attempts
                or context.limits != prior.agent_repair.limits
            ):
                return "Native replacement changed its review or approved model"
        except FleetPlanInvalid as exc:
            return str(exc)
        return None
    if _phase_authority(prior) != _phase_authority(target):
        return "Provider replacement changed its authorized Run, phase, or time bounds"
    selected = _phase_connection(target)
    if selected is None or provider_connection_digest(selected) != switch.to_digest:
        return "Provider replacement differs from its committed recipient"
    # Validate all recipients used so far, not just the adjacent pair. A later
    # alias must not return to an earlier endpoint or reuse its credentials.
    connections: list[AgentConnection] = []
    for detail in details:
        original = detail.run.target
        if not isinstance(original, FleetPlanTarget):
            return "Provider replacement lacks its approved predecessor"
        connection = _phase_connection(original)
        if connection is not None and (not connections or connection != connections[-1]):
            connections.append(connection)
    if not connections:
        return "Provider replacement lacks the original connection"
    try:
        validate_failover_connections(connections[0], (*connections[1:], selected))
    except FleetPlanInvalid:
        return "Incompatible replacement provider"
    for old, new in zip(prior.plan.steps, target.plan.steps, strict=True):
        if isinstance(old, ResolvedAgentStep) and (
            not isinstance(new, ResolvedAgentStep)
            or not _replacement_context(old, new, context.attempt, context.max_attempts)
        ):
            return "Provider replacement changed its original review data or budget"
    return None
