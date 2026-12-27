"""Stop cleanly when a scheduler or a closed terminal ends the run."""

from __future__ import annotations

import gc
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager

# What Python does by default with each signal that stops a run.
_SIGNALS = {
    signal.SIGTERM: signal.SIG_DFL,
    signal.SIGHUP: signal.SIG_DFL,
    signal.SIGINT: signal.default_int_handler,
}


class Stopped(BaseException):
    """A signal asked the run to stop. Like KeyboardInterrupt, it isn't an Exception."""


class StopSignals:
    """`received` is the name of the first signal, once there was one."""

    def __init__(self) -> None:
        self.received: str | None = None
        self._is_postponed = False

    def postpone(self) -> None:
        """From now on only take note of a signal, because the work is nearly done."""
        self._is_postponed = True

    def handle(self, number: int, frame: object) -> None:
        if number == signal.SIGINT and not self._is_postponed:
            raise KeyboardInterrupt
        # Others tend to follow the first, and would interrupt the cleaning up.
        if self.received is None:
            self.received = signal.Signals(number).name
            if not self._is_postponed:
                raise Stopped(f"stopped by {self.received}")


@contextmanager
def stop_signals() -> Iterator[StopSignals]:
    """Raise Stopped in the main thread for a signal that would end the process.

    Ctrl-C still raises KeyboardInterrupt, until signals are postponed.
    A signal that is ignored, as `nohup` does, stays ignored.
    """
    signals = StopSignals()
    # Python ignores an exception that a handler raises while it finalizes an object. It
    # often does that when a signal arrives, so begin without garbage from earlier work.
    gc.collect()
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for number, default in _SIGNALS.items():
            if signal.getsignal(number) == default:
                previous[number] = signal.signal(number, signals.handle)
    try:
        yield signals
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
