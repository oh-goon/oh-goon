"""Repository evidence for the existing supervised, captured-source Agent tools."""

from __future__ import annotations

import argparse
import json
import tempfile
import uuid
from collections import OrderedDict
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from oh_goon.core.agent_model_selection import MAX_LOCAL_MODEL_CONTEXT_CHARS, ModelPromptJSON
from oh_goon.integrations.hashmarks.repository_exploration import (
    _navigation_profile,
    _navigation_request,
    _validate_navigation_profile,
)
from oh_goon.integrations.hashmarks.repository_scope import repository_evidence_scope
from oh_goon.integrations.hashmarks.runtime_contract import (
    loaded_hashmarks_version,
    require_loaded_hashmarks_runtime,
)

if TYPE_CHECKING:
    from hashmarks import CodeMap

    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff

_EVIDENCE_JSON = ModelPromptJSON()
_SOURCE_TOKEN_BUDGET = 128


@dataclass(frozen=True)
class PreparedAgentEvidence:
    root: Path
    handoff: FrozenAgentStepHandoff

    def write_initial_task_query(self) -> Path:
        """Supply the captured task to the evidence process outside its argv."""
        # Unique per call: materialized roots are reused across Steps of
        # one candidate, and each Step's task differs.
        path = self.root / f"initial-task-{uuid.uuid4().hex}.txt"
        with path.open("xb") as stream:
            path.chmod(0o600)
            stream.write(self.handoff.task.encode("utf-8"))
        return path

    def require_repository_source(self, relative_path: str) -> None:
        """Authorize exact byte delivery using the materialized capture's producer policy."""
        from hashmarks.codemap import EvidenceVisibility

        from oh_goon.core.errors import FleetPlanInvalid

        state = self.root / "evidence-state"
        try:
            require_loaded_hashmarks_runtime()
            with repository_evidence_scope(
                self.root / "repo", state_dir=state, artifact_db=state / "artifacts.sqlite3"
            ) as scope:
                member = scope.native.files.visible_file(relative_path)
                admitted = member is not None and member.visibility is EvidenceVisibility.SOURCE
        except (OSError, RuntimeError, ValueError) as error:
            raise FleetPlanInvalid("Hashmarks repository file visibility is unavailable") from error
        if not admitted:
            raise FleetPlanInvalid("Hashmarks source visibility required for repository file read")


# Materialized evidence roots are read-only and keyed by exact captured
# identities; Steps of one candidate share the root so the Hashmarks
# index is built once per Run instead of once per Step. Bounded to two
# entries; eviction cleans the evicted root.
_EVIDENCE_CACHE: OrderedDict[
    tuple[str, str], tuple[tempfile.TemporaryDirectory[str], PreparedAgentEvidence]
] = OrderedDict()


def _materialize_evidence_root(
    handoff: FrozenAgentStepHandoff,
) -> tuple[tempfile.TemporaryDirectory[str], PreparedAgentEvidence]:
    directory = tempfile.TemporaryDirectory(prefix="oh-goon-agent-evidence-")
    root = Path(directory.name)
    for role, tree in (("repo", handoff.source.repository), ("skill", handoff.source.skill)):
        base = root / role
        base.mkdir(mode=0o700)
        for member in tree.members:
            path = base.joinpath(*member.path.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with path.open("xb") as stream:
                stream.write(member.data)
            path.chmod(0o400)
    return directory, PreparedAgentEvidence(root, handoff)


@contextmanager
def prepare_agent_evidence(
    handoff: FrozenAgentStepHandoff,
) -> Generator[PreparedAgentEvidence, None, None]:
    """Materialize captured bytes; the supervised tool owns native index work."""
    handoff.verify()
    key = (
        handoff.source.repository.content_identity,
        handoff.source.skill.content_identity,
    )
    cached = _EVIDENCE_CACHE.get(key)
    if cached is not None:
        _EVIDENCE_CACHE.move_to_end(key)
        yield PreparedAgentEvidence(cached[1].root, handoff)
        return
    directory, prepared = _materialize_evidence_root(handoff)
    _EVIDENCE_CACHE[key] = (directory, prepared)
    while len(_EVIDENCE_CACHE) > 2:
        _evicted_key, (evicted_directory, _evicted) = _EVIDENCE_CACHE.popitem(last=False)
        evicted_directory.cleanup()
    yield prepared


def _matching_declarations(native: CodeMap, path: str, source: dict[str, Any]) -> dict[str, Any]:
    """Bind the returned choices and their disclosure bound to indexed parents."""
    rows = _source_choices(source) if "ambiguous" in source else [source]
    names = {row["qualname"] for row in rows}
    outline = native.source.outline(path)
    symbols = cast(list[dict[str, object]], outline["symbols"])
    fields = ("path", "parent", "name", "qualname", "start_line", "end_line")
    return {
        "matches_truncated": source.get("matches_truncated"),
        "records": [
            {key: declaration[key] for key in fields}
            for declaration in symbols
            if declaration["qualname"] in names
        ],
    }


def _choice_signature(row: dict[str, Any]) -> bool:
    if isinstance(row.get("signature"), str):
        return "signature_preview" not in row and "signature_truncated" not in row
    return (
        "signature" in row
        and row["signature"] is None
        and row.get("signature_truncated") is True
        and isinstance(row.get("signature_preview"), str)
    )


def _require_source_budget(source: dict[str, Any]) -> None:
    tokens = source.get("estimated_tokens")
    budget = source.get("budget")
    if (
        type(tokens) is not int
        or tokens < 0
        or type(budget) is not int
        or budget != _SOURCE_TOKEN_BUDGET
    ):
        raise ValueError("invalid source budget")
    refused = tokens > _SOURCE_TOKEN_BUDGET
    if source.get("too_large") is not refused:
        raise ValueError("inconsistent source budget refusal")
    if refused and "content" in source:
        raise ValueError("source body supplied despite budget refusal")
    if not refused and not isinstance(source.get("content"), str):
        raise ValueError("missing admitted source body")


def _source_choices(source: dict[str, Any]) -> list[dict[str, Any]]:
    """An ambiguous read carries only native, bodyless choices."""
    matches = source.get("matches")
    if (
        set(source) != {"schema", "query", "ambiguous", "matches", "matches_truncated"}
        or source["ambiguous"] is not True
        or type(source["matches_truncated"]) is not bool
        or not isinstance(matches, list)
        or len(matches) < 2
    ):
        raise ValueError("invalid ambiguous source read")
    allowed = {
        "path",
        "qualname",
        "symbol_id",
        "lines",
        "signature",
        "signature_preview",
        "signature_truncated",
        "start_byte_column",
        "end_byte_column",
    }
    for row in matches:
        if not isinstance(row, dict) or not row.keys() <= allowed or not _choice_signature(row):
            raise ValueError("invalid source choice")
        for key in ("start_byte_column", "end_byte_column"):
            if key in row and type(row[key]) is not int:
                raise ValueError("invalid choice column")
    return matches


def _require_parent_match(
    row: dict[str, Any], declaration: dict[str, Any], path: str, requested: str
) -> None:
    name = row.get("qualname")
    parent, _, member = requested.rpartition(".")
    if (
        not isinstance(name, str)
        or not name
        or name == requested
        or (row.get("path"), row.get("symbol_id")) != (path, f"{path}::{name}")
    ):
        raise ValueError("source read differs from the requested symbol")
    expected = (path, name, parent, member)
    actual = tuple(declaration.get(key) for key in ("path", "qualname", "parent", "name"))
    if not parent or not member or actual != expected:
        raise ValueError("declaration differs from the requested symbol")
    lines = row.get("lines")
    span = [declaration["start_line"], declaration["end_line"]]
    if (
        not isinstance(lines, list)
        or lines != span
        or not all(type(line) is int for line in (*lines, *span))
        or not 1 <= lines[0] <= lines[1]
    ):
        raise ValueError("source span differs from the requested symbol")


def _requested_source_read(packet: dict[str, Any], expected: str | None) -> dict[str, Any]:
    """Bind the query and each canonical occurrence without selecting a match."""
    from hashmarks.operation_contract import validate_operation_response

    source = validate_operation_response("source", packet.get("source_read"))
    if not expected or source.get("query") != expected:
        raise ValueError("source read differs from the requested symbol")
    path, requested = expected.split("::", 1)
    if "ambiguous" not in source:
        _require_source_budget(source)
    if "ambiguous" not in source and source.get("symbol_id") == expected:
        if "source_declarations" in packet or (source.get("path"), source.get("qualname")) != (
            path,
            requested,
        ):
            raise ValueError("source read differs from the requested symbol")
        return source

    if "matches" in source or "ambiguous" in source:
        rows = _source_choices(source)
    else:
        rows = [source]
    declarations = packet.get("source_declarations")
    if not isinstance(declarations, dict) or declarations.get(
        "matches_truncated"
    ) is not source.get("matches_truncated"):
        raise ValueError("missing or inconsistent choices for the requested symbol")
    witnesses = declarations.get("records")
    if not isinstance(witnesses, list) or len(witnesses) != len(rows):
        raise ValueError("missing declarations for the requested symbol")
    by_name = {item["qualname"]: item for item in witnesses if isinstance(item, dict)}
    if len(by_name) != len(rows):
        raise ValueError("invalid declarations for the requested symbol")
    for row in rows:
        _require_parent_match(row, by_name.pop(row.get("qualname"), {}), path, requested)
    return source


def _read_symbol(native: CodeMap, query: str | None) -> dict[str, Any]:
    if not query or "::" not in query:
        raise ValueError("Source read requires an exact repository symbol locator")
    try:
        source = native.source.read(query, token_budget=_SOURCE_TOKEN_BUDGET)
    except KeyError as exc:
        raise ValueError("Requested repository symbol is unavailable") from exc
    result: dict[str, Any] = {"source_read": source}
    if source.get("symbol_id") != query:
        # A qualified parent can yield a different occurrence ID or several
        # choices. Keep only the matching indexed records in supervised evidence.
        result["source_declarations"] = _matching_declarations(
            native, query.split("::", 1)[0], source
        )
    _requested_source_read(result, query)
    return result


def repository_observation(
    root: Path,
    *,
    tool: str,
    query: str | None,
    capture_identity: str,
    state_directory: Path | None = None,
) -> dict[str, Any]:
    from hashmarks.codemap import EvidenceVisibility
    from hashmarks.evidence_presentation import present_repository_evidence

    correlation_request = None
    if tool == "correlate_evidence":
        if not query:
            raise ValueError("Evidence correlation requires a structured request")
        correlation_request = json.loads(query)
        if not isinstance(correlation_request, dict):
            raise ValueError("Evidence correlation requires a JSON request object")
    navigation_request = None
    if tool == "navigation_profile":
        if not query:
            raise ValueError("Navigation profile requires a JSON request object")
        navigation_request = json.loads(query)
        if not isinstance(navigation_request, dict) or not navigation_request.keys() <= {
            "path",
            "targets",
            "limit",
        }:
            raise ValueError("Navigation profile requires supported selection fields")
        _navigation_request(
            path=navigation_request.get("path"),
            targets=navigation_request.get("targets"),
            limit=navigation_request.get("limit"),
        )
    state = state_directory if state_directory is not None else root / "evidence-state"
    with repository_evidence_scope(
        root / "repo", state_dir=state, artifact_db=state / "artifacts.sqlite3"
    ) as scope:
        native = scope.native
        envelope = {
            "producer": "Hashmarks",
            "producer_version": loaded_hashmarks_version(),
            "producer_implementation_identity": require_loaded_hashmarks_runtime(),
            "capture_identity": capture_identity,
            "path_prefix": "repo/",
            "repository_absence": "not-claimed",
        }
        if navigation_request is not None:
            # The native profile synchronizes and owns its read session. Opening
            # another session first would bind the observation to an older cut.
            observation = _navigation_profile(native, **navigation_request)
            if observation["producer_identity"] != envelope["producer_implementation_identity"]:
                raise ValueError("Navigation profile producer changed during observation")
            return {
                **envelope,
                "navigation_request": navigation_request,
                "navigation_profile": observation["profile"],
                "presentation": observation["presentation"],
            }
        if correlation_request is not None:
            native.index.sync()
        with native.reads.session():
            if correlation_request is not None:
                try:
                    correlation = native.correlation.observe(**correlation_request)
                except TypeError as exc:
                    raise ValueError(f"Invalid evidence correlation request: {exc}") from exc
                return {
                    **envelope,
                    "correlation": correlation,
                    "presentation": present_repository_evidence(correlation, format="compact"),
                }
            if tool == "task_evidence":
                if not query:
                    raise ValueError("Task evidence requires the original task")
                evidence = native.tasks.evidence(
                    query,
                    limit=4,
                    per_role=1,
                    token_budget=512,
                    result_mode="initial",
                )
                return {
                    **envelope,
                    "evidence": evidence,
                    "presentation": present_repository_evidence(evidence, format="text"),
                }
            if tool == "list_paths":
                paths = [
                    item.rel
                    for item in native.files.iter_files()
                    if item.visibility is not EvidenceVisibility.DENY
                ]
                return {
                    **envelope,
                    "discovery_coverage": native.files.discovery_coverage(len(paths)),
                    "paths": ["repo/" + path for path in paths],
                }
            if tool == "read_symbol":
                return {**envelope, **_read_symbol(native, query)}
            if tool != "search_text" or not query:
                raise ValueError("Repository evidence requires a supported tool and query")
            retrieval = cast(dict[str, Any], native.search.packet(query, limit=2))
            paths = list(dict.fromkeys(item["path"] for item in retrieval["results"]))
            return {
                **envelope,
                # Put producer bounds/freshness before possibly long source text so
                # bounded prompt disclosure retains the evidence's practical limits.
                "retrieval_state": {
                    key: value for key, value in retrieval.items() if key != "results"
                },
                "retrieval": retrieval,
                "source": native.source.scoped_occurrences(paths, query, limit=4, context_lines=1)
                if paths
                else None,
            }


def _prompt_provenance(packet: dict[str, Any], expected_capture_identity: str) -> dict[str, Any]:
    """Bind both prompt paths to the loaded producer and admitted capture."""
    if packet.get("producer_implementation_identity") != require_loaded_hashmarks_runtime():
        raise ValueError("evidence producer differs from the loaded runtime")
    if packet.get("producer_version") != loaded_hashmarks_version():
        raise ValueError("evidence producer version differs from the loaded runtime")
    if not expected_capture_identity or packet.get("capture_identity") != expected_capture_identity:
        raise ValueError("evidence capture differs from the admitted source")
    if packet.get("path_prefix") != "repo/" or packet.get("repository_absence") != "not-claimed":
        raise ValueError("evidence repository scope or absence qualification differs from capture")
    return {
        key: packet[key]
        for key in (
            "producer",
            "producer_version",
            "producer_implementation_identity",
            "capture_identity",
            "path_prefix",
            "repository_absence",
        )
    }


def task_evidence_prompt(
    stdout: str, *, expected_capture_identity: str, max_chars: int = MAX_LOCAL_MODEL_CONTEXT_CHARS
) -> str:
    """Disclose the native initial presentation intact within a caller budget.

    The encoded packet remains in supervised Step evidence. This function adds
    only transport provenance; Hashmarks owns every displayed repository fact,
    its qualifications and its omission ledger. Oversize facts fail disclosure
    rather than becoming a silently clipped or consumer-selected observation.
    """
    from hashmarks.evidence_presentation import present_repository_evidence

    from oh_goon.core.errors import FleetPlanInvalid

    try:
        packet = json.loads(stdout)
        if not isinstance(packet, dict) or packet.get("producer") != "Hashmarks":
            raise ValueError("unexpected producer envelope")
        projected = _prompt_provenance(packet, expected_capture_identity)
        evidence = packet["evidence"]
        if not isinstance(evidence, dict):
            raise ValueError("native initial evidence is missing")
        presentation = present_repository_evidence(evidence, format="text")
        if presentation.get("reference_space") != "decoded-initial-data":
            raise ValueError("native initial task evidence is required")
        if packet.get("presentation") != presentation:
            raise ValueError("presentation differs from the native evidence")
        # The producer already names both identities in its complete presentation.
        # Avoid repeating those fields in the transport envelope on each turn.
        identities = presentation["source_identities"]
        if not isinstance(identities, dict):
            raise ValueError("native presentation identities are missing")
        for key in ("evidence_packet_identity", "source_evidence_identity"):
            identity = evidence[key]
            if not isinstance(identity, str) or not identity or identities.get(key) != identity:
                raise ValueError(f"native presentation does not bind {key}")
        projected["presentation"] = presentation
        encoded = _EVIDENCE_JSON.encode(projected)
    except (KeyError, TypeError, ValueError) as exc:
        raise FleetPlanInvalid(f"Invalid Hashmarks task evidence: {exc}") from exc
    if len(encoded) > max_chars:
        raise FleetPlanInvalid("Native task evidence presentation exceeds the prompt budget")
    return encoded


def prompt_observation(
    stdout: str,
    *,
    expected_capture_identity: str,
    expected_source_locator: str | None = None,
    expected_navigation_request: dict[str, Any] | None = None,
    max_chars: int = 16000,
) -> str:
    """Disclose canonical producer projections without reselecting their facts.

    Raw packets remain in supervised Step evidence. Hashmarks owns the retrieval
    and source projections, including their coverage and omission accounting.
    Only a plain discovered path list may lose trailing entries to fit transport;
    repository-evidence presentations either fit intact or fail disclosure.
    """
    from hashmarks.evidence_presentation import present_repository_evidence

    from oh_goon.core.errors import FleetPlanInvalid

    try:
        packet = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise FleetPlanInvalid("Hashmarks tool did not return complete evidence JSON") from exc
    if not isinstance(packet, dict) or packet.get("producer") != "Hashmarks":
        raise FleetPlanInvalid("Agent repository tool returned an unexpected evidence envelope")
    try:
        projected = _prompt_provenance(packet, expected_capture_identity)
        if expected_navigation_request is not None or "navigation_profile" in packet:
            # Compare JSON types independently of key order. Python dict equality
            # would accept true or 1.0 in place of an integer limit of 1.
            if (
                expected_navigation_request is None
                or json.dumps(packet.get("navigation_request"), sort_keys=True)
                != json.dumps(expected_navigation_request, sort_keys=True)
                or expected_source_locator is not None
                or "source_read" in packet
            ):
                raise ValueError("Navigation profile differs from the requested selection")
            _validate_navigation_profile(
                packet.get("navigation_profile"),
                packet.get("presentation"),
                **expected_navigation_request,
            )
            projected["navigation_profile"] = packet["presentation"]
        elif expected_source_locator is not None or "source_read" in packet:
            projected["source_read"] = _requested_source_read(packet, expected_source_locator)
        else:
            for kind in ("retrieval", "source", "correlation"):
                if kind == "correlation" and kind not in packet:
                    continue
                native = packet.get(kind)
                if native is None:
                    projected[kind] = None
                    continue
                if not isinstance(native, dict):
                    raise ValueError(f"native {kind} evidence is not an object")
                presentation = present_repository_evidence(native, format="compact")
                if presentation.get("supported") is not True:
                    raise ValueError(f"native {kind} presentation is unsupported")
                projected[kind] = presentation
            if "paths" in packet:
                projected["paths"] = list(packet["paths"])
                projected["discovery_coverage"] = packet["discovery_coverage"]
                projected["omitted_paths"] = 0
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise FleetPlanInvalid(f"Invalid Hashmarks repository evidence: {exc}") from exc
    encoder = _EVIDENCE_JSON
    encoded = encoder.encode(projected)
    if len(encoded) <= max_chars:
        return encoded
    if paths := projected.get("paths"):
        projected["paths"] = []
        # Reserve the exact envelope, counting the variable-width omission total separately.
        size = len(encoder.encode(projected)) - len(str(projected["omitted_paths"]))
        for index, path in enumerate(paths):
            size += len(encoder.encode(path)) + int(index > 0)
            if size + len(str(len(paths) - index - 1)) > max_chars:
                break
            projected["paths"].append(path)
        projected["omitted_paths"] = len(paths) - len(projected["paths"])
        encoded = encoder.encode(projected)
        if len(encoded) <= max_chars:
            return encoded
    raise FleetPlanInvalid("Native repository evidence presentation exceeds the prompt budget")


def agent_evidence_main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tool",
        choices=(
            "task_evidence",
            "search_text",
            "list_paths",
            "correlate_evidence",
            "read_symbol",
            "navigation_profile",
        ),
        required=True,
    )
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--query")
    query.add_argument("--query-file", type=Path)
    parser.add_argument("--capture-identity", required=True)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--state-directory", type=Path, default=None)
    args = parser.parse_args()
    try:
        query_text = args.query
        if args.query_file is not None:
            with args.query_file.open("rb") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError("Repository query exceeds 65536 UTF-8 bytes")
            query_text = data.decode("utf-8")
            if not query_text.strip() or "\x00" in query_text:
                raise ValueError("Repository query must be nonblank text without NUL")
        result = repository_observation(
            args.root if args.root is not None else Path.cwd(),
            tool=args.tool,
            query=query_text,
            capture_identity=args.capture_identity,
            state_directory=args.state_directory,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Hashmarks repository evidence unavailable: {exc}")
        return 65
    print(_EVIDENCE_JSON.encode(result))
    return 0
