# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A list of callbacks that several threads add to, remove from and call.

Lists that stay their own, because they do something else: ``agent_events`` (one of its two lives
on the agent object and is copied by the turn binding, and its send loop stamps each event),
``framework.Agent`` (replays its list onto a rebuilt engine and calls nobody),
``Config._observers`` (runs while the configuration is still loading, and prints), and
``StateRegistry`` and ``SyncSupervisor`` (one list per object, and they do not add once).
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Iterator, Optional


class Listeners:
    """Each callback at most once, by equality, so a bound method added twice is one. The tuple
    is replaced and never edited: a round tells the listeners of the moment it began, and a
    listener that adds or removes one while it is told changes only the next round.
    ``on_error(listener, exc)`` hears of a listener that raised; the others are told anyway."""

    def __init__(self, on_error: Optional[Callable[[Any, Exception], None]] = None):
        self._lock = threading.Lock()
        self._all: tuple = ()
        self._on_error = on_error

    def add(self, fn: Callable) -> None:
        with self._lock:
            if fn not in self._all:
                self._all += (fn,)

    def remove(self, fn: Callable) -> None:
        with self._lock:
            self._all = tuple(x for x in self._all if x != fn)

    def __iter__(self) -> Iterator[Callable]:
        return iter(self._all)

    def tell(self, *args: Any, **kwargs: Any) -> None:
        for fn in self:
            try:
                fn(*args, **kwargs)
            except Exception as exc:                              # noqa: BLE001
                if self._on_error is not None:
                    self._on_error(fn, exc)
