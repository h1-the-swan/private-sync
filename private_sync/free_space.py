"""Ask the file system of a Target how much space is free."""

from __future__ import annotations

import shutil
import threading
from contextlib import suppress
from pathlib import Path

# A drive that sleeps can take several seconds to answer.
_TIMEOUT = 10


def free_space(directory: Path, target: Path) -> int | None:
    """The bytes that this user can still write to a directory in a Target.

    The nearest directory above stands in for one that doesn't exist yet. None if the
    file system reports nothing usable, or doesn't answer in time.
    """
    answer: list[int] = []

    def ask() -> None:
        # Python would print whatever leaves the thread.
        with suppress(Exception):
            place = directory
            while not place.is_dir():
                if place == target:
                    return
                place = place.parent
            usage = shutil.disk_usage(place)
            # Some network and FUSE file systems report zeros or made-up numbers.
            if usage.total > 0 and 0 <= usage.free <= usage.total:
                answer.append(usage.free)

    # A Target that no longer responds can block the call for good, and no signal would
    # end it. The process doesn't wait for a daemon thread when it exits.
    thread = threading.Thread(target=ask, daemon=True)
    try:
        thread.start()
    except RuntimeError:  # The system allows no more threads.
        return None
    thread.join(_TIMEOUT)
    return answer[0] if answer else None
