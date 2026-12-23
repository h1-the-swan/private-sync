## Project

private-sync mirrors each Repo's working tree into a Repo Folder on a Target, under a Size
Budget, Trimming Committed Content before Uncommitted Content. `README.md` describes the
behaviour for users. `CONTEXT.md` is the glossary; use its terms in names, output and
docs. `docs/adr/` records the design decisions: Uncommitted Content is Trimmed last, the
Target is a strict mirror, and Repo Folders are keyed by Machine and home-relative path.

Checks, from the repo root: `python -m pytest`, `python -m ruff check .`,
`python -m black --check .`. Tests that need `git` or `rsync` use the real binaries in
`tmp_path` and skip if they're missing.

## Constraints and gotchas

### Invariants every change must keep

1. **rsync compatibility.** The command must work with macOS's stock rsync 2.6.9 and with
   openrsync (newer macOS), neither of which can be tested on a Linux machine. No
   `--protect-args`, no `--mkpath`. Check any new rsync option against both projects'
   docs, and if support can't be confirmed, say so and ask the user to test it on a Mac.
2. **Nothing is written into a source Repo**, apart from the `.private-sync-ignore` that
   `--init-ignore` creates on request. The Summary and `rsync-excludes.txt` live in the
   Repo Folder's `.private-sync/` on the Target.
3. **One Repo Folder, one Repo from one Machine** (ADR 0003). Two different Repos must
   never resolve to the same Repo Folder. The known exceptions, which the README warns
   about, are listed under "Discovery and Repo Folders" below.
4. **Hard Limits are never exceeded**, and the included total never exceeds the Size
   Budget. In All-or-Nothing Mode an over-budget Repo is skipped entirely instead.
5. **Uncommitted Content is never Trimmed while any Committed Content is still
   included** (ADR 0001).
6. **`--print-rsync-command` changes nothing on disk** in the Target or the source Repo.
7. **Standard library only** at runtime. Dev dependencies stay pytest, black and ruff.
8. **Summary JSON validates** against `schemas/private-sync-summary.schema.json`. There
   is no `jsonschema` dependency, so `tests/test_summary_schema.py` carries a small
   validator that fails on any keyword it doesn't know. Adding a new schema keyword
   means extending that validator.

### rsync excludes (`syncer.py`)

- Every Exclusion is written as a path anchored at the Repo root (`/path`). A directory
  gets a trailing `/`, except a symlink to a directory, which `rsync -a` sends as a
  symlink and a `dir/` pattern wouldn't match.
- rsync treats `\` as an escape only when the pattern also contains `*`, `?` or `[`.
  `exclude_pattern` therefore escapes `\ * ? [` only when a wildcard character is
  present, and otherwise leaves the path literal.
- The fixed lines are `/.git` and `/.private-sync` with no trailing slash, so they also
  cover a worktree's or submodule's `.git` file and a stray `.private-sync` file.
  `_collect_scan_data` in `planner.py` mirrors this: it always skips the root
  `.private-sync`, and it skips the root `.git` when no Ignore Rule matches it (a match
  records it as Ignored, as usual). Either way, bytes rsync never copies don't count
  against the Size Budget.
  Nested `.git` directories are excluded only by the Ignore Rules, so a custom
  `.private-sync-ignore` without `dir:.git` syncs them.
- The Target is a strict mirror: `--delete --delete-excluded`, with
  `--filter=P /.private-sync/` protecting the metadata directory. rsync never removes
  stale files in a protected directory, so the CLI deletes an old `summary.json` itself
  when `--summary-json` is off.
- openrsync ignores every filter rule when deleting with `--delete-excluded` (see the
  `del_excl` checks in its `flist.c` and `uploader.c`), so it deletes `.private-sync/`
  anyway. `run_sync` therefore keeps the directory's files in memory and restores any
  that are missing after rsync exits. If private-sync is killed in between, they stay
  missing until the next run.
- `scripts/check_rsync_compat.py` checks all of this against the local rsync. Run it on
  a Mac after changing the rsync command or the excludes.
- rsync creates only the last level of the destination, so the CLI's print-only output
  includes a `mkdir -p` for the Repo Folder.

### Discovery and Repo Folders

- `discover_repos` in `planner.py` checks a child for `.git` before applying
  `DEFAULT_IGNORE_DIR_PATTERNS`, so a Repo named `build` or `env` is still found. It
  stops at the first `.git` on each path and never descends into symlinked directories.
  A symlink to a Repo counts, deduplicated on its resolved path.
- `repo_folder` in `repo_folder.py` also rejects `$HOME` itself (its folder would be the
  whole Machine folder, which the strict mirror would wipe), anything under `~/_root`
  (compared case-insensitively) and the filesystem root.
  The CLI resolves every Repo Folder before syncing anything, so a bad `--machine` or
  Repo fails the run before any copying.
- Known and accepted: Repo Folders don't include the OS user; nested Repos synced as
  separate single-repo runs get overlapping folders; a case-insensitive Target merges
  paths that differ only in case. The README tells users how to avoid each.

### Uncommitted Content (`git_status.py`)

- A Repo counts as a git repository only when `<repo>/.git` exists. A plain directory
  inside some parent repository (a dotfiles repo at `$HOME`, say) is all Uncommitted
  Content with no warning. A `.git` that git rejects gives the warning.
- git runs with `--no-optional-locks` so `git status` doesn't write the index, and with
  `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and `GIT_COMMON_DIR` removed so running
  from a git hook queries the right repo.
- Unpushed Commits come from the local `@{upstream}` ref. private-sync never fetches, so
  after a force-push that moved the remote backwards, files can be classed as Committed
  wrongly.
- A submodule or nested repository that git reports as one entry makes everything under
  it Uncommitted. A clean submodule counts as Committed.

### Trimming (`build_sync_plan` in `planner.py`)

- Once anything is Trimmed, Soft Limit recovery can never add a file back: the leftover
  budget is smaller than the last Trimmed file, and every Oversized file is larger than
  that. Recovery only matters when nothing was Trimmed.
- Recovery runs per group, Uncommitted first. An Uncommitted file that doesn't fit ends
  the Uncommitted group, but smaller Committed files can still be recovered after it.
  So an Oversized Uncommitted file can be left out while Committed Content is included.
  This is intentional. Invariant 5 still holds: it is about Trimming, and the
  Soft Limit split happens before Trimming.
- Ties in Trimming order are broken by path, so plans are deterministic.
- The parameter `bypass_size_exclusions` predates the All-or-Nothing Mode name. Rename
  it if you're changing that code anyway.

### CLI (`cli.py`)

- The Summary is written before rsync runs, so a failed rsync leaves a Summary that
  describes the intended state.
- A Repo skipped in All-or-Nothing Mode isn't touched on the Target, so its Repo Folder
  keeps the previous run's files and Summary. The exit code is the last non-zero rsync
  code if there was one, otherwise 1 if any Repo was skipped.
- Printed commands are rendered with `shlex.join`, and the `mkdir -p` line with
  `shlex.quote`. The README tells users they can run them, so they must stay POSIX
  shell-safe.

## Agent skills

### Issue tracker

Issues live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
