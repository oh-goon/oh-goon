"""Exercise a durable supervision stop and manual fallback in a disposable local runtime."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from oh_goon.core.models.agent_repair import AgentRepairStopReason
from oh_goon.core.models.run import FleetRunState
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.runtime.journal import CampaignSupervisionStopped
from tests.integration.services.test_agent_provider_failover import (
    _CAMPAIGN,
    _campaign,
    _controller,
)

pytestmark = [
    pytest.mark.process,
    pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux supervisor custody"),
]


def _cli(*args: str, expected: int = 0) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-I", "-m", "oh_goon", "runs", *args, "--json"],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == expected, result.stderr.decode()[-1500:]
    assert len(result.stdout) <= 1024 * 1024
    value: dict[str, Any] = json.loads(result.stdout)
    return value


def test_stopped_supervisor_still_accepts_cancellation_through_original_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        _campaign(tmp_path, monkeypatch, primary="hold") as case,
        _controller(case) as runtime,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        future = pool.submit(runtime.plans.repair, **case.repair)
        try:
            assert case.primary.received.wait(40)
            earlier = runtime.runs.agent_campaign(_CAMPAIGN)["operator"]
            stop = _cli(
                "supervision",
                "disable",
                "--reason",
                "duplicate_effect",
                "--request-id",
                "hold",
                "--expected-revision",
                "0",
            )
            observed = runtime.runs.agent_campaign(_CAMPAIGN)["operator"]
            assert observed["state"] == "disabled" and observed["allowed_actions"] == ["cancel"]
            assert observed["revision"] == stop["revision"] > earlier["revision"]
            assert observed["authority_token"] != earlier["authority_token"]
            receipt = _cli(
                "campaign-control",
                _CAMPAIGN,
                "cancel",
                "--expected-revision",
                str(observed["revision"]),
                "--authority-token",
                observed["authority_token"],
                "--request-id",
                "cancel-1",
            )
            assert receipt["active_run_id"] == _CAMPAIGN
            result = future.result(timeout=45)
            assert result.stop_reason is AgentRepairStopReason.CANCELLED
        finally:
            case.primary.release.set()
        assert not case.alternate.calls and len(case.primary.calls) == 1
        assert result.admitted_run_ids == (_CAMPAIGN,)
        assert _cli("supervision", "status")["revision"] == stop["revision"]


def test_disable_drains_original_child_and_never_grants_new_work_on_reapproval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _campaign(tmp_path, monkeypatch, primary="clean") as case, _controller(case) as runtime:
        start = runtime.runs.start_prepared_plan
        initial = _cli("supervision", "status")
        assert initial["enabled"] and initial["revision"] == 0
        disable = (
            "supervision",
            "disable",
            "--reason",
            "operator_hold",
            "--request-id",
            "hold-1",
            "--expected-revision",
            "0",
        )

        def stop_after_admission(target: FleetPlanTarget, **kwargs: Any) -> FleetRunState:
            admitted = start(target, **kwargs)
            assert admitted.fleet_run_id == _CAMPAIGN
            change = _cli(*disable)
            assert not change["enabled"]
            assert _cli(*disable) == change
            return admitted

        with monkeypatch.context() as patch:
            patch.setattr(runtime.runs, "start_prepared_plan", stop_after_admission)
            drained = runtime.plans.repair(**case.repair)
        assert drained.stop_reason is AgentRepairStopReason.SUPERVISION_DISABLED
        assert drained.admitted_run_ids == (_CAMPAIGN,)
        assert drained.attempts[0].outcome.value == "SUCCESS"
        assert not drained.test_passed and len(case.primary.calls) == 1
        snapshot = _cli("campaign", _CAMPAIGN, "--operator-only")
        assert snapshot["stop_reason"] == "supervision_disabled"
        blocked = case.repair.copy()
        blocked["fleet_run_id"] = "later"
        with pytest.raises(CampaignSupervisionStopped):
            runtime.plans.repair(**blocked)
        assert not runtime.runs.campaign_journal("later").records
        assert len(case.primary.calls) == 1
        manual = case.repair.copy()
        manual.update(automatic_recovery=False, failover_connections=(), fleet_run_id="manual")
        assert runtime.plans.repair(**manual).converged
        assert len(case.primary.calls) == 2
        status = _cli("supervision", "status")
        assert not status["enabled"] and status["change"]["request_id"] == "hold-1"
        enable = ("supervision", "enable", "--request-id", "enable-1", "--expected-revision")
        _cli(*enable, str(status["revision"]), expected=2)
        _cli(*enable, "0", "--confirm-reviewed", expected=2)
        assert _cli(*enable, str(status["revision"]), "--confirm-reviewed")["enabled"]
        replay = _cli(*disable)
        assert replay["enabled"] and replay["request_revision"] == status["revision"]
        assert replay["revision"] > replay["request_revision"]
        assert _cli("campaign", _CAMPAIGN, "--operator-only")["operator"] == snapshot["operator"]
        assert runtime.plans.repair(**case.repair).admitted_run_ids == (_CAMPAIGN,)
        assert len(case.primary.calls) == 2
        assert runtime.plans.repair(**blocked).converged
        assert len(case.primary.calls) == 3 and not case.alternate.calls
