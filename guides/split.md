# Split

Use this when the work does not fit in one PR (`max_changed_lines`), or when one part must
land before another.

1. Write the smallest first slice that is useful on its own and can pass checks.
2. Do that slice now. Do not leave a half-finished refactor across the repo.
3. Record the remaining slices with `record_assumption` so Alex sees them in the PR:
   what is left, why, and the order you would do it in.
4. If the first slice still cannot fit, cut it again.

Never pad a PR to "look complete". A small correct slice plus a clear plan beats a large
change that cannot be reviewed or merged.
