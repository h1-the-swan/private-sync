---
status: accepted
---

# Repositories that a bundle can't hold are saved as git's own files

The history is normally saved as a git bundle. For these repositories, an Archive has files from
the git directory in its place:

- For a shallow or partial clone, copies of its packs and loose objects. Refs, state and
  settings are saved as usual.
- For a repository that git can't use, a copy of the whole git directory, without credentials.
  This is a problem with exit code 1.

A bundle is one file that git checks when it writes and reads it, and it holds nothing that can
run. But git can only make one if it can read every commit, and a bundle can't say that a clone
lacks some. A damaged repository is also the moment when a backup matters most, so an error with
no Archive would be the worst answer.

A copied git directory can hold hooks, settings and links to other places. So `restore`
doesn't use it as a repository. It takes out what git reads as data, has git check that and
write a new index, and puts the rest beside the Project.

## Considered options

- **Always copy the git directory.** That is simple, but copies whatever damage is there without
  noticing, and every restore would have to separate data from what can run.
- **Unshallow or fetch the missing objects first.** private-sync changes nothing in a Project
  and contacts no remote.
- **Repair the repository before saving it.** Each repair can lose something, and the user may
  want to try another way. It is done on a restored copy, where nothing is at stake.

## Consequences

- An Archive of a damaged repository can be large, because loose objects and unreachable commits
  are in it.
- What a restore recovers depends on the damage. The output lists what it couldn't use.
- A later backup of the same repository, once it is repaired, has a bundle again.
