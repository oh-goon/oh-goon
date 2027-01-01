from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from oh_goon._application_foundation import RuntimeStartupPurpose
    from oh_goon.core.models.run_resources import RunResourceEnvelopeEvidence
    from oh_goon.engine.git import GitService
    from oh_goon.integrations.fleet_plan_process_isolation import ProcessIsolationBackend
    from oh_goon.integrations.run_resource_envelope import ResolvedRunResourceScope
    from oh_goon.services.fleet_prework_provisioner import FleetPreworkProvisioner

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_enforcer import run_enforcer_compare_command
from oh_goon.cli_local_state import check_local_state_for_startup, run_local_state_command
from oh_goon.cli_logs import run_logs_command
from oh_goon.cli_open import run_open_command
from oh_goon.cli_parser import build_parser
from oh_goon.cli_start import run_start_command
from oh_goon.cli_status import run_status_command
from oh_goon.cli_stop import run_stop_command
from oh_goon.core.enforcer_lace_trust import TrustProtocolError
from oh_goon.core.errors import DatabaseSchemaMismatch, FleetDomainError
from oh_goon.runtime.database import DatabasePathIdentityLost
from oh_goon.runtime.storage_health import storage_unavailable_reason


def _print_runtime_database_identity_lost(reason: str) -> None:
    print("OH-GOON RUNTIME DATABASE IDENTITY LOST")
    print("Reason: the original SQLite identity owner could not establish database identity.")
    print(
        "The admitted SQLite identity could not be re-proven after bounded observation-only checks."
    )
    print(
        "Oh-Goon will not recreate/repair the database or replay a Plan, Step, or external effect."
    )
    print(
        "For isolated certification state, preserve this diagnostic before using "
        "make certification-state-reset; then rerun make certify."
    )
    print(
        "If the failure repeats after reset, treat it as a source/storage defect, "
        "not as disposable-cache damage."
    )
    print("Native package-manager state is outside certification control-state reset authority.")


def _print_runtime_storage_unavailable(reason: str) -> None:
    print("OH-GOON RUNTIME STORAGE UNAVAILABLE")
    print("Reason: the original storage owner reported unavailable execution storage.")
    print("Execution evidence/state storage became unavailable after runtime startup.")
    print("This is an environment/storage failure, not a source or test result.")
    print("Restore writable host storage, then rerun the owning command.")


def _print_runtime_json_failure(code: str) -> None:
    import json

    print(
        json.dumps(
            {
                "schema": "oh-goon.cli-runtime-error/v1",
                "status": "error",
                "code": code,
                "safe_next_action": "Preserve existing state and inspect the selected runtime/storage authority before retrying; this diagnostic grants no reset, repair or replay authority.",
            }
        )
    )


def _shutdown_after_primary_failure(runtime: ApplicationRuntime) -> None:
    """Never let secondary shutdown storage loss mask the command's primary failure."""

    try:
        runtime.shutdown(wait_for_runs=False)
    except Exception as exc:
        reason = storage_unavailable_reason(exc)
        if reason is not None:
            return
        # A primary exception is already in flight. Shutdown is cleanup and must not
        # replace that primary semantic failure with a secondary cleanup traceback.
        return


def _shutdown_after_completed_command(
    runtime: ApplicationRuntime,
) -> tuple[str, str] | None:
    try:
        runtime.shutdown(wait_for_runs=False)
    except DatabasePathIdentityLost as exc:
        return ("database_identity", str(exc))
    except Exception as exc:
        reason = storage_unavailable_reason(exc)
        if reason is not None:
            return ("storage", reason)
        raise
    return None


def _first_command_result(
    args: argparse.Namespace, handlers: Sequence[Callable[[argparse.Namespace], int | None]]
) -> int | None:
    for handler in handlers:
        result = handler(args)
        if result is not None:
            return result
    return None


def _run_pre_runtime_command(args: argparse.Namespace) -> int | None:
    if args.command == "runs" and args.runs_command == "export-evidence":
        from oh_goon.cli_trial_evidence import run_trial_evidence_export

        return run_trial_evidence_export(args)
    if args.command == "runs" and args.runs_command == "supervision":
        from oh_goon.cli_campaign_control import run_supervision_control

        return run_supervision_control(args)
    if args.command == "runs" and args.runs_command == "campaign-control":
        from oh_goon.cli_campaign_control import run_campaign_control

        return run_campaign_control(args)
    if args.command == "storage":
        from oh_goon.cli_storage import run_storage_command

        return run_storage_command(args)
    result = _first_command_result(
        args,
        (
            run_local_state_command,
            run_status_command,
            run_open_command,
            run_logs_command,
            run_stop_command,
            run_start_command,
        ),
    )
    if result is not None:
        return result
    if args.command == "serve":
        return _run_serve_command(args)
    if args.command in {"self", "dev"}:
        from oh_goon.cli_self import run_self_command

        result = run_self_command(args)
        if result is not None:
            return result
    result = run_enforcer_compare_command(args)
    if result is not None:
        return result
    if args.command == "dev":
        from oh_goon.cli_developer import run_state_free_developer_command

        return run_state_free_developer_command(args)
    return None


def _scheduled_agent_serve_selection(
    args: argparse.Namespace,
) -> tuple[ProcessIsolationBackend, GitService] | None:
    from oh_goon.cli_result import CliUsageRejected
    from oh_goon.core.errors import FleetPlanInvalid

    workspace = args.scheduled_agent_workspace
    profile = args.scheduled_agent_profile
    catalog = args.scheduled_agent_catalog
    if workspace is None and profile is None and catalog is None:
        return None
    if workspace is None or profile is None or catalog is None:
        raise CliUsageRejected(
            "SCHEDULED_AGENT_SELECTION_REQUIRED",
            "Pass --scheduled-agent-workspace, --scheduled-agent-profile and --scheduled-agent-catalog together.",
        )

    from oh_goon.cli_ai import resolve_native_cli_selection
    from oh_goon.core.models.agent_providers import PiSessionIntent
    from oh_goon.integrations.agent_provider_client import require_provider_key_file_separation
    from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation

    workspace = workspace.expanduser().resolve(strict=True)
    catalog = catalog.expanduser().resolve(strict=True)
    if not workspace.is_dir() or not catalog.is_file():
        raise FleetPlanInvalid(
            "Scheduled Agent serve requires an existing Git root and catalog file"
        )
    session = PiSessionIntent(mode="ephemeral")
    selected, isolation, git = resolve_native_cli_selection(
        agent="pi",
        profile=profile,
        workspace=workspace,
        config_file=catalog,
        session=session,
        role="review",
    )
    if (
        not isinstance(isolation, BubblewrapProcessIsolation)
        or selected.agent != "pi"
        or selected.interactive
        or selected.connection is None
        or selected.profile.backend != "bubblewrap"
        or selected.session != session
    ):
        raise FleetPlanInvalid(
            "Scheduled Agent serve requires an ephemeral managed Pi Bubblewrap profile"
        )
    require_provider_key_file_separation(selected.connection, (workspace,))
    return isolation, git


def _run_serve_command(args: argparse.Namespace) -> int:
    from oh_goon.api.local_access import ensure_local_access_token

    try:
        scheduled = _scheduled_agent_serve_selection(args)
    except (FleetDomainError, OSError, ValueError) as exc:
        from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic

        print_safe_plan_diagnostic(exc, as_json=False)
        return 2
    if check_local_state_for_startup() != 0:
        return 2
    token = ensure_local_access_token()
    print("oh-goon local API")
    print(f"Local access token: {token}")
    print("Send it as X-Oh-Goon-Local-Access on API requests.")
    import uvicorn

    if scheduled is None:
        uvicorn.run("oh_goon.api.app:app", host=args.host, port=args.port, reload=False)
        return 0

    from oh_goon.api.app import create_app
    from oh_goon.api.dependencies import bind_application_startup

    isolation, git = scheduled

    def build() -> ApplicationRuntime:
        try:
            runtime = _build_application_runtime(
                standard_local=True, standard_process_isolation=isolation, native_git_service=git
            )
        except (FleetDomainError, OSError, ValueError) as exc:
            from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic

            print_safe_plan_diagnostic(exc, as_json=False)
            raise RuntimeError("The selected scheduled Agent runtime did not initialize") from None
        if runtime is None:
            raise RuntimeError("The selected scheduled Agent runtime did not initialize")
        return runtime

    with bind_application_startup(build):
        uvicorn.run(
            create_app(local_access_token=token), host=args.host, port=args.port, reload=False
        )
    return 0


def _build_application_runtime(
    *,
    fleet_provisioner: FleetPreworkProvisioner | None = None,
    standard_local: bool | None = None,
    standard_process_isolation: ProcessIsolationBackend | None = None,
    git_service: GitService | None = None,
    native_git_service: GitService | None = None,
    startup_purpose: RuntimeStartupPurpose = "application",
    as_json: bool = False,
    readback_id: str | None = None,
    schedule_action: str | None = None,
    run_resource_scope: ResolvedRunResourceScope | None = None,
    run_resource_envelope: RunResourceEnvelopeEvidence | None = None,
) -> ApplicationRuntime | None:
    try:
        if startup_purpose == "observation":
            return ApplicationRuntime.build(startup_purpose="observation")
        if run_resource_scope is not None or run_resource_envelope is not None:
            return ApplicationRuntime.build(
                standard_local=standard_local,
                run_resource_scope=run_resource_scope,
                run_resource_envelope=run_resource_envelope,
                startup_purpose=startup_purpose,
            )
        if fleet_provisioner is not None:
            return ApplicationRuntime.build(fleet_provisioner=fleet_provisioner)
        if startup_purpose == "workflow":
            return ApplicationRuntime.build(
                standard_local=standard_local,
                standard_process_isolation=standard_process_isolation,
                git_service=git_service,
                startup_purpose="workflow",
            )
        if native_git_service is not None:
            return ApplicationRuntime.build(
                standard_local=standard_local,
                standard_process_isolation=standard_process_isolation,
                git_service=git_service,
                native_git_service=native_git_service,
            )
        if git_service is not None:
            return ApplicationRuntime.build(
                standard_local=standard_local,
                standard_process_isolation=standard_process_isolation,
                git_service=git_service,
            )
        return ApplicationRuntime.build(standard_local=standard_local)
    except DatabaseSchemaMismatch as exc:
        if startup_purpose == "observation":
            _print_readback_failure(
                exc, as_json=as_json, fleet_run_id=readback_id, schedule_action=schedule_action
            )
            return None
        if as_json:
            _print_runtime_json_failure("STATE_SCHEMA_INCOMPATIBLE")
        else:
            print(
                "Runtime startup refused: STATE_SCHEMA_INCOMPATIBLE. Inspect the selected state with doctor."
            )
    except DatabasePathIdentityLost as exc:
        if startup_purpose == "observation":
            _print_readback_failure(
                exc, as_json=as_json, fleet_run_id=readback_id, schedule_action=schedule_action
            )
            return None
        if as_json:
            _print_runtime_json_failure("RUNTIME_DATABASE_IDENTITY_LOST")
        else:
            _print_runtime_database_identity_lost(str(exc))
    except Exception as exc:
        if startup_purpose == "observation":
            if isinstance(
                exc, (FleetDomainError, OSError, UnicodeError, ValueError, sqlite3.Error)
            ):
                _print_readback_failure(
                    exc, as_json=as_json, fleet_run_id=readback_id, schedule_action=schedule_action
                )
                return None
        reason = storage_unavailable_reason(exc)
        if reason is None:
            raise
        if as_json:
            _print_runtime_json_failure("RUNTIME_STORAGE_UNAVAILABLE")
        else:
            _print_runtime_storage_unavailable(reason)
    return None


def _print_readback_failure(
    exc: Exception, *, as_json: bool, fleet_run_id: str | None, schedule_action: str | None = None
) -> None:
    code = (
        "STATE_SCHEMA_INCOMPATIBLE"
        if isinstance(exc, DatabaseSchemaMismatch)
        else (
            "STATE_IDENTITY_UNAVAILABLE"
            if isinstance(exc, DatabasePathIdentityLost)
            else "STATE_OBSERVATION_UNAVAILABLE"
        )
    )
    action = "Preserve existing state and inspect local-state compatibility with its original runtime; readback does not initialize, repair or recover state."
    if as_json:
        import json

        scope: dict[str, str | None]
        if schedule_action:
            from oh_goon.cli_schedules import SCHEDULE_SCHEMA

            scope = {"schema": SCHEDULE_SCHEMA, "action": schedule_action}
        else:
            scope = {"schema": "oh-goon.plan-run-read-error/v1", "fleet_run_id": fleet_run_id}
        print(
            json.dumps(
                {
                    **scope,
                    "status": "error",
                    "code": code,
                    "safe_next_action": action,
                },
                sort_keys=True,
            )
        )
    else:
        subject = "Schedule" if schedule_action else "Run"
        print(f"{subject} readback refused: {code}")
        print(action)


def _execute_stateful_command(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    try:
        from oh_goon.cli_runtime import run_stateful_command

        result = run_stateful_command(runtime, args)
    except BaseException as exc:
        _shutdown_after_primary_failure(runtime)
        if args.command == "runs" and isinstance(exc, (sqlite3.Error, OSError)):
            _print_readback_failure(exc, as_json=args.as_json, fleet_run_id=args.fleet_run_id)
            return 2
        if isinstance(exc, DatabasePathIdentityLost):
            if getattr(args, "as_json", False):
                _print_runtime_json_failure("RUNTIME_DATABASE_IDENTITY_LOST")
            else:
                _print_runtime_database_identity_lost(str(exc))
            return 2
        reason = storage_unavailable_reason(exc)
        if reason is None:
            raise
        if getattr(args, "as_json", False):
            _print_runtime_json_failure("RUNTIME_STORAGE_UNAVAILABLE")
        else:
            _print_runtime_storage_unavailable(reason)
        return 2

    shutdown_failure = _shutdown_after_completed_command(runtime)
    if shutdown_failure is not None:
        kind, reason = shutdown_failure
        if getattr(args, "as_json", False):
            from oh_goon.cli_result import record_cli_cleanup_failure

            record_cli_cleanup_failure(
                "RUNTIME_DATABASE_IDENTITY_LOST"
                if kind == "database_identity"
                else "RUNTIME_STORAGE_UNAVAILABLE"
            )
        elif kind == "database_identity":
            _print_runtime_database_identity_lost(reason)
        else:
            _print_runtime_storage_unavailable(reason)
        return result if result != 0 else 2
    return result


def _prepare_registered_workflow(args: argparse.Namespace) -> int:
    """Compose explicit registration around the original preparation and lock owners."""
    from oh_goon.cli_configuration import (
        prepare_configuration,
        register_prepared_configuration_target,
    )
    from oh_goon.cli_lock import (
        generate_stateless_lock,
        prepare_stateless_lock,
        run_lock_with_owner,
    )
    from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic
    from oh_goon.services.run_configuration import (
        load_run_configuration,
        resolve_run_configuration_targets,
    )

    try:
        snapshot = load_run_configuration(args.configuration)
        targets = resolve_run_configuration_targets(snapshot)
        prepare_configuration(args, snapshot=snapshot, targets=targets)
        lock_owner = prepare_stateless_lock(args)
        if any(not target.registered for target in targets):
            locations = ApplicationRuntime.build_registration_service()
            register_prepared_configuration_target(args, locations)
        lock = generate_stateless_lock(args, lock_owner=lock_owner)
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            import json

            from oh_goon.cli_result import CliTermination

            report = {
                "schema": "oh-goon.workflow-prepare/v1",
                "status": "interrupted",
                "code": "CLI_INTERRUPTED",
                "target_registration": getattr(args, "_target_registration", None),
                "safe_next_action": "Inspect retained target-registration and lock facts before retrying; interruption grants no repair, replay or rollback authority.",
            }
            if args.as_json:
                print(json.dumps(report, sort_keys=True))
            else:
                print(report["safe_next_action"])
            return 143 if isinstance(exc, CliTermination) else 130
        identity_lost = isinstance(exc, DatabasePathIdentityLost)
        storage_reason = storage_unavailable_reason(exc)
        if identity_lost or storage_reason is not None:
            if args.as_json:
                import json

                print(
                    json.dumps(
                        {
                            "schema": "oh-goon.workflow-prepare/v1",
                            "status": "error",
                            "code": "RUNTIME_DATABASE_IDENTITY_LOST"
                            if identity_lost
                            else "RUNTIME_STORAGE_UNAVAILABLE",
                            "safe_next_action": "Preserve existing state and inspect local-state compatibility and host storage before retrying. This refusal does not authorize repair, reset or replay.",
                            "target_registration": getattr(args, "_target_registration", None),
                        },
                        sort_keys=True,
                    )
                )
            elif identity_lost:
                _print_runtime_database_identity_lost(str(exc))
            else:
                assert storage_reason is not None
                _print_runtime_storage_unavailable(storage_reason)
            return 2
        if not isinstance(exc, (FleetDomainError, OSError, UnicodeError, ValueError)):
            raise
        print_safe_plan_diagnostic(
            exc,
            as_json=args.as_json,
            target_registration=getattr(args, "_target_registration", None),
        )
        return 2
    return run_lock_with_owner(args, lambda *_args, **_kwargs: lock)


def main(
    argv: list[str] | None = None,
    *,
    fleet_provisioner: FleetPreworkProvisioner | None = None,
) -> int:
    from oh_goon.cli_result import invoke_cli

    arguments = list(sys.argv[1:] if argv is None else argv)
    options = arguments[: arguments.index("--")] if "--" in arguments else arguments
    return invoke_cli(
        lambda: _main(arguments, fleet_provisioner=fleet_provisioner),
        possible_json=any(option == "--json" or option.startswith("--json=") for option in options),
        propagate=(TrustProtocolError,) if fleet_provisioner is not None else (),
    )


def _main(
    argv: list[str] | None = None,
    *,
    fleet_provisioner: FleetPreworkProvisioner | None = None,
) -> int:
    """Run the CLI; only an in-process deployment can transport Fleet authority.

    The shell executable passes no provisioner. This keyword accepts only the
    original deployment-owned object, not a Run/Plan parameter, file, environment
    name or serialized credential. Membership is a pre-runtime ingress check,
    *not* admission; the original lifecycle still resolves and reobserves it.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    from oh_goon.cli_result import CliUsageRejected, select_json_output

    select_json_output(bool(getattr(args, "as_json", False)))
    if (
        args.command == "run"
        and (args.resume_review or args.failover_model)
        and (not args.supervise_repair or not args.failover_model or args.failover_provider)
    ):
        raise CliUsageRejected(
            "NATIVE_REVIEW_SELECTION_REQUIRED",
            "Select --supervise-repair with one or more --failover-model choices and no direct provider switch.",
        )
    if args.command == "run" and args.failover_provider and not args.supervise_repair:
        raise CliUsageRejected(
            "REPAIR_FAILOVER_SELECTION_INVALID",
            "Use --failover-provider with --authorize-repair and --supervise-repair CAMPAIGN_ID.",
        )
    if args.command == "run" and args.supervise_repair is not None:
        if (
            len(args.supervise_repair) != 1
            or not args.authorize_repair
            or fleet_provisioner is not None
            or args._resource_handoff is not None
        ):
            raise CliUsageRejected(
                "REPAIR_SUPERVISION_SELECTION_INVALID",
                "Use --authorize-repair and one --supervise-repair CAMPAIGN_ID on a local repair.",
            )
        args.fleet_run_id = args.supervise_repair[0]
    if args.command == "run" and getattr(args, "detach", False):
        # Detachment is pre-runtime: admit the same command without
        # --detach under a systemd --user unit and return at once,
        # before configuration loading or runtime startup. An
        # in-process deployment handoff cannot be transported into
        # the detached child, so it is refused rather than degraded.
        if fleet_provisioner is not None:
            print(
                "run --detach cannot use an in-process deployment handoff",
                file=sys.stderr,
            )
            return 2
        from oh_goon.cli_run_detach import detach_run_command

        return detach_run_command(args, list(argv) if argv is not None else sys.argv[1:])
    if args.command == "runs":
        if (
            args.runs_command not in {"list", "export-artifact"}
            and not getattr(args, "last", False)
            and (getattr(args, "repository_id", None) or getattr(args, "plan_id", None))
        ):
            raise CliUsageRejected(
                "RUN_SCOPE_WITHOUT_LAST",
                "Select an exact Run ID alone, or use --last with both exact --repository-id and --plan-id.",
            )
        if getattr(args, "last", False) and not (
            getattr(args, "repository_id", None) and getattr(args, "plan_id", None)
        ):
            raise CliUsageRejected(
                "RUN_SCOPE_REQUIRED",
                "Select both exact --repository-id and --plan-id from runs list in this state root.",
            )
        if getattr(args, "follow", False) and getattr(args, "as_json", False):
            raise CliUsageRejected(
                "JSON_FOLLOW_UNSUPPORTED",
                "Use bounded JSON snapshots with --after, or text --follow while the original owner is active.",
            )
    if args.command is None:
        parser.print_help()
        return 0
    resource_handoff = None
    resource_evidence = None
    if fleet_provisioner is not None:
        from oh_goon.services.fleet_prework_provisioner import FleetPreworkProvisioner

        if type(fleet_provisioner) is not FleetPreworkProvisioner:
            raise TrustProtocolError("original deployment FleetPreworkProvisioner required")
        if args.command != "run" and not (
            args.command == "dev" and args.dev_command == "_run-plan"
        ):
            raise TrustProtocolError(
                "Fleet deployment handoff is only valid for a selected run or internal certification run"
            )
        # Enrollment precedes all config/source reads and runtime mutation.
        fleet_provisioner.require_enrolled_identity(args.fleet_run_id)

    if args.command == "dev" and args.dev_command in {"_lock-plan", "_run-plan"}:
        from oh_goon.core.errors import FleetPlanInvalid
        from oh_goon.core.template_identity import TemplateClassification, template_classification
        from oh_goon.runtime.plan_templates import PlanTemplateStore
        from oh_goon.runtime.template_discovery import template_package

        store = PlanTemplateStore()
        selected = args.plan.resolve()
        relative = selected.relative_to(store.root) if selected.is_relative_to(store.root) else None
        if relative is None or len(relative.parts) != 3 or relative.name != "plan.yml":
            raise FleetPlanInvalid(
                "Internal certification ingress requires its exact shipped internal Plan"
            )
        key = "/".join(relative.parts[:2])
        if (
            template_classification(key, kind="Plan")
            is not TemplateClassification.INTERNAL_SELF_HOSTING
        ):
            raise FleetPlanInvalid("Internal certification ingress requires an internal Plan")
        _, directory = template_package(store.root, key, source_name="plan.yml", kind="Plan")
        if selected != directory / "plan.yml":
            raise FleetPlanInvalid("Internal certification ingress requires its canonical source")
        if args.dev_command == "_lock-plan":
            args.command = "lock"
        else:
            args.command, args.plan_command = "plan", "run"

    if args.command == "workflow":
        refresh = set(getattr(args, "refresh", ()))
        args.update_goons = "goons" in refresh
        args.update_applications = "applications" in refresh
        args.update_skills = "skills" in refresh

    if args.command == "workflow" and args.workflow_command in {"inspect", "validate", "preview"}:
        from oh_goon.cli_configuration import run_config_command

        return run_config_command(args)

    if args.command == "workflow" and args.workflow_command == "prepare" and args.register_target:
        return _prepare_registered_workflow(args)

    if hasattr(args, "configuration"):
        from oh_goon.cli_configuration import (
            prepare_configuration,
            require_run_repair_authorization,
        )
        from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic
        from oh_goon.services.run_configuration import load_run_configuration

        try:
            if getattr(args, "_resource_handoff", None) is not None:
                if fleet_provisioner is not None:
                    raise FleetDomainError(
                        "Deployment execution cannot restore a local resource handoff"
                    )
                from oh_goon.cli_run_resources import verify_run_resource_handoff

                resource_handoff, resource_evidence = verify_run_resource_handoff(
                    args._resource_handoff, args.configuration
                )
                resource_handoff.state.restore()
                snapshot = resource_handoff.snapshot
                args.fleet_run_id = resource_handoff.scope.fleet_run_id
            else:
                snapshot = load_run_configuration(args.configuration)
            if args.command == "run":
                from oh_goon.services.run_configuration import select_implementation_milestone

                args.milestone = select_implementation_milestone(
                    snapshot, args.implementation_plan, args.phase, args.allow_final_qualification
                )
            if snapshot.selection.resources is not None:
                if args.command == "run" and resource_handoff is None:
                    require_run_repair_authorization(snapshot, authorized=args.authorize_repair)
                    if fleet_provisioner is not None:
                        raise FleetDomainError(
                            "Deployment execution cannot select local Run resources"
                        )
                    from oh_goon.cli_run_resources import run_with_resource_envelope

                    return run_with_resource_envelope(
                        args, snapshot, list(argv) if argv is not None else sys.argv[1:]
                    )
                if args.command not in {"run", "lock", "workflow"}:
                    raise FleetDomainError(
                        "Whole-Run resources require the ordinary waited run command"
                    )
            prepare_configuration(args, snapshot=snapshot)
        except (FleetDomainError, OSError, UnicodeError, ValueError) as exc:
            print_safe_plan_diagnostic(exc, as_json=bool(getattr(args, "as_json", False)))
            return 2
        if args.command == "run":
            args.command, args.plan_command = "plan", "run"
    standard_local = None
    if args.command == "plan" and args.plan_command == "run":
        from oh_goon._application_foundation import standard_local_profile

        standard_local = standard_local_profile(
            args.standard_local, deployment_selected=fleet_provisioner is not None
        )
        args.standard_local = standard_local
        if standard_local and (fleet_provisioner is not None or not args.wait):
            parser.error(
                "local execution waits for completion and cannot use deployment enrollment"
            )

    if args.command in {"init", "templates"}:
        from oh_goon.cli_templates import run_template_command

        return run_template_command(args)

    if args.command == "ai":
        from oh_goon.cli_ai import run_ai_command

        return run_ai_command(args)

    if args.command == "agent" and args.agent_command == "providers":
        from oh_goon.cli_agent_providers import run_provider_command

        return run_provider_command(args)

    if args.command == "agent" and args.agent_command == "setup":
        from oh_goon.cli_agent_providers import run_native_setup_command

        return run_native_setup_command(args)

    if args.command == "agent" and args.agent_command == "warmup":
        from oh_goon.cli_agent_providers import run_native_warmup_command

        return run_native_warmup_command(args)

    if args.command == "agent" and args.agent_command == "service":
        from oh_goon.cli_agent_services import run_service_command

        return run_service_command(args)

    if args.command == "plan":
        if args.plan_command == "diff":
            from oh_goon.cli_plan_definition_commands import _diff_pre_runtime

            return _diff_pre_runtime(args)
        if args.plan_command == "check":
            from oh_goon.cli_plan_definition_commands import _check_pre_runtime

            return _check_pre_runtime(args)

    if args.command == "agent":
        from oh_goon.cli_agent_patch_apply import run_selected_proposal

        return run_selected_proposal(args)

    # Preparation retains the original stateless lock owner; the private dev
    # ingress is distinct from the public workflow grammar.
    if args.command == "lock" or (
        args.command == "workflow" and args.workflow_command == "prepare"
    ):
        from oh_goon.cli_lock import run_stateless_lock

        return run_stateless_lock(args)

    if args.command == "campaign" and not getattr(args, "campaign_id", None):
        from oh_goon.cli_campaign_plan import run_campaign_plan_command

        return run_campaign_plan_command(args)

    if args.command == "doctor":
        from oh_goon.cli_runtime_state import (
            run_basic_doctor,
            run_runtime_doctor,
            run_startup_doctor,
        )

        if getattr(args, "all_checks", False):
            return run_startup_doctor(args)
        return run_runtime_doctor(args) if args.runtime else run_basic_doctor(args)

    if args.command == "app":
        args.command = args.app_command

    direct_result = _run_pre_runtime_command(args)
    if direct_result is not None:
        return direct_result

    startup_purpose: RuntimeStartupPurpose = (
        "workflow"
        if hasattr(args, "_run_configuration") and fleet_provisioner is None
        else "application"
    )
    if args.command == "plan" and args.plan_command == "run" and args.native_agent is not None:
        if not standard_local or not args.wait:
            parser.error("native Agent execution requires ordinary waited execution")
        try:
            from oh_goon.cli_ai import native_plan_selection

            selected, isolation, git = native_plan_selection(args)
        except (FleetDomainError, OSError, ValueError) as exc:
            from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic

            print_safe_plan_diagnostic(
                exc,
                as_json=bool(getattr(args, "as_json", False)),
                pi_session=getattr(args, "_pi_session", None),
            )
            return 2
        args._native_agent = selected
        runtime = _build_application_runtime(
            standard_local=standard_local,
            standard_process_isolation=isolation,
            git_service=git,
            startup_purpose=startup_purpose,
            as_json=bool(getattr(args, "as_json", False)),
        )
    elif args.command == "runs" and args.runs_command in {
        "start-parallel",
        "parallel-work",
        "cancel-parallel",
        "parallel-notes",
        "advance-candidate",
        "branch-advance",
        "start-round",
    }:
        from oh_goon.cli_parallel_agents import run_parallel_agent_command

        return run_parallel_agent_command(args)
    elif args.command == "campaign":
        runtime = _build_application_runtime(
            startup_purpose="observation", as_json=args.as_json, readback_id=args.campaign_id
        )
    elif args.command == "schedules":
        mutating = args.schedules_command in {"disable", "delete"}
        if mutating and (
            len(args.generation_id) != 1
            or not args.generation_id[0].strip()
            or len(args.record_version) != 1
            or args.record_version[0] < 0
        ):
            raise CliUsageRejected(
                "SCHEDULE_VERSION_REQUIRED",
                "Use one --generation-id and one nonnegative --record-version from schedules show.",
            )
        from oh_goon.integrations.hashmarks import HashmarksRuntimeContractError

        try:
            runtime = _build_application_runtime(
                startup_purpose="workflow" if mutating else "observation",
                as_json=args.as_json,
                schedule_action=None if mutating else args.schedules_command,
            )
        except HashmarksRuntimeContractError as exc:
            raise CliUsageRejected(
                "SCHEDULE_RUNTIME_UNAVAILABLE",
                "Check the selected runtime with oh-goon doctor before changing a Schedule.",
            ) from exc
    elif args.command == "runs":
        runtime = _build_application_runtime(
            startup_purpose=(
                "application"
                if args.runs_command in {"continue", "reconcile"}
                else "workflow"
                if args.runs_command in {"retire-candidate", "retire-pi-session"}
                else "observation"
            ),
            as_json=args.as_json,
            readback_id=getattr(args, "fleet_run_id", None),
        )
    else:
        if resource_handoff is not None:
            runtime = _build_application_runtime(
                standard_local=standard_local,
                run_resource_scope=resource_handoff.scope,
                run_resource_envelope=resource_evidence,
                startup_purpose=startup_purpose,
                as_json=bool(getattr(args, "as_json", False)),
            )
        else:
            runtime = _build_application_runtime(
                fleet_provisioner=fleet_provisioner,
                standard_local=standard_local,
                startup_purpose=startup_purpose,
                as_json=bool(getattr(args, "as_json", False)),
            )
    if runtime is None:
        return 2
    result = _execute_stateful_command(runtime, args)
    if resource_handoff is not None and resource_evidence is not None:
        from oh_goon.cli_run_resources import publish_terminal_run_resource_context

        try:
            publish_terminal_run_resource_context(runtime, resource_handoff, resource_evidence)
        except Exception:
            print("RUN_RESOURCE_OBSERVATION_CONTEXT_INCOMPLETE", file=sys.stderr)
            return result if result != 0 else 2
    if result >= 0:
        return result
    parser.print_help()
    return 0
