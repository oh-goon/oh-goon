"""Caller limits and receipts for bounded repair through ordinary Fleet Runs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from oh_goon.core.models.agent_campaign_control import AgentCampaignControlReceipt, CampaignAction
from oh_goon.core.models.agent_goal import AgentGoalIntent, AgentGoalProgress, AgentGoalProposal
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.diagnosis import DiagnosisRecord
from oh_goon.core.models.fleet_plan_execution_policy import FleetPlanRunLimits
from oh_goon.core.models.implementation_plan import MilestoneBinding
from oh_goon.core.models.provider_failure import ProviderFailureEvidence
from oh_goon.core.product_identity import stable_id

if TYPE_CHECKING:
    from oh_goon.core.models.agent_providers import AgentConnection
    from oh_goon.core.models.run import FleetRunDetail


MAX_AGENT_CAMPAIGN_MESSAGE_CHARS = 4096
TRUNCATED_AGENT_CAMPAIGN_MESSAGE = (
    "Campaign diagnostic exceeded its redacted retention budget [truncated]"
)


class AgentRepairDeadlines(ImmutableModel):
    """Shared Step and campaign limits for configuration and execution."""

    timeout_seconds: float = Field(strict=True, gt=0, le=86400, allow_inf_nan=False)
    step_timeout_seconds: float = Field(strict=True, gt=0, le=21600, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_step_deadline(self) -> AgentRepairDeadlines:
        # A Step deadline larger than the campaign deadline can never
        # be honored; reject the incompatible budget at admission.
        if self.step_timeout_seconds > self.timeout_seconds:
            raise ValueError("step_timeout_seconds must not exceed timeout_seconds")
        return self


class AgentRepairBudget(AgentRepairDeadlines):
    max_attempts: int = Field(strict=True, ge=1, le=32)
    # Explicit reserves: repair admission must never consume the time
    # independent verification and settlement still need.
    verification_reserve_seconds: float = Field(default=0.0, ge=0, le=86400, allow_inf_nan=False)
    settlement_reserve_seconds: float = Field(default=0.0, ge=0, le=86400, allow_inf_nan=False)
    # Diagnosis runs read-only and must not consume the repair budget.
    diagnostic_budget_seconds: float = Field(default=0.0, ge=0, le=86400, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_nested_deadlines(self) -> AgentRepairBudget:
        if (
            self.step_timeout_seconds
            + self.verification_reserve_seconds
            + self.settlement_reserve_seconds
            > self.timeout_seconds
        ):
            raise ValueError(
                "step timeout plus verification and settlement reserves "
                "must not exceed timeout_seconds"
            )
        if (
            self.diagnostic_budget_seconds
            + self.step_timeout_seconds
            + self.verification_reserve_seconds
            + self.settlement_reserve_seconds
            > self.timeout_seconds
        ):
            raise ValueError(
                "diagnostic budget plus step timeout and reserves must not exceed timeout_seconds"
            )
        return self


class AgentRepairContext(ImmutableModel):
    """Frozen limits transported in each original admitted target, never model data."""

    repair_id: str = Field(min_length=1, max_length=160)
    attempt: int = Field(strict=True, ge=1, le=160)
    max_attempts: int = Field(strict=True, ge=1, le=160)
    limits: FleetPlanRunLimits
    previous_run_id: str | None = Field(default=None, min_length=1)
    phase: (
        Literal["implementation", "review", "adjudicate", "repair", "regression", "verification"]
        | None
    ) = Field(default=None, exclude_if=lambda value: value is None)
    review_pass: int | None = Field(
        default=None, ge=1, le=32, exclude_if=lambda value: value is None
    )
    original_execution_digest: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    candidate_identity: str | None = Field(default=None, exclude_if=lambda value: value is None)
    scope_identity: str | None = Field(default=None, exclude_if=lambda value: value is None)
    write_roots: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    campaign_revision: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    control_revision: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)
    # Repair write authority requires an accepted diagnosis bound to
    # the failed Run; review/adjudicate phases carry none.
    diagnosis: DiagnosisRecord | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_attempt(self) -> AgentRepairContext:
        if self.attempt > self.max_attempts:
            raise ValueError("repair attempt exceeds caller budget")
        if (self.previous_run_id is None) != (self.attempt == 1):
            raise ValueError("repair continuation must identify its previous Run")
        metadata = (
            self.review_pass,
            self.original_execution_digest,
            self.candidate_identity,
            self.scope_identity,
        )
        if self.phase is None and (
            any(value is not None for value in metadata) or self.write_roots
        ):
            raise ValueError("phase metadata requires an explicit phase")
        if self.phase is not None and (
            any(value is None for value in metadata) or not self.write_roots
        ):
            raise ValueError(
                "phase admission requires original execution, candidate, scope and write authority"
            )
        return self

    def observation(
        self,
        *,
        maximum_review_passes: int,
        regression: tuple[str, ...],
        verification: tuple[str, ...],
    ) -> dict[str, object]:
        """Bounded context common to delivery and independent readback."""
        return {
            "authority": "observation_only",
            "phase": self.phase,
            "review_pass": self.review_pass,
            "maximum_review_passes": maximum_review_passes,
            "run_ordinal": self.attempt,
            "remaining_runs_after_admission": self.max_attempts - self.attempt,
            "limits": self.limits.model_dump(mode="json"),
            "regression_after_edit": regression,
            "required_final_verification": verification,
        }


class AgentRepairStopReason(StrEnum):
    CONVERGED = "converged"
    REVIEW_INCOMPLETE = "review_incomplete"
    ADJUDICATION_INCOMPLETE = "adjudication_incomplete"
    REGRESSION_FAILED = "regression_failed"
    VERIFICATION_FAILED = "verification_failed"
    NO_PROGRESS = "no_progress"
    DECISION_REQUIRED = "decision_required"
    SUPERVISION_DISABLED = "supervision_disabled"
    TEST_PASSED = "test_passed"
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    FEEDBACK_UNAVAILABLE = "feedback_unavailable"
    PROPOSAL_FAILED = "proposal_failed"
    APPLY_FAILED = "apply_failed"
    SOURCE_CHANGED = "source_changed"
    EXECUTION_UNRESOLVED = "execution_unresolved"


@dataclass(frozen=True, slots=True)
class AgentRepairResult:
    """Committed campaign receipt; child Runs retain execution-result authority."""

    repair_id: str
    budget: AgentRepairBudget
    stop_reason: AgentRepairStopReason
    attempts: tuple[FleetRunDetail, ...]
    message: str = ""
    admitted_run_ids: tuple[str, ...] = ()
    unresolved_run_ids: tuple[str, ...] = ()
    committed_decision_id: str | None = None
    journal_revision: int | None = None
    campaign_journal: AgentCampaignReadback | None = None

    @property
    def test_passed(self) -> bool:
        return self.stop_reason in (
            AgentRepairStopReason.TEST_PASSED,
            AgentRepairStopReason.CONVERGED,
        )

    @property
    def converged(self) -> bool:
        return self.stop_reason is AgentRepairStopReason.CONVERGED


ProviderRouteDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def provider_connection_digest(connection: AgentConnection) -> str:
    """Bind the frozen model and endpoint including credential references, never values."""
    return stable_id("provider-route", connection.model_dump(mode="json")).removeprefix(
        "provider-route-"
    )


class NativeReviewRefusal(ImmutableModel):
    """The CLI reported a free limit. This makes no claim about provider billing."""

    kind: Literal["native_free_limit_reported"] = "native_free_limit_reported"
    origin: Literal["opencode"] = "opencode"
    acceptance: Literal["unknown"] = "unknown"


class AgentProviderSwitch(ImmutableModel):
    """Single-use successor selection under the original campaign decision."""

    fleet_run_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    step_id: str = Field(min_length=1)
    physical_execution_id: str = Field(min_length=1)
    failure: ProviderFailureEvidence | NativeReviewRefusal
    from_digest: ProviderRouteDigest
    to_digest: ProviderRouteDigest
    successor_run_id: str = Field(min_length=1, max_length=160)
    not_before: AwareDatetime

    @model_validator(mode="after")
    def require_distinct_successor(self) -> AgentProviderSwitch:
        if self.fleet_run_id == self.successor_run_id or self.from_digest == self.to_digest:
            raise ValueError("A provider switch requires a new Run and a different route")
        if isinstance(self.failure, ProviderFailureEvidence) and (
            self.failure.kind not in {"pre_send_unavailable", "transient_refusal"}
            or self.failure.multiple_requests
            or self.failure.tool_effects != "not_applicable"
        ):
            raise ValueError("A provider switch requires one unambiguous tool-free refusal")
        return self


class AgentCampaignRunEvidence(ImmutableModel):
    fleet_run_id: str = Field(min_length=1)
    terminal_sequence: int = Field(ge=1)
    operation_ids: tuple[str, ...] = ()


class AgentReviewReuse(ImmutableModel):
    """Explicit, single-use successor to a closed implementation campaign."""

    campaign_id: str = Field(min_length=1, max_length=160)
    decision_id: str = Field(min_length=1, max_length=160)
    implementation: AgentCampaignRunEvidence
    verification: AgentCampaignRunEvidence
    refused_review: AgentCampaignRunEvidence
    review_digest: ProviderRouteDigest
    switch: AgentProviderSwitch


class AgentCampaignIntent(ImmutableModel):
    """Bounded original intent retained once before phase admission."""

    kind: Literal["intent"] = "intent"
    campaign_id: str = Field(min_length=1, max_length=160)
    expected_revision: Literal[0] = 0
    repository_id: str = Field(min_length=1)
    original_execution_digest: str = Field(min_length=1)
    budget: AgentRepairBudget
    maximum_runs: int = Field(ge=1, le=160)
    deadline_at: AwareDatetime
    milestone: MilestoneBinding | None = Field(default=None, exclude_if=lambda value: value is None)
    review_reuse: AgentReviewReuse | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    initial_phase: str = Field(min_length=1)
    initial_step_ids: tuple[str, ...] = Field(min_length=1)
    goal: AgentGoalIntent | None = Field(default=None, exclude_if=lambda value: value is None)
    goal_summary: str | None = Field(
        default=None, max_length=256, exclude_if=lambda value: value is None
    )
    goal_sha256: ProviderRouteDigest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    provider_labels: tuple[Annotated[str, Field(max_length=144)], ...] = Field(
        default=(), max_length=4, exclude_if=lambda value: not value
    )
    provider_routes: tuple[ProviderRouteDigest, ...] = Field(
        default=(), max_length=4, exclude_if=lambda value: not value
    )
    candidate_identity: str | None = None
    scope_identity: str | None = None
    write_roots: tuple[str, ...] = ()

    @property
    def final_phase(self) -> str:
        from oh_goon.core.agent_review_plan import campaign_order

        return campaign_order(implement_first=self.implement_first)[-1]

    @property
    def implement_first(self) -> bool:
        return self.initial_phase == "implementation" or self.review_reuse is not None

    @model_validator(mode="after")
    def validate_provider_routes(self) -> AgentCampaignIntent:
        if self.goal is not None and (
            self.initial_phase != "regression"
            or self.initial_step_ids != tuple(c.step_id for c in self.goal.regression)
            or self.maximum_runs != 4 * (self.budget.max_attempts - 1) + 3
            or not self.candidate_identity
            or not self.scope_identity
            or not self.write_roots
        ):
            raise ValueError("Goal campaigns must start with the entire admitted baseline")
        reuse = self.review_reuse
        if reuse and (
            self.initial_phase != "review"
            or self.goal
            or self.milestone
            or not self.provider_routes
            or self.maximum_runs != len(self.provider_routes)
            or reuse.switch.successor_run_id != self.campaign_id
            or reuse.switch.fleet_run_id != reuse.refused_review.fleet_run_id
            or not isinstance(reuse.switch.failure, NativeReviewRefusal)
            or reuse.switch.to_digest != self.provider_routes[0]
            or reuse.switch.from_digest in self.provider_routes
        ):
            raise ValueError("A review continuation must select the approved fresh review only")
        if self.provider_routes and (
            (not reuse and len(self.provider_routes) < 2)
            or len(set(self.provider_routes)) != len(self.provider_routes)
            or (self.goal is None and self.initial_phase not in ("review", "implementation"))
        ):
            raise ValueError("Failover requires a phased campaign and distinct ordered providers")
        return self


class AgentCampaignPhase(ImmutableModel):
    """Exact selected membership, appended in the Run admission transaction."""

    kind: Literal["phase"] = "phase"
    campaign_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    fleet_run_id: str = Field(min_length=1)
    context: AgentRepairContext
    execution_digest: str = Field(min_length=1)
    selected_step_ids: tuple[str, ...] = Field(min_length=1)


class AgentRegressionFeedbackReference(ImmutableModel):
    """Exact retained native diagnostic consumed by a recovery decision."""

    step_id: str = Field(min_length=1)
    attempt: Literal[1] = 1
    output_name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")
    physical_execution_id: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_count: int = Field(ge=1, le=2048)


class AgentRegressionRecovery(ImmutableModel):
    """A settled failed regression remains immutable while a fresh cycle repairs it."""

    fleet_run_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    candidate_identity: str = Field(min_length=1)
    scope_identity: str = Field(min_length=1)
    feedback: tuple[AgentRegressionFeedbackReference, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_feedback(self) -> AgentRegressionRecovery:
        identities = tuple((item.step_id, item.attempt, item.output_name) for item in self.feedback)
        if len(set(identities)) != len(identities):
            raise ValueError("Regression recovery feedback must identify unique Step outputs")
        return self


class AgentCampaignUnstartedSelection(ImmutableModel):
    """A requested identity with no admitted Run at the decision read cut."""

    selected_run_id: str = Field(min_length=1)
    phase_ordinal: int = Field(ge=1, le=160)
    phase: str = Field(min_length=1)
    selected_step_ids: tuple[str, ...] = Field(min_length=1)
    admission_status: Literal["not_admitted"] = "not_admitted"


class AgentCampaignDecision(ImmutableModel):
    """Policy output with bounded references to the settled inputs it consumed."""

    kind: Literal["decision"] = "decision"
    recorded_at: AwareDatetime | None = Field(default=None, exclude_if=lambda value: value is None)
    campaign_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    decision_id: str = Field(min_length=1, max_length=160)
    phase_ordinal: int = Field(ge=0, le=160)
    remaining_runs: int = Field(ge=0, le=160)
    consumed_runs: tuple[AgentCampaignRunEvidence, ...] = ()
    verified_execution_digest: str | None = Field(
        default=None, pattern=r"^sha256:[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )
    candidate_identity: str | None = None
    scope_identity: str | None = None
    next_phase: str | None = None
    next_step_ids: tuple[str, ...] = ()
    unstarted_selection: AgentCampaignUnstartedSelection | None = None
    stop_reason: AgentRepairStopReason | None = None
    passed_test_step_id: str | None = Field(default=None, min_length=1)
    unresolved_run_ids: tuple[str, ...] = ()
    regression_recovery: AgentRegressionRecovery | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    provider_switch: AgentProviderSwitch | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    goal_progress: AgentGoalProgress | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    goal_proposal: AgentGoalProposal | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    message: str = Field(default="", max_length=MAX_AGENT_CAMPAIGN_MESSAGE_CHARS)

    @model_validator(mode="after")
    def validate_decision(self) -> AgentCampaignDecision:
        if (self.stop_reason is AgentRepairStopReason.TEST_PASSED) != (
            self.passed_test_step_id is not None
        ):
            raise ValueError(
                "Test-passed decision requires exactly its accepted native test reference"
            )
        if self.stop_reason is None and (self.next_phase is None or not self.next_step_ids):
            raise ValueError("advancement requires the selected next phase")
        if self.stop_reason is not None and (self.next_phase is not None or self.next_step_ids):
            raise ValueError("terminal decision cannot select another phase")
        if self.unstarted_selection is not None and self.stop_reason is None:
            raise ValueError("Unstarted selection requires a blocking terminal decision")
        if self.regression_recovery is not None and (
            self.stop_reason is not None or self.next_phase != "review"
        ):
            raise ValueError("Regression recovery requires a fresh review advancement")
        if self.provider_switch is not None and (
            self.stop_reason is not None
            or self.next_phase not in {"review", "adjudicate", "repair"}
            or self.regression_recovery is not None
            or self.unresolved_run_ids
            or not self.remaining_runs
        ):
            raise ValueError("A provider switch can only select a settled Agent phase successor")
        return self


AgentCampaignFact = Annotated[
    AgentCampaignIntent | AgentCampaignPhase | AgentCampaignDecision,
    Field(discriminator="kind"),
]


class AgentCampaignRecord(ImmutableModel):
    session_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    fact: AgentCampaignFact


class AgentCampaignReadback(ImmutableModel):
    """Complete verified Journal cut; observing it never resumes work."""

    campaign_id: str
    journal_revision: int = Field(ge=0)
    review_successor_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    records: tuple[AgentCampaignRecord, ...]
    complete: bool = True
    controller_revision: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    supervision_stop_revision: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    controls: tuple[AgentCampaignControlReceipt, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )

    @property
    def operator_revision(self) -> int:
        return max(
            self.latest_revision,
            self.controller_revision or 0,
            self.supervision_stop_revision or 0,
            self.controls[-1].revision if self.controls else 0,
        )

    @property
    def control_actions(self) -> tuple[CampaignAction, ...]:
        if (
            not self.complete
            or not self.intent
            or not self.controller_revision
            or self.terminal_decision
        ):
            return ()
        last = self.controls[-1].action if self.controls else None
        if last == "cancel":
            return ()
        if self.supervision_stop_revision is not None or len(self.controls) >= 128:
            return ("cancel",)
        if last == "pause":
            return ("resume", "cancel")
        return ("pause", "cancel")

    @property
    def operator_token(self) -> str:
        return stable_id(
            "campaign-preview",
            {
                "campaign": self.campaign_id,
                "intent": self.intent.model_dump(mode="json") if self.intent else None,
                "controller": self.controller_revision,
                **(
                    {"supervision_stop": self.supervision_stop_revision}
                    if self.supervision_stop_revision is not None
                    else {}
                ),
                "phase_or_decision": self.latest_revision,
                "control": self.controls[-1].revision if self.controls else None,
            },
        ).removeprefix("campaign-preview-")

    @property
    def latest_revision(self) -> int:
        return self.records[-1].revision if self.records else 0

    @property
    def intent(self) -> AgentCampaignIntent | None:
        if self.records and isinstance(self.records[0].fact, AgentCampaignIntent):
            return self.records[0].fact
        return None

    @property
    def phases(self) -> tuple[AgentCampaignPhase, ...]:
        return tuple(
            record.fact for record in self.records if isinstance(record.fact, AgentCampaignPhase)
        )

    @property
    def terminal_decision(self) -> AgentCampaignDecision | None:
        if self.records and isinstance(self.records[-1].fact, AgentCampaignDecision):
            decision = self.records[-1].fact
            return decision if decision.stop_reason is not None else None
        return None
