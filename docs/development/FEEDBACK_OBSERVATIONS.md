# Indirect disclosure in repair feedback

A reviewer can choose different advice after reading a test result without
quoting that result. An exact text search misses this distinction. The
[paired feedback test](../../backend/tests/dependency_complete/test_feedback_observations.py)
compares the fields each recipient is allowed to see.

## Two executions

Start with the same synthetic failed regression, before campaign advancement.
Keep the Run, repository, candidate, scope, command, attempt and physical
execution identity fixed. Supply either `1 of 4 failed` or `3 of 4 failed`
as the one-line stdout of the command fixture. Both have exit code 1 and the
same byte count. The [publication owner](../../backend/src/oh_goon/integrations/_fleet_plan_step_retry.py)
builds the declared output. The fixture revalidates the Run detail and lets
the [campaign](../../backend/src/oh_goon/services/fleet_plan_repair.py)
decide whether the failure qualifies for another review.

The selected reviewer receives the retained text as untrusted data. A local
mock provider chooses `Inspect parser` for one failed case and `Inspect writer`
for three. The fixture checks the exact summary for each input after the
typed review passes the normal source and reviewer checks. The next
adjudicator receives both the original feedback and the accepted review
summary. The receiver puts that summary in a synthetic HTTP 429 error message
with a constant `rate_limit_exceeded` code. A positive check for the classified
rejection proves the client parsed the body. Ignoring the entire response
would fail this check.

## Release policy

The fixture declares the permitted differences before comparing the two
traces. Object keys and array indexes stay separate so a dotted field name
cannot match a nested permission. For this pair the fixture also requires
the permitted differences, so deleting a delivery cannot satisfy the check.
It reports the first affected observation in fixture order.

| Recipient or surface | Permitted differences |
| --- | --- |
| [Run feedback](../../backend/src/oh_goon/core/projections/run_feedback.py) | Declared retained text and its stream and output fingerprints |
| Reviewer prompt and selected provider request | Regression text and source and retained digests in the user context |
| Accepted review | The conditional summary only |
| Adjudicator prompt and selected provider request | The same regression fields plus the first reviewer's summary |
| HTTP headers, refusal, Step diagnostic, private JSONL record and live Game Tape stderr | None |
| [Failed Run Game Tape](../../backend/src/oh_goon/core/game_tape_step_projection.py) | Declared retained text, stream and output digests, and failure fingerprints |
| Synthetic review Game Tape | Plan identity and execution digest |

Each request must reach the configured mock endpoint exactly once with the
expected model and messages. The test compares decoded bodies including system
instructions and roles. It omits generated diagnostic IDs, emission times and
the fresh review timestamps. The JSONL event must match the emitted event's
ID, time and message. The live chunk must contain the same diagnostic.
[Fingerprints can reveal changes](../PRIVACY.md#durable-backend-state).
Permission to retain one in an evidence field grants no right to copy it to
another surface.

## Replay and controls

From `backend/` with the locked development dependencies, run

```sh
uv run --offline --frozen --no-sync pytest -x --tb=short \
  tests/dependency_complete/test_feedback_observations.py
```

The following controls were run in disposable copies. For each negative case,
vary only the indicated field with the count or derived summary. Leave the
release policy fixed. Restore the original case after each change.

| Control | First expected difference |
| --- | --- |
| Put a count-dependent category in the feedback diagnostic reason | Feedback |
| Vary the review system instruction before serialization | Review prompt |
| Copy the summary into an additional field in the received adjudication body | Adjudicator provider |
| Copy the summary into the single top-level key `messages.1.content.context.reviews.0.summary` | Adjudicator provider |
| Append the summary to the provider exception message | Provider refusal |
| Add the summary only when emitting the control event | Diagnostic |
| Set the decoded JSONL operation from the summary | Diagnostic log |
| Vary the live chunk's attempt number with the branch | Live Game Tape |
| Copy the count into the projected failed-Step total | Failed Run Game Tape |
| Copy the summary into the projected review Step reason | Review Game Tape |

All ten planted differences were detected at the expected boundary. The
original pair, a second pair with `2 of 4 failed` as the alternate input, and
a constant diagnostic suffix in both executions produced zero false alarms.
Swapping the summaries and replacing both with the same text each failed
at the review record. The restored baseline passed.

These are results for a small labeled fixture, including changes to captured
observations. They do not measure a static analyzer's precision or recall.
No static tool is recommended from these examples.

## Limits

The test uses synthetic execution evidence, a fixed repository evidence string
and an in-memory HTTP transport. It exercises the real campaign, prompt builder,
provider serializer, typed review validator and readback projections. It feeds
the sanitized refusal into the [Step diagnostic owner](../../backend/src/oh_goon/integrations/fleet_plan_step_output_observation.py)
to test JSONL and live delivery separately. It does not launch a provider
worker or contact a service. The review fixture has no worker stdout. Actual
worker output and its fingerprints can differ.

The result covers one selected recipient and one synthetic branch. Provider-held
history, mounted log storage, timing, raw wire encoding, other model outputs
and cross-Run artifact reuse require separate evidence.
