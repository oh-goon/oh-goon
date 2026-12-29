"""Capture one run.yml and select existing source/target owners without execution."""

from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from pydantic import Field, ValidationError
from yaml.tokens import AliasToken, AnchorToken, TagToken

from oh_goon.core.errors import (
    FleetPlanInvalid,
    FleetPlanSourceAcquisitionRequired,
    ReviewedRepositorySourceStale,
    RunConfigurationInvalid,
)
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.caller_input_file import CallerInputFileIdentity
from oh_goon.core.models.execution_lock_models import ExecutionLock
from oh_goon.core.models.fleet_plan_composition import PlanInputValue
from oh_goon.core.models.git_sources import LockedExecutionSource
from oh_goon.core.models.implementation_plan import ImplementationPlan, MilestoneSelection
from oh_goon.core.models.repository import RepositoryCatalogEntry, RepositoryIdentity
from oh_goon.core.models.run_configuration import (
    CatalogPlanSelection,
    FilePlanSelection,
    GitPlanSelection,
    RunConfiguration,
)
from oh_goon.core.path_authority import ContainedPathSpace
from oh_goon.core.product_identity import repository_subject_instance_id
from oh_goon.core.vocabulary import FleetScope
from oh_goon.runtime.plan_templates import PlanTemplateStore
from oh_goon.runtime.template_discovery import template_package
from oh_goon.services.fleet_caller_file_freshness import (
    locate_caller_file,
    read_caller_file_bytes,
    require_caller_file_fresh,
    stat_caller_file,
)

if TYPE_CHECKING:
    from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
    from oh_goon.services.fleet_plan_source_graph import FleetPlanSourceGraph
    from oh_goon.services.locations import LocationService

MAX_RUN_CONFIGURATION_BYTES = 65536
MAX_RUN_CONFIGURATION_HANDOFF_BYTES = 256 * 1024


class _RunConfigurationHandoff(ImmutableModel):
    schema_version: Literal["run-configuration-snapshot/v1"] = "run-configuration-snapshot/v1"
    selection: RunConfiguration
    content_base64: str = Field(max_length=4 * ((MAX_RUN_CONFIGURATION_BYTES + 2) // 3))
    identity: CallerInputFileIdentity


class _RunYamlLoader(yaml.SafeLoader):
    """Strict mappings, with no implicit merge or duplicate member authority."""


def _unique_mapping(
    loader: _RunYamlLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[str, object]:
    values: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if type(key) is not str or key == "<<":
            raise RunConfigurationInvalid(
                "run.yml requires ordinary string keys; merges are prohibited",
                diagnostic_code="CONFIG_SCHEMA_INVALID",
            )
        if key in values:
            raise RunConfigurationInvalid(
                "run.yml contains a duplicate mapping key",
                diagnostic_code="CONFIG_SCHEMA_INVALID",
            )
        values[key] = loader.construct_object(value_node, deep=deep)
    return values


_RunYamlLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _regular_file(path: Path, root: Path) -> tuple[Path, str]:
    try:
        return locate_caller_file(path, root=root)
    except FleetPlanInvalid as exc:
        raise RunConfigurationInvalid(
            str(exc),
            diagnostic_code="CONFIG_PATH_INVALID",
        ) from exc


def _no_symlink_components(path: Path, *, allow_missing: bool = False) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                raise RunConfigurationInvalid(
                    "run.yml paths cannot contain symlink components",
                    diagnostic_code="CONFIG_PATH_INVALID",
                )
        except FileNotFoundError:
            if not allow_missing:
                raise RunConfigurationInvalid(
                    "run.yml selected path is unavailable", diagnostic_code="CONFIG_PATH_INVALID"
                ) from None
        except OSError as exc:
            raise RunConfigurationInvalid(
                "run.yml selected path is unavailable", diagnostic_code="CONFIG_PATH_INVALID"
            ) from exc


def require_no_symlink_target_path(path: Path, *, allow_missing: bool = False) -> None:
    """Validate a caller's unnormalized target before authoring can erase aliases."""
    try:
        _no_symlink_components(path.expanduser().absolute(), allow_missing=allow_missing)
    except RunConfigurationInvalid as exc:
        raise RunConfigurationInvalid(
            str(exc),
            diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
            fields=("target.repository",),
        ) from exc


@dataclass(frozen=True, slots=True)
class RunConfigurationSnapshot:
    selection: RunConfiguration
    content: bytes
    identity: CallerInputFileIdentity

    @property
    def relative_path(self) -> str:
        return self.identity.relative_path

    @property
    def sha256(self) -> str:
        return self.identity.sha256

    @property
    def root(self) -> Path:
        return self.identity.caller_root

    @property
    def path(self) -> Path:
        return self.root / self.identity.relative_path

    @property
    def lock_path(self) -> Path:
        return self.root / "goon.lock"

    @property
    def inputs(self) -> dict[str, PlanInputValue]:
        return self.selection.caller_inputs()

    def authority(self) -> CallerInputFileIdentity:
        return self.identity

    def external_artifacts(self) -> tuple[tuple[str, bytes], ...]:
        return ((self.identity.relative_path, self.content),)

    def require_fresh(self) -> None:
        try:
            require_caller_file_fresh(self.identity)
        except FleetPlanInvalid as exc:
            raise RunConfigurationInvalid(str(exc)) from exc

    def source_path(
        self,
        repository_path: Path | None = None,
        *,
        plan_templates: PlanTemplateStore | None = None,
        acquired_plan: Path | None = None,
    ) -> Path:
        source = self.selection.source
        if isinstance(source, GitPlanSelection):
            if acquired_plan is None:
                raise FleetPlanSourceAcquisitionRequired(
                    "Git Plan source acquisition requires explicit workflow preparation; "
                    "inspect its contract first with 'oh-goon workflow inspect run.yml --acquire'"
                )
            return acquired_plan
        if isinstance(source, CatalogPlanSelection):
            store = plan_templates or PlanTemplateStore()
            _, directory = template_package(
                store.root, source.name, source_name="plan.yml", kind="Plan"
            )
            return directory / "plan.yml"
        if isinstance(source, FilePlanSelection):
            if Path(source.path).name == "goon.yml":
                raise RunConfigurationInvalid(
                    "file-plan selects a Plan; select the target root Goon with repository-goon",
                    diagnostic_code="CONFIG_SCHEMA_INVALID",
                    fields=("source.path",),
                )
            if Path(source.path).is_absolute():
                raise RunConfigurationInvalid(
                    "file-plan.path must be relative to the workflow root",
                    diagnostic_code="CONFIG_PATH_INVALID",
                )
            return _regular_file(Path(source.path), self.root)[0]
        if repository_path is None:
            raise RunConfigurationInvalid(
                "repository-goon requires the explicitly registered repository",
                diagnostic_code="CONFIG_PATH_INVALID",
            )
        return _regular_file(Path("goon.yml"), repository_path)[0]

    def agent_repository_root(self) -> Path | None:
        if self.selection.agent is None:
            return None
        root = Path(self.selection.agent.repository_root)
        if not root.is_absolute() or ".." in root.parts:
            raise RunConfigurationInvalid(
                "agent.repository_root must be an explicit absolute directory",
                diagnostic_code="CONFIG_PATH_INVALID",
            )
        _no_symlink_components(root)
        if not root.is_dir():
            raise RunConfigurationInvalid(
                "agent.repository_root must be an existing directory",
                diagnostic_code="CONFIG_PATH_INVALID",
            )
        return root

    def agent_skill_root(self) -> Path | None:
        if self.selection.agent is None:
            return None
        selected = Path(self.selection.agent.skill_root)
        if selected.is_absolute() or ".." in selected.parts:
            raise RunConfigurationInvalid(
                "agent.skill_root must be contained in the workflow root",
                diagnostic_code="CONFIG_PATH_INVALID",
            )
        root = self.root / selected
        _no_symlink_components(root)
        if not root.is_dir():
            raise RunConfigurationInvalid(
                "agent.skill_root must be an existing directory",
                diagnostic_code="CONFIG_PATH_INVALID",
            )
        return root

    def validate_authoring_paths(self) -> tuple[Path | None, Path | None]:
        """Validate known caller roots before acquisition or target registration."""
        self.require_fresh()
        repository_root, skill_root = self.agent_repository_root(), self.agent_skill_root()
        if self.selection.repair is not None:
            from oh_goon.integrations.agent_patch_apply import validate_write_roots

            try:
                validate_write_roots(self.selection.repair.write_roots)
            except FleetPlanInvalid as exc:
                raise RunConfigurationInvalid(
                    "repair requires explicit contained write roots",
                    diagnostic_code="CONFIG_SCHEMA_INVALID",
                    fields=("repair.write_roots",),
                ) from exc
        return repository_root, skill_root


@dataclass(frozen=True, slots=True)
class RunConfigurationLockObservation:
    """One bounded existing-lock observation, without execution freshness authority."""

    status: Literal["absent", "unavailable", "captured"]
    lock: ExecutionLock | None = None


@dataclass(frozen=True, slots=True)
class NormalizedRunConfiguration:
    snapshot: RunConfigurationSnapshot
    repositories: tuple[RepositoryIdentity, ...]
    plan_path: Path
    repository_instances: tuple[tuple[str, str], ...] = ()
    registrations: tuple[bool, ...] = ()
    lock_observation: RunConfigurationLockObservation | None = None

    @property
    def repository(self) -> RepositoryIdentity:
        if len(self.repositories) != 1:
            raise RunConfigurationInvalid("This selection requires a single repository context")
        return self.repositories[0]

    @property
    def resolution_repository(self) -> Path | None:
        return self.repositories[0].path if len(self.repositories) == 1 else None

    @property
    def repository_instance_ids(self) -> dict[str, str] | None:
        return dict(self.repository_instances) if self.repository_instances else None

    @property
    def repository_instance_id(self) -> str:
        repository = self.repository
        return dict(self.repository_instances)[repository.repository_id]

    @property
    def registered(self) -> bool:
        return bool(self.repositories) and all(self.registrations)

    @property
    def application_target(self) -> bool:
        return self.snapshot.selection.target.kind == "application"

    @property
    def inputs(self) -> dict[str, PlanInputValue]:
        return self.snapshot.inputs


@dataclass(frozen=True, slots=True)
class RunConfigurationTarget:
    """One selected path plus observed scope; this is not execution admission."""

    repository: RepositoryIdentity
    registered: bool
    repository_instance_id: str


def require_reviewed_source_authoring_layout(
    snapshot: RunConfigurationSnapshot, repository: Path
) -> None:
    """A reviewed source cannot contain the selection/lock that bind its own digest."""
    if snapshot.path.is_relative_to(repository) or snapshot.lock_path.is_relative_to(repository):
        raise RunConfigurationInvalid(
            "Source review requires workflow authoring outside the selected repository",
            diagnostic_code="CONFIG_REVIEWED_SOURCE_LAYOUT",
            fields=("target.reviewed_source",),
        )


def _target_paths(
    snapshot: RunConfigurationSnapshot, target_root: Path | None = None
) -> tuple[Path, ...]:
    literals = snapshot.selection.target.selected_paths()
    field = "target.repository" if len(literals) == 1 else "target.repositories"
    paths: list[Path] = []
    for value in literals:
        literal = Path(value)
        selected = literal if literal.is_absolute() else (target_root or snapshot.root) / literal
        # Check before collapsing '..': an alias followed by traversal is still an alias.
        selected = selected.absolute()
        if target_root is not None:
            # Only the initializer's explicit logical output base can be absent.
            selected = Path(os.path.abspath(selected))
        try:
            _no_symlink_components(selected)
        except RunConfigurationInvalid as exc:
            raise RunConfigurationInvalid(
                str(exc),
                diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                fields=(field,),
            ) from exc
        selected = Path(os.path.abspath(selected))
        if not selected.is_dir():
            raise RunConfigurationInvalid(
                "Every target path must select an existing directory",
                diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                fields=(field,),
            )
        paths.append(selected)
    if len(set(paths)) != len(paths):
        raise RunConfigurationInvalid(
            "target.repositories must select distinct canonical repository paths",
            diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
            fields=("target.repositories",),
        )
    return tuple(paths)


def resolve_run_configuration_targets(
    snapshot: RunConfigurationSnapshot,
    *,
    target_root: Path | None = None,
) -> tuple[RunConfigurationTarget, ...]:
    """Resolve the entire authored set from one observation of the League scope."""
    from oh_goon.runtime.state import LocalState
    from oh_goon.services.repository_discovery import RepositoryDiscoveryService

    paths = _target_paths(snapshot, target_root)
    if snapshot.selection.target.kind == "application":
        if target_root is not None:
            raise RunConfigurationInvalid("Application Runs cannot redirect the target root")
        return ()
    if snapshot.selection.target.reviewed_source is not None:
        require_reviewed_source_authoring_layout(snapshot, paths[0])
    field = "target.repository" if len(paths) == 1 else "target.repositories"
    try:
        locations, exclusions = LocalState.inspect_configuration_scope()
    except sqlite3.Error as exc:
        raise RunConfigurationInvalid(
            "Existing local scope is unavailable; inspect local-state compatibility before preparation",
            diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
            fields=(field,),
        ) from exc
    discovery = RepositoryDiscoveryService()
    targets = []
    for selected in paths:
        if str(selected) in exclusions:
            raise RunConfigurationInvalid(
                "A selected repository is excluded from the current League",
                diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                fields=(field,),
            )
        containing = discovery.containing_git_root(locations, selected)
        registered = selected in locations or containing == selected
        if selected not in locations and containing is not None and containing != selected:
            raise RunConfigurationInvalid(
                "Every target path must select the exact repository root",
                diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                fields=(field,),
            )
        instance_id = repository_subject_instance_id(selected)
        reviewed = snapshot.selection.target.reviewed_source
        if reviewed is not None and reviewed.subject_instance_id != instance_id:
            raise ReviewedRepositorySourceStale(
                "Selected repository differs from the reviewed source subject"
            )
        targets.append(
            RunConfigurationTarget(
                RepositoryIdentity.model_validate({"path": selected}),
                registered,
                instance_id,
            )
        )
    snapshot.require_fresh()
    return tuple(targets)


def resolve_run_configuration_target(
    snapshot: RunConfigurationSnapshot,
    *,
    target_root: Path | None = None,
) -> RunConfigurationTarget:
    """Require a singular context instead of inventing a primary repository."""
    targets = resolve_run_configuration_targets(snapshot, target_root=target_root)
    if len(targets) != 1:
        raise RunConfigurationInvalid("This selection requires a single repository context")
    return targets[0]


def register_run_configuration_target(
    snapshot: RunConfigurationSnapshot,
    target: RunConfigurationTarget,
    locations: LocationService,
    *,
    target_root: Path | None = None,
    targets: tuple[RunConfigurationTarget, ...] | None = None,
) -> dict[str, str]:
    """Register one member only after revalidating the entire incoming target set."""
    from oh_goon.services.repository_discovery import RepositoryDiscoveryService

    selected_targets = targets if targets is not None else (target,)
    if target not in selected_targets:
        raise RunConfigurationInvalid("Registration target is outside the selected repository set")

    def validate(folders: tuple[Path, ...], exclusions: frozenset[str]) -> None:
        paths = _target_paths(snapshot, target_root)
        if paths != tuple(item.repository.path for item in selected_targets):
            raise RunConfigurationInvalid("The selected repository set changed before registration")
        for selected, member in zip(paths, selected_targets, strict=True):
            if repository_subject_instance_id(selected) != member.repository_instance_id:
                raise RunConfigurationInvalid("A selected repository changed before registration")
            if str(selected) in exclusions:
                raise RunConfigurationInvalid(
                    "A selected repository is excluded from the current League",
                    diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                    fields=("target.repository" if len(paths) == 1 else "target.repositories",),
                )
            if (
                selected not in folders
                and RepositoryDiscoveryService().containing_git_root((selected,), selected)
                != selected
            ):
                raise RunConfigurationInvalid(
                    "Automatic registration requires exact Git roots; filesystem subjects require explicit League registration",
                    diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                    fields=("target.repository" if len(paths) == 1 else "target.repositories",),
                )
        snapshot.require_fresh()

    return locations.register_target(target.repository.path, validate=validate)


def require_run_configuration_registration_target(target: RunConfigurationTarget) -> None:
    """Reject a known invalid automatic registration before runtime initialization."""
    from oh_goon.services.repository_discovery import RepositoryDiscoveryService

    selected = target.repository.path
    if (
        not target.registered
        and RepositoryDiscoveryService().containing_git_root((selected,), selected) != selected
    ):
        raise RunConfigurationInvalid(
            "Automatic registration requires an exact Git root; filesystem subjects require explicit League registration",
            diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
            fields=("target.repository",),
        )


def encode_run_configuration_snapshot(snapshot: RunConfigurationSnapshot) -> bytes:
    """Serialize the original captured selection; this payload grants no execution authority."""
    if (
        len(snapshot.content) > MAX_RUN_CONFIGURATION_BYTES
        or hashlib.sha256(snapshot.content).hexdigest() != snapshot.identity.sha256
    ):
        raise RunConfigurationInvalid("Captured run configuration bytes differ from their identity")
    payload = (
        _RunConfigurationHandoff(
            selection=snapshot.selection,
            content_base64=base64.b64encode(snapshot.content).decode("ascii"),
            identity=snapshot.identity,
        )
        .model_dump_json(exclude_computed_fields=True)
        .encode("utf-8")
    )
    if len(payload) > MAX_RUN_CONFIGURATION_HANDOFF_BYTES:
        raise RunConfigurationInvalid("Captured run configuration handoff exceeds its bound")
    return payload


def decode_run_configuration_snapshot(payload: bytes) -> RunConfigurationSnapshot:
    """Verify bounded transport without rereading or reinterpreting caller YAML."""
    if len(payload) > MAX_RUN_CONFIGURATION_HANDOFF_BYTES:
        raise RunConfigurationInvalid("Captured run configuration handoff exceeds its bound")
    try:
        captured = _RunConfigurationHandoff.model_validate_json(payload)
        content = base64.b64decode(captured.content_base64, validate=True)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RunConfigurationInvalid("Captured run configuration handoff is invalid") from exc
    if (
        len(content) > MAX_RUN_CONFIGURATION_BYTES
        or hashlib.sha256(content).hexdigest() != captured.identity.sha256
    ):
        raise RunConfigurationInvalid("Captured run configuration bytes differ from their identity")
    return RunConfigurationSnapshot(captured.selection, content, captured.identity)


def select_implementation_milestone(
    snapshot: RunConfigurationSnapshot, path: Path | None, phase: str | None, allow_final: bool
) -> MilestoneSelection | None:
    repair = snapshot.selection.repair
    if path is None and phase is None and repair and repair.milestone:
        return repair.milestone.model_copy(update={"allow_final_qualification": allow_final})
    if path is None and phase is None and not allow_final:
        return None
    if repair is None or repair.milestone is not None or not path or not phase:
        raise FleetPlanInvalid(
            "Select exactly one implementation plan and phase for a bounded campaign"
        )
    return MilestoneSelection(
        plan=load_implementation_plan(path), phase_id=phase, allow_final_qualification=allow_final
    )


def load_implementation_plan(path: Path) -> ImplementationPlan:
    from oh_goon.integrations.fleet_plan_compilation import parse_fleet_yaml_document

    selected = path.absolute()
    try:
        data = read_caller_file_bytes(selected, expected=stat_caller_file(selected))
        document = parse_fleet_yaml_document(data.decode("utf-8"), source=selected.name)
        return ImplementationPlan.model_validate(document.payload)
    except (OSError, ValueError, RecursionError) as error:
        raise FleetPlanInvalid("Invalid implementation plan") from error


def load_run_configuration(path: Path) -> RunConfigurationSnapshot:
    """Read one bounded stable byte cut; downstream operations transport its authority."""
    selected_path = path.absolute()
    if ".." in selected_path.parts:
        raise RunConfigurationInvalid(
            "run.yml path cannot contain parent traversal", diagnostic_code="CONFIG_PATH_INVALID"
        )
    _no_symlink_components(selected_path)
    if selected_path.is_dir():
        selected_path /= "run.yml"
        _no_symlink_components(selected_path)
    root = selected_path.parent
    selected, relative = _regular_file(selected_path, root)
    before = stat_caller_file(selected)
    try:
        data = read_caller_file_bytes(selected, expected=before)
    except FleetPlanInvalid as exc:
        raise RunConfigurationInvalid(str(exc), diagnostic_code="CONFIG_PATH_INVALID") from exc
    try:
        content = data.decode("utf-8", errors="strict")
        if any(
            isinstance(token, (AliasToken, AnchorToken, TagToken)) for token in yaml.scan(content)
        ):
            raise RunConfigurationInvalid(
                "run.yml aliases, anchors and custom tags are prohibited",
                diagnostic_code="CONFIG_SCHEMA_INVALID",
            )
        payload = yaml.load(content, Loader=_RunYamlLoader)
        selection = RunConfiguration.model_validate(payload)
    except ValidationError as exc:
        fields = tuple(
            ".".join(
                str(part)
                for part in error["loc"]
                if part not in {"catalog-plan", "file-plan", "repository-goon", "git-plan"}
            )
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise RunConfigurationInvalid(
            "run.yml is invalid; correct the named version 2 selection fields",
            diagnostic_code="CONFIG_SCHEMA_INVALID",
            fields=fields,
        ) from exc
    except (UnicodeError, yaml.YAMLError, RecursionError) as exc:
        raise RunConfigurationInvalid(
            "run.yml must contain valid UTF-8 safe YAML", diagnostic_code="CONFIG_SCHEMA_INVALID"
        ) from exc
    after = stat_caller_file(selected)
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise RunConfigurationInvalid("run.yml changed during source capture")
    identity = CallerInputFileIdentity(
        caller_root=root,
        relative_path=relative,
        sha256=hashlib.sha256(data).hexdigest(),
        source_device=before.st_dev,
        source_inode=before.st_ino,
    )
    return RunConfigurationSnapshot(selection, data, identity)


def _configuration_repositories(
    snapshot: RunConfigurationSnapshot,
    repositories: Iterable[RepositoryIdentity | RepositoryCatalogEntry],
) -> tuple[RepositoryIdentity, ...]:
    paths = _target_paths(snapshot)
    if snapshot.selection.target.kind == "application":
        snapshot.require_fresh()
        return ()
    matches: dict[Path, list[RepositoryIdentity]] = {path: [] for path in paths}
    for entry in repositories:
        if isinstance(entry, RepositoryIdentity):
            repository = entry
        else:
            if entry.scope is not FleetScope.INCLUDED:
                continue
            repository = entry.repository
        if repository.path in matches:
            matches[repository.path].append(repository)
    if any(len(entries) != 1 for entries in matches.values()):
        raise RunConfigurationInvalid(
            "run.yml target must name exactly one included registered repository for every selected path",
            diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
            fields=("target.repository" if len(paths) == 1 else "target.repositories",),
        )
    snapshot.require_fresh()
    snapshot.validate_authoring_paths()
    return tuple(matches[path][0] for path in paths)


def _repository_instances(
    repositories: tuple[RepositoryIdentity, ...],
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (repository.repository_id, repository_subject_instance_id(repository.path))
        for repository in repositories
    )


def normalize_run_configuration(
    snapshot: RunConfigurationSnapshot,
    repositories: Iterable[RepositoryIdentity | RepositoryCatalogEntry],
    *,
    plan_templates: PlanTemplateStore | None = None,
    acquired_plan: Path | None = None,
) -> NormalizedRunConfiguration:
    """Select the explicit complete set; discovery and execution remain original owners."""
    selected = _configuration_repositories(snapshot, repositories)
    instances = _repository_instances(selected)
    source = snapshot.source_path(
        selected[0].path if len(selected) == 1 else None,
        plan_templates=plan_templates,
        acquired_plan=acquired_plan,
    )
    return NormalizedRunConfiguration(snapshot, selected, source, instances)


def capture_run_configuration_source(
    snapshot: RunConfigurationSnapshot,
    repositories: Iterable[RepositoryIdentity | RepositoryCatalogEntry],
    resolver: FleetPlanResolver,
    *,
    acquire: bool = False,
    allow_network: bool = False,
    update: bool = False,
    update_applications: bool = False,
    targets: tuple[RunConfigurationTarget, ...] | None = None,
    source_graph: FleetPlanSourceGraph | None = None,
    allow_source_materialization: bool = True,
) -> tuple[NormalizedRunConfiguration, FleetPlanSourceGraph]:
    """Acquire only explicitly, then capture one original source graph before closing Git."""
    from oh_goon.core.errors import ExecutionLockRejected
    from oh_goon.core.execution_lock_identity import verify_execution_lock
    from oh_goon.integrations.git_source_preparation import prepare_git_source
    from oh_goon.services.execution_lock_persistence import (
        MAX_EXECUTION_LOCK_BYTES,
        parse_execution_lock,
    )

    selected = (
        tuple(target.repository for target in targets)
        if targets is not None
        else _configuration_repositories(snapshot, repositories)
    )
    instances = (
        tuple(
            (target.repository.repository_id, target.repository_instance_id) for target in targets
        )
        if targets is not None
        else _repository_instances(selected)
    )
    # An already captured target cannot silently rebound before native acquisition.
    if targets is not None:
        if not targets and snapshot.selection.target.kind != "application":
            raise RunConfigurationInvalid("A repository selection requires its captured targets")
        if targets and snapshot.selection.target.kind == "application":
            raise RunConfigurationInvalid("An application cannot use captured repository targets")
        if _repository_instances(selected) != instances:
            raise RunConfigurationInvalid("A selected repository changed before source acquisition")
        snapshot.require_fresh()

    def normalized(plan: Path) -> NormalizedRunConfiguration:
        return NormalizedRunConfiguration(
            snapshot,
            selected,
            plan,
            repository_instances=instances,
            registrations=tuple(target.registered for target in targets)
            if targets is not None
            else (),
            lock_observation=lock_observation,
        )

    locked: tuple[LockedExecutionSource, ...] | None = ()
    lock_present = snapshot.lock_path.exists() or snapshot.lock_path.is_symlink()
    lock_observation = RunConfigurationLockObservation("absent")
    if not lock_present and allow_network and not acquire:
        raise ExecutionLockRejected(
            "Locked execution requires goon.lock before source acquisition; explicitly prepare run.yml",
            reason="missing",
        )
    if lock_present:
        try:
            lock_path, _ = locate_caller_file(snapshot.lock_path, root=snapshot.root)
            lock_bytes = read_caller_file_bytes(
                lock_path, expected=stat_caller_file(lock_path), max_bytes=MAX_EXECUTION_LOCK_BYTES
            )
            lock = parse_execution_lock(lock_bytes.decode("utf-8"))
            lock_observation = RunConfigurationLockObservation("captured", lock)
            verify_execution_lock(lock, lock)
            locked = lock.execution_sources
        except (FleetPlanInvalid, OSError, UnicodeError, ValueError) as exc:
            if lock_observation.lock is None:
                lock_observation = RunConfigurationLockObservation("unavailable")
            if acquire or allow_network:
                if isinstance(exc, ExecutionLockRejected):
                    raise
                raise ExecutionLockRejected(
                    "Existing goon.lock is unavailable or invalid; restore its source pins before locking",
                    reason="unreadable",
                ) from exc
            locked = None
        else:
            if not acquire and allow_network:
                expected = next(
                    (item.digest for item in lock.external if item.path == snapshot.relative_path),
                    None,
                )
                if expected != "sha256:" + snapshot.sha256:
                    raise ExecutionLockRejected(
                        "run.yml changed from goon.lock; explicitly lock the current selection before acquisition",
                        reason="configuration_changed",
                    )
    selection = snapshot.selection.source
    if isinstance(selection, GitPlanSelection):
        if not allow_source_materialization:
            raise FleetPlanSourceAcquisitionRequired(
                "Passive preview cannot materialize Git Plan source, including cached pins; "
                "inspect with explicit --acquire or select local source for passive preview"
            )
        if (
            update
            and not update_applications
            and any(
                pin.kind == "application" and (pin.git, pin.ref) == (selection.git, selection.ref)
                for pin in locked or ()
            )
        ):
            raise FleetPlanInvalid(
                "Git Plan refresh conflicts with a retained application; explicitly refresh both selections"
            )
        if locked is None:
            raise FleetPlanInvalid(
                "Existing goon.lock is unavailable or invalid; restore its source pins before acquisition"
            )
        frozen = next(
            (
                item
                for item in locked
                if item.kind == "plan"
                and (item.git, item.ref, item.path, item.plan)
                == (selection.git, selection.ref, selection.path, selection.plan)
            ),
            None,
        )
        if frozen is None and not acquire:
            raise FleetPlanSourceAcquisitionRequired(
                "Git Plan source acquisition requires explicit workflow preparation; "
                "inspect its contract first with 'oh-goon workflow inspect run.yml --acquire'"
            )
        pinned = frozen or next(
            (item for item in locked if (item.git, item.ref) == (selection.git, selection.ref)),
            None,
        )
        with prepare_git_source(
            selection.git,
            selection.ref,
            commit=pinned.commit if pinned is not None and not update else None,
            allow_network=allow_network,
        ) as (checkout, commit):
            root = ContainedPathSpace.from_root(checkout).resolve_from(
                checkout,
                selection.path,
                label="Git example authoring root",
                kind="directory",
                require_exists=True,
            )
            plan = ContainedPathSpace.from_root(root).resolve_from(
                root, selection.plan, label="Git example Plan", kind="file", require_exists=True
            )
            if plan.name == "goon.yml":
                raise FleetPlanInvalid("Git Plan selection must name a Plan, not a Goon")
            provenance = LockedExecutionSource(
                **selection.model_dump(exclude={"kind"}), kind="plan", commit=commit
            )
            graph = resolver.analyze_source(
                plan,
                containment_root=root,
                plan_source=provenance,
                locked_sources=locked,
                acquire_sources=acquire,
                update_goons=update,
                update_applications=update_applications,
                allow_source_network=allow_network,
                allow_source_materialization=allow_source_materialization,
            )
            return normalized(plan), graph
    plan = snapshot.source_path(selected[0].path if len(selected) == 1 else None)
    application = snapshot.authority() if snapshot.selection.target.kind == "application" else None
    if source_graph is not None:
        if source_graph.root.path != plan or source_graph.application_target != application:
            raise FleetPlanInvalid("Captured source graph does not match the selected Plan")
        return normalized(plan), source_graph
    graph = resolver.analyze_source(
        plan,
        application_target=application,
        locked_sources=locked,
        acquire_sources=acquire,
        update_goons=update,
        update_applications=update_applications,
        allow_source_network=allow_network,
        allow_source_materialization=allow_source_materialization,
    )
    if graph.application_target:
        from oh_goon.core.models.git_sources import LocalApplicationSource
        from oh_goon.core.path_layouts import ApplicationStatePathLayout
        from oh_goon.runtime.database import default_database_path

        database = default_database_path()
        layout = ApplicationStatePathLayout.from_database(database)
        for project in graph.projects():
            origin = project.identity.application
            if not isinstance(origin, LocalApplicationSource):
                continue
            root = Path(origin.path)
            if snapshot.lock_path.is_relative_to(root) or snapshot.path.is_relative_to(root):
                raise RunConfigurationInvalid(
                    "Application source cannot contain the caller file or lock"
                )
            if database.is_relative_to(root) or any(
                path.resolve().is_relative_to(root) or root.is_relative_to(path.resolve())
                for path in (layout.content_store, layout.run_workspaces)
            ):
                raise RunConfigurationInvalid(
                    "Application source and execution state must be separate"
                )
    return normalized(plan), graph
