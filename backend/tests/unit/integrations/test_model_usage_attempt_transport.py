"""Observed usage follows original attempts and never selects their result."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Never

import pytest

from oh_goon.core.models.agent_review import review_scope
from oh_goon.core.models.fleet_plan import ResolvedCommandStep, StepRetryPolicy
from oh_goon.core.models.fleet_plan_evidence import (
    PlanStepAttemptEvidence,
    PlanStepCancellationEvidence,
)
from oh_goon.core.models.model_usage import (
    MAX_MODEL_USAGE_RECEIPT_BYTES,
    ModelUsageObservation,
    ModelUsageReport,
)
from oh_goon.core.models.provider_failure import ProviderFailureEvidence
from oh_goon.engine.command import (
    CommandCancelledError,
    CommandOutputLimitExceeded,
    CommandResult,
    CommandSupervisorReceipt,
    CommandTimeoutExpired,
)
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.git import GitService
from oh_goon.integrations import _fleet_plan_step_retry as retries
from oh_goon.integrations._fleet_plan_step_evidence import cancellation_evidence
from oh_goon.integrations._fleet_plan_step_outcome import StepOutcome, settle_step_execution
from oh_goon.integrations.agent_review_execution import execute_provider_agent
from oh_goon.integrations.fleet_plan_output_limit import bounded_execution_failure_outcome
from oh_goon.integrations.fleet_plan_step_execution import StepRuntime
from tests.factories.agent_review import agent_review_case


def _usage(identity: str = "original-request", *, tokens: int = 0) -> ModelUsageReport:
    return ModelUsageReport(
        observations=(
            ModelUsageObservation(
                observation_id=identity,
                source="openai-chat-completions",
                scope="request",
                scope_identity=identity,
                implementation_identity="oh-goon-provider-client/v1",
                requested_model="requested",
                reported_model="reported",
                input_tokens=tokens,
                output_tokens=0,
                completeness="reported",
            ),
        )
    )


@pytest.fixture
def provider_attempt(tmp_path):
    resolver, path, _repository, options = agent_review_case(tmp_path)
    plan, handoffs, _source = resolver.resolve_frozen_agents(path, **options)
    step = plan.steps[0]
    scratch = tmp_path / "private-provider"
    scratch.mkdir(mode=0o700)
    process = SimpleNamespace(
        paths=SimpleNamespace(tmp=scratch), host_environment={}, environment={}
    )
    runtime = SimpleNamespace(cancel_requested=None, runtime_supervision=None)
    return step, handoffs[step.step_id], process, runtime


def _receipt(
    request: Path, environment: dict[str, str], usage: ModelUsageReport | None
) -> dict[str, Any]:
    return {
        "invocation_id": environment["OH_GOON_AGENT_STEP_USAGE_ID"],
        "usage": usage.model_dump(mode="json") if usage is not None else None,
    }


def _refusal() -> ProviderFailureEvidence:
    return ProviderFailureEvidence(
        origin="provider",
        kind="transient_refusal",
        stage="response_headers",
        acceptance="rejected",
        http_status=429,
        rejection_code="rate_limit_exceeded",
        tool_effects="not_applicable",
    )


def _invalid_response() -> ProviderFailureEvidence:
    return ProviderFailureEvidence(
        origin="client",
        kind="invalid_response",
        stage="response_body",
        acceptance="response_started",
        http_status=200,
        tool_effects="not_applicable",
    )


def _execute(case: tuple[Any, ...]) -> StepOutcome:
    step, handoff, process, runtime = case
    return execute_provider_agent(
        step,
        handoff,
        process,
        runtime,
        timeout=5,
        repository_evidence="Exact producer-qualified repository orientation",
    )


def _clean_review(case: tuple[Any, ...]) -> str:
    step, handoff, _process, _runtime = case
    return json.dumps(
        {
            "schema": "oh-goon.agent-review/v1",
            "reviewer": step.step_id,
            "candidate_identity": handoff.source.repository.content_identity,
            "scope_identity": review_scope(handoff),
            "skill_identity": handoff.source.skill.content_identity,
            "verdict": "CLEAN",
            "summary": "Completed the selected review",
            "reviewed_paths": [
                "repo/" + member.path for member in handoff.source.repository.members
            ],
            "findings": [],
        }
    )


@pytest.mark.parametrize("returncode", [2, 3, 17])
def test_usage_receipt_preserves_original_failure_and_private_scratch(provider_attempt, returncode):
    usage = _usage()
    process = provider_attempt[2]

    def runner(*args, **options):
        request = Path(args[-1])
        request.with_suffix(".usage.json").write_text(
            json.dumps(_receipt(request, options["env"], usage))
        )
        return CommandResult(returncode, "original output", "original failure", argv=args)

    process.command_runner = runner
    outcome = _execute(provider_attempt)
    assert outcome.returncode == returncode
    assert outcome.stdout == "original output"
    assert outcome.stderr == "original failure"
    assert outcome.model_usage == usage
    assert outcome.model_usage.observations[0].input_tokens == 0
    assert outcome.model_usage.observations[0].total_tokens is None
    assert outcome.failure_kind == ("model_output_truncated" if returncode == 3 else None)
    assert outcome.provider_failure is None
    assert not list(process.paths.tmp.iterdir())


@pytest.mark.parametrize(
    "variant",
    [
        "bound",
        "stale",
        "private",
        "spoof",
        "success",
        "other-exit",
        "wrong-code",
        "wrong-protocol",
        "proxied-refusal",
        "proxied-outage",
        "outage",
        "outage-with-usage",
        "refusal-with-usage",
        "unknown",
        "invalid-response-with-usage",
        "tool-effect",
        "hidden-tools",
    ],
)
def test_provider_failure_requires_one_exact_child_receipt_and_matching_exit(
    provider_attempt: tuple[Any, ...], variant: str
) -> None:
    process = provider_attempt[2]
    observed = _refusal()
    if "outage" in variant:
        observed = ProviderFailureEvidence(
            origin="transport",
            kind="pre_send_unavailable",
            stage="before_send",
            acceptance="not_sent",
            tool_effects="not_applicable",
        )
    elif variant == "unknown":
        observed = ProviderFailureEvidence(
            origin="provider",
            kind="unknown",
            stage="response_headers",
            acceptance="unknown",
            http_status=503,
            tool_effects="not_applicable",
        )
    elif variant == "invalid-response-with-usage":
        observed = _invalid_response()
    usage = _usage(tokens=12) if variant.endswith("-with-usage") else None
    if variant == "hidden-tools" or variant.startswith("proxied-"):
        step, *rest = provider_attempt
        connection = step.workload.connection
        if variant == "hidden-tools":
            selection = connection.selection.model_copy(
                update={"parameters": {"tools": [{"name": "example"}]}}
            )
            connection = connection.model_copy(update={"selection": selection})
        else:
            provider = connection.provider.model_copy(update={"proxy_url": "http://127.0.0.1:8000"})
            connection = connection.model_copy(update={"provider": provider})
        workload = step.workload.model_copy(update={"connection": connection})
        provider_attempt = (step.model_copy(update={"workload": workload}), *rest)
    status = {"success": 0, "other-exit": 7}.get(variant, 2)

    def runner(*args: str, **options: Any) -> CommandResult:
        request = Path(args[-1])
        receipt = _receipt(request, options["env"], usage)
        receipt["provider_failure"] = observed.model_dump(mode="json")
        if variant == "stale":
            receipt["invocation_id"] = "stale"
        elif variant == "private":
            receipt["provider_failure"]["body"] = "PRIVATE_RESPONSE"
        elif variant == "wrong-code":
            receipt["provider_failure"]["http_status"] = 503
        elif variant == "wrong-protocol":
            receipt["provider_failure"]["rejection_code"] = "rate_limit_error"
        elif variant == "tool-effect":
            receipt["provider_failure"]["tool_effects"] = "reported"
        if variant != "spoof":
            request.with_suffix(".usage.json").write_text(json.dumps(receipt))
        return CommandResult(
            status,
            _clean_review(provider_attempt) if status == 0 else "",
            "HTTP 429 " + _refusal().model_dump_json(),
            argv=args,
            supervisor=CommandSupervisorReceipt(),
            physical_execution_id="original-physical",
        )

    process.command_runner = runner
    outcome = _execute(provider_attempt)
    assert outcome.returncode == status
    accepted = variant in {"bound", "outage", "unknown", "invalid-response-with-usage"}
    assert outcome.provider_failure == (observed if accepted else None)
    assert outcome.model_usage == (usage if accepted else None)
    assert not list(process.paths.tmp.iterdir())


def test_refusal_with_private_request_cleanup_failure_cannot_settle(
    provider_attempt: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    step, _, process, _ = provider_attempt
    unlink = Path.unlink

    def fail_private_unlink(path: Path, missing_ok: bool = False) -> None:
        if path.parent == process.paths.tmp and path.name == "agent-provider-request.json":
            raise OSError("private diagnostic")
        unlink(path, missing_ok=missing_ok)

    def runner(*args: str, **options: Any) -> CommandResult:
        request = Path(args[-1])
        receipt = _receipt(request, options["env"], None)
        receipt["provider_failure"] = _refusal().model_dump(mode="json")
        request.with_suffix(".usage.json").write_text(json.dumps(receipt))
        return CommandResult(
            2,
            "",
            "",
            argv=args,
            supervisor=CommandSupervisorReceipt(),
            physical_execution_id="original-physical",
        )

    process.command_runner = runner
    monkeypatch.setattr(Path, "unlink", fail_private_unlink)
    outcome = _execute(provider_attempt)
    assert outcome.provider_failure == _refusal() and outcome.returncode == 2
    assert "private diagnostic" not in outcome.stderr
    settlement = settle_step_execution(step, outcome)
    assert settlement.reason == "CLEANUP_UNVERIFIED" and settlement.cleanup == "UNVERIFIED"


def test_rejected_typed_output_keeps_original_process_and_observed_usage(provider_attempt):
    usage = _usage()
    process = provider_attempt[2]
    supervisor = CommandSupervisorReceipt()

    def runner(*args, **options):
        request = Path(args[-1])
        request.with_suffix(".usage.json").write_text(
            json.dumps(_receipt(request, options["env"], usage))
        )
        return CommandResult(
            0,
            '{"verdict":"CLEAN"}',
            "",
            argv=args,
            physical_execution_id="original-physical",
            supervisor=supervisor,
        )

    process.command_runner = runner
    outcome = _execute(provider_attempt)
    assert outcome.returncode != 0
    assert outcome.observed_returncode == 0
    assert outcome.physical_execution_id == "original-physical"
    assert outcome.supervisor is supervisor
    assert outcome.model_usage == usage
    assert "record schema" in outcome.stderr
    assert not list(process.paths.tmp.iterdir())


@pytest.mark.parametrize(
    "condition",
    [
        "absent",
        "wrong-invocation",
        "invalid-json",
        "private-extra",
        "negative-count",
        "oversize",
        "duplicate-key",
        "symlink",
        "hardlink",
        "fifo",
    ],
)
@pytest.mark.parametrize("returncode", [0, 17])
def test_unavailable_or_malformed_usage_cannot_change_execution_result(
    provider_attempt, tmp_path, condition, returncode
):
    process = provider_attempt[2]
    victim = tmp_path / "independent-file"
    victim.write_text("Independent bytes must survive")

    def runner(*args, **options):
        request = Path(args[-1])
        target = request.with_suffix(".usage.json")
        wire = _receipt(request, options["env"], _usage())
        if condition == "wrong-invocation":
            wire["invocation_id"] = "0" * 32
        elif condition == "private-extra":
            wire["usage"]["observations"][0]["transcript"] = "private prompt"
        elif condition == "negative-count":
            wire["usage"]["observations"][0]["input_tokens"] = -1
        if condition == "symlink":
            target.symlink_to(victim)
        elif condition == "hardlink":
            os.link(victim, target)
        elif condition == "fifo":
            os.mkfifo(target)
        elif condition == "oversize":
            target.write_bytes(b"x" * (MAX_MODEL_USAGE_RECEIPT_BYTES + 1))
        elif condition == "invalid-json":
            target.write_text("{interrupted telemetry")
        elif condition == "duplicate-key":
            target.write_text(json.dumps(wire)[:-1] + ',"invocation_id":"foreign"}')
        elif condition != "absent":
            target.write_text(json.dumps(wire))
        return CommandResult(
            returncode,
            _clean_review(provider_attempt) if returncode == 0 else "physical stdout",
            "physical diagnostic",
            argv=args,
            supervisor=CommandSupervisorReceipt(),
            physical_execution_id="original-physical",
        )

    process.command_runner = runner
    outcome = _execute(provider_attempt)
    assert outcome.returncode == returncode
    assert outcome.stderr == "physical diagnostic"
    if returncode == 0:
        assert json.loads(outcome.stdout)["verdict"] == "CLEAN"
    else:
        assert outcome.stdout == "physical stdout"
    assert outcome.model_usage is None
    assert victim.read_text() == "Independent bytes must survive"
    assert not list(process.paths.tmp.iterdir())


@pytest.mark.parametrize("interruption", ["cancel", "timeout", "output-limit"])
@pytest.mark.parametrize("usage", [_usage(tokens=12), None], ids=["invalid-response", "refusal"])
def test_interruption_keeps_observed_telemetry_under_original_error_owner(
    provider_attempt: tuple[Any, ...],
    interruption: Literal["cancel", "timeout", "output-limit"],
    usage: ModelUsageReport | None,
) -> None:
    observed = _invalid_response() if usage is not None else _refusal()
    process = provider_attempt[2]
    reason: Literal["cancel", "timeout", "output_limit"] = (
        "output_limit" if interruption == "output-limit" else interruption
    )
    supervisor = CommandSupervisorReceipt(
        cleanup_reason=reason, process_group_cleanup_requested=True
    )
    original: CommandCancelledError | CommandTimeoutExpired | CommandOutputLimitExceeded
    if interruption == "cancel":
        original = CommandCancelledError(
            "cancelled original process",
            supervisor=supervisor,
            physical_execution_id="original-physical",
        )
    elif interruption == "timeout":
        original = CommandTimeoutExpired(
            ("provider",),
            5,
            supervisor=supervisor,
            physical_execution_id="original-physical",
        )
    else:
        original = CommandOutputLimitExceeded(
            stream="stderr",
            limit_bytes=16,
            stdout="",
            stderr="bounded error",
            supervisor=supervisor,
        )

    def runner(*args: str, **options: Any) -> Never:
        request = Path(args[-1])
        receipt = _receipt(request, options["env"], usage)
        receipt["provider_failure"] = observed.model_dump(mode="json")
        request.with_suffix(".usage.json").write_text(json.dumps(receipt))
        raise original

    process.command_runner = runner
    with pytest.raises(type(original)) as captured:
        _execute(provider_attempt)
    assert captured.value is original
    assert getattr(captured.value, "model_usage", None) == usage
    assert getattr(captured.value, "provider_failure", None) == observed
    assert not list(process.paths.tmp.iterdir())
    step = provider_attempt[0]
    if isinstance(original, CommandCancelledError):
        error = OperationCancelledError("Original cancellation")
        error.__cause__ = original
        evidence = cancellation_evidence(step, error)
        assert evidence.settlement.outcome == "CANCELLED"
        assert evidence.physical_execution_id == "original-physical"
        assert evidence.model_usage == usage
        assert evidence.provider_failure == observed
        assert (
            PlanStepCancellationEvidence.model_validate_json(evidence.model_dump_json()) == evidence
        )
    else:
        outcome = bounded_execution_failure_outcome(step, original)
        assert outcome.returncode != 0
        assert outcome.model_usage == usage
        assert outcome.provider_failure == observed


def test_retry_owner_keeps_usage_per_physical_attempt_and_old_attempts_unknown(
    tmp_path, monkeypatch
):
    step = ResolvedCommandStep(
        step_id="provider",
        argv=("provider",),
        timeout_seconds=5,
        retry=StepRetryPolicy(
            max_attempts=2,
            known_transient_exit_codes=(17,),
            reason="The selected transient failure is explicitly replayable",
            delays_seconds=(0,),
        ),
    )
    reports = (_usage("request-1", tokens=8), _usage("request-2", tokens=0))
    seen = []

    def execute(*_args, attempt_number, **_options):
        seen.append(attempt_number)
        return StepOutcome(
            argv=("provider",),
            returncode=17 if attempt_number == 1 else 0,
            physical_execution_id=f"physical-{attempt_number}",
            supervisor=CommandSupervisorReceipt(),
            model_usage=reports[attempt_number - 1],
        )

    monkeypatch.setattr(retries, "execute_direct_step", execute)
    git = GitService()
    runtime = StepRuntime(git=git, extensions=None, tools=None, cancel_requested=None)
    result = retries.execute_direct_with_retries(
        tmp_path, step, step, runtime, git.observe(tmp_path), step_order=1
    )
    assert seen == [1, 2]
    assert result.outcome.returncode == 0
    assert tuple(item.physical_execution_id for item in result.attempts) == (
        "physical-1",
        "physical-2",
    )
    assert tuple(item.model_usage for item in result.attempts) == reports
    for attempt in result.attempts:
        wire = attempt.model_dump(mode="json", round_trip=True)
        assert (
            PlanStepAttemptEvidence.model_validate_json(attempt.model_dump_json(round_trip=True))
            == attempt
        )
        wire.pop("model_usage")
        old = PlanStepAttemptEvidence.model_validate(wire)
        assert old.model_usage is None
        assert "model_usage" not in old.model_dump(mode="json")


def test_cancelled_outcome_usage_is_passive_even_when_settlement_is_incomplete():
    step = ResolvedCommandStep(step_id="model", argv=("provider",), timeout_seconds=5)
    error = OperationCancelledError("Unacknowledged original cancellation")
    error.__dict__["outcome"] = StepOutcome(argv=("provider",), returncode=17, model_usage=_usage())
    evidence = cancellation_evidence(step, error)
    assert evidence.settlement.outcome == "INCOMPLETE"
    assert evidence.physical_execution_id is None
    assert evidence.model_usage == _usage()
    old = evidence.model_dump(mode="json")
    old.pop("model_usage")
    assert PlanStepCancellationEvidence.model_validate(old).model_usage is None
