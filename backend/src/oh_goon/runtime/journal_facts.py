from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from oh_goon.core.models.agent_campaign_control import AgentCampaignControlReceipt
from oh_goon.core.models.agent_repair import AgentCampaignFact
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.operation import OperationReport
from oh_goon.core.models.reconciliation import (
    RepositoryEffectAcknowledgementEvidence,
    RepositoryEffectReconciliationEvidence,
)
from oh_goon.core.models.run_events import FleetRunEvent
from oh_goon.core.process_birth import ProcessBirthIdentity


@dataclass(frozen=True, slots=True)
class OperationCommitted:
    revision: int
    session_id: str
    report: OperationReport


@dataclass(frozen=True, slots=True)
class RunEventCommitted:
    revision: int
    session_id: str
    event: FleetRunEvent


@dataclass(frozen=True, slots=True)
class EffectReconciliationCommitted:
    revision: int
    session_id: str
    evidence: RepositoryEffectReconciliationEvidence


@dataclass(frozen=True, slots=True)
class EffectAcknowledgementCommitted:
    revision: int
    session_id: str
    evidence: RepositoryEffectAcknowledgementEvidence


@dataclass(frozen=True, slots=True)
class FleetOperationCommitted:
    """One atomic durable fact: operation report + accepting completion event."""

    revision: int
    session_id: str
    report: OperationReport
    event: FleetRunEvent


@dataclass(frozen=True, slots=True)
class AgentCampaignCommitted:
    revision: int
    session_id: str
    fact: AgentCampaignFact


class CampaignController(ImmutableModel):
    """Private opt-in controller custody, outside the phase/decision sequence."""

    kind: Literal["controller"] = "controller"
    campaign_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(strict=True, ge=1)
    previous_controller_revision: int = Field(strict=True, ge=0)
    recovery_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    birth: ProcessBirthIdentity
    pid_namespace: tuple[int, int]


@dataclass(frozen=True, slots=True)
class CampaignControllerCommitted:
    revision: int
    session_id: str
    fact: CampaignController


class CampaignControl(ImmutableModel):
    """A control request never impersonates a phase, a controller claim or a verdict."""

    kind: Literal["control"] = "control"
    receipt: AgentCampaignControlReceipt


@dataclass(frozen=True, slots=True)
class CampaignControlCommitted:
    revision: int
    session_id: str
    fact: CampaignControl


OperationFact = OperationCommitted | FleetOperationCommitted
JournalEntry = (
    OperationFact
    | RunEventCommitted
    | EffectReconciliationCommitted
    | EffectAcknowledgementCommitted
    | AgentCampaignCommitted
    | CampaignControllerCommitted
    | CampaignControlCommitted
)
