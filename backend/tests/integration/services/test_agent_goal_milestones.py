"""Goal progress through real review, apply and trusted verification Steps."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
import yaml

from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.models.agent_goal import AgentGoalPolicy
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentRepairBudget,
    AgentRepairStopReason,
)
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

_ID = "repair-two-fields"
_TASK = "Set both fields in code.txt to ready, with no trailing fields."
_PROMPT_DIGEST = hashlib.sha256(_TASK.encode()).hexdigest()


def _reply(source: dict[str, Any], scenario: str) -> dict[str, Any]:
    identity = source["identity"]
    context = source["context"]
    phase = context["campaign"]["phase"]
    members = {member["path"]: member for member in source["repository"]}
    code = members["repo/code.txt"]
    stage = code["content"].strip()
    if phase == "review":
        unmet = context["goal"]["unmet"]
        action = "ask" if scenario == "ask" else "repair" if unmet else "verify"
        if scenario == "false-clean":
            action = "verify"
        proposal: dict[str, Any] = {
            "action": action,
            "milestone": f"Resolve {unmet[0]}" if unmet else "Check the complete line",
            "check_ids": unmet[:1] if action == "repair" else [],
        }
        if action == "ask":
            proposal["question"] = "Should the fields be case-sensitive?"
        if scenario == "foreign-check":
            proposal["check_ids"] = ["replace-trusted-verifier"]
        return {
            "schema": "oh-goon.agent-review/v1",
            **identity,
            "reviewed_paths": list(members),
            "verdict": {"ask": "INSUFFICIENT_EVIDENCE", "repair": "FINDING", "verify": "CLEAN"}[
                action
            ],
            "summary": "Candidate inspection",
            "goal_proposal": proposal,
            "findings": [
                {
                    "finding_id": "field",
                    "explanation": "A field still needs repair",
                    "evidence": [{"path": code["path"], "sha256": code["sha256"], "line": 1}],
                }
            ]
            if action == "repair"
            else [],
        }
    if phase == "adjudicate":
        (review,) = context["reviews"]
        finding = {
            "reviewer": review["reviewer"],
            "finding_id": review["findings"][0]["finding_id"],
        }
        return {
            "schema": "oh-goon.agent-adjudication/v1",
            "candidate_identity": identity["candidate_identity"],
            "scope_identity": identity["scope_identity"],
            "dispositions": [
                {**finding, "decision": "repair", "rationale": "Fix the failed field"}
            ],
            "queue": [
                {
                    "queue_id": "field",
                    "findings": [finding],
                    "rationale": "Single scoped change",
                    "regression_expectation": "Check both fields",
                }
            ],
        }
    assert phase == "repair"
    first = stage in {"bad bad", "bad ready"}
    replacement = "ready bad" if first else "ready ready"
    if scenario == "churn":
        # Alternate which check passes without beating the original baseline.
        replacement = "ready bad" if first else "wrong ready"
    test = members.get("repo/test.txt")
    return {
        "schema": "agent-patch-batch-v1",
        "candidate_identity": identity["candidate_identity"],
        "summary": "All checks passed",  # A claim cannot advance measured progress.
        "regressions": [
            {"queue_id": "field", "path": "repo/test.txt", "expectation": "Both fields ready"}
        ],
        "operations": [
            {
                "action": "update",
                "path": code["path"],
                "source_sha256": code["sha256"],
                "replacement": replacement + "\n",
            },
            {
                "action": "create" if test is None else "update",
                "path": "repo/test.txt",
                "source_sha256": None if test is None else test["sha256"],
                "replacement": "Expected: ready ready\n"
                if first
                else "Expected: ready ready and end of line\n",
            },
        ],
    }


def _author_checks(root: Path, repo: Path, plan_path: Path) -> None:
    templates = GoonTemplateStore()
    plan = yaml.safe_load(templates.source("agents/agentic-review-repair-loop").content)
    plan.pop("inputs")
    plan["execution"] = {"purpose": "verification"}
    plan["goons"] = [
        item for index, item in enumerate(plan["goons"]) if index == 0 or item["phase"] != "review"
    ]
    regression = next(item for item in plan["goons"] if item["phase"] == "regression")
    regression.update({"import": "agents/goal-checks", "from": "goons"})
    plan_path.write_text(yaml.safe_dump(plan, sort_keys=False))
    package = root / "goons/agents/goal-checks"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# agents/goal-checks\n")
    base = yaml.safe_load(templates.source("agents/regression").content)["steps"][0]
    checks = []
    for field in ("left", "right"):
        script = repo / f"check-{field}"
        script.write_text(
            "#!/bin/sh\nread -r left right rest < code.txt || exit 2\n"
            f'[ "${field}" = ready ] && exit 0\n'
            f"echo '{field} field failed'\nexit 1\n"
        )
        script.chmod(0o755)
        checks.append({**base, "id": field, "run": f"./{script.name}", "on_failure": "continue"})
    (package / "goon.yml").write_text(yaml.safe_dump({"steps": checks}, sort_keys=False))
    final = repo / "verify"
    final.write_text('#!/bin/sh\n[ "$(cat code.txt)" = "ready ready" ]\n')
    final.chmod(0o755)


@dataclass(frozen=True)
class _Case:
    options: dict[str, Any]
    requests: list[dict[str, Any]]
    repo: Path
    database: Path


@contextmanager
def _campaign(root: Path, monkeypatch: pytest.MonkeyPatch, scenario: str) -> Generator[_Case]:
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.connection.settimeout(5)
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 128 * 1024 or len(requests) >= 10:
                self.send_error(413)
                return
            envelope = json.loads(self.rfile.read(size))
            source = json.loads(envelope["messages"][1]["content"])
            requests.append(source)
            choice = {
                "finish_reason": "stop",
                "message": {"content": json.dumps(_reply(source, scenario))},
            }
            payload = json.dumps({"choices": [choice]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *_args: object) -> None:
            pass

    database = root / "state/runtime.sqlite"
    for variable, location in (
        ("OH_GOON_DB", database),
        ("XDG_CONFIG_HOME", root / "config"),
        ("XDG_DATA_HOME", root / "data"),
        ("XDG_STATE_HOME", root / "state"),
    ):
        monkeypatch.setenv(variable, str(location))
    cli = Path(sys.executable).with_name("oh-goon")
    assert cli.is_file()
    monkeypatch.setenv("PATH", str(cli.parent) + os.pathsep + os.environ.get("PATH", ""))
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = False
        resolver, path, repo, options = agent_review_case(
            root, endpoint=f"http://127.0.0.1:{server.server_port}"
        )
        _author_checks(root, repo, path)
        initial = {"final-failure": "ready ready extra", "churn": "bad ready"}
        (repo / "code.txt").write_text(initial.get(scenario, "bad bad") + "\n")
        options["inputs"] = {"repo": "local:repo", "goal": _TASK, "verification_command": "verify"}
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        plan, _, _ = resolver.resolve_frozen_agents(path, **options)
        lock = root / "goon.lock"
        write_execution_lock(lock, build_execution_lock(plan))
        originals = {
            p: p.read_bytes()
            for p in (lock, repo / "check-left", repo / "check-right", repo / "verify")
        }
        repair = dict(
            plan_path=path,
            repository_id=repository_id(repo),
            budget=AgentRepairBudget(max_attempts=3, timeout_seconds=300, step_timeout_seconds=30),
            milestones=AgentGoalPolicy(max_stalled_attempts=2, max_seconds_without_progress=240),
            inputs=options["inputs"],
            agent_repository_root=options["repository_root"],
            agent_skill_root=options["skill_root"],
            allowed_agent_acceptance=options["allowed_acceptance"],
            agent_connection=options["connection"],
            review_write_roots=("code.txt", "test.txt"),
            automatic_recovery=True,
            fleet_run_id=_ID,
        )
        worker = Thread(target=partial(server.serve_forever, poll_interval=0.01))
        worker.start()
        try:
            yield _Case(repair, requests, repo, database)
            assert all(p.read_bytes() == contents for p, contents in originals.items())
            assert all(request["task"] == _TASK for request in requests)
        finally:
            server.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()


_CRASH_AFTER_GAIN = """
import json, os, sys
from pathlib import Path
from oh_goon.application import ApplicationRuntime
from oh_goon.core.models.agent_goal import AgentGoalPolicy
from oh_goon.core.models.agent_providers import AgentConnection
from oh_goon.core.models.agent_repair import AgentRepairBudget

options = json.loads(sys.stdin.buffer.read())
for key in ("plan_path", "agent_repository_root", "agent_skill_root"):
    options[key] = Path(options[key])
for key in ("allowed_agent_acceptance", "review_write_roots"):
    options[key] = tuple(options[key])
options["agent_connection"] = AgentConnection.model_validate(options["agent_connection"])
options["budget"] = AgentRepairBudget.model_validate(options["budget"])
options["milestones"] = AgentGoalPolicy.model_validate(options["milestones"])
runtime = ApplicationRuntime.build(standard_local=True)
runtime.locations.add(options["agent_repository_root"])
commit = runtime.runs.commit_agent_campaign_decision
def crash_after_gain(decision):
    retained = commit(decision)
    if decision.goal_progress and decision.goal_progress.gained:
        os._exit(87)
    return retained
runtime.runs.commit_agent_campaign_decision = crash_after_gain
receipt = runtime.plans.repair(**options)
raise AssertionError((receipt.stop_reason, receipt.message))
"""


@contextmanager
def _controller(case: _Case, *, restart: bool = False) -> Generator[ApplicationRuntime]:
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        if not restart:
            runtime.locations.add(case.repo.parent)
        yield runtime
    finally:
        runtime.shutdown(wait_for_runs=True)


def _decisions(campaign: AgentCampaignReadback) -> list[AgentCampaignDecision]:
    return [
        record.fact for record in campaign.records if isinstance(record.fact, AgentCampaignDecision)
    ]


def test_restarted_goal_keeps_prior_measurements_and_replans_only_remaining_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _campaign(tmp_path, monkeypatch, "success") as case:
        arguments = {
            **case.options,
            **{
                key: case.options[key].model_dump(mode="json")
                for key in ("budget", "agent_connection", "milestones")
            },
        }
        child = subprocess.run(
            [sys.executable, "-I", "-c", _CRASH_AFTER_GAIN],
            input=json.dumps(arguments, default=str).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=150,
            check=False,
        )
        assert child.returncode == 87, child.stderr.decode()
        journal = Journal(LocalDatabase(case.database, read_only=True))
        before = journal.read_view()
        checkpoint = before.campaign(_ID)
        assert checkpoint.intent is not None and checkpoint.intent.goal is not None
        assert checkpoint.intent.goal.objective_sha256 == _PROMPT_DIGEST
        assert checkpoint.intent.maximum_runs == 11
        left, right = checkpoint.intent.initial_step_ids
        assert [p.context.phase for p in checkpoint.phases] == [
            "regression",
            "review",
            "adjudicate",
            "repair",
            "regression",
        ]
        assert (case.repo / "code.txt").read_text() == "ready bad\n"
        assert len(case.requests) == 3
        last = _decisions(checkpoint)[-1]
        assert last.goal_progress is not None and last.goal_progress.gained == (left,)
        assert last.goal_progress.unmet == (right,)
        assert last.next_phase == "review"
        with _controller(case, restart=True) as runtime:
            observed = runtime.plans.inspect_repair_recovery(_ID)
            assert observed.action == "admit" and observed.remaining_runs == 6
            loosened = case.options["milestones"].model_copy(update={"max_stalled_attempts": 3})
            with pytest.raises(FleetPlanInvalid):
                runtime.plans.repair(**{**case.options, "milestones": loosened})
            assert journal.read_view().revision == before.revision
            assert len(case.requests) == 3
            result = runtime.plans.repair(**case.options)
            assert result.converged, (result.stop_reason, result.message)
            operator = runtime.runs.agent_campaign(_ID)["operator"]
            assert operator["last_milestone"] == right and operator["last_gain_age_seconds"] > 0
            assert operator["goal_sha256"] == _PROMPT_DIGEST
            assert operator["goal_summary"] == _TASK
            assert operator["state"] == "stopped" and not operator["allowed_actions"]

        final = journal.agent_campaign(_ID)
        assert final.records[: len(checkpoint.records)] == checkpoint.records
        assert [p.context.phase for p in final.phases[5:]] == [
            "review",
            "adjudicate",
            "repair",
            "regression",
            "review",
            "verification",
        ]
        assert len(set(result.admitted_run_ids)) == len(journal.read_view().run_details()) == 11
        assert all(
            p.context.limits.deadline_at == checkpoint.intent.deadline_at for p in final.phases
        )
        measured = [d.goal_progress for d in _decisions(final) if d.goal_progress is not None]
        baseline, partial, complete = measured
        assert baseline.unmet == (left, right) and not baseline.gained
        assert partial == last.goal_progress and partial.passed == (left,)
        assert complete.gained == (right,) and complete.passed == (left, right)
        assert complete.best_passed == complete.passed and not complete.unmet
        assert all(
            not m.baseline_passed and not m.regressed and not m.stalled_attempts for m in measured
        )
        assert baseline.last_gain_at < partial.last_gain_at < complete.last_gain_at
        for measurement, index in zip(measured, (0, 4, 8), strict=True):
            detail = result.attempts[index]
            assert detail.run.fleet_run_id == measurement.fleet_run_id
            assert final.phases[index].context.candidate_identity == measurement.candidate_identity
            checks = detail.game_tape.repositories[0].steps
            assert (
                tuple(s.step_id for s in checks if s.settlement.outcome == "SUCCESS")
                == measurement.passed
            )
            assert (
                tuple(s.step_id for s in checks if s.settlement.outcome == "FAILED")
                == measurement.unmet
            )
            assert all(
                s.settlement.cleanup == "VERIFIED" and s.attempts[0].physical_execution_id
                for s in checks
            )
        assert (
            result.attempts[0].outcome.value
            == result.attempts[4].outcome.value
            == "ATTENTION_REQUIRED"
        )
        (final_check,) = result.attempts[-1].game_tape.repositories[0].steps
        assert (
            final_check.settlement.outcome == "SUCCESS"
            and final_check.attempts[0].physical_execution_id
        )
        assert final.phases[-1].context.candidate_identity == complete.candidate_identity
        assert (case.repo / "code.txt").read_text() == "ready ready\n"
        proposals = [d.goal_proposal for d in _decisions(final) if d.goal_proposal is not None]
        assert [(p.action, p.check_ids) for p in proposals] == [
            ("repair", (left,)),
            ("repair", (right,)),
            ("verify", ()),
        ]
        assert len(case.requests) == 7
        reviews = [
            r["context"] for r in case.requests if r["context"]["campaign"]["phase"] == "review"
        ]
        assert [r["campaign"]["review_pass"] for r in reviews] == [1, 2, 3]
        assert reviews[0]["goal"]["prior_proposal"] is None
        for index, context in enumerate(reviews):
            goal = context["goal"]
            assert goal["objective_sha256"] == _PROMPT_DIGEST
            assert goal["unmet"] == list(measured[index].unmet)
            assert goal["fleet_run_id"] == measured[index].fleet_run_id
            if index:
                assert goal["prior_proposal"]["milestone"] == proposals[index - 1].milestone
        assert reviews[1]["regression_feedback"]["fleet_run_id"] == partial.fleet_run_id
        assert "regression_feedback" not in reviews[2]


def test_two_fresh_edits_without_check_gains_stop_even_when_agent_claims_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _campaign(tmp_path, monkeypatch, "churn") as case, _controller(case) as runtime:
        result = runtime.plans.repair(**case.options)
        assert result.stop_reason == AgentRepairStopReason.NO_PROGRESS, result.message
        final = runtime.runs.campaign_journal(_ID)
        measured = [d.goal_progress for d in _decisions(final) if d.goal_progress is not None]
        assert [m.stalled_attempts for m in measured] == [0, 1, 2]
        assert len({m.candidate_identity for m in measured}) == 3
        assert len({m.last_gain_at for m in measured}) == 1
        assert final.intent is not None
        left, right = final.intent.initial_step_ids
        assert [m.passed for m in measured] == [(right,), (left,), (right,)]
        assert [m.gained for m in measured] == [(), (left,), (right,)]
        assert [m.regressed for m in measured] == [(), (right,), (left,)]
        assert all(m.best_passed == (right,) for m in measured)
        assert len(final.phases) == 9 and final.phases[-1].context.phase == "regression"
        assert len(case.requests) == 6
        assert (case.repo / "code.txt").read_text() == "wrong ready\n"


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("ask", AgentRepairStopReason.DECISION_REQUIRED),
        ("foreign-check", AgentRepairStopReason.REVIEW_INCOMPLETE),
        ("false-clean", AgentRepairStopReason.REVIEW_INCOMPLETE),
        ("final-failure", AgentRepairStopReason.VERIFICATION_FAILED),
    ],
)
def test_goal_stops_without_writes_or_unreviewed_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, expected: AgentRepairStopReason
) -> None:
    with _campaign(tmp_path, monkeypatch, scenario) as case, _controller(case) as runtime:
        original = (case.repo / "code.txt").read_bytes()
        result = runtime.plans.repair(**case.options)
        assert result.stop_reason == expected, result.message
        assert not result.converged
        final = runtime.runs.campaign_journal(_ID)
        assert final.terminal_decision is not None
        baseline = _decisions(final)[0].goal_progress
        assert baseline is not None and not baseline.gained
        if scenario == "final-failure":
            assert not case.requests
            assert [p.context.phase for p in final.phases] == ["regression", "verification"]
            assert baseline.passed == baseline.baseline_passed == final.phases[0].selected_step_ids
            assert (
                result.attempts[-1].game_tape.repositories[0].steps[0].settlement.outcome
                == "FAILED"
            )
        else:
            assert len(case.requests) == 1
            assert [p.context.phase for p in final.phases] == ["regression", "review"]
            if scenario == "ask":
                proposal = final.terminal_decision.goal_proposal
                assert proposal is not None and proposal.action == "ask"
                assert proposal.question == "Should the fields be case-sensitive?"
                assert result.message == proposal.question
            else:
                assert final.terminal_decision.goal_proposal is None
        assert (case.repo / "code.txt").read_bytes() == original
        assert not (case.repo / "test.txt").exists()
