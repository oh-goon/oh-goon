"""Accepted regression recovery and convergence over original campaign facts."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Literal

from oh_goon.core.agent_campaign_attempts import authorized_attempts, plan_steps, settled_attempt
from oh_goon.core.agent_goal_settlement import goal_history_error
from oh_goon.core.agent_provider_failover import (
    native_review_digest,
    native_review_refusal,
    superseded_provider_failures,
)
from oh_goon.core.agent_review_plan import campaign_order
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignReadback,
    AgentProviderSwitch,
    AgentRegressionFeedbackReference,
    AgentRegressionRecovery,
    AgentRepairStopReason,
    AgentReviewReuse,
)
from oh_goon.core.models.agent_review import AgentAdjudicationRecord, AgentReviewRecord
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedFleetPlan,
    ResolvedPlanStep,
)
from oh_goon.core.models.fleet_plan_evidence import (
    FailedPlanStepTeardownEvidence,
    PlanStepExecution,
)
from oh_goon.core.models.fleet_plan_step_primitives import PlanStreamOutput
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.run import CompletedFleetRun, FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.product_identity import stable_id


def review_transition(
    records: Sequence[AgentReviewRecord],
) -> Literal["verification", "adjudicate", "incomplete"]:
    """Proven findings may advance to adjudication. Only unanimous clean can verify."""
    if records and all(record.verdict == "CLEAN" for record in records):
        return "verification"
    if any(record.verdict == "FINDING" for record in records):
        return "adjudicate"
    return "incomplete"


def campaign_successor(
    phase: str,
    *,
    implement_first: bool,
    reviews: Sequence[AgentReviewRecord] = (),
    baseline_satisfied: bool = False,
) -> str | None:
    """Select the successor after the phase owner has accepted its evidence."""
    order = campaign_order(implement_first=implement_first)
    if phase not in order:
        raise FleetPlanInvalid("Unexpected campaign phase")
    if phase == "review":
        choice = review_transition(reviews)
        if choice == "incomplete" or (implement_first and choice != "verification"):
            raise FleetPlanInvalid("Review is incomplete")
        return None if implement_first else choice
    if phase == "regression":
        return "verification" if baseline_satisfied else "review"
    index = order.index(phase) + 1
    return order[index] if index < len(order) else None


def completed_phase_steps(
    detail: FleetRunDetail, plan: ResolvedFleetPlan
) -> tuple[PlanStepExecution, ...]:
    """Require exact native terminal accounting, including supervision and cleanup."""
    if (
        not detail.run.status.terminal
        or len(detail.operations) != 1
        or detail.outcome.value != "SUCCESS"
    ):
        raise FleetPlanInvalid("phase Run did not finish successfully")
    operation = detail.operations[0].evidence
    if not isinstance(operation, FleetPlanOperationEvidence):
        raise FleetPlanInvalid("phase Run lacks native Plan evidence")
    evidence = operation.plan
    if (
        evidence is None
        or evidence.plan_id != plan.plan_id
        or tuple((s.step_id, s.kind) for s in evidence.steps)
        != tuple((s.step_id, s.kind) for s in plan.steps)
    ):
        raise FleetPlanInvalid("phase result has incomplete or different Step membership")
    for selected, step in zip(plan.steps, evidence.steps, strict=True):
        attempts = step.attempts
        if (
            step.status != "COMPLETED"
            or not attempts
            or not authorized_attempts(selected, step)
            or attempts[-1].supervisor is None
            or attempts[-1].supervisor.final_process_group_quiescent is not True
            or (
                attempts[-1].standard_isolation is not None
                and attempts[-1].standard_isolation.filesystem_cleanup != "verified"
            )
            or isinstance(step.teardown, FailedPlanStepTeardownEvidence)
            or step.settlement.outcome != "SUCCESS"
            or step.settlement.cleanup != "VERIFIED"
        ):
            raise FleetPlanInvalid("phase lacks complete successful native attempt evidence")
    if detail.operations[0].resource_settlement == "UNRESOLVED":
        raise FleetPlanInvalid("phase lacks settled resource evidence")
    return evidence.steps


def declared_regression_feedback(
    selected: ResolvedPlanStep, step: PlanStepExecution
) -> AgentRegressionFeedbackReference | None:
    """Recognize one declared, settled code failure without granting recovery.

    The caller must bind this selected Step and result to the original Run.
    Campaign continuation retains its separate whole-Run and phase authority.
    """
    if (
        not isinstance(selected, ResolvedCommandStep)
        or selected.step_id != step.step_id
        or selected.kind != step.kind
        or selected.uv is not None
        or selected.project_source is not None
        or not settled_attempt(step)
    ):
        return None
    policy = selected.regression_failure
    returncode = step.settlement.observed_returncode
    if (
        step.status != "FAILED"
        or step.settlement.outcome != "FAILED"
        or step.settlement.reason != "FAILED_EXIT"
        or policy is None
        or returncode is None
        or returncode <= 0
        or 124 <= returncode <= 127
        or returncode not in policy.exit_codes
    ):
        return None
    declarations = [
        output
        for output in selected.outputs
        if isinstance(output, PlanStreamOutput) and output.name == policy.feedback
    ]
    outputs = [output for output in step.outputs if output.name == policy.feedback]
    if (
        len(declarations) != 1
        or declarations[0].stream != "stdout"
        or not declarations[0].retain
        or declarations[0].max_bytes > 2048
        or len(outputs) != 1
        or outputs[0].retained_stream is None
    ):
        return None
    retained = outputs[0].retained_stream
    encoded = retained.text.encode("utf-8")
    if (
        not retained.text.strip()
        or not 0 < len(encoded) <= 2048
        or len(encoded) != retained.byte_count
        or hashlib.sha256(encoded).hexdigest() != retained.sha256
        or retained.source != step.stdout_evidence
        or retained.source != step.attempts[0].stdout_evidence
        or step.attempts[0].physical_execution_id is None
        or retained.physical_execution_id != step.attempts[0].physical_execution_id
        or not 0 < retained.source.byte_count <= declarations[0].max_bytes
    ):
        return None
    return AgentRegressionFeedbackReference(
        step_id=step.step_id,
        output_name=policy.feedback,
        physical_execution_id=retained.physical_execution_id,
        sha256=retained.sha256,
        byte_count=retained.byte_count,
    )


def regression_recovery(detail: FleetRunDetail) -> AgentRegressionRecovery | None:
    """Classify only explicitly declared, completely settled native code failures.

    A declaration grants no success or replay authority. The retained native
    attempt, cleanup and bounded raw-feedback publication must also agree.
    """
    target = detail.run.target
    if not isinstance(target, FleetPlanTarget) or target.agent_repair is None:
        return None
    context = target.agent_repair
    if (
        context.phase != "regression"
        or context.candidate_identity is None
        or context.scope_identity is None
        or len(detail.run.targets) != 1
        or detail.outcome.value in {"SUCCESS", "CANCELLED"}
    ):
        return None
    steps = plan_steps(detail)
    if (
        steps is None
        or detail.operations[0].provenance.fleet_run_id != detail.run.fleet_run_id
        or detail.operations[0].target != target
        or detail.operations[0].repository != detail.run.targets[0]
    ):
        return None
    feedback = []
    for selected, step in zip(target.plan.steps, steps, strict=True):
        if step.settlement.outcome == "SUCCESS":
            if (
                not isinstance(selected, ResolvedCommandStep)
                or selected.uv is not None
                or selected.project_source is not None
                or not settled_attempt(step)
                or step.status != "COMPLETED"
            ):
                return None
            continue
        reference = declared_regression_feedback(selected, step)
        if reference is None:
            return None
        feedback.append(reference)
    if not feedback:
        return None
    return AgentRegressionRecovery(
        fleet_run_id=detail.run.fleet_run_id,
        operation_id=detail.operations[0].provenance.operation_id,
        candidate_identity=context.candidate_identity,
        scope_identity=context.scope_identity,
        feedback=tuple(feedback),
    )


def regression_feedback_context(
    detail: FleetRunDetail, recovery: AgentRegressionRecovery
) -> dict[str, Any]:
    """Transport retained failed-test bytes, never ambient logs or old approvals."""
    if regression_recovery(detail) != recovery:
        raise FleetPlanInvalid("Regression feedback differs from its exact accepted native result")
    steps = plan_steps(detail)
    assert steps is not None
    entries = []
    for reference in recovery.feedback:
        step = next(step for step in steps if step.step_id == reference.step_id)
        output = next(output for output in step.outputs if output.name == reference.output_name)
        retained = output.retained_stream
        assert retained is not None
        entries.append(
            {
                **reference.model_dump(mode="json"),
                "text": retained.text,
                "source": retained.source.model_dump(mode="json"),
                "redacted": retained.redacted,
                "observed_returncode": step.settlement.observed_returncode,
            }
        )
    return {
        "fleet_run_id": recovery.fleet_run_id,
        "operation_id": recovery.operation_id,
        "repository_id": detail.run.targets[0].repository_id,
        "candidate_identity": recovery.candidate_identity,
        "scope_identity": recovery.scope_identity,
        "feedback": entries,
    }


def regression_phase_context_error(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    target: FleetPlanTarget,
) -> str | None:
    """A new Agent phase consumes exactly its committed failed-candidate feedback."""
    context = target.agent_repair
    expected = None
    if context is not None:
        marker = next(
            (
                record.fact.regression_recovery
                for record in reversed(campaign.records)
                if isinstance(record.fact, AgentCampaignDecision)
                and record.fact.regression_recovery is not None
                and record.fact.regression_recovery.candidate_identity == context.candidate_identity
            ),
            None,
        )
        if marker is not None:
            detail = next(
                (detail for detail in details if detail.run.fleet_run_id == marker.fleet_run_id),
                None,
            )
            if detail is None or regression_recovery(detail) != marker:
                return "Campaign phase lacks its exact accepted regression feedback"
            expected = regression_feedback_context(detail, marker)
    for step in target.plan.steps:
        if not isinstance(step, ResolvedAgentStep):
            continue
        try:
            payload = json.loads(step.review_context) if step.review_context is not None else None
        except (ValueError, TypeError):
            payload = None
        actual = payload.get("regression_feedback") if isinstance(payload, dict) else None
        if actual != expected:
            return "Campaign phase changed or omitted its committed regression feedback"
    return None


def phase_reviews(
    steps: Sequence[PlanStepExecution], candidate: str | None, scope: str | None
) -> tuple[AgentReviewRecord, ...]:
    """Require one source-bound record for every admitted reviewer, in order."""
    if not steps or not candidate or not scope:
        raise FleetPlanInvalid("Review lacks a selected candidate, scope or reviewer")
    records: list[AgentReviewRecord] = []
    for step in steps:
        rows = [o.record for o in step.observations if isinstance(o, AgentReviewObservation)]
        if (
            len(rows) != 1
            or not isinstance(rows[0], AgentReviewRecord)
            or rows[0].reviewer != step.step_id
            or rows[0].candidate_identity != candidate
            or rows[0].scope_identity != scope
        ):
            raise FleetPlanInvalid("Review lacks exact candidate-bound reviewer evidence")
        records.append(rows[0])
    return tuple(records)


def require_campaign_advancement(
    intent: AgentCampaignIntent, detail: FleetRunDetail, decision: AgentCampaignDecision
) -> None:
    """Check proposed progress before the Journal authorizes a successor Run."""
    target = detail.run.target
    if not isinstance(target, FleetPlanTarget) or target.agent_repair is None:
        raise FleetPlanInvalid("Missing campaign phase target")
    context = target.agent_repair
    if context.phase is None or intent.goal is not None or decision.provider_switch is not None:
        # Failure-driven tests, measured goals and provider switches each
        # validate their own evidence at the same commit boundary.
        return
    steps = (
        completed_phase_steps(detail, target.plan) if decision.regression_recovery is None else ()
    )
    reviews = (
        phase_reviews(steps, context.candidate_identity, context.scope_identity)
        if context.phase == "review"
        else ()
    )
    expected = campaign_successor(
        context.phase, implement_first=intent.implement_first, reviews=reviews
    )
    if expected != decision.next_phase:
        raise FleetPlanInvalid("Proposed successor conflicts with the settled campaign phase")
    if context.phase not in {"repair", "implementation"} and (
        context.candidate_identity != decision.candidate_identity
        or context.scope_identity != decision.scope_identity
    ):
        raise FleetPlanInvalid("Campaign advancement changed the candidate outside a write phase")


def missing_verification_outputs(
    steps: Sequence[PlanStepExecution], names: tuple[str, ...]
) -> set[str]:
    observed = {output.name for step in steps for output in step.outputs if output.byte_count > 0}
    observed.update(
        artifact.path
        for step in steps
        for artifact in step.artifacts
        if artifact.status == "PRESENT" and artifact.byte_count > 0
    )
    return set(names).difference(observed)


def review_continuation_id(parent: AgentCampaignReadback) -> str:
    """One successor identity per immutable stop, independent of delivery or model choice."""
    terminal = parent.terminal_decision
    if terminal is None or terminal.stop_reason != AgentRepairStopReason.REVIEW_INCOMPLETE:
        raise FleetPlanInvalid("Review resumption requires a committed incomplete review")
    return stable_id("review", {"parent": parent.campaign_id, "decision": terminal.decision_id})


def review_reuse_for(
    parent: AgentCampaignReadback, details: Sequence[FleetRunDetail], destination: str
) -> AgentReviewReuse:
    """Check the closed implementation, verifier and failed review before a fresh grant."""
    successor_id = review_continuation_id(parent)
    intent, terminal = parent.intent, parent.terminal_decision
    phases = parent.phases
    if (
        intent is None
        or terminal is None
        or not parent.complete
        or not parent.controller_revision
        or parent.supervision_stop_revision is not None
        or (parent.controls and parent.controls[-1].action != "resume")
        or not intent.implement_first
        or intent.goal
        or intent.milestone
        or terminal.unresolved_run_ids
        or terminal.unstarted_selection
        or not details
        or len(details) != len(phases)
        or len(terminal.consumed_runs) != len(details)
        or len(parent.records) != 1 + 2 * len(details)
    ):
        raise FleetPlanInvalid(
            "Only an exact settled implementation and verification can be reused"
        )
    prefix = () if intent.review_reuse else ("implementation", "verification")
    count = len(prefix)
    if len(phases) <= count or tuple(p.context.phase for p in phases) != (
        *prefix,
        *(("review",) * (len(phases) - count)),
    ):
        raise FleetPlanInvalid("Review resumption cannot reuse unrelated phases")
    if superseded_provider_failures(parent, details) != frozenset(range(count, len(details) - 1)):
        raise FleetPlanInvalid("The original review sequence includes an unaccounted failure")
    last = details[-1]
    failed = last.run.target
    if not isinstance(last.run, CompletedFleetRun) or not isinstance(failed, FleetPlanTarget):
        raise FleetPlanInvalid("Review is not a settled Plan Run")
    refusal = native_review_refusal(last)
    if refusal is None or refusal["from_digest"] == destination:
        raise FleetPlanInvalid("Failed review has no eligible native free-limit evidence")
    refusal["to_digest"] = destination
    backoff = last.run.finished_at + timedelta(seconds=1)
    refusal["not_before"] = max(backoff, refusal["not_before"] or backoff)
    first_target = details[0].run.target
    if not isinstance(first_target, FleetPlanTarget):
        raise FleetPlanInvalid("Missing original campaign Plan")
    candidate, scope = intent.candidate_identity, intent.scope_identity
    for ordinal, (phase, detail, receipt) in enumerate(
        zip(phases, details, terminal.consumed_runs, strict=True), 1
    ):
        target = detail.run.target
        context = phase.context
        decision = parent.records[ordinal * 2].fact
        if (
            not isinstance(target, FleetPlanTarget)
            or target.agent_repair != context
            or not isinstance(decision, AgentCampaignDecision)
            or parent.records[ordinal * 2 - 1].fact != phase
            or decision.expected_revision != parent.records[ordinal * 2 - 1].revision
            or phase.execution_digest != target.execution_digest
            or context.original_execution_digest != intent.original_execution_digest
            or context.repair_id != parent.campaign_id
            or context.attempt != ordinal
            or context.previous_run_id
            != (phases[ordinal - 2].fleet_run_id if ordinal > 1 else None)
            or context.candidate_identity != candidate
            or context.scope_identity != scope
            or context.write_roots != intent.write_roots
            or context.review_pass != 1
            or context.max_attempts != intent.maximum_runs
            or context.limits.deadline_at != intent.deadline_at
            or phase.selected_step_ids != tuple(s.step_id for s in target.plan.steps)
            or decision.phase_ordinal != ordinal
            or decision.consumed_runs != terminal.consumed_runs[:ordinal]
            or decision.unresolved_run_ids
            or decision.regression_recovery
            or detail.run.fleet_run_id != phase.fleet_run_id
            or receipt.fleet_run_id != phase.fleet_run_id
            or detail.run.targets != last.run.targets
            or detail.run.targets[0].repository_id != intent.repository_id
            or (ordinal <= count and target.plan.native_agent != first_target.plan.native_agent)
            or len(detail.operations) != 1
            or detail.operations[0].target != target
            or detail.operations[0].repository != detail.run.targets[0]
            or detail.operations[0].provenance.fleet_run_id != phase.fleet_run_id
            or receipt.operation_ids != (detail.operations[0].provenance.operation_id,)
            or detail.operations[0].resource_settlement != "SETTLED"
        ):
            raise FleetPlanInvalid(
                "Review reuse lost exact Run, decision, source or operation lineage"
            )
        if ordinal <= count:
            require_campaign_advancement(intent, detail, decision)
            if decision.next_step_ids != phases[ordinal].selected_step_ids:
                raise FleetPlanInvalid("Review reuse lost the original Step selection")
            if not all(
                settled_attempt(step) for step in completed_phase_steps(detail, target.plan)
            ):
                raise FleetPlanInvalid("Original implementation or verification was not settled")
        candidate, scope = decision.candidate_identity, decision.scope_identity
    if (candidate, scope) != (
        phases[-1].context.candidate_identity,
        phases[-1].context.scope_identity,
    ):
        raise FleetPlanInvalid("Review does not cover the verified candidate")
    return AgentReviewReuse(
        campaign_id=parent.campaign_id,
        decision_id=terminal.decision_id,
        implementation=intent.review_reuse.implementation
        if intent.review_reuse
        else terminal.consumed_runs[0],
        verification=intent.review_reuse.verification
        if intent.review_reuse
        else terminal.consumed_runs[1],
        refused_review=terminal.consumed_runs[-1],
        review_digest=native_review_digest(failed),
        switch=AgentProviderSwitch(successor_run_id=successor_id, **refusal),
    )


def campaign_convergence_error(
    campaign: AgentCampaignReadback,
    details: Sequence[FleetRunDetail],
    decision: AgentCampaignDecision,
) -> str | None:
    """Revalidate the complete phase sequence, including all-success histories."""
    phases = campaign.phases
    if tuple(phase.fleet_run_id for phase in phases) != tuple(
        detail.run.fleet_run_id for detail in details
    ):
        return "Campaign convergence lacks exact admitted child membership"
    intent = campaign.intent
    if (
        not intent
        or not phases
        or phases[0].context.phase != intent.initial_phase
        or phases[0].selected_step_ids != intent.initial_step_ids
        or phases[0].context.candidate_identity != intent.candidate_identity
        or phases[0].context.scope_identity != intent.scope_identity
    ):
        return "Campaign lacks its original starting phase"
    implement_first = intent.implement_first
    if intent.initial_phase not in {"review", "implementation", "regression"}:
        return "Campaign lacks its initial review, implementation or regression"
    if intent.milestone is not None and decision.verified_execution_digest is None:
        return "Milestone lacks its verified execution identity"
    if error := goal_history_error(campaign, details, decision=decision):
        return error
    try:
        switched = superseded_provider_failures(campaign, details)
    except FleetPlanInvalid as exc:
        return str(exc)
    # Goal settlement also accounts for the frozen check set, baseline and
    # measured progress. Its phase choices use this same successor policy.
    if intent.goal is not None:
        return None
    failed: list[int] = []
    settled: dict[int, tuple[PlanStepExecution, ...]] = {}
    for index, detail in enumerate(details):
        if index in switched:
            continue
        target = detail.run.target
        if not isinstance(target, FleetPlanTarget):
            return "Campaign lacks the original Plan target"
        try:
            settled[index] = completed_phase_steps(detail, target.plan)
        except FleetPlanInvalid:
            failed.append(index)
    recoveries = [
        record.fact.regression_recovery
        for record in campaign.records
        if isinstance(record.fact, AgentCampaignDecision)
        and record.fact.regression_recovery is not None
    ]
    if len({item.fleet_run_id for item in recoveries}) != len(recoveries) or any(
        not any(
            detail.run.fleet_run_id == recovery.fleet_run_id
            and regression_recovery(detail) == recovery
            for detail in details
        )
        for recovery in recoveries
    ):
        return "Campaign convergence contains spurious regression recovery"
    for index in failed:
        recovery = regression_recovery(details[index])
        phase = phases[index]
        position = next(
            (i for i, record in enumerate(campaign.records) if record.fact == phase), -1
        )
        following = (
            campaign.records[position + 1].fact
            if position >= 0 and position + 1 < len(campaign.records)
            else None
        )
        if (
            recovery is None
            or not isinstance(following, AgentCampaignDecision)
            or following.stop_reason is not None
            or following.regression_recovery != recovery
            or following.next_phase != "review"
            or following.candidate_identity != recovery.candidate_identity
            or following.scope_identity != recovery.scope_identity
            or index + 1 >= len(phases)
            or phases[index + 1].context.phase != "review"
            or position + 2 >= len(campaign.records)
            or campaign.records[position + 2].fact != phases[index + 1]
            or following.next_step_ids != phases[index + 1].selected_step_ids
            or tuple(item.fleet_run_id for item in following.consumed_runs)
            != tuple(item.fleet_run_id for item in phases[: index + 1])
        ):
            return "Campaign convergence conflicts with an unsuperseded child failure"
    seen_candidates = {phases[0].context.candidate_identity}
    passing_candidate = None
    regression_required = False
    reviews: tuple[AgentReviewRecord, ...] = ()
    for index in range(len(phases)):
        context = phases[index].context
        target = details[index].run.target
        if (
            not isinstance(target, FleetPlanTarget)
            or target.agent_repair != context
            or context.candidate_identity is None
            or context.scope_identity is None
            or target.execution_digest != phases[index].execution_digest
            or tuple(step.step_id for step in target.plan.steps) != phases[index].selected_step_ids
            or len(details[index].operations) != 1
            or details[index].operations[0].provenance.fleet_run_id
            != details[index].run.fleet_run_id
            or details[index].operations[0].target != target
        ):
            return "Campaign recovery changed its admitted candidate or scope"
        if (error := regression_phase_context_error(campaign, details, target)) is not None:
            return error
        if index in switched:
            # The replacement has the same selected phase and review pass. Its
            # own accepted result is required before advancing logical work.
            continue
        steps = settled.get(index, ())
        if context.phase == "regression":
            regression_required = True
            passing_candidate = context.candidate_identity if index in settled else None
        if context.phase == "verification" and intent.milestone is not None:
            if missing_verification_outputs(steps, intent.milestone.outputs):
                return "Milestone lacks its declared native verification outputs"
        try:
            records = (
                phase_reviews(steps, context.candidate_identity, context.scope_identity)
                if context.phase == "review"
                else ()
            )
            if records:
                reviews = records
            expected = campaign_successor(
                context.phase or "", implement_first=implement_first, reviews=records
            )
        except FleetPlanInvalid as exc:
            return str(exc)
        if (
            expected == "verification"
            and regression_required
            and passing_candidate != context.candidate_identity
        ):
            return "A CLEAN review cannot supersede a known failed regression"
        if context.phase == "adjudicate":
            adjudications = [
                observation.record
                for step in steps or ()
                for observation in step.observations
                if isinstance(observation, AgentReviewObservation)
                and isinstance(observation.record, AgentAdjudicationRecord)
            ]
            if len(adjudications) != 1 or any(
                record.candidate_identity != context.candidate_identity
                or record.scope_identity != context.scope_identity
                or not any(item.decision == "repair" for item in record.dispositions)
                for record in adjudications
            ):
                return "Campaign recovery lacks fresh repair adjudication"
            try:
                adjudications[0].verify(reviews)
            except FleetPlanInvalid as exc:
                return str(exc)
        if index == len(phases) - 1:
            if (
                expected is not None
                or context.phase != intent.final_phase
                or context.candidate_identity != decision.candidate_identity
                or context.scope_identity != decision.scope_identity
                or (regression_required and passing_candidate != decision.candidate_identity)
            ):
                return "Campaign lacks final verification and review of the same candidate"
            continue
        successor = phases[index + 1].context
        writes = context.phase in {"repair", "implementation"}
        if (
            successor.phase != expected
            or successor.previous_run_id != phases[index].fleet_run_id
            or (not writes and successor.scope_identity != context.scope_identity)
            or successor.review_pass != (context.review_pass or 0) + (context.phase == "regression")
        ):
            return "Campaign has a conflicting phase or predecessor chain"
        if context.phase == "repair":
            if successor.candidate_identity in seen_candidates:
                return "Campaign recovery repeated an earlier candidate"
            seen_candidates.add(successor.candidate_identity)
        elif not writes and successor.candidate_identity != context.candidate_identity:
            return "Campaign recovery changed candidate outside its repair phase"
    return None
