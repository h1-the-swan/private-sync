import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from project_helpers import git, make_repo, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
EMPTY = ("0", "0 B")
CACHE_TAG = "Signature: 8a477f597d28d172789f06886806bc55\n# a cache\n"


# Files land in the Layers their git state gives.


def test_each_kind_of_file_is_counted_in_its_layer(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo",
        {".gitignore": "secret.*\ndata/\n", "same.txt": 100, "edited.txt": 5},
    )
    write(repo / "edited.txt", 20)
    write(repo / "notes" / "new.md", 30)
    write(repo / "secret.env", 40)
    write(repo / "data" / "deep" / "table.bin", b"\0" * 16 * KB)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("2", "50 B")
    assert result.layer("small-private") == ("1", "40 B")
    assert result.layer("everything-else") == ("1", "16.0 KB")
    assert result.layer("extras") == EMPTY
    assert "2 tracked and unchanged files" in result.out


def test_running_totals_add_up(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "small.txt", 24)
    write(project / "large.bin", b"\0" * 1000 * KB)

    rows = preview(project).rows

    assert rows["unsaved"][2] == "0 B"
    assert rows["small-private"][2] == "24 B"
    assert rows["everything-else"][2] == "1000.0 KB"
    assert rows["extras"][2] == "1000.0 KB"


def test_staged_and_conflicted_files_are_unsaved(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"both.txt": "base\n"})
    git(repo, "switch", "-q", "-c", "other")
    write(repo / "both.txt", "theirs\n")
    git(repo, "commit", "-q", "-am", "theirs")
    git(repo, "switch", "-q", "main")
    write(repo / "both.txt", "ours\n")
    git(repo, "commit", "-q", "-am", "ours")
    subprocess.run(["git", "-C", repo, "merge", "other"], capture_output=True)
    write(repo / "staged.txt", 7)
    git(repo, "add", "staged.txt")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved")[0] == "2"


def test_deleted_files_are_not_counted(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"kept.txt": 1, "gone.txt": 2, "rm.txt": 3})
    (repo / "gone.txt").unlink()
    git(repo, "rm", "-q", "rm.txt")

    result = preview(repo)

    assert result.layer("unsaved") == EMPTY
    assert "1 tracked and unchanged file" in result.out


def test_file_removed_only_from_the_index_is_unsaved(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"kept.txt": 1, "untracked-again.txt": 9})
    git(repo, "rm", "-q", "--cached", "untracked-again.txt")

    assert preview(repo).layer("unsaved") == ("1", "9 B")


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_edits_hidden_by_an_index_flag_are_unsaved(
    flag: str, tmp_path: Path, preview
) -> None:
    names = ["edited.txt", "same.txt", "gone.txt", 'odd\n"name\\.txt']
    repo = make_repo(tmp_path / "repo", dict.fromkeys(names, "original"))
    (repo / "link").symlink_to("same.txt")
    (repo / "same-link").symlink_to("same.txt")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "links")
    git(repo, "update-index", flag, *names, "link", "same-link")
    write(repo / "edited.txt", 20)
    write(repo / 'odd\n"name\\.txt', 30)
    (repo / "gone.txt").unlink()
    (repo / "link").unlink()
    (repo / "link").symlink_to("edited.txt")

    result = preview(repo)

    assert result.layer("unsaved") == ("3", "60 B")  # 10 B is the link's own target.
    assert "2 tracked and unchanged files" in result.out


def test_hidden_edit_is_compared_the_way_git_compares_it(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitattributes": "*.txt text eol=crlf\n", "a.txt": "x\r\n"}
    )
    git(repo, "update-index", "--skip-worktree", "a.txt")

    assert preview(repo).layer("unsaved") == EMPTY


def test_repository_without_commits(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {})
    write(repo / "a.txt", 10)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "10 B")


# Built-in ignores.


def test_unsaved_work_in_an_ignored_directory_is_kept(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo",
        {".gitignore": "build/\n", "build/tool.py": 5, "build/sub/same.py": 5},
    )
    write(repo / "build" / "tool.py", 20)
    write(repo / "build" / "output.o", 1000)
    write(repo / "build" / "cache" / "more.o", 1000)
    write(repo / "dist" / "untracked.txt", 30)

    result = preview(repo)

    assert result.layer("unsaved") == ("2", "50 B")
    assert result.layer("small-private") == EMPTY
    ignored = result.section("Ignored")
    assert "build/output.o" in ignored
    assert "build/cache/" in ignored


def test_virtualenv_names_need_a_pyvenv_cfg(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    for name in ("env", "venv", ".venv-old"):
        write(project / "real" / name / "pyvenv.cfg", 100)
        write(project / "real" / name / "lib.py", 100)
        write(project / "other" / name / "settings.ini", 10)

    result = preview(project)

    assert result.layer("small-private") == ("3", "30 B")
    assert "real/env/" in result.section("Ignored")


def test_target_is_ignored_only_beside_a_build_file(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    for module, build_file in (("app", "pom.xml"), ("tools/cli", "Cargo.toml")):
        write(project / module / build_file, 1)
        write(project / module / "target" / "deep" / "out.bin", 100)
    # Neither a build file further up nor one inside counts, and nor does a directory.
    write(project / "app" / "src" / "target" / "Main.java", 10)
    write(project / "inside" / "target" / "pom.xml", 10)
    write(project / "directory" / "pom.xml" / "a.txt", 10)
    write(project / "directory" / "target" / "a.txt", 10)
    write(project / "file" / "pom.xml", 1)
    write(project / "file" / "target", 10)
    write(project / "link" / "pom.xml", 1)
    (project / "link" / "target").symlink_to("12345")

    result = preview(project)

    assert result.layer("small-private") == ("10", "59 B")
    ignored = result.section("Ignored").splitlines()
    assert ignored == ["  app/target/", "  tools/cli/target/"]


def test_target_hides_only_what_git_ignores(tmp_path: Path, preview) -> None:
    module = {"pom.xml": 1, "target/same.txt": 5, "target/edited.txt": 5}
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.o\n", **module})
    write(repo / "target" / "edited.txt", 20)
    write(repo / "target" / "new.txt", 30)
    write(repo / "target" / "out.o", 1000)

    result = preview(repo)

    assert result.layer("unsaved") == ("2", "50 B")
    assert result.layer("small-private") == EMPTY
    assert result.section("Ignored") == "  target/out.o\n"


def test_target_that_is_a_project_or_nested_repository(tmp_path: Path, preview) -> None:
    write(tmp_path / "pom.xml", 1)
    project = make_repo(tmp_path / "target", {".gitignore": "target/\n", "pom.xml": 1})
    nested = make_repo(project / "target", {"a.txt": 1})
    write(nested / "new.txt", 30)

    result = preview(project)

    assert result.layer("unsaved") == ("1", "30 B")
    assert result.section("Ignored") == ""


@pytest.mark.parametrize(
    ("tag", "layer"),
    [(CACHE_TAG, EMPTY), ("not a cache tag", ("2", "25 B"))],
)
def test_only_a_valid_cache_tag_makes_a_directory_ignored(
    tag: str, layer: tuple[str, str], tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write(project / "results" / "CACHEDIR.TAG", tag)
    write(project / "results" / "data.txt", 10)

    assert preview(project).layer("small-private") == layer


def test_editor_settings_are_not_ignored(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / ".vscode" / "settings.json", 10)
    write(project / ".idea" / "workspace.xml", 10)
    write(project / ".cache" / "blob", 10)
    write(project / "module.pyc", 10)

    result = preview(project)

    assert result.layer("small-private") == ("2", "20 B")
    assert ".cache/" in result.section("Ignored")
    assert "module.pyc" in result.section("Ignored")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_ignored_directories_are_not_searched(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "node_modules/\n"})
    closed = write(repo / "node_modules" / "pkg" / "a.js", 10).parent
    closed.chmod(0)
    try:
        assert preview(repo).code == 0
    finally:
        closed.chmod(0o755)


# Plain directories.


def test_plain_directory_is_split_by_size(tmp_path: Path, preview) -> None:
    # The parent repository doesn't matter.
    project = make_repo(tmp_path / "parent", {}) / "plain"
    write(project / "note.txt", 10)
    write(project / "text-15.txt", 16 * KB)
    write(project / "binary", b"\0" * 16 * KB)

    result = preview(project)

    assert result.code == 0
    assert result.layer("unsaved") == EMPTY
    assert result.layer("history") == ("-", "-")
    assert result.layer("small-private")[0] == "2"
    assert result.layer("everything-else") == ("1", "16.0 KB")


def test_only_the_first_bytes_decide_what_is_text(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "late-nul", b"x" * 8000 + b"\0" * 16 * KB)
    write(project / "early-nul", b"x" * 7999 + b"\0" + b"x" * 16 * KB)

    result = preview(project)

    assert result.layer("small-private")[0] == "1"
    assert result.layer("everything-else")[0] == "1"


# Symlinks and special files.


def test_symlinks_are_never_followed(tmp_path: Path, preview) -> None:
    outside = write(tmp_path / "outside" / "big.bin", b"\0" * 100 * KB).parent
    project = tmp_path / "plain"
    write(project / "a.txt", 10)
    (project / "dir").symlink_to(outside, target_is_directory=True)
    (project / "file").symlink_to(outside / "big.bin")
    (project / "broken").symlink_to("nowhere")
    (project / "loop").symlink_to(".")

    result = preview(project)

    assert result.code == 0
    assert result.layer("small-private")[0] == "5"
    assert result.layer("everything-else") == EMPTY


def test_special_files_are_reported(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    os.mkfifo(repo / "queue")
    monkeypatch.chdir(repo)  # Socket paths have a short maximum length.
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("control")
        result = preview(repo)

    assert result.code == 0
    assert "queue" in result.section("Notes")
    assert "control" in result.section("Notes")
    assert result.layer("unsaved") == EMPTY


# File names.


def test_unusual_file_names_are_counted_and_printed_safely(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"same.txt": 1})
    names = [b"latin-\xe9", b"new\nline", b'quo"te', b" space ", b"\x1b[31mred"]
    for name in names:
        write(repo / os.fsdecode(name), 10)
        os.mkfifo(os.fsencode(repo) + b"/fifo-" + name)

    result = preview(repo)

    assert result.layer("unsaved") == ("5", "50 B")
    notes = result.section("Notes")
    assert r"latin-\351" in notes
    assert r"new\nline" in notes
    assert "\x1b" not in result.out
    result.out.encode()


def test_output_that_cannot_hold_a_name_does_not_crash(tmp_path: Path) -> None:
    project = tmp_path / "pr\u00f6jekt"
    project.mkdir()
    write(project / "a.txt", "a")
    os.mkfifo(project / "caf\u00e9")

    proc = subprocess.run(
        [sys.executable, "-m", "private_sync", "preview", str(project)],
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )

    assert proc.returncode == 0
    assert rb"caf\xe9" in proc.stdout


# Nested repositories.


# History.


def test_history_is_an_estimate_of_all_refs_and_stashes(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    before = preview(repo)
    git(repo, "switch", "-q", "-c", "side")
    write(repo / "branch.bin", os.urandom(40 * KB))
    git(repo, "add", "branch.bin")
    git(repo, "commit", "-q", "-m", "side")
    git(repo, "switch", "-q", "main")
    for _ in range(2):
        write(repo / "a.txt", os.urandom(30 * KB))
        git(repo, "stash", "-q")
    write(repo / "staged.bin", os.urandom(20 * KB))
    git(repo, "add", "staged.bin")

    after = preview(repo)

    assert re.fullmatch(r"~\d+ B", before.layer("history")[1])
    size = re.fullmatch(r"~([\d.]+) KB", after.layer("history")[1])
    assert size and 120 <= float(size.group(1)) < 125
    assert after.rows["history"][2].startswith("~")
    assert "estimate" in after.out


def test_shallow_clone_counts_the_files_with_its_objects(
    tmp_path: Path, preview
) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": os.urandom(300 * KB)})
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth=1", source.as_uri(), str(clone))
    write(clone / ".git" / "unrelated", 300 * KB)  # A backup doesn't copy it.

    result = preview(clone)

    assert result.code == 0
    assert 300 <= float(result.layer("history")[1].strip("~ KB")) < 310


def test_partial_clone_is_previewed_without_fetching(tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": "1\n2\n3\n" * 50})
    git(source, "config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    git(
        tmp_path,
        *("clone", "-q", "--no-checkout", "--filter=blob:none"),
        *(source.as_uri(), str(clone)),
    )
    # A staged deletion and addition, which rename detection would fetch to compare.
    write(clone / "b.txt", "1\n2\n3\n" * 49)
    git(clone, "add", "b.txt")
    before = tree_state(clone)

    result = preview(clone)

    assert result.code == 0
    assert result.layer("unsaved")[0] == "1"
    assert tree_state(clone) == before


# Problems.


def test_git_failure_is_a_problem_and_files_are_split_by_size(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10, "build/b.txt": 10})
    write(repo / "large.bin", b"\0" * 16 * KB)
    write(repo / ".git" / "config", "not a config")

    result = preview(repo)

    assert result.code == 1
    assert result.section("Problems").count("git failed") == 1
    assert result.layer("unsaved") == EMPTY
    assert result.layer("small-private") == ("1", "10 B")
    assert result.layer("everything-else") == ("1", "16.0 KB")
    assert result.layer("history")[1].startswith("~")


def test_invalid_git_directory_does_not_use_a_parent_repository(
    tmp_path: Path, preview
) -> None:
    parent = make_repo(tmp_path / "parent", {"child/a.txt": 10})
    (parent / "child" / ".git").mkdir()

    result = preview(parent / "child")

    assert result.code == 1
    assert "git failed" in result.section("Problems")
    assert result.layer("small-private") == ("1", "10 B")


def test_damaged_history_is_a_problem(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    write(repo / "new.txt", 10)
    write(repo / ".git" / "refs" / "heads" / "broken", "1" * 40 + "\n")

    result = preview(repo)

    assert result.code == 1
    assert "git failed" in result.section("Problems")
    # git can't tell which files are unsaved, so they are split by size.
    assert result.layer("unsaved") == ("0", "0 B")
    assert result.layer("small-private") == ("2", "20 B")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_files_and_directories_are_problems(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "ok.txt", 10)
    write(project / "closed.txt", 20 * KB).chmod(0)
    closed = write(project / "closed" / "a.txt", 10).parent
    closed.chmod(0)
    try:
        result = preview(project)
    finally:
        closed.chmod(0o755)

    assert result.code == 1
    assert "closed.txt" in result.section("Problems")
    assert "closed/" in result.section("Problems")
    assert result.layer("small-private") == ("1", "10 B")


@pytest.mark.parametrize("name", ["missing", "file.txt"])
def test_path_that_is_not_a_directory_is_an_error(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path / "file.txt", 1)

    assert main(["preview", str(tmp_path / name)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert name in captured.err


# The source is left alone, and only content and git state matter.


def test_source_is_unchanged_and_git_helpers_do_not_run(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitignore": "*.log\n", "a.txt": 10, "hidden.txt": 10}
    )
    git(repo, "update-index", "--assume-unchanged", "hidden.txt")
    write(repo / "hidden.txt", 11)
    write(repo / "run.log", 20 * KB)
    write(repo / "new.txt", 10)
    monitor = write(
        repo / ".git" / "monitor", '#!/bin/sh\ntouch "$(dirname "$0")/monitor-ran"\n'
    )
    monitor.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(monitor))
    git(repo, "config", "core.untrackedCache", "true")
    # A changed modification time is what makes a plain `git status` write the index.
    os.utime(repo / "a.txt", (1, 1))
    before = tree_state(repo)

    result = preview(repo)

    assert result.layer("unsaved") == ("2", "21 B")
    assert tree_state(repo) == before


def test_modification_times_do_not_matter(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitignore": "*.log\n", "same.txt": 10, "edited.txt": 10}
    )
    write(repo / "edited.txt", 20)
    write(repo / "run.log", 20 * KB)
    write(repo / "new.txt", 10)
    before = preview(repo)

    for dirpath, _dirnames, filenames in os.walk(repo):
        if ".git" not in Path(dirpath).parts:
            for name in filenames:
                os.utime(Path(dirpath) / name, (1, 1))

    assert preview(repo).out == before.out


def test_same_size_edit_with_its_old_modification_time_is_found(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": "one"})
    git(repo, "config", "core.trustctime", "false")
    git(repo, "config", "core.checkStat", "minimal")
    os.utime(repo / "a.txt", (1, 1))
    git(repo, "update-index", "--refresh")
    time.sleep(1.1)  # git compares whole seconds.
    write(repo / "a.txt", "two")
    os.utime(repo / "a.txt", (1, 1))

    assert preview(repo).layer("unsaved") == ("1", "3 B")


def test_preview_from_a_git_hook_reads_the_right_repository(
    tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    other = make_repo(tmp_path / "other", {})
    write(repo / "new.txt", 10)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))

    assert preview(repo).layer("unsaved") == ("1", "10 B")
