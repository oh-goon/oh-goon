from __future__ import annotations

import hashlib
import posixpath
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from oh_goon.core.agent_harness_contract import captured_task_readback
from oh_goon.core.agent_review_plan import PROVIDER_HARNESSES
from oh_goon.core.errors import FleetExtensionInvalid, FleetPlanInvalid
from oh_goon.core.fleet_plan_git import resolve_git_step
from oh_goon.core.fleet_plan_values import PipelineValueCompiler
from oh_goon.core.models.agent_providers import AgentConnection, ResolvedNativeAgent
from oh_goon.core.models.fleet_plan import (
    AgentPlanStep,
    AgentResultRole,
    CommandPlanStep,
    ExtensionPlanStep,
    GitPlanStep,
    PlanStep,
    PreCommitPlanStep,
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedExtensionStep,
    ResolvedNativeAgentWorkload,
    ResolvedPlanStep,
)
from oh_goon.core.models.fleet_plan_kubernetes_steps import (
    KubernetesRolloutVerifyPlanStep,
    KubernetesSetImagePlanStep,
)
from oh_goon.core.models.fleet_plan_observation_steps import (
    DependencyInventoryPlanStep,
    ResolvedDependencyInventoryStep,
)
from oh_goon.core.models.fleet_plan_oci_steps import OciBuildPlanStep, OciPublishPlanStep
from oh_goon.core.models.fleet_plan_oci_tag_steps import OciTagAssertPlanStep
from oh_goon.core.models.fleet_plan_values import ResolvedEnvironmentBinding
from oh_goon.core.path_authority import repository_relative_parts
from oh_goon.engine.project import read_pyproject
from oh_goon.services.fleet_plan_capability_compilation import compile_step_capabilities
from oh_goon.services.fleet_plan_kubernetes_resolution import (
    resolve_kubernetes_rollout_verify,
    resolve_kubernetes_set_image,
)
from oh_goon.services.fleet_plan_oci_publish_resolution import resolve_oci_publish
from oh_goon.services.fleet_plan_oci_resolution import resolve_oci_build
from oh_goon.services.fleet_plan_oci_tag_resolution import resolve_oci_tag_assert
from oh_goon.services.fleet_plan_precommit_resolution import resolve_pre_commit
from oh_goon.services.fleet_plan_resolution_context import FleetPlanResolutionContext

if TYPE_CHECKING:
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff


def bind_agent_selection(
    step: AgentPlanStep, native_agent: ResolvedNativeAgent | None
) -> AgentPlanStep:
    """Bind an authored role and its sole selected recipient before source capture."""
    if step.harness == "selected":
        if (
            step.role not in PROVIDER_HARNESSES
            or step.requested_effects.repository_access != "read_only"
        ):
            raise FleetPlanInvalid(
                "Selected campaign roles require read-only review, adjudication or proposal"
            )
        step = step.model_copy(
            update={
                "harness": "native" if native_agent is not None else PROVIDER_HARNESSES[step.role]
            }
        )
    if step.harness != "native" or native_agent is None:
        return step
    expected = native_agent.disclosure_recipients
    recipients = step.requested_effects.recipients
    if recipients == ("configured_model",):
        if not expected:
            raise FleetPlanInvalid(
                "Native configured_model requires its selected managed inference connection"
            )
        return step.model_copy(
            update={
                "requested_effects": step.requested_effects.model_copy(
                    update={"recipients": expected}
                )
            }
        )
    if recipients != expected:
        raise FleetPlanInvalid("native inference disclosure differs from the selected recipient")
    return step


def resolve_plan_step(
    context: FleetPlanResolutionContext,
    step: PlanStep,
    *,
    plan_base: Path,
    step_id: str,
    value_compiler: PipelineValueCompiler,
    agent_handoff: object | None = None,
) -> ResolvedPlanStep:
    if isinstance(step, OciBuildPlanStep):
        return resolve_oci_build(step, step_id=step_id)
    if isinstance(step, OciPublishPlanStep):
        return resolve_oci_publish(step, step_id=step_id, compiler=value_compiler)
    if isinstance(step, OciTagAssertPlanStep):
        return resolve_oci_tag_assert(step, step_id=step_id, compiler=value_compiler)
    if isinstance(step, KubernetesSetImagePlanStep):
        return resolve_kubernetes_set_image(step, step_id=step_id, compiler=value_compiler)
    if isinstance(step, KubernetesRolloutVerifyPlanStep):
        return resolve_kubernetes_rollout_verify(step, step_id=step_id, compiler=value_compiler)
    if isinstance(step, GitPlanStep):
        capabilities = compile_step_capabilities(step, value_compiler)
        environment = compiled_environment(step, value_compiler)
        compiled_step = step.model_copy(update={"capabilities": capabilities})
        git_step = resolve_git_step(compiled_step, step_id=step_id, environment=environment)
        assert git_step is not None
        return git_step
    if isinstance(step, AgentPlanStep):
        from oh_goon.core.models.agent_source import FrozenAgentStepHandoff

        handoff = agent_handoff if agent_handoff is not None else context.agent_handoff
        if not isinstance(handoff, FrozenAgentStepHandoff):
            raise FleetPlanInvalid("Agent Step requires its original frozen handoff")
        if agent_handoff is None and context.agent_owner_path != plan_base / "goon.yml":
            raise FleetPlanInvalid("Agent Step is not bound to original frozen source owner")
        require_agent_step_handoff(
            step,
            handoff,
            owner_source_sha256=context.source_graph.node(plan_base / "goon.yml").source_sha256,
        )
        connection = context.agent_connection if step.harness.startswith("provider-") else None
        if callable(connection):
            # ty retains callable model subclasses; preserve the declared factory result.
            connect = cast(Callable[[], AgentConnection], connection)  # type: ignore[redundant-cast]
            connection = connect()
        resolved = resolve_delivered_agent_step(
            handoff, connection=connection, native_agent=context.native_agent, role=step.role
        )
        if step.feedback is not None:
            from oh_goon.core.fleet_plan_output_refs import step_output_reference
            from oh_goon.core.models.fleet_plan_step_primitives import StepStatusCondition

            reference = step_output_reference(step.feedback)
            if (
                step.harness not in ("local-model-proposal",)
                or reference is None
                or not isinstance(step.when, StepStatusCondition)
                or step.when.step_id != reference[0]
                or step.when.statuses != ("FAILED",)
            ):
                raise FleetPlanInvalid(
                    "Agent feedback requires one exact failed prior Step output and a matching FAILED-only condition"
                )
        return ResolvedAgentStep.model_validate(
            {
                **resolved.model_dump(),
                "step_id": step_id,
                "source_step_id": handoff.step_id,
                "feedback_reference": step.feedback,
                "when": step.when,
            }
        )
    if isinstance(step, CommandPlanStep):
        project_source = None
        if context.source_graph.node(plan_base / "goon.yml").compiled.application is not None or (
            step.uv is not None and step.uv.source == "captured"
        ):
            project = context.source_graph.node(plan_base / "goon.yml").project
            if project is None:
                raise FleetPlanInvalid("Python Goon command requires captured package source")
            project_source = project.identity
        capabilities = compile_step_capabilities(step, value_compiler)
        if step.uv is not None:
            argv = list(step.argv)
            index = argv.index("--project")
            argv[index + 1] = posixpath.relpath(step.uv.project, step.working_directory)
            publications = {}
            for field in ("artifacts", "outputs"):
                declarations = []
                for declaration in getattr(step, field):
                    path = getattr(declaration, "path", None)
                    if path is not None:
                        repository_relative_parts(path, label=f"uv {field} path")
                        declaration = declaration.model_copy(
                            update={
                                "path": str(PurePosixPath(step.working_directory) / path),
                            }
                        )
                    declarations.append(declaration)
                publications[field] = tuple(declarations)
            step = step.model_copy(update={"argv": tuple(argv), **publications})
        return ResolvedCommandStep(
            **step.model_dump(exclude={"step_id", "capabilities"}),
            step_id=step_id,
            capabilities=capabilities,
            environment=compiled_environment(step, value_compiler),
            project_source=project_source,
        )
    if isinstance(step, DependencyInventoryPlanStep):
        capabilities = compile_step_capabilities(step, value_compiler)
        return ResolvedDependencyInventoryStep(
            **step.model_dump(exclude={"step_id", "capabilities"}),
            step_id=step_id,
            capabilities=capabilities,
            environment=compiled_environment(step, value_compiler),
        )
    if isinstance(step, PreCommitPlanStep):
        return resolve_pre_commit(
            context.tools,
            step,
            step_id=step_id,
            value_compiler=value_compiler,
        )
    if isinstance(step, ExtensionPlanStep):
        return resolve_extension_step(
            context,
            step,
            step_id=step_id,
            value_compiler=value_compiler,
        )
    raise FleetPlanInvalid(f"Unsupported Fleet plan step kind: {step.kind}")


def resolve_extension_step(
    context: FleetPlanResolutionContext,
    step: ExtensionPlanStep,
    *,
    step_id: str,
    value_compiler: PipelineValueCompiler,
) -> ResolvedExtensionStep:
    if context.catalog is None or context.extension_root is None:
        raise FleetExtensionInvalid(
            f"Step {step.step_id} references extension {step.extension!r} but no TOML catalog was supplied"
        )
    matches = [item for item in context.catalog.extensions if item.name == step.extension]
    if not matches:
        raise FleetExtensionInvalid(f"Unknown Fleet extension: {step.extension}")
    declaration = matches[0]
    if step.command not in declaration.commands:
        raise FleetExtensionInvalid(
            f"Extension {step.extension} does not allow command {step.command!r}"
        )
    if context.extensions is None:
        raise FleetExtensionInvalid("Fleet extension store is not configured")
    managed = context.extensions.resolve_cached(declaration, catalog_root=context.extension_root)
    context.extensions.check_environment(managed.extension_id)
    entrypoint = extension_entrypoint(managed.project_path, step.extension, step.command)
    return ResolvedExtensionStep(
        step_id=step_id,
        lifecycle=step.lifecycle,
        extension=step.extension,
        extension_id=managed.extension_id,
        source=managed.source,
        revision=managed.revision,
        project_name=managed.project_name,
        project_fingerprint=managed.project_fingerprint,
        pyproject_sha256=managed.pyproject_sha256,
        uv_lock_sha256=managed.uv_lock_sha256,
        command=step.command,
        entrypoint=entrypoint,
        args=step.args,
        timeout_seconds=step.timeout_seconds,
        working_directory=step.working_directory,
        imports=step.imports,
        workspace=step.workspace,
        capabilities=compile_step_capabilities(step, value_compiler),
        environment=compiled_environment(step, value_compiler),
        success_codes=step.success_codes,
        on_failure=step.on_failure,
        when=step.when,
        retry=step.retry,
        artifacts=step.artifacts,
        outputs=step.outputs,
    )


def compiled_environment(
    step: CommandPlanStep | GitPlanStep | DependencyInventoryPlanStep | ExtensionPlanStep,
    compiler: PipelineValueCompiler,
) -> tuple[ResolvedEnvironmentBinding, ...]:
    return compiler.compile_imports(env_names=step.imports.env)


def extension_entrypoint(project: Path, extension: str, command: str) -> str:
    payload = read_pyproject(project)
    project_table = payload.get("project")
    scripts = project_table.get("scripts") if isinstance(project_table, dict) else None
    entrypoint = scripts.get(command) if isinstance(scripts, dict) else None
    if not isinstance(entrypoint, str) or not entrypoint.strip():
        raise FleetExtensionInvalid(
            f"Managed extension {extension} no longer exposes a valid entry point for {command!r}"
        )
    return entrypoint


def require_agent_step_handoff(
    step: AgentPlanStep,
    handoff: "FrozenAgentStepHandoff",
    *,
    owner_source_sha256: str | None,
) -> None:
    """Verify the same authored Step binding at resolution and repair recapture."""
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff

    if (
        type(handoff) is not FrozenAgentStepHandoff
        or handoff.step_id != step.step_id
        or handoff.owner_source_sha256 != owner_source_sha256
    ):
        raise FleetPlanInvalid("Agent Step is not bound to original frozen source owner")
    handoff.verify()
    if (
        step.harness != handoff.harness
        or step.task != handoff.task
        or step.timeout_seconds != handoff.timeout_seconds
        or step.requested_effects != handoff.requested_effects
        or step.session != handoff.session
    ):
        raise FleetPlanInvalid("Agent Step meaning changed after source capture")


def resolve_delivered_agent_step(
    handoff: "FrozenAgentStepHandoff",
    *,
    connection: AgentConnection | None = None,
    native_agent: ResolvedNativeAgent | None = None,
    role: AgentResultRole = "report",
) -> ResolvedAgentStep:
    """Preserve the typed Agent Step across the original resolved-Step boundary.

    This validates and freezes a *non-authorizing* typed Step. Only the original
    Fleet admission path may select it for an attempt. No alternative execution,
    permission, network access, or model recipient is introduced.
    """
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff

    if type(handoff) is not FrozenAgentStepHandoff:
        raise FleetPlanInvalid("resolved Agent Step requires original frozen handoff")
    handoff.verify()
    requested = handoff.requested_effects
    if handoff.harness == "native":
        if not isinstance(native_agent, ResolvedNativeAgent):
            raise FleetPlanInvalid("native Agent requires an explicitly resolved native selection")
        if handoff.session is not None and native_agent.session != handoff.session:
            raise FleetPlanInvalid("Frozen Pi session differs from the resolved native selection")
        if (
            role not in {"report", "review", "adjudication", "proposal"}
            or requested.capabilities.egress.mode != "none"
            or requested.capabilities.nested_strict_execution
            or requested.capabilities.tools
            or requested.model is not None
        ):
            raise FleetPlanInvalid("native Agent has unsupported role, egress or model overrides")
        if role != "report" and requested.repository_access != "read_only":
            raise FleetPlanInvalid("native phase results require read-only proposal/review effects")
        if role != "report" and native_agent.interactive:
            raise FleetPlanInvalid("native phase results require headless structured output")
        if native_agent.profile.native_model is not None and role == "report":
            raise FleetPlanInvalid("Native catalog selection requires a read-only campaign role")
        if (
            native_agent.profile.codex_service is not None
            or native_agent.profile.native_model is not None
        ):
            from oh_goon.integrations.fleet_plan_native_steps import (
                require_native_agent_compatibility,
            )

            require_native_agent_compatibility(native_agent, role=role)
        if (
            requested.repository_access == "read_only"
            and native_agent.profile.backend == "local"
            and native_agent.profile.codex_service is None
        ):
            raise FleetPlanInvalid("native read-only effects require physical workspace isolation")
        expected_recipients = native_agent.disclosure_recipients
        if requested.recipients != expected_recipients:
            raise FleetPlanInvalid(
                "native inference disclosure differs from the selected recipient"
            )
        return ResolvedAgentStep(
            step_id=handoff.step_id,
            success_codes=(0,),
            timeout_seconds=handoff.timeout_seconds,
            delivery_sha256=hashlib.sha256(handoff.encode_prework_delivery()).hexdigest(),
            handoff_identity=handoff.handoff_identity,
            source_step_id=handoff.step_id,
            **captured_task_readback(handoff.task),
            workload=ResolvedNativeAgentWorkload(role=role, native_agent=native_agent),
        )
    if (
        (
            handoff.harness not in PROVIDER_HARNESSES.values()
            and handoff.harness
            not in (
                "local-search",
                "local-model-search",
                "local-model-review",
                "local-model-tools",
                "local-model-files",
                "local-model-skill-resources",
                "local-model-proposal",
            )
        )
        or requested.repository_access != "read_only"
        or requested.capabilities.egress.mode != "none"
        or requested.capabilities.tools
        or requested.capabilities.nested_strict_execution
    ):
        raise FleetPlanInvalid("resolved Agent requires an explicitly bounded read-only harness")
    if handoff.harness == "local-search":
        if (
            requested.recipients
            or requested.model is not None
            or not handoff.task.startswith("search:")
        ):
            raise FleetPlanInvalid("resolved offline Agent requires fixed search and no recipient")
        term = handoff.task[7:].strip()
        if not term or len(term) > 200 or any(ord(ch) < 32 for ch in term):
            raise FleetPlanInvalid("resolved Agent search query must be bounded printable text")
    elif handoff.harness.startswith("provider-"):
        if (
            not isinstance(connection, AgentConnection)
            or requested.recipients not in ((connection.provider_name,), ("configured_model",))
            or requested.model not in (None, connection.profile)
        ):
            raise FleetPlanInvalid(
                "provider Agent requires its explicitly selected recipient and profile"
            )
    else:
        if (
            requested.recipients != ("ollama_local",)
            or requested.model is None
            or not handoff.task.strip()
        ):
            raise FleetPlanInvalid("model Agent requires selected local Ollama recipient and model")
    workload: dict[str, object] = {"harness": handoff.harness}
    if handoff.harness.startswith("provider-"):
        workload.update(connection=connection, model=requested.model)
    elif handoff.harness != "local-search":
        workload["model"] = requested.model
    return ResolvedAgentStep.model_validate(
        {
            "step_id": handoff.step_id,
            "success_codes": (0,),
            "timeout_seconds": handoff.timeout_seconds,
            "delivery_sha256": hashlib.sha256(handoff.encode_prework_delivery()).hexdigest(),
            "handoff_identity": handoff.handoff_identity,
            "source_step_id": handoff.step_id,
            **captured_task_readback(handoff.task),
            "workload": workload,
        }
    )
