from __future__ import annotations

import os
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping, Protocol

from oh_goon.core.errors import ExecutorPlacementLost, FleetPlanInvalid
from oh_goon.core.models.agent_providers import ResolvedNativeAgent
from oh_goon.core.models.agent_repair import AgentRepairContext
from oh_goon.core.models.execution_materialization import ExecutionMaterialization
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_evidence import PlanIsolationBackendEvidence
from oh_goon.core.models.fleet_plan_execution_policy import CicdExecutionPolicy
from oh_goon.core.models.fleet_plan_isolation import (
    CicdResourcePolicy,
    IsolationBackendCapabilities,
    isolation_requirements,
)
from oh_goon.core.models.lace_trusted_local import TrustedLocalRunConsent
from oh_goon.core.models.lace_trusted_local import TrustedLocalRunScope as TrustedLocalRunScope
from oh_goon.core.models.pi_session_storage import PiSessionDirectoryPin
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_admission import ExplicitRepositoryScope, StrictFleetExecutionAdmission
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.models.termination import TerminationSignal
from oh_goon.core.ports.diagnostics import DiagnosticEmitter
from oh_goon.core.ports.local_lace_intent import LocalLaceIntentReservation
from oh_goon.core.ports.original_mount_intent import OriginalSandboxMount
from oh_goon.core.vocabulary import FleetRunSource
from oh_goon.engine.command import (
    CommandOutputObserver,
    CommandProcessObserver,
    CommandResult,
    run_command,
)
from oh_goon.engine.command_supervision import CommandRuntimeSupervision
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.git import workspace_metadata_git_environment
from oh_goon.integrations.agent_provider_client import require_provider_key_file_separation
from oh_goon.integrations.fleet_plan_environment import direct_plan_environment
from oh_goon.integrations.fleet_plan_lace_policy import require_policy_aware_lace_backend
from oh_goon.integrations.fleet_plan_run import FleetPlanStepAttempt
from oh_goon.integrations.source_snapshot import SourceSnapshotBinding, verify_clean_source_snapshot

MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM = 1024 * 1024

if TYPE_CHECKING:
    from oh_goon.engine.command import CommandInputSource, CommandTerminal
    from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation


@dataclass(frozen=True, slots=True)
class StandardReadOnlyMount:
    """One explicitly selected native runtime, configuration or Skill input."""

    source: Path
    target: PurePosixPath

    def __post_init__(self) -> None:
        if not self.source.is_absolute() or not self.target.is_absolute():
            raise FleetPlanInvalid("Standard sandbox mounts require absolute paths")
        if ".." in self.target.parts or str(self.target) == "/":
            raise FleetPlanInvalid("Standard sandbox mount target is unsafe")
        object.__setattr__(self, "source", self.source.resolve(strict=True))


def native_catalog_mounts(selected: ResolvedNativeAgent) -> tuple[StandardReadOnlyMount, ...]:
    """Expose the selected CLI release and its admission-bound interpreter only."""
    definition = selected.definition
    if not definition.executable:
        raise FleetPlanInvalid("Native catalog requires a bound executable")
    root = Path(definition.runtime_roots[0] if definition.runtime_roots else definition.executable)
    program = StandardReadOnlyMount(root, PurePosixPath("/opt/native") / selected.agent)
    if selected.cli_state is not None and selected.cli_state.node_runtime is not None:
        node, _digest = selected.cli_state.node_runtime
        return program, StandardReadOnlyMount(Path(node), PurePosixPath("/usr/bin/node"))
    return (program,)


@dataclass(frozen=True, slots=True)
class StandardIsolatedProcessRequest:
    """Ordinary admitted host workload with concrete filesystem/IP restrictions.

    The caller retains the original workspace lease and supplies its verifier.
    This transports existing authority; it creates no strict custody or signer
    evidence and cannot be used to bypass the strict request's checks.
    """

    workspace: Path
    argv: tuple[str, ...]
    cwd: Path
    env: Mapping[str, str] = field(repr=False)
    backend_configuration_id: str
    require_workspace_current: Callable[[], None] = field(repr=False)
    read_only_mounts: tuple[StandardReadOnlyMount, ...] = ()
    broker_directory: Path | None = None
    private_configuration_directory: Path | None = None
    terminal: CommandTerminal | None = field(default=None, repr=False)
    input_data: bytes | None = field(default=None, repr=False)
    input_source: CommandInputSource | None = field(default=None, repr=False)
    resources: CicdResourcePolicy = field(default_factory=CicdResourcePolicy)
    read_only_workspace: bool = False
    allowed_write_roots: tuple[Path, ...] = ()
    host_network: bool = False
    catalog_agent: ResolvedNativeAgent | None = None
    catalog_write: AgentRepairContext | None = None
    protected_execution: bool = False
    retain_output_tail: bool = False
    preserve_stdout_whitespace: bool = False
    termination_requested: Callable[[], TerminationSignal | None] | None = field(
        default=None, repr=False
    )
    workspace_materialization: ExecutionMaterialization | None = None
    workspace_directory_fd: int | None = field(default=None, repr=False)
    pi_session_directory: PiSessionDirectoryPin | None = field(default=None, repr=False)
    read_only_mount_cwd: PurePosixPath | None = None
    agent_files: frozenset[str] | None = None

    @property
    def native_state_paths(self) -> tuple[Path, ...]:
        """Only the selected networked CLI has access to its own state."""
        state = self.catalog_agent.cli_state if self.catalog_agent is not None else None
        if state is None:
            return ()
        inputs = tuple(Path(file[0]) for file in state.configuration)
        inputs += tuple(Path(file[0]) for file in state.credentials)
        return (*inputs, Path(state.account)) if state.account else inputs

    def require_catalog_submission(self) -> None:
        """A networked CLI submission is never a general-purpose command grant."""
        from oh_goon.integrations.agent_native_execution import native_catalog_command

        selected = self.catalog_agent
        authority = self.catalog_write
        if authority is not None and (
            authority.phase != "implementation"
            or not authority.write_roots
            or self.allowed_write_roots
            != tuple(self.workspace / root for root in authority.write_roots)
        ):
            raise FleetPlanInvalid("Native writer differs from the authorized implementation scope")
        if (
            selected is None
            or not self.host_network
            or not self.protected_execution
            or not self.read_only_workspace
            or self.workspace_materialization is not None
            or self.backend_configuration_id != selected.backend_configuration_id
            or self.read_only_mounts != native_catalog_mounts(selected)
            or self.broker_directory is not None
            or (self.allowed_write_roots and authority is None)
            or self.terminal is not None
            or self.private_configuration_directory is not None
            or self.pi_session_directory is not None
            or self.read_only_mount_cwd is not None
            or self.input_source is not None
            or self.cwd != self.workspace
        ):
            raise FleetPlanInvalid(
                "Native catalog execution requires isolated stdin without workspace or mounts"
            )
        command = native_catalog_command(selected, write=authority is not None)
        if self.argv != command.argv or dict(self.env) != dict(command.environment):
            raise FleetPlanInvalid("Native catalog command differs from its admitted selection")

    def __post_init__(self) -> None:
        if (self.workspace_materialization is None) != (self.workspace_directory_fd is None):
            raise FleetPlanInvalid("Candidate workspace requires its original directory handle")
        if self.workspace_directory_fd is not None and (
            type(self.workspace_directory_fd) is not int or self.workspace_directory_fd < 0
        ):
            raise FleetPlanInvalid("Candidate workspace directory handle is invalid")
        if (
            self.pi_session_directory is not None
            and type(self.pi_session_directory) is not PiSessionDirectoryPin
        ):
            raise FleetPlanInvalid("Pi session mount requires the original directory pin")
        if (
            not self.workspace.is_absolute()
            or not self.cwd.is_absolute()
            or not self.workspace.is_dir()
            or not self.cwd.is_dir()
            or not self.argv
            or any(type(token) is not str or not token or "\x00" in token for token in self.argv)
            or not callable(self.require_workspace_current)
            or not self.backend_configuration_id
            or type(self.read_only_workspace) is not bool
            or type(self.host_network) is not bool
            or type(self.protected_execution) is not bool
            or type(self.allowed_write_roots) is not tuple
            or len(self.allowed_write_roots) > 32
            or type(self.retain_output_tail) is not bool
            or type(self.preserve_stdout_whitespace) is not bool
        ):
            raise FleetPlanInvalid("Standard sandbox requires resolved workspace and launch intent")
        workspace = self.workspace.resolve(strict=True)
        cwd = self.cwd.resolve(strict=True)
        if not cwd.is_relative_to(workspace):
            raise FleetPlanInvalid("Standard sandbox cwd is outside the approved workspace")
        if self.read_only_mount_cwd is not None and (
            self.workspace_materialization is None
            or not any(
                mount.target == self.read_only_mount_cwd and mount.source.is_dir()
                for mount in self.read_only_mounts
            )
        ):
            raise FleetPlanInvalid("Candidate verifier cwd requires its exact read-only mount")
        if self.terminal is not None and self.input_data is not None:
            raise FleetPlanInvalid("Standard sandbox terminal and input bytes are exclusive")
        if self.input_source is not None:
            if not callable(getattr(self.input_source, "read_input", None)):
                raise FleetPlanInvalid("Standard sandbox input source requires a callable reader")
            if self.terminal is not None or self.input_data is not None:
                raise FleetPlanInvalid("Standard sandbox input source requires exclusive input")
        if self.input_data is not None and (
            type(self.input_data) is not bytes or len(self.input_data) > 1024 * 1024
        ):
            raise FleetPlanInvalid("Standard sandbox input must be bounded bytes")
        if any(type(name) is not str or type(value) is not str for name, value in self.env.items()):
            raise FleetPlanInvalid("Standard sandbox environment requires resolved strings")
        if self.catalog_agent is not None:
            self.require_catalog_submission()
        elif self.host_network or self.catalog_write is not None:
            raise FleetPlanInvalid(
                "Native host networking requires a supported admitted service transport"
            )
        if self.protected_execution and not self.read_only_workspace:
            raise FleetPlanInvalid("Protected execution requires a read-only base workspace")
        if not self.protected_execution and (self.allowed_write_roots or self.host_network):
            raise FleetPlanInvalid(
                "Native scoped writes, authentication and host network require explicit protected execution"
            )
        if self.allowed_write_roots and not self.read_only_workspace:
            raise FleetPlanInvalid("Scoped native writes require a read-only base workspace")
        if len(set(self.allowed_write_roots)) != len(self.allowed_write_roots):
            raise FleetPlanInvalid("Scoped native write roots must be distinct")
        for root in self.allowed_write_roots:
            if (
                not isinstance(root, Path)
                or not root.is_absolute()
                or ".." in root.parts
                or root == workspace
                or not root.is_relative_to(workspace)
            ):
                raise FleetPlanInvalid(
                    "Scoped native write roots must be explicit workspace descendants"
                )
        object.__setattr__(self, "workspace", workspace)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))
        if self.private_configuration_directory is not None:
            directory = self.private_configuration_directory
            if not directory.is_absolute() or not directory.is_dir():
                raise FleetPlanInvalid(
                    "Native private configuration requires an exact public directory"
                )
            object.__setattr__(
                self, "private_configuration_directory", directory.resolve(strict=True)
            )


class ProcessIsolationBackend(Protocol):
    capabilities: IsolationBackendCapabilities

    def configuration_identity(self) -> str: ...

    def require_available(self, plan: ResolvedFleetPlan) -> None: ...

    def execute(
        self,
        request: IsolatedProcessRequest,
        *,
        timeout: float | None,
        cancel_requested: Callable[[], bool] | None,
        stream_output: CommandOutputObserver | None = None,
        process_observer: CommandProcessObserver | None = None,
        runtime_supervision: CommandRuntimeSupervision | None = None,
    ) -> CommandResult: ...


@dataclass(frozen=True, slots=True, init=False)
class NativeProfileCommandRunner:
    """The existing native command owner with explicit, frozen selection facts."""

    repository: Path = field(repr=False)
    native_agent: ResolvedNativeAgent = field(repr=False)
    backend: BubblewrapProcessIsolation | None = field(repr=False)
    workspace_pin: Callable[[Path], AbstractContextManager[Callable[[], None]]] | None = field(
        repr=False
    )
    termination_requested: Callable[[], TerminationSignal | None] | None = field(repr=False)
    repair_context: AgentRepairContext | None = field(repr=False)
    _common_mounts: tuple[StandardReadOnlyMount, ...] = field(repr=False)
    _protected: bool = field(repr=False)
    _admitted_roots: tuple[Path, ...] = field(repr=False)
    workspace_materialization: ExecutionMaterialization | None = field(repr=False)
    workspace_directory_fd: int | None = field(repr=False)
    require_candidate_current: Callable[[], None] | None = field(repr=False)

    def __init__(
        self,
        repository: Path,
        native_agent: ResolvedNativeAgent,
        backend: ProcessIsolationBackend | None,
        workspace_pin: Callable[[Path], AbstractContextManager[Callable[[], None]]] | None,
        *,
        termination_requested: Callable[[], TerminationSignal | None] | None = None,
        repair_context: AgentRepairContext | None = None,
        workspace_materialization: ExecutionMaterialization | None = None,
        workspace_directory_fd: int | None = None,
        require_candidate_current: Callable[[], None] | None = None,
    ) -> None:
        from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation

        workspace = repository.resolve(strict=True)
        require_native_workspace_scope(workspace, native_agent)
        if (workspace_materialization is None) != (require_candidate_current is None):
            raise FleetPlanInvalid("Native candidate requires its complete current authority")
        if (workspace_materialization is None) != (workspace_directory_fd is None):
            raise FleetPlanInvalid("Native candidate requires its original directory custody")
        if require_candidate_current is not None:
            require_candidate_current()
        sandboxed = native_agent.profile.backend == "bubblewrap"
        standard_backend = backend if isinstance(backend, BubblewrapProcessIsolation) else None
        if sandboxed:
            if standard_backend is None or workspace_pin is None:
                raise FleetPlanInvalid(
                    "Native sandbox execution requires backend and workspace authority"
                )
            if native_agent.backend_configuration_id != standard_backend.configuration_identity():
                raise FleetPlanInvalid(
                    "Native sandbox backend configuration changed after resolution"
                )
            _require_standard_git_layout(workspace, workspace_materialization)
        if workspace_materialization is not None and (
            not sandboxed
            or native_agent.agent != "pi"
            or native_agent.interactive
            or native_agent.profile.sandbox_owner != "harness"
            or workspace_materialization.writer_scope_kind != "native_namespace_scope"
        ):
            raise FleetPlanInvalid(
                "Candidate execution requires its selected native namespace mode"
            )
        if not sandboxed and any(
            value is not None for value in native_agent.profile.resources.model_dump().values()
        ):
            raise FleetPlanInvalid(
                "Native resource limits require the selected sandbox resource owner"
            )

        common_mounts = (
            native_runtime_read_only_mounts(workspace, native_agent) if sandboxed else ()
        )
        # A harness owns its own reasoning sandbox. It cannot police a separate
        # Fleet verifier or apply process. Enforce the phase boundary on those
        # commands even when the native profile retains harness ownership.
        protected = (
            native_agent.profile.native_model is not None
            or native_agent.profile.sandbox_owner == "execution_backend"
            or (sandboxed and repair_context is not None and repair_context.phase is not None)
        )
        admitted_roots = (
            tuple(workspace / root for root in repair_context.write_roots)
            if protected
            and repair_context is not None
            and repair_context.phase in {"implementation", "repair"}
            else ()
        )

        object.__setattr__(self, "repository", workspace)
        object.__setattr__(self, "native_agent", native_agent)
        object.__setattr__(self, "backend", standard_backend)
        object.__setattr__(self, "workspace_pin", workspace_pin)
        object.__setattr__(self, "termination_requested", termination_requested)
        object.__setattr__(self, "repair_context", repair_context)
        object.__setattr__(self, "_common_mounts", common_mounts)
        object.__setattr__(self, "_protected", protected)
        object.__setattr__(self, "_admitted_roots", admitted_roots)
        object.__setattr__(self, "workspace_materialization", workspace_materialization)
        object.__setattr__(self, "workspace_directory_fd", workspace_directory_fd)
        object.__setattr__(self, "require_candidate_current", require_candidate_current)

    def __call__(
        self,
        *argv: str,
        timeout: float | None = 10.0,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        stream_output: CommandOutputObserver | None = None,
        process_observer: CommandProcessObserver | None = None,
        runtime_supervision: CommandRuntimeSupervision | None = None,
        terminal: CommandTerminal | None = None,
        input_data: bytes | None = None,
        input_source: CommandInputSource | None = None,
        read_only_mounts: tuple[StandardReadOnlyMount, ...] = (),
        broker_directory: Path | None = None,
        private_configuration_directory: Path | None = None,
        read_only_workspace: bool = False,
        allowed_write_roots: tuple[Path, ...] = (),
        host_network: bool = False,
        preserve_native_executable_path: bool = True,
        retain_output_tail: bool = False,
        preserve_stdout_whitespace: bool = False,
        pi_session_directory: PiSessionDirectoryPin | None = None,
        read_only_mount_cwd: PurePosixPath | None = None,
        agent_files: frozenset[str] | None = None,
    ) -> CommandResult:
        workspace = self.repository
        native_agent = self.native_agent
        standard_backend = self.backend
        workspace_pin = self.workspace_pin
        termination_requested = self.termination_requested
        common_mounts = self._common_mounts
        protected = self._protected
        admitted_roots = self._admitted_roots
        sandboxed = native_agent.profile.backend == "bubblewrap"
        if self.require_candidate_current is not None:
            self.require_candidate_current()
        if type(retain_output_tail) is not bool:
            raise FleetPlanInvalid("Native output tail selection must be a boolean")
        if type(preserve_stdout_whitespace) is not bool:
            raise FleetPlanInvalid("Native stdout whitespace selection must be a boolean")
        if pi_session_directory is not None and (
            native_agent.agent != "pi"
            or not native_agent.uses_persistent_pi_session
            or not native_agent.profile.pi_rpc
            or native_agent.continues_pi_session != (pi_session_directory.existing_file is not None)
        ):
            raise FleetPlanInvalid("Native session pin differs from its selected Pi writer")
        if cancel_requested is not None and cancel_requested():
            raise OperationCancelledError("Native workload cancelled before process launch")
        if allowed_write_roots and (not protected or allowed_write_roots != admitted_roots):
            raise FleetPlanInvalid("Native write roots differ from the original phase admission")
        if protected:
            allowed_write_roots = () if read_only_workspace else admitted_roots
            read_only_workspace = True
        if host_network and native_agent.profile.native_model is None:
            raise FleetPlanInvalid(
                "Native host networking requires a supported admitted service transport"
            )
        if sandboxed:
            require_native_workspace_runtime_separation(
                workspace, read_only_workspace=read_only_workspace and not allowed_write_roots
            )
        if not sandboxed:
            if (
                read_only_workspace
                or allowed_write_roots
                or host_network
                or broker_directory is not None
                or private_configuration_directory is not None
                or pi_session_directory is not None
                or read_only_mount_cwd is not None
                or agent_files is not None
            ):
                raise FleetPlanInvalid("Requested physical native guarantees require Bubblewrap")
            return run_command(
                *argv,
                timeout=timeout,
                cwd=cwd,
                env=env,
                cancel_requested=cancel_requested,
                termination_requested=termination_requested,
                stream_output=stream_output,
                process_observer=process_observer,
                runtime_supervision=runtime_supervision,
                terminal=terminal,
                input_data=input_data,
                input_source=input_source,
                max_capture_bytes_per_stream=MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM,
                retain_output_tail=retain_output_tail,
                preserve_stdout_whitespace=preserve_stdout_whitespace,
                preserve_native_executable_path=preserve_native_executable_path,
            )
        assert standard_backend is not None and workspace_pin is not None
        with workspace_pin(workspace) as require_current:

            def require_bound_current() -> None:
                require_current()
                if self.require_candidate_current is not None:
                    self.require_candidate_current()

            require_bound_current()
            _require_standard_git_layout(workspace, self.workspace_materialization)
            request = StandardIsolatedProcessRequest(
                workspace=workspace,
                argv=tuple(argv),
                cwd=cwd or workspace,
                env=env
                if env is not None
                else direct_plan_environment((), host_environment=os.environ),
                backend_configuration_id=native_agent.backend_configuration_id or "",
                require_workspace_current=require_bound_current,
                catalog_agent=native_agent if host_network else None,
                catalog_write=self.repair_context if host_network and allowed_write_roots else None,
                read_only_mounts=(*native_catalog_mounts(native_agent), *read_only_mounts)
                if host_network
                else _combine_native_mounts(common_mounts, read_only_mounts),
                broker_directory=broker_directory,
                private_configuration_directory=private_configuration_directory,
                terminal=terminal,
                input_data=input_data,
                input_source=input_source,
                resources=native_agent.profile.resources,
                read_only_workspace=read_only_workspace,
                allowed_write_roots=allowed_write_roots,
                host_network=host_network,
                protected_execution=protected,
                retain_output_tail=retain_output_tail,
                preserve_stdout_whitespace=preserve_stdout_whitespace,
                termination_requested=termination_requested,
                workspace_materialization=self.workspace_materialization,
                workspace_directory_fd=self.workspace_directory_fd,
                pi_session_directory=pi_session_directory,
                read_only_mount_cwd=read_only_mount_cwd,
                agent_files=agent_files,
            )
            return standard_backend.execute(
                request,
                timeout=timeout,
                cancel_requested=cancel_requested,
                stream_output=stream_output,
                process_observer=process_observer,
                runtime_supervision=runtime_supervision,
            )


def native_profile_command_runner(
    repository: Path,
    native_agent: ResolvedNativeAgent,
    backend: ProcessIsolationBackend | None,
    workspace_pin: Callable[[Path], AbstractContextManager[Callable[[], None]]] | None,
    *,
    termination_requested: Callable[[], TerminationSignal | None] | None = None,
    repair_context: AgentRepairContext | None = None,
    workspace_materialization: ExecutionMaterialization | None = None,
    workspace_directory_fd: int | None = None,
    require_candidate_current: Callable[[], None] | None = None,
) -> NativeProfileCommandRunner:
    """Use the original command algorithm with one explicit native selection."""
    return NativeProfileCommandRunner(
        repository,
        native_agent,
        backend,
        workspace_pin,
        termination_requested=termination_requested,
        repair_context=repair_context,
        workspace_materialization=workspace_materialization,
        workspace_directory_fd=workspace_directory_fd,
        require_candidate_current=require_candidate_current,
    )


def require_native_workspace_scope(workspace: Path, native_agent: ResolvedNativeAgent) -> None:
    """Validate the selected physical root, including a proposed owned path before allocation."""
    roots = tuple(Path(root) for root in native_agent.profile.workspace_roots)
    selected = workspace.resolve(strict=False)
    if (
        not workspace.is_absolute()
        or native_agent.agent not in native_agent.profile.allowed_agents
        or any(not root.is_absolute() or ".." in root.parts for root in roots)
        or (roots and not any(selected.is_relative_to(root) for root in roots))
    ):
        raise FleetPlanInvalid("Native workload differs from its resolved agent/workspace policy")


@dataclass(frozen=True, slots=True)
class LinkedWorktreeDiscovery:
    """Native Git proof that a workspace is a registered linked worktree.

    Discovery is a necessary condition for any future linked-worktree
    admission, never a sufficient one: it proves only that native Git
    resolves the ``.git`` file, the per-worktree gitdir and the shared
    commondir consistently and that ``git worktree list`` registers the
    workspace exactly once. It does not mount, or authorize mounting, any
    metadata. See ``_require_standard_git_layout`` for the M04 deferral.
    """

    workspace: Path
    git_dir: Path
    common_dir: Path


def _read_git_pointer(path: Path, *, base: Path, prefix: str | None) -> Path | None:
    """Read one bounded Git pointer file (``gitdir:``/``commondir``) or return ``None``."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if path.stat().st_size > 4096:
            return None
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        return None
    lines = text.splitlines()
    if len(lines) != 1 or "\x00" in lines[0]:
        return None
    value = lines[0]
    if prefix is not None:
        if not value.startswith(prefix):
            return None
        value = value[len(prefix) :]
    value = value.strip()
    if not value:
        return None
    candidate = Path(value) if Path(value).is_absolute() else base / value
    try:
        return candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _git_metadata_layout(workspace: Path) -> tuple[Path, Path, Path] | None:
    """Ask native Git for toplevel/gitdir/commondir, or return ``None`` if unproven."""
    try:
        result = run_command(
            "git",
            "rev-parse",
            "--path-format=absolute",
            "--show-toplevel",
            "--absolute-git-dir",
            "--git-common-dir",
            cwd=workspace,
            timeout=10.0,
            env=workspace_metadata_git_environment(),
            max_capture_bytes_per_stream=8192,
        )
    except Exception:
        return None
    if result.returncode != 0 or result.stdout_truncated or result.stderr:
        return None
    lines = result.stdout.splitlines()
    if len(lines) != 3:
        return None
    try:
        toplevel, git_dir, common_dir = (Path(line).resolve(strict=True) for line in lines)
    except (OSError, RuntimeError):
        return None
    return toplevel, git_dir, common_dir


def _is_registered_worktree(workspace: Path) -> bool:
    """Whether native ``git worktree list`` registers the workspace exactly once."""
    try:
        result = run_command(
            "git",
            "worktree",
            "list",
            "--porcelain",
            "-z",
            cwd=workspace,
            timeout=10.0,
            env=workspace_metadata_git_environment(),
            max_capture_bytes_per_stream=8192,
        )
    except Exception:
        return False
    if result.returncode != 0 or result.stdout_truncated or result.stderr:
        return False
    try:
        selected = workspace.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    entries = [
        Path(item.removeprefix("worktree ")).resolve(strict=False)
        for item in result.stdout.split("\0")
        if item.startswith("worktree ")
    ]
    return entries.count(selected) == 1


def _discover_linked_worktree(workspace: Path) -> LinkedWorktreeDiscovery | None:
    """Prove a genuine registered linked worktree with native Git, or return ``None``.

    Every cross-check must agree: the ``.git`` file, ``rev-parse``
    discovery, the per-worktree ``gitdir`` back-pointer, the ``commondir``
    pointer and ``git worktree list`` registration. Any mismatch, missing
    file or Git failure is unproven (forged or unregistered metadata).
    Discovery runs only on the host, under the metadata-only Git
    environment (no hooks, fsmonitor, global config or optional locks),
    and never admits the workspace by itself.
    """
    git = workspace / ".git"
    if git.is_symlink() or not git.is_file():
        return None
    marker_target = _read_git_pointer(git, base=workspace, prefix="gitdir: ")
    layout = _git_metadata_layout(workspace)
    if marker_target is None or layout is None:
        return None
    toplevel, git_dir, common_dir = layout
    try:
        selected = workspace.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if (
        toplevel != selected
        or marker_target != git_dir
        or git_dir == common_dir
        or git_dir.parent.name != "worktrees"
        or git_dir.parent.parent != common_dir
        or git_dir.is_symlink()
        or common_dir.is_symlink()
        or not git_dir.is_dir()
        or not common_dir.is_dir()
    ):
        return None
    if (
        _read_git_pointer(git_dir / "gitdir", base=git_dir, prefix=None) != selected / ".git"
        or _read_git_pointer(git_dir / "commondir", base=git_dir, prefix=None) != common_dir
        or not _is_registered_worktree(workspace)
    ):
        return None
    return LinkedWorktreeDiscovery(workspace=selected, git_dir=git_dir, common_dir=common_dir)


def _require_standard_git_layout(
    workspace: Path, materialization: ExecutionMaterialization | None = None
) -> None:
    """Require repository-local Git metadata for a standard sandbox.

    M04 deferral (workspace-safety-blind-verification, revision 1):
    linked worktrees are *not* admitted, even when native Git discovery
    proves a genuine registered worktree whose gitdir and commondir are
    both under an authorized workspace root. The restriction is
    fail-closed for a proven reason, not a shape guess:

    - Native Git requires the shared commondir for a linked worktree:
      binding only the per-worktree gitdir makes every ``git`` command
      fail (``fatal: not a git repository``) because the ``commondir``
      pointer cannot be resolved, and masking ``commondir`` fails the
      same way. Only mounting the shared commondir makes Git work.
    - Mounting the shared commondir would expose every shared ref,
      object, config and hook to the sandboxed workload and, for a
      writable workspace, allow mutation of the main repository. The
      campaign plan forbids mounting a shared commondir as a general
      external path and forbids weakening workspace authority, so no
      metadata-scoped mount is proven safe. Containment under an
      authorized root does not change this: the commondir is still
      shared, mutable repository authority outside the workspace bind.

    Remaining restrictions: a symlinked ``.git``, a ``.git`` directory
    carrying a ``commondir`` pointer, and any ``.git`` file other than
    the ``native_namespace_scope`` candidate shape are rejected. The
    candidate exception is not an admission of linked worktrees: the
    original candidate owner re-proves its exact Git marker and the
    Bubblewrap backend masks the marker instead of mounting shared
    metadata. A ``.git`` file is classified with native Git discovery
    (``_discover_linked_worktree``) only to distinguish a genuine
    registered worktree from forged or unregistered metadata in the
    refusal; both are rejected.
    """
    git = workspace / ".git"
    if git.is_symlink() or (git.exists() and not git.is_dir()) or (git / "commondir").exists():
        if (
            materialization is not None
            and materialization.writer_scope_kind == "native_namespace_scope"
            and git.is_file()
            and not git.is_symlink()
        ):
            # The original candidate owner re-proves its exact Git marker.
            # The selected backend masks it; shared metadata is never mounted.
            return
        if git.is_file() and not git.is_symlink():
            discovery = _discover_linked_worktree(workspace)
            if discovery is not None:
                raise FleetPlanInvalid(
                    "Native sandbox requires repository-local Git metadata; genuine registered "
                    f"linked worktree gitdir={discovery.git_dir} and shared commondir="
                    f"{discovery.common_dir} are outside the workspace and no metadata-scoped "
                    "mount can expose the per-worktree gitdir without also mounting the shared "
                    "commondir, which is never mounted (M04 deferral)"
                )
            raise FleetPlanInvalid(
                "Native sandbox requires repository-local Git metadata; .git file is forged or "
                "unregistered linked-worktree metadata (native Git discovery did not prove "
                "registration)"
            )
        raise FleetPlanInvalid(
            "Native sandbox requires repository-local Git metadata; external linked-worktree "
            "metadata has no scoped workspace-authority mount"
        )


def _loaded_native_host_runtime_roots() -> tuple[Path, ...]:
    return tuple(
        root.resolve(strict=True)
        for root in (Path(sys.prefix), Path(sys.base_prefix), Path(__file__).resolve().parents[1])
    )


def require_native_workspace_runtime_separation(
    repository: Path, *, read_only_workspace: bool
) -> None:
    """Keep native writes outside the loaded host control plane and interpreter.

    A read-only process may inspect the runtime's own checkout. A writable bind
    would also change host import authority, even when another sandbox alias is
    read-only. Run writable self-hosting from an installed runtime outside the
    target repository instead.
    """
    if read_only_workspace:
        return
    workspace = repository.resolve(strict=True)
    if any(
        root.is_relative_to(workspace) or workspace.is_relative_to(root)
        for root in _loaded_native_host_runtime_roots()
    ):
        raise FleetPlanInvalid(
            "Writable native workspace overlaps the loaded host control-plane or Python runtime; "
            "use an installed runtime outside the target repository"
        )


def native_runtime_read_only_mounts(
    workspace: Path, native_agent: ResolvedNativeAgent
) -> tuple[StandardReadOnlyMount, ...]:
    if (
        native_agent.agent in {"codex", "opencode"}
        and native_agent.definition.configuration_directory is not None
    ):
        raise FleetPlanInvalid(
            "Native service authentication/configuration must remain outside agent execution"
        )
    # These are the loaded runtime's existing paths, not a second installation
    # resolver or a broad bind of its source checkout/host home.
    roots = list(_loaded_native_host_runtime_roots())
    roots.extend(Path(root) for root in native_agent.definition.runtime_roots)
    if native_agent.definition.executable is not None:
        roots.append(Path(native_agent.definition.executable))
    public = tuple(Path(root).resolve() for root in ("/usr", "/bin", "/sbin", "/lib", "/lib64"))
    configuration = native_agent.definition.configuration_directory
    require_provider_key_file_separation(
        native_agent.connection,
        (
            workspace,
            *roots,
            *public,
            *((Path(configuration),) if configuration is not None else ()),
        ),
    )
    selected: list[Path] = []
    for root in sorted(
        {root.resolve(strict=True) for root in roots}, key=lambda path: len(path.parts)
    ):
        if root.is_relative_to(workspace) or any(root.is_relative_to(base) for base in public):
            continue
        if not any(root.is_relative_to(parent) for parent in selected):
            selected.append(root)
    native_prefixes = [Path(sys.prefix), Path(sys.base_prefix)]
    base = Path(sys.base_prefix).resolve(strict=True)
    native_base_executable = getattr(sys, "_base_executable", None)
    if not isinstance(native_base_executable, str) or not native_base_executable:
        raise FleetPlanInvalid("Loaded Python runtime has no exact base interpreter path")
    native_executable = Path(native_base_executable)
    executable = native_executable.resolve(strict=True)
    if executable.is_relative_to(base):
        suffix = executable.relative_to(base).parts
        if suffix and native_executable.parts[-len(suffix) :] == suffix:
            native_prefix = native_executable.parents[len(suffix) - 1]
            native_prefixes.append(native_prefix)
    mounts = [StandardReadOnlyMount(root, PurePosixPath(root)) for root in selected]
    for native_prefix in dict.fromkeys(native_prefixes):
        canonical_prefix = native_prefix.resolve(strict=True)
        if native_prefix != canonical_prefix and (
            any(canonical_prefix.is_relative_to(root) for root in (*selected, *public))
        ):
            mounts.append(StandardReadOnlyMount(canonical_prefix, PurePosixPath(native_prefix)))
    return tuple(dict.fromkeys(mounts))


def _combine_native_mounts(
    common: tuple[StandardReadOnlyMount, ...], extra: tuple[StandardReadOnlyMount, ...]
) -> tuple[StandardReadOnlyMount, ...]:
    # Exact canonical inputs may already be part of the loaded native runtime.
    # A caller-selected distinct alias remains explicit and is validated by the
    # physical backend, which rejects ambiguous or overlapping mappings.
    return tuple(dict.fromkeys((*common, *extra)))


class TrustedLocalEffectAuthority(Protocol):
    """Original Fleet/Enforcer per-effect authority port; no local issuer.

    The port is intentionally not implemented here. Without the owned Fleet
    authority, the local backend refuses before process creation.
    """

    def require_effect_authority(self, request: IsolatedProcessRequest) -> None: ...


@dataclass(frozen=True, slots=True)
class IsolatedProcessRequest:
    """One process launch. All admitted authority is owned by ``attempt``."""

    attempt: FleetPlanStepAttempt
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str] = field(repr=False)
    read_only_workspace: SourceSnapshotBinding | None = None
    # Only the original journal may project this from the signed source stage.
    # Native execution remains refused until original physical LACE custody qualifies.
    agent_source_mount: OriginalSandboxMount | None = None
    termination_requested: Callable[[], TerminationSignal | None] | None = None
    fleet_run_id: str | None = None
    step_id: str | None = None
    command_ordinal: int = 1
    diagnostics: DiagnosticEmitter | None = field(default=None, repr=False, compare=False)
    local_resource_intent: LocalLaceIntentReservation | None = None
    # WF-03B: the original worker must supply this *after* durable Run
    # admission. A serialized consent alone is never an effect authority.
    trusted_local_consent: TrustedLocalRunConsent | None = None
    trusted_local_scope: TrustedLocalRunScope | None = None
    trusted_local_effect_authority: TrustedLocalEffectAuthority | None = None
    preserve_stdout_whitespace: bool = False

    def __post_init__(self) -> None:
        if type(self.preserve_stdout_whitespace) is not bool:
            raise FleetPlanInvalid("Strict stdout whitespace selection must be a boolean")


def isolation_backend_evidence(backend: ProcessIsolationBackend) -> PlanIsolationBackendEvidence:
    capabilities = backend.capabilities
    return PlanIsolationBackendEvidence(
        backend_id=capabilities.backend_id,
        configuration_id=backend.configuration_identity(),
        kernel_boundary=capabilities.kernel_boundary.value,
        remote_execution=capabilities.remote_execution,
        experimental=capabilities.experimental,
    )


def verify_selected_backend(
    backend: ProcessIsolationBackend,
    request: IsolatedProcessRequest,
) -> None:
    if isolation_backend_evidence(backend) != request.attempt.isolation_backend:
        raise ExecutorPlacementLost(
            "Fleet process-isolation backend configuration changed after RUN_ADMITTED"
        )
    if request.read_only_workspace is not None:
        capabilities = backend.capabilities
        if not capabilities.private_filesystem or not capabilities.read_only_workspace:
            raise FleetPlanInvalid(
                "Read-only workspace execution requires a backend that physically enforces "
                "a private read-only workspace"
            )
        verify_clean_source_snapshot(
            request.read_only_workspace,
            label="read-only execution workspace",
        )


def admitted_tl1_run_context(
    plan: ResolvedFleetPlan,
    admitted: PlanIsolationBackendEvidence,
    admitted_run: FleetRunDetail,
) -> tuple[TrustedLocalRunConsent | None, TrustedLocalRunScope | None]:
    """Project optional TL-1 scope solely from original admitted journal facts.

    Neither the caller's Plan nor this projection issues permission to execute:
    the original worker must separately provide effect-time LACE authority. A
    restart can obtain the same facts from the original RunDetail projection.
    """
    run = admitted_run.run
    target = run.target
    execution = admitted_run.execution
    if not isinstance(target, FleetPlanTarget) or not isinstance(
        execution, StrictFleetExecutionAdmission
    ):
        raise FleetPlanInvalid("TL-1 worker requires original admitted strict Plan authority")
    if target.plan != plan:
        raise FleetPlanInvalid("Worker Plan differs from immutable RUN_ADMITTED Plan")
    if execution.placement.isolation_backend != admitted:
        raise FleetPlanInvalid("Worker isolation backend differs from RUN_ADMITTED placement")
    consent = execution.trusted_local_consent
    if consent is None:
        if admitted.backend_id == "trusted-local":
            raise FleetPlanInvalid("TL-1 backend requires original RUN_ADMITTED consent")
        return None, None
    if (
        admitted.backend_id != "trusted-local"
        or run.source is not FleetRunSource.MANUAL
        or not isinstance(run.repository_scope, ExplicitRepositoryScope)
        or len(run.repository_scope.repository_ids) != 1
        or len(run.targets) != 1
        or admitted_run.scheduling is not None
    ):
        raise FleetPlanInvalid(
            "TL-1 worker requires interactive single-repository manual admission"
        )
    if not isinstance(plan.execution, CicdExecutionPolicy):
        raise FleetPlanInvalid("TL-1 worker requires trusted CI/CD execution")
    return consent, TrustedLocalRunScope(
        fleet_run_id=run.fleet_run_id,
        execution_digest=target.execution_digest,
        executor_id=execution.placement.executor_capacity.executor_id,
        executor_generation=execution.placement.executor_capacity.executor_generation,
        source=run.source.value.lower(),
        all_repositories=False,
        repository_count=1,
        unattended=False,
        execution=plan.execution,
    )


def select_bound_process_isolation_backend(
    plan: ResolvedFleetPlan,
    admitted: PlanIsolationBackendEvidence,
    backends: tuple[ProcessIsolationBackend, ...],
    *,
    admitted_run: FleetRunDetail | None = None,
) -> ProcessIsolationBackend:
    """Resolve exactly the backend/configuration admitted before RUN_ADMITTED."""

    execution = plan.execution
    if not isinstance(execution, CicdExecutionPolicy):
        raise FleetPlanInvalid(
            "Bound process-isolation selection is only valid for strict CI/CD plans"
        )
    requirements = isolation_requirements(execution.trust_repository_code, execution.resources)
    consent: TrustedLocalRunConsent | None = None
    scope: TrustedLocalRunScope | None = None
    if admitted_run is not None:
        consent, scope = admitted_tl1_run_context(plan, admitted, admitted_run)
    if admitted.backend_id == "trusted-local" and (consent is None or scope is None):
        raise FleetPlanInvalid(
            "TL-1 worker requires original RUN_ADMITTED consent before backend selection"
        )
    if consent is not None and admitted.backend_id != "trusted-local":
        raise FleetPlanInvalid("TL-1 consent cannot authorize a strict backend")
    for backend in backends:
        if isolation_backend_evidence(backend) != admitted:
            continue
        if consent is None:
            if not backend.capabilities.satisfies(requirements):
                raise FleetPlanInvalid(
                    "Admitted Fleet process-isolation backend no longer satisfies the plan requirements"
                )
            require_policy_aware_lace_backend(execution=execution, backend=backend.capabilities)
        else:
            # Only exact, original Run-authoritative consent can replace the
            # default strict requirement. This is SELECTION, not effect authority.
            if scope is None:
                raise FleetPlanInvalid("TL-1 consent requires its original admitted Run scope")
            require_policy_aware_lace_backend(
                execution=execution,
                backend=backend.capabilities,
                consent=consent,
                fleet_run_id=scope.fleet_run_id,
                execution_digest=scope.execution_digest,
                backend_configuration_id=backend.configuration_identity(),
                executor_id=scope.executor_id,
                executor_generation=scope.executor_generation,
                source=scope.source,
                all_repositories=scope.all_repositories,
                repository_count=scope.repository_count,
                unattended=scope.unattended,
            )
        backend.require_available(plan)
        return backend
    raise FleetPlanInvalid(
        "The exact process-isolation backend/configuration admitted before RUN_ADMITTED "
        "is no longer configured"
    )
