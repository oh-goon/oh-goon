from __future__ import annotations

import pytest

from oh_goon.core.source_tree_policy import (
    canonical_repository_relative_path,
    is_grader_private_source_path,
    is_package_manager_materialization_path,
    is_transient_source_path,
)


@pytest.mark.parametrize(
    ("path", "private"),
    (
        ("docs/certification/answers", True),
        ("docs/certification/answers/fixture.json", True),
        ("nested/docs/certification/answers/fixture.json", True),
        ("local:team/docs/certification/answers", True),
        ("/workspace/docs/certification/answers/selected", True),
        ("docs/certification/public/../answers/fixture.json", True),
        (r"docs\certification\answers\fixture.json", True),
        ("docs/certification/answers-example/fixture.json", False),
        ("docs/certification/questions/fixture.json", False),
        ("src/answers.py", False),
    ),
)
def test_grader_privacy_is_a_reserved_namespace_independent_of_source_identity(
    path: str, private: bool
) -> None:
    assert is_grader_private_source_path(path) is private
    if path == "docs/certification/answers/fixture.json":
        assert not is_transient_source_path(path)


def test_canonical_repository_relative_path_binds_working_directory_lexically() -> None:
    assert (
        canonical_repository_relative_path(
            ".venv/bin/tool",
            working_directory="backend",
        ).as_posix()
        == "backend/.venv/bin/tool"
    )
    assert (
        canonical_repository_relative_path(
            "../frontend/node_modules/.bin/tool",
            working_directory="backend",
        ).as_posix()
        == "frontend/node_modules/.bin/tool"
    )
    assert (
        canonical_repository_relative_path(
            "backend/./.venv/bin/tool",
        ).as_posix()
        == "backend/.venv/bin/tool"
    )


def test_canonical_repository_relative_path_rejects_repository_escape() -> None:
    with pytest.raises(ValueError, match="escapes repository"):
        canonical_repository_relative_path("../../outside", working_directory="backend")


def test_package_manager_materialization_policy_is_location_independent() -> None:
    assert is_package_manager_materialization_path("backend/.venv/bin/tool")
    assert is_package_manager_materialization_path("tools/.venv/bin/tool")
    assert is_package_manager_materialization_path("frontend/node_modules/.bin/tool")
    assert is_package_manager_materialization_path("packages/web/node_modules/.bin/tool")
    assert not is_package_manager_materialization_path("backend/scripts/tool")


@pytest.mark.parametrize(
    "name", ["coverage", "playwright-report", "playwright-runtime-report", "test-results"]
)
def test_frontend_reports_are_transient_only_at_owned_output_roots(name: str) -> None:
    assert is_transient_source_path(f"frontend/{name}/result.txt")
    assert not is_transient_source_path(f"docs/{name}/analysis.md")
    assert not is_transient_source_path(f"frontend/src/{name}/fixture.ts")


def test_local_repository_catalog_is_not_a_global_execution_exclusion() -> None:
    assert not is_transient_source_path("repositories/local/README.md")


def test_top_level_dist_is_build_output_but_nested_dist_is_source() -> None:
    # The lexical policy keeps authored `dist/` fixtures as source; the
    # capture walk must preserve the same source scope.
    assert not is_transient_source_path("dist/fixture.whl")
    assert not is_transient_source_path("packages/dist/index.ts")
    assert not is_transient_source_path("docs/dist/overview.md")


@pytest.mark.parametrize(
    ("path", "excluded", "expected"),
    (
        ("custom/output", ("custom/output",), True),
        ("custom/output/artifact.json", ("custom/output",), True),
        ("custom/output-copy/artifact.json", ("custom/output",), False),
        ("docs/custom/output/artifact.json", ("custom/output",), False),
        ("custom/output/artifact.json", ("custom//output/",), True),
        ("custom/output/artifact.json", (".",), True),
        (".", (".",), True),
        (".", (), False),
    ),
)
def test_explicit_source_exclusions_use_exact_lexical_ancestry(
    path: str, excluded: tuple[str, ...], expected: bool
) -> None:
    assert is_transient_source_path(path, exclude_paths=excluded) is expected


@pytest.mark.parametrize(
    "path",
    (
        "src/project.egg-info/PKG-INFO",
        "project.egg-info",
        "project-0.1.dist-info/METADATA",
        "nested/.eggs/dependency.egg/EGG-INFO/PKG-INFO",
    ),
)
def test_generated_python_distribution_metadata_is_transient(path: str) -> None:
    assert is_transient_source_path(path)


@pytest.mark.parametrize(
    "path", ("build/recipe.txt", "dist/fixture.whl", "src/project/dist/schema.json")
)
def test_python_build_directory_names_do_not_exclude_authored_resources(path: str) -> None:
    assert not is_transient_source_path(path)


@pytest.mark.parametrize(
    "path",
    (
        ".ruff-venv/bin/python",
        ".ruff-venv/lib/python3.14/site-packages/pkg.py",
        "tools/.venv/bin/python",
        "packages/api/.mypy-venv/bin/python",
    ),
)
def test_named_python_environments_are_transient(path: str) -> None:
    """Generated `*.venv` environments (e.g. a lint venv) are never source.

    Their interpreter symlinks must not fail authorized-tree capture for a
    repository that keeps a generated environment inside its tree.
    """
    assert is_transient_source_path(path)


def test_venv_suffix_only_matches_environment_directories() -> None:
    assert not is_transient_source_path("docs/venv-guide.md")
    assert not is_transient_source_path("src/venv.py")
    assert not is_transient_source_path("src/my.venv-notes.md")
