"""Present the original Schedule catalog and version-bound operator actions."""

from __future__ import annotations

import argparse
import json

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_result import CliUsageRejected
from oh_goon.core.errors import (
    FleetDomainError,
    RuntimeSafetyStale,
    ScheduleDefinitionStale,
    ScheduleExecutionActive,
    ScheduleExecutionStale,
    ScheduleNotFound,
)
from oh_goon.core.models.schedule import ScheduleStatus

SCHEDULE_SCHEMA = "oh-goon.schedules/v1"


def _summary(status: ScheduleStatus) -> dict[str, object]:
    definition = status.definition
    target = definition.target
    timing = status.model_dump(
        mode="json",
        include={"next_run_at", "missing_expected_occurrence_at"},
    )
    latest = status.latest_occurrence
    return {
        "schedule_id": definition.schedule_id,
        "generation_id": definition.generation_id,
        "record_version": definition.record_version,
        "state": definition.state,
        "interval_minutes": definition.interval_minutes,
        "repository_ids": definition.repository_ids,
        "repository_instance_ids": definition.repository_instance_ids,
        "plan_id": target.plan.plan_id,
        "plan_revision": target.source.sha256,
        "execution_digest": target.identity.digest,
        "latest_occurrence": None
        if latest is None
        else {
            "schedule_run_id": latest.schedule_run_id,
            "status": latest.status,
        },
        **timing,
    }


def _guidance(error: FleetDomainError) -> str:
    if isinstance(error, (ScheduleExecutionActive, ScheduleExecutionStale)):
        return (
            "Inspect the occurrence and child Runs. Use oh-goon runs cancel RUN_ID "
            "separately for a live child and verify cleanup before retrying."
        )
    if isinstance(error, (ScheduleNotFound, ScheduleDefinitionStale, RuntimeSafetyStale)):
        return "Refresh oh-goon schedules list and show. Review the current generation and version."
    return "Check the original Plan, repository instances and runtime safety before retrying."


def _print_schedule(row: dict[str, object]) -> None:
    print(f"Schedule {row['schedule_id']!r} ({row['state']}, every {row['interval_minutes']} min)")
    print(f"  Generation {row['generation_id']!r}, record version {row['record_version']}")
    print(f"  Plan {row['plan_id']!r}, revision {row['plan_revision']}")
    print(f"  Repository instances {json.dumps(row['repository_instance_ids'], sort_keys=True)}")
    print(f"  Next occurrence {row['next_run_at'] or 'none'}")
    if row["latest_occurrence"]:
        print(f"  Latest occurrence {json.dumps(row['latest_occurrence'])}")


def run_schedules_command(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    service = runtime.schedules
    action = args.schedules_command
    result: dict[str, object] = {"schema": SCHEDULE_SCHEMA, "action": action}
    rows: list[dict[str, object]] = []
    try:
        if action == "list":
            rows = [_summary(item) for item in service.catalog().schedules]
            result["schedules"] = rows
        elif action == "show":
            rows = [_summary(service.status(args.schedule_id))]
            result["schedule"] = rows[0]
        elif action in {"disable", "delete"}:
            changed = service.stop_future(
                args.schedule_id,
                expected_generation_id=args.generation_id[0],
                expected_record_version=args.record_version[0],
                delete=action == "delete",
                plans=runtime.plans,
                shared_plan=runtime.shared_plan,
            )
            result.update(
                schedule_id=args.schedule_id,
                generation_id=args.generation_id[0],
                record_version=changed.record_version if changed else args.record_version[0],
                status=changed.state.value if changed else "deleted",
            )
        else:
            raise CliUsageRejected()
    except FleetDomainError as exc:
        advice = _guidance(exc)
        if args.as_json:
            print(
                json.dumps(
                    {**result, "status": "error", "code": exc.code, "safe_next_action": advice}
                )
            )
        else:
            print(f"{exc.code}: {advice}")
        return 2
    if args.as_json:
        print(json.dumps(result))
    elif action in {"list", "show"}:
        for row in rows:
            _print_schedule(row)
        if not rows:
            print("No Schedules.")
    else:
        print(
            f"Schedule {args.schedule_id!r} {result['status']}. Child Runs and history are unchanged."
        )
    return 0
