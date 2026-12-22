# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Process-wide signal for an in-progress local model download (a GGUF, or a vLLM model).

The tray (activity thread) and the uvicorn web worker (`headless_runner`) run in the SAME process on
different threads, so they otherwise race when the first prompt triggers a download: the worker would
start a server against a not-yet-downloaded file. This tiny thread-safe singleton lets any in-process
thread tell that a download is underway (and read its progress) instead of racing it.
``downloading`` wraps a download in that state and publishes its progress and its end on the
event port (``model_download_progress``, ``model_download_done``), where VAF's web interface
turns them into its download banner and an application's own UI hears them too.

Cross-PROCESS integrity (two VAF processes, e.g. tray + `vaf run`) is handled separately by a
``filelock`` around each actual download: ``models/.download.lock`` for a GGUF
(``vaf.core.backend.ensure_model_available``), ``bin/vllm/download.lock`` for a vLLM model
(``vaf.core.vllm_server.ensure_model``). The two locks are separate, so a GGUF and a vLLM model can
download at the same time; this object is only the in-process coordination/progress signal.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from typing import Callable, Optional


class DownloadCancelled(InterruptedError):
    """A download ended by ``MODEL_DOWNLOAD.request_cancel`` (the banner's Cancel)."""


def was_cancelled(exc: BaseException) -> bool:
    """True when ``exc`` is, or was raised from, a ``DownloadCancelled``. Decided from the
    failing download's own exception: a GGUF and a vLLM model download can run at once (each
    serializes on its own file lock), and a count shared by the process would let the cancel
    of one answer for a failure of the other. The cause chain is walked in case a download
    library re-raises it wrapped."""
    seen = 0
    while exc is not None and seen < 10:
        if isinstance(exc, DownloadCancelled):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


class _ModelDownloadState:
    """Thread-safe snapshot of the current model download. All access goes through the internal
    lock.

    ONE slot for every download running: two downloads can run at once (a GGUF and a vLLM model,
    each on its own file lock), and they share the slot, so the banner shows whichever wrote last.
    They share the cancel flag too: ``request_cancel`` ends every model download running at that
    moment, and the ``start`` of one download clears a request still pending for another. Each
    download then reads its own exception (``was_cancelled``), so a download that failed for
    another reason is never taken for a cancelled one. Named boundary, why there is no cancel
    token per download: the banner shows one slot and one Cancel, and an overlap needs a GGUF
    download a chat started while an admin's engine switch downloads the vLLM model; a measured
    overlap in practice is what would earn per-download tokens."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = False
        self._repo = ""
        self._filename = ""
        self._bytes_done = 0
        self._bytes_total = 0
        self._cancel = False

    def start(self, repo: str, filename: str) -> None:
        with self._lock:
            self._active = True
            self._repo = repo or ""
            self._filename = filename or ""
            self._bytes_done = 0
            self._bytes_total = 0
            self._cancel = False

    def update(self, bytes_done: int, bytes_total: int) -> None:
        with self._lock:
            self._bytes_done = int(bytes_done or 0)
            if bytes_total:
                self._bytes_total = int(bytes_total)

    def finish(self) -> None:
        with self._lock:
            self._active = False
            # A request belongs to the download it was made for; none outlives it.
            self._cancel = False

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def request_cancel(self) -> bool:
        """Ask the running download to end (its progress hook raises ``DownloadCancelled`` at
        the next tick). False, and nothing remembered, when none runs: a request must not end
        the next download. Whether a download was cancelled is decided from its own exception
        (``was_cancelled``), never from state another download shares."""
        with self._lock:
            if not self._active:
                return False
            self._cancel = True
            return True

    @property
    def cancel_requested(self) -> bool:
        with self._lock:
            return self._cancel

    def snapshot(self) -> dict:
        """A consistent copy for readers (the worker status push, load_model's wait loop, the WS layer)."""
        with self._lock:
            total = self._bytes_total
            done = self._bytes_done
            pct = round(done / total * 100, 1) if total else 0.0
            return {
                "active": self._active,
                "repo": self._repo,
                "filename": self._filename,
                "bytes_done": done,
                "bytes_total": total,
                "pct": pct,
            }


# The single shared instance.
MODEL_DOWNLOAD = _ModelDownloadState()


def start_download_progress(poll_seconds: float = 0.5,
                            stop_timeout: float = 2.0) -> Callable[[], Optional[threading.Thread]]:
    """Publish the current download's progress every ``poll_seconds`` as a
    ``model_download_progress`` event (``repo_id``, ``progress_pct``, ``bytes_done``,
    ``bytes_total``, ``speed_str``) while :data:`MODEL_DOWNLOAD` is active, from a daemon
    thread, because the download itself blocks its own thread (hf_hub_download). Machine
    level: no chat and no account in the stamp, and the thread starts bare, so only the
    process's listeners hear it. Returns ``stop()``, which sets the loop's event AND waits for the
    thread to end, at most ``stop_timeout`` seconds: setting the event alone left the thread
    alive for a moment (inside a publish, or before its next check), so a caller that stops it
    could not rely on it being gone. ``stop()`` returns None once the thread has ended, else
    the thread itself, still inside a publish (a listener that holds its event longer than the
    wait): whatever must come after the last progress event waits for that thread."""
    from vaf.core import agent_events

    stop_evt = threading.Event()

    def _loop():
        last_bytes, last_t = 0, time.time()
        while not stop_evt.is_set():
            snap = MODEL_DOWNLOAD.snapshot()
            if snap["active"]:
                now = time.time()
                delta_b = snap["bytes_done"] - last_bytes
                delta_t = now - last_t
                speed = f"{delta_b / delta_t / 1e6:.1f} MB/s" if delta_t > 0 and delta_b > 0 else ""
                last_bytes, last_t = snap["bytes_done"], now
                agent_events.publish(None, "model_download_progress", {
                    "repo_id": snap["repo"],
                    "progress_pct": snap["pct"],
                    "bytes_done": snap["bytes_done"],
                    "bytes_total": snap["bytes_total"],
                    "speed_str": speed,
                }, session_id=None, user_scope_id=None)
            stop_evt.wait(poll_seconds)

    thread = threading.Thread(target=_loop, daemon=True, name="model-download-broadcast")
    thread.start()

    def stop() -> Optional[threading.Thread]:
        stop_evt.set()
        if thread is threading.current_thread():
            return None
        thread.join(stop_timeout)
        return thread if thread.is_alive() else None

    return stop


@contextlib.contextmanager
def downloading(repo: str, filename: str, succeeded: Optional[Callable[[], bool]] = None,
                models: Optional[Callable[[], list]] = None, end_wait: float = 60.0):
    """A download every listener sees: marks :data:`MODEL_DOWNLOAD` active, publishes its
    progress (``start_download_progress``), and at the end marks it finished, stops the
    progress thread and publishes one ``model_download_done`` ``{success}``, plus ``models``
    when ``models`` is given (machine level: no chat and no account, also when a tool call of
    an agent started the download, whose listeners hear it too), which closes VAF's download
    banner. The caller sets ``outcome["success"]`` on the yielded dict, and ``succeeded``, when
    given, decides ``success`` instead, its value sent as it returns it (the GGUF download asks
    whether its file is there);
    ``models`` lists what its own download changed (the GGUF download sends the new model list;
    a vLLM model sends none, and a page keeps its GGUF list for a frame without ``models``).
    When either callable raises, both are dropped and the end publishes ``{"success": ...}``
    from the outcome: they are optional, the end is not. The end comes after
    the last progress event, also when a listener held that one past the progress thread's
    stop wait: then the end is published once that thread is done, from a thread of its own
    in this thread's context (the same listeners hear it), and the download returns
    without waiting for it. That thread waits at most ``end_wait`` seconds and publishes the
    end anyway: a listener that never returns must not keep the banner open for good. Named
    boundary: a progress event that listener releases after the end reaches the listeners
    behind it late, and VAF's banner shows that frame again until the next download's end;
    it takes a listener blocked for a minute, which no listener of VAF's is."""
    from vaf.core import agent_events

    outcome = {"success": False}
    MODEL_DOWNLOAD.start(repo, filename)
    try:
        stop = start_download_progress()
    except Exception:
        stop = None
    try:
        yield outcome
    finally:
        MODEL_DOWNLOAD.finish()
        in_flight = None
        if stop is not None:
            try:
                in_flight = stop()
            except Exception:
                pass
        success, listed = bool(outcome.get("success")), None
        try:
            # Sent as returned, as the end always sent its caller's value.
            ok = succeeded() if succeeded is not None else success
            got = models() if models is not None else None
            success, listed = ok, got
        except Exception:
            pass

        def _publish_done() -> None:
            # A literal at each call, in the wire's key order: the field guard reads the keys
            # off the call (tests/test_frame_payload_fields.py).
            if listed is None:
                agent_events.publish(None, "model_download_done", {"success": success},
                                     session_id=None, user_scope_id=None)
            else:
                agent_events.publish(None, "model_download_done",
                                     {"success": success, "models": listed},
                                     session_id=None, user_scope_id=None)

        if isinstance(in_flight, threading.Thread) and in_flight.is_alive():
            # Delivery is synchronous and in order, so a progress event still in a listener
            # would reach the listeners after this one: the end waits for it.
            context = contextvars.copy_context()

            def _after_progress() -> None:
                in_flight.join(end_wait)
                context.run(_publish_done)

            threading.Thread(target=_after_progress, daemon=True,
                             name="model-download-done").start()
        else:
            _publish_done()


def make_state_tqdm(should_abort=None):
    """Return a ``tqdm`` subclass usable as ``hf_hub_download(tqdm_class=...)`` that mirrors byte
    progress into :data:`MODEL_DOWNLOAD`. Mirrors the pattern of ``make_progress_tqdm`` in
    ``web_server.py`` but writes to the shared state instead of a per-websocket queue.
    ``should_abort`` is called on every tick and ends the download by raising
    (``inference_profile.download_guard``); a ``request_cancel`` ends it the same way."""
    from tqdm import tqdm as _tqdm

    state = MODEL_DOWNLOAD

    class _StateTqdm(_tqdm):  # type: ignore[misc]
        def __init__(self, *args, **kwargs):
            # huggingface_hub below 1.10 hands every progress class a `name` its own tqdm
            # subclass understands and plain tqdm refuses (TqdmKeyError), which failed the
            # download before its first byte; 1.10+ leaves it out for foreign classes.
            kwargs.pop("name", None)
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            if should_abort is not None:
                should_abort()
            if state.cancel_requested:
                raise DownloadCancelled("The download was cancelled.")
            res = super().update(n)
            try:
                state.update(self.n, self.total or 0)
            except Exception:
                pass
            return res

    return _StateTqdm
