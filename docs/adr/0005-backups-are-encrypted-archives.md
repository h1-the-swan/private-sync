---
status: accepted
---

# Backups are dated Archives encrypted with `age`

Each run writes one new file per Project to the Target: a gzip-compressed tar stream,
encrypted with `age` to a public key in the user's config. Only post-quantum `age` keys are
accepted. This supersedes ADR 0002.

The mirror kept a single copy, so a mistake in the source replaced the good copy on the next
run. It was also unencrypted, although it held secrets and was often in a cloud folder.
Dated Archives keep earlier versions. Encrypting to a public key means that a scheduled run
holds no secret. An Archive can be opened with `age` and `tar` alone, so restoring doesn't
depend on private-sync.

## Only post-quantum keys

An Archive may sit in cloud storage for years, and someone who copies it today can keep it
until they have the means to open it. The `age` authors
[warn](https://age-encryption.org/pq-warning) that files encrypted to the older X25519 keys
may become readable to a future quantum computer, including copies taken now, and that
future versions of `age` will refuse to encrypt to those keys. Moving to a new key later
wouldn't protect the copies already taken.

private-sync therefore accepts only the hybrid keys that start with `age1pq1`, which combine
ML-KEM-768 with X25519. Any other key type is refused with the reason, and `keygen` creates
a key pair of the right type.

## The `age` program does the encryption

private-sync runs the `age` program, version 1.3.0 or later. The Python package `pyrage`
would have avoided a separate installation, but as of December 2026 no released version
supports post-quantum keys. Both use the same file format, so a later change of tool doesn't
affect existing Archives.

- `age` exits with 0 even when its input was cut short, so private-sync also checks that the
  size of the output matches the input.
- The public key is passed through a pipe, because other users of the computer can see a
  program's arguments.
- There is no fallback. If `age` is missing, too old or refuses the key, nothing is saved.

## An Archive doesn't show who made it

Anyone who has the public key can make an Archive that opens with the private key. `age`
[doesn't authenticate the sender](https://words.filippo.io/age-authentication/), so checking
an Archive shows that it is intact and nothing about its origin. private-sync therefore never
writes the public key to a Target or a log, and tells the user to keep it private. That makes
a fake less likely, and isn't a guarantee.

## Considered options

- **Keep the mirror.** It can be browsed without a tool and copies only what changed, but it
  has the problems above. Restoring or unpacking an Archive gives the same browsable files.
- **`restic`.** It deduplicates between runs. For the project measured in ADR 0004, its store
  took 34 MB for the small backup and 1.2 GB for everything, and an unchanged second run
  added nothing. The equivalent `tar.gz` files are 32 MB and 2.2 GB, and every run writes one
  in full. We chose Archives because `restic` needs its password on every run, one password
  opens the whole store, and restoring requires `restic` itself. Git history also
  deduplicated poorly: a full bundle added 11 to 14 MB per changed run, or 0.6 to 4 MB when
  commits on a remote were stored separately. `restic` remains a possible second output for
  long histories or many large Projects.
- **`age` with X25519 or SSH keys.** These work with older `age` versions, including the
  1.1.1 packaged in Ubuntu 24.04, but have the weakness described above.
- **Unencrypted Archives by default.** They are available for a Target whose config says
  `encrypt = false`, so that writing secrets in the clear is always a deliberate choice.

## Consequences

- Losing the private key makes every Archive unreadable. Setup has to tell the user to store
  a copy away from the computer.
- Opening an Archive needs `age` 1.3.0 or later, which some distributions don't package yet.
  The restore instructions beside the Archives say so.
- Each Archive is a full copy, so storage grows with every run. Old ones are kept unless the
  user sets a number to keep.
- No Archive depends on another one, but some restores need a remote or another clone. An
  Archive leaves out what nested repositories have on a remote, because third-party clones would
  otherwise make up much of it. For the Project itself, the user can choose the same with
  `only_unpushed_commits`. The Archive names the remotes.
- `age` has to be installed separately, and there is still no Python dependency. The
  "standard library only" rule becomes "keep runtime dependencies minimal". One small module
  does all encryption, so the tool behind it can change.
- An interrupted run must not leave a file that looks finished. Archives are written under a
  temporary name and renamed after every step has succeeded.
- The time in a name is in UTC, so names sort by age, and a name is never used twice.
