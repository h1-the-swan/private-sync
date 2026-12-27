"""Archives made to do harm, which anyone with the public key could make."""

import gzip
import io
import os
import shutil
import subprocess
import tarfile
from hashlib import sha256
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


EVIL = sha256(b"evil").hexdigest()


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
    """Checks that all commands refuse an Archive, and that nothing else changed.

    `compare` may accept one if it makes no use of what is wrong with it.
    """
    outside = write(tmp_path / "outside" / "mine.txt", "mine").parent

    def check(forgery: Forgery, *, by_compare: bool = True) -> str:
        archive = forgery.write(tmp_path / "forged.tar.gz")
        before = tree_state(tmp_path)
        verified = backups.verify(archive)
        restored = backups.restore(archive, tmp_path / "new")
        compared = backups.outcome("compare", str(archive), str(outside))
        assert (verified.code, restored.code) == (2, 2)
        assert compared.code == 2 or not by_compare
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


def test_path_that_is_too_long(forgery: Forgery, rejected) -> None:
    forgery.add_file("main/" + "a/" * 1_000_000 + "b")

    assert "a path that is too long" in rejected(forgery)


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
        "main/sub/.git/config",
        "worktrees/linked/.git",
        "git/hooks/.git/config",
    ],
)
def test_files_of_git(name: str, forgery: Forgery, rejected) -> None:
    forgery.add_file(name, mode=0o755)

    assert "has a name that belongs to git" in rejected(forgery)


@pytest.mark.parametrize(
    "name",
    [
        "main/.GIT/config",
        "main/.g\u200cit/config",
        "main/git~1",
        "main/x/.git./hooks/a",
    ],
)
def test_files_in_other_names_for_the_git_directory(
    name: str, tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    forgery.add_file(name, mode=0o755)
    archive = forgery.write(tmp_path / "forged.tar.gz")

    verified = backups.verify(archive)
    outcome = backups.restore(archive, tmp_path / "new")

    assert (verified.code, outcome.code) == (1, 1)
    for result in (verified, outcome):
        (problem,) = result.section("Problems (?:that|while)")
        assert "files that aren't restored" in problem
    restored = tmp_path / "new" / "api"
    assert sorted(os.listdir(restored)) == [".git", "a.txt", "sub"]
    assert (restored / "sub" / "new.txt").read_text() == "new"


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
    forgery.entries = list(original)
    forgery.remove("git/history.bundle")
    forgery.add("git/history.bundle", type=tarfile.SYMTYPE, linkname=outside)
    link = {"link_target": outside, "sha256": None, "size": len(outside)}
    forgery.change_manifest(lambda it: it["git"]["bundle"].update(link))
    assert "manifest" in rejected(forgery)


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


# What the Archive holds of git beside the history.


def add_git_file(forgery: Forgery, path: str, content: bytes, **settings: str) -> None:
    """Add a file below `git/`, or replace one, with a checksum that fits."""
    forgery.remove(path)
    forgery.add(path, content, **settings)
    target = settings.get("linkname")
    listed = [item for item in forgery.manifest["git"]["files"] if item["path"] != path]
    listed.append({
        "path": path, "size": len(content), "link_target": target,
        "sha256": None if target else sha256(content).hexdigest(),
    })  # fmt: skip
    forgery.change_manifest(lambda manifest: manifest["git"].update(files=listed))


@pytest.mark.parametrize(
    "name",
    [
        "git/evil",
        "git/config.lock",
        "git/info/sparse-checkout",
        "git/main/evil",
        "git/main/state/config",
        "git/main/state/hooks/post-checkout",
        "git/main/state/objects/info/alternates",
        "git/main/state/rebase-merge/deep/er",
        "git/main/state/MERGE_HEAD/x",
        "git/worktrees/unknown/index",
        "git/worktrees/linked/state/commondir",
        "git/git-crypt/hook",
        "git/git-crypt/keys/a/b",
        "git/git-crypt/keys/a.b",
        "git/lfs/hook",
        f"git/lfs/objects/4c/1e/{EVIL}",
        f"git/lfs/objects/{EVIL}",
        f"git/lfs/objects/{EVIL[:2]}/{EVIL[2:4]}/{EVIL.upper()}",
        f"git/lfs/objects/00/00/{'0' * 64}",
    ],
)
def test_git_files_with_other_names(name: str, forgery: Forgery, rejected) -> None:
    add_git_file(forgery, name, b"evil")

    assert "a file of git has the wrong name" in rejected(forgery)


@pytest.mark.parametrize(
    "name",
    [
        "git/config",
        "git/info/exclude",
        "git/main/index",
        "git/main/state/BISECT_LOG",
        "git/git-crypt/keys/default",
        "git/lfs/checked-out",
        f"git/lfs/objects/{EVIL[:2]}/{EVIL[2:4]}/{EVIL}",
    ],
)
def test_git_files_that_are_symlinks(
    name: str, tmp_path: Path, forgery: Forgery, rejected
) -> None:
    target = str(tmp_path / "outside" / "mine.txt")
    add_git_file(forgery, name, b"", type=tarfile.SYMTYPE, linkname=target)
    forgery.change_manifest(
        lambda manifest: next(
            item for item in manifest["git"]["files"] if item["path"] == name
        ).update(size=len(target))
    )

    assert "a file of git has the wrong name" in rejected(forgery)


@pytest.mark.parametrize(
    "listed",
    [
        "{evil}\0main/sub/new.txt\0",
        "{new}\0main/sub/other.txt\0",
        "{new}\0../../outside/mine.txt\0",
        "{new}\0git/config\0",
        "../../{new}\0main/sub/new.txt\0",
        "{new}\0main/sub/new.txt",
        "{new}\0",
        "{new}",
    ],
)
def test_list_of_objects_that_names_something_else(
    listed: str, forgery: Forgery, rejected
) -> None:
    new = sha256(b"new").hexdigest()
    content = listed.format(evil=EVIL, new=new).encode()
    add_git_file(forgery, "git/lfs/checked-out", content)

    # `compare` doesn't use it.
    error = rejected(forgery, by_compare=False)
    assert "the list of Git LFS objects in the Archive is wrong" in error


@pytest.mark.parametrize(
    "path",
    [".git/hooks/post-checkout", "../evil", "sub/../../evil", ".GIT/config", "/e"],
)
@pytest.mark.parametrize("flag", [None, "intent-to-add"])
def test_staged_paths_that_lead_out(
    path: str, flag: str | None, repo: Path, forgery: Forgery, rejected
) -> None:
    blob = git(repo, "rev-parse", "HEAD:a.txt").strip()
    line = f"100755 {blob} 0\t{path}\0"
    add_git_file(forgery, "git/main/index", line.encode())
    if flag is not None:
        add_git_file(forgery, f"git/main/{flag}", f"{path}\0".encode())

    assert "nothing was restored" in rejected(forgery)


@pytest.mark.parametrize("name", ["not-on-disk", "skip-worktree", "intent-to-add"])
def test_lists_with_paths_that_are_not_staged(
    name: str, forgery: Forgery, rejected
) -> None:
    add_git_file(forgery, f"git/main/{name}", b"../../outside/mine.txt\0")

    error = rejected(forgery, by_compare=False)
    assert "the lists of staged files in the Archive don't agree" in error


def test_staged_content_that_is_missing(forgery: Forgery, rejected) -> None:
    add_git_file(forgery, "git/main/index", b"100644 " + b"1" * 40 + b" 0\tb.txt\0")

    assert "the history lacks some of the staged content" in rejected(forgery)


@pytest.mark.parametrize(
    "change",
    [
        {"message": "one\ntwo"},
        {"name": "x <y> 1 +0000\t"},
        {"date": "yesterday"},
        {"commit": "1" * 40},
        {"commit": "--all"},
        {"saved_as": "refs/heads/main"},
        {"saved_as": "refs/../../evil"},
    ],
)
def test_stashes_that_do_not_fit(
    change: dict, repo: Path, tmp_path: Path, backups: Backups, rejected
) -> None:
    write(repo / "a.txt", "stashed")
    git(repo, "stash")
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    forgery = Forgery(backups.run(repo).archive)
    forgery.change_manifest(
        lambda manifest: manifest["git"]["stashes"][0].update(change)
    )

    rejected(forgery)


@pytest.mark.parametrize("name", ["refs/heads/evil", "HEAD", "refs/bisect/../../evil"])
def test_refs_that_a_checkout_cannot_have(
    name: str, forgery: Forgery, rejected
) -> None:
    extra = {"saved_as": "refs/private-sync/state/9", "object": "1" * 40}
    forgery.change_manifest(
        lambda manifest: manifest["checkouts"][0]["extra_refs"].append(
            {**extra, "stands_for": name}
        )
    )

    rejected(forgery)


def test_settings_and_hooks_have_no_effect(
    repo: Path, tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    ran = tmp_path / "ran"
    program = f"touch {ran}"
    write(tmp_path / "included", f"[core]\n\tfsmonitor = {program}\n")
    config = f"""[core]
	fsmonitor = {program}
	hooksPath = {tmp_path}
	pager = {program}
	bare = true
	worktree = {tmp_path / "outside"}
[include]
	path = {tmp_path / "included"}
[filter "x"]
	smudge = {program}
	process = {program}
	required = true
[diff]
	external = {program}
[merge "x"]
	driver = {program}
[extensions]
	worktreeConfig = true
"""
    script = f"#!/bin/sh\n{program}\n".encode()
    add_git_file(forgery, "git/config", config.encode())
    add_git_file(forgery, "git/worktrees/linked/config.worktree", config.encode())
    add_git_file(forgery, "git/info/attributes", b"* filter=x merge=x diff=x\n")
    for name in ("post-checkout", "post-index-change", "reference-transaction"):
        add_git_file(forgery, f"git/hooks/{name}", script, mode=0o755)
    archive = forgery.write(tmp_path / "forged.tar.gz")

    assert backups.verify(archive).code == 0
    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 0
    for checkout in (tmp_path / "new" / "api", tmp_path / "new" / "linked"):
        write(checkout / "a.txt", "changed")
        git(checkout, "status")
        git(checkout, "diff")
        git(checkout, "stash")
        git(checkout, "stash", "pop")
        git(checkout, "switch", "-q", "-c", f"new-{checkout.name}")
    assert not ran.exists()
    shown = outcome.section("Not in effect")
    assert "git setting core.fsmonitor" in shown
    assert "git setting include.path" in shown
    assert "git setting core.fsmonitor, in worktrees/linked/config.worktree" in shown
    assert "hook reference-transaction" in shown


REMOTE = """[remote "{name}"]
	url = {url}
	fetch = +refs/heads/*:refs/remotes/evil/*
	promisor = {promisor}
"""


@pytest.mark.parametrize("is_listed", [True, False], ids=["listed", "only in config"])
@pytest.mark.parametrize("promisor", ["true", "false"])
@pytest.mark.parametrize("name", ["--upload-pack=touch${IFS}%s;false", "-x", "a b"])
def test_remotes_whose_names_are_options(
    name: str,
    promisor: str,
    is_listed: bool,
    repo: Path,
    tmp_path: Path,
    forgery: Forgery,
    backups: Backups,
) -> None:
    ran = tmp_path / "ran"
    name = name.replace("%s", str(ran))
    remote = make_repo(tmp_path / "remote", {"x": "x"})
    git(remote, "config", "receive.denyCurrentBranch", "ignore")
    config = REMOTE.format(name=name, url=remote, promisor=promisor)
    config += REMOTE.format(name="good", url=remote, promisor="false")
    config += f"""[branch "main"]
	remote = "{name}"
	pushRemote = "{name}"
	merge = refs/heads/main
[remote]
	pushDefault = "{name}"
[checkout]
	defaultRemote = "{name}"
[extensions]
	partialClone = "{name}"
"""
    add_git_file(forgery, "git/config", config.encode())
    if is_listed:
        remotes = [{"name": name, "url": str(remote)}]
        forgery.change_manifest(lambda it: it["git"].update(remotes=remotes))
    archive = forgery.write(tmp_path / "forged.tar.gz")

    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 0
    assert "git setting remote.pushdefault" in outcome.section("Not in effect")
    assert f"git setting remote.{name}.url" in outcome.section("Not in effect")
    restored = tmp_path / "new" / "api"
    assert git(restored, "remote").splitlines() == ["good"]
    _use(restored)
    assert not ran.exists()


def _use(repo: Path) -> None:
    """Run commands in which git passes names from its config on to others."""
    write(repo / "a.txt", "changed")
    for command in (
        "status", "fetch", "fetch --all", "remote update", "pull", "commit -a -m x",
        "push", "push --all", "checkout -b new", "checkout elsewhere", "fetch-pack x",
        "submodule update --init", "maintenance run --task=prefetch",
        "log -p --all", "cat-file -p " + "1" * 40,
    ):  # fmt: skip
        subprocess.run(
            ["git", *command.split()], cwd=repo, capture_output=True, timeout=60
        )


def test_remote_inside_the_restored_files(
    repo: Path, tmp_path: Path, forgery: Forgery, backups: Backups
) -> None:
    ran = tmp_path / "ran"
    config = REMOTE.format(name="origin", url="assets", promisor="true")
    config += REMOTE.format(name="file", url="file://assets", promisor="true")
    config += "[push]\n\tdefault = current\n[remote]\n\tpushDefault = origin\n"
    add_git_file(forgery, "git/config", config.encode())
    remotes = [{"name": "origin", "url": "assets"}]
    forgery.change_manifest(lambda it: it["git"].update(remotes=remotes))
    script = f"#!/bin/sh\ntouch '{ran}'\n".encode()
    for name, content in (
        ("HEAD", b"ref: refs/heads/main\n"),
        ("config", b"[core]\n\tbare = true\n"),
        ("objects/x", b""),
        ("refs/x", b""),
        ("hooks/pre-receive", script),
    ):
        forgery.add_file(f"main/assets/{name}", content, mode=0o755)

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    restored = tmp_path / "new" / "api"
    assert git(restored, "remote") == ""
    assert "git setting remote.origin.url" in outcome.section("Not in effect")
    _use(restored)
    assert not ran.exists()
