from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from oh_goon.core.errors import ExecutionLockRejected, FleetPlanInvalid
from oh_goon.core.models.agent_providers import ResolvedNativeAgent
from oh_goon.core.models.execution_lock_models import (
    ExecutionLock,
    LockedExternalArtifact,
    LockedGoon,
    LockedSkillSource,
)
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan, ResolvedImport

LOCK_VERSION = 2
_NATIVE_AGENT_ADAPTER = TypeAdapter(ResolvedNativeAgent)


def sha256_digest(payload: Any) -> str:
    """One canonical semantic hashing path for execution lock identity."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def build_execution_lock(
    plan: ResolvedFleetPlan,
    *,
    external_artifacts: Iterable[tuple[str, bytes]] = (),
    external_identities: Iterable[LockedExternalArtifact] = (),
    blind_snapshot: bool = False,
) -> ExecutionLock:
    """Project one resolved Plan into its compact canonical execution lock."""
    top_level = tuple(item for item in plan.imports if item.parent_import_id is None)
    goons = tuple(LockedGoon(goon=item.name, digest=_goon_digest(plan, item)) for item in top_level)
    supplied_bytes = tuple(
        LockedExternalArtifact(path=path, digest=_bytes_digest(payload))
        for path, payload in external_artifacts
    )
    supplied_identities = tuple(external_identities)
    if supplied_bytes and supplied_identities:
        raise FleetPlanInvalid("Select external artifact bytes or frozen identities, never both")
    external = canonical_external_identities(supplied_bytes or supplied_identities)
    plan_digest = _plan_digest(plan, goons)
    overall = sha256_digest(
        {
            "lock_version": LOCK_VERSION,
            "plan": plan_digest,
            "execution": [
                item.model_dump(mode="json", exclude_computed_fields=True) for item in goons
            ],
            "external": [
                item.model_dump(mode="json", exclude_computed_fields=True) for item in external
            ],
            **_skill_source_identity(plan.skill_sources),
            **(
                {
                    "execution_sources": [
                        item.model_dump(mode="json") for item in plan.execution_sources
                    ]
                }
                if plan.execution_sources
                else {}
            ),
        }
    )
    from oh_goon import __version__ as _implementation_version

    return ExecutionLock(
        lock_version=LOCK_VERSION,
        plan=plan_digest,
        execution=goons,
        external=external,
        skill_sources=plan.skill_sources,
        execution_sources=plan.execution_sources,
        implementation_version=_implementation_version,
        blind_snapshot=blind_snapshot,
        digest=overall,
    )


def canonical_external_identities(
    identities: Iterable[LockedExternalArtifact],
) -> tuple[LockedExternalArtifact, ...]:
    """Normalize one external identity set for locks and transported targets."""
    external = tuple(
        sorted(
            (
                LockedExternalArtifact(path=_normalize_relative_path(item.path), digest=item.digest)
                for item in identities
            ),
            key=lambda item: item.path,
        )
    )
    if len({item.path for item in external}) != len(external):
        raise FleetPlanInvalid("External artifact paths must be unique after normalization")
    return external


def verify_execution_lock(expected: ExecutionLock, actual: ExecutionLock) -> None:
    """Reject any lock whose structure or final digest differs from resolved semantics."""
    if actual.digest != _recompute_overall(actual):
        raise ExecutionLockRejected(
            "goon.lock final digest is invalid or was tampered with; regenerate goon.lock",
            reason="invalid_digest",
        )
    if actual.plan != expected.plan:
        raise ExecutionLockRejected(
            "goon.lock Plan/root digest is stale; regenerate goon.lock", reason="plan_changed"
        )
    if actual.execution != expected.execution:
        positions = tuple(
            index + 1
            for index in range(max(len(actual.execution), len(expected.execution)))
            if index >= len(actual.execution)
            or index >= len(expected.execution)
            or actual.execution[index] != expected.execution[index]
        )
        raise ExecutionLockRejected(
            "goon.lock ordered Goon identity is stale; regenerate goon.lock",
            reason="goons_changed",
            goon_positions=positions,
        )
    if actual.external != expected.external:
        raise ExecutionLockRejected(
            "goon.lock external artifact identity is stale; regenerate goon.lock",
            reason="external_changed",
        )
    if actual.skill_sources != expected.skill_sources:
        raise ExecutionLockRejected(
            "goon.lock Skill sources are stale; regenerate goon.lock", reason="skills_changed"
        )
    if actual.execution_sources != expected.execution_sources:
        raise ExecutionLockRejected(
            "goon.lock execution sources are stale; explicitly lock again",
            reason="sources_changed",
        )
    if actual.digest != expected.digest:
        raise ExecutionLockRejected(
            "goon.lock execution digest is stale; regenerate goon.lock", reason="execution_changed"
        )
    if (
        actual.implementation_version is not None
        and actual.implementation_version != expected.implementation_version
    ):
        raise ExecutionLockRejected(
            "goon.lock was generated by a different OH-Goon implementation "
            f"({actual.implementation_version} != {expected.implementation_version}); "
            "regenerate goon.lock with the same executable used for the Run",
            reason="implementation_mismatch",
        )


def _plan_digest(
    plan: ResolvedFleetPlan,
    goons: tuple[LockedGoon, ...],
) -> str:
    top_step_ids = {
        step_id
        for item in plan.imports
        if item.parent_import_id is None
        for step_id in item.step_ids
    }
    root_steps = [
        step.model_dump(mode="json", exclude_computed_fields=True)
        for step in plan.steps
        if step.step_id not in top_step_ids
    ]
    payload = {
        "contract_version": plan.contract_version,
        "execution": plan.execution.model_dump(mode="json", exclude_computed_fields=True),
        "root_steps": root_steps,
        "root_requirements": _root_requirements(plan),
        "ordered_goons": [item.goon for item in goons],
        **(
            {"native_agent": _NATIVE_AGENT_ADAPTER.dump_python(plan.native_agent, mode="json")}
            if plan.native_agent is not None
            else {}
        ),
    }
    return sha256_digest(payload)


def _root_requirements(plan: ResolvedFleetPlan) -> list[dict[str, Any]]:
    imported = {
        json.dumps(
            req.model_dump(mode="json", exclude_computed_fields=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        for item in plan.imports
        for req in item.requirements
    }
    return [
        req.model_dump(mode="json", exclude_computed_fields=True)
        for req in plan.requirements
        if json.dumps(
            req.model_dump(mode="json", exclude_computed_fields=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        not in imported
    ]


def _goon_digest(plan: ResolvedFleetPlan, root: ResolvedImport) -> str:
    subtree = _import_subtree(plan.imports, root.import_id)
    step_ids = set(root.step_ids)
    steps = [
        step.model_dump(mode="json", exclude_computed_fields=True)
        for step in plan.steps
        if step.step_id in step_ids
    ]
    payload = {
        "goon": root.name,
        "requirements": [
            item.model_dump(mode="json", exclude_computed_fields=True) for item in root.requirements
        ],
        "composition": [
            {
                "import_id": item.import_id,
                **({"phase": item.phase} if item.phase is not None else {}),
                "parent_import_id": item.parent_import_id,
                "name": item.name,
                "requirements": [
                    req.model_dump(mode="json", exclude_computed_fields=True)
                    for req in item.requirements
                ],
            }
            for item in subtree
        ],
        "steps": steps,
    }
    return sha256_digest(payload)


def _import_subtree(
    imports: tuple[ResolvedImport, ...], root_id: str
) -> tuple[ResolvedImport, ...]:
    descendants = {root_id}
    selected: list[ResolvedImport] = []
    for item in imports:
        if item.import_id == root_id or item.parent_import_id in descendants:
            descendants.add(item.import_id)
            selected.append(item)
    return tuple(selected)


def _recompute_overall(lock: ExecutionLock) -> str:
    return sha256_digest(
        {
            "lock_version": lock.lock_version,
            "plan": lock.plan,
            "execution": [
                item.model_dump(mode="json", exclude_computed_fields=True)
                for item in lock.execution
            ],
            "external": [
                item.model_dump(mode="json", exclude_computed_fields=True) for item in lock.external
            ],
            **_skill_source_identity(lock.skill_sources),
            **(
                {
                    "execution_sources": [
                        item.model_dump(mode="json") for item in lock.execution_sources
                    ]
                }
                if lock.execution_sources
                else {}
            ),
        }
    )


def _skill_source_identity(sources: tuple[LockedSkillSource, ...]) -> dict[str, Any]:
    return {"skill_sources": [item.model_dump(mode="json") for item in sources]} if sources else {}


def _bytes_digest(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _normalize_relative_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    candidate = Path(normalized)
    if candidate.is_absolute() or ".." in candidate.parts or normalized in {"", "."}:
        raise FleetPlanInvalid(f"External artifact path must be repository-relative: {path!r}")
    return candidate.as_posix()
