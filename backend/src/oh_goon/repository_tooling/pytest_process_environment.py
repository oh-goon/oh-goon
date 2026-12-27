from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[4]

# Native process/configuration selectors already owned by the OS, pytest and
# the existing local-state/native-tool owners. Resource budgets are not inputs.
_NATIVE_CONTEXT_ENVIRONMENT = (
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "PATH",
    "TMPDIR",
    "TEMP",
    "TMP",
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
    "PYTEST_DEBUG_TEMPROOT",
    "OH_GOON_NATIVE_QUALIFICATION_PROFILE",
    "OH_GOON_REQUIRE_NATIVE_ISOLATION",
    "OH_GOON_REQUIRE_NATIVE_RUN_RESOURCES",
)
_NATIVE_PYTHON_IMPORT_ENVIRONMENT = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "PYTHONNOUSERSITE",
    "PYTHONSAFEPATH",
)
_TEST_REPORT_ENVIRONMENT = frozenset(
    {
        "OH_GOON_PYTEST_REPORT_PATH",
        "OH_GOON_PYTHON_PROJECT_REPORT_DIRECTORY",
        "OH_GOON_VITEST_JSON_REPORT",
        "OH_GOON_NATIVE_QUALIFICATION_REPORT_PATH",
    }
)


def without_test_report_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """Report destinations belong to the controller, not nested test/tool invocations."""
    return {
        name: value for name, value in environment.items() if name not in _TEST_REPORT_ENVIRONMENT
    }


def isolated_pytest_environment(
    base: Mapping[str, str] | None = None, *, qualified: bool = False
) -> dict[str, str]:
    """Preserve qualified native plugins; isolate ambient plugins in default batches."""

    env = without_test_report_environment(os.environ if base is None else base)
    if not qualified:
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return env


@dataclass(frozen=True, slots=True)
class PytestInvocation:
    cwd: Path
    source_root: Path
    config_file: Path
    pytest_args: tuple[str, ...]
    command_prefix: tuple[str, ...]
    environment: Mapping[str, str]
    qualified: bool
    config_identity: str
    resume_environment: tuple[str, ...] = ()

    def correctness_context(self) -> str:
        def source_location(path: Path) -> str:
            if path.is_relative_to(self.source_root):
                return path.relative_to(self.source_root).as_posix()
            return path.as_posix()

        payload = {
            "cwd": source_location(self.cwd),
            "config_file": source_location(self.config_file),
            "config_identity": self.config_identity,
            "pytest_args": self.pytest_args,
            "qualified": self.qualified,
            "native_environment": {
                name: self.environment.get(name)
                for name in sorted(set(_NATIVE_CONTEXT_ENVIRONMENT) | set(self.resume_environment))
            },
            # The qualified owner selects native -I, which ignores these Python
            # startup inputs. Explicit --resume-env still binds retained values
            # when a test declares them as data rather than interpreter inputs.
            "python_import_environment": {
                name: self.environment.get(name) for name in _NATIVE_PYTHON_IMPORT_ENVIRONMENT
            }
            if not self.qualified
            else {},
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return "native-pytest-invocation:" + hashlib.sha256(encoded).hexdigest()


def resolve_pytest_invocation(
    *,
    qualified: bool = False,
    pytest_config: Path = Path("backend/pyproject.toml"),
    pytest_args: tuple[str, ...] = (),
    resume_environment: tuple[str, ...] = (),
    source_root: Path | None = None,
) -> PytestInvocation:
    if any(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None for name in resume_environment):
        raise ValueError("resume-env requires an environment variable name")
    cwd = Path.cwd().resolve()
    selected_source = ROOT if source_root is None else source_root.resolve(strict=True)
    # Relative config paths resolve against the caller's CWD when
    # present there (the batch CLI passes backend-relative configs),
    # else against the source root (library callers use the default
    # backend/pyproject.toml from any CWD).
    if pytest_config.is_absolute():
        config = pytest_config.resolve()
    elif (cwd / pytest_config).is_file():
        config = (cwd / pytest_config).resolve()
    else:
        config = (selected_source / pytest_config).resolve()
    if source_root is not None and (
        not selected_source.is_dir()
        or not cwd.is_relative_to(selected_source)
        or not config.is_relative_to(selected_source)
    ):
        raise ValueError("Native pytest invocation must remain within its selected source root")
    from oh_goon.core.file_digest import sha256_file

    try:
        config_identity = sha256_file(config)
    except OSError:
        config_identity = "missing"
    prefix: tuple[str, ...]
    if qualified:
        from oh_goon.repository_tooling.qualification_exec import (
            _clean_environment,
            _require_bound_interpreter,
        )

        interpreter = str(_require_bound_interpreter())
        base = _clean_environment()
        prefix = (interpreter, "-I", "-m", "pytest")
    else:
        base = dict(os.environ)
        prefix = (sys.executable, "-m", "pytest")
    return PytestInvocation(
        cwd,
        selected_source,
        config,
        pytest_args,
        prefix,
        MappingProxyType(isolated_pytest_environment(base, qualified=qualified)),
        qualified,
        config_identity,
        tuple(sorted(set(resume_environment))),
    )
