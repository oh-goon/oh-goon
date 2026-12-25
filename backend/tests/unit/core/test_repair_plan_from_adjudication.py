from __future__ import annotations

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_review import (
    AgentAdjudicationRecord,
    AgentReviewRecord,
    FindingDisposition,
    FindingReference,
    RepairQueueEntry,
    ReviewEvidence,
    ReviewFinding,
    repair_plan_from_adjudication,
)
from oh_goon.core.models.implementation_plan import PlanTaskExecution


def _review(finding_id: str, requirement_id: str | None) -> AgentReviewRecord:
    return AgentReviewRecord.model_validate(
        {
            "schema": "oh-goon.agent-review/v1",
            "reviewer": "reviewer-1",
            "candidate_identity": "candidate-1",
            "scope_identity": "scope-1",
            "skill_identity": "skill-1",
            "verdict": "FINDING",
            "summary": "One finding.",
            "reviewed_paths": ["repo/src/x.py"],
            "findings": [
                {
                    "finding_id": finding_id,
                    "explanation": "Defect.",
                    "evidence": [
                        {"path": "src/x.py", "sha256": "a" * 64, "line": 3}
                    ],
                    "requirement_id": requirement_id,
                }
            ],
        }
    )


def _adjudication() -> AgentAdjudicationRecord:
    return AgentAdjudicationRecord.model_validate(
        {
            "schema": "oh-goon.agent-adjudication/v1",
            "candidate_identity": "candidate-1",
            "scope_identity": "scope-1",
            "dispositions": [
                {
                    "reviewer": "reviewer-1",
                    "finding_id": "bug-1",
                    "decision": "repair",
                    "rationale": "Confirmed.",
                }
            ],
            "queue": [
                {
                    "queue_id": "queue-1",
                    "findings": [{"reviewer": "reviewer-1", "finding_id": "bug-1"}],
                    "rationale": "Fix it.",
                    "regression_expectation": "Regression test passes.",
                }
            ],
        }
    )


def test_repair_plan_binds_tasks_to_requirements() -> None:
    plan = repair_plan_from_adjudication(
        _adjudication(),
        (_review("bug-1", "R-1"),),
        plan_id="repair-1",
        revision=1,
        owner="repair-owner",
        verification_checks=(PlanTaskExecution(kind="plan", name="verify/loop"),),
    )
    assert plan.kind == "repair"
    assert len(plan.phases) == 1
    task = plan.phases[0].tasks[0]
    assert task.requirement_ids == ("R-1",)
    assert plan.requirements[0].id == "R-1"


def test_unbound_finding_cannot_authorize_repair_milestone() -> None:
    with pytest.raises(FleetPlanInvalid, match="unbound"):
        repair_plan_from_adjudication(
            _adjudication(),
            (_review("bug-1", None),),
            plan_id="repair-1",
            revision=1,
            owner="repair-owner",
            verification_checks=(PlanTaskExecution(kind="plan", name="verify/loop"),),
        )
