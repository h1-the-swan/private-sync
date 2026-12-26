import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from project_helpers import stand_in_program, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("age") is None, reason="age not installed")


def test_creates_a_post_quantum_key_pair(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = tmp_path / "key.txt"

    assert main(["keygen", "--output", str(key)]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    public_key = subprocess.run(
        ["age-keygen", "-y", str(key)], capture_output=True, check=True, text=True
    ).stdout.strip()
    assert public_key.startswith("age1pq1")
    assert f"\n{public_key}\n" in captured.out
    assert f'\npublic_key = "{public_key}"\n' in captured.out
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert re.search(r"^AGE-SECRET-KEY-PQ-1", key.read_text(), re.MULTILINE)
    assert "AGE-SECRET-KEY" not in captured.out


def test_says_how_to_look_after_both_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["keygen", "--output", str(tmp_path / "key.txt")])

    out = " ".join(capsys.readouterr().out.split())
    assert "away from this computer" in out
    assert "Without it, no Archive can be opened" in out
    assert "Keep the public key private too" in out
    assert "replace an Archive with a fake one" in out


def test_file_is_private_whatever_the_umask_is(tmp_path: Path) -> None:
    key = tmp_path / "key.txt"
    before = os.umask(0)
    try:
        assert main(["keygen", "--output", str(key)]) == 0
    finally:
        os.umask(before)

    assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.parametrize("kind", ["file", "dangling symlink", "directory"])
def test_never_replaces_what_is_there(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = tmp_path / "key.txt"
    if kind == "file":
        write(key, "precious")
    elif kind == "directory":
        key.mkdir()
    else:
        key.symlink_to(tmp_path / "elsewhere")

    assert main(["keygen", "--output", str(key)]) == 2

    captured = capsys.readouterr()
    assert "already exists" in captured.err
    assert captured.out == ""
    assert not (tmp_path / "elsewhere").exists()
    if kind == "file":
        assert key.read_text() == "precious"


def test_missing_directory_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["keygen", "--output", str(tmp_path / "missing" / "key.txt")]) == 2
    assert "No such file or directory" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("1.1.1", "1.1.1"),
        ("v1.2.0-3ubuntu1", "1.2.0"),
        (None, "isn't installed"),
    ],
)
def test_unusable_tool_is_an_error(
    version: str | None,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if version is None:
        monkeypatch.setenv("PATH", str(tmp_path))
    else:
        stand_in_program("age-keygen", f"print('{version}')", tmp_path, monkeypatch)
    key = tmp_path / "key.txt"

    assert main(["keygen", "--output", str(key)]) == 2

    error = capsys.readouterr().err
    assert expected in error
    assert "1.3.0 or later" in error
    assert not key.exists()


def test_failure_leaves_no_file_and_shows_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    program = """
        if "--version" in sys.argv:
            print("(devel)")
        else:
            print("AGE-SECRET-KEY-PQ-1ABCDEF")
            sys.exit("failed with AGE-SECRET-KEY-PQ-1ABCDEF")
    """
    stand_in_program("age-keygen", program, tmp_path, monkeypatch)
    key = tmp_path / "key.txt"

    assert main(["keygen", "--output", str(key)]) == 2

    captured = capsys.readouterr()
    assert "failed with" in captured.err
    assert "ABCDEF" not in captured.err + captured.out
    assert not key.exists()
