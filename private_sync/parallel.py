"""Do the same for many repositories at once.

This saves time where git works on the content of each. Python runs only one thread at a
time, also while it starts git, so scanning files or asking git short questions takes as
long or longer this way.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

_THREADS = 4

_Item = TypeVar("_Item")
_Result = TypeVar("_Result")


def in_parallel(
    work: Callable[[_Item], _Result], items: Iterable[_Item]
) -> list[_Result]:
    """The results in the order of the items. After an exception, also a signal to
    stop, nothing new is begun."""
    items = list(items)
    if len(items) <= 1:
        return list(map(work, items))
    with ThreadPoolExecutor(min(_THREADS, len(items))) as pool:
        try:
            return list(pool.map(work, items))
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
