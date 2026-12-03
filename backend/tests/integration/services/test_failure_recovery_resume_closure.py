from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from sqlite3 import Connection
from typing import Never

import pytest

from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import ExecutionBusy
from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.game_tape_projection import project_game_tape
from oh_goon.core.models.run import FleetRunState
from oh_goon.core.models.run_events import (
    ReconciliationCompletedEvent,
    ReconciliationRequiredEvent,
    ReconciliationStartedEvent,
)
from oh_goon.core.product_identity import repository_attempt_operation_id, repository_id
from oh_goon.core.vocabulary import (
    EffectBoundaryKind,
    FleetRunEventType,
    FleetRunStatus,
    GameTapeEventType,
    GameTapeStatus,
    Verdict,
)
from oh_goon.engine.git import GitService
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
from oh_goon.runtime.execution import ExecutionCoordinator
from oh_goon.runtime.journal import Journal
from oh_goon.services.effect_recovery import RepositoryEffectRecovery
from oh_goon.services.execution_lock_persistence import write_execution_lock
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from tests.factories.local_lifecycle_execution import (
    LocalLifecycleExecution,
    prepare_local_lifecycle_execution,
)
from tests.factories.repository_effect_runtime import effect_recovery


@pytest.mark.process
@pytest.mark.skipif(os.name != "posix", reason="Native POSIX launch-refusal qualification")
def test_known_launch_refusal_releases_no_effect_fence_for_fresh_valid_admission(
    tmp_path, monkeypatch
):
    repository = tmp_path / "repos/app"
    repository.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    report = repository / "report.txt"
    report.write_text("prior report\n")
    (repository / "check.sh").write_text('printf \'report %s\\n\' "$1" > report.txt\nexit "$1"\n')
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state/db.sqlite"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        runtime.locations.add(repository.parent)
        cases = (("./missing-selected-command", 127), ("sh check.sh 7", 7), ("sh check.sh 0", 0))
        for ordinal, (command, returncode) in enumerate(cases, 1):
            source = repository / "goon.yml"
            source.write_text(
                "execution: {purpose: verification}\nsteps:\n- id: work\n  run: "
                + json.dumps(command)
                + "\n  artifacts:\n  - path: report.txt\n"
            )
            plan = FleetPlanResolver().resolve(source)
            write_execution_lock(repository / "goon.lock", build_execution_lock(plan))
            target = runtime.plans.prepare_execution_target(source)
            admitted = runtime.runs.start_prepared_plan(
                target,
                repository_ids={repository_id(repository)},
                fleet_run_id=f"known-launch-refusal-{ordinal}",
            )
            detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id, timeout=20)
            operation = detail.operations[0]
            step = operation.evidence.plan.steps[0]
            assert operation.resource_settlement == "SETTLED"
            assert step.returncode == returncode
            if ordinal == 1:
                assert detail.outcome.value == "ATTENTION_REQUIRED"
                assert step.status == "FAILED"
                assert step.settlement.reason == "FAILED_TO_START"
                assert step.settlement.cleanup == "VERIFIED"
                assert step.attempts[0].supervisor is None
                assert step.settlement.observed_returncode is None
                assert step.artifacts == ()
                assert report.read_text() == "prior report\n"
            else:
                assert detail.outcome.value == (
                    "SUCCESS" if returncode == 0 else "ATTENTION_REQUIRED"
                )
                assert step.settlement.observed_returncode == returncode
                (artifact,) = step.artifacts
                assert artifact.status == "PRESENT"
                assert report.read_text() == f"report {returncode}\n"
        original = runtime.runs.get("known-launch-refusal-1")
        assert original.outcome.value == "ATTENTION_REQUIRED"
        assert original.operations[0].evidence.plan.steps[0].returncode == 127
    finally:
        runtime.shutdown(wait_for_runs=True)


def _script_plan() -> str:
    return """version: 1
execution:
  purpose: verification
steps:
  - id: recovery
    run: "./lifecycle-step.py"
"""


class _RestartLeaseEnvironment:
    def __init__(self, pid: int = 515151) -> None:
        self.alive = True
        self.pid = pid

    def now(self):
        return datetime(2026, 9, 11, tzinfo=UTC)

    def process_id(self) -> int:
        return self.pid

    def process_alive(self, pid: int) -> bool:
        return self.alive and pid == self.pid

    def process_identity(self, pid: int) -> str | None:
        return f"failure-recovery-{pid}" if self.process_alive(pid) else None


def _recover(
    execution: LocalLifecycleExecution,
    environment: _RestartLeaseEnvironment,
    *,
    scoped: bool = False,
) -> tuple[
    LocalDatabase,
    Journal,
    RepositoryEffectAttemptStore,
    ExecutionCoordinator,
    RepositoryEffectRecovery,
]:
    database = LocalDatabase(execution.database_path)
    journal = Journal(database)
    attempts = RepositoryEffectAttemptStore(database)
    coordinator = ExecutionCoordinator(database, lease_environment=environment)
    recovery = effect_recovery(database, attempts, journal, coordinator, GitService())
    recovery.recover(fleet_run_id=execution.fleet_run_id if scoped else None)
    return database, journal, attempts, coordinator, recovery


def test_restart_after_admission_before_step_terminalizes_once_from_durable_truth(
    tmp_path: Path,
) -> None:
    environment = _RestartLeaseEnvironment()
    execution = prepare_local_lifecycle_execution(
        tmp_path,
        plan_text=_script_plan(),
        script_body="raise AssertionError('must not execute')",
        fleet_run_id="recovery-before-step",
        lease_environment=environment,
    )
    admitted = execution.journal.read_view().required_run_detail(execution.fleet_run_id)
    assert admitted.run.status is FleetRunStatus.QUEUED

    environment.alive = False
    _database, journal, attempts, coordinator, recovery = _recover(execution, environment)
    recovered = journal.read_view().required_run_detail(execution.fleet_run_id)
    revision = journal.read_view().revision

    assert recovered.run.status is FleetRunStatus.FAILED
    assert recovered.run.failure is not None
    assert recovered.run.failure.code == "RUN_INTERRUPTED_BY_RESTART"
    assert recovered.operations == ()
    assert attempts.all() == []
    assert coordinator.active_lease() is None
    tape = project_game_tape(recovered)
    assert tape.status is GameTapeStatus.INTERRUPTED
    reconciliation = [
        event
        for event in recovered.lifecycle_events
        if isinstance(
            event,
            (ReconciliationRequiredEvent, ReconciliationStartedEvent, ReconciliationCompletedEvent),
        )
    ]
    assert [type(event) for event in reconciliation] == [
        ReconciliationRequiredEvent,
        ReconciliationStartedEvent,
        ReconciliationCompletedEvent,
    ]
    assert [event.sequence for event in reconciliation] == sorted(
        event.sequence for event in reconciliation
    )
    tape_types = [event.event_type for event in tape.play_by_play]
    assert GameTapeEventType.RECONCILIATION_REQUIRED in tape_types
    assert GameTapeEventType.RECONCILIATION_STARTED in tape_types
    assert GameTapeEventType.RECONCILIATION_COMPLETED in tape_types

    recovery.recover()
    assert journal.read_view().revision == revision
    assert journal.read_view().required_run_detail(execution.fleet_run_id) == recovered


def test_restart_after_completed_real_operation_before_terminal_publication_reconstructs_complete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environment = _RestartLeaseEnvironment(pid=525252)
    execution = prepare_local_lifecycle_execution(
        tmp_path,
        plan_text=_script_plan(),
        script_body=(
            "from pathlib import Path; "
            "p=Path('execution-count.txt'); "
            "n=int(p.read_text()) if p.exists() else 0; "
            "p.write_text(str(n+1)); print('completed-before-terminal')"
        ),
        fleet_run_id="recovery-after-operation",
        lease_environment=environment,
    )

    def crash_before_terminal(*_args, **_kwargs):
        raise RuntimeError("simulated process loss before terminal publication")

    monkeypatch.setattr(execution.lifecycle, "finish_detail", crash_before_terminal)
    with pytest.raises(RuntimeError, match="before terminal publication"):
        execution.execute()

    live = execution.journal.read_view().required_run_detail(execution.fleet_run_id)
    assert live.run.status is FleetRunStatus.RUNNING
    assert len(live.operations) == 1
    assert live.operations[0].outcome.verdict is Verdict.READY
    assert (execution.repository.path / "execution-count.txt").read_text() == "1"

    environment.alive = False
    _database, journal, attempts, coordinator, recovery = _recover(execution, environment)
    recovered = journal.read_view().required_run_detail(execution.fleet_run_id)
    revision = journal.read_view().revision

    assert recovered.run.status is FleetRunStatus.COMPLETED
    assert len(recovered.operations) == 1
    assert attempts.all() == []
    assert coordinator.active_lease() is None
    assert (execution.repository.path / "execution-count.txt").read_text() == "1"
    assert project_game_tape(recovered).status is GameTapeStatus.PASSED

    recovery.recover()
    assert journal.read_view().revision == revision
    assert (execution.repository.path / "execution-count.txt").read_text() == "1"


@pytest.mark.parametrize("scoped", (False, True), ids=("startup", "worker-exit"))
@pytest.mark.parametrize("effects_settled", (False, True), ids=("before-effect", "after-effect"))
def test_restart_resumes_original_reconciliation_after_run_terminalization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scoped: bool,
    effects_settled: bool,
) -> None:
    environment = _RestartLeaseEnvironment()
    execution = prepare_local_lifecycle_execution(
        tmp_path,
        plan_text=_script_plan(),
        script_body="raise AssertionError('must not execute')",
        lease_environment=environment,
    )
    run_id = execution.fleet_run_id
    session = execution.lifecycle.activate(execution.claim_worker())
    run = execution.lifecycle.begin(session)
    operation_id = repository_attempt_operation_id(run_id, execution.repository.repository_id)
    session.mutate(
        partial(
            execution.attempts.begin_fleet_in,
            repository=execution.repository.path,
            capability=run.capability,
            target=execution.target,
            fleet_run_id=run_id,
            operation_id=operation_id,
            baseline=GitService().fingerprint(execution.repository.path),
            effect_boundary=EffectBoundaryKind.EXTERNAL,
        )
    )
    environment.alive = False

    def interrupt(*_args: object, **_kwargs: object) -> Never:
        raise ExecutionBusy("simulated interruption before reconciliation completed")

    record = Journal.record_reconciliation_lifecycle_in

    def interrupt_completion(
        self: Journal,
        connection: Connection,
        fleet_run_id: str,
        event_type: FleetRunEventType,
        *,
        operation_ids: tuple[str, ...] = (),
        reason: str | None = None,
    ) -> FleetRunState:
        if event_type is FleetRunEventType.RECONCILIATION_COMPLETED:
            interrupt()
        return record(
            self, connection, fleet_run_id, event_type, operation_ids=operation_ids, reason=reason
        )

    with monkeypatch.context() as first_restart:
        if effects_settled:
            first_restart.setattr(
                Journal, "record_reconciliation_lifecycle_in", interrupt_completion
            )
        else:
            first_restart.setattr(RepositoryEffectAttemptStore, "retire_unstarted_in", interrupt)
        _database, journal, attempts, _coordinator, _recovery = _recover(execution, environment)

    interrupted = journal.read_view().required_run_detail(run_id)
    assert interrupted.run.status is FleetRunStatus.FAILED
    assert [attempt.operation_id for attempt in attempts.all()] == (
        [] if effects_settled else [operation_id]
    )
    assert isinstance(interrupted.lifecycle_events[-2], ReconciliationStartedEvent)
    assert interrupted.lifecycle_events[-1].event_type is FleetRunEventType.RUN_FAILED
    required = next(
        event
        for event in interrupted.lifecycle_events
        if isinstance(event, ReconciliationRequiredEvent)
    )
    assert required.operation_ids == (operation_id,)

    _database, journal, attempts, _coordinator, recovery = _recover(
        execution, environment, scoped=scoped
    )
    recovered = journal.read_view().required_run_detail(run_id)
    assert recovered.run == interrupted.run
    assert recovered.operations == ()
    assert attempts.all() == []
    assert recovered.lifecycle_events[:-1] == interrupted.lifecycle_events
    assert isinstance(recovered.lifecycle_events[-1], ReconciliationCompletedEvent)

    revision = journal.read_view().revision
    recovery.recover(fleet_run_id=run_id)
    recovery.recover()
    assert journal.read_view().revision == revision


def test_interrupted_parent_can_only_continue_as_fresh_rerun_with_explicit_lineage(
    tmp_path: Path,
) -> None:
    environment = _RestartLeaseEnvironment(pid=535353)
    parent = prepare_local_lifecycle_execution(
        tmp_path,
        plan_text=_script_plan(),
        script_body="raise AssertionError('parent must not execute')",
        fleet_run_id="recovery-rerun-parent",
        lease_environment=environment,
    )
    session = parent.lifecycle.activate(parent.claim_worker())
    parent.lifecycle.begin(session)
    environment.alive = False
    _database, journal, _attempts, _coordinator, _recovery_service = _recover(parent, environment)
    parent_detail = journal.read_view().required_run_detail(parent.fleet_run_id)
    assert parent_detail.run.status is FleetRunStatus.FAILED

    child = prepare_local_lifecycle_execution(
        tmp_path,
        plan_text=_script_plan(),
        script_body="print('fresh-rerun-after-restart')",
        fleet_run_id="recovery-rerun-child",
        rerun_from_run_id=parent.fleet_run_id,
    )
    child_detail = child.execute()

    assert child_detail.run.status is FleetRunStatus.COMPLETED
    assert child_detail.execution.rerun_from_run_id == parent.fleet_run_id
    assert child_detail.run.fleet_run_id != parent_detail.run.fleet_run_id
    assert child_detail.operations[0].outcome.verdict is Verdict.READY
    assert project_game_tape(child.reconstructed_detail()).status is GameTapeStatus.PASSED
