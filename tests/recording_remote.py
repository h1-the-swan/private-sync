"""A remote for tests of what private-sync does without the network."""

from pathlib import Path

from project_helpers import git, make_repo, write


class Remote:
    """A remote repository that leaves a trace whenever git contacts it."""

    def __init__(self, directory: Path) -> None:
        self.path = make_repo(directory / "remote", {})
        self.trace = directory / "contacted"
        self._program = write(
            directory / "upload-pack",
            f"#!/bin/sh\necho contacted >>'{self.trace}'\n"
            'exec git-upload-pack "$@"\n',
        )
        self._program.chmod(0o755)
        git(self.path, "config", "uploadpack.allowFilter", "true")
        git(self.path, "config", "uploadpack.allowAnySHA1InWant", "true")
        for number in range(1, 6):
            write(self.path / "changing.txt", f"version {number}\n" * 50)
            write(self.path / f"{number}.txt", f"{number}\n")
            git(self.path, "add", "-A")
            git(self.path, "commit", "-q", "-m", f"commit {number}")

    def clone(self, place: Path, *options: str) -> Path:
        command = ["clone", "-q", "--upload-pack", str(self._program), *options]
        git(place.parent, *command, self.path.as_uri(), str(place))
        # git has used it for the clone, and doesn't note it down.
        git(place, "config", "remote.origin.uploadpack", str(self._program))
        self.trace.unlink()
        return place

    @property
    def was_contacted(self) -> bool:
        return self.trace.exists()
