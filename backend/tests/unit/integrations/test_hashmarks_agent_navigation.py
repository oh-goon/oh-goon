from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hashmarks.evidence_presentation import present_repository_evidence

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.integrations.hashmarks import prompt_observation, repository_observation


@pytest.fixture(scope="module")
def navigation_capture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("navigation-capture")
    source = root / "repo" / "src"
    source.mkdir(parents=True)
    (source / "worker.py").write_text(
        "def first():\n    return helper()\n\n"
        "def second():\n    return 2\n\n"
        "def helper():\n    return 1\n",
        encoding="utf-8",
    )
    (root / "repo" / "other.py").write_text("def outside():\n    return 3\n")
    return root


@pytest.fixture(scope="module")
def navigation_packet(navigation_capture: Path) -> dict[str, Any]:
    return repository_observation(
        navigation_capture,
        tool="navigation_profile",
        query=json.dumps({"path": "src", "limit": 2}),
        capture_identity="captured-navigation-source",
    )


def disclose(packet: dict[str, Any], **kwargs: Any) -> str:
    return prompt_observation(
        json.dumps(packet),
        expected_capture_identity="captured-navigation-source",
        expected_navigation_request={"path": "src", "limit": 2},
        **kwargs,
    )


def test_native_navigation_reaches_prompt_without_reselecting_facts(
    navigation_packet: dict[str, Any],
) -> None:
    before = json.dumps(navigation_packet, sort_keys=True)
    profile = navigation_packet["navigation_profile"]
    assert profile["selection"]["selected_count"] == 2
    assert profile["selection"]["eligible_count"] == 3
    assert profile["selection"]["omitted_count"] == 1
    assert profile["negative_evidence_admissible"] is False
    assert profile["execution_effect"] == "none"
    projected = json.loads(disclose(navigation_packet))
    assert projected["navigation_profile"] == present_repository_evidence(profile, format="compact")
    assert projected["capture_identity"] == "captured-navigation-source"
    assert projected["repository_absence"] == "not-claimed"
    assert (
        projected["producer_implementation_identity"] == profile["provider_implementation_identity"]
    )
    assert json.dumps(navigation_packet, sort_keys=True) == before


def test_exact_navigation_selection_is_bound_to_the_requested_occurrence(
    navigation_capture: Path,
) -> None:
    request = {"targets": ["src/worker.py::second"]}
    packet = repository_observation(
        navigation_capture,
        tool="navigation_profile",
        query=json.dumps(request),
        capture_identity="same-source",
    )
    target = packet["navigation_profile"]["targets"][0]
    assert target["target"] == "src/worker.py::second"
    assert target["lines"] == [4, 5]
    projected = json.loads(
        prompt_observation(
            json.dumps(packet),
            expected_capture_identity="same-source",
            expected_navigation_request=request,
        )
    )
    assert projected["navigation_profile"] == packet["presentation"]
    with pytest.raises(FleetPlanInvalid, match="requested selection"):
        prompt_observation(
            json.dumps(packet),
            expected_capture_identity="same-source",
            expected_navigation_request={"targets": ["src/worker.py::first"]},
        )


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("provider_implementation_identity", "sha256:" + "0" * 64),
        ("negative_evidence_admissible", True),
        ("execution_effect", "execute"),
    ],
)
def test_navigation_prompt_refuses_strengthened_or_foreign_native_evidence(
    navigation_packet: dict[str, Any], field: str, replacement: object
) -> None:
    packet = copy.deepcopy(navigation_packet)
    packet["navigation_profile"][field] = replacement
    # Even a freshly rendered display cannot grant a different producer or
    # stronger authority than this read-only captured-source operation.
    packet["presentation"] = present_repository_evidence(
        packet["navigation_profile"], format="compact"
    )
    with pytest.raises(FleetPlanInvalid):
        disclose(packet)


def test_navigation_prompt_refuses_changed_display_or_selection(
    navigation_packet: dict[str, Any],
) -> None:
    packet = copy.deepcopy(navigation_packet)
    packet["presentation"]["unexpected_claim"] = "all tests passed"
    with pytest.raises(FleetPlanInvalid):
        disclose(packet)
    packet = copy.deepcopy(navigation_packet)
    packet["navigation_profile"]["selection"]["path"] = "elsewhere"
    packet["presentation"] = present_repository_evidence(
        packet["navigation_profile"], format="compact"
    )
    with pytest.raises(FleetPlanInvalid):
        disclose(packet)


@pytest.mark.parametrize("changed_limit", [True, 1.0])
def test_navigation_prompt_binds_the_json_type_of_the_requested_limit(
    navigation_capture: Path, changed_limit: object
) -> None:
    packet = repository_observation(
        navigation_capture,
        tool="navigation_profile",
        query='{"path":"src","limit":1}',
        capture_identity="same-source",
    )

    def project() -> str:
        return prompt_observation(
            json.dumps(packet),
            expected_capture_identity="same-source",
            expected_navigation_request={"limit": 1, "path": "src"},
        )

    assert json.loads(project())["navigation_profile"] == packet["presentation"]
    packet["navigation_request"]["limit"] = changed_limit
    with pytest.raises(FleetPlanInvalid, match="requested selection"):
        project()


def test_navigation_prompt_preserves_capture_and_explicit_request_boundary(
    navigation_packet: dict[str, Any],
) -> None:
    with pytest.raises(FleetPlanInvalid, match="capture differs"):
        prompt_observation(
            json.dumps(navigation_packet),
            expected_capture_identity="different-source",
            expected_navigation_request={"path": "src", "limit": 2},
        )
    with pytest.raises(FleetPlanInvalid, match="requested selection"):
        prompt_observation(
            json.dumps(navigation_packet), expected_capture_identity="captured-navigation-source"
        )
    with pytest.raises(FleetPlanInvalid, match="requested selection"):
        disclose(navigation_packet, expected_source_locator="src/worker.py::first")


def test_navigation_presentation_fits_intact_or_fails_disclosure(
    navigation_packet: dict[str, Any],
) -> None:
    full = disclose(navigation_packet)
    assert disclose(navigation_packet, max_chars=len(full)) == full
    with pytest.raises(FleetPlanInvalid, match="exceeds the prompt budget"):
        disclose(navigation_packet, max_chars=len(full) - 1)


@pytest.mark.parametrize("query", [None, "{invalid", "[]", '{"overlap":true}'])
def test_navigation_rejects_unsupported_request_before_observation(
    tmp_path: Path, query: str | None
) -> None:
    # There is deliberately no source workspace: malformed transport must fail
    # at its input boundary before creating or indexing any repository state.
    with pytest.raises(ValueError):
        repository_observation(
            tmp_path, tool="navigation_profile", query=query, capture_identity="capture"
        )
    assert not (tmp_path / "evidence-state").exists()


@pytest.mark.parametrize(
    "selection",
    [
        {"path": "../outside"},
        {"path": "\ud800"},
        {"targets": ["worker.py::\udc00"]},
        {"targets": []},
        {"targets": ["worker.py::answer"], "limit": 1},
        {"limit": 17},
    ],
)
def test_navigation_rejects_invalid_selection_before_creating_native_state(
    tmp_path: Path, selection: dict[str, Any]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "worker.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    state = tmp_path / "rejected-state"
    with pytest.raises(ValueError):
        repository_observation(
            tmp_path,
            tool="navigation_profile",
            query=json.dumps(selection),
            capture_identity="native-capture",
            state_directory=state,
        )
    assert not state.exists()


@pytest.mark.process
def test_navigation_uses_the_installed_captured_source_command(
    navigation_capture: Path, tmp_path: Path
) -> None:
    query = tmp_path / "navigation-query.json"
    query.write_text(json.dumps({"targets": ["src/worker.py::second"]}))
    with (
        (tmp_path / "profile.json").open("w+b") as output,
        (tmp_path / "errors.txt").open("w+b") as errors,
    ):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "oh_goon.integrations.hashmarks",
                "--root",
                str(navigation_capture),
                "--state-directory",
                str(tmp_path / "state"),
                "--tool",
                "navigation_profile",
                "--query-file",
                str(query),
                "--capture-identity",
                "native-capture",
            ],
            cwd=tmp_path,
            stdout=output,
            stderr=errors,
            check=False,
            timeout=30,
        )
        output.seek(0)
        data = output.read(1_048_577)
        errors.seek(0)
        diagnostic = errors.read(65_537)
    assert result.returncode == 0, diagnostic.decode("utf-8", errors="replace")
    assert len(data) <= 1_048_576
    packet = json.loads(data)
    assert packet["capture_identity"] == "native-capture"
    assert packet["navigation_request"] == {"targets": ["src/worker.py::second"]}
    assert packet["navigation_profile"]["targets"][0]["target"] == "src/worker.py::second"
    assert packet["presentation"] == present_repository_evidence(
        packet["navigation_profile"], format="compact"
    )
