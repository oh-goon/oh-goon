from __future__ import annotations

import argparse
import difflib
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_plan_inputs import plan_inputs
from oh_goon.core.errors import FleetDomainError

if TYPE_CHECKING:
    from oh_goon.core.models.enforcer_receipt import EnforcerRunReceipt


def run_enforcer_compare_command(args: argparse.Namespace) -> int | None:
    """Keep receipt comparison state-free so a stale local DB never blocks debugging."""
    if args.command != "enforcer" or args.enforcer_command != "compare":
        return None
    return _compare_enforcer_receipts(args.before, args.after)


def run_enforcer_command(runtime: ApplicationRuntime, args: argparse.Namespace) -> int | None:
    """Inspect one Team through the same goon.yml admission contract used by execution."""
    if args.command != "enforcer":
        return None
    if args.enforcer_command != "run":
        return 2
    try:
        inspection = runtime.goon.inspect(args.repository, inputs=plan_inputs(args))
    except (FleetDomainError, ValueError) as exc:
        print(str(exc))
        return 2

    team = inspection.team
    preview = inspection.preview
    if args.as_json:
        print(
            inspection.preview.model_dump_json(
                indent=2,
            )
        )
        return 0

    print(f"Team: {team.repository.path}")
    print("Entrypoint: goon.yml")
    print(f"Plan ID: {preview.plan_id}")
    print("Enforcer: valid")
    print(f"Resolved steps: {len(preview.steps)}")
    print("Nothing executed.")
    return 0


def _compare_enforcer_receipts(before: Path, after: Path) -> int:
    from oh_goon.services.enforcer_run_receipt import render_enforcer_yaml

    try:
        before_receipt = _load_enforcer_receipt(before)
        after_receipt = _load_enforcer_receipt(after)
    except OSError:
        print("Enforcer compare failed. Check that both receipt files are readable.")
        return 2
    except (yaml.YAMLError, ValueError, RecursionError, OverflowError):
        # Parser and validation errors can include the original input.
        print("Enforcer compare failed. Both files must be valid Enforcer YAML receipts.")
        return 2

    before_text = render_enforcer_yaml(before_receipt).splitlines(keepends=True)
    after_text = render_enforcer_yaml(after_receipt).splitlines(keepends=True)
    if before_text == after_text:
        print("Enforcer receipts are identical.")
        return 0
    print(
        "".join(
            difflib.unified_diff(
                before_text,
                after_text,
                fromfile=str(before),
                tofile=str(after),
            )
        ),
        end="",
    )
    return 1


def _load_enforcer_receipt(path: Path) -> EnforcerRunReceipt:
    from oh_goon.core.models.enforcer_receipt import EnforcerRunReceipt

    with path.expanduser().open(encoding="utf-8") as stream:
        payload = yaml.safe_load(stream)
    return EnforcerRunReceipt.model_validate(payload)
