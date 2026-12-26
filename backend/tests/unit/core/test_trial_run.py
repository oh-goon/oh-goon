"""The trial projection exports retained observations without an independent verdict."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.fleet_observation import AgentHarnessObservation, NativeAgentObservation
from oh_goon.core.models.fleet_plan_evidence import (
    PlanExecutionSupervisorEvidence,
    PlanStepCancellationEvidence,
    PlanStepExecution,
    PlanStepSettlementEvidence,
)
from oh_goon.core.models.model_usage import ModelUsageObservation, ModelUsageReport
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.provider_failure import ProviderFailureEvidence
from oh_goon.core.models.run_events import StepCancelledEvent, StepStartedEvent
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.projections.trial_run import project_trial_run, reference
from oh_goon.core.vocabulary import FleetRunEventType, FleetRunStatus
from tests.unit.core.test_agent_campaign_projection import _phase
from tests.unit.core.test_agent_controls import _detail as _native_detail
from tests.unit.core.test_agent_controls import _selected
from tests.unit.core.test_run_feedback import _detail as _feedback_detail

_PRIVATE = "PRIVATE-evidence-canary-Ö"


def _only_step(result: dict[str, Any]) -> dict[str, Any]:
    (step,) = result["steps"]
    assert isinstance(step, dict)
    return step


def test_headless_selection_is_not_execution_or_a_model_window() -> None:
    native = _selected(agent="pi")
    assert native.connection is not None
    selected = replace(
        native,
        profile=native.profile.model_copy(update={"timeout_seconds": 18.0}),
        connection=native.connection.model_copy(
            update={
                "provider_name": "private-provider",
                "selection": native.connection.selection.model_copy(update={"model": _PRIVATE}),
                "provider": native.connection.provider.model_copy(update={"timeout_seconds": 3.0}),
            }
        ),
    )
    detail = _native_detail((selected,), status=FleetRunStatus.QUEUED)
    assert isinstance(detail.run.target, FleetPlanTarget)
    result = project_trial_run(detail)
    assert result == project_trial_run(detail)
    assert result["run_sha256"] == reference(detail.run.fleet_run_id)
    assert result["execution_sha256"] == reference(detail.run.target.identity.digest)
    assert (
        result["source_sha256"]
        == detail.repository_admissions[0].source_authority.source_snapshot.sha256
    )
    assert result["phase"] is result["previous_run_sha256"] is None
    assert result["status"] == "QUEUED" and result["outcome"] == "IN_PROGRESS"
    assert result["started_at"] is result["finished_at"] is result["cancel_requested_at"] is None
    assert datetime.fromisoformat(str(result["accepted_at"])).tzinfo is not None
    step = _only_step(result)
    assert step["native_agent"] == "pi" and step["headless"] is True
    assert step["native_mode"] == "headless_cli"
    assert step["implementation_sha256"] == "a" * 64
    assert step["model_sha256"] == hashlib.sha256(_PRIVATE.encode("utf-8")).hexdigest()
    assert step["provider_sha256"] == reference("private-provider")
    assert step["task_sha256"] is None and step["delivery_sha256"] == "b" * 64
    assert step["step_timeout_seconds"] == 30
    assert step["profile_timeout_seconds"] == step["effective_timeout_seconds"] == 18
    assert step["request_timeout_seconds"] == 3
    assert step["started_at"] is step["finished_at"] is step["context_events"] is None
    assert step["attempts"] == []
    assert step["settlement"]["reason"] == "MISSING_SETTLEMENT"
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for private in (
        _PRIVATE,
        "private-provider",
        "127.0.0.1",
        "/controls-fixture",
        "frozen-handoff",
        "original-run",
    ):
        assert private not in text


@pytest.mark.parametrize("mode", ["interactive_cli", "pi_rpc", "codex_service", "codex_login_cli"])
def test_selected_mode_does_not_expose_auth_or_assume_a_provider(mode: str) -> None:
    detail = _native_detail((_selected(mode),))
    step = _only_step(project_trial_run(detail))
    assert step["headless"] is (mode != "interactive_cli")
    assert step["native_mode"] == mode
    assert step["effective_timeout_seconds"] == 30
    assert step["model_sha256"] == reference("fixture")
    if mode.startswith("codex"):
        assert step["provider_sha256"] is step["request_timeout_seconds"] is None
    assert "/private" not in json.dumps(step)


def test_failed_regression_is_bound_to_original_campaign_and_preserves_attempts() -> None:
    detail = _phase(
        2, "regression", candidate=_PRIVATE, scope="sensitive", exit_code=1, recoverable=True
    )
    result = project_trial_run(detail)
    assert result["phase"] == "regression" and result["previous_run_sha256"] == reference(
        "campaign"
    )
    assert result["candidate_sha256"] == reference(_PRIVATE)
    assert result["scope_sha256"] == reference("sensitive")
    assert result["status"] == "COMPLETED" and result["outcome"] == "ATTENTION_REQUIRED"
    assert datetime.fromisoformat(str(result["deadline_at"])).tzinfo is not None
    step = _only_step(result)
    assert step["kind"] == "command" and step["status"] == "FAILED"
    assert step["step_sha256"] == reference("regression")
    assert step["settlement"] == {
        "outcome": "FAILED",
        "cleanup": "VERIFIED",
        "reason": "FAILED_EXIT",
    }
    assert step["native_agent"] is step["headless"] is step["profile_timeout_seconds"] is None
    assert step["effective_timeout_seconds"] == result["campaign_step_timeout_seconds"] == 10
    (attempt,) = step["attempts"]
    assert attempt["attempt"] == 1 and not attempt["cancelled"]
    assert attempt["before_sha256"] == reference("before")
    assert attempt["after_sha256"] == reference("after")
    assert attempt["physical_sha256"] == reference("physical-regression")
    assert attempt["process_quiescent"] and attempt["usage"] is None
    assert attempt["observed_returncode"] == 1
    text = json.dumps(result, ensure_ascii=False)
    assert all(
        value not in text
        for value in ("sensitive", _PRIVATE, "regression failed", "physical-regression")
    )
    assert _only_step(project_trial_run(_phase(3, "verification")))["status"] == "PASSED"


def test_retries_and_omissions_keep_telemetry_separate_from_private_claims() -> None:
    detail = _feedback_detail(agent_metadata=True, physical_id=_PRIVATE)
    (operation,) = detail.operations
    evidence = operation.evidence
    assert isinstance(evidence, FleetPlanOperationEvidence)
    (step,) = evidence.plan.steps
    (first,) = step.attempts
    usage = ModelUsageReport(
        observations=(
            ModelUsageObservation(
                observation_id=_PRIVATE,
                source="codex-service",
                scope="native_thread",
                scope_identity=_PRIVATE,
                requested_model=_PRIVATE,
                completeness="partial",
            ),
        ),
        truncated=True,
    )
    later = first.model_copy(
        update={
            "attempt": 2,
            "duration_ms": 78,
            "physical_execution_id": "final-private-attempt",
            "model_usage": usage,
        }
    )
    native = NativeAgentObservation(
        agent="pi",
        profile=_PRIVATE,
        implementation_identity=_PRIVATE,
        input_identity=_PRIVATE,
        occurrence=_PRIVATE,
        source_identity=_PRIVATE,
        role="review",
        settled=True,
        failed=False,
        events=(AgentHarnessObservation(kind="context", summary=_PRIVATE),),
        native_event_count=4,
        omitted_observations=3,
    )
    retained = step.model_copy(
        update={"attempts": (first, later), "observations": (native,), "argv": (_PRIVATE,)}
    )
    plan = evidence.plan.model_copy(update={"steps": (retained,)})
    report = operation.model_copy(update={"evidence": evidence.model_copy(update={"plan": plan})})
    result = project_trial_run(detail.model_copy(update={"operations": (report,)}))
    observed = _only_step(result)
    assert observed["context_events"] == 1 and observed["omitted_observations"] == 3
    assert observed["native_agent"] is None and observed["headless"] is None
    assert observed["task_sha256"] == "b" * 64
    assert observed["status"] == "FAILED"
    assert [a["attempt"] for a in observed["attempts"]] == [1, 2]
    assert [a["duration_ms"] for a in observed["attempts"]] == [0, 78]
    assert observed["attempts"][1]["usage"] == {"observations": 1, "reported": 0, "truncated": True}
    text = json.dumps(result, ensure_ascii=False)
    assert all(
        value not in text for value in (_PRIVATE, "Original bounded goal", "final-private-attempt")
    )


@pytest.mark.parametrize("observed", [True, False])
def test_cancelled_step_never_fabricates_completed_attempt_or_source_state(observed: bool) -> None:
    detail = _native_detail((_selected(agent="pi"),), status=FleetRunStatus.CANCELLED)
    receipt = PlanStepCancellationEvidence(
        settlement=PlanStepSettlementEvidence(
            outcome="CANCELLED" if observed else "INCOMPLETE",
            reason="CALLER_CANCELLED" if observed else "SUPERVISION_UNAVAILABLE",
            cleanup="VERIFIED" if observed else "UNAVAILABLE",
        ),
        duration_ms=0 if observed else None,
        physical_execution_id=_PRIVATE if observed else None,
        supervisor=PlanExecutionSupervisorEvidence(
            process_group_cleanup_requested=True,
            cleanup_reason="cancel",
            final_process_group_quiescent=True,
        )
        if observed
        else None,
        provider_failure=ProviderFailureEvidence(
            origin="broker", kind="cancelled", stage="unknown", acceptance="unknown"
        )
        if observed
        else None,
    )
    event = StepCancelledEvent(
        event_type=FleetRunEventType.STEP_CANCELLED,
        sequence=3,
        fleet_run_id=detail.run.fleet_run_id,
        repository_id=detail.run.targets[0].repository_id,
        operation_id=_PRIVATE,
        step_id="agent-0",
        step_order=1,
        cancellation=receipt,
    )
    result = project_trial_run(detail.model_copy(update={"lifecycle_events": (event,)}))
    assert result["status"] == "CANCELLED" and result["cancel_requested_at"] is not None
    step = _only_step(result)
    assert step["status"] == "CANCELLED" and step["finished_at"] is None
    (attempt,) = step["attempts"]
    assert attempt["cancelled"] and attempt["attempt"] is None
    assert attempt["before_sha256"] is attempt["after_sha256"] is None
    assert attempt["duration_ms"] == (0 if observed else None)
    assert attempt["provider_failure"] == ("cancelled" if observed else None)
    assert attempt["physical_sha256"] == (reference(_PRIVATE) if observed else None)
    assert _PRIVATE not in json.dumps(result, ensure_ascii=False)
    with pytest.raises(FleetPlanInvalid):
        project_trial_run(detail.model_copy(update={"lifecycle_events": (event, event)}))


def test_ambiguous_or_mismatched_execution_cannot_supply_facts() -> None:
    detail = _phase(2, "verification")
    other = _phase(3, "verification")
    for run in (
        detail.run.model_copy(update={"target": None}),
        detail.run.model_copy(update={"targets": detail.run.targets * 2}),
    ):
        with pytest.raises(FleetPlanInvalid):
            project_trial_run(detail.model_copy(update={"run": run}))
    for operations in (other.operations, detail.operations * 2):
        with pytest.raises(FleetPlanInvalid):
            project_trial_run(detail.model_copy(update={"operations": operations}))
    with pytest.raises(FleetPlanInvalid):
        project_trial_run(_native_detail((replace(_selected(), executable_sha256=_PRIVATE),)))


def test_long_plan_exports_exact_membership_without_handoff_truncation() -> None:
    detail = _native_detail((_selected(),) * 50, status=FleetRunStatus.QUEUED)
    result = project_trial_run(detail)
    steps = result["steps"]
    assert isinstance(steps, list)
    assert [row["step_sha256"] for row in steps] == [reference(f"agent-{i}") for i in range(50)]
    assert result["omitted_steps"] == 0
    assert len(json.dumps(result, allow_nan=False).encode()) < 1024 * 1024


@pytest.mark.parametrize("duplicate", ["attempt", "physical", "step", "gap"])
def test_conflicting_physical_attempts_cannot_collapse_into_one(duplicate: str) -> None:
    detail = _phase(2, "regression", exit_code=1, recoverable=True)
    (operation,) = detail.operations
    evidence = operation.evidence
    assert isinstance(evidence, FleetPlanOperationEvidence)
    (step,) = evidence.plan.steps
    (first,) = step.attempts
    results: tuple[PlanStepExecution, ...]
    if duplicate == "step":
        results = (step, step)
    elif duplicate == "gap":
        results = (
            step.model_copy(update={"attempts": (first.model_copy(update={"attempt": 2}),)}),
        )
    else:
        changes = {"attempt": 2} if duplicate == "physical" else {"physical_execution_id": _PRIVATE}
        results = (step.model_copy(update={"attempts": (first, first.model_copy(update=changes))}),)
    plan = evidence.plan.model_copy(update={"steps": results})
    report = operation.model_copy(update={"evidence": evidence.model_copy(update={"plan": plan})})
    with pytest.raises(FleetPlanInvalid):
        project_trial_run(detail.model_copy(update={"operations": (report,)}))


@pytest.mark.parametrize("mismatch", ["order", "operation"])
def test_lifecycle_cannot_supply_another_steps_time_or_status(mismatch: str) -> None:
    detail = _native_detail((_selected(),), status=FleetRunStatus.RUNNING)
    started = StepStartedEvent(
        event_type=FleetRunEventType.STEP_STARTED,
        sequence=3,
        fleet_run_id=detail.run.fleet_run_id,
        repository_id=detail.run.targets[0].repository_id,
        operation_id="first",
        step_id="agent-0",
        step_order=2 if mismatch == "order" else 1,
    )
    cancelled = StepCancelledEvent(
        event_type=FleetRunEventType.STEP_CANCELLED,
        sequence=4,
        fleet_run_id=started.fleet_run_id,
        repository_id=started.repository_id,
        operation_id="second" if mismatch == "operation" else "first",
        step_id=started.step_id,
        step_order=1,
    )
    with pytest.raises(FleetPlanInvalid, match="lifecycle"):
        project_trial_run(detail.model_copy(update={"lifecycle_events": (started, cancelled)}))
