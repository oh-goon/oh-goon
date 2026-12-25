"""Standalone HTML rendering for the canonical run timeline projection.

Self-contained snapshot: embedded CSS, native <details> expansion, no
external resources, no execution controls. All untrusted values are
rendered as escaped text; embedded JSON is neutralized against
``</script>`` breakout. Data authority remains the validated
projection produced from the Journal and Game Tape.
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from oh_goon.cli_timeline import format_duration


def publish_html(document: str, destination: Path, *, force: bool = False) -> Path:
    """Publish a report atomically; refuse overwrite without ``force``."""
    if destination.exists() and not force:
        raise ValueError(f"refusing to overwrite existing file: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(document)
        temp_name = handle.name
    os.replace(temp_name, destination)
    return destination


_CSS = """
:root { --bg: #fff; --fg: #1a1a1a; --muted: #555; --border: #ddd; --code-bg: #f6f6f6; }
@media (prefers-color-scheme: dark) {
  :root:not(.light) { --bg: #141414; --fg: #e8e8e8; --muted: #aaa; --border: #444; --code-bg: #1e1e1e; }
}
html.dark { --bg: #141414; --fg: #e8e8e8; --muted: #aaa; --border: #444; --code-bg: #1e1e1e; }
html.light { --bg: #fff; --fg: #1a1a1a; --muted: #555; --border: #ddd; --code-bg: #f6f6f6; }
body { font-family: ui-sans-system, system-ui, sans-serif; margin: 2rem; color: var(--fg); background: var(--bg); }
h1 { font-size: 1.25rem; margin-bottom: .25rem; }
.meta { color: var(--muted); margin-bottom: 1.5rem; }
ol.steps { list-style: none; padding: 0; }
li.step { border: 1px solid var(--border); border-radius: 6px; padding: .6rem .9rem; margin-bottom: .5rem; }
li.step.failed { border-left: 4px solid #c0392b; }
li.step.passed { border-left: 4px solid #27ae60; }
li.step.running { border-left: 4px solid #2980b9; }
summary { cursor: pointer; font-weight: 600; }
details { margin-top: .5rem; }
pre { background: var(--code-bg); padding: .75rem; overflow-x: auto; white-space: pre-wrap; word-break: break-word; }
.attempt, .output { margin-left: 1rem; }
.toolbar { margin-bottom: 1rem; }
.toolbar input { padding: .3rem .5rem; }
footer { color: var(--muted); margin-top: 1.5rem; font-size: .9rem; }
"""

_JS = """
function setAll(open) {
  document.querySelectorAll('details').forEach(d => d.open = open);
}
function showFailuresOnly() {
  document.querySelectorAll('li.step').forEach(li => {
    li.style.display = li.classList.contains('failed') ? '' : 'none';
  });
}
function showAllSteps() {
  document.querySelectorAll('li.step').forEach(li => li.style.display = '');
}
function filterSteps(query) {
  const needle = query.trim().toLowerCase();
  document.querySelectorAll('li.step').forEach(li => {
    li.style.display = !needle || li.textContent.toLowerCase().includes(needle) ? '' : 'none';
  });
}
function toggleTheme() {
  const root = document.documentElement;
  root.classList.toggle('dark');
  root.classList.toggle('light', !root.classList.contains('dark'));
}
function copyOutput(button) {
  const pre = button.parentElement.querySelector('pre');
  if (!pre) return;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(pre.textContent);
  } else {
    const range = document.createRange();
    range.selectNodeContents(pre);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }
}
function jumpToFirstFailure() {
  const failed = document.querySelector('li.step.failed');
  if (!failed) return;
  const details = failed.querySelector('details');
  if (details) details.open = true;
  failed.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _status_class(status: str) -> str:
    return {
        "FAILED": "failed",
        "PASSED": "passed",
        "RUNNING": "running",
        "SKIPPED": "skipped",
        "COMPLETED": "passed",
    }.get(status, "")


def _duration(value: Any) -> str:
    return format_duration(value) if isinstance(value, (int, float)) else "—"


def _step_html(step: dict[str, Any], *, show_attempts: bool) -> str:
    parts = [f'<li class="step {_status_class(step["status"])}" id="step-{_esc(step["step_id"])}">']
    summary = (
        f"{_esc(step['step_id'])} — {_esc(step['status'])} · "
        f"{_duration(step.get('duration_seconds'))}"
    )
    if step.get("timeout_seconds") and step["duration_seconds"] is None:
        summary += f" · limit {_duration(step['timeout_seconds'])}"
    if step.get("returncode") is not None:
        summary += f" · rc={step['returncode']}"
    if step.get("agent"):
        summary += f" · {_esc(step['agent'])}"
    if step.get("reason"):
        summary += f" · {_esc(step['reason'])}"
    if step.get("wait_seconds") is not None:
        summary += f" · waited {_duration(step['wait_seconds'])}"
    if step.get("parallel_with"):
        summary += f" · ∥ {_esc(', '.join(step['parallel_with']))}"
    parts.append(f'<details class="step-body"><summary>{summary}</summary>')
    if show_attempts:
        for detail in step.get("attempt_details", []):
            retry = ""
            if detail.get("retry_disposition"):
                retry = f" · retry {_esc(detail['retry_disposition'])}"
                if detail.get("retry_next_attempt"):
                    retry += f" → attempt {detail['retry_next_attempt']}"
            parts.append(
                f'<div class="attempt" id="attempt-{_esc(step["step_id"])}-{detail["attempt"]}"'
                f' data-step="{_esc(step["step_id"])}">attempt {detail["attempt"]} · '
                f"{_duration(detail['duration_seconds'])} · rc={detail['returncode']}{retry}</div>"
            )
    if not step.get("outputs"):
        parts.append(
            "<div class='output'>No retained diagnostic output for this Step "
            "(none was declared for retention).</div>"
        )
    for output in step.get("outputs", []):
        label = _esc(output.get("name") or "output")
        if not output.get("available"):
            parts.append(
                f"<div class='output'>{label}: retained output unavailable "
                "(not retained, or exceeds the 2048-byte retention bound). "
                "Inspect via <code>oh-goon runs outputs</code>.</div>"
            )
            continue
        redacted = " (redacted)" if output.get("redacted") else ""
        truncated = " · truncated — retained prefix only" if output.get("truncated") else ""
        parts.append(
            f'<details class="output"><summary>{label}{redacted}{truncated} · '
            f"{output.get('byte_count', '?')} bytes</summary>"
            f"<button onclick='copyOutput(this)'>Copy</button>"
            f"<pre>{_esc(output['text'])}</pre></details>"
        )
    parts.append("</details></li>")
    return "".join(parts)


def render_timeline_html(
    timeline: dict[str, Any],
    *,
    show_attempts: bool = False,
    events: list[dict[str, Any]] | None = None,
) -> str:
    """Render one validated timeline projection as a standalone document."""
    header = (
        f"<h1>OH-Goon Execution Viewer</h1>"
        f"<p class='meta'>Run {_esc(timeline['fleet_run_id'])} — "
        f"{_esc(timeline['status'])} · {_duration(timeline['duration_seconds'])}</p>"
    )
    context = []
    if timeline.get("campaign_id"):
        context.append(f"campaign {_esc(timeline['campaign_id'])}")
    for key, label in (
        ("rerun_from_run_id", "rerun of"),
        ("readmitted_from_run_id", "readmitted from"),
    ):
        if timeline.get("lineage", {}).get(key):
            context.append(f"{label} {_esc(timeline['lineage'][key])}")
    if context:
        header += f"<p class='meta'>{' · '.join(context)}</p>"
    if timeline.get("liveness"):
        liveness = timeline["liveness"]
        header += (
            f"<p class='meta'>Liveness: {_esc(liveness.get('assessment'))}"
            f" (observed {_esc(liveness.get('observed_at'))})</p>"
        )
    steps_html = "".join(
        _step_html(step, show_attempts=show_attempts) for step in timeline["steps"]
    )
    events_html = ""
    if events:
        from datetime import datetime

        try:
            start = datetime.fromisoformat(str(events[0]["generated_at"]))
        except (KeyError, TypeError, ValueError):
            start = None

        def _offset(event: dict[str, Any]) -> str:
            if start is None:
                return ""
            try:
                moment = datetime.fromisoformat(str(event["generated_at"]))
                return f"+{(moment - start).total_seconds():.3f}s"
            except (KeyError, TypeError, ValueError):
                return ""

        def _row(event: dict[str, Any]) -> str:
            opening = (
                "<tr class='failure' data-failure='1'>"
                if event.get("event_type") in {"STEP_FAILED", "RUN_FAILED", "PROCESS_EXITED"}
                else "<tr>"
            )
            step_cell = _esc(event.get("step_id") or "")
            if event.get("step_id"):
                step_cell = f"<a href='#step-{_esc(event['step_id'])}'>{step_cell}</a>"
            attempt = (
                f" attempt {event['attempt_number']}"
                if event.get("attempt_number") is not None
                else ""
            )
            returncode = f" rc={event['returncode']}" if event.get("returncode") is not None else ""
            return (
                opening + f"<td>#{_esc(event.get('sequence'))}</td>"
                f"<td>{_esc(event.get('generated_at'))}</td>"
                f"<td>{_esc(_offset(event))}</td>"
                f"<td>{_esc(event.get('event_type'))}{_esc(attempt)}{_esc(returncode)}</td>"
                f"<td>{step_cell}</td></tr>"
            )

        rows = "".join(_row(event) for event in events[:2000])
        omitted = len(events) - 2000 if len(events) > 2000 else 0
        note = (
            f"<p class='meta'>Showing first 2000 of {len(events)} events; "
            "the rest remain in the durable Journal.</p>"
            if omitted
            else ""
        )
        events_html = (
            f"<h2>Journal events (chronological)</h2>{note}<table><tbody>{rows}</tbody></table>"
        )
    payload = json.dumps(timeline, sort_keys=True, ensure_ascii=True).replace("<", "\\u003c")
    return (
        "<!DOCTYPE html>\n<html lang='en'><head><meta charset='utf-8'>"
        f"<title>OH-Goon Execution Viewer — {_esc(timeline['fleet_run_id'])}</title>"
        f"<style>{_CSS}</style></head><body>"
        f"{header}"
        "<div class='toolbar'>"
        "<button onclick='setAll(true)'>Expand all</button> "
        "<button onclick='setAll(false)'>Collapse all</button> "
        "<button onclick='showFailuresOnly()'>Failures only</button> "
        "<button onclick='showAllSteps()'>Show all</button> "
        "<button onclick='jumpToFirstFailure()'>First failure</button> "
        "<button onclick='toggleTheme()'>Dark / light</button> "
        "<input type='search' placeholder='Filter steps…' oninput='filterSteps(this.value)'>"
        "</div>"
        f"<ol class='steps'>{steps_html}</ol>"
        f"{events_html}"
        f"<footer>{timeline['event_count']} events · "
        f"{timeline['collapsed_process_events']} process-lifecycle events collapsed"
        + (
            f" · incomplete history: {timeline['missing_sequence_count']} missing sequences"
            if timeline.get("incomplete_history")
            else ""
        )
        + "</footer>"
        f"<script type='application/json' id='timeline-data'>{payload}</script>"
        f"<script>{_JS}</script>"
        "</body></html>\n"
    )


def render_chain_html(
    iterations: list[dict[str, Any]],
    *,
    show_attempts: bool = False,
) -> str:
    """Render a lineage chain as one document with iteration sections."""
    parts = [
        "<!DOCTYPE html>\n<html lang='en'><head><meta charset='utf-8'>"
        "<title>OH-Goon Execution Viewer — campaign chain</title>"
        f"<style>{_CSS}</style></head><body>"
        "<h1>OH-Goon Execution Viewer</h1>"
        "<p class='meta'>Linked Run lineage, oldest first.</p>"
        "<div class='toolbar'>"
        "<button onclick='setAll(true)'>Expand all</button> "
        "<button onclick='setAll(false)'>Collapse all</button> "
        "<button onclick='showFailuresOnly()'>Failures only</button> "
        "<button onclick='showAllSteps()'>Show all</button> "
        "<button onclick='jumpToFirstFailure()'>First failure</button> "
        "<button onclick='toggleTheme()'>Dark / light</button> "
        "<input type='search' placeholder='Filter steps…' oninput='filterSteps(this.value)'>"
        "</div>",
    ]
    for index, timeline in enumerate(iterations, start=1):
        steps_html = "".join(
            _step_html(step, show_attempts=show_attempts) for step in timeline["steps"]
        )
        parts.append(
            f"<h2>Iteration {index} — {_esc(timeline['fleet_run_id'])} · "
            f"{_esc(timeline['status'])} · {_duration(timeline['duration_seconds'])}</h2>"
            f"<ol class='steps'>{steps_html}</ol>"
        )
    parts.append(f"<script>{_JS}</script></body></html>\n")
    return "".join(parts)
