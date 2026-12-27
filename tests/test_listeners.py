# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf.core.listeners.Listeners`: the list every module-level callback list of the core is.

Each test names the mutation it catches.
"""
import importlib
import threading

import pytest

from vaf.core.listeners import Listeners


def test_a_listener_is_added_once_and_removed():
    """MUTATION: append without the membership check - red."""
    heard = []
    listeners = Listeners()
    listeners.add(heard.append)
    listeners.add(heard.append)          # a bound method is a new object each time, and equal
    listeners.tell("one")
    assert heard == ["one"] and len(list(listeners)) == 1 and heard.append in listeners
    listeners.remove(heard.append)
    listeners.remove(heard.append)       # an absent one is ignored
    listeners.tell("two")
    assert heard == ["one"] and list(listeners) == []


def test_one_that_raises_does_not_stop_the_next():
    """MUTATION: let the exception out - red."""
    heard, failed = [], []

    def broken(*_args, **_kwargs):
        raise ValueError("broken")

    for listeners in (Listeners(), Listeners(on_error=lambda fn, exc: failed.append((fn, exc)))):
        listeners.add(broken)
        listeners.add(lambda *args, **kwargs: heard.append((args, kwargs)))
        listeners.tell(1, two=2)
    assert heard == [((1,), {"two": 2})] * 2
    ((fn, exc),) = failed
    assert fn is broken and isinstance(exc, ValueError)


def test_an_interrupt_is_not_swallowed():
    """KeyboardInterrupt and the like end the round. MUTATION: catch BaseException - red."""
    def interrupted():
        raise KeyboardInterrupt

    listeners = Listeners()
    listeners.add(interrupted)
    with pytest.raises(KeyboardInterrupt):
        listeners.tell()


def test_a_change_during_a_round_counts_from_the_next_one():
    """MUTATION: iterate a live list - red."""
    heard = []
    listeners = Listeners()

    def late():
        heard.append("late")

    def second():
        heard.append("second")

    def first():
        heard.append("first")
        listeners.remove(first)
        listeners.remove(second)
        listeners.add(late)

    listeners.add(first)
    listeners.add(second)
    listeners.tell()
    assert heard == ["first", "second"]
    listeners.tell()
    assert heard == ["first", "second", "late"]


def test_two_threads_adding_the_same_listener_add_it_once():
    """The second thread arrives while the first is still comparing. MUTATION: check the
    membership outside the lock - red (twice in the list)."""
    comparing, second_done = threading.Event(), threading.Event()

    class _Slow:
        def __call__(self):
            pass

        def __eq__(self, other):
            if other is not self and not comparing.is_set():
                comparing.set()
                second_done.wait(0.3)       # under the lock the second cannot be done
            return self is other

        __hash__ = object.__hash__

    def same():
        pass

    listeners = Listeners()
    listeners.add(_Slow())
    first = threading.Thread(target=listeners.add, args=(same,), daemon=True)
    first.start()
    assert comparing.wait(10)
    second = threading.Thread(target=lambda: (listeners.add(same), second_done.set()), daemon=True)
    second.start()
    first.join(10)
    second.join(10)
    assert list(listeners).count(same) == 1


def test_adding_while_another_thread_tells_loses_nothing():
    listeners, errors, start = Listeners(), [], threading.Barrier(3)

    def add(worker):
        start.wait(10)
        for n in range(500):
            listeners.add(lambda *_args, _id=(worker, n): None)

    def tell():
        start.wait(10)
        try:
            for _ in range(50):
                listeners.tell()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(w,), daemon=True) for w in range(2)]
    threads.append(threading.Thread(target=tell, daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(t.is_alive() for t in threads) and errors == []
    assert len(list(listeners)) == 1000


@pytest.mark.parametrize("module, name", [
    ("vaf.core.confirmation_store", "_listeners"),
    ("vaf.core.revocation", "_listeners"),
    ("vaf.core.forget_secrets", "_listeners"),
    ("vaf.core.app_link.devices", "_removed_listeners"),
    ("vaf.core.app_link.bridge", "_offline_hooks"),
    ("vaf.core.app_link.bridge", "_online_hooks"),
    ("vaf.mail.supervisor", "_new_mail_observers"),
])
def test_the_modules_keep_no_list_of_their_own(module, name):
    """MUTATION: put a plain list back - red."""
    assert isinstance(getattr(importlib.import_module(module), name), Listeners)


def test_the_two_logging_lists_still_say_which_listener_failed(caplog, monkeypatch):
    """MUTATION: drop `on_error` from either module - red."""
    import vaf.core.forget_secrets as forget
    import vaf.mail.supervisor as supervisor

    def broken(*_args, **_kwargs):
        raise ValueError("no room")

    for module, name in ((forget, "_listeners"), (supervisor, "_new_mail_observers")):
        fresh = Listeners(on_error=getattr(module, name)._on_error)
        monkeypatch.setattr(module, name, fresh)
        fresh.add(broken)
    with caplog.at_level("WARNING"):
        forget.transcript_scrubbed("s-1")
        supervisor._new_mail_observers.tell("scope", "a@x", {"new": 1})
    assert "forget listener broken failed: no room" in caplog.messages
    assert "new-mail observer failed: no room" in caplog.messages
