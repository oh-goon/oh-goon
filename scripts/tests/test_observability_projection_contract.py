import pytest
from pathlib import Path

from oh_goon.repository_tooling.architecture import (
    observability_projection_contract as contract,
)


def test_observability_projection_contract() -> None:
    assert contract.check_observability_projection_contract() == []


def _semantic_fixture(
    root: Path,
    *,
    handler_name: str = "anything_private",
    arguments: str = "reader: Plane = Depends(current_runs)",
    registration: str = "",
    before_read: str = "",
    run_type: str = "Row",
) -> Path:
    package = root / "oh_goon"
    (package / "core/models").mkdir(parents=True)
    (package / "api/routes").mkdir(parents=True)
    (package / "scout").mkdir(parents=True)
    (package / "core/execution_observability.py").write_text("", encoding="utf-8")
    (package / "core/models/execution_observability.py").write_text(
        "from oh_goon.core.vocabulary import GameTapeStatus as Status\n"
        "class ExecutionStatusCount:\n    status: Status\n",
        encoding="utf-8",
    )
    (package / "scout/evidence.py").write_text(
        "from dataclasses import dataclass\n"
        "from typing import Annotated\n"
        "from oh_goon.core.execution_observability import RepositoryRunObservation as Row\n"
        "from another import RepositoryRunObservationCopy\n"
        "@dataclass\n"
        "class ScoutEvidenceSnapshot:\n"
        f"    runs: tuple[{run_type}, ...]\n",
        encoding="utf-8",
    )
    (package / "api/routes/fleet_runs.py").write_text(
        "from typing import Annotated\n"
        "from fastapi import Depends\n"
        "from oh_goon.api.dependencies import fleet_run_control_plane as current_runs\n"
        "from oh_goon.core.models.execution_observability import FleetExecutionTimeline\n"
        "from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane as Plane\n"
        f"{registration}"
        "@router.get('/observations', response_model=FleetExecutionTimeline, "
        "operation_id='fleet_run_execution_observations')\n"
        f"def {handler_name}({arguments}) -> FleetExecutionTimeline:\n"
        f"{before_read}"
        "    return reader.execution_timeline()\n"
        "@router.post('/cancel')\n"
        "def cancel_run(reader: Plane):\n"
        "    reader.cancel('run')\n",
        encoding="utf-8",
    )
    return package


def test_private_observability_handler_rename_does_not_change_architecture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(
        tmp_path,
        handler_name="execution_timeline_route",
        arguments="timeout, reader: Plane = Depends(current_runs)",
        before_read="    timeout.cancel()\n    reader.agent_campaign_control('case')\n",
    )
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    assert contract.check_observability_projection_contract() == []


@pytest.mark.parametrize(
    ("arguments", "command"),
    [
        ("reader: Plane", "reader.cancel('run')"),
        ("*, reader = Depends(current_runs)", "retry = reader.rerun\n    retry('run')"),
        ("reader: 'Plane'", "reader.control_agent_campaign('case', request)"),
        (
            "reader: Annotated[Plane, Depends(current_runs)]",
            "reader.export_artifact('run', destination)",
        ),
        ("reader: Annotated[object, Depends(current_runs)]", "reader.quiesce()"),
        ("reader: Plane", "stop = Plane.cancel\n    stop(reader, 'run')"),
        (
            "reader: Plane",
            "commit = reader.commit_agent_campaign_decision\n    commit(decision)",
        ),
    ],
)
def test_observation_get_cannot_issue_run_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arguments: str, command: str
) -> None:
    package = _semantic_fixture(
        tmp_path, arguments=arguments, before_read=f"    {command}\n"
    )
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    violations = contract.check_observability_projection_contract()
    assert any("read-only" in item.message for item in violations)


@pytest.mark.parametrize("method", ["get", "post", "head", "options", "trace"])
def test_observation_route_rejects_conflicting_registration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str
) -> None:
    package = _semantic_fixture(
        tmp_path, registration=f"@router.{method}(path='/observations')\n"
    )
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    violations = contract.check_observability_projection_contract()
    assert any("GET /observations" in item.message for item in violations)


def test_explicit_get_and_conflicts_are_scoped_to_the_same_router(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    route = package / "api/routes/fleet_runs.py"
    valid = (
        route.read_text().replace(
            "@router.get('/observations',",
            "@api.api_route('/observations', methods=['GET'],",
        )
        + "\n@other.post('/observations')\ndef separate_api(): pass\n"
    )
    route.write_text(valid)
    assert contract.check_observability_projection_contract() == []
    for changed in (
        valid.replace("['GET']", "['GET', 'POST']"),
        valid + "api.add_api_route('/observations', cancel_run, methods=['POST'])\n",
    ):
        route.write_text(changed)
        assert any(
            "GET /observations" in v.message
            for v in contract.check_observability_projection_contract()
        )


def test_scout_allows_metadata_on_the_canonical_observation_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path, run_type="Annotated[Row, 'observation']")
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    assert contract.check_observability_projection_contract() == []


@pytest.mark.parametrize(
    "run_type", ["RepositoryRunObservationCopy", "Row | str", "Annotated[str, Row]"]
)
def test_scout_must_consume_the_imported_run_observation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, run_type: str
) -> None:
    package = _semantic_fixture(tmp_path, run_type=run_type)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    violations = contract.check_observability_projection_contract()
    assert any(
        "canonical RepositoryRunObservation" in item.message for item in violations
    )


def test_observation_types_follow_their_import_owner_across_renames(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    route = package / "api/routes/fleet_runs.py"
    scout = package / "scout/evidence.py"
    route.write_text(
        route.read_text()
        .replace("FleetExecutionTimeline", "View")
        .replace("import View", "import FleetExecutionTimeline as View")
    )
    scout.write_text(
        scout.read_text()
        .replace(
            "from oh_goon.core.execution_observability import RepositoryRunObservation as Row",
            "from ..core import execution_observability as rows",
        )
        .replace("tuple[Row,", "tuple[rows.RepositoryRunObservation,")
    )
    assert contract.check_observability_projection_contract() == []

    route.write_text(
        route.read_text()
        .replace("oh_goon.core.models.execution_observability", "foreign")
        .replace(" as View", "")
        .replace("View", "FleetExecutionTimeline")
    )
    scout.write_text(
        scout.read_text()
        .replace(
            "from ..core import execution_observability as rows",
            "from oh_goon.core.execution_observability import RepositoryRunObservation as Row\n"
            "from foreign import Other as Row",
        )
        .replace("rows.RepositoryRunObservation", "Row")
    )
    assert {v.path for v in contract.check_observability_projection_contract()} == {
        route,
        scout,
    }


def test_public_observability_route_mutation_fails_architecture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    route = package / "api/routes/fleet_runs.py"
    route.write_text(
        route.read_text(encoding="utf-8").replace("router.get", "router.post"),
        encoding="utf-8",
    )
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    violations = contract.check_observability_projection_contract()
    assert any("GET /observations" in item.message for item in violations)


def test_unrelated_types_and_imported_status_aliases_do_not_change_timeline_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    model = package / "core/models/execution_observability.py"
    model.write_text(
        "from enum import StrEnum\n"
        "from oh_goon.core.vocabulary import GameTapeStatus as Status\n"
        "class Scale(StrEnum):\n    DAY = 'day'\n"
        "class Unrelated:\n    status: int\n"
        "class ExecutionStatusCount:\n    status: 'Status'\n"
    )
    assert contract.check_observability_projection_contract() == []
    model.write_text(model.read_text().replace("'Status'", "'Status | int'"))
    assert any(
        v.path == model for v in contract.check_observability_projection_contract()
    )


def test_status_field_cannot_move_to_an_unrelated_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    model = package / "core/models/execution_observability.py"
    model.write_text(
        model.read_text().replace("class ExecutionStatusCount:", "class Unrelated:")
    )
    assert any(
        v.path == model for v in contract.check_observability_projection_contract()
    )


@pytest.mark.parametrize(
    "replacement",
    [
        "from another import GameTapeStatus as Status",
        "import enum\nclass Status(enum.StrEnum): pass",
    ],
)
def test_observation_status_requires_the_game_tape_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, replacement: str
) -> None:
    package = _semantic_fixture(tmp_path)
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    model = package / "core/models/execution_observability.py"
    model.write_text(
        replacement + "\nclass ExecutionStatusCount:\n    status: Status\n"
    )
    assert any(
        v.path == model for v in contract.check_observability_projection_contract()
    )


def test_arbitrarily_named_duplicate_scout_run_model_fails_ownership(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = _semantic_fixture(tmp_path)
    duplicate = package / "scout/duplicate.py"
    duplicate.write_text(
        "class AnythingElse:\n"
        "    run_id: str\n"
        "    started_at: object\n"
        "    run_status: str\n"
        "    repository_id: str\n"
        "    repository_name: str\n"
        "    repository_status: str\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(contract, "BACKEND_PACKAGE_ROOT", package)
    violations = contract.check_observability_projection_contract()
    assert any(
        "second Run identity/status representation" in item.message
        for item in violations
    )
