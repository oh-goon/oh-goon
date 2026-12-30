from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_source_navigation_links_resolve_to_current_owners() -> None:
    documents = (
        ROOT / "AGENTS.md",
        ROOT / "backend/README.md",
        ROOT / "backend/src/oh_goon/README.md",
        ROOT / "backend/tests/README.md",
        ROOT / "scripts/README.md",
        ROOT / "docs/development/CODE_TOUR.md",
        ROOT / "docs/development/STRUCTURAL_AUTHORITY_GUARD.md",
        ROOT / "docs/ARCHITECTURE.md",
        ROOT / "docs/development/SSOT.md",
        ROOT / "docs/README.md",
        ROOT / "docs/DEVELOPMENT.md",
        ROOT / "docs/execution-boundary.md",
        ROOT / "docs/AUTOMATION_MODEL.md",
        ROOT / "docs/CI_CD_CONTRACT.md",
        ROOT / "docs/DATAFLOW.md",
        ROOT / "docs/GETTING_STARTED.md",
        ROOT / "docs/OBSERVABILITY.md",
        ROOT / "docs/TROUBLESHOOTING.md",
        ROOT / "docs/development/ARCHITECTURE_DECISIONS.md",
        ROOT / "docs/development/CANONICAL_WORKFLOW.md",
        ROOT / "docs/development/DATAFLOW.md",
        ROOT / "docs/development/DIAGNOSTICS.md",
        ROOT / "docs/development/DOCUMENTATION_ANTI_DRIFT.md",
        ROOT / "docs/development/EXECUTION_AUTHORITY_CLOSURE.md",
        ROOT / "docs/development/EXECUTION_SUPERVISOR.md",
        ROOT / "docs/development/FLEET_PLANS.md",
        ROOT / "docs/development/GAME_TAPE.md",
        ROOT / "docs/development/WRITE_PATH.md",
        ROOT / "docs/architecture/hashmarks-oh-goon-authority-boundary.md",
        ROOT / "examples/README.md",
        ROOT / "docs/development/OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md",
        ROOT / "docs/development/OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md",
        ROOT / "docs/development/CHATGPT_ITERATION.md",
        ROOT / "docs/development/REAL_LIFECYCLE_QA.md",
        ROOT / "docs/AGENT_SKILLS.md",
        ROOT / "docs/AGENT_PROVIDERS.md",
        ROOT / "docs/development/AGENT_RUNTIME_OWNERS.md",
        ROOT / "docs/development/AGENT_HARNESS_COMPATIBILITY.md",
        ROOT / "docs/development/HASHMARKS_EXECUTION_LAYER.md",
        ROOT / "docs/architecture/ADR_AGENT_WORKLOAD_CANONICAL_EXECUTION.md",
        ROOT / "docs/architecture/ADR_SKILL_03A_HARNESS_DATA_BOUNDARY.md",
    )
    broken = []
    for document in documents:
        text = document.read_text(encoding="utf-8")
        hrefs = re.findall(r"\[[^\]\n]+\]\(([^)\s]+)\)", text)
        hrefs.extend(re.findall(r"(?m)^ {0,3}\[[^\]\n]+\]:[ \t]*<?([^\s>]+)>?", text))
        for href in hrefs:
            if href.startswith(("https://", "http://", "mailto:", "#")):
                continue
            target = href.split("#", 1)[0]
            if target and not (document.parent / target).exists():
                broken.append(f"{document.relative_to(ROOT)} -> {target}")
    assert not broken, "Broken owner navigation:\n" + "\n".join(broken)


def test_source_navigation_covers_current_python_package_owners() -> None:
    package = ROOT / "backend/src/oh_goon"
    navigation = package / "README.md"
    package_owners = {
        child.resolve()
        for child in package.iterdir()
        if child.is_dir() and (child / "__init__.py").is_file()
    }
    linked_owners = {
        (navigation.parent / href).resolve()
        for href in re.findall(
            r"\[[^\]\n]+\]\(([^)\s]+)\)", navigation.read_text(encoding="utf-8")
        )
        if ":" not in href and "#" not in href
    }
    missing = sorted(
        str(path.relative_to(package)) for path in package_owners - linked_owners
    )
    assert not missing, (
        f"Python package owners missing from source navigation: {missing}"
    )


def test_executor_unavailable_message_points_to_explicit_repository_setup_path() -> (
    None
):
    from oh_goon.core.strict_executor_authority import EXECUTORS_FILE_ENV
    from oh_goon.services.certification_bootstrap import (
        certification_executor_unavailable,
    )

    message = certification_executor_unavailable("systemd user manager is unavailable")

    assert "systemd user manager is unavailable" in message
    assert EXECUTORS_FILE_ENV in message
    assert "Delegate=yes" in message
    assert "make strict-executor-setup" in message


def test_certification_answer_documents_remain_valid_yaml() -> None:
    paths = sorted((ROOT / "docs/certification/answers").glob("*.yml"))
    assert paths
    for path in paths:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict), path
