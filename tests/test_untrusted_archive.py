"""Archives made to do harm, which anyone with the public key could make."""

import gzip
import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def repo(home: Path) -> Path:
    repo = make_repo(home / "api", {"a.txt": "a"})
    git(repo, "worktree", "add", "-q", str(home / "linked"))
    write(repo / "sub" / "new.txt", "new")
    return repo


@pytest.fixture
def forgery(repo: Path, backups: Backups) -> Forgery:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    return Forgery(backups.run(repo).archive)


@pytest.fixture
def rejected(tmp_path: Path, backups: Backups):
    """Checks that both commands refuse an Archive, and that nothing else changed."""
    outside = write(tmp_path / "outside" / "mine.txt", "mine").parent

    def check(forgery: Forgery) -> str:
        archive = forgery.write(tmp_path / "forged.tar.gz")
        before = tree_state(tmp_path)
        verified = backups.verify(archive)
        restored = backups.restore(archive, tmp_path / "new")
        assert (verified.code, restored.code) == (2, 2)
        after = tree_state(tmp_path)
        # Creating and removing a directory changes the time of the one above it.
        for state in (before, after):
            del state[str(tmp_path)]
        assert after == before
        assert (outside / "mine.txt").read_text() == "mine"
        return restored.err

    return check


@pytest.mark.parametrize(
    "name",
    [
        "/tmp/private-sync-evil",
        "../evil",
        "main/../../evil",
        "main/..",
        "main/./evil",
        "main//evil",
        ".",
    ],
)
def test_names_that_lead_out(name: str, forgery: Forgery, rejected) -> None:
    forgery.add_file(name)

    assert "can't be trusted" in rejected(forgery)
    assert not Path("/tmp/private-sync-evil").exists()


def test_writing_through_a_symlink(tmp_path: Path, forgery: Forgery, rejected) -> None:
    outside = tmp_path / "outside"
    original = list(forgery.entries)
    for target in (str(outside), "../../../outside", "."):
        # The symlink is first in the Archive, and the file inside it follows.
        forgery.entries = list(original)
        forgery.add_file("main/way/mine.txt")
        forgery.add_symlink("main/way", target)
        assert "is a symlink and a directory at once" in rejected(forgery)

        forgery.entries = list(original)
        forgery.add_symlink("main/way", target)
        forgery.add_file("main/way/mine.txt")
        assert "main/way is a directory and something else at once" in rejected(forgery)

        # The file itself is a symlink first.
        forgery.entries = list(original)
        forgery.add("main/x")
        forgery.add_symlink("main/x", f"{target}/mine.txt")
        assert "is in it twice" in rejected(forgery)

        forgery.entries = list(original)
        forgery.add("main/way", type=tarfile.DIRTYPE)
        forgery.add_symlink("main/way", target)
        assert "is in it twice" in rejected(forgery)


@pytest.mark.parametrize(
    "kind", [tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE, b"Z"]
)
def test_other_kinds_of_entries(
    kind: bytes, tmp_path: Path, forgery: Forgery, rejected
) -> None:
    target = str(tmp_path / "outside" / "mine.txt")
    forgery.add("main/evil", b"", type=kind, linkname=target)

    assert "neither a plain file, a directory nor a symlink" in rejected(forgery)


@pytest.mark.parametrize(
    "name",
    [
        "main/.git/hooks/post-checkout",
        "main/.GIT/config",
        "main/.g\u200cit/config",
        "main/sub/.git/config",
        "worktrees/linked/.git",
        "main/git~1/config",
    ],
)
def test_files_of_git(name: str, forgery: Forgery, rejected) -> None:
    forgery.add_file(name, mode=0o755)

    assert "has a name that belongs to git" in rejected(forgery)


def test_header_that_claims_to_be_huge(
    tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    header = tarfile.TarInfo("x")
    header.type, header.size = tarfile.XHDTYPE, 64 * 1024 * 1024
    content = io.BytesIO()
    with gzip.open(content, "wb") as output:
        output.write(header.tobuf(tarfile.USTAR_FORMAT))
        output.write(bytes(header.size))
    archive = write(tmp_path / "huge.tar.gz", content.getvalue())

    assert "a header is too large" in backups.verify(archive).err


def test_strings_that_could_become_paths_or_options(
    tmp_path: Path, forgery: Forgery, rejected
) -> None:
    original = list(forgery.entries)

    def expect(change) -> None:
        forgery.entries = list(original)
        forgery.change_manifest(change)
        assert "manifest" in rejected(forgery)

    outside = str(tmp_path / "outside")
    for name in ("../outside", outside, "..", ".", "", ".git", "a/b", "a\0b", "\ud800"):
        expect(lambda it, name=name: it["project"].update(name=name))
        expect(lambda it, name=name: it["checkouts"][1].update(
            worktree=name, directory=f"worktrees/{name}"))  # fmt: skip
    for path in ("relative", "/a/../b", "//a", "/a/", "", "/a\0"):
        expect(lambda it, path=path: it["checkouts"][1].update(path=path))
    for ref in (
        "--exec=evil", "HEAD", "refs/../../evil", "refs/heads/a b", "refs/heads/a\nb",
        "refs/heads/.a", "refs/heads/a.lock", "refs//a", "refs/", "refs/a/",
    ):  # fmt: skip
        expect(lambda it, ref=ref: it["git"]["refs"][0].update(name=ref))
        expect(lambda it, ref=ref: it["git"]["head"].update(branch=ref))
        link = {"name": "refs/remotes/origin/HEAD", "target": ref}
        expect(lambda it, link=link: it["git"]["symbolic_refs"].append(link))
    for commit in ("--evil", "", "1" * 39, "HEAD"):
        expect(lambda it, commit=commit: it["git"]["head"].update(commit=commit))
    bundle = {"path": "../../outside/mine.txt"}
    forgery.entries = list(original)
    forgery.change_manifest(lambda it: it["git"]["bundle"].update(bundle))
    assert "missing: ../../outside/mine.txt" in rejected(forgery)


def test_worktree_in_a_place_where_git_looks_for_programs(
    home: Path, tmp_path: Path, backups: Backups, repo: Path
) -> None:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    bare = home / "all" / ".bare"
    git(home, "clone", "-q", "--bare", str(repo), str(bare))
    write(bare.parent / ".git", "gitdir: ./.bare\n")
    git(bare, "worktree", "add", "-q", str(home / "wt"), "main")
    write(home / "wt" / "post-checkout", "#!/bin/sh\n").chmod(0o755)
    original = backups.run(bare.parent).archive

    for number, (root, place) in enumerate(
        [
            ("all", "all/.bare/hooks"),
            ("all", "all/.git/hooks"),
            ("all/.bare", "all/.bare/hooks"),
            ("all/.bare", "all/.bare/Hooks"),
            ("all/.bare", "all/.bare/modules/x/hooks"),
        ]
    ):
        forgery = Forgery(original)
        forgery.change_manifest(
            lambda it, root=root: it["project"].update(path=str(home / root))
        )
        forgery.change_manifest(
            lambda it, place=place: it["checkouts"][0].update(path=str(home / place))
        )
        archive = forgery.write(tmp_path / "forged.tar.gz")
        new = tmp_path / f"new{number}"

        assert backups.restore(archive, new).code == 0

        assert sorted(os.listdir(new)) == sorted(["all", Path(place).name])
        assert not list((new / "all").rglob("post-checkout"))


def test_worktree_nested_behind_a_symlink(
    home: Path, tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    forgery.add_symlink("main/way", str(outside))
    place = str(home / "api" / "way" / "in")
    forgery.change_manifest(lambda it: it["checkouts"][1].update(path=place))

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 0
    assert list(outside.iterdir()) == []
    assert sorted(os.listdir(tmp_path / "new")) == ["api", "in"]


def test_text_cannot_control_the_terminal(
    tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    notice = {"code": "x", "checkout": None, "path": None, "message": "\x1b[2Jgone\r"}
    forgery.change_manifest(lambda it: it.update(created="\x1b[2J", notes=[notice]))
    forgery.change_manifest(lambda it: it.update(machine="\x1b]0;x\x07"))
    forgery.change_manifest(lambda it: it["git"]["remotes"].append(
        {"name": "\x1b[31m", "url": "x"}))  # fmt: skip
    archive = forgery.write(tmp_path / "forged")

    for outcome in (
        backups.verify(archive),
        backups.restore(archive, tmp_path / "new"),
    ):
        assert outcome.code == 1  # git refuses the name of the remote.
        assert "remote" in outcome.section("Problems (?:that|while)")[0]
        assert "\\033[2Jgone\\015" in outcome.out
        assert outcome.out.replace("\n", "").isprintable()

    forgery.add("\x1b[2J")
    error = backups.verify(forgery.write(archive)).err
    assert error.replace("\n", "").isprintable()
