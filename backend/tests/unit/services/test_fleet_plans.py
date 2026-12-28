from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import Mock

import pytest

from oh_goon.core.capability_registry import capability_for
from oh_goon.core.errors import (
    FleetExtensionInvalid,
    FleetPlanInvalid,
)
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentProviderError,
    NativeAgentDefinition,
    NativeAgentProfile,
    PiNativeConfigurationMismatch,
    PiRuntimeIdentity,
    PiSessionHostPreflightUnavailable,
    PiSessionIntent,
    PiSessionUnavailable,
    ResolvedNativeAgent,
)
from oh_goon.core.models.fleet_plan import (
    ManagedToolRuntime,
    MissingConfigPolicy,
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedExtensionStep,
    ResolvedFleetPlan,
    ResolvedNativeAgentWorkload,
    ResolvedPreCommitStep,
    ResolvedProviderAgentWorkload,
)
from oh_goon.core.models.fleet_plan_execution_policy import MaintenanceExecutionPolicy
from oh_goon.core.models.goon_plan_source import PlanFileSource
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    ExplicitRepositoryScope,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.models.schedule_execution import ScheduledFleetRunIntent
from oh_goon.core.models.target import AgentStepDeliveryReference, FleetPlanTarget
from oh_goon.core.vocabulary import CommandSafety, FleetRunTerminalIntent, OperationAction
from oh_goon.engine.command import CommandResult, run_command
from oh_goon.engine.fleet_extensions import FleetExtensionStore
from oh_goon.engine.fleet_tools import FleetToolStore
from oh_goon.engine.git import GitService
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import (
    BubblewrapMountPreflightUnavailable,
    BubblewrapProcessIsolation,
)
from oh_goon.integrations.fleet_plan_compilation import load_extension_catalog
from oh_goon.integrations.gitlab_ci_component import GitLabComponentFetcher
from oh_goon.integrations.gitlab_ci_goon import GitLabCiGoonMigrator
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_plans import FleetPlanService
from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane
from oh_goon.services.fleet_run_lifecycle import FleetRunLifecycle
from tests.factories.capabilities import capability_snapshot
from tests.factories.fleet_plan_executor import PhysicalFleetPlanExecutorHarness
from tests.factories.fleet_plan_targets import (
    structural_execution_identity,
    structural_fleet_plan_target,
)
from tests.factories.journal import admit_run, terminalize_run
from tests.factories.path_authority import TEST_PATH_AUTHORITY
from tests.factories.run_admission import repository_admissions_for


def _git(repository: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )


def _git_output(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _extension_repo(root: Path) -> Path:
    project = root / "quality-extension"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        """[project]\nname = \"quality-extension\"\nversion = \"0.1.0\"\nrequires-python = ">=3.12"\n\n[project.scripts]\nquality-lint = \"quality.cli:main\"\nquality-test = \"quality.cli:test\"\n""",
        encoding="utf-8",
    )
    package = project / "quality"
    package.mkdir()
    (package / "cli.py").write_text(
        "def main(): return 0\ndef test(): return 0\n", encoding="utf-8"
    )
    (project / "uv.lock").write_text(
        'version = 1\nrevision = 3\nrequires-python = ">=3.12"\n\n'
        '[[package]]\nname = "quality-extension"\nversion = "0.1.0"\n'
        'source = { virtual = "." }\n',
        encoding="utf-8",
    )
    _git(project, "init", "-q", "-b", "main")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Test")
    _git(project, "add", ".")
    _git(project, "commit", "-q", "-m", "extension baseline")
    return project


def _extension_catalog(root: Path, project: Path, *, commands: tuple[str, ...]) -> Path:
    catalog = root / "extensions.toml"
    command_values = ", ".join(f'"{command}"' for command in commands)
    catalog.write_text(
        f"""version = 2\n\n[[extensions]]\nname = \"quality\"\nsource = \"{project.name}\"\nrevision = \"{_git_output(project, "rev-parse", "HEAD")}\"\ncommands = [{command_values}]\n""",
        encoding="utf-8",
    )
    return catalog


class _PreparedTools:
    def __init__(self, root: Path) -> None:
        self.executable = root / "fake-pre-commit"
        self.executable.write_text("", encoding="utf-8")
        self.runtime = ManagedToolRuntime(
            runtime_id="tool-precommit",
            tool="pre-commit",
            requirement="pre-commit==4.6.2",
            pyproject_sha256="1" * 64,
            uv_lock_sha256="2" * 64,
        )

    def prepare_pre_commit(self, requirement: str) -> ManagedToolRuntime:
        assert requirement == self.runtime.requirement
        return self.runtime

    def resolve_prepared_pre_commit(self, requirement: str) -> ManagedToolRuntime:
        assert requirement == self.runtime.requirement
        return self.runtime

    def check_pre_commit(self, **kwargs) -> Path:
        assert kwargs["runtime_id"] == self.runtime.runtime_id
        return self.executable


def _tools(root: Path) -> FleetToolStore:
    return cast(FleetToolStore, _PreparedTools(root))


@pytest.fixture(autouse=True)
def _prepared_extension_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep plan/identity tests on real Git while avoiding unrelated uv materialization."""

    def fake_run_command(*argv: str, **kwargs) -> CommandResult:
        environment = Path(kwargs["env"]["UV_PROJECT_ENVIRONMENT"])
        if "--check" in argv:
            return CommandResult(
                argv=tuple(argv),
                returncode=0 if environment.is_dir() else 1,
                stdout="",
                stderr="",
                duration_ms=1,
            )
        environment.mkdir(parents=True, exist_ok=True)
        return CommandResult(argv=tuple(argv), returncode=0, stdout="", stderr="", duration_ms=1)

    monkeypatch.setattr("oh_goon.engine.fleet_extensions.run_command", fake_run_command)


def _extension_store(root: Path) -> FleetExtensionStore:
    return FleetExtensionStore(
        root / "fleet-data" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )


def _sync_extensions(root: Path, catalog: Path) -> tuple:
    store = _extension_store(root)
    parsed = load_extension_catalog(catalog)
    return store.sync_catalog(parsed, catalog_root=catalog.parent)


def _resolver(root: Path) -> FleetPlanResolver:
    return FleetPlanResolver(_extension_store(root), _tools(root))


def _sync_and_resolve(
    root: Path,
    plan_path: Path,
    catalog: Path,
) -> tuple[FleetPlanResolver, ResolvedFleetPlan]:
    _sync_extensions(root, catalog)
    resolver = _resolver(root)
    return resolver, resolver.resolve(plan_path, extensions_path=catalog)


def test_yaml_and_toml_resolve_to_one_stable_python_plan(tmp_path: Path) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: git\n    id: clean\n    timeout_seconds: 60\n    operation: assert-clean\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n    args: [--strict]\n""",
        encoding="utf-8",
    )
    resolver = _resolver(tmp_path)
    _sync_extensions(tmp_path, catalog)

    first = resolver.resolve(plan_path, extensions_path=catalog)
    second = resolver.resolve(plan_path, extensions_path=catalog)

    assert first == second
    assert first.plan_id == second.plan_id
    extension = first.steps[1]
    assert isinstance(extension, ResolvedExtensionStep)
    store = FleetExtensionStore(
        tmp_path / "fleet-data" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    assert store.checkout_path(extension.extension_id) != project.resolve()
    assert "project_path" not in type(extension).model_fields
    assert extension.revision == _git_output(project, "rev-parse", "HEAD")
    assert extension.entrypoint == "quality.cli:main"
    assert extension.args == ("--strict",)


def test_extension_command_must_be_explicitly_allowlisted(tmp_path: Path) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-test",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n""",
        encoding="utf-8",
    )

    resolver = _resolver(tmp_path)
    _sync_extensions(tmp_path, catalog)
    with pytest.raises(FleetExtensionInvalid, match="does not allow command"):
        resolver.resolve(plan_path, extensions_path=catalog)


def test_precommit_sidecar_template_mode_is_not_supported(tmp_path: Path) -> None:
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1
execution:
  purpose: verification
steps:
  - uses: pre_commit
    id: hooks
    timeout_seconds: 3600
    mode: template
    template: precommit.yml
    if_missing: fail
""",
        encoding="utf-8",
    )
    with pytest.raises(FleetPlanInvalid, match="Extra inputs are not permitted"):
        FleetPlanResolver(tools=_tools(tmp_path)).resolve(plan_path)


def test_extension_source_drift_is_rejected_before_uv_execution(tmp_path: Path) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n""",
        encoding="utf-8",
    )
    _, plan = _sync_and_resolve(tmp_path, plan_path, catalog)
    extension = plan.steps[0]
    assert isinstance(extension, ResolvedExtensionStep)
    store = FleetExtensionStore(
        tmp_path / "fleet-data" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    (store.checkout_path(extension.extension_id) / "quality" / "cli.py").write_text(
        "def main(): return 1\n", encoding="utf-8"
    )

    with pytest.raises(FleetExtensionInvalid, match="Git state changed"):
        PhysicalFleetPlanExecutorHarness(GitService(), store).prepare_direct_run(
            RepositoryIdentity(path=tmp_path), plan, cancel_requested=None
        )


def test_extension_executes_native_uv_project_script_without_changing_target_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n    args: [--strict]\n""",
        encoding="utf-8",
    )
    _, plan = _sync_and_resolve(tmp_path, plan_path, catalog)
    extension = plan.steps[0]
    assert isinstance(extension, ResolvedExtensionStep)
    target = tmp_path / "target"
    target.mkdir()
    observed: dict[str, object] = {}

    def fake_run_command(*argv: str, **kwargs) -> CommandResult:
        observed["argv"] = argv
        observed["cwd"] = kwargs["cwd"]
        observed["env"] = kwargs["env"]
        return CommandResult(argv=tuple(argv), returncode=0, stdout="ok", stderr="", duration_ms=1)

    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_step_execution.run_command", fake_run_command
    )
    store = FleetExtensionStore(
        tmp_path / "fleet-data" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    results = PhysicalFleetPlanExecutorHarness(GitService(), store).execute(
        target, plan, cancel_requested=None
    )

    assert results.steps[0].returncode == 0
    checkout = store.checkout_path(extension.extension_id)
    assert observed["argv"] == (
        "uv",
        "run",
        "--project",
        str(checkout),
        "--no-sync",
        "quality-lint",
        "--strict",
    )
    assert observed["cwd"] == target
    env = observed["env"]
    assert isinstance(env, dict)
    assert env["UV_PROJECT_ENVIRONMENT"] == str(store.environment_path(extension.extension_id))
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_existing_precommit_can_be_skipped_without_repository_config(tmp_path: Path) -> None:
    plan = ResolvedFleetPlan.create(
        execution=MaintenanceExecutionPolicy(),
        name="hooks",
        description="",
        steps=(
            ResolvedPreCommitStep(
                step_id="hooks",
                if_missing=MissingConfigPolicy.SKIP,
                timeout_seconds=30,
                runtime_id="tool-precommit",
                runtime_pyproject_sha256="1" * 64,
                runtime_uv_lock_sha256="2" * 64,
            ),
        ),
    )

    results = PhysicalFleetPlanExecutorHarness(GitService(), tools=_tools(tmp_path)).execute(
        tmp_path, plan, cancel_requested=None
    )

    assert results.steps[0].status == "SKIPPED"
    assert results.steps[0].reason == "Repository has no .pre-commit-config.yaml"


def test_gitlab_migration_is_argv_conservative_and_blocks_unknown_shell_semantics(
    tmp_path: Path,
) -> None:
    source = tmp_path / ".gitlab-ci.yml"
    source.write_text(
        """stages: [precommit, test, shell]\nprecommit:\n  stage: precommit\n  timeout: 10 minutes\n  script: pre-commit run --all-files\npytest:\n  stage: test\n  timeout: 10 minutes\n  script: uv run pytest -q\nshell-heavy:\n  stage: shell\n  timeout: 10 minutes\n  script: uv run pytest && echo done\n""",
        encoding="utf-8",
    )

    migrated = GitLabCiGoonMigrator(GitLabComponentFetcher()).migrate(source)

    assert len(migrated.goon.steps) == 3
    assert migrated.goon.execution.purpose.value == "cicd"
    assert migrated.goon.steps[0].kind == "pre_commit"
    command = migrated.goon.steps[1]
    assert command.kind == "command"
    assert command.argv == ("uv", "run", "pytest", "-q")
    assert migrated.ready is False
    assert any(issue.field == "script.shell" for issue in migrated.issues)


def test_fleet_plan_is_explicitly_schedulable_while_other_mutating_tasks_remain_blocked() -> None:
    plan = ResolvedFleetPlan.create(
        execution=MaintenanceExecutionPolicy(),
        name="scheduled",
        description="",
        steps=(
            ResolvedCommandStep(
                timeout_seconds=3600, step_id="check", argv=("uv", "run", "pytest")
            ),
        ),
    )
    capability = capability_for(
        OperationAction.EXECUTE_PLAN,
        structural_fleet_plan_target(plan),
    )

    assert capability.safety is CommandSafety.OPAQUE_MUTATION
    assert capability.schedule_supported is True
    target = structural_fleet_plan_target(plan)
    intent = ScheduledFleetRunIntent(
        definition_generation_id="schedule-generation",
        definition_record_version=0,
        capability=capability.durable_snapshot(),
        target=target,
        repository_scope=ExplicitRepositoryScope(repository_ids=("repo-a",)),
        repository_instance_ids={"repo-a": "instance-scheduled-authority"},
    )
    assert intent.target == target
    assert intent.repository_scope.repository_ids == ("repo-a",)


def test_extension_import_uses_committed_revision_not_dirty_source_worktree(tmp_path: Path) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    (project / "untracked.txt").write_text("dirty", encoding="utf-8")
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n""",
        encoding="utf-8",
    )

    resolver = _resolver(tmp_path)
    _sync_extensions(tmp_path, catalog)
    plan = resolver.resolve(plan_path, extensions_path=catalog)
    extension = plan.steps[0]
    assert isinstance(extension, ResolvedExtensionStep)
    store = FleetExtensionStore(
        tmp_path / "fleet-data" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    checkout = store.checkout_path(extension.extension_id)
    assert checkout != project.resolve()
    assert GitService().observe(checkout).worktree_state.value == "CLEAN"


def test_plan_schedule_persists_exact_resolved_target_in_central_workflow(tmp_path: Path) -> None:
    from typing import cast

    from oh_goon.core.models.schedule import ScheduleCreate
    from oh_goon.services.fleet_plans import FleetPlanService
    from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane
    from oh_goon.services.schedules import ScheduleService

    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - id: tests\n    run: "uv run pytest -q"\n""",
        encoding="utf-8",
    )
    observed: dict[str, object] = {}

    class RecordingSchedules:
        def create_prepared(self, schedule_id: str, request: ScheduleCreate):
            observed["schedule_id"] = schedule_id
            observed["request"] = request
            return type("Created", (), {"schedule_id": schedule_id})()

    extension_store = _extension_store(tmp_path)
    tools = _tools(tmp_path)
    instance_ids = {"repo-a": "instance-7f91c2", "repo-b": "instance-c42e91"}
    runs = Mock(spec=FleetRunControlPlane)
    runs.repository_instance_ids_for_prepared_plan.return_value = instance_ids
    service = FleetPlanService(
        FleetPlanResolver(extension_store, tools),
        runs,
        cast(ScheduleService, RecordingSchedules()),
        extension_store,
        tools,
    )
    service.lock(plan_path)
    created = service.schedule(
        plan_path,
        schedule_id="nightly-quality",
        repository_ids={"repo-a", "repo-b"},
        interval_minutes=1440,
    )

    assert created.schedule_id == "nightly-quality"
    request = cast(ScheduleCreate, observed["request"])
    assert request.state.value == "active"
    assert request.interval_minutes == 1440
    assert request.repository_ids == ("repo-a", "repo-b")
    assert request.repository_instance_ids == instance_ids
    runs.repository_instance_ids_for_prepared_plan.assert_called_once_with(
        request.target, repository_ids={"repo-a", "repo-b"}
    )
    assert request.target.plan == FleetPlanResolver().resolve(plan_path)
    assert request.target.source.sha256 == hashlib.sha256(plan_path.read_bytes()).hexdigest()
    assert request.target.execution_digest.startswith("sha256:")


def test_extension_resolution_requires_explicit_sync(tmp_path: Path) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n""",
        encoding="utf-8",
    )
    resolver = _resolver(tmp_path)

    with pytest.raises(FleetExtensionInvalid, match="is not imported"):
        resolver.resolve(plan_path, extensions_path=catalog)


def test_step_evidence_records_repository_state_before_and_after(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / "pyproject.toml").write_text("[project]\nname='fixture'\n", encoding="utf-8")
    _git(repository, "init", "-q", "-b", "main")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")
    _git(repository, "add", ".")
    _git(repository, "commit", "-q", "-m", "baseline")
    plan = ResolvedFleetPlan.create(
        execution=MaintenanceExecutionPolicy(),
        name="mutate",
        description="",
        steps=(ResolvedCommandStep(timeout_seconds=3600, step_id="change", argv=("fake-change",)),),
    )

    def fake_run_command(*argv: str, **kwargs) -> CommandResult:
        del kwargs
        (repository / "pyproject.toml").write_text(
            "[project]\nname='changed'\n",
            encoding="utf-8",
        )
        return CommandResult(
            argv=tuple(argv), returncode=0, stdout="changed", stderr="", duration_ms=1
        )

    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_step_execution.run_command", fake_run_command
    )
    result = (
        PhysicalFleetPlanExecutorHarness(GitService())
        .execute(repository, plan, cancel_requested=None)
        .steps[0]
    )

    assert result.repository_state_before != result.repository_state_after
    assert result.worktree_files_after == ("pyproject.toml",)


def test_resolved_extension_plan_identity_does_not_depend_on_fleet_data_root(
    tmp_path: Path,
) -> None:
    project = _extension_repo(tmp_path)
    catalog = _extension_catalog(tmp_path, project, commands=("quality-lint",))
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: extension\n    id: lint\n    timeout_seconds: 3600\n    extension: quality\n    command: quality-lint\n""",
        encoding="utf-8",
    )
    first_store = FleetExtensionStore(
        tmp_path / "fleet-a" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    second_store = FleetExtensionStore(
        tmp_path / "fleet-b" / "extensions", path_authority=TEST_PATH_AUTHORITY
    )
    first = FleetPlanResolver(first_store)
    second = FleetPlanResolver(second_store)
    parsed = load_extension_catalog(catalog)
    first_store.sync_catalog(parsed, catalog_root=catalog.parent)
    second_store.sync_catalog(parsed, catalog_root=catalog.parent)

    first_plan = first.resolve(plan_path, extensions_path=catalog)
    second_plan = second.resolve(plan_path, extensions_path=catalog)

    assert first_plan == second_plan
    assert first_plan.plan_id == second_plan.plan_id
    step = first_plan.steps[0]
    assert isinstance(step, ResolvedExtensionStep)
    assert "project_path" not in type(step).model_fields
    assert first_store.checkout_path(step.extension_id) != second_store.checkout_path(
        step.extension_id
    )


def test_precommit_runner_is_bound_into_resolved_plan_and_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oh_goon.core.models.fleet_plan import DEFAULT_PRE_COMMIT_REQUIREMENT

    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    plan_path = tmp_path / "goon.yml"
    plan_path.write_text(
        """version: 1\nexecution:\n  purpose: verification\nsteps:\n  - uses: pre_commit\n    id: hooks\n    timeout_seconds: 3600\n    if_missing: fail\n""",
        encoding="utf-8",
    )
    plan = FleetPlanResolver(tools=_tools(tmp_path)).resolve(plan_path)
    step = plan.steps[0]
    assert isinstance(step, ResolvedPreCommitStep)
    assert step.runner_requirement == DEFAULT_PRE_COMMIT_REQUIREMENT
    observed: dict[str, tuple[str, ...]] = {}

    def fake_run_command(*argv: str, **kwargs) -> CommandResult:
        del kwargs
        observed["argv"] = tuple(argv)
        return CommandResult(argv=tuple(argv), returncode=0, stdout="", stderr="", duration_ms=1)

    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_step_execution.run_command", fake_run_command
    )
    PhysicalFleetPlanExecutorHarness(GitService(), tools=_tools(tmp_path)).execute(
        repository, plan, cancel_requested=None
    )

    assert observed["argv"][:2] == (str(tmp_path / "fake-pre-commit"), "run")


def test_canonical_step_evidence_does_not_persist_raw_command_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "token-super-secret-value"
    plan = ResolvedFleetPlan.create(
        execution=MaintenanceExecutionPolicy(),
        name="secret-output",
        description="",
        steps=(
            ResolvedCommandStep(timeout_seconds=3600, step_id="command", argv=("fake-command",)),
        ),
    )

    def fake_run_command(*argv: str, **kwargs) -> CommandResult:
        del kwargs
        return CommandResult(
            argv=tuple(argv),
            returncode=0,
            stdout=f"result {secret}",
            stderr=f"warning {secret}",
            duration_ms=1,
        )

    monkeypatch.setattr(
        "oh_goon.integrations.fleet_plan_step_execution.run_command", fake_run_command
    )
    execution = PhysicalFleetPlanExecutorHarness(GitService()).execute(
        tmp_path, plan, cancel_requested=None
    )
    durable = execution.steps[0].model_dump_json()

    assert secret in execution.stdout
    assert secret in execution.stderr
    assert secret not in durable
    assert execution.steps[0].stdout_evidence.byte_count > 0
    assert execution.steps[0].stderr_evidence.byte_count > 0


def _recorded_history_connection(*, allowed: bool = False) -> AgentConnection:
    return AgentConnection.model_validate(
        {
            "profile": "review",
            "provider_name": "chosen",
            "provider": {"api": "openai-responses", "base_url": "http://127.0.0.1:12345"},
            "selection": {
                "provider": "chosen",
                "model": "synthetic/reviewer",
                "parameters": {"previous_response_id": "PRIVATE_HISTORY_REFERENCE"},
                **({"allow_provider_history": True} if allowed else {}),
            },
        }
    )


def _history_admission_target(connection: AgentConnection, *, native: bool) -> FleetPlanTarget:
    selected = (
        ResolvedNativeAgent(
            agent="codex",
            profile_name="isolated",
            definition=NativeAgentDefinition(executable=sys.executable),
            profile=NativeAgentProfile(backend="bubblewrap"),
            executable_sha256="a" * 64,
            connection=connection,
        )
        if native
        else None
    )
    workload = (
        ResolvedNativeAgentWorkload(native_agent=selected)
        if selected is not None
        else ResolvedProviderAgentWorkload(harness="provider-review", connection=connection)
    )
    return _agent_admission_target(workload)


def _agent_admission_target(
    workload: ResolvedNativeAgentWorkload | ResolvedProviderAgentWorkload,
) -> FleetPlanTarget:
    plan = ResolvedFleetPlan.create(
        name="agent-admission",
        description="Current permission before any Step",
        execution=MaintenanceExecutionPolicy(),
        native_agent=workload.native_agent
        if isinstance(workload, ResolvedNativeAgentWorkload)
        else None,
        steps=(
            ResolvedCommandStep(step_id="before-agent", argv=("would-run-before-agent",)),
            ResolvedAgentStep(
                step_id="review",
                timeout_seconds=10,
                workload=workload,
                delivery_sha256="a" * 64,
                handoff_identity="frozen",
                source_step_id="review",
            ),
        ),
    )
    return FleetPlanTarget(
        kind="fleet_plan",
        plan=plan,
        source=PlanFileSource(sha256="0" * 64),
        identity=structural_execution_identity(plan),
        agent_deliveries=(
            AgentStepDeliveryReference(
                step_id="review",
                delivery_sha256="a" * 64,
                handoff_identity="frozen",
                reference_id="retained-record",
            ),
        ),
    )


@pytest.mark.parametrize("native", [False, True])
def test_current_history_policy_precedes_new_admission_but_preserves_recorded_result(
    tmp_path: Path,
    native: bool,
) -> None:
    database = LocalDatabase(tmp_path / "history-admission.db")
    with database.execution_connection_scope():
        journal = Journal(database)
        effects: Any = Mock()
        lifecycle = FleetRunLifecycle(
            database, journal, effects, effects, standard_local_fleet=True
        )
        plane = FleetRunControlPlane(
            effects, journal, lifecycle, effects, effects, effects, worker_configuration=effects
        )
        # A currently authorized selection is valid at this policy boundary.
        lifecycle.require_agent_history_authorization(
            _history_admission_target(_recorded_history_connection(allowed=True), native=native)
        )
        target = _history_admission_target(_recorded_history_connection(), native=native)
        repository = RepositoryIdentity(path=tmp_path / "repo")
        revision = journal.read_view().revision
        with pytest.raises(AgentProviderError, match="allow_provider_history") as denied:
            plane.start_prepared_plan(
                target, repository_ids={repository.repository_id}, fleet_run_id="new-run"
            )
        assert "PRIVATE_HISTORY_REFERENCE" not in str(denied.value)
        assert journal.read_view().revision == revision
        assert journal.read_view().run_detail("new-run") is None
        assert effects.mock_calls == []

        # An accepted pre-policy receipt remains the same fact. It is not a new
        # grant: a different Run identity still fails the current admission cut.
        admit_run(
            journal,
            "recorded-run",
            FleetRunAdmissionIntent(
                target=target,
                capability=capability_snapshot(OperationAction.EXECUTE_PLAN, target),
                execution=DirectFleetExecutionAdmission(),
                repository_admissions=repository_admissions_for(target, [repository]),
            ),
            fleet_repository_scope({repository.repository_id}),
            [repository],
        )
        recorded = terminalize_run(journal, "recorded-run", FleetRunTerminalIntent.CANCEL)
        revision = journal.read_view().revision
        assert (
            plane.start_prepared_plan(
                target,
                repository_ids={repository.repository_id},
                fleet_run_id="recorded-run",
            )
            == recorded
        )
        assert journal.read_view().revision == revision
        assert effects.mock_calls == []


@pytest.mark.parametrize(
    ("mode", "selector"),
    [("prepared", "new"), ("prepared", "run:prior-run"), ("rerun", "new")],
)
def test_unqualified_start_and_persistent_rerun_refuse_before_work(
    tmp_path: Path, selector: str, mode: str
) -> None:
    database = LocalDatabase(tmp_path / "pi-admission.db")
    with database.execution_connection_scope():
        journal = Journal(database)
        effects: Any = Mock()
        effects.plan.side_effect = AssertionError("Unavailable Pi session reached planning")
        lifecycle = FleetRunLifecycle(
            database, journal, effects, effects, standard_local_fleet=True
        )
        plane = FleetRunControlPlane(
            effects, journal, lifecycle, effects, effects, effects, worker_configuration=effects
        )
        target = _agent_admission_target(
            ResolvedNativeAgentWorkload(
                native_agent=ResolvedNativeAgent(
                    agent="pi",
                    profile_name="isolated",
                    definition=NativeAgentDefinition(executable=sys.executable),
                    profile=(
                        NativeAgentProfile(
                            backend="bubblewrap",
                            allowed_agents=("pi",),
                            inference_profile="broker",
                            pi_rpc=True,
                        )
                        if mode == "rerun"
                        else NativeAgentProfile(backend="bubblewrap")
                    ),
                    executable_sha256="a" * 64,
                    session=PiSessionIntent.from_selector(selector),
                )
            )
        )
        repository = RepositoryIdentity.model_validate({"path": tmp_path / "repo"})
        repository_ids = {repository.repository_id}
        if mode == "rerun":
            admit_run(
                journal,
                "recorded-run",
                FleetRunAdmissionIntent(
                    target=target,
                    capability=capability_snapshot(OperationAction.EXECUTE_PLAN, target),
                    execution=DirectFleetExecutionAdmission(),
                    repository_admissions=repository_admissions_for(target, [repository]),
                ),
                fleet_repository_scope(repository_ids),
                [repository],
            )
            terminalize_run(journal, "recorded-run", FleetRunTerminalIntent.CANCEL)
        view = journal.read_view()
        recorded = view.run_detail("recorded-run")
        expected = "fresh direct Run" if mode == "rerun" else "dedicated managed Pi RPC"
        with pytest.raises(PiSessionUnavailable, match=expected):
            if mode == "rerun":
                assert recorded is not None and recorded.run.target == target
                plane.rerun("recorded-run", new_fleet_run_id="new-run")
            else:
                plane.start_prepared_plan(
                    target, repository_ids=repository_ids, fleet_run_id="new-run"
                )
        after = journal.read_view()
        assert after.revision == view.revision
        assert after.run_detail("recorded-run") == recorded
        assert after.run_detail("new-run") is None
        assert effects.mock_calls == []


@pytest.mark.parametrize("intent", ["{mode: new}", "{mode: continue, prior_run_id: prior}"])
def test_shared_persistent_pi_refuses_before_native_preparation_or_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, intent: str
) -> None:
    from oh_goon.core.models.run_configuration import RunAgentSelection
    from oh_goon.runtime.goon_templates import GoonTemplateStore

    catalog = tmp_path / "catalog"
    package = catalog / "agents" / "review"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# agents/review\n")
    (package / "goon.yml").write_text(
        f"steps:\n- uses: agent\n  harness: native\n  task: Inspect source\n  session: {intent}\n"
    )
    plan = tmp_path / "plan.yml"
    plan.write_text("goons: [agents/review]\n")
    resolver = FleetPlanResolver(goon_templates=GoonTemplateStore(catalog))
    service = FleetPlanService(
        resolver, Mock(), Mock(), Mock(), Mock(), content_store=Mock(), standard_local_fleet=True
    )
    for operation in ("_prepare_native_agent", "_agent_target"):
        monkeypatch.setattr(
            service,
            operation,
            Mock(side_effect=AssertionError("Unsupported Shared Pi reached work")),
        )
    monkeypatch.setattr(
        resolver,
        "resolve_frozen_agents",
        Mock(side_effect=AssertionError("Unsupported Shared Pi reached source capture")),
    )
    selection = RunAgentSelection(
        implementation="pi",
        profile="managed",
        acceptance="explicit",
        repository_root=str(tmp_path),
        skill_root=str(tmp_path),
    )
    with pytest.raises(PiSessionUnavailable, match="directly selected repository Run"):
        service.prepare_agent_plan(
            plan,
            selection=selection,
            repository=tmp_path,
            inputs={},
            root_expected_name="plan",
        )


def test_passive_native_history_selection_is_denied_before_backend_probe(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    backend = Mock(spec=BubblewrapProcessIsolation)
    backend.configuration_identity.return_value = "selected-backend"
    backend.require_standard_available.side_effect = RuntimeError("native probe reached")
    runs: Any = Mock()
    dependency: Any = Mock()
    service = FleetPlanService(
        dependency,
        runs,
        dependency,
        dependency,
        dependency,
        content_store=dependency,
        standard_local_fleet=True,
        standard_process_isolation=backend,
        git_service=GitService(command_runner=run_command, observation_runner=run_command),
    )
    selected = ResolvedNativeAgent(
        agent="codex",
        profile_name="isolated",
        definition=NativeAgentDefinition(executable=sys.executable),
        profile=NativeAgentProfile(backend="bubblewrap"),
        executable_sha256="a" * 64,
        connection=_recorded_history_connection(allowed=True),
    )
    # Baseline reaches the real backend interface without launching a Run.
    with pytest.raises(RuntimeError, match="native probe reached"):
        service.run_native_agent(
            selected=selected, workspace=workspace, skill=None, task="Current review", role="review"
        )
    assert backend.require_standard_available.call_count == 1
    backend.reset_mock()
    with pytest.raises(AgentProviderError, match="allow_provider_history"):
        service.run_native_agent(
            selected=replace(selected, connection=_recorded_history_connection()),
            workspace=workspace,
            skill=None,
            task="Current review",
            role="review",
        )
    assert backend.mock_calls == []
    runs.start_prepared_plan.assert_not_called()


@pytest.mark.parametrize("mode", ["new", "continue", "ephemeral"])
def test_failed_native_host_preflight_refuses_before_plan_admission(
    tmp_path: Path, mode: Literal["new", "continue", "ephemeral"]
) -> None:
    workspace = tmp_path / "workspace"
    (workspace / ".git").mkdir(parents=True)
    backend = Mock(spec=BubblewrapProcessIsolation)
    backend.configuration_identity.return_value = "selected-backend"
    backend.require_standard_available.side_effect = BubblewrapMountPreflightUnavailable(
        "Native preflight refused"
    )
    resolver, runs, dependency = Mock(), Mock(), Mock()
    service = FleetPlanService(
        resolver,
        runs,
        dependency,
        dependency,
        dependency,
        content_store=dependency,
        standard_local_fleet=True,
        standard_process_isolation=backend,
        git_service=GitService(command_runner=run_command, observation_runner=run_command),
    )
    connection = _recorded_history_connection(allowed=True)
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="isolated",
        definition=NativeAgentDefinition(executable=sys.executable),
        profile=NativeAgentProfile(
            backend="bubblewrap",
            allowed_agents=("pi",),
            inference_profile=connection.profile,
            pi_rpc=True,
        ),
        executable_sha256="a" * 64,
        connection=connection,
        session=PiSessionIntent(
            mode=mode, prior_run_id="prior-run" if mode == "continue" else None
        ),
    )
    if mode != "ephemeral":
        with pytest.raises(PiNativeConfigurationMismatch):
            service.run_native_agent(
                selected=selected, workspace=workspace, skill=None, task="Inspect current source"
            )
        backend.require_standard_available.assert_not_called()
        runs.start_prepared_plan.assert_not_called()
        selected = replace(
            selected,
            pi_runtime=PiRuntimeIdentity(
                entrypoint="cli.js", version="1.4.0", bundle_sha256="b" * 64
            ),
        )
    expected = (
        BubblewrapMountPreflightUnavailable
        if mode == "ephemeral"
        else PiSessionHostPreflightUnavailable
    )
    with pytest.raises(expected) as refusal:
        service.run_native_agent(
            selected=selected, workspace=workspace, skill=None, task="Inspect current source"
        )
    assert type(refusal.value) is expected
    backend.require_standard_available.assert_called_once()
    resolver.resolve_frozen_agents.assert_not_called()
    runs.start_prepared_plan.assert_not_called()
