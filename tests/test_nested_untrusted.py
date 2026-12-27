"""Archives made to do harm through what they say about nested repositories."""

import json
import os
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from nested_helpers import add_submodule, clone, commit, make_library
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


@pytest.fixture
def repo(home: Path, tmp_path: Path, backups: Backups) -> Path:
    backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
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


def add_git_file(
    forgery: Forgery, path: str, content: bytes, **settings: object
) -> None:
    """Add a file of git to the nested repository, or replace it."""
    name = f"nested/1/{path}"
    if any(entry.name == name for entry, _ in forgery.entries):
        forgery.replace(name, content)
    else:
        forgery.add(name, content, **settings)
    saved = {"path": path, "size": len(content)}
    saved["sha256"] = sha256(content).hexdigest()

    def change(nested: dict) -> None:
        files = nested["git"]["files"]
        files[:] = [it for it in files if it["path"] != path] + [saved]

    change_nested(forgery, change)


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
    add_git_file(forgery, "git/config", config.encode())
    add_git_file(forgery, "git/info/attributes", b"* filter=x\n")
    for name in ("post-checkout", "post-index-change", "reference-transaction"):
        add_git_file(forgery, f"git/hooks/{name}", script, mode=0o755)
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
