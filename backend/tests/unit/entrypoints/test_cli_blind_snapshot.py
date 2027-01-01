"""M08.1: ``workflow prepare --blind-snapshot`` binds to the lock capture.

Preparation materializes only the frozen agent source capture already
produced by the original lock owner, prints the manifest identity, and
grants no execution authority. A workflow without an agent capture, or a
destination that cannot be published, fails closed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from oh_goon.cli import main
from oh_goon.cli_blind_snapshot import prepare_blind_snapshot_for_args
from oh_goon.cli_parser import build_parser
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.services.blind_snapshot_preparation import MANIFEST_NAME, verify_blind_snapshot

MARKER = "SYNTHETIC-GRADER-ONLY-ANSWER-7f3a"


@pytest.fixture
def agent_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import oh_goon.cli as cli

    monkeypatch.setattr(
        cli,
        "_build_application_runtime",
        lambda **kw: pytest.fail("blind snapshot preparation started application/Fleet runtime"),
    )
    root = tmp_path / "workflow"
    goon = root / "goons" / "agent" / "review"
    goon.mkdir(parents=True)
    (goon / "README.md").write_text("# agent/review\n", encoding="utf-8")
    (goon / "goon.yml").write_text(
        """inputs:
  repo: {type: repository_reference}
  skill: {type: skill_reference}
  acceptance: {type: acceptance_profile}
steps:
- uses: agent
  harness: local-search
  task: 'search: hi'
""",
        encoding="utf-8",
    )
    (root / "plan.yml").write_text(
        """inputs: [repo, skill, acceptance]
goons:
- import: agent/review
  from: goons
  pass: [repo, skill, acceptance]
""",
        encoding="utf-8",
    )
    skill = root / "skills" / "team" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    product = tmp_path / "repos" / "product"
    product.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(product)], check=True, timeout=10)
    (product / "app.py").write_text("print('hi')\n", encoding="utf-8")
    answer = product / "docs" / "certification" / "answers" / "synthetic.json"
    answer.parent.mkdir(parents=True)
    answer.write_text(f"{MARKER}\n", encoding="utf-8")
    league = tmp_path / "league.yml"
    league.write_text(yaml.safe_dump({"version": 1, "folders": [str(product)]}))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(league))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state.db"))
    selected = root / "run.yml"
    selected.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "file-plan", "path": "plan.yml"},
                "target": {"repository": str(product)},
                "inputs": {
                    "repo": "local:product",
                    "skill": "local:team/review",
                },
                "agent": {
                    "model_profile": "fixture",
                    "acceptance": "review",
                    "repository_root": str(tmp_path / "repos"),
                    "skill_root": "skills",
                },
            }
        )
    )
    return selected


def test_prepare_blind_snapshot_parses_only_on_workflow_prepare() -> None:
    parsed = build_parser().parse_args(
        ["workflow", "prepare", "run.yml", "--blind-snapshot", "blind"]
    )
    assert parsed.blind_snapshot == Path("blind")
    with pytest.raises(SystemExit) as refusal:
        build_parser().parse_args(["workflow", "inspect", "run.yml", "--blind-snapshot", "blind"])
    assert refusal.value.code == 2


def test_workflow_prepare_materializes_blind_snapshot_from_capture(
    agent_workflow: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "blind"

    assert (
        main(["workflow", "prepare", str(agent_workflow), "--blind-snapshot", str(destination)])
        == 0
    )

    output = capsys.readouterr().out
    manifest = json.loads((destination / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert f"Blind snapshot digest: {manifest['snapshot_digest']}" in output
    assert f"Candidate identity: {manifest['candidate_identity']}" in output
    assert manifest["candidate_identity"] == manifest["repository_content_identity"]
    assert manifest["authority"] == "BLIND_SNAPSHOT_PREPARED_NOT_ADMITTED"
    files = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert files == {"app.py", MANIFEST_NAME}
    assert not (destination / ".git").exists()
    for path in destination.rglob("*"):
        if path.is_file():
            assert MARKER.encode() not in path.read_bytes()
    verified = verify_blind_snapshot(
        destination, expected_candidate_identity=manifest["candidate_identity"]
    )
    assert verified.snapshot_digest == manifest["snapshot_digest"]
    assert verified.capture_identity == manifest["capture_identity"]


def test_workflow_prepare_json_reports_blind_snapshot_manifest_identity(
    agent_workflow: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "blind"

    assert (
        main(
            [
                "workflow",
                "prepare",
                str(agent_workflow),
                "--blind-snapshot",
                str(destination),
                "--json",
            ]
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    blind = report["blind_snapshot"]
    manifest = json.loads((destination / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert blind["snapshot_digest"] == manifest["snapshot_digest"]
    assert blind["candidate_identity"] == manifest["candidate_identity"]
    assert blind["capture_identity"] == manifest["capture_identity"]
    assert blind["manifest"] == str(destination / MANIFEST_NAME)
    assert blind["authority"] == "BLIND_SNAPSHOT_PREPARED_NOT_ADMITTED"
    assert Path(report["lock_path"]).exists()


def test_blind_snapshot_refuses_existing_destination_and_preserves_it(
    agent_workflow: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "blind"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep\n", encoding="utf-8")

    assert (
        main(["workflow", "prepare", str(agent_workflow), "--blind-snapshot", str(destination)])
        == 2
    )
    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert not (destination / MANIFEST_NAME).exists()


def test_blind_snapshot_fails_closed_without_agent_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import oh_goon.cli as cli

    monkeypatch.setattr(
        cli,
        "_build_application_runtime",
        lambda **kw: pytest.fail("blind snapshot preparation started application/Fleet runtime"),
    )
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / ".git").mkdir()
    league = tmp_path / "league.yml"
    league.write_text(yaml.safe_dump({"version": 1, "folders": [str(repository)]}))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(league))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "state.db"))
    selected = tmp_path / "run.yml"
    selected.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "catalog-plan", "name": "python/dependency-inventory"},
                "target": {"repository": str(repository)},
            }
        )
    )
    destination = tmp_path / "blind"

    assert main(["workflow", "prepare", str(selected), "--blind-snapshot", str(destination)]) == 2
    assert not destination.exists()
    assert not selected.with_name("goon.lock").exists()


def test_blind_snapshot_helper_fails_closed_without_capture(tmp_path: Path) -> None:
    with pytest.raises(FleetPlanInvalid, match="agent source capture"):
        prepare_blind_snapshot_for_args(SimpleNamespace(blind_snapshot=tmp_path / "blind"))
