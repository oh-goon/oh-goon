from __future__ import annotations

import argparse
import re
from pathlib import Path

from oh_goon.core.models.game_tape import (
    MAX_ARTIFACT_OBSERVATION_BYTES,
    MAX_ARTIFACT_OBSERVATION_COUNT,
    MAX_ARTIFACT_OBSERVATION_SECONDS,
)


def _artifact_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if not 0 <= parsed <= MAX_ARTIFACT_OBSERVATION_COUNT:
        raise argparse.ArgumentTypeError("artifact count is outside the supported bounds")
    return parsed


def _artifact_bytes(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number of bytes") from None
    if not 0 <= parsed <= MAX_ARTIFACT_OBSERVATION_BYTES:
        raise argparse.ArgumentTypeError("artifact byte budget is outside the supported bounds")
    return parsed


def _artifact_seconds(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of seconds") from None
    if not 0 < parsed <= MAX_ARTIFACT_OBSERVATION_SECONDS:
        raise argparse.ArgumentTypeError("artifact time budget is outside the supported bounds")
    return parsed


def _campaign_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", value):
        raise argparse.ArgumentTypeError("select one exact campaign identity")
    return value


def _provider_pair(value: str) -> tuple[str, str]:
    provider, _, profile = value.partition(":")
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", item) for item in (provider, profile)):
        raise argparse.ArgumentTypeError("select an exact PROVIDER:PROFILE pair")
    return provider, profile


def add_workflow_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    workflow = subparsers.add_parser(
        "workflow", help="Inspect, validate, preview or explicitly prepare one workflow"
    )
    commands = workflow.add_subparsers(dest="workflow_command", required=True)
    for name in ("inspect", "validate"):
        command = commands.add_parser(
            name,
            help="Read selected sources without execution; network only with --acquire",
            description="Read selected source contracts and existing scope without initializing runtime state or writing the workflow. --acquire explicitly permits native Git acquisition into its owned cache.",
        )
        command.add_argument("configuration", type=Path)
        command.add_argument("--json", action="store_true", dest="as_json")
        command.add_argument(
            "--acquire",
            action="store_true",
            help="Explicitly acquire selected Git source to inspect its contract without locking or execution",
        )
        if name == "inspect":
            command.add_argument(
                "--review-source",
                action="store_true",
                help="Observe the exact selected repository source for target.reviewed_source; does not authorize execution",
            )
    preview = commands.add_parser(
        "preview",
        allow_abbrev=False,
        help="Observe selected sources against the current target without authorizing execution",
        description="Observe the existing selected source graph and current explicit repository targets without acquiring sources, writing a lock, registering targets or starting execution. Native capabilities not established by the original preview remain unverified.",
    )
    preview.add_argument("configuration", type=Path)
    preview.add_argument("--json", action="store_true", dest="as_json")
    preview.add_argument(
        "--supervise-repair",
        metavar="CAMPAIGN_ID",
        type=_campaign_id,
        action="append",
        help="Preview local supervision for this ID without authorizing or recovering work",
    )
    _review_options(preview)
    preview.add_argument(
        "--failover-provider",
        metavar="PROVIDER:PROFILE",
        type=_provider_pair,
        action="append",
        help="Preview ordered alternate recipients without opening the provider catalog",
    )
    prepare = commands.add_parser(
        "prepare",
        help="Acquire selected sources and write the lock; registration only with --register-target",
        description="Acquire the explicitly selected sources and write goon.lock through its original owner. Existing pins stay fixed unless --refresh selects their kind. --register-target may persist only the exact selected repository.",
    )
    prepare.add_argument("configuration", type=Path)
    prepare.add_argument("--json", action="store_true", dest="as_json")
    prepare.add_argument("--no-input", action="store_true")
    prepare.add_argument(
        "--register-target",
        action="store_true",
        help="Explicitly register only the selected repository before preparation",
    )
    prepare.add_argument(
        "--refresh",
        action="append",
        default=[],
        choices=("goons", "applications", "skills"),
        help="Explicitly refresh only the selected source pin kind; repeat to combine",
    )
    prepare.add_argument(
        "--blind-snapshot",
        type=Path,
        metavar="DESTINATION",
        help="Materialize a blind snapshot of the captured Agent repository at DESTINATION; "
        "preparation only, grants no execution authority",
    )
    run = subparsers.add_parser(
        "run", help="Execute one locked run.yml through Fleet", allow_abbrev=False
    )
    run.add_argument("configuration", type=Path)
    run.add_argument("--json", action="store_true", dest="as_json")
    run.add_argument("--no-input", action="store_true")
    run.add_argument(
        "--implementation-plan", type=Path, help="Implementation plan for this campaign"
    )
    run.add_argument("--phase", help="Selected implementation milestone")
    run.add_argument("--allow-final-qualification", action="store_true")
    run.add_argument(
        "--detach",
        action="store_true",
        help="Admit the Run under a systemd --user unit and return immediately; "
        "the Run survives terminal and shell closure. Requires systemd-run; "
        "without it the Run is refused rather than run in the foreground",
    )
    run.add_argument(
        "--yes",
        action="store_true",
        help="Accept presentation only; grants no execution or repair authority",
    )
    run.add_argument("--_resource-handoff", help=argparse.SUPPRESS)
    identity = run.add_mutually_exclusive_group()
    identity.add_argument(
        "--fleet-run-id",
        help="Exact fresh Run identity enrolled by the original in-process deployment owner",
    )
    identity.add_argument(
        "--supervise-repair",
        metavar="CAMPAIGN_ID",
        type=_campaign_id,
        action="append",
        help="With --authorize-repair, start or recover one bounded campaign using the same ID",
    )
    run.add_argument(
        "--authorize-repair",
        action="store_true",
        help="Authorize this bounded repair Run using the selected explicit scope",
    )
    _review_options(run)
    run.add_argument(
        "--failover-provider",
        metavar="PROVIDER:PROFILE",
        type=_provider_pair,
        action="append",
        help="Permit disclosure to this alternate direct provider for supervised repair. "
        "Repeat in order for up to three alternatives.",
    )
    runs = subparsers.add_parser(
        "runs", help="Read Run evidence, control a supervised campaign or request cancellation"
    )
    _add_run_readback_commands(runs.add_subparsers(dest="runs_command", required=True))


def add_plan_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    schedules = subparsers.add_parser(
        "schedules", help="Inspect or stop future occurrences of saved Schedules"
    )
    actions = schedules.add_subparsers(dest="schedules_command", required=True)
    for action, description in (
        ("list", "Read the current Schedule catalog"),
        ("show", "Read one Schedule and its next expected occurrence"),
        ("disable", "Pause future triggers without cancelling any child Run"),
        ("delete", "Remove a definition and preserve occurrence and Run history"),
    ):
        command = actions.add_parser(
            action, help=description, description=description, allow_abbrev=False
        )
        if action != "list":
            command.add_argument("schedule_id")
        if action in {"disable", "delete"}:
            command.add_argument(
                "--generation-id",
                required=True,
                action="append",
                help="Exact generation from schedules show",
            )
            command.add_argument(
                "--record-version",
                required=True,
                type=int,
                action="append",
                help="Exact record version from schedules show",
            )
        command.add_argument("--json", action="store_true", dest="as_json")

    plan = subparsers.add_parser(
        "plan", help="Compare authored sources or explicitly schedule work"
    )
    plan_commands = plan.add_subparsers(dest="plan_command", required=True)
    check = plan_commands.add_parser(
        "check", help="Statically check source packages without running work"
    )
    check.add_argument("root", type=Path)
    diff = plan_commands.add_parser("diff", help="Compare two authored source graphs")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--exit-code", action="store_true")
    for command in (check, diff):
        command.add_argument("--json", action="store_true", dest="as_json")
        command.set_defaults(extensions=None, plan_inputs=None, inputs_file=None)
    for name in ("schedule", "reschedule"):
        command = plan_commands.add_parser(
            name, help="Schedule the selected run.yml target with the original scheduler"
        )
        command.add_argument("configuration", type=Path)
        command.add_argument("--schedule-id", required=True)
        command.add_argument("--name")
        command.add_argument("--interval-minutes", type=int, required=True)


def _nonnegative_cursor(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--after requires a nonnegative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("--after requires a nonnegative integer")
    return parsed


def _event_page_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--limit requires an integer from 1 to 100") from exc
    if not 1 <= parsed <= 100:
        raise argparse.ArgumentTypeError("--limit requires an integer from 1 to 100")
    return parsed


def _admission_revision(value: str) -> int:
    parsed = _nonnegative_cursor(value)
    if parsed == 0:
        raise argparse.ArgumentTypeError("admission revision must be positive")
    return parsed


def _add_run_readback_commands[_Parser: argparse.ArgumentParser](
    plan_subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    """Original Fleet history and readback retain their exact identity authority."""
    parallel = plan_subparsers.add_parser(
        "start-parallel", help="Run two original candidates on one task and Git base"
    )
    parallel.add_argument("request", type=Path)
    parallel.add_argument("--json", action="store_true", dest="as_json")
    parallel.set_defaults(fleet_run_id=None)
    work = plan_subparsers.add_parser(
        "parallel-work", help="Inspect both original Runs for an exact parallel work ID"
    )
    work.add_argument("work_id")
    work.add_argument(
        "--wait-seconds", type=int, help="Wait for terminal readback for up to 86400 seconds"
    )
    work.add_argument("--json", action="store_true", dest="as_json")
    work.set_defaults(fleet_run_id=None)
    cancel_work = plan_subparsers.add_parser(
        "cancel-parallel", help="Request cancellation of a parallel task or one of its Runs"
    )
    cancel_work.add_argument("work_id")
    cancel_work.add_argument("--run", dest="fleet_run_id")
    cancel_work.add_argument("--json", action="store_true", dest="as_json")
    notes = plan_subparsers.add_parser(
        "parallel-notes", help="Read bounded notes and delivery evidence for an exact task"
    )
    notes.add_argument("work_id")
    notes.add_argument("--after", type=_nonnegative_cursor)
    notes.add_argument("--receipt-run", help="Author Run of an exact note request")
    notes.add_argument("--request-id", help="Exact note publication request identity")
    notes.add_argument("--export-note", type=int, action="append", help="Exact note ID to export")
    notes.add_argument("--output", type=Path, help="New Markdown file for selected notes")
    notes.add_argument("--json", action="store_true", dest="as_json")
    notes.set_defaults(fleet_run_id=None)
    verify = plan_subparsers.add_parser(
        "verify-candidate", help="Read the exact independent verification of one parallel candidate"
    )
    verify.add_argument("fleet_run_id")
    verify.add_argument("--json", action="store_true", dest="as_json")
    export_candidate = plan_subparsers.add_parser(
        "export-candidate", help="Export the complete patch of one exact verified candidate"
    )
    export_candidate.add_argument("fleet_run_id")
    export_candidate.add_argument("--checkpoint-id", required=True)
    export_candidate.add_argument("--output", type=Path, required=True)
    export_candidate.add_argument("--json", action="store_true", dest="as_json")
    advance = plan_subparsers.add_parser(
        "advance-candidate", help="Publish exact verified bytes to an expected local branch tip"
    )
    advance.add_argument("fleet_run_id")
    advance.add_argument("--advance-id", required=True)
    advance.add_argument("--checkpoint-id", required=True)
    advance.add_argument("--branch-owner", type=Path, required=True)
    advance.add_argument("--workspace", type=Path, required=True)
    advance.add_argument("--branch-ref", required=True)
    advance.add_argument("--expected-tip", required=True)
    advance.add_argument("--authorize", action="store_true", required=True)
    advance.add_argument("--json", action="store_true", dest="as_json")
    receipt = plan_subparsers.add_parser(
        "branch-advance", help="Inspect the exact original branch advancement and successor ID"
    )
    receipt.add_argument("advance_id")
    receipt.add_argument("--json", action="store_true", dest="as_json")
    receipt.set_defaults(fleet_run_id=None)
    start_round = plan_subparsers.add_parser(
        "start-round", help="Start one fresh writable Pi Run from a verified branch advancement"
    )
    start_round.add_argument("advance_id")
    start_round.add_argument("--profile", required=True)
    start_round.add_argument("--config", type=Path)
    start_round.add_argument("--skill", type=Path)
    round_task = start_round.add_mutually_exclusive_group(required=True)
    round_task.add_argument("--prompt")
    round_task.add_argument("--prompt-file", type=Path)
    start_round.add_argument("--authorize", action="store_true", required=True)
    start_round.add_argument("--json", action="store_true", dest="as_json")
    start_round.set_defaults(fleet_run_id=None)
    history = plan_subparsers.add_parser(
        "list", help="Page original Run history in the selected state root"
    )
    history.set_defaults(fleet_run_id=None, last=False)
    history.add_argument("--repository-id", help="Exact recorded repository identity")
    history.add_argument("--plan-id", help="Exact recorded Plan identity")
    history.add_argument("--before-revision", type=_admission_revision)
    history.add_argument("--limit", type=_event_page_limit, default=20)
    history.add_argument("--json", action="store_true", dest="as_json")
    candidate = plan_subparsers.add_parser(
        "candidate", help="Inspect the real owned workspace and current state of a candidate Run"
    )
    candidate.add_argument("fleet_run_id")
    candidate.add_argument("--json", action="store_true", dest="as_json")
    retire = plan_subparsers.add_parser(
        "retire-candidate", help="Explicitly retire a qualified clean candidate through its owner"
    )
    retire.add_argument("fleet_run_id")
    retire.add_argument("--expected-state-version", type=int, required=True)
    retire.add_argument("--authorize", action="store_true", required=True)
    retire.add_argument(
        "--reconcile", action="store_true", help="Reconcile an existing owned retirement receipt"
    )
    retire.add_argument("--json", action="store_true", dest="as_json")
    pi_session = plan_subparsers.add_parser(
        "pi-session", help="Inspect the current availability of one recorded Pi session"
    )
    pi_session.add_argument("fleet_run_id", help="Exact recorded Run ID")
    pi_session.add_argument("--json", action="store_true", dest="as_json")
    retire_pi = plan_subparsers.add_parser(
        "retire-pi-session", help="Explicitly revoke and remove one saved Pi session"
    )
    retire_pi.add_argument("fleet_run_id", help="Exact latest writer Run ID")
    retire_pi.add_argument("--authorize", action="store_true", required=True)
    retire_pi.add_argument("--json", action="store_true", dest="as_json")
    reconcile = plan_subparsers.add_parser(
        "reconcile",
        help="Reconcile one abandoned Run through the custody-proof recovery owner",
    )
    reconcile.add_argument("fleet_run_id", help="Exact abandoned Run ID")
    reconcile.add_argument("--json", action="store_true", dest="as_json")
    liveness = plan_subparsers.add_parser(
        "liveness", help="Detect active Runs whose recorded owner identity is dead"
    )
    liveness.add_argument("--limit", type=int, default=100)
    liveness.add_argument("--json", action="store_true", dest="as_json")
    recovery = plan_subparsers.add_parser(
        "repair-recovery", help="Inspect a campaign's recovery state without starting work"
    )
    recovery.add_argument("fleet_run_id", metavar="CAMPAIGN_ID", type=_campaign_id)
    recovery.add_argument("--json", action="store_true", dest="as_json")
    evidence = plan_subparsers.add_parser(
        "export-evidence",
        allow_abbrev=False,
        help="Export bounded observations from one exact Run or its linked repair campaign",
        description="Read the existing Journal without starting or recovering work. "
        "A campaign member selects every admitted Run in that campaign. "
        "The external trial reference grants no execution authority.",
    )
    evidence.add_argument("fleet_run_id", metavar="RUN_ID")
    evidence.add_argument(
        "--expected-revision", type=_admission_revision, action="append", required=True
    )
    evidence.add_argument("--trial-id", metavar="HEX64", action="append", required=True)
    evidence.add_argument(
        "--output",
        type=Path,
        metavar="FILE",
        action="append",
        required=True,
        help="Create one new private file outside repository and runtime state",
    )
    evidence.add_argument("--json", action="store_true", dest="as_json")
    supervision = plan_subparsers.add_parser(
        "supervision",
        allow_abbrev=False,
        help="Inspect or stop new supervised campaign admissions in this local runtime",
    )
    actions = supervision.add_subparsers(dest="supervision_action", required=True)
    for action in ("status", "disable", "enable"):
        policy_command = actions.add_parser(action, allow_abbrev=False)
        policy_command.add_argument("--json", action="store_true", dest="as_json")
        if action != "status":
            policy_command.add_argument(
                "--expected-revision", type=int, action="append", required=True
            )
            policy_command.add_argument("--request-id", action="append", required=True)
        if action == "disable":
            policy_command.add_argument(
                "--reason",
                action="append",
                required=True,
                choices=("operator_hold", "duplicate_effect", "scope_breach", "false_success"),
            )
        elif action == "enable":
            policy_command.add_argument(
                "--confirm-reviewed",
                action="store_true",
                required=True,
                help="Confirm incident review. Only freshly approved campaigns can start.",
            )
    control = plan_subparsers.add_parser(
        "campaign-control",
        allow_abbrev=False,
        help="Record a supervised campaign request against the reviewed revision",
        description="Inspect runs campaign CAMPAIGN_ID --operator-only --json first. Use its operator revision "
        "and authority token for the exact campaign. The receipt confirms a recorded request. "
        "Inspect the campaign again for progress and cleanup.",
    )
    control.add_argument("campaign_id", metavar="CAMPAIGN_ID", type=_campaign_id)
    control.add_argument("action", choices=("pause", "resume", "cancel"))
    control.add_argument(
        "--expected-revision", type=_admission_revision, action="append", required=True
    )
    control.add_argument("--authority-token", action="append", required=True)
    control.add_argument(
        "--request-id",
        action="append",
        required=True,
        help="Use a fresh ID for each decision. Reuse it only for an identical retry.",
    )
    control.add_argument("--json", action="store_true", dest="as_json")
    investigate = plan_subparsers.add_parser(
        "investigate", help="Inspect a stopped campaign and its current candidate for a fresh Run"
    )
    investigate.add_argument("fleet_run_id", help="Exact campaign or member Run identity")
    investigate.add_argument("--agent", choices=("codex", "opencode", "pi"))
    investigate.add_argument("--profile")
    investigate.add_argument("--config", type=Path)
    investigate.add_argument("--json", action="store_true", dest="as_json")
    continuation = plan_subparsers.add_parser(
        "continue",
        help="Authorize a fresh native Run from an inspected stopped campaign; wait for completion",
    )
    continuation.add_argument("fleet_run_id", help="Exact inspected campaign identity")
    continuation.add_argument("--inspection", type=Path, required=True)
    continuation.add_argument("--feedback-file", type=Path, required=True)
    continuation.add_argument("--new-run-id", required=True)
    continuation.add_argument("--authorize", action="store_true", required=True)
    continuation.add_argument("--json", action="store_true", dest="as_json")
    cancel = plan_subparsers.add_parser(
        "cancel",
        help="Request cancellation of one exact Run from its proven original live owner",
        description="Request cancellation through the original live application owner. "
        "An acknowledgement does not establish process cleanup. Runs admitted by a "
        "standalone CLI have no reachable control endpoint; use that original terminal's Ctrl-C.",
    )
    cancel.add_argument("fleet_run_id", help="Exact recorded Run identity; --last is not supported")
    cancel.add_argument("--json", action="store_true", dest="as_json")
    status = plan_subparsers.add_parser(
        "show", help="Read one durable Fleet Run projection by exact Run ID"
    )
    _add_run_selector(status)
    status.add_argument("--json", action="store_true", dest="as_json")
    status.add_argument(
        "--agent-reviews",
        action="store_true",
        help="Include publishable Agent review claims in JSON",
    )
    explain = plan_subparsers.add_parser(
        "explain", help="Explain original Run/Step outcomes, uncertainty and safe next actions"
    )
    _add_run_selector(explain)
    explain.add_argument("--json", action="store_true", dest="as_json")
    events = plan_subparsers.add_parser(
        "events", help="Read original journal events using the original sequence cursor"
    )
    _add_run_selector(events)
    events.add_argument("--after", type=_nonnegative_cursor, default=0)
    events.add_argument(
        "--limit",
        type=_event_page_limit,
        default=100,
        help="Maximum durable events per page (1–100; default 100)",
    )
    events.add_argument("--json", action="store_true", dest="as_json")
    timeline = plan_subparsers.add_parser(
        "timeline", help="Vertical Run timeline: step durations, parallelism and full history"
    )
    _add_run_selector(timeline)
    timeline.add_argument(
        "--all", action="store_true", dest="all_events", help="Show every journal event"
    )
    timeline.add_argument(
        "--event", type=int, default=None, help="Inspect one journal event by sequence"
    )
    timeline.add_argument(
        "--follow",
        action="store_true",
        help="Re-render the timeline as new journal events arrive until the Run completes",
    )
    timeline.add_argument(
        "--duration-seconds",
        type=float,
        default=None,
        help="With --follow, exit after this many seconds of observation "
        "(Run keeps running); terminal settlement exits earlier",
    )
    timeline.add_argument(
        "--chain",
        action="store_true",
        help="Render the lineage chain (reruns/readmissions) as iterations, oldest first",
    )
    timeline.add_argument(
        "--attempts",
        action="store_true",
        help="Expand per-attempt durations, return codes and retry decisions",
    )
    timeline.add_argument(
        "--html",
        type=Path,
        default=None,
        help="Write a standalone HTML execution report to PATH",
    )
    timeline.add_argument(
        "--open",
        action="store_true",
        help="Generate an HTML report and open it in the default browser",
    )
    timeline.add_argument(
        "--force",
        action="store_true",
        help="Allow --html to overwrite an existing file",
    )
    timeline.add_argument("--json", action="store_true", dest="as_json")
    logs = plan_subparsers.add_parser(
        "logs",
        help=(
            "Read retained transient Game Tape output (not durable Run truth); "
            "serves CLI-owned Runs only — worker Runs do not share the "
            "live-output owner, use 'runs timeline --follow' for those"
        ),
    )
    _add_run_selector(logs)
    logs.add_argument("--after", type=_nonnegative_cursor, default=0)
    logs.add_argument(
        "--follow",
        action="store_true",
        help=(
            "Follow only while the original CLI-owned live-output owner is "
            "active; for worker Runs use 'runs timeline --follow'"
        ),
    )
    logs.add_argument("--json", action="store_true", dest="as_json")
    export = plan_subparsers.add_parser(
        "export-artifact", help="Export one declared retained file from a recorded Run"
    )
    export.add_argument("fleet_run_id")
    export.add_argument("--step", dest="step_id", required=True, help="Exact recorded Step ID")
    export.add_argument(
        "--path", dest="artifact_path", required=True, help="Exact declared artifact path"
    )
    export.add_argument("--output", type=Path, required=True, help="New local file to create")
    export.add_argument(
        "--repository-id", help="Select one recorded repository when the Step ID is ambiguous"
    )
    export.add_argument("--json", action="store_true", dest="as_json")
    for command, help_text in (
        ("tape", "Read the original archived Game Tape projection for one Fleet Run"),
        ("steps", "Navigate original Game Tape repository and Step identities"),
        ("outputs", "Inspect original Game Tape Step output and artifact evidence"),
        ("handoff", "Read bounded original Run and Game Tape completion/failure facts"),
        ("feedback", "Read bounded canonical failure feedback and qualified control availability"),
        ("campaign", "Inspect retained intent and results by campaign ID or linked Run ID"),
    ):
        viewer = plan_subparsers.add_parser(command, help=help_text)
        if command == "campaign":
            viewer.add_argument("fleet_run_id", metavar="CAMPAIGN_OR_RUN_ID")
            viewer.add_argument(
                "--operator-only",
                action="store_true",
                help="Show the original scope, limits and controls without the full Run history",
            )
        else:
            _add_run_selector(viewer)
        viewer.add_argument("--json", action="store_true", dest="as_json")
        if command in {"outputs", "tape", "handoff"}:
            viewer.add_argument(
                "--observe-artifacts",
                action="store_true",
                help="Explicitly verify retained bytes under bounded read leases; history stays unchanged",
            )
            viewer.add_argument("--artifact-limit", type=_artifact_limit)
            viewer.add_argument("--artifact-byte-budget", type=_artifact_bytes)
            viewer.add_argument("--artifact-time-budget-seconds", type=_artifact_seconds)


def _add_run_selector(parser: argparse.ArgumentParser) -> None:
    selected = parser.add_mutually_exclusive_group(required=True)
    selected.add_argument("fleet_run_id", nargs="?", help="Exact recorded Run identity")
    selected.add_argument(
        "--last",
        action="store_true",
        help="Last original admission within the exact --repository-id and --plan-id scope",
    )
    parser.add_argument("--repository-id", help="Exact recorded repository identity for --last")
    parser.add_argument("--plan-id", help="Exact recorded Plan identity for --last")


def _review_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--failover-model",
        action="append",
        metavar="OPENCODE_MODEL",
        help="Approve one alternate free native OpenCode model for tool-free review. Repeat in order up to three times.",
    )
    parser.add_argument(
        "--resume-review",
        action="store_true",
        help="Authorize a fresh review of the unchanged verified candidate from the named stopped implementation campaign.",
    )
