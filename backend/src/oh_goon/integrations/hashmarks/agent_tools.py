"""Repository evidence for the existing supervised, captured-source Agent tools."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from oh_goon.core.agent_model_selection import MAX_LOCAL_MODEL_CONTEXT_CHARS, ModelPromptJSON
from oh_goon.integrations.hashmarks.repository_scope import repository_evidence_scope
from oh_goon.integrations.hashmarks.runtime_contract import (
    loaded_hashmarks_version,
    require_loaded_hashmarks_runtime,
)

if TYPE_CHECKING:
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff

_EVIDENCE_JSON = ModelPromptJSON()


@dataclass(frozen=True)
class PreparedAgentEvidence:
    root: Path
    handoff: FrozenAgentStepHandoff

    def write_initial_task_query(self) -> Path:
        """Supply the captured task to the evidence process outside its argv."""
        path = self.root / "initial-task.txt"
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


@contextmanager
def prepare_agent_evidence(
    handoff: FrozenAgentStepHandoff,
) -> Generator[PreparedAgentEvidence, None, None]:
    """Materialize captured bytes; the supervised tool owns native index work."""
    handoff.verify()
    with tempfile.TemporaryDirectory(prefix="oh-goon-agent-evidence-") as directory:
        root = Path(directory)
        for role, tree in (("repo", handoff.source.repository), ("skill", handoff.source.skill)):
            base = root / role
            base.mkdir(mode=0o700)
            for member in tree.members:
                path = base.joinpath(*member.path.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with path.open("xb") as stream:
                    stream.write(member.data)
                path.chmod(0o400)
        yield PreparedAgentEvidence(root, handoff)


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
    state = state_directory if state_directory is not None else root / "evidence-state"
    with repository_evidence_scope(
        root / "repo", state_dir=state, artifact_db=state / "artifacts.sqlite3"
    ) as scope:
        native = scope.native
        if correlation_request is not None:
            native.index.sync()
        with native.reads.session():
            envelope = {
                "producer": "Hashmarks",
                "producer_version": loaded_hashmarks_version(),
                "producer_implementation_identity": require_loaded_hashmarks_runtime(),
                "capture_identity": capture_identity,
                "path_prefix": "repo/",
                "repository_absence": "not-claimed",
            }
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
                if not query or "::" not in query:
                    raise ValueError("Source read requires an exact repository symbol locator")
                try:
                    source = native.source.read(query, token_budget=128)
                except KeyError as exc:
                    raise ValueError("Requested repository symbol is unavailable") from exc
                if source.get("symbol_id") != query:
                    raise ValueError("Source read did not return the requested repository symbol")
                return {**envelope, "source_read": source}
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
        if packet.get("producer_implementation_identity") != require_loaded_hashmarks_runtime():
            raise ValueError("evidence producer differs from the loaded runtime")
        if (
            not expected_capture_identity
            or packet.get("capture_identity") != expected_capture_identity
        ):
            raise ValueError("evidence capture differs from the admitted source")
        evidence = packet["evidence"]
        if not isinstance(evidence, dict):
            raise ValueError("native initial evidence is missing")
        presentation = present_repository_evidence(evidence, format="text")
        if presentation.get("reference_space") != "decoded-initial-data":
            raise ValueError("native initial task evidence is required")
        if packet.get("presentation") != presentation:
            raise ValueError("presentation differs from the native evidence")
        projected = {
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
    max_chars: int = 16000,
) -> str:
    """Disclose canonical producer projections without reselecting their facts.

    Raw packets remain in supervised Step evidence. Hashmarks owns the retrieval
    and source projections, including their coverage and omission accounting.
    Only a plain discovered path list may lose trailing entries to fit transport;
    repository-evidence presentations either fit intact or fail disclosure.
    """
    from hashmarks.evidence_presentation import present_repository_evidence
    from hashmarks.operation_contract import validate_operation_response

    from oh_goon.core.errors import FleetPlanInvalid

    try:
        packet = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise FleetPlanInvalid("Hashmarks tool did not return complete evidence JSON") from exc
    if not isinstance(packet, dict) or packet.get("producer") != "Hashmarks":
        raise FleetPlanInvalid("Agent repository tool returned an unexpected evidence envelope")
    try:
        if packet.get("producer_implementation_identity") != require_loaded_hashmarks_runtime():
            raise ValueError("evidence producer differs from the loaded runtime")
        if (
            not expected_capture_identity
            or packet.get("capture_identity") != expected_capture_identity
        ):
            raise ValueError("evidence capture differs from the admitted source")
        projected = {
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
        if expected_source_locator is not None or "source_read" in packet:
            source = validate_operation_response("source", packet.get("source_read"))
            if (
                expected_source_locator is None
                or source.get("query") != expected_source_locator
                or source.get("symbol_id") != expected_source_locator
                or (source.get("path"), source.get("qualname"))
                != tuple(expected_source_locator.split("::", 1))
            ):
                raise ValueError("source read differs from the requested symbol")
            projected["source_read"] = source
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
        choices=("task_evidence", "search_text", "list_paths", "correlate_evidence", "read_symbol"),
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
