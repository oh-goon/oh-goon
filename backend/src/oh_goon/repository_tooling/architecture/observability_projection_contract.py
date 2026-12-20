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
        if (
            fact["kind"] == "reference"
            and fact.get("qualification") in {"qualified", "conditional"}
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
        if isinstance(node, (ast.Name, ast.Attribute))
        and (span := _node_byte_range(node, offsets)) in origins
    }


def _route_keyword(call: ast.Call, name: str) -> ast.AST | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _observations_route_function(
    tree: ast.Module, origins: dict[ast.AST, str]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    registrations = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in {"get", "post", "put", "patch", "delete", "api_route"}
            ):
                continue
            path = decorator.args[0] if decorator.args else _route_keyword(decorator, "path")
            if isinstance(path, ast.Constant) and path.value == "/observations":
                registrations.append((node, decorator, decorator.func.attr))
    if len(registrations) != 1:
        return None
    handler, route, method = registrations[0]
    operation_id = _route_keyword(route, "operation_id")
    response = _route_keyword(route, "response_model")
    if (
        method == "get"
        and response is not None
        and origins.get(response)
        == "oh_goon.core.models.execution_observability.FleetExecutionTimeline"
        and isinstance(operation_id, ast.Constant)
        and operation_id.value == "fleet_run_execution_observations"
    ):
        return handler
    return None


def _observation_issues_run_command(
    handler: ast.FunctionDef | ast.AsyncFunctionDef,
    facts: PythonSemanticFacts,
    origins: dict[ast.AST, str],
) -> bool:
    """Only direct commands on the handler's declared or injected control plane."""
    injections = {
        call
        for fact, call in facts.call_observations
        if source_binding_name(fact, imported_only=True) == "fastapi.Depends"
        and any(
            source_binding_name(arg, imported_only=True)
            == "oh_goon.api.dependencies.fleet_run_control_plane"
            for arg in fact["arguments"]
        )
    }
    args = handler.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    receivers = {
        arg.arg
        for arg, default in zip(
            positional + args.kwonlyargs, defaults + args.kw_defaults, strict=True
        )
        if default in injections
        or (
            arg.annotation is not None
            and origins.get(arg.annotation)
            == "oh_goon.services.fleet_run_control_plane.FleetRunControlPlane"
        )
    }
    commands = {
        f"{receiver}.{action}"
        for receiver in receivers
        for action in ("start", "start_prepared_plan", "start_bound", "rerun", "readmit", "cancel")
    }
    handler_nodes = set(ast.walk(handler))
    for fact, call in facts.call_observations:
        ref = fact.get("symbolic_reference") or {}
        root = ref.get("root") or {}
        if (
            call in handler_nodes
            and root.get("kind") == "parameter"
            and root.get("scope", {}).get("name") == handler.name
            and source_binding_name(fact, imported_only=False) in commands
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


def _field_annotations(tree: ast.Module, name: str) -> list[ast.expr]:
    return [
        statement.annotation
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for statement in node.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id == name
    ]


def _scout_evidence_uses_canonical_run_model(path: Path) -> bool:
    tree = python_ast(path)
    runs_annotations = _field_annotations(tree, "runs")
    if len(runs_annotations) != 1 or not isinstance(runs_annotations[0], ast.Subscript):
        return False
    row = runs_annotations[0].slice
    if isinstance(row, ast.Tuple):
        match row.elts:
            case [element, ast.Constant(value=value)] if value is Ellipsis:
                row = element
            case _:
                return False
    origins = _type_origins(path, tree, python_semantic_facts(path, imported_only=True, tree=tree))
    return origins.get(row) == "oh_goon.core.execution_observability.RepositoryRunObservation"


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
    statuses = _field_annotations(tree, "status")
    if (
        not statuses
        or any(
            origins.get(status) != "oh_goon.core.vocabulary.GameTapeStatus" for status in statuses
        )
        or any(
            origins.get(base) in {"enum.Enum", "enum.StrEnum"}
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            for base in node.bases
        )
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
