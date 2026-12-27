from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import tomllib
import types

import pytest

from oh_goon.repository_tooling.release.build_wheel import (
    _archive_catalogs,
    build_wheel,
    staged_template_catalogs,
)
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.engine.command import (
    CommandAuthorityTerminatedError,
    CommandCancelledError,
    CommandOutputLimitExceeded,
    CommandSupervisionTerminated,
    CommandTimeoutExpired,
    run_command,
)
from oh_goon.integrations.content_snapshot import SnapshotIdentity
from oh_goon.integrations.source_snapshot import snapshot_source_directory
from oh_goon.repository_tooling import source_layout
from oh_goon.repository_tooling.local_access_http import new_certification_access_token
from oh_goon.repository_tooling.release.accept_release import (
    _accept_installed_cli_runtime,
    _installed_runtime_environment,
)
from oh_goon.services.template_plan_drafts import (
    AGENT_REVIEW_EXAMPLE,
    agent_review_companion_files,
)

ROOT = Path(__file__).resolve().parents[2]


def test_native_wheel_selects_packaged_cleanup_resources() -> None:
    from hatchling.builders.wheel import WheelBuilder

    resources = tuple(Path(source_layout.__file__).parent.rglob("*.sh"))
    assert resources
    selected = {
        Path(item.path): item
        for item in WheelBuilder(str(ROOT / "backend")).recurse_included_files()
    }
    for resource in resources:
        item = selected[resource]
        assert (
            item.distribution_path
            == resource.relative_to(ROOT / "backend/src").as_posix()
        )


@pytest.mark.process
def test_native_backend_installation_materializes_loadable_console_scripts() -> None:
    """Native uv, Hatch and importlib retain entry-point installation authority."""
    directory = Path(tempfile.mkdtemp(prefix="oh-goon-native-console-proof-"))
    environment = directory / "venv"
    settled = True
    try:
        settled = False
        result = run_command(
            "uv",
            "sync",
            "--project",
            str(ROOT / "backend"),
            "--offline",
            "--frozen",
            "--no-dev",
            "--no-python-downloads",
            env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)},
            timeout=120,
            require_process_group_quiescence=True,
            parent_death_signal=sys.platform == "linux",
            max_capture_bytes_per_stream=64 * 1024,
            retain_output_tail=True,
        )
        settled = result.supervisor.final_process_group_quiescent
        assert settled and result.returncode == 0, (result.stdout, result.stderr)
        declaration = tomllib.loads((ROOT / "backend/pyproject.toml").read_text())
        scripts = declaration["project"]["scripts"]
        python = environment / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        settled = False
        result = run_command(
            str(python),
            "-I",
            "-c",
            """
from importlib.metadata import distribution
from pathlib import Path
import json, os, sys

expected = json.loads(sys.argv[1])
entries = [entry for entry in distribution('oh-goon').entry_points if entry.group == 'console_scripts']
assert len(entries) == len(expected)
assert {entry.name: entry.value for entry in entries} == expected
for entry in entries:
    wrapper = Path(sys.executable).parent / (entry.name + ('.exe' if os.name == 'nt' else ''))
    assert wrapper.is_file() and os.access(wrapper, os.X_OK), entry.name
    assert callable(entry.load()), entry.name
if os.name == 'posix':
    from tempfile import TemporaryDirectory
    from oh_goon.repository_tooling.source_layout import (
        clean_source_transport_artifacts, SourceTransportArtifactCleanupError,
    )
    with TemporaryDirectory(prefix='installed-cleanup-') as selected:
        root = Path(selected)
        (root / 'source.py').write_bytes(b'authored')
        sidecar = root / 'source.py:Zone.Identifier'
        sidecar.write_bytes(b'opaque metadata')
        assert not (root / 'scripts').exists()
        assert clean_source_transport_artifacts(root) == (Path(sidecar.name),)
        assert not sidecar.exists() and (root / 'source.py').read_bytes() == b'authored'
        valid = root / 'first.patch'
        valid.write_bytes(b'transport')
        orphan = root / 'missing.py:Zone.Identifier'
        orphan.write_bytes(b'metadata')
        try:
            clean_source_transport_artifacts(root)
        except SourceTransportArtifactCleanupError:
            pass
        else:
            raise AssertionError('installed cleanup accepted orphaned metadata')
        assert valid.exists() and orphan.exists()
print(json.dumps(sorted(entry.name for entry in entries)))
""",
            json.dumps(scripts),
            timeout=120,
            require_process_group_quiescence=True,
            parent_death_signal=sys.platform == "linux",
            max_capture_bytes_per_stream=64 * 1024,
            retain_output_tail=True,
        )
        settled = result.supervisor.final_process_group_quiescent
        assert settled and result.returncode == 0, (result.stdout, result.stderr)
        assert json.loads(result.stdout) == sorted(scripts)
    except (
        CommandAuthorityTerminatedError,
        CommandCancelledError,
        CommandOutputLimitExceeded,
        CommandSupervisionTerminated,
        CommandTimeoutExpired,
    ) as error:
        settled = error.supervisor.final_process_group_quiescent
        raise
    finally:
        if settled:
            shutil.rmtree(directory)
        else:
            print(
                f"Native console proof retained: process cleanup unverified: {directory}",
                file=sys.stderr,
            )


def _hatch_build_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    interface = types.ModuleType("hatchling.builders.hooks.plugin.interface")
    setattr(interface, "BuildHookInterface", type("BuildHookInterface", (), {}))
    for name in (
        "hatchling",
        "hatchling.builders",
        "hatchling.builders.hooks",
        "hatchling.builders.hooks.plugin",
    ):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(
        sys.modules, "hatchling.builders.hooks.plugin.interface", interface
    )

    path = ROOT / "backend/hatch_build.py"
    spec = importlib.util.spec_from_file_location("_oh_goon_test_hatch_build", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_editable_backend_materialization_has_no_release_static_source_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pyproject = tomllib.loads(
        (ROOT / "backend/pyproject.toml").read_text(encoding="utf-8")
    )
    forced = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"].get(
        "force-include", {}
    )
    assert "../generated/release/static" not in forced

    backend = tmp_path / "backend"
    backend.mkdir()
    module = _hatch_build_module(monkeypatch)
    assert (
        module.release_static_inclusion(project_root=backend, version="editable") == {}
    )
    assert module.release_catalog_inclusion(version="editable") == {}
    assert not (tmp_path / "generated/release/static").exists()


def test_standard_release_wheel_requires_built_ui_at_release_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    module = _hatch_build_module(monkeypatch)

    with pytest.raises(RuntimeError, match="standard release wheel requires"):
        module.release_static_inclusion(project_root=backend, version="standard")

    static = tmp_path / "generated/release/static"
    static.mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    assert module.release_static_inclusion(
        project_root=backend, version="standard"
    ) == {str(static): "oh_goon/static"}


def _python_goon_release_source(root: Path) -> Path:
    package = root / "templates/goons/ml/train"
    package.mkdir(parents=True)
    (root / "templates/plans").mkdir()
    (package / "goon.yml").write_text(
        "runtime: python\nsteps:\n- run: train\n  artifacts:\n"
        "  - path: assets/result.json\n    retention: evidence\n",
        encoding="utf-8",
    )
    for relative in (
        "README.md",
        "pyproject.toml",
        "uv.lock",
        "src/train.py",
        "tests/test_train.py",
        "assets/input.json",
        "assets/result.json",
        "goon.lock",
        ".venv/bin/python",
        ".pytest_cache/nodeids",
        "__pycache__/train.pyc",
        "src/train.egg-info/PKG-INFO",
        "train-0.1.dist-info/METADATA",
        ".eggs/dependency.egg/EGG-INFO/PKG-INFO",
        "build/recipe.txt",
        "dist/fixture.json",
    ):
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("source\n", encoding="utf-8")
    snapshot_source_directory(
        ROOT / "templates/goons/general/catalog-render",
        root / "templates/goons/general/catalog-render",
        label="shared renderer fixture source",
    )
    return package


def test_shared_renderer_delivery_uses_only_admitted_catalog_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _python_goon_release_source(tmp_path)
    formatter = (
        tmp_path / "templates/goons/general/catalog-render/src/oh_goon_catalog_renderer"
    )
    expected = (formatter / "__init__.py").read_bytes()
    module = _hatch_build_module(monkeypatch)
    with staged_template_catalogs(tmp_path) as stage:
        archive, digest = _archive_catalogs(stage)
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE", str(archive))
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE_SHA256", digest)
        shutil.rmtree(formatter)
        inclusion = module.release_catalog_inclusion(version="standard")
        delivered = next(
            Path(path)
            for path, target in inclusion.items()
            if target == "oh_goon_catalog_renderer"
        )
        assert (delivered / "__init__.py").read_bytes() == expected
        goons = next(
            Path(path)
            for path, target in inclusion.items()
            if target == "oh_goon/templates/goons"
        )
        assert (
            delivered == goons / "general/catalog-render/src/oh_goon_catalog_renderer"
        )


def test_missing_shared_renderer_refuses_before_catalog_materialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _python_goon_release_source(tmp_path)
    module = _hatch_build_module(monkeypatch)
    with staged_template_catalogs(tmp_path) as stage:
        (
            stage
            / "goons/general/catalog-render/src/oh_goon_catalog_renderer/__init__.py"
        ).unlink()
        archive, digest = _archive_catalogs(stage)
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE", str(archive))
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE_SHA256", digest)
        with pytest.raises(RuntimeError, match="requires the shared catalog renderer"):
            module.release_catalog_inclusion(version="standard")
        assert not (archive.parent / "hatch-catalogs").exists()


def test_release_catalog_capture_preserves_authored_output_siblings_and_scopes_scratch(
    tmp_path: Path,
) -> None:
    package = _python_goon_release_source(tmp_path)
    with staged_template_catalogs(tmp_path) as stage:
        staged = stage / "goons/ml/train"
        assert (staged / "assets/input.json").read_text() == "source\n"
        assert (staged / "src/train.py").is_file()
        assert (staged / "tests/test_train.py").is_file()
        assert (staged / "build/recipe.txt").read_text() == "source\n"
        assert (staged / "dist/fixture.json").read_text() == "source\n"
        for relative in (
            "assets/result.json",
            "goon.lock",
            ".venv",
            ".pytest_cache",
            "__pycache__",
            "src/train.egg-info",
            "train-0.1.dist-info",
            ".eggs",
        ):
            assert not (staged / relative).exists()
        assert (package / "assets/result.json").exists()
        assert (package / "src/train.egg-info/PKG-INFO").exists()
    assert not stage.exists()


def test_release_catalog_capture_preserves_crlf_yaml_source_identity(
    tmp_path: Path,
) -> None:
    package = _python_goon_release_source(tmp_path)
    source = package / "goon.yml"
    expected = source.read_bytes().replace(b"\n", b"\r\n")
    source.write_bytes(expected)

    with staged_template_catalogs(tmp_path) as stage:
        assert (stage / "goons/ml/train/goon.yml").read_bytes() == expected


def test_release_captures_exact_agent_companions_and_refuses_symlink_resources(
    tmp_path: Path,
) -> None:
    _python_goon_release_source(tmp_path)
    package = tmp_path / "templates/goons/agents/agentic-review-repair-loop"
    shutil.copytree(ROOT / "templates/goons/agents/agentic-review-repair-loop", package)
    files = agent_review_companion_files(ROOT)
    for relative, content in files.items():
        path = tmp_path / "examples" / AGENT_REVIEW_EXAMPLE / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    with staged_template_catalogs(tmp_path) as stage:
        for relative, content in files.items():
            assert (
                stage / "examples" / AGENT_REVIEW_EXAMPLE / relative
            ).read_bytes() == content.encode("utf-8")
    skill = tmp_path / "examples" / AGENT_REVIEW_EXAMPLE / "skills/repair/SKILL.md"
    skill.unlink()
    private = tmp_path / "private.md"
    private.write_text("private source\n")
    skill.symlink_to(private)
    with pytest.raises(FleetPlanInvalid, match="symlink"):
        with staged_template_catalogs(tmp_path):
            pytest.fail(
                "linked authoring resources must refuse before native packaging"
            )
    assert private.read_text() == "private source\n"


def test_standard_wheel_rejects_missing_or_changed_catalog_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _hatch_build_module(monkeypatch)
    monkeypatch.delenv("OH_GOON_RELEASE_CATALOG_ARCHIVE", raising=False)
    monkeypatch.delenv("OH_GOON_RELEASE_CATALOG_ARCHIVE_SHA256", raising=False)
    with pytest.raises(RuntimeError, match="requires admitted template catalog source"):
        module.release_catalog_inclusion(version="standard")
    _python_goon_release_source(tmp_path)
    with staged_template_catalogs(tmp_path) as stage:
        archive, digest = _archive_catalogs(stage)
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE", str(archive))
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE_SHA256", digest)
        with archive.open("ab") as stream:
            stream.write(b"changed delivery")
        with pytest.raises(RuntimeError, match="differs from admitted source"):
            module.release_catalog_inclusion(version="standard")
        assert not (archive.parent / "hatch-catalogs").exists()


def test_release_catalog_refuses_yaml_that_changed_after_compilation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.repository_tooling.release import build_wheel as module

    package = _python_goon_release_source(tmp_path)

    def snapshot(
        source: Path, destination: Path, *, label: str, exclude_paths: tuple[str, ...]
    ) -> SnapshotIdentity:
        if source.name == "goons":
            path = package / "goon.yml"
            path.write_text(path.read_text().replace("run: train", "run: changed"))
        return snapshot_source_directory(
            source, destination, label=label, exclude_paths=exclude_paths
        )

    monkeypatch.setattr(module, "snapshot_source_directory", snapshot)
    with pytest.raises(
        FleetPlanInvalid, match="changed while release catalog source was captured"
    ):
        with staged_template_catalogs(tmp_path):
            pytest.fail("changed source must not reach the native wheel builder")


def test_standard_wheel_refuses_catalog_source_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _python_goon_release_source(tmp_path)
    (package / "assets/link.json").symlink_to("input.json")
    module = _hatch_build_module(monkeypatch)
    with staged_template_catalogs(tmp_path) as stage:
        archive, digest = _archive_catalogs(stage)
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE", str(archive))
        monkeypatch.setenv("OH_GOON_RELEASE_CATALOG_ARCHIVE_SHA256", digest)
        with pytest.raises(RuntimeError, match="non-regular source"):
            module.release_catalog_inclusion(version="standard")


@pytest.mark.parametrize("relative", ("README.md:Zone.Identifier", "copied.patch"))
def test_release_catalog_refuses_transport_contamination_without_deleting_source(
    tmp_path: Path, relative: str
) -> None:
    package = _python_goon_release_source(tmp_path)
    with staged_template_catalogs(tmp_path) as stage:
        assert (stage / "goons/ml/train/goon.yml").is_file()
    contamination = package / relative
    contamination.write_text("transport\n", encoding="utf-8")

    with pytest.raises(FleetPlanInvalid, match="transport-clean explicitly"):
        with staged_template_catalogs(tmp_path):
            pytest.fail("contaminated source must not reach native packaging")

    assert contamination.read_text(encoding="utf-8") == "transport\n"


@pytest.mark.process
def test_native_wheel_includes_captured_python_project_without_generated_outputs(
    tmp_path: Path,
) -> None:
    package = _python_goon_release_source(tmp_path)
    backend = tmp_path / "backend"
    source = backend / "src/oh_goon"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("def main(): return 0\n", encoding="utf-8")
    (backend / "pyproject.toml").write_text(
        '[project]\nname="oh-goon"\nversion="1.0.0"\nrequires-python=">=3.12"\n'
        '[project.scripts]\noh-goon="oh_goon:main"\n'
        '[build-system]\nrequires=["hatchling>=1.32.0"]\nbuild-backend="hatchling.build"\n'
        '[tool.hatch.build.targets.wheel]\npackages=["src/oh_goon"]\n'
        '[tool.hatch.build.targets.wheel.hooks.custom]\npath="hatch_build.py"\n',
        encoding="utf-8",
    )
    shutil.copyfile(ROOT / "backend/hatch_build.py", backend / "hatch_build.py")
    static = tmp_path / "generated/release/static"
    static.mkdir(parents=True)
    (static / "index.html").write_text("UI\n", encoding="utf-8")
    (tmp_path / "VERSION").write_text("1.0.0\n", encoding="utf-8")

    assert build_wheel(tmp_path, offline=True) == 0

    import zipfile

    wheel = next((tmp_path / "generated/release/dist").glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        prefix = "oh_goon/templates/goons/ml/train/"
        assert archive.read(prefix + "assets/input.json") == b"source\n"
        assert prefix + "src/train.py" in names
        assert prefix + "tests/test_train.py" in names
        assert prefix + "uv.lock" in names
        shared = "oh_goon/templates/goons/general/catalog-render/src/oh_goon_catalog_renderer/"
        assert archive.read("oh_goon_catalog_renderer/__init__.py") == archive.read(
            shared + "__init__.py"
        )
        assert archive.read("oh_goon_catalog_renderer/cli.py") == archive.read(
            shared + "cli.py"
        )
        assert archive.read(prefix + "build/recipe.txt") == b"source\n"
        assert archive.read(prefix + "dist/fixture.json") == b"source\n"
        assert prefix + "assets/result.json" not in names
        assert prefix + "goon.lock" not in names
        assert not any("/.venv/" in name or "/__pycache__/" in name for name in names)
        assert not any(
            ".egg-info/" in name or ".dist-info/" in name or "/.eggs/" in name
            for name in names
            if name.startswith(prefix)
        )
    assert (package / "assets/result.json").exists()


@pytest.mark.process
def test_installed_wheel_initializes_complete_agent_workflow_without_checkout_resources(
    tmp_path: Path,
) -> None:
    """One dummy-UI package fixture; canonical release qualification is separate."""
    root = tmp_path / "source"
    backend = root / "backend"
    backend.mkdir(parents=True)
    shutil.copytree(
        ROOT / "backend/src",
        backend / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in ("pyproject.toml", "hatch_build.py"):
        shutil.copyfile(ROOT / "backend" / name, backend / name)
    shutil.copyfile(ROOT / "VERSION", root / "VERSION")
    snapshot_source_directory(
        ROOT / "templates", root / "templates", label="release fixture"
    )
    for relative, content in agent_review_companion_files(ROOT).items():
        destination = root / "examples" / AGENT_REVIEW_EXAMPLE / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content.encode("utf-8"))
    static = root / "generated/release/static"
    static.mkdir(parents=True)
    (static / "index.html").write_text("UI\n")
    assert build_wheel(root, offline=True) == 0
    wheel = next((root / "generated/release/dist").glob("*.whl"))

    environment = tmp_path / "installed"
    native_environment = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)}
    prepared = subprocess.run(
        [
            "uv",
            "sync",
            "--locked",
            "--offline",
            "--no-default-groups",
            "--no-install-project",
            "--project",
            str(ROOT / "backend"),
            "--python",
            sys.executable,
        ],
        env=native_environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert prepared.returncode == 0, prepared.stderr
    installed = subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            str(environment / "bin/python"),
            str(wheel),
        ],
        env=native_environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert installed.returncode == 0, installed.stderr
    repository = tmp_path / "target"
    (repository / ".git").mkdir(parents=True)
    league = tmp_path / "league.yml"
    import yaml

    league.write_text(yaml.safe_dump({"version": 1, "folders": [str(repository)]}))
    native_environment["OH_GOON_LEAGUE_FILE"] = str(league)
    database = tmp_path / "operational.sqlite"
    native_environment["OH_GOON_DB"] = str(database)
    native_environment.pop("PYTHONPATH", None)
    shutil.rmtree(root)
    assert not root.exists()
    formatter = subprocess.run(
        [
            str(environment / "bin/python"),
            "-c",
            "from oh_goon_catalog_renderer import CatalogCandidate, render_catalog; "
            "value=CatalogCandidate.from_mapping({'name':'demo','description':'Synthetic',"
            "'owner':'group:default/demo','type':'service','lifecycle':'experimental',"
            "'languages':['python']}); print(render_catalog(value))",
        ],
        cwd=tmp_path,
        env=native_environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert formatter.returncode == 0, formatter.stderr
    assert 'owner: "group:default/demo"' in formatter.stdout
    output = tmp_path / "workflow"
    result = subprocess.run(
        [
            str(environment / "bin/oh-goon"),
            "init",
            "--template",
            "agents/agentic-review-repair-loop",
            "--draft",
            "--kind",
            "plan",
            "--output",
            str(output),
            "--repository",
            str(repository),
            "--no-input",
            "--json",
        ],
        cwd=tmp_path,
        env=native_environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    initialized = json.loads(result.stdout)
    assert initialized["status"] == "not_ready"
    assert {
        "inputs.repo",
        "inputs.regression_command",
        "inputs.verification_command",
        "repair.write_roots",
    } <= set(initialized["required_fields"])
    assert not (output / "goon.lock").exists()
    assert not database.exists()
    for relative in (
        ".goonskills.yml",
        "skills/adjudicate/SKILL.md",
        "skills/repair/SKILL.md",
    ):
        assert (output / relative).read_bytes() == (
            ROOT / "examples" / AGENT_REVIEW_EXAMPLE / relative
        ).read_bytes()
    selected = yaml.safe_load((output / "run.yml").read_text())
    assert (output / selected["target"]["repository"]).resolve() == repository
    assert "repo" not in selected.get("inputs", {})
    assert selected["agent"]["repository_root"] == str(repository.parent)
    assert "agent.model_profile" not in initialized["required_fields"]
    assert selected["agent"]["implementation"] == "opencode"
    assert selected["agent"]["profile"] == "isolated-managed"
    assert "model_profile" not in selected["agent"]
    assert "write_roots" not in selected["repair"]
    selected.setdefault("inputs", {}).update(
        repo="local:target",
        regression_command="scripts/regression",
        verification_command="scripts/verify",
    )
    selected["repair"]["write_roots"] = ["src"]
    (output / "run.yml").write_text(yaml.safe_dump(selected, sort_keys=False))
    inspected = subprocess.run(
        [
            str(environment / "bin/oh-goon"),
            "workflow",
            "inspect",
            str(output / "run.yml"),
            "--json",
        ],
        cwd=tmp_path,
        env=native_environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert inspected.returncode == 0, inspected.stderr + inspected.stdout
    report = json.loads(inspected.stdout)
    assert report["proof"]["provider"] == "configuration-not-inspected;not-connected"
    assert report["proof"]["admission"] == report["proof"]["execution"] == "not-started"
    assert not database.exists()
    assert not (output / "goon.lock").exists()

    cli_root = tmp_path / "installed-cli-no-node"
    cli_root.mkdir()
    cli_environment = _installed_runtime_environment(
        cli_root / "state", access_token=new_certification_access_token()
    )
    acceptance = _accept_installed_cli_runtime(
        environment / "bin/oh-goon",
        cli_root,
        cli_environment,
        expected_version=(ROOT / "VERSION").read_text(encoding="utf-8").strip(),
    )
    assert acceptance.issues == ()
    assert acceptance.provenance_verified
    assert acceptance.state_free_actions
    assert acceptance.run_id and acceptance.missing_uv_run_id
    assert acceptance.run_id != acceptance.missing_uv_run_id
    assert acceptance.fresh_readback_verified and acceptance.database_identity_preserved
    assert acceptance.receiving_path
    assert {"git", "uv"}.issubset(name for name, _version in acceptance.native_versions)
    assert all(version for _name, version in acceptance.native_versions)
    assert {"node", "npm", "npx"}.issubset(acceptance.absent_tools)
    print(
        "INSTALLED_PACKAGE_CLI_NO_NODE="
        + json.dumps(
            {
                "scope": "dummy-UI package boundary; canonical release qualification is separate",
                "absent_tools": acceptance.absent_tools,
                "native_versions": dict(acceptance.native_versions),
                "run_id": acceptance.run_id,
                "missing_uv_run_id": acceptance.missing_uv_run_id,
                "state_free_actions": acceptance.state_free_actions,
                "receiving_path": acceptance.receiving_path,
                "fresh_readback_verified": acceptance.fresh_readback_verified,
                "database_identity_preserved": acceptance.database_identity_preserved,
                "provenance_verified": acceptance.provenance_verified,
            },
            sort_keys=True,
        )
    )


def test_release_staging_is_owned_by_release_script_not_make_bootstrap_target() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    release_script = (ROOT / "scripts/release/build_release.sh").read_text(
        encoding="utf-8"
    )
    assert "\nrelease-static-dir:" not in makefile
    assert "build-release: release-static-dir" not in makefile
    assert "release-accept: release-static-dir" not in makefile
    assert (
        'mkdir -p "$ROOT/generated/release/static" "$ROOT/generated/release/dist"'
        in release_script
    )
    assert "cp -a frontend/dist/. generated/release/static/" in release_script
    assert "trap cleanup_failed_release EXIT" in release_script
    assert "clear_release_outputs" in release_script


def test_source_bootstrap_layers_do_not_compensate_for_release_static_contract() -> (
    None
):
    surfaces = {
        "Makefile": ROOT / "Makefile",
        "source normalization": ROOT
        / "backend/src/oh_goon/repository_tooling/source_normalization.py",
        "source ZIP": ROOT
        / "backend/src/oh_goon/repository_tooling/release/package_slim.py",
        "package config": ROOT / "backend/pyproject.toml",
    }
    for label, path in surfaces.items():
        text = path.read_text(encoding="utf-8")
        assert "generated/release/static" not in text, label

    hook = (ROOT / "backend/hatch_build.py").read_text(encoding="utf-8")
    release = (ROOT / "scripts/release/build_release.sh").read_text(encoding="utf-8")
    assert "generated/release/static" in hook
    assert 'version != "standard"' in hook
    assert "generated/release/static" in release


@pytest.mark.parametrize("previous_ui", (None, "stale UI\n"))
@pytest.mark.parametrize("frontend_exit", (0, 7))
@pytest.mark.parametrize("action", (None, "assemble"))
def test_release_build_owns_fresh_ui_and_cleans_failed_outputs(
    tmp_path: Path, previous_ui: str | None, frontend_exit: int, action: str | None
) -> None:
    script = tmp_path / "scripts/release/build_release.sh"
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/release/build_release.sh", script)
    if previous_ui is not None:
        frontend = tmp_path / "frontend/dist"
        frontend.mkdir(parents=True)
        (frontend / "index.html").write_text(previous_ui, encoding="utf-8")
    for directory in ("static", "dist"):
        output = tmp_path / "generated/release" / directory
        output.mkdir(parents=True)
        (output / "old-output").write_text("old release", encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    backend_bin = tmp_path / "backend/.venv/bin"
    backend_bin.mkdir(parents=True)
    commands = tmp_path / "commands"
    for path, body in {
        tools / "make": (
            '#!/bin/sh\nprintf "make:%s\\n" "$1" >> "$RELEASE_COMMANDS"\n'
            'if [ "$1" = frontend-build ]; then\n'
            '  [ "$RELEASE_FRONTEND_EXIT" = 0 ] || exit "$RELEASE_FRONTEND_EXIT"\n'
            "  mkdir -p frontend/dist\n"
            '  printf "fresh UI\\n" > frontend/dist/index.html\n'
            "fi\n"
        ),
        tools / "uv": (
            '#!/bin/sh\nprintf "uv:%s\\n" "$1" >> "$RELEASE_COMMANDS"\n'
            'if [ "$1" = run ]; then\n'
            '  printf "uv:build\\n" >> "$RELEASE_COMMANDS"\n'
            "  cp generated/release/static/index.html "
            "generated/release/dist/wheel-ui-proof\n"
            "fi\n"
        ),
        backend_bin / "oh-goon-release-version": "#!/bin/sh\nexit 0\n",
    }.items():
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    result = subprocess.run(
        ("bash", str(script), *((action,) if action is not None else ())),
        env={
            **os.environ,
            "PATH": str(tools) + os.pathsep + os.defpath,
            "RELEASE_COMMANDS": str(commands),
            "RELEASE_FRONTEND_EXIT": str(frontend_exit),
        },
        check=False,
        capture_output=True,
        text=True,
    )
    observed = commands.read_text(encoding="utf-8").splitlines()
    assert observed.count("make:frontend-build") == 1
    assert observed.count("make:release-locks-check") == 1
    assert observed.index("make:release-locks-check") < observed.index("uv:sync")
    if action == "assemble":
        assert "make:generate" not in observed
        assert "make:release-check" not in observed
    else:
        assert (
            observed.count("make:generate") == observed.count("make:release-check") == 1
        )
        assert observed.index("make:generate") < observed.index("make:release-check")
    assert result.returncode == frontend_exit, result.stdout + result.stderr
    release = tmp_path / "generated/release"
    if frontend_exit:
        assert "uv:build" not in observed
        assert not (release / "static").exists()
        assert not (release / "dist").exists()
    else:
        assert (release / "static/index.html").read_text() == "fresh UI\n"
        assert (release / "dist/wheel-ui-proof").read_text() == "fresh UI\n"
        if action != "assemble":
            assert observed.index("make:release-check") < observed.index(
                "make:frontend-build"
            )
        assert observed.index("make:frontend-build") < observed.index("uv:build")


@pytest.mark.parametrize("arguments", (("unknown",), ("assemble", "unexpected")))
def test_unknown_release_action_rejects_before_cleanup_or_native_work(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    script = tmp_path / "scripts/release/build_release.sh"
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/release/build_release.sh", script)
    stale = tmp_path / "generated/release/dist/previous-wheel.whl"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"retained previous artifact")
    result = subprocess.run(
        ("bash", str(script), *arguments),
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": os.defpath},
    )
    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert stale.read_bytes() == b"retained previous artifact"
    assert not (tmp_path / "backend/.venv").exists()
