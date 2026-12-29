from __future__ import annotations

import json
from pathlib import Path

import pytest

from oh_goon.cli_timeline_html import publish_html, render_timeline_html
from oh_goon.core.projections.run_timeline import build_run_timeline


def test_timeline_projection_exposes_deadline_and_latest_event() -> None:
    built = build_run_timeline(
        [
            {
                "step_id": "semantic-redecision.agent",
                "order": 2,
                "kind": "agent",
                "status": "RUNNING",
                "started_at": "2026-12-23T10:00:10.000000Z",
                "ended_at": None,
                "duration_ms": None,
                "timeout_seconds": 3600.0,
                "attempt_count": 1,
                "attempts": [],
                "native_agent_observations": [],
                "outputs": [],
            }
        ],
        [
            {
                "sequence": 76,
                "event_type": "PROCESS_STARTED",
                "generated_at": "2026-12-23T10:00:10.000000Z",
                "fleet_run_id": "fleet-1",
                "step_id": "semantic-redecision.agent",
            }
        ],
        run_status="RUNNING",
        limits={
            "deadline_at": "2026-12-23T12:00:00.000000Z",
            "step_timeout_seconds": 3600.0,
            "verification_reserve_seconds": 1200.0,
            "settlement_reserve_seconds": 600.0,
        },
    )
    assert built["deadline"]["current_step_id"] == "semantic-redecision.agent"
    assert built["deadline"]["verification_reserve_seconds"] == 1200.0
    assert built["deadline"]["native_inference_timeout"] == "unsupported"
    assert built["deadline"]["provider_progress"] == "unverifiable"
    assert built["latest_event"] == {
        "sequence": 76,
        "event_type": "PROCESS_STARTED",
        "generated_at": "2026-12-23T10:00:10.000000Z",
        "step_id": "semantic-redecision.agent",
    }


def _timeline(**step_overrides: object) -> dict:
    step: dict = {
        "step_id": "verify.run",
        "order": 1,
        "kind": "command",
        "status": "FAILED",
        "started_at": "2026-12-23T10:00:10.000000Z",
        "ended_at": "2026-12-23T10:00:22.500000Z",
        "duration_ms": 12500,
        "timeout_seconds": 3600.0,
        "attempt_count": 1,
        "exit_code": 1,
        "attempts": [],
        "native_agent_observations": [],
        "outputs": [],
        "failure": {"reason_code": "OPERATION_FAILED", "exit_code": 1},
    }
    step.update(step_overrides)
    return build_run_timeline(
        [step],
        [
            {
                "sequence": 1,
                "event_type": "RUN_STARTED",
                "generated_at": "2026-12-23T10:00:00.000000Z",
                "fleet_run_id": "fleet-1",
            },
            {
                "sequence": 2,
                "event_type": "RUN_COMPLETED",
                "generated_at": "2026-12-23T10:00:23.000000Z",
                "fleet_run_id": "fleet-1",
            },
        ],
        run_status="COMPLETED",
    )


def test_html_escapes_untrusted_values_and_neutralizes_script_breakout() -> None:
    timeline = _timeline(
        step_id='<script>alert("x")</script>',
        outputs=[
            {
                "name": "stdout",
                "retained_stream": {
                    "text": "</script><script>alert(1)</script>\nTraceback: boom",
                    "redacted": False,
                    "byte_count": 42,
                    "line_count": 2,
                },
            }
        ],
    )
    document = render_timeline_html(timeline)
    assert "<script>alert" not in document
    assert "&lt;script&gt;" in document
    # The embedded JSON payload must not contain a literal closing tag.
    payload = document.split("id='timeline-data'>", 1)[1].split("</script>", 1)[0]
    assert "</script>" not in payload
    assert json.loads(payload.replace("\\u003c", "<"))["steps"][0]["step_id"].startswith("<script>")


def test_html_shows_same_steps_and_statuses_as_json_projection() -> None:
    timeline = _timeline()
    document = render_timeline_html(timeline)
    assert "verify.run" in document
    assert "FAILED" in document
    assert "OPERATION_FAILED" in document
    assert "12.5s" in document


def test_html_includes_retained_output_text() -> None:
    timeline = _timeline(
        outputs=[
            {
                "name": "stderr",
                "retained_stream": {
                    "text": "AssertionError: invalid result",
                    "redacted": False,
                    "byte_count": 31,
                    "line_count": 1,
                },
            }
        ]
    )
    document = render_timeline_html(timeline)
    assert "AssertionError: invalid result" in document
    assert "<pre>" in document


def test_html_has_search_filter_and_theme_toggle_without_external_resources() -> None:
    document = render_timeline_html(_timeline())
    assert "filterSteps" in document
    assert "type='search'" in document
    assert "toggleTheme" in document
    assert "html.dark" in document
    assert "http://" not in document and "https://" not in document
    assert "src=" not in document.replace("id='timeline-data'", "")


@pytest.mark.parametrize("redacted", [False, True])
def test_retention_reports_source_and_display_sizes_without_inventing_truncation(redacted):
    import hashlib

    from oh_goon.core.models.fleet_plan_evidence import PlanRetainedStreamOutputEvidence

    raw = b"example result\n"
    text = "[REDACTED]" if redacted else raw.decode().strip()
    retained = PlanRetainedStreamOutputEvidence.model_validate(
        {
            "text": text,
            "redacted": redacted,
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "byte_count": len(text.encode()),
            "source": {
                "byte_count": len(raw),
                "line_count": 1,
                "sha256": hashlib.sha256(raw).hexdigest(),
            },
            "physical_execution_id": "observed",
        }
    )
    timeline = _timeline(
        outputs=[
            {"name": "report", "retained_stream": retained.model_dump(mode="json")},
            {"name": "missing"},
        ]
    )
    report = timeline["steps"][0]["outputs"][0]
    assert report["source_byte_count"] == len(raw)
    assert report["byte_count"] == len(text.encode())
    assert not report.get("truncated")
    document = render_timeline_html(timeline)
    assert "retained prefix only" not in document
    assert f"{len(raw)} source bytes" in document
    assert ("(redacted)" in document) is redacted
    assert "retained output unavailable" in document


def test_html_reports_no_retained_output_for_failed_step() -> None:
    document = render_timeline_html(_timeline())
    assert "No retained diagnostic output for this Step" in document


def test_publish_refuses_overwrite_without_force(tmp_path: Path) -> None:
    destination = tmp_path / "report.html"
    publish_html("<html/>", destination)
    with pytest.raises(ValueError, match="refusing to overwrite"):
        publish_html("<html/>", destination)
    publish_html("<html/>", destination, force=True)
    assert destination.read_text() == "<html/>"


def test_chronological_history_shows_offsets_and_highlights_failures() -> None:
    timeline = _timeline()
    events = [
        {
            "sequence": 1,
            "event_type": "RUN_STARTED",
            "generated_at": "2026-12-23T10:00:00.000000Z",
            "fleet_run_id": "fleet-1",
        },
        {
            "sequence": 2,
            "event_type": "STEP_FAILED",
            "generated_at": "2026-12-23T10:00:12.500000Z",
            "fleet_run_id": "fleet-1",
            "step_id": "verify.run",
        },
        {
            "sequence": 3,
            "event_type": "RUN_COMPLETED",
            "generated_at": "2026-12-23T10:00:23.000000Z",
            "fleet_run_id": "fleet-1",
        },
    ]
    document = render_timeline_html(timeline, events=events)
    assert "Journal events (chronological)" in document
    assert "+12.500s" in document
    assert "+23.000s" in document
    assert "<tr class='failure' data-failure='1'>" in document


def test_html_event_history_links_attempts_to_canonical_step_anchors() -> None:
    timeline = _timeline()
    events = [
        {
            "sequence": 1,
            "event_type": "RUN_STARTED",
            "generated_at": "2026-12-23T10:00:00.000000Z",
            "fleet_run_id": "fleet-1",
        },
        {
            "sequence": 2,
            "event_type": "STEP_FAILED",
            "generated_at": "2026-12-23T10:00:12.500000Z",
            "fleet_run_id": "fleet-1",
            "step_id": "verify.run",
            "attempt_number": 2,
            "returncode": 1,
        },
    ]
    document = render_timeline_html(timeline, events=events)
    assert "<a href='#step-verify.run'>verify.run</a>" in document
    assert "attempt 2" in document and "rc=1" in document


def test_application_events_link_only_to_their_recorded_step_occurrence() -> None:
    timeline = _timeline(
        application_id="application-one",
        application_execution_id="execution-one",
        step_execution_id="occurrence-one",
    )
    timeline["application"] = {"subject": {"subject_id": "application-one"}}
    events = [
        {
            "sequence": sequence,
            "event_type": "STEP_STARTED",
            "generated_at": "2026-12-23T10:00:10.000000Z",
            "step_id": "verify.run",
            "repository_id": owner,
        }
        for sequence, owner in enumerate(("application-one", "application-two"), 1)
    ]
    document = render_timeline_html(timeline, events=events)
    assert "Application application-one" in document
    assert document.count("<a href='#step-occurrence-one'>verify.run</a>") == 1
    assert "href='#step-occurrence-one'" not in render_timeline_html(timeline, events=events[1:])


def test_attempts_have_stable_canonical_anchors() -> None:
    timeline = _timeline(
        attempts=[
            {"attempt": 1, "duration_ms": 5000, "returncode": 1},
            {"attempt": 2, "duration_ms": 7500, "returncode": 0},
        ]
    )
    document = render_timeline_html(timeline, show_attempts=True)
    assert 'id="attempt-verify.run-1"' in document
    assert 'id="attempt-verify.run-2"' in document
    assert 'data-step="verify.run"' in document


def test_html_shows_wait_and_overlap_from_projection() -> None:
    from oh_goon.core.projections.run_timeline import build_run_timeline

    steps = [
        {
            "step_id": "verify.run",
            "order": 1,
            "status": "FAILED",
            "started_at": "2026-12-23T10:00:10.000000Z",
            "finished_at": "2026-12-23T10:00:40.000000Z",
            "duration_ms": 30000,
            "attempt_count": 1,
            "exit_code": 1,
        },
        {
            "step_id": "fix.agent",
            "order": 2,
            "status": "SUCCEEDED",
            "started_at": "2026-12-23T10:00:52.500000Z",
            "finished_at": "2026-12-23T10:01:10.000000Z",
            "duration_ms": 17500,
            "attempt_count": 1,
            "exit_code": 0,
        },
    ]
    timeline = build_run_timeline(
        steps,
        [
            {
                "sequence": 1,
                "event_type": "RUN_STARTED",
                "generated_at": "2026-12-23T10:00:00.000000Z",
                "fleet_run_id": "fleet-1",
            }
        ],
        run_status="COMPLETED",
    )
    document = render_timeline_html(timeline, show_attempts=False)
    assert "waited" in document and "12.5" in document


def test_html_event_history_is_bounded_and_offsets_stay_relative() -> None:
    timeline = _timeline()
    events = [
        {
            "sequence": sequence,
            "event_type": "RUN_STARTED" if sequence == 1 else "PROCESS_STARTED",
            "generated_at": f"2026-12-23T10:{(sequence - 1) // 60:02d}:{(sequence - 1) % 60:02d}.000000Z",
            "fleet_run_id": "fleet-1",
        }
        for sequence in range(1, 2002)
    ]
    document = render_timeline_html(timeline, events=events)
    assert "Showing first 2000 of 2001 events" in document
    assert "+1999.000s" in document
    assert document.count("<tr") == 2000


def test_html_status_classes_cover_recorded_terminal_statuses() -> None:
    from oh_goon.cli_timeline_html import _status_class

    assert _status_class("FAILED") == "failed"
    assert _status_class("PASSED") == "passed"
    assert _status_class("SKIPPED") == "skipped"
    assert _status_class("COMPLETED") == "passed"
    assert _status_class("PLANNED") == ""


def test_html_step_body_is_expandable_details() -> None:
    document = render_timeline_html(_timeline(), show_attempts=True)
    assert (
        '<details class="step-body"><summary><span class="status-icon" aria-hidden="true">×</span> verify.run'
        in document
    )
    assert document.count('<details class="step-body">') == 1
    assert "</details></li>" in document


def test_html_status_is_text_plus_icon_never_color_alone() -> None:
    from oh_goon.cli_timeline_html import _status_symbol

    assert _status_symbol("FAILED") == "×"
    assert _status_symbol("PASSED") == "✓"
    assert _status_symbol("SKIPPED") == "↷"
    assert _status_symbol("COMPLETED") == "✓"
    recorded = _timeline()
    recorded.update(game_tape_status="ATTENTION_REQUIRED", outcome="ATTENTION_REQUIRED")
    document = render_timeline_html(recorded)
    # The failed step summary carries its icon glyph alongside the status
    # text, and the run header does the same for the run status.
    assert '<span class="status-icon" aria-hidden="true">×</span> verify.run — FAILED' in document
    assert (
        "<span class='status-icon' aria-hidden='true'>!</span> Run fleet-1 — COMPLETED · ATTENTION_REQUIRED"
        in document
    )
    assert 'data-status="FAILED"' in document
    # A skipped step keeps its own distinct glyph, not the failed one.
    skipped = render_timeline_html(_timeline(status="SKIPPED"))
    assert '<span class="status-icon" aria-hidden="true">↷</span> verify.run — SKIPPED' in skipped


def test_html_failure_event_rows_carry_text_marker_and_labelled_table() -> None:
    events = [
        {
            "sequence": 1,
            "event_type": "RUN_STARTED",
            "generated_at": "2026-12-23T10:00:00.000000Z",
            "fleet_run_id": "fleet-1",
        },
        {
            "sequence": 2,
            "event_type": "STEP_FAILED",
            "generated_at": "2026-12-23T10:00:12.500000Z",
            "fleet_run_id": "fleet-1",
            "step_id": "verify.run",
        },
    ]
    document = render_timeline_html(_timeline(), events=events)
    assert (
        "<tr class='failure' data-failure='1'><td><span aria-hidden='true'>⚠</span> #2</td>"
        in document
    )
    assert "<table aria-label='Journal events (chronological)'>" in document


def test_html_keyboard_and_motion_preferences() -> None:
    document = render_timeline_html(_timeline())
    # Filter changes are announced, not only painted.
    assert "id='filter-status'" in document
    assert "aria-live='polite'" in document
    assert "function announceFilter()" in document
    # First-failure navigation honours reduced motion and lands keyboard
    # focus on the failure summary instead of only scrolling.
    assert "prefers-reduced-motion: reduce" in document
    assert "behavior: reduceMotion ? 'auto' : 'smooth'" in document
    assert "summary.focus({ preventScroll: true })" in document
    # Interactive elements get a visible focus indicator and a skip link.
    assert ":focus-visible" in document
    assert "<a class='skip-link' href='#steps'>Skip to steps</a>" in document
    assert "<ol class='steps' id='steps'>" in document


def test_html_narrow_display_layout_stays_reachable() -> None:
    document = render_timeline_html(_timeline())
    assert "@media (max-width: 640px)" in document
    assert ".toolbar input { flex: 1 1 100%; }" in document
    assert "table { display: block; overflow-x: auto; }" in document
    assert "summary { cursor: pointer; font-weight: 600; overflow-wrap: anywhere; }" in document


def test_html_completed_lifecycle_never_overrides_an_attention_outcome():
    from oh_goon.cli_timeline import render_run_timeline

    timeline = _timeline()
    timeline.update(outcome="ATTENTION_REQUIRED", game_tape_status="ATTENTION_REQUIRED")
    html = render_timeline_html(timeline)
    assert "COMPLETED · ATTENTION_REQUIRED" in html
    assert "✓</span> Run" not in html
    passed = _timeline(status="PASSED", exit_code=0, failure=None)
    passed.update(outcome="SUCCESS", game_tape_status="PASSED")
    assert "✓</span> Run fleet-1 — COMPLETED · SUCCESS" in render_timeline_html(passed)
    assert "ATTENTION_REQUIRED" in render_run_timeline(timeline, show_all=False, events=[])
