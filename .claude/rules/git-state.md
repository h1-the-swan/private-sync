---
paths:
  - "private_sync/git_settings.py"
  - "private_sync/git_history.py"
  - "private_sync/saved_state.py"
  - "private_sync/state_restorer.py"
  - "private_sync/state_saver.py"
  - "tests/test_git_filters.py"
  - "tests/test_git_state.py"
---

# Git state beside the history

- `saved_state.py` describes the files in `git/` and holds all their names. The manifest
  reader accepts no others, and `state_saver.py` writes no others.
- The index is saved as the changes from HEAD, in the format of `git update-index
  --index-info`. That also covers conflicts, for which `git write-tree` fails. Objects that
  the index or a state file needs get refs in `refs/private-sync/`, so the bundle has them.
- `create_borrowing_repository` makes a second repository for new objects, which borrows
  nothing. git sets the modification time of an existing object when it is about to write the
  same one, also if it is borrowed.
- `estimate_history_size` avoids `--indexed-objects` if any Checkout has a sparse index,
  because `reads_index` replaces the index of only one (see `running-git.md`).
- `git rev-list -g` doesn't fill in the fields of a reflog. Use `git log -g`. A `refs/stash`
  without a reflog is saved as one stash.
- git takes a reflog that it can't read for an empty one, and skips damaged entries and those
  whose commits are missing, all without a word. `stash_list_error` in `git_history.py` finds
  that. `_add_history` makes it a problem of the plan, and `compare` reports it for the Project.
- git reads an intent-to-add entry as an empty file. `git reset -N` makes one, but not in a
  bare repository, so `verify` only runs `load_index`.
- `git update-index --index-info` skips a path in `.git` without an error. `load_index`
  compares the result with what was asked for.
- State files hold no paths of their own, but todo lists can hold commands. `operations` in
  `saved_state.py` finds those for the output. git runs them only when the user continues.
- `restore` applies only settings that `git_settings.py` lists, with values that match. Before
  adding one, check that no value makes git run a program, read another file, or lose a
  branch. Aliases can't be there, because `-c` in one sets anything. What isn't listed is put
  beside the repository, turned off.
- `without_secrets` cleans every setting before it is saved, also in an encrypted Archive.
- What can't be saved of one Checkout is a problem. If stashes can't be read, git can't use the
  repository.
- `accept_filtered` makes git take restored files behind a filter for unchanged, with a
  stand-in filter that prints what the index has. An empty `process` breaks a set `clean`, so
  leave `process` alone.
- Files from the history are written with `CHECKOUT_SETTINGS`, in `restore` and in the commands
  of `RESTORE.md`, so that the settings on another computer don't change line endings.
- git passes the names of remotes and other settings to commands of its own, sometimes where an
  option could stand. `_harmless_remotes` in `git_settings.py` lets only names pass that git's
  own check accepts and that don't start with a dash, and only URLs that can't lead to a
  restored file.
- `git status --porcelain=v2` of the original and the restored Checkout must be the same. The
  tests compare them for each kind of state.
