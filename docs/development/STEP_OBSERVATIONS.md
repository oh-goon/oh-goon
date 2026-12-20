# What a sibling Step can observe

If only the right Step's protected input changes, the left Step should get
the same view in both executions. The right Step must still receive the
correct value in each. This is a scoped noninterference property for
[Step permissions](FORMAL_VERIFICATION_HANDOFF.md#step-permission-pilot).

## Observation and release policy

The [specification](../../backend/tests/fixtures/step_observations/StepObservations.lean)
fixes the rules, recipient identities, public clock and finite request schedule
before varying a single resource in an immutable input store. The execution
owner authenticates each Run, Step occurrence and role. Resource identifiers
are stable public labels. They cannot encode the protected value.

An observer sees the logical tick, intended recipient, resource label and
acceptance decision for each scheduled event. Only the addressed recipient
can also receive the whole protected value. Each transfer starts at the
declared source and requires both the original policy's recipient approval
and a permitted edge from the preceding Step. Every use rechecks the full
path against the [permission model](../../backend/tests/fixtures/step_permissions/StepPermissions.lean).
A previous receipt by itself authorizes no onward transfer.

The [Lean proof](../../backend/tests/fixtures/step_observations/StepObservationsProof.lean)
checks five obligations in `StepObservations.verified`.

- **Confidentiality.** When no event permits disclosure of the changed input
  to this observer, the complete observed traces are equal, including status.
- **Delivery integrity.** Every delivered message has the authorized recipient,
  exact resource identity and original source value.
- **Expiry and revocation.** If any participant loses access at a tick, the
  same route cannot deliver at that tick or later under the fixed policy.
- **History.** Extending a schedule preserves the earlier observations.
  For an observer who already received different values, compare only a
  subsequently withheld suffix. Earlier knowledge persists.
- **Progress.** An authorized recipient gets distinct inputs. An onward
  request addressed to a sibling with live input permissions is
  refused by the release policy. A separate example permits two explicitly
  authorized hops.

The clock is trusted and advances monotonically in a chronological execution.
Forwarding is a synchronous model of a fresh disclosure. The current native
selectors have no general forwarding service or per-resource expiry timer.

## Paired observations on Linux

The [prediction program](../../backend/tests/fixtures/step_observations/StepObservationsTrace.lean)
projects the direct imports into four [frozen rows](../../backend/tests/fixtures/step_observations/step_observations.csv).
The Lean replay checks the original Step proof before the observation proof.
It regenerates the predictions in isolation without access to the CSV or
Python observations. The ordinary [Step tests](../../backend/tests/unit/integrations/test_step_permissions.py)
compare the pinned predictions to both prepared environments. A difference
reports only presence and equality.

| Observer | Left input | Right input |
| --- | --- | --- |
| Left | Visible and unchanged | Absent in both |
| Right | Absent in both | Visible and changed |

The two runs use the same source, Plan, scripts, occurrence order and fixed
host overrides after capture. Only the original synthetic `STEP_RIGHT`
value varies. The opt-in Bubblewrap check executes both Steps in both runs.

- The parent compares the canonical command, working directory, environment
  prepared for launch and frozen tool identities. It also checks each child's
  exit status, exact bounded stdout and absence of stderr.
- Each child checks that the sibling input is absent and that the sibling's
  tools lack execute permission. It uses its own tool to read its input and
  returns only a digest line.

The only allowed differences on the right are the intended input and the
digest line checked against that exact synthetic value. The digest is private
to the test observer. Publishing a digest could reveal a change.

The test exercises the prepared local launch. It does not qualify signed
LACE intent or cgroup custody. [End-to-end strict execution](FORMAL_VERIFICATION_HANDOFF.md#wp01-threat-model-and-scope)
remains incomplete. The comparison excludes
wall-clock timing, host process and descriptor identities, secret-dependent
scheduling, other filesystem or cache contents, network traffic, model
outputs, prompts, other providers and out-of-band copying. The proof does
not establish end-to-end equivalence of the Python runtime or the OS.

The [repair feedback comparison](FEEDBACK_OBSERVATIONS.md) separately checks
how a conditional review summary reaches a later prompt and which differences
are permitted in diagnostics and Game Tape.

## Replay

From `backend/`, use the locked environment and the
[pinned Lean setup](FORMAL_VERIFICATION_HANDOFF.md#reproduce-the-pilot).
The ordinary comparison needs no Lean installation. The four real launches
require Linux Bubblewrap with FD binds and user namespaces. A skip leaves
the selected native profile unverified.

```sh
uv run --offline --frozen --no-sync pytest -m 'not certification' \
  tests/unit/integrations/test_step_permissions.py
OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest -m certification \
  tests/unit/integrations/test_step_permission_proof.py \
  tests/unit/integrations/test_step_permissions.py
```

For a negative control, compile disposable model and proof copies together
outside the checkout. Widening the delivery condition in `observe` from the
exact recipient to any Step in its Run breaks trace equality. Making only
the public acceptance bit depend on the input also breaks it. A digest
mismatch alone supplies no evidence for these semantic controls.

On the native side, adding an empty right input to the changed left
environment changes the second prediction from `hidden,same` to
`inconsistent,changed`. Varying an unrelated visible flag instead passes
the four import checks but fails the full left launch comparison.
