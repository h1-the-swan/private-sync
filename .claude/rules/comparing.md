---
paths:
  - "private_sync/blob_contents.py"
  - "private_sync/compare.py"
  - "private_sync/compare_commits.py"
  - "private_sync/compare_files.py"
  - "tests/test_compare*.py"
  - "tests/test_nested_compare.py"
---

# Comparing

- `compare_history` rebuilds the history in the private directory, and then lets that
  repository borrow the Project's objects with `borrow_objects`. Nothing may write an object to
  it from then on, because git would set the time of the same object in the Project. Commands
  that write, such as `load_index`, come before. An Archive with only unpushed commits borrows
  them from the start, and `load_index` writes no objects.
- Commits are looked for from `_tips`, the commits of everything in the Project that leads to
  some. What only a reflog has counts as missing. Tips go to git through stdin, since there can
  be thousands.
- git reads replacement refs from an Archive like any others, so commands about commits get
  `--no-replace-objects`.
- A shallow clone here has commits whose parents are missing. `git rev-list` accepts that only
  after `^`, so walk its history alone in the Project itself, where git knows of the cut.
- `compare_files` needs no content from the Archive, only the manifest and the metadata of the
  entries. Files in the current commit are compared through `blob_checksums`.
- The modification time of a file without uncommitted changes says when git wrote it. The time
  of its last commit is used in its place.
- Paths in an Archive are chosen by whoever made it. `_CheckoutComparer` never looks behind a
  symlink to a directory.
