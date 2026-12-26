from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from oh_goon.core.models.liveness import LivenessObservation, LivenessRequest
from oh_goon.core.vocabulary import FleetRunEventType
from oh_goon.runtime.process_group import LocalProcessLivenessProbe
from oh_goon.services.effect_recovery import RepositoryEffectRecovery


class FakeProbe:
    """Deterministic alternative probe: verdict by execution_id."""

    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts = verdicts

    def observe(self, request: LivenessRequest) -> LivenessObservation:
        return LivenessObservation(
            execution_id=request.execution_id,
            verdict=self.verdicts.get(request.execution_id, "unknown"),  # type: ignore[arg-type]
            source="fake",
            observed_at=datetime.now(UTC),
            identity_matched=self.verdicts.get(request.execution_id) == "alive",
        )


def _service(probe: object) -> RepositoryEffectRecovery:
    return RepositoryEffectRecovery(
        None,
        None,
        None,
        None,
        None,
        None,
        liveness_probe=probe,  # type: ignore[arg-type]
    )


def _view(events_by_run: dict[str, list[object]]) -> SimpleNamespace:
    def active_runs():
        return [SimpleNamespace(fleet_run_id=run_id) for run_id in events_by_run]

    def run_events(run_id: str):
        return SimpleNamespace(events=events_by_run[run_id])

    return SimpleNamespace(active_runs=active_runs, run_events=run_events)


def _started(run_id: str, pid: int = 42, identity: str = "boot:1") -> SimpleNamespace:
    return SimpleNamespace(
        event_type=FleetRunEventType.RUN_STARTED, owner_pid=pid, owner_process_identity=identity
    )


def test_substituted_probe_discovers_dead_owner_without_touching_recovery_logic() -> None:
    service = _service(FakeProbe({"fleet-dead": "dead", "fleet-live": "alive"}))
    view = _view(
        {
            "fleet-dead": [_started("fleet-dead")],
            "fleet-live": [_started("fleet-live")],
            "fleet-unknown": [_started("fleet-unknown")],
            "fleet-noidentity": [SimpleNamespace(event_type=FleetRunEventType.RUN_STARTED)],
        }
    )
    assert service._discover_abandoned_runs(view) == frozenset({"fleet-dead"})


def test_default_probe_reports_current_process_alive() -> None:
    probe = LocalProcessLivenessProbe()
    import os

    try:
        stat_text = open(f"/proc/{os.getpid()}/stat").read()
        start_ticks = stat_text.rsplit(")", 1)[1].split()[19]
        boot_id = open("/proc/sys/kernel/random/boot_id").read().strip()
        identity = f"{boot_id}:{start_ticks}"
    except OSError:
        return
    observation = probe.observe(
        LivenessRequest(execution_id="self", pid=os.getpid(), process_identity=identity)
    )
    assert observation.verdict == "alive"
    assert observation.identity_matched


def test_unreadable_process_identity_is_unknown(monkeypatch):
    import os
    from pathlib import Path

    def denied(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(Path, "read_text", denied)
    assert (
        LocalProcessLivenessProbe()
        .observe(LivenessRequest(execution_id="self", pid=os.getpid(), process_identity="boot:1"))
        .verdict
        == "unknown"
    )
