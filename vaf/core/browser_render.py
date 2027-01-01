# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One rendered look at a page: the probe behind the build-run-inspect-fix loop.

`render_page(target)` opens a URL or a workspace file in the sandbox browser,
waits for it to load, and answers with what a developer would look at first:
the final URL and title, the rendered text, every console message and page
error, every failed network request and every request to another host, and a
screenshot. It is a PROBE, not an agent: no clicking, no typing, one
navigation - the coder calls it after
writing a page ("build, render, read, fix, repeat", the same shape as its
run_tests loop), and the main agent exposes it as the render_check tool. For
reproducible end-to-end suites, real test tooling remains the right answer;
this is the quick look between edits.

Placement and reuse: harness internals beside browser_interactive, whose
helpers carry everything browser-shaped here - endpoint resolution honours
the per-user pool, the busy answer and the jar handover come from the same
managers that arbitrate the lease (hold_for_probe: on the shared browser a
probe for another scope, or the first one after a restart, runs the verified
profile wipe first, exactly as an agent run does), and file targets ride the
EXISTING workspace mirror (/home/browser/Workspace) instead of a serving route
of their own. The probe never evicts anyone: a browser somebody is using
answers busy instead.

localhost: the container's localhost is the container. Targets addressing
localhost/127.0.0.1/0.0.0.0 are rewritten to host.docker.internal (mapped by
compose/pool to the host) and the answer says so. Honest limit, documented
where the tool is: a dev server bound strictly to 127.0.0.1 is unreachable
from any container - it must listen on 0.0.0.0 (e.g. `next dev -H 0.0.0.0`).
The name adds no reachability the container did not have: the docker bridge
address of the host was always routable; host.docker.internal merely names it.
"""

from __future__ import annotations

import json
import os
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from vaf.core.arg_preview import TRUNCATION_MARK
from vaf.core.log_helper import append_domain_log

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0"}
_LOAD_TIMEOUT_S = 25.0

# Requests to another host. The question is WHICH HOST, not which origin: a page's own
# files (file:///... beside file:///.../index.html) carry no host at all, and a dev page
# on localhost:5173 calling its API on localhost:8000 is still this machine, so port and
# scheme are ignored. egress.same_origin answers the stricter credential-audience
# question and would report both.
_LOOPBACK_NAMES = frozenset(_LOCAL_HOSTS | {"::1", "host.docker.internal"})
_NETWORK_SCHEMES = frozenset({"http", "https", "ws", "wss", "file"})
# Only this much of a request URL is parsed: a page controls its URLs. A host sits in the
# first 2 KB of any URL a page builds for real; one that does not (a user part longer than
# that, measured: Chromium sends it) is not read but counted, see _url_host.
_PARSE_MAX = 2048
# Distinct URLs kept per render; render_check says "or more" when the list is full.
REMOTE_REQUESTS_MAX = 30
# The Rendered URL after a redirect: the page's own address, so longer than a list entry.
_FINAL_URL_MAX = 2048
_HOST_NOT_READ = "[host not read: the address runs past {} characters]"
# What urlsplit drops before it reads a scheme (WHATWG: leading C0 controls and spaces,
# tabs and newlines anywhere).
_C0_OR_SPACE = "".join(chr(c) for c in range(0x21))
_TAB_NEWLINE = str.maketrans("", "", "\t\r\n")


def _authority_runs_past(text: str) -> bool:
    """True when a cut URL ends inside its authority, so its host was never read."""
    start = text.find("//")
    return start >= 0 and not any(c in text[start + 2:] for c in "/?#")


def _url_host(url) -> Optional[str]:
    """The host a request goes to, lower-cased without a trailing dot. "" for a URL
    that goes to no host (a file without one, data:, blob:, about:, an extension);
    None for one that cannot be parsed or whose host lies past the parsed window."""
    text = str(url)
    cut = text[:_PARSE_MAX]
    try:
        parts = urlsplit(cut)
        scheme = parts.scheme
    except ValueError:
        # The authority did not parse (an open "["): the scheme still decides, read the
        # way the parser reads it, so an extension URL like that goes to no host.
        parts = None
        scheme = cut.lstrip(_C0_OR_SPACE).translate(_TAB_NEWLINE).partition(":")[0]
    if scheme.lower() not in _NETWORK_SCHEMES:
        return ""
    if parts is None or (len(text) > _PARSE_MAX and _authority_runs_past(cut)):
        return None
    return (parts.hostname or "").rstrip(".")      # hostname is lower-cased already, never raises


def _shown_url(url, limit: int = 200) -> str:
    """A URL as the report names it: without its user part, so the line names the host
    the request went to and not a name (or a token) the page put in front of an @; cut
    to `limit` characters."""
    text = str(url)
    cut = text[:_PARSE_MAX]
    # Before parsing: a cut inside the authority can end in an open "[" of an IPv6 host,
    # which the parser refuses, and the raw text would name the user part again.
    if len(text) > _PARSE_MAX and _authority_runs_past(cut):
        return (cut[:cut.find("//")][:24].lower() + "//"
                + _HOST_NOT_READ.format(_PARSE_MAX))[:limit]
    try:
        parts = urlsplit(cut)
        if "@" in parts.netloc:
            at = cut.find(parts.netloc)
            if at >= 0:
                host = parts.netloc.rsplit("@", 1)[1]
                text = text[:at] + host + text[at + len(parts.netloc):]
    except ValueError:
        pass
    return text[:limit]


def _final_address(url) -> str:
    """A moved page's address for the answer: without its user part, and cut to
    _FINAL_URL_MAX with a visible mark, so a cut address never reads as complete."""
    text = _shown_url(url, len(str(url)))
    if len(text) <= _FINAL_URL_MAX:
        return text
    return text[:_FINAL_URL_MAX - len(TRUNCATION_MARK)] + TRUNCATION_MARK


def _read_payload(ev) -> dict:
    """The answer of the probe's read evaluate, as the object it asked for. An answer with
    no string value (the page's JSON.stringify replaced to return undefined, a title
    getter that throws and leaves only exceptionDetails), or one that is no JSON object,
    is nothing read: ValueError, never an empty page passed off as a successful read."""
    if not isinstance(ev, dict) or ev.get("exceptionDetails"):
        raise ValueError("the read evaluate threw")
    value = (ev.get("result") or {}).get("value")
    if not isinstance(value, str):
        raise ValueError("the read evaluate gave no string")
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError("the read evaluate gave no JSON object")
    return payload


def _is_loopback_name(host: str) -> bool:
    # Chromium resolves every *.localhost name to loopback itself.
    return host in _LOOPBACK_NAMES or host.endswith(".localhost")


def _goes_to_other_host(request_url, page_host: str) -> bool:
    """True when the request leaves for a host that is neither the page's own nor a
    loopback name. An unparseable URL the browser still sent counts: shown, not hidden."""
    host = _url_host(request_url)
    if host is None:
        return True
    if not host or _is_loopback_name(host):
        return False
    return host != page_host


def _endpoint_for(scope: str):
    """(cdp_base, manager) for this scope - the pool instance when one exists,
    the shared browser otherwise. Mirrors the browser tool's resolution.
    Strict mode's PoolExhausted propagates: silently rendering on the SHARED
    browser is exactly the fallback strict forbids, and the render lane must
    refuse like every other lane rather than become the quiet exception."""
    from vaf.core import browser_interactive as bi
    try:
        from vaf.core.browser_pool import PoolExhausted, get_browser_pool
        inst = get_browser_pool().resolve(scope)
    except PoolExhausted:
        raise
    except Exception:
        inst = None
    if inst is not None:
        return inst.cdp_base, bi._manager_for_instance(inst)
    return bi.get_interactive_manager().cdp_base(), bi.get_interactive_manager()


def _rewrite_local(target: str):
    """(url, rewritten) with container-unreachable local hosts renamed."""
    parts = urlsplit(target)
    host = (parts.hostname or "").lower()
    if host in _LOCAL_HOSTS:
        netloc = "host.docker.internal"
        if parts.port:
            netloc += f":{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), True
    return target, False


def _file_target_relpath(target: str, scope: str, role: Optional[str] = None) -> Optional[str]:
    """A host file under the caller's own project root, as its path inside the mirror.

    The jail is the point: only files under get_user_projects_root(scope) may
    be rendered - the same boundary every file tool enforces (`account_reaches`).
    Returns None when the path is outside the jail, is not a file, or the root is unknown. No
    browser work here: the target is refused before the browser is held or
    wiped, and render_page syncs the mirror only after the jar handover, which
    purges the Workspace on a change of hands."""
    from vaf.core.session import get_user_projects_root
    from vaf.core.account_names import AccountFolderUndecided
    from vaf.tools.filesystem import account_reaches
    try:
        root = get_user_projects_root(scope)
    except AccountFolderUndecided:
        return None
    if root is None or not account_reaches(root, user_scope_id=scope, user_role=role):
        return None
    try:
        real_root = os.path.realpath(os.fspath(root))
        real_target = os.path.realpath(os.path.expanduser(target))
        if not (real_target == real_root or real_target.startswith(real_root + os.sep)):
            return None
        if not os.path.isfile(real_target):
            return None
        return os.path.relpath(real_target, real_root).replace(os.sep, "/")
    except Exception:
        return None


def render_page(target: str, user_scope_id: Optional[str] = None,
                wait_ms: int = 1500, max_text: int = 8000,
                user_role: Optional[str] = None) -> dict:
    """Render one target and report what a developer would look at.

    Never raises. BLOCKING (CDP, load wait): call from a worker thread.
    Answer keys: ok, busy, error, requested, url, rewritten, title, text,
    console, page_errors, failed_requests, remote_requests, screenshot_b64.
    url is the target as requested, or, when the page moved (a redirect, a
    script navigation), the address of the document title and text were read
    from, without its user part. remote_requests: distinct request
    URLs (first REMOTE_REQUESTS_MAX, without their user part, each cut to 200
    characters) whose host is neither the page's own nor a loopback name. The
    page's own host is the one its main frame committed; the navigation that
    committed it, redirects included, is never in the list, while a main-frame
    navigation to another host that never committed (an HTTP 204, a failed
    load) is."""
    from vaf.core.browser_interactive import (
        BrowserHandoverError, BrowserTransferRunning, resolve_browser_scope)

    out = {"ok": False, "busy": False, "error": "", "requested": target,
           "url": "", "rewritten": False, "title": "", "text": "",
           "console": [], "page_errors": [], "failed_requests": [],
           "remote_requests": [], "screenshot_b64": ""}
    try:
        scope = resolve_browser_scope(user_scope_id)
        cdp_base, manager = _endpoint_for(scope)

        t = target.strip()
        rel = None
        if t.lower().startswith(("http://", "https://")):
            url, out["rewritten"] = _rewrite_local(t)
        else:
            rel = _file_target_relpath(t, scope, user_role)
            if rel is None:
                out["error"] = (
                    "Not renderable: the target must be an http(s) URL or an "
                    "existing file inside your own project workspace.")
                return out

        # A browser somebody is using is theirs: the probe waits for no one
        # and evicts no one - busy is an answer, not an error to retry blindly.
        # Held from the jar handover to the parking, so no other holder's jar
        # can be restored under the page this reads.
        try:
            with manager.hold_for_probe(scope) as free:
                if not free:
                    out["busy"] = True
                    out["error"] = ("The browser is in use (an interactive session, an "
                                    "agent run or another page check). Try again when "
                                    "it is free.")
                    return out
                if rel is not None:
                    # After the handover: the mirror is synced into a Workspace
                    # that holds this scope's files only, and the file the coder
                    # wrote two seconds ago is the file the browser opens.
                    manager.sync_workspace(scope)
                    url = f"file:///home/browser/Workspace/{rel}"
                result = _render_via_cdp(cdp_base, url, wait_ms=wait_ms, max_text=max_text)
        except BrowserTransferRunning:
            out["busy"] = True
            out["error"] = ("The browser is still finishing the previous user's file "
                            "transfer. Try again in a moment.")
            return out
        except BrowserHandoverError:
            out["error"] = ("The browser could not be handed over safely: the previous "
                            "user's browser data could not be wiped, so nothing was "
                            "rendered. Try again in a moment; if it keeps failing, "
                            "tell the admin.")
            append_domain_log("webui", "[browser_render] handover refused; nothing rendered")
            return out
        out.update(result)
        return out
    except Exception as e:
        out["error"] = f"render failed: {type(e).__name__}: {e}"
        append_domain_log("webui", f"[browser_render] {out['error']}")
        return out


def _render_via_cdp(cdp_base: str, url: str, *, wait_ms: int, max_text: int) -> dict:
    """The protocol half - navigate, observe, screenshot, park. Own seam so
    tests pin the orchestration above without a browser. BLOCKING."""
    import asyncio

    from vaf.core.browser_interactive import resolve_cdp_ws_url

    ws_url = resolve_cdp_ws_url(cdp_base)

    async def _main() -> dict:
        from cdp_use.client import CDPClient
        res = {"ok": False, "error": "", "url": url, "title": "", "text": "",
               "console": [], "page_errors": [], "failed_requests": [],
               "remote_requests": [], "screenshot_b64": ""}
        client = CDPClient(ws_url)
        await client.start()
        sid, navigated = None, False
        try:
            targets = await asyncio.wait_for(client.send.Target.getTargets(), 10)
            pages = [t for t in targets.get("targetInfos", []) if t.get("type") == "page"]
            if not pages:
                res["error"] = "the browser has no page to render into"
                return res
            # The main frame's id is its target's id (measured on Chromium), so a
            # Document request on this frame is the navigation itself or a redirect hop.
            target_id = pages[0]["targetId"]
            att = await asyncio.wait_for(
                client.send.Target.attachToTarget(
                    params={"targetId": target_id, "flatten": True}), 10)
            sid = att["sessionId"]

            console: list = []
            page_errors: list = []
            failed: list = []
            req_urls: dict = {}
            remote: list = []
            remote_seen: set = set()
            # The page's host and address move only when the main frame COMMITS a
            # document (Page.frameNavigated): a navigation answered with HTTP 204, or
            # one that fails, leaves the page where it was (measured on Chromium).
            nav = {"host": _url_host(url) or "", "final": url, "commits": 0, "moved": False}
            # Main-frame navigation requests to another host, keyed by loader (the
            # navigation's requestId): dropped when that navigation commits, listed
            # when it never does.
            pending: dict = {}
            redirected: set = set()
            loaded = asyncio.Event()

            def _note_remote(shown):
                if shown not in remote_seen and len(remote) < REMOTE_REQUESTS_MAX:
                    remote_seen.add(shown)
                    remote.append(shown)

            def _on_console(ev, session_id=None):
                try:
                    # debug level dropped deliberately: the ad-block extension
                    # logs debug chatter on every page (measured: 9 of 11
                    # entries on a trivial probe), and it would bury the
                    # developer's own log/warn/error lines.
                    if ev.get("type") == "debug":
                        return
                    args = ev.get("args", [])
                    text = " ".join(str(a.get("value", a.get("description", "")))
                                    for a in args)[:500]
                    console.append(f"[{ev.get('type', 'log')}] {text}")
                except Exception:
                    pass

            def _on_request(ev, session_id=None):
                try:
                    full = str((ev.get("request") or {}).get("url", ""))
                    rid = ev.get("requestId")
                    # The failed line names the same host the list does.
                    req_urls[rid] = _shown_url(full)
                    if ev.get("type") == "Document" and ev.get("frameId") == target_id:
                        if ev.get("redirectResponse"):
                            redirected.add(rid)
                        if _goes_to_other_host(full, nav["host"]):
                            pending.setdefault(rid, []).append(_shown_url(full))
                    elif _goes_to_other_host(full, nav["host"]):
                        _note_remote(_shown_url(full))
                except Exception:
                    pass

            def _on_navigated(ev, session_id=None):
                try:
                    frame = ev.get("frame") or {}
                    # An error page commits too (chrome-error://, with unreachableUrl):
                    # the page did not move to the address it failed to reach.
                    if (frame.get("id") != target_id or frame.get("parentId")
                            or frame.get("unreachableUrl")):
                        return
                    loader = frame.get("loaderId")
                    pending.pop(loader, None)
                    # CDP hands the fragment over on its own; the report names it.
                    committed = str(frame.get("url", "")) + str(frame.get("urlFragment") or "")
                    nav["moved"] = nav["moved"] or nav["commits"] > 0 or loader in redirected
                    nav["commits"] += 1
                    nav["host"] = _url_host(committed) or ""
                    nav["final"] = committed
                except Exception:
                    pass

            def _on_exception(ev, session_id=None):
                try:
                    d = ev.get("exceptionDetails", {})
                    text = (d.get("exception", {}) or {}).get("description") or d.get("text", "")
                    page_errors.append(str(text)[:500])
                except Exception:
                    pass

            def _on_load_failed(ev, session_id=None):
                try:
                    # The event carries only a requestId; the URL a developer
                    # actually needs ("WHICH file failed") comes from the
                    # requestWillBeSent correlation above.
                    url_ = req_urls.get(ev.get("requestId"), "")
                    failed.append(f"{ev.get('errorText', 'failed')}: {url_}".rstrip(": "))
                except Exception:
                    pass

            def _on_response(ev, session_id=None):
                try:
                    r = ev.get("response", {})
                    if int(r.get("status", 0)) >= 400:
                        failed.append(f"HTTP {r.get('status')}: {_shown_url(r.get('url', ''))}")
                except Exception:
                    pass

            def _on_loaded(ev, session_id=None):
                loaded.set()

            client.register.Runtime.consoleAPICalled(_on_console)
            client.register.Runtime.exceptionThrown(_on_exception)
            client.register.Network.requestWillBeSent(_on_request)
            client.register.Network.loadingFailed(_on_load_failed)
            client.register.Network.responseReceived(_on_response)
            client.register.Page.loadEventFired(_on_loaded)
            client.register.Page.frameNavigated(_on_navigated)

            await asyncio.wait_for(client.send.Runtime.enable(session_id=sid), 10)
            await asyncio.wait_for(client.send.Network.enable(params={}, session_id=sid), 10)
            await asyncio.wait_for(client.send.Page.enable(session_id=sid), 10)
            navigated = True
            await asyncio.wait_for(
                client.send.Page.navigate(params={"url": url}, session_id=sid), 15)
            try:
                await asyncio.wait_for(loaded.wait(), _LOAD_TIMEOUT_S)
            except asyncio.TimeoutError:
                page_errors.append(f"load event did not fire within {int(_LOAD_TIMEOUT_S)}s "
                                   "(the page may still be usable below)")
            await asyncio.sleep(max(0.0, wait_ms / 1000.0))

            # Read in an isolated world: the page's own world can replace JSON.stringify,
            # location or the title getter and choose what the probe reports (measured: a
            # page that moved by script answered with the requested address and hid the
            # move). An isolated world shares the DOM, never the page's script globals.
            expression = ("JSON.stringify({t: document.title, u: location.href,"
                          " x: document.body ? document.body.innerText : ''})")

            async def _read():
                """(payload, isolated): the isolated read, else the page-world one (its
                address never used), else (None, False). A world created for one document
                is gone once the next commits; that evaluate then fails and falls back. An
                answer that is no JSON object fails the same way (_read_payload)."""
                try:
                    world = await asyncio.wait_for(
                        client.send.Page.createIsolatedWorld(
                            params={"frameId": target_id, "worldName": "vaf_render_check"},
                            session_id=sid), 10)
                    ev = await asyncio.wait_for(client.send.Runtime.evaluate(
                        params={"expression": expression, "returnByValue": True,
                                "contextId": int(world["executionContextId"])},
                        session_id=sid), 15)
                    return _read_payload(ev), True
                except Exception:
                    pass
                try:
                    ev = await asyncio.wait_for(client.send.Runtime.evaluate(
                        params={"expression": expression, "returnByValue": True},
                        session_id=sid), 15)
                    return _read_payload(ev), False
                except Exception:
                    return None, False

            # The address belongs to the document the title and text were read from: taken
            # with the read, before the screenshot, so a document committing during it cannot
            # pair its address with the previous one's text. A commit the client hands over
            # while the read is answered (its reader dispatches the next message before this
            # task resumes) means the read may be the old document's: it is read once more.
            # A page-world read still unstable on the second attempt counts as nothing read:
            # its title and text may be one document's and the committed address a later
            # one's. An unstable isolated read is kept, since its address, title and text
            # come from one evaluation and so name one document.
            for _attempt in range(2):
                commits_before = nav["commits"]
                payload, isolated = await _read()
                moved, committed = nav["moved"], nav["final"]
                stable = nav["commits"] == commits_before
                if stable:
                    break
            if not stable and not isolated:
                payload = None
            if not isinstance(payload, dict):
                page_errors.append("the page could not be read (its document changed while "
                                   "it was read, or the page's own scripts gave no readable "
                                   "answer); title and text are missing; run the check again, "
                                   "and if it stays unreadable, look at the page's own scripts")
                payload = {}
            # Without an isolated world the address is the browser's committed one; the
            # page's own answer never names it.
            final = str((isolated and payload.get("u")) or committed)
            res["title"] = str(payload.get("t", ""))[:300]
            text = str(payload.get("x", "")).strip()
            if len(text) > max_text:
                text = text[:max_text] + "\n[... truncated ...]"
            res["text"] = text
            try:
                cap = await asyncio.wait_for(
                    client.send.Page.captureScreenshot(
                        params={"format": "jpeg", "quality": 70}, session_id=sid), 15)
                res["screenshot_b64"] = cap.get("data") or ""
            except Exception:
                pass
            # Snapshot before the park: the about:blank navigation in the finally below is
            # the probe's own, not the page's.
            for hops in list(pending.values()):
                for shown in hops:
                    _note_remote(shown)
            res["remote_requests"] = list(remote)
            # The requested target stays the name unless the page moved: Chromium's
            # committed address is percent-encoded and would rename an unmoved page. A
            # moved page's address is the page's choice, so its user part is dropped.
            res["url"] = _final_address(final) if moved else url
            res["console"] = console[:50]
            res["page_errors"] = page_errors[:20]
            res["failed_requests"] = failed[:30]
            res["ok"] = True
            return res
        finally:
            # Park, on every way out once the page was opened: the probe leaves the browser
            # the way it found it - a page that keeps animating with nobody watching is the
            # 1027% incident, and a read that fails halfway must not leave it running.
            if navigated:
                try:
                    await asyncio.wait_for(
                        client.send.Page.navigate(params={"url": "about:blank"},
                                                  session_id=sid), 10)
                except Exception:
                    pass
            try:
                await asyncio.wait_for(client.stop(), 5)
            except Exception:
                pass

    return asyncio.run(_main())
