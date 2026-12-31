---
paths:
  - "private_sync/checkout.py"
  - "private_sync/conversions.py"
  - "private_sync/git_status.py"
  - "private_sync/object_lookup.py"
  - "private_sync/sparse_index.py"
  - "private_sync/surrounding_repository.py"
  - "tests/test_git_status.py"
  - "tests/test_sparse_index.py"
  - "tests/test_surrounding_repository.py"
---

# Running git

- What git prints on failure can quote its config. `run_git` puts it in a `GitError` only
  after `hide_credentials`.
- A directory counts as a git repository only when `<directory>/.git` exists (`is_repo` in
  `discovery.py`). A plain directory inside some parent repository is treated as a plain
  directory, and its history is only noted (`find_surrounding_repository` in
  `surrounding_repository.py`). There is no note if the repository has no tracked files in the
  directory and no commit that touches it, as with a dotfiles repository at `$HOME`. The note
  never changes the plan or the exit code, and there is none if git can't tell, since that
  repository isn't part of the Project. The other Checkouts of that repository aren't looked at,
  since one may be on a dead mount. If the repository has no history of the directory, git walks
  all of its commits to find that out, which took about 2 seconds for 300,000 small ones.
- Any other `.git` that git rejects makes `run_git` raise `GitError`, which must be reported as a
  problem.
- git writes tree objects, or sets their times, when it expands a sparse index, and when it
  shortens a whole one in memory because of `index.sparse`. Settings prevent that only for some
  commands. So every command that looks at the index of a source needs `reads_index` in
  `run_git`. It gives git a whole copy, which `expand` in `sparse_index.py` makes and which is in
  a private directory while the command runs. The copy keeps the file times of the entries and of
  the index itself, by which git knows unchanged files without reading them or running filters.
  To find commands that read the index, look for `do_read_index` in the output of
  `GIT_TRACE2_EVENT`: `git diff-tree` is one of them.
- `expand` leaves out the extensions of the index, so it raises an error for any that git must
  understand, such as that of a split index. It also checks the checksum, because git doesn't and
  the copy gets a new one. It refuses directories in an index that lacks the extension for them,
  as one that was cut off can. git is given any index without directories as it is.
- A cache directory inside the Project would get that copy. `_places` in `git_status.py` prevents
  that for a repository by itself, and `refuse_cache_in` in `nested.py` for nested ones.
- `run_git` passes `--no-optional-locks` so `git status` doesn't write the index, turns off
  `core.fsmonitor`, whose daemon or hook can write into `.git`, and blocks every transport,
  because a partial clone fetches missing objects on demand. It removes the variables in
  `_GIT_REPO_ENV` from the environment, so running from a git hook queries the right repo.
- `git status` runs filters (`filter.<name>.clean`) when it has to compare a file whose time
  changed, and those of Git LFS can write into `.git`. Pass `without_filters` in `settings` to
  every command that compares files. `_look_at_filtered` in `checkout.py` then decides what a
  difference means.
- With a split index, git sets the time of `sharedindex.*` each time it reads the index, and no
  setting turns that off. A copy of the index in `GIT_INDEX_FILE` doesn't help, because git looks
  for the shared part in the git directory. This is accepted.
- git skips a damaged `.git` directory and uses a parent repository instead.
  `check_checkout` turns that into a `GitError`, so call it before other commands.
- `git status` doesn't report edits to files flagged `skip-worktree` or `assume-unchanged`.
  `hidden_edits` finds them.
- private-sync never fetches, so what it knows about a remote comes from the local
  remote-tracking refs. After a force-push that moved the remote backwards, commits can be
  wrongly counted as being on the remote.
- `git status` reports a nested repository as one entry, or not at all if it is gitignored.
  `git_status` leaves out changes in submodules, because a damaged submodule would make it fail
  for the outer repository. Submodules are found through `index_entries`.
