from __future__ import annotations

import pytest

from oh_goon.core.models.fleet_plan import ResolvedCommandStep, ResolvedPlanStep
from oh_goon.core.models.fleet_plan_requirements import UvProjectRequirement
from oh_goon.integrations.fleet_plan_compilation import parse_goon_template, qualified_step_id
from oh_goon.services.fleet_plan_composition_scope import (
    finalize_composition_scope,
    render_pipeline_step,
    validated_value_compiler,
)


@pytest.mark.parametrize("extra", ("report", "stats"))
def test_composition_scope_declares_one_repository_requirement_for_the_bound_extra(
    extra: str,
) -> None:
    compiled = parse_goon_template(
        """inputs:
  variant: {type: choice, choices: [report, stats]}
uv:
  project: backend
  lock_mode: locked
  group: dev
  extras: [images, '${{ inputs.variant }}']
steps:
  - id: collect
    run: uv run python collect.py
  - id: summarize
    run: uv run python summarize.py
"""
    )
    prefix = "checks"
    compiler = validated_value_compiler(
        compiled=compiled, input_values={"variant": extra}, prefix=prefix
    )
    resolved: list[ResolvedPlanStep] = []
    for step in compiled.steps:
        bound = render_pipeline_step(step, compiler)
        resolved.append(
            ResolvedCommandStep.model_validate(
                {**bound.model_dump(), "step_id": qualified_step_id(prefix, bound.step_id)}
            )
        )

    scope = finalize_composition_scope(compiled, prefix=prefix, goon_aliases={}, resolved=resolved)

    assert (
        scope.requirements
        == scope.declared_requirements
        == (
            UvProjectRequirement(
                project="backend", lock_mode="locked", group="dev", extras=("images", extra)
            ),
        )
    )
