from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from oh_goon.core.errors import ExecutionBusy, InvalidRequest
from oh_goon.core.models.branch_advance import branch_round_run_id
from oh_goon.core.models.schedule import ScheduleDefinition, ScheduleOccurrenceRepositoryRun
from oh_goon.core.models.schedule_execution import (
    CompletedScheduleRun,
    ScheduleRunRecord,
    parse_schedule_run,
)
from oh_goon.core.models.writable_schedule import (
    ApprovedTaskBatch,
    ScheduledWritableRound,
    WritableScheduleTask,
    writable_schedule_advance_id,
    writable_schedule_run_id,
)
from oh_goon.core.schedule_transitions import begin_schedule_run, settle_if_complete
from oh_goon.core.time import utc_now
from oh_goon.core.vocabulary import (
    ScheduleExecutionStatus,
    ScheduleRepositoryRunStatus,
    ScheduleState,
)
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
from oh_goon.runtime.execution import ExecutionCoordinator
from oh_goon.runtime.journal import Journal
from oh_goon.runtime.safety import RuntimeSafetyGate
from oh_goon.runtime.schedule_definitions import ScheduleDefinitionStore
from oh_goon.runtime.schedule_executions import ScheduleExecutionStore
from oh_goon.services.invariant_auditor import SystemInvariantAuditor
from oh_goon.services.runtime_safety import RuntimeSafetyService
from oh_goon.services.schedule_admission import (
    ScheduleAdmissionPlan,
    ScheduleAdmissionPlanner,
    next_writable_task_index,
)
from oh_goon.services.schedule_task_documents import bind_task_document
from oh_goon.services.schedule_timing import ScheduleTimingDecision, schedule_timing_decision
from oh_goon.services.schedules import ScheduleService
from tests.factories.schedules import (
    schedule_create,
    schedule_definition,
    schedule_run_record,
    scheduled_fleet_run_intent,
)
from tests.unit.runtime.test_branch_advances import (
    _published_seed,
    _set_schedule_state,
    _writable_policy,
)


def _definition(*, interval: int = 60, created_minutes_ago: int = 120) -> ScheduleDefinition:
    now = utc_now() - timedelta(minutes=created_minutes_ago)
    return schedule_definition(now=now, interval_minutes=interval)


def _completed(
    definition: ScheduleDefinition,
    *,
    started_minutes_ago: int,
    finished_minutes_ago: int,
) -> CompletedScheduleRun:
    finished = utc_now() - timedelta(minutes=finished_minutes_ago)
    started = utc_now() - timedelta(minutes=started_minutes_ago)
    completed = schedule_run_record(
        "schedule-run-timing",
        ScheduleExecutionStatus.COMPLETED,
        definition=definition,
        started_at=started,
        finished_at=finished,
    )
    assert isinstance(completed, CompletedScheduleRun)
    return completed


def test_new_schedule_waits_one_full_interval_from_creation() -> None:
    definition = _definition(interval=60, created_minutes_ago=0)

    before = schedule_timing_decision(
        definition,
        None,
        now=definition.created_at + timedelta(minutes=59),
    )
    assert not before.due
    assert before.due_at == definition.created_at + timedelta(minutes=60)

    due = schedule_timing_decision(
        definition,
        None,
        now=definition.created_at + timedelta(minutes=60),
    )
    assert due.due
    assert due.due_at == definition.created_at + timedelta(minutes=60)


def test_interval_is_anchored_to_terminal_completion_not_start_time() -> None:
    definition = _definition(interval=60)
    latest = _completed(definition, started_minutes_ago=120, finished_minutes_ago=5)

    before = schedule_timing_decision(
        definition,
        latest,
        now=latest.finished_at + timedelta(minutes=59),
    )
    assert not before.due

    due = schedule_timing_decision(
        definition,
        latest,
        now=latest.finished_at + timedelta(minutes=60),
    )
    assert due.due
    assert due.due_at == latest.finished_at + timedelta(minutes=60)


def test_active_execution_is_never_interval_due() -> None:
    definition = _definition(interval=1)
    active = schedule_run_record(
        "schedule-run-active",
        ScheduleExecutionStatus.RUNNING,
        definition=definition,
        started_at=utc_now() - timedelta(hours=1),
    )

    decision = schedule_timing_decision(definition, active, now=utc_now())

    assert not decision.due
    assert decision.due_at is None


@pytest.mark.parametrize("has_terminal", (False, True))
def test_paused_schedule_is_not_due_even_after_its_interval(
    has_terminal: bool,
) -> None:
    definition = _definition(interval=1)
    latest = (
        _completed(definition, started_minutes_ago=120, finished_minutes_ago=60)
        if has_terminal
        else None
    )
    baseline = definition.created_at if latest is None else latest.finished_at
    now = baseline + timedelta(days=1)
    assert schedule_timing_decision(definition, latest, now=now).due

    paused = definition.model_copy(update={"state": ScheduleState.PAUSED})
    decision = schedule_timing_decision(paused, latest, now=now)

    assert not decision.due
    assert decision.due_at is None


@pytest.mark.parametrize("has_terminal", (False, True))
def test_missed_intervals_keep_the_original_due_anchor(has_terminal: bool) -> None:
    definition = _definition(interval=60)
    latest = (
        _completed(definition, started_minutes_ago=120, finished_minutes_ago=60)
        if has_terminal
        else None
    )
    baseline = definition.created_at if latest is None else latest.finished_at
    due_at = baseline + timedelta(minutes=definition.interval_minutes)

    decision = schedule_timing_decision(definition, latest, now=due_at + timedelta(days=7))

    assert decision.due
    assert decision.due_at == due_at


def test_next_writable_index_requires_a_successful_predecessor() -> None:
    definition = _definition(interval=2)
    generation = definition.generation_id
    tasks = (
        WritableScheduleTask(task_id="z-first", prompt="Inspect the first change."),
        WritableScheduleTask(task_id="a-second", prompt="Inspect the second change."),
    )
    seed = ScheduledWritableRound(
        task_index=0,
        task=tasks[0],
        advance_id="published-seed",
        native_selection_id="selected-runtime",
    )

    def observed(selected: ScheduledWritableRound, success: bool) -> ScheduleRunRecord:
        now = utc_now()
        row = ScheduleOccurrenceRepositoryRun(
            repository_id=definition.repository_ids[0],
            fleet_run_id=branch_round_run_id(selected.advance_id),
            status=ScheduleRepositoryRunStatus.SUCCESSFUL
            if success
            else ScheduleRepositoryRunStatus.CANCELLED,
        )
        return parse_schedule_run(
            {
                "schedule_run_id": writable_schedule_run_id(generation, selected.task_index),
                "schedule_id": definition.schedule_id,
                "intent": scheduled_fleet_run_intent(definition).model_copy(
                    update={"writable_round": selected}
                ),
                "repository_runs": (row,),
                "status": ScheduleExecutionStatus.COMPLETED
                if success
                else ScheduleExecutionStatus.CANCELLED,
                "started_at": now,
                "finished_at": now,
            }
        )

    assert next_writable_task_index(None, generation) == 0
    assert next_writable_task_index(observed(seed, True), generation) == 1
    successor = ScheduledWritableRound(
        task_index=1,
        task=tasks[1],
        predecessor_run_id=branch_round_run_id(seed.advance_id),
        advance_id=writable_schedule_advance_id(writable_schedule_run_id(generation, 1)),
        native_selection_id="selected-runtime",
    )
    assert next_writable_task_index(observed(successor, True), generation) == 2
    assert next_writable_task_index(observed(seed, False), generation) is None


def _planner(database: LocalDatabase) -> ScheduleAdmissionPlanner:
    executions = ScheduleExecutionStore(database)
    auditor = SystemInvariantAuditor(
        database,
        Journal(database),
        ExecutionCoordinator(database),
        RepositoryEffectAttemptStore(database),
        executions,
    )
    return ScheduleAdmissionPlanner(
        database,
        ScheduleDefinitionStore(database),
        executions,
        auditor,
        RuntimeSafetyService(auditor, RuntimeSafetyGate()),
    )


def test_writable_refill_freezes_order_on_one_tick_and_selects_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = LocalDatabase(tmp_path / "state.sqlite")
    seed = _published_seed(database, tmp_path)
    policy = _writable_policy(seed)
    policy = policy.model_copy(update={"tasks": policy.tasks[:1]})
    definitions = ScheduleDefinitionStore(database)
    definition = definitions.create(
        "writable", schedule_create(repository_ids=(seed.repository_id,)), writable_policy=policy
    )
    selected = definition.schedule_id
    generation = definition.generation_id
    publication = tmp_path / "approved.json"
    definitions.bind_approved_task_document(
        selected,
        expected_generation_id=generation,
        document=bind_task_document(publication, protected_roots=()),
    )
    now = definition.created_at + timedelta(days=1)
    monkeypatch.setattr("oh_goon.services.schedule_timing.utc_now", lambda: now)
    planner = _planner(database)
    with pytest.raises(InvalidRequest):
        planner.plan(selected)
    first = planner.plan_scheduled(selected)
    assert first is not None
    initial = first[0]
    assert initial.intent.writable_round and initial.intent.writable_round.task == policy.tasks[0]
    # Supply a completed predecessor as scheduler evidence. This fixture runs no Agent.
    executions = ScheduleExecutionStore(database)
    pending = executions.insert(
        begin_schedule_run(
            schedule_run_id=writable_schedule_run_id(generation, 0),
            schedule_id=selected,
            intent=initial.intent,
            started_at=now,
        ),
        expected_durable_revision=initial.durable_revision,
    )
    predecessor = branch_round_run_id(seed.advance_id)
    success = ScheduleOccurrenceRepositoryRun(
        repository_id=seed.repository_id,
        fleet_run_id=predecessor,
        status=ScheduleRepositoryRunStatus.SUCCESSFUL,
    )
    completed = settle_if_complete(
        pending.model_copy(update={"repository_runs": (success,)}), finished_at=now
    )
    executions.compare_and_set(pending, completed)

    approved = (
        WritableScheduleTask(task_id="z", prompt="First approved refill"),
        WritableScheduleTask(task_id="a", prompt="Second approved refill"),
    )
    publication.write_text(ApprovedTaskBatch(tasks=approved).model_dump_json())
    paused = definitions.replace(selected, _set_schedule_state(definition, ScheduleState.PAUSED))
    now += timedelta(days=1)
    reopened = LocalDatabase(database.path)
    after_restart = _planner(reopened)
    unchanged = reopened.durable_revision()
    assert after_restart.plan_scheduled(selected) is None
    assert reopened.durable_revision() == unchanged
    definitions.replace(selected, _set_schedule_state(paused, ScheduleState.ACTIVE))
    assert after_restart.plan_scheduled(selected) is None
    assert executions.find(writable_schedule_run_id(generation, 1)) is None
    publication.write_text("invalid replacement must not override frozen tasks")
    restored = _planner(LocalDatabase(database.path)).plan_scheduled(selected)
    assert restored is not None
    assert restored[0].intent.writable_round == ScheduledWritableRound(
        task=approved[0],
        task_index=1,
        native_selection_id=policy.native_selection_id,
        predecessor_run_id=predecessor,
        advance_id=writable_schedule_advance_id(writable_schedule_run_id(generation, 1)),
    )
    with database.transaction() as connection:
        assert definitions.writable_task_in(connection, generation, policy, 2) == approved[1]
    assert not Journal(database).read_view().run_details()


def _scheduled_admission(
    definition: ScheduleDefinition, *, now: datetime | None = None
) -> SimpleNamespace:
    def plan_scheduled(
        schedule_id: str,
    ) -> tuple[ScheduleAdmissionPlan, ScheduleTimingDecision] | None:
        assert schedule_id == definition.schedule_id
        decision = schedule_timing_decision(
            definition,
            None,
            now=now or definition.created_at + timedelta(minutes=definition.interval_minutes),
        )
        if not decision.due:
            return None
        return (
            ScheduleAdmissionPlan(
                durable_revision=0,
                schedule_id=definition.schedule_id,
                intent=scheduled_fleet_run_intent(definition),
            ),
            decision,
        )

    return SimpleNamespace(plan_scheduled=plan_scheduled)


def test_one_tick_admits_one_occurrence_instead_of_replaying_missed_intervals() -> None:
    definition = _definition(interval=1)
    starts: list[tuple[str, str]] = []

    class Definitions:
        def definitions(self) -> list[ScheduleDefinition]:
            return [definition]

    class Engine:
        def advance_all(self, *, allow_effect_admission: bool) -> None:
            assert allow_effect_admission

        def start(self, admission: ScheduleAdmissionPlan, *, schedule_run_id: str) -> None:
            starts.append((admission.schedule_id, schedule_run_id))
            assert len(starts) == 1, "missed intervals cannot become implicit replay"

    service = ScheduleService(
        SimpleNamespace(),  # type: ignore[arg-type]
        Definitions(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        Engine(),  # type: ignore[arg-type]
        _scheduled_admission(definition, now=definition.created_at + timedelta(days=7)),  # type: ignore[arg-type]
        SimpleNamespace(effects_allowed=lambda: True),  # type: ignore[arg-type]
    )

    service.tick()

    assert len(starts) == 1
    assert starts[0][0] == definition.schedule_id
    assert starts[0][1]


def test_transient_busy_is_visible_to_scheduler_instead_of_silently_swallowed() -> None:
    definition = _definition(interval=1)
    attempts = 0

    class Definitions:
        def definitions(self) -> list[ScheduleDefinition]:
            return [definition]

    class Engine:
        def advance_all(self, **_kwargs: object) -> None:
            return None

        def start(self, *_args: object, **_kwargs: object) -> None:
            nonlocal attempts
            attempts += 1
            raise ExecutionBusy("busy")

    service = ScheduleService(
        SimpleNamespace(),  # type: ignore[arg-type]
        Definitions(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        Engine(),  # type: ignore[arg-type]
        _scheduled_admission(definition),  # type: ignore[arg-type]
        SimpleNamespace(effects_allowed=lambda: True),  # type: ignore[arg-type]
    )

    with pytest.raises(ExecutionBusy, match="busy"):
        service.tick()
    assert attempts == 1
