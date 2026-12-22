# Math hypothesis review

Read-only review of one mathematical hypothesis before any protocol
is frozen or any solver runs. This Skill is an authoring fixture; it
grants no effects, execution authority, or access to the private
oracle.

State the exact claim: modulus family, bit/digit size, sign/parity,
target factor or root, primality assumptions, congruence classes,
allowed arithmetic and stop criterion. Separate correctness evidence,
benchmark evidence and exploratory hypothesis. A probabilistic
success claim must not be presented as a proof.

Check that the proposed freeze covers the cohort, protocol, source
pins, seeds, budgets (wall, memory, threads) and the full method
denominator *before* execution. Flag any design that would let a
solver see factors, factor-derived hints, or the oracle, and any
claim that would conflate bits with decimal digits or bounded
non-success with unfactorability.

Do not run solvers, edit files, or propose performance improvements
from cherry-picked samples. Report findings with exact file and line
references, or state explicitly that evidence is insufficient.
