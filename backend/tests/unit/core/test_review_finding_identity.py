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
