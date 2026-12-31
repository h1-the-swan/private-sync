---
paths:
  - "private_sync/git_crypt.py"
  - "private_sync/large_items.py"
  - "private_sync/lfs_objects.py"
  - "private_sync/lfs_pointers.py"
  - "tests/lfs_helpers.py"
  - "tests/test_git_crypt.py"
  - "tests/test_lfs_objects.py"
  - "tests/test_nested_tools.py"
---

# Git LFS and git-crypt

- These modules take a git directory and run neither tool. The tests write stores and
  keys themselves, so they show nothing about real versions of the tools.
- `rev-list --all` doesn't lead to older stashes, staged content and what state files name.
  `_tips` in `lfs_objects.py` adds those.
- `LfsObjects.to_save` depends on the Cut-off, because an object that the Archive has as a file
  isn't saved again. So `LayerTotal.size_through` isn't always a sum, and a suggestion saves
  less if the history then needs the object (`_with_history` in `large_items.py`).
- `restore` calls `collect_lfs_objects` for all repositories before it moves any file, since
  the only copy of an object can be a file in the Checkout of another one.
- An object is saved after the files of the Checkouts, whose checksums are known by then.
  `git/lfs/checked-out` lists those that are files, and a restore copies them to the store.
  `RESTORE.md` is written earlier, so its commands look at what is there.
- An object is a problem if it is needed and can't be saved, unless a remote without
  remote-tracking branches may have it.
- A linked worktree can have a key of its own in `worktrees/<name>/git-crypt/keys/`.
  `_write_keys` in `backup.py` covers all places.
- The key of git-crypt goes only into an encrypted Archive, and the copy of a damaged git
  directory follows the same rule (`with_keys`). Never print its content, or put a copy of it
  into the cache while saving.
