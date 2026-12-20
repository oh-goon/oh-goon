"""Compare synthetic repair feedback at its intended recipients and at diagnostics."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx2
import pytest
from tests.unit.integrations.test_agent_repair_stream_outputs import _source
from tests.unit.services.test_agent_regression_recovery import _Case, _case

from oh_goon.core.models.agent_providers import AgentConnection, AgentMessage
from oh_goon.core.models.agent_review import AgentReviewRecord, accept_review
from oh_goon.core.models.fleet_plan import ResolvedAgentStep, ResolvedCommandStep
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.engine.command import CommandResult
from oh_goon.integrations._fleet_plan_step_outcome import from_command
from oh_goon.integrations._fleet_plan_step_retry import _successful_direct_publication
from oh_goon.integrations.agent_provider_client import (
    AgentProviderClient,
    AgentProviderRequestError,
    resolve_agent_connection,
)
from oh_goon.integrations.agent_review_execution import provider_agent_request
from oh_goon.integrations.fleet_plan_step_output_observation import observed_step_diagnostic
from oh_goon.runtime.diagnostics import DiagnosticRouter, JsonlDiagnosticSink
from oh_goon.runtime.game_tape_live_output import GameTapeLiveOutputStore

type _Trace = dict[str, object]
type _Field = tuple[str | int, ...]

# Exact fields permitted and required to change for these equal-length inputs.
# Keep keys and list indexes distinct, including keys that contain dots.
_INPUT = (1, "content", "context", "regression_feedback", "feedback", 0)
_REVIEW: set[_Field] = {
    (*_INPUT, "text"),
    (*_INPUT, "sha256"),
    (*_INPUT, "source", "sha256"),
}
_ADJUDICATION: set[_Field] = _REVIEW | {(1, "content", "context", "reviews", 0, "summary")}
_STEP = ("repositories", 0, "steps", 0)
_OUTPUT = (*_STEP, "outputs", 0)
# A fingerprint is observable too. Allow it only at its designated recipient.
_RELEASES: dict[str, set[_Field]] = {
    "feedback": {
        ("steps", 0, "stdout_evidence", "sha256"),
        ("steps", 0, "outputs", 0, "sha256"),
        ("steps", 0, "outputs", 0, "retained_sha256"),
        ("steps", 0, "retained_diagnostics", 0, "sha256"),
        ("steps", 0, "retained_diagnostics", 0, "text"),
    },
    "review prompt": _REVIEW,
    "review headers": set(),
    "review provider": {("messages", *path) for path in _REVIEW},
    "review record": {("summary",)},
    "adjudicate prompt": _ADJUDICATION,
    "adjudicate headers": set(),
    "adjudicate provider": {("messages", *path) for path in _ADJUDICATION},
    "provider refusal": set(),
    "diagnostic": set(),
    "diagnostic log": set(),
    "live Game Tape": set(),
    "failed Game Tape": {
        ("issue_focus", 0, "signature_id"),
        (*_STEP, "attempts", 0, "stdout_evidence", "sha256"),
        (*_STEP, "stdout_evidence", "sha256"),
        (*_OUTPUT, "sha256"),
        (*_OUTPUT, "retained_stream", "text"),
        (*_OUTPUT, "retained_stream", "sha256"),
        (*_OUTPUT, "retained_stream", "source", "sha256"),
        (*_STEP, "failure", "signature_id"),
        (*_STEP, "failure", "evidence_sha256"),
    },
    "review Game Tape": {
        ("execution_reference", "plan_id"),
        ("execution_reference", "identity", "digest"),
    },
}


def _publication(case: _Case, original: FleetRunDetail, note: str) -> FleetRunDetail:
    """Vary the failed command's stdout while preserving the original fixture identities."""
    (step,) = case.campaign.plan.steps
    assert isinstance(step, ResolvedCommandStep)
    data = original.model_dump(round_trip=True)
    (recorded,) = data["operations"][0]["evidence"]["plan"]["steps"]
    (attempt,) = recorded["attempts"]
    stdout = note + "\n"
    command = CommandResult(
        argv=step.argv,
        returncode=1,
        stdout=stdout,
        stderr="",
        stdout_evidence=_source(stdout.encode()),
        physical_execution_id=attempt["physical_execution_id"],
    )
    result = _successful_direct_publication(step, from_command(command), case.repository)
    recorded["stdout_evidence"] = attempt["stdout_evidence"] = command.stdout_evidence
    recorded["outputs"] = result.output_evidence
    return FleetRunDetail.model_validate(data)


def _provider(
    case: _Case, trace: _Trace, respond: Callable[[dict[str, Any]], httpx2.Response]
) -> str:
    """Use the selected connection and real serializer with an in-memory receiver."""
    campaign = case.campaign
    step = campaign.plan.steps[0]
    assert isinstance(step, ResolvedAgentStep)
    request = provider_agent_request(
        step, campaign.handoffs[step.step_id], repository_evidence="Synthetic repository evidence"
    )
    messages = request["messages"]
    phase = campaign.phase
    prompt = deepcopy(messages)
    prompt[1]["content"] = json.loads(messages[1]["content"])
    trace[f"{phase} prompt"] = prompt
    connection = AgentConnection.model_validate(request["connection"])
    selected = resolve_agent_connection(connection, {})
    assert not selected.allow_provider_history
    assert connection.provider_name == "test" and not selected.headers
    boundary = f"{phase} provider"

    def receive(wire: httpx2.Request) -> httpx2.Response:
        if boundary in trace:
            pytest.fail(f"Duplicate request at {boundary}")
        assert wire.method == "POST"
        assert str(wire.url) == "http://127.0.0.1:12345/chat/completions"
        trace[f"{phase} headers"] = tuple(wire.headers.multi_items())
        body = json.loads(wire.content)
        assert body["model"] == "synthetic/reviewer"
        if body["messages"] != messages:
            pytest.fail(f"{phase} provider received different messages")
        delivered = json.loads(body["messages"][1]["content"])
        body["messages"][1]["content"] = delivered
        trace[boundary] = body
        return respond(delivered["context"])

    client = AgentProviderClient(transport=httpx2.MockTransport(receive))
    return client.complete(selected, tuple(AgentMessage(**m) for m in messages)).text


def _diagnostics(case: _Case, trace: _Trace, error: AgentProviderRequestError, log: Path) -> None:
    """Replay the sanitized refusal through the Step diagnostic and log owners."""
    live = GameTapeLiveOutputStore()
    live.open_run("fixture")
    emit = observed_step_diagnostic(
        step=case.campaign.plan.steps[0],
        attempt_number=1,
        observer=live.observer("fixture", "repo"),
        diagnostics=DiagnosticRouter((JsonlDiagnosticSink(log),)),
        host_environment={},
        fleet_run_id="fixture",
        repository_id="repo",
    )
    event = emit(str(error), error)
    failure = error.provider_failure
    assert failure.kind == "transient_refusal" and failure.acceptance == "rejected"
    assert failure.http_status == 429 and failure.rejection_code == "rate_limit_exceeded"
    assert "HTTP 429" in event.message and event.exception_type == type(error).__name__
    trace["provider refusal"] = (str(error), error.provider_failure)
    trace["diagnostic"] = event.model_dump(exclude={"event_id", "observed_at"})
    entry = json.loads(log.read_bytes())
    assert entry.pop("event_id") == event.event_id
    assert entry.pop("observed_at") == event.observed_at
    assert entry["message"] == event.message
    trace["diagnostic log"] = entry
    (chunk,) = live.snapshot("fixture").chunks
    assert chunk.stream == "stderr" and chunk.text == event.message + "\n"
    trace["live Game Tape"] = chunk.model_dump(exclude={"emitted_at"})


def _observe(
    case: _Case, original: FleetRunDetail, note: str, expected_summary: str, log: Path
) -> _Trace:
    trace: _Trace = {}
    failed = _publication(case, original, note)
    feedback = failed.feedback
    (retained,) = feedback.steps[0].retained_diagnostics
    assert retained.authority == "untrusted_recorded_data" and retained.text == note
    trace["feedback"] = feedback.model_dump(mode="json")
    assert case.campaign.advance(failed) is None
    assert case.campaign.phase == "review"
    reviewer = case.campaign.plan.steps[0].step_id
    records = case.reviews()
    template = records[reviewer]
    assert isinstance(template, AgentReviewRecord)

    def received_feedback(context: dict[str, Any]) -> str:
        (entry,) = context["regression_feedback"]["feedback"]
        assert entry["text"] == note and entry["sha256"] == retained.sha256
        assert entry["physical_execution_id"] == retained.physical_execution_id
        return str(entry["text"])

    def review(context: dict[str, Any]) -> httpx2.Response:
        # The branch conveys information even though neither summary contains the source.
        summary = (
            "Inspect parser" if received_feedback(context) == "1 of 4 failed" else "Inspect writer"
        )
        answer = template.model_copy(update={"summary": summary})
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": answer.model_dump_json()},
                    }
                ]
            },
        )

    reply = _provider(case, trace, review)
    record = accept_review(reply, case.campaign.handoffs[reviewer], reviewer)
    if record.summary != expected_summary:
        pytest.fail("Unexpected summary at review record")
    trace["review record"] = record.model_dump(mode="json")
    records[reviewer] = record
    reviewed = case.detail(records)
    assert case.campaign.advance(reviewed) is None
    assert case.campaign.phase == "adjudicate"

    def refuse(context: dict[str, Any]) -> httpx2.Response:
        received_feedback(context)
        summary = context["reviews"][0]["summary"]
        assert summary == record.summary and note not in summary
        # A recognized rejection exercises the client's bounded body parser.
        return httpx2.Response(
            429, json={"error": {"code": "rate_limit_exceeded", "message": summary}}
        )

    with pytest.raises(AgentProviderRequestError, match="HTTP 429") as rejected:
        _provider(case, trace, refuse)
    _diagnostics(case, trace, rejected.value, log)
    tape = failed.game_tape
    stream = tape.repositories[0].steps[0].outputs[0].retained_stream
    assert stream is not None and stream.text == note and stream.sha256 == retained.sha256
    trace["failed Game Tape"] = tape.model_dump(mode="json")
    # The second set of review records was accepted at a different wall-clock instant.
    times = {"started_at", "finished_at"}
    trace["review Game Tape"] = reviewed.game_tape.model_dump(
        mode="json",
        exclude={
            "receipt": times | {"accepted_at"},
            "repositories": {"__all__": times},
            "team": times,
        },
    )
    return trace


def _changes(a: object, b: object, prefix: _Field = ()) -> Iterator[_Field]:
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        for key in a:
            yield from _changes(a[key], b[key], (*prefix, key))
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for index, (left, right) in enumerate(zip(a, b, strict=True)):
            yield from _changes(left, right, (*prefix, index))
    elif type(a) is not type(b) or a != b:
        yield prefix


def test_indirect_feedback_disclosure(tmp_path: Path) -> None:
    case = _case(tmp_path)
    case.enter_regression()
    original = case.detail(failed=True)
    a = _observe(
        deepcopy(case), original, "1 of 4 failed", "Inspect parser", tmp_path / "log/a.jsonl"
    )
    b = _observe(
        deepcopy(case), original, "3 of 4 failed", "Inspect writer", tmp_path / "log/b.jsonl"
    )
    assert list(a) == list(b) == list(_RELEASES)
    for name, allowed in _RELEASES.items():
        changes = set(_changes(a[name], b[name]))
        if changes - allowed:
            pytest.fail(f"Unauthorized difference at {name}")
        if allowed - changes:
            pytest.fail(f"Missing positive delivery at {name}")
