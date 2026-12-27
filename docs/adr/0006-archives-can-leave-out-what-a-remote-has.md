---
status: accepted
---

# Archives can leave out what a remote has

An Archive holds the whole history of its Project. There are two exceptions, for commits and
unchanged files that are on a remote as far as the remote-tracking refs show:

- A Nested Repository with a remote is always saved without them.
- The Project itself is saved without its pushed commits if the user sets
  `only_unpushed_commits` for it in the config.

The Archive names the remotes and the commits it builds on, and `restore` says how to complete
the repository.

A Project can contain hundreds of clones of other people's work, for example as dependencies or
reference material. Their history can be many times larger than all else, and is easy to get
again. Edits, stashes and unpushed commits in them are as valuable as those in the Project, so
they are saved in the usual Layers. The Project's own history is different: it is what the user
wants to be safe, and a remote can lose it. Leaving it out has to be the user's choice.

## Considered options

- **Save nested repositories whole.** An Archive would need no remote, but most of it would be
  the history of dependencies.
- **Save only the files of nested repositories.** Unpushed commits, stashes and staged content
  there would be lost without a word.
- **Make each nested repository a Project with Archives of its own.** One Archive would no
  longer hold a whole working setup, and submodules couldn't be put back in their places.
- **Set `only_unpushed_commits` in the Project's Rules.** Anyone who can commit to the
  repository could then make backups depend on a remote. The config belongs to the user.
- **Let an Archive build on an earlier one.** Old Archives couldn't be deleted freely, and one
  lost file could make several useless.

## Consequences

- What is on a remote is known from the last fetch or push. If someone has deleted a branch
  there since, a restore may lack its commits. The README says so.
- A restore of such a repository needs the remote or another clone, which `--history-from`
  names. Until then it exits with 1.
- `verify` can check the history of a Project without its pushed commits only with
  `--history-from`. Otherwise it exits with 1.
- A repository without remote-tracking refs is saved whole.
