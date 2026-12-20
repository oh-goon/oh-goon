"""The local API controls only the supervised campaign observed by the operator."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from oh_goon.api import dependencies
from oh_goon.api.app import create_app
from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import RuntimeSafetyStale
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentRepairStopReason,
)
from oh_goon.core.models.run import FleetRunState
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.vocabulary import FleetRunEventType
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from tests.integration.api.client import authenticated_api_client
from tests.integration.services.test_agent_provider_failover import (
    _CAMPAIGN,
    _campaign,
    _controller,
)

pytestmark = [
    pytest.mark.process,
    pytest.mark.skipif(
        sys.platform != "linux", reason="Supervision requires Linux process identity"
    ),
]

_PATH = f"/api/fleet/runs/campaigns/{_CAMPAIGN}"


def _client(runtime: ApplicationRuntime) -> TestClient:
    app = create_app(local_access_token="campaign-control-test-token")
    app.dependency_overrides[dependencies.fleet_run_control_plane] = lambda: runtime.runs
    return authenticated_api_client(app)


def _observe(client: TestClient) -> dict[str, Any]:
    response = client.get(_PATH)
    assert response.status_code == 200, response.text
    assert "synthetic-primary-secret" not in response.text
    assert "synthetic-alternate-secret" not in response.text
    assert "PRIVATE_PROVIDER_ERROR_CANARY" not in response.text
    operator: dict[str, Any] = response.json()["operator"]
    return operator


def _request(observed: dict[str, Any], action: str) -> dict[str, Any]:
    return dict(
        action=action,
        expected_revision=observed["revision"],
        authority_token=observed["authority_token"],
        request_id="operator-" + action,
    )


def test_cancel_active_campaign_acknowledges_original_worker_separately_from_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        _campaign(tmp_path, monkeypatch, primary="hold") as case,
        _controller(case) as runtime,
        closing(_client(runtime)) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        future = pool.submit(runtime.plans.repair, **case.repair)
        try:
            assert case.primary.received.wait(35)
            observed = _observe(client)
            assert observed["state"] == "running" and observed["active_run_id"] == _CAMPAIGN
            assert (
                observed["remaining_runs"] == 5
                and observed["current_provider"] == "primary:primary-review"
            )
            assert observed["cleanup"] == "pending"
            assert observed["active_seconds"] > 0
            body = _request(observed, "cancel")
            denied = client.post(
                _PATH + "/controls", json=body, headers={"X-Oh-Goon-Local-Access": "wrong-token"}
            )
            assert denied.status_code == 401
            for change in ({"write_roots": ["extra"]}, {"budget": 99}, {"action": "restart"}):
                assert client.post(_PATH + "/controls", json={**body, **change}).status_code == 422
            assert (
                client.post(
                    _PATH + "/controls", json={**body, "authority_token": "a" * 64}
                ).status_code
                == 409
            )
            assert _observe(client)["controls"] == []
            sent = client.post(_PATH + "/controls", json=body)
            assert sent.status_code == 200, sent.text
            receipt = sent.json()
            assert receipt["active_run_id"] == _CAMPAIGN and "cleanup" not in receipt
            assert client.post(_PATH + "/controls", json=body).json() == receipt
            assert (
                client.post(_PATH + "/controls", json=_request(observed, "pause")).status_code
                == 409
            )
            cancelled = future.result(timeout=45)
            assert cancelled.stop_reason is AgentRepairStopReason.CANCELLED
        finally:
            case.primary.release.set()
        assert cancelled.admitted_run_ids == (_CAMPAIGN,) and not case.alternate.calls
        final = _observe(client)
        assert not final["allowed_actions"] and not final["active_run_id"]
        assert final["state"] == "stopped" and final["controls"] == [receipt]
        assert final["cleanup"] in {"verified", "unresolved"}
        view = Journal(LocalDatabase(case.database, read_only=True)).read_view()
        events = view.run_events(_CAMPAIGN).events
        assert sum(e.event_type == FleetRunEventType.RUN_CANCEL_REQUESTED for e in events) == 1
        assert view.required_run_detail(_CAMPAIGN).run.status.terminal


@pytest.mark.parametrize("stale_safety", [False, True], ids=["phase-admission", "safety-cut"])
def test_pause_resume_during_admission_revalidates_exact_replacement_without_replaying_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stale_safety: bool,
) -> None:
    with (
        _campaign(tmp_path, monkeypatch) as case,
        _controller(case) as runtime,
        closing(_client(runtime)) as client,
    ):
        start = runtime.runs.start_prepared_plan
        prepared: list[tuple[str, int | None]] = []

        def intervene(target: FleetPlanTarget, **kwargs: Any) -> FleetRunState:
            context = target.agent_repair
            assert context is not None
            if context.attempt == 2:
                prepared.append((kwargs["fleet_run_id"], context.control_revision))
                if len(prepared) == 1:
                    for action in ("pause", "resume"):
                        preview = _observe(client)
                        response = client.post(_PATH + "/controls", json=_request(preview, action))
                        assert response.status_code == 200, response.text
                    assert not case.alternate.calls
                    if stale_safety:
                        # The outer lease can reject a changed database cut before
                        # the inner phase linkage sees the control revision.
                        raise RuntimeSafetyStale("The control changed the planned cut")
            return start(target, **kwargs)

        monkeypatch.setattr(runtime.runs, "start_prepared_plan", intervene)
        result = runtime.plans.repair(**case.repair)
        assert result.converged, (result.stop_reason, result.message)
        observed = _observe(client)
        assert observed["state"] == "stopped"
        assert observed["allowed_actions"] == [] and observed["authority_token"] is None
        assert [r["action"] for r in observed["controls"]] == ["pause", "resume"]
        resumed = observed["controls"][-1]
        assert prepared == [
            (result.admitted_run_ids[1], None),
            (result.admitted_run_ids[1], resumed["revision"]),
        ]
        assert len(result.admitted_run_ids) == 3 and len(case.alternate.calls) == 1
        assert len(case.primary.calls) == 1
        final = result.attempts[-1].run.target
        assert isinstance(final, FleetPlanTarget) and final.agent_repair
        assert observed["final_candidate"] == final.agent_repair.candidate_identity
        assert observed["cleanup"] == "verified"
        assert observed["remaining_runs"] == 3
        assert observed["elapsed_seconds"] == pytest.approx(
            observed["active_seconds"] + observed["waiting_seconds"] + observed["unknown_seconds"]
        )


def test_cancel_backoff_prevents_alternate_and_retains_idempotent_receipt_after_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _campaign(tmp_path, monkeypatch) as case:
        with _controller(case) as runtime, closing(_client(runtime)) as client:
            commit = runtime.runs.commit_agent_campaign_decision
            requests: list[dict[str, Any]] = []

            def cancel_at_selection(choice: AgentCampaignDecision) -> AgentCampaignReadback:
                durable = commit(choice)
                if choice.provider_switch:
                    observed = _observe(client)
                    assert observed["switch_reason"] == "transient_refusal"
                    assert observed["current_provider"] == "alternate:alternate-review"
                    assert observed["active_run_id"] is None
                    request = _request(observed, "cancel")
                    response = client.post(_PATH + "/controls", json=request)
                    assert response.status_code == 200, response.text
                    requests.append(request)
                return durable

            monkeypatch.setattr(runtime.runs, "commit_agent_campaign_decision", cancel_at_selection)
            result = runtime.plans.repair(**case.repair)
            assert result.stop_reason is AgentRepairStopReason.CANCELLED
            assert result.admitted_run_ids == (_CAMPAIGN,) and len(requests) == 1
            original = _observe(client)
            assert original["waiting_seconds"] > 0 and original["cleanup"] == "verified"
        with _controller(case, restart=True) as reopened, closing(_client(reopened)) as other:
            revision = reopened.runs.campaign_journal(_CAMPAIGN).journal_revision
            assert _observe(other) == original
            response = other.post(_PATH + "/controls", json=requests[0])
            assert response.status_code == 200 and response.json() == original["controls"][0]
            assert (
                other.post(
                    _PATH + "/controls", json={**requests[0], "action": "resume"}
                ).status_code
                == 409
            )
            assert reopened.runs.campaign_journal(_CAMPAIGN).journal_revision == revision
        assert len(case.primary.calls) == 1 and not case.alternate.calls
