"""Create key pairs, and encrypt and decrypt streams.

Only this module knows which tool does the encryption: the `age` program.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO

from private_sync.paths import display_path

# Added to the name of an encrypted file.
SUFFIX = ".age"

_MINIMUM_VERSION = (1, 3, 0)
REQUIREMENT = "`age` version 1.3.0 or later (https://age-encryption.org)"

_SIGNATURE = b"age-encryption.org/"
SIGNATURE_LENGTH = len(_SIGNATURE)

# Prints the decrypted content of ARCHIVE. For the restore instructions.
DECRYPT_COMMAND = "age --decrypt -i PRIVATE-KEY-FILE ARCHIVE"

_KEYGEN_HINT = "Create a key pair with `private-sync keygen --output FILE`"
_PQ_WARNING = "https://age-encryption.org/pq-warning"

_KEY_CHARACTERS = "[ac-hj-np-z02-9]"
_PUBLIC_KEY_PREFIX = "age1pq1"
_PUBLIC_KEY_LENGTH = 1959
_PUBLIC_KEY = re.compile(rf"{_PUBLIC_KEY_PREFIX}{_KEY_CHARACTERS}+")
_X25519_KEY = re.compile(rf"age1{_KEY_CHARACTERS}{{58}}")
_PRIVATE_KEY = re.compile(r"AGE-(PLUGIN-|SECRET-KEY-)[A-Z0-9-]*|PRIVATE KEY-----", re.I)
_ANY_KEY = re.compile(r"AGE-(PLUGIN-|SECRET-KEY-)[A-Z0-9+-]*|age1[a-z0-9+-]{8,}", re.I)

_CHUNK_SIZE = 64 * 1024
_TAG_SIZE = 16
# Less than any system's pipe holds, and room for many keys.
_MAX_KEY_FILE_SIZE = 16_000
_NONCE_SIZE = 16


class EncryptionError(Exception):
    """Something can't be encrypted or decrypted. The message never holds a key."""


def holds_private_key(text: str) -> bool:
    return _PRIVATE_KEY.search(text) is not None


def is_encrypted(first_bytes: bytes) -> bool:
    """Whether a file that starts like this was made by `encrypting`."""
    return first_bytes.startswith(_SIGNATURE)


def without_keys(text: str) -> str:
    """The text with every key in it replaced, public ones as well."""
    return _ANY_KEY.sub("[key]", text)


def check_public_key(text: str) -> None:
    """Raise EncryptionError unless this is a post-quantum public key.

    `age` finds typing errors, so `check_encryption` has to follow.
    """
    if holds_private_key(text):
        raise EncryptionError(
            "this is a private key, and a public key belongs here. Don't keep a "
            f"private key on this computer. {_KEYGEN_HINT}"
        )
    if _PUBLIC_KEY.fullmatch(text):
        if len(text) != _PUBLIC_KEY_LENGTH:
            raise EncryptionError(
                f"the public key has {len(text):,} characters in place of "
                f"{_PUBLIC_KEY_LENGTH:,}. Check that it was copied whole"
            )
        return
    if _X25519_KEY.fullmatch(text):
        reason = (
            "this is an older X25519 key. A future quantum computer may be able to "
            f"open files encrypted to it, also from copies taken today ({_PQ_WARNING})"
        )
    elif text.startswith(("ssh-", "ecdsa-", "sk-")):
        reason = (
            "this is an SSH key. A future quantum computer may be able to open files "
            f"encrypted to it, also from copies taken today ({_PQ_WARNING})"
        )
    elif text.startswith("age1"):
        reason = (
            "this kind of `age` key isn't supported. It may belong to a plugin, or be "
            "damaged"
        )
    else:
        reason = "this isn't an `age` public key"
    raise EncryptionError(
        f"{reason}. Only post-quantum keys, which start with {_PUBLIC_KEY_PREFIX}, are "
        f"accepted. {_KEYGEN_HINT}"
    )


def check_encryption(public_key: str) -> None:
    """Raise EncryptionError unless content can be encrypted to a key here and now."""
    check_public_key(public_key)
    process = _start_encrypting(public_key, subprocess.DEVNULL)
    _, errors = process.communicate(b"")
    if process.returncode != 0:
        raise EncryptionError(f"can't encrypt to the public key: {_reason(errors)}")


def create_key_file(path: Path) -> str:
    """Write a new private key to a new file, and return the public key.

    Raises EncryptionError, also if the file can't be kept private.
    """
    if os.path.lexists(path):
        raise EncryptionError(f"{path} already exists, and is never replaced")
    result = subprocess.run(
        [_find_program("age-keygen"), "-pq"], capture_output=True, check=False
    )
    if result.returncode != 0:
        raise EncryptionError(f"can't create a key pair: {_reason(result.stderr)}")
    found = re.search(rb"^# public key: (\S+)$", result.stdout, re.MULTILINE)
    if found is None or not holds_private_key(os.fsdecode(result.stdout)):
        raise EncryptionError("can't create a key pair: `age-keygen` printed no key")
    public_key = os.fsdecode(found.group(1))
    check_public_key(public_key)
    _write_private_file(path, result.stdout)
    return public_key


def _write_private_file(path: Path, content: bytes) -> None:
    try:
        # With O_EXCL this fails if anything is there, a dangling symlink included.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise EncryptionError(f"{path} already exists, and is never replaced") from exc
    except OSError as exc:
        raise EncryptionError(f"can't create {path}: {exc.strerror}") from exc
    try:
        with open(descriptor, "wb") as file:
            if stat.S_IMODE(os.fstat(descriptor).st_mode) & 0o077:
                raise EncryptionError(
                    f"{path} would be readable by others, because its file system "
                    "doesn't keep permissions. Create the key elsewhere, such as in "
                    "your home directory, and copy it from there"
                )
            file.write(content)
            file.flush()
            os.fsync(descriptor)
    except BaseException as exc:
        os.unlink(path)
        if isinstance(exc, OSError):
            raise EncryptionError(f"can't write {path}: {exc.strerror}") from exc
        raise


@contextmanager
def encrypting(output: BinaryIO, public_key: str) -> Iterator[BinaryIO]:
    """A stream whose content is written to `output`, an empty file, encrypted.

    `output` must be open for reading too, and is complete only once the context ended
    without an error. Raises EncryptionError.
    """
    check_public_key(public_key)
    process = _start_encrypting(public_key, output)
    assert process.stdin is not None
    stream = _CountingStream(process.stdin)
    try:
        yield stream
        process.stdin.close()
    except BrokenPipeError as exc:
        reason = _reason(_stop(process, seconds_to_finish=10))
        raise EncryptionError(f"encrypting failed: {reason}") from exc
    except BaseException:
        _stop(process)
        raise
    errors = _stop(process, seconds_to_finish=None)
    if process.returncode != 0:
        raise EncryptionError(f"encrypting failed: {_reason(errors)}")
    # `age` exits with 0 for any input, however little of it arrived.
    if os.fstat(output.fileno()).st_size != _encrypted_size(output, stream.count):
        raise EncryptionError(
            "encrypting failed: `age` reported success, but its output is incomplete"
        )


@contextmanager
def decrypting(source: BinaryIO, private_key_file: Path) -> Iterator[BinaryIO]:
    """A stream with the decrypted content of a file.

    What is read from it can be trusted only once the context ended without an error.
    Raises EncryptionError.
    """
    process = _start_with_key(
        ["--decrypt", "--identity"],
        _read_private_key(private_key_file),
        stdin=source,
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    try:
        yield process.stdout
        while process.stdout.read(_CHUNK_SIZE):
            pass
    except Exception as exc:
        # Damage in the file tends to show first as an error in what reads the stream.
        errors = _stop(process, seconds_to_finish=1)
        if process.returncode > 0:
            raise _decryption_error(errors, private_key_file) from exc
        raise
    except BaseException:
        _stop(process)
        raise
    errors = _stop(process, seconds_to_finish=None)
    if process.returncode != 0:
        raise _decryption_error(errors, private_key_file)


def _read_private_key(path: Path) -> bytes:
    where = display_path(str(path))
    try:
        # A pipe works too, such as one from a password manager.
        with open(path, "rb") as file:
            content = file.read(_MAX_KEY_FILE_SIZE + 1)
    except OSError as exc:
        reason = f"can't read the private key file {where}: {exc.strerror}"
        raise EncryptionError(reason) from exc
    text = content.decode(errors="replace")
    # `age` can protect a key file with a passphrase, and then asks for it.
    is_protected = is_encrypted(content) or "BEGIN AGE ENCRYPTED FILE" in text
    if len(content) <= _MAX_KEY_FILE_SIZE and (is_protected or holds_private_key(text)):
        return content
    if _PUBLIC_KEY.search(text):
        raise EncryptionError(
            f"{where} holds a public key. Only the private key opens an Archive"
        )
    raise EncryptionError(f"{where} isn't a file with a private key")


def _decryption_error(errors: bytes, private_key_file: Path) -> EncryptionError:
    if b"no identity matched" in errors:
        return EncryptionError(
            f"the private key in {display_path(str(private_key_file))} doesn't open "
            "this Archive, which was encrypted to another key"
        )
    return EncryptionError(
        f"the Archive is damaged or can't be decrypted: {_reason(errors)}"
    )


class _CountingStream:
    """Passes on what is written to it, and counts the bytes."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self.count = 0

    def write(self, content: bytes) -> int:
        self._stream.write(content)
        self.count += len(content)
        return len(content)

    def flush(self) -> None:
        self._stream.flush()


def _start_encrypting(public_key: str, output: BinaryIO | int) -> subprocess.Popen:
    return _start_with_key(
        ["--encrypt", "--recipients-file"],
        public_key.encode() + b"\n",
        stdin=subprocess.PIPE,
        stdout=output,
        # Without a PATH, a version that doesn't know this kind of key can't look for a
        # plugin that does.
        env={**os.environ, "AGE_PQC_REQUIRED": "YES", "PATH": ""},
    )


def _start_with_key(options: list[str], key: bytes, **settings) -> subprocess.Popen:
    """Start `age`. The last option is the one that takes a file with a key."""
    # Other users can see the arguments of a program, so the key goes through a pipe,
    # which holds much more than the length of a key.
    reader, writer = os.pipe()
    try:
        with open(writer, "wb") as file:
            file.write(key)
        return subprocess.Popen(
            [_find_program("age"), *options, f"/dev/fd/{reader}"],
            stderr=subprocess.PIPE,
            pass_fds=(reader,),
            **settings,
        )
    finally:
        os.close(reader)


def _stop(process: subprocess.Popen, seconds_to_finish: float | None = 0) -> bytes:
    """End a process, giving it time to finish by itself, and return its errors.

    None waits for as long as it takes, and 0 ends it at once.
    """
    if seconds_to_finish == 0:
        # Closing its input would wait until it has read what is still buffered.
        process.kill()
    if process.stdin is not None:
        with suppress(BrokenPipeError):
            process.stdin.close()
    try:
        process.wait(seconds_to_finish)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    if process.stdout is not None:
        process.stdout.close()
    assert process.stderr is not None
    with process.stderr:
        return process.stderr.read()


def _encrypted_size(output: BinaryIO, content_size: int) -> int | None:
    """The size a complete encrypted file has, from the header of `output`.

    The format is described in https://c2sp.org/age: a header that ends with a line
    starting with "---", a nonce, and chunks that each carry a tag.
    """
    output.seek(0)
    header = re.match(
        rb"age-encryption\.org/.*?\n--- [^\n]*\n", output.read(8192), re.S
    )
    if header is None:
        return None
    chunks = max(1, -(-content_size // _CHUNK_SIZE))
    return header.end() + _NONCE_SIZE + content_size + chunks * _TAG_SIZE


def _find_program(name: str) -> str:
    """The path of a program of `age` that is new enough. Raises EncryptionError."""
    path = shutil.which(name)
    if path is None:
        raise EncryptionError(f"`{name}` isn't installed. {REQUIREMENT} is needed")
    try:
        result = subprocess.run([path, "--version"], capture_output=True, check=False)
    except OSError as exc:
        raise EncryptionError(f"can't run {path}: {exc.strerror}") from exc
    # Distributions print "v1.3.0", "1.3.0-1ubuntu2" and the like. Some builds print
    # "(devel)" or a version of 0.0.0. Those are left to fail when they are used.
    found = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", os.fsdecode(result.stdout))
    if found is not None:
        version = tuple(int(part or 0) for part in found.groups())
        if (0, 0, 0) < version < _MINIMUM_VERSION:
            raise EncryptionError(
                f"{path} is version {'.'.join(map(str, version))}, which can't use "
                f"post-quantum keys. {REQUIREMENT} is needed"
            )
    return path


def _reason(errors: bytes) -> str:
    """What `age` printed about a failure, on one line and without keys."""
    lines = [
        line.removeprefix("age: ").removeprefix("age-keygen: ").removeprefix("error: ")
        for line in errors.decode(errors="replace").splitlines()
        if line.strip() and "report unexpected or unhelpful errors" not in line
    ]
    return without_keys("; ".join(lines)) or "`age` stopped and gave no reason"
