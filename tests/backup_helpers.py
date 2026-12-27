"""Run `private-sync backup`, and open what it wrote with `age` and `tar` alone."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from json_schema import validate
from project_helpers import write

from private_sync.cli import main
from private_sync.paths import unquote_path

SCHEMA = Path(__file__).parents[1] / "schemas" / "private-sync-manifest.schema.json"


class Unpacked:
    """An Archive that `tar` unpacked into `root`."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.manifest = json.loads((root / "manifest.json").read_text())
        validate(self.manifest, json.loads(SCHEMA.read_text()))
        self.not_included = (root / "NOT-INCLUDED.md").read_text()
        self.restore = (root / "RESTORE.md").read_text()

    @property
    def files(self) -> dict[str, dict]:
        return {file["path"]: file for file in self.manifest["files"]}

    @property
    def problems(self) -> list[tuple[str, str | None, str | None]]:
        return self._notices("problems")

    @property
    def notes(self) -> list[tuple[str, str | None, str | None]]:
        return self._notices("notes")

    def _notices(self, name: str) -> list[tuple[str, str | None, str | None]]:
        return [
            (notice["code"], notice["checkout"], notice["path"])
            for notice in self.manifest[name]
        ]

    def follow_instructions(self) -> Path:
        """Run the commands in RESTORE.md, and return the restored main checkout."""
        blocks = re.findall(r"^```sh\n(.*?)^```$", self.restore, re.M | re.S)
        assert blocks
        for block in blocks:
            subprocess.run(["sh", "-eu", "-c", block], cwd=self.root, check=True)
        return self.root / "restored"


class Run:
    """What `private-sync backup` printed, returned and wrote."""

    def __init__(self, code: int, out: str, err: str, key_file: Path) -> None:
        self.code = code
        self.out = out
        self.err = err
        self._key_file = key_file

    @property
    def archive(self) -> Path:
        match = re.search(r"^Archive: (.*)$", self.out, re.MULTILINE)
        assert match, self.out + self.err
        return Path(unquote_path(match.group(1)))

    def unpack(self, into: Path) -> Unpacked:
        into.mkdir()
        command = 'age --decrypt -i "$1" "$2" | tar -xzpf - -C "$3"'
        if self.archive.name.endswith(".tar.gz"):
            command = 'tar -xzpf "$2" -C "$3"'
        subprocess.run(
            ["bash", "-o", "pipefail", "-c", command, "-"]
            + [str(self._key_file), str(self.archive), str(into)],
            check=True,
        )
        return Unpacked(into)


class Outcome:
    """What `verify` or `restore` printed and returned."""

    def __init__(self, code: int, out: str, err: str) -> None:
        self.code = code
        self.out = out
        self.err = err

    def section(self, title: str) -> list[str]:
        """The lines below a title that starts like this, or none if it isn't there."""
        match = re.search(rf"^{title}.*:\n((?:  .*\n)+)", self.out, re.MULTILINE)
        return [line[2:] for line in match.group(1).splitlines()] if match else []


class Backups:
    def __init__(
        self,
        home: Path,
        target: Path,
        key_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.target = target
        self.key_file = key_file
        self.config = home / ".config" / "private-sync" / "config.toml"
        self.cache = home / ".cache" / "private-sync"
        self._capsys = capsys
        match = re.search(r"public key: (\S+)", key_file.read_text())
        assert match
        self.public_key = match.group(1)
        target.mkdir()
        self.configure(f'path = "{target}"')

    def configure(self, target_settings: str, public_key: str | None = None) -> None:
        key = self.public_key if public_key is None else public_key
        line = f'public_key = "{key}"\n' if key else ""
        write(self.config, f"{line}[targets.usb]\n{target_settings}\n")

    def without_encryption(self) -> None:
        self.configure(f'path = "{self.target}"\nencrypt = false', public_key="")

    def save_only_unpushed(self, project: str) -> None:
        """Turn the setting on for a Project, named as in the config."""
        with open(self.config, "a") as config:
            config.write(f'[projects."{project}"]\nonly_unpushed_commits = true\n')

    def run(self, project: Path, *options: str) -> Run:
        code = main(["backup", str(project), "--to", "usb", *options])
        captured = self._capsys.readouterr()
        return Run(code, captured.out, captured.err, self.key_file)

    def start(self, project: Path, *options: str, **popen: object) -> subprocess.Popen:
        """Start a backup in a process of its own."""
        command = [sys.executable, "-m", "private_sync", "backup", str(project)]
        streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
        return subprocess.Popen(
            [*command, "--to", "usb", *options], **(streams | popen)
        )

    def finish(self, process: subprocess.Popen) -> Run:
        out, err = process.communicate(timeout=60)
        return Run(process.returncode, out or "", err or "", self.key_file)

    def verify(self, archive: Path, *options: str) -> Outcome:
        """Run `verify`, with the key unless there are options. Leaves nothing."""
        options = options or ("--key", str(self.key_file))
        outcome = self.outcome("verify", str(archive), *options)
        assert self.leftovers() == []
        return outcome

    def restore(self, archive: Path, directory: Path, *options: str) -> Outcome:
        """Run `restore`, with the key unless there are options."""
        options = options or ("--key", str(self.key_file))
        return self.outcome("restore", str(archive), str(directory), *options)

    def outcome(self, *arguments: str) -> Outcome:
        """Run `verify` or `restore` with these arguments."""
        code = main(list(arguments))
        captured = self._capsys.readouterr()
        assert (captured.err == "") is (code != 2)
        assert (captured.out == "") is (code == 2)
        return Outcome(code, captured.out, captured.err)

    def fail(self, project: Path, *options: str) -> str:
        """Run a backup that must save nothing, and return the error."""
        before = self.files()
        run = self.run(project, *options)
        assert run.code == 2, run.out
        assert run.out == ""
        assert self.files() == before
        assert self.leftovers() == []
        return run.err

    def files(self) -> list[Path]:
        """What is on the Target, apart from the instructions beside Archives."""
        return sorted(
            path
            for path in self.target.rglob("*")
            if not path.is_dir() and path.name != "HOW-TO-RESTORE.txt"
        )

    def leftovers(self) -> list[Path]:
        """Temporary files of a run that has ended."""
        return list(self.cache.iterdir()) if self.cache.exists() else []
