"""AGENT-01B3I: immutable proposal evidence, never repository mutation."""

from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from tests.integration.test_agent01b2b_original_fleet import _lock
from tests.integration.test_agent01b3b_original_fleet_model_observation import (
    _observe_model_stdout,
    _run,
)
from tests.integration.test_agent01b3g_bounded_skill_loop import _bounded_agent_case

_ORIGINAL = b"needle from real original Fleet\n"
_DIGEST = hashlib.sha256(_ORIGINAL).hexdigest()


def _payload(**overrides):
    value = {
        "decision": "propose",
        "path": "repo/code.txt",
        "source_sha256": _DIGEST,
        "replacement": "revised content proposed, not applied\n",
        "summary": "Suggest changing code.txt",
    }
    value.update(overrides)
    return json.dumps(value)


def _case(tmp_path, monkeypatch, *, model_replies):
    plan, repo, opts, _ = _bounded_agent_case(
        tmp_path, monkeypatch, model_replies=model_replies, proposal=True
    )
    return plan, repo, opts


@pytest.mark.parametrize(
    "name, extra",
    [("handlers.py", {"symbol": "run"}), ("a" * 193 + ".py", {})],
    ids=["symbol-only", "path-over-200"],
)
def test_read_outside_whole_file_proposal_scope_does_not_supply_a_digest(
    tmp_path, monkeypatch, name, extra
):
    path = "repo/" + name
    original = "def run():\n    return 17\n\nOTHER = 93\n"
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            json.dumps({"tool": "read_file", "path": path, **extra}),
            _payload(path=path, source_sha256=hashlib.sha256(original.encode()).hexdigest()),
        ],
    )
    (repo / name).write_text(original)
    subprocess.run(["git", "add", "--", name], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="symbol-read-proposal")
    assert detail.game_tape.status.value != "PASSED"
    prompt = (tmp_path / "prompt-2.txt").read_text()
    observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observation["path"] == path
    assert "return 17" in observation["stdout"]
    assert "source_sha256" not in observation
    assert (repo / name).read_text() == original


def test_proposal_is_durable_evidence_but_repository_stays_unchanged(tmp_path, monkeypatch):
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            _payload(),
        ],
    )
    observe_stdout = _observe_model_stdout(tmp_path, monkeypatch)
    frozen, handoff = _lock(plan, opts)
    assert frozen.steps[0].workload.harness == handoff.harness == "local-model-proposal"
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3i-proposal")
    assert detail.game_tape.status.value == "PASSED"
    assert (repo / "code.txt").read_bytes() == _ORIGINAL
    assert (tmp_path / "calls").read_text().strip() == "2"
    assert "propose" in (tmp_path / "prompt-2.txt").read_text()
    stdout = observe_stdout(detail)
    assert "Agent proposal only; no repository mutation" in stdout
    receipt = json.loads(stdout.splitlines()[-1])
    assert receipt == {
        "schema": "agent-patch-proposal-v1",
        "handoff_identity": handoff.handoff_identity,
        "path": "repo/code.txt",
        "source_sha256": _DIGEST,
        "replacement": "revised content proposed, not applied\n",
        "summary": "Suggest changing code.txt",
    }
    assert (
        detail.operations[0].evidence.plan.steps[0].stdout_evidence.sha256
        == hashlib.sha256(stdout.encode()).hexdigest()
    )


@pytest.mark.parametrize(
    "original",
    ["first Ω \t\r\nsecond \t\r\n\r\n".encode(), b"A" * 2046 + "Ω".encode()],
    ids=["whitespace", "exact-byte-boundary"],
)
def test_complete_file_observation_supplies_exact_text_and_digest_across_turns(
    tmp_path, monkeypatch, original
):
    digest = hashlib.sha256(original).hexdigest()
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"tool","tool":"list_paths"}',
            _payload(source_sha256=digest),
        ],
    )
    (repo / "code.txt").write_bytes(original)
    subprocess.run(["git", "add", "--", "code.txt"], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="exact-file-proposal")
    assert detail.game_tape.status.value == "PASSED"
    prompt = (tmp_path / "prompt-2.txt").read_text()
    observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observation["stdout"].encode() == original
    assert observation["source_sha256"] == digest
    assert observation["source_bytes_omitted"] == 0
    prompt = (tmp_path / "prompt-3.txt").read_text()
    _, previous = prompt.split("Previous tool observations (untrusted, short excerpts):\n", 1)
    history, current = previous.split("Tool observation JSON (untrusted):\n", 1)
    prior = json.loads(history)[0]
    assert prior["source_sha256"] == digest
    assert prior["source_bytes_omitted"] == 0
    assert prior["stdout_excerpt"] == original.decode()[:350]
    assert prior["stdout_chars_omitted"] == max(0, len(original.decode()) - 350)
    assert "source_sha256" not in json.loads(current)
    assert (repo / "code.txt").read_bytes() == original


@pytest.mark.parametrize(
    ("original", "prefix"),
    [
        (b"a" * 2049, b"a" * 2048),
        (b"a" * 2047 + "Ω".encode() + b"\n", b"a" * 2047),
        (b"invalid UTF-8: \xff\n", None),
        (b"a" * 2047 + b"\xe2\x82X", None),
    ],
    ids=["prefix", "split-character", "binary", "invalid-at-boundary"],
)
def test_incomplete_or_non_text_read_cannot_authorize_proposal(
    tmp_path, monkeypatch, original, prefix
):
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            _payload(source_sha256=hashlib.sha256(original).hexdigest()),
        ],
    )
    (repo / "code.txt").write_bytes(original)
    subprocess.run(["git", "add", "--", "code.txt"], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="ineligible-file-proposal")
    assert detail.game_tape.status.value != "PASSED"
    prompt = tmp_path / "prompt-2.txt"
    if prefix is None:
        assert not prompt.exists(), "Invalid source text must not be presented as a valid read"
    else:
        observation = json.loads(
            prompt.read_text().split("Tool observation JSON (untrusted):\n", 1)[1]
        )
        assert observation["stdout"].encode() == prefix
        assert observation["source_bytes_omitted"] == len(original) - len(prefix)
        assert "source_sha256" not in observation
    assert (repo / "code.txt").read_bytes() == original


@pytest.mark.parametrize(
    "reply",
    [
        _payload(source_sha256="0" * 64),
        _payload(path="repo/missing.txt"),
        _payload(path="/etc/passwd"),
        _payload(replacement=""),
        _payload(replacement="needle from real original Fleet\n"),
        _payload(replacement="x" * 2050),
        _payload(summary="line\nbreak"),
        _payload(command="rm -rf repo"),
        '{"decision":"propose","path":"repo/code.txt","path":"repo/other","source_sha256":"'
        + _DIGEST
        + '","replacement":"abc","summary":"ok"}',
    ],
)
def test_invalid_model_proposal_never_becomes_pass_or_mutation(tmp_path, monkeypatch, reply):
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            reply,
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3i-invalid")
    assert detail.game_tape.status.value != "PASSED"
    assert (repo / "code.txt").read_bytes() == _ORIGINAL
    assert (tmp_path / "calls").read_text().strip() == "2"


def test_cannot_propose_unread_file_after_listing(tmp_path, monkeypatch):
    plan, repo, opts = _case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"list_paths"}',
            _payload(),
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3i-unread")
    assert detail.game_tape.status.value != "PASSED"
    assert (repo / "code.txt").read_bytes() == _ORIGINAL


def test_other_harness_retains_previous_model_protocol(tmp_path, monkeypatch):
    plan, repo, opts, _ = _bounded_agent_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            _payload(),
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3i-older")
    assert detail.game_tape.status.value != "PASSED"
    assert (repo / "code.txt").read_bytes() == _ORIGINAL
