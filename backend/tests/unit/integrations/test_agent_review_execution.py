import base64
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from oh_goon.core import local_access_protocol
from oh_goon.core.agent_review_plan import agent_phase_role
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import (
    NativeAgentDefinition,
    NativeAgentProfile,
    ResolvedNativeAgent,
)
from oh_goon.core.models.agent_review import (
    MAX_REVIEW_BYTES,
    AgentReviewRecord,
    accept_review,
    review_from_context,
    review_output_schema,
    review_scope,
    review_wire_record,
)
from oh_goon.core.models.fleet_observation import AgentReviewObservation, NativeAgentObservation
from oh_goon.engine.command import CommandResult
from oh_goon.engine.git import GitService
from oh_goon.integrations._fleet_plan_step_outcome import StepOutcome
from oh_goon.integrations.agent_review_execution import (
    accept_agent_phase_output,
    agent_phase_output_contract,
    execute_provider_agent,
    provider_agent_request,
)
from oh_goon.integrations.fleet_plan_step_publication import publish_direct_attempt_outputs
from tests.factories.agent_review import agent_review_case


@pytest.mark.parametrize("candidate", ["admitted-candidate", "other-candidate"])
def test_proposal_publication_binds_to_the_admitted_candidate(tmp_path, candidate):
    resolver, path, repo, options = agent_review_case(tmp_path)
    plan, _, _ = resolver.resolve_frozen_agents(path, **options)
    step = next(
        s for s in plan.steps if s.kind == "agent" and s.workload.harness == "provider-proposal"
    )
    step = step.model_copy(
        update={"review_context": json.dumps({"candidate_identity": "admitted-candidate"})}
    )
    proposal = json.dumps(
        dict(
            schema="agent-patch-batch-v1",
            candidate_identity=candidate,
            summary="Scoped repair",
            operations=[
                dict(action="create", path="repo/new.txt", source_sha256=None, replacement="new")
            ],
        )
    )
    published = publish_direct_attempt_outputs(
        step, StepOutcome(argv=("provider",), returncode=0, stdout=proposal), repo
    )
    if candidate == "admitted-candidate":
        assert published.outcome.returncode == 0
        assert json.loads(published.outputs["proposal"])["candidate_identity"] == candidate
    else:
        assert published.outcome.returncode != 0
        assert published.outputs == {}
    assert not (repo / "new.txt").exists()


def test_provider_receives_readable_skill_text_and_the_complete_resource_closure(tmp_path):
    resolver, path, _, options = agent_review_case(tmp_path)
    resource = tmp_path / "skills/single-source-of-truth-review/data.bin"
    resource.write_bytes(b"\xff\x00\x01")
    plan, deliveries, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    payload = provider_agent_request(
        step,
        deliveries[step.step_id],
        repository_evidence="Producer-qualified repository orientation",
    )
    source = json.loads(payload["messages"][1]["content"])
    assert next(iter(source)) == "repository_evidence"
    assert source["repository_evidence"] == "Producer-qualified repository orientation"
    members = {item["path"]: item for item in source["skill"]}
    assert members["skill/SKILL.md"]["encoding"] == "utf-8"
    assert "Inspect code.txt" in members["skill/SKILL.md"]["content"]
    assert base64.b64decode(members["skill/data.bin"]["content"]) == resource.read_bytes()
    assert set(members) == {
        "skill/" + member.path for member in deliveries[step.step_id].source.skill.members
    }


def test_oversized_complete_source_fails_before_later_members_credentials_or_launch(
    tmp_path, monkeypatch
):
    from oh_goon.integrations import agent_review_execution as execution

    resolver, path, repo, options = agent_review_case(tmp_path)
    # Each backslash occupies four bytes after both JSON encodings.
    (repo / "00-oversized.txt").write_text("\\" * 4000, encoding="utf-8")
    (repo / "zz-later.txt").write_text("must not be serialized", encoding="utf-8")
    plan, deliveries, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    connection = step.workload.connection.model_copy(
        update={
            "provider": step.workload.connection.provider.model_copy(
                update={
                    "max_request_bytes": 12000,
                    "api_key_file": str(tmp_path / "unavailable-provider-key"),
                }
            )
        }
    )
    step = step.model_copy(
        update={"workload": step.workload.model_copy(update={"connection": connection})}
    )
    original_member = execution._prompt_member

    def reject_later_member(member, *, prefix, **kwargs):
        if prefix == "repo/" and member.path == "zz-later.txt":
            pytest.fail("over-budget request serialized a later repository member")
        return original_member(member, prefix=prefix, **kwargs)

    monkeypatch.setattr(execution, "_prompt_member", reject_later_member)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    process = SimpleNamespace(
        host_environment={},
        paths=SimpleNamespace(tmp=scratch),
        command_runner=lambda *a, **kw: pytest.fail("oversize source launched a model"),
    )
    with pytest.raises(FleetPlanInvalid, match="complete Agent source"):
        execute_provider_agent(
            step,
            deliveries[step.step_id],
            process,
            SimpleNamespace(),
            timeout=1,
            repository_evidence="Producer-qualified repository orientation",
        )
    assert not list(scratch.iterdir())


def test_provider_worker_receives_exact_budget_bytes_with_nested_json_escaping(tmp_path):
    resolver, path, repo, options = agent_review_case(tmp_path)
    escaped = 'Unicode 🌿, quote ", backslash \\, newline\nand tab\t, separators\u0085\u2028\u2029'
    escaped_boundary = "x" * 4093 + '"\\🌿"\\🌿' + escaped
    binary = b"valid prefix then invalid UTF-8\xff"
    (repo / "escaped.txt").write_text(escaped_boundary, encoding="utf-8")
    (repo / "late-invalid.bin").write_bytes(binary)
    plan, deliveries, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    handoff = deliveries[step.step_id]
    context = {"prior": {"message": escaped}}
    step = step.model_copy(update={"review_context": json.dumps(context)})
    envelope = provider_agent_request(step, handoff, repository_evidence=escaped)
    prompt = json.loads(envelope["messages"][1]["content"])
    assert prompt["repository_evidence"] == escaped
    assert prompt["context"] == context
    members = {member["path"]: member for member in prompt["repository"]}
    assert set(members) == {"repo/" + member.path for member in handoff.source.repository.members}
    assert members["repo/escaped.txt"]["content"] == escaped_boundary
    assert members["repo/late-invalid.bin"]["encoding"] == "base64"
    assert base64.b64decode(members["repo/late-invalid.bin"]["content"]) == binary
    assert "🌿" in envelope["messages"][1]["content"]
    assert len(envelope["messages"][1]["content"].splitlines()) == 1

    def encode_envelope():
        return json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    # Include the cap itself, which travels as a number inside the worker payload.
    envelope["connection"]["provider"]["max_request_bytes"] = 1024
    limit = len(encode_envelope())
    envelope["connection"]["provider"]["max_request_bytes"] = limit
    expected = encode_envelope()
    assert len(expected) == limit
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    received = []

    def runner(*args, **_kwargs):
        received.append(Path(args[-1]).read_bytes())
        return CommandResult(
            argv=args,
            returncode=0,
            stdout=review_record(step, handoff).model_dump_json(),
            stderr="",
        )

    process = SimpleNamespace(
        host_environment={},
        environment={},
        paths=SimpleNamespace(tmp=scratch),
        command_runner=runner,
    )

    def execute_with_budget(budget):
        connection = step.workload.connection
        connection = connection.model_copy(
            update={
                "provider": connection.provider.model_copy(update={"max_request_bytes": budget})
            }
        )
        bounded = step.model_copy(
            update={"workload": step.workload.model_copy(update={"connection": connection})}
        )
        return execute_provider_agent(
            bounded,
            handoff,
            process,
            SimpleNamespace(cancel_requested=None, runtime_supervision=None),
            timeout=1,
            repository_evidence=escaped,
        )

    assert execute_with_budget(limit).returncode == 0
    assert received == [expected]
    with pytest.raises(FleetPlanInvalid, match="complete Agent source"):
        execute_with_budget(limit - 1)
    assert received == [expected]
    assert not list(scratch.iterdir())


def native_phase_case(tmp_path):
    resolver, path, repo, options = agent_review_case(tmp_path)
    selected = ResolvedNativeAgent(
        agent="pi",
        profile_name="isolated",
        definition=NativeAgentDefinition(executable="/native/pi"),
        profile=NativeAgentProfile(backend="bubblewrap", inference_profile="review"),
        connection=options.pop("connection"),
        executable_sha256="a" * 64,
    )
    options.update(native_agent=selected, repository=repo)
    plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    return plan, handoffs, repo


def review_record(step, handoff):
    member = next(
        member for member in handoff.source.repository.members if member.path == "code.txt"
    )
    return AgentReviewRecord(
        reviewer=step.step_id,
        candidate_identity=handoff.source.repository.content_identity,
        scope_identity=review_scope(handoff),
        skill_identity=handoff.source.skill.content_identity,
        verdict="FINDING",
        summary="Reproduced defect",
        reviewed_paths=tuple("repo/" + member.path for member in handoff.source.repository.members),
        findings=[
            dict(
                finding_id="f1",
                explanation="broken source",
                evidence=[dict(path="repo/code.txt", sha256=member.sha256, line=1)],
            )
        ],
    )


@pytest.mark.parametrize("native", [False, True])
def test_shared_phase_acceptor_preserves_existing_review_contract(tmp_path, native):
    if native:
        plan, handoffs, _ = native_phase_case(tmp_path)
    else:
        resolver, path, _, options = agent_review_case(tmp_path)
        plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff)
    result = accept_agent_phase_output(
        step,
        handoff,
        StepOutcome(argv=("selected",), returncode=0, stdout=record.model_dump_json()),
    )
    assert result.returncode == 0
    assert isinstance(result.observations[0], AgentReviewObservation)
    assert result.observations[0].record == record
    assert 'schema="oh-goon.agent-review/v1"' in agent_phase_output_contract(step)


@pytest.mark.parametrize(
    "field",
    ["candidate_identity", "scope_identity", "skill_identity", "reviewer", "reviewed_paths"],
)
def test_native_review_rejects_wrong_source_skill_occurrence_and_omission(tmp_path, field):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff).model_copy(
        update={field: () if field == "reviewed_paths" else "other"}
    )
    with pytest.raises(FleetPlanInvalid):
        accept_agent_phase_output(
            step, handoff, StepOutcome(argv=("pi",), returncode=0, stdout=record.model_dump_json())
        )


@pytest.mark.parametrize("native", [False, True])
def test_partial_review_accepts_flat_identity_and_rejects_a_nested_identity_wrapper(
    tmp_path, native
):
    if native:
        plan, handoffs, _ = native_phase_case(tmp_path)
    else:
        resolver, path, _, options = agent_review_case(tmp_path)
        plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff).model_copy(
        update={
            "verdict": "INSUFFICIENT_EVIDENCE",
            "reviewed_paths": ("repo/code.txt",),
            "findings": (),
        }
    )
    accepted = accept_agent_phase_output(
        step,
        handoff,
        StepOutcome(argv=("selected",), returncode=0, stdout=record.model_dump_json()),
    )
    assert accepted.returncode == 0
    assert accepted.observations[0].record == record
    nested = record.model_dump(mode="json")
    nested["identity"] = {
        field: nested.pop(field)
        for field in ("reviewer", "candidate_identity", "scope_identity", "skill_identity")
    }
    with pytest.raises(FleetPlanInvalid, match="invalid typed record"):
        accept_agent_phase_output(
            step, handoff, StepOutcome(argv=("selected",), returncode=0, stdout=json.dumps(nested))
        )


def test_native_review_appends_typed_claim_without_losing_native_observations(tmp_path):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    native = NativeAgentObservation(
        agent="pi",
        implementation_identity="pi:sha256:" + "a" * 64,
        profile="isolated",
        input_identity="input",
        occurrence=step.step_id,
        source_identity=handoff.source.repository.content_identity,
        role="review",
        native_event_count=1,
        settled=True,
        failed=False,
    )
    outcome = StepOutcome(
        argv=("pi",),
        returncode=0,
        stdout=review_record(step, handoff).model_dump_json(),
        observations=(native,),
    )
    result = accept_agent_phase_output(step, handoff, outcome)
    assert result.observations[0] is native
    assert len(result.observations) == 2
    assert isinstance(result.observations[1], AgentReviewObservation)


def test_failed_native_process_cannot_publish_a_false_clean_phase_result(tmp_path):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    outcome = StepOutcome(
        argv=("pi",),
        returncode=17,
        stdout='{"verdict":"CLEAN"}',
        stderr="native failure",
        physical_execution_id="original",
    )
    assert accept_agent_phase_output(step, handoffs[step.step_id], outcome) is outcome


def test_provider_adapter_still_rejects_untyped_clean_after_zero_exit(tmp_path):
    resolver, path, _, options = agent_review_case(tmp_path)
    plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    scratch = tmp_path / "provider-scratch"
    scratch.mkdir()
    process = SimpleNamespace(
        host_environment={},
        environment={},
        paths=SimpleNamespace(tmp=scratch),
        command_runner=lambda *args, **kwargs: CommandResult(
            0, '{"verdict":"CLEAN"}', "", argv=("provider",)
        ),
    )
    runtime = SimpleNamespace(cancel_requested=None, runtime_supervision=None)
    outcome = execute_provider_agent(
        step,
        handoffs[step.step_id],
        process,
        runtime,
        timeout=1,
        repository_evidence="Producer-qualified evidence",
    )
    assert outcome.returncode != 0
    assert outcome.observed_returncode == 0
    assert "record schema" in outcome.stderr
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("module", ("oh_goon", "json", "sitecustomize"))
def test_provider_worker_ignores_repository_python_imports_and_reports_native_failure(
    tmp_path, module
):
    resolver, path, _, options = agent_review_case(tmp_path)
    plan, handoffs, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    scratch = tmp_path / "provider-scratch"
    scratch.mkdir()
    marker = tmp_path / "hostile-import-executed"
    target = scratch / (module + ".py")
    if module == "oh_goon":
        package = scratch / module
        package.mkdir()
        target = package / "__init__.py"
    target.write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('repository code ran')\n"
        "raise RuntimeError('hostile repository import')\n"
    )

    def runner(*args, **kwargs):
        # A malformed native request must remain a real worker failure, with no
        # provider connection and no import selected from the request directory.
        Path(args[-1]).write_text("{}")
        completed = subprocess.run(
            args,
            cwd=kwargs["cwd"],
            env={**os.environ, **kwargs["env"], "PYTHONPATH": str(scratch)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return CommandResult(
            argv=args,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    process = SimpleNamespace(
        host_environment={},
        environment={},
        paths=SimpleNamespace(tmp=scratch),
        command_runner=runner,
    )
    outcome = execute_provider_agent(
        step,
        handoffs[step.step_id],
        process,
        SimpleNamespace(cancel_requested=None, runtime_supervision=None),
        timeout=1,
        repository_evidence="Producer-qualified evidence",
    )
    assert outcome.returncode != 0
    assert "KeyError: 'connection'" in outcome.stderr
    assert not marker.exists()
    assert not (scratch / "agent-provider-request.json").exists()


@pytest.mark.parametrize(
    "attack",
    [
        None,
        "bad_queue",
        "omitted_finding",
        "context_candidate",
        "context_scope",
        "context_partial",
        "context_shape",
        "adjudication_scope",
    ],
)
def test_native_adjudication_uses_original_exact_finding_partition(tmp_path, attack):
    plan, handoffs, _ = native_phase_case(tmp_path)
    review = review_record(plan.steps[0], handoffs[plan.steps[0].step_id])
    step = next(step for step in plan.steps if agent_phase_role(step) == "adjudication")
    context_review = review.model_dump(mode="json")
    if attack and attack.startswith("context_"):
        context_review = review_wire_record(review, handoffs[review.reviewer], review.reviewer)
        if attack == "context_candidate":
            context_review["candidate_identity"] = "another-candidate"
        elif attack == "context_scope":
            context_review["reviewed_paths"]["complete_scope"] = "another-scope"
        elif attack == "context_partial":
            context_review["reviewed_paths"] = ["repo/code.txt"]
        else:
            context_review = "malformed review"
    step = step.model_copy(update={"review_context": json.dumps({"reviews": [context_review]})})
    record = dict(
        schema="oh-goon.agent-adjudication/v1",
        candidate_identity=review.candidate_identity,
        scope_identity=review.scope_identity,
        dispositions=[
            dict(
                reviewer=review.reviewer, finding_id="f1", decision="repair", rationale="one defect"
            )
        ],
        queue=[
            dict(
                queue_id="q1",
                findings=[dict(reviewer=review.reviewer, finding_id="f1")],
                rationale="one causal root",
                regression_expectation="reproduce defect",
            )
        ],
    )
    if attack == "bad_queue":
        record["queue"][0]["findings"] = []
    elif attack == "omitted_finding":
        record["dispositions"] = []
    elif attack == "adjudication_scope":
        record["scope_identity"] = record["scope_identity"][:-3]
    outcome = StepOutcome(argv=("pi",), returncode=0, stdout=json.dumps(record))
    if attack:
        with pytest.raises(FleetPlanInvalid):
            accept_agent_phase_output(step, handoffs[step.step_id], outcome)
    else:
        result = accept_agent_phase_output(step, handoffs[step.step_id], outcome)
        assert isinstance(result.observations[0], AgentReviewObservation)
        assert result.observations[0].record.queue[0].queue_id == "q1"


@pytest.mark.parametrize(
    "attack",
    [
        None,
        "wrong_candidate",
        "wrong_preimage",
        "bad_queue",
        "omitted_regression",
        "review_identity_metadata",
    ],
)
def test_native_proposal_retains_preimage_and_regression_queue_checks(tmp_path, attack):
    plan, handoffs, repo = native_phase_case(tmp_path)
    step = next(step for step in plan.steps if agent_phase_role(step) == "proposal")
    handoff = handoffs[step.step_id]
    member = next(
        member for member in handoff.source.repository.members if member.path == "code.txt"
    )
    step = step.model_copy(
        update={
            "review_context": json.dumps(
                {"adjudication": {"queue": [{"queue_id": "q1"}, {"queue_id": "q2"}]}}
            )
        }
    )
    record = dict(
        schema="agent-patch-batch-v1",
        candidate_identity=handoff.source.repository.content_identity,
        summary="repair the captured defect",
        operations=[
            dict(
                action="update",
                path="repo/code.txt",
                source_sha256=member.sha256,
                replacement="repaired\n",
            ),
            dict(
                action="create",
                path="repo/regression.txt",
                source_sha256=None,
                replacement="exit 0\n",
            ),
        ],
        regressions=[
            dict(queue_id=queue, path="repo/regression.txt", expectation="reproduce defect")
            for queue in ("q1", "q2")
        ],
    )
    if attack == "wrong_candidate":
        record["candidate_identity"] = "other"
    elif attack == "wrong_preimage":
        record["operations"][0]["source_sha256"] = "f" * 64
    elif attack == "bad_queue":
        record["regressions"][0]["queue_id"] = "other"
    elif attack == "omitted_regression":
        record["regressions"].pop()
    elif attack == "review_identity_metadata":
        record.update(
            reviewer=step.step_id,
            scope_identity=review_scope(handoff),
            skill_identity=handoff.source.skill.content_identity,
        )
    outcome = StepOutcome(argv=("pi",), returncode=0, stdout=json.dumps(record))
    if attack:
        with pytest.raises(FleetPlanInvalid):
            accept_agent_phase_output(step, handoff, outcome)
    else:
        result = accept_agent_phase_output(step, handoff, outcome)
        assert json.loads(result.stdout) == record
    assert (repo / "code.txt").read_text() == "broken\n"
    assert not (repo / "regression.txt").exists()


@pytest.mark.parametrize("field", ["api_key_env", "headers_from_env"])
def test_provider_credentials_cannot_export_process_local_control_plane_authority(tmp_path, field):
    resolver, path, _, options = agent_review_case(tmp_path)
    plan, deliveries, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    variable = local_access_protocol.LOCAL_ACCESS_ENV
    value = variable if field == "api_key_env" else {"x-auth": variable}
    provider = step.workload.connection.provider.model_copy(update={field: value})
    step = step.model_copy(
        update={
            "workload": step.workload.model_copy(
                update={
                    "connection": step.workload.connection.model_copy(update={"provider": provider})
                }
            )
        }
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    process = SimpleNamespace(
        host_environment={variable: "private-control-authority"},
        paths=SimpleNamespace(tmp=scratch),
        command_runner=lambda *a, **kw: pytest.fail("control-plane authority reached a child"),
    )
    with pytest.raises(FleetPlanInvalid, match="control-plane"):
        execute_provider_agent(
            step,
            deliveries[step.step_id],
            process,
            SimpleNamespace(),
            timeout=1,
            repository_evidence="Producer-qualified repository orientation",
        )
    assert not list(scratch.iterdir())


@pytest.mark.parametrize(
    "attack",
    (
        "wrong_scope",
        "wrong_candidate",
        "wrong_skill",
        "wrong_reviewer",
        "mixed_scope",
        "missing_scope",
        "nested_partial",
        "partial_paths",
        "duplicate_paths",
        "incomplete_verdict",
        "duplicate_scope_key",
        "implicit_complete",
    ),
)
def test_compact_review_requires_an_explicit_exact_whole_scope(tmp_path, attack):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff)
    payload = review_wire_record(record, handoff, step.step_id)
    if attack == "wrong_scope":
        payload["reviewed_paths"]["complete_scope"] = "other"
    elif attack in ("wrong_candidate", "wrong_skill", "wrong_reviewer"):
        field = {
            "wrong_candidate": "candidate_identity",
            "wrong_skill": "skill_identity",
            "wrong_reviewer": "reviewer",
        }[attack]
        payload[field] = "other"
    elif attack == "mixed_scope":
        payload["reviewed_paths"]["paths"] = ["repo/code.txt"]
    elif attack == "missing_scope":
        payload["reviewed_paths"] = {}
    elif attack == "nested_partial":
        payload["reviewed_paths"] = [{"complete_scope": record.scope_identity}]
    elif attack == "partial_paths":
        payload["reviewed_paths"] = ["repo/code.txt"]
    elif attack == "duplicate_paths":
        payload["reviewed_paths"] = ["repo/code.txt", "repo/code.txt"]
    elif attack == "incomplete_verdict":
        payload["verdict"] = "INSUFFICIENT_EVIDENCE"
        payload["findings"] = []
    elif attack == "implicit_complete":
        payload["verdict"] = "CLEAN"
        payload["findings"] = []
        payload["reviewed_paths"] = []
    text = json.dumps(payload)
    if attack == "duplicate_scope_key":
        text = text.replace('"complete_scope":', '"complete_scope":"other","complete_scope":')
    with pytest.raises(FleetPlanInvalid):
        accept_agent_phase_output(
            step, handoff, StepOutcome(argv=("pi",), returncode=0, stdout=text)
        )


@pytest.mark.parametrize("attack", ["partial", "duplicate", "stale", "skill", "occurrence"])
def test_compacting_a_retained_record_cannot_upgrade_invalid_coverage(tmp_path, attack):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff)
    updates = {
        "partial": {"reviewed_paths": ("repo/code.txt",)},
        "duplicate": {"reviewed_paths": ("repo/code.txt", "repo/code.txt")},
        "stale": {"candidate_identity": "stale"},
        "skill": {"skill_identity": "another-skill"},
        "occurrence": {"reviewer": "another-reviewer"},
    }
    with pytest.raises(FleetPlanInvalid):
        review_wire_record(record.model_copy(update=updates[attack]), handoff, step.step_id)


def test_partial_review_retains_explicit_paths_and_original_skill_provenance(tmp_path):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff).model_copy(
        update={
            "verdict": "INSUFFICIENT_EVIDENCE",
            "findings": (),
            "reviewed_paths": ("repo/code.txt",),
        }
    )
    wire = review_wire_record(record, handoff, step.step_id)
    assert wire["reviewed_paths"] == ["repo/code.txt"]
    assert accept_review(json.dumps(wire), handoff, step.step_id) == record
    assert review_from_context(wire, handoff) == record
    stale = {**wire, "candidate_identity": "another-candidate"}
    with pytest.raises(FleetPlanInvalid):
        review_from_context(stale, handoff)


def test_compact_clean_is_an_explicit_claim_with_canonical_complete_paths(tmp_path):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff).model_copy(update={"verdict": "CLEAN", "findings": ()})
    payload = record.model_dump(mode="json")
    payload["reviewed_paths"] = {"complete_scope": record.scope_identity}
    accepted = accept_agent_phase_output(
        step, handoff, StepOutcome(argv=("pi",), returncode=0, stdout=json.dumps(payload))
    )
    assert accepted.observations[0].record == record
    assert accepted.observations[0].record.model_dump(mode="json")["reviewed_paths"] == [
        "repo/" + member.path for member in handoff.source.repository.members
    ]


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("violation", ["summary", "explanation", "evidence"])
def test_review_field_limits_apply_below_the_whole_record_budget(tmp_path, compact, violation):
    plan, handoffs, _ = native_phase_case(tmp_path)
    step = plan.steps[0]
    handoff = handoffs[step.step_id]
    record = review_record(step, handoff)
    payload = (
        review_wire_record(record, handoff, step.step_id)
        if compact
        else record.model_dump(mode="json")
    )
    assert accept_review(json.dumps(payload), handoff, step.step_id) == record
    if violation == "summary":
        payload["summary"] = "x" * 4000
    elif violation == "explanation":
        payload["findings"][0]["explanation"] = "x" * 4000
    else:
        payload["findings"][0]["evidence"] *= 16
    accepted = accept_review(json.dumps(payload), handoff, step.step_id)
    assert accepted.summary == payload["summary"]
    assert accepted.findings[0].explanation == payload["findings"][0]["explanation"]
    assert len(accepted.findings[0].evidence) == len(payload["findings"][0]["evidence"])
    if violation == "summary":
        payload["summary"] += "x"
    elif violation == "explanation":
        payload["findings"][0]["explanation"] += "x"
    else:
        payload["findings"][0]["evidence"].append(payload["findings"][0]["evidence"][0])
    text = json.dumps(payload)
    assert len(text.encode()) < MAX_REVIEW_BYTES
    with pytest.raises(FleetPlanInvalid, match="invalid typed record"):
        accept_review(text, handoff, step.step_id)


def test_review_schema_selection_cannot_change_a_previous_occurrences_frozen_identities(tmp_path):
    plan, handoffs, _ = native_phase_case(tmp_path)
    first, second = [step for step in plan.steps if agent_phase_role(step) == "review"][:2]
    original = review_output_schema(handoffs[first.step_id], first.step_id)
    before = json.dumps(original, sort_keys=True)
    other = review_output_schema(handoffs[second.step_id], second.step_id)
    assert json.dumps(original, sort_keys=True) == before
    for schema, step in ((original, first), (other, second)):
        handoff = handoffs[step.step_id]
        assert schema["properties"]["reviewer"]["enum"] == [step.step_id]
        assert schema["properties"]["candidate_identity"]["enum"] == [
            handoff.source.repository.content_identity
        ]
        assert schema["properties"]["scope_identity"]["enum"] == [review_scope(handoff)]
        assert schema["properties"]["skill_identity"]["enum"] == [
            handoff.source.skill.content_identity
        ]


@pytest.mark.parametrize("request_budget", [6500, 8000])
def test_provider_step_preserves_evidence_within_selected_request_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_budget: int
) -> None:
    from oh_goon.integrations import fleet_plan_step_execution as execution

    resolver, path, repo, options = agent_review_case(tmp_path)
    connection = options["connection"]
    options["connection"] = connection.model_copy(
        update={
            "provider": connection.provider.model_copy(update={"max_request_bytes": request_budget})
        }
    )
    plan, deliveries, _ = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    handoff = deliveries[step.step_id]
    evidence = "Producer-owned presentation " + "x" * 7000
    received: list[str] = []

    def disclose(stdout: str, *, expected_capture_identity: str, max_chars: int = 6000) -> str:
        assert stdout == "packet"
        assert expected_capture_identity == handoff.source.repository.content_identity
        if len(evidence) > max_chars:
            raise FleetPlanInvalid("Native task evidence presentation exceeds the prompt budget")
        return evidence

    def consume(**kwargs):
        received.append(kwargs["repository_evidence"])
        return execution.StepOutcome(argv=("synthetic-provider",), returncode=0)

    monkeypatch.setattr(execution, "task_evidence_prompt", disclose)
    monkeypatch.setattr(execution, "_execute_model_agent", consume)
    monkeypatch.setattr(
        execution,
        "_execute_command_step",
        lambda *args: execution.StepOutcome(
            argv=("synthetic-producer",), returncode=0, stdout="packet"
        ),
    )
    runtime = execution.StepRuntime(
        git=GitService(),
        tools=None,
        extensions=None,
        agent_delivery_for=lambda *args: handoff.encode_prework_delivery(),
        cancel_requested=None,
    )
    if request_budget < len(evidence):
        with pytest.raises(FleetPlanInvalid, match="exceeds the prompt budget"):
            execution._execute_typed_step(repo, step, SimpleNamespace(), runtime, attempt_number=1)
        assert received == []
    else:
        assert (
            execution._execute_typed_step(
                repo, step, SimpleNamespace(), runtime, attempt_number=1
            ).returncode
            == 0
        )
        assert received == [evidence]
