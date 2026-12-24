"""Verify-until-clean loop: fresh re-runs, issue extraction, exit discipline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from oh_goon.engine.command import CommandResult
from oh_goon.repository_tooling.verify_until_clean import (
    CleanIssue,
    extract_exit_code_issues,
    extract_navigation_profile_issues,
    extract_ruff_json_issues,
    render_prompt,
    verify_directory,
    verify_until_clean,
)


def _packet(**overrides: Any) -> dict[str, Any]:
    packet: dict[str, Any] = {
        "coverage": {"excluded_files": {"parse-failed": 2}},
        "overlap": {
            "files_skipped": 3,
            "skip_reasons": {"source-size-bound": 3},
            "first_skipped_path": "src/big.py",
            "files_unscanned": 0,
        },
        "targets": [],
    }
    packet.update(overrides)
    return packet


def test_extractor_reports_exclusions_and_skips_but_not_bounds() -> None:
    issues = extract_navigation_profile_issues(_packet())
    assert [(issue.kind, issue.count) for issue in issues] == [
        ("excluded-files", 2),
        ("overlap-files-skipped", 3),
    ]
    assert "src/big.py" in issues[1].detail
    clean = _packet(
        coverage={"excluded_files": {}},
        overlap={"files_skipped": 0, "files_unscanned": 0},
    )
    assert extract_navigation_profile_issues(clean) == []
    assert extract_navigation_profile_issues({"profile": clean}) == []
    with pytest.raises(ValueError):
        extract_navigation_profile_issues({"no-coverage": True})


def test_extractor_ignores_non_parse_exclusions() -> None:
    # Declaration-less files and missing optional syntax providers are
    # qualified bounds, not defects: only parse failures block clean.
    packet = _packet(
        coverage={
            "excluded_files": {
                "no-indexed-declarations": 42,
                "native-syntax-unavailable": 2,
                "node-limit-exceeded": 1,
            }
        },
        overlap={"files_skipped": 0, "files_unscanned": 0},
    )
    assert extract_navigation_profile_issues(packet) == []


def test_extractor_reports_unscanned_tail() -> None:
    issues = extract_navigation_profile_issues(
        _packet(
            coverage={"excluded_files": {}},
            overlap={"files_skipped": 0, "files_unscanned": 12, "first_unscanned_path": "z.py"},
        )
    )
    assert [(issue.kind, issue.count) for issue in issues] == [("overlap-files-unscanned", 12)]
    assert "z.py" in issues[0].detail


def _fake_runner(state: dict[str, Any]):
    calls: list[dict[str, Any]] = []

    def run(argv, *, cwd, env, input_data, timeout):
        calls.append(
            {
                "argv": list(argv),
                "cwd": cwd,
                "env": env,
                "input_data": input_data,
                "timeout": timeout,
            }
        )
        if argv and argv[0] == "check":
            packet = (
                _packet()
                if not state.get("fixed")
                else _packet(
                    coverage={"excluded_files": {}},
                    overlap={"files_skipped": 0, "files_unscanned": 0},
                )
            )
            return CommandResult(returncode=0, stdout=json.dumps(packet), stderr="")
        state["fixed"] = True
        return CommandResult(returncode=0, stdout="", stderr="")

    return run, calls


def test_loop_runs_fix_then_rechecks_from_fresh_state(tmp_path: Path) -> None:
    run, calls = _fake_runner({})
    result = verify_until_clean(
        ["check", "--state-dir", "{state_dir}"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=3,
        run=run,
    )
    assert result.clean and result.rounds == 2
    assert [call["argv"][0] for call in calls] == ["check", "fix", "check"]
    state_dirs = {call["argv"][2] for call in calls if call["argv"][0] == "check"}
    assert len(state_dirs) == 2  # Fresh state directory per check round.
    fix_call = calls[1]
    assert json.loads(fix_call["input_data"]) == [
        {
            "kind": "excluded-files",
            "count": 2,
            "detail": "parse-failed: 2 file(s) excluded from coverage",
        },
        {
            "kind": "overlap-files-skipped",
            "count": 3,
            "detail": "3 overlap file(s) skipped (3 source-size-bound); first skipped: src/big.py",
        },
    ]
    assert fix_call["env"]["OH_GOON_VERIFY_CLEAN_ISSUES_FILE"].endswith("issues-1.json")


def test_prompt_file_fix_receives_rendered_prompt(tmp_path: Path) -> None:
    run, calls = _fake_runner({})
    result = verify_until_clean(
        ["check"],
        ["oh-goon", "ai", "--headless", "--prompt-file", "-"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=2,
        run=run,
    )
    assert result.clean
    prompt = calls[1]["input_data"].decode()
    assert "excluded-files" in prompt and "Do not weaken" in prompt


def test_loop_exhausts_rounds_and_reports_issues(tmp_path: Path) -> None:
    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            return CommandResult(returncode=0, stdout=json.dumps(_packet()), stderr="")
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=2,
        run=run,
    )
    assert not result.clean and result.rounds == 2
    assert [record.fix_returncode for record in result.history] == [0, None]
    assert result.issues[0].kind == "excluded-files"


def test_check_failure_is_an_issue_not_a_crash(tmp_path: Path) -> None:
    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            return CommandResult(returncode=2, stdout="", stderr="boom")
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=1,
        run=run,
    )
    assert not result.clean
    assert result.issues[0].kind == "check-failed"
    assert "boom" in result.issues[0].detail


def test_ruff_json_extractor_reports_each_diagnostic() -> None:
    packet = [
        {
            "code": "F401",
            "message": "`os` imported but unused",
            "filename": "src/x.py",
            "location": {"row": 3, "column": 8},
        }
    ]
    issues = extract_ruff_json_issues(packet)
    assert [(issue.kind, issue.count) for issue in issues] == [("ruff", 1)]
    assert issues[0].detail == "src/x.py:3:8 F401: `os` imported but unused"
    assert extract_ruff_json_issues([]) == []
    assert extract_exit_code_issues({"anything": True}) == []
    with pytest.raises(ValueError):
        extract_ruff_json_issues({"not": "a list"})


def test_nonzero_exit_with_json_still_extracts_issues(tmp_path: Path) -> None:
    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            return CommandResult(
                returncode=1,
                stdout=json.dumps(
                    [
                        {
                            "code": "F401",
                            "message": "unused",
                            "filename": "x.py",
                            "location": {"row": 1, "column": 1},
                        }
                    ]
                ),
                stderr="",
            )
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_ruff_json_issues,
        workspace=tmp_path,
        max_rounds=1,
        run=run,
    )
    assert not result.clean
    assert result.issues[0].kind == "ruff"


def test_free_text_check_gates_on_exit_code(tmp_path: Path) -> None:
    state: dict[str, bool] = {}

    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            if state.get("fixed"):
                return CommandResult(returncode=0, stdout="all good\n", stderr="")
            return CommandResult(returncode=1, stdout="error: type mismatch\n", stderr="")
        state["fixed"] = True
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_exit_code_issues,
        workspace=tmp_path,
        max_rounds=2,
        run=run,
    )
    assert result.clean and result.rounds == 2
    assert "type mismatch" in result.history[0].issues[0].detail


def test_identical_issue_sets_stall_instead_of_burning_rounds(tmp_path: Path) -> None:
    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            return CommandResult(returncode=0, stdout=json.dumps(_packet()), stderr="")
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=5,
        run=run,
    )
    assert not result.clean and result.stalled and result.rounds == 2
    assert [record.fix_returncode for record in result.history] == [0, None]


def test_prompt_binds_producer_evidence(tmp_path: Path) -> None:
    prompts: list[str] = []

    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            packet = _packet(
                evidence_identity="sha256:evidence",
                repository_identity="sha256:repo",
                freshness={"state": "current"},
            )
            return CommandResult(returncode=0, stdout=json.dumps(packet), stderr="")
        prompts.append(input_data.decode())
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_until_clean(
        ["check"],
        ["ai", "--headless", "--prompt-file", "-"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=2,
        run=run,
    )
    assert not result.clean and result.stalled
    assert "evidence_identity=sha256:evidence" in prompts[0]
    assert "repository_identity=sha256:repo" in prompts[0]
    assert "freshness=current" in prompts[0]


def _count_runner(counts: list[int]):
    """Return a runner whose check reports ``counts`` issues per round."""

    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            index = min(state["round"], len(counts) - 1)
            state["round"] += 1
            packet = _packet(
                coverage={"excluded_files": {"parse-failed": counts[index]}},
                overlap={"files_skipped": 0, "files_unscanned": 0},
            )
            return CommandResult(returncode=0, stdout=json.dumps(packet), stderr="")
        return CommandResult(returncode=0, stdout="", stderr="")

    state = {"round": 0}
    return run


def test_target_issues_stops_clean_below_zero(tmp_path: Path) -> None:
    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=5,
        target_issues=2,
        run=_count_runner([3, 2, 0]),
    )
    assert result.clean and result.rounds == 2
    assert result.termination == "clean"
    assert result.best_round == 2


def test_stall_rounds_allows_one_plateau_then_stops(tmp_path: Path) -> None:
    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=10,
        stall_rounds=2,
        run=_count_runner([3, 2, 2, 2, 2]),
    )
    assert not result.clean and result.stalled
    assert result.termination == "stalled"
    assert result.rounds == 4  # Improves once, then two non-improving rounds.
    assert result.best_round == 2


def test_time_budget_stops_before_next_round(tmp_path: Path) -> None:
    ticks = iter([0.0, 100.0])

    def clock() -> float:
        return next(ticks, 100.0)

    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=5,
        max_seconds=10.0,
        clock=clock,
        run=_count_runner([3, 3, 3]),
    )
    assert not result.clean
    assert result.termination == "time-budget"
    assert result.rounds == 1


def test_best_round_tracks_lowest_issue_count(tmp_path: Path) -> None:
    result = verify_until_clean(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        workspace=tmp_path,
        max_rounds=3,
        stall_rounds=5,
        run=_count_runner([5, 2, 4]),
    )
    assert result.best_round == 2
    assert result.best_issues[0].count == 2
    assert result.termination == "max-rounds"


def test_directory_runs_loop_per_subdirectory_and_aggregates(tmp_path: Path) -> None:
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta").mkdir()
    (tmp_path / ".hidden").mkdir()

    def run(argv, *, cwd, env, input_data, timeout):
        if argv[0] == "check":
            packet = (
                _packet(
                    coverage={"excluded_files": {}},
                    overlap={"files_skipped": 0, "files_unscanned": 0},
                )
                if cwd.name == "alpha"
                else _packet()
            )
            return CommandResult(returncode=0, stdout=json.dumps(packet), stderr="")
        return CommandResult(returncode=0, stdout="", stderr="")

    result = verify_directory(
        ["check"],
        ["fix"],
        extract_navigation_profile_issues,
        directory=tmp_path,
        max_rounds=2,
        run=run,
    )
    payload = result.as_dict()
    assert payload["clean"] == 1 and payload["total"] == 2
    assert [repo["name"] for repo in payload["repos"]] == ["alpha", "beta"]
    assert payload["repos"][0]["result"]["clean"] is True
    assert payload["repos"][1]["result"]["termination"] == "stalled"


def test_directory_rejects_empty_and_missing(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no subdirectories"):
        verify_directory(
            ["check"],
            ["fix"],
            extract_navigation_profile_issues,
            directory=tmp_path,
            run=lambda *a, **k: CommandResult(returncode=0, stdout="{}", stderr=""),
        )
    with pytest.raises(ValueError, match="does not exist"):
        verify_directory(
            ["check"],
            ["fix"],
            extract_navigation_profile_issues,
            directory=tmp_path / "missing",
            run=lambda *a, **k: CommandResult(returncode=0, stdout="{}", stderr=""),
        )


def test_prompt_lists_each_issue() -> None:
    prompt = render_prompt(
        [CleanIssue(kind="excluded-files", count=1, detail="parse-failed: 1 file(s)")],
        check_argv=["hashmarks", "navigation-profile"],
        round_no=1,
    )
    assert "[excluded-files] parse-failed: 1 file(s)" in prompt
    assert "round 1" in prompt
