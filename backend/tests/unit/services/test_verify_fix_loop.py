from __future__ import annotations

import pytest

from oh_goon.services.verify_fix_loop import VerifyFixBudget, decide_verify_fix


def test_pass_ends_immediately() -> None:
    assert (
        decide_verify_fix(
            verify_passed=True,
            elapsed_inner=10.0,
            elapsed_outer=10.0,
            budget=VerifyFixBudget(),
        )
        == "pass"
    )


def test_retry_inner_within_inner_deadline() -> None:
    assert (
        decide_verify_fix(
            verify_passed=False,
            elapsed_inner=100.0,
            elapsed_outer=100.0,
            budget=VerifyFixBudget(),
        )
        == "retry_inner"
    )


def test_next_outer_when_inner_expires_but_outer_remains() -> None:
    assert (
        decide_verify_fix(
            verify_passed=False,
            elapsed_inner=360.0,
            elapsed_outer=360.0,
            budget=VerifyFixBudget(),
        )
        == "next_outer"
    )


def test_stop_incomplete_when_both_deadlines_expire() -> None:
    assert (
        decide_verify_fix(
            verify_passed=False,
            elapsed_inner=7200.0,
            elapsed_outer=7200.0,
            budget=VerifyFixBudget(),
        )
        == "stop_incomplete"
    )


def test_budget_rejects_inner_larger_than_outer() -> None:
    with pytest.raises(ValueError, match="inner deadline"):
        VerifyFixBudget(outer_seconds=60.0, inner_seconds=360.0)


def test_defaults_are_two_hours_outer_and_six_minutes_inner() -> None:
    budget = VerifyFixBudget()
    assert budget.outer_seconds == 7200.0
    assert budget.inner_seconds == 360.0
