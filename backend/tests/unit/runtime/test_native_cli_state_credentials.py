"""Credential files referenced by `{file:...}` are admitted for the sandbox."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from oh_goon.core.models.agent_providers import NativeAgentProfile, NativeCLIState
from oh_goon.runtime.agent_providers import bind_native_profile


def _selected(home: Path) -> NativeCLIState:
    profile = NativeAgentProfile(
        backend="bubblewrap", allowed_agents=("opencode",), native_model="p/model"
    )
    return bind_native_profile(profile, {"HOME": str(home)})[1]


def _home(tmp_path: Path, config_text: str) -> Path:
    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    (home / ".opencode" / "opencode.json").write_text(config_text)
    (home / ".local" / "share" / "opencode").mkdir(parents=True)
    return home


def test_home_anchored_credential_is_admitted(tmp_path: Path) -> None:
    home = _home(
        tmp_path,
        json.dumps(
            {"providers": {"p": {"settings": {"apiKey": "{file:~/.config/opencode/apiKey}"}}}}
        ),
    )
    key = home / ".config" / "opencode" / "apiKey"
    key.parent.mkdir(parents=True)
    key.write_text("secret\n")
    state = _selected(home)
    assert len(state.credentials) == 1
    host_path, target, *_ = state.credentials[0]
    assert host_path == str(key)
    assert target == "/home/fleet/.config/opencode/apiKey"


def test_config_relative_credential_is_admitted(tmp_path: Path) -> None:
    home = _home(
        tmp_path,
        json.dumps({"providers": {"p": {"settings": {"apiKey": "{file:./apiKey}"}}}}),
    )
    key = home / ".opencode" / "apiKey"
    key.write_text("secret\n")
    state = _selected(home)
    assert len(state.credentials) == 1
    host_path, target, *_ = state.credentials[0]
    assert host_path == str(key)
    assert target == "/config/opencode/apiKey"


def test_no_file_references_means_no_credentials(tmp_path: Path) -> None:
    home = _home(tmp_path, json.dumps({"providers": {}}))
    state = _selected(home)
    assert state.credentials == ()


@pytest.mark.parametrize(
    "bad", ["../outside", "link", "~/.ssh/key", "/outside", "missing", "oversize"]
)
def test_unapproved_file_never_becomes_a_credential(tmp_path: Path, bad: str) -> None:
    from oh_goon.core.models.agent_providers import AgentProviderError

    home = _home(
        tmp_path, json.dumps({"providers": {"p": {"settings": {"apiKey": "{file:" + bad + "}"}}}})
    )
    (home / ".opencode/oversize").write_bytes(b"x" * 65537)
    (home / "outside").write_text("private-canary")
    (home / ".ssh").mkdir()
    (home / ".ssh/key").write_text("private-canary")
    (home / ".opencode/link").symlink_to(home / "outside")
    with pytest.raises(AgentProviderError, match="credential"):
        _selected(home)


def test_opencode_history_is_never_an_account_mount(tmp_path: Path) -> None:
    home = _home(tmp_path, "{}")
    account = home / ".local/share/opencode"
    (account / "opencode.db").write_text("another session")
    (account / "auth.json").write_text("native-auth")
    state = _selected(home)
    assert state.credentials == ()
    assert state.account == str(account / "auth.json")


def test_other_provider_files_are_not_disclosed(tmp_path: Path) -> None:
    home = _home(
        tmp_path, json.dumps({"providers": {"other": {"settings": {"apiKey": "{file:other-key}"}}}})
    )
    (home / ".opencode/other-key").write_text("unselected-canary")
    assert not _selected(home).credentials
