"""Repair permissions and legacy receipts retain explicit bounded authority."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_repair import AgentRepairBudget, AgentRepairContext
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan, StepStatusCondition
from oh_goon.core.models.fleet_plan_execution_policy import FleetPlanRunLimits
from oh_goon.core.time import utc_now
from oh_goon.services.fleet_plan_repair import validate_agent_repair_plan
from tests.integration.test_agent_bounded_repair import _repair_case


@pytest.mark.parametrize(
    "change",
    [
        {"max_attempts": 0},
        {"max_attempts": True},
        {"max_attempts": 33},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("inf")},
        {"step_timeout_seconds": float("nan")},
        {"step_timeout_seconds": True},
    ],
)
def test_invalid_limits_are_not_repair_authority(change):
    values = dict(max_attempts=2, timeout_seconds=30, step_timeout_seconds=10)
    with pytest.raises(ValidationError):
        AgentRepairBudget(**{**values, **change})


def test_run_limits_protect_reserves_operation_aware():
    limits = FleetPlanRunLimits(
        deadline_at=utc_now() + timedelta(seconds=7200),
        step_timeout_seconds=3600,
        verification_reserve_seconds=1200,
        settlement_reserve_seconds=600,
    )
    # Implementation/repair preserve both reserves; verification may
    # use its own but preserves settlement; settlement uses the rest.
    assert limits.protected_reserve_seconds("review") == 1800
    assert limits.protected_reserve_seconds("repair") == 1800
    assert limits.protected_reserve_seconds("verification") == 600
    assert limits.protected_reserve_seconds("settlement") == 0
    assert limits.protected_reserve_seconds(None) == 1800

    # A pause can leave less than a full Step. The original deadline and
    # each phase's reserve still apply at both admission and actual launch.
    now = limits.deadline_at - timedelta(seconds=1900)
    assert limits.available_step_seconds("repair", now=now) == 100
    assert limits.available_step_seconds("verification", now=now) == 1300
    assert limits.available_step_seconds("settlement", now=now) == 1900
    assert limits.available_step_seconds("repair", now=now, monotonic_remaining=1800) == 0
    assert limits.available_step_seconds("verification", now=now, monotonic_remaining=700) == 100
    assert limits.available_step_seconds("verification", now=limits.deadline_at) == 0
    assert limits.available_step_seconds("repair", now=now - timedelta(hours=2)) == 3600


def test_attempt_metadata_cannot_exceed_budget_or_omit_parent():
    base = dict(
        repair_id="repair",
        attempt=2,
        max_attempts=2,
        limits=FleetPlanRunLimits(
            deadline_at=utc_now() + timedelta(seconds=30), step_timeout_seconds=10
        ),
    )
    with pytest.raises(ValidationError, match="previous Run"):
        AgentRepairContext(**base)
    with pytest.raises(ValidationError, match="exceeds"):
        AgentRepairContext(**{**base, "max_attempts": 1, "previous_run_id": "previous"})


@pytest.mark.parametrize(
    "attack", ["condition", "retry", "apply_path", "apply_wrapper", "missing_feedback"]
)
def test_unsafe_loop_shape_is_refused_before_execution(tmp_path, monkeypatch, attack):
    plan_path, _, options, handoff, _ = _repair_case(tmp_path, monkeypatch)
    from oh_goon.runtime.goon_templates import GoonTemplateStore
    from oh_goon.services.fleet_plan_resolver import FleetPlanResolver

    plan, _, _ = FleetPlanResolver(goon_templates=GoonTemplateStore()).resolve_frozen_agent(
        plan_path,
        inputs=options["inputs"],
        repository_root=options["agent_repository_root"],
        skill_root=options["agent_skill_root"],
        allowed_acceptance=options["allowed_agent_acceptance"],
        handoff=handoff,
    )
    steps = list(plan.steps)
    if attack == "condition":
        steps[2] = steps[2].model_copy(
            update={"when": StepStatusCondition(step_id=steps[0].step_id, statuses=("FAILED",))}
        )
    elif attack == "retry":
        from oh_goon.core.models.fleet_plan_step_primitives import StepRetryPolicy

        steps[2] = steps[2].model_copy(
            update={
                "retry": StepRetryPolicy(
                    max_attempts=2,
                    known_transient_exit_codes=(2,),
                    reason="unbounded apply",
                    delays_seconds=(0,),
                )
            }
        )
    elif attack == "apply_path":
        argv = list(steps[2].argv)
        argv[-1] = "not-captured.txt"
        steps[2] = steps[2].model_copy(update={"argv": tuple(argv)})
    elif attack == "apply_wrapper":
        steps[2] = steps[2].model_copy(update={"argv": ("unrelated-runner", *steps[2].argv)})
    else:
        steps[3] = steps[3].model_copy(update={"outputs": ()})
    candidate = plan.model_copy(update={"steps": tuple(steps)})
    with pytest.raises(FleetPlanInvalid):
        validate_agent_repair_plan(candidate, handoff)
    assert not (tmp_path / "calls").exists()


def test_diagnosis_from_adjudication_scopes_to_evidence_roots():
    from oh_goon.core.models.agent_review import (
        AgentAdjudicationRecord,
        AgentReviewRecord,
        FindingDisposition,
        RepairQueueEntry,
        ReviewEvidence,
        ReviewFinding,
    )
    from oh_goon.services.fleet_plan_repair import diagnosis_from_adjudication

    evidence = ReviewEvidence(
        path="repo/backend/src/oh_goon/scout/findings.py",
        sha256="a" * 64,
        line=241,
    )
    review = AgentReviewRecord(
        reviewer="semantic-redecision.agent",
        candidate_identity="candidate-1",
        scope_identity="scope-1",
        skill_identity="skill-1",
        verdict="FINDING",
        summary="duplicated sets",
        reviewed_paths=["repo/backend/src/oh_goon/scout/findings.py"],
        findings=[
            ReviewFinding(
                finding_id="dup-sets",
                explanation="duplicated",
                evidence=[evidence],
            )
        ],
    )
    adjudication = AgentAdjudicationRecord(
        candidate_identity="candidate-1",
        scope_identity="scope-1",
        dispositions=[
            FindingDisposition(
                reviewer="semantic-redecision.agent",
                finding_id="dup-sets",
                decision="repair",
                rationale="centralize",
            )
        ],
        queue=[
            RepairQueueEntry(
                queue_id="q1",
                findings=[{"reviewer": "semantic-redecision.agent", "finding_id": "dup-sets"}],
                rationale="single owner",
                regression_expectation="both paths agree",
            )
        ],
    )
    diagnosis = diagnosis_from_adjudication(
        adjudication,
        (review,),
        failure_ref="adjudicate-run",
        reproduction_ref="review-run",
        candidate_ref="candidate-1",
        write_roots=("backend/src", "frontend/src"),
    )
    assert diagnosis is not None
    assert diagnosis.disposition == "confirmed"
    assert diagnosis.proposed_scope == ("backend/src",)
    assert diagnosis.failure_ref == "adjudicate-run"
    assert diagnosis.reproduction_ref == "review-run"
    # Evidence outside every write root fails closed.
    outside = diagnosis_from_adjudication(
        adjudication,
        (review,),
        failure_ref="adjudicate-run",
        reproduction_ref="review-run",
        candidate_ref="candidate-1",
        write_roots=("frontend/src",),
    )
    assert outside is None


def test_saved_incompatible_plan_requires_explicit_re_resolution():
    payload = (
        Path(__file__).resolve().parents[2] / "fixtures/agent_repair_legacy_plan43.json"
    ).read_text()
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="re-resolve and re-lock"):
        ResolvedFleetPlan.model_validate_json(payload)
