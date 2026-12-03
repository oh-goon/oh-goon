from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from oh_goon.api import dependencies
from oh_goon.api.app import create_app
from oh_goon.application import ApplicationRuntime
from oh_goon.core.product_identity import repository_id
from oh_goon.runtime import goon_templates
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from oh_goon.runtime.league_folders import LeagueFolderStore
from tests.integration.api.client import authenticated_api_client


@pytest.mark.process
@pytest.mark.skipif(
    os.name != "posix" or shutil.which("git") is None or shutil.which("uv") is None,
    reason="native POSIX Git and uv required",
)
def test_shared_run_skips_inapplicable_python_imports_without_launching_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database_path = tmp_path / "runtime.sqlite"
    for name, path in {
        "OH_GOON_DB": database_path,
        "OH_GOON_LEAGUE_FILE": tmp_path / "league.yml",
        "OH_GOON_SHARED_PLAN_DIR": tmp_path / "shared-plans",
        "XDG_CONFIG_HOME": tmp_path / "config",
        "XDG_DATA_HOME": tmp_path / "data",
        "XDG_STATE_HOME": tmp_path / "state",
        "XDG_CACHE_HOME": tmp_path / "cache",
    }.items():
        monkeypatch.setenv(name, str(path))

    locked = tmp_path / "locked-project"
    unlocked = tmp_path / "unlocked-project"
    for repository in (locked, unlocked):
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
        (repository / "pyproject.toml").write_text(
            '[project]\nname = "probe"\nversion = "1.0.0"\nrequires-python = ">=3.12"\n',
            encoding="utf-8",
        )
        (repository / "probe.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "with Path('observed.txt').open('a') as output:\n"
            "    print(sys.argv[1], file=output)\n",
            encoding="utf-8",
        )
    subprocess.run(
        [
            "uv",
            "lock",
            "--offline",
            "--python",
            sys.executable,
            "--cache-dir",
            str(tmp_path / "uv-cache"),
        ],
        cwd=locked,
        check=True,
        capture_output=True,
        timeout=30,
    )
    LeagueFolderStore().replace((locked, unlocked))

    catalog = tmp_path / "catalog"
    for name, goon in {
        "python/probe": ("uv: {}\nsteps:\n- id: check\n  run: uv run python probe.py python\n"),
        "general/control": (
            "steps:\n- id: record\n  run: "
            + json.dumps(shlex.join((sys.executable, "probe.py", "control")))
            + "\n"
        ),
    }.items():
        package = catalog / name
        package.mkdir(parents=True)
        (package / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        (package / "goon.yml").write_text(goon, encoding="utf-8")
    monkeypatch.setattr(goon_templates, "default_goon_templates_root", lambda: catalog)

    locked_id, unlocked_id = repository_id(locked), repository_id(unlocked)
    selected = sorted((locked_id, unlocked_id))
    run_id = "shared-python-applicability"
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        document = runtime.shared_plan.save(
            "python-applicability",
            "goons:\n"
            "- import: python/probe\n  as: first\n"
            "- general/control\n"
            "- import: python/probe\n  as: last\n",
        )
        app = create_app(local_access_token="shared-python-applicability-test")
        app.dependency_overrides[dependencies.shared_plan_service] = lambda: runtime.shared_plan
        app.dependency_overrides[dependencies.fleet_run_control_plane] = lambda: runtime.runs
        with closing(authenticated_api_client(app)) as client:
            preview = client.post(
                "/api/league/shared-plan-previews",
                json={
                    "plan_key": document.plan_key,
                    "expected_revision": document.sha256,
                    "repository_ids": selected,
                },
            )
            assert preview.status_code == 200, preview.text
            reviewed = preview.json()
            assert reviewed["ready_count"] == 2 and reviewed["blocked_count"] == 0
            teams = {team["repository"]["repository_id"]: team for team in reviewed["teams"]}
            assert [step["disposition"] for step in teams[unlocked_id]["preview"]["steps"]] == [
                "SKIPPED",
                "READY",
                "SKIPPED",
            ]
            started = client.post(
                "/api/league/shared-plan-runs",
                json={
                    "fleet_run_id": run_id,
                    "plan_key": document.plan_key,
                    "repository_ids": selected,
                    "expected_plan_revision": document.sha256,
                    "expected_plan_id": reviewed["plan_id"],
                    "expected_execution_digest": reviewed["execution_digest"],
                    "repository_instance_ids": {
                        repo_id: team["repository_instance_id"] for repo_id, team in teams.items()
                    },
                },
            )
            assert started.status_code == 202, started.text
            runtime.runs.wait_for_terminal(run_id, timeout=30)
            response = client.get(f"/api/fleet/runs/{run_id}")
            assert response.status_code == 200, response.text
            readback = response.json()
    finally:
        runtime.shutdown(wait_for_runs=True)

    assert readback["outcome"] == "SUCCESS", readback["game_tape"]["issue_focus"]
    lanes = {
        lane["repository"]["repository_id"]: lane["steps"]
        for lane in readback["game_tape"]["repositories"]
    }
    assert [step["status"] for step in lanes[locked_id]] == ["PASSED", "PASSED", "PASSED"]
    assert [step["status"] for step in lanes[unlocked_id]] == ["SKIPPED", "PASSED", "SKIPPED"]
    assert [step["step_id"] for step in lanes[unlocked_id]] == [
        step["step_id"] for step in lanes[locked_id]
    ]
    skipped = (lanes[unlocked_id][0], lanes[unlocked_id][2])
    assert all("uv.lock" in step["reason"] and step["attempts"] == [] for step in skipped)
    assert (locked / "observed.txt").read_text().splitlines() == ["python", "control", "python"]
    assert (unlocked / "observed.txt").read_text().splitlines() == ["control"]
    assert not (unlocked / ".venv").exists()

    journal = Journal(LocalDatabase(database_path, read_only=True)).read_view()
    run_events = journal.run_events(run_id).events
    for step in skipped:
        events = [
            event.event_type.value
            for event in run_events
            if getattr(event, "repository_id", None) == unlocked_id
            and getattr(event, "step_id", None) == step["step_id"]
        ]
        assert events == ["STEP_REACHED", "STEP_SKIPPED"]
