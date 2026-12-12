# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Browser Agent Tool
======================
Autonomous browser automation via browser-use + Playwright/Chromium.

The tool wraps browser-use's Agent loop, powered by VAF's own configured LLM
(local Ollama, OpenAI, Anthropic, DeepSeek, …). browser-use handles DOM
parsing, element selection and multi-step navigation; VAF's agent decides
*when* to use this tool and *what task* to hand it.

Install (once, after pip install -r requirements.txt):
    playwright install --with-deps chromium
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import queue as _queue
import random
import threading
from vaf.core.cost import usage_lane
import time
from typing import Any, Optional

from vaf.tools.base import BaseTool


# ── 0. On-demand vision helpers ───────────────────────────────────────────────
# Vision is NOT implemented here. `vaf/core/vision_infer.py` is the framework's
# single choke point for "turn this image into text", and a screenshot is just
# an image: it resolves the backend (explicit vision_provider/vision_model,
# else the main provider when it can see, else a safe per-provider default),
# downscales oversized images, drops the providers' "[API Error from ...]"
# sentinel so a failed call never becomes a description, and labels the call for
# the usage lane. backend.py and pdf_extract.py already route through it; this
# lane used to hand-roll the same cascade and had drifted from it in four ways
# (no default model, no downscale, no sentinel guard, and "not configured"
# whenever vision_provider was empty - even when the main model could see).

def _model_supports_vision(provider: str, model: str) -> bool:
    """Thin delegation to the shared registry predicate (previously a manual
    mirror of agent.py's copy that had drifted from vision_infer.py's)."""
    from vaf.core.provider_registry import model_supports_vision
    # probe_local=False: this lane historically treated provider=local as
    # vision-capable without a network probe; keep it off the hot path.
    return model_supports_vision(provider, model, probe_local=False)


def _shot_image(image) -> dict:
    """The image dict `vision_infer` takes, from either shape this lane holds.

    Our own actions hold raw screenshot bytes (JPEG, from take_screenshot);
    browser-use hands the bridge a ``data:`` URL that carries its own media
    type. `image_to_b64` reads both, so this is a shape declaration and not a
    conversion - declaring a mime for the URL case would override the true one.
    """
    if isinstance(image, (bytes, bytearray)):
        return {"data": image, "mime_type": "image/jpeg",
                "name": "browser-screenshot.jpg"}
    # Only INLINE data is image data. `image_to_b64` treats any other string as base64 that is
    # already decoded, so an http(s) URL would be forwarded to the vision provider as if it were
    # the picture - which it cannot fetch. Anything that is not a data: URL is handed over as
    # absent instead, and the callers degrade to DOM-only work the way they do with no image.
    if isinstance(image, str) and image.startswith("data:"):
        return {"data": image, "name": "browser-screenshot"}
    return {"data": "", "name": "browser-screenshot"}


def _call_vision(image, prompt: str, max_tokens: int = 512) -> Optional[str]:
    """Describe a screenshot (raw bytes or a ``data:`` URL) as text.

    Returns None when no vision backend is configured or the call failed - the
    callers all degrade to DOM-only work rather than surfacing an error string.
    """
    try:
        from vaf.core.vision_infer import vision_infer
        # temperature 0.1, not the primitive's 0.2 default: the CAPTCHA path
        # parses tile indices out of this answer, and a grid is read the same
        # way twice or not at all.
        return vision_infer([_shot_image(image)], prompt,
                            max_tokens=max_tokens, temperature=0.1)
    except Exception as _e:
        logging.getLogger(__name__).debug("vision call failed: %s", _e)
        return None


def _call_vision_for_screenshot(image) -> Optional[str]:
    """Generic page description — used by describe_page_visually action."""
    return _call_vision(
        image,
        prompt=(
            "You are helping a browser automation agent. "
            "Describe what is visible on this screenshot concisely: "
            "page title/heading, main content, any forms, buttons, errors, "
            "or CAPTCHA/challenge elements. Be specific and brief."
        ),
        max_tokens=512,
    )


def _call_vision_for_captcha(image, category: str) -> Optional[str]:
    """
    Analyze a reCAPTCHA grid screenshot and return which tile indices to click.
    Grid size is detected from the image — not assumed.
    """
    prompt = (
        f"This is a reCAPTCHA image challenge screenshot.\n"
        f"It shows a grid of image tiles. First, count the rows and columns yourself "
        f"from what you see — do NOT assume a fixed size.\n"
        f"The task is to select all tiles that contain: \"{category}\"\n\n"
        f"Number the tiles 0 to (rows×cols − 1), left-to-right, top-to-bottom.\n"
        f"Examine EACH tile carefully.\n\n"
        f"Respond with ONLY JSON — no prose, no markdown fences:\n"
        f'{{"tiles": [<matching indices>], "rows": <rows you counted>, '
        f'"cols": <cols you counted>, "confidence": "high"|"medium"|"low"}}'
    )
    raw = _call_vision(image, prompt=prompt, max_tokens=150)
    if not raw:
        return None

    try:
        cleaned = raw.strip()
        if "```" in cleaned:
            parts = cleaned.split("```")
            cleaned = parts[1].lstrip("json").strip() if len(parts) > 1 else cleaned
        start, end = cleaned.find("{"), cleaned.rfind("}") + 1
        if start >= 0 and end > start:
            obj = json.loads(cleaned[start:end])
            tiles = obj.get("tiles", [])
            rows = obj.get("rows", "?")
            cols = obj.get("cols", "?")
            conf = obj.get("confidence", "unknown")
            grid_desc = f"{rows}×{cols}" if rows != "?" else "unknown size"
            if tiles:
                return (
                    f"[reCAPTCHA analysis — category: '{category}']\n"
                    f"Detected grid: {grid_desc}  |  Confidence: {conf}\n"
                    f"Tiles to click (0-indexed, left→right, top→bottom): {tiles}\n"
                    f"Click each listed tile, then click 'Verify'."
                )
            else:
                return (
                    f"[reCAPTCHA analysis — category: '{category}']\n"
                    f"Detected grid: {grid_desc}  |  No matching tiles found (confidence: {conf}).\n"
                    f"Click 'Skip' if available, otherwise click 'Verify' and wait for a new challenge."
                )
    except Exception:
        pass
    return f"[reCAPTCHA vision response]\n{raw}"


def _build_browser_controller():
    """
    Build a browser-use Controller with vision-powered actions.

    Actions:
      describe_page_visually  — generic page description (stuck, unclear DOM)
      solve_captcha_challenge — targeted reCAPTCHA tile analysis → returns click indices
    """
    from browser_use import Controller

    controller = Controller()

    @controller.action(
        "Visually describe the current page using a screenshot. "
        "Use for general page understanding when DOM text is insufficient. "
        "For reCAPTCHA image grids, use solve_captcha_challenge instead."
    )
    async def describe_page_visually(browser_session) -> str:  # type: ignore[misc]
        try:
            shot = await browser_session.take_screenshot(
                format="jpeg", quality=72, full_page=False
            )
            # to_thread: the vision call is a blocking HTTP round trip on the
            # loop that also drives the ~1.5s live-view screenshots, and a
            # frozen picture is how "the browser hung" gets reported.
            desc = await asyncio.to_thread(_call_vision_for_screenshot, shot)
            if desc:
                return f"[Visual description of current page]\n{desc}"
            # Two causes, one answer, and the wording must not pick the wrong
            # one: no vision backend resolves, OR the call failed (the
            # primitive returns None for a provider error rather than handing
            # its error text back as a description).
            return (
                "No visual description is available for this page. Either no "
                "vision backend is configured (Settings -> AI & Model) or the "
                "vision call failed. Work from the page text instead."
            )
        except Exception as e:
            return f"Screenshot failed: {e}"

    @controller.action(
        "Solve a reCAPTCHA image tile challenge using computer vision. "
        "Call this IMMEDIATELY when you see a grid of images asking you to select specific tiles "
        "(buses, traffic lights, crosswalks, bicycles, fire hydrants, etc.). "
        "The grid can be any size — the vision model detects it automatically. "
        "Provide the exact category text shown above the grid (e.g. 'traffic lights', 'buses'). "
        "Returns the tile indices (0-indexed, left-to-right, top-to-bottom) to click."
    )
    async def solve_captcha_challenge(category: str, browser_session) -> str:  # type: ignore[misc]
        try:
            # Higher quality for tile content analysis
            shot = await browser_session.take_screenshot(
                format="jpeg", quality=88, full_page=False
            )
            result = await asyncio.to_thread(_call_vision_for_captcha, shot, category)
            if result:
                return result
            return (
                "The CAPTCHA tiles could not be analyzed: either no vision "
                "backend is configured (Settings -> AI & Model) or the vision "
                "call failed."
            )
        except Exception as e:
            return f"CAPTCHA analysis failed: {e}"

    @controller.action(
        "Read the WHOLE current page in one step: scrolls through it top to "
        "bottom (triggering lazy loading) and returns the page's full visible "
        "text. Use this instead of scrolling repeatedly whenever the goal is "
        "to find, read or summarize content on the page."
    )
    async def collect_page_text(browser_session) -> str:  # type: ignore[misc]
        # A composite action on purpose: every plain scroll costs a full LLM
        # round trip (DOM re-extract, reasoning step, action), so "scroll until
        # you find it" was many slow blind hops. One action does the whole
        # sweep in the page and hands back everything readable. The scroll
        # pass is not decoration - innerText alone misses what lazy loading
        # has not fetched yet. Same CDP idiom browser-use uses internally.
        try:
            cdp_session = await browser_session.get_or_create_cdp_session()
            await cdp_session.cdp_client.send.Runtime.evaluate(
                params={
                    "expression": (
                        "(async () => {"
                        " const step = Math.max(400, window.innerHeight * 0.9);"
                        " let last = -1;"
                        " for (let i = 0; i < 40; i++) {"
                        "   window.scrollBy(0, step);"
                        "   await new Promise(r => setTimeout(r, 120));"
                        "   if (window.scrollY === last) break;"
                        "   last = window.scrollY;"
                        " }"
                        "})()"
                    ),
                    "awaitPromise": True,
                },
                session_id=cdp_session.session_id,
            )
            res = await cdp_session.cdp_client.send.Runtime.evaluate(
                params={
                    "expression": "document.body ? document.body.innerText : ''",
                    "returnByValue": True,
                },
                session_id=cdp_session.session_id,
            )
            text = (((res or {}).get("result") or {}).get("value") or "").strip()
            if not text:
                return "The page has no readable text content."
            if len(text) > 12000:
                text = text[:12000] + (
                    "\n[... truncated - the page text continues; use find_text "
                    "to jump to a specific part ...]"
                )
            return f"[Full page text, after scrolling through the page]\n{text}"
        except Exception as e:
            return f"collect_page_text failed: {e}"

    return controller


# ── 1. Async-to-sync bridge ───────────────────────────────────────────────────
# A fresh OS thread + event loop avoids "Event loop is closed" / "attached to a
# different loop" errors when called from VAF's synchronous tool-dispatch path.
# The shared helper (vaf.core.bounded_run) runs it in the caller's context, so the
# run's model calls keep its lane, account and background run, and a stop's
# CancelledError (a BaseException) reaches the caller instead of dying in the thread.
from vaf.core.bounded_run import run_coroutine_on_new_loop as _run_async_in_new_loop  # noqa: E402


# ── 1b. Encrypted session store, decrypt-to-temp ─────────────────────────────
# The per-scope cookie store is encrypted at rest (vaf/core/data_files), but
# browser_use is handed a PATH it reads itself and AUTO-SAVES onto mid-run
# (StorageStateWatchdog), so the run never touches the real file: it works on
# a decrypted 0600 temp in the same directory, and the end of the run folds
# the temp back in through the encrypting writer. The dot-prefixed temp name
# keeps it out of the at-rest migration's *.json glob.

_SESSION_TMP_PREFIX = ".run-"
_SESSION_TMP_SUFFIX = ".tmp.json"
_SESSION_TMP_MAX_AGE_S = 3600.0
_session_log = logging.getLogger(__name__)


def _decrypt_session_to_tmp(session_file: str) -> Optional[str]:
    """A temp path beside the store; holds the decrypted state when one exists.

    Always answers a path (the export lane needs one even on a first login,
    when no store exists yet); the temp FILE exists only when the store did.
    None only when the store exists but cannot be read - a run must not start
    'fresh' over a real store it merely failed to decrypt."""
    import secrets as _secrets
    tmp = os.path.join(os.path.dirname(session_file),
                       f"{_SESSION_TMP_PREFIX}{_secrets.token_hex(8)}{_SESSION_TMP_SUFFIX}")
    if not os.path.exists(session_file):
        return tmp
    try:
        from vaf.core import data_files
        raw = data_files.read_bytes(session_file)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        return tmp
    except Exception as e:
        _session_log.warning(f"[browser_agent] session store could not be staged: {e}")
        return None


def _fold_session_tmp_back(session_tmp: str, session_file: str) -> None:
    """Encrypt the run's exported state into the real store; the temp dies.

    Best-effort on purpose (runs in the close path): a failure leaves the old
    store standing, and the temp is removed in every outcome."""
    try:
        if os.path.exists(session_tmp):
            from vaf.core import data_files
            data_files.write_bytes_atomic(session_file, open(session_tmp, "rb").read())
            try:
                os.chmod(session_file, 0o600)
            except Exception:
                pass
    except Exception as e:
        _session_log.warning(f"[browser_agent] session store not saved: {e}")
    finally:
        try:
            os.unlink(session_tmp)
        except Exception:
            pass


def _sweep_stale_session_tmp(sessions_dir: str) -> None:
    """Crash residue: a temp older than an hour holds plaintext cookies of a
    run that never reached its fold-back. Deleted, never delivered."""
    try:
        now = time.time()
        for name in os.listdir(sessions_dir):
            if name.startswith(_SESSION_TMP_PREFIX) and name.endswith(_SESSION_TMP_SUFFIX):
                p = os.path.join(sessions_dir, name)
                try:
                    if now - os.path.getmtime(p) > _SESSION_TMP_MAX_AGE_S:
                        os.unlink(p)
                except Exception:
                    pass
    except Exception:
        pass


# ── 2. The browser queue ─────────────────────────────────────────────────────
# One Chromium container drives one run at a time by default: parallel runs on one
# browser exhaust its memory and share its tabs. The runs that want the same browser
# wait in a fair queue (vaf.core.fair_queue), one per container: turns by person, a
# share per person, a place a refused run can name. Runs on different pooled
# instances proceed in parallel, which is the point of the pool.
# Override the slots via env var:  VAF_BROWSER_MAX_PARALLEL=2
# The slots are shared by one person at a time (one_key_at_a_time): a browser has one
# cookie jar and one Downloads folder, so a second person's run beside the first would
# wipe the first one's browser at its handover and could receive its downloads. A
# per-user instance only ever queues its own person, so there that half never binds.
# Within one person the runs share only by `_jar_group` (on every browser, a per-user
# instance included): one saved session together, a clean start alone.
import functools
import os as _os

from vaf.core.fair_queue import QueueBusy, ResourceQueue, resource_queue

_BROWSER_MAX_PARALLEL = max(1, int(_os.environ.get("VAF_BROWSER_MAX_PARALLEL", "1")))
# How long a run waits for its browser. A chat turn waiting here holds its queue worker
# for that long, so it stays at the value the gate always had.
BROWSER_WAIT_S = 120.0
# Each waiting run holds a thread: the chat workers (at most five), automations and
# in-process workflow steps are the lanes that can wait here at once.
BROWSER_MAX_WAITING = 8
# A run takes minutes: a person's third waiting run would almost surely time out anyway,
# and the share keeps one person's automations from filling the shared browser's line.
BROWSER_MAX_WAITING_PER_KEY = 2
_SHARED_BROWSER = "vaf-browser"


def _browser_queue(container_name: str) -> ResourceQueue:
    """The fair queue of one browser. Every argument is a module constant or follows from
    the name, so every call for one container passes the numbers the registry compares.
    A pooled instance's queue is unlisted: its name carries a scope hash, and only its
    one person waits in it, so it has no numbers across people for the health row."""
    return resource_queue("browser:" + container_name, slots=_BROWSER_MAX_PARALLEL,
                          max_waiting=BROWSER_MAX_WAITING,
                          max_waiting_per_key=BROWSER_MAX_WAITING_PER_KEY,
                          listed=(container_name == _SHARED_BROWSER),
                          one_key_at_a_time=True)


def _jar_group(persistent: bool, session: str):
    """Which runs of one person may share a browser at once (the queue's `group`).

    One browser has one cookie jar. A clean-start run clears it at its handover (in full
    scrub mode it wipes the profile and relaunches Chromium), so it logged out every run
    of the same person beside it; and a persistent run loads its saved session into the
    jar at its start and saves the whole jar back into that session at its end, so two
    runs of different sessions would fill each other's saved logins. Runs of the same
    saved session share; a clean-start run gets a group of its own and runs alone."""
    if persistent:
        return ("persistent", session)
    return object()


def _stop_requested(session_id: Optional[str]) -> bool:
    """Whether the chat that started this run pressed Stop: the check the run's own stop
    watchdog makes, asked here while the run still waits for its browser."""
    if not session_id:
        return False
    try:
        from vaf.core.task_queue import TaskQueue
        return bool(TaskQueue().should_stop(session_id))
    except Exception:
        return False


def _wait_words(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, int(round(seconds)))} s"
    return f"{max(2, int(round(seconds / 60.0)))} min"


def _busy_text(busy: QueueBusy) -> str:
    """The answer for the model when the queue refused a run. Never ``str(busy)`` or the
    queue's name: a pooled browser's name is a scope hash."""
    if busy.reason == "full" and busy.own_share:
        return (f"Browser agent is busy: {max(busy.position - 1, 0)} of your browser runs "
                "for this user are already waiting for this browser. Wait until they are "
                "done, then try again.")
    if busy.reason == "full":
        return (f"Browser agent is busy: {max(busy.position - 1, 0)} browser runs are "
                "already waiting for this browser. Try again in a few minutes.")
    waited = (f"{busy.waited_s:.1f}" if busy.waited_s < 10 else f"{int(round(busy.waited_s))}")
    eta = ("" if busy.eta_s is None
           else f", the expected wait was about {_wait_words(busy.eta_s)}")
    return (f"Browser agent is busy: another run is still using this browser. This run "
            f"waited {waited} s at place {busy.position} and gave up{eta}. Try again "
            "later, or tell the user the browser is busy.")

# ── 3. Browser-use step log capture ──────────────────────────────────────────

_STEP_LOG_SKIP = (
    'selector_map', 'elements_str', 'DOMRect', 'getBoundingClientRect',
    'innerHTML', 'textContent', 'visibility_ratio', 'xpath', 'outerHTML',
    '"index":', '"tag_name":', '"attributes":', '"is_visible":',
)


#: Which browser run the code that logs belongs to. browser-use logs every run to the one
#: process-wide "browser_use" logger, and every run's handler hangs on it: without this,
#: two runs that overlap in one process (the per-user pool, the web server serving several
#: accounts) each received the other's step lines and sent them to their own session.
#: Set in the run's own task before its agent task is created, so every task and
#: `asyncio.to_thread` call of that run carries it; a record from anywhere else (an
#: executor thread without the run's context) belongs to no run and is shown to none.
_STEP_RUN: "contextvars.ContextVar[Optional[object]]" = contextvars.ContextVar(
    "vaf_browser_step_run", default=None)


class _BrowserStepLogger(logging.Handler):
    """
    Captures browser-use agent INFO+ log lines of ONE run into a queue.
    The screenshot loop drains the queue and emits each line to the WebUI console.
    Using a queue avoids calling async code from a sync logging context.
    """

    def __init__(self, q: _queue.Queue, run: object) -> None:
        # Required: a handler without its run would take every record logged outside any
        # run, which may be another person's run's line, from a thread without a context.
        super().__init__(level=logging.INFO)
        self._q = q
        self._run = run

    def filter(self, record: logging.LogRecord) -> bool:
        return _STEP_RUN.get() is self._run and super().filter(record)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if len(msg) > 350:            # skip DOM dumps / huge payloads
                return
            if any(kw in msg for kw in _STEP_LOG_SKIP):
                return
            self._q.put_nowait(msg)
        except Exception:
            pass


class _WarningsToRoot(logging.Handler):
    """What the `browser_use` logger passes on to the root logger once it stops propagating:
    WARNING and above, exactly the records that reached the root's handlers (the terminal,
    the tray's debug log) while the logger sat at WARNING."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        logging.getLogger().handle(record)


_STEP_ROUTING_LOCK = threading.Lock()


def _route_step_lines() -> None:
    """Let browser-use's INFO step lines reach the step capture and nothing else.

    browser-use sets its logger to INFO only when it configures logging itself on import,
    which it skips when the root logger already has a handler (the CLI entry point installs
    one, see `vaf.core.terminal_text.install_terminal_logging`; the tray's log file is
    another). The capture needs INFO, but a logger at INFO that propagates hands every
    account's "Next goal" and action lines to the root's handlers, the tray's shared debug
    log among them (measured: absent there before, present after). So the logger stops
    propagating and passes WARNING and above on to the root itself, as before. A logger
    browser-use configured itself (its own handler, no propagation) is left as it is."""
    bu_logger = logging.getLogger("browser_use")
    with _STEP_ROUTING_LOCK:
        if bu_logger.propagate:
            bu_logger.addHandler(_WarningsToRoot())
            bu_logger.propagate = False
        if bu_logger.getEffectiveLevel() > logging.INFO:
            bu_logger.setLevel(logging.INFO)


def _attach_step_logger(q: _queue.Queue) -> "_BrowserStepLogger":
    """Capture browser-use's step lines into `q`, and make sure they are emitted at all, to
    the capture only (`_route_step_lines`).

    Call it in the run's own task, before the run's agent task is created: it marks the
    current context as this run (`_STEP_RUN`), and the handler takes only records logged
    in that context, so a run that overlaps it in the same process never sees its lines."""
    run = object()
    _STEP_RUN.set(run)
    handler = _BrowserStepLogger(q, run)
    _route_step_lines()
    logging.getLogger("browser_use").addHandler(handler)
    return handler


# ── 3. VAFLLMBridge ───────────────────────────────────────────────────────────

class VAFLLMBridge:
    """
    Implements browser-use's BaseChatModel protocol using VAF's APIBackendManager.

    browser-use calls:  await llm.ainvoke(messages, output_format=SomePydanticModel)
    This class:         delegates to APIBackendManager.chat_completion() (sync,
                        streaming) via asyncio.to_thread, correct for code
                        already running inside an event loop (created by
                        _run_async_in_new_loop above).

    Required protocol surface:
        model: str
        provider: str  (property)
        name: str      (property)
        model_name: str (property, legacy compat)
        _verified_api_keys: bool = False
    """

    _verified_api_keys: bool = False

    def __init__(self, model: str, provider_name: str, session_id: Optional[str] = None) -> None:
        self.model = model
        self._provider_name = provider_name
        self._session_id = session_id

    # ── Protocol properties ───────────────────────────────────────────────────

    @property
    def provider(self) -> str:
        return self._provider_name

    @property
    def name(self) -> str:
        return self.model

    @property
    def model_name(self) -> str:
        return self.model

    # ── Core async method called by browser-use ───────────────────────────────

    async def ainvoke(
        self,
        messages: list,
        output_format: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        """
        Async entry point.

        When output_format is None  → plain text response wrapped in ChatInvokeCompletion.
        When output_format is given → JSON schema injected into prompt, response parsed
                                      into the Pydantic model, wrapped in ChatInvokeCompletion.
        """
        try:
            from browser_use.llm.views import ChatInvokeCompletion
        except ImportError:
            # Fallback: return a simple wrapper if browser-use version differs
            class ChatInvokeCompletion:  # type: ignore[no-redef]
                def __init__(self, completion, usage=None):
                    self.completion = completion
                    self.usage = usage

        # to_thread: _to_dicts is pure bookkeeping until the lane model is
        # text-only, and then it makes a blocking vision call per screenshot -
        # on the same loop that drives the ~1.5s live-view frames and the stop
        # monitor. The other three vision call sites are already off the loop.
        raw = await asyncio.to_thread(self._to_dicts, messages)
        max_tokens = 8192 if output_format is not None else 4096

        if output_format is not None:
            raw = self._inject_schema(raw, output_format)

        # to_thread: runs the blocking APIBackendManager call off the running event loop,
        # in a copy of this context, so the call keeps its lane, account and background
        # run (an executor worker starts with an empty context).
        text = await asyncio.to_thread(self._call_sync, raw, max_tokens)

        if output_format is not None:
            parsed = self._parse(text, output_format)
            return ChatInvokeCompletion(completion=parsed, usage=None)

        return ChatInvokeCompletion(completion=text, usage=None)

    # ── Synchronous LLM call (runs in thread pool) ────────────────────────────

    @usage_lane("browser")
    def _call_sync(self, messages: list[dict], max_tokens: int) -> str:
        from vaf.core.api_backend import APIBackendManager
        backend = APIBackendManager(self._provider_name)
        text = ""
        for chunk in backend.chat_completion(
            messages=messages,
            temperature=0.1,        # low temp → more reliable structured JSON
            max_tokens=max_tokens,
            stream=True,
            model=self.model,
        ):
            # Honour user stop request — abort this LLM call immediately
            if self._session_id:
                try:
                    from vaf.core.task_queue import TaskQueue
                    if TaskQueue().should_stop(self._session_id):
                        raise InterruptedError("Browser agent stopped by user.")
                except InterruptedError:
                    raise
                except Exception:
                    pass

            s = chunk.strip()
            if s.startswith("{") and (
                "tool_calls" in chunk or "finish_reason" in chunk
            ):
                continue
            text += chunk
        return text.strip()

    # ── Message conversion ────────────────────────────────────────────────────

    def _to_dicts(self, messages: list) -> list[dict]:
        """
        Convert browser-use BaseMessage objects → VAF/OpenAI dicts.

        Image handling (on-demand vision):
        - If main provider supports native vision → pass image_url blocks directly.
        - Else if vision_provider configured → call vision API → inject text description.
        - Else → skip images (DOM-only fallback).
        """
        native_vision = _model_supports_vision(self._provider_name, self.model)
        result = []
        for m in messages:
            role = str(getattr(m, "role", "user"))
            content = getattr(m, "content", "") or ""
            if isinstance(content, list):
                text_parts: list[str] = []
                img_urls: list[str] = []

                for p in content:
                    if getattr(p, "type", "") == "image_url":
                        # Extract URL from various browser-use object shapes.
                        # The library's own shape is a pydantic ImageURL, and its
                        # __str__ is a LOG line ("Image[image/png, detail=auto]:
                        # <base64 image/png>") that deliberately hides the
                        # payload - so str() on it does not fail, it silently
                        # replaces the screenshot with a description of a
                        # screenshot. Read .url first, and treat a value that is
                        # not a usable URL as no image at all rather than
                        # sending a placeholder to a vision model.
                        img = getattr(p, "image_url", None)
                        if isinstance(img, dict):
                            img_url = img.get("url", "")
                        elif isinstance(img, str):
                            img_url = img
                        else:
                            img_url = getattr(img, "url", "") or ""
                        if img_url and (img_url.startswith("data:")
                                        or img_url.startswith("http")):
                            img_urls.append(img_url)
                    else:
                        text_parts.append(getattr(p, "text", str(p)))

                if img_urls:
                    if native_vision:
                        # Pass images natively — provider handles them directly
                        blocks: list = []
                        if text_parts:
                            blocks.append({"type": "text", "text": "\n".join(text_parts)})
                        for url in img_urls:
                            blocks.append({"type": "image_url", "image_url": {"url": url}})
                        result.append({"role": role, "content": blocks})
                        continue
                    else:
                        # Vision fallback: describe each image, inject as text
                        for url in img_urls:
                            desc = _call_vision_for_screenshot(url)
                            if desc:
                                text_parts.append(f"[Vision: {desc}]")
                        # fall through to plain-text content below

                content = "\n".join(text_parts)
            result.append({"role": role, "content": str(content)})
        return result

    # ── Structured output helpers ─────────────────────────────────────────────

    def _inject_schema(self, messages: list[dict], output_format: Any) -> list[dict]:
        """Append JSON schema instruction to the last user message."""
        schema_str = json.dumps(output_format.model_json_schema(), indent=2)
        instruction = (
            "\n\nRespond with ONLY valid JSON matching this schema exactly "
            "(no prose, no markdown fences):\n" + schema_str
        )
        msgs = list(messages)
        if msgs and msgs[-1]["role"] == "user":
            msgs[-1] = {**msgs[-1], "content": msgs[-1]["content"] + instruction}
        else:
            msgs.append({"role": "user", "content": instruction})
        return msgs

    def _parse(self, text: str, output_format: Any) -> Any:
        """
        Parse LLM response into the Pydantic model.
        Tries: full text → outermost {…} block → lenient dict coercion.
        """
        cleaned = text.strip()

        # Strip ```json … ``` fences
        if "```" in cleaned:
            parts = cleaned.split("```")
            if len(parts) > 1:
                cleaned = parts[1].lstrip("json").strip()

        # Attempt 1: full cleaned text
        try:
            return output_format.model_validate_json(cleaned)
        except Exception:
            pass

        # Attempt 2: outermost { … } block
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start >= 0 and end > start:
            fragment = cleaned[start:end]
            try:
                return output_format.model_validate_json(fragment)
            except Exception:
                pass
            try:
                return output_format.model_validate(json.loads(fragment))
            except Exception:
                pass

        raise ValueError(
            f"VAFLLMBridge: cannot parse {output_format.__name__} from LLM output.\n"
            f"Raw text (first 400 chars): {text[:400]}"
        )


# ── 5. Factory ────────────────────────────────────────────────────────────────

def _resolve_browser_lane() -> tuple:
    """(provider, model_override) for browser runs, as stored.

    The browser_agent_provider/browser_agent_model keys (vision_provider
    pattern) let browser runs use a dedicated strong vision model without
    changing the chat model. Empty keys = ride the main provider, exactly as
    before. model_override is None when the lane model should be resolved
    from the provider's own config chain. Read by ``model_roles.browser_lane``."""
    from vaf.core.model_roles import browser_lane
    return browser_lane()


def _build_vaf_bridge(session_id: Optional[str] = None) -> VAFLLMBridge:
    """
    Read VAF config and return a configured VAFLLMBridge.

    Provider and model are ``model_roles.resolve_role("browser_agent")``: the lane's
    own provider/model when configured, else the main provider's chain, a lane model
    of another provider dropped and a local name never handed to an API provider
    (the predicate ``APIBackendManager`` applies). The settings overview reads the
    same row. ``explain=False``: this runs on the event loop, and the row's vision
    tier would resolve the vision lane, which can probe a local server.
    """
    from vaf.core.model_roles import resolve_role
    a = resolve_role("browser_agent", explain=False)
    if not a.provider:
        # The resolver never raises; a bridge without a provider would fail later and
        # far from the cause.
        raise RuntimeError("The browser agent's provider could not be resolved: "
                           f"{a.reason or 'unknown'}")
    return VAFLLMBridge(model=a.model, provider_name=a.provider, session_id=session_id)


def _vision_available() -> bool:
    """Whether ANY vision backend resolves, as the framework decides it.

    `vision_available()` follows the same cascade every other lane uses:
    an explicit vision_provider, else the main provider when it can see. The
    former check here read `vision_provider` alone, so a setup whose main model
    could see - but that had never filled in the optional override - was told
    it had no vision at all."""
    from vaf.core.vision_infer import vision_available
    return vision_available()


def _browser_vision_mode(provider: str, model: str):
    """How this run gets to SEE, as (use_vision, tier).

    ('auto', 'native')     - the lane model accepts images; browser-use's
                             'auto' hands it a screenshot tool instead of
                             paying vision tokens on every step. Accepting
                             images is not the same as asking for one, so a
                             stuck run is shown the page anyway - see
                             `_make_look_when_stuck`.
    (False, 'described')   - the lane model is text-only but a vision backend
                             resolves: describe_page_visually turns screenshots
                             into text on demand, and a stuck run gets that
                             description without having to ask for it.
    (False, 'blind')       - no vision anywhere: the run continues DOM-only,
                             and the guidance below tells it not to waste
                             steps asking for pictures nobody can take.
    Never raises - an undecidable registry answer degrades to 'described' or
    'blind', which always work."""
    try:
        if _model_supports_vision(provider, model):
            return "auto", "native"
    except Exception:
        pass
    try:
        if _vision_available():
            return False, "described"
    except Exception:
        pass
    return False, "blind"


# How stuck is stuck. browser-use measures both of these for its own text
# nudges (ActionLoopDetector: identical actions inside a rolling window, and
# consecutive steps whose page fingerprint does not change), so these read its
# counters rather than starting a second detector next to one that exists. The
# thresholds sit below the library's own nudge levels (5) on purpose: by the
# time it says "you have repeated this 5 times", the run has already spent five
# steps not looking.
_STUCK_STAGNANT_PAGES = 3
_STUCK_REPEATED_ACTIONS = 4


def _stuck_reason(agent) -> str:
    """Why this run needs to look, or '' while it is still making progress.

    Defensive across browser-use versions: a missing counter means "not stuck",
    never an exception inside the step hook."""
    try:
        state = getattr(agent, "state", None)
        if state is None:
            return ""
        failures = int(getattr(state, "consecutive_failures", 0) or 0)
        if failures > 0:
            return f"{failures} consecutive failed action(s)"
        detector = getattr(state, "loop_detector", None)
        stagnant = int(getattr(detector, "consecutive_stagnant_pages", 0) or 0)
        if stagnant >= _STUCK_STAGNANT_PAGES:
            return f"the page has not changed across {stagnant} actions"
        repeated = int(getattr(detector, "max_repetition_count", 0) or 0)
        if repeated >= _STUCK_REPEATED_ACTIONS:
            return f"the same action was repeated {repeated} times"
    except Exception:
        pass
    return ""


_STUCK_NOTE = (
    "Look at what is actually on the screen before repeating that action. "
    "A value typed into an autocomplete or combo box is NOT committed until "
    "its suggestion is clicked (or chosen with the arrow keys and Enter) - if "
    "the field still shows its previous value, that is why. When a field will "
    "not take a value, drop it and search with the fields that do."
)


# Steps to wait before forcing a second look. The stagnation counters do not
# reset when a run recovers: max_repetition_count is a MAXIMUM over a rolling
# 20-action window, so it stays above the threshold until the repeated actions
# age out of it. Without this gate one stuck moment would attach a screenshot to
# every one of the next ~20 steps, which is the token cost use_vision='auto'
# exists to avoid. A look is worth having, and then worth using.
_LOOK_COOLDOWN_STEPS = 5

# Seconds the whole escalation may take. on_step_start is awaited OUTSIDE
# browser-use's per-step asyncio.wait_for, so nothing else bounds it: a CDP
# screenshot on a dead browser and a vision call on an unreachable provider both
# wait forever, and the run would hang in a hook whose only job is a hint.
_LOOK_BUDGET_SECONDS = 45.0


def _make_look_when_stuck(tier: str):
    """The step hook that makes a stalled run SEE, or None for a blind run.

    `use_vision='auto'` hands the model a screenshot tool and waits to be
    asked - and a model that is already looping does not ask. browser-use's own
    answer at that point is another nudge, which is more text into a context
    that text has not solved. So the picture arrives unrequested on the step
    after the run stalls, through the library's own supported channel: an
    ActionResult carrying `metadata={'include_screenshot': True}` - the exact
    flag its screenshot action sets, read by the message manager before every
    step. A text-only lane model cannot receive an image at all, so it receives
    the description instead, produced by the same vision backend.

    The note travels as `extracted_content` with
    `include_extracted_content_only_once`, not as `long_term_memory`: that is
    the one channel the message manager reads out before it decides what to
    keep, so the note still reaches the prompt in the case that triggered the
    escalation half the time - a step whose LLM call produced no model output at
    all, where the history item is replaced by a bare format error and every
    action result is dropped.

    Never raises: a stuck run that also fails to look simply keeps going."""
    if tier == "blind":
        return None

    async def _look(agent, reason: str):
        """The ActionResult to inject, or None if there is nothing to show."""
        from browser_use.agent.views import ActionResult
        if tier == "native":
            # Deliberately not "a screenshot is attached": the attachment is
            # conditional two layers down (a failed capture yields no image),
            # and a model told to look at a picture that is not there spends
            # its next step explaining that it cannot see one.
            return ActionResult(
                metadata={"include_screenshot": True},
                extracted_content=(
                    f"Stuck ({reason}). A screenshot of the current page should "
                    f"be attached to this step. {_STUCK_NOTE}"
                ),
                include_extracted_content_only_once=True,
            )
        shot = await agent.browser_session.take_screenshot(
            format="jpeg", quality=72, full_page=False
        )
        desc = await asyncio.to_thread(_call_vision_for_screenshot, shot)
        if not desc:
            return None
        return ActionResult(
            extracted_content=(
                f"Stuck ({reason}) - this is what the page looks like right "
                f"now:\n{desc}\n{_STUCK_NOTE}"
            ),
            include_extracted_content_only_once=True,
        )

    async def _look_when_stuck(agent) -> None:
        try:
            reason = _stuck_reason(agent)
            if not reason:
                return
            step_no = int(getattr(agent.state, "n_steps", 0) or 0)
            last_look = getattr(agent, "_vaf_last_look_step", None)
            if last_look is not None and step_no - last_look < _LOOK_COOLDOWN_STEPS:
                return

            # Stamp the ATTEMPT, not the outcome. `_look` returns None whenever the screenshot
            # or the vision call produced nothing - which is exactly the state that repeats - so
            # stamping only on success left the cooldown unset and made the agent take a fresh
            # screenshot and a fresh vision call on EVERY following step, each with its own
            # timeout budget, for as long as vision kept failing.
            agent._vaf_last_look_step = step_no
            note = await asyncio.wait_for(_look(agent, reason), _LOOK_BUDGET_SECONDS)
            if note is None:
                return

            # The library's own captcha-wait injection uses this exact channel
            # (agent/service.py: append to state.last_result, or seed it), and
            # the step reads last_result into the prompt before clearing it.
            if getattr(agent.state, "last_result", None):
                agent.state.last_result.append(note)
            else:
                agent.state.last_result = [note]
            agent._vaf_forced_looks = int(getattr(agent, "_vaf_forced_looks", 0)) + 1
            logging.getLogger(__name__).info(
                "[BrowserVision] forced look #%s (%s tier, step %s): %s",
                agent._vaf_forced_looks, tier, step_no, reason,
            )
        except Exception as _e:
            # on_step_start is awaited inside run()'s own try: an exception here
            # ends the whole browser task, so a failed look stays a non-event.
            logging.getLogger(__name__).debug("forced look skipped: %s", _e)

    return _look_when_stuck


def _browser_guidance(tier: str) -> str:
    """Extra system guidance for the run: name the tools that beat blind
    scrolling, and be honest about what this setup can see."""
    base = (
        "Navigation efficiency: to find specific content, PREFER the "
        "find_text action (it scrolls straight to matching text) over "
        "repeated scrolling. To reach the end of a page use scroll with "
        "pages=10. To read or summarize a whole page, call collect_page_text "
        "once instead of scrolling viewport by viewport - every scroll costs "
        "a full reasoning step."
        # The measured failure this line exists for: a run typed a value into
        # an autocomplete, the widget kept its previous entry, and the model
        # spent its whole step budget retyping into the same field.
        " Form fields: a value typed into an autocomplete or combo box is NOT "
        "committed until its suggestion is clicked (or chosen with the arrow "
        "keys and Enter). After typing into one, check that the field really "
        "holds the new value before submitting, and if a field will not take "
        "it, drop that field and search with the ones that do."
    )
    if tier == "native":
        return base + (
            " You can request a screenshot when layout or visual state "
            "matters; text-only steps are cheaper, so look only when it helps. "
            "If you get stuck, one is attached for you without asking."
        )
    if tier == "described":
        return base + (
            " You cannot see the page directly. When you are stuck on a "
            "visual question (layout, images, a challenge), call "
            "describe_page_visually once and work from its description; if you "
            "stay stuck, a description is added for you without asking."
        )
    return base + (
        " No vision is available in this setup: do NOT call "
        "describe_page_visually (it cannot answer). Work from the extracted "
        "page text, find_text and collect_page_text - they are sufficient "
        "for text-based tasks."
    )


# ── 6. BrowserAgentTool ───────────────────────────────────────────────────────

class BrowserAgentTool(BaseTool):
    """
    Autonomous browser agent - controls a real Chromium browser (headed, on a virtual X display).

    Use this tool when:
    • The target page requires JavaScript to render (React, Vue, SPA)
    • You need to click, scroll, fill forms, or navigate multi-page flows
    • Login/authentication walls must be passed
    • web_search or webfetch return incomplete/static content

    For simple fact lookups prefer web_search (faster, no browser overhead).
    """


    identity_kwargs = ("user_scope_id",)
    name = "browser_agent"
    # Runs an asyncio browser session for minutes and supervises itself: its own stop
    # monitor, browser-use's max_steps/max_failures, and a stop watchdog thread that survives
    # a starved event loop. The budget applies where a lane bounds it anyway (a workflow
    # step): generous, so a normal task is never cut off, but bounded.
    self_supervised = True
    def budget_seconds(self, args):
        from vaf.core.config import Config
        return float(Config.get("browser_timeout_seconds", 1800))

    category    = "web"
    permission_level = "write"
    side_effect_class = "irreversible"
    channel_restrictions = ("channel",)
    # What a confirmation card in the Veyllo App shows whole in its top block: the
    # target's tail is its meaning (agent_origin.card_lines).
    agent_request_confirm_whole_args = ("task", "allowed_domains")

    description = (
        "Controls a real Chromium browser to complete multi-step web tasks. "
        "Use when: the page requires JavaScript (React/SPA), you need to click/scroll/fill forms, "
        "you need to log in, or web_search/webfetch don't work for the content. "
        "Provide a plain-language task; the agent navigates autonomously and returns the result.\n\n"
        "SESSION MODES — choose carefully:\n"
        "- Default (persistent=false): fresh browser, no cookies, no login state. "
        "Use for all general browsing, research, and data extraction tasks. "
        "This is the correct choice for ~95% of tasks.\n"
        "- Persistent (persistent=true, session='name'): cookies and login state are saved to disk "
        "and restored on the next call with the same session name. "
        "ONLY use this when the user explicitly wants to log in to a specific site and reuse that login later. "
        "Cookies saved by this mode land in the caller's own per-user store "
        "(~/.vaf/browser_sessions/<scope>/{name}.json, encrypted at rest) - "
        "warn the user if they are about to store credentials for a sensitive site."
    )

    input_examples = [
        {"task": "Go to news.ycombinator.com and return the top 5 story titles with scores"},
        {"task": "Search PyPI for 'browser-use' and return the latest version number"},
        {
            "task": "Go to https://app.example.com/login, log in with user@x.com / pass123, "
                    "navigate to /reports, extract the monthly summary table",
            "allowed_domains": ["app.example.com"],
            "persistent": True,
            "session": "app-example",
        },
    ]

    parameters = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": (
                    "Plain-language description of the browser task. "
                    "Be specific: include the URL, what data to extract, "
                    "and any credentials or steps required."
                ),
            },
            "max_steps": {
                "type": "integer",
                "description": "Maximum browser steps before stopping. Default: 25, max: 100.",
                "default": 25,
            },
            "allowed_domains": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional domain whitelist (security sandbox). "
                    "Example: ['github.com', 'pypi.org']. "
                    "Omit for unrestricted browsing."
                ),
            },
            "persistent": {
                "type": "boolean",
                "description": (
                    "If true, cookies and login state are saved after the task and restored "
                    "on the next call with the same session name. Use for sites that require "
                    "login (e.g. 'Log in to Tipico and check my balance'). Default: false."
                ),
                "default": False,
            },
            "session": {
                "type": "string",
                "description": (
                    "Named persistent session. Only used when persistent=true. "
                    "Use a descriptive name like 'tipico', 'amazon', 'banking'. "
                    "Each name has its own independent cookie store. Default: 'default'."
                ),
                "default": "default",
            },
        },
        "required": ["task"],
    }

    # ── Public run() — synchronous entry point ────────────────────────────────

    def run(self, **kwargs) -> str:
        task = (kwargs.get("task") or "").strip()
        if not task:
            return "Error: task parameter is required."

        # Which browser this run drives: the caller's own pooled instance when
        # the per-user pool is enabled, the shared container otherwise.
        # Resolved BEFORE the eviction hook and before the spawn branch: the
        # parent creates or wakes the instance the child then adopts through
        # its own resolve, and the hooks below route to the resolved browser's
        # manager (they peek the pool's cache, which this call fills). A
        # failure answers None, the shared browser - except strict mode, whose
        # PoolExhausted is the refusal itself: sharing is what it forbids.
        import os as _os
        from vaf.core.browser_pool import PoolExhausted, get_browser_pool, refusal_hint
        from vaf.core.browser_interactive import resolve_browser_scope
        try:
            _endpoint = get_browser_pool().resolve(
                resolve_browser_scope(kwargs.get("user_scope_id")))
        except PoolExhausted as e:
            # The hint follows the reason: raising the count does nothing when
            # memory is what refused.
            return ("Error (browser_agent): no dedicated browser available "
                    f"(strict pool: {e}). {refusal_hint(str(e))}")
        _cdp_base = (_endpoint.cdp_base if _endpoint
                     else _os.environ.get("VAF_BROWSER_CDP_URL", "http://localhost:9222"))
        _container = _endpoint.container_name if _endpoint else "vaf-browser"
        # The pooled browser's manager, registered before the first hook: the hooks
        # find a manager by container name, and one nobody had created yet sent
        # them all to the shared browser while this run drove its own instance.
        # In both lanes - a spawned child resolves and registers in its own process.
        from vaf.core.browser_interactive import register_run_browser
        register_run_browser(_endpoint)

        # Parsed BEFORE the eviction: the eviction counts this run as one of the
        # browser's runs until it ends, and an argument that does not parse must
        # not leave that count behind.
        max_steps = max(1, min(int(kwargs.get("max_steps") or 25), 100))
        allowed_domains: Optional[list] = kwargs.get("allowed_domains") or None
        persistent: bool = bool(kwargs.get("persistent") or False)
        session: str = str(kwargs.get("session") or "default").strip() or "default"

        # The agent's run always wins its browser: evict a person's
        # interactive lease BEFORE the spawn branch, so the eviction happens in
        # the web-server parent process for both lanes (in the spawned child
        # the manager singleton is empty and this is a no-op). The eviction
        # only - the cookie-jar handover waits for the concurrency gate below,
        # because here another run may still be driving this browser and a
        # scrub would log it out mid-task. Never raises. The ticket it returns names
        # THIS run to every later hook, so another run's end never ends this one.
        from vaf.core.browser_interactive import stop_for_agent_run, agent_run_ended
        _run = stop_for_agent_run(container_name=_container)

        # Optionally run as a separate, killable CHILD PROCESS. Workflows opt in via
        # VAF_SPAWN_BROWSER_SUBAGENT so a long browser run can be supervised/killed cleanly
        # instead of abandoning an un-killable in-process thread. The child sets
        # VAF_IN_SUBAGENT_TERMINAL=1 and runs browser-use in-process there (no re-spawn);
        # it streams live frames + writes its result back through the IPC queue. Standalone
        # callers (no flag) keep the existing in-process behaviour unchanged.
        import os as _os
        if (_os.environ.get("VAF_SPAWN_BROWSER_SUBAGENT", "").strip().lower() in ("1", "true", "yes")
                and _os.environ.get("VAF_IN_SUBAGENT_TERMINAL", "").strip().lower() not in ("1", "true", "yes")):
            try:
                # ONE spawn primitive; this lane's contract stays: any spawn
                # problem falls through to in-process execution (the broad
                # except is deliberate here). Agent-specific data: the user
                # scope keeps the per-user browser cookie/login store scoped in
                # the child too. Side effect of the conversion: the child argv
                # is escaped by the shared implementation - the private copy
                # quoted without escaping inner quotes, so a task containing a
                # double quote broke the child's command line on Windows.
                from vaf.core.subagent_spawn import spawn_subagent

                _sub_env = {}
                _us = kwargs.get("user_scope_id")
                if _us:
                    _sub_env["VAF_USER_SCOPE_ID"] = str(_us)
                spawned = spawn_subagent(
                    "browser_agent", task,
                    extra_env=_sub_env,
                    marker_note=f"Browser agent running as a child process. Task: {task[:80]}...",
                )
                if spawned:
                    # Clear the in-process flag without the "browser free again"
                    # notification: the run is only STARTING, and from here
                    # is_agent_active() answers through the IPC scan of the
                    # spawned task, which lives exactly as long as the child.
                    agent_run_ended(notify=False, container_name=_container, run=_run)
                    return spawned.marker
                # spawn failed (task already cancelled) -> fall through to in-process
            except Exception:
                pass   # any spawn error → fall through to in-process below

        # ── The browser queue ─────────────────────────────────────────────────
        # One queue per browser, so runs on different pooled instances proceed in
        # parallel. Excess runs on one browser wait their turn by person, at most
        # BROWSER_WAIT_S. The session id is resolved here, before the wait, and
        # crosses the thread boundary AS AN ARGUMENT: the run's loop thread runs in
        # a copy of this context, but the stop watchdog is a plain thread and the
        # run's executor work starts empty, and a None session id silently disarms
        # every stop lane (measured live when the loop thread still started empty:
        # ten Stop presses, none seen, and the live frames broadcast unscoped). The
        # same value lets Stop end a run that is still waiting here.
        try:
            from vaf.core.subagent_ipc import get_current_session_id
            _session_id = get_current_session_id()
        except Exception:
            _session_id = None
        from vaf.core.browser_interactive import agent_run_abandoned
        gate = _browser_queue(_container).slot(
            resolve_browser_scope(kwargs.get("user_scope_id")),
            deadline_s=BROWSER_WAIT_S,
            cancelled=functools.partial(_stop_requested, _session_id),
            group=_jar_group(persistent, session))
        try:
            gate.__enter__()
        except QueueBusy as busy:
            # The run leaves without driving: its place in the browser's run count
            # and its ticket go back, and only those - the run ahead is still
            # driving, and its ticket and holder entry are its own. Without this the
            # browser counted as driven for the life of the process.
            agent_run_abandoned(container_name=_container, run=_run)
            if busy.reason == "cancelled":
                return "Browser task stopped by user."
            return _busy_text(busy)
        except RuntimeError:
            # This thread already holds this browser's slot (a run inside a run):
            # waiting would wait on itself forever.
            agent_run_abandoned(container_name=_container, run=_run)
            return ("Error (browser_agent): this run already drives this browser; a "
                    "browser run cannot start another one on it.")
        # The try opens right after the gate: whatever follows, the finally ends
        # the run (and its count) exactly once.
        try:
            # The run's watch-only live stream is granted in _run_browser, once
            # the run holds the browser (after its handover), not here.
            return _run_async_in_new_loop(
                self._run_browser(
                    task=task,
                    max_steps=max_steps,
                    allowed_domains=allowed_domains,
                    persistent=persistent,
                    session=session,
                    user_scope_id=kwargs.get("user_scope_id"),
                    session_id=_session_id,
                    cdp_base=_cdp_base,
                    container_name=_container,
                    run=_run,
                )
            )
        except ImportError as e:
            return (
                "Error: browser-use is not installed.\n"
                "Run the following commands to enable this tool:\n"
                "  pip install browser-use playwright\n"
                "  playwright install --with-deps chromium\n"
                f"\nDetails: {e}"
            )
        except asyncio.CancelledError:
            # The stop watchdog cancels the WHOLE run task, setup phase included -
            # CancelledError is a BaseException, so without this branch a stop
            # pressed during browser start would escape the tool as a crash.
            return "Browser task stopped by user."
        except Exception as e:
            from vaf.core.browser_interactive import (
                BrowserHandoverError, BrowserHeldElsewhere, BrowserTransferRunning)
            if isinstance(e, BrowserTransferRunning):
                # The previous holder's files are still moving out of (or into)
                # the shared browser; nothing was wiped or refused for safety.
                return ("Browser agent is busy - the shared browser is still finishing "
                        "the previous user's file transfer. Please try again in a moment.")
            if isinstance(e, BrowserHeldElsewhere):
                # Another part of VAF (a person's interactive session, a run, a
                # page check) holds the shared browser from another process.
                return ("Browser agent is busy - the shared browser is in use elsewhere "
                        "in VAF (an interactive session, another run or a page check). "
                        "Please try again in a moment.")
            if isinstance(e, BrowserHandoverError):
                # The cross-user handover could not be made safe, so the run
                # was refused before it could browse over a stranger's logins.
                return ("Error (browser_agent): the browser could not be cleaned "
                        "for this user change, so the run was refused. Try again "
                        "in a moment; if it persists, check the vaf-browser "
                        "container.")
            return f"Error (browser_agent): {type(e).__name__}: {e}"
        finally:
            # The run's end BEFORE the gate opens: agent_run_ended sweeps this
            # run's downloads, releases its holder entry and gives back its place
            # in the run count. The gate admits one person at a time, so a run of
            # another person is let in only once this person's files have left
            # the browser and its entry is gone. A run still queued keeps its own
            # place in the count, so the browser stays marked as driven across the
            # hand from one run to the next.
            try:
                agent_run_ended(container_name=_container, run=_run)
            finally:
                gate.__exit__(None, None, None)

    # ── Internal async implementation ─────────────────────────────────────────

    async def _run_browser(
        self,
        task: str,
        max_steps: int,
        allowed_domains: Optional[list],
        persistent: bool = False,
        session: str = "default",
        user_scope_id: Optional[str] = None,
        session_id: Optional[str] = None,
        cdp_base: Optional[str] = None,
        container_name: str = "vaf-browser",
        run: Optional[int] = None,
    ) -> str:
        import os
        from browser_use import Agent
        from browser_use.browser.session import BrowserSession
        from browser_use.browser.profile import BrowserProfile

        # ── Session ID FIRST (stop-check + WebUI broadcast) ──────────────────
        # Handed over by run() as an argument: the stop watchdog below is a plain
        # thread (an empty context) and needs the value itself. This coroutine's
        # loop thread runs in a copy of the caller's context, so the contextvar
        # fallback answers the caller's session for a direct caller as well.
        _session_id = session_id
        if not _session_id:
            try:
                from vaf.core.subagent_ipc import get_current_session_id
                _session_id = get_current_session_id()
            except Exception:
                _session_id = None

        # ── Stop watchdog OUTSIDE the event loop ─────────────────────────────
        # The async _stop_monitor further down handles the healthy case, but a
        # synchronous block inside browser-use/CDP starves this private loop:
        # no coroutine ticks, so no monitor can help, and Python cannot kill a
        # thread. A plain thread keeps polling the stop flag regardless and
        # escalates until the run actually ends.
        _outer_task = asyncio.current_task()
        _run_ended = threading.Event()
        threading.Thread(
            target=self._stop_watchdog,
            args=(_session_id, asyncio.get_running_loop(), _outer_task,
                  _run_ended,
                  # Bound to THIS run's container: with the pool on, the
                  # escalation must sever the run's own instance, not the
                  # shared browser someone else may be driving.
                  lambda: self._restart_browser_container(container_name)),
            daemon=True,
            name="browser-stop-watchdog",
        ).start()

        # ── Cookie-jar handover for THIS run ─────────────────────────────────
        # Placed after the concurrency gate (in run(), which is what got us
        # here) and after the watchdog is ARMED, in the executor. Both halves
        # of that sentence are load-bearing. After the gate, because a scrub
        # before it lands on a browser another run may still be driving and
        # logs it out mid-task. After the watchdog and off the loop, because
        # the handover opens its own CDP connection and waits up to 30s for a
        # browser that is not answering - which is exactly the phase a person
        # presses Stop, and a stop pressed then must still be seen.
        #
        # SESSION HANDOVER first: if this run evicted the person's interactive
        # lease, the page they were on was captured at the takeover. Consuming
        # it here decides two things at once - the clean-start scrub stands
        # down (a run that takes over a live session must not log it out), and
        # the task gains the instruction to CONTINUE there. Without it the run
        # opened the site fresh in a tab of its own while the person's tab
        # stood right beside it (measured live on a marketplace session).
        from vaf.core.browser_interactive import hand_jar_to_run, take_agent_handover
        _handover = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: take_agent_handover(user_scope_id=user_scope_id,
                                        container_name=container_name),
        )
        # The executor threads below outlive a Stop: the cancel lands at the
        # await, not in the thread. Each wait in them (the handover's drain,
        # mutex and probe wait, every CDP resolve) asks the thread's cancel flag,
        # armed here with THIS run's end: its task is done before run() returns.
        # The handover carries this run's ticket: a claim that lands after this
        # run's own end finds it gone and does not take the browser, and another
        # run's end leaves it alone. Measured before: a stopped run's thread
        # dialed a browser that was not answering for 29.1 s and held the
        # handover mutex as long.
        from vaf.core.bounded_run import cancel_when
        _this_run_over = _outer_task.done

        def _hand_jar_for_this_run():
            with cancel_when(_this_run_over):
                hand_jar_to_run(user_scope_id=user_scope_id,
                                persistent=persistent,
                                container_name=container_name,
                                continuing=_handover is not None,
                                run=run)

        await asyncio.get_running_loop().run_in_executor(None, _hand_jar_for_this_run)
        # Grant the run's own chat window a watch-only live stream of this run
        # (the window then shows the real streamed Chromium instead of the 1.5s
        # screenshot view; the screenshots keep streaming as the fallback and as
        # vision input). Only HERE, once the handover returned: before it the
        # browser still shows the previous holder's state, or a page check of
        # another process the handover waits out for up to a minute - measured,
        # a watch socket granted before the handover received that page check's
        # frames of another user's page. A refused handover raised above and
        # grants nothing. In-process lane only - the helper stands down inside a
        # spawned child, where the ticket would validate against the wrong
        # process. Never raises.
        from vaf.core.browser_interactive import agent_stream_started
        agent_stream_started(_session_id, container_name=container_name, run=run)
        # The owner's files, mirrored into this browser: the container paths
        # double as browser-use's upload whitelist, so "fill the form and
        # attach my report.pdf" actually can - the file picker and the
        # upload_file action only ever see the container filesystem.
        from vaf.core.browser_interactive import sync_workspace_for_run
        _ws_files = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: sync_workspace_for_run(user_scope_id=user_scope_id,
                                           container_name=container_name),
        )
        # The enrichment goes to the AGENT only; the live view's Task panel
        # keeps showing the person's own words.
        _agent_task = task
        if _handover and _handover.get("url"):
            _ho_title = (_handover.get("title") or "").strip()
            _agent_task = (
                f"{task}\n\n"
                "[Session handover] The person was just browsing in THIS browser and "
                "handed their session over to you. They were on: "
                f"{_handover['url']}" + (f" ({_ho_title})" if _ho_title else "") + ". "
                "Their tab is still open and their logins are live. Continue from "
                "where they stopped - switch to that tab, or navigate to that URL - "
                "instead of starting fresh, unless the task above explicitly says to "
                "go somewhere else."
            )

        # Resolve the full WebSocket debugger URL from the CDP base endpoint.
        # Chromium requires the full path (ws://.../devtools/browser/{uuid}), not just the base.
        # In the executor, not inline: the resolver polls with sleeps for up to
        # 30s, and run inside the coroutine that starves the loop - the stop
        # watchdog's cancel could not land during exactly the phase the user is
        # most likely to abort (a browser that will not come up). Armed with this
        # run's end like the handover above, so a stopped run stops dialing
        # within 0.1 s instead of for the rest of the 30 s deadline.
        def _resolve_for_this_run():
            with cancel_when(_this_run_over):
                return self._resolve_cdp_url(
                    cdp_base or os.environ.get("VAF_BROWSER_CDP_URL", "http://localhost:9222")
                )

        cdp_url = await asyncio.get_running_loop().run_in_executor(None, _resolve_for_this_run)

        # ── Persistent session: resolve cookie store path ─────────────────────
        # Shared with the interactive browser lane (vaf/core/browser_interactive):
        # one per-scope store, so a login saved by hand is a login this run has.
        # The store is encrypted at rest, and browser_use both reads the path
        # itself AND auto-saves onto it mid-run (StorageStateWatchdog, ~60s),
        # so it is never handed the real file: the run works on a decrypted
        # 0600 temp beside it (ENCRYPTION_AT_REST.md names this construction),
        # and the export step below folds the temp back in, encrypted.
        session_file: Optional[str] = None
        session_tmp: Optional[str] = None
        if persistent:
            from vaf.core.browser_interactive import browser_storage_state_path
            session_file = browser_storage_state_path(user_scope_id, session)
            _sweep_stale_session_tmp(os.path.dirname(session_file))

        session_kwargs: dict = {"cdp_url": cdp_url}
        if allowed_domains:
            session_kwargs["allowed_domains"] = allowed_domains
        if session_file:
            session_tmp = _decrypt_session_to_tmp(session_file)
            if session_tmp and os.path.exists(session_tmp):
                session_kwargs["storage_state"] = session_tmp
        # Humanize cadence: a slower, per-run-randomized pause between actions instead
        # of browser-use's default 0.1s (instant actions are a behavioural bot tell).
        session_kwargs["wait_between_actions"] = round(random.uniform(0.6, 1.2), 2)

        browser = BrowserSession(**session_kwargs)

        # Bounded, and a failure REPORTS instead of degrading: the old
        # try/except-pass continued into agent.run() with a session that never
        # started, which is a run that can only flail against a dead browser.
        try:
            await asyncio.wait_for(browser.start(), timeout=60.0)
        except (asyncio.CancelledError, InterruptedError):
            raise
        except Exception as e:
            _run_ended.set()
            return (
                f"Error (browser_agent): browser session did not start: "
                f"{type(e).__name__}: {e}. Is `vaf-browser` running/healthy? "
                f"Check: docker ps | grep vaf-browser ; docker logs vaf-browser"
            )

        # ── Stealth: inject ONLY the VAF supplement via a CDP init script ────
        # Our browser is a real HEADED Chromium (under Xvfb, see docker/browser/)
        # launched with --disable-blink-features=AutomationControlled and a
        # version-matched UA, so it is already clean on navigator.webdriver,
        # platform, plugins, window.chrome and userAgentData. We deliberately do
        # NOT inject the vendored playwright-stealth payload anymore: it spoofs
        # platform to Win32 (inconsistent with our Linux UA) and pollutes
        # navigator, both of which bot detectors (e.g. rebrowser) flag. The
        # supplement only fixes the software-WebGL "SwiftShader" renderer and
        # adds subtle canvas/audio noise, without ever touching navigator.
        try:
            _supp = os.path.join(os.path.dirname(__file__), "_stealth_supplement.js")
            with open(_supp, "r", encoding="utf-8") as _f:
                await browser._cdp_add_init_script(_f.read())
        except Exception:
            pass  # CDP not ready — degrade gracefully

        # Humanize cadence: a short randomized "think time" between steps so the
        # agent doesn't act with machine-perfect timing (helps behavioural scoring
        # such as reCAPTCHA v3). Best-effort — never breaks the run.
        async def _human_step_pause(*_a, **_k):
            try:
                await asyncio.sleep(random.uniform(0.3, 1.2))
            except Exception:
                pass

        # Vision tier of THIS run's model, decided once: a vision-capable lane
        # model gets use_vision='auto' (browser-use hands it a screenshot tool
        # it calls when the page needs seeing - scroll and layout decisions are
        # spatial, and DOM text alone is why "scroll until X" used to be blind
        # hops). Everything below that tier keeps use_vision=False and the run
        # CONTINUES: with a vision_provider, screenshots become text on demand
        # through describe_page_visually; with no vision anywhere, the run is
        # told so and works the extracted text - never an error, never a stop.
        _bridge = _build_vaf_bridge(session_id=_session_id)
        # to_thread: resolving the backend can probe a local llama server over
        # HTTP to ask whether it was launched with a projector, and this runs on
        # the loop the live view and the stop monitor share.
        _use_vision, _vision_tier = await asyncio.to_thread(
            _browser_vision_mode, _bridge.provider, _bridge.model)

        agent = Agent(
            task=_agent_task,
            llm=_bridge,
            browser_session=browser,
            controller=_build_browser_controller(),
            max_failures=3,
            use_vision=_use_vision,
            # The nudge: the good tools were always there (find_text jumps to
            # content, scroll pages=10 reaches the bottom, collect_page_text
            # reads a whole page in one step) - a model that is not told about
            # them scrolls blind one viewport per LLM round trip. When the
            # owner's files are mirrored in, say so - upload_file refuses
            # paths outside the whitelist, and a model that does not know
            # where the files LIVE cannot name one.
            extend_system_message=_browser_guidance(_vision_tier) + (
                " The user's own files are available for uploads under "
                "/home/browser/Workspace (use upload_file with one of the "
                "provided available file paths)." if _ws_files else ""),
            available_file_paths=_ws_files or None,
            enable_planning=False,
            use_thinking=False,
            register_new_step_callback=_human_step_pause,
        )
        # The tier travels with the run so the browser window's dock can say
        # what this setup can actually see (and, once one happens, that a
        # forced look occurred) instead of always reporting "auto".
        agent._vaf_vision_tier = _vision_tier

        # ── Browser-use log capture ────────────────────────────────────────────
        log_queue: _queue.Queue = _queue.Queue()
        log_handler = _attach_step_logger(log_queue)

        # ── Wrap agent.run() as a cancellable task ─────────────────────────────
        # on_step_start runs before the step builds its prompt, which is the
        # only place a picture can still be added to it. It is deliberately NOT
        # register_new_step_callback (used above for the human pause): that one
        # fires after the LLM call, so anything it injects lands a step late.
        agent_task = asyncio.create_task(agent.run(
            max_steps=max_steps,
            on_step_start=_make_look_when_stuck(_vision_tier),
        ))
        stop_screenshots = asyncio.Event()

        screenshot_task = asyncio.create_task(
            self._screenshot_loop(browser, _session_id, stop_screenshots, log_queue, agent, task, max_steps)
        )
        stop_monitor_task = asyncio.create_task(
            self._stop_monitor(_session_id, agent, agent_task, stop_screenshots)
        )

        try:
            history = await agent_task
        except (asyncio.CancelledError, InterruptedError):
            return "Browser task stopped by user."
        finally:
            _run_ended.set()
            stop_screenshots.set()
            stop_monitor_task.cancel()
            logging.getLogger("browser_use").removeHandler(log_handler)
            try:
                await asyncio.wait_for(screenshot_task, timeout=3.0)
            except Exception:
                pass
            # ── Save persistent session cookies before closing ────────────────
            # Both closing awaits are bounded: a browser that died mid-run (or
            # was container-restarted by the stop watchdog) leaves CDP calls
            # that never answer, and an unbounded await here would turn the
            # stop itself into the next hang. browser_use writes plaintext to
            # the TEMP path; the fold-back encrypts it into the real store and
            # removes the temp (finally: the temp dies even when export died).
            if session_file and session_tmp:
                try:
                    await asyncio.wait_for(
                        browser.export_storage_state(output_path=session_tmp),
                        timeout=10.0,
                    )
                except Exception:
                    pass
                finally:
                    _fold_session_tmp_back(session_tmp, session_file)
            try:
                await asyncio.wait_for(browser.stop(), timeout=5.0)
            except Exception:
                pass
            # Park the shared container: stopping our session leaves its tabs
            # rendering, and an animated page then burns CPU for as long as the
            # container lives. In the executor - urllib is blocking.
            #
            # NOT when a give-back is pending: the run evicted a person, and
            # the moment it ends their window re-enters the interactive mode -
            # they take the browser over exactly where the agent stopped,
            # finished, failed or was stopped mid-task. Parking here would
            # blank the very state being handed back. The CPU concern does not
            # go uncovered: agent_run_ended arms a one-shot parker that fires
            # only if nobody claims the browser within a short grace.
            try:
                from vaf.core.browser_interactive import give_back_pending
                _skip_park = give_back_pending(container_name)
            except Exception:
                _skip_park = False
            if not _skip_park:
                try:
                    await asyncio.wait_for(
                        asyncio.get_running_loop().run_in_executor(
                            None, self._park_browser_idle,
                            cdp_base or os.environ.get("VAF_BROWSER_CDP_URL", "http://localhost:9222")),
                        timeout=10.0,
                    )
                except Exception:
                    pass

        return self._extract_result(history)

    # ── Stop watchdog (thread) ───────────────────────────────────────────────

    @staticmethod
    def _stop_watchdog(
        session_id: Optional[str],
        loop,
        outer_task,
        run_ended: threading.Event,
        kill_container,
        grace_s: float = 10.0,
    ) -> None:
        """The stop escalation that still works when the event loop itself cannot.

        Measured live: a browser run hung inside startup, produced no output,
        and ten Stop presses did nothing - the async _stop_monitor is a
        coroutine, and a synchronous block anywhere in browser-use/CDP starves
        the whole private loop, monitor included. Python cannot kill a thread,
        so the only honest levers from outside are these, tried in order:

          1. every poll: schedule a cancel of the WHOLE run task via
             call_soon_threadsafe - lands the moment the loop ticks at all,
             and covers the startup phase the in-loop monitor never saw;
          2. after ``grace_s`` of a stop that did not end the run: kill the
             browser container. That severs the blocked socket, the sync read
             fails, the loop revives, and the pending cancel lands - the same
             answer python_sandbox gives (stop kills its Docker exec).

        Exits on ``run_ended`` or when the run task is done, so a finished run
        never pays for the escalation. No session id means no stop lane at all
        (same contract as _stop_monitor).
        """
        if not session_id:
            return
        try:
            from vaf.core.task_queue import TaskQueue
            tq = TaskQueue()
        except Exception:
            return
        stop_seen_at = None
        container_killed = False
        while not run_ended.wait(0.5):
            try:
                if outer_task.done():
                    return
            except Exception:
                return
            try:
                if not tq.should_stop(session_id):
                    continue
            except Exception:
                continue
            now = time.monotonic()
            if stop_seen_at is None:
                stop_seen_at = now
            try:
                loop.call_soon_threadsafe(outer_task.cancel)
            except Exception:
                pass
            if (not container_killed) and (now - stop_seen_at) >= grace_s:
                container_killed = True
                try:
                    kill_container()
                except Exception:
                    pass

    @staticmethod
    def _park_browser_idle(cdp_base: str) -> None:
        """Delegates to the shared implementation in vaf.core.browser_interactive
        (the interactive lane parks the very same browser); see there for the
        1027%-CPU incident this exists for."""
        from vaf.core.browser_interactive import park_browser_idle
        park_browser_idle(cdp_base)

    @staticmethod
    def _restart_browser_container(container_name: str = "vaf-browser") -> None:
        """Sever every CDP connection by restarting the run's browser container
        (the shared one, or the run's own pooled instance).

        Restart rather than stop: the next browser run needs the container up
        again, and either way the point is that the blocked socket dies NOW.
        Best-effort - a machine without the container simply has nothing to
        sever."""
        try:
            import subprocess
            from vaf.core.log_helper import append_domain_log
            from vaf.core.service_stack import resolve_docker_exe
            docker = resolve_docker_exe()
            append_domain_log(
                "webui",
                f"[browser_agent] stop escalation: restarting {container_name} to sever a blocked CDP connection",
            )
            subprocess.run(
                [docker, "restart", "-t", "2", container_name],
                timeout=30, capture_output=True,
            )
        except Exception:
            pass

    # ── Stop monitor ─────────────────────────────────────────────────────────

    @staticmethod
    async def _stop_monitor(
        session_id: Optional[str],
        agent,
        agent_task: asyncio.Task,
        done_event: asyncio.Event,
    ) -> None:
        """
        Poll TaskQueue.should_stop() every 0.5 s. When the user presses Stop:

          1. agent.stop() — browser-use's own cooperative stop. It sets
             state.stopped and unblocks the agent's pause event, so the run halts
             cleanly at the next step boundary. This is the reliable path: a bare
             asyncio cancel cannot interrupt a blocking LLM call that runs in the
             executor thread, and browser-use can swallow a single CancelledError
             mid-step and keep going to max_steps.
          2. agent_task.cancel() — fast unblock once the cooperative stop has had a
             tick to take effect (covers awaits that ignore the stop flag).

        We keep polling until the run actually ends instead of returning after a
        single attempt, so a swallowed cancel can't leave the browser running.
        """
        if not session_id:
            return
        try:
            from vaf.core.task_queue import TaskQueue
            tq = TaskQueue()
            stop_signaled = False
            while not done_event.is_set() and not agent_task.done():
                if tq.should_stop(session_id):
                    if not stop_signaled:
                        # Cooperative stop first — graceful halt at next step.
                        try:
                            if hasattr(agent, "stop"):
                                agent.stop()
                        except Exception:
                            pass
                        stop_signaled = True
                    elif not agent_task.done():
                        # Cooperative stop didn't end it within a tick — force-unblock.
                        agent_task.cancel()
                try:
                    await asyncio.wait_for(done_event.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass

    # ── Live screenshot loop ──────────────────────────────────────────────────

    @staticmethod
    def _build_browser_state(agent, task: str, url: str, max_steps: int) -> dict:
        """Derive the browser window's dock state (task, step, action plan, visited URLs,
        vision) from the browser-use agent history. Best-effort and defensive across
        browser-use versions; never raises and never disturbs the run."""
        def _verb(name: str) -> str:
            n = (name or "").lower()
            if any(k in n for k in ("go_to_url", "open_tab", "search_google", "navigate", "go_back")):
                return "nav"
            if "click" in n:
                return "click"
            if any(k in n for k in ("input_text", "type", "fill", "send_keys")):
                return "type"
            if "scroll" in n:
                return "scroll"
            return "read"  # extract_content / done / get_* / wait / default

        def _atext(name: str, params) -> str:
            label = (name or "").replace("_", " ").strip() or "Aktion"
            try:
                if isinstance(params, dict):
                    if params.get("url"):
                        return f"Öffne {params['url']}"
                    if params.get("query"):
                        return f"Suche „{params['query']}\""
                    if "index" in params:
                        return f"{label} [{params['index']}]"
                    if params.get("text"):
                        return f"Tippe „{str(params['text'])[:40]}\""
            except Exception:
                pass
            return label[:1].upper() + label[1:]

        actions: list = []
        history_urls: list = []
        step_n = 0
        # "aus" for a run that has no vision at all - the dock used to report
        # "auto" there too, which reads as "it looks when it needs to".
        vision = "aus" if getattr(agent, "_vaf_vision_tier", "") == "blind" else "auto"
        try:
            hist = getattr(agent, "history", None) or getattr(getattr(agent, "state", None), "history", None)
            steps = getattr(hist, "history", None) or []
            step_n = getattr(getattr(agent, "state", None), "n_steps", 0) or len(steps)
            try:
                raw_urls = hist.urls() if hasattr(hist, "urls") else []
            except Exception:
                raw_urls = []
            for u in (raw_urls or []):
                if u and u != "about:blank" and (not history_urls or history_urls[-1] != u):
                    history_urls.append(u)
            recent = list(steps)[-30:]
            for i, h in enumerate(recent):
                mo = getattr(h, "model_output", None)
                acts = getattr(mo, "action", None) or []
                first = acts[0] if acts else None
                name, params = "", {}
                if first is not None:
                    try:
                        dumped = first.model_dump(exclude_none=True)
                    except Exception:
                        try:
                            dumped = first.dict(exclude_none=True)
                        except Exception:
                            dumped = {}
                    if dumped:
                        name, params = next(iter(dumped.items()))
                text = ""
                cs = getattr(mo, "current_state", None)
                ng = getattr(cs, "next_goal", None) if cs else None
                if isinstance(ng, str) and ng.strip():
                    text = ng.strip()
                if not text:
                    text = _atext(name, params)
                if len(text) > 160:
                    text = text[:157] + "…"
                actions.append({"verb": _verb(name), "text": text,
                                "status": "active" if i == len(recent) - 1 else "done"})
                if "describe" in (name or "").lower() or "captcha" in (name or "").lower():
                    vision = "aktiv"
            # A look the run did not ask for still counts as a look.
            if int(getattr(agent, "_vaf_forced_looks", 0) or 0) > 0:
                vision = "aktiv"
        except Exception:
            pass

        if not history_urls and url:
            history_urls = [url]
        return {
            "task": task or "",
            "url": url or (history_urls[-1] if history_urls else ""),
            "status": "running",
            "step": int(step_n or len(actions)),
            "maxSteps": int(max_steps or 0),
            "vision": vision,
            "actions": actions,
            "history": history_urls[-20:],
        }

    @staticmethod
    async def _screenshot_loop(
        browser_session,
        session_id: Optional[str],
        stop_event: asyncio.Event,
        log_queue: Optional[_queue.Queue] = None,
        agent=None,
        task: str = "",
        max_steps: int = 0,
    ) -> None:
        """
        Every ~1.5 s, each as an event on the agent event port (``agent_events.publish``),
        which VAF's web listener turns into the live view's frames:
          1. Drain browser-use log queue → ``browser_step_update`` (the console line)
          2. Take a JPEG screenshot → ``browser_frame_update`` (the live view)
          3. The dock state → ``browser_state``
        """
        import base64
        from datetime import datetime

        from vaf.core.agent_events import publish
        _slog = logging.getLogger(__name__)

        _frame_count = 0
        _slog.info("[BrowserFrames] screenshot loop START session=%s", session_id)
        while not stop_event.is_set():
            # ── Drain step log queue ──────────────────────────────────────────
            if log_queue is not None:
                while True:
                    try:
                        line = log_queue.get_nowait()
                        publish(None, "browser_step_update", {"line": line},
                                session_id=session_id)
                    except _queue.Empty:
                        break

            # ── Screenshot ────────────────────────────────────────────────────
            try:
                shot = await browser_session.take_screenshot(
                    format="jpeg", quality=55, full_page=False
                )
                url = ""
                try:
                    url = await browser_session.get_current_page_url() or ""
                except Exception:
                    pass
                publish(None, "browser_frame_update", {
                    "frame": base64.b64encode(shot).decode(),
                    "url": url,
                    "timestamp": datetime.now().isoformat(),
                }, session_id=session_id)
                _frame_count += 1
                if _frame_count <= 2 or _frame_count % 5 == 0:
                    _slog.info("[BrowserFrames] emitted frame #%d session=%s (%d bytes) url=%s",
                               _frame_count, session_id, len(shot), url[:80])
                # Structured dock state (task / step / action plan / history) — best-effort,
                # must never disturb the frame stream or the browser run.
                try:
                    if agent is not None:
                        publish(None, "browser_state",
                                BrowserAgentTool._build_browser_state(agent, task, url,
                                                                      max_steps),
                                session_id=session_id)
                except Exception:
                    pass
            except Exception as _e:
                _slog.warning("[BrowserFrames] screenshot/emit failed session=%s: %s", session_id, _e)

            # Wait 1.5 s or until stop_event — whichever comes first
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=1.5)
                break
            except asyncio.TimeoutError:
                pass

        _slog.info("[BrowserFrames] screenshot loop EXIT session=%s (emitted %d frames)",
                   session_id, _frame_count)

    # ── CDP URL resolution ────────────────────────────────────────────────────

    @staticmethod
    def _resolve_cdp_url(base: str) -> str:
        """Delegates to the shared implementation in vaf.core.browser_interactive
        (bounded-backoff poll of /json/version; the interactive lane needs the
        identical resolution). Kept as a staticmethod so call sites and tests
        keep their name."""
        from vaf.core.browser_interactive import resolve_cdp_ws_url
        return resolve_cdp_ws_url(base)

    # ── Result extraction ─────────────────────────────────────────────────────

    @staticmethod
    def _extract_result(history) -> str:
        # Preferred: agent's own final_result() call
        final = history.final_result() if hasattr(history, "final_result") else None
        if final:
            return f"Browser task completed.\n\nResult:\n{final}"

        # Fallback: last 3 extracted_content values from action results
        action_results = (
            history.action_results() if hasattr(history, "action_results") else []
        )
        contents = [
            r.extracted_content
            for r in action_results[-3:]
            if getattr(r, "extracted_content", None)
        ]
        if contents:
            return "Browser task completed.\n\nExtracted:\n" + "\n---\n".join(contents)

        return "Browser task completed (no extractable result produced)."
