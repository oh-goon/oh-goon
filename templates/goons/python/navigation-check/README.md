# python/navigation-check

Check navigation coverage in the registered repository using the Hashmarks
integration installed with Oh-Goon. The repository needs no Python project or
dependency group. The execution environment must supply `oh-goon-navigation-check`.

**Status** is runnable with that prerequisite. The Step reads the selected
repository, uses disposable index state and retains a bounded JSON report.

```sh
oh-goon init --template python/navigation-check --kind goon --output ./workflow --draft
```

Set the repository before preparation. The optional `path` selects the overlap
sample relative to the repository root. The parse error count covers the
whole index. Skipped files, an empty sample or a file limit leave this
observation incomplete. A passing result establishes only the reported
measurements. Select a bounded campaign for correction and independent review.
