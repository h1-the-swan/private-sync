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

## Constraints and gotchas

### Invariants every change must keep

1. **Nothing is written into a source Project**, including its `.git`. Temporary files go in
   a private directory under the user's cache directory, and those of a restore in the directory
   that it creates. The one known exception is the time of a shared index (see "Running git").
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
11. **JSON output validates** against its schema in `schemas/`. There is no `jsonschema`
    dependency, so tests use the small validator in `tests/json_schema.py`, which fails on
    any keyword it doesn't know. Adding a new schema keyword means extending that validator.
    Output never includes file contents, or credentials from remote URLs.

### Command line (`cli.py`)

- `replacement_message` in `old_usage.py` runs before argparse. It recognises the version 0.1
  form and removed options, also after a subcommand, and says what replaces them. Don't
  reuse a removed option's name.
- Commands are added in `_parse_arguments`, and the help lists a command only once it exists.
- With `--json`, `_report_as_json` prints exactly one document, whatever goes wrong.
  `_Parser.error` raises `_UsageError` so that this covers argparse too. A command returns
  a `_Report` and doesn't print, so an error can't follow half a document.
- An error that stops `preview` or `explain` is a `CodedError` from `errors.py`.
- `_describe` puts error messages through `without_keys` in `encryption.py`, because they may
  quote the config or `age`. A private key must never be shown, and a public one only by `keygen`.
- An uncaught exception makes Python exit with 1, which stands for work that has a problem.
  Every command goes through `_guarded`, which catches all of them and returns 2. Render a
  result with `_render`, so that an error there isn't reported as one of the work. Output that
  can't be printed never changes the exit code.
- `stop_signals` turns SIGTERM and SIGHUP into `Stopped`, a `BaseException`, so that the
  usual cleaning up happens. `create_backup` calls `before_finishing` just before the Archive
  gets its name. From then on a signal, Ctrl-C included, is only recorded in
  `StopSignals.received`, which code that goes on to more work has to check, as deleting old
  Archives does through `should_stop`.
- Python drops an exception that a signal handler raises while it finalizes an object, so
  `stop_signals` collects garbage from earlier work first.
- With `--multi-project`, `work_on_each` in `several_projects.py` uses a new `stop_signals` for
  each Project and checks `received` before the next. It catches every exception, so that one
  Project can't stop the others. `prepare_target` and `find_projects` come first and check
  what affects all of them.
- A backup is counted as saved whatever happens while it is described, and only totals are
  kept of each Project, because plans can be large.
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
- Output for people is formatted in `report.py`, `summary_report.py` and `archive_report.py`,
  and the documents of an Archive in `archive_documents.py`. What the text and the JSON output
  both need, such as an order or a sum, belongs to `Plan` or `Preview`.
- `equal_problems.py` shows problems and notes that differ only in their place once, in the output
  of every command and in `NOT-INCLUDED.md`. JSON output and the manifest have each of them. In
  git's messages, only the path of the place itself and full object ids don't count as a
  difference, and `NOT-INCLUDED.md` still has every such message in full. Messages and paths can
  come from an Archive, so don't build patterns from them.
- Start a message with what it means for the backup, and end it with git's own text. It has to be
  true for `preview` and for every Cut-off. The codes in `_AFTER_SUBJECT` have messages that start
  with what they are about, up to a fixed separator, which Archives of older versions have too.
- `preview_plan` in `preview.py` adds what only `preview` needs, as data with stable codes.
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
- `scan_checkout` stops at a nested repository and reports a `NestedPlace`. See "Nested
  repositories" below.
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
  Nothing else in it is listed, apart from nested repositories. Entering a directory because
  of a Rule must not change anything that no Rule matches.
- `FileFacts.rule` is the Rule that matches a file, even where it has no effect because the
  file is clean and tracked. Only the deciding Rule is recorded. `check_rules` in
  `rule_checks.py` compares the others with all paths, to tell a Rule that matches nothing
  from one that later Rules always override.
- A `never` Rule also silences problems with what it leaves out, such as an unreadable file. A
  nested repository that it leaves out is counted in the output and listed in
  `NOT-INCLUDED.md`, without a look at whether it has work of its own.
- `conversion_message` in `old_ignore_file.py` stops the run if the directory the Rules are
  read from has a `.private-sync-ignore` and no Rules file. With both, the run continues with
  a note. `preview --rules` looks at neither.

### Estimates and suggestions (`preview.py` and the modules it uses)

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

### JSON output (`json_output.py`, `file_facts.py`)

- `schemas/private-sync-output.schema.json` covers every document and errors, and is the one
  place that describes the stable codes, including those only an Archive's manifest uses.
  `tests/test_codes.py` finds the codes in the source, so pass a constant to `Notice` and the
  other classes that take one, and describe a new code in the schema.
- The content is in a field named by `document`. `previews`, for several Projects, holds the
  same `preview` as the document for one. It is printed with exit code 2 if a Project failed.
  Everywhere else that code comes with an `error` document.
- Write every path, pattern and name through `portable_path`, and every message through
  `_message`. A document must not hold lone surrogates, which many JSON parsers replace. The
  manifest does hold them, in place of bytes that aren't UTF-8.
- Every list needs an order that doesn't depend on the file system, and a long one goes
  through `_cut`, which says how many are left out.
- `gitignore_rules` in `git_status.py` runs `git check-ignore` once for each Checkout, with
  all paths. `git check-ignore -v` also reports lines that bring a path back.
- `ScannedFile.modified_ns` is only for information, and is left out of comparisons.

### Encryption and config (`encryption.py`, `config.py`)

- Only `encryption.py` knows that the tool is `age`. That includes its file suffix, the
  command in the restore instructions and what counts as a valid key.
- `age` exits with 0 even if it received only part of the input. `encrypting` compares the
  size of its output with what the file format prescribes for the number of bytes written.
- Keys reach `age` through a pipe, because arguments show up in the process list. `age`
  encrypts without a `PATH`, so it can't use a plugin.
- `age-keygen` makes post-quantum keys by default only since 1.4.0, so `-pq` is passed.
- A version that can't be read, such as `(devel)`, is accepted. `check_encryption` tries the
  key before anything is written.
- The whole config must be valid, not only the Target in use. A setting that isn't known is an
  error, so add a new one to `_SETTINGS` or `_TARGET_SETTINGS`.

### Writing an Archive (`backup.py`, `archive.py`, `git_history.py`)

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
  `_SIZE_BESIDE_CONTENT`, which the estimates of `preview` leave out. An estimate that fails means
  no warning.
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

### Repositories without a bundle of all commits (`object_files.py`, `git_directory_copy.py`, `damaged_repository.py`, `unpushed_history.py`)

- `HistoryForm` in `history.py` says how a plan saves the history, and `_add_history` in
  `plan.py` chooses it, so that every command agrees. If git then fails while `backup` saves
  it, `_save_usable_history` plans once more, because the repository may just have changed.
  After that it counts as one that git can't use. A full cache isn't damage
  (`_is_about_repository`).
- For a shallow or partial clone, `save_object_files` copies the packs and loose objects, and
  all else is saved as usual. `object_directories` follows `objects/info/alternates`, so a
  clone made with `--shared` is complete in the Archive.
- In a partial clone, asking for a missing object makes git fetch, and die as it may not. Use
  `all_objects`, and `MAY_LACK_OBJECTS` for `rev-list` and `fsck`. Older versions of git don't
  know `GIT_NO_LAZY_FETCH`, so `GIT_ALLOW_PROTOCOL` is what counts. Reading a bundle needs
  `allow_files`.
- A treeless clone can lack the tree of any pushed commit, and git calls `^<commit>^{tree}` a
  bad revision then. `without_trees` in `unpushed_history.py` names only trees that are there.
  `pack-objects` looks for the tree of a commit too, unless it gets `--missing=allow-promisor`.
- If git can't use a repository, nothing may rely on what it says about a single Checkout:
  `scan_checkout` gets `without_git`, and `resolve_project` reads the files itself, so that the
  Project has the same root as when it was intact. `_tracked_files` in `checkout.py` does ask for
  the names in the index, only so that a built-in ignore doesn't hide them. It can't do that for a
  sparse index.
- git can fail on the history of a nested repository after its files were assigned as if they
  were in the Archive. `_errors_after_scan` in `plan.py` finds that, and `plan_project` then plans
  once more.
- `rebuild_damaged` first takes every symlink out of a copied git directory, so that no path
  below it leads elsewhere. Then it takes only what git reads as data out of it, and git
  writes the index anew, because it checks paths only then. The rest is set aside, and `HEAD`
  files there get another name, or git would take the git directory of a submodule for a
  repository.
- A bundle of unpushed commits leaves out refs that lead to nothing else, so
  `git/packed-refs` has all of them, and `needed_commits` compares the two. `BaseMissing` means
  that the repository given for the rest lacks something. The source of truth is the user's
  config (`load_project_settings`). Never read such a setting from the Project.

### Nested repositories (`nested.py`, `unpushed_objects.py`, `missing_content.py`)

- A nested repository is a `Project` with Checkouts and a `NestedPlan`, and goes through the
  same code as the outer one: `Plan`, `SavedRepository`, `Manifest` and `CheckedArchive` have a
  list of nested ones. Code for a repository should work on any of them, and totals must
  cover `(plan, *plan.nested)`.
- `scan_with_nested` puts the files of nested repositories into the scan of the outer
  Checkout, with their paths there. So Rules, estimates, `main/` in an Archive, `--only` and
  the documents need no special case for files. `Manifest.directory` is where the rest is.
- The Checkouts found inside a Project are put together by git directory. The same submodule
  in two worktrees of the Project has two git directories, below `modules/` and below
  `worktrees/<name>/modules/`, and is two repositories.
- `submodule_git_directories` also finds those whose Checkout was removed. git refuses to work
  in one, because `core.worktree` leads nowhere, so `run_git` names another
  (`_has_lost_its_checkout`).
- git can't make a repository of a bundle without the commits it builds on. So
  `save_unpushed_objects` writes a clone that is shallow and partial, with the known commits
  and their lists of files in a pack marked `.promisor`. `GitRecord.leaves_out_pushed` says so.
- git reads `.gitattributes` and `.gitmodules` from its objects when a checkout lacks them, and
  then nearly every command fails offline. `_settings_for_git` saves them for that reason.
- `Incomplete.commands` gets the rest in two fetches. `--refetch` has to come before the one
  with `--depth`, which on its own leaves out files of the commits in between. `--no-filter` is
  needed because git writes a filter into the config once it has fetched a single file.
- A restored repository without its remote shows the missing files as deleted. Setting
  `skip-worktree` on them would hide files that the user creates there later.
- Most clones have nothing that is only here, and a Project can have hundreds. Starting git
  is what takes the time, so `has_only_pushed_content` and `_find_lfs_objects` skip questions
  for those, and settings are read with one command. Threads (`in_parallel`) help only where
  git works on content, as in `backup`, `verify` and `compare`, and make planning slower.
- `.git` files, `.gitmodules` and `submodule.*.update` from an Archive are never followed. The
  tests in `tests/test_nested_untrusted.py` have Archives that try it.

### Git LFS and git-crypt (`lfs_pointers.py`, `lfs_objects.py`, `git_crypt.py`)

- These modules take a git directory and run neither tool. The tests write stores and
  keys themselves, so they show nothing about real versions of the tools.
- `find_lfs_objects` returns None at once if there is neither a store nor the filter `lfs`.
  With the filter alone, which `git lfs install` sets for all repositories, it goes through
  the commits on no remote.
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

### Git state beside the history (`saved_state.py`, `state_saver.py`, `state_restorer.py`, `git_settings.py`)

- `saved_state.py` describes the files in `git/` and holds all their names. The manifest
  reader accepts no others, and `state_saver.py` writes no others.
- The index is saved as the changes from HEAD, in the format of `git update-index
  --index-info`. That also covers conflicts, for which `git write-tree` fails. Objects that
  the index or a state file needs get refs in `refs/private-sync/`, so the bundle has them.
- `create_borrowing_repository` makes a second repository for new objects, which borrows
  nothing. git sets the modification time of an existing object when it is about to write the
  same one, also if it is borrowed.
- `estimate_history_size` avoids `--indexed-objects` if any Checkout has a sparse index,
  because `reads_index` replaces the index of only one (see "Running git").
- `git rev-list -g` doesn't fill in the fields of a reflog. Use `git log -g`. A `refs/stash`
  without a reflog is saved as one stash.
- git takes a reflog that it can't read for an empty one, and skips damaged entries and those
  whose commits are missing, all without a word. `stash_list_error` in `git_history.py` finds
  that. `_add_history` makes it a problem of the plan, and `compare` reports it for the Project.
- git reads an intent-to-add entry as an empty file. `git reset -N` makes one, but not in a
  bare repository, so `verify` only runs `load_index`.
- `git update-index --index-info` skips a path in `.git` without an error. `load_index`
  compares the result with what was asked for.
- State files hold no paths of their own, but todo lists can hold commands. `operations` in
  `saved_state.py` finds those for the output. git runs them only when the user continues.
- `restore` applies only settings that `git_settings.py` lists, with values that match. Before
  adding one, check that no value makes git run a program, read another file, or lose a
  branch. Aliases can't be there, because `-c` in one sets anything. What isn't listed is put
  beside the repository, turned off.
- `without_secrets` cleans every setting before it is saved, also in an encrypted Archive.
- What can't be saved of one Checkout is a problem. If stashes can't be read, git can't use the
  repository.
- `accept_filtered` makes git take restored files behind a filter for unchanged, with a
  stand-in filter that prints what the index has. An empty `process` breaks a set `clean`, so
  leave `process` alone.
- Files from the history are written with `CHECKOUT_SETTINGS`, in `restore` and in the commands
  of `RESTORE.md`, so that the settings on another computer don't change line endings.
- git passes the names of remotes and other settings to commands of its own, sometimes where an
  option could stand. `_harmless_remotes` in `git_settings.py` lets only names pass that git's
  own check accepts and that don't start with a dash, and only URLs that can't lead to a
  restored file.
- `git status --porcelain=v2` of the original and the restored Checkout must be the same. The
  tests compare them for each kind of state.

### Reading an Archive (`archive_reader.py`, `checked_archive.py`, `rebuild.py`, `restore.py`, `verify.py`)

- An Archive is untrusted input, because `age` doesn't show who made it. `open_archive` in
  `checked_archive.py` is the way to read one: it unpacks into a private directory, checks
  every name, and compares all content with the manifest. Nothing is used before that.
- `archive_reader.py` writes the entries itself and doesn't use tarfile's extraction filters,
  which differ between Python versions. Everything is created exclusively, and directories
  only through `_make_directory`. That also finds names that clash on the file system in use.
- tarfile takes a damaged header, or a missing end, for the end of the Archive. `_StrictEntry`,
  `_Content` and the check of the empty blocks at the end find those. The stream is read to
  its very end, because the gzip checksum and the last part of `age` come there.
- `find_bases` in `rebuild.py` looks for the clones that `--history-from` names. In a directory
  it finds what `search_below` finds, and then clones and submodules inside those.
- `manifest_reader.py` lets only values pass that are safe as a path or an argument to git. A
  new field that is used as either needs such a check. Bring anything from an Archive through
  `printable` or `display_path` before printing it or writing it to a file for people. A path
  in a command goes through `shell_word`, and in a script through `script_word` and
  `script_lines`, which work in any POSIX shell.
- Everything git does with content from an Archive goes through `run_git(..., isolated=True)`,
  which ignores the user's config, hooks, templates and filters. A setting from an Archive
  goes into a rebuilt repository only through `sort_settings` in `git_settings.py`.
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
- `link_worktree` writes git's record of a worktree by hand, since `git worktree add` picks the
  name itself.
- `check_objects` accepts what `git fsck` says about whole objects that break a rule of git's
  format. Old programs made such objects, and a faithful copy has them too.
- With `is_wanted`, `open_archive` writes only some files, but reads and checks all of them.
  `UnpackedArchive.files` and `metadata` then have files that aren't on disk.
- `tests/archive_forgery.py` makes changed Archives.

### Comparing, and restoring some files (`compare*.py`, `restore_files.py`)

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
- `restoring_into` in `restore.py` cleans up after a failure for both kinds of restore. It keeps
  others out of the destination until all modes are set.

### Finding a Project's Checkouts (`project.py`)

- `Project.root` identifies a Project: the main checkout, or the bare directory of a bare
  repository. A bare `.git`, or a `.bare` that a `.git` file beside it points at, is
  identified by the directory that holds it (`_bare_root`).
- Worktrees are read from `<git directory>/worktrees/<name>/`, because `git worktree list`
  doesn't give their names. `<name>` can differ from the worktree's directory name.
- `_OF_GIT` has the names that git and its extensions keep at the top of a git directory.
  `_note_files_outside_checkouts` takes anything else in a bare repository's own directory for a
  file of the user. The copy of a repository that git can't use has those files, so `_add_history`
  drops the note.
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
  directories. A symlink to a repository counts, deduplicated on its resolved path. Bare
  repositories are recognised by `is_git_directory`.
- `find_projects` in `several_projects.py` turns what was found into Projects. They are the
  same if they share a git directory, since `root` can depend on the starting path.
  `combine_projects` in `project.py` puts together what each path knows, such as the new place
  of a moved worktree. A linked worktree with a damaged `.git` looks like a Project of its own,
  and is dropped if another Project lists it.
- The directory that holds a `.bare` or a bare `.git` is no Checkout, so `find_projects` also
  searches it for independent repositories.
- What is in no repository, and what isn't searched, is a note on every run and doesn't change the
  exit code. That covers directories with a built-in ignore too. The error for finding no Project
  at all names what wasn't searched.
- `repo_folder` in `repo_folder.py` also rejects `$HOME` itself (its folder would be the
  whole Machine folder), anything under `~/_root` (compared case-insensitively) and the
  filesystem root.
- `RepoFolders` in `repo_folder.py` refuses a second Project with the same Repo Folder in one
  run. It compares names without regard to case and then asks the Target whether they are one
  directory. The first Project keeps the folder even if it fails, so runs don't differ.
- Known and accepted: Repo Folders don't include the OS user, and in separate runs a
  case-insensitive Target merges paths that differ only in case. The README tells users how to
  avoid both.
- A Project inside another Project's directory gets a Repo Folder inside the other's. Code
  that lists or deletes Archives must look only at the files directly in its own folder.

### Running git (`git_status.py`)

- What git prints on failure can quote its config. `run_git` puts it in a `GitError` only
  after `hide_credentials`.
- A directory counts as a git repository only when `<directory>/.git` exists (`is_repo` in
  `discovery.py`). A plain directory inside some parent repository is treated as a plain
  directory, and its history is only noted (`find_surrounding_repository` in
  `surrounding_repository.py`). There is no note if the repository has no tracked files in the
  directory and no commit that touches it, as with a dotfiles repository at `$HOME`. The note
  never changes the plan or the exit code, and there is none if git can't tell, since that
  repository isn't part of the Project. The other Checkouts of that repository aren't looked at,
  since one may be on a dead mount. If the repository has no history of the directory, git walks
  all of its commits to find that out, which took about 2 seconds for 300,000 small ones.
- Any other `.git` that git rejects makes `run_git` raise `GitError`, which must be reported as a
  problem.
- git writes tree objects, or sets their times, when it expands a sparse index, and when it
  shortens a whole one in memory because of `index.sparse`. Settings prevent that only for some
  commands. So every command that looks at the index of a source needs `reads_index` in
  `run_git`. It gives git a whole copy, which `expand` in `sparse_index.py` makes and which is in
  a private directory while the command runs. The copy keeps the file times of the entries and of
  the index itself, by which git knows unchanged files without reading them or running filters.
  To find commands that read the index, look for `do_read_index` in the output of
  `GIT_TRACE2_EVENT`: `git diff-tree` is one of them.
- `expand` leaves out the extensions of the index, so it raises an error for any that git must
  understand, such as that of a split index. It also checks the checksum, because git doesn't and
  the copy gets a new one. It refuses directories in an index that lacks the extension for them,
  as one that was cut off can. git is given any index without directories as it is.
- A cache directory inside the Project would get that copy. `_places` in `git_status.py` prevents
  that for a repository by itself, and `refuse_cache_in` in `nested.py` for nested ones.
- Run git through `run_git`. It passes `--no-optional-locks` so `git status` doesn't write
  the index, turns off `core.fsmonitor`, whose daemon or hook can write into `.git`, and
  blocks every transport, because a partial clone fetches missing objects on demand. It
  removes the variables in `_GIT_REPO_ENV` from the environment, so running from a git hook
  queries the right repo.
- `git status` runs filters (`filter.<name>.clean`) when it has to compare a file whose time
  changed, and those of Git LFS can write into `.git`. Pass `without_filters` in `settings` to
  every command that compares files. `_look_at_filtered` in `checkout.py` then decides what a
  difference means.
- With a split index, git sets the time of `sharedindex.*` each time it reads the index, and no
  setting turns that off. A copy of the index in `GIT_INDEX_FILE` doesn't help, because git looks
  for the shared part in the git directory. This is accepted.
- `look_up` in `object_lookup.py` asks git which objects some names stand for.
- git skips a damaged `.git` directory and uses a parent repository instead.
  `check_checkout` turns that into a `GitError`, so call it before other commands.
- `git status` doesn't report edits to files flagged `skip-worktree` or `assume-unchanged`.
  `hidden_edits` finds them.
- private-sync never fetches, so what it knows about a remote comes from the local
  remote-tracking refs. After a force-push that moved the remote backwards, commits can be
  wrongly counted as being on the remote.
- `git status` reports a nested repository as one entry, or not at all if it is gitignored.
  `git_status` leaves out changes in
  submodules, because a damaged submodule would make it fail for the outer repository.
  Submodules are found through `index_entries`.

## Agent skills

### Issue tracker

Issues live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
