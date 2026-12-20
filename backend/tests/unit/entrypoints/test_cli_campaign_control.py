"""Campaign control rejects ambiguous approval and never boots application state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from oh_goon.cli import main

_CONTROL = ["runs", "campaign-control", "review-42", "pause"]
_REVISION = ["--expected-revision", "7"]
_TOKEN = ["--authority-token", "a" * 64]
_REQUEST = ["--request-id", "id-1"]


def _forbidden(*_args: object, **_kwargs: object) -> None:
    pytest.fail("A control request opened unapproved state or started the runtime")


@pytest.mark.parametrize(
    "arguments",
    [
        [*_TOKEN, *_REQUEST],
        [*_REVISION, *_REQUEST],
        [*_REVISION, *_TOKEN],
        [*_REVISION, *_TOKEN, *_REQUEST, *_TOKEN],
        [*_REVISION, *_TOKEN, *_REQUEST, *_REQUEST],
        [*_REVISION, *_TOKEN, *_REQUEST, "--expected-revision", "8"],
        [*_REVISION, *_REQUEST, "--authority-token", "PRIVATE_VALUE"],
        [*_REVISION, *_TOKEN, "--request-id", "../PRIVATE_VALUE"],
        [*_REVISION, *_TOKEN, "--request-id", "a" * 97],
        [*_REVISION, *_TOKEN, "--req", "id-1"],
        [*_REVISION, *_TOKEN, *_REQUEST, "--last"],
        ["--expected-revision", "0", *_TOKEN, *_REQUEST],
    ],
)
def test_requires_exact_reviewed_request_before_opening_state(
    arguments: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("oh_goon.cli._build_application_runtime", _forbidden)
    monkeypatch.setattr("oh_goon.cli_campaign_control.existing_run_database_path", _forbidden)
    assert main([*_CONTROL, *arguments, "--json"]) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["code"] in {"CLI_ARGUMENTS_INVALID", "CAMPAIGN_CONTROL_INVALID"}
    assert "PRIVATE_VALUE" not in output.out + output.err


@pytest.mark.parametrize("existing", [False, True])
def test_control_never_initializes_missing_or_empty_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    existing: bool,
) -> None:
    database = tmp_path / "state" / "runtime.sqlite"
    if existing:
        database.parent.mkdir()
        database.touch()
    monkeypatch.setenv("OH_GOON_DB", str(database))
    monkeypatch.setattr("oh_goon.cli._build_application_runtime", _forbidden)
    assert main([*_CONTROL, *_REVISION, *_TOKEN, *_REQUEST, "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert "runs campaign ID --json" in result["safe_next_action"]
    if existing:
        assert database.read_bytes() == b""
    else:
        assert not database.parent.exists()


def test_operator_only_recovers_exact_preview_when_history_exceeds_json_limit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from oh_goon.cli_result import MAX_CLI_JSON_BYTES

    reads: list[str] = []
    intent = {"write_roots": ["src"], "budget": {"max_attempts": 2}, "scope_identity": "scope"}
    operator = {"revision": 7, "authority_token": _TOKEN[1], "allowed_actions": ["cancel"]}

    def observe(identity: str) -> dict[str, object]:
        reads.append(identity)
        return {
            "campaign_id": "review-42",
            "journal_revision": 9,
            "result": "incomplete",
            "operator": operator,
            "intent": intent,
            "controller_result": {"stop_reason": None},
            "runs": [{"evidence": "X" * MAX_CLI_JSON_BYTES}],
        }

    def runtime(*, startup_purpose: str, **_kwargs: object) -> SimpleNamespace:
        if startup_purpose != "observation":
            pytest.fail("A preview requested mutable runtime state")
        return SimpleNamespace(
            runs=SimpleNamespace(agent_campaign=observe, control_agent_campaign=_forbidden),
            plans=SimpleNamespace(repair=_forbidden),
            shutdown=lambda **_kwargs: None,
        )

    monkeypatch.setattr("oh_goon.cli._build_application_runtime", runtime)
    monkeypatch.setattr("oh_goon.cli_campaign_control.existing_run_database_path", _forbidden)
    command = ["runs", "campaign", "linked-child", "--json"]
    assert main(command) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "CLI_OUTPUT_LIMIT_EXCEEDED"
    assert main([*command, "--operator-only"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["campaign_id"] == "review-42" and preview["journal_revision"] == 9
    assert preview["intent"] == intent and preview["operator"] == operator
    assert "runs" not in preview and reads == ["linked-child", "linked-child"]
