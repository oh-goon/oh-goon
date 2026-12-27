"""Bounded public observations and requests for an already supervised campaign."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from oh_goon.core.models.base import ImmutableModel

CampaignAction = Literal["pause", "resume", "cancel"]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class AgentCampaignControlRequest(ImmutableModel):
    """The preview token binds observations. It never authenticates the caller."""

    action: CampaignAction
    expected_revision: int = Field(strict=True, ge=1)
    authority_token: _Digest
    request_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


class AgentCampaignControlReceipt(AgentCampaignControlRequest):
    """Confirmation of the durable request, independent of physical cleanup."""

    campaign_id: str = Field(min_length=1, max_length=160)
    revision: int = Field(strict=True, ge=1)
    recorded_at: AwareDatetime
    active_run_id: str | None = Field(default=None, min_length=1, max_length=160)


class AgentCampaignOperator(ImmutableModel):
    """One read-only projection of the retained campaign and original Run feedback."""

    revision: int = Field(ge=0)
    authority_token: _Digest | None
    state: Literal["running", "paused", "cancel_requested", "stopped", "unavailable", "disabled"]
    allowed_actions: tuple[CampaignAction, ...]
    next_safe_action: str
    goal_summary: str | None
    goal_sha256: _Digest | None
    active_run_id: str | None
    last_milestone: str | None
    last_gain_age_seconds: _Seconds | None
    remaining_runs: int = Field(ge=0)
    remaining_seconds: _Seconds
    current_provider: str | None
    switch_reason: str | None
    review_successor_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    retry_not_before: AwareDatetime | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    final_candidate: str | None
    elapsed_seconds: _Seconds | None
    active_seconds: _Seconds | None
    waiting_seconds: _Seconds | None
    unknown_seconds: _Seconds | None
    cleanup: Literal["pending", "verified", "unresolved", "not_applicable"]
    controls: tuple[AgentCampaignControlReceipt, ...]
