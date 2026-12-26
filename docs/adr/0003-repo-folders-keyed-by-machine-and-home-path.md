---
status: accepted, amended for Archives (see Amendment)
---

# Repo Folders are keyed by Machine and home-relative path

Each Repo's folder on the Target is `<Target>/<machine>/<path relative to $HOME>`, for
example `/mnt/usb/laptop/code/acme/api/`. Repos outside `$HOME` use their
absolute path under a `_root` marker, as in `<Target>/<machine>/_root/mnt/data/project/`.
The Machine name defaults to the short hostname and can be overridden with `--machine`.
Single-repo and multi-repo runs use the same scheme.

Earlier versions used the Repo's basename in single-repo mode and its path relative to the
Repos Root in multi-repo mode. Once the Target became a strict mirror (ADR 0002), both
became unsafe. Two Repos named `api` in different parents would share one folder, and each
run would delete the other's files. The same Repo synced from a Mac and from WSL to a
shared cloud Target would clobber itself in the same way. Mixing the two modes produced two
copies of one Repo in different places.

## Consequences

- Paths on the Target are longer by one Machine level plus the Repo's path under `$HOME`.
- Existing Targets written in the old layout are not migrated or detected. Their basename
  folders are left in place and stop being updated, and the README notes that users should
  remove them by hand.

## Amendment: Repo Folders hold Archives

With ADR 0004 and ADR 0005, the unit of backup is a Project and the Target holds Archives.
The location scheme above still applies, with these changes:

- A Repo Folder holds the dated Archives of one Project from one Machine, and is no longer a
  mirror. A run adds a file to it and doesn't touch the older ones, unless the user has set a
  number of Archives to keep.
- The path comes from the Project's main checkout, or from the bare directory of a bare
  repository. If that is `<project>/.git`, or `<project>/.bare` with a `.git` file pointing
  at it, the path is that of `<project>`. A run started in a linked worktree therefore writes to the same Repo Folder as
  one started in the main checkout.
- Separate Repo Folders still matter. Archives of different Projects in one folder could be
  confused with each other, and old Archives are counted and deleted per Project.
- One Project can lie inside another's directory, so a Repo Folder can contain another Repo
  Folder. Each run handles only the Archives directly in its own.
- Mirrors written by earlier versions are left alone. Users delete them by hand once they
  have a verified Archive.
