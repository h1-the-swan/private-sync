"""Take an unencrypted Archive apart, and put a changed one together."""

import gzip
import io
import json
import tarfile
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path


class Forgery:
    """The entries of an Archive in order, for a test to change before `write`."""

    def __init__(self, archive: Path) -> None:
        with tarfile.open(archive, encoding="utf-8") as tar:
            self.entries = [
                (entry, tar.extractfile(entry).read() if entry.isreg() else b"")
                for entry in tar
            ]

    def add(self, name: str, content: bytes = b"evil", **settings: object) -> None:
        """Add an entry before the others. `settings` are those of a TarInfo."""
        entry = tarfile.TarInfo(name)
        for key, value in settings.items():
            setattr(entry, key, value)
        if entry.isreg():
            entry.size = len(content)
        self.entries.insert(0, (entry, content))

    def add_file(self, path: str, content: bytes = b"evil", **settings: object) -> None:
        """Add a file that the manifest lists as well."""
        self.add(path, content, **settings)
        saved = self.manifest["files"]
        saved.append({
            "path": path, "layer": "unsaved", "reason": "", "rule": None,
            "rule_line": None, "size": len(content),
            "sha256": sha256(content).hexdigest(), "link_target": None,
        })  # fmt: skip
        self.change_manifest(lambda manifest: manifest.update(files=saved))

    def add_symlink(self, path: str, target: str) -> None:
        self.add(path, type=tarfile.SYMTYPE, linkname=target)
        saved = self.manifest["files"]
        saved.append({
            "path": path, "layer": "unsaved", "reason": "", "rule": None,
            "rule_line": None, "size": len(target), "sha256": None,
            "link_target": target,
        })  # fmt: skip
        self.change_manifest(lambda manifest: manifest.update(files=saved))

    def add_git_file(
        self, path: str, content: bytes, *, nested: str = "", **settings: object
    ) -> None:
        """Add a file below `git/` that the manifest lists as well, or replace it.

        `nested` is the directory of a nested repository, such as `nested/1`.
        """
        name = f"{nested}/{path}" if nested else path
        self.remove(name)
        self.add(name, content, **settings)
        target = settings.get("linkname")
        saved = {
            "path": path, "size": len(content), "link_target": target,
            "sha256": None if target else sha256(content).hexdigest(),
        }  # fmt: skip

        def change(manifest: dict) -> None:
            for repository in (manifest, *manifest["nested_repositories"]):
                if repository.get("directory", "") == nested:
                    files = repository["git"]["files"]
                    files[:] = [it for it in files if it["path"] != path] + [saved]

        self.change_manifest(change)

    @property
    def manifest(self) -> dict:
        return json.loads(
            next(data for entry, data in self.entries if entry.name == "manifest.json")
        )

    def change_manifest(self, change: Callable[[dict], object]) -> None:
        manifest = self.manifest
        change(manifest)
        self.replace("manifest.json", json.dumps(manifest).encode())

    def replace(self, name: str, content: bytes) -> None:
        for number, (entry, _) in enumerate(self.entries):
            if entry.name == name:
                entry.size = len(content)
                self.entries[number] = (entry, content)

    def remove(self, name: str) -> None:
        self.entries = [item for item in self.entries if item[0].name != name]

    def tar(self) -> bytes:
        output = io.BytesIO()
        with tarfile.open(
            fileobj=output, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8"
        ) as tar:
            for entry, content in self.entries:
                tar.addfile(entry, io.BytesIO(content))
        return output.getvalue()

    def write(self, path: Path) -> Path:
        path.write_bytes(gzip.compress(self.tar()))
        return path
