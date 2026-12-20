"""A satisfied goal still needs the operator's final verifier through ordinary Fleet."""

import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
import yaml

from tests.factories.agent_review import agent_review_case
from tests.integration.services.test_cli_workflow_lifecycle import (
    _cli,
    _environment,
    _http_endpoint,
)


@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="Supervision requires Linux procfs")
def test_supervised_goal_with_passing_baseline_runs_final_gate_without_inference(
    tmp_path: Path,
) -> None:
    requests: list[str] = []

    class Refused(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            requests.append(self.path)
            self.send_error(403)

        def log_message(self, format: str, *args: object) -> None:
            pass

    state = tmp_path / "state"
    state.mkdir()
    environment = _environment(state)
    with _http_endpoint(Refused) as endpoint:
        root = tmp_path / "workflow"
        _, _, repo, options = agent_review_case(root, endpoint=endpoint)
        (repo / "code.txt").write_text("repaired\n")
        (repo / "expected").write_text("repaired\n")
        (repo / "verify").write_text("#!/bin/sh\ncmp code.txt expected\n")
        (repo / "verify").chmod(0o755)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        (state / "league.yml").write_text(yaml.safe_dump({"version": 1, "folders": [str(repo)]}))
        connection = options["connection"]
        catalog = state / "providers.json"
        catalog.write_text(
            json.dumps(
                {
                    "providers": {"test": connection.provider.model_dump(mode="json")},
                    "models": {"review": connection.selection.model_dump(mode="json")},
                }
            )
        )
        environment["OH_GOON_PROVIDERS_FILE"] = str(catalog)
        policy = {
            "max_stalled_attempts": 2,
            "max_seconds_without_progress": 60,
            "protected_paths": ["expected"],
        }
        selection = {
            "version": 2,
            "source": {"kind": "file-plan", "path": "plan.yml"},
            "target": {"repository": str(repo)},
            "inputs": {
                **options["inputs"],
                "goal": "Check repaired output",
                "verification_command": "verify",
            },
            "agent": {
                "model_profile": "review",
                "acceptance": "agentic-review",
                "repository_root": str(repo.parent),
                "skill_root": ".",
            },
            "repair": {
                "review_passes": 2,
                "write_roots": ["code.txt"],
                "timeout_seconds": 120,
                "step_timeout_seconds": 30,
                "milestones": policy,
            },
        }
        (root / "run.yml").write_text(yaml.safe_dump(selection))
        _cli(environment, tmp_path, "workflow", "prepare", str(root), "--json")
        lock = (root / "goon.lock").read_bytes()
        _cli(environment, tmp_path, "run", str(root), "--authorize-repair", "--json", expected=2)
        assert not requests
        command = ("run", str(root), "--authorize-repair", "--supervise-repair", "goal-1", "--json")
        report = json.loads(_cli(environment, tmp_path, *command))
        assert report["stop_reason"] == "converged" and report["converged"]
        assert [row["outcome"] for row in report["attempts"]] == ["SUCCESS", "SUCCESS"]
        campaign = report["campaign"]
        assert campaign["intent"]["goal"]["policy"] == policy
        assert [row["phase"] for row in campaign["runs"]] == ["regression", "verification"]
        assert not requests
        (repo / "expected").write_text("not the approved expectation\n")
        _cli(environment, tmp_path, *command, expected=2)
        assert not requests and (root / "goon.lock").read_bytes() == lock
