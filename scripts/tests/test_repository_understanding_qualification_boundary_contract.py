import pytest
from pathlib import Path

from oh_goon.repository_tooling.architecture import (
    repository_understanding_qualification_boundary_contract as contract,
)


def test_repository_understanding_qualification_boundary_current_tree() -> None:
    assert (
        contract.check_repository_understanding_qualification_boundary_contract() == []
    )


@pytest.mark.parametrize(
    "import_statement",
    [
        "from oh_goon.repository_tooling.repository_understanding_policy import grade_candidate\n",
        "from oh_goon.repository_tooling.repository_understanding_material import load_exam\n",
    ],
)
def test_hashmarks_adapter_cannot_import_ru_grading_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, import_statement: str
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations" / "hashmarks"
    integrations.mkdir(parents=True)
    adapter = integrations / "banana.py"
    adapter.write_text(
        import_statement,
        encoding="utf-8",
    )
    repository_tooling = package / "repository_tooling"
    repository_tooling.mkdir()
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", repository_tooling)

    violations = (
        contract.check_repository_understanding_qualification_boundary_contract()
    )

    assert any(
        item.path == adapter
        and "must not import Repository Understanding" in item.message
        for item in violations
    )


def test_hashmarks_adapter_cannot_address_secret_answer_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations" / "hashmarks"
    integrations.mkdir(parents=True)
    adapter = integrations / "banana.py"
    adapter.write_text(
        'ANSWER_ROOT = "docs/certification/answers/private-canary"\n', encoding="utf-8"
    )
    repository_tooling = package / "repository_tooling"
    repository_tooling.mkdir()
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", repository_tooling)

    violations = (
        contract.check_repository_understanding_qualification_boundary_contract()
    )

    assert any(
        item.path == adapter and "SECRET answer truth" in item.message
        for item in violations
    )
    assert all("private-canary" not in item.message for item in violations)


def test_hashmarks_package_boundary_is_recursive_and_filename_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations" / "hashmarks"
    nested = integrations / "nested"
    nested.mkdir(parents=True)
    adapter = nested / "anything.py"
    adapter.write_text(
        "from oh_goon.repository_tooling.repository_understanding_policy import grade_candidate\n",
        encoding="utf-8",
    )
    repository_tooling = package / "repository_tooling"
    repository_tooling.mkdir()
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", repository_tooling)

    violations = (
        contract.check_repository_understanding_qualification_boundary_contract()
    )

    assert any(
        item.path == adapter
        and "must not import Repository Understanding" in item.message
        for item in violations
    )


def test_hashmarks_package_secret_rule_is_filename_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations" / "hashmarks"
    integrations.mkdir(parents=True)
    adapter = integrations / "foo.py"
    adapter.write_text('ANSWER_ROOT = "docs/certification/answers"\n', encoding="utf-8")
    repository_tooling = package / "repository_tooling"
    repository_tooling.mkdir()
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", repository_tooling)

    violations = (
        contract.check_repository_understanding_qualification_boundary_contract()
    )

    assert any(
        item.path == adapter and "SECRET answer truth" in item.message
        for item in violations
    )


def test_ru_qualification_owner_cannot_import_hashmarks_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations" / "hashmarks"
    integrations.mkdir(parents=True)
    repository_tooling = package / "repository_tooling"
    repository_tooling.mkdir()
    owner = repository_tooling / "repository_understanding_policy.py"
    owner.write_text("from hashmarks.codemap import CodeMap\n", encoding="utf-8")
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", repository_tooling)

    violations = (
        contract.check_repository_understanding_qualification_boundary_contract()
    )

    assert any(
        item.path == owner and "must not import Hashmarks" in item.message
        for item in violations
    )


def test_grading_and_retrieval_imports_are_checked_in_both_directions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations/hashmarks"
    tooling = package / "repository_tooling"
    integrations.mkdir(parents=True)
    tooling.mkdir()
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(contract, "REPOSITORY_TOOLING_ROOT", tooling)
    grader = tooling / "repository_understanding_graph.py"
    grader.write_text(
        "from oh_goon.integrations.hashmarks_example import example\n"
        "def local(__import__):\n"
        "    return __import__('oh_goon.integrations.hashmarks')\n"
    )
    adapter = integrations / "adapter.py"
    adapter.write_text("from ...core import vocabulary\n")
    assert (
        contract.check_repository_understanding_qualification_boundary_contract() == []
    )

    grader.write_text("from ..integrations import hashmarks as evidence\n")
    adapter.write_text(
        "from ...repository_tooling import repository_understanding_graph as grade\n"
    )
    dynamic = tooling / "repository_understanding_policy.py"
    dynamic.write_text(
        "import importlib.util\n"
        "importlib.import_module('oh_goon.integrations.hashmarks')\n"
    )
    unresolved = tooling / "repository_understanding_material.py"
    unresolved.write_text("__import__('oh_goon.integrations.hashmarks')\n")
    retrieval = integrations / "retrieval.py"
    retrieval.write_text(
        "__import__('oh_goon.repository_tooling.repository_understanding_policy')\n"
    )
    issues = contract.check_repository_understanding_qualification_boundary_contract()
    assert {item.path for item in issues} == {
        adapter,
        grader,
        dynamic,
        unresolved,
        retrieval,
    }
    assert {item.path for item in issues if "unresolved" in item.message} == {
        unresolved,
        retrieval,
    }


def test_grader_paths_use_the_reserved_namespace_not_a_name_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "oh_goon"
    integrations = package / "integrations/hashmarks"
    integrations.mkdir(parents=True)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    monkeypatch.setattr(contract, "HASHMARKS_INTEGRATION_ROOT", integrations)
    monkeypatch.setattr(
        contract, "REPOSITORY_TOOLING_ROOT", package / "repository_tooling"
    )
    adapter = integrations / "adapter.py"
    adapter.write_text("PUBLIC = 'docs/certification/answers-guide.md'\n")
    assert (
        contract.check_repository_understanding_qualification_boundary_contract() == []
    )
    adapter.write_text(r"PRIVATE = r'docs\certification\answers\private-canary'" + "\n")
    (issue,) = contract.check_repository_understanding_qualification_boundary_contract()
    assert issue.path == adapter and "private-canary" not in issue.message


def test_architecture_boundary_does_not_revalidate_repository_understanding_source_ranges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stale_exam() -> None:
        raise ValueError("stale Repository Understanding source range")

    import oh_goon.repository_tooling.repository_understanding_material as material

    monkeypatch.setattr(material, "load_exam", stale_exam)
    assert (
        contract.check_repository_understanding_qualification_boundary_contract() == []
    )
