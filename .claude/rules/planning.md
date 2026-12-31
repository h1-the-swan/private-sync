---
paths:
  - "private_sync/archive_documents.py"
  - "private_sync/archive_report.py"
  - "private_sync/built_in_ignores.py"
  - "private_sync/checkout.py"
  - "private_sync/conversions.py"
  - "private_sync/equal_problems.py"
  - "private_sync/explain.py"
  - "private_sync/git_names.py"
  - "private_sync/grouped_paths.py"
  - "private_sync/ignored_content.py"
  - "private_sync/layers.py"
  - "private_sync/only_here.py"
  - "private_sync/plan.py"
  - "private_sync/preview.py"
  - "private_sync/report.py"
  - "private_sync/summary_report.py"
  - "tests/test_equal_problems.py"
  - "tests/test_explain*.py"
  - "tests/test_layers.py"
  - "tests/test_names_like_git.py"
  - "tests/test_preview*.py"
---

# Planning a backup

- `scan_checkout` in `checkout.py` finds the files of one Checkout, without those of other
  Checkouts inside it. It stops at a nested repository and reports a `NestedPlace`, which
  `scan_with_nested` in `nested.py` then scans.
- Output for people is formatted in `report.py`, `summary_report.py` and `archive_report.py`,
  and the documents of an Archive in `archive_documents.py`. What the text and the JSON output
  both need, such as an order or a sum, belongs to `Plan` or `Preview`.
- `equal_problems.py` shows problems and notes that differ only in their place once, in the output
  of every command and in `NOT-INCLUDED.md`. JSON output and the manifest have each of them. In
  git's messages, only the path of the place itself and full object ids don't count as a
  difference, and `NOT-INCLUDED.md` still has every such message in full. Messages and paths can
  come from an Archive, so don't build patterns from them.
- `find_only_here` in `only_here.py` finds facts about unpushed work for `preview`. A failure there
  makes a value unknown and is no problem of the plan. What it counts as only in a reflog has to
  agree with what `save_state` in `state_saver.py` saves, so both use `state_files` and
  `object_names`. git takes an unreadable reflog for an empty one, so `_count_files` opens each.
- Built-in ignores never hide tracked files, or untracked files that git doesn't ignore. A
  directory with a built-in ignore is entered only if it holds such files (`keeps` in
  `_GitView`), so a large `node_modules` costs one directory listing.
- `built_in_reason` names the condition of the built-in ignore `target`. A reason must depend on
  the pattern alone, because the JSON output counts Ignored paths by `Assignment`.
  `is_built_in_pattern` leaves `target` out, so that converting an old ignore file keeps its line.
- A file git doesn't mention counts as untracked, so that it is saved.
- `git status` calls a file unchanged if git would store the same content, although a checkout
  might write other bytes, such as other line endings. `Conversions` in `conversions.py` finds
  those, and they are copied (`GitState.CONVERTED`). It asks git only about files that
  attributes or settings can concern, so that `preview` stays fast in a large repository.
- `_add_emptiness` in `plan.py` finds a plan without content, for which `keep` deletes nothing.
- `is_git_name` in `git_names.py` covers names that some system takes for `.git`. A scan
  reports them as a problem, because `restore` leaves them out.
- The codes in `_AFTER_SUBJECT` have messages that start with what they are about, up to a fixed
  separator, which Archives of older versions have too.
- `explain_path` in `explain.py` runs `scan_checkout` with `within`, so that it can't disagree
  with a plan. `within` also enters Ignored directories that a full scan skips.
