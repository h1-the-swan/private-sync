"""Save and restore stashes, the index, operations in progress, config and hooks."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups, Outcome
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


def try_git(repo: Path, *args: str, **environment: str) -> subprocess.CompletedProcess:
    """Run git where it may stop, as for a conflict."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        env={**os.environ, "GIT_EDITOR": "true", **environment},
    )  # fmt: skip


def status(repo: Path) -> str:
    return git(
        repo, "status", "--porcelain=v2", "--branch", "--show-stash",
        "--untracked-files=all",
    )  # fmt: skip


def flags(repo: Path) -> str:
    # git takes the mode of a file that was added with `-N` from the disk later on.
    return git(repo, "ls-files", "--stage", "-v").replace(
        "100755 e69de29b", "100644 e69de29b"
    )


def stashes(repo: Path) -> str:
    return git(repo, "stash", "list", "--date=raw", "--format=%H %gd %gs %gn %ge")


class Copy:
    """A restored Project, and one made with the commands in RESTORE.md."""

    def __init__(self, root: Path, outcome: Outcome, by_hand: Path) -> None:
        self.root = root
        self.outcome = outcome
        self.main = root / "api"
        self.linked = root / "linked"
        self.by_hand = by_hand / "restored"
        self.linked_by_hand = by_hand / "restored-worktrees" / "linked"


@pytest.fixture
def repo(home: Path) -> Path:
    files = {"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n", "d/e.txt": "e\n"}
    repo = make_repo(home / "code" / "api", files)
    git(repo, "worktree", "add", "-q", "-b", "feature", str(home / "code" / "linked"))
    return repo


@pytest.fixture
def linked(repo: Path) -> Path:
    return repo.parent / "linked"


@pytest.fixture
def round_trip(repo: Path, linked: Path, tmp_path: Path, backups: Backups):
    """Back up the Project, check the Archive and restore it in both ways."""

    def run(*, by_hand: bool = True) -> Copy:
        before = tree_state(repo.parent)
        backup = backups.run(repo)
        assert (backup.code, backup.err) == (0, ""), backup.out
        assert tree_state(repo.parent) == before
        assert backups.verify(backup.archive).code == 0
        outcome = backups.restore(backup.archive, tmp_path / "new")
        assert outcome.code == 0, outcome.out
        copy = Copy(tmp_path / "new", outcome, tmp_path / "unpacked")
        unpacked = backup.unpack(tmp_path / "unpacked")
        checkouts = [(repo, copy.main), (linked, copy.linked)]
        if by_hand:
            unpacked.follow_instructions()
            checkouts += [(repo, copy.by_hand), (linked, copy.linked_by_hand)]
        for original, restored in checkouts:
            expected = status(original)
            if by_hand and restored in (copy.by_hand, copy.linked_by_hand):
                # The upstream is in git's config, which the commands leave out.
                assert _without_branch(status(restored)) == _without_branch(expected)
            else:
                assert status(restored) == expected
            assert flags(restored) == flags(original)
            assert git(restored, "fsck", "--no-dangling") == ""
            assert "private-sync" not in git(restored, "for-each-ref")
        assert git(copy.main, "for-each-ref") == git(repo, "for-each-ref")
        return copy

    return run


def _without_branch(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if not line.startswith(("# branch.upstream", "# branch.ab"))
    ]


# Stashes.


def test_stashes_keep_their_order_messages_and_dates(repo: Path, round_trip) -> None:
    for number in range(3):
        write(repo / "a.txt", f"stash {number}")
        write(repo / f"new{number}.txt", "untracked")
        environment = {
            "GIT_COMMITTER_DATE": f"@{1_600_000_000 + number} +0530",
            "GIT_COMMITTER_NAME": f"Zoë {number}",
        }
        options = ["--include-untracked"] if number else []
        message = f"it's <number> {number} ü"
        try_git(repo, "stash", "push", *options, "-m", message, **environment)
        (repo / f"new{number}.txt").unlink(missing_ok=True)

    copy = round_trip()

    expected = stashes(repo)
    assert expected.count("\n") == 3
    assert "stash@{1600000002 +0530} On main: it's <number> 2 ü Zoë 2" in expected
    assert stashes(copy.main) == expected
    by_hand = git(copy.by_hand, "stash", "list", "--date=raw")
    assert by_hand == git(repo, "stash", "list", "--date=raw")
    assert "Stashes: 3\n" in copy.outcome.out
    git(copy.main, "stash", "drop")
    (copy.main / "new1.txt").unlink(missing_ok=True)
    git(copy.main, "stash", "pop")
    assert (copy.main / "a.txt").read_text() == "stash 1"
    assert (copy.main / "new1.txt").read_text() == "untracked"


def test_stash_without_a_reflog(repo: Path, round_trip) -> None:
    for text in ("lost", "kept"):
        write(repo / "a.txt", text)
        git(repo, "stash", "push", "-m", text)
    commit = git(repo, "rev-parse", "stash").strip()
    (repo / ".git" / "logs" / "refs" / "stash").unlink()

    # git doesn't list this one, though it is there.
    assert stashes(repo) == ""
    before = tree_state(repo)
    copy = _restore_without_comparing(round_trip)
    assert tree_state(repo) == before
    assert git(copy.main, "rev-parse", "stash@{0}").strip() == commit


def _restore_without_comparing(round_trip) -> Copy:
    # `--show-stash` counts entries of the reflog, which the copy has again.
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(round_trip.__globals__, "status", lambda repo: "")
        return round_trip()


LOG = ".git/logs/refs/stash"


def make_stashes(repo: Path) -> list[str]:
    """Three stashes, whose commits are returned with the newest first."""
    for text in ("one", "two", "three"):
        write(repo / "a.txt", text)
        git(repo, "stash", "push", "-q", "-m", text)
    return git(repo, "log", "-g", "--format=%H", "refs/stash", "--").split()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize("place", [LOG, ".git/logs/refs", ".git/logs"])
def test_stash_list_that_cannot_be_read(
    place: str, repo: Path, preview, backups: Backups, tmp_path: Path
) -> None:
    commits = make_stashes(repo)
    before = (repo / place).stat().st_mode
    (repo / place).chmod(0)
    try:
        planned = preview(repo)
        backup = backups.run(repo)
    finally:
        (repo / place).chmod(before)

    for code, out in ((planned.code, planned.out), (backup.code, backup.out)):
        assert code == 1
        assert out.count("older stashes may be missing") == 1
        assert "Permission denied" in out
    unpacked = backup.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [("git-state-not-saved", None, None)]
    assert "older stashes may be missing" in unpacked.not_included
    restored = backups.restore(backup.archive, tmp_path / "new")
    assert restored.code == 1
    # Everything else is there, with the one that is a ref.
    copy = tmp_path / "new" / "api"
    assert git(copy, "rev-parse", "stash@{0}").strip() == commits[0]
    assert git(copy, "for-each-ref") == git(repo, "for-each-ref")


@pytest.mark.parametrize("damage", ["zeros", "text", "missing-commit", "cut-off"])
def test_stash_list_that_is_damaged_in_part(
    damage: str, repo: Path, preview, backups: Backups, tmp_path: Path
) -> None:
    newest, middle, oldest = make_stashes(repo)
    lines = (repo / LOG).read_bytes().split(b"\n")
    kept = [newest, oldest]
    if damage == "zeros":
        lines[1] = bytes(len(lines[1]))
    elif damage == "text":
        lines[1] = b"garbage"
    elif damage == "missing-commit":
        lines[1] = lines[1].replace(middle.encode(), b"1" * 40)
    else:
        lines = [*lines[:2], lines[2][:-5]]
        kept = [newest, middle, oldest]
    write(repo / LOG, b"\n".join(lines))
    before = tree_state(repo)

    planned = preview(repo)
    backup = backups.run(repo)

    assert tree_state(repo) == before
    for code, out in ((planned.code, planned.out), (backup.code, backup.out)):
        assert code == 1
        assert "older stashes may be missing" in out
        assert "git can't use 1 of its 3 lines" in out
    assert "Stashes: unknown\n" in planned.out
    backups.restore(backup.archive, tmp_path / "new")
    saved = git(tmp_path / "new" / "api", "log", "-g", "--format=%H", "refs/stash")
    assert saved.split() == kept


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_reflogs_that_cannot_be_read_without_a_stash(repo: Path, preview) -> None:
    logs = repo / ".git" / "logs"
    logs.chmod(0)
    try:
        result = preview(repo)
    finally:
        logs.chmod(0o755)

    assert result.code == 0
    assert "tash" not in result.out.partition("Problems")[2]


# Staged content.


def test_staged_content_of_every_kind(repo: Path, linked: Path, round_trip) -> None:
    git(repo, "add", "-A")
    for name in ("moved", "chmod", "gone", "gone-staged", "still-there", "s p\n\"ä'"):
        write(repo / name, f"content of {name}\n" * 5)
    write(repo / "was-directory" / "x", "x")
    write(repo / "was-file", "x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")

    write(repo / "a.txt", "staged\n")
    git(repo, "add", "a.txt")
    write(repo / "a.txt", "on disk\n")
    git(repo, "mv", "moved", "renamed")
    git(repo, "update-index", "--chmod=+x", "chmod")
    (repo / "gone").unlink()
    git(repo, "rm", "-q", "gone-staged")
    git(repo, "rm", "-q", "--cached", "still-there")
    write(repo / "s p\n\"ä'", "staged")
    git(repo, "add", "-A", "s p\n\"ä'")
    write(repo / "empty", "")
    write(repo / "staged-and-deleted", "only in the index")
    git(repo, "add", "empty", "staged-and-deleted")
    (repo / "staged-and-deleted").unlink()
    git(repo, "rm", "-q", "-r", "--cached", "was-directory", "was-file")
    shutil.rmtree(repo / "was-directory")
    (repo / "was-file").unlink()
    write(repo / "was-directory", "a file now")
    write(repo / "was-file" / "x", "in a directory now")
    git(repo, "add", "was-directory", "was-file")
    write(repo / ":(top)intended", "later")
    write(repo / "intended.sh", "later").chmod(0o755)
    git(repo, "--literal-pathspecs", "add", "-N", ":(top)intended", "intended.sh")
    git(repo, "rm", "-q", "--cached", "b.txt")
    git(repo, "add", "-N", "b.txt")
    write(repo / "intended-and-gone", "")
    git(repo, "add", "-N", "intended-and-gone")
    (repo / "intended-and-gone").unlink()

    # The linked worktree has other changes.
    write(linked / "a.txt", "staged there\n")
    git(linked, "add", "a.txt")
    write(linked / "a.txt", "a\n")
    shutil.rmtree(linked / "d")

    copy = round_trip()

    assert git(copy.main, "show", ":a.txt") == "staged\n"
    assert (copy.main / "a.txt").read_text() == "on disk\n"
    assert git(copy.main, "show", ":staged-and-deleted") == "only in the index"
    assert not (copy.main / "gone").exists()
    assert (copy.main / "still-there").exists()
    assert git(copy.linked, "show", ":a.txt") == "staged there\n"
    assert not (copy.linked / "d" / "e.txt").exists()


def test_staged_files_without_any_commit(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "new", {})
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    write(repo / "a.txt", "on disk")
    git(repo, "tag", "blob", git(repo, "rev-parse", ":a.txt").strip())
    git(repo, "tag", "-d", "blob")

    run = backups.run(repo)

    assert run.code == 0
    assert backups.verify(run.archive).code == 0
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    for copy in (tmp_path / "new" / "new", unpacked.follow_instructions()):
        assert status(copy) == status(repo)
        assert git(copy, "show", ":a.txt") == "staged"


def test_index_flags_and_deleted_files(repo: Path, linked: Path, round_trip) -> None:
    write(repo / "f.txt", "f")
    git(repo, "add", "f.txt")
    git(repo, "update-index", "--skip-worktree", "a.txt", "b.txt")
    git(repo, "update-index", "--assume-unchanged", "c.txt", "b.txt", "d/e.txt")
    write(repo / "a.txt", "local config")
    (repo / "d" / "e.txt").unlink()
    git(linked, "update-index", "--assume-unchanged", "a.txt")

    copy = round_trip()

    assert (copy.main / "a.txt").read_text() == "local config"
    assert not (copy.main / "d" / "e.txt").exists()


@pytest.mark.parametrize("where", ["main", "linked"])
def test_sparse_checkout(where: str, repo: Path, linked: Path, round_trip) -> None:
    write(repo / "f" / "g.txt", "g")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "more")
    git(linked, "merge", "-q", "main")
    sparse = repo if where == "main" else linked
    git(sparse, "sparse-checkout", "set", "--sparse-index", "f")
    assert not (sparse / "d").exists()

    copy = round_trip()

    restored = copy.main if where == "main" else copy.linked
    assert not (restored / "d").exists()
    assert git(restored, "sparse-checkout", "list") == "f\n"
    assert not (copy.root / "api-not-in-effect").exists()
    git(restored, "sparse-checkout", "disable")
    assert (restored / "d" / "e.txt").read_text() == "e\n"


def test_sparse_worktree_of_a_bare_repository(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    bare = home / "api.git"
    git(home, "clone", "-q", "--bare", str(repo), str(bare))
    for name in ("one", "two"):
        git(bare, "worktree", "add", "-q", str(home / name))
    git(home / "one", "sparse-checkout", "set", "nothing")

    outcome = backups.restore(backups.run(bare).archive, tmp_path / "new")

    assert outcome.code == 0
    for name in ("one", "two"):
        assert status(tmp_path / "new" / name) == status(home / name)
        assert flags(tmp_path / "new" / name) == flags(home / name)
    assert git(tmp_path / "new/api.git", "rev-parse", "--is-bare-repository") == (
        "true\n"
    )


def test_submodule_entries(repo: Path, round_trip) -> None:
    commit = git(repo, "rev-parse", "HEAD").strip()
    for name in ("there", "gone"):
        entry = f"160000,{commit},{name}"
        git(repo, "update-index", "--add", "--cacheinfo", entry)
    (repo / "there").mkdir()

    copy = round_trip()

    assert (copy.main / "there").is_dir()
    assert not (copy.main / "gone").exists()


# Operations in progress.


@pytest.fixture(params=["main", "linked"])
def place(request: pytest.FixtureRequest, repo: Path, linked: Path) -> Path:
    """A Checkout on a branch whose `a.txt` conflicts with that of `other`."""
    checkout = repo if request.param == "main" else linked
    git(repo, "branch", "other")
    git(repo, "worktree", "add", "-q", str(repo.parent / "third"), "other")
    for text in ("1", "2"):
        write(repo.parent / "third" / "a.txt", f"other {text}\n")
        write(repo.parent / "third" / f"other{text}.txt", text)
        git(repo.parent / "third", "add", "-A")
        git(repo.parent / "third", "commit", "-q", "-m", f"other {text}")
    git(repo, "worktree", "remove", str(repo.parent / "third"))
    for text in ("1", "2", "3"):
        write(checkout / ("a.txt" if text == "2" else f"own{text}.txt"), f"own {text}")
        git(checkout, "add", "-A")
        git(checkout, "commit", "-q", "-m", f"own {text}")
    return checkout


def finish(checkout: Path, *command: str) -> str:
    """Resolve the conflict and continue. The commits that this makes, with content."""
    write(checkout / "a.txt", "resolved\n")
    git(checkout, "add", "a.txt")
    done = try_git(checkout, *command)
    assert done.returncode == 0, done.stderr
    assert "in progress" not in git(checkout, "status")
    return git(checkout, "log", "--format=%T %an %ae %s%n%b", "-20")


def copies_of(place: Path, copy: Copy) -> list[Path]:
    if place.name == "api":
        return [copy.main, copy.by_hand]
    return [copy.linked, copy.linked_by_hand]


# How to begin each, what the output calls it, and how to go on.
CONFLICTS = {
    "merge": (["merge", "other"], "merge", ["commit", "--no-edit"]),
    "squash": (["merge", "--squash", "other"], None, ["commit", "--no-edit"]),
    "rebase": (["rebase", "other"], "rebase", ["rebase", "--continue"]),
    "rebase-apply": (
        ["rebase", "--apply", "other"], "rebase", ["rebase", "--continue"]
    ),
    "cherry-pick": (
        ["cherry-pick", "other~1"], "cherry-pick", ["cherry-pick", "--continue"]
    ),
    "revert": (
        ["revert", "--no-edit", "HEAD~3", "HEAD"], "revert", ["revert", "--continue"]
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", CONFLICTS)
def test_a_conflicted_operation_can_be_continued(
    name: str, place: Path, round_trip
) -> None:
    start, operation, proceed = CONFLICTS[name]
    if name == "revert":
        for file in ("a.txt", "own3.txt"):
            write(place / file, "changed again\n")
            git(place, "commit", "-q", "-a", "-m", f"change {file}")
    assert try_git(place, *start).returncode != 0
    assert "\nu " in status(place)

    copy = round_trip()

    restored = copies_of(place, copy)
    if operation is None:
        assert "In progress" not in copy.outcome.out
    else:
        assert "In progress, and ready to be continued:" in copy.outcome.out
        assert f"{restored[0].name}: {operation}\n" in copy.outcome.out
    expected = finish(place, *proceed)
    assert [finish(checkout, *proceed) for checkout in restored] == [expected] * 2


def test_commits_that_are_still_to_be_picked(place: Path, round_trip) -> None:
    assert try_git(place, "cherry-pick", "other~1", "other").returncode != 0

    copy = round_trip()

    for checkout in copies_of(place, copy):
        write(checkout / "a.txt", "other 1\n")
        git(checkout, "add", "a.txt")
        assert try_git(checkout, "cherry-pick", "--continue").returncode == 0
        assert (checkout / "other2.txt").read_text() == "2"


def test_an_operation_can_be_given_up(place: Path, round_trip) -> None:
    before = git(place, "rev-parse", "HEAD")
    write(place / "b.txt", "not committed\n")
    assert try_git(place, "rebase", "--autostash", "other").returncode != 0
    assert (place / "b.txt").read_text() == "b\n"

    copy = round_trip()

    for checkout in copies_of(place, copy):
        git(checkout, "rebase", "--abort")
        assert git(checkout, "rev-parse", "HEAD") == before
        assert (checkout / "b.txt").read_text() == "not committed\n"
        branch = "main" if place.name == "api" else "feature"
        assert git(checkout, "branch", "--show-current") == f"{branch}\n"


def test_a_merge_with_an_autostash(place: Path, round_trip) -> None:
    write(place / "b.txt", "not committed\n")
    assert try_git(place, "merge", "--autostash", "other").returncode != 0

    copy = round_trip()

    for checkout in copies_of(place, copy):
        git(checkout, "merge", "--abort")
        assert (checkout / "b.txt").read_text() == "not committed\n"


def test_a_paused_interactive_rebase(place: Path, tmp_path: Path, round_trip) -> None:
    editor = tmp_path / "editor"
    editor.write_text(
        "#!/bin/sh\n"
        "sed -i -e '1s/^pick/edit/' -e '2s/^pick/reword/' "
        "-e '$a exec touch made-by-exec' \"$1\"\n"
    )
    editor.chmod(0o755)
    write(place / "c.txt", "not committed\n")
    started = try_git(
        place, "rebase", "-i", "--autostash", "HEAD~3",
        GIT_SEQUENCE_EDITOR=str(editor),
    )  # fmt: skip
    assert started.returncode == 0, started.stderr
    write(place / "own1.txt", "edited\n")
    git(place, "add", "own1.txt")

    copy = round_trip()

    name = "api" if place.name == "api" else "linked"
    assert (
        f"{name}: rebase. Continuing it runs these programs from the Archive:\n"
        "    exec touch made-by-exec\n"
    ) in copy.outcome.out
    for checkout in (place, *copies_of(place, copy)):
        assert not (checkout / "made-by-exec").exists()
        done = try_git(checkout, "rebase", "--continue")
        assert done.returncode == 0, done.stderr
        assert (checkout / "made-by-exec").exists()
        assert git(checkout, "show", "HEAD~2:own1.txt") == "edited\n"
        assert (checkout / "c.txt").read_text() == "not committed\n"


def test_verify_shows_the_programs_of_a_rebase(repo: Path, backups: Backups) -> None:
    git(repo, "rebase", "--exec", "true", "--root")
    write(repo / "a.txt", "2")
    git(repo, "commit", "-q", "-a", "-m", "2")
    try_git(repo, "rebase", "--exec", "false", "--exec", "echo $HOME", "HEAD~1")

    outcome = backups.verify(backups.run(repo).archive)

    assert "In progress when it was saved:\n  main: rebase." in outcome.out
    assert "\n    exec echo $HOME\n" in outcome.out


def test_git_am_in_progress(place: Path, tmp_path: Path, round_trip) -> None:
    patches = tmp_path / "patches"
    git(place, "format-patch", "-q", "-o", str(patches), "main..other")
    files = sorted(map(str, patches.iterdir()))
    assert try_git(place, "am", *files).returncode != 0

    copy = round_trip()

    assert ": git am\n" in copy.outcome.out
    for checkout in copies_of(place, copy):
        write(checkout / "a.txt", "other 1\n")
        write(checkout / "other1.txt", "1")
        git(checkout, "add", "-A")
        assert try_git(checkout, "am", "--continue").returncode == 0
        assert (checkout / "other2.txt").exists()
        assert git(checkout, "log", "-1", "--format=%s") == "other 2\n"


def test_a_bisect_in_progress(place: Path, round_trip) -> None:
    git(place, "bisect", "start", "HEAD", "HEAD~3")
    git(place, "bisect", "bad")

    copy = round_trip()

    restored = copies_of(place, copy)[0]
    assert ": bisect\n" in copy.outcome.out
    assert git(restored, "bisect", "log") == git(place, "bisect", "log")
    assert git(restored, "for-each-ref", "refs/bisect") == (
        git(place, "for-each-ref", "refs/bisect")
    )
    expected = git(place, "bisect", "bad")
    assert "is the first bad commit" in expected
    assert git(restored, "bisect", "bad") == expected
    branch = "main" if place.name == "api" else "feature"
    git(restored, "bisect", "reset")
    assert git(restored, "branch", "--show-current") == f"{branch}\n"


# Config, hooks and attributes.


HARMLESS = {
    "user.name": 'Zoë "Q" O\'Neil # not a comment',
    "user.email": "zoe@example.com",
    "pull.rebase": "true",
    "core.autocrlf": "input",
    "branch.main.description": 'two\nlines\twith \\ and "quotes"',
    "branch.main.rebase": "merges",
    "remote.origin.tagopt": "--no-tags",
    "remote.pushdefault": "origin",
}
OTHERS = {
    "alias.st": "!touch made-by-alias",
    "alias.plain": "-c core.pager=evil log",
    "core.fsmonitor": "touch made-by-fsmonitor",
    "core.sshcommand": "touch made-by-ssh",
    "core.editor": "evil",
    "core.worktree": "/elsewhere",
    "core.attributesfile": "../attributes",
    "filter.mine.clean": "evil",
    "gpg.program": "evil",
    "include.path": "../included",
    "remote.origin.uploadpack": "evil",
    "remote.origin.receivepack": "evil",
    "remote.origin.mirror": "true",
    "url.ext::evil.insteadof": "https://example.com/",
    "submodule.sub.update": "!evil",
    "user.signingkey": "ABC",
    "pull.octopus": "evil",
}


def test_harmless_settings_are_applied_and_others_put_aside(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    url = "https://example.com/api.git"
    git(repo, "remote", "add", "origin", url)
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "branch", "-q", "--set-upstream-to", "origin/main")
    # `core.worktree` and some others would break the git commands of the backup.
    for key, value in {**HARMLESS, **OTHERS}.items():
        if key not in ("core.worktree", "core.fsmonitor"):
            git(repo, "config", key, value)
    git(repo, "config", "--add", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
    with open(repo / ".git" / "config", "a") as file:
        file.write("[merge]\n\tff\n[made-up]\n\tname\n")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert (run.code, outcome.code) == (0, 0)
    restored = tmp_path / "new" / "api"
    config = str(restored / ".git" / "config")
    for key, value in HARMLESS.items():
        # `git` strips only the last newline.
        assert git(restored, "config", "--file", config, key) == f"{value}\n"
    assert git(restored, "config", "--type=bool", "merge.ff") == "true\n"
    assert git(restored, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main\n"
    assert git(restored, "remote", "get-url", "origin") == f"{url}\n"
    fetch = git(restored, "config", "--get-all", "remote.origin.fetch")
    assert fetch == "+refs/heads/*:refs/remotes/origin/*\n"

    listed = git(restored, "config", "--file", config, "--list", "--name-only")
    aside = tmp_path / "new" / "api-not-in-effect"
    shown = outcome.section("Not in effect")
    for key, value in OTHERS.items():
        if key in ("core.worktree", "core.fsmonitor"):
            continue
        assert key not in listed.splitlines()
        assert git(restored, "config", "--file", str(aside / "config"), key) == (
            f"{value}\n"
        )
        assert f"git setting {key}" in shown
    assert "git setting made-up.name" in shown
    assert "git setting remote.origin.fetch" in shown
    assert not any("extensions" in line or "core.bare" in line for line in shown)


@pytest.mark.parametrize(
    "url",
    [
        "ext::sh -c 'touch made-by-url'",
        "fd::17",
        "--upload-pack=evil",
        "made-up://example.com/a",
        "ssh://-oProxyCommand=evil/a",
    ],
)
def test_remote_with_a_url_that_runs_a_program(
    url: str, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "config", "remote.odd.url", url)
    git(repo, "config", "branch.main.remote", "odd")
    git(repo, "config", "branch.main.merge", "refs/heads/main")
    git(repo, "config", "branch.feature.remote", url)

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert outcome.code == 0
    restored = tmp_path / "new" / "api"
    assert git(restored, "remote") == ""
    assert "odd" not in (restored / ".git" / "config").read_text()
    assert try_git(restored, "config", "branch.feature.remote").returncode == 1
    shown = outcome.section("Not in effect")
    assert "git setting remote.odd.url" in shown
    assert "git setting branch.main.remote" in shown


def test_what_is_put_aside_can_be_turned_on(
    repo: Path, linked: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "config", "alias.hello", "!echo hello")
    git(repo, "config", "extensions.worktreeConfig", "true")
    git(linked, "config", "--worktree", "core.editor", "true")
    write(repo / ".git" / "hooks" / "lib" / "helper", "touch made-by-hook\n")
    hook = write(
        repo / ".git" / "hooks" / "post-commit",
        '#!/bin/sh\n. "$(git rev-parse --git-common-dir)/hooks/lib/helper"\n',
    )
    hook.chmod(0o755)
    (repo / ".git" / "hooks" / "post-merge").symlink_to("post-commit")
    write(repo / ".git" / "hooks" / "pre-push.sample", "#!/bin/sh\n")
    write(repo / ".git" / "info" / "attributes", "*.txt diff=mine\n")
    write(repo / ".git" / "info" / "exclude", "*.log\n")

    destination = tmp_path / "a new place"
    outcome = backups.restore(backups.run(repo).archive, destination)

    assert outcome.code == 0
    restored = destination / "api"
    aside = destination / "api-not-in-effect"
    assert outcome.section("Not in effect") == [
        "git setting alias.hello",
        "git setting core.editor, in worktrees/linked/config.worktree",
        "hook lib/helper",
        "hook post-commit",
        "hook post-merge",
        "info/attributes, which chooses programs for some files",
    ]
    assert not (restored / ".git" / "hooks").exists()
    assert (restored / ".git" / "info" / "exclude").read_text() == "*.log\n"
    git(restored, "commit", "-q", "--allow-empty", "-m", "nothing")
    assert not (restored / "made-by-hook").exists()
    assert try_git(restored, "hello").returncode == 1

    text = (aside / "HOW-TO-TURN-ON.txt").read_text()
    commands = [line[4:] for line in text.splitlines() if line.startswith("    ")]
    assert commands
    for command in commands:
        assert f"  {command}\n" in outcome.out
        subprocess.run(["sh", "-eu", "-c", command], check=True)

    assert git(restored, "hello") == "hello\n"
    assert try_git(restored, "config", "core.editor").returncode == 1
    assert git(destination / "linked", "config", "core.editor") == "true\n"
    git(restored, "commit", "-q", "--allow-empty", "-m", "nothing")
    assert (restored / "made-by-hook").exists()
    assert os.readlink(restored / ".git" / "hooks" / "post-merge") == "post-commit"
    checked = git(restored, "check-attr", "diff", "a.txt")
    assert checked == "a.txt: diff: mine\n"


def test_harmless_attributes_are_applied(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / ".git" / "info" / "attributes", "*.txt -text whitespace=cr-at-eol\n")

    outcome = backups.restore(backups.run(repo).archive, tmp_path / "new")

    assert git(tmp_path / "new" / "api", "check-attr", "text", "a.txt") == (
        "a.txt: text: unset\n"
    )
    assert "Not in effect" not in outcome.out
    assert sorted(path.name for path in (tmp_path / "new").iterdir()) == [
        "api",
        "linked",
    ]


def test_hooks_directory_that_is_a_symlink(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    write(home / "hooks" / "post-commit", "#!/bin/sh\n").chmod(0o755)
    shutil.rmtree(repo / ".git" / "hooks")
    (repo / ".git" / "hooks").symlink_to(home / "hooks")

    run = backups.run(repo)
    outcome = backups.restore(run.archive, tmp_path / "new")

    assert backups.verify(run.archive).code == 0
    assert outcome.section("Not in effect") == [f"hook a symlink to {home / 'hooks'}"]
    assert not os.path.lexists(tmp_path / "new" / "api" / ".git" / "hooks")


@pytest.mark.parametrize("encrypt", [True, False])
def test_secrets_in_the_config_are_left_out(
    encrypt: bool, repo: Path, linked: Path, tmp_path: Path, backups: Backups
) -> None:
    if not encrypt:
        backups.without_encryption()
    git(repo, "config", "extensions.worktreeConfig", "true")
    settings = {
        "remote.origin.url": "https://me:s3cret@example.com/a.git",
        "remote.origin.pushurl": "https://s3cret@example.com/b.git",
        "http.extraheader": "AUTHORIZATION: basic s3cret",
        "http.https://me:s3cret@example.com/.proxy": "http://p:s3cret@proxy.example",
        "url.https://oauth2:s3cret@example.com/.insteadof": "https://example.com/",
        "credential.helper": "!f() { echo password=s3cret; }; f",
        "sendemail.smtppass": "s3cret",
        "github.token": "s3cret",
        "alias.up": "!curl https://me:s3cret@example.com/x",
    }
    for key, value in settings.items():
        git(repo, "config", key, value)
    git(repo, "config", "credential.username", "me")
    git(linked, "config", "--worktree", "http.extraheader", "s3cret")

    run = backups.run(repo)
    unpacked = run.unpack(tmp_path / "unpacked")
    outcome = backups.restore(run.archive, tmp_path / "new")

    for root in (unpacked.root, tmp_path / "new"):
        for path in root.rglob("*"):
            assert path.is_dir() or b"s3cret" not in path.read_bytes(), path
    for name in (
        "http.extraheader",
        "remote.origin.url",
        "url.https://example.com/.insteadof",
        "credential.helper",
    ):
        assert name in unpacked.not_included
        assert name in outcome.section("Settings that were saved without")
    assert "credential.username" not in unpacked.not_included
    assert "s3cret" not in run.out + outcome.out


def test_config_that_cannot_be_read_is_a_problem(
    repo: Path, linked: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "config", "extensions.worktreeConfig", "true")
    write(repo / ".git" / "hooks" / "pre-commit", "#!/bin/sh\n").chmod(0o000)
    if os.access(repo / ".git" / "hooks" / "pre-commit", os.R_OK):
        pytest.skip("this user can read every file")

    run = backups.run(repo)

    assert run.code == 1
    assert "hooks/pre-commit isn't saved: " in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [("git-state-not-saved", None, None)]
    assert backups.verify(run.archive).code == 1


# Archives without a part.


@pytest.mark.parametrize("option", ["missing", "--no-worktrees"])
def test_work_in_worktrees_that_are_not_here_stays_reachable(
    option: str, repo: Path, linked: Path, tmp_path: Path, backups: Backups
) -> None:
    write(linked / "a.txt", "only staged\n")
    git(linked, "add", "a.txt")
    git(linked, "checkout", "-q", "--detach")
    git(linked, "commit", "-q", "-m", "detached")
    write(linked / "a.txt", "staged later\n")
    git(linked, "add", "a.txt")
    options = [option]
    if option == "missing":
        shutil.rmtree(linked)
        options = []

    run = backups.run(repo, *options)

    outcome = backups.restore(run.archive, tmp_path / "new")
    unpacked = run.unpack(tmp_path / "unpacked")
    by_hand = unpacked.follow_instructions()
    [line] = outcome.section("Trees and other objects")
    ref, what = line.split(": ")
    assert what == "linked, staged content"
    assert f"- {ref}: linked, staged content" in unpacked.restore
    for restored in (tmp_path / "new" / "api", by_hand):
        assert git(restored, "show", f"{ref}:a.txt") == "staged later\n"
        assert git(restored, "fsck", "--no-dangling") == ""
    [line] = outcome.section("Commits of worktrees")
    assert git(by_hand, "show", f"{line.split(': ')[0]}:a.txt") == "only staged\n"


def test_early_cut_off_saves_none_of_it(
    repo: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "a.txt", "stashed")
    git(repo, "stash")
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    write(repo / ".git" / "hooks" / "pre-commit", "#!/bin/sh\n")

    run = backups.run(repo, "--through", "unsaved")

    assert run.code == 0
    assert backups.verify(run.archive).code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    assert not (unpacked.root / "git").exists()
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert "Not in effect" not in outcome.out
    assert (tmp_path / "new" / "api" / "a.txt").read_text() == "staged"


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_object_formats(
    object_format: str, home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = home / "new"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", f"--object-format={object_format}")
    write(repo / "a.txt", "a")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    write(repo / "later.txt", "")
    git(repo, "add", "-N", "later.txt")

    run = backups.run(repo)

    assert run.code == 0
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    for copy in (tmp_path / "new" / "new", unpacked.follow_instructions()):
        assert status(copy) == status(repo)
        assert git(copy, "show", ":a.txt") == "staged"


def test_damaged_index_is_a_problem(
    repo: Path, linked: Path, tmp_path: Path, backups: Backups
) -> None:
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    write(repo / ".git" / "worktrees" / "linked" / "index", "damaged")

    run = backups.run(repo)

    assert run.code == 1
    assert "staged content of worktree linked isn't saved: " in run.out
    assert backups.verify(run.archive).code == 1
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 1
    assert "staged content of worktree linked isn't saved: " in outcome.out
    assert git(tmp_path / "new" / "api", "show", ":a.txt") == "staged"
    assert (tmp_path / "new" / "linked" / "a.txt").read_text() == "a\n"
