"""Explicit direct-provider authorization through the public locked workflow command."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from oh_goon.cli import main
from oh_goon.core.models.agent_repair import AgentRepairResult, AgentRepairStopReason
from tests.factories.agent_review import agent_review_case

_SUPERVISE = ["--authorize-repair", "--supervise-repair", "review-42"]
_ALTERNATE = "--failover-provider"


@pytest.fixture
def workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _, plan, repository, options = agent_review_case(tmp_path)
    subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
    league = tmp_path / "league.yml"
    league.write_text(yaml.safe_dump({"version": 1, "folders": [str(repository)]}))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(league))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state/runtime.sqlite"))
    providers = tmp_path / "providers.json"
    monkeypatch.setenv("OH_GOON_PROVIDERS_FILE", str(providers))
    names = ("primary", "second", "third", "fourth", "fifth")
    providers.write_text(
        json.dumps(
            {
                "default_model": "fifth-review",
                "providers": {
                    name: {
                        "api": "openai-chat-completions",
                        "base_url": f"https://{name}.example/v1",
                        "api_key_env": f"{name}_KEY",
                    }
                    for name in names
                },
                "models": {
                    f"{name}-review": {"provider": name, "model": f"synthetic/{name}"}
                    for name in names
                },
            }
        )
    )
    workflow = tmp_path / "run.yml"
    workflow.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "file-plan", "path": plan.name},
                "target": {"repository": str(repository)},
                "inputs": options["inputs"],
                "agent": {
                    "model_profile": "primary-review",
                    "acceptance": "agentic-review",
                    "repository_root": str(repository.parent),
                    "skill_root": ".",
                },
                "repair": {
                    "review_passes": 2,
                    "write_roots": ["code.txt"],
                    "timeout_seconds": 60,
                    "step_timeout_seconds": 20,
                },
            }
        )
    )
    return workflow


def test_one_catalog_cut_transports_only_the_explicit_order_to_repair(
    workflow: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["workflow", "prepare", str(workflow), "--json"]) == 0
    capsys.readouterr()
    lock = workflow.with_name("goon.lock").read_bytes()
    calls: list[dict[str, Any]] = []

    def capture(plan: Path, **options: Any) -> AgentRepairResult:
        calls.append(options)
        return AgentRepairResult(
            options["fleet_run_id"], options["budget"], AgentRepairStopReason.REVIEW_INCOMPLETE, ()
        )

    def build(**_kwargs: Any) -> SimpleNamespace:
        # A late catalog replacement cannot select a different recipient.
        workflow.with_name("providers.json").write_text("{}")
        return SimpleNamespace(
            plans=SimpleNamespace(require_cli_plan_preparation=lambda _: None, repair=capture),
            shutdown=lambda **_: None,
        )

    monkeypatch.setattr("oh_goon.cli._build_application_runtime", build)
    monkeypatch.setenv("second_KEY", "DO_NOT_RETAIN_CREDENTIAL")
    assert (
        main(
            [
                "run",
                str(workflow),
                *_SUPERVISE,
                _ALTERNATE,
                "third:third-review",
                _ALTERNATE,
                "second:second-review",
                "--json",
            ]
        )
        == 1
    )
    (selection,) = calls
    assert selection["automatic_recovery"] is True
    assert selection["fleet_run_id"] == "review-42"
    assert selection["agent_connection"].profile == "primary-review"
    assert [
        (route.provider_name, route.profile) for route in selection["failover_connections"]
    ] == [("third", "third-review"), ("second", "second-review")]
    assert "DO_NOT_RETAIN_CREDENTIAL" not in repr(selection) + capsys.readouterr().out
    assert workflow.with_name("goon.lock").read_bytes() == lock


@pytest.mark.parametrize(
    "flags",
    [
        ["--authorize-repair", _ALTERNATE, "second:second-review"],
        ["--supervise-repair", "review-42", _ALTERNATE, "second:second-review"],
        [*_SUPERVISE, _ALTERNATE, "second"],
        [*_SUPERVISE, _ALTERNATE, "second:third-review"],
        [*_SUPERVISE, _ALTERNATE, "second:PRIVATE_UNKNOWN"],
        [*_SUPERVISE, _ALTERNATE, "primary:primary-review"],
        [*_SUPERVISE, *([_ALTERNATE, "second:second-review"] * 2)],
        [
            *_SUPERVISE,
            _ALTERNATE,
            "second:second-review",
            _ALTERNATE,
            "third:third-review",
            _ALTERNATE,
            "fourth:fourth-review",
            _ALTERNATE,
            "fifth:fifth-review",
        ],
    ],
)
def test_invalid_failover_never_reaches_source_or_execution(
    workflow: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Invalid provider selection reached acquisition or runtime")

    monkeypatch.setattr("oh_goon.cli_configuration.capture_run_configuration_source", forbidden)
    monkeypatch.setattr("oh_goon.cli._build_application_runtime", forbidden)
    assert main(["run", str(workflow), "--json", *flags]) == 2
    output = capsys.readouterr()
    assert "PRIVATE_UNKNOWN" not in output.out + output.err


@pytest.mark.parametrize("native", [False, True])
def test_failover_never_uses_an_implicit_primary_or_native_fallback(
    workflow: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    selection = yaml.safe_load(workflow.read_text())
    del selection["agent"]["model_profile"]
    if native:
        selection["agent"].update(implementation="pi", profile="isolated-managed")
    workflow.write_text(yaml.safe_dump(selection))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Ineligible provider selection reached source or native resolution")

    monkeypatch.setattr("oh_goon.cli_configuration.capture_run_configuration_source", forbidden)
    monkeypatch.setattr("oh_goon.cli_ai.native_plan_selection", forbidden)
    assert main(["run", str(workflow), *_SUPERVISE, _ALTERNATE, "second:second-review"]) == 2


def test_campaign_preview_discloses_order_and_goal_policy_without_authorizing(
    workflow: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import hashlib

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Preview attempted execution, catalog access or credential lookup")

    monkeypatch.setattr("oh_goon.cli._build_application_runtime", forbidden)
    monkeypatch.setattr("oh_goon.cli_agent_providers.load_agent_providers", forbidden)
    monkeypatch.setattr("oh_goon.cli_agent_providers.repair_provider_connections", forbidden)
    selection = yaml.safe_load(workflow.read_text())
    goal = "PRIVATE_OBJECTIVE"
    selection["inputs"]["goal"] = goal
    selection["repair"]["milestones"] = {
        "max_stalled_attempts": 2,
        "max_seconds_without_progress": 45,
        "protected_paths": ["expected"],
    }
    workflow.write_text(yaml.safe_dump(selection))
    command = ["workflow", "preview", str(workflow)]
    assert main([*command, "--json"]) == 0
    unselected = json.loads(capsys.readouterr().out)["campaign_preview"]
    assert unselected["supervision_required"] and unselected["campaign_id"] is None
    flags = [
        "--supervise-repair",
        "review-42",
        _ALTERNATE,
        "third:third-review",
        _ALTERNATE,
        "second:second-review",
    ]
    assert main([*command, *flags, "--json"]) == 0
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["execution_authorized"] is False
    assert report["proof"]["provider"] == "configuration-not-inspected;not-connected"
    assert report["repair"]["milestones"] == selection["repair"]["milestones"]
    assert report["repair"]["write_roots"] == ["code.txt"]
    assert report["campaign_preview"] == {
        "campaign_id": "review-42",
        "primary_model_profile": "primary-review",
        "supervision_required": True,
        "objective_sha256": hashlib.sha256(goal.encode()).hexdigest(),
        "failover_providers": [
            {"provider": "third", "profile": "third-review"},
            {"provider": "second", "profile": "second-review"},
        ],
        "authorization_required": "--authorize-repair",
        "execution_authorized": False,
    }
    assert main([*command, *flags]) == 0
    text = capsys.readouterr().out
    assert "Supervised campaign: review-42" in text
    assert text.index("third:third-review") < text.index("second:second-review")
    assert goal not in raw + text
    assert not workflow.with_name("goon.lock").exists()
    assert not workflow.with_name("state").exists()


@pytest.mark.parametrize(
    "flags",
    [
        ["--authorize-repair"],
        ["--supervise-repair", "a", "--supervise-repair", "b"],
        [_ALTERNATE, "second:second-review"],
        ["--supervise-repair", "a", _ALTERNATE, "second:primary-review"],
        ["--supervise-repair", "a", *([_ALTERNATE, "second:second-review"] * 2)],
        ["--supervise-repair", "a", _ALTERNATE, "https://PRIVATE_ENDPOINT"],
    ],
)
def test_preview_rejects_approval_and_ambiguous_routes(
    workflow: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    assert main(["workflow", "preview", str(workflow), *flags, "--json"]) == 2
    assert "PRIVATE_ENDPOINT" not in capsys.readouterr().out
