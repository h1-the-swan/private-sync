---
status: accepted
---

# Nothing in an Archive runs until the user turns it on

`restore` gives back a repository that is safe to work in, whoever made the Archive. Anything in
it that could make git run a program is put beside the Project, turned off, with the commands to
turn it on:

- Hooks and attributes of the repository, and every setting that isn't on a list of harmless
  ones with harmless values.
- Remotes whose name or URL git could take for an option or a program, or that lead to a
  restored file.
- Symlinks in the copy of a git directory.
- `HEAD` of a directory among the files that git would take for a repository, if its settings
  could run a program.

Files whose name some system takes for `.git` are left out. The output lists all of this. The
exit code is 1 if files are left out, or if a directory among them looks like a repository.

`age` doesn't show who made an Archive (ADR 0005), and a Target can be a cloud folder that
others can write to. git runs programs that a repository names on commands as common as
`git status`, so a forged Archive could otherwise take over the account of whoever restores it.

## Considered options

- **Restore everything and warn.** Users would see the same warning after every honest restore,
  and stop reading it. A shell prompt can run git before they do.
- **Leave out what is known to be dangerous.** New versions of git add settings that run
  programs, so the list would be out of date. A setting that isn't known as harmless is turned
  off.
- **An option that skips this for the user's own Archives.** The user can't be sure that it is
  their own, for the reason above.
- **Refuse an Archive with such content.** Many real Projects have hooks, and some have a bare
  repository as test data. They must be restorable.

## Consequences

- A restored repository can need a step from the user, such as turning on its hooks.
- A new version of git may treat other names or files as special. The list has to be checked
  against its release notes.
- Restored files themselves can still be programs. private-sync never runs one, and says nothing
  about what they do.
