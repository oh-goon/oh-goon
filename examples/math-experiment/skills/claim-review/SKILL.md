# Math claim review

Read-only review of a completed experiment's claim against its
frozen protocol and independently audited receipts. This Skill is an
authoring fixture; it grants no effects or execution authority, and
it never receives the private oracle.

Verify the receipt accounts for every planned attempt (found,
bounded non-success, timeout, malformed, error) and that every
claimed factor satisfies exact integer division of the original
modulus, with nontriviality and multiplicity checked. Verify every
claimed modular root by substitution against the original modulus,
not only a lifted intermediate.

Check claim scope: bits versus decimal digits, probable versus
certified primality, component timing versus end-to-end results,
and matched baseline versus candidate on identical inputs. Preserve
negative and inconclusive outcomes. A faster result on three samples
is a candidate, not a universal improvement. Report findings with
exact receipt and source references, or state explicitly that
evidence is insufficient.
