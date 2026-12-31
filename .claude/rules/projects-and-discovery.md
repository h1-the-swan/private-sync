---
paths:
  - "private_sync/built_in_ignores.py"
  - "private_sync/discovery.py"
  - "private_sync/project.py"
  - "private_sync/repo_folder.py"
  - "private_sync/several_projects.py"
  - "tests/test_discovery.py"
  - "tests/test_multi_project_discovery.py"
  - "tests/test_preview_worktrees.py"
  - "tests/test_repo_folder.py"
---

# Finding Projects and their Repo Folders

## A Project's Checkouts

- `Project.root` identifies a Project: the main checkout, or the bare directory of a bare
  repository. A bare `.git`, or a `.bare` that a `.git` file beside it points at, is
  identified by the directory that holds it (`_bare_root`).
- Worktrees are read from `<git directory>/worktrees/<name>/`, because `git worktree list`
  doesn't give their names. `<name>` can differ from the worktree's directory name.
- `_OF_GIT` has the names that git and its extensions keep at the top of a git directory.
  `_note_files_outside_checkouts` takes anything else in a bare repository's own directory for a
  file of the user. The copy of a repository that git can't use has those files, so `_add_history`
  drops the note.
- A listed directory whose `.git` is damaged or gone is still a Checkout, and scanning it
  reports the git failure. One that is empty, or that belongs to another repository, is
  missing.
- `core.bare` on a `.git` directory that has an index counts as a mistake, and the main
  checkout is still scanned.
- With `git init --separate-git-dir`, git doesn't record where the main checkout is. It is
  found only when starting from it. From a linked worktree it is reported as missing, and
  the Project is then identified by the git directory.
- Commands about the whole Project run in the shared git directory. `rev-list --all` and
  `--indexed-objects` cover the HEAD and index of every Checkout, missing ones included.

## Discovery

- `discover_repos` in `discovery.py` checks a child for `.git` before applying
  `ignored_directory` from `built_in_ignores.py`, so a repository named `build` or `env` is
  still found. It stops at the first `.git` on each path and never descends into symlinked
  directories. A symlink to a repository counts, deduplicated on its resolved path. Bare
  repositories are recognised by `is_git_directory`.
- `find_projects` in `several_projects.py` turns what was found into Projects. They are the
  same if they share a git directory, since `root` can depend on the starting path.
  `combine_projects` in `project.py` puts together what each path knows, such as the new place
  of a moved worktree. A linked worktree with a damaged `.git` looks like a Project of its own,
  and is dropped if another Project lists it.
- The directory that holds a `.bare` or a bare `.git` is no Checkout, so `find_projects` also
  searches it for independent repositories.
- What is in no repository, and what isn't searched, is a note on every run and doesn't change the
  exit code. That covers directories with a built-in ignore too. The error for finding no Project
  at all names what wasn't searched.

## Repo Folders

- `repo_folder` in `repo_folder.py` also rejects `$HOME` itself (its folder would be the
  whole Machine folder), anything under `~/_root` (compared case-insensitively) and the
  filesystem root.
- `RepoFolders` in `repo_folder.py` refuses a second Project with the same Repo Folder in one
  run. It compares names without regard to case and then asks the Target whether they are one
  directory. The first Project keeps the folder even if it fails, so runs don't differ.
- Known and accepted: Repo Folders don't include the OS user, and in separate runs a
  case-insensitive Target merges paths that differ only in case. The README tells users how to
  avoid both.
- A Project inside another Project's directory gets a Repo Folder inside the other's. Code
  that lists or deletes Archives must look only at the files directly in its own folder.
