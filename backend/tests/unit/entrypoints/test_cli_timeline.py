from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from oh_goon.cli_plan_run_readback import _timeline
from oh_goon.cli_timeline import build_run_timeline, render_run_timeline


def _event(seq: int, kind: str, at: str, **extra: object) -> dict:
    return {
        "sequence": seq,
        "event_type": kind,
        "generated_at": at,
        "fleet_run_id": "fleet-1",
        **extra,
    }


def _sequential_events() -> list[dict]:
    return [
        _event(1, "RUN_ADMITTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
        _event(
            3, "STEP_STARTED", "2026-12-23T10:00:10.000000Z", step_id="verify.run", attempt_number=1
        ),
        _event(
            4,
            "STEP_FAILED",
            "2026-12-23T10:00:22.500000Z",
            step_id="verify.run",
            attempt_number=1,
            returncode=1,
        ),
        _event(
            5, "STEP_STARTED", "2026-12-23T10:00:23.000000Z", step_id="fix.agent", attempt_number=1
        ),
        _event(
            6,
            "STEP_SUCCEEDED",
            "2026-12-23T10:02:02.000000Z",
            step_id="fix.agent",
            attempt_number=1,
            returncode=0,
        ),
        _event(
            7,
            "STEP_STARTED",
            "2026-12-23T10:02:03.000000Z",
            step_id="verify-retry.run",
            attempt_number=1,
        ),
        _event(
            8,
            "STEP_SUCCEEDED",
            "2026-12-23T10:02:15.000000Z",
            step_id="verify-retry.run",
            attempt_number=1,
            returncode=0,
        ),
        _event(9, "RUN_COMPLETED", "2026-12-23T10:02:16.000000Z"),
    ]


def test_timeline_pairs_steps_with_durations_and_status() -> None:
    timeline = build_run_timeline(_sequential_events())
    assert timeline["status"] == "COMPLETED"
    assert timeline["duration_seconds"] == 136.0
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["verify.run"]["status"] == "FAILED"
    assert rows["verify.run"]["duration_seconds"] == 12.5
    assert rows["verify.run"]["returncode"] == 1
    assert rows["fix.agent"]["duration_seconds"] == 99.0
    assert rows["verify-retry.run"]["status"] == "SUCCEEDED"
    assert all(not row["parallel_with"] for row in timeline["steps"])


def test_timeline_detects_parallel_steps() -> None:
    events = [
        _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "STEP_STARTED", "2026-12-23T10:00:10.000000Z", step_id="a.run", attempt_number=1),
        _event(3, "STEP_STARTED", "2026-12-23T10:00:20.000000Z", step_id="b.run", attempt_number=1),
        _event(
            4,
            "STEP_SUCCEEDED",
            "2026-12-23T10:00:40.000000Z",
            step_id="a.run",
            attempt_number=1,
            returncode=0,
        ),
        _event(
            5,
            "STEP_SUCCEEDED",
            "2026-12-23T10:00:50.000000Z",
            step_id="b.run",
            attempt_number=1,
            returncode=0,
        ),
        _event(6, "RUN_COMPLETED", "2026-12-23T10:00:51.000000Z"),
    ]
    timeline = build_run_timeline(events)
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["a.run"]["parallel_with"] == ["b.run"]
    assert rows["b.run"]["parallel_with"] == ["a.run"]


def test_timeline_counts_retry_attempts_and_open_windows() -> None:
    events = [
        _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
        _event(
            2, "STEP_STARTED", "2026-12-23T10:00:05.000000Z", step_id="flaky.run", attempt_number=1
        ),
        _event(
            3,
            "STEP_FAILED",
            "2026-12-23T10:00:06.000000Z",
            step_id="flaky.run",
            attempt_number=1,
            returncode=1,
        ),
        _event(
            4, "STEP_STARTED", "2026-12-23T10:00:07.000000Z", step_id="flaky.run", attempt_number=2
        ),
        _event(5, "PROCESS_STARTED", "2026-12-23T10:00:08.000000Z"),
    ]
    timeline = build_run_timeline(events)
    assert timeline["status"] == "IN_PROGRESS"
    assert timeline["collapsed_process_events"] == 1
    row = timeline["steps"][0]
    assert row["attempts"] == 2
    assert row["status"] == "IN_PROGRESS"
    assert row["ended_at"] is None


def test_render_shows_vertical_steps_and_all_events() -> None:
    events = _sequential_events()
    timeline = build_run_timeline(events)
    text = render_run_timeline(timeline, show_all=False, events=events)
    assert "Run fleet-1 — COMPLETED" in text
    assert "▶ verify.run" in text and "FAILED" in text
    assert "9 events" in text
    all_text = render_run_timeline(timeline, show_all=True, events=events)
    assert "#1" in all_text and "RUN_ADMITTED" in all_text
    assert "PROCESS" not in all_text  # no process events in fixture


def test_empty_event_list_is_unknown() -> None:
    timeline = build_run_timeline([])
    assert timeline["status"] == "UNKNOWN"
    assert timeline["steps"] == []


def test_cancelled_and_skipped_steps_are_terminal() -> None:
    events = [
        _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "STEP_STARTED", "2026-12-23T10:00:01.000000Z", step_id="a.run", attempt_number=1),
        _event(
            3, "STEP_CANCELLED", "2026-12-23T10:00:02.000000Z", step_id="a.run", attempt_number=1
        ),
        _event(4, "STEP_STARTED", "2026-12-23T10:00:03.000000Z", step_id="b.run", attempt_number=1),
        _event(5, "STEP_SKIPPED", "2026-12-23T10:00:04.000000Z", step_id="b.run", attempt_number=1),
        _event(6, "RUN_CANCELLED", "2026-12-23T10:00:05.000000Z"),
    ]
    timeline = build_run_timeline(events)
    assert timeline["status"] == "CANCELLED"
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["a.run"]["status"] == "CANCELLED"
    assert rows["b.run"]["status"] == "SKIPPED"


def test_validation_rejects_unknown_types_and_malformed_payloads() -> None:
    with pytest.raises(ValueError, match="unknown journal event type"):
        build_run_timeline([_event(1, "RUN_TELEPORTED", "2026-12-23T10:00:00.000000Z")])
    with pytest.raises(ValueError, match="generated_at"):
        build_run_timeline([_event(1, "RUN_STARTED", "not-a-timestamp")])
    with pytest.raises(ValueError, match="sequence"):
        build_run_timeline(
            [
                {
                    "sequence": "1",
                    "event_type": "RUN_STARTED",
                    "generated_at": "2026-12-23T10:00:00.000000Z",
                }
            ]
        )
    with pytest.raises(ValueError, match="returncode"):
        build_run_timeline(
            [
                _event(
                    1,
                    "STEP_SUCCEEDED",
                    "2026-12-23T10:00:00.000000Z",
                    step_id="a.run",
                    returncode="0",
                )
            ]
        )


def test_duplicates_deduped_and_gaps_reported_in_sequence_order() -> None:
    events = [
        _event(
            3,
            "STEP_SUCCEEDED",
            "2026-12-23T10:00:03.000000Z",
            step_id="a.run",
            attempt_number=1,
            returncode=0,
        ),
        _event(1, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
        _event(1, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
        _event(2, "STEP_STARTED", "2026-12-23T10:00:02.000000Z", step_id="a.run", attempt_number=1),
    ]
    timeline = build_run_timeline(events)
    assert timeline["event_count"] == 3
    assert timeline["incomplete_history"] is False
    gapped = build_run_timeline(
        [
            _event(1, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
            _event(4, "RUN_COMPLETED", "2026-12-23T10:00:04.000000Z"),
        ]
    )
    assert gapped["incomplete_history"] is True
    assert gapped["missing_sequences"] == [2, 3]
    assert gapped["missing_sequence_count"] == 2


def _fake_batch(events: list[dict], *, has_more: bool, next_sequence: int) -> SimpleNamespace:
    return SimpleNamespace(
        events=events,
        has_more=has_more,
        next_sequence=next_sequence,
        model_dump=lambda mode="json": {"events": events},
    )


def test_timeline_follow_rerenders_until_terminal_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = iter(
        [
            _fake_batch(
                [
                    _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
                    _event(
                        2,
                        "STEP_STARTED",
                        "2026-12-23T10:00:05.000000Z",
                        step_id="a.run",
                        attempt_number=1,
                    ),
                ],
                has_more=True,
                next_sequence=2,
            ),
            _fake_batch(
                [
                    _event(
                        3,
                        "STEP_SUCCEEDED",
                        "2026-12-23T10:00:09.000000Z",
                        step_id="a.run",
                        attempt_number=1,
                        returncode=0,
                    ),
                    _event(4, "RUN_COMPLETED", "2026-12-23T10:00:10.000000Z"),
                ],
                has_more=False,
                next_sequence=4,
            ),
        ]
    )
    runtime = SimpleNamespace(runs=SimpleNamespace(events=lambda *a, **k: next(pages)))
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        event=None,
        all_events=False,
        as_json=False,
    )
    assert _timeline(runtime, args) == 0
    output = capsys.readouterr().out
    assert output.count("Run fleet-1") == 2
    assert "IN_PROGRESS" in output
    assert "COMPLETED" in output


def test_timeline_follow_stops_on_run_cancelled_and_retries_read_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = {"count": 0}

    def flaky_events(*a: object, **k: object) -> SimpleNamespace:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("transient journal read failure")
        return _fake_batch(
            [_event(1, "RUN_CANCELLED", "2026-12-23T10:00:01.000000Z")],
            has_more=False,
            next_sequence=1,
        )

    runtime = SimpleNamespace(runs=SimpleNamespace(events=flaky_events))
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        event=None,
        all_events=False,
        as_json=False,
    )
    assert _timeline(runtime, args) == 0
    captured = capsys.readouterr()
    assert "Run fleet-1 — CANCELLED" in captured.out
    assert "Run state unaffected" in captured.err
