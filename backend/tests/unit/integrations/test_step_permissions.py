"""Step-local tool and synthetic input access in a two-occurrence strict Plan."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from oh_goon.core.errors import ExecutionAuthorityDivergence, FleetPlanInvalid
from oh_goon.core.models.fleet_plan import ResolvedCommandStep
from oh_goon.core.models.fleet_plan_step_contract import PlanStepCapabilities
from oh_goon.core.models.fleet_plan_values import HostEnvironmentPart, ResolvedEnvironmentBinding
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.engine.command import run_command
from oh_goon.integrations._fleet_plan_sandbox_launch import sandbox_process_launch
from oh_goon.integrations.fleet_plan_atomic_runtime_authority import bind_atomic_runtime_authority
from oh_goon.integrations.fleet_plan_bind_source_custody import (
    OriginalBindSourceLease,
    require_bubblewrap_fd_binding,
)
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import (
    BubblewrapProcessIsolation,
    _require_original_native_fd_handoff,
)
from oh_goon.integrations.fleet_plan_environment import strict_plan_environment
from oh_goon.integrations.fleet_plan_process_isolation import IsolatedProcessRequest
from oh_goon.integrations.fleet_plan_runtime_authority import reconcile_runtime_authority
from tests.factories.cicd_repository import seed_cicd_repository
from tests.factories.fleet_plan_executor import prepare_physical_test_run, strict_test_plan


def _input(name: str) -> ResolvedEnvironmentBinding:
    return ResolvedEnvironmentBinding(name=name, parts=(HostEnvironmentPart(name=name),))


def _step(shell: str, tool: str, variable: str, script: str) -> ResolvedCommandStep:
    return ResolvedCommandStep(
        step_id=tool,
        timeout_seconds=10,
        argv=(shell, "-c", script),
        capabilities=PlanStepCapabilities(tools=(tool,)),
        environment=(_input(variable),),
    )


@pytest.fixture
def siblings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[IsolatedProcessRequest, ...]]:
    root = tmp_path / "source"
    seed_cicd_repository(root)
    monkeypatch.setenv("STEP_LEFT", "synthetic-left")
    monkeypatch.setenv("STEP_RIGHT", "synthetic-right")
    # Each child uses its own tool and returns a digest only. The runtime root
    # can contain empty mount targets. Check execute permission on each one.
    left = _step(
        "bash",
        "printenv",
        "STEP_LEFT",
        "test ! -x /toolchain/bin/awk && test ! -x /toolchain/bin/sh && "
        "test ! -x /bin/sh && test ! -v STEP_RIGHT && printenv STEP_LEFT | sha256sum",
    )
    right = _step(
        "sh",
        "awk",
        "STEP_RIGHT",
        "test ! -x /toolchain/bin/printenv && test ! -x /toolchain/bin/bash && "
        """awk 'BEGIN {if ("STEP_LEFT" in ENVIRON) exit 1; print ENVIRON["STEP_RIGHT"]}' """
        "| sha256sum",
    )
    with prepare_physical_test_run(
        RepositoryIdentity.model_validate({"path": root}), strict_test_plan(left, right)
    ) as run:
        # Only the originally captured values can satisfy the subprocess checks.
        monkeypatch.setenv("STEP_LEFT", "late-left")
        monkeypatch.setenv("STEP_RIGHT", "late-right")
        requests = []
        for step in (left, right):
            attempt = run.create_attempt(step, 1)
            paths = attempt.paths
            env = strict_plan_environment(
                step.environment,
                home=paths.home,
                tmp=paths.tmp,
                cache=paths.cache,
                config=paths.config,
                host_environment=attempt.host_environment,
            )
            requests.append(
                IsolatedProcessRequest(
                    attempt=attempt,
                    argv=step.argv,
                    cwd=paths.workspace,
                    env=env,
                    step_id=step.step_id,
                )
            )
        yield tuple(requests)


def test_runtime_rejects_tools_and_inputs_frozen_for_the_other_step(
    siblings: tuple[IsolatedProcessRequest, ...],
) -> None:
    left, right = siblings
    assert left.env["STEP_LEFT"] == "synthetic-left"
    assert right.env["STEP_RIGHT"] == "synthetic-right"
    for request, own, other, denied_input in (
        (left, "printenv", "awk", "STEP_RIGHT"),
        (right, "awk", "printenv", "STEP_LEFT"),
    ):
        assert denied_input not in request.env
        own_receipt = reconcile_runtime_authority(replace(request, argv=(own,)))
        assert own_receipt.executable_path == f"/toolchain/bin/{own}"
        binding = next(item for item in request.attempt.host_tools if item.name == own)
        assert own_receipt.executable_identity == binding.execution_sha256
        with pytest.raises(ExecutionAuthorityDivergence, match="undeclared host executable"):
            reconcile_runtime_authority(replace(request, argv=(f"/toolchain/bin/{other}",)))
        with pytest.raises(FleetPlanInvalid, match="missing host environment value"):
            strict_plan_environment(
                (_input(denied_input),), host_environment=request.attempt.host_environment
            )


@pytest.mark.certification
@pytest.mark.process
@pytest.mark.no_resume
def test_step_permissions_in_bubblewrap(
    siblings: tuple[IsolatedProcessRequest, ...],
) -> None:
    """Qualify the prepared mount/exec boundary only, excluding cgroup and LACE."""
    executable = shutil.which("bwrap")
    if executable is None:
        pytest.skip("Linux Bubblewrap is required for the native Step profile")
    require_bubblewrap_fd_binding(executable)
    backend = BubblewrapProcessIsolation(executable)
    for request, value in zip(siblings, (b"synthetic-left\n", b"synthetic-right\n"), strict=True):
        launch = sandbox_process_launch(request)
        with (
            OriginalBindSourceLease.pin_prepared(request) as mounts,
            bind_atomic_runtime_authority(request, launch) as atomic,
        ):
            argv, env = backend._command(
                request,
                launch=launch,
                atomic_authority=atomic,
                network_prefix=(),
                mount_source_lease=mounts,
            )
            atomic.rewind_for_bubblewrap()
            result = run_command(
                *argv,
                timeout=10,
                env=env,
                preserve_native_executable_path=False,
                pass_fds=_require_original_native_fd_handoff(argv, atomic, mounts),
                max_capture_bytes_per_stream=1024,
            )
            mounts.release_pins_after_process()
        assert result.returncode == 0
        assert result.stdout == hashlib.sha256(value).hexdigest() + "  -"
        assert not result.stderr
