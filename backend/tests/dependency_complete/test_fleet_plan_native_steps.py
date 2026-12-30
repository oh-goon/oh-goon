from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, NoReturn, cast

import httpx2
import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentModel,
    AgentProvider,
    AgentProvidersConfig,
    CodexServiceConnection,
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.agent_review import AgentAdjudicationRecord, review_scope
from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
from oh_goon.core.models.execution_identity import ExecutionIdentity
from oh_goon.core.models.fleet_observation import (
    AgentHarnessObservation,
    AgentReviewObservation,
    NativeAgentObservation,
    NativeServiceExecutionEvidence,
)
from oh_goon.core.models.fleet_plan import (
    PLAN_CONTRACT_RETURN_CODE,
    AgentResultRole,
    ResolvedAgentStep,
    ResolvedCommandStep,
)
from oh_goon.core.models.fleet_plan_evidence import FailedPlanStepExecution, PlanOutputEvidence
from oh_goon.core.models.fleet_plan_execution_policy import VerificationExecutionPolicy
from oh_goon.core.models.runtime_supervision import RuntimeSupervisionPolicy
from oh_goon.engine.command import CommandResult, CommandSupervisorReceipt, CommandTimeoutExpired
from oh_goon.engine.command_supervision import CommandRuntimeSupervision
from oh_goon.engine.git import GitService
from oh_goon.integrations._fleet_plan_step_evidence import (
    attempt_evidence,
    cancellation_evidence,
    step_evidence,
)
from oh_goon.integrations._fleet_plan_step_outcome import (
    StepOutcome,
    from_command,
    settle_step_execution,
    timeout_outcome,
)
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation
from oh_goon.integrations.fleet_plan_native_steps import (
    prepare_native_step_input,
    require_native_agent_compatibility,
)
from oh_goon.integrations.fleet_plan_process_isolation import native_profile_command_runner
from oh_goon.integrations.fleet_plan_step_execution import StepRuntime, execute_direct_step
from oh_goon.integrations.fleet_plan_step_publication import publish_direct_attempt_outputs
from oh_goon.runtime.goon_templates import GoonTemplateStore
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_plan_step_resolution import resolve_delivered_agent_step

ROOT = Path(__file__).resolve().parents[3]

_STUB = r"""#!/usr/bin/python3
import json, os, pathlib, signal, sys, urllib.request, time
mode = sys.argv[sys.argv.index('--fixture-mode') + 1]
prompt = json.loads(sys.stdin.read())
assert prompt['task'] == 'Inspect the captured source'
assert 'Hashmarks' in prompt['repository_evidence']
assert pathlib.Path(prompt['complete_source_manifest']).is_file()
assert pathlib.Path(prompt['captured_skill'], 'SKILL.md').read_text().startswith('# Native fixture')
working = prompt['working_workspace']
assert pathlib.Path(working['root']) == pathlib.Path.cwd()
assert working['root'] != prompt['captured_repository']
assert working['repository_access'] == ('read_only' if mode in {'review', 'wrong-review', 'recover'} else 'write')
if mode == "isolation":
    assert working["root"] == "/workspace"
    assert not pathlib.Path("CONTROLLER_PATH").exists()
    assert not pathlib.Path("SIBLING_PATH").exists()
    assert not pathlib.Path(".hashmarks/host-state").exists()
    assert pathlib.Path("ignored.bin").read_bytes() == b""
    assert "private-host-value" not in json.dumps(prompt)
    assert "HOST_PREFIX" not in json.dumps(prompt)
    assert "PRIVATE_NATIVE_KEY" not in os.environ
if mode == 'helper-shadowing':
    import shlex, subprocess, tempfile
    evidence = subprocess.run(shlex.split(prompt['repository_tools']['list']), capture_output=True, text=True, check=True)
    assert json.loads(evidence.stdout)['producer'] == 'Hashmarks'
    assert 'repo/main.py' in json.loads(evidence.stdout)['paths']
    with tempfile.TemporaryDirectory() as scratch:
        query = pathlib.Path(scratch, 'diagnostic.json')
        query.write_text(json.dumps({'bundles': [{
            'bundle_id': 'native-diagnostic', 'producer': {'kind': 'fixture'},
            'anchors': [{'anchor_id': 'frame', 'path': 'main.py', 'line': 2}],
        }], 'include_relationships': False}))
        command = prompt['repository_tools']['correlate_evidence'].replace('<private-query-file>', shlex.quote(str(query)))
        result = subprocess.run(shlex.split(command), capture_output=True, text=True, check=True)
        query.write_text(json.dumps({'targets': ['main.py::answer']}))
        navigation_command = prompt['repository_tools']['navigation_profile'].replace('<private-query-file>', shlex.quote(str(query)))
        navigation_result = subprocess.run(shlex.split(navigation_command), capture_output=True, text=True, check=True)
        navigation_packet = json.loads(navigation_result.stdout)
        assert navigation_packet['capture_identity'] == prompt['identity']['candidate_identity']
        assert navigation_packet['navigation_profile']['targets'][0]['target'] == 'main.py::answer'
        assert navigation_packet['navigation_profile']['negative_evidence_admissible'] is False
        assert navigation_packet['navigation_profile']['execution_effect'] == 'none'
    packet = json.loads(result.stdout)
    assert packet['capture_identity'] == prompt['identity']['candidate_identity']
    correlation = packet['correlation']
    frame = correlation['bundles'][0]['anchors'][0]
    assert frame['resolution']['symbol']['name'] == 'answer'
    assert frame['source_equivalence']['state'] == 'unknown'
    assert correlation['causation'] == 'not-inferred'
    assert correlation['execution_effect'] == 'none'
configuration = json.loads(pathlib.Path(os.environ['OPENCODE_CONFIG_DIR'], 'opencode.json').read_text())
provider = configuration['providers']['oh-goon']
base = provider['settings']['baseURL']
model = provider['models']['approved']['modelID']
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
request = urllib.request.Request(base + '/chat/completions', data=json.dumps({
    'model': model, 'messages': [{'role': 'user', 'content': 'Native turn'}], 'stream': True,
}).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer oh-goon-local'})
with opener.open(request) as response: reply = response.read()
assert reply
if mode == "recover" and b"interrupt" in reply:
    os.kill(os.getpid(),signal.SIGTERM)
if mode == "recover" and b"stall-now" in reply:
    for _ in range(8):
        print(json.dumps({"type":"retry"}), flush=True)
    signal.pause()
if mode == 'timeout': signal.pause()
if mode == 'failure':
    print('native error, not JSON', flush=True)
    sys.exit(7)
if mode == 'malformed':
    print('not native protocol', flush=True)
    sys.exit(0)
if mode in ('review','recover'):
    identity = prompt['identity']
    manifest = json.loads(pathlib.Path(prompt['complete_source_manifest']).read_text())
    final = json.dumps(dict(schema='oh-goon.agent-review/v1', **identity, verdict='CLEAN',
        summary='Reviewed captured source', reviewed_paths=[m['path'] for m in manifest['repository']], findings=[]))
elif mode == 'wrong-review':
    final = 'CLEAN'
else:
    pathlib.Path(working['root'], 'native-write.txt').write_text('owned edit')
    final = 'Native work reported'
    if mode == 'secret-summary': final += ' private-host-value ' + 'x' * 7000
print(json.dumps({'type': 'step_start'}))
if mode == 'retry-loop':
    for _ in range(8):
        print(json.dumps({'type': 'retry', 'attempt': 1}), flush=True)
    signal.pause()
if mode == 'long':
    for index in range(6000):
        print(json.dumps({'type': 'tool_use', 'part': {'id': str(index), 'state': {'status': 'completed'}, 'raw_tool_payload': 'x' * 256}}))
print(json.dumps({'type': 'text', 'part': {'text': final, 'time': {} if mode == 'incomplete' else {'end': 1}}}))
if mode != 'incomplete': print(json.dumps({'type': 'step_finish'}))
if mode == 'bad-utf8':
    sys.stdout.flush()
    time.sleep(0.2)
    os.write(1, b'\xff')
"""

_PI_TYPED_STUB = """#!/usr/bin/python3
import json, os, sys, urllib.request
from pathlib import Path

def emit(record):
    print(json.dumps(record), flush=True)

def respond(command, **data):
    request = json.loads(sys.stdin.readline())
    assert request['type'] == command
    emit({'type': 'response', 'id': request['id'], 'command': command, 'success': True, 'data': data})
    return request

state = {'sessionId': 'pi-typed-fixture', 'sessionFile': None}
respond('get_state', **state)
respond('get_entries', entries=[], leafId=None)
prompt = json.loads(respond('prompt', disposition='started')['message'])
assert 'Hashmarks' in prompt['repository_evidence']
assert prompt['working_workspace']['repository_access'] == 'read_only'
provider = json.loads(Path(os.environ['PI_CODING_AGENT_DIR'], 'models.json').read_text())['providers']['oh-goon']
request = urllib.request.Request(provider['baseUrl'] + '/chat/completions', data=json.dumps({
    'model': provider['models'][0]['id'], 'messages': [{'role': 'user', 'content': 'Review fixture'}],
    'stream': True,
}).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer oh-goon-local'})
with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request) as response:
    assert response.read()
reply = json.dumps(prompt['context']['fixture_reply'])
emit({'type': 'agent_start'})
emit({'type': 'message_end', 'message': {'role': 'assistant', 'content': reply, 'stopReason': 'stop'}})
emit({'type': 'agent_end'})
emit({'type': 'agent_settled', 'aborted': False})
respond('get_state', **state)
assert sys.stdin.read() == ''
"""


_CATALOG_REVIEW = r"""#!/usr/bin/node
const assert = require("node:assert/strict");
const fs = require("node:fs");
const emit = event => console.log(JSON.stringify(event));
if (process.argv.includes("--version")) {
  console.log("1.4.0");
  process.exit(0);
}
assert.equal(process.cwd(), "/workspace");
assert.deepEqual(fs.readdirSync("."), []);
assert.equal(process.env.PRIVATE_NATIVE_KEY, undefined);
assert.equal(process.env.HOME, "/home/fleet");
assert.equal(process.argv[process.argv.indexOf("--model") + 1], "opencode/fixture-free");
assert.ok(process.argv.includes("--no-tools"));
const input = fs.readFileSync(0, "utf8");
const prompt = JSON.parse(input.slice(input.indexOf("\n") + 1));
assert.equal(prompt.task, "Inspect the captured source");
assert.ok(prompt.repository_evidence.includes("Hashmarks"));
assert.ok(prompt.skill.find(m => m.path === "skill/SKILL.md").content.includes("Native fixture"));
assert.ok(prompt.repository.find(m => m.path === "repo/main.py").content.includes("return 42"));
const result = {schema: "oh-goon.agent-review/v1", ...prompt.identity, verdict: "CLEAN",
  summary: "Reviewed captured source", reviewed_paths: prompt.repository.map(m => m.path), findings: []};
emit({type: "agent_start"});
if (prompt.repository.some(m => m.path === "repo/tool.txt")) emit({type: "tool_execution_start"});
emit({type: "message_end", message: {role: "assistant", content: JSON.stringify(result), stopReason: "stop"}});
emit({type: "agent_end"});
emit({type: "agent_settled", aborted: false});
"""


def _case(
    tmp_path: Path,
    *,
    mode: str = "report",
    catalog: bool = False,
    sandboxed: bool = True,
    repository_files: dict[str, str] | None = None,
    skill_instructions: str = "# Native fixture\nInspect complete captured source.\n",
    # Cold Hashmarks evidence sync plus namespace setup can exceed a
    # tight budget on loaded hosts; deadline-specific cases override.
    timeout_seconds: float = 60.0,
    pi_role: Literal["adjudication", "proposal"] | None = None,
) -> tuple[Path, FrozenAgentStepHandoff, ResolvedAgentStep, StepRuntime]:
    repository = tmp_path / "repos/team/project"
    repository.mkdir(parents=True)
    (repository / "main.py").write_text("def answer():\n    return 42\n")
    for relative, content in (repository_files or {}).items():
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    if mode == "helper-shadowing":
        shadow = repository / "oh_goon"
        shadow.mkdir()
        (shadow / "__init__.py").write_text(
            "from pathlib import Path\n"
            "Path('untrusted-helper-ran.txt').write_text('repository import executed')\n"
            "raise SystemExit(77)\n"
        )
    skill = tmp_path / "skills/team/inspect"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(skill_instructions)
    package = tmp_path / "goons/agents/native"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# agents/native\n")
    read_only = pi_role is not None or mode in {"review", "wrong-review", "recover"}
    (package / "goon.yml").write_text(
        """inputs:
  repo: {type: repository_reference}
  skill: {type: skill_reference}
  acceptance: {type: acceptance_profile}
steps:
- uses: agent
  harness: native
  task: Inspect the captured source
  requested_effects:
    repository_access: """
        + ("read_only" if read_only else "write")
        + """
    recipients: """
        + ("[opencode]" if catalog else "[company]")
        + "\n"
    )
    plan = tmp_path / "plan.yml"
    plan.write_text("inputs: [repo, skill, acceptance]\ngoons: [agents/native]\n")
    resolver = FleetPlanResolver(goon_templates=GoonTemplateStore(tmp_path / "goons"))
    _, source = resolver.input_definitions_with_source(plan)
    handoff = resolver.prepare_agent_step_handoff(
        plan,
        inputs={
            "repo": "local:team/project",
            "skill": "local:team/inspect",
            "acceptance": "review",
        },
        repository_root=tmp_path / "repos",
        skill_root=tmp_path / "skills",
        allowed_acceptance=("review",),
        expected_source_sha256=source,
    )
    executable = tmp_path / "native-fixture"
    executable.write_text(
        _CATALOG_REVIEW
        if catalog
        else _PI_TYPED_STUB
        if pi_role is not None
        else _STUB.replace("CONTROLLER_PATH", str(Path(__file__).parents[2] / "src/oh_goon"))
        .replace("SIBLING_PATH", str(tmp_path / "sibling"))
        .replace("HOST_PREFIX", str(tmp_path))
    )
    executable.chmod(0o755)
    connection = AgentConnection.select(
        AgentProvidersConfig(
            default_model="approved",
            providers={
                "company": AgentProvider(
                    api="openai-chat-completions",
                    base_url="https://approved.test/v1",
                    api_key_env="PRIVATE_NATIVE_KEY",
                )
            },
            models={"approved": AgentModel(provider="company", model="approved/model")},
        )
    )
    backend = None
    if sandboxed:
        binary = shutil.which("bwrap")
        if binary is None:
            pytest.skip("native Bubblewrap is unavailable")
        backend = BubblewrapProcessIsolation(binary)
    selected = ResolvedNativeAgent(
        agent="pi" if catalog or pi_role is not None else "opencode",
        profile_name="test",
        definition=NativeAgentDefinition(
            executable=str(executable),
            arguments=() if catalog or pi_role is not None else ("--fixture-mode", mode),
        ),
        profile=(
            NativeAgentProfile(
                backend="bubblewrap",
                allowed_agents=("pi",),
                native_model="opencode/fixture-free",
                timeout_seconds=timeout_seconds,
            )
            if catalog
            else NativeAgentProfile(
                backend="bubblewrap",
                allowed_agents=("pi",),
                inference_profile=connection.profile,
                pi_rpc=True,
                timeout_seconds=timeout_seconds,
            )
            if pi_role is not None
            else NativeAgentProfile(
                backend="bubblewrap" if sandboxed else "local", timeout_seconds=timeout_seconds
            )
        ),
        executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
        connection=None if catalog else connection,
        backend_configuration_id=backend.configuration_identity() if backend is not None else None,
    )
    if catalog:
        from oh_goon.runtime.agent_providers import resolve_native_agent

        # Use the same selection as the worker even when Node is installed
        # only in a toolchain directory on PATH.
        node = shutil.which("node")
        assert node, "Pi's native process proof requires Node on PATH"
        toolchain = tmp_path / "toolchain"
        toolchain.mkdir()
        (toolchain / "node").symlink_to(Path(node).resolve())
        selected = replace(
            resolve_native_agent(
                AgentProvidersConfig(
                    native_agents={"pi": selected.definition},
                    native_profiles={"test": selected.profile},
                ),
                "pi",
                "test",
                workspace=repository,
                environment={"HOME": str(tmp_path / "operator"), "PATH": str(toolchain)},
            ),
            backend_configuration_id=selected.backend_configuration_id,
        )
        assert selected.cli_state is not None and selected.cli_state.node_runtime is not None
        assert selected.cli_state.node_runtime[0] == str(Path(node).resolve())
    role: AgentResultRole = pi_role or ("review" if read_only else "report")
    step = resolve_delivered_agent_step(handoff, native_agent=selected, role=role)
    packet = handoff.encode_prework_delivery()
    runtime = StepRuntime(
        git=GitService(),
        extensions=None,
        tools=None,
        cancel_requested=None,
        agent_delivery_for=lambda step_id, identity: packet,
        execution_policy=VerificationExecutionPolicy(),
        execution_identity=ExecutionIdentity(digest="sha256:" + "b" * 64),
        native_profile=selected,
        standard_process_isolation=backend,
        workspace_pin=RepositoryWorkspaceAuthority.pin_repository_subject,
    )
    return repository, handoff, step, runtime


@pytest.fixture
def model_transport(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    requests: list[dict[str, Any]] = []
    original = httpx2.AsyncClient

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"done":true}\n\n'

    def provider(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == "Bearer private-host-value"
        requests.append(json.loads(request.content))
        return httpx2.Response(200, stream=Stream())

    def client(**options: Any) -> httpx2.AsyncClient:
        return original(**options, transport=httpx2.MockTransport(provider))

    monkeypatch.setenv("PRIVATE_NATIVE_KEY", "private-host-value")
    monkeypatch.setattr(httpx2, "AsyncClient", client)
    return requests


@pytest.mark.process
def test_native_step_real_child_receives_frozen_context_and_uses_the_managed_broker(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, handoff, step, runtime = _case(tmp_path, timeout_seconds=120.0)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == 0, outcome.stderr
    assert outcome.stdout == "Native work reported"
    assert (repository / "native-write.txt").read_text() == "owned edit"
    assert outcome.physical_execution_id is not None and outcome.runtime_authority is not None
    assert outcome.standard_isolation is not None
    assert outcome.standard_isolation.broker_socket_mounted

    observation = next(
        item for item in outcome.observations if isinstance(item, NativeAgentObservation)
    )
    assert observation.source_identity == handoff.source.capture_identity
    assert observation.occurrence == step.step_id and observation.settled
    assert observation.authority == "UNTRUSTED_HARNESS_CLAIM"
    assert "Hashmarks initial repository evidence" in outcome.stderr
    assert len(model_transport) == 1
    assert "Hashmarks" in model_transport[0]["messages"][0]["content"]
    assert "private-host-value" not in outcome.stdout + outcome.stderr


@pytest.mark.process
def test_native_helpers_ignore_repository_controlled_python_package(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, _handoff, step, runtime = _case(
        tmp_path, mode="helper-shadowing", timeout_seconds=120.0
    )
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert not (repository / "untrusted-helper-ran.txt").exists()
    assert outcome.returncode == 0, outcome.stderr
    assert outcome.stdout == "Native work reported"
    assert (repository / "native-write.txt").read_text() == "owned edit"
    assert len(model_transport) == 1


@pytest.mark.process
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("failure", 7),
        ("malformed", PLAN_CONTRACT_RETURN_CODE),
        ("incomplete", PLAN_CONTRACT_RETURN_CODE),
    ],
)
def test_native_process_failure_and_unsettled_or_invalid_claims_cannot_report_success(
    tmp_path: Path, model_transport: list[dict[str, Any]], mode: str, expected: int
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode=mode, timeout_seconds=120.0)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == expected, outcome.stderr
    assert outcome.supervisor is not None and outcome.supervisor.final_process_group_quiescent
    assert outcome.runtime_authority is not None
    assert outcome.argv[0] == outcome.runtime_authority.executable_path


@pytest.mark.process
def test_native_relay_decode_failure_refuses_a_preceding_completed_claim(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode="bad-utf8")
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert len(model_transport) == 1
    assert outcome.returncode != 0
    assert outcome.stdout != "Native work reported"
    assert "UnicodeDecodeError" in outcome.stderr
    assert outcome.physical_execution_id is not None
    assert outcome.supervisor is not None and outcome.supervisor.final_process_group_quiescent
    assert all(
        observation.failed
        for observation in outcome.observations
        if isinstance(observation, NativeAgentObservation)
    )


@pytest.mark.process
def test_long_native_protocol_stream_keeps_bounded_claims_and_original_final_acceptance(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode="long")
    streamed_bytes = 0

    def observe(step_id: str, attempt: int, stream: str, text: str) -> None:
        nonlocal streamed_bytes
        if stream == "stdout":
            streamed_bytes += len(text.encode())

    outcome = execute_direct_step(repository, step, runtime, step_order=1, output_observer=observe)
    assert outcome.returncode == 0, outcome.stderr
    assert streamed_bytes > 1024 * 1024
    assert outcome.stdout == "Native work reported" and outcome.stdout_evidence is None
    assert outcome.standard_isolation is not None
    observation = next(
        item for item in outcome.observations if isinstance(item, NativeAgentObservation)
    )
    assert observation.native_event_count == 6003
    assert len(observation.events) == 128
    assert observation.omitted_observations == 5875
    assert observation.settled and not observation.failed
    assert "raw_tool_payload" not in observation.model_dump_json()
    assert len(model_transport) == 1


@pytest.mark.process
def test_native_retry_loop_stops_fast_instead_of_waiting_out_the_deadline(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    """A provider retry storm (e.g. ECONNRESET mid-stream) stops in seconds.

    The stub emits eight consecutive retry events and then hangs. The
    Step owner must stop the attempt on the retry streak, settle the
    process group, and report the retry-loop failure kind instead of
    burning the whole Step deadline waiting for a completed turn.
    """
    import time as _time

    repository, _, step, runtime = _case(tmp_path, mode="retry-loop", timeout_seconds=120.0)
    started = _time.monotonic()
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert _time.monotonic() - started < 60.0, outcome.stderr
    assert outcome.returncode == PLAN_CONTRACT_RETURN_CODE, outcome.stderr
    assert outcome.failure_kind == "native_retry_loop", outcome.stderr
    assert "retry loop" in outcome.stderr
    assert outcome.supervisor is not None and outcome.supervisor.final_process_group_quiescent


@pytest.mark.process
@pytest.mark.parametrize("mode", ["review", "wrong-review"])
def test_native_read_only_phase_reuses_the_original_typed_acceptor(
    tmp_path: Path, model_transport: list[dict[str, Any]], mode: str
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode=mode, sandboxed=True)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.standard_isolation is not None
    assert outcome.standard_isolation.workspace_read_only
    assert outcome.standard_isolation.broker_socket_mounted
    if mode == "review":
        assert outcome.returncode == 0, outcome.stderr
        assert json.loads(outcome.stdout)["verdict"] == "CLEAN"
        assert any(item.kind == "agent_review" for item in outcome.observations)
    else:
        assert outcome.returncode != 0
    assert not (repository / "native-write.txt").exists()


@pytest.mark.process
@pytest.mark.parametrize("tool_activity", [False, True])
def test_native_catalog_uses_only_captured_stdin_and_requires_a_tool_free_review(
    tmp_path: Path,
    model_transport: list[dict[str, Any]],
    tool_activity: bool,
) -> None:
    repository, _, step, runtime = _case(
        tmp_path,
        mode="review",
        catalog=True,
        repository_files={"tool.txt": "fixture"} if tool_activity else None,
        timeout_seconds=30,
    )
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert model_transport == []
    isolation = outcome.standard_isolation
    assert isolation is not None and not isolation.broker_socket_mounted
    assert isolation.host_and_external_ip_networking == "host_unrestricted"
    assert isolation.workspace_read_only and not isolation.scoped_write_roots
    assert outcome.supervisor is not None and outcome.supervisor.final_process_group_quiescent
    reviews = [item for item in outcome.observations if isinstance(item, AgentReviewObservation)]
    if tool_activity:
        assert outcome.returncode != 0 and not reviews
        assert not outcome.stdout and "Reviewed captured source" not in outcome.stderr
        assert any(
            "NATIVE_PROTOCOL_SUBMISSION_REJECTED" in event.summary
            for item in outcome.observations
            if isinstance(item, NativeAgentObservation)
            for event in item.events
        )
    else:
        assert outcome.returncode == 0, outcome.stderr
        assert len(reviews) == 1 and json.loads(outcome.stdout)["verdict"] == "CLEAN"


@pytest.mark.process
@pytest.mark.parametrize("role", ["adjudication", "proposal"])
@pytest.mark.parametrize("accepted", [True, False], ids=["valid", "invalid"])
def test_pi_rpc_settlement_alone_cannot_accept_a_typed_phase_result(
    tmp_path: Path,
    model_transport: list[dict[str, Any]],
    role: Literal["adjudication", "proposal"],
    accepted: bool,
) -> None:
    repository, handoff, step, runtime = _case(tmp_path, pi_role=role, timeout_seconds=30)
    candidate = handoff.source.repository.content_identity
    member = next(item for item in handoff.source.repository.members if item.path == "main.py")
    source = "repo/main.py"
    context: dict[str, Any] = {"candidate_identity": candidate}
    if role == "adjudication":
        scope = review_scope(handoff)
        finding = {"reviewer": "original-review", "finding_id": "f1"}
        context["reviews"] = [
            {
                "schema": "oh-goon.agent-review/v1",
                "reviewer": finding["reviewer"],
                "candidate_identity": candidate,
                "scope_identity": scope,
                "skill_identity": handoff.source.skill.content_identity,
                "verdict": "FINDING",
                "summary": "Captured defect",
                "reviewed_paths": [source],
                "findings": [
                    {
                        "finding_id": finding["finding_id"],
                        "explanation": "Incorrect answer",
                        "evidence": [{"path": source, "sha256": member.sha256, "line": 2}],
                    }
                ],
            }
        ]
        reply = {
            "schema": "oh-goon.agent-adjudication/v1",
            "candidate_identity": candidate,
            "scope_identity": scope,
            "dispositions": [{**finding, "decision": "repair", "rationale": "Scoped repair"}],
            "queue": [
                {
                    "queue_id": "q1",
                    "findings": [finding if accepted else {**finding, "finding_id": "different"}],
                    "rationale": "Scoped repair",
                    "regression_expectation": "Check the answer",
                }
            ],
        }
    else:
        context["adjudication"] = {"queue": [{"queue_id": "q1"}]}
        reply = {
            "schema": "agent-patch-batch-v1",
            "candidate_identity": candidate,
            "summary": "Repair the admitted finding",
            "operations": [
                {
                    "action": "update",
                    "path": source,
                    "source_sha256": member.sha256 if accepted else "f" * 64,
                    "replacement": "def answer():\n    return 43\n",
                },
                {
                    "action": "create",
                    "path": "repo/test_regression.py",
                    "source_sha256": None,
                    "replacement": "from main import answer\nassert answer() == 43\n",
                },
            ],
            "regressions": [
                {"queue_id": "q1", "path": "repo/test_regression.py", "expectation": "Check answer"}
            ],
        }
    step = step.model_copy(
        update={"review_context": json.dumps({**context, "fixture_reply": reply})}
    )

    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert len(model_transport) == 1
    (native,) = (item for item in outcome.observations if isinstance(item, NativeAgentObservation))
    assert native.agent == "pi" and native.role == role and native.settled and not native.failed
    isolation = outcome.standard_isolation
    assert isolation is not None and isolation.workspace_read_only
    settlement = settle_step_execution(step, outcome)
    assert settlement.observed_returncode == 0 and settlement.cleanup == "VERIFIED"
    assert settlement.outcome == ("SUCCESS" if accepted else "FAILED")
    typed = [
        item.record for item in outcome.observations if isinstance(item, AgentReviewObservation)
    ]
    if accepted and role == "adjudication":
        assert len(typed) == 1 and isinstance(typed[0], AgentAdjudicationRecord)
        assert typed[0].queue[0].queue_id == "q1"
    else:
        assert typed == []
    if accepted and role == "proposal":
        publication = publish_direct_attempt_outputs(step, outcome, repository)
        assert json.loads(publication.outputs["proposal"]) == reply
    assert (repository / "main.py").read_bytes() == member.data
    assert not (repository / "test_regression.py").exists()


@pytest.mark.parametrize(
    "attack",
    ["no-connection", "profile-drift", "no-policy", "opaque-local", "model-without-config"],
)
def test_native_receiver_refuses_missing_or_conflicting_authority_before_evidence(
    tmp_path: Path, attack: str
) -> None:
    _, handoff, step, runtime = _case(tmp_path)
    assert step.workload.harness == "native"
    selected = step.workload.native_agent
    assert selected is not None
    if attack == "no-connection":
        selected = replace(selected, connection=None)
    elif attack == "profile-drift":
        runtime = replace(runtime, native_profile=None)
    elif attack == "no-policy":
        runtime = replace(runtime, execution_policy=None)
    elif attack == "opaque-local":
        selected = replace(
            selected,
            profile=selected.profile.model_copy(update={"backend": "local"}),
            definition=selected.definition.model_copy(
                update={"configuration_directory": str(tmp_path)}
            ),
        )
    else:
        selected = replace(
            selected,
            definition=selected.definition.model_copy(update={"arguments": ("--model", "foreign")}),
        )
    step = step.model_copy(
        update={"workload": step.workload.model_copy(update={"native_agent": selected})}
    )
    if attack != "profile-drift":
        runtime = replace(runtime, native_profile=selected)
    with pytest.raises(FleetPlanInvalid):
        prepare_native_step_input(handoff.encode_prework_delivery(), step, runtime)


@pytest.mark.parametrize("arguments", [("-mPRIVATE_MODEL",), ("-cmodel=PRIVATE_CONFIG",)])
def test_managed_codex_attached_model_overrides_refuse_before_native_work(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    repository, handoff, step, runtime = _case(tmp_path, sandboxed=False)
    assert step.workload.harness == "native"
    selected = step.workload.native_agent
    assert selected is not None and selected.definition.executable is not None
    # No native binary or namespace is invoked by receiving-input validation.
    # Use a real source delivery and the same explicit backend identity contract.
    backend = BubblewrapProcessIsolation(selected.definition.executable)
    connection = AgentConnection.select(
        AgentProvidersConfig(
            default_model="approved",
            providers={
                "company": AgentProvider(
                    api="openai-responses", base_url="https://approved.test/v1"
                )
            },
            models={"approved": AgentModel(provider="company", model="approved/model")},
        )
    )
    selected = replace(
        selected,
        agent="codex",
        definition=selected.definition.model_copy(update={"arguments": ()}),
        profile=selected.profile.model_copy(update={"backend": "bubblewrap"}),
        backend_configuration_id=backend.configuration_identity(),
        connection=connection,
    )
    step = step.model_copy(
        update={"workload": step.workload.model_copy(update={"native_agent": selected})}
    )
    runtime = replace(runtime, native_profile=selected, standard_process_isolation=backend)
    prepared = prepare_native_step_input(handoff.encode_prework_delivery(), step, runtime)
    assert prepared.source_identity == handoff.source.capture_identity
    assert prepared.occurrence == step.step_id

    conflicting = replace(
        selected, definition=selected.definition.model_copy(update={"arguments": arguments})
    )
    rejected_step = step.model_copy(
        update={"workload": step.workload.model_copy(update={"native_agent": conflicting})}
    )
    with pytest.raises(FleetPlanInvalid, match="Explicit native model arguments") as rejected:
        prepare_native_step_input(
            handoff.encode_prework_delivery(),
            rejected_step,
            replace(runtime, native_profile=conflicting),
        )
    assert "PRIVATE_" not in str(rejected.value)
    assert not (repository / "native-write.txt").exists()


@pytest.mark.parametrize(
    ("arguments", "explicit_model"),
    [
        (("--system-prompt", "--model"), False),
        (("--append-system-prompt", "--provider"), False),
        (("--system-prompt", "--model=fixture"), False),
        (("--system-prompt", "--model", "--model", "private-model-canary"), True),
        (("--provider=private-model-canary",), True),
    ],
)
def test_managed_pi_model_policy_uses_native_option_boundaries(
    arguments: tuple[str, ...], explicit_model: bool
) -> None:
    connection = AgentConnection.select(
        AgentProvidersConfig(
            default_model="approved",
            providers={
                "host": AgentProvider(
                    api="openai-chat-completions", base_url="https://example.invalid/v1"
                )
            },
            models={"approved": AgentModel(provider="host", model="approved")},
        )
    )
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="managed",
        definition=NativeAgentDefinition(executable=sys.executable, arguments=arguments),
        profile=NativeAgentProfile(
            backend="bubblewrap", allowed_agents=("pi",), inference_profile="approved"
        ),
        executable_sha256="a" * 64,
        connection=connection,
    )
    if explicit_model:
        with pytest.raises(FleetPlanInvalid, match="Explicit native model arguments") as refused:
            require_native_agent_compatibility(selected)
        assert "private-model-canary" not in str(refused.value)
    else:
        require_native_agent_compatibility(selected)


@pytest.mark.parametrize(
    "arguments", [("--api-key", "private-key-canary"), ("--api-key=private-key-canary",)]
)
def test_transported_native_selection_rejects_literal_credentials_before_admission(
    arguments: tuple[str, ...],
) -> None:
    catalog = AgentProvidersConfig(
        default_model="approved",
        providers={
            "host": AgentProvider(
                api="openai-chat-completions", base_url="https://example.invalid/v1"
            )
        },
        models={"approved": AgentModel(provider="host", model="approved")},
    )
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="isolated",
        definition=NativeAgentDefinition(executable="/native/pi", arguments=arguments),
        profile=NativeAgentProfile(backend="bubblewrap", inference_profile="approved"),
        executable_sha256="a" * 64,
        connection=AgentConnection.select(catalog),
    )
    with pytest.raises(FleetPlanInvalid) as error:
        require_native_agent_compatibility(selected)
    assert "private-key-canary" not in str(error.value)


def test_local_native_project_configuration_rejects_before_producer_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repository, handoff, step, runtime = _case(tmp_path, sandboxed=False)
    (repository / "opencode.json").write_text(
        json.dumps(
            {
                "model": "project/other-model",
                "providers": {"project": {"settings": {"baseURL": "http://127.0.0.1:12345/v1"}}},
            }
        )
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("local native inference launched a producer"),
    )
    with pytest.raises(FleetPlanInvalid, match="isolated.*profile"):
        prepare_native_step_input(handoff.encode_prework_delivery(), step, runtime)


@pytest.mark.process
def test_initial_evidence_uses_private_query_file_and_spends_the_same_step_deadline(
    tmp_path: Path, model_transport: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.integrations import fleet_plan_native_steps as native_steps
    from oh_goon.integrations import fleet_plan_step_execution as module

    repository, handoff, step, runtime = _case(tmp_path, timeout_seconds=10.0)
    original_factory = native_profile_command_runner
    timeouts: list[float] = []
    query_files: list[Path] = []
    now = 100.0
    clock = SimpleNamespace(monotonic=lambda: now)
    # These two owners start and spend one Step deadline. Native command clocks
    # keep real time; producer startup speed must not decide this assertion.
    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(native_steps, "time", clock)

    def factory(*args: Any, **kwargs: Any) -> Any:
        bound = original_factory(*args, **kwargs)

        def run(*argv: str, **options: Any) -> Any:
            nonlocal now
            assert handoff.task not in " ".join(argv)
            timeouts.append(options["timeout"])
            if "--query-file" in argv:
                query = Path(argv[argv.index("--query-file") + 1])
                assert query.read_text() == handoff.task
                assert query.stat().st_mode & 0o777 == 0o600
                query_files.append(query)
            result = bound(*argv, **options)
            if "--query-file" in argv:
                now += 0.25
            return result

        return run

    monkeypatch.setattr(module, "native_profile_command_runner", factory)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == 0, outcome.stderr
    assert timeouts == [10.0, 9.75]
    assert query_files and all(not path.exists() for path in query_files)


@pytest.mark.process
@pytest.mark.parametrize(
    "quiescent,reason,expected",
    [
        (True, "none", "SUCCESS"),
        (True, "output_cleanup", "SUCCESS"),
        (False, "none", "INCOMPLETE"),
        (None, "none", "INCOMPLETE"),
        (True, "cancel", "CANCELLED"),
        (True, "timeout", "TIMED_OUT"),
        (True, "authority", "AUTHORITY_LOST"),
        (True, "output_limit", "OUTPUT_LIMITED"),
    ],
)
def test_native_producer_cleanup_must_settle_before_native_agent_launch(
    tmp_path: Path,
    model_transport: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    quiescent: bool | None,
    reason: Any,
    expected: str,
) -> None:
    from oh_goon.integrations import fleet_plan_step_execution as module

    repository, _, step, runtime = _case(tmp_path)
    commands: list[tuple[str, ...]] = []
    evidence: list[CommandResult] = []

    def factory(*args: Any, **kwargs: Any) -> Any:
        bound = native_profile_command_runner(*args, **kwargs)

        def run(*argv: str, **options: Any) -> CommandResult:
            commands.append(argv)
            result = bound(*argv, **options)
            if "--query-file" in argv:
                result = replace(
                    result,
                    supervisor=cast(
                        CommandSupervisorReceipt,
                        CommandSupervisorReceipt(
                            final_process_group_quiescent=quiescent,
                            cleanup_reason=reason,
                            process_group_cleanup_requested=reason != "none",
                        )
                        if quiescent is not None
                        else None,
                    ),
                )
                evidence.append(result)
            return result

        return run

    monkeypatch.setattr(module, "native_profile_command_runner", factory)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    settlement = settle_step_execution(step, outcome)
    assert len(evidence) == 1
    if expected == "SUCCESS":
        assert settlement.outcome == "SUCCESS" and len(commands) == 2
        assert len(model_transport) == 1 and (repository / "native-write.txt").exists()
    else:
        assert len(commands) == 1 and model_transport == []
        assert not (repository / "native-write.txt").exists()
        assert settlement.outcome == expected
        assert settlement.cleanup == (
            "UNVERIFIED"
            if quiescent is False
            else "UNAVAILABLE"
            if quiescent is None
            else "VERIFIED"
        )
        assert outcome.supervisor is evidence[0].supervisor
        assert outcome.physical_execution_id == evidence[0].physical_execution_id
        assert outcome.observed_returncode == 0


@pytest.mark.process
def test_native_initial_evidence_keeps_long_qualified_presentation_intact(
    tmp_path: Path, model_transport: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.integrations import fleet_plan_step_execution as module

    path = (
        "/".join(f"captured_source_component_{index}_" + "qualification_" * 9 for index in range(6))
        + "/tests/test_captured_source.py"
    )
    source = "\n".join(
        f"def test_captured_source_{index}_" + "qualification_" * 9 + "():\n    assert True\n"
        for index in range(3)
    )
    repository, _, step, runtime = _case(tmp_path, repository_files={path: source})
    original_factory = native_profile_command_runner
    packets: list[dict[str, Any]] = []
    prompts: list[dict[str, Any]] = []

    def factory(*args: Any, **kwargs: Any) -> Any:
        bound = original_factory(*args, **kwargs)

        def run(*argv: str, **options: Any) -> Any:
            result = bound(*argv, **options)
            if "--query-file" in argv:
                packets.append(json.loads(result.stdout))
            else:
                prompt_file = Path(argv[argv.index("--input-file") + 1])
                prompts.append(json.loads(prompt_file.read_text()))
            return result

        return run

    monkeypatch.setattr(module, "native_profile_command_runner", factory)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == 0, outcome.stderr
    assert len(packets) == len(prompts) == 1
    disclosure = prompts[0]["repository_evidence"]
    assert len(disclosure) > 6000
    projected = json.loads(disclosure)
    assert projected["presentation"] == packets[0]["presentation"]
    for key in ("evidence_packet_identity", "source_evidence_identity"):
        assert projected["presentation"]["source_identities"][key] == packets[0]["evidence"][key]
    assert "omissions do not establish absence" in projected["presentation"]["text"]
    assert "tests were not executed" in projected["presentation"]["text"]


@pytest.mark.parametrize("unit,count_divisor", [("x", 1), ("é", 2), ("\n", 2)])
def test_native_complete_input_budget_still_rejects_before_agent_launch(
    tmp_path: Path,
    model_transport: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    unit: str,
    count_divisor: int,
) -> None:
    import subprocess

    from oh_goon.engine.command import MAX_COMMAND_INPUT_BYTES

    repository, _, step, runtime = _case(
        tmp_path,
        skill_instructions="# Native fixture\n" + unit * (MAX_COMMAND_INPUT_BYTES // count_divisor),
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("known oversized native input launched a producer"),
    )
    with pytest.raises(FleetPlanInvalid, match="Native prompt exceeds.*input budget"):
        execute_direct_step(repository, step, runtime, step_order=1)
    assert model_transport == []


def test_native_frozen_input_encoded_byte_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.integrations import fleet_plan_native_steps as module

    skill_instructions = "# Native fixture\né\n"
    _, handoff, step, runtime = _case(tmp_path, skill_instructions=skill_instructions)
    encoded = json.dumps(
        {"task": handoff.task, "skill_instructions": skill_instructions},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    monkeypatch.setattr(module, "MAX_COMMAND_INPUT_BYTES", len(encoded))
    prepared = prepare_native_step_input(handoff.encode_prework_delivery(), step, runtime)
    assert prepared.skill_instructions == skill_instructions
    monkeypatch.setattr(module, "MAX_COMMAND_INPUT_BYTES", len(encoded) - 1)
    with pytest.raises(FleetPlanInvalid, match="Native prompt exceeds.*input budget"):
        prepare_native_step_input(handoff.encode_prework_delivery(), step, runtime)


@pytest.mark.process
def test_native_complete_prompt_still_checks_evidence_and_metadata_bytes(
    tmp_path: Path, model_transport: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.integrations import fleet_plan_native_steps
    from oh_goon.integrations import fleet_plan_step_execution as module

    skill_instructions = "# Native fixture\n" + "x" * (64 * 1024)
    repository, handoff, step, runtime = _case(
        tmp_path,
        skill_instructions=skill_instructions,
        timeout_seconds=120.0,
    )
    frozen_bytes = json.dumps(
        {"task": handoff.task, "skill_instructions": skill_instructions},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    # Exactly fitting frozen fields permit the real producer. The additional
    # qualified evidence and metadata must still fail the complete input bound.
    monkeypatch.setattr(fleet_plan_native_steps, "MAX_COMMAND_INPUT_BYTES", len(frozen_bytes))
    original_factory = native_profile_command_runner
    producers: list[tuple[str, ...]] = []

    def factory(*args: Any, **kwargs: Any) -> Any:
        bound = original_factory(*args, **kwargs)

        def run(*argv: str, **options: Any) -> Any:
            assert "--query-file" in argv, "oversize native input launched the agent"
            producers.append(argv)
            return bound(*argv, **options)

        return run

    monkeypatch.setattr(module, "native_profile_command_runner", factory)
    with pytest.raises(FleetPlanInvalid, match="Native prompt exceeds.*input budget"):
        execute_direct_step(repository, step, runtime, step_order=1)
    assert len(producers) == 1
    assert model_transport == []


def test_native_receiver_rejects_fresh_per_process_watchdog_before_producer_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repository, _, step, runtime = _case(tmp_path)
    supervision = CommandRuntimeSupervision(
        policy=RuntimeSupervisionPolicy(
            max_runtime_seconds=10,
            heartbeat_interval_seconds=1,
            heartbeat_timeout_seconds=3,
            termination_grace_seconds=1,
            quiescence_timeout_seconds=1,
            yield_deadline_seconds=1,
            policy_revision="per-process-only",
        ),
        generation=1,
        heartbeat=lambda identity, generation: None,
        lease_valid=lambda identity, generation: True,
        semantic_progress=lambda identity, generation: None,
    )
    runtime = replace(runtime, runtime_supervision=supervision)
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("unsupported deadline launched a producer"),
    )

    with pytest.raises(FleetPlanInvalid, match="whole-Step deadline"):
        execute_direct_step(repository, step, runtime, step_order=1)


@pytest.mark.parametrize("timed_out", [False, True])
def test_terminal_full_stream_evidence_survives_step_and_attempt_projection(
    timed_out: bool,
) -> None:
    raw = b"earlier repaint\r" * 10000 + b"last frame"
    summary = PlanOutputEvidence(
        sha256=hashlib.sha256(raw).hexdigest(),
        byte_count=len(raw),
        line_count=len(raw.decode().splitlines()),
    )
    tail = "[Earlier terminal output omitted; retained tail follows]\nlast frame"
    step = ResolvedCommandStep(step_id="terminal", argv=("native",))
    if timed_out:
        error = CommandTimeoutExpired(
            ("native",), 1, output=tail, supervisor=CommandSupervisorReceipt()
        )
        error.stdout_evidence = summary
        outcome = timeout_outcome(step, error)
    else:
        outcome = from_command(CommandResult(0, tail, "", stdout_evidence=summary))
    outcome = replace(outcome, stderr="Initial Hashmarks evidence\n" + outcome.stderr)
    attempt = attempt_evidence(
        step=step,
        attempt=1,
        outcome=outcome,
        repository_state_before="before",
        repository_state_after="after",
        worktree_files_after=(),
    )
    execution = step_evidence(
        step=step,
        outcome=outcome,
        repository_state_before="before",
        repository_state_after="after",
        worktree_files_after=(),
        attempts=(attempt,),
        artifacts=(),
    )
    assert execution.stdout_evidence == attempt.stdout_evidence == summary
    assert summary.sha256 != hashlib.sha256(tail.encode()).hexdigest()
    assert execution.stderr_evidence == attempt.stderr_evidence
    assert execution.stderr_evidence.byte_count == len(outcome.stderr.encode()) > 0


@pytest.mark.process
def test_native_timeout_retains_physical_failure_evidence_without_accepting_completion(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode="timeout", sandboxed=True)
    assert step.workload.harness == "native"
    selected = replace(
        step.workload.native_agent,
        # Keep headroom for producer/namespace setup before the real child blocks
        # after approved inference; shared happy-path cases use a 60-second budget.
        profile=step.workload.native_agent.profile.model_copy(update={"timeout_seconds": 15.0}),
    )
    step = step.model_copy(
        update={"workload": step.workload.model_copy(update={"native_agent": selected})}
    )
    runtime = replace(runtime, native_profile=selected)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert len(model_transport) == 1  # The native workload reached approved inference.
    assert outcome.returncode == 124
    assert outcome.duration_ms > 0 and outcome.physical_execution_id is not None
    assert outcome.supervisor is not None and outcome.supervisor.cleanup_reason == "timeout"
    assert outcome.supervisor.final_process_group_quiescent
    assert outcome.supervisor.termination_receipt is not None
    assert outcome.supervisor.termination_receipt.quiescent
    assert outcome.runtime_authority is not None
    assert "timed out" in outcome.stderr
    assert not any(isinstance(item, NativeAgentObservation) for item in outcome.observations)
    # Killing the native monitor can prevent its final successful-exec status.
    # Filesystem disposal is observed independently and cannot prove exec.
    assert outcome.standard_isolation is not None
    assert outcome.standard_isolation.preflight == "not_recorded"
    assert outcome.standard_isolation.filesystem_cleanup == "verified"


def test_unsupported_backend_sandbox_harness_rejects_before_producer(tmp_path: Path) -> None:
    _, _, step, _ = _case(tmp_path)
    assert step.workload.harness == "native"
    selected = replace(
        step.workload.native_agent,
        profile=NativeAgentProfile(backend="bubblewrap", sandbox_owner="execution_backend"),
    )
    with pytest.raises(FleetPlanInvalid, match="not qualified for this native agent"):
        require_native_agent_compatibility(selected, role="review")


def test_codex_service_read_only_receiver_preserves_the_original_frozen_handoff(
    tmp_path: Path,
) -> None:
    _, handoff, step, runtime = _case(tmp_path, sandboxed=False)
    assert step.workload.harness == "native"
    selected = replace(
        step.workload.native_agent,
        agent="codex",
        definition=step.workload.native_agent.definition.model_copy(update={"arguments": ()}),
        profile=NativeAgentProfile(
            codex_service=CodexServiceConnection(
                home=str(tmp_path / "native-owned"), model="native", reasoning_effort="ultra"
            ),
            timeout_seconds=10.0,
        ),
        connection=None,
        backend_configuration_id=None,
    )
    handoff = replace(
        handoff,
        requested_effects=handoff.requested_effects.model_copy(
            update={"repository_access": "read_only", "recipients": ("codex",)}
        ),
    )
    step = resolve_delivered_agent_step(handoff, native_agent=selected, role="review")
    runtime = replace(runtime, native_profile=selected)
    packet = handoff.encode_prework_delivery()
    prepared = prepare_native_step_input(packet, step, runtime)
    assert prepared.handoff == handoff
    assert prepared.source_identity == handoff.source.capture_identity
    assert prepared.requested_effects.repository_access == "read_only"
    assert prepared.execution.disclosure_recipients == ("codex",)
    assert prepared.execution.backend_id == "standard-local"
    assert prepared.role == "review"


@pytest.mark.parametrize(
    "conflict",
    ["agent", "backend", "broker", "arguments", "interactive", "caps", "identity", "platform"],
)
def test_codex_service_receiver_rejects_conflicting_transport_authority(
    monkeypatch: pytest.MonkeyPatch, conflict: str
) -> None:
    profile = NativeAgentProfile(
        codex_service=CodexServiceConnection(
            home="/private/native", model="native", reasoning_effort="ultra"
        )
    )
    selected = ResolvedNativeAgent(
        agent="codex",
        profile_name="service",
        definition=NativeAgentDefinition(executable="/public/native/codex"),
        profile=profile,
        executable_sha256="a" * 64,
    )
    if conflict == "agent":
        selected = replace(selected, agent="pi")
    elif conflict == "backend":
        selected = replace(selected, profile=profile.model_copy(update={"backend": "bubblewrap"}))
    elif conflict == "broker":
        selected = replace(
            selected, profile=profile.model_copy(update={"inference_profile": "api"})
        )
    elif conflict == "arguments":
        selected = replace(
            selected, definition=selected.definition.model_copy(update={"arguments": ("--remote",)})
        )
    elif conflict == "interactive":
        selected = replace(selected, interactive=True)
    elif conflict == "caps":
        selected = replace(
            selected,
            profile=profile.model_copy(
                update={"resources": profile.resources.model_copy(update={"memory_mib": 512})}
            ),
        )
    elif conflict == "identity":
        selected = replace(selected, backend_configuration_id="unrelated-backend")
    else:
        monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(FleetPlanInvalid, match="Codex service"):
        require_native_agent_compatibility(selected, role="review")


@pytest.mark.parametrize(
    "cancelled,role",
    [
        (False, "review"),
        (True, "review"),
        (False, "adjudication"),
        (False, "proposal"),
        (False, "report"),
    ],
)
def test_codex_service_failed_preflight_retains_original_cleanup_in_durable_step_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancelled: bool, role: AgentResultRole
) -> None:
    from oh_goon.integrations import agent_codex_service_execution as service_owner

    repository, handoff, step, runtime = _case(tmp_path, sandboxed=False)
    assert step.workload.harness == "native"
    selected = replace(
        step.workload.native_agent,
        agent="codex",
        definition=step.workload.native_agent.definition.model_copy(update={"arguments": ()}),
        profile=NativeAgentProfile(
            codex_service=CodexServiceConnection(
                home=str(tmp_path / "native-owned"), model="native", reasoning_effort="ultra"
            ),
            timeout_seconds=10.0,
        ),
        connection=None,
        backend_configuration_id=None,
    )
    handoff = replace(
        handoff,
        requested_effects=handoff.requested_effects.model_copy(
            update={"repository_access": "read_only", "recipients": ("codex",)}
        ),
    )
    step = resolve_delivered_agent_step(handoff, native_agent=selected, role=role)
    packet = handoff.encode_prework_delivery()
    runtime = replace(
        runtime,
        native_profile=selected,
        agent_delivery_for=lambda _step, _identity: packet,
    )
    supervisor = CommandSupervisorReceipt(
        process_group_cleanup_requested=True,
        cleanup_reason="cancel",
        final_process_group_quiescent=True,
    )
    failure = StepOutcome(
        argv=(selected.definition.executable or "", "app-server"),
        returncode=PLAN_CONTRACT_RETURN_CODE,
        stdout="synthetic-private-service-protocol",
        stderr="Native version preflight rejected",
        supervisor=supervisor,
        duration_ms=12,
        physical_execution_id="owned-service-preflight",
    )

    def reject_service(**_kwargs: Any) -> Any:
        prompt = json.loads(_kwargs["instructions"])
        cwd = _kwargs["repository"]
        assert str(tmp_path) not in _kwargs["instructions"].decode()
        assert all(
            not Path(prompt[key]).is_absolute()
            for key in ("captured_repository", "captured_skill", "complete_source_manifest")
        )
        scope = json.loads((cwd / prompt["complete_source_manifest"]).read_bytes())
        assert set(scope) == {"repository"}
        assert scope["repository"] == [
            {"path": "repo/" + m.path, "sha256": m.sha256}
            for m in handoff.source.repository.members
        ]
        assert (cwd / prompt["captured_skill"] / "SKILL.md").is_file()
        assert (cwd / prompt["captured_repository"]).samefile(cwd)
        schema = _kwargs["output_schema"]
        if role in ("review", "adjudication"):
            assert schema is not None
            assert schema["properties"]["candidate_identity"]["enum"] == [
                handoff.source.repository.content_identity
            ]
            assert schema["properties"]["scope_identity"]["enum"] == [review_scope(handoff)]
            assert "schema" in schema["required"]
            for node in (schema, *schema["$defs"].values()):
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            if role == "review":
                assert schema["properties"]["reviewer"]["enum"] == [step.step_id]
                assert schema["properties"]["skill_identity"]["enum"] == [
                    handoff.source.skill.content_identity
                ]
                assert schema["properties"]["summary"]["maxLength"] == 4000
                assert schema["properties"]["findings"]["maxItems"] == 64
                finding = schema["$defs"]["ReviewFinding"]["properties"]
                assert finding["explanation"]["maxLength"] == 4000
                assert finding["evidence"]["maxItems"] == 16
                binding = finding["requirement_id"]
                assert "default" not in binding
                assert {option["type"] for option in binding["anyOf"]} == {"string", "null"}
                expanded, compact = schema["properties"]["reviewed_paths"]["anyOf"]
                assert expanded["type"] == "array"
                for path in (
                    expanded["items"],
                    schema["$defs"]["ReviewEvidence"]["properties"]["path"],
                ):
                    assert path["type"] == "string" and path["pattern"] == "^repo/"
                assert compact["properties"]["complete_scope"]["enum"] == [review_scope(handoff)]
                assert compact["required"] == ["complete_scope"]
                assert compact["additionalProperties"] is False
        elif role == "proposal":
            assert schema["properties"]["candidate_identity"]["enum"] == [
                handoff.source.repository.content_identity
            ]
            assert schema["properties"]["schema"]["const"] == "agent-patch-batch-v1"
        else:
            assert schema is None
        rejected = service_owner.CodexServiceExecutionFailure(failure)
        if cancelled:
            raise service_owner.CodexServiceExecutionCancelled(rejected)
        raise rejected

    monkeypatch.setattr(service_owner, "execute_codex_service_run", reject_service)
    if cancelled:
        with pytest.raises(service_owner.CodexServiceExecutionCancelled) as caught:
            execute_direct_step(repository, step, runtime, step_order=1)
        assert caught.value.outcome is failure
        retained = cancellation_evidence(step, caught.value)
        assert retained.settlement.outcome == "CANCELLED"
        assert retained.supervisor is not None
        assert retained.supervisor.final_process_group_quiescent is True
        assert retained.physical_execution_id == "owned-service-preflight"
        assert "synthetic-private-service-protocol" not in retained.model_dump_json()
        return
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == PLAN_CONTRACT_RETURN_CODE
    assert outcome.supervisor == supervisor
    assert outcome.physical_execution_id == "owned-service-preflight"
    assert "Native version preflight rejected" in outcome.stderr
    assert "synthetic-private-service-protocol" not in outcome.stdout + outcome.stderr
    observation = next(
        item for item in outcome.observations if isinstance(item, NativeAgentObservation)
    )
    assert observation.failed and not observation.settled
    assert observation.execution is None
    attempt = attempt_evidence(
        step=step,
        attempt=1,
        outcome=outcome,
        repository_state_before="before",
        repository_state_after="after",
        worktree_files_after=(),
    )
    evidence = step_evidence(
        step=step,
        outcome=outcome,
        repository_state_before="before",
        repository_state_after="after",
        worktree_files_after=(),
        attempts=(attempt,),
        artifacts=(),
    )
    assert isinstance(evidence, FailedPlanStepExecution)
    retained_failure = FailedPlanStepExecution.model_validate_json(
        evidence.model_dump_json(exclude_computed_fields=True)
    )
    assert retained_failure.returncode == PLAN_CONTRACT_RETURN_CODE
    assert retained_failure.attempts[0].supervisor is not None
    assert retained_failure.attempts[0].supervisor.cleanup_reason == "cancel"
    assert retained_failure.attempts[0].supervisor.final_process_group_quiescent is True
    assert retained_failure.observations == (observation,)


@pytest.mark.parametrize("rejection", ("phase", "protocol", "private-phase"))
def test_private_native_rejection_retains_bounded_static_context_after_a_settled_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rejection: str
) -> None:
    from oh_goon.integrations import agent_codex_service_execution as service_owner
    from oh_goon.integrations import fleet_plan_native_steps as native_owner
    from oh_goon.integrations.agent_native_execution import NativeAgentEvents

    repository, handoff, step, runtime = _case(tmp_path, sandboxed=False)
    assert step.workload.harness == "native"
    selected = replace(
        step.workload.native_agent,
        agent="codex",
        definition=step.workload.native_agent.definition.model_copy(update={"arguments": ()}),
        profile=NativeAgentProfile(
            codex_service=CodexServiceConnection(
                home=str(tmp_path / "native-owned"), model="native", reasoning_effort="low"
            )
        ),
        connection=None,
        backend_configuration_id=None,
    )
    handoff = replace(
        handoff,
        requested_effects=handoff.requested_effects.model_copy(
            update={"repository_access": "read_only", "recipients": ("codex",)}
        ),
    )
    step = resolve_delivered_agent_step(handoff, native_agent=selected, role="review")
    packet = handoff.encode_prework_delivery()
    runtime = replace(runtime, native_profile=selected, agent_delivery_for=lambda *_args: packet)
    assert selected.definition.executable is not None
    execution = service_owner.CodexServiceExecution(
        outcome=StepOutcome(
            argv=(selected.definition.executable, "app-server"),
            returncode=0,
            stdout="RAW_PRIVATE_NATIVE_PROTOCOL_CANARY",
        ),
        protocol=NativeAgentEvents(
            tuple(
                AgentHarnessObservation(kind="tool", summary="Bounded native tool claim")
                for _ in range(127)
            ),
            "CLEAN",
            True,
            False,
            130,
        ),
        execution=NativeServiceExecutionEvidence(
            configuration_id="service-configuration",
            native_version="0.163.0",
            permission_profile_id="readonly",
            repository_access="read_only",
            disabled_features=(),
        ),
    )
    monkeypatch.setattr(service_owner, "execute_codex_service_run", lambda **_kwargs: execution)
    if rejection == "protocol":

        def reject_submission(*_args: object, **_kwargs: object) -> NoReturn:
            raise FleetPlanInvalid("RAW_PRIVATE_SUBMISSION_ERROR_CANARY")

        monkeypatch.setattr(native_owner, "decode_agent_harness_submission", reject_submission)
    elif rejection == "private-phase":

        def reject_phase(*_args: object, **_kwargs: object) -> NoReturn:
            raise FleetPlanInvalid("RAW_PRIVATE_ROLE_ERROR_CANARY")

        monkeypatch.setattr(native_owner, "accept_agent_phase_output", reject_phase)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == PLAN_CONTRACT_RETURN_CODE
    assert "RAW_PRIVATE" not in outcome.stdout + outcome.stderr
    observation = next(
        item for item in outcome.observations if isinstance(item, NativeAgentObservation)
    )
    assert observation.settled and not observation.failed
    assert len(observation.events) == 128 and observation.omitted_observations == 1
    diagnostic = observation.events[-1]
    assert diagnostic.kind == "context"
    assert (
        "NATIVE_PHASE_OUTPUT_REJECTED"
        if rejection != "protocol"
        else "NATIVE_PROTOCOL_SUBMISSION_REJECTED"
    ) in diagnostic.summary
    assert "RAW_PRIVATE" not in observation.model_dump_json()
    assert NativeAgentObservation.model_validate_json(observation.model_dump_json()) == observation
    assert not any(item.kind == "agent_review" for item in outcome.observations)


@pytest.mark.process
def test_native_final_summary_is_redacted_bounded_and_retained_as_untrusted_data(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    repository, _, step, runtime = _case(tmp_path, mode="secret-summary", timeout_seconds=120.0)
    outcome = execute_direct_step(repository, step, runtime, step_order=1)
    assert outcome.returncode == 0
    observation = next(
        item for item in outcome.observations if isinstance(item, NativeAgentObservation)
    )
    summary = observation.events[-1]
    assert summary.kind == "agent" and "Untrusted native final summary" in summary.summary
    assert len(summary.summary) <= 4000 and "omitted" in summary.summary
    assert "private-host-value" not in observation.model_dump_json()
    assert observation.source_identity and observation.input_identity
    assert observation.authority == "UNTRUSTED_HARNESS_CLAIM"


@pytest.mark.process
def test_managed_agent_sees_only_guest_paths_and_authorized_edit(
    tmp_path: Path, model_transport: list[dict[str, Any]]
) -> None:
    (tmp_path / "sibling").write_text("sibling-canary")
    repo, _, step, runtime = _case(
        tmp_path,
        mode="isolation",
        repository_files={".hashmarks/host-state": "private-state-canary"},
        timeout_seconds=30,
    )

    (repo / "ignored.bin").write_text("private-state-canary")

    def contents() -> dict[str, bytes]:
        return {
            p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()
        }

    before = contents()
    outcome = execute_direct_step(repo, step, runtime, step_order=1)
    assert outcome.returncode == 0, outcome.stderr
    assert contents() == {**before, "native-write.txt": b"owned edit"}
    assert len(model_transport) == 1
    for private in (str(tmp_path), "private-host-value", "private-state-canary", "sibling-canary"):
        assert private not in json.dumps(model_transport) + outcome.stdout + outcome.stderr


@pytest.mark.process
@pytest.mark.parametrize(
    ("cause", "expected"),
    [(b"stall-now", "native_retry_loop"), (b"interrupt", "native_interrupted")],
)
def test_retry_stops_only_its_own_agent_and_resumes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: bytes, expected: str
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic

    from oh_goon.core.agent_campaign_attempts import retryable_agent_attempt
    from oh_goon.core.models.fleet_plan import AgentPlanStep
    from oh_goon.integrations._fleet_plan_step_retry import execute_direct_with_retries
    from oh_goon.integrations.fleet_plan_compilation import parse_goon_template

    peer, _, other, other_runtime = _case(tmp_path / "peer", mode="review", timeout_seconds=45)
    repo, _, step, runtime = _case(tmp_path / "subject", mode="recover", timeout_seconds=30)
    # Exercise the shipped policy on both native failure paths. A synthetic
    # retry policy would miss changes to the accepted exit codes and delays.
    authored = (ROOT / "templates/goons/agents/native-review/goon.yml").read_text(encoding="utf-8")
    (review,) = parse_goon_template(authored, expected_name="native-review").steps
    assert isinstance(review, AgentPlanStep) and review.role == "review"
    assert review.requested_effects.repository_access == "read_only"
    step = step.model_copy(update={"retry": review.retry})
    normal_client = httpx2.AsyncClient
    monkeypatch.setenv("PRIVATE_NATIVE_KEY", "synthetic-token")
    contacted, release = Event(), Event()
    calls: list[int] = []
    times: list[float] = []
    lifecycle: list[tuple[str, int, str | None, float]] = []

    def observe(step_id: str, step_order: int, event_type: str, **facts: Any) -> None:
        lifecycle.append(
            (event_type, facts["attempt_number"], facts.get("physical_execution_id"), monotonic())
        )

    runtime = replace(runtime, lifecycle_observer=observe)

    def provider(request: httpx2.Request) -> httpx2.Response:
        calls.append(len(calls) + 1)
        ordinal = calls[-1]
        if ordinal == 1:
            contacted.set()
            assert release.wait(35)

        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                if ordinal > 1:
                    times.append(monotonic())
                yield cause if ordinal == 2 else b"continue"

        return httpx2.Response(200, stream=Stream())

    def client(**options: Any) -> httpx2.AsyncClient:
        options["transport"] = httpx2.MockTransport(provider)
        return normal_client(**options)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sibling = pool.submit(execute_direct_step, peer, other, other_runtime, step_order=1)
        try:
            assert contacted.wait(15)
            result = execute_direct_with_retries(
                repo, step, step, runtime, runtime.git.observe(repo), step_order=1
            )
            assert result.outcome.returncode == 0, result.outcome.stderr
            assert not sibling.done()
            first, second = result.attempts
            assert first.physical_execution_id and second.physical_execution_id
            assert first.physical_execution_id != second.physical_execution_id
            assert first.supervisor and first.supervisor.final_process_group_quiescent
            assert (
                first.standard_isolation
                and first.standard_isolation.filesystem_cleanup == "verified"
            )
            assert first.failure_kind == expected
            assert first.retry and first.retry.disposition == "SCHEDULED"
            assert retryable_agent_attempt(step, first)
            for unsafe in (
                {"standard_isolation": None},
                {
                    "standard_isolation": first.standard_isolation.model_copy(
                        update={"filesystem_cleanup": "unverified"}
                    )
                },
                {"failure_kind": None},
                {"repository_state_after": "different"},
                {
                    "supervisor": first.supervisor.model_copy(
                        update={"final_process_group_quiescent": False}
                    )
                },
            ):
                assert not retryable_agent_attempt(step, first.model_copy(update=unsafe))
            quiet = next(
                when
                for event, num, ident, when in lifecycle
                if event == "DESCENDANTS_QUIESCENT"
                and ident == first.physical_execution_id
                and num == 1
            )
            restart = next(
                when
                for event, num, _, when in lifecycle
                if event == "STEP_ATTEMPT_CREATED" and num == 2
            )
            assert 0 <= quiet - times[0] < 2
            assert quiet <= restart < times[1]
            assert times[1] - quiet < 5, "eligible native retry exceeded its restart budget"
            assert second.retry is None
            assert calls == [1, 2, 3]
        finally:
            release.set()
        assert sibling.result(timeout=10).returncode == 0


def test_temporary_agent_scratch_cannot_overlap_target_even_by_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    repo, _, step, runtime = _case(tmp_path, mode="review")
    alias = tmp_path / "alias"
    alias.symlink_to(repo, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    with pytest.raises(FleetPlanInvalid, match="scratch"):
        execute_direct_step(repo, step, runtime, step_order=1)
    assert sorted(p.name for p in repo.iterdir()) == ["main.py"]
