"""Initial Hashmarks disclosure is bounded by the local receiving prompt."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from oh_goon.core.agent_model_selection import MAX_LOCAL_MODEL_CONTEXT_CHARS
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.engine.command import CommandResult
from oh_goon.integrations.fleet_plan_step_execution import _execute_typed_step
from tests.unit.integrations.test_agent_required_repository_evidence import _case, _native_reply


@pytest.mark.parametrize("unit", ("語", "😀"))
def test_unicode_search_reaches_the_model_without_losing_qualifications(
    tmp_path: Path, unit: str
) -> None:
    value = unit * 200
    source = (
        f"def needle():\n    return {value!r}\n\ndef caller():\n    return needle()\n"
        f"first = needle()  # {value}\nsecond = needle()  # {value}\n"
    )
    prompts: list[str] = []

    def runner(*args: str, **kwargs: Any) -> CommandResult:
        if args[0] != "ollama":
            return _native_reply(args, kwargs)
        reply = ""
        if args[1] == "run":
            prompts.append(kwargs["input_data"].decode("utf-8"))
            reply = json.dumps(
                {"tool": "search_text", "query": "needle"}
                if len(prompts) == 1
                else {"decision": "finish", "summary": "Reviewed both files"}
            )
        return CommandResult(argv=args, stdout=reply, stderr="", returncode=0)

    handoff, step, process, runtime = _case(
        tmp_path,
        "local-model-tools",
        runner,
        repository_files={f"service_{i}.py": source.encode() for i in (1, 2)},
    )
    outcome = _execute_typed_step(tmp_path, step, process, runtime, attempt_number=1)
    assert outcome.returncode == 0
    initial, followup = prompts
    assert initial.split("\n", 2)[1] == followup.split("\n", 2)[1]
    assert value in followup and len(followup) <= MAX_LOCAL_MODEL_CONTEXT_CHARS
    observation = json.loads(followup.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observation["stdout_truncated"] is False
    packet = json.loads(observation["stdout"])
    assert len(observation["stdout"]) <= 16_000 < len(json.dumps(packet, separators=(",", ":")))
    assert packet["capture_identity"] == handoff.source.repository.content_identity
    assert packet["repository_absence"] == "not-claimed"
    assert packet["source"]["coverage"] == "projection-only"
    assert packet["retrieval"]["coverage"] == "projection-only"


@pytest.mark.parametrize("overfull_followup", (False, True), ids=("fits", "overfull-followup"))
def test_local_turn_receives_complete_large_initial_presentation(
    tmp_path: Path, overfull_followup: bool
) -> None:
    package = "services/data_collection/packages/application/python/source_distribution"
    if overfull_followup:
        package = "/".join([package] * 16)
    suite = (
        "tests/integration/repository_observation/consumers/native_provider/"
        "qualified_evidence/independent_membership_checks"
    )
    files = {
        f"{package}/src/app/owners.py": b"def needle():\n    return 1\n",
        f"{package}/src/app/service.py": (
            b"from .owners import needle\n\ndef behavior():\n    return needle()\n"
        ),
    }
    for i in range(8):
        files[f"{package}/{suite}/test_collection_{i}.py"] = (
            f"from app.owners import needle\n\ndef test_behavior_{i}():\n    assert needle() == 1\n"
        ).encode()
    initial = None
    prompts = []

    def runner(*args: str, **kwargs: Any) -> CommandResult:
        nonlocal initial
        if args[0] != "ollama":
            result = _native_reply(args, kwargs)
            if args[args.index("--tool") + 1] == "task_evidence":
                initial = json.loads(result.stdout)
            return result
        reply = ""
        if args[1] == "run":
            prompts.append(kwargs["input_data"].decode("utf-8"))
            reply = json.dumps(
                {"tool": "list_paths"}
                if len(prompts) == 1
                else {"decision": "finish", "summary": "Reviewed the repository evidence"}
            )
        return CommandResult(argv=args, stdout=reply, stderr="", returncode=0)

    _, step, process, runtime = _case(tmp_path, "local-model-tools", runner, repository_files=files)
    if overfull_followup:
        with pytest.raises(FleetPlanInvalid, match="prompt with repository evidence exceeds"):
            _execute_typed_step(tmp_path, step, process, runtime, attempt_number=1)
        assert len(prompts) == 1
    else:
        outcome = _execute_typed_step(tmp_path, step, process, runtime, attempt_number=1)
        assert outcome.returncode == 0
        assert len(prompts) == 2
    assert initial is not None
    for prompt in prompts:
        encoded = prompt.split("\n", 2)[1]
        assert 6_000 < len(encoded) < len(prompt) <= MAX_LOCAL_MODEL_CONTEXT_CHARS
        disclosure = json.loads(encoded)
        assert disclosure["presentation"] == initial["presentation"]
        assert disclosure["capture_identity"] == initial["capture_identity"]
        assert (
            disclosure["presentation"]["source_identities"]["evidence_packet_identity"]
            == initial["evidence"]["evidence_packet_identity"]
        )
