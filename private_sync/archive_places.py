"""Check that the parts of an Archive don't claim the same place in the Project.

A restore puts each Checkout where it was, relative to the others. The paths come from
the manifest, which anyone may have written. If a file of one Checkout could be inside
another one, a symlink there might lead it anywhere, and files could be replaced. No
backup makes such an Archive, because a scan stops at any other Checkout.

What only the history has isn't covered, since git may track files where another
repository has a Checkout now.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from private_sync.archive_reader import ArchiveError
from private_sync.manifest_reader import Manifest, SavedCheckout
from private_sync.paths import display_path


def is_where_its_files_are(
    checkout: SavedCheckout, nested: Manifest, project: Manifest
) -> bool:
    """Whether the path of a nested Checkout agrees with its directory in the Archive.

    If a Checkout and its `.git` file were copied, an Archive can have the path of one
    and the files of the other. Such a Checkout has no known place in the Project.
    """
    if checkout.worktree is None and checkout.path != nested.path:
        return False
    return any(
        checkout.path
        == f"{outer.path}/{checkout.directory[len(outer.directory) + 1 :]}"
        for outer in project.checkouts
        if checkout.directory.startswith(f"{outer.directory}/")
    )


def check_places(manifest: Manifest, directories: Iterable[str]) -> None:
    """Raises ArchiveError if two Checkouts or repositories have the same path, or if a
    file or one of `directories` is in the place of another Checkout."""
    places: dict[str, str] = {}  # The directories of Checkouts by their old path.
    others: set[str] = set()
    for repository in (manifest, *manifest.nested):
        included = [item for item in repository.checkouts if item.is_included]
        has_main = False
        for checkout in included:
            assert checkout.path is not None
            is_main = checkout.worktree is None
            has_main |= is_main
            if repository is manifest:
                if is_main and checkout.path != manifest.path:
                    raise _clash(checkout.path)
            elif not is_where_its_files_are(checkout, repository, manifest):
                continue
            if checkout.path in places:
                raise _clash(checkout.path)
            places[checkout.path] = checkout.directory
        # The path of any other one without its main checkout only says where git would
        # look for that, and another repository can be there. No restore uses it.
        if not has_main and (repository is manifest or repository.is_bare):
            if repository.path in others:
                raise _clash(repository.path)
            others.add(repository.path)
    for path in places.keys() & others:
        raise _clash(path)

    holding = {above for path in places for above in _above(path)}
    names = _names_by_checkout(manifest, directories)
    for path, directory in places.items():
        if path not in holding:
            continue  # There is no other Checkout inside this one.
        for name in names.get(directory, ()):
            place = f"{path}/{name}"
            while len(place) > len(path):
                if place in places:
                    raise _clash(place)
                place = place.rpartition("/")[0]


def _names_by_checkout(
    manifest: Manifest, directories: Iterable[str]
) -> dict[str, list[str]]:
    """The relative paths of the files and directories of each Checkout."""
    found = {name: list(files) for name, files in manifest.files_by_checkout.items()}
    known = {
        checkout.directory
        for repository in (manifest, *manifest.nested)
        for checkout in repository.checkouts
        if checkout.is_included
    }
    for path in directories:
        directory = path
        while directory and directory not in known:
            directory = directory.rpartition("/")[0]
        if directory and directory != path:
            found.setdefault(directory, []).append(path[len(directory) + 1 :])
    return found


def _above(path: str) -> Iterator[str]:
    while path := path.rpartition("/")[0]:
        yield path


def _clash(path: str) -> ArchiveError:
    return ArchiveError(
        "the Archive can't be trusted: two parts of it have the same place, "
        f"{display_path(path)}"
    )
