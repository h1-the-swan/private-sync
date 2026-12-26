---
status: superseded by ADR-0004
---

# Uncommitted Content is Trimmed last

When a Repo exceeds its Size Budget, the planner Trims Committed Content before any
Uncommitted Content. Within each group it Trims the largest files first, so the Sync Plan
keeps as many files as possible rather than as many bytes as possible.

Committed Content can already be recovered from the Repo's remote. Uncommitted Content
(untracked and gitignored files, uncommitted modifications, and files touched by Unpushed
Commits) exists only in the working tree, and protecting it is the reason private-sync
exists. Treating all files alike, as earlier versions did, meant a large tracked file could
survive while a smaller gitignored data file with no other copy was Trimmed.

## Consequences

- Planning now depends on `git` for any Repo that is a git repository. A plain directory
  counts as entirely Uncommitted Content.
- Keeping many files replaces the earlier byte-maximising refill. Files are no longer
  swapped back in to fill leftover budget more tightly, so the included total may land
  further below the Size Budget than before.
- Files touched by Unpushed Commits count as Uncommitted Content even though `.git` itself
  is never synced. Syncing the commits themselves, for example as a `git bundle`, was
  considered and set aside because it would add a new kind of artifact to the Target.
