from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from hashmarks import CodeMap
from hashmarks.evidence_presentation import present_repository_evidence

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.integrations.hashmarks import (
    agent_evidence_main,
    prompt_observation,
    repository_observation,
    task_evidence_prompt,
)


def test_source_followup_preserves_budget_refusal_and_checks_requested_identity(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    locator = "widget.py::large"
    (repo / "widget.py").write_text("def large():\n    return '" + "w" * 2048 + "'\n")
    packet = repository_observation(
        tmp_path, tool="read_symbol", query=locator, capture_identity="frozen"
    )

    def disclose(locator: str, *, capture: str = "frozen", max_chars: int = 16000) -> str:
        return prompt_observation(
            json.dumps(packet),
            expected_capture_identity=capture,
            expected_source_locator=locator,
            max_chars=max_chars,
        )

    source = packet["source_read"]
    assert source["too_large"] and source["budget"] == 128
    assert "content" not in source
    assert json.loads(disclose(locator))["source_read"] == source
    with pytest.raises(FleetPlanInvalid, match="requested symbol"):
        disclose("other.py::large")
    with pytest.raises(FleetPlanInvalid, match="admitted source"):
        disclose(locator, capture="other")
    with pytest.raises(FleetPlanInvalid, match="prompt budget"):
        disclose(locator, max_chars=50)
    packet["producer_implementation_identity"] = "other-producer"
    with pytest.raises(FleetPlanInvalid, match="loaded runtime"):
        disclose(locator)


@pytest.mark.parametrize(
    "change",
    [
        {"budget": 128.0},
        {"estimated_tokens": True},
        {"too_large": 0},
        {"too_large": True},
        {"content": None},
    ],
)
def test_exact_read_rejects_malformed_budget_fields(
    tmp_path: Path, change: dict[str, object]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    locator = "worker.py::save"
    (repo / "worker.py").write_text("def save(): return 1\n")
    packet = repository_observation(
        tmp_path, tool="read_symbol", query=locator, capture_identity="frozen"
    )
    packet["source_read"].update(change)
    with pytest.raises(FleetPlanInvalid):
        prompt_observation(
            json.dumps(packet), expected_capture_identity="frozen", expected_source_locator=locator
        )


def _parent_observation(root: Path, *, methods: int) -> dict[str, Any]:
    repo = root / "repo"
    repo.mkdir()
    (repo / "worker.py").write_text(
        "class A:\n    def save(self): return 1\nclass A:\n"
        + "".join(f"    def save(self): return {n + 2}\n" for n in range(methods))
    )
    return repository_observation(
        root, tool="read_symbol", query="worker.py::A@L3.save", capture_identity="frozen"
    )


def _parent_prompt(packet: dict[str, Any], *, max_chars: int = 16000) -> str:
    return prompt_observation(
        json.dumps(packet),
        expected_capture_identity="frozen",
        expected_source_locator="worker.py::A@L3.save",
        max_chars=max_chars,
    )


def test_unique_parent_read_preserves_the_native_occurrence_and_rejects_substitution(
    tmp_path: Path,
) -> None:
    packet = _parent_observation(tmp_path, methods=1)
    source = packet["source_read"]
    assert source["symbol_id"] == "worker.py::A.save@L4"
    assert source["content"].strip() == "def save(self): return 2"
    assert json.loads(_parent_prompt(packet))["source_read"] == source
    source.update(qualname="A.save", symbol_id="worker.py::A.save", lines=[2, 2])
    with pytest.raises(FleetPlanInvalid, match="requested symbol"):
        _parent_prompt(packet)


def test_parent_read_requires_the_captured_declaration_and_keeps_body_budget(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "worker.py").write_text(
        "class A: pass\n\nclass A:\n    def save(self): return '" + "x" * 2048 + "'\n"
    )
    packet = repository_observation(
        tmp_path, tool="read_symbol", query="worker.py::A@L3.save", capture_identity="frozen"
    )
    shown = json.loads(_parent_prompt(packet))
    assert "source_declarations" not in shown
    source = shown["source_read"]
    assert source["symbol_id"] == "worker.py::A.save"
    assert source["too_large"] is True and "content" not in source
    packet["source_read"]["content"] = "not admitted"
    with pytest.raises(FleetPlanInvalid):
        _parent_prompt(packet)
    del packet["source_read"]["content"]
    packet["source_declarations"]["records"][0]["parent"] = "A"
    with pytest.raises(FleetPlanInvalid, match="requested symbol"):
        _parent_prompt(packet)
    del packet["source_declarations"]
    with pytest.raises(FleetPlanInvalid, match="requested symbol"):
        _parent_prompt(packet)


@pytest.mark.parametrize("methods", [2, 23])
def test_parent_read_preserves_bodyless_choices_and_native_truncation(
    tmp_path: Path, methods: int
) -> None:
    packet = _parent_observation(tmp_path, methods=methods)
    with CodeMap(tmp_path / "repo") as cm:
        expected = cm.source.read("worker.py::A@L3.save", token_budget=128)
    text = _parent_prompt(packet)
    shown = json.loads(text)["source_read"]
    assert shown == expected
    assert shown["ambiguous"] is True
    assert shown["matches_truncated"] is (methods == 23)
    assert "content" not in shown and "symbol_id" not in shown
    with pytest.raises(FleetPlanInvalid, match="prompt budget"):
        _parent_prompt(packet, max_chars=len(text) - 1)
    packet["source_read"]["matches_truncated"] = not shown["matches_truncated"]
    with pytest.raises(FleetPlanInvalid):
        _parent_prompt(packet)


@pytest.mark.parametrize(
    "change",
    [
        {"query": "worker.py::A.save"},
        {"content": "unqualified body"},
        {"symbol_id": "worker.py::A.save@L4"},
        {"ambiguous": 1},
        {"matches_truncated": 1},
        {"matches": []},
    ],
)
def test_parent_read_rejects_mixed_or_malformed_choice_packets(
    tmp_path: Path, change: dict[str, object]
) -> None:
    packet = _parent_observation(tmp_path, methods=2)
    packet["source_read"].update(change)
    with pytest.raises(FleetPlanInvalid):
        _parent_prompt(packet)


@pytest.mark.parametrize(
    "change",
    [
        {"path": "other.py", "symbol_id": "other.py::A.save@L4"},
        {"symbol_id": "worker.py::A.save"},
        {"qualname": "A.save", "symbol_id": "worker.py::A.save", "lines": [2, 2]},
        {"qualname": "A.save@L5", "symbol_id": "worker.py::A.save@L5", "lines": [5, 5]},
        {"lines": [False, 4]},
        {"signature": {"content": "not admitted"}},
        {"signature": None, "signature_preview": "truncated"},
        {"content": "unqualified body"},
    ],
)
def test_parent_read_rejects_forged_occurrences(tmp_path: Path, change: dict[str, object]) -> None:
    packet = _parent_observation(tmp_path, methods=2)
    packet["source_read"]["matches"][0].update(change)
    with pytest.raises(FleetPlanInvalid):
        _parent_prompt(packet)


def test_parent_choices_accept_the_producers_bounded_signature_preview(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    prefix = "class A:\n    def save(self): pass\nclass A:\n"
    body = "    def save(self, value='" + "界" * 300 + "'): return 2\n"
    (repo / "worker.py").write_text(prefix + body + body, encoding="utf-8")
    packet = repository_observation(
        tmp_path, tool="read_symbol", query="worker.py::A@L3.save", capture_identity="frozen"
    )
    choices = json.loads(_parent_prompt(packet))["source_read"]["matches"]
    assert all(row["signature"] is None and row["signature_truncated"] is True for row in choices)
    assert all(row["signature_preview"].startswith("def save") for row in choices)


def test_source_followup_honors_captured_visibility_policy(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hidden.py").write_text("def private(): return 42\n")
    (repo / ".hashmarks-context.toml").write_text(
        '[[rule]]\npattern="hidden.py"\nindex=false\nvisibility="deny"\n'
    )
    with pytest.raises((ValueError, PermissionError)):
        repository_observation(
            tmp_path, tool="read_symbol", query="hidden.py::private", capture_identity="frozen"
        )


@pytest.mark.process
def test_query_file_transport_delivers_private_task_without_argv_text(tmp_path: Path) -> None:
    import subprocess

    captured = tmp_path / "captured"
    (captured / "repo").mkdir(parents=True)
    source = captured / "repo" / "widget.py"
    original_source = "def handle_widget():\n    return 1\n"
    source.write_text(original_source)
    query = tmp_path / "query.txt"
    query.write_text("Review handle_widget, private-task-canary")
    argv = [
        sys.executable,
        "-I",
        "-m",
        "oh_goon.integrations.hashmarks",
        "--root",
        str(captured),
        "--query-file",
        str(query),
        "--tool",
        "task_evidence",
        "--capture-identity",
        "frozen",
    ]
    assert "private-task-canary" not in " ".join(argv)
    with (
        (tmp_path / "stdout.json").open("w+b") as output,
        (tmp_path / "stderr.txt").open("w+b") as errors,
    ):
        result = subprocess.run(
            argv, cwd=tmp_path, stdout=output, stderr=errors, timeout=30, check=False
        )
        output.seek(0)
        data = output.read(1_048_577)
        errors.seek(0)
        diagnostics = errors.read(65_537)
    assert len(data) <= 1_048_576
    assert len(diagnostics) <= 65_536
    assert result.returncode == 0, diagnostics.decode("utf-8", errors="replace")
    packet = json.loads(data)
    assert packet["capture_identity"] == "frozen"
    assert packet["producer"] == "Hashmarks"
    assert "handle_widget" in packet["presentation"]["text"]
    assert source.read_text() == original_source


@pytest.mark.parametrize("data", [b"x" * 65537, b"\xff", b"\x00", b"  "])
def test_invalid_query_file_is_rejected_before_index_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], data: bytes
) -> None:
    query = tmp_path / "query.txt"
    query.write_bytes(data)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "agent_tools",
            "--root",
            str(tmp_path),
            "--query-file",
            str(query),
            "--tool",
            "task_evidence",
            "--capture-identity",
            "frozen",
        ],
    )
    assert agent_evidence_main() == 65
    assert "unavailable" in capsys.readouterr().out
    assert not (tmp_path / "evidence-state").exists()


def test_initial_task_evidence_uses_native_packet_and_readable_qualified_projection(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "widgets.py").write_text("def handle_widget():\n    return 1\n")
    (repo / "test_widgets.py").write_text(
        "from widgets import handle_widget\n\ndef test_widget():\n    assert handle_widget() == 1\n"
    )
    packet = repository_observation(
        tmp_path,
        tool="task_evidence",
        query="Review handle_widget and the relevant tests",
        capture_identity="frozen-repository",
    )
    original = json.dumps(packet, sort_keys=True)
    native = packet["evidence"]
    assert packet["presentation"] == present_repository_evidence(native, format="text")
    projection = json.loads(
        task_evidence_prompt(json.dumps(packet), expected_capture_identity="frozen-repository")
    )
    assert projection["capture_identity"] == "frozen-repository"
    assert (
        projection["producer_implementation_identity"] == packet["producer_implementation_identity"]
    )
    for key in ("evidence_packet_identity", "source_evidence_identity"):
        assert projection["presentation"]["source_identities"][key] == native[key]
        assert key not in projection
    assert projection["presentation"] == packet["presentation"]
    text = projection["presentation"]["text"]
    assert "handle_widget" in text
    assert "freshness" in text
    assert "omissions do not establish absence" in text
    assert "tests were not executed" in text
    assert json.dumps(packet, sort_keys=True) == original


def test_native_followup_can_keep_index_state_outside_read_only_capture(tmp_path: Path) -> None:
    captured = tmp_path / "captured"
    repo = captured / "repo"
    repo.mkdir(parents=True)
    source = repo / "code.py"
    original = b"def handle_widget():\n    return 1\n"
    source.write_bytes(original)
    source.chmod(0o400)
    repo.chmod(0o500)
    captured.chmod(0o500)
    state = tmp_path / "disposable-index"
    try:
        packet = repository_observation(
            captured,
            tool="search_text",
            query="handle_widget",
            capture_identity="captured-source",
            state_directory=state,
        )
        disclosed = json.loads(
            prompt_observation(json.dumps(packet), expected_capture_identity="captured-source")
        )
        assert disclosed["producer"] == "Hashmarks"
        assert disclosed["capture_identity"] == "captured-source"
        assert disclosed["retrieval"] == present_repository_evidence(
            packet["retrieval"], format="compact"
        )
        assert state.is_dir()
        assert not (captured / "evidence-state").exists()
        assert source.read_bytes() == original
    finally:
        captured.chmod(0o700)
        repo.chmod(0o700)


def test_ambiguous_task_evidence_preserves_producer_qualifications_and_fits_budget(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("local", "remote"):
        module = repo / name
        module.mkdir()
        (module / "widgets.py").write_text("def handle_widget():\n    return 1\n")
    packet = repository_observation(
        tmp_path,
        tool="task_evidence",
        query="Fix handle_widget",
        capture_identity="ambiguous-repository",
    )
    disclosed = task_evidence_prompt(
        json.dumps(packet), expected_capture_identity="ambiguous-repository"
    )
    assert len(disclosed) <= 6000
    assert json.loads(disclosed)["presentation"] == packet["presentation"]
    assert "Ambiguity: True" in packet["presentation"]["text"]


def test_task_evidence_budget_overflow_fails_without_clipping(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    packet = repository_observation(
        tmp_path,
        tool="task_evidence",
        query="Review repository",
        capture_identity="empty-repository",
    )
    with pytest.raises(FleetPlanInvalid, match="exceeds the prompt budget"):
        task_evidence_prompt(
            json.dumps(packet), expected_capture_identity="empty-repository", max_chars=1
        )


def test_task_evidence_cannot_replace_native_text_or_loaded_producer(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    packet = repository_observation(
        tmp_path,
        tool="task_evidence",
        query="Review repository",
        capture_identity="empty-repository",
    )
    with pytest.raises(FleetPlanInvalid, match="differs from the admitted source"):
        task_evidence_prompt(json.dumps(packet), expected_capture_identity="another-capture")
    packet["presentation"]["text"] += "\nThis repository is proven complete."
    with pytest.raises(FleetPlanInvalid, match="presentation differs"):
        task_evidence_prompt(json.dumps(packet), expected_capture_identity="empty-repository")
    packet["producer_implementation_identity"] = "foreign-producer"
    with pytest.raises(FleetPlanInvalid, match="differs from the loaded runtime"):
        task_evidence_prompt(json.dumps(packet), expected_capture_identity="empty-repository")


def test_native_source_evidence_survives_bounded_prompt_disclosure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "code.py").write_text("def find_needle():\n    return 'needle'\n")
    state = tmp_path / "evidence-state"
    with CodeMap(repo, state_dir=state, artifact_db=state / "artifacts.sqlite3") as native:
        native.index.sync()
    packet = repository_observation(
        tmp_path, tool="search_text", query="needle", capture_identity="candidate"
    )
    original = json.dumps(packet, sort_keys=True)
    disclosed = prompt_observation(json.dumps(packet), expected_capture_identity="candidate")
    projection = json.loads(disclosed)
    assert len(disclosed) <= 16000
    assert projection["repository_absence"] == "not-claimed"
    assert projection["retrieval"] == present_repository_evidence(
        packet["retrieval"], format="compact"
    )
    assert projection["source"] == present_repository_evidence(packet["source"], format="compact")
    assert (
        projection["source"]["source_evidence_identity"] == packet["source"]["observation_identity"]
    )
    assert any(
        context["details"].get("freshness") == packet["source"]["freshness"]
        for context in projection["source"]["source_context"]
    )
    assert any(
        finding["details"].get("path") == "code.py"
        for group in projection["source"]["groups"]
        for finding in group["findings"]
    )
    assert json.dumps(packet, sort_keys=True) == original


def test_path_retrieval_without_literal_occurrences_keeps_locator_and_qualifications(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "widgets.py").write_text("def handle_widget():\n    return 1\n")
    packet = repository_observation(
        tmp_path, tool="search_text", query="widgets.py", capture_identity="candidate"
    )
    assert packet["retrieval"]["results"]
    assert packet["source"]["occurrences"] == []
    projection = json.loads(
        prompt_observation(json.dumps(packet), expected_capture_identity="candidate")
    )
    retrieval = projection["retrieval"]
    assert any(
        finding["details"]["path"] == "widgets.py"
        for group in retrieval["groups"]
        for finding in group["findings"]
    )
    qualifications = retrieval["source_context"][0]["details"]
    assert qualifications["freshness"] == packet["retrieval"]["freshness"]
    assert qualifications["scope"] == packet["retrieval"]["scope"]
    assert qualifications["completeness"] == packet["retrieval"]["completeness"]
    assert qualifications["negative_evidence"] == packet["retrieval"]["negative_evidence"]
    assert qualifications["admissibility_reasons"] == packet["retrieval"]["admissibility_reasons"]


def test_repository_evidence_budget_cannot_silently_drop_native_findings(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "widgets.py").write_text("def handle_widget():\n    return 1\n")
    packet = repository_observation(
        tmp_path, tool="search_text", query="handle_widget", capture_identity="candidate"
    )
    original = json.dumps(packet, sort_keys=True)
    with pytest.raises(FleetPlanInvalid, match="presentation exceeds the prompt budget"):
        prompt_observation(
            json.dumps(packet), expected_capture_identity="candidate", max_chars=1000
        )
    assert json.dumps(packet, sort_keys=True) == original


def test_followup_evidence_cannot_change_capture_or_loaded_producer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "widgets.py").write_text("def handle_widget():\n    return 1\n")
    packet = repository_observation(
        tmp_path, tool="search_text", query="handle_widget", capture_identity="candidate"
    )
    with pytest.raises(FleetPlanInvalid, match="differs from the admitted source"):
        prompt_observation(json.dumps(packet), expected_capture_identity="other-candidate")
    packet["producer_implementation_identity"] = "foreign-producer"
    with pytest.raises(FleetPlanInvalid, match="differs from the loaded runtime"):
        prompt_observation(json.dumps(packet), expected_capture_identity="candidate")


def test_path_listing_keeps_native_coverage_and_accounts_for_omitted_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for ordinal in range(20):
        (repo / f"member_{ordinal}.py").write_text("VALUE = 1\n")
    packet = repository_observation(
        tmp_path, tool="list_paths", query=None, capture_identity="candidate"
    )
    original = list(packet["paths"])
    projection = json.loads(
        prompt_observation(
            json.dumps(packet), expected_capture_identity="candidate", max_chars=1100
        )
    )
    assert projection["discovery_coverage"] == packet["discovery_coverage"]
    assert projection["paths"] == original[: len(projection["paths"])]
    assert projection["omitted_paths"] == len(original) - len(projection["paths"])
    assert projection["omitted_paths"] > 0
    assert packet["paths"] == original


def test_path_listing_discloses_only_native_visible_members(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for path in ("visible.py", "outline.py", "indexed-denied.py"):
        (repo / path).write_text("VALUE = 1\n")
    (repo / ".hashmarks-context.toml").write_text(
        '[[rule]]\npattern="indexed-denied.py"\nindex=true\nvisibility="deny"\n'
        '[[rule]]\npattern="outline.py"\nindex=true\nvisibility="outline"\n'
    )

    packet = repository_observation(tmp_path, tool="list_paths", query=None, capture_identity="c")
    raw = json.dumps(packet)
    disclosed = prompt_observation(raw, expected_capture_identity="c")

    assert {"repo/visible.py", "repo/outline.py"} <= set(packet["paths"])
    assert "indexed-denied.py" not in raw
    assert "indexed-denied.py" not in disclosed
    projection = json.loads(disclosed)
    assert projection["paths"] == packet["paths"]
    assert projection["repository_absence"] == "not-claimed"
    assert projection["omitted_paths"] == 0
    assert projection["discovery_coverage"]["admitted_member_count"] == len(projection["paths"])


def test_unicode_path_preserves_record_boundaries_and_budget(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    path = "repo/語😀\u0085next\u2028line\u2029paragraph.txt"
    (tmp_path / path).write_text("data\n", encoding="utf-8")
    packet = repository_observation(tmp_path, tool="list_paths", query=None, capture_identity="c")
    raw = json.dumps(packet)
    encoded = prompt_observation(raw, expected_capture_identity="c")
    assert len(encoded.splitlines()) == 1 and "語😀" in encoded
    assert json.loads(encoded.encode("utf-8"))["paths"] == [path]
    smaller = json.loads(
        prompt_observation(raw, expected_capture_identity="c", max_chars=len(encoded) - 1)
    )
    assert smaller["paths"] == [] and smaller["omitted_paths"] == 1


def test_path_listing_fits_exact_encoded_prefix_with_linear_serialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for ordinal in range(120):
        (repo / f"member_λ_{ordinal:03d}.txt").write_text("data\n", encoding="utf-8")
    packet = repository_observation(tmp_path, tool="list_paths", query=None, capture_identity="c")
    raw = json.dumps(packet)
    full = json.loads(prompt_observation(raw, expected_capture_identity="c", max_chars=32000))
    paths = full["paths"]
    assert len(paths) == 120

    def prefix(count: int) -> str:
        return json.dumps(
            {**full, "paths": paths[:count], "omitted_paths": len(paths) - count},
            ensure_ascii=False,
            separators=(",", ":"),
        )

    for count in (0, 1, 20, 21, 110, 111, 120):
        expected = prefix(count)
        assert (
            prompt_observation(raw, expected_capture_identity="c", max_chars=len(expected))
            == expected
        )
        if count:
            assert prompt_observation(
                raw, expected_capture_identity="c", max_chars=len(expected) - 1
            ) == prefix(count - 1)
    with pytest.raises(FleetPlanInvalid, match="prompt budget"):
        prompt_observation(raw, expected_capture_identity="c", max_chars=len(prefix(0)) - 1)

    expected = prefix(20)
    encoded_volume = 0
    encode = json.JSONEncoder.encode

    def record_volume(encoder: json.JSONEncoder, value: object) -> str:
        nonlocal encoded_volume
        encoded = encode(encoder, value)
        if isinstance(value, dict) and "omitted_paths" in value:
            encoded_volume += len(encoded)
        return encoded

    monkeypatch.setattr(json.JSONEncoder, "encode", record_volume)
    assert (
        prompt_observation(raw, expected_capture_identity="c", max_chars=len(expected)) == expected
    )
    assert encoded_volume <= 4 * len(raw)


def test_empty_retrieval_never_becomes_a_repository_absence_claim(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "code.py").write_text("VALUE = 1\n")
    state = tmp_path / "evidence-state"
    with CodeMap(repo, state_dir=state, artifact_db=state / "artifacts.sqlite3") as native:
        native.index.sync()
    packet = repository_observation(
        tmp_path, tool="search_text", query="missing-literal", capture_identity="candidate"
    )
    projection = json.loads(
        prompt_observation(json.dumps(packet), expected_capture_identity="candidate")
    )
    assert projection["repository_absence"] == "not-claimed"
    assert projection["source"] is None
    assert "match" not in projection


@pytest.mark.parametrize("output", ["{truncated", "{}", "[]"])
def test_incomplete_tool_output_cannot_become_model_evidence(output: str) -> None:
    with pytest.raises(FleetPlanInvalid):
        prompt_observation(output, expected_capture_identity="candidate")


def _correlation_request(path: str, **claims: object) -> dict[str, Any]:
    return {
        "bundles": [
            {
                "bundle_id": "native-failure",
                "producer": {"kind": "diagnostic"},
                "scope": {"run": "original-run", "step": "verify", "attempt": 1},
                "completeness": "incomplete",
                "truncation": "truncated",
                "anchors": [{"anchor_id": "frame", "path": path, "line": 2, **claims}],
            }
        ],
        "path_mappings": [{"external_prefix": "/runtime", "repository_prefix": ""}],
        "include_relationships": False,
    }


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("worker.py", "def worker():\n    return 1\n"),
        ("worker.ts", "export function worker() {\n    return 1;\n}\n"),
    ],
)
def test_diagnostic_correlation_preserves_source_equivalence_and_original_observation(
    tmp_path: Path, name: str, source: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    member = repo / name
    member.write_text(source, encoding="utf-8")
    request = _correlation_request("/runtime/" + name)

    def observe(capture: str) -> dict[str, Any]:
        return repository_observation(
            tmp_path,
            tool="correlate_evidence",
            query=json.dumps(request),
            capture_identity=capture,
        )

    unknown = observe("first-capture")["correlation"]
    anchor = unknown["bundles"][0]["anchors"][0]
    assert anchor["resolution"]["repository_path"] == name
    assert anchor["resolution"]["state"] == "resolved-unique"
    assert anchor["source_equivalence"]["state"] == "unknown"
    evidence = unknown["repository_evidence"]["bindings"][0]["evidence"][0]
    request["bundles"][0]["anchors"][0]["member_revision"] = evidence["member_revision"]
    original = observe("first-capture")
    before = json.dumps(original, sort_keys=True)
    correlation = original["correlation"]
    assert correlation["bundles"][0]["anchors"][0]["source_equivalence"]["state"] == "proven"
    assert correlation["bundles"][0]["scope"] == request["bundles"][0]["scope"]
    assert correlation["bundles"][0]["truncation"] == "truncated"
    assert correlation["completeness"]["state"] == "incomplete"
    assert correlation["completeness"]["negative_evidence"] == "not-admissible"
    assert correlation["causation"] == "not-inferred"
    assert correlation["execution_effect"] == "none"
    projection = json.loads(
        prompt_observation(json.dumps(original), expected_capture_identity="first-capture")
    )
    assert projection["correlation"] == present_repository_evidence(correlation, format="compact")
    with pytest.raises(FleetPlanInvalid, match="capture differs"):
        prompt_observation(json.dumps(original), expected_capture_identity="different-capture")
    with pytest.raises(FleetPlanInvalid, match="exceeds the prompt budget"):
        prompt_observation(
            json.dumps(original), expected_capture_identity="first-capture", max_chars=100
        )

    member.write_text(source.replace("return 1", "return 2"), encoding="utf-8")
    changed = observe("second-capture")["correlation"]
    assert changed["bundles"][0]["anchors"][0]["source_equivalence"]["state"] == "mismatch"
    assert json.dumps(original, sort_keys=True) == before
    member.unlink()
    deleted = observe("third-capture")["correlation"]
    assert deleted["bundles"][0]["anchors"][0]["resolution"]["state"] == "unresolved"


def test_diagnostic_correlation_preserves_ambiguity_and_distinct_nearby_locations(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "left.py").write_text("def same():\n    return 1\n\ndef unrelated():\n    return 2\n")
    (repo / "right.py").write_text("def same():\n    return 3\n")
    request = _correlation_request("/runtime/left.py")
    request["bundles"][0]["anchors"] = [
        {"anchor_id": "ambiguous", "symbol": "same"},
        {"anchor_id": "failure", "path": "/runtime/left.py", "line": 2},
        {"anchor_id": "nearby", "path": "/runtime/left.py", "line": 5},
        {"anchor_id": "missing", "path": "/runtime/deleted.py", "line": 2, "symbol": "same"},
    ]
    packet = repository_observation(
        tmp_path,
        tool="correlate_evidence",
        query=json.dumps(request),
        capture_identity="capture",
    )["correlation"]
    anchors = {row["anchor_id"]: row for row in packet["bundles"][0]["anchors"]}
    assert anchors["ambiguous"]["resolution"]["state"] == "resolved-ambiguous"
    assert {row["path"] for row in anchors["ambiguous"]["resolution"]["candidates"]} == {
        "left.py",
        "right.py",
    }
    assert anchors["failure"]["resolution"]["symbol"]["name"] == "same"
    assert anchors["nearby"]["resolution"]["symbol"]["name"] == "unrelated"
    assert anchors["missing"]["resolution"]["state"] == "unresolved"
    assert all(row["source_equivalence"]["state"] == "unknown" for row in anchors.values())
    assert packet["causation"] == "not-inferred"


@pytest.mark.parametrize("query", ["{invalid", "[]", '{"unknown": true}', '{"bundles": null}'])
def test_invalid_diagnostic_request_is_rejected(tmp_path: Path, query: str) -> None:
    (tmp_path / "repo").mkdir()
    with pytest.raises(ValueError):
        repository_observation(
            tmp_path, tool="correlate_evidence", query=query, capture_identity="capture"
        )


@pytest.mark.process
def test_diagnostic_query_file_uses_existing_native_tool_transport(tmp_path: Path) -> None:
    import subprocess

    root = tmp_path / "captured"
    (root / "repo").mkdir(parents=True)
    member = root / "repo" / "worker.py"
    member.write_text("def worker():\n    return 1\n")
    request = tmp_path / "diagnostic.json"
    request.write_text(json.dumps(_correlation_request("/runtime/worker.py")))
    with (
        (tmp_path / "correlation.json").open("w+b") as output,
        (tmp_path / "correlation-errors.txt").open("w+b") as errors,
    ):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "oh_goon.integrations.hashmarks",
                "--root",
                str(root),
                "--state-directory",
                str(tmp_path / "state"),
                "--tool",
                "correlate_evidence",
                "--query-file",
                str(request),
                "--capture-identity",
                "original-capture",
            ],
            cwd=tmp_path,
            stdout=output,
            stderr=errors,
            timeout=30,
            check=False,
        )
        output.seek(0)
        data = output.read(1_048_577)
        errors.seek(0)
        diagnostics = errors.read(65_537)
    assert len(diagnostics) <= 65_536
    assert result.returncode == 0, diagnostics.decode("utf-8", errors="replace")
    assert len(data) <= 1_048_576
    packet = json.loads(data)
    assert packet["capture_identity"] == "original-capture"
    assert (
        packet["correlation"]["bundles"][0]["anchors"][0]["resolution"]["repository_path"]
        == "worker.py"
    )
    assert packet["presentation"] == present_repository_evidence(
        packet["correlation"], format="compact"
    )
    assert member.read_text() == "def worker():\n    return 1\n"


@pytest.mark.parametrize("tool", ["task_evidence", "list_paths"])
def test_prompt_paths_require_the_same_complete_transport_provenance(
    tmp_path: Path, tool: str
) -> None:
    (tmp_path / "repo").mkdir()
    packet = repository_observation(
        tmp_path, tool=tool, query="find price", capture_identity="frozen"
    )
    project = task_evidence_prompt if tool == "task_evidence" else prompt_observation
    original = json.loads(project(json.dumps(packet), expected_capture_identity="frozen"))
    for name in (
        "producer",
        "producer_version",
        "producer_implementation_identity",
        "capture_identity",
        "path_prefix",
        "repository_absence",
    ):
        assert original[name] == packet[name]
        incomplete = dict(packet)
        incomplete.pop(name)
        with pytest.raises(FleetPlanInvalid):
            project(json.dumps(incomplete), expected_capture_identity="frozen")


@pytest.mark.parametrize("tool", ["task_evidence", "list_paths", "navigation_profile"])
@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("producer_version", "unexpected-version"),
        ("path_prefix", "../different-repository/"),
        ("repository_absence", "absence-established"),
    ],
)
def test_prompt_paths_reject_contradictory_transport_provenance(
    tmp_path: Path, tool: str, field: str, replacement: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "worker.py").write_text("def answer():\n    return 42\n")
    packet = repository_observation(
        tmp_path,
        tool=tool,
        query="{}" if tool == "navigation_profile" else "find answer",
        capture_identity="frozen",
    )
    project = task_evidence_prompt if tool == "task_evidence" else prompt_observation
    expected: dict[str, Any] = {"expected_capture_identity": "frozen"}
    if tool == "navigation_profile":
        expected["expected_navigation_request"] = {}
    assert json.loads(project(json.dumps(packet), **expected))[field] == packet[field]

    # Correct capture and implementation identities do not authorize a different
    # loaded version, source namespace, or a stronger repository-absence claim.
    packet[field] = replacement
    with pytest.raises(FleetPlanInvalid):
        project(json.dumps(packet), **expected)
