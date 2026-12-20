"""Freeze the original campaign's checks and recheck their live file identities."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath
from unicodedata import normalize

from oh_goon.core.agent_review_plan import agent_review_phases
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import (
    AgentGoalCheck,
    AgentGoalFile,
    AgentGoalIntent,
    AgentGoalPolicy,
    goal_check,
)
from oh_goon.core.models.agent_source import MAX_SOURCE_FILE_BYTES, FrozenAgentStepHandoff
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedFleetPlan,
    ResolvedPlanStep,
)
from oh_goon.core.models.fleet_plan_step_primitives import PlanStreamOutput, StepFailurePolicy
from oh_goon.core.path_authority import repository_relative_parts
from oh_goon.core.product_identity import stable_id
from oh_goon.integrations.agent_patch_apply import validate_write_roots
from oh_goon.services.fleet_caller_file_freshness import (
    locate_caller_file,
    read_caller_file_bytes,
    stat_caller_file,
)


def _observe_file(repository: Path, name: str) -> AgentGoalFile:
    relative = repository_relative_parts(name, label="protected goal file")
    path, _ = locate_caller_file(Path(relative), root=repository)
    before = stat_caller_file(path)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise FleetPlanInvalid("Protected goal files must be unique regular files")
    content = read_caller_file_bytes(path, expected=before, max_bytes=MAX_SOURCE_FILE_BYTES)
    current, _ = locate_caller_file(Path(relative), root=repository)
    after = stat_caller_file(current)
    if (
        not os.path.samestat(before, after)
        or before.st_ctime_ns != after.st_ctime_ns
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_mode != after.st_mode
        or after.st_nlink != 1
        or len(content) != before.st_size
        or after.st_size != before.st_size
    ):
        raise FleetPlanInvalid("Protected goal file changed during observation")
    return AgentGoalFile(
        path=name,
        sha256=hashlib.sha256(content).hexdigest(),
        mode=stat.S_IMODE(after.st_mode),
        identity_digest=stable_id("goal-file", (after.st_dev, after.st_ino)).removeprefix(
            "goal-file-"
        ),
    )


def require_goal_files(goal: AgentGoalIntent, repository: Path) -> None:
    """Revalidate only the original protected set, never learn new pass criteria."""
    for expected in goal.files:
        if _observe_file(repository, expected.path) != expected:
            raise FleetPlanInvalid("Protected goal file was changed or replaced")


def _check_path(step: ResolvedPlanStep, *, regression: bool, multiple: bool) -> str:
    if (
        not isinstance(step, ResolvedCommandStep)
        or len(step.argv) != 1
        or not step.argv[0].startswith("./")
        or "${" in step.argv[0]
    ):
        raise FleetPlanInvalid("Goal checks require one direct ./repository-script command")
    path = step.argv[0][2:]
    if not repository_relative_parts(path, label="goal check").parts:
        raise FleetPlanInvalid("Goal checks must name a repository file")
    if regression:
        policy = step.regression_failure
        if (
            policy is None
            or len(step.outputs) != 1
            or not isinstance(output := step.outputs[0], PlanStreamOutput)
            or output.name != policy.feedback
            or not output.retain
            or output.stream != "stdout"
            or not 1 <= output.max_bytes <= 2048
        ):
            raise FleetPlanInvalid(
                "Goal regression checks require declared bounded failure feedback"
            )
        if multiple and step.on_failure != StepFailurePolicy.CONTINUE:
            raise FleetPlanInvalid(
                "Multiple regression checks must continue after ordinary failures"
            )
    # Permit the original timeout and regression reporting, but no additional
    # execution capabilities, environment, alternate inputs or success codes.
    expected = ResolvedCommandStep(
        step_id=step.step_id,
        argv=step.argv,
        timeout_seconds=step.timeout_seconds,
        on_failure=step.on_failure if regression else StepFailurePolicy.STOP,
        regression_failure=step.regression_failure if regression else None,
        outputs=step.outputs if regression else (),
    )
    if step != expected:
        raise FleetPlanInvalid("Goal checks must preserve the direct command execution boundary")
    return path


def _comparison_path(name: str) -> PurePosixPath:
    return PurePosixPath(normalize("NFC", name).casefold())


def freeze_goal(
    plan: ResolvedFleetPlan,
    handoffs: dict[str, FrozenAgentStepHandoff],
    *,
    policy: AgentGoalPolicy,
    objective: str,
    write_roots: tuple[str, ...],
    repository: Path,
) -> AgentGoalIntent:
    """Bind the caller's objective and original independent checks before any campaign Run."""
    phases = agent_review_phases(plan)
    if not phases or not isinstance(objective, str) or not objective.strip() or not handoffs:
        raise FleetPlanInvalid("Milestones require a phased repair with an explicit objective")
    objective_sha256 = hashlib.sha256(objective.encode("utf-8")).hexdigest()
    steps = {step.step_id: step for step in plan.steps}
    agents = [step for step in plan.steps if isinstance(step, ResolvedAgentStep)]
    if set(handoffs) != {step.step_id for step in agents}:
        raise FleetPlanInvalid("Goal requires the exact captured Agent occurrences")
    captured = next(iter(handoffs.values())).source.repository
    for step in agents:
        handoff = handoffs[step.step_id]
        if (
            handoff.task != objective
            or step.task_sha256 != objective_sha256
            or handoff.handoff_identity != step.handoff_identity
            or handoff.source.repository.content_identity != captured.content_identity
        ):
            raise FleetPlanInvalid("Goal differs from the original Agent task or candidate")

    scripts: set[str] = set()

    def checks(phase: str) -> tuple[AgentGoalCheck, ...]:
        members = phases[phase]
        if not 1 <= len(members) <= 16:
            raise FleetPlanInvalid("Goal phases require one to sixteen checks")
        results = []
        for identifier in members:
            check = steps[identifier]
            name = _check_path(check, regression=phase == "regression", multiple=len(members) > 1)
            assert isinstance(check, ResolvedCommandStep)
            if name in scripts:
                raise FleetPlanInvalid("Goal checks require distinct scripts")
            scripts.add(name)
            results.append(goal_check(check))
        return tuple(results)

    regression = checks("regression")
    verification = checks("verification")
    roots = validate_write_roots(write_roots)
    for root in roots:
        if (repository / root).resolve() != (repository / root).absolute():
            raise FleetPlanInvalid("Goal write roots cannot use symlink aliases")
    writable = tuple(_comparison_path(root) for root in roots)
    members = {member.path: member.sha256 for member in captured.members}
    files = []
    seen: set[PurePosixPath] = set()
    for name in sorted(scripts.union(policy.protected_paths)):
        relative = _comparison_path(name)
        if name not in members or relative in seen:
            raise FleetPlanInvalid("Goal files must be distinct members of the captured source")
        if any(relative.is_relative_to(root) or root.is_relative_to(relative) for root in writable):
            raise FleetPlanInvalid("Goal files must be disjoint from every repair write root")
        seen.add(relative)
        observed = _observe_file(repository, name)
        if observed.sha256 != members[name]:
            raise FleetPlanInvalid("Protected goal file differs from the original capture")
        if name in scripts and (
            not observed.mode & 0o111 or not os.access(repository / name, os.X_OK)
        ):
            raise FleetPlanInvalid("Goal scripts must be executable")
        files.append(observed)
    return AgentGoalIntent(
        policy=policy,
        objective_sha256=objective_sha256,
        files=tuple(files),
        regression=regression,
        verification=verification,
        review_step_ids=phases["review"],
        adjudicate_step_ids=phases["adjudicate"],
        repair_step_ids=phases["repair"],
    )
