"""Structured diagnosis records between verification and repair.

A diagnosis binds one observed failure to a proposed repair scope.
The controller decides whether the evidence authorizes repair; an
agent's explanation alone is never proof of root cause. Unresolved
diagnoses are a valid, explicit outcome that blocks repair.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from oh_goon.core.models.base import ImmutableModel

DiagnosisClassification = Literal[
    "environment",
    "product",
    "verification",
    "timeout",
    "unknown",
]

DiagnosisDisposition = Literal["confirmed", "unresolved", "blocked", "rejected"]


class DiagnosisRecord(ImmutableModel):
    """One strictly typed diagnosis of a failed execution."""

    schema_version: Literal["oh-goon.diagnosis/v1"] = "oh-goon.diagnosis/v1"
    failure_ref: str = Field(min_length=1, max_length=240)
    candidate_ref: str = Field(min_length=1, max_length=240)
    classification: DiagnosisClassification
    reproduction_ref: str | None = Field(default=None, min_length=1, max_length=240)
    evidence_refs: tuple[str, ...] = Field(default=(), max_length=32)
    responsible_owner: str = Field(min_length=1, max_length=120)
    proposed_scope: tuple[str, ...] = Field(default=(), max_length=32)
    disposition: DiagnosisDisposition = "unresolved"
    expected_verification: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def validate_disposition(self) -> DiagnosisRecord:
        # A confirmed diagnosis requires reproduction evidence and a
        # repair scope; unresolved or blocked diagnoses authorize
        # nothing and must propose no scope.
        if self.disposition == "confirmed":
            if not self.reproduction_ref:
                raise ValueError("confirmed diagnoses require a reproduction_ref")
            if not self.proposed_scope:
                raise ValueError("confirmed diagnoses require a proposed_scope")
        elif self.proposed_scope:
            raise ValueError(f"{self.disposition} diagnoses must not propose a repair scope")
        return self


def diagnosis_authorizes_repair(
    record: DiagnosisRecord, *, failure_ref: str, authorized_scope: tuple[str, ...]
) -> bool:
    """Controller gate: only a confirmed diagnosis bound to the exact
    failure and inside the authorized scope may authorize repair.

    An agent's explanation alone never authorizes repair: unresolved,
    blocked, rejected, or unrelated-failure diagnoses return False,
    and a confirmed diagnosis whose proposed scope exceeds the
    authorized scope is rejected as well.
    """
    if record.disposition != "confirmed" or record.failure_ref != failure_ref:
        return False
    return bool(record.proposed_scope) and all(
        path in authorized_scope for path in record.proposed_scope
    )
