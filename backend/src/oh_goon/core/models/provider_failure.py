"""Sanitized observations from the selected inference path, never retry authority."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from oh_goon.core.models.base import ImmutableModel

ProviderRequestStage = Literal[
    "before_send", "awaiting_response", "response_headers", "response_body", "unknown"
]
ProviderRejectionCode = Literal["rate_limit_exceeded", "rate_limit_error", "overloaded_error"]


class ProviderFailureEvidence(ImmutableModel):
    """One bounded transport observation attached to its physical Agent attempt.

    Request disposition is separate from Step settlement and repository effects.
    A native tool report does not establish that an effect completed. Missing
    native reports do not establish the absence of effects.
    """

    origin: Literal["broker", "client", "transport", "provider"]
    kind: Literal[
        "transient_refusal",
        "authentication",
        "policy",
        "pre_send_unavailable",
        "timeout",
        "lost_acknowledgement",
        "partial_stream",
        "cancelled",
        "invalid_response",
        "unknown",
    ]
    stage: ProviderRequestStage
    acceptance: Literal["not_sent", "rejected", "response_started", "unknown"]
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    rejection_code: ProviderRejectionCode | None = None
    multiple_requests: bool = Field(default=False, strict=True)
    tool_effects: Literal["unknown", "reported", "not_applicable"] = "unknown"

    @model_validator(mode="after")
    def validate_disposition(self) -> Self:
        if self.kind == "transient_refusal":
            expected = 529 if self.rejection_code == "overloaded_error" else 429
            if (
                self.origin != "provider"
                or self.rejection_code is None
                or self.http_status != expected
                or self.stage != "response_headers"
                or self.acceptance != "rejected"
                or self.multiple_requests
            ):
                raise ValueError("Temporary rejection requires one matching provider error")
        elif self.rejection_code is not None:
            raise ValueError("Rejection code requires a confirmed temporary refusal")
        if self.kind == "pre_send_unavailable" and (
            self.origin != "transport"
            or self.acceptance != "not_sent"
            or self.stage != "before_send"
            or self.multiple_requests
            or self.http_status is not None
        ):
            raise ValueError("Pre-send outage requires one unsubmitted transport request")
        if self.multiple_requests and (
            self.origin != "broker"
            or self.acceptance != "unknown"
            or self.stage != "unknown"
            or self.http_status is not None
            or self.kind not in {"unknown", "cancelled"}
        ):
            raise ValueError("Multiple requests cannot establish a single provider disposition")
        if self.origin == "provider" and (
            self.http_status is None or self.stage != "response_headers"
        ):
            raise ValueError("Provider evidence requires an observed response status")
        if self.acceptance == "not_sent" and self.stage != "before_send":
            raise ValueError("Cannot prove non-submission after dispatch")
        if self.acceptance == "rejected" and self.kind != "transient_refusal":
            raise ValueError("Rejection requires a supported provider error code")
        if self.acceptance == "response_started" and self.stage not in {
            "response_headers",
            "response_body",
        }:
            raise ValueError("Response evidence requires a response stage")
        if self.kind == "partial_stream" and self.acceptance != "response_started":
            raise ValueError("Partial stream requires positive response evidence")
        if self.kind == "lost_acknowledgement" and (
            self.acceptance != "unknown"
            or self.stage != "awaiting_response"
            or self.origin != "transport"
            or self.http_status is not None
        ):
            raise ValueError("Lost acknowledgement leaves submission uncertain")
        return self


def selected_rejection_code(api: str, status: int | None) -> ProviderRejectionCode | None:
    if api in {"openai-responses", "openai-chat-completions"} and status == 429:
        return "rate_limit_exceeded"
    if api == "anthropic-messages":
        if status == 429:
            return "rate_limit_error"
        if status == 529:
            return "overloaded_error"
    return None


def matches_provider_selection(
    failure: ProviderFailureEvidence, *, api: str, via_proxy: bool
) -> bool:
    """Verify that the private receipt is possible under the frozen transport."""
    if via_proxy and (failure.origin == "provider" or failure.kind == "pre_send_unavailable"):
        return False
    return failure.rejection_code is None or (
        failure.rejection_code == selected_rejection_code(api, failure.http_status)
    )
