import os
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
from json_helpers import JsonRun, run_json
from project_helpers import (
    git,
    give_input,
    make_repo,
    random_bytes,
    stand_in_program,
    tree_state,
    write,
    write_sparse,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
MB = 1024 * KB
COMPLETE = {"count": 0, "size": None}


@pytest.fixture
def preview(capsys: pytest.CaptureFixture[str]) -> Callable[..., JsonRun]:
    def run(project: Path, *options: str | Path) -> JsonRun:
        return run_json(capsys, "preview", project, "--json", *options)

    return run


def set_time(path: Path, text: str) -> None:
    moment = datetime.fromisoformat(text).timestamp()
    os.utime(path, (moment, moment))


def codes(notices: dict) -> list[str]:
    return [notice["code"] for notice in notices["items"]]


# The Project as a whole.


def test_layers_and_cut_offs(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitignore": "*.env\n*.bin\ndist/\n", "same": 1}
    )
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(repo / "new.txt", 100)
    write(repo / "a.env", 200)
    write(repo / "large.bin", random_bytes(20 * KB))
    write(linked / "large.bin", random_bytes(30 * KB))
    write(repo / "dist" / "out.js", 10)
    write(repo / ".private-sync-rules", "extras a.env\n")
    before = tree_state(tmp_path)

    result = preview(repo)

    assert tree_state(tmp_path) == before
    assert result.code == 0
    data = result.preview
    assert data["project"] == {"path": str(repo), "kind": "repository"}
    assert data["checkouts"] == [
        {
            "checkout": "main",
            "path": str(repo),
            "state": "included",
            "files": 4,
            "size": 100 + 200 + 20 * KB + len("extras a.env\n"),
        },
        {
            "checkout": "worktrees/linked",
            "path": str(linked),
            "state": "included",
            "files": 1,
            "size": 30 * KB,
        },
    ]
    assert data["commits_on_no_remote"] == 1
    assert data["unchanged_tracked_files"] == 4
    layers = {layer["layer"]: layer for layer in data["layers"]}
    assert list(layers) == [
        "unsaved",
        "history",
        "small-private",
        "everything-else",
        "extras",
    ]
    history = layers.pop("history")
    assert history["files"] is None and history["size_is_estimate"]
    assert {name: (at["files"], at["size"]) for name, at in layers.items()} == {
        "unsaved": (2, 113),
        "small-private": (0, 0),
        "everything-else": (1, 20 * KB),
        "extras": (2, 30 * KB + 200),
    }
    assert not any(layer["size_is_estimate"] for layer in layers.values())
    unsaved, *_, everything = data["cut_offs"]
    assert (unsaved["cut_off"], unsaved["size"]) == ("unsaved", 113)
    assert not unsaved["size_is_estimate"]
    assert everything["size"] == 113 + history["size"] + 50 * KB + 200
    assert everything["size_is_estimate"]
    # Random bytes can't be compressed.
    assert everything["estimated_archive_size"] > 50 * KB
    rule = {"line": 1, "destination": "extras", "pattern": "a.env"}
    assert data["rules"] == {
        "file": str(repo / ".private-sync-rules"),
        "file_exists": True,
        "source": ".private-sync-rules",
        "rules": [{"source": "project", **rule}],
    }
    dist = {
        "source": "built-in",
        "line": None,
        "destination": "never",
        "pattern": "dist",
    }
    assert data["ignored"]["by_rule"] == [{"rule": dist, "paths": 1}]
    assert data["ignored"]["paths"]["items"] == [
        {
            "path": "dist/",
            "rule": dist,
            "has_history": False,
            "checkouts": {"items": ["main"], "omitted": COMPLETE},
        }
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_problems_and_checkouts_that_are_not_looked_at(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"file": 1})
    for name in ("gone", "one", "two"):
        git(repo, "worktree", "add", "-q", str(tmp_path / name))
    shutil.rmtree(tmp_path / "gone")
    for name in ("one", "two"):
        (tmp_path / name / "locked").mkdir(mode=0)

    result = preview(repo, "--top", "0")

    assert result.code == 1
    assert result.preview["problems"]["omitted"]["count"] == 2
    data = preview(repo, "--top", "2").preview
    assert data["has_problems"]
    missing, locked = data["problems"]["items"]
    assert (missing["code"], missing["checkouts"]) == ("missing-worktree", None)
    assert missing["path"] is None
    assert str(tmp_path / "gone") in missing["message"]
    assert (locked["code"], locked["path"]) == ("unreadable", "locked/")
    assert locked["checkouts"]["items"] == ["worktrees/one", "worktrees/two"]
    states = {entry["checkout"]: entry["state"] for entry in data["checkouts"]}
    assert states == {
        "main": "included",
        "worktrees/gone": "missing",
        "worktrees/one": "included",
        "worktrees/two": "included",
    }

    left_out = preview(repo, "--no-worktrees")
    assert left_out.code == 0
    assert not left_out.preview["has_problems"]
    states = [entry["state"] for entry in left_out.preview["checkouts"]]
    assert states == ["included", "missing", "left-out", "left-out"]
    assert left_out.preview["checkouts"][2]["files"] is None


def test_many_problems_are_cut(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    for number in range(30):
        nested = project / f"{number:02}"
        nested.mkdir(parents=True)
        (nested / ".git").write_text("gitdir: nowhere")

    data = preview(project, "--top", "3").preview

    assert len(data["problems"]["items"]) == 3
    assert data["problems"]["omitted"] == {"count": 27, "size": None}
    assert len(preview(project, "--top", "25").preview["problems"]["items"]) == 25


def test_plain_directory_and_bare_repository(tmp_path: Path, preview) -> None:
    write(tmp_path / "plain" / "a.txt", 5)
    os.mkfifo(tmp_path / "plain" / "pipe")
    repo = make_repo(tmp_path / "repo", {"file": 1})
    bare = tmp_path / "bare.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    git(bare, "worktree", "add", "-q", str(tmp_path / "work"))

    plain = preview(tmp_path / "plain").preview

    assert plain["project"]["kind"] == "directory"
    assert plain["commits_on_no_remote"] is None
    assert plain["remotes"] is None
    assert not any(total["size_is_estimate"] for total in plain["cut_offs"])
    assert codes(plain["notes"]) == ["special-file"]
    assert plain["notes"]["items"][0]["path"] == "pipe"
    data = preview(tmp_path / "work").preview
    assert data["project"] == {"path": str(bare), "kind": "bare-repository"}
    assert [entry["checkout"] for entry in data["checkouts"]] == ["worktrees/work"]
    assert data["rules"]["file"] == str(bare / ".private-sync-rules")
    assert data["rules"]["file_exists"] is False


def test_warnings_about_rules_and_history(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"same": 1})
    write(repo / "new", 1)
    give_input(monkeypatch, "never nothing\nnever same\nnever new\nextras new\n")
    monkeypatch.setattr("private_sync.preview.VERY_LARGE_HISTORY_SIZE", 10)

    data = preview(repo, "--rules", "-").preview

    history, *others = data["warnings"]
    assert history["code"] == "very-large-history"
    assert history["size"] == data["layers"][1]["size"]
    assert [(at["code"], at["rule"]["line"]) for at in others] == [
        ("rule-matches-nothing", 1),
        ("rule-matches-only-tracked", 2),
        ("rule-overridden", 3),
    ]
    assert data["rules"]["source"] == "standard input"
    assert data["rules"]["file_exists"] is False


def test_config_directory_that_is_not_utf_8(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_repo(tmp_path / "remote", {"a.txt": 1})
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", str(tmp_path / "remote"), str(repo))
    monkeypatch.setattr("private_sync.preview.VERY_LARGE_HISTORY_SIZE", 10)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "caf\udce9"))

    (warning,) = preview(repo).preview["warnings"]

    assert "caf\\udce9/private-sync/config.toml" in warning["message"]


def test_databases_are_grouped_by_layer(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.db\nbuild/\n"})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    database = b"SQLite format 3\0" * 32
    for number in range(3):
        write(repo / f"{number}.db", database * (number + 1))
    write(tmp_path / "linked" / "2.db", database)
    write(repo / "build" / "x.db", database)

    small, ignored = preview(repo, "--top", "1").preview["databases"]

    assert small["code"] == "sqlite-left-out"
    assert small["layer"] == "small-private"
    assert small["left_out_by"] == ["unsaved", "history"]
    assert small["databases"]["omitted"] == {"count": 2, "size": 3 * 512}
    (largest,) = small["databases"]["items"]
    assert (largest["path"], largest["size"]) == ("2.db", 4 * 512)
    assert largest["checkouts"]["items"] == ["main"]
    assert largest["checkouts"]["omitted"]["count"] == 1
    assert ignored["layer"] is None
    assert ignored["left_out_by"][-1] == "extras"
    assert ignored["databases"]["items"][0]["path"] == "build/x.db"


# Large items.


def test_facts_about_a_large_directory(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo",
        {".gitignore": "/data/raw/\n", "data/.gitignore": "*.log\n", "data/same": 1},
    )
    linked, without = tmp_path / "linked", tmp_path / "without"
    for checkout in (linked, without, tmp_path / "with-other-data"):
        git(repo, "worktree", "add", "-q", str(checkout))
    shutil.rmtree(without / "data")
    for name in ("a.CSV", "b.csv", "c.tar.gz"):
        set_time(write_sparse(repo / "data" / "raw" / name, 40), "2020-01-01T00:00Z")
    set_time(write(repo / "data" / "raw" / "Makefile", 10), "2026-01-31T09:30:00.9Z")
    write(repo / "data" / "run.log", 20 * KB)
    for name in ("x.CSV", "y.CSV", "z.CSV"):
        path = write_sparse(linked / "data" / "raw" / name, 110)
        set_time(path, "2021-05-06T07:08:09Z")

    (item,) = preview(repo).preview["large_items"]["items"]

    assert item["code"] == "large-directory"
    assert item["path"] == "data/raw/"
    assert item["pattern"] == "/data/raw/"
    content = item["content"]
    assert (content["files"], content["size"]) == (7, 450 * MB + 10)
    assert content["newest_modification_time"] == "2026-01-31T09:30:00Z"
    assert content["extensions"]["items"] == [
        {"extension": ".csv", "files": 5, "size": 410 * MB},
        {"extension": ".gz", "files": 1, "size": 40 * MB},
        {"extension": "", "files": 1, "size": 10},
    ]
    assert [
        (at["layer"], at["git_state"], at["rule"], at["files"])
        for at in content["assignments"]
    ] == [
        ("small-private", "gitignored", None, 1),
        ("everything-else", "gitignored", None, 3),
        ("extras", "gitignored", None, 3),
    ]
    assert item["gitignore_rules"]["items"] == [
        {
            "rule": {"source": ".gitignore", "line": 1, "pattern": "/data/raw/"},
            "files": 7,
            "size": 450 * MB + 10,
        }
    ]
    assert item["in_main_checkout"]
    assert item["checkouts"]["items"] == [
        {
            "checkout": "worktrees/linked",
            "files": 3,
            "size": 330 * MB,
            "newest_modification_time": "2021-05-06T07:08:09Z",
        },
        {
            "checkout": "main",
            "files": 4,
            "size": 120 * MB + 10,
            "newest_modification_time": "2026-01-31T09:30:00Z",
        },
    ]
    assert item["absent_from"]["items"] == [
        "worktrees/with-other-data",
        "worktrees/without",
    ]
    assert item["large_files"]["items"] == [
        {
            "checkout": "worktrees/linked",
            "path": f"data/raw/{name}.CSV",
            "size": 110 * MB,
        }
        for name in "xyz"
    ]


def test_same_path_where_nothing_is_copied(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"model.bin": 5})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    write_sparse(tmp_path / "linked" / "model.bin", 110)

    (item,) = preview(repo).preview["large_items"]["items"]

    assert item["code"] == "large-file"
    assert not item["in_main_checkout"]
    assert item["present_without_content"]["items"] == ["main"]
    assert item["gitignore_rules"]["items"] == []
    assert item["content"]["assignments"][0]["git_state"] == "modified"
    assert [entry["reason_code"] for entry in item["withheld"]] == ["holds-unsaved"]

    give_input(monkeypatch, "extras *.bin\n")
    (item,) = preview(repo, "--rules", "-").preview["large_items"]["items"]
    (assignment,) = item["content"]["assignments"]
    assert assignment["rule"] == {
        "source": "project",
        "line": 1,
        "destination": "extras",
        "pattern": "*.bin",
    }


def test_gitignore_rules_come_from_every_checkout_and_kind_of_file(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.one\n!keep.one\n"})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "other", str(linked))
    write(linked / ".gitignore", "# moved down\n*.one\n")
    write(repo / ".git" / "info" / "exclude", "*.two\n")
    everywhere = write(tmp_path / "everywhere", "*.three\n")
    git(repo, "config", "core.excludesFile", str(everywhere))
    write(repo / "data" / ".gitignore", '":(top)*\n')
    for checkout in (repo, linked):
        for number, name in enumerate(("a.one", "b.two", "c.three")):
            write_sparse(checkout / "data" / name, 40 - number)
    write(repo / "data" / '":(top)x', 7)
    write(repo / "data" / "keep.one", 9)

    (item,) = preview(repo).preview["large_items"]["items"]

    rules = [
        (entry["rule"]["source"], entry["rule"]["line"], entry["rule"]["pattern"])
        for entry in item["gitignore_rules"]["items"]
    ]
    assert rules == [
        (str(repo / ".git" / "info" / "exclude"), 1, "*.two"),
        (str(everywhere), 1, "*.three"),
        (".gitignore", 1, "*.one"),
        (".gitignore", 2, "*.one"),
        ("data/.gitignore", 1, r'"\":(top)*"'),
    ]
    assert item["gitignore_rules"]["items"][0]["files"] == 2


def test_failure_to_explain_gitignore_is_not_an_error(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n"})
    write_sparse(repo / "a.bin", 110)
    stand_in_program(
        "git",
        """
        if "check-ignore" in sys.argv:
            sys.exit(128)
        os.execv(REAL, sys.argv)
        """,
        tmp_path,
        monkeypatch,
    )

    result = preview(repo)

    assert result.code == 0
    (item,) = result.preview["large_items"]["items"]
    assert item["gitignore_rules"] is None


def test_suggestions_state_savings_and_need_for_confirmation(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write_sparse(project / "model.bin", 110)

    (item,) = preview(project).preview["large_items"]["items"]

    move, leave_out = item["suggestions"]
    assert (move["code"], move["line"]) == ("move-to-extras", "extras /model.bin")
    assert not move["needs_confirmation"]
    assert [saving["size"] for saving in move["savings"]] == [0, 0, 0, 110 * MB, 0]
    assert (leave_out["code"], leave_out["line"]) == ("leave-out", "never /model.bin")
    assert leave_out["needs_confirmation"]
    assert leave_out["savings"][-1] == {
        "cut_off": "extras",
        "size": 110 * MB,
        "estimated_archive_size": item["estimated_archive_size"],
    }


def test_reasons_for_withheld_suggestions(tmp_path: Path, preview) -> None:
    def reasons(project: Path) -> dict[str, str]:
        (item,) = preview(project).preview["large_items"]["items"]
        assert all(entry["message"] for entry in item["withheld"])
        return {entry["code"]: entry["reason_code"] for entry in item["withheld"]}

    unprintable = tmp_path / "unprintable"
    write_sparse(unprintable / "a\nb.bin", 110)
    name = "name-not-printable"
    assert reasons(unprintable) == {"move-to-extras": name, "leave-out": name}

    ignored = tmp_path / "ignored"
    write_sparse(ignored / "data" / "a.bin", 60)
    write_sparse(ignored / "data" / "b.bin", 60)
    write(ignored / "data" / "secret", 1)
    write(ignored / ".private-sync-rules", "never secret\n")
    assert reasons(ignored) == {"move-to-extras": "brings-back-ignored"}

    nested = tmp_path / "nested"
    write_sparse(nested / "data" / "a.bin", 60)
    write_sparse(nested / "data" / "b.bin", 60)
    make_repo(nested / "data" / "repo", {})
    assert reasons(nested) == {"leave-out": "holds-nested-repository"}

    broken = make_repo(tmp_path / "broken", {})
    write(broken / ".git" / "HEAD", "nonsense")
    write_sparse(broken / "a.bin", 110)
    assert reasons(broken) == {"leave-out": "git-state-unknown"}

    if os.geteuid():
        locked = tmp_path / "locked"
        write_sparse(locked / "data" / "a.bin", 60)
        write_sparse(locked / "data" / "b.bin", 60)
        write(locked / "data" / "secret", 1).chmod(0)
        assert reasons(locked) == {"leave-out": "holds-unreadable"}


def test_long_lists_say_what_was_cut(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n"})
    for number in range(3):
        git(repo, "worktree", "add", "-q", str(tmp_path / f"w{number}"))
        write_sparse(tmp_path / f"w{number}" / "a.bin", 110 + number)
    for number, size in enumerate((130, 120)):
        write_sparse(repo / f"{number}.bin", size)

    items = preview(repo, "--top", "1").preview["large_items"]

    assert items["omitted"] == {"count": 2, "size": 250 * MB}
    (item,) = items["items"]
    assert item["path"] == "a.bin"
    (checkout,) = item["checkouts"]["items"]
    assert checkout["checkout"] == "worktrees/w2"
    assert item["checkouts"]["omitted"] == {"count": 2, "size": 221 * MB}


# Guarantees for every document.


@pytest.fixture
def varied(tmp_path: Path) -> Path:
    """A Project with something in most lists."""
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n*.db\n", "same": 1})
    for name in ("b", "a", "c"):
        git(repo, "worktree", "add", "-q", str(tmp_path / name))
        for number in range(3):
            write_sparse(tmp_path / name / "data" / f"{number}.bin", 40)
            write(tmp_path / name / f"{number}.db", b"SQLite format 3\0" * 32)
        write(tmp_path / name / "node_modules" / "x.js", 1)
        make_repo(tmp_path / name / "nested", {"file": 1})
        os.mkfifo(tmp_path / name / "pipe")
    write(repo / ".private-sync-rules", "never nothing\nnever same\n")
    return repo


def test_runs_on_an_unchanged_project_match(varied: Path, preview) -> None:
    first = preview(varied)

    assert preview(varied).out == first.out
    assert preview(varied.parent / "a").out == first.out


def test_modification_times_change_nothing_else(varied: Path, preview) -> None:
    before = preview(varied).out
    for path in varied.parent.glob("*/data/*"):
        set_time(path, "2001-02-03T04:05:06Z")

    after = preview(varied).out

    different = [
        (old, new)
        for old, new in zip(before.splitlines(), after.splitlines(), strict=True)
        if old != new
    ]
    assert different
    for old, new in different:
        assert "newest_modification_time" in old
        assert "2001-02-03T04:05:06Z" in new


def test_modification_time_out_of_range(tmp_path: Path, preview) -> None:
    path = write_sparse(tmp_path / "plain" / "a.bin", 110)
    os.utime(path, (-5_000_000_000, -5_000_000_000))

    (item,) = preview(path.parent).preview["large_items"]["items"]

    # A file system may not store it, but it must not stop the preview.
    assert item["content"]["files"] == 1


def test_file_contents_do_not_appear(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.env\n", "code": "xyzzy1"})
    write(repo / "code", "xyzzy2")
    write(repo / "a.env", "TOKEN=xyzzy3")
    (repo / "link").symlink_to("xyzzy4")

    assert "xyzzy" not in preview(repo).out


def test_credentials_in_git_config_do_not_appear(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"file": 1})
    git(
        repo,
        "remote",
        "add",
        "origin",
        "https://me:hunter2@example.com/a.git?k=hunter3",
    )
    git(repo, "remote", "add", "backup", "ssh://git@example.com/b.git")
    git(repo, "config", "url.https://hunter4@example.com/.insteadOf", "short:")
    git(repo, "remote", "add", "short", "short:c.git")

    result = preview(repo)

    assert result.preview["remotes"] == [
        {"name": "backup", "url": "ssh://git@example.com/b.git"},
        {"name": "origin", "url": "https://example.com/a.git"},
        {"name": "short", "url": "short:c.git"},
    ]
    assert "hunter" not in result.out

    # git quotes a bad value in its message.
    value = "https://me:hunter2 and hunter3@example.com/a?token=hunter4"
    git(repo, "config", "core.bigFileThreshold", value)
    failed = preview(repo)
    assert failed.code == 1
    assert "git-failed" in codes(failed.preview["problems"])
    assert "example.com/a" in failed.out
    assert "hunter" not in failed.out


# File names that aren't UTF-8.


def bytes_of(path: str) -> bytes:
    """What the schema says that a path stands for."""
    if not path.startswith('"'):
        return path.encode()
    assert path.endswith('"') and path.isascii()
    result = bytearray()
    rest = path[1:-1]
    while rest:
        if rest[0] != "\\":
            result.append(ord(rest[0]))
            rest = rest[1:]
        elif rest[1].isdigit():
            result.append(int(rest[1:4], 8))
            rest = rest[4:]
        else:
            result += {"n": b"\n", "t": b"\t", '"': b'"', "\\": b"\\"}[rest[1]]
            rest = rest[2:]
    return bytes(result)


def pattern_of(name: bytes) -> bytes:
    """The pattern that the schema says to write for a path without one."""
    pattern = b"/"
    for index, byte in enumerate(name):
        is_last_space = byte == 32 and not name[index:].strip(b" ")
        if not 32 <= byte < 127 or is_last_space:
            pattern += b"?"
        else:
            pattern += (b"\\" if byte in b"\\*?[" else b"") + bytes([byte])
    return pattern


def test_names_can_be_turned_back_and_used_in_rules(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "plain"
    names = {
        b"caf\xe9.bin",
        "café.bin".encode(),
        b'"caf\\351.bin"',
        b"a\nb*[c]\\\xff.bin",
        "\ufffd.bin".encode(),
        b"d\xe9/e.bin",
        b"plain.bin",
        b"end \xe9 ",
    }
    for name in names:
        write_sparse(project / os.fsdecode(name), 110)

    items = preview(project).preview["large_items"]["items"]

    paths = [item["path"] for item in items]
    assert "café.bin" in paths
    assert r'"caf\351.bin"' in paths
    assert {bytes_of(path) for path in paths} == names
    assert len(set(paths)) == len(names)
    for item in items:
        name = bytes_of(item["path"])
        pattern = item["pattern"]
        printable = name in (b'"caf\\351.bin"', b"plain.bin") or b"\xc3" in name
        assert (pattern is None) == (not printable and b"\xef" not in name)
        line = pattern.encode() if pattern else pattern_of(name)
        give_input(monkeypatch, b"extras " + line + b"\n")
        tried = preview(project, "--rules", "-").preview
        assert tried["layers"][-1]["files"] == 1, line
        assert tried["warnings"] == []


def test_rules_and_worktrees_with_names_that_are_not_utf8(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo\udce9", {".gitignore": "*.bin\n"})
    linked = tmp_path / "linked\udce9"
    git(repo, "worktree", "add", "-q", "-b", "other", str(linked))
    write(linked / ".gitignore", b"/caf\xe9.b*\n")
    write_sparse(linked / "caf\udce9.b\udce9", 110)
    give_input(monkeypatch, b"extras caf\xe9*\n")

    data = preview(repo, "--rules", "-").preview

    assert bytes_of(data["project"]["path"]) == os.fsencode(repo)
    assert bytes_of(data["checkouts"][1]["path"]) == os.fsencode(linked)
    assert data["rules"]["rules"][0]["pattern"] == r'"caf\351*"'
    (item,) = data["large_items"]["items"]
    assert item["gitignore_rules"]["items"][0]["rule"]["pattern"] == r'"/caf\351.b*"'
    assert item["content"]["extensions"]["items"][0]["extension"] == r'".b\351"'
