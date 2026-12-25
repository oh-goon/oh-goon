from __future__ import annotations

import pytest

from oh_goon.services.fleet_plan_repair import _feedback_visible


@pytest.mark.parametrize("phase", ["repair", "regression"])
def test_feedback_visible_to_repair_phases(phase: str) -> None:
    assert _feedback_visible(phase)


@pytest.mark.parametrize("phase", ["review", "adjudicate", "verification", None])
def test_feedback_hidden_from_blind_phases(phase: str | None) -> None:
    assert not _feedback_visible(phase)
