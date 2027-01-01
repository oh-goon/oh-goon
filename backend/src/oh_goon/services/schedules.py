from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from oh_goon.core.errors import (
    InvalidRequest,
    RuntimeSafetyBlocked,
    RuntimeSafetyStale,
    ScheduleDefinitionStale,
    ScheduleExecutionActive,
    ScheduleExecutionStale,
    ScheduleNotFound,
    StateConflict,
)
from oh_goon.core.models.goon_plan_source import SharedPlanSource
from oh_goon.core.models.schedule import (
    ScheduleCatalog,
    ScheduleCreate,
    ScheduleDefinition,
    ScheduleDeleteRequest,
    ScheduleOccurrence,
    ScheduleOccurrenceRepositoryPage,
    ScheduleReplace,
    ScheduleStatus,
)
from oh_goon.core.models.schedule_execution import FailedScheduleRun, ScheduleRunRecord
from oh_goon.core.models.writable_schedule import WritableScheduleTask, writable_schedule_run_id
from oh_goon.core.product_identity import new_schedule_run_id
from oh_goon.core.vocabulary import (
    CommandSafety,
    ScheduleExecutionStatus,
    ScheduleOccurrenceFilter,
    ScheduleRepositoryRunStatus,
    ScheduleState,
)
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.schedule_definitions import ScheduleDefinitionStore
from oh_goon.runtime.schedule_executions import ScheduleExecutionStore
from oh_goon.services.runtime_safety import RuntimeSafetyService
from oh_goon.services.schedule_admission import ScheduleAdmissionPlanner, next_writable_task_index
from oh_goon.services.schedule_execution import ScheduleExecutionEngine
from oh_goon.services.schedule_task_documents import ApprovedTaskDocumentError
from oh_goon.services.schedule_timing import schedule_timing_decision
from oh_goon.services.schedule_writable_rounds import WritableScheduleRounds

if TYPE_CHECKING:
    from oh_goon.services.fleet_plans import FleetPlanService
    from oh_goon.services.shared_plans import SharedPlanService


class ScheduleService:
    def __init__(
        self,
        database: LocalDatabase,
        definitions: ScheduleDefinitionStore,
        executions: ScheduleExecutionStore,
        engine: ScheduleExecutionEngine,
        admission: ScheduleAdmissionPlanner,
        runtime_safety: RuntimeSafetyService,
        *,
        writable_rounds: WritableScheduleRounds | None = None,
    ) -> None:
        self._database = database
        self._definitions = definitions
        self._executions = executions
        self._engine = engine
        self._admission = admission
        self._runtime_safety = runtime_safety
        self._writable_rounds = writable_rounds

    def catalog(self) -> ScheduleCatalog:
        with self._database.transaction() as c:
            statuses = [self._status_in(c, d) for d in self._definitions.definitions_in(c)]
        return ScheduleCatalog(schedules=tuple(statuses))

    def status(self, schedule_id: str) -> ScheduleStatus:
        with self._database.transaction() as c:
            return self._status_in(c, self._definitions.get_in(c, schedule_id))

    def stop_future(
        self,
        schedule_id: str,
        *,
        expected_generation_id: str,
        expected_record_version: int,
        delete: bool,
        plans: FleetPlanService,
        shared_plan: SharedPlanService,
    ) -> ScheduleDefinition | None:
        """Stop automatic triggers without altering admitted Runs or their history."""
        cut = self._runtime_safety.admit_effect_cut()
        status = self.status(schedule_id)
        current = status.definition
        if (current.generation_id, current.record_version) != (
            expected_generation_id,
            expected_record_version,
        ):
            raise ScheduleDefinitionStale("Refresh the Schedule before changing it")
        if any(run.schedule_id == schedule_id for run in cut.active_schedules):
            raise ScheduleExecutionActive("An occurrence is still active")
        latest = status.latest_occurrence
        if latest and (
            latest.status
            in {ScheduleExecutionStatus.CANCELLED, ScheduleExecutionStatus.ATTENTION_REQUIRED}
            or latest.cancelled
            or latest.attention_count
            or latest.attention_required
        ):
            raise ScheduleExecutionStale("Inspect the cancelled or unresolved occurrence")
        self._runtime_safety.require_repository_effects_allowed(
            cut, safety=CommandSafety.ENVIRONMENT_MUTATION, repository_ids=current.repository_ids
        )
        source = current.target.source
        if isinstance(source, SharedPlanSource):
            shared_plan.read(source.plan_key, expected_revision=source.sha256)
        plans.repository_instance_ids_for_target(
            current.target,
            repository_ids=set(current.repository_ids),
            expected_repository_instance_ids=current.repository_instance_ids,
        )
        # The definition version alone cannot detect an intervening occurrence.
        if delete:
            self._definitions.delete(
                schedule_id,
                ScheduleDeleteRequest(
                    generation_id=expected_generation_id, record_version=expected_record_version
                ),
                expected_durable_revision=cut.durable_revision,
            )
            return None
        if current.state is not ScheduleState.ACTIVE:
            raise StateConflict("Only active Schedules can be paused")
        return self._definitions.replace(
            schedule_id,
            ScheduleReplace(
                generation_id=expected_generation_id,
                record_version=expected_record_version,
                name=current.name,
                target=current.target,
                repository_ids=current.repository_ids,
                repository_instance_ids=current.repository_instance_ids,
                interval_minutes=current.interval_minutes,
                state=ScheduleState.PAUSED,
            ),
            expected_durable_revision=cut.durable_revision,
        )

    def definition(self, schedule_id: str) -> ScheduleDefinition:
        return self._definitions.get(schedule_id)

    def create_prepared(self, schedule_id: str, request: ScheduleCreate) -> ScheduleDefinition:
        """Persist a Schedule whose execution target was prepared by an execution-entry owner."""
        return self._definitions.create(schedule_id, request)

    def create_writable_rounds(
        self,
        schedule_id: str,
        *,
        seed_advance_id: str,
        tasks: tuple[WritableScheduleTask, ...],
        interval_minutes: int,
        name: str | None = None,
    ) -> ScheduleDefinition:
        if self._writable_rounds is None:
            raise InvalidRequest("Writable Schedule creation requires its selected native runtime")
        return self._writable_rounds.create(
            schedule_id,
            seed_advance_id=seed_advance_id,
            tasks=tasks,
            interval_minutes=interval_minutes,
            name=name,
        )

    def bind_approved_task_document(
        self, schedule_id: str, *, expected_generation_id: str, path: Path
    ) -> ScheduleDefinition:
        if self._writable_rounds is None:
            raise InvalidRequest(
                "Approved task docs require the selected writable Schedule runtime"
            )
        return self._writable_rounds.bind_approved_task_document(
            schedule_id, expected_generation_id=expected_generation_id, path=path
        )

    def replace_preserving_authority(
        self, schedule_id: str, request: ScheduleReplace
    ) -> ScheduleDefinition:
        """Update Schedule metadata/timing without accepting a new execution authority."""
        current = self.definition(schedule_id)
        if (
            request.repository_ids != current.repository_ids
            or request.repository_instance_ids != current.repository_instance_ids
            or request.target != current.target
        ):
            raise InvalidRequest(
                "Schedule updates cannot replace repository instance or Plan target authority; "
                "use FleetPlanService to resolve and freeze a new execution target"
            )
        return self._definitions.replace(schedule_id, request)

    def replace_prepared(self, schedule_id: str, request: ScheduleReplace) -> ScheduleDefinition:
        """Persist a replacement whose target was prepared by FleetPlanService."""
        return self._definitions.replace(schedule_id, request)

    def delete(self, schedule_id: str, request: ScheduleDeleteRequest) -> None:
        self._definitions.delete(schedule_id, request)

    def start(
        self,
        schedule_id: str,
        schedule_run_id: str,
        *,
        expected_generation_id: str,
        expected_record_version: int,
    ) -> ScheduleOccurrence:
        existing = self._executions.find(schedule_run_id)
        if existing is not None:
            return _public_occurrence(
                _require_matching_schedule_authority(
                    existing,
                    schedule_id,
                    expected_generation_id=expected_generation_id,
                    expected_record_version=expected_record_version,
                )
            )
        plan = self._admission.plan(schedule_id)
        _require_expected_schedule_authority(
            plan.intent.definition_generation_id,
            plan.intent.definition_record_version,
            expected_generation_id=expected_generation_id,
            expected_record_version=expected_record_version,
        )
        try:
            return _public_occurrence(self._engine.start(plan, schedule_run_id=schedule_run_id))
        except ScheduleExecutionActive:
            existing = self._executions.find(schedule_run_id)
            if existing is not None:
                return _public_occurrence(
                    _require_matching_schedule_authority(
                        existing,
                        schedule_id,
                        expected_generation_id=expected_generation_id,
                        expected_record_version=expected_record_version,
                    )
                )
            raise

    def occurrence_repositories(
        self,
        schedule_id: str,
        schedule_run_id: str,
        *,
        status: ScheduleOccurrenceFilter = ScheduleOccurrenceFilter.ALL,
        offset: int = 0,
        limit: int = 50,
    ) -> ScheduleOccurrenceRepositoryPage:
        if offset < 0:
            raise InvalidRequest("Schedule occurrence offset must be zero or greater")
        if limit < 1 or limit > 100:
            raise InvalidRequest("Schedule occurrence limit must be between 1 and 100")
        execution = _require_matching_schedule_identity(
            self._executions.get(schedule_run_id), schedule_id
        )
        rows = execution.repository_runs
        if status is not ScheduleOccurrenceFilter.ALL:
            rows = tuple(item for item in rows if item.status.value == status.value)
        return ScheduleOccurrenceRepositoryPage(
            schedule_run_id=schedule_run_id,
            schedule_id=schedule_id,
            total=len(rows),
            offset=offset,
            limit=limit,
            items=rows[offset : offset + limit],
        )

    def tick(self) -> None:
        allowed = self._runtime_safety.effects_allowed()
        self._engine.advance_all(allow_effect_admission=allowed)
        if not allowed:
            return
        document_failure = None
        for candidate in self._definitions.definitions():
            try:
                scheduled = self._admission.plan_scheduled(candidate.schedule_id)
            except ApprovedTaskDocumentError as exc:
                document_failure = document_failure or exc
                continue
            except (
                ScheduleNotFound,
                ScheduleDefinitionStale,
                RuntimeSafetyBlocked,
                RuntimeSafetyStale,
            ):
                continue
            if scheduled is None:
                continue
            plan, _ = scheduled
            writable = plan.intent.writable_round
            occurrence_id = (
                new_schedule_run_id()
                if writable is None
                else writable_schedule_run_id(
                    plan.intent.definition_generation_id, writable.task_index
                )
            )
            try:
                self._engine.start(plan, schedule_run_id=occurrence_id)
            except (
                ScheduleExecutionActive,
                ScheduleExecutionStale,
                RuntimeSafetyBlocked,
                RuntimeSafetyStale,
            ):
                continue
        if document_failure is not None:
            raise document_failure

    def _status_in(self, c: sqlite3.Connection, definition: ScheduleDefinition) -> ScheduleStatus:
        policy = self._definitions.writable_policy_in(c, definition.generation_id)
        latest = (
            self._executions.latest_for_schedule_in(c, definition.schedule_id)
            if policy is None
            else self._executions.latest_writable_for_generation_in(
                c, definition.schedule_id, definition.generation_id
            )
        )
        decision = schedule_timing_decision(definition, latest)
        active = latest is not None and not latest.status.terminal
        ready = True
        if policy is not None:
            index = next_writable_task_index(latest, definition.generation_id)
            ready = (
                index is not None
                and self._definitions.writable_task_in(c, definition.generation_id, policy, index)
                is not None
            )
        return ScheduleStatus(
            definition=definition,
            latest_occurrence=_public_occurrence(latest) if latest else None,
            next_run_at=decision.due_at if ready else None,
            missing_expected_occurrence_at=decision.due_at
            if ready and decision.due and not active
            else None,
        )


def _public_occurrence(execution: ScheduleRunRecord) -> ScheduleOccurrence:
    counts = {state: 0 for state in ScheduleRepositoryRunStatus}
    for item in execution.repository_runs:
        counts[item.status] += 1
    return ScheduleOccurrence(
        schedule_run_id=execution.schedule_run_id,
        schedule_id=execution.schedule_id,
        expected=len(execution.repository_runs),
        successful=counts[ScheduleRepositoryRunStatus.SUCCESSFUL],
        failed=counts[ScheduleRepositoryRunStatus.FAILED],
        attention_required=counts[ScheduleRepositoryRunStatus.ATTENTION_REQUIRED],
        cancelled=counts[ScheduleRepositoryRunStatus.CANCELLED],
        running=counts[ScheduleRepositoryRunStatus.RUNNING],
        pending=counts[ScheduleRepositoryRunStatus.PENDING],
        not_started=counts[ScheduleRepositoryRunStatus.NOT_STARTED],
        status=execution.status,
        started_at=execution.started_at,
        finished_at=getattr(execution, "finished_at", None),
        attention_count=execution.attention_count,
        failure=execution.failure if isinstance(execution, FailedScheduleRun) else None,
    )


def _require_matching_schedule_identity(
    execution: ScheduleRunRecord, schedule_id: str
) -> ScheduleRunRecord:
    if execution.schedule_id != schedule_id:
        raise StateConflict(
            f"Schedule run identity {execution.schedule_run_id} is already bound to another Schedule"
        )
    return execution


def _require_matching_schedule_authority(
    execution: ScheduleRunRecord,
    schedule_id: str,
    *,
    expected_generation_id: str,
    expected_record_version: int,
) -> ScheduleRunRecord:
    _require_matching_schedule_identity(execution, schedule_id)
    _require_expected_schedule_authority(
        execution.intent.definition_generation_id,
        execution.intent.definition_record_version,
        expected_generation_id=expected_generation_id,
        expected_record_version=expected_record_version,
    )
    return execution


def _require_expected_schedule_authority(
    actual_generation_id: str,
    actual_record_version: int,
    *,
    expected_generation_id: str,
    expected_record_version: int,
) -> None:
    if (actual_generation_id, actual_record_version) != (
        expected_generation_id,
        expected_record_version,
    ):
        raise StateConflict("Schedule definition changed since this occurrence command was created")
