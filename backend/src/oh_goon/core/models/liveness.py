"""Typed liveness observation contract shared by native custody owners.

A probe only observes; it never authorizes recovery, terminalization,
or process termination. Recovery independently revalidates custody
before any effect. Implementations must preserve uncertainty instead
of manufacturing a dead/alive verdict.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import Field

from oh_goon.core.models.base import ImmutableModel

LivenessVerdict = Literal["alive", "dead", "unknown"]


class LivenessRequest(ImmutableModel):
    """One identity-safe liveness question about one execution owner."""

    execution_id: str = Field(min_length=1, max_length=160)
    pid: int = Field(ge=1)
    process_identity: str = Field(min_length=1, max_length=256)


class LivenessObservation(ImmutableModel):
    """One validated native liveness observation."""

    execution_id: str = Field(min_length=1, max_length=160)
    verdict: LivenessVerdict
    source: str = Field(min_length=1, max_length=120)
    observed_at: datetime
    identity_matched: bool


class ProcessLivenessProbe(Protocol):
    """Replaceable native observation mechanism; no authority."""

    def observe(self, request: LivenessRequest) -> LivenessObservation: ...
