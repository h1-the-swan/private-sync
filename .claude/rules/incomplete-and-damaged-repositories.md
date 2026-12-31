---
paths:
  - "private_sync/damaged_repository.py"
  - "private_sync/git_directory_copy.py"
  - "private_sync/history.py"
  - "private_sync/object_files.py"
  - "private_sync/plan.py"
  - "private_sync/unpushed_history.py"
  - "tests/test_damaged_repositories.py"
  - "tests/test_incomplete_clones.py"
  - "tests/test_unpushed_commits.py"
---

# Repositories without a bundle of all commits

- `HistoryForm` in `history.py` says how a plan saves the history, and `_add_history` in
  `plan.py` chooses it, so that every command agrees. If git then fails while `backup` saves
  it, `_save_usable_history` plans once more, because the repository may just have changed.
  After that it counts as one that git can't use. A full cache isn't damage
  (`_is_about_repository`).
- For a shallow or partial clone, `save_object_files` copies the packs and loose objects, and
  all else is saved as usual. `object_directories` follows `objects/info/alternates`, so a
  clone made with `--shared` is complete in the Archive.
- In a partial clone, asking for a missing object makes git fetch, and die as it may not. Use
  `all_objects`, and `MAY_LACK_OBJECTS` for `rev-list` and `fsck`. Older versions of git don't
  know `GIT_NO_LAZY_FETCH`, so `GIT_ALLOW_PROTOCOL` is what counts. Reading a bundle needs
  `allow_files`.
- A treeless clone can lack the tree of any pushed commit, and git calls `^<commit>^{tree}` a
  bad revision then. `without_trees` in `unpushed_history.py` names only trees that are there.
  `pack-objects` looks for the tree of a commit too, unless it gets `--missing=allow-promisor`.
- If git can't use a repository, nothing may rely on what it says about a single Checkout:
  `scan_checkout` gets `without_git`, and `resolve_project` reads the files itself, so that the
  Project has the same root as when it was intact. `_tracked_files` in `checkout.py` does ask for
  the names in the index, only so that a built-in ignore doesn't hide them. It can't do that for a
  sparse index.
- git can fail on the history of a nested repository after its files were assigned as if they
  were in the Archive. `_errors_after_scan` in `plan.py` finds that, and `plan_project` then plans
  once more.
- `rebuild_damaged` first takes every symlink out of a copied git directory, so that no path
  below it leads elsewhere. Then it takes only what git reads as data out of it, and git
  writes the index anew, because it checks paths only then. The rest is set aside, and `HEAD`
  files there get another name, or git would take the git directory of a submodule for a
  repository.
- A bundle of unpushed commits leaves out refs that lead to nothing else, so
  `git/packed-refs` has all of them, and `needed_commits` compares the two. `BaseMissing` means
  that the repository given for the rest lacks something. The source of truth is the user's
  config (`load_project_settings`). Never read such a setting from the Project.
