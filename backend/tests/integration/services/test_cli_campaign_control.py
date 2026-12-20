"""Cross-process control of an original supervised workflow at a committed decision."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from oh_goon.runtime.goon_templates import GoonTemplateStore
from tests.factories.agent_review import agent_review_case
from tests.integration.services.test_agent_provider_failover import _provider
from tests.integration.services.test_cli_workflow_lifecycle import (
    _cli,
    _database_snapshot,
    _environment,
)

pytestmark = [
    pytest.mark.process,
    pytest.mark.skipif(sys.platform != "linux", reason="Supervision requires Linux procfs"),
]
_ID = "controlled-review"

# Gate only the gap after the actual review decision commit. All subsequent
# controls run as unmodified standalone CLI processes against the same state.
_CONTROLLER = """
import os, sys
from oh_goon.cli import main
from oh_goon.runtime.journal import Journal

commit = Journal.commit_agent_campaign_decision
def at_selection(self, decision):
    result = commit(self, decision)
    if decision.next_phase == 'verification':
        os.write(int(sys.argv[1]), b'R')
        if sys.argv[2] == 'restart':
            os._exit(87)
        assert os.read(0, 1) == b'G'
    return result
Journal.commit_agent_campaign_decision = at_selection
observe = Journal.agent_campaign_control
def acknowledge_pause(self, campaign_id):
    receipt = observe(self, campaign_id)
    if receipt and receipt.action == 'pause':
        Journal.agent_campaign_control = observe
        os.write(int(sys.argv[1]), b'P')
    return receipt
Journal.agent_campaign_control = acknowledge_pause
raise SystemExit(main(sys.argv[3:]))
"""


def _control(cut: dict[str, Any], action: str, request_id: str) -> tuple[str, ...]:
    return (
        "runs",
        "campaign-control",
        _ID,
        action,
        "--expected-revision",
        str(cut["revision"]),
        "--authority-token",
        cut["authority_token"],
        "--request-id",
        request_id,
        "--json",
    )


@pytest.mark.parametrize("scenario", ["restart", "changed", "cancel"])
def test_cli_controls_one_pending_verification_across_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    with _provider("primary", "clean", monkeypatch) as provider:
        state = tmp_path / "state"
        state.mkdir()
        env = _environment(state)
        workflow = tmp_path / "workflow"
        _, path, repo, options = agent_review_case(workflow)
        candidate = repo / "code.txt"
        candidate.write_text("repaired\n")
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        (state / "league.yml").write_text(yaml.safe_dump({"version": 1, "folders": [str(repo)]}))
        plan = yaml.safe_load(
            GoonTemplateStore().source("agents/agentic-review-repair-loop").content
        )
        plan.pop("inputs")
        plan["execution"] = {"purpose": "verification"}
        plan["goons"] = [
            edge for i, edge in enumerate(plan["goons"]) if i == 0 or edge["phase"] != "review"
        ]
        path.write_text(yaml.safe_dump(plan, sort_keys=False))
        connection = provider.connection
        catalog = state / "providers.json"
        catalog.write_text(
            json.dumps(
                {
                    "providers": {
                        connection.provider_name: connection.provider.model_dump(mode="json")
                    },
                    "models": {connection.profile: connection.selection.model_dump(mode="json")},
                }
            )
        )
        env["OH_GOON_PROVIDERS_FILE"] = str(catalog)
        (workflow / "run.yml").write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "source": {"kind": "file-plan", "path": path.name},
                    "target": {"repository": str(repo)},
                    "inputs": options["inputs"],
                    "agent": {
                        "model_profile": connection.profile,
                        "acceptance": "agentic-review",
                        "repository_root": str(repo.parent),
                        "skill_root": ".",
                    },
                    "repair": {
                        "review_passes": 2,
                        "write_roots": ["code.txt"],
                        "timeout_seconds": 240,
                        "step_timeout_seconds": 30,
                    },
                }
            )
        )

        def command(*args: str, expected: int = 0) -> dict[str, Any]:
            payload: dict[str, Any] = json.loads(_cli(env, tmp_path, *args, expected=expected))
            assert payload["_cli"]["exit_code"] == expected
            return payload

        command("workflow", "prepare", str(workflow), "--json")
        lock = (workflow / "goon.lock").read_bytes()
        launch = ("run", str(workflow), "--authorize-repair", "--supervise-repair", _ID, "--json")
        inspect = ("runs", "campaign", _ID)
        ready, signal = os.pipe()
        with (
            os.fdopen(ready, "rb") as reader,
            os.fdopen(signal, "wb") as writer,
            tempfile.TemporaryFile() as output,
            subprocess.Popen(
                [sys.executable, "-I", "-c", _CONTROLLER, str(signal), scenario, *launch],
                pass_fds=(signal,),
                cwd=tmp_path,
                env=env,
                stdin=subprocess.PIPE,
                stdout=output,
            ) as controller,
        ):
            writer.close()
            try:
                assert select.select([reader], [], [], 120)[0], "Controller missed decision cut"
                assert reader.read(1) == b"R", "Controller exited before selecting verification"
                if scenario == "restart":
                    assert controller.wait(timeout=10) == 87
                assert len(provider.calls) == 1
                database = Path(env["OH_GOON_DB"])
                before = _database_snapshot(database)
                original = command(*inspect, "--json")
                assert [r["phase"] for r in original["runs"]] == ["review"]
                cut = original["operator"]
                assert cut["state"] == "running" and set(cut["allowed_actions"]) == {
                    "pause",
                    "cancel",
                }
                assert _database_snapshot(database) == before

                pause = _control(cut, "pause", "first")
                receipt = command(*pause)
                assert receipt["request_id"] == "first" and receipt["revision"] > cut["revision"]
                if scenario != "restart":
                    assert controller.stdin is not None
                    controller.stdin.write(b"G")
                    controller.stdin.close()
                    assert select.select([reader], [], [], 30)[0], "Controller missed pause"
                    assert reader.read(1) == b"P"
                recorded = _database_snapshot(database)
                preview = command(*inspect, "--operator-only", "--json")
                assert preview["schema"] == "oh-goon.campaign-operator/v1"
                assert preview["campaign_id"] == _ID and preview["intent"] == original["intent"]
                assert "runs" not in preview and "decision_history" not in preview
                assert _database_snapshot(database) == recorded
                paused = preview["operator"]
                assert paused["state"] == "paused" and paused["revision"] == receipt["revision"]
                assert set(paused["allowed_actions"]) == {"resume", "cancel"}
                assert paused["remaining_runs"] == cut["remaining_runs"]
                assert paused["remaining_seconds"] < cut["remaining_seconds"]
                if scenario == "restart":
                    assert command(*pause) == receipt
                    command(*_control(cut, "cancel", "stale"), expected=2)
                    wrong_token = {**paused, "authority_token": "0" * 64}
                    command(*_control(wrong_token, "resume", "invalid-token"), expected=2)
                    command(*_control(paused, "resume", "first"), expected=2)
                    text = _cli(env, tmp_path, *inspect, "--operator-only")
                    assert "State: paused" in text and "Available controls: resume, cancel" in text
                    assert "Remaining:" in text and "Next action:" in text
                    assert "Write roots:" in text and "Maximum Runs:" in text
                    assert _database_snapshot(database) == recorded

                if scenario == "changed":
                    candidate.write_text("unreviewed\n")
                action = "cancel" if scenario == "cancel" else "resume"
                result = command(*_control(paused, action, "second"))
                assert result["action"] == action and result["revision"] > paused["revision"]
                if scenario == "restart":
                    # Resume grants no independent launch or fresh budget.
                    idle = command(*inspect, "--json")
                    assert idle["runs"] == original["runs"] and len(provider.calls) == 1
                    terminal = command(*launch)
                    assert terminal["converged"] and len(terminal["attempts"]) == 2
                else:
                    assert controller.wait(timeout=90) == (130 if scenario == "cancel" else 1)
                    output.seek(0)
                    terminal = json.loads(output.read(65537))
                    expected = "cancelled" if scenario == "cancel" else "source_changed"
                    assert terminal["stop_reason"] == expected and not terminal["converged"]
                    assert terminal["admitted_run_ids"] == [_ID]
            finally:
                if controller.poll() is None:
                    controller.kill()
                    controller.wait(timeout=10)

        final = command(*inspect, "--json")["operator"]
        assert final["state"] == "stopped" and not final["allowed_actions"]
        assert final["authority_token"] is None
        assert [control["request_id"] for control in final["controls"]] == ["first", "second"]
        assert len(provider.calls) == 1
        assert (workflow / "goon.lock").read_bytes() == lock
