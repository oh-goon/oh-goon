from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from oh_goon.cli_plan_run_readback import _timeline
from oh_goon.cli_timeline import render_run_timeline
from oh_goon.core.projections.run_timeline import TimelineWindow, build_run_timeline
from oh_goon.core.vocabulary import FleetRunStatus


def _event(seq: int, kind: str, at: str, **extra: object) -> dict:
    return {
        "sequence": seq,
        "event_type": kind,
        "generated_at": at,
        "fleet_run_id": "fleet-1",
        **extra,
    }


def _step(
    step_id: str,
    order: int,
    status: str,
    started: str,
    finished: str,
    *,
    duration_ms: int | None = None,
    attempts: int = 1,
    exit_code: int | None = 0,
) -> dict:
    return {
        "step_id": step_id,
        "order": order,
        "status": status,
        "started_at": started,
        "finished_at": finished,
        "duration_ms": duration_ms,
        "attempt_count": attempts,
        "exit_code": exit_code,
    }


def _sequential() -> tuple[list[dict], list[dict]]:
    events = [
        _event(1, "RUN_ADMITTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
        _event(3, "STEP_STARTED", "2026-12-23T10:00:10.000000Z", step_id="verify.run"),
        _event(4, "STEP_FAILED", "2026-12-23T10:00:22.500000Z", step_id="verify.run", returncode=1),
        _event(5, "RUN_COMPLETED", "2026-12-23T10:02:16.000000Z"),
    ]
    steps = [
        _step(
            "verify.run",
            1,
            "FAILED",
            "2026-12-23T10:00:10.000000Z",
            "2026-12-23T10:00:22.500000Z",
            exit_code=1,
        ),
        _step(
            "fix.agent",
            2,
            "SUCCEEDED",
            "2026-12-23T10:00:23.000000Z",
            "2026-12-23T10:02:02.000000Z",
        ),
    ]
    return steps, events


def test_timeline_consumes_game_tape_steps_and_journal_spine() -> None:
    steps, events = _sequential()
    timeline = build_run_timeline(steps, events, run_status="COMPLETED")
    assert timeline["status"] == "COMPLETED"
    assert timeline["duration_seconds"] == 136.0
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["verify.run"]["status"] == "FAILED"
    assert rows["verify.run"]["duration_seconds"] == 12.5
    assert rows["fix.agent"]["duration_seconds"] == 99.0
    assert timeline["event_count"] == 5


def test_timeline_uses_game_tape_terminal_times_per_repository():
    from datetime import UTC, datetime, timedelta

    from oh_goon.core.game_tape_step_projection import project_steps
    from oh_goon.core.models.fleet_plan import ResolvedCommandStep
    from oh_goon.core.models.run_events import StepStartedEvent, StepSucceededEvent

    started = datetime(2026, 1, 1, tzinfo=UTC)
    events = []
    for repo, seconds in [("alpha", 90), ("beta", 12)]:
        fields = dict(
            fleet_run_id="fleet-1",
            repository_id=repo,
            operation_id=repo,
            step_id="verify",
            step_order=1,
        )
        events.append(
            StepStartedEvent.model_validate(
                {
                    **fields,
                    "sequence": len(events) + 1,
                    "event_type": "STEP_STARTED",
                    "generated_at": started,
                }
            )
        )
        events.append(
            StepSucceededEvent.model_validate(
                {
                    **fields,
                    "sequence": len(events) + 1,
                    "event_type": "STEP_SUCCEEDED",
                    "generated_at": started + timedelta(seconds=seconds),
                    "returncode": 0,
                }
            )
        )
    rows = []
    for repo in ("alpha", "beta"):
        (step,) = project_steps(
            "fleet-1",
            repo,
            (ResolvedCommandStep(step_id="verify", argv=("true",)),),
            (),
            step_sources={},
            source_label="plan",
            terminal=False,
            operation_reason_code=None,
            lifecycle_events=tuple(events),
        )
        rows.append({**step.model_dump(mode="json"), "repository_id": repo})
    timeline = build_run_timeline(rows, [], run_status="RUNNING")
    assert [row["duration_seconds"] for row in timeline["steps"]] == [90.0, 12.0]
    assert len({row["step_execution_id"] for row in timeline["steps"]}) == 2


def test_timeline_detects_parallel_steps_from_game_tape_windows() -> None:
    steps = [
        _step(
            "a.run", 1, "SUCCEEDED", "2026-12-23T10:00:10.000000Z", "2026-12-23T10:00:40.000000Z"
        ),
        _step(
            "b.run", 2, "SUCCEEDED", "2026-12-23T10:00:20.000000Z", "2026-12-23T10:00:50.000000Z"
        ),
    ]
    timeline = build_run_timeline(steps, [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["a.run"]["parallel_with"] == ["b.run"]
    assert rows["b.run"]["parallel_with"] == ["a.run"]


def test_timeline_projects_waiting_gap_only_from_recorded_timestamps() -> None:
    steps = [
        _step(
            "a.run", 1, "SUCCEEDED", "2026-12-23T10:00:10.000000Z", "2026-12-23T10:00:40.000000Z"
        ),
        _step(
            "b.run", 2, "SUCCEEDED", "2026-12-23T10:01:15.000000Z", "2026-12-23T10:01:20.000000Z"
        ),
        _step("c.run", 3, "SUCCEEDED", None, "2026-12-23T10:02:00.000000Z"),
    ]
    timeline = build_run_timeline(steps, [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    rows = {row["step_id"]: row for row in timeline["steps"]}
    assert rows["a.run"]["wait_seconds"] is None
    assert rows["b.run"]["wait_seconds"] == 35.0
    assert rows["c.run"]["wait_seconds"] is None  # no recorded start: no fabricated gap
    assert "waited" in render_run_timeline(timeline, show_all=False, events=[])


def test_event_alone_has_no_run_status_authority() -> None:
    timeline = build_run_timeline([], [_event(1, "RUN_CANCELLED", "2026-12-23T10:00:01.000000Z")])
    assert timeline["status"] == "UNKNOWN"


def test_validation_rejects_unknown_types_malformed_and_conflicting() -> None:
    with pytest.raises(ValueError, match="unknown journal event type"):
        build_run_timeline([], [_event(1, "RUN_TELEPORTED", "2026-12-23T10:00:00.000000Z")])
    with pytest.raises(ValueError, match="generated_at"):
        build_run_timeline([], [_event(1, "RUN_STARTED", "not-a-timestamp")])
    with pytest.raises(ValueError, match="timezone"):
        build_run_timeline([], [_event(1, "RUN_STARTED", "2026-12-23T10:00:00")])
    with pytest.raises(ValueError, match="positive integer"):
        build_run_timeline([], [_event(-1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    with pytest.raises(ValueError, match="positive integer"):
        build_run_timeline(
            [],
            [
                {
                    "sequence": True,
                    "event_type": "RUN_STARTED",
                    "generated_at": "2026-12-23T10:00:00.000000Z",
                }
            ],
        )
    with pytest.raises(ValueError, match="requires a step_id"):
        build_run_timeline([], [_event(1, "STEP_STARTED", "2026-12-23T10:00:00.000000Z")])
    with pytest.raises(ValueError, match="requires an integer returncode"):
        build_run_timeline(
            [], [_event(1, "STEP_FAILED", "2026-12-23T10:00:00.000000Z", step_id="a.run")]
        )
    # Skipped/cancelled terminals canonically carry no returncode.
    timeline = build_run_timeline(
        [],
        [
            _event(1, "STEP_SKIPPED", "2026-12-23T10:00:00.000000Z", step_id="a.run"),
            _event(2, "STEP_CANCELLED", "2026-12-23T10:00:01.000000Z", step_id="b.run"),
        ],
    )
    assert timeline["event_count"] == 2
    with pytest.raises(ValueError, match="conflicting journal payloads"):
        build_run_timeline(
            [],
            [
                _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
                _event(1, "RUN_ADMITTED", "2026-12-23T10:00:00.000000Z"),
            ],
        )
    with pytest.raises(ValueError, match="contradictory terminal"):
        build_run_timeline(
            [],
            [
                _event(1, "RUN_COMPLETED", "2026-12-23T10:00:01.000000Z"),
                _event(2, "RUN_FAILED", "2026-12-23T10:00:02.000000Z"),
            ],
        )


def test_missing_sequences_are_compact_ranges() -> None:
    timeline = build_run_timeline(
        [],
        [
            _event(10, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
            _event(1_000_000_000, "RUN_COMPLETED", "2026-12-23T10:00:02.000000Z"),
        ],
    )
    assert timeline["incomplete_history"] is True
    assert timeline["missing_ranges"] == [{"from": 11, "to": 999_999_999}]
    assert timeline["missing_sequence_count"] == 999_999_989
    # Identical duplicates deduplicate without error.
    timeline = build_run_timeline(
        [],
        [
            _event(1, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
            _event(1, "RUN_STARTED", "2026-12-23T10:00:01.000000Z"),
        ],
    )
    assert timeline["event_count"] == 1
    assert timeline["incomplete_history"] is False


def test_running_step_elapsed_uses_observation_time_not_last_event() -> None:
    """O01: a running step's elapsed must advance with the observation
    instant even when no new Journal events arrive."""
    from datetime import UTC, datetime

    running_step = _step(
        "agent.work",
        1,
        "RUNNING",
        "2026-12-23T10:00:00.000000Z",
        "2026-12-23T10:00:00.000000Z",
    )
    running_step["finished_at"] = None
    running_step["duration_ms"] = None
    running_step["timeout_seconds"] = 3600
    steps = [running_step]
    events = [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")]
    timeline = build_run_timeline(steps, events, run_status="RUNNING")
    early = render_run_timeline(
        timeline,
        show_all=False,
        events=events,
        observed_at=datetime(2026, 12, 23, 10, 10, 0, tzinfo=UTC),
    )
    late = render_run_timeline(
        timeline,
        show_all=False,
        events=events,
        observed_at=datetime(2026, 12, 23, 10, 30, 0, tzinfo=UTC),
    )
    assert "elapsed 10m00.0s" in early and "remaining 50m00.0s" in early
    assert "elapsed 30m00.0s" in late and "remaining 30m00.0s" in late


def test_terminal_run_timing_is_immutable_to_observation_time() -> None:
    from datetime import UTC, datetime

    steps = [
        _step(
            "agent.work",
            1,
            "PASSED",
            "2026-12-23T10:00:00.000000Z",
            "2026-12-23T10:05:00.000000Z",
        )
    ]
    events = [
        _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "RUN_COMPLETED", "2026-12-23T10:05:00.000000Z"),
    ]
    timeline = build_run_timeline(steps, events, run_status="COMPLETED")
    text = render_run_timeline(
        timeline,
        show_all=False,
        events=events,
        observed_at=datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC),
    )
    assert "5m00.0s" in text
    assert "elapsed" not in text


def test_render_shows_agent_identity_failure_reason_and_remaining() -> None:
    steps = [
        _step(
            "verify.run",
            1,
            "FAILED",
            "2026-12-23T10:00:10.000000Z",
            "2026-12-23T10:00:22.500000Z",
            exit_code=1,
        ),
        _step(
            "fix.agent", 2, "RUNNING", "2026-12-23T10:00:23.000000Z", "2026-12-23T10:02:02.000000Z"
        ),
        _step(
            "final.run", 3, "PLANNED", "2026-12-23T10:00:00.000000Z", "2026-12-23T10:00:00.000000Z"
        ),
    ]
    steps[0]["failure"] = {"reason_code": "REGRESSION_FAILURE", "exit_code": 1}
    steps[1]["native_agent_observations"] = [{"agent": "opencode", "profile": "opencode-local"}]
    events = [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")]
    timeline = build_run_timeline(
        steps,
        events,
        run_status="RUNNING",
        campaign_id="campaign-1",
        lineage={"rerun_from_run_id": "fleet-parent"},
    )
    text = render_run_timeline(timeline, show_all=False, events=events)
    assert "campaign campaign-1" in text
    assert "rerun of fleet-parent" in text
    assert "REGRESSION_FAILURE" in text
    assert "opencode/opencode-local" in text
    assert "1 step(s) not yet reached" in text


def test_attempt_expansion_shows_durations_and_retry_decisions() -> None:
    steps = [
        _step(
            "flaky.run",
            1,
            "PASSED",
            "2026-12-23T10:00:00.000000Z",
            "2026-12-23T10:00:20.000000Z",
            attempts=2,
        )
    ]
    steps[0]["attempts"] = [
        {
            "attempt": 1,
            "duration_ms": 5000,
            "returncode": 1,
            "retry": {"disposition": "SCHEDULED", "next_attempt": 2},
        },
        {"attempt": 2, "duration_ms": 12000, "returncode": 0, "retry": None},
    ]
    events = [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")]
    timeline = build_run_timeline(steps, events)
    assert timeline["steps"][0]["attempt_details"][0]["retry_disposition"] == "SCHEDULED"
    expanded = render_run_timeline(timeline, show_all=False, events=events, show_attempts=True)
    assert "attempt 1" in expanded and "retry SCHEDULED → attempt 2" in expanded
    assert "attempt 2" in expanded
    collapsed = render_run_timeline(timeline, show_all=False, events=events)
    assert "attempt 1" not in collapsed


def test_running_step_shows_elapsed_limit_and_remaining() -> None:
    steps = [
        _step(
            "sweep.run", 1, "RUNNING", "2026-12-23T10:00:00.000000Z", "2026-12-23T10:00:00.000000Z"
        )
    ]
    steps[0]["finished_at"] = None
    steps[0]["duration_ms"] = None
    steps[0]["timeout_seconds"] = 3600.0
    events = [
        _event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z"),
        _event(2, "STEP_STARTED", "2026-12-23T10:00:00.000000Z", step_id="sweep.run"),
        _event(3, "PROCESS_STARTED", "2026-12-23T10:59:42.000000Z"),
    ]
    timeline = build_run_timeline(steps, events, run_status="RUNNING")
    from datetime import UTC, datetime

    text = render_run_timeline(
        timeline,
        show_all=False,
        events=events,
        observed_at=datetime(2026, 12, 23, 10, 59, 42, tzinfo=UTC),
    )
    assert "elapsed 59m42.0s" in text
    assert "limit 1h00m00.0s" in text
    assert "remaining 18.0s" in text


def test_every_canonical_event_type_validates_with_minimal_payload() -> None:
    from oh_goon.core.vocabulary.run import FleetRunEventType

    step_types = {
        "STEP_REACHED",
        "STEP_STARTED",
        "STEP_ATTEMPT_CREATED",
        "AGENT_ACTIVITY",
        "STEP_SUCCEEDED",
        "STEP_FAILED",
        "STEP_SKIPPED",
        "STEP_CANCELLED",
    }
    for member in FleetRunEventType:
        event: dict = {
            "sequence": 1,
            "event_type": member.value,
            "generated_at": "2026-12-23T10:00:00.000000Z",
        }
        if member.value in step_types:
            event["step_id"] = "a.run"
        if member.value in ("STEP_SUCCEEDED", "STEP_FAILED"):
            event["returncode"] = 0
        timeline = build_run_timeline([], [event])
        assert timeline["event_count"] == 1, member.value


def test_render_shows_vertical_steps_and_all_events() -> None:
    steps, events = _sequential()
    timeline = build_run_timeline(steps, events, run_status="COMPLETED")
    text = render_run_timeline(timeline, show_all=False, events=events)
    assert "Run fleet-1 — COMPLETED" in text
    assert "▶ verify.run" in text and "FAILED" in text
    all_text = render_run_timeline(timeline, show_all=True, events=events)
    assert "#1" in all_text and "RUN_ADMITTED" in all_text


def test_empty_inputs_are_unknown() -> None:
    timeline = build_run_timeline([], [])
    assert timeline["status"] == "UNKNOWN"
    assert timeline["steps"] == []


def test_detail_projections_are_built_only_when_requested() -> None:
    steps = [
        _step(
            "verify.run",
            1,
            "FAILED",
            "2026-12-23T10:00:10.000000Z",
            "2026-12-23T10:00:22.500000Z",
            exit_code=1,
        )
    ]
    steps[0]["attempts"] = [{"attempt": 1, "duration_ms": 12500, "returncode": 1}]
    steps[0]["outputs"] = [
        {
            "name": "stdout",
            "retained_stream": {"text": "diagnostic", "byte_count": 10, "line_count": 1},
        }
    ]
    events = [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")]
    full = build_run_timeline(steps, events)
    assert full["steps"][0]["outputs"][0]["text"] == "diagnostic"
    assert len(full["steps"][0]["attempt_details"]) == 1
    summary = build_run_timeline(
        steps, events, include_outputs=False, include_attempt_details=False
    )
    assert summary["steps"][0]["outputs"] == []
    assert summary["steps"][0]["attempt_details"] == []
    # Counts and timing are unaffected by omitting detail projections.
    assert summary["steps"][0]["attempts"] == 1
    assert summary["steps"][0]["duration_seconds"] == 12.5


def _fake_batch(events: list[dict], *, has_more: bool, next_sequence: int) -> SimpleNamespace:
    return SimpleNamespace(
        events=events,
        has_more=has_more,
        next_sequence=next_sequence,
        pi_session=None,
        model_dump=lambda mode="json": {"events": events},
    )


def _runtime_from_view(**methods):
    from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane

    view = SimpleNamespace(revision=101, **methods)
    journal = SimpleNamespace(read_view=lambda: view)
    runs = FleetRunControlPlane(None, journal, None, None, None, None)
    return SimpleNamespace(runs=runs, view=view)


def _fake_runtime(pages: list[SimpleNamespace]) -> SimpleNamespace:
    iterator = iter(pages)
    statuses = iter(["RUNNING", "COMPLETED"])

    def get_detail(*a: object, **k: object) -> SimpleNamespace:
        return SimpleNamespace(
            outcome=SimpleNamespace(value="ATTENTION_REQUIRED"),
            game_tape=SimpleNamespace(
                status=SimpleNamespace(value="ATTENTION_REQUIRED"),
                summary=SimpleNamespace(passed_steps=0, failed_steps=1, planned_steps=1),
                application=None,
                executions=[
                    SimpleNamespace(
                        repository=SimpleNamespace(name="sample", repository_id="repo"),
                        repository_execution_id="lane",
                        steps=[
                            SimpleNamespace(
                                model_dump=lambda mode="json", **kw: _step(
                                    "a.run",
                                    1,
                                    "SUCCEEDED",
                                    "2026-12-23T10:00:00.000000Z",
                                    "2026-12-23T10:00:09.000000Z",
                                )
                            )
                        ],
                    )
                ],
            ),
            run=SimpleNamespace(
                fleet_run_id="fleet-1",
                execution_limits=None,
                status=FleetRunStatus(next(statuses)),
            ),
            execution=SimpleNamespace(rerun_from_run_id=None, readmitted_from_run_id=None),
            campaign_journal=None,
        )

    return _runtime_from_view(
        run_events=lambda *a, **k: next(iterator), required_run_detail=get_detail
    )


def test_window_retains_bounded_recent_history_with_running_counts() -> None:
    window = TimelineWindow(max_events=200)
    for start in range(0, 1000, 100):
        window.ingest(
            [
                _event(seq, "PROCESS_STARTED", "2026-12-23T10:00:00.000000Z")
                for seq in range(start + 1, start + 101)
            ]
        )
    events, stats = window.snapshot()
    assert len(events) <= 201  # first event plus recent window
    assert stats["event_count"] == 1000
    assert stats["collapsed_process_events"] == 1000
    assert stats["incomplete_history"] is False


def test_window_detects_gaps_across_pages_and_dedupes_regressions() -> None:
    window = TimelineWindow()
    window.ingest([_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    window.ingest([_event(5, "RUN_COMPLETED", "2026-12-23T10:00:05.000000Z")])
    _events, stats = window.snapshot()
    assert stats["missing_ranges"] == [{"from": 2, "to": 4}]
    assert stats["missing_sequence_count"] == 3
    assert window.ingest([_event(5, "RUN_COMPLETED", "2026-12-23T10:00:05.000000Z")]) == []
    assert stats["event_count"] == 2
    with pytest.raises(ValueError, match="unknown journal event type"):
        window.ingest([_event(6, "RUN_TELEPORTED", "2026-12-23T10:00:06.000000Z")])


def test_window_rejects_conflicting_retained_duplicate_but_ignores_evicted() -> None:
    window = TimelineWindow(max_events=2)
    window.ingest([_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    window.ingest([_event(2, "STEP_STARTED", "2026-12-23T10:00:01.000000Z", step_id="a.run")])
    window.ingest([_event(3, "STEP_STARTED", "2026-12-23T10:00:02.000000Z", step_id="a.run")])
    # Sequence 2 is still retained; a different payload is a conflict.
    with pytest.raises(ValueError, match="conflicting journal payloads"):
        window.ingest([_event(2, "STEP_STARTED", "2026-12-23T10:00:09.000000Z", step_id="a.run")])
    # Sequence 1 was evicted from the recent window; a re-delivery is
    # ignored by cursor order (the observer cannot re-verify it).
    assert window.ingest([_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")]) == []


def test_window_missing_ranges_are_bounded_but_counted_exactly() -> None:
    window = TimelineWindow()
    window.ingest([_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")])
    for seq in range(3, 400, 2):  # 199 separate one-sequence gaps
        window.ingest([_event(seq, "PROCESS_STARTED", "2026-12-23T10:00:01.000000Z")])
    _events, stats = window.snapshot()
    assert len(stats["missing_ranges"]) <= 100
    assert stats["missing_sequence_count"] == 199


def test_follow_all_rejected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from oh_goon.core.errors import InvalidRequest

    runtime = SimpleNamespace(runs=SimpleNamespace(events=lambda *a, **k: None))
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        event=None,
        all_events=True,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    with pytest.raises(InvalidRequest, match="--all"):
        _timeline(runtime, args)


def test_single_event_lookup_stops_at_containing_page(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[int] = []

    def events(_fleet_run_id: str, *, after: int, limit: int) -> SimpleNamespace:
        calls.append(after)
        if after == 0:
            return _fake_batch(
                [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")],
                has_more=True,
                next_sequence=1,
            )
        raise AssertionError("later pages must not be fetched for a one-event lookup")

    runtime = SimpleNamespace(runs=SimpleNamespace(events=events, get=lambda *a, **k: None))
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=False,
        event=1,
        all_events=False,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    assert calls == [0]
    assert '"sequence": 1' in capsys.readouterr().out


def test_timeline_follow_duration_window_exits_without_terminal_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """O03: --duration-seconds bounds observation; the Run is not terminal
    and the exit reason is distinct from settlement or cancellation."""
    runtime = _fake_runtime(
        [
            _fake_batch(
                [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")],
                has_more=True,
                next_sequence=1,
            ),
        ]
    )
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    readings = iter([0.0, 10.0])
    monkeypatch.setattr(
        "oh_goon.cli_plan_run_readback.time.monotonic", lambda: next(readings, 10.0)
    )
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        duration_seconds=5.0,
        event=None,
        all_events=False,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    assert "Observation window elapsed" in capsys.readouterr().err


def test_timeline_follow_waits_for_delayed_admission(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """U04: a pre-allocated identity not yet recorded by the detached
    child is an admission delay, not an observation failure."""
    from oh_goon.core.errors import RunNotFound

    runtime = _fake_runtime(
        [
            _fake_batch(
                [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")],
                has_more=True,
                next_sequence=1,
            ),
            _fake_batch(
                [_event(2, "RUN_COMPLETED", "2026-12-23T10:00:10.000000Z")],
                has_more=False,
                next_sequence=2,
            ),
        ]
    )
    original_events = runtime.view.run_events
    state = {"misses": 2}

    def events_with_delay(*a: object, **k: object) -> object:
        if state["misses"]:
            state["misses"] -= 1
            raise RunNotFound("Run not yet recorded")
        return original_events(*a, **k)

    runtime.view.run_events = events_with_delay
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        duration_seconds=None,
        event=None,
        all_events=False,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    assert "COMPLETED" in capsys.readouterr().out


def test_logs_unavailable_falls_back_to_durable_failure_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B02: after settlement, raw output is transient by design; logs
    must still surface durable failure identity instead of silence."""
    from types import SimpleNamespace

    from oh_goon.cli_plan_run_readback import _logs

    batch = SimpleNamespace(
        fleet_run_id="fleet-1",
        available=False,
        state="UNAVAILABLE",
        next_sequence=0,
        retained_from_sequence=0,
        dropped_chunk_count=0,
        chunks=[],
        model_dump=lambda mode="json": {},
    )
    runtime = SimpleNamespace(
        runs=SimpleNamespace(
            game_tape_live_output=lambda *a, **k: batch,
            get=lambda *a, **k: SimpleNamespace(),
        )
    )
    monkeypatch.setattr(
        "oh_goon.cli_plan_run_readback.run_handoff_projection",
        lambda detail: {
            "why_not": {"code": "OPERATION_FAILED", "stage": "EXECUTION"},
            "failed_steps": [
                {
                    "step_id": "python-ruff.ruff",
                    "status": "FAILED",
                    "exit_code": 2,
                    "reason": "OPERATION_FAILED",
                }
            ],
        },
    )
    args = argparse.Namespace(fleet_run_id="fleet-1", after=0, follow=False, as_json=False)
    # UNAVAILABLE keeps its distinct exit code; the durable summary
    # is advisory context, not a claim that raw logs are available.
    assert _logs(runtime, args) == 3
    out = capsys.readouterr().out
    assert "Live output: UNAVAILABLE" in out
    assert "Durable failure summary" in out
    assert "python-ruff.ruff [FAILED] exit=2 reason=OPERATION_FAILED" in out


def test_new_consumer_renders_failure_facts_from_projection_without_interpretation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S05 extension exercise: a hypothetical new consumer obtains
    failure identity, status and output availability solely from
    run_handoff_projection, with no interpretation logic of its own."""
    from oh_goon.core.projections.run_handoff import run_handoff_projection

    monkeypatch.setattr("oh_goon.core.projections.run_handoff.handoff_evidence", lambda detail: {})

    detail = SimpleNamespace(
        feedback=SimpleNamespace(model_dump=lambda **k: {}),
        run=SimpleNamespace(
            fleet_run_id="fleet-1",
            status=FleetRunStatus.COMPLETED,
            progress=SimpleNamespace(model_dump=lambda **k: {}),
        ),
        execution=SimpleNamespace(rerun_from_run_id=None, readmitted_from_run_id=None),
        journal_revision=3,
        campaign_journal=None,
        outcome=SimpleNamespace(value="ATTENTION_REQUIRED"),
        game_tape=SimpleNamespace(
            plan_id="plan-1",
            status=SimpleNamespace(value="ATTENTION_REQUIRED"),
            receipt=SimpleNamespace(model_dump=lambda **k: {}),
            summary=SimpleNamespace(model_dump=lambda **k: {}),
            issue_count=1,
            issue_focus=[],
            hidden_issue_count=0,
            why_not=SimpleNamespace(
                model_dump=lambda **k: {"code": "OPERATION_FAILED", "stage": "EXECUTION"}
            ),
            enforcer_receipt_available=False,
            observability=SimpleNamespace(model_dump=lambda **k: {}),
            artifact_observation=None,
            campaign_journal=None,
            pi_session=None,
            executions=[
                SimpleNamespace(
                    steps=[
                        SimpleNamespace(
                            step_id="a.run",
                            status=SimpleNamespace(value="FAILED"),
                            exit_code=2,
                            failure=SimpleNamespace(reason_code="OPERATION_FAILED"),
                        )
                    ]
                )
            ],
        ),
    )
    projection = run_handoff_projection(detail)
    assert projection["failed_steps"] == [
        {"step_id": "a.run", "status": "FAILED", "exit_code": 2, "reason": "OPERATION_FAILED"}
    ]
    assert projection["why_not"]["code"] == "OPERATION_FAILED"
    assert projection["status"] == "COMPLETED"


def test_timeline_follow_rerenders_until_terminal_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runtime = _fake_runtime(
        [
            _fake_batch(
                [_event(1, "RUN_STARTED", "2026-12-23T10:00:00.000000Z")],
                has_more=True,
                next_sequence=1,
            ),
            _fake_batch(
                [_event(2, "RUN_COMPLETED", "2026-12-23T10:00:10.000000Z")],
                has_more=False,
                next_sequence=2,
            ),
        ]
    )
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        event=None,
        all_events=False,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    output = capsys.readouterr().out
    assert output.count("Run fleet-1") == 2
    assert "RUNNING" in output
    assert "COMPLETED" in output


def test_timeline_chain_renders_linked_runs_oldest_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def detail_for(fleet_run_id: str) -> SimpleNamespace:
        from oh_goon.core.models.run_admission import StrictFleetExecutionAdmission

        parent = "fleet-parent" if fleet_run_id == "fleet-child" else None
        return SimpleNamespace(
            outcome=SimpleNamespace(value="ATTENTION_REQUIRED"),
            game_tape=SimpleNamespace(
                status=SimpleNamespace(value="ATTENTION_REQUIRED"),
                summary=SimpleNamespace(passed_steps=0, failed_steps=1, planned_steps=1),
                application=None,
                executions=[
                    SimpleNamespace(
                        repository=SimpleNamespace(name="sample", repository_id="repo"),
                        repository_execution_id="lane",
                        steps=[
                            SimpleNamespace(
                                model_dump=lambda mode="json", **kw: _step(
                                    "verify.run",
                                    1,
                                    "FAILED" if fleet_run_id == "fleet-parent" else "PASSED",
                                    "2026-12-23T10:00:00.000000Z",
                                    "2026-12-23T10:00:09.000000Z",
                                    exit_code=1 if fleet_run_id == "fleet-parent" else 0,
                                )
                            )
                        ],
                    )
                ],
            ),
            run=SimpleNamespace(
                fleet_run_id=fleet_run_id,
                execution_limits=None,
                status=FleetRunStatus.COMPLETED,
            ),
            execution=StrictFleetExecutionAdmission.model_construct(
                kind="strict",
                placement=None,
                trusted_local_consent=None,
                readmitted_from_run_id=parent,
                rerun_from_run_id=None,
            ),
            campaign_journal=None,
        )

    def events_for(fleet_run_id: str, *a: object, **k: object) -> SimpleNamespace:
        event = _event(1, "RUN_COMPLETED", "2026-12-23T10:00:10.000000Z")
        event["fleet_run_id"] = fleet_run_id
        return _fake_batch([event], has_more=False, next_sequence=1)

    runtime = _runtime_from_view(run_events=events_for, required_run_detail=detail_for)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-child",
        follow=False,
        event=None,
        all_events=False,
        as_json=False,
        chain=True,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    output = capsys.readouterr().out
    assert output.index("Iteration 1") < output.index("Iteration 2")
    assert output.index("fleet-parent") < output.index("fleet-child")


def test_timeline_chain_single_run_without_lineage_renders_one_iteration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def detail_for(fleet_run_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            outcome=SimpleNamespace(value="ATTENTION_REQUIRED"),
            game_tape=SimpleNamespace(
                status=SimpleNamespace(value="ATTENTION_REQUIRED"),
                summary=SimpleNamespace(passed_steps=0, failed_steps=1, planned_steps=1),
                application=None,
                executions=[
                    SimpleNamespace(
                        repository=SimpleNamespace(name="sample", repository_id="repo"),
                        repository_execution_id="lane",
                        steps=[
                            SimpleNamespace(
                                model_dump=lambda mode="json", **kw: _step(
                                    "verify.run",
                                    1,
                                    "PASSED",
                                    "2026-12-23T10:00:00.000000Z",
                                    "2026-12-23T10:00:09.000000Z",
                                    exit_code=0,
                                )
                            )
                        ],
                    )
                ],
            ),
            run=SimpleNamespace(
                fleet_run_id=fleet_run_id,
                execution_limits=None,
                status=FleetRunStatus.COMPLETED,
            ),
            execution=SimpleNamespace(rerun_from_run_id=None, readmitted_from_run_id=None),
            campaign_journal=None,
        )

    def events_for(fleet_run_id: str, *a: object, **k: object) -> SimpleNamespace:
        event = _event(1, "RUN_COMPLETED", "2026-12-23T10:00:10.000000Z")
        event["fleet_run_id"] = fleet_run_id
        return _fake_batch([event], has_more=False, next_sequence=1)

    runtime = _runtime_from_view(run_events=events_for, required_run_detail=detail_for)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-single",
        follow=False,
        event=None,
        all_events=False,
        as_json=False,
        chain=True,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    output = capsys.readouterr().out
    assert "Iteration 1" in output and "Iteration 2" not in output


def test_timeline_follow_retries_transport_failures_only(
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

    detail = SimpleNamespace(
        outcome=SimpleNamespace(value="CANCELLED"),
        game_tape=SimpleNamespace(
            application=None,
            executions=[],
            status=FleetRunStatus.CANCELLED,
            summary=SimpleNamespace(passed_steps=0, failed_steps=0, planned_steps=0),
        ),
        run=SimpleNamespace(
            fleet_run_id="fleet-1", execution_limits=None, status=FleetRunStatus.CANCELLED
        ),
        execution=SimpleNamespace(rerun_from_run_id=None, readmitted_from_run_id=None),
        campaign_journal=None,
    )
    runtime = _runtime_from_view(
        run_events=flaky_events, required_run_detail=lambda *a, **k: detail
    )
    monkeypatch.setattr("oh_goon.cli_plan_run_readback.time.sleep", lambda *_: None)
    args = argparse.Namespace(
        command="runs",
        runs_command="timeline",
        fleet_run_id="fleet-1",
        follow=True,
        event=None,
        all_events=False,
        as_json=False,
        chain=False,
        attempts=False,
        html=None,
        open=False,
        force=False,
    )
    assert _timeline(runtime, args) == 0
    captured = capsys.readouterr()
    assert "Run fleet-1 — CANCELLED" in captured.out
    assert "Run state unaffected" in captured.err


def test_liveness_detects_dead_owner_identity(capsys: pytest.CaptureFixture[str]) -> None:
    from oh_goon.cli_plan_run_readback import _liveness

    def active_runs():
        run = SimpleNamespace(
            fleet_run_id="fleet-dead", status=SimpleNamespace(value="RUNNING", terminal=False)
        )
        return (run,)

    def events(fleet_run_id: str, after: int = 0, limit: int | None = None) -> SimpleNamespace:
        event = {
            "sequence": 7,
            "event_type": "PROCESS_STARTED",
            "pid": 999999,
            "process_identity": "boot:123",
        }
        return SimpleNamespace(
            pi_session=None,
            model_dump=lambda mode="json", **kw: {"events": [event]},
            has_more=False,
            next_sequence=7,
        )

    runtime = _runtime_from_view(active_runs=active_runs, run_events=events)
    args = argparse.Namespace(limit=10, as_json=False)
    assert _liveness(runtime, args) == 2
    assert "step_owner_lost" in capsys.readouterr().out


def test_liveness_completed_step_is_between_steps_not_abandoned(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from oh_goon.cli_plan_run_readback import _liveness

    def active_runs():
        run = SimpleNamespace(
            fleet_run_id="fleet-between", status=SimpleNamespace(value="RUNNING", terminal=False)
        )
        return (run,)

    def events(fleet_run_id: str, after: int = 0, limit: int | None = None) -> SimpleNamespace:
        # Step completed; its process legitimately exited. The Run
        # is between Steps, not abandoned.
        event = {"sequence": 9, "event_type": "STEP_SUCCEEDED"}
        return SimpleNamespace(
            pi_session=None,
            model_dump=lambda mode="json", **kw: {"events": [event]},
            has_more=False,
            next_sequence=9,
        )

    runtime = _runtime_from_view(active_runs=active_runs, run_events=events)
    assert _liveness(runtime, argparse.Namespace(limit=10, as_json=False)) == 0
    assert "between_steps" in capsys.readouterr().out


def test_liveness_limits_probes_after_selecting_active_runs(capsys):
    from oh_goon.cli_plan_run_readback import _liveness

    runs = tuple(
        SimpleNamespace(fleet_run_id=key, status=FleetRunStatus.RUNNING)
        for key in ("first", "other")
    )
    seen = []

    def events(fleet_run_id, **kwargs):
        seen.append(fleet_run_id)
        return _fake_batch(
            [{"sequence": 1, "event_type": "STEP_SUCCEEDED"}], has_more=False, next_sequence=1
        )

    runtime = _runtime_from_view(active_runs=lambda: runs, run_events=events)
    assert _liveness(runtime, argparse.Namespace(limit=1, as_json=True)) == 2
    import json

    report = json.loads(capsys.readouterr().out)
    assert seen == ["first"]
    assert report["active_runs"] == 2
    assert report["unobserved"] == 1
    assert report["escalations"] == 0


def test_timeline_and_liveness_keep_owner_and_final_event_across_pages():
    first = _event(
        1, "RUN_STARTED", "2026-12-23T10:00:00Z", owner_pid=999999, owner_process_identity="boot:0"
    )
    last = _event(2, "STEP_SUCCEEDED", "2026-12-23T10:01:00Z", step_id="check", returncode=0)
    runtime = _fake_runtime([])

    def events(key, after, limit):
        return _fake_batch(
            [first if not after else last], has_more=not after, next_sequence=after + 1
        )

    runtime.view.run_events = events
    runtime.view.active_runs = lambda: (
        SimpleNamespace(fleet_run_id="fleet-1", status=FleetRunStatus.RUNNING),
    )
    (frame,) = runtime.runs.run_timeline("fleet-1")
    report = runtime.runs.active_run_liveness()
    assert frame["journal_revision"] == report["journal_revision"] == 101
    for result in (frame["liveness"], report["runs"][0]):
        assert result["last_event_sequence"] == 2
        assert result["assessment"] == "run_owner_lost"
        assert result["escalate"]
