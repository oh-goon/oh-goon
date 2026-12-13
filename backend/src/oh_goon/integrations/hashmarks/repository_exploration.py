"""The released producer observes one captured repository for the guided UI."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, cast

from oh_goon.integrations.hashmarks.repository_scope import repository_evidence_scope
from oh_goon.integrations.hashmarks.runtime_contract import require_loaded_hashmarks_runtime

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
