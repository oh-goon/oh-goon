from __future__ import annotations

import pytest
from pydantic import ValidationError

from oh_goon.core.models.agent_review import ReviewEvidence, ReviewFinding, finding_stable_id


def _finding(**overrides: object) -> ReviewFinding:
    values: dict[str, object] = {
        "finding_id": "missing-null-check",
        "explanation": "Dereference without guard.",
        "evidence": (ReviewEvidence(path="src/x.py", sha256="a" * 64, line=12),),
    }
    values.update(overrides)
    return ReviewFinding.model_validate(values)


def test_stable_id_ignores_candidate_and_explanation() -> None:
    first = _finding()
    second = _finding(explanation="Different wording, same defect.")
    assert finding_stable_id(first) == finding_stable_id(second)


def test_stable_id_changes_with_evidence_location() -> None:
    first = _finding()
    moved = _finding(evidence=(ReviewEvidence(path="src/x.py", sha256="a" * 64, line=99),))
    assert finding_stable_id(first) != finding_stable_id(moved)


def test_requirement_binding_is_optional_and_pattern_checked() -> None:
    assert _finding().requirement_id is None
    assert _finding(requirement_id="R-7").requirement_id == "R-7"
    with pytest.raises(ValidationError):
        _finding(requirement_id="bad requirement!")


def test_finding_requires_evidence() -> None:
    with pytest.raises(ValidationError):
        ReviewFinding.model_validate({"finding_id": "x", "explanation": "e", "evidence": []})


def test_compare_findings_partitions_by_stable_identity() -> None:
    from oh_goon.core.models.agent_review import compare_findings

    persistent = _finding()
    resolved = _finding(finding_id="old-bug")
    new = _finding(finding_id="new-bug")
    comparison = compare_findings((persistent, resolved), (persistent, new))
    assert comparison.persistent == (finding_stable_id(persistent),)
    assert comparison.resolved == (finding_stable_id(resolved),)
    assert comparison.new == (finding_stable_id(new),)


def test_compare_findings_ignores_explanation_changes() -> None:
    from oh_goon.core.models.agent_review import compare_findings

    comparison = compare_findings((_finding(),), (_finding(explanation="Reworded."),))
    assert comparison.persistent and not comparison.resolved and not comparison.new


def test_uncovered_requirements_requires_binding_or_clean_review() -> None:
    from oh_goon.core.models.agent_review import (
        AgentReviewRecord,
        uncovered_requirements,
    )

    finding_review = _review_obj()
    assert uncovered_requirements(("R-1", "R-2"), (finding_review,)) == ("R-2",)
    clean = AgentReviewRecord.model_validate(
        {
            "schema": "oh-goon.agent-review/v1",
            "reviewer": "reviewer-1",
            "candidate_identity": "candidate-1",
            "scope_identity": "scope-1",
            "skill_identity": "skill-1",
            "verdict": "CLEAN",
            "summary": "No findings.",
            "reviewed_paths": ["repo/src/x.py"],
        }
    )
    assert uncovered_requirements(("R-1", "R-2"), (clean,)) == ()
    assert uncovered_requirements(("R-1",), ()) == ("R-1",)


def _review_obj():
    from oh_goon.core.models.agent_review import AgentReviewRecord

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
                    "finding_id": "bug-1",
                    "explanation": "Defect.",
                    "evidence": [{"path": "src/x.py", "sha256": "a" * 64, "line": 3}],
                    "requirement_id": "R-1",
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("verdicts", "expected"),
    [
        (("CLEAN", "CLEAN"), "verification"),
        (("FINDING", "INSUFFICIENT_EVIDENCE"), "adjudicate"),
        (("CLEAN", "LEAVE_ALONE"), "incomplete"),
        ((), "incomplete"),
    ],
)
def test_review_transition_requires_actual_coverage(verdicts, expected):
    from oh_goon.core.agent_campaign_settlement import review_transition
    from oh_goon.core.models.agent_review import AgentReviewRecord

    records = [
        AgentReviewRecord(
            reviewer=str(index),
            candidate_identity="candidate",
            scope_identity="scope",
            skill_identity="skill",
            verdict=v,
            summary="review",
            reviewed_paths=("repo/code.py",),
            findings=(_finding(),) if v == "FINDING" else (),
        )
        for index, v in enumerate(verdicts)
    ]
    assert review_transition(records) == expected
