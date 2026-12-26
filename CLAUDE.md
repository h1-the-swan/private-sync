## Project

private-sync backs up a Project (a git repository with its history and all linked worktrees,
or a plain directory) as dated, encrypted Archives on a Target. Content is chosen by Layer,
up to a Cut-off. `README.md` describes the behaviour for users. `CONTEXT.md` is the
glossary; use its terms in names, output and docs. `docs/adr/` records the design decisions:
content is chosen by Layer, backups are Archives encrypted with `age`, and Repo Folders are
keyed by Machine and home-relative path.

Checks, from the repo root: `python -m pytest`, `python -m ruff check .`,
`python -m black --check .`. Tests that need an external program such as `git` use the real
binary in `tmp_path` and skip if it's missing.

## Constraints and gotchas

### Invariants every change must keep

1. **Nothing is written into a source Project**, including its `.git`. Temporary files go in
   a private directory under the user's cache directory.
2. **`preview` and `explain` change nothing** in the Project, the Target or the config. They
   don't contact a network, and they work before any config or key exists.
3. **Every file that isn't Ignored is in exactly one Layer, and Layers are included whole**
   (ADR 0004). A maximum size fails the run before anything is written to the Target. It
   never drops content.
4. **The same files, git state and Rules give the same plan.** Modification times may be
   reported but never affect it. Changing how files are assigned means raising the version
   number of the assignment rules.
5. **One Repo Folder, one Project from one Machine** (ADR 0003). Two different Projects must
   never resolve to the same Repo Folder. The known exceptions are listed under "Discovery
   and Repo Folders" below.
6. **A file with an Archive's name is a finished Archive** (ADR 0005). Write to a temporary
   name on the Target, check every step, then rename. Never reuse a name. Delete old Archives
   only when the user set a number to keep, and only after a new one finished with exit
   code 0. The Target directory must already exist.
7. **Only post-quantum `age` keys (`age1pq1...`) are accepted** (ADR 0005), in tests too,
   except to test that others are refused. An unencrypted Archive needs `encrypt = false` in
   the config. The config never holds a secret, and all encryption stays in one module.
8. **An Archive can be opened with `age` and `tar` alone**, and explains how to restore it
   and what it leaves out.
9. **Problems are never silent.** Exit code 0 means everything asked for was saved, 1 means
   an Archive was saved with a problem, and 2 means nothing was saved.
10. **Keep runtime dependencies minimal.** Prefer the standard library, and ask before adding
    a dependency. Dev dependencies stay pytest, black and ruff.
11. **JSON output validates** against its schema in `schemas/`. There is no `jsonschema`
    dependency, so tests use the small validator in `tests/json_schema.py`, which fails on
    any keyword it doesn't know. Adding a new schema keyword means extending that validator.
    Output never includes file contents, or credentials from remote URLs.

### Command line (`cli.py`)

- `replacement_message` in `old_usage.py` runs before argparse. It recognises the version 0.1
  form and removed options, also after a subcommand, and says what replaces them. Don't
  reuse a removed option's name.
- Commands are added in `main`, and the help lists a command only once it exists.
- `preview` exits with 1 when the plan has a problem, because a backup of it would.
  `explain` does so for a problem with its path, or if git fails. Warnings about size,
  databases and Rules don't change the exit code.

### Planning (`layers.py`, `checkout.py`, `plan.py`, `report.py`)

- `assign` in `layers.py` is a pure function from `FileFacts` to an `Assignment`. Raise
  `ASSIGNMENT_RULES_VERSION` when it, or the way its facts are found, changes a Layer.
- `resolve_project` in `project.py` turns a path into a Project with its Checkouts. See
  "Finding a Project's Checkouts" below.
- `scan_checkout` in `checkout.py` finds the files of one Checkout, without those of other
  Checkouts inside it. `plan_project` in `plan.py` combines Checkouts and the history
  estimate, and is what every command that needs to know a Project's content should use.
  Only `report.py` formats text.
- `preview_plan` in `preview.py` adds what only `preview` needs, as data with stable codes.
- Built-in ignores never hide tracked files, or untracked files that git doesn't ignore. A
  directory with a built-in ignore is entered only if it holds such files (`keeps` in
  `_GitView`), so a large `node_modules` costs one directory listing.
- A file git doesn't mention counts as untracked, so that it is saved.
- A nested repository or submodule is a problem in the scan. Its files go to `unsaved`, or
  are split by size where they are gitignored. Built-in ignores do apply in it, because its
  own git state isn't read.
- `explain_path` in `explain.py` runs `scan_checkout` with `within`, so that it can't disagree
  with a plan. `within` also enters Ignored directories that a full scan skips.
- A file name can hold any byte. Paths are `str` with surrogate escapes, as from
  `os.fsdecode`. Print them through `display_path` in `paths.py`.

### Rules (`rules.py`)

- `load_rules` reads the file in `Project.root`. `parse_rules` takes bytes from any source.
  `plan_project` accepts Rules in place of the Project's own.
- Patterns are translated from git's `wildmatch.c` and compared with bytes, including its
  quirks, such as `foo**/bar` matching `foobar`. `tests/test_rules.py` compares the result
  with `git check-ignore`. Matching is always case-sensitive, whatever `core.ignorecase` is,
  so that a plan doesn't depend on the machine.
- The last matching Rule wins, also below a directory another Rule or a built-in ignore
  matched, where git would stop. A scan enters an Ignored directory only if
  `Rules.may_include_below` says that a later Rule could put something in a Layer, or if it
  matched `never` and holds clean tracked files. Searching 100,000 ignored files for an
  unanchored Rule took 0.3 seconds.
- An `IgnoredPath` for a directory covers everything in it except the files the scan lists.
  Nothing else in it is listed, and nested repositories in it aren't looked at. Entering a
  directory because of a Rule must not change anything that no Rule matches.
- `FileFacts.rule` is the Rule that matches a file, even where it has no effect because the
  file is clean and tracked. Only the deciding Rule is recorded. `check_rules` in
  `rule_checks.py` compares the others with all paths, to tell a Rule that matches nothing
  from one that later Rules always override.
- A `never` Rule also silences problems with what it leaves out, such as an unreadable file or
  a nested repository.
- `conversion_message` in `old_ignore_file.py` stops the run if the directory the Rules are
  read from has a `.private-sync-ignore` and no Rules file. With both, the run continues with
  a note. `preview --rules` looks at neither.

### Estimates and suggestions (`preview.py` and the modules it uses)

- The estimate for a file depends only on its size and content, and those of all files are
  added up. That makes the saving of a suggestion exact: previewing again with the line
  added gives the numbers it names. Compressing similar files together would be more
  accurate, but would break this. `tests/test_preview_large_content.py` applies each
  suggestion.
- `sampling.py` compresses each sample with the 32 KB before it as a dictionary, because
  samples compressed on their own come out too large. More threads than it uses made it
  slower.
- `exact_pattern` in `rules.py` writes the pattern for one path. It gives up on names that
  can't be printed on a line. The pattern for a file also matches a directory with that name
  in another Checkout, so `CheckoutContents.matching` counts that too.
- Suggest `never` only if nothing in the item is unsaved. `is_unsaved` in `layers.py` also
  finds unsaved files that a Rule has moved, and `_reason_to_keep` in `large_items.py` covers
  places where git's state is unknown.
- A Rule that names a Layer for a directory also brings back what is Ignored in it.
  `_brought_back` measures that, or withholds the suggestion.
- SQLite files are recognised by signature and never opened as databases, because that can
  create files beside them. `find_databases` searches only part of an Ignored directory, so
  that a large `node_modules` stays cheap.

### Finding a Project's Checkouts (`project.py`)

- `Project.root` identifies a Project: the main checkout, or the path `git worktree list`
  gives a bare repository. That is the bare directory itself, but for a bare `.git` it is
  the directory that holds it.
- Worktrees are read from `<git directory>/worktrees/<name>/`, because `git worktree list`
  doesn't give their names. `<name>` can differ from the worktree's directory name.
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

### Discovery and Repo Folders

- `discover_repos` in `discovery.py` checks a child for `.git` before applying
  `ignored_directory` from `built_in_ignores.py`, so a repository named `build` or `env` is
  still found. It stops at the first `.git` on each path and never descends into symlinked
  directories. A symlink to a repository counts, deduplicated on its resolved path.
- `repo_folder` in `repo_folder.py` also rejects `$HOME` itself (its folder would be the
  whole Machine folder), anything under `~/_root` (compared case-insensitively) and the
  filesystem root.
- Known and accepted: Repo Folders don't include the OS user, and a case-insensitive Target
  merges paths that differ only in case. The README tells users how to avoid both.
- A Project inside another Project's directory gets a Repo Folder inside the other's. Code
  that lists or deletes Archives must look only at the files directly in its own folder.

### Running git (`git_status.py`)

- A directory counts as a git repository only when `<directory>/.git` exists (`is_repo` in
  `discovery.py`). A plain directory inside some parent repository (a dotfiles repo at
  `$HOME`, say) is treated as a plain directory, with no warning. A `.git` that git rejects
  makes `run_git` raise `GitError`, which must be reported as a problem.
- Run git through `run_git`. It passes `--no-optional-locks` so `git status` doesn't write
  the index, turns off `core.fsmonitor`, whose daemon or hook can write into `.git`, and
  blocks every transport, because a partial clone fetches missing objects on demand. It
  removes `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and `GIT_COMMON_DIR` from the
  environment so running from a git hook queries the right repo.
- git still runs the repository's own filters (`filter.<name>.clean`) when it has to compare
  a file's content. What such a program writes is outside private-sync's control.
- git skips a damaged `.git` directory and uses a parent repository instead.
  `check_checkout` turns that into a `GitError`, so call it before other commands.
- `git status` doesn't report edits to files flagged `skip-worktree` or `assume-unchanged`.
  `hidden_edits` finds them.
- private-sync never fetches, so what it knows about a remote comes from the local
  remote-tracking refs. After a force-push that moved the remote backwards, commits can be
  wrongly counted as being on the remote.
- `git status` reports a nested repository as one entry. `git_status` leaves out changes in
  submodules, because a damaged submodule would make it fail for the outer repository.
  Submodules are found through `index_entries`.

## Agent skills

### Issue tracker

Issues live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
