from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from oh_goon.engine.command import CommandProcessLifecycleEvent, run_command
from oh_goon.repository_tooling.pytest_batch_cli import parse_batch_args

ROOT = Path(__file__).resolve().parents[2]


def test_codeowners_assigns_workflows_and_its_own_policy_to_maintainers() -> None:
    policy = (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8")
    rules = [
        line.split()
        for line in policy.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    ((pattern, *owners),) = rules
    assert pattern == "/.github/"
    assert set(owners) == {"@oh-goon", "@Hugloss"}


def _workflow() -> dict[str, Any]:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert isinstance(workflow, dict)
    return workflow


def _cpu_preparation(job: dict[str, Any]) -> str:
    runs = [
        step["run"]
        for step in job["steps"]
        if "run" in step
        and str(step.get("if", "")).startswith("env.OH_GOON_TEST_CPUS != '0'")
    ]
    preparations = [
        (index, command)
        for index, command in enumerate(runs)
        if {"loginctl", "systemctl"} <= set(shlex.split(command, comments=True))
    ]
    ((preparation_index, preparation),) = preparations
    assert isinstance(preparation, str)
    assert job["env"]["OH_GOON_TEST_CPUS"] == "${{ vars.OH_GOON_TEST_CPUS || '0' }}"
    preparation_steps = [
        step for step in job["steps"] if step.get("run") == preparation
    ]
    assert len(preparation_steps) == 1
    expected_condition = "env.OH_GOON_TEST_CPUS != '0'"
    if "eligibility" in job.get("outputs", {}):
        expected_condition += " && steps.eligibility.outputs.state == 'verify' && steps.route.outputs.route == 'selected'"
    elif "matrix" in job.get("strategy", {}):
        expected_condition += (
            " || matrix.target == 'check-backend-tests'"
            " || matrix.target == 'test-backend-integration'"
            " || matrix.target == 'check-tooling-tests'"
            " || matrix.target == 'test-cross-owner-integration'"
        )
    elif "inputs.native_resources" in job["env"].get(
        "OH_GOON_NATIVE_QUALIFICATION_PROFILE", ""
    ):
        expected_condition += " || inputs.native_resources"
    assert preparation_steps[0]["if"] == expected_condition
    all_runs = [step["run"] for step in job["steps"] if "run" in step]
    effect_indices = [
        index
        for index, command in enumerate(all_runs)
        if {"make", "scripts/development_test_resources.sh"}
        & set(shlex.split(command, comments=True))
    ]
    actual_preparation_index = all_runs.index(preparation)
    assert effect_indices and all(
        actual_preparation_index < index for index in effect_indices
    )
    return preparation


@pytest.mark.process
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("job_name", ["admit", "static", "behavioral"])
def test_collection_resolves_manager_context_without_preparing_unneeded_capabilities(
    tmp_path: Path, configured: bool, job_name: str
) -> None:
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    steps = _workflow()["jobs"][job_name]["steps"]
    resolution = next(
        step for step in steps if "OH_GOON_CI_RUNNER_UID=" in step.get("run", "")
    )
    commands = tmp_path / "commands"
    commands.mkdir()
    identity = commands / "id"
    identity.write_text('#!/bin/sh\ntest "$*" = -u\nprintf "1117\\n"\n')
    identity.chmod(0o755)
    mutations = tmp_path / "unexpected-native-effect"
    for name in ("sudo", "loginctl", "systemctl"):
        denied = commands / name
        denied.write_text('#!/bin/sh\nprintf "called\\n" > "$NATIVE_EFFECT"\nexit 89\n')
        denied.chmod(0o755)
    exported = tmp_path / "environment"
    environment = {
        "PATH": str(commands) + os.pathsep + os.defpath,
        "GITHUB_ENV": str(exported),
        "NATIVE_EFFECT": str(mutations),
    }
    if configured:
        environment["XDG_RUNTIME_DIR"] = str(tmp_path / "selected-runtime")
        environment["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/selected/native-bus"
    result = subprocess.run(
        [
            bash,
            "--noprofile",
            "--norc",
            "-e",
            "-o",
            "pipefail",
            "-c",
            resolution["run"],
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    values = dict(line.split("=", 1) for line in exported.read_text().splitlines())
    assert values == {
        "OH_GOON_CI_RUNNER_UID": "1117",
        "XDG_RUNTIME_DIR": environment.get("XDG_RUNTIME_DIR", "/run/user/1117"),
        "DBUS_SESSION_BUS_ADDRESS": environment.get(
            "DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1117/bus"
        ),
    }
    assert not mutations.exists()
    effect = next(
        index
        for index, step in enumerate(steps)
        if step.get("id") == "selection"
        or "--execute" in shlex.split(step.get("run", ""))
    )
    assert steps.index(resolution) < effect


def test_native_host_setup_uses_only_admitted_capability_without_new_required_checks() -> (
    None
):
    workflow = _workflow()
    job = workflow["jobs"]["behavioral"]
    preparations = [
        step
        for step in job["steps"]
        if "outputs.native_resources" in step.get("if", "")
    ]
    (preparation,) = preparations
    assert preparation["if"] == (
        "needs.admit.outputs.native_resources == 'true' && env.OH_GOON_TEST_CPUS == '0'"
    )
    assert job["env"]["OH_GOON_NATIVE_QUALIFICATION_PROFILE"] == "shared-user-manager"
    assert job["env"]["OH_GOON_REQUIRE_NATIVE_RUN_RESOURCES"] == "1"
    assert job["env"]["OH_GOON_REQUIRE_NATIVE_ISOLATION"] == "1"
    steps = job["steps"]
    admission = workflow["jobs"]["admit"]
    assert job["needs"] == "admit"
    assert (
        admission["outputs"]["native_resources"]
        == "${{ steps.selection.outputs.native_resources }}"
    )
    download = next(
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert download < steps.index(preparation)
    assert not any(
        "outputs.native_resources" in step.get("if", "")
        for name, other in workflow["jobs"].items()
        if name != "behavioral"
        for step in other.get("steps", [])
    )


def test_browser_setup_uses_only_admitted_execution_capability() -> None:
    jobs = _workflow()["jobs"]
    assert (
        jobs["admit"]["outputs"]["browser"] == "${{ steps.selection.outputs.browser }}"
    )
    job = jobs["behavioral"]
    steps = job["steps"]
    (preparation,) = [
        step for step in steps if "playwright install" in step.get("run", "")
    ]
    assert preparation["if"] == "needs.admit.outputs.browser == 'true'"
    assert preparation["working-directory"] == "frontend"
    assert "continue-on-error" not in preparation
    assert "PLAYWRIGHT_BROWSERS_PATH" not in job["env"]
    storage = next(
        step for step in steps if step.get("name") == "Resolve admitted browser storage"
    )
    assert storage["if"] == preparation["if"]
    assert steps.index(storage) < steps.index(preparation)
    download = next(
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    npm = next(
        index
        for index, step in enumerate(steps)
        if step.get("run") == "make frontend-install"
    )
    execution = next(
        index
        for index, step in enumerate(steps)
        if "--phase behavioral" in step.get("run", "")
    )
    assert npm < download < steps.index(preparation) < execution
    assert "PLAYWRIGHT_BROWSERS_PATH" not in steps[execution].get("env", {})
    assert not any(
        "playwright install" in step.get("run", "")
        for name, other in jobs.items()
        if name != "behavioral"
        for step in other.get("steps", [])
    ), "Browser collection/static proof must not install a browser"


@pytest.mark.process
def test_browser_storage_resolves_on_runner_before_installation(tmp_path: Path) -> None:
    step = next(
        step
        for step in _workflow()["jobs"]["behavioral"]["steps"]
        if step.get("name") == "Resolve admitted browser storage"
    )
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    runner_temporary = tmp_path / "runner $(touch unexpected) cache"
    environment_file = tmp_path / "github-env"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "RUNNER_TEMP": str(runner_temporary),
            "GITHUB_ENV": str(environment_file),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert environment_file.read_text() == (
        f"PLAYWRIGHT_BROWSERS_PATH={runner_temporary}/oh-goon-playwright-browsers\n"
    )
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.process
@pytest.mark.parametrize("installation_status", [0, 17])
def test_native_chromium_preparation_preserves_selected_cache_and_failure(
    tmp_path: Path, installation_status: int
) -> None:
    job = _workflow()["jobs"]["behavioral"]
    preparation = next(
        step for step in job["steps"] if "playwright install" in step.get("run", "")
    )
    commands = tmp_path / "commands"
    commands.mkdir()
    npm = commands / "npm"
    npm.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['PREPARATION_EVIDENCE']).write_text(json.dumps({'argv':sys.argv[1:],'cache':os.environ['PLAYWRIGHT_BROWSERS_PATH']}))\n"
        "raise SystemExit(int(os.environ['INSTALLATION_STATUS']))\n"
    )
    npm.chmod(0o755)
    evidence = tmp_path / "native-selection.json"
    selected_cache = tmp_path / "selected native browser cache"
    marker = tmp_path / "execution-started"
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    observed = subprocess.run(
        [
            bash,
            "--noprofile",
            "--norc",
            "-e",
            "-o",
            "pipefail",
            "-c",
            preparation["run"] + '\nprintf started > "$EXECUTION_MARKER"\n',
        ],
        env={
            "PATH": str(commands) + os.pathsep + os.defpath,
            "PLAYWRIGHT_BROWSERS_PATH": str(selected_cache),
            "PREPARATION_EVIDENCE": str(evidence),
            "INSTALLATION_STATUS": str(installation_status),
            "EXECUTION_MARKER": str(marker),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert observed.returncode == installation_status, observed.stderr
    assert json.loads(evidence.read_text()) == {
        "argv": [
            "exec",
            "--offline",
            "--no",
            "--",
            "playwright",
            "install",
            "--with-deps",
            "chromium",
        ],
        "cache": str(selected_cache),
    }
    assert marker.exists() is (installation_status == 0)


@pytest.mark.process
@pytest.mark.parametrize(
    "workflow_name,job_name",
    [
        ("ci.yml", "admit"),
        ("ci.yml", "static"),
        ("ci.yml", "behavioral"),
        ("portable-checks.yml", "full-regression"),
        ("focused-feedback.yml", "focused-behavior"),
    ],
)
@pytest.mark.parametrize("manager_status", [0, 17])
def test_native_cpu_preparation_proves_user_bus_before_make_without_opting_out(
    tmp_path: Path, workflow_name: str, job_name: str, manager_status: int
) -> None:
    bash = shutil.which("bash", path=os.defpath)
    if bash is None:
        pytest.skip("native Bash is unavailable")
    workflow = yaml.safe_load((ROOT / ".github/workflows" / workflow_name).read_text())
    preparation = _cpu_preparation(workflow["jobs"][job_name])
    commands = tmp_path / "commands"
    commands.mkdir()
    events = tmp_path / "events"
    exported = tmp_path / "github-env"
    for name in ("id", "sudo", "make"):
        tool = commands / name
        tool.write_text(
            f"#!{bash}\n"
            'printf "%s:%s\\n" "${0##*/}" "$*" >> "$PREPARATION_EVENTS"\n'
            'case "${0##*/}" in\n'
            '  id) test "$*" = -u; printf "1117\\n" ;;\n'
            '  sudo) if test "$1" = systemctl; then exit "$MANAGER_STATUS"; fi ;;\n'
            '  make) test "$*" = init; test "${OH_GOON_TEST_CPUS-unset}" != 0 ;;\n'
            "  *) exit 99 ;;\n"
            "esac\n"
        )
        tool.chmod(0o755)
    with (
        tempfile.TemporaryDirectory(prefix="og-ci-bus-") as runtime,
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as bus,
    ):
        bus_path = Path(runtime) / "1117/bus"
        bus_path.parent.mkdir()
        bus.bind(str(bus_path))
        script = preparation.replace("/run/user/", runtime + "/") + "\nmake init\n"
        result = subprocess.run(
            [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
            cwd=tmp_path,
            env={
                "PATH": str(commands) + os.pathsep + os.defpath,
                "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_ENV": str(exported),
                "PREPARATION_EVENTS": str(events),
                "MANAGER_STATUS": str(manager_status),
                "OH_GOON_TEST_CPUS": "2",
                "OH_GOON_CI_RUNNER_UID": "1117",
                "XDG_RUNTIME_DIR": str(bus_path.parent),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == manager_status, result.stderr
        expected = (["id:-u"] if workflow_name != "ci.yml" else []) + [
            "sudo:loginctl enable-linger 1117",
            "sudo:systemctl start user@1117.service",
        ]
        if manager_status == 0:
            expected.append("make:init")
            if workflow_name != "ci.yml":
                environment = dict(
                    line.split("=", 1) for line in exported.read_text().splitlines()
                )
                assert environment == {
                    "XDG_RUNTIME_DIR": str(bus_path.parent),
                    "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus_path}",
                }
                assert "OH_GOON_TEST_CPUS" not in environment
            else:
                assert not exported.exists()
        else:
            assert not exported.exists()
        assert events.read_text().splitlines() == expected


_SDK_SHIM = r"""set -euo pipefail
case "${0##*/}" in
  sudo)
    case "$1" in
      mount)
        echo mount >> "$SDK_EVENTS"
        if [ "${SIM_MOUNT_STATUS:-0}" = 0 ] || [ "${SIM_PARTIAL_MOUNT:-0}" = 1 ]; then
          printf '%s\n' "${@: -2:1}" > "$SDK_MARKER"
        fi
        exit "${SIM_MOUNT_STATUS:-0}"
        ;;
      umount)
        echo umount >> "$SDK_EVENTS"
        if [ "${SIM_CLEANUP_STATUS:-0}" = 0 ]; then /bin/rm -f -- "$SDK_MARKER"; fi
        exit "${SIM_CLEANUP_STATUS:-0}"
        ;;
      *) exit 99 ;;
    esac
    ;;
  mountpoint)
    if [ "${SIM_PREEXISTING_MOUNT:-0}" = 1 ]; then exit 0; else exit 1; fi
    ;;
  findmnt)
    requested_source= columns=
    while [ "$#" -gt 0 ]; do
      case "$1" in
        -S) shift; requested_source=$1 ;;
        -o|--output) shift; columns=$1 ;;
      esac
      shift
    done
    if [ -n "$requested_source" ]; then
      if [ "${SIM_LOST_OWNER:-0}" = 0 ] && [ -f "$SDK_MARKER" ] &&
          [ "$(< "$SDK_MARKER")" = "$requested_source" ]; then exit 0; fi
      exit 1
    fi
    if [ "$columns" = SOURCE ]; then
      if [ "${SIM_FOREIGN_TOP:-0}" = 1 ]; then
        echo foreign-top-source
      elif [ "${SIM_LOST_OWNER:-0}" = 1 ] || [ ! -f "$SDK_MARKER" ]; then
        echo parent-filesystem-source
      else
        printf '%s\n' "$(< "$SDK_MARKER")"
      fi
      exit 0
    fi
    echo 'owned-sdk tmpfs ro,nodev,nosuid,noexec'
    ;;
  bwrap)
    echo view >> "$SDK_EVENTS"
    exit "${SIM_VIEW_STATUS:-0}"
    ;;
  make)
    printf 'make:%s\n' "$*" >> "$SDK_EVENTS"
    if [ "${SIM_TERM:-0}" = 1 ]; then kill -TERM "$SDK_WORKFLOW_PID"; fi
    if [ "$1" = test-python-projects ]; then exit "${SIM_PROJECT_CHECK_STATUS:-0}"; fi
    exit "${SIM_CHECK_STATUS:-0}"
    ;;
  *) exit 99 ;;
esac
"""


_SDK_SIGNAL_COMMAND = """import json, os, pathlib, signal, sys, time
events = pathlib.Path(os.environ['SDK_EVENTS'])
def record(value):
    with events.open('a') as stream:
        stream.write(value + '\\n')
def settle(signum, frame):
    record('signal:' + str(signum))
    time.sleep(0.15)
    record('settled')
    raise SystemExit(23)
signal.signal(signal.SIGINT, settle)
signal.signal(signal.SIGTERM, settle)
record('make:' + sys.argv[1])
pathlib.Path(os.environ['SDK_READY']).write_text(json.dumps({
    'pid': os.getpid(), 'argument': sys.argv[1],
    'environment': os.environ['SDK_TEST_LITERAL'],
}))
while True:
    signal.pause()
"""


def _run_required_check(
    tmp_path: Path,
    target: str,
    overrides: dict[str, str] | None = None,
    *,
    entry_signal: int | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str], bool]:
    """Execute native Bash while every privileged/tool effect is simulated."""
    bash = shutil.which("bash", path=os.defpath)
    if bash is None:
        pytest.skip("native Bash is unavailable")
    options = overrides or {}
    sdk = tmp_path / "sdk"
    if options.get("SIM_SDK_PRESENT", "1") == "1":
        if options.get("SIM_SDK_KIND") == "file":
            sdk.write_text("unrelated host file")
        elif options.get("SIM_SDK_KIND") == "symlink":
            target_directory = tmp_path / "unrelated-host-directory"
            target_directory.mkdir()
            sdk.symlink_to(target_directory, target_is_directory=True)
        else:
            sdk.mkdir()
    commands = tmp_path / "commands"
    commands.mkdir()
    for command in ("sudo", "mountpoint", "findmnt", "bwrap", "make"):
        executable = commands / command
        executable.write_text(f"#!{bash}\n" + _SDK_SHIM)
        executable.chmod(0o755)
    events, marker = tmp_path / "events", tmp_path / "mounted-owner"
    ready = tmp_path / "selected-ready.json"
    if entry_signal is not None:
        (commands / "make").write_text(f"#!{sys.executable}\n" + _SDK_SIGNAL_COMMAND)
    script = (
        (ROOT / "scripts/ci_native_runtime.sh")
        .read_text()
        .replace("/usr/local/lib/android/sdk", str(sdk))
    )
    script = "set -- make " + shlex.quote(target) + "\n" + script
    # Keep cancellation bound to our child even if a missing trap lets it exec Make.
    script = "export SDK_WORKFLOW_PID=$$\n" + script
    environment = {
        "PATH": str(commands) + os.pathsep + os.defpath,
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_RUN_ID": "synthetic-owned-run",
        "SDK_EVENTS": str(events),
        "SDK_MARKER": str(marker),
        "SDK_READY": str(ready),
        "SDK_TEST_LITERAL": "literal $value; $(not-a-command)",
        **options,
    }
    invocation = [bash, "--noprofile", "--norc", "-c", script]
    if entry_signal is None:
        result = subprocess.run(
            invocation,
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    else:
        process = subprocess.Popen(
            invocation,
            cwd=tmp_path,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        selected_pid = None
        completed = False
        try:
            deadline = time.monotonic() + 5
            while (
                not ready.exists()
                and process.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert ready.exists(), "The selected command never started"
            selected = json.loads(ready.read_text())
            selected_pid = selected["pid"]
            assert selected["argument"] == target
            assert selected["environment"] == environment["SDK_TEST_LITERAL"]
            process.send_signal(entry_signal)
            stdout, stderr = process.communicate(timeout=5)
            completed = True
            result = subprocess.CompletedProcess(
                invocation, process.returncode, stdout, stderr
            )
        finally:
            if not completed and selected_pid is not None:
                try:
                    os.kill(selected_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
    return (
        result,
        events.read_text().splitlines() if events.exists() else [],
        marker.exists(),
    )


@pytest.mark.process
@pytest.mark.parametrize(
    "options,expected_status,expected_events,retained_mount",
    [
        ({"RUNNER_ENVIRONMENT": "self-hosted"}, 1, [], False),
        ({"SIM_PREEXISTING_MOUNT": "1"}, 1, [], False),
        ({"SIM_SDK_KIND": "symlink"}, 1, [], False),
        ({"SIM_SDK_KIND": "file"}, 1, [], False),
        ({}, 0, ["mount", "view", "make:backend-check", "umount"], False),
        (
            {"SIM_CHECK_STATUS": "17"},
            17,
            ["mount", "view", "make:backend-check", "umount"],
            False,
        ),
        (
            {"SIM_CLEANUP_STATUS": "1"},
            1,
            ["mount", "view", "make:backend-check", "umount"],
            True,
        ),
        (
            {"SIM_CHECK_STATUS": "17", "SIM_CLEANUP_STATUS": "1"},
            17,
            ["mount", "view", "make:backend-check", "umount"],
            True,
        ),
        ({"SIM_MOUNT_STATUS": "9"}, 9, ["mount"], False),
        (
            {"SIM_MOUNT_STATUS": "9", "SIM_PARTIAL_MOUNT": "1"},
            9,
            ["mount", "umount"],
            False,
        ),
        ({"SIM_VIEW_STATUS": "11"}, 11, ["mount", "view", "umount"], False),
        (
            {"SIM_LOST_OWNER": "1"},
            1,
            ["mount", "view", "make:backend-check"],
            True,
        ),
        (
            {"SIM_FOREIGN_TOP": "1"},
            1,
            ["mount", "view", "make:backend-check"],
            True,
        ),
        ({"SIM_SDK_PRESENT": "0"}, 0, ["make:backend-check"], False),
        (
            {"SIM_TERM": "1"},
            143,
            ["mount", "view", "make:backend-check", "umount"],
            False,
        ),
    ],
    ids=[
        "non-hosted",
        "preexisting-mount",
        "symlink-target",
        "regular-file-target",
        "success",
        "check-failure",
        "cleanup-failure",
        "both-fail",
        "mount-failure",
        "partial-mount-failure",
        "view-failure",
        "missing-owner",
        "foreign-top-mount",
        "sdk-absent",
        "term",
    ],
)
def test_sdk_overlay_lifecycle_preserves_outcome_and_cleans_only_owned_mounts(
    tmp_path: Path,
    options: dict[str, str],
    expected_status: int,
    expected_events: list[str],
    retained_mount: bool,
) -> None:
    result, events, mounted = _run_required_check(tmp_path, "backend-check", options)
    assert result.returncode == expected_status, result.stderr
    assert events == expected_events
    assert mounted is retained_mount


@pytest.mark.process
@pytest.mark.parametrize(
    "entry_signal,expected_status", [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
@pytest.mark.parametrize("sdk_present", [False, True])
def test_sdk_entry_cancellation_waits_for_selected_command_before_cleanup(
    tmp_path: Path, entry_signal: int, expected_status: int, sdk_present: bool
) -> None:
    target = "owner test $SDK_TEST_LITERAL; $(touch escaped)"
    result, events, mounted = _run_required_check(
        tmp_path,
        target,
        {"SIM_SDK_PRESENT": "1" if sdk_present else "0"},
        entry_signal=entry_signal,
    )
    assert result.returncode == expected_status, result.stderr
    assert events == [
        *(["mount", "view"] if sdk_present else []),
        "make:" + target,
        "signal:" + str(entry_signal),
        "settled",
        *(["umount"] if sdk_present else []),
    ]
    assert not mounted
    assert not (tmp_path / "escaped").exists()


@pytest.mark.parametrize("workflow_name", ["ci.yml", "focused-feedback.yml"])
def test_pull_request_checks_have_read_only_uncredentialed_execution(
    workflow_name: str,
) -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows" / workflow_name).read_text(encoding="utf-8")
    )
    assert workflow["permissions"] == {"contents": "read"}
    for job_name, job in workflow["jobs"].items():
        if workflow_name == "ci.yml" and job_name == "admit":
            assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
            assert [
                step.get("id")
                for step in job["steps"]
                if "GH_TOKEN" in step.get("env", {})
            ] == ["eligibility"]
        else:
            assert "permissions" not in job
        assert "secrets" not in job
        if "uses" in job:
            assert job["uses"] == "./.github/workflows/portable-checks.yml"
            assert job["with"]["sha"] == "${{ github.sha }}"
            continue
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", step["uses"])
        checkouts = [
            step
            for step in job["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        ]
        if not checkouts:
            continue
        if "merge-gate" in job.get("name", ""):
            assert [step["with"]["ref"] for step in checkouts] == [
                job["env"]["BASE_SHA"],
                "${{ github.sha }}",
            ]
            assert len({step["with"]["path"] for step in checkouts}) == 2
        else:
            assert len(checkouts) == 1
            assert checkouts[0]["with"]["ref"] == "${{ github.sha }}"
        for checkout in checkouts:
            assert checkout["with"]["persist-credentials"] is False
            if job_name != "main-health":
                assert checkout["with"]["fetch-depth"] == 0


def _make_commands(
    targets: list[str], roots: str | None = None, *, workers: int | None = None
) -> list[list[str]]:
    environment = os.environ.copy()
    for name in (
        "BACKEND_CHECK_TEST_ROOTS",
        "BACKEND_CHECK_TEST_WORKERS",
        "INTEGRATION_TEST_WORKERS",
        "CHECK_PYTEST_MARKER",
        "TOOLING_TEST_MARKER",
        "TOOLING_COMPLETE_TEST_MARKER",
        "MAKEFLAGS",
        "MFLAGS",
        "MAKEOVERRIDES",
    ):
        environment.pop(name, None)
    if roots is not None:
        environment["BACKEND_CHECK_TEST_ROOTS"] = roots
    if workers is not None:
        environment["BACKEND_CHECK_TEST_WORKERS"] = str(workers)
        environment["INTEGRATION_TEST_WORKERS"] = str(workers)
    result = subprocess.run(
        ["make", "--no-print-directory", "--dry-run", *targets],
        cwd=ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    commands = []
    for line in result.stdout.replace("\\\n", " ").splitlines():
        command = shlex.split(line)
        commands.append(command)
    return commands


def _batch_invocations(
    commands: list[list[str]],
) -> list[tuple[Path, argparse.Namespace]]:
    invocations = []
    for command in commands:
        runner = next(
            (
                index
                for index, word in enumerate(command)
                if word.endswith("/oh-goon-test-batches")
            ),
            None,
        )
        if runner is None:
            continue
        assert command[:2] == ["bash", "scripts/development_test_resources.sh"]
        cwd = Path(".")
        for index in range(runner):
            if command[index : index + 2] == ["sh", "-c"]:
                assert shlex.split(command[index + 2]) == [
                    "cd",
                    "backend",
                    "&&",
                    "exec",
                    "$@",
                ]
                cwd = Path("backend")
        with patch.object(sys, "argv", command[runner:]):
            _parser, arguments = parse_batch_args()
        invocations.append((cwd, arguments))
    return invocations


def _focused_workflow() -> dict[str, Any]:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/focused-feedback.yml").read_text(encoding="utf-8")
    )
    assert isinstance(workflow, dict)
    return workflow


def test_manual_focused_run_never_publishes_required_checks_or_cancels_full_ci() -> (
    None
):
    workflow = _focused_workflow()
    assert set(workflow["on"]) == {"workflow_dispatch"}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"test_selection", "next_check", "native_resources"}
    assert all(
        inputs[key]["required"] and inputs[key]["type"] == "string"
        for key in ("test_selection", "next_check")
    )
    assert inputs["native_resources"]["type"] == "boolean"
    assert inputs["native_resources"]["default"] is False
    assert workflow["concurrency"]["group"].startswith("${{ github.workflow }}-")
    assert set(workflow["jobs"]) == {"focused-behavior"}
    job = workflow["jobs"]["focused-behavior"]
    assert job["name"] != "merge-gate"
    assert "continue-on-error" not in job and job["timeout-minutes"] == 15
    assert job["steps"][-1]["if"] == "always()"
    assert "NOT_FULLY_VERIFIED" in job["steps"][-1]["run"]
    for step in job["steps"][:-1]:
        if step.get("name") != "Prepare optional native test CPU control":
            assert "if" not in step
        assert "continue-on-error" not in step
    _cpu_preparation(job)


@pytest.mark.process
@pytest.mark.parametrize("exit_code", [0, 17, 124, 130])
@pytest.mark.parametrize("native_resources", [False, True])
def test_manual_focused_selection_and_guidance_are_inert_argv_and_preserve_failure(
    tmp_path: Path, exit_code: int, native_resources: bool
) -> None:
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    commands = tmp_path / "commands"
    commands.mkdir()
    forwarded = tmp_path / "argv"
    shim = commands / "bash"
    shim.write_text(
        '#!/bin/sh\nprintf "%s\\0" "$@" > "$FORWARDED"\nexit "$TEST_STATUS"\n'
    )
    shim.chmod(0o755)
    selection = "backend/tests/unit/core/test_x.py::test_case[$(touch injected); `touch injected`]"
    guidance = "make backend-check\n$(touch injected); `touch injected`"
    step = _focused_workflow()["jobs"]["focused-behavior"]["steps"][-2]
    assert step["env"] == {
        "TEST_SELECTION": "${{ inputs.test_selection }}",
        "NEXT_CHECK": "${{ inputs.next_check }}",
        "NATIVE_RESOURCES_NEEDED": "${{ inputs.native_resources && 'true' || 'false' }}",
    }
    assert "${{" not in step["run"]
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={
            "PATH": str(commands) + os.pathsep + os.defpath,
            "TEST_SELECTION": selection,
            "NEXT_CHECK": guidance,
            "FORWARDED": str(forwarded),
            "TEST_STATUS": str(exit_code),
            "NATIVE_RESOURCES_NEEDED": str(native_resources).lower(),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == exit_code, result.stderr
    arguments = forwarded.read_bytes().decode().split("\0")[:-1]
    if native_resources:
        assert arguments[:4] == [
            "scripts/ci_native_runtime.sh",
            "--native-resources-needed",
            "true",
            "--",
        ]
    else:
        assert arguments[0] == "scripts/development_test_resources.sh"
    assert arguments[-2:] == ["--", selection]
    assert arguments[arguments.index("--next-check") + 1] == guidance
    assert not (tmp_path / "injected").exists()
    runner = arguments.index("oh-goon-test-batches")
    with patch.object(sys, "argv", arguments[runner:]):
        _parser, options = parse_batch_args()
    assert options.paths == [Path(selection)]
    assert options.focused and options.qualified and options.workers == 1
    assert options.suite_timeout == 600 and options.batch_timeout == 180
    assert options.marker == "not certification and not slow"


@pytest.mark.process
@pytest.mark.parametrize("missing_input", ["TEST_SELECTION", "NEXT_CHECK"])
def test_manual_focused_run_refuses_empty_input_before_launch(
    tmp_path: Path, missing_input: str
) -> None:
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    # No child executable is available: success here would silently admit a broad run.
    environment = {
        "PATH": str(tmp_path),
        "TEST_SELECTION": "backend/tests/unit/core/test_error_kinds.py",
        "NEXT_CHECK": "make backend-check",
    }
    environment[missing_input] = ""
    step = _focused_workflow()["jobs"]["focused-behavior"]["steps"][-2]
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stderr == ""


def test_explicit_ordinary_tooling_keeps_process_and_scale_coverage() -> None:
    commands = _make_commands(["tooling-check"])
    batches = [
        command
        for command in commands
        if any(word.endswith("/oh-goon-test-batches") for word in command)
    ]
    assert len(batches) == 1
    assert (
        batches[0][batches[0].index("--marker") + 1] == "not certification and not slow"
    )


def test_complete_release_check_executes_each_native_surface_once() -> None:
    commands = _make_commands(["release-check"])
    invocations = _batch_invocations(commands)
    assert [(cwd, arguments.paths) for cwd, arguments in invocations] == [
        (Path("backend"), [Path("tests/unit"), Path("tests/dependency_complete")]),
        (Path("."), [Path("scripts/tests")]),
        (Path("backend"), [Path("tests/integration")]),
        (Path("."), [Path("tests/integration")]),
    ]
    backend, tooling, backend_integration, cross_owner = [
        options for _cwd, options in invocations
    ]
    assert all(options.marker == "not certification" for _cwd, options in invocations)
    assert all(
        options.batch is None and not options.resume for _cwd, options in invocations
    )
    assert tooling.qualified and tooling.workers == 2
    assert tooling.pytest_config == Path("backend/pyproject.toml")
    assert tooling.granularity == "tests" and tooling.batch_size == 64
    assert tooling.batch_timeout == 180 and tooling.suite_timeout == 1800
    assert tooling.pytest_arg == [] and tooling.exclude == []
    for options, configuration, batch_size in (
        (backend, Path("pyproject.toml"), 64),
        (backend_integration, Path("pyproject.toml"), 2),
        (cross_owner, Path("backend/pyproject.toml"), 8),
    ):
        assert options.qualified and options.show_output
        assert options.workers == 1 and options.pytest_config == configuration
        assert options.pytest_arg == [] and options.exclude == []
        assert options.granularity == "tests"
        assert options.batch_size == batch_size and options.batch_timeout == 180
    assert not any("pytest" in command for command in commands)
    assert sum(command[-3:] == ["npm", "run", "check"] for command in commands) == 1


def _merge_aggregate() -> dict[str, Any]:
    aggregates = [
        job
        for job in _workflow()["jobs"].values()
        if "merge-gate" in job.get("name", "")
    ]
    assert len(aggregates) == 1
    aggregate = aggregates[0]
    assert isinstance(aggregate, dict)
    return aggregate


def test_gate_retry_consumes_the_native_artifact_from_its_producer_job() -> None:
    proof = _workflow()["jobs"]["verify"]
    upload = next(
        step
        for step in proof["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert proof["outputs"]["proof_artifact_id"] == (
        "${{ steps." + upload["id"] + ".outputs.artifact-id }}"
    )
    gate = _merge_aggregate()
    download = next(
        step
        for step in gate["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    # A gate-only retry retains the successful producer's resolved output;
    # reconstructing a name from the retry's attempt would select no artifact.
    assert download["with"]["artifact-ids"] == (
        "${{ needs.verify.outputs.proof_artifact_id }}"
    )
    assert not {"name", "pattern", "run-id", "repository"} & download["with"].keys()
    assert download["with"]["digest-mismatch"] == "error"
    guard = gate["steps"][0]
    assert guard["env"]["PROOF_ARTIFACT_ID"] == download["with"]["artifact-ids"]


def test_independent_jobs_execute_one_plan_before_the_existing_proof_aggregate() -> (
    None
):
    jobs = _workflow()["jobs"]
    admission = jobs["admit"]
    admission_commands = [
        (job_name, shlex.split(step.get("run", "")))
        for job_name, job in jobs.items()
        for step in job.get("steps", [])
        if "oh-goon-verify-change" in shlex.split(step.get("run", ""))
        and "--plan" in shlex.split(step.get("run", ""))
    ]
    assert len(admission_commands) == 1 and admission_commands[0][0] == "admit"
    admitted_upload = next(
        step
        for step in admission["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert admission["outputs"]["plan_artifact_id"] == (
        "${{ steps." + admitted_upload["id"] + ".outputs.artifact-id }}"
    )
    for phase in ("static", "behavioral"):
        job = jobs[phase]
        assert job["needs"] == "admit"
        assert job["if"] == (
            "github.event_name != 'push' && needs.admit.outputs."
            + phase
            + "_phase == 'true'"
        )
        assert isinstance(job["timeout-minutes"], int) and job["timeout-minutes"] > 0
        execution = next(
            shlex.split(step["run"])
            for step in job["steps"]
            if "--execute" in shlex.split(step.get("run", ""))
        )
        assert execution[execution.index("--phase") + 1] == phase
        assert execution[execution.index("--execute") + 1] == "$CONTROL_DIR/plan.json"
        download = next(
            step
            for step in job["steps"]
            if step.get("uses", "").startswith("actions/download-artifact@")
        )
        assert (
            download["with"]["artifact-ids"]
            == "${{ needs.admit.outputs.plan_artifact_id }}"
        )
        assert not {"name", "pattern", "run-id", "repository"} & download["with"].keys()
        assert download["with"]["digest-mismatch"] == "error"
    proof = jobs["verify"]
    assert proof["name"] == "selected-proof" and "always()" in proof["if"]
    assert set(proof["needs"]) == {"admit", "static", "behavioral"}
    assert set(_merge_aggregate()["needs"]) == {"admit", "verify", "fast"}
    downloads = [
        step
        for step in proof["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    ]
    assert sorted(step["with"]["artifact-ids"] for step in downloads) == sorted(
        [
            "${{ needs.admit.outputs.plan_artifact_id }}",
            "${{ needs.static.outputs.part_artifact_id }}",
            "${{ needs.behavioral.outputs.part_artifact_id }}",
        ]
    )
    assert all(step["with"]["digest-mismatch"] == "error" for step in downloads)
    assert all(
        not {"name", "pattern", "run-id", "repository"} & step["with"].keys()
        for step in downloads
    )
    aggregation = next(
        step
        for step in proof["steps"]
        if "--aggregate" in shlex.split(step.get("run", ""))
    )
    assert "--aggregate-part" in aggregation["run"]
    assert "--phase" not in shlex.split(aggregation["run"])


@pytest.mark.process
@pytest.mark.parametrize("job_name", ["static", "behavioral"])
@pytest.mark.parametrize("artifact_id", ["", "named-artifact", "1,2", "12345"])
def test_phase_rejects_missing_or_ambiguous_admission_before_checkout(
    tmp_path: Path, job_name: str, artifact_id: str
) -> None:
    job = _workflow()["jobs"][job_name]
    guard = job["steps"][0]
    assert guard["env"] == {
        "PLAN_ARTIFACT_ID": "${{ needs.admit.outputs.plan_artifact_id }}"
    }
    assert "if" not in guard and "continue-on-error" not in guard
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    effect = tmp_path / "checkout-started"
    observed = subprocess.run(
        [
            bash,
            "--noprofile",
            "--norc",
            "-e",
            "-o",
            "pipefail",
            "-c",
            guard["run"] + '\nprintf started > "$EFFECT"\n',
        ],
        env={
            "PATH": os.defpath,
            "PLAN_ARTIFACT_ID": artifact_id,
            "EFFECT": str(effect),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert observed.returncode == (0 if artifact_id == "12345" else 1), observed.stderr
    assert effect.exists() is (artifact_id == "12345")


@pytest.mark.process
@pytest.mark.parametrize(
    "changed,value",
    [
        ("ADMIT_RESULT", "failure"),
        ("PLAN_ARTIFACT_ID", ""),
        ("STATIC_REQUIRED", ""),
        ("BEHAVIORAL_REQUIRED", "invalid"),
        ("STATIC_RESULT", "cancelled"),
        ("BEHAVIORAL_RESULT", "failure"),
        ("STATIC_ARTIFACT_ID", ""),
        ("BEHAVIORAL_ARTIFACT_ID", "1,2"),
        (None, None),
    ],
)
def test_selected_proof_refuses_incomplete_applicable_parts_before_download(
    tmp_path: Path, changed: str | None, value: str | None
) -> None:
    guard = _workflow()["jobs"]["verify"]["steps"][0]
    assert "if" not in guard and "continue-on-error" not in guard
    environment = {
        "PATH": os.defpath,
        "ADMIT_RESULT": "success",
        "PLAN_ARTIFACT_ID": "100",
        "STATIC_REQUIRED": "true",
        "STATIC_RESULT": "success",
        "STATIC_ARTIFACT_ID": "200",
        "BEHAVIORAL_REQUIRED": "true",
        "BEHAVIORAL_RESULT": "success",
        "BEHAVIORAL_ARTIFACT_ID": "300",
    }
    if changed is not None:
        assert value is not None
        environment[changed] = value
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    effect = tmp_path / "download-started"
    observed = subprocess.run(
        [
            bash,
            "--noprofile",
            "--norc",
            "-e",
            "-o",
            "pipefail",
            "-c",
            guard["run"] + '\nprintf started > "$EFFECT"\n',
        ],
        env={**environment, "EFFECT": str(effect)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert observed.returncode == (0 if changed is None else 1), observed.stderr
    assert effect.exists() is (changed is None)


@pytest.mark.process
@pytest.mark.parametrize(
    "static_needed,behavior_needed", [(True, False), (False, True), (False, False)]
)
def test_not_applicable_phase_does_not_become_an_extra_proof_prerequisite(
    tmp_path: Path, static_needed: bool, behavior_needed: bool
) -> None:
    guard = _workflow()["jobs"]["verify"]["steps"][0]
    environment = {
        "PATH": os.defpath,
        "ADMIT_RESULT": "success",
        "PLAN_ARTIFACT_ID": "100",
    }
    for label, required in (("STATIC", static_needed), ("BEHAVIORAL", behavior_needed)):
        environment[label + "_REQUIRED"] = str(required).lower()
        environment[label + "_RESULT"] = "success" if required else "skipped"
        environment[label + "_ARTIFACT_ID"] = "200" if required else ""
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    observed = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", guard["run"]],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert observed.returncode == 0, observed.stderr


@pytest.mark.process
@pytest.mark.parametrize("workflow_name", ["ci.yml", "focused-feedback.yml"])
@pytest.mark.parametrize("native_view", [False, True])
def test_workflow_hands_its_entry_pid_to_the_selected_command_owner(
    tmp_path: Path, workflow_name: str, native_view: bool
) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows" / workflow_name).read_text())
    job = (
        workflow["jobs"]["behavioral"]
        if workflow_name == "ci.yml"
        else next(iter(workflow["jobs"].values()))
    )
    execution = next(
        step
        for step in job["steps"]
        if "SELECTED_PYTEST" in step.get("env", {})
        or "TEST_SELECTION" in step.get("env", {})
    )
    commands = tmp_path / "commands"
    commands.mkdir()
    selected = commands / "bash"
    selected.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "print(json.dumps({'pid':os.getpid(),'arguments':sys.argv[1:]}))\n"
    )
    selected.chmod(0o755)
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    process = subprocess.Popen(
        [bash, "-e", "-o", "pipefail", "-c", execution["run"]],
        env={
            "PATH": str(commands) + os.pathsep + os.defpath,
            "CONTROL_DIR": str(tmp_path),
            "SELECTED_PYTEST": str(native_view).lower(),
            "SELECTED_NATIVE_RESOURCES": "false",
            "TEST_SELECTION": "selected/test.py::test_case",
            "NEXT_CHECK": "remaining owner guidance",
            "NATIVE_RESOURCES_NEEDED": str(native_view).lower(),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    observed = json.loads(stdout)
    assert observed["pid"] == process.pid
    assert observed["arguments"][0] == (
        "scripts/ci_native_runtime.sh"
        if native_view
        else "scripts/development_test_resources.sh"
    )


@pytest.mark.process
def test_complete_native_owner_enters_its_sdk_shell_with_prepared_private_evidence(
    tmp_path: Path,
) -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/portable-checks.yml").read_text()
    )
    job = workflow["jobs"]["full-regression"]
    steps = job["steps"]
    owner = next(step for step in steps if step.get("id") == "owner")
    preparation = next(
        step for step in steps if "FULL_OWNER_EVIDENCE=" in step.get("run", "")
    )
    assert steps.index(preparation) < steps.index(owner)
    assert "shell" not in owner
    assert all(
        step["shell"] == "bash" for step in steps if "run" in step and step is not owner
    )
    shell = job["defaults"]["run"]["shell"]
    assert set(re.findall(r"matrix.target == '([^']+)'", shell)) == {
        "check-backend-tests",
        "check-tooling-tests",
        "test-backend-integration",
        "test-cross-owner-integration",
    }
    assert (
        "&& 'bash scripts/ci_native_runtime.sh --native-resources-needed true -- "
        "bash --noprofile --norc -e -o pipefail {0}'"
    ) in shell
    assert shell.endswith("|| 'bash --noprofile --norc -e -o pipefail {0}' }}")
    assert "ci_native_runtime.sh" not in owner["run"]
    exported = tmp_path / "environment"
    completed = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", preparation["run"]],
        env={
            "PATH": os.defpath,
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_ENV": str(exported),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    environment = dict(line.split("=", 1) for line in exported.read_text().splitlines())
    evidence = Path(environment["FULL_OWNER_EVIDENCE"])
    assert evidence.parent == tmp_path and evidence.is_dir()
    assert evidence.stat().st_mode & 0o777 == 0o700
    assert environment["OH_GOON_NATIVE_QUALIFICATION_REPORT_PATH"] == str(
        evidence / "native-host.json"
    )
    assert 'evidence="$FULL_OWNER_EVIDENCE"' in owner["run"]


@pytest.mark.parametrize(
    "result,artifact_id,accepted",
    [
        ("success", "13339619478", True),
        ("failure", "13339619478", False),
        ("success", "", False),
        ("success", "13339619478,13339619479", False),
    ],
)
def test_gate_refuses_missing_or_ambiguous_producer_evidence_before_download(
    result: str, artifact_id: str, accepted: bool
) -> None:
    guard = _merge_aggregate()["steps"][0]
    completed = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", guard["run"]],
        env={
            "PROOF_RESULT": result,
            "PROOF_ARTIFACT_ID": artifact_id,
            "ADMISSION": "success",
            "FAST_RESULT": "skipped",
            "ROUTE": "selected",
        },
        capture_output=True,
        check=False,
    )
    assert (completed.returncode == 0) is accepted


def test_relevant_events_keep_merge_candidates_and_main_health_distinct() -> None:
    workflow = _workflow()
    events = workflow["on"]
    assert "merge_group" in events and "pull_request" in events
    assert set(events["push"]) == {"branches"}
    assert events["push"]["branches"] == ["main"]
    assert "schedule" not in events and "pull_request_target" not in events
    # Metadata edits must not create a newer suite with skipped required jobs.
    assert set(events["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
        "converted_to_draft",
    }
    assert workflow["concurrency"]["group"] == (
        "relevant-${{ github.event_name }}-"
        "${{ github.event.pull_request.number || github.ref }}"
    )
    assert workflow["concurrency"]["cancel-in-progress"] is True

    proof = workflow["jobs"]["admit"]
    assert proof["if"] == "github.event_name != 'push'"
    assert workflow["env"]["VERIFY_MODE"] == "merge"
    assert "github.event.pull_request.draft" not in json.dumps(workflow)
    assert proof["outputs"]["eligibility"] == "${{ steps.eligibility.outputs.state }}"
    assert workflow["jobs"]["verify"]["if"] == (
        "always() && github.event_name != 'push' && needs.admit.outputs.eligibility == 'verify' && needs.admit.outputs.route == 'selected'"
    )
    assert "github.event.pull_request.base.sha" in proof["env"]["BASE_SHA"]
    assert "github.event.merge_group.base_sha" in proof["env"]["BASE_SHA"]
    assert "github.event.pull_request.head.sha" in proof["env"]["REQUESTED_HEAD"]
    assert "github.event.merge_group.head_sha" in proof["env"]["REQUESTED_HEAD"]
    aggregate = _merge_aggregate()
    assert aggregate["if"] == (
        "always() && github.event_name != 'push' && needs.admit.outputs.eligibility != 'deferred'"
    )
    assert aggregate["env"]["BASE_SHA"] == proof["env"]["BASE_SHA"]
    assert aggregate["env"]["REQUESTED_HEAD"] == proof["env"]["REQUESTED_HEAD"]
    assert workflow["jobs"]["main-health"]["if"] == "github.event_name == 'push'"


@pytest.mark.parametrize(
    "event,metadata,expected",
    [
        pytest.param(
            "pull_request", ("open", "false", "a" * 40, "b" * 40), "verify", id="ready"
        ),
        pytest.param(
            "pull_request", ("open", "true", "a" * 40, "b" * 40), "deferred", id="draft"
        ),
        pytest.param(
            "pull_request",
            ("open", "false", "c" * 40, "b" * 40),
            "deferred",
            id="stale-head",
        ),
        pytest.param(
            "pull_request",
            ("open", "false", "a" * 40, "c" * 40),
            "deferred",
            id="stale-base",
        ),
        pytest.param(
            "pull_request",
            ("closed", "false", "a" * 40, "b" * 40),
            "deferred",
            id="closed",
        ),
        pytest.param(
            "pull_request",
            ("open", "null", "a" * 40, "b" * 40),
            None,
            id="invalid-metadata",
        ),
        pytest.param("pull_request", None, None, id="metadata-unavailable"),
        pytest.param("merge_group", None, "verify", id="merge-group"),
        pytest.param("workflow_dispatch", None, "verify", id="manual-replay"),
    ],
)
def test_pr_events_require_current_ready_source_before_setup(
    tmp_path: Path, event: str, metadata: tuple[str, ...] | None, expected: str | None
) -> None:
    steps = _workflow()["jobs"]["admit"]["steps"]
    eligibility = steps[0]
    assert eligibility["id"] == "eligibility"
    assert "continue-on-error" not in eligibility
    assert all(
        "steps.eligibility.outputs.state == 'verify'" in step.get("if", "")
        or step.get("if") == "steps.capabilities.outputs.frontend == 'true'"
        for step in steps[1:]
    )
    client = tmp_path / "gh"
    client.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$RECORDED_REQUEST"\n'
        'test "$API_RESULT" = success || exit 1\nprintf "%s\\n" "$PR_METADATA"\n',
        encoding="utf-8",
    )
    client.chmod(0o755)
    output, summary, request = (
        tmp_path / name for name in ("output", "summary", "request")
    )
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-e",
            "-o",
            "pipefail",
            "-c",
            eligibility["run"],
        ],
        env={
            "PATH": str(tmp_path) + os.pathsep + os.defpath,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REPOSITORY": "example/project",
            "PR_NUMBER": "272",
            "REQUESTED_HEAD": "a" * 40,
            "BASE_SHA": "b" * 40,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RECORDED_REQUEST": str(request),
            "API_RESULT": "success" if metadata is not None else "failure",
            "PR_METADATA": "\t".join(metadata or ()),
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert (result.returncode == 0) is (expected is not None), result.stderr
    if expected is None:
        assert not output.exists()
    else:
        assert output.read_text() == f"state={expected}\n"
    if event == "pull_request":
        assert request.read_text().splitlines()[:2] == [
            "api",
            "repos/example/project/pulls/272",
        ]
        assert summary.exists() is (expected is not None)
    else:
        assert not request.exists()


def test_fast_paths_have_no_hidden_complete_gate_or_unconditional_frontend_setup() -> (
    None
):
    workflow = _workflow()
    full_targets = {
        "backend-check",
        "tooling-check",
        "release-check",
        "build-release",
        "assemble-release",
        "test-integration",
        "test-python-projects",
        "frontend-check",
    }
    for job_name, job in workflow["jobs"].items():
        if job_name == "fast":
            assert job["if"] == "needs.admit.outputs.route == 'fast'"
            assert job["with"]["fast"] is True
            continue
        for step in job["steps"]:
            words = shlex.split(step.get("run", ""), comments=True)
            assert not full_targets.intersection(words)
            assert words[:2] != ["make", "init"]
            if step.get("uses", "").startswith("actions/setup-node@") or words[:2] == [
                "make",
                "frontend-install",
            ]:
                assert step["if"] == (
                    "steps.capabilities.outputs.frontend == 'true'"
                    if job_name == "admit"
                    else "needs.admit.outputs.frontend == 'true'"
                    if job_name in {"static", "behavioral"}
                    else "steps.static-capability.outputs.frontend == 'true'"
                )
    for command in _make_commands(["check", "merge-check"]):
        assert not full_targets.intersection(command)


def test_static_project_preparation_precedes_observation_without_granting_proof() -> (
    None
):
    workflow = _workflow()
    steps = workflow["jobs"]["admit"]["steps"]
    capabilities = next(step for step in steps if step.get("id") == "capabilities")
    setup = next(
        step for step in steps if step.get("uses", "").startswith("actions/setup-node@")
    )
    install = next(step for step in steps if step.get("run") == "make frontend-install")
    selection = next(step for step in steps if step.get("id") == "selection")
    assert "--prepare-capabilities" in capabilities["run"]
    assert (
        steps.index(capabilities)
        < steps.index(setup)
        < steps.index(install)
        < steps.index(selection)
    )
    gate_steps = _merge_aggregate()["steps"]
    request = next(step for step in gate_steps if step.get("id") == "static-capability")
    preparation = next(
        step for step in gate_steps if "--prepare-static-project" in step.get("run", "")
    )
    gate_setup = next(
        step
        for step in gate_steps
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    final = next(
        step
        for step in gate_steps
        if step.get("name") == "Independently validate untrusted candidate evidence"
    )
    assert request["if"] == "needs.verify.outputs.static_project == 'true'"
    assert (
        "trusted-base/backend/src/oh_goon/repository_tooling/verification_gate_control.py"
        in preparation["run"]
    )
    assert (
        gate_steps.index(request)
        < gate_steps.index(gate_setup)
        < gate_steps.index(preparation)
        < gate_steps.index(final)
    )
    assert final["if"] == "steps.route.outputs.route == 'selected'"
    assert "--prepare-static-project" not in final["run"]
    assert setup["with"]["node-version"] == gate_setup["with"]["node-version"]


@pytest.mark.parametrize("job_name", ["admit", "static", "behavioral"])
def test_selected_proof_prepares_the_original_native_python_build_environment(
    job_name: str,
) -> None:
    native = next(
        command
        for command in _make_commands(["backend-install"])
        if command[:2] == ["uv", "sync"]
    )
    steps = _workflow()["jobs"][job_name]["steps"]
    preparations = [
        (index, step, shlex.split(step.get("run", "")))
        for index, step in enumerate(steps)
        if shlex.split(step.get("run", ""))[:2] == ["uv", "sync"]
    ]
    ((index, preparation, hosted),) = preparations
    native_groups = {
        native[position + 1]
        for position, value in enumerate(native)
        if value == "--group"
    }
    hosted_groups = {
        hosted[position + 1]
        for position, value in enumerate(hosted)
        if value == "--group"
    }
    assert "build" in native_groups and hosted_groups == native_groups
    assert (
        hosted[hosted.index("--project") + 1] == native[native.index("--project") + 1]
    )
    assert "--frozen" in hosted
    if job_name == "admit":
        assert (
            preparation["if"]
            == "steps.eligibility.outputs.state == 'verify' && steps.route.outputs.route == 'selected'"
        )
        assert index < next(
            position
            for position, step in enumerate(steps)
            if step.get("id") == "selection"
        )
        return
    assert "if" not in preparation
    assert index < next(
        position
        for position, step in enumerate(steps)
        if "--execute" in shlex.split(step.get("run", ""))
    )
    execution = next(
        shlex.split(step["run"])
        for step in steps
        if "--execute" in shlex.split(step.get("run", ""))
    )
    assert execution[execution.index("--workers") + 1] == "4"


def _candidate_git(checkout: Path, *arguments: str) -> str:
    git = shutil.which("git", path=os.defpath)
    assert git is not None
    return subprocess.run(
        [git, "-C", str(checkout), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()


def _commit_candidate(checkout: Path) -> str:
    _candidate_git(checkout, "add", ".")
    _candidate_git(
        checkout,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "source fixture",
    )
    return _candidate_git(checkout, "rev-parse", "HEAD")


@pytest.fixture
def candidate_checkout(tmp_path: Path) -> tuple[Path, str, str]:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _candidate_git(checkout, "init", "-q")
    readme = checkout / "README.md"
    for index, text in enumerate(("Original source.\n", "Candidate source.\n")):
        readme.write_text(text, encoding="utf-8")
        if index:
            (checkout / "generated").mkdir()
            (checkout / "generated/contract.ts").touch()
            (checkout / "name with a space.py").touch()
        candidate = _commit_candidate(checkout)
    base = _candidate_git(checkout, "rev-parse", "HEAD^")
    return checkout, base, candidate


@pytest.mark.process
@pytest.mark.parametrize(
    ("mode", "admission_status"),
    [("focused", 0), ("merge", 0), ("merge", 2), ("merge", 17), ("merge", 124)],
)
def test_candidate_admission_passes_mode_and_stops_setup_after_rejection(
    tmp_path: Path,
    candidate_checkout: tuple[Path, str, str],
    mode: str,
    admission_status: int,
) -> None:
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    checkout, base, candidate = candidate_checkout
    scripts = checkout / "scripts"
    scripts.mkdir()
    (scripts / "development_test_resources.sh").write_text(
        '#!/bin/sh\nexec "$@"\n', encoding="utf-8"
    )
    binaries = tmp_path / "bin"
    binaries.mkdir()
    uv = binaries / "uv"
    uv.write_text(
        '#!/bin/sh\nprintf "%s\\0" "$@" > "$ADMISSION_ARGUMENTS"\n'
        'exit "$ADMISSION_STATUS"\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir(mode=0o700)
    recorded, environment_file = tmp_path / "arguments", tmp_path / "github-env"
    post_admission = tmp_path / "post-admission-setup"
    proof = _workflow()["jobs"]["admit"]
    step = next(value for value in proof["steps"] if value.get("id") == "selection")
    assert (
        step["if"]
        == "steps.eligibility.outputs.state == 'verify' && steps.route.outputs.route == 'selected'"
    )
    assert "continue-on-error" not in step
    # A later setup effect must not start after this real admission step fails.
    command = step["run"] + '\nprintf prepared > "$POST_ADMISSION_SETUP"\n'
    requested_head = "$(touch injected); `touch injected`"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", command],
        cwd=checkout,
        env={
            "PATH": str(binaries) + os.pathsep + os.defpath,
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_ENV": str(environment_file),
            "GITHUB_OUTPUT": str(tmp_path / "github-output"),
            "BASE_SHA": base,
            "GITHUB_SHA": candidate,
            "REQUESTED_HEAD": requested_head,
            "VERIFY_MODE": mode,
            "ADMISSION_ARGUMENTS": str(recorded),
            "ADMISSION_STATUS": str(admission_status),
            "POST_ADMISSION_SETUP": str(post_admission),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == admission_status, result.stderr
    assert post_admission.exists() is (admission_status == 0)
    assert not (checkout / "injected").exists()
    arguments = recorded.read_bytes().decode().split("\0")[:-1]
    assert arguments[:7] == [
        "run",
        "--offline",
        "--frozen",
        "--no-sync",
        "--project",
        "backend",
        "oh-goon-verify-change",
    ]
    assert "--mode" in arguments, "admission must receive the requested proof mode"
    for flag, value in (
        ("--base", base),
        ("--candidate", candidate),
        ("--head", requested_head),
        ("--mode", mode),
    ):
        assert arguments[arguments.index(flag) + 1] == value
    control = Path(environment_file.read_text().strip().removeprefix("CONTROL_DIR="))
    assert control.parent == runner_temp and control.is_dir()
    assert arguments[arguments.index("--plan") + 1] == str(control / "plan.json")


def test_manual_replay_cannot_publish_the_required_merge_check_name() -> None:
    # GitHub owns expression evaluation and required-status matching. Keep the
    # caller-selected replay base outside the required PR status namespace.
    assert _merge_aggregate()["name"] == (
        "${{ github.event_name == 'push' && 'merge-not-applicable'"
        " || github.event_name == 'workflow_dispatch' && 'replay-feedback'"
        " || needs.admit.outputs.eligibility == 'deferred' && 'verification-deferred' || 'merge-gate' }}"
    )


@pytest.mark.process
@pytest.mark.parametrize(
    "result", ["success", "failure", "cancelled", "skipped", "", "neutral"]
)
def test_required_aggregate_rejects_every_non_success_dependency(
    tmp_path: Path, result: str
) -> None:
    aggregate = _merge_aggregate()
    assert "always()" in aggregate["if"]
    assert "continue-on-error" not in aggregate
    guard = aggregate["steps"][0]
    assert "continue-on-error" not in guard and "if" not in guard
    assert {
        key: value
        for key, value in guard["env"].items()
        if value.endswith(".result }}")
    } == {
        "PROOF_RESULT": "${{ needs.verify.result }}",
        "ADMISSION": "${{ needs.admit.result }}",
        "FAST_RESULT": "${{ needs.fast.result }}",
    }
    for route in ("selected", "fast"):
        env = {
            "ADMISSION": "success",
            "ROUTE": route,
            "PROOF_ARTIFACT_ID": "13339619478",
            "FAST_RESULT": "success" if route == "fast" else "skipped",
            "PROOF_RESULT": "success" if route == "selected" else "skipped",
        }
        for key in ("ADMISSION", "PROOF_RESULT", "FAST_RESULT", "ROUTE"):
            observed = subprocess.run(
                ["bash", "-e", "-o", "pipefail", "-c", guard["run"]],
                cwd=tmp_path,
                env={**env, key: result},
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert (observed.returncode == 0) == (result == env[key]), (
                route,
                key,
                result,
            )


@pytest.mark.process
@pytest.mark.parametrize("exit_code", [0, 17, 124])
def test_merge_control_uses_only_the_trusted_base_and_keeps_its_failure(
    tmp_path: Path, exit_code: int
) -> None:
    job = _merge_aggregate()
    steps = [
        step
        for step in job["steps"]
        if step.get("name") == "Independently validate untrusted candidate evidence"
    ]
    assert len(steps) == 1
    step = steps[0]
    assert "continue-on-error" not in step
    assert step["if"] == "steps.route.outputs.route == 'selected'"
    assert "${{" not in step["run"]
    checkouts = [
        value["with"]
        for value in job["steps"]
        if value.get("uses", "").startswith("actions/checkout@")
    ]
    trusted, candidate = [value["path"] for value in checkouts]
    assert checkouts[0]["ref"] == job["env"]["BASE_SHA"]
    assert checkouts[1]["ref"] == "${{ github.sha }}"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    recorded = tmp_path / "arguments"
    uv = binaries / "uv"
    uv.write_text(
        '#!/bin/sh\nprintf "%s\\0" "$@" > "$RECORDED"\nexit "$CONTROL_STATUS"\n'
    )
    uv.chmod(0o755)
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    head = "a" * 40
    # Evidence fields are data even when an invalid field contains shell syntax.
    base = "$(touch injected); `touch injected`"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={
            "PATH": str(binaries) + os.pathsep + os.defpath,
            "RECORDED": str(recorded),
            "CONTROL_STATUS": str(exit_code),
            "GITHUB_SHA": head,
            "BASE_SHA": base,
            "REQUESTED_HEAD": head,
            "GITHUB_WORKSPACE": str(tmp_path),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == exit_code, result.stderr
    arguments = recorded.read_bytes().decode().split("\0")[:-1]
    assert arguments[:8] == [
        "run",
        "--offline",
        "--frozen",
        "--no-sync",
        "--project",
        f"{trusted}/backend",
        "python",
        "-I",
    ]
    assert (
        arguments[8]
        == f"{trusted}/backend/src/oh_goon/repository_tooling/verification_gate_control.py"
    )
    for flag, value in (
        ("--root", str(tmp_path / candidate)),
        ("--trusted-root", str(tmp_path / trusted)),
        ("--base", base),
        ("--control-base", base),
        ("--candidate", head),
        ("--head", head),
    ):
        assert arguments[arguments.index(flag) + 1] == value
    assert not (tmp_path / "injected").exists()


def _python_ci_example(name: str) -> dict[str, Any]:
    value = yaml.safe_load((ROOT / "examples/python-ci" / name).read_text())
    assert isinstance(value, dict)
    return value


def _python_ci_adapter_step(steps: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    def invokes_adapter(step: dict[str, Any]) -> bool:
        tokens = shlex.split(str(step.get("run", "")), comments=True)
        return any(
            tokens[index : index + 2] == ["examples/python-ci/run.sh", mode]
            for index in range(len(tokens) - 1)
        )

    (selected,) = [step for step in steps if invokes_adapter(step)]
    return selected


def _python_ci_shell_fixture(
    tmp_path: Path, run_status: int, collect_status: int
) -> dict[str, str]:
    workspace = tmp_path / "workload $literal space"
    adapter = workspace / "examples/python-ci/run.sh"
    adapter.parent.mkdir(parents=True)
    records = tmp_path / "adapter-calls"
    records.mkdir()
    adapter.write_text(
        "#!/bin/bash\nset -eu\n"
        'case "$1" in run|collect) ;; *) exit 97 ;; esac\n'
        'printf "%s\\0" "$$" "$PWD" "$@" >> "$ADAPTER_CALLS/$1"\n'
        'case "$1" in run) exit "$RUN_STATUS" ;; collect) exit "$COLLECT_STATUS" ;; esac\n'
    )
    return {
        "PATH": os.defpath,
        "GITHUB_WORKSPACE": str(workspace),
        "CI_PROJECT_DIR": str(workspace),
        "RUNNER_TEMP": str(tmp_path / "runner $(touch injected) space"),
        "OH_GOON_JOB_ROOT": str(tmp_path / "gitlab $literal job"),
        "ADAPTER_CALLS": str(records),
        "RUN_STATUS": str(run_status),
        "COLLECT_STATUS": str(collect_status),
        "AFTER_PHASE": str(tmp_path / "unexpected-continuation"),
    }


def _python_ci_shell_phase(
    command: str, environment: dict[str, str]
) -> tuple[int, int]:
    """Execute an authored shell phase; provider predicates remain provider-owned."""
    bash = shutil.which("bash", path=environment["PATH"])
    assert bash is not None
    events: list[CommandProcessLifecycleEvent] = []
    result = run_command(
        bash,
        "--noprofile",
        "--norc",
        "-e",
        "-o",
        "pipefail",
        "-c",
        command,
        cwd=Path(environment["GITHUB_WORKSPACE"]),
        env=environment,
        timeout=10,
        max_capture_bytes_per_stream=65536,
        require_process_group_quiescence=True,
        process_observer=events.append,
    )
    (started,) = [event for event in events if event.kind == "PROCESS_STARTED"]
    assert started.pid is not None
    assert result.supervisor.final_process_group_quiescent
    return result.returncode, started.pid


def _python_ci_adapter_call(
    environment: dict[str, str], mode: str
) -> tuple[int, str, list[str]]:
    parts = (Path(environment["ADAPTER_CALLS"]) / mode).read_bytes().split(b"\0")
    assert parts[-1] == b""
    return int(parts[0]), parts[1].decode(), [value.decode() for value in parts[2:-1]]


@pytest.mark.process
@pytest.mark.parametrize(
    "run_status,collect_status",
    [(0, 0), (1, 0), (2, 0), (130, 0), (143, 0), (0, 19), (1, 19)],
)
def test_python_ci_github_preserves_native_entry_pid_and_each_phase_failure(
    tmp_path: Path, run_status: int, collect_status: int
) -> None:
    job = _python_ci_example("github-actions.yml")["jobs"]["python"]
    steps = job["steps"]
    run = _python_ci_adapter_step(steps, "run")
    collect = _python_ci_adapter_step(steps, "collect")
    (upload,) = [
        step
        for step in steps
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert steps.index(run) < steps.index(collect) < steps.index(upload)
    for step in (collect, upload):
        assert re.fullmatch(r"\$\{\{\s*always\(\)\s*\}\}|always\(\)", step["if"])
    assert not any(
        value.get("continue-on-error", False) for value in (job, run, collect, upload)
    )
    environment = _python_ci_shell_fixture(tmp_path, run_status, collect_status)
    continuation = '\nprintf returned > "$AFTER_PHASE"\n'
    run_result, entry_pid = _python_ci_shell_phase(
        run["run"] + continuation, environment
    )
    assert run_result == run_status
    run_pid, cwd, arguments = _python_ci_adapter_call(environment, "run")
    assert run_pid == entry_pid
    assert cwd == environment["GITHUB_WORKSPACE"]
    assert arguments == [
        "run",
        environment["RUNNER_TEMP"] + "/oh-goon-tool",
        environment["GITHUB_WORKSPACE"],
        "examples/python-ci/plan.yml",
        environment["RUNNER_TEMP"] + "/oh-goon-ci-state",
    ]
    assert not Path(environment["AFTER_PHASE"]).exists()
    # This invokes the independent authored collection phase even after run failure.
    # GitHub, rather than this test, owns always() and the overall job result.
    collect_result, _ = _python_ci_shell_phase(collect["run"], environment)
    assert collect_result == collect_status
    _, cwd, arguments = _python_ci_adapter_call(environment, "collect")
    assert cwd == environment["GITHUB_WORKSPACE"]
    assert arguments == [
        "collect",
        environment["RUNNER_TEMP"] + "/oh-goon-tool",
        environment["RUNNER_TEMP"] + "/oh-goon-ci-state",
        environment["RUNNER_TEMP"] + "/oh-goon-ci-results",
    ]


@pytest.mark.process
@pytest.mark.parametrize(
    "run_status,collect_status,expected",
    [(0, 0, 0), (1, 0, 1), (2, 0, 2), (143, 0, 143), (0, 19, 19), (1, 19, 1)],
)
def test_python_ci_gitlab_preserves_run_failure_and_failed_collection_after_success(
    tmp_path: Path, run_status: int, collect_status: int, expected: int
) -> None:
    job = _python_ci_example("gitlab-ci.yml")["python"]
    assert job["allow_failure"] is False
    assert job["artifacts"]["when"] == "always"
    environment = _python_ci_shell_fixture(tmp_path, run_status, collect_status)
    result, _ = _python_ci_shell_phase("\n".join(job["script"]), environment)
    assert result == expected
    _, run_cwd, run = _python_ci_adapter_call(environment, "run")
    _, collect_cwd, collect = _python_ci_adapter_call(environment, "collect")
    assert run_cwd == collect_cwd == environment["CI_PROJECT_DIR"]
    assert run == [
        "run",
        environment["OH_GOON_JOB_ROOT"] + "/tool",
        environment["CI_PROJECT_DIR"],
        "examples/python-ci/plan.yml",
        environment["OH_GOON_JOB_ROOT"] + "/state",
    ]
    assert collect == [
        "collect",
        environment["OH_GOON_JOB_ROOT"] + "/tool",
        environment["OH_GOON_JOB_ROOT"] + "/state",
        environment["CI_PROJECT_DIR"] + "/ci-artifacts",
    ]


@pytest.mark.process
def test_python_ci_native_controls_expose_lost_exec_and_failure_masking(
    tmp_path: Path,
) -> None:
    github = _python_ci_example("github-actions.yml")["jobs"]["python"]
    authored_run = _python_ci_adapter_step(github["steps"], "run")["run"]
    continuation = '\nprintf returned > "$AFTER_PHASE"\n'
    baseline = _python_ci_shell_fixture(tmp_path / "native-exec", 0, 0)
    status, entry = _python_ci_shell_phase(authored_run + continuation, baseline)
    assert status == 0 and _python_ci_adapter_call(baseline, "run")[0] == entry
    assert not Path(baseline["AFTER_PHASE"]).exists()
    without_exec = re.sub(r"(?m)^(\s*)exec\s+", r"\1", authored_run, count=1)
    assert without_exec != authored_run
    mutation = _python_ci_shell_fixture(tmp_path / "lost-exec", 0, 0)
    status, entry = _python_ci_shell_phase(without_exec + continuation, mutation)
    assert status == 0 and _python_ci_adapter_call(mutation, "run")[0] != entry
    assert Path(mutation["AFTER_PHASE"]).exists()

    gitlab = "\n".join(_python_ci_example("gitlab-ci.yml")["python"]["script"])
    failed = _python_ci_shell_fixture(tmp_path / "native-failure", 23, 0)
    assert _python_ci_shell_phase(gitlab, failed)[0] == 23
    masked = _python_ci_shell_fixture(tmp_path / "masked-failure", 23, 0)
    assert _python_ci_shell_phase("(\n" + gitlab + "\n) || true\n", masked)[0] == 0


@pytest.mark.process
def test_hosted_scope_uses_git_before_selection_and_refuses_unknown_sources(
    tmp_path: Path,
    candidate_checkout: tuple[Path, str, str],
) -> None:
    workflow = _workflow()
    jobs = workflow["jobs"]
    steps = jobs["admit"]["steps"]
    routing = next(s for s in steps if s.get("id") == "route")
    assert steps.index(routing) < next(
        i
        for i, s in enumerate(steps)
        if s.get("uses", "").startswith("astral-sh/setup-uv@")
    )
    assert (
        next(s for s in jobs["merge-gate"]["steps"] if s.get("id") == "route")["run"]
        == routing["run"]
    )
    owners = json.loads(jobs["fast"]["with"]["targets"])
    assert sorted(owners) == sorted(
        [
            "check-backend-quality",
            "check-tooling-quality",
            "check-frontend-quality",
            "architecture",
            "release-locks-check",
            "check-generated",
            "test-execution-fast",
        ]
    )
    gate = next(
        step for step in jobs["merge-gate"]["steps"] if "TARGETS" in step.get("env", {})
    )
    assert json.loads(gate["env"]["TARGETS"]) == owners
    root, base, candidate = candidate_checkout

    def route(expected: str | None, threshold: int, head: str = base) -> None:
        output = tmp_path / "outputs"
        output.write_text("")
        result = subprocess.run(
            ["bash", "-c", routing["run"]],
            cwd=root,
            capture_output=True,
            timeout=10,
            env={
                "PATH": os.defpath,
                "FAST_SUITE_MIN_PATHS": str(threshold),
                "BASE_SHA": base,
                "GITHUB_SHA": candidate,
                "REQUESTED_HEAD": head,
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            },
        )
        if expected is None:
            assert result.returncode and not output.read_bytes()
        else:
            assert result.returncode == 0, result.stderr
            assert output.read_text().splitlines()[0] == "route=" + expected

    route("selected", 2)
    route("fast", 1)
    route(None, 1, "f" * 40)

    # One counted file already exists alongside Markdown and generated output.
    configured = int(workflow["env"]["FAST_SUITE_MIN_PATHS"])
    for index in range(1, 63):
        (root / f"source-{index}.py").touch()
    candidate = _commit_candidate(root)
    route("selected", configured)
    (root / "last.py").touch()
    candidate = _commit_candidate(root)
    route("fast", configured)
