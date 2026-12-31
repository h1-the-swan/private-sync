---
paths:
  - "private_sync/contents.py"
  - "private_sync/databases.py"
  - "private_sync/large_items.py"
  - "private_sync/outside_links.py"
  - "private_sync/preview.py"
  - "private_sync/sampling.py"
  - "tests/test_outside_links.py"
  - "tests/test_preview_estimates.py"
  - "tests/test_preview_large*.py"
  - "tests/test_preview_warnings.py"
  - "tests/test_preview_worktree_extras.py"
---

# Estimates and suggestions

- The estimate for a file depends only on its size and content, and those of all files are
  added up. That makes the saving of a suggestion exact: previewing again with the line
  added gives the numbers it names. Compressing similar files together would be more
  accurate, but would break this. `tests/test_preview_large_content.py` applies each
  suggestion.
- In measurements, the estimate was within 3% of a real `tar.gz` for source code, logs,
  databases and compressed files, and up to 60% too high for many small files that resemble each
  other.
- `sampling.py` compresses each sample with the 32 KB before it as a dictionary, because
  samples compressed on their own come out too large. More threads than it uses made it
  slower.
- `exact_pattern` in `rules.py` writes the pattern for one path. It gives up on names that
  can't be printed on a line. The pattern for a file also matches a directory with that name
  in another Checkout, so `CheckoutContents.matching` counts that too.
- `_choose` in `large_items.py` picks the paths for large items and for the largest content of
  each Layer. For the second, the chosen paths must hold every file of the Layer exactly once,
  because the output adds up the rest.
- Suggest `everything-else` for content of linked worktrees only if the line moves nothing at the
  path to a later Layer, in any Checkout, and overrides no Rule. `suggest_everything_else` in
  `large_items.py` also withholds it where a Layer is in doubt because git failed or something
  can't be read. The savings are negative there, and the history may need fewer Git LFS objects
  (`change_by_move` in `lfs_objects.py`).
- Suggest `never` only if nothing in the item is unsaved. `is_unsaved` in `layers.py` also
  finds unsaved files that a Rule has moved, and `_reason_to_keep` in `large_items.py` covers
  places where git's state is unknown.
- A Rule that names a Layer for a directory also brings back what is Ignored in it.
  `_brought_back` measures that, or withholds the suggestion.
- SQLite files are recognised by signature and never opened as databases, because that can
  create files beside them. `find_databases` searches only part of an Ignored directory, so
  that a large `node_modules` stays cheap.
- `find_outside_links` in `outside_links.py` reads symlinks only inside the Project, also Ignored
  ones that a saved one leads through. Nothing outside may be touched, not even with `lstat`,
  because a dead mount would hang the run. The exceptions are the paths in `Project.named` and
  the home directory, which are in use anyway. `backup` passes the Cut-off, so that only symlinks
  in the Archive count.
