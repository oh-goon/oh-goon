"""Export an allowlisted observation of one immutable Journal cut, without grading."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from oh_goon.core.errors import FleetPlanInvalid, JournalConflict
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignPhase,
    AgentCampaignReadback,
    AgentCampaignRunEvidence,
    AgentRepairStopReason,
)
from oh_goon.core.models.fleet_plan import ResolvedAgentStep
from oh_goon.core.models.operation import OperationReport
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_events import FleetRunEvent, RunAdmittedEvent, RunCancelRequestedEvent
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.path_layouts import ApplicationStatePathLayout
from oh_goon.core.projections.trial_run import project_trial_run, reference
from oh_goon.core.run_projection import project_fleet_run_detail
from oh_goon.integrations.exact_file_write import prepared_sibling_directory, publish_prepared_file
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal_facts import (
    AgentCampaignCommitted,
    CampaignControllerCommitted,
    FleetOperationCommitted,
    JournalEntry,
    RunEventCommitted,
)
from oh_goon.runtime.journal_store import JournalFactStore
from oh_goon.runtime.journal_view import JournalReadView

MAX_TRIAL_BYTES = 1024 * 1024
_PHASES = {"review", "adjudicate", "repair", "regression", "verification"}


def _ref(value: str | None) -> str | None:
    return reference(value) if value is not None else None


def _decision(choice: AgentCampaignDecision, revision: int) -> dict[str, object]:
    if choice.next_phase is not None and choice.next_phase not in _PHASES:
        raise JournalConflict("Unrecognized campaign phase")
    switch = choice.provider_switch
    proposal = choice.goal_proposal
    progress = choice.goal_progress
    unstarted = choice.unstarted_selection
    return {
        "revision": revision,
        "recorded_at": choice.recorded_at.isoformat() if choice.recorded_at else None,
        "run_sha256": reference(choice.consumed_runs[-1].fleet_run_id)
        if choice.consumed_runs and not choice.unresolved_run_ids and unstarted is None
        else None,
        "unstarted_run_sha256": reference(unstarted.selected_run_id) if unstarted else None,
        "unresolved_run_sha256s": [reference(run) for run in choice.unresolved_run_ids],
        "candidate_sha256": _ref(choice.candidate_identity),
        "scope_sha256": _ref(choice.scope_identity),
        "next_phase": choice.next_phase,
        "remaining_runs": choice.remaining_runs,
        "stop_reason": choice.stop_reason.value if choice.stop_reason else None,
        "provider_switch": {
            "from_sha256": switch.from_digest,
            "to_sha256": switch.to_digest,
            "successor_run_sha256": reference(switch.successor_run_id),
            "not_before": switch.not_before.isoformat(),
            "kind": switch.failure.kind,
        }
        if switch
        else None,
        "regression_recovery": reference(choice.regression_recovery.fleet_run_id)
        if choice.regression_recovery
        else None,
        "goal_progress": {
            "passed": [reference(value) for value in progress.passed],
            "unmet": [reference(value) for value in progress.unmet],
            "gained": [reference(value) for value in progress.gained],
            "regressed": [reference(value) for value in progress.regressed],
        }
        if progress
        else None,
        "goal_proposal": {
            "action": proposal.action,
            "check_sha256s": [reference(value) for value in proposal.check_ids],
        }
        if proposal
        else None,
    }


def _validate_decision_inputs(campaign_id: str, entries: tuple[JournalEntry, ...]) -> None:
    """Reconstruct only the selected Runs as they stood at each decision revision."""
    events: dict[str, list[FleetRunEvent]] = {}
    reports: dict[str, OperationReport] = {}
    settled: dict[str, AgentCampaignRunEvidence] = {}
    cancelled = False
    for entry in entries:
        if isinstance(entry, (RunEventCommitted, FleetOperationCommitted)):
            run_id = entry.event.fleet_run_id
            if run_id in events:
                events[run_id].append(entry.event)
                settled.pop(run_id, None)
                cancelled |= isinstance(entry.event, RunCancelRequestedEvent)
                if isinstance(entry, FleetOperationCommitted):
                    reports[entry.report.provenance.operation_id] = entry.report
            continue
        if not isinstance(entry, AgentCampaignCommitted) or entry.fact.campaign_id != campaign_id:
            continue
        fact = entry.fact
        if isinstance(fact, AgentCampaignPhase):
            events[fact.fleet_run_id] = []
        if not isinstance(fact, AgentCampaignDecision):
            continue
        selection = fact.unstarted_selection
        if selection and any(
            isinstance(earlier, RunEventCommitted)
            and earlier.revision < entry.revision
            and isinstance(earlier.event, RunAdmittedEvent)
            and earlier.event.fleet_run_id == selection.selected_run_id
            for earlier in entries
        ):
            raise JournalConflict("Unstarted selection references an admitted Run")
        for run_id, history in events.items():
            if not history:
                raise JournalConflict("Campaign decision precedes Run admission")
            if run_id in settled:
                continue
            detail = project_fleet_run_detail(history, reports.get)
            if detail.run.status.terminal:
                settled[run_id] = AgentCampaignRunEvidence(
                    fleet_run_id=run_id,
                    terminal_sequence=history[-1].sequence,
                    operation_ids=tuple(op.provenance.operation_id for op in detail.operations),
                )
        unresolved = tuple(run for run in events if run not in settled)
        if (
            fact.consumed_runs != tuple(settled[run] for run in events if run in settled)
            or fact.unresolved_run_ids != unresolved
        ):
            raise JournalConflict("Campaign decision differs from its original Run evidence")
        if fact.stop_reason in {
            None,
            AgentRepairStopReason.CONVERGED,
            AgentRepairStopReason.TEST_PASSED,
        } and (not settled or unresolved or cancelled or fact.unstarted_selection is not None):
            raise JournalConflict("Campaign advanced without settled Run evidence")


def _campaign(
    campaign: AgentCampaignReadback, entries: tuple[JournalEntry, ...]
) -> dict[str, object]:
    intent = campaign.intent
    if not campaign.complete or intent is None or intent.campaign_id != campaign.campaign_id:
        raise JournalConflict("Campaign intent is unavailable")
    _validate_decision_inputs(campaign.campaign_id, entries)
    decisions = []
    linked: list[str] = []
    expected: AgentCampaignDecision | None = None
    for row in campaign.records[1:]:
        fact = row.fact
        if (
            expected is not None and expected.stop_reason is not None
        ) or fact.campaign_id != campaign.campaign_id:
            raise JournalConflict("Campaign decision lineage is inconsistent")
        if isinstance(fact, AgentCampaignPhase):
            if (
                (linked and expected is None)
                or (fact.context.phase or "repair")
                != (expected.next_phase if expected else intent.initial_phase)
                or fact.selected_step_ids
                != (expected.next_step_ids if expected else intent.initial_step_ids)
                or fact.context.candidate_identity != (expected or intent).candidate_identity
                or fact.context.scope_identity != (expected or intent).scope_identity
                or (
                    expected is not None
                    and expected.provider_switch is not None
                    and expected.provider_switch.successor_run_id != fact.fleet_run_id
                )
            ):
                raise JournalConflict("Campaign phase differs from its committed selection")
            linked.append(fact.fleet_run_id)
            expected = None
        elif isinstance(fact, AgentCampaignDecision):
            unstarted = fact.unstarted_selection
            if unstarted is not None and (
                expected is None
                or unstarted.phase_ordinal != len(linked) + 1
                or unstarted.phase != expected.next_phase
                or unstarted.selected_step_ids != expected.next_step_ids
                or (
                    expected.provider_switch is not None
                    and unstarted.selected_run_id != expected.provider_switch.successor_run_id
                )
            ):
                raise JournalConflict("Unstarted Run differs from its committed selection")
            if (
                fact.phase_ordinal != len(linked)
                or fact.remaining_runs != intent.maximum_runs - len(linked)
                or (fact.stop_reason is None and (expected is not None or not fact.remaining_runs))
                or any(
                    not linked or fact_ref.fleet_run_id != linked[-1]
                    for fact_ref in (
                        fact.goal_progress,
                        fact.provider_switch,
                        fact.regression_recovery,
                    )
                    if fact_ref is not None
                )
            ):
                raise JournalConflict("Campaign decision differs from its admitted membership")
            decisions.append(_decision(fact, row.revision))
            expected = fact
        else:
            raise JournalConflict("Campaign contains an additional intent")
    terminal = campaign.terminal_decision
    return {
        "campaign_sha256": reference(campaign.campaign_id),
        "revision": campaign.latest_revision,
        "initial_scope_sha256": _ref(intent.scope_identity),
        "initial_candidate_sha256": _ref(intent.candidate_identity),
        "goal_sha256": intent.goal.objective_sha256 if intent.goal else intent.goal_sha256,
        "deadline_at": intent.deadline_at.isoformat(),
        "maximum_runs": intent.maximum_runs,
        "stop_reason": terminal.stop_reason.value if terminal and terminal.stop_reason else None,
        **(
            {"supervision_stop_revision": campaign.supervision_stop_revision}
            if campaign.supervision_stop_revision is not None
            else {}
        ),
        "decisions": decisions,
        "recoveries": [
            {"revision": entry.revision, "phase_revision": entry.fact.expected_revision}
            for entry in entries
            if isinstance(entry, CampaignControllerCommitted)
            and entry.fact.campaign_id == campaign.campaign_id
            and entry.fact.previous_controller_revision
        ],
        "controls": [
            {
                "revision": item.revision,
                "action": item.action,
                "recorded_at": item.recorded_at.isoformat(),
                "active_run_sha256": _ref(item.active_run_id),
            }
            for item in campaign.controls
        ],
    }


def _members(
    view: JournalReadView, entries: tuple[JournalEntry, ...], run_id: str
) -> tuple[dict[str, object] | None, list[FleetRunDetail]]:
    selected = view.required_run_detail(run_id)
    target = selected.run.target
    if not isinstance(target, FleetPlanTarget) or len(selected.run.targets) != 1:
        raise FleetPlanInvalid("Trial evidence requires a single-repository Fleet Plan")
    if target.agent_repair is None:
        if view.campaign_run_owner(run_id) is not None or not any(
            isinstance(step, ResolvedAgentStep) for step in target.plan.steps
        ):
            raise FleetPlanInvalid("Trial evidence requires an Agent Run")
        return None, [selected]
    key = target.agent_repair.repair_id
    campaign = view.campaign(key)
    summary = _campaign(campaign, entries)
    assert campaign.intent is not None
    intent = campaign.intent
    ids = tuple(
        entry.event.fleet_run_id
        for entry in entries
        if isinstance(entry, RunEventCommitted)
        and isinstance(entry.event, RunAdmittedEvent)
        and isinstance(entry.event.target, FleetPlanTarget)
        and entry.event.target.agent_repair is not None
        and entry.event.target.agent_repair.repair_id == key
    )
    if (
        not ids
        or ids[0] != key
        or run_id not in ids
        or len(ids) > intent.maximum_runs
        or ids != tuple(phase.fleet_run_id for phase in campaign.phases)
        or len(set(ids)) != len(ids)
    ):
        raise JournalConflict("Campaign lacks its exact admitted Runs")
    details = []
    for index, phase in enumerate(campaign.phases):
        context = phase.context
        detail = view.required_run_detail(phase.fleet_run_id)
        member = detail.run.target
        if (
            detail.run.targets != selected.run.targets
            or detail.run.targets[0].repository_id != intent.repository_id
            or not isinstance(member, FleetPlanTarget)
            or member.agent_repair != context
            or member.execution_digest != phase.execution_digest
            or phase.selected_step_ids != tuple(step.step_id for step in member.plan.steps)
            or context.attempt != index + 1
            or context.max_attempts != intent.maximum_runs
            or context.previous_run_id != (ids[index - 1] if index else None)
            or context.campaign_revision != phase.expected_revision
            or context.limits.deadline_at != intent.deadline_at
            or context.limits.step_timeout_seconds != intent.budget.step_timeout_seconds
            or context.write_roots != intent.write_roots
            or (
                context.phase is not None
                and context.original_execution_digest != intent.original_execution_digest
            )
        ):
            raise JournalConflict("Campaign child differs from its original phase")
        details.append(detail)
    return summary, details


def _canonical(document: dict[str, object]) -> bytes:
    payload = bytearray()
    encoder = json.JSONEncoder(
        sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    for part in encoder.iterencode(document):
        encoded = part.encode("utf-8")
        if len(payload) + len(encoded) >= MAX_TRIAL_BYTES:
            raise FleetPlanInvalid("Trial evidence exceeds its byte limit")
        payload.extend(encoded)
    payload.append(10)
    return bytes(payload)


def export_trial_evidence(
    database: LocalDatabase,
    run_id: str,
    *,
    expected_revision: int,
    trial_id: str,
    destination: Path,
) -> dict[str, object]:
    """Publish only a bounded, explicitly selected observation from one verified cut."""
    if (
        type(expected_revision) is not int
        or expected_revision < 1
        or not isinstance(trial_id, str)
        or not re.fullmatch(r"[0-9a-f]{64}", trial_id)
    ):
        raise FleetPlanInvalid("Invalid Journal revision or external trial reference")
    with database.transaction() as connection:
        entries = tuple(JournalFactStore.load_entries(connection))
        view = JournalReadView.from_entries(entries, database.session_id)
    if view.revision != expected_revision:
        raise JournalConflict("Journal revision changed before evidence export")
    summary, members = _members(view, entries, run_id)
    target = destination.expanduser().absolute()
    layout = ApplicationStatePathLayout.from_database(database.path)
    if (
        ".." in target.parts
        or target.exists()
        or not target.parent.is_dir()
        or target.parent.resolve(strict=True) != target.parent
        or any(part.is_symlink() for part in (target, *target.parents))
        or target.is_relative_to(layout.root)
        or target.is_relative_to(members[0].run.targets[0].path)
    ):
        raise FleetPlanInvalid("Evidence must be a new private file outside source and state")
    payload = _canonical(
        {
            "schema": "oh-goon.trial-evidence/v1",
            "trial_id": trial_id,
            "journal_revision": view.revision,
            "campaign": summary,
            "runs": [project_trial_run(detail) for detail in members],
        }
    )
    with prepared_sibling_directory(target) as staging:
        staging.write_text("trial.json", payload.decode("utf-8"))
        publish_prepared_file(staging.path / "trial.json", target, private_staging=staging)
    return {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "byte_count": len(payload),
        "journal_revision": view.revision,
        "run_count": len(members),
    }
