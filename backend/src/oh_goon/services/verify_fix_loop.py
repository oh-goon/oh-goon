"""Nested verify-fix loop decisions.

The outer loop is the improvement campaign (default two hours). The
inner loop is one verify attempt: run a command, check it passed,
and if not, let an agent fix it and rerun — bounded by a short
deadline (default six minutes). Oh-Goon owns both deadlines and
every re-admission; the native harness only executes one admitted
Step at a time. This module is pure decision logic; the CLI driver
performs admissions through the original ``oh-goon run`` path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

VerifyFixAction = Literal["pass", "retry_inner", "next_outer", "stop_incomplete"]


@dataclass(frozen=True)
class VerifyFixBudget:
    """Outer campaign deadline and inner verify deadline, in seconds."""

    outer_seconds: float = 7200.0
    inner_seconds: float = 360.0

    def __post_init__(self) -> None:
        if not (0 < self.inner_seconds <= self.outer_seconds):
            raise ValueError(
                "inner deadline must be positive and no larger than the outer deadline"
            )


def decide_verify_fix(
    *,
    verify_passed: bool,
    elapsed_inner: float,
    elapsed_outer: float,
    budget: VerifyFixBudget,
) -> VerifyFixAction:
    """Decide the next action from one inner verify attempt's outcome."""
    if verify_passed:
        return "pass"
    if elapsed_inner < budget.inner_seconds:
        return "retry_inner"
    if elapsed_outer < budget.outer_seconds:
        return "next_outer"
    return "stop_incomplete"
