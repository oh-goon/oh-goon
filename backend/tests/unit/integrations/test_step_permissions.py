"""Step permissions and paired observations in one two-occurrence strict Plan."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from oh_goon.core.errors import ExecutionAuthorityDivergence, FleetPlanInvalid
from oh_goon.core.models.fleet_plan import ResolvedCommandStep
from oh_goon.core.models.fleet_plan_step_contract import PlanStepCapabilities
from oh_goon.core.models.fleet_plan_values import HostEnvironmentPart, ResolvedEnvironmentBinding
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.engine.command import run_command
from oh_goon.integrations._fleet_plan_sandbox_launch import (
    SandboxProcessLaunch,
    sandbox_process_launch,
)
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
from oh_goon.integrations.fleet_plan_run import PreparedPlanRun
from oh_goon.integrations.fleet_plan_runtime_authority import reconcile_runtime_authority
from tests.factories.cicd_repository import seed_cicd_repository
from tests.factories.fleet_plan_executor import (
    prepare_physical_test_run,
    source_authority_for_test,
    strict_test_plan,
)

_LEFT = "synthetic-left"
_RIGHT = "synthetic-right"
_CHANGED_RIGHT = "synthetic-other"
_PREDICTIONS_SHA256 = "df9eef7e741af6895ac11e92c1e861d057051ad31b16301385040f2ce11f41f8"
_ROOT = Path(__file__).resolve().parents[4]
type _Siblings = tuple[IsolatedProcessRequest, IsolatedProcessRequest]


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


def _request(run: PreparedPlanRun, step: ResolvedCommandStep) -> IsolatedProcessRequest:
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
    return IsolatedProcessRequest(
        attempt=attempt, argv=step.argv, cwd=paths.workspace, env=env, step_id=step.step_id
    )


@pytest.fixture
def sibling_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[_Siblings, _Siblings]]:
    predictions = (
        _ROOT / "backend/tests/fixtures/step_observations/step_observations.csv"
    ).read_bytes()
    assert hashlib.sha256(predictions).hexdigest() == _PREDICTIONS_SHA256
    root = tmp_path / "source"
    seed_cicd_repository(root)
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
    repository = RepositoryIdentity.model_validate({"path": root})
    source = source_authority_for_test(repository)
    plan = strict_test_plan(left, right)

    @contextmanager
    def capture(right_value: str) -> Generator[_Siblings, None, None]:
        monkeypatch.setenv("STEP_LEFT", _LEFT)
        monkeypatch.setenv("STEP_RIGHT", right_value)
        with prepare_physical_test_run(repository, plan, source_authority=source) as run:
            # Only the originally captured values can satisfy the subprocess checks.
            monkeypatch.setenv("STEP_LEFT", "late-left")
            monkeypatch.setenv("STEP_RIGHT", "late-right")
            yield _request(run, left), _request(run, right)

    with capture(_RIGHT) as baseline, capture(_CHANGED_RIGHT) as changed:
        # Report only visibility and equality, even if an input was misrouted.
        assert list(_input_rows(baseline, changed)) == predictions.decode("ascii").splitlines()
        yield baseline, changed


def _input_rows(baseline: _Siblings, changed: _Siblings) -> Iterator[str]:
    yield "observer,input,visibility,relation"
    for observer, a, b in zip(("left", "right"), baseline, changed, strict=True):
        for owner, key in (("left", "STEP_LEFT"), ("right", "STEP_RIGHT")):
            if (key in a.env) != (key in b.env):
                visibility = "inconsistent"
            else:
                visibility = "visible" if key in a.env else "hidden"
            relation = "same" if a.env.get(key) == b.env.get(key) else "changed"
            yield f"{observer},{owner},{visibility},{relation}"


def test_runtime_rejects_tools_and_inputs_frozen_for_the_other_step(
    sibling_runs: tuple[_Siblings, _Siblings],
) -> None:
    baseline, changed = sibling_runs
    _check_permissions(*baseline, _RIGHT)
    _check_permissions(*changed, _CHANGED_RIGHT)


def _check_permissions(
    left: IsolatedProcessRequest, right: IsolatedProcessRequest, right_value: str
) -> None:
    if left.env.get("STEP_LEFT") != _LEFT or right.env.get("STEP_RIGHT") != right_value:
        pytest.fail("Step did not receive its frozen input")
    for request, own, other, denied_input in (
        (left, "printenv", "awk", "STEP_RIGHT"),
        (right, "awk", "printenv", "STEP_LEFT"),
    ):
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


@dataclass(frozen=True)
class _Observation:
    launch: SandboxProcessLaunch
    tools: tuple[tuple[str, str], ...]
    returncode: int
    stdout: str
    stderr: str


def _digest_line(value: str) -> str:
    return hashlib.sha256((value + "\n").encode()).hexdigest() + "  -\n"


def _observe(
    backend: BubblewrapProcessIsolation, request: IsolatedProcessRequest, value: str
) -> _Observation:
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
        child = ("--chdir", str(launch.cwd), "--", *launch.argv)
        if argv[-len(child) :] != child or env != launch.env:
            pytest.fail("Bubblewrap command diverged from the canonical Step launch")
        atomic.rewind_for_bubblewrap()
        # CommandResult strips trailing stderr whitespace. Observe even blank writes.
        streams: set[str] = set()
        result = run_command(
            *argv,
            timeout=10,
            env=env,
            preserve_native_executable_path=False,
            pass_fds=_require_original_native_fd_handoff(argv, atomic, mounts),
            max_capture_bytes_per_stream=1024,
            preserve_stdout_whitespace=True,
            stream_output=lambda stream, _: streams.add(stream),
        )
        mounts.release_pins_after_process()
    expected = _digest_line(value)
    evidence = result.stdout_evidence
    if result.returncode != 0 or streams != {"stdout"} or result.stderr:
        pytest.fail(f"{request.step_id} failed or wrote to stderr")
    if (
        result.stdout_truncated
        or result.stdout != expected
        or evidence is None
        or evidence.byte_count != len(expected)
        or evidence.sha256 != hashlib.sha256(expected.encode()).hexdigest()
    ):
        pytest.fail(f"{request.step_id} did not emit exactly the expected digest line")
    tools = tuple(sorted((tool.name, tool.execution_sha256) for tool in request.attempt.host_tools))
    return _Observation(launch, tools, result.returncode, result.stdout, result.stderr)


@pytest.mark.certification
@pytest.mark.process
@pytest.mark.no_resume
def test_step_permissions_in_bubblewrap(
    sibling_runs: tuple[_Siblings, _Siblings],
) -> None:
    """Qualify the prepared mount/exec boundary only, excluding cgroup and LACE."""
    executable = shutil.which("bwrap")
    if executable is None:
        pytest.skip("Linux Bubblewrap is required for the native Step profile")
    require_bubblewrap_fd_binding(executable)
    backend = BubblewrapProcessIsolation(executable)
    (left, right), (changed_left, changed_right) = sibling_runs
    before = _observe(backend, left, _LEFT)
    control = _observe(backend, right, _RIGHT)
    after = _observe(backend, changed_left, _LEFT)
    changed_control = _observe(backend, changed_right, _CHANGED_RIGHT)
    if before != after:
        pytest.fail("Changing STEP_RIGHT changed the left Step observation")
    if control.stdout == changed_control.stdout:
        pytest.fail("Changing STEP_RIGHT did not change its authorized digest")
    expected_launch = replace(
        control.launch, env={**control.launch.env, "STEP_RIGHT": _CHANGED_RIGHT}
    )
    if changed_control != replace(
        control, launch=expected_launch, stdout=_digest_line(_CHANGED_RIGHT)
    ):
        pytest.fail("Right Step changed beyond the authorized input and digest")
