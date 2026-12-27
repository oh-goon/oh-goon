"""Native navigation evidence and the Step result it actually establishes."""

import json
from pathlib import Path

import pytest

from oh_goon.repository_tooling.navigation_check import main, navigation_report


def test_native_navigation_reports_parse_errors_omitted_from_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "source.py").write_text("def example(): return 42\n")
    assert main([]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["files_observed"] == 1
    assert clean["negative_evidence_admissible"] is False
    (tmp_path / "broken.py").write_text("def bad(:\n")
    assert main([]) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["repository_parse_errors"] == 1
    assert failed["repository_identity"] != clean["repository_identity"]
    assert failed["status"] == "failed"


@pytest.mark.parametrize(
    "change", [{"files_skipped": 1}, {"files_observed": 0}, {"more_files": True}]
)
def test_bounded_or_empty_sample_stays_incomplete(
    change: dict[str, int | bool],
) -> None:
    overlap = {"files_skipped": 0, "files_observed": 1, "more_files": False}
    packet = {
        "profile": {
            "overlap": overlap,
            "repository_identity": "repo",
            "evidence_identity": "evidence",
            "negative_evidence_admissible": False,
        },
        "repository_parse_errors": 0,
    }
    assert navigation_report(packet)["status"] == "passed"
    overlap.update(change)
    assert navigation_report(packet)["status"] == "incomplete"


@pytest.mark.parametrize("bad", [None, -1, "0", False])
def test_malformed_accounting_cannot_pass(bad: object) -> None:
    packet = {
        "profile": {
            "overlap": {"files_observed": 1, "files_skipped": bad, "more_files": False}
        },
        "repository_parse_errors": 0,
    }
    with pytest.raises(ValueError):
        navigation_report(packet)
