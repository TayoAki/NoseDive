"""Kill switch: Esc twice within 1 s stops everything. Pure logic + flag.

The flag is polled by code that is about to post an event. Listeners are for
everything that should happen the moment it trips, without waiting for the
next poll: releasing held keys, abandoning a model call that is still running.
"""
from __future__ import annotations

import threading
from typing import Callable


class KillSwitch:
    def __init__(self, window_s: float = 1.0):
        self.window_s = window_s
        self._last_esc: float | None = None
        self._stopped = threading.Event()
        self._listeners: list[Callable[[], None]] = []
        self.reason: str | None = None

    def on_escape(self, t: float) -> bool:
        """Feed an Esc key-down at time t (seconds). True if this triggers the stop."""
        if self._last_esc is not None and 0 <= t - self._last_esc <= self.window_s:
            self.trigger("Esc pressed twice")
            self._last_esc = None
            return True
        self._last_esc = t
        return False

    def subscribe(self, listener: Callable[[], None]) -> None:
        """Call `listener` once when the switch trips, on the thread that tripped it
        (the input tap's thread for Esc). Called at once if it already has."""
        self._listeners.append(listener)
        if self.stopped:
            listener()

    def unsubscribe(self, listener: Callable[[], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def trigger(self, reason: str) -> None:
        if not self._stopped.is_set():
            self.reason = reason
            self._stopped.set()
            for listener in list(self._listeners):
                try:
                    listener()
                except Exception:
                    pass  # one listener failing must not keep the others from running

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()
