# Who can receive a derived artifact

A summary can reveal a property of its inputs without quoting them. The
[feedback comparison](FEEDBACK_OBSERVATIONS.md) checks one such choice.
The [artifact test](../../backend/tests/integration/services/test_derived_artifact_recipients.py)
follows a synthetic summary through the trusted-local file path. It uses
real registered repositories, captured applications, Run workers, Journal
readback, content storage and operator export.

## Decisions at each boundary

| Boundary | What the existing owner checks |
| --- | --- |
| [Collection](../../backend/src/oh_goon/integrations/fleet_plan_step_publication.py) | A declared file in an eligible settled attempt is retained under the producing repository. |
| [Availability and export](../../backend/src/oh_goon/services/fleet_run_control_plane.py) | The operator selects a recorded Run, repository, Step and path. The current reference and leased bytes are checked against the recorded evidence. The repository selector identifies the producer. |
| [Materialization](../../backend/src/oh_goon/integrations/fleet_content_store.py) | The destination scope must match the repository owning the live reference. Raw file SHA-256, canonical object identity and reference ID serve different purposes. |
| [Later application capture](DATAFLOW.md) | The operator deliberately includes the exported file in the next application. That application is captured and admitted for a new Run. |
| [Native handoff](../../backend/src/oh_goon/core/projections/run_handoff.py) | The selected original Run must be terminal and belong to that repository. In this example the handoff includes Step identity and omits the summary text, file reference and artifact digests. |

## Four Runs, two repositories

All four Runs use the same Step ID and declared output path. The test checks
that each live read returns the requested Run and its original target, then
compares the observation to the selected Journal revision, repository execution,
Step execution, application source and recorded file evidence. It checks
staging cleanup separately from byte availability.

| Run | Repository | Expected observation |
| --- | --- | --- |
| `producer` | Left | One failed check out of four produces `Inspect parser`. |
| `alternate` | Left | Three failed checks produce `Inspect writer`. The two summaries are the same size. Exporting each Run must return its own reference and exact bytes. |
| `unbound` | Right | No input was selected. The output is missing, even though the left repository has an available artifact at the same path. |
| `recipient` | Right | The operator exported the first summary into this application's inputs. Fresh capture changes its source identity. The recipient publishes its own reference to the same stored object. |

The controls distinguish a missing Run, a wrong producer selector and a
foreign repository's reference. Even after both repositories hold identical
bytes, the right repository can materialize only its own reference. Its
later output cannot be attributed to the earlier unbound Run. A file also
cannot stand in for a retained cache tree.

After release, the original Run still records a present artifact. Its
previous `AVAILABLE` observation remains historical. A fresh check reports
`UNAVAILABLE` with `REFERENCE_UNAVAILABLE`, and the old export fails without
publishing a file. The recipient can still export its own copy.

## Open policy decision

Repository ownership and a matching digest establish neither inherited
confidentiality nor permission to redistribute a summary. Export promotes
a user-controlled file. The next capture establishes a new source identity.
The current file and reference records do not carry a policy for downstream
recipients across that boundary.

Before claiming confidentiality across Runs, decide whether derived summaries
inherit restrictions from their inputs, who can approve a release, which
recipients it covers, and what provenance a later Run must verify. Releasing
a reference does not recall an exported file. This test grants no new rights.

## Replay and limits

From `backend/`, on Linux with Git, uv and the locked development dependencies,
run

```sh
uv run --offline --frozen --no-sync pytest -x --tb=short \
  tests/integration/services/test_derived_artifact_recipients.py
```

The test uses disposable local state and a synthetic Python application. It
checks an operator export and a handoff projection. It does not send files
to a model provider, qualify strict sandbox isolation, measure timing or
other shared-resource channels, or constrain independent host file access.
The [cache tests](../../backend/tests/unit/integrations/test_fleet_plan_cache_isolation.py)
and [provider selection tests](../../backend/tests/unit/services/test_fleet_plan_provider_failover.py)
cover their own contracts separately.
