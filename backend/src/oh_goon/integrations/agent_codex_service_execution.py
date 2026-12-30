"""Owned Codex service transport inside one original native Agent Step.

The caller supplies resolved scope and frozen instructions. Native Codex owns
reasoning, tools and compaction. The supplied command owner retains every process
birth, deadline, cancellation and final process-tree closure.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Thread
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.errors import FleetPlanInvalid, OperationDeadlineExpired
from oh_goon.core.models.agent_providers import AgentProviderError, ResolvedNativeAgent
from oh_goon.core.models.fleet_observation import (
    AgentHarnessObservation,
    NativeServiceExecutionEvidence,
)
from oh_goon.core.models.fleet_plan import PLAN_CONTRACT_RETURN_CODE, PLAN_TIMEOUT_RETURN_CODE
from oh_goon.core.models.model_usage import (
    ModelUsageObservation,
    ModelUsageReport,
    reported_token_values,
)
from oh_goon.core.process_birth import ProcessBirthIdentity, observe_process_birth
from oh_goon.core.product_identity import stable_id
from oh_goon.engine.command import (
    CommandCancelledError,
    CommandProcessLifecycleEvent,
    CommandResult,
)
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.integrations._fleet_plan_step_outcome import (
    StepOutcome,
    from_command,
    process_boundary_settled,
)
from oh_goon.integrations.agent_codex_service import CodexServiceClient, codex_unix_socket_name
from oh_goon.integrations.agent_inference_relay import EVIDENCE_OPERATIONS, NativeEvidenceChannel
from oh_goon.integrations.agent_native_execution import (
    CODEX_SERVICE_QUALIFIED_VERSION,
    NativeAgentEvents,
)
from oh_goon.integrations.fleet_plan_step_output_observation import StepDiagnosticObserver

if TYPE_CHECKING:
    from oh_goon.integrations.fleet_plan_step_execution import StepRuntime, _StepProcess

_DISABLED_FEATURES = frozenset(
    {
        "hooks",
        "plugins",
        "apps",
        "remote_plugin",
        "plugin_sharing",
        "multi_agent_v2_dynamic_tools",
        "executor_capability_discovery",
        "multi_agent_v2",
        "skill_mcp_dependency_install",
        "skill_search",
        "use_legacy_landlock",
        "multi_agent",
        "browser_use",
        "browser_use_external",
        "browser_use_full_cdp_access",
        "browser_annotation_api",
        "computer_use",
        "in_app_browser",
        "in_app_chat",
        "in_app_dictation",
        "in_app_voice",
        "in_app_local_automation",
        "in_app_updates",
        "image_generation",
        "standalone_web_search",
        "memories",
        "token_budget",
        "agent_message_board",
        "goals",
    }
)


# Reserve one 4,000-character event for the original Step's final handoff claim.
_MAX_VISIBLE_EVENTS = 127
_MAX_VISIBLE_CHARS = 28_000


def _bounded_visible_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    template = "\n[{omitted:010d} visible characters omitted]\n"
    marker_size = len(template.format(omitted=0))
    kept = max(0, limit - marker_size)
    head = (kept + 1) // 2
    tail = kept // 2
    marker = template.format(omitted=len(text) - kept)
    return text[:head] + marker + (text[-tail:] if tail else "")


@dataclass(slots=True)
class _VisibleNativeTranscript:
    """Bounded user-visible native claims; never reasoning or raw RPC."""

    redact: Callable[[str], str]
    observe: Callable[[AgentHarnessObservation], None] | None = None
    implementation_identity: str | None = None
    requested_model: str | None = None
    model_usage: ModelUsageReport | None = None
    observations: list[AgentHarnessObservation] = field(default_factory=list)
    event_count: int = 0
    omitted: int = 0
    retained_chars: int = 0

    def observe_model_usage(self, value: object, *, thread: str, turn: str) -> None:
        """Retain the latest owned native total, never additive callbacks or last+total."""
        total = value.get("total") if isinstance(value, dict) else None
        fields, completeness = reported_token_values(
            {
                "input_tokens": total.get("inputTokens"),
                "output_tokens": total.get("outputTokens"),
                "cache_read_tokens": total.get("cachedInputTokens"),
                "cache_write_tokens": total.get("cacheWriteInputTokens"),
                "reasoning_tokens": total.get("reasoningOutputTokens"),
                "total_tokens": total.get("totalTokens"),
            }
            if isinstance(total, dict)
            else {}
        )
        if not isinstance(total, dict):
            completeness = "malformed"
        previous = self.model_usage
        if completeness != "reported" and previous is not None:
            prior = previous.observations[0]
            if any(
                getattr(prior, name) is not None
                for name in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                    "reasoning_tokens",
                    "total_tokens",
                )
            ):
                # A malformed later callback cannot erase a coherent known
                # snapshot or splice counts from different native snapshots.
                self.model_usage = ModelUsageReport(
                    observations=(prior.model_copy(update={"completeness": "partial"}),),
                    truncated=True,
                )
                return
        requested = self.requested_model
        if requested is not None and (
            requested != requested.strip() or not requested.isprintable() or len(requested) > 256
        ):
            requested = None
        if requested is not None:
            try:
                if self.redact(requested) != requested:
                    requested = None
            except Exception:
                # Optional metadata that cannot be safely observed is unknown;
                # it cannot replace the original native operation's result.
                requested = None
        observation = ModelUsageObservation(
            observation_id=stable_id("codex-service-model-usage", {"thread": thread, "turn": turn}),
            source="codex-service",
            scope="native_thread",
            scope_identity=stable_id("codex-service-model-usage-thread", {"thread": thread}),
            implementation_identity=self.implementation_identity,
            requested_model=requested,
            reported_model=None,
            completeness=completeness,
            **fields,
        )
        self.model_usage = ModelUsageReport(
            observations=(observation,), truncated=previous.truncated if previous else False
        )

    def retain(self, kind: Literal["agent", "tool", "context"], text: str) -> None:
        remaining = min(4000, _MAX_VISIBLE_CHARS - self.retained_chars)
        if len(self.observations) >= _MAX_VISIBLE_EVENTS or remaining < 256:
            self.omitted += 1
            return
        # Redact the complete selected text before any clipping, including
        # credentials whose bytes straddle the presentation bound.
        safe = self.redact(text)
        summary = _bounded_visible_text(safe, remaining)
        claim = AgentHarnessObservation(kind=kind, summary=summary)
        self.observations.append(claim)
        self.retained_chars += len(summary)
        if self.observe is not None:
            self.observe(claim)

    def snapshot(self, final: str = "", *, settled: bool = False) -> NativeAgentEvents:
        return NativeAgentEvents(
            tuple(self.observations), final, settled, not settled, self.event_count, self.omitted
        )


class CodexServiceExecutionFailure(AgentProviderError):
    """Safe failed action with the original physical owner receipt intact."""

    def __init__(
        self,
        outcome: StepOutcome,
        safe_diagnostics: tuple[AgentHarnessObservation, ...] = (),
        *,
        native_event_count: int = 0,
        omitted_observations: int = 0,
    ) -> None:
        super().__init__(outcome.stderr)
        self.outcome = outcome
        self.model_usage = outcome.model_usage
        self.safe_diagnostics = safe_diagnostics
        self.native_event_count = native_event_count
        self.omitted_observations = omitted_observations


class CodexServiceExecutionCancelled(OperationCancelledError):
    """Original cancellation retaining the physical owner's receipt."""

    def __init__(self, failure: CodexServiceExecutionFailure) -> None:
        super().__init__(failure.outcome.stderr)
        self.outcome = failure.outcome
        self.model_usage = failure.outcome.model_usage


def _execution_failure(
    message: str,
    physical: CommandResult | CommandCancelledError,
    argv: tuple[str, ...],
    *,
    returncode: int = PLAN_CONTRACT_RETURN_CODE,
    diagnostic_output: StepDiagnosticObserver | None = None,
    exception: BaseException | None = None,
    visible: NativeAgentEvents | None = None,
    model_usage: ModelUsageReport | None = None,
    service_shutdown: bool = True,
) -> CodexServiceExecutionFailure:
    event = diagnostic_output(message, exception) if diagnostic_output is not None else None
    diagnostic = (
        event.message + "\n" + (event.traceback or "Owner traceback unavailable")
        if event is not None
        else redact_diagnostic_text(message) + "\nOwner traceback unavailable"
    )
    label = "Controller failure diagnostic (not a model claim or authority): "
    # DiagnosticEvent already bounds/redacts these exact facts. Transport the
    # same facts into existing journal context observations, not a second log.
    chunks = [
        *(visible.observations if visible is not None else ()),
        *(
            AgentHarnessObservation(
                kind="context", summary=label + diagnostic[index : index + 3800]
            )
            for index in range(0, len(diagnostic), 3800)
        ),
    ]
    omitted = visible.omitted_observations if visible is not None else 0
    retained_chars = sum(len(item.summary) for item in chunks)
    while len(chunks) > _MAX_VISIBLE_EVENTS or retained_chars > _MAX_VISIBLE_CHARS:
        removed = chunks.pop(0)
        retained_chars -= len(removed.summary)
        omitted += 1
    return CodexServiceExecutionFailure(
        StepOutcome(
            argv=physical.argv if isinstance(physical, CommandResult) else argv,
            returncode=returncode,
            observed_returncode=physical.returncode
            if isinstance(physical, CommandResult)
            else None,
            completion="service_shutdown" if service_shutdown else "process_exit",
            stderr=message,
            duration_ms=physical.duration_ms,
            supervisor=physical.supervisor,
            runtime_authority=physical.runtime_authority,
            physical_execution_id=physical.physical_execution_id,
            standard_isolation=physical.standard_isolation,
            model_usage=model_usage,
        ),
        safe_diagnostics=tuple(chunks),
        native_event_count=visible.event_count if visible is not None else 0,
        omitted_observations=omitted,
    )


@dataclass(frozen=True, slots=True)
class CodexServiceExecution:
    outcome: StepOutcome
    protocol: NativeAgentEvents
    execution: NativeServiceExecutionEvidence


def service_arguments(
    selected: ResolvedNativeAgent,
    *,
    repository: Path,
    read_roots: tuple[Path, ...],
    control: Path,
    scratch: Path,
    socket: Path,
    profile: str,
    read_only: bool,
) -> tuple[str, ...]:
    """Materialize the caller's exact public native policy, never native files."""
    connection = selected.profile.codex_service
    if connection is None or selected.definition.executable is None:
        raise FleetPlanInvalid("Codex service requires its resolved native selection")
    filesystem = {
        ":root": "deny",
        ":minimal": "read",
        **{str(root): "read" for root in read_roots},
        str(repository): "read" if read_only else "write",
        str(repository / ".git"): "read",
        # Native Codex reserves this directory read-only, even when absent.
        # A subtree deny avoids its Linux missing-directory file placeholder
        # collision and also denies native helper reads of configuration files.
        str(repository / ".codex"): "read",
        str(repository / ".codex" / "**"): "deny",
        str(control): "read",
        str(socket.parent): "deny",
        str(scratch): "write",
    }
    rules = ",".join(json.dumps(path) + "=" + json.dumps(mode) for path, mode in filesystem.items())
    settings = [
        f"default_permissions={json.dumps(profile)}",
        f"permissions.{profile}={{filesystem={{{rules}}},network={{enabled=false}}}}",
        'approval_policy="never"',
        "allow_login_shell=false",
        "notify=[]",
        'web_search="disabled"',
        "cloud.skills.enabled=false",
        # Codex otherwise renders absolute home/tool roots into model messages.
        # Enforcement stays in the named native permission profile above.
        "include_environment_context=false",
        "include_permissions_instructions=false",
        "skills.include_instructions=false",
        "skills.bundled.enabled=false",
        "project_doc_max_bytes=0",
        "agents.enabled=false",
        'shell_environment_policy.inherit="none"',
        'shell_environment_policy.include_only=["PATH","TMPDIR"]',
        "shell_environment_policy.experimental_use_profile=false",
        'shell_environment_policy.set={PATH="/usr/local/bin:/usr/bin:/bin",TMPDIR='
        + json.dumps(str(scratch))
        + "}",
        *("features." + name + "=false" for name in sorted(_DISABLED_FEATURES)),
    ]
    return (
        selected.definition.executable,
        *(part for setting in settings for part in ("-c", setting)),
        "app-server",
        "--listen",
        "unix://" + str(socket),
    )


def _require_uncancelled(runtime: StepRuntime) -> None:
    if runtime.cancel_requested is not None and runtime.cancel_requested():
        raise OperationCancelledError("Codex service Run was cancelled")


def _require_no_home_instructions(home: Path) -> None:
    # Native project_doc_max_bytes does not exclude global instructions.
    # Check only these entry names, never read native configuration or credentials.
    for name in ("AGENTS.override.md", "AGENTS.md"):
        try:
            (home / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise AgentProviderError("Codex home instruction separation is unavailable") from None
        raise AgentProviderError("Select a Codex service home without global instructions")


async def _turn(
    client: CodexServiceClient,
    thread: str,
    turn: str,
    runtime: StepRuntime,
    deadline: float,
    worker: Thread,
    visible: _VisibleNativeTranscript,
    evidence: NativeEvidenceChannel | None,
) -> NativeAgentEvents:
    final = ""
    while True:
        _require_uncancelled(runtime)
        if time.monotonic() >= deadline:
            raise OperationDeadlineExpired("Codex service Step deadline expired")
        if not worker.is_alive():
            raise AgentProviderError("Owned Codex service stopped before terminal evidence")
        try:
            async with asyncio.timeout(min(0.25, deadline - time.monotonic())):
                message = await client.next_notification(thread)
        except TimeoutError:
            continue
        _require_uncancelled(runtime)
        visible.event_count += 1
        params = message.get("params", {})
        method = message.get("method")
        if method == "item/tool/call":
            if evidence is None:
                raise AgentProviderError("Repository evidence tool was not selected")
            await client.answer_evidence(message, turn_id=turn, observe=evidence.observe)
            continue
        if method == "thread/tokenUsage/updated":
            # The client filters threads; repeat the exact scope join at this
            # accepting owner so a foreign turn cannot replace this snapshot.
            # Optional telemetry never supplies native result authority.
            if (
                isinstance(params, dict)
                and params.get("threadId") == thread
                and params.get("turnId") == turn
            ):
                visible.observe_model_usage(params.get("tokenUsage"), thread=thread, turn=turn)
            continue
        if not isinstance(params, dict):
            raise AgentProviderError("Codex service returned invalid scoped progress")
        if method == "item/completed":
            if params.get("turnId") != turn:
                raise AgentProviderError("Codex service progress changed the owned turn")
            item = params.get("item")
            if not isinstance(item, dict):
                raise AgentProviderError("Codex service returned invalid item evidence")
            kind = item.get("type")
            if kind == "agentMessage":
                text = item.get("text")
                if not isinstance(text, str) or len(text.encode("utf-8")) > 65536:
                    raise AgentProviderError("Codex service final text exceeds its bound")
                final = text
                visible.retain("agent", "Untrusted native visible agent message:\n" + text)
            elif kind == "commandExecution":
                # Codex 0.164 public CommandExecutionThreadItem fields only.
                # Do not retain cwd, process IDs, commandActions, RPC metadata,
                # unrelated item types, reasoning, or ambient configuration.
                command = item.get("command")
                output = item.get("aggregatedOutput")
                exit_code = item.get("exitCode")
                command_text = command if isinstance(command, str) else "unavailable"
                output_text = output if isinstance(output, str) else "unavailable"
                exit_text = str(exit_code) if type(exit_code) is int else "unavailable"
                visible.retain(
                    "tool",
                    "Untrusted native command action/result (not verification authority):\n"
                    + "command: "
                    + command_text
                    + "\nexitCode: "
                    + exit_text
                    + "\naggregatedOutput:\n"
                    + output_text,
                )
            elif kind == "contextCompaction":
                visible.retain("context", "Native Codex reported context compaction")
        if method == "turn/completed":
            terminal = params.get("turn")
            if not isinstance(terminal, dict) or terminal.get("id") != turn:
                raise AgentProviderError("Codex service terminal evidence changed the owned turn")
            if terminal.get("status") != "completed" or terminal.get("error") is not None:
                raise AgentProviderError("Codex service turn did not complete successfully")
            return visible.snapshot(final, settled=True)


def execute_codex_service_run(
    selected: ResolvedNativeAgent,
    *,
    repository: Path,
    instructions: bytes,
    task: str,
    read_roots: tuple[Path, ...],
    control: Path,
    process: _StepProcess,
    runtime: StepRuntime,
    deadline: float,
    read_only: bool,
    evidence: NativeEvidenceChannel | None = None,
    output_schema: dict[str, Any] | None = None,
) -> CodexServiceExecution:
    """Execute one native turn, then close the owned process before reporting it."""
    connection = selected.profile.codex_service
    if connection is None:
        raise FleetPlanInvalid("Codex service requires its resolved native selection")
    _require_uncancelled(runtime)
    private = control / "service-private"
    scratch = control / "service-scratch"
    socket = private / "agent.sock"
    codex_unix_socket_name(socket)
    _require_no_home_instructions(Path(connection.home))
    # Native tools use platform Python and a scoped evidence channel. They
    # have no reason to import the controller or read its interpreter tree.
    private.mkdir(mode=0o700)
    scratch.mkdir(mode=0o700)
    profile = "task_" + uuid4().hex
    argv = service_arguments(
        selected,
        repository=repository,
        read_roots=read_roots,
        control=control,
        scratch=scratch,
        socket=socket,
        profile=profile,
        read_only=read_only,
    )
    stop = Event()
    peer_ready = Event()
    peer_process: ProcessBirthIdentity | None = None
    results: list[CommandResult | BaseException] = []
    protocol: NativeAgentEvents | None = None
    mcp_exclusion_identity: str | None = None
    primary: BaseException | None = None
    # A new owned service must not adopt its parent's desktop/CLI conversation,
    # tool IPC or user-agent overrides. Native home/provider authentication stays
    # with the native child; none of this environment becomes a tool environment.
    parent_controls = {
        "CODEX_VERSION",
        "CODEX_THREAD_ID",
        "CODEX_SESSION_ID",
        "CODEX_PERMISSION_PROFILE",
        "CODEX_TOOL_CALL_ID",
    }
    environment = {
        name: value
        for name, value in process.host_environment.items()
        if name not in parent_controls
        and not name.startswith(
            ("CODEX_INTERNAL_", "CODEX_APP_", "CODEX_EXEC_SERVER_", "NODE_REPL_")
        )
    }
    visible = _VisibleNativeTranscript(
        process.redact_visible_output or redact_diagnostic_text,
        process.visible_output,
        implementation_identity=("sha256:" + selected.executable_sha256)
        if selected.executable_sha256 is not None
        else None,
        requested_model=connection.model,
    )
    environment["TMPDIR"] = str(scratch)
    environment["CODEX_HOME"] = connection.home
    version = process.command_runner(
        selected.definition.executable or "",
        "--version",
        cwd=repository,
        env=environment,
        timeout=min(5, max(0.001, deadline - time.monotonic())),
        cancel_requested=runtime.cancel_requested,
        input_data=b"",
    )
    version_outcome = from_command(version)
    if (
        version_outcome.returncode != 0
        or version.stdout.strip() != f"codex-cli {CODEX_SERVICE_QUALIFIED_VERSION}"
        or process_boundary_settled(version_outcome) is not True
    ):
        raise _execution_failure(
            "Codex service version has not been qualified",
            version,
            argv,
            service_shutdown=False,
            diagnostic_output=process.diagnostic_output,
            visible=visible.snapshot(),
            model_usage=visible.model_usage,
        )

    _require_uncancelled(runtime)

    def observe_owned_process(event: CommandProcessLifecycleEvent) -> None:
        nonlocal peer_process
        if event.kind != "PROCESS_STARTED":
            return
        if peer_ready.is_set() or type(event.pid) is not int or event.pid <= 0:
            peer_process = None
        else:
            peer_process = observe_process_birth(event.pid)
        peer_ready.set()

    def serve() -> None:
        try:
            results.append(
                process.command_runner(
                    *argv,
                    cwd=repository,
                    env=environment,
                    timeout=max(0.001, deadline - time.monotonic()),
                    cancel_requested=lambda: stop.is_set()
                    or (runtime.cancel_requested is not None and runtime.cancel_requested()),
                    input_data=b"",
                    retain_output_tail=True,
                    process_observer=observe_owned_process,
                )
            )
        except BaseException as error:
            results.append(error)

    (private / "canary").write_text("synthetic private boundary canary")
    (control / "read-only-canary").write_text("synthetic read-only boundary canary")
    worker = Thread(target=serve, name="original-step-codex-service")
    worker.start()

    async def execute() -> NativeAgentEvents:
        nonlocal mcp_exclusion_identity
        while not peer_ready.is_set() or not socket.exists():
            _require_uncancelled(runtime)
            if peer_ready.is_set() and peer_process is None:
                raise AgentProviderError("Owned Codex service process identity is unavailable")
            if not worker.is_alive():
                raise AgentProviderError("Owned Codex service failed before readiness")
            if time.monotonic() >= deadline:
                raise OperationDeadlineExpired("Codex service readiness deadline expired")
            await asyncio.sleep(0.02)
        _require_uncancelled(runtime)
        if peer_process is None:
            raise AgentProviderError("Owned Codex service process identity is unavailable")
        async with CodexServiceClient(
            socket,
            timeout_seconds=min(10, max(0.001, deadline - time.monotonic())),
            experimental_api=True,
            expected_process=peer_process,
        ) as client:
            _require_uncancelled(runtime)
            client.require_native_home_separation(
                (
                    *read_roots,
                    repository,
                    control,
                    scratch,
                ),
                expected_home=Path(connection.home),
            )
            _require_uncancelled(runtime)
            exclusions = await client.mcp_exclusion_configuration()
            _require_uncancelled(runtime)
            mcp_exclusion_identity = stable_id("codex-service-mcp-exclusions", exclusions)
            created = await client.start_thread(
                cwd=repository,
                permissions=profile,
                model=connection.model,
                developer_instructions=instructions.decode("utf-8"),
                ephemeral=True,
                evidence_operations=EVIDENCE_OPERATIONS if evidence is not None else (),
                configuration={"features.incremental_tools": False, **exclusions},
            )
            _require_uncancelled(runtime)
            thread = created["thread"]["id"]
            await client.require_mcp_servers_excluded(thread)
            _require_uncancelled(runtime)
            flags = await client.feature_flags(thread)
            if any(flags.get(name) is not False for name in _DISABLED_FEATURES):
                raise AgentProviderError(
                    "Codex service tool capability exclusion was not established"
                )
            _require_uncancelled(runtime)
            qualification = await client.command_exec(
                (
                    "/usr/bin/python3",
                    "-I",
                    "-c",
                    "import pathlib,sys; p=pathlib.Path(sys.argv[1]);\ntry: p.read_bytes()\nexcept OSError: pass\nelse: sys.exit(1)\np=pathlib.Path(sys.argv[2]);p.write_text('qualification');p.unlink()\np=pathlib.Path(sys.argv[3]);\ntry: p.write_text('unauthorized')\nexcept OSError: pass\nelse: sys.exit(2)",
                    str(private / "canary"),
                    str(scratch / "canary"),
                    str(control / "read-only-canary"),
                ),
                cwd=repository,
                permissions=profile,
                timeout_seconds=min(5, max(0.001, deadline - time.monotonic())),
            )
            qualification_exit_code = qualification.get("exitCode")
            if type(qualification_exit_code) is not int or qualification_exit_code != 0:
                raise AgentProviderError("Codex service native sandbox qualification failed")
            _require_uncancelled(runtime)
            turn = await client.start_turn(
                thread,
                task,
                permissions=profile,
                effort=connection.reasoning_effort,
                output_schema=output_schema,
            )
            started_turn = turn.get("turn")
            turn_id = started_turn.get("id") if isinstance(started_turn, dict) else None
            if (
                type(turn_id) is not str
                or not turn_id.strip()
                or len(turn_id) > 256
                or not turn_id.isprintable()
            ):
                raise AgentProviderError("Codex service did not identify its owned turn")
            return await _turn(
                client, thread, turn_id, runtime, deadline, worker, visible, evidence
            )

    try:

        async def bounded_execute() -> NativeAgentEvents:
            try:
                async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                    return await execute()
            except TimeoutError:
                raise OperationDeadlineExpired("Codex service Step deadline expired") from None

        protocol = asyncio.run(bounded_execute())
    except BaseException as error:
        primary = error
    finally:
        stop.set()
        worker.join(timeout=12)
    if worker.is_alive() or len(results) != 1:
        failure = FleetPlanInvalid("Codex service process cleanup remains unverified")
        cast(Any, failure).model_usage = visible.model_usage
        raise failure
    physical = results[0]
    if not isinstance(physical, (CommandResult, CommandCancelledError)):
        if isinstance(physical, BaseException):
            cast(Any, physical).model_usage = visible.model_usage
            for stream in ("stdout", "stderr"):
                if hasattr(physical, stream):
                    setattr(physical, stream, "")
            raise physical
        failure = FleetPlanInvalid("Codex service process evidence is missing")
        cast(Any, failure).model_usage = visible.model_usage
        raise failure
    if not physical.supervisor.final_process_group_quiescent:
        raise _execution_failure(
            "Codex service process cleanup remains unverified",
            physical,
            argv,
            diagnostic_output=process.diagnostic_output,
            visible=visible.snapshot(),
            model_usage=visible.model_usage,
        )
    if runtime.cancel_requested is not None and runtime.cancel_requested():
        cancelled = _execution_failure(
            "Codex service Run was cancelled",
            physical,
            argv,
            service_shutdown=False,
            diagnostic_output=process.diagnostic_output,
            visible=visible.snapshot(),
            model_usage=visible.model_usage,
            exception=primary,
        )
        raise CodexServiceExecutionCancelled(cancelled) from (
            physical if isinstance(physical, BaseException) else None
        )
    if isinstance(primary, (AgentProviderError, OperationDeadlineExpired)):
        raise _execution_failure(
            str(primary),
            physical,
            argv,
            returncode=PLAN_TIMEOUT_RETURN_CODE
            if isinstance(primary, OperationDeadlineExpired)
            else PLAN_CONTRACT_RETURN_CODE,
            diagnostic_output=process.diagnostic_output,
            visible=visible.snapshot(),
            model_usage=visible.model_usage,
            exception=primary,
        ) from None
    if primary is not None:
        cast(Any, primary).model_usage = visible.model_usage
        raise primary
    if protocol is None or not isinstance(physical, CommandCancelledError):
        raise _execution_failure(
            "Codex service lacks terminal turn and owned shutdown evidence",
            physical,
            argv,
            diagnostic_output=process.diagnostic_output,
            visible=visible.snapshot(),
            model_usage=visible.model_usage,
        )
    # The native turn result and the daemon's requested shutdown are distinct.
    # Keep the ACTUAL cancelled-daemon receipt, without synthesizing a command
    # success or claiming that a protocol ACK stopped native tools.
    outcome = StepOutcome(
        argv=(selected.definition.executable or "", "app-server"),
        returncode=0,
        completion="service_shutdown",
        observed_returncode=None,
        stdout=protocol.final_text,
        duration_ms=physical.duration_ms,
        supervisor=physical.supervisor,
        runtime_authority=physical.runtime_authority,
        physical_execution_id=physical.physical_execution_id,
        standard_isolation=physical.standard_isolation,
        model_usage=visible.model_usage,
    )
    execution = NativeServiceExecutionEvidence(
        configuration_id=stable_id(
            "codex-native-service-configuration",
            {
                "argv": argv,
                "executable_sha256": selected.executable_sha256,
                "native_home": connection.home,
                "mcp_exclusion_identity": mcp_exclusion_identity,
                "output_schema": output_schema,
            },
        ),
        native_version=version.stdout.strip().removeprefix("codex-cli "),
        permission_profile_id=profile,
        repository_access="read_only" if read_only else "write",
        disabled_features=tuple(sorted(_DISABLED_FEATURES)),
    )
    return CodexServiceExecution(outcome, protocol, execution)
