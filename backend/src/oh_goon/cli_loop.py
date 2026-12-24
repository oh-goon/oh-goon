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


def run_loop_verify_command(args: argparse.Namespace) -> int:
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
                    "iterations": iterations,
                    "elapsed_outer": round(time.monotonic() - started_outer, 1),
                },
                sort_keys=True,
            )
        )
    return 0 if final_action == "pass" else 2
