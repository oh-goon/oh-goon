from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import FrameType
from typing import Any, TypedDict

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_agent_providers import agent_connection_from_args
from oh_goon.cli_plan_definition_commands import _check, _diff
from oh_goon.cli_plan_inputs import plan_inputs
from oh_goon.cli_plan_run_readback import (
    print_run_completion,
    run_completion_facts,
    run_plan_readback,
)
from oh_goon.cli_plan_summary import captured_workflow_summary
from oh_goon.cli_result import CliTermination
from oh_goon.core.errors import FleetDomainError, FleetPlanInvalid, StateConflict
from oh_goon.core.models.agent_goal import AgentGoalPolicy
from oh_goon.core.models.agent_providers import AgentConnection, ResolvedNativeAgent
from oh_goon.core.models.agent_repair import AgentRepairBudget, AgentRepairResult
from oh_goon.core.models.caller_input_file import CallerInputFileIdentity
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_evidence import (
    FailedPlanStepExecution,
    FailedPlanStepTeardownEvidence,
    PlanStepExecution,
)
from oh_goon.core.models.game_tape import GameTapeStepExecution
from oh_goon.core.models.game_tape_live_output import GameTapeLiveOutputBatch
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.run import FailedFleetRun, FleetRunDetail, FleetRunState
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.projections.agent_campaign import project_agent_campaign
from oh_goon.core.vocabulary import FleetRunOutcome, GameTapeStatus
from oh_goon.integrations.exact_file_write import ExactPublicationDurabilityError
from oh_goon.services.fleet_plan_resolution_context import AgentConnectionSelection
from oh_goon.services.fleet_plan_source_graph import FleetPlanSourceGraph
from oh_goon.services.run_configuration import NormalizedRunConfiguration

PlanHandler = Callable[[ApplicationRuntime, argparse.Namespace], int]


class _AgentReviewRepairOptions(TypedDict, total=False):
    automatic_recovery: bool
    milestones: AgentGoalPolicy
    review_write_roots: tuple[str, ...]
    agent_connection: AgentConnection
    failover_connections: tuple[AgentConnection, ...]
    native_agent: ResolvedNativeAgent
    native_workspace: Path


class _AgentRunSelection(TypedDict, total=False):
    agent_connection: AgentConnectionSelection
    native_agent: ResolvedNativeAgent
    native_workspace: Path


class _PlanSourceIdentity(TypedDict, total=False):
    caller_input_file: CallerInputFileIdentity
    repository: Path
    source_graph: FleetPlanSourceGraph
    repository_goon: bool
    external_artifacts: tuple[tuple[str, bytes], ...]


def run_plan_command(runtime: ApplicationRuntime, args: argparse.Namespace) -> int | None:
    if args.command == "campaign":
        from oh_goon.cli_campaign_plan import run_campaign_plan_command

        return run_campaign_plan_command(args, runtime.runs)
    if args.command == "runs":
        if args.runs_command in {"verify-candidate", "export-candidate"}:
            from oh_goon.cli_candidate_workspace import run_parallel_candidate_command

            return run_parallel_candidate_command(runtime, args)
        if args.runs_command in {"candidate", "retire-candidate"}:
            from oh_goon.cli_candidate_workspace import run_candidate_workspace_command

            return run_candidate_workspace_command(runtime, args)
        if args.runs_command in {"pi-session", "retire-pi-session"}:
            from oh_goon.cli_pi_session import run_pi_session_command

            return run_pi_session_command(runtime, args)
        if args.runs_command in {"investigate", "continue"}:
            from oh_goon.cli_agent_continuation import run_agent_continuation_command

            return run_agent_continuation_command(runtime, args)
        if args.runs_command == "cancel":
            from oh_goon.cli_run_cancel import run_cancel_command

            return run_cancel_command(runtime, args)
        if args.runs_command == "reconcile":
            from oh_goon.cli_plan_run_readback import run_reconcile_command

            return run_reconcile_command(runtime, args)
        return (
            _export_artifact(runtime, args)
            if args.runs_command == "export-artifact"
            else run_plan_readback(runtime, args)
        )
    if args.command != "plan":
        return None
    handlers: dict[str, PlanHandler] = {
        "check": _check,
        "diff": _diff,
        "run": _run,
        "status": run_plan_readback,
        "events": run_plan_readback,
        "logs": run_plan_readback,
        "tape": run_plan_readback,
        "steps": run_plan_readback,
        "outputs": run_plan_readback,
        "handoff": run_plan_readback,
        "feedback": run_plan_readback,
        "campaign": run_plan_readback,
        "export-artifact": _export_artifact,
        "schedule": _schedule,
        "reschedule": _reschedule,
    }
    handler = handlers.get(args.plan_command)
    return handler(runtime, args) if handler is not None else 2


_RUN_RESULT_SCHEMA = "oh-goon.plan-run-result/v1"
_RUN_JSON_PROGRESS: ContextVar[bool] = ContextVar("oh_goon_run_json_progress", default=False)


def _export_artifact(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    schema = "oh-goon.plan-artifact-export/v1"
    try:
        exported = runtime.runs.export_artifact(
            args.fleet_run_id,
            step_id=args.step_id,
            artifact_path=args.artifact_path,
            destination=args.output,
            repository_id=args.repository_id,
        )
    except (FleetDomainError, OSError, ValueError) as exc:
        notes = getattr(exc, "__notes__", ())
        publication = (
            "VISIBLE_DURABILITY_UNVERIFIED"
            if isinstance(exc, ExactPublicationDurabilityError)
            else "NOT_CONFIRMED"
        )
        message = "Artifact export failed. Inspect the recorded Run, declared artifact, repository scope and destination; preserve any reported publication or cleanup evidence before retrying."
        if args.as_json:
            print(
                json.dumps(
                    {
                        "schema": schema,
                        "status": "error",
                        "code": "ARTIFACT_EXPORT_FAILED",
                        "safe_next_action": message,
                        "diagnostic_note_count": len(notes),
                        "diagnostic_notes": "withheld_private_exception_text",
                        "publication": publication,
                    }
                )
            )
        else:
            print(message)
            print(f"Publication: {publication}")
            if notes:
                print(
                    "Additional publication/cleanup diagnostic notes are present; their private text is withheld."
                )
        return 2
    result = {
        "schema": schema,
        "status": "exported",
        "fleet_run_id": exported.fleet_run_id,
        "repository_id": exported.repository_id,
        "step_id": exported.step_id,
        "artifact_path": exported.artifact_path,
        "destination": str(exported.destination),
        "sha256": exported.sha256,
        "byte_count": exported.byte_count,
        "reference_id": exported.reference_id,
        "cleanup_status": exported.cleanup_status,
        "cleanup_failure": "STAGING_CLEANUP_FAILED" if exported.cleanup_failure else None,
    }
    if args.as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"Exported: {exported.destination}")
        print(f"Recorded artifact: {exported.step_id}: {exported.artifact_path}")
        print(f"Verified: {exported.byte_count} bytes; sha256:{exported.sha256}")
        if exported.cleanup_failure is not None:
            print("Export completed; private staging cleanup failed: STAGING_CLEANUP_FAILED")
    return 0


def _run_result(
    *, fleet_run_id: str, plan_id: str | None, status: str, outcome: str | None = None
) -> dict[str, str | None]:
    """Presentation of original Fleet facts; never a second terminal classifier."""
    return {
        "schema": _RUN_RESULT_SCHEMA,
        "fleet_run_id": fleet_run_id,
        "plan_id": plan_id,
        "status": status,
        "outcome": outcome,
    }


def _request_cli_run_termination(_signum: int, _frame: FrameType | None) -> None:
    raise CliTermination


@contextmanager
def _waited_run_sigterm(wait: bool) -> Generator[None, None, None]:
    # Embedding threads and explicit caller signal handlers retain their native
    # authority. Only the ordinary executable's default or inherited-ignored
    # SIGINT/SIGTERM are adapted; supervisors such as `uv run` leave SIGINT
    # ignored in children, which would silently defeat Ctrl-C cancellation.
    if not wait or threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: dict[signal.Signals, Any] = {}
    for number in (signal.SIGTERM, signal.SIGINT):
        current = signal.getsignal(number)
        if current in (signal.SIG_DFL, signal.SIG_IGN):
            previous[number] = signal.signal(number, _request_cli_run_termination)
    try:
        yield
    finally:
        for number, handler in previous.items():
            if signal.getsignal(number) is _request_cli_run_termination:
                signal.signal(number, handler)


def _run(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    with _waited_run_sigterm(args.wait):
        return _run_selected(runtime, args)


def _run_selected(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    if getattr(args, "as_json", False) and args.repair_handoff:
        print(
            json.dumps(
                {
                    "schema": _RUN_RESULT_SCHEMA,
                    "status": "error",
                    "fleet_run_id": None,
                    "message": "--json and --repair-handoff cannot be combined",
                },
                sort_keys=True,
            )
        )
        return 2
    admitted = None
    as_json = bool(getattr(args, "as_json", False))
    try:
        # Production CLI execution must have an explicitly enrolled Run before
        # reading any Plan, parsing inputs, or invoking native Plan preparation.
        # The Fleet lifecycle owns this fence; it is not a second compiler.
        runtime.plans.require_cli_plan_preparation(args.fleet_run_id)
        # Only after the exact enrolled-Run preflight may caller bytes be read.
        # The frozen target transports the identity; the original Fleet owners
        # reprove it before admission and again on the worker before any work.
        repair_budget = _selected_repair_budget(args)
        native = getattr(args, "_native_agent", None)
        selected_inputs = plan_inputs(args)
        snapshot = getattr(args, "_caller_input_file_snapshot", None)
        source_identity: _PlanSourceIdentity = (
            {"caller_input_file": snapshot.authority()} if snapshot is not None else {}
        )
        expected_repository_instances = None
        reviewed_repository_source = None
        if hasattr(args, "_run_configuration"):
            expected_repository_instances = args._run_configuration.repository_instance_ids
            reviewed_repository_source = (
                args._run_configuration.snapshot.selection.target.reviewed_source
            )
            source_identity["repository"] = args._run_configuration.resolution_repository
            source_identity["source_graph"] = args._source_graph
            source_identity["repository_goon"] = (
                args._run_configuration.snapshot.selection.source.kind == "repository-goon"
            )
            source_identity["external_artifacts"] = (
                args._run_configuration.snapshot.external_artifacts()
            )
            destination = sys.stderr if as_json else sys.stdout
            for repository in args._run_configuration.repositories:
                print(f"Selected target: {repository.path}", file=destination)
            for line in captured_workflow_summary(args._source_graph):
                print(line, file=destination)
            destination.flush()
        if repair_budget is not None:
            review = getattr(args, "review_passes", None) is not None
            review_options: _AgentReviewRepairOptions = {}
            if review:
                review_options = dict(review_write_roots=tuple(args.repair_write_root))
                if getattr(args, "supervise_repair", None) is not None:
                    review_options["automatic_recovery"] = True
                    policy = args._run_configuration.snapshot.selection.repair.milestones
                    if policy is not None:
                        review_options["milestones"] = policy
                if native is not None:
                    review_options["native_agent"] = native
                    review_options["native_workspace"] = args.native_workspace
                elif hasattr(args, "_repair_providers"):
                    primary, alternatives = args._repair_providers
                    review_options["agent_connection"] = primary
                    review_options["failover_connections"] = alternatives
                else:
                    review_options["agent_connection"] = agent_connection_from_args(args)
            elif native is not None:
                raise FleetPlanInvalid(
                    "Native repair requires the complete --review-passes campaign"
                )
            result = runtime.plans.repair(
                args.plan,
                budget=repair_budget,
                milestone=getattr(args, "milestone", None),
                repository_id=args.repository_ids[0],
                inputs=selected_inputs,
                agent_repository_root=args.agent_repository_root,
                agent_skill_root=args.agent_skill_root,
                allowed_agent_acceptance=tuple(args.allow_agent_acceptance),
                fleet_run_id=args.fleet_run_id,
                lock_path=args.lock_file,
                extensions_path=args.extensions,
                requested_priority=args.priority,
                expected_repository_instance_ids=expected_repository_instances,
                **review_options,
                **source_identity,
            )
            return _print_agent_repair_result(result, as_json=as_json, campaign=review)
        native_options: _AgentRunSelection = (
            dict(native_agent=native, native_workspace=args.native_workspace)
            if native is not None
            else dict(agent_connection=lambda: agent_connection_from_args(args))
        )
        admitted = runtime.plans.run(
            args.plan,
            extensions_path=args.extensions,
            repository_ids=set(args.repository_ids) if args.repository_ids else None,
            all_repositories=args.all_repositories,
            fleet_run_id=args.fleet_run_id,
            requested_priority=args.priority,
            inputs=selected_inputs,
            caller_input_origins=getattr(args, "_caller_input_origins", {}),
            **source_identity,
            lock_path=args.lock_file,
            agent_repository_root=args.agent_repository_root,
            agent_skill_root=args.agent_skill_root,
            allowed_agent_acceptance=tuple(args.allow_agent_acceptance or ()),
            **native_options,
            expected_repository_instance_ids=expected_repository_instances,
            reviewed_repository_source=reviewed_repository_source,
        )
        plan_id = (
            admitted.target.plan.plan_id if isinstance(admitted.target, FleetPlanTarget) else None
        )
        if not args.wait:
            if as_json:
                print(
                    json.dumps(
                        _run_result(
                            fleet_run_id=admitted.fleet_run_id,
                            plan_id=plan_id,
                            status=admitted.status.value,
                        ),
                        sort_keys=True,
                    )
                )
            else:
                print(f"Fleet Run ID: {admitted.fleet_run_id}")
                print(f"Plan ID: {plan_id or 'unknown'}")
                print(f"Status: {admitted.status.value}")
            return 0
        if not as_json:
            print(f"Fleet Run ID: {admitted.fleet_run_id}", flush=True)
            print("Status: admitted", flush=True)
        # The original observation/waiting owner remains authoritative. JSON
        # mode sends transient progress to stderr so stdout is exactly one
        # machine-readable result, even for a waited failed Run.
        if as_json:
            token = _RUN_JSON_PROGRESS.set(True)
            try:
                detail = _wait_for_terminal_with_progress(
                    runtime, admitted.fleet_run_id, admitted_run=admitted
                )
            finally:
                _RUN_JSON_PROGRESS.reset(token)
        else:
            detail = _wait_for_terminal_with_progress(
                runtime, admitted.fleet_run_id, admitted_run=admitted
            )
    except KeyboardInterrupt as interruption:
        cancellation_requested = False
        execution_status = None
        execution_terminal = None
        readback = None
        if admitted is not None:
            readback = ["oh-goon", "runs", "handoff", admitted.fleet_run_id, "--json"]
            try:
                observed = runtime.runs.cancel(admitted.fleet_run_id)
                cancellation_requested = True
                execution_status = observed.status.value
                execution_terminal = observed.status.terminal
            except FleetDomainError:
                pass
        if as_json:
            print(
                json.dumps(
                    {
                        "schema": _RUN_RESULT_SCHEMA,
                        "status": "interrupted",
                        "fleet_run_id": admitted.fleet_run_id if admitted is not None else None,
                        "cancellation_requested": cancellation_requested,
                        "execution_status": execution_status,
                        "execution_terminal": execution_terminal,
                        "cleanup": "not-established-by-interruption",
                        "readback_argv": readback,
                    },
                    sort_keys=True,
                )
            )
        else:
            print(
                "Plan invocation interrupted by signal."
                if isinstance(interruption, CliTermination)
                else "Plan invocation interrupted."
            )
            if admitted is not None:
                print(f"Fleet Run ID: {admitted.fleet_run_id}")
                print(
                    "Cancellation request: "
                    + ("confirmed" if cancellation_requested else "unconfirmed")
                )
                print("Execution status: " + (execution_status or "unobserved"))
                print("Cleanup evidence: inspect durable Run handoff.")
                print("Durable Run handoff argv: " + json.dumps(readback))
        return 143 if isinstance(interruption, CliTermination) else 130
    except (FleetDomainError, ValueError) as exc:
        diagnostic_fields: dict[str, str] = {}
        prior_readback: dict[str, object] = {}
        if admitted is not None and isinstance(exc, StateConflict):
            diagnostic_fields = {
                "code": exc.code,
                "stage": "run_observation",
                "safe_next_action": (
                    "Inspect this original Run with 'oh-goon runs handoff RUN_ID --json'. "
                    "This error establishes neither its terminal outcome nor physical cleanup. "
                    "Use the original matching runtime's scoped recovery after verifying "
                    "original process quiescence; do not rerun unresolved effects."
                ),
            }
            message = f"{exc.code}: {diagnostic_fields['safe_next_action']}"
        elif hasattr(args, "_run_configuration"):
            from oh_goon.core.plan_validation_diagnostics import safe_plan_diagnostic

            diagnostic = safe_plan_diagnostic(exc)
            if diagnostic["stage"] == "pi_session":
                from oh_goon.cli_plan_diagnostics import pi_prior_run_readback

                prior_readback = pi_prior_run_readback(getattr(args, "_pi_session", None))
            message = f"{diagnostic['code']}: {diagnostic['safe_next_action']}"
            diagnostic_fields = {
                "code": diagnostic["code"],
                "stage": diagnostic["stage"],
                "safe_next_action": diagnostic["safe_next_action"],
            }
        else:
            message = str(exc)
        if as_json:
            # Do not assert no effects: a failure can occur after Run creation.
            print(
                json.dumps(
                    {
                        "schema": _RUN_RESULT_SCHEMA,
                        "status": "error",
                        "fleet_run_id": admitted.fleet_run_id if admitted is not None else None,
                        "message": message,
                        **diagnostic_fields,
                        **prior_readback,
                    },
                    sort_keys=True,
                )
            )
        else:
            destination = (
                sys.stderr if diagnostic_fields.get("stage") == "pi_session" else sys.stdout
            )
            print(message, file=destination)
            if prior_readback:
                print(
                    "Prior Run handoff argv: "
                    + json.dumps(prior_readback["prior_run_handoff_argv"]),
                    file=destination,
                )
        return 2
    if as_json:
        print(
            json.dumps(
                {
                    **_run_result(
                        fleet_run_id=admitted.fleet_run_id,
                        plan_id=admitted.target.plan.plan_id
                        if isinstance(admitted.target, FleetPlanTarget)
                        else None,
                        status=detail.run.status.value,
                        outcome=detail.outcome.value,
                    ),
                    **run_completion_facts(detail),
                },
                sort_keys=True,
            )
        )
    else:
        print(f"Execution status: {detail.run.status.value}")
        print(f"Outcome: {detail.outcome.value}")
        print_run_completion(detail)
    if detail.outcome is FleetRunOutcome.SUCCESS:
        return 0
    if args.repair_handoff:
        _print_repair_handoff(runtime, detail)
    return 1


def _selected_repair_budget(args: argparse.Namespace) -> AgentRepairBudget | None:
    selected: NormalizedRunConfiguration | None = getattr(args, "_run_configuration", None)
    if selected is None or selected.snapshot.selection.repair is None:
        return None
    if not getattr(args, "authorize_repair", False):
        raise FleetPlanInvalid("Bounded repair requires fresh per-Run authorization")
    return selected.snapshot.selection.repair.budget()


def _print_agent_repair_result(
    result: AgentRepairResult, *, as_json: bool, campaign: bool = False
) -> int:
    campaign_projection = (
        project_agent_campaign(result.repair_id, result.attempts, campaign=result.campaign_journal)
        if campaign
        else None
    )
    receipt: dict[str, object] = {
        "schema": "oh-goon.agent-repair-result/v1",
        "repair_id": result.repair_id,
        "committed_decision_id": result.committed_decision_id,
        "journal_revision": result.journal_revision,
        "stop_reason": result.stop_reason.value,
        "test_passed": result.test_passed,
        "converged": result.converged,
        "budget": result.budget.model_dump(mode="json"),
        "message": result.message,
        "admitted_run_ids": list(result.admitted_run_ids),
        "unresolved_run_ids": list(result.unresolved_run_ids),
        "attempts": [
            {
                "fleet_run_id": detail.run.fleet_run_id,
                "status": detail.run.status.value,
                "outcome": detail.outcome.value,
                "game_tape_status": detail.game_tape.status.value,
                "execution_digest": (
                    detail.run.target.execution_digest
                    if isinstance(detail.run.target, FleetPlanTarget)
                    else None
                ),
            }
            for detail in result.attempts
        ],
    }
    if campaign_projection is not None:
        receipt["campaign"] = campaign_projection
    if as_json:
        print(json.dumps(receipt, sort_keys=True))
    else:
        print(f"Repair: {result.repair_id}")
        print(f"Stop reason: {result.stop_reason.value}")
        if campaign_projection is not None:
            print(f"Campaign result: {campaign_projection['result']}")
            if result.campaign_journal is not None and result.campaign_journal.intent is not None:
                if result.campaign_journal.intent.goal is not None and result.message:
                    # Preserve the question as quoted data, including any terminal controls.
                    print(f"Campaign message {json.dumps(result.message)}")
                print(f"Inspect retained evidence: oh-goon runs campaign {result.repair_id} --json")
            else:
                print(
                    "Preparation stopped before campaign intent was committed; no retained campaign is available."
                )
        for attempt in result.attempts:
            print(
                f"Run {attempt.run.fleet_run_id}: {attempt.run.status.value} / {attempt.outcome.value}"
            )
    return 0 if result.test_passed else 130 if result.stop_reason.value == "cancelled" else 1


_PROGRESS_WAIT_SLICE_SECONDS = 1.0
_PROGRESS_HEARTBEAT_SECONDS = 5.0
_PROGRESS_SPINNER = ("|", "/", "-", "\\")
_PROGRESS_CLEAR_LINE = "\r\x1b[2K"


def _progress_descriptor() -> tuple[int | None, bool]:
    """Return the presentation descriptor and whether it is an interactive terminal."""

    configured = os.environ.get("OH_GOON_PROGRESS_FD")
    if configured is not None:
        try:
            fd = int(configured)
            if fd < 0:
                raise ValueError
            return fd, os.isatty(fd)
        except (OSError, ValueError):
            pass
    try:
        return None, (sys.stderr if _RUN_JSON_PROGRESS.get() else sys.stdout).isatty()
    except (AttributeError, OSError):
        return None, False


def _progress_write(payload: str) -> None:
    fd, _interactive = _progress_descriptor()
    if fd is not None:
        try:
            os.write(fd, payload.encode("utf-8", errors="replace"))
            return
        except OSError:
            pass
    stream = sys.stderr if _RUN_JSON_PROGRESS.get() else sys.stdout
    stream.write(payload)
    stream.flush()


def _progress_print(message: str) -> None:
    """Emit a state-change milestone outside the durable run-log pipeline.

    Milestones are useful in both terminals and captured CI output.  If an interactive
    heartbeat is currently occupying the terminal line, clear it before printing the
    milestone so progress remains readable instead of accumulating spinner frames.
    """

    _fd, interactive = _progress_descriptor()
    prefix = _PROGRESS_CLEAR_LINE if interactive else ""
    _progress_write(f"{prefix}{message}\n")


def _progress_heartbeat(message: str) -> None:
    """Refresh one live terminal line; never serialize time-only pulses to pipes/logs."""

    _fd, interactive = _progress_descriptor()
    if not interactive:
        return
    _progress_write(f"{_PROGRESS_CLEAR_LINE}{message}")


def _progress_clear() -> None:
    """Remove a live spinner line before returning to ordinary terminal output."""

    _fd, interactive = _progress_descriptor()
    if interactive:
        _progress_write(_PROGRESS_CLEAR_LINE)


def _format_progress_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _plan_step_owner_labels(
    detail: FleetRunDetail | FleetRunState,
) -> dict[str, tuple[int, int, str]]:
    run = detail.run if isinstance(detail, FleetRunDetail) else detail
    target = run.target
    plan = target.plan if isinstance(target, FleetPlanTarget) else None
    if plan is None:
        return {}
    total = len(plan.imports)
    return {
        step_id: (index, total, item.name)
        for index, item in enumerate(plan.imports, start=1)
        for step_id in item.step_ids
    }


def _activity_markers(text: str) -> tuple[str, ...]:
    prefix = "OH-GOON ACTIVITY:"
    return tuple(
        line[len(prefix) :].strip()
        for line in text.splitlines()
        if line.startswith(prefix) and line[len(prefix) :].strip()
    )


def _emit_observed_step_activity(
    runtime: ApplicationRuntime,
    fleet_run_id: str,
    *,
    after: int,
    owners: dict[str, tuple[int, int, str]],
    seen_steps: set[tuple[str, int]],
    seen_markers: set[tuple[str, int, str]],
) -> tuple[int, bool, str | None]:
    """Render transient activity without turning live output into durable run truth."""

    try:
        batch = runtime.runs.game_tape_live_output(fleet_run_id, after=after)
    except (FleetDomainError, ValueError):
        return after, False, None
    if not batch.available:
        return max(after, batch.next_sequence), False, None
    emitted = False
    current_activity: str | None = None
    for chunk in batch.chunks:
        key = (chunk.step_id, chunk.attempt)
        owner = owners.get(chunk.step_id)
        attempt = f" | attempt {chunk.attempt}" if chunk.attempt > 1 else ""
        if owner is None:
            current_activity = f"Step {chunk.step_id}{attempt}"
        else:
            index, total, goon_name = owner
            current_activity = f"Goon {index}/{total} — {goon_name}{attempt}"
        if key not in seen_steps:
            seen_steps.add(key)
            if owner is None:
                _progress_print(f"Observed activity: Step {chunk.step_id}{attempt}")
            else:
                index, total, goon_name = owner
                _progress_print(
                    f"Observed activity: Goon {index}/{total} — {goon_name} | "
                    f"Step: {chunk.step_id}{attempt}"
                )
            emitted = True
        for marker in _activity_markers(getattr(chunk, "text", "")):
            marker_key = (chunk.step_id, chunk.attempt, marker)
            if marker_key in seen_markers:
                continue
            seen_markers.add(marker_key)
            if owner is None:
                _progress_print(f"Activity detail: Step {chunk.step_id} — {marker}{attempt}")
            else:
                index, total, goon_name = owner
                _progress_print(
                    f"Activity detail: Goon {index}/{total} — {goon_name} | {marker}{attempt}"
                )
            emitted = True
    return max(after, batch.next_sequence), emitted, current_activity


def _emit_transient_run_activity(
    runtime: ApplicationRuntime,
    fleet_run_id: str,
    *,
    after: int,
) -> tuple[int, bool, str | None]:
    """Render bounded preparation hints before Step stdout/stderr exists."""

    try:
        reader = getattr(runtime.runs, "transient_run_activity", None)
        if reader is None:
            return after, False, None
        next_sequence, activities = reader(fleet_run_id, after=after)
    except (FleetDomainError, ValueError):
        return after, False, None
    current: str | None = None
    for _sequence, message in activities:
        current = message
        _progress_print(f"Activity: {message}")
    return max(after, next_sequence), bool(activities), current


def _wait_for_terminal_with_progress(
    runtime: ApplicationRuntime,
    fleet_run_id: str,
    *,
    admitted_run: FleetRunState | None = None,
) -> FleetRunDetail:
    """Wait for terminal ownership without polling SQLite while the worker is active."""

    if admitted_run is not None:
        owners = _plan_step_owner_labels(admitted_run)
    else:
        try:
            owners = _plan_step_owner_labels(runtime.runs.get(fleet_run_id))
        except (AttributeError, FleetDomainError, ValueError):
            owners = {}
    started = time.monotonic()
    last_heartbeat = started
    heartbeat_index = 0
    current_activity: str | None = None
    _progress_heartbeat("[|] Run working · 00:00:00 · waiting for first activity")
    live_sequence = 0
    activity_sequence = 0
    seen_steps: set[tuple[str, int]] = set()
    seen_markers: set[tuple[str, int, str]] = set()
    while True:
        try:
            detail = runtime.runs.wait_for_terminal(
                fleet_run_id, timeout=_PROGRESS_WAIT_SLICE_SECONDS
            )
            _progress_clear()
            return detail
        except TimeoutError:
            activity_sequence, activity_emitted, run_activity = _emit_transient_run_activity(
                runtime,
                fleet_run_id,
                after=activity_sequence,
            )
            if run_activity is not None:
                current_activity = run_activity
            live_sequence, emitted, observed_activity = _emit_observed_step_activity(
                runtime,
                fleet_run_id,
                after=live_sequence,
                owners=owners,
                seen_steps=seen_steps,
                seen_markers=seen_markers,
            )
            if observed_activity is not None:
                current_activity = observed_activity
            now = time.monotonic()
            if emitted or activity_emitted:
                last_heartbeat = now
            elif now - last_heartbeat >= _PROGRESS_HEARTBEAT_SECONDS:
                heartbeat_index += 1
                spinner = _PROGRESS_SPINNER[heartbeat_index % len(_PROGRESS_SPINNER)]
                activity = current_activity or "waiting for first activity"
                _progress_heartbeat(
                    f"[{spinner}] Run working · "
                    f"{_format_progress_elapsed(now - started)} · {activity}"
                )
                last_heartbeat = now


_REPAIR_OUTPUT_MAX_LINES = 40
_REPAIR_OUTPUT_MAX_CHARS = 8_000


def _repair_output_tail(
    batch: GameTapeLiveOutputBatch, step_id: str
) -> tuple[tuple[str, ...], bool]:
    """Return a bounded tail from the failed Step's latest retained attempt.

    Game Tape live output is process-local/transient and has already passed the
    execution secret redactor.  Keep the repair handoff bounded rather than
    turning raw output into a second durable evidence store.
    """

    chunks = [chunk for chunk in batch.chunks if chunk.step_id == step_id]
    if not chunks:
        return (), False
    latest_attempt = max(chunk.attempt for chunk in chunks)
    chunks = [chunk for chunk in chunks if chunk.attempt == latest_attempt]
    lines: list[str] = []
    for chunk in chunks:
        values = chunk.text.splitlines() or ([chunk.text] if chunk.text else [])
        lines.extend(f"[{chunk.stream}] {line}" for line in values if line)
    truncated = len(lines) > _REPAIR_OUTPUT_MAX_LINES
    lines = lines[-_REPAIR_OUTPUT_MAX_LINES:]
    while lines and sum(len(line) + 1 for line in lines) > _REPAIR_OUTPUT_MAX_CHARS:
        lines.pop(0)
        truncated = True
    return tuple(lines), truncated


def _game_tape_failed_step(detail: FleetRunDetail) -> GameTapeStepExecution | None:
    """Best durable fallback when direct operation evidence is incomplete."""

    try:
        tape = detail.game_tape
    except (FleetDomainError, ValueError):
        return None
    for repository in tape.repositories:
        for step in repository.steps:
            if step.status is GameTapeStatus.FAILED:
                return step
    return None


def _repair_failed_steps(
    detail: FleetRunDetail,
) -> tuple[FailedPlanStepExecution | None, PlanStepExecution | None]:
    failed_step = None
    teardown_step = None
    for report in detail.operations:
        evidence = report.evidence
        if not isinstance(evidence, FleetPlanOperationEvidence):
            continue
        failed_step = next(
            (step for step in evidence.plan.steps if isinstance(step, FailedPlanStepExecution)),
            None,
        )
        teardown_step = next(
            (
                step
                for step in evidence.plan.steps
                if isinstance(step.teardown, FailedPlanStepTeardownEvidence)
            ),
            None,
        )
        if failed_step is not None or teardown_step is not None:
            break
    return failed_step, teardown_step


def _repair_plan(detail: FleetRunDetail) -> ResolvedFleetPlan | None:
    target = detail.run.target
    return target.plan if isinstance(target, FleetPlanTarget) else None


def _print_repair_run_header(detail: FleetRunDetail, plan: ResolvedFleetPlan | None) -> None:
    run = detail.run
    print("\nCERTIFICATION PLAN FAILED")
    print(f"Fleet Run ID: {run.fleet_run_id}")
    if isinstance(run, FailedFleetRun):
        print(f"Failure: {run.failure.code} stage={run.failure.stage.value}")
        print(f"Reason: {run.failure.message}")
    if plan is not None:
        print(f"Plan ID: {plan.plan_id}")


def _print_incomplete_repair_handoff(run_id: str) -> None:
    print("Failure evidence: INCOMPLETE")
    print("The terminal run is non-successful but no durable failed Step could be projected.")
    print("Do not treat this as a complete repair handoff or guess a command from transient logs.")
    print(f"Inspect evidence: make certification-explain OH_GOON_RUN_ID={run_id}")


def _repair_step_owner(plan: ResolvedFleetPlan | None, step_id: str) -> tuple[str, int | None]:
    if plan is None:
        return "unknown", None
    owner = next((item for item in plan.imports if step_id in item.step_ids), None)
    if owner is None:
        return "unknown", None
    index = next(
        (position for position, item in enumerate(plan.imports, start=1) if item is owner),
        None,
    )
    return owner.name, index


def _repair_step_details(
    plan: ResolvedFleetPlan | None,
    failed_step: FailedPlanStepExecution | None,
    teardown_step: PlanStepExecution | None,
    projected_step: GameTapeStepExecution | None,
) -> tuple[str, str, str, str, int | None, FailedPlanStepTeardownEvidence | None]:
    durable_step = failed_step if failed_step is not None else teardown_step
    if durable_step is None:
        assert projected_step is not None
        step_id, argv, exit_code = (
            projected_step.step_id,
            projected_step.command,
            projected_step.exit_code,
        )
    else:
        step_id, argv = durable_step.step_id, durable_step.argv
        exit_code = getattr(durable_step, "returncode", None)
    goon_name, goon_index = _repair_step_owner(plan, step_id)
    teardown_failure = (
        durable_step.teardown
        if durable_step is not None
        and isinstance(durable_step.teardown, FailedPlanStepTeardownEvidence)
        else None
    )
    command = " ".join(argv) if argv else "unknown"
    total = len(plan.imports) if plan is not None else None
    ordinal = f"{goon_index}/{total}" if goon_index is not None and total is not None else "unknown"
    return step_id, goon_name, ordinal, command, exit_code, teardown_failure


def _print_repair_step_failure(
    *,
    step_id: str,
    goon_name: str,
    ordinal: str,
    command: str,
    exit_code: int | None,
    teardown_failure: FailedPlanStepTeardownEvidence | None,
    failed_step: FailedPlanStepExecution | None,
) -> None:
    print(f"Goon: {ordinal} — {goon_name}")
    print(f"Step: {step_id}")
    if teardown_failure is not None and failed_step is None:
        print("Failure evidence: COMPLETE (durable step teardown)")
        print("Failure boundary: step_teardown")
        print(f"Teardown reason: {teardown_failure.reason_code}")
        print(f"Command exit code: {exit_code if exit_code is not None else 'unknown'}")
        print(f"Canonical step command: {command}")
        return
    print(f"Exit code: {exit_code if exit_code is not None else 'unknown'}")
    print(f"Canonical repair command: {command}")


def _print_repair_live_output(
    runtime: ApplicationRuntime,
    *,
    run_id: str,
    step_id: str,
    teardown_failure: FailedPlanStepTeardownEvidence | None,
) -> None:
    if teardown_failure is not None:
        return
    try:
        live_output = runtime.runs.game_tape_live_output(run_id)
    except (FleetDomainError, ValueError):
        return
    if live_output is None or not live_output.available:
        return
    lines, truncated = _repair_output_tail(live_output, step_id)
    if not lines:
        return
    print("\nFailure output (secret-redacted transient tail):")
    for line in lines:
        print(f"  {line}")
    if truncated:
        print("  ... earlier failure output omitted ...")


def _print_repair_workflow(
    *,
    command: str,
    teardown_only: bool,
) -> None:
    print("\nRepair workflow:")
    print("1. Give this failure block to your coding agent.")
    print("2. Fix only the observed failure; do not weaken tests, locks, coverage, or timeouts.")
    if teardown_only:
        print(
            "3. Inspect the durable teardown reason above; do not treat the successful step command as the failing operation."
        )
        print("4. Normal recovery and final proof: make certify")
        return
    print(f"3. Focused diagnostic command: {command}")
    print("4. Normal recovery and final proof: make certify")


def _print_repair_handoff(runtime: ApplicationRuntime, detail: FleetRunDetail) -> None:
    run = detail.run
    plan = _repair_plan(detail)
    _print_repair_run_header(detail, plan)
    failed_step, teardown_step = _repair_failed_steps(detail)
    projected_step = None
    if failed_step is None and teardown_step is None:
        projected_step = _game_tape_failed_step(detail)
    if failed_step is None and teardown_step is None and projected_step is None:
        _print_incomplete_repair_handoff(run.fleet_run_id)
        return
    step_id, goon_name, ordinal, command, exit_code, teardown_failure = _repair_step_details(
        plan, failed_step, teardown_step, projected_step
    )
    _print_repair_step_failure(
        step_id=step_id,
        goon_name=goon_name,
        ordinal=ordinal,
        command=command,
        exit_code=exit_code,
        teardown_failure=teardown_failure,
        failed_step=failed_step,
    )
    _print_repair_live_output(
        runtime,
        run_id=run.fleet_run_id,
        step_id=step_id,
        teardown_failure=teardown_failure,
    )
    print(f"Inspect evidence: make certification-explain OH_GOON_RUN_ID={run.fleet_run_id}")
    _print_repair_workflow(
        command=command,
        teardown_only=teardown_failure is not None and failed_step is None,
    )


def _schedule(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    try:
        selected_inputs = plan_inputs(args)
        snapshot = getattr(args, "_caller_input_file_snapshot", None)
        source_identity = (
            {"caller_input_file": snapshot.authority()} if snapshot is not None else {}
        )
        if hasattr(args, "_run_configuration"):
            source_identity["repository"] = args._run_configuration.resolution_repository
            source_identity["source_graph"] = args._source_graph
            source_identity["repository_goon"] = (
                args._run_configuration.snapshot.selection.source.kind == "repository-goon"
            )
            source_identity["external_artifacts"] = (
                args._run_configuration.snapshot.external_artifacts()
            )
            source_identity["lock_path"] = args.lock_file
            source_identity["expected_repository_instance_ids"] = (
                args._run_configuration.repository_instance_ids
            )
        definition = runtime.plans.schedule(
            args.plan,
            schedule_id=args.schedule_id,
            extensions_path=args.extensions,
            repository_ids=set(args.repository_ids),
            name=args.name,
            interval_minutes=args.interval_minutes,
            inputs=selected_inputs,
            caller_input_origins=getattr(args, "_caller_input_origins", {}),
            reviewed_repository_source=(
                args._run_configuration.snapshot.selection.target.reviewed_source
                if hasattr(args, "_run_configuration")
                else None
            ),
            **source_identity,
        )
    except (FleetDomainError, ValueError) as exc:
        print(str(exc))
        return 2
    print(f"Schedule ID: {definition.schedule_id}")
    print(f"Plan ID: {definition.target.plan.plan_id}")
    print(f"Repositories: {len(definition.repository_ids)}")
    print("Trigger: interval schedule")
    return 0


def _reschedule(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    try:
        selected_inputs = plan_inputs(args)
        snapshot = getattr(args, "_caller_input_file_snapshot", None)
        source_identity = (
            {"caller_input_file": snapshot.authority()} if snapshot is not None else {}
        )
        if hasattr(args, "_run_configuration"):
            source_identity["repository"] = args._run_configuration.resolution_repository
            source_identity["source_graph"] = args._source_graph
            source_identity["repository_goon"] = (
                args._run_configuration.snapshot.selection.source.kind == "repository-goon"
            )
            source_identity["external_artifacts"] = (
                args._run_configuration.snapshot.external_artifacts()
            )
            source_identity["lock_path"] = args.lock_file
            source_identity["expected_repository_instance_ids"] = (
                args._run_configuration.repository_instance_ids
            )
        definition = runtime.plans.reschedule(
            args.plan,
            schedule_id=args.schedule_id,
            extensions_path=args.extensions,
            repository_ids=set(args.repository_ids),
            name=args.name,
            interval_minutes=args.interval_minutes,
            inputs=selected_inputs,
            caller_input_origins=getattr(args, "_caller_input_origins", {}),
            reviewed_repository_source=(
                args._run_configuration.snapshot.selection.target.reviewed_source
                if hasattr(args, "_run_configuration")
                else None
            ),
            **source_identity,
        )
    except (FleetDomainError, ValueError) as exc:
        print(str(exc))
        return 2
    print(f"Schedule ID: {definition.schedule_id}")
    print(f"Record version: {definition.record_version}")
    print(f"Plan ID: {definition.target.plan.plan_id}")
    return 0
