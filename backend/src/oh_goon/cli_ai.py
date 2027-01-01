"""Native agent CLI ingress through the original Fleet Run lifecycle."""

from __future__ import annotations

import argparse
import json
import os
import select
import shlex
import shutil
import stat
import sys
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import TYPE_CHECKING, TypedDict

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_plan_diagnostics import pi_prior_run_readback
from oh_goon.cli_result import CliTermination, record_cli_cleanup_failure
from oh_goon.core.errors import FleetDomainError, RepositoryEffectQuarantined
from oh_goon.core.models.agent_providers import (
    NATIVE_AGENT_PREFERENCE,
    AgentProviderError,
    PiSessionHostPreflightUnavailable,
    PiSessionIntent,
    PiSessionSelectionError,
    ResolvedNativeAgent,
    require_pi_session_execution,
)
from oh_goon.core.plan_validation_diagnostics import pi_session_safe_next_action
from oh_goon.core.vocabulary import FleetRunOutcome, GameTapeStatus
from oh_goon.runtime.agent_providers import (
    agent_providers_path,
    resolve_native_agent,
    resolved_provider_catalog,
)

if TYPE_CHECKING:
    from oh_goon.core.models.run import FleetRunDetail
    from oh_goon.engine.command import CommandTerminal
    from oh_goon.engine.git import GitService
    from oh_goon.integrations.fleet_plan_process_isolation import ProcessIsolationBackend

_MAX_TASK_BYTES = 65536
_MAX_TERMINAL_CHUNK_BYTES = 65536
_MAX_FAILURE_STDERR_BYTES = 16384

# Fixed presentation data for this CLI's existing checks, never tool discovery
# or a classification of arbitrary downstream exception text.
_NATIVE_SETUP_REQUIREMENTS = {
    "TASK_INPUT_INVALID": (
        "native_task_input",
        "Supply one nonblank UTF-8 task without NUL within the task size limits. "
        "For private input use --prompt-file with a readable regular file or - for stdin.",
    ),
    "INTERACTIVE_JSON_UNSUPPORTED": (
        "interactive_json_transport",
        "Use --headless with --json, or select --interactive without --json in a POSIX terminal.",
    ),
    "INTERACTIVE_TERMINAL_REQUIRED": (
        "posix_terminal",
        "Interactive mode requires a POSIX terminal; select --headless for non-terminal execution.",
    ),
    "CANDIDATE_PROFILE_UNAVAILABLE": (
        "owned_candidate_namespace",
        "Candidate execution requires headless Pi with a supported harness-owned Bubblewrap "
        "managed-inference profile. Its workspace roots must permit the owned candidate. "
        "Review the selected profile; existing direct execution remains separately selected.",
    ),
    "CANDIDATE_SOURCE_SELECTION_INCOMPLETE": (
        "exact_candidate_branch_and_head",
        "Select --expect-branch and --expect-head together with --candidate.",
    ),
    "REVIEW_MODE_UNAVAILABLE": (
        "headless_read_only_review",
        "Run --review without --interactive or --verify. Run verification separately with its own authority.",
    ),
    "RESOURCE_ISOLATION_REQUIRED": (
        "isolated_resource_limits",
        "Resource caps require a native isolated execution profile; select a supported isolated profile.",
    ),
    "BUBBLEWRAP_UNAVAILABLE": (
        "bwrap",
        "The selected isolated profile requires installed Bubblewrap (bwrap); make that native tool available before retrying.",
    ),
    "SYSTEMD_RUN_UNAVAILABLE": (
        "systemd-run",
        "Selected resource caps require installed systemd-run; make that native tool available before retrying.",
    ),
    "SYSTEMCTL_UNAVAILABLE": (
        "systemctl",
        "Selected resource caps require installed systemctl; make that native tool available before retrying.",
    ),
}


class _NativeCliRequirementError(AgentProviderError):
    """A fixed CLI-owned prerequisite, without caller/native exception detail."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(_NATIVE_SETUP_REQUIREMENTS[reason][1])


class _CandidateRunOptions(TypedDict, total=False):
    candidate: bool
    fleet_run_id: str
    expected_candidate_branch: str
    expected_candidate_base_revision: str


def add_ai_command[_Parser: argparse.ArgumentParser](
    subparsers: argparse._SubParsersAction[_Parser],
) -> None:
    parser = subparsers.add_parser("ai", help="Run a native coding agent through a managed Run")
    parser.add_argument(
        "--agent",
        choices=NATIVE_AGENT_PREFERENCE,
        help="Native coding agent (otherwise use the selected profile in preference order)",
    )
    parser.add_argument(
        "--profile", help="Native execution profile; otherwise use the catalog default"
    )
    parser.add_argument(
        "--model", dest="native_model", help="Native provider/model for this Run only"
    )
    parser.add_argument("--workspace", type=Path, default=Path(), help="Git repository root")
    parser.add_argument("--skill", type=Path, help="Caller-selected Skill source")
    behavior = parser.add_mutually_exclusive_group()
    behavior.add_argument(
        "--candidate",
        action="store_true",
        help="Edit an owned candidate through headless Pi/Bubblewrap; retain the developer checkout",
    )
    behavior.add_argument(
        "--review",
        action="store_true",
        help="Run a headless typed review with read-only repository access in a fresh session",
    )
    parser.add_argument("--expect-branch", help="Require this exact source branch for --candidate")
    parser.add_argument("--expect-head", help="Require this full Git object ID for --candidate")
    parser.add_argument(
        "--handoff-from",
        metavar="RUN_ID",
        help="Send selected Run evidence as untrusted context in a fresh native session. "
        "Incompatible with persistent Pi selection.",
    )
    parser.add_argument(
        "--session",
        action="append",
        metavar="MODE",
        help="Pi session mode. ephemeral is disposable, new saves a session, and "
        "run:RUN_ID reopens the exact saved session read-only. "
        "Persistence requires a dedicated managed Pi RPC profile.",
    )
    parser.add_argument("--config", type=Path, help="Provider/native execution catalog")
    parser.add_argument(
        "task", nargs="?", help="Non-confidential task text visible in process arguments"
    )
    prompt = parser.add_mutually_exclusive_group()
    prompt.add_argument("--prompt", help="Non-confidential task visible in process arguments")
    prompt.add_argument(
        "--prompt-file",
        type=Path,
        help="Read UTF-8 from a regular file or - for stdin, keeping task text out of argv",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--headless", action="store_true", help="Use native JSON event output")
    mode.add_argument("--interactive", action="store_true", help="Require a native terminal UI")
    parser.add_argument(
        "--verify", action="append", default=[], help="Native command, without a shell; repeatable"
    )
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="Headless terminal Run detail"
    )


def _task(args: argparse.Namespace) -> str:
    from oh_goon.core.models.fleet_plan import MAX_AGENT_TASK_CHARS

    data: bytes
    positional = getattr(args, "task", None)
    if sum(value is not None for value in (positional, args.prompt, args.prompt_file)) != 1:
        raise AgentProviderError("Supply one task, --prompt, or --prompt-file")
    if positional is not None:
        data = positional.encode("utf-8")
    elif args.prompt is not None:
        data = args.prompt.encode("utf-8")
    elif args.prompt_file == Path("-"):
        if sys.stdin is None:
            raise AgentProviderError("Standard input is unavailable")
        data = sys.stdin.buffer.read(_MAX_TASK_BYTES + 1)
    else:
        # Opening a FIFO for a blocking read can wait forever before fstat.
        def open_task(path: str, flags: int) -> int:
            return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))

        with open(args.prompt_file.expanduser(), "rb", opener=open_task) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise AgentProviderError("Use a regular task file or - for stdin")
            data = stream.read(_MAX_TASK_BYTES + 1)
    if len(data) > _MAX_TASK_BYTES:
        raise AgentProviderError("Native task exceeds 65536 UTF-8 bytes")
    text = data.decode("utf-8")
    if not text.strip() or "\x00" in text:
        raise AgentProviderError("Native task must be nonblank UTF-8 text without NUL")
    if len(text) > MAX_AGENT_TASK_CHARS:
        raise AgentProviderError(
            f"Native task exceeds {MAX_AGENT_TASK_CHARS} authored characters; use Skill resources for larger context"
        )
    return text


def _interactive(args: argparse.Namespace) -> bool | None:
    if getattr(args, "candidate", False):
        if args.interactive:
            raise _NativeCliRequirementError("CANDIDATE_PROFILE_UNAVAILABLE")
        return False
    terminal = sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty()
    if args.interactive and args.as_json:
        raise _NativeCliRequirementError("INTERACTIVE_JSON_UNSUPPORTED")
    if args.interactive and (not terminal or os.name == "nt"):
        raise _NativeCliRequirementError("INTERACTIVE_TERMINAL_REQUIRED")
    if args.interactive:
        return True
    return (
        None if terminal and os.name != "nt" and not args.headless and not args.as_json else False
    )


def _isolation(selected: ResolvedNativeAgent) -> ProcessIsolationBackend | None:
    from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation

    caps = selected.profile.resources
    requested = any(
        value is not None for value in (caps.cpu_millis, caps.memory_mib, caps.max_processes)
    )
    if selected.profile.backend == "local":
        if requested:
            raise _NativeCliRequirementError("RESOURCE_ISOLATION_REQUIRED")
        return None
    executable = shutil.which("bwrap")
    if executable is None:
        raise _NativeCliRequirementError("BUBBLEWRAP_UNAVAILABLE")
    resource_executable = shutil.which("systemd-run") if requested else None
    resource_query_executable = shutil.which("systemctl") if requested else None
    if requested and resource_executable is None:
        raise _NativeCliRequirementError("SYSTEMD_RUN_UNAVAILABLE")
    if requested and resource_query_executable is None:
        raise _NativeCliRequirementError("SYSTEMCTL_UNAVAILABLE")
    return BubblewrapProcessIsolation(
        executable,
        standard_resource_executable=resource_executable,
        standard_resource_query_executable=resource_query_executable,
    )


def resolve_native_cli_selection(
    *,
    agent: str | None,
    profile: str | None,
    workspace: Path,
    config_file: Path | None,
    interactive: bool | None = False,
    session: PiSessionIntent | None = None,
    role: str = "report",
    native_model: str | None = None,
) -> tuple[ResolvedNativeAgent, ProcessIsolationBackend | None, GitService]:
    """Resolve a single catalog and native workload before application mutation."""
    from oh_goon.engine.git import GitService
    from oh_goon.integrations.fleet_plan_bubblewrap_isolation import (
        BubblewrapMountPreflightUnavailable,
    )
    from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility
    from oh_goon.integrations.fleet_plan_process_isolation import native_profile_command_runner
    from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority

    config_path = agent_providers_path(os.environ, config_file)
    catalog = resolved_provider_catalog(config_path, missing_ok=config_file is None)
    selected = resolve_native_agent(
        catalog.config,
        agent,
        profile,
        workspace=workspace,
        environment=os.environ,
        session=session,
        native_model=native_model,
        providers_catalog_sha256=catalog.revision,
    )
    if interactive is None:
        interactive = (
            selected.profile.codex_login is None and selected.profile.codex_service is None
        )
    selected = replace(selected, interactive=interactive)
    require_native_agent_compatibility(selected, role=role, terminal_available=interactive)
    if selected.uses_persistent_pi_session:
        from oh_goon.runtime.pi_session_storage import require_pi_session_repository

        require_pi_session_repository(workspace)
    isolation = _isolation(selected)
    if isolation is not None:
        selected = replace(selected, backend_configuration_id=isolation.configuration_identity())
    command_runner = native_profile_command_runner(
        workspace, selected, isolation, RepositoryWorkspaceAuthority.pin_repository_subject
    )
    git = GitService(
        command_runner=command_runner,
        observation_runner=partial(command_runner, read_only_workspace=True)
        if isolation is not None
        else None,
    )
    try:
        repository_root = git.root(workspace)
    except BubblewrapMountPreflightUnavailable as exc:
        if not selected.uses_persistent_pi_session:
            raise
        raise PiSessionHostPreflightUnavailable() from exc
    if repository_root != workspace:
        raise AgentProviderError("Native workspace must be an existing Git repository root")
    return selected, isolation, git


def native_plan_selection(
    args: argparse.Namespace,
) -> tuple[ResolvedNativeAgent, ProcessIsolationBackend | None, GitService]:
    """One native selection for lock, Plan execution and bounded repair ingress."""
    if args.native_workspace is None or getattr(args, "agent_model_profile", None):
        raise AgentProviderError(
            "Native selection requires an explicit registered repository workspace and retains native model settings"
        )
    workspace = args.native_workspace.expanduser().resolve(strict=True)
    args.native_workspace = workspace
    return resolve_native_cli_selection(
        agent=args.native_agent,
        profile=args.native_profile,
        native_model=getattr(args, "native_model", None),
        workspace=workspace,
        config_file=args.agent_providers_file,
        session=getattr(args, "_pi_session", None),
    )


def run_ai_command(args: argparse.Namespace) -> int:
    session = None
    try:
        review = getattr(args, "review", False)
        candidate = getattr(args, "candidate", False)
        expected_branch = getattr(args, "expect_branch", None)
        expected_head = getattr(args, "expect_head", None)
        if (expected_branch is None) != (expected_head is None) or (
            expected_branch is not None and not candidate
        ):
            raise _NativeCliRequirementError("CANDIDATE_SOURCE_SELECTION_INCOMPLETE")
        choices = args.session or ()
        if len(choices) > 1:
            raise PiSessionSelectionError("Select one Pi session with --session")
        session = PiSessionIntent.from_selector(choices[0]) if choices else None
        if args.agent is None and (session is not None or candidate):
            args.agent = "pi"
        if review:
            if args.interactive or args.verify:
                raise _NativeCliRequirementError("REVIEW_MODE_UNAVAILABLE")
            if session is not None and session.persistent:
                raise PiSessionSelectionError("A read-only review requires a fresh session")
            if args.agent == "pi" and session is None:
                session = PiSessionIntent(mode="ephemeral")
        if session is not None:
            require_pi_session_execution(
                session,
                agent=args.agent,
                interactive=args.interactive,
                handoff=args.handoff_from is not None,
            )
        if session is not None and session.persistent and candidate:
            raise PiSessionSelectionError("Persistent Pi sessions require the direct repository")
        interactive = False if review or session is not None else _interactive(args)
        role = "review" if review else "report"
        try:
            task = _task(args)
        except (AgentProviderError, OSError, UnicodeError) as exc:
            raise _NativeCliRequirementError("TASK_INPUT_INVALID") from exc
        workspace = args.workspace.expanduser().resolve(strict=True)
        skill = args.skill.expanduser().resolve(strict=True) if args.skill is not None else None
        verification = tuple(tuple(shlex.split(command)) for command in args.verify)
        if any(
            not command or any("\x00" in argument for argument in command)
            for command in verification
        ):
            raise AgentProviderError("Verification must name a native command without NUL")
        selected, isolation, git = resolve_native_cli_selection(
            agent=args.agent,
            profile=args.profile,
            native_model=args.native_model,
            workspace=workspace,
            config_file=args.config,
            interactive=interactive,
            session=session,
            role=role,
        )
        args.agent = selected.agent
        if candidate:
            from oh_goon.core.errors import FleetPlanInvalid
            from oh_goon.services.fleet_plan_candidate import require_native_candidate_selection

            try:
                require_native_candidate_selection(selected)
            except FleetPlanInvalid:
                raise _NativeCliRequirementError("CANDIDATE_PROFILE_UNAVAILABLE") from None
        interactive = selected.interactive
        with _host_terminal() if interactive else nullcontext(None) as terminal:
            runtime = ApplicationRuntime.build(
                standard_local=True,
                terminal=terminal,
                standard_process_isolation=isolation,
                git_service=git,
            )
            result, detail = _run_and_close(
                runtime,
                selected,
                workspace,
                skill,
                task,
                verification,
                handoff_from=args.handoff_from,
                candidate=candidate,
                role=role,
                expected_branch=expected_branch,
                expected_head=expected_head,
            )
        if selected.uses_persistent_pi_session:
            from oh_goon.cli_plan_run_readback import print_pi_session_readback
            from oh_goon.core.projections.run_handoff import run_handoff_projection

            if args.as_json:
                print(json.dumps(run_handoff_projection(detail), indent=2))
            else:
                print(f"Fleet Run ID: {detail.run.fleet_run_id}")
                print(f"Status: {detail.run.status.value}")
                print(f"Outcome: {detail.outcome.value}")
                print_pi_session_readback(detail.game_tape.pi_session)
        elif args.as_json:
            print(detail.model_dump_json(indent=2))
        else:
            print(f"Status: {detail.run.status.value}")
            print(f"Outcome: {detail.outcome.value}")
            if review:
                from oh_goon.cli_plan_run_readback import print_agent_review_results

                if not print_agent_review_results(detail):
                    print("Agent review unavailable")
            if candidate:
                _print_candidate_result(detail)
        return result
    except KeyboardInterrupt as interruption:
        if args.as_json:
            print(
                json.dumps(
                    {
                        "schema": "oh-goon.native-run-error/v1",
                        "status": "interrupted",
                        "code": "NATIVE_SETUP_INTERRUPTED",
                        "cleanup": "not-established-by-interruption",
                    }
                )
            )
        else:
            print("Native run interrupted during setup.", file=sys.stderr)
        return 143 if isinstance(interruption, CliTermination) else 130
    except (FleetDomainError, OSError, ValueError, UnicodeError) as exc:
        code = type(exc).code if isinstance(exc, FleetDomainError) else "NATIVE_COMMAND_ERROR"
        action = "Review the selected native profile, workspace policy, installed tools and model connection. Inspect retained Run evidence before retrying; this diagnostic grants no repair or replay authority."
        reason = exc.reason if isinstance(exc, _NativeCliRequirementError) else None
        requirement = _NATIVE_SETUP_REQUIREMENTS.get(reason) if isinstance(reason, str) else None
        if requirement is not None:
            action = (
                requirement[1] + " This refusal grants no execution, repair or replay authority."
            )
        pi_host_unavailable = isinstance(exc, PiSessionHostPreflightUnavailable)
        pi_action = pi_session_safe_next_action(exc) if isinstance(exc, FleetDomainError) else None
        if pi_action is not None:
            action = pi_action
        elif isinstance(exc, PiSessionSelectionError):
            action = str(exc)
        prior_readback = pi_prior_run_readback(session) if pi_action is not None else {}
        harness = args.agent if args.agent in {"opencode", "pi", "codex"} else "unknown"
        requested_mode = (
            "interactive"
            if args.interactive
            else "headless"
            if args.headless or args.as_json
            else "automatic"
        )
        context = {
            "harness": harness,
            "requested_mode": requested_mode,
            "reason": reason if requirement is not None else "not-established",
            "missing_capability": requirement[0] if requirement is not None else "not-established",
        }
        if pi_host_unavailable:
            context.update(
                reason="PI_SESSION_HOST_PREFLIGHT_UNAVAILABLE",
                missing_capability="linux_bubblewrap_mount_namespace_preflight",
            )
        if isinstance(exc, RepositoryEffectQuarantined):
            action = (
                "Preserve the selected state. Run 'oh-goon doctor --runtime' with the "
                "matching original runtime to inspect recovery findings; settle the "
                "quarantined effects through its recovery owner before starting new work."
            )
        if args.as_json:
            print(
                json.dumps(
                    {
                        "schema": "oh-goon.native-run-error/v1",
                        "status": "error",
                        "code": code,
                        "safe_next_action": action,
                        **context,
                        **prior_readback,
                    }
                )
            )
        else:
            print(f"{code}: {action}", file=sys.stderr)
            if prior_readback and session is not None and session.prior_run_id is not None:
                _print_handoff_reference(session.prior_run_id)
            print(
                f"Harness: {harness} | Requested mode: {requested_mode} | "
                f"Missing capability: {context['missing_capability']} | Reason: {context['reason']}",
                file=sys.stderr,
            )
        return 2


def _print_candidate_result(detail: FleetRunDetail) -> None:
    from oh_goon.core.models.operation import FleetPlanOperationEvidence
    from oh_goon.core.models.target import FleetPlanTarget

    target = detail.run.target
    if isinstance(target, FleetPlanTarget) and target.candidate_workspace is not None:
        print(f"Candidate workspace: {target.candidate_workspace.workspace.workspace_id}")
    for operation in detail.operations:
        if isinstance(operation.evidence, FleetPlanOperationEvidence):
            receipt = operation.evidence.candidate_receipt
            if receipt is not None:
                print(f"Candidate settlement: {receipt.settlement}")
                if receipt.checkpoint is not None:
                    print(f"Recorded candidate checkpoint: {receipt.checkpoint.checkpoint_id}")
    print(
        "Inspect the owned candidate: "
        + shlex.join(("oh-goon", "runs", "candidate", detail.run.fleet_run_id, "--json"))
    )


def _run_and_close(
    runtime: ApplicationRuntime,
    selected: ResolvedNativeAgent,
    workspace: Path,
    skill: Path | None,
    task: str,
    verification: tuple[tuple[str, ...], ...],
    *,
    handoff_from: str | None = None,
    candidate: bool = False,
    role: str = "report",
    expected_branch: str | None = None,
    expected_head: str | None = None,
) -> tuple[int, FleetRunDetail]:
    from oh_goon.cli import _shutdown_after_completed_command, _shutdown_after_primary_failure

    try:
        result, detail = _run_selected(
            runtime,
            selected,
            workspace,
            skill,
            task,
            verification,
            handoff_from=handoff_from,
            candidate=candidate,
            role=role,
            expected_branch=expected_branch,
            expected_head=expected_head,
        )
        if result not in (0, 130, 143):
            if selected.uses_persistent_pi_session:
                _print_recorded_failure(detail)
            else:
                _print_failure_stderr(runtime, detail)
    except BaseException:
        _shutdown_after_primary_failure(runtime)
        raise
    cleanup = _shutdown_after_completed_command(runtime)
    if cleanup is not None:
        record_cli_cleanup_failure(
            "RUNTIME_DATABASE_IDENTITY_LOST"
            if cleanup[0] == "database_identity"
            else "RUNTIME_STORAGE_UNAVAILABLE"
        )
        print(
            "Native Run cleanup is unverified; inspect the original Run handoff.", file=sys.stderr
        )
        result = result if result else 2
    return result, detail


def _print_failure_stderr(runtime: ApplicationRuntime, detail: FleetRunDetail) -> None:
    """Present a bounded stderr tail before its original transient owner closes."""
    try:
        batch = runtime.runs.game_tape_live_output(detail.run.fleet_run_id)
    except (FleetDomainError, OSError, ValueError):
        print("Run failure stderr is unavailable from Game Tape live output.", file=sys.stderr)
        _print_recorded_failure(detail)
        return
    remaining = _MAX_FAILURE_STDERR_BYTES
    parts: list[str] = []
    omitted = batch.dropped_chunk_count > 0
    for chunk in reversed(batch.chunks):
        if chunk.stream != "stderr":
            continue
        encoded = chunk.text.encode("utf-8")
        if len(encoded) > remaining:
            if remaining:
                parts.append(encoded[-remaining:].decode("utf-8", errors="ignore"))
            omitted = True
            break
        parts.append(chunk.text)
        remaining -= len(encoded)
    text = "".join(reversed(parts))
    if text:
        print("Run failure stderr (transient tail):", file=sys.stderr)
        if omitted:
            print("... earlier output omitted ...", file=sys.stderr)
        print(text, file=sys.stderr, end="" if text.endswith("\n") else "\n")
    elif not _print_recorded_failure(detail):
        print("Run failure has no retained stderr; inspect the Fleet Run ID.", file=sys.stderr)


def _print_recorded_failure(detail: FleetRunDetail) -> bool:
    """Show recorded Step outcomes and bounded claims without source/model output."""
    printed = 0
    for repository in detail.game_tape.repositories:
        for step in repository.steps:
            if step.status is not GameTapeStatus.FAILED:
                continue
            print(f"Recorded Step failure: {step.step_id} (exit {step.exit_code})", file=sys.stderr)
            printed += 1
            if printed == 8:
                return True
            for observation in step.native_agent_observations:
                if not observation.failed:
                    continue
                for event in reversed(observation.events):
                    if event.kind != "agent":
                        continue
                    summary = event.summary.encode("utf-8")[:512].decode("utf-8", errors="ignore")
                    print(
                        f"Native protocol claim (Step exit {step.exit_code}): {summary}",
                        file=sys.stderr,
                    )
                    printed += 1
                    if printed == 8:
                        return True
    return printed > 0


def _run_selected(
    runtime: ApplicationRuntime,
    selected: ResolvedNativeAgent,
    workspace: Path,
    skill: Path | None,
    task: str,
    verification: tuple[tuple[str, ...], ...],
    *,
    handoff_from: str | None = None,
    candidate: bool = False,
    role: str = "report",
    expected_branch: str | None = None,
    expected_head: str | None = None,
) -> tuple[int, FleetRunDetail]:
    from oh_goon.core.product_identity import repository_id
    from oh_goon.core.projections.run_handoff import native_handoff
    from oh_goon.services.fleet_plans import _native_prior_context

    admitted = None
    candidate_options: _CandidateRunOptions = {}
    if candidate:
        from oh_goon.core.product_identity import new_fleet_run_id

        proposed_id = new_fleet_run_id()
        candidate_options = {"candidate": True, "fleet_run_id": proposed_id}
        if expected_branch is not None and expected_head is not None:
            candidate_options["expected_candidate_branch"] = expected_branch
            candidate_options["expected_candidate_base_revision"] = expected_head
        print(f"Proposed Fleet Run ID: {proposed_id}", file=sys.stderr)
        _print_handoff_reference(proposed_id)
    try:
        prior_context = None
        if handoff_from is not None:
            prior_context = json.dumps(
                native_handoff(
                    runtime.runs.get(handoff_from),
                    run_id=handoff_from,
                    repository_id=repository_id(workspace),
                ),
                ensure_ascii=True,
                separators=(",", ":"),
            )
            # Include the receiving limits in the byte check before catalog mutation.
            _native_prior_context(
                prior_context,
                read_only=role != "report" or selected.continues_pi_session,
                timeout_seconds=selected.profile.timeout_seconds,
                verification_count=len(verification),
            )
        if any(
            Path(entry["path"]).resolve() == workspace
            for entry in runtime.repositories.exclusions()
        ):
            raise AgentProviderError(
                "Selected repository is excluded; include it explicitly before running"
            )
        if not any(workspace.is_relative_to(root) for root in runtime.locations.list()):
            runtime.locations.add(workspace)
        admitted = runtime.plans.run_native_agent(
            selected=selected,
            workspace=workspace,
            skill=skill,
            task=task,
            verification=verification,
            role=role,
            prior_context=prior_context,
            **candidate_options,
        )
        print(f"Fleet Run ID: {admitted.fleet_run_id}", file=sys.stderr)
        _print_handoff_reference(admitted.fleet_run_id)
        detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id)
    except KeyboardInterrupt as interruption:
        if admitted is None:
            raise
        runtime.runs.cancel(admitted.fleet_run_id)
        detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id)
        print(
            f"Invocation interrupted; cancellation requested: {admitted.fleet_run_id}; "
            f"execution status: {detail.run.status.value}",
            file=sys.stderr,
        )
        print("Cleanup evidence: inspect durable Run handoff.", file=sys.stderr)
        return (143 if isinstance(interruption, CliTermination) else 130), detail
    return (0 if detail.outcome is FleetRunOutcome.SUCCESS else 1), detail


def _print_handoff_reference(fleet_run_id: str) -> None:
    argv = ["oh-goon", "runs", "handoff", fleet_run_id, "--json"]
    print("Durable Run handoff argv: " + json.dumps(argv), file=sys.stderr)


@contextmanager
def _host_terminal() -> Generator[CommandTerminal, None, None]:
    import fcntl
    import termios
    import tty

    from oh_goon.engine.command import CommandTerminal

    input_fd, output_fd = sys.stdin.fileno(), sys.stdout.fileno()
    original = termios.tcgetattr(input_fd)
    input_flags = fcntl.fcntl(input_fd, fcntl.F_GETFL)
    output_flags = fcntl.fcntl(output_fd, fcntl.F_GETFL)
    output: Queue[bytes] = Queue(maxsize=64)
    closing, abandon = Event(), Event()
    output_errors: list[Exception] = []

    def size() -> tuple[int, int]:
        dimensions = os.get_terminal_size(output_fd)
        return dimensions.lines or 24, dimensions.columns or 80

    def read_input(limit: int) -> bytes | None:
        if not select.select([input_fd], [], [], 0)[0]:
            return None
        try:
            return os.read(input_fd, limit)
        except BlockingIOError:
            return None

    def write_output(data: bytes) -> None:
        if output_errors:
            raise OSError("User terminal output disconnected") from output_errors[0]
        if len(data) > _MAX_TERMINAL_CHUNK_BYTES:
            raise OSError("User terminal output exceeds its chunk bound")
        try:
            output.put_nowait(data)
        except Full:
            raise OSError("User terminal output exceeds its bounded transport queue") from None

    def drain_output() -> None:
        remaining = memoryview(b"")
        try:
            while not abandon.is_set():
                if not remaining:
                    try:
                        remaining = memoryview(output.get(timeout=0.05))
                    except Empty:
                        if closing.is_set():
                            return
                        continue
                if not select.select([], [output_fd], [], 0.05)[1]:
                    continue
                try:
                    written = os.write(output_fd, remaining)
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise OSError("User terminal output disconnected")
                remaining = remaining[written:]
        except Exception as exc:
            output_errors.append(exc)

    writer = Thread(target=drain_output, name="oh-goon-user-terminal-output", daemon=True)
    writer_started = False

    try:
        tty.setraw(input_fd, when=termios.TCSANOW)
        attributes = termios.tcgetattr(input_fd)
        attributes[3] |= termios.ISIG
        termios.tcsetattr(input_fd, termios.TCSANOW, attributes)
        fcntl.fcntl(input_fd, fcntl.F_SETFL, input_flags | os.O_NONBLOCK)
        fcntl.fcntl(output_fd, fcntl.F_SETFL, output_flags | os.O_NONBLOCK)
        writer.start()
        writer_started = True
        yield CommandTerminal(
            read_input=read_input, write_output=write_output, initial_size=size(), current_size=size
        )
    finally:
        primary_failure = sys.exc_info()[0] is not None
        closing.set()
        if writer_started:
            writer.join(timeout=5)
            if writer.is_alive():
                abandon.set()
                writer.join(timeout=1)
                output_errors.append(OSError("User terminal output could not drain before close"))
        try:
            fcntl.fcntl(output_fd, fcntl.F_SETFL, output_flags)
        finally:
            try:
                fcntl.fcntl(input_fd, fcntl.F_SETFL, input_flags)
            finally:
                termios.tcsetattr(input_fd, termios.TCSANOW, original)
        if output_errors:
            message = "Native terminal transport failed while delivering output"
            if primary_failure:
                print(message, file=sys.stderr)
            else:
                raise OSError(message) from output_errors[0]


def main(argv: list[str] | None = None) -> int:
    from oh_goon.cli import main as cli_main

    return cli_main(["ai", *(sys.argv[1:] if argv is None else argv)])
