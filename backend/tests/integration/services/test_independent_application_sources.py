"""Independent applications use canonical source, native commands and Run history."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any, BinaryIO

import pytest
import yaml

from oh_goon.core.path_layouts import ApplicationStatePathLayout
from oh_goon.core.product_identity import repository_id
from oh_goon.integrations.git_source_preparation import git_source_cache

ROOT = Path(__file__).resolve().parents[4]
ORDERS = ROOT / "templates/goons/general/orders-taskflow"
pytestmark = [
    pytest.mark.skipif(
        os.name != "posix" or shutil.which("uv") is None,
        reason="native POSIX Git and uv required",
    ),
]


def _git(repository: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", "-C", str(repository), *arguments], text=True).strip()


def _commit(repository: Path) -> str:
    _git(repository, "add", ".")
    _git(
        repository,
        "-c",
        "user.name=Application fixture",
        "-c",
        "user.email=application@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "application source",
    )
    return _git(repository, "rev-parse", "HEAD")


def _orders_application(
    repository: Path, subdirectory: str = ".", *, initialize_git: bool = True
) -> Path:
    application = repository / subdirectory
    shutil.copytree(
        ORDERS,
        application,
        ignore=shutil.ignore_patterns(
            "goon.yml", "run.yml", "goon.lock", ".venv", "__pycache__", ".pytest_cache", ".showcase"
        ),
    )
    assert not (application / "goon.yml").exists()
    (repository / ".gitignore").write_text(
        "**/.venv/\n**/__pycache__/\n**/.pytest_cache/\n**/.showcase/\n", encoding="utf-8"
    )
    if initialize_git:
        _git(repository, "init", "-q", "-b", "main")
        _commit(repository)
    return application


def _cli_environment(tmp_path: Path) -> dict[str, str]:
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("OH_GOON_")
    }
    environment.update(
        OH_GOON_DB=str(tmp_path / "runtime.sqlite"),
        OH_GOON_LEAGUE_FILE=str(tmp_path / "league.yml"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_DATA_HOME=str(tmp_path / "data"),
        XDG_STATE_HOME=str(tmp_path / "state"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        UV_CACHE_DIR=str(tmp_path / "uv-cache"),
        UV_OFFLINE="1",
    )
    return environment


def _cli(tmp_path: Path, environment: dict[str, str]) -> Callable[..., str]:
    executable = Path(sys.executable).with_name("oh-goon")

    def invoke(*arguments: str, expected: int = 0) -> str:
        completed = subprocess.run(
            [str(executable), *arguments],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert completed.returncode == expected, (
            arguments,
            completed.stdout[-8192:],
            completed.stderr[-8192:],
        )
        return completed.stdout

    return invoke


def _registered_target(cli: Callable[..., str], repository: Path) -> str:
    cli("league", "add-folder", str(repository))
    league = json.loads(cli("league", "scan", "--json"))
    target = next(
        team["repository"]
        for team in league["teams"]
        if Path(team["repository"]["path"]) == repository
    )
    return str(target["repository_id"])


def _workflow(
    root: Path, target: Path | None, application: dict[str, str], *, lock_mode: str = "frozen"
) -> Path:
    package = root / "goons/general/independent-orders"
    package.mkdir(parents=True)
    declaration = yaml.safe_load((ORDERS / "goon.yml").read_text(encoding="utf-8"))
    declaration["application"] = application
    declaration["uv"] = {"lock_mode": lock_mode}
    (package / "goon.yml").write_text(yaml.safe_dump(declaration, sort_keys=False))
    (package / "README.md").write_text(
        "# general/independent-orders\n\nInvoke the independently selected orders application.\n"
    )
    (root / "plan.yml").write_text(
        "goons:\n- import: general/independent-orders\n  from: ./goons\n"
    )
    selection = root / "run.yml"
    selection.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "file-plan", "path": "plan.yml"},
                "target": {"repository": str(target)}
                if target is not None
                else {"kind": "application"},
            },
            sort_keys=False,
        )
    )
    return selection


def _select(selection: Path, fixture: str) -> None:
    payload = yaml.safe_load(selection.read_text())
    payload["inputs"] = {"fixture": fixture}
    selection.write_text(yaml.safe_dump(payload, sort_keys=False))


def _run_and_read(
    cli: Callable[..., str], selection: Path, total: str | None, *, repository_id: str
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    receipt = json.loads(cli("run", str(selection), "--json", expected=0 if total else 1))
    assert receipt["status"] == "COMPLETED"
    run_id = str(receipt["fleet_run_id"])
    tape = json.loads(cli("runs", "tape", run_id, "--json"))
    outputs = json.loads(cli("runs", "outputs", run_id, "--json"))
    steps = tape["repositories"][0]["steps"]
    assert [step["step_id"].rsplit(".", 1)[-1] for step in steps] == [
        "extract",
        "transform",
        "load",
    ]
    if total is None:
        assert receipt["outcome"] != "SUCCESS"
        assert tape["status"] == "ATTENTION_REQUIRED"
        assert [step["status"] for step in steps] == ["PASSED", "FAILED", "SKIPPED"]
        assert steps[1]["exit_code"] != 0
        assert outputs["repositories"][0]["steps"][2]["artifacts"] == []
    else:
        assert receipt["outcome"] == "SUCCESS" and tape["status"] == "PASSED"
        assert [step["status"] for step in steps] == ["PASSED"] * 3
        result = (json.dumps({"total_order_value": total}) + "\n").encode()
        artifact = outputs["repositories"][0]["steps"][2]["artifacts"][0]
        assert artifact["status"] == "PRESENT"
        assert artifact["sha256"] == hashlib.sha256(result).hexdigest()
        assert artifact["byte_count"] == len(result)
        retained = artifact["retained_object"]
        assert retained is not None and retained["kind"] == "file"
        assert retained["byte_count"] == len(result)
        assert (
            retained["owner_repository_id"]
            == outputs["repositories"][0]["repository"]["repository_id"]
            == repository_id
        )
        produced_total = outputs["repositories"][0]["steps"][1]["outputs"][0]
        assert produced_total["sha256"] == hashlib.sha256(total.encode()).hexdigest()
    return run_id, tape, outputs


@pytest.mark.daily
def test_local_application_uses_unchanged_native_code_and_keeps_three_run_history(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    target = _registered_target(cli, repository)
    selected = _workflow(tmp_path / "workflow", repository, {"path": str(application)})

    # This is the actual standalone orders application, without its workflow.
    # Native development installs the same entrypoint the separate Goon invokes.
    sync = subprocess.run(
        ["uv", "sync", "--project", str(application), "--frozen", "--no-default-groups"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert sync.returncode == 0, sync.stderr
    developer_marker = application / ".venv/developer-owned"
    developer_marker.write_bytes(b"native developer environment")
    developer_configuration = (application / ".venv/pyvenv.cfg").read_bytes()
    direct_output = tmp_path / "native-development"
    direct_output.mkdir()
    direct = subprocess.run(
        [str(application / ".venv/bin/orders-pipeline"), "run", "--fixture", "official"],
        cwd=direct_output,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert direct.returncode == 0, direct.stderr
    assert json.loads((direct_output / ".showcase/result.json").read_text()) == {
        "total_order_value": "1236.70"
    }
    inspection = json.loads(cli("workflow", "inspect", str(selected), "--json"))
    assert inspection["status"] == "inputs-valid"

    history = []
    for fixture, total in (("official", "1236.70"), ("invalid", None), ("changed", "60.00")):
        _select(selected, fixture)
        cli("workflow", "prepare", str(selected))
        run_id, tape, outputs = _run_and_read(cli, selected, total, repository_id=target)
        steps = tape["repositories"][0]["steps"]
        source = steps[0]["project_source"]
        assert source["application"] == {"path": str(application)}
        assert all(step["project_source"] == source for step in steps)
        assert all(step["uv"]["lock_mode"] == "frozen" for step in steps)
        for step in steps:
            for attempt in step["attempts"]:
                assert attempt["uv_preparation"]["lock_mode"] == "frozen"
                assert attempt["uv_preparation"]["freshness"] == "not_checked"
                assert attempt["supervisor"]["final_process_group_quiescent"] is True
        assert not (application / ".showcase").exists()
        assert developer_marker.read_bytes() == b"native developer environment"
        assert (application / ".venv/pyvenv.cfg").read_bytes() == developer_configuration
        scratch = ApplicationStatePathLayout.from_database(
            Path(environment["OH_GOON_DB"])
        ).run_workspaces
        assert scratch.is_dir() and list(scratch.iterdir()) == []
        history.append((run_id, tape, outputs))

    assert len({run_id for run_id, _, _ in history}) == 3
    assert (
        len(
            {
                tape["repositories"][0]["steps"][0]["project_source"]["content_sha256"]
                for _, tape, _ in history
            }
        )
        == 1
    )
    assert _git(repository, "status", "--porcelain") == ""
    source_file = application / "src/orders_pipeline/data/official.json"
    original = source_file.read_bytes()
    source_file.write_text('{"1001":5.00}\n')
    cli("run", str(selected), "--json", expected=2)
    source_file.write_bytes(original)

    # Fresh CLI processes consume historical facts after the authoring tree and
    # all attempt workspaces are gone; later success cannot rewrite old failure.
    shutil.rmtree(selected.parent)
    for run_id, original_tape, original_outputs in history:
        reopened = json.loads(cli("runs", "tape", run_id, "--json"))
        for field in ("status", "execution_reference", "configuration", "repositories"):
            assert reopened[field] == original_tape[field]
        assert (
            json.loads(cli("runs", "outputs", run_id, "--json"))["repositories"]
            == (original_outputs["repositories"])
        )


@pytest.mark.daily
@pytest.mark.parametrize("subdirectory", (".", "nested/project"), ids=("root", "subdirectory"))
def test_git_application_keeps_its_own_pin_across_ref_changes_and_cache_loss(
    tmp_path: Path, subdirectory: str
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository, subdirectory)
    original_commit = _git(repository, "rev-parse", "HEAD")
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    target = _registered_target(cli, repository)
    coordinates = {"git": str(repository), "ref": "main", "path": subdirectory}
    selected = _workflow(tmp_path / "workflow", repository, coordinates)
    cli("workflow", "prepare", str(selected))
    lock_path = selected.with_name("goon.lock")
    original_lock = yaml.safe_load(lock_path.read_text())

    def pin() -> dict[str, Any]:
        return next(
            source
            for source in yaml.safe_load(lock_path.read_text())["execution_sources"]
            if source["kind"] == "application"
        )

    assert pin()["commit"] == original_commit
    _, original_tape, _ = _run_and_read(cli, selected, "1236.70", repository_id=target)
    captured = original_tape["repositories"][0]["steps"][0]["project_source"]
    assert {
        field: captured["application"][field] for field in (*coordinates, "kind", "commit")
    } == {
        **coordinates,
        "kind": "application",
        "commit": original_commit,
    }
    (application / "src/orders_pipeline/data/official.json").write_text('{"1001":5.00}\n')
    changed_commit = _commit(repository)
    cli("workflow", "prepare", str(selected))
    assert yaml.safe_load(lock_path.read_text()) == original_lock
    cli("workflow", "prepare", str(selected), "--refresh", "goons")
    assert pin()["commit"] == original_commit
    shutil.rmtree(git_source_cache(environment))
    _, retained_tape, _ = _run_and_read(cli, selected, "1236.70", repository_id=target)
    assert retained_tape["repositories"][0]["steps"][0]["project_source"] == captured
    cli("workflow", "prepare", str(selected), "--refresh", "applications")
    assert pin()["commit"] == changed_commit
    _, refreshed_tape, _ = _run_and_read(cli, selected, "5.00", repository_id=target)
    refreshed = refreshed_tape["repositories"][0]["steps"][0]["project_source"]
    assert refreshed["application"]["commit"] == changed_commit
    assert refreshed["content_sha256"] != captured["content_sha256"]
    assert not (application / ".venv").exists()
    assert not (application / ".showcase").exists()


@pytest.mark.daily
def test_registered_filesystem_application_runs_and_exports_without_git(tmp_path: Path) -> None:
    repository = tmp_path / "plain application"
    application = _orders_application(repository, initialize_git=False)
    original_lock = (application / "uv.lock").read_bytes()
    original_source = (application / "src/orders_pipeline/operations.py").read_bytes()
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    cli("league", "add-folder", str(repository))
    assert json.loads(cli("league", "scan", "--json"))["teams"] == []
    workflow = tmp_path / "workflow"
    cli(
        "init",
        "--template",
        "general/orders-taskflow",
        "--kind",
        "goon",
        "--repository",
        str(repository),
        "--output",
        str(workflow),
    )
    selection = workflow / "run.yml"
    target = repository_id(repository)
    package = workflow / "goons/general/independent-orders"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# general/independent-orders\n")
    (package / "goon.yml").write_text(
        yaml.safe_dump(
            {
                "runtime": "python",
                "application": {"path": str(application)},
                "uv": {"lock_mode": "frozen"},
                "steps": [
                    {
                        "run": "orders-pipeline run --fixture official",
                        "artifacts": [
                            {"path": ".showcase/result.json", "retention": "content_store"}
                        ],
                    }
                ],
            }
        )
    )
    (workflow / "plan.yml").write_text(
        "goons:\n- import: general/independent-orders\n  from: ./goons\n"
    )
    selected = yaml.safe_load(selection.read_text())
    selected.pop("inputs", None)
    selection.write_text(yaml.safe_dump(selected))
    cli("workflow", "prepare", str(selection))
    receipt = json.loads(cli("run", str(selection), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    run_id = receipt["fleet_run_id"]
    tape = json.loads(cli("runs", "tape", run_id, "--json"))
    recorded_repository = tape["repositories"][0]
    assert recorded_repository["repository"]["repository_id"] == target
    assert Path(recorded_repository["repository"]["path"]) == repository
    (step,) = recorded_repository["steps"]
    assert step["status"] == "PASSED" and step["settlement"]["cleanup"] == "VERIFIED"
    assert step["project_source"]["application"] == {"path": str(application)}
    (artifact,) = step["artifacts"]
    assert artifact["retained_object"]["owner_repository_id"] == target
    assert (application / "uv.lock").read_bytes() == original_lock
    assert (application / "src/orders_pipeline/operations.py").read_bytes() == original_source
    assert not (repository / ".git").exists()
    assert not (application / ".venv").exists() and not (application / ".showcase").exists()
    scratch = ApplicationStatePathLayout.from_database(
        Path(environment["OH_GOON_DB"])
    ).run_workspaces
    assert list(scratch.iterdir()) == []
    shutil.rmtree(repository)
    shutil.rmtree(workflow)
    reopened = json.loads(cli("runs", "tape", run_id, "--json"))
    assert reopened["repositories"] == tape["repositories"]
    destination = tmp_path / "retained-orders.json"
    exported = json.loads(
        cli(
            "runs",
            "export-artifact",
            run_id,
            "--step",
            step["step_id"],
            "--path",
            artifact["path"],
            "--output",
            str(destination),
            "--json",
        )
    )
    expected = (json.dumps({"total_order_value": "1236.70"}) + "\n").encode()
    assert destination.read_bytes() == expected
    assert exported["sha256"] == artifact["sha256"] == hashlib.sha256(expected).hexdigest()
    assert exported["repository_id"] == target


@contextmanager
def _public_application_origin(
    root: Path,
    repository: Path,
    handler: type[SimpleHTTPRequestHandler] = SimpleHTTPRequestHandler,
) -> Iterator[dict[str, str]]:
    # Serve only a disposable bare origin. Git's HTTP transport fetches the real commit.
    bare = root / "orders.git"
    _git(root, "clone", "--bare", str(repository), str(bare))
    _git(bare, "update-server-info")
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(handler, directory=str(bare))) as origin:
        thread = Thread(target=origin.serve_forever)
        thread.start()
        try:
            yield {"git": f"http://127.0.0.1:{origin.server_port}", "ref": "main", "path": "orders"}
        finally:
            origin.shutdown()
            thread.join()


def _advance_orders_origin(source: Path, application: Path, bare: Path) -> str:
    (application / "src/orders_pipeline/data/official.json").write_text('{"1001":5.00}\n')
    advanced = _commit(source)
    _git(source, "push", str(bare), "main")
    _git(bare, "update-server-info")
    return advanced


@pytest.mark.process
@pytest.mark.parametrize("operation", ["refresh", "run"])
def test_interrupted_application_fetch_preserves_lock_and_prior_run(
    tmp_path: Path, operation: str
) -> None:
    source = tmp_path / "source"
    application = _orders_application(source, "orders")
    original = _git(source, "rev-parse", "HEAD")
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    cache = git_source_cache(environment)
    interrupted, restored = Event(), Event()
    cut_path = ""

    class InterruptObject(SimpleHTTPRequestHandler):
        def copyfile(self, source: BinaryIO, outputfile: BinaryIO) -> None:
            if self.path == cut_path and not restored.is_set():
                # Git has received the successful response and full Content-Length.
                # End the body inside the requested loose object, before checkout.
                outputfile.write(source.read(1))
                self.close_connection = True
                interrupted.set()
                return
            super().copyfile(source, outputfile)

    with _public_application_origin(tmp_path, source, InterruptObject) as origin:
        selection = _workflow(tmp_path / "workflow", None, origin)
        prepare = ("workflow", "prepare", str(selection), "--json")
        run = ("run", str(selection), "--json")
        cli(*prepare)
        lock_path = selection.with_name("goon.lock")
        locked = lock_path.read_bytes()
        (pin,) = yaml.safe_load(locked)["execution_sources"]
        assert pin["commit"] == original
        first = json.loads(cli(*run))
        assert first["outcome"] == "SUCCESS"
        prior = first["fleet_run_id"]
        before = json.loads(cli("runs", "events", prior, "--json"))
        advanced = _advance_orders_origin(source, application, tmp_path / "orders.git")
        (mirror,) = cache.glob("*.git")
        inventory = ("cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
        original_objects = _git(mirror, *inventory)
        assert (
            original in original_objects.splitlines()
            and advanced not in original_objects.splitlines()
        )
        if operation == "refresh":
            # Refresh an existing mirror, leaving the prior pin usable on failure.
            request = (*prepare, "--refresh", "applications")
            wanted = advanced
        else:
            # A locked Run must reacquire the original commit even after the ref moves.
            cache.rename(tmp_path / "evicted")
            request = run
            wanted = original
        blob = _git(source, "rev-parse", f"{wanted}:orders/src/orders_pipeline/data/official.json")
        cut_path = f"/objects/{blob[:2]}/{blob[2:]}"
        cli(*request, expected=2)
        assert interrupted.is_set()
        assert lock_path.read_bytes() == locked
        directories = {path for path in cache.glob("*") if path.is_dir()}
        if operation == "refresh":
            assert directories == {mirror}
            assert _git(mirror, *inventory) == original_objects
        else:
            assert not directories
        after = json.loads(cli("runs", "events", prior, "--json"))
        assert after["events"] == before["events"]
        assert after["journal_revision"] == before["journal_revision"]
        assert [
            item["fleet_run_id"] for item in json.loads(cli("runs", "list", "--json"))["items"]
        ] == [prior]

        restored.set()
        if operation == "refresh":
            cli(*request)
        else:
            retry = json.loads(cli(*request))
            assert lock_path.read_bytes() == locked

    if operation == "refresh":
        # No network is available now. The refreshed pin must be usable from the cache.
        retry = json.loads(cli(*run))
    assert retry["outcome"] == "SUCCESS"
    (pin,) = yaml.safe_load(lock_path.read_bytes())["execution_sources"]
    assert pin["commit"] == wanted
    current = retry["fleet_run_id"]
    assert current != prior
    history = json.loads(cli("runs", "list", "--json"))
    assert [item["fleet_run_id"] for item in history["items"]] == [current, prior]
    for run_id, commit, total in (
        (prior, original, "1236.70"),
        (current, wanted, "5.00" if operation == "refresh" else "1236.70"),
    ):
        tape = json.loads(cli("runs", "tape", run_id, "--json"))
        steps = tape["application"]["steps"]
        assert [step["project_source"]["application"]["commit"] for step in steps] == [commit] * 3
        (artifact,) = steps[-1]["artifacts"]
        assert (
            artifact["retained_object"]["owner_application_id"]
            == tape["application"]["subject"]["subject_id"]
        )
        destination = tmp_path / f"{run_id}.json"
        cli(
            "runs",
            "export-artifact",
            run_id,
            "--step",
            steps[-1]["step_id"],
            "--path",
            artifact["path"],
            "--output",
            str(destination),
        )
        assert json.loads(destination.read_bytes()) == {"total_order_value": total}
    assert json.loads(cli("runs", "events", prior, "--json"))["events"] == before["events"]


@pytest.mark.process
@pytest.mark.parametrize("remote", [False, True], ids=["local", "pinned-http"])
def test_python_application_subject_executes_and_retains_without_a_repository(
    tmp_path: Path, remote: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    application = _orders_application(source, "orders", initialize_git=remote)
    original_lock = (application / "uv.lock").read_bytes()
    developer = application / ".venv"
    developer.mkdir()
    (developer / "marker").write_text("unchanged")
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    _git(unrelated, "init", "-q")
    (unrelated / "keep").write_text("unchanged")
    unrelated_head = _commit(unrelated)
    environment = _cli_environment(tmp_path)
    cli = _cli(unrelated, environment)
    with (
        _public_application_origin(tmp_path, source)
        if remote
        else nullcontext({"path": str(application)})
    ) as origin:
        if remote:
            # A public fetch must not follow the caller's ambient URL rewrite.
            environment.update(
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0="url.file:///unavailable/.insteadOf",
                GIT_CONFIG_VALUE_0=origin["git"],
            )
        selection = _workflow(tmp_path / "workflow", None, origin)
        prepared = json.loads(cli("workflow", "prepare", str(selection), "--json"))
        lock = yaml.safe_load(selection.with_name("goon.lock").read_text())
        assert prepared["execution_digest"] == lock["digest"]
        expected = origin
        if remote:
            expected = {
                **origin,
                "kind": "application",
                "commit": _git(source, "rev-parse", "HEAD"),
            }
            (pin,) = lock["execution_sources"]
            assert {k: pin[k] for k in expected} == expected
            advanced = _advance_orders_origin(source, application, tmp_path / "orders.git")
            assert advanced != expected["commit"]
            # A different valid commit is still foreign to the prepared lock.
            lock_path = selection.with_name("goon.lock")
            original = lock_path.read_bytes()
            substituted = original.replace(expected["commit"].encode(), advanced.encode())
            assert substituted != original
            lock_path.write_bytes(substituted)
            cli("run", str(selection), "--json", expected=2)
            assert lock_path.read_bytes() == substituted
            lock_path.write_bytes(original)
            shutil.rmtree(git_source_cache(environment))
        receipt = json.loads(cli("run", str(selection), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    run_id = receipt["fleet_run_id"]
    tape = json.loads(cli("runs", "tape", run_id, "--json"))
    assert tape["repositories"] == [] and tape["summary"]["applications"] == 1
    subject = tape["application"]["subject"]
    assert subject["fleet_run_id"] == run_id and subject["execution_digest"] == lock["digest"]
    steps = tape["application"]["steps"]
    assert len(steps) == 3
    for step in steps:
        assert step["status"] == "PASSED" and step["settlement"]["cleanup"] == "VERIFIED"
        assert {k: step["project_source"]["application"][k] for k in expected} == expected
    (artifact,) = steps[-1]["artifacts"]
    assert artifact["retained_object"]["owner_application_id"] == subject["subject_id"]
    assert (application / "uv.lock").read_bytes() == original_lock
    assert tuple(developer.iterdir()) == (developer / "marker",)
    assert (developer / "marker").read_text() == "unchanged"
    assert not (application / ".showcase").exists()
    assert _git(unrelated, "rev-parse", "HEAD") == unrelated_head
    assert _git(unrelated, "status", "--porcelain") == ""
    scratch = ApplicationStatePathLayout.from_database(
        Path(environment["OH_GOON_DB"])
    ).run_workspaces
    assert scratch.is_dir() and not list(scratch.iterdir())
    assert not (tmp_path / "league.yml").exists()
    retired = (source, selection.parent)
    if remote:
        retired += (tmp_path / "orders.git", git_source_cache(environment))
    exported = _reopen_application(cli, environment, monkeypatch, tape, retired)
    assert json.loads(exported) == {"total_order_value": "1236.70"}


def _reopen_application(
    cli: Callable[..., str],
    environment: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tape: dict[str, Any],
    retire: tuple[Path, ...],
) -> bytes:
    """Reopen the original Journal after the caller, lock and source have gone."""
    from oh_goon.api import dependencies
    from oh_goon.api.app import create_app
    from oh_goon.application import ApplicationRuntime
    from tests.integration.api.client import authenticated_api_client

    run_id = tape["fleet_run_id"]
    app = tape["application"]
    subject = app["subject"]
    steps = app["steps"]
    events = json.loads(cli("runs", "events", run_id, "--json"))
    assert not events["has_more"]
    assert events["events"][0]["event_type"] == "RUN_ADMITTED"
    assert events["events"][-1]["event_type"] == "RUN_COMPLETED"
    assert events["events"][0]["target"]["application"] == subject
    for kind in ("STEP_STARTED", "STEP_SUCCEEDED"):
        observed = [event for event in events["events"] if event["event_type"] == kind]
        assert [event["step_id"] for event in observed] == [step["step_id"] for step in steps]
        assert all(event["operation_id"] == app["operation_id"] for event in observed)
        assert all(event["repository_id"] == subject["subject_id"] for event in observed)
    for path in retire:
        path.rename(path.with_name(path.name + "-moved"))

    timeline = json.loads(cli("runs", "timeline", run_id, "--all", "--json"))
    assert timeline["summary"]["steps"] == len(steps)
    assert [s["step_execution_id"] for s in timeline["steps"]] == [
        s["step_execution_id"] for s in steps
    ]
    assert timeline["events"] == events["events"]
    assert timeline["journal_revision"] == events["journal_revision"]
    assert timeline["application"]["subject"] == subject
    assert timeline["application"]["execution_id"] == app["execution_id"]
    for row, step in zip(timeline["steps"], steps, strict=True):
        assert row["application_id"] == subject["subject_id"]
        assert row["application_execution_id"] == app["execution_id"]
        assert "repository_id" not in row and "repository_execution_id" not in row
        assert row["status"] == step["status"] and row["returncode"] == step["exit_code"]

    listed = json.loads(cli("runs", "list", "--json"))
    (item,) = listed["items"]
    assert item["fleet_run_id"] == run_id and item["targets"] == []
    assert item["application"]["subject"] == subject
    shown = json.loads(cli("runs", "show", run_id, "--json"))
    assert shown["status"] == item["status"] == "COMPLETED"
    assert shown["outcome"] == item["outcome"] == "SUCCESS"
    assert shown["progress"] == events["run"]["progress"]
    assert json.loads(cli("runs", "tape", run_id, "--json"))["application"] == app
    recorded = json.loads(cli("runs", "steps", run_id, "--json"))
    assert recorded["repositories"] == [] and recorded["application"]["steps"] == steps
    handoff = json.loads(cli("runs", "handoff", run_id, "--json"))
    assert handoff["application"] == timeline["application"]
    assert handoff["source_admissions"] == []
    assert handoff["source_admission_availability"] == "recorded"
    assert handoff["summary"] == tape["summary"]
    assert handoff["journal_revision"] == events["journal_revision"]
    outputs = json.loads(cli("runs", "outputs", run_id, "--json", "--observe-artifacts"))
    assert outputs["repositories"] == []
    assert outputs["application"]["subject"] == subject
    for step, row, output in zip(
        steps, handoff["recorded_steps"]["steps"], outputs["application"]["steps"], strict=True
    ):
        assert row["application_execution_id"] == app["execution_id"]
        assert "repository_execution_id" not in row
        assert step["step_execution_id"] == row["step_execution_id"] == output["step_execution_id"]
        assert step["step_id"] == row["step_id"] == output["step_id"]
        for field in ("status", "exit_code", "settlement", "project_source", "uv"):
            assert row[field] == step[field]
        assert output["artifacts"] == step["artifacts"]
        assert output["outputs"] == step["outputs"]

    (artifact,) = steps[-1]["artifacts"]
    assert outputs["artifact_observation"]["observations"][0]["status"] == "AVAILABLE"
    destination = Path(environment["OH_GOON_DB"]).parent / "exported"
    cli(
        "runs",
        "export-artifact",
        run_id,
        "--step",
        steps[-1]["step_id"],
        "--path",
        artifact["path"],
        "--output",
        str(destination),
    )
    exported = destination.read_bytes()
    assert hashlib.sha256(exported).hexdigest() == artifact["sha256"]

    # The test process has never admitted this Run. Reopen through Fleet and
    # the authenticated API after every installed CLI process has exited.
    for name in (
        "OH_GOON_DB",
        "OH_GOON_LEAGUE_FILE",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(name, environment[name])
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        api = create_app()
        api.dependency_overrides[dependencies.fleet_run_control_plane] = lambda: runtime.runs
        with closing(authenticated_api_client(api)) as client:
            response = client.get(f"/api/fleet/runs/{run_id}")
            assert response.status_code == 200
            detail = response.json()
            assert detail["run"] == events["run"]
            assert detail["game_tape"]["application"] == app
            assert detail["journal_revision"] == events["journal_revision"]
            assert not detail["rerun_supported"]
            (operation,) = detail["operations"]
            assert operation["repository"] == subject
            assert operation["provenance"]["operation_id"] == app["operation_id"]
            after = client.get(f"/api/fleet/runs/{run_id}/events")
            assert after.status_code == 200
            assert after.json() == {k: v for k, v in events.items() if k != "_cli"}
    finally:
        runtime.shutdown()
    assert all(not path.exists() for path in retire)
    return exported


def _plain_subject(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "plain source"
    source.mkdir()
    (source / "check.sh").write_text("set -eu\nprintf 'captured' > result.txt\n")
    root = tmp_path / "workflow"
    package = root / "goons/general/check"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# general/check\n")
    (package / "goon.yml").write_text(
        yaml.safe_dump(
            {
                "application": {"path": str(source)},
                "steps": [
                    {
                        "run": "sh check.sh",
                        "artifacts": [{"path": "result.txt", "retention": "content_store"}],
                    }
                ],
            }
        )
    )
    (root / "plan.yml").write_text("goons:\n- import: general/check\n  from: ./goons\n")
    selection = root / "run.yml"
    selection.write_text(
        "version: 2\nsource: {kind: file-plan, path: plan.yml}\ntarget: {kind: application}\n"
    )
    return source, selection


@pytest.mark.process
def test_application_subject_runs_plain_command_without_a_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, selection = _plain_subject(tmp_path)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    cli("workflow", "prepare", str(selection), "--register-target", "--json", expected=2)
    assert not selection.with_name("goon.lock").exists()
    inspection = json.loads(cli("workflow", "inspect", str(selection), "--json"))
    assert inspection["target"]["kind"] == "application"
    assert inspection["proof"]["admission"] == "not-started"
    prepared = json.loads(cli("workflow", "prepare", str(selection), "--json"))
    assert prepared["target_registration"] is None
    assert not (tmp_path / "league.yml").exists()
    receipt = json.loads(cli("run", str(selection), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    assert tape["repositories"] == []
    (step,) = tape["application"]["steps"]
    assert tape["application"]["subject"]["execution_digest"] == prepared["execution_digest"]
    (artifact,) = step["artifacts"]
    assert artifact["path"] == "result.txt"
    assert artifact["sha256"] == hashlib.sha256(b"captured").hexdigest()
    assert step["status"] == "PASSED" and step["settlement"]["cleanup"] == "VERIFIED"
    assert step["project_source"]["application"] == {"path": str(source)}
    assert step["attempts"][0]["supervisor"]["final_process_group_quiescent"] is True
    assert receipt["steps"]["executed"] == 1
    assert step["uv"] is None
    assert not (source / "result.txt").exists()
    assert not (tmp_path / "league.yml").exists()
    assert (
        _reopen_application(cli, environment, monkeypatch, tape, (source, selection.parent))
        == b"captured"
    )


@pytest.mark.process
def test_application_subject_admission_fences_live_input_and_worker_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.api import dependencies
    from oh_goon.api.app import create_app
    from oh_goon.application import ApplicationRuntime
    from oh_goon.core.errors import (
        ExecutionBusy,
        FleetPlanInvalid,
        FleetPlanSourceStale,
        JournalConflict,
        RunNotFound,
    )
    from oh_goon.core.models.target import FleetPlanTarget
    from oh_goon.runtime.execution.run_supervisor import RunExecutionSupervisor, RunWorkerLaunch
    from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
    from oh_goon.services.fleet_plans import generate_execution_lock
    from oh_goon.services.run_configuration import (
        capture_run_configuration_source,
        load_run_configuration,
    )
    from tests.integration.api.client import authenticated_api_client

    source, selection = _plain_subject(tmp_path)
    for key, value in _cli_environment(tmp_path).items():
        if key.startswith(("OH_GOON_", "XDG_", "UV_")):
            monkeypatch.setenv(key, value)
    resolver = FleetPlanResolver()
    snapshot = load_run_configuration(selection)
    selected, graph = capture_run_configuration_source(snapshot, (), resolver, acquire=True)
    generate_execution_lock(
        resolver,
        selected.plan_path,
        extensions_path=None,
        inputs={},
        output=snapshot.lock_path,
        caller_input_file=snapshot.authority(),
        external_artifacts=snapshot.external_artifacts(),
        source_graph=graph,
    )
    runtime = ApplicationRuntime.build(standard_local=True)
    original_submit = RunExecutionSupervisor.submit
    admitted, release = Event(), Event()
    submitted: list[str] = []

    def hold(owner: RunExecutionSupervisor, fleet_run_id: str, launch: RunWorkerLaunch) -> None:
        submitted.append(fleet_run_id)
        admitted.set()
        assert release.wait(30)
        # Both processes have the same sealed handoff. Hold the winner between
        # its atomic claim and bootstrap until the second claim is refused.
        claimant = """
import socket, sys
from oh_goon._application_worker import _restore_handoff, execute_handoff
from oh_goon.core.errors import OwnershipLost
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.execution import ExecutionCoordinator, ExecutionTicket

header, descriptor, role = sys.argv[1:]
with socket.socket(fileno=int(descriptor)) as barrier:
    barrier.settimeout(30)
    if role == 'replay':
        handoff = _restore_handoff(header)
        worker = ExecutionCoordinator(LocalDatabase.open_worker(handoff.database))
        ticket = ExecutionTicket.from_worker_handoff(handoff.ticket)
        assert barrier.recv(1) == b'C'
        try:
            worker.claim_fleet_worker(ticket)
        except OwnershipLost:
            barrier.sendall(b'R')
        else:
            raise AssertionError('duplicate worker claimed the application')
    else:
        original = ExecutionCoordinator.claim_fleet_worker
        def claim(self, ticket):
            claimed = original(self, ticket)
            barrier.sendall(b'C')
            assert barrier.recv(1) == b'R'
            return claimed
        ExecutionCoordinator.claim_fleet_worker = claim
        raise SystemExit(execute_handoff(header))
"""
        argv = (launch.argv[0], "-I", "-c", claimant, launch.argv[-1])
        winner, replay = socket.socketpair()
        with (
            winner,
            replay,
            subprocess.Popen(
                (*argv, str(replay.fileno()), "replay"),
                cwd=launch.cwd,
                env=launch.environment,
                pass_fds=(*launch.pass_fds, replay.fileno()),
            ) as contender,
        ):
            original_submit(
                owner,
                fleet_run_id,
                replace(
                    launch,
                    argv=(*argv, str(winner.fileno()), "winner"),
                    pass_fds=(*launch.pass_fds, winner.fileno()),
                ),
            )
            assert contender.wait(timeout=45) == 0

    def run(run_id: str):
        return runtime.plans.run(
            selected.plan_path,
            fleet_run_id=run_id,
            source_graph=graph,
            caller_input_file=snapshot.authority(),
            external_artifacts=snapshot.external_artifacts(),
            lock_path=snapshot.lock_path,
        )

    monkeypatch.setattr(RunExecutionSupervisor, "submit", hold)
    try:
        script = source / "check.sh"
        original = script.read_bytes()
        script.write_bytes(b"exit 9\n")
        with pytest.raises(FleetPlanSourceStale):
            run("edited")
        script.write_bytes(original)
        original_lock = snapshot.lock_path.read_bytes()
        snapshot.lock_path.write_bytes(b"{}\n")
        with pytest.raises(FleetPlanInvalid):
            run("unlocked")
        snapshot.lock_path.write_bytes(original_lock)
        source.rename(tmp_path / "prior")
        shutil.copytree(tmp_path / "prior", source)
        with pytest.raises(FleetPlanSourceStale):
            run("replaced")
        for rejected in ("edited", "replaced", "unlocked"):
            with pytest.raises(RunNotFound):
                runtime.runs.get(rejected)
        assert not submitted

        # A fresh capture of the exact locked bytes can select the new instance.
        selected, graph = capture_run_configuration_source(snapshot, (), resolver)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(run, "original")
            first.add_done_callback(lambda _: admitted.set())
            try:
                assert admitted.wait(30)
                if first.done():
                    first.result()
                    pytest.fail("Run returned before worker submission")
                with pytest.raises(ExecutionBusy):
                    run("competitor")
                with pytest.raises(RunNotFound):
                    runtime.runs.get("competitor")
                script.write_bytes(b"exit 13\n")
            finally:
                release.set()
            state = first.result(timeout=30)
        result = runtime.runs.wait_for_terminal(state.fleet_run_id, timeout=60)
        assert result.outcome.value == "SUCCESS"
        assert result.run.targets == () and len(result.operations) == 1
        assert (
            result.operations[0].provenance.before is result.operations[0].provenance.after is None
        )
        assert isinstance(result.run.target, FleetPlanTarget)
        assert not result.rerun_supported
        assert result.game_tape.application is not None
        subject = result.game_tape.application.subject
        app = create_app(local_access_token="application-subject-test")
        app.dependency_overrides[dependencies.fleet_run_control_plane] = lambda: runtime.runs
        with closing(authenticated_api_client(app)) as client:
            response = client.get("/api/fleet/runs/original")
            assert response.status_code == 200
            detail = response.json()
            assert detail["run"]["targets"] == [] and detail["run"]["progress"]["total"] == 1
            assert detail["game_tape"]["application"]["subject"] == subject.model_dump(mode="json")
            assert detail["game_tape"]["summary"]["executed_steps"] == 1
            assert detail["operations"][0]["repository"] == subject.model_dump(mode="json")
            assert not detail["rerun_supported"]
        (delivery,) = result.run.target.project_deliveries
        assert delivery.owner_id == subject.subject_id
        foreign = delivery.model_copy(update={"owner_application_id": "application-" + "0" * 64})
        with pytest.raises(ValueError, match="Application subject"):
            result.run.target.model_copy(
                update={"project_deliveries": (foreign,)}
            ).require_execution_identity()
        assert run("original") == result.run
        script.write_bytes(original)
        source.rename(tmp_path / "new-prior")
        shutil.copytree(tmp_path / "new-prior", source)
        selected, graph = capture_run_configuration_source(snapshot, (), resolver)
        with pytest.raises(JournalConflict):
            run("original")
        assert submitted == ["original"]
    finally:
        release.set()
        runtime.shutdown()


@pytest.mark.daily
def test_plain_application_source_does_not_require_python_or_goon_metadata(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "applications/shell"
    shutil.copytree(ROOT / "examples/standard-atomic/scripts", repository / "scripts")
    _git(repository, "init", "-q")
    _commit(repository)
    assert set(path.name for path in repository.iterdir()) == {"scripts", ".git"}
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    _registered_target(cli, repository)
    workflow = tmp_path / "workflow"
    package = workflow / "goons/general/shell-application"
    package.mkdir(parents=True)
    (package / "README.md").write_text("# general/shell-application\n")
    (package / "goon.yml").write_text(
        yaml.safe_dump(
            {"application": {"path": str(repository)}, "steps": [{"run": "sh scripts/hello.sh"}]}
        )
    )
    (workflow / "plan.yml").write_text(
        "goons:\n- import: general/shell-application\n  from: ./goons\n"
    )
    selected = workflow / "run.yml"
    selected.write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "source": {"kind": "file-plan", "path": "plan.yml"},
                "target": {"repository": str(repository)},
            }
        )
    )
    cli("workflow", "prepare", str(selected))
    receipt = json.loads(cli("run", str(selected), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    step = tape["repositories"][0]["steps"][0]
    assert step["status"] == "PASSED" and step["settlement"]["cleanup"] == "VERIFIED"
    assert step["uv"] is None
    assert step["project_source"]["application"] == {"path": str(repository)}
    assert step["attempts"][0].get("uv_preparation") is None
    assert step["attempts"][0]["supervisor"]["final_process_group_quiescent"] is True
    assert _git(repository, "status", "--porcelain") == ""


@pytest.mark.daily
def test_application_retained_result_exports_after_attempt_disposal(tmp_path: Path) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    original_lock = (application / "uv.lock").read_bytes()
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    target = _registered_target(cli, repository)
    selected = _workflow(tmp_path / "workflow", repository, {"path": str(application)})
    goon = selected.parent / "goons/general/independent-orders/goon.yml"
    declaration = yaml.safe_load(goon.read_text())
    declaration["steps"] = [
        {
            "run": "orders-pipeline run --fixture ${{ inputs.fixture }}",
            "artifacts": [{"path": ".showcase/result.json", "retention": "content_store"}],
        }
    ]
    goon.write_text(yaml.safe_dump(declaration, sort_keys=False))
    cli("workflow", "prepare", str(selected))
    receipt = json.loads(cli("run", str(selected), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    (step,) = tape["repositories"][0]["steps"]
    assert step["status"] == "PASSED" and step["settlement"]["cleanup"] == "VERIFIED"
    assert step["project_source"]["application"] == {"path": str(application)}
    assert step["attempts"][0]["supervisor"]["final_process_group_quiescent"] is True
    (artifact,) = step["artifacts"]
    expected = (json.dumps({"total_order_value": "1236.70"}) + "\n").encode()
    assert artifact["path"] == ".showcase/result.json" and artifact["status"] == "PRESENT"
    assert artifact["sha256"] == hashlib.sha256(expected).hexdigest()
    assert artifact["byte_count"] == len(expected)
    assert artifact["retained_object"]["owner_repository_id"] == target
    assert (application / "uv.lock").read_bytes() == original_lock
    assert not (application / ".showcase").exists()
    assert not (application / ".venv").exists()
    assert _git(repository, "status", "--porcelain") == ""
    scratch = ApplicationStatePathLayout.from_database(
        Path(environment["OH_GOON_DB"])
    ).run_workspaces
    assert scratch.is_dir() and list(scratch.iterdir()) == []

    # Export reopens retained Run evidence after the original attempt and
    # authoring workspace have gone, without rerunning the application.
    shutil.rmtree(selected.parent)
    destination = tmp_path / "retained result.json"
    exported = json.loads(
        cli(
            "runs",
            "export-artifact",
            receipt["fleet_run_id"],
            "--step",
            step["step_id"],
            "--path",
            artifact["path"],
            "--output",
            str(destination),
            "--json",
        )
    )
    assert exported["status"] == "exported"
    assert destination.read_bytes() == expected
    assert exported["sha256"] == artifact["sha256"]
    assert exported["byte_count"] == len(expected)
    assert exported["reference_id"] == artifact["retained_object"]["reference_id"]
    assert _git(repository, "status", "--porcelain") == ""


@pytest.mark.daily
def test_repeated_application_occurrences_preserve_independent_output_lineage(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    _registered_target(cli, repository)
    selected = _workflow(tmp_path / "workflow", repository, {"path": str(application)})
    selected.with_name("plan.yml").write_text(
        yaml.safe_dump(
            {
                "goons": [
                    {
                        "import": "general/independent-orders",
                        "from": "./goons",
                        "as": occurrence,
                        "with": {"fixture": fixture},
                    }
                    for occurrence, fixture in (("first", "official"), ("second", "changed"))
                ]
            }
        )
    )
    cli("workflow", "prepare", str(selected))
    receipt = json.loads(cli("run", str(selected), "--json"))
    assert receipt["outcome"] == "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    steps = tape["repositories"][0]["steps"]
    assert len(steps) == len({step["step_id"] for step in steps}) == 6
    assert len({step["project_source"]["content_sha256"] for step in steps}) == 1
    for completed, total in zip((steps[:3], steps[3:]), ("1236.70", "60.00"), strict=True):
        assert [step["status"] for step in completed] == ["PASSED"] * 3
        result = (json.dumps({"total_order_value": total}) + "\n").encode()
        assert completed[2]["artifacts"][0]["sha256"] == hashlib.sha256(result).hexdigest()
        assert completed[1]["outputs"][0]["sha256"] == hashlib.sha256(total.encode()).hexdigest()
    assert not (application / ".showcase").exists()
    assert _git(repository, "status", "--porcelain") == ""


@pytest.mark.daily
@pytest.mark.parametrize("mode", ("frozen", "locked"))
def test_application_uv_lock_mode_matches_native_uv_without_rewriting_source(
    tmp_path: Path, mode: str
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    metadata = application / "pyproject.toml"
    metadata.write_text(
        metadata.read_text().replace(
            "dependencies = []", 'dependencies = ["application-lock-mismatch-probe==0.0.0"]'
        )
    )
    _commit(repository)
    original_lock = (application / "uv.lock").read_bytes()
    environment = _cli_environment(tmp_path)
    native = subprocess.run(
        ["uv", "sync", "--project", str(application), "--" + mode, "--no-default-groups"],
        env={**environment, "UV_PROJECT_ENVIRONMENT": str(tmp_path / "native-environment")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (native.returncode == 0) is (mode == "frozen"), native.stderr
    assert (application / "uv.lock").read_bytes() == original_lock

    cli = _cli(tmp_path, environment)
    target = _registered_target(cli, repository)
    selected = _workflow(
        tmp_path / "workflow", repository, {"path": str(application)}, lock_mode=mode
    )
    cli("workflow", "prepare", str(selected))
    if mode == "frozen":
        _, tape, _ = _run_and_read(cli, selected, "1236.70", repository_id=target)
        preparation = tape["repositories"][0]["steps"][0]["attempts"][0]["uv_preparation"]
        assert preparation["freshness"] == "not_checked"
    else:
        receipt = json.loads(cli("run", str(selected), "--json", expected=1))
        assert receipt["outcome"] != "SUCCESS"
        tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
        steps = tape["repositories"][0]["steps"]
        assert [step["status"] for step in steps] == ["FAILED", "SKIPPED", "SKIPPED"]
        assert not steps[-1]["artifacts"]
    assert all(step["uv"]["lock_mode"] == mode for step in tape["repositories"][0]["steps"])
    assert (application / "uv.lock").read_bytes() == original_lock
    assert _git(repository, "status", "--porcelain") == ""


def test_independent_application_example_runs_after_replacing_its_placeholders(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    workflow = tmp_path / "workflow"
    cli(
        "init",
        "--template",
        "python/quality",
        "--output",
        str(workflow),
        "--repository",
        str(repository),
        "--no-input",
    )
    selected = workflow / "run.yml"
    configuration = yaml.safe_load(selected.read_text())
    target = configuration["target"]
    assert (workflow / target["repository"]).resolve() == repository
    shutil.copy2(ROOT / "examples/independent-application/plan.yml", workflow / "plan.yml")
    shutil.copytree(ROOT / "examples/independent-application/goons", workflow / "goons")
    declarations = tuple(workflow.rglob("goon.yml"))
    assert len(declarations) == 1
    goon = declarations[0]
    declaration = yaml.safe_load(goon.read_text())
    declaration["application"]["path"] = str(application)
    declaration["steps"][0]["run"] = "orders-pipeline run --fixture official"
    goon.write_text(yaml.safe_dump(declaration, sort_keys=False))
    configuration["source"] = {"kind": "file-plan", "path": "./plan.yml"}
    configuration.pop("inputs", None)
    selected.write_text(yaml.safe_dump(configuration, sort_keys=False))
    cli("workflow", "prepare", str(selected))
    assert yaml.safe_load(selected.read_text())["target"] == target
    inspection = json.loads(cli("workflow", "inspect", str(selected), "--json"))
    assert inspection["status"] == "inputs-valid"
    cli("workflow", "validate", str(selected), "--json")
    receipt = json.loads(cli("run", str(selected), "--no-input", "--json"))
    assert receipt["outcome"] == "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    assert tape["status"] == "PASSED"
    step = tape["repositories"][0]["steps"][0]
    assert step["project_source"]["application"]["path"] == str(application)
    assert step["uv"]["lock_mode"] == "frozen"
    assert step["settlement"]["cleanup"] == "VERIFIED"
    handoff = json.loads(cli("runs", "handoff", receipt["fleet_run_id"], "--json"))
    assert handoff["recorded_steps"]["steps"][0]["project_source"] == step["project_source"]
    assert not (application / ".showcase").exists()
    assert _git(repository, "status", "--porcelain") == ""


@pytest.mark.daily
def test_python_application_cannot_fall_back_to_an_uninstalled_host_command(
    tmp_path: Path,
) -> None:
    assert shutil.which("true") is not None
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    _registered_target(cli, repository)
    selected = _workflow(tmp_path / "workflow", repository, {"path": str(application)})
    goon = selected.parent / "goons/general/independent-orders/goon.yml"
    declaration = yaml.safe_load(goon.read_text())
    declaration["steps"] = [
        {"run": "true"},
        {"run": "orders-pipeline run --fixture official"},
    ]
    goon.write_text(yaml.safe_dump(declaration, sort_keys=False))
    cli("workflow", "prepare", str(selected))
    receipt = json.loads(cli("run", str(selected), "--json", expected=1))
    assert receipt["outcome"] != "SUCCESS"
    tape = json.loads(cli("runs", "tape", receipt["fleet_run_id"], "--json"))
    steps = tape["repositories"][0]["steps"]
    assert [step["status"] for step in steps] == ["FAILED", "SKIPPED"]
    assert not (application / ".showcase").exists()


@pytest.mark.daily
def test_application_escape_refuses_before_native_install_and_preserves_prior_lock(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "applications/orders"
    application = _orders_application(repository)
    environment = _cli_environment(tmp_path)
    cli = _cli(tmp_path, environment)
    _registered_target(cli, repository)
    selected = _workflow(tmp_path / "workflow", repository, {"path": str(application)})
    cli("workflow", "prepare", str(selected))
    lock = selected.with_name("goon.lock")
    valid_lock = lock.read_bytes()
    assert not (application / ".venv").exists()
    outside = tmp_path / "unselected-private-file"
    outside.write_text("UNSELECTED_PRIVATE_CONTENT")
    (application / "escaping-resource").symlink_to(outside)
    rejected = cli("workflow", "prepare", str(selected), expected=2)
    assert "UNSELECTED_PRIVATE_CONTENT" not in rejected
    assert lock.read_bytes() == valid_lock
    assert not (application / ".venv").exists()
