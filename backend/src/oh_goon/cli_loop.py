"""``oh-goon loop verify``: nested verify-fix loop over fresh admissions.

Each iteration admits one ordinary ``oh-goon run`` (never a replay).
The inner loop reruns while its deadline remains; the outer loop
starts a fresh inner deadline while the campaign deadline remains.
The native harness only ever executes one admitted Step.

A rejected admission is not a verify failure: re-running the same
unchanged configuration cannot succeed, so the loop stops and
reports the rejection instead of spinning. Inner-deadline expiry
kills the whole Run process group, never just the direct child, so
a native agent server cannot outlive its Step deadline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from oh_goon.services.verify_fix_loop import VerifyFixBudget, decide_verify_fix


def _oh_goon_executable() -> str:
    found = shutil.which("oh-goon")
    if found:
        return found
    argv0 = Path(sys.argv[0]).resolve()
    if argv0.name.startswith("oh-goon"):
        return str(argv0)
    raise SystemExit("oh-goon executable not found on PATH")


def _run_once(executable: str, configuration: Path, timeout: float) -> dict[str, object]:
    process = subprocess.Popen(
        [executable, "run", str(configuration), "--no-input", "--json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=max(1.0, timeout))
    except subprocess.TimeoutExpired:
        # Inner deadline expired mid-Run: kill the whole process
        # group so native agent servers cannot outlive the Step.
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait()
        return {"status": "timeout", "fleet_run_id": None}
    if process.returncode is not None and process.returncode < 0:
        # The Run process was killed by a signal: this is an
        # interruption, not an admission rejection. The Run may
        # remain unsettled in durable state until reconciled.
        return {
            "status": "interrupted",
            "fleet_run_id": None,
            "signal": -process.returncode,
        }
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError:
        return {"status": "error", "fleet_run_id": None, "stderr": stderr[:2000]}
    return parsed if isinstance(parsed, dict) else {"status": "error", "fleet_run_id": None}


def _verify_step_passed(executable: str, fleet_run_id: str, verify_step: str) -> bool:
    try:
        result = subprocess.run(
            [executable, "runs", "steps", fleet_run_id, "--json"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    if not isinstance(report, dict):
        return False
    for repository in report.get("repositories", []):
        for step in repository.get("steps", []):
            if step.get("step_id") == verify_step:
                return bool(step.get("status") == "PASSED")
    return False


_DETACH_ENVIRONMENT = (
    "PATH",
    "HOME",
    "OH_GOON_DB",
    "OH_GOON_LEAGUE_FILE",
    "OH_GOON_PROVIDERS_FILE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
)


def _loop_unit_name(args: argparse.Namespace) -> str:
    """Deterministic unit identity for one detached loop admission."""
    digest = hashlib.sha256(
        f"{args.configuration}|{args.verify_step}|{args.outer_seconds}|{args.inner_seconds}".encode()
    ).hexdigest()[:12]
    return f"oh-goon-loop-{digest}"


def _admit_detached_unit(
    *,
    unit: str,
    child: list[str],
    as_json: bool,
    label: str,
    continuation: str,
    fleet_run_id: str | None = None,
) -> int:
    """Admit one detached child under a named ``systemd --user`` unit.

    This is the single systemd detachment owner shared by detached
    loops and detached single Runs. Admission is fail-closed: without
    ``systemd-run`` the child is not started foreground as a silent
    fallback. A successful ``systemd-run`` proves only service
    admission; the detached child still has to admit its Run. When
    the caller allocated the canonical Run identity before launch
    (single Runs), the report returns that exact identity so the
    caller can observe immediately without discovery inference.
    """
    systemd_run = shutil.which("systemd-run")
    if systemd_run is None:
        print(
            f"{label} --detach requires systemd-run; refusing to run foreground as a fallback",
            file=sys.stderr,
        )
        return 2
    command = [
        systemd_run,
        "--user",
        f"--unit={unit}",
        "--property=Restart=no",
        f"--working-directory={Path.cwd()}",
    ]
    for name in _DETACH_ENVIRONMENT:
        if name in os.environ:
            command.append(f"--setenv={name}={os.environ[name]}")
    command.extend(child)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"{label} --detach failed to admit unit {unit}: {exc}", file=sys.stderr)
        return 2
    if result.returncode != 0:
        print(
            f"{label} --detach failed to admit unit {unit}: {result.stderr.strip()[:1000]}",
            file=sys.stderr,
        )
        return 2
    if as_json:
        report: dict[str, object] = {
            "detached": True,
            "unit": unit,
            "status_command": f"systemctl --user status {unit}",
            "logs_command": f"journalctl --user -u {unit} -f",
        }
        if fleet_run_id is not None:
            report["fleet_run_id"] = fleet_run_id
            report["observe_command"] = f"oh-goon runs timeline {fleet_run_id} --follow"
        print(json.dumps(report, sort_keys=True))
        return 0
    print(f"service admitted: {unit} (Run admission is reported by the child)")
    print(f"status: systemctl --user status {unit}")
    print(f"logs: journalctl --user -u {unit} -f")
    if fleet_run_id is not None:
        print(f"fleet_run_id: {fleet_run_id}")
        print(f"observe: oh-goon runs timeline {fleet_run_id} --follow")
    print(continuation)
    return 0


def _detach_loop_verify(args: argparse.Namespace, executable: str) -> int:
    """Hand the loop to the user service manager; the terminal owns nothing.

    The detached child runs the same command without ``--detach`` under
    a named ``systemd --user`` unit, so closing the terminal, the
    shell, or the observer cannot kill the campaign. Admission is
    fail-closed: without ``systemd-run`` the loop is not started
    foreground as a silent fallback.
    """
    child = [
        executable,
        "loop",
        "verify",
        str(args.configuration),
        "--verify-step",
        str(args.verify_step),
        "--outer-seconds",
        str(args.outer_seconds),
        "--inner-seconds",
        str(args.inner_seconds),
        "--scope",
        str(getattr(args, "scope", "milestone")),
    ]
    if getattr(args, "allow_final_qualification", False):
        child.append("--allow-final-qualification")
    if args.as_json:
        child.append("--json")
    return _admit_detached_unit(
        unit=_loop_unit_name(args),
        child=child,
        as_json=bool(args.as_json),
        label="loop verify",
        continuation="The campaign continues if this terminal closes.",
    )


def _failover_text(value: object) -> str:
    if isinstance(value, (tuple, list)):
        return ":".join(str(part) for part in value)
    return str(value)


def _run_unit_name(args: argparse.Namespace) -> str:
    """Unit identity for one detached single Run admission.

    The configuration digest groups admissions of the same command;
    a monotonic suffix keeps each admission's unit distinct so
    re-admitting the same configuration does not collide with a
    still-loaded transient unit from a previous admission.
    """
    fields = [
        str(args.configuration),
        ",".join(str(item) for item in (getattr(args, "supervise_repair", None) or ())),
        str(getattr(args, "fleet_run_id", None) or ""),
        str(bool(getattr(args, "authorize_repair", False))),
        ",".join(
            _failover_text(item) for item in (getattr(args, "failover_provider", None) or ())
        ),
        str(bool(getattr(args, "no_input", False))),
        str(bool(getattr(args, "as_json", False))),
        str(bool(getattr(args, "yes", False))),
        str(getattr(args, "_resource_handoff", None) or ""),
    ]
    digest = hashlib.sha256("\n".join(fields).encode()).hexdigest()[:12]
    return f"oh-goon-run-{digest}-{time.time_ns() % 1_000_000_000:09d}"


def _run_detach_child(args: argparse.Namespace, executable: str) -> list[str]:
    """The detached child: the same ``run`` command without ``--detach``."""
    child = [executable, "run", str(args.configuration)]
    if getattr(args, "_resource_handoff", None) is not None:
        child.extend(["--_resource-handoff", str(args._resource_handoff)])
    if getattr(args, "no_input", False):
        child.append("--no-input")
    if getattr(args, "as_json", False):
        child.append("--json")
    if getattr(args, "yes", False):
        child.append("--yes")
    supervise = getattr(args, "supervise_repair", None) or ()
    if supervise:
        # ``_main`` also mirrors the single campaign ID onto
        # ``fleet_run_id``; forwarding both would be a duplicate
        # identity selection, so the original form wins.
        for campaign_id in supervise:
            child.extend(["--supervise-repair", str(campaign_id)])
    elif getattr(args, "fleet_run_id", None):
        child.extend(["--fleet-run-id", str(args.fleet_run_id)])
    if getattr(args, "authorize_repair", False):
        child.append("--authorize-repair")
    for pair in getattr(args, "failover_provider", None) or ():
        child.extend(["--failover-provider", _failover_text(pair)])
    return child


def _detach_run(args: argparse.Namespace, executable: str) -> int:
    """Hand one single Run to the user service manager.

    Reuses the shared systemd detachment owner: the detached child
    runs the same ``run`` command without ``--detach`` under a named
    ``systemd --user`` unit, so closing the terminal or shell cannot
    kill the Run. Without ``systemd-run`` admission is refused
    fail-closed; there is no foreground fallback.

    The canonical Run identity is allocated here, before launch, and
    handed to the child through the existing ``--fleet-run-id``
    handoff, so a successful admission returns the exact identity
    the child will record. An unlaunched allocation is simply
    unused; it creates no Run record.
    """
    from oh_goon.core.product_identity import new_fleet_run_id

    supervise = getattr(args, "supervise_repair", None) or ()
    run_id = (
        str(supervise[0])
        if supervise
        else str(getattr(args, "fleet_run_id", None) or new_fleet_run_id())
    )
    child_args = argparse.Namespace(**vars(args))
    if not supervise and not getattr(args, "fleet_run_id", None):
        child_args.fleet_run_id = run_id
    return _admit_detached_unit(
        unit=_run_unit_name(args),
        child=_run_detach_child(child_args, executable),
        as_json=bool(getattr(args, "as_json", False)),
        label="run",
        continuation="The Run continues if this terminal closes.",
        fleet_run_id=run_id,
    )


def detach_run_command(args: argparse.Namespace) -> int:
    """Entry point for ``oh-goon run --detach`` (pre-runtime)."""
    return _detach_run(args, _oh_goon_executable())


def run_loop_verify_command(args: argparse.Namespace) -> int:
    # Milestone acceptance never implies final qualification: a
    # final-scope loop requires explicit authorization.
    if getattr(args, "scope", "milestone") == "final" and not getattr(
        args, "allow_final_qualification", False
    ):
        print(
            "final-scope verification loop requires --allow-final-qualification",
            file=sys.stderr,
        )
        return 2
    if getattr(args, "detach", False):
        return _detach_loop_verify(args, _oh_goon_executable())
    budget = VerifyFixBudget(
        outer_seconds=float(args.outer_seconds), inner_seconds=float(args.inner_seconds)
    )
    executable = _oh_goon_executable()
    started_outer = time.monotonic()
    started_inner = started_outer
    iterations: list[dict[str, object]] = []
    final_action = "stop_incomplete"
    final_reason: str | None = None
    while True:
        elapsed_inner = time.monotonic() - started_inner
        remaining_inner = budget.inner_seconds - elapsed_inner
        remaining_outer = budget.outer_seconds - (time.monotonic() - started_outer)
        # The outer deadline binds every iteration, not only the decision
        # between iterations: an in-flight Run must not outlive the
        # campaign budget.
        outcome = _run_once(
            executable, args.configuration, timeout=min(remaining_inner, remaining_outer)
        )
        fleet_run_id = outcome.get("fleet_run_id")
        if fleet_run_id is None and outcome.get("status") == "interrupted":
            final_action = "stop_incomplete"
            final_reason = "worker_interrupted"
            break
        if fleet_run_id is None and outcome.get("status") == "error":
            # Admission rejected or the CLI failed: an unchanged
            # re-admission cannot succeed. Stop and report. After at
            # least one admitted iteration the rejection means the
            # bound agent scope changed (an earlier fix edited it);
            # re-preparation is a deliberate operator act, not a
            # driver retry, because the lock pins captured evidence.
            final_action = "stop_incomplete"
            final_reason = "bound_scope_changed" if iterations else "admission_rejected"
            break
        passed = bool(
            fleet_run_id and _verify_step_passed(executable, str(fleet_run_id), args.verify_step)
        )
        action = decide_verify_fix(
            verify_passed=passed,
            elapsed_inner=time.monotonic() - started_inner,
            elapsed_outer=time.monotonic() - started_outer,
            budget=budget,
        )
        record: dict[str, object] = {
            "action": action,
            "fleet_run_id": fleet_run_id,
            "verify_step": args.verify_step,
            "verify_passed": passed,
            "run_status": outcome.get("status"),
            "elapsed_inner": round(time.monotonic() - started_inner, 1),
            "elapsed_outer": round(time.monotonic() - started_outer, 1),
        }
        iterations.append(record)
        if not args.as_json:
            print(
                f"verify-fix: {action} (run={fleet_run_id} verify_passed={passed})",
                file=sys.stderr,
            )
        if action == "pass":
            final_action = action
            break
        if action == "stop_incomplete":
            final_action = action
            break
        if action == "next_outer":
            started_inner = time.monotonic()
    if args.as_json:
        # One JSON value for the whole loop: the CLI presentation
        # contract rejects multi-value stdout.
        print(
            json.dumps(
                {
                    "action": final_action,
                    "reason": final_reason,
                    "scope": getattr(args, "scope", "milestone"),
                    "iterations": iterations,
                    "elapsed_outer": round(time.monotonic() - started_outer, 1),
                },
                sort_keys=True,
            )
        )
    return 0 if final_action == "pass" else 2
