# Documentation

Start with the current operator and developer guides. The linked owners define behavior and supported commands; this page is a navigation map.

## Operator guides

1. [Quickstart](QUICKSTART.md), [GUI guide](GETTING_STARTED.md), and [Troubleshooting](TROUBLESHOOTING.md) — initialize, run, and investigate a source checkout.
2. [CI/CD contract](CI_CD_CONTRACT.md) and [Automation model](AUTOMATION_MODEL.md) — repository runs, Shared Runs, and Schedules.
3. [Observability](OBSERVABILITY.md) and [Game Tape](development/GAME_TAPE.md) — inspect recorded Run outcomes, logs, and outputs.
4. [Safety](SAFETY.md), [Policy](POLICY.md), and [Privacy](PRIVACY.md) — operator boundaries and local data handling.
5. [Agent Skills](AGENT_SKILLS.md) — captured Skills, bounded local model work, failed-test feedback, and caller-authorized repair/retest loops.
6. [Agent provider setup](AGENT_PROVIDERS.md#which-setup-do-i-need) — choose a native sign-in, a managed connection or a direct text request.
7. [Disk pressure and retained Run data](TROUBLESHOOTING.md#disk-pressure-and-retained-run-data) — check usage and understand cleanup refusals.

## Developer guides

1. [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md) — public entry points for changes and private vulnerability reporting; they route to the existing owners rather than replacing them.
2. [Development](DEVELOPMENT.md), [AGENTS.md](../AGENTS.md), [Architecture](ARCHITECTURE.md), and [SSOT](development/SSOT.md) — contribution workflow and ownership. Use the [backend](../backend/README.md), [frontend](../frontend/README.md), and [repository tooling](../scripts/README.md) maps to find an implementation.
3. [Execution first](architecture/ADR_EXECUTION_FIRST_PROPORTIONAL_SECURITY.md) and [replaceable implementations](architecture/ADR_CANONICAL_OWNER_REPLACEABLE_IMPLEMENTATIONS.md) — product direction and canonical responsibility boundaries.
4. [Fail-before-work](development/FAIL_BEFORE_WORK.md) and [Native tool authority](development/NATIVE_TOOL_AUTHORITY.md) — resolve and validate once, then consume the original native tool contract.
5. [QA baseline](development/REAL_LIFECYCLE_QA.md#before-implementing-a-backlog-item), [Test quality](development/TEST_QUALITY.md), [Local test performance](development/LOCAL_TEST_PERFORMANCE.md) and [Generated files](development/GENERATED_FILES.md) — distinguish implemented behavior from remaining qualification, choose focused proof using measured test costs, and follow the backend-to-frontend contract generation path.
6. [Run configuration and inspection](development/TEMPLATE_INPUT_INSPECTION.md), [Template developer journey](../templates/README.md), and [Template input resolution](development/TEMPLATE_INPUT_RESOLUTION_TRANSPORT.md) — select one `run.yml`, inspect it, then validate, lock and run the existing Plan/Goon graph.
7. [Code tour](development/CODE_TOUR.md#trace-one-browser-run) and [glossary](development/GLOSSARY.md) — follow a browser Run from admission to Game Tape.

## Execution contracts

Use topic guides for current behavior. Specialized deployment and high-security contracts apply when selected; they are not additional startup steps for ordinary Linux/WSL work.

- [Private code intelligence showcase requirements](development/PRIVATE_CODE_INTELLIGENCE_SHOWCASE_REQUIREMENTS.md) — developer handoff for a local Hashmarks/Git discovery journey, reviewed Backstage catalog export, and privacy-qualified OH-Goon Game Tape demonstration; links the synthetic PR #170 baseline without claiming it is a shipped feature.

- [Mandatory Hashmarks SSOT requirements](development/OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md) and [canonical execution-lifecycle requirements](development/OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md) are the separate normative requirement owners. The first owns repository meaning and its public integration API; the second owns the target claimed Run-worker custody lifecycle. Their source crosswalk and bundled-issue traceability preserve the full imported requirements. Target requirements do not establish implemented or qualified behavior.
- [Formal verification and boundary qualification](development/FORMAL_VERIFICATION_HANDOFF.md) covers the [threat model](development/FORMAL_VERIFICATION_HANDOFF.md#wp01-threat-model-and-scope) and [requirements crosswalk](development/FORMAL_VERIFICATION_HANDOFF.md#wp02-requirements-and-evidence). Find the owner, positive evidence, negative control and limits for each invariant.
- [Worker custody trace comparison](development/WORKER_CUSTODY_TRACES.md) — independent Lean predictions, native SQLite replay and first-difference diagnostics.
- [Evidence-driven orchestration requirements](development/EVIDENCE_DRIVEN_ORCHESTRATION_REQUIREMENTS.md) — proposed bounded improvements to producer-qualified admission, custody, exact work accounting, native execution and recovery under the existing owners; no Pierre integration or presentation work.
- [Parallel agent work requirements](development/PARALLEL_AGENT_WORK_REQUIREMENTS.md) — same-repository candidate Runs, live task notes, independent verification and verified candidate export.
- [Architecture](ARCHITECTURE.md) and [current architecture decisions](development/ARCHITECTURE_DECISIONS.md) — execution environments, admission, SQLite transactions, Journal and recovery ownership.
- [Native engine](development/ENGINE.md), [execution supervisor](development/EXECUTION_SUPERVISOR.md), and [launch ownership](development/LAUNCH_OWNERSHIP.md) — command execution, cancellation and local process lifetime.
- [Tool authority](development/FROZEN_TOOL_AUTHORITY.md) and [Enforcer receipts](development/ENFORCER_RECEIPTS.md) — selected tool permissions and comparison of recorded execution facts.
- [Hashmarks execution handoff](development/HASHMARKS_EXECUTION_LAYER.md) — admitted repository evidence, exact verification membership and Oh-Goon execution results.
- [Agent runtime ownership](development/AGENT_RUNTIME_OWNERS.md) — live model/Agent call paths, outer workflow ownership, current evidence limits and the contract questions for replaceable coding agents.
- [Harness compatibility](development/AGENT_HARNESS_COMPATIBILITY.md) — native adaptation removal conditions and conformance evidence for each harness and integration mode.
- [Blind verification threat model](development/BLIND_VERIFICATION_THREAT_MODEL.md) — exposure paths, current enforcement, and unenforced Git history/object paths for blind verification.
- [Complete Python Goon projects](architecture/ADR_PYTHON_GOON_PROJECTS.md) — package-owned projects and independently selected application sources, native environments, captured delivery and pinned Git acquisition.
- [Repository-free application subjects](architecture/ADR_REPOSITORY_FREE_APPLICATION_SUBJECTS.md) — Run ownership of one captured application. See [application authoring](development/GOON_AUTHORING.md#running-without-a-registered-repository) for the manual CLI selection.

Retained ADRs explain architectural choices and their original evidence limits. Checkpoint status and historical test results in an ADR describe that source; they do not establish current qualification or select the next development task.

The normative requirements define their own scopes; current architecture and owner
documents locate implemented behavior and proof. Contributor/operator guides and
examples follow those owners, and historical material provides context. A lower
guide cannot redefine an owner, and a target design cannot be advertised as a
current guarantee. See [documentation anti-drift](development/DOCUMENTATION_ANTI_DRIFT.md).

## Template and maintainer references

- [Artifact retention](development/TEMPLATE_ARTIFACT_RETENTION.md) and [network authority](development/TEMPLATE_NETWORK_AUTHORITY.md) — explicit output retention and egress contracts.
- [Self-hosting boundaries](development/TEMPLATE_SELF_HOSTING_BOUNDARIES.md) and [catalog determinism](development/TEMPLATE_CATALOG_DETERMINISM.md) — repository verification templates and exact template source identity.
- [Canonical workflow](development/CANONICAL_WORKFLOW.md), [APP test run](development/APP_TEST_RUN.md), and [Package run](development/PACKAGE_RUN.md) — supported commands for explicit certification and release work.
- [Durable continuation](development/DURABLE_CONTINUATION.md) — recovery and portable working-state handoff when that workflow is needed.
- [Chat session continuation](development/CHATGPT_ITERATION.md) — resume an ordinary contribution from current source, saved work and exact-source check evidence.

Hashmarks-derived navigation helps locate repository evidence; it does not define Oh-Goon operating commands, admission, execution, or release policy. See the [Hashmarks integration boundary](architecture/hashmarks-oh-goon-authority-boundary.md). Do not mirror `make help`; link the current command owners.
