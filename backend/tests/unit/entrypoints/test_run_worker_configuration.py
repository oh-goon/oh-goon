from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

import pytest

from oh_goon import _application_worker_runtime as worker
from oh_goon._application_foundation import RuntimeFoundation, build_runtime_foundation
from oh_goon.core.errors import FleetPlanInvalid, OwnershipLost, StateConflict
from oh_goon.core.models.agent_providers import (
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.agent_repair import AgentRepairContext
from oh_goon.core.models.fleet_plan_execution_policy import FleetPlanRunLimits
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.vocabulary import OperationAction
from oh_goon.engine.command import CommandOutputLimitExceeded, CommandResult
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.git import GitService
from oh_goon.integrations.agent_native_execution import native_executable_sha256
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation
from oh_goon.integrations.fleet_plan_process_isolation import (
    MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM,
    NativeProfileCommandRunner,
    StandardIsolatedProcessRequest,
    native_profile_command_runner,
)
from oh_goon.integrations.hashmarks import require_loaded_hashmarks_runtime
from oh_goon.runtime._executor_configuration import restore_worker_isolation_configuration
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
from oh_goon.services.fleet_plan_candidate import (
    capture_workspace_control_git_environment,
    workspace_control_git,
)
from tests.factories.capabilities import capability_snapshot


@pytest.fixture
def foundation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeFoundation]:
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state" / "app.sqlite"))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(tmp_path / "league.yml"))
    monkeypatch.delenv("OH_GOON_EXECUTORS_FILE", raising=False)
    for name, directory in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
    ):
        monkeypatch.setenv(name, str(tmp_path / directory))
    value = build_runtime_foundation(
        standard_local=True,
        startup_purpose="workflow",
        git_service=GitService(default_timeout_seconds=13),
    )
    try:
        yield value
    finally:
        value.supervisor.shutdown(wait=True)
        value.lifecycle.close()


@pytest.mark.parametrize("layout", ["exact", "scratch-alias", "store-alias"])
def test_runtime_rejects_scratch_below_retained_pi_storage_before_preparation(
    foundation: RuntimeFoundation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    from oh_goon import _application_foundation as startup

    configured_root = foundation.database.path.parent / "pi-sessions"
    physical_root = tmp_path / "substituted" if layout == "store-alias" else configured_root
    retained = physical_root / "original-session"
    retained.mkdir(parents=True)
    if layout == "store-alias":
        configured_root.symlink_to(physical_root, target_is_directory=True)
    transcript = retained / "session.jsonl"
    transcript.write_text("synthetic retained Pi bytes")
    temporary_base = retained
    if layout == "scratch-alias":
        temporary_base = tmp_path / "scratch-alias"
        temporary_base.symlink_to(retained, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(temporary_base))

    def unexpected() -> NoReturn:
        pytest.fail("runtime prepared work with scratch inside retained Pi storage")

    monkeypatch.setattr(startup, "LeagueFolderStore", unexpected)
    revision = foundation.database.durable_revision()
    with pytest.raises(FleetPlanInvalid, match="scratch.*Pi session storage"):
        build_runtime_foundation(standard_local=True, startup_purpose="workflow")
    assert foundation.database.durable_revision() == revision
    assert tuple(retained.iterdir()) == (transcript,)
    assert transcript.read_text() == "synthetic retained Pi bytes"


def test_startup_recovery_uses_host_git_not_selection_bound_git(
    foundation: RuntimeFoundation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery settles attempts from any workspace, not only the new selection.

    A selection-bound Git runner (e.g. the native profile's workspace-pinned
    runner) must never see recovery work for a different repository: the
    sandbox cwd fence would refuse it before admission. Startup recovery
    uses the metadata-only host Git owner; the selection-bound Git remains
    the execution owner.
    """
    import subprocess

    from oh_goon.core.models.effect_attempt import IndeterminateRepositoryEffectAttempt
    from oh_goon.core.vocabulary import EffectBoundaryKind
    from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
    from tests.factories.repository_state import baseline_for

    repository_a = tmp_path / "repo-a"
    repository_a.mkdir()
    subprocess.run(("git", "init", "-q", str(repository_a)), check=True, timeout=10)
    (repository_a / "file.txt").write_text("attempt\n", encoding="utf-8")
    attempts = RepositoryEffectAttemptStore(foundation.database)
    with foundation.database.transaction(write=True) as connection:
        claimed = attempts.begin_direct_in(
            connection,
            repository_a,
            capability_snapshot(OperationAction.UPDATE),
            target=None,
            baseline=baseline_for(repository_a),
            effect_boundary=EffectBoundaryKind.EXTERNAL,
        )
        attempts.start_effect_in(connection, claimed.operation_id)
        attempts.mark_unknown_in(connection, claimed.operation_id, note="effect interrupted")
    # Drift after claim so recovery reaches reconciliation (Git fingerprint),
    # not just the interruption settlement.
    (repository_a / "file.txt").write_text("changed after claim\n", encoding="utf-8")

    def exploding(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("selection-bound Git runner used during startup recovery")

    selection_git = GitService(command_runner=exploding, observation_runner=exploding)
    recovered = build_runtime_foundation(
        standard_local=True,
        startup_purpose="application",
        git_service=selection_git,
    )
    try:
        # Recovery reconciled the attempt through host Git (unknown effect
        # with a drifted baseline becomes Indeterminate/quarantined), and
        # the selection-bound Git is still the execution owner.
        assert recovered.git_service is selection_git
        remaining = RepositoryEffectAttemptStore(recovered.database).all()
        assert len(remaining) == 1
        assert isinstance(remaining[0], IndeterminateRepositoryEffectAttempt)
        assert remaining[0].reconciliation is not None
    finally:
        recovered.supervisor.shutdown(wait=True)
        recovered.lifecycle.close()


def test_worker_configuration_keeps_resolved_roots_and_git_authority(
    foundation: RuntimeFoundation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured = worker.capture_runtime_worker_configuration(foundation, "selected-run")
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "another" / "db.sqlite"))
    monkeypatch.setenv("OH_GOON_EXECUTORS_FILE", str(tmp_path / "missing.toml"))
    restored = worker.RunWorkerConfiguration.model_validate_json(captured.model_dump_json())
    assert restored == captured
    assert restored.fleet_run_id == "selected-run"
    assert restored.hashmarks_implementation_identity == require_loaded_hashmarks_runtime()
    assert restored.extension_root == foundation.extension_store.root
    assert restored.tool_root == foundation.tool_store.root
    assert restored.content_store_root == foundation.content_store.root
    assert restored.git.restore() == foundation.git_service
    assert restored.standard_local_fleet is True
    assert restored.require_authenticated_fleet is False
    assert restored.fleet_authority is None and restored.executor_configuration is None


def test_injected_git_callbacks_are_refused_before_admission(
    foundation: RuntimeFoundation,
) -> None:
    def callback(*_args: object, **_kwargs: object) -> CommandResult:
        pytest.fail("worker capture must not call or substitute an injected native owner")

    source = replace(foundation, git_service=GitService(command_runner=callback))
    before = source.database.durable_revision()
    with pytest.raises(FleetPlanInvalid, match="without injected callbacks"):
        worker.capture_runtime_worker_configuration(source, "selected-run")
    assert source.database.durable_revision() == before
    assert source.execution.active_lease() is None


def _native_git(
    tmp_path: Path, *, sandboxed: bool
) -> tuple[Path, ResolvedNativeAgent, BubblewrapProcessIsolation | None, GitService]:
    repository = tmp_path / "repository"
    repository.mkdir()
    assert GitService().run("init", "-q", str(repository)).returncode == 0
    program = tmp_path / "native"
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o700)
    isolation = (
        BubblewrapProcessIsolation(str(program), control_state_root=tmp_path / "control")
        if sandboxed
        else None
    )
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="captured-native",
        definition=NativeAgentDefinition(executable=str(program)),
        profile=NativeAgentProfile(backend="bubblewrap" if sandboxed else "local"),
        executable_sha256=native_executable_sha256(program),
        backend_configuration_id=isolation.configuration_identity() if isolation else None,
    )
    runner = native_profile_command_runner(
        repository, selected, isolation, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    return (
        repository,
        selected,
        isolation,
        GitService(
            default_timeout_seconds=13,
            command_runner=runner,
            observation_runner=partial(runner, read_only_workspace=True) if sandboxed else None,
        ),
    )


@pytest.mark.parametrize("native", (False, True))
def test_worker_git_preserves_metadata_filter_guard_after_real_roundtrip(
    tmp_path: Path, native: bool
) -> None:
    repository, _selected, isolation, configured = _native_git(tmp_path, sandboxed=False)
    plain = GitService()
    (repository / "data.txt").write_text("initial\n")
    (repository / ".gitattributes").write_text("*.txt filter=host-code\n")
    assert plain.run("add", "data.txt", ".gitattributes", cwd=repository).returncode == 0
    effect = tmp_path / "filter-started"
    program = tmp_path / "clean-filter"
    program.write_text(f"#!/bin/sh\nprintf started > '{effect}'\ncat\n")
    program.chmod(0o700)
    assert (
        plain.run("config", "filter.host-code.clean", str(program), cwd=repository).returncode == 0
    )
    (repository / "data.txt").write_text("changed\n")
    git = replace(configured if native else plain, metadata_only=True)
    captured = worker.WorkerGitConfiguration.capture(git, isolation=isolation)
    restored = worker.WorkerGitConfiguration.model_validate_json(
        captured.model_dump_json()
    ).restore(isolation=isolation)
    assert restored.metadata_only is True
    with pytest.raises(StateConflict, match="clean/process filters"):
        restored.observe(repository)
    assert not effect.exists()
    # Establish that the same native repository would execute the helper if
    # transport silently lost the caller's metadata-only restriction.
    assert plain.run("status", "--porcelain", cwd=repository).returncode == 0
    assert effect.read_text() == "started"


@pytest.mark.parametrize("sandboxed", (False, True))
def test_worker_git_roundtrip_preserves_metadata_flag_on_scoped_profiles(tmp_path, sandboxed):
    _repository, _selected, isolation, git = _native_git(tmp_path, sandboxed=sandboxed)
    git = replace(git, metadata_only=True)
    captured = worker.WorkerGitConfiguration.capture(git, isolation=isolation)
    restored = worker.WorkerGitConfiguration.model_validate_json(
        captured.model_dump_json()
    ).restore(isolation=isolation)
    assert restored.metadata_only is True
    assert restored.executable == git.executable
    assert restored.default_timeout_seconds == git.default_timeout_seconds


def test_worker_git_metadata_flag_rejects_coerced_payload():
    with pytest.raises(ValueError):
        worker.WorkerGitConfiguration.model_validate(
            {"executable": "git", "default_timeout_seconds": 13, "metadata_only": "true"}
        )


@pytest.mark.parametrize("sandboxed", (False, True))
def test_worker_preserves_original_native_git_scope_and_observation(
    foundation: RuntimeFoundation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sandboxed: bool,
) -> None:
    repository, selected, isolation, git = _native_git(tmp_path, sandboxed=sandboxed)
    source = replace(foundation, git_service=git, standard_process_isolation=isolation)
    captured = worker.capture_runtime_worker_configuration(source, "native-run")
    transported = worker.RunWorkerConfiguration.model_validate_json(captured.model_dump_json())
    assert transported.git.native_repository == repository
    assert transported.git.native_agent == selected
    assert transported.git.default_timeout_seconds == 13
    backend = (
        restore_worker_isolation_configuration(transported.standard_process_isolation)
        if transported.standard_process_isolation is not None
        else None
    )
    restored = transported.git.restore(isolation=backend)
    assert type(restored.command_runner) is NativeProfileCommandRunner
    if not sandboxed:
        assert restored.observation_runner is None
        result = restored.run("rev-parse", "--show-toplevel", cwd=repository)
        assert result.returncode == 0 and result.stdout.strip() == str(repository)
        return
    requests: list[StandardIsolatedProcessRequest] = []

    def execute(
        _backend: BubblewrapProcessIsolation,
        request: StandardIsolatedProcessRequest,
        **_options: Any,
    ) -> CommandResult:
        request.require_workspace_current()
        requests.append(request)
        return CommandResult(argv=request.argv, returncode=0, stdout="scoped", stderr="")

    monkeypatch.setattr(BubblewrapProcessIsolation, "execute", execute)
    assert restored.run("status", cwd=repository, env={"EXPLICIT": "captured"}).returncode == 0
    assert restored.observation_runner is not None
    assert restored.observation_runner("git", "status", cwd=repository, env={}).returncode == 0
    assert [request.read_only_workspace for request in requests] == [False, True]
    assert all(request.workspace == repository for request in requests)
    assert all(
        request.backend_configuration_id == selected.backend_configuration_id
        for request in requests
    )
    assert requests[0].env == {"EXPLICIT": "captured"}
    assert all(request.resources == selected.profile.resources for request in requests)


@pytest.mark.process
def test_restored_local_git_keeps_bounded_capture_and_prelaunch_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, _, _, git = _native_git(tmp_path, sandboxed=False)
    git = replace(git, executable=sys.executable)
    captured = worker.WorkerGitConfiguration.capture(git)
    restored = worker.WorkerGitConfiguration.model_validate_json(
        captured.model_dump_json()
    ).restore()
    assert type(restored.command_runner) is NativeProfileCommandRunner
    result = restored.run(
        "-S",
        "-c",
        "import os; print(os.environ['NATIVE_GIT_CANARY'])",
        cwd=repository,
        env={"NATIVE_GIT_CANARY": "captured-environment"},
    )
    assert result.returncode == 0 and result.stdout == "captured-environment"

    with pytest.raises(CommandOutputLimitExceeded) as caught:
        restored.run(
            "-S",
            "-c",
            f"print('x' * {2 * MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM})",
            cwd=repository,
        )
    assert caught.value.limit_bytes == MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM
    assert len(caught.value.stdout.encode("utf-8")) <= MAX_FLEET_STEP_CAPTURE_BYTES_PER_STREAM
    assert caught.value.supervisor.final_process_group_quiescent is True

    def unexpected_process(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("pre-cancelled native Git must not launch a process")

    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_process_isolation.run_command", unexpected_process
    )
    with pytest.raises(OperationCancelledError):
        restored.run("--version", cancel_requested=lambda: True)


@pytest.mark.parametrize(
    "fault",
    (
        "pin",
        "pin-equality",
        "termination",
        "repair",
        "subclass",
        "observation-false",
        "observation-extra",
        "observation-other-owner",
        "backend",
    ),
)
def test_native_git_transport_refuses_unfrozen_or_changed_owners_before_admission(
    foundation: RuntimeFoundation, tmp_path: Path, fault: str
) -> None:
    repository, selected, isolation, git = _native_git(tmp_path, sandboxed=True)
    pin: Callable[[Path], AbstractContextManager[Callable[[], None]]] = (
        RepositoryWorkspaceAuthority.pin_repository_subject
    )
    if fault == "pin":

        def rejected_pin(_path: Path) -> NoReturn:
            pytest.fail("injected workspace pin ran")

        pin = rejected_pin
    elif fault == "pin-equality":

        class EqualPin:
            def __eq__(self, _other: object) -> bool:
                return True

            def __call__(self, _path: Path) -> Any:
                pytest.fail("equal-looking injected workspace pin ran")

        pin = EqualPin()
    runner = native_profile_command_runner(
        repository,
        selected,
        isolation,
        pin,
        termination_requested=(lambda: None) if fault == "termination" else None,
        repair_context=AgentRepairContext(
            repair_id="repair",
            attempt=1,
            max_attempts=1,
            limits=FleetPlanRunLimits(
                deadline_at=datetime.now(UTC) + timedelta(minutes=1), step_timeout_seconds=10.0
            ),
        )
        if fault == "repair"
        else None,
    )
    keywords: dict[str, Any] = {"read_only_workspace": fault != "observation-false"}
    if fault == "observation-extra":
        keywords["env"] = {"UNDECLARED": "value"}
    observation = partial(runner, **keywords)
    if fault == "subclass":

        class OtherNativeRunner(NativeProfileCommandRunner):
            def __call__(self, *_args: str, **_options: Any) -> CommandResult:
                pytest.fail("unrecognized native owner executed")

        runner = OtherNativeRunner(
            repository, selected, isolation, RepositoryWorkspaceAuthority.pin_repository_subject
        )
        observation = partial(runner, read_only_workspace=True)
    elif fault == "observation-other-owner":
        other = tmp_path / "other-repository"
        other.mkdir()
        other_runner = native_profile_command_runner(
            other, selected, isolation, RepositoryWorkspaceAuthority.pin_repository_subject
        )
        observation = partial(other_runner, read_only_workspace=True)
    git = replace(git, command_runner=runner, observation_runner=observation)
    source = replace(
        foundation,
        git_service=git,
        standard_process_isolation=None if fault == "backend" else isolation,
    )
    before = source.database.durable_revision()
    with pytest.raises(FleetPlanInvalid):
        worker.capture_runtime_worker_configuration(source, "native-run")
    assert source.database.durable_revision() == before
    assert source.execution.active_lease() is None


@pytest.mark.parametrize("fault", ("workspace", "missing-backend", "backend-configuration"))
def test_native_git_restore_rechecks_selected_scope_before_process_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    repository, selected, isolation, git = _native_git(tmp_path, sandboxed=True)
    assert isolation is not None
    selected = replace(
        selected,
        profile=selected.profile.model_copy(update={"workspace_roots": (str(repository),)}),
    )
    runner = native_profile_command_runner(
        repository, selected, isolation, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    git = replace(
        git,
        command_runner=runner,
        observation_runner=partial(runner, read_only_workspace=True),
    )
    captured = worker.WorkerGitConfiguration.capture(git, isolation=isolation)
    transported = worker.WorkerGitConfiguration.model_validate_json(captured.model_dump_json())

    def unexpected_process(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("changed native Git scope must refuse before process effects")

    monkeypatch.setattr(BubblewrapProcessIsolation, "execute", unexpected_process)
    assert transported.restore(isolation=isolation).command_runner is not None

    backend: BubblewrapProcessIsolation | None = isolation
    if fault == "workspace":
        other = tmp_path / "outside-selected-workspace"
        other.mkdir()
        payload = transported.model_dump(mode="json")
        payload["native_repository"] = str(other)
        transported = worker.WorkerGitConfiguration.model_validate(payload)
    elif fault == "missing-backend":
        backend = None
    else:
        other_program = tmp_path / "changed-isolation-backend"
        other_program.write_text("#!/bin/sh\nexit 9\n")
        other_program.chmod(0o700)
        backend = BubblewrapProcessIsolation(
            str(other_program), control_state_root=tmp_path / "other-control"
        )
    with pytest.raises(FleetPlanInvalid):
        transported.restore(isolation=backend)


@pytest.mark.parametrize("field", ("native_repository", "native_agent", "native_observation"))
def test_native_git_payload_rejects_incomplete_or_weakened_scope(
    tmp_path: Path, field: str
) -> None:
    _, _, isolation, git = _native_git(tmp_path, sandboxed=True)
    captured = worker.WorkerGitConfiguration.capture(git, isolation=isolation)
    payload = captured.model_dump(mode="json")
    payload[field] = False if field == "native_observation" else None
    with pytest.raises(ValueError):
        worker.WorkerGitConfiguration.model_validate(payload)


def test_worker_metadata_git_retains_captured_environment_without_ambient_rediscovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/original/frozen/tool-search")
    selected = workspace_control_git(GitService(executable="/usr/bin/git"))
    captured_environment = capture_workspace_control_git_environment(selected)
    assert captured_environment is not None
    captured = worker.WorkerGitConfiguration.capture(selected)
    monkeypatch.setenv("PATH", "/another/runtime/tool-search")
    restored = worker.WorkerGitConfiguration.model_validate_json(
        captured.model_dump_json()
    ).restore()
    assert capture_workspace_control_git_environment(restored) == captured_environment
    assert restored.run("config", "--get", "core.fsmonitor", cwd=tmp_path).stdout.strip() == "false"
    assert restored.metadata_only


@pytest.mark.parametrize("corruption", ["weak-policy", "extra-environment", "no-metadata"])
def test_worker_metadata_git_refuses_changed_policy_before_effects(corruption: str) -> None:
    selected = workspace_control_git(GitService())
    payload = worker.WorkerGitConfiguration.capture(selected).model_dump(mode="json")
    if corruption == "weak-policy":
        payload["metadata_environment"]["GIT_CONFIG_VALUE_0"] = "true"
    elif corruption == "extra-environment":
        payload["metadata_environment"]["PRIVATE_UNADMITTED_ENV"] = "must-not-cross"
    else:
        payload["metadata_only"] = False
    with pytest.raises((ValueError, FleetPlanInvalid)):
        worker.WorkerGitConfiguration.model_validate(payload)


def test_unclaimed_ticket_cannot_construct_effectful_worker_runtime(
    foundation: RuntimeFoundation, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "selected-run"
    configuration = worker.capture_runtime_worker_configuration(foundation, run_id)
    journal = foundation.state.journal
    intent = FleetRunAdmissionIntent(
        capability=capability_snapshot(OperationAction.INIT),
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=(),
    )
    ticket, _ = foundation.execution.reserve_fleet_with(
        run_id,
        expected_durable_revision=foundation.database.durable_revision(),
        mutate=lambda connection: journal.admit_run_in(
            connection, run_id, intent, fleet_repository_scope(None), []
        ),
    )

    def unexpected(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("effectful construction preceded the canonical worker claim")

    monkeypatch.setattr(worker, "_build_capability_runtime", unexpected)
    before = foundation.database.durable_revision()
    with pytest.raises(OwnershipLost):
        worker.build_claimed_run_execution(
            foundation.database,
            ticket,
            configuration,
            terminal=None,
            live_output=foundation.live_output,
            diagnostics=foundation.diagnostics,
        )
    assert foundation.database.durable_revision() == before
