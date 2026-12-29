from __future__ import annotations

import json
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from oh_goon.repository_tooling.pytest_resource_budget import (
    resolve_pytest_resource_budget,
)

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "scripts/development_test_resources.sh"
pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="native POSIX shell resource wrapper"
)

HARNESS = """
source "$1"
test_cgroup_root=$2
test_cgroup_directory=$3
shift 3
oh_goon_test_cgroup_root() { printf '%s\\n' "$test_cgroup_root"; }
oh_goon_test_cgroup_directory() { printf '%s\\n' "$test_cgroup_directory"; }
oh_goon_test_is_linux() { return 0; }
printf '%s\\n' "$BASHPID" > "$test_cgroup_directory/cgroup.procs"
"""


def _bash() -> str:
    executable = shutil.which("bash")
    assert executable is not None, "native bash is required for the shell wrapper tests"
    return executable


@pytest.fixture
def cgroup(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "cgroup"
    directory = root / "app.slice/test.scope"
    directory.mkdir(parents=True)
    (root / "cgroup.controllers").write_text("cpu io memory pids\n")
    (directory / "cpu.max").write_text("max 100000\n")
    return root, directory


def _native_runner(tmp_path: Path, status: int = 0) -> tuple[Path, Path]:
    directory = tmp_path / "bin"
    directory.mkdir()
    calls = tmp_path / "systemd-arguments"
    runner = directory / "systemd-run"
    runner.write_text(
        "#!/bin/sh\n"
        f'printf \'%s\\n\' "$OH_GOON_TEST_CPUS" "$@" > {shlex.quote(str(calls))}\n'
        f"exit {status}\n"
    )
    runner.chmod(0o755)
    return directory, calls


def _environment(
    cpus: str | None, path: Path | None = None, profile: str | None = None
) -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop("OH_GOON_TEST_CPUS", None)
    environment.pop("OH_GOON_LOCAL_TEST_PROFILE", None)
    if cpus is not None:
        environment["OH_GOON_TEST_CPUS"] = cpus
    if profile is not None:
        environment["OH_GOON_LOCAL_TEST_PROFILE"] = profile
    if path is not None:
        environment["PATH"] = str(path)
    return environment


def _make_verification(
    tmp_path: Path, target: str, cpus: str, workload: str
) -> subprocess.CompletedProcess[str]:
    # Observe the real Make recipe at its uv boundary without recursively running CI.
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\n" + workload + "\n", encoding="utf-8")
    uv.chmod(0o755)
    environment = _environment(None)
    for key in ("MAKEFLAGS", "MAKEOVERRIDES", "MFLAGS", "GNUMAKEFLAGS"):
        environment.pop(key, None)
    environment["PATH"] = os.pathsep.join((str(tmp_path), environment["PATH"]))

    return subprocess.run(
        ["make", "-s", target, f"OH_GOON_TEST_CPUS={cpus}"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("target", ["change-check", "merge-check"])
def test_standalone_verification_admits_cpu_budget_before_uv(
    tmp_path: Path, target: str
) -> None:
    marker = tmp_path / "uv.started"
    workload = 'printf "%s\\n" "$OH_GOON_TEST_CPUS" >> "$0.started"'
    control = _make_verification(tmp_path, target, "0", workload)
    assert control.returncode == 0, control.stderr
    assert marker.read_text().splitlines() == ["0"]
    refused = _make_verification(tmp_path, target, "invalid", workload)
    assert refused.returncode != 0
    assert "TEST CPU CONFIGURATION ERROR" in refused.stderr
    assert marker.read_text().splitlines() == ["0"]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux cgroup v2")
@pytest.mark.process
@pytest.mark.native_resources
@pytest.mark.no_resume
def test_change_check_scopes_nested_python_and_node(tmp_path: Path) -> None:
    caller = resolve_pytest_resource_budget(1)
    assert caller.cgroups, caller.cgroup_observation_status
    original = caller.cgroups[0].path
    # Sample while all three processes are live. A configured worker count
    # cannot prove kernel enforcement or membership of the two ancestors.
    probe = tmp_path / "probe.py"
    probe.write_text(
        """import json
import os
import subprocess
import sys
from pathlib import Path

from oh_goon.repository_tooling.pytest_resource_budget import resolve_pytest_resource_budget

if len(sys.argv) == 1:
    node = '''
        const { execFileSync } = require('node:child_process');
        const [python, script] = process.argv.slice(1);
        execFileSync(python, ['-I', script, String(process.ppid)], {stdio: 'inherit'});
    '''
    subprocess.run(['node', '-e', node, sys.executable, __file__], check=True)
else:
    budget = resolve_pytest_resource_budget(1)
    assert budget.cgroups, budget.cgroup_observation_status
    leaf = Path(budget.cgroups[0].path)
    members = set((leaf / 'cgroup.procs').read_text().split())
    assert {str(os.getpid()), str(os.getppid()), sys.argv[1]} <= members
    print(json.dumps([str(leaf), budget.cgroup_cpu_capacity]))
""",
        encoding="utf-8",
    )
    workload = "exec " + shlex.join([sys.executable, "-I", str(probe)])
    control = _make_verification(tmp_path, "change-check", "0", workload)
    assert control.returncode == 0, control.stderr
    assert json.loads(control.stdout) == [original, caller.cgroup_cpu_capacity]

    limited = _make_verification(tmp_path, "change-check", "2", workload)
    assert limited.returncode == 0, limited.stderr
    scope, capacity = json.loads(limited.stdout)
    assert capacity is not None and 0 < capacity <= 2
    assert resolve_pytest_resource_budget(1).cgroups[0].path == original
    if caller.cgroup_cpu_capacity is not None and caller.cgroup_cpu_capacity <= 2:
        assert scope == original
    else:
        assert scope != original
        deadline = time.monotonic() + 5
        while Path(scope).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not Path(scope).exists()


def _command(cgroup: tuple[Path, Path], *arguments: str, setup: str = "") -> list[str]:
    root, directory = cgroup
    return [
        _bash(),
        "-c",
        HARNESS + setup + '\noh_goon_test_resources_main "$@"\n',
        "_oh_goon_test_resources",
        str(WRAPPER),
        str(root),
        str(directory),
        *arguments,
    ]


def _run(
    tmp_path: Path,
    cgroup: tuple[Path, Path],
    *arguments: str,
    cpus: str | None = "2",
    path: Path | None = None,
    setup: str = "",
    profile: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _command(cgroup, *arguments, setup=setup),
        cwd=tmp_path,
        env=_environment(cpus, path, profile),
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize("cpus", ["", "-1", "1.5", "4097", "9" * 30, "two"])
def test_invalid_cpu_budget_fails_before_native_scope_or_workload(
    tmp_path: Path, cgroup: tuple[Path, Path], cpus: str
) -> None:
    binary, calls = _native_runner(tmp_path)
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        cpus=cpus,
        path=binary,
    )

    assert result.returncode == 2
    assert "CONFIGURATION ERROR" in result.stderr
    assert not calls.exists()
    assert not marker.exists()


@pytest.mark.parametrize("cpus", [None, "0", "0000"])
def test_unconfigured_or_zero_preserves_io_and_exit(
    tmp_path: Path, cpus: str | None
) -> None:
    result = subprocess.run(
        [
            _bash(),
            str(WRAPPER),
            "/bin/sh",
            "-c",
            'IFS= read -r payload; printf "%s|%s|%s|%s" "$OH_GOON_TEST_CPUS" "$PWD" "$1" "$payload"; '
            "printf workload-error >&2; exit 23",
            "sh",
            "literal $() argument with spaces",
        ],
        cwd=tmp_path,
        env=_environment(cpus, tmp_path / "no-tools"),
        input="input payload\n",
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 23
    assert (
        result.stdout == f"0|{tmp_path}|literal $() argument with spaces|input payload"
    )
    assert "workload-error" in result.stderr
    assert "no configured limit" in result.stderr


@pytest.mark.parametrize("cpus,resolved", [("2", "2"), ("0004", "4"), ("4096", "4096")])
def test_native_scope_receives_resolved_budget_and_exact_command_arguments(
    tmp_path: Path, cgroup: tuple[Path, Path], cpus: str | None, resolved: str
) -> None:
    binary, calls = _native_runner(tmp_path)
    arguments = ("/test/command with spaces", "literal $()", "--option=value")

    result = _run(tmp_path, cgroup, *arguments, cpus=cpus, path=binary)

    assert result.returncode == 0, result.stderr
    forwarded = calls.read_text().splitlines()
    assert forwarded[:9] == [
        resolved,
        "--user",
        "--scope",
        "--slice=app.slice",
        "-p",
        f"CPUQuota={int(resolved) * 100}%",
        "-p",
        "CPUWeight=20",
        "--",
    ]
    assert forwarded[10:] == [
        str(WRAPPER),
        "--oh-goon-cgroup-child",
        resolved,
        "--",
        *arguments,
    ]
    assert "verified" not in result.stderr


@pytest.mark.parametrize("ancestor", [False, True])
def test_verified_existing_cpu_quota_avoids_nested_scopes(
    tmp_path: Path, cgroup: tuple[Path, Path], ancestor: bool
) -> None:
    _, directory = cgroup
    limited = directory.parent if ancestor else directory
    (limited / "cpu.max").write_text("150000 100000\n")
    binary, calls = _native_runner(tmp_path)

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        'printf "%s" "$OH_GOON_TEST_CPUS"; exit 17',
        path=binary,
    )

    assert result.returncode == 17
    assert result.stdout == "2"
    assert "verified inherited cgroup quota" in result.stderr
    assert not calls.exists()


def test_receiving_child_uses_resolved_argument_and_verifies_native_quota(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text("100000 100000\n")

    result = _run(
        tmp_path,
        cgroup,
        "--oh-goon-cgroup-child",
        "1",
        "--",
        "/bin/sh",
        "-c",
        'printf "%s" "$OH_GOON_TEST_CPUS"',
        cpus="invalid ambient default",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "1"


@pytest.mark.parametrize("limit", ["max 100000", "200001 100000", "200000 0", "broken"])
def test_receiving_child_refuses_unproven_quota_even_with_an_ambient_scope_claim(
    tmp_path: Path, cgroup: tuple[Path, Path], limit: str
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text(limit + "\n")
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "--oh-goon-cgroup-child",
        "2",
        "--",
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        setup="export OH_GOON_TEST_CPU_SCOPE=1",
        cpus="0",
    )

    assert result.returncode == 3
    assert "UNENFORCED" in result.stderr
    assert not marker.exists()


@pytest.mark.parametrize("unavailable", ["platform", "controller", "systemd"])
def test_unavailable_native_quota_fails_before_work_without_fallback(
    tmp_path: Path, cgroup: tuple[Path, Path], unavailable: str
) -> None:
    root, _ = cgroup
    binary, calls = _native_runner(tmp_path)
    setup = ""
    if unavailable == "platform":
        setup = "oh_goon_test_is_linux() { return 1; }"
    elif unavailable == "controller":
        (root / "cgroup.controllers").write_text("io memory pids\n")
    else:
        binary = tmp_path / "missing-tools"

    result = _run(
        tmp_path, cgroup, "/bin/sh", "-c", "printf started", path=binary, setup=setup
    )

    assert result.returncode == 3
    assert "UNENFORCED" in result.stderr
    assert result.stdout == ""
    assert not calls.exists()


def test_failed_native_scope_preserves_failure_and_never_starts_workload(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    binary, calls = _native_runner(tmp_path, status=19)
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        path=binary,
    )

    assert result.returncode == 19
    assert calls.is_file()
    assert not marker.exists()
    assert "verified" not in result.stderr


def test_unrelated_cgroup_leaf_cannot_supply_an_inherited_quota(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text("100000 100000\n")
    binary, calls = _native_runner(tmp_path)

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        "printf started",
        path=binary,
        setup='printf "0\\n" > "$test_cgroup_directory/cgroup.procs"',
    )

    assert result.returncode == 3
    assert "does not prove membership" in result.stderr
    assert result.stdout == ""
    assert not calls.exists()


def test_native_scope_transports_the_strictest_private_caller_task_limit(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    root, directory = cgroup
    nested = directory / "nested.scope"
    nested.mkdir()
    (nested / "cpu.max").write_text("max 100000\n")
    (nested / "pids.max").write_text("70685\n")
    (directory / "pids.max").write_text("4096\n")
    (directory.parent / "pids.max").write_text("2048\n")
    binary, calls = _native_runner(tmp_path)

    result = _run(tmp_path, (root, nested), "/bin/true", path=binary)

    assert result.returncode == 0, result.stderr
    forwarded = calls.read_text().splitlines()
    assert forwarded[8:11] == ["-p", "TasksMax=4096", "--"]
    assert forwarded[-7:] == [
        str(WRAPPER),
        "--oh-goon-cgroup-child",
        "2",
        "--tasks-max",
        "4096",
        "--",
        "/bin/true",
    ]


@pytest.mark.parametrize(
    "native_limit,expected", [("max", 3), ("4097", 3), ("4096", 0), ("2048", 0)]
)
def test_receiving_child_verifies_the_transported_native_task_ceiling(
    tmp_path: Path, cgroup: tuple[Path, Path], native_limit: str, expected: int
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text("200000 100000\n")
    (directory / "pids.max").write_text(native_limit + "\n")

    result = _run(
        tmp_path,
        cgroup,
        "--oh-goon-cgroup-child",
        "2",
        "--tasks-max",
        "4096",
        "--",
        "/bin/sh",
        "-c",
        "printf started",
    )

    assert result.returncode == expected, result.stderr
    if expected:
        assert result.stdout == ""
        assert "resolved task limit" in result.stderr
    else:
        assert result.stdout == "started"


@pytest.mark.parametrize(
    "control,value",
    [
        ("memory.max", "268435456"),
        ("memory.high", "268435456"),
        ("memory.swap.max", "0"),
        ("memory.swap.high", "0"),
        ("memory.zswap.max", "0"),
    ],
)
@pytest.mark.parametrize("private_parent", [False, True])
def test_private_memory_ceiling_refuses_scope_movement_before_work(
    tmp_path: Path,
    cgroup: tuple[Path, Path],
    control: str,
    value: str,
    private_parent: bool,
) -> None:
    root, directory = cgroup
    if private_parent:
        nested = directory / "nested.scope"
        nested.mkdir()
        (nested / "cpu.max").write_text("max 100000\n")
        cgroup = root, nested
    (directory / control).write_text("max\n")
    binary, calls = _native_runner(tmp_path)

    baseline = _run(tmp_path, cgroup, "/bin/true", path=binary)
    assert baseline.returncode == 0, baseline.stderr
    assert calls.exists()
    calls.unlink()
    (directory / control).write_text(value + "\n")

    result = _run(tmp_path, cgroup, "/bin/sh", "-c", "printf started", path=binary)

    assert result.returncode == 3
    assert f"{control} constraint" in result.stderr
    assert result.stdout == ""
    assert not calls.exists()


def test_shared_memory_pressure_limits_do_not_prevent_native_cpu_scope(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    _, directory = cgroup
    (directory.parent / "memory.high").write_text("268435456\n")
    (directory.parent / "memory.swap.max").write_text("0\n")
    binary, calls = _native_runner(tmp_path)

    result = _run(tmp_path, cgroup, "/bin/true", path=binary)

    assert result.returncode == 0, result.stderr
    assert calls.exists()


def test_inherited_cpu_quota_keeps_private_memory_and_task_constraints_in_place(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text("200000 100000\n")
    (directory / "memory.max").write_text("268435456\n")
    (directory / "memory.high").write_text("134217728\n")
    (directory / "memory.swap.max").write_text("0\n")
    (directory / "memory.swap.high").write_text("0\n")
    (directory / "memory.zswap.max").write_text("0\n")
    (directory / "pids.max").write_text("128\n")
    binary, calls = _native_runner(tmp_path)

    result = _run(tmp_path, cgroup, "/bin/sh", "-c", "printf started", path=binary)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "started"
    assert not calls.exists()


@pytest.mark.process
@pytest.mark.parametrize("cpus,profile", [("0", None), ("2", None), (None, "ram")])
def test_exec_preserves_process_identity_and_sigint_for_owned_descendants(
    tmp_path: Path, cgroup: tuple[Path, Path], cpus: str | None, profile: str | None
) -> None:
    _, directory = cgroup
    (directory / "cpu.max").write_text("200000 100000\n")
    program = (
        "import os,subprocess,sys\n"
        "child=subprocess.Popen([sys.executable,'-S','-c','import time; time.sleep(30)'])\n"
        "try:\n"
        " print(os.getpid(), child.pid, flush=True)\n"
        " child.wait()\n"
        "except KeyboardInterrupt:\n"
        " child.wait(timeout=5)\n"
        " print('descendant-closed', flush=True)\n"
        " raise SystemExit(130)\n"
    )
    process = subprocess.Popen(
        _command(cgroup, sys.executable, "-S", "-c", program),
        cwd=tmp_path,
        env=_environment(cpus, profile=profile),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert process.stdout is not None
        ready, _, _ = select.select([process.stdout], [], [], 10)
        assert ready
        parent_pid, _child_pid = map(int, process.stdout.readline().split())
        assert parent_pid == process.pid
        os.killpg(process.pid, signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 130, stderr
        assert "descendant-closed" in stdout
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()


@pytest.mark.parametrize("cpus,resolved", [(None, "2"), ("0003", "3")])
def test_ram_profile_transports_default_or_positive_override_to_native_scope(
    tmp_path: Path, cgroup: tuple[Path, Path], cpus: str | None, resolved: str
) -> None:
    binary, calls = _native_runner(tmp_path)
    arguments = ("/selected/workload", "literal $() argument")

    result = _run(tmp_path, cgroup, *arguments, cpus=cpus, path=binary, profile="ram")

    assert result.returncode == 0, result.stderr
    forwarded = calls.read_text().splitlines()
    assert forwarded[0] == resolved
    assert f"CPUQuota={int(resolved) * 100}%" in forwarded
    assert forwarded[10:] == [
        str(WRAPPER),
        "--oh-goon-cgroup-child",
        resolved,
        "--local-test-profile",
        "ram",
        "--",
        *arguments,
    ]
    assert "verified" not in result.stderr


@pytest.mark.parametrize(
    "profile,cpus",
    [("unknown", None), ("RAM", None), ("ram", "0"), ("ram", "0000")],
)
def test_invalid_local_profile_or_unlimited_ram_budget_refuses_before_effects(
    tmp_path: Path, cgroup: tuple[Path, Path], profile: str, cpus: str | None
) -> None:
    binary, calls = _native_runner(tmp_path)
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        cpus=cpus,
        path=binary,
        profile=profile,
    )

    assert result.returncode == 2
    assert "PROFILE CONFIGURATION ERROR" in result.stderr
    assert not calls.exists() and not marker.exists()


def test_ram_profile_does_not_fall_back_when_native_cpu_control_is_unavailable(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    root, _directory = cgroup
    (root / "cgroup.controllers").write_text("memory pids\n")
    binary, calls = _native_runner(tmp_path)
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        cpus=None,
        path=binary,
        profile="ram",
    )

    assert result.returncode == 3
    assert "UNENFORCED" in result.stderr
    assert not calls.exists() and not marker.exists()


def test_receiving_ram_child_uses_the_transported_positive_cpu_budget(
    tmp_path: Path, cgroup: tuple[Path, Path]
) -> None:
    _root, directory = cgroup
    (directory / "cpu.max").write_text("200000 100000\n")

    result = _run(
        tmp_path,
        cgroup,
        "--oh-goon-cgroup-child",
        "3",
        "--local-test-profile",
        "ram",
        "--",
        "/bin/sh",
        "-c",
        'printf "%s|%s" "$OH_GOON_TEST_CPUS" "$OH_GOON_LOCAL_TEST_PROFILE"',
        cpus="invalid ambient default",
        profile="ram",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "3|ram"


@pytest.mark.parametrize(
    "profile,transported",
    [
        ("ram", ()),
        (None, ("--local-test-profile", "ram")),
        ("ram", ("--local-test-profile", "unknown")),
    ],
)
def test_receiving_child_refuses_missing_or_changed_resolved_profile_before_work(
    tmp_path: Path,
    cgroup: tuple[Path, Path],
    profile: str | None,
    transported: tuple[str, ...],
) -> None:
    binary, calls = _native_runner(tmp_path)
    marker = tmp_path / "started"

    result = _run(
        tmp_path,
        cgroup,
        "--oh-goon-cgroup-child",
        "2",
        *transported,
        "--",
        "/bin/sh",
        "-c",
        'printf started > "$1"',
        "sh",
        str(marker),
        cpus=None,
        path=binary,
        profile=profile,
    )

    assert result.returncode == 2
    assert "PROFILE CONFIGURATION ERROR" in result.stderr
    assert not calls.exists() and not marker.exists()


@pytest.mark.parametrize(
    "native_settings",
    [
        {},
        {"NODE_COMPILE_CACHE": "caller cache"},
        {"NODE_COMPILE_CACHE": ""},
        {"NODE_DISABLE_COMPILE_CACHE": "1"},
    ],
)
def test_nested_ram_wrappers_preserve_native_budget_source_environment_and_io(
    tmp_path: Path, cgroup: tuple[Path, Path], native_settings: dict[str, str]
) -> None:
    _root, directory = cgroup
    (directory / "cpu.max").write_text("200000 100000\n")
    binary, calls = _native_runner(tmp_path)
    selected = {
        "OH_GOON_CALLER_SOURCE_REVISION": "sha256:" + "a" * 64,
        "OH_GOON_DB": str(tmp_path / "selected.sqlite3"),
        "OH_GOON_LEAGUE_FILE": str(tmp_path / "selected-league.json"),
        "OH_GOON_SQLITE_JOURNAL_MODE": "DELETE",
        **native_settings,
        "TMPDIR": "/selected/disk/temp",
        "HOME": "/selected/home",
        "XDG_CACHE_HOME": "/selected/cache",
    }
    environment = _environment(None, binary, "ram") | selected
    program = (
        "import json,os,sys; "
        "print(json.dumps({'cpus':os.environ['OH_GOON_TEST_CPUS'],"
        "'profile':os.environ['OH_GOON_LOCAL_TEST_PROFILE'],'cwd':os.getcwd(),"
        "'literal':sys.argv[1],'input':sys.stdin.read(),"
        f"'selected':{{key:os.environ[key] for key in {tuple(selected)!r}}}}})); "
        "sys.stderr.write('original-workload-error\\n'); sys.exit(17)"
    )
    inner = _command(
        cgroup, sys.executable, "-S", "-c", program, "literal $() argument"
    )

    result = subprocess.run(
        _command(cgroup, *inner),
        cwd=tmp_path,
        env=environment,
        input="original input\n",
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 17, result.stderr
    assert json.loads(result.stdout) == {
        "cpus": "2",
        "profile": "ram",
        "cwd": str(tmp_path),
        "literal": "literal $() argument",
        "input": "original input\n",
        "selected": selected,
    }
    assert "original-workload-error" in result.stderr
    assert not calls.exists()
