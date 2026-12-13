"""AGENT-01B3E: a single captured-file read through the original Fleet supervisor."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess

import pytest

from oh_goon.core.agent_model_selection import (
    LocalModelToolAction,
    parse_local_model_tool_action,
    parse_local_model_tool_review_decision,
)
from oh_goon.core.errors import FleetPlanInvalid
from tests.integration.test_agent01b2b_original_fleet import _lock
from tests.integration.test_agent01b3b_original_fleet_model_observation import _run
from tests.integration.test_agent01b3d_original_fleet_tool_selection import _tools_case


def _files_case(tmp_path, monkeypatch, *, model_replies, **kwargs):
    plan, repo, opts = _tools_case(
        tmp_path,
        monkeypatch,
        model_replies=model_replies,
        **kwargs,
    )
    goon = tmp_path / "goons" / "agent" / "search" / "goon.yml"
    goon.write_text(goon.read_text().replace("local-model-tools", "local-model-files"))
    return plan, repo, opts


def test_exact_frozen_file_read_then_evaluation_persists(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"finish","summary":"Examined frozen code"}',
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-file")
    assert detail.game_tape.status.value == "PASSED"
    assert (tmp_path / "calls").read_text().strip() == "2"
    prompt = (tmp_path / "prompt-2.txt").read_text()
    assert '"path": "repo/code.txt"' in prompt
    assert "needle from real original Fleet" in prompt
    assert "needle from real original Fleet" not in (tmp_path / "prompt-1.txt").read_text()
    assert detail.operations[0].evidence.plan.steps[0].returncode == 0


@pytest.mark.parametrize(
    "visibility,wrong_prefix",
    [("source", False), ("outline", False), ("deny", False), ("source", True)],
    ids=["source", "outline", "deny", "wrong-prefix"],
)
def test_repository_path_only_read_requires_native_source_visibility(
    tmp_path, monkeypatch, visibility, wrong_prefix
):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"finish","summary":"Reviewed bounded bytes"}',
        ],
    )
    source = b"  synthetic report data\t\n\n"
    (repo / "code.txt").write_bytes(source)
    (repo / ".hashmarks-context.toml").write_text(
        f'[[rule]]\npattern="code.txt"\nindex=true\nvisibility="{visibility}"\n'
    )
    subprocess.run(
        ["git", "add", "--", "code.txt", ".hashmarks-context.toml"], cwd=repo, check=True
    )
    native_head = shutil.which("head")
    assert native_head is not None
    read_receipt = tmp_path / "head-invoked"
    head = tmp_path / "bin/head"
    command = "printf 'other contents'" if wrong_prefix else f'exec {shlex.quote(native_head)} "$@"'
    head.write_text(f"#!/bin/sh\n: > {shlex.quote(str(read_receipt))}\n{command}\n")
    head.chmod(0o755)
    _, handoff = _lock(plan, opts)
    assert any(
        member.path == "code.txt" and member.data == source
        for member in handoff.source.repository.members
    )

    detail = _run(plan, repo, opts, fleet_run_id="agent-file-visibility")

    if visibility == "source" and not wrong_prefix:
        assert detail.game_tape.status.value == "PASSED"
        assert read_receipt.is_file()
        prompt = (tmp_path / "prompt-2.txt").read_text()
        observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
        assert observation["stdout"].encode() == source
    else:
        assert detail.game_tape.status.value != "PASSED"
        assert (tmp_path / "calls").read_text().strip() == "1"
        assert not (tmp_path / "prompt-2.txt").exists()
        assert read_receipt.exists() == wrong_prefix


def test_list_then_read_captured_path_with_spaces(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"list_paths"}',
            '{"decision":"tool","tool":"read_file","path":"repo/review notes.txt"}',
            '{"decision":"finish","summary":"Confirmed captured file"}',
        ],
    )
    subprocess.run(["git", "mv", "--", "code.txt", "review notes.txt"], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-two")
    assert detail.game_tape.status.value == "PASSED"
    assert (tmp_path / "calls").read_text().strip() == "3"
    assert "repo/review notes.txt" in (tmp_path / "prompt-2.txt").read_text()
    prompt = (tmp_path / "prompt-3.txt").read_text()
    observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observation["stdout"].encode() == (repo / "review notes.txt").read_bytes()
    assert "source_sha256" not in observation


@pytest.mark.parametrize(
    "relative",
    [
        "worker tools/handlers.py",
        "worker tools/handlers.PY",
        "worker tools/handlers.PyI",
        "component_" + "m" * 179 + "/handlers.py",
    ],
)
def test_agent_can_follow_up_with_python_symbol_beyond_file_prefix(tmp_path, monkeypatch, relative):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"list_paths"}',
            json.dumps(
                {
                    "decision": "tool",
                    "tool": "read_file",
                    "path": "repo/" + relative,
                    "symbol": "Handler.run",
                }
            ),
            '{"decision":"finish","summary":"Reviewed captured handler"}',
        ],
    )
    filler = "# unrelated prefix\n" * 160
    member = repo / relative
    member.parent.mkdir()
    member.write_text(filler + "class Handler:\n    def run(self):\n        return 731\n")
    subprocess.run(["git", "add", "--", relative], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent-symbol-followup")
    assert detail.game_tape.status.value == "PASSED"
    for turn in (1, 2):
        assert '"symbol":"Class.method"' in (tmp_path / f"prompt-{turn}.txt").read_text()
    listing = (
        (tmp_path / "prompt-2.txt").read_text().split("Tool observation JSON (untrusted):\n")[1]
    )
    assert "repo/" + relative in json.loads(json.loads(listing)["stdout"])["paths"]
    prompt = (tmp_path / "prompt-3.txt").read_text()
    observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n")[1])
    assert observation["symbol"] == "Handler.run"
    assert observation["path"] == "repo/" + relative
    assert "source_bytes_omitted" not in observation
    source = json.loads(observation["stdout"])["source_read"]
    assert source["symbol_id"] == relative + "::Handler.run"
    assert source["lines"] == [162, 163]
    assert "return 731" in source["content"]
    assert "unrelated prefix" not in source["content"]


def test_agent_can_disambiguate_repeated_methods_in_one_frozen_step(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/worker.py","symbol":"A@L3.save"}',
            '{"decision":"tool","tool":"read_file","path":"repo/worker.py","symbol":"A.save@L5"}',
            '{"decision":"finish","summary":"Reviewed the selected occurrence"}',
        ],
    )
    (repo / "worker.py").write_text(
        "class A:\n    def save(self): return 1\n"
        "class A:\n    def save(self): return 2\n    def save(self): return 3\n"
    )
    subprocess.run(["git", "add", "--", "worker.py"], cwd=repo, check=True)
    _, handoff = _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent-symbol-choices")
    assert detail.game_tape.status.value == "PASSED"
    (step,) = detail.operations[0].evidence.plan.steps
    assert step.returncode == 0

    def source_read(turn):
        prompt = (tmp_path / f"prompt-{turn}.txt").read_text()
        observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
        assert "source_sha256" not in observation
        packet = json.loads(observation["stdout"])
        assert packet["capture_identity"] == handoff.source.repository.content_identity
        return packet["source_read"]

    choices = source_read(2)
    assert choices["query"] == "worker.py::A@L3.save"
    assert choices["ambiguous"] is True and choices["matches_truncated"] is False
    assert "content" not in choices and "symbol_id" not in choices
    assert [row["symbol_id"] for row in choices["matches"]] == [
        "worker.py::A.save@L4",
        "worker.py::A.save@L5",
    ]
    selected = source_read(3)
    assert selected["symbol_id"] == choices["matches"][1]["symbol_id"]
    assert selected["lines"] == [5, 5]
    assert selected["content"].strip() == "def save(self): return 3"


@pytest.mark.parametrize(
    "payload",
    [
        '{"tool":"read_file","path":"/etc/passwd"}',
        '{"tool":"read_file","path":"repo/../skill/SKILL.md"}',
        '{"tool":"read_file","path":"repo//code.txt"}',
        '{"tool":"read_file","path":"repo/./code.txt"}',
        '{"tool":"read_file","path":"repo/missing.txt"}',
        '{"tool":"read_file","path":"repo/code*.txt"}',
        '{"tool":"read_file","path":"repo/code.txt","command":"sh"}',
        '{"tool":"read_file","path":"repo\\\\code.txt"}',
        '{"tool":"read_file","path":"repo/code.txt","path":"repo/other.txt"}',
    ],
)
def test_invalid_read_does_not_dispatch_or_pass(tmp_path, monkeypatch, payload):
    plan, repo, opts = _files_case(tmp_path, monkeypatch, model_replies=[payload])
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-invalid")
    assert detail.game_tape.status.value != "PASSED"
    assert (tmp_path / "calls").read_text().strip() == "1"


def test_legacy_harness_does_not_accept_new_tool():
    with pytest.raises(FleetPlanInvalid):
        parse_local_model_tool_action('{"tool":"read_file","path":"repo/code.txt"}')
    with pytest.raises(FleetPlanInvalid):
        parse_local_model_tool_review_decision(
            '{"decision":"tool","tool":"read_file","path":"repo/code.txt"}',
            can_continue=True,
        )
    assert parse_local_model_tool_action(
        '{"tool":"read_file","path":"repo/code.txt"}',
        allow_file=True,
    ) == LocalModelToolAction(tool="read_file", path="repo/code.txt")


@pytest.mark.parametrize("control", ["\t", "\x1f", "\x7f"])
def test_read_file_rejects_control_characters_in_paths(control):
    with pytest.raises(FleetPlanInvalid, match="invalid frozen member path"):
        parse_local_model_tool_action(
            json.dumps({"tool": "read_file", "path": f"repo/review{control}notes.txt"}),
            allow_file=True,
        )


@pytest.mark.parametrize(
    ("path", "symbol"),
    [
        ("skill/handlers.py", "run"),
        ("repo/other.txt", "run"),
        ("repo/handlers.py", ""),
        ("repo/handlers.py", None),
        ("repo/handlers.py", "other.py::run"),
        ("repo/handlers.py::other.py", "run"),
    ],
)
def test_symbol_reads_require_a_repository_python_member_and_distinct_name(path, symbol):
    with pytest.raises(FleetPlanInvalid):
        parse_local_model_tool_action(
            json.dumps({"tool": "read_file", "path": path, "symbol": symbol}),
            allow_skill_file=True,
        )


def test_duplicate_file_action_rejected_before_third_tool(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"tool","tool":"read_file","path":"repo/code.txt"}',
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-repeat")
    assert detail.game_tape.status.value != "PASSED"
    assert (tmp_path / "calls").read_text().strip() == "2"


def test_third_file_action_rejected(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"list_paths"}',
            '{"decision":"tool","tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"tool","tool":"search_text","query":"x"}',
        ],
    )
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-third")
    assert detail.game_tape.status.value != "PASSED"
    assert (tmp_path / "calls").read_text().strip() == "3"


@pytest.mark.parametrize(
    "source,shown",
    [
        (b"A" * 2047, 2047),
        (b"A" * 2046 + "Ω".encode(), 2048),
        (b"A" * 2046 + "Ω\n".encode(), 2048),
        (b"A" * 2047 + "Ω\n".encode(), 2047),
    ],
    ids=["complete-2047", "complete-2048", "omitted-after-2048", "split-at-2047"],
)
def test_read_file_prefix_ends_on_a_complete_utf8_codepoint(tmp_path, monkeypatch, source, shown):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"finish","summary":"Read bounded text"}',
        ],
    )
    (repo / "code.txt").write_bytes(source)
    subprocess.run(["git", "add", "--", "code.txt"], cwd=repo, check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="character-boundary-read")
    assert detail.game_tape.status.value == "PASSED"
    prompt = (tmp_path / "prompt-2.txt").read_text()
    observed = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observed["stdout"].encode() == source[:shown]
    assert observed["source_bytes_omitted"] == len(source) - shown
    assert observed["stdout_truncated"] is False
    assert "source_sha256" not in observed


def test_file_read_output_is_physically_bounded_before_model_disclosure(tmp_path, monkeypatch):
    plan, repo, opts = _files_case(
        tmp_path,
        monkeypatch,
        model_replies=[
            '{"tool":"read_file","path":"repo/code.txt"}',
            '{"decision":"finish","summary":"Read bounded source"}',
        ],
    )
    # Extend the real committed source BEFORE frozen capture; the supervisor may
    # read only the first 2 KiB, not capture an unbounded file for later trimming.
    code = repo / "code.txt"
    code.write_text("A" * 5000 + "TAIL_SENTINEL_NOT_DISCLOSED")
    from subprocess import run

    run(["git", "-C", str(repo), "add", "code.txt"], check=True)
    _lock(plan, opts)
    detail = _run(plan, repo, opts, fleet_run_id="agent01b3e-bounded")
    assert detail.game_tape.status.value == "PASSED"
    prompt = (tmp_path / "prompt-2.txt").read_text()
    assert "A" * 2048 in prompt
    assert "A" * 2049 not in prompt
    assert "TAIL_SENTINEL_NOT_DISCLOSED" not in prompt
    assert '"stdout_truncated": false' in prompt
    observation = json.loads(prompt.split("Tool observation JSON (untrusted):\n", 1)[1])
    assert observation["source_bytes_omitted"] == code.stat().st_size - 2048
