from __future__ import annotations

from types import SimpleNamespace

import pytest

import oh_goon.integrations.fleet_plans as fleet_plans_module
from oh_goon.core.errors import WorkspaceFenceUnproven
from oh_goon.integrations.fleet_plans import FleetPlanRunner


def _runner_with_stubs(monkeypatch, execution):
    runner = FleetPlanRunner.__new__(FleetPlanRunner)
    runner._steps = SimpleNamespace(execute_direct_run=lambda *a, **k: execution)
    runner._output_observer = lambda request: None
    runner._lifecycle_observer = lambda request: None
    runner._agent_delivery_for = lambda target, repo_id: None
    captured = {}

    def fake_operation_execution(request, outcome, *, after, candidate_receipt=None):
        captured["outcome"] = outcome
        captured["after"] = after
        return SimpleNamespace(report=SimpleNamespace(steps=outcome.steps))

    runner._operation_execution = fake_operation_execution
    return runner, captured


def _request():
    target = SimpleNamespace(
        candidate_workspace=SimpleNamespace(),
        plan=SimpleNamespace(plan_id="plan-1", steps=(), execution=None),
        agent_repair=None,
        agent_deliveries=None,
    )
    attempt = SimpleNamespace(
        target=target,
        fleet_run_id="fleet-1",
        repository=SimpleNamespace(subject_id="repo-1"),
        repository_baseline=SimpleNamespace(),
    )
    return SimpleNamespace(
        attempt=attempt,
        admitted_run=None,
        cancel_requested=lambda: True,
        repository_admission=None,
        termination_requested=None,
        agent_notes_for_step=None,
    )


def test_candidate_settle_failure_preserves_completed_execution(monkeypatch):
    monkeypatch.setattr(
        fleet_plans_module,
        "FleetPlanResult",
        lambda *, plan_id, steps: SimpleNamespace(plan_id=plan_id, steps=steps),
    )
    step = SimpleNamespace(step_id="single-source.agent", status="PASSED")
    execution = SimpleNamespace(steps=(step,))
    runner, captured = _runner_with_stubs(monkeypatch, execution)

    candidate = SimpleNamespace(
        path="candidate",
        materialization=None,
        workspace_directory_fd=None,
        require_current=lambda: None,
        verifier=None,
        mark_writer_started=lambda: None,
        observe_subject=lambda: SimpleNamespace(state_id="after"),
        settle=lambda result: (_ for _ in ()).throw(
            WorkspaceFenceUnproven("Candidate Step cleanup is unavailable")
        ),
    )

    with pytest.raises(WorkspaceFenceUnproven) as raised:
        runner._run_candidate(candidate, _request())

    partial = raised.value.__dict__.get("partial_operation_execution")
    assert partial is not None
    assert captured["outcome"] is execution
    assert partial.report.steps == (step,)


def test_candidate_observation_failure_falls_back_to_baseline(monkeypatch):
    monkeypatch.setattr(
        fleet_plans_module,
        "FleetPlanResult",
        lambda *, plan_id, steps: SimpleNamespace(plan_id=plan_id, steps=steps),
    )
    step = SimpleNamespace(step_id="single-source.agent", status="PASSED")
    execution = SimpleNamespace(steps=(step,))
    runner, captured = _runner_with_stubs(monkeypatch, execution)

    def fail_observe():
        raise RuntimeError("candidate unsettled")

    candidate = SimpleNamespace(
        path="candidate",
        materialization=None,
        workspace_directory_fd=None,
        require_current=lambda: None,
        verifier=None,
        mark_writer_started=lambda: None,
        observe_subject=fail_observe,
        settle=lambda result: (_ for _ in ()).throw(
            WorkspaceFenceUnproven("Candidate Step cleanup is unavailable")
        ),
    )

    request = _request()
    with pytest.raises(WorkspaceFenceUnproven) as raised:
        runner._run_candidate(candidate, request)

    assert raised.value.__dict__.get("partial_operation_execution") is not None
    assert captured["after"] is request.attempt.repository_baseline
