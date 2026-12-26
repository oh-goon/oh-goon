"""Native CLI workflow/readback journeys across fresh process boundaries."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any

import pytest
import yaml

if TYPE_CHECKING:
    from oh_goon.runtime.database import LocalDatabase
    from oh_goon.runtime.journal import Journal
    from oh_goon.runtime.state import LocalState

ROOT = Path(__file__).resolve().parents[4]
PYTHON_FIXTURE = ROOT / "template-certification/fixtures/python/standard"
pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("uv") is None or shutil.which("git") is None,
    reason="native POSIX Git and uv required",
)


def _environment(state: Path) -> dict[str, str]:
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("OH_GOON_")
    }
    environment.update(
        OH_GOON_DB=str(state / "runtime.sqlite"),
        OH_GOON_LEAGUE_FILE=str(state / "league.yml"),
        XDG_CONFIG_HOME=str(state / "config"),
        XDG_DATA_HOME=str(state / "data"),
        XDG_STATE_HOME=str(state / "state"),
        XDG_CACHE_HOME=str(state / "cache"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        UV_PYTHON=sys.executable,
        UV_PYTHON_DOWNLOADS="never",
    )
    return environment


def _cli(
    environment: dict[str, str], cwd: Path, *arguments: str, expected: int | tuple[int, ...] = 0
) -> str:
    __tracebackhide__ = True
    executable = Path(sys.executable).with_name("oh-goon")
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        completed = subprocess.run(
            [str(executable), *arguments],
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            timeout=180,
        )
        output.seek(0)
        errors.seek(0)
        stdout = output.read(65537)
        stderr = errors.read(65537)
    assert len(stdout) <= 65536 and len(stderr) <= 65536, "Native fixture output exceeded its bound"
    text = stdout.decode("utf-8", errors="replace")
    assert completed.returncode in ((expected,) if isinstance(expected, int) else expected), (
        arguments,
        text,
        stderr.decode("utf-8", errors="replace"),
    )
    return text


def _snapshot(root: Path) -> dict[str, str]:
    """Compare semantic files; native SQLite read sidecars are not domain writes."""
    if not root.exists():
        return {}
    facts = {}
    for path in root.rglob("*"):
        if path.name in {"runtime.sqlite-wal", "runtime.sqlite-shm", "runtime.sqlite-journal"}:
            continue
        if path.is_file():
            with path.open("rb") as stream:
                facts[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return facts


def _database_snapshot(path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        names = [
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        return {
            name: hashlib.sha256(
                repr(
                    connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall()
                ).encode()
            ).hexdigest()
            for name in names
        }


def test_two_commands_execute_native_python_then_preserve_recorded_run_after_relocation(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "bundle"
    repository = bundle / "app project"
    shutil.copytree(
        PYTHON_FIXTURE,
        repository,
        ignore=shutil.ignore_patterns(".venv", "__pycache__", ".pytest_cache", "junit.xml"),
    )
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    environment = _environment(tmp_path / "original-state")
    environment["UV_CACHE_DIR"] = str(tmp_path / "native-uv-cache")
    with tempfile.TemporaryFile() as diagnostics:
        setup = subprocess.run(
            ["uv", "sync", "--locked", "--project", str(repository), "--group", "dev"],
            env=environment,
            stdout=diagnostics,
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        diagnostics.seek(0, os.SEEK_END)
        diagnostics.seek(max(0, diagnostics.tell() - 8192))
        assert setup.returncode == 0, diagnostics.read(8192).decode("utf-8", errors="replace")
    workflow = bundle / "workflow"
    initialized = json.loads(
        _cli(
            environment,
            repository,
            "init",
            "--template",
            "python/test",
            "--kind",
            "goon",
            "--repository",
            ".",
            "--output",
            str(workflow),
            "--no-input",
            "--json",
        )
    )
    assert initialized["status"] == "ready"
    assert initialized["target_registration"]["status"] == "registered"
    assert (workflow / "goon.lock").is_file()
    # The second task command uses the untouched first canonical lock from another CWD.
    receipt = json.loads(_cli(environment, tmp_path, "run", str(workflow), "--no-input", "--json"))
    run_id = receipt["fleet_run_id"]
    assert receipt["status"] == "COMPLETED" and receipt["outcome"] == "SUCCESS"
    recorded = {
        view: json.loads(_cli(environment, tmp_path, "runs", view, run_id, "--json"))
        for view in ("show", "steps", "outputs", "tape")
    }
    assert all(view["fleet_run_id"] == run_id for view in recorded.values())
    assert recorded["show"]["outcome"] == "SUCCESS"
    assert recorded["tape"]["status"] == "PASSED"
    assert all(
        step["status"] == "PASSED" and step["exit_code"] == 0
        for step in recorded["steps"]["repositories"][0]["steps"]
    )
    assert b'tests="1"' in (repository / "junit.xml").read_bytes()

    selection = workflow / "run.yml"
    lock_path = workflow / "goon.lock"
    selection_bytes, lock_bytes = selection.read_bytes(), lock_path.read_bytes()
    for fault in ("missing", "tampered", "stale-configuration"):
        if fault == "missing":
            lock_path.unlink()
        elif fault == "tampered":
            lock_path.write_bytes(lock_bytes.replace(b"sha256:", b"sha257:", 1))
        else:
            selection.write_bytes(selection_bytes + b"\n# explicitly changed caller selection\n")
        before_state = _snapshot(tmp_path / "original-state")
        before_state.pop("runtime.sqlite")
        before_database = _database_snapshot(tmp_path / "original-state/runtime.sqlite")
        before_repository = _snapshot(repository)
        before_workflow = _snapshot(workflow)
        refused = json.loads(
            _cli(
                environment,
                tmp_path,
                "run",
                str(workflow),
                "--yes",
                "--no-input",
                "--json",
                expected=2,
            )
        )
        assert refused["status"] in {"rejected", "error"}
        assert refused.get("fleet_run_id") is None
        after_state = _snapshot(tmp_path / "original-state")
        after_state.pop("runtime.sqlite")
        assert after_state == before_state
        assert _database_snapshot(tmp_path / "original-state/runtime.sqlite") == before_database
        assert _snapshot(repository) == before_repository
        assert _snapshot(workflow) == before_workflow
        selection.write_bytes(selection_bytes)
        lock_path.write_bytes(lock_bytes)

    relocated = tmp_path / "relocated"
    bundle.rename(relocated)
    relocated_workflow = relocated / "workflow"
    fresh_state = tmp_path / "relocated-state"
    fresh_environment = _environment(fresh_state)
    fresh_environment["UV_CACHE_DIR"] = environment["UV_CACHE_DIR"]
    before = _snapshot(fresh_state)
    inspected = json.loads(
        _cli(fresh_environment, tmp_path, "workflow", "inspect", str(relocated_workflow), "--json")
    )
    assert inspected["target"]["registration"] == "unavailable"
    assert _snapshot(fresh_state) == before
    refused = json.loads(
        _cli(
            fresh_environment,
            tmp_path,
            "run",
            str(relocated_workflow),
            "--yes",
            "--no-input",
            "--json",
            expected=2,
        )
    )
    assert refused["code"] == "CONFIG_TARGET_UNAVAILABLE"
    assert _snapshot(fresh_state) == before
    prepared = json.loads(
        _cli(
            fresh_environment,
            tmp_path,
            "workflow",
            "prepare",
            str(relocated_workflow),
            "--register-target",
            "--no-input",
            "--json",
        )
    )
    assert prepared["target_registration"]["path"] == str(relocated / "app project")
    assert prepared["target_registration"]["status"] == "registered"
    assert yaml.safe_load((fresh_state / "league.yml").read_text())["folders"] == [
        str(relocated / "app project")
    ]
    # Relocation and a different host scope cannot rewrite the original Run's facts.
    assert (
        json.loads(_cli(environment, tmp_path, "runs", "show", run_id, "--json"))
        == recorded["show"]
    )
    assert (
        json.loads(_cli(environment, tmp_path, "runs", "outputs", run_id, "--json"))
        == recorded["outputs"]
    )


def test_packet_b_reads_two_original_runs_with_exact_scope_and_no_mutations(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    environment = _environment(state)
    receipts = []
    repositories = []
    workflows = []
    for index, name in enumerate(("alpha", "beta")):
        repository = tmp_path / name
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
        script = f"{name}-check.sh"
        (repository / script).write_text(f"printf packet-b-{name}\nexit {0 if index == 0 else 7}\n")
        (repository / "goon.yml").write_text(
            yaml.safe_dump(
                {
                    "steps": [
                        {
                            "id": "check",
                            "run": f"sh {script}",
                        }
                    ]
                }
            )
        )
        workflow = tmp_path / f"{name}-workflow"
        workflow.mkdir()
        (workflow / "run.yml").write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "source": {"kind": "repository-goon"},
                    "target": {"repository": f"../{name}"},
                }
            )
        )
        prepared = json.loads(
            _cli(
                environment,
                tmp_path,
                "workflow",
                "prepare",
                str(workflow),
                "--register-target",
                "--no-input",
                "--json",
            )
        )
        assert prepared["_cli"]["exit_kind"] == "SUCCESS"
        receipt = json.loads(
            _cli(
                environment,
                tmp_path,
                "run",
                str(workflow),
                "--no-input",
                "--json",
                expected=0 if index == 0 else 1,
            )
        )
        assert receipt["fleet_run_id"]
        assert receipt["_cli"]["exit_kind"] == ("SUCCESS" if index == 0 else "NON_SUCCESS")
        receipts.append(receipt)
        repositories.append(repository)
        workflows.append(workflow)

    assert receipts[0]["fleet_run_id"] != receipts[1]["fleet_run_id"]
    assert receipts[0]["plan_id"] != receipts[1]["plan_id"]
    assert receipts[0]["outcome"] == "SUCCESS"
    assert receipts[1]["outcome"] != "SUCCESS"
    before_database = _database_snapshot(state / "runtime.sqlite")
    before_state = _snapshot(state)
    before_state.pop("runtime.sqlite")
    before_sources = [_snapshot(path) for path in (*repositories, *workflows)]

    shows = []
    tapes = []
    for receipt in receipts:
        run_id = receipt["fleet_run_id"]
        shown = json.loads(_cli(environment, tmp_path, "runs", "show", run_id, "--json"))
        tape = json.loads(_cli(environment, tmp_path, "runs", "tape", run_id, "--json"))
        explained = json.loads(_cli(environment, tmp_path, "runs", "explain", run_id, "--json"))
        assert shown["_cli"]["exit_kind"] == "SUCCESS"
        assert shown["outcome"] == receipt["outcome"] == explained["outcome"]
        assert shown["fleet_run_id"] == tape["fleet_run_id"] == explained["fleet_run_id"]
        assert shown["status"] == receipt["status"] == explained["status"]
        assert explained["why_not"] == tape["why_not"]
        assert explained["summary"] == tape["summary"]
        assert explained["game_tape_status"] == tape["status"]
        for tail in ((), ("--follow",)):
            unavailable = _cli(
                environment,
                tmp_path,
                "runs",
                "logs",
                run_id,
                *tail,
                *(() if tail else ("--json",)),
                expected=3,
            )
            if tail:
                assert "Transient output unavailable" in unavailable
            else:
                unavailable_report = json.loads(unavailable)
                assert unavailable_report["state"] == "UNAVAILABLE"
                assert unavailable_report["available"] is False
                assert unavailable_report["_cli"]["exit_kind"] == "EVIDENCE_UNAVAILABLE"
        shows.append(shown)
        tapes.append(tape)

    first_page = json.loads(_cli(environment, tmp_path, "runs", "list", "--limit", "1", "--json"))
    assert [row["fleet_run_id"] for row in first_page["items"]] == [receipts[1]["fleet_run_id"]]
    cursor = first_page["next_before_revision"]
    assert cursor == first_page["items"][0]["admitted_revision"]
    second_page = json.loads(
        _cli(
            environment,
            tmp_path,
            "runs",
            "list",
            "--limit",
            "1",
            "--before-revision",
            str(cursor),
            "--json",
        )
    )
    assert [row["fleet_run_id"] for row in second_page["items"]] == [receipts[0]["fleet_run_id"]]
    assert second_page["next_before_revision"] is None

    repository_ids = [tape["repositories"][0]["repository"]["repository_id"] for tape in tapes]
    assert repository_ids[0] != repository_ids[1]
    for index, receipt in enumerate(receipts):
        scoped = (
            "--repository-id",
            repository_ids[index],
            "--plan-id",
            receipt["plan_id"],
        )
        last = json.loads(_cli(environment, tmp_path, "runs", "show", "--last", *scoped, "--json"))
        assert last == shows[index]
        history = json.loads(_cli(environment, tmp_path, "runs", "list", *scoped, "--json"))
        assert [row["fleet_run_id"] for row in history["items"]] == [receipt["fleet_run_id"]]
        assert history["items"][0]["outcome"] == receipt["outcome"]
        assert history["items"][0]["targets"][0]["repository_id"] == repository_ids[index]
        refused = json.loads(
            _cli(
                environment,
                tmp_path,
                "runs",
                "show",
                "--last",
                "--repository-id",
                repository_ids[index],
                "--plan-id",
                receipts[1 - index]["plan_id"],
                "--json",
                expected=3,
            )
        )
        assert refused["_cli"]["exit_kind"] == "EVIDENCE_UNAVAILABLE"
        assert refused["fleet_run_id"] is None

    # Exercise the actual copyable Run examples without interpreting shell text.
    # Cancellation of this completed Run must refuse before sending a request.
    in_fence = False
    documented: list[list[str]] = []
    for line in (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        elif in_fence and line.startswith("oh-goon runs "):
            documented.append(shlex.split(line))
    assert documented, "Quickstart must retain executable Run readback examples"
    substitutions = {
        "RUN_ID": str(receipts[0]["fleet_run_id"]),
        "REPOSITORY_ID": str(repository_ids[0]),
        "PLAN_ID": str(receipts[0]["plan_id"]),
    }
    for command in documented:
        arguments = [substitutions.get(token, token) for token in command[1:]]
        expected_exit = {"logs": 3, "cancel": 2}.get(arguments[1], 0)
        output = _cli(environment, tmp_path, *arguments, expected=expected_exit)
        if "--json" in arguments:
            report = json.loads(output)
            assert report["_cli"]["exit_code"] == expected_exit
            if arguments[1] == "list":
                assert [row["fleet_run_id"] for row in report["items"]] == [
                    receipt["fleet_run_id"] for receipt in reversed(receipts)
                ]
            else:
                assert report["fleet_run_id"] == receipts[0]["fleet_run_id"]
            if arguments[1] == "logs":
                assert report["state"] == "UNAVAILABLE"
                assert report["_cli"]["exit_kind"] == "EVIDENCE_UNAVAILABLE"
            elif arguments[1] == "cancel":
                assert report["code"] == "INVALID_RUN_TRANSITION"
                assert report["execution_status"] == receipts[0]["status"]
                assert report["execution_terminal"] is True
                assert report["cancellation_requested"] is False
                assert report["request_attempted"] is False
        else:
            assert receipts[0]["fleet_run_id"] in output
            if arguments[1] == "logs":
                assert "Transient output unavailable" in output
    assert _database_snapshot(state / "runtime.sqlite") == before_database
    after_state = _snapshot(state)
    after_state.pop("runtime.sqlite")
    assert after_state == before_state
    assert [_snapshot(path) for path in (*repositories, *workflows)] == before_sources


def test_corrected_workflow_requires_current_lock_and_admits_a_fresh_run(
    tmp_path: Path,
) -> None:
    environment = _environment(tmp_path / "state")
    repository = tmp_path / "app"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
    script = repository / "check.sh"
    script.write_text("exit 7\n")
    goon = repository / "goon.yml"
    goon.write_text(yaml.safe_dump({"steps": [{"id": "check", "run": "sh check.sh"}]}))
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "repository-goon"},
                "target": {"repository": "../app"},
            }
        )
    )
    _cli(
        environment,
        tmp_path,
        "workflow",
        "prepare",
        str(workflow),
        "--register-target",
        "--no-input",
        "--json",
    )
    first = json.loads(
        _cli(environment, tmp_path, "run", str(workflow), "--no-input", "--json", expected=1)
    )
    original_id = first["fleet_run_id"]
    original = json.loads(_cli(environment, tmp_path, "runs", "explain", original_id, "--json"))
    assert original["outcome"] != "SUCCESS"
    assert original["why_not"] is not None
    action = original["why_not"]["safe_next_action"]
    assert "fresh" in action and "new Run ID" in action and "oh-goon run" in action

    # Correcting executable intent invalidates its first canonical lock. The
    # refused invocation must create neither a Run nor repository effects.
    script.write_text("printf 'corrected\\n' >> effect.txt\n")
    goon.write_text(yaml.safe_dump({"steps": [{"id": "check", "run": "sh check.sh --fixed"}]}))
    database = tmp_path / "state/runtime.sqlite"
    before_refusal = _database_snapshot(database)
    lock = workflow / "goon.lock"
    original_lock = lock.read_bytes()
    refused = json.loads(
        _cli(environment, tmp_path, "run", str(workflow), "--no-input", "--json", expected=2)
    )
    assert refused["_cli"]["exit_kind"] == "COMMAND_ERROR"
    assert _database_snapshot(database) == before_refusal
    assert lock.read_bytes() == original_lock
    assert not (repository / "effect.txt").exists()

    _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--no-input", "--json")
    assert lock.read_bytes() != original_lock
    corrected = json.loads(
        _cli(environment, tmp_path, "run", str(workflow), "--no-input", "--json")
    )
    assert corrected["fleet_run_id"] != original_id
    assert corrected["outcome"] == "SUCCESS"
    assert (repository / "effect.txt").read_text() == "corrected\n"
    before_readback = _database_snapshot(database)
    retained = json.loads(_cli(environment, tmp_path, "runs", "explain", original_id, "--json"))
    for field in (
        "fleet_run_id",
        "status",
        "outcome",
        "why_not",
        "source_admissions",
        "recorded_steps",
    ):
        assert retained[field] == original[field]
    for run_id in (original_id, corrected["fleet_run_id"]):
        shown = json.loads(_cli(environment, tmp_path, "runs", "show", run_id, "--json"))
        tape = json.loads(_cli(environment, tmp_path, "runs", "tape", run_id, "--json"))
        assert shown["rerun_from_run_id"] is None
        assert shown["readmitted_from_run_id"] is None
        assert tape["execution"]["rerun_from_run_id"] is None
    human = _cli(environment, tmp_path, "runs", "explain", original_id)
    assert action in human and original_id in human
    assert _database_snapshot(database) == before_readback
    assert (repository / "effect.txt").read_text() == "corrected\n"


@pytest.mark.parametrize("refusal", ["last-scope", "json-follow"])
def test_packet_b_invalid_readback_options_refuse_before_any_state_open(
    tmp_path: Path, refusal: str
) -> None:
    state = tmp_path / "must-not-open"
    arguments = (
        ("runs", "show", "--last", "--json")
        if refusal == "last-scope"
        else ("runs", "logs", "unread-run", "--follow", "--json")
    )
    report = json.loads(_cli(_environment(state), tmp_path, *arguments, expected=2))
    assert report["code"] == (
        "RUN_SCOPE_REQUIRED" if refusal == "last-scope" else "JSON_FOLLOW_UNSUPPORTED"
    )
    assert report["_cli"]["exit_kind"] == "COMMAND_ERROR"
    assert not state.exists()


@pytest.mark.parametrize("database", ["absent", "corrupt"])
def test_basic_readonly_commands_do_not_initialize_or_repair_state(
    tmp_path: Path, database: str
) -> None:
    state = tmp_path / "state"
    environment = _environment(state)
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "catalog-plan", "name": "python/quality"},
                "target": {"repository": "../repository"},
            }
        )
    )
    (repository / ".env").write_text("PRIVATE_TOKEN=private-env-sentinel\n")
    if database == "corrupt":
        state.mkdir()
        (state / "runtime.sqlite").write_bytes(b"private-corrupt-database-sentinel")
    before_state, before_repository = _snapshot(state), _snapshot(repository)
    for arguments in (
        ("--help",),
        ("--version",),
        ("templates", "list", "--json"),
        ("doctor", "--json"),
    ):
        # Basic doctor may report missing optional host tools; it stays read-only either way.
        if arguments[0] == "doctor":
            tools = json.loads(_cli(environment, tmp_path, *arguments, expected=(0, 2)))
            assert tools["scope"] == "tools"
        else:
            _cli(environment, tmp_path, *arguments)
        assert _snapshot(state) == before_state
    for command in ("inspect", "validate", "preview"):
        output = _cli(
            environment,
            tmp_path,
            "workflow",
            command,
            str(workflow),
            "--json",
            expected=2 if database == "corrupt" or command == "validate" else 0,
        )
        assert (
            "private-env-sentinel" not in output
            and "private-corrupt-database-sentinel" not in output
        )
        report = json.loads(output)
        if command == "preview" and database == "absent":
            assert report["status"] == "observed"
            assert report["target"]["registration"] == "unavailable"
            assert report["execution_authorized"] is False
        else:
            assert report["status"] in {"registration-unavailable", "rejected"}
    after_state = _snapshot(state)
    # Reading an existing database takes its original physical-identity guard.
    # A new empty guard lock is coordination metadata, never database repair.
    for added in set(after_state) - set(before_state):
        assert Path(added).parent == Path(".sqlite-authority")
        assert Path(added).suffix == ".lock"
        assert after_state.pop(added) == hashlib.sha256(b"").hexdigest()
    assert after_state == before_state
    assert _snapshot(repository) == before_repository


@contextmanager
def _http_endpoint(handler: type[BaseHTTPRequestHandler]) -> Generator[str, None, None]:
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="Controller identity requires Linux procfs")
@pytest.mark.parametrize("failover", [False, True], ids=["original", "pre-send-outage"])
def test_supervised_repair_reopens_one_terminal_campaign_without_resubmitting(
    tmp_path: Path,
    failover: bool,
) -> None:
    from tests.factories.agent_review import agent_review_case

    state = tmp_path / "state"
    state.mkdir()
    environment = _environment(state)
    reviewers: list[str] = []

    class CleanReview(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers["Content-Length"])
            assert 0 < size <= 512 * 1024
            body = json.loads(self.rfile.read(size))
            source = json.loads(body["messages"][1]["content"])
            reviewers.append(source["identity"]["reviewer"])
            review = {
                **source["identity"],
                "schema": "oh-goon.agent-review/v1",
                "verdict": "CLEAN",
                "summary": "Reviewed captured source",
                "reviewed_paths": [member["path"] for member in source["repository"]],
                "findings": [],
            }
            choice = {"finish_reason": "stop", "message": {"content": json.dumps(review)}}
            response = json.dumps({"choices": [choice]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with _http_endpoint(CleanReview) as endpoint, socket.socket() as offline:
        workflow = tmp_path / "workflow"
        _, _, repository, options = agent_review_case(workflow, endpoint=endpoint)
        candidate = repository / "code.txt"
        candidate.write_text("repaired\n")
        subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
        (state / "league.yml").write_text(
            yaml.safe_dump({"version": 1, "folders": [str(repository)]})
        )
        connection = options["connection"]
        catalog = state / "providers.json"
        providers = {"test": connection.provider.model_dump(mode="json")}
        models = {"review": connection.selection.model_dump(mode="json")}
        if failover:
            # Keep the primary TCP port reserved but not listening, so only
            # the explicitly selected alternate can receive a request.
            offline.bind(("127.0.0.1", 0))
            providers["backup"] = dict(providers["test"])
            providers["test"]["base_url"] = f"http://127.0.0.1:{offline.getsockname()[1]}"
            models["alternate"] = {
                **models["review"],
                "provider": "backup",
                "model": "backup/model",
            }
        catalog.write_text(json.dumps({"providers": providers, "models": models}))
        environment["OH_GOON_PROVIDERS_FILE"] = str(catalog)
        (workflow / "run.yml").write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "source": {"kind": "file-plan", "path": "plan.yml"},
                    "target": {"repository": str(repository)},
                    "inputs": options["inputs"],
                    "agent": {
                        "model_profile": "review",
                        "acceptance": "agentic-review",
                        "repository_root": str(repository.parent),
                        "skill_root": ".",
                    },
                    "repair": {
                        "review_passes": 2,
                        "write_roots": ["code.txt"],
                        "timeout_seconds": 60,
                        "step_timeout_seconds": 20,
                    },
                }
            )
        )
        campaign = "stable-campaign.1"
        _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
        lock = (workflow / "goon.lock").read_bytes()
        command = (
            "run",
            str(workflow),
            "--authorize-repair",
            "--supervise-repair",
            campaign,
            *(("--failover-provider", "backup:alternate") if failover else ()),
            "--json",
        )
        first = json.loads(_cli(environment, tmp_path, *command))
        assert first["stop_reason"] == "converged" and first["committed_decision_id"]
        assert first["repair_id"] == campaign and first["admitted_run_ids"][0] == campaign
        if failover:
            original, successor, verification = first["admitted_run_ids"]
            assert len({original, successor, verification}) == 3
            (switch,) = (
                record["fact"]["provider_switch"]
                for record in first["campaign"]["decision_history"]
                if record["fact"].get("provider_switch")
            )
            assert switch["fleet_run_id"] == original and switch["successor_run_id"] == successor
            assert switch["failure"]["kind"] == "pre_send_unavailable"
            assert switch["failure"]["acceptance"] == "not_sent"
        else:
            assert len(first["admitted_run_ids"]) == 2
        assert len(reviewers) == len(set(reviewers)) == 4
        before = _database_snapshot(state / "runtime.sqlite")
        observed = _cli(environment, tmp_path, "runs", "repair-recovery", campaign, "--json")
        assert json.loads(observed)["action"] == "terminal"
        assert str(tmp_path) not in observed and "providers.json" not in observed
        assert _database_snapshot(state / "runtime.sqlite") == before
        reopened = json.loads(_cli(environment, tmp_path, *command))
        assert reopened["committed_decision_id"] == first["committed_decision_id"]
        assert reopened["admitted_run_ids"] == first["admitted_run_ids"]
        original_catalog = catalog.read_bytes()
        changed = json.loads(original_catalog)
        changed["models"]["alternate" if failover else "review"]["model"] = (
            "synthetic/different-recipient"
        )
        catalog.write_text(json.dumps(changed))
        refused = json.loads(_cli(environment, tmp_path, *command, expected=2))
        assert refused["status"] == "error" and "committed_decision_id" not in refused
        catalog.write_bytes(original_catalog)
        candidate.write_text("broken\n")
        _cli(environment, tmp_path, *command, expected=2)
        candidate.write_text("repaired\n")
        (workflow / "run.yml").write_bytes((workflow / "run.yml").read_bytes() + b"\n")
        _cli(environment, tmp_path, *command, expected=2)
        assert len(reviewers) == 4
        assert (workflow / "goon.lock").read_bytes() == lock


def test_unprepared_git_source_never_acquires_from_readonly_or_run_flags(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    environment = _environment(state)
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (state / "league.yml").write_text(yaml.safe_dump({"version": 1, "folders": [str(repository)]}))
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    requests: list[str] = []

    class Denied(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            self.send_error(403)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with _http_endpoint(Denied) as endpoint:
        origin = endpoint + "/denied.git"
        (workflow / "run.yml").write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "source": {
                        "kind": "git-plan",
                        "git": origin,
                        "ref": "main",
                        "path": ".",
                        "plan": "plan.yml",
                    },
                    "target": {"repository": "../repository"},
                }
            )
        )
        before = _snapshot(tmp_path)
        for arguments in (
            ("workflow", "inspect", str(workflow), "--json"),
            ("workflow", "validate", str(workflow), "--json"),
            ("run", str(workflow), "--yes", "--no-input", "--json"),
        ):
            refused = json.loads(_cli(environment, tmp_path, *arguments, expected=2))
            assert refused["status"] == "rejected"
            assert requests == []
            assert _snapshot(tmp_path) == before
        # A denied explicit acquisition proves the endpoint instrumentation can observe native Git.
        _cli(
            environment,
            tmp_path,
            "workflow",
            "prepare",
            str(workflow),
            "--no-input",
            "--json",
            expected=2,
        )
        assert requests
        assert not (workflow / "goon.lock").exists()
        assert not (state / "runtime.sqlite").exists()


def test_retired_commands_and_v1_selection_refuse_before_state_or_execution(tmp_path: Path) -> None:
    state = tmp_path / "state"
    environment = _environment(state)
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    selection = workflow / "run.yml"
    selection.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "source": {"kind": "catalog-plan", "name": "python/quality"},
                "target": {"repository_id": "retired-opaque-target"},
                "inputs": {"private": "PRIVATE_SELECTION_SENTINEL"},
            }
        )
    )
    before = _snapshot(tmp_path)
    for arguments in (
        ("config", "inspect", str(workflow)),
        ("lock", str(workflow)),
        ("templates", "init", "python/quality"),
        ("plan", "run", str(workflow)),
        ("plan", "status", "retained-run-id"),
        ("start",),
        ("serve",),
    ):
        _cli(environment, tmp_path, *arguments, expected=2)
        assert _snapshot(tmp_path) == before
    for arguments in (
        ("workflow", "inspect"),
        ("workflow", "validate"),
        ("workflow", "prepare"),
        ("run",),
    ):
        text = _cli(environment, tmp_path, *arguments, str(workflow), "--json", expected=2)
        report = json.loads(text)
        assert report["status"] in {"error", "rejected"}
        assert "version 2" in report["safe_next_action"]
        assert "PRIVATE_SELECTION_SENTINEL" not in text
        assert _snapshot(tmp_path) == before
        assert not (workflow / "goon.lock").exists()
        assert not (state / "runtime.sqlite").exists()


def _abandoned_original_run(
    state_root: Path,
) -> tuple[LocalDatabase, Journal, LocalState, str, Path, Path]:
    """Seed valid original owners, then an out-of-band preference/projection drift."""
    from oh_goon.core.models.repository import RepositoryIdentity
    from oh_goon.core.vocabulary import OperationAction
    from oh_goon.runtime.database import LocalDatabase
    from oh_goon.runtime.execution import ExecutionCoordinator
    from oh_goon.runtime.journal import Journal
    from oh_goon.runtime.league_folders import LeagueFolderStore
    from oh_goon.runtime.scope_mutation_guard import DurableScopeMutationGuard
    from oh_goon.runtime.state import LocalState
    from tests.factories.capabilities import admit_test_run
    from tests.factories.journal import start_run

    old_repository = state_root.parent / "old-repository"
    replacement_repository = state_root.parent / "selected-repository"
    old_repository.mkdir()
    replacement_repository.mkdir()
    database = LocalDatabase(state_root / "runtime.sqlite")
    journal = Journal(database)
    execution = ExecutionCoordinator(database)
    preferences = LeagueFolderStore(state_root / "league.yml")
    state = LocalState(
        database,
        journal=journal,
        league_folders=preferences,
        mutation_guard=DurableScopeMutationGuard(execution, journal),
    )
    state.add_location(old_repository)
    run_id = "original-controller-ended"
    admit_test_run(
        journal,
        run_id,
        OperationAction.INIT,
        [RepositoryIdentity.model_validate({"path": old_repository})],
    )
    start_run(journal, run_id)
    active = journal.active_run()
    assert active is not None and active.fleet_run_id == run_id
    assert state.read_view().locations == (old_repository,)
    preferences.replace((replacement_repository,))
    for name in ("plans", "lineups"):
        directory = state_root / name
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        (directory / "user-data").write_text("preserve saved authoring")
    return database, journal, state, run_id, old_repository, replacement_repository


@pytest.mark.parametrize("entrypoint", ["ordinary-startup", "runs-readback"])
def test_run_readback_does_not_recover_interrupted_history_or_reconcile_scope(
    tmp_path: Path, entrypoint: str
) -> None:
    state_root = tmp_path / "state"
    database, journal, state, run_id, old_repository, selected_repository = _abandoned_original_run(
        state_root
    )
    environment = _environment(state_root)
    before_database = _database_snapshot(database.path)
    before_files = _snapshot(state_root)
    before_files.pop("runtime.sqlite")
    if entrypoint == "ordinary-startup":
        # The baseline must exercise the recovery/reconciliation mutations that
        # the observer mode is required to suppress, through a real CLI process.
        _cli(environment, tmp_path, "league", "scan", "--json")
        assert journal.active_run() is None
        assert journal.read_view().required_run_detail(run_id).run.status.terminal
        assert state.read_view().locations == (selected_repository,)
        assert _database_snapshot(database.path) != before_database
        return

    for command in (
        "list",
        "show",
        "explain",
        "events",
        "logs",
        "steps",
        "outputs",
        "tape",
        "handoff",
    ):
        report = json.loads(
            _cli(
                environment,
                tmp_path,
                "runs",
                command,
                *((run_id,) if command != "list" else ()),
                "--json",
                expected=3 if command == "logs" else 0,
            )
        )
        if command == "list":
            assert [item["fleet_run_id"] for item in report["items"]] == [run_id]
            assert report["items"][0]["status"] == "RUNNING"
        elif command in {"show", "explain"}:
            assert report["status"] == "RUNNING"
        elif command == "logs":
            assert report["available"] is False
        assert _database_snapshot(database.path) == before_database
    campaign = json.loads(
        _cli(environment, tmp_path, "runs", "campaign", run_id, "--json", expected=2)
    )
    assert campaign["status"] == "error"
    exported = tmp_path / "must-not-export.txt"
    _cli(
        environment,
        tmp_path,
        "runs",
        "export-artifact",
        run_id,
        "--step",
        "unrecorded",
        "--path",
        "unrecorded.txt",
        "--output",
        str(exported),
        "--json",
        expected=2,
    )
    assert not exported.exists()
    assert _database_snapshot(database.path) == before_database
    active = journal.active_run()
    assert active is not None and active.fleet_run_id == run_id
    assert state.read_view().locations == (old_repository,)
    after_files = _snapshot(state_root)
    after_files.pop("runtime.sqlite")
    assert after_files == before_files
    assert not (state_root / "content-store").exists()
    assert not (state_root / "diagnostics").exists()
    assert all((state_root / name).stat().st_mode & 0o777 == 0o755 for name in ("plans", "lineups"))


@pytest.mark.parametrize("database_state", ["absent", "incompatible"])
def test_runs_readback_refuses_unavailable_state_without_bootstrap(
    tmp_path: Path, database_state: str
) -> None:
    from oh_goon.runtime.database import LocalDatabase

    state_root = tmp_path / "state"
    path = state_root / "runtime.sqlite"
    if database_state == "incompatible":
        LocalDatabase(path)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA user_version = 999999")
    before = _snapshot(state_root)
    refused = json.loads(
        _cli(
            _environment(state_root),
            tmp_path,
            "runs",
            "show",
            "unknown-original-run",
            "--json",
            expected=2,
        )
    )
    assert refused["status"] in {"error", "rejected"}
    after = _snapshot(state_root)
    for added in set(after) - set(before):
        assert Path(added).parent == Path(".sqlite-authority")
        assert Path(added).suffix == ".lock"
        assert after.pop(added) == hashlib.sha256(b"").hexdigest()
    assert after == before
    assert not (state_root / "content-store").exists()
    assert not (state_root / "league.yml").exists()


@pytest.mark.parametrize("command", ["init", "prepare"])
def test_registration_does_not_recover_history_to_bypass_original_idle_guard(
    tmp_path: Path, command: str
) -> None:
    state_root = tmp_path / "state"
    database, journal, state, run_id, old_repository, _ = _abandoned_original_run(state_root)
    target = tmp_path / "new-target"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    workflow = tmp_path / "workflow"
    arguments: tuple[str, ...]
    if command == "prepare":
        workflow.mkdir()
        (workflow / "run.yml").write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "source": {"kind": "catalog-plan", "name": "python/quality"},
                    "target": {"repository": "../new-target"},
                }
            )
        )
        arguments = ("workflow", "prepare", str(workflow), "--register-target")
    else:
        arguments = (
            "init",
            "--template",
            "python/quality",
            "--repository",
            str(target),
            "--output",
            str(workflow),
        )
    before_database = _database_snapshot(database.path)
    before_state, before_target = _snapshot(state_root), _snapshot(target)
    before_state.pop("runtime.sqlite")
    refused = json.loads(
        _cli(_environment(state_root), tmp_path, *arguments, "--no-input", "--json", expected=2)
    )
    assert refused["status"] in {"error", "rejected"}
    assert _database_snapshot(database.path) == before_database
    active = journal.active_run()
    assert active is not None and active.fleet_run_id == run_id
    assert state.read_view().locations == (old_repository,)
    after_state = _snapshot(state_root)
    after_state.pop("runtime.sqlite")
    assert after_state == before_state
    assert _snapshot(target) == before_target
    assert not (workflow / "goon.lock").exists()
    if command == "init":
        assert not workflow.exists()
        assert not list(tmp_path.glob(".oh-goon-init-*"))


def test_missing_run_lock_refuses_before_runtime_recovery_or_scope_reconciliation(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    database, journal, state, run_id, old_repository, target = _abandoned_original_run(state_root)
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "catalog-plan", "name": "python/quality"},
                "target": {"repository": str(target)},
            }
        )
    )
    before_database = _database_snapshot(database.path)
    before_files = _snapshot(state_root)
    before_files.pop("runtime.sqlite")
    refused = json.loads(
        _cli(_environment(state_root), tmp_path, "run", str(workflow), "--json", expected=2)
    )
    assert refused["status"] in {"error", "rejected"}
    assert "missing" in json.dumps(refused).lower()
    assert _database_snapshot(database.path) == before_database
    active = journal.active_run()
    assert active is not None and active.fleet_run_id == run_id
    assert state.read_view().locations == (old_repository,)
    after_files = _snapshot(state_root)
    after_files.pop("runtime.sqlite")
    assert after_files == before_files
    assert not (workflow / "goon.lock").exists()


@pytest.mark.parametrize("source_state", ["locked", "stale-goon"])
def test_workflow_run_cannot_recover_previous_work_to_admit_its_selection(
    tmp_path: Path, source_state: str
) -> None:
    state_root = tmp_path / "state"
    database, journal, state, run_id, old_repository, target = _abandoned_original_run(state_root)
    workflow = tmp_path / "workflow"
    package = workflow / "goons/general/check"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# general/check\n")
    goon = package / "goon.yml"
    goon.write_text("steps:\n- run: echo original-source\n")
    (workflow / "plan.yml").write_text("goons:\n- import: general/check\n  from: goons\n")
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "file-plan", "path": "plan.yml"},
                "target": {"repository": str(target)},
            }
        )
    )
    environment = _environment(state_root)
    # Existing stateless preparation proves the original source/lock is valid.
    prepared = json.loads(
        _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
    )
    assert prepared["status"] == "prepared"
    if source_state == "stale-goon":
        goon.write_text("steps:\n- run: echo changed-source\n")
    before_database = _database_snapshot(database.path)
    before_files = _snapshot(state_root)
    before_files.pop("runtime.sqlite")
    before_workflow = _snapshot(workflow)
    refused = json.loads(_cli(environment, tmp_path, "run", str(workflow), "--json", expected=2))
    assert refused["status"] in {"error", "rejected"}
    assert _database_snapshot(database.path) == before_database
    active = journal.active_run()
    assert active is not None and active.fleet_run_id == run_id
    assert state.read_view().locations == (old_repository,)
    after_files = _snapshot(state_root)
    after_files.pop("runtime.sqlite")
    for added in set(after_files) - set(before_files):
        metadata = Path(added)
        assert metadata.parent == Path(".admission-locks")
        assert metadata.name.startswith("admission-") and metadata.suffix == ".lock"
        assert after_files.pop(added) == hashlib.sha256(b"").hexdigest()
    assert after_files == before_files
    assert _snapshot(workflow) == before_workflow


def _guarded_workflow_preview(
    environment: dict[str, str], cwd: Path, workflow: Path, *, expected: int = 0
) -> dict[str, Any]:
    """A fresh observer cannot hide native execution behind successful presentation."""
    program = """
import os, sys

def observe(event, arguments):
    if event in {
        'subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.fork', 'os.forkpty',
        'os.exec', 'os.spawn', 'socket.connect',
    }:
        raise AssertionError('read-only preview reached an execution or network boundary')
    if event == 'sqlite3.connect' and not os.path.exists(os.environ['OH_GOON_DB']):
        raise AssertionError('read-only preview attempted to create application state')

sys.addaudithook(observe)
from oh_goon.cli import main
raise SystemExit(main(['workflow', 'preview', sys.argv[1], '--json']))
"""
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        completed = subprocess.run(
            [sys.executable, "-I", "-c", program, str(workflow)],
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            timeout=30,
        )
        output.seek(0)
        errors.seek(0)
        stdout, stderr = output.read(65537), errors.read(65537)
    assert len(stdout) <= 65536 and len(stderr) <= 65536
    assert completed.returncode == expected, (stdout.decode(), stderr.decode())
    assert not stderr
    report = json.loads(stdout)
    assert isinstance(report, dict)
    return report


def _local_preview_workflow(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    state = tmp_path / "state"
    state.mkdir()
    environment = _environment(state)
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
    (repository / "check.sh").write_text("printf observed > executed.txt\n")
    (repository / "goon.yml").write_text("steps:\n- id: check\n  run: sh check.sh\n")
    (state / "league.yml").write_text(yaml.safe_dump({"version": 1, "folders": [str(repository)]}))
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "repository-goon"},
                "target": {"repository": "../repository"},
            }
        )
    )
    return environment, workflow, repository


def test_current_target_preview_is_a_fresh_readonly_process_without_run_authority(
    tmp_path: Path,
) -> None:
    environment, workflow, repository = _local_preview_workflow(tmp_path)
    before = _snapshot(tmp_path)
    report = _guarded_workflow_preview(environment, tmp_path, workflow)
    assert report["execution_authorized"] is False
    assert report["target"]["path"] == str(repository)
    assert report["proof"]["admission"] == "not-started"
    assert report["proof"]["execution"] == "not-started"
    assert not (repository / "executed.txt").exists()
    assert not (workflow / "goon.lock").exists()
    assert not Path(environment["OH_GOON_DB"]).exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("condition", ["strict-policy", "stale-lock"])
def test_current_target_preview_keeps_unprobed_authority_and_lock_limits(
    tmp_path: Path, condition: str
) -> None:
    environment, workflow, repository = _local_preview_workflow(tmp_path)
    baseline = _guarded_workflow_preview(environment, tmp_path, workflow)
    original_plan_id = baseline["current_target_preview"]["plan_id"]
    goon = repository / "goon.yml"
    lock = workflow / "goon.lock"
    original_lock = None
    if condition == "strict-policy":
        goon.write_text(
            yaml.safe_dump(
                {
                    "execution": {"purpose": "cicd"},
                    "steps": [{"id": "check", "run": "sh check.sh"}],
                }
            )
        )
    else:
        _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
        original_lock = lock.read_bytes()
        goon.write_text("steps:\n- id: check\n  run: sh check.sh --changed\n")
    before = _snapshot(tmp_path)
    report = _guarded_workflow_preview(environment, tmp_path, workflow)
    current = report["current_target_preview"]
    assert report["execution_authorized"] is False and current["plan_id"] is not None
    assert current["proof_limits"]["native_capabilities"] == "UNVERIFIED"
    assert current["proof_limits"]["executor"] == "NOT_PROBED"
    assert current["proof_limits"]["lock_freshness"] == "NOT_VERIFIED"
    if condition == "strict-policy":
        assert current["execution_policy"]["purpose"] == "cicd"
        assert not lock.exists() and not Path(environment["OH_GOON_DB"]).exists()
    else:
        assert current["plan_id"] != original_plan_id
        assert lock.read_bytes() == original_lock
    assert not (repository / "executed.txt").exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("condition", ["excluded-target", "replaced-reviewed-target"])
def test_current_target_preview_refuses_original_target_selection_mismatch(
    tmp_path: Path, condition: str
) -> None:
    from oh_goon.core.product_identity import repository_subject_instance_id

    environment, workflow, repository = _local_preview_workflow(tmp_path)
    baseline = _guarded_workflow_preview(environment, tmp_path, workflow)
    assert baseline["execution_authorized"] is False
    if condition == "excluded-target":
        _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
        _cli(
            environment,
            tmp_path,
            "exclude",
            str(repository),
            "--expected-repository-instance-id",
            repository_subject_instance_id(repository),
        )
        expected_code = "CONFIG_TARGET_UNAVAILABLE"
    else:
        review = json.loads(
            _cli(
                environment,
                tmp_path,
                "workflow",
                "inspect",
                str(workflow),
                "--review-source",
                "--json",
            )
        )
        authority = review["target"]["source_authority"]
        selection = workflow / "run.yml"
        data = yaml.safe_load(selection.read_text())
        data["target"]["reviewed_source"] = authority
        selection.write_text(yaml.safe_dump(data))
        reviewed = _guarded_workflow_preview(environment, tmp_path, workflow)
        assert (
            reviewed["current_target_preview"]["targets"][0]["repository_instance_id"]
            == authority["subject_instance_id"]
        )
        repository.rename(tmp_path / "original-reviewed-repository")
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True, timeout=10)
        (repository / "goon.yml").write_text("steps:\n- id: check\n  run: sh check.sh\n")
        (repository / "check.sh").write_text("printf replaced > executed.txt\n")
        assert repository_subject_instance_id(repository) != authority["subject_instance_id"]
        expected_code = "REVIEWED_SOURCE_STALE"
    before = _snapshot(tmp_path)
    report = _guarded_workflow_preview(environment, tmp_path, workflow, expected=2)
    assert report["code"] == expected_code
    assert report.get("fleet_run_id") is None
    assert not (repository / "executed.txt").exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("prepared", [False, True], ids=["missing", "cached-pinned"])
def test_current_target_preview_never_materializes_git_source_even_with_a_cached_pin(
    tmp_path: Path, prepared: bool
) -> None:
    environment, workflow, repository = _local_preview_workflow(tmp_path)
    upstream = tmp_path / "upstream"
    package = upstream / "goons/general/check"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# general/check\n")
    (package / "goon.yml").write_text("steps:\n- run: sh check.sh\n")
    (upstream / "plan.yml").write_text("goons:\n- import: general/check\n  from: goons\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(upstream)], check=True, timeout=10)
    subprocess.run(["git", "-C", str(upstream), "add", "."], check=True, timeout=10)
    subprocess.run(
        [
            "git",
            "-C",
            str(upstream),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "source",
        ],
        check=True,
        timeout=10,
    )
    (workflow / "run.yml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {
                    "kind": "git-plan",
                    "git": str(upstream),
                    "ref": "main",
                    "path": ".",
                    "plan": "plan.yml",
                },
                "target": {"repository": "../repository"},
            }
        )
    )
    if prepared:
        baseline = json.loads(
            _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
        )
        assert baseline["status"] == "prepared"
        assert (workflow / "goon.lock").is_file()
        assert any(Path(environment["XDG_CACHE_HOME"]).rglob("*.git"))
    before = _snapshot(tmp_path)
    report = _guarded_workflow_preview(environment, tmp_path, workflow, expected=2)
    assert report["code"] == "SOURCE_ACQUISITION_REQUIRED"
    assert report.get("fleet_run_id") is None
    assert not Path(environment["OH_GOON_DB"]).exists()
    assert not (repository / "executed.txt").exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("mutation", ["source", "excluded-target"])
def test_current_target_preview_cannot_admit_a_later_changed_run(
    tmp_path: Path, mutation: str
) -> None:
    from oh_goon.core.product_identity import repository_subject_instance_id

    environment, workflow, repository = _local_preview_workflow(tmp_path)
    # A real original Run makes refusal meaningful: this source and native Step work.
    prepared = json.loads(
        _cli(environment, tmp_path, "workflow", "prepare", str(workflow), "--json")
    )
    assert prepared["status"] == "prepared"
    baseline = json.loads(_cli(environment, tmp_path, "run", str(workflow), "--json"))
    assert baseline["outcome"] == "SUCCESS"
    marker = repository / "executed.txt"
    assert marker.read_text() == "observed"
    marker.unlink()
    preview = _guarded_workflow_preview(environment, tmp_path, workflow)
    assert preview["execution_authorized"] is False
    if mutation == "source":
        source = repository / "goon.yml"
        source.write_text(source.read_text().replace("sh check.sh", "sh changed.sh"))
        (repository / "changed.sh").write_text("printf changed > executed.txt\n")
    else:
        _cli(
            environment,
            tmp_path,
            "exclude",
            str(repository),
            "--expected-repository-instance-id",
            repository_subject_instance_id(repository),
        )
    database = Path(environment["OH_GOON_DB"])
    before_database = _database_snapshot(database)
    before_sources = (_snapshot(repository), _snapshot(workflow))
    refused = json.loads(_cli(environment, tmp_path, "run", str(workflow), "--json", expected=2))
    assert refused.get("fleet_run_id") is None
    assert refused["status"] in {"error", "rejected"}
    assert not marker.exists()
    assert _database_snapshot(database) == before_database
    assert (_snapshot(repository), _snapshot(workflow)) == before_sources


@pytest.mark.process
def test_verification_accounts_for_each_target_and_keeps_timeout_settlement(tmp_path: Path) -> None:
    env = _environment(tmp_path / "state")
    repos = [tmp_path / "targets" / name for name in ("alpha", "beta")]
    for repo in repos:
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        (repo / "name").write_text(repo.name)
    package = tmp_path / "goons/test/verification"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# test/verification\n")
    goon = package / "goon.yml"
    goon.write_text("steps:\n- id: check\n  run: grep alpha name\n")
    imports = "goons:\n- import: test/verification\n  from: goons\n  as: verify\n"
    plan = tmp_path / "plan.yml"
    plan.write_text(imports)
    config = tmp_path / "run.yml"
    source = {"kind": "file-plan", "path": "plan.yml"}
    config.write_text(
        yaml.safe_dump(
            {"version": 2, "source": source, "target": {"repositories": list(map(str, repos))}}
        )
    )
    _cli(env, tmp_path, "workflow", "prepare", "run.yml", "--register-target")
    mixed = json.loads(_cli(env, tmp_path, "run", "run.yml", "--json", expected=1))
    assert mixed["outcome"] == "ATTENTION_REQUIRED"
    timeline = json.loads(_cli(env, tmp_path, "runs", "timeline", mixed["fleet_run_id"], "--json"))
    assert timeline["status"] == "COMPLETED"
    assert timeline["outcome"] == timeline["game_tape_status"] == mixed["outcome"]
    rows = timeline["steps"]
    assert {s["repository_name"]: s["status"] for s in rows} == {
        "alpha": "PASSED",
        "beta": "FAILED",
    }
    assert len({s["step_execution_id"] for s in rows}) == 2
    assert {s["step_id"] for s in rows} == {"verify.check"}

    config.write_text(
        yaml.safe_dump({"version": 2, "source": source, "target": {"repository": str(repos[0])}})
    )
    plan.write_text("execution: {purpose: verification, timeout_seconds: 15}\n" + imports)
    goon.write_text("steps:\n- id: check\n  run: sleep 45\n")
    _cli(env, tmp_path, "workflow", "prepare", "run.yml")
    expired = json.loads(_cli(env, tmp_path, "run", "run.yml", "--json", expected=1))
    receipt = json.loads(_cli(env, tmp_path, "runs", "steps", expired["fleet_run_id"], "--json"))
    settlement = receipt["repositories"][0]["steps"][0]["settlement"]
    assert settlement["outcome"] == "TIMED_OUT" and settlement["cleanup"] == "VERIFIED"
    assert json.loads(_cli(env, tmp_path, "runs", "liveness", "--json"))["active_runs"] == 0
