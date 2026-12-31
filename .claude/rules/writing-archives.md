---
paths:
  - "private_sync/archive.py"
  - "private_sync/archive_documents.py"
  - "private_sync/backup.py"
  - "private_sync/backup_record.py"
  - "private_sync/databases.py"
  - "private_sync/encryption.py"
  - "private_sync/exclusive_run.py"
  - "private_sync/file_modes.py"
  - "private_sync/free_space.py"
  - "private_sync/git_history.py"
  - "private_sync/manifest.py"
  - "private_sync/old_archives.py"
  - "tests/test_backup*.py"
  - "tests/test_faithful_files.py"
  - "tests/test_free_space.py"
  - "tests/test_keep.py"
---

# Writing an Archive

- `create_backup` checks everything it can and makes the bundle before the first write to the
  Target. `writing_archive` renames the `.partial` file only after its context has ended
  without an error, and removes the Archive again if syncing its directory fails.
- `--max-size` counts files and everything saved of git, with the finished bundle. The
  estimated history size isn't used, because loose objects can take many times the space
  they need in a bundle.
- `free_space` in `free_space.py` asks in a daemon thread with a time limit, because a Target
  that no longer responds can block the call, and signals are only recorded once the Archive
  has its name. Never let its answer, or the lack of one, change the exit code. It asks in the
  Repo Folder, which can have a limit of its own.
- `_find_low_space` in `backup.py` samples files only if the content wouldn't fit uncompressed, so
  that other runs stay fast. The finished bundle counts with its real size, and each file with
  `_SIZE_BESIDE_CONTENT`, which the estimates of `preview` leave out.
- `exclusive_run` in `exclusive_run.py` locks the Project with `flock` on a file in the cache
  directory. The file also lists the `.partial` files the run has created. Only those are
  removed after a killed run, so files of other users, Machines or Projects are never
  candidates. The file stays while a listed one can't be reached. Don't lock the `.partial`
  file itself: on SMB mounts Linux makes `flock` mandatory, and `age` couldn't write to it.
- `private_directory` in the same module locks a file for each directory with decrypted
  content. Every command that uses it, and `backup`, removes those whose lock is free. Only names
  that it gives match `_LEFTOVER`.
- Closing a pipe waits until its buffer is written. After an error, `_Sink` in `archive.py`
  drops what gzip still writes and `_stop` in `encryption.py` kills `age` before closing its
  input. Otherwise a stop signal hangs on a Target that no longer responds.
- `delete_old_archives` in `old_archives.py` is the only code that deletes finished Archives.
  It runs while the Project is still locked, never raises an error for a failing Target, and
  doesn't affect the exit code. `ArchiveName.date_in` accepts only names that `at` gives
  back exactly. An Archive that isn't older than the new one is neither deleted nor counted,
  since the clock may be wrong and a run with another cache directory isn't locked out.
- `databases_left_out` in `databases.py` reads only the first bytes of files, and only of
  those that the Archive doesn't have.
- The `.partial` file is created with `O_EXCL` and reserves the final name. After that,
  `_reserve` checks that no Archive has the name.
- `ArchiveWriter.copy` reports what happened to a file as a `CopyResult`. The size of a file
  comes first in a tar entry, so a file that shrinks is filled up with zeros. The checksum is
  that of the content in the Archive.
- `Backup` in `backup_record.py` is what the documents in the Archive (`manifest.py`,
  `archive_documents.py`) and the report are made from. `NOT-INCLUDED.md` and the manifest
  are written last.
- Tar entries use the PAX format, with owner 0 and no names. File names that aren't UTF-8 are
  written with `hdrcharset=BINARY`, which GNU tar warns about but unpacks correctly.
  Directories get entries for their modes, always with full access for the owner.
- Modes of tracked files and directories are saved where git wouldn't give the same ones
  (`file_modes.py`). `umask` in the manifest is what the repository keeps from others, and a
  restore creates everything under it.
- A bundle is made in a temporary bare repository that borrows the source's objects.
  `packed-refs` is written directly, so refs that differ only in case can't clash.
  `create_bundle` compares the refs in the bundle with those it was given, because git skips
  some without failing.
- git copies damaged objects from a pack into a bundle without noticing, so `check_bundle`
  unpacks a new one. `estimate_history_size` finds missing objects but not damaged ones, so
  `preview` can't warn of them. In a partial clone it also takes the missing tree of a pushed
  commit for one that was never fetched.
- `for-each-ref` skips a damaged ref with only a warning, so `read_git_record` treats that
  warning as a failure.
- A detached HEAD is saved under a ref in `refs/private-sync/`, or a longer name if the source
  has refs there. `Head.saved_as` has the name.
- `tests/test_backup_git.py` and `tests/test_git_state.py` run the commands in `RESTORE.md`.
  Keep each block runnable with `sh` from the unpacked directory.
