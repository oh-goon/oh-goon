"""Campaign decisions share the real Journal transaction and verified read cut."""

import hashlib
import json
import multiprocessing
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest

from oh_goon.core.agent_campaign_settlement import regression_feedback_context, regression_recovery
from oh_goon.core.agent_goal_progress import goal_context, measured_progress
from oh_goon.core.agent_provider_failover import provider_switch_for
from oh_goon.core.errors import JournalConflict, JournalCorruption
from oh_goon.core.models.agent_campaign_control import (
    AgentCampaignControlRequest,
    CampaignAction,
)
from oh_goon.core.models.agent_goal import (
    AgentGoalFile,
    AgentGoalIntent,
    AgentGoalPolicy,
    AgentGoalProposal,
    goal_check,
)
from oh_goon.core.models.agent_providers import AgentConnection, AgentProvidersConfig
from oh_goon.core.models.agent_repair import (
    MAX_AGENT_CAMPAIGN_MESSAGE_CHARS,
    TRUNCATED_AGENT_CAMPAIGN_MESSAGE,
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignReadback,
    AgentCampaignRunEvidence,
    AgentCampaignUnstartedSelection,
    AgentRegressionRecovery,
    AgentRepairBudget,
    AgentRepairContext,
    AgentRepairStopReason,
    provider_connection_digest,
)
from oh_goon.core.models.agent_review import AgentAdjudicationRecord, AgentReviewRecord
from oh_goon.core.models.branch_advance import branch_round_run_id, is_branch_round_run_id
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan import ResolvedAgentStep, ResolvedCommandStep, ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_evidence import (
    CompletedPlanStepExecution,
    FailedPlanStepExecution,
    FleetPlanResult,
    PlanEgressEvidence,
    PlanExecutionSupervisorEvidence,
    PlanOutputEvidence,
    PlanRetainedStreamOutputEvidence,
    PlanStepAttemptEvidence,
    PlanStepSettlementEvidence,
    PublishedPlanOutputEvidence,
    SkippedPlanStepExecution,
)
from oh_goon.core.models.fleet_plan_execution_policy import (
    FleetPlanRunLimits,
    MaintenanceExecutionPolicy,
)
from oh_goon.core.models.goon_plan_source import PlanFileSource
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.provider_failure import ProviderFailureEvidence
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.models.target import AgentStepDeliveryReference, FleetPlanTarget
from oh_goon.core.product_identity import repository_id
from oh_goon.core.projections.agent_campaign import project_agent_campaign
from oh_goon.core.time import utc_now
from oh_goon.core.vocabulary import (
    EffectBoundaryKind,
    FleetRunEventType,
    FleetRunTerminalIntent,
    OperationAction,
    Verdict,
)
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
from oh_goon.runtime.execution import ExecutionCoordinator, ExecutionTicket
from oh_goon.runtime.journal import CampaignControlConflict, Journal
from oh_goon.services.fleet_plan_recovery import inspect_recovery
from tests.factories.capabilities import admit_test_run, capability_snapshot
from tests.factories.fleet_plan_targets import (
    structural_execution_identity,
    structural_fleet_plan_target,
)
from tests.factories.journal import (
    admit_run,
    commit_operation,
    start_repository,
    start_run,
    terminalize_run,
)
from tests.factories.operation_reports import make_operation_report
from tests.factories.repository_state import baseline_for
from tests.factories.run_admission import repository_admissions_for


def campaign(
    tmp_path: Path,
    *,
    initial_phase: str = "review",
    failure_driven: bool = False,
    maximum_runs: int = 2,
    write_roots: tuple[str, ...] = ("code.py",),
    recovery_digest: str | None = None,
    provider_routes: tuple[str, ...] = (),
    goal: AgentGoalIntent | None = None,
) -> tuple[Journal, RepositoryIdentity, AgentCampaignIntent]:
    journal = Journal(LocalDatabase(tmp_path / "state.db"))
    repository = RepositoryIdentity(
        repository_id=repository_id(tmp_path / "repo"), name="repo", path=tmp_path / "repo"
    )
    budget = AgentRepairBudget(
        max_attempts=3 if maximum_runs > (7 if goal else 6) else 2,
        timeout_seconds=60,
        step_timeout_seconds=10,
    )
    intent = AgentCampaignIntent(
        campaign_id="campaign",
        repository_id=repository.repository_id,
        original_execution_digest="original",
        budget=budget,
        maximum_runs=maximum_runs,
        provider_routes=provider_routes,
        goal=goal,
        initial_phase="repair" if failure_driven else initial_phase,
        initial_step_ids=(initial_phase, "agent") if failure_driven else (initial_phase,),
        deadline_at=utc_now() + timedelta(seconds=60),
        candidate_identity=None if failure_driven else "candidate",
        scope_identity=None if failure_driven else "scope",
        write_roots=() if failure_driven else write_roots,
    )
    journal.begin_agent_campaign(intent, recovery_digest=recovery_digest)
    return journal, repository, intent


def _phase_command(phase: str, recoverable: bool, *, scripted: bool) -> ResolvedCommandStep:
    return ResolvedCommandStep.model_validate(
        {
            "step_id": phase,
            "argv": (f"./{phase}",) if scripted else ("check",),
            "timeout_seconds": 10,
            **(
                {
                    "on_failure": "continue",
                    "regression_failure": {
                        "exit_codes": (1,),
                        "feedback": "diagnostic",
                        "reason": "Verifier exit 1 is ordinary code failure",
                    },
                    "outputs": (
                        {
                            "name": "diagnostic",
                            "stream": "stdout",
                            "max_bytes": 2048,
                            "retain": True,
                        },
                    ),
                }
                if recoverable
                else {}
            ),
        },
    )


def phase_target(
    journal: Journal,
    *,
    ordinal: int = 1,
    phase: str = "review",
    failure_driven: bool = False,
    candidate: str = "candidate",
    review_pass: int = 1,
    recoverable: bool = False,
    with_agent: bool = False,
    agent_context: str | None = None,
    scope: str = "scope",
) -> FleetPlanTarget:
    current = journal.agent_campaign("campaign")
    intent = current.intent
    assert intent is not None
    plan = ResolvedFleetPlan.create(
        name="phase",
        description="Journal boundary fixture",
        execution=MaintenanceExecutionPolicy(),
        steps=(_phase_command(phase, recoverable, scripted=intent.goal is not None),)
        + (
            (
                ResolvedAgentStep.model_validate(
                    {
                        "step_id": "agent",
                        "timeout_seconds": 10,
                        "workload": {"harness": "local-model-proposal", "model": "fixture"},
                        "delivery_sha256": "a" * 64,
                        "handoff_identity": "frozen",
                        "source_step_id": "agent",
                        "review_context": agent_context,
                    }
                ),
            )
            if failure_driven or with_agent
            else ()
        ),
    )
    context = AgentRepairContext.model_validate(
        {
            "repair_id": "campaign",
            "campaign_revision": current.latest_revision,
            "attempt": ordinal,
            "max_attempts": intent.maximum_runs,
            "previous_run_id": current.phases[-1].fleet_run_id if current.phases else None,
            "phase": None if failure_driven else phase,
            "review_pass": None if failure_driven else review_pass,
            "original_execution_digest": None if failure_driven else "original",
            "candidate_identity": None if failure_driven else candidate,
            "scope_identity": None if failure_driven else scope,
            "write_roots": () if failure_driven else intent.write_roots,
            "limits": FleetPlanRunLimits(deadline_at=intent.deadline_at, step_timeout_seconds=10),
        }
    )
    if failure_driven or with_agent:
        return FleetPlanTarget(
            kind="fleet_plan",
            plan=plan,
            source=PlanFileSource(sha256="0" * 64),
            identity=structural_execution_identity(plan),
            agent_repair=context,
            agent_deliveries=(
                AgentStepDeliveryReference(
                    step_id="agent",
                    handoff_identity="frozen",
                    delivery_sha256="a" * 64,
                    reference_id="retained-fixture",
                ),
            ),
        )
    base = structural_fleet_plan_target(plan)
    return FleetPlanTarget.model_validate({**base.model_dump(), "agent_repair": context})


def admit_phase(
    journal: Journal,
    repository: RepositoryIdentity,
    *,
    ordinal: int = 1,
    phase: str = "review",
    failure_driven: bool = False,
    candidate: str = "candidate",
    review_pass: int = 1,
    recoverable: bool = False,
    with_agent: bool = False,
    agent_context: str | None = None,
    scope: str = "scope",
    control_revision: int | None = None,
) -> tuple[str, FleetPlanTarget]:
    run_id = "campaign" if ordinal == 1 else "second" if ordinal == 2 else f"phase-{ordinal}"
    target = phase_target(
        journal,
        ordinal=ordinal,
        phase=phase,
        failure_driven=failure_driven,
        candidate=candidate,
        review_pass=review_pass,
        recoverable=recoverable,
        with_agent=with_agent,
        agent_context=agent_context,
        scope=scope,
    )
    if control_revision is not None:
        assert target.agent_repair is not None
        target = target.model_copy(
            update={
                "agent_repair": target.agent_repair.model_copy(
                    update={"control_revision": control_revision}
                )
            }
        )
    intent = FleetRunAdmissionIntent(
        target=target,
        capability=capability_snapshot(OperationAction.EXECUTE_PLAN, target),
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=repository_admissions_for(target, (repository,)),
    )
    admit_run(
        journal, run_id, intent, fleet_repository_scope({repository.repository_id}), [repository]
    )
    return run_id, target


def settle(
    journal: Journal,
    repository: RepositoryIdentity,
    run_id: str,
    target: FleetPlanTarget,
    *,
    exit_code: int = 0,
    settlement: PlanStepSettlementEvidence | None = None,
    attempts: bool = True,
    retain_feedback: bool = True,
    provider_failure: ProviderFailureEvidence | None = None,
    record: AgentReviewRecord | AgentAdjudicationRecord | None = None,
    worktree_files_after: tuple[str, ...] = (),
) -> None:
    assert target.agent_repair is not None
    selected = target.plan.steps[0]
    assert isinstance(selected, (ResolvedCommandStep, ResolvedAgentStep))
    start_run(journal, run_id)
    operation_id = start_repository(journal, run_id, repository)
    for event_type in (
        FleetRunEventType.STEP_REACHED,
        FleetRunEventType.STEP_STARTED,
        FleetRunEventType.STEP_SUCCEEDED if exit_code == 0 else FleetRunEventType.STEP_FAILED,
    ):
        journal.record_execution_lifecycle(
            fleet_run_id=run_id,
            repository_id=repository.repository_id,
            operation_id=operation_id,
            event_type=event_type,
            step_id=target.plan.steps[0].step_id,
            step_order=1,
            returncode=exit_code
            if event_type in {FleetRunEventType.STEP_SUCCEEDED, FleetRunEventType.STEP_FAILED}
            else None,
        )
    if target.agent_repair.phase is None:
        for event_type in (FleetRunEventType.STEP_REACHED, FleetRunEventType.STEP_SKIPPED):
            journal.record_execution_lifecycle(
                fleet_run_id=run_id,
                repository_id=repository.repository_id,
                operation_id=operation_id,
                event_type=event_type,
                step_id="agent",
                step_order=2,
            )
    retained = isinstance(selected, ResolvedCommandStep) and selected.regression_failure is not None
    diagnostic = b"regression failed\n"
    output = (
        PlanOutputEvidence(
            sha256=hashlib.sha256(diagnostic).hexdigest(), byte_count=len(diagnostic), line_count=1
        )
        if retained
        else PlanOutputEvidence(sha256="0" * 64, byte_count=0, line_count=0)
    )
    step_type = CompletedPlanStepExecution if exit_code == 0 else FailedPlanStepExecution
    report = make_operation_report(
        repository,
        OperationAction.EXECUTE_PLAN,
        target=target,
        fleet_run_id=run_id,
        operation_id=operation_id,
        returncode=exit_code,
        verdict=Verdict.READY if exit_code == 0 else Verdict.FAILED,
        evidence=FleetPlanOperationEvidence(
            kind="FLEET_PLAN",
            plan=FleetPlanResult(
                plan_id=target.plan.plan_id,
                steps=(
                    step_type(
                        step_id=target.plan.steps[0].step_id,
                        kind=selected.kind,
                        argv=selected.argv
                        if isinstance(selected, ResolvedCommandStep)
                        else ("check",),
                        stdout_evidence=output,
                        stderr_evidence=output,
                        returncode=exit_code,
                        worktree_files_after=worktree_files_after,
                        observations=(AgentReviewObservation(record=record),)
                        if record is not None
                        else (),
                        outputs=(
                            PublishedPlanOutputEvidence(
                                name="diagnostic",
                                sha256=output.sha256,
                                byte_count=output.byte_count,
                                retained_stream=PlanRetainedStreamOutputEvidence(
                                    text=diagnostic.decode().strip(),
                                    sha256=hashlib.sha256(diagnostic.strip()).hexdigest(),
                                    byte_count=len(diagnostic.strip()),
                                    source=output,
                                    physical_execution_id="physical-regression",
                                )
                                if retain_feedback
                                else None,
                            ),
                        )
                        if retained
                        else (),
                        repository_state_before="before",
                        repository_state_after="after",
                        settlement=settlement
                        if settlement is not None
                        else PlanStepSettlementEvidence(
                            outcome="SUCCESS" if exit_code == 0 else "FAILED",
                            cleanup="VERIFIED",
                            reason="ACCEPTED_EXIT" if exit_code == 0 else "FAILED_EXIT",
                            observed_returncode=exit_code,
                        ),
                        attempts=(
                            PlanStepAttemptEvidence(
                                attempt=1,
                                returncode=exit_code,
                                observed_returncode=exit_code,
                                physical_execution_id="physical-regression"
                                if retained
                                else (
                                    f"physical-{run_id}"
                                    if provider_failure is not None
                                    or (
                                        isinstance(selected, ResolvedCommandStep)
                                        and selected.argv[0].startswith("./")
                                    )
                                    else None
                                ),
                                provider_failure=provider_failure,
                                stdout_evidence=output,
                                stderr_evidence=output,
                                repository_state_before="before",
                                repository_state_after="after",
                                worktree_files_after=worktree_files_after,
                                egress=PlanEgressEvidence(mode="none"),
                                supervisor=PlanExecutionSupervisorEvidence(
                                    final_process_group_quiescent=True, forced_termination=False
                                ),
                            ),
                        )
                        if attempts
                        else (),
                    ),
                )
                + (
                    (
                        SkippedPlanStepExecution(
                            step_id="agent",
                            kind="agent",
                            reason="Condition not selected",
                            stdout_evidence=output,
                            stderr_evidence=output,
                            repository_state_before="before",
                            repository_state_after="after",
                            settlement=PlanStepSettlementEvidence(
                                outcome="SKIPPED", cleanup="UNAVAILABLE", reason="NOT_STARTED"
                            ),
                        ),
                    )
                    if target.agent_repair.phase is None
                    else ()
                ),
            ),
        ),
    )
    commit_operation(journal, report)
    terminalize_run(journal, run_id, FleetRunTerminalIntent.COMPLETE)


def decision(
    journal: Journal,
    *,
    stop: AgentRepairStopReason | None = None,
    decision_id: str = "advance",
    next_phase: str = "verification",
    passed_test_step_id: str | None = None,
    next_step_ids: tuple[str, ...] | None = None,
    candidate: str = "candidate",
    recovery: AgentRegressionRecovery | None = None,
    scope: str = "scope",
) -> AgentCampaignDecision:
    current = journal.agent_campaign("campaign")
    assert current.intent is not None
    view = journal.read_view()
    evidence = []
    unresolved = []
    for phase in current.phases:
        detail = view.required_run_detail(phase.fleet_run_id)
        if detail.run.status.terminal:
            evidence.append(
                AgentCampaignRunEvidence(
                    fleet_run_id=phase.fleet_run_id,
                    terminal_sequence=view.run_events(phase.fleet_run_id).events[-1].sequence,
                    operation_ids=tuple(item.provenance.operation_id for item in detail.operations),
                )
            )
        else:
            unresolved.append(phase.fleet_run_id)
    return AgentCampaignDecision(
        campaign_id="campaign",
        expected_revision=current.latest_revision,
        decision_id=decision_id,
        phase_ordinal=len(current.phases),
        remaining_runs=current.intent.maximum_runs - len(current.phases),
        consumed_runs=tuple(evidence),
        unresolved_run_ids=tuple(unresolved),
        stop_reason=stop,
        passed_test_step_id=passed_test_step_id,
        next_phase=next_phase if stop is None else None,
        next_step_ids=(
            next_step_ids
            if next_step_ids is not None
            else (
                (next_phase, "agent")
                if current.phases and current.phases[-1].context.phase is None
                else (next_phase,)
            )
        )
        if stop is None
        else (),
        candidate_identity=candidate,
        scope_identity=scope,
        regression_recovery=recovery,
    )


def test_campaign_and_fleet_ids_cannot_be_repurposed_across_owners(tmp_path: Path) -> None:
    journal, _, intent = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    with pytest.raises(JournalConflict):
        admit_test_run(journal, intent.campaign_id, OperationAction.INIT, [])
    assert journal.read_view().run_detail(intent.campaign_id) is None
    admit_test_run(journal, "ordinary-run", OperationAction.INIT, [])
    terminalize_run(journal, "ordinary-run", FleetRunTerminalIntent.CANCEL)
    reserved = branch_round_run_id("selected-advance")
    assert is_branch_round_run_id(reserved)
    before = journal.read_view()
    for selected in ("ordinary-run", reserved):
        with pytest.raises(JournalConflict):
            journal.begin_agent_campaign(
                intent.model_copy(update={"campaign_id": selected}),
                recovery_digest=_RECOVERY_DIGEST,
            )
        assert not journal.agent_campaign(selected).records
    assert journal.read_view().revision == before.revision


def test_sqlite_full_during_advancement_preserves_only_the_original_child(tmp_path: Path) -> None:
    """Constrain the fixture's SQLite pager only. No filesystem fill or OS ENOSPC claim."""
    journal, repository, _ = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target, record=_recovery_review("candidate", clean=True))
    before = journal.read_view()
    db = journal._database
    revision = db.durable_revision()
    # A full-length, multibyte diagnostic requires overflow pages on this tiny DB.
    pending = decision(journal).model_copy(
        update={"message": "界" * MAX_AGENT_CAMPAIGN_MESSAGE_CHARS}
    )
    with db.execution_connection_scope():
        connection = db._connection_scope.connection
        count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        assert connection.execute(f"PRAGMA max_page_count = {count}").fetchone()[0] == count
        with pytest.raises(sqlite3.DatabaseError) as full:
            journal.commit_agent_campaign_decision(pending)
        assert getattr(full.value, "sqlite_errorname", "") == "SQLITE_FULL"
    observer = Journal(LocalDatabase(db.path, read_only=True))
    after = observer.read_view()
    assert observer._database.durable_revision() == revision
    assert after.campaign(run_id) == before.campaign(run_id)
    assert after.run_details() == before.run_details()
    with pytest.raises(JournalConflict):
        admit_phase(journal, repository, ordinal=2, phase="verification")
    # Release the pager limit by closing its connection. The original controller
    # can now publish the same choice exactly once without running the child again.
    published = journal.commit_agent_campaign_decision(pending)
    assert journal.commit_agent_campaign_decision(pending) == published
    assert (
        observer.read_view().required_run_detail(run_id).operations
        == before.required_run_detail(run_id).operations
    )
    assert observer.read_view().run_detail("second") is None


def test_missing_retained_regression_text_blocks_resume_even_with_output_digest(
    tmp_path: Path,
) -> None:
    journal, repository, _ = campaign(
        tmp_path, initial_phase="regression", recovery_digest=_RECOVERY_DIGEST
    )
    run_id, target = admit_phase(journal, repository, phase="regression", recoverable=True)
    settle(journal, repository, run_id, target, exit_code=1, retain_feedback=False)
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    cut = reopened.agent_campaign(run_id)
    detail = reopened.read_view().required_run_detail(run_id)
    (output,) = detail.feedback.steps[0].outputs
    assert output.byte_count and output.sha256 and output.retained_sha256 is None
    assert not detail.feedback.steps[0].retained_diagnostics
    assert regression_recovery(detail) is None
    assert inspect_recovery(cut, (detail,), approved=True, now=utc_now()).action == "blocked"
    reopened.control_agent_campaign(run_id, _control(cut, "pause", "pause-missing"))
    paused = reopened.agent_campaign(run_id)
    with pytest.raises(JournalConflict):
        reopened.control_agent_campaign(run_id, _control(paused, "resume", "resume-missing"))
    assert reopened.agent_campaign(run_id) == paused
    assert reopened.read_view().run_detail("second") is None


def test_late_verified_success_cannot_overtake_a_committed_cancel(tmp_path: Path) -> None:
    journal, repo, _ = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    first, review = admit_phase(journal, repo)
    settle(journal, repo, first, review, record=_recovery_review("candidate", clean=True))
    journal.commit_agent_campaign_decision(decision(journal))
    second, check = admit_phase(journal, repo, ordinal=2, phase="verification")
    settle(journal, repo, second, check)
    pending = decision(journal, decision_id="success", stop=AgentRepairStopReason.CONVERGED)
    operator = Journal(LocalDatabase(tmp_path / "state.db"))
    receipt = operator.control_agent_campaign(
        first, _control(operator.agent_campaign(first), "cancel", "before-publication")
    )
    assert receipt.active_run_id is None
    with pytest.raises(CampaignControlConflict):
        journal.commit_agent_campaign_decision(pending)
    cancelled = journal.commit_agent_campaign_decision(
        decision(journal, decision_id="stop", stop=AgentRepairStopReason.CANCELLED)
    )
    with pytest.raises(JournalConflict):
        operator.commit_agent_campaign_decision(pending)
    assert operator.agent_campaign(first) == cancelled
    assert not operator.agent_campaign_result(first).converged
    assert all(detail.outcome.value == "SUCCESS" for detail in operator.read_view().run_details())


def test_admission_and_exact_phase_linkage_rollback_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal, repository, _ = campaign(tmp_path)
    initial = journal.read_view().revision
    append = journal._facts.append_run_event

    def fail_after_phase(*_: object) -> None:
        raise OSError("disk full during Run admission")

    monkeypatch.setattr(journal._facts, "append_run_event", fail_after_phase)
    with pytest.raises(OSError, match="disk full"):
        admit_phase(journal, repository)
    assert journal.read_view().revision == initial
    assert journal.agent_campaign("campaign").phases == ()
    assert journal.read_view().run_detail("campaign") is None
    monkeypatch.setattr(journal._facts, "append_run_event", append)
    run_id, target = admit_phase(journal, repository)
    phase = journal.agent_campaign("campaign").phases[0]
    assert (phase.fleet_run_id, phase.context, phase.selected_step_ids) == (
        run_id,
        target.agent_repair,
        ("review",),
    )


def test_committed_terminal_receipt_survives_restart_and_exact_retry(tmp_path: Path) -> None:
    journal, repository, intent = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target, record=_recovery_review("candidate", clean=True))
    advance = decision(journal)
    journal.commit_agent_campaign_decision(advance)
    run_id, target = admit_phase(journal, repository, ordinal=2, phase="verification")
    settle(journal, repository, run_id, target)
    terminal = decision(journal, stop=AgentRepairStopReason.CONVERGED, decision_id="terminal")
    journal.commit_agent_campaign_decision(terminal)
    receipt = journal.agent_campaign_result("campaign")
    assert receipt.campaign_journal is not None
    assert receipt.converged and receipt.committed_decision_id == "terminal"
    assert receipt.admitted_run_ids == ("campaign", "second")
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    before = reopened.read_view().revision
    assert reopened.agent_campaign_result("campaign") == receipt
    assert (
        reopened.commit_agent_campaign_decision(terminal).latest_revision
        == receipt.journal_revision
    )
    assert reopened.begin_agent_campaign(intent).terminal_decision == terminal
    assert reopened.read_view().revision == before


def test_successful_child_without_controller_commit_remains_incomplete_and_cannot_resume(
    tmp_path: Path,
) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target)
    pending = decision(journal)
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    assert reopened.read_view().required_run_detail(run_id).outcome.value == "SUCCESS"
    assert reopened.agent_campaign("campaign").terminal_decision is None
    with pytest.raises(JournalConflict, match="missing or incomplete"):
        reopened.agent_campaign_result("campaign")
    with pytest.raises(JournalConflict, match="prior controller session"):
        reopened.commit_agent_campaign_decision(pending)
    assert reopened.campaign_recovery_digest("campaign") is None
    with pytest.raises(JournalConflict, match="not authorized"):
        reopened.claim_agent_campaign(
            "campaign", expected_revision=pending.expected_revision, recovery_digest="a" * 64
        )


_RECOVERY_DIGEST = "a" * 64


def _control(
    cut: AgentCampaignReadback, action: CampaignAction, request_id: str
) -> AgentCampaignControlRequest:
    return AgentCampaignControlRequest(
        action=action,
        expected_revision=cut.operator_revision,
        authority_token=cut.operator_token,
        request_id=request_id,
    )


def test_control_pause_settles_inflight_child_but_fences_even_prepared_admissions(
    tmp_path: Path,
) -> None:
    journal, repo, _ = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    observer = Journal(LocalDatabase(tmp_path / "state.db"))
    run_id, target = admit_phase(journal, repo)
    before_pause = observer.agent_campaign("campaign")
    request = _control(before_pause, "pause", "pause-1")
    paused = observer.control_agent_campaign("campaign", request)
    assert paused.active_run_id == run_id
    assert journal.agent_campaign_control("campaign") == paused
    assert journal.agent_campaign("campaign").records == before_pause.records
    with pytest.raises(CampaignControlConflict, match="active Run"):
        observer.control_agent_campaign(
            "campaign", _control(observer.agent_campaign("campaign"), "resume", "early")
        )
    settle(journal, repo, run_id, target, record=_recovery_review("candidate", clean=True))
    advanced = journal.commit_agent_campaign_decision(decision(journal))
    with pytest.raises(CampaignControlConflict, match="prevents admission"):
        admit_phase(journal, repo, ordinal=2, phase="verification")
    resume = _control(advanced, "resume", "resume-1")
    receipt = observer.control_agent_campaign("campaign", resume)
    assert receipt.active_run_id is None
    assert journal.agent_campaign("campaign").latest_revision == advanced.latest_revision
    with pytest.raises(CampaignControlConflict, match="revision changed"):
        admit_phase(journal, repo, ordinal=2, phase="verification")
    second, check = admit_phase(
        journal, repo, ordinal=2, phase="verification", control_revision=receipt.revision
    )
    settle(journal, repo, second, check)
    journal.commit_agent_campaign_decision(
        decision(journal, stop=AgentRepairStopReason.CONVERGED, decision_id="terminal")
    )
    terminal = observer.agent_campaign("campaign")
    assert terminal.control_actions == ()
    assert terminal.controls == (paused, receipt)
    assert observer.control_agent_campaign("campaign", request) == paused
    assert observer.control_agent_campaign("campaign", resume) == receipt
    with pytest.raises(CampaignControlConflict):
        observer.control_agent_campaign("campaign", _control(terminal, "cancel", "late"))
    assert observer.agent_campaign("campaign") == terminal


def test_stop_survives_reload_and_reapproval_cannot_revive_old_intent(tmp_path: Path) -> None:
    journal, repo, intent = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    original = journal.agent_campaign("campaign")
    assert journal.require_supervision("campaign") == 0
    before = _control(original, "pause", "before-stop")
    run_id, target = admit_phase(journal, repo)
    admin = Journal(LocalDatabase.open_existing_for_control(tmp_path / "state.db"))
    disable = admin.change_supervision(
        expected_revision=0, reason="scope_breach", request_id="stop"
    )
    assert disable == admin.change_supervision(
        expected_revision=0, reason="scope_breach", request_id="stop"
    )
    with pytest.raises(JournalConflict, match="another decision"):
        admin.change_supervision(expected_revision=0, reason="operator_hold", request_id="stop")
    stopped = journal.agent_campaign("campaign")
    assert stopped.supervision_stop_revision == disable.revision
    assert stopped.control_actions == ("cancel",)
    with pytest.raises(CampaignControlConflict):
        admin.control_agent_campaign("campaign", before)
    with pytest.raises(JournalConflict, match="Drain"):
        admin.change_supervision(
            expected_revision=disable.revision, reason="reapproved", request_id="approve"
        )
    # Disabling does not kill a worker or discard evidence.
    settle(journal, repo, run_id, target)
    approved = admin.change_supervision(
        expected_revision=disable.revision, reason="reapproved", request_id="approve"
    )
    assert journal.require_supervision("fresh") == approved.revision
    with pytest.raises(JournalConflict, match="Supervision stopped"):
        journal.commit_agent_campaign_decision(decision(journal))
    with pytest.raises(JournalConflict, match="Supervision"):
        journal.begin_agent_campaign(
            intent.model_copy(update={"campaign_id": "fresh"}), recovery_digest=_RECOVERY_DIGEST
        )
    with pytest.raises(JournalConflict, match="Supervision"):
        journal.require_supervision("campaign")
    journal.commit_agent_campaign_decision(
        decision(journal, stop=AgentRepairStopReason.SUPERVISION_DISABLED)
    )
    fresh = journal.begin_agent_campaign(
        intent.model_copy(update={"campaign_id": "fresh"}),
        recovery_digest=_RECOVERY_DIGEST,
        supervision_revision=approved.revision,
    )
    assert fresh.controller_revision and fresh.supervision_stop_revision is None
    assert admin.read_view().required_run_detail(run_id).outcome.value == "SUCCESS"
    assert (
        admin.agent_campaign_result("campaign").stop_reason
        is AgentRepairStopReason.SUPERVISION_DISABLED
    )


def test_unsettled_success_trips_supervision_in_original_report_transaction(tmp_path: Path) -> None:
    journal, repo, intent = campaign(
        tmp_path, initial_phase="verification", recovery_digest=_RECOVERY_DIGEST
    )
    run_id, target = admit_phase(journal, repo, phase="verification")
    settle(journal, repo, run_id, target, attempts=False)
    reopened = Journal(LocalDatabase.open_existing_for_control(tmp_path / "state.db"))
    stop = reopened.read_view().supervision_change()
    assert stop and stop.fact.campaign_id == "campaign" and stop.fact.reason == "false_success"
    assert not stop.fact.enabled
    with pytest.raises(JournalConflict, match="Supervision stopped"):
        journal.commit_agent_campaign_decision(
            decision(journal, stop=AgentRepairStopReason.CONVERGED)
        )
    with pytest.raises(JournalConflict, match="Supervision"):
        reopened.begin_agent_campaign(
            intent.model_copy(update={"campaign_id": "next"}), recovery_digest=_RECOVERY_DIGEST
        )
    assert reopened.agent_campaign("campaign").terminal_decision is None
    manual = reopened.begin_agent_campaign(intent.model_copy(update={"campaign_id": "manual"}))
    assert manual.controller_revision is None
    assert len(reopened.read_view().run_details()) == 1


def test_only_current_supervised_preview_accepts_one_control_per_request(tmp_path: Path) -> None:
    journal, _, intent = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    current = journal.agent_campaign("campaign")
    ordinary = journal.begin_agent_campaign(intent.model_copy(update={"campaign_id": "ordinary"}))
    with pytest.raises(CampaignControlConflict, match="supervised"):
        journal.control_agent_campaign("ordinary", _control(ordinary, "pause", "ordinary"))
    request = _control(current, "pause", "control")
    with pytest.raises(CampaignControlConflict, match="stale"):
        journal.control_agent_campaign(
            "campaign", request.model_copy(update={"authority_token": "0" * 64})
        )
    # Unrelated work changed the global Journal head, not this campaign's preview.
    contender = Journal(LocalDatabase(tmp_path / "state.db"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = tuple(
            pool.map(lambda j: j.control_agent_campaign("campaign", request), (journal, contender))
        )
    assert receipts[0] == receipts[1]
    with pytest.raises(CampaignControlConflict, match="another intent"):
        journal.control_agent_campaign("campaign", request.model_copy(update={"action": "cancel"}))
    with pytest.raises(CampaignControlConflict, match="stale"):
        journal.control_agent_campaign("campaign", _control(current, "cancel", "stale"))
    assert journal.agent_campaign("campaign").controls == (receipts[0],)


def test_control_limit_reserves_an_irreversible_stop_without_using_run_slots(
    tmp_path: Path,
) -> None:
    journal, _, _ = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    original = journal.agent_campaign("campaign")
    current = original
    for index in range(128):
        action: CampaignAction = "resume" if index % 2 else "pause"
        request = _control(current, action, f"request-{index}")
        journal.control_agent_campaign("campaign", request)
        current = journal.agent_campaign("campaign")
    assert current.control_actions == ("cancel",)
    with pytest.raises(CampaignControlConflict):
        journal.control_agent_campaign("campaign", _control(current, "pause", "over-limit"))
    request = _control(current, "cancel", "stop")
    stop = journal.control_agent_campaign("campaign", request)
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    cut = reopened.agent_campaign("campaign")
    assert len(cut.controls) == 129 and cut.controls[-1] == stop
    assert cut.records == original.records and cut.control_actions == ()
    assert reopened.control_agent_campaign("campaign", request) == stop


def test_claim_changes_control_authority_and_cancel_fences_success(tmp_path: Path) -> None:
    journal = _after_controller_exit(tmp_path, "settled")
    old = journal.agent_campaign("campaign")
    claimed = journal.claim_agent_campaign(
        "campaign", expected_revision=old.latest_revision, recovery_digest=_RECOVERY_DIGEST
    )
    assert claimed.latest_revision == old.latest_revision
    assert claimed.operator_revision > old.operator_revision
    with pytest.raises(CampaignControlConflict, match="stale"):
        journal.control_agent_campaign("campaign", _control(old, "pause", "old"))
    cancel = _control(claimed, "cancel", "stop")
    stopped = journal.control_agent_campaign("campaign", cancel)
    assert stopped.active_run_id is None
    assert journal.agent_campaign("campaign").terminal_decision is None
    for reason in (None, AgentRepairStopReason.CONVERGED):
        with pytest.raises(CampaignControlConflict, match="cancellation blocks"):
            journal.commit_agent_campaign_decision(decision(journal, stop=reason))
    journal.commit_agent_campaign_decision(decision(journal, stop=AgentRepairStopReason.CANCELLED))
    observer = Journal(LocalDatabase(tmp_path / "state.db"))
    assert observer.control_agent_campaign("campaign", cancel) == stopped
    assert observer.agent_campaign_result("campaign").stop_reason is AgentRepairStopReason.CANCELLED


def test_resume_cannot_reset_campaign_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal, _, intent = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    journal.control_agent_campaign(
        "campaign", _control(journal.agent_campaign("campaign"), "pause", "pause")
    )
    paused = journal.agent_campaign("campaign")
    monkeypatch.setattr("oh_goon.runtime.journal.utc_now", lambda: intent.deadline_at)
    with pytest.raises(JournalConflict, match="deadline"):
        journal.control_agent_campaign("campaign", _control(paused, "resume", "expired"))
    assert journal.agent_campaign("campaign") == paused


def _reserve_campaign_phase(
    journal: Journal, repo: RepositoryIdentity, run_id: str
) -> tuple[ExecutionCoordinator, ExecutionTicket]:
    target = phase_target(journal)
    intent = FleetRunAdmissionIntent(
        target=target,
        capability=capability_snapshot(OperationAction.EXECUTE_PLAN, target),
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=repository_admissions_for(target, (repo,)),
    )
    db = journal._database
    execution = ExecutionCoordinator(db)
    ticket, _ = execution.reserve_fleet_with(
        run_id,
        expected_durable_revision=db.durable_revision(),
        mutate=lambda connection: journal.admit_run_in(
            connection, run_id, intent, fleet_repository_scope({repo.repository_id}), [repo]
        ),
    )
    return execution, ticket


def test_campaign_cancel_and_exact_child_lease_commit_or_rollback_together(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal, repo, initial = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    other = journal.begin_agent_campaign(
        initial.model_copy(update={"campaign_id": "unrelated"}), recovery_digest=_RECOVERY_DIGEST
    )
    run_id = initial.campaign_id
    db = journal._database
    execution, ticket = _reserve_campaign_phase(journal, repo, run_id)
    operator = Journal(LocalDatabase(db.path))
    operator.control_agent_campaign("unrelated", _control(other, "cancel", "different"))

    def lease_cancelled() -> bool:
        # This is unclaimed custody. Only a claimed worker may use the live
        # execution cancellation predicate, so inspect the transaction receipt.
        with db.transaction() as connection:
            row = connection.execute(
                "SELECT cancel_requested_at FROM execution_lease WHERE fleet_run_id=?", (run_id,)
            ).fetchone()
            assert row is not None
            return row[0] is not None

    def lost_write(*_: object) -> None:
        raise OSError("lost cancellation write")

    assert not lease_cancelled()
    request = _control(operator.agent_campaign(run_id), "cancel", "stop")
    before = operator.agent_campaign(run_id)
    with monkeypatch.context() as fault:
        fault.setattr(operator, "request_cancel_in", lost_write)
        with pytest.raises(OSError, match="lost cancellation write"):
            operator.control_agent_campaign(run_id, request)
    assert operator.agent_campaign(run_id) == before
    assert not lease_cancelled()
    receipt = operator.control_agent_campaign(run_id, request)
    assert receipt.active_run_id == run_id and lease_cancelled()
    assert operator.control_agent_campaign(run_id, request) == receipt
    events = journal.read_view().run_events(run_id)
    assert sum(e.event_type is FleetRunEventType.RUN_CANCEL_REQUESTED for e in events.events) == 1
    assert not events.run.status.terminal
    execution.activate_submission_failure(ticket).finish(
        lambda connection: journal.terminalize_run_in(
            connection, run_id, FleetRunTerminalIntent.CANCEL
        )
    )
    assert operator.read_view().required_run_detail(run_id).outcome.value == "CANCELLED"
    assert operator.agent_campaign(run_id).terminal_decision is None


def _interrupted_controller(path: Path, cut: str) -> None:
    phase = "repair" if cut == "apply" else "review"
    journal, repository, _ = campaign(path, initial_phase=phase, recovery_digest=_RECOVERY_DIGEST)
    if cut == "intent":
        return
    if cut == "unclaimed":
        _reserve_campaign_phase(journal, repository, "campaign")
        return
    run_id, target = admit_phase(journal, repository, phase=phase)
    if cut == "cancelled":
        terminalize_run(journal, run_id, FleetRunTerminalIntent.CANCEL)
    elif cut != "active":
        settle(
            journal,
            repository,
            run_id,
            target,
            attempts=cut != "missing_attempt",
            record=_recovery_review("candidate", clean=True) if phase == "review" else None,
        )


def _after_controller_exit(tmp_path: Path, cut: str) -> Journal:
    controller = multiprocessing.get_context("spawn").Process(
        target=_interrupted_controller, args=(tmp_path, cut)
    )
    controller.start()
    try:
        controller.join(timeout=30)
        assert controller.exitcode == 0
    finally:
        if controller.is_alive():
            controller.kill()
            controller.join(timeout=10)
        controller.close()
    return Journal(LocalDatabase(tmp_path / "state.db"))


def test_campaign_cancel_does_not_reclaim_an_unclaimed_dead_controller(tmp_path: Path) -> None:
    journal = _after_controller_exit(tmp_path, "unclaimed")
    execution = ExecutionCoordinator(journal._database)
    with journal._database.transaction() as connection:
        original = execution.retained_fleet_lease_in(connection, "campaign")
        assert original is not None and original.custody is not None
        assert original.custody.phase == "ADMITTED_UNCLAIMED"
        assert execution.active_fleet_lease_in(connection, "campaign") is None
    before = journal.read_view()
    request = _control(before.campaign("campaign"), "cancel", "fence-abandoned")
    receipt = journal.control_agent_campaign("campaign", request)
    assert receipt.active_run_id == "campaign"
    with journal._database.transaction() as connection:
        assert execution.retained_fleet_lease_in(connection, "campaign") == original
    after = journal.read_view()
    assert after.campaign("campaign").control_actions == ()
    assert after.run_events("campaign").events == before.run_events("campaign").events
    assert after.required_run_detail("campaign").run == before.required_run_detail("campaign").run
    assert after.campaign("campaign").terminal_decision is None


def test_campaign_claim_keeps_live_and_legacy_writers_fenced(tmp_path: Path) -> None:
    journal, _, intent = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    cut = reopened.agent_campaign("campaign")
    assert _RECOVERY_DIGEST not in cut.model_dump_json()
    assert reopened.campaign_recovery_digest("campaign") == _RECOVERY_DIGEST
    assert reopened.begin_agent_campaign(intent, recovery_digest=_RECOVERY_DIGEST) == cut
    with pytest.raises(JournalConflict, match="another intent"):
        reopened.begin_agent_campaign(intent)
    with pytest.raises(JournalConflict, match="live or death is unproven"):
        reopened.claim_agent_campaign(
            "campaign", expected_revision=cut.latest_revision, recovery_digest=_RECOVERY_DIGEST
        )
    assert journal.agent_campaign("campaign") == cut


def test_dead_controller_has_one_successor_and_original_campaign_lineage(tmp_path: Path) -> None:
    first = _after_controller_exit(tmp_path, "settled")
    second = Journal(LocalDatabase(tmp_path / "state.db"))
    before = first.agent_campaign("campaign")
    revision = before.latest_revision
    with pytest.raises(JournalConflict, match="not authorized"):
        first.claim_agent_campaign("campaign", expected_revision=revision, recovery_digest="b" * 64)
    with pytest.raises(JournalConflict, match="predecessor changed"):
        first.claim_agent_campaign(
            "campaign", expected_revision=revision - 1, recovery_digest=_RECOVERY_DIGEST
        )
    assert first.agent_campaign("campaign") == before

    def claim(journal: Journal) -> bool:
        try:
            journal.claim_agent_campaign(
                "campaign", expected_revision=revision, recovery_digest=_RECOVERY_DIGEST
            )
        except JournalConflict:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(pool.map(claim, (first, second)))
    assert winners.count(True) == 1
    winner, loser = (first, second) if winners[0] else (second, first)
    claimed = loser.agent_campaign("campaign")
    assert claimed.records == before.records
    assert claimed.journal_revision == before.journal_revision + 1
    successor = decision(winner)
    with pytest.raises(JournalConflict, match="prior controller session"):
        loser.commit_agent_campaign_decision(successor)
    winner.commit_agent_campaign_decision(successor)
    repository = winner.read_view().required_run_detail("campaign").run.targets[0]
    with pytest.raises(JournalConflict, match="prior controller session"):
        admit_phase(loser, repository, ordinal=2, phase="verification")
    run_id, target = admit_phase(winner, repository, ordinal=2, phase="verification")
    settle(winner, repository, run_id, target)
    winner.commit_agent_campaign_decision(
        decision(winner, stop=AgentRepairStopReason.CONVERGED, decision_id="terminal")
    )
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    receipt = reopened.agent_campaign_result("campaign")
    assert receipt.converged and receipt.admitted_run_ids == ("campaign", "second")
    with pytest.raises(JournalConflict, match="already terminal"):
        reopened.claim_agent_campaign(
            "campaign",
            expected_revision=reopened.agent_campaign("campaign").latest_revision,
            recovery_digest=_RECOVERY_DIGEST,
        )


@pytest.mark.parametrize("cut", ["active", "cancelled", "missing_attempt", "apply"])
def test_campaign_takeover_requires_settled_uncancelled_phases(tmp_path: Path, cut: str) -> None:
    journal = _after_controller_exit(tmp_path, cut)
    before = journal.agent_campaign("campaign")
    with pytest.raises(JournalConflict, match="cancelled|settled|post-edit"):
        journal.claim_agent_campaign(
            "campaign", expected_revision=before.latest_revision, recovery_digest=_RECOVERY_DIGEST
        )
    assert journal.agent_campaign("campaign") == before


def test_campaign_takeover_before_initial_admission_keeps_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = _after_controller_exit(tmp_path, "intent")
    before = journal.agent_campaign("campaign")
    assert before.intent is not None
    deadline = before.intent.deadline_at
    repository = RepositoryIdentity(
        repository_id=before.intent.repository_id, name="repo", path=tmp_path / "repo"
    )
    stat = os.stat
    with (
        patch.object(
            os,
            "stat",
            side_effect=lambda path, *args, **kwargs: stat(
                "/proc/self" if path == "/proc/self/ns/pid" else path, *args, **kwargs
            ),
        ),
        pytest.raises(JournalConflict, match="death is unproven"),
    ):
        journal.claim_agent_campaign(
            "campaign", expected_revision=before.latest_revision, recovery_digest=_RECOVERY_DIGEST
        )
    with monkeypatch.context() as clock:
        clock.setattr("oh_goon.runtime.journal.utc_now", lambda: deadline)
        with pytest.raises(JournalConflict, match="deadline expired"):
            journal.claim_agent_campaign(
                "campaign",
                expected_revision=before.latest_revision,
                recovery_digest=_RECOVERY_DIGEST,
            )
    journal.claim_agent_campaign(
        "campaign", expected_revision=before.latest_revision, recovery_digest=_RECOVERY_DIGEST
    )
    monkeypatch.setattr("oh_goon.runtime.journal.utc_now", lambda: deadline)
    with pytest.raises(JournalConflict, match="deadline expired"):
        admit_phase(journal, repository)
    assert journal.agent_campaign("campaign").records == before.records
    assert journal.read_view().run_detail("campaign") is None


def test_external_invalidation_after_takeover_fences_phase_admission(tmp_path: Path) -> None:
    journal = _after_controller_exit(tmp_path, "settled")
    journal.claim_agent_campaign(
        "campaign",
        expected_revision=journal.agent_campaign("campaign").latest_revision,
        recovery_digest=_RECOVERY_DIGEST,
    )
    journal.commit_agent_campaign_decision(decision(journal))
    phase = journal.read_view().required_run_detail("campaign").operations[0]
    external = make_operation_report(
        phase.repository,
        OperationAction.EXECUTE_PLAN,
        target=phase.target,
        evidence=phase.evidence,
        fleet_run_id=None,
    )
    commit_operation(journal, external)
    with pytest.raises(JournalConflict, match="invalidated"):
        admit_phase(journal, phase.repository, ordinal=2, phase="verification")
    assert journal.read_view().run_detail("second") is None


def test_unresolved_repository_effect_blocks_campaign_takeover(tmp_path: Path) -> None:
    journal = _after_controller_exit(tmp_path, "settled")
    current = journal.agent_campaign("campaign")
    repository = tmp_path / "repo"
    repository.mkdir(exist_ok=True)
    effects = RepositoryEffectAttemptStore(journal._database)
    with journal._database.transaction(write=True) as connection:
        attempt = effects.begin_direct_in(
            connection,
            repository,
            capability_snapshot(OperationAction.UPDATE),
            target=None,
            baseline=baseline_for(repository),
            effect_boundary=EffectBoundaryKind.EXTERNAL,
        )
        effects.start_effect_in(connection, attempt.operation_id)
        effects.mark_unknown_in(connection, attempt.operation_id, note="unverified process")
    with pytest.raises(JournalConflict, match="effects are unresolved"):
        journal.claim_agent_campaign(
            "campaign",
            expected_revision=current.latest_revision,
            recovery_digest=_RECOVERY_DIGEST,
        )
    assert journal.agent_campaign("campaign") == current


def test_campaign_controller_uses_verified_journal_chain(tmp_path: Path) -> None:
    journal, _, _ = campaign(tmp_path, recovery_digest=_RECOVERY_DIGEST)
    with journal._database.transaction(write=True) as connection:
        changed = connection.execute(
            "UPDATE journal_entries SET effect_json = replace(effect_json, ?, ?) "
            "WHERE kind = 'CAMPAIGN' AND effect_json LIKE ?",
            (_RECOVERY_DIGEST, "b" * 64, "%" + _RECOVERY_DIGEST + "%"),
        )
        assert changed.rowcount == 1
    with pytest.raises(JournalCorruption):
        Journal(LocalDatabase(tmp_path / "state.db")).campaign_recovery_digest("campaign")


@pytest.mark.parametrize("record", ["missing", "stale", "finding"])
def test_successful_review_process_cannot_skip_adjudication_or_source_binding(tmp_path, record):
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    review = (
        None
        if record == "missing"
        else _recovery_review(
            "stale" if record == "stale" else "candidate", clean=record != "finding"
        )
    )
    settle(journal, repository, run_id, target, record=review)
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="reviewer evidence|successor"):
        journal.commit_agent_campaign_decision(decision(journal))
    assert journal.read_view().revision == before
    assert journal.agent_campaign("campaign").terminal_decision is None


def test_competing_advancements_commit_only_one_successor(tmp_path: Path) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target, record=_recovery_review("candidate", clean=True))
    first = decision(journal, decision_id="first")
    second = decision(journal, decision_id="second")

    def publish(value: AgentCampaignDecision) -> str:
        try:
            journal.commit_agent_campaign_decision(value)
        except JournalConflict:
            return "conflict"
        return "committed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(publish, (first, second))) == ["committed", "conflict"]
    records = journal.agent_campaign("campaign").records
    assert sum(isinstance(record.fact, AgentCampaignDecision) for record in records) == 1


def test_convergence_refuses_unresolved_work_and_accepted_cancel(tmp_path: Path) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, _ = admit_phase(journal, repository)
    with pytest.raises(JournalConflict, match="unresolved work"):
        journal.commit_agent_campaign_decision(
            decision(journal, stop=AgentRepairStopReason.CONVERGED)
        )
    terminalize_run(journal, run_id, FleetRunTerminalIntent.CANCEL)
    with pytest.raises(JournalConflict, match="accepted stop"):
        journal.commit_agent_campaign_decision(
            decision(journal, stop=AgentRepairStopReason.CONVERGED)
        )
    cancelled = decision(journal, stop=AgentRepairStopReason.CANCELLED)
    journal.commit_agent_campaign_decision(cancelled)
    assert journal.agent_campaign_result("campaign").stop_reason is AgentRepairStopReason.CANCELLED


def test_changed_settled_evidence_and_unselected_phase_rejected_before_publication(
    tmp_path: Path,
) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target, record=_recovery_review("candidate", clean=True))
    original = decision(journal)
    wrong = original.model_copy(update={"consumed_runs": ()})
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="exact settled"):
        journal.commit_agent_campaign_decision(wrong)
    assert journal.read_view().revision == before
    journal.commit_agent_campaign_decision(original)
    with pytest.raises(JournalConflict, match="exact committed advancement"):
        admit_phase(journal, repository, ordinal=2, phase="repair")
    assert journal.read_view().run_detail("second") is None


def test_controller_diagnostics_are_redacted_before_canonical_persistence(tmp_path: Path) -> None:
    journal, _, _ = campaign(tmp_path)
    canary = "campaign-secret-canary-0f9b"
    terminal = decision(journal, stop=AgentRepairStopReason.EXECUTION_UNRESOLVED)
    terminal = terminal.model_copy(
        update={"message": f"request failed Bearer {canary}; password={canary}"}
    )
    committed = journal.commit_agent_campaign_decision(terminal)
    assert canary not in committed.model_dump_json()
    receipt = journal.agent_campaign_result("campaign")
    assert canary not in receipt.message
    assert "REDACTED" in receipt.message
    with journal._database.transaction() as connection:
        payload = connection.execute(
            "SELECT effect_json FROM journal_entries WHERE kind = 'CAMPAIGN' ORDER BY revision DESC LIMIT 1"
        ).fetchone()[0]
    assert canary not in payload


def test_receipt_declares_full_verified_cut_after_unrelated_later_fact(tmp_path: Path) -> None:
    journal, _, intent = campaign(tmp_path)
    terminal = decision(journal, stop=AgentRepairStopReason.CANCELLED)
    committed = journal.commit_agent_campaign_decision(terminal)
    journal.begin_agent_campaign(intent.model_copy(update={"campaign_id": "unrelated"}))
    receipt = journal.agent_campaign_result("campaign")
    assert receipt.campaign_journal is not None
    assert receipt.journal_revision == journal.read_view().revision
    assert receipt.campaign_journal.journal_revision == receipt.journal_revision
    assert receipt.campaign_journal.latest_revision == committed.latest_revision
    assert receipt.campaign_journal.latest_revision < receipt.journal_revision


def test_convergence_requires_final_verification_and_its_exact_candidate_scope(
    tmp_path: Path,
) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settle(journal, repository, run_id, target, record=_recovery_review("candidate", clean=True))
    premature = decision(journal, stop=AgentRepairStopReason.CONVERGED)
    with pytest.raises(JournalConflict, match="final settled verification"):
        journal.commit_agent_campaign_decision(premature)
    journal.commit_agent_campaign_decision(decision(journal))
    run_id, target = admit_phase(journal, repository, ordinal=2, phase="verification")
    settle(journal, repository, run_id, target)
    terminal = decision(journal, stop=AgentRepairStopReason.CONVERGED, decision_id="converge")
    before = journal.read_view().revision
    for change in (
        {"candidate_identity": "stale-candidate"},
        {"scope_identity": "different-scope"},
    ):
        with pytest.raises(JournalConflict, match="terminal candidate/scope"):
            journal.commit_agent_campaign_decision(terminal.model_copy(update=change))
        assert journal.read_view().revision == before
    journal.commit_agent_campaign_decision(terminal)
    assert journal.agent_campaign_result("campaign").converged


def _recovery_review(
    candidate: str,
    *,
    clean: bool = False,
    scope: str = "scope",
    reviewed_paths: tuple[str, ...] = ("repo/code.py",),
) -> AgentReviewRecord:
    return AgentReviewRecord.model_validate(
        {
            "reviewer": "review",
            "candidate_identity": candidate,
            "scope_identity": scope,
            "skill_identity": "skill",
            "verdict": "CLEAN" if clean else "FINDING",
            "summary": "Review the exact failed candidate",
            "reviewed_paths": reviewed_paths,
            "findings": ()
            if clean
            else (
                {
                    "finding_id": "defect",
                    "explanation": "The native regression proves a defect",
                    "evidence": ({"path": "repo/code.py", "sha256": "a" * 64, "line": 1},),
                },
            ),
        }
    )


def _route(name: str, port: int) -> AgentConnection:
    return AgentConnection.select(
        AgentProvidersConfig.model_validate(
            {
                "providers": {
                    name: {
                        "api": "openai-chat-completions",
                        "base_url": f"http://127.0.0.1:{port}/v1",
                    }
                },
                "models": {name: {"provider": name, "model": "fixture"}},
            }
        ),
        name,
    )


_PRIMARY = _route("primary", 8001)
_BACKUP = _route("backup", 8002)
_LAST = _route("last", 8003)
_ROUTES = tuple(provider_connection_digest(item) for item in (_PRIMARY, _BACKUP, _LAST))
_REFUSAL = ProviderFailureEvidence(
    origin="provider",
    kind="transient_refusal",
    stage="response_headers",
    acceptance="rejected",
    http_status=429,
    rejection_code="rate_limit_exceeded",
    tool_effects="not_applicable",
)


def _admit_review(
    journal: Journal,
    repository: RepositoryIdentity,
    route: AgentConnection,
    run_id: str = "campaign",
    *,
    changed: bool = False,
    goal_data: str | None = None,
) -> FleetPlanTarget:
    ordinal = len(journal.agent_campaign("campaign").phases) + 1
    context = phase_target(journal, ordinal=ordinal).agent_repair
    assert context is not None
    phase = json.dumps(
        {
            "campaign": {
                "run_ordinal": ordinal,
                "remaining_runs_after_admission": context.max_attempts - ordinal,
            },
            "reviews": ["foreign"] if changed else [],
        },
        separators=(",", ":"),
    )
    step = ResolvedAgentStep.model_validate(
        {
            "step_id": "review",
            "timeout_seconds": 10,
            "workload": {"harness": "provider-review", "connection": route},
            "delivery_sha256": "a" * 64,
            "handoff_identity": "frozen",
            "source_step_id": "review",
            "review_context": goal_data or phase,
            **(
                {"task_summary": "Implement the selected goal", "task_sha256": _GOAL_SHA}
                if goal_data is not None
                else {}
            ),
        }
    )
    plan = ResolvedFleetPlan.create(
        name="review",
        description="Provider review",
        execution=MaintenanceExecutionPolicy(),
        steps=(step,),
    )
    target = FleetPlanTarget(
        kind="fleet_plan",
        plan=plan,
        source=PlanFileSource(sha256="0" * 64),
        identity=structural_execution_identity(plan),
        agent_repair=context,
        agent_deliveries=(
            AgentStepDeliveryReference(
                step_id="review",
                handoff_identity="frozen",
                delivery_sha256="a" * 64,
                reference_id=f"delivery-{run_id}",
            ),
        ),
    )
    intent = FleetRunAdmissionIntent(
        target=target,
        capability=capability_snapshot(OperationAction.EXECUTE_PLAN, target),
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=repository_admissions_for(target, (repository,)),
    )
    admit_run(
        journal, run_id, intent, fleet_repository_scope({repository.repository_id}), [repository]
    )
    return target


_GOAL_SHA = hashlib.sha256(b"Implement the selected goal").hexdigest()


def _goal_intent() -> AgentGoalIntent:
    return AgentGoalIntent(
        objective_sha256=_GOAL_SHA,
        policy=AgentGoalPolicy(max_stalled_attempts=2, max_seconds_without_progress=30),
        files=tuple(
            AgentGoalFile(
                path=phase,
                sha256="a" * 64,
                mode=0o755,
                identity_digest=hashlib.sha256(phase.encode()).hexdigest(),
            )
            for phase in ("regression", "verification")
        ),
        regression=(goal_check(_phase_command("regression", True, scripted=True)),),
        verification=(goal_check(_phase_command("verification", False, scripted=True)),),
        review_step_ids=("review",),
        adjudicate_step_ids=("adjudicate",),
        repair_step_ids=("propose", "apply"),
    )


def test_goal_requires_supervision_and_frozen_check_membership(tmp_path: Path) -> None:
    goal = _goal_intent()
    with pytest.raises(JournalConflict, match="supervised"):
        campaign(tmp_path, goal=goal, initial_phase="regression", maximum_runs=7)
    journal, repo, _ = campaign(
        tmp_path,
        goal=goal,
        initial_phase="regression",
        maximum_runs=7,
        recovery_digest=_RECOVERY_DIGEST,
    )
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="original command"):
        admit_phase(journal, repo, phase="regression", recoverable=False)
    assert journal.read_view().revision == before
    run_id, target = admit_phase(journal, repo, phase="regression", recoverable=True)
    settle(journal, repo, run_id, target)
    baseline = measured_progress(goal, None, journal.read_view().required_run_detail(run_id))
    assert baseline.passed == baseline.baseline_passed == ("regression",)
    advancement = decision(journal).model_copy(update={"goal_progress": baseline})
    for tampered in (
        None,
        baseline.model_copy(update={"gained": ("regression",)}),
        baseline.model_copy(update={"fleet_run_id": "invented"}),
        baseline.model_copy(update={"last_gain_at": baseline.last_gain_at + timedelta(seconds=5)}),
    ):
        with pytest.raises(JournalConflict, match="progress"):
            journal.commit_agent_campaign_decision(
                advancement.model_copy(update={"goal_progress": tampered})
            )
    journal.commit_agent_campaign_decision(advancement)
    run_id, target = admit_phase(journal, repo, ordinal=2, phase="verification")
    settle(journal, repo, run_id, target)
    receipt = journal.commit_agent_campaign_decision(
        decision(journal, decision_id="complete", stop=AgentRepairStopReason.CONVERGED)
    )
    details = tuple(journal.read_view().required_run_detail(p.fleet_run_id) for p in receipt.phases)
    assert project_agent_campaign("campaign", details, campaign=receipt)["result"] == "converged"
    altered = advancement.model_copy(
        update={"goal_progress": baseline.model_copy(update={"passed": ()})}
    )
    records = tuple(
        r.model_copy(update={"fact": altered}) if r.fact == advancement else r
        for r in receipt.records
    )
    forged = receipt.model_copy(update={"records": records})
    assert project_agent_campaign("campaign", details, campaign=forged)["result"] != "converged"


def test_goal_uses_original_failure_and_does_not_credit_a_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    goal = _goal_intent()
    journal, repo, _ = campaign(
        tmp_path,
        goal=goal,
        initial_phase="regression",
        maximum_runs=7,
        recovery_digest=_RECOVERY_DIGEST,
    )
    run_id, target = admit_phase(journal, repo, phase="regression", recoverable=True)
    settle(journal, repo, run_id, target, exit_code=1)
    detail = journal.read_view().required_run_detail(run_id)
    baseline = measured_progress(goal, None, detail)
    marker = regression_recovery(detail)
    assert marker and baseline.unmet == ("regression",)
    choice = decision(journal, next_phase="review", recovery=marker).model_copy(
        update={"goal_progress": baseline}
    )
    retained = journal.commit_agent_campaign_decision(choice)
    inspection = inspect_recovery(
        retained, (detail,), approved=True, now=baseline.last_gain_at + timedelta(seconds=30)
    )
    assert inspection.action == "decide" and inspection.next_phase is None
    assert journal.read_view().revision == retained.journal_revision
    review_context = phase_target(journal, ordinal=2).agent_repair
    assert review_context is not None
    context = {
        "candidate_identity": "candidate",
        "scope_identity": "scope",
        "write_roots": ["code.py"],
        "campaign": review_context.observation(
            maximum_review_passes=2, regression=("regression",), verification=("verification",)
        ),
        "goal": goal_context(goal, baseline, None),
        "regression_feedback": regression_feedback_context(detail, marker),
    }
    with monkeypatch.context() as clock:
        clock.setattr(
            "oh_goon.runtime.journal.utc_now", lambda: baseline.last_gain_at + timedelta(seconds=30)
        )
        with pytest.raises(JournalConflict, match="no-progress"):
            _admit_review(journal, repo, _PRIMARY, "second", goal_data=json.dumps(context))
    tampered = {**context, "goal": {**goal_context(goal, baseline, None), "unmet": []}}
    with pytest.raises(JournalConflict, match="measured progress"):
        _admit_review(journal, repo, _PRIMARY, "second", goal_data=json.dumps(tampered))
    step = _admit_review(journal, repo, _PRIMARY, "second", goal_data=json.dumps(context))
    proposal = AgentGoalProposal(
        action="repair", milestone="Repair first check", check_ids=baseline.unmet
    )
    review = _recovery_review("candidate").model_copy(update={"goal_proposal": proposal})
    settle(journal, repo, "second", step, record=review)
    forward = decision(journal, decision_id="adjudicate", next_phase="adjudicate").model_copy(
        update={"goal_proposal": proposal}
    )
    with pytest.raises(JournalConflict, match="wrong phase"):
        journal.commit_agent_campaign_decision(
            forward.model_copy(update={"goal_progress": baseline})
        )
    with pytest.raises(JournalConflict, match="reviewer proposal"):
        journal.commit_agent_campaign_decision(
            forward.model_copy(
                update={"goal_proposal": proposal.model_copy(update={"milestone": "invented"})}
            )
        )
    assert journal.commit_agent_campaign_decision(forward).records[-1].fact == forward


def test_provider_switch_binds_failure_successor_and_convergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal, repo, _ = campaign(
        tmp_path, maximum_runs=4, provider_routes=_ROUTES, recovery_digest=_RECOVERY_DIGEST
    )
    with pytest.raises(JournalConflict, match="provider route"):
        _admit_review(journal, repo, _BACKUP)
    target = _admit_review(journal, repo, _PRIMARY)
    settle(journal, repo, "campaign", target, exit_code=2, provider_failure=_REFUSAL)
    view = journal.read_view()
    failed = view.required_run_detail("campaign")
    switch = provider_switch_for(view.campaign("campaign"), failed, successor_run_id="new")
    assert switch is not None
    assert switch.from_digest == _ROUTES[0] and switch.to_digest == _ROUTES[1]
    choice = decision(journal, next_phase="review").model_copy(update={"provider_switch": switch})
    for forged in (
        switch.model_copy(update={"physical_execution_id": "unrelated"}),
        switch.model_copy(update={"to_digest": _ROUTES[2]}),
        switch.model_copy(update={"not_before": switch.not_before - timedelta(seconds=1)}),
    ):
        with pytest.raises(JournalConflict, match="settled provider failure"):
            journal.commit_agent_campaign_decision(
                choice.model_copy(update={"provider_switch": forged})
            )
    committed = journal.commit_agent_campaign_decision(choice)
    assert journal.commit_agent_campaign_decision(choice) == committed
    assert committed.intent is not None
    assert journal.read_view().campaign_run_owner("new") == "campaign"
    with pytest.raises(JournalConflict, match="reserved"):
        journal.begin_agent_campaign(
            committed.intent.model_copy(update={"campaign_id": "new"}),
            recovery_digest=_RECOVERY_DIGEST,
        )
    with pytest.raises(JournalConflict, match="predecessor"):
        journal.commit_agent_campaign_decision(choice.model_copy(update={"decision_id": "other"}))
    with monkeypatch.context() as clock:
        clock.setattr(
            "oh_goon.runtime.journal.utc_now", lambda: switch.not_before - timedelta(microseconds=1)
        )
        with pytest.raises(JournalConflict, match="time bounds"):
            _admit_review(journal, repo, _BACKUP, "new")
    time.sleep(max(0.0, (switch.not_before - utc_now()).total_seconds()))
    with pytest.raises(JournalConflict, match="provider route"):
        _admit_review(journal, repo, _LAST, "new")
    with pytest.raises(JournalConflict, match="authorized Run"):
        _admit_review(journal, repo, _BACKUP, "other")
    with pytest.raises(JournalConflict, match="original review"):
        _admit_review(journal, repo, _BACKUP, "new", changed=True)
    assert journal.agent_campaign("campaign") == committed
    replacement = _admit_review(journal, repo, _BACKUP, "new")
    settle(journal, repo, "new", replacement, record=_recovery_review("candidate", clean=True))
    journal.commit_agent_campaign_decision(decision(journal, decision_id="verify"))
    run_id, target = admit_phase(journal, repo, ordinal=3, phase="verification")
    settle(journal, repo, run_id, target)
    journal.commit_agent_campaign_decision(
        decision(journal, decision_id="complete", stop=AgentRepairStopReason.CONVERGED)
    )
    reopened = Journal(LocalDatabase(tmp_path / "state.db")).agent_campaign_result("campaign")
    assert reopened.converged and reopened.campaign_journal is not None
    assert reopened.admitted_run_ids == ("campaign", "new", "phase-3")
    assert reopened.attempts[0].operations == failed.operations
    assert provider_switch_for(reopened.campaign_journal, failed, successor_run_id="new") == switch
    report = project_agent_campaign(
        "campaign", reopened.attempts, campaign=reopened.campaign_journal
    )
    assert report["result"] == "converged"
    assert report["runs"][0]["outcome"] == "ATTENTION_REQUIRED"
    assert report["runs"][0]["recorded_steps"][0]["attempts"][0][
        "provider_failure"
    ] == _REFUSAL.model_dump(mode="json")
    # A projection must independently reconcile the switch against the exact
    # original attempt, even if the terminal decision claims convergence.
    forged_decision = choice.model_copy(
        update={"provider_switch": switch.model_copy(update={"operation_id": "unrelated"})}
    )
    forged_readback = reopened.campaign_journal.model_copy(
        update={
            "records": tuple(
                row.model_copy(update={"fact": forged_decision}) if row.fact == choice else row
                for row in reopened.campaign_journal.records
            )
        }
    )
    assert (
        project_agent_campaign("campaign", reopened.attempts, campaign=forged_readback)["result"]
        == "incomplete"
    )


@pytest.mark.parametrize("reason", ["ambiguous", "tools", "exhausted", "unapproved", "foreign-api"])
def test_provider_refusal_is_not_implicit_permission(tmp_path: Path, reason: str) -> None:
    journal, repo, _ = campaign(
        tmp_path,
        maximum_runs=2 if reason == "exhausted" else 4,
        recovery_digest=_RECOVERY_DIGEST,
        provider_routes=() if reason == "unapproved" else _ROUTES,
    )
    target = _admit_review(journal, repo, _PRIMARY)
    failure = _REFUSAL
    if reason == "ambiguous":
        failure = ProviderFailureEvidence(
            origin="provider",
            kind="unknown",
            stage="response_headers",
            acceptance="unknown",
            http_status=503,
            tool_effects="not_applicable",
        )
    elif reason == "tools":
        failure = _REFUSAL.model_copy(update={"tool_effects": "reported"})
    elif reason == "foreign-api":
        failure = _REFUSAL.model_copy(update={"rejection_code": "rate_limit_error"})
    settle(journal, repo, "campaign", target, exit_code=2, provider_failure=failure)
    view = journal.read_view()
    assert (
        provider_switch_for(
            view.campaign("campaign"), view.required_run_detail("campaign"), successor_run_id="new"
        )
        is None
    )
    with pytest.raises(JournalConflict):
        journal.commit_agent_campaign_decision(decision(journal, next_phase="review"))
    assert journal.read_view().revision == view.revision


def test_provider_stop_before_replacement_prevents_admission(tmp_path: Path) -> None:
    journal, repo, _ = campaign(
        tmp_path, maximum_runs=4, provider_routes=_ROUTES, recovery_digest=_RECOVERY_DIGEST
    )
    target = _admit_review(journal, repo, _PRIMARY)
    unavailable = ProviderFailureEvidence(
        origin="transport",
        kind="pre_send_unavailable",
        stage="before_send",
        acceptance="not_sent",
        tool_effects="not_applicable",
    )
    settle(journal, repo, "campaign", target, exit_code=2, provider_failure=unavailable)
    view = journal.read_view()
    switch = provider_switch_for(
        view.campaign("campaign"), view.required_run_detail("campaign"), successor_run_id="new"
    )
    assert switch is not None
    journal.commit_agent_campaign_decision(
        decision(journal, next_phase="review").model_copy(update={"provider_switch": switch})
    )
    journal.commit_agent_campaign_decision(
        decision(journal, decision_id="stop", stop=AgentRepairStopReason.CANCELLED)
    )
    with pytest.raises(JournalConflict, match="terminal decision"):
        _admit_review(journal, repo, _BACKUP, "new")
    assert journal.read_view().run_detail("new") is None
    assert journal.agent_campaign_result("campaign").admitted_run_ids == ("campaign",)


def _recovery_adjudication() -> AgentAdjudicationRecord:
    return AgentAdjudicationRecord.model_validate(
        {
            "candidate_identity": "candidate",
            "scope_identity": "scope",
            "dispositions": (
                {
                    "reviewer": "review",
                    "finding_id": "defect",
                    "decision": "repair",
                    "rationale": "Confirmed native failure",
                },
            ),
            "queue": (
                {
                    "queue_id": "repair-defect",
                    "findings": ({"reviewer": "review", "finding_id": "defect"},),
                    "rationale": "Repair the current failed candidate",
                    "regression_expectation": "The native check passes",
                },
            ),
        }
    )


@pytest.mark.parametrize("added_path", (False, True))
def test_recovered_regression_decision_preserves_failed_run_and_reopens_convergence(
    tmp_path: Path,
    added_path: bool,
) -> None:
    final_scope = "scope-after-created-path" if added_path else "scope"
    journal, repository, _ = campaign(
        tmp_path,
        initial_phase="regression",
        maximum_runs=7,
        write_roots=("code.py", "added.py") if added_path else ("code.py",),
    )
    phases = (
        ("regression", "candidate", "scope", 1, 1, None),
        ("review", "candidate", "scope", 2, 0, _recovery_review("candidate")),
        ("adjudicate", "candidate", "scope", 2, 0, _recovery_adjudication()),
        ("repair", "candidate", "scope", 2, 0, None),
        ("regression", "after", final_scope, 2, 0, None),
        (
            "review",
            "after",
            final_scope,
            3,
            0,
            _recovery_review(
                "after",
                clean=True,
                scope=final_scope,
                reviewed_paths=("repo/code.py", "repo/added.py")
                if added_path
                else ("repo/code.py",),
            ),
        ),
        ("verification", "after", final_scope, 3, 0, None),
    )
    for index, (phase, candidate, scope, review_pass, code, record) in enumerate(phases):
        run_id, target = admit_phase(
            journal,
            repository,
            ordinal=index + 1,
            phase=phase,
            candidate=candidate,
            scope=scope,
            review_pass=review_pass,
            recoverable=index == 0,
        )
        settle(
            journal,
            repository,
            run_id,
            target,
            exit_code=code,
            record=record,
            worktree_files_after=("added.py",) if added_path and phase == "repair" else (),
        )
        if index + 1 < len(phases):
            marker = regression_recovery(journal.read_view().required_run_detail(run_id))
            journal.commit_agent_campaign_decision(
                decision(
                    journal,
                    decision_id=f"advance-{index}",
                    next_phase=phases[index + 1][0],
                    candidate=phases[index + 1][1],
                    scope=phases[index + 1][2],
                    recovery=marker,
                )
            )
    terminal = decision(
        journal,
        stop=AgentRepairStopReason.CONVERGED,
        decision_id="converged",
        candidate="after",
        scope=final_scope,
    )
    journal.commit_agent_campaign_decision(terminal)
    original = journal.read_view().required_run_detail("campaign")
    assert original.outcome.value != "SUCCESS"
    original_evidence = original.operations[0].evidence
    assert isinstance(original_evidence, FleetPlanOperationEvidence)
    assert original_evidence.plan is not None
    assert original_evidence.plan.steps[0].settlement.outcome == "FAILED"
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    result = reopened.agent_campaign_result("campaign")
    assert result.converged and result.admitted_run_ids == (
        "campaign",
        "second",
        "phase-3",
        "phase-4",
        "phase-5",
        "phase-6",
        "phase-7",
    )
    assert reopened.read_view().required_run_detail("campaign") == original
    if added_path:
        assert result.campaign_journal is not None
        assert result.campaign_journal.phases[3].context.scope_identity == "scope"
        assert result.campaign_journal.phases[4].context.scope_identity == final_scope
        assert result.campaign_journal.terminal_decision is not None
        assert result.campaign_journal.terminal_decision.scope_identity == final_scope


@pytest.mark.parametrize("forgery", ("missing", "operation", "physical", "candidate", "scope"))
def test_regression_recovery_is_accepted_before_successor_effect_only_for_exact_result(
    tmp_path: Path, forgery: str
) -> None:
    journal, repository, _ = campaign(tmp_path, initial_phase="regression")
    run_id, target = admit_phase(journal, repository, phase="regression", recoverable=True)
    settle(journal, repository, run_id, target, exit_code=1)
    marker = regression_recovery(journal.read_view().required_run_detail(run_id))
    assert marker is not None
    if forgery == "missing":
        marker = None
    elif forgery == "physical":
        marker = marker.model_copy(
            update={
                "feedback": (
                    marker.feedback[0].model_copy(
                        update={"physical_execution_id": "foreign-process"}
                    ),
                )
            }
        )
    else:
        key = {
            "operation": "operation_id",
            "candidate": "candidate_identity",
            "scope": "scope_identity",
        }[forgery]
        marker = marker.model_copy(update={key: "foreign"})
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="safely settled regression recovery"):
        journal.commit_agent_campaign_decision(
            decision(journal, next_phase="review", recovery=marker)
        )
    assert journal.read_view().revision == before
    assert journal.read_view().run_detail("second") is None


@pytest.mark.parametrize("forgery", ("missing", "text", "candidate", "run"))
def test_new_agent_phase_cannot_replace_committed_regression_feedback(
    tmp_path: Path, forgery: str
) -> None:
    journal, repository, _ = campaign(tmp_path, initial_phase="regression")
    run_id, target = admit_phase(journal, repository, phase="regression", recoverable=True)
    settle(journal, repository, run_id, target, exit_code=1)
    detail = journal.read_view().required_run_detail(run_id)
    marker = regression_recovery(detail)
    assert marker is not None
    feedback = regression_feedback_context(detail, marker)
    journal.commit_agent_campaign_decision(
        decision(journal, next_phase="review", next_step_ids=("review", "agent"), recovery=marker)
    )
    correct = json.dumps({"regression_feedback": feedback})
    changed = json.loads(correct)
    if forgery == "missing":
        changed = {}
    elif forgery == "text":
        changed["regression_feedback"]["feedback"][0]["text"] = "different failure"
    elif forgery == "candidate":
        changed["regression_feedback"]["candidate_identity"] = "foreign-candidate"
    else:
        changed["regression_feedback"]["fleet_run_id"] = "foreign-run"
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="regression feedback"):
        admit_phase(
            journal,
            repository,
            ordinal=2,
            phase="review",
            review_pass=2,
            with_agent=True,
            agent_context=json.dumps(changed),
        )
    assert journal.read_view().revision == before
    assert journal.read_view().run_detail("second") is None
    admitted, _ = admit_phase(
        journal,
        repository,
        ordinal=2,
        phase="review",
        review_pass=2,
        with_agent=True,
        agent_context=correct,
    )
    assert admitted == "second"


def test_blocking_unstarted_selection_must_preserve_original_phase_membership(
    tmp_path: Path,
) -> None:
    journal, _, _ = campaign(tmp_path)
    terminal = decision(journal, stop=AgentRepairStopReason.EXECUTION_UNRESOLVED)
    selected = AgentCampaignUnstartedSelection(
        selected_run_id="campaign",
        phase_ordinal=1,
        phase="repair",
        selected_step_ids=("unselected",),
    )
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="original selected phase/Step membership"):
        journal.commit_agent_campaign_decision(
            terminal.model_copy(update={"unstarted_selection": selected})
        )
    assert journal.read_view().revision == before
    selected = selected.model_copy(update={"phase": "review", "selected_step_ids": ("review",)})
    terminal = terminal.model_copy(update={"unstarted_selection": selected})
    journal.commit_agent_campaign_decision(terminal)
    committed = journal.agent_campaign("campaign").terminal_decision
    assert committed is not None
    assert committed.unstarted_selection == selected


def test_redaction_expansion_retains_bounded_idempotent_canonical_diagnostic(
    tmp_path: Path,
) -> None:
    journal, _, _ = campaign(tmp_path)
    message = "token=x " * (MAX_AGENT_CAMPAIGN_MESSAGE_CHARS // len("token=x "))
    assert len(message) <= MAX_AGENT_CAMPAIGN_MESSAGE_CHARS
    terminal = AgentCampaignDecision.model_validate(
        {
            **decision(journal, stop=AgentRepairStopReason.CANCELLED).model_dump(),
            "message": message,
        }
    )
    committed = journal.commit_agent_campaign_decision(terminal)
    retained = committed.terminal_decision
    assert retained is not None
    assert retained.message == TRUNCATED_AGENT_CAMPAIGN_MESSAGE
    assert len(retained.message) <= MAX_AGENT_CAMPAIGN_MESSAGE_CHARS
    assert "token=x" not in committed.model_dump_json()
    before = journal.read_view().revision
    assert journal.commit_agent_campaign_decision(terminal) == committed
    assert journal.read_view().revision == before
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    assert reopened.agent_campaign_result("campaign").message == TRUNCATED_AGENT_CAMPAIGN_MESSAGE
    assert reopened.commit_agent_campaign_decision(terminal).terminal_decision == retained
    assert reopened.read_view().revision == before


@pytest.mark.parametrize(
    "contradiction",
    [
        "failed",
        "missing_attempt",
        "different_step",
        "phase_campaign",
    ],
)
def test_test_passed_publication_requires_its_accepted_native_test(
    tmp_path: Path, contradiction: str
) -> None:
    initial_phase = "test" if contradiction != "phase_campaign" else "review"
    journal, repository, _ = campaign(
        tmp_path, initial_phase=initial_phase, failure_driven=contradiction != "phase_campaign"
    )
    run_id, target = admit_phase(
        journal, repository, phase=initial_phase, failure_driven=contradiction != "phase_campaign"
    )
    settle(
        journal,
        repository,
        run_id,
        target,
        exit_code=17 if contradiction == "failed" else 0,
        attempts=contradiction != "missing_attempt",
    )
    terminal = decision(
        journal,
        stop=AgentRepairStopReason.TEST_PASSED,
        passed_test_step_id="different" if contradiction == "different_step" else initial_phase,
    )
    if contradiction != "phase_campaign":
        terminal = terminal.model_copy(update={"candidate_identity": None, "scope_identity": None})
    before = journal.read_view().revision
    with pytest.raises(JournalConflict, match="exact accepted native test"):
        journal.commit_agent_campaign_decision(terminal)
    assert journal.read_view().revision == before
    assert journal.agent_campaign("campaign").terminal_decision is None


@pytest.mark.parametrize("prior_cleanup", ["VERIFIED", "UNVERIFIED"])
def test_test_passed_reference_preserves_prior_failure_and_requires_all_cleanup(
    tmp_path: Path, prior_cleanup: Literal["VERIFIED", "UNVERIFIED"]
) -> None:
    journal, repository, _ = campaign(tmp_path, initial_phase="test", failure_driven=True)
    run_id, target = admit_phase(journal, repository, phase="test", failure_driven=True)
    settle(
        journal,
        repository,
        run_id,
        target,
        exit_code=17,
        settlement=PlanStepSettlementEvidence(
            outcome="INCOMPLETE", cleanup="UNVERIFIED", reason="CLEANUP_UNVERIFIED"
        )
        if prior_cleanup == "UNVERIFIED"
        else None,
    )
    journal.commit_agent_campaign_decision(
        decision(journal, next_phase="repair", next_step_ids=("test", "agent")).model_copy(
            update={"candidate_identity": None, "scope_identity": None}
        )
    )
    run_id, target = admit_phase(journal, repository, ordinal=2, phase="test", failure_driven=True)
    settle(journal, repository, run_id, target)
    terminal = decision(
        journal,
        stop=AgentRepairStopReason.TEST_PASSED,
        passed_test_step_id="test",
        decision_id="terminal",
    ).model_copy(update={"candidate_identity": None, "scope_identity": None})
    if prior_cleanup == "UNVERIFIED":
        before = journal.read_view().revision
        with pytest.raises(JournalConflict, match="settled cleanup"):
            journal.commit_agent_campaign_decision(terminal)
        assert journal.read_view().revision == before
        assert journal.agent_campaign("campaign").terminal_decision is None
        return
    journal.commit_agent_campaign_decision(terminal)
    reopened = Journal(LocalDatabase(tmp_path / "state.db"))
    receipt = reopened.agent_campaign_result("campaign")
    assert receipt.test_passed
    assert receipt.campaign_journal is not None
    assert receipt.campaign_journal.terminal_decision is not None
    assert receipt.campaign_journal.terminal_decision.passed_test_step_id == "test"
    original_evidence = receipt.attempts[0].operations[0].evidence
    assert isinstance(original_evidence, FleetPlanOperationEvidence)
    assert original_evidence.plan is not None
    assert original_evidence.plan.steps[0].settlement.outcome == "FAILED"


def test_test_passed_reference_is_mandatory_only_for_that_decision(tmp_path: Path) -> None:
    journal, _, _ = campaign(tmp_path)
    with pytest.raises(ValueError, match="accepted native test reference"):
        decision(journal, stop=AgentRepairStopReason.TEST_PASSED)
    with pytest.raises(ValueError, match="accepted native test reference"):
        decision(journal, stop=AgentRepairStopReason.CANCELLED, passed_test_step_id="test")


def test_convergence_consumes_canonical_service_completion_before_publication(
    tmp_path: Path,
) -> None:
    journal, repository, _ = campaign(tmp_path)
    run_id, target = admit_phase(journal, repository)
    settlement = PlanStepSettlementEvidence(
        outcome="SUCCESS",
        cleanup="VERIFIED",
        reason="ACCEPTED_SERVICE_COMPLETION",
        observed_returncode=-15,
    )
    settle(
        journal,
        repository,
        run_id,
        target,
        settlement=settlement,
        record=_recovery_review("candidate", clean=True),
    )
    journal.commit_agent_campaign_decision(decision(journal))
    run_id, target = admit_phase(journal, repository, ordinal=2, phase="verification")
    settle(journal, repository, run_id, target)
    terminal = decision(journal, stop=AgentRepairStopReason.CONVERGED, decision_id="converge")
    journal.commit_agent_campaign_decision(terminal)
    assert journal.agent_campaign_result("campaign").converged
