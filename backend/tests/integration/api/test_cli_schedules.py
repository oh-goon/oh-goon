"""Fresh CLI invocations and the API share the original Schedule owner."""

import json
import subprocess
import sys
from contextlib import closing

import pytest
import yaml

from oh_goon.api import dependencies
from oh_goon.api.app import create_app
from oh_goon.application import ApplicationRuntime
from oh_goon.cli import main
from oh_goon.core.models.explanation import ReasonCode
from oh_goon.core.models.goon_plan_source import SharedPlanSource
from oh_goon.core.models.schedule_execution import ScheduleAttention
from oh_goon.core.product_identity import repository_id
from oh_goon.core.vocabulary import ScheduleExecutionStatus
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.schedule_definitions import ScheduleDefinitionStore
from oh_goon.runtime.schedule_executions import ScheduleExecutionStore
from tests.factories.schedules import persist_active_schedule, schedule_create, schedule_run_record
from tests.integration.api.client import authenticated_api_client


@pytest.fixture
def scheduled(tmp_path, monkeypatch):
    repo = tmp_path / "repository"
    (repo / ".git").mkdir(parents=True)
    league = tmp_path / "league.yml"
    league.write_text(yaml.safe_dump({"version": 1, "folders": [str(repo)]}))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(league))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "application.sqlite"))
    monkeypatch.setenv("OH_GOON_SHARED_PLAN_DIR", str(tmp_path / "plans"))
    runtime = ApplicationRuntime.build(startup_purpose="workflow")
    try:
        service = runtime.schedules
        request = schedule_create(repository_ids=(repository_id(repo),))
        instances = runtime.plans.repository_instance_ids_for_target(
            request.target, repository_ids=set(request.repository_ids)
        )
        request = request.model_copy(update={"repository_instance_ids": instances})
        definition = service.create_prepared("daily", request)
        app = create_app()
        app.dependency_overrides[dependencies.schedule_service] = lambda: service
        with closing(authenticated_api_client(app)) as client:
            yield service, definition, client
    finally:
        runtime.shutdown(wait_for_runs=False)


def _cli(capsys, *args, exit_code=0):
    code = main(["schedules", *args, "--json"])
    output = capsys.readouterr().out
    assert code == exit_code, output
    payload = json.loads(output)
    assert payload["_cli"]["exit_code"] == exit_code
    return payload


def _version(definition):
    return [
        "--generation-id",
        definition.generation_id,
        "--record-version",
        str(definition.record_version),
    ]


def _occurrence(definition, status):
    database = LocalDatabase()
    executions = ScheduleExecutionStore(database)
    active = persist_active_schedule(database, executions, definition)
    if status is ScheduleExecutionStatus.RUNNING:
        return active
    attention = ()
    if status is ScheduleExecutionStatus.ATTENTION_REQUIRED:
        attention = (
            ScheduleAttention(
                repository_id=definition.repository_ids[0], reason_code=ReasonCode.READINESS_STALE
            ),
        )
    terminal = schedule_run_record(
        active.schedule_run_id,
        status,
        definition=definition,
        started_at=active.started_at,
        attention=attention,
    )
    return executions.compare_and_set(active, terminal)


def test_cli_catalog_and_show_match_api_then_pause_and_delete_keep_history(scheduled, capsys):
    service, definition, client = scheduled
    finished = _occurrence(definition, ScheduleExecutionStatus.COMPLETED)
    evidence = service.occurrence_repositories("daily", finished.schedule_run_id)
    assert evidence.items[0].fleet_run_id
    api = client.get("/api/schedules").json()["schedules"][0]
    saved = api["definition"]
    target = saved["target"]
    shown = _cli(capsys, "show", "daily")
    assert shown["schema"] == "oh-goon.schedules/v1"
    assert _cli(capsys, "list")["schedules"] == [shown["schedule"]]
    row = shown["schedule"]
    assert row == {
        **{
            key: saved[key]
            for key in (
                "schedule_id",
                "generation_id",
                "record_version",
                "state",
                "interval_minutes",
                "repository_ids",
                "repository_instance_ids",
            )
        },
        "plan_id": target["plan"]["plan_id"],
        "plan_revision": target["source"]["sha256"],
        "execution_digest": target["identity"]["digest"],
        "latest_occurrence": {"schedule_run_id": finished.schedule_run_id, "status": "COMPLETED"},
        "next_run_at": api["next_run_at"],
        "missing_expected_occurrence_at": api["missing_expected_occurrence_at"],
    }
    assert row["next_run_at"]
    paused = _cli(capsys, "disable", "daily", *_version(definition))
    stale_api = client.request(
        "DELETE",
        "/api/schedules/daily",
        json={
            "generation_id": definition.generation_id,
            "record_version": definition.record_version,
        },
    )
    assert stale_api.status_code == 409
    assert paused["status"] == "paused" and paused["record_version"] == 1
    assert _cli(capsys, "show", "daily")["schedule"]["next_run_at"] is None
    stale = _cli(capsys, "delete", "daily", *_version(definition), exit_code=2)
    assert stale["code"] == "SCHEDULE_DEFINITION_STALE"
    changed = service.definition("daily")
    assert _cli(capsys, "delete", "daily", *_version(changed))["status"] == "deleted"
    assert client.get("/api/schedules").json()["schedules"] == []
    assert service.occurrence_repositories("daily", finished.schedule_run_id) == evidence
    assert _cli(capsys, "show", "daily", exit_code=2)["safe_next_action"]


def test_api_edit_between_cli_read_and_write_wins_exactly_once(scheduled, monkeypatch, capsys):
    service, definition, client = scheduled
    original = ScheduleDefinitionStore.replace

    def race(store, schedule_id, request, **kwargs):
        if kwargs.get("expected_durable_revision") is not None:
            payload = {**request.model_dump(mode="json"), "name": "API winner", "state": "active"}
            assert client.put("/api/schedules/daily", json=payload).status_code == 200
        return original(store, schedule_id, request, **kwargs)

    monkeypatch.setattr(ScheduleDefinitionStore, "replace", race)
    refused = _cli(capsys, "disable", "daily", *_version(definition), exit_code=2)
    assert refused["code"] == "RUNTIME_SAFETY_STALE"
    saved = service.definition("daily")
    assert saved.name == "API winner" and saved.record_version == 1 and saved.state == "active"


@pytest.mark.parametrize(
    "status",
    [
        ScheduleExecutionStatus.RUNNING,
        ScheduleExecutionStatus.CANCELLED,
        ScheduleExecutionStatus.ATTENTION_REQUIRED,
    ],
)
def test_stop_refuses_unresolved_or_cancelled_occurrence(scheduled, capsys, status):
    service, definition, _ = scheduled
    active = _occurrence(definition, status)
    for action in ("disable", "delete"):
        refused = _cli(capsys, action, "daily", *_version(definition), exit_code=2)
        assert refused["code"] == (
            "SCHEDULE_EXECUTION_ACTIVE"
            if status is ScheduleExecutionStatus.RUNNING
            else "SCHEDULE_EXECUTION_STALE"
        )
        assert "runs cancel" in refused["safe_next_action"]
    assert service.status("daily").latest_occurrence.schedule_run_id == active.schedule_run_id
    assert service.definition("daily") == definition


def test_stop_requires_exact_selection_and_the_original_repository(scheduled, tmp_path, capsys):
    service, definition, _ = scheduled
    for args, code in (
        ([], "CLI_ARGUMENTS_INVALID"),
        (_version(definition) * 2, "SCHEDULE_VERSION_REQUIRED"),
        ([*_version(definition), "--force"], "CLI_ARGUMENTS_INVALID"),
        (["--generation-id", "stale", "--record-version", "0"], "SCHEDULE_DEFINITION_STALE"),
    ):
        refused = _cli(capsys, "delete", "daily", *args, exit_code=2)
        assert refused["code"] == code
    marker = tmp_path / "repository" / ".git"
    marker.rename(marker.with_name("old-git"))
    marker.mkdir()
    assert (
        _cli(capsys, "delete", "daily", *_version(definition), exit_code=2)["code"]
        == "FLEET_PLAN_SOURCE_STALE"
    )
    assert service.definition("daily") == definition


def test_stop_refuses_retired_shared_plan(scheduled, capsys):
    service, definition, _ = scheduled
    request = schedule_create(repository_ids=definition.repository_ids)
    target = request.target.model_copy(
        update={"source": SharedPlanSource(plan_key="retired", sha256="0" * 64)}
    )
    saved = service.create_prepared(
        "retired",
        request.model_copy(
            update={"target": target, "repository_instance_ids": definition.repository_instance_ids}
        ),
    )
    refused = _cli(capsys, "delete", "retired", *_version(saved), exit_code=2)
    assert refused["code"] == "FLEET_PLAN_SOURCE_STALE"
    assert service.definition("retired") == saved


@pytest.mark.process
def test_new_cli_process_reads_exact_schedule_without_starting_an_occurrence(scheduled):
    service, definition, client = scheduled
    status = client.get("/api/schedules").json()["schedules"][0]
    for args in (["list"], ["show", "daily"]):
        cli = subprocess.run(
            [sys.executable, "-m", "oh_goon", "schedules", *args, "--json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        result = json.loads(cli.stdout)
        observed = result["schedules"][0] if args == ["list"] else result["schedule"]
        assert observed["generation_id"] == definition.generation_id
        assert observed["next_run_at"] == status["next_run_at"]
        assert observed["latest_occurrence"] is None
    assert service.status("daily").latest_occurrence is None


def test_unsupported_runtime_refuses_schedule_change_without_leaking_diagnostics(
    scheduled, capsys, monkeypatch
):
    from oh_goon.integrations.hashmarks import HashmarksRuntimeContractError

    service, definition, _ = scheduled

    def unsupported():
        raise HashmarksRuntimeContractError("private runtime details")

    monkeypatch.setattr(
        "oh_goon._application_foundation.require_hashmarks_environment", unsupported
    )
    refused = _cli(capsys, "disable", "daily", *_version(definition), exit_code=2)
    assert refused["code"] == "SCHEDULE_RUNTIME_UNAVAILABLE"
    assert "private runtime details" not in json.dumps(refused)
    assert service.definition("daily") == definition


def test_occurrence_admitted_after_review_invalidates_disable(scheduled, capsys, monkeypatch):
    service, definition, _ = scheduled
    original = ScheduleDefinitionStore.replace

    def start_before_update(store, schedule_id, request, **kwargs):
        _occurrence(definition, ScheduleExecutionStatus.RUNNING)
        return original(store, schedule_id, request, **kwargs)

    monkeypatch.setattr(ScheduleDefinitionStore, "replace", start_before_update)
    refused = _cli(capsys, "disable", "daily", *_version(definition), exit_code=2)
    assert refused["code"] == "RUNTIME_SAFETY_STALE"
    status = service.status("daily")
    assert status.definition == definition
    assert status.latest_occurrence.status is ScheduleExecutionStatus.RUNNING


def test_unavailable_catalog_does_not_initialize_state(tmp_path, monkeypatch, capsys):
    database = tmp_path / "missing.sqlite"
    monkeypatch.setenv("OH_GOON_DB", str(database))
    refused = _cli(capsys, "list", exit_code=2)
    assert refused["schema"] == "oh-goon.schedules/v1"
    assert refused["code"] == "STATE_IDENTITY_UNAVAILABLE"
    assert "fleet_run_id" not in refused and refused["safe_next_action"]
    assert not database.exists()
