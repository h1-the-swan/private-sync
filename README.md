# private-sync

`private-sync` is a command-line tool for syncing repository data to external drives or
cloud-backed folders while keeping sync payloads small. It includes files that are not
committed to version control and trims large content automatically.

## Why Use It

- Back up private and local-only files with the rest of your repo: untracked and
  gitignored files, uncommitted edits, and files changed in commits you haven't pushed.
- Keep synced data under a target size (default 50MB per repo). When something has to
  go, files already on your git remote go first.
- Track excluded files/directories for transparency and repeatability.
- Re-run safely into existing destination directories.

## How It Works

For each repository, `private-sync`:

1. Scans the files, skipping anything matched by the ignore rules.
2. Asks `git` which files are Uncommitted Content, meaning they exist only on this
   machine: untracked and gitignored files, tracked files with uncommitted changes, and
   files changed by commits the branch's upstream doesn't have. If the branch has no
   upstream, or HEAD is detached, every file in the history counts. Everything else is
   Committed Content. A directory without `.git` is all Uncommitted Content. If `git`
   fails, everything is treated as Uncommitted Content and the summary records a
   warning.
3. Excludes files larger than the per-file limit (Oversized).
4. If the rest is still over `--max-total-mb`, excludes files one by one until it fits
   (Trimmed): Committed Content first, largest first, and only then Uncommitted
   Content, again largest first. Many small files are kept in preference to a few
   large ones.
5. If you didn't set `--max-file-mb`, the per-file limit is only a starting point.
   Oversized Uncommitted Content is added back, smallest first, for as long as each file
   still fits, and then Oversized Committed Content the same way. A limit you set with
   `--max-file-mb` is never exceeded.
6. Writes metadata under `.private-sync/` in the source repository.
7. Runs `rsync` with generated excludes.

## Metadata Output

Each source repository gets a `.private-sync/` directory containing:

- `summary.txt`: Scan results, thresholds, totals, and all exclusions with reasons.
- `rsync-excludes.txt`: Excludes passed to `rsync` for that run.
- `summary.json` (optional): JSON summary for tooling when `--summary-json` is used.

Every exclusion falls into one of three categories, and both summaries list them in
separate sections:

- **Ignored**: matched an ignore rule. The entry records whether the rule came from the
  defaults or from `.private-sync-ignore`, and which pattern matched (with any `dir:` or
  `file:` prefix and trailing `/` removed). Ignored paths are
  never measured, so their size shows as `-` in `summary.txt` and `null` in
  `summary.json`.
- **Oversized**: a file larger than the per-file limit. Directories are never excluded by
  size; only the files in them are.
- **Trimmed**: left out to bring the repository's included total within `--max-total-mb`.

`summary.txt` has `[ignored]`, `[oversized]` and `[trimmed]` sections and an
`ignored_count`, `oversized_count` and `trimmed_count` alongside `excluded_count`. Each
entry line holds the path type, `uncommitted` or `committed` (`-` for Ignored entries),
the size in bytes and in human-readable form, the path and the reason, separated by tabs.
A `git_warning` line holds the warning if `git` failed, and is empty otherwise.

`summary.json` (schema version `2.0`) has `ignored`, `oversized` and `trimmed` arrays,
plus a flat `exclusions` array holding all of them. Each entry has `path`, `category`,
`path_type` (`file` or `directory`), `size_bytes`, `human_size`, `reason`, `content`
(`uncommitted` or `committed` for Oversized and Trimmed entries), and, for Ignored
entries, `rule_source` and `pattern`. Fields that don't apply are `null`. The top-level
`git_warning` is `null` unless `git` failed.

## Default Ignore Rules

By default, scan planning skips common dependency/build/cache directories and junk files.
Skipped entries are still recorded in the summary as Ignored exclusions, with the rule
that matched.

`.private-sync/` is not part of the default ignore list.

Current default ignore rules are defined in:

- `private_sync/defaults.py`

Directory patterns include:

- `.git`
- `.venv*`, `venv`, `env`
- `node_modules`
- `__pycache__`
- `.mypy_cache`, `.pytest_cache`, `.ruff_cache`
- `.tox`, `.nox`
- `.idea`, `.vscode`
- `dist`, `build`

File patterns include:

- `.git` (the gitlink file in a worktree or submodule)
- `*.pyc`, `*.pyo`, `*.pyd`
- `*.so`, `*.dylib`
- `.DS_Store`, `Thumbs.db`
- `*.swp`, `*.swo`

## Per-Repo Ignore Override

To override defaults in one repository, create a `.private-sync-ignore` file in the
repo root.

When this file exists, it replaces built-in defaults for that repo.

Supported line formats:

- `dir:<pattern>` for directory patterns
- `file:<pattern>` for file patterns
- `<pattern>/` shorthand for a directory pattern
- `<pattern>` applies to both directory and file matching

Example:

```text
# Ignore cache directories and local export files
cache/
dir:tmp-*
file:*.local.json
```

### Initialize an Ignore File

Generate a starter `.private-sync-ignore` file populated with the current built-in
defaults:

```bash
private-sync /path/to/repo --init-ignore
```

If no source path is provided, `--init-ignore` uses the current working directory.

## Installation (Editable)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Usage

### Single Repository

```bash
private-sync /path/to/repo /path/to/target
```

### Multiple Repositories

`--multi-repo` treats source as a Repos Root and searches it for repositories
(directories containing `.git`) at any depth. The search stops at the first `.git` on
each path, so a repository nested inside another is synced only as part of the outer one.
It also skips the default ignored directories (`node_modules`, `.venv`, `build` and so
on), so vendored repositories there are not picked up. A repository whose own name matches
one of those patterns is still found. If source itself contains `.git`, the run stops
with an error; sync it without `--multi-repo` instead.

```bash
private-sync /path/to/repos-root /path/to/target --multi-repo
```

### Print rsync Command Only

Use this mode to preview what would run without performing sync.

```bash
private-sync /path/to/repo /path/to/target --print-rsync-command
```

### Human-Readable Output

Summary output (`summary.txt` and `summary.json`) always includes human-readable size
fields (e.g. `human_total_scanned`) alongside the raw byte counts. `--human-readable`
additionally passes `--human-readable` to `rsync` itself, for human-readable stats
output.

```bash
private-sync /path/to/repo /path/to/target --human-readable
```

### JSON Summary Export

Write an additional machine-readable summary file:

```bash
private-sync /path/to/repo /path/to/target --summary-json
```

Schema location:

- `schemas/private-sync-summary.schema.json`

### Verbose Logging

Use verbosity flags to control logging detail:

- `-v`: info-level logs
- `-vv`: debug-level logs
- `-vvv`: debug-level logs (same level, more call sites visible)

Example:

```bash
private-sync /path/to/repo /path/to/target -vv --summary-json
```

## Threshold Options

- `--max-total-mb` (default: `50`): Maximum included bytes per repository.
- `--max-file-mb` (optional): Per-file limit that is never exceeded. Without it, the
  per-file limit is 10% of `--max-total-mb` (at least 5MB), and Oversized files are added
  back afterwards while they fit.
- `--no-size-exclusions` (optional): Skip size-based exclusion and
  trimming. Everything surviving pattern-based ignores (`.git`, `node_modules`,
  `.private-sync-ignore`, etc.) is synced as-is if it fits under `--max-total-mb`. If it
  does not fit, private-sync prints a report of the largest files/directories — plus a
  rough estimated compressed size (see below) — and aborts without syncing (in
  multi-repo mode, the whole run stops at the first oversized repo).

When the oversized report is shown, it also includes `estimated_compressed_bytes`: a
heuristic guess at the size if the tree were gzipped, based on each file's extension
(already-compressed formats like `.jar`/`.parquet`/images barely shrink; text formats
like `.txt`/`.csv`/`.json` are assumed to compress well; anything else gets a middling
estimate). This is a rough planning aid, not a substitute for actually compressing the
data.

## rsync Behavior

The generated command uses broadly compatible options:

- `-a`
- `--delete`
- `--stats`
- `--exclude-from=<repo>/.private-sync/rsync-excludes.txt`

`--protect-args` is intentionally not used to maintain compatibility with default macOS
`rsync` versions that do not support it.

## Development

```bash
python -m black .
python -m ruff check .
python -m pytest
```

## Notes

- Source must be a directory.
- In single-repo mode, source is synced as-is, whether or not it is a git repository.
- In multi-repo mode, at least one repository (containing `.git`) must be found below
  source, and source must not be a repository itself.
- With `--no-size-exclusions`, an oversized repo aborts the entire run (including any
  remaining repos in multi-repo mode) instead of syncing a partial/trimmed tree.
