from __future__ import annotations

import ipaddress
import socket
from pathlib import Path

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


def repo_folder(target: Path, project_path: Path, machine: str) -> Path:
    """The folder on the Target that holds a Project's Archives.

    A Project under the home directory goes to `<Target>/<machine>/<path under home>`,
    and any other Project to `<Target>/<machine>/_root/<absolute path>`. Both paths are
    resolved first, so a Project reached through a symlink lands in the same place.
    """
    check_machine(machine)
    project = project_path.resolve()
    home = Path.home().resolve()
    if home == Path(home.anchor):
        raise ValueError(
            "the home directory is the filesystem root; set HOME to a real home "
            "directory"
        )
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
