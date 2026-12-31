"""Archives made to do harm through what they say about nested repositories."""

import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from nested_helpers import add_submodule, clone, commit, make_library
from project_helpers import git, make_repo, tree_state, write

from private_sync.archive_reader import Metadata, UnpackedArchive
from private_sync.restore import finish_files

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def repo(home: Path, tmp_path: Path, backups: Backups) -> Path:
    backups.without_encryption()
    repo = make_repo(home / "api", {"a.txt": "a"})
    lib = clone(make_library(tmp_path / "library"), repo / "lib")
    commit(lib, "local.txt", "mine")
    write(lib / "post-checkout", "#!/bin/sh\n").chmod(0o755)
    return repo


@pytest.fixture
def forgery(repo: Path, backups: Backups) -> Forgery:
    return Forgery(backups.run(repo).archive)


def change_nested(forgery: Forgery, change) -> None:
    forgery.change_manifest(lambda it: change(it["nested_repositories"][0]))


def test_places_that_lead_out(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    original = json.dumps(forgery.manifest)
    archive = tmp_path / "forged.tar.gz"
    before = tree_state(outside)

    def refused(change) -> None:
        forgery.replace("manifest.json", original.encode())
        change_nested(forgery, change)
        forgery.write(archive)
        assert backups.verify(archive).code == 2
        assert backups.restore(archive, tmp_path / "new").code == 2
        assert not (tmp_path / "new").exists()
        assert tree_state(outside) == before

    for name in (
        "main", "main/", "main/..", "main/../lib", "main/.git", "main/x/.git/y", "lib",
        "/tmp/lib", "main//lib", "nested/1", "main/lib\0", "", None,
    ):  # fmt: skip
        refused(lambda it, name=name: it["checkouts"][0].update(directory=name))
    for name in ("nested/../../outside", "nested/0", "nested/1/", "git", "", "main"):
        refused(lambda it, name=name: it.update(directory=name))
    for path in ("relative", "/a/../b", "//a"):
        refused(lambda it, path=path: it["project"].update(path=path))
    refused(lambda it: it["project"].update(name="../outside"))
    refused(lambda it: it["project"].update(kind="directory"))
    refused(lambda it: it["git"].update(promisors=[1]))


def test_place_in_another_name_for_the_git_directory(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    place = str(repo / ".GIT" / "hooks")
    change_nested(forgery, lambda it: it["project"].update(path=place, name="hooks"))
    change_nested(
        forgery,
        lambda it: it["checkouts"][0].update(path=place, directory="main/.GIT/hooks"),
    )

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    assert sorted(os.listdir(tmp_path / "new" / "api")) == [".git", "a.txt", "lib"]
    assert not (tmp_path / "new" / "api" / ".git" / "hooks").exists()
    assert (tmp_path / "new" / "hooks" / ".git").is_dir()


def test_place_behind_a_symlink(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    forgery.add_symlink("main/way", str(outside))
    change_nested(
        forgery, lambda it: it["project"].update(path=str(repo / "way" / "lib"))
    )
    change_nested(
        forgery, lambda it: it["checkouts"][0].update(path=str(repo / "way" / "lib"))
    )

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    assert list(outside.iterdir()) == []
    assert (tmp_path / "new" / "lib" / "local.txt").read_text() == "mine"


@pytest.mark.parametrize(
    "place", [".git/hooks", ".git/modules/x/hooks", ".GIT/hooks", "store.git/hooks"]
)
def test_place_where_git_looks_for_programs(
    place: str, repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "clone", "-q", "--bare", str(repo / "lib"), "store.git")
    forgery = Forgery(backups.run(repo).archive)
    path = str(repo / place)

    def change(manifest: dict) -> None:
        nested = next(
            it for it in manifest["nested_repositories"] if it["checkouts"][0]["head"]
        )
        nested["project"]["path"] = nested["checkouts"][0]["path"] = path

    forgery.change_manifest(change)

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    assert (tmp_path / "new" / "lib" / "post-checkout").exists()
    found = [str(it) for it in (tmp_path / "new" / "api").rglob("post-checkout")]
    assert found == []


def test_settings_and_hooks_have_no_effect(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    ran = tmp_path / "ran"
    program = f"touch {ran}"
    config = f"""[core]
	fsmonitor = {program}
	sshCommand = {program}
	hooksPath = {tmp_path}
	worktree = {tmp_path / "outside"}
[filter "x"]
	smudge = {program}
	required = true
[remote "origin"]
	url = ext::{program}
	uploadpack = {program}
[submodule "x"]
	url = ext::{program}
	update = !{program}
"""
    script = f"#!/bin/sh\n{program}\n".encode()
    forgery.add_git_file("git/config", config.encode(), nested="nested/1")
    forgery.add_git_file("git/info/attributes", b"* filter=x\n", nested="nested/1")
    for name in ("post-checkout", "post-index-change", "reference-transaction"):
        forgery.add_git_file(f"git/hooks/{name}", script, mode=0o755, nested="nested/1")
    archive = forgery.write(tmp_path / "forged.tar.gz")

    assert backups.verify(archive).code == 0
    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 1
    lib = tmp_path / "new" / "api" / "lib"
    write(lib / "local.txt", "changed")
    git(lib, "status")
    git(lib, "add", "local.txt")
    git(lib, "switch", "-q", "-c", "new")
    assert not ran.exists()
    beside = tmp_path / "new" / "api-not-in-effect"
    assert len(list(beside.rglob("post-checkout"))) == 1
    assert "submodule.x.update" in outcome.out
    assert "core.sshCommand" in outcome.out or "core.sshcommand" in outcome.out


def test_commands_of_submodules(
    home: Path, tmp_path: Path, backups: Backups, repo: Path
) -> None:
    ran = tmp_path / "ran"
    sub = add_submodule(repo, tmp_path / "library", "sub")
    git(repo, "config", "submodule.sub.update", f"!touch {ran}")
    write(sub / "code.py", "edited")
    git(repo, "commit", "-q", "-m", "add submodule")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    restored = tmp_path / "new" / "api"
    assert "submodule.sub.update" in outcome.out
    keys = git(restored, "config", "--local", "--name-only", "--list").split()
    assert "submodule.sub.update" not in keys
    assert "submodule.sub.url" in keys
    git(restored, "submodule", "status")
    assert not ran.exists()


def test_text_cannot_control_the_terminal(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    evil = "\x1b[2J\nevil"
    change_nested(
        forgery, lambda it: it["project"].update(path=f"/x/{evil}", name=evil)
    )
    archive = forgery.write(tmp_path / "forged.tar.gz")

    outcomes = [
        backups.verify(archive),
        backups.restore(archive, tmp_path / "new"),
        backups.outcome("compare", str(archive), str(repo)),
    ]

    for outcome in outcomes:
        assert "\x1b" not in outcome.out + outcome.err
        assert "\nevil" not in outcome.out + outcome.err
    script = next((tmp_path / "new").glob("*.sh"))
    write(tmp_path / "bin" / "git", "#!/bin/sh\nexit 0\n").chmod(0o755)
    environment = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    # A path that became a command of its own would fail.
    subprocess.run(["sh", "-eu", str(script)], env=environment, check=True)


@pytest.mark.parametrize("is_a_remote", [False, True])
def test_remote_name_that_git_takes_for_an_option(
    is_a_remote: bool,
    repo: Path,
    forgery: Forgery,
    tmp_path: Path,
    backups: Backups,
) -> None:
    ran = tmp_path / "ran"
    program = write(tmp_path / "program", f"#!/bin/sh\ntouch {ran}\n")
    program.chmod(0o755)
    name = f"--upload-pack={program}"

    def change(nested: dict) -> None:
        nested["git"]["promisors"] = [name]
        if is_a_remote:
            url = nested["git"]["remotes"][0]["url"]
            nested["git"]["remotes"].append({"name": name, "url": url})

    change_nested(forgery, change)

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    script = next((tmp_path / "new").glob("*.sh"))
    subprocess.run(["sh", str(script)], capture_output=True)
    assert not ran.exists()


# Places that belong to another repository of the same Archive.


def without_history(forgery: Forgery) -> None:
    """Make the nested repository one that needs its remote for anything at all."""
    dropped = ("git/objects/", "git/shallow")

    def change(nested: dict) -> None:
        nested["git"].update(
            only_unpushed=True, leaves_out_pushed=False, is_shallow=False,
            is_partial=False,
        )  # fmt: skip
        files = nested["git"]["files"]
        files[:] = [it for it in files if not it["path"].startswith(dropped)]

    names = [entry.name for entry, _ in forgery.entries]
    for name in names:
        if name.startswith(tuple(f"nested/1/{it}" for it in dropped)):
            forgery.remove(name)
    change_nested(forgery, change)


def move_nested(forgery: Forgery, path: Path, directory: str | None = None) -> None:
    def change(nested: dict) -> None:
        nested["project"]["path"] = nested["checkouts"][0]["path"] = str(path)
        if directory is not None:
            nested["checkouts"][0]["directory"] = directory

    change_nested(forgery, change)


@pytest.fixture
def with_source(repo: Path) -> Path:
    """The Project with a directory of its own."""
    write(repo / "src" / "code.py", "of the project")
    write(repo / "src" / "local.txt", "of the project")
    git(repo, "add", "src")
    git(repo, "commit", "-q", "-m", "source")
    write(repo / "src" / "new.txt", "new")
    return repo


def test_kinds_of_history_that_no_backup_makes(
    repo: Path, forgery: Forgery, tmp_path: Path, backups: Backups
) -> None:
    nested = forgery.manifest["nested_repositories"][0]
    without_history(forgery)
    needs_all = forgery.write(tmp_path / "needs-all")

    project = Forgery(backups.run(repo).archive)
    project.entries = [
        item for item in project.entries if not item[0].name.startswith("git/")
    ]
    for entry, content in Forgery(backups.run(repo).archive).entries:
        if entry.name.startswith("nested/1/git/") and entry.isreg():
            project.add(entry.name.removeprefix("nested/1/"), content)

    def swap(manifest: dict) -> None:
        manifest["git"] = nested["git"]
        for key in ("head", "extra_refs"):
            manifest["checkouts"][0][key] = nested["checkouts"][0][key]

    project.change_manifest(swap)
    both = Forgery(backups.run(repo).archive)
    change_nested(both, lambda it: it["git"].update(only_unpushed=True))
    for archive in (
        needs_all, project.write(tmp_path / "project"), both.write(tmp_path / "both")
    ):  # fmt: skip
        for outcome in (
            backups.verify(archive), backups.restore(archive, tmp_path / "new")
        ):  # fmt: skip
            assert outcome.code == 2
            assert "leaves out commits" in outcome.err
        assert not (tmp_path / "new").exists()


def test_nested_repository_in_a_directory_of_the_project(
    with_source: Path, tmp_path: Path, backups: Backups
) -> None:
    """Its path isn't where the manifest has its files."""
    forgery = Forgery(backups.run(with_source).archive)
    move_nested(forgery, with_source / "src")

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    source = tmp_path / "new" / "api" / "src"
    assert sorted(os.listdir(source)) == ["code.py", "local.txt", "new.txt"]
    assert (source / "local.txt").read_text() == "of the project"
    assert (tmp_path / "new" / "lib" / "local.txt").read_text() == "mine"


def test_directory_of_a_repository_without_its_history_stays(
    with_source: Path, tmp_path: Path, backups: Backups, monkeypatch
) -> None:
    """Even if the manifest were accepted, nothing of the Project would be deleted."""
    monkeypatch.setattr(
        "private_sync.manifest_reader._check_left_out_commits", lambda manifest: None
    )
    forgery = Forgery(backups.run(with_source).archive)
    without_history(forgery)
    move_nested(forgery, with_source / "src", "main/src")
    archive = forgery.write(tmp_path / "forged")

    outcome = backups.restore(archive, tmp_path / "new")

    source = tmp_path / "new" / "api" / "src"
    assert (source / "code.py").read_text() == "of the project"
    assert outcome.code == 1
    (problem,) = outcome.section("Problems while restoring")
    assert problem.startswith(f"{source}: the history isn't restored")
    verified = backups.verify(archive)
    assert verified.code == 1
    assert "the history can't be checked" in verified.out


@pytest.fixture
def with_worktree(repo: Path) -> Path:
    """The Project with a linked worktree beside it, and a directory of its own."""
    write(repo / "src" / "code.py", "of the project")
    git(repo, "add", "src")
    git(repo, "commit", "-q", "-m", "source")
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(linked / "src" / "new.txt", "of the worktree")
    commit(repo / "lib", "dir/x.txt", "x")
    return repo


def move_worktree(forgery: Forgery, path: Path) -> None:
    forgery.change_manifest(lambda it: it["checkouts"][1].update(path=str(path)))


def refused(archive: Path, new: Path, backups: Backups) -> None:
    for outcome in (backups.verify(archive), backups.restore(archive, new)):
        assert outcome.code == 2
        assert "the same place" in outcome.err
    assert not new.exists()


@pytest.mark.parametrize(
    "place, kind",
    [
        ("post-checkout", "the place itself"),
        ("sub", "file"),
        ("sub", "symlink"),
        ("sub", "directory"),
    ],
)
def test_files_at_the_place_of_another_checkout(
    place: str, kind: str, with_worktree: Path, tmp_path: Path, backups: Backups
) -> None:
    """A symlink in that Checkout could lead them out of the destination."""
    outside = tmp_path / "outside"
    (outside / "b").mkdir(parents=True)
    (outside / "link").symlink_to(with_worktree / "a.txt")
    before = tree_state(outside)
    forgery = Forgery(backups.run(with_worktree).archive)
    move_worktree(forgery, with_worktree / "lib" / place)
    forgery.add_symlink("worktrees/linked/x", str(outside))
    if kind == "file":
        forgery.add_file("main/lib/sub/x/link")
    elif kind == "symlink":
        forgery.add_symlink("main/lib/sub/x/link", str(with_worktree / "a.txt"))
    elif kind == "directory":
        forgery.add("main/lib/sub/x/b", type=tarfile.DIRTYPE, mode=0o777, mtime=1)

    refused(forgery.write(tmp_path / "forged"), tmp_path / "new", backups)

    assert tree_state(outside) == before


def test_two_checkouts_with_the_same_path(
    with_worktree: Path, tmp_path: Path, backups: Backups
) -> None:
    forgery = Forgery(backups.run(with_worktree).archive)
    original = json.dumps(forgery.manifest)
    for path in (with_worktree, with_worktree / "lib"):
        move_worktree(forgery, path)
        refused(forgery.write(tmp_path / "forged"), tmp_path / "new", backups)
        forgery.replace("manifest.json", original.encode())
    forgery.change_manifest(lambda it: it["project"].update(path="/elsewhere"))
    refused(forgery.write(tmp_path / "forged"), tmp_path / "new", backups)


def test_worktree_at_a_path_of_the_history(
    with_worktree: Path, tmp_path: Path, backups: Backups
) -> None:
    """The manifest doesn't show it. Nothing of either repository is replaced."""
    forgery = Forgery(backups.run(with_worktree).archive)
    move_worktree(forgery, with_worktree / "lib" / "dir")

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    linked = tmp_path / "new" / "api" / "lib" / "dir"
    assert sorted(os.listdir(linked)) == [".git", "a.txt", "src"]
    (problem,) = outcome.section("Problems while restoring")
    assert "another repository is in their place: dir/x.txt" in problem


def test_link_of_the_history_behind_a_symlink(
    with_worktree: Path, tmp_path: Path, backups: Backups
) -> None:
    """What is at its path belongs to the directory that the symlink leads to."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "link").symlink_to(with_worktree / "a.txt")
    (with_worktree / "d").mkdir()
    (with_worktree / "d" / "link").symlink_to("../a.txt")
    git(with_worktree, "add", "d")
    git(with_worktree, "commit", "-q", "-m", "link")
    shutil.rmtree(with_worktree / "d")
    (with_worktree / "d").symlink_to(outside)

    outcome = backups.restore(backups.run(with_worktree).archive, tmp_path / "new")

    assert (tmp_path / "new" / "api" / "d").is_symlink()
    assert "api/d/link" not in outcome.out


def test_directories_and_links_are_not_reached_through_symlinks(
    tmp_path: Path,
) -> None:
    """A second safeguard, for what no Archive should be able to ask for."""
    outside = tmp_path / "outside"
    (outside / "b").mkdir(parents=True)
    new = tmp_path / "new"
    new.mkdir()
    (new / "x").symlink_to(outside)
    unpacked = UnpackedArchive(tmp_path)
    unpacked.directories["main/x/b"] = Metadata(0o777, 1)
    before = tree_state(outside)

    problems = finish_files(unpacked, new, lambda name: new / "x" / "b")

    assert len(problems) == 1
    assert tree_state(outside) == before


def test_symlink_in_the_place_of_a_git_directory(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    own = make_repo(tmp_path / "own", {"b.txt": "b"})
    holder = repo / "holder"
    holder.mkdir()
    git(holder, "clone", "-q", "--bare", str(own), ".bare")
    git(holder / ".bare", "remote", "remove", "origin")
    write(holder / ".git", "gitdir: ./.bare\n")
    git(holder, "worktree", "add", "-q", str(holder / "main"))
    forgery = Forgery(backups.run(repo).archive)
    forgery.add_symlink("main/holder/.bare", str(outside))

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert list(outside.iterdir()) == []
    assert outcome.code == 1
    assert (tmp_path / "new" / "holder.git" / ".bare" / "HEAD").is_file()
