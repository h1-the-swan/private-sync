# private-sync

`private-sync` is a command-line tool that backs up whole projects, including everything you
haven't pushed: uncommitted edits, untracked and gitignored files, unpushed commits, branches
that aren't checked out, stashes, and the same for every linked worktree. Each run writes one
dated, encrypted file, an **Archive**, to a USB drive, a cloud folder or any other directory.

You decide how much to include by naming a kind of content, such as "all my own work and small
private files, without the large data". You can see the size of each choice before you set
anything up. An Archive can be opened with the standard tools `age` and `tar`, so getting your
files back doesn't depend on private-sync.

Nobody has tried this version on macOS yet. See [Known Limits](#known-limits).

- [Example](#example)
- [Requirements and Installation](#requirements-and-installation)
- [Setup and Keys](#setup-and-keys)
- [Layers and the Cut-off](#layers-and-the-cut-off)
- [Preview](#preview)
- [Rules](#rules)
- [Databases](#databases)
- [Backup](#backup)
- [Scheduled Backups](#scheduled-backups)
- [Verify](#verify)
- [Restore](#restore)
- [Compare](#compare)
- [Unusual Repositories](#unusual-repositories)
- [Nested Repositories and Submodules](#nested-repositories-and-submodules)
- [What Isn't Saved](#what-isnt-saved)
- [Sharing a Project](#sharing-a-project)
- [For AI Agents](#for-ai-agents)
- [Upgrading From 0.1.0](#upgrading-from-010)
- [Exit Codes](#exit-codes)
- [Known Limits](#known-limits)
- [Development](#development)

## Example

Look at what a backup of `~/code/api` would hold. This needs no setup and changes nothing:

```console
$ private-sync preview ~/code/api
Project: /home/me/code/api (git repository)
Checkouts: main checkout
Commits on no remote: 1

Layer                Files         Size  Total so far   As Archive
unsaved                  2         30 B          30 B        ~34 B
history                  -      ~4.0 KB       ~4.0 KB      ~4.0 KB
small-private            1         10 B       ~4.0 KB      ~4.0 KB
everything-else          2     187.0 MB     ~187.0 MB     ~69.9 MB
extras                   0          0 B     ~187.0 MB     ~69.9 MB
...
```

Create a key pair. The output includes a line that starts with `public_key`:

```bash
private-sync keygen --output ~/private-sync-key.txt
```

Put that line into `~/.config/private-sync/config.toml`, and below it a name and a directory for
the backups. The directory has to exist:

```toml
public_key = "age1pq1..."

[targets.usb]
path = "/mnt/usb/backups"
```

Make a backup:

```console
$ private-sync backup ~/code/api --to usb
Project: /home/me/code/api (git repository)
Checkouts: main checkout
Archive: /mnt/usb/backups/laptop/code/api/api_2026-01-31T093000Z_extras.tar.gz.age
Size: 69.7 MB (187.0 MB before compression)
Free on the Target: 112.4 GB
Layers: unsaved, history, small-private, everything-else, extras
Ignored, and in no Layer: node_modules (1)
```

Check it, and restore it to a new directory:

```bash
cd /mnt/usb/backups/laptop/code/api
private-sync verify api_2026-01-31T093000Z_extras.tar.gz.age --key ~/private-sync-key.txt
private-sync restore api_2026-01-31T093000Z_extras.tar.gz.age ~/restored \
  --key ~/private-sync-key.txt
```

`~/restored/api` now has the same branches, stashes, edits and private files as the original.
You can compare the two:

```console
$ diff -r --exclude=.git ~/code/api ~/restored/api
Only in /home/me/code/api: node_modules
```

Then [move the private key](#setup-and-keys) to a safe place away from this computer.

## Requirements and Installation

- **Python** 3.11 or later. There are no Python dependencies.
- **git** 2.31 or later, for projects that are git repositories.
- **[age](https://age-encryption.org)** 1.3.0 or later, with its `age-keygen`, for everything
  except `preview` and `explain`. Its
  [releases page](https://github.com/FiloSottile/age/releases) has downloads. Check
  `age --version` if you install it with a package manager: Ubuntu 24.04, for example, has
  1.1.1, which can't use the keys that private-sync needs.

From a copy of this repository:

```bash
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/private-sync --help
```

To run it as plain `private-sync`, activate the environment with `source .venv/bin/activate`, or
link `.venv/bin/private-sync` into a directory in your `PATH`. `private-sync COMMAND --help`
describes the options of each command.

## Setup and Keys

`backup` needs a key pair and a config file.

```bash
private-sync keygen --output ~/private-sync-key.txt
```

This writes the private key to a new file that only you can read, and prints the public key as a
line for the config. The public key encrypts, and only the private key can decrypt. Scheduled
backups therefore need no secret on this computer.

**If you lose the private key, every Archive is unreadable.** Nobody can recover it. Keep two
copies away from this computer, for example one in a password manager and one on paper or a USB
stick in another place. The line that starts with `AGE-SECRET-KEY-PQ-1` is all you need to keep.
Then delete the file here. Don't make a backup of the key with private-sync itself, since you
would need the key to open it.

**Keep the public key private too.** It can't open an Archive, but anyone who has it can make
one that opens with your private key, and could put a fake in place of yours. Don't store it
beside your Archives. private-sync never writes it to a Target or a log. The file from `keygen`
holds both keys.

Only post-quantum keys, which start with `age1pq1`, are accepted. The authors of `age` warn that
files encrypted to its older keys
[may become readable to a future quantum computer](https://age-encryption.org/pq-warning),
including copies that someone takes today.

### The Config File

The config is `~/.config/private-sync/config.toml`, or `private-sync/config.toml` in
`$XDG_CONFIG_HOME` if that is set.

```toml
public_key = "age1pq1..."

[targets.usb]
path = "/mnt/usb/backups"
keep = 5

[targets.cloud]
path = "~/Dropbox/backups"
```

Each `[targets.<name>]` table is a **Target**, a directory for Archives. It can have these
settings:

| Setting | Meaning |
|---|---|
| `path` | the directory. It must exist, so that a run stops if a drive isn't mounted |
| `keep` | how many Archives of each kind [to keep](#deleting-old-archives). The default is all |
| `public_key` | a key for this Target alone |
| `encrypt` | `false` writes unencrypted Archives there. They hold your secrets in the clear |

`[projects."<path>"]` tables have settings for a single Project, described under
[Saving Only Unpushed Commits](#saving-only-unpushed-commits). A setting that private-sync
doesn't know is an error.

## Layers and the Cut-off

A **Project** is a git repository with its whole history and all its linked worktrees. You can
name any of its checkouts, or a bare repository, and get the same Project. A directory without a
`.git` of its own can be a Project too. It is then a plain directory, even if it lies inside a
repository. Only its files are saved then, and a [note](#preview) says so if the repository has
history of them.

private-sync sorts the content of a Project into **Layers**, starting with what would be hardest
to replace:

| Layer | Contents |
|---|---|
| `unsaved` | modified files, and untracked files that git doesn't ignore |
| `history` | commits, branches, tags, stashes, staged content, operations in progress such as a rebase, git's config and hooks. Tracked files without changes are part of it |
| `small-private` | gitignored files that are text under 1 MB, or of any kind under 16 KB: `.env` files, keys, notes |
| `everything-else` | larger gitignored files in the main checkout, such as data and databases |
| `extras` | larger gitignored files in linked worktrees, and what your [Rules](#rules) move here |

`unsaved` and `small-private` cover every checkout. In a plain directory, all files are treated
like gitignored ones. A bare repository has no main checkout, so its large files are in
`extras`.

Any Cut-off before `extras` therefore drops the larger gitignored files of linked worktrees, such
as the results of an experiment that you run in one. [`preview`](#preview) lists the worktrees
that have some, and a [Rule](#rules) such as `everything-else /results/` keeps them in a smaller
backup. In every checkout, that Rule also moves the small or unsaved files in `results/` to this
later Layer, so check first that there are none you want in the smallest backups.

A tracked file behind a git filter, such as that of git-crypt, counts as modified as soon as its
modification time changes. Only the filter could show whether its content did, and private-sync
runs none. Files of Git LFS are compared without it.

The **Cut-off** is the last Layer that a backup includes. `--through small-private` saves
`unsaved`, `history` and `small-private`, and leaves out the rest. Without `--through`, all
Layers are saved. A Layer is always saved whole, however large it is, so the same Cut-off always
means the same kinds of content.

### Built-in Ignores

Dependencies, build output and caches are in no Layer. The output calls them Ignored:

- directories named `node_modules`, `__pycache__`, `.cache`, `.mypy_cache`, `.pytest_cache`,
  `.ruff_cache`, `.tox`, `.nox`, `dist` or `build`
- `venv`, `env` and `.venv*` directories that contain a `pyvenv.cfg`
- `target` directories with a `pom.xml` or `Cargo.toml` beside them, which hold the build output of
  Maven and Cargo
- any directory with a valid [`CACHEDIR.TAG`](https://bford.info/cachedir/)
- files matching `*.pyc`, `*.pyo`, `*.pyd`, `*.so`, `*.dylib`, `*.swp`, `*.swo`, `.DS_Store` or
  `Thumbs.db`

In a git repository they apply only to gitignored files. A tracked file, or an untracked one
that git doesn't ignore, is saved even inside a directory called `build`. In a
[repository that git can't use](#unusual-repositories), they apply to all files except the
tracked ones that private-sync can still list. [Rules](#rules) can bring back what a built-in ignore hides.

## Preview

```bash
private-sync preview ~/code/api
```

`preview` changes nothing, needs no config or key, and doesn't use the network. Its table has
one line for each Layer:

- **Size** is the content of that Layer.
- **Total so far** adds the Layers before it. It is what a backup with this Cut-off holds before
  compression, and the number to compare with [`--max-size`](#maximum-size).
- **As Archive** is the estimated size of the finished file. private-sync compresses samples of
  each file to find it. Many small files that resemble each other can compress better than the
  estimate says.

Sizes use binary units, so 1 MB is 1,048,576 bytes.

"Commits on no remote" counts the commits, of any branch, tag or worktree, that no
remote-tracking branch has. private-sync never fetches, so this and everything else it knows
about a remote dates from your last fetch or push. A bare clone normally has no remote-tracking
branches, so all its commits are counted.

The same line says if the repository has no remote at all, or no commits. These numbers follow
below it, unless they are 0:

- **Stashes**, which are saved with the history. git knows older stashes only from a list in
  `.git/logs/refs/stash`. If that is damaged or can't be read, the number is unknown and that is
  a problem. `backup` then saves the stashes that git still finds, with the newest among them.
- **Commits that only a reflog has**, such as those of a deleted branch or from before you amended
  a commit. **They aren't saved.** To keep one, find it with `git reflog` and give it a branch.
  An Archive of a [shallow or partial clone](#unusual-repositories) has all of git's object files,
  so such commits are in it too, but no branch or reflog leads to them after a restore.

Below the table, `preview` lists what deserves a look:

- **Branches with commits on no remote**, each with the date of its latest commit, newest first.
  At most 10 are shown. If a tag or a detached `HEAD` has such commits that are on no branch, their
  number follows.
- **Large content**: files over 100 MB, and directories over 100 MB that hold at least a tenth
  of their Layer. At most 10 are shown.
- **Suggested Rules** for that content, with what each line saves at every Cut-off. private-sync
  never applies them. `extras` keeps the content in the largest backup only. `never` leaves it
  out of every backup, so use that only for what you can get back or make again. No `never` is
  suggested for a directory that holds unsaved work.
- **Largest content of each Layer**, whatever its size, to show what a small Project holds. The
  list has three files or directories for each Layer and the number and size of the rest. A
  directory is named as deep as it still holds most of the content, and only its files in that
  Layer are counted. `history` isn't listed.
- **Linked worktrees with content in `extras`**, which any smaller Cut-off leaves out. Each is
  listed with its largest directory, named as deep as it still holds most of the content, and a
  line that would move that directory to `everything-else`. The numbers show how much larger a
  backup gets with the line. A Rule applies to the same path in every checkout, so no line is
  suggested where it would move a file to a later Layer or override one of your Rules. The output
  then gives the reason.
- **SQLite databases** that some Cut-offs leave out.
- **Symlinks that lead outside the Project**, grouped by the place they lead to. A backup saves
  only the symlink, so back up that data in another way if you need it. private-sync doesn't look
  at the place, which may be on a slow or disconnected drive, so a symlink whose target is missing
  is listed too. At most 10 places are shown.
- **The repository around a plain directory**, as a note, if it has tracked files there or commits
  that touch the directory. A backup of the directory doesn't have that history. The note counts the
  commits on no remote that change files in the directory. Back up the repository to save them. If
  git can't use the repository, there is no note.
- **Warnings**, such as a history over 500 MB or a Rule without an effect.
- **Problems** that would leave a backup incomplete: a file that can't be read, a file name that
  `restore` has to refuse, a repository that git can't use, or a linked worktree whose files
  can't be found. If you deleted the worktree, `git worktree prune` makes git forget it. If you
  moved it, `git worktree repair` records the new place. `backup` reads more than `preview` does
  and can find further damage. If several places have the same problem, it is shown once, with the
  first of them and the number of the others.

`--top N` sets how many entries of large content are shown, and how many of the largest in each
Layer. It also applies to the branches, the linked worktrees, the nested repositories, the
databases of each group and the places outside that symlinks lead to.

`--no-worktrees` leaves out the files of linked worktrees. Their commits and staged content
remain, because they are part of the history.

### Explain

```bash
private-sync explain ~/code/api/data/events.csv
```

This shows the Layer of a file, the reason or the Rule with its line number, and the Cut-offs
that include it. For a directory it counts the files by Layer and reason.

The Project is the nearest git repository above the path, or the nearest directory with a Rules
file. Otherwise name it with `--project DIR`. For a file in a
[nested repository](#nested-repositories-and-submodules), name the outer one, because that is
how `backup` sees the file.

### Several Projects

```bash
private-sync preview --multi-project ~/code
```

This finds every git repository below `~/code` and shows a short preview of each Project, then a
list with the estimated Archive size of each one at every Cut-off, and the totals.
`backup --multi-project` saves the same Projects.

- Each Project appears once, however many of its worktrees are found. One worktree is enough to
  bring in the whole Project, even if its main checkout is elsewhere.
- A repository inside a checkout belongs to the outer Project.
- A symlink to a repository is followed, and other symlinks aren't.
- Files and directories in no repository are **not included**. They are listed above the
  summary. Back up such a directory on its own, as a plain directory.
- Directories with a [built-in ignore](#built-in-ignores) aren't searched, unless they are
  repositories themselves. They are listed there too, like those that can't be searched.

The directory you name can't be a repository itself.

## Rules

To move content to another Layer or leave it out, write a `.private-sync-rules` file in the main
checkout, or in the top directory of a plain directory. For a bare repository, put it in the
directory that `preview` shows as the Project.

```text
# Large results that a script can rebuild
never /results/cache/
# Model checkpoints, only in the largest backup
extras *.ckpt
# Certificates, wherever they are
small-private *.pem
```

Each line is a Layer (`unsaved`, `small-private`, `everything-else` or `extras`) or `never`,
followed by a pattern. `history` can't be used, because it holds only what is in git. A comment
needs a line of its own.

Patterns work like those in a `.gitignore` file. A `/` at the start or in the middle ties the
pattern to the top of the checkout, a `/` at the end matches only directories, and a pattern
that matches a directory covers everything in it. Upper and lower case always differ.

**The last matching Rule wins**, also below a directory that an earlier line matched. This
differs from `.gitignore` and takes the place of lines that start with `!`:

```text
never data/
small-private data/labels/
```

- Rules apply to every checkout, by the path from its top. A Rules file in a linked worktree
  isn't read, so new worktrees need no setup.
- They apply to unsaved work too, so `never` can leave out a new or edited file.
- They can bring back Ignored content, as in `everything-else /dist/`. A pattern without a `/`
  at the start or in the middle does so at any depth: `small-private *.pem` also brings back the
  `.pem` files of packages in `node_modules`. Put `never node_modules/` on a later line if you
  don't want those.
- They don't change tracked files without edits, which are in the git history anyway.

A mistake in the file stops the run with a message that names the line.

To try Rules before you write them to the Project, use `--rules FILE`, or `--rules -` to read
them from standard input. They take the place of the Project's own file:

```bash
cd ~/code/api
(cat .private-sync-rules; echo 'extras /data/raw/') | private-sync preview . --rules -
```

## Databases

private-sync copies a database like any other file. If an app writes to it during the copy, the
copy may mix old and new content and be unusable. `backup` reports a file that changed while it
was copied, with exit code 1. It can't tell whether files that belong together, such as a SQLite
database and its `-wal` file, fit each other.

For an app that writes constantly, let a scheduled job dump the database to a file inside the
Project shortly before each backup. The dump is then saved like any other file:

```bash
sqlite3 app.sqlite3 ".backup 'dumps/app.sqlite3'"    # SQLite
pg_dump --format=custom --file=dumps/app.dump app    # PostgreSQL
```

Add `dumps/` to your `.gitignore`. A dump that is too large for `small-private` can be moved
there with the Rule `small-private /dumps/`, and `never /app.sqlite3` then leaves out the live
file.

## Backup

```bash
private-sync backup ~/code/api --to usb --through small-private
```

This writes one new Archive and changes nothing in the Project. Each Archive is a complete copy
up to its Cut-off and needs no earlier one. The parts that a remote has to supply are named
under [Saving Only Unpushed Commits](#saving-only-unpushed-commits) and
[Nested Repositories and Submodules](#nested-repositories-and-submodules). At the end, `backup`
prints the size, the [free space](#free-space) on the Target, the Layers it left out, the
databases that aren't in the Archive, the symlinks in it that lead outside the Project, notes such
as the one on the repository around a plain directory, and any problems. `NOT-INCLUDED.md` in the
Archive has the full lists.

`--no-worktrees` leaves out the files of linked worktrees. `--multi-project` saves
[every Project below a directory](#several-projects), each in an Archive of its own. If one
fails, the others are still saved, and a summary at the end has one line for each.

### Where Archives Go

```text
/mnt/usb/backups/laptop/code/api/api_2026-01-31T093000Z_small-private.tar.gz.age
└─ Target ─────┘ │      │        │   │                  └─ Cut-off
                 │      │        │   └─ time in UTC
                 │      │        └─ Project
                 │      └─ path of the Project below your home directory
                 └─ Machine
```

- The Machine is the short hostname, or the name you give with `--machine`.
- A Project outside your home directory goes to `<target>/<machine>/_root/<absolute path>/`.
  Your home directory itself can't be backed up as one Project.
- With `--no-worktrees`, the Cut-off in the name is followed by `_no-worktrees`.
- `HOW-TO-RESTORE.txt` beside the Archives says how to open them.

Use different `--machine` names where Projects would otherwise share a directory:

- Several users of one computer write to the same Target. The path doesn't contain the user
  name.
- The paths of two Projects differ only in letter case, and the Target ignores case, as many USB
  drives and cloud folders do. Within one `--multi-project` run, private-sync refuses the second
  one.

A plain directory without any content is a problem with exit code 1, because its drive may not be
mounted. A repository without commits and files gets a note.

### Maximum Size

`--max-size 500MB` saves nothing if the content is larger than that before compression, so a
scheduled backup can't grow unnoticed. The run stops with exit code 2 before it writes anything
to the Target. With `--multi-project`, the limit applies to each Project.

`preview` estimates the size of the history, while `backup` measures it, so the two can differ a
little.

### Free Space

After each Archive, `backup` prints how much space is free on the Target. Before it writes one, it
prints a warning to standard error if the Archive may not fit:

```text
private-sync: warning: the Archive of /home/me/code/api may not fit on the Target. Its estimated size is about 69.7 MB, and 41.0 MB are free. The backup goes on, because the estimate can be too high
```

The warning doesn't change the exit code. If the Target does get full, the run removes the
unfinished Archive and stops with exit code 2. Old Archives that `keep` would delete still take
up space at that point, because they go only after the new one is complete.

With `--multi-project`, each Project is compared with the space that is free when its turn
comes. If a Target doesn't report its free space, or doesn't answer within 10 seconds,
`backup` says nothing about it. Some file systems don't take a quota into account.

### Deleting Old Archives

By default, private-sync never deletes an Archive. With `keep = 5` in the table of a Target, the
newest 5 stay after each backup, including the new one. The output lists every file it deletes.

- Only Archives of the same Project, Machine, Cut-off and `--no-worktrees` setting are counted
  together. Daily small backups never push out a monthly full one.
- Nothing is deleted after a run with a problem, or by a backup that has no content.
- Only files whose whole name is one that private-sync gives are deleted. To keep a certain
  Archive, rename it.
- A Project is known by its path. After you move or rename it, its old Archives stay until you
  delete them. If a different Project takes over the path, the Archives of both count together.
- Unencrypted Archives and those for an earlier key count as well.
- An Archive with a later date than the new one, from a time when the clock was wrong, is left
  alone. The output mentions it.

If an old Archive can't be deleted, the output says so and the exit code stays 0, because the
new one is complete. [Verify](#verify) a recent Archive now and then, before the last good one
is gone.

### Interrupted and Overlapping Runs

Only one backup of a Project runs at a time. A second one stops with exit code 2. Ctrl-C,
SIGTERM or a closed terminal ends a run and removes the unfinished Archive.

After a power failure or a killed process, a file that ends in `.partial` can stay on the
Target. It can't be used. The next backup of the same Project removes it, along with the
temporary files. If you emptied the cache directory in the meantime, delete the `.partial` file
yourself.

Temporary files go to `~/.cache/private-sync`, or `private-sync` in `$XDG_CACHE_HOME`. During a
backup it needs room for about twice the size of the git history. Set `XDG_CACHE_HOME` to use
another drive. A Target can't be in this directory, or the other way round. `preview` and
`explain` use it only for a sparse checkout with a sparse index, to give git a copy of the index.
git could otherwise write into the repository while it reads the original.

## Scheduled Backups

A common arrangement is a frequent small backup of everything, and a full one now and then:

```bash
private-sync backup --multi-project ~/code --to usb --through small-private   # daily
private-sync backup --multi-project ~/code --to usb                           # monthly
```

With `keep` set for the Target, each kind has its own count.

The exit code says what happened, and your schedule should act on it: 0 means that everything
was saved, 1 that Archives were saved but a problem leaves one incomplete, and 2 that at least
one Project wasn't saved. Make sure that a failure reaches you.

**With cron**, use a small script. cron runs with a short `PATH`, so set one that has
`private-sync`, `age` and `git`. This script, `~/bin/backup-projects`, prints something only if
there is a problem, which cron then mails to you if the computer can send mail:

```sh
#!/bin/sh
PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
output=$(private-sync backup --multi-project "$HOME/code" --to usb \
  --through small-private 2>&1)
code=$?
case $code in
  0) ;;
  1) echo "Backup saved with a problem:"; echo "$output" ;;
  *) echo "Backup FAILED, at least in part:"; echo "$output" ;;
esac
exit $code
```

Make it executable with `chmod +x`, and add a line with `crontab -e`:

```text
0 13 * * * $HOME/bin/backup-projects
```

**With systemd**, write two files in `~/.config/systemd/user/`. First `private-sync.service`:

```ini
[Unit]
Description=Back up projects with private-sync

[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/.local/bin/private-sync backup --multi-project %h/code --to usb --through small-private
```

Then `private-sync.timer`. `Persistent=true` catches up on a run that was missed while the
computer was off:

```ini
[Unit]
Description=Run private-sync every day

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

Start it with `systemctl --user enable --now private-sync.timer`. systemd treats exit codes 1
and 2 both as a failed unit. `systemctl --user --failed` shows it,
`journalctl --user -u private-sync` has the output, and an `OnFailure=` line in `[Unit]` can
start another unit that notifies you. The timer runs only while you are logged in, unless you
turn on lingering with `loginctl enable-linger`.

## Verify

```bash
private-sync verify ARCHIVE --key private-sync-key.txt
```

`ARCHIVE` stands for the path of an Archive. This unpacks it to a temporary directory, compares
every file with its recorded checksum, rebuilds the git history, runs `git fsck` on it and
compares the branches, tags and other refs. Nothing is kept. The first line of the output starts
with `Intact` if all is well.

- `--key` can also be a pipe, such as `--key <(your-password-manager ...)`, so the key never has
  to be a file on this computer. An unencrypted Archive needs no key.
- `verify` needs room in the cache directory for the whole unpacked content, which can be
  several times the size of the Archive.
- An Archive with [only the unpushed commits](#saving-only-unpushed-commits) needs
  `--history-from`, as for a restore. Without it, only the files are checked. The output says so,
  and the exit code is 1.
- Exit code 1 can also mean that the Archive is intact, but that a problem when it was saved
  leaves it incomplete. The problems are listed again.

**An intact Archive isn't proof of who made it.** `age` doesn't record
[who encrypted a file](https://words.filippo.io/age-authentication/), so someone who has your
public key can make an Archive that passes.

## Restore

```bash
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt
```

The directory must be empty or not exist yet. private-sync checks all files first, and a restore
that fails removes what it wrote. Nothing in an Archive is run.

- The main checkout is in `~/restored/api`, on the branch it was on. Linked worktrees are beside
  it, or inside it if that is where they were. The output lists all places.
- Unsaved edits, deleted files, staged content, stashes and an unfinished merge, rebase or
  similar are as they were. `git status` says the same as in the original.
- Private files are in their places, with their modification times. Committed files without
  changes have the time of the restore. A Cut-off or Rule that left some out is named in the
  output.
- Files have the bytes they had, whatever git's settings for line endings are here. They have
  their modes too, so nobody can read a file who couldn't before.
- Absolute symlinks that led into the Project now lead to the restored copy. The output lists
  those that lead elsewhere.
- An Archive made with `--through unsaved` has no history, so it gives directories with just the
  saved files.

Some things are deliberately different or need a step from you:

- **Hooks and many git settings are turned off**, because they can run programs and an Archive
  can't show who made it. Harmless settings, such as your name, the remotes and the upstream of
  each branch, are applied. The others are in `~/restored/api-not-in-effect`. Read them, and use
  the commands in the output, which are also in `HOW-TO-TURN-ON.txt` there. A remote with a
  relative path as its URL is among them.
- **Passwords and tokens in git's config** aren't in an Archive, including those in URLs. The
  output names the settings.
- **Files behind a git filter**, such as those of Git LFS, have the content they had. The filter
  itself isn't set up. Run `git lfs install`, for example, or git may show them as changed.
- **A directory that git would take for a repository**, such as a bare repository kept as test
  data, is listed with exit code 1. If its settings could run a program, its `HEAD` is called
  `HEAD-not-in-effect`. Rename it to use the repository.
- **Files whose name some system takes for `.git`**, such as `.GIT` or `git~1`, are left out and
  listed, with exit code 1. They are in the Archive, so you can get them
  [by hand](#by-hand).
- **Nested repositories that have a remote** need
  [one more step](#completing-nested-repositories).

### Restoring Only Some Files

```bash
private-sync restore ARCHIVE ~/some-files --key private-sync-key.txt \
  --only main/notes/todo.txt --only worktrees/feature/.env
```

This unpacks the named files and directories, as plain files without a repository. Paths are
those in the Archive: `main/` for the main checkout, and `worktrees/<name>/` for a linked
worktree, with git's name for it. If one of them isn't there, nothing is restored. Tracked files
without changes are only in the history, so they need a full restore.

### On Another Machine

Install private-sync, git and `age` there, and copy the Archive and the private key to it, or
connect the drive. No config is needed. `verify` and `restore` work as above. Linked worktrees
are set up for their new places, and the Project doesn't have to have the same path as before.

If the Project is on that machine already, [`compare`](#compare) lists what the Archive has that
is missing there.

### By Hand

Without private-sync, `age` and `tar` open an Archive:

```bash
mkdir unpacked
age --decrypt -i private-sync-key.txt ARCHIVE | tar -xzpf - -C unpacked
```

For an unencrypted Archive, whose name ends in `.tar.gz`, use `tar -xzpf ARCHIVE -C unpacked`.
If `age` prints an error, the key is a different one or the file is damaged, and what was
unpacked is incomplete.

`RESTORE.md` in the new directory has the `git` commands that rebuild this Project, and says
which parts they don't bring back. An Archive holds:

| Path | Contents |
|---|---|
| `main/`, `worktrees/<name>/` | the saved files of each checkout, also of nested repositories |
| `git/history.bundle` | a [git bundle](https://git-scm.com/docs/git-bundle) with all commits, branches, tags, stashes and staged content |
| the rest of `git/` | config, hooks, and what git knows of each checkout. Shallow and partial clones, and repositories that git can't use, have git's own files here in place of the bundle |
| `nested/<number>/git/` | the same for each nested repository |
| `RESTORE.md`, `NOT-INCLUDED.md` | how to restore, and what was left out and why |
| `manifest.json` | the Layer, reason and SHA-256 checksum of each file, the refs, and problems. The format is in [`schemas/private-sync-manifest.schema.json`](schemas/private-sync-manifest.schema.json) |

## Compare

```bash
private-sync compare ARCHIVE ~/code/api --key private-sync-key.txt
```

After working on two machines, this lists what an Archive from one has that the Project on the
other doesn't. It changes nothing in the Project and merges nothing. The Project can have
another name or place here. The output has:

- **commits** that no branch, tag, stash or worktree here leads to, by the branch they were on.
  The commits of a branch that was rebased here are listed, because the new ones are different
  commits
- **stashes** and **staged content** that aren't here. If git's list of the stashes here is
  damaged or can't be read, the output says so, because older ones can then count as missing
- **unsaved edits and private files** (the Layers `unsaved` and `small-private`) that are
  missing or different here, and which side is newer
- the same for each nested repository

Files in `everything-else` and `extras` are only counted, so that data and caches don't hide the
rest. Deleted files, and anything that only this machine has, aren't listed. Run `git fetch`
first if the other machine may have pushed.

At the end is a `restore --only` command that unpacks the listed files into a new directory,
where you can look at them and copy what you need. It is written for bash or zsh.

### Bringing Commits Over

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

Don't fetch into `refs/remotes`. private-sync would take the commits for ones that are on a
remote, and no longer count them as unpushed.

To bring over a stash, name its commit. For a detached `HEAD`, fetch from the directory of its
worktree:

```bash
stash=$(git -C ~/restored/api rev-parse 'stash@{0}')
git fetch --no-tags ~/restored/api "$stash:refs/restored/stash-0"
git stash apply restored/stash-0
git fetch --no-tags ~/restored/api-feature HEAD:refs/restored/feature-head
```

`git fetch` doesn't bring the files of Git LFS. Copy those before you check out such a branch:

```bash
mkdir -p .git/lfs && cp -R ~/restored/api/.git/lfs/objects .git/lfs/
```

When you are done, remove the refs, or they will be in every later Archive:

```bash
git for-each-ref --format='delete %(refname)' refs/restored | git update-ref --stdin
```

## Unusual Repositories

private-sync contacts no remote and runs none of your git filters, whatever the repository looks
like.

**Git LFS.** Files are saved as they are on disk, with their full content, and get their Layer
like gitignored files. The history also gets the LFS objects that only this computer may have:
those that commits on no remote, stashes or staged content need. The output says how many others
were left out because they are on a remote. A needed object that is missing here is a problem.

**git-crypt.** Files are saved with their decrypted content. The key is saved only in an
encrypted Archive, because it can decrypt the repository. For an unencrypted one, the output
says that the key was left out, and you should keep a copy of it elsewhere.

**Shallow and partial clones** are saved without the history that they lack. `NOT-INCLUDED.md`
names the remotes that have it.

**A bare repository** in a project directory, as `.git` or as `.bare` with a `.git` file that
points at it, belongs to the Project of that directory, together with its worktrees. Loose files
beside it, in no worktree, are listed in a note and not saved. The same goes for files that
someone has put into the directory of a bare repository such as `project.git`.

**A repository that git can't use**, for example because it is damaged, is a problem with exit
code 1. The Archive then has a copy of the git directory without passwords, and all files, split
by size like gitignored ones. If private-sync can't list the tracked files,
[built-in ignores](#built-in-ignores) apply to them as well, such as to those in a directory
called `build`. `restore` recovers the commits, branches and staged content that are usable, and
puts the rest beside the Project. The output lists the place for each repository. The same
happens if git refuses a repository because another user owns it, which
`git config --global --add safe.directory <path>` changes. A submodule that has lost its `.git`
file is a problem too, and its files are split in the same way.

### Saving Only Unpushed Commits

By default, an Archive has the whole history and needs no remote. If a Project has a very large
history that is also on a remote, you can leave out the commits that are there. Add this to the
config, with the path that `preview` shows as the Project:

```toml
[projects."~/code/big"]
only_unpushed_commits = true
```

**A restore then needs the remote.** What is on it is known from your last fetch or push. If
someone has deleted a branch there since, or overwritten it with a force push, those commits may
be lost. Run `git fetch` before a backup to be sure. `preview` and `backup` say when the setting
is in use. It needs a remote with remote-tracking branches, and doesn't apply to shallow and
partial clones.

To restore such an Archive, clone the remote first and name the clone:

```bash
git clone --mirror git@example.com:me/big.git base.git
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt --history-from base.git
```

All branches and tags are then as they were at the time of the backup. Nothing in the clone
changes, and you can delete it afterwards. Any other clone with the needed commits works too.
Without `--history-from` you get only the saved files, with exit code 1, and the output names
the remotes and the commits. Restore to a new directory once you have the clone. `verify` needs
`--history-from` in the same way, so a scheduled one needs a clone that you keep up to date.

## Nested Repositories and Submodules

A clone or submodule inside a Project is saved with it, also in a gitignored directory or in
`node_modules`. Its files get their Layers from its own git state. The Rules of the outer
Project apply to them, and a Rules file in the nested repository has no effect.

| Content of a nested repository | Saved? |
|---|---|
| modified, untracked and private files | yes, by Layer like all others |
| commits on no remote, stashes, staged content, hooks and settings | yes, with `history` |
| all commits, if it has no remote, or no remote-tracking branches as in a bare clone | yes, with `history` |
| commits and unchanged files that are on a remote | **no, a restore gets them from there** |

An Archive therefore hardly grows with the clones in a Project, but they can be restored in full
only with their remotes or with other clones. `NOT-INCLUDED.md` lists them. If a remote may
disappear, keep a copy of the clone elsewhere, or remove the remote from it, and its full
history is saved.

- A submodule that isn't initialised has nothing to save, and is listed.
- A bare repository is saved too, except in a gitignored directory with a built-in ignore, where
  tools keep caches of that kind. A note names it.
- If a nested repository has a linked worktree outside the Project, its commits are saved and
  its files aren't. A note has its path.
- Commits left over from a submodule that was removed from the checkout are saved if they are on
  no remote. `restore` puts them in a bare repository beside the Project.
- A `never` Rule for the directory leaves out the whole repository, **including commits that are
  on no remote**. The output says how many repositories were left out. A Rule with a Layer
  applies to the files, while the commits stay in `history`.

### Completing Nested Repositories

A nested repository with a remote comes back with your commits, stashes and changed files. The
older commits and the files you hadn't changed are missing until you get them from the remote.
`restore` writes a script that does so, prints its path, and exits with 1:

```bash
sh ~/restored/api-get-from-remotes.sh
```

If nothing else is missing, the output starts by saying that the Project itself is complete. When
the Archive has less than the whole Project, because of a Cut-off for example, it says that
everything the Archive has of the Project is restored.

The script needs git 2.36 or later and access to the remotes. If you don't know where the
Archive comes from, look at the URLs in it first. It keeps the files that are there, so you can
work on them before you run it. Until then, git shows the missing files as deleted, and can't
commit in that repository.

If you have other clones on this computer, no remote is needed:

```bash
private-sync restore ARCHIVE ~/restored --key private-sync-key.txt \
  --history-from ~/code/lib --history-from ~/clones
```

Each `--history-from` names a clone, or a directory with several. Submodules and other clones
inside them are used as well. private-sync changes nothing there.
What is still missing stays in the script.

A restored submodule has its git directory in its own directory. git accepts that, and
`git submodule absorbgitdirs` moves it to the usual place.

## What Isn't Saved

`NOT-INCLUDED.md` in each Archive lists what that backup left out. In general, these aren't
saved:

- Layers after the Cut-off, content with a built-in ignore, and what a `never` Rule matches
- the history of a plain directory in a repository around it
- what nested repositories have on a remote, and the same for a Project that is set to
  [save only unpushed commits](#saving-only-unpushed-commits)
- commits that only a reflog leads to, such as those of a deleted branch, and the reflogs
  themselves. Stashes are saved
- passwords and tokens in git's config
- your global git config, and hooks outside the repository
- Git LFS objects that only commits on a remote need
- sockets, pipes and devices, which are listed as notes
- empty directories, owners, extended attributes and access control lists. Hard links become
  separate files, and setuid and setgid bits are dropped

Symlinks are saved as links and never followed, so content they lead to outside the Project
isn't saved. `preview`, `backup` and `NOT-INCLUDED.md` list the symlinks that lead there, apart
from Ignored ones. Another checkout of the Project and its git directory count as inside. A path
that gets back into the Project through a symlink elsewhere counts as outside, unless you named
the Project by that path or the symlink is on the way to your home directory.

## Sharing a Project

An Archive recreates your whole setup, with secrets, so don't use one to give a project to
someone else. A [git bundle](https://git-scm.com/docs/git-bundle) holds only the history you
choose, in one file:

```bash
cd ~/code/api
git bundle create ../api.bundle main
git bundle verify ../api.bundle
```

**The bundle has everything that was ever committed to that branch**, including files that were
deleted later, and passwords that were removed in a later commit. Check before you send it. The
first command lists every file name in the history, and the second one finds the commits that
added or removed a text:

```bash
git log --format= --name-only main | sort -u
git log --oneline -S'password' main
```

If the history isn't fit to share, `git archive --format=tar.gz -o ../api.tar.gz main` packs
just the current files.

To encrypt the bundle, ask the other person for a public key of theirs. They create a key pair
and send you `friend.pub`:

```bash
age-keygen -pq -o friend-key.txt
age-keygen -y friend-key.txt > friend.pub
```

You encrypt to it, and send the result:

```bash
age -R friend.pub -o ../api.bundle.age ../api.bundle
```

They decrypt it and clone from the bundle:

```bash
age --decrypt -i friend-key.txt -o api.bundle api.bundle.age
git clone -b main api.bundle api
```

## For AI Agents

`preview --json` and `explain --json` print one JSON document to standard output, and nothing
else. They change nothing, need no setup and don't use the network, so an agent can run them
freely. `backup`, `restore` and `keygen` write files, so run those only when the user asks for
it. Never ask for the private key.

[`schemas/private-sync-output.schema.json`](schemas/private-sync-output.schema.json) describes
every field and code. Read it before you use the output. In short:

- `document` is `preview`, `previews`, `explanation` or `error`, and names the field with the
  content. An error has a `code` and a `message`, and exit code 2.
- `preview --multi-project --json` prints a `previews` document. Each entry of its `projects`
  has a `preview` or an `error`. If any has an `error`, the exit code is 2, although the other
  previews are complete.
- Act on codes, which are stable. Messages may be reworded.
- Sizes are integers in bytes. Fields that hold estimates say so.
- Long lists, also those of problems and notes, are cut at `--top N`. `items` has the entries,
  and `omitted` has the number and size of the rest.
- A path that starts with a double quote is quoted. The schema says how to turn it back into the
  name.
- Two runs on an unchanged Project print the same bytes.

To help a user choose what to back up:

1. **Look at the Project.** Check `has_problems`, then `cut_offs` for the size of each possible
   backup, `large_items` for what makes it large, `largest_by_layer` for what each Layer mostly
   holds, and `worktrees_with_extras` and `databases` for data that a smaller backup leaves out.
   `outside_links` has symlinks to data outside the Project, which no backup of it saves.
   `only_here` has the branches with commits on no remote, the stashes, and the number of commits
   that only a reflog has. No backup saves those, except that of a shallow or partial clone, where
   nothing leads to them after a restore.

   ```bash
   private-sync preview ~/code/api --json > before.json
   ```

2. **Look closer** at a path if you need to know what is in it, or why it is in its Layer.

   ```bash
   private-sync explain ~/code/api/data/raw --json
   ```

3. **Try Rules without writing them.** Each large item and each entry of `worktrees_with_extras`
   has `suggestions` to start from.
   `--rules -` takes the place of the Project's own Rules, so put those first if
   `rules.file_exists` is true.

   ```bash
   (cat ~/code/api/.private-sync-rules; echo; echo 'extras /data/raw/') |
     private-sync preview ~/code/api --json --rules - > after.json
   ```

4. **Compare** `cut_offs` in the two documents, and check that `warnings` has nothing new. A
   line can have no effect or match more than you meant.

5. **Show the user the lines you propose**, with what each one saves at the Cut-off they use.
   Write them to the Rules file only if they agree.

**Leave it to the user whether content can be made again.** A suggestion with
`needs_confirmation` puts the content in no backup at all. The facts in each large item, such as
extensions, the newest modification time and which other checkouts have it, help you explain it,
but they are only hints: a gitignored directory of results may have taken weeks to compute. If
the user isn't sure, propose `extras`.

The output contains names of files, worktrees and remotes, and lines of the Rules and of
`.gitignore` files. It never contains other file contents, and credentials are removed from
URLs.

## Upgrading From 0.1.0

Version 0.1.0 copied files to a mirror with `rsync`, up to a size limit. This version writes
encrypted Archives, and chooses content by Layer. You need Python 3.11 and `age`, and the
[setup](#setup-and-keys) above. rsync is no longer used.

**Commands.** `private-sync <source> <target>` is now
`private-sync backup <project> --to <target>`, where `<target>` is a name from the config.
`--machine` works as before. Removed options stop the run with a message that names the
replacement:

| Removed | Use |
|---|---|
| `--multi-repo` | `backup --multi-project` |
| `--max-total-mb` | `backup --through LAYER` to choose the content, and `--max-size` to stop a larger backup |
| `--max-file-mb` | a [Rule](#rules) for the large file |
| `--no-size-exclusions` | nothing, as Layers are always whole. `--max-size` sets a limit |
| `--print-rsync-command`, `--human-readable` | `preview` |
| `--summary-json` | `preview --json`, and `manifest.json` in each Archive |
| `--init-ignore` | a `.private-sync-rules` file, with the lines that `preview` suggests |

Adapt scheduled runs, and check their first exit codes.

**The ignore file.** `.private-sync-ignore` is replaced by [`.private-sync-rules`](#rules).
While a Project has only the old file, `preview` and `backup` stop and print the same patterns
as Rules. Copy those lines to the new file, run `preview`, and delete the old file. If both are
there, only the Rules count. The old file replaced the built-in ignores, while Rules add to
them, so they needn't be copied.

**Old mirrors** stay on the drive, and private-sync never touches them. They aren't encrypted,
so delete them, but only once you have a new Archive that passes `verify`. The simplest way is
to give the Target a new, empty directory and later delete the old one whole. If you keep the
same directory, the Archives go into the same folders as the mirrors, and you have to pick out
the old files and the hidden `.private-sync` directory by hand.

## Exit Codes

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `preview` | a backup would be complete | a problem would leave a backup incomplete | there is nothing to show |
| `explain` | the path is explained | it has a problem that would leave a backup incomplete | it can't be explained |
| `keygen` | the key was written | | it wasn't |
| `backup` | everything asked for was saved | an Archive was saved, but a problem leaves it incomplete | nothing was saved |
| `verify` | the Archive is intact | it is intact, but was saved with a problem, or its history needs `--history-from` to be checked | it is damaged or can't be checked |
| `restore` | everything asked for was restored | the Archive was saved with a problem, or something couldn't be put back or needs its remote | nothing was restored |
| `compare` | the Archive was compared, with or without differences | the list may lack something or have too much | it couldn't be compared |

With `--multi-project`, the exit code is the highest of all Projects, so 2 means that at least
one wasn't saved. A wrong command line also gives 2. Warnings, and notes such as a database that
the Cut-off leaves out, a symlink that leads outside the Project, a repository around a plain
directory or a file deleted before it could be copied, don't change the exit code.

## Known Limits

- **Nobody has tried it on macOS yet.** It is developed and tested on Linux. On a Mac, verify
  and restore an Archive before you rely on it. It doesn't run on Windows, except in WSL.
- **Git LFS and git-crypt support wasn't tested with the real tools.** The tests use files made
  in the same format. If you use either, do a trial restore.
- Each Archive is written in full. There is no deduplication between runs, so frequent full
  backups of large Projects need a lot of space.
- A running app's files are copied as they are at that moment. See [Databases](#databases).
- What is on a remote is known only from your last fetch or push.
- In a repository with a [split index](https://git-scm.com/docs/git-update-index#_split_index),
  git sets the time of a file in `.git` whenever it reads the index, so `preview` and `backup`
  do too. Nothing else in a Project ever changes.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
.venv/bin/python -m black --check .
```

[`CONTEXT.md`](CONTEXT.md) defines the terms, [`docs/adr/`](docs/adr) records the design
decisions, and [`CLAUDE.md`](CLAUDE.md) has the constraints that every change must keep. Those of
single areas are in [`.claude/rules/`](.claude/rules).
