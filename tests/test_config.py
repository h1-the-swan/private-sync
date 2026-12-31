import shutil
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import stand_in_program, write

pytestmark = pytest.mark.skipif(shutil.which("age") is None, reason="age not installed")


@pytest.fixture
def project(home: Path) -> Path:
    write(home / "notes" / "a.md", "text")
    return home / "notes"


def x25519_key() -> str:
    key = subprocess.run(
        ["age-keygen", "-pq=false"], check=True, capture_output=True, text=True
    )
    return key.stderr.strip().rpartition(" ")[2]


def test_missing_config_says_what_to_write(project: Path, backups: Backups) -> None:
    backups.config.unlink()

    error = backups.fail(project)

    assert str(backups.config) in error
    assert "[targets.usb]" in error
    assert "private-sync keygen --output FILE" in error


def test_config_home_can_be_moved(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = tmp_path / "settings" / "private-sync" / "config.toml"
    moved.parent.mkdir(parents=True)
    shutil.move(backups.config, moved)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    assert backups.run(project).code == 0
    # A relative path has no effect.
    monkeypatch.setenv("XDG_CONFIG_HOME", "settings")
    assert "there is no config file" in backups.fail(project)


def test_target_under_the_home_directory(
    project: Path, home: Path, backups: Backups
) -> None:
    (home / "drive").mkdir()
    backups.configure('path = "~/drive"')

    assert backups.run(project).archive.is_relative_to(home / "drive")


def test_target_with_its_own_key(
    project: Path, tmp_path: Path, backups: Backups
) -> None:
    settings = f'path = "{backups.target}"\npublic_key = "{backups.public_key}"'
    other = tmp_path / "other.txt"
    subprocess.run(["age-keygen", "-pq", "-o", other], check=True, capture_output=True)
    general = other.read_text().split("public key: ")[1].split()[0]
    backups.configure(settings, public_key=general)

    # Unpacking uses the Target's own key.
    assert backups.run(project).unpack(tmp_path / "unpacked").files


def test_unknown_target_lists_the_known_ones(project: Path, backups: Backups) -> None:
    assert "It has: usb" in backups.fail(project, "--to", "cloud")


def test_missing_target_directory(project: Path, backups: Backups) -> None:
    backups.configure('path = "/no/such/drive"')

    error = backups.fail(project)

    assert "/no/such/drive" in error
    assert "check that the drive is mounted" in error


def test_missing_public_key(project: Path, backups: Backups) -> None:
    backups.configure(f'path = "{backups.target}"', public_key="")

    error = backups.fail(project)

    assert "no `public_key`" in error
    assert "private-sync keygen" in error


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[targets.usb]\npath = 3", ["targets.usb.path must be text in quotes"]),
        ('[targets.usb]\npath = "backups"', ["path must start with / or ~"]),
        ("[targets.usb]\n", ["targets.usb has no `path`"]),
        ('targets = "usb"', ["targets must be a table"]),
        ('[targets]\nusb = "/mnt"', ["targets.usb must be a table"]),
        (
            '[targets.usb]\npath = "/mnt"\nencrypt = "no"\nkept = 3\n[other]\na = 1',
            [
                "targets.usb.encrypt must be true or false",
                "unknown setting: targets.usb.kept",
                "unknown setting: other",
            ],
        ),
        *(
            (
                f'[targets.usb]\npath = "/a"\n[targets.b]\npath = "/b"\nkeep = {keep}',
                ["targets.b.keep must be a whole number from 1 up"],
            )
            for keep in ("0", "-1", "true", "false", "3.0", '"3"', "[3]", "inf")
        ),
        ("keep = 3", ["unknown setting: keep"]),
        ("[targets.usb\n", ["at line 1"]),
        ("public_key = 3", ["public_key must be text in quotes"]),
        (
            '[targets.usb]\npath = "/mnt"\nencrypt = false\npublic_key = "KEY"',
            ["has a `public_key`, but `encrypt` is false"],
        ),
    ],
)
def test_mistakes_in_the_config_are_named(
    text: str, expected: list[str], project: Path, backups: Backups
) -> None:
    write(backups.config, text.replace("KEY", backups.public_key))

    error = backups.fail(project)

    assert str(backups.config) in error
    for part in expected:
        assert part in error
    assert "age1pq1" not in error


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("x25519", "older X25519 key"),
        ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXAMPLE me@host", "SSH key"),
        ("ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQDEXAMPLE", "SSH key"),
        (
            "age1yubikey1qwt50d05nh5vutpdzmlg5wn80xq5negm4uj9ghv0snvdd3yysf5yw3rhl3t",
            "plugin",
        ),
        (
            "age1tagpq1qwt50d05nh5vutpdzmlg5wn80xq5negm4uj9ghv0snvdd3yysf5yw3rhl3t",
            "plugin",
        ),
        ("something", "isn't an `age` public key"),
        ("", "isn't an `age` public key"),
    ],
)
def test_other_kinds_of_key_are_refused(
    key: str, reason: str, project: Path, backups: Backups
) -> None:
    key = x25519_key() if key == "x25519" else key
    write(
        backups.config, f'public_key = "{key}"\n[targets.usb]\npath = "/no/such/drive"'
    )

    error = backups.fail(project)

    assert reason in error
    assert "Only post-quantum keys, which start with age1pq1" in error
    assert "private-sync keygen" in error
    assert not key or key not in error


def test_public_key_with_a_typing_error(project: Path, backups: Backups) -> None:
    key = backups.public_key
    target = f'path = "{backups.target}"'
    changed = key[:-1] + ("q" if key[-1] != "q" else "p")
    backups.configure(target, public_key=changed)
    error = backups.fail(project)
    assert "can't encrypt to the public key: " in error
    assert changed[:40] not in error

    backups.configure(target, public_key=key[:-10])
    assert "Check that it was copied whole" in backups.fail(project)


@pytest.mark.parametrize(
    "template", ['public_key = "{}"', "{}", '"{}" = 1', "# {}", 'public_key = "{}']
)
def test_private_key_in_the_config_is_refused_and_not_shown(
    template: str, project: Path, backups: Backups
) -> None:
    lines = backups.key_file.read_text().splitlines()
    [private_key] = [line for line in lines if line.startswith("AGE-SECRET-KEY-")]
    write(backups.config, template.format(private_key))

    error = backups.fail(project)

    assert "holds a private key. Remove it" in error
    assert private_key[20:40] not in error


@pytest.mark.parametrize(
    ("version", "works"),
    [
        ("v1.3.0", True),
        ("1.3.1-2ubuntu1", True),
        ("(devel)", True),
        ("v0.0.0-20251207105105-abcdef123456", True),
        ("v2.0", True),
        ("1.2.1", False),
        ("v1.1.1", False),
    ],
)
def test_version_of_age(
    version: str,
    works: bool,
    project: Path,
    tmp_path: Path,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program = f"""
        if "--version" in sys.argv:
            print({version!r})
        else:
            os.execv(REAL, sys.argv)
    """
    stand_in_program("age", program, tmp_path, monkeypatch)

    if works:
        assert backups.run(project).code == 0
    else:
        error = backups.fail(project)
        assert version.removeprefix("v") in error
        assert "1.3.0 or later" in error


def test_public_key_is_not_an_argument_of_a_program(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log"
    program = f"""
        with open({str(log)!r}, "a") as file:
            print(sys.argv, os.environ.get("AGE_PQC_REQUIRED"), file=file)
        os.execv(REAL, sys.argv)
    """
    stand_in_program("age", program, tmp_path, monkeypatch)

    assert backups.run(project).code == 0

    calls = [line for line in log.read_text().splitlines() if "--encrypt" in line]
    assert calls
    assert all(line.endswith(" YES") for line in calls)
    assert "age1" not in log.read_text()


def test_unlabelled_old_version_is_found_when_it_is_tried(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = """
        if "--version" in sys.argv:
            print("(unknown)")
        else:
            sys.exit("age: error: unknown recipient type: " + os.environ["PATH"])
    """
    stand_in_program("age", program, tmp_path, monkeypatch)

    assert "can't encrypt to the public key: unknown" in backups.fail(project)


def test_age_is_not_installed(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    error = backups.fail(project)

    assert "`age` isn't installed" in error
    assert "1.3.0 or later" in error


@pytest.mark.parametrize("name", ["", "a/b", ".."])
def test_unusable_machine_name(name: str, project: Path, backups: Backups) -> None:
    assert "invalid Machine name" in backups.fail(project, "--machine", name)


def test_home_directory_is_refused(home: Path, backups: Backups) -> None:
    assert "cannot back up the home directory" in backups.fail(home)
