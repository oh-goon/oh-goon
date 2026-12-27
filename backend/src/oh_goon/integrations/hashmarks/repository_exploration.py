"""The released producer observes one repository for exploration and checks."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, cast

from oh_goon.integrations.hashmarks.repository_scope import repository_evidence_scope
from oh_goon.integrations.hashmarks.runtime_contract import (
    loaded_hashmarks_version,
    require_loaded_hashmarks_runtime,
)

if TYPE_CHECKING:
    from hashmarks import CodeMap


def _relationships(
    native: CodeMap,
    hits: list[dict[str, Any]],
    *,
    truncated: bool,
    path: str | None,
    qualname: str | None,
) -> tuple[dict[str, Any] | None, str]:
    """Localize only an exact choice in this producer's visible search window."""
    if path is None:
        if qualname is not None:
            raise ValueError("A symbol selection requires its file")
        return None, "select-file"
    matches = [
        hit
        for hit in hits
        if hit["path"] == path
        and hit.get("qualname")
        and hit.get("lines") is not None
        and (qualname is None or hit["qualname"] == qualname)
    ]
    if qualname is not None and len(matches) != 1:
        raise ValueError("Selected symbol is unavailable in the observed search")
    if not matches:
        return None, "unsupported"
    if qualname is None and (len(matches) > 1 or truncated):
        return None, "select-symbol"
    anchor = matches[0]
    try:
        packet = native.structure.locality(
            path + "::" + anchor["qualname"],
            max_depth=1,
            call_limit_per_symbol=8,
            ref_limit_per_symbol=8,
            refresh=False,
        )
    except (KeyError, ValueError):
        # A visible search hit need not be addressable by the locality API.
        return None, "unsupported"
    nodes = cast(list[dict[str, Any]], packet["nodes"])
    target = next(
        (node for node in nodes if node["symbol_id"] == packet["target_symbol_id"]),
        None,
    )
    if target is None or any(target[key] != anchor[key] for key in ("path", "qualname", "lines")):
        raise ValueError("Producer relationship target differs from the selected search hit")
    return packet, "observed"


def observe_repository_exploration(
    root: Path, *, query: str, path: str | None = None, qualname: str | None = None
) -> dict[str, Any]:
    """Return intact native packets, retaining their actual freshness and omissions.

    The caller owns the bounded source snapshot. Native derived state belongs to
    this operation and never enters source or an independently persistent index.
    """
    if not query.strip() or len(query) > 512:
        raise ValueError("Repository exploration requires one bounded query")
    if path is not None:
        relative = PurePosixPath(path)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.as_posix() != path
            or "\\" in path
        ):
            raise ValueError("Repository exploration requires a contained canonical member path")
    producer = require_loaded_hashmarks_runtime()
    with TemporaryDirectory(prefix="oh-goon-catalog-evidence-") as directory:
        state = Path(directory)
        with repository_evidence_scope(
            root, state_dir=state / "index", artifact_db=state / "artifacts.sqlite3"
        ) as scope:
            native = scope.native
            synced = native.index.sync()
            with native.reads.session(expected_generation=synced.generation):
                if path is not None and native.files.visible_file(path) is None:
                    raise ValueError(
                        "Requested member is unavailable under repository evidence policy"
                    )
                orientation = cast(dict[str, Any], native.context.orient(max_areas=8))
                search = native.search.packet(query, limit=8)
                relationships, relationship_status = _relationships(
                    native,
                    cast(list[dict[str, Any]], search["results"]),
                    truncated=search["truncated"] is not False,
                    path=path,
                    qualname=qualname,
                )
                coverage = native.files.discovery_coverage(int(orientation["stats"]["files"]))
            scope.verify_policy()
    if require_loaded_hashmarks_runtime() != producer:
        raise ValueError("Repository exploration producer changed during observation")
    return {
        "producer_identity": producer,
        "orientation": orientation,
        "search": search,
        "relationships": relationships,
        "relationship_status": relationship_status,
        "coverage": coverage,
    }


def _navigation_path(value: str, *, allow_root: bool = True) -> str:
    from hashmarks.paths import normalize_relative_path

    if not isinstance(value, str) or not value.strip() or "\\" in value:
        raise ValueError("Navigation requires a contained canonical repository path")
    # JSON escapes can carry unpaired surrogates that the native index cannot bind.
    value.encode("utf-8")
    canonical = normalize_relative_path(value, allow_root=allow_root) or "."
    if value != canonical or "\x00" in value:
        raise ValueError("Navigation requires a contained canonical repository path")
    return canonical


def _navigation_target_path(target: object) -> str:
    if not isinstance(target, str):
        raise ValueError("Navigation targets require exact path::qualname locators")
    path, separator, qualname = target.partition("::")
    if (
        not separator
        or path != path.strip()
        or not qualname
        or qualname != qualname.strip()
        or "\x00" in qualname
    ):
        raise ValueError("Navigation targets require exact path::qualname locators")
    qualname.encode("utf-8")
    return _navigation_path(path, allow_root=False)


def _navigation_request(
    *, path: str | None, targets: Sequence[str] | None, limit: int | None
) -> dict[str, Any]:
    if targets is not None:
        if path is not None or limit is not None:
            raise ValueError("Exact navigation targets cannot be combined with path or limit")
        if isinstance(targets, (str, bytes)) or not isinstance(targets, Sequence):
            raise ValueError("Navigation requires a list of exact targets")
        if not 1 <= len(targets) <= 16:
            raise ValueError("Navigation requires between 1 and 16 exact targets")
        for target in targets:
            _navigation_target_path(target)
        if len(set(targets)) != len(targets):
            raise ValueError("Navigation targets must be distinct")
        return {"targets": list(targets)}
    count = 8 if limit is None else limit
    if type(count) is not int or not 1 <= count <= 16:
        raise ValueError("Navigation limit must be between 1 and 16")
    return {"path": _navigation_path("." if path is None else path), "limit": count}


def validate_repository_navigation_request(
    *,
    path: str | None = None,
    targets: Sequence[str] | None = None,
    limit: int | None = None,
) -> None:
    """Reject malformed selections before the caller captures repository source."""
    _navigation_request(path=path, targets=targets, limit=limit)


def _navigation_selection(profile: dict[str, Any], request: dict[str, Any]) -> None:
    selection = profile.get("selection")
    rows = profile.get("targets")
    if not isinstance(selection, dict) or not isinstance(rows, list):
        raise ValueError("Navigation selection is missing")
    expected_targets = request.get("targets")
    expected_limit = len(expected_targets) if expected_targets is not None else request["limit"]
    expected_basis = "explicit" if expected_targets is not None else "longest-indexed-callables"
    if (
        selection.get("basis") != expected_basis
        or selection.get("path") != request.get("path")
        or type(selection.get("limit")) is not int
        or selection["limit"] != expected_limit
        or len(rows) > expected_limit
    ):
        raise ValueError("Navigation selection differs from the requested scope")
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("source_identity"), str)
            or not row["source_identity"]
        ):
            raise ValueError("Navigation target is missing its source binding")
        target_path = _navigation_target_path(row.get("target"))
        prefix = request.get("path")
        if (
            isinstance(prefix, str)
            and prefix != "."
            and target_path != prefix
            and not target_path.startswith(prefix + "/")
        ):
            raise ValueError("Navigation target differs from the requested scope")
    delivered_targets = [row["target"] for row in rows]
    if len(set(delivered_targets)) != len(delivered_targets):
        raise ValueError("Navigation targets must be distinct")
    if expected_targets is not None and delivered_targets != expected_targets:
        raise ValueError("Navigation targets differ from the requested symbols")
    eligible = selection.get("eligible_count")
    selected = selection.get("selected_count")
    omitted = selection.get("omitted_count")
    if (
        type(eligible) is not int
        or type(selected) is not int
        or type(omitted) is not int
        or eligible < len(rows)
        or selected != len(rows)
        or omitted != eligible - selected
        or (expected_targets is None and selected != min(expected_limit, eligible))
        or (expected_targets is not None and eligible != len(expected_targets))
    ):
        raise ValueError("Navigation selection accounting differs from the delivered targets")


def _validate_navigation_profile(
    profile: object,
    presentation: object,
    *,
    path: str | None = None,
    targets: Sequence[str] | None = None,
    limit: int | None = None,
    overlap: bool = False,
) -> dict[str, Any]:
    """Check request and transport binding; the loaded producer owns measurements."""
    from hashmarks.evidence_presentation_conformance import validate_evidence_presentation
    from hashmarks.operation_contract import validate_operation_response

    request = _navigation_request(path=path, targets=targets, limit=limit)
    packet = cast(dict[str, Any], validate_operation_response("navigation_profile", profile))
    if (
        packet.get("provider") != "hashmarks"
        or packet.get("provider_version") != loaded_hashmarks_version()
        or packet.get("provider_implementation_identity") != require_loaded_hashmarks_runtime()
        or packet.get("negative_evidence_admissible") is not False
        or packet.get("execution_effect") != "none"
    ):
        raise ValueError("Navigation evidence differs from the loaded observer authority")
    bounds = packet.get("bounds")
    if (
        not isinstance(bounds, dict)
        or bounds.get("overlap") is not overlap
        or ("overlap" in packet) != overlap
    ):
        raise ValueError("Navigation evidence differs from the requested bounds")
    freshness = packet.get("freshness")
    if (
        not isinstance(freshness, dict)
        or freshness.get("state") != "current"
        or freshness.get("basis") != "explicit-sync"
        or (freshness.get("stale") is not None and freshness.get("stale") is not False)
    ):
        raise ValueError("Navigation requires the current synchronized observation")
    for key in ("repository_identity", "measurement_configuration_identity", "evidence_identity"):
        if not isinstance(packet.get(key), str) or not packet[key]:
            raise ValueError("Navigation evidence is missing its native identity binding")
    _navigation_selection(packet, request)
    if (
        not isinstance(presentation, dict)
        or presentation.get("format") != "compact"
        or presentation.get("supported") is not True
    ):
        raise ValueError("Navigation requires the supported native compact presentation")
    validate_evidence_presentation(packet, presentation)
    return packet


def _navigation_profile(
    native: CodeMap,
    *,
    path: str | None = None,
    targets: Sequence[str] | None = None,
    limit: int | None = None,
    overlap: bool = False,
) -> dict[str, Any]:
    from hashmarks.evidence_presentation import present_repository_evidence

    request = _navigation_request(path=path, targets=targets, limit=limit)
    producer = require_loaded_hashmarks_runtime()
    try:
        profile = native.structure.navigation_profile(**request, overlap=overlap)
    except (KeyError, PermissionError) as exc:
        raise ValueError("Requested navigation source is unavailable") from exc
    presentation = present_repository_evidence(profile, format="compact")
    _validate_navigation_profile(profile, presentation, **request, overlap=overlap)
    if require_loaded_hashmarks_runtime() != producer:
        raise ValueError("Repository navigation producer changed during observation")
    return {"producer_identity": producer, "profile": profile, "presentation": presentation}


def observe_repository_navigation(
    root: Path,
    *,
    path: str | None = None,
    targets: Sequence[str] | None = None,
    limit: int | None = None,
    overlap: bool = False,
) -> dict[str, Any]:
    """Observe bounded native navigation against the caller's captured source."""
    request = _navigation_request(path=path, targets=targets, limit=limit)
    with TemporaryDirectory(prefix="oh-goon-navigation-evidence-") as directory:
        state = Path(directory)
        with repository_evidence_scope(
            root, state_dir=state / "index", artifact_db=state / "artifacts.sqlite3"
        ) as scope:
            result = _navigation_profile(scope.native, **request, overlap=overlap)
            if overlap:
                # The overlap sample omits files that failed to parse. The
                # index already counted them during this profile's single sync.
                status = scope.native.index.status()
                profile = result["profile"]
                if (
                    status.get("generation") != profile["freshness"].get("generation")
                    or profile["repository_identity"]
                    != f"sha256:{status.get('workspace_fingerprint')}"
                ):
                    raise ValueError("Navigation and index observations differ")
                result["repository_parse_errors"] = status.get("parse_errors")
            scope.verify_policy()
    if require_loaded_hashmarks_runtime() != result["producer_identity"]:
        raise ValueError("Repository navigation producer changed during observation")
    return result
