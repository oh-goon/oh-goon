from __future__ import annotations

import argparse
from pathlib import Path

from oh_goon import __version__
from oh_goon.cli_parser_goons import add_goon_commands, add_init_command
from oh_goon.cli_parser_plans import add_plan_commands, add_workflow_commands
from oh_goon.cli_result import CliArgumentParser, CliVersionAction
from oh_goon.core import engine_policy_defaults as policy_defaults
from oh_goon.core.capability_model import CapabilityRunnerKind
from oh_goon.core.capability_registry import capability_definitions
from oh_goon.core.models.capability import CapabilityTargetKind
from oh_goon.core.models.scheduling import SchedulingPriority
from oh_goon.core.vocabulary import CommandSafety, OperationAction
from oh_goon.repository_tooling import _self_certification_plan_units as self_certification_units


def build_parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = CliArgumentParser(
        prog="oh-goon", description="oh-goon local fleet maintenance and strict CI/CD"
    )
    parser.add_argument("--version", action=CliVersionAction, nargs=0, const=__version__)
    subparsers = parser.add_subparsers(dest="command")

    add_init_command(subparsers)
    add_workflow_commands(subparsers)
    doctor = subparsers.add_parser(
        "doctor", help="Check native CLI tools without initializing application state"
    )
    doctor.add_argument(
        "--runtime",
        action="store_true",
        help="Observe existing runtime health without initializing, repairing or recovering state",
    )
    doctor.add_argument(
        "--native",
        action="store_true",
        help="Also report native-agent warmup (discovery, readiness, Hashmarks); read-only",
    )
    doctor.add_argument(
        "--all",
        action="store_true",
        dest="all_checks",
        help="One generic startup report: tools, local state, provider catalog, native warmup",
    )
    doctor.add_argument("--json", action="store_true", dest="as_json")
    _add_loop_commands(subparsers)
    _add_campaign_commands(subparsers)
    _add_agent_commands(subparsers)
    from oh_goon.cli_ai import add_ai_command

    add_ai_command(subparsers)
    _add_local_app_commands(subparsers)
    _add_local_state_commands(subparsers)
    _add_storage_commands(subparsers)
    _add_enforcer_commands(subparsers)
    _add_league_commands(subparsers)
    add_plan_commands(subparsers)
    add_goon_commands(subparsers)
    _add_direct_repository_commands(subparsers)
    _add_developer_commands(subparsers)
    _add_self_commands(subparsers)
    return parser


def _add_loop_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    loop = subparsers.add_parser(
        "loop", help="Nested verify-fix loop over fresh oh-goon admissions"
    )
    actions = loop.add_subparsers(dest="loop_command", required=True)
    verify = actions.add_parser(
        "verify",
        help="Run a verify Plan; fix and rerun inside the inner deadline, "
        "then start a fresh inner deadline inside the outer deadline",
    )
    verify.add_argument("configuration", type=Path)
    verify.add_argument(
        "--verify-step", required=True, help="Step whose PASSED status ends the loop"
    )
    verify.add_argument("--outer-seconds", type=float, default=7200.0)
    verify.add_argument("--inner-seconds", type=float, default=360.0)
    verify.add_argument("--json", action="store_true", dest="as_json")
    verify.add_argument(
        "--scope",
        choices=("task", "milestone", "iteration", "integration", "final"),
        default="milestone",
        help="Verification scope for this loop; final qualification requires explicit authorization",
    )
    verify.add_argument(
        "--allow-final-qualification",
        action="store_true",
        help="Authorize a final-scope verification loop (full qualification)",
    )
    verify.add_argument(
        "--detach",
        action="store_true",
        help="Admit the loop under a systemd --user unit and return immediately; "
        "the campaign survives terminal and shell closure",
    )


def _add_campaign_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    """Read-only inspection of structured implementation/repair plans."""
    campaign = subparsers.add_parser(
        "campaign", help="Inspect structured implementation and repair plans"
    )
    commands = campaign.add_subparsers(dest="campaign_command", required=True)
    plan = commands.add_parser("plan", help="Validate or show one plan file")
    actions = plan.add_subparsers(dest="plan_command", required=True)
    validate = actions.add_parser("validate", help="Strictly validate a plan file")
    validate.add_argument("plan_file", type=Path)
    validate.add_argument(
        "--require-accepted",
        action="store_true",
        help="Require a matching acceptance record for this exact revision",
    )
    accept = actions.add_parser(
        "accept",
        help="Record acceptance of this exact plan revision "
        "(requires current phase-digest verification evidence)",
    )
    accept.add_argument("plan_file", type=Path)
    accept.add_argument("--phase", default=None, help="Accept only this phase (dependencies first)")
    verify_plan = actions.add_parser(
        "verify",
        help="Admit one phase's declared verification checks as evidence before acceptance",
    )
    verify_plan.add_argument("plan_file", type=Path)
    verify_plan.add_argument("--phase", required=True)
    verify_plan.add_argument(
        "--level",
        choices=("task", "milestone", "iteration", "integration", "final"),
        default=None,
        help="Requested verification scope (escalation requires --justification)",
    )
    verify_plan.add_argument("--justification", default=None)
    status = actions.add_parser("status", help="Show acceptance and evidence applicability")
    status.add_argument("plan_file", type=Path)
    status.add_argument("--json", action="store_true", dest="as_json")
    show = actions.add_parser("show", help="Show a validated plan file")
    show.add_argument("plan_file", type=Path)
    show.add_argument("--json", action="store_true", dest="as_json")
    review = actions.add_parser("review", help="Semantic quality review of a validated plan")
    review.add_argument("plan_file", type=Path)
    review.add_argument("--json", action="store_true", dest="as_json")


def _add_agent_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    """Agent data operations and separately configured model connections."""
    agent = subparsers.add_parser(
        "agent", help="Agent data operations, model providers and native service preparation"
    )
    commands = agent.add_subparsers(dest="agent_command", required=True)
    from oh_goon.cli_agent_providers import (
        add_native_setup_command,
        add_native_warmup_command,
        add_provider_commands,
    )

    add_provider_commands(commands)
    add_native_setup_command(commands)
    add_native_warmup_command(commands)
    from oh_goon.cli_agent_services import add_service_commands

    add_service_commands(commands)
    apply = commands.add_parser(
        "apply", help="Apply one frozen source-bound replacement to the selected workspace"
    )
    from oh_goon.integrations.agent_patch_apply import add_apply_arguments

    add_apply_arguments(apply)


def _add_local_app_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    app = subparsers.add_parser("app", help="Start, inspect or stop the local application")
    commands = app.add_subparsers(dest="app_command", required=True)
    commands.add_parser(
        "start",
        help="Start the complete local app from the bundled UI; no Node/npm runtime required",
    )
    status = commands.add_parser(
        "status", help="Show the exact current launch bound to this workspace"
    )
    status.add_argument("--json", action="store_true", dest="as_json")
    commands.add_parser(
        "open", help="Open the exact observed ready endpoint for this workspace launch"
    )
    logs = commands.add_parser(
        "logs", help="Show safe structured Launch Events for this workspace launch"
    )
    logs.add_argument("--json", action="store_true", dest="as_json")
    commands.add_parser(
        "stop", help="Request stop from the exact birth-proven owner of this workspace launch"
    )
    serve = commands.add_parser("serve", help="Start the local FastAPI server")
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        choices=("127.0.0.1", "localhost", "::1"),
        help="Loopback host only; oh-goon never binds to a public interface.",
    )
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument(
        "--scheduled-agent-workspace", type=Path, help="Exact Git root for retained Agent reviews"
    )
    serve.add_argument("--scheduled-agent-profile", help="Managed Pi profile for retained reviews")
    serve.add_argument(
        "--scheduled-agent-catalog", type=Path, help="Explicit provider catalog for that profile"
    )


def _add_local_state_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    local_state = subparsers.add_parser(
        "local-state", help="Inspect or reset the disposable pre-live local database"
    )
    commands = local_state.add_subparsers(dest="local_state_command", required=True)
    commands.add_parser("path", help="Print the exact configured local database path")
    commands.add_parser("diagnostics-path", help="Print the exact passive diagnostic JSONL path")
    commands.add_parser("check", help="Check whether local state matches this build")
    commands.add_parser(
        "prelaunch-check",
        help="Check schema/integrity plus SQLite write-lock/storage semantics before app launch",
    )
    reset = commands.add_parser(
        "reset", help="Delete only the configured local database and its SQLite sidecars"
    )
    reset.add_argument(
        "--yes", action="store_true", help="Confirm deletion without an interactive prompt"
    )


def _add_storage_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    storage = subparsers.add_parser(
        "storage", help="Inspect local storage ownership, retention, and safe cleanup"
    )
    commands = storage.add_subparsers(dest="storage_command", required=True)
    status = commands.add_parser(
        "status", help="Show canonical local storage owners and retention policy"
    )
    status.add_argument(
        "--measure", action="store_true", help="Walk declared paths and report current byte usage"
    )
    status.add_argument("--json", action="store_true", dest="as_json")
    prune = commands.add_parser(
        "prune", help="Prune only storage whose canonical owner proves disposal is safe"
    )
    prune.add_argument(
        "--yes", action="store_true", help="Confirm the bounded owner-driven cleanup"
    )
    prune.add_argument("--json", action="store_true", dest="as_json")


def _add_direct_repository_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    run = subparsers.add_parser(
        "operation", help="Run one native repository operation with its own operation identity"
    )
    run.add_argument(
        "action",
        choices=[
            definition.action.value
            for definition in capability_definitions()
            if definition.direct_supported
        ],
    )
    run.add_argument(
        "repository",
        type=Path,
        help="Repository path; effectful direct commands never infer the current directory",
    )
    run.add_argument("--json", action="store_true", dest="as_json")
    run.add_argument("--operation-id", help="Stable Direct command identity for safe retry")

    exclude = subparsers.add_parser(
        "exclude", help="Persistently exclude a repository from fleet runs"
    )
    exclude.add_argument("repository", type=Path)
    exclude.add_argument("--reason", default=policy_defaults.default_exclusion_reason())
    exclude.add_argument("--expected-repository-instance-id", required=True)

    include = subparsers.add_parser(
        "include", help="Include a previously excluded repository again"
    )
    include.add_argument("repository", type=Path)
    include.add_argument("--expected-repository-instance-id", required=True)
    subparsers.add_parser("excluded", help="List persistently excluded repositories")


def _add_league_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    league = subparsers.add_parser(
        "league", help="Scan saved local folders and map Git teams to their goon.yml entrypoint"
    )
    league_subparsers = league.add_subparsers(dest="league_command", required=True)
    league_scan = league_subparsers.add_parser(
        "scan", help="Read-only scan of every Git team beneath the saved League folders"
    )
    league_scan.add_argument("--json", action="store_true", dest="as_json")
    league_add = league_subparsers.add_parser(
        "add-folder", help="Add one explicit folder to the local League"
    )
    league_add.add_argument("path", type=Path)
    _add_shared_plan_commands(subparsers)
    _add_lineup_commands(subparsers)
    _add_team_commands(subparsers)


def _add_shared_plan_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    shared_plan = subparsers.add_parser(
        "shared-plan", help="Manage oh-goon-owned plan.yml files applied to explicit repositories"
    )
    commands = shared_plan.add_subparsers(dest="shared_plan_command", required=True)
    list_command = commands.add_parser("list", help="List reusable shared Plans")
    list_command.add_argument("--json", action="store_true", dest="as_json")
    templates = commands.add_parser(
        "templates", help="List copyable Plan templates and their paths"
    )
    templates.add_argument("--json", action="store_true", dest="as_json")
    history = commands.add_parser(
        "history", help="Show canonical FleetRun history for one saved Plan"
    )
    history.add_argument("plan_key")
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--json", action="store_true", dest="as_json")
    from_template = commands.add_parser(
        "from-template", help="Create a Shared Plan from one shipped template"
    )
    from_template.add_argument("template_key")
    from_template.add_argument("plan_key")
    save = commands.add_parser(
        "save", help="Save one ordinary plan.yml inside oh-goon local configuration"
    )
    save.add_argument("plan_key")
    save.add_argument("source", type=Path)
    save.add_argument(
        "--expected-revision",
        help="Exact SHA-256 from shared-plan list --json when replacing an existing Shared Plan",
    )


def _add_shared_plan_repository_selection(parser: argparse.ArgumentParser) -> None:
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--team", action="append", type=Path, dest="teams")
    selection.add_argument("--lineup", dest="lineup_key")
    selection.add_argument(
        "--all-teams",
        action="store_true",
        help="Use every current managed Git Team in the saved League",
    )


def _add_lineup_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    lineup = subparsers.add_parser("lineup", help="Save and inspect reusable local Team selections")
    commands = lineup.add_subparsers(dest="lineup_command", required=True)
    list_command = commands.add_parser("list", help="List saved League Lineups")
    list_command.add_argument("--json", action="store_true", dest="as_json")
    save = commands.add_parser("save", help="Save an explicit set of managed Team roots")
    save.add_argument("lineup_key")
    save.add_argument("--name", required=True)
    save.add_argument("--team", action="append", type=Path, required=True, dest="teams")
    save.add_argument("--expected-revision")
    save.add_argument("--json", action="store_true", dest="as_json")
    inspect = commands.add_parser("inspect", help="Check a saved Lineup against the current League")
    inspect.add_argument("lineup_key")
    inspect.add_argument("--json", action="store_true", dest="as_json")


def _add_team_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    team = subparsers.add_parser(
        "team", help="Inspect one League team through its canonical goon.yml entrypoint"
    )
    commands = team.add_subparsers(dest="team_command", required=True)
    validate = commands.add_parser(
        "validate", help="Resolve the repository-root goon.yml without executing it"
    )
    validate.add_argument("repository", type=Path, nargs="?", default=Path())
    validate.add_argument("--json", action="store_true", dest="as_json")


def _add_enforcer_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    enforcer = subparsers.add_parser(
        "enforcer",
        help="Run the same repository baseline check used by strict CI/CD admission",
    )
    enforcer_subparsers = enforcer.add_subparsers(dest="enforcer_command")
    enforcer_run = enforcer_subparsers.add_parser(
        "run",
        help="Inspect one Team through the same repository-root goon.yml admission used by CI/CD",
    )
    enforcer_run.add_argument("repository", type=Path, nargs="?", default=Path.cwd())
    enforcer_run.add_argument("--json", action="store_true", dest="as_json")
    enforcer_compare = enforcer_subparsers.add_parser(
        "compare",
        help="Compare two canonical enforcer.yml run receipts",
    )
    enforcer_compare.add_argument("before", type=Path)
    enforcer_compare.add_argument("after", type=Path)


def _add_developer_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    dev = subparsers.add_parser("dev", help="Contributor debugging helpers")
    commands = dev.add_subparsers(dest="dev_command")
    _add_developer_observation_commands(commands)
    _add_developer_certification_commands(commands)
    _add_developer_capability_commands(commands)
    _add_developer_effect_commands(commands)


def _add_developer_observation_commands[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    explain_run = commands.add_parser("explain-run", help="Trace one durable fleet run")
    explain_run.add_argument("fleet_run_id")
    explain_run.add_argument("--json", action="store_true", dest="as_json")
    shards = commands.add_parser(
        "shards", help="Show the canonical deterministic shard plan for a validation surface"
    )
    shards.add_argument("surface", choices=[self_certification_units.SCRIPTS_SURFACE])
    shards.add_argument("--json", action="store_true", dest="as_json")
    projection_profile = commands.add_parser(
        "projection-profile", help="Measure cold verified and warm cached Journal reads"
    )
    projection_profile.add_argument("--samples", type=int, default=5)


def _add_developer_certification_commands[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    for name in ("_lock-plan", "_run-plan"):
        command = commands.add_parser(name, help=argparse.SUPPRESS)
        command.add_argument("plan", type=Path)
        command.set_defaults(
            plan_inputs=None,
            inputs_file=None,
            extensions=None,
            agent_repository_root=None,
            agent_skill_root=None,
            allow_agent_acceptance=None,
            native_agent=None,
            native_workspace=None,
            native_profile=None,
            agent_model_profile=None,
            agent_providers_file=None,
            repair_attempts=None,
            review_passes=None,
            repair_write_root=None,
            repair_timeout=None,
            repair_step_timeout=None,
            all_repositories=False,
            priority=SchedulingPriority.NORMAL,
            update_skills=False,
        )
        if name == "_lock-plan":
            command.add_argument("--output", type=Path, required=True)
        else:
            command.add_argument(
                "--repository-id", action="append", dest="repository_ids", required=True
            )
            command.add_argument("--fleet-run-id")
            command.add_argument("--lock-file", type=Path, required=True)
            command.add_argument("--wait", action=argparse.BooleanOptionalAction, default=True)
            command.add_argument("--repair-handoff", action="store_true")
            command.add_argument("--json", action="store_true", dest="as_json")
            profile = command.add_mutually_exclusive_group()
            profile.add_argument(
                "--standard-local",
                action="store_const",
                const=True,
                default=None,
                dest="standard_local",
            )
            profile.add_argument(
                "--strict", action="store_const", const=False, dest="standard_local"
            )
    for name in (
        "bootstrap-certification",
        "preflight-certification-database",
        "reset-certification-state",
    ):
        command = commands.add_parser(name, help=argparse.SUPPRESS)
        command.add_argument("--state-root", required=True, type=Path)
        if name == "bootstrap-certification":
            command.add_argument("--require-strict-executor", action="store_true")
    require_success = commands.add_parser("require-plan-success", help=argparse.SUPPRESS)
    require_success.add_argument("--plan", required=True, type=Path)
    require_success.add_argument("--repository-id", required=True)
    require_success.add_argument("--source-root", required=True, type=Path)
    require_success.add_argument("--lock-file", required=True, type=Path)
    # Internal verification only; not a Fleet admission or enrollment command.
    require_success.add_argument("--fleet-run-id")


def _add_developer_capability_commands[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    capability = commands.add_parser(
        "capability", help="Trace or scaffold the capability golden path"
    )
    actions = capability.add_subparsers(dest="capability_action")
    show = actions.add_parser("show", help="Show every owner for one registered capability")
    show.add_argument("capability_id")
    scaffold = actions.add_parser("scaffold", help="Generate a capability implementation packet")
    scaffold.add_argument("--id", required=True, dest="capability_id")
    scaffold.add_argument(
        "--action", required=True, choices=[action.value for action in OperationAction]
    )
    scaffold.add_argument(
        "--runner", required=True, choices=[kind.value for kind in CapabilityRunnerKind]
    )
    scaffold.add_argument(
        "--target-kind",
        default=CapabilityTargetKind.NONE.value,
        choices=[kind.value for kind in CapabilityTargetKind],
    )
    scaffold.add_argument("--label", required=True)
    scaffold.add_argument("--description", required=True)
    scaffold.add_argument(
        "--safety",
        required=True,
        choices=[item.value for item in CommandSafety],
        help="Explicit repository/environment effect class; never inferred.",
    )
    scaffold.add_argument("--output", type=Path)


def _add_developer_effect_commands[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    commands.add_parser(
        "effect-quarantines", help="List repository effects that require recovery inspection"
    )
    acknowledge = commands.add_parser(
        "acknowledge-effect",
        help="Acknowledge one inspected partial or indeterminate repository effect",
    )
    acknowledge.add_argument("operation_id")
    acknowledge.add_argument("--note", default="Inspected manually")
    reconcile = commands.add_parser(
        "reconcile-effect",
        help="Re-run evidence-based reconciliation for one quarantined repository effect",
    )
    reconcile.add_argument("operation_id")
    invariants = commands.add_parser(
        "invariants", help="Audit cross-store invariants or print an explicit repair plan"
    )
    invariants.add_argument(
        "invariant_action", nargs="?", choices=("check", "repair-plan"), default="check"
    )


def _add_self_commands[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    self_parser = subparsers.add_parser("self", help="Verify and certify this Oh-Goon source")
    commands = self_parser.add_subparsers(dest="self_command", required=True)
    setup = commands.add_parser("setup", help="Prepare self-verification prerequisites")
    setup.add_argument(
        "--parent-zip",
        type=Path,
        help="Stage the exact canonical parent checkpoint ZIP required for cumulative patch proof",
    )
    verify = commands.add_parser(
        "verify", help="Run or inspect the canonical fast self-verification Plan"
    )
    verify.add_argument(
        "--plan",
        action="store_true",
        help="Show the canonical bounded verification/checkpoint Plan without executing it",
    )
    verify.add_argument("--json", action="store_true", dest="as_json")
    verify.add_argument(
        "--verbose",
        action="store_true",
        help="Include commands, identities, evidence and blocked transitions",
    )
    verify.add_argument(
        "--authorize",
        action="store_true",
        help="Explicitly authorize full self-verification (broad qualification)",
    )
    certify = commands.add_parser("certify", help="Run the canonical self-certification Plan")
    certify.add_argument("--plan", action="store_true", help=argparse.SUPPRESS)
    certify.add_argument("--json", action="store_true", dest="as_json", help=argparse.SUPPRESS)
    certify.add_argument("--verbose", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("version", help="Display the Oh-Goon source version")
