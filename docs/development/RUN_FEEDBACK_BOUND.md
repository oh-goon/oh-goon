# Selecting a bounded Step prefix

[Run feedback](../OBSERVABILITY.md#bounded-agent-feedback) limits the complete
response to 65,536 bytes. The [projection](../../backend/src/oh_goon/core/projections/run_feedback.py)
measures the aliased JSON model with ASCII escaping, two-space indentation and
UTF-8 encoding. This fixed budget applies before rendering. The CLI and
API can serialize the same model more compactly, so the selected prefix
is maximal for the budget representation alone.

## Scope of the equivalence claim

The [reference](https://github.com/oh-goon/oh-goon/blob/107c35d6aeb977a8b64228dada4e2c410d559053/backend/src/oh_goon/core/projections/run_feedback.py#L457-L516)
drops one Step from the end of the prioritized sequence and measures again.
Both versions first try the complete body and, on overflow, omit verification
evidence and results as a unit when present. This preserves the counts,
identities and explicit omission qualification. The search starts only if
the resulting body is still too large and has at least one Step.

For a fixed body with `n` Steps, retaining `k < n` keeps the first `k` Steps,
adds `n - k` to the previous omission count and sets the response limit flag.
Each additional retained Step adds a complete JSON object, plus its layout.
The only shrinking field is the nonnegative decimal omission count. It loses
at most one digit per additional Step. The encoded sizes therefore increase
strictly with the retained count. This argument depends on the current DTO,
serializer and ordering. It does not apply across verification omission.

The search tries dropping 1, 2, 4, then 8 Steps, stopping before an empty
prefix or at the first fit. It uses `bisect_right` on untested lengths
between that lower bound and the shortest known overflow. Equality fits.
Zero means that no nonempty prefix fits. The outer loop still measures the
empty prefix, drops goals, sources, write roots and campaign in that order
if necessary, and rejects oversized fixed metadata. An initially fitting
body still requires one whole-response encoding.

The [Lean model](../../backend/tests/fixtures/run_feedback_prefix/RunFeedbackPrefix.lean)
represents every monotone nonempty-prefix decision by a cutoff in `0..n-1`.
The [proof](../../backend/tests/fixtures/run_feedback_prefix/RunFeedbackPrefixProof.lean)
checks all 136 pairs for `1 ≤ n ≤ 16`. Both algorithms return the same
cutoff. Exhausted recursion fuel returns an out-of-range value so it cannot
satisfy the theorem. The [replay](../../backend/tests/unit/core/test_run_feedback_prefix_proof.py)
checks the full ordered trace and applies the [trusted Lean checks](FORMAL_VERIFICATION_HANDOFF.md#checking-a-separate-custody-proof).
This theorem covers the bounded decision model. Python serialization,
privacy and native execution need separate evidence.

The [Python tests](../../backend/tests/unit/core/test_run_feedback.py) cut
a complete public body one row at a time and compare every byte with the
native projection at each matching budget. They include a failure promoted
ahead of successful Steps, existing omissions crossing from 9 to 10, escaped
identifiers, 65,535 / 65,536 / 65,537 bytes at the real limit, whole membership
omission, empty-prefix continuation and fixed-metadata rejection. Against
the frozen reference, separate disposable changes that dropped a verification
member, counted one extra byte or returned one fewer Step all changed the
expected output. The restored projection matched again.

## Measured cost

This local comparison used synthetic, already-built Run details, CPython
3.14.8, Pydantic 2.13.4 and Linux affinity to two logical CPUs. The table
reports median elapsed milliseconds per 40 calls to `project_run_feedback`
over eight paired trials. Encoding counts are for a single complete response,
excluding the separate per-verification size check.

| Workload | Whole encodings before → after | Before (ms) | After (ms) |
| --- | --- | ---: | ---: |
| Single Step | 1 → 1 | 21.83 | 21.01 |
| 16 Steps fit | 1 → 1 | 61.70 | 62.25 |
| Remove 1 Step | 2 → 2 | 75.31 | 76.14 |
| Remove 2 Steps | 3 → 3 | 86.19 | 87.58 |
| Remove 4 Steps | 5 → 5 | 108.16 | 107.93 |
| Remove 9 Steps | 10 → 8 | 152.19 | 127.86 |
| Remove 16 Steps and 1 goal | 18 → 10 | 202.01 | 133.60 |
| Recorded membership | 1 → 1 | 63.00 | 61.76 |

Median total elapsed time across 320 calls fell from 770.31 to 679.13 ms.
Median process CPU time fell from 769.43 to 678.87 ms. Maximum process RSS
including imports and fixtures was 128,916 and 128,828 KiB respectively.
Peak Python allocation in the largest case rose from 347,688 to 348,264
bytes. Both heavy overflow cases improved in all eight pairs. The original loop
was faster in five of eight pairs for the one- and two-Step removals.
The medians include one slower baseline process that took
1,422 ms against 757–798 ms for the other seven.

Two additional cases specifically checked the cost of probing past a fit.
Removing 3 Steps took 98.88 → 109.08 ms and removing 5 took 118.81 → 125.33 ms.
Each used one extra encoding. These cases are separate from the original
eight-case comparison. The benefit is fewer repeated encodings on large
overflows. The frequency of each cutoff in real Runs is unknown. These
measurements do not predict end-to-end campaign time or impose a CI threshold.

## Reproduction

From `backend/` with the locked development environment, run

```sh
uv run --offline --frozen --no-sync pytest tests/unit/core/test_run_feedback.py
OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest -m certification \
  tests/unit/core/test_run_feedback_prefix_proof.py
```

For the cost comparison, hold the model, synthetic fixtures and dependencies
fixed. Load the reference projection from commit `107c35d6`
and the candidate as separate modules in the same locked environment.
Use the following inputs in the table order.

- Use `_detail()` from the feedback tests for the first row.
- For the six goal cases, use
  `_detail(count=16, failed_index=15, task_summary="🐍" * n)` with
  `n` equal to 300, 350, 365, 400, 480 or 600. The fixture supplies the
  summary and its digest before the Plan and execution identity are built.
  Eight goals are visible before applying the byte limit. Use 380 and 410
  for the two supplementary cases.
- Use `_with_shards(_detail(count=16), ("first", "second"))` for membership.

Before timing, check the Plan and execution identities, compare complete
encoded output bytes with the reference and count full-body encodings
separately. In fresh processes alternate the
baseline-first and candidate-first order across eight pairs. Warm each case
three times, measure 40 projections with `perf_counter_ns` and `process_time_ns`,
and check the final output again. Sum the eight timings per process before
taking the median. Record process peak RSS with `getrusage(RUSAGE_SELF)`
and use `tracemalloc` for a separate, untimed projection per case.
