"""Milestone checks are frozen independently of the files a proposal may change."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from oh_goon.core.agent_review_plan import agent_review_phases
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import (
    AgentGoalIntent,
    AgentGoalPolicy,
    AgentGoalProposal,
    goal_check,
)
from oh_goon.core.models.agent_review import review_output_schema
from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
from oh_goon.core.models.fleet_plan import ResolvedCommandStep, ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_step_contract import PlanStepCapabilities
from oh_goon.core.models.fleet_plan_step_primitives import StepFailurePolicy
from oh_goon.services.fleet_plan_goal import freeze_goal, require_goal_files
from tests.factories.agent_review import agent_review_case

_OBJECTIVE = "Repair the π calculation and verify the full suite."
_POLICY = AgentGoalPolicy(
    max_stalled_attempts=2,
    max_seconds_without_progress=60,
    protected_paths=("ci/expected",),
)


@dataclass(frozen=True)
class _Case:
    plan: ResolvedFleetPlan
    handoffs: dict[str, FrozenAgentStepHandoff]
    repo: Path

    def freeze(
        self, *, policy: AgentGoalPolicy = _POLICY, roots: tuple[str, ...] = ("code.txt",)
    ) -> AgentGoalIntent:
        return freeze_goal(
            self.plan,
            self.handoffs,
            policy=policy,
            objective=_OBJECTIVE,
            write_roots=roots,
            repository=self.repo,
        )


@pytest.fixture
def case(tmp_path: Path) -> _Case:
    resolver, path, repo, options = agent_review_case(tmp_path)
    (repo / "ci").mkdir()
    (repo / "ci/expected").write_text("repaired\n")
    (repo / "ci/verify").write_text("#!/bin/sh\ncmp code.txt ci/expected\n")
    (repo / "ci/verify").chmod(0o755)
    (repo / "check-2").write_text("#!/bin/sh\nexit 1\n")
    (repo / "check-2").chmod(0o755)
    options["inputs"].update(goal=_OBJECTIVE, verification_command="ci/verify")
    plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    return _Case(plan, handoffs, repo)


def test_frozen_goal_retains_original_check_identity_without_task_or_script_body(
    case: _Case,
) -> None:
    goal = case.freeze()
    assert goal.objective_sha256 == hashlib.sha256(_OBJECTIVE.encode()).hexdigest()
    assert _OBJECTIVE not in goal.model_dump_json() and "#!/bin/sh" not in goal.model_dump_json()
    assert {file.path for file in goal.files} == {"check", "ci/verify", "ci/expected"}
    for file in goal.files:
        assert file.sha256 == hashlib.sha256((case.repo / file.path).read_bytes()).hexdigest()
    phases = agent_review_phases(case.plan)
    assert goal.review_step_ids == phases["review"]
    assert goal.adjudicate_step_ids == phases["adjudicate"]
    assert goal.repair_step_ids == phases["repair"]
    for phase, checks in (("regression", goal.regression), ("verification", goal.verification)):
        assert checks == tuple(
            goal_check(step)
            for step in case.plan.steps
            if isinstance(step, ResolvedCommandStep) and step.step_id in phases[phase]
        )
    (case.repo / "code.txt").write_text("repaired\n")
    require_goal_files(AgentGoalIntent.model_validate_json(goal.model_dump_json()), case.repo)


@pytest.mark.parametrize(
    "extra",
    [
        {"action": "execute"},
        {"argv": ["./unapproved"]},
        {"write_roots": ["ci"]},
        {"check_ids": ["one", "one"]},
        {"check_ids": []},
        {"action": "ask", "check_ids": []},
        {"action": "verify"},
        {"milestone": "   "},
    ],
)
def test_milestone_cannot_replace_verifier_or_issue_permissions(extra: dict[str, object]) -> None:
    proposal = AgentGoalProposal(action="repair", milestone="Repair one check", check_ids=("one",))
    with pytest.raises(ValidationError):
        AgentGoalProposal.model_validate({**proposal.model_dump(), **extra})


def test_only_the_designated_native_review_uses_the_milestone_schema(case: _Case) -> None:
    first = case.freeze().review_step_ids[0]
    original = review_output_schema(case.handoffs[first], first)
    planner = review_output_schema(case.handoffs[first], first, planner=True)
    assert "goal_proposal" not in original["properties"]
    assert "goal_proposal" in planner["required"]
    proposal = planner["$defs"]["AgentGoalProposal"]
    assert proposal["additionalProperties"] is False
    assert set(proposal["required"]) == {"milestone", "action", "question", "check_ids"}


@pytest.mark.parametrize(
    "root", ["check", "ci", "CI/verify", "ci/expected", "ci/expected/subpath", "ci/../check"]
)
def test_writable_roots_never_cover_a_check_or_protected_file(case: _Case, root: str) -> None:
    with pytest.raises(FleetPlanInvalid):
        case.freeze(roots=(root,))


def test_only_the_original_objective_and_captured_files_can_be_selected(case: _Case) -> None:
    last = next(reversed(case.handoffs))
    changed = replace(case.handoffs[last], task="A different task")
    with pytest.raises(FleetPlanInvalid):
        replace(case, handoffs={**case.handoffs, last: changed}).freeze()
    (case.repo / "new-file").write_text("uncaptured")
    with pytest.raises(FleetPlanInvalid):
        case.freeze(policy=_POLICY.model_copy(update={"protected_paths": ("new-file",)}))
    (case.repo / "ci/verify").chmod(0o644)
    with pytest.raises(FleetPlanInvalid):
        case.freeze()
    (case.repo / "ci/verify").chmod(0o755)
    (case.repo / "ci/expected").write_text("weakened")
    with pytest.raises(FleetPlanInvalid):
        case.freeze()


@pytest.mark.parametrize(
    "change",
    ["bytes", "mode", "replace", "link", "symlink", "parent-symlink", "directory", "missing"],
)
def test_goal_freshness_refuses_replaced_or_changed_files(case: _Case, change: str) -> None:
    goal = case.freeze()
    path = case.repo / "ci/verify"
    if change == "bytes":
        path.write_text("#!/bin/sh\nexit 0\n")
    elif change == "mode":
        path.chmod(0o700)
    elif change == "replace":
        other = path.with_suffix(".new")
        other.write_bytes(path.read_bytes())
        other.chmod(0o755)
        other.replace(path)
    elif change == "link":
        os.link(path, case.repo / "alias")
    elif change == "symlink":
        original = path.rename(path.with_suffix(".old"))
        path.symlink_to(original)
    elif change == "parent-symlink":
        original = path.parent.rename(case.repo / "previous")
        path.parent.symlink_to(original, target_is_directory=True)
    else:
        path.unlink()
        if change == "directory":
            path.mkdir()
    with pytest.raises(FleetPlanInvalid):
        require_goal_files(goal, case.repo)


@pytest.mark.parametrize(
    "change",
    [
        {"argv": ("sh", "./check")},
        {"argv": ("./check", "--accept")},
        {"argv": ("./ci/../check",)},
        {"argv": ("./ci/verify",)},
        {"success_codes": (0, 3)},
        {"working_directory": "ci"},
        {"capabilities": PlanStepCapabilities(tools=("git",))},
        {"regression_failure": None},
        {"outputs": ()},
    ],
)
def test_check_must_remain_a_direct_bounded_verifier(
    case: _Case, change: dict[str, object]
) -> None:
    (regression,) = agent_review_phases(case.plan)["regression"]
    steps = tuple(
        step.model_copy(update=change) if step.step_id == regression else step
        for step in case.plan.steps
    )
    with pytest.raises(FleetPlanInvalid):
        replace(case, plan=case.plan.model_copy(update={"steps": steps})).freeze()


def test_multiple_checks_must_observe_all_regressions(case: _Case) -> None:
    (regression,) = agent_review_phases(case.plan)["regression"]
    before, first, final = case.plan.steps[:-2], case.plan.steps[-2], case.plan.steps[-1]
    assert first.step_id == regression and isinstance(first, ResolvedCommandStep)
    second = first.model_copy(
        update={
            "step_id": "second",
            "argv": ("./check-2",),
            "on_failure": StepFailurePolicy.CONTINUE,
        }
    )
    imports = tuple(
        edge.model_copy(update={"step_ids": (regression, second.step_id)})
        if edge.phase == "regression"
        else edge
        for edge in case.plan.imports
    )
    plan = case.plan.model_copy(
        update={"imports": imports, "steps": (*before, first, second, final)}
    )
    with pytest.raises(FleetPlanInvalid):
        replace(case, plan=plan).freeze()
    continuing = first.model_copy(update={"on_failure": StepFailurePolicy.CONTINUE})
    accepted = plan.model_copy(update={"steps": (*before, continuing, second, final)})
    assert replace(case, plan=accepted).freeze().regression == (
        goal_check(continuing),
        goal_check(second),
    )
