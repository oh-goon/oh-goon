"""Only complete selected-protocol evidence may carry a temporary refusal."""

import errno

import httpx2
import pytest
from pydantic import ValidationError

from oh_goon.core.models.provider_failure import ProviderFailureEvidence
from oh_goon.integrations.agent_provider_failures import (
    MAX_REJECTION_BYTES,
    transport_failure,
    upstream_failure,
)

_RATE_LIMIT = b'{"error":{"code":"rate_limit_exceeded","message":"private"}}'


@pytest.mark.parametrize(
    "status,api,payload",
    [
        (429, "openai-responses", b""),
        (429, "openai-responses", b'{"error":{"message":"rate_limit_exceeded"}}'),
        (429, "openai-responses", b'{"error":{"code":"insufficient_quota"}}'),
        (
            429,
            "openai-responses",
            b'{"error":{"code":"rate_limit_exceeded","type":"insufficient_quota"}}',
        ),
        (429, "openai-responses", b'{"error":{"code":"other","code":"rate_limit_exceeded"}}'),
        (429, "openai-responses", b'{"error":{"code":"rate_limit_exceeded","message":NaN}}'),
        (429, "openai-responses", b'{"error":{"code":"rate_limit_exceeded"},"output":[]}'),
        (429, "openai-responses", _RATE_LIMIT + b" " * MAX_REJECTION_BYTES),
        (429, "openai-responses", _RATE_LIMIT + b"\xff"),
        (429, "anthropic-messages", _RATE_LIMIT),
        (529, "anthropic-messages", b'{"type":"error","error":{"type":"rate_limit_error"}}'),
        (429, "ollama", _RATE_LIMIT),
        (503, "openai-chat-completions", _RATE_LIMIT),
    ],
)
def test_incomplete_or_conflicting_refusal_stays_unknown(
    status: int, api: str, payload: bytes
) -> None:
    observed = upstream_failure(status, payload, api=api)
    assert observed.kind == observed.acceptance == "unknown"
    assert observed.rejection_code is None and observed.http_status == status
    assert "private" not in observed.model_dump_json()


def test_only_machine_code_survives_selected_provider_response() -> None:
    refusal = upstream_failure(
        429,
        b'{"type":"error","error":{"type":"rate_limit_error","message":"private"}}',
        api="anthropic-messages",
    )
    assert refusal.rejection_code == "rate_limit_error"
    assert refusal.acceptance == "rejected" and refusal.kind == "transient_refusal"
    assert "private" not in refusal.model_dump_json()
    forwarded = upstream_failure(429, _RATE_LIMIT, api="openai-responses", via_proxy=True)
    assert forwarded.kind == forwarded.acceptance == "unknown"
    assert forwarded.origin == "transport" and forwarded.rejection_code is None


@pytest.mark.parametrize(
    "changed",
    [
        {"origin": "broker"},
        {"rejection_code": None},
        {"http_status": 503},
        {"multiple_requests": True},
        {"kind": "unknown", "rejection_code": None},
        {"stage": "response_body"},
        {"acceptance": "response_started"},
        {"provider_message": "arbitrary private text"},
    ],
)
def test_contradictory_or_extended_receipt_is_not_valid_observation(
    changed: dict[str, object],
) -> None:
    exact = upstream_failure(429, _RATE_LIMIT, api="openai-responses")
    assert exact.kind == "transient_refusal"
    with pytest.raises(ValidationError):
        ProviderFailureEvidence.model_validate({**exact.model_dump(), **changed})


def test_proxy_and_late_errors_never_inherit_a_connection_refusal() -> None:
    error = httpx2.ConnectError("untrusted diagnostic")
    error.__cause__ = ConnectionRefusedError(errno.ECONNREFUSED, "private endpoint")
    proxy = transport_failure(error, stage="awaiting_response", via_proxy=True)
    assert proxy.acceptance == "unknown"
    late = transport_failure(error, stage="response_body", http_status=200)
    assert late.kind == "partial_stream" and late.acceptance == "response_started"
    error.__cause__ = None
    misleading = transport_failure(error, stage="awaiting_response")
    assert misleading.acceptance == misleading.kind == "unknown"
    assert "untrusted diagnostic" not in misleading.model_dump_json()
    unrelated = OSError("TLS setup failed")
    unrelated.__context__ = ConnectionRefusedError(errno.ECONNREFUSED, "different request")
    error.__cause__ = unrelated
    assert transport_failure(error, stage="awaiting_response").kind == "unknown"
    error.__cause__ = OSError(ConnectionRefusedError(errno.ECONNREFUSED, "endpoint"))
    assert transport_failure(error, stage="awaiting_response").kind == "pre_send_unavailable"
