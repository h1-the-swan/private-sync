"""Find tracked files that a checkout would write with other bytes than they have here.

git can change line endings, `$Id$` and the encoding of text, by its attributes and
settings. A file with CR LF can count as unchanged although git has it with LF, and a
restore would write that. Only files that git writes in another form than it has them
need to be read for this, and most repositories have none.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Collection, Iterable, Iterator, Mapping
from pathlib import Path

from private_sync.blob_contents import in_batches
from private_sync.git_settings import may_name_programs
from private_sync.git_status import GitError, IndexEntry, config_values, run_git
from private_sync.saved_state import ATTRIBUTES

# What a restore checks files out with, whatever the config of the repository or user
# says. Then only attributes can change what is in them.
CHECKOUT_SETTINGS = {"core.autocrlf": "false", "core.eol": "lf"}
_SETTINGS = {**CHECKOUT_SETTINGS, "core.attributesFile": os.devnull}
_CHANGE_CONTENT = ("ident", "working-tree-encoding")


class Conversions:
    """Tells which unchanged files differ from what a restore would check out.

    `entries` are those of regular files that git says are unchanged and that go through
    no filter. `changed` are the paths of all files that differ from the index. Raises
    GitError.
    """

    def __init__(
        self, root: Path, entries: list[IndexEntry], changed: Collection[str]
    ) -> None:
        self._root = root
        self._ids = {entry.path: entry.object_id for entry in entries}
        self._sizes = _blob_sizes(root, set(self._ids.values()))
        of_repository = _attributes_of_repository(root)
        converted: dict[str, bool] = {}
        has_other_attributes = any(map(_has_attributes, changed))
        if (
            of_repository
            or has_other_attributes
            or any(map(_has_attributes, self._ids))
        ):
            converted = self._converted()
        if may_name_programs(of_repository) or has_other_attributes:
            # git would go by the attributes here, and a restore has others.
            self._different = set(converted)
        else:
            self._different = self._compare(converted)
        self._same = converted.keys() - self._different

    def differs(self, path: str, size: int) -> bool:
        """Whether a file of this size has other bytes than a checkout would write."""
        if path in self._different:
            return True
        # Without another encoding, git only ever removes bytes to store a file.
        stored = self._sizes.get(self._ids.get(path, ""), size)
        return path not in self._same and stored != size

    def _converted(self) -> dict[str, bool]:
        """The files that git writes in another form than it has them, by the attributes
        in the index and in the git directory, and whether only line endings change."""
        if not self._ids:
            return {}
        output = run_git(
            self._root, "check-attr", "--cached", "-z", "--stdin",
            "eol", *_CHANGE_CONTENT,
            stdin=os.fsencode("".join(f"{path}\0" for path in self._ids)),
            isolated=True, settings=_SETTINGS,
        )  # fmt: skip
        fields = iter(output.split("\0"))
        found: dict[str, bool] = {}
        for path, name, value in zip(fields, fields, fields, strict=False):
            if name in _CHANGE_CONTENT:
                if value not in ("unspecified", "unset"):
                    found[path] = False
            elif value == "crlf":
                found.setdefault(path, True)
        return found

    def _compare(self, converted: Mapping[str, bool]) -> set[str]:
        """Those that differ from what git writes. It shows that only one by one, so
        this first looks for the usual case, a file that has CR LF everywhere."""
        paths = {
            path
            for path, changes_only_lines in converted.items()
            if not (changes_only_lines and self._has_only_crlf(path))
        }
        different = {path for path in paths if "\n" in path}  # git can't take it here.
        sizes = {
            path: self._sizes[self._ids[path]]
            for path in sorted(paths - different)
            if self._ids[path] in self._sizes
        }
        settings = _SETTINGS | (_without_smudge(self._root) if sizes else {})
        for batch in in_batches(sizes):
            contents = self._checked_out(batch, settings)
            for path, content in zip(batch, contents, strict=True):
                try:
                    is_same = (self._root / path).read_bytes() == content
                except OSError:
                    is_same = False
                if not is_same:
                    different.add(path)
        return different

    def _has_only_crlf(self, path: str) -> bool:
        """Whether a file has CR LF wherever git has LF."""
        try:
            content = (self._root / path).read_bytes()
        except OSError:
            return False
        lines = content.count(b"\n")
        stored = self._sizes.get(self._ids[path])
        return lines == content.count(b"\r\n") and len(content) - lines == stored

    def _checked_out(
        self, paths: list[str], settings: Mapping[str, str]
    ) -> Iterator[bytes]:
        # git says how large each blob is, but not how much it writes of it here.
        mark = secrets.token_hex(16)
        output = run_git(
            self._root, "cat-file", f"--batch={mark}", "--filters",
            stdin=os.fsencode("".join(f"{self._ids[it]} {it}\n" for it in paths)),
            isolated=True, settings=settings,
        )  # fmt: skip
        contents = os.fsencode(output).split(f"{mark}\n".encode())[1:]
        if len(contents) != len(paths):
            raise GitError("git can't show what it would write for some files")
        return (content.removesuffix(b"\n") for content in contents)


def _has_attributes(path: str) -> bool:
    return path.rpartition("/")[2] == ".gitattributes"


def _attributes_of_repository(root: Path) -> bytes:
    directory = run_git(root, "rev-parse", "--git-common-dir").removesuffix("\n")
    try:
        return (root / directory / ATTRIBUTES).read_bytes()
    except OSError:
        return b""


def _without_smudge(root: Path) -> dict[str, str]:
    """Settings that keep git from running filters when it shows content."""
    settings = {}
    for key in config_values(root, r"^filter\..*\.(smudge|process)$"):
        name = key.rpartition(".")[0]
        settings |= {f"{name}.{kind}": "" for kind in ("smudge", "process")}
        settings[f"{name}.required"] = "false"
    return settings


def _blob_sizes(root: Path, ids: Iterable[str]) -> dict[str, int]:
    """The sizes of those objects that git can read."""
    output = run_git(
        root, "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        stdin="".join(f"{name}\n" for name in ids).encode(),
    )  # fmt: skip
    fields = (line.split(" ") for line in output.splitlines())
    return {name: int(size[0]) for name, kind, *size in fields if kind == "blob"}
