from __future__ import annotations

import ast
from pathlib import Path

from oh_goon.repository_tooling.architecture.common import (
    PythonSemanticFacts,
    Violation,
    _node_byte_range,
    module_matches,
    package_import_name,
    python_ast,
    python_import_dependencies,
    python_semantic_facts,
    source_binding_name,
    source_binding_packet,
    source_import_spelling,
)
from oh_goon.repository_tooling.architecture.repository_layout import BACKEND_PACKAGE_ROOT

_CANONICAL_RUN_FIELDS = frozenset(
    {
        "run_id",
        "started_at",
        "run_status",
        "repository_id",
        "repository_name",
        "repository_status",
    }
)
_CONTROL_PLANE = "oh_goon.services.fleet_run_control_plane.FleetRunControlPlane"
_CONTROL_COMMANDS = frozenset(
    {
        "start",
        "start_prepared_plan",
        "start_bound",
        "rerun",
        "readmit",
        "cancel",
        "export_artifact",
        "begin_agent_campaign",
        "claim_agent_campaign",
        "control_agent_campaign",
        "commit_agent_campaign_decision",
        "transfer_original_dead_fleet_recovery",
        "resume_local_lace_takeover",
        "retire_pi_session",
        "quiesce",
        "reconcile_worker_resources",
        "cancel_active_for_shutdown",
        "shutdown",
    }
)


def _type_origins(path: Path, tree: ast.Module, facts: PythonSemanticFacts) -> dict[ast.AST, str]:
    """Match the exact type expression, including aliases reported by Hashmarks."""
    source = facts.evidence.source_bytes
    if source is None:
        raise ValueError("Observation type source unavailable")
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    package = ".".join(path.parent.relative_to(BACKEND_PACKAGE_ROOT.parent).parts)
    origins = {}
    for fact in source_binding_packet(facts.evidence, language="python")["facts"]:
        target = fact.get("target")
        if fact["kind"] == "forward-annotation-reference":
            # A reference inside a quoted union shares the outer string's range.
            # Require the producer's reference to span the whole decoded type.
            decoded = fact["annotation"]["decoded_text"]
            if fact["parsed_expression"]["range"] != {
                "start_byte": 0,
                "end_byte": len(decoded.encode("utf-8")),
            }:
                continue
        elif fact["kind"] != "reference":
            continue
        if (
            fact.get("qualification") in {"qualified", "conditional"}
            and set(fact.get("conditions", ())) <= {"type-syntax"}
            and not fact.get("reasons")
            and isinstance(target, dict)
            and target.get("kind") == "import"
        ):
            span = fact["range"]
            origins[span["start_byte"], span["end_byte"]] = package_import_name(
                source_import_spelling(target), package
            )
    return {
        node: origins[span]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Name, ast.Attribute, ast.Constant))
        and (span := _node_byte_range(node, offsets)) in origins
    }


def _route_keyword(call: ast.Call, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _get_registration(method: str, route: ast.Call) -> bool:
    if method == "get":
        return True
    methods = _route_keyword(route, "methods")
    return (
        method == "api_route"
        and isinstance(methods, (ast.List, ast.Tuple, ast.Set))
        and len(methods.elts) == 1
        and isinstance(methods.elts[0], ast.Constant)
        and methods.elts[0].value == "GET"
    )


def _observations_route_function(
    tree: ast.Module, origins: dict[ast.AST, str]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    registrations: list[str] = []
    handlers: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = node.decorator_list
        elif isinstance(node, ast.Expr):
            calls = [node.value]
        else:
            continue
        for route in calls:
            if not isinstance(route, ast.Call) or not isinstance(route.func, ast.Attribute):
                continue
            method = route.func.attr
            if isinstance(node, ast.Expr):
                if method != "add_api_route":
                    continue
            elif method not in {
                "get",
                "post",
                "put",
                "patch",
                "delete",
                "head",
                "options",
                "trace",
                "api_route",
            }:
                continue
            path = route.args[0] if route.args else _route_keyword(route, "path")
            if not isinstance(path, ast.Constant) or path.value != "/observations":
                continue
            # Only compare the authored receiver, independent of its local spelling.
            router = ast.dump(route.func.value)
            registrations.append(router)
            operation_id = _route_keyword(route, "operation_id")
            response = _route_keyword(route, "response_model")
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and _get_registration(method, route)
                and response is not None
                and origins.get(response)
                == "oh_goon.core.models.execution_observability.FleetExecutionTimeline"
                and isinstance(operation_id, ast.Constant)
                and operation_id.value == "fleet_run_execution_observations"
            ):
                handlers.append((router, node))
    if len(handlers) != 1:
        return None
    router, handler = handlers[0]
    return handler if registrations.count(router) == 1 else None


def _annotation_parts(
    annotation: ast.expr | None, origins: dict[ast.AST, str]
) -> tuple[ast.expr, ...]:
    if annotation is None:
        return ()
    if (
        isinstance(annotation, ast.Subscript)
        and origins.get(annotation.value) in {"typing.Annotated", "typing_extensions.Annotated"}
        and isinstance(annotation.slice, ast.Tuple)
        and len(annotation.slice.elts) >= 2
    ):
        return tuple(annotation.slice.elts)
    return (annotation,)


def _plane_dependency(value: ast.expr | None, origins: dict[ast.AST, str]) -> bool:
    if not isinstance(value, ast.Call) or origins.get(value.func) != "fastapi.Depends":
        return False
    provider = value.args[0] if value.args else _route_keyword(value, "dependency")
    return (
        provider is not None
        and origins.get(provider) == "oh_goon.api.dependencies.fleet_run_control_plane"
    )


def _observation_issues_run_command(
    handler: ast.FunctionDef | ast.AsyncFunctionDef,
    facts: PythonSemanticFacts,
    origins: dict[ast.AST, str],
) -> bool:
    """Only direct commands on the handler's declared or injected control plane."""
    args = handler.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    receivers = set()
    for arg, default in zip(positional + args.kwonlyargs, defaults + args.kw_defaults, strict=True):
        annotation = _annotation_parts(arg.annotation, origins)
        if (annotation and origins.get(annotation[0]) == _CONTROL_PLANE) or any(
            _plane_dependency(value, origins) for value in (default, *annotation[1:])
        ):
            receivers.add(arg.arg)
    handler_nodes = set(ast.walk(handler))
    for fact, call in facts.call_observations:
        if call not in handler_nodes:
            continue
        owner, _, method = origins.get(call.func, "").rpartition(".")
        if owner == _CONTROL_PLANE and method in _CONTROL_COMMANDS:
            return True
        ref = fact.get("symbolic_reference") or {}
        root = ref.get("root") or {}
        receiver, _, action = (source_binding_name(fact, imported_only=False) or "").rpartition(".")
        if (
            root.get("kind") == "parameter"
            and root.get("scope", {}).get("name") == handler.name
            and receiver in receivers
            and action in _CONTROL_COMMANDS
        ):
            return True
    return False


def _scout_duplicate_run_models() -> list[Path]:
    duplicates: list[Path] = []
    scout_root = BACKEND_PACKAGE_ROOT / "scout"
    for path in sorted(scout_root.rglob("*.py")):
        tree = python_ast(path)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            fields = {
                statement.target.id
                for statement in node.body
                if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)
            }
            if _CANONICAL_RUN_FIELDS <= fields:
                duplicates.append(path)
                break
    return duplicates


def _field_annotations(tree: ast.Module, name: str, *, schema: str | None = None) -> list[ast.expr]:
    return [
        statement.annotation
        for node in tree.body
        if isinstance(node, ast.ClassDef) and (schema is None or node.name == schema)
        for statement in node.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id == name
    ]


def _scout_evidence_uses_canonical_run_model(path: Path) -> bool:
    tree = python_ast(path)
    runs_annotations = _field_annotations(tree, "runs")
    if len(runs_annotations) != 1:
        return False
    origins = _type_origins(path, tree, python_semantic_facts(path, imported_only=True, tree=tree))
    collection = _annotation_parts(runs_annotations[0], origins)[0]
    if not isinstance(collection, ast.Subscript):
        return False
    row = collection.slice
    if isinstance(row, ast.Tuple):
        match row.elts:
            case [element, ast.Constant(value=value)] if value is Ellipsis:
                row = element
            case _:
                return False
    return (
        origins.get(_annotation_parts(row, origins)[0])
        == "oh_goon.core.execution_observability.RepositoryRunObservation"
    )


def check_observability_projection_contract() -> list[Violation]:
    """Keep execution observability downstream, read-only, and on canonical status facts."""
    violations: list[Violation] = []
    projection = BACKEND_PACKAGE_ROOT / "core/execution_observability.py"
    for _, module in sorted(python_import_dependencies(projection, BACKEND_PACKAGE_ROOT)):
        if any(
            module_matches(module, owner)
            for owner in ("oh_goon.runtime", "oh_goon.services", "oh_goon.integrations")
        ):
            violations.append(
                Violation(
                    projection,
                    f"execution observability must not depend on control/effect owner {module}",
                )
            )
        if module_matches(module, "oh_goon.scout"):
            violations.append(
                Violation(projection, "canonical execution observability must not depend on Scout")
            )

    model = BACKEND_PACKAGE_ROOT / "core/models/execution_observability.py"
    tree = python_ast(model)
    origins = _type_origins(
        model, tree, python_semantic_facts(model, imported_only=True, tree=tree)
    )
    statuses = _field_annotations(tree, "status", schema="ExecutionStatusCount")
    if (
        len(statuses) != 1
        or origins.get(_annotation_parts(statuses[0], origins)[0])
        != "oh_goon.core.vocabulary.GameTapeStatus"
    ):
        violations.append(
            Violation(
                model,
                "execution observability must reuse canonical status vocabulary from GameTapeStatus",
            )
        )

    scout = BACKEND_PACKAGE_ROOT / "scout/evidence.py"
    if not _scout_evidence_uses_canonical_run_model(scout):
        violations.append(
            Violation(
                scout,
                "Scout evidence must consume canonical RepositoryRunObservation from core execution observability",
            )
        )
    for duplicate in _scout_duplicate_run_models():
        violations.append(
            Violation(
                duplicate,
                "Scout must not define a second Run identity/status representation",
            )
        )

    route = BACKEND_PACKAGE_ROOT / "api/routes/fleet_runs.py"
    route_tree = python_ast(route)
    facts = python_semantic_facts(route, imported_only=True, tree=route_tree)
    origins = _type_origins(route, route_tree, facts)
    route_function = _observations_route_function(route_tree, origins)
    if route_function is None:
        violations.append(
            Violation(
                route,
                "expected exactly one canonical GET /observations FleetExecutionTimeline route with public operation identity",
            )
        )
    elif _observation_issues_run_command(route_function, facts, origins):
        violations.append(Violation(route, "GET /observations must remain read-only"))
    return violations
