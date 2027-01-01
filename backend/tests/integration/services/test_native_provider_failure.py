"""Managed provider observations through the original broker, worker and Journal."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from oh_goon.cli import main
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.vocabulary import FleetRunEventType, FleetRunOutcome, GameTapeStatus
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from tests.fakes.native_context import controlled_native_context

_PRIVATE = "SYNTHETIC_UPSTREAM_BODY_DO_NOT_RETAIN"


@pytest.mark.process
@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bwrap") is None, reason="Bubblewrap required"
)
@pytest.mark.parametrize(
    ("status", "code", "kind", "acceptance", "tool_reported"),
    (
        pytest.param(
            429, "rate_limit_exceeded", "transient_refusal", "rejected", False, id="rate-limit"
        ),
        pytest.param(
            429, "rate_limit_exceeded", "transient_refusal", "rejected", True, id="reported-tool"
        ),
        pytest.param(401, None, "authentication", "unknown", False, id="authentication"),
        pytest.param(503, None, "unknown", "unknown", False, id="ambiguous-service-error"),
        pytest.param(200, None, None, None, False, id="forged-native-rate-limit"),
    ),
)
def test_managed_refusal_requires_provider_evidence_and_preserves_original_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
    code: str | None,
    kind: str | None,
    acceptance: str | None,
    tool_reported: bool,
) -> None:
    # Keep the native report and physical exit identical even for HTTP success.
    error = {"message": _PRIVATE, **({"code": code} if code else {})}
    body = {"choices": [{"message": {"content": "ok"}}]} if status == 200 else {"error": error}
    with controlled_native_context(
        tmp_path,
        monkeypatch,
        agent="pi",
        verification_value=42,
        provider_failure_probe=(status, json.dumps(body).encode()),
        report_tool=tool_reported,
    ) as case:
        detail = case.detail
        run_id = detail.run.fleet_run_id
        assert detail.outcome is FleetRunOutcome.ATTENTION_REQUIRED, getattr(
            detail.run, "failure", None
        )
        case.assert_prompt_transport()
        assert len(case.requests) == 1
        assert case.source.read_text() == "VALUE = 41\n"
        native, verifier = detail.game_tape.repositories[0].steps
        assert native.status is GameTapeStatus.FAILED and native.exit_code == 17
        assert verifier.status is GameTapeStatus.SKIPPED and verifier.attempts == ()
        (claim,) = native.native_agent_observations
        assert claim.authority == "UNTRUSTED_HARNESS_CLAIM" and claim.failed
        assert any(event.kind == "tool" for event in claim.events) is tool_reported
        assert any("HTTP 429 rate_limit_exceeded" in event.summary for event in claim.events)
        (attempt,) = native.attempts
        assert attempt.physical_execution_id and attempt.observed_returncode == 17
        assert attempt.supervisor and attempt.supervisor.final_process_group_quiescent is True
        assert native.settlement.cleanup == "VERIFIED"
        assert detail.operations[0].resource_settlement == "SETTLED"
        events = case.runtime.runs.events(run_id)
        assert not events.has_more
        assert (
            sum(event.event_type is FleetRunEventType.RUN_ADMITTED for event in events.events) == 1
        )
        live = case.runtime.runs.game_tape_live_output(run_id).model_dump_json()
        for value in (detail.model_dump_json(), events.model_dump_json(), live):
            assert _PRIVATE not in value and "host-only-key" not in value

    # Open a fresh observer after the broker and worker have gone away.
    database = LocalDatabase(tmp_path / "custom.sqlite", read_only=True)
    before = database.durable_revision()
    view = Journal(database).read_view()
    reopened = view.required_run_detail(run_id)
    assert reopened.outcome is detail.outcome and reopened.operations == detail.operations
    assert view.run_events(run_id) == events
    assert database.durable_revision() == before and len(case.requests) == 1
    evidence = reopened.operations[0].evidence
    assert isinstance(evidence, FleetPlanOperationEvidence)
    (original,) = evidence.plan.steps[0].attempts
    (reported,) = reopened.feedback.steps[0].attempts
    assert (
        original.physical_execution_id
        == reported.physical_execution_id
        == attempt.physical_execution_id
    )
    assert original.provider_failure == reported.provider_failure == attempt.provider_failure
    assert reopened.feedback.steps[0].diagnostic.classification == "unknown_execution"
    failure = original.provider_failure
    if kind is None:
        assert failure is None
    else:
        assert failure is not None
        assert (failure.origin, failure.kind, failure.acceptance) == ("provider", kind, acceptance)
        assert failure.stage == "response_headers"
        assert failure.http_status == status and failure.rejection_code == code
        assert not failure.multiple_requests
        assert failure.tool_effects == ("reported" if tool_reported else "unknown")

    if status == 429 and not tool_reported:
        capsys.readouterr()
        assert main(["runs", "feedback", run_id, "--json"]) == 0
        structured = capsys.readouterr()
        observed = json.loads(structured.out)
        assert observed.pop("_cli")["exit_code"] == 0
        assert observed == reopened.feedback.model_dump(mode="json", by_alias=True)
        assert main(["runs", "feedback", run_id]) == 0
        human = capsys.readouterr()
        assert any(
            all(
                field in line
                for field in ("transient_refusal", "response_headers", "rejected", "429")
            )
            for line in human.out.splitlines()
        )
        for value in (structured.out, structured.err, human.out, human.err):
            assert _PRIVATE not in value and "host-only-key" not in value
        assert database.durable_revision() == before and len(case.requests) == 1
