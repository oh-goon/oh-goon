from __future__ import annotations

from datetime import UTC, datetime

from oh_goon.core.game_tape_liveness import project_game_tape_liveness

NOW = datetime(2026, 12, 25, tzinfo=UTC)


class _Probe:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    def observe(self, request):
        from oh_goon.core.models.liveness import LivenessObservation

        return LivenessObservation(
            execution_id=request.execution_id,
            verdict=self.verdict,  # type: ignore[arg-type]
            source="test",
            observed_at=NOW,
            identity_matched=self.verdict == "alive",
        )


def _project(events, *, terminal=False, verdict="dead"):
    return project_game_tape_liveness(
        events,
        fleet_run_id="fleet-1",
        lifecycle_state="COMPLETED" if terminal else "RUNNING",
        terminal=terminal,
        probe=_Probe(verdict),
        observed_at=NOW,
    )


def test_terminal_run_is_settled() -> None:
    observation = _project([{"sequence": 3, "event_type": "RUN_COMPLETED"}], terminal=True)
    assert observation.assessment == "settled"
    assert not observation.escalate


def test_dead_run_owner_escalates() -> None:
    observation = _project(
        [
            {
                "sequence": 1,
                "event_type": "RUN_STARTED",
                "owner_pid": 42,
                "owner_process_identity": "boot:1",
            },
            {"sequence": 2, "event_type": "STEP_SUCCEEDED"},
        ]
    )
    assert observation.assessment == "run_owner_lost"
    assert observation.escalate
    assert observation.run_owner_identity_recorded


def test_alive_run_owner_is_active() -> None:
    observation = _project(
        [
            {
                "sequence": 1,
                "event_type": "RUN_STARTED",
                "owner_pid": 42,
                "owner_process_identity": "boot:1",
            }
        ],
        verdict="alive",
    )
    assert observation.assessment == "run_owner_active"
    assert not observation.escalate


def test_unknown_run_owner_is_unverifiable_not_lost() -> None:
    observation = _project(
        [
            {
                "sequence": 1,
                "event_type": "RUN_STARTED",
                "owner_pid": 42,
                "owner_process_identity": "boot:1",
            },
            {"sequence": 2, "event_type": "STEP_SUCCEEDED"},
        ],
        verdict="unknown",
    )
    assert observation.assessment == "unverifiable"
    assert not observation.escalate
    assert observation.run_owner_identity_recorded


def test_completed_step_between_steps_is_not_abandonment() -> None:
    observation = _project([{"sequence": 9, "event_type": "STEP_SUCCEEDED"}])
    assert observation.assessment == "between_steps"
    assert not observation.escalate


def test_dead_step_process_on_started_event_escalates() -> None:
    observation = _project(
        [{"sequence": 2, "event_type": "PROCESS_STARTED", "pid": 7, "process_identity": "boot:2"}]
    )
    assert observation.assessment == "step_owner_lost"
    assert observation.escalate


def test_alive_step_process_on_started_event_is_active() -> None:
    observation = _project(
        [{"sequence": 2, "event_type": "PROCESS_STARTED", "pid": 7, "process_identity": "boot:2"}],
        verdict="alive",
    )
    assert observation.assessment == "step_process_active"
    assert not observation.escalate


def test_unknown_step_process_on_started_event_is_unverifiable_not_lost() -> None:
    observation = _project(
        [{"sequence": 2, "event_type": "PROCESS_STARTED", "pid": 7, "process_identity": "boot:2"}],
        verdict="unknown",
    )
    assert observation.assessment == "unverifiable"
    assert not observation.escalate


def test_unknown_termination_requested_process_is_unverifiable_not_lost() -> None:
    observation = _project(
        [
            {
                "sequence": 2,
                "event_type": "TERMINATION_REQUESTED",
                "pid": 7,
                "process_identity": "boot:2",
            }
        ],
        verdict="unknown",
    )
    assert observation.assessment == "unverifiable"
    assert not observation.escalate


def test_no_identity_is_unverifiable_never_healthy() -> None:
    observation = _project([{"sequence": 2, "event_type": "PROCESS_STARTED", "pid": 7}])
    assert observation.assessment == "unverifiable"
    assert not observation.escalate
