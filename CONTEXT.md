# private-sync

Copies each Repo's working tree, including content not committed to version control, to a
Target on portable media or a cloud-backed folder, while keeping each copy under a Size
Budget and recording everything left out.

## Language

### What gets synced

**Repo**:
A directory synced as one unit, with its own Size Budget, Summary and folder on the Target.
Usually a git repository, but a plain directory can be a Repo too.
_Avoid_: project, source dir, sync root

**Repos Root**:
A directory searched for Repos in multi-repo mode.
_Avoid_: parent dir, source root

**Target**:
The destination directory that holds one Repo Folder per Repo, grouped by Machine.
_Avoid_: destination, backup, output dir

**Machine**:
The computer a Repo was synced from, named by its short hostname unless the user overrides it.
_Avoid_: host, device

**Repo Folder**:
The folder on the Target that mirrors one Repo. Its location is the Machine name followed
by the Repo's path relative to the home directory (or, for a Repo outside the home
directory, `_root` followed by its absolute path), so the same Repo always lands in the
same place. After a run, it contains exactly what that run's Sync Plan included, plus a
`.private-sync/` directory holding the Summary.
_Avoid_: target dir, target repo, destination folder

**Uncommitted Content**:
Files in a Repo that exist nowhere but the working tree: untracked files (gitignored or
not), tracked files with uncommitted modifications, and files touched by Unpushed Commits.
In a Repo that is not a git repository, all content is Uncommitted Content.
_Avoid_: private files, local files, dirty files

**Committed Content**:
Tracked, unmodified files whose current state is already on the Repo's remote.
_Avoid_: clean files, tracked files

**Unpushed Commit**:
A commit on the current branch that its upstream does not have. With no upstream, every
commit counts as unpushed.
_Avoid_: local commit

**Sync Plan**:
The decision, made fresh on every run, of which paths in a Repo are included and which are
Exclusions.
_Avoid_: plan (unqualified), manifest

**Summary**:
The record of one Repo's Sync Plan (totals, limits and every Exclusion with its reason),
kept in the Repo Folder's `.private-sync/` directory on the Target.
_Avoid_: report, log, metadata

### Size limits

**Size Budget**:
The maximum total bytes a Repo may contribute to the Target.
_Avoid_: threshold, max total, cap

**Hard Limit**:
A per-file size limit set explicitly by the user. It is never exceeded.
_Avoid_: strict limit, max file size

**Soft Limit**:
A per-file size limit derived from the Size Budget when the user sets none. It is a
starting heuristic: Oversized files are recovered, smallest first, while leftover budget
allows.
_Avoid_: dynamic limit, default limit

**All-or-Nothing Mode**:
A run in which nothing is Oversized or Trimmed. A Repo that does not fit its Size Budget
after Ignore Rules is not synced at all.
_Avoid_: bypass mode, no-size-exclusions mode

### Exclusions

**Exclusion**:
Any path in a Repo that the Sync Plan leaves out. Every Exclusion is Ignored, Oversized or
Trimmed.
_Avoid_: skip, omission

**Ignore Rules**:
The set of name patterns that make a path Ignored: the built-in defaults, or a Repo's
`.private-sync-ignore` file, which replaces them entirely.
_Avoid_: ignore list, gitignore

**Ignored**:
Excluded because it matches an Ignore Rule, whatever its size. Its size is never
measured.
_Avoid_: skipped, default-ignored

**Oversized**:
Excluded because a single file exceeds its Hard Limit or Soft Limit. Directories are never
Oversized.
_Avoid_: too large, big

**Trimmed**:
Excluded to bring the Repo's included total within its Size Budget. Committed Content is
Trimmed before Uncommitted Content, and larger files before smaller ones.
_Avoid_: cut, pruned, dropped
