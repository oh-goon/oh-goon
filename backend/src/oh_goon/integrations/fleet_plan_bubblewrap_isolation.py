from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import replace
from itertools import islice
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Literal, cast

from pydantic import ConfigDict, Field

from oh_goon.core.errors import CapabilityUnavailable, FleetPlanInvalid
from oh_goon.core.models.agent_providers import ResolvedNativeAgent
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_evidence import (
    PlanIsolationBackendEvidence,
    PlanResourceEvidence,
    PlanStandardIsolationEvidence,
    PlanWorkspaceWriterScopeEvidence,
)
from oh_goon.core.models.fleet_plan_execution_policy import CicdExecutionPolicy
from oh_goon.core.models.fleet_plan_isolation import (
    IsolationBackendCapabilities,
    IsolationKernelBoundary,
)
from oh_goon.core.models.pi_session_storage import (
    PI_SESSION_NEW_FILE,
    PI_SESSION_SANDBOX_DIRECTORY,
    PiSessionDirectoryPin,
    PiSessionFilePin,
)
from oh_goon.core.path_authority import HostSandboxPathMapping, map_host_text_to_sandbox
from oh_goon.core.path_layouts import (
    SANDBOX_PATHS,
    AttemptPathLayout,
    require_pi_session_scratch_separation,
)
from oh_goon.core.ports.local_lace_allocation import LocalLaceAllocationRecorder
from oh_goon.core.ports.local_lace_intent import LocalLaceIntentProof
from oh_goon.core.product_identity import stable_id
from oh_goon.core.source_tree_policy import (
    LIVE_CHECKOUT_PROTECTED_PATHS,
    is_grader_private_source_path,
    is_live_dotenv_state,
    is_transient_source_path,
)
from oh_goon.engine.command import (
    CommandCancelledError,
    CommandOutputLimitExceeded,
    CommandOutputObserver,
    CommandProcessLifecycleEvent,
    CommandProcessObserver,
    CommandResult,
    CommandTimeoutExpired,
    current_command_process_observer,
    run_command,
)
from oh_goon.engine.command_supervision import CommandRuntimeSupervision
from oh_goon.integrations._fleet_plan_cgroup_resources import (
    NESTED_CGROUP_DELEGATED_ENV,
    NESTED_CGROUP_PROCESS_SUBGROUP,
    NESTED_CGROUP_SUBGROUP_ENV,
    CgroupV2AttemptLease,
    cgroup_configuration_identity,
    require_cgroup_v2_host,
    standard_resource_scope_command,
)
from oh_goon.integrations._fleet_plan_host_resources import HostToolBinding
from oh_goon.integrations._fleet_plan_restricted_egress import (
    RestrictedEgressLease,
    require_restricted_egress_host,
)
from oh_goon.integrations._fleet_plan_runtime_root import verify_runtime_root
from oh_goon.integrations._fleet_plan_sandbox_launch import (
    SandboxProcessLaunch,
    sandbox_process_launch,
)
from oh_goon.integrations.content_snapshot import verify_snapshot
from oh_goon.integrations.fleet_plan_atomic_runtime_authority import (
    AtomicRuntimeAuthorityLease,
    bind_atomic_runtime_authority,
)
from oh_goon.integrations.fleet_plan_bind_source_custody import (
    OriginalBindSourceLease,
    pin_native_state_file,
    require_bubblewrap_fd_binding,
)
from oh_goon.integrations.fleet_plan_bubblewrap_lifetime import BubblewrapWriterNamespace
from oh_goon.integrations.fleet_plan_local_lace_allocation import observe_local_allocation
from oh_goon.integrations.fleet_plan_local_lace_intent import (
    local_resource_identities,
    prepared_original_native_mounts,
    require_original_agent_source_mount_authority,
)
from oh_goon.integrations.fleet_plan_local_lace_recovery import lace_resource_binding
from oh_goon.integrations.fleet_plan_process_isolation import (
    MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM,
    IsolatedProcessRequest,
    StandardIsolatedProcessRequest,
    StandardReadOnlyMount,
    _require_standard_git_layout,
    verify_selected_backend,
)
from oh_goon.integrations.source_snapshot import verify_clean_source_snapshot

_STANDARD_RUNTIME_DIRECTORIES = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/alternatives")
_STANDARD_CAPABILITY_CACHE_LIMIT = 8


class BubblewrapWorkerConfiguration(ImmutableModel):
    """Resolved backend transport; no environment discovery in the receiving worker."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    kind: Literal["bubblewrap"] = "bubblewrap"
    configuration_identity: str
    executable: str
    ip_executable: str | None
    nft_executable: str | None
    egress_pool: str | None
    egress_lock: Path
    egress_state_dir: Path
    cgroup_root: Path | None
    cgroup_lock: Path
    cgroup_state_dir: Path
    require_local_resource_intent: bool
    standard_resource_executable: str | None
    standard_resource_query_executable: str | None
    standard_resource_environment: dict[str, str] = Field(repr=False)
    application_state_paths: tuple[tuple[Path, ...], tuple[Path, ...]] | None
    pi_session_root: Path | None = Field(default=None, exclude_if=lambda path: path is None)


class BubblewrapMountPreflightUnavailable(FleetPlanInvalid):
    """The selected ordinary mount/namespace probe could not establish the workload boundary."""


def _prerequisite_probe_argv(request: StandardIsolatedProcessRequest) -> tuple[str, ...]:
    """Bounded in-namespace prerequisite probe derived from the request.

    Checks only what the resolved request itself declares: the working
    directory exists, an absolute argv[0] is executable, and the
    working directory is writable when the workspace is not read-only.
    Relative argv[0] values are not claimed (PATH resolution is the
    workload's own). Returns a /bin/sh argv for the preflight owner.
    """
    import shlex

    checks = [f"test -d {shlex.quote(str(request.cwd))}"]
    if request.argv and request.argv[0].startswith("/"):
        checks.append(f"test -x {shlex.quote(request.argv[0])}")
    if not request.read_only_workspace:
        checks.append(f"test -w {shlex.quote(str(request.cwd))}")
    return ("/bin/sh", "-c", " && ".join(checks))


class BubblewrapProcessIsolation:
    """One Bubblewrap owner for ordinary namespaces and selected strict custody."""

    capabilities = IsolationBackendCapabilities(
        backend_id="bubblewrap",
        private_filesystem=True,
        read_only_workspace=True,
        private_process_tree=True,
        enforced_network_policy=True,
        content_identified_runtime=True,
        exact_argv=True,
        disposable_attempt=True,
        immutable_authority_after_start=True,
        enforced_cpu_limit=True,
        enforced_memory_limit=True,
        enforced_process_limit=True,
        kernel_boundary=IsolationKernelBoundary.SHARED_HOST_KERNEL,
        remote_execution=False,
    )

    def __init__(
        self,
        executable: str,
        *,
        ip_executable: str | None = None,
        nft_executable: str | None = None,
        egress_pool: str | None = None,
        control_state_root: Path | None = None,
        egress_lock: Path | None = None,
        egress_state_dir: Path | None = None,
        cgroup_root: Path | None = None,
        cgroup_lock: Path | None = None,
        cgroup_state_dir: Path | None = None,
        require_local_resource_intent: bool = False,
        standard_resource_executable: str | None = None,
        standard_resource_query_executable: str | None = None,
        standard_resource_environment: Mapping[str, str] | None = None,
    ) -> None:
        self.executable = executable
        self.require_local_resource_intent = require_local_resource_intent
        self.standard_resource_executable = standard_resource_executable
        self.standard_resource_query_executable = standard_resource_query_executable
        self._standard_resource_environment = (
            {
                name: os.environ[name]
                for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
                if name in os.environ
            }
            if standard_resource_environment is None
            else dict(standard_resource_environment)
        )
        self.ip_executable = ip_executable
        self.nft_executable = nft_executable
        self.egress_pool = egress_pool
        control_root = (
            control_state_root or Path.home() / ".local" / "share" / "oh-goon" / "executor-control"
        )
        self.egress_lock = egress_lock or control_root / "egress.lock"
        self.egress_state_dir = egress_state_dir or control_root / "egress"
        self.cgroup_root = cgroup_root
        self.cgroup_lock = cgroup_lock or control_root / "cgroups.lock"
        self.cgroup_state_dir = cgroup_state_dir or control_root / "cgroups"
        self._standard_available_configurations: OrderedDict[str, None] = OrderedDict()
        self._standard_capability_lock = Lock()
        self._standard_system_checked = False
        self._overlay_src_supported: bool | None = None
        self._application_state_paths: tuple[tuple[Path, ...], tuple[Path, ...]] | None = None
        self._pi_session_root: Path | None = None

    def _supports_overlay_src(self) -> bool:
        """Whether the selected bubblewrap understands --overlay-src (cached)."""
        if self._overlay_src_supported is None:
            try:
                result = subprocess.run(
                    [self.executable, "--help"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self._overlay_src_supported = "--overlay-src" in result.stdout
            except (OSError, subprocess.TimeoutExpired):
                self._overlay_src_supported = False
        return self._overlay_src_supported

    def capture_worker_configuration(self) -> BubblewrapWorkerConfiguration:
        """Capture actual resolved state; caches and live leases are never transported."""
        if type(self) is not BubblewrapProcessIsolation:
            raise FleetPlanInvalid("Run worker requires the concrete native Bubblewrap owner")
        return BubblewrapWorkerConfiguration(
            configuration_identity=self.configuration_identity(),
            executable=self.executable,
            ip_executable=self.ip_executable,
            nft_executable=self.nft_executable,
            egress_pool=self.egress_pool,
            egress_lock=self.egress_lock,
            egress_state_dir=self.egress_state_dir,
            cgroup_root=self.cgroup_root,
            cgroup_lock=self.cgroup_lock,
            cgroup_state_dir=self.cgroup_state_dir,
            require_local_resource_intent=self.require_local_resource_intent,
            standard_resource_executable=self.standard_resource_executable,
            standard_resource_query_executable=self.standard_resource_query_executable,
            standard_resource_environment=dict(self._standard_resource_environment),
            application_state_paths=self._application_state_paths,
            pi_session_root=self._pi_session_root,
        )

    @classmethod
    def from_worker_configuration(
        cls, configuration: BubblewrapWorkerConfiguration
    ) -> BubblewrapProcessIsolation:
        """Rebind the captured backend and reject executable/configuration drift."""
        backend = cls(
            executable=configuration.executable,
            control_state_root=configuration.egress_lock.parent,
            ip_executable=configuration.ip_executable,
            nft_executable=configuration.nft_executable,
            egress_pool=configuration.egress_pool,
            egress_lock=configuration.egress_lock,
            egress_state_dir=configuration.egress_state_dir,
            cgroup_root=configuration.cgroup_root,
            cgroup_lock=configuration.cgroup_lock,
            cgroup_state_dir=configuration.cgroup_state_dir,
            require_local_resource_intent=configuration.require_local_resource_intent,
            standard_resource_executable=configuration.standard_resource_executable,
            standard_resource_query_executable=configuration.standard_resource_query_executable,
            standard_resource_environment=configuration.standard_resource_environment,
        )
        if configuration.application_state_paths is not None:
            private_paths, read_only_paths = configuration.application_state_paths
            backend.bind_application_state(
                private_paths=private_paths,
                read_only_paths=read_only_paths,
                pi_session_root=configuration.pi_session_root,
            )
        if backend.capture_worker_configuration() != configuration:
            raise FleetPlanInvalid("Run worker Bubblewrap configuration changed after capture")
        return backend

    def bind_application_state(
        self,
        *,
        private_paths: tuple[Path, ...],
        read_only_paths: tuple[Path, ...],
        pi_session_root: Path | None = None,
    ) -> None:
        """Receive the original application's resolved state before recovery or execution.

        The database parent can also contain independent repositories. Bind exact
        private artifacts and host tool stores, rather than excluding that parent.
        """
        if any(not path.is_absolute() for path in (*private_paths, *read_only_paths)):
            raise FleetPlanInvalid("Native application state requires resolved absolute paths")
        if pi_session_root is not None and (
            pi_session_root not in private_paths or ".." in pi_session_root.parts
        ):
            raise FleetPlanInvalid("Pi session storage requires its application-owned private root")
        binding = (
            tuple(
                dict.fromkeys(
                    path if path == pi_session_root else path.resolve() for path in private_paths
                )
            ),
            tuple(dict.fromkeys(path.resolve() for path in read_only_paths)),
        )
        if self._application_state_paths is not None and (
            self._application_state_paths != binding or self._pi_session_root != pi_session_root
        ):
            raise FleetPlanInvalid(
                "Native isolation is already bound to different application state"
            )
        self._application_state_paths = binding
        self._pi_session_root = pi_session_root

    def _private_application_file_identities(self) -> frozenset[tuple[int, int]]:
        """Stat only the exact owner-bound artifacts, including newly created SQLite sidecars."""
        identities: set[tuple[int, int]] = set()
        if self._application_state_paths is not None:
            for path in self._application_state_paths[0]:
                try:
                    metadata = path.lstat() if path == self._pi_session_root else path.stat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise FleetPlanInvalid(
                        "Native isolation cannot establish private application file identity"
                    ) from exc
                if stat.S_ISREG(metadata.st_mode) or (
                    path == self._pi_session_root and stat.S_ISDIR(metadata.st_mode)
                ):
                    identities.add((metadata.st_dev, metadata.st_ino))
        return frozenset(identities)

    def _require_application_state_separation(
        self, request: StandardIsolatedProcessRequest
    ) -> None:
        if self._application_state_paths is None:
            return
        private_paths, read_only_paths = self._application_state_paths
        sources = (
            request.workspace,
            *(mount.source for mount in request.read_only_mounts),
            *request.native_state_paths,
            *(Path(root).resolve() for root in _STANDARD_RUNTIME_DIRECTORIES),
            *(
                (request.private_configuration_directory,)
                if request.private_configuration_directory is not None
                else ()
            ),
        )
        if any(
            source.is_relative_to(private) or private.is_relative_to(source)
            for source in sources
            for private in private_paths
        ):
            raise FleetPlanInvalid("Native mounts cannot expose private application state")
        if not request.read_only_workspace and any(
            request.workspace.is_relative_to(path) or path.is_relative_to(request.workspace)
            for path in read_only_paths
        ):
            raise FleetPlanInvalid("Native writable workspace overlaps host-managed tool authority")

    def require_standard_available(self, request: StandardIsolatedProcessRequest) -> None:
        """Prove the requested ordinary namespace capability before workload effects."""
        private_file_identities, _resource_scope = self._validate_standard_request(request)
        self._require_standard_system_bindings(private_file_identities)
        if request.catalog_agent is not None:
            # Exercise the actual minimal runtime without input or network.
            # The normal workspace probe would test a different mount set.
            from oh_goon.integrations.agent_native_execution import (
                native_catalog_version_supported,
                native_cli_version,
            )

            version = self._execute_standard(
                request,
                timeout=10.0,
                cancel_requested=None,
                stream_output=None,
                process_observer=None,
                runtime_supervision=None,
                _preflight=True,
            )
            if (
                version.returncode != 0
                or version.supervisor is None
                or not version.supervisor.final_process_group_quiescent
                or version.stdout_truncated
                or not native_catalog_version_supported(
                    request.catalog_agent.agent,
                    native_cli_version(request.catalog_agent.agent, version.stdout),
                )
            ):
                raise BubblewrapMountPreflightUnavailable(
                    "Native catalog CLI version or isolation unavailable"
                )
            return
        configuration = stable_id(
            "standard-bubblewrap-capability",
            {
                "backend": self.configuration_identity(),
                "resources": request.resources.model_dump(),
                "workspace": str(request.workspace),
                "read_only_workspace": request.read_only_workspace,
                "read_only_mount_cwd": (
                    str(request.read_only_mount_cwd) if request.read_only_mount_cwd else None
                ),
                "write_roots": [str(root) for root in request.allowed_write_roots],
                "mounts": [(str(m.source), str(m.target)) for m in request.read_only_mounts],
                "private_configuration_directory": str(request.private_configuration_directory)
                if request.private_configuration_directory is not None
                else None,
                "host_network": request.host_network,
                "protected_execution": request.protected_execution,
                "broker_directory": str(request.broker_directory)
                if request.broker_directory
                else None,
            },
        )
        # Reuse only a namespace probe, never mount/admission validation. Repeated
        # Git topologies must survive interleaved, freshly materialized Agent inputs.
        with self._standard_capability_lock:
            if configuration in self._standard_available_configurations:
                self._standard_available_configurations.move_to_end(configuration)
                return
        try:
            result = self._execute_standard(
                replace(
                    request,
                    argv=("/bin/true",),
                    terminal=None,
                    input_data=None,
                    input_source=None,
                    pi_session_directory=None,
                ),
                timeout=10.0,
                cancel_requested=None,
                stream_output=None,
                process_observer=None,
                runtime_supervision=None,
                _preflight=True,
            )
        except FleetPlanInvalid as exc:
            if request.protected_execution:
                raise
            raise BubblewrapMountPreflightUnavailable(str(exc)) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            if request.protected_execution:
                raise CapabilityUnavailable(
                    "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_preflight; mechanism=native_launch"
                ) from exc
            raise BubblewrapMountPreflightUnavailable(
                "Selected Bubblewrap mount/namespace preflight could not be established"
            ) from exc
        if result.returncode != 0:
            if request.protected_execution:
                raise CapabilityUnavailable(
                    "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_preflight; "
                    f"mechanism=native_setup; child_exit={result.returncode}"
                )
            raise BubblewrapMountPreflightUnavailable(
                "Selected Bubblewrap mount/namespace setup is unavailable: "
                + result.stderr.strip()[:1000]
            )
        if request.protected_execution and (
            result.supervisor is None or not result.supervisor.final_process_group_quiescent
        ):
            raise CapabilityUnavailable(
                "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_preflight; "
                "mechanism=process_tree_quiescence_unverified"
            )
        # Prerequisite probe: prove the declared working directory,
        # executable and write capability inside the prepared namespace
        # before any workload effect. Failure is a preflight refusal,
        # not a workload failure.
        try:
            probe = self._execute_standard(
                replace(
                    request,
                    argv=_prerequisite_probe_argv(request),
                    terminal=None,
                    input_data=None,
                    input_source=None,
                    pi_session_directory=None,
                ),
                timeout=10.0,
                cancel_requested=None,
                stream_output=None,
                process_observer=None,
                runtime_supervision=None,
                _preflight=True,
            )
        except FleetPlanInvalid as exc:
            if request.protected_execution:
                raise
            raise BubblewrapMountPreflightUnavailable(str(exc)) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BubblewrapMountPreflightUnavailable(
                "Selected Bubblewrap prerequisite probe could not be established"
            ) from exc
        if probe.returncode != 0:
            raise BubblewrapMountPreflightUnavailable(
                "Selected Bubblewrap prerequisite probe failed: " + probe.stderr.strip()[:1000]
            )
        with self._standard_capability_lock:
            self._standard_available_configurations[configuration] = None
            self._standard_available_configurations.move_to_end(configuration)
            if len(self._standard_available_configurations) > _STANDARD_CAPABILITY_CACHE_LIMIT:
                self._standard_available_configurations.popitem(last=False)

    def _require_standard_system_bindings(
        self, private_file_identities: frozenset[tuple[int, int]]
    ) -> None:
        if not self._standard_system_checked:
            system_runtime_roots = _standard_system_roots()
            for path in system_runtime_roots:
                _require_standard_bind_structure(
                    path,
                    system_runtime_roots=system_runtime_roots,
                    private_file_identities=private_file_identities,
                )
            self._standard_system_checked = True

    def _validate_standard_request(
        self,
        request: StandardIsolatedProcessRequest,
        *,
        hidden: list[tuple[Path, bool]] | None = None,
    ) -> tuple[frozenset[tuple[int, int]], tuple[str, ...]]:
        if os.name != "posix" or not Path(self.executable).is_file():
            raise FleetPlanInvalid("Standard isolated execution requires native Bubblewrap")
        if request.catalog_agent is not None:
            from oh_goon.integrations.agent_native_execution import verify_native_agent_executable

            request.require_catalog_submission()
            verify_native_agent_executable(request.catalog_agent)
            installation = request.read_only_mounts[0].source
            if any(
                m.source.is_relative_to(request.workspace)
                or request.workspace.is_relative_to(m.source)
                for m in request.read_only_mounts
            ) or not Path(request.argv[0]).resolve(strict=True).is_relative_to(installation):
                raise FleetPlanInvalid("The native executable must be outside the repository")
        elif request.host_network:
            raise FleetPlanInvalid(
                "Native host networking requires a supported admitted service transport"
            )
        if request.backend_configuration_id != self.configuration_identity():
            raise FleetPlanInvalid("Standard Bubblewrap configuration changed after resolution")
        if self.require_local_resource_intent:
            raise FleetPlanInvalid("Strict custody configuration cannot consume ordinary authority")
        self._require_application_state_separation(request)
        session_identities = self._require_pi_session_mount(request)
        if request.protected_execution:
            _require_standard_git_layout(request.workspace)
        private_file_identities = self._private_application_file_identities()
        private_file_identities |= session_identities
        if request.catalog_agent is not None and request.catalog_agent.cli_state is not None:
            state = request.catalog_agent.cli_state
            pi = request.catalog_agent.agent == "pi"
            permitted = (
                {"models.json", "settings.json"} if pi else {"opencode.json", "opencode.jsonc"}
            )
            if len({Path(p).name for p, *_ in state.configuration}) != len(state.configuration):
                raise FleetPlanInvalid("Native configuration repeats a selection")
            for name, dev, ino, size, modified in state.configuration:
                path = Path(name)
                metadata = path.lstat()
                if (
                    path.name not in permitted
                    or not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)
                    != (dev, ino, size, modified)
                ):
                    raise FleetPlanInvalid("Native model configuration changed after admission")
            for host_path, guest, dev, ino, size, modified in state.credentials:
                target = PurePosixPath(guest)
                if (
                    pi
                    or ".." in target.parts
                    or not any(
                        target.is_relative_to(root) and target != root
                        for root in (
                            PurePosixPath("/config/opencode"),
                            PurePosixPath("/home/fleet/.config/opencode"),
                            PurePosixPath("/home/fleet/.opencode"),
                        )
                    )
                    or target.name != Path(host_path).name
                ):
                    raise FleetPlanInvalid("Invalid native credential target")
                path = Path(host_path)
                metadata = path.lstat()
                if (
                    not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)
                    != (dev, ino, size, modified)
                ):
                    raise FleetPlanInvalid("Native credential file changed after admission")
            if state.account:
                account = Path(state.account)
                meta = account.lstat()
                if (
                    account.name != "auth.json"
                    or not stat.S_ISREG(meta.st_mode)
                    or meta.st_nlink != 1
                    or state.account_identity
                    != (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns)
                ):
                    raise FleetPlanInvalid("Native authentication file changed after admission")
            for source in request.native_state_paths:
                if (
                    not source.is_absolute()
                    or source.resolve(strict=True) != source
                    or source.is_relative_to(request.workspace)
                    or request.workspace.is_relative_to(source)
                    or any(
                        source.is_relative_to(m.source) or m.source.is_relative_to(source)
                        for m in request.read_only_mounts
                    )
                ):
                    raise FleetPlanInvalid(
                        "Native account or configuration overlaps execution inputs"
                    )
                _require_standard_bind_structure(
                    source,
                    private_file_identities=private_file_identities,
                    writable=source.is_dir(),
                )
        unsafe_environment = sorted(
            name
            for name in request.env
            if name.upper().startswith(("LD_", "DYLD_"))
            or name.upper()
            in {
                "PYTHONPATH",
                "PYTHONHOME",
                "PYTHONSTARTUP",
                "PYTHONINSPECT",
                "BASH_ENV",
                "ENV",
                "NODE_OPTIONS",
                "PERL5OPT",
                "RUBYOPT",
                "GLIBC_TUNABLES",
            }
        )
        if unsafe_environment:
            raise FleetPlanInvalid(
                "Standard namespace launcher cannot accept host loader/interpreter injection: "
                + ", ".join(unsafe_environment)
            )
        resource_scope = self._standard_resource_scope(request)
        request.require_workspace_current()
        if not request.cwd.is_dir() or not request.cwd.is_relative_to(request.workspace):
            raise FleetPlanInvalid("Standard sandbox workspace or cwd is no longer current")
        private_roots: tuple[PurePosixPath, ...] = (
            PurePosixPath("/workspace"),
            PurePosixPath(request.workspace),
            PurePosixPath("/proc"),
            PurePosixPath("/dev"),
            PurePosixPath("/home/fleet"),
            PurePosixPath("/cache"),
            PurePosixPath("/run/oh-goon-broker"),
        )
        if request.pi_session_directory is not None:
            private_roots += (PI_SESSION_SANDBOX_DIRECTORY,)
        home = Path.home().resolve()
        if home.is_relative_to(request.workspace):
            raise FleetPlanInvalid(
                "Standard workspace cannot expose the host home or its ancestors"
            )
        try:
            pi_store = (home / ".pi" / "agent").resolve()
        except (OSError, RuntimeError):
            raise FleetPlanInvalid("Cannot establish the default Pi personal store path") from None
        _require_pi_store_separation(request.workspace, pi_store)
        _require_standard_bind_structure(
            request.workspace,
            private_file_identities=private_file_identities,
            hidden=hidden,
            agent_files=request.agent_files,
        )
        roots = request.allowed_write_roots
        for root in roots:
            relative = root.relative_to(request.workspace)
            current = request.workspace
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    raise FleetPlanInvalid("Scoped native write roots cannot traverse symlinks")
            if not root.is_dir():
                raise FleetPlanInvalid(
                    "Scoped native write roots require existing directories; file roots cannot preserve native atomic replacement"
                )
            if is_transient_source_path(relative) or any(
                root != other and (root.is_relative_to(other) or other.is_relative_to(root))
                for other in roots
            ):
                raise FleetPlanInvalid(
                    "Scoped native write roots overlap protected source or another root"
                )
            if self._application_state_paths is not None and any(
                root.is_relative_to(path) or path.is_relative_to(root)
                for path in (*self._application_state_paths[0], *self._application_state_paths[1])
            ):
                raise FleetPlanInvalid("Scoped native writes overlap host-managed authority")
            _require_standard_bind_structure(
                root, private_file_identities=private_file_identities, writable=True
            )
        targets: list[PurePosixPath] = []
        sources: set[Path] = {request.workspace}
        selected_mounts = request.read_only_mounts + (
            (
                StandardReadOnlyMount(
                    request.private_configuration_directory, PurePosixPath("/config/native")
                ),
            )
            if request.private_configuration_directory is not None
            else ()
        )
        system_sources = _standard_system_roots()
        for source in system_sources:
            _require_pi_store_separation(source, pi_store)
        canonical_sources = set(system_sources) | {
            mount.source for mount in selected_mounts if mount.target == PurePosixPath(mount.source)
        }
        for mount in selected_mounts:
            source, target = mount.source, mount.target
            _require_pi_store_separation(
                source, pi_store, allow_public_release=target != PurePosixPath("/config/native")
            )
            if (
                not source.exists()
                or any(source.is_relative_to(root) or root.is_relative_to(source) for root in roots)
                or source == request.workspace
                or (
                    source in sources
                    and not any(source.is_relative_to(root) for root in canonical_sources)
                )
                or source.is_socket()
                or source == home
                or source in (Path("/tmp"), Path("/var/tmp"))
                or home.is_relative_to(source)
                or any(
                    source.is_relative_to(home / private)
                    for private in (".ssh", ".aws", ".gnupg", ".kube")
                )
                or any(
                    target == root or root.is_relative_to(target) or target.is_relative_to(root)
                    for root in private_roots
                )
                or target
                in (
                    PurePosixPath("/home"),
                    PurePosixPath("/config"),
                    PurePosixPath("/etc"),
                    PurePosixPath("/tmp"),
                )
                or any(
                    target == other or target.is_relative_to(other) or other.is_relative_to(target)
                    for other in targets
                )
            ):
                raise FleetPlanInvalid(
                    "Standard sandbox read-only mount exceeds its explicit scope"
                )
            targets.append(target)
            # Public runtime aliases use the system-bind owner's structural
            # check, including its synthetic /dev link semantics.
            if source not in sources and not any(
                source.is_relative_to(root) for root in system_sources
            ):
                _require_standard_bind_structure(
                    source, private_file_identities=private_file_identities
                )
            sources.add(source)
        if request.broker_directory is not None:
            directory = request.broker_directory
            metadata = directory.lstat()
            with os.scandir(directory) as children:
                entries = tuple(Path(entry.path) for entry in islice(children, 2))
            if (
                not stat.S_ISDIR(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) != 0o700
                or metadata.st_uid != os.getuid()
                or len(entries) != 1
                or not stat.S_ISSOCK(entries[0].lstat().st_mode)
            ):
                raise FleetPlanInvalid(
                    "Standard model broker requires one socket in a private directory"
                )
        return private_file_identities, resource_scope

    def _require_pi_session_mount(
        self, request: StandardIsolatedProcessRequest
    ) -> set[tuple[int, int]]:
        pin = request.pi_session_directory
        if pin is None:
            return set()
        if (
            sys.platform != "linux"
            or not hasattr(os, "O_PATH")
            or request.terminal is not None
            or request.protected_execution
            or request.workspace_materialization is not None
            or any(value is not None for value in request.resources.model_dump().values())
        ):
            raise CapabilityUnavailable(
                "Pi session mount requires headless Linux Bubblewrap with direct descriptor transport"
            )
        root = self._pi_session_root
        if (
            root is None
            or self._application_state_paths is None
            or not isinstance(pin.path, Path)
            or pin.path.parent != root
            or pin.workspace != request.workspace
            or not pin.path.is_absolute()
            or ".." in pin.path.parts
            or any(
                type(fd) is not int or fd < 0
                for fd in (pin.directory_fd, pin.workspace_fd, pin.git_fd)
            )
            or not callable(pin.require_current)
        ):
            raise FleetPlanInvalid(
                "Pi session mount is outside its original application or workspace"
            )
        if pin.existing_file is not None and (
            not request.read_only_workspace or request.allowed_write_roots
        ):
            raise FleetPlanInvalid("Retained Pi sessions require a read-only workspace")
        private_paths, read_only_paths = self._application_state_paths
        other_sources = (
            request.workspace,
            *_standard_system_roots(),
            *request.allowed_write_roots,
            *(m.source for m in request.read_only_mounts),
            *(p for p in private_paths if p != root),
            *read_only_paths,
            *(
                p
                for p in (request.broker_directory, request.private_configuration_directory)
                if p is not None
            ),
        )
        if any(pin.path.is_relative_to(p) or p.is_relative_to(pin.path) for p in other_sources):
            raise FleetPlanInvalid(
                "Pi session mount overlaps another source or application control"
            )
        destination = PI_SESSION_SANDBOX_DIRECTORY
        workspace_alias = PurePosixPath(request.workspace)
        if workspace_alias.is_relative_to(destination) or destination.is_relative_to(
            workspace_alias
        ):
            raise FleetPlanInvalid("Pi session mount overlaps the guest workspace alias")
        return self._require_pi_session_pin_identity(pin)

    def _require_pi_session_pin_identity(self, pin: PiSessionDirectoryPin) -> set[tuple[int, int]]:
        """Recheck the admitted name against the live descriptor without reopening its mount."""
        pin.require_current()
        root = self._pi_session_root
        assert root is not None
        try:
            root_is_canonical = root.resolve(strict=True) == root
            parent = root.lstat()
            named = pin.path.lstat()
            metadata = os.fstat(pin.directory_fd)
            for fd, path in (
                (pin.workspace_fd, pin.workspace),
                (pin.git_fd, pin.workspace / ".git"),
            ):
                actual = os.fstat(fd)
                selected = path.lstat()
                if not stat.S_ISDIR(selected.st_mode) or (actual.st_dev, actual.st_ino) != (
                    selected.st_dev,
                    selected.st_ino,
                ):
                    raise FleetPlanInvalid("Pi workspace descriptor differs from its admitted root")
        except (OSError, RuntimeError) as exc:
            raise FleetPlanInvalid("Pi session mount directory identity is unavailable") from exc
        if (
            not root_is_canonical
            or any(
                not stat.S_ISDIR(obs.st_mode)
                or stat.S_IMODE(obs.st_mode) != 0o700
                or obs.st_uid != os.geteuid()
                for obs in (parent, named, metadata)
            )
            or (metadata.st_dev, metadata.st_ino) != (named.st_dev, named.st_ino)
        ):
            raise FleetPlanInvalid("Pi session mount descriptor differs from its private directory")
        identities = {(metadata.st_dev, metadata.st_ino)}
        retained = pin.existing_file
        if retained is not None and (
            type(retained) is not PiSessionFilePin
            or type(retained.fd) is not int
            or retained.fd < 0
            or not callable(retained.require_before_launch)
        ):
            raise FleetPlanInvalid("Pi continuation requires its original retained file descriptor")
        try:
            if retained is None:
                with os.scandir(pin.directory_fd) as entries:
                    if next(entries, None) is not None:
                        raise FleetPlanInvalid("New Pi session mount requires an empty directory")
            else:
                retained.require_before_launch()
                file = os.fstat(retained.fd)
                if (
                    not stat.S_ISREG(file.st_mode)
                    or file.st_uid != os.geteuid()
                    or file.st_nlink != 1
                ):
                    raise FleetPlanInvalid("Pi continuation requires its original regular file")
                identities.add((file.st_dev, file.st_ino))
        except OSError as exc:
            raise FleetPlanInvalid("Pi session mount storage could not be inspected") from exc
        return identities

    def _standard_resource_scope(self, request: StandardIsolatedProcessRequest) -> tuple[str, ...]:
        return standard_resource_scope_command(
            request.resources,
            self.standard_resource_executable,
            query_executable=self.standard_resource_query_executable,
            manager_environment=self._standard_resource_environment,
        )

    def _execute_standard(
        self,
        request: StandardIsolatedProcessRequest,
        *,
        timeout: float | None,
        cancel_requested: Callable[[], bool] | None,
        stream_output: CommandOutputObserver | None,
        process_observer: CommandProcessObserver | None,
        runtime_supervision: CommandRuntimeSupervision | None,
        _preflight: bool = False,
    ) -> CommandResult:
        if cancel_requested is not None and cancel_requested():
            from oh_goon.engine.errors import OperationCancelledError

            raise OperationCancelledError("Standard sandbox cancelled before preparation")
        if not _preflight and request.catalog_agent is not None and not request.input_data:
            raise FleetPlanInvalid("A native catalog submission requires the admitted prompt")
        if not _preflight and request.workspace_materialization is None:
            self.require_standard_available(request)
        elif not _preflight:
            # The actual gated namespace proves setup before workload release.
            # A second writable /bin/true launch would carry unaccounted authority.
            private_file_identities, _resource_scope = self._validate_standard_request(request)
            self._require_standard_system_bindings(private_file_identities)
        # The private preflight caller has already validated the same request.
        # Both probe and workload still revalidate immediately before native launch.
        from oh_goon.integrations.fleet_plan_run import _write_minimal_etc

        temporary_base = Path(tempfile.gettempdir()).resolve()
        session = request.pi_session_directory
        if self._pi_session_root is not None:
            require_pi_session_scratch_separation(temporary_base, self._pi_session_root)
        if request.protected_execution and temporary_base.is_relative_to(request.workspace):
            raise CapabilityUnavailable(
                "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_setup; "
                "mechanism=temporary_state_overlaps_source"
            )
        pending_error: (
            CommandTimeoutExpired | CommandCancelledError | CommandOutputLimitExceeded | None
        ) = None
        acknowledged = False
        result: CommandResult | None = None
        directory: str | None = None
        cleanup_error: OSError | None = None
        writer_scope: PlanWorkspaceWriterScopeEvidence | None = None
        try:
            with (
                tempfile.TemporaryDirectory(
                    prefix="oh-goon-isolated-", dir=temporary_base
                ) as directory,
                tempfile.TemporaryFile() as status,
                ExitStack() as namespace_owner,
            ):
                paths = AttemptPathLayout.from_root(Path(directory))
                if request.protected_execution:
                    scratch = Path(directory).resolve()
                    immutable_inputs = (
                        request.workspace,
                        *(mount.source for mount in request.read_only_mounts),
                    )
                    if any(
                        scratch.is_relative_to(root) or root.is_relative_to(scratch)
                        for root in immutable_inputs
                    ):
                        raise CapabilityUnavailable(
                            "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_setup; "
                            "mechanism=temporary_state_overlaps_protected_authority"
                        )
                for path in (paths.home, paths.tmp, paths.cache, paths.config, paths.etc):
                    path.mkdir()
                _write_minimal_etc(paths.etc)
                args = _bubblewrap_prefix(
                    self.executable,
                    egress_mode="host_unrestricted"
                    if request.host_network and not _preflight
                    else "none",
                )
                args.insert(1, "--unshare-user")
                writer_namespace = None
                if request.workspace_materialization is not None and not _preflight:
                    if request.workspace_directory_fd is None:
                        raise FleetPlanInvalid("Candidate workspace directory handle is missing")
                    writer_namespace = namespace_owner.enter_context(
                        BubblewrapWriterNamespace(
                            materialization=request.workspace_materialization,
                            backend_configuration_id=request.backend_configuration_id,
                            require_workspace_current=request.require_workspace_current,
                            workspace_directory_fd=request.workspace_directory_fd,
                            startup_timeout=min(5.0, timeout) if timeout is not None else 5.0,
                        )
                    )
                    args.extend(writer_namespace.arguments)
                if not _preflight:
                    args.extend(("--json-status-fd", str(status.fileno())))
                if request.terminal is not None:
                    args.remove("--new-session")
                for name in self._standard_resource_environment:
                    args.extend(("--unsetenv", name))
                catalog = request.catalog_agent is not None
                if request.catalog_agent is not None:
                    # The native program receives stdin, not a mounted checkout,
                    # configuration directory, credential store or inference proxy.
                    installation = request.read_only_mounts[0]
                    program = str(
                        installation.target / Path(request.argv[0]).relative_to(installation.source)
                    )
                    args.extend(("--clearenv", "--dir", "/workspace"))
                    if request.catalog_agent.agent == "pi":
                        if Path("/usr/share/nodejs").is_dir():
                            args.extend(("--ro-bind", "/usr/share/nodejs", "/usr/share/nodejs"))
                        args.extend(("--ro-bind", "/usr/bin/env", "/usr/bin/env"))
                    for runtime_path in (
                        "/usr/lib",
                        "/lib",
                        "/lib64",
                        "/etc/ssl/certs",
                        "/etc/resolv.conf",
                    ):
                        if Path(runtime_path).exists():
                            args.extend(
                                ("--ro-bind", str(Path(runtime_path).resolve()), runtime_path)
                            )
                else:
                    args.extend(_standard_system_binds())
                args.extend(("--proc", "/proc", "--dev", "/dev"))
                for name in ("passwd", "group", "nsswitch.conf", "hosts"):
                    args.extend(("--ro-bind", str(paths.etc / name), "/etc/" + name))
                workspace_mode = "--ro-bind" if request.read_only_workspace else "--bind"
                pi_workspace_fds: list[int] = []

                def borrow_pi_mount(fd: int) -> str:
                    # Bubblewrap consumes each bind descriptor. Each guest alias
                    # gets its own duplicate within the original launch scope.
                    duplicate = os.dup(fd)
                    namespace_owner.callback(os.close, duplicate)
                    pi_workspace_fds.append(duplicate)
                    return str(duplicate)

                def bind_workspace(target: str) -> None:
                    if writer_namespace is not None:
                        fd = (
                            writer_namespace.workspace_fd
                            if target == "/workspace"
                            else writer_namespace.workspace_alias_fd
                        )
                        args.extend((workspace_mode + "-fd", str(fd), target))
                    elif session is not None:
                        args.extend(
                            (workspace_mode + "-fd", borrow_pi_mount(session.workspace_fd), target)
                        )
                    else:
                        args.extend((workspace_mode, str(request.workspace), target))

                if not catalog:
                    bind_workspace("/workspace")
                for source, target in (
                    (paths.home, "/home/fleet"),
                    (paths.tmp, "/tmp"),
                    (paths.cache, "/cache"),
                    (paths.config, "/config"),
                ):
                    args.extend(("--bind", str(source), target))
                native_input_fds: list[int] = []
                if request.catalog_agent is not None and not _preflight:
                    state = request.catalog_agent.cli_state
                    if state is not None:
                        harness = request.catalog_agent.agent

                        def bind_input(
                            source: str, destination: str, identity: tuple[int, ...]
                        ) -> None:
                            descriptor = pin_native_state_file(source, identity)
                            namespace_owner.callback(os.close, descriptor)
                            native_input_fds.append(descriptor)
                            args.extend(
                                (
                                    "--dir",
                                    str(Path(destination).parent),
                                    "--ro-bind-fd",
                                    str(descriptor),
                                    destination,
                                )
                            )

                        for name, *facts in state.configuration:
                            bind_input(name, f"/config/{harness}/{Path(name).name}", tuple(facts))
                        for host_path, guest, *facts in state.credentials:
                            bind_input(host_path, guest, tuple(facts))
                        if state.account is not None:
                            if state.account_identity is None:
                                raise FleetPlanInvalid("Native authentication identity unavailable")
                            auth = (
                                "/config/pi/auth.json"
                                if harness == "pi"
                                else "/home/fleet/.local/share/opencode/auth.json"
                            )
                            bind_input(state.account, auth, state.account_identity)
                if not catalog and str(request.workspace) != "/workspace":
                    bind_workspace(str(request.workspace))
                for root in request.allowed_write_roots:
                    relative = root.relative_to(request.workspace)
                    targets = (PurePosixPath("/workspace") / relative,)
                    for island_target in dict.fromkeys(
                        targets if catalog else (*targets, PurePosixPath(root))
                    ):
                        args.extend(("--bind", str(root), str(island_target)))
                if not catalog and request.read_only_workspace:
                    for protected_relative in sorted(LIVE_CHECKOUT_PROTECTED_PATHS):
                        protected_source = request.workspace / protected_relative
                        protected_targets = dict.fromkeys(
                            (
                                PurePosixPath("/workspace") / protected_relative,
                                PurePosixPath(protected_source),
                            )
                        )
                        if session is not None and protected_relative == PurePosixPath(".git"):
                            for protected_target in protected_targets:
                                args.extend(
                                    (
                                        "--ro-bind-fd",
                                        borrow_pi_mount(session.git_fd),
                                        str(protected_target),
                                    )
                                )
                        elif protected_source.exists():
                            for protected_target in protected_targets:
                                args.extend(
                                    ("--ro-bind", str(protected_source), str(protected_target))
                                )
                for mount in request.read_only_mounts:
                    args.extend(("--ro-bind", str(mount.source), str(mount.target)))
                if request.private_configuration_directory is not None:
                    if self._supports_overlay_src():
                        args.extend(
                            (
                                "--overlay-src",
                                str(request.private_configuration_directory),
                                "--tmp-overlay",
                                "/config/native",
                            )
                        )
                    else:
                        # Older bubblewrap lacks --overlay-src. Bind a
                        # private copy in attempt-owned scratch so
                        # writes stay private and host inputs are
                        # never mutated.
                        import shutil

                        private_copy = paths.config / "native"
                        shutil.copytree(
                            request.private_configuration_directory,
                            private_copy,
                            dirs_exist_ok=True,
                        )
                        args.extend(("--bind", str(private_copy), "/config/native"))
                if request.broker_directory is not None:
                    args.extend(("--ro-bind", str(request.broker_directory), "/run/oh-goon-broker"))
                session_fd = None
                if session is not None:
                    if session.existing_file is None:
                        session_fd = session.directory_fd
                        session_target = PI_SESSION_SANDBOX_DIRECTORY
                    else:
                        session_fd = session.existing_file.fd
                        session_target = PI_SESSION_NEW_FILE
                        args.extend(("--dir", str(PI_SESSION_SANDBOX_DIRECTORY)))
                    args.extend(("--bind-fd", str(session_fd), str(session_target)))
                if writer_namespace is not None and (request.workspace / ".git").exists():
                    # Linked worktree administration remains exclusively with
                    # the trusted lifecycle Git owner. Keep this mask outside
                    # every writable scratch alias and apply it after all other
                    # mounts, including runtime ancestors of the physical alias.
                    hidden_git = Path(directory) / "hidden-git-metadata"
                    hidden_git.write_bytes(b"")
                    hidden_git.chmod(0o400)
                    for metadata_target in dict.fromkeys(
                        (
                            PurePosixPath("/workspace/.git"),
                            PurePosixPath(request.workspace / ".git"),
                        )
                    ):
                        args.extend(("--ro-bind", str(hidden_git), str(metadata_target)))
                canonical_sources = (
                    *_standard_system_roots(),
                    *(
                        mount.source
                        for mount in request.read_only_mounts
                        if mount.target == PurePosixPath(mount.source)
                    ),
                )
                mapping = tuple(
                    sorted(
                        [
                            HostSandboxPathMapping.create(
                                request.workspace, SANDBOX_PATHS.workspace
                            ),
                            *(
                                HostSandboxPathMapping.create(mount.source, mount.target)
                                for mount in request.read_only_mounts
                                if mount.target == PurePosixPath(mount.source)
                                or not any(
                                    mount.source.is_relative_to(root) for root in canonical_sources
                                )
                            ),
                            *(
                                (
                                    HostSandboxPathMapping.create(
                                        request.private_configuration_directory,
                                        PurePosixPath("/config/native"),
                                    ),
                                )
                                if request.private_configuration_directory is not None
                                else ()
                            ),
                        ],
                        key=lambda item: len(str(item.host_root)),
                        reverse=True,
                    )
                )
                argv = tuple(map_host_text_to_sandbox(value, mapping) for value in request.argv)
                environment = {
                    name: (
                        os.pathsep.join(
                            map_host_text_to_sandbox(part, mapping)
                            for part in value.split(os.pathsep)
                        )
                        if name == "PATH"
                        else map_host_text_to_sandbox(value, mapping)
                    )
                    for name, value in request.env.items()
                    if name not in {"SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"}
                }
                environment.update(
                    {
                        "HOME": "/home/fleet",
                        "USERPROFILE": "/home/fleet",
                        "TMPDIR": "/tmp",
                        "TMP": "/tmp",
                        "TEMP": "/tmp",
                        "XDG_CACHE_HOME": "/cache",
                        "XDG_CONFIG_HOME": "/config",
                        "XDG_DATA_HOME": "/home/fleet/.local/share",
                        "XDG_STATE_HOME": "/home/fleet/.local/state",
                    }
                )
                if catalog:
                    environment.update(PATH="/usr/bin:/bin", LANG="C.UTF-8")
                    for name, value in environment.items():
                        args.extend(("--setenv", name, value))
                    argv = (program, "--version") if _preflight else (program, *request.argv[1:])
                hidden: list[tuple[Path, bool]] = []
                _, resource_scope = self._validate_standard_request(
                    request,
                    hidden=hidden if catalog or request.broker_directory is not None else None,
                )
                if hidden:
                    empty_dir = paths.root / "private-directory"
                    empty_dir.mkdir()
                    empty_file = paths.root / "private-file"
                    empty_file.touch()
                    for relative, is_directory in hidden:
                        if catalog and not any(
                            (request.workspace / relative).is_relative_to(root)
                            for root in request.allowed_write_roots
                        ):
                            continue
                        args.extend(
                            (
                                "--ro-bind",
                                str(empty_dir if is_directory else empty_file),
                                str(Path("/workspace") / relative),
                            )
                        )
                args.extend(
                    (
                        "--chdir",
                        "/workspace"
                        if catalog
                        else str(request.read_only_mount_cwd or request.cwd),
                        "--",
                        *argv,
                    )
                )
                native_observer = process_observer
                if writer_namespace is not None:
                    original_observer = process_observer or current_command_process_observer()

                    def observe_candidate_process(event: CommandProcessLifecycleEvent) -> None:
                        if event.kind == "PROCESS_STARTING" and (
                            not request.read_only_workspace or request.allowed_write_roots
                        ):
                            assert request.workspace_materialization is not None
                            event = replace(
                                event,
                                workspace_materialization_id=(
                                    request.workspace_materialization.materialization_id
                                ),
                            )
                        if original_observer is not None:
                            original_observer(event)
                        assert writer_namespace is not None
                        writer_namespace.observe(event)

                    native_observer = observe_candidate_process
                if session is not None:
                    original_session_observer = (
                        native_observer or current_command_process_observer()
                    )

                    def observe_session_process(event: CommandProcessLifecycleEvent) -> None:
                        if original_session_observer is not None:
                            original_session_observer(event)
                        assert session is not None
                        if event.kind == "PROCESS_STARTING":
                            self._require_pi_session_pin_identity(session)

                    native_observer = observe_session_process
                try:
                    result = run_command(
                        *resource_scope,
                        *args,
                        timeout=timeout,
                        env={**environment, **self._standard_resource_environment},
                        preserve_native_executable_path=False,
                        cancel_requested=cancel_requested,
                        termination_requested=request.termination_requested,
                        stream_output=stream_output,
                        process_observer=native_observer,
                        runtime_supervision=runtime_supervision,
                        terminal=request.terminal,
                        require_process_group_quiescence=catalog or session is not None,
                        input_data=None if _preflight else request.input_data,
                        input_source=request.input_source,
                        pass_fds=(
                            status.fileno(),
                            *(writer_namespace.pass_fds if writer_namespace is not None else ()),
                            *pi_workspace_fds,
                            *native_input_fds,
                            *((session_fd,) if session_fd is not None else ()),
                        ),
                        max_capture_bytes_per_stream=MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM,
                        retain_output_tail=request.retain_output_tail,
                        preserve_stdout_whitespace=request.preserve_stdout_whitespace,
                    )
                except (
                    CommandTimeoutExpired,
                    CommandCancelledError,
                    CommandOutputLimitExceeded,
                ) as exc:
                    pending_error = exc
                if not _preflight:
                    status.seek(0)
                    acknowledged = _standard_workload_exec_completed(
                        status.read(4097), result.returncode if result is not None else None
                    )
                if writer_namespace is not None:
                    writer_scope = writer_namespace.evidence(
                        result.physical_execution_id
                        if result is not None
                        else getattr(pending_error, "physical_execution_id", None)
                        or writer_namespace.physical_execution_id
                        if pending_error is not None
                        else None
                    )
        except OSError as exc:
            if pending_error is None:
                if (
                    result is not None
                    and not _preflight
                    and (acknowledged or writer_scope is not None and result.returncode != 0)
                ):
                    return replace(
                        result,
                        standard_isolation=_standard_isolation_evidence(
                            request,
                            filesystem_cleanup="unverified",
                            writer_scope=writer_scope,
                            preflight="verified" if acknowledged else "not_recorded",
                        ),
                        stderr=(
                            result.stderr + "\nStandard sandbox filesystem cleanup is unverified"
                        ).strip(),
                    )
                if request.protected_execution:
                    raise CapabilityUnavailable(
                        "Protected execution unavailable; backend=bubblewrap; phase=mount_namespace_setup; "
                        f"mechanism=filesystem_or_native_launch; errno={exc.errno}; cleanup=unverified"
                    ) from exc
                raise FleetPlanInvalid(
                    "Standard sandbox filesystem/namespace setup or cleanup could not be established"
                ) from exc
            cleanup_error = exc
        cleanup_verified = (
            cleanup_error is None and directory is not None and not Path(directory).exists()
        )
        if pending_error is not None:
            # Even a killed monitor can prove filesystem disposal. Preserve missing
            # exec acknowledgement independently of the actual cleanup result.
            if (
                acknowledged
                or writer_scope is not None
                or (request.broker_directory is not None or request.catalog_agent is not None)
            ):
                pending_error.__dict__["standard_isolation"] = _standard_isolation_evidence(
                    request,
                    filesystem_cleanup="verified" if cleanup_verified else "unverified",
                    writer_scope=writer_scope,
                    preflight="verified" if acknowledged else "not_recorded",
                )
            if cleanup_error is not None:
                pending_error.add_note("Standard sandbox filesystem cleanup is unverified")
                raise pending_error from cleanup_error
            raise pending_error
        if not cleanup_verified:
            if (
                result is not None
                and not _preflight
                and (acknowledged or writer_scope is not None and result.returncode != 0)
            ):
                return replace(
                    result,
                    standard_isolation=_standard_isolation_evidence(
                        request,
                        filesystem_cleanup="unverified",
                        writer_scope=writer_scope,
                        preflight="verified" if acknowledged else "not_recorded",
                    ),
                    stderr=(
                        result.stderr + "\nStandard sandbox filesystem cleanup is unverified"
                    ).strip(),
                )
            raise FleetPlanInvalid("Standard sandbox filesystem cleanup could not be verified")
        assert result is not None
        if _preflight:
            return result
        if not acknowledged:
            if request.protected_execution:
                raise CapabilityUnavailable(
                    "Protected execution unavailable; backend=bubblewrap; phase=setup; "
                    f"mechanism=native_workload_exec_ack; child_exit={result.returncode}"
                )
            if result.returncode == 0:
                raise FleetPlanInvalid(
                    "Standard sandbox completed without native workload-exec evidence"
                )
            if writer_scope is not None:
                return replace(
                    result,
                    standard_isolation=_standard_isolation_evidence(
                        request, writer_scope=writer_scope, preflight="not_recorded"
                    ),
                )
            return result
        return replace(
            result,
            standard_isolation=_standard_isolation_evidence(request, writer_scope=writer_scope),
        )

    def configuration_identity(self) -> str:
        return stable_id(
            "process-isolation-backend",
            {
                "backend": self.capabilities.backend_id,
                "requires_local_resource_intent": self.require_local_resource_intent,
                "bwrap_sha256": _executable_sha256(self.executable),
                "ip_sha256": _executable_sha256(self.ip_executable),
                "nft_sha256": _executable_sha256(self.nft_executable),
                "egress_pool": self.egress_pool,
                "resources": cgroup_configuration_identity(self),
                **(
                    {
                        "standard_resource_executable": _executable_sha256(
                            self.standard_resource_executable
                        ),
                        "standard_resource_query_executable": _executable_sha256(
                            self.standard_resource_query_executable
                        ),
                    }
                    if self.standard_resource_executable is not None
                    else {}
                ),
            },
        )

    def require_available(self, plan: ResolvedFleetPlan) -> None:
        if os.name == "nt" or not self.executable or not Path(self.executable).is_file():
            raise FleetPlanInvalid(
                "Strict Fleet CI/CD isolation requires the bubblewrap (bwrap) backend on this host; "
                "execution is denied rather than downgraded to process-only isolation"
            )
        execution = plan.execution
        if not isinstance(execution, CicdExecutionPolicy):
            raise FleetPlanInvalid(
                "Bubblewrap strict resource enforcement is only valid for CI/CD plans"
            )
        require_cgroup_v2_host(self, execution.resources)
        if any(
            step.capabilities.egress.mode in {"cidr_allowlist", "hostname_allowlist"}
            for step in plan.steps
        ):
            require_restricted_egress_host(self)

    def execute(
        self,
        request: IsolatedProcessRequest | StandardIsolatedProcessRequest,
        *,
        timeout: float | None,
        cancel_requested: Callable[[], bool] | None,
        stream_output: CommandOutputObserver | None = None,
        process_observer: CommandProcessObserver | None = None,
        runtime_supervision: CommandRuntimeSupervision | None = None,
    ) -> CommandResult:
        if isinstance(request, StandardIsolatedProcessRequest):
            return self._execute_standard(
                request,
                timeout=timeout,
                cancel_requested=cancel_requested,
                stream_output=stream_output,
                process_observer=process_observer,
                runtime_supervision=runtime_supervision,
            )
        require_original_agent_source_mount_authority(request)
        verify_selected_backend(self, request)
        proof: LocalLaceIntentProof | None = None
        # Optional original LACE admission is an explicit None, never an unbound proof.
        # Strict mode still rejects before physical allocation when it is missing.
        # Strict opt-in: journal commit precedes cgroup/native network/mount effects.
        # No synthetic intent, implicit admission, or fallback when required.
        if self.require_local_resource_intent and request.local_resource_intent is None:
            raise FleetPlanInvalid(
                "authenticated local LACE RESOURCE_INTENT missing before physical work"
            )
        if request.local_resource_intent is not None:
            if not callable(getattr(request.local_resource_intent, "reserve", None)):
                raise FleetPlanInvalid("original local LACE reservation owner required")
            proof = request.local_resource_intent.reserve(request, self)
            if (
                type(proof) is not LocalLaceIntentProof
                or proof.run_id != request.fleet_run_id
                or proof.step_id != request.step_id
                or proof.command_ordinal != request.command_ordinal
                or type(proof.run_seq) is not int
                or proof.run_seq < 2
                or type(proof.attempt_identity) is not str
                or not proof.attempt_identity.startswith("sha256:")
                or len(proof.attempt_identity) != 71
                or type(proof.mounts_identity) is not str
                or not proof.mounts_identity.startswith("sha256:")
                or len(proof.mounts_identity) != 71
            ):
                raise FleetPlanInvalid("local LACE journal did not return exact committed intent")
            _require_original_signed_mount_identity(request, proof.mounts_identity)
        if self.require_local_resource_intent and not callable(
            getattr(request.local_resource_intent, "observe", None)
        ):
            raise FleetPlanInvalid(
                "original local LACE allocation recorder required before physical work"
            )
        if self.require_local_resource_intent and not callable(
            getattr(request.local_resource_intent, "require_effect_authority", None)
        ):
            raise FleetPlanInvalid("original LACE pre-effect revocation fence missing")

        def require_effect_authority() -> None:
            if self.require_local_resource_intent:
                # One original Fleet owner, one signed intent. Revalidation is
                # not a new admission or permission minted from a local scan.
                assert request.local_resource_intent is not None and proof is not None
                request.local_resource_intent.require_effect_authority(proof)

        termination_requested = request.termination_requested
        effective_cancel_requested = cancel_requested
        if termination_requested is not None:

            def effective_cancel_requested() -> bool:
                if termination_requested() is not None:
                    return True
                return cancel_requested is not None and cancel_requested()

        # Pin EVERY prepared source before cgroup/network allocation; no late
        # pathname resolution by Bubblewrap and no unsupported-binary fallback.
        require_bubblewrap_fd_binding(self.executable)
        with OriginalBindSourceLease.pin_prepared(request) as mount_source_lease:
            resources = request.attempt.resources
            # Recheck the ONE original signed Enforcer reservation before
            # invoking native owners. A prior reserve is not an effect-time
            # grant; stale epochs must reject before LACE admission/work.
            require_effect_authority()
            resource_lease = CgroupV2AttemptLease.create(
                self,
                request.attempt.paths.root,
                resources,
                nested_strict_execution=request.attempt.nested_strict_execution,
            )
            require_effect_authority()
            network_lease = RestrictedEgressLease.create(
                self,
                request.attempt.paths.root,
                request.attempt.egress,
            )
            if self.require_local_resource_intent:
                assert proof is not None
                binding = lace_resource_binding(proof)
                resource_lease.lace_intent = binding
                if network_lease is not None:
                    network_lease.lace_intent = binding
            require_effect_authority()
            resource_lease.open()
            try:
                if network_lease is not None:
                    require_effect_authority()
                    network_lease.open(cancel_requested=effective_cancel_requested)
                if self.require_local_resource_intent:
                    # The collector reads original cgroup and native network owner
                    # state; it cannot accept workload-supplied resource names.
                    observed = observe_local_allocation(
                        resource_lease, network_lease, request, proof=proof
                    )
                    assert proof is not None
                    cast(LocalLaceAllocationRecorder, request.local_resource_intent).observe(
                        proof, observed
                    )
                if request.attempt.nested_strict_execution:
                    assert resource_lease.nested_delegation is not None
                    mount_source_lease.pin_dynamic_cgroup(resource_lease.nested_delegation)
                mount_source_lease.verify_kernel_custody()
                launch = sandbox_process_launch(request)
                with bind_atomic_runtime_authority(request, launch) as atomic_authority:
                    atomic_authority.verify_kernel_custody()
                    argv, env = self._command(
                        request,
                        launch=launch,
                        atomic_authority=atomic_authority,
                        network_prefix=network_lease.command_prefix() if network_lease else (),
                        signed_mounts_identity=proof.mounts_identity if proof is not None else None,
                        mount_source_lease=mount_source_lease,
                        nested_cgroup_root=(
                            resource_lease.nested_delegation
                            if request.attempt.nested_strict_execution
                            else None
                        ),
                    )
                    atomic_authority.rewind_for_bubblewrap()
                    # One last original-lease check immediately before process
                    # handoff. This is not a claim about kernel mount teardown.
                    inherited_fds = _require_original_native_fd_handoff(
                        argv,
                        atomic_authority,
                        mount_source_lease,
                    )
                    require_effect_authority()
                    result = run_command(
                        *resource_lease.command_prefix(),
                        *argv,
                        timeout=timeout,
                        cwd=None,
                        env=env,
                        preserve_native_executable_path=False,
                        cancel_requested=effective_cancel_requested,
                        termination_requested=termination_requested,
                        stream_output=stream_output,
                        process_observer=process_observer,
                        runtime_supervision=runtime_supervision,
                        pass_fds=inherited_fds,
                        max_capture_bytes_per_stream=MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM,
                        preserve_stdout_whitespace=request.preserve_stdout_whitespace,
                    )
                    # This confirms only this process's original bind-FD release.
                    # It is not unmounting, LACE teardown, or an Agent execution grant.
                    mount_source_lease.release_pins_after_process()
                    return replace(
                        result,
                        runtime_authority=atomic_authority.receipt,
                        execution_authority_economics=(
                            (atomic_authority.economics,)
                            if atomic_authority.economics is not None
                            else ()
                        ),
                    )
            finally:
                _close_local_resource_leases(network_lease, resource_lease)

    def _command(
        self,
        request: IsolatedProcessRequest,
        *,
        launch: SandboxProcessLaunch,
        atomic_authority: AtomicRuntimeAuthorityLease,
        network_prefix: tuple[str, ...],
        nested_cgroup_root: Path | None = None,
        signed_mounts_identity: str | None = None,
        mount_source_lease: OriginalBindSourceLease | None = None,
    ) -> tuple[tuple[str, ...], dict[str, str]]:
        args = _prepare_mounts(
            self.executable,
            request,
            atomic_authority=atomic_authority,
            network_prefix=network_prefix,
            nested_cgroup_root=nested_cgroup_root,
            signed_mounts_identity=signed_mounts_identity,
            mount_source_lease=mount_source_lease,
        )
        args.extend(("--chdir", str(launch.cwd), "--", *launch.argv))
        env = dict(launch.env)
        if nested_cgroup_root is not None:
            env[NESTED_CGROUP_DELEGATED_ENV] = "1"
            env[NESTED_CGROUP_SUBGROUP_ENV] = NESTED_CGROUP_PROCESS_SUBGROUP
        return tuple(args), env


def _require_original_native_fd_handoff(
    argv: tuple[str, ...],
    atomic_authority: AtomicRuntimeAuthorityLease,
    mount_source_lease: OriginalBindSourceLease,
) -> tuple[int, ...]:
    """One pre-spawn FD inheritance roster from both ORIGINAL live leases.

    No independently reassembled mount authority: the pinned bind lease checks
    the exact original Bubblewrap argv while the sealed runtime lease checks
    the admitted executable/interpreter bytes. Reject descriptor number aliasing
    across the two owners *before* run_command (which otherwise deduplicates
    inherited descriptors). Real mount consumption and teardown remain unproven.
    """
    # This is the completed Bubblewrap argv, unlike the pre-command mount
    # builder. A lost separator must not let Step-controlled tokens count as
    # mount options or otherwise impersonate the original signed FD roster.
    if "--" not in argv or argv.index("--") == 0 or argv.index("--") == len(argv) - 1:
        raise FleetPlanInvalid("Original Bubblewrap child-command boundary missing")
    atomic_authority.verify_kernel_custody()
    mount_source_lease.verify_fd_argv(list(argv))
    atomic_fds = atomic_authority.pass_fds
    mount_fds = mount_source_lease.pass_fds
    inherited_fds = (*atomic_fds, *mount_fds)
    if (
        not atomic_fds
        or not mount_fds
        or any(type(fd) is not int or fd < 3 for fd in inherited_fds)
        or len(set(inherited_fds)) != len(inherited_fds)
    ):
        raise FleetPlanInvalid("Original sealed and native bind FD custody overlaps or is invalid")
    return inherited_fds


def _close_local_resource_leases(
    network_lease: RestrictedEgressLease | None,
    resource_lease: CgroupV2AttemptLease,
) -> None:
    """Try both native teardown owners even if the first one fails.

    A failed network release must never suppress cgroup killing and process
    quiescence. Failures retain their respective durable recovery records.
    """
    failures: list[BaseException] = []
    for lease in (network_lease, resource_lease):
        if lease is None:
            continue
        try:
            lease.close()
        except BaseException as exc:
            failures.append(exc)
    if len(failures) > 1:
        raise BaseExceptionGroup("Bubblewrap local physical teardown UNPROVEN", failures)
    if failures:
        raise failures[0]


def _require_original_signed_mount_identity(
    request: IsolatedProcessRequest,
    signed_mounts_identity: str,
) -> None:
    """Consume one original signed mount meaning, never infer mount authority.

    Covers exact managed sources/targets and frozen host tools. This is not
    independent kernel mount or teardown proof. Agent source remains denied by
    require_original_agent_source_mount_authority at both effect boundaries.
    """
    if (
        type(signed_mounts_identity) is not str
        or local_resource_identities(request)["mounts"] != signed_mounts_identity
    ):
        raise FleetPlanInvalid(
            "Bubblewrap mount sources differ from original signed RESOURCE_INTENT"
        )


def _prepare_mounts(
    executable: str,
    request: IsolatedProcessRequest,
    *,
    atomic_authority: AtomicRuntimeAuthorityLease,
    network_prefix: tuple[str, ...],
    nested_cgroup_root: Path | None = None,
    signed_mounts_identity: str | None = None,
    mount_source_lease: OriginalBindSourceLease | None = None,
) -> list[str]:
    require_original_agent_source_mount_authority(request)
    # A native reservation may not silently downgrade its signed mount identity
    # to the legacy optional path if a caller drops the forwarding argument.
    # Both the original RESOURCE_INTENT and the final mount builder consume
    # that exact identity; the compiler must not re-infer it from the request.
    if request.local_resource_intent is not None and signed_mounts_identity is None:
        raise FleetPlanInvalid("Original signed RESOURCE_INTENT mount identity required at launch")
    if signed_mounts_identity is not None:
        _require_original_signed_mount_identity(request, signed_mounts_identity)
    verify_runtime_root(request.attempt.runtime_root)
    args = [
        *network_prefix,
        *_bubblewrap_prefix(
            executable,
            egress_mode=request.attempt.egress.mode,
            require_cgroup_namespace=nested_cgroup_root is not None,
        ),
    ]
    args.extend(("--ro-bind", str(request.attempt.runtime_root.root), "/"))
    if nested_cgroup_root is not None:
        args.extend(("--bind", str(nested_cgroup_root), "/sys/fs/cgroup"))
    args.extend(("--proc", str(SANDBOX_PATHS.proc), "--dev", str(SANDBOX_PATHS.dev)))
    attempt = request.attempt
    for name in ("passwd", "group", "nsswitch.conf", "hosts"):
        args.extend(("--ro-bind", str(attempt.paths.etc / name), str(SANDBOX_PATHS.etc / name)))
    if request.read_only_workspace is None:
        args.extend(("--bind", str(attempt.paths.workspace), str(SANDBOX_PATHS.workspace)))
    else:
        verify_clean_source_snapshot(
            request.read_only_workspace,
            label="Bubblewrap read-only execution workspace",
        )
        args.extend(
            (
                "--ro-bind",
                str(request.read_only_workspace.snapshot_path),
                str(SANDBOX_PATHS.workspace),
            )
        )
    args.extend(("--bind", str(attempt.paths.home), str(SANDBOX_PATHS.home)))
    args.extend(("--bind", str(attempt.paths.tmp), str(SANDBOX_PATHS.tmp)))
    if not any(binding.sandbox_path == SANDBOX_PATHS.cache for binding in attempt.sandbox_bindings):
        args.extend(("--bind", str(attempt.paths.cache), str(SANDBOX_PATHS.cache)))
    args.extend(("--bind", str(attempt.paths.config), str(SANDBOX_PATHS.config)))
    if request.agent_source_mount is not None:
        mount = request.agent_source_mount
        # Physical entry still refuses this path; once native custody is
        # qualified, it must be the SAME source/target/mode as signed intent.
        args.extend(("--ro-bind", mount.source, mount.target))
    _append_managed_inputs(args, request)
    _append_toolchain(args, request.attempt.host_tools)
    _append_atomic_execution_mounts(args, atomic_authority)
    # P1/B27B1: validate the *complete* mount argv against original prepared
    # sources and exact sealed FD descriptors before starting Bubblewrap. This
    # is a local prelaunch invariant, NOT a kernel inventory/teardown proof.
    _require_original_native_mount_argv(args, request, atomic_authority, nested_cgroup_root)
    if mount_source_lease is not None:
        mount_source_lease.consume_validated_argv(args)
    return args


def _require_original_native_mount_argv(
    args: list[str],
    request: IsolatedProcessRequest,
    atomic_authority: AtomicRuntimeAuthorityLease,
    nested_cgroup_root: Path | None,
) -> None:
    """Prevent an omitted/substituted mount in the ONE existing bwrap builder.

    Compare *all* effectful bind/data mounts, not merely the managed-input
    subset in the original signed mount descriptor. The runtime/root and
    writable source paths are already bound by original RESOURCE_INTENT's
    runtime/workspace identities. This proves argv correspondence only: native
    namespace, mount-FD custody and post-teardown absence remain UNVERIFIED.
    """
    attempt = request.attempt
    # The same prepared roster committed by original RESOURCE_INTENT, not a
    # second independently assembled list of trusted native mount sources.
    expected: list[tuple[str, str, str]] = [
        (mount.mode, mount.source, mount.target)
        for mount in prepared_original_native_mounts(request)
    ]
    if nested_cgroup_root is not None:
        expected.insert(1, ("--bind", str(nested_cgroup_root), "/sys/fs/cgroup"))
    expected += [
        ("--ro-bind", str(b.snapshot_path), str(b.sandbox_path)) for b in attempt.sandbox_bindings
    ]
    for t in attempt.host_tools:
        expected.append(
            ("--ro-bind", str(t.execution_snapshot_path), str(SANDBOX_PATHS.toolchain / t.name))
        )
        if t.name == "sh":
            expected.append(("--ro-bind", str(t.execution_snapshot_path), "/bin/sh"))
    expected += [
        ("--ro-bind-data", str(f.descriptor), str(f.sandbox_path))
        for f in atomic_authority.bubblewrap_bindings
    ]
    if request.agent_source_mount is not None:
        # A sealed --ro-bind-data is still an overlay: it must not shadow
        # any path below (or enclosing) the signed Agent source. Reuse the
        # original mount-descriptor rule rather than inventing another rule.
        from oh_goon.core.ports.original_mount_intent import require_unshadowed_agent_mount_targets

        try:
            require_unshadowed_agent_mount_targets(
                tuple(target for _, _, target in expected),
                request.agent_source_mount.target,
            )
        except ValueError as exc:
            raise FleetPlanInvalid(str(exc)) from exc
    # Fail closed for a changed source, target, mount mode, omitted mount, extra
    # bind or substituted sealed FD. Only the original builder constructs argv.
    # Fail-closed on a new mount-producing Bubblewrap switch: future mounts
    # must first join the original prepared-resource inventory.
    forbidden = {
        "--bind-try",
        "--ro-bind-try",
        "--dev-bind",
        "--dev-bind-try",
        "--tmpfs",
        "--overlay",
        "--ro-overlay",
        "--file",
        "--dir",
        "--symlink",
    }
    if any(flag in forbidden for flag in args):
        raise FleetPlanInvalid("Bubblewrap unregistered native mount switch")
    observed = [
        tuple(args[i : i + 3])
        for i, value in enumerate(args)
        if value in ("--bind", "--ro-bind", "--ro-bind-data")
    ]
    if observed != expected or len(set(observed)) != len(observed):
        raise FleetPlanInvalid(
            "Bubblewrap native mount argv differs from original prepared resources"
        )
    # The sealed executable intentionally overlays its frozen tool path. Exact
    # ordered comparison above admits that prepared overlay while rejecting an
    # extra mount or a reordered path bind that would hide the sealed bytes.
    for option, target in (("--proc", str(SANDBOX_PATHS.proc)), ("--dev", str(SANDBOX_PATHS.dev))):
        if sum(args[i : i + 2] == [option, target] for i in range(len(args) - 1)) != 1:
            raise FleetPlanInvalid("Bubblewrap synthetic native mount differs from prepared target")
    for f in atomic_authority.bubblewrap_bindings:
        item = ["--ro-bind-data", str(f.descriptor), str(f.sandbox_path)]
        at = next((i for i in range(len(args) - 2) if args[i : i + 3] == item), -1)
        if at < 2 or args[at - 2 : at] != ["--perms", f"{f.mode:o}"]:
            raise FleetPlanInvalid(
                "Bubblewrap sealed runtime FD or mode differs from original authority"
            )
    # The root and writable/atomic targets are still NOT signed as a complete
    # independent native resource envelope; never promote this to Gate B.


def _append_atomic_execution_mounts(
    args: list[str], atomic_authority: AtomicRuntimeAuthorityLease
) -> None:
    # Bubblewrap closes file descriptors that are not referenced by an FD-aware
    # option during its setup.  Passing /proc/self/fd/<n> as an ordinary
    # --ro-bind source therefore races against Bubblewrap's own FD cleanup and
    # fails before the mount is created.  --ro-bind-data declares the inherited
    # sealed memfd as an input, so Bubblewrap retains it and copies those exact
    # immutable bytes into a read-only bind-mounted file at the admitted path.
    for runtime_file in atomic_authority.bubblewrap_bindings:
        args.extend(
            (
                "--perms",
                f"{runtime_file.mode:o}",
                "--ro-bind-data",
                str(runtime_file.descriptor),
                str(runtime_file.sandbox_path),
            )
        )


def _append_managed_inputs(args: list[str], request: IsolatedProcessRequest) -> None:
    for binding in request.attempt.sandbox_bindings:
        verify_snapshot(
            binding.snapshot_path,
            binding.identity,
            label=f"managed runtime input {binding.declared_path}",
        )
        if binding.sandbox_path is None:
            raise FleetPlanInvalid("Managed runtime input is missing its sandbox path")
        args.extend(("--ro-bind", str(binding.snapshot_path), str(binding.sandbox_path)))


def _append_toolchain(args: list[str], bindings: tuple[HostToolBinding, ...]) -> None:
    for binding in bindings:
        verify_snapshot(
            binding.snapshot_path,
            binding.identity,
            label=f"frozen host tool {binding.name}",
        )
        verify_snapshot(
            binding.execution_snapshot_path,
            binding.execution_identity,
            label=f"frozen host tool launcher {binding.name}",
        )
        args.extend(
            (
                "--ro-bind",
                str(binding.execution_snapshot_path),
                str(SANDBOX_PATHS.toolchain / binding.name),
            )
        )
        if binding.name == "sh":
            # GNU Make may execute shell recipe fragments through /bin/sh. Expose the
            # frozen shell at that conventional interpreter path only for Steps that
            # explicitly own the sh capability; the run-wide runtime root contains
            # only a non-executable mount placeholder.
            args.extend(("--ro-bind", str(binding.execution_snapshot_path), "/bin/sh"))


def _bubblewrap_prefix(
    executable: str,
    *,
    egress_mode: str,
    require_cgroup_namespace: bool = False,
) -> list[str]:
    args = [
        executable,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup" if require_cgroup_namespace else "--unshare-cgroup-try",
    ]
    if egress_mode == "none":
        args.append("--unshare-net")
    elif egress_mode not in {"host_unrestricted", "cidr_allowlist"}:
        raise FleetPlanInvalid(f"Unsupported Fleet egress mode: {egress_mode}")
    return args


def _executable_sha256(path: str | None) -> str | None:
    if path is None:
        return None
    candidate = Path(path)
    if not candidate.is_file():
        return None
    digest = hashlib.sha256()
    with candidate.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _standard_isolation_evidence(
    request: StandardIsolatedProcessRequest,
    *,
    filesystem_cleanup: Literal["verified", "unverified"] = "verified",
    writer_scope: PlanWorkspaceWriterScopeEvidence | None = None,
    preflight: Literal["verified", "not_recorded"] = "verified",
) -> PlanStandardIsolationEvidence:
    policy = request.resources
    limited = any(value is not None for value in policy.model_dump().values())
    return PlanStandardIsolationEvidence(
        backend=PlanIsolationBackendEvidence(
            backend_id="bubblewrap",
            configuration_id=request.backend_configuration_id,
            kernel_boundary="shared_host_kernel",
            remote_execution=False,
            experimental=False,
        ),
        credential_visibility=request.catalog_agent.native_account_access
        if request.catalog_agent is not None
        else "none",
        host_and_external_ip_networking="host_unrestricted" if request.host_network else "denied",
        workspace_read_only=request.read_only_workspace,
        scoped_write_roots=tuple(
            root.relative_to(request.workspace).as_posix() for root in request.allowed_write_roots
        ),
        protected_paths=tuple(path.as_posix() for path in sorted(LIVE_CHECKOUT_PROTECTED_PATHS))
        if request.read_only_workspace and request.catalog_agent is None
        else (),
        preflight=preflight,
        filesystem_cleanup=filesystem_cleanup,
        broker_socket_mounted=request.broker_directory is not None,
        private_configuration_overlay=request.private_configuration_directory is not None,
        resources=PlanResourceEvidence(
            cpu_millis=policy.cpu_millis,
            memory_bytes=policy.memory_bytes,
            max_processes=policy.max_processes,
        )
        if limited
        else None,
        resource_owner="systemd_user_scope" if limited else "none",
        workspace_writer_scope=writer_scope,
    )


def _standard_workload_exec_completed(payload: bytes, returncode: int | None) -> bool:
    """Use Bubblewrap's native successful-exec acknowledgement, not exit status alone.

    The native monitor closes this descriptor in the sandbox child. It emits
    exit-code only after setup and exec succeeded, including nonzero workloads.
    Namespace/setup/exec failures have no final exit-code acknowledgement.
    """
    if len(payload) > 4096:
        return False
    try:
        records = [json.loads(line) for line in payload.splitlines() if line]
    except (UnicodeDecodeError, ValueError):
        return False
    return (
        len(records) == 2
        and isinstance(records[0], dict)
        and type(records[0].get("child-pid")) is int
        and records[0]["child-pid"] > 0
        and isinstance(records[1], dict)
        and set(records[1]) == {"exit-code"}
        and type(records[1]["exit-code"]) is int
        and (returncode is None or records[1]["exit-code"] == returncode)
    )


def managed_harness_command(
    backend: object,
    selected: ResolvedNativeAgent,
    argv: tuple[str, ...],
    *,
    control: Path,
    environment: Mapping[str, str],
    read_only: bool,
) -> tuple[str, ...]:
    """Give the CLI a private mount and PID namespace inside the existing relay.

    Share only the outer namespace's isolated network. The relay retains the
    controller interpreter, package, host aliases, broker socket and evidence state.
    """
    if not isinstance(backend, BubblewrapProcessIsolation):
        raise FleetPlanInvalid("Managed agent requires its admitted Bubblewrap backend")
    args = [
        backend.executable,
        "--unshare-user",
        "--unshare-pid",
        "--die-with-parent",
        "--clearenv",
        *_standard_system_binds(),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--ro-bind",
        "/etc",
        "/etc",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/home/fleet",
        "--dir",
        "/cache",
        "--bind",
        "/config/native",
        "/config/native",
        "--ro-bind",
        "/tmp/evidence.sock",
        "/run/evidence.sock",
        "--ro-bind",
        "/run/capture",
        "/run/capture",
        "--ro-bind",
        "/run/control",
        "/run/control",
    ]
    if read_only:
        args.extend(("--ro-bind", "/run/capture/repo", "/workspace"))
    else:
        args.extend(("--bind", "/workspace", "/workspace"))
    if selected.uses_persistent_pi_session:
        directory = str(PI_SESSION_SANDBOX_DIRECTORY)
        args.extend(("--bind", directory, directory))
    program = Path(argv[0])
    roots = [Path(path) for path in selected.definition.runtime_roots]
    if not any(program.is_relative_to(root) for root in roots):
        roots.append(program)
    executable = str(program)
    package = Path(__file__).resolve().parents[1]
    for index, root in enumerate(roots):
        source = root.resolve(strict=True)
        if any(
            source.is_relative_to(path) or path.is_relative_to(source)
            for path in (package, Path(sys.prefix).resolve())
        ):
            raise FleetPlanInvalid("Native runtime overlaps the controller installation")
        target = Path(f"/opt/native/{index}")
        args.extend(("--ro-bind", str(source), str(target)))
        if program.is_relative_to(root):
            executable = str(target / program.relative_to(root))
    fixed = {
        "HOME": "/home/fleet",
        "USERPROFILE": "/home/fleet",
        "PATH": "/usr/bin:/bin",
        "XDG_DATA_HOME": "/home/fleet/.local/share",
        "XDG_CONFIG_HOME": "/config",
        "XDG_CACHE_HOME": "/cache",
        "XDG_STATE_HOME": "/home/fleet/.local/state",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
    }
    for key in (
        "PI_CODING_AGENT_DIR",
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_CONFIG_DIR",
        "CODEX_HOME",
        "OH_GOON_NATIVE_BROKER_KEY",
    ):
        if key in environment:
            fixed[key] = environment[key].replace(str(control), "/run/control")
    for key, value in fixed.items():
        args.extend(("--setenv", key, value))
    args.extend(("--chdir", "/workspace", "--", executable))
    args.extend(value.replace(str(control), "/run/control") for value in argv[1:])
    return tuple(args)


def _standard_system_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for value in _STANDARD_RUNTIME_DIRECTORIES:
        path = Path(value).resolve()
        if path.is_dir() and not any(path.is_relative_to(root) for root in roots):
            roots.append(path)
    return tuple(roots)


def _standard_system_binds() -> tuple[str, ...]:
    """Read-only operating-system runtime paths, excluding host homes and services."""
    arguments: list[str] = []
    for value in _STANDARD_RUNTIME_DIRECTORIES:
        path = Path(value)
        if path.is_dir():
            arguments.extend(("--ro-bind", str(path.resolve()), value))
    return tuple(arguments)


def _require_pi_store_separation(
    source: Path, pi_store: Path, *, allow_public_release: bool = False
) -> None:
    """Protect the default native store while retaining explicit release code mounts."""
    if (source.is_relative_to(pi_store) or pi_store.is_relative_to(source)) and not (
        allow_public_release and source.is_relative_to(pi_store / "install" / "releases")
    ):
        raise FleetPlanInvalid("Native mounts cannot expose the default Pi personal state")


def _require_standard_bind_structure(
    root: Path,
    *,
    system_runtime_roots: tuple[Path, ...] = (),
    private_file_identities: frozenset[tuple[int, int]] = frozenset(),
    writable: bool = False,
    hidden: list[tuple[Path, bool]] | None = None,
    agent_files: frozenset[str] | None = None,
) -> None:
    """Reject host IPC/special objects without reading file contents or following directory links.

    This is a bounded physical mount check, not repository retrieval or another
    source identity. System runtime links to synthetic /dev devices resolve
    inside the sandbox. Host IPC outside the bound system roots is absent from
    that view; the workspace and selected inputs independently reject host IPC.
    """
    pending = [root]
    inspected = 0
    synthetic = {Path("/dev") / name for name in ("null", "zero", "random", "urandom", "tty")}

    def require_symlink_target(path: Path) -> None:
        # The kernel can establish an ordinary target's fresh type/inode
        # without resolving every path prefix again in Python. Special
        # targets still need the canonical path for visibility exceptions.
        # Preserve the original resolution/error path for lookup failures,
        # including chains beyond the kernel's symlink traversal limit.
        try:
            target_metadata = path.stat()
        except OSError:
            target_metadata = None
        if target_metadata is not None:
            if (target_metadata.st_dev, target_metadata.st_ino) in private_file_identities:
                raise FleetPlanInvalid("Native bind exposes a private application file alias")
            if stat.S_ISREG(target_metadata.st_mode) or stat.S_ISDIR(target_metadata.st_mode):
                return
        try:
            target = path.resolve(strict=True)
            target_metadata = target.stat()
            target_mode = target_metadata.st_mode
        except FileNotFoundError:
            return  # A dangling link conveys no host endpoint.
        if (target_metadata.st_dev, target_metadata.st_ino) in private_file_identities:
            raise FleetPlanInvalid("Native bind exposes a private application file alias")
        if system_runtime_roots and (
            target in synthetic
            or (
                (stat.S_ISSOCK(target_mode) or stat.S_ISFIFO(target_mode))
                and not any(target.is_relative_to(bound) for bound in system_runtime_roots)
            )
        ):
            return
        if not (stat.S_ISREG(target_mode) or stat.S_ISDIR(target_mode)):
            raise FleetPlanInvalid(
                "Standard sandbox bind symlink exposes a host IPC/special object: "
                f"{path} -> {target}"
            )

    while pending:
        path = pending.pop()
        metadata = path.lstat()
        inspected += 1
        if inspected > 1_000_000:
            raise FleetPlanInvalid("Standard sandbox bind exceeds its physical entry budget")
        if (metadata.st_dev, metadata.st_ino) in private_file_identities:
            raise FleetPlanInvalid("Native bind exposes a private application file alias")
        if writable and (
            stat.S_ISLNK(metadata.st_mode)
            or (stat.S_ISREG(metadata.st_mode) and metadata.st_nlink != 1)
        ):
            raise FleetPlanInvalid(
                "Scoped native write roots cannot expose symlinks or hardlinked files"
            )
        if stat.S_ISLNK(metadata.st_mode):
            require_symlink_target(path)
        elif stat.S_ISDIR(metadata.st_mode):
            with os.scandir(path) as entries:
                for entry in entries:
                    inspected += 1
                    if inspected > 1_000_000:
                        raise FleetPlanInvalid(
                            "Standard sandbox bind exceeds its physical entry budget"
                        )
                    if hidden is not None:
                        relative = Path(entry.path).relative_to(root)
                        if (
                            (
                                agent_files is not None
                                and not entry.is_dir(follow_symlinks=False)
                                and relative.as_posix() not in agent_files
                            )
                            or is_transient_source_path(relative)
                            or is_live_dotenv_state(relative)
                            or is_grader_private_source_path(relative)
                        ):
                            if entry.is_symlink() or len(hidden) >= 1024:
                                raise FleetPlanInvalid(
                                    "Cannot isolate private native workspace paths"
                                )
                            hidden.append((relative, entry.is_dir(follow_symlinks=False)))
                            continue
                    # Directory hints only queue nodes for fresh lstat above.
                    # Every other entry uses fresh pathname metadata now;
                    # unknown-type predicates can populate a DirEntry cache
                    # that must never authorize the current pathname.
                    if not entry.is_dir(follow_symlinks=False):
                        entry_metadata = os.stat(entry.path, follow_symlinks=False)
                        kind = stat.S_IFMT(entry_metadata.st_mode)
                        if (
                            private_file_identities
                            and (entry_metadata.st_dev, entry_metadata.st_ino)
                            in private_file_identities
                        ):
                            raise FleetPlanInvalid(
                                "Native bind exposes a private application file alias"
                            )
                        if kind == stat.S_IFREG:
                            if writable and entry_metadata.st_nlink != 1:
                                raise FleetPlanInvalid(
                                    "Scoped native write roots cannot expose hardlinked files"
                                )
                            continue
                        if kind == stat.S_IFLNK:
                            # Check a link immediately from its fresh pathname
                            # metadata instead of queueing a duplicate lstat.
                            # Retain the same inspected-entry budget accounting.
                            inspected += 1
                            if inspected > 1_000_000:
                                raise FleetPlanInvalid(
                                    "Standard sandbox bind exceeds its physical entry budget"
                                )
                            if writable:
                                raise FleetPlanInvalid(
                                    "Scoped native write roots cannot expose symlinks or hardlinked files"
                                )
                            require_symlink_target(Path(entry.path))
                            continue
                        if kind != stat.S_IFDIR:
                            if writable and entry_metadata.st_nlink != 1:
                                raise FleetPlanInvalid(
                                    "Scoped native write roots cannot expose hardlinked files"
                                )
                            raise FleetPlanInvalid(
                                "Standard sandbox bind exposes a host IPC/special object"
                            )
                    if len(pending) >= 4096:
                        raise FleetPlanInvalid(
                            "Standard sandbox bind exceeds its pending-directory budget"
                        )
                    pending.append(Path(entry.path))
        elif not stat.S_ISREG(metadata.st_mode):
            raise FleetPlanInvalid("Standard sandbox bind exposes a host IPC/special object")
