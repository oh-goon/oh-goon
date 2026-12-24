"""Report-collector style: collectors return data; presenters print.

A report collector (``collect_*``) must never print and must return a
mapping. Presentation lives only in the CLI presenter that consumes
the collector. This keeps startup/warmup reports reusable by doctor,
warmup, and future callers without re-implementing probes.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
COLLECTORS = {
    "backend/src/oh_goon/cli_agent_providers.py": "collect_native_agent_warmup",
    "backend/src/oh_goon/cli_runtime_state.py": "collect_startup_report",
}
PRESENTERS = {
    "backend/src/oh_goon/cli_agent_providers.py": (
        "run_native_warmup_command",
        "collect_native_agent_warmup",
    ),
    "backend/src/oh_goon/cli_runtime_state.py": (
        "run_startup_doctor",
        "collect_startup_report",
    ),
}


def _functions(path: Path) -> dict[str, ast.FunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _calls_print(node: ast.AST) -> bool:
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "print"
        for call in ast.walk(node)
    )


def _calls_name(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == name
        for call in ast.walk(node)
    )


def test_collectors_return_mappings_and_never_print() -> None:
    for relative, name in COLLECTORS.items():
        function = _functions(REPO_ROOT / relative)[name]
        assert not _calls_print(function), f"{name} must not print; presenters print"
        annotation = ast.unparse(function.returns) if function.returns else ""
        assert "dict" in annotation, f"{name} must return a mapping, got {annotation!r}"


def test_presenters_delegate_to_their_collector() -> None:
    for relative, (presenter, collector) in PRESENTERS.items():
        function = _functions(REPO_ROOT / relative)[presenter]
        assert _calls_name(function, collector), (
            f"{presenter} must delegate to {collector} instead of re-implementing probes"
        )
