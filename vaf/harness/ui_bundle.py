# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web interface, served by VAF's own web server from a folder of built files.

The web interface is a static export of ``web/`` (``next build`` with ``output: 'export'``
writes ``web/out``): HTML pages, the client payloads Next.js fetches on navigation
(``<page>.txt``) and the assets under ``/_next/static``. Every instance of the web server
(8001 and the internal 8005 channel) serves it on every path that is not one of
the backend's own (``vaf.auth.middleware.BACKEND_PATHS``), so the API, the sockets and the pages
share one address and there is no second server process. :func:`install` hangs the handler in
as the router's default, the place Starlette goes when no route matched, so a backend route
always wins and a wrong method on one keeps its 405.

Which folder (:func:`current_bundle`): ``web_ui_dir`` when it names a usable folder (``vaf
server ui set``), else VAF's own. VAF's own depends on the layout VAF runs from, never on which
folder happens to exist (:func:`own_bundle_dir`): a source tree (``vaf/version.py`` and
``requirements.txt`` at its root, ``vaf.core.update_check.is_source_tree``, and the web sources
``web/package.json`` that ``web/out`` is built from) serves ``web/out``; a pip install serves
``vaf/web_ui`` inside the package (:data:`PACKAGED_BUNDLE_DIR`), which the release stages into
the wheel (``scripts/stage_web_ui.py``) and which is never built. So a staged ``vaf/web_ui`` in
a checkout is never served, and a pip install never reads ``site-packages/web/out``, a folder
every installed distribution shares. Asked on every request and checked once per value (a
refused one again after a few seconds), so a change applies at the next page load without a
restart. A folder is refused when it is not absolute, has no ``index.html`` inside it, lies in
VAF's state (any row, the ones the agent may read included) or in the projects folder, or is or
CONTAINS a state root, the projects folder, the home directory or the checkout (in a pip
install: the installation folder; everything in the folder is served, see below).

There is no server process of the web interface any more, so there is no port record either:
``~/.vaf/web_port``, which that process wrote, is left unused by older installs.

VAF's own folder missing in a source tree (a fresh checkout, right after ``vaf update``): the
process that starts the services builds it once (:func:`start_build_if_missing`, a lock keeps it
to one build per process; a page that finds it unbuilt while nothing builds it starts the same
one), and pages answer 503 with the startup splash until it is there. A pip install has no
``web/`` to build from: a package without the folder (a wheel built from a checkout without
staging) answers 503 with what to install instead, logs that once per process, and nothing is
built. A custom folder is never built, but VAF's own is built beside one that has no sign-in
page. The 503 pages name folders, the build log and commands only to this machine.

VAF's sign-in page beside a custom folder (:func:`sign_in_root`): a custom folder without a
``login.html`` gets VAF's, so an interface of one's own needs no sign-in, no second factor and
no first-run setup of its own. For such a folder the paths of :data:`LENT_PATHS` and the files
below ``/_next/static/`` come from VAF's own folder when the custom one has no such file; the
custom folder always wins, and nothing else of VAF's folder is reachable. A folder with its own
``login.html`` keeps that one and gets nothing of VAF's.

What a request gets (:func:`resolve`): ``/`` is ``index.html``; a path ending in ``/`` is
redirected (308) to the path without it; else the exact file, else ``<path>.html``, else
``404.html`` with 404. Every path goes through ``vaf.contained_path``, a component that starts
with a dot is refused, the file must be a regular file inside the folder after every link is
resolved. Only GET and HEAD.

What every page gets:
- the page gate (:func:`_gate`), when there is a sign-in page to go to, the folder's own or
  VAF's beside it: without a valid session a page redirects to ``/login`` (``next=`` the page,
  ``reason=ended`` and the cookie deleted when one was there but no longer stands), and
  ``/login`` with a valid session redirects to ``/``. Valid is what the API asks: an access
  token, its second factor given, its account and session standing
  (``vaf.auth.middleware.token_account_stands``). The client payloads, the assets and the 404
  page pass ungated: they hold no data, and the API and ``/ws`` stay the authority. With VAF's own folder missing there is no page to send anybody to, so a
  custom folder is served without the gate until it is there: a missing build never locks
  anybody out of their interface.
- a fresh nonce on every ``<script`` start tag and every script-loading ``<link>`` and the
  report-only script policy (:func:`report_only_policy`) naming it.
- ``Cache-Control: no-store``. Assets under ``/_next/static`` of VAF's own export are named by
  their content and cached for a year; everything else is revalidated (``no-cache`` with an
  ETag per folder, file version and encoding).
- gzip when the browser accepts it, for the text and uncompressed binary types in
  `_COMPRESSIBLE`; a bounded in-process cache keeps the compressed assets
  (:data:`GZIP_CACHE_MAX_BYTES`).
The page security headers (no Permissions-Policy, which would switch off the microphone the
web interface's voice input needs) are set by ``_SecurityHeadersMiddleware`` in
vaf/harness/web_server.py from :data:`PAGE_SECURITY_HEADERS`.

NAMED BOUNDARIES.
- Everything in the folder is served, without a sign-in, to every client the admission lets
  in (with Local Network on, the admitted networks): only the pages are gated. That is why a
  folder that is or contains a state root is refused, and why dot files are never served.
- Case: the protected folders are compared as resolved paths, case-exact on Linux, in any
  letter case on Windows and macOS (``data_stores.one_name``). Not measured on a real Mac.
- A single-page app that routes on the client gets ``404.html`` (or a plain 404) for a deep
  link, not its ``index.html``: the resolution follows the shape of a static export.
- The page gate is the fifth reader of an access token (the HTTP middleware, the two socket
  lanes, the A2A room door, this). It asks the same three questions in the same order and
  answers with a redirect where the others answer 401, 403 or a close code; a shared reader
  that returned only "payload or None" would erase those differences. A shared reader for
  all five is the open follow-up.
"""

from __future__ import annotations

import gzip
import logging
import os
import platform
import re
import secrets
import subprocess
import threading
import zlib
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
    ".ttf": "font/ttf",
    ".mp3": "audio/mpeg",
    ".wasm": "application/wasm",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"
# TrueType is stored uncompressed (the code editor's icon font: 140,956 bytes, 69,044 gzipped,
# measured); woff and woff2 are compressed formats already and gain nothing.
_COMPRESSIBLE = frozenset({".html", ".js", ".mjs", ".css", ".txt", ".json", ".map",
                           ".webmanifest", ".svg", ".wasm", ".ttf"})

# The compressed assets kept in memory, at most this many bytes in all (oldest dropped first).
GZIP_CACHE_MAX_BYTES = 64 * 1024 * 1024

IMMUTABLE_PREFIX = "/_next/static/"

# What VAF's own folder serves beside a custom folder that has no sign-in page, with the files
# below IMMUTABLE_PREFIX: the sign-in page and the two pictures it shows (measured: a complete
# sign-in asks for nothing else). Exact paths, compared with the decoded path as it arrived.
LENT_PATHS = frozenset({"/login", "/logo.png", "/icon.png"})

# A page larger than this gets its nonce in a worker thread (the exported pages are about 10 KB).
INLINE_NONCE_MAX_BYTES = 64 * 1024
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

# The pieces of HTML's tokenizer insert_nonce reads a page with. HTML's whitespace is tab, line
# feed, form feed, carriage return and space; a vertical tab is not one (bytes' own \s and
# split() count it). Each pattern is a run of one class, a literal or a lookahead of one
# character, so a match or a miss costs at most one pass over the run it looks at.
_HTML_SPACE = re.compile(rb"[\t\n\f\r ]+")
_TAG_NAME = re.compile(rb"[a-zA-Z][^\t\n\f\r />]*")
_BEFORE_ATTRIBUTE = re.compile(rb"[\t\n\f\r /]*")
_ATTRIBUTE_NAME = re.compile(rb"[^\t\n\f\r />][^\t\n\f\r /=>]*")
_EQUALS = re.compile(rb"[\t\n\f\r ]*=[\t\n\f\r ]*")
_UNQUOTED_VALUE = re.compile(rb"[^\t\n\f\r >]+")
_COMMENT_ABRUPT_END = re.compile(rb"-?>")
_COMMENT_END = re.compile(rb"--!?>")
# Elements whose content is text up to their own end tag (`</name` followed by whitespace, `/`
# or `>`, so `</scripture>` ends nothing): script, the raw text elements, noscript (a browser
# runs scripts) and the escapable raw text ones. After plaintext everything is text.
_TEXT_ELEMENTS = {
    name: re.compile(rb"</" + name + rb"(?=[\t\n\f\r />])", re.IGNORECASE)
    for name in (b"script", b"style", b"xmp", b"iframe", b"noembed", b"noframes", b"noscript",
                 b"textarea", b"title")
}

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


# The nonce's alphabet: base64url, which CSP's nonce-source accepts. It holds no quote, `<`,
# `>`, `&` or `/`, so insert_nonce can write the attribute unquoted.
_NONCE_ALPHABET = re.compile(r"[A-Za-z0-9_-]+")


def new_nonce() -> str:
    """A fresh, unguessable nonce for one page: 16 random bytes, base64url."""
    return secrets.token_urlsafe(16)


def _link_loads_script(attributes: list) -> bool:
    """Whether a ``<link`` with these ``(name, value)`` attributes loads a script: ``as`` is
    ``script``, or ``rel`` lists ``modulepreload`` among its tokens (ASCII case-insensitive,
    tokens split on HTML whitespace). The first of two same-named attributes counts, as in a
    browser. Under 'strict-dynamic' such a link without the nonce is a violation (Next.js writes
    a preload as script per page)."""
    seen = {}
    for name, value in attributes:
        seen.setdefault(name, value)
    if seen.get(b"as", b"").lower() == b"script":
        return True
    return b"modulepreload" in _HTML_SPACE.split(seen.get(b"rel", b"").lower())


def _read_tag(page: bytes, pos: int):
    """The attributes of the tag whose name ends at ``pos``, read as HTML's tokenizer reads
    them, and the index of the tag's ``>``: ``(end, [(name, value), ...])``, with ``end``
    -1 for a tag the page ends inside of. A ``>`` or ``<`` inside a quoted value is part of the
    value; a ``/`` ends an attribute name as whitespace does; a name may start with ``=``
    (``<link =x as=script>`` holds ``=x`` and ``as``). Names are ASCII lowercased, values
    are kept as written (character references are not decoded)."""
    attributes = []
    size = len(page)
    while True:
        pos = _BEFORE_ATTRIBUTE.match(page, pos).end()
        if pos >= size:
            return -1, attributes
        if page[pos] == 0x3E:                                   # >
            return pos, attributes
        named = _ATTRIBUTE_NAME.match(page, pos)
        name, pos = named.group().lower(), named.end()
        equals = _EQUALS.match(page, pos)
        if equals is None:
            attributes.append((name, b""))
            continue
        pos = equals.end()
        if pos >= size:
            return -1, attributes
        first = page[pos]
        if first in (0x22, 0x27):                               # " or '
            close = page.find(page[pos:pos + 1], pos + 1)
            if close < 0:
                return -1, attributes
            attributes.append((name, page[pos + 1:close]))
            pos = close + 1
        elif first == 0x3E:                                     # > right after =
            attributes.append((name, b""))
            return pos, attributes
        else:
            value = _UNQUOTED_VALUE.match(page, pos)
            attributes.append((name, value.group()))
            pos = value.end()


def insert_nonce(page: bytes, nonce: str) -> bytes:
    """``page`` with `` nonce=<nonce> `` right after the tag name of every ``<script`` start
    tag and of every ``<link`` that loads a script (preload as script, modulepreload). A tag
    whose name is followed by ``/`` (``<script/``, ``<link/``) is never stamped, see below.

    The page is read as HTML's tokenizer reads it, so only what a browser takes for such a
    start tag is stamped: never a ``<script`` inside a comment, inside another tag's quoted
    attribute value (``<div title="<script>">``) or inside the text of a script, style,
    textarea, title or another element whose content is text. On the exported pages the tags
    it stamps are exactly the ones html.parser reports.

    Linear in the page: one pass that only moves forward, every byte looked at a bounded number
    of times. A construct the page ends inside of (a tag, a quoted value, a comment, a script
    without its end tag) ends the scan and the rest is copied as it is: a browser makes no tag
    of it either.

    The stamp is written unquoted with a space on both sides, and the nonce is base64url
    (``new_nonce``): it holds no quote, ``<``, ``>``, ``&`` or ``/``. It is written only where
    the tag name ends at ``>``, or at HTML whitespace whose next other byte is not ``=``. A
    browser that reads the name there as an attribute name or an unquoted value ends it at
    the same place, and reads what follows the stamp as it would without it. So wherever a
    boundary below puts the stamp, a browser reads it as text (a comment, CDATA, a quoted
    value, an element's text) or as one more attribute of a tag it reads there; what follows
    keeps the role it had, and no element, script or event handler is added.

    Two shapes miss their nonce instead, which Next.js and React never write:
    - ``<script/``: inside an unquoted value a browser reads the ``/`` as part of the value,
      so the stamp's space would end the value early and turn what follows the ``/`` into
      attributes, event handlers included (measured in Chromium: ``<svg><style><img
      x="</style>" src=x title=<script/onerror=evil()>`` ran evil() once after stamping, never
      before). Placing the stamp before the tag's ``>`` instead would split a ``]]>`` or
      ``-->`` a browser reads there (``<script/]]>``);
    - ``<script =``: where a browser reads ``<script`` as an attribute name, the ``=`` after
      the whitespace gives that name its value, while after the stamp it starts an attribute
      of its own and the words after it become attributes too (measured in Chromium:
      ``<svg><style><img x="</style>" src=x <script = onerror=evil()>`` ran evil() once after
      stamping, never before). ``=`` is the one byte the two states read differently.

    Named boundaries, where this reading and a browser's differ:
    - character references in ``as`` and ``rel`` are not decoded (``as="&#115;cript"``): the
      link misses its nonce;
    - a script's text ends at the first ``</script``, also where a browser reads on (the
      ``<!--<script>`` escape and its double-escaped state, ``"<!--<script></script>"`` in a
      string): the script itself is stamped, and a ``<script`` further on in its text gets a
      stamp a browser reads as script text;
    - SVG and MathML content is read as HTML, so an SVG ``style`` or ``title`` is taken for
      text where a browser reads markup, and CDATA sections are not known: a tag inside them
      can miss its nonce, a stamp can land in text, and a tag a browser reads there can get
      the nonce attribute (measured in Chromium: ``<svg><style><script a="</style>"<script>``
      gives the SVG script one)."""
    if not _NONCE_ALPHABET.fullmatch(nonce):
        raise ValueError("the nonce must be base64url, so it can stand unquoted")
    attribute = b" nonce=" + nonce.encode("ascii") + b" "
    out = []
    copied = 0
    pos = 0
    size = len(page)
    while True:
        lt = page.find(b"<", pos)
        if lt < 0 or lt + 1 >= size:
            break
        after = page[lt + 1]
        if after < 0x80 and chr(after).isalpha():               # a start tag
            named = _TAG_NAME.match(page, lt + 1)
            name, name_end = named.group().lower(), named.end()
            end, attributes = _read_tag(page, name_end)
            if end < 0:
                break
            # The name ends at `>`, or at whitespace not followed by `=`: see above.
            spaced = _HTML_SPACE.match(page, name_end)
            fits = page[spaced.end()] != 0x3D if spaced else page[name_end] == 0x3E
            if fits and (
                    name == b"script" or (name == b"link" and _link_loads_script(attributes))):
                out.append(page[copied:name_end])
                out.append(attribute)
                copied = name_end
            pos = end + 1
            if name == b"plaintext":
                break
            text_end = _TEXT_ELEMENTS.get(name)
            if text_end is not None:
                closing = text_end.search(page, pos)
                if closing is None:
                    break
                pos = closing.start()                           # read next as the end tag
            continue
        if after == 0x2F:                                       # </
            name_start = page[lt + 2:lt + 3]
            if name_start.isalpha() and name_start.isascii():
                end, _attributes = _read_tag(page, _TAG_NAME.match(page, lt + 2).end())
                if end < 0:
                    break
                pos = end + 1
            elif name_start == b">":
                pos = lt + 3
            else:                                               # a bogus comment
                end = page.find(b">", lt + 2)
                if end < 0:
                    break
                pos = end + 1
            continue
        if page.startswith(b"<!--", lt):
            closing = (_COMMENT_ABRUPT_END.match(page, lt + 4)
                       or _COMMENT_END.search(page, lt + 4))
            if closing is None:
                break
            pos = closing.end()
            continue
        if after in (0x21, 0x3F):                               # <! or <?: up to the next >
            end = page.find(b">", lt + 2)
            if end < 0:
                break
            pos = end + 1
            continue
        pos = lt + 1                                            # a < that starts nothing
    out.append(page[copied:])
    return b"".join(out)


# ---------------------------------------------------------------------------
# Which folder
# ---------------------------------------------------------------------------

# VAF's own web interface in a pip install: the release copies the static export here before
# it builds the wheel (scripts/stage_web_ui.py, the package-data entry in pyproject.toml).
PACKAGED_BUNDLE_DIR = Path(__file__).resolve().parents[1] / "web_ui"


def checkout_root() -> Path:
    """The folder that holds ``vaf/``: the checkout in a source tree, site-packages (or the
    ``--target`` folder) in a pip install."""
    return Path(__file__).resolve().parents[2]


def web_dir() -> Path:
    return checkout_root() / "web"


def is_packaged_install() -> bool:
    """True when VAF runs from a pip install, not from a source tree: the updater's probe
    (``workspace_guard.is_vaf_checkout``), and the web sources that ``web/out`` is built from.
    The second file keeps a pip install a pip install when another distribution drops a
    ``requirements.txt`` at the top of site-packages."""
    from vaf.core.workspace_guard import is_vaf_checkout
    return not is_vaf_checkout(checkout_root())


def own_bundle_dir() -> Path:
    """VAF's own build: ``web/out``, where ``next build`` writes the static export, in a source
    tree; the folder the release ships inside the package in a pip install."""
    if is_packaged_install():
        return PACKAGED_BUNDLE_DIR
    return web_dir() / "out"


def _protected_roots() -> list:
    """(words, folder, inside_too) for the folders a custom bundle may neither be nor
    contain: the home folder, the checkout, VAF's state roots (the app folder, ~/.vaf, the
    data and the config folder) and the projects folder. ``inside_too``: a folder inside it
    is refused as well. The projects folder holds every account's project trees, which each
    account's agent writes, so a page from there would run that agent's script with every
    account's cookie. The state roots are refused inside by ``in_state_roots`` already."""
    own_root = "VAF's installation folder" if is_packaged_install() else "VAF's checkout"
    found = [("your home folder", Path.home(), False), (own_root, checkout_root(), False)]
    try:
        from vaf.core.data_stores import roots
        named = roots()
        for name, words, inside in (("app", "VAF's app folder", False),
                                    ("vaf", "VAF's state folder", False),
                                    ("data", "VAF's data folder", False),
                                    ("config", "VAF's config folder", False),
                                    ("projects", "the projects folder", True)):
            if name in named:
                found.append((words, named[name], inside))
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
    from vaf.core.data_stores import in_state_roots, one_name
    try:
        named = Path(one_name(resolved))
    except ValueError:
        return "it is not named by its path"
    if named.parent == named:
        return "it is the root of the file system"
    for words, root, inside_too in _protected_roots():
        try:
            root_resolved = Path(root).resolve()
            root_named = Path(one_name(root_resolved))
        except (OSError, RuntimeError, ValueError):
            continue
        if root_named == named:
            return f"it is {words}, whose files it would serve"
        if _inside(root_named, named):
            return f"it contains {words} ({root_resolved}), whose files it would serve"
        if inside_too and _inside(named, root_named):
            return (f"it lies inside {words}, which every account's agent writes to, so its "
                    "pages would run with every account's sign-in")
    # The state roots alone: is_vaf_state's read mode lets the rows through that the agent's
    # file tools may read (skills, workflows, custom tools), and a folder there would be served
    # to every admitted device without a sign-in; its write mode answers True for the very
    # folder that is set, which would refuse it to the server.
    if in_state_roots(resolved):
        return "it lies inside VAF's own state"
    # The entry page by the rule that serves it: a regular file inside the folder.
    if _regular_file_inside(resolved, resolved, "index.html") is None:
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
# How long a refusal is kept before the folder is checked again: a folder that was not built
# yet when it was first named is served once it is, without a restart. An accepted folder is
# kept for the configured value; the request path re-checks containment on every file.
REFUSAL_RECHECK_S = 5.0


def current_bundle(*, quiet: bool = False) -> Bundle:
    """The folder served now. An accepted value is checked once; a refused one again after
    REFUSAL_RECHECK_S, and logged when its reason changes (never with ``quiet``)."""
    import time

    from vaf.core.config import Config
    try:
        value = str(Config.get(CONFIG_KEY, "") or "").strip()
    except Exception:
        value = ""
    if not value:
        return Bundle(own_bundle_dir(), "own")
    now = time.monotonic()
    with _memo_lock:
        known = _memo.get(value)
    if known is not None:
        bundle, checked = known
        if bundle.refused is None or now - checked < REFUSAL_RECHECK_S:
            return bundle
    why = custom_dir_refusal(value)
    if why is None:
        bundle = Bundle(Path(value).resolve(), "custom", value)
    else:
        if not quiet and (known is None or known[0].refused != why):
            logger.warning("The web interface folder %s is not served (%s); VAF serves its own",
                           value, why)
        bundle = Bundle(own_bundle_dir(), "own", value, why)
    with _memo_lock:
        _memo[value] = (bundle, now)
    return bundle


def is_built(root: Path) -> bool:
    try:
        return (Path(root) / "index.html").is_file()
    except OSError:
        return False


def _has_sign_in_page(root: Path) -> bool:
    """Whether ``root`` has a ``login.html`` by the rule that serves it: a regular file inside
    the folder."""
    root = Path(root)
    try:
        return _regular_file_inside(root.resolve(), root, "login.html") is not None
    except (OSError, RuntimeError, ValueError):
        return False


_stand_in: Optional[Path] = None


def lend_sign_in_from(folder: Path) -> None:
    """Lend ``folder``'s sign-in page to a custom folder without one, instead of VAF's own, in this
    process: for the test server of interface builders (vaf/harness/ui_try.py), whose page is not
    VAF's. ``folder`` is a built folder like any other (``is_built``) with a ``login.html``."""
    global _stand_in
    _stand_in = Path(folder)


def _lending_dir() -> Path:
    return _stand_in or own_bundle_dir()


def lends_sign_in(bundle: Bundle) -> bool:
    """Whether VAF's sign-in page stands in: a custom folder without a ``login.html``."""
    return bundle.source == "custom" and not _has_sign_in_page(bundle.root)


def sign_in_root(bundle: Bundle) -> Optional[Path]:
    """The folder whose ``login.html`` a signed-out browser is sent to: the bundle's own, else
    for a custom folder VAF's, else None (VAF's is not built, or the package carries none)."""
    if _has_sign_in_page(bundle.root):
        return bundle.root
    if bundle.source == "custom":
        own = _lending_dir()
        if is_built(own) and _has_sign_in_page(own):
            return own
    return None


# ---------------------------------------------------------------------------
# Building VAF's own folder
# ---------------------------------------------------------------------------

_build_lock = threading.Lock()
_build = {"state": "idle", "cause": "", "hint": "", "log": ""}


def build_state() -> dict:
    """``{"state": idle|building|done|failed, "cause": ..., "hint": ..., "log": ...}`` of this
    process: the cause says what failed, the hint what the person at the machine can do."""
    with _build_lock:
        return dict(_build)


def start_build_if_missing() -> bool:
    """Build VAF's own folder in a thread when it is missing and VAF serves something from it:
    everything, or the sign-in page of a custom folder that has none.
    Once per process: a second call, from another instance or a later start, does nothing.
    Never in a pip install, which carries no ``web/`` to build from: its folder comes with the
    package or not at all. True when this call started the build."""
    bundle = current_bundle()
    if bundle.source != "own" and not lends_sign_in(bundle):
        return False
    root = own_bundle_dir()
    if is_built(root):
        return False
    if is_packaged_install():
        _warn_packaged_empty(root)
        return False
    with _build_lock:
        if _build["state"] != "idle":
            return False
        _build["state"] = "building"
    try:
        threading.Thread(target=_run_build, name="vaf-ui-build", daemon=True).start()
    except Exception as e:
        _finish("failed", f"the build could not be started ({e})", "Start VAF again.")
        logger.error("The web interface build could not be started: %s", e)
        return False
    return True


# What a pip install without its web interface does about it: the command a person runs on
# the VAF machine. --force-reinstall, because a wheel built from a checkout can carry the same
# version as the newest release, and pip then keeps it.
PACKAGED_REINSTALL = 'pip install -U --force-reinstall --pre "vaf[server]"'
_packaged_warned = False


def _warn_packaged_empty(root: Path) -> None:
    """Say once per process, in the server log, why a pip install serves no web interface:
    the page another device gets sends its reader there."""
    global _packaged_warned
    with _build_lock:
        if _packaged_warned:
            return
        _packaged_warned = True
    logger.warning("This VAF package carries no web interface: %s holds no index.html (a wheel "
                   "built from a source checkout carries none). Install a VAF release from PyPI "
                   "(%s), or serve your own with \"vaf server ui set <folder>\"; it then needs a "
                   "sign-in page of its own, a login.html in the folder.",
                   root, PACKAGED_REINSTALL)


def _finish(state: str, cause: str = "", hint: str = "", log_path: str = "") -> None:
    with _build_lock:
        _build.update(state=state, cause=cause, hint=hint, log=log_path)


_BUILD_LOG_HINT = ("The build log named here says why; fix that, then start VAF again, or run "
                   "\"npm run build\" in the web folder of the checkout.")
# After a failed install there are no packages to build with (the half-installed node_modules
# is removed), so "npm run build" would fail too; the next start installs them again.
_INSTALL_LOG_HINT = ("The build log named here says why; fix that, then start VAF again, which "
                     "installs the packages anew.")


def _run_build() -> None:
    """The build thread: a state that is never left at "building", whatever fails."""
    try:
        _build_web_out()
    except Exception as e:
        _finish("failed", f"the build stopped ({e})", "Start VAF again.")
        logger.exception("The web interface build stopped")


def _build_web_out() -> None:
    """``npm ci`` when ``node_modules`` is missing (``npm install`` only without a lockfile),
    then ``npm run build``. ci, not install: install rewrites package-lock.json, and a dirty
    lockfile stops every later ``vaf update`` at its dirty-tree check, so a failed ci is the
    build's failure and is never retried with install. The output lands in the dated web
    build log; a failure leaves its tail in the server log."""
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
        _finish("failed", f"{folder} holds no package.json",
                "This installation has no web folder; install VAF again.", log_path)
        return
    npm = node_runtime.find("npm")
    if not npm:
        _finish("failed", "npm was not found", "Install Node.js, which brings npm, then start "
                "VAF again.", log_path)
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
            step = ["ci"] if locked else ["install"]
            result = _run(step)
            if result.returncode != 0:
                # npm leaves a half-installed node_modules behind, and the next start would
                # take it for installed and build against it: it goes, so that start installs
                # again.
                import shutil
                modules = folder / "node_modules"
                shutil.rmtree(modules, ignore_errors=True)
                hint = _INSTALL_LOG_HINT
                if os.path.lexists(modules):
                    # A file npm left that cannot be removed: the next start would build
                    # against what is left instead of installing again.
                    hint = (f"The build log named here says why. VAF could not remove the "
                            f"half-installed folder {modules}; remove it, fix the cause, then "
                            "start VAF again, which installs the packages anew.")
                    logger.error("The half-installed %s could not be removed", modules)
                tail = _tail(result)
                logger.error("npm %s failed (exit %s)%s", step[0], result.returncode,
                             f":\n{tail}" if tail else "")
                _finish("failed", f"npm {step[0]} ended with exit code {result.returncode}",
                        hint, log_path)
                return
        logger.info("Building the web interface (npm run build)")
        result = _run(["run", "build"])
    except Exception as e:
        _finish("failed", f"npm could not be started ({e})", "Start VAF again.", log_path)
        logger.error("The web interface build could not start: %s", e)
        return
    if result.returncode != 0 or not is_built(own_bundle_dir()):
        tail = _tail(result)
        logger.error("The web interface build failed (exit %s); see %s%s", result.returncode,
                     log_path or "the web build log", f":\n{tail}" if tail else "")
        _finish("failed", f"npm run build ended with exit code {result.returncode}",
                _BUILD_LOG_HINT, log_path)
        return
    logger.info("The web interface is built")
    _finish("done", log_path=log_path)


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
    """Whether an Accept-Encoding allows gzip: its own entry decides when there is one (a
    weight of 0 refuses it), else a wildcard (RFC 9110 12.5.3)."""
    weights = {}
    for item in (header or "").split(","):
        name, _, params = item.strip().partition(";")
        name = name.strip().lower()
        if name not in ("gzip", "*") or name in weights:
            continue
        weight = 1.0
        for param in params.split(";"):
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        weights[name] = weight == weight and weight > 0     # NaN is no weight
    if "gzip" in weights:
        return weights["gzip"]
    return weights.get("*", False)


def _etag_matches(header: str, etag: str) -> bool:
    for candidate in (header or "").split(","):
        candidate = candidate.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate in (etag, "*"):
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


async def _gate(request, bundle: Bundle, url_path: str, query: str):
    """(the redirect a page answers with instead of itself, or None; clear the cookie).
    ``bundle`` is the folder the page is from."""
    if sign_in_root(bundle) is None:
        return None, False
    # By the requested path, not by the file it names: a login.html that is a link to another
    # page of the folder resolves to that page, and `/login` would redirect to itself forever.
    is_login = url_path.strip("/") in ("login", "login.html")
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
            "<meta name=\"color-scheme\" content=\"light dark\">"
            f"<title>{escape(title)}</title></head>"
            "<body style=\"font-family:sans-serif;max-width:560px;margin:3rem auto;padding:0 1rem;"
            "line-height:1.5\">"
            f"<h1 style=\"font-size:1.3rem\">{escape(title)}</h1><p>{escape(text)}</p>"
            "</body></html>")
    return Response(body, status_code=status, media_type="text/html",
                    headers={"Cache-Control": "no-store"})


# The served splash's own additions. The desktop window shows splash.html once, with its
# intro (black screen powering up); the served one reloads itself every 5 seconds, so it starts
# on the finished frame (only the nap moves), follows a dark theme (the page's `vaf_theme`, else
# the system's) and says in one line what is happening. Outside the catalogues on purpose, like
# the HTTPS door's refusal page: it shows before any of the interface exists.
SPLASH_MESSAGE = ("VAF is preparing its web interface. The first time this takes about a "
                  "minute; this page reloads by itself.")
_SPLASH_HEAD = (
    b'<meta http-equiv="refresh" content="5">\n<meta name="color-scheme" content="light dark">\n'
    b"<script>try{var t=localStorage.getItem('vaf_theme');if(t==='dark'||t==='light')"
    b"document.documentElement.classList.add(t)}catch(e){}</script>\n<style>"
    b".bg{animation:none!important;background:#eef1f5!important}"
    b".stage{animation:none!important;opacity:1!important;transform:none!important}"
    b".msg{position:fixed;left:0;right:0;top:calc(55% + 64px);margin:0;padding:0 1.5rem;"
    b"text-align:center;font:14px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;color:#4b5563}"
    b"html.dark .bg{background:#181818!important}html.dark .body{background:#e6e6e6}"
    b"html.dark .eye{background:#181818;box-shadow:none}html.dark .z{color:#9aa0aa}"
    b"html.dark .msg{color:#c9ccd1}"
    b"@media (prefers-color-scheme:dark){html:not(.light) .bg{background:#181818!important}"
    b"html:not(.light) .body{background:#e6e6e6}"
    b"html:not(.light) .eye{background:#181818;box-shadow:none}"
    b"html:not(.light) .z{color:#9aa0aa}html:not(.light) .msg{color:#c9ccd1}}"
    b"</style>\n"
)


def _splash_page():
    """503 with the startup splash, reloading itself every 5 seconds until the build is done."""
    from starlette.responses import Response
    try:
        page = _SPLASH_PATH.read_bytes()
    except OSError:
        page = b"<!DOCTYPE html><html><head><title>VAF</title></head><body></body></html>"
    page = page.replace(b"<head>", b"<head>\n" + _SPLASH_HEAD, 1)
    message = b'<p class="msg">' + SPLASH_MESSAGE.encode("ascii") + b"</p>\n"
    page = page.replace(b"</body>", message + b"</body>", 1)
    return Response(page, status_code=503, media_type="text/html",
                    headers={"Cache-Control": "no-store", "Retry-After": "5"})


# What a device that is not this machine reads instead: the folder paths and the build log name
# this machine's user and checkout, and only the person at the machine can act on them.
_ELSEWHERE = ("VAF's web interface is not available yet. Whoever runs VAF finds the reason in "
              "its log, or on this page on the VAF machine itself.")
# The same for a pip install without its web interface, where nothing will bring it by itself.
_ELSEWHERE_PACKAGED = ("This VAF installation carries no web interface. Whoever runs VAF finds "
                       "the reason and the fix in its log, or on this page on the VAF machine "
                       "itself.")


def _unavailable(bundle: Bundle, state: dict, here: bool):
    """The answer while the folder has no index.html, from one reading of the build state:
    the splash while VAF's own builds, the cause when its build failed, else which folder is
    empty. Paths and commands only for this machine (``here``)."""
    if bundle.source == "own" and is_packaged_install():
        title = "This VAF package carries no web interface"
        if not here:
            return _plain_page(503, title, _ELSEWHERE_PACKAGED)
        return _plain_page(503, title,
                           f"The folder {bundle.root} holds no index.html: this installation was "
                           "built without it (a wheel built from a source checkout carries "
                           f"none). Install a VAF release from PyPI ({PACKAGED_REINSTALL}), or "
                           "serve an interface you built with \"vaf server ui set <folder>\"; "
                           "it then needs a sign-in page of its own, a login.html in the "
                           "folder.")
    if bundle.source == "own" and state["state"] == "building":
        return _splash_page()
    if bundle.source == "own" and state["state"] == "failed":
        title = "VAF's web interface could not be built"
        if not here:
            return _plain_page(503, title, _ELSEWHERE)
        text = f"{state.get('cause') or 'The build failed'}. {state.get('hint') or ''}".strip()
        if state.get("log"):
            text += f" The build log is {state['log']}."
        return _plain_page(503, title, text)
    if bundle.source == "own":
        title = "VAF's web interface is not built"
        if not here:
            return _plain_page(503, title, _ELSEWHERE)
        return _plain_page(503, title,
                           f"The folder {bundle.root} holds no index.html. VAF builds it when it "
                           f"starts; to build it now, run \"npm run build\" in {web_dir()}.")
    title = "The web interface folder is empty"
    if not here:
        return _plain_page(503, title, _ELSEWHERE)
    return _plain_page(503, title,
                       f"The folder {bundle.root} holds no index.html any more. Build your "
                       "interface into it again, or go back to VAF's own with "
                       "\"vaf server ui reset\".")


def _from_this_machine(request) -> bool:
    from vaf.network.binding import connection_client_ip, is_localhost
    try:
        return is_localhost(connection_client_ip(request))
    except Exception:
        return False


def _read(path: Path):
    stat = path.stat()
    return path.read_bytes(), stat


def _lending(bundle: Bundle, url_path: str) -> Bundle:
    """The folder that answers ``url_path``, one of the lent paths: VAF's own when a custom
    folder without a sign-in page has no such file and VAF's has, else ``bundle``. The sign-in
    page itself is VAF's also while VAF's folder is not built, so the browser gets the splash
    or the reason instead of a 404."""
    if not lends_sign_in(bundle) or resolve(bundle.root, url_path).kind != "missing":
        return bundle
    own = Bundle(_lending_dir(), "own")
    if not is_built(own.root):
        return own if url_path == "/login" else bundle
    return own if resolve(own.root, url_path).kind == "file" else bundle


async def serve(request):
    """The answer for a path of the web interface."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import Response

    if request.method not in ("GET", "HEAD"):
        return Response("Method Not Allowed", status_code=405, media_type="text/plain",
                        headers={"Allow": "GET, HEAD"})
    # The decoded path from the scope, not request.url: Starlette builds that URL from the
    # decoded path, where a %3F turns the rest into a query.
    url_path = request.scope.get("path") or "/"
    bundle = current_bundle()
    if url_path in LENT_PATHS or url_path.startswith(IMMUTABLE_PREFIX):
        bundle = await run_in_threadpool(_lending, bundle, url_path)
    root = bundle.root
    built = is_built(root)
    if bundle.source == "own" and not built and build_state()["state"] == "idle":
        # VAF's own folder came back into use while the process runs (`vaf server ui reset`
        # after a start with a folder of one's own): build it now, once, as at a start.
        start_build_if_missing()
    state = build_state()
    if not built or (bundle.source == "own" and state["state"] == "building"):
        return _unavailable(bundle, state, _from_this_machine(request))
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
        redirect, clear_cookie = await _gate(request, bundle, url_path, query)
        if redirect is not None:
            return redirect

    try:
        body, stat = await run_in_threadpool(_read, page)
    except OSError:
        return Response("Not Found", status_code=404, media_type="text/plain")
    headers = {"Content-Type": CONTENT_TYPES.get(suffix, DEFAULT_CONTENT_TYPE)}
    compressible = suffix in _COMPRESSIBLE
    use_gzip = compressible and _accepts_gzip(request.headers.get("accept-encoding", ""))
    if compressible:
        headers["Vary"] = "Accept-Encoding"
    if is_html:
        nonce = new_nonce()
        # Linear: up to INLINE_NONCE_MAX_BYTES (64 KB) it takes about 5 ms for markup of the
        # export's shape (a tag every 26 bytes) and 23 ms at worst (a tag every 3 bytes, `<p>`
        # repeated), measured; a larger page goes to a worker thread, so the event loop that
        # carries every chat and socket never waits longer.
        if len(body) > INLINE_NONCE_MAX_BYTES:
            body = await run_in_threadpool(insert_nonce, body, nonce)
        else:
            body = insert_nonce(body, nonce)
        headers["Content-Security-Policy-Report-Only"] = report_only_policy(nonce)
        headers["Cache-Control"] = "no-store"
    else:
        # One validator per folder, file version and encoding: a folder switch or the other
        # encoding is never answered 304 with what the browser holds.
        folder = zlib.crc32(str(Path(root).resolve()).encode("utf-8", "surrogatepass"))
        etag = (f'"{folder:08x}-{stat.st_mtime_ns:x}-{stat.st_size:x}'
                f'{"-gz" if use_gzip else ""}"')
        headers["ETag"] = etag
        # A year only for VAF's own export, whose /_next/static names carry their content; a
        # folder of one's own makes no such promise and is revalidated.
        headers["Cache-Control"] = (CACHE_IMMUTABLE if bundle.source == "own"
                                    and url_path.startswith(IMMUTABLE_PREFIX) else "no-cache")
        if status == 200 and _etag_matches(request.headers.get("if-none-match", ""), etag):
            kept = {"ETag": etag, "Cache-Control": headers["Cache-Control"]}
            if compressible:
                kept["Vary"] = "Accept-Encoding"
            return Response(status_code=304, headers=kept)
    if use_gzip:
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
