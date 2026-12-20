"""Frozen, operator-selected campaign authority and untrusted milestone proposals."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.product_identity import stable_id

if TYPE_CHECKING:
    from oh_goon.core.models.fleet_plan import ResolvedCommandStep

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_StepId = Annotated[str, Field(min_length=1, max_length=80)]
_CheckIds = Annotated[tuple[_StepId, ...], Field(max_length=16)]
_Path = Annotated[str, Field(min_length=1, max_length=240)]


class AgentGoalPolicy(ImmutableModel):
    """Explicit stop conditions supplement the original Run and Step limits."""

    max_stalled_attempts: int = Field(strict=True, ge=1, le=31)
    max_seconds_without_progress: float = Field(strict=True, gt=0, le=86400, allow_inf_nan=False)
    protected_paths: tuple[_Path, ...] = Field(default=(), max_length=64)


class AgentGoalFile(ImmutableModel):
    path: _Path
    sha256: _Digest
    mode: int = Field(strict=True, ge=0, le=0o7777)
    identity_digest: _Digest


class AgentGoalCheck(ImmutableModel):
    step_id: _StepId
    digest: _Digest


def goal_check(step: ResolvedCommandStep) -> AgentGoalCheck:
    return AgentGoalCheck(
        step_id=step.step_id,
        digest=stable_id("check", step.model_dump(mode="json")).removeprefix("check-"),
    )


class AgentGoalIntent(ImmutableModel):
    """The original task is delivered by the locked Goon. Retain only its digest here."""

    policy: AgentGoalPolicy
    objective_sha256: _Digest
    files: tuple[AgentGoalFile, ...] = Field(min_length=2, max_length=96)
    regression: tuple[AgentGoalCheck, ...] = Field(min_length=1, max_length=16)
    verification: tuple[AgentGoalCheck, ...] = Field(min_length=1, max_length=16)
    review_step_ids: tuple[_StepId, ...] = Field(min_length=1)
    adjudicate_step_ids: tuple[_StepId, ...] = Field(min_length=1, max_length=1)
    repair_step_ids: tuple[_StepId, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def unique_members(self) -> Self:
        steps = (
            *self.review_step_ids,
            *self.adjudicate_step_ids,
            *self.repair_step_ids,
            *(item.step_id for item in self.regression + self.verification),
        )
        if len(set(steps)) != len(steps) or len({f.path for f in self.files}) != len(self.files):
            raise ValueError("Goal checks and protected files require distinct members")
        return self


class AgentGoalProposal(ImmutableModel):
    """The action vocabulary carries no command, permission, or verification result."""

    action: Literal["repair", "verify", "ask"]
    milestone: str = Field(min_length=1, max_length=512)
    check_ids: _CheckIds
    question: str | None = Field(default=None, min_length=1, max_length=512)

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if not self.milestone.strip() or len(set(self.check_ids)) != len(self.check_ids):
            raise ValueError("Milestones require text and unique check references")
        if (self.action == "repair") != bool(self.check_ids):
            raise ValueError("Only a proposed repair must name one or more unmet checks")
        if (self.action == "ask") != (self.question is not None) or (
            self.question is not None and not self.question.strip()
        ):
            raise ValueError("Only a decision request must include a question")
        return self


class AgentGoalProgress(ImmutableModel):
    """Complete measured check sets for one admitted candidate, in original order."""

    fleet_run_id: str = Field(min_length=1)
    candidate_identity: str = Field(min_length=1)
    scope_identity: str = Field(min_length=1)
    baseline_passed: _CheckIds
    passed: _CheckIds
    unmet: _CheckIds
    gained: _CheckIds
    regressed: _CheckIds
    best_passed: _CheckIds
    last_gain_at: AwareDatetime
    stalled_attempts: int = Field(strict=True, ge=0, le=32)
