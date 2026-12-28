"""Native Plan verification and native Git hooks share the selected boundary."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentProviderError,
    AgentProvidersConfig,
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.agent_repair import AgentRepairContext
from oh_goon.core.models.fleet_plan import ResolvedCommandStep, ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_evidence import CompletedPlanStepExecution
from oh_goon.core.models.fleet_plan_execution_policy import MaintenanceExecutionPolicy
from oh_goon.core.models.fleet_plan_isolation import CicdResourcePolicy
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.engine.command import CommandResult
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.git import GitService
from oh_goon.integrations import fleet_plan_process_isolation as process_isolation
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation
from oh_goon.integrations.fleet_plan_process_isolation import (
    StandardIsolatedProcessRequest,
    StandardReadOnlyMount,
    native_profile_command_runner,
    native_runtime_read_only_mounts,
)
from oh_goon.integrations.fleet_plan_run_execution import FleetPlanRunExecutor
from oh_goon.integrations.fleet_plan_step_execution import StepRuntime, execute_direct_step
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
from tests.factories.runtime_authority import native_invocation_executable


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux executable identity")
@pytest.mark.parametrize("profile", [False, True])
def test_ordinary_step_preserves_native_kernel_invocation_name(
    tmp_path: Path, profile: bool
) -> None:
    executable = native_invocation_executable(tmp_path)
    selection = (
        ResolvedNativeAgent(
            agent="pi",
            profile_name="local",
            definition=NativeAgentDefinition(executable=str(executable)),
            profile=NativeAgentProfile(backend="local"),
            executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
        )
        if profile
        else None
    )
    result = execute_direct_step(
        tmp_path,
        ResolvedCommandStep(step_id="native-utility", argv=(str(executable),)),
        StepRuntime(
            git=GitService(),
            extensions=None,
            tools=None,
            cancel_requested=None,
            native_profile=selection,
        ),
        step_order=1,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "native invocation retained"
    assert result.runtime_authority is not None
    assert result.runtime_authority.execution_materialization_identity is None
    assert result.supervisor is not None and result.supervisor.final_process_group_quiescent


def _selection(backend: BubblewrapProcessIsolation) -> ResolvedNativeAgent:
    return ResolvedNativeAgent(
        agent="pi",
        profile_name="sandbox",
        definition=NativeAgentDefinition(executable="/usr/bin/true"),
        profile=NativeAgentProfile(backend="bubblewrap"),
        executable_sha256="a" * 64,
        backend_configuration_id=backend.configuration_identity(),
    )


def _fake_backend(tmp_path: Path) -> BubblewrapProcessIsolation:
    executable = tmp_path / "bwrap"
    executable.write_bytes(b"selected backend")
    return BubblewrapProcessIsolation(str(executable))


@pytest.mark.parametrize("streaming_input", [False, True])
def test_profile_runner_transports_pinned_subject_resources_and_native_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, streaming_input: bool
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    backend = _fake_backend(tmp_path)
    resources = CicdResourcePolicy(cpu_millis=1000, memory_mib=256, max_processes=64)
    selection = replace(
        _selection(backend), profile=NativeAgentProfile(backend="bubblewrap", resources=resources)
    )
    calls: list[tuple[StandardIsolatedProcessRequest, dict[str, Any]]] = []
    events: list[str] = []

    @contextmanager
    def pin(path: Path) -> Iterator[Callable[[], None]]:
        assert path == repository
        events.append("pin")
        try:
            yield lambda: events.append("verify")
        finally:
            events.append("release")

    def execute(request: StandardIsolatedProcessRequest, **kwargs: Any) -> CommandResult:
        calls.append((request, kwargs))
        request.require_workspace_current()
        return CommandResult(0, "bounded", "")

    monkeypatch.setattr(backend, "execute", execute)
    runner = native_profile_command_runner(repository, selection, backend, pin)
    public = tmp_path / "public.json"
    public.write_text("{}")
    mount = StandardReadOnlyMount(public, PurePosixPath("/config/native/public.json"))

    def cancel() -> bool:
        return False

    class InputSource:
        def read_input(self, max_bytes: int) -> bytes | None:
            pytest.fail("input source was polled before the native command owner")

    source = InputSource() if streaming_input else None
    result = runner(
        "/usr/bin/true",
        cwd=repository,
        timeout=7,
        cancel_requested=cancel,
        env={"PATH": os.defpath},
        input_data=None if streaming_input else b"input",
        input_source=source,
        retain_output_tail=True,
        preserve_stdout_whitespace=True,
        read_only_mounts=(mount,),
        read_only_workspace=True,
    )
    assert result.stdout == "bounded"
    request, options = calls[0]
    assert request.workspace == repository and request.cwd == repository
    assert (
        request.resources == resources
        and request.backend_configuration_id == selection.backend_configuration_id
    )
    assert request.input_data == (None if streaming_input else b"input")
    assert request.input_source is source and request.read_only_workspace
    assert request.retain_output_tail
    assert request.preserve_stdout_whitespace
    assert mount in request.read_only_mounts
    assert options["timeout"] == 7 and options["cancel_requested"] is cancel
    assert events == ["pin", "verify", "verify", "release"]


def test_local_profile_preserves_the_input_source_for_the_native_command_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="local",
        definition=NativeAgentDefinition(executable="/usr/bin/true"),
        profile=NativeAgentProfile(backend="local"),
        executable_sha256="a" * 64,
    )

    class InputSource:
        def read_input(self, max_bytes: int) -> bytes | None:
            pytest.fail("input source was polled before the native command owner")

    source = InputSource()
    calls: list[dict[str, Any]] = []

    def execute(*argv: str, **kwargs: Any) -> CommandResult:
        calls.append(kwargs)
        return CommandResult(0, "native", "")

    monkeypatch.setattr(process_isolation, "run_command", execute)
    runner = native_profile_command_runner(tmp_path, selected, None, None)
    assert runner("/usr/bin/true", input_source=source).stdout == "native"
    assert len(calls) == 1
    assert calls[0]["input_source"] is source
    assert calls[0]["input_data"] is None and calls[0]["terminal"] is None


@pytest.mark.parametrize("missing", ["backend", "pin", "configuration"])
def test_profile_rejects_missing_or_changed_authority_before_launch(
    tmp_path: Path, missing: str
) -> None:
    backend = _fake_backend(tmp_path)
    selected = _selection(backend)
    if missing == "configuration":
        selected = replace(selected, backend_configuration_id="changed")
    with pytest.raises(FleetPlanInvalid, match="backend|workspace authority"):
        native_profile_command_runner(
            tmp_path,
            selected,
            None if missing == "backend" else backend,
            None if missing == "pin" else RepositoryWorkspaceAuthority.pin_repository_subject,
        )


@pytest.mark.parametrize("layout", ["gitfile", "symlink", "commondir"])
def test_external_git_metadata_is_refused_before_git_or_hook_invocation(
    tmp_path: Path, layout: str
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    external = tmp_path / "external.git"
    external.mkdir()
    if layout == "gitfile":
        (repository / ".git").write_text(f"gitdir: {external}\n")
    elif layout == "symlink":
        (repository / ".git").symlink_to(external, target_is_directory=True)
    else:
        (repository / ".git").mkdir()
        (repository / ".git" / "commondir").write_text(str(external))
    backend = _fake_backend(tmp_path)
    with pytest.raises(FleetPlanInvalid, match="repository-local Git metadata"):
        native_profile_command_runner(
            repository,
            _selection(backend),
            backend,
            RepositoryWorkspaceAuthority.pin_repository_subject,
        )


def _commit_all(repository: Path, message: str = "init") -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=m04@example.invalid",
            "-c",
            "user.name=M04",
            "commit",
            "-qm",
            message,
        ],
        cwd=repository,
        check=True,
        capture_output=True,
    )


def _init_main_repository(main: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main", str(main)], check=True, capture_output=True)
    (main / "tracked").write_text("source\n")
    subprocess.run(["git", "add", "tracked"], cwd=main, check=True, capture_output=True)
    _commit_all(main)


def test_real_linked_worktree_is_deferred_even_when_contained_and_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # M04 deferral: native Git discovery proves a genuine registered
    # linked worktree contained under the authorized root, but no
    # metadata-scoped mount can expose its gitdir without the shared
    # commondir, so admission still fails before any backend launch.
    main = tmp_path / "main"
    main.mkdir()
    _init_main_repository(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked), "HEAD"],
        cwd=main,
        check=True,
        capture_output=True,
    )
    discovery = process_isolation._discover_linked_worktree(linked)
    assert discovery is not None
    assert discovery.workspace == linked.resolve()
    assert discovery.common_dir == (main / ".git").resolve()
    assert discovery.git_dir.parent.parent == discovery.common_dir
    assert discovery.git_dir != discovery.common_dir

    backend = _fake_backend(tmp_path)
    selected = replace(
        _selection(backend),
        profile=NativeAgentProfile(backend="bubblewrap", workspace_roots=(str(tmp_path),)),
    )
    monkeypatch.setattr(
        backend, "execute", lambda *a, **kw: pytest.fail("deferred worktree reached backend")
    )
    with pytest.raises(FleetPlanInvalid, match="genuine registered linked worktree"):
        native_profile_command_runner(
            linked,
            selected,
            backend,
            RepositoryWorkspaceAuthority.pin_repository_subject,
        )


@pytest.mark.parametrize("forged", ["missing", "relative", "fabricated"])
def test_forged_or_unregistered_gitfile_metadata_is_rejected(tmp_path: Path, forged: str) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    if forged == "missing":
        (repository / ".git").write_text(f"gitdir: {tmp_path / 'absent.git'}\n")
    elif forged == "relative":
        (repository / ".git").write_text("gitdir: relative/worktrees/forged\n")
    else:
        main = tmp_path / "main"
        main.mkdir()
        _init_main_repository(main)
        fabricated = tmp_path / "fabricated"
        fabricated.mkdir()
        (fabricated / "commondir").write_text(str(main / ".git") + "\n")
        (fabricated / "gitdir").write_text(f"{repository / '.git'}\n")
        (fabricated / "HEAD").write_text("ref: refs/heads/main\n")
        (repository / ".git").write_text(f"gitdir: {fabricated}\n")
    assert process_isolation._discover_linked_worktree(repository) is None
    backend = _fake_backend(tmp_path)
    with pytest.raises(FleetPlanInvalid, match="forged or unregistered"):
        native_profile_command_runner(
            repository,
            _selection(backend),
            backend,
            RepositoryWorkspaceAuthority.pin_repository_subject,
        )


def test_standard_git_directory_layout_is_still_admitted(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(repository)], check=True, capture_output=True
    )
    backend = _fake_backend(tmp_path)
    runner = native_profile_command_runner(
        repository,
        _selection(backend),
        backend,
        RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    assert runner.repository == repository


@pytest.mark.process
def test_gitdir_only_mount_cannot_run_git_but_shared_commondir_mount_can(tmp_path: Path) -> None:
    # Deferral evidence for M04: a metadata-scoped mount of only the
    # per-worktree gitdir cannot run Git, because the commondir pointer
    # cannot be resolved; only mounting the shared commondir works.
    bwrap = shutil.which("bwrap")
    git_executable = shutil.which("git")
    if bwrap is None or git_executable is None:
        pytest.skip("native bwrap and git are required for the M04 deferral proof")
    main = tmp_path / "main"
    main.mkdir()
    _init_main_repository(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked), "HEAD"],
        cwd=main,
        check=True,
        capture_output=True,
    )
    git_dir = Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--absolute-git-dir"],
            cwd=linked,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    common_dir = main / ".git"

    def run_git(extra: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                bwrap,
                "--unshare-user",
                "--unshare-pid",
                "--unshare-net",
                "--die-with-parent",
                "--ro-bind",
                "/usr",
                "/usr",
                "--ro-bind",
                "/bin",
                "/bin",
                "--ro-bind",
                "/lib",
                "/lib",
                "--ro-bind",
                "/lib64",
                "/lib64",
                "--ro-bind",
                "/etc",
                "/etc",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--bind",
                str(linked),
                "/workspace",
                *extra,
                "--chdir",
                "/workspace",
                "--",
                git_executable,
                "status",
                "--porcelain=v2",
                "--branch",
            ],
            capture_output=True,
            text=True,
        )

    gitdir_only = run_git(["--ro-bind", str(git_dir), str(git_dir)])
    # Git's diagnostic varies by release and locale. A failed mount or
    # sandbox launcher must not be mistaken for Git's own fatal status.
    assert gitdir_only.returncode == 128 and not gitdir_only.stdout, gitdir_only.stderr
    with_common = run_git(
        [
            "--ro-bind",
            str(git_dir),
            str(git_dir),
            "--ro-bind",
            str(common_dir),
            str(common_dir),
        ]
    )
    assert with_common.returncode == 0, with_common.stderr
    expected = subprocess.check_output(
        [git_executable, "status", "--porcelain=v2", "--branch"], cwd=linked, text=True
    )
    assert with_common.stdout == expected and "# branch.oid " in expected


def test_cancelled_followup_does_not_enter_workspace_or_backend(tmp_path: Path) -> None:
    backend = _fake_backend(tmp_path)

    @contextmanager
    def no_pin(path: Path) -> Iterator[Callable[[], None]]:
        pytest.fail("cancelled launch entered workspace")
        yield lambda: None

    runner = native_profile_command_runner(tmp_path, _selection(backend), backend, no_pin)
    with pytest.raises(OperationCancelledError, match="before process launch"):
        runner("/usr/bin/true", cancel_requested=lambda: True)


def test_followup_cannot_reuse_profile_for_another_workspace(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    approved.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    backend = _fake_backend(tmp_path)
    selected = replace(
        _selection(backend),
        profile=NativeAgentProfile(backend="bubblewrap", workspace_roots=(str(approved),)),
    )
    with pytest.raises(FleetPlanInvalid, match="resolved agent/workspace policy"):
        native_profile_command_runner(
            foreign, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
        )


@pytest.mark.parametrize("placement", ["contains-runtime", "inside-runtime"])
def test_writable_native_target_cannot_change_loaded_host_runtime_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    runtime = tmp_path / "host-runtime"
    repository = runtime / "project" if placement == "inside-runtime" else tmp_path / "project"
    loaded_prefix = runtime if placement == "inside-runtime" else repository / "runtime"
    repository.mkdir(parents=True)
    loaded_prefix.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "prefix", str(loaded_prefix))
    backend = _fake_backend(tmp_path)

    @contextmanager
    def no_pin(path: Path) -> Iterator[Callable[[], None]]:
        pytest.fail("unapproved writable target entered workspace authority")
        yield lambda: None

    runner = native_profile_command_runner(repository, _selection(backend), backend, no_pin)
    with pytest.raises(FleetPlanInvalid, match="loaded host control-plane or Python runtime"):
        runner("/usr/bin/true")


@pytest.mark.parametrize("read_only_workspace", [False, True])
def test_native_target_supports_sibling_runtime_and_readonly_runtime_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_only_workspace: bool
) -> None:
    repository = tmp_path / "project"
    repository.mkdir()
    loaded_prefix = (
        repository / "runtime" if read_only_workspace else tmp_path / "installed-runtime"
    )
    loaded_prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(loaded_prefix))
    backend = _fake_backend(tmp_path)
    calls: list[StandardIsolatedProcessRequest] = []

    def execute(request: StandardIsolatedProcessRequest, **kwargs: Any) -> CommandResult:
        request.require_workspace_current()
        calls.append(request)
        return CommandResult(0, "inspected", "")

    monkeypatch.setattr(backend, "execute", execute)
    runner = native_profile_command_runner(
        repository,
        _selection(backend),
        backend,
        RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    assert runner("/usr/bin/true", read_only_workspace=read_only_workspace).returncode == 0
    assert len(calls) == 1 and calls[0].read_only_workspace is read_only_workspace


def _git(repository: Path, *argv: str) -> None:
    subprocess.run(["git", *argv], cwd=repository, check=True, capture_output=True)


@pytest.mark.process
def test_real_verification_and_before_after_final_git_hooks_share_native_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = shutil.which("bwrap")
    if executable is None:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail("required native bwrap is not installed")
        pytest.skip("native bwrap is not installed")
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "-q", "-b", "main")
    (repository / "tracked").write_text("source")
    _git(repository, "add", "tracked")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    secret = foreign / "credential"
    secret.write_text("host secret")
    host_marker = foreign / "escaped"
    backend = BubblewrapProcessIsolation(executable)
    selection = _selection(backend)
    runner = native_profile_command_runner(
        repository, selection, backend, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    try:
        runner("/usr/bin/true", timeout=10)
    except FleetPlanInvalid as exc:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail(str(exc))
        pytest.skip(f"native namespace unavailable: {exc}")

    with socket.socket() as host_service:
        host_service.bind(("127.0.0.1", 0))
        host_service.listen()
        port = host_service.getsockname()[1]
        payload = f"""import json, pathlib, socket
assert not pathlib.Path({str(secret)!r}).exists()
try:
    pathlib.Path({str(host_marker)!r}).write_text('escaped')
except OSError:
    pass
else:
    raise AssertionError('host path writable')
try:
    socket.create_connection(('127.0.0.1', {port}), timeout=0.2)
except OSError:
    pass
else:
    raise AssertionError('host service reachable')
"""
        hook = repository / ".git" / "hooks" / "fsmonitor-proof"
        hook.write_text(
            "#!/usr/bin/python3\n"
            + payload
            + "import sys\n"
            + "try:\n    pathlib.Path('observation-mutation').write_text('forbidden')\n"
            + "except OSError:\n    print('fsmonitor-inside-readonly', file=sys.stderr)\n"
            + "else:\n    raise AssertionError('observation workspace writable')\n"
            + "print('token\\0', end='')\n"
        )
        hook.chmod(0o700)
        _git(repository, "config", "core.fsmonitor", str(hook))
        step = ResolvedCommandStep(
            step_id="verify",
            timeout_seconds=10,
            argv=(
                "/usr/bin/python3",
                "-c",
                payload
                + "pathlib.Path('verification-write').write_text('approved')\nprint('verification-inside')",
            ),
        )
        # Verification-only phase Plans preserve the native profile even though
        # their Step list contains no Agent invocation.
        plan = ResolvedFleetPlan.create(
            name="native-verification",
            description="",
            steps=(step,),
            execution=MaintenanceExecutionPolicy(),
            native_agent=selection,
        )
        observed_stderr: list[str] = []
        original_run = GitService.run

        def recorded_run(self: GitService, *argv: str, **kwargs: Any) -> CommandResult:
            command = original_run(self, *argv, **kwargs)
            observed_stderr.append(command.stderr)
            return command

        monkeypatch.setattr(GitService, "run", recorded_run)
        executor = FleetPlanRunExecutor(
            GitService(),
            process_isolation_backends=(),
            standard_process_isolation=backend,
            workspace_pin=RepositoryWorkspaceAuthority.pin_repository_subject,
        )
        executor.prepare_direct_run(
            RepositoryIdentity.model_validate({"path": repository}), plan, cancel_requested=None
        )
        result = executor.execute_direct_run(repository, plan, cancel_requested=None)
        final = executor.observe_repository(repository, plan, None)

    assert "verification-inside" in result.stdout
    assert len(result.steps) == 1 and isinstance(result.steps[0], CompletedPlanStepExecution)
    assert result.steps[0].returncode == 0
    attempt = result.steps[0].attempts[0]
    assert attempt.standard_isolation is not None
    assert attempt.standard_isolation.backend.configuration_id == selection.backend_configuration_id
    assert attempt.egress.mode == "none"
    assert attempt.standard_isolation.resources is None
    assert not attempt.standard_isolation.workspace_read_only
    assert final.is_repository
    assert sum(stderr.count("fsmonitor-inside-readonly") for stderr in observed_stderr) == 3
    assert not (repository / "observation-mutation").exists()
    assert (repository / "verification-write").read_text() == "approved"
    assert not host_marker.exists()


@pytest.mark.process
def test_loaded_python_runtime_preserves_native_venv_interpreter_alias(tmp_path: Path) -> None:
    executable = shutil.which("bwrap")
    if executable is None:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail("required native bwrap is not installed")
        pytest.skip("native bwrap is not installed")
    backend = BubblewrapProcessIsolation(executable)
    repository = tmp_path / "repo"
    repository.mkdir()
    runner = native_profile_command_runner(
        repository,
        _selection(backend),
        backend,
        RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    try:
        result = runner(
            sys.executable,
            "-c",
            "import encodings,oh_goon,hashmarks,sys; print(sys.prefix)",
            timeout=15,
        )
    except FleetPlanInvalid as exc:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail(str(exc))
        pytest.skip(f"native namespace unavailable: {exc}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == sys.prefix
    assert result.standard_isolation is not None


@pytest.mark.process
def test_public_python_runtime_keeps_distinct_native_prefix_aliases_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = shutil.which("bwrap")
    public_python = Path("/usr/bin/python3")
    if executable is None or not public_python.is_file():
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail("required native bwrap and public Python are not installed")
        pytest.skip("native bwrap or public Python is not installed")
    observed = subprocess.run(
        (
            str(public_python),
            "-I",
            "-c",
            "import json,sys; print(json.dumps([sys.base_prefix,sys._base_executable]))",
        ),
        check=True,
        capture_output=True,
        text=True,
    )
    base_prefix, base_executable = map(Path, json.loads(observed.stdout))
    canonical_base = base_prefix.resolve(strict=True)
    interpreter_suffix = base_executable.resolve(strict=True).relative_to(canonical_base)
    repository = tmp_path / "repo"
    repository.mkdir()
    backend = BubblewrapProcessIsolation(executable)
    selected = _selection(backend)
    runner = native_profile_command_runner(
        repository, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    try:
        runner("/usr/bin/true", timeout=15)
    except FleetPlanInvalid as exc:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail(str(exc))
        pytest.skip(f"native namespace unavailable: {exc}")

    prefix_alias = tmp_path / "python-prefix-alias"
    interpreter_alias = tmp_path / "python-interpreter-alias"
    for alias in (prefix_alias, interpreter_alias):
        alias.symlink_to(canonical_base, target_is_directory=True)
    native_interpreter = interpreter_alias / interpreter_suffix
    monkeypatch.setattr(sys, "base_prefix", str(prefix_alias))
    monkeypatch.setattr(sys, "_base_executable", str(native_interpreter))
    mounts = native_runtime_read_only_mounts(repository, selected)
    for alias in (prefix_alias, interpreter_alias):
        assert StandardReadOnlyMount(canonical_base, PurePosixPath(alias)) in mounts
    runner = native_profile_command_runner(
        repository, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    result = runner(
        str(native_interpreter),
        "-I",
        "-c",
        "import encodings,os,sys; "
        f"assert all(os.statvfs(root).f_flag & os.ST_RDONLY for root in {(str(prefix_alias), str(interpreter_alias))!r}); "
        "print(sys.executable)",
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(native_interpreter)
    assert result.standard_isolation is not None
    canonical_interpreter = base_executable.resolve(strict=True)
    canonical_result = runner(
        str(canonical_interpreter), "-I", "-c", "import sys; print(sys.executable)", timeout=15
    )
    assert canonical_result.returncode == 0, canonical_result.stderr
    assert canonical_result.stdout.strip() == str(canonical_interpreter)


@pytest.mark.process
def test_timed_out_verification_keeps_partial_output_elapsed_and_physical_cleanup(
    tmp_path: Path,
) -> None:
    executable = shutil.which("bwrap")
    if executable is None:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail("required native bwrap is not installed")
        pytest.skip("native bwrap is not installed")
    backend = BubblewrapProcessIsolation(executable)
    repository = tmp_path / "repo"
    repository.mkdir()
    runtime = StepRuntime(
        git=GitService(),
        extensions=None,
        tools=None,
        cancel_requested=None,
        native_profile=_selection(backend),
        standard_process_isolation=backend,
        workspace_pin=RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    step = ResolvedCommandStep(
        step_id="timed-verification",
        timeout_seconds=0.3,
        argv=(
            "/usr/bin/python3",
            "-c",
            "import sys,time; print('partial verification',flush=True); print('native stderr',file=sys.stderr,flush=True); time.sleep(30)",
        ),
    )
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == 124
    assert outcome.stdout == "partial verification\n"
    assert "native stderr" in outcome.stderr and "timed out" in outcome.stderr
    assert outcome.duration_ms >= 300 and outcome.physical_execution_id is not None
    assert outcome.supervisor is not None and outcome.supervisor.final_process_group_quiescent
    assert outcome.standard_isolation is None


@pytest.mark.process
def test_real_scoped_git_fingerprints_do_not_read_outside_workspace_links(tmp_path: Path) -> None:
    executable = shutil.which("bwrap")
    if executable is None:
        if os.environ.get("OH_GOON_REQUIRE_NATIVE_ISOLATION") == "1":
            pytest.fail("required native bwrap is not installed")
        pytest.skip("native bwrap is not installed")
    repository = tmp_path / "repo"
    repository.mkdir()
    _git(repository, "init", "-q", "-b", "main")
    canary = tmp_path / "host-canary"
    canary.write_bytes(b"outside approved workspace")
    pyproject = repository / "pyproject.toml"
    pyproject.symlink_to(canary)
    (repository / "uv.lock").write_bytes(b"version = 1\n")
    backend = BubblewrapProcessIsolation(executable)
    runner = native_profile_command_runner(
        repository,
        _selection(backend),
        backend,
        RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    git = GitService(
        command_runner=runner, observation_runner=partial(runner, read_only_workspace=True)
    )
    observed = git.observe(repository)
    assert observed.is_repository
    assert observed.fingerprint.pyproject_sha256 is None
    assert observed.fingerprint.uv_lock_sha256 == hashlib.sha256(b"version = 1\n").hexdigest()
    pyproject.unlink()
    pyproject.write_bytes(b"[project]\nname='approved'\n")
    regular = git.observe(repository).fingerprint
    assert regular.pyproject_sha256 == hashlib.sha256(b"[project]\nname='approved'\n").hexdigest()


def _phase_context(
    phase: Literal["implementation", "review", "repair", "regression", "verification"],
    *,
    write_roots: tuple[str, ...] = ("allowed",),
) -> AgentRepairContext:
    from datetime import UTC, datetime, timedelta

    from oh_goon.core.models.fleet_plan_execution_policy import FleetPlanRunLimits

    return AgentRepairContext(
        repair_id="protected-campaign",
        attempt=2,
        max_attempts=10,
        limits=FleetPlanRunLimits(
            deadline_at=datetime.now(UTC) + timedelta(minutes=2), step_timeout_seconds=30.0
        ),
        previous_run_id="review-run",
        phase=phase,
        review_pass=1,
        original_execution_digest="original-execution",
        candidate_identity="captured-candidate",
        scope_identity="captured-scope",
        write_roots=write_roots,
    )


@pytest.mark.parametrize("owner", ["execution_backend", "harness"])
def test_protected_runner_rechecks_exact_phase_roots_and_readonly_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: Literal["execution_backend", "harness"]
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    allowed = repository / "allowed"
    allowed.mkdir()
    backend = _fake_backend(tmp_path)
    selected = replace(
        _selection(backend),
        profile=NativeAgentProfile(backend="bubblewrap", sandbox_owner=owner),
    )
    calls: list[StandardIsolatedProcessRequest] = []

    def execute(request: StandardIsolatedProcessRequest, **kwargs: Any) -> CommandResult:
        calls.append(request)
        return CommandResult(0, "", "")

    monkeypatch.setattr(backend, "execute", execute)
    runner = native_profile_command_runner(
        repository,
        selected,
        backend,
        RepositoryWorkspaceAuthority.pin_repository_subject,
        repair_context=_phase_context("repair"),
    )
    runner("/usr/bin/true")
    runner("/usr/bin/true", read_only_workspace=True)
    with pytest.raises(FleetPlanInvalid, match="original phase admission"):
        runner("/usr/bin/true", allowed_write_roots=(repository / "outside",))
    assert len(calls) == 2
    assert calls[0].allowed_write_roots == (allowed,)
    assert calls[1].allowed_write_roots == ()
    assert all(request.read_only_workspace and request.protected_execution for request in calls)
    assert all(not request.host_network for request in calls)
    if owner == "harness":
        ordinary = native_profile_command_runner(
            repository, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
        )
        ordinary("/usr/bin/true")
        ordinary("/usr/bin/true", read_only_workspace=True)
        assert [request.read_only_workspace for request in calls[2:]] == [False, True]
        assert not any(
            request.protected_execution or request.allowed_write_roots for request in calls[2:]
        )


@pytest.mark.process
@pytest.mark.parametrize(
    ("owner", "phase"),
    [
        ("execution_backend", "review"),
        ("execution_backend", "repair"),
        ("execution_backend", "verification"),
        ("harness", "regression"),
        ("harness", "repair"),
        ("harness", "verification"),
    ],
)
def test_original_executor_transports_phase_scope_without_leaking_repair_authority(
    tmp_path: Path,
    owner: Literal["execution_backend", "harness"],
    phase: Literal["review", "repair", "regression", "verification"],
) -> None:
    executable = shutil.which("bwrap")
    if executable is None:
        pytest.skip("native Bubblewrap not installed")
    backend = BubblewrapProcessIsolation(executable)
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / "allowed").mkdir()
    (repository / "outside").write_text("protected source")
    _git(repository, "init", "-q")
    selected = replace(
        _selection(backend),
        profile=NativeAgentProfile(backend="bubblewrap", sandbox_owner=owner),
    )
    script = f"""
import json,pathlib
root=pathlib.Path('/workspace');facts=[]
for relative in ('outside','.git/config'):
    try: (root/relative).write_text('bad')
    except OSError: facts.append(True)
    else: facts.append(False)
try: (root/'allowed/phase-result').write_text('approved repair')
except OSError: writable=False
else: writable=True
facts.append(writable is {phase == "repair"})
print(json.dumps(facts))
"""
    step = ResolvedCommandStep(step_id="phase-effect", argv=("/usr/bin/python3", "-c", script))
    plan = ResolvedFleetPlan.create(
        name="protected-phase",
        description="",
        steps=(step,),
        execution=MaintenanceExecutionPolicy(),
        native_agent=selected,
    )
    executor = FleetPlanRunExecutor(
        GitService(),
        process_isolation_backends=(),
        standard_process_isolation=backend,
        workspace_pin=RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    result = executor.execute_direct_run(
        repository, plan, cancel_requested=None, repair_context=_phase_context(phase)
    )
    assert len(result.steps) == 1
    recorded = result.steps[0]
    assert isinstance(recorded, CompletedPlanStepExecution)
    assert recorded.returncode == 0
    assert all(json.loads(result.stdout.strip()))
    isolation = recorded.attempts[0].standard_isolation
    assert isolation is not None and isolation.workspace_read_only
    assert isolation.scoped_write_roots == (("allowed",) if phase == "repair" else ())
    assert isolation.credential_visibility == "none"
    assert isolation.host_and_external_ip_networking == "denied"
    assert (repository / "outside").read_text() == "protected source"


@pytest.mark.parametrize("agent", ["codex", "opencode"])
def test_forged_native_user_configuration_is_refused_before_mount_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: Literal["codex", "opencode"]
) -> None:
    selected = replace(
        _selection(_fake_backend(tmp_path)),
        agent=agent,
        definition=NativeAgentDefinition(
            executable="/usr/bin/true", configuration_directory="/synthetic/do-not-inspect"
        ),
    )
    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_process_isolation._loaded_native_host_runtime_roots",
        lambda: pytest.fail("forged native configuration reached path discovery"),
    )
    with pytest.raises(FleetPlanInvalid, match="outside agent execution"):
        native_runtime_read_only_mounts(tmp_path, selected)


def test_read_only_native_runtime_root_cannot_mount_provider_credential(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    public_runtime = tmp_path / "runtime"
    public_runtime.mkdir()
    key = public_runtime / "synthetic-key"
    key.write_text("synthetic-only-key")
    connection = AgentConnection.select(
        AgentProvidersConfig.model_validate(
            {
                "providers": {
                    "provider": {
                        "api": "openai-responses",
                        "base_url": "https://models.example",
                        "api_key_file": str(key),
                    }
                },
                "models": {"model": {"provider": "provider", "model": "synthetic-model"}},
            }
        ),
        "model",
    )
    selected = replace(
        _selection(_fake_backend(tmp_path)),
        definition=NativeAgentDefinition(
            executable="/usr/bin/true", runtime_roots=(str(public_runtime),)
        ),
        connection=connection,
    )
    with pytest.raises(AgentProviderError, match="Provider API key file overlaps"):
        native_runtime_read_only_mounts(repository, selected)


@pytest.mark.parametrize("attempt", ["removed_credential", "host_network"])
def test_native_runner_cannot_receive_file_credentials_or_host_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attempt: str
) -> None:
    backend = _fake_backend(tmp_path)
    selected = replace(
        _selection(backend),
        profile=NativeAgentProfile(backend="bubblewrap", sandbox_owner="execution_backend"),
    )
    monkeypatch.setattr(
        backend, "execute", lambda *a, **kw: pytest.fail("unsupported native authority launched")
    )
    runner = native_profile_command_runner(
        tmp_path, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    if attempt == "removed_credential":
        with pytest.raises(TypeError, match="credential_file"):
            cast(Callable[..., CommandResult], runner)(
                "/usr/bin/true", credential_file=tmp_path / "synthetic-auth.json"
            )
    else:
        with pytest.raises(FleetPlanInvalid, match="supported admitted service transport"):
            runner("/usr/bin/true", host_network=True)


@pytest.mark.parametrize("harness", ("opencode", "pi"))
def test_native_catalog_egress_requires_the_exact_isolated_submission(
    tmp_path: Path,
    harness: Literal["opencode", "pi"],
) -> None:
    from oh_goon.integrations.agent_native_execution import native_catalog_command
    from oh_goon.integrations.fleet_plan_process_isolation import native_catalog_mounts

    repo = tmp_path / "repo"
    repo.mkdir()
    executable = tmp_path / harness
    executable.touch()
    selected = ResolvedNativeAgent(
        agent=harness,
        profile_name="native",
        profile=NativeAgentProfile(
            backend="bubblewrap", allowed_agents=(harness,), native_model="opencode/fixture-free"
        ),
        definition=NativeAgentDefinition(executable=str(executable)),
        executable_sha256="a" * 64,
        backend_configuration_id="frozen",
    )
    command = native_catalog_command(selected)
    request = StandardIsolatedProcessRequest(
        workspace=repo,
        cwd=repo,
        argv=command.argv,
        env=dict(command.environment),
        require_workspace_current=lambda: None,
        read_only_workspace=True,
        protected_execution=True,
        backend_configuration_id="frozen",
        input_data=b"captured public input",
        host_network=True,
        catalog_agent=selected,
        read_only_mounts=native_catalog_mounts(selected),
    )
    assert request.argv[request.argv.index("--model") + 1] == "opencode/fixture-free"
    if harness == "opencode":
        assert "--standalone" in request.argv
        config = json.loads(request.env["OPENCODE_CONFIG_CONTENT"])
        assert "providers" not in config
        assert config["agents"]["reviewer"]["permissions"] == [
            {"action": "*", "resource": "*", "effect": "deny"}
        ]
    else:
        assert {"--no-tools", "--no-extensions", "--no-session", "--offline"} <= set(request.argv)
    for attack in (
        {"catalog_agent": None},
        {"host_network": False},
        {"protected_execution": False},
        {"read_only_workspace": False},
        {"argv": command.argv + ("--auto",)},
        {"env": {**request.env, "SECRET": "must stay out"}},
        {
            "read_only_mounts": request.read_only_mounts
            + (StandardReadOnlyMount(repo, PurePosixPath("/other")),)
        },
        {"allowed_write_roots": (repo / "src",)},
        {"broker_directory": tmp_path},
        {"private_configuration_directory": tmp_path},
    ):
        with pytest.raises(FleetPlanInvalid):
            replace(request, **attack)
    writer = native_catalog_command(selected, write=True)
    # A write command submitted as a read-only probe (no write authority)
    # must be rejected: warmups carry no write authority and the boundary
    # recomputes the read-only command for read-only submissions.
    with pytest.raises(FleetPlanInvalid, match="differs from its admitted selection"):
        replace(request, argv=writer.argv, env=dict(writer.environment))
    if harness == "pi":
        assert writer.argv[writer.argv.index("--tools") + 1] == "write"
        assert "--no-mcp" in writer.argv
    else:
        permissions = json.loads(dict(writer.environment)["OPENCODE_CONFIG_CONTENT"])["agents"][
            "implementer"
        ]["permissions"]
        assert {rule["action"] for rule in permissions if rule["effect"] == "allow"} == {
            "edit",
            "read",
        }
        assert any(
            rule["action"] == "external_directory" and rule["effect"] == "deny"
            for rule in permissions
        )
    with pytest.raises(FleetPlanInvalid):
        replace(
            request,
            argv=writer.argv,
            env=dict(writer.environment),
            allowed_write_roots=(repo / "src",),
        )
    roots = (repo / "src",)
    authorized = replace(
        request,
        argv=writer.argv,
        env=dict(writer.environment),
        allowed_write_roots=roots,
        catalog_write=_phase_context("implementation", write_roots=("src",)),
    )
    for change in (
        {"catalog_write": _phase_context("review", write_roots=("src",))},
        {"catalog_write": _phase_context("repair", write_roots=("src",))},
        {"allowed_write_roots": (repo / "other",)},
        {"allowed_write_roots": ()},
    ):
        with pytest.raises(FleetPlanInvalid):
            replace(authorized, **change)
    for invalid in (
        "default",
        "model-without-provider",
        "provider/*",
        "provider/--flag value",
        "https://other.invalid",
    ):
        bad = replace(
            selected, profile=selected.profile.model_copy(update={"native_model": invalid})
        )
        with pytest.raises(AgentProviderError):
            native_catalog_command(bad)


def test_native_pi_mount_rejects_an_ancestor_of_its_public_release(tmp_path: Path) -> None:
    from oh_goon.integrations.agent_native_execution import native_catalog_command

    release = tmp_path / "public"
    executable = release / "dist/bundle/cli.js"
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="native",
        profile=NativeAgentProfile(
            backend="bubblewrap", allowed_agents=("pi",), native_model="opencode/fixture-free"
        ),
        definition=NativeAgentDefinition(executable=str(executable), runtime_roots=(str(release),)),
        executable_sha256="a" * 64,
    )
    assert native_catalog_command(selected).argv[0] == str(executable)
    for root in (tmp_path, release / "dist"):
        unsafe = selected.definition.model_copy(update={"runtime_roots": (str(root),)})
        with pytest.raises(AgentProviderError):
            native_catalog_command(replace(selected, definition=unsafe))


@pytest.mark.parametrize("agent", ["opencode", "pi"])
def test_account_isolation_rejects_workspace_overlap_and_changed_configuration_before_launch(
    tmp_path: Path,
    agent: Literal["opencode", "pi"],
) -> None:
    from oh_goon.integrations.agent_native_execution import native_catalog_command
    from oh_goon.integrations.fleet_plan_process_isolation import native_catalog_mounts
    from oh_goon.runtime.agent_providers import resolve_native_agent

    home = tmp_path / "home"
    folder = home / (".pi/agent" if agent == "pi" else ".config/opencode")
    folder.mkdir(parents=True)
    file = folder / ("settings.json" if agent == "pi" else "opencode.json")
    file.write_text(
        json.dumps(
            {"defaultProvider": "custom", "defaultModel": "model"}
            if agent == "pi"
            else {"model": "custom/model"}
        )
    )
    if agent == "pi":
        (folder / "auth.json").write_text("private-opaque-login")
    else:
        account = home / ".local/share/opencode"
        account.mkdir(parents=True)
        (account / "opencode.db").write_text("private-opaque-login")
    executable = tmp_path / "fixture"
    executable.write_text("#!/bin/sh\nexit 1\n")
    executable.chmod(0o755)
    catalog = AgentProvidersConfig(
        native_agents={agent: NativeAgentDefinition(executable=str(executable))},
        native_profiles={
            "selected": NativeAgentProfile(
                backend="bubblewrap", allowed_agents=(agent,), native_model="default"
            )
        },
    )

    def resolve(root: Path) -> ResolvedNativeAgent:
        return resolve_native_agent(
            catalog, agent, "selected", workspace=root, environment={"HOME": str(home)}
        )

    with pytest.raises(AgentProviderError, match="outside"):
        resolve(home)
    repo = tmp_path / "repo"
    repo.mkdir()
    backend = _fake_backend(tmp_path)
    selected = replace(resolve(repo), backend_configuration_id=backend.configuration_identity())
    assert selected.cli_state is not None
    assert "private-opaque-login" not in selected.cli_state.model_dump_json()
    assert selected.profile.native_model == "custom/model"
    command = native_catalog_command(selected)
    request = StandardIsolatedProcessRequest(
        workspace=repo,
        cwd=repo,
        argv=command.argv,
        env=dict(command.environment),
        require_workspace_current=lambda: None,
        read_only_workspace=True,
        protected_execution=True,
        backend_configuration_id=backend.configuration_identity(),
        host_network=True,
        catalog_agent=selected,
        read_only_mounts=native_catalog_mounts(selected),
    )
    file.write_text('{"model":"other/replacement"}')
    with pytest.raises(FleetPlanInvalid, match="configuration changed"):
        backend.require_standard_available(request)
