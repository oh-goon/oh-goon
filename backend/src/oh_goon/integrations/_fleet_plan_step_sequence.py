from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.game_tape_pi_session import is_private_pi_step
from oh_goon.core.models.agent_review import AgentReviewRecord
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan import ResolvedPlanStep, StepFailurePolicy
from oh_goon.core.models.fleet_plan_evidence import (
    CompletedPlanStepExecution,
    FailedPlanStepExecution,
    FailedPlanStepTeardownEvidence,
    PlanArtifactEvidence,
    PlanRetainedStreamOutputEvidence,
    PlanStepAttemptEvidence,
    PlanStepExecution,
    PublishedPlanOutputEvidence,
)
from oh_goon.core.ports.step_output import StepOutputObserver
from oh_goon.core.time import utc_now
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.integrations._fleet_plan_step_dataflow import (
    bind_step_outputs,
    condition_skip_reason,
)
from oh_goon.integrations._fleet_plan_step_evidence import cancellation_evidence, step_evidence
from oh_goon.integrations._fleet_plan_step_outcome import (
    StepOutcome,
    failure_policy,
    is_finalizer,
    output_contract_failure,
    process_boundary_settled,
    skipped_after_failure,
    step_succeeded,
)
from oh_goon.integrations._fleet_plan_step_retry import (
    RetryExecutionResult,
    execute_direct_with_retries,
    execute_strict_with_retries,
)
from oh_goon.integrations.fleet_plan_attempt_evidence import StepObservation, step_state_id
from oh_goon.integrations.fleet_plan_run import PreparedPlanRun
from oh_goon.integrations.fleet_plan_secret_redaction import redact_host_secrets
from oh_goon.integrations.fleet_plan_step_execution import StepRuntime
from oh_goon.integrations.fleet_plan_step_publication import (
    DirectArtifactRetention,
    collect_direct_artifacts,
    collect_strict_artifacts,
)

MAX_TRANSIENT_STEP_OUTPUT = 20_000


@dataclass(frozen=True, slots=True)
class _StepRecord:
    outcome: StepOutcome
    started_at: datetime
    finished_at: datetime
    before: StepObservation
    after: StepObservation
    attempts: tuple[PlanStepAttemptEvidence, ...]
    outputs: dict[str, str]
    output_evidence: tuple[PublishedPlanOutputEvidence, ...]
    evidence_repository: Path | None


RetryExecutor = Callable[[ResolvedPlanStep, StepObservation, int], RetryExecutionResult]


class FleetPlanStepSequence:
    """Own ordered step state after direct/strict physical execution is selected."""

    def __init__(
        self,
        repository: Path,
        runtime: StepRuntime,
        output_observer: StepOutputObserver | None = None,
        *,
        direct_artifact_retention: Mapping[str, DirectArtifactRetention] | None = None,
    ) -> None:
        self._repository = repository
        self._runtime = runtime
        self._output_observer = output_observer
        self._direct_artifact_retention = direct_artifact_retention or {}
        self._results: list[PlanStepExecution] = []
        self._stdout: list[str] = []
        self._stderr: list[str] = []
        self._published: dict[str, dict[str, str]] = {}
        self._halt_normal = False
        self._halt_all = False
        self._halt_all_reason = "Prior strict attempt teardown failed; execution stopped"

    @property
    def results(self) -> tuple[PlanStepExecution, ...]:
        return tuple(self._results)

    @property
    def stdout(self) -> str:
        return "\n".join(self._stdout)

    @property
    def stderr(self) -> str:
        return "\n".join(self._stderr)

    def run_direct(self, step: ResolvedPlanStep, *, imported_reason: str | None = None) -> None:
        source = self._runtime.project_workspaces.get(step.step_id, self._repository)
        try:
            record = self._run(
                step,
                source=source,
                imported_reason=imported_reason,
                execute_retries=lambda bound, before, step_order: execute_direct_with_retries(
                    source,
                    bound,
                    step,
                    self._runtime,
                    before,
                    self._output_observer,
                    step_order=step_order,
                ),
            )
            try:
                if self._runtime.observe_application is not None:
                    self._runtime.observe_application(source)
                artifacts = self._direct_artifacts(step, record)
            except (FleetPlanInvalid, OSError) as error:
                detail = "\n".join((str(error), *getattr(error, "__notes__", ())))
                failure = FleetPlanInvalid(detail)
                outcome = (
                    output_contract_failure(step, failure, record.outcome.argv, base=record.outcome)
                    if step_succeeded(step, record.outcome)
                    else replace(
                        record.outcome,
                        stderr=(record.outcome.stderr.rstrip() + "\n" + detail).lstrip("\n"),
                    )
                )
                record = replace(record, outcome=outcome, outputs={}, output_evidence=())
                artifacts = ()
        except OperationCancelledError as error:
            self._record_cancelled_lifecycle(step, error)
            raise
        self._record(step, record, host_environment=None, artifacts=artifacts)
        self._record_terminal_lifecycle(step)

    def run_strict(self, prepared_run: PreparedPlanRun, step: ResolvedPlanStep) -> None:
        imported_reason = prepared_run.template_import_skip_reason(step.step_id)
        halted_before_source = self._halt_all or (self._halt_normal and not is_finalizer(step))
        try:
            source = (
                prepared_run.base_workspace
                if imported_reason or halted_before_source
                else prepared_run.source_for(step)
            )
            try:
                record = self._run(
                    step,
                    source=source,
                    imported_reason=imported_reason,
                    execute_retries=lambda bound, before, step_order: execute_strict_with_retries(
                        self._repository,
                        bound,
                        step,
                        prepared_run,
                        self._runtime,
                        before,
                        self._output_observer,
                        step_order=step_order,
                    ),
                )
            except OperationCancelledError as error:
                self._record_cancelled_lifecycle(step, error)
                raise
            try:
                artifacts = self._strict_artifacts(step, record, prepared_run)
            except FleetPlanInvalid as exc:
                prepared_run.discard_publications(step)
                record = replace(
                    record,
                    outcome=output_contract_failure(
                        step, exc, record.outcome.argv, base=record.outcome
                    ),
                    outputs={},
                    output_evidence=(),
                )
                artifacts = ()
            self._record(
                step,
                record,
                host_environment=prepared_run.host_environment,
                artifacts=artifacts,
            )
        finally:
            teardown = prepared_run.release_step(step)
        self._results[-1] = self._results[-1].model_copy(update={"teardown": teardown})
        if isinstance(teardown, FailedPlanStepTeardownEvidence):
            self._halt_all = True
            self._halt_all_reason = "Prior strict attempt teardown failed; execution stopped"
        self._record_output_lifecycle(step, record)
        self._record_terminal_lifecycle(step)

    def _record_output_lifecycle(self, step: ResolvedPlanStep, record: _StepRecord) -> None:
        observer = self._runtime.lifecycle_observer
        if observer is None or record.outcome.physical_execution_id is None or not record.attempts:
            return
        attempt_number = len(record.attempts)
        physical_execution_id = record.outcome.physical_execution_id
        if record.output_evidence:
            observer(
                step.step_id,
                len(self._results),
                "OUTPUT_FINALIZED",
                output_count=len(record.output_evidence),
                attempt_number=attempt_number,
                physical_execution_id=physical_execution_id,
            )
        elif record.outcome.returncode != 0:
            observer(
                step.step_id,
                len(self._results),
                "OUTPUT_ABANDONED",
                attempt_number=attempt_number,
                physical_execution_id=physical_execution_id,
            )

    def _record_cancelled_lifecycle(
        self, step: ResolvedPlanStep, error: OperationCancelledError
    ) -> None:
        observer = self._runtime.lifecycle_observer
        if observer is not None:
            observer(
                step.step_id,
                len(self._results) + 1,
                "STEP_CANCELLED",
                cancellation=cancellation_evidence(step, error),
            )

    def _record_terminal_lifecycle(self, step: ResolvedPlanStep) -> None:
        observer = self._runtime.lifecycle_observer
        if observer is None:
            return
        execution = self._results[-1]
        step_order = len(self._results)
        if isinstance(execution, CompletedPlanStepExecution):
            review_record = next(
                (
                    item.record
                    for item in execution.observations
                    if isinstance(item, AgentReviewObservation)
                    and isinstance(item.record, AgentReviewRecord)
                ),
                None,
            )
            observer(
                step.step_id,
                step_order,
                "STEP_SUCCEEDED",
                returncode=execution.returncode,
                review_record=None if is_private_pi_step(step) else review_record,
            )
        elif isinstance(execution, FailedPlanStepExecution):
            observer(step.step_id, step_order, "STEP_FAILED", returncode=execution.returncode)
        else:
            observer(step.step_id, step_order, "STEP_SKIPPED")

    def _run(
        self,
        step: ResolvedPlanStep,
        *,
        source: Path,
        imported_reason: str | None,
        execute_retries: RetryExecutor,
    ) -> _StepRecord:
        started_at = utc_now()
        observer = self._runtime.lifecycle_observer
        step_order = len(self._results) + 1
        if observer is not None:
            observer(step.step_id, step_order, "STEP_REACHED")
        before = self._runtime.observe_workspace(source)
        halted = self._halted(step, before)
        if halted is not None:
            outcome, after = halted
            return _StepRecord(outcome, started_at, utc_now(), before, after, (), {}, (), None)

        skip_reason = imported_reason or condition_skip_reason(source, step, tuple(self._results))
        if skip_reason is not None:
            return _StepRecord(
                StepOutcome(argv=(), returncode=0, skipped=True, stdout=skip_reason),
                started_at,
                utc_now(),
                before,
                before,
                (),
                {},
                (),
                None,
            )

        try:
            bound_step = bind_step_outputs(step, self._published)
        except FleetPlanInvalid as exc:
            return _StepRecord(
                output_contract_failure(step, exc, ()),
                started_at,
                utc_now(),
                before,
                before,
                (),
                {},
                (),
                None,
            )

        if observer is not None:
            observer(step.step_id, step_order, "STEP_STARTED")
        retry = execute_retries(bound_step, before, step_order)
        return _StepRecord(
            outcome=retry.outcome,
            started_at=started_at,
            finished_at=utc_now(),
            before=before,
            after=retry.after,
            attempts=retry.attempts,
            outputs=retry.outputs,
            output_evidence=retry.output_evidence,
            evidence_repository=retry.evidence_repository,
        )

    def _halted(
        self, step: ResolvedPlanStep, before: StepObservation
    ) -> tuple[StepOutcome, StepObservation] | None:
        if self._halt_all:
            return (
                StepOutcome(
                    argv=(),
                    returncode=0,
                    skipped=True,
                    stdout=self._halt_all_reason,
                ),
                before,
            )
        if self._halt_normal and not is_finalizer(step):
            return skipped_after_failure(step), before
        return None

    def _direct_artifacts(
        self, step: ResolvedPlanStep, record: _StepRecord
    ) -> tuple[PlanArtifactEvidence, ...]:
        if (
            record.evidence_repository is None
            or record.outcome.skipped
            or record.outcome.completion == "not_started"
            or process_boundary_settled(record.outcome) is not True
        ):
            return ()
        return collect_direct_artifacts(
            record.evidence_repository,
            step.artifacts,
            retention=self._direct_artifact_retention.get(step.step_id),
        )

    def _strict_artifacts(
        self,
        step: ResolvedPlanStep,
        record: _StepRecord,
        prepared_run: PreparedPlanRun,
    ) -> tuple[PlanArtifactEvidence, ...]:
        if (
            record.evidence_repository is None
            or record.outcome.skipped
            or process_boundary_settled(record.outcome) is not True
        ):
            return ()
        return collect_strict_artifacts(record.evidence_repository, step.artifacts, prepared_run)

    def _record(
        self,
        step: ResolvedPlanStep,
        record: _StepRecord,
        *,
        host_environment: Mapping[str, str] | None,
        artifacts: tuple[PlanArtifactEvidence, ...],
    ) -> None:
        outcome = redact_host_secrets(step, record.outcome, host_environment)
        outputs = []
        for output in record.output_evidence:
            retained = output.retained_stream
            if retained is not None:
                # Redact the original captured stream before canonicalizing it,
                # so stripping cannot hide the boundary of a protected value.
                text = outcome.stdout.strip()
                payload = text.encode("utf-8")
                retained = (
                    PlanRetainedStreamOutputEvidence(
                        text=text,
                        sha256=hashlib.sha256(payload).hexdigest(),
                        byte_count=len(payload),
                        source=retained.source,
                        physical_execution_id=retained.physical_execution_id,
                        redacted=retained.redacted or text != retained.text,
                    )
                    if len(payload) <= 2048
                    else None
                )
                output = output.model_copy(update={"retained_stream": retained})
            outputs.append(output)
        if outcome.stdout:
            self._stdout.append(outcome.stdout[:MAX_TRANSIENT_STEP_OUTPUT])
        if outcome.stderr:
            self._stderr.append(outcome.stderr[:MAX_TRANSIENT_STEP_OUTPUT])
        evidence = step_evidence(
            step=step,
            outcome=outcome,
            repository_state_before=step_state_id(record.before),
            repository_state_after=step_state_id(record.after),
            worktree_files_after=(
                record.after.changed_files if record.evidence_repository is not None else ()
            ),
            attempts=record.attempts,
            artifacts=artifacts,
            outputs=tuple(outputs),
            started_at=record.started_at,
            finished_at=record.finished_at,
        )
        self._results.append(evidence)
        if not outcome.skipped and process_boundary_settled(outcome) is not True:
            self._halt_all = True
            self._halt_all_reason = "Prior execution cleanup is unverified; execution stopped"
        if isinstance(evidence, CompletedPlanStepExecution):
            self._published[step.step_id] = record.outputs
        elif (
            isinstance(evidence, FailedPlanStepExecution)
            and failure_policy(step) is StepFailurePolicy.CONTINUE
            and record.outputs
        ):
            # Only the existing direct publication owner can supply validated
            # failed-command diagnostics. Publishing data never changes FAILURE.
            self._published[step.step_id] = record.outputs
        if (
            isinstance(evidence, FailedPlanStepExecution)
            and failure_policy(step) is StepFailurePolicy.STOP
            and not is_finalizer(step)
        ):
            self._halt_normal = True
