"""The setting to save only the commits that are on no remote."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write
from recording_remote import Remote

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

REFS = ("for-each-ref", "--format=%(objectname) %(refname) %(symref)")


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    remote = Remote(tmp_path)
    git(remote.path, "branch", "pushed")
    git(remote.path, "tag", "-a", "-m", "one", "v1", "HEAD~2")
    git(remote.path, "tag", "light", "HEAD~3")
    return remote


@pytest.fixture
def repo(home: Path, remote: Remote, backups: Backups) -> Path:
    """A clone with work of every kind that is on no remote, and the setting on."""
    repo = remote.clone(home / "repo")
    backups.save_only_unpushed("~/repo")
    git(repo, "branch", "pushed", "origin/pushed")
    git(repo, "branch", "behind", "HEAD~3")
    git(repo, "worktree", "add", "-q", "--detach", str(home / "elsewhere"), "HEAD~1")
    write(home / "elsewhere" / "new.txt", "in the worktree")
    write(repo / "own.txt", "own\n")
    git(repo, "add", "own.txt")
    git(repo, "commit", "-q", "-m", "own")
    write(repo / "own.txt", "stashed\n")
    git(repo, "stash", "push", "-q", "-m", "stashed")
    write(repo / "own.txt", "staged\n")
    git(repo, "add", "own.txt")
    write(repo / "own.txt", "edited\n")
    write(repo / "new.txt", "new")
    return repo


def mirror(remote: Remote, place: Path) -> Path:
    """What the user is told to get before a restore."""
    git(place.parent, "clone", "-q", "--mirror", remote.path.as_uri(), str(place))
    return place


def state(repo: Path) -> list[str]:
    commands = REFS, ("status", "--porcelain=v2"), ("stash", "list"), ("diff",)
    return [git(repo, *command) for command in commands]


def test_restore_with_the_remote(
    repo: Path, remote: Remote, home: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    before = tree_state(repo)
    counted = preview(repo)
    run = backups.run(repo)

    assert (counted.code, run.code, run.err) == (0, 0, "")
    assert tree_state(repo) == before
    assert not remote.was_contacted
    for output in (counted.out, run.out):
        assert "only the commits that are on no remote" in output
    base = mirror(remote, tmp_path / "base.git")
    of_base = tree_state(base)
    with_base = ("--key", str(backups.key_file), "--history-from", str(base))
    verified = backups.verify(run.archive, *with_base)
    assert verified.code == 0
    assert "git accepts the history" in verified.out

    outcome = backups.restore(run.archive, tmp_path / "new", *with_base)

    assert outcome.code == 0, outcome.out
    assert tree_state(base) == of_base
    shutil.rmtree(base)
    restored = tmp_path / "new" / "repo"
    assert state(restored) == state(repo)
    assert state(tmp_path / "new" / "elsewhere") == state(home / "elsewhere")
    git(restored, "fsck", "--full")
    assert not (restored / ".git" / "objects" / "info" / "alternates").exists()


def test_the_archive_has_no_pushed_content(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups, preview
) -> None:
    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    bundle = unpacked.root / "git" / "history.bundle"
    borrowing = tmp_path / "all.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(borrowing))
    heads = git(borrowing, "bundle", "list-heads", str(bundle)).split("\n")
    names = {line.partition(" ")[2] for line in heads if line}
    assert "refs/heads/main" in names
    assert names.isdisjoint({"refs/heads/pushed", "refs/heads/behind"})
    assert not any(name.startswith("refs/remotes/") for name in names)
    listed = {ref["name"] for ref in unpacked.manifest["git"]["refs"]}
    assert {"refs/heads/pushed", "refs/heads/behind", "refs/tags/v1"} <= listed
    assert unpacked.manifest["git"]["only_unpushed"] is True
    size = bundle.stat().st_size
    estimate = counted_bytes(preview(repo, "--json").out)
    assert size / 3 < estimate < size * 3


def counted_bytes(output: str) -> int:
    layers = json.loads(output)["preview"]["layers"]
    return next(layer["size"] for layer in layers if layer["layer"] == "history")


def test_restore_by_hand(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    for text in (unpacked.restore, unpacked.not_included):
        assert remote.path.as_uri() in text
        assert "as of the last fetch or push" in text
    restored = unpacked.follow_instructions()

    assert git(restored, *REFS) == git(repo, *REFS)
    assert git(restored, "stash", "list") == git(repo, "stash", "list")
    assert (restored / "own.txt").read_text() == "edited\n"
    assert git(restored, "diff", "--cached") == git(repo, "diff", "--cached")


def test_restore_without_the_remote(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo).archive

    verified = backups.verify(archive)
    assert verified.code == 0
    assert "Not checked: the history" in verified.out
    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 1
    restored = tmp_path / "new" / "repo"
    assert {path.name for path in restored.iterdir()} == {"own.txt", "new.txt"}
    assert (restored / "own.txt").read_text() == "edited\n"
    assert (tmp_path / "new" / "elsewhere" / "new.txt").exists()
    url = remote.path.as_uri()
    assert f"git clone --mirror -- {url}" in outcome.out
    assert "--history-from base.git and a new directory" in outcome.out
    # What the saved commits build on.
    assert git(repo, "rev-parse", "origin/main").strip() in outcome.out
    assert not remote.was_contacted


def test_remote_that_has_moved_on(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo).archive
    git(remote.path, "commit", "-q", "--allow-empty", "-m", "later")
    base = mirror(remote, tmp_path / "base.git")

    outcome = backups.restore(
        archive, tmp_path / "new", "--key", str(backups.key_file),
        "--history-from", str(base),
    )  # fmt: skip

    assert outcome.code == 0
    assert state(tmp_path / "new" / "repo") == state(repo)


def test_remote_that_lost_a_branch_that_nothing_builds_on(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    git(remote.path, "switch", "-q", "-c", "topic")
    git(remote.path, "commit", "-q", "--allow-empty", "-m", "topic")
    git(remote.path, "switch", "-q", "main")
    git(repo, "fetch", "-q")
    archive = backups.run(repo).archive
    git(remote.path, "branch", "-D", "topic")
    lost = git(repo, "rev-parse", "origin/topic").strip()
    base = mirror(remote, tmp_path / "base.git")

    outcome = backups.restore(
        archive, tmp_path / "new", "--key", str(backups.key_file),
        "--history-from", str(base),
    )  # fmt: skip

    assert outcome.code == 1
    problems = "".join(outcome.section("Problems while restoring"))
    assert "refs/remotes/origin/topic" in problems and lost in problems
    restored = git(tmp_path / "new" / "repo", *REFS).splitlines()
    assert restored == [
        line for line in git(repo, *REFS).splitlines() if "origin/topic" not in line
    ]


def test_remote_that_lost_what_the_commits_build_on(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo).archive
    needed = git(repo, "rev-parse", "origin/main").strip()
    old = git(remote.path, "rev-parse", "HEAD~3").strip()
    for branch in ("main", "pushed"):
        git(remote.path, "update-ref", f"refs/heads/{branch}", old)
    base = mirror(remote, tmp_path / "base.git")
    options = ("--key", str(backups.key_file), "--history-from", str(base))

    outcome = backups.restore(archive, tmp_path / "new", *options)

    assert outcome.code == 1
    assert needed in outcome.out
    assert (tmp_path / "new" / "repo" / "own.txt").read_text() == "edited\n"
    assert not (tmp_path / "new" / "repo" / ".git").exists()
    verified = backups.outcome("verify", str(archive), *options)
    assert verified.code == 2 and needed in verified.err


def test_history_from_something_else(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo).archive
    write(tmp_path / "plain" / "a.txt", "a")

    for name, reason in (("no", "doesn't exist"), ("plain", "no git repository in")):
        base = tmp_path / name
        options = ("--key", str(backups.key_file), "--history-from", str(base))
        for outcome in (
            backups.outcome("verify", str(archive), *options),
            backups.restore(archive, tmp_path / "new", *options),
        ):
            assert outcome.code == 2
            assert reason in outcome.err and str(base) in outcome.err
            assert "fatal:" not in outcome.err
        assert not (tmp_path / "new").exists()


def test_history_from_a_clone_inside_another_repository(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo).archive
    outer = make_repo(tmp_path / "outer", {"b.txt": "b"})
    middle = make_repo(outer / "vendor" / "middle", {"c.txt": "c"})
    git(tmp_path, "clone", "-q", remote.path.as_uri(), str(middle / "lib"))
    options = ("--key", str(backups.key_file), "--history-from")

    outcome = backups.restore(archive, tmp_path / "new", *options, str(outer))

    assert outcome.code == 0, outcome.err
    assert state(tmp_path / "new" / "repo") == state(repo)


def test_forged_list_of_refs(
    repo: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    backups.without_encryption()
    backups.save_only_unpushed("~/repo")
    forgery = Forgery(backups.run(repo).archive)
    name = "git/packed-refs"
    (content,) = (data for entry, data in forgery.entries if entry.name == name)
    content = content.replace(b"refs/heads/main", b"refs/heads/evil")
    forgery.replace(name, content)
    git_state = forgery.manifest["git"]
    for item in git_state["files"]:
        if item["path"] == name:
            item["sha256"] = hashlib.sha256(content).hexdigest()
    forgery.change_manifest(lambda manifest: manifest.update(git=git_state))
    archive = forgery.write(tmp_path / "forged.tar.gz")
    base = mirror(remote, tmp_path / "base.git")

    outcome = backups.restore(archive, tmp_path / "new", "--history-from", str(base))

    assert outcome.code == 2
    assert "the list of refs isn't that in the manifest" in outcome.err


def test_nothing_unpushed(
    home: Path, remote: Remote, tmp_path: Path, backups: Backups, preview
) -> None:
    repo = remote.clone(home / "repo")
    # An annotated tag is an object of its own, which only a ref of that name leads to.
    git(repo, "tag", "-d", "v1")
    backups.save_only_unpushed(str(repo))

    counted = preview(repo)
    run = backups.run(repo)

    assert (counted.code, run.code) == (0, 0)
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.manifest["git"]["bundle"] is None
    base = mirror(remote, tmp_path / "base.git")
    outcome = backups.restore(
        run.archive, tmp_path / "new", "--key", str(backups.key_file),
        "--history-from", str(base),
    )  # fmt: skip
    assert outcome.code == 0
    assert state(tmp_path / "new" / "repo") == state(repo)
    assert git(unpacked.follow_instructions(), *REFS) == git(repo, *REFS)


def test_preview_names_the_setting_for_a_very_large_history(
    home: Path, remote: Remote, backups: Backups, preview, monkeypatch
) -> None:
    repo = remote.clone(home / "repo")
    lines = '    [projects."~/repo"]\n    only_unpushed_commits = true\n'
    assert lines not in preview(repo).out
    monkeypatch.setattr("private_sync.preview.VERY_LARGE_HISTORY_SIZE", 1000)

    counted = preview(repo)

    warnings = counted.section("Warnings")
    assert "history is very large" in warnings
    assert f"\n{lines}" in f"\n{warnings}\n"
    assert str(backups.config) in warnings
    (warning,) = json.loads(preview(repo, "--json").out)["preview"]["warnings"]
    assert warning["size_with_config_lines"] < warning["size"]

    with open(backups.config, "a") as config:
        config.write(warning["config_lines"])
    counted = preview(repo)
    assert "Warnings" not in counted.out
    assert "only the commits that are on no remote" in counted.section("Notes")


def test_no_setting_is_named_without_a_remote(home: Path, preview, monkeypatch) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    monkeypatch.setattr("private_sync.preview.VERY_LARGE_HISTORY_SIZE", 10)

    counted = preview(repo)

    assert "history is very large" in counted.section("Warnings")
    assert "only_unpushed_commits" not in counted.out


@pytest.mark.parametrize("kind", ["no remote", "no URL", "shallow"])
def test_setting_without_an_effect(
    kind: str,
    home: Path,
    remote: Remote,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    if kind == "shallow":
        repo = remote.clone(home / "repo", "--depth=2")
    elif kind == "no URL":
        repo = remote.clone(home / "repo")
        git(repo, "config", "--unset", "remote.origin.url")
    else:
        repo = make_repo(home / "repo", {"a.txt": "a"})
    backups.save_only_unpushed("~/repo")

    counted = preview(repo)
    run = backups.run(repo)

    assert (counted.code, run.code) == (0, 0)
    for output in (counted.out, run.out):
        assert "`only_unpushed_commits` has no effect" in output
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    assert git(tmp_path / "new" / "repo", *REFS) == git(repo, *REFS)


def test_only_the_config_of_the_user_can_turn_it_on(
    home: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    repo = remote.clone(home / "repo")
    setting = '[projects."~/repo"]\nonly_unpushed_commits = true\n'
    write(repo / "config.toml", setting)
    write(repo / ".private-sync" / "config.toml", setting)
    backups.save_only_unpushed("~/another")

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    assert unpacked.manifest["git"]["only_unpushed"] is False


@pytest.mark.parametrize(
    "lines, error",
    [
        ("[projects]\n'~/a' = 1", "projects.~/a must be a table"),
        ("[projects.'~/a']\nonly_unpushed_commits = 1", "must be true or false"),
        ("[projects.'~/a']\nother = true", "unknown setting: projects.~/a.other"),
        ("[projects.a]\nonly_unpushed_commits = true", "must start with / or ~"),
    ],
)
def test_invalid_settings(
    lines: str, error: str, repo: Path, backups: Backups, preview
) -> None:
    backups.configure(f'path = "{backups.target}"\n{lines}')

    assert error in backups.fail(repo)
    counted = preview(repo)
    assert counted.code == 0
    assert "so its settings for this Project aren't used" in counted.out


def test_compare(repo: Path, remote: Remote, home: Path, backups: Backups) -> None:
    key = ("--key", str(backups.key_file))
    archive = str(backups.run(repo).archive)
    here = remote.clone(home / "here")
    before = tree_state(here)

    outcome = backups.outcome("compare", archive, str(here), *key)

    assert outcome.code == 0
    missing = outcome.section("Commits that are missing")
    assert missing[0] == "main: 1 commit"
    assert outcome.section("Staged content") == ["main/own.txt"]
    assert "stashed" in "".join(outcome.section("Stashes"))
    assert tree_state(here) == before
    assert not remote.was_contacted

    git(here, "reset", "-q", "--hard", "HEAD~3")
    git(here, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(here, "update-ref", "-d", "refs/remotes/origin/pushed")
    git(here, "tag", "-d", "v1")
    git(here, "reflog", "expire", "--expire=now", "--all")
    git(here, "gc", "-q", "--prune=now")
    outcome = backups.outcome("compare", archive, str(here), *key)

    assert outcome.code == 1
    assert "`git fetch`" in outcome.out
    assert "Unsaved edits" in outcome.out


@pytest.mark.parametrize("url", ["--upload-pack=touch evil", "ext::sh -c evil"])
def test_url_that_names_a_program_is_not_in_a_command(
    url: str, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    config = f'path = "{backups.target}"\nencrypt = false'
    backups.configure(config, public_key="")
    backups.save_only_unpushed("~/repo")
    forgery = Forgery(backups.run(repo).archive)
    forgery.change_manifest(lambda it: it["git"]["remotes"][0].update(url=url))

    outcome = backups.restore(forgery.write(tmp_path / "forged"), tmp_path / "new")

    assert outcome.code == 1
    assert "--history-from" in outcome.out
    commands = [line for line in outcome.out.split("\n") if "git clone" in line]
    assert not any("evil" in line for line in commands)
