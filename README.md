# private-sync

> **This version is new.** It saves a whole Project as dated, encrypted Archives. Apart from
> [Built-in Ignores](#built-in-ignores), [Rules](#rules),
> [Installation](#installation-editable), [Usage](#usage) and [Development](#development),
> this page still describes version 0.1.0.

`private-sync` is a command-line tool for syncing repository data to external drives or
cloud-backed folders while keeping sync payloads small. It includes files that are not
committed to version control and trims large content automatically.

## Why Use It

- Back up private and local-only files with the rest of your repo: untracked and
  gitignored files, uncommitted edits, and files changed in commits you haven't pushed.
- Keep synced data under a target size (default 50MB per repo). When something has to
  go, files already on your git remote go first.
- Track excluded files/directories for transparency and repeatability.
- Re-run whenever you like. Each run makes the repository's folder on the target match
  the current sync plan exactly.

## How It Works

For each repository, `private-sync`:

1. Scans the files, skipping anything matched by the ignore rules.
2. Asks `git` which files are Uncommitted Content, meaning they exist only on this
   machine: untracked and gitignored files, tracked files with uncommitted changes, and
   files changed by commits the branch's upstream doesn't have. If the branch has no
   upstream, or HEAD is detached, every file in the history counts. Everything else is
   Committed Content. A directory without `.git` is all Uncommitted Content. If `git`
   fails, everything is treated as Uncommitted Content and the summary records a
   warning. private-sync doesn't fetch, so it compares against the upstream as of your
   last fetch or push. If the remote branch was force-pushed backwards since then,
   files from the dropped commits may be counted as Committed Content.
3. Excludes files larger than the per-file limit (Oversized).
4. If the rest is still over `--max-total-mb`, excludes files one by one until it fits
   (Trimmed): Committed Content first, largest first, and only then Uncommitted
   Content, again largest first. Many small files are kept in preference to a few
   large ones.
5. If you didn't set `--max-file-mb`, the per-file limit is only a starting point.
   Oversized Uncommitted Content is added back, smallest first, for as long as each file
   still fits, and then Oversized Committed Content the same way. A limit you set with
   `--max-file-mb` is never exceeded.
6. Writes the summary and the generated excludes to `.private-sync/` in the
   repository's folder on the target (see [Target Layout](#target-layout)). Nothing is
   written into the source repository. The summary is written before `rsync` starts,
   so if `rsync` fails it describes what the run meant to copy.
7. Runs `rsync` to make that folder an exact mirror of what the summary says is
   included. Files excluded in this run are removed from the target, even if an earlier
   run copied them.

## Target Layout

Each repository is copied to its own folder on the target, named after the machine and
the repository's location:

- A repository under your home directory goes to `<target>/<machine>/<path under home>`.
  For example, `~/code/acme/api` synced from `laptop` lands in
  `<target>/laptop/code/acme/api/`.
- A repository anywhere else goes to `<target>/<machine>/_root/<absolute path>`, so
  `/mnt/data/project` lands in `<target>/laptop/_root/mnt/data/project/`.

Symlinks are resolved first, so the same repository always lands in the same folder,
whether you sync it on its own or as part of `--multi-repo`. Two repositories with the
same name in different parents get different folders, and several machines can share one
target.

`<machine>` is the short hostname (`laptop` for `laptop.example.com`). Use
`--machine NAME` to choose another. The name can't be empty, start or end with
whitespace, contain `/`, or be `.` or `..`.

private-sync treats each repository's folder as its own. Anything you add to it by hand
is deleted on the next run, apart from the `.private-sync/` directory.

Sync each repository either on its own or as part of `--multi-repo`, but don't also sync
a directory that contains it as a single repository. If you sync `~/code` and
`~/code/api` as separate single-repository runs, the second folder sits inside the
first. The two runs then keep overwriting each other's copy of `~/code/api`.

Many targets (USB sticks formatted as exFAT, macOS drives, cloud folders) ignore letter
case. On those, `~/Code/api` and `~/code/api` share a folder, and so do machine names
`Laptop` and `laptop`. On macOS, type repository paths with the same case as on disk:
`/users/me/api` doesn't match a home directory of `/Users/me`, so it lands under
`_root`.

Your home directory itself can't be synced as a repository, and neither can the
filesystem root or a repository under `~/_root` (in any letter case), because their
folders would overlap other repositories' folders. If your home directory is a git
repository, a `--multi-repo` run on it is refused too, because the source is itself a
repository. Run it on a subdirectory instead.

The folder names don't include your user name. If several users on one machine sync to
the same target, or you sometimes run private-sync as another user (for example with
`sudo`), give each user its own `--machine` name so their folders don't overlap.

## Metadata Output

Each repository's folder on the target gets a `.private-sync/` directory containing:

- `summary.txt`: Scan results, thresholds, totals, and all exclusions with reasons.
- `rsync-excludes.txt`: Excludes passed to `rsync` for that run.
- `summary.json` (optional): JSON summary for tooling when `--summary-json` is used.

Each run replaces these files, so they always describe the latest run. A run without
`--summary-json` removes any `summary.json` left by an earlier one. Both summaries
record the source repository (`repo`), the machine name (`machine`) and the folder on the
target (`repo_folder`).

Every exclusion falls into one of three categories, and both summaries list them in
separate sections:

- **Ignored**: matched an ignore rule. The entry records whether the rule came from the
  defaults or from `.private-sync-ignore`, and which pattern matched (with any `dir:` or
  `file:` prefix removed). Ignored paths are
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

## Built-in Ignores

Dependencies, build output and caches are left out by default:

- directories named `node_modules`, `__pycache__`, `.cache`, `.mypy_cache`,
  `.pytest_cache`, `.ruff_cache`, `.tox`, `.nox`, `dist` or `build`
- `venv`, `env` and `.venv*` directories that contain a `pyvenv.cfg`
- any directory with a valid [`CACHEDIR.TAG`](https://bford.info/cachedir/)
- files matching `*.pyc`, `*.pyo`, `*.pyd`, `*.so`, `*.dylib`, `*.swp`, `*.swo`,
  `.DS_Store` or `Thumbs.db`

In a git repository they apply only to gitignored files. A tracked file, or an untracked
one that git doesn't ignore, is kept even inside a directory called `build`.
[Rules](#rules) can bring back what a built-in ignore hides.

## Rules

To move files to another Layer, or leave them out, write a `.private-sync-rules` file in the
main checkout. For a bare repository, put it in the directory that `preview` shows as the
Project. The same file applies to every worktree. A Rules file in a
linked worktree isn't read.

```text
# Large results that a script can rebuild
never /results/cache/
# Model checkpoints, only in the largest backup
extras *.ckpt
# Certificates, wherever they are
small-private *.pem
```

Each line is a Layer (`unsaved`, `small-private`, `everything-else` or `extras`) or `never`,
followed by a pattern. `history` can't be used, because it holds only what is in git.
`never` leaves the content out of every backup.

Patterns work like those in a `.gitignore` file: `/` at the start or in the middle ties a
pattern to the top of the checkout, `/` at the end matches only directories, and `*`, `?`,
`[...]`, `**` and `\` have the same meaning. A pattern that matches a directory covers
everything in it. Upper and lower case always differ, on macOS too. Everything after the
Layer is part of the pattern, so a comment needs a line of its own.

**The last matching Rule wins**, also below a directory that an earlier Rule matched.
That is different from `.gitignore`, and it replaces lines that start with `!`, which
are an error here:

```text
never data/
small-private data/labels/
```

Rules come before everything else that decides about a file:

- They apply to unsaved work too, so `never` can leave out a new or edited file.
- They can bring back what a built-in ignore hides, as in `everything-else /dist/`.
- They don't change tracked files without edits. Those stay in the git history.

A pattern without a `/` at the start or in the middle matches at any depth, including inside
ignored directories: `small-private *.pem` also brings back the `.pem` files of packages in
`node_modules`. If you don't want those, put `never node_modules/` on a later line. An
ignored directory is searched only when a Rule could match something in it.

A mistake in the file stops the run with a message that names the line. Use
[`explain`](#explain) to see which Rule decides about a path. [`preview`](#preview) warns
about Rules without an effect, and can try Rules before you write them to the Project.

### Converting a `.private-sync-ignore` File

Version 0.1.0 used a `.private-sync-ignore` file. If there is one where the Rules file
belongs, and no Rules file beside it, private-sync stops and prints the same patterns as
Rules. Copy them to `.private-sync-rules`. The old file then has no effect, and a note
reminds you of it until you delete it. Files with that name in linked worktrees are backed up
like any other file and have no effect.

The old file replaced the built-in ignores. Rules add to them, so there is no need to copy
them.

## Installation (Editable)

private-sync needs Python 3.11 or later, and `git` for Projects that are git
repositories (2.31 or later). There are no Python dependencies.

`backup`, `keygen`, `verify`, `restore` and `compare` need the
[`age`](https://age-encryption.org) program, version 1.3.0 or later, with its `age-keygen`.
Some distributions package an older one: Ubuntu 24.04 has 1.1.1, which can't use the keys that
private-sync needs. The `age` website has downloads. `preview` and `explain` work without it.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Usage

private-sync now has subcommands. `private-sync --help` lists them.
The version 0.1.0 form, `private-sync <source> <target>`, and the options that were removed
print what replaces them and exit with code 2.

### Set Up Encryption and a Target

Do this once, before the first backup. `preview` and `explain` don't need it.

```bash
private-sync keygen --output ~/private-sync-key.txt
```

This writes a new private key to a file that only you can read, and never replaces a file. It
prints the public key and the line for the config file, `~/.config/private-sync/config.toml`
(or `private-sync/config.toml` in `$XDG_CONFIG_HOME`):

```toml
public_key = "age1pq1..."

[targets.usb]
path = "/mnt/usb/backups"

[targets.cloud]
path = "~/Dropbox/backups"
```

A Target is a directory that must already exist, so a run stops if a drive isn't mounted. It
can have a `public_key` of its own. `encrypt = false` makes the Archives of a Target
unencrypted, which is the only way to get those. `keep` limits
[how many Archives](#deleting-old-archives) stay there. Any other setting is an error.

**The private key opens your Archives.** Move it away from this computer, for example to a
password manager, and keep a second copy. Without it, every Archive is lost. Making Archives
doesn't need it.

**Keep the public key private too.** It can't open an Archive, but anyone who has it can make
one, and could replace yours with a fake. Don't store it next to your Archives. private-sync
never writes it to a Target or a log. This is a precaution and proves nothing about an
Archive: `age` doesn't record
[who encrypted a file](https://words.filippo.io/age-authentication/).
[`verify`](#verify) shows that an Archive is intact. It can't show who made it.

Only post-quantum keys, which start with `age1pq1`, are accepted. Files encrypted to older
`age` keys or to SSH keys
[may become readable to a future quantum computer](https://age-encryption.org/pq-warning),
including copies that someone takes today.

### Preview

```bash
private-sync preview ~/code/api
```

This shows how much content each Layer of a Project holds, the total up to and including
that Layer, and the estimated size of an Archive with that Layer as its Cut-off. It also
points out large content and suggests [Rules](#rules) for it. It needs no setup and changes
nothing.

A Project is a git repository with all its linked worktrees, or a plain directory. You can
name the main checkout, any linked worktree or a bare repository, and get the same result.
`--no-worktrees` leaves out the files of linked worktrees. The history still covers their
commits and staged content.

A directory without a `.git` of its own is a plain directory, even inside a repository. To
preview the whole repository, name the top directory of a checkout.

| Layer | Contents |
|---|---|
| `unsaved` | modified files, and untracked files that aren't gitignored |
| `history` | commits, refs, stashes, staged content, operations in progress such as a rebase, git's config and hooks, and [Git LFS objects](#unusual-repositories) that these need. The size is an estimate |
| `small-private` | gitignored files that are text under 1 MB, or of any kind under 16 KB |
| `everything-else` | any other file in the main checkout |
| `extras` | any other file in a linked worktree, and anything [Rules](#rules) move here |

Tracked files without changes are part of `history`. In a plain directory, every file is
treated like a gitignored one. Sizes use binary units, so 1 MB is 1,048,576 bytes.

"Commits on no remote" counts commits of any branch or tag, or checked out in any worktree,
that no remote-tracking branch has. private-sync doesn't fetch, so this reflects your last
fetch or push. Stashes are part of `history` but aren't counted here. A bare clone normally
has no remote-tracking branches, so all its commits are counted. So is a commit that the
remote has only under a tag.

A bare repository has no main checkout, so its large files are all in `extras`. If it is
kept in a project directory as `.git`, or as `.bare` with a `.git` file that points at it,
the Project is that directory. Files there that aren't in a worktree are listed as a note
and aren't counted. Any other bare repository, such as `api.git`, is a Project of its own
name.

Symlinks are counted as links and never followed. Sockets, pipes and devices are listed as
notes, because they can't be saved.

Paths that a built-in ignore or a `never` Rule leaves out are listed as Ignored. A
listed directory is left out whole, apart from files that a Rule brings back and tracked
files that the history covers. A `never` Rule also silences problems with what it leaves
out, unless a later Rule may bring something back from there.

#### Preview Several Projects

```bash
private-sync preview --multi-project ~/code
```

This finds every git repository below `~/code` and shows a short preview of each Project: its
table, its large content and its problems. A list of all Projects follows, with the estimated
Archive size at every Cut-off and a total, which helps to choose a Cut-off that fits the
Target. For suggested Rules, databases and notes, preview a Project on its own. `--rules`
can't be used here, because Rules belong to one Project.

Which Projects are found:

- Each Project appears once, however many of its worktrees are below the directory. One
  worktree is enough to bring in the whole Project, even if its main checkout is elsewhere.
- Bare repositories count too, also those kept as `.bare` or `.git` in a directory with their
  worktrees. An independent repository in such a directory is a Project of its own.
- A repository or submodule inside a checkout belongs to the outer Project, and is
  [saved with it](#nested-repositories-and-submodules).
- A symlink to a repository is followed. A symlink to any other directory isn't.
- Directories with a [built-in ignore](#built-in-ignores), such as `node_modules`, aren't
  searched.
- Files and directories in no repository are **not included**. They are listed above the
  summary. Back up such a directory on its own, as a plain directory.

The directory can't be a repository itself. If it holds no repository, the exit code is 2.
Otherwise the exit code is the highest that any Project has on its own: 2 if one can't be
previewed, 1 if one has a problem.

A directory that can't be searched, because of its permissions for example, is listed above
the summary on every run, since a Project in it would be missing. It doesn't change the exit
code. If the directory you named can't be read itself, the exit code is 2.

#### Archive Sizes

The size of an Archive is estimated by compressing samples of every file. Large files are
sampled at 16 to 64 places, so the estimate takes seconds even for gigabytes. In tests it
was within 3% of a real `tar.gz` for source code, logs, databases and compressed files. Many
small files that resemble each other compress better together than the estimate assumes: for
those it was up to 60% too high.

#### Large Content and Suggested Rules

A file is large if it is over 100 MB. A directory is large if it is over 100 MB and holds at
least a tenth of its Layer. The same path in several worktrees counts as one item. Of nested
directories, `preview` shows the deepest one that holds more than half of the outermost.
`--top N` sets how many items are shown, 10 by default.

For each item, `preview` suggests lines to add at the end of the Rules file, and shows what
each one saves at every Cut-off:

- `extras` moves the content to the last Layer, so only the largest backup has it. It isn't
  suggested if it would bring back much Ignored content along with the rest.
- `never` leaves the content out of every backup. private-sync can't tell what you can
  recreate, so that is for you to decide. It isn't suggested for anything that holds unsaved
  content, or that may hold some that private-sync can't see.

A Rule applies to every Checkout, so a line for a file that all worktrees have also affects
the one in the main checkout.

To try Rules without writing them to the Project, use `--rules FILE`, or `--rules -` to read
them from standard input. They take the place of the Project's own Rules file, and of an old
`.private-sync-ignore`:

```bash
(cat .private-sync-rules; echo 'extras /data/raw/') | private-sync preview . --rules -
```

#### Warnings

None of these change the exit code:

- a history over 500 MB, which makes every Archive slow to upload or copy. If most of it is
  on a remote, the output has the lines for the config that
  [leave that part out](#unusual-repositories)
- a Rule that matches no file, matches only tracked files without changes, or is always
  overridden by later Rules
- SQLite databases, with the Cut-offs that leave them out. They are recognised by their first
  bytes, whatever their name is. In an Ignored directory only the first 1,000 entries are
  checked, starting with those nearest to its top

If an app writes to its database all the time, let it regularly dump the database to a file,
which is then backed up like any other.

#### Problems and Exit Codes

The exit code is 0 if there are no problems, 1 if the preview shows a problem that would
leave a backup incomplete, and 2 if the path can't be previewed. These are problems:

- a file or directory that can't be read
- a repository that git [can't use](#unusual-repositories). Its files are then treated like
  those of a plain directory. `preview` doesn't notice every kind of damage that `backup`
  finds, because it doesn't read all of the history
- a worktree that git knows of but whose files can't be found, because it was deleted, moved
  or is on a drive that isn't mounted. `git worktree prune` makes git forget deleted ones,
  and `git worktree repair` records a new location

All of this applies to [nested repositories](#nested-repositories-and-submodules) too.

### Explain

```bash
private-sync explain ~/code/api/data/labels.csv
```

This shows the Layer of a file, the reason or the Rule with its line number, and the
Cut-offs that include it. For a directory it counts the files by Layer and reason. It
changes nothing.

The Project is the nearest git repository above the path. A plain directory is found if
it has a Rules file. Otherwise, name it with `--project DIR`. For a file in a nested
repository, use `--project` with the outer one, because that is how `backup` treats it.

A symlink is explained as a link. The exit code is 0, 1 if the path has a problem that
would leave a backup incomplete, or 2 if there is nothing to explain. To stay fast, `explain`
doesn't look for missing objects in the history. If `preview` reports some, go by its Layers.

### For AI Agents

`preview --json` and `explain --json` print one JSON document to standard output, and
nothing else. They change nothing in the Project, need no setup and don't use the network, so
an agent can run them freely. `backup` and `keygen` do write files, so run those only when the
user asks for it.

The format is described in
[`schemas/private-sync-output.schema.json`](schemas/private-sync-output.schema.json), with
every field and every stable code. Read it before you use the output. In short:

- `document` is `preview`, `previews`, `explanation` or `error`, and names the field with the
  content. An error has a `code` and a `message`, and exit code 2. This includes a wrong
  command line. `--help` still prints text.
- `preview --multi-project --json` prints one `previews` document. Each entry of its `projects`
  has either a `preview`, the same as for that Project alone, or an `error`. If any has an
  `error`, the exit code is 2, although the other previews are complete. An error that affects
  all Projects gives an `error` document.
- Act on codes, which are stable. Messages may be reworded.
- Sizes are bytes. What is an estimate says so.
- A long list is cut at `--top N`, 10 by default. It has the entries in `items`, and the
  number and size of the rest in `omitted`.
- A path that starts with a double quote is quoted like in git's output, because it isn't
  valid UTF-8 or itself starts with a double quote. The schema says how to turn it back into
  the name, and into a line for the Rules.
- Two runs on an unchanged Project print the same bytes, so you can compare them with `diff`.

To help a user choose what to back up:

1. **Look at the Project.** Check `has_problems`, then `cut_offs` for the size of each
   possible backup, `large_items` for what makes it large, and `databases` for data that a
   smaller backup would leave out.

   ```bash
   private-sync preview ~/code/api --json > before.json
   ```

2. **Look closer** at a path if you need to know what is in it, or why it is in its Layer.

   ```bash
   private-sync explain ~/code/api/data/raw --json
   ```

3. **Try Rules without writing them.** Each large item has `suggestions` to start from.
   `--rules -` takes the place of the Project's own Rules, so put those first. `rules.file` in
   the preview is where they are, if `file_exists` is true.

   ```bash
   (cat ~/code/api/.private-sync-rules; echo; echo 'extras /data/raw/') |
     private-sync preview ~/code/api --json --rules - > after.json
   ```

4. **Compare** `cut_offs` in the two documents, and check that `warnings` has nothing new. A
   line can have no effect or match more than you meant. Rules apply to every worktree.

5. **Show the user the lines you propose**, with what each one saves at the Cut-off they use,
   and write them to the Rules file only if they agree.

**Leave it to the user whether content can be made again.** A suggestion with
`needs_confirmation` puts the content in no backup at all. Each large item has facts that help
you explain it: its extensions, its newest modification time, the `.gitignore` line that covers
it, and which other worktrees have it. They are hints. A gitignored directory of results may
have taken weeks to compute, and a copy in another worktree may differ. If the user isn't
sure, propose `extras`, which keeps the content in the largest backup.

File contents never appear in the output, apart from lines of the Rules and of `.gitignore`
files. Credentials are removed from URLs. Names of files, worktrees and remotes do
appear.

### Backup

```bash
private-sync backup ~/code/api --to usb --through small-private
```

This writes one new Archive with every Layer up to and including `small-private`. Without
`--through`, all Layers are included. `--no-worktrees` leaves out the files of linked
worktrees. As with `preview`, you can name any checkout of the Project. Nothing in the
Project changes, and older Archives are kept unless you set
[a number to keep](#deleting-old-archives).

The Archive goes to
`<target>/<machine>/<path under your home directory>/<name>_<time in UTC>_<Cut-off>.tar.gz.age`,
for example
`/mnt/usb/backups/laptop/code/api/api_2026-01-31T093000Z_small-private.tar.gz.age`.
`_no-worktrees` follows the Cut-off if you used that option. A Project outside your home
directory goes to `<target>/<machine>/_root/<absolute path>/`. `<machine>` is the short
hostname, or the name given with `--machine`.

At the end, `backup` prints the size of the Archive, the Layers it left out, the SQLite
databases that aren't in it, and any problems. `NOT-INCLUDED.md` in the Archive has the full
lists.

#### Maximum Size

`--max-size 500MB` saves nothing if the content is larger than that, so a scheduled backup
can't grow unnoticed. The run stops with exit code 2 before anything is written to the
Target. The units are those of `preview`: B, KB, MB, GB and TB, where 1 KB is 1,024 bytes.

The limit applies to the content before compression, up to the Cut-off you chose. That is
the total size of the files to copy plus the size of what is saved of git, such as the bundle
that holds the history.
In `preview`, compare it with "Total so far". That number contains an estimate of the
history, which can be higher than the bundle's size, or a little lower. `backup` measures the
bundle, which it makes in the cache directory first. If the files alone are too large, it
stops without making one.

#### Problems and Exit Codes of a Backup

The exit code is 0 if everything asked for was saved, 1 if an Archive was saved but a problem
leaves it incomplete, and 2 if nothing was saved. The problems are the ones `preview` lists,
and also:

- a file that changed while it was copied. The copy may mix old and new content
- git state other than the history that can't be read, such as a damaged index

A file deleted before it could be copied is a note, and so is a database that the Cut-off
leaves out. They don't change the exit code.

While a Project's history is bundled and the bundle is checked, two temporary copies of it are
kept in a private directory under `~/.cache/private-sync` (or `$XDG_CACHE_HOME/private-sync`),
which needs that much space.

#### Unusual Repositories

Nothing here contacts a remote, and none of your git filters are run.

**Files behind a git filter**, such as those of Git LFS or git-crypt, are saved as they are on
disk, with their full or decrypted content. They are assigned to Layers like gitignored files,
because git's history has only what the filter made of them. Built-in ignores don't apply to
them, and Rules do. git can't tell without the filter whether such a file was edited if its
time has changed. It is then in `unsaved`, unless it is a Git LFS file with the size and
checksum that git has stored.

**Git LFS objects** belong to `history` if a commit on no remote, a stash or staged content
needs them, also on branches that aren't checked out. Without a remote, that is every commit.
An object that the Archive has as a file of a checkout isn't saved twice, so with a later
Cut-off the history can be smaller. Those that only commits on a remote need are left out, and
the output says how many there are. If one that is needed isn't on this computer or is damaged,
that is a problem with exit code 1. In a repository that has a remote but no remote-tracking
branches, such as a bare clone, a missing one is only a note, because the remote may have it.

**The key of git-crypt** is saved with `history` only in an encrypted Archive, because it can
decrypt the repository. That includes a key that only a linked worktree has, unless the files
of that worktree aren't saved. The output then names the worktree. If the Archive isn't
encrypted, the output says that the key was left out. Keep a copy of it elsewhere in that
case.

**Shallow and partial clones** are saved without the part of the history that they lack.
`NOT-INCLUDED.md` names the remotes that have it. A partial clone can also lack the content of
files that you have deleted here. `restore` lists them as a problem.

**A repository that git can't use**, because of a missing object, a damaged config or a `.git`
that leads nowhere, for example, is a problem with exit code 1. The Archive then has a copy of
the git directory without passwords, and without the key of git-crypt unless the Archive is
encrypted, and all files, split by size like gitignored ones. The
output says what git said. This also happens if git refuses a repository because another user
owns it, which `git config --global --add safe.directory <path>` changes. If git isn't
installed at all, only plain directories can be previewed or backed up.

**Only the commits on no remote.** By default, an Archive has the whole history and needs no
remote. For a Project with a very large history that is also on a remote, you can leave that
part out. Add this to the config:

```toml
[projects."~/code/big"]
only_unpushed_commits = true
```

The path is that of the Project: its main checkout or bare repository. A setting like this in
the Project's own files has no effect. `preview` and `backup` say whether it is in use. It
needs a remote with a URL and remote-tracking branches, and doesn't apply to shallow and
partial clones.

**A restore then needs the remote.** What is on it is known from your last fetch or push. If
someone has deleted a branch there since, or overwritten it with a force push, the Archive
doesn't have those commits, and they may be lost. Run `git fetch` before a backup to be sure.
[Restore](#restore-with-the-remote) has the commands.

#### Nested Repositories and Submodules

A clone or submodule in a directory of the Project is saved with it, also if it is in another
nested repository, in a gitignored directory, or in one with a built-in ignore such as
`node_modules`. Its files get their Layers from its own git state. The Rules of the outer
Project apply to them, by their paths there, and so do the built-in ignores. A Rules file in
the nested repository has no effect.

| What | Is it saved? |
|---|---|
| modified files, untracked files and private files | yes, by Layer like all others |
| commits on no remote, stashes and staged content | yes, with `history` |
| unfinished merges and the like, hooks, settings | yes, with `history` |
| all commits, if it has no remote | yes, with `history` |
| commits and unchanged files that are on a remote | **no, a restore gets them from there** |

So the size of an Archive hardly grows with the clones in a Project, but a
[restore](#restore-nested-repositories) of those is complete only with their remotes, or other
clones of them. `NOT-INCLUDED.md` lists the repositories and their remotes, without
credentials. What is on a remote is known from the last fetch or push in that repository. For
a clone of something that may disappear, keep a copy elsewhere, or remove its remote. It is
then saved with its full history.

git needs the content of `.gitattributes` and `.gitmodules` for almost every command, so those
of the commit that is checked out are always saved.

A few kinds are different:

- **A submodule that isn't initialised** has nothing to save. `NOT-INCLUDED.md` lists it.
- **A submodule that was removed from the checkout** can have commits left in the git directory
  of the outer repository. They are saved if they are on no remote.
- **A linked worktree of a nested repository** is saved if it is in the Project. Of one that is
  elsewhere, the commits are saved but not the files, and a note has its path. Back it up on
  its own.
- **A bare repository** is saved too, except below a gitignored directory with a built-in
  ignore. Tools keep caches like that, so a note names it and it isn't saved.
- **A symlink to a repository** is saved as a symlink.
- **A repository that git can't use** is a problem, as described
  [above](#unusual-repositories), and the rest of the Project is saved as usual.

To leave out a nested repository, use a `never` Rule for its directory. That leaves out
everything of it, **including commits that are on no remote**. The output
says how many were left out, and `NOT-INCLUDED.md` lists them. A Rule with a Layer, such as `extras /vendor/lib/`, applies to its
files. Its commits stay in `history`.

#### Several Projects in One Run

```bash
private-sync backup --multi-project ~/code --to usb --through small-private
```

This writes one Archive for each Project below `~/code`, in the order of their paths. The
Projects are [the same ones](#preview-several-projects) that `preview --multi-project` finds.
All other options apply to each Project. `--max-size`, for example, limits every Archive's
content and not the total.

If a Project fails, the others are still backed up. The summary at the end has one line for
each: `saved`, `incomplete` (saved with a problem), `failed` with the reason, `stopped` or
`not started`. The exit code is the highest of all Projects, so 2 means that at least one of
them wasn't saved. Something that affects them all, such as a missing Target, stops the run
before any work.

Ctrl-C, SIGTERM or a closed terminal ends the whole run. Archives that are complete stay, the
unfinished one is removed, and the exit code is 2 if any Project wasn't saved.

Two Projects never write to the same directory on the Target in one run. If their paths differ
only in letter case and the Target ignores case, the second one fails.

#### Deleting Old Archives

By default, private-sync never deletes an Archive. To limit how many a Target holds, add
`keep` to it in the config file:

```toml
[targets.usb]
path = "/mnt/usb/backups"
keep = 5
```

After each backup, the newest 5 Archives of the same Project, Machine, Cut-off and
`--no-worktrees` setting stay, including the new one, and older ones are deleted. The output
lists every deleted file. `keep` must be a whole number from 1 up.

**Small and full backups are counted separately.** With `keep = 5`, daily backups through
`small-private` never push out a monthly full one. If you stop using a Cut-off, its Archives
stay until you delete them.

Old Archives are deleted only after the new one was saved with exit code 0. After a run with
a problem, everything stays. Only files directly in the Project's own directory on the Target
whose whole name is one that private-sync would give are deleted. Copies you renamed, symlinks
and other files are never touched, so renaming an Archive is a way to keep it. If a directory
on the way there, below the Target, is a symlink, nothing is deleted.

Only the names are looked at, which means:

- Encrypted and unencrypted Archives count together. After you change `encrypt` or the key,
  the old ones are replaced as new ones are made.
- A Project is known by its place. If you move a different Project to the same path, its
  Archives push out those of the earlier one. Archives of a Project that you moved or renamed
  stay in the old directory on the Target until you delete them.
- Archives saved with a problem count like the others.
- An Archive with a later date than the new one is left alone and isn't counted. That happens
  if the clock was wrong, and the output mentions it.

If an old Archive can't be deleted, or Ctrl-C or another signal stops the run at this point,
the output says so. The exit code is still 0, because the new Archive has everything you asked
for. The next run without problems tries again.

Since old Archives go, [verify](#verify) a recent one now and then. Otherwise you could find
out that new ones can't be opened when the last good one is gone.

#### Overlapping and Interrupted Runs

Only one backup of a Project runs at a time, whichever checkout and Target it uses. A second
one stops with exit code 2 and names the process that is running. Different Projects can be
backed up at the same time. The lock ends with the process, so there is never one to remove
by hand. It is in the cache directory, so runs with a different `XDG_CACHE_HOME`, or by
another user, don't notice each other.

Ctrl-C, SIGTERM and a closed terminal stop a run cleanly, and nothing is left of its Archive.
Once the Archive is complete, it stays.
A run that is killed outright, or a power failure, can leave a file that ends in `.partial`
on the Target and temporary files in the cache directory. The next backup of the same Project
removes them, once that Target is available. If the cache directory was emptied in the
meantime, delete the `.partial` file yourself. It can't be used.

[`verify`](#verify), [`restore`](#restore) and [`compare`](#compare) stop in the same way. If
`verify` or `compare` is killed, what it had decrypted stays in the cache directory until the
next run of either, or of `backup`, which removes it.

### Verify

```bash
private-sync verify ARCHIVE --key private-sync-key.txt
```

This unpacks an Archive to a temporary directory, compares every file with the checksums in
its manifest, rebuilds the git history, runs `git fsck` on it and compares the refs. It also
rebuilds the index of each checkout, and names operations such as a rebase that were in
progress. If the Archive has [only the commits on no remote](#unusual-repositories), the
history is checked only with `--history-from`, as for a [restore](#restore-with-the-remote).

Nested repositories are checked too, and those that a restore can't complete without their
remote are listed. That doesn't change the exit code.

`verify` leaves nothing behind. An Archive made with `encrypt = false` needs no `--key`.
The key file can also be a pipe, such as `--key <(your-password-manager ...)`.

| Exit code | Meaning |
|---|---|
| 0 | the Archive is intact |
| 1 | the Archive is intact, but a problem when it was saved leaves it incomplete. The problems are listed again |
| 2 | the Archive is damaged, or it couldn't be checked, for example with the wrong key or too little space |

**An intact Archive isn't proof of who made it.** Someone who has your public key can make
one that passes.

`verify` needs room for everything in the Archive, which is often several times larger than
its file, in `~/.cache/private-sync`. It compares the free space with the size of the Archive
before it starts, and with each file before writing it. Set `XDG_CACHE_HOME` to use a
directory on another drive.

### Restore

```bash
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt
```

The directory must be empty. One that doesn't exist is created, if the directory above it
exists. The Project goes into a directory of its own there, with the name it had:

- The main checkout is in `~/restored/api`, on the branch it was on, with the unsaved work and
  private files put over it. A bare repository has the same layout as before, and gets its
  Rules file back.
- A linked worktree that was inside another checkout is in the same place in it. Any other one
  is beside the main checkout, under the name of its directory. If two have the same name,
  the later ones get git's name for the worktree, or a number. The output lists all places.
- An absolute symlink that led into the Project now leads to the restored copy. All others are
  kept as they were, and those that lead outside the Project are listed. So are committed
  symlinks with an absolute path into the Project, because changing one would be an edit.
- Stashes, staged files, deleted files and an unfinished merge, rebase, cherry-pick, revert,
  bisect or `git am` are as they were, in every checkout. `git status` says the same as in the
  original. If continuing a rebase runs programs that its todo list names in `exec` lines, the
  output lists them.
- Nested repositories are in the same places. Those with a remote are
  [completed from there](#restore-nested-repositories).
- Harmless git settings are applied. Hooks and other settings are put beside the Project,
  [turned off](#git-settings-and-hooks).
- Staged content of a worktree that wasn't restored, and detached commits of one, are kept
  under refs that the output names.
- An Archive without `history` gives directories with only the saved files, and names the
  commits they belong to.

The files are checked against the manifest first. A restore that fails or is interrupted
removes what it wrote. If it is killed, a directory called `restore-not-finished` stays there,
and nothing beside it can be relied on.

| Exit code | Meaning |
|---|---|
| 0 | everything in the Archive was restored |
| 1 | the Project was restored, but the Archive was saved with a problem, or something couldn't be put back as it was, such as a remote or a file's mode, or a nested repository still needs its remote |
| 2 | nothing was restored |

These differ from the original:

- Passwords and tokens in git's config aren't in an Archive. This covers those in URLs, and
  settings such as `http.extraHeader`. The output names the settings.
- Commits that only a reflog has aren't saved, and neither are the reflogs, apart from the
  stash list.
- Hooks and many git settings have no effect until you turn them on.
- Directories can always be written to by you, also if they were read-only.
- Files that ran with the rights of their owner or group (setuid and setgid) lose that.
- Committed files without changes have the modification time of the restore.
- Files behind a git filter have the content they had, but the filter isn't set up. Until you
  do that, for example with `git lfs install`, git may show them as changed once you touch
  them. The key of git-crypt is back in its place, if the Archive has it.
- Git LFS objects are in `.git/lfs`, where `git lfs checkout` finds them, also if `lfs.storage`
  named another place. If you turn that setting on again, move them there.
- Of a repository that git couldn't use, you get what can be used: objects, branches, reflogs
  and staged content. Refs to missing commits are left out and listed. The rest of the git
  directory is in `~/restored/api-not-in-effect/git-directory`, where git doesn't take it for
  a repository.

Restoring and verifying run nothing that is in the Archive, and use none of your git settings,
hooks or filters. An Archive can still hold programs, as any repository can. If you don't know
where one comes from, look at it before you use what is in it.

#### Restore With the Remote

An Archive with [only the commits on no remote](#unusual-repositories) needs the others.
private-sync contacts no remote, so clone it first, and name the clone:

```bash
git clone --mirror git@example.com:me/big.git base.git
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt --history-from base.git
```

All branches, tags and other refs are then as they were, wherever those of the remote are now.
Nothing in the clone changes, and you can delete it afterwards. Any other clone with the needed
commits works too.

Without `--history-from`, or if the clone lacks commits that yours build on, you get only the
saved files, with exit code 1. The output names the remotes and the commits. A remote may still
have a commit that no branch leads to: try `git -C base.git fetch origin COMMIT`. If just a
branch without work of yours is gone from the remote, everything else is restored, and the
branch is listed.

#### Restore Nested Repositories

A nested repository with a remote comes back with everything that was only in it: your
commits, branches, stashes, staged content and unsaved files. It lacks the older commits and
the files that you hadn't changed, because those are on its remote. private-sync contacts no
remote, so `restore` writes the commands that get them into a script beside the Project, prints
its path, and exits with 1:

```bash
sh ~/restored/api-get-from-remotes.sh
```

The script needs git 2.36 or later and access to the remotes. It fetches the full history and
puts back only the files that were missing, so you can edit others before you run it. Look at
the URLs first if you don't know where the Archive comes from. Passwords in URLs aren't saved,
so git may ask for them. Until then, git shows the missing files as deleted, and can't commit
or stash in that repository.

If you have other clones on this computer, no remote is needed:

```bash
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt \
  --history-from ~/code/lib --history-from ~/clones
```

Each `--history-from` names a clone, or a directory that holds several. private-sync looks in
all of them for what the nested repositories need, and for what the Project itself needs if it
was saved with [only the commits on no remote](#restore-with-the-remote). It changes nothing
there, and copies what it uses. A repository for which something is still missing stays in the
script.

**If the remote is gone**, you still have your own commits, with the full content of each file
that they changed, and all files listed under `main/` and `worktrees/` in the Archive. Lost are
the older commits and the files that you never changed.

A restored submodule has its git directory in `.git` in its own directory. git accepts that,
and `git submodule absorbgitdirs` moves it to the usual place. What was saved of a removed
submodule is in a bare repository beside the Project.

#### Git Settings and Hooks

An Archive can't show who made it, and hooks and many git settings run programs. `restore`
applies only settings from a list of harmless ones, such as your name, the upstream of each
branch, and remotes whose URLs git handles by itself. Everything else goes into a directory
beside the Project, for example `~/restored/api-not-in-effect`:

- `config`: the other settings, such as aliases, filters and `core.hooksPath`
- `worktrees/<name>/config.worktree` and `main/config.worktree`: settings for one checkout
- `hooks/`: the hooks
- `info/attributes`: attributes for this repository alone, if they choose programs

The output lists what is there and prints the commands that turn it on. They are also in
`HOW-TO-TURN-ON.txt` in that directory. Read the files first, and delete the directory when
you no longer need it. It doesn't change the exit code.

#### Restore Only Some Files

```bash
private-sync restore ARCHIVE ~/some-files --key private-sync-key.txt \
  --only main/notes/todo.txt --only worktrees/feature/.env
```

This unpacks only the files and directories you name, as plain files without a repository.
The paths are those used in the Archive: `main/` for the main checkout, or `worktrees/<name>/`
with git's name for the worktree. They stay the same below the new directory, which must be
empty, as for a full restore. `--only` can be repeated, and [`compare`](#compare) prints the
paths ready to paste.

- If the Archive doesn't have one of the paths, nothing is restored. Files that git had
  without changes are only in the history, so they need a full restore.
- The whole Archive is still read and checked, but only the named files are written. A small
  file from a large Archive needs little space.
- Symlinks are kept as they are, and the output lists them.
- The exit codes are those of a full restore.

### Compare

```bash
private-sync compare ARCHIVE ~/code/api --key private-sync-key.txt
```

After working on two machines, this lists what an Archive from the other one has that the
Project on this machine doesn't. It changes nothing in the Project and merges nothing. The
Project can have another name or be in another place here, and you can name any checkout of it.

It lists:

- **Commits** that nothing here leads to: no branch, tag or other ref, no stash, and no `HEAD`
  of a worktree. They are listed by the branch they were on, with their number and the subjects
  of a few. A branch that has another name here, or is already merged, isn't listed. The
  commits of a branch that was rebased here are, because the new ones are different commits.
- **Nested repositories**: the same for each one, compared with the repository in the same
  place here. If there is none, everything that is only in the Archive is listed.
- **Stashes** that aren't here, and **staged content** that is in no file and no commit.
- **Unsaved edits and private files**, the content of the Layers `unsaved` and `small-private`,
  that are missing here or different. The main checkout is compared with the main checkout, and
  a worktree with the one that git knows by the same name. If there is none, all of its files
  count as missing. An edit that the current commit here has isn't listed.

For a file that is different, it says which side is newer. That goes by modification times,
or by the last commit of the file if it has no uncommitted changes here. Of a directory
with many such files, only the number and the newest are shown.

Files in the Layers `everything-else` and `extras` are only counted, so that dependencies,
caches and data don't hide the rest. Deleted files aren't listed, and neither is anything that
only this machine has.

The output ends with a [`restore --only`](#restore-only-some-files) command for the files it
lists. It puts them into a new directory beside the Project, where you can look at them and copy
what you need. Paste it into bash or zsh.

| Exit code | Meaning |
|---|---|
| 0 | the Archive was compared, whether or not there are differences |
| 1 | it was compared, but the list may be incomplete, because the Archive was saved with a problem, a file here can't be read, or commits that the Archive builds on aren't here |
| 2 | it couldn't be compared |

Like `verify`, it works in `~/.cache/private-sync`. It needs room there for about twice the size
of the git history. It uses what is known of the remotes without fetching, so run `git fetch`
first if you want to leave out commits that were pushed from the other machine.

#### Bring Commits Over

Restore the whole Archive, and fetch from the copy into refs of their own:

```bash
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt
cd ~/code/api
git fetch --no-tags ~/restored/api 'refs/heads/*:refs/restored/heads/*' \
  'refs/tags/*:refs/restored/tags/*'
```

This changes none of your branches or files. The commits can then be used like any others:

```bash
git log --oneline main..restored/heads/feature
git branch feature restored/heads/feature    # or merge, or cherry-pick
```

The commits of a detached `HEAD` come from the directory of its worktree. For a stash, name the
commit:

```bash
git fetch --no-tags ~/restored/linked HEAD:refs/restored/linked
stash=$(git -C ~/restored/api rev-parse 'stash@{1}')
git fetch --no-tags ~/restored/api "$stash:refs/restored/stash-1"
git stash apply restored/stash-1
```

`git fetch` doesn't bring the files of Git LFS. Copy those before you check out such a branch:

```bash
mkdir -p .git/lfs && cp -R ~/restored/api/.git/lfs/objects .git/lfs/
```

Don't fetch into `refs/remotes`. private-sync takes commits there for commits that are on a
remote, and would no longer count them as unpushed. When you are done, remove the refs, or they
will be in every later Archive:

```bash
git for-each-ref --format='delete %(refname)' refs/restored | git update-ref --stdin
```

### Open an Archive by Hand

You don't need private-sync to open an Archive. `HOW-TO-RESTORE.txt` beside the Archives has
the commands, which use only `age` and `tar`. This is also the way to look at a damaged one:

```bash
mkdir unpacked
age --decrypt -i private-sync-key.txt ARCHIVE | tar -xzpf - -C unpacked
```

An Archive holds:

- `main/` and `worktrees/<name>/`: the saved files of each checkout
- `git/history.bundle`: a [git bundle](https://git-scm.com/docs/git-bundle) with every
  branch, tag and other ref, the commit of each detached HEAD, all stashes and staged content
- `git/objects/`, `git/packed-refs` and `git/shallow`, in place of the bundle: git's own files,
  for a shallow or partial clone
- `git/directory/`, in place of everything else in `git/`: a copy of the git directory, if git
  couldn't use it
- `git/config`, `git/hooks/` and `git/info/`: git's config without passwords, hooks, and the
  files `exclude` and `attributes`
- `git/lfs/objects/`: Git LFS objects, named by their SHA-256 checksums. `git/lfs/checked-out`
  lists those that are among the saved files of a checkout
- `git/git-crypt/keys/`: the keys of git-crypt, only in an encrypted Archive. Those of a
  linked worktree are in `git/worktrees/<name>/git-crypt/keys/`
- `git/main/` and `git/worktrees/<name>/`: what git knows of each checkout, such as which files
  are staged or deleted, the output of `git status`, and the state of an unfinished merge or
  rebase
- `nested/<number>/git/`: the same as `git/`, for each nested repository. The number is that in
  `nested_repositories` in the manifest. The saved files of nested repositories are in `main/`
  and `worktrees/`, where they were in the Project
- `RESTORE.md`: the commands that rebuild this Project with `git` and `tar`. It says which
  parts, such as git's config and hooks, they don't bring back
- `NOT-INCLUDED.md`: what was left out, and why
- `manifest.json`: the Layer, reason and SHA-256 checksum of each file, and the refs. Its
  schema is `schemas/private-sync-manifest.schema.json`

Modes, modification times and symlinks are kept, and owners aren't recorded. GNU `tar` prints
a harmless warning about `hdrcharset` for file names that aren't UTF-8.

## Threshold Options

- `--max-total-mb` (default: `50`): Maximum included bytes per repository.
- `--max-file-mb` (optional): Per-file limit that is never exceeded. Without it, the
  per-file limit is 10% of `--max-total-mb` (at least 5MB), and Oversized files are added
  back afterwards while they fit.
- `--no-size-exclusions` (optional): All-or-Nothing Mode. Nothing is Oversized or
  Trimmed, and `--max-file-mb` is ignored with a warning. Everything the ignore rules
  (the defaults or `.private-sync-ignore`) don't exclude is synced as-is if it fits
  under `--max-total-mb`. If a
  repository does not fit, private-sync prints a report of its largest files and
  directories, plus a rough estimated compressed size (see below), and skips it:
  nothing of it is synced, and its folder on the target is left as it was. The run
  carries on with the remaining repositories and exits with code 1 (or rsync's exit code,
  if an rsync run failed). The directory list ranks every directory below the
  repository root, so a large parent directory shows up even when its size is spread
  across many subdirectories. A directory whose contents all sit in one subdirectory is
  left out in favour of that subdirectory.

When the oversized report is shown, it also includes `estimated_compressed_bytes`: a
heuristic guess at the size if the tree were gzipped, based on each file's extension
(already-compressed formats like `.jar`/`.parquet`/images barely shrink; text formats
like `.txt`/`.csv`/`.json` are assumed to compress well; anything else gets a middling
estimate). This is a rough planning aid, not a substitute for actually compressing the
data.

## rsync Behavior

The generated command uses broadly compatible options:

- `-a`
- `--delete --delete-excluded`: the repository's folder on the target becomes a strict
  mirror. Anything not in the source, or excluded in this run, is deleted from it.
- `--stats`
- `--filter='P /.private-sync/'`: keeps the folder's own `.private-sync/` from being
  deleted. openrsync, the `rsync` on newer macOS versions, ignores this rule, so
  private-sync puts the directory's files back after `rsync` finishes. If you run a
  command from `--print-rsync-command` yourself with openrsync, `.private-sync/` is
  deleted from the target until the next normal run.
- `--exclude-from=<repository folder>/.private-sync/rsync-excludes.txt`. It always
  excludes `/.git` and `/.private-sync`, then each exclusion as a path anchored at the
  repository root.

`--protect-args` is intentionally not used to maintain compatibility with default macOS
`rsync` versions that do not support it.

## Upgrading From Earlier Versions

This version changes where and how repositories are synced:

- Repositories used to go to `<target>/<repository name>/` (or, with `--multi-repo`, to
  their path under the source directory). Those folders are no longer updated. Once the
  new layout has synced, delete the old folders from the target by hand.
- Earlier versions wrote `.private-sync/` into the source repository. private-sync now
  leaves such a leftover directory alone: it isn't scanned or synced, and you can delete
  it.
- The target is now a strict mirror. A file that an earlier run copied and a later run
  excludes is removed from the target. Earlier versions left it there.
- `--max-dir-mb` has been removed, and passing it is an error. Directories are no longer
  excluded by size.
- `--multi-repo` no longer syncs a source that is itself a repository; that's now an
  error. The search also stops at the first `.git` on each path and skips the default
  ignored directories. Repositories nested inside another one used to be synced
  separately and now travel only as part of the outer repository. Repositories inside
  `node_modules`, `.venv` and the like are no longer found.
- `summary.json` is schema version `2.0`:
  - The `default_ignored_exclusions` and `other_exclusions` arrays are replaced by
    `ignored`, `oversized` and `trimmed`. The flat `exclusions` array remains.
  - In each entry, `kind` is replaced by `category` and `path_type`, and `content`,
    `rule_source` and `pattern` are new. `human_size` is `null` for Ignored entries.
  - In `totals`, `default_ignored_count` and `other_excluded_count` are replaced by
    `ignored_count`, `oversized_count` and `trimmed_count`.
  - The directory-limit fields are gone. `machine`, `repo_folder` and `git_warning` are
    new.
- `summary.txt` changed the same way. The `[default_ignored]` and `[other_exclusions]`
  sections are replaced by `[ignored]`, `[oversized]` and `[trimmed]`, with the matching
  count lines. Each entry line now starts with the path type and `uncommitted` or
  `committed`. The directory-limit lines are gone, and `machine`, `repo_folder` and
  `git_warning` lines are new.
- In All-or-Nothing Mode, a repository over `--max-total-mb` is skipped and the run
  continues with the others. It used to stop the whole run.

## Development

```bash
python -m pip install -e '.[dev]'
python -m black .
python -m ruff check .
python -m pytest
```

## Notes

- Source must be a directory.
- In single-repo mode, source is synced as-is, whether or not it is a git repository.
- In multi-repo mode, at least one repository (containing `.git`) must be found below
  source, and source must not be a repository itself.
- In All-or-Nothing Mode (`--no-size-exclusions`), a repository over `--max-total-mb` is
  skipped rather than synced partially, and the other repositories are still synced.
