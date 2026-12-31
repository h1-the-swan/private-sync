## Project

private-sync backs up a Project (a git repository with its history and all linked worktrees,
or a plain directory) as dated, encrypted Archives on a Target. Content is chosen by Layer,
up to a Cut-off. `README.md` describes the behaviour for users. `CONTEXT.md` is the
glossary; use its terms in names, output and docs. `docs/adr/` records the design decisions:
content is chosen by Layer, backups are Archives encrypted with `age`, and Repo Folders are
keyed by Machine and home-relative path.

Checks, from the repo root: `python -m pytest`, `python -m ruff check .`,
`python -m black --check .`. Tests that need an external program such as `git` use the real
binary in `tmp_path` and skip if it's missing. Nothing has been run on macOS yet, and the README
says so.

After changing behaviour, run the commands that the README shows for it on a synthetic Project.
The output of `compare` refers to the README's section "Compare", so keep that heading.

## Invariants every change must keep

1. **Nothing is written into a source Project**, including its `.git`. Temporary files go in
   a private directory under the user's cache directory, and those of a restore in the directory
   that it creates. The one known exception is the time of a shared index (see
   `.claude/rules/running-git.md`).
2. **`preview` and `explain` change nothing** in the Project, the Target or the config. They
   don't contact a network, and they work before any config or key exists.
3. **Every file that isn't Ignored is in exactly one Layer, and Layers are included whole**
   (ADR 0004). A maximum size fails the run before anything is written to the Target. It
   never drops content.
4. **The same files, git state and Rules give the same plan.** Modification times may be
   reported but never affect it. Raise `ASSIGNMENT_RULES_VERSION` in `layers.py` when `assign`, or
   the way its facts are found, changes a Layer.
5. **One Repo Folder, one Project from one Machine** (ADR 0003). Two different Projects must
   never resolve to the same Repo Folder. The known exceptions are in
   `.claude/rules/projects-and-discovery.md`.
6. **A file with an Archive's name is a finished Archive** (ADR 0005). Write to a temporary
   name on the Target, check every step, then rename. Never reuse a name. Delete old Archives
   only when the user set a number to keep, and only after a new one that has content finished
   with exit code 0. The Target directory must already exist.
7. **Only post-quantum `age` keys (`age1pq1...`) are accepted** (ADR 0005), in tests too,
   except to test that others are refused. An unencrypted Archive needs `encrypt = false` in
   the config. The config never holds a secret, and all encryption stays in one module.
8. **An Archive can be opened with `age` and `tar` alone**, and explains how to restore it
   and what it leaves out.
9. **Problems are never silent.** Exit code 0 means everything asked for was saved, 1 means
   an Archive was saved with a problem, and 2 means nothing was saved. A run over several
   Projects returns the highest code of them all. For `verify`, `restore` and
   `compare`, 1 means that it was done, with a problem from then or now. Finding differences
   isn't a problem.
10. **Keep runtime dependencies minimal.** Prefer the standard library, and ask before adding
    a dependency. Dev dependencies stay pytest, black and ruff.
11. **JSON output validates** against its schema in `schemas/`. Output never includes file
    contents, or credentials from remote URLs.

## Conventions in every module

- **Content of a Project.** `resolve_project` in `project.py` turns a path into a Project with its
  Checkouts, and `plan_project` in `plan.py` says what a backup of it holds. Every command that
  needs to know a Project's content uses them.
- **Nested Repositories** go through the same code as the Project around them. Code for a
  repository should work on any of them, and totals must cover `(plan, *plan.nested)`.
- **git** runs only through `run_git` in `git_status.py`, which blocks the network and
  much of what makes git write. The rest depends on the command: one that looks at the index of a
  source needs `reads_index`, and one that compares files needs `without_filters` in `settings`.
  Read `.claude/rules/running-git.md` before you add a git command anywhere.
- **An Archive is untrusted input**, because `age` doesn't show who made it. Read one through
  `open_archive` in `checked_archive.py`, and give `run_git` the argument `isolated=True` for
  everything that git does with its content.
- **Names and text for people.** A file name can hold any byte, so paths are `str` with surrogate
  escapes, as from `os.fsdecode`. Print a path through `display_path` in `paths.py`, and text from
  an Archive through `printable`. A path in a command goes through `shell_word`, and in a script
  through `script_word` and `script_lines`, which work in any POSIX shell.
- **Messages** start with what they mean for the backup, and end with git's own text. They have to
  be true for `preview` and for every Cut-off.
- **Stable codes.** Pass a constant to `Notice` and the other classes that take a code, and
  describe it in `schemas/private-sync-output.schema.json`, also if only an Archive's manifest uses
  it. `tests/test_codes.py` finds the codes in the source.

## Constraints of each area

The files in `.claude/rules/` have the constraints and git quirks that the code alone doesn't show.
Claude Code loads one when you read or edit a module it names. Read it yourself before you plan or
review a change in its area, add a module, or edit through the shell.

| Area | File in `.claude/rules/` |
| --- | --- |
| Arguments, exit codes, signals, `--multi-project` runs | `command-line.md` |
| Assigning files to Layers, scans, plans, output for people | `planning.md` |
| `.private-sync-rules`: matching, precedence, the old ignore file | `rules.md` |
| Size estimates, suggested Rules, warnings about databases and symlinks | `estimates-and-suggestions.md` |
| `--json` and the schemas | `json-output.md` |
| `age`, keys, the config file | `encryption-and-config.md` |
| `backup`: Target, `.partial` files, locks, tar, bundles, deleting old Archives | `writing-archives.md` |
| Shallow, partial and damaged repositories, `only_unpushed_commits` | `incomplete-and-damaged-repositories.md` |
| Submodules and clones inside a Project | `nested-repositories.md` |
| Git LFS and git-crypt | `lfs-and-git-crypt.md` |
| Index, stashes, operations in progress, git settings: saving and restoring | `git-state.md` |
| `verify` and `restore`, anything that handles content of an Archive | `reading-archives.md` |
| `compare` | `comparing.md` |
| Finding Projects and worktrees, Repo Folders | `projects-and-discovery.md` |
| Any git command, the sparse index | `running-git.md` |

Put a new constraint in the file of its area, and add a new module to the `paths` of that file. This
file is only for what any change can break.

## Agent skills

### Issue tracker

Issues live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
