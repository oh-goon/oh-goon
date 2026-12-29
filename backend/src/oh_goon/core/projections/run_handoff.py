"""Bounded original-Run evidence shared by readback and fresh native handoffs."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.game_tape import (
    GameTape,
    GameTapeApplicationExecution,
    GameTapeStepExecution,
    GameTapeSubjectExecution,
)
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_admission import (
    FleetExecutionAdmission,
    fleet_readmission_parent,
    fleet_rerun_parent,
)
from oh_goon.core.models.run_feedback import RunFeedback

_MAX_HANDOFF_STEPS = 32


def _handoff_claim_excerpt(summary: str) -> dict[str, object]:
    """Preserve visible leading context and trailing cause within one display bound."""
    if len(summary) <= 512:
        return {"summary": summary, "omitted_summary_characters": 0}
    marker = "\n[... summary characters omitted ...]\n"
    retained = 512 - len(marker)
    head = (retained + 1) // 2
    tail = retained // 2
    return {
        "summary": summary[:head] + marker + summary[-tail:],
        "omitted_summary_characters": len(summary) - retained,
    }


def _handoff_step(
    step: GameTapeStepExecution, execution: GameTapeSubjectExecution
) -> dict[str, Any]:
    observations = step.native_agent_observations
    owner_key = (
        "application_execution_id"
        if isinstance(execution, GameTapeApplicationExecution)
        else "repository_execution_id"
    )
    return {
        owner_key: execution.execution_id,
        "step_execution_id": step.step_execution_id,
        "step_id": step.step_id,
        "kind": step.kind,
        "status": step.status.value,
        "exit_code": step.exit_code,
        "settlement": step.settlement.model_dump(mode="json"),
        "project_source": step.project_source.model_dump(mode="json")
        if step.project_source is not None
        else None,
        "uv": step.uv.model_dump(mode="json") if step.uv is not None else None,
        "reason": step.reason,
        "native_claims": [
            {
                "authority": item.authority,
                "agent": item.agent,
                "profile": item.profile,
                "input_identity": item.input_identity,
                "source_identity": item.source_identity,
                "occurrence": item.occurrence,
                "role": item.role,
                "settled_claim": item.settled,
                "failed_claim": item.failed,
                "events": [
                    {
                        "kind": event.kind,
                        **_handoff_claim_excerpt(event.summary),
                        **(
                            {"final_advisory": event.final_advisory.model_dump(mode="json")}
                            if event.final_advisory is not None
                            and item.settled
                            and not item.failed
                            and step.status.value == "PASSED"
                            else {}
                        ),
                    }
                    for event in item.events[-2:]
                ],
                "omitted_events": max(0, len(item.events) - 2) + item.omitted_observations,
            }
            for item in observations[-1:]
        ],
        "omitted_native_observations": max(0, len(observations) - 1),
        "native_claim_availability": "recorded" if observations else "unavailable",
        "verification_authority": "Canonical Step status/exit only; native claims do not establish verification success",
    }


def handoff_steps(tape: GameTape) -> dict[str, Any]:
    count = sum(len(execution.steps) for execution in tape.executions)
    rows: list[dict[str, Any]] = []
    for execution in tape.executions:
        for step in execution.steps:
            if len(rows) == _MAX_HANDOFF_STEPS:
                break
            rows.append(_handoff_step(step, execution))
    return {
        "steps": rows,
        "omitted_steps": max(0, count - len(rows)),
        "scope": "bounded original projection; omissions and absent claims do not establish completion",
    }


def recorded_application(tape: GameTape) -> dict[str, Any]:
    """Keep the original application identity separate from repository admissions."""
    if tape.application is None:
        return {}
    return {
        "application": tape.application.model_dump(
            mode="json", include={"subject", "execution_id", "status"}
        )
    }


def handoff_evidence(detail: FleetRunDetail) -> dict[str, Any]:
    return {
        **recorded_application(detail.game_tape),
        "source_admissions": [
            {
                "repository_id": item.repository_id,
                "admission_id": item.admission_id,
                "source_authority_id": item.source_authority.authority_id,
                "source_subject_instance_id": item.source_authority.subject_instance_id,
                "source_snapshot": item.source_authority.source_snapshot.model_dump(mode="json"),
            }
            for item in detail.repository_admissions[:8]
        ],
        "omitted_source_admissions": max(0, len(detail.repository_admissions) - 8),
        "source_admission_availability": "recorded"
        if detail.repository_admissions or detail.game_tape.application is not None
        else "unavailable",
        "recorded_steps": handoff_steps(detail.game_tape),
    }


def handoff_feedback(feedback: RunFeedback) -> dict[str, Any]:
    """Keep original evidence independent of unrelated appends and UI availability."""
    return feedback.model_dump(
        mode="json", by_alias=True, exclude={"journal_revision", "controls", "readback"}
    )


def native_handoff(detail: FleetRunDetail, *, run_id: str, repository_id: str) -> dict[str, Any]:
    """Project only the selected historical Run. Never transfer its session or controls."""
    if (
        detail.run.fleet_run_id != run_id
        or not detail.run.status.terminal
        or len(detail.run.targets) != 1
        or detail.run.targets[0].repository_id != repository_id
        or detail.journal_revision is None
    ):
        raise FleetPlanInvalid("Prior Run handoff requires a terminal Run for this repository")
    return {
        "schema": "oh-goon.native-handoff/v1",
        "fleet_run_id": run_id,
        "plan_id": detail.game_tape.plan_id,
        "status": detail.run.status.value,
        "outcome": detail.outcome.value,
        "feedback": handoff_feedback(detail.feedback),
        **handoff_evidence(detail),
    }


def recorded_run_lineage(execution: FleetExecutionAdmission) -> dict[str, str | None]:
    return {
        "rerun_from_run_id": fleet_rerun_parent(execution),
        "readmitted_from_run_id": fleet_readmission_parent(execution),
    }


# Presentation-only readback inventory for independent agents.  These are
# argv tokens, never shell scripts or instructions to retry/re-execute work.
# All destinations are the existing read-only Plan CLI views; consumers still
# decide which evidence to inspect and the original owner decides its meaning.
READBACK_EVIDENCE_KINDS = (
    ("show", "durable_run_projection"),
    ("events", "durable_journal"),
    ("tape", "durable_game_tape_projection"),
    ("steps", "durable_game_tape_projection"),
    ("outputs", "durable_game_tape_projection"),
    ("logs", "transient_live_output"),
)


def _readback_references(fleet_run_id: str) -> dict[str, dict[str, object]]:
    """Render navigable original views without classifying the Run or logs."""
    views: dict[str, dict[str, object]] = {}
    for command, evidence_kind in READBACK_EVIDENCE_KINDS:
        argv = ["oh-goon", "runs", command, fleet_run_id]
        item: dict[str, object] = {"argv": argv, "evidence_kind": evidence_kind}
        if command == "events":
            argv.extend(("--after", "0", "--limit", "100"))
            item["resume_cursor_field"] = "next_sequence"
            item["has_more_field"] = "has_more"
        if command == "logs":
            argv.extend(("--after", "0"))
            item["availability"] = "not_checked"
        argv.append("--json")
        views[command] = item
    return views


def failed_run_steps(
    tape: GameTape,
) -> Iterator[tuple[GameTapeSubjectExecution, GameTapeStepExecution]]:
    """Retain the original repository and Step for each recorded failure or cancellation."""
    for repository in tape.executions:
        for step in repository.steps:
            if step.status.value in {"FAILED", "CANCELLED"}:
                yield repository, step


def run_handoff_projection(detail: FleetRunDetail) -> dict[str, Any]:
    """Project ONE supplied canonical read cut; retain uncertainty and omission facts."""
    tape = detail.game_tape
    return {
        "schema": "oh-goon.plan-run-handoff/v1",
        "feedback": detail.feedback.model_dump(mode="json", by_alias=True),
        "fleet_run_id": detail.run.fleet_run_id,
        **recorded_run_lineage(detail.execution),
        **({"pi_session": tape.pi_session.model_dump(mode="json")} if tape.pi_session else {}),
        "journal_revision": detail.journal_revision,
        "artifact_observation": (
            tape.artifact_observation.model_dump(mode="json")
            if tape.artifact_observation is not None
            else None
        ),
        "campaign_journal": detail.campaign_journal.model_dump(mode="json")
        if detail.campaign_journal is not None
        else None,
        "plan_id": tape.plan_id,
        "status": detail.run.status.value,
        "outcome": detail.outcome.value,
        "game_tape_status": tape.status.value,
        "progress": detail.run.progress.model_dump(mode="json"),
        "receipt": tape.receipt.model_dump(mode="json"),
        "summary": tape.summary.model_dump(mode="json"),
        "issue_count": tape.issue_count,
        "issue_focus": [item.model_dump(mode="json") for item in tape.issue_focus],
        "hidden_issue_count": tape.hidden_issue_count,
        "why_not": tape.why_not.model_dump(mode="json") if tape.why_not is not None else None,
        # Durable failure identity for consumers that need it without
        # raw transient output: failed/cancelled steps with recorded
        # exit codes and reasons, projected once here.
        "failed_steps": [
            {
                "step_id": step.step_id,
                "status": step.status.value,
                "exit_code": step.exit_code,
                "reason": (step.failure.reason_code if step.failure is not None else None),
            }
            for _, step in failed_run_steps(tape)
        ],
        "enforcer_receipt_available": tape.enforcer_receipt_available,
        "observability": tape.observability.model_dump(mode="json"),
        # Navigation references carry no recommendation, diagnosis or retry
        # permission.  The Fleet Run ID remains one argv element even if the
        # caller chooses a shell-sensitive literal ID.
        "readback": _readback_references(detail.run.fleet_run_id),
        **handoff_evidence(detail),
        "supporting_diagnostics": {
            "path_readback_argv": ["oh-goon", "local-state", "diagnostics-path"],
            "correlate_fleet_run_id": detail.run.fleet_run_id,
            "availability": "not_checked; bounded rotation or storage failure may remove supporting output",
            "authority": "supporting controller diagnostics; no Run outcome, permission or cleanup authority",
        },
        "native_payload_retention": "Only native observations from accepted Step results are projected; cancelled/interrupted work without such a result has unavailable journal payload. Cancellation receipts retain physical settlement and cleanup evidence. Supporting diagnostics may retain earlier visible output.",
        "record_authority": "Original journal/Game Tape facts; native summaries remain untrusted claims",
        "remaining_work": "Not independently inferred; inspect canonical Step statuses, why_not and explicitly unverified claims",
    }
