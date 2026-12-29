"""Admit relevant development proof, then delegate to the original check owners."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
import tempfile
import threading
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import ConfigDict, Field

from oh_goon.core.models.base import ImmutableModel
from oh_goon.engine.command import CommandCancelledError, CommandTimeoutExpired, run_command
from oh_goon.integrations.exact_file_write import (
    exact_file_write_lock,
    prepared_text_file,
    replace_prepared_file,
)
from oh_goon.integrations.hashmarks import (
    nominate_changed_verification,
    project_dependency_verification,
    require_current_dependency_environment,
    require_hashmarks_environment,
    require_loaded_hashmarks_runtime,
    validate_required_dependency_introductions,
)
from oh_goon.integrations.native_uv_lock import compare_native_uv_dependency_artifacts
from oh_goon.repository_tooling import python_project_checks
from oh_goon.repository_tooling.frontend_test_results import (
    collect_native_playwright,
    collect_native_vitest,
    native_frontend_temporary_base,
    native_playwright_arguments,
    playwright_verification_report,
    require_native_playwright_collection,
    require_native_playwright_outcome,
    require_native_vitest_collection,
    require_native_vitest_files,
    vitest_outcomes,
)
from oh_goon.repository_tooling.pytest_member_selection import collect_native_pytest
from oh_goon.repository_tooling.pytest_process_environment import resolve_pytest_invocation
from oh_goon.repository_tooling.pytest_resource_budget import resolve_pytest_resource_budget
from oh_goon.repository_tooling.release.package_slim import canonical_source_identity
from oh_goon.repository_tooling.verification_gate_control import (
    BOUNDED_BUILD_PROOF,
    DOCUMENTATION_ASSET_OBLIGATION,
    DOCUMENTATION_PROOF_OBLIGATION,
    DOCUMENTATION_PROOF_TEST,
    HASHMARKS_UPGRADE_OBLIGATION,
    HASHMARKS_UPGRADE_TESTS,
    STATIC_PROJECT_OBLIGATION,
    STATIC_PROJECT_OWNERS,
    VERIFICATION_SUPPORT_OBLIGATION,
    admitted_documentation_assets,
    admitted_static_projects,
    behavioral_pytest_targets,
    bounded_verification_support_targets,
    certification_deferred_scope,
    documentation_asset_candidates,
    documentation_proof_paths,
    get_bounded_owner_proofs,
    hashmarks_upgrade_intent,
    is_generated_contract_path,
    is_grader_answer_material,
    is_verification_policy_path,
    native_changed_paths,
    non_executable_documentation,
    require_bounded_owner_proofs,
    require_certification_deferred_scope,
    require_native_pytest_pass,
    require_verification_support_proof,
    required_policy_obligations,
    required_policy_tests,
    required_static_obligations,
    static_project_candidates,
    static_project_context,
    verification_transport_limit,
)

ROOT = Path(__file__).resolve().parents[4]
_SCHEMA: Literal["oh-goon.development-verification/v1"] = "oh-goon.development-verification/v1"
_MERGE_MARKER = "not certification and not slow and not daily"
# These campaigns launch multiple real workers per case. A shared batch of
# 64 exhausted the hosted window in serial timeout recovery. Give each
# admitted case its own ordinary batch without selecting any extra work.
_NATIVE_RECOVERY_SUITE = (
    "backend/tests/integration/services/test_native_agent_regression_recovery.py"
)
_CAMPAIGN_PROCESS_SUITES = frozenset(
    {
        "backend/tests/integration/api/test_agent_campaign_controls.py",
        "backend/tests/integration/services/test_agent_goal_milestones.py",
        "backend/tests/integration/services/test_agent_provider_failover.py",
        "backend/tests/integration/services/test_agent_regression_recovery.py",
        "backend/tests/integration/services/test_agent_review_repair_loop.py",
        "backend/tests/integration/services/test_campaign_supervision_rollout.py",
        "backend/tests/integration/services/test_cli_campaign_control.py",
        "backend/tests/integration/services/test_cli_goal_milestones.py",
        "backend/tests/integration/services/test_cli_workflow_lifecycle.py",
        "backend/tests/integration/services/test_training_cli_lifecycle.py",
        "backend/tests/integration/test_agent_bounded_repair.py",
        _NATIVE_RECOVERY_SUITE,
    }
)
_PYTEST_BATCH_SECONDS = 180
_STATIC = Literal["python", "frontend", "architecture", "generated", "package"]


class ChangeVerificationPlan(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["oh-goon.development-verification/v1"] = _SCHEMA
    base: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    candidate: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    requested_head: str | None = None
    source_identity: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    changed_paths: tuple[str, ...]
    removed_paths: tuple[str, ...] = ()
    static: tuple[_STATIC, ...]
    pytest: tuple[str, ...]
    project_pytest: tuple[str, ...] = ()
    frontend: tuple[str, ...]
    browser: tuple[str, ...] = ()
    unverified: tuple[str, ...]
    evidence: dict[str, Any]
    behavioral_status: Literal["REQUIRED", "NOT_APPLICABLE"]
    policy_status: Literal["REVIEW_REQUIRED", "ORDINARY"]
    obligations: tuple[str, ...] = ()


def _git(root: Path, *arguments: str) -> str:
    result = run_command(
        "git",
        "-C",
        str(root),
        *arguments,
        timeout=20,
        max_capture_bytes_per_stream=4 * 1024 * 1024,
        require_process_group_quiescence=True,
        parent_death_signal=True,
    )
    if result.returncode != 0 or result.stdout_truncated:
        raise ValueError("Git comparison is incomplete or unavailable")
    return result.stdout


def _base_dependency_bytes(root: Path, base: str, path: str) -> bytes:
    if path not in {"backend/uv.lock", "backend/pyproject.toml"}:
        raise ValueError("Unsupported native dependency capture")
    observed = run_command(
        "git",
        "-C",
        str(root),
        "show",
        f"{base}:{path}",
        timeout=20,
        max_capture_bytes_per_stream=4 * 1024 * 1024,
        require_process_group_quiescence=True,
        parent_death_signal=True,
        retain_output_tail=True,
    )
    encoded = observed.stdout.encode("utf-8")
    raw = observed.stdout_evidence
    if (
        observed.returncode
        or observed.stdout_truncated
        or raw is None
        or raw.byte_count != len(encoded)
        or raw.sha256 != hashlib.sha256(encoded).hexdigest()
    ):
        raise ValueError("Native base lock transport does not preserve its exact source bytes")
    return encoded


def _base_lock_bytes(root: Path, base: str) -> bytes:
    return _base_dependency_bytes(root, base, "backend/uv.lock")


def _current_dependency_bytes(root: Path, path: str) -> bytes:
    if path not in {"backend/uv.lock", "backend/pyproject.toml"}:
        raise ValueError("Unsupported native dependency capture")
    source = root / path
    if source.is_symlink() or not source.is_file():
        raise ValueError("Native dependency input must be a regular project file")
    with source.open("rb") as stream:
        captured = stream.read(4 * 1024 * 1024 + 1)
    if not captured or len(captured) > 4 * 1024 * 1024:
        raise ValueError("Native dependency input is empty or exceeds its byte budget")
    return captured


def _native_hashmarks_artifact_comparison(root: Path, base: str) -> dict[str, Any]:
    """Retain uv's non-Hashmarks export proof for the two exact dependency revisions."""
    return compare_native_uv_dependency_artifacts(
        before_manifest=_base_dependency_bytes(root, base, "backend/pyproject.toml"),
        before_lock=_base_lock_bytes(root, base),
        after_manifest=_current_dependency_bytes(root, "backend/pyproject.toml"),
        after_lock=_current_dependency_bytes(root, "backend/uv.lock"),
        excluded_packages=("hashmarks",),
    )


def capture_change(
    root: Path, base: str, candidate: str | None
) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    base_sha = _git(root, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
    head = _git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    if (
        candidate is not None
        and head != _git(root, "rev-parse", "--verify", f"{candidate}^{{commit}}").strip()
    ):
        raise ValueError("Effective checkout differs from the requested candidate")
    arguments = (base_sha, head) if candidate is not None else (base_sha,)
    changed, removed = native_changed_paths(
        _git(root, "diff", "--name-status", "-z", "--find-renames", *arguments)
    )
    paths = set(changed)
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    dirty = _git(root, "diff", "--name-only", "HEAD").strip()
    if candidate is not None and (dirty or any(untracked)):
        raise ValueError("Hosted candidate has uncommitted or untracked source")
    if candidate is None:
        paths.update(path for path in untracked if path)
    for path in paths:
        if Path(path).is_absolute() or ".." in Path(path).parts or "\n" in path:
            raise ValueError("Git comparison contains an unsafe path")
    return base_sha, head, tuple(sorted(paths)), removed


def _backend_dependency_intent(
    root: Path, base: str, paths: tuple[str, ...]
) -> tuple[bool, bool, bool]:
    """Classify authored intent without deciding native dependency compatibility."""
    if "backend/pyproject.toml" not in paths:
        return False, False, False
    previous = tomllib.loads(_git(root, "show", f"{base}:backend/pyproject.toml"))
    with (root / "backend/pyproject.toml").open("r", encoding="utf-8") as stream:
        manifest = stream.read(4 * 1024 * 1024 + 1)
    if len(manifest) > 4 * 1024 * 1024:
        raise ValueError("Dependency declaration exceeds its transport bound")
    current = tomllib.loads(manifest)
    previous_project, current_project = previous.get("project", {}), current.get("project", {})
    runtime_changed = previous_project.get("dependencies") != current_project.get("dependencies")
    unsupported = (
        any(
            previous_project.get(key) != current_project.get(key)
            for key in ("optional-dependencies", "requires-python", "dynamic")
        )
        or any(
            previous.get(key) != current.get(key) for key in ("dependency-groups", "build-system")
        )
        or any(
            previous.get("tool", {}).get(key) != current.get("tool", {}).get(key)
            for key in ("uv", "hatch", "setuptools")
        )
    )
    return runtime_changed or unsupported, unsupported, hashmarks_upgrade_intent(previous, current)


def _same_dependency_receipt(left: object, right: object) -> bool:
    """Preserve JSON value types when comparing repeated native evidence."""
    try:
        return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
            right, sort_keys=True, allow_nan=False
        )
    except (TypeError, ValueError, RecursionError):
        return False


def _bounded_dependency_scope(
    evidence: Mapping[str, Any], base: str, *, selected_files: set[str] | None = None
) -> bool:
    """Admit positive native chains without promoting their residual coverage."""
    bundle = evidence.get("dependency_changes")
    if not isinstance(bundle, Mapping):
        return False
    if (
        bundle.get("schema") != "oh-goon.changed-dependency-consumers/v1"
        or bundle.get("lock_path") != "backend/uv.lock"
        or bundle.get("base_revision") != base
        or not bundle.get("before_member_revision")
        or bundle.get("truncation") != "complete"
        or bundle.get("unaccounted_changes", [])
    ):
        return False
    current = bundle.get("after_assessment", {}).get("source_scope", {})
    if (
        current.get("availability") != "available"
        or current.get("freshness") != "current"
        or current.get("source_equivalence") != "proven"
    ):
        return False
    before, after = bundle.get("before_observation", {}), bundle.get("after_observation", {})
    delta = bundle.get("delta", {})
    if delta.get("comparability") != "comparable" or any(
        not observation.get("observation_identity")
        or delta.get(f"{endpoint}_observation_identity") != observation["observation_identity"]
        for endpoint, observation in (("before", before), ("after", after))
    ):
        return False
    nodes = bundle.get("changed_node_ids")
    metadata = bundle.get("metadata")
    environment = bundle.get("environment")
    if (
        not isinstance(nodes, list)
        or not nodes
        or any(not isinstance(node, str) or not node for node in nodes)
        or len(nodes) != len(set(nodes))
        or not isinstance(metadata, list)
        or len(metadata) != len(nodes)
        or any(not isinstance(row, Mapping) for row in metadata)
        or {row.get("node_id") for row in metadata} != set(nodes)
        or not isinstance(environment, Mapping)
        or environment.get("metadata_discovery") != "importlib.metadata.distributions"
        or environment.get("producer_implementation_identity")
        != evidence.get("producer_implementation_identity")
        or any(
            not isinstance(environment.get(key), str) or not environment[key]
            for key in ("python_executable", "python_prefix", "python_version")
        )
    ):
        return False
    if any(
        row.get("discovery") != "importlib.metadata.distributions"
        or any(
            not isinstance(row.get(key), str) or not row[key]
            for key in (
                "component_id",
                "name",
                "version",
                "distribution_root",
                "metadata_path",
                "record_path",
                "metadata_member_revision",
                "record_member_revision",
            )
        )
        for row in metadata
    ):
        return False
    transitions = delta.get("component_selection_transitions", [])
    try:
        introduced = validate_required_dependency_introductions(bundle)
    except (ValueError, TypeError, KeyError):
        return False
    replaced_nodes = set(nodes) - introduced.keys()
    if (
        set(delta.get("selections_added", [])) != set(nodes)
        or len(delta.get("selections_added", [])) != len(nodes)
        or delta.get("selections_changed")
        or delta.get("components_removed")
        or delta.get("components_changed")
        or not isinstance(transitions, list)
        or len(transitions) != len(replaced_nodes)
        or any(
            not isinstance(transition, Mapping)
            or len(transition.get("added", [])) != 1
            or len(transition.get("removed", [])) != 1
            or transition.get("changed")
            for transition in transitions
        )
    ):
        return False
    added = {transition["added"][0]["node_id"] for transition in transitions}
    removed = {transition["removed"][0]["node_id"] for transition in transitions}
    if added != replaced_nodes or removed != set(delta.get("selections_removed", [])):
        return False
    endpoints = {row["selection"]["node_id"]: row for row in delta["selection_changes"]["added"]}
    for row in metadata:
        endpoint = endpoints.get(row["node_id"], {})
        selection = endpoint.get("selection", {})
        component = endpoint.get("component", {})
        if (
            selection.get("component_id") != row["component_id"]
            or selection.get("version") != row["version"]
            or component.get("name") != row["name"]
            or component.get("ecosystem") != "pypi"
            or row["node_id"] not in introduced
            and not any(
                transition.get("component_id") == row["component_id"]
                and transition["added"][0]["node_id"] == row["node_id"]
                for transition in transitions
            )
        ):
            return False
    scope = bundle.get("consumer_scope", {})
    selection = bundle.get("source_selection", {})
    packets = bundle.get("consumer_packets")
    verifications = bundle.get("verification_packets")
    if (
        scope.get("completeness") != "incomplete"
        or scope.get("negative_evidence") != "not-admissible"
        or selection.get("owner") != "hashmarks.files.iter_files"
        or selection.get("prefix") != "backend/src"
        or selection.get("suffix") != ".py"
        or selection.get("scope") != "explicit-backend-runtime-python-sources"
        or selection.get("consumer_completeness") != "not-claimed"
        or not isinstance(packets, list)
        or not packets
        or any(not isinstance(packet, dict) for packet in packets)
        or not isinstance(verifications, list)
        or len(verifications) != len(packets)
        or any(not isinstance(packet, dict) for packet in verifications)
        or not _same_dependency_receipt(
            packets, [packet.get("consumer_packet") for packet in verifications]
        )
    ):
        return False
    observed_paths: set[str] = set()
    for packet in packets:
        source_scope = packet.get("source_scope", {})
        if (
            packet.get("truncation") != "complete"
            or packet.get("observation_identity") != after.get("observation_identity")
            or not after.get("repository_binding")
            or packet.get("repository_binding") != after["repository_binding"]
            or set(packet.get("selected_node_ids", [])) != set(nodes)
            or source_scope.get("completeness") != "complete"
            or source_scope.get("unavailable")
        ):
            return False
        observed_paths.update(source_scope.get("paths", []))
    if not observed_paths or observed_paths != set(scope.get("paths", [])):
        return False
    lock_rows = [
        row
        for row in evidence.get("observations", [])
        if row.get("changed_path") == "backend/uv.lock"
    ]
    chains = bundle.get("chains")
    if (
        len(lock_rows) != 1
        or lock_rows[0].get("state") != "LINKED"
        or lock_rows[0].get("stale") is True
        or not isinstance(chains, list)
        or not chains
        or not _same_dependency_receipt(lock_rows[0].get("dependency_chain"), chains)
        or any(not isinstance(chain, Mapping) for chain in chains)
        or {chain.get("node_id") for chain in chains} != set(nodes)
    ):
        return False
    nominations = lock_rows[0].get("nominations", [])
    try:
        projected = [
            chain
            for packet in verifications
            for chain in project_dependency_verification(packet, after)
        ]
    except (KeyError, TypeError, ValueError):
        return False
    if not _same_dependency_receipt(projected, chains):
        return False
    for chain in chains:
        nomination = chain["nomination"]
        if (
            not chain["source_path"].startswith("backend/src/")
            or chain["consumer_node_id"] != introduced.get(chain["node_id"], chain["node_id"])
            or not any(_same_dependency_receipt(nomination, row) for row in nominations)
            or nomination.get("workspace_prefix") != ""
            or nomination["nomination"].get("runner_evidence") != "pytest"
            or any(
                row["relation_kind"] not in {"direct-reference", "bounded-indirect-reference"}
                for row in nomination["relationships"]
            )
        ):
            return False
    return selected_files is None or {
        chain["node_id"]
        for chain in chains
        if chain["nomination"]["nomination"]["verification_target"]["path"] in selected_files
    } == set(nodes)


def _collect_pytest_proof(
    root: Path,
    evidence: dict[str, Any],
    pytest: set[str],
    required: tuple[str, ...],
) -> tuple[set[str], list[str]]:
    invocation = replace(
        resolve_pytest_invocation(qualified=True, pytest_config=root / "backend/pyproject.toml"),
        cwd=root,
        source_root=root,
    )
    collection = collect_native_pytest(
        tuple(root / path for path in sorted(pytest)), marker=_MERGE_MARKER, invocation=invocation
    )
    if collection.runtime and collection.runtime.get("marker_expression") != _MERGE_MARKER:
        raise ValueError("Native ordinary pytest collection changed its marker")
    selected_files = {row["file"] for row in collection.selected}
    if not selected_files <= {target.split("::", 1)[0] for target in pytest}:
        raise ValueError("Native pytest collection escaped the admitted test files")

    def collected_targets(rows: tuple[dict[str, str], ...]) -> set[str]:
        return {
            target
            for target in pytest
            if any(
                target == row["file"]
                or target == row["selector"]
                or row["selector"].startswith(target + "[")
                for row in rows
            )
        }

    selected = collected_targets(collection.selected)
    admission = (
        evidence["dependency_admission"]
        if "dependency_admission" in evidence
        else evidence.setdefault("pytest_admission", {})
    )
    admission["collection"] = collection.payload()
    admission["collection_context"] = invocation.correctness_context()
    admission["collection_marker"] = (collection.runtime or {}).get("marker_expression")
    deselected = collected_targets(collection.deselected)
    admission["empty_advisory_targets"] = sorted(pytest - selected - deselected)
    admission["targets_without_selected_members"] = sorted(pytest - selected)
    missing: list[str] = []
    if not set(required) <= selected:
        missing.append("VERIFICATION_POLICY_PROTECTION_UNAVAILABLE")
    return selected, missing


def _pytest_observation_gaps(
    evidence: Mapping[str, Any], selected: set[str], excluded_paths: set[str]
) -> list[str]:
    missing: list[str] = []
    for row in evidence.get("observations", []):
        if row.get("changed_path") in excluded_paths:
            continue
        pytest_self_nomination = any(
            projected.get("nomination", {}).get("available") is True
            and projected["nomination"].get("runner_evidence") == "pytest"
            and projected.get("workspace_prefix", "")
            + projected["nomination"].get("verification_target", {}).get("path", "")
            == row.get("changed_path")
            for projected in row.get("nominations", [])
        )
        vitest_self_nomination = any(
            projected.get("nomination", {}).get("available") is True
            and projected["nomination"].get("runner_evidence") == "vitest"
            and projected.get("workspace_prefix", "")
            + projected["nomination"].get("verification_target", {}).get("path", "")
            == row.get("changed_path")
            for projected in row.get("nominations", [])
        )
        if (
            row.get("state") == "CHANGED_TEST"
            and (pytest_self_nomination or not vitest_self_nomination)
            and row["changed_path"] not in selected
        ):
            missing.append(f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{row['changed_path']}")
        if row.get("state") == "LINKED":
            candidates = {
                str(projected.get("workspace_prefix", ""))
                + projected.get("nomination", {}).get("verification_target", {}).get("path", "")
                for projected in row.get("nominations", [])
                if projected.get("nomination", {}).get("runner_evidence") == "pytest"
                and projected.get("nomination", {}).get("available") is True
            }
            if candidates and not candidates & selected:
                missing.append(f"NO_EXECUTABLE_VERIFIER:{row['changed_path']}")
    return missing


def admit_change(
    root: Path,
    *,
    base: str,
    candidate: str | None = None,
    requested_head: str | None = None,
    nominator: Callable[..., dict[str, Any]] = nominate_changed_verification,
    focused_feedback: bool = False,
) -> ChangeVerificationPlan:
    base_sha, head, changed, removed = capture_change(root, base, candidate)
    removed_paths = set(removed)
    if requested_head is not None:
        _git(root, "merge-base", "--is-ancestor", requested_head, head)
    before = canonical_source_identity(root)
    executable = tuple(path for path in changed if not non_executable_documentation(root, path))
    authored = tuple(path for path in executable if not is_generated_contract_path(path))
    grader_material = {path for path in authored if is_grader_answer_material(path)}
    policy_paths = tuple(path for path in authored if is_verification_policy_path(path))
    required = required_policy_tests(policy_paths)
    owner_proofs = get_bounded_owner_proofs(root, base_sha, authored, {})
    owner_targets = {target for route in owner_proofs["routes"] for target in route["pytest"]}
    nomination_required = (
        *required,
        *sorted({target.split("::", 1)[0] for target in owner_targets} - set(required)),
    )
    dependency_intent, unsupported_dependency_intent, hashmarks_upgrade = (
        _backend_dependency_intent(root, base_sha, executable)
    )
    nomination_arguments: dict[str, Any] = {}
    if nomination_required:
        nomination_arguments["required"] = nomination_required
    if "backend/uv.lock" in executable and not hashmarks_upgrade:
        nomination_arguments["dependency_base"] = {
            "lock": _base_lock_bytes(root, base_sha),
            "base_revision": base_sha,
            "lock_path": "backend/uv.lock",
        }
    assets = documentation_asset_candidates(authored)
    if assets:
        nomination_arguments["asset_paths"] = assets
    repository_members = tuple(path for path in authored if path not in grader_material)
    evidence = (
        nominator(root, repository_members, **nomination_arguments)
        if repository_members or nomination_required
        else {}
    )
    static_candidates = set(static_project_candidates(authored)) - removed_paths
    static_project_observations = [
        row
        for row in evidence.get("observations", [])
        if row.get("changed_path") in static_candidates and "changed_set" in row
    ]
    static_projects = admitted_static_projects(
        authored,
        {"static_project_evidence": [row["changed_set"] for row in static_project_observations]},
    )
    if static_projects:
        # The original observations retain every packet. Only admitted static
        # projects need a second reference in the current transport schema.
        evidence["static_project_evidence"] = [
            row["changed_set"]
            for row in static_project_observations
            if row["changed_path"] in static_projects
        ]
    documents = documentation_proof_paths(changed)
    if documents:
        evidence["documentation_policy"] = {
            "authority": "oh-goon-execution-policy",
            "paths": list(documents),
            "coverage": "not-claimed",
        }
    if hashmarks_upgrade:
        evidence["hashmarks_upgrade"] = {
            "authority": "oh-goon-execution-policy",
            "scope": "mandatory-hashmarks-upgrade",
            "consumer_coverage": "not-claimed",
        }
    accepted_assets = admitted_documentation_assets(authored, evidence)
    owner_proofs = get_bounded_owner_proofs(root, base_sha, authored, evidence)
    owner_paths = {path for route in owner_proofs["routes"] for path in route["paths"]}
    if owner_proofs["routes"]:
        evidence["bounded_owner_proofs"] = owner_proofs
    if any(route["obligation"] == BOUNDED_BUILD_PROOF for route in owner_proofs["routes"]):
        dependency_intent = unsupported_dependency_intent = False
    executable = tuple(path for path in executable if path not in accepted_assets)
    static = cast(set[_STATIC], required_static_obligations(executable))
    pytest: set[str] = {DOCUMENTATION_PROOF_TEST} if documents else set()
    project_targets: set[str] = set()
    project_pytest: set[str] = set()
    project_admissions: list[dict[str, Any]] = []
    for route in owner_proofs["routes"]:
        pytest.update(target.split("::", 1)[0] for target in route["pytest"])
        static.update(route["static"])
    unverified: list[str] = []
    if hashmarks_upgrade:
        pytest.update(HASHMARKS_UPGRADE_TESTS)
        if "backend/uv.lock" not in executable:
            unverified.append("HASHMARKS_ARTIFACT_EQUIVALENCE_UNVERIFIED")
        else:
            try:
                native_artifacts = _native_hashmarks_artifact_comparison(root, base_sha)
            except (OSError, ValueError) as exc:
                evidence["hashmarks_artifact_error"] = str(exc)[:512]
                unverified.append("HASHMARKS_ARTIFACT_EQUIVALENCE_UNVERIFIED")
            else:
                evidence["hashmarks_native_artifacts"] = native_artifacts
                if native_artifacts["equivalent"] is not True:
                    unverified.append("HASHMARKS_NON_TARGET_ARTIFACT_CHANGED")
    frontend: set[str] = {path for route in owner_proofs["routes"] for path in route["frontend"]}
    browser: set[str] = set()
    dependency_qualified = (
        "backend/uv.lock" in executable
        and not hashmarks_upgrade
        and not unsupported_dependency_intent
        and _bounded_dependency_scope(evidence, base_sha)
    )
    if (
        (dependency_intent or "backend/uv.lock" in executable)
        and not (dependency_qualified or hashmarks_upgrade)
    ) or "frontend/package-lock.json" in executable:
        unverified.append("DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED")
    if dependency_qualified:
        evidence["dependency_admission"] = {
            "authority": "oh-goon-execution-policy",
            "state": "bounded-runtime-dependency-proof",
            "changed_node_ids": evidence["dependency_changes"]["changed_node_ids"],
            "consumer_scope": evidence["dependency_changes"]["consumer_scope"],
            "rationale": (
                "Each changed current dependency selection has a qualified source-consumer "
                "verifier chain, directly or through a retained complete native required "
                "dependency path to its imported parent. Native lock, runtime and package "
                "checks are required. Unobserved consumers and bounded verifier searches "
                "remain outside this positive proof; complete impact is not claimed."
            ),
        }
    observations: list[dict[str, Any]] = evidence.get("observations", [])
    policy_proofs = [
        projected
        for projected in evidence.get("required_checks", [])
        if projected.get("nomination", {}).get("available") is True
    ]
    if policy_paths:
        qualified_policy_paths = {
            projected["nomination"].get("verification_target", {}).get("path")
            for projected in policy_proofs
        }
        if not set(required) <= qualified_policy_paths:
            unverified.append("VERIFICATION_POLICY_PROTECTION_UNAVAILABLE")
        pytest.update(str(path) for path in qualified_policy_paths if path in required)
    observed_paths = {row.get("changed_path") for row in observations}
    upgrade_paths = {"backend/pyproject.toml", "backend/uv.lock"} if hashmarks_upgrade else set()
    support_paths: set[str] = set()
    for path in authored:
        if (
            path not in removed_paths
            and path not in observed_paths
            and path not in upgrade_paths
            and path not in grader_material
            and path not in owner_paths
        ):
            unverified.append(f"NO_PRODUCER_OBSERVATION:{path}")
    for row in observations:
        path = str(row.get("changed_path", ""))
        if path not in authored:
            raise ValueError("Producer observation is outside the admitted change set")
        # Git identifies removed members; they cannot supply execution proof.
        # Keep any producer absence observation without claiming no consumers.
        if (
            path in removed_paths
            or path in accepted_assets
            or path in upgrade_paths
            or path in static_projects
            or path in owner_paths
        ):
            continue
        if row.get("state") not in {"LINKED", "CHANGED_TEST"} or row.get("stale") is True:
            if (
                path in policy_paths
                and not path.endswith(".py")
                and policy_proofs
                and row.get("stale") is not True
            ):
                row = row.copy()
                row.update(state="POLICY_OBLIGATION", nominations=policy_proofs)
            else:
                unverified.append(f"NO_QUALIFIED_VERIFIER:{path}")
                continue
        if (
            row.get("state") == "LINKED"
            and not (path == "backend/uv.lock" and dependency_qualified)
            and row.get("changed_set", {}).get("changed_paths") != [path]
        ):
            unverified.append(f"PRODUCER_CHANGE_SCOPE_UNVERIFIED:{path}")
            continue
        native_support = any(
            change.get("classification", {}).get("kind") == "verification-support"
            for change in row.get("changed_set", {}).get("changes", [])
        )
        if (
            native_support or Path(path).name == "conftest.py" or "/tests/factories/" in path
        ) and row.get("qualification", {}).get("completeness") != "complete":
            if bounded_verification_support_targets(row):
                support_paths.add(path)
            else:
                unverified.append(f"SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED:{path}")
        admitted = 0
        for projected in row.get("nominations", []):
            nomination = projected["nomination"]
            if nomination.get("available") is not True:
                continue
            target = nomination.get("verification_target", {})
            selected = str(projected.get("workspace_prefix", "")) + str(target.get("path", ""))
            if not selected or Path(selected).is_absolute() or ".." in Path(selected).parts:
                raise ValueError("Producer nomination has an unsafe test path")
            runner = nomination.get("runner_evidence")
            if selected.startswith("frontend/"):
                frontend.add(selected)
                static.add("frontend")
            elif runner == "pytest":
                if selected.startswith(("backend/tests/", "scripts/tests/", "tests/integration/")):
                    pytest.add(selected)
                elif python_project_checks.project_for_pytest_target(root, selected) is not None:
                    project_targets.add(selected)
                else:
                    unverified.append(f"NATIVE_PROJECT_CONTEXT_REQUIRED:{selected}")
                    continue
            elif runner == "vitest":
                frontend.add(selected)
                static.add("frontend")
            else:
                continue
            admitted += 1
        if not admitted:
            unverified.append(f"NO_EXECUTABLE_VERIFIER:{path}")
    pytest_collected = False
    if pytest and (not unverified or focused_feedback):
        pytest, unavailable = _collect_pytest_proof(
            root,
            evidence,
            pytest,
            required,
        )
        pytest_collected = True
        unverified.extend(unavailable)
        native_files = {
            item["file"]
            for key in ("pytest_admission", "dependency_admission")
            for item in evidence.get(key, {}).get("collection", {}).get("selected", [])
        }
        native_members = {
            item["selector"]
            for key in ("pytest_admission", "dependency_admission")
            for item in evidence.get(key, {}).get("collection", {}).get("selected", [])
        }
        for route in owner_proofs["routes"]:
            if any(
                ("::" in target and target not in native_members)
                or ("::" not in target and target not in native_files)
                for target in route["pytest"]
            ):
                unverified.append(f"NATIVE_OWNER_SELECTION_UNVERIFIED:{route['obligation']}")
    if project_targets and (not unverified or focused_feedback):
        try:
            project_admissions = python_project_checks.collect_project_pytest(
                root,
                tuple(sorted(project_targets)),
                marker=_MERGE_MARKER,
                source_identity=before,
            )
        except (OSError, ValueError) as exc:
            evidence["project_pytest_error"] = str(exc)[:512]
            unverified.extend(
                f"NATIVE_PROJECT_CONTEXT_REQUIRED:{target}" for target in sorted(project_targets)
            )
        else:
            if project_admissions:
                evidence["project_pytest_admission"] = project_admissions
            else:
                unverified.extend(
                    f"NATIVE_PROJECT_CONTEXT_REQUIRED:{target}"
                    for target in sorted(project_targets)
                )
            project_pytest = {
                row["selector"]
                for packet in project_admissions
                for row in packet["collection"]["selected"]
            }
    project_files = {
        row["file"] for packet in project_admissions for row in packet["collection"]["selected"]
    }
    if pytest_collected or project_admissions:
        deferred = certification_deferred_scope(changed, evidence, removed_paths=removed)
        if deferred:
            evidence["certification_deferred"] = deferred
        deferred_paths = set(deferred.get("changed_tests", [])) | set(
            deferred.get("support_consumers", {})
        )
        support_paths -= set(deferred.get("support_consumers", {}))
        unverified.extend(
            _pytest_observation_gaps(
                evidence,
                pytest | project_files | project_pytest,
                set(accepted_assets)
                | removed_paths
                | upgrade_paths
                | set(static_projects)
                | owner_paths
                | deferred_paths,
            )
        )
    if frontend and (not unverified or focused_feedback):
        frontend_advice = tuple(sorted(frontend))
        collection = collect_native_vitest(root, frontend_advice)
        evidence["frontend_admission"] = {"collection": collection}
        frontend = {row["file"] for row in collection["selected"]}
        if (root / "frontend/playwright.config.ts").is_file():
            browser_collection = collect_native_playwright(root, frontend_advice)
            browser = {row["file"] for row in browser_collection["selected"]}
            if browser:
                evidence["browser_admission"] = {"collection": browser_collection}
        for row in observations:
            changed_source = row.get("changed_path")
            if changed_source in removed_paths or changed_source in static_projects:
                continue
            candidates = {
                str(projected.get("workspace_prefix", ""))
                + projected.get("nomination", {}).get("verification_target", {}).get("path", "")
                for projected in row.get("nominations", [])
                if projected.get("nomination", {}).get("available") is True
                and projected["nomination"].get("runner_evidence") == "vitest"
            }
            if (
                row.get("state") == "CHANGED_TEST"
                and changed_source in candidates
                and changed_source not in frontend | browser
            ):
                unverified.append(f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{changed_source}")
            elif candidates and not candidates.intersection(frontend | browser):
                unverified.append(f"NO_EXECUTABLE_VERIFIER:{changed_source}")
    if support_paths:
        selected_files = (
            {
                row["file"]
                for key in ("pytest_admission", "dependency_admission")
                for row in evidence.get(key, {}).get("collection", {}).get("selected", [])
            }
            | project_files
            | {
                row["file"]
                for row in evidence.get("frontend_admission", {})
                .get("collection", {})
                .get("selected", [])
            }
            | browser
        )
        admitted_support: set[str] = set()
        for row in observations:
            support_path = row.get("changed_path")
            if support_path in support_paths:
                if bounded_verification_support_targets(row).intersection(selected_files):
                    admitted_support.add(support_path)
                else:
                    unverified.append(f"SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED:{support_path}")
        support_paths = admitted_support
        if support_paths:
            evidence["verification_support_admission"] = {
                "authority": "oh-goon-execution-policy",
                "scope": "positive-source-qualified-consumers",
                "consumer_coverage": "not-claimed",
                "paths": sorted(support_paths),
            }
    if dependency_qualified and "collection" in evidence["dependency_admission"]:
        if not _bounded_dependency_scope(evidence, base_sha, selected_files=pytest):
            unverified.append("DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED")
        require_current_dependency_environment(evidence["dependency_changes"])
    selected_files = (
        {
            row["file"]
            for key in ("pytest_admission", "dependency_admission")
            for row in evidence.get(key, {}).get("collection", {}).get("selected", [])
        }
        | project_files
        | frontend
        | browser
    )
    selected_members = {
        row["selector"]
        for key in ("pytest_admission", "dependency_admission")
        for row in evidence.get(key, {}).get("collection", {}).get("selected", [])
    } | project_pytest
    admitted_routes = []
    for route in owner_proofs["routes"]:
        single = dict(owner_proofs, routes=[route])
        try:
            require_bounded_owner_proofs(
                {"changed_paths": changed, "static": static, "obligations": [route["obligation"]]},
                {"bounded_owner_proofs": single},
                selected_files,
                selected_members,
                browser,
                expected=single,
            )
        except ValueError:
            unverified.append(f"NATIVE_OWNER_SELECTION_UNVERIFIED:{route['obligation']}")
        else:
            admitted_routes.append(route)
    owner_proofs = dict(owner_proofs, routes=admitted_routes)
    if admitted_routes:
        evidence["bounded_owner_proofs"] = owner_proofs
    else:
        evidence.pop("bounded_owner_proofs", None)
    if not changed:
        unverified.append("EMPTY_CHANGE_SET")
    if canonical_source_identity(root) != before:
        raise ValueError("Source changed while verification was being admitted")
    return ChangeVerificationPlan(
        base=base_sha,
        candidate=head,
        requested_head=requested_head,
        source_identity=before,
        changed_paths=changed,
        removed_paths=removed,
        static=tuple(sorted(static)),
        pytest=tuple(sorted(pytest)),
        project_pytest=tuple(sorted(project_pytest)),
        frontend=tuple(sorted(frontend)),
        browser=tuple(sorted(browser)),
        unverified=tuple(unverified),
        evidence=evidence,
        behavioral_status="REQUIRED" if executable else "NOT_APPLICABLE",
        policy_status="REVIEW_REQUIRED" if policy_paths else "ORDINARY",
        obligations=required_policy_obligations(policy_paths)
        + ((DOCUMENTATION_ASSET_OBLIGATION,) if accepted_assets else ())
        + ((DOCUMENTATION_PROOF_OBLIGATION,) if documents else ())
        + ((HASHMARKS_UPGRADE_OBLIGATION,) if hashmarks_upgrade else ())
        + ((STATIC_PROJECT_OBLIGATION,) if static_projects else ())
        + ((VERIFICATION_SUPPORT_OBLIGATION,) if support_paths else ())
        + tuple(route["obligation"] for route in owner_proofs["routes"]),
    )


def _executable_project_admissions(plan: ChangeVerificationPlan) -> list[dict[str, Any]]:
    packets = plan.evidence.get("project_pytest_admission", [])
    if not isinstance(packets, list) or any(
        not isinstance(packet, dict)
        or not isinstance(packet.get("context"), Mapping)
        or not isinstance(packet.get("collection"), Mapping)
        or not isinstance(packet["collection"].get("selected"), list)
        for packet in packets
    ):
        raise ValueError("Native project collection is unavailable")
    return [packet for packet in packets if packet["collection"]["selected"]]


def require_current_plan(root: Path, plan: ChangeVerificationPlan) -> None:
    if _git(root, "rev-parse", "HEAD").strip() != plan.candidate:
        raise ValueError("Verification candidate changed after admission")
    _git(root, "cat-file", "-e", plan.base + "^{commit}")
    if canonical_source_identity(root) != plan.source_identity:
        raise ValueError("Verification source changed after admission")
    if "producer_implementation_identity" in plan.evidence and plan.evidence.get(
        "producer_implementation_identity"
    ) != (require_loaded_hashmarks_runtime()):
        raise ValueError("Loaded Hashmarks implementation changed after admission")
    project_admissions = _executable_project_admissions(plan)
    if bool(project_admissions) != bool(plan.project_pytest):
        raise ValueError("Native project collection differs from admitted membership")
    if project_admissions:
        if any(
            packet.get("context", {}).get("marker") != _MERGE_MARKER
            for packet in project_admissions
        ):
            raise ValueError("Native project marker changed after admission")
        members = python_project_checks.require_project_pytest_admission(
            root, project_admissions, source_identity=plan.source_identity
        )
        if tuple(sorted(members)) != plan.project_pytest:
            raise ValueError("Native project collection differs from admitted membership")
    if plan.frontend:
        collection = plan.evidence.get("frontend_admission", {}).get("collection")
        if not isinstance(collection, Mapping):
            raise ValueError("Native frontend collection is unavailable")
        require_native_vitest_collection(
            collection, project_root=root / "frontend", expected_files=plan.frontend
        )
    if plan.browser:
        collection = plan.evidence.get("browser_admission", {}).get("collection")
        if not isinstance(collection, Mapping):
            raise ValueError("Native browser collection is unavailable")
        require_native_playwright_collection(
            collection, project_root=root / "frontend", expected_files=plan.browser
        )
    owner_paths = require_bounded_owner_proofs(
        plan.model_dump(mode="json"),
        plan.evidence,
        {path.split("::", 1)[0] for path in (*plan.pytest, *plan.project_pytest)}
        | set(plan.frontend)
        | set(plan.browser),
        set(plan.pytest)
        | set(plan.project_pytest)
        | {
            row["selector"]
            for key in ("pytest_admission", "dependency_admission")
            for row in plan.evidence.get(key, {}).get("collection", {}).get("selected", [])
        },
        set(plan.browser),
        expected=get_bounded_owner_proofs(root, plan.base, plan.changed_paths, plan.evidence),
        require_complete=not plan.unverified,
    )
    if plan.evidence.get("dependency_admission") or (
        "backend/uv.lock" in plan.changed_paths
        and not plan.unverified
        and not plan.evidence.get("hashmarks_upgrade")
    ):
        if not _bounded_dependency_scope(
            plan.evidence,
            plan.base,
            selected_files={path.split("::", 1)[0] for path in plan.pytest},
        ):
            raise ValueError("Bounded dependency proof changed after admission")
        require_current_dependency_environment(plan.evidence["dependency_changes"])
    require_verification_support_proof(
        plan.model_dump(mode="json", by_alias=True),
        plan.evidence,
        {path.split("::", 1)[0] for path in (*plan.pytest, *plan.project_pytest)}
        | set(plan.frontend)
        | set(plan.browser),
        require_complete=not plan.unverified,
        admitted_owner_paths=frozenset(owner_paths),
        admitted_hashmarks_upgrade=(
            plan.evidence.get("hashmarks_upgrade")
            == {
                "authority": "oh-goon-execution-policy",
                "scope": "mandatory-hashmarks-upgrade",
                "consumer_coverage": "not-claimed",
            }
            and isinstance(plan.evidence.get("hashmarks_native_artifacts"), Mapping)
            and plan.evidence["hashmarks_native_artifacts"].get("equivalent") is True
            and HASHMARKS_UPGRADE_OBLIGATION in plan.obligations
            and set(HASHMARKS_UPGRADE_TESTS) <= set(plan.pytest)
        ),
    )


def _commands(root: Path, plan: ChangeVerificationPlan) -> list[tuple[str, tuple[str, ...], Path]]:
    python = sys.executable
    commands: list[tuple[str, tuple[str, ...], Path]] = []
    if "python" in plan.static:
        commands.extend(
            (
                (
                    "Ruff",
                    (
                        python,
                        "-m",
                        "ruff",
                        "check",
                        "backend/src",
                        "backend/tests",
                        "scripts",
                        "tests/integration",
                    ),
                    root,
                ),
                (
                    "Format",
                    (
                        python,
                        "-m",
                        "ruff",
                        "format",
                        "--check",
                        "--diff",
                        "backend/src",
                        "backend/tests",
                        "scripts",
                        "tests/integration",
                    ),
                    root,
                ),
                ("Types", (python, "-m", "mypy"), root / "backend"),
            )
        )
    if "architecture" in plan.static:
        commands.append(
            ("Architecture", (python, "-m", "oh_goon.repository_tooling.check_architecture"), root)
        )
    if "generated" in plan.static:
        commands.append(("Generated contracts", ("make", "check-generated"), root))
    if "package" in plan.static:
        commands.append(
            (
                "Native package",
                (
                    "make",
                    "backend-lock-check",
                    "backend-python-capability-check",
                    "backend-package-build-check",
                ),
                root,
            )
        )
    if "frontend" in plan.static:
        for script in ("typecheck", "lint", "architecture", "i18n:check"):
            commands.append((f"Frontend {script}", ("npm", "run", script), root / "frontend"))
    return commands


def _read_json(path: Path, *, combined: bool = False) -> dict[str, Any]:
    limit = verification_transport_limit(combined=combined)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Verification evidence exceeds its transport bound")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Verification evidence requires an object")
    return value


def require_complete_membership(
    payload: Mapping[str, Any], *, source_identity: str | None = None
) -> None:
    require_native_pytest_pass(payload, expected_source=source_identity)


def _retain_native_report(outcome: dict[str, Any], path: Path) -> dict[str, Any]:
    try:
        payload = _read_json(path)
    except (OSError, ValueError) as exc:
        outcome["native_evidence_error"] = str(exc)
        return {}
    outcome["native_report"] = payload
    return payload


def require_merge_selection(root: Path, plan: ChangeVerificationPlan) -> None:
    if plan.unverified:
        raise ValueError("SELECTION_UNVERIFIED: " + "; ".join(plan.unverified))
    assets = admitted_documentation_assets(plan.changed_paths, plan.evidence)
    static_projects = admitted_static_projects(plan.changed_paths, plan.evidence)
    if static_projects and STATIC_PROJECT_OBLIGATION not in plan.obligations:
        raise ValueError("SELECTION_UNVERIFIED: native static-project obligation was omitted")
    current_paths = (
        {path for path in plan.changed_paths if not non_executable_documentation(root, path)}
        - set(plan.removed_paths)
        - set(assets)
    )
    deferred = require_certification_deferred_scope(
        plan.changed_paths, plan.evidence, removed_paths=plan.removed_paths
    )
    behavioral_pytest = behavioral_pytest_targets(plan.pytest, plan.evidence, current_paths)
    if (
        plan.behavioral_status == "REQUIRED"
        and not (behavioral_pytest or plan.project_pytest or plan.frontend or plan.browser)
        and not all(
            is_generated_contract_path(path)
            or non_executable_documentation(root, path)
            or path in assets
            or path in static_projects
            or path in deferred
            for path in plan.changed_paths
        )
    ):
        raise ValueError("SELECTION_UNVERIFIED: executable changes have no behavioral proof")


def requires_native_resource_host(plan: ChangeVerificationPlan) -> bool:
    """Consume native collection's declared capability without changing selection."""
    return any(
        row.get("native_resources") == "true"
        for key in ("pytest_admission", "dependency_admission")
        for row in plan.evidence.get(key, {}).get("collection", {}).get("selected", [])
        if isinstance(row, dict)
    )


def requires_native_frontend_toolchain(plan: ChangeVerificationPlan) -> bool:
    """Prepare the locked frontend only for explicitly selected native consumers."""
    return any(
        row.get("native_frontend") == "true"
        for key in ("pytest_admission", "dependency_admission")
        for row in plan.evidence.get(key, {}).get("collection", {}).get("selected", [])
        if isinstance(row, dict)
    )


def _execute_check(
    check: tuple[str, tuple[str, ...], Path], cancelled: threading.Event
) -> dict[str, Any]:
    label, command, cwd = check
    try:
        result = run_command(
            *command,
            cwd=cwd,
            timeout=300,
            cancel_requested=cancelled.is_set,
            require_process_group_quiescence=True,
            parent_death_signal=True,
            max_capture_bytes_per_stream=64 * 1024,
            retain_output_tail=True,
            stream_output=lambda stream, text: print(
                text, end="", file=sys.stdout if stream == "stdout" else sys.stderr, flush=True
            ),
        )
        outcome: dict[str, Any] = {"owner": label, "returncode": result.returncode}
        if label in STATIC_PROJECT_OWNERS:
            outcome["native_execution"] = {
                "argv": list(result.argv),
                "process_group_quiescent": result.supervisor.final_process_group_quiescent,
            }
        return outcome
    except (CommandCancelledError, CommandTimeoutExpired) as exc:
        return {
            "owner": label,
            "returncode": None,
            "status": "CANCELLED" if isinstance(exc, CommandCancelledError) else "TIMEOUT",
            "reason": str(exc),
            "native_cleanup": {
                "reason": exc.supervisor.cleanup_reason,
                "process_group_quiescent": exc.supervisor.final_process_group_quiescent,
            },
        }
    except OSError as exc:
        return {"owner": label, "returncode": None, "status": "UNAVAILABLE", "reason": str(exc)}


def _execute_check_group(
    root: Path,
    plan: ChangeVerificationPlan,
    checks: list[tuple[str, tuple[str, ...], Path]],
) -> dict[str, Any]:
    cancelled = threading.Event()
    observed: dict[int, dict[str, Any]] = {}
    reason: str | None = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks)) as pool:
        pending: dict[concurrent.futures.Future[dict[str, Any]], int] = {}
        try:
            for index, check in enumerate(checks):
                pending[pool.submit(_execute_check, check, cancelled)] = index
            while pending:
                completed, _remaining = concurrent.futures.wait(
                    pending, return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in sorted(completed, key=pending.__getitem__):
                    index = pending.pop(future)
                    outcome = future.result()
                    observed[index] = outcome
                    if outcome["returncode"] != 0:
                        cancelled.set()
                    try:
                        require_current_plan(root, plan)
                    except (OSError, ValueError) as exc:
                        reason = str(exc)
                        cancelled.set()
        finally:
            # Native command supervision owns process-tree settlement. A main
            # thread interruption must request that cleanup before joining workers.
            cancelled.set()
    outcomes = [observed[index] for index in sorted(observed)]
    if reason is None:
        reason = next(
            (row["reason"] for row in outcomes if row.get("status") in {"TIMEOUT", "UNAVAILABLE"}),
            None,
        )
    failed = any(
        row["returncode"] not in (0, None) or row.get("status") == "TIMEOUT" for row in outcomes
    )
    incomplete = reason is not None or any(row["returncode"] is None for row in outcomes)
    result: dict[str, Any] = {
        "status": "FAIL" if failed else "INCOMPLETE" if incomplete else "CHECKS_PASSED",
        "outcomes": outcomes,
    }
    if reason is not None:
        result["reason"] = reason
    return result


def execute_change(
    root: Path,
    plan: ChangeVerificationPlan,
    *,
    mode: str,
    workers: int,
    phase: Literal["all", "static", "behavioral"] = "all",
) -> dict[str, Any]:
    if mode == "merge":
        require_merge_selection(root, plan)
    require_current_plan(root, plan)
    if phase != "all" and phase not in _phase_owners(root, plan):
        raise ValueError("Verification phase has no admitted owners")
    frontend_temporary_base = (
        native_frontend_temporary_base(root)
        if phase != "static" and (plan.frontend or plan.browser)
        else None
    )
    outcomes: list[dict[str, Any]] = []
    static_projects = admitted_static_projects(plan.changed_paths, plan.evidence)
    static_context = None
    commands = _commands(root, plan) if phase != "behavioral" else []
    capacity = min(2, resolve_pytest_resource_budget(workers).worker_ceiling) if commands else 1
    # Keep cheap Ruff failures early and its native cache consumers serial. The
    # two expensive read-only owners use separate native analysis/cache state.
    parallel = {"Types", "Architecture"}
    cursor = 0
    while cursor < len(commands):
        group = [commands[cursor]]
        cursor += 1
        if group[0][0] in parallel:
            while (
                cursor < len(commands) and len(group) < capacity and commands[cursor][0] in parallel
            ):
                group.append(commands[cursor])
                cursor += 1
        if (
            static_projects
            and static_context is None
            and any(label in STATIC_PROJECT_OWNERS for label, *_ in group)
        ):
            static_context = static_project_context(root, plan.source_identity, static_projects)
        checked = _execute_check_group(root, plan, group)
        if static_context is not None:
            for outcome in checked["outcomes"]:
                if outcome["owner"] in STATIC_PROJECT_OWNERS:
                    outcome["static_project_context"] = static_context
        outcomes.extend(checked["outcomes"])
        if checked["status"] != "CHECKS_PASSED":
            return {**checked, "outcomes": outcomes}
    if static_context is not None and static_context != static_project_context(
        root, plan.source_identity, static_projects
    ):
        raise ValueError("Static-project native context changed during execution")
    if phase != "static" and plan.frontend:
        with tempfile.TemporaryDirectory(
            prefix="oh-goon-change-frontend-", dir=frontend_temporary_base
        ) as directory:
            report = Path(directory) / "vitest.json"
            result = run_command(
                "npm",
                "run",
                "test",
                "--",
                *("./" + path.removeprefix("frontend/") for path in plan.frontend),
                "--reporter=default",
                "--reporter=json",
                f"--outputFile={report}",
                cwd=root / "frontend",
                timeout=300,
                require_process_group_quiescence=True,
                parent_death_signal=True,
                max_capture_bytes_per_stream=64 * 1024,
                retain_output_tail=True,
                stream_output=lambda stream, text: print(
                    text, end="", file=sys.stdout if stream == "stdout" else sys.stderr, flush=True
                ),
            )
            outcomes.append(
                {
                    "owner": "Frontend behavior",
                    "returncode": result.returncode,
                    "native_project_root": str(root / "frontend"),
                }
            )
            native_frontend = _retain_native_report(outcomes[-1], report)
            if result.returncode:
                return {"status": "FAIL", "outcomes": outcomes}
            if not native_frontend:
                return {
                    "status": "INCOMPLETE",
                    "outcomes": outcomes,
                    "reason": "Native frontend evidence unavailable",
                }
            try:
                require_native_vitest_files(
                    native_frontend,
                    project_root=root / "frontend",
                    expected_files=plan.frontend,
                    collection=plan.evidence.get("frontend_admission", {}).get("collection"),
                )
                complete, satisfied, _counts = vitest_outcomes(native_frontend)
            except ValueError as exc:
                return {"status": "INCOMPLETE", "outcomes": outcomes, "reason": str(exc)}
            if not complete or not satisfied:
                return {
                    "status": "INCOMPLETE",
                    "outcomes": outcomes,
                    "reason": "Native frontend assertions are skipped, failed or incomplete",
                }
            outcomes[-1]["native_report"] = native_frontend
            require_current_plan(root, plan)
    if phase != "static" and plan.browser:
        with tempfile.TemporaryDirectory(
            prefix="oh-goon-change-browser-", dir=frontend_temporary_base
        ) as directory:
            report = Path(directory) / "playwright.json"
            artifacts = Path(directory) / "artifacts"
            result = run_command(
                "npm",
                "run",
                "browser:test",
                "--",
                "--reporter=json",
                *native_playwright_arguments(root / "frontend", plan.browser),
                f"--output={artifacts}",
                cwd=root / "frontend",
                env={
                    **os.environ,
                    "PLAYWRIGHT_JSON_OUTPUT_FILE": str(report),
                    "OH_GOON_BROWSER_REUSE_SERVER": "0",
                },
                timeout=600,
                require_process_group_quiescence=True,
                parent_death_signal=True,
                max_capture_bytes_per_stream=64 * 1024,
                retain_output_tail=True,
                stream_output=lambda stream, text: print(
                    text, end="", file=sys.stdout if stream == "stdout" else sys.stderr, flush=True
                ),
            )
            outcome = {
                "owner": "Frontend browser",
                "returncode": result.returncode,
                "native_project_root": str(root / "frontend"),
                "native_execution": {
                    "argv": list(result.argv),
                    "process_group_quiescent": result.supervisor.final_process_group_quiescent,
                },
            }
            outcomes.append(outcome)
            native_browser = _retain_native_report(outcome, report)
            if native_browser:
                outcome["native_report"] = playwright_verification_report(native_browser)
            if result.returncode:
                return {"status": "FAIL", "outcomes": outcomes}
            if result.supervisor.final_process_group_quiescent is not True:
                return {
                    "status": "INCOMPLETE",
                    "outcomes": outcomes,
                    "reason": "Native browser process cleanup is unverified",
                }
            try:
                require_native_playwright_outcome(
                    outcome,
                    expected_files=plan.browser,
                    collection=plan.evidence["browser_admission"]["collection"],
                )
            except ValueError as exc:
                return {"status": "INCOMPLETE", "outcomes": outcomes, "reason": str(exc)}
            require_current_plan(root, plan)
    if phase != "static" and plan.pytest:
        with tempfile.TemporaryDirectory(prefix="oh-goon-change-result-") as directory:
            report = Path(directory) / "pytest.json"
            isolated = {
                # The two protected journeys reserve 240 s for the campaign
                # and 30 s for startup, fresh-process readback and cleanup.
                row["selector"]: 270
                if row["file"] == _NATIVE_RECOVERY_SUITE
                else _PYTEST_BATCH_SECONDS
                for key in ("pytest_admission", "dependency_admission")
                for row in plan.evidence.get(key, {}).get("collection", {}).get("selected", [])
                if row["file"] in _CAMPAIGN_PROCESS_SUITES
            }
            result = run_command(
                sys.executable,
                "-m",
                "oh_goon.repository_tooling.test_batches",
                "--pytest-config",
                "backend/pyproject.toml",
                "--source-root",
                str(root),
                "--qualified",
                "--fail-fast",
                "--show-output",
                "--granularity",
                "tests",
                "--workers",
                str(workers),
                "--batch-size",
                "64",
                "--batch-timeout",
                str(_PYTEST_BATCH_SECONDS),
                *(
                    f"--member-timeout={member}={seconds}"
                    for member, seconds in sorted(isolated.items())
                ),
                "--marker",
                _MERGE_MARKER,
                "--report-path",
                str(report),
                "--report-projection",
                "verification",
                *plan.pytest,
                cwd=root,
                timeout=None,
                require_process_group_quiescence=True,
                parent_death_signal=True,
                max_capture_bytes_per_stream=64 * 1024,
                retain_output_tail=True,
                stream_output=lambda stream, text: print(
                    text, end="", file=sys.stdout if stream == "stdout" else sys.stderr, flush=True
                ),
            )
            outcomes.append({"owner": "Native pytest", "returncode": result.returncode})
            native = _retain_native_report(outcomes[-1], report)
            if result.returncode:
                return {"status": "FAIL", "outcomes": outcomes}
            if not native:
                return {
                    "status": "INCOMPLETE",
                    "outcomes": outcomes,
                    "reason": "Native pytest evidence unavailable",
                }
            try:
                require_complete_membership(native, source_identity=plan.source_identity)
            except ValueError as exc:
                return {"status": "INCOMPLETE", "outcomes": outcomes, "reason": str(exc)}
            outcomes[-1]["native_report"] = native
    if phase != "static" and plan.project_pytest:
        require_current_plan(root, plan)
        project_admissions = _executable_project_admissions(plan)
        project_outcomes = python_project_checks.execute_project_pytest(
            root, project_admissions, source_identity=plan.source_identity
        )
        outcomes.extend(project_outcomes)
        if any(row.get("returncode") != 0 for row in project_outcomes):
            return {"status": "FAIL", "outcomes": outcomes}
        try:
            python_project_checks.require_project_pytest_outcomes(
                root,
                project_admissions,
                project_outcomes,
                source_identity=plan.source_identity,
            )
        except ValueError as exc:
            return {"status": "INCOMPLETE", "outcomes": outcomes, "reason": str(exc)}
    require_current_plan(root, plan)
    return {
        "status": "CHECKS_PASSED",
        "outcomes": outcomes,
        "daily_deferred": "Unrelated, exhaustive and daily-cadence instances; no full-regression claim",
        "performance": "PROVISIONAL",
    }


def _phase_owners(root: Path, plan: ChangeVerificationPlan) -> dict[str, tuple[str, ...]]:
    owners = {
        "static": tuple(label for label, *_rest in _commands(root, plan)),
        "behavioral": (
            *(("Frontend behavior",) if plan.frontend else ()),
            *(("Frontend browser",) if plan.browser else ()),
            *(("Native pytest",) if plan.pytest else ()),
            *(
                python_project_checks.NATIVE_PROJECT_OWNER
                for _packet in _executable_project_admissions(plan)
            ),
        ),
    }
    return {phase: expected for phase, expected in owners.items() if expected}


def aggregate_change(
    root: Path,
    plan: ChangeVerificationPlan,
    parts: list[Mapping[str, Any]],
    *,
    mode: str,
) -> dict[str, Any]:
    """Rejoin original owner receipts without admitting or executing another selection."""
    if mode == "merge":
        require_merge_selection(root, plan)
    require_current_plan(root, plan)
    required = _phase_owners(root, plan)
    original = plan.model_dump(mode="json")
    retained: dict[str, list[dict[str, Any]]] = {}
    for part in parts:
        phase = part.get("phase")
        if not isinstance(phase, str) or phase not in required or phase in retained:
            raise ValueError("Verification phases are missing, duplicated or extra")
        if part.get("plan") != original:
            raise ValueError("Verification phase belongs to another admitted plan")
        if part.get("status") != "CHECKS_PASSED":
            raise ValueError("Verification phase is failed, cancelled or incomplete")
        outcomes = part.get("outcomes")
        if (
            not isinstance(outcomes, list)
            or any(
                not isinstance(row, dict)
                or type(row.get("returncode")) is not int
                or row["returncode"] != 0
                or row.get("status") not in (None, "PASSED")
                for row in outcomes
            )
            or tuple(row.get("owner") for row in outcomes) != required[phase]
        ):
            raise ValueError("Verification phase owners are missing, duplicated, extra or non-PASS")
        for row in outcomes:
            if row["owner"] in {
                "Native pytest",
                python_project_checks.NATIVE_PROJECT_OWNER,
                "Frontend behavior",
                "Frontend browser",
            } and not isinstance(row.get("native_report"), Mapping):
                raise ValueError("Verification phase has no native behavioral receipt")
            if row["owner"] == "Native pytest":
                require_complete_membership(
                    row.get("native_report", {}), source_identity=plan.source_identity
                )
            elif row["owner"] == "Frontend behavior":
                require_native_vitest_files(
                    row.get("native_report", {}),
                    project_root=root / "frontend",
                    expected_files=plan.frontend,
                    collection=plan.evidence.get("frontend_admission", {}).get("collection"),
                )
                complete, satisfied, _counts = vitest_outcomes(row.get("native_report", {}))
                if not complete or not satisfied:
                    raise ValueError("Native frontend assertions are skipped, failed or incomplete")
            elif row["owner"] == "Frontend browser":
                require_native_playwright_outcome(
                    row,
                    expected_files=plan.browser,
                    collection=plan.evidence["browser_admission"]["collection"],
                )
        if phase == "behavioral" and plan.project_pytest:
            python_project_checks.require_project_pytest_outcomes(
                root,
                _executable_project_admissions(plan),
                [
                    row
                    for row in outcomes
                    if row["owner"] == python_project_checks.NATIVE_PROJECT_OWNER
                ],
                source_identity=plan.source_identity,
            )
        retained[phase] = outcomes
    if set(retained) != set(required):
        raise ValueError("Verification phases are missing, duplicated or extra")
    require_current_plan(root, plan)
    return {
        "status": "CHECKS_PASSED",
        "outcomes": [row for phase in required for row in retained[phase]],
        "daily_deferred": "Unrelated, exhaustive and daily-cadence instances; no full-regression claim",
        "performance": "PROVISIONAL",
    }


def _write_transport(
    path: Path, payload: Mapping[str, Any], root: Path, *, combined: bool = False
) -> None:
    limit = verification_transport_limit(combined=combined)
    target = path.absolute()
    if target.is_relative_to(root) or target.parent.resolve(strict=True) != target.parent:
        raise ValueError("Verification transport must use canonical scratch outside source")
    metadata = target.parent.stat(follow_symlinks=False)
    if metadata.st_mode & 0o077:
        raise ValueError("Verification transport parent must be private")
    with exact_file_write_lock(target), prepared_text_file(target, "") as temporary:
        with temporary.open("wb") as stream:
            transported_bytes = 0
            for chunk in json.JSONEncoder(sort_keys=True, separators=(",", ":")).iterencode(
                payload
            ):
                encoded = chunk.encode("utf-8")
                transported_bytes += len(encoded)
                if transported_bytes >= limit:
                    # The final newline participates in the existing reader's
                    # byte limit. Never publish a report it cannot reopen.
                    raise ValueError("Verification evidence exceeds its transport bound")
                stream.write(encoded)
            stream.write(b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_prepared_file(temporary, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--candidate")
    parser.add_argument("--head")
    parser.add_argument("--mode", choices=("focused", "merge"), default="focused")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--execute", type=Path)
    parser.add_argument("--phase", choices=("all", "static", "behavioral"), default="all")
    parser.add_argument("--aggregate", action="store_true")
    parser.add_argument("--aggregate-part", type=Path, action="append", default=[])
    parser.add_argument("--report", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--prepare-capabilities", action="store_true")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("workers must be positive")
    try:
        root = args.root.resolve(strict=True)
        aggregating = args.aggregate or bool(args.aggregate_part)
        if (args.phase != "all" or aggregating) and (
            args.execute is None or args.plan or args.prepare_capabilities
        ):
            raise ValueError("Verification phases require the original admitted --execute plan")
        if aggregating and args.phase != "all":
            raise ValueError("Aggregation cannot execute a verification phase")
        if args.prepare_capabilities:
            _base, _head, paths, _removed = capture_change(root, args.base, args.candidate)
            if args.github_output is None:
                raise ValueError("Capability preparation requires an output transport")
            with args.github_output.open("a", encoding="utf-8") as stream:
                stream.write(
                    f"frontend={'true' if 'frontend' in required_static_obligations(paths) else 'false'}\n"
                )
            return 0
        require_hashmarks_environment()
        plan = (
            ChangeVerificationPlan.model_validate(_read_json(args.execute))
            if args.execute
            else admit_change(
                root,
                base=args.base,
                candidate=args.candidate,
                requested_head=args.head,
                focused_feedback=args.mode == "focused",
            )
        )
        if args.plan:
            _write_transport(args.plan, plan.model_dump(mode="json"), root)
            if plan.unverified:
                print(
                    json.dumps(
                        {
                            "status": "SELECTION_UNVERIFIED",
                            "candidate": plan.candidate,
                            "unverified": list(plan.unverified),
                        },
                        sort_keys=True,
                    )
                )
            if args.mode == "merge":
                require_merge_selection(root, plan)
            if args.github_output:
                with args.github_output.open("a", encoding="utf-8") as stream:
                    stream.write(f"python={'true' if 'python' in plan.static else 'false'}\n")
                    stream.write(
                        f"frontend={'true' if 'frontend' in plan.static or requires_native_frontend_toolchain(plan) else 'false'}\n"
                    )
                    stream.write(f"browser={'true' if plan.browser else 'false'}\n")
                    stream.write(
                        f"static_project={'true' if STATIC_PROJECT_OBLIGATION in plan.obligations else 'false'}\n"
                    )
                    stream.write(f"pytest={'true' if plan.pytest else 'false'}\n")
                    stream.write(
                        f"native_resources={'true' if requires_native_resource_host(plan) else 'false'}\n"
                    )
                    stream.write(f"static_phase={'true' if plan.static else 'false'}\n")
                    stream.write(
                        f"behavioral_phase={'true' if plan.pytest or plan.project_pytest or plan.frontend or plan.browser else 'false'}\n"
                    )
            return 0
        result = (
            aggregate_change(
                root,
                plan,
                [_read_json(path, combined=True) for path in args.aggregate_part],
                mode=args.mode,
            )
            if aggregating
            else execute_change(root, plan, mode=args.mode, workers=args.workers, phase=args.phase)
        )
        payload = {"plan": plan.model_dump(mode="json"), **result}
        if plan.unverified:
            payload["unverified"] = list(plan.unverified)
        if args.phase != "all":
            payload["phase"] = args.phase
        elif result["status"] == "CHECKS_PASSED":
            payload["status"] = "FOCUSED / NOT_FULLY_VERIFIED"
            if args.mode == "merge":
                payload["status"] = "MERGE_PROOF_READY"
                payload["merge_authority"] = (
                    "UNVERIFIED: independent trusted-base aggregate required"
                )
        if args.report:
            _write_transport(args.report, payload, root, combined=True)
            # The report file is the complete machine-readable proof. Printing
            # it again can stream megabytes of native pytest receipts into the
            # hosted log and make the CI transport slower than the tests.
            # Keep the historical complete stdout contract without --report.
            summary: dict[str, Any] = {
                "status": payload["status"],
                "candidate": plan.candidate,
                "outcomes": [
                    {"owner": row["owner"], "returncode": row["returncode"]}
                    for row in result["outcomes"]
                ],
            }
            if "reason" in result:
                summary["reason"] = result["reason"]
            if plan.unverified:
                summary["unverified"] = list(plan.unverified)
            print(json.dumps(summary, sort_keys=True))
        else:
            print(json.dumps(payload, sort_keys=True))
        return 0 if result["status"] == "CHECKS_PASSED" else 1
    except (ValueError, OSError) as exc:
        print(f"SELECTION_UNVERIFIED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
