from __future__ import annotations

from oh_goon.repository_tooling.architecture.common import (
    Violation,
    module_matches,
    python_import_dependencies,
)
from oh_goon.repository_tooling.architecture.repository_layout import BACKEND_PACKAGE_ROOT


def check_backend_boundaries() -> list[Violation]:
    violations: list[Violation] = []
    forbidden = {
        "core": (
            "oh_goon.api",
            "oh_goon.services",
            "oh_goon.runtime",
            "oh_goon.integrations",
        ),
        "integrations": ("oh_goon.api", "oh_goon.services", "oh_goon.runtime"),
        "runtime": ("oh_goon.api", "oh_goon.services"),
        "services": ("oh_goon.api",),
    }
    # Keep the existing self-certification entry points scoped to their exact
    # protocol or Plan owner, including imports through the parent package.
    bridges = {
        "workflow.py": {
            "oh_goon.repository_tooling.source_normalization",
            "oh_goon.repository_tooling.certification_bootstrap_protocol",
        },
        "cli_self.py": {"oh_goon.repository_tooling.self_certification_plan"},
        "cli_developer.py": {"oh_goon.repository_tooling.certification_bootstrap_protocol"},
        "cli_parser.py": {"oh_goon.repository_tooling._self_certification_plan_units"},
    }
    for path in BACKEND_PACKAGE_ROOT.rglob("*.py"):
        relative = path.relative_to(BACKEND_PACKAGE_ROOT)
        layer = relative.parts[0]
        if layer == "repository_tooling":
            continue
        owners = forbidden.get(layer, ())
        allowed = bridges.get(relative.as_posix(), set())
        rejected: set[str] = set()
        for module, target in sorted(python_import_dependencies(path, BACKEND_PACKAGE_ROOT)):
            for owner in owners:
                if module_matches(target, owner):
                    rejected.add(module if module_matches(module, owner) else target)
            if module_matches(target, "scripts") or (
                module_matches(target, "oh_goon.repository_tooling")
                and module not in allowed
                and target not in allowed
            ):
                violations.append(
                    Violation(
                        path, f"installed product code must not import repository tooling: {target}"
                    )
                )
        for module in sorted(rejected):
            violations.append(Violation(path, f"{layer} layer must not import {module}"))
    return violations
