"""The guided API uses native evidence, the original worker and retained bytes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from oh_goon.api import dependencies
from oh_goon.api.app import create_app
from oh_goon.application import ApplicationRuntime
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.source_authority import RepositorySourceAuthority
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.product_identity import repository_id, repository_subject_instance_id
from oh_goon.integrations.hashmarks import (
    observe_repository_exploration,
    observe_repository_navigation,
)
from oh_goon.integrations.source_snapshot import snapshot_source_directory
from tests.integration.api.client import authenticated_api_client

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="native POSIX worker proof")


@dataclass
class CatalogCase:
    client: TestClient
    runtime: ApplicationRuntime
    repository: Path

    @property
    def route(self) -> str:
        return f"/api/repositories/{repository_id(self.repository)}/catalog"

    def explore(
        self, query: str = "submit_order", path: str | None = "src/service.py"
    ) -> dict[str, Any]:
        response = self.client.post(
            self.route + "/explore",
            json={
                "expected_repository_instance_id": repository_subject_instance_id(self.repository),
                "query": query,
                "path": path,
            },
        )
        assert response.status_code == 200, response.text
        value = response.json()
        assert isinstance(value, dict)
        return value


def _commit_synthetic(repository: Path, name: str, email: str, message: str) -> None:
    environment = dict(os.environ)
    environment.update(
        GIT_AUTHOR_NAME=name,
        GIT_COMMITTER_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_EMAIL=email,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            message,
        ],
        env=environment,
        check=True,
        timeout=10,
    )


@pytest.fixture
def catalog_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[CatalogCase]:
    repository = tmp_path / "sample-repo"
    shutil.copytree(ROOT / "examples/private-code-catalog/sample-repo", repository)
    subprocess.run(["git", "init", "-q", "--template=", str(repository)], check=True, timeout=10)
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True, timeout=10)
    _commit_synthetic(
        repository,
        "Synthetic Contributor",
        "private-email-sentinel@example.invalid",
        "Seed fixture",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(tmp_path / "league.yml"))
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        runtime.locations.add(repository)
        app = create_app(local_access_token="catalog-native-api-test-local-access")
        app.dependency_overrides[dependencies.catalog_showcase_service] = (
            lambda: runtime.catalog_showcase
        )
        app.dependency_overrides[dependencies.fleet_run_control_plane] = lambda: runtime.runs
        with closing(authenticated_api_client(app)) as client:
            yield CatalogCase(client, runtime, repository)
    finally:
        runtime.shutdown(wait_for_runs=True)


def _candidate() -> dict[str, Any]:
    return {
        "name": "order-gateway",
        "description": "A synthetic guided catalog example.",
        "owner": "group:default/platform-team",
        "type": "service",
        "lifecycle": "experimental",
        "languages": ["python", "typescript"],
    }


def _preview(case: CatalogCase, evidence: dict[str, Any]) -> dict[str, Any]:
    response = case.client.post(
        case.route + "/previews",
        json={"source_authority": evidence["source_authority"], "candidate": _candidate()},
    )
    assert response.status_code == 200, response.text
    value = response.json()
    assert isinstance(value, dict)
    return value


def _run_request(preview: dict[str, Any], identifier: str) -> dict[str, Any]:
    return {
        "source_authority": preview["source_authority"],
        "candidate": preview["candidate"],
        "expected_plan_id": preview["plan_id"],
        "expected_plan_sha256": preview["plan_sha256"],
        "expected_execution_digest": preview["execution_digest"],
        "fleet_run_id": identifier,
    }


def _navigation_profile(case: CatalogCase, **options: Any) -> dict[str, Any]:
    response = case.client.post(
        case.route + "/navigation-profile",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(case.repository),
            **options,
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert isinstance(result, dict)
    return result


def test_guided_native_evidence_review_run_and_retained_export(
    catalog_case: CatalogCase, tmp_path: Path
) -> None:
    case = catalog_case
    evidence = case.explore()
    assert {row["name"] for row in evidence["languages"]} >= {"python", "typescript"}
    assert any(
        hit["path"] == "src/service.py" and hit["first_line"] is not None and hit["first_line"] > 0
        for hit in evidence["hits"]
    )
    assert any("src/order_status.py" in row["resolved_paths"] for row in evidence["relations"])
    assert evidence["qualification"]["freshness"] == "unknown"
    assert evidence["qualification"]["repository_wide_completeness"] == "not-claimed"
    assert evidence["git_author"]["author"] == "Synthetic Contributor"
    assert "private-email-sentinel" not in json.dumps(evidence)
    assert evidence["ownership_status"] == "manual-review-required"
    preview = _preview(case, evidence)
    assert not case.runtime.runs.history().items
    assert preview["source_authority"] == evidence["source_authority"]
    assert preview["provider_mode"] == "none"
    accepted = case.client.post(
        case.route + "/runs", json=_run_request(preview, "guided-native-run")
    )
    assert accepted.status_code == 202, accepted.text
    completed = case.runtime.runs.wait_for_terminal("guided-native-run", timeout=45)
    assert completed.game_tape.status.value == "PASSED", completed.operations
    assert isinstance(completed.run.target, FleetPlanTarget)
    assert (
        completed.run.target.reviewed_repository_source
        == RepositorySourceAuthority.model_validate(evidence["source_authority"])
    )
    readback = case.client.get("/api/fleet/runs/guided-native-run")
    assert readback.status_code == 200 and readback.json()["game_tape"]["status"] == "PASSED"
    plan_evidence = completed.operations[0].evidence
    assert isinstance(plan_evidence, FleetPlanOperationEvidence)
    step = plan_evidence.plan.steps[0]
    destination = tmp_path / "catalog-info.yaml"
    request = {
        "repository_id": repository_id(case.repository),
        "step_id": step.step_id,
        "path": "catalog-info.yaml",
        "destination": str(destination),
    }
    exported = case.client.post("/api/fleet/runs/guided-native-run/artifact-exports", json=request)
    assert exported.status_code == 200, exported.text
    assert exported.json()["status"] == "exported"
    assert exported.json()["cleanup_status"] == "verified"
    assert destination.read_text() == preview["yaml"]
    conflict = case.client.post("/api/fleet/runs/guided-native-run/artifact-exports", json=request)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "ARTIFACT_EXPORT_FAILED"
    assert destination.read_text() == preview["yaml"]
    foreign = {
        **request,
        "repository_id": "another-repository",
        "destination": str(tmp_path / "foreign.yaml"),
    }
    assert (
        case.client.post(
            "/api/fleet/runs/guided-native-run/artifact-exports", json=foreign
        ).status_code
        == 409
    )
    assert not (tmp_path / "foreign.yaml").exists()
    assert not (case.repository / "catalog-info.yaml").exists()
    assert not (case.repository / ".hashmarks").exists()


def test_guided_generation_refuses_changed_candidate_and_source_before_run(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    preview = _preview(case, case.explore())
    changed = _run_request(preview, "changed-candidate")
    changed["candidate"] = {**changed["candidate"], "description": "A different reviewed value."}
    assert case.client.post(case.route + "/runs", json=changed).status_code == 400
    assert not case.runtime.runs.history().items
    source = case.repository / "src/service.py"
    source.write_text(source.read_text() + "\n# changed after review\n")
    stale = case.client.post(case.route + "/runs", json=_run_request(preview, "stale-source"))
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "REVIEWED_SOURCE_STALE"
    assert not case.runtime.runs.history().items


def test_native_relationship_limits_remain_distinct_from_search_limits(
    catalog_case: CatalogCase,
) -> None:
    baseline = catalog_case.explore()
    assert baseline["relationship_qualification"]["unresolved_reasons"] == []
    source = catalog_case.repository / "src/service.py"
    source.write_text(
        "from .order_status import accepted_status\n\ndef submit_order(order_id: str):\n"
        + "    accepted_status()\n" * 16
        + "    return {'id': order_id}\n"
    )
    observed = catalog_case.explore()
    native = observed["technical_evidence"]["relationships"]
    qualifier = observed["relationship_qualification"]
    assert len(observed["relations"]) == qualifier["call_limit_per_symbol"] == 8
    assert observed["qualification"]["truncated"] is False
    assert qualifier["max_depth"] == native["bounds"]["max_depth"] == 1
    assert "call-limit-reached" in qualifier["unresolved_reasons"]
    assert (
        qualifier["lifecycle_completeness"]
        == native["resource_lifecycle"]["coverage"]["completeness"]
    )
    assert qualifier["lifecycle_truncated"] == native["resource_lifecycle"]["coverage"]["truncated"]


def test_guided_relationships_follow_the_selected_native_hit(catalog_case: CatalogCase) -> None:
    case = catalog_case
    source = case.repository / "src/service.py"
    source.write_text(
        "def first(): return 1\ndef second(): return 2\n"
        "def submit(): return first()\ndef submit(): return second()\n"
    )
    initial = case.explore(query="submit")
    assert initial["relationship_status"] == "select-symbol"
    assert initial["relationship_qualification"] is None
    assert not initial["relations"]
    hits = [hit for hit in initial["hits"] if hit["path"] == "src/service.py" and hit["qualname"]]
    assert len(hits) == 2 and hits[0]["qualname"] != hits[1]["qualname"]
    request = {
        "expected_repository_instance_id": initial["repository_instance_id"],
        "expected_source_authority_id": initial["source_authority"]["authority_id"],
        "query": "submit",
        "path": "src/service.py",
    }
    for hit, called in zip(
        sorted(hits, key=lambda hit: hit["first_line"]), ("first", "second"), strict=True
    ):
        response = case.client.post(
            case.route + "/explore", json={**request, "qualname": hit["qualname"]}
        )
        assert response.status_code == 200, response.text
        selected = response.json()
        assert selected["relationship_status"] == "observed"
        assert selected["relationship_qualification"]["target_path"] == hit["path"]
        assert selected["relationship_qualification"]["target_qualname"] == hit["qualname"]
        assert [row["target"] for row in selected["relations"]] == [called]
        assert selected["source_authority"] == initial["source_authority"]
        assert selected["qualification"] == initial["qualification"]

    # An indexed declaration outside this search is not a selectable hit.
    invalid = case.client.post(case.route + "/explore", json={**request, "qualname": "first"})
    assert invalid.status_code == 400
    missing = case.client.post(
        case.route + "/explore",
        json={**request, "qualname": hits[1]["qualname"], "expected_source_authority_id": None},
    )
    assert missing.status_code == 422
    source.write_text(source.read_text().replace("return second()", "return first()"))
    stale = case.client.post(
        case.route + "/explore", json={**request, "qualname": hits[1]["qualname"]}
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "REVIEWED_SOURCE_STALE"


def test_visible_hit_without_a_locality_locator_stays_unsupported(
    catalog_case: CatalogCase,
) -> None:
    path = "src/jobs::queue.py"
    (catalog_case.repository / path).write_text("def calculate_sum(): return 42\n")
    result = catalog_case.explore(query="calculate_sum", path=path)
    assert any(hit["qualname"] == "calculate_sum" for hit in result["hits"])
    assert result["relationship_status"] == "unsupported"
    assert result["relationship_qualification"] is None
    assert result["technical_evidence"]["relationships"] is None


def test_guided_selection_cannot_expand_a_bounded_or_denied_search(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    source = case.repository / "src/service.py"
    source.write_text("".join(f"def submit_{i}(): return {i}\n" for i in range(12)))
    initial = case.explore(query="submit")
    assert initial["qualification"]["truncated"] is True
    assert initial["relationship_status"] == "select-symbol"
    request = {
        "expected_repository_instance_id": initial["repository_instance_id"],
        "expected_source_authority_id": initial["source_authority"]["authority_id"],
        "query": "submit",
        "path": "src/service.py",
    }
    names = {hit["qualname"] for hit in initial["hits"] if hit["qualname"]}
    omitted = next(f"submit_{i}" for i in range(12) if f"submit_{i}" not in names)
    refused = case.client.post(case.route + "/explore", json={**request, "qualname": omitted})
    assert refused.status_code == 400
    selected = case.client.post(
        case.route + "/explore", json={**request, "qualname": sorted(names)[-1]}
    )
    assert selected.status_code == 200
    assert selected.json()["qualification"]["truncated"] is True
    assert selected.json()["relationship_qualification"]["max_depth"] == 1

    (case.repository / ".hashmarks-context.toml").write_text(
        '[[rule]]\npattern="src/service.py"\nindex=true\nvisibility="deny"\n'
    )
    restricted = case.explore(query="submit", path=None)
    assert not any(hit["path"] == "src/service.py" for hit in restricted["hits"])
    denied = case.client.post(
        case.route + "/explore",
        json={
            **request,
            "expected_repository_instance_id": restricted["repository_instance_id"],
            "expected_source_authority_id": restricted["source_authority"]["authority_id"],
            "qualname": sorted(names)[-1],
        },
    )
    assert denied.status_code == 400
    assert "src/service.py" not in denied.text


def test_guided_empty_denied_and_private_validation_states(catalog_case: CatalogCase) -> None:
    case = catalog_case
    empty = case.explore(query="catalog_definitely_absent_needle", path=None)
    assert empty["hits"] == []
    assert empty["qualification"]["negative_evidence"] == "not-admissible"
    assert empty["git_author"]["status"] == "select-file"
    invalid = case.client.post(
        case.route + "/previews",
        json={
            "source_authority": empty["source_authority"],
            "candidate": {**_candidate(), "secret": "DENIED_INPUT_SENTINEL"},
        },
    )
    assert invalid.status_code == 422
    assert "DENIED_INPUT_SENTINEL" not in invalid.text
    assert not invalid.json()["details"]
    relative_export = case.client.post(
        "/api/fleet/runs/unread-run/artifact-exports",
        json={
            "repository_id": repository_id(case.repository),
            "step_id": "catalog",
            "path": "catalog-info.yaml",
            "destination": "relative-private-sentinel.yaml",
        },
    )
    assert relative_export.status_code == 422
    assert "relative-private-sentinel" not in relative_export.text
    assert not relative_export.json()["details"]
    escaped = case.client.post(
        case.route + "/explore",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(case.repository),
            "query": "submit_order",
            "path": "../outside-source-sentinel.py",
        },
    )
    assert escaped.status_code == 400
    assert "outside-source-sentinel" not in escaped.text
    outside = case.repository.parent / "denied-external-source.py"
    outside.write_text("UNAUTHORIZED_SOURCE_SENTINEL = True\n")
    link = case.repository / "outside-link.py"
    link.symlink_to(outside)
    refused = case.client.post(
        case.route + "/explore",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(case.repository),
            "query": "UNAUTHORIZED_SOURCE_SENTINEL",
            "path": "outside-link.py",
        },
    )
    assert refused.status_code == 400
    assert "UNAUTHORIZED_SOURCE_SENTINEL" not in refused.text
    case.runtime.repositories.exclude(
        str(case.repository), "excluded", repository_subject_instance_id(case.repository)
    )
    denied = case.client.post(
        case.route + "/explore",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(case.repository),
            "query": "submit_order",
        },
    )
    assert denied.status_code == 404
    assert not case.runtime.runs.history().items


def test_navigation_profile_preserves_native_bounds_and_capability_limits(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    observed = _navigation_profile(case, path="src", limit=1)
    native = observed["technical_evidence"]["profile"]
    assert observed["selection"] == native["selection"]
    assert observed["selection"]["selected_count"] == len(observed["targets"]) == 1
    assert observed["selection"]["omitted_count"] > 0
    assert observed["summary"] == native["summary"]
    assert observed["freshness"] == native["freshness"]
    assert observed["bounds"] == native["bounds"]
    assert observed["negative_evidence_admissible"] is False
    assert observed["execution_effect"] == "none"
    assert observed["producer_identity"] == native["provider_implementation_identity"]
    assert observed["source_authority"]["subject_instance_id"] == observed["repository_instance_id"]
    assert observed["technical_evidence"]["presentation"]["supported"] is True

    frontend = _navigation_profile(case, path="web")
    target = frontend["targets"][0]
    assert target["target"].startswith("web/client.ts::")
    native_frontend = frontend["technical_evidence"]["profile"]
    original = native_frontend["targets"][0]
    assert target["language"] == original["language"] == "typescript"
    assert target["call_analysis"] == original["coverage"]["call_analysis"] == "unavailable"
    assert frontend["coverage"] == native_frontend["coverage"]
    assert target["verification_paths"] == []
    assert frontend["negative_evidence_admissible"] is False
    assert not (case.repository / ".hashmarks").exists()
    assert not case.runtime.runs.history().items


def test_navigation_profile_binds_each_selected_occurrence_and_rejects_stale_source(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    source = case.repository / "src/service.py"
    source.write_text(
        "def first(): return 1\ndef second(): return 2\n"
        "def submit(): return first()\ndef submit(): return second()\n"
    )
    search = case.explore(query="submit")
    hits = [hit for hit in search["hits"] if hit["path"] == "src/service.py" and hit["qualname"]]
    assert len(hits) == 2 and hits[0]["qualname"] != hits[1]["qualname"]
    for hit in hits:
        locator = f"{hit['path']}::{hit['qualname']}"
        profile = _navigation_profile(
            case,
            targets=[locator],
            expected_source_authority_id=search["source_authority"]["authority_id"],
        )
        assert profile["source_authority"] == search["source_authority"]
        assert profile["selection"]["basis"] == "explicit"
        assert profile["selection"]["selected_count"] == 1
        assert profile["selection"]["omitted_count"] == 0
        target = profile["targets"][0]
        assert target["target"] == locator
        assert [target["first_line"], target["last_line"]] == [hit["first_line"], hit["last_line"]]
    source.write_text(source.read_text() + "\n# source changed after selection\n")
    for selection in ({"targets": [locator]}, {"path": "src"}):
        stale = case.client.post(
            case.route + "/navigation-profile",
            json={
                "expected_repository_instance_id": search["repository_instance_id"],
                "expected_source_authority_id": search["source_authority"]["authority_id"],
                **selection,
            },
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["code"] == "REVIEWED_SOURCE_STALE"
    assert not case.runtime.runs.history().items


def test_navigation_profile_refuses_unbound_selections_and_invalid_budgets(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    request = {
        "expected_repository_instance_id": repository_subject_instance_id(case.repository),
    }
    invalid: tuple[dict[str, object], ...] = (
        {"targets": ["src/service.py::submit_order"]},
        {"targets": []},
        {"limit": 0},
        {"limit": 17},
        {"limit": True},
        {"limit": 1.5},
        {"limit": "8"},
        {"overlap": True},
        {"expected_source_authority_id": "observed", "targets": ["x.py::a"] * 17},
        {"expected_source_authority_id": "observed", "targets": ["x.py::a"], "path": "."},
        {"expected_source_authority_id": "observed", "targets": ["x.py::a"], "limit": 1},
    )
    for options in invalid:
        response = case.client.post(case.route + "/navigation-profile", json={**request, **options})
        assert response.status_code == 422, (options, response.text)
        assert not response.json()["details"]
    escaped = case.client.post(
        case.route + "/navigation-profile",
        json={**request, "path": "../navigation-private-path-sentinel"},
    )
    assert escaped.status_code == 400
    assert "navigation-private-path-sentinel" not in escaped.text
    assert not case.runtime.runs.history().items


@pytest.mark.parametrize("source_state", ["available", "unavailable", "oversized"])
def test_navigation_rejects_bad_selectors_before_captured_source_work(
    catalog_case: CatalogCase, monkeypatch: pytest.MonkeyPatch, source_state: str
) -> None:
    from oh_goon.services import catalog_showcase

    case = catalog_case
    initial = _navigation_profile(case, path="src")
    if source_state == "unavailable":
        (case.repository / "src/private-source-link").symlink_to(
            case.repository.parent / "outside-private-source"
        )
    elif source_state == "oversized":
        monkeypatch.setattr(
            catalog_showcase,
            "_MAX_SOURCE_BYTES",
            initial["source_authority"]["source_snapshot"]["byte_count"] - 1,
        )
    request = {
        "expected_repository_instance_id": repository_subject_instance_id(case.repository),
        "expected_source_authority_id": initial["source_authority"]["authority_id"],
    }
    events: list[str] = []
    destinations: list[Path] = []

    def capture_source(source: Path, destination: Path, **options: Any) -> Any:
        events.append("capture")
        destinations.append(destination)
        return snapshot_source_directory(source, destination, **options)

    def observe_source(root: Path, **options: Any) -> dict[str, Any]:
        events.append("observe")
        return observe_repository_navigation(root, **options)

    monkeypatch.setattr(catalog_showcase, "snapshot_source_directory", capture_source)
    monkeypatch.setattr(catalog_showcase, "observe_repository_navigation", observe_source)
    control = case.client.post(case.route + "/navigation-profile", json={**request, "path": "src"})
    assert control.status_code == (200 if source_state == "available" else 400), control.text
    assert events == (["capture", "observe"] if source_state == "available" else ["capture"])
    events.clear()
    invalid: dict[str, dict[str, object]] = {
        "path": {"path": "../navigation-private-path-sentinel"},
        "locator": {"targets": ["src/service.py"]},
        "duplicates": {"targets": ["src/service.py::submit_order"] * 2},
    }
    rejected_events = {}
    messages = set()
    for kind, selection in invalid.items():
        response = case.client.post(
            case.route + "/navigation-profile", json={**request, **selection}
        )
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "FLEET_PLAN_INVALID"
        assert not response.json()["details"]
        assert "source_authority" not in response.json()
        assert "navigation-private-path-sentinel" not in response.text
        assert "src/service.py" not in response.text
        rejected_events[kind] = events[:]
        messages.add(response.json()["message"])
        events.clear()
    assert all(not destination.parent.exists() for destination in destinations)
    assert rejected_events == dict.fromkeys(invalid, []), rejected_events
    if source_state != "available":
        assert control.json()["message"] not in messages
    assert not (case.repository / ".hashmarks").exists()
    assert not case.runtime.runs.history().items


def test_navigation_profile_preserves_denied_source_and_repository_scope(
    catalog_case: CatalogCase,
) -> None:
    case = catalog_case
    (case.repository / ".hashmarks-context.toml").write_text(
        '[[rule]]\npattern="src/service.py"\nindex=true\nvisibility="deny"\n'
    )
    profile = _navigation_profile(case, path="src")
    assert not any(target["target"].startswith("src/service.py::") for target in profile["targets"])
    denied = case.client.post(
        case.route + "/navigation-profile",
        json={
            "expected_repository_instance_id": profile["repository_instance_id"],
            "expected_source_authority_id": profile["source_authority"]["authority_id"],
            "targets": ["src/service.py::submit_order"],
        },
    )
    assert denied.status_code == 400
    assert "src/service.py" not in denied.text
    case.runtime.repositories.exclude(
        str(case.repository), "excluded", repository_subject_instance_id(case.repository)
    )
    excluded = case.client.post(
        case.route + "/navigation-profile",
        json={"expected_repository_instance_id": profile["repository_instance_id"]},
    )
    assert excluded.status_code == 404


def test_catalog_capture_keeps_grader_private_ancestry(
    catalog_case: CatalogCase, tmp_path: Path
) -> None:
    case = catalog_case
    public = tmp_path / "workspace"
    private = public / "docs/certification/answers"
    private.mkdir(parents=True)
    (private / "private.py").write_text("def grader_only_answer(): return 42\n")
    (public / "visible.py").write_text("def visible_answer(): return 1\n")
    case.runtime.locations.add(public)
    workspace = CatalogCase(case.client, case.runtime, public)
    for evidence in (workspace.explore("answer", path=None), _navigation_profile(workspace)):
        assert "visible_answer" in json.dumps(evidence)
        assert "grader_only_answer" not in json.dumps(evidence)

    # A registered filesystem subject can start within or partway through
    # the reserved namespace. Its temporary copy must not erase that context.
    for selected in (private, private.parent, private.parent.parent):
        case.runtime.locations.add(selected)
        route = f"/api/repositories/{repository_id(selected)}/catalog"
        request = {"expected_repository_instance_id": repository_subject_instance_id(selected)}
        for endpoint, options in (("navigation-profile", {}), ("explore", {"query": "answer"})):
            response = case.client.post(route + "/" + endpoint, json={**request, **options})
            assert "grader_only_answer" not in response.text
            assert response.status_code == 400
            assert response.json()["code"] == "FLEET_PLAN_INVALID"
            assert str(selected) not in response.text
            assert "source_authority" not in response.json()


@pytest.mark.parametrize("replace_root", [False, True])
def test_navigation_profile_rechecks_repository_after_observation(
    catalog_case: CatalogCase, monkeypatch: pytest.MonkeyPatch, replace_root: bool
) -> None:
    from oh_goon.services import catalog_showcase

    case = catalog_case

    def observe_then_change_scope(root: Path, **options: Any) -> dict[str, Any]:
        evidence = observe_repository_navigation(root, **options)
        if replace_root:
            case.repository.rename(case.repository.with_name("moved-source"))
            case.repository.mkdir()
        else:
            case.runtime.repositories.exclude(
                str(case.repository), "excluded", repository_subject_instance_id(case.repository)
            )
        return evidence

    monkeypatch.setattr(
        catalog_showcase, "observe_repository_navigation", observe_then_change_scope
    )
    response = case.client.post(
        case.route + "/navigation-profile",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(case.repository),
            "path": "src",
        },
    )
    assert response.status_code == (409 if replace_root else 404), response.text
    assert "targets" not in response.json()


@pytest.mark.parametrize("endpoint", ["explore", "navigation-profile"])
@pytest.mark.parametrize("symlink_loop", [False, True], ids=["foreign-root", "symlink-loop"])
def test_catalog_capture_rejects_retargeted_repository_ancestor(
    catalog_case: CatalogCase,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    symlink_loop: bool,
) -> None:
    from oh_goon.services import catalog_showcase

    case = catalog_case
    parent = case.repository.parent / "admitted-parent"
    parent.mkdir()
    selected = parent / case.repository.name
    case.repository.rename(selected)
    case.repository = selected
    case.runtime.locations.add(selected)
    foreign_parent = parent.with_name("unregistered-parent")
    foreign = foreign_parent / selected.name
    (foreign / "src").mkdir(parents=True)
    (foreign / "src/service.py").write_text(
        "def private_foreign_call(): return 42\n"
        "def submit_order(order_id): return private_foreign_call()\n"
    )
    expected_instance = repository_subject_instance_id(selected)
    request = {
        "expected_repository_instance_id": expected_instance,
        **(
            {"query": "submit_order", "path": "src/service.py"}
            if endpoint == "explore"
            else {"path": "src"}
        ),
    }
    baseline = case.client.post(case.route + "/" + endpoint, json=request)
    assert baseline.status_code == 200, baseline.text
    assert "private_foreign_call" not in baseline.text
    destinations: list[Path] = []
    completed: list[Path] = []
    saved_parent = parent.with_name("original-parent")

    def capture_through_retargeted_ancestor(source: Path, destination: Path, **options: Any) -> Any:
        destinations.append(destination)
        parent.rename(saved_parent)
        parent.symlink_to(parent if symlink_loop else foreign_parent, target_is_directory=True)
        try:
            result = snapshot_source_directory(source, destination, **options)
            completed.append(destination)
            return result
        finally:
            parent.unlink()
            saved_parent.rename(parent)

    monkeypatch.setattr(
        catalog_showcase, "snapshot_source_directory", capture_through_retargeted_ancestor
    )
    with closing(
        TestClient(
            case.client.app, headers=dict(case.client.headers), raise_server_exceptions=False
        )
    ) as client:
        response = client.post(case.route + "/" + endpoint, json=request)
    # Restoring the ancestor restores the same admitted root and instance token.
    # A final lookup alone cannot prove which root supplied the captured bytes.
    assert repository_subject_instance_id(selected) == expected_instance
    assert len(destinations) == 1 and not destinations[0].parent.exists()
    assert response.status_code == 409, (
        response.status_code,
        response.json().get("targets", response.json().get("relations")),
    )
    assert response.json()["code"] == "REVIEWED_SOURCE_STALE"
    assert not completed
    assert "private_foreign_call" not in response.text
    assert str(foreign) not in response.text
    assert "source_authority" not in response.json()
    assert not (selected / ".hashmarks").exists()
    assert not (foreign / ".hashmarks").exists()
    assert not case.runtime.runs.history().items


@pytest.mark.parametrize("endpoint", ["explore", "navigation-profile"])
@pytest.mark.parametrize("change_capture", [True, False], ids=["capture", "live-tree"])
def test_catalog_observation_binds_unchanged_materialized_source(
    catalog_case: CatalogCase,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    change_capture: bool,
) -> None:
    from oh_goon.services import catalog_showcase

    case = catalog_case
    initial = case.explore()
    hit = next(hit for hit in initial["hits"] if hit["qualname"] == "submit_order")
    selection = (
        {"query": "submit_order", "path": hit["path"], "qualname": hit["qualname"]}
        if endpoint == "explore"
        else {"targets": [f"{hit['path']}::{hit['qualname']}"]}
    )
    request = {
        "expected_repository_instance_id": initial["repository_instance_id"],
        "expected_source_authority_id": initial["source_authority"]["authority_id"],
        **selection,
    }
    baseline = case.client.post(case.route + "/" + endpoint, json=request)
    assert baseline.status_code == 200, baseline.text
    assert baseline.json()["source_authority"] == initial["source_authority"]
    observe = (
        observe_repository_exploration if endpoint == "explore" else observe_repository_navigation
    )
    captured_roots: list[Path] = []
    observations: list[dict[str, Any]] = []
    original = (case.repository / hit["path"]).read_text()

    def change_source_then_observe(root: Path, **options: Any) -> dict[str, Any]:
        captured_roots.append(root)
        selected = root if change_capture else case.repository
        (selected / hit["path"]).write_text(
            original.replace("accepted_status()", "private_capture_sentinel()")
        )
        observed = observe(root, **options)
        observations.append(observed)
        return observed

    monkeypatch.setattr(catalog_showcase, observe.__name__, change_source_then_observe)
    response = case.client.post(case.route + "/" + endpoint, json=request)
    assert len(captured_roots) == len(observations) == 1
    assert not captured_roots[0].parent.exists()
    if change_capture:
        if endpoint == "explore":
            assert any(
                edge["target_text"] == "private_capture_sentinel"
                for edge in observations[0]["relationships"]["edges"]
            )
        else:
            assert (
                observations[0]["profile"]["targets"][0]["source_identity"]
                != baseline.json()["targets"][0]["source_identity"]
            )
        assert (case.repository / hit["path"]).read_text() == original
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "FLEET_PLAN_INVALID"
        assert "source_authority" not in response.json()
    else:
        assert "private_capture_sentinel" in (case.repository / hit["path"]).read_text()
        assert response.status_code == 200, response.text
        assert response.json()["source_authority"] == initial["source_authority"]
        if endpoint == "navigation-profile":
            assert (
                response.json()["targets"][0]["source_identity"]
                == baseline.json()["targets"][0]["source_identity"]
            )
    assert "private_capture_sentinel" not in response.text
    assert not case.runtime.runs.history().items


@pytest.mark.parametrize("endpoint", ["explore", "navigation-profile"])
def test_catalog_observation_refuses_a_disappeared_subject_privately(
    catalog_case: CatalogCase, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    from oh_goon.services import catalog_showcase

    case = catalog_case
    instance_id = repository_subject_instance_id(case.repository)
    request = {
        "expected_repository_instance_id": instance_id,
        **({"query": "submit_order"} if endpoint == "explore" else {"path": "src"}),
    }
    baseline = case.client.post(case.route + "/" + endpoint, json=request)
    assert baseline.status_code == 200, baseline.text
    observe = (
        observe_repository_exploration if endpoint == "explore" else observe_repository_navigation
    )
    observation_completed = False
    disappeared = False

    def observe_before_disappearance(root: Path, **options: Any) -> dict[str, Any]:
        nonlocal observation_completed
        evidence = observe(root, **options)
        observation_completed = True
        return evidence

    def disappear_before_instance_read(path: Path | str) -> str:
        nonlocal disappeared
        if observation_completed and not disappeared:
            case.repository.rename(case.repository.with_name("moved-private-subject"))
            disappeared = True
        return repository_subject_instance_id(path)

    monkeypatch.setattr(catalog_showcase, observe.__name__, observe_before_disappearance)
    monkeypatch.setattr(
        catalog_showcase, "repository_subject_instance_id", disappear_before_instance_read
    )
    with closing(
        TestClient(
            case.client.app, headers=dict(case.client.headers), raise_server_exceptions=False
        )
    ) as client:
        response = client.post(case.route + "/" + endpoint, json=request)
    assert observation_completed and disappeared
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REVIEWED_SOURCE_STALE"
    assert str(case.repository) not in response.text
    assert "moved-private-subject" not in response.text
    assert "source_authority" not in response.json()
    assert not case.runtime.runs.history().items


@pytest.mark.parametrize("git_parent", [False, True])
def test_filesystem_subject_never_inherits_parent_git_author(
    catalog_case: CatalogCase, tmp_path: Path, git_parent: bool
) -> None:
    parent = tmp_path / "parent"
    selected = parent / "selected-subject"
    selected.mkdir(parents=True)
    (selected / "service.py").write_text("def selected_work():\n    return 1\n")
    if git_parent:
        subprocess.run(["git", "init", "-q", "--template=", str(parent)], check=True, timeout=10)
        subprocess.run(["git", "-C", str(parent), "add", "."], check=True, timeout=10)
        _commit_synthetic(
            parent, "FOREIGN_PARENT_AUTHOR", "foreign@example.invalid", "Parent-only history"
        )
    catalog_case.runtime.locations.add(selected)
    response = catalog_case.client.post(
        f"/api/repositories/{repository_id(selected)}/catalog/explore",
        json={
            "expected_repository_instance_id": repository_subject_instance_id(selected),
            "query": "selected_work",
            "path": "service.py",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["hits"]
    assert response.json()["git_author"]["status"] == "unavailable"
    assert "FOREIGN_PARENT_AUTHOR" not in response.text
    if not git_parent:
        plain = CatalogCase(catalog_case.client, catalog_case.runtime, selected)
        foreign_source = catalog_case.explore()["source_authority"]
        wrong_scope = plain.client.post(
            plain.route + "/previews",
            json={"source_authority": foreign_source, "candidate": _candidate()},
        )
        assert wrong_scope.status_code == 409
        assert wrong_scope.json()["code"] == "REVIEWED_SOURCE_STALE"
        preview = _preview(plain, response.json())
        accepted = plain.client.post(
            plain.route + "/runs", json=_run_request(preview, "filesystem-guided-run")
        )
        assert accepted.status_code == 202, accepted.text
        completed = plain.runtime.runs.wait_for_terminal("filesystem-guided-run", timeout=45)
        assert completed.game_tape.status.value == "PASSED"
        assert completed.repository_admissions[0].repository_id == repository_id(selected)
        assert not (selected / "catalog-info.yaml").exists()


@pytest.mark.parametrize("literal_area", ["area ", "nested/area\u00a0"], ids=["space", "nbsp"])
def test_navigation_profile_preserves_literal_directory_scope(
    catalog_case: CatalogCase, literal_area: str
) -> None:
    case = catalog_case
    trimmed_area = literal_area.rstrip()
    for area, value in ((trimmed_area, 7), (literal_area, 42)):
        directory = case.repository / area
        directory.mkdir(parents=True)
        (directory / "worker.py").write_text(f"def answer():\n    return {value}\n")
    neighbor = _navigation_profile(case, path=trimmed_area, limit=1)
    selected = _navigation_profile(
        case,
        path=literal_area,
        limit=1,
        expected_source_authority_id=neighbor["source_authority"]["authority_id"],
    )
    for profile, area in ((neighbor, trimmed_area), (selected, literal_area)):
        assert profile["selection"]["path"] == area
        assert [target["target"] for target in profile["targets"]] == [area + "/worker.py::answer"]
        assert (
            profile["targets"][0]["source_identity"]
            == (profile["technical_evidence"]["profile"]["targets"][0]["source_identity"])
        )
    selected_target = selected["targets"][0]
    assert selected_target["source_identity"] != neighbor["targets"][0]["source_identity"]
    exact = _navigation_profile(
        case,
        targets=[selected_target["target"]],
        expected_source_authority_id=selected["source_authority"]["authority_id"],
    )
    assert exact["source_authority"] == selected["source_authority"] == neighbor["source_authority"]
    for key in ("target", "source_identity", "first_line", "last_line"):
        assert exact["targets"][0][key] == selected_target[key]
    assert not case.runtime.runs.history().items
