"""One real supervised review per provider, using only synthetic loopback replies."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest
import yaml

from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.models.agent_providers import AgentConnection, AgentModel, AgentProvider
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentRepairBudget,
    AgentRepairResult,
    AgentRepairStopReason,
    provider_connection_digest,
)
from oh_goon.core.models.run import CompletedFleetRun
from oh_goon.core.product_identity import repository_id
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.goon_templates import GoonTemplateStore
from oh_goon.runtime.journal import Journal
from oh_goon.services.execution_lock_persistence import write_execution_lock
from tests.factories.agent_review import agent_review_case

pytestmark = [
    pytest.mark.process,
    pytest.mark.skipif(
        sys.platform != "linux", reason="Supervision requires Linux process identity"
    ),
]

_CAMPAIGN = "provider-review"
_PRIVATE = "PRIVATE_PROVIDER_ERROR_CANARY"


@dataclass(frozen=True)
class _Provider:
    connection: AgentConnection
    calls: list[tuple[str | None, bytes]]
    received: Event
    release: Event

    def one_review(self) -> dict[str, Any]:
        ((authorization, raw),) = self.calls
        assert authorization == f"Bearer synthetic-{self.connection.provider_name}-secret"
        assert _PRIVATE.encode() not in raw
        assert b"synthetic-primary-secret" not in raw and b"synthetic-alternate-secret" not in raw
        request = json.loads(raw)
        assert request["model"] == self.connection.selection.model
        source: dict[str, Any] = json.loads(request["messages"][1]["content"])
        assert "Hashmarks" in source["repository_evidence"]
        return source


@contextmanager
def _provider(name: str, mode: str, monkeypatch: pytest.MonkeyPatch) -> Generator[_Provider]:
    calls: list[tuple[str | None, bytes]] = []
    received, release = Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.connection.settimeout(5)
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 128 * 1024 or len(calls) >= 3:
                self.send_error(413)
                return
            raw = self.rfile.read(size)
            calls.append((self.headers.get("Authorization"), raw))
            received.set()
            if mode == "hold":
                release.wait(timeout=25)
                self.close_connection = True
                return
            if mode == "lost_ack":
                self.close_connection = True
                return
            if mode in {"clean", "finding", "echo"} or (mode == "partial" and len(calls) == 1):
                source = json.loads(json.loads(raw)["messages"][1]["content"])
                findings = []
                if mode == "finding":
                    member = next(m for m in source["repository"] if m["path"] == "repo/code.txt")
                    findings.append(
                        {
                            "finding_id": "original-defect",
                            "explanation": "Broken candidate",
                            "evidence": [
                                {"path": member["path"], "sha256": member["sha256"], "line": 1}
                            ],
                        }
                    )
                record = {
                    "schema": "oh-goon.agent-review/v1",
                    **source["identity"],
                    "verdict": "FINDING" if findings else "CLEAN",
                    "summary": "Reviewed captured candidate",
                    "reviewed_paths": [member["path"] for member in source["repository"]],
                    "findings": findings,
                }
                if mode == "echo":
                    record["summary"] = self.headers["Authorization"].removeprefix("Bearer ")
                content = json.dumps(record)
                if mode == "echo":
                    content = content.replace("-", r"\u002d")
                choice = {"finish_reason": "stop", "message": {"content": content}}
                status, payload = 200, json.dumps({"choices": [choice]}).encode()
            else:
                status = 401 if mode == "auth" else 429
                error = {"code": "rate_limit_exceeded", "message": _PRIVATE}
                payload = json.dumps({"error": error}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *_args: object) -> None:
            pass

    key = f"TEST_{name.upper()}_KEY"
    monkeypatch.setenv(key, f"synthetic-{name}-secret")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = False
        connection = AgentConnection(
            profile=f"{name}-review",
            provider_name=name,
            provider=AgentProvider(
                api="openai-chat-completions",
                base_url=f"http://127.0.0.1:{server.server_port}",
                api_key_env=key,
            ),
            selection=AgentModel(provider=name, model=f"synthetic/{name}", max_output_tokens=8192),
        )
        thread = Thread(target=partial(server.serve_forever, poll_interval=0.01))
        thread.start()
        try:
            yield _Provider(connection, calls, received, release)
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


@dataclass(frozen=True)
class _Campaign:
    primary: _Provider
    alternate: _Provider
    repair: dict[str, Any]
    database: Path


@contextmanager
def _campaign(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    primary: str = "refuse",
    alternate: str = "clean",
    repaired: bool = True,
) -> Generator[_Campaign]:
    database = root / "state/runtime.sqlite"
    for variable, location in (
        ("OH_GOON_DB", database),
        ("XDG_CONFIG_HOME", root / "config"),
        ("XDG_DATA_HOME", root / "data"),
        ("XDG_STATE_HOME", root / "state"),
    ):
        monkeypatch.setenv(variable, str(location))
    with (
        _provider("primary", primary, monkeypatch) as first,
        _provider("alternate", alternate, monkeypatch) as second,
    ):
        resolver, path, repo, options = agent_review_case(root)
        options["connection"] = first.connection
        plan = yaml.safe_load(
            GoonTemplateStore().source("agents/agentic-review-repair-loop").content
        )
        plan.pop("inputs")
        plan["execution"] = {"purpose": "verification"}
        reviewers = 2 if primary == "partial" else 1
        plan["goons"] = [
            edge
            for i, edge in enumerate(plan["goons"])
            if i < reviewers or edge["phase"] != "review"
        ]
        path.write_text(yaml.safe_dump(plan, sort_keys=False))
        candidate = "repaired\n" if repaired else "broken\n"
        (repo / "code.txt").write_text(candidate)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        frozen, _, _ = resolver.resolve_frozen_agents(path, **options)
        lock = root / "goon.lock"
        write_execution_lock(lock, build_execution_lock(frozen))
        before = lock.read_bytes()
        repair = dict(
            plan_path=path,
            repository_id=repository_id(repo),
            budget=AgentRepairBudget(max_attempts=2, timeout_seconds=180, step_timeout_seconds=30),
            inputs=options["inputs"],
            agent_repository_root=options["repository_root"],
            agent_skill_root=options["skill_root"],
            allowed_agent_acceptance=options["allowed_acceptance"],
            agent_connection=first.connection,
            failover_connections=(second.connection,),
            review_write_roots=("code.txt",),
            automatic_recovery=True,
            fleet_run_id=_CAMPAIGN,
        )
        yield _Campaign(first, second, repair, database)
        assert lock.read_bytes() == before
        assert (repo / "code.txt").read_text() == candidate


@contextmanager
def _controller(case: _Campaign, *, restart: bool = False) -> Generator[ApplicationRuntime]:
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        if not restart:
            runtime.locations.add(case.repair["agent_repository_root"])
        yield runtime
    finally:
        runtime.shutdown(wait_for_runs=True)


def _assert_switched(case: _Campaign, result: AgentRepairResult) -> None:
    journal = result.campaign_journal
    assert journal is not None and journal.intent is not None
    assert journal.intent.budget == case.repair["budget"]
    assert journal.intent.provider_routes == (
        provider_connection_digest(case.primary.connection),
        provider_connection_digest(case.alternate.connection),
    )
    original, successor, verification = journal.phases
    assert original.context.phase == successor.context.phase == "review"
    assert original.selected_step_ids == successor.selected_step_ids
    assert original.execution_digest != successor.execution_digest
    assert original.context.review_pass == successor.context.review_pass == 1
    assert verification.context.phase == "verification"
    assert all(
        phase.context.candidate_identity == journal.intent.candidate_identity
        and phase.context.scope_identity == journal.intent.scope_identity
        and phase.context.write_roots == journal.intent.write_roots
        and phase.context.limits.deadline_at == journal.intent.deadline_at
        for phase in journal.phases
    )
    failed, retried, verified = result.attempts
    assert failed.outcome.value == "ATTENTION_REQUIRED" and retried.outcome.value == "SUCCESS"
    assert isinstance(failed.run, CompletedFleetRun) and isinstance(retried.run, CompletedFleetRun)
    (first,) = failed.game_tape.repositories[0].steps
    (second,) = retried.game_tape.repositories[0].steps
    (check,) = verified.game_tape.repositories[0].steps
    (attempt,) = first.attempts
    assert first.settlement.outcome == "FAILED" and first.settlement.cleanup == "VERIFIED"
    assert (
        attempt.provider_failure is not None
        and attempt.provider_failure.kind == "transient_refusal"
    )
    assert attempt.physical_execution_id and second.attempts[0].physical_execution_id
    assert attempt.physical_execution_id != second.attempts[0].physical_execution_id
    assert check.kind == "command" and check.attempts[0].physical_execution_id
    assert check.settlement.outcome == ("SUCCESS" if result.converged else "FAILED")
    (decision,) = [
        row.fact
        for row in journal.records
        if isinstance(row.fact, AgentCampaignDecision) and row.fact.provider_switch is not None
    ]
    switch = decision.provider_switch
    assert switch is not None
    assert (switch.from_digest, switch.to_digest) == journal.intent.provider_routes
    assert switch.fleet_run_id == original.fleet_run_id == failed.run.fleet_run_id
    assert switch.operation_id == failed.operations[0].provenance.operation_id
    assert switch.physical_execution_id == attempt.physical_execution_id
    assert switch.step_id == first.step_id and switch.failure == attempt.provider_failure
    assert switch.successor_run_id == successor.fleet_run_id == retried.run.fleet_run_id
    assert (
        failed.run.finished_at + timedelta(seconds=1)
        <= switch.not_before
        <= retried.run.accepted_at
    )
    assert len(set(result.admitted_run_ids)) == 3
    first_source, next_source = case.primary.one_review(), case.alternate.one_review()
    for field in ("task", "repository", "identity", "skill"):
        assert first_source[field] == next_source[field]
    initial = first_source["context"]["campaign"]
    resumed = next_source["context"]["campaign"]
    assert (
        resumed["remaining_runs_after_admission"] == initial["remaining_runs_after_admission"] - 1
    )
    assert resumed["limits"] == initial["limits"]
    assert resumed["required_final_verification"] == list(verification.selected_step_ids)
    assert _PRIVATE not in journal.model_dump_json()


@pytest.mark.parametrize("repaired", [True, False], ids=["verified", "false-clean"])
def test_failed_review_reenters_fleet_and_requires_independent_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    with _campaign(tmp_path, monkeypatch, repaired=repaired) as case, _controller(case) as runtime:
        receipt = runtime.plans.repair(**case.repair)
        expected = (
            AgentRepairStopReason.CONVERGED
            if repaired
            else AgentRepairStopReason.VERIFICATION_FAILED
        )
        assert receipt.stop_reason == expected, receipt.message
        _assert_switched(case, receipt)


@pytest.mark.parametrize("mode", ["lost_ack", "auth", "exhausted", "cancel", "disabled"])
def test_failover_cannot_disclose_to_another_recipient_without_eligible_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    primary = mode if mode in {"lost_ack", "auth"} else "refuse"
    with (
        _campaign(tmp_path, monkeypatch, primary=primary, alternate="refuse") as case,
        _controller(case) as runtime,
    ):
        switch_committed = Event()
        waiting = Event()

        def cancellation_requested() -> bool:
            if not switch_committed.is_set():
                return False
            # Allow the first post-commit check to enter the wait. Cancel on
            # the next poll, while the named replacement is still unstarted.
            if not waiting.is_set():
                waiting.set()
                return False
            return True

        if mode == "disabled":
            del case.repair["failover_connections"]
        if mode == "cancel":
            commit = runtime.runs.commit_agent_campaign_decision

            def cancel_after_switch(decision: AgentCampaignDecision) -> AgentCampaignReadback:
                durable = commit(decision)
                if decision.provider_switch is not None:
                    switch_committed.set()
                return durable

            monkeypatch.setattr(runtime.runs, "commit_agent_campaign_decision", cancel_after_switch)
        receipt = runtime.plans.repair(**case.repair, cancel_requested=cancellation_requested)
        assert len(case.primary.calls) == 1 and not receipt.converged
        if mode == "cancel":
            assert waiting.is_set() and receipt.stop_reason is AgentRepairStopReason.CANCELLED
        else:
            assert receipt.stop_reason in {
                AgentRepairStopReason.REVIEW_INCOMPLETE,
                AgentRepairStopReason.ATTEMPTS_EXHAUSTED,
            }
        expected = {"lost_ack": "lost_acknowledgement", "auth": "authentication"}.get(
            mode, "transient_refusal"
        )
        failure = (
            receipt.attempts[0].game_tape.repositories[0].steps[0].attempts[0].provider_failure
        )
        assert failure is not None and failure.kind == expected
        if mode == "exhausted":
            assert len(receipt.admitted_run_ids) == 2 and len(case.alternate.calls) == 1
            assert receipt.attempts[-1].outcome.value == "ATTENTION_REQUIRED"
        else:
            assert receipt.admitted_run_ids == (_CAMPAIGN,)
            assert not case.alternate.calls


def test_escaped_credential_echo_cannot_enter_review_history_or_reach_a_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _campaign(tmp_path, monkeypatch, primary="echo") as case, _controller(case) as runtime:
        receipt = runtime.plans.repair(**case.repair)
        assert receipt.stop_reason == AgentRepairStopReason.REVIEW_INCOMPLETE
        assert receipt.admitted_run_ids == (_CAMPAIGN,)
        assert len(case.primary.calls) == 1 and not case.alternate.calls
        assert "synthetic-primary-secret" not in receipt.attempts[0].model_dump_json()
        assert not runtime.runs.agent_campaign(_CAMPAIGN)["reviews"]


def test_second_reviewer_refusal_cannot_replay_completed_work_on_an_alternate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _campaign(tmp_path, monkeypatch, primary="partial") as case, _controller(case) as runtime:
        receipt = runtime.plans.repair(**case.repair)
        assert receipt.stop_reason == AgentRepairStopReason.REVIEW_INCOMPLETE
        assert receipt.admitted_run_ids == (_CAMPAIGN,)
        first, second = receipt.attempts[0].game_tape.repositories[0].steps
        assert first.settlement.outcome == "SUCCESS"
        assert second.settlement.outcome == "FAILED"
        failure = second.attempts[0].provider_failure
        assert failure is not None and failure.kind == "transient_refusal"
        assert len(case.primary.calls) == 2 and not case.alternate.calls


def test_switch_cannot_spend_the_reserved_final_check_on_a_repair_that_cannot_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        _campaign(tmp_path, monkeypatch, alternate="finding", repaired=False) as case,
        _controller(case) as runtime,
    ):
        receipt = runtime.plans.repair(**case.repair)
        # Two review passes admit six Runs. Two reviews leave four, but a
        # complete fix needs adjudication, repair, regression, review and verification.
        assert receipt.stop_reason == AgentRepairStopReason.ATTEMPTS_EXHAUSTED, receipt.message
        journal = receipt.campaign_journal
        assert journal is not None and journal.intent is not None and journal.terminal_decision
        assert journal.intent.maximum_runs == 6 and journal.terminal_decision.remaining_runs == 4
        assert [p.context.phase for p in journal.phases] == ["review", "review"]
        assert [run.outcome.value for run in receipt.attempts] == ["ATTENTION_REQUIRED", "SUCCESS"]
        assert len(case.primary.calls) == len(case.alternate.calls) == 1


_CRASH_AFTER_SWITCH = """
import json, os, sys
from pathlib import Path
from oh_goon.application import ApplicationRuntime
from oh_goon.core.models.agent_providers import AgentConnection
from oh_goon.core.models.agent_repair import AgentRepairBudget

options = json.loads(sys.stdin.buffer.read())
for key in ("plan_path", "agent_repository_root", "agent_skill_root"):
    options[key] = Path(options[key])
for key in ("allowed_agent_acceptance", "review_write_roots"):
    options[key] = tuple(options[key])
options["agent_connection"] = AgentConnection.model_validate(options["agent_connection"])
options["failover_connections"] = tuple(
    AgentConnection.model_validate(item) for item in options["failover_connections"]
)
options["budget"] = AgentRepairBudget.model_validate(options["budget"])
runtime = ApplicationRuntime.build(standard_local=True)
runtime.locations.add(options["agent_repository_root"])
commit = runtime.runs.commit_agent_campaign_decision
def crash_after_commit(decision):
    retained = commit(decision)
    if decision.provider_switch is not None:
        os._exit(87)
    return retained
runtime.runs.commit_agent_campaign_decision = crash_after_commit
receipt = runtime.plans.repair(**options)
raise AssertionError(receipt.stop_reason)
"""


def test_restart_uses_only_the_committed_alternate_and_never_resends_to_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _campaign(tmp_path, monkeypatch) as case:
        arguments = {
            **case.repair,
            "agent_connection": case.primary.connection.model_dump(mode="json"),
            "failover_connections": [case.alternate.connection.model_dump(mode="json")],
            "budget": case.repair["budget"].model_dump(mode="json"),
        }
        child = subprocess.run(
            [sys.executable, "-I", "-c", _CRASH_AFTER_SWITCH],
            input=json.dumps(arguments, default=str).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=90,
            check=False,
        )
        assert child.returncode == 87, child.stderr.decode()
        journal = Journal(LocalDatabase(case.database, read_only=True))
        before = journal.read_view()
        checkpoint = before.campaign(_CAMPAIGN)
        selected = checkpoint.records[-1].fact
        assert isinstance(selected, AgentCampaignDecision) and selected.provider_switch is not None
        assert len(checkpoint.phases) == len(case.primary.calls) == 1
        assert not case.alternate.calls
        failed = before.required_run_detail(_CAMPAIGN)
        with _controller(case, restart=True) as runtime:
            observed = runtime.plans.inspect_repair_recovery(_CAMPAIGN)
            assert observed.action == "admit" and observed.next_phase == "review"
            assert observed.remaining_runs == selected.remaining_runs
            changed = case.alternate.connection.model_copy(update={"profile": "not-approved"})
            changed_options = case.repair.copy()
            changed_options["failover_connections"] = (changed,)
            with pytest.raises(FleetPlanInvalid):
                runtime.plans.repair(**changed_options)
            candidate = case.repair["agent_repository_root"] / "repo/code.txt"
            original = candidate.read_bytes()
            candidate.write_text("changed after refusal\n")
            try:
                with pytest.raises(FleetPlanInvalid):
                    runtime.plans.repair(**case.repair)
            finally:
                candidate.write_bytes(original)
            assert journal.read_view().revision == before.revision
            assert not case.alternate.calls
            receipt = runtime.plans.repair(**case.repair)
            assert receipt.converged, receipt.message
            assert receipt.admitted_run_ids[1] == selected.provider_switch.successor_run_id
            _assert_switched(case, receipt)
            duplicate = runtime.plans.repair(**case.repair)
            assert duplicate.committed_decision_id == receipt.committed_decision_id
        after = journal.read_view()
        assert after.campaign(_CAMPAIGN).records[: len(checkpoint.records)] == checkpoint.records
        assert after.required_run_detail(_CAMPAIGN).operations == failed.operations
        assert after.run_events(_CAMPAIGN).events == before.run_events(_CAMPAIGN).events
        assert len(after.run_details()) == 3
        assert len(case.primary.calls) == len(case.alternate.calls) == 1
