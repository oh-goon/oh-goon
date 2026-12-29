from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from oh_goon.core.errors import InvalidRunTransition, PiSessionBusy
from oh_goon.core.execution_lifecycle_validation import pi_writer_cleanup_unverified
from oh_goon.core.fleet_plan_projection import fleet_plan_logical_slot
from oh_goon.core.models.agent_campaign_control import (
    AgentCampaignControlReceipt,
    AgentCampaignControlRequest,
)
from oh_goon.core.models.agent_providers import (
    NoPersistentPiSession,
    PiNativeConfigurationMismatch,
    PiSessionCleanupUnverified,
    PiSessionHistoryUnqualified,
    PiSessionIdentityMismatch,
    PiSessionSettlementUncertain,
    PiSessionUnavailable,
)
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignPhase,
    AgentCampaignReadback,
    AgentCampaignRecord,
    AgentRepairStopReason,
)
from oh_goon.core.models.fleet import OperationState
from oh_goon.core.models.operation import OperationReport
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_admission import fleet_readmission_parent
from oh_goon.core.models.run_events import (
    FleetRunEvent,
    PiSessionContinuationOrigin,
    PiSessionRetirementRequestedEvent,
    PiSessionWriterObservedEvent,
    PiSessionWriterReservedEvent,
    RepositoryCompletedEvent,
    RunAdmittedEvent,
    RunCancelledEvent,
    RunCompletedEvent,
    RunFailedEvent,
    StepSucceededEvent,
)
from oh_goon.core.models.target import FleetPlanTarget, OperationTarget
from oh_goon.core.product_identity import operation_intent_key, repository_id
from oh_goon.core.result_lifecycle import result_freshness
from oh_goon.core.run_projection import project_fleet_run_detail
from oh_goon.core.vocabulary import FleetRunEventType, OperationAction, ResultFreshness
from oh_goon.runtime.journal_facts import (
    AgentCampaignCommitted,
    CampaignControlCommitted,
    CampaignControllerCommitted,
    EffectAcknowledgementCommitted,
    EffectReconciliationCommitted,
    FleetOperationCommitted,
    JournalEntry,
    OperationCommitted,
    OperationFact,
    RunEventCommitted,
    SupervisionCommitted,
)


def _operation_facts(entries: tuple[JournalEntry, ...]) -> tuple[OperationFact, ...]:
    return tuple(
        entry
        for entry in entries
        if isinstance(entry, (OperationCommitted, FleetOperationCommitted))
    )


@dataclass(frozen=True, slots=True)
class _RepositoryIndexes:
    timelines: Mapping[str, tuple[OperationFact, ...]]
    reconciliations: Mapping[str, tuple[EffectReconciliationCommitted, ...]]
    exact_positions: Mapping[tuple[str, tuple[str, str]], int]
    family_positions: Mapping[tuple[str, OperationAction], int]


def _build_repository_indexes(
    entries: tuple[JournalEntry, ...],
    operation_facts: tuple[OperationFact, ...],
) -> _RepositoryIndexes:
    timelines: dict[str, list[OperationFact]] = {}
    reconciliations: dict[str, list[EffectReconciliationCommitted]] = {}
    for operation_entry in operation_facts:
        if (
            isinstance(operation_entry.report.target, FleetPlanTarget)
            and operation_entry.report.target.application is not None
        ):
            continue
        timelines.setdefault(operation_entry.report.repository.subject_id, []).append(
            operation_entry
        )
    for entry in entries:
        if isinstance(entry, EffectReconciliationCommitted):
            reconciliations.setdefault(entry.evidence.effect.repository.subject_id, []).append(
                entry
            )

    timeline_index = {key: tuple(value) for key, value in timelines.items()}
    reconciliation_index = {key: tuple(value) for key, value in reconciliations.items()}
    exact_positions: dict[tuple[str, tuple[str, str]], int] = {}
    family_positions: dict[tuple[str, OperationAction], int] = {}
    for repo_id, timeline in timeline_index.items():
        for index, entry in enumerate(timeline):
            exact_positions[
                (
                    repo_id,
                    operation_intent_key(
                        entry.report.capability.capability_id, entry.report.target
                    ),
                )
            ] = index
            family_positions[(repo_id, entry.report.action)] = index

    return _RepositoryIndexes(
        timelines=MappingProxyType(timeline_index),
        reconciliations=MappingProxyType(reconciliation_index),
        exact_positions=MappingProxyType(exact_positions),
        family_positions=MappingProxyType(family_positions),
    )


def _build_readmission_index(
    run_details_by_id: Mapping[str, FleetRunDetail],
) -> Mapping[str, str]:
    child_by_parent: dict[str, str] = {}
    for run_id, detail in run_details_by_id.items():
        parent = fleet_readmission_parent(detail.execution)
        if parent is None:
            continue
        existing_child = child_by_parent.get(parent)
        if existing_child is not None and existing_child != run_id:
            raise InvalidRunTransition(
                "Journal invariant violated: one Fleet run has multiple re-admission children"
            )
        child_by_parent[parent] = run_id
    return MappingProxyType(child_by_parent)


_TERMINAL_RUN_EVENTS = (RunCompletedEvent, RunCancelledEvent, RunFailedEvent)


def pi_session_recorded_writer(events: Sequence[FleetRunEvent]) -> PiSessionWriterReservedEvent:
    writer = next((item for item in events if isinstance(item, PiSessionWriterReservedEvent)), None)
    if writer is None:
        raise NoPersistentPiSession("Selected prior Run has no persistent Pi writer")
    return writer


def require_latest_pi_writer(
    writer: PiSessionWriterReservedEvent,
    events_by_run: Mapping[str, Sequence[FleetRunEvent]],
    writer_heads: Mapping[str, PiSessionWriterReservedEvent],
) -> None:
    head = writer_heads.get(writer.storage_id)
    if head is None:
        raise InvalidRunTransition("Missing original Pi writer lineage head")
    if not any(isinstance(item, _TERMINAL_RUN_EVENTS) for item in events_by_run[head.fleet_run_id]):
        raise PiSessionBusy("Selected Pi session still has an active writer")
    if head != writer:
        raise PiSessionUnavailable("Selected Pi session has a newer writer reservation")


def pi_session_predecessor(
    prior_run_id: str,
    admission: RunAdmittedEvent,
    events_by_run: Mapping[str, Sequence[FleetRunEvent]],
    writer_heads: Mapping[str, PiSessionWriterReservedEvent],
) -> tuple[PiSessionWriterReservedEvent, PiSessionWriterObservedEvent]:
    """Resolve one accepted predecessor at the exact existing Journal cut."""
    events = events_by_run.get(prior_run_id, ())
    if prior_run_id == admission.fleet_run_id:
        raise NoPersistentPiSession("Selected prior Run has no persistent Pi writer")
    prior = pi_session_recorded_writer(events)
    previous = events[0]
    if (
        not isinstance(previous, RunAdmittedEvent)
        or len(previous.targets) != 1
        or len(previous.repository_admissions) != 1
    ):
        raise InvalidRunTransition("Missing original Pi repository admission")
    if (
        len(admission.targets) != 1
        or len(admission.repository_admissions) != 1
        or admission.targets[0].repository_id != previous.targets[0].repository_id
        or admission.targets[0].path != previous.targets[0].path
        or admission.repository_admissions[0].source_authority.subject_instance_id
        != previous.repository_admissions[0].source_authority.subject_instance_id
    ):
        raise PiSessionIdentityMismatch(
            "Selected Pi session belongs to a different repository subject"
        )
    require_latest_pi_writer(prior, events_by_run, writer_heads)
    if any(isinstance(item, PiSessionRetirementRequestedEvent) for item in events):
        raise PiSessionUnavailable("Selected Pi session is retired or pending retirement")
    old_target, new_target = previous.target, admission.target
    if (
        not isinstance(old_target, FleetPlanTarget)
        or not isinstance(new_target, FleetPlanTarget)
        or old_target.plan.native_agent is None
        or new_target.plan.native_agent is None
        or old_target.plan.native_agent.executable_sha256
        != new_target.plan.native_agent.executable_sha256
        or old_target.plan.native_agent.pi_runtime != new_target.plan.native_agent.pi_runtime
    ):
        raise PiNativeConfigurationMismatch(
            "Selected Pi session has a different native implementation"
        )
    return prior, pi_session_qualified_observation(prior, events)


def pi_session_qualified_observation(
    prior: PiSessionWriterReservedEvent, events: Sequence[FleetRunEvent]
) -> PiSessionWriterObservedEvent:
    observed = next(
        (
            item
            for item in events[prior.sequence :]
            if isinstance(item, PiSessionWriterObservedEvent)
            and item.reservation_sequence == prior.sequence
        ),
        None,
    )
    if observed is None and pi_writer_cleanup_unverified(prior, events):
        raise PiSessionCleanupUnverified("Original Pi writer cleanup is unverified")
    if observed is None or observed.observation.persistence != "observed":
        raise PiSessionSettlementUncertain(
            "Selected Pi session has no qualified persistence observation"
        )
    if observed.observation.file is None or observed.observation.file.sha256 is None:
        raise PiSessionHistoryUnqualified(
            "Selected Pi session has no qualified persistence observation"
        )
    accepted = next(
        (
            item
            for item in events[observed.sequence :]
            if isinstance(item, StepSucceededEvent)
            and (item.repository_id, item.operation_id, item.step_id)
            == (prior.repository_id, prior.operation_id, prior.step_id)
        ),
        None,
    )
    if accepted is None or not any(
        isinstance(item, RepositoryCompletedEvent) and item.operation_id == prior.operation_id
        for item in events[accepted.sequence :]
    ):
        raise PiSessionSettlementUncertain(
            "Selected Pi session has no accepted original Agent result"
        )
    return observed


def pi_session_origin_observation(
    origin: PiSessionContinuationOrigin,
    events_by_run: Mapping[str, Sequence[FleetRunEvent]],
) -> PiSessionWriterObservedEvent:
    events = events_by_run.get(origin.prior_run_id, ())
    if 1 <= origin.observation_sequence <= len(events):
        event = events[origin.observation_sequence - 1]
        if (
            isinstance(event, PiSessionWriterObservedEvent)
            and event.sequence == origin.observation_sequence
            and event.reservation_sequence == origin.reservation_sequence
        ):
            return event
    raise InvalidRunTransition("Missing original Pi continuation observation")


def require_pi_continuation_observation(
    event: PiSessionWriterObservedEvent, predecessor: PiSessionWriterObservedEvent
) -> None:
    """An observed successor may advance a leaf within the original file and session."""
    result, previous = event.observation, predecessor.observation
    if result.persistence == "observed" and (
        result.session_id != previous.session_id
        or result.file is None
        or result.file.sha256 is None
        or previous.file is None
        or (result.file.device, result.file.inode) != (previous.file.device, previous.file.inode)
    ):
        raise InvalidRunTransition("Pi continuation observation changed original session identity")


def _index_pi_session_writer(
    event: PiSessionWriterReservedEvent,
    history: Sequence[FleetRunEvent],
    events_by_run: Mapping[str, Sequence[FleetRunEvent]],
    writer_heads: dict[str, PiSessionWriterReservedEvent],
) -> None:
    origin = event.continuation
    if origin is None:
        if event.storage_id in writer_heads:
            raise InvalidRunTransition("Journal invariant violated: duplicate Pi writer origin")
    else:
        admission = history[0]
        if not isinstance(admission, RunAdmittedEvent):
            raise InvalidRunTransition("Journal invariant violated: missing Pi Run admission")
        try:
            prior, observed = pi_session_predecessor(
                origin.prior_run_id, admission, events_by_run, writer_heads
            )
        except (PiSessionBusy, PiSessionUnavailable) as exc:
            raise InvalidRunTransition(
                "Journal invariant violated: unqualified Pi predecessor"
            ) from exc
        if (
            prior.storage_id != event.storage_id
            or prior.sequence != origin.reservation_sequence
            or observed.sequence != origin.observation_sequence
        ):
            raise InvalidRunTransition("Journal invariant violated: Pi predecessor changed")
    writer_heads[event.storage_id] = event


def _index_campaign_controller(
    entry: CampaignControllerCommitted,
    campaigns: Mapping[str, list[AgentCampaignRecord]],
    controllers: dict[str, CampaignControllerCommitted],
) -> None:
    binding = entry.fact
    history = campaigns.get(binding.campaign_id)
    if not history or history[-1].revision != binding.expected_revision:
        raise InvalidRunTransition("Campaign controller predecessor mismatch")
    latest = history[-1].fact
    if isinstance(latest, AgentCampaignDecision) and latest.stop_reason is not None:
        raise InvalidRunTransition("Campaign controller follows terminal decision")
    predecessor = controllers.get(binding.campaign_id)
    if predecessor is None:
        if (
            binding.previous_controller_revision != 0
            or len(history) != 1
            or not isinstance(latest, AgentCampaignIntent)
            or history[0].session_id != entry.session_id
            or history[0].revision + 1 != entry.revision
        ):
            raise InvalidRunTransition("Campaign recovery lacks original controller binding")
    elif (
        predecessor.revision != binding.previous_controller_revision
        or predecessor.fact.recovery_digest != binding.recovery_digest
        or predecessor.session_id == entry.session_id
        or predecessor.fact.birth == binding.birth
        or predecessor.fact.birth.boot_id != binding.birth.boot_id
        or predecessor.fact.pid_namespace != binding.pid_namespace
    ):
        raise InvalidRunTransition("Campaign controller transfer changed its original authority")
    controllers[binding.campaign_id] = entry


def campaign_control_error(
    campaign: AgentCampaignReadback, request: AgentCampaignControlRequest
) -> str | None:
    """Validate the exact operator preview for a new request or its historical cut."""
    if campaign.controller_revision is None:
        return "Campaign lacks an original supervised controller"
    if (
        request.expected_revision != campaign.operator_revision
        or request.authority_token != campaign.operator_token
    ):
        return "Campaign control preview is stale or belongs to another campaign"
    if request.action not in campaign.control_actions:
        return "Campaign does not accept this action at the current revision"
    return None


def _index_campaign_control(
    entry: CampaignControlCommitted,
    campaigns: Mapping[str, list[AgentCampaignRecord]],
    controllers: Mapping[str, CampaignControllerCommitted],
    controls: dict[str, list[AgentCampaignControlReceipt]],
    run_events: Mapping[str, list[FleetRunEvent]],
    stopped_at: int,
) -> None:
    receipt = entry.fact.receipt
    campaign_id = receipt.campaign_id
    owner = controllers.get(campaign_id)
    history = campaigns.get(campaign_id)
    prior = controls.setdefault(campaign_id, [])
    if (
        not history
        or owner is None
        or receipt.revision != entry.revision
        or any(item.request_id == receipt.request_id for item in prior)
    ):
        raise InvalidRunTransition("Campaign control lost its controller or request identity")
    current = AgentCampaignReadback(
        campaign_id=campaign_id,
        journal_revision=entry.revision - 1,
        records=tuple(history),
        controller_revision=owner.revision,
        supervision_stop_revision=stopped_at if history[0].revision < stopped_at else None,
        controls=tuple(prior),
    )
    if error := campaign_control_error(current, receipt):
        raise InvalidRunTransition(error)
    active = None
    if current.phases:
        run_id = current.phases[-1].fleet_run_id
        events = run_events.get(run_id)
        if not events:
            raise InvalidRunTransition("Campaign control lacks its original Run")
        if not any(isinstance(event, _TERMINAL_RUN_EVENTS) for event in events):
            active = run_id
    if receipt.active_run_id != active or (active is not None and receipt.action == "resume"):
        raise InvalidRunTransition("Campaign control differs from its original active Run")
    prior.append(receipt)


@dataclass(frozen=True, slots=True)
class CurrentFleetPlanOperation:
    revision: int
    fleet_run_id: str
    report: OperationReport


@dataclass(frozen=True, slots=True)
class JournalIndex:
    """Private disposable indexes for one already-verified Journal read cut."""

    campaigns: Mapping[str, tuple[AgentCampaignRecord, ...]]
    campaign_run_owners: Mapping[str, str]
    campaign_controllers: Mapping[str, CampaignControllerCommitted]
    campaign_controls: Mapping[str, tuple[AgentCampaignControlReceipt, ...]]
    supervision_changes: Mapping[str, SupervisionCommitted]
    latest_supervision: SupervisionCommitted | None
    supervision_stop_revision: int
    operation_facts: tuple[OperationFact, ...]
    operations_by_id: Mapping[str, OperationReport]
    timelines_by_repository: Mapping[str, tuple[OperationFact, ...]]
    reconciliations_by_repository: Mapping[str, tuple[EffectReconciliationCommitted, ...]]
    reconciliations_by_operation: Mapping[str, tuple[EffectReconciliationCommitted, ...]]
    acknowledgements_by_operation: Mapping[str, EffectAcknowledgementCommitted]
    current_exact_positions: Mapping[tuple[str, tuple[str, str]], int]
    current_family_positions: Mapping[tuple[str, OperationAction], int]
    events_by_run: Mapping[str, tuple[FleetRunEvent, ...]]
    pi_session_writer_heads: Mapping[str, PiSessionWriterReservedEvent]
    run_details_by_id: Mapping[str, FleetRunDetail]
    latest_run_by_intent: Mapping[tuple[str, str], str]
    latest_run_by_family: Mapping[OperationAction, str]
    latest_run_ids: tuple[str, ...]
    ordered_run_ids: tuple[str, ...]
    active_run_ids: tuple[str, ...]
    pending_reconciliation_run_ids: frozenset[str]
    admitted_revisions: tuple[tuple[int, str], ...]
    admitting_sessions_by_operation: Mapping[str, str]
    readmission_child_by_parent: Mapping[str, str]
    current_fleet_plan_operations: Mapping[tuple[str, tuple[str, str]], CurrentFleetPlanOperation]

    @classmethod
    def build(
        cls, entries: tuple[JournalEntry, ...], *, previous: JournalIndex | None = None
    ) -> JournalIndex:
        operation_facts = _operation_facts(entries)
        operations_by_id = {
            entry.report.provenance.operation_id: entry.report for entry in operation_facts
        }
        repository_indexes = _build_repository_indexes(entries, operation_facts)
        reconciliations_by_operation: dict[str, list[EffectReconciliationCommitted]] = {}
        acknowledgements_by_operation: dict[str, EffectAcknowledgementCommitted] = {}
        run_events: dict[str, list[FleetRunEvent]] = {}
        pending_reconciliations: set[str] = set()
        pi_session_writer_heads: dict[str, PiSessionWriterReservedEvent] = {}
        admitted: list[tuple[int, str]] = []
        admission_sessions: dict[str, str] = {}
        current_fleet_plan_operations: dict[
            tuple[str, tuple[str, str]], CurrentFleetPlanOperation
        ] = {}
        campaigns: dict[str, list[AgentCampaignRecord]] = {}
        campaign_run_owners: dict[str, str] = {}
        controllers: dict[str, CampaignControllerCommitted] = {}
        controls: dict[str, list[AgentCampaignControlReceipt]] = {}
        supervision: dict[str, SupervisionCommitted] = {}
        latest_supervision: SupervisionCommitted | None = None
        policy_revision = stopped_at = 0
        for entry in entries:
            if isinstance(entry, SupervisionCommitted):
                change = entry.fact
                if (
                    change.request_id in supervision
                    or change.expected_revision != policy_revision
                    or (change.enabled and (not stopped_at or policy_revision != stopped_at))
                    or (
                        change.campaign_id is not None
                        and (change.enabled or change.campaign_id not in controllers)
                    )
                ):
                    raise InvalidRunTransition("Invalid supervision change history")
                supervision[change.request_id] = entry
                latest_supervision = entry
                policy_revision = entry.revision
                if not change.enabled:
                    stopped_at = entry.revision
                continue
            if isinstance(entry, CampaignControlCommitted):
                _index_campaign_control(
                    entry, campaigns, controllers, controls, run_events, stopped_at
                )
                continue
            if isinstance(entry, CampaignControllerCommitted):
                _index_campaign_controller(entry, campaigns, controllers)
                if stopped_at and (
                    policy_revision == stopped_at
                    or campaigns[entry.fact.campaign_id][0].revision < stopped_at
                ):
                    raise InvalidRunTransition("Controller claim crossed a supervision stop")
                continue
            if isinstance(entry, AgentCampaignCommitted):
                history = campaigns.setdefault(entry.fact.campaign_id, [])
                if isinstance(entry.fact, AgentCampaignIntent):
                    campaign_run_owners[entry.fact.campaign_id] = entry.fact.campaign_id
                elif isinstance(entry.fact, AgentCampaignDecision) and entry.fact.provider_switch:
                    campaign_run_owners[entry.fact.provider_switch.successor_run_id] = (
                        entry.fact.campaign_id
                    )
                if (
                    history
                    and history[0].revision < stopped_at
                    and entry.fact.campaign_id in controllers
                    and (
                        isinstance(entry.fact, AgentCampaignPhase)
                        or (
                            isinstance(entry.fact, AgentCampaignDecision)
                            and entry.fact.stop_reason
                            in {
                                None,
                                AgentRepairStopReason.CONVERGED,
                                AgentRepairStopReason.TEST_PASSED,
                            }
                        )
                    )
                ):
                    raise InvalidRunTransition("Campaign advanced after supervision stopped")
                requests = controls.get(entry.fact.campaign_id)
                latest = requests[-1] if requests else None
                if isinstance(entry.fact, AgentCampaignPhase) and (
                    entry.fact.context.control_revision != (latest.revision if latest else None)
                    or (latest is not None and latest.action != "resume")
                ):
                    raise InvalidRunTransition("Campaign admission crossed an operator control")
                if (
                    isinstance(entry.fact, AgentCampaignDecision)
                    and latest is not None
                    and latest.action == "cancel"
                    and entry.fact.stop_reason
                    in {None, AgentRepairStopReason.TEST_PASSED, AgentRepairStopReason.CONVERGED}
                ):
                    raise InvalidRunTransition("Campaign advanced after cancellation")
                previous_revision = history[-1].revision if history else 0
                controller = controllers.get(entry.fact.campaign_id)
                if history and entry.session_id != (
                    controller.session_id if controller is not None else history[0].session_id
                ):
                    raise InvalidRunTransition("Campaign controller session mismatch")
                if entry.fact.expected_revision != previous_revision:
                    raise InvalidRunTransition(
                        "Journal invariant violated: campaign predecessor mismatch"
                    )
                history.append(
                    AgentCampaignRecord(
                        session_id=entry.session_id, revision=entry.revision, fact=entry.fact
                    )
                )
                continue
            if isinstance(entry, EffectReconciliationCommitted):
                reconciliations_by_operation.setdefault(
                    entry.evidence.effect.operation_id, []
                ).append(entry)
                continue
            if isinstance(entry, EffectAcknowledgementCommitted):
                acknowledgements_by_operation[entry.evidence.effect.operation_id] = entry
                continue
            if not isinstance(entry, (RunEventCommitted, FleetOperationCommitted)):
                continue
            run_history = run_events.setdefault(entry.event.fleet_run_id, [])
            if isinstance(entry.event, PiSessionWriterReservedEvent):
                _index_pi_session_writer(
                    entry.event, run_history, run_events, pi_session_writer_heads
                )
            elif isinstance(entry.event, PiSessionRetirementRequestedEvent):
                try:
                    writer = pi_session_recorded_writer(run_history)
                    require_latest_pi_writer(writer, run_events, pi_session_writer_heads)
                except (PiSessionBusy, PiSessionUnavailable) as exc:
                    raise InvalidRunTransition(
                        "Pi retirement does not own the latest writer"
                    ) from exc
            elif isinstance(entry.event, PiSessionWriterObservedEvent):
                seq = entry.event.reservation_sequence
                if 1 <= seq <= len(run_history):
                    reservation = run_history[seq - 1]
                    if (
                        isinstance(reservation, PiSessionWriterReservedEvent)
                        and reservation.continuation is not None
                    ):
                        predecessor = pi_session_origin_observation(
                            reservation.continuation, run_events
                        )
                        require_pi_continuation_observation(entry.event, predecessor)
            run_history.append(entry.event)
            if entry.event.event_type is FleetRunEventType.RECONCILIATION_STARTED:
                pending_reconciliations.add(entry.event.fleet_run_id)
            elif entry.event.event_type in {
                FleetRunEventType.RECONCILIATION_COMPLETED,
                FleetRunEventType.RECONCILIATION_FAILED,
            }:
                pending_reconciliations.discard(entry.event.fleet_run_id)
            if (
                isinstance(entry, FleetOperationCommitted)
                and isinstance(entry.report.target, FleetPlanTarget)
                and entry.report.target.application is None
            ):
                current_fleet_plan_operations[
                    (
                        entry.report.repository.subject_id,
                        fleet_plan_logical_slot(entry.report.target),
                    )
                ] = CurrentFleetPlanOperation(
                    revision=entry.revision,
                    fleet_run_id=entry.event.fleet_run_id,
                    report=entry.report,
                )
            if entry.event.event_type is FleetRunEventType.RUN_ADMITTED:
                admitted.append((entry.revision, entry.event.fleet_run_id))
                if isinstance(entry, RunEventCommitted):
                    admission_sessions[entry.event.fleet_run_id] = entry.session_id

        events_by_run = {run_id: tuple(items) for run_id, items in run_events.items()}
        run_details_by_id: dict[str, FleetRunDetail] = {}
        for run_id, events_for_run in events_by_run.items():
            cached = previous.run_details_by_id.get(run_id) if previous is not None else None
            # A successful fold records every resolved operation in detail.operations.
            # Reuse requires the same validated events and every resolver dependency;
            # outer indexes still derive from this complete, integrity-verified cut.
            if (
                cached is not None
                and previous is not None
                and previous.events_by_run.get(run_id) == events_for_run
                and all(
                    operations_by_id.get(report.provenance.operation_id) == report
                    for report in cached.operations
                )
            ):
                run_details_by_id[run_id] = cached
            else:
                run_details_by_id[run_id] = project_fleet_run_detail(
                    events_for_run, operations_by_id.get
                )
        # The validated Run fold above owns report/Run/capability/repository
        # binding. An accepted worker report is fresh for its original control
        # session as well as its actual writer; opening a new runtime still
        # invalidates both contexts. Never rewrite the worker's fact provenance.
        admitting_sessions_by_operation = {
            entry.report.provenance.operation_id: admission_sessions[entry.event.fleet_run_id]
            for entry in operation_facts
            if isinstance(entry, FleetOperationCommitted)
            and isinstance(entry.event, RepositoryCompletedEvent)
            and entry.event.fleet_run_id in admission_sessions
            and entry.event.operation_id == entry.report.provenance.operation_id
            and operations_by_id.get(entry.event.operation_id) == entry.report
        }
        ordered_states = sorted(
            (detail.run for detail in run_details_by_id.values()),
            key=lambda state: (state.accepted_at, state.fleet_run_id),
        )
        readmission_child_by_parent = _build_readmission_index(run_details_by_id)
        latest_run_by_intent: dict[tuple[str, str], str] = {}
        latest_run_by_family: dict[OperationAction, str] = {}
        for state in ordered_states:
            latest_run_by_intent[
                operation_intent_key(state.capability.capability_id, state.target)
            ] = state.fleet_run_id
            latest_run_by_family[state.action] = state.fleet_run_id

        return cls(
            campaigns=MappingProxyType({key: tuple(value) for key, value in campaigns.items()}),
            campaign_run_owners=MappingProxyType(campaign_run_owners),
            supervision_changes=MappingProxyType(supervision),
            latest_supervision=latest_supervision,
            supervision_stop_revision=stopped_at,
            campaign_controllers=MappingProxyType(controllers),
            campaign_controls=MappingProxyType(
                {key: tuple(value) for key, value in controls.items()}
            ),
            operation_facts=operation_facts,
            operations_by_id=MappingProxyType(operations_by_id),
            timelines_by_repository=repository_indexes.timelines,
            reconciliations_by_repository=repository_indexes.reconciliations,
            reconciliations_by_operation=MappingProxyType(
                {key: tuple(value) for key, value in reconciliations_by_operation.items()}
            ),
            acknowledgements_by_operation=MappingProxyType(acknowledgements_by_operation),
            current_exact_positions=repository_indexes.exact_positions,
            current_family_positions=repository_indexes.family_positions,
            events_by_run=MappingProxyType(events_by_run),
            pi_session_writer_heads=MappingProxyType(pi_session_writer_heads),
            run_details_by_id=MappingProxyType(run_details_by_id),
            latest_run_by_intent=MappingProxyType(latest_run_by_intent),
            latest_run_by_family=MappingProxyType(latest_run_by_family),
            latest_run_ids=tuple(latest_run_by_intent[key] for key in sorted(latest_run_by_intent)),
            ordered_run_ids=tuple(state.fleet_run_id for state in ordered_states),
            active_run_ids=tuple(
                state.fleet_run_id for state in ordered_states if not state.status.terminal
            ),
            pending_reconciliation_run_ids=frozenset(pending_reconciliations),
            admitted_revisions=tuple(admitted),
            admitting_sessions_by_operation=MappingProxyType(admitting_sessions_by_operation),
            readmission_child_by_parent=readmission_child_by_parent,
            current_fleet_plan_operations=MappingProxyType(current_fleet_plan_operations),
        )

    def current_capability(
        self,
        session_id: str,
        repository: Path | str,
        capability_id: str,
        target: OperationTarget | None,
    ) -> OperationState | None:
        """Return the latest exact capability/target state."""
        repo_id = repository_id(repository)
        timeline = self.timelines_by_repository.get(repo_id, ())
        index = self.current_exact_positions.get(
            (repo_id, operation_intent_key(capability_id, target))
        )
        return self._current_at(session_id, repo_id, timeline, index)

    def current_family(
        self,
        session_id: str,
        repository: Path | str,
        action: OperationAction,
    ) -> OperationState | None:
        """Return the latest state in one action family, regardless of target."""
        repo_id = repository_id(repository)
        timeline = self.timelines_by_repository.get(repo_id, ())
        index = self.current_family_positions.get((repo_id, action))
        return self._current_at(session_id, repo_id, timeline, index)

    def _current_at(
        self,
        session_id: str,
        repo_id: str,
        timeline: tuple[OperationFact, ...],
        index: int | None,
    ) -> OperationState | None:
        if index is None:
            return None
        entry = timeline[index]
        freshness = self._result_freshness(repo_id, timeline, index)
        if (
            entry.session_id != session_id
            and self.admitting_sessions_by_operation.get(entry.report.provenance.operation_id)
            != session_id
        ):
            freshness = ResultFreshness.STALE
        return OperationState(report=entry.report, freshness=freshness)

    def campaign_results_invalidated(self, campaign: AgentCampaignReadback) -> bool:
        """Check later independent effects without upgrading old-session freshness."""
        assert campaign.intent is not None
        repo_id = campaign.intent.repository_id
        timeline = self.timelines_by_repository.get(repo_id, ())
        linked = frozenset(phase.fleet_run_id for phase in campaign.phases)
        return any(
            self._result_freshness(repo_id, timeline, index, linked) is ResultFreshness.STALE
            for index, entry in enumerate(timeline)
            if entry.report.provenance.fleet_run_id in linked
        )

    def _result_freshness(
        self,
        repo_id: str,
        timeline: tuple[OperationFact, ...],
        index: int,
        exclude_runs: frozenset[str] = frozenset(),
    ) -> ResultFreshness:
        entry = timeline[index]
        later_invalidators = [
            item.report.capability
            for item in timeline[index + 1 :]
            if item.report.provenance.fleet_run_id not in exclude_runs
        ]
        later_invalidators.extend(
            item.evidence.effect.capability
            for item in self.reconciliations_by_repository.get(repo_id, ())
            if item.revision > entry.revision and item.evidence.invalidates_prior_results
        )
        return result_freshness(entry.report, later_invalidators)

    def run_detail(self, fleet_run_id: str) -> FleetRunDetail | None:
        return self.run_details_by_id.get(fleet_run_id)
