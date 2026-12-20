from __future__ import annotations

import ast
from pathlib import Path

from oh_goon.core.source_tree_policy import GRADER_PRIVATE_SOURCE_ROOT
from oh_goon.repository_tooling.architecture.common import (
    Violation,
    module_matches,
    python_ast,
    python_import_dependencies,
)
from oh_goon.repository_tooling.architecture.repository_layout import BACKEND_PACKAGE_ROOT

HASHMARKS_INTEGRATION_ROOT = BACKEND_PACKAGE_ROOT / "integrations" / "hashmarks"
REPOSITORY_TOOLING_ROOT = BACKEND_PACKAGE_ROOT / "repository_tooling"
SECRET_ANSWER_PATH = GRADER_PRIVATE_SOURCE_ROOT.as_posix()


def _qualification_owner(module: str) -> bool:
    # The same package family owns both directions, including graph and
    # blueprint helpers. Keep the boundary independent of a hand-kept roster.
    prefix = "oh_goon.repository_tooling.repository_understanding"
    return module_matches(module, prefix) or module.startswith(prefix + "_")


def _string_literals(path: Path) -> set[str]:
    tree = python_ast(path)
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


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
        imports = python_import_dependencies(path, BACKEND_PACKAGE_ROOT)
        forbidden_imports = sorted(module for _, module in imports if _qualification_owner(module))
        if forbidden_imports:
            violations.append(
                Violation(
                    path,
                    "Hashmarks repository-evidence adapters must not import Repository Understanding "
                    "grading/policy/certificate authority: " + ", ".join(forbidden_imports),
                )
            )

        secret_literals = sorted(
            value for value in _string_literals(path) if SECRET_ANSWER_PATH in value
        )
        if secret_literals:
            violations.append(
                Violation(
                    path,
                    "Hashmarks repository evidence must never contain or address SECRET answer truth",
                )
            )

    for path in _qualification_modules():
        imports = python_import_dependencies(path, BACKEND_PACKAGE_ROOT)
        forbidden = sorted(
            module
            for _, module in imports
            if module_matches(module, "hashmarks")
            or module_matches(module, "oh_goon.integrations.hashmarks")
        )
        if forbidden:
            violations.append(
                Violation(
                    path,
                    "Repository Understanding qualification owners may consume frozen repository evidence only "
                    "through admitted inputs; they must not import Hashmarks repository-intelligence semantics: "
                    + ", ".join(forbidden),
                )
            )

    return violations
