# private-sync

Backs up a whole Project, including everything that isn't on a remote, as dated and
encrypted Archives on portable media or in a cloud-backed folder. Content is chosen by what
it is, in a fixed order of Layers, and each Archive records what it leaves out.

## Language

### What gets backed up

**Project**:
A git repository with its history and all its linked worktrees, or a plain directory. It is
the unit of backup, and is the same Project whichever of its Checkouts a run starts from.
_Avoid_: repo (for the unit of backup), source, workspace

**Checkout**:
The main checkout of a Project, or one of its linked worktrees.
_Avoid_: working copy, tree, clone

**Nested Repository**:
A submodule or another git repository inside a Checkout. It belongs to the Project around it,
has Checkouts of its own, and is backed up without what is on its remote.
_Avoid_: subproject, embedded repo, child repo

**Repos Root**:
A directory searched for Projects when one run covers several.
_Avoid_: parent dir, source root

**Unpushed Commit**:
A commit that is on no remote, as far as this machine's remote-tracking refs show. It may be
on any branch or on a detached HEAD, and having no upstream doesn't make a commit unpushed.
_Avoid_: local commit, private commit

### Choosing content

**Layer**:
A named group of content. Every file that isn't Ignored is in exactly one Layer, and a
backup includes a Layer whole or not at all. In order, the Layers are:

- `unsaved`: modified files, and untracked files that git doesn't ignore, in any Checkout
- `history`: commits, refs, stashes, staged content and related git data
- `small-private`: small gitignored files, in any Checkout
- `everything-else`: any other file in the main checkout
- `extras`: any other file in a linked worktree, and anything Rules move here

_Avoid_: tier, category, level, priority

**Cut-off**:
The last Layer a backup includes. With no Cut-off given, every Layer is included.
_Avoid_: threshold, limit, size, depth

**Rules**:
A Project's own overrides of how files are assigned to Layers. Each Rule sends the paths
matching a pattern to a Layer, or to `never`. Rules add to the built-in ignores and take
precedence over them.
_Avoid_: config, filters, ignore file, exclude list

**Ignored**:
In no Layer, because of a built-in ignore or a `never` Rule. A file that git ignores is
_gitignored_, which is a separate fact: most gitignored files are in a Layer.
_Avoid_: excluded, skipped, and "ignored" for gitignored

### Where it goes

**Archive**:
One dated backup file for one Project. It has everything up to its Cut-off, apart from what a
remote has of a Nested Repository, or of a Project that is set to save only Unpushed Commits. It
never depends on another Archive.
_Avoid_: snapshot, mirror, copy, bundle (which is git's own format)

**Target**:
A named directory in the user's config where Archives are written.
_Avoid_: destination, output dir, remote

**Machine**:
The computer an Archive was made on, named by its short hostname unless the user overrides
it.
_Avoid_: host, device

**Repo Folder**:
The folder on a Target that holds the Archives of one Project from one Machine. Its location
is the Machine name followed by the Project's path relative to the home directory (or, for a
Project outside the home directory, `_root` followed by its absolute path).
_Avoid_: target dir, archive dir, destination folder
