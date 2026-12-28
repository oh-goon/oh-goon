"""Observe the actual backend selection without changing project or installation."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from oh_goon.integrations.hashmarks import (
    HashmarksRuntimeContractError,
    require_hashmarks_environment,
    runtime_contract,
)


@pytest.mark.process
def test_changed_manifest_with_old_lock_is_refused_without_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = Path(__file__).resolve().parents[3]
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(backend / name, tmp_path / name)
    monkeypatch.setattr(
        runtime_contract,
        "__file__",
        str(tmp_path / "src/oh_goon/integrations/hashmarks/runtime_contract.py"),
    )
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("UV", raising=False)
    assert require_hashmarks_environment().startswith("sha256:")
    lock = tmp_path / "uv.lock"
    original_lock = lock.read_bytes()
    lock.write_bytes(original_lock + b'\n[[package]]\nname="hashmarks"\nversion="0"\n')
    with pytest.raises(HashmarksRuntimeContractError, match="lock"):
        require_hashmarks_environment()
    lock.write_bytes(original_lock)
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(
        manifest.read_text().replace(
            "hashmarks[syntax] @ https://", "hashmarks[syntax] @ https://invalid.test/"
        )
    )
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    with pytest.raises(HashmarksRuntimeContractError, match="lock"):
        require_hashmarks_environment()
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("reason", ["missing", "duplicate", "stale", "source", "shadow", "loaded"])
def test_wheel_environment_refuses_drift_before_producer_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    # Select the installed-wheel path, which has no source tree or uv requirement.
    monkeypatch.setattr(
        runtime_contract,
        "__file__",
        str(tmp_path / "site-packages/oh_goon/integrations/hashmarks/runtime_contract.py"),
    )
    dist = importlib.metadata.distribution("hashmarks")
    assert require_hashmarks_environment().startswith("sha256:")
    if reason in ("missing", "duplicate"):
        monkeypatch.setattr(
            importlib.metadata,
            "distributions",
            lambda **kw: [] if reason == "missing" else [dist, dist],
        )
    elif reason in ("stale", "source"):
        observed = SimpleNamespace(
            version="0.0" if reason == "stale" else dist.version,
            read_text=lambda name: json.dumps({"url": "https://invalid.test/other.whl"})
            if reason == "source"
            else dist.read_text(name),
            locate_file=dist.locate_file,
        )
        monkeypatch.setattr(importlib.metadata, "distributions", lambda **kw: [observed])
    elif reason == "shadow":
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name: SimpleNamespace(origin=str(tmp_path / "shadow.py")),
        )
    else:
        monkeypatch.setattr(runtime_contract, "loaded_hashmarks_version", lambda: "unrelated")
    with pytest.raises(HashmarksRuntimeContractError):
        require_hashmarks_environment()


def test_worker_rechecks_original_implementation() -> None:
    with pytest.raises(HashmarksRuntimeContractError, match="identity"):
        require_hashmarks_environment(expected_implementation_identity="sha256:" + "0" * 64)
