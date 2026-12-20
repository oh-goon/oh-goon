"""Bounded original-Run evidence shared by readback and fresh native handoffs."""

from __future__ import annotations

from typing import Any

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.game_tape import GameTape, GameTapeStepExecution
from oh_goon.core.models.run import FleetRunDetail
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


def _handoff_step(step: GameTapeStepExecution, repository_execution_id: str) -> dict[str, Any]:
    observations = step.native_agent_observations
    return {
        "repository_execution_id": repository_execution_id,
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
    count = sum(len(repository.steps) for repository in tape.repositories)
    rows: list[dict[str, Any]] = []
    for repository in tape.repositories:
        for step in repository.steps:
            if len(rows) == _MAX_HANDOFF_STEPS:
                break
            rows.append(_handoff_step(step, repository.repository_execution_id))
    return {
        "steps": rows,
        "omitted_steps": max(0, count - len(rows)),
        "scope": "bounded original projection; omissions and absent claims do not establish completion",
    }


def handoff_evidence(detail: FleetRunDetail) -> dict[str, Any]:
    return {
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
        if detail.repository_admissions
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
