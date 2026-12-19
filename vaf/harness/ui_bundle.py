# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web interface, served by VAF's own web server from a folder of built files.

The web interface is a static export of ``web/`` (``next build`` with ``output: 'export'``
writes ``web/out``): HTML pages, the client payloads Next.js fetches on navigation
(``<page>.txt``) and the assets under ``/_next/static``. Every instance of the web server
(8001, the internal 8005 channel, ``vaf run --web``) serves it on every path that is not one of
the backend's own (``vaf.auth.middleware.BACKEND_PATHS``), so the API, the sockets and the pages
share one address and there is no second server process. :func:`install` hangs the handler in
as the router's default, the place Starlette goes when no route matched, so a backend route
always wins and a wrong method on one keeps its 405.

Which folder (:func:`current_bundle`): ``web_ui_dir`` when it names a usable folder (``vaf
server ui set``), else VAF's own ``web/out``. Asked on every request and checked once per value,
so a change applies at the next page load without a restart. A folder is refused when it is not
absolute, has no ``index.html``, is VAF's own state, or CONTAINS a state root, the home
directory or the checkout (everything in the folder is served, see below).

There is no server process of the web interface any more, so there is no port record either:
``~/.vaf/web_port``, which that process wrote, is left unused by older installs.

VAF's own folder missing (a fresh source checkout, right after ``vaf update``): the process
that starts the services builds it once (:func:`start_build_if_missing`, a lock keeps it to one
build per process), and pages answer 503 with the startup splash until it is there. A custom
folder is never built.

What a request gets (:func:`resolve`): ``/`` is ``index.html``; a path ending in ``/`` is
redirected (308) to the path without it; else the exact file, else ``<path>.html``, else
``404.html`` with 404. Every path goes through ``vaf.contained_path``, a component that starts
with a dot is refused, the file must be a regular file inside the folder after every link is
resolved. Only GET and HEAD.

What every page gets:
- the page gate (:func:`_gate`), when the folder has a ``login.html``: without a valid session
  a page redirects to ``/login`` (``next=`` the page, ``reason=ended`` and the cookie deleted
  when one was there but no longer stands), and ``/login`` with a valid session redirects to
  ``/``. Valid is what the API asks: an access token, its second factor given, its account
  and session standing (``vaf.auth.middleware.token_account_stands``). The client payloads,
  the assets and the 404 page pass ungated: they hold no data, and the API and ``/ws`` stay
  the authority.
- a fresh nonce on every ``<script`` start tag and the report-only script policy
  (:func:`report_only_policy`) naming it.
- ``Cache-Control: no-store``. Assets under ``/_next/static`` are named by their content and
  cached for a year; everything else is revalidated (``no-cache`` with an ETag).
- gzip when the browser accepts it, for text types; a bounded in-process cache keeps the
  compressed assets (:data:`GZIP_CACHE_MAX_BYTES`).
The page security headers (no Permissions-Policy, which would switch off the microphone the
web interface's voice input needs) are set by ``_SecurityHeadersMiddleware`` in
vaf/harness/web_server.py from :data:`PAGE_SECURITY_HEADERS`.

NAMED BOUNDARIES.
- Everything in the folder is served, without a sign-in, to every client the admission lets
  in (with Local Network on, the admitted networks): only the pages are gated. That is why a
  folder that contains a state root is refused, and why dot files are never served.
- A single-page app that routes on the client gets ``404.html`` (or a plain 404) for a deep
  link, not its ``index.html``: the resolution follows the shape of a static export.
- The page gate is the fifth reader of an access token (the HTTP middleware, the two socket
  lanes, the A2A room door, this). It asks the same three questions in the same order and
  answers with a redirect where the others answer 401, 403 or a close code; a shared reader
  that returned only "payload or None" would erase those differences. A shared reader for
  all five is the open follow-up.
"""

from __future__ import annotations

import base64
import gzip
import logging
import os
import platform
import re
import secrets
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

CONFIG_KEY = "web_ui_dir"
COOKIE_NAME = "vaf_token"

# The page set, added to every answer on a path of the web interface by
# _SecurityHeadersMiddleware (vaf/harness/web_server.py), in place of the backend's API set.
# Deliberately different from it:
# - no Permissions-Policy: the API set's microphone=() would switch off the web interface's
#   own voice input, which runs in these pages;
# - frame-ancestors 'none' on pages only: the interactive browser's viewer
#   (/api/browser-vnc/, an API answer with X-Frame-Options: SAMEORIGIN) is framed by the UI,
#   and a CSP frame-ancestors would override that. No page of the UI is framed by the UI
#   (every iframe is srcDoc, about:blank or that viewer).
PAGE_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy", "frame-ancestors 'none'"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
)

# Content types by suffix, from this table and never from `mimetypes`: on Windows that module
# reads the registry, where `.js` is often `text/plain`, and `nosniff` then blocks the script.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".mp3": "audio/mpeg",
    ".wasm": "application/wasm",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"
_COMPRESSIBLE = frozenset({".html", ".js", ".mjs", ".css", ".txt", ".json", ".map",
                           ".webmanifest", ".svg", ".wasm"})

# The compressed assets kept in memory, at most this many bytes in all (oldest dropped first).
GZIP_CACHE_MAX_BYTES = 64 * 1024 * 1024

IMMUTABLE_PREFIX = "/_next/static/"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"

# The report-only script policy every page carries. A browser runs everything as before and
# reports what the policy would have blocked to CSP_REPORT_PATH, which writes it to the webui
# log; enforcing it comes once those reports are measured clean.
# - script-src takes the page's fresh nonce and 'strict-dynamic', so scripts loaded by a script
#   with the nonce may load theirs.
# - style-src keeps 'unsafe-inline': React style attributes cannot carry a nonce, and a nonce in
#   style-src would make a browser ignore 'unsafe-inline'.
# - connect-src names the backend's own ports on this machine (plain or TLS), for a window
#   whose socket goes to another local port than its page.
# The enforcing policy is PAGE_SECURITY_HEADERS' frame-ancestors 'none'.
CSP_REPORT_PATH = "/api/security/csp-report"

# A script start tag: `<script` followed by whitespace, `>` or `/`, ASCII case-insensitive.
# Linear, no backtracking. On the exported pages it counts exactly what html.parser counts.
_SCRIPT_TAG = re.compile(rb"<script(?=[\s>/])", re.IGNORECASE)

_SPLASH_PATH = Path(__file__).resolve().parents[1] / "media" / "splash.html"


def report_only_policy(nonce: str) -> str:
    """The Content-Security-Policy-Report-Only value for a page with this nonce."""
    loopback = " ".join(f"{scheme}://{host}:*" for scheme in ("ws", "wss", "http", "https")
                        for host in ("127.0.0.1", "localhost"))
    return "; ".join((
        "default-src 'self'",
        f"script-src 'self' 'nonce-{nonce}' 'strict-dynamic'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        f"connect-src 'self' {loopback}",
        "media-src 'self' data: blob:",
        "worker-src 'self' blob:",
        "frame-src 'self' data: blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        f"report-uri {CSP_REPORT_PATH}",
    ))


def new_nonce() -> str:
    """A fresh, unguessable nonce for one page."""
    return base64.b64encode(secrets.token_bytes(16)).decode("ascii")


def insert_nonce(page: bytes, nonce: str) -> bytes:
    """``page`` with ``nonce="<nonce>"`` right after every ``<script`` start tag."""
    attribute = b' nonce="' + nonce.encode("ascii") + b'"'
    return _SCRIPT_TAG.sub(lambda m: m.group(0) + attribute, page)


# ---------------------------------------------------------------------------
# Which folder
# ---------------------------------------------------------------------------

def checkout_root() -> Path:
    """The folder that holds ``vaf/`` and ``web/``."""
    return Path(__file__).resolve().parents[2]


def web_dir() -> Path:
    return checkout_root() / "web"


def own_bundle_dir() -> Path:
    """VAF's own build: ``next build`` writes the static export here."""
    return web_dir() / "out"


def _protected_roots() -> list:
    """The folders a custom bundle may neither be nor contain: VAF's state roots, the home
    directory and the checkout."""
    found = [Path.home(), checkout_root()]
    try:
        from vaf.core.data_stores import roots
        named = roots()
        found += [named[name] for name in ("vaf", "data", "config") if name in named]
    except Exception:
        logger.debug("The state roots could not be read", exc_info=True)
    return found


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def custom_dir_refusal(value) -> Optional[str]:
    """Why ``value`` cannot be served as the web interface, or None when it can."""
    raw = str(value or "").strip()
    if not raw:
        return "no folder is named"
    candidate = Path(raw)
    if not candidate.is_absolute():
        return "the path is not absolute"
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return "the folder does not exist"
    if not resolved.is_dir():
        return "it is not a folder"
    if resolved.parent == resolved:
        return "it is the root of the file system"
    for root in _protected_roots():
        try:
            root_resolved = Path(root).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if _inside(root_resolved, resolved):
            return f"it contains {root_resolved}, whose files it would serve"
    try:
        from vaf import is_vaf_state
        if is_vaf_state(resolved, mode="read"):
            return "it lies inside VAF's own state"
    except Exception:
        return "VAF's own state could not be checked"
    if not (resolved / "index.html").is_file():
        return "it holds no index.html"
    return None


@dataclass(frozen=True)
class Bundle:
    root: Path
    source: str                 # "own" or "custom"
    configured: str = ""        # the web_ui_dir value, "" when none is set
    refused: Optional[str] = None  # why the configured folder is not served


_memo: dict = {}
_memo_lock = threading.Lock()


def current_bundle() -> Bundle:
    """The folder served now. Checked once per configured value; a refusal is logged once."""
    from vaf.core.config import Config
    try:
        value = str(Config.get(CONFIG_KEY, "") or "").strip()
    except Exception:
        value = ""
    if not value:
        return Bundle(own_bundle_dir(), "own")
    with _memo_lock:
        known = _memo.get(value)
        if known is not None:
            return known
    why = custom_dir_refusal(value)
    if why is None:
        bundle = Bundle(Path(value).resolve(), "custom", value)
    else:
        logger.warning("The web interface folder %s is not served (%s); VAF serves its own",
                       value, why)
        bundle = Bundle(own_bundle_dir(), "own", value, why)
    with _memo_lock:
        _memo[value] = bundle
    return bundle


def is_built(root: Path) -> bool:
    try:
        return (Path(root) / "index.html").is_file()
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Building VAF's own folder
# ---------------------------------------------------------------------------

_build_lock = threading.Lock()
_build = {"state": "idle", "cause": "", "log": ""}


def build_state() -> dict:
    """``{"state": idle|building|done|failed, "cause": ..., "log": ...}`` of this process."""
    with _build_lock:
        return dict(_build)


def start_build_if_missing() -> bool:
    """Build VAF's own folder in a thread when it is missing and VAF's own is what is served.
    Once per process: a second call, from another instance or a later start, does nothing.
    True when this call started the build."""
    bundle = current_bundle()
    if bundle.source != "own" or is_built(bundle.root):
        return False
    with _build_lock:
        if _build["state"] != "idle":
            return False
        _build["state"] = "building"
    threading.Thread(target=_run_build, name="vaf-ui-build", daemon=True).start()
    return True


def _finish(state: str, cause: str = "", log_path: str = "") -> None:
    with _build_lock:
        _build.update(state=state, cause=cause, log=log_path)


def _run_build() -> None:
    """``npm ci`` when ``node_modules`` is missing (``npm install`` without a lockfile or when
    ci fails), then ``npm run build``. ci, not install: install rewrites package-lock.json, and a
    dirty lockfile stops every later ``vaf update`` at its dirty-tree check. The output lands in
    the dated web build log; a failure leaves its tail in the server log."""
    from vaf.core import node_runtime
    from vaf.core.log_helper import get_dated_log_path

    log_path = ""
    try:
        log_file = get_dated_log_path("web_build", "log")
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_path = str(log_file)
    except Exception:
        log_file = None
    folder = web_dir()
    if not (folder / "package.json").is_file():
        _finish("failed", f"{folder} holds no package.json", log_path)
        return
    npm = node_runtime.find("npm")
    if not npm:
        _finish("failed", "npm was not found (install Node.js, then start VAF again)", log_path)
        logger.error("The web interface cannot be built: npm was not found")
        return
    kwargs = {"cwd": str(folder), "capture_output": True, "env": node_runtime.child_env(npm)}
    if platform.system() == "Windows":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    def _run(args: list):
        result = subprocess.run([npm, *args], **kwargs)
        _append_log(log_file, args, result)
        return result

    try:
        if not (folder / "node_modules").is_dir():
            logger.info("Installing the web interface's packages")
            locked = (folder / "package-lock.json").is_file()
            result = _run(["ci"] if locked else ["install"])
            if locked and result.returncode != 0:
                logger.warning("npm ci failed; retrying with npm install")
                _run(["install"])
        logger.info("Building the web interface (npm run build)")
        result = _run(["run", "build"])
    except Exception as e:
        _finish("failed", f"npm could not be started: {e}", log_path)
        logger.error("The web interface build could not start: %s", e)
        return
    if result.returncode != 0 or not is_built(own_bundle_dir()):
        tail = _tail(result)
        logger.error("The web interface build failed (exit %s); see %s%s", result.returncode,
                     log_path or "the web build log", f":\n{tail}" if tail else "")
        _finish("failed", f"npm run build ended with exit code {result.returncode}", log_path)
        return
    logger.info("The web interface is built")
    _finish("done", "", log_path)


def _append_log(log_file: Optional[Path], args: list, result) -> None:
    if log_file is None:
        return
    try:
        with open(log_file, "a", encoding="utf-8", errors="replace") as out:
            out.write(f"$ npm {' '.join(args)} (exit {result.returncode})\n")
            for chunk in (result.stdout, result.stderr):
                if chunk:
                    out.write(chunk.decode(errors="replace") if isinstance(chunk, bytes) else chunk)
    except OSError:
        pass


def _tail(result, lines: int = 15) -> str:
    text = result.stderr or result.stdout or ""
    text = text.decode(errors="replace") if isinstance(text, bytes) else text
    return "\n".join(text.strip().splitlines()[-lines:])


# ---------------------------------------------------------------------------
# Resolving a path
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Resolution:
    kind: str                    # "file", "redirect" or "missing"
    path: Optional[Path] = None  # the file (for "file")
    location: str = ""           # for "redirect"


_MISSING = Resolution("missing")


def _bad_component(part: str) -> bool:
    """A component never served: an empty one, a dot file or folder (``.env``, ``..``), one
    with whitespace at an end (the path check strips it, and Windows drops a trailing dot or
    space, so the name would alias another file), a drive or stream (``:``), a NUL."""
    return (not part or part.startswith(".") or part.endswith(".") or part != part.strip()
            or ":" in part or "\x00" in part)


def _regular_file_inside(root_resolved: Path, root: Path, relative: str) -> Optional[Path]:
    from vaf import PathEscape, contained_path
    try:
        target = contained_path(root, relative)
    except (PathEscape, ValueError, OSError):
        return None
    try:
        inside = target.relative_to(root_resolved)
    except ValueError:
        return None
    if any(_bad_component(part) for part in inside.parts):
        return None
    try:
        return target if target.is_file() else None
    except (OSError, ValueError):
        return None


def resolve(root, url_path: str) -> Resolution:
    """What the decoded URL path ``url_path`` names in the folder ``root``."""
    path = url_path or "/"
    if path == "/":
        relative = "index.html"
    else:
        relative = path.strip("/")
        parts = re.split(r"[/\\]", relative)
        if any(_bad_component(part) for part in parts):
            return _MISSING
        if path.endswith("/"):
            return Resolution("redirect", location="/" + quote("/".join(parts), safe="/"))
    try:
        root_path = Path(root)
        root_resolved = root_path.resolve()
    except (OSError, RuntimeError, ValueError):
        return _MISSING
    found = _regular_file_inside(root_resolved, root_path, relative)
    if found is None and path != "/":
        found = _regular_file_inside(root_resolved, root_path, relative + ".html")
    return Resolution("file", found) if found is not None else _MISSING


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------

_gzip_cache: "OrderedDict[tuple, bytes]" = OrderedDict()
_gzip_cache_bytes = 0
_gzip_lock = threading.Lock()


def gzip_cache_size() -> int:
    with _gzip_lock:
        return _gzip_cache_bytes


def _cached_gzip(path: Path, stat: os.stat_result, body: bytes) -> bytes:
    """The gzip of an asset, from the bounded cache keyed by (path, mtime, size)."""
    global _gzip_cache_bytes
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _gzip_lock:
        hit = _gzip_cache.get(key)
        if hit is not None:
            _gzip_cache.move_to_end(key)
            return hit
    packed = gzip.compress(body, compresslevel=6, mtime=0)
    if len(packed) > GZIP_CACHE_MAX_BYTES:
        return packed
    with _gzip_lock:
        if key not in _gzip_cache:
            _gzip_cache[key] = packed
            _gzip_cache_bytes += len(packed)
        while _gzip_cache_bytes > GZIP_CACHE_MAX_BYTES and _gzip_cache:
            _old_key, old = _gzip_cache.popitem(last=False)
            _gzip_cache_bytes -= len(old)
    return packed


def _accepts_gzip(header: str) -> bool:
    for item in (header or "").split(","):
        name, _, params = item.strip().partition(";")
        if name.strip().lower() not in ("gzip", "*"):
            continue
        q = params.strip().lower()
        if q.startswith("q="):
            try:
                return float(q[2:]) > 0
            except ValueError:
                return False
        return True
    return False


async def _session_valid(request) -> tuple:
    """(valid, a cookie was presented) for the request's ``vaf_token`` cookie."""
    token = (request.cookies.get(COOKIE_NAME) or "").strip()
    if not token:
        return False, False
    from vaf.auth.crypto import decode_token, second_factor_done
    payload = decode_token(token)
    if not payload or payload.get("type") != "access" or not second_factor_done(payload):
        return False, True
    from vaf.auth.middleware import token_account_stands
    from vaf.network.binding import connection_client_ip
    try:
        stands = await token_account_stands(payload, token,
                                            client_ip=connection_client_ip(request))
    except Exception:
        logger.warning("The page gate could not ask whether a session stands", exc_info=True)
        stands = False
    return bool(stands), True


def _redirect(location: str, *, clear_cookie: bool = False):
    from starlette.responses import Response
    response = Response(status_code=307, headers={"Location": location,
                                                  "Cache-Control": "no-store"})
    if clear_cookie:
        response.delete_cookie(COOKIE_NAME, path="/")
    return response


async def _gate(request, root: Path, page: Path, url_path: str, query: str):
    """(the redirect a page answers with instead of itself, or None; clear the cookie)."""
    if not (root / "login.html").is_file():
        return None, False
    is_login = page.name == "login.html" and page.parent == root
    valid, had_cookie = await _session_valid(request)
    stale = had_cookie and not valid
    if is_login:
        if valid:
            return _redirect("/"), False
        return None, stale
    if valid:
        return None, False
    target = url_path + (f"?{query}" if query else "")
    params = []
    if target != "/":
        params.append("next=" + quote(target, safe=""))
    if stale:
        params.append("reason=ended")
    return _redirect("/login" + ("?" + "&".join(params) if params else ""),
                     clear_cookie=stale), False


def _plain_page(status: int, title: str, text: str):
    from html import escape

    from starlette.responses import Response
    body = ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{escape(title)}</title></head>"
            "<body style=\"font-family:sans-serif;max-width:560px;margin:3rem auto;padding:0 1rem;"
            "line-height:1.5\">"
            f"<h1 style=\"font-size:1.3rem\">{escape(title)}</h1><p>{escape(text)}</p>"
            "</body></html>")
    return Response(body, status_code=status, media_type="text/html",
                    headers={"Cache-Control": "no-store"})


def _splash_page():
    """503 with the startup splash, reloading itself every 5 seconds until the build is done."""
    from starlette.responses import Response
    try:
        page = _SPLASH_PATH.read_bytes()
    except OSError:
        page = b"<!DOCTYPE html><html><head><title>VAF</title></head><body></body></html>"
    page = page.replace(b"<head>", b'<head>\n<meta http-equiv="refresh" content="5">', 1)
    return Response(page, status_code=503, media_type="text/html",
                    headers={"Cache-Control": "no-store", "Retry-After": "5"})


def _unavailable(bundle: Bundle):
    """The answer while the folder has no index.html: the splash while VAF's own builds, the
    cause when its build failed, else which folder is empty."""
    state = build_state()
    if bundle.source == "own" and state["state"] == "building":
        return _splash_page()
    if bundle.source == "own" and state["state"] == "failed":
        log_hint = f" The build log is {state['log']}." if state.get("log") else ""
        return _plain_page(503, "VAF's web interface could not be built",
                           f"{state.get('cause') or 'The build failed.'}.{log_hint} Fix the "
                           "cause, then start VAF again, or run `cd web && npm run build`.")
    if bundle.source == "own":
        return _plain_page(503, "VAF's web interface is not built",
                           f"The folder {bundle.root} holds no index.html. VAF builds it when "
                           "it starts; run `cd web && npm run build` to build it now.")
    return _plain_page(503, "The web interface folder is empty",
                       f"The folder {bundle.root} holds no index.html any more. Build your "
                       "interface into it again, or go back to VAF's own with "
                       "`vaf server ui reset`.")


def _read(path: Path):
    stat = path.stat()
    return path.read_bytes(), stat


async def serve(request):
    """The answer for a path of the web interface."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import Response

    if request.method not in ("GET", "HEAD"):
        return Response("Method Not Allowed", status_code=405, media_type="text/plain",
                        headers={"Allow": "GET, HEAD"})
    bundle = current_bundle()
    root = bundle.root
    if not is_built(root) or (bundle.source == "own" and build_state()["state"] == "building"):
        return _unavailable(bundle)
    # The decoded path from the scope, not request.url: Starlette builds that URL from the
    # decoded path, where a %3F turns the rest into a query.
    url_path = request.scope.get("path") or "/"
    query = (request.scope.get("query_string") or b"").decode("latin-1")
    found = await run_in_threadpool(resolve, root, url_path)
    if found.kind == "redirect":
        return Response(status_code=308,
                        headers={"Location": found.location + (f"?{query}" if query else "")})
    status = 200
    if found.kind == "missing":
        not_found = await run_in_threadpool(_regular_file_inside, Path(root).resolve(),
                                            Path(root), "404.html")
        if not_found is None:
            return Response("Not Found", status_code=404, media_type="text/plain")
        found, status = Resolution("file", not_found), 404
    page = found.path
    suffix = page.suffix.lower()
    is_html = suffix == ".html"

    clear_cookie = False
    if is_html and status == 200:
        redirect, clear_cookie = await _gate(request, Path(root).resolve(), page, url_path, query)
        if redirect is not None:
            return redirect

    try:
        body, stat = await run_in_threadpool(_read, page)
    except OSError:
        return Response("Not Found", status_code=404, media_type="text/plain")
    headers = {"Content-Type": CONTENT_TYPES.get(suffix, DEFAULT_CONTENT_TYPE)}
    if is_html:
        nonce = new_nonce()
        body = insert_nonce(body, nonce)
        headers["Content-Security-Policy-Report-Only"] = report_only_policy(nonce)
        headers["Cache-Control"] = "no-store"
    else:
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        headers["ETag"] = etag
        headers["Cache-Control"] = (CACHE_IMMUTABLE if url_path.startswith(IMMUTABLE_PREFIX)
                                    else "no-cache")
        if status == 200 and etag in (request.headers.get("if-none-match") or ""):
            return Response(status_code=304, headers={"ETag": etag,
                                                      "Cache-Control": headers["Cache-Control"]})
    if suffix in _COMPRESSIBLE:
        headers["Vary"] = "Accept-Encoding"
        if _accepts_gzip(request.headers.get("accept-encoding", "")):
            if is_html:
                body = gzip.compress(body, compresslevel=6, mtime=0)
            else:
                body = await run_in_threadpool(_cached_gzip, page, stat, body)
            headers["Content-Encoding"] = "gzip"
    if request.method == "HEAD":
        headers["Content-Length"] = str(len(body))
        body = b""
    response = Response(body, status_code=status, headers=headers)
    if clear_cookie:
        response.delete_cookie(COOKIE_NAME, path="/")
    return response


def install(app) -> None:
    """Serve the web interface on every path of ``app`` that no route answers and that is not
    one of the backend's (``BACKEND_PATHS``): the router's default, which Starlette calls only
    when no route matched fully or partly. A backend path keeps the default it had (FastAPI's
    JSON 404, a closed socket)."""
    from starlette.requests import Request

    from vaf.auth.middleware import is_ui_path

    router = app.router
    fallback = router.default

    async def default(scope, receive, send):
        if scope.get("type") != "http" or not is_ui_path(scope.get("path") or "/"):
            await fallback(scope, receive, send)
            return
        response = await serve(Request(scope, receive))
        await response(scope, receive, send)

    router.default = default
