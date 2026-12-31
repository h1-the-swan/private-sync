---
status: superseded by ADR-0005
---

# The Target is a strict mirror of the Sync Plan

After a run, each Repo's folder on the Target contains exactly what that run's Sync Plan
included, apart from the `.private-sync/` directory that holds the Summary. rsync runs with `--delete-excluded`, so a file that fit last week but is Trimmed
this week is removed from the Target.

We considered two alternatives. The first was an accumulating backup that never deletes.
It would let the Target grow past the Size Budget, and the Summary could no longer
describe what is on the Target. The second was the earlier behaviour, where `--delete`
without `--delete-excluded` meant that files deleted from the source disappeared but files
that became Exclusions lingered. The Target's contents then depended on the history of
earlier runs, which was never intended.

## Consequences

- The Summary is accurate for the Target, and so it is written there, in
  `<Repo Folder>/.private-sync/`, which rsync is told not to delete. openrsync
  deletes it anyway, so private-sync restores it after each run.
- A file that becomes an Exclusion is lost from the Target on the next run. Keeping older
  copies would need a separate snapshot or versioning feature.
