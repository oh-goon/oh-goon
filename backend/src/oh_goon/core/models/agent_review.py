"""Source-bound Agent claims. These records confer no execution or certification authority."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_goal import AgentGoalProposal
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.product_identity import stable_id

if TYPE_CHECKING:
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
    from oh_goon.core.models.implementation_plan import (
        ImplementationPlan,
        PlanTaskExecution,
    )

MAX_REVIEW_BYTES = 65536


def decode_agent_record(text: str) -> dict[str, Any]:
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_REVIEW_BYTES:
        raise FleetPlanInvalid("Agent record exceeds its byte budget")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            if key in result:
                raise FleetPlanInvalid("Agent record has duplicate fields")
            result[key] = value
        return result

    try:
        data = json.loads(text, object_pairs_hook=pairs)
    except (ValueError, TypeError) as exc:
        raise FleetPlanInvalid("Agent record must be one JSON object") from exc
    if not isinstance(data, dict):
        raise FleetPlanInvalid("Agent record must be one JSON object")
    return data


def review_scope(handoff: FrozenAgentStepHandoff) -> str:
    return stable_id(
        "agent-review-scope-v1",
        {
            "repository": handoff.source.repository_reference,
            "members": [item.path for item in handoff.source.repository.members],
        },
    )


class ReviewEvidence(ImmutableModel):
    path: str = Field(min_length=1, max_length=240)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    line: int = Field(strict=True, ge=1)


class ReviewFinding(ImmutableModel):
    finding_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    explanation: str = Field(min_length=1, max_length=4000)
    evidence: tuple[ReviewEvidence, ...] = Field(min_length=1, max_length=16)
    # Optional binding to an original requirement; unbound findings
    # remain valid but cannot establish requirement coverage.
    requirement_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.:-]{1,80}$",
        exclude_if=lambda value: value is None,
    )


def finding_stable_id(finding: ReviewFinding) -> str:
    """Candidate-independent identity: the same defect in a new
    candidate keeps its identity so persistence is recognizable."""
    return stable_id(
        "finding-v1",
        {
            "finding_id": finding.finding_id,
            "evidence": sorted((item.path, item.line) for item in finding.evidence),
        },
    )


class AgentReviewRecord(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, serialize_by_alias=True)
    schema_id: Literal["oh-goon.agent-review/v1"] = Field(
        default="oh-goon.agent-review/v1", alias="schema"
    )
    reviewer: str = Field(min_length=1, max_length=240)
    candidate_identity: str
    scope_identity: str
    skill_identity: str
    verdict: Literal["FINDING", "CLEAN", "LEAVE_ALONE", "INSUFFICIENT_EVIDENCE"]
    summary: str = Field(min_length=1, max_length=4000)
    reviewed_paths: tuple[str, ...] = Field(max_length=4096)
    findings: tuple[ReviewFinding, ...] = Field(default=(), max_length=64)
    goal_proposal: AgentGoalProposal | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_verdict(self) -> AgentReviewRecord:
        if (self.verdict == "FINDING") != bool(self.findings):
            raise ValueError("FINDING requires evidence; other verdicts cannot contain findings")
        ids = [finding.finding_id for finding in self.findings]
        if len(ids) != len(set(ids)):
            raise ValueError("finding IDs must be unique within a reviewer occurrence")
        return self

    def verify(self, handoff: FrozenAgentStepHandoff, occurrence: str) -> None:
        if (
            self.reviewer != occurrence
            or self.skill_identity != handoff.source.skill.content_identity
        ):
            raise FleetPlanInvalid(
                "review claim does not match its candidate, scope, Skill and occurrence"
            )
        self.verify_source(handoff)

    def verify_source(self, handoff: FrozenAgentStepHandoff) -> None:
        """Recheck source-bound claims without replacing the original review Skill."""
        handoff.verify()
        if (
            self.candidate_identity != handoff.source.repository.content_identity
            or self.scope_identity != review_scope(handoff)
        ):
            raise FleetPlanInvalid("review claim does not match its candidate and scope")
        members = {"repo/" + member.path: member for member in handoff.source.repository.members}
        if len(set(self.reviewed_paths)) != len(self.reviewed_paths) or not set(
            self.reviewed_paths
        ).issubset(members):
            raise FleetPlanInvalid("review coverage contains duplicate or out-of-scope members")
        if self.verdict in ("CLEAN", "FINDING") and set(self.reviewed_paths) != set(members):
            raise FleetPlanInvalid("completed review must account for every captured scope member")
        for finding in self.findings:
            for evidence in finding.evidence:
                member = members.get(evidence.path)
                if member is None or member.sha256 != evidence.sha256:
                    raise FleetPlanInvalid("review evidence is outside the captured candidate")
                if evidence.line > max(1, len(member.data.splitlines())):
                    raise FleetPlanInvalid("review evidence line is outside the captured member")


def _review_from_wire(data: object, handoff: FrozenAgentStepHandoff) -> AgentReviewRecord:
    if not isinstance(data, dict) or data.get("schema") != "oh-goon.agent-review/v1":
        raise FleetPlanInvalid("Agent review must declare its record schema")
    coverage = data.get("reviewed_paths")
    if isinstance(coverage, dict):
        if (
            set(coverage) != {"complete_scope"}
            or coverage["complete_scope"] != review_scope(handoff)
            or data.get("scope_identity") != coverage["complete_scope"]
            or data.get("verdict") not in ("CLEAN", "FINDING")
        ):
            raise FleetPlanInvalid("compact review coverage must declare the exact complete scope")
        data = {
            **data,
            "reviewed_paths": [
                "repo/" + member.path for member in handoff.source.repository.members
            ],
        }
    try:
        return AgentReviewRecord.model_validate(data)
    except ValidationError as exc:
        raise FleetPlanInvalid("Agent review has an invalid typed record") from exc


def accept_review(text: str, handoff: FrozenAgentStepHandoff, occurrence: str) -> AgentReviewRecord:
    result = _review_from_wire(decode_agent_record(text), handoff)
    result.verify(handoff, occurrence)
    return result


def review_wire_record(
    record: AgentReviewRecord, handoff: FrozenAgentStepHandoff, occurrence: str
) -> dict[str, Any]:
    """Compact only a verified complete claim; retained observations stay canonical."""
    record.verify(handoff, occurrence)
    data = record.model_dump(mode="json")
    if record.verdict in ("CLEAN", "FINDING"):
        data["reviewed_paths"] = {"complete_scope": record.scope_identity}
    return data


def review_output_schema(
    handoff: FrozenAgentStepHandoff, occurrence: str, *, planner: bool = False
) -> dict[str, Any]:
    """Constrain native generation to the existing explicit or compact review wire."""
    schema = AgentReviewRecord.model_json_schema(by_alias=True)
    properties = schema["properties"]
    if planner:
        properties["goal_proposal"] = {"$ref": "#/$defs/AgentGoalProposal"}
        proposal = schema["$defs"]["AgentGoalProposal"]
        proposal["required"] = list(proposal["properties"])
        proposal["properties"]["question"].pop("default", None)
    else:
        properties.pop("goal_proposal")
        schema["$defs"].pop("AgentGoalProposal")
    scope = review_scope(handoff)
    for field, value in {
        "reviewer": occurrence,
        "candidate_identity": handoff.source.repository.content_identity,
        "scope_identity": scope,
        "skill_identity": handoff.source.skill.content_identity,
    }.items():
        properties[field]["enum"] = [value]
    properties["reviewed_paths"] = {
        "anyOf": [
            properties["reviewed_paths"],
            {
                "type": "object",
                "properties": {"complete_scope": {"type": "string", "enum": [scope]}},
                "required": ["complete_scope"],
                "additionalProperties": False,
            },
        ]
    }
    schema["required"] = list(properties)
    return schema


def review_from_context(data: dict[str, Any], handoff: FrozenAgentStepHandoff) -> AgentReviewRecord:
    """Read previously admitted context against this phase's exact frozen repository.

    The original review owner retains occurrence and Skill admission. A later
    phase has its own Skill, which must not replace that review's provenance.
    """
    result = _review_from_wire(data, handoff)
    result.verify_source(handoff)
    return result


class FindingDisposition(ImmutableModel):
    reviewer: str
    finding_id: str
    decision: Literal["repair", "leave_alone"]
    rationale: str = Field(min_length=1, max_length=4000)


class FindingReference(ImmutableModel):
    reviewer: str
    finding_id: str


class RepairQueueEntry(ImmutableModel):
    queue_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    findings: tuple[FindingReference, ...] = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=4000)
    regression_expectation: str = Field(min_length=1, max_length=4000)


class AgentAdjudicationRecord(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, serialize_by_alias=True)
    schema_id: Literal["oh-goon.agent-adjudication/v1"] = Field(
        default="oh-goon.agent-adjudication/v1", alias="schema"
    )
    candidate_identity: str
    scope_identity: str
    dispositions: tuple[FindingDisposition, ...] = Field(min_length=1, max_length=128)
    queue: tuple[RepairQueueEntry, ...] = Field(max_length=128)

    def verify(self, reviews: tuple[AgentReviewRecord, ...]) -> None:
        expected = {(r.reviewer, f.finding_id) for r in reviews for f in r.findings}
        actual = [(d.reviewer, d.finding_id) for d in self.dispositions]
        if len(actual) != len(set(actual)) or set(actual) != expected:
            raise FleetPlanInvalid("adjudication must account for every finding exactly once")
        admitted = {(d.reviewer, d.finding_id) for d in self.dispositions if d.decision == "repair"}
        grouped = [(ref.reviewer, ref.finding_id) for group in self.queue for ref in group.findings]
        if (
            len(grouped) != len(set(grouped))
            or set(grouped) != admitted
            or len({g.queue_id for g in self.queue}) != len(self.queue)
        ):
            raise FleetPlanInvalid("repair queue must partition admitted findings exactly once")
        if any(
            self.candidate_identity != r.candidate_identity
            or self.scope_identity != r.scope_identity
            for r in reviews
        ):
            raise FleetPlanInvalid("adjudication changed candidate or scope")


class FindingComparison(ImmutableModel):
    """Iteration-to-iteration finding movement by stable identity."""

    persistent: tuple[str, ...] = Field(default=(), max_length=256)
    resolved: tuple[str, ...] = Field(default=(), max_length=256)
    new: tuple[str, ...] = Field(default=(), max_length=256)


def compare_findings(
    previous: tuple[ReviewFinding, ...], current: tuple[ReviewFinding, ...]
) -> FindingComparison:
    """Compare two verification iterations by candidate-independent
    finding identity, never by reviewer wording or candidate."""
    before = {finding_stable_id(finding) for finding in previous}
    after = {finding_stable_id(finding) for finding in current}
    return FindingComparison(
        persistent=tuple(sorted(before & after)),
        resolved=tuple(sorted(before - after)),
        new=tuple(sorted(after - before)),
    )


def uncovered_requirements(
    requirement_ids: tuple[str, ...], reviews: tuple[AgentReviewRecord, ...]
) -> tuple[str, ...]:
    """Requirements not established by any review iteration.

    A CLEAN review (whose complete-scope claim `verify()` enforces)
    covers every requirement. A FINDING review covers only the
    requirements its findings are bound to; unbound findings and
    missing reviews leave requirements uncovered. Zero findings
    with incomplete coverage is not PASS.
    """
    if any(review.verdict == "CLEAN" for review in reviews):
        return ()
    bound = {
        finding.requirement_id
        for review in reviews
        for finding in review.findings
        if finding.requirement_id is not None
    }
    return tuple(sorted(set(requirement_ids) - bound))


def convergence_decision(
    comparison: FindingComparison,
    *,
    uncovered: tuple[str, ...],
    budget_exhausted: bool = False,
) -> Literal["accept", "continue", "block", "stop"]:
    """Decide iteration outcome from qualified evidence only.

    Uncovered requirements block acceptance; exhausted budget stops
    the campaign explicitly; persistent or new findings continue
    repair; only resolved findings with full coverage accept.
    """
    if uncovered:
        return "block"
    if budget_exhausted:
        return "stop"
    if comparison.persistent or comparison.new:
        return "continue"
    return "accept"


def repair_plan_from_adjudication(
    adjudication: AgentAdjudicationRecord,
    reviews: tuple[AgentReviewRecord, ...],
    *,
    plan_id: str,
    revision: int,
    owner: str,
    verification_checks: tuple[PlanTaskExecution, ...],
    supersedes: int | None = None,
) -> ImplementationPlan:
    """Build one bounded repair milestone per adjudicated queue entry.

    Only findings adjudicated `repair` become tasks; every task is
    bound to its original requirement. Findings without a
    requirement binding cannot authorize a repair milestone.
    """
    from oh_goon.core.models.implementation_plan import (
        ImplementationPlan,
        PlanPhase,
        PlanRequirement,
        PlanTask,
    )

    findings = {
        (review.reviewer, finding.finding_id): finding
        for review in reviews
        for finding in review.findings
    }
    requirements: dict[str, PlanRequirement] = {}
    phases: list[PlanPhase] = []
    for entry in adjudication.queue:
        tasks = []
        for reference in entry.findings:
            finding = findings.get((reference.reviewer, reference.finding_id))
            if finding is None or not finding.requirement_id:
                raise FleetPlanInvalid("repair queue references an unbound or unreviewed finding")
            requirements.setdefault(
                finding.requirement_id,
                PlanRequirement(
                    id=finding.requirement_id,
                    statement=f"Resolve finding {finding.finding_id}",
                    acceptance=finding.explanation,
                ),
            )
            tasks.append(
                PlanTask(
                    id=f"{entry.queue_id}-{reference.finding_id}",
                    title=f"Repair {reference.finding_id}",
                    requirement_ids=(finding.requirement_id,),
                    acceptance=entry.regression_expectation,
                )
            )
        phases.append(
            PlanPhase(
                id=entry.queue_id,
                title=f"Repair queue {entry.queue_id}",
                owner=owner,
                depends_on=(phases[-1].id,) if phases else (),
                tasks=tuple(tasks),
                timeout_seconds=3600.0,
                verification=entry.regression_expectation,
                verification_checks=tuple(verification_checks),
                scope=(entry.queue_id,),
                stop_conditions=("Stop if the finding reproduces after repair.",),
            )
        )
    if not phases:
        raise FleetPlanInvalid("adjudication admits no repair work")
    return ImplementationPlan(
        kind="repair",
        plan_id=plan_id,
        revision=revision,
        supersedes=supersedes,
        objective=f"Repair adjudicated findings for {adjudication.candidate_identity}",
        requirements=tuple(requirements.values()),
        phases=tuple(phases),
    )


def accept_adjudication(
    text: str, reviews: tuple[AgentReviewRecord, ...]
) -> AgentAdjudicationRecord:
    data = decode_agent_record(text)
    if data.get("schema") != "oh-goon.agent-adjudication/v1":
        raise FleetPlanInvalid("Agent adjudication must declare its record schema")
    try:
        result = AgentAdjudicationRecord.model_validate(data)
    except ValidationError as exc:
        raise FleetPlanInvalid("Agent adjudication has an invalid typed record") from exc
    result.verify(reviews)
    return result
