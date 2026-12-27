---
status: accepted
---

# Tracked files come back as they were on disk

A tracked file without changes is part of the history, so an Archive has no copy of it. That
works only if git would write the same file again. Where it wouldn't, the file is copied:

- Its content goes through a filter, such as that of Git LFS.
- Its line endings, encoding or `$Id$` lines differ from what a checkout would write.

Modes that git doesn't record are saved in a list. `restore` checks files out with fixed
settings for line endings, so the user's own settings don't matter, and nobody gets more access
to a file than they had.

git calls a file unchanged if it would store the same content. Before this decision, a script
with CR LF line endings could come back with LF, and a file that only its owner could read came
back readable by everyone, with exit code 0 both times. Users expect a backup to return their
files as they were, and can't check thousands of them.

Finding these files must not slow `preview`. git shows what it would write for a file, without
running a filter, and it is asked only about those that attributes or settings can concern.

## Considered options

- **Copy every tracked file.** An Archive would hold the current version of everything twice.
- **Save the settings and attributes that led to the content.** The same content can come from
  several of them, also from ones that have changed since. Some are in the user's global config,
  which isn't part of the Project.
- **Only list the files that differ.** The user would have to repair a restored Project by hand.

## Consequences

- An Archive of a Project with other line endings than its history is larger by those files.
- After a restore on a computer with other settings, git may list such a file as changed until
  it is added again. Its content is right.
- Owners, extended attributes and access control lists still aren't saved.
