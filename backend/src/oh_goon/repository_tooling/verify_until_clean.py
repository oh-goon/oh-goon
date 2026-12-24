"""Verify a check command until it passes clean, fixing issues between runs.

The loop is generic: run a check command, extract issues from its JSON
output, invoke a fix command with the issue report, then re-run the check
from a fresh state directory. It exits clean only when a check run reports
no issues. The built-in ``navigation-profile`` extractor treats parse failures and
overlap sample omissions (skipped/unscanned files) as issues; qualified
bounds (unresolved callers, call limits, previews, declaration-less
files, missing optional syntax providers) are not defects and never
block clean. The fix command is arbitrary: it
receives the issue report JSON on stdin and via the
``OH_GOON_VERIFY_CLEAN_ISSUES_FILE`` environment variable; when the fix
command contains ``--prompt-file -``, it receives a rendered prompt on
stdin instead. The default fix is a native agent run.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from oh_goon.engine.command import CommandResult, run_command


@dataclass(frozen=True, slots=True)
class CleanIssue:
    """One check finding that blocks a clean pass."""

    kind: str
    count: int
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "count": self.count, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class RoundRecord:
    """What one check round observed and whether its fix ran."""

    round: int
    clean: bool
    issues: tuple[CleanIssue, ...] = ()
    fix_returncode: int | None = None


@dataclass(frozen=True, slots=True)
class CleanResult:
    """The loop outcome; ``clean`` requires a check round at the target.

    ``termination`` names why the loop stopped: ``clean`` (issue count at
    or below ``target_issues``), ``stalled`` (no improvement for
    ``stall_rounds`` consecutive rounds), ``time-budget`` (the wall-clock
    budget was spent), or ``max-rounds``. ``best_round``/``best_issues``
    always identify the lowest-issue round observed, so experiments that
    never reach clean still report their best result. ``stalled`` mirrors
    ``termination == "stalled"``.
    """

    clean: bool
    rounds: int
    issues: tuple[CleanIssue, ...] = ()
    history: tuple[RoundRecord, ...] = field(default_factory=tuple)
    stalled: bool = False
    termination: str = "max-rounds"
    best_round: int | None = None
    best_issues: tuple[CleanIssue, ...] = ()
    experiment: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "clean": self.clean,
            "rounds": self.rounds,
            "stalled": self.stalled,
            "termination": self.termination,
            "best_round": self.best_round,
            "best_issues": [issue.as_dict() for issue in self.best_issues],
            "experiment": self.experiment,
            "issues": [issue.as_dict() for issue in self.issues],
            "history": [
                {
                    "round": record.round,
                    "clean": record.clean,
                    "issues": [issue.as_dict() for issue in record.issues],
                    "fix_returncode": record.fix_returncode,
                }
                for record in self.history
            ],
        }


IssueExtractor = Callable[[Any], list[CleanIssue]]


def _packet_root(packet: Any) -> dict[str, Any]:
    if not isinstance(packet, dict):
        raise ValueError("check output is not a JSON object")
    root = packet.get("profile", packet)
    if not isinstance(root, dict):
        raise ValueError("check output has no packet root")
    return root


# Exclusion reasons that are source defects, not qualified bounds:
# files with no declarations and missing optional syntax providers are
# normal, and node limits are measurement bounds, not failures.
_PARSE_FAILURE_REASONS = frozenset({"parse-failed", "native-syntax-parse-failed"})


def extract_navigation_profile_issues(packet: Any) -> list[CleanIssue]:
    """Report parse failures and overlap sample omissions as issues.

    A clean navigation profile parses every indexed file and scans its
    whole overlap sample. Unresolved callers, call limits, previews,
    declaration-less files, and missing optional syntax providers are
    qualified bounds, not defects, and are never reported here.
    """
    root = _packet_root(packet)
    coverage = root.get("coverage")
    if not isinstance(coverage, dict):
        raise ValueError("navigation-profile packet has no coverage")
    issues: list[CleanIssue] = []
    excluded = coverage.get("excluded_files")
    if isinstance(excluded, dict):
        for reason, count in sorted(excluded.items()):
            if reason in _PARSE_FAILURE_REASONS and type(count) is int and count > 0:
                issues.append(
                    CleanIssue(
                        kind="excluded-files",
                        count=count,
                        detail=f"{reason}: {count} file(s) excluded from coverage",
                    )
                )
    overlap = root.get("overlap")
    if isinstance(overlap, dict):
        skipped = overlap.get("files_skipped")
        if type(skipped) is int and skipped > 0:
            reasons = overlap.get("skip_reasons")
            first = overlap.get("first_skipped_path")
            detail = f"{skipped} overlap file(s) skipped"
            if isinstance(reasons, dict) and reasons:
                detail += f" ({', '.join(f'{n} {k}' for k, n in sorted(reasons.items()))})"
            if isinstance(first, str):
                detail += f"; first skipped: {first}"
            issues.append(CleanIssue(kind="overlap-files-skipped", count=skipped, detail=detail))
        unscanned = overlap.get("files_unscanned")
        if type(unscanned) is int and unscanned > 0:
            first = overlap.get("first_unscanned_path")
            detail = f"{unscanned} overlap file(s) unscanned (file limit reached)"
            if isinstance(first, str):
                detail += f"; first unscanned: {first}"
            issues.append(
                CleanIssue(kind="overlap-files-unscanned", count=unscanned, detail=detail)
            )
    return issues


def extract_ruff_json_issues(packet: Any) -> list[CleanIssue]:
    """Report each Ruff diagnostic from ``ruff check --output-format json``."""
    if not isinstance(packet, list):
        raise ValueError("ruff output is not a JSON diagnostic list")
    issues: list[CleanIssue] = []
    for diagnostic in packet:
        if not isinstance(diagnostic, dict):
            raise ValueError("ruff diagnostic is not a JSON object")
        location = diagnostic.get("location")
        path = diagnostic.get("filename")
        row = location.get("row") if isinstance(location, dict) else None
        column = location.get("column") if isinstance(location, dict) else None
        code = diagnostic.get("code") or "ruff"
        message = diagnostic.get("message") or "diagnostic"
        where = f"{path}:{row}:{column}" if isinstance(path, str) else "unknown location"
        issues.append(CleanIssue(kind="ruff", count=1, detail=f"{where} {code}: {message}"))
    return issues


def extract_exit_code_issues(packet: Any) -> list[CleanIssue]:
    """Clean iff the check exits 0; the exit code itself is the only signal.

    Output content is ignored, so this extractor suits checks whose
    diagnostics are free text. A non-zero exit is reported by the loop as
    a ``check-failed`` issue.
    """
    return []


EXTRACTORS: dict[str, IssueExtractor] = {
    "navigation-profile": extract_navigation_profile_issues,
    "ruff-json": extract_ruff_json_issues,
    "exit-code": extract_exit_code_issues,
}


def render_prompt(
    issues: Sequence[CleanIssue],
    *,
    check_argv: Sequence[str],
    round_no: int,
    evidence: Mapping[str, Any] | None = None,
) -> str:
    """Render the fix prompt for one round, bounded to the reported issues.

    When the check packet carries producer evidence, bind the prompt to
    it (evidence identity, repository identity, freshness) so fixes are
    made against the observed generation, not a paraphrase of it.
    """
    lines = [
        "Fix the issues reported by the following check so that a fresh run passes clean.",
        f"Check (round {round_no}): {' '.join(shlex.quote(part) for part in check_argv)}",
    ]
    if evidence:
        lines.append(
            "Evidence: " + ", ".join(f"{key}={value}" for key, value in sorted(evidence.items()))
        )
    lines.extend(["", "Issues:"])
    lines.extend(f"- [{issue.kind}] {issue.detail}" for issue in issues)
    lines.extend(
        [
            "",
            "Fix the underlying cause in the source. Do not weaken, skip, or "
            "reconfigure the check, and do not suppress the reporting of these facts.",
        ]
    )
    return "\n".join(lines) + "\n"


def _substitute(argv: Sequence[str], *, workspace: Path, state_dir: Path) -> list[str]:
    return [
        part.replace("{workspace}", str(workspace)).replace("{state_dir}", str(state_dir))
        for part in argv
    ]


def _default_run(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None,
    input_data: bytes | None,
    timeout: float,
) -> CommandResult:
    return run_command(
        *argv,
        cwd=cwd,
        env=dict(env) if env is not None else None,
        input_data=input_data,
        timeout=timeout,
        max_capture_bytes_per_stream=16 * 1024 * 1024,
    )


def _check_issues(
    result: CommandResult, extract: IssueExtractor
) -> tuple[list[CleanIssue], Mapping[str, Any] | None]:
    """Extract issues from JSON output; a non-zero exit is itself an issue.

    JSON output is extracted even when the check exits non-zero (ruff
    reports diagnostics that way). Free-text output gates on the exit
    code alone: exit 0 is clean, otherwise the stdout/stderr tail is the
    issue detail (ty reports diagnostics on stdout). Returns the issues
    and the packet root (for evidence binding), or ``None`` when the
    output was not JSON.
    """
    try:
        packet = json.loads(result.stdout)
    except json.JSONDecodeError:
        if result.returncode == 0:
            return [], None
        tail = (result.stderr + result.stdout).strip()[-400:]
        return (
            [
                CleanIssue(
                    kind="check-failed",
                    count=1,
                    detail=f"check exited {result.returncode}: {tail}",
                )
            ],
            None,
        )
    root: Mapping[str, Any] | None = None
    if isinstance(packet, dict):
        try:
            root = _packet_root(packet)
        except ValueError as exc:
            return [CleanIssue(kind="check-failed", count=1, detail=str(exc))], None
    try:
        issues = extract(packet)
    except ValueError as exc:
        return [CleanIssue(kind="check-failed", count=1, detail=str(exc))], root
    if result.returncode != 0 and not issues:
        return (
            [
                CleanIssue(
                    kind="check-failed",
                    count=1,
                    detail=f"check exited {result.returncode}: {result.stderr.strip()[-400:]}",
                )
            ],
            root,
        )
    return issues, root


def _evidence_binding(root: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Select the producer evidence fields worth binding a fix prompt to."""
    if not root:
        return None
    evidence: dict[str, Any] = {}
    for key in ("evidence_identity", "repository_identity"):
        value = root.get(key)
        if isinstance(value, str) and value:
            evidence[key] = value
    freshness = root.get("freshness")
    if isinstance(freshness, dict) and isinstance(freshness.get("state"), str):
        evidence["freshness"] = freshness["state"]
    return evidence or None


def verify_until_clean(
    check_argv: Sequence[str],
    fix_argv: Sequence[str],
    extract: IssueExtractor,
    *,
    workspace: Path,
    max_rounds: int = 5,
    check_timeout: float = 600.0,
    fix_timeout: float = 1800.0,
    run: Callable[..., CommandResult] = _default_run,
    target_issues: int = 0,
    max_seconds: float | None = None,
    stall_rounds: int = 1,
    experiment: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CleanResult:
    """Run ``check_argv`` until a stop condition, fixing between rounds.

    Each check round uses a fresh state directory so the re-run observes
    the current workspace, never a cached result. ``{workspace}`` and
    ``{state_dir}`` placeholders in the check argv are substituted per
    round. The fix command receives the issue report JSON on stdin and
    via ``OH_GOON_VERIFY_CLEAN_ISSUES_FILE``; when it contains
    ``--prompt-file -``, it receives a rendered prompt on stdin instead.

    Stop conditions, checked in order: clean (total issue count at or
    below ``target_issues``), stalled (``stall_rounds`` consecutive rounds
    without a strict total-count improvement), time budget (``max_seconds``
    of wall clock spent, checked before each round), then ``max_rounds``.
    Experiments that never reach clean still report ``best_round`` and
    ``best_issues``.
    """
    if type(max_rounds) is not int or not 1 <= max_rounds <= 20:
        raise ValueError("max_rounds must be between 1 and 20")
    if type(target_issues) is not int or target_issues < 0:
        raise ValueError("target_issues must be a non-negative integer")
    if type(stall_rounds) is not int or stall_rounds < 1:
        raise ValueError("stall_rounds must be a positive integer")
    if max_seconds is not None and max_seconds <= 0:
        raise ValueError("max_seconds must be positive")
    if not check_argv or not fix_argv:
        raise ValueError("check and fix commands must be non-empty")
    root = workspace.expanduser().resolve()
    history: list[RoundRecord] = []
    best_round: int | None = None
    best_issues: tuple[CleanIssue, ...] = ()
    previous_count: int | None = None
    non_improving = 0
    started = clock()
    with tempfile.TemporaryDirectory(prefix="oh-goon-verify-clean-") as directory:
        work = Path(directory)
        for round_no in range(1, max_rounds + 1):
            if max_seconds is not None and round_no > 1 and clock() - started > max_seconds:
                return CleanResult(
                    clean=False,
                    rounds=round_no - 1,
                    issues=history[-1].issues if history else (),
                    history=tuple(history),
                    termination="time-budget",
                    best_round=best_round,
                    best_issues=best_issues,
                    experiment=experiment,
                )
            state_dir = work / f"state-{round_no}"
            state_dir.mkdir()
            result = run(
                _substitute(check_argv, workspace=root, state_dir=state_dir),
                cwd=root,
                env=None,
                input_data=None,
                timeout=check_timeout,
            )
            issues, packet_root = _check_issues(result, extract)
            total = sum(issue.count for issue in issues)
            if best_round is None or total < sum(issue.count for issue in best_issues):
                best_round, best_issues = round_no, tuple(issues)
            if total <= target_issues:
                history.append(RoundRecord(round=round_no, clean=True, issues=tuple(issues)))
                return CleanResult(
                    clean=True,
                    rounds=round_no,
                    issues=tuple(issues),
                    history=tuple(history),
                    termination="clean",
                    best_round=best_round,
                    best_issues=best_issues,
                    experiment=experiment,
                )
            if previous_count is not None and total >= previous_count:
                non_improving += 1
            else:
                non_improving = 0
            previous_count = total
            if non_improving >= stall_rounds:
                history.append(RoundRecord(round=round_no, clean=False, issues=tuple(issues)))
                return CleanResult(
                    clean=False,
                    rounds=round_no,
                    issues=tuple(issues),
                    history=tuple(history),
                    stalled=True,
                    termination="stalled",
                    best_round=best_round,
                    best_issues=best_issues,
                    experiment=experiment,
                )
            if round_no == max_rounds:
                history.append(RoundRecord(round=round_no, clean=False, issues=tuple(issues)))
                return CleanResult(
                    clean=False,
                    rounds=round_no,
                    issues=tuple(issues),
                    history=tuple(history),
                    termination="max-rounds",
                    best_round=best_round,
                    best_issues=best_issues,
                    experiment=experiment,
                )
            report_path = work / f"issues-{round_no}.json"
            report_path.write_text(
                json.dumps([issue.as_dict() for issue in issues], indent=2) + "\n",
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["OH_GOON_VERIFY_CLEAN_ISSUES_FILE"] = str(report_path)
            if "--prompt-file" in fix_argv and "-" in fix_argv:
                input_data = render_prompt(
                    issues,
                    check_argv=check_argv,
                    round_no=round_no,
                    evidence=_evidence_binding(packet_root),
                ).encode("utf-8")
            else:
                input_data = report_path.read_bytes()
            fix_result = run(
                list(fix_argv),
                cwd=root,
                env=env,
                input_data=input_data,
                timeout=fix_timeout,
            )
            history.append(
                RoundRecord(
                    round=round_no,
                    clean=False,
                    issues=tuple(issues),
                    fix_returncode=fix_result.returncode,
                )
            )
    raise AssertionError("unreachable")


@dataclass(frozen=True, slots=True)
class DirectoryResult:
    """Aggregate outcome of running the loop once per subdirectory."""

    directory: str
    repos: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "directory": self.directory,
            "repos": list(self.repos),
            "clean": sum(1 for repo in self.repos if repo["result"]["clean"]),
            "total": len(self.repos),
        }


def verify_directory(
    check_argv: Sequence[str],
    fix_argv: Sequence[str],
    extract: IssueExtractor,
    *,
    directory: Path,
    max_rounds: int = 5,
    check_timeout: float = 600.0,
    fix_timeout: float = 1800.0,
    run: Callable[..., CommandResult] = _default_run,
    target_issues: int = 0,
    max_seconds: float | None = None,
    stall_rounds: int = 1,
    experiment: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> DirectoryResult:
    """Run the verify-until-clean loop once per immediate subdirectory.

    Each subdirectory is its own workspace with fresh state per round;
    hidden directories are skipped. ``{workspace}`` in the check argv
    resolves to the subdirectory being processed. The aggregate reports
    one result per repo in name order, so a fleet-wide pass always shows
    which repos reached clean and which stalled or exhausted their
    budget.
    """
    root = directory.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"directory does not exist: {directory}")
    candidates = sorted(
        child for child in root.iterdir() if child.is_dir() and not child.name.startswith(".")
    )
    if not candidates:
        raise ValueError(f"no subdirectories found under {root}")
    repos: list[dict[str, Any]] = []
    for child in candidates:
        result = verify_until_clean(
            check_argv,
            fix_argv,
            extract,
            workspace=child,
            max_rounds=max_rounds,
            check_timeout=check_timeout,
            fix_timeout=fix_timeout,
            run=run,
            target_issues=target_issues,
            max_seconds=max_seconds,
            stall_rounds=stall_rounds,
            experiment=experiment,
            clock=clock,
        )
        repos.append({"name": child.name, "result": result.as_dict()})
    return DirectoryResult(directory=str(root), repos=tuple(repos))


def _default_check_argv(path: str, limit: int) -> list[str]:
    return [
        "hashmarks",
        "--workspace",
        "{workspace}",
        "--state-dir",
        "{state_dir}",
        "navigation-profile",
        "--path",
        path,
        "--limit",
        str(limit),
        "--overlap",
        "--overlap-file-limit",
        "4096",
    ]


def _default_fix_argv(agent: str, workspace: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "oh_goon",
        "ai",
        "--agent",
        agent,
        "--headless",
        "--workspace",
        str(workspace),
        "--prompt-file",
        "-",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oh-goon-verify-clean",
        description="Run a check command, fix its issues, and re-run from fresh state until clean.",
    )
    parser.add_argument("--workspace", type=Path, default=Path("."))
    parser.add_argument(
        "--directory",
        type=Path,
        help="Run the loop once per immediate subdirectory instead of --workspace",
    )
    parser.add_argument("--path", default=".", help="Navigation scope for the default check")
    parser.add_argument("--limit", type=int, default=16, help="Default check target limit")
    parser.add_argument("--check", help="Check command (shlex-split); stdout must be JSON")
    parser.add_argument(
        "--extractor",
        default="navigation-profile",
        choices=sorted(EXTRACTORS),
        help="Issue extractor for the check output",
    )
    parser.add_argument(
        "--fix", help="Fix command (shlex-split); receives the issue report on stdin"
    )
    parser.add_argument("--agent", default="codex", help="Default fix agent (oh-goon ai)")
    parser.add_argument("--max-rounds", type=int, default=5)
    parser.add_argument("--max-seconds", type=float, help="Wall-clock budget for the loop")
    parser.add_argument(
        "--stall-rounds",
        type=int,
        default=1,
        help="Stop after this many consecutive rounds without improvement",
    )
    parser.add_argument(
        "--target-issues",
        type=int,
        default=0,
        help="Stop clean when the issue count is at or below this target",
    )
    parser.add_argument("--experiment", help="Experiment name recorded in the receipt")
    parser.add_argument("--check-timeout", type=float, default=600.0)
    parser.add_argument("--fix-timeout", type=float, default=1800.0)
    parser.add_argument(
        "--receipt",
        type=Path,
        help="Write the durable JSON result receipt to this path",
    )
    args = parser.parse_args(argv)
    workspace = args.workspace.expanduser().resolve()
    check_argv = (
        shlex.split(args.check) if args.check else _default_check_argv(args.path, args.limit)
    )
    fix_argv = shlex.split(args.fix) if args.fix else _default_fix_argv(args.agent, workspace)
    if args.directory is not None:
        aggregate = verify_directory(
            check_argv,
            fix_argv,
            EXTRACTORS[args.extractor],
            directory=args.directory,
            max_rounds=args.max_rounds,
            check_timeout=args.check_timeout,
            fix_timeout=args.fix_timeout,
            target_issues=args.target_issues,
            max_seconds=args.max_seconds,
            stall_rounds=args.stall_rounds,
            experiment=args.experiment,
        )
        payload = aggregate.as_dict()
        if args.receipt is not None:
            receipt_path = args.receipt.expanduser()
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0 if payload["clean"] == payload["total"] else 1
    result = verify_until_clean(
        check_argv,
        fix_argv,
        EXTRACTORS[args.extractor],
        workspace=workspace,
        max_rounds=args.max_rounds,
        check_timeout=args.check_timeout,
        fix_timeout=args.fix_timeout,
        target_issues=args.target_issues,
        max_seconds=args.max_seconds,
        stall_rounds=args.stall_rounds,
        experiment=args.experiment,
    )
    for record in result.history:
        print(
            f"round {record.round}: {'clean' if record.clean else f'{len(record.issues)} issue(s)'}"
            + (f", fix exit {record.fix_returncode}" if record.fix_returncode is not None else ""),
            file=sys.stderr,
        )
    if args.receipt is not None:
        receipt_path = args.receipt.expanduser()
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(result.as_dict(), indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result.as_dict(), indent=2))
    return 0 if result.clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
