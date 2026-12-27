from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from hashmarks.codemap.indexing_lifecycle import RepositoryIndex
from hashmarks.codemap.structural_locality import RepositoryStructure
from hashmarks.evidence_presentation import present_repository_evidence

from oh_goon.integrations.hashmarks import (
    observe_repository_navigation,
    validate_repository_navigation_request,
)
from oh_goon.integrations.hashmarks.repository_exploration import _validate_navigation_profile


def _repository(root: Path) -> Path:
    root.mkdir()
    (root / "alpha.py").write_text(
        "from beta import beta\n\ndef first():\n    return beta()\n\n"
        "def second():\n    value = 2\n    return value\n"
    )
    (root / "beta.py").write_text("def beta():\n    return 1\n")
    return root


def test_native_profiles_bind_scope_symbols_and_preserve_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path / "repo")
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    synchronize = RepositoryIndex.sync
    syncs = []

    def sync(index: RepositoryIndex, *args: Any, **kwargs: Any) -> Any:
        syncs.append(index)
        return synchronize(index, *args, **kwargs)

    monkeypatch.setattr(RepositoryIndex, "sync", sync)
    automatic = observe_repository_navigation(root, path="alpha.py", limit=1)
    assert len(syncs) == 1
    profile = automatic["profile"]
    assert profile["selection"] == {
        "basis": "longest-indexed-callables",
        "path": "alpha.py",
        "limit": 1,
        "eligible_count": 2,
        "selected_count": 1,
        "omitted_count": 1,
    }
    assert [row["target"] for row in profile["targets"]] == ["alpha.py::second"]
    targets = ["alpha.py::first", "alpha.py::second"]
    explicit = observe_repository_navigation(root, targets=targets)
    assert len(syncs) == 2
    profile = explicit["profile"]
    assert [row["target"] for row in profile["targets"]] == targets
    assert profile["summary"]["file_count"] == 2
    assert profile["summary"]["symbol_count"] == 3
    assert profile["selection"]["omitted_count"] == 0
    assert profile["provider_implementation_identity"] == explicit["producer_identity"]
    assert explicit["presentation"] == present_repository_evidence(profile, format="compact")
    assert profile["negative_evidence_admissible"] is False
    assert profile["execution_effect"] == "none"
    assert before == {path.name: path.read_bytes() for path in root.iterdir()}


def test_typescript_preserves_native_capability_limits_and_unknown_negative_evidence(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "view.ts").write_text("export function render() { return 'hello'; }\n")
    validate_repository_navigation_request()
    observed = observe_repository_navigation(root, path="view.ts")
    profile = observed["profile"]
    assert profile["selection"]["limit"] == 8
    assert [row["target"] for row in profile["targets"]] == ["view.ts::render"]
    assert profile["targets"][0]["dimensions"]["verifier_file_count"] == 0
    target = profile["targets"][0]
    assert target["language"] == "typescript"
    assert target["coverage"]["call_analysis"] == "unavailable"
    assert profile["coverage"]["languages"][0]["builtin_call_extraction"] == "not-emitted"
    assert profile["negative_evidence_admissible"] is False
    assert observed["presentation"] == present_repository_evidence(profile, format="compact")


@pytest.mark.parametrize("area", ["area ", "nested/area\u00a0"])
def test_native_literal_directory_scope_preserves_whitespace_in_names(
    tmp_path: Path, area: str
) -> None:
    root = tmp_path / "repo"
    for path, value in ((area, 42), (area.rstrip(), 7)):
        directory = root / path
        directory.mkdir(parents=True)
        (directory / "worker.py").write_text(f"def answer():\n    return {value}\n")
    target = area + "/worker.py::answer"
    validate_repository_navigation_request(path=area)
    validate_repository_navigation_request(targets=[target])
    exact = observe_repository_navigation(root, targets=[target])["profile"]
    neighbor = observe_repository_navigation(root, path=area.rstrip())["profile"]
    assert [row["target"] for row in exact["targets"]] == [target]
    assert [row["target"] for row in neighbor["targets"]] == [area.rstrip() + "/worker.py::answer"]

    automatic = observe_repository_navigation(root, path=area)["profile"]
    assert automatic["selection"]["path"] == area
    assert automatic["selection"]["eligible_count"] == 1
    assert automatic["targets"] == exact["targets"]


def test_native_visibility_and_private_source_exclusions_remain_in_force(tmp_path: Path) -> None:
    root = _repository(tmp_path / "repo")
    policy = root / ".hashmarks-context.toml"
    policy.write_text('[[rule]]\npattern = "beta.py"\nindex = false\nvisibility = "deny"\n')
    original_policy = policy.read_bytes()
    private = root / "docs/certification/answers"
    private.mkdir(parents=True)
    (private / "hidden.py").write_text("def private_answer(): return 42\n")
    profile = observe_repository_navigation(root)["profile"]
    assert [row["target"] for row in profile["targets"]] == ["alpha.py::second", "alpha.py::first"]
    with pytest.raises(ValueError, match="unavailable"):
        observe_repository_navigation(root, targets=["beta.py::beta"])
    with pytest.raises(ValueError, match="unavailable"):
        observe_repository_navigation(
            root, targets=["docs/certification/answers/hidden.py::private_answer"]
        )
    excluded = observe_repository_navigation(root, path="docs/certification/answers")["profile"]
    assert excluded["targets"] == []
    assert excluded["negative_evidence_admissible"] is False
    assert policy.read_bytes() == original_policy


def test_policy_change_during_navigation_rejects_the_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path / "repo")
    observe = RepositoryStructure.navigation_profile

    def change_policy(structure: RepositoryStructure, *args: Any, **kwargs: Any) -> Any:
        packet = observe(structure, *args, **kwargs)
        (root / ".hashmarks-context.toml").write_text(
            '[[rule]]\npattern = "**"\nvisibility = "deny"\n'
        )
        return packet

    monkeypatch.setattr(RepositoryStructure, "navigation_profile", change_policy)
    with pytest.raises(ValueError, match="policy changed"):
        observe_repository_navigation(root)


@pytest.mark.parametrize(
    "selection",
    [
        {"path": "../outside"},
        {"path": "/outside"},
        {"path": "./alpha.py"},
        {"path": "pkg/"},
        {"path": "pkg\\alpha.py"},
        {"path": " "},
        {"path": "alpha.py\x00"},
        {"path": "\ud800"},
        {"limit": 0},
        {"limit": 17},
        {"limit": True},
        {"targets": []},
        {"targets": "alpha.py::first"},
        {"targets": [f"alpha.py::first{i}" for i in range(17)]},
        {"targets": ["alpha.py::first"], "limit": 1},
        {"targets": ["alpha.py::first"], "path": "."},
        {"targets": ["./alpha.py::first"]},
        {"targets": ["alpha.py ::first"]},
        {"targets": ["alpha.py:: first"]},
        {"targets": ["alpha.py::\udc00"]},
        {"targets": ["alpha.py::first", "alpha.py::first"]},
    ],
)
def test_invalid_navigation_selection_fails_before_source_work(
    tmp_path: Path, selection: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        validate_repository_navigation_request(**selection)
    with pytest.raises(ValueError):
        observe_repository_navigation(tmp_path / "missing-repository", **selection)


def test_navigation_transport_rejects_changed_authority_selection_and_presentation(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path / "repo")
    targets = ["alpha.py::first"]
    original = observe_repository_navigation(root, targets=targets)
    for key, value in (
        ("provider_implementation_identity", "different-runtime"),
        ("negative_evidence_admissible", True),
        ("execution_effect", "execute"),
        ("repository_identity", None),
    ):
        profile = deepcopy(original["profile"])
        profile[key] = value
        presentation = present_repository_evidence(profile, format="compact")
        with pytest.raises(ValueError):
            _validate_navigation_profile(profile, presentation, targets=targets)
    with pytest.raises(ValueError, match="requested symbols"):
        _validate_navigation_profile(
            original["profile"], original["presentation"], targets=["alpha.py::second"]
        )
    shown = deepcopy(original["presentation"])
    shown["source_evidence_identity"] = "different-observation"
    with pytest.raises(ValueError, match="differs from native"):
        _validate_navigation_profile(original["profile"], shown, targets=targets)


def test_native_selection_limits_preserve_visibility_and_exact_target_facts(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path / "repo")
    (root / ".hashmarks-context.toml").write_text(
        '[[rule]]\npattern = "beta.py"\nvisibility = "outline"\n'
    )
    (root / "view.ts").write_text("export function render() { return 'hello'; }\n")
    (root / "unsupported.unknown").write_text("def invisible(): return 42\n")
    (root / "broken.py").write_text("def broken(:\n")
    private = root / "docs/certification/answers"
    private.mkdir(parents=True)
    (private / "hidden.py").write_text("def hidden(): return 42\n")

    for limit in (1, 2, 16):
        automatic = observe_repository_navigation(root, limit=limit)["profile"]
        selected = min(limit, 3)
        assert automatic["selection"] == {
            "basis": "longest-indexed-callables",
            "path": ".",
            "limit": limit,
            "eligible_count": 3,
            "selected_count": selected,
            "omitted_count": 3 - selected,
        }
        targets = [row["target"] for row in automatic["targets"]]
        exact = observe_repository_navigation(root, targets=targets)["profile"]
        assert exact["targets"] == automatic["targets"]
        assert exact["summary"] == automatic["summary"]
        assert exact["negative_evidence_admissible"] is False

    for path in ("beta.py", "broken.py", "unsupported.unknown", "docs/certification/answers"):
        empty = observe_repository_navigation(root, path=path)["profile"]
        assert empty["selection"]["eligible_count"] == 0
        assert empty["selection"]["selected_count"] == 0
        assert empty["selection"]["omitted_count"] == 0
        assert empty["targets"] == []
        assert empty["negative_evidence_admissible"] is False


@pytest.mark.parametrize(
    "alteration",
    ["duplicate-target", "underfilled-selection", "unrequested-overlap", "producer-version"],
)
def test_navigation_transport_rejects_disagreement_in_automatic_sample(
    tmp_path: Path, alteration: str
) -> None:
    root = _repository(tmp_path / "repo")
    original = observe_repository_navigation(root, path="alpha.py", limit=2)
    assert (
        _validate_navigation_profile(
            original["profile"], original["presentation"], path="alpha.py", limit=2
        )
        == original["profile"]
    )
    profile = deepcopy(original["profile"])
    if alteration == "duplicate-target":
        profile["targets"][1] = deepcopy(profile["targets"][0])
    elif alteration == "underfilled-selection":
        profile["targets"].pop()
        profile["selection"]["selected_count"] = 1
        profile["selection"]["omitted_count"] = 1
    elif alteration == "unrequested-overlap":
        profile["overlap"] = {"groups": []}
    else:
        profile["provider_version"] = "different-version"
    presentation = present_repository_evidence(profile, format="compact")
    with pytest.raises(ValueError):
        _validate_navigation_profile(profile, presentation, path="alpha.py", limit=2)


@pytest.mark.parametrize("changed", ["generation", "workspace_fingerprint"])
def test_navigation_rejects_parse_counts_from_another_index(tmp_path, monkeypatch, changed):
    root = _repository(tmp_path / "repo")
    assert observe_repository_navigation(root, overlap=True)["repository_parse_errors"] == 0
    status = RepositoryIndex.status

    def stale(index):
        observed = status(index)
        observed[changed] = -1 if changed == "generation" else "stale"
        return observed

    monkeypatch.setattr(RepositoryIndex, "status", stale)
    with pytest.raises(ValueError, match="Navigation and index observations differ"):
        observe_repository_navigation(root, overlap=True)
