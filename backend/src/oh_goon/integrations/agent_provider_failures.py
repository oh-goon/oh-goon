"""Classify selected HTTP observations without retaining response or exception text."""

from __future__ import annotations

import errno
import json
from collections.abc import Mapping
from typing import NoReturn

from oh_goon.core.models.provider_failure import (
    ProviderFailureEvidence,
    ProviderRejectionCode,
    ProviderRequestStage,
)

MAX_REJECTION_BYTES = 8192


def rejection_body_limit(status: int, headers: Mapping[str, str], limit: int) -> int:
    """Only these statuses have a supported, bounded provider refusal envelope."""
    if status not in {429, 529} or headers.get("content-encoding", "identity").lower() not in {
        "",
        "identity",
    }:
        return 0
    limit = min(limit, MAX_REJECTION_BYTES)
    length = headers.get("content-length")
    if length is not None and (
        len(length) > 10
        or not length.isascii()
        or not length.isdecimal()
        or not 0 < int(length) <= limit
    ):
        return 0
    return limit


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous error response")
    return result


def _nonfinite(_: str) -> NoReturn:
    raise ValueError("Invalid error response")


def _selected_code(api: str, status: int | None) -> ProviderRejectionCode | None:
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
        failure.rejection_code == _selected_code(api, failure.http_status)
    )


def _rejection_code(status: int, body: bytes, api: str) -> ProviderRejectionCode | None:
    code = _selected_code(api, status)
    if code is None or not 0 < len(body) <= MAX_REJECTION_BYTES:
        return None
    try:
        envelope = json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_nonfinite
        )
    except (ValueError, RecursionError):
        return None
    if not isinstance(envelope, dict) or not isinstance(error := envelope.get("error"), dict):
        return None
    # Match the configured protocol, HTTP status and fixed machine field together.
    # Never consult error.message, a model reply, Retry-After or an exception string.
    if "message" in error and not isinstance(error["message"], str):
        return None
    if api in {"openai-responses", "openai-chat-completions"}:
        if (
            set(envelope) == {"error"}
            and set(error) <= {"code", "message", "param", "type"}
            and error.get("code") == code
            and error.get("type") in (None, "rate_limit_exceeded", "tokens", "requests")
            and (error.get("param") is None or isinstance(error["param"], str))
        ):
            return code
    elif api == "anthropic-messages" and (
        envelope.get("type") == "error"
        and set(envelope) <= {"type", "error", "request_id"}
        and set(error) <= {"type", "message"}
    ):
        if error.get("type") == code:
            return code
    return None


def _status(value: int | None) -> int | None:
    return value if type(value) is int and 100 <= value <= 599 else None


def upstream_failure(
    status: int, body: bytes, *, api: str, via_proxy: bool = False
) -> ProviderFailureEvidence:
    """A proxy response cannot establish the selected provider's disposition."""
    observed = _status(status)
    if via_proxy or observed is None:
        return ProviderFailureEvidence(
            origin="transport",
            kind="unknown",
            stage="response_headers",
            acceptance="unknown",
            http_status=observed,
        )
    code = _rejection_code(status, body, api)
    if code is not None:
        return ProviderFailureEvidence(
            origin="provider",
            kind="transient_refusal",
            stage="response_headers",
            acceptance="rejected",
            http_status=status,
            rejection_code=code,
        )
    return ProviderFailureEvidence(
        origin="provider",
        kind="authentication" if status == 401 else "policy" if status == 403 else "unknown",
        stage="response_headers",
        acceptance="unknown",
        http_status=status,
    )


def _connection_unavailable(error: BaseException) -> bool:
    # A TLS, proxy or generic connect failure is not positive outage evidence.
    cause = error.__cause__
    for _ in range(8):
        if cause is None:
            break
        if isinstance(cause, OSError) and cause.errno in {
            errno.ECONNREFUSED,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
        }:
            return True
        # A transport wrapper may carry its original OS error as its only
        # argument. An implicit exception context can be entirely unrelated.
        wrapped = cause.args[0] if len(cause.args) == 1 else None
        cause = cause.__cause__ or (wrapped if isinstance(wrapped, BaseException) else None)
    return False


def transport_failure(
    error: BaseException,
    *,
    stage: ProviderRequestStage,
    via_proxy: bool = False,
    http_status: int | None = None,
) -> ProviderFailureEvidence:
    """Retain ambiguity when the request may have left this process."""
    import httpx2

    status = _status(http_status)
    responding = stage in {"response_headers", "response_body"}
    if (
        not via_proxy
        and stage in {"before_send", "awaiting_response"}
        and status is None
        and isinstance(error, httpx2.ConnectError)
        and _connection_unavailable(error)
    ):
        return ProviderFailureEvidence(
            origin="transport",
            kind="pre_send_unavailable",
            stage="before_send",
            acceptance="not_sent",
        )
    timed_out = isinstance(error, (httpx2.TimeoutException, TimeoutError))
    if responding:
        return ProviderFailureEvidence(
            origin="transport",
            kind="timeout" if timed_out else "partial_stream",
            stage=stage,
            acceptance="response_started",
            http_status=status,
        )
    if stage == "before_send":
        return ProviderFailureEvidence(
            origin="client",
            kind="timeout" if timed_out else "unknown",
            stage="before_send",
            acceptance="not_sent",
        )
    lost = (
        stage == "awaiting_response"
        and status is None
        and isinstance(error, (httpx2.ReadError, httpx2.WriteError, httpx2.RemoteProtocolError))
    )
    return ProviderFailureEvidence(
        origin="transport",
        kind="timeout" if timed_out else "lost_acknowledgement" if lost else "unknown",
        stage=stage,
        acceptance="unknown",
        http_status=status,
    )
