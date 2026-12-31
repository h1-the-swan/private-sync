---
paths:
  - "private_sync/archive_places.py"
  - "private_sync/archive_reader.py"
  - "private_sync/archive_report.py"
  - "private_sync/bare_repositories.py"
  - "private_sync/blob_contents.py"
  - "private_sync/checked_archive.py"
  - "private_sync/file_modes.py"
  - "private_sync/manifest_reader.py"
  - "private_sync/rebuild.py"
  - "private_sync/restore.py"
  - "private_sync/restore_files.py"
  - "private_sync/restored_links.py"
  - "private_sync/verify.py"
  - "tests/archive_forgery.py"
  - "tests/test_bare_repositories.py"
  - "tests/test_nested_untrusted.py"
  - "tests/test_restore*.py"
  - "tests/test_untrusted_archive.py"
  - "tests/test_verify.py"
---

# Reading an Archive

- `open_archive` in `checked_archive.py` unpacks into a private directory, checks every name, and
  compares all content with the manifest. Nothing is used before that. For tests,
  `tests/archive_forgery.py` makes changed Archives.
- `archive_reader.py` writes the entries itself and doesn't use tarfile's extraction filters,
  which differ between Python versions. Everything is created exclusively, and directories
  only through `_make_directory`. That also finds names that clash on the file system in use.
- tarfile takes a damaged header, or a missing end, for the end of the Archive. `_StrictEntry`,
  `_Content` and the check of the empty blocks at the end find those. The stream is read to
  its very end, because the gzip checksum and the last part of `age` come there.
- `manifest_reader.py` lets only values pass that are safe as a path or an argument to git. A
  new field that is used as either needs such a check.
- `run_git(..., isolated=True)` ignores the user's config, hooks, templates and filters. A setting
  from an Archive goes into a rebuilt repository only through `sort_settings` in
  `git_settings.py`.
- `is_git_name` keeps files out of `.git`, and `_Places.inside` in `restore.py` keeps worktrees
  and nested repositories out of git directories, where a file could become a hook.
  `CheckedArchive.left_out` has the files that this concerns. The rest is still restored.
- `check_places` in `archive_places.py` refuses an Archive in which a file is in the place of
  another Checkout, which no backup makes. Restoring relies on it to replace no saved file of
  another one. The rest is found while restoring: what git tracks at the place of another
  repository's Checkout is left out, and names that only the file system takes for the same stop
  the restore.
- A nested repository can still replace files that only the history of the one around it has. A
  real one does so if both track the same files. They stay in that history, and show as modified.
- If a Checkout was copied with its `.git` file, the path in the manifest can be that of one copy
  and the files those of the other. `is_where_its_files_are` finds these, and they are restored
  beside the Project. `Restoration.misplaced` lists them for the output.
- The path of a nested repository that isn't bare and has no main checkout in the Archive comes
  from `core.worktree`, and another repository can be there. So it isn't a known place, for
  `check_places` or for `find_root`, and the repository goes beside the Project.
- After a failure, remove only what the same step has created, and reach nothing through a symlink
  (`leads_through_symlink`).
- `_check_left_out_commits` in `manifest_reader.py` refuses `only_unpushed` for a nested repository
  and `leaves_out_pushed` for the Project, since only the other one has code that reports it.
- git takes any directory with `HEAD`, `objects` and `refs` for a repository, and its config can
  name programs. `disarm_repositories` in `bare_repositories.py` looks for those among the
  restored files, with `--only` too.
- `restore` works in the destination, because moving within a file system needs no extra room
  and git records absolute paths of worktrees. The directory `UNFINISHED` is there until the
  end, and a failure removes everything that was created.
- `restore` says first that the Project itself is complete if only nested repositories make the
  exit code 1. `Restoration.is_project_restored` decides that, so a new reason for exit code 1
  has to be in it, or in the `problems` of the repository that it concerns. `own_notices` in
  `manifest_reader.py` tells by their places which saved problems are about nested ones.
  A note that isn't in `_HARMLESS_NOTES` in `archive_report.py` leads to a weaker sentence.
- git also refuses repositories that are whole, and a clone may only be shallow or partial. So
  output says that git couldn't use a repository, never that the repository is damaged.
- `check_objects` accepts what `git fsck` says about whole objects that break a rule of git's
  format. Old programs made such objects, and a faithful copy has them too.
- With `is_wanted`, `open_archive` writes only some files, but reads and checks all of them.
  `UnpackedArchive.files` and `metadata` then have files that aren't on disk.
