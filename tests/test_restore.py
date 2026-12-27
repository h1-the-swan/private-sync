"""Restore a Project with `restore`, and compare it with the original."""

import os
import shutil
import stat
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

BINARY = b"\0" * 20 * 1024


def refs(repo: Path) -> str:
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)")


def content(root: Path) -> dict[str, tuple[int, bytes]]:
    """Mode and content of the files and symlinks of a Checkout, without its `.git`."""
    return {
        os.path.relpath(path, root): (mode, content)
        for path, (mode, _, content) in tree_state(root).items()
        if not stat.S_ISDIR(mode) and ".git" not in Path(path).relative_to(root).parts
    }


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(home: Path, tmp_path: Path) -> Path:
    """A clone with unsaved and private files, and a linked worktree with its own."""
    upstream = make_repo(
        tmp_path / "upstream",
        {".gitignore": "*.bin\n.env\n", "a.txt": "a", "b/c.txt": "c", "run.sh": "x"},
    )
    repo = home / "code" / "api"
    repo.parent.mkdir()
    git(tmp_path, "clone", "-q", str(upstream), str(repo))
    (repo / "run.sh").chmod((repo / "run.sh").stat().st_mode | 0o111)
    git(repo, "commit", "-q", "-a", "-m", "local")
    git(repo, "branch", "not-checked-out", "HEAD~1")
    git(repo, "tag", "-a", "v1", "-m", "version 1")
    write(repo / "a.txt", "edited")
    write(repo / "b" / "new.txt", "new")
    write(repo / ".env", "TOKEN=1").chmod(0o600)
    write(repo / "data" / "large.bin", BINARY)
    linked = home / "code" / "linked"
    git(repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    write(linked / "b" / "c.txt", "edited there")
    write(linked / ".env", "TOKEN=2")
    return repo


def test_round_trip(repo: Path, tmp_path: Path, backups: Backups) -> None:
    archive = backups.run(repo).archive

    outcome = backups.restore(archive, tmp_path / "new")

    assert (outcome.code, outcome.err) == (0, "")
    assert sorted(os.listdir(tmp_path / "new")) == ["api", "linked"]
    restored, linked = tmp_path / "new" / "api", tmp_path / "new" / "linked"
    assert f"Restored: {restored}\n" in outcome.out
    assert outcome.section("Linked worktrees") == [
        f"linked: {linked}, was {repo.parent / 'linked'}"
    ]
    assert refs(restored) == refs(repo)
    for copy, original in ((restored, repo), (linked, repo.parent / "linked")):
        assert content(copy) == content(original)
        for command in (["status", "--porcelain"], ["symbolic-ref", "HEAD"]):
            assert git(copy, *command) == git(original, *command)
    assert git(restored, "fsck") == ""
    assert git(restored, "worktree", "list", "--porcelain").count("worktree ") == 2
    assert git(restored, "worktree", "prune", "--dry-run", "--verbose") == ""
    assert git(restored, "config", "remote.origin.url") == git(
        repo, "config", "remote.origin.url"
    )
    git(restored, "fetch", "-q", "origin")
    assert refs(restored) == refs(repo)


# Where things go.


def test_directory_must_be_empty(repo: Path, tmp_path: Path, backups: Backups) -> None:
    archive = backups.run(repo).archive
    full = write(tmp_path / "full" / "mine.txt", "mine").parent
    before = tree_state(tmp_path / "full")

    for directory, message in (
        (full, "isn't empty"),
        (full / "mine.txt", "Not a directory"),
        (tmp_path / "no" / "such", "the directory above it doesn't exist"),
    ):
        outcome = backups.restore(archive, directory)
        assert outcome.code == 2
        assert message in outcome.err
    assert tree_state(tmp_path / "full") == before
    assert not (tmp_path / "no").exists()

    (tmp_path / "empty").mkdir()
    assert backups.restore(archive, tmp_path / "empty").code == 0


def test_nested_worktrees_stay_nested(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    inner = repo / ".worktrees" / "inner"
    git(repo, "worktree", "add", "-q", str(inner))
    innermost = inner / "deep" / "innermost"
    git(repo, "worktree", "add", "-q", str(innermost))
    write(innermost / "todo.txt", "later")
    in_git = repo / ".git" / "kept" / "hidden"
    git(repo, "worktree", "add", "-q", str(in_git))

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    assert sorted(os.listdir(tmp_path / "new")) == ["api", "hidden", "linked"]
    restored = tmp_path / "new" / "api"
    for path in (inner, innermost):
        copy = restored / path.relative_to(repo)
        assert content(copy) == content(path)
        assert git(copy, "symbolic-ref", "HEAD") == git(path, "symbolic-ref", "HEAD")
    assert git(tmp_path / "new" / "hidden", "status", "--porcelain") == ""


def test_worktrees_with_clashing_names(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "code" / "api", {"a.txt": "a"})
    places = ["x/task", "y/task", "z/Task", "x/api", "y/restore-not-finished"]
    for number, name in enumerate(places):
        path = home / name
        git(repo, "worktree", "add", "-q", "-b", f"b{number}", str(path))
        write(path / "place.txt", name)

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    copies = {path for path in (tmp_path / "new").iterdir() if path.name != "api"}
    assert {(path / "place.txt").read_text() for path in copies} == set(places)
    assert len({path.name.casefold() for path in copies} | {"api"}) == 6
    names = os.listdir(repo / ".git" / "worktrees")
    restored = tmp_path / "new" / "api" / ".git" / "worktrees"
    assert sorted(os.listdir(restored)) == sorted(names)
    for name in names:
        # git's own name for a worktree still belongs to the same one.
        before = Path((repo / ".git" / "worktrees" / name / "gitdir").read_text())
        after = Path((restored / name / "gitdir").read_text())
        place = (after.parent / "place.txt").read_text()
        assert before.parent == home / place


@pytest.mark.parametrize("layout", ["api.git", "all/.bare", "all/.git"])
def test_bare_repository(
    layout: str, repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    directory = home / layout
    git(home, "clone", "-q", "--bare", str(repo), str(directory))
    project = directory if layout == "api.git" else directory.parent
    if layout == "all/.bare":
        write(project / ".git", "gitdir: ./.bare\n")
    write(project / ".private-sync-rules", "extras *.dat\n")
    git(directory, "worktree", "add", "-q", str(project / "trunk"), "main")
    git(directory, "worktree", "add", "-q", str(home / "far"), "feature")
    write(project / "trunk" / "new.txt", "new")

    outcome = backups.restore(backups.run(project).archive, tmp_path / "new")

    assert outcome.code == 0
    restored = tmp_path / "new" / project.name
    assert sorted(os.listdir(tmp_path / "new")) == sorted([project.name, "far"])
    assert refs(restored) == refs(project)
    assert git(restored, "rev-parse", "--is-bare-repository") == "true\n"
    assert (tmp_path / "new" / layout / "HEAD").is_file()
    assert content(restored / "trunk") == content(project / "trunk")
    assert git(restored / "trunk", "status", "--porcelain") == "?? new.txt\n"
    assert (restored / ".private-sync-rules").read_text() == "extras *.dat\n"
    if layout == "all/.bare":
        assert (restored / ".git").read_text() == "gitdir: ./.bare\n"


@pytest.mark.parametrize("option", [(), ("--no-worktrees",)])
def test_worktrees_that_are_not_in_the_archive(
    option: tuple[str, ...], repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    gone = home / "gone"
    git(repo, "worktree", "add", "-q", "--detach", str(gone))
    in_gone = commit(gone, "in gone")
    shutil.rmtree(gone)

    outcome = backups.restore(backups.run(repo, *option).archive, tmp_path / "new")

    absent = ["gone: its files couldn't be found when the Archive was made"]
    problems = outcome.section("Problems from when it was saved")
    if option:
        # Nobody asked for the files of worktrees, so this isn't a problem.
        assert (outcome.code, problems) == (0, [])
        assert os.listdir(tmp_path / "new") == ["api"]
        absent.append("linked: left out by `--no-worktrees`")
    else:
        assert outcome.code == 1
        assert "missing worktree gone" in problems[0]
    assert outcome.section("Checkouts that aren't in the Archive") == absent
    [kept] = outcome.section("Commits of worktrees that weren't restored")
    name, _, worktree = kept.partition(": ")
    assert worktree == "gone"
    restored = tmp_path / "new" / "api"
    assert set(refs(restored).splitlines()) - set(refs(repo).splitlines()) == {
        f"{name} {in_gone} "
    }


def test_detached_heads(repo: Path, tmp_path: Path, backups: Backups) -> None:
    linked = repo.parent / "linked"
    git(repo, "checkout", "-q", "--detach")
    heads = [commit(repo, "in main")]
    git(linked, "checkout", "-q", "--detach")
    heads.append(commit(linked, "in linked"))

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    copies = [tmp_path / "new" / "api", tmp_path / "new" / "linked"]
    assert [git(copy, "rev-parse", "HEAD").strip() for copy in copies] == heads
    assert refs(copies[0]) == refs(repo)
    assert git(copies[1], "status", "--porcelain").splitlines() == [" M b/c.txt"]


def test_branches_without_commits(home: Path, tmp_path: Path, backups: Backups) -> None:
    repo = make_repo(home / "repo", {})
    write(repo / "new.txt", "new")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    restored = tmp_path / "new" / "repo"
    assert git(restored, "symbolic-ref", "HEAD") == "refs/heads/main\n"
    assert git(restored, "status", "--porcelain") == "?? new.txt\n"

    git(repo, "add", "new.txt")
    commit(repo, "initial")
    git(repo, "worktree", "add", "-q", "--orphan", "-b", "fresh", str(home / "linked"))
    write(home / "linked" / "todo.txt", "later")
    assert backups.restore(backups.run(repo).archive, tmp_path / "more").code == 0
    linked = tmp_path / "more" / "linked"
    assert git(linked, "symbolic-ref", "HEAD") == "refs/heads/fresh\n"
    assert git(linked, "status", "--porcelain") == "?? todo.txt\n"


# Archives without some of the parts.


@pytest.mark.parametrize("encrypt", [True, False])
def test_plain_directory(
    encrypt: bool, home: Path, tmp_path: Path, backups: Backups
) -> None:
    if not encrypt:
        backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    write(home / "notes" / "sub" / "a.md", "text")
    write(home / "notes" / "large.bin", BINARY)
    archive = backups.run(home / "notes").archive

    # An unencrypted Archive needs no key.
    options = ("--key", str(backups.key_file)) if encrypt else ("--key", "/no/such")
    outcome = backups.restore(archive, tmp_path / "new", *options)

    assert outcome.code == 0
    assert os.listdir(tmp_path / "new") == ["notes"]
    assert content(tmp_path / "new" / "notes") == content(home / "notes")


def test_cut_off_before_the_history(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo, "--through", "unsaved").archive

    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 0
    assert "Left out: history, small-private, everything-else, extras" in outcome.out
    restored = tmp_path / "new" / "api"
    assert set(content(restored)) == {"a.txt", "b/new.txt"}
    assert set(content(tmp_path / "new" / "linked")) == {"b/c.txt"}
    assert not (restored / ".git").exists()
    head = git(repo, "rev-parse", "HEAD").strip()
    assert f"{restored}: {head}" in outcome.section("The Archive has no git history")


def test_cut_off_leaves_out_later_layers(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(repo, "--through", "small-private").archive

    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 0
    expected = content(repo)
    del expected["data/large.bin"]
    assert content(tmp_path / "new" / "api") == expected


def test_archive_with_a_recorded_problem(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(tmp_path / "gone"))
    shutil.rmtree(tmp_path / "gone")
    run = backups.run(repo)
    assert run.code == 1

    outcome = backups.restore(run.archive, tmp_path / "new")

    assert outcome.code == 1
    [problem] = outcome.section("Problems from when it was saved")
    assert problem.startswith("missing worktree gone")
    assert (tmp_path / "new" / "api" / "a.txt").read_text() == "edited"


# Files.


def test_modes_times_and_names(home: Path, tmp_path: Path, backups: Backups) -> None:
    directory = home / "files"
    names = [b"not-utf8-\xff\xfe", b"line\nbreak", b"-dash", b"d" * 200 + b"/x y"]
    for name in names:
        write(directory / os.fsdecode(name), name)
    script = write(directory / "sub" / "run.sh", "x")
    script.chmod(0o750)
    os.utime(script, ns=(0, 1_700_000_000_123_456_789))
    write(directory / "sub" / "read-only.txt", "x").chmod(0o444)
    (directory / "sub" / "link").symlink_to("run.sh")
    os.utime(directory / "sub" / "link", ns=(0, 10**18), follow_symlinks=False)
    (directory / "sub").chmod(0o2750)
    os.utime(directory / "sub", ns=(0, -1_500_000_000))

    outcome = backups.restore(backups.run(directory).archive, tmp_path / "new")

    assert outcome.code == 0
    # Mode, time and content of everything, the directories included.
    before, after = tree_state(directory), tree_state(tmp_path / "new" / "files")
    assert {os.path.relpath(path, tmp_path / "new"): state for path, state in
            after.items()} == {
        os.path.relpath(path, home): state for path, state in before.items()
    }  # fmt: skip


def test_file_that_ran_as_its_owner_loses_that(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    write(home / "files" / "tool", "x").chmod(0o4755)

    outcome = backups.restore(backups.run(home / "files").archive, tmp_path / "new")

    assert outcome.code == 1
    tool = tmp_path / "new" / "files" / "tool"
    assert stat.S_IMODE(tool.stat().st_mode) == 0o755
    assert str(tool) in outcome.section("Problems while restoring")[0]


def test_changes_of_type_are_restored(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    outside = write(tmp_path / "outside" / "x.txt", "outside").parent
    for name in ("to-file", "to-directory"):
        (repo / name).symlink_to(outside)
    write(repo / "file", "file")
    write(repo / "directory" / "x.txt", "tracked")
    git(repo, "add", "-A")
    commit(repo, "links")
    for name in ("to-file", "to-directory", "file"):
        (repo / name).unlink()
    shutil.rmtree(repo / "directory")
    write(repo / "to-file", "a file")
    write(repo / "to-directory" / "x.txt", "in a directory")
    write(repo / "file" / "y.txt", "a directory")
    write(repo / "directory", "a file")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    assert content(tmp_path / "new" / "api") == content(repo)
    assert (outside / "x.txt").read_text() == "outside"


def test_symlinks(repo: Path, home: Path, tmp_path: Path, backups: Backups) -> None:
    linked = repo.parent / "linked"
    far = home / "elsewhere" / "far"
    git(repo, "worktree", "add", "-q", str(far))
    targets = {
        repo / "inside": str(repo / "data" / "large.bin"),
        repo / "directory": f"{repo}/b/",
        repo / "root": str(repo),
        repo / "broken": str(repo / "no" / "such"),
        repo / "other": str(linked / "a.txt"),
        linked / "main": str(repo / "a.txt"),
        repo / "relative": "b/c.txt",
        repo / "b" / "up": "../a.txt",
        linked / "sibling": "../api/a.txt",
        far / "moved": "../../code/api/a.txt",
        repo / "outside": str(tmp_path),
        repo / "similar": f"{repo}-2/a.txt",
        repo / "dots": f"{repo}/../other/a.txt",
        repo / "b" / "relative-out": "../../other",
    }
    for link, target in targets.items():
        link.symlink_to(target)
    (repo / "committed").symlink_to(repo / "a.txt")
    git(repo, "add", "committed")
    commit(repo, "a link")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    new = tmp_path / "new"
    api = new / "api"
    expected = targets | {
        repo / "inside": f"{api}/data/large.bin",
        repo / "directory": f"{api}/b/",
        repo / "root": str(api),
        repo / "broken": f"{api}/no/such",
        repo / "other": f"{new}/linked/a.txt",
        linked / "main": f"{api}/a.txt",
        repo / "committed": str(repo / "a.txt"),
    }
    places = {repo: api, linked: new / "linked", far: new / "far"}
    copies = {
        link: next(
            new_root / link.relative_to(root)
            for root, new_root in places.items()
            if link.is_relative_to(root)
        )
        for link in expected
    }
    assert {link: os.readlink(copies[link]) for link in expected} == expected
    assert "Symlinks that now lead to the restored copy: 6\n" in outcome.out
    outside = ["outside", "similar", "dots", "b/relative-out"]
    assert sorted(outcome.section("Symlinks that lead outside the Project")) == sorted(
        f"{api / name} -> {targets[repo / name]}" for name in outside
    )
    assert outcome.section("Committed symlinks") == [f"{api}/committed -> {repo}/a.txt"]
    assert outcome.section("Relative symlinks to a checkout") == [
        f"{new}/far/moved -> ../../code/api/a.txt"
    ]
    assert git(api, "status", "--porcelain", "committed") == ""


# The user's own git settings.


def test_programs_in_the_users_git_settings_are_not_run(
    repo: Path, home: Path, tmp_path: Path, backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    write(repo / ".gitattributes", "*.txt filter=mark\n")
    git(repo, "add", ".gitattributes")
    commit(repo, "attributes")
    archive = backups.run(repo).archive
    marker = tmp_path / "ran"
    hook = write(tmp_path / "hooks" / "post-checkout", f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    reference = hook.with_name("reference-transaction")
    shutil.copy(hook, reference)
    config = tmp_path / "gitconfig"
    git(home, "config", "-f", str(config), "core.hooksPath", str(hook.parent))
    git(home, "config", "-f", str(config), "init.templateDir", str(hook.parent))
    git(home, "config", "-f", str(config), "filter.mark.smudge", f"touch {marker}; cat")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    outcome = backups.restore(archive, tmp_path / "new")

    assert outcome.code == 0
    assert backups.verify(archive).code == 0
    assert not marker.exists()
