from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from oh_goon.repository_tooling import daily_regression as daily
from oh_goon.repository_tooling.pytest_execution_membership import (
    MEMBERSHIP_SCHEMA,
    ExecutionMembershipReceipt,
    ExecutionMembershipStore,
)
from oh_goon.repository_tooling.pytest_execution_report import execution_report_schema
from oh_goon.repository_tooling.pytest_member_selection import collect_native_pytest
from oh_goon.repository_tooling.pytest_process_environment import (
    resolve_pytest_invocation,
)

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
SLOT = "2026-10-30"


def _native(
    member: str = "test_case.py::test_behavior", *, outcome: str = "passed"
) -> dict[str, Any]:
    receipt = ExecutionMembershipReceipt(
        schema=MEMBERSHIP_SCHEMA,
        suite_identity="sha256:" + "b" * 64,
        execution_plan_identity="sha256:" + "c" * 64,
        execution_run_identity="sha256:" + "d" * 64,
        selected_membership_identity="sha256:" + "e" * 64,
        terminal_membership_identity="sha256:" + "e" * 64,
        selected=(member,),
        attempted=(member,),
        completed=(member,),
        passed=(member,) if outcome == "passed" else (),
        failed=(member,) if outcome == "failed" else (),
        non_passed=(member,) if outcome == "non_passed" else (),
        resumed=(),
        missing=(),
        duplicates=(),
        extras=(),
        attempt_records=(
            {
                "member": member,
                "status": "PASSED"
                if outcome == "passed"
                else "FAILED"
                if outcome == "failed"
                else "NON_PASSED",
                "pytest_outcomes": [
                    {
                        "nodeid": member,
                        "outcome": "PASSED"
                        if outcome == "passed"
                        else "FAILED"
                        if outcome == "failed"
                        else "SKIPPED",
                    }
                ],
            },
        ),
        retry_bisection_lineage=(),
        terminal_success=outcome == "passed",
        effective_pytest_outcomes=(
            {
                "member": member,
                "status": "PASSED"
                if outcome == "passed"
                else "FAILED"
                if outcome == "failed"
                else "NON_PASSED",
                "pytest_outcomes": [
                    {
                        "nodeid": member,
                        "outcome": "PASSED"
                        if outcome == "passed"
                        else "FAILED"
                        if outcome == "failed"
                        else "SKIPPED",
                    }
                ],
            },
        ),
    )
    return cast(
        dict[str, Any],
        json.loads(
            json.dumps(
                {
                    "schema": execution_report_schema(),
                    "granularity": "tests",
                    "marker": "not certification",
                    "status": "FAIL" if outcome == "failed" else "PASS",
                    "suite_timed_out": False,
                    "resume_enabled": False,
                    "reused_member_count": 0,
                    "source_identity": "sha256:" + "f" * 64,
                    "membership_receipt": receipt.as_dict(),
                    "native_collection": {
                        "root": ".",
                        "discovered": [member],
                        "deselected": [],
                    },
                }
            )
        ),
    )


def _owner(
    target: str, *, report: dict[str, Any] | None = None, code: int = 0
) -> dict[str, Any]:
    return daily.owner_result(
        target=target,
        sha=SHA,
        slot=SLOT,
        run_id=11,
        attempt=1,
        exit_code=code,
        native_report=report,
        requires_native_report=report is not None,
    )


def _aggregate(
    targets: list[str], rows: list[dict[str, Any]], job_result: str = "success"
) -> dict[str, Any]:
    return daily.aggregate_results(
        targets,
        rows,
        sha=SHA,
        slot=SLOT,
        run_id=11,
        attempt=1,
        job_result=job_result,
        mode="daily",
    )


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        ("2026-10-27T02:22:59+00:00", "2026-10-25"),
        ("2026-10-27T02:23:00+00:00", "2026-10-27"),
        ("2026-10-30T02:22:59+00:00", "2026-10-27"),
        ("2026-10-30T02:23:00+00:00", "2026-10-30"),
        ("2026-11-01T02:22:59+00:00", "2026-10-30"),
        ("2026-11-01T02:23:00+00:00", "2026-11-01"),
        ("2026-03-29T04:22:59+02:00", "2026-03-27"),
        ("2026-03-29T04:23:00+02:00", "2026-03-29"),
        ("2026-10-31T22:23:00-04:00", "2026-11-01"),
    ],
)
def test_daily_slot_uses_the_tuesday_friday_sunday_utc_schedule(
    instant: str, expected: str
) -> None:
    assert daily.daily_slot(datetime.fromisoformat(instant)) == expected


def _run(
    number: int,
    *,
    slot: str = SLOT,
    sha: str = SHA,
    conclusion: str = "success",
    status: str = "completed",
) -> dict[str, Any]:
    return {
        "id": number,
        "run_attempt": 1,
        "display_title": f"daily-full | {slot} | {sha}",
        "event": "workflow_dispatch",
        "head_sha": sha,
        "created_at": f"{slot}T02:24:{number:02d}Z",
        "updated_at": f"{slot}T04:00:00Z",
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/oh-goon/oh-goon/actions/runs/{number}",
    }


def test_catch_up_reuses_first_slot_attempt_even_if_main_advanced() -> None:
    first = _run(1, status="in_progress")
    current = _run(3, sha="b" * 40)
    assert (
        daily.existing_slot_attempt([current, _run(2), first], SLOT, current_run_id=3)
        == first
    )
    assert daily.existing_slot_attempt([current], SLOT, current_run_id=3) is None
    assert daily.existing_slot_attempt([current, first], SLOT, current_run_id=1) is None
    assert daily.existing_slot_attempt([first], "2026-10-31", current_run_id=3) is None


def _prepare_campaign(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]],
    current: dict[str, Any],
    *,
    mode: str = "daily",
    slot: str = "",
    source_sha: str | None = None,
) -> dict[str, Any]:
    monkeypatch.setattr(daily, "campaign_runs", lambda repository: rows)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", str(current["run_attempt"]))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))
    output = tmp_path / "admission.json"
    assert (
        daily.main(
            [
                "prepare",
                "--repository",
                "oh-goon/oh-goon",
                "--mode",
                mode,
                "--slot",
                slot,
                "--sha",
                source_sha or current["head_sha"],
                "--run-id",
                str(current["id"]),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    return cast(dict[str, Any], json.loads(output.read_text()))


@pytest.mark.parametrize(
    ("mode", "title_slot", "created_at", "slot", "expected"),
    [
        ("daily", "scheduled", "2026-10-28T02:22:59Z", "", "2026-10-27"),
        ("daily", "scheduled", "2026-10-28T02:23:00Z", "", "2026-10-28"),
        ("daily", "latest-slot", "2026-10-28T02:23:00Z", "", "2026-10-27"),
        ("daily", "2026-10-29", "2026-10-30T04:00:00Z", "2026-10-29", "2026-10-29"),
        ("release", "scheduled", "2026-10-28T02:23:00Z", "", "2026-10-28"),
        ("release", "2026-10-29", "2026-10-30T04:00:00Z", "2026-10-29", "2026-10-29"),
    ],
)
def test_prepare_preserves_run_title_and_explicit_slot_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    title_slot: str,
    created_at: str,
    slot: str,
    expected: str,
) -> None:
    current = _run(2, status="in_progress") | {
        "display_title": f"{mode}-full | {title_slot} | {SHA}",
        "created_at": created_at,
    }
    rows = [current]
    if mode == "release":
        rows.append(_run(1, slot=expected))
    result = _prepare_campaign(
        tmp_path, monkeypatch, rows, current, mode=mode, slot=slot
    )
    assert result["slot"] == expected
    assert result["kind"] == "admission"
    assert result["existing_attempt"] is None


@pytest.mark.parametrize("reuse_original", (False, True))
def test_prepare_coalesces_new_title_with_legacy_attempt_and_keeps_rerun_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reuse_original: bool
) -> None:
    legacy = _run(1, slot="2026-10-27") | {
        "display_title": f"daily-full | scheduled | {SHA}",
        "event": "schedule",
        "run_attempt": 2,
    }
    current_sha = "b" * 40
    current = _run(2, slot="2026-10-29", sha=current_sha) | {
        "display_title": f"daily-full | latest-slot | {current_sha}",
    }
    selected = legacy if reuse_original else current
    result = _prepare_campaign(tmp_path, monkeypatch, [current, legacy], selected)
    assert result["slot"] == "2026-10-27"
    assert result["run"] is reuse_original
    assert result["existing_attempt"] == (None if reuse_original else legacy)
    assert (result["sha"], result["attempt"]) == (
        selected["head_sha"],
        selected["run_attempt"],
    )


def test_dated_older_ref_catch_up_coalesces_existing_latest_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = "2026-10-27"
    prior_sha = "b" * 40
    prior = _run(1, slot="2026-10-29", sha=prior_sha) | {
        "display_title": f"daily-full | latest-slot | {prior_sha}",
    }
    catch_up = _run(2, sha="c" * 40) | {
        "display_title": f"daily-full | {slot} | {SHA}",
    }
    result = _prepare_campaign(
        tmp_path, monkeypatch, [catch_up, prior], catch_up, slot=slot, source_sha=SHA
    )
    assert result["kind"] == "coalesced" and result["run"] is False
    assert (result["slot"], result["sha"]) == (slot, SHA)
    assert result["existing_attempt"] == prior


def test_native_failure_can_have_complete_coverage_but_never_satisfies_daily() -> None:
    passed = _native()
    assert daily.native_membership(passed)[:2] == (True, True)
    failed = _native(outcome="failed")
    assert daily.native_membership(failed)[:2] == (True, False)
    skipped = _native(outcome="non_passed")
    assert daily.native_membership(skipped)[:2] == (True, False)
    result = _aggregate(
        ["native-tests"], [_owner("native-tests", report=failed, code=1)], "failure"
    )
    assert result["coverage_complete"] is True
    assert result["status"] == "FAIL"


@pytest.mark.parametrize(
    "damage",
    (
        "missing",
        "duplicates",
        "extras",
        "overlap",
        "timeout",
        "foreign-pass",
        "unreported",
    ),
)
def test_native_receipt_gaps_or_previous_pass_cannot_become_daily_success(
    damage: str,
) -> None:
    report = _native()
    assert daily.native_membership(report)[:2] == (True, True)
    if damage == "timeout":
        report["suite_timed_out"] = True
    elif damage == "foreign-pass":
        report["resume_enabled"] = True
    elif damage == "overlap":
        report["membership_receipt"]["effective_pytest_outcomes"] *= 2
    elif damage == "unreported":
        report["membership_receipt"]["effective_pytest_outcomes"][0]["pytest_outcomes"][
            0
        ]["outcome"] = "UNREPORTED"
    else:
        report["membership_receipt"][damage] = ["unaccounted-member"]
    if damage in {"foreign-pass", "overlap"}:
        with pytest.raises(ValueError):
            daily.native_membership(report)
    else:
        assert daily.native_membership(report)[1] is False


@pytest.mark.parametrize(
    "damage", ("missing", "duplicate", "extra", "sha", "attempt", "contradiction")
)
def test_aggregate_requires_one_exact_result_per_admitted_owner(damage: str) -> None:
    rows = [_owner("first"), _owner("second")]
    assert _aggregate(["first", "second"], rows)["status"] == "PASS"
    changed = deepcopy(rows)
    if damage == "missing":
        result = _aggregate(["first", "second"], changed[:1])
        assert result["status"] == "INCOMPLETE" and result["missing_owners"] == [
            "second"
        ]
        return
    if damage == "duplicate":
        changed.append(changed[0])
    elif damage == "extra":
        changed.append(_owner("third"))
    elif damage == "contradiction":
        changed[0]["exit_code"] = 7
    else:
        changed[0][damage] = "b" * 40 if damage == "sha" else 2
    with pytest.raises(ValueError, match="identity, partition or schema"):
        _aggregate(["first", "second"], changed)


@pytest.mark.parametrize("job_result", ("failure", "cancelled", "skipped"))
def test_matrix_failure_cancellation_or_skip_is_nonqualifying(job_result: str) -> None:
    rows = [_owner("first")]
    assert _aggregate(["first"], rows)["status"] == "PASS"
    assert _aggregate(["first"], rows, job_result)["status"] != "PASS"


@pytest.mark.parametrize(
    "artifact", ("missing", "partial", "malformed", "missing-native")
)
def test_campaign_preserves_missing_owners_but_rejects_invalid_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact: str
) -> None:
    downloads: list[str] = []

    def download(repository: str, run_id: int, name: str, directory: Path) -> bool:
        assert repository == "oh-goon/oh-goon" and run_id == 11
        downloads.append(name)
        if name == "full-owner-interrupted-1":
            if artifact == "missing":
                return False
            directory.mkdir()
            (directory / "native-host.json").write_text("{}")
            if artifact == "malformed":
                (directory / "owner.json").write_text("{")
            elif artifact == "missing-native":
                (directory / "owner.json").write_text(
                    json.dumps(_owner("interrupted", report=_native()))
                )
            return True
        assert name == "full-owner-completed-1"
        directory.mkdir()
        (directory / "owner.json").write_text(json.dumps(_owner("completed")))
        return True

    monkeypatch.setattr(daily, "_download", download)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    output = tmp_path / "campaign.json"
    exit_code = daily.main(
        [
            "aggregate",
            "--repository",
            "oh-goon/oh-goon",
            "--mode",
            "daily",
            "--sha",
            SHA,
            "--slot",
            SLOT,
            "--run-id",
            "11",
            "--attempt",
            "1",
            "--targets",
            json.dumps(["interrupted", "completed"]),
            "--job-result",
            "cancelled",
            "--hosted-example-result",
            "success",
            "--output",
            str(output),
        ]
    )

    if artifact in {"malformed", "missing-native"}:
        assert exit_code == 2
        assert not output.exists()
        assert not summary.exists()
        return

    assert exit_code == 1
    result = json.loads(output.read_text())
    assert result["status"] == "INCOMPLETE"
    assert result["coverage_complete"] is False
    assert result["missing_owners"] == ["interrupted"]
    assert result["owners"] == [_owner("completed")]
    assert downloads == ["full-owner-interrupted-1", "full-owner-completed-1"]
    assert "Missing owners: interrupted" in summary.read_text()


def test_latest_red_is_fresh_and_old_green_stays_separate() -> None:
    previous = _run(1, slot="2026-10-27")
    latest = _run(2, conclusion="failure")
    green = {
        **_aggregate(["first"], [_owner("first")]),
        "run_id": 1,
        "slot": "2026-10-27",
    }
    red = {
        **_aggregate(["first"], [_owner("first", code=1)], "failure"),
        "run_id": 2,
        "coverage_complete": True,
        "status": "FAIL",
        "completed_at": "2026-10-30T04:00:00Z",
    }
    result = daily.health_summary(
        [latest, previous], [red, green], now=datetime(2026, 10, 30, 15, tzinfo=UTC)
    )
    assert result["stale"] is False and result["missed_slot"] is False
    assert result["health"] == "FAIL"
    assert result["latest_complete"]["run_id"] == 2
    assert result["last_green"]["run_id"] == 1


def test_new_incomplete_attempt_cannot_hide_behind_a_recent_green() -> None:
    previous = _run(1, slot="2026-10-27")
    latest = _run(2, conclusion="cancelled")
    green = {
        **_aggregate(["first"], [_owner("first")]),
        "run_id": 1,
        "slot": "2026-10-27",
    }
    result = daily.health_summary(
        [latest, previous], [green], now=datetime(2026, 10, 30, 15, tzinfo=UTC)
    )
    assert result["latest_attempt_state"] == "INCOMPLETE"
    assert result["latest_complete"]["run_id"] == 1
    assert result["last_green"]["run_id"] == 1
    assert result["stale"] is True and result["missed_slot"] is False


@pytest.mark.parametrize(
    ("now", "expected_slot", "missed_slot", "stale"),
    [
        ("2026-10-30T02:22:59Z", "2026-10-27", False, False),
        ("2026-10-30T02:23:00Z", "2026-10-30", True, False),
        ("2026-10-30T14:22:59Z", "2026-10-30", True, False),
        ("2026-10-30T14:23:00Z", "2026-10-30", True, True),
    ],
)
def test_scheduled_receipt_stays_fresh_until_the_following_slots_grace_expires(
    now: str, expected_slot: str, missed_slot: bool, stale: bool
) -> None:
    tuesday = _run(1, slot="2026-10-27") | {
        "display_title": f"daily-full | scheduled | {SHA}",
        "event": "schedule",
    }
    green = {
        **_aggregate(["first"], [_owner("first")]),
        "run_id": 1,
        "slot": "2026-10-27",
    }
    result = daily.health_summary([tuesday], [green], now=datetime.fromisoformat(now))
    assert result["expected_slot"] == expected_slot
    assert result["missed_slot"] is missed_slot
    assert result["stale"] is stale


@pytest.mark.parametrize(
    ("other_slot", "now"),
    [
        ("2026-10-29", "2026-10-30T05:00:00Z"),
        ("2026-10-27", "2026-10-30T15:00:00Z"),
        ("2026-11-01", "2026-10-30T15:00:00Z"),
    ],
)
@pytest.mark.parametrize("current_receipt", (False, True))
def test_recent_other_slot_receipt_does_not_determine_scheduled_slot_freshness(
    other_slot: str, now: str, current_receipt: bool
) -> None:
    other = _run(1, slot=other_slot) | {
        "created_at": "2026-10-30T04:20:00Z",
        "updated_at": "2026-10-30T04:40:00Z",
    }
    current = _run(2) | {
        "display_title": f"daily-full | latest-slot | {SHA}",
        "event": "schedule",
    }
    green = _aggregate(["first"], [_owner("first")])
    receipts = [green | {"run_id": 1, "slot": other_slot}]
    if current_receipt:
        receipts.append(green | {"run_id": 2})

    result = daily.health_summary(
        [current, other], receipts, now=datetime.fromisoformat(now)
    )
    assert result["latest_complete"]["run_id"] == 1
    assert result["expected_slot"] == SLOT
    assert result["missed_slot"] is False
    assert result["stale"] is not current_receipt


def test_completion_freshness_uses_actions_time_and_rerun_attempt_time() -> None:
    previous = _run(1, slot="2026-10-28")
    green = {
        **_aggregate(["first"], [_owner("first")]),
        "run_id": 1,
        "slot": "2026-10-28",
        "completed_at": "2030-01-01T00:00:00Z",
    }
    current = _run(2, status="in_progress")
    rerun = {
        **previous,
        "run_attempt": 2,
        "status": "in_progress",
        "run_started_at": "2026-10-30T05:00:00Z",
    }
    result = daily.health_summary(
        [current, previous], [green], now=datetime(2026, 10, 30, 6, tzinfo=UTC)
    )
    assert result["stale"] is True
    assert result["latest_complete"]["completed_at"] == previous["updated_at"]
    assert (
        daily.health_summary(
            [current, rerun], [], now=datetime(2026, 10, 30, 6, tzinfo=UTC)
        )["latest_attempt"]["id"]
        == 1
    )
    incomplete = {**_aggregate(["first"], []), "run_id": 2}
    result = daily.health_summary(
        [current | {"status": "completed"}, previous],
        [green, incomplete],
        now=datetime(2026, 10, 30, 6, tzinfo=UTC),
    )
    assert result["latest_attempt_state"] == "INCOMPLETE"


@pytest.mark.process
@pytest.mark.parametrize("qualified", (False, True))
def test_nested_native_make_cannot_inherit_parent_report_destinations(
    tmp_path: Path, qualified: bool
) -> None:
    if shutil.which("make") is None:
        pytest.skip("native Make is unavailable")
    nested = tmp_path / "Makefile"
    nested.write_text(
        'check:\n\t@test -z "$$OH_GOON_PYTEST_REPORT_PATH"\n'
        '\t@test -z "$$OH_GOON_PYTHON_PROJECT_REPORT_DIRECTORY"\n'
        '\t@test -z "$$OH_GOON_VITEST_JSON_REPORT"\n'
        '\t@test "$$PYTEST_REPORT_PATH" = caller-owned-value\n',
        encoding="utf-8",
    )
    case = tmp_path / "test_nested_make.py"
    case.write_text(
        "import subprocess\n"
        "def test_nested():\n"
        f"    subprocess.run(['make', '--no-print-directory', '-s', '-f', {str(nested)!r}], check=True)\n",
        encoding="utf-8",
    )
    config = tmp_path / "pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")
    report = tmp_path / "parent.json"
    command = [
        sys.executable,
        "-m",
        "oh_goon.repository_tooling.test_batches",
        str(case),
        "--pytest-config",
        str(config),
        "--granularity",
        "tests",
        "--workers",
        "1",
        "--batch-size",
        "1",
        "--batch-timeout",
        "20",
        "--report-path",
        str(report),
    ]
    if qualified:
        command.append("--qualified")
    for controls in (
        {},
        {
            "OH_GOON_PYTEST_REPORT_PATH": str(report),
            "OH_GOON_PYTHON_PROJECT_REPORT_DIRECTORY": str(tmp_path / "project-proof"),
            "OH_GOON_VITEST_JSON_REPORT": str(tmp_path / "vitest.json"),
        },
    ):
        result = subprocess.run(
            command,
            cwd=ROOT,
            env={**os.environ, "PYTEST_REPORT_PATH": "caller-owned-value", **controls},
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (
            json.loads(report.read_text())["membership_receipt"]["terminal_success"]
            is True
        )


def _plan() -> list[str]:
    result = subprocess.run(
        ["make", "--no-print-directory", "-s", "release-check-plan"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return cast(list[str], json.loads(result.stdout))


def test_complete_tooling_make_uses_qualified_native_case_scheduling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oh_goon.repository_tooling.pytest_batch_cli import parse_batch_args

    # This observation concerns Make defaults. An enclosing owner's
    # command-line marker is inherited via MAKEFLAGS by recursive Make.
    for name in (
        "MAKEFLAGS",
        "MAKEOVERRIDES",
        "MFLAGS",
        "TOOLING_COMPLETE_TEST_MARKER",
    ):
        monkeypatch.delenv(name, raising=False)
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "test-tooling-complete"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    command = shlex.split(result.stdout)
    entrypoint = command.index("backend/.venv/bin/oh-goon-test-batches")
    monkeypatch.setattr(sys, "argv", command[entrypoint:])
    _, arguments = parse_batch_args()
    assert arguments.paths == [Path("scripts/tests")]
    assert arguments.qualified and arguments.pytest_config == Path(
        "backend/pyproject.toml"
    )
    assert arguments.granularity == "tests" and arguments.batch_size == 64
    assert arguments.workers == 2
    assert arguments.batch_timeout == 180 and arguments.suite_timeout == 1800
    assert arguments.marker == "not certification" and not arguments.member_timeouts


@pytest.mark.process
def test_native_make_continues_independent_full_owners_after_failure(
    tmp_path: Path,
) -> None:
    make = shutil.which("make")
    if make is None:
        pytest.skip("native Make is unavailable")
    targets = _plan()
    fixture = tmp_path / "Makefile"
    events = tmp_path / "events"

    def run(fail_first: bool) -> subprocess.CompletedProcess[str]:
        fixture.write_text(
            f"include {ROOT / 'Makefile'}\n"
            + "backend-lock-check frontend-lock-check check-frontend theme-contrast:\n\t@:\n"
            + "".join(
                f"{target}:\n\t@printf '%s\\n' '{target}' >> '{events}'\n"
                + ("\t@exit 7\n" if fail_first and index == 0 else "")
                for index, target in enumerate(targets)
            ),
            encoding="utf-8",
        )
        return subprocess.run(
            [
                make,
                "--no-print-directory",
                "-f",
                str(fixture),
                "release-check",
                f"MAKE={make} --no-print-directory -f {fixture}",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=10,
        )

    baseline = run(False)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    assert events.read_text().splitlines() == targets
    events.unlink()
    assert run(True).returncode != 0
    assert events.read_text().splitlines() == targets


@pytest.mark.process
def test_native_report_projects_fresh_discovery_after_rename_and_addition(
    tmp_path: Path,
) -> None:
    case = tmp_path / "test_original.py"
    case.write_text("def test_first(): assert True\n", encoding="utf-8")
    config = tmp_path / "pytest.ini"
    config.write_text("[pytest]\nmarkers = slow: exhaustive\n", encoding="utf-8")

    def run(number: int) -> dict[str, Any]:
        report = tmp_path / f"report-{number}.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "oh_goon.repository_tooling.test_batches",
                str(tmp_path),
                "--pytest-config",
                str(config),
                "--granularity",
                "tests",
                "--workers",
                "1",
                "--batch-size",
                "4",
                "--batch-timeout",
                "20",
                "--marker",
                "not slow",
                "--report-path",
                str(report),
            ],
            cwd=ROOT,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return cast(dict[str, Any], json.loads(report.read_text()))

    first = run(1)
    assert first["native_collection"]["root"] == "."
    assert first["native_collection"]["discovered"] == [f"{case}::test_first"]
    case.rename(tmp_path / "test_renamed.py")
    added = tmp_path / "test_added.py"
    added.write_text(
        "import pytest\n@pytest.mark.slow\ndef test_daily(): assert True\n",
        encoding="utf-8",
    )
    second = run(2)
    assert set(second["native_collection"]["discovered"]) == {
        f"{tmp_path / 'test_renamed.py'}::test_first",
        f"{added}::test_daily",
    }
    assert second["native_collection"]["deselected"] == [f"{added}::test_daily"]
    assert second["membership_receipt"]["resumed"] == []


@pytest.mark.process
def test_original_pytest_observer_retains_each_native_outcome_category(
    tmp_path: Path,
) -> None:
    case = tmp_path / "test_native_outcomes.py"
    case.write_text(
        "import pytest\n"
        "def test_pass(): assert True\n"
        "def test_fail(): assert False\n"
        "@pytest.mark.skip(reason='native unavailable')\n"
        "def test_skip(): assert False\n"
        "@pytest.mark.xfail(reason='expected', strict=False)\n"
        "def test_xfail(): assert False\n"
        "@pytest.mark.xfail(reason='stale', strict=False)\n"
        "def test_xpass(): assert True\n",
        encoding="utf-8",
    )
    report = tmp_path / "native.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "oh_goon.repository_tooling.test_batches",
            str(case),
            "--granularity",
            "tests",
            "--workers",
            "1",
            "--batch-size",
            "8",
            "--batch-timeout",
            "20",
            "--pytest-arg=--maxfail=0",
            "--marker",
            "",
            "--report-path",
            str(report),
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    native = json.loads(report.read_text())
    records = native["membership_receipt"]["attempt_records"]
    assert {
        item["outcome"] for row in records for item in row.get("pytest_outcomes", [])
    } == {
        "PASSED",
        "FAILED",
        "SKIPPED",
        "XFAILED",
        "XPASSED",
    }
    complete, satisfied, counts = daily.native_membership(native)
    assert complete and not satisfied
    assert counts["passed"] == 1 and counts["failed"] == 1 and counts["non_passed"] == 3


def test_daily_workflow_has_one_unfiltered_frozen_campaign_and_independent_owners() -> (
    None
):
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-validation.yml").read_text()
    )
    assert workflow["on"]["schedule"] == [{"cron": "23 2 * * 0,2,5"}]
    assert set(workflow["on"]) == {"schedule", "workflow_dispatch"}
    assert workflow["concurrency"]["cancel-in-progress"] is False
    caller = workflow["jobs"]["full-regression"]
    assert caller["uses"] == "./.github/workflows/portable-checks.yml"
    assert caller["with"] == {
        key: "${{ needs.campaign.outputs." + key + " }}"
        for key in ("sha", "targets", "slot")
    }
    portable = yaml.safe_load((ROOT / caller["uses"]).read_text())
    assert portable["on"]["workflow_call"]["inputs"]["fast"]["default"] is False
    assert portable["permissions"] == {"contents": "read"}
    job = portable["jobs"]["full-regression"]
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["max-parallel"] == "${{ inputs.fast && 7 || 1 }}"
    assert job["strategy"]["matrix"]["target"] == "${{ fromJSON(inputs.targets) }}"
    assert job["env"]["CHECK_PYTEST_MARKER"] == "not certification"
    assert job["env"]["PYTEST_RESUME"] == ""
    assert "maxfail" not in job["env"]["PYTEST_ADDOPTS"]
    checkout = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["ref"] == "${{ inputs.sha }}"
    result = workflow["jobs"]["result"]
    assert result["if"].startswith("always()")
    assert "needs.full-regression.result" in json.dumps(result)
    assert _plan() and len(set(_plan())) == len(_plan())


def test_campaign_uses_selected_source_and_current_catch_up_controller() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-validation.yml").read_text()
    )
    campaign = workflow["jobs"]["campaign"]
    steps = campaign["steps"]
    source, controller = [
        step for step in steps if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert source["with"]["ref"] == "${{ inputs.ref || github.sha }}"
    assert controller["with"]["ref"] == "${{ github.sha }}"
    source_path, controller_path = source["with"]["path"], controller["with"]["path"]
    assert source_path != controller_path
    metadata_root, selected_controller = controller["if"].split(" == ", 1)
    assert metadata_root.startswith("env.") and selected_controller == repr(
        controller_path
    )
    controller_selection = campaign["env"][metadata_root.removeprefix("env.")]
    assert "inputs.mode == 'daily'" in controller_selection
    assert "inputs.ref != ''" in controller_selection
    assert "inputs.ref != github.sha" in controller_selection
    bound_source = next(step for step in steps if step.get("id") == "source")
    admit = next(step for step in steps if step.get("id") == "admit")
    plan = next(step for step in steps if step.get("id") == "plan")
    assert bound_source["working-directory"] == plan["working-directory"] == source_path
    assert bound_source["env"]["REQUESTED_SOURCE_SHA"] == source["with"]["ref"]
    assert admit["env"]["FROZEN_SOURCE_SHA"] == "${{ steps.source.outputs.sha }}"


def test_full_workflow_prepares_node_and_frontend_packages_for_their_owners() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/portable-checks.yml").read_text()
    )
    job = workflow["jobs"]["full-regression"]
    node_setup = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    frontend_install = next(
        step for step in job["steps"] if step.get("run") == "make frontend-install"
    )
    install_condition = frontend_install["if"]
    env_reference, expected = install_condition.split(" == ", 1)
    assert env_reference.startswith("env.") and expected == "'true'"
    frontend_owners = job["env"][env_reference.removeprefix("env.")]
    assert '"test-cross-owner-integration"' in frontend_owners
    assert '"release-locks-check"' not in frontend_owners
    assert '"check-generated"' not in frontend_owners
    node_conditions = node_setup["if"].split(" || ")
    assert install_condition in node_conditions
    assert "matrix.target == 'release-locks-check'" in node_conditions
    assert "check-generated" not in node_setup["if"]
    assert job["steps"].index(node_setup) < job["steps"].index(frontend_install)


def test_effective_native_projection_keeps_interrupted_history_without_overriding_unique_pass(
    tmp_path: Path,
) -> None:
    report = _native()
    member = report["membership_receipt"]["selected"][0]
    store = ExecutionMembershipStore(
        tmp_path / "native",
        suite_identity="suite",
        execution_plan_identity="plan",
        run_identity="run",
    )
    store.record_terminal(
        member,
        attempt_identity="old-interrupted",
        observed_batch_identity="coarse",
        status="FAILED",
        pytest_outcomes=[{"nodeid": member, "outcome": "UNREPORTED"}],
    )
    store.record_terminal(
        member,
        attempt_identity="accepted",
        observed_batch_identity="refined",
        status="PASSED",
        pytest_outcomes=[{"nodeid": member, "outcome": "PASSED"}],
    )
    receipt, _ = store.finalize(
        selected=(member,), resumed=(), suite_passed=True, recovery_lineage=()
    )
    assert receipt.terminal_success is True
    assert receipt.failed == receipt.passed == (member,)
    assert len(receipt.attempt_records) == 2
    assert receipt.effective_pytest_outcomes[0]["attempt_identity"] == "accepted"
    report["membership_receipt"] = json.loads(json.dumps(receipt.as_dict()))
    assert daily.native_membership(report)[:2] == (True, True)
    report["membership_receipt"]["effective_pytest_outcomes"][0]["pytest_outcomes"][0][
        "outcome"
    ] = "XPASSED"
    assert daily.native_membership(report)[1] is False


@pytest.mark.process
def test_native_exit_zero_xpass_is_not_daily_pass(tmp_path: Path) -> None:
    case = tmp_path / "test_xpass.py"
    case.write_text(
        "import pytest\n@pytest.mark.xfail(reason='stale', strict=False)\ndef test_unexpected(): assert True\n",
        encoding="utf-8",
    )
    report = tmp_path / "native.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "oh_goon.repository_tooling.test_batches",
            str(case),
            "--granularity",
            "tests",
            "--batch-size",
            "1",
            "--workers",
            "1",
            "--batch-timeout",
            "20",
            "--marker",
            "",
            "--report-path",
            str(report),
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    native = json.loads(report.read_text())
    assert (
        native["status"] == "PASS"
        and native["membership_receipt"]["terminal_success"] is True
    )
    assert daily.native_membership(native)[:2] == (True, False)


def test_daily_slot_cannot_reinterpret_a_naive_clock_in_the_host_timezone() -> None:
    with pytest.raises(ValueError, match="explicit timezone"):
        daily.daily_slot(datetime(2026, 10, 30, 2, 23))


@pytest.mark.process
def test_full_native_discovery_retains_daily_and_slow_as_distinct_cadences(
    tmp_path: Path,
) -> None:
    case = tmp_path / "test_cadence.py"
    case.write_text(
        "import pytest\ndef test_fast(): pass\n@pytest.mark.daily\ndef test_journey(): pass\n@pytest.mark.slow\ndef test_exhaustive(): pass\n@pytest.mark.certification\ndef test_privileged(): pass\n",
        encoding="utf-8",
    )
    invocation = resolve_pytest_invocation(
        pytest_config=ROOT / "backend/pyproject.toml"
    )
    full = collect_native_pytest(
        (case,), marker="not certification", timeout=20, invocation=invocation
    )
    selected = collect_native_pytest(
        (case,),
        marker="not certification and not daily and not slow",
        timeout=20,
        invocation=invocation,
    )
    assert {row["selector"].split("::")[-1] for row in full.selected} == {
        "test_fast",
        "test_journey",
        "test_exhaustive",
    }
    assert {row["selector"].split("::")[-1] for row in selected.selected} == {
        "test_fast"
    }


@pytest.mark.parametrize(
    "damage",
    ("missing", "added", "duplicate", "unexplained-exclusion", "cadence", "root"),
)
def test_native_collection_must_match_the_original_execution_membership(
    damage: str,
) -> None:
    report = _native()
    assert daily.native_collection_instances(report)[0] == {
        "./test_case.py::test_behavior"
    }
    if damage == "missing":
        report["native_collection"]["discovered"] = []
    elif damage == "added":
        report["native_collection"]["discovered"].append("test_other.py::test_added")
    elif damage == "duplicate":
        report["native_collection"]["discovered"] *= 2
    elif damage == "unexplained-exclusion":
        report["native_collection"]["deselected"] = ["test_other.py::test_added"]
    elif damage == "cadence":
        report["marker"] = "not certification and not daily"
    else:
        report["native_collection"]["root"] = "../foreign"
    with pytest.raises(ValueError):
        daily.native_collection_instances(report)


@pytest.mark.process
@pytest.mark.parametrize(
    ("revision", "slot", "allowed"),
    [(SHA, SLOT, True), ("main", SLOT, False), (SHA, "2026-02-30", False)],
)
def test_campaign_rejects_invalid_exact_inputs_before_checkout(
    tmp_path: Path, revision: str, slot: str, allowed: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("native Bash unavailable")
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-validation.yml").read_text()
    )
    steps = workflow["jobs"]["campaign"]["steps"]
    script = steps[0]["run"]
    assert steps[1]["uses"].startswith("actions/checkout@")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env={"PATH": os.defpath, "CAMPAIGN_REF": revision, "CAMPAIGN_SLOT": slot},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert (result.returncode == 0) is allowed, result.stdout + result.stderr


def test_changed_source_never_qualifies_or_rewrites_native_owner_exit() -> None:
    valid = _owner("native-tests", report=_native())
    assert valid["satisfied"] is True
    changed = daily.owner_result(
        target="native-tests",
        sha=SHA,
        slot=SLOT,
        run_id=11,
        attempt=1,
        exit_code=0,
        native_report=_native(),
        requires_native_report=True,
        source_status="CHANGED",
    )
    assert changed["exit_code"] == 0
    assert changed["coverage_complete"] is False and changed["satisfied"] is False


def _project_evidence(tmp_path: Path) -> Path:
    projects = []
    for name in ("iris", "orders"):
        file = name + ".junit.xml"
        (tmp_path / file).write_text(
            '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="app" name="test_native"/></testsuite></testsuites>',
            encoding="utf-8",
        )
        projects.append(
            {
                "name": name,
                "junit_file": file,
                "sync_exit_code": 0,
                "pytest_exit_code": 0,
                "phase": "COMPLETE",
                "process_cleanup": "VERIFIED",
            }
        )
    path = tmp_path / "summary.json"
    path.write_text(
        json.dumps(
            {
                "schema": "oh-goon.python-project-checks/v1",
                "projects": projects,
                "cleanup": "VERIFIED",
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "damage",
    (
        "missing",
        "zero",
        "unstarted",
        "cleanup",
        "skipped",
        "counter",
        "contradiction",
        "traversal",
    ),
)
def test_native_project_junit_and_full_owner_context_are_both_required(
    tmp_path: Path, damage: str
) -> None:
    path = _project_evidence(tmp_path)
    assert daily.project_test_evidence(path)[:2] == (True, True)
    summary = json.loads(path.read_text())
    xml = tmp_path / "iris.junit.xml"
    if damage == "missing":
        xml.unlink()
    elif damage == "zero":
        xml.write_text(
            '<testsuites><testsuite tests="0" failures="0" errors="0" skipped="0"/></testsuites>'
        )
    elif damage == "unstarted":
        summary["projects"][0]["phase"] = "UNSTARTED"
    elif damage == "cleanup":
        summary["cleanup"] = "INCOMPLETE"
    elif damage in {"skipped", "counter"}:
        xml.write_text(
            f'<testsuites><testsuite tests="1" failures="0" errors="0" skipped="{1 if damage == "skipped" else 0}"><testcase classname="app" name="test_native"><skipped type="pytest.xfail"/></testcase></testsuite></testsuites>'
        )
    elif damage == "traversal":
        summary["projects"][0]["junit_file"] = "../foreign.xml"
    else:
        summary["projects"][0]["phase"] = "PYTEST_FAILED"
    path.write_text(json.dumps(summary))
    if damage in {"counter", "contradiction", "traversal"}:
        with pytest.raises(ValueError):
            daily.project_test_evidence(path)
    else:
        assert daily.project_test_evidence(path)[1] is False


@pytest.mark.process
@pytest.mark.parametrize("case", ("pass", "failure", "unknown", "source-change"))
def test_github_shell_records_failure_and_refuses_unknown_or_changed_source(
    tmp_path: Path, case: str
) -> None:
    git, bash = shutil.which("git"), shutil.which("bash")
    if git is None or bash is None:
        pytest.skip("native Git and Bash required")
    workspace, tools, runner = (
        tmp_path / "workspace",
        tmp_path / "tools",
        tmp_path / "runner",
    )
    for directory in (workspace, tools, runner):
        directory.mkdir()
    evidence = runner / "full-owner"
    evidence.mkdir(mode=0o700)
    environment = {
        "PATH": str(tools) + os.pathsep + os.defpath,
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run([git, "init", "-q", str(workspace)], env=environment, check=True)
    subprocess.run(
        [
            git,
            "-C",
            str(workspace),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        env=environment,
        check=True,
    )
    sha = subprocess.check_output(
        [git, "-C", str(workspace), "rev-parse", "HEAD"], env=environment, text=True
    ).strip()
    events = tmp_path / "events"
    for name in ("make", "uv"):
        tool = tools / name
        tool.write_text(
            '#!/bin/sh\nprintf "%s:%s\\n" "${0##*/}" "$*" >> "$EVENTS"\nif [ "${0##*/}" = make ]; then\n if [ "$SOURCE_CHANGE" = 1 ]; then touch changed.txt; fi\n exit "$MAKE_STATUS"\nfi\n',
            encoding="utf-8",
        )
        tool.chmod(0o755)
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/portable-checks.yml").read_text()
    )
    script = next(
        step["run"]
        for step in workflow["jobs"]["full-regression"]["steps"]
        if step.get("id") == "owner"
    )
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=workspace,
        env={
            **environment,
            "FROZEN_SHA": sha,
            "FULL_TARGET": "unknown" if case == "unknown" else "architecture",
            "RUNNER_TEMP": str(runner),
            "FULL_OWNER_EVIDENCE": str(evidence),
            "FULL_SLOT": SLOT,
            "GITHUB_RUN_ID": "11",
            "GITHUB_RUN_ATTEMPT": "1",
            "MAKE_STATUS": "7" if case == "failure" else "0",
            "SOURCE_CHANGE": "1" if case == "source-change" else "0",
            "EVENTS": str(events),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert (
        result.returncode
        == {"pass": 0, "failure": 7, "unknown": 2, "source-change": 2}[case]
    ), result.stdout + result.stderr
    if case == "unknown":
        assert not events.exists()
    else:
        trace = events.read_text()
        assert "uv:run" in trace
        assert f"--exit-code {'7' if case == 'failure' else '0'}" in trace
        assert (
            f"--source-status {'CHANGED' if case == 'source-change' else 'VERIFIED'}"
            in trace
        )


@pytest.mark.process
def test_fast_gate_binds_reused_receipts_to_native_scope_and_source(
    tmp_path: Path,
) -> None:
    from oh_goon.repository_tooling.release.package_slim import (
        canonical_source_identity,
    )

    candidate = tmp_path / "candidate"
    candidate.mkdir()
    source = candidate / "README.md"
    source.write_text("first\n")
    target = "test-execution-fast"
    trusted = tmp_path / "trusted-base"
    trusted.mkdir()
    (trusted / "Makefile").write_text(
        f"{target}:\n\t.venv/bin/oh-goon-test-batches --marker 'not slow' test_case.py\n"
    )
    directory = tmp_path / "receipts" / ("fast-owner-" + target)
    directory.mkdir(parents=True)
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    gate = workflow["jobs"]["merge-gate"]
    step = next(
        s for s in gate["steps"] if "TARGETS" in s.get("env", {}) and "SLOT" in s["env"]
    )
    assert step["if"] == "steps.route.outputs.route == 'fast'"
    command, script = step["run"].split("<<'PY'\n", 1)
    assert shlex.split(command)[-5:] == [
        "--project",
        "trusted-base/backend",
        "python",
        "-I",
        "-",
    ]

    def accepted() -> bool:
        result = subprocess.run(
            [sys.executable, "-I", "-"],
            input=script.removesuffix("PY\n"),
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=15,
            env={
                **os.environ,
                "GITHUB_SHA": SHA,
                "GITHUB_RUN_ID": "11",
                "GITHUB_RUN_ATTEMPT": "2",
                "TARGETS": json.dumps([target]),
                "SLOT": SLOT,
            },
        )
        return result.returncode == 0

    report = _native() | {
        "source_identity": canonical_source_identity(candidate),
        "marker": "not slow",
    }
    native = directory / "pytest.json"
    native.write_text(json.dumps(report))
    owner = directory / "owner.json"
    receipt = _owner(target, report=report)
    owner.write_text(json.dumps(receipt))
    assert accepted()
    mutation: dict[str, Any]
    for mutation in (
        {"marker": "not certification"},
        {"native_collection": {}},
        {"status": "FAIL"},
    ):
        native.write_text(json.dumps(report | mutation))
        assert not accepted()
    native.write_text(json.dumps(report))
    for mutation in ({"sha": "b" * 40}, {"attempt": 3}, {"run_id": 12}):
        owner.write_text(json.dumps(receipt | mutation))
        assert not accepted()
    owner.write_text(json.dumps(receipt))
    makefile = trusted / "Makefile"
    original = makefile.read_text()
    makefile.write_text(
        original.replace("test_case.py", "test_case.py test_missing.py")
    )
    assert not accepted()
    makefile.write_text(original)
    source.write_text("second\n")
    assert not accepted()
