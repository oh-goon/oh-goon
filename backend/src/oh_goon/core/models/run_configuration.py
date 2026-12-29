"""One declarative invocation selection; Plan/Goon contracts still own behavior."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, field_serializer, field_validator, model_validator

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import AgentGoalPolicy
from oh_goon.core.models.agent_repair import AgentRepairBudget, AgentRepairDeadlines
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.fleet_plan_composition import PlanInputValue
from oh_goon.core.models.fleet_plan_isolation import CicdResourcePolicy
from oh_goon.core.models.git_sources import GitSourceSelection
from oh_goon.core.models.implementation_plan import MilestoneSelection
from oh_goon.core.models.source_authority import RepositorySourceAuthority
from oh_goon.core.template_identity import canonical_template_key

_INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")
_RepositoryPath = Annotated[str, Field(min_length=1, max_length=4096)]


class _SelectionModel(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CatalogPlanSelection(_SelectionModel):
    kind: Literal["catalog-plan"]
    name: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        try:
            return canonical_template_key(value, kind="Plan")
        except FleetPlanInvalid as exc:
            raise ValueError("catalog Plan name must use canonical category/name") from exc


class FilePlanSelection(_SelectionModel):
    kind: Literal["file-plan"]
    path: str = Field(min_length=1, max_length=4096)


class RepositoryGoonSelection(_SelectionModel):
    kind: Literal["repository-goon"]


class GitPlanSelection(GitSourceSelection):
    kind: Literal["git-plan"]
    plan: str = Field(min_length=1, max_length=500)

    @field_validator("plan")
    @classmethod
    def exact_plan(cls, value: str) -> str:
        value = GitSourceSelection.contained_path(value)
        if value == "." or value.endswith("/") or value.rsplit("/", 1)[-1] == "goon.yml":
            raise ValueError("Git Plan selection must name an exact Plan file, not a Goon")
        return value


RunSourceSelection = Annotated[
    CatalogPlanSelection | FilePlanSelection | RepositoryGoonSelection | GitPlanSelection,
    Field(discriminator="kind"),
]


class RunTargetSelection(_SelectionModel):
    kind: Literal["application"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    repository: _RepositoryPath | None = Field(default=None, exclude_if=lambda value: value is None)
    repositories: tuple[_RepositoryPath, ...] | None = Field(
        default=None, min_length=2, exclude_if=lambda value: value is None
    )
    reviewed_source: RepositorySourceAuthority | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("repository", "repositories", "kind", mode="before")
    @classmethod
    def selected_value_cannot_be_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("A selected target field cannot be null")
        return value

    @field_validator("repositories", mode="before")
    @classmethod
    def yaml_sequence(cls, value: object) -> object:
        return tuple(value) if type(value) is list else value

    @model_validator(mode="after")
    def validate_selection(self) -> RunTargetSelection:
        if self.kind == "application":
            if self.model_fields_set != {"kind"}:
                raise ValueError("An application cannot select a repository")
            return self
        if (self.repository is None) == (self.repositories is None):
            raise ValueError("target requires exactly one of repository or repositories")
        if self.reviewed_source is not None and self.repository is None:
            raise ValueError("target.reviewed_source requires one explicit repository")
        selected = self.selected_paths()
        if len(set(selected)) != len(selected):
            raise ValueError("target.repositories must contain unique repository paths")
        if any(not value.strip() or "\x00" in value or "${" in value for value in selected):
            raise ValueError("target selections must be literal directory paths")
        return self

    def selected_paths(self) -> tuple[str, ...]:
        if self.kind == "application":
            return ()
        if self.repository is not None:
            return (self.repository,)
        assert self.repositories is not None
        return self.repositories


class RunAgentSelection(_SelectionModel):
    implementation: Literal["pi", "opencode", "codex"] | None = None
    profile: str | None = Field(default=None, min_length=1, max_length=64)
    model_profile: str | None = Field(default=None, min_length=1, max_length=64)
    native_model: str | None = Field(
        default=None, min_length=1, max_length=256, exclude_if=lambda value: value is None
    )
    acceptance: str = Field(min_length=1, max_length=64)
    repository_root: str = Field(min_length=1, max_length=4096)
    skill_root: str = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def validate_connection_selection(self) -> RunAgentSelection:
        if (self.implementation is None) != (self.profile is None):
            raise ValueError("native agent selection requires implementation and profile together")
        if self.native_model is not None and self.implementation not in ("opencode", "pi"):
            raise ValueError("agent.native_model requires OpenCode or Pi")
        if self.implementation is not None and self.model_profile is not None:
            raise ValueError("native agents own model settings; model_profile is incompatible")
        return self

    def caller_inputs(self, inputs: dict[str, PlanInputValue]) -> dict[str, PlanInputValue]:
        if "acceptance" in inputs:
            raise ValueError("select acceptance only in agent.acceptance")
        return {**inputs, "acceptance": self.acceptance}


class RunRepairSelection(AgentRepairDeadlines, _SelectionModel):
    milestone: MilestoneSelection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    review_passes: int = Field(ge=1, le=32)
    write_roots: tuple[str, ...] = Field(min_length=1)

    @field_validator("write_roots", mode="before")
    @classmethod
    def yaml_sequence(cls, value: object) -> object:
        return tuple(value) if type(value) is list else value

    def budget(self) -> AgentRepairBudget:
        return AgentRepairBudget(
            max_attempts=self.review_passes,
            timeout_seconds=self.timeout_seconds,
            step_timeout_seconds=self.step_timeout_seconds,
        )


class LocalRepairSelection(RunRepairSelection):
    """Only a supervised local workflow can bind an independent goal baseline."""

    milestones: AgentGoalPolicy | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("milestones", mode="before")
    @classmethod
    def require_milestone_policy(cls, value: object) -> object:
        if value is None:
            raise ValueError("repair.milestones requires an explicit policy")
        return value


class RunConfiguration(_SelectionModel):
    version: Literal[2]
    source: RunSourceSelection
    target: RunTargetSelection
    inputs: tuple[tuple[str, PlanInputValue], ...] = Field(default=(), max_length=64)
    agent: RunAgentSelection | None = None
    repair: LocalRepairSelection | None = None
    resources: CicdResourcePolicy | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("version", mode="before")
    @classmethod
    def version_is_integer(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("run.yml version must be integer 2")
        return value

    @field_validator("inputs", mode="before", json_schema_input_type=dict[str, PlanInputValue])
    @classmethod
    def scalar_inputs(cls, value: object) -> object:
        if type(value) is not dict:
            raise ValueError("inputs must be one scalar mapping")
        for name, item in value.items():
            if type(name) is not str or _INPUT_NAME.fullmatch(name) is None:
                raise ValueError("inputs contains an invalid caller name")
            if type(item) not in (str, bool, int, type(None)):
                raise ValueError("caller values must be strings, integers, booleans or null")
            if isinstance(item, str) and ("${" in item or "\x00" in item):
                raise ValueError("caller values cannot contain interpolation or NUL")
        return tuple(value.items())

    @field_serializer("inputs")
    def serialized_inputs(
        self, values: tuple[tuple[str, PlanInputValue], ...]
    ) -> dict[str, PlanInputValue]:
        return dict(values)

    @model_validator(mode="after")
    def validate_groups(self) -> RunConfiguration:
        if self.target.kind == "application" and (
            not isinstance(self.source, FilePlanSelection)
            or self.agent is not None
            or self.repair is not None
        ):
            raise ValueError("An application requires a file Plan without Agent or repair work")
        inputs = self.caller_inputs()
        if self.repair is not None and self.agent is None:
            raise ValueError("repair requires an explicit agent selection")
        if self.repair is not None and self.repair.milestones is not None:
            goal = inputs.get("goal")
            if not isinstance(goal, str) or not goal.strip():
                raise ValueError("repair.milestones requires an explicit nonempty inputs.goal")
            if self.agent is None or not (self.agent.model_profile or self.agent.implementation):
                raise ValueError("repair.milestones requires a direct provider or native Agent")
        if self.repair is not None and self.target.reviewed_source is not None:
            raise ValueError("reviewed source selects one frozen Run, not a repair campaign")
        if self.resources is not None:
            if all(value is None for value in self.resources.model_dump().values()):
                raise ValueError("resources requires at least one numeric resource cap")
            if self.agent is not None or self.repair is not None:
                raise ValueError("whole-Run resources do not support Agent or repair execution")
        if len(self.target.selected_paths()) > 1 and (
            isinstance(self.source, RepositoryGoonSelection)
            or self.agent is not None
            or self.repair is not None
        ):
            raise ValueError("repository-goon and Agent execution require a single repository")
        return self

    def caller_inputs(self) -> dict[str, PlanInputValue]:
        values = dict(self.inputs)
        return self.agent.caller_inputs(values) if self.agent is not None else values
