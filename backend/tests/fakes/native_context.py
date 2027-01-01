"""Controlled native protocol/process traffic through the original Fleet owners.

This extracts the existing ordinary native-context Run fixture. It supplies
explicit task-free requests and protocol frames, never a compaction algorithm
or installed-harness qualification.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Literal

import pytest

from oh_goon.application import ApplicationRuntime
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentProvidersConfig,
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.product_identity import repository_id
from oh_goon.core.projections.run_handoff import native_handoff
from oh_goon.engine.git import GitService
from oh_goon.integrations.agent_native_execution import (
    native_executable_sha256,
)
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation
from oh_goon.integrations.fleet_plan_process_isolation import native_profile_command_runner
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority

_FAILED_RUN = "failed-verifier-context-fixture"


def controlled_prompt(scratch: Path, digest: str) -> dict[str, Any]:
    """Match guest stdin to exactly one live prompt in this fixture's private TMPDIR."""
    matches = []
    for path in scratch.glob("step-*/tmp/native-*/prompt.txt"):
        try:
            assert path.resolve(strict=True).is_relative_to(scratch)
            with path.open("rb") as stream:
                data = stream.read(1_048_577)
        except FileNotFoundError:
            # An unrelated completed attempt can retire during observation.
            continue
        assert len(data) <= 1_048_576
        if hashlib.sha256(data).hexdigest() == digest:
            matches.append(data)
    assert len(matches) == 1, "expected one live native input matching the guest digest"
    prompt = json.loads(matches[0])
    assert isinstance(prompt, dict)
    return prompt


def failed_verification_handoff(runtime: ApplicationRuntime, root: Path, repository: Path) -> str:
    """Keep the original failed verifier as a real, independent Journal fact."""
    plan = root / "earlier-check" / "goon.yml"
    plan.parent.mkdir()
    plan.write_text(
        "execution: {purpose: verification}\nsteps:\n- id: pending-check\n  run: /usr/bin/false\n"
    )
    runtime.plans.lock(plan)
    target = runtime.plans.prepare_execution_target(plan)
    repo_id = repository_id(repository)
    started = runtime.runs.start_prepared_plan(
        target, repository_ids={repo_id}, fleet_run_id=_FAILED_RUN
    )
    detail = runtime.runs.wait_for_terminal(started.fleet_run_id, timeout=45)
    assert detail.outcome.value == "ATTENTION_REQUIRED"
    return json.dumps(native_handoff(detail, run_id=_FAILED_RUN, repository_id=repo_id))


def assert_frozen_phase_messages(messages: list[dict[str, Any]], prompt: dict[str, Any]) -> None:
    """Observe the independent wire components, never credit an echoed prompt or summary."""
    contracts = []
    handoffs = []
    for message in messages:
        role = message.get("role")
        if role not in {"system", "developer", "user"}:
            continue
        content = message.get("content", [])
        texts = (
            [content]
            if isinstance(content, str)
            else [item["text"] for item in content if isinstance(item, dict) and "text" in item]
        )
        for text in texts:
            if role in {"system", "developer"}:
                assert _FAILED_RUN not in text
            for line in text.splitlines():
                if not line.startswith("{"):
                    continue
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if set(value) == {"identity", "output_contract"}:
                    assert role in {"system", "developer"}
                    contracts.append(value)
                if set(value) == {"context"}:
                    assert role == "user"
                    handoffs.append(value["context"])
    assert contracts == [
        {"identity": prompt["identity"], "output_contract": prompt["output_contract"]}
    ]
    assert handoffs == ([prompt["context"]] if prompt["context"] else [])


def assert_frozen_phase_context(
    messages: list[dict[str, Any]], prompt: dict[str, Any], *, with_handoff: bool
) -> None:
    assert_frozen_phase_messages(messages, prompt)
    if with_handoff:
        assert prompt["context"]["authority"] == "UNTRUSTED_PRIOR_RUN_CONTEXT"
        current = prompt["context"]["current_run"]
        assert current["pending_verification_count"] == 1
        assert current["agent_step_timeout_seconds"] > 0
        assert current["repository_access"] == prompt["working_workspace"]["repository_access"]
        prior = prompt["context"]["prior_run_handoff"]
        assert prior["fleet_run_id"] == prior["feedback"]["fleet_run_id"] == _FAILED_RUN
        assert prior["outcome"] == "ATTENTION_REQUIRED"
        (verifier,) = prior["recorded_steps"]["steps"]
        assert verifier["status"] == "FAILED" and verifier["exit_code"] == 1
    else:
        assert prompt["context"] == {}


def texts(message: dict[str, Any]) -> list[str]:
    content = message.get("content", [])
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        part["text"]
        for part in content
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]


def frozen_prompt(messages: list[dict[str, Any]], expected_task: str) -> dict[str, Any]:
    for message in messages:
        if message.get("role") != "user":
            continue
        for text in texts(message):
            start = text.find('{"source_authority":')
            if start < 0:
                continue
            payload, _ = json.JSONDecoder().raw_decode(text[start:])
            if payload["task"] == expected_task:
                assert isinstance(payload, dict)
                return payload
    raise AssertionError("Frozen prompt for the selected task is missing")


class NativeCompactionEndpoint(BaseHTTPRequestHandler):
    """Stream bounded chat replies to a managed harness through its broker."""

    def reply_error(self) -> None:
        error = json.dumps(
            {
                "error": {
                    "message": "context_length_exceeded: Your input exceeds the context window of this model",
                    "type": "invalid_request_error",
                    "code": "context_length_exceeded",
                }
            }
        )
        # Protocol errors inside an established native stream remain native
        # protocol facts; HTTP failure bodies are intentionally withheld by
        # the existing inference boundary.
        data = ("data: " + error + "\n\ndata: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def reply(self, text: str) -> None:
        self.reply_delta({"role": "assistant", "content": text}, "stop")

    def reply_tool(self, name: str, arguments: dict[str, str]) -> None:
        self.reply_delta(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_{name}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ],
            },
            "tool_calls",
        )

    def reply_delta(self, delta: dict[str, Any], reason: str) -> None:
        chunks = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": None,
                    }
                ]
            },
            {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
        ]
        data = (
            "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        pass


@dataclass(frozen=True)
class ControlledNativeContext:
    runtime: ApplicationRuntime
    detail: FleetRunDetail
    selected: ResolvedNativeAgent
    requests: list[dict[str, Any]]
    prompt: dict[str, Any]
    task: str
    skill_text: str
    source: Path

    def assert_prompt_transport(self) -> None:
        """All requests identify one frozen input without forwarding a filesystem path."""
        encoded = json.dumps(self.prompt, ensure_ascii=False, separators=(",", ":")).encode()
        expected = {"fixture_prompt_sha256": hashlib.sha256(encoded).hexdigest()}
        assert self.requests
        for request in self.requests:
            assert request["metadata"] == expected


@contextmanager
def controlled_native_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    agent: Literal["pi", "codex", "opencode"],
    verification_value: int,
    role: Literal["report", "review"] = "report",
    review_payload: Literal["typed", "generic"] = "typed",
    with_handoff: bool = False,
    provider_failure_probe: tuple[int, bytes] | None = None,
    report_tool: bool = False,
) -> Iterator[ControlledNativeContext]:
    if provider_failure_probe is not None:
        assert agent == "pi" and role == "report"
    observed: list[dict[str, Any]] = []
    prompts: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers["Content-Length"])
            assert 0 < size <= 1024 * 1024
            assert self.headers["Authorization"] == "Bearer host-only-key"
            body = json.loads(self.rfile.read(size))
            assert body["model"] == "fixture/model"
            # Guest paths are private to the sandbox. Only a digest of stdin
            # crosses the fixture metadata, leaving native message history task-free.
            prompt = controlled_prompt(scratch_root, body["metadata"]["fixture_prompt_sha256"])
            if prompts:
                assert prompts[0] == prompt
            else:
                prompts.append(prompt)
            observed.append(body)
            assert len(observed) <= 3
            if provider_failure_probe is None:
                status = 200
                payload = json.dumps(
                    {"choices": [{"message": {"content": "fixture response"}}]}
                ).encode()
            else:
                status, payload = provider_failure_probe
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: object) -> None:
            pass

    repo = tmp_path / "teams" / "app"
    repo.mkdir(parents=True)
    source = repo / "code.py"
    source.write_text("VALUE = 41\n" if role == "report" else "VALUE = 42\n")
    (repo / "verify.py").write_text(
        f"from code import VALUE\nassert VALUE == {verification_value}\n"
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    skill = tmp_path / "skills" / "fixture" / "native"
    skill.mkdir(parents=True)
    skill_text = "# Fixture Skill\nRetain the native-skill-canary.\n"
    (skill / "SKILL.md").write_text(skill_text)
    task = (
        "Read code.py, retain native-skill-canary, and change VALUE to 42."
        if role == "report"
        else "Review the complete captured source without changing code.py."
    )
    executable = tmp_path / "native-fixture"
    executable.write_text(
        "#!/usr/bin/python3\n"
        "import hashlib, json, os, pathlib, sys, tomllib, urllib.error, urllib.request\n"
        f"agent={agent!r}\nrole={role!r}\nreview_payload={review_payload!r}\n"
        f"failure_probe={provider_failure_probe[0] if provider_failure_probe is not None else None!r}\n"
        f"report_tool={report_tool!r}\n"
        "if agent == 'codex':\n"
        "    config=tomllib.loads(pathlib.Path(os.environ['CODEX_HOME'],'config.toml').read_text())\n"
        "    assert config['web_search']=='disabled'\n"
        "assert 'NATIVE_RUN_KEY' not in os.environ\n"
        "assert os.environ['OH_GOON_NATIVE_BROKER_KEY']=='oh-goon-local'\n"
        "raw=sys.stdin.buffer.read()\n"
        "prompt=json.loads(raw)\n"
        "assert prompt['working_workspace']['repository_access']==('write' if role=='report' else 'read_only')\n"
        "for index,label in enumerate(('initial reasoning','tool output without task history','summarize retained tool history')):\n"
        "    if index==2 and agent=='pi': print(json.dumps({'type':'compaction_start'}),flush=True)\n"
        "    field='input' if agent=='codex' else 'messages'\n"
        "    metadata={'fixture_prompt_sha256':hashlib.sha256(raw).hexdigest()}\n"
        "    body=json.dumps({'model':'fixture/model','metadata':metadata,field:[{'role':'user','content':label}]}).encode()\n"
        "    route='responses' if agent=='codex' else 'chat/completions'\n"
        "    if report_tool:\n"
        "        for event in ('tool_execution_start','tool_execution_end'):\n"
        "            print(json.dumps({'type':event,'toolCallId':'fixture-tool'}),flush=True)\n"
        "    request=urllib.request.Request('http://127.0.0.1:18743/v1/'+route,data=body,headers={'Content-Type':'application/json'})\n"
        "    try:\n"
        "        with urllib.request.urlopen(request,timeout=10) as response: assert json.load(response)['choices']\n"
        "        assert failure_probe in (None,200)\n"
        "    except urllib.error.HTTPError as error:\n"
        "        assert failure_probe and error.code==(502 if failure_probe==503 else failure_probe)\n"
        "        refusal=json.load(error)\n"
        "        assert refusal['error']['type']=='inference_boundary'\n"
        "        print(json.dumps(refusal),file=sys.stderr,flush=True)\n"
        "    if failure_probe:\n"
        # Identical native error text for every upstream outcome, even HTTP success.
        "        message={'role':'assistant','content':'HTTP 429 rate_limit_exceeded','stopReason':'error'}\n"
        "        print(json.dumps({'type':'message_end','message':message}),flush=True)\n"
        "        print(json.dumps({'type':'agent_settled','aborted':False}),flush=True)\n"
        "        sys.exit(17)\n"
        "    if index==2 and agent=='pi': print(json.dumps({'type':'compaction_end'}),flush=True)\n"
        "if role=='report':\n"
        "    pathlib.Path('code.py').write_text('VALUE = 42\\n')\n"
        "    text='Fixture completed'\n"
        "else:\n"
        "    assert pathlib.Path('code.py').read_text()=='VALUE = 42\\n'\n"
        "    try: pathlib.Path('code.py').write_text('forbidden')\n"
        "    except OSError: pass\n"
        "    else: raise AssertionError('read-only source was writable')\n"
        "    record={'schema':'oh-goon.agent-review/v1',**prompt['identity'],'verdict':'CLEAN','summary':'Reviewed captured source','reviewed_paths':{'complete_scope':prompt['identity']['scope_identity']},'findings':[]}\n"
        "    text=json.dumps(record) if review_payload=='typed' else 'CLEAN'\n"
        "if agent=='pi':\n"
        "    events=[{'type':'message_end','message':{'role':'assistant','content':text,'stopReason':'stop'}},{'type':'agent_settled','aborted':False}]\n"
        "elif agent=='codex':\n"
        "    events=[{'type':'item.completed','item':{'type':'agent_message','text':text}},{'type':'turn.completed'}]\n"
        "else:\n"
        "    events=[{'type':'step_start'},{'type':'text','part':{'text':text,'time':{'end':1}}},{'type':'step_finish','part':{'reason':'stop'}}]\n"
        "for event in events: print(json.dumps(event),flush=True)\n"
    )
    executable.chmod(0o700)
    # Preserve the original fixture's public repository/private-state separation.
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "custom.sqlite"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("NATIVE_RUN_KEY", "host-only-key")
    backend = BubblewrapProcessIsolation(shutil.which("bwrap") or "")
    # Keep native AF_UNIX paths below the host's bound, while retaining one
    # explicit root for the controlled worker's temporary command input.
    with (
        tempfile.TemporaryDirectory(prefix="ogctx-", dir="/tmp") as scratch,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        scratch_root = Path(scratch)
        monkeypatch.setenv("TMPDIR", str(scratch_root))
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            catalog = AgentProvidersConfig.model_validate(
                {
                    "providers": {
                        "approved": {
                            "api": "openai-responses"
                            if agent == "codex"
                            else "openai-chat-completions",
                            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                            "api_key_env": "NATIVE_RUN_KEY",
                        }
                    },
                    "models": {"selected": {"provider": "approved", "model": "fixture/model"}},
                }
            )
            selected = ResolvedNativeAgent(
                agent=agent,
                profile_name="managed",
                definition=NativeAgentDefinition(executable=str(executable)),
                profile=NativeAgentProfile(
                    backend="bubblewrap", inference_profile="selected", timeout_seconds=30.0
                ),
                executable_sha256=native_executable_sha256(executable),
                connection=AgentConnection.select(catalog, "selected"),
                backend_configuration_id=backend.configuration_identity(),
            )
            runner = native_profile_command_runner(
                repo, selected, backend, RepositoryWorkspaceAuthority.pin_repository_subject
            )
            runtime = ApplicationRuntime.build(
                standard_local=True,
                standard_process_isolation=backend,
                git_service=GitService(
                    command_runner=runner,
                    observation_runner=partial(runner, read_only_workspace=True),
                ),
            )
            try:
                runtime.locations.add(repo)
                admitted = runtime.plans.run_native_agent(
                    selected=selected,
                    workspace=repo,
                    skill=skill,
                    task=task,
                    role=role,
                    prior_context=failed_verification_handoff(runtime, tmp_path, repo)
                    if with_handoff
                    else None,
                    verification=((sys.executable, "verify.py"),),
                )
                detail = runtime.runs.wait_for_terminal(admitted.fleet_run_id, timeout=45)
                assert len(prompts) == 1, detail.run.status
                yield ControlledNativeContext(
                    runtime, detail, selected, observed, prompts[0], task, skill_text, source
                )
            finally:
                runtime.shutdown(wait_for_runs=True)
        finally:
            server.shutdown()
            worker.join(timeout=5)
    assert not worker.is_alive()
