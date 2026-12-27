"""Report-collector style: collectors return data; presenters print.

A report collector (``collect_*``) must never print and must return a
mapping. Presentation lives only in the CLI presenter that consumes
the collector. This keeps startup/warmup reports reusable by doctor,
warmup, and future callers without re-implementing probes.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _calls_name(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == name
        for call in ast.walk(node)
    )


@pytest.mark.parametrize(
    ("module", "presenter", "collector"),
    [
        (
            "cli_agent_providers",
            "run_native_warmup_command",
            "collect_native_agent_warmup",
        ),
        ("cli_runtime_state", "run_startup_doctor", "collect_startup_report"),
    ],
)
def test_presenters_delegate_to_silent_mapping_collectors(
    module: str, presenter: str, collector: str
) -> None:
    source = REPO_ROOT / "backend/src/oh_goon" / f"{module}.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    function = functions[collector]
    assert not _calls_name(function, "print"), (
        f"{collector} must leave output to the presenter"
    )
    annotation = ast.unparse(function.returns) if function.returns else ""
    assert "dict" in annotation, (
        f"{collector} must return a mapping, got {annotation!r}"
    )
    assert _calls_name(functions[presenter], collector), (
        f"{presenter} must delegate to {collector} instead of re-implementing probes"
    )
