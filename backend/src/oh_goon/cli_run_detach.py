"""Systemd service admission for standalone and verification Runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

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


def detach_run_command(args: argparse.Namespace, argv: list[str]) -> int:
    """Transport the parsed invocation to the same installed CLI in a user unit."""
    from oh_goon.core.product_identity import new_fleet_run_id

    end = argv.index("--") if "--" in argv else len(argv)
    options = [token for token in argv[:end] if token != "--detach"]
    digest = hashlib.sha256(os.fsencode("\0".join([*options, *argv[end:]]))).hexdigest()[:12]
    unit = f"oh-goon-run-{digest}-{time.time_ns()}"
    # A milestone may reuse a previous campaign. Only the admitted service
    # can identify its result, so do not allocate or predict a fresh Run.
    fleet_run_id = None
    if args.implementation_plan is None:
        fleet_run_id = args.fleet_run_id or new_fleet_run_id()
        if not args.fleet_run_id:
            options.extend(["--fleet-run-id", fleet_run_id])
    child = [sys.executable, "-I", "-m", "oh_goon", *options, *argv[end:]]
    systemd_run = shutil.which("systemd-run")
    if systemd_run is None:
        print(
            "run --detach requires systemd-run; refusing to run foreground as a fallback",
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
        print(f"run --detach failed to admit unit {unit}: {exc}", file=sys.stderr)
        return 2
    if result.returncode != 0:
        print(
            f"run --detach failed to admit unit {unit}: {result.stderr.strip()[:1000]}",
            file=sys.stderr,
        )
        return 2
    if args.as_json:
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
    return 0
