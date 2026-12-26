from __future__ import annotations

import ipaddress
import os
import socket
import unicodedata
from pathlib import Path

from private_sync.paths import display_path
from private_sync.project import Project

OUTSIDE_HOME_MARKER = "_root"


def default_machine() -> str:
    hostname = socket.gethostname()
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return hostname.split(".")[0]
    return hostname  # Shortening an IP address would merge different Machines.


def check_machine(name: str) -> str:
    """Return `name` if it can be used as one folder level on the Target."""
    if not name.strip() or name != name.strip() or "/" in name or name in (".", ".."):
        raise ValueError(
            f"invalid Machine name: {name!r}; choose one with --machine NAME"
        )
    return name


def check_home() -> Path:
    """Return the resolved home directory, which places every Repo Folder."""
    home = Path.home().resolve()
    if home == Path(home.anchor):
        raise ValueError(
            "the home directory is the filesystem root; set HOME to a real home "
            "directory"
        )
    return home


def repo_folder(target: Path, project_path: Path, machine: str) -> Path:
    """The folder on the Target that holds a Project's Archives.

    A Project under the home directory goes to `<Target>/<machine>/<path under home>`,
    and any other Project to `<Target>/<machine>/_root/<absolute path>`. Both paths are
    resolved first, so a Project reached through a symlink lands in the same place.
    """
    check_machine(machine)
    project = project_path.resolve()
    home = check_home()
    if project == home:
        raise ValueError(
            f"cannot back up the home directory itself as a Project: {project}. Its "
            "Repo Folder would be the whole Machine folder on the Target."
        )
    if project.is_relative_to(home):
        relative = project.relative_to(home)
        # Many Targets (USB sticks, macOS, cloud folders) ignore case.
        if relative.parts[0].casefold() == OUTSIDE_HOME_MARKER:
            raise ValueError(
                f"cannot back up a Project under ~/{OUTSIDE_HOME_MARKER}: {project}. "
                "Its Repo Folder would clash with those of Projects outside the home "
                "directory."
            )
    else:
        relative = Path(OUTSIDE_HOME_MARKER, *project.parts[1:])
    if relative == Path(OUTSIDE_HOME_MARKER):
        raise ValueError("cannot back up the filesystem root as a Project")
    return target / machine / relative


class RepoFolders:
    """Keeps two Projects of one run from sharing a Repo Folder."""

    def __init__(self) -> None:
        self._claimed: dict[str, list[tuple[Path, Project]]] = {}

    def claim(self, folder: Path, project: Project) -> None:
        """Raise ValueError if an earlier Project has this folder.

        That one keeps it even if its backup failed. The Target must be there. Whether
        it ignores case or the form of accents only shows by using it, so in case of
        doubt this creates the folder. Raises OSError if that isn't possible.
        """
        key = unicodedata.normalize("NFC", str(folder)).casefold()
        claimed = self._claimed.setdefault(key, [])
        for other_folder, other in claimed:
            if other_folder != folder:
                if not other_folder.exists():
                    folder.mkdir(parents=True, exist_ok=True)
                if not (
                    folder.exists()
                    and other_folder.exists()
                    and os.path.samefile(folder, other_folder)
                ):
                    continue
            place = other.root
            if place == project.root and other.git_directory is not None:
                place = other.git_directory
            raise ValueError(
                "its Archives would go to the same directory on the Target as those of "
                f"{display_path(str(place))}, and be mixed up with them. Rename one of "
                "the two, or back this one up on its own with another --machine"
            )
        claimed.append((folder, project))
