# math/command

One command Step, reused by the Plan three times in order: freeze,
paired run, and post-run oracle audit. The Plan binds `command` per
occurrence with `with:`; this Goon carries no purpose of its own.

Oh-Goon invokes the selected executable wrapper directly and appends
no arguments. The wrapper owns the semantics: freeze checks, the
paired runner's stdin-only-`N` / `RLIMIT_*` / env-scrub custody, and
post-run oracle access outside Git. `run:` Steps use the backend
default timeout, so long-running work must budget inside the wrapper
and retain its own receipts; there is no per-Step timeout, retry, or
resume in this Goon.
