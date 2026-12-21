from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

from oh_goon.core.source_tree_policy import is_grader_private_source_path
from oh_goon.repository_tooling.architecture.common import (
    Violation,
    module_matches,
    python_ast,
    python_import_dependencies,
    python_semantic_facts,
    python_source_bytes,
    unqualified_import_selectors,
)
from oh_goon.repository_tooling.architecture.repository_layout import BACKEND_PACKAGE_ROOT

HASHMARKS_INTEGRATION_ROOT = BACKEND_PACKAGE_ROOT / "integrations" / "hashmarks"
REPOSITORY_TOOLING_ROOT = BACKEND_PACKAGE_ROOT / "repository_tooling"


def _qualification_owner(module: str) -> bool:
    # The same package family owns both directions, including graph and
    # blueprint helpers. Keep the boundary independent of a hand-kept roster.
    prefix = "oh_goon.repository_tooling.repository_understanding"
    return module_matches(module, prefix) or module.startswith(prefix + "_")


def _retrieval_owner(module: str) -> bool:
    return module_matches(module, "hashmarks") or module_matches(
        module, "oh_goon.integrations.hashmarks"
    )


def _import_violations(
    path: Path, forbidden: Callable[[str], bool], message: str
) -> list[Violation]:
    imports = python_import_dependencies(path, BACKEND_PACKAGE_ROOT)
    declared = {name for _, name in imports if forbidden(name)}
    issues = [Violation(path, message + ": " + ", ".join(sorted(declared)))] if declared else []
    # Avoid observing bindings on plain files. Only producer evidence can
    # distinguish an unresolved loader from a local or shadowed callable.
    if b"__import__" in python_source_bytes(path):
        facts = python_semantic_facts(path, imported_only=True)
        candidates = unqualified_import_selectors(facts) - declared
        if any(forbidden(name) for name in candidates):
            issues.append(
                Violation(path, message + " (literal selector, native target unresolved)")
            )
    return issues


def _hashmarks_adapters() -> list[Path]:
    if not HASHMARKS_INTEGRATION_ROOT.is_dir():
        return []
    return sorted(HASHMARKS_INTEGRATION_ROOT.rglob("*.py"))


def _qualification_modules() -> list[Path]:
    if not REPOSITORY_TOOLING_ROOT.is_dir():
        return []
    return sorted(
        path
        for path in REPOSITORY_TOOLING_ROOT.glob("repository_understanding*.py")
        if _qualification_owner(f"oh_goon.repository_tooling.{path.stem}")
    )


def check_repository_understanding_qualification_boundary_contract() -> list[Violation]:
    """Keep repository retrieval/intelligence separate from qualification authority."""

    violations: list[Violation] = []
    for path in _hashmarks_adapters():
        violations.extend(
            _import_violations(
                path,
                _qualification_owner,
                "Hashmarks repository-evidence adapters must not import Repository Understanding "
                "grading/policy/certificate authority",
            )
        )
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and is_grader_private_source_path(node.value)
            for node in ast.walk(python_ast(path))
        ):
            violations.append(
                Violation(
                    path,
                    "Hashmarks repository evidence must never contain or address SECRET answer truth",
                )
            )

    for path in _qualification_modules():
        violations.extend(
            _import_violations(
                path,
                _retrieval_owner,
                "Repository Understanding qualification owners must not import Hashmarks "
                "repository-intelligence semantics",
            )
        )

    return violations
