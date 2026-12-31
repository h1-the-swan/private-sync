---
status: accepted
---

# Content is chosen by Layer

A backup is described by the last Layer it includes, its Cut-off. Each file that isn't
Ignored is assigned to one Layer according to what it is: its Checkout, git state, size,
first bytes and any matching Rule. Layers are included whole, in a fixed order that starts
with what would be hardest to replace. The size of the backup follows from that choice. This
supersedes ADR 0001.

Under a Size Budget, the user chose a size and the content followed, so nobody could say in
advance what a backup contained. The largest private files were left out first, and the run
still exited with 0. With Layers, the same Cut-off always means the same kinds of content,
and what is missing can be stated in one sentence.

The unit of backup also grows from one working tree to a Project, meaning the git history
and every linked worktree. Previously, Unpushed Commits were represented only by the current
contents of the files they touched, and branches that weren't checked out were missed.

## Measurements

These come from a real project with 37 Checkouts and 315 Unpushed Commits, before
encryption:

| Cut-off | Content | As `tar.gz` |
|---|---|---|
| `small-private` | 82 MB | 32 MB |
| `everything-else` | 2.0 GB | 1.1 GB |
| `extras` | 4.8 GB | 2.2 GB |

The small Cut-off holds all unsaved work, the whole history and the small private files of
every Checkout, at a size that suits frequent runs.

In the same project, three worktrees were on branches with no upstream. The old
classification counted every commit there as unpushed, and so treated 269, 263 and 257 files
as Uncommitted Content. Commits on no remote had touched 10, 5 and 0 of them. A commit now
counts as unpushed only if it is on no remote.

## Considered options

- **Keep the Size Budget and Trimming.** The content would still depend on the sizes of
  unrelated files, so adding one large file could push another out of the backup.
- **Fit as many Layers as possible into a given size.** The first Layers would always be
  required, so this could only pick between Cut-offs that the user can name directly. A
  maximum size that makes the run fail covers the case of a backup growing unnoticed.
- **Let users define their own Layers.** Deferred. Rules can already move or leave out
  paths. Layer names are kept in data so that custom Layers can be added later.
- **Treat databases, secrets or recreatable files specially.** private-sync can't reliably
  tell what a user can recreate or which files hold a token. It reports facts and suggests
  Rules, and the user decides.

## Consequences

- A backup has no fixed upper size. `preview` shows the size at every Cut-off, and a maximum
  size stops a run before anything is written to the Target.
- Files, git state and Rules fully determine the plan. Modification times never affect it.
- Changing the assignment changes what an existing Cut-off means, so the assignment rules
  have a version number, which each Archive records.
- Rules add to the built-in behaviour. The earlier ignore file replaced the defaults, so it
  went stale when they improved.
