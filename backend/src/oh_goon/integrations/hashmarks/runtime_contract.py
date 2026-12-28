from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from oh_goon.core.models.game_tape import GameTapeProducerImplementationProvenance


class HashmarksRuntimeContractError(ValueError):
    """The loaded Hashmarks runtime does not match admitted producer evidence."""


def _selected_hashmarks(project: Path | None) -> tuple[str | None, str]:
    """Use uv's locked selection for a source install and wheel metadata otherwise."""
    if project is None:
        requirements = importlib.metadata.requires("oh-goon") or ()
        (url,) = (
            spec.partition("@")[2].strip()
            for spec in requirements
            if spec.partition("@")[0].strip().lower() == "hashmarks[syntax]"
        )
        return None, url

    from oh_goon.integrations.native_uv_lock import selected_locked_wheel

    try:
        return selected_locked_wheel(project, "hashmarks")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise HashmarksRuntimeContractError(
            "Cannot verify Hashmarks against backend/pyproject.toml and uv.lock. "
            "Check the selected uv installation and run make backend-lock-check."
        ) from exc


def require_hashmarks_environment(*, expected_implementation_identity: str | None = None) -> str:
    """Check the selected interpreter before producer API imports or stateful work."""
    project = Path(__file__).resolve().parents[4]
    source = (
        project / "src/oh_goon/integrations/hashmarks/runtime_contract.py"
        == Path(__file__).resolve()
    )
    try:
        version, url = _selected_hashmarks(project if source else None)
        distributions = tuple(importlib.metadata.distributions(name="hashmarks"))
        if len(distributions) != 1:
            raise HashmarksRuntimeContractError(
                "Hashmarks is missing or ambiguous in the selected Python environment. Run make init."
            )
        dist = distributions[0]
        installed = dist.version
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
        spec = importlib.util.find_spec("hashmarks")
        if (
            not url
            or (version is not None and version != installed)
            or not url.rsplit("/", 1)[-1].startswith(f"hashmarks-{installed}-")
            or origin.get("url") != url
            or not spec
            or not spec.origin
            or Path(spec.origin).resolve()
            != Path(str(dist.locate_file("hashmarks/__init__.py"))).resolve()
            or not Path(spec.origin).resolve().is_relative_to(Path(sys.prefix).resolve())
        ):
            raise HashmarksRuntimeContractError(
                f"Hashmarks environment mismatch. Expected {version or 'the packaged wheel'}, "
                f"installed {installed}. Check the interpreter, wheel source and import path. Run make init."
            )
        if loaded_hashmarks_version() != installed:
            raise HashmarksRuntimeContractError(
                f"Loaded Hashmarks differs from the installed distribution {installed}. Run make init."
            )
    except HashmarksRuntimeContractError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        ImportError,
    ) as exc:
        raise HashmarksRuntimeContractError(
            "Hashmarks selection unavailable. Verify the backend lock and selected environment with make init."
        ) from exc
    if expected_implementation_identity is None:
        return require_loaded_hashmarks_runtime()
    return require_loaded_hashmarks_runtime(
        expected_implementation_identity=expected_implementation_identity
    )


def _hashmarks_version() -> str:
    from hashmarks import __version__

    return str(__version__)


def native_producer_implementation_identity(package_root: Path | None = None) -> str:
    """Observe loaded or explicitly selected package bytes through the native owner.

    An explicit package root is inspected as data; its modules are not imported.
    This does not replace the authority of the currently loaded runtime.
    """
    from hashmarks import native_producer_implementation_identity as native_owner

    return native_owner() if package_root is None else native_owner(package_root=package_root)


def loaded_hashmarks_version() -> str:
    return _hashmarks_version()


def loaded_hashmarks_producer_identity() -> str:
    try:
        return native_producer_implementation_identity()
    except (ImportError, OSError, ValueError) as exc:
        raise HashmarksRuntimeContractError(
            "Hashmarks is required for Oh-Goon repository evidence; the loaded runtime "
            "cannot establish its producer identity. Run make init with the committed dependency lock."
        ) from exc


def loaded_hashmarks_producer_provenance() -> GameTapeProducerImplementationProvenance | None:
    """Detailed diagnostics await a supported producer API; identity remains native."""
    return None


def require_loaded_hashmarks_runtime(*, expected_implementation_identity: str | None = None) -> str:
    """Return loaded producer identity and fail closed on evidence mismatch.

    Dependency selection/version/artifact authority belongs to pyproject.toml + uv.lock.
    Evidence compatibility is compared with the producer identity reported by the
    actually loaded Hashmarks package, not copied release constants.
    """

    implementation_identity = loaded_hashmarks_producer_identity()
    if (
        expected_implementation_identity is not None
        and implementation_identity != expected_implementation_identity
    ):
        raise HashmarksRuntimeContractError(
            "Hashmarks evidence producer implementation identity does not match the loaded Hashmarks runtime"
        )
    return implementation_identity
