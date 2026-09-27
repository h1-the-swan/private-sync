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
