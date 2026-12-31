---
paths:
  - "private_sync/missing_content.py"
  - "private_sync/nested.py"
  - "private_sync/parallel.py"
  - "private_sync/unpushed_objects.py"
  - "tests/nested_helpers.py"
  - "tests/test_nested_*.py"
---

# Nested repositories

- A nested repository is a `Project` with Checkouts and a `NestedPlan`, and goes through the
  same code as the outer one: `Plan`, `SavedRepository`, `Manifest` and `CheckedArchive` have a
  list of nested ones.
- `scan_with_nested` puts the files of nested repositories into the scan of the outer
  Checkout, with their paths there. So Rules, estimates, `main/` in an Archive, `--only` and
  the documents need no special case for files. `Manifest.directory` is where the rest is.
- The Checkouts found inside a Project are put together by git directory. The same submodule
  in two worktrees of the Project has two git directories, below `modules/` and below
  `worktrees/<name>/modules/`, and is two repositories.
- `submodule_git_directories` also finds those whose Checkout was removed. git refuses to work
  in one, because `core.worktree` leads nowhere, so `run_git` names another
  (`_has_lost_its_checkout`).
- git can't make a repository of a bundle without the commits it builds on. So
  `save_unpushed_objects` writes a clone that is shallow and partial, with the known commits
  and their lists of files in a pack marked `.promisor`. `GitRecord.leaves_out_pushed` says so.
- git reads `.gitattributes` and `.gitmodules` from its objects when a checkout lacks them, and
  then nearly every command fails offline. `_settings_for_git` saves them for that reason.
- `Incomplete.commands` gets the rest in two fetches. `--refetch` has to come before the one
  with `--depth`, which on its own leaves out files of the commits in between. `--no-filter` is
  needed because git writes a filter into the config once it has fetched a single file.
- A restored repository without its remote shows the missing files as deleted. Setting
  `skip-worktree` on them would hide files that the user creates there later.
- Most clones have nothing that is only here, and a Project can have hundreds. Starting git
  is what takes the time, so `has_only_pushed_content` and `_find_lfs_objects` skip questions
  for those, and settings are read with one command. Threads (`in_parallel`) help only where
  git works on content, as in `backup`, `verify` and `compare`, and make planning slower.
- `.git` files, `.gitmodules` and `submodule.*.update` from an Archive are never followed. The
  tests in `tests/test_nested_untrusted.py` have Archives that try it.
