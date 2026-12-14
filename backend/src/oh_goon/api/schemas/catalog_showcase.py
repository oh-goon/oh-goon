"""Explicit UI selections; producer evidence and execution policy are server-owned."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from oh_goon_catalog_renderer import CatalogCandidate
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from oh_goon.core.models.source_authority import RepositorySourceAuthority


class CatalogExploreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_repository_instance_id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=512)
    path: str | None = Field(default=None, min_length=1, max_length=500)
    qualname: str | None = Field(default=None, min_length=1)
    expected_source_authority_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def require_bound_selection(self) -> CatalogExploreRequest:
        if (self.qualname is None) != (self.expected_source_authority_id is None) or (
            self.qualname is not None and self.path is None
        ):
            raise ValueError("A symbol selection requires its file and observed source identity")
        return self


class CatalogNavigationProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_repository_instance_id: str = Field(min_length=1)
    expected_source_authority_id: str | None = Field(default=None, min_length=1)
    path: str | None = Field(default=None, min_length=1, max_length=500)
    targets: tuple[Annotated[str, Field(min_length=1, max_length=1500)], ...] | None = Field(
        default=None, min_length=1, max_length=16
    )
    limit: int | None = Field(default=None, ge=1, le=16, strict=True)

    @model_validator(mode="after")
    def require_bound_selection(self) -> CatalogNavigationProfileRequest:
        if self.targets is not None:
            if self.expected_source_authority_id is None:
                raise ValueError("Exact symbol profiles require their observed source identity")
            if self.path is not None or self.limit is not None:
                raise ValueError("Choose exact symbols or a bounded area profile")
        return self


class CatalogPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_authority: RepositorySourceAuthority
    candidate: CatalogCandidate

    @field_validator("candidate", mode="before")
    @classmethod
    def exact_candidate(cls, value: object) -> CatalogCandidate:
        return (
            value if isinstance(value, CatalogCandidate) else CatalogCandidate.from_mapping(value)
        )


class CatalogRunRequest(CatalogPreviewRequest):
    expected_plan_id: str = Field(min_length=1)
    expected_plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_execution_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    fleet_run_id: str = Field(min_length=1, max_length=160)


class RunArtifactExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_id: str = Field(min_length=1)
    step_id: str = Field(min_length=1, max_length=160)
    path: str = Field(min_length=1, max_length=500)
    destination: Path

    @field_validator("destination")
    @classmethod
    def absolute_destination(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("Select an absolute local destination file")
        return value
