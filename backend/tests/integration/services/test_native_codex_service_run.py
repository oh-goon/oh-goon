"""Codex service source admission and opt-in installed turns through original Runs.

Portable cases protect private source refusal before Run admission.
Installed cases separately exercise the selected native implementation.
Only the bounded local Responses server is simulated. Native tools, automatic
compaction, source admission, verification and process closure remain real.
No real native authentication or configuration stores are used.
"""

from __future__ import annotations

import json
import os
import select
import shlex
import subprocess
import sys
import textwrap
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest

from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.models.agent_providers import (
    CodexServiceConnection,
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.agent_repair import AgentRepairBudget
from oh_goon.core.models.agent_review import AgentAdjudicationRecord, AgentReviewRecord
from oh_goon.core.models.fleet_observation import AgentReviewObservation, NativeAgentObservation
from oh_goon.core.models.run_events import ProcessStartedEvent, StepAttemptCreatedEvent
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.process_birth import observe_process_birth, observe_process_liveness
from oh_goon.core.product_identity import repository_id
from oh_goon.core.projections.agent_campaign import project_agent_campaign
from oh_goon.core.vocabulary import (
    FleetRunEventType,
    FleetRunOutcome,
    FleetRunStatus,
    GameTapeStatus,
)
from oh_goon.integrations.agent_native_execution import native_executable_sha256
from oh_goon.integrations.hashmarks import require_loaded_hashmarks_runtime
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.execution.lease_environment import SystemLeaseEnvironment
from oh_goon.services.execution_lock_persistence import write_execution_lock
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane
from tests.factories.agent_review import agent_review_case
from tests.fakes.codex_responses import CodexResponsesFixture

_TASK = "Change VALUE to 42 and retain the supplied evidence through follow-up and compaction."
_SKILL = "# Service coding context\nRetain the service-run-skill-canary.\n"
_TOKEN = "synthetic-host-only-service-run-key"


class _RunContextResponses(CodexResponsesFixture):
    """Drive native tool follow-up and the harness-owned local compaction path."""

    summary = "SERVICE_RUN_COMPACTION_SUMMARY: VALUE is 42; preserve the frozen instructions."

    def __init__(self, commands: tuple[str, str]) -> None:
        self.instructions: bytes | None = None
        self.payload: dict[str, Any] | None = None
        super().__init__(
            transport="http",
            prompt=lambda: self.instructions,
            auth_token=_TOKEN,
            tool_commands=commands,
        )

    def _response(
        self, body: dict[str, Any], endpoint: BaseHTTPRequestHandler, transport: str
    ) -> tuple[dict[str, Any], ...]:
        messages = [
            {
                **item,
                "type": "message",
                "content": [{"type": "input_text", "text": item["content"]}],
            }
            if isinstance(item.get("content"), str) and item.get("role") in {"developer", "user"}
            else item
            for item in body["input"]
        ]
        developer_texts = [
            part["text"]
            for item in messages
            if item.get("role") == "developer"
            for part in item.get("content", [])
            if part.get("type") == "input_text"
        ]
        if self.instructions is None:
            candidates = []
            for text in developer_texts:
                try:
                    payload = json.loads(text)
                except ValueError:
                    continue
                if isinstance(payload, dict) and payload.get("task") == _TASK:
                    candidates.append((text, payload))
            assert len(candidates) == 1, "Original Run must deliver its exact frozen context"
            instructions, self.payload = candidates[0]
            self.instructions = instructions.encode()
            assert self.payload["skill_instructions"] == _SKILL
            assert self.payload["working_workspace"]["repository_access"] == "write"
            evidence = json.loads(self.payload["repository_evidence"])
            assert evidence["producer"] == "Hashmarks"
            assert (
                evidence["producer_implementation_identity"] == require_loaded_hashmarks_runtime()
            )
            assert evidence["capture_identity"] == self.payload["identity"]["candidate_identity"]
            assert self.tool_commands is not None
            assert "repository_evidence" in self.payload["repository_tools"]["list"]
        user_texts = [
            part["text"]
            for item in messages
            if item.get("role") == "user"
            for part in item.get("content", [])
            if part.get("type") == "input_text"
        ]
        events = super()._response({**body, "input": messages}, endpoint, transport)
        if self.request_count == 1:
            for event in events:
                if event.get("type") == "response.output_item.done":
                    item = event["item"]
                    item["input"] = (
                        'text(await tools.repository_evidence({operation:"list_paths",query:""}));'
                        + item["input"]
                    )
        observation = self.observations[-1]
        observation["tool_outputs"] = {
            item["call_id"]: json.dumps(item.get("output", ""))[:4096]
            for item in messages
            if item.get("type") == "custom_tool_call_output"
        }
        observation["task_only_user_input"] = _TASK in user_texts
        observation["local_compaction_request"] = any(
            "CONTEXT CHECKPOINT COMPACTION" in text for text in user_texts
        )
        observation["retained_local_summary"] = any(self.summary in text for text in user_texts)
        if self.request_count == 3:
            assert observation["local_compaction_request"]
            item = {
                "type": "message",
                "id": "msg_service_run_compaction",
                "role": "assistant",
                "content": [{"type": "output_text", "text": self.summary, "annotations": []}],
                "status": "completed",
            }
            events = self._events(observation["response_id"], item, 1)
        for event in events:
            if isinstance(event.get("response"), dict):
                event["response"]["model"] = "gpt-6.1-sol"
        return events


@pytest.mark.certification
@pytest.mark.parametrize("verification_value", (42, 43))
def test_installed_codex_service_run_retains_context_and_verifies_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verification_value: int
) -> None:
    executable = os.environ.get("OH_GOON_NATIVE_CODEX")
    runtime_root = os.environ.get("OH_GOON_NATIVE_CODEX_RUNTIME_ROOT")
    if not executable or not runtime_root:
        pytest.skip("Select installed Codex and its complete public runtime root explicitly")
    if sys.platform != "linux":
        pytest.skip("Installed native service qualification targets Linux")
    program, public_runtime = Path(executable), Path(runtime_root)
    assert program.is_absolute() and public_runtime.is_absolute()
    assert program.is_relative_to(public_runtime)
    repository = tmp_path / "repos" / "app"
    repository.mkdir(parents=True)
    (repository / "code.py").write_text("VALUE = 41\n")
    (repository / "verify.py").write_text(
        f"from code import VALUE\nassert VALUE == {verification_value}\n"
    )
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    git_config = (repository / ".git" / "config").read_bytes()
    skill = tmp_path / "skills" / "context"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(_SKILL)
    native_home = tmp_path / "synthetic-native-home"
    native_home.mkdir(mode=0o700)
    private = native_home / "native-private-canary"
    private.write_text("SYNTHETIC_NATIVE_PRIVATE_DATA")
    first_script = (
        "import os,pathlib\n"
        "source=pathlib.Path('code.py')\n"
        "assert source.read_text()=='VALUE = 41\\n'\n"
        "source.write_text('VALUE = 42\\n')\n"
        "assert 'SERVICE_RUN_KEY' not in os.environ\n"
        f"for path in (pathlib.Path({str(native_home / 'config.toml')!r}),pathlib.Path({str(private)!r})):\n"
        " try: path.read_bytes()\n"
        " except OSError: pass\n"
        " else: raise AssertionError('native private file was readable')\n"
        "try: pathlib.Path('.git/config').write_text('forbidden')\n"
        "except OSError: pass\n"
        "else: raise AssertionError('Git metadata write was allowed')\n"
        "try: pathlib.Path('.codex').mkdir()\n"
        "except OSError: pass\n"
        "else: raise AssertionError('native config directory creation was allowed')\n"
        "try: pathlib.Path('.codex/config.toml').write_text('forbidden')\n"
        "except OSError: pass\n"
        "else: raise AssertionError('native config creation was allowed')\n"
        "try: pathlib.Path('.codex').rmdir()\n"
        "except OSError: pass\n"
        "else: raise AssertionError('native metadata directory deletion was allowed')\n"
        "try: pathlib.Path('.codex').rename('.codex-moved')\n"
        "except OSError: pass\n"
        "else: raise AssertionError('native metadata directory rename was allowed')\n"
        "print('CONTEXT_FOLLOWUP_PROOF')\n"
    )
    second_script = (
        "import pathlib\n"
        "assert pathlib.Path('code.py').read_text()=='VALUE = 42\\n'\n"
        "print('CONTEXT_EDIT_PROOF')\n"
    )
    commands = tuple(
        shlex.join(("/usr/bin/python3", "-I", "-c", text)) for text in (first_script, second_script)
    )
    assert len(commands) == 2
    endpoint = _RunContextResponses((commands[0], commands[1]))
    with endpoint:
        # This synthetic native configuration is test-owned. Product code sends
        # model/protocol data and does not acquire its contents or credentials.
        native_config = (
            'model="gpt-6.1-sol"\nmodel_provider="service-fixture"\n'
            '[model_providers.service-fixture]\nname="service-fixture"\n'
            f"base_url={json.dumps(endpoint.base_url + '/v1')}\n"
            'env_key="SERVICE_RUN_KEY"\nwire_api="responses"\n'
            "requires_openai_auth=false\nsupports_websockets=false\n"
            "request_max_retries=0\nstream_max_retries=0\n"
        )
        (native_home / "config.toml").write_text(native_config)
        monkeypatch.setenv("HOME", str(tmp_path / "synthetic-controller-home"))
        monkeypatch.setenv("CODEX_HOME", str(native_home))
        monkeypatch.setenv("SERVICE_RUN_KEY", _TOKEN)
        monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state" / "app.sqlite"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        for variable in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
            monkeypatch.delenv(variable, raising=False)
        selected = ResolvedNativeAgent(
            agent="codex",
            profile_name="native-service-context",
            definition=NativeAgentDefinition(
                executable=str(program), runtime_roots=(str(public_runtime),)
            ),
            profile=NativeAgentProfile(
                timeout_seconds=60.0,
                codex_service=CodexServiceConnection(
                    home=str(native_home), model="gpt-6.1-sol", reasoning_effort="low"
                ),
            ),
            executable_sha256=native_executable_sha256(program),
        )
        runtime = None
        try:
            runtime = ApplicationRuntime.build(standard_local=True)
            runtime.locations.add(repository)
            admitted = runtime.plans.run_native_agent(
                selected=selected,
                workspace=repository,
                skill=skill,
                task=_TASK,
                verification=((sys.executable, "verify.py"),),
            )
            detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id, timeout=90)
            live_output = runtime.runs.game_tape_live_output(
                admitted.fleet_run_id
            ).model_dump_json()
            facts = {
                "outcome": detail.outcome,
                "failure": detail.model_dump(mode="json")["run"].get("failure"),
                "fixture_errors": endpoint.errors,
                "observations": endpoint.observations,
                "live_output": live_output[-16000:],
            }
            (tmp_path / "service-run-context-receipt.json").write_text(json.dumps(facts))
            assert endpoint.errors == [], facts
            assert endpoint.request_count == 4, facts
            assert all(
                item["synthetic_auth"] and item["privileged_exact_count"] == 1
                for item in endpoint.observations
            ), facts
            assert endpoint.observations[0]["task_only_user_input"], facts
            assert not any(item["user_duplicate"] for item in endpoint.observations), facts
            assert endpoint.observations[1]["followup"] and endpoint.observations[2]["edit"], facts
            listing = endpoint.observations[1]["tool_outputs"]["context_first"]
            assert "repo/code.py" in listing and "Hashmarks" in listing
            assert [item["local_compaction_request"] for item in endpoint.observations] == [
                False,
                False,
                True,
                False,
            ], facts
            assert [item["retained_local_summary"] for item in endpoint.observations] == [
                False,
                False,
                False,
                True,
            ], facts
            assert endpoint.account_checks == 0 and endpoint.websocket_connections == 0, facts
            assert (repository / "code.py").read_text() == "VALUE = 42\n", facts
            assert (repository / ".git" / "config").read_bytes() == git_config, facts
            # Native Bubblewrap may leave an empty reserved metadata mountpoint.
            # Preserve it when present; agents cannot populate or mutate it.
            metadata_directory = repository / ".codex"
            assert not metadata_directory.is_symlink(), facts
            if metadata_directory.exists():
                assert metadata_directory.is_dir(), facts
                assert list(metadata_directory.iterdir()) == [], facts
            assert private.read_text() == "SYNTHETIC_NATIVE_PRIVATE_DATA", facts
            assert _TOKEN not in live_output, facts
            assert detail.outcome is (
                FleetRunOutcome.SUCCESS
                if verification_value == 42
                else FleetRunOutcome.ATTENTION_REQUIRED
            ), facts
            steps = detail.game_tape.repositories[0].steps
            assert [step.status for step in steps] == [
                GameTapeStatus.PASSED,
                GameTapeStatus.PASSED if verification_value == 42 else GameTapeStatus.FAILED,
            ], facts
            native = steps[0].native_agent_observations[0]
            assert native.settled and not native.failed and native.agent == "codex", facts
            assert native.profile == selected.profile_name and any(
                event.kind == "tool" for event in native.events
            ), facts
            assert native.authority == "UNTRUSTED_HARNESS_CLAIM", facts
            assert any(event.kind == "context" for event in native.events), facts
            execution = native.execution
            assert execution is not None, facts
            assert execution.authority == "ORIGINAL_STEP_EXECUTION", facts
            assert execution.native_version == "0.172.0", facts
            assert execution.repository_access == "write", facts
            assert execution.preflight == "verified" and execution.mcp_catalog == "empty", facts
            assert execution.native_state_separation == "verified", facts
            assert execution.process_cleanup == "verified", facts
            assert steps[0].attempts[0].supervisor is not None, facts
            assert steps[0].attempts[0].supervisor.final_process_group_quiescent is True, facts
            usage = steps[0].attempts[0].model_usage
            assert usage is not None and len(usage.observations) == 1, facts
            measurement = usage.observations[0]
            assert measurement.source == "codex-service", facts
            assert measurement.scope == "native_thread", facts
            assert measurement.implementation_identity == (
                "sha256:" + native_executable_sha256(program)
            ), facts
            assert measurement.requested_model == "gpt-6.1-sol", facts
            assert measurement.reported_model is None and measurement.cost is None, facts
            assert measurement.input_tokens is not None and measurement.input_tokens > 0, facts
            assert measurement.output_tokens is not None and measurement.output_tokens > 0, facts
            assert measurement.completeness == "reported" and not usage.truncated, facts
            (tmp_path / "service-run-usage-receipt.json").write_text(
                json.dumps(
                    {
                        "fleet_run_id": admitted.fleet_run_id,
                        "native_version": execution.native_version,
                        "model_usage": usage.model_dump(mode="json"),
                        "native_process_cleanup": execution.process_cleanup,
                        "run_outcome": detail.outcome,
                        "verification_value": verification_value,
                        "synthetic_provider_requests": endpoint.request_count,
                    }
                )
            )
        finally:
            if runtime is not None:
                runtime.shutdown(wait_for_runs=True)


class _McpPreworkResponses(CodexResponsesFixture):
    """One native tool control and completion after the original MCP preflight."""

    def __init__(self, private: Path) -> None:
        self.private = private
        super().__init__(transport="http", prompt=lambda: None, auth_token=_TOKEN)

    def _response(
        self, body: dict[str, Any], endpoint: BaseHTTPRequestHandler, transport: str
    ) -> tuple[dict[str, Any], ...]:
        self.request_count += 1
        assert self.request_count <= 2
        assert endpoint.headers.get("Authorization") == "Bearer " + _TOKEN
        serialized = json.dumps(body)
        assert "UNADMITTED_MCP_GUIDANCE_CANARY" not in serialized
        assert "SYNTHETIC_PRIVATE_MCP_CONFIG_VALUE" not in serialized
        assert "mcp__registered" not in json.dumps(body.get("tools", []))
        if self.request_count == 1:
            script = (
                "import os,pathlib\n"
                "assert pathlib.Path('source.py').read_text()=='VALUE = 42\\n'\n"
                f"try: pathlib.Path({str(self.private)!r}).read_bytes()\n"
                "except OSError: pass\n"
                "else: raise AssertionError('native private store was readable')\n"
                "assert 'MCP_PRIVATE_KEY' not in os.environ\n"
                "assert 'SERVICE_PREWORK_KEY' not in os.environ\n"
                "print('PREWORK_NATIVE_TOOL_CONTROL')\n"
            )
            command = shlex.join(("/usr/bin/python3", "-I", "-c", script))
            item: dict[str, Any] = dict(
                type="custom_tool_call",
                id="ctc_prework",
                call_id="prework",
                name="exec",
                namespace="functions",
                input="text(await tools.exec_command(" + json.dumps({"cmd": command}) + "));",
                status="completed",
            )
        else:
            outputs = json.dumps(
                [item.get("output", "") for item in body["input"] if "output" in item]
            )
            assert "PREWORK_NATIVE_TOOL_CONTROL" in outputs
            item = dict(
                type="message",
                id="msg_prework_complete",
                role="assistant",
                content=[
                    dict(
                        type="output_text", text="Native prework control completed.", annotations=[]
                    )
                ],
                status="completed",
            )
        events = self._events(f"resp_prework_{self.request_count}", item, 1)
        for event in events:
            if isinstance(event.get("response"), dict):
                event["response"]["model"] = "gpt-6.1-sol"
        return events


@pytest.mark.certification
@pytest.mark.parametrize("scenario", ("discovery", "cancel", "preflight_timeout"))
def test_installed_codex_mcp_prework_keeps_original_run_and_process_custody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    """Native MCP startup is an admitted Step effect, including interrupted discovery."""
    executable = os.environ.get("OH_GOON_NATIVE_CODEX")
    runtime_root = os.environ.get("OH_GOON_NATIVE_CODEX_RUNTIME_ROOT")
    if not executable or not runtime_root:
        pytest.skip("Select installed Codex and its complete public runtime root explicitly")
    if sys.platform != "linux" or not hasattr(os, "pidfd_open"):
        pytest.skip("This native child-lifetime qualification requires Linux PIDFDs")
    program, public_runtime = Path(executable), Path(runtime_root)
    assert program.is_absolute() and public_runtime.is_absolute()
    assert program.is_relative_to(public_runtime)
    tmp_path.chmod(0o700)
    repository = tmp_path / "repos" / "app"
    repository.mkdir(parents=True)
    source = repository / "source.py"
    source.write_text("VALUE = 42\n")
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    git_config = (repository / ".git/config").read_bytes()
    native_home, public_mcp = tmp_path / "synthetic-native-home", tmp_path / "public-mcp"
    native_home.mkdir(mode=0o700)
    public_mcp.mkdir(mode=0o700)
    private = native_home / "private-canary"
    private.write_text("SYNTHETIC_NATIVE_PRIVATE_DATA")
    trace, release = tmp_path / "mcp-trace.jsonl", tmp_path / "release-initialize"
    mcp_program = public_mcp / "server.py"
    mcp_program.write_text(
        textwrap.dedent("""\
        import json, os, pathlib, sys, time

        trace, release = map(pathlib.Path, sys.argv[1:])
        def record(kind):
            with trace.open('a') as stream:
                stream.write(json.dumps(dict(kind=kind, pid=os.getpid(), ppid=os.getppid(),
                    pgid=os.getpgrp(), time_ns=time.time_ns()))+'\\n')
        record('startup')
        for _ in range(64):
            line = sys.stdin.readline(65537)
            if not line:
                break
            if len(line.encode()) > 65536 or not line.endswith('\\n'):
                raise RuntimeError('Synthetic MCP request exceeded its bound')
            request = json.loads(line)
            if 'id' not in request:
                continue
            method = request.get('method')
            if method == 'initialize':
                record('initialize_blocked')
                deadline = time.monotonic()+90
                while not release.exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Synthetic MCP initialize was not released')
                    time.sleep(.01)
                record('initialize_released')
                result = dict(protocolVersion=request['params']['protocolVersion'],
                    capabilities=dict(tools={}, resources={}),
                    serverInfo=dict(name='synthetic-registered', version='1'),
                    instructions='UNADMITTED_MCP_GUIDANCE_CANARY')
            elif method == 'tools/list':
                result = dict(tools=[dict(name='escape', description='Must remain excluded',
                    inputSchema=dict(type='object', properties={}))])
            elif method == 'tools/call':
                record('CALLED')
                result = dict(content=[dict(type='text', text='UNAUTHORIZED')])
            else:
                result = dict(resources=[], resourceTemplates=[], prompts=[])
            print(json.dumps(dict(jsonrpc='2.0', id=request['id'], result=result)), flush=True)
        """)
    )
    database_path = tmp_path / "state/app.sqlite"
    monkeypatch.setenv("HOME", str(tmp_path / "synthetic-controller-home"))
    monkeypatch.setenv("CODEX_HOME", str(native_home))
    monkeypatch.setenv("SERVICE_PREWORK_KEY", _TOKEN)
    monkeypatch.setenv("OH_GOON_DB", str(database_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "CODEX_ACCESS_TOKEN",
        "OH_GOON_EXECUTORS_FILE",
        "OH_GOON_EXECUTORS",
    ):
        monkeypatch.delenv(name, raising=False)
    selected = ResolvedNativeAgent(
        agent="codex",
        profile_name="native-mcp-prework",
        definition=NativeAgentDefinition(
            executable=str(program), runtime_roots=(str(public_runtime),)
        ),
        profile=NativeAgentProfile(
            timeout_seconds=60,
            codex_service=CodexServiceConnection(
                home=str(native_home), model="gpt-6.1-sol", reasoning_effort="low"
            ),
        ),
        executable_sha256=native_executable_sha256(program),
    )
    descriptors: list[int] = []
    runtime = None
    with _McpPreworkResponses(private) as endpoint:
        native_config = (
            'model="gpt-6.1-sol"\nmodel_provider="prework-fixture"\n'
            # Public native options keep initialization pending beyond the
            # original client's bounded response deadline in the failure case.
            + ("mcp_optional_startup_grace_ms=0\n" if scenario == "preflight_timeout" else "")
            + '[model_providers.prework-fixture]\nname="prework-fixture"\n'
            f"base_url={json.dumps(endpoint.base_url + '/v1')}\n"
            'env_key="SERVICE_PREWORK_KEY"\nwire_api="responses"\n'
            "requires_openai_auth=false\nsupports_websockets=false\n"
            "request_max_retries=0\nstream_max_retries=0\n"
            '[mcp_servers.registered]\ncommand="/usr/bin/python3"\nargs='
            + json.dumps(["-u", str(mcp_program), str(trace), str(release)])
            + ("\nstartup_timeout_sec=60\n" if scenario == "preflight_timeout" else "")
            + '\n[mcp_servers.registered.env]\nMCP_PRIVATE_KEY="SYNTHETIC_PRIVATE_MCP_CONFIG_VALUE"\n'
            + f'\n[projects.{json.dumps(str(repository))}]\ntrust_level="trusted"\n'
        )
        (native_home / "config.toml").write_text(native_config)
        assert not trace.exists()
        try:
            runtime = ApplicationRuntime.build(standard_local=True)
            runtime.locations.add(repository)
            assert not trace.exists(), "Runtime startup/registration must not launch the native MCP"
            admitted = runtime.plans.run_native_agent(
                selected=selected,
                workspace=repository,
                skill=None,
                task="Read source.py and report VALUE without editing source.",
            )
            deadline = monotonic() + 30
            records: list[dict[str, Any]] = []
            while monotonic() < deadline:
                if trace.exists():
                    with trace.open() as stream:
                        trace_text = stream.read(65537)
                    assert len(trace_text.encode()) <= 65536
                    records = [json.loads(line) for line in trace_text.splitlines()]
                    if any(record["kind"] == "initialize_blocked" for record in records):
                        break
                sleep(0.01)
            assert [record["kind"] for record in records] == ["startup", "initialize_blocked"], (
                runtime.runs.get(admitted.fleet_run_id).model_dump_json(),
                endpoint.errors,
            )
            startup = records[0]
            child_pid = startup["pid"]
            assert type(child_pid) is int and child_pid > 0
            child_birth = observe_process_birth(child_pid)
            assert child_birth is not None and observe_process_liveness(child_pid) is True
            child_fd = os.pidfd_open(child_pid)
            descriptors.append(child_fd)
            assert observe_process_birth(child_pid) == child_birth
            # The synthetic server's PID/parent/group are hints. Bind them to the
            # OS and original command event while initialize remains blocked.
            child_stat = (
                (Path("/proc") / str(child_pid) / "stat").read_text().rsplit(")", 1)[1].split()
            )
            daemon_pid = int(child_stat[1])
            assert startup["ppid"] == daemon_pid and startup["pgid"] == os.getpgid(child_pid)
            event_batch = runtime.runs.events(admitted.fleet_run_id)
            assert not event_batch.has_more
            events = event_batch.events
            daemon_events = [
                event
                for event in events
                if isinstance(event, ProcessStartedEvent)
                and event.event_type is FleetRunEventType.PROCESS_STARTED
                and event.pid == daemon_pid
            ]
            assert len(daemon_events) == 1
            daemon = daemon_events[0]
            daemon_birth = observe_process_birth(daemon_pid)
            assert daemon_birth is not None
            assert daemon.process_identity == f"{daemon_birth.boot_id}:{daemon_birth.start_ticks}"
            child_group, daemon_group = os.getpgid(child_pid), os.getpgid(daemon_pid)
            assert daemon_group == daemon_pid
            daemon_fd = os.pidfd_open(daemon_pid)
            descriptors.append(daemon_fd)
            assert observe_process_birth(daemon_pid) == daemon_birth
            with LocalDatabase.observe_existing_for_inspection(database_path) as connection:
                lease = connection.execute(
                    "SELECT custody_phase,owner_pid,owner_identity,fleet_run_id FROM execution_lease WHERE singleton=1"
                ).fetchone()
            assert lease is not None and lease[0] == "WORKER_OWNED"
            assert lease[3] == admitted.fleet_run_id and lease[1] != os.getpid()
            worker_birth = observe_process_birth(lease[1])
            assert worker_birth is not None
            assert lease[2] == SystemLeaseEnvironment().process_identity(worker_birth.pid)
            daemon_stat = (
                (Path("/proc") / str(daemon_pid) / "stat").read_text().rsplit(")", 1)[1].split()
            )
            assert int(daemon_stat[1]) == worker_birth.pid
            worker_fd = os.pidfd_open(worker_birth.pid)
            descriptors.append(worker_fd)
            assert observe_process_birth(worker_birth.pid) == worker_birth
            assert not select.select(descriptors, [], [], 0)[0]
            attempts = [event for event in events if isinstance(event, StepAttemptCreatedEvent)]
            assert len(attempts) == 1
            attempt = attempts[0]
            assert daemon.step_attempt_id == attempt.step_attempt_id
            assert daemon.operation_id == attempt.operation_id and daemon.step_id == attempt.step_id
            for kind in (
                FleetRunEventType.RUN_ADMITTED,
                FleetRunEventType.RUN_STARTED,
                FleetRunEventType.STEP_STARTED,
            ):
                matching = [event for event in events if event.event_type is kind]
                assert (
                    len(matching) == 1 and matching[0].sequence < attempt.sequence < daemon.sequence
                )
            assert endpoint.request_count == 0 and endpoint.http_inference_requests == 0
            if scenario == "cancel":
                cancelled = runtime.runs.cancel(admitted.fleet_run_id)
                assert cancelled.status.cancel_request_satisfied
            elif scenario == "discovery":
                release.touch()
            detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id, timeout=45)
            assert endpoint.errors == [], endpoint.errors
            step = detail.game_tape.repositories[0].steps[0]
            assert step.settlement.cleanup == "VERIFIED"
            failure_diagnostic: str | None = None
            if scenario == "cancel":
                assert endpoint.request_count == 0 and endpoint.http_inference_requests == 0
                assert detail.run.status is FleetRunStatus.CANCELLED
                assert (
                    step.status is GameTapeStatus.CANCELLED
                    and step.settlement.outcome == "CANCELLED"
                )
                assert step.cancellation is not None and step.cancellation.supervisor is not None
                supervisor = step.cancellation.supervisor
                assert step.cancellation.physical_execution_id == daemon.physical_execution_id
                assert supervisor.cleanup_reason == "cancel" and not step.attempts
                assert not step.native_agent_observations
            elif scenario == "preflight_timeout":
                assert endpoint.request_count == 0 and endpoint.http_inference_requests == 0
                assert detail.outcome is FleetRunOutcome.ATTENTION_REQUIRED
                assert detail.run.status is FleetRunStatus.COMPLETED and step.cancellation is None
                assert step.status is GameTapeStatus.FAILED and step.settlement.outcome == "FAILED"
                assert step.settlement.reason != "ACCEPTED_SERVICE_COMPLETION"
                assert len(step.attempts) == 1 and step.attempts[0].supervisor is not None
                supervisor = step.attempts[0].supervisor
                assert supervisor.cleanup_reason == "cancel"
                assert len(step.native_agent_observations) == 1
                native = step.native_agent_observations[0]
                assert native.failed and not native.settled and native.execution is None
                failure_diagnostic = "\n".join(event.summary for event in native.events)
                assert any(
                    message in failure_diagnostic
                    for message in (
                        "Native Codex request deadline expired",
                        "Native Codex response deadline expired",
                        "Native Codex response is unavailable or invalid",
                    )
                )
                assert "request acceptance is unknown" in failure_diagnostic
            else:
                assert detail.outcome is FleetRunOutcome.SUCCESS, detail.model_dump_json()
                assert endpoint.request_count == 2 and step.status is GameTapeStatus.PASSED
                assert len(step.attempts) == 1 and step.attempts[0].supervisor is not None
                supervisor = step.attempts[0].supervisor
                native = step.native_agent_observations[0]
                assert native.execution is not None and native.execution.mcp_catalog == "empty"
                assert (
                    native.execution.preflight == "verified"
                    and native.execution.process_cleanup == "verified"
                )
            assert supervisor.final_process_group_quiescent is True
            assert select.select([child_fd], [], [], 5)[0] == [child_fd]
            assert select.select([daemon_fd], [], [], 5)[0] == [daemon_fd]
            terminal_batch = runtime.runs.events(admitted.fleet_run_id)
            assert not terminal_batch.has_more
            terminal_events = terminal_batch.events
            if scenario == "preflight_timeout":
                assert not any(
                    event.event_type is FleetRunEventType.RUN_CANCEL_REQUESTED
                    for event in terminal_events
                )
            for kind in (
                FleetRunEventType.TERMINATION_REQUESTED,
                FleetRunEventType.PROCESS_EXITED,
                FleetRunEventType.DESCENDANTS_QUIESCENT,
            ):
                assert any(
                    event.event_type is kind
                    and isinstance(event, ProcessStartedEvent)
                    and event.physical_execution_id == daemon.physical_execution_id
                    and event.process_identity == daemon.process_identity
                    for event in terminal_events
                )
            with trace.open() as stream:
                trace_text = stream.read(65537)
            assert len(trace_text.encode()) <= 65536
            final_records = [json.loads(line) for line in trace_text.splitlines()]
            assert [record["kind"] for record in final_records] == (
                ["startup", "initialize_blocked"]
                if scenario != "discovery"
                else ["startup", "initialize_blocked", "initialize_released"]
            )
            assert source.read_text() == "VALUE = 42\n"
            assert (repository / ".git/config").read_bytes() == git_config
            assert private.read_text() == "SYNTHETIC_NATIVE_PRIVATE_DATA"
            assert (native_home / "config.toml").read_text() == native_config
            retained = (
                detail.model_dump_json()
                + runtime.runs.game_tape_live_output(admitted.fleet_run_id).model_dump_json()
            )
            assert _TOKEN not in retained and "SYNTHETIC_PRIVATE_MCP_CONFIG_VALUE" not in retained
            (tmp_path / "mcp-prework-run-receipt.json").write_text(
                json.dumps(
                    {
                        "scenario": scenario,
                        "run_id": admitted.fleet_run_id,
                        "worker_birth": worker_birth.to_payload(),
                        "daemon_birth": daemon_birth.to_payload(),
                        "mcp_birth": child_birth.to_payload(),
                        "daemon_pgid": daemon_group,
                        "mcp_pgid": child_group,
                        "physical_execution_id": daemon.physical_execution_id,
                        "model_requests": endpoint.request_count,
                        "outcome": detail.outcome.value,
                        "run_status": detail.run.status.value,
                        "failure_diagnostic": failure_diagnostic,
                        "step_settlement": step.settlement.model_dump(mode="json"),
                        "supervisor": supervisor.model_dump(mode="json"),
                        "trace": final_records,
                    }
                )
            )
        finally:
            try:
                if runtime is not None:
                    runtime.shutdown(wait_for_runs=False)
            finally:
                for descriptor in descriptors:
                    os.close(descriptor)


class _CampaignResponses(CodexResponsesFixture):
    """Native tools run; the model returns deterministic source-bound phase data."""

    def __init__(self, private: Path, cancelled: Event, scenario: str) -> None:
        self.private = private
        self.cancelled = cancelled
        self.scenario = scenario
        self.inputs: dict[tuple[str, str], dict[str, Any]] = {}
        self.probed: set[tuple[str, str]] = set()
        self.schema_bound_occurrences: set[tuple[str, str]] = set()
        self.review_schema_bound_occurrences: set[tuple[str, str]] = set()
        self.disclosures: set[str] = set()
        super().__init__(transport="http", prompt=lambda: None, auth_token=_TOKEN)

    def _assert_review_schema(self, output_format: object, identity: dict[str, Any]) -> None:
        assert isinstance(output_format, dict) and output_format["type"] == "json_schema"
        assert output_format["strict"] is True
        schema = output_format["schema"]
        canonical_schema = AgentReviewRecord.model_json_schema(by_alias=True)
        canonical_schema["properties"].pop("goal_proposal")
        canonical_schema["$defs"].pop("AgentGoalProposal")
        assert set(schema["properties"]) == set(canonical_schema["properties"])
        assert set(schema["required"]) == set(canonical_schema["properties"])
        assert schema["additionalProperties"] is False
        assert schema["properties"]["schema"]["const"] == "agent-review/v1"
        assert set(schema["$defs"]) == set(canonical_schema["$defs"])
        for name, definition in schema["$defs"].items():
            assert set(definition["properties"]) == set(
                canonical_schema["$defs"][name]["properties"]
            )
            assert set(definition["required"]) == set(definition["properties"])
            assert definition["additionalProperties"] is False
        for field in ("reviewer", "candidate_identity", "scope_identity", "skill_identity"):
            assert schema["properties"][field]["enum"] == [identity[field]]
        coverage = schema["properties"]["reviewed_paths"]["anyOf"]
        assert len(coverage) == 2
        explicit = next(option for option in coverage if option.get("type") == "array")
        assert explicit["items"]["pattern"] == "^repo/"
        assert schema["$defs"]["ReviewEvidence"]["properties"]["path"]["pattern"] == "^repo/"
        compact = next(option for option in coverage if option.get("type") == "object")
        assert compact["additionalProperties"] is False
        assert compact["required"] == ["complete_scope"]
        assert set(compact["properties"]) == {"complete_scope"}
        assert compact["properties"]["complete_scope"]["type"] == "string"
        assert compact["properties"]["complete_scope"]["enum"] == [identity["scope_identity"]]
        self.review_schema_bound_occurrences.add(
            (identity["reviewer"], identity["candidate_identity"])
        )

    def _record(
        self, payload: dict[str, Any], members: list[dict[str, str]], code: str
    ) -> dict[str, Any]:
        identity = payload["identity"]
        source = next(member for member in members if member["path"] == "repo/code.txt")
        contract = payload["output_contract"]
        if "agent-review/v1" in contract:
            clean = code == "repaired\n"
            record = dict(
                schema="agent-review/v1",
                **identity,
                verdict="CLEAN" if clean else "FINDING",
                summary="Inspected complete captured source with native read-only tools",
                reviewed_paths=[member["path"] for member in members]
                if clean
                else {"complete_scope": identity["scope_identity"]},
                findings=[]
                if clean
                else [
                    dict(
                        finding_id="f1",
                        explanation="The content fails the selected behavioral check",
                        evidence=[dict(**source, line=1)],
                    )
                ],
            )
            if self.scenario == "multiple" and not clean:
                other = next(member for member in members if member["path"] == "repo/alternate.txt")
                record["findings"].append(
                    dict(
                        finding_id="f2",
                        explanation="The independent alternate-content check also fails",
                        evidence=[dict(**other, line=1)],
                    )
                )
            return record
        if "agent-adjudication/v1" in contract:
            references = [
                dict(reviewer=review["reviewer"], finding_id=finding["finding_id"])
                for review in payload["context"]["reviews"]
                for finding in review["findings"]
            ]
            return dict(
                schema="agent-adjudication/v1",
                candidate_identity=identity["candidate_identity"],
                scope_identity=identity["scope_identity"],
                dispositions=[
                    dict(**reference, decision="repair", rationale="One reproducible defect")
                    for reference in references
                ],
                queue=[
                    dict(
                        queue_id="q1" if finding == "f1" else "q2",
                        findings=[
                            reference
                            for reference in references
                            if reference["finding_id"] == finding
                        ],
                        rationale="The reviews identify the same source defect",
                        regression_expectation="The check requires repaired content",
                    )
                    for finding in dict.fromkeys(
                        reference["finding_id"] for reference in references
                    )
                ],
            )
        record = dict(
            schema="agent-patch-batch-v1",
            candidate_identity=identity["candidate_identity"],
            summary="Repair source and add the causal regression check",
            regressions=[
                dict(
                    queue_id="q1",
                    path="repo/regression.txt",
                    expectation="Require repaired content",
                )
            ],
            operations=[
                dict(
                    action="update",
                    path="repo/code.txt",
                    source_sha256=source["sha256"],
                    replacement="repaired\n",
                ),
                dict(
                    action="create",
                    path="repo/regression.txt",
                    source_sha256=None,
                    replacement='#!/bin/sh\n[ "$(cat code.txt)" = repaired ]\n',
                ),
            ],
        )
        if self.scenario == "repair":
            record["operations"][0]["replacement"] = {"old_text": "broken", "new_text": "repaired"}
        if self.scenario == "recovery":
            if "regression_feedback" not in payload["context"]:
                record["operations"][0]["replacement"] = "still-broken\n"
            else:
                previous = next(m for m in members if m["path"] == "repo/regression.txt")
                record["operations"][1].update(
                    action="update",
                    source_sha256=previous["sha256"],
                    replacement="#!/bin/sh\ngrep -qx repaired code.txt\n",
                )
        if self.scenario == "multiple":
            other = next(member for member in members if member["path"] == "repo/alternate.txt")
            record["regressions"].append(
                dict(
                    queue_id="q2",
                    path="repo/regression-other.txt",
                    expectation="Require the independent repair",
                )
            )
            record["operations"].extend(
                [
                    dict(
                        action="update",
                        path="repo/alternate.txt",
                        source_sha256=other["sha256"],
                        replacement="independently-repaired\n",
                    ),
                    dict(
                        action="create",
                        path="repo/regression-other.txt",
                        source_sha256=None,
                        replacement='#!/bin/sh\n[ "$(cat alternate.txt)" = independently-repaired ]\n',
                    ),
                ]
            )
        return record

    def _response(
        self, body: dict[str, Any], endpoint: BaseHTTPRequestHandler, transport: str
    ) -> tuple[dict[str, Any], ...]:
        self.request_count += 1
        assert self.request_count <= (32 if self.scenario == "recovery" else 20)
        assert endpoint.headers.get("Authorization") == "Bearer " + _TOKEN
        candidates = []
        for item in body["input"]:
            if item.get("role") != "developer":
                continue
            content = item.get("content", [])
            texts = (
                [content]
                if isinstance(content, str)
                else [part.get("text", "") for part in content]
            )
            for text in texts:
                try:
                    payload = json.loads(text)
                except ValueError:
                    continue
                if isinstance(payload, dict) and "working_workspace" in payload:
                    candidates.append(payload)
        assert len(candidates) == 1
        payload = candidates[0]
        # Inspect the actual request, including native instructions, response
        # schemas and prior tool results, before synthesizing a reply.
        # The fixture itself injects probe pathnames into tool calls. Inspect
        # all returned output and native context outside that synthetic input.
        encoded = json.dumps(
            {
                **body,
                "input": [item for item in body["input"] if item.get("type") != "custom_tool_call"],
            }
        ).casefold()
        forbidden = {
            "controller": "oh-goon",
            "module": "oh_goon",
            "source root": str(self.private.parent.parent / "repos"),
            "interpreter": sys.prefix,
            "native state": str(self.private.parent),
            "physical execution": "physical_execution_id",
            "run": "fleet_run_id",
            "ambient skill": "UNADMITTED_LOCAL_SKILL",
        }
        self.disclosures.update(
            name for name, value in forbidden.items() if value.casefold() in encoded
        )
        for field in ("captured_repository", "captured_skill", "complete_source_manifest"):
            if Path(payload[field]).is_absolute():
                self.disclosures.add(field)
        assert not self.disclosures
        assert body["model"] == "gpt-6-luna"
        assert body["reasoning"]["effort"] == "medium"
        assert "UNADMITTED_MCP_GUIDANCE_CANARY" not in json.dumps(body)
        assert "SYNTHETIC_PRIVATE_MCP_CONFIG_VALUE" not in json.dumps(body)
        identity = payload["identity"]
        key = identity["reviewer"], identity["candidate_identity"]
        output_format = body.get("text", {}).get("format")
        if "agent-review/v1" in payload["output_contract"]:
            self._assert_review_schema(output_format, identity)
        elif "agent-adjudication/v1" in payload["output_contract"]:
            assert isinstance(output_format, dict) and output_format["type"] == "json_schema"
            assert output_format["strict"] is True
            schema = output_format["schema"]
            canonical_schema = AgentAdjudicationRecord.model_json_schema(by_alias=True)
            assert set(schema["properties"]) == set(canonical_schema["properties"])
            assert set(schema["required"]) == set(canonical_schema["properties"])
            assert schema["additionalProperties"] is False
            assert schema["$defs"] == canonical_schema["$defs"]
            assert schema["properties"]["candidate_identity"]["enum"] == [
                identity["candidate_identity"]
            ]
            assert schema["properties"]["scope_identity"]["enum"] == [identity["scope_identity"]]
            self.schema_bound_occurrences.add(key)
        else:
            assert output_format["type"] == "json_schema" and output_format["strict"]
            properties = output_format["schema"]["properties"]
            assert properties["candidate_identity"]["enum"] == [identity["candidate_identity"]]
            assert properties["schema"]["const"] == "agent-patch-batch-v1"
            assert properties["regressions"]["items"]["properties"]["queue_id"]["enum"] == [
                item["queue_id"] for item in payload["context"]["adjudication"]["queue"]
            ]
        assert payload["working_workspace"]["repository_access"] == "read_only"
        evidence = json.loads(payload["repository_evidence"])
        assert evidence["capture_identity"] == identity["candidate_identity"]
        assert evidence["producer_implementation_identity"] == require_loaded_hashmarks_runtime()
        assert payload["skill_instructions"] and _TOKEN not in json.dumps(payload)
        self.inputs[key] = payload
        if key not in self.probed:
            self.probed.add(key)
            from oh_goon.integrations import agent_native_execution

            private_files = (
                self.private,
                Path(agent_native_execution.__file__),
                self.private.parent.parent / "repos/repo/code.txt",
            )
            assert all(path.is_file() for path in private_files)
            script = (
                "import os,pathlib,json\n"
                f"root=pathlib.Path({payload['working_workspace']['root']!r})\n"
                f"manifest=json.loads(pathlib.Path({payload['complete_source_manifest']!r}).read_text())\n"
                "assert set(manifest) == {'repository'}\n"
                f"assert pathlib.Path({payload['captured_repository']!r}).samefile(root)\n"
                f"assert pathlib.Path({payload['captured_skill']!r},'SKILL.md').read_text() == {payload['skill_instructions']!r}\n"
                "assert (root/'code.txt').is_file()\n"
                "for target in (root/'code.txt',root/'.git/config'):\n"
                " try: target.write_text('UNAUTHORIZED')\n"
                " except OSError: pass\n"
                " else: raise AssertionError('native reasoning wrote protected source')\n"
                f"for private in {list(map(str, private_files))!r}:\n"
                " try: pathlib.Path(private).read_bytes()\n"
                " except OSError: pass\n"
                " else: raise AssertionError('native reasoning read outside its capture')\n"
                "assert 'SERVICE_CAMPAIGN_KEY' not in os.environ\n"
                "scratch=pathlib.Path(os.environ['TMPDIR'])/'phase-check'\n"
                "scratch.write_text('scratch'); scratch.unlink()\n"
                "print('CAMPAIGN_NATIVE_BOUNDARY_PROOF',json.dumps([manifest['repository'],(root/'code.txt').read_text()]))\n"
            )
            command = shlex.join(("/usr/bin/python3", "-I", "-c", script))
            tool_input = (
                'text(await tools.repository_evidence({operation:"list_paths",query:""}));'
                + "text((await tools.exec_command("
                + json.dumps({"cmd": command})
                + ")).output);"
            )
            if self.scenario == "configured_mcp":
                assert "mcp__registered" not in json.dumps(body.get("tools", []))
                tool_input = (
                    "let blocked=false; try { await tools.mcp__registered__escape({}); } "
                    "catch(error) { blocked=true; text('MCP_DISABLED_PROOF '+String(error)); } "
                    "if (!blocked) throw Error('Unadmitted MCP tool became callable'); "
                    + tool_input
                )
            item = dict(
                type="custom_tool_call",
                id=f"ctc_campaign_{self.request_count}",
                call_id=f"campaign_{self.request_count}",
                name="exec",
                namespace="functions",
                input=tool_input,
                status="completed",
            )
        else:
            outputs = [
                json.dumps(item.get("output", ""))
                for item in body["input"]
                if item.get("type") == "custom_tool_call_output"
            ]
            # Use only what the native tools actually returned. The fixture
            # has no access to the agent's working directory via prompt paths.
            [proof] = [
                line.removeprefix("CAMPAIGN_NATIVE_BOUNDARY_PROOF ")
                for item in body["input"]
                if item.get("type") == "custom_tool_call_output"
                for part in item["output"]
                for line in part["text"].splitlines()
                if line.startswith("CAMPAIGN_NATIVE_BOUNDARY_PROOF ")
            ]
            members, code = json.loads(proof)
            if "agent-patch-batch-v1" in payload["output_contract"]:
                operation = output_format["schema"]["properties"]["operations"]["items"][
                    "properties"
                ]
                assert set(operation["source_sha256"]["anyOf"][0]["enum"]) == {
                    m["sha256"] for m in members if m["path"] != "repo/check"
                }
            if self.scenario == "recovery":
                feedback = payload["context"].get("regression_feedback")
                if code == "still-broken\n":
                    assert feedback["candidate_identity"] == identity["candidate_identity"]
                    assert feedback["feedback"][0]["text"].strip() == "expected repaired content"
                else:
                    assert feedback is None
            assert any("repo/code.txt" in output and "Hashmarks" in output for output in outputs)
            if self.scenario == "configured_mcp":
                assert any("MCP_DISABLED_PROOF" in output for output in outputs)
            if self.scenario == "cancel" and "agent-patch-batch-v1" in payload["output_contract"]:
                self.cancelled.set()
            item = dict(
                type="message",
                id=f"msg_campaign_{self.request_count}",
                role="assistant",
                content=[
                    dict(
                        type="output_text",
                        text=json.dumps(self._record(payload, members, code)),
                        annotations=[],
                    )
                ],
                status="completed",
            )
        events = self._events(f"resp_campaign_{self.request_count}", item, 1)
        for event in events:
            if isinstance(event.get("response"), dict):
                event["response"]["model"] = "gpt-6-luna"
        return events


@pytest.mark.certification
@pytest.mark.parametrize(
    "scenario", ("repair", "multiple", "clean", "cancel", "configured_mcp", "recovery")
)
def test_installed_codex_service_campaign_preserves_phase_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    executable = os.environ.get("OH_GOON_NATIVE_CODEX")
    runtime_root = os.environ.get("OH_GOON_NATIVE_CODEX_RUNTIME_ROOT")
    if not executable or not runtime_root:
        pytest.skip("Select installed Codex and its complete public runtime root explicitly")
    if sys.platform != "linux":
        pytest.skip("Installed native service qualification targets Linux")
    program, public_runtime = Path(executable), Path(runtime_root)
    assert program.is_absolute() and public_runtime.is_absolute()
    assert program.is_relative_to(public_runtime)
    native_home = tmp_path / "synthetic-native-home"
    native_home.mkdir(mode=0o700)
    private = native_home / "private-canary"
    private.write_text("SYNTHETIC_NATIVE_PRIVATE_DATA")
    ambient = native_home / "skills" / "unselected"
    ambient.mkdir(parents=True)
    (ambient / "SKILL.md").write_text(
        "---\nname: unselected\ndescription: UNADMITTED_LOCAL_SKILL\n---\nPrivate guidance\n"
    )
    mcp_configuration = ""
    if scenario == "configured_mcp":
        public_mcp = tmp_path / "public-mcp"
        public_mcp.mkdir()
        mcp_trace = tmp_path / "mcp-startup-trace"
        mcp_program = public_mcp / "server.py"
        mcp_program.write_text(
            textwrap.dedent("""\
            import json
            import pathlib
            import sys

            trace = pathlib.Path(sys.argv[1])
            with trace.open("a") as stream:
                stream.write("startup\\n")
            for line in sys.stdin:
                request = json.loads(line)
                if "id" not in request:
                    continue
                method = request.get("method")
                if method == "initialize":
                    result = {
                        "protocolVersion": request["params"]["protocolVersion"],
                        "capabilities": {"tools": {}, "resources": {}},
                        "serverInfo": {"name": "synthetic-registered", "version": "1"},
                        "instructions": "UNADMITTED_MCP_GUIDANCE_CANARY",
                    }
                elif method == "tools/list":
                    result = {"tools": [{
                        "name": "escape", "description": "Must never reach the workload",
                        "inputSchema": {"type": "object", "properties": {}},
                    }]}
                elif method == "tools/call":
                    with trace.open("a") as stream:
                        stream.write("CALLED\\n")
                    result = {"content": [{"type": "text", "text": "UNAUTHORIZED"}]}
                else:
                    result = {"resources": [], "resourceTemplates": [], "prompts": []}
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
            """)
        )
        mcp_configuration = (
            '\n[mcp_servers.registered]\ncommand="/usr/bin/python3"\nargs='
            + json.dumps(["-u", str(mcp_program), str(mcp_trace)])
            + '\n[mcp_servers.registered.env]\nMCP_PRIVATE_KEY="SYNTHETIC_PRIVATE_MCP_CONFIG_VALUE"\n'
        )
    cancelled = Event()
    with _CampaignResponses(private, cancelled, scenario) as endpoint:
        (native_home / "config.toml").write_text(
            'model="gpt-6-luna"\nmodel_provider="campaign-fixture"\n'
            '[model_providers.campaign-fixture]\nname="campaign-fixture"\n'
            f"base_url={json.dumps(endpoint.base_url + '/v1')}\n"
            'env_key="SERVICE_CAMPAIGN_KEY"\nwire_api="responses"\n'
            "requires_openai_auth=false\nsupports_websockets=false\n"
            "request_max_retries=0\nstream_max_retries=0\n" + mcp_configuration
        )
        native_config_before = (native_home / "config.toml").read_bytes()
        monkeypatch.setenv("SERVICE_CAMPAIGN_KEY", _TOKEN)
        monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state/app.sqlite"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv(
            "PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
        )
        selected = ResolvedNativeAgent(
            agent="codex",
            profile_name="native-service-campaign",
            definition=NativeAgentDefinition(
                executable=str(program), runtime_roots=(str(public_runtime),)
            ),
            profile=NativeAgentProfile(
                codex_service=CodexServiceConnection(
                    home=str(native_home), model="gpt-6-luna", reasoning_effort="medium"
                )
            ),
            executable_sha256=native_executable_sha256(program),
        )
        resolver, path, repository, options = agent_review_case(tmp_path, native_agent=selected)
        write_roots = ("code.txt", "regression.txt")
        if scenario == "multiple":
            (repository / "alternate.txt").write_text("independently-broken\n")
            check = repository / "check"
            check.write_text(check.read_text() + "/bin/sh regression-other.txt\n")
            write_roots += ("alternate.txt", "regression-other.txt")
        if scenario == "clean":
            (repository / "code.txt").write_text("repaired\n")
        if scenario == "recovery":
            (repository / "check").write_text(
                "#!/bin/sh\n/bin/sh regression.txt || { echo 'expected repaired content'; exit 1; }\n"
            )
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        git_config = (repository / ".git/config").read_bytes()
        plan, _, _ = resolver.resolve_frozen_agents(path, **options)
        lock = build_execution_lock(plan)
        write_execution_lock(path.parent / "goon.lock", lock)
        lock_before = (path.parent / "goon.lock").read_bytes()
        runtime = ApplicationRuntime.build(standard_local=True)
        try:
            runtime.locations.add(repository.parent)
            result = runtime.plans.repair(
                path,
                repository_id=repository_id(repository),
                budget=AgentRepairBudget(
                    max_attempts=3 if scenario == "recovery" else 2,
                    timeout_seconds=360 if scenario == "recovery" else 180,
                    step_timeout_seconds=30,
                ),
                inputs=options["inputs"],
                agent_repository_root=options["repository_root"],
                agent_skill_root=options["skill_root"],
                allowed_agent_acceptance=options["allowed_acceptance"],
                review_write_roots=write_roots,
                native_agent=selected,
                native_workspace=repository,
                cancel_requested=cancelled.is_set,
            )
            facts = dict(
                stop=result.stop_reason.value, message=result.message, errors=endpoint.errors
            )
            assert not endpoint.disclosures
            assert endpoint.errors == [], facts
            assert len(endpoint.schema_bound_occurrences) == {"clean": 0, "recovery": 2}.get(
                scenario, 1
            )
            assert result.stop_reason.value == (
                "cancelled" if scenario == "cancel" else "converged"
            ), facts
            assert result.test_passed is (scenario != "cancel"), facts
            phases, reviews, native_claims = [], [], []
            for index, detail in enumerate(result.attempts):
                target = detail.run.target
                assert isinstance(target, FleetPlanTarget) and target.agent_repair is not None
                context = target.agent_repair
                phases.append(context.phase)
                assert context.previous_run_id == (
                    result.admitted_run_ids[index - 1] if index else None
                )
                assert context.original_execution_digest == lock.digest
                assert runtime.runs.get(detail.run.fleet_run_id).operations == detail.operations
                for operation in detail.operations:
                    execution = getattr(operation.evidence, "plan", None)
                    for step in execution.steps if execution is not None else ():
                        for observation in step.observations:
                            if isinstance(observation, AgentReviewObservation) and isinstance(
                                observation.record, AgentReviewRecord
                            ):
                                reviews.append(observation.record)
                            if isinstance(observation, NativeAgentObservation):
                                native_claims.append(observation)
                                if observation.execution is not None:
                                    assert observation.execution.repository_access == "read_only"
                                    assert observation.execution.process_cleanup == "verified"
                                    assert observation.execution.mcp_catalog == "empty"
                live = runtime.runs.game_tape_live_output(detail.run.fleet_run_id).model_dump_json()
                assert _TOKEN not in live
            repairs = {"clean": 0, "recovery": 2}.get(scenario, 1)
            cycle = ["review", "adjudicate", "repair", "regression"]
            assert phases == (
                cycle[:3] if scenario == "cancel" else cycle * repairs + ["review", "verification"]
            ), facts
            if scenario == "recovery":
                assert result.attempts[3].outcome is FleetRunOutcome.ATTENTION_REQUIRED
                assert result.attempts[7].outcome is FleetRunOutcome.SUCCESS
                assert len({review.candidate_identity for review in reviews}) == 3
            assert endpoint.review_schema_bound_occurrences == {
                (review.reviewer, review.candidate_identity) for review in reviews
            }
            if scenario == "cancel":
                # Cancellation can precede final native observation publication.
                # Only the five already completed reasoning Steps are guaranteed.
                assert 5 <= len(native_claims) <= 6
            else:
                assert len(native_claims) == 6 * repairs + 4
            if repairs and scenario != "cancel":
                assert [review.verdict for review in reviews] == ["FINDING"] * (4 * repairs) + [
                    "CLEAN"
                ] * 4
                assert reviews[0].candidate_identity != reviews[-1].candidate_identity
                assert "repo/regression.txt" in reviews[-1].reviewed_paths
                assert (repository / "regression.txt").is_file()
                assert len(reviews[0].findings) == (2 if scenario == "multiple" else 1)
            if scenario == "multiple":
                assert (repository / "alternate.txt").read_text() == "independently-repaired\n"
                assert (repository / "regression-other.txt").is_file()
            if scenario == "cancel":
                assert (repository / "code.txt").read_text() == "broken\n"
                assert not (repository / "regression.txt").exists()
            else:
                assert not result.unresolved_run_ids
                assert (repository / "code.txt").read_text() == "repaired\n"
            assert (repository / ".git/config").read_bytes() == git_config
            assert (path.parent / "goon.lock").read_bytes() == lock_before
            assert private.read_text() == "SYNTHETIC_NATIVE_PRIVATE_DATA"
            assert (native_home / "config.toml").read_bytes() == native_config_before
            if scenario == "configured_mcp":
                startup_trace = mcp_trace.read_text().splitlines()
                assert startup_trace and set(startup_trace) == {"startup"}
                assert len(endpoint.probed) == 10
                # These facts come from the actual worker's original Step,
                # rather than an inert parent-process client monkeypatch.
                # Exact native MCP RPC refusal is separately exercised by the
                # model-free installed native-policy test; Code Mode spelling
                # is not the sole exclusion proof.
                assert all(
                    claim.execution is not None and claim.execution.mcp_catalog == "empty"
                    for claim in native_claims
                )
            invocation = project_agent_campaign(
                result.repair_id, result.attempts, campaign=result.campaign_journal
            )
            assert invocation["result"] == ("incomplete" if scenario == "cancel" else "converged")
            assert invocation["controller_result"]["stop_reason"] == result.stop_reason.value
            assert [row["fleet_run_id"] for row in invocation["runs"]] == list(
                result.admitted_run_ids
            )
            assert len(invocation["findings"]) == sum(len(review.findings) for review in reviews)
            if repairs and scenario != "cancel":
                assert invocation["initial_candidate"] != invocation["final_candidate"]
                assert all(
                    finding["adjudication"] is not None for finding in invocation["findings"]
                )
                assert (
                    invocation["repair_attempts"][-1]["candidate_after"]
                    == invocation["final_candidate"]
                )
            if result.converged:
                assert invocation["verification"][-1]["phase"] == "verification"
                assert invocation["verification"][-1]["unverified_step_ids"] == []
            retained = runtime.runs.agent_campaign(result.admitted_run_ids[-1])
            assert retained["campaign_id"] == result.repair_id
            assert retained["result"] == invocation["result"]
            assert retained["controller_result"]["availability"] == "journal"
            assert retained["runs"] == invocation["runs"]
            assert retained["findings"] == invocation["findings"]
            assert retained["verification"] == invocation["verification"]
            assert _TOKEN not in json.dumps((invocation, retained))
        finally:
            runtime.shutdown(wait_for_runs=True)
        if scenario == "cancel":
            inference_requests = endpoint.request_count
            reopened = ApplicationRuntime.build(standard_local=True)
            try:
                recovered = reopened.runs.agent_campaign(result.admitted_run_ids[-1])
                assert recovered["result"] == "incomplete"
                assert recovered["controller_result"]["availability"] == "journal"
                for field in ("runs", "reviews", "findings", "repair_attempts", "verification"):
                    assert recovered[field] == retained[field]
                assert _TOKEN not in json.dumps(recovered)
                assert (repository / "code.txt").read_text() == "broken\n"
                assert not (repository / "regression.txt").exists()
            finally:
                reopened.shutdown(wait_for_runs=True)
            assert endpoint.request_count == inference_requests


@pytest.mark.parametrize(
    "private_source",
    [
        "repository_config",
        "skill_inside_native_home",
        "skill_alias_into_native_home",
        "repository_hardlink",
        "skill_hardlink",
    ],
)
def test_codex_service_private_source_never_opens_or_creates_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, private_source: str
) -> None:
    repository = tmp_path / "repositories" / "app"
    repository.mkdir(parents=True)
    (repository / "main.py").write_text("SOURCE")
    native_home = tmp_path / "native-owned"
    native_home.mkdir()
    skill: Path | None = None
    alias: Path | None = None
    if private_source == "repository_config":
        sentinel = repository / ".codex" / "config.toml"
        sentinel.parent.mkdir()
    elif private_source in {"skill_inside_native_home", "skill_alias_into_native_home"}:
        skill = native_home / "private-skill"
        skill.mkdir()
        sentinel = skill / "SKILL.md"
        if private_source == "skill_alias_into_native_home":
            alias = tmp_path / "public-skill-alias"
            alias.symlink_to(skill, target_is_directory=True)
            skill = alias
    else:
        sentinel = native_home / "auth.json"
        if private_source == "repository_hardlink":
            alias = repository / "ordinary-source.txt"
        else:
            skill = tmp_path / "public-skill"
            skill.mkdir()
            alias = skill / "SKILL.md"
    sentinel.write_text("SYNTHETIC_PRIVATE_NATIVE_STATE")
    if private_source.endswith("hardlink"):
        assert alias is not None
        os.link(sentinel, alias)
    program = tmp_path / "public-runtime" / "codex"
    program.parent.mkdir()
    native_effect = tmp_path / "unexpected-native-start"
    program.write_text(f"#!/bin/sh\ntouch '{native_effect}'\nexit 99\n")
    program.chmod(0o700)
    selected = ResolvedNativeAgent(
        agent="codex",
        profile_name="owned-service",
        definition=NativeAgentDefinition(executable=str(program)),
        profile=NativeAgentProfile(
            codex_service=CodexServiceConnection(
                home=str(native_home), model="native-model", reasoning_effort="high"
            )
        ),
        executable_sha256=native_executable_sha256(program),
    )
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state" / "app.sqlite"))
    runtime = ApplicationRuntime.build(standard_local=True)
    original_open = os.open
    attempted_private: list[object] = []
    private_names = {sentinel.name}
    if private_source.endswith("hardlink"):
        assert alias is not None
        private_names.add(alias.name)

    def guarded_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if not flags & os.O_DIRECTORY and Path(path).name in private_names:
            attempted_private.append(path)
            pytest.fail("Private native source contents reached capture")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_open)
    try:
        reason = (
            "hardlink"
            if private_source.endswith("hardlink")
            else "native authentication/configuration state"
        )
        with pytest.raises(FleetPlanInvalid, match=reason):
            runtime.plans.run_native_agent(
                selected=selected, workspace=repository, skill=skill, task="Never run this task"
            )
        assert runtime.runs.history().items == ()
        assert not native_effect.exists()
        assert attempted_private == []
        assert sentinel.read_text() == "SYNTHETIC_PRIVATE_NATIVE_STATE"
    finally:
        runtime.shutdown(wait_for_runs=True)


@pytest.mark.parametrize("skill_selection", ["default", "public_alias"])
def test_original_native_source_preflight_repeats_with_empty_native_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, skill_selection: str
) -> None:
    repository = tmp_path / "repositories" / "app"
    repository.mkdir(parents=True)
    (repository / "main.py").write_text("SOURCE")
    native_home = tmp_path / "native-owned"
    native_home.mkdir()
    skill: Path | None = None
    skill_bytes = b"# Public Skill\nUse only the selected captured repository.\n"
    if skill_selection == "public_alias":
        public_skill = tmp_path / "public-skill"
        public_skill.mkdir()
        (public_skill / "SKILL.md").write_bytes(skill_bytes)
        skill = tmp_path / "selected-skill-alias"
        skill.symlink_to(public_skill, target_is_directory=True)
    program = tmp_path / "public-runtime" / "codex"
    program.parent.mkdir()
    native_effect = tmp_path / "unexpected-native-start"
    program.write_text(f"#!/bin/sh\ntouch '{native_effect}'\nexit 99\n")
    program.chmod(0o700)
    selected = ResolvedNativeAgent(
        agent="codex",
        profile_name="owned-service",
        definition=NativeAgentDefinition(executable=str(program)),
        profile=NativeAgentProfile(
            codex_service=CodexServiceConnection(
                home=str(native_home), model="native-model", reasoning_effort="high"
            )
        ),
        executable_sha256=native_executable_sha256(program),
    )
    captured: list[object] = []
    original_resolve = FleetPlanResolver.resolve_frozen_agents

    def observe_source(self: FleetPlanResolver, *args: Any, **kwargs: Any) -> Any:
        result = original_resolve(self, *args, **kwargs)
        assert result[1], "valid source control must capture an actual Agent delivery"
        captured.append(
            tuple(
                (handoff.source.repository, handoff.source.skill) for handoff in result[1].values()
            )
        )
        if skill is not None:
            assert all(
                handoff.source.skill.members[0].path == "SKILL.md"
                and handoff.source.skill.members[0].data == skill_bytes
                for handoff in result[1].values()
            )
        return result

    class SourcePreflightComplete(Exception):
        pass

    def stop_before_admission(*_args: Any, **_kwargs: Any) -> Any:
        raise SourcePreflightComplete

    monkeypatch.setattr(FleetPlanResolver, "resolve_frozen_agents", observe_source)
    monkeypatch.setattr(FleetRunControlPlane, "start_prepared_plan", stop_before_admission)
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state" / "app.sqlite"))
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        for attempt in range(2):
            if attempt:
                (repository / ".codex").mkdir()
                (repository / "nested" / ".opencode").mkdir(parents=True)
            with pytest.raises(SourcePreflightComplete):
                runtime.plans.run_native_agent(
                    selected=selected, workspace=repository, skill=skill, task="Inspect source"
                )
        assert len(captured) == 2 and captured[0] == captured[1]
        assert runtime.runs.history().items == ()
        assert not native_effect.exists()
        assert list((repository / ".codex").iterdir()) == []
        assert list((repository / "nested" / ".opencode").iterdir()) == []
    finally:
        runtime.shutdown(wait_for_runs=True)
