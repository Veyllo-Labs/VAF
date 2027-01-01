# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's own web server serves the web interface (vaf/harness/ui_bundle.py).

The pages used to come from a Next.js server process of their own (port 3000, about 236 MB
measured), which also held the page gate (web/proxy.ts), the script nonce and the /api door
(web/app/api/[...path]/route.ts). The web interface is a static export now, and the backend
serves it on every path that is not one of its own, with the gate, a fresh nonce per page,
the page headers and gzip. Every test here runs against the real server instance
(tests/server_app.py) and a folder in the export's shape (tests/ui_bundle_fixture.py).
"""
import gzip
import html.parser
import os
import random
import re
from pathlib import Path

import jwt
import pytest
from starlette.testclient import TestClient

from server_app import shared_app
from ui_bundle_fixture import PAGE, make_bundle, use_bundle, use_custom_bundle

from vaf.harness import ui_bundle

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ("127.0.0.1", 50000)
SCOPE = "ab12cd34-0000-4000-8000-000000000001"


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = make_bundle(tmp_path / "out")
    use_bundle(monkeypatch, root)
    return root


@pytest.fixture
def client(bundle):
    return TestClient(shared_app(), client=LOCAL)


@pytest.fixture
def standing(monkeypatch):
    """Every account stands, and every session stands unless the test says it ended."""
    from vaf.auth import permissions, sessions
    state = {"session": sessions.UNKNOWN}

    async def _account(_scope):
        return ("active", "user")

    async def _session(_token, **_kw):
        return state["session"]

    monkeypatch.setattr(permissions, "account_standing_async", _account)
    monkeypatch.setattr(sessions, "session_standing_async", _session)
    return state


def _token(**kwargs):
    from vaf.auth.crypto import create_access_token
    args = {"is_2fa_verified": True}
    args.update(kwargs)
    return create_access_token("u-1", "alice", "user", SCOPE, **args)


def _cookie(token):
    return {"Cookie": f"vaf_token={token}"}


_NONCE = re.compile(r'<script nonce=([A-Za-z0-9_-]+) ')


# ── criterion 3: the page, its nonce and its headers ─────────────────────────────

def test_page_headers_and_nonce(client):
    """MUTATIONS: drop the nonce insertion; reuse one nonce for every page; let the API set's
    Permissions-Policy through on pages - red."""
    first = client.get("/login")
    assert first.status_code == 200
    assert first.headers["content-type"] == "text/html; charset=utf-8"
    nonces = _NONCE.findall(first.text)
    # Six script tags; the seventh "<script" is text inside a script and stays as it was.
    assert len(nonces) == first.text.count("<script") - 1 == 6
    assert "var tag = '<script>';" in first.text
    assert len(set(nonces)) == 1
    # The preload and the modulepreload links carry it too (strict-dynamic would report them).
    assert len(re.findall(r'<link nonce=' + re.escape(nonces[0]) + '  rel="(?:preload" as="script"|modulepreload)',
                          first.text)) == 2
    assert '<link rel="stylesheet"' in first.text
    nonce = nonces[0]
    policy = first.headers["content-security-policy-report-only"]
    assert policy == ui_bundle.report_only_policy(nonce)
    loopback = " ".join(f"{s}://{h}:*" for s in ("ws", "wss", "http", "https")
                        for h in ("127.0.0.1", "localhost"))
    assert policy == (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}' 'strict-dynamic'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
        f"connect-src 'self' {loopback}; media-src 'self' data: blob:; "
        "worker-src 'self' blob:; frame-src 'self' data: blob:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
        "report-uri /api/security/csp-report")
    assert first.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert first.headers["x-frame-options"] == "DENY"
    assert first.headers["x-content-type-options"] == "nosniff"
    assert first.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert first.headers["cache-control"] == "no-store"
    # The web interface's voice input needs the microphone in these pages.
    assert "permissions-policy" not in first.headers
    second = client.get("/login")
    assert _NONCE.findall(second.text)[0] != nonce
    # An API answer keeps the API set.
    api = client.get("/api/version")
    assert api.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"


def test_the_policy_is_the_one_the_web_build_had():
    """The policy moved from web/lib/csp.ts (deleted with the Next server); its directives
    stayed. The report path is the backend's route. MUTATION: drop 'strict-dynamic' - red."""
    policy = ui_bundle.report_only_policy("n0nce")
    assert "script-src 'self' 'nonce-n0nce' 'strict-dynamic'" in policy
    assert "'unsafe-eval'" not in policy
    assert ui_bundle.CSP_REPORT_PATH in {route.path for route in _all_routes(shared_app())}


# ── criterion 4: the page gate ────────────────────────────────────────────────────

def test_page_gate_without_a_cookie(client):
    """MUTATION: forget `next=` - red."""
    r = client.get("/", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login")
    r = client.get("/mail?x=1", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login?next=%2Fmail%3Fx%3D1")
    assert "set-cookie" not in r.headers
    assert client.get("/login").status_code == 200


def _forged():
    from vaf.auth.crypto import decode_token
    payload = decode_token(_token())
    return jwt.encode(payload, "not-the-secret-of-this-installation", algorithm="HS256")


@pytest.mark.parametrize("kind", ["expired", "forged", "pre-2fa", "ended", "garbage"])
def test_page_gate_refuses_a_cookie_that_does_not_stand(client, standing, kind):
    """A cookie that is there but does not stand: sent to the sign-in page with the reason,
    and the cookie deleted (the browser cannot delete the HttpOnly cookie itself).
    MUTATIONS: check the expiry only (forged passes); skip token_account_stands (ended passes);
    skip second_factor_done (pre-2fa passes) - red."""
    from vaf.auth import sessions
    token = {"expired": lambda: _token(expires_hours=-1), "forged": _forged,
             "pre-2fa": lambda: _token(is_2fa_verified=False),
             "ended": _token, "garbage": lambda: "a.b.c"}[kind]()
    if kind == "ended":
        standing["session"] = sessions.ENDED
    r = client.get("/", headers=_cookie(token), follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login?reason=ended")
    cleared = r.headers["set-cookie"].lower()
    assert cleared.startswith('vaf_token=""') and "max-age=0" in cleared
    r = client.get("/mail", headers=_cookie(token), follow_redirects=False)
    assert r.headers["location"] == "/login?next=%2Fmail&reason=ended"
    # The sign-in page itself is served, and drops the cookie too.
    r = client.get("/login", headers=_cookie(token), follow_redirects=False)
    assert r.status_code == 200 and "max-age=0" in r.headers["set-cookie"].lower()


def test_page_gate_with_a_valid_cookie(client, standing):
    """MUTATION: never redirect /login for a signed-in browser - red."""
    token = _token()
    r = client.get("/login", headers=_cookie(token), follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/")
    r = client.get("/", headers=_cookie(token), follow_redirects=False)
    assert r.status_code == 200 and ">index<" in r.text and "set-cookie" not in r.headers
    assert client.get("/mail", headers=_cookie(token)).status_code == 200


def test_page_gate_passes_payloads_assets_and_the_404_page(client):
    """No data in them; the API and /ws stay the authority."""
    for path in ("/mail.txt", "/login/__next._tree.txt", "/_next/static/chunks/page.js",
                 "/logo.png"):
        assert client.get(path, follow_redirects=False).status_code == 200, path
    r = client.get("/nothing-here", follow_redirects=False)
    assert r.status_code == 404 and ">404<" in r.text


def test_a_bundle_without_a_login_page_is_served_without_a_gate(tmp_path, monkeypatch):
    """A web interface of someone's own may have no sign-in page of VAF's shape: it is
    served as it is (its API calls still need a sign-in). MUTATION: gate it anyway - red."""
    use_bundle(monkeypatch, make_bundle(tmp_path / "own", login=False))
    r = TestClient(shared_app(), client=LOCAL).get("/", follow_redirects=False)
    assert r.status_code == 200 and ">index<" in r.text


# ── VAF's sign-in page beside a folder of one's own ───────────────────────────────

@pytest.fixture
def lent(tmp_path, monkeypatch):
    """A folder of someone's own without a sign-in page, and VAF's own folder beside it.
    Every text of the two folders says whose it is."""
    own = make_bundle(tmp_path / "out")
    (own / "login.html").write_text("<html><script src=/a.js></script>VAF signs you in</html>",
                                    encoding="utf-8")
    (own / "icon.png").write_bytes(b"vaf icon")
    custom = tmp_path / "mine"
    custom.mkdir()
    (custom / "index.html").write_text("<html>my interface</html>", encoding="utf-8")
    (custom / "notes.html").write_text("<html>my notes</html>", encoding="utf-8")
    use_custom_bundle(monkeypatch, own, custom)
    return own, custom, TestClient(shared_app(), client=LOCAL)


def test_a_folder_without_a_sign_in_page_gets_vafs(lent, standing):
    """Signed out, every page of the folder leads to VAF's sign-in page; signed in, the
    folder's pages come and the sign-in page leads back to them. A session that ended is sent
    to the sign-in with the reason and loses its cookie. MUTATIONS: look for the sign-in page
    in the custom folder only (_gate); never lend (serve) - red."""
    from vaf.auth import sessions
    _own, _custom, client = lent
    r = client.get("/", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login")
    r = client.get("/notes?x=1", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login?next=%2Fnotes%3Fx%3D1")
    page = client.get("/login", follow_redirects=False)
    assert page.status_code == 200 and "VAF signs you in" in page.text
    assert page.text.count("<script nonce=") == 1 and page.headers["cache-control"] == "no-store"
    assert page.headers["x-frame-options"] == "DENY"
    asset = client.get("/_next/static/chunks/page.js")
    assert asset.status_code == 200 and asset.headers["cache-control"] == ui_bundle.CACHE_IMMUTABLE
    token = _token()
    r = client.get("/", headers=_cookie(token), follow_redirects=False)
    assert r.status_code == 200 and "my interface" in r.text
    r = client.get("/login", headers=_cookie(token), follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/")
    standing["session"] = sessions.ENDED
    r = client.get("/", headers=_cookie(token), follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login?reason=ended")
    assert "max-age=0" in r.headers["set-cookie"].lower()


def test_a_folder_with_its_own_sign_in_page_gets_nothing_of_vafs(lent):
    """MUTATION: lend although the folder has a login.html - red."""
    _own, custom, client = lent
    (custom / "login.html").write_text("<html>my own sign-in</html>", encoding="utf-8")
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert "my own sign-in" in client.get("/login").text
    for path in ("/logo.png", "/icon.png", "/_next/static/chunks/page.js"):
        assert client.get(path).status_code == 404, path


def test_a_sign_in_page_that_is_a_link_to_another_page_does_not_loop(lent, standing):
    """One page that is both, `login.html` linked to `index.html`: signed out it is shown at
    `/login` and nowhere else. MUTATION: decide by the file's own name - red (`/login` redirects
    to `/login?next=%2Flogin` and so on)."""
    _own, custom, client = lent
    try:
        os.symlink(custom / "index.html", custom / "login.html")
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks on this machine")
    for path in ("/login", "/login.html"):
        page = client.get(path, follow_redirects=False)
        assert page.status_code == 200 and "my interface" in page.text, path
    for path in ("/", "/index", "/notes"):
        assert client.get(path, follow_redirects=False).headers["location"].startswith("/login"), path
    signed_in = client.get("/login", headers=_cookie(_token()), follow_redirects=False)
    assert (signed_in.status_code, signed_in.headers["location"]) == (307, "/")


def test_only_the_sign_in_page_and_its_files_are_lent(lent):
    """The folder's own file always wins, its own 404 page answers what neither has, and
    nothing else of VAF's folder is reachable. MUTATIONS: lend every missing path; ask VAF's
    folder first - red."""
    own, custom, client = lent
    assert client.get("/icon.png").content == b"vaf icon"
    (custom / "logo.png").write_bytes(b"my logo")
    (custom / "_next" / "static").mkdir(parents=True)
    (custom / "_next" / "static" / "mine.js").write_text("mine()", encoding="utf-8")
    (own / "_next" / "static" / "mine.js").write_text("vafs()", encoding="utf-8")
    assert client.get("/logo.png").content == b"my logo"
    mine = client.get("/_next/static/mine.js")
    assert mine.text == "mine()" and mine.headers["cache-control"] == "no-cache"
    for path in ("/index.txt", "/mail", "/settings", "/login.html", "/login.txt",
                 "/login/__next._tree.txt", "/pdf.worker.min.mjs", "/404.html", "/_next/static",
                 "/_next/static/none.js", "/_next/static/../../index.txt", "/LOGIN"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code in (404, 307) and "payload" not in r.text, path
        assert r.headers.get("location", "/login").startswith("/login"), path
    (custom / "404.html").write_text("<html>my 404</html>", encoding="utf-8")
    missing = client.get("/_next/static/none.js")
    assert missing.status_code == 404 and "my 404" in missing.text


def _lending_fuzz(tmp_path, monkeypatch, draws: int, seed: int) -> list:
    """Requests for drawn paths against two folders whose files name their folder. The
    oracle: the custom folder's file when the reference finds one there; else VAF's, for the
    three exact paths and for a file really below its `_next/static`; else 404 without a word
    of either."""
    import asyncio

    from starlette.requests import Request
    own, custom = _tree(tmp_path / "own"), _tree(tmp_path / "custom")
    for root, word in ((own, b"VAF:"), (custom, b"MINE:")):
        for file in list(root.rglob("*")):
            if file.is_file() and not file.is_symlink():
                file.write_bytes(word + file.relative_to(root).as_posix().encode())
    (own / "icon.png").write_bytes(b"VAF:icon.png")
    for name in ("login.html", "logo.png", "404.html", "_next/static/chunks/page.js"):
        (custom / name).unlink()
    use_custom_bundle(monkeypatch, own, custom)

    async def _open_gate(*_args):
        return None, False

    monkeypatch.setattr(ui_bundle, "_gate", _open_gate)
    lent_forms = ["/login", "/logo.png", "/icon.png", "/_next/static/chunks/page.js",
                  "/_next/static/chunks/main.js", "/_next/static"]
    twists = ["", "/", "//", ".", "/.", "/..", "/../index.html", "%2e%2e", "/%2e%2e/mail.txt",
              "\\", "/..\\..\\mail.txt", ".html", ".txt", " ", "\x00", "::$DATA", "?x"]
    heads = ["", "/", "/.", "/..", "/x/..", "\\", "/_next/..", "/_next/static/.."]
    rng = random.Random(seed)
    static = os.path.realpath(own / "_next" / "static")
    mismatches = []

    async def _go():
        for _ in range(draws):
            if rng.random() < 0.7:
                path = rng.choice(heads) + rng.choice(lent_forms) + rng.choice(twists)
            else:
                path = _draw(rng)
            kind, file = _reference(custom, path)
            if kind == "missing":
                other, vafs = _reference(own, path)
                below = other == "file" and path.startswith("/_next/static/") and (
                    os.path.commonpath([vafs, static]) == static)
                if other == "file" and (path in ("/login", "/logo.png", "/icon.png") or below):
                    kind, file = other, vafs
            scope = {"type": "http", "method": "GET", "path": path, "query_string": b"",
                     "headers": [], "client": LOCAL}
            answer = await ui_bundle.serve(Request(scope))
            expected = {"file": 200, "redirect": 308, "missing": 404}[kind]
            body = Path(file).read_bytes() if kind == "file" else None
            if answer.status_code != expected or (body is not None and answer.body != body) or (
                    kind == "missing" and (b"VAF:" in answer.body or b"MINE:" in answer.body)):
                mismatches.append((path, answer.status_code, answer.body[:40], kind, file))

    asyncio.run(_go())
    return mismatches


def test_fuzz_what_is_lent(tmp_path, monkeypatch):
    """3,000 seeded draws in the suite (the larger count runs outside it). MUTATIONS: lend
    every missing path; compare the path without its trailing characters - red."""
    assert _lending_fuzz(tmp_path, monkeypatch, 3000, seed=839) == []


def test_the_sign_in_page_never_leaves_through_the_client_router():
    """`/` after a sign-in may be an interface of someone else's, so the sign-in page loads it
    in full. MUTATION: back to router.push('/') - red."""
    source = (ROOT / "web" / "app" / "login" / "page.tsx").read_text(encoding="utf-8")
    assert "router.push(" not in source
    # Once for a browser that is signed in already, once in `enter`, where every sign-in ends.
    assert source.count("window.location.replace(`${window.location.origin}/`)") == 2
    assert "window.location.replace(`${window.location.origin}/`)" in source.split("const enter = (", 1)[1][:600]
    assert source.count("enter(data);") == 4        # the code, the setup's code, the password, the new one


# ── criterion 5: the backend's paths stay the backend's ───────────────────────────

def _all_routes(app):
    """Every route of `app` with its full path, through FastAPI's lazily included routers
    (`_IncludedRouter.original_router` plus the prefix of its include) and Mounts."""
    from types import SimpleNamespace
    found = []

    def walk(routes, prefix):
        for route in routes:
            original = getattr(route, "original_router", None)
            if original is not None:
                context = getattr(route, "include_context", None)
                walk(original.routes, prefix + (getattr(context, "prefix", "") or ""))
            elif hasattr(route, "routes") and not hasattr(route, "endpoint"):
                # The mount's own prefix counts, even when its app shows no routes.
                found.append(SimpleNamespace(path=prefix + getattr(route, "path", ""), route=route))
                walk(route.routes, prefix + getattr(route, "path", ""))
            else:
                found.append(SimpleNamespace(path=prefix + route.path, route=route))
    walk(app.router.routes, "")
    return found


def test_every_backend_route_is_reserved():
    """A route outside BACKEND_PATHS would be exempt from the sign-in check as a page, and the
    UI route would shadow nothing of it but answer its 404s. MUTATION: add a route
    `@router.get("/probe")` to web_server - red."""
    from vaf.auth.middleware import is_ui_path
    from vaf.harness.web_server import create_app
    routes = _all_routes(create_app())
    assert len(routes) > 300
    outside = sorted({r.path for r in routes if is_ui_path(r.path)})
    assert outside == [], outside


def test_the_route_walk_sees_a_route_outside_the_reserved_paths():
    """The guard above would pass on a walk that saw nothing: a route added through an
    included router is found."""
    from fastapi import APIRouter, FastAPI

    from vaf.auth.middleware import is_ui_path
    app = FastAPI()
    inner = APIRouter(prefix="/inner")
    inner.add_api_route("/probe", lambda: {})
    app.include_router(inner, prefix="/outer")
    assert [r.path for r in _all_routes(app) if is_ui_path(r.path)] == ["/outer/inner/probe"]
    # A mount of an app without a route table: its prefix alone is outside.
    from starlette.responses import PlainTextResponse
    app.mount("/outside", PlainTextResponse("x"))
    assert "/outside" in [r.path for r in _all_routes(app) if is_ui_path(r.path)]


@pytest.mark.parametrize("path", ["/api", "/api/x", "/ws", "/ws/a2a/r1", "/sounds/a.mp3",
                                  "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"])
def test_reserved_paths_are_not_ui_paths(path):
    """MUTATION: remove "/sounds" from BACKEND_PATHS - red."""
    from vaf.auth.middleware import is_ui_path
    assert not is_ui_path(path)


@pytest.mark.parametrize("path", ["/", "/login", "/apix", "/_next/static/a.js", "/wsx",
                                  "/soundsx", "/docsx", "/mail.txt"])
def test_ui_paths(path):
    from vaf.auth.middleware import is_ui_path
    assert is_ui_path(path)


def test_reserved_paths_stay_backend(client):
    """MUTATION: let the UI route answer reserved paths too - red (the JSON 404 becomes the
    UI's 404 page)."""
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
    assert client.get("/api/version").json()["version"]
    r = client.get("/sounds/tts01.mp3")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    r = client.get("/api/memory/not-a-memory-id")
    assert r.headers["content-type"].startswith("application/json"), r.headers
    # A wrong method on a backend route keeps its 405, the UI route is never asked.
    assert client.post("/api/version").status_code == 405
    # The old JSON root route is gone: / is the web interface.
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307


def test_the_sockets_reach_their_handlers():
    """The UI route is the router's default: a socket path is matched by its route before the
    default is asked, and the default never answers a socket."""
    import asyncio

    from starlette.routing import Match
    app = shared_app()
    for path in ("/ws", "/ws/a2a/room-1"):
        scope = {"type": "websocket", "path": path, "root_path": "", "headers": [],
                 "query_string": b""}
        assert any(route.matches(scope)[0] == Match.FULL for route in app.router.routes), path
    sent = []

    async def _receive():
        return {"type": "websocket.connect"}

    async def _send(message):
        sent.append(message)

    scope = {"type": "websocket", "path": "/nowhere", "root_path": "", "headers": [],
             "query_string": b"", "app": app}
    asyncio.run(app.router.default(scope, _receive, _send))
    assert sent and sent[0]["type"] == "websocket.close"


def test_a_network_client_needs_a_sign_in_for_the_docs_and_gets_the_sign_in_page(
        bundle, local_network_on):
    """Admission first, the auth exemption for pages second: an admitted device without a
    session gets the sign-in page instead of a 401 JSON, and the API documentation still needs
    a sign-in. A device outside the admitted networks is refused before any page.
    MUTATION: drop is_ui_path from the auth exemption - red."""
    device = TestClient(shared_app(), client=("192.168.1.50", 40000))
    assert device.get("/docs").status_code == 401
    assert device.get("/api/users").status_code == 401
    r = device.get("/", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login")
    r = device.get("/login")
    assert r.status_code == 200 and "permissions-policy" not in r.headers
    stranger = TestClient(shared_app(), client=("203.0.113.7", 40000))
    r = stranger.get("/login", headers={"Accept": "text/html"})
    assert r.status_code == 403 and ">login<" not in r.text


# ── criterion 6: what a path names ────────────────────────────────────────────────

def _tree(root: Path) -> Path:
    make_bundle(root)
    (root / ".hidden").mkdir()
    (root / ".hidden" / "secret.html").write_text("secret", encoding="utf-8")
    (root / "dir").mkdir()
    (root / "dir" / "inner.html").write_text("inner", encoding="utf-8")
    (root / "dir.html").write_text("dir page", encoding="utf-8")
    outside = root.parent / "outside.html"
    outside.write_text("outside", encoding="utf-8")
    try:
        os.symlink(outside, root / "link_out.html")
        os.symlink(root / "index.html", root / "link_in.html")
        os.symlink(root / ".hidden", root / "dotlink")
    except (OSError, NotImplementedError):
        pass        # Windows without the symlink privilege: the rest still holds
    return root


_TABLE = [
    ("root", "/", "file", "index.html"),
    ("page", "/mail", "file", "mail.html"),
    ("exact", "/mail.html", "file", "mail.html"),
    ("payload", "/mail.txt", "file", "mail.txt"),
    ("tree", "/login/__next._tree.txt", "file", "login/__next._tree.txt"),
    ("slash", "/mail/", "redirect", "/mail"),
    # Never a protocol-relative Location (//host): the leading slashes collapse.
    ("slash2", "//evil.example//", "redirect", "/evil.example"),
    ("nothing", "/nothing", "missing", None),
    ("dotenv", "/.env", "missing", None),
    ("hidden", "/.hidden/secret.html", "missing", None),
    ("up", "/_next/../index.html", "missing", None),
    ("encoded", "/../x", "missing", None),
    ("encoded2", "/%2e%2e/x", "missing", None),
    ("backslash", "/a\\..\\..\\x", "missing", None),
    ("nul", "/index.html\x00", "missing", None),
    ("stream", "/index.html::$DATA", "missing", None),
    ("drive", "/C:/x", "missing", None),
    ("trailing-dot", "/index.html.", "missing", None),
    ("space", "/ index.html", "missing", None),
    ("dir-page", "/dir", "file", "dir.html"),
    ("dir-inner", "/dir/inner", "file", "dir/inner.html"),
    ("link-out", "/link_out", "missing", None),
    ("link-in", "/link_in", "file", "index.html"),
    ("dot-link", "/dotlink/secret.html", "missing", None),
    ("device", "/CON", "missing", None),
    ("long", "/" + "a/" * 2100 + "b", "missing", None),
]


@pytest.mark.parametrize("label,path,kind,target", _TABLE, ids=[row[0] for row in _TABLE])
def test_resolution_table(tmp_path, label, path, kind, target):
    """MUTATIONS: replace contained_path with os.path.join; allow dot components - red."""
    root = _tree(tmp_path / "out")
    if label in ("link-out", "link-in", "dot-link") and not (root / "link_in.html").is_symlink():
        pytest.skip("no symlinks on this machine")
    found = ui_bundle.resolve(root, path)
    assert found.kind == kind, found
    if kind == "file":
        assert found.path == (root / target).resolve()
    if kind == "redirect":
        assert found.location == target


def test_resolution_through_the_server(client):
    r = client.get("/mail/?x=1", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (308, "/mail?x=1")
    assert client.post("/mail").status_code == 405
    assert client.delete("/").status_code == 405
    r = client.head("/_next/static/chunks/page.js", headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200 and r.content == b""
    assert int(r.headers["content-length"]) == len("console.log('page');")


def test_a_raw_path_never_reaches_outside_the_folder(bundle):
    """The decoded path as a server hands it over, with the walk-ups a client can send
    encoded, never reaches a file next to the folder."""
    import asyncio
    (bundle.parent / "secret.txt").write_text("outside", encoding="utf-8")
    app = shared_app()
    for raw in ("/../secret.txt", "/_next/../../secret.txt", "/..\\secret.txt",
                "/%2e%2e/secret.txt"):
        sent = []

        async def _receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(message):
            sent.append(message)

        scope = {"type": "http", "method": "GET", "path": raw, "raw_path": raw.encode(),
                 "root_path": "", "query_string": b"", "headers": [(b"host", b"127.0.0.1")],
                 "client": LOCAL, "server": ("127.0.0.1", 8001), "scheme": "http",
                 "http_version": "1.1", "app": app}
        asyncio.run(app(scope, _receive, _send))
        status = sent[0]["status"]
        body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        assert status in (404, 307), (raw, status)
        assert b"outside" not in body, raw


# ── fuzz 1: the path resolver against a reference ─────────────────────────────────

_SEGMENTS = [".", "..", "...", ".env", ".hidden", "_next", "static", "a\\..\\b", "%2e",
             "%2f", "x\x00", ":", "x::$DATA", "C:", "trail.", "trail ", " lead", "\u00fc",
             "", "index", "index.html", "mail", "mail.txt", "login", "__next._tree.txt",
             "dir", "inner", "dir.html", "link_out", "link_in", "dotlink", "secret.html",
             "CON", "404", "a" * 40]


def _reference(root: Path, path: str):
    """The rules of ui_bundle.resolve, written again on os.path.realpath and commonpath."""
    from vaf.core.path_jail import PATH_CHARS_MAX
    real_root = os.path.realpath(root)
    if path == "/":
        candidates = ["index.html"]
    else:
        relative = path.strip("/")
        parts = re.split(r"[/\\]", relative)
        if any(not p or p.startswith(".") or p.endswith(".") or p != p.strip() or ":" in p
               or "\x00" in p for p in parts):
            return ("missing", None)
        if path.endswith("/"):
            return ("redirect", None)
        candidates = [relative, relative + ".html"]
    for candidate in candidates:
        if len(candidate.strip()) > PATH_CHARS_MAX:
            continue
        full = os.path.realpath(os.path.join(real_root, *re.split(r"[/\\]", candidate)))
        if os.path.commonpath([full, real_root]) != real_root:
            continue
        inside = os.path.relpath(full, real_root).split(os.sep)
        if any(p.startswith(".") or p.endswith(".") or p != p.strip() for p in inside):
            continue
        if os.path.isfile(full):
            return ("file", full)
    return ("missing", None)


def _draw(rng):
    from vaf.core.path_jail import PATH_CHARS_MAX
    if rng.random() < 0.03:
        return "/" + "a/" * ((PATH_CHARS_MAX + 10) // 2)
    segments = [rng.choice(_SEGMENTS) for _ in range(rng.randint(1, 5))]
    path = "/" + "/".join(segments)
    if rng.random() < 0.15:
        path += "/"
    return path


def _fuzz(root: Path, draws: int, seed: int):
    rng = random.Random(seed)
    real_root = os.path.realpath(root)
    mismatches = []
    for _ in range(draws):
        path = _draw(rng)
        found = ui_bundle.resolve(root, path)
        expected = _reference(root, path)
        got = (found.kind, str(found.path) if found.path else None)
        if found.kind == "redirect":
            got = ("redirect", None)
        if got != expected:
            mismatches.append((path, got, expected))
        if found.kind == "file":
            served = os.path.realpath(found.path)
            inside = os.path.relpath(served, real_root).split(os.sep)
            assert os.path.commonpath([served, real_root]) == real_root, path
            assert os.path.isfile(served) and not any(p.startswith(".") for p in inside), path
    return mismatches


def test_fuzz_the_resolver(tmp_path):
    """2,000 seeded draws in the suite (scripts run the larger count outside it).
    MUTATIONS: os.path.join instead of contained_path; allow dot components - red."""
    root = _tree(tmp_path / "out")
    assert _fuzz(root, 2000, seed=570) == []


# ── fuzz 2: the nonce ─────────────────────────────────────────────────────────────

_TOKENS = ["<script", "<SCRIPT", "<Script", "<scripts", "<script/", "<script\t", "<script\n",
           "<script>", "<!-- <script -->", "<!--", "-->", "</script>", "</SCRIPT >", '"', "'",
           "</scripture>", "</script/", "</script",
           ">", " ", "x", "\u00e4", "<scrip", "script", "<", "<script ", "<scriptx",
           '<link rel="preload" as="script" href="/a.js">', "<link rel=modulepreload href=m.js>",
           '<link rel="stylesheet" href="/a.css">', "<LINK AS=script>", "<link as='style'>",
           '<link rel="preload" as="font">', "<link", "<links as=script>",
           "<link rel='modulepreload'>", "<link/rel=modulepreload>", "<link as='script'>",
           "<link/as=script href=a.js>", "<link rel = 'preload modulepreload'>",
           # HTML's own reading of a tag: `/` and `=` around names, a vertical tab that is no
           # whitespace, the first of two same-named attributes, a value kept as written.
           "<link rel/ = x/as=script>", "<link\t=\nas=SCRIPT>", "=", "/", "\x0b", "<script\x0bsrc=x>",
           "<link\x0bas=script>", '<link as=" script">', "<link as=script as=style>",
           "<link as=style as=script>", '<link rel="preload\x0bmodulepreload">',
           # A `<script` inside another tag's quoted value is text, and so is a `>` there.
           '<div title="<script>">', "<a href='<link rel=modulepreload>'>", '<p data-x="',
           '<div title="<script ></script>" data-x="<script>evil()</script>">',
           '</a x="<script>">', '<link title=">" as=script>', "<i a='>'", "<b c=\"",
           # Elements whose content is text, and the other ways a `<` starts no tag.
           "<style>", "</style>", "<textarea>", "</textarea>", "<title>", "</title>",
           "<noscript>", "</noscript>", "<xmp>", "<iframe>", "</iframe>", "<plaintext>",
           "<!-->", "<!--->", "--!>", "<!doctype html>", "<?x <script>?>", "</ <script>", "</>",
           "<![CDATA[<script>]]>", "<style/>",
           # An unquoted value that starts with a tag name and a `/`.
           "<img title=<script/onerror=x()>", " title=<link/as=script ", "<svg>",
           # Whitespace and a `=` after the name.
           "<script = ", "<script\t=\t", " = onerror=x()>", "<link = as=script>"]
_SCRIPTING_TEXT = ("script", "style", "xmp", "iframe", "noembed", "noframes", "noscript",
                   "plaintext", "textarea", "title")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_COMMENT_ABRUPT = re.compile(r"-?>")
_COMMENT_CLOSE = re.compile(r"--!?>")
# A start tag insert_nonce leaves without a stamp: a `/` right after the name, or whitespace
# and then `=`.
_NO_STAMP_AFTER_NAME = re.compile(r"<[a-zA-Z][^\t\n\f\r />]*(?:/|[\t\n\f\r ]+=)")


class _Tokens(html.parser.HTMLParser):
    """The token stream html.parser reads, as a browser with scripting on reads it: noscript is
    text, and a `/>` on an element whose content is text (`<script/>`) closes nothing. A parser
    without the `scripting` switch (CPython before it, e.g. 3.13.0) gets noscript as text from
    here; whether the rest of its reading follows HTML's tokenizer is _SPEC_TOKENIZER's
    question."""

    def __init__(self):
        try:
            super().__init__(scripting=True)
            self._noscript_here = False
        except TypeError:
            super().__init__()
            self._noscript_here = True
        self.events = []
        self.no_stamp = []   # per start tag: `<script/` or `<script =` as written

    def _text_mode(self, tag):
        try:
            self.set_cdata_mode(tag, escapable=tag in ("textarea", "title"))
        except TypeError:
            self.set_cdata_mode(tag)

    def _start(self, tag, attrs):
        self.events.append(("start", tag, tuple((name, value or "") for name, value in attrs)))
        self.no_stamp.append(bool(_NO_STAMP_AFTER_NAME.match(self.get_starttag_text())))

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs)
        if tag == "noscript" and self._noscript_here:
            self._text_mode(tag)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs)
        if tag in _SCRIPTING_TEXT:
            self._text_mode(tag)

    def parse_comment(self, i, report=True):
        """HTML's rule: `<!-->` and `<!--->` end at once, before any later `-->`. CPython took
        that order in its 3.13 and 3.14 patch releases of late 2025; 3.10 to 3.12 (3.12.16
        measured) still end such a comment at a later `-->`."""
        close = _COMMENT_ABRUPT.match(self.rawdata, i + 4) or _COMMENT_CLOSE.search(
            self.rawdata, i + 4)
        if close is None:
            return -1
        if report:
            self.handle_comment(self.rawdata[i + 4:close.start()])
        return close.end()

    def handle_endtag(self, tag):
        self.events.append(("end", tag))

    def handle_data(self, data):
        if self.events and self.events[-1][0] == "data":
            self.events[-1] = ("data", self.events[-1][1] + data)
        else:
            self.events.append(("data", data))

    def handle_comment(self, data):
        self.events.append(("comment", data))

    def handle_decl(self, decl):
        self.events.append(("decl", decl))

    def handle_pi(self, data):
        self.events.append(("pi", data))

    def unknown_decl(self, data):
        self.events.append(("unknown", data))


def _parsed(page: bytes) -> _Tokens:
    parser = _Tokens()
    parser.feed(page.decode("utf-8", "surrogatepass"))
    parser.close()
    return parser


def _tokens(page: bytes) -> list:
    return _parsed(page).events


def _loads_a_script(tag: str, attrs: tuple) -> bool:
    """A browser's answer: the first of two same-named attributes counts, `as` compared ASCII
    case-insensitively, `rel` split on HTML whitespace."""
    if tag == "script":
        return True
    if tag != "link":
        return False
    first = {}
    for name, value in attrs:
        first.setdefault(name, value.translate(_ASCII_LOWER))
    return (first.get("as") == "script"
            or "modulepreload" in re.split(r"[\t\n\f\r ]+", first.get("rel", "")))


# What a parser that follows HTML's tokenizer reads from a few shapes the scanner relies on:
# `<!-->` ends a comment, a quoted value holds `>`, title and noscript content is text, a
# vertical tab belongs to the tag name. CPython's html.parser reads them so from the patch
# releases that took the tokenizer rules (late 2025, every supported branch); an older patch
# release reads them otherwise, and a comparison with it would prove nothing.
_SPEC_PROBE = b"<!--><a b='>'><title><b></title><noscript><i></noscript><x\x0by>-->"
_SPEC_TOKENS = [("comment", ""), ("start", "a", (("b", ">"),)), ("start", "title", ()),
                ("data", "<b>"), ("end", "title"), ("start", "noscript", ()), ("data", "<i>"),
                ("end", "noscript"), ("start", "x\x0by", ()), ("data", "-->")]
_SPEC_TOKENIZER = _tokens(_SPEC_PROBE) == _SPEC_TOKENS


def _check_against_html_parser(page: bytes, out: bytes, nonce: str) -> None:
    """The stamped page holds the same tokens as the page, and a nonce, as the first attribute,
    exactly on the start tags a browser runs as a script or a script-loading link, except one
    written with a `/` right after its name (`<script/`) or with whitespace and `=` after it
    (`<script =`). Only with a parser that follows HTML's tokenizer; the callers' written-out
    expectations hold either way."""
    if not _SPEC_TOKENIZER:
        return
    stamped, cleaned = [], []
    for event in _tokens(out):
        if event[0] == "start":
            has = event[2][:1] == (("nonce", nonce),)
            stamped.append(has)
            event = ("start", event[1], event[2][1:] if has else event[2])
        cleaned.append(event)
    parsed = _parsed(page)
    tokens = parsed.events
    assert cleaned == tokens, page[:300]
    expected = [_loads_a_script(e[1], e[2]) and not no_stamp
                for e, no_stamp in zip((e for e in tokens if e[0] == "start"),
                                       parsed.no_stamp, strict=True)]
    assert stamped == expected, page[:300]


def test_the_comparison_with_html_parser_runs_where_it_can():
    """The `scripting` switch came with the tokenizer rules in CPython's html.parser, so a
    parser that has it must pass the probe: otherwise a broken probe would silently turn every
    comparison off. MUTATION: a probe expectation no parser reads - red."""
    import inspect
    if "scripting" in inspect.signature(html.parser.HTMLParser.__init__).parameters:
        assert _SPEC_TOKENIZER, _tokens(_SPEC_PROBE)


@pytest.mark.parametrize("tag,loads", [
    # Found by the fuzz at 50,000 draws: a `/` inside an attribute name ends it, so what
    # follows is a name of its own (html.parser reads the same).
    ("<link <link/rel=modulepreload>", True),
    ("<link <link/as=script href=a.js>", True),
    ("<link a/rel=modulepreload>", True),
    ("<link/as=script>", True),
    ("<link /as=script>", True),
    ("<link rel/=modulepreload>", False),
    ("<link x=y/rel=modulepreload>", False),
    ("<link rel='modulepreload'>", True),
    ("<link as='style'>", False),
    # A `/` before the `=` and a name that starts with `=`: both leave `as=script` its own.
    ("<link rel/ = x/as=script>", True),
    ("<link\t=\nas=SCRIPT>", True),
    ("<link =as=script>", False),
    # A vertical tab is no HTML whitespace: it is part of the tag name or the token.
    ("<link\x0bas=script>", False),
    ('<link rel="preload\x0bmodulepreload">', False),
    # The value as written, and the first of two same-named attributes.
    ('<link as=" script">', False),
    ("<link as=script as=style>", True),
    ("<link as=style as=script>", False),
    # A `>` inside a quoted value is part of it.
    ('<link title=">" as=script>', True),
    # A vertical tab after a quoted value starts no new attribute: `\x0brel` is one name.
    ('<link as="style"\x0brel=modulepreload>', False),
])
def test_a_link_loads_a_script_as_an_html_parser_reads_it(tag, loads):
    """The attribute rule against html.parser's reading of the same tag. MUTATIONS: strip only
    a leading `/` from the attribute name; take bytes' whitespace (`\\s`, split()); strip the
    value; let the last of two attributes win; end the tag at the first `>` - red."""
    if _SPEC_TOKENIZER:
        tokens = _tokens(tag.encode())
        assert [_loads_a_script(e[1], e[2]) for e in tokens if e[0] == "start"] == [loads], tokens
    stamped = ui_bundle.insert_nonce(tag.encode(), "N").startswith(b'<link nonce=N ')
    assert stamped == (loads and not _NO_STAMP_AFTER_NAME.match(tag)), tag
    _check_against_html_parser(tag.encode(), ui_bundle.insert_nonce(tag.encode(), "N"), "N")


@pytest.mark.parametrize("page,stamped", [
    (b'<div title="<script ></script>" data-x="<script>evil()</script>">', None),
    (b'<div title="<script/>', None),
    (b"<a href='<link rel=modulepreload>'>x</a>", None),
    (b'</a x="<script>"><p>', None),
    (b'<p title=">"><script>run()</script>', b'<p title=">"><script nonce=N >run()</script>'),
    (b"<script\x0bsrc=x>evil()</script>", None),
    (b"<style><script>x</script></style><textarea><script></textarea><title><script></title>",
     None),
    (b"<noscript><script>x</script></noscript>", None),
    (b"<plaintext><script>x</script>", None),
    (b"<!--><script>a()</script>", b"<!--><script nonce=N >a()</script>"),
    (b"<!-- a --!><script>b()</script>", b"<!-- a --!><script nonce=N >b()</script>"),
    (b"<?x <script>?><script>c()</script>", b"<?x <script>?><script nonce=N >c()</script>"),
    (b"</ <script>><script>d()</script>", b"</ <script>><script nonce=N >d()</script>"),
    (b"<script>x</script><script src=a.js></script><script/>y</script>",
     b"<script nonce=N >x</script><script nonce=N  src=a.js></script><script/>y</script>"),
])
def test_only_what_a_browser_reads_as_a_tag_is_stamped(page, stamped):
    """A `<script` inside another tag's quoted value is text, and so is one after a vertical
    tab after the name (the tag is `script\\x0bsrc=x`, no script), in the text of style,
    textarea, title and noscript, and in comments of every shape. Written out (None: nothing
    stamped), and against html.parser's reading where it follows HTML's tokenizer. MUTATIONS:
    look for `<script` without reading the tags around it; take bytes' whitespace; skip only
    the script's text - red."""
    out = ui_bundle.insert_nonce(page, "N")
    assert out == (page if stamped is None else stamped)
    assert out.replace(b" nonce=N ", b"") == page
    _check_against_html_parser(page, out, "N")


@pytest.mark.parametrize("page,stamped", [
    # SVG content is read as HTML: a browser reads markup in an SVG style or title, where the
    # scanner reads text up to `</style`, which here stands inside a quoted value.
    (b'<svg><style><a title="</style><script></script>" data-x="<script>evil()</script>"></a>'
     b"</style></svg>",
     b'<svg><style><a title="</style><script nonce=N ></script>" data-x="<script nonce=N >evil()'
     b'</script>"></a></style></svg>'),
    (b'<svg><title><a title="</title><script></script>" data-x="<script>evil()</script>"></a>'
     b"</title></svg>",
     b'<svg><title><a title="</title><script nonce=N ></script>" data-x="<script nonce=N >evil()'
     b'</script>"></a></title></svg>'),
    # A script's text ends at its first `</script`, also inside the `<!--<script>` escape.
    (b'<script><!--<script></script><a title="--></script><div title="><script ></script>" '
     b'data-x="<script>evil()</script>">',
     b'<script nonce=N ><!--<script></script><a title="--></script><div title="><script nonce=N  '
     b'></script>" data-x="<script nonce=N >evil()</script>">'),
    (b'<script>const x = "<!--<script></script><script>-->";</script>',
     b'<script nonce=N >const x = "<!--<script></script><script nonce=N >-->";</script>'),
    # Inside a tag a browser reads, the stamp is one more attribute of that tag.
    (b'<svg><style><script a="</style>"<script>evil()</script></svg>',
     b'<svg><style><script a="</style>"<script nonce=N >evil()</script></svg>'),
])
def test_a_misplaced_stamp_adds_no_markup(page, stamped):
    """Where a named boundary of insert_nonce puts the stamp in the wrong place (inside a
    quoted value, script text or another tag, as a browser reads these pages), it holds no
    quote, `<`, `>`, `&` or `/` and stands only where the tag name ends at whitespace or `>`,
    so it can change text or add an attribute but never open or quote anything. Measured in
    headless Chromium: with a quoted stamp the first three pages ran evil() once more after
    stamping than before, with this one they run it as often as before. MUTATION: write the
    stamp quoted again - red."""
    out = ui_bundle.insert_nonce(page, "N")
    assert out == stamped
    assert out.replace(b" nonce=N ", b"") == page
    for markup in (b'"', b"'", b"<", b">", b"&", b"/"):
        assert out.count(markup) == page.count(markup), markup


# What a stamp may stand before: `>`, or HTML's whitespace whose next other byte is not `=`.
# Both end an attribute name and an unquoted value at the same place, and only a `=` is read
# differently after the stamp than without it.
_STAMP_FITS = re.compile(rb"[\t\n\f\r ]+(?![\t\n\f\r =])|>")


@pytest.mark.parametrize("page,stamped", [
    # A browser reads markup in an SVG style, title, textarea and noscript, where the scanner
    # reads text up to an end tag that here stands inside a quoted value; the `<script/` after
    # it is part of an unquoted value. Stamped, the space would end that value at `<script`
    # and make `onerror` an attribute of the img (or the SVG image): Chromium ran evil() once.
    (b'<svg><style><img x="</style>" src=x title=<script/onerror=evil()>', None),
    (b'<svg><title><img x="</title>" src=x title=<script/onerror=evil()>', None),
    (b'<svg><textarea><img x="</textarea>" src=x title=<script/onerror=evil()>', None),
    (b'<svg><noscript><img x="</noscript>" src=x title=<script/onerror=evil()>', None),
    (b'<svg><style><image x="</style>" href=x title=<script/onerror=evil()>', None),
    # A script's text ends at its first `</script`, also inside the `<!--<script>` escape.
    (b"<script><!--<script></script><a x='--></script><img y='>' src=x "
     b"title=<script/onerror=evil()>",
     b"<script nonce=N ><!--<script></script><a x='--></script><img y='>' src=x "
     b"title=<script/onerror=evil()>"),
    # The same desync, with `<script` read as an attribute name of the img: the `=` after the
    # whitespace gives it its value. Stamped, the `=` would start an attribute of its own and
    # `onerror` would become one of the img's: Chromium ran evil() once.
    (b'<svg><style><img x="</style>" src=x <script = onerror=evil()>', None),
    (b'<svg><style><img x="</style>" src=x title<script = onerror=evil()>', None),
    (b'<svg><title><img x="</title>" src=x <script\t=\tonerror=evil()>', None),
    (b'<svg><style><img x="</style>" src=x <script \n\t = onerror=evil()>', None),
    (b"<script><!--<script></script><a x='--></script><img y='>' src=x "
     b"<script = onerror=evil()>",
     b"<script nonce=N ><!--<script></script><a x='--></script><img y='>' src=x "
     b"<script = onerror=evil()>"),
    # The same, and links, where a browser reads a tag: only the nonce is missing.
    (b"<script/src=a.js></script><link/rel=modulepreload href=m.js><script/>x()</script>"
     b"<script = src=b.js></script><script \n = src=c.js></script>"
     b"<link\t=\trel=modulepreload href=m.js>", None),
    # Followed by `>`, or by whitespace and anything but `=`, every script and script-loading
    # link is stamped.
    (b'<script>a()</script><script src=b.js></script><SCRIPT\tsrc=c.js></SCRIPT>'
     b'<script \n src=f.js></script>'
     b'<link rel=modulepreload href=m.js><link rel="preload" as="script" href="/d.js">'
     b'<link rel=stylesheet href=e.css>',
     b'<script nonce=N >a()</script><script nonce=N  src=b.js></script>'
     b'<SCRIPT nonce=N \tsrc=c.js></SCRIPT><script nonce=N  \n src=f.js></script>'
     b'<link nonce=N  rel=modulepreload href=m.js>'
     b'<link nonce=N  rel="preload" as="script" href="/d.js"><link rel=stylesheet href=e.css>'),
])
def test_a_tag_name_followed_by_a_slash_or_an_equals_is_never_stamped(page, stamped):
    """A `<script/` or `<script =` (and the same `<link`) misses its nonce. Inside an unquoted
    value a browser reads the `/` as part of the value; after an attribute name and whitespace
    it reads a `=` as that name's value to come. In both, the stamp would turn what follows
    into attributes, event handlers included. Measured in headless Chromium (the eleven pages
    above the link row): 0 runs of evil() before stamping, 1 with the stamp after the name,
    0 now. Every other script and script-loading link keeps its nonce. Written out (None:
    nothing stamped). MUTATIONS: stamp a name followed by `/` again; stamp a name followed by
    whitespace and `=` again; skip a name followed by `>` or whitespace too - red."""
    out = ui_bundle.insert_nonce(page, "N")
    assert out == (page if stamped is None else stamped)
    for stamp in re.finditer(rb" nonce=N ", out):
        assert _STAMP_FITS.match(out, stamp.end()), out


def test_the_nonce_is_base64url_and_stands_unquoted():
    """A nonce from new_nonce stands unquoted and works with the policy: base64url, which CSP's
    nonce-source accepts. A nonce with a character that could end or open markup is refused.
    MUTATION: the standard base64 alphabet (`+`, `/`, `=`) - red."""
    for _ in range(200):
        nonce = ui_bundle.new_nonce()
        assert re.fullmatch(r"[A-Za-z0-9_-]{22}", nonce), nonce
        assert f"'nonce-{nonce}'" in ui_bundle.report_only_policy(nonce)
        assert ui_bundle.insert_nonce(b"<script>", nonce) == f"<script nonce={nonce} >".encode()
    for bad in ('a"b', "a'b", "a>b", "a b", "a/b", "a+b=", ""):
        with pytest.raises(ValueError):
            ui_bundle.insert_nonce(b"<script>", bad)


@pytest.mark.parametrize("page", [
    b"<script",
    b'<script x="',
    b"<link as=script title='",
    b'<script\x0cx=\n"</style>',
    b'<script\t\x0b ="</script>',
])
def test_a_tag_the_page_ends_inside_of_is_never_stamped(page):
    """A browser makes no tag of a start tag the page ends inside of, its quoted value
    included. html.parser differs on a value opened after whitespace (`x=\n"` at the end):
    it reports a script there, which is why these rows are pinned here and kept out of the
    fuzz's comparison. MUTATION: stamp a script before its `>` is found - red."""
    assert ui_bundle.insert_nonce(page, "N") == page


@pytest.mark.skipif(not _SPEC_TOKENIZER, reason="this html.parser predates HTML's tokenizer "
                    "rules; the written-out rows above still run")
def test_fuzz_the_nonce():
    """2,000 seeded draws: removing every inserted nonce gives the input back byte for byte,
    html.parser reads the same tokens in both, and the nonces stand exactly on the start tags
    a browser runs as a script or a script-loading link (never inside a comment, a quoted
    value or the text of an element whose content is text). MUTATIONS: insert before the tag
    name; only on the first tag; skip the links; stamp inside a script's text; take only
    double quotes as quotes; keep the `/` before an attribute name; end a tag at the first
    `>`; stamp a `<script/`; stamp a `<script =` - red."""
    rng = random.Random(570)
    nonce = "QUJ-RA_0"
    attribute = f' nonce={nonce} '.encode()
    for _ in range(2000):
        parts = [rng.choice(_TOKENS) for _ in range(rng.randint(0, 60))]
        if rng.random() < 0.05:
            parts.append("x" * rng.randint(0, 64 * 1024))
        if rng.random() < 0.2:
            parts.append(rng.randbytes(rng.randint(0, 40)).decode("latin-1"))
        # No character references: a browser decodes them in a value, the scanner does not
        # (a named boundary of insert_nonce).
        page = ("".join(parts).encode("utf-8", "surrogatepass")
                .replace(b"nonce", b"n0nce").replace(b"&", b"+"))
        out = ui_bundle.insert_nonce(page, nonce)
        assert out.replace(attribute, b"") == page, page[:200]
        for stamp in re.finditer(re.escape(attribute), out):
            assert _STAMP_FITS.match(out, stamp.end()), page[:200]
        _check_against_html_parser(page, out, nonce)


def test_a_large_page_gets_its_nonce_in_a_worker_thread(client, bundle, monkeypatch):
    """The event loop carries every chat and socket, so a page over INLINE_NONCE_MAX_BYTES is
    stamped in a worker thread, and a page of the export's size inline (the same bytes come
    out either way, so only the path shows it). The limit stays at 64 KB at most: the scan
    takes up to 23 ms there (a tag every 3 bytes, measured), which is as long as the loop may
    wait. MUTATIONS: stamp every page inline; raise the limit - red."""
    assert ui_bundle.INLINE_NONCE_MAX_BYTES <= 64 * 1024
    import starlette.concurrency
    real = starlette.concurrency.run_in_threadpool
    offloaded = []

    async def _recording(func, *args, **kwargs):
        offloaded.append(getattr(func, "__name__", ""))
        return await real(func, *args, **kwargs)
    monkeypatch.setattr(starlette.concurrency, "run_in_threadpool", _recording)
    small = client.get("/login")
    assert small.status_code == 200 and "insert_nonce" not in offloaded
    page = PAGE.replace("{label}", "login").replace(
        "</body>", "<p>" + "x" * (ui_bundle.INLINE_NONCE_MAX_BYTES + 1) + "</p></body>")
    (bundle / "login.html").write_text(page, encoding="utf-8")
    large = client.get("/login")
    assert large.status_code == 200 and offloaded.count("insert_nonce") == 1
    nonce = re.search(r"nonce-([^']+)'", large.headers["content-security-policy-report-only"])
    assert f'<script nonce={nonce.group(1)} ' in large.text


class _ScriptCounter(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.count = 0
        self.script_links = 0

    def handle_starttag(self, tag, attrs):
        self.count += tag == "script"
        values = dict(attrs)
        if tag == "link" and (values.get("as") == "script"
                              or "modulepreload" in (values.get("rel") or "").split()):
            self.script_links += 1

    handle_startendtag = handle_starttag


def _pages():
    pages = [PAGE.replace("{label}", name).encode() for name in ("index", "login")]
    built = ROOT / "web" / "out"
    if built.is_dir():
        pages += [p.read_bytes() for p in sorted(built.glob("*.html"))]
    return pages


def test_the_nonce_lands_on_every_script_html_parser_sees():
    """On pages of the export's shape (and on the real export when this checkout has one),
    the script tags stamped are exactly html.parser's script start tags, and every link that
    loads a script is stamped too."""
    for page in _pages():
        counter = _ScriptCounter()
        counter.feed(page.decode("utf-8"))
        out = ui_bundle.insert_nonce(page, "N")
        assert len(re.findall(rb'(?i)<script nonce=N ', out)) == counter.count > 0
        assert len(re.findall(rb'(?i)<link nonce=N ', out)) == counter.script_links


# ── criterion 7: content types from the table ─────────────────────────────────────

def test_mime_table_ignores_mimetypes(client, monkeypatch):
    """Windows reads `.js` from the registry, often as text/plain, and nosniff then blocks the
    script. MUTATION: take the type from mimetypes - red."""
    import mimetypes
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_a, **_k: ("text/plain", None))
    assert client.get("/_next/static/chunks/main.js").headers["content-type"] == (
        "text/javascript; charset=utf-8")
    assert client.get("/pdf.worker.min.mjs").headers["content-type"] == (
        "text/javascript; charset=utf-8")
    assert client.get("/logo.png").headers["content-type"] == "image/png"
    assert client.get("/_next/static/chunks/app.css").headers["content-type"] == (
        "text/css; charset=utf-8")
    source = (ROOT / "vaf" / "harness" / "ui_bundle.py").read_text(encoding="utf-8")
    assert "import mimetypes" not in source


def test_the_code_editors_icon_font_is_served_as_a_font(client, bundle):
    """The code editor's icons come from one TrueType font in the export
    (`_next/static/media/codicon.*.ttf`), the only `.ttf` the web build writes. Without its row
    it went out as application/octet-stream. TrueType is stored uncompressed (the real file
    gzips from 140,956 to 69,044 bytes), so it goes out gzipped; woff and woff2 are compressed
    already and go out as they are. MUTATIONS: drop the `.ttf` row; swap the woff and woff2
    types; take `.ttf` out of the compressed types; put `.woff2` into them - red."""
    assert ui_bundle.CONTENT_TYPES[".ttf"] == "font/ttf"
    assert ui_bundle.CONTENT_TYPES[".woff"] == "font/woff"
    assert ui_bundle.CONTENT_TYPES[".woff2"] == "font/woff2"

    media = bundle / "_next" / "static" / "media"
    media.mkdir(parents=True, exist_ok=True)
    font = b"\x00\x01\x00\x00" + b"glyf" * 2000
    (media / "codicon.ab12cd34.ttf").write_bytes(font)
    answer = client.get("/_next/static/media/codicon.ab12cd34.ttf", headers={"Accept-Encoding": "gzip"})
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "font/ttf"
    assert answer.headers["content-encoding"] == "gzip"
    assert _varies_by_encoding(answer)
    assert answer.content == font     # the client decoded it

    (media / "icons.ab12cd34.woff2").write_bytes(b"wOF2" + b"\x00" * 2000)
    woff2 = client.get("/_next/static/media/icons.ab12cd34.woff2", headers={"Accept-Encoding": "gzip"})
    assert woff2.headers["content-type"] == "font/woff2"
    assert "content-encoding" not in woff2.headers


# ── criterion 8: compression and caching ──────────────────────────────────────────

def _varies_by_encoding(answer) -> bool:
    """Whether the answer names the encoding as what it depends on. The CORS layer around the
    bundle may add Origin (starlette 1.11 does on every answer); anything else in the header
    would keep a cache from ever reusing the file."""
    named = {name.strip().lower() for name in answer.headers.get("vary", "").split(",")}
    return named - {"origin"} == {"accept-encoding"}


def test_gzip_and_cache_headers(client, bundle):
    """MUTATIONS: drop Vary; drop the immutable rule for /_next/static - red."""
    raw = (bundle / "_next" / "static" / "chunks" / "main.js").read_bytes()
    r = client.get("/_next/static/chunks/main.js", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert _varies_by_encoding(r)
    assert r.content == raw     # the client decoded it
    assert int(r.headers["content-length"]) <= 0.3 * len(raw)
    plain = client.get("/_next/static/chunks/main.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and len(plain.content) == len(raw)
    other = client.get("/logo.png")
    assert other.headers["cache-control"] == "no-cache" and "content-encoding" not in other.headers
    etag = other.headers["etag"]
    assert client.get("/logo.png", headers={"If-None-Match": etag}).status_code == 304
    page = client.get("/login", headers={"Accept-Encoding": "gzip"})
    assert page.headers["content-encoding"] == "gzip" and "etag" not in page.headers


def test_gzip_cache_bound(tmp_path, monkeypatch):
    """The compressed assets are kept, at most GZIP_CACHE_MAX_BYTES in all, oldest out first.
    MUTATION: never evict - red."""
    monkeypatch.setattr(ui_bundle, "GZIP_CACHE_MAX_BYTES", 4000)
    monkeypatch.setattr(ui_bundle, "_gzip_cache", type(ui_bundle._gzip_cache)())
    monkeypatch.setattr(ui_bundle, "_gzip_cache_bytes", 0)
    rng = random.Random(1)
    for i in range(40):
        path = tmp_path / f"chunk{i}.js"
        body = bytes(rng.randrange(256) for _ in range(300))
        path.write_bytes(body)
        packed = ui_bundle._cached_gzip(path, path.stat(), body)
        assert gzip.decompress(packed) == body
        assert ui_bundle.gzip_cache_size() <= 4000
    assert ui_bundle.gzip_cache_size() == sum(len(v) for v in ui_bundle._gzip_cache.values())
    assert 0 < len(ui_bundle._gzip_cache) < 40


def test_the_largest_chunk_of_the_real_export_compresses_to_30_percent():
    """Measured on the export: the largest chunk is 2.57 MB raw, 0.65 MB gzip."""
    built = ROOT / "web" / "out" / "_next" / "static"
    chunks = sorted(built.rglob("*.js"), key=lambda p: p.stat().st_size) if built.is_dir() else []
    if not chunks:
        pytest.skip("this checkout has no web/out")
    raw = chunks[-1].read_bytes()
    assert len(gzip.compress(raw, compresslevel=6, mtime=0)) <= 0.3 * len(raw)


# ── criterion 13: VAF's own folder is built once ──────────────────────────────────

@pytest.fixture
def unbuilt(tmp_path, monkeypatch):
    """VAF's own folder missing, a web/ with a lockfile and node_modules, and an npm that
    records its runs and writes the export when `run build` is asked."""
    import threading

    from vaf.core import node_runtime
    web = tmp_path / "web"
    (web / "node_modules").mkdir(parents=True)
    (web / "package.json").write_text("{}", encoding="utf-8")
    (web / "package-lock.json").write_text("{}", encoding="utf-8")
    out = web / "out"
    use_bundle(monkeypatch, out)
    monkeypatch.setattr(ui_bundle, "web_dir", lambda: web)
    monkeypatch.setattr(node_runtime, "find", lambda name: "/opt/node/bin/npm")
    state = {"runs": [], "release": threading.Event(), "code": 0}

    def _run(args, **kwargs):
        import subprocess
        state["runs"].append(args[1:])
        state["release"].wait(10)
        if args[1:] == ["run", "build"] and state["code"] == 0:
            make_bundle(out)
        return subprocess.CompletedProcess(args, state["code"], b"", b"error: it broke\n")

    monkeypatch.setattr(ui_bundle.subprocess, "run", _run)
    return state


def _wait_for(state_name, seconds=5.0):
    import time
    deadline = time.monotonic() + seconds
    while ui_bundle.build_state()["state"] != state_name and time.monotonic() < deadline:
        time.sleep(0.02)
    return ui_bundle.build_state()


def test_build_once_per_process(unbuilt):
    """Two instances start (8001 and the internal channel, or a restart): one build. While it
    runs, every page is the splash with a 503 and a reload every 5 seconds.
    MUTATION: drop the state check under the lock - red."""
    import threading
    started = []
    threads = [threading.Thread(target=lambda: started.append(
        ui_bundle._real_start_build_if_missing())) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert started.count(True) == 1 and started.count(False) == 3
    client = TestClient(shared_app(), client=LOCAL)
    r = client.get("/settings")
    assert r.status_code == 503 and r.headers["retry-after"] == "5"
    assert '<meta http-equiv="refresh" content="5">' in r.text
    assert r.headers["cache-control"] == "no-store"
    assert "permissions-policy" not in r.headers
    unbuilt["release"].set()
    assert _wait_for("done")["state"] == "done"
    assert unbuilt["runs"] == [["run", "build"]]
    assert ui_bundle._real_start_build_if_missing() is False
    assert client.get("/login").status_code == 200


def test_what_a_failed_export_left_behind_is_built_again(unbuilt):
    """`next build` that stops while it copies files leaves a web/out with its assets and no
    index.html (measured: 169 files). The next start builds, as the installer says it will.
    MUTATION: call a folder built because it exists - red."""
    out = ui_bundle.own_bundle_dir()
    (out / "_next" / "static").mkdir(parents=True)
    (out / "_next" / "static" / "a.js").write_text("1", encoding="utf-8")
    unbuilt["release"].set()
    assert ui_bundle._real_start_build_if_missing() is True
    assert _wait_for("done")["state"] == "done"


def test_npm_ci_runs_first_when_the_packages_are_missing(unbuilt, tmp_path):
    import shutil
    shutil.rmtree(ui_bundle.web_dir() / "node_modules")
    unbuilt["release"].set()
    assert ui_bundle._real_start_build_if_missing() is True
    assert _wait_for("done")["state"] == "done"
    assert unbuilt["runs"] == [["ci"], ["run", "build"]]


def test_build_failure_page(unbuilt):
    """A failed build: 503 naming the cause and the log. MUTATION: answer the splash for a
    failed build - red."""
    unbuilt["code"] = 1
    unbuilt["release"].set()
    assert ui_bundle._real_start_build_if_missing() is True
    state = _wait_for("failed")
    assert state["state"] == "failed" and "exit code 1" in state["cause"]
    assert '"npm run build" in the web folder' in state["hint"]
    r = TestClient(shared_app(), client=LOCAL).get("/")
    assert r.status_code == 503
    assert "could not be built" in r.text and "exit code 1" in r.text
    assert "web_build_" in r.text and "refresh" not in r.text


def test_npm_missing_page(unbuilt, monkeypatch):
    from vaf.core import node_runtime
    monkeypatch.setattr(node_runtime, "find", lambda name: None)
    assert ui_bundle._real_start_build_if_missing() is True
    assert _wait_for("failed")["cause"].startswith("npm was not found")
    r = TestClient(shared_app(), client=LOCAL).get("/")
    assert r.status_code == 503 and "npm was not found" in r.text
    assert unbuilt["runs"] == []


def test_a_custom_folder_without_a_sign_in_page_has_vafs_built(unbuilt, tmp_path, monkeypatch):
    """The start of the services builds VAF's own folder for its sign-in page, and so does a
    request for `/login` when no start did. Until it is there the interface is served without
    the gate and `/login` is the splash, so nobody is locked out and nothing loops; a build
    that failed says why there. MUTATIONS: gate without looking whether a page exists; build
    for VAF's own interface only - red."""
    out = ui_bundle.own_bundle_dir()
    custom = make_bundle(tmp_path / "custom", login=False)
    use_custom_bundle(monkeypatch, out, custom)
    monkeypatch.setattr(ui_bundle, "start_build_if_missing", ui_bundle._real_start_build_if_missing)
    client = TestClient(shared_app(), client=LOCAL)
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 200 and ">index<" in page.text
    assert client.get("/logo.png").status_code == 200 and unbuilt["runs"] == []
    (custom / "logo.png").unlink()
    assert client.get("/logo.png").status_code == 404 and unbuilt["runs"] == []
    login = client.get("/login")
    assert login.status_code == 503 and ui_bundle.SPLASH_MESSAGE in login.text
    assert client.get("/", follow_redirects=False).status_code == 200
    unbuilt["release"].set()
    assert _wait_for("done")["state"] == "done" and unbuilt["runs"] == [["run", "build"]]
    assert ">login<" in client.get("/login").text
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    import shutil
    shutil.rmtree(out)
    ui_bundle._finish("idle")
    unbuilt["code"] = 1
    assert ui_bundle._real_start_build_if_missing() is True         # the start of the services
    assert _wait_for("failed")["state"] == "failed"
    login = client.get("/login")
    assert login.status_code == 503 and "exit code 1" in login.text
    assert client.get("/", follow_redirects=False).status_code == 200


def test_custom_dir_never_built(unbuilt, tmp_path, monkeypatch):
    """A folder of someone's own is never built, and beside one with its own sign-in page
    neither is VAF's own. MUTATION: build whatever folder is served - red."""
    custom = make_bundle(tmp_path / "custom")
    use_custom_bundle(monkeypatch, ui_bundle.own_bundle_dir(), custom)
    assert ui_bundle._real_start_build_if_missing() is False
    assert ui_bundle.build_state()["state"] == "idle" and unbuilt["runs"] == []
    (custom / "index.html").unlink()
    assert ui_bundle._real_start_build_if_missing() is False
    r = TestClient(shared_app(), client=LOCAL).get("/")
    assert r.status_code == 503 and "vaf server ui reset" in r.text


def test_the_services_start_asks_for_the_build():
    """The process services start the build; no other lane does. MUTATION: drop the call
    from _start_process_services - red."""
    import inspect

    from vaf.harness import web_server
    source = inspect.getsource(web_server._start_process_services)
    assert "ui_bundle.start_build_if_missing()" in source
    whole = inspect.getsource(web_server)
    assert whole.count("start_build_if_missing(") == 1


# ── criterion 2 and 12: no Node process anywhere ──────────────────────────────────

def test_no_node_child_started(monkeypatch, tmp_path):
    """The tray's window start, the headless start's helpers and the web lane of `vaf run`
    start no process: the backend serves the pages. The module that started `npm run start`
    is gone. MUTATION: call any `npm run start` again - red."""
    import subprocess
    import urllib.request

    import vaf.tray as tray
    from vaf.harness import desktop_window
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: spawned.append(a))
    navigated, shown = [], []
    monkeypatch.setattr(desktop_window, "navigate", navigated.append)
    monkeypatch.setattr(desktop_window, "show", lambda: shown.append(1))
    monkeypatch.setattr(desktop_window, "wait_for_window", lambda timeout_s: True)

    class _Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=None: _Answer())
    from vaf.network.binding import frontend_port
    tray._open_window_when_served()
    assert navigated == [f"http://127.0.0.1:{frontend_port()}"] and shown == [1]
    assert tray._web_ui_url() == f"http://127.0.0.1:{frontend_port()}"
    assert spawned == []
    assert not (ROOT / "vaf" / "harness" / "frontend_manager.py").exists()
    for rel in ("vaf/tray.py", "vaf/cli/cmd/run.py", "vaf/cli/tui_app/app.py",
                "vaf/harness/web_server.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "frontend_manager" not in text and '"start", "--"' not in text, rel
    import inspect
    assert "start_frontend" not in inspect.getsource(tray.run_headless)
    assert "start_frontend" not in inspect.getsource(tray.run_app)
    assert "stop_frontend" not in inspect.getsource(tray.quit_app)


# ── criterion 15: `vaf update` removes web/out ────────────────────────────────────

def test_update_invalidates_out(tmp_path):
    """The next start builds web/out again (the service is stopped before). .next/BUILD_ID
    goes too: an export build writes it, and a release from before the export (a downgrade)
    would `next start` on it. MUTATIONS: delete .next/BUILD_ID only; keep it - red."""
    from vaf.cli.cmd import update
    make_bundle(tmp_path / "web" / "out")
    (tmp_path / "web" / ".next").mkdir()
    (tmp_path / "web" / ".next" / "BUILD_ID").write_text("x", encoding="utf-8")
    update._invalidate_web_build(tmp_path)
    assert not (tmp_path / "web" / "out").exists()
    assert not (tmp_path / "web" / ".next" / "BUILD_ID").exists()
    update._invalidate_web_build(tmp_path)        # nothing there: no error
    import inspect
    source = inspect.getsource(update)
    assert source.count("_invalidate_web_build(root)") == 2   # the update and the rollback
    assert "remove web/out" in source


# ── criterion 16: the update dialog and the login page lost their port-3000 lanes ─

def test_no_direct_backend_voice_and_no_3000_redirect_in_the_web_interface():
    """The update dialog polled the backend's port directly while the Next server rebuilt
    after an update; the login page and the app sent a :3000 page to the HTTPS port. The
    backend serves the pages now, so all three are gone, and the catalogue keys only the
    direct poll used with them. MUTATION: leave the helper - red."""
    import json
    web = ROOT / "web"
    sources = {p: p.read_text(encoding="utf-8") for top in ("app", "components", "lib")
               for p in (web / top).rglob("*") if p.suffix in (".ts", ".tsx") and p.is_file()}
    assert not [p for p, text in sources.items() if "getApiDirectBase" in text]
    assert not [p for p, text in sources.items() if "port !== '3000'" in text]
    gone = ("waitingRebuilding", "waitingBackOld", "waitingBackendDone", "timeoutRebuildBody")
    for lang in ("de", "en", "tr", "zh", "ja", "ko", "th"):
        catalogue = json.loads((web / "messages" / f"{lang}.json").read_text(encoding="utf-8"))
        modal = catalogue["modals"]["updateRepair"]
        for key in gone:
            assert key not in json.dumps(catalogue), (lang, key)
        assert "waitingBody" in modal and "timeoutBody" in modal
    assert not [p for p, text in sources.items() for key in gone if key in text]

# ── criterion 18: no doc describes the Next.js server as current ──────────────────

_GONE = re.compile(r"(localhost|127\.0\.0\.1):3000\b|frontend_manager|FrontendManager|`next start`"
                   r"|\bnpm start\b|npm run start\b|web/proxy\.ts|app/api/\[\.\.\.path\]"
                   r"|VAF_WEB_UI_PORT|getApiDirectBase")
# The sections that name the old server as history, or the development server (`next dev`
# on 3000, admitted only through VAF_WEB_UI_DEV_ORIGIN), by (file, heading).
_HISTORY_OR_DEV = {
    ("docs/platform/STARTUP_SPLASH.md", "The problem it fixed (the `:3000` flash edge case)"),
    ("docs/setup/NETWORK_FEATURES.md", "Who the client is"),
    ("docs/setup/NETWORK_FEATURES.md", "CORS Configuration"),
    ("docs/web-ui/WEB_UI.md", "How the web interface is served"),
    ("docs/web-ui/WEB_UI.md", "Running Frontend Locally"),
    ("docs/web-ui/WEB_UI.md", "Building for Production"),
    ("docs/web-ui/WEB_UI.md", "Security"),
}


def test_no_doc_states_the_next_server_as_current():
    """A doc that still sends the reader to localhost:3000, `next start` or the frontend
    manager describes a server that is gone. MUTATION: leave one stale sentence (put
    `http://localhost:3000` back into docs/setup/FIRST_RUN.md) - red."""
    hits = []
    for path in sorted((ROOT / "docs").rglob("*.md")) + [ROOT / "README.md"]:
        rel = path.relative_to(ROOT).as_posix()
        heading = ""
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("#"):
                heading = line.lstrip("#").strip()
            if _GONE.search(line) and (rel, heading) not in _HISTORY_OR_DEV:
                hits.append(f"{rel}:{number} ({heading})")
    assert hits == [], hits


# ── review round: the gate, the 503 pages, the splash, the validators, the build state ─

def test_page_gate_refuses_a_token_of_another_type(client, standing):
    """A correctly signed token whose type is not "access" opens no page. MUTATION: drop the
    type check in _session_valid - red."""
    from vaf.auth.crypto import _get_jwt_secret, decode_token
    payload = dict(decode_token(_token()), type="refresh")
    token = jwt.encode(payload, _get_jwt_secret(), algorithm="HS256")
    r = client.get("/", headers=_cookie(token), follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login?reason=ended")


def test_a_redirect_is_never_cached(client):
    """A gate redirect depends on the cookie; a cached one would send a signed-in browser to
    /login again. MUTATION: drop Cache-Control from _redirect - red."""
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("header,expected", [
    ("gzip", True), ("gzip, deflate, br", True), ("*", True), ("gzip;q=0.5", True),
    ("gzip;q=0", False), ("gzip; q=0", False), ("*;q=0", False), ("identity", False), ("", False),
    ("*;q=1, gzip;q=0", False), ("gzip;q=0, *", False), ("gzip;q=nan", False),
    ("deflate, *;q=0.1", True),
])
def test_accept_encoding_weights(header, expected):
    """An explicit gzip weight wins over a wildcard (RFC 9110 12.5.3). MUTATIONS: ignore q=0;
    let the wildcard decide first - red."""
    assert ui_bundle._accepts_gzip(header) is expected


def test_the_validator_follows_the_folder_and_the_encoding(client, bundle, tmp_path, monkeypatch):
    """One ETag per folder, file version and encoding, and a 304 keeps Vary. A folder switch
    with the same file (size and time kept) is not answered 304. MUTATIONS: leave the folder
    or the encoding out of the ETag; drop Vary from the 304 - red."""
    import os
    import shutil
    path = "/_next/static/chunks/main.js"
    zipped = client.get(path, headers={"Accept-Encoding": "gzip"})
    plain = client.get(path, headers={"Accept-Encoding": "identity"})
    assert zipped.headers["etag"] != plain.headers["etag"]
    again = client.get(path, headers={"Accept-Encoding": "gzip",
                                      "If-None-Match": zipped.headers["etag"]})
    assert again.status_code == 304 and _varies_by_encoding(again)
    assert again.headers["vary"] == zipped.headers["vary"]     # a cache keeps the 304's
    assert client.get(path, headers={"Accept-Encoding": "identity",
                                     "If-None-Match": zipped.headers["etag"]}).status_code == 200
    other = tmp_path / "other"
    shutil.copytree(bundle, other)
    stat = (bundle / "_next/static/chunks/main.js").stat()
    os.utime(other / "_next/static/chunks/main.js", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    use_bundle(monkeypatch, other)
    moved = client.get(path, headers={"Accept-Encoding": "gzip",
                                      "If-None-Match": zipped.headers["etag"]})
    assert moved.status_code == 200 and moved.headers["etag"] != zipped.headers["etag"]


def test_a_folder_of_ones_own_is_never_cached_for_a_year(tmp_path, monkeypatch):
    """Only VAF's own export names its /_next/static files by their content. MUTATION: send
    immutable for every folder again - red."""
    from vaf.core.config import Config
    custom = make_bundle(tmp_path / "mine")
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: str(custom) if key == ui_bundle.CONFIG_KEY
        else real_get(cls, key, default)))
    monkeypatch.setattr(ui_bundle, "_memo", {})
    r = TestClient(shared_app(), client=LOCAL).get("/_next/static/chunks/page.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_the_auth_exemption_reads_the_scope_path(monkeypatch, local_network_on):
    """The exemption decides on the path the router routes, never on request.url, which is
    rebuilt from the Host header (a Starlette that took `Host: x?` would turn /api/users into a
    page there). MUTATION: decide on request.url.path again - red."""
    from starlette.datastructures import URL
    from starlette.requests import HTTPConnection
    monkeypatch.setattr(HTTPConnection, "url", property(lambda self: URL("http://x/_next/x")))
    device = TestClient(shared_app(), client=("192.168.1.50", 40000))
    assert device.get("/api/users").status_code == 401


def test_503_pages_name_paths_only_to_this_machine(unbuilt, monkeypatch):
    """The folder and the build log name this machine's user and checkout: this machine gets
    them and the command, another device a generic sentence. MUTATION: give every client the
    detailed text - red."""
    unbuilt["code"] = 1
    unbuilt["release"].set()
    assert ui_bundle._real_start_build_if_missing() is True
    assert _wait_for("failed")["state"] == "failed"
    here = TestClient(shared_app(), client=LOCAL).get("/")
    assert here.status_code == 503 and "web_build_" in here.text and "npm run build" in here.text
    assert here.text.count("start VAF again") == 1
    lan = TestClient(shared_app(), client=("192.168.1.50", 40000))
    with monkeypatch.context() as m:
        from vaf.core.config import Config
        real_get_bool = Config.get_bool.__func__
        m.setattr(Config, "get_bool", classmethod(
            lambda cls, key, default=False: True if key == "local_network_enabled"
            else real_get_bool(cls, key, default)))
        there = lan.get("/")
    assert there.status_code == 503
    assert str(ui_bundle.own_bundle_dir()) not in there.text and "web_build_" not in there.text
    assert "npm" not in there.text and "not available yet" in there.text
    assert '<meta name="color-scheme" content="light dark">' in there.text


def test_the_served_splash_starts_still_says_what_happens_and_follows_dark(unbuilt):
    """The refresh variant shows no intro (no black flash every 5 s), names what is going
    on, and follows a dark theme; the desktop's own splash.html keeps its intro. MUTATIONS:
    drop the injected style; drop the message - red."""
    assert ui_bundle._real_start_build_if_missing() is True
    r = TestClient(shared_app(), client=LOCAL).get("/settings")
    assert r.status_code == 503 and '<meta http-equiv="refresh" content="5">' in r.text
    assert ".bg{animation:none!important" in r.text and ".stage{animation:none!important" in r.text
    assert ui_bundle.SPLASH_MESSAGE in r.text and "about a minute" in r.text
    assert "prefers-color-scheme:dark" in r.text and "vaf_theme" in r.text
    own = (ROOT / "vaf" / "media" / "splash.html").read_text(encoding="utf-8")
    assert ".bg{animation:none!important;background" not in own and "refresh" not in own
    unbuilt["release"].set()
    assert _wait_for("done")["state"] == "done"


def test_a_reset_to_vafs_own_builds_it_without_a_restart(unbuilt, monkeypatch):
    """A start with a folder of one's own skips the build; `vaf server ui reset` while VAF
    runs selects the unbuilt web/out, and the next page starts the one build. MUTATION: no
    build from a request - red."""
    monkeypatch.setattr(ui_bundle, "start_build_if_missing", ui_bundle._real_start_build_if_missing)
    r = TestClient(shared_app(), client=LOCAL).get("/")
    assert r.status_code == 503 and ui_bundle.SPLASH_MESSAGE in r.text
    unbuilt["release"].set()
    assert _wait_for("done")["state"] == "done"
    assert unbuilt["runs"] == [["run", "build"]]


def test_one_reading_of_the_build_state_per_answer(unbuilt, monkeypatch):
    """A build that finishes between the check and the page must not end on a 503 page that
    never reloads: the page is chosen from the state that was read. MUTATION: read the state
    again in _unavailable - red."""
    readings = iter([{"state": "building"}, {"state": "building"}, {"state": "done"}])
    monkeypatch.setattr(ui_bundle, "build_state", lambda: dict(next(readings, {"state": "done"})))
    r = TestClient(shared_app(), client=LOCAL).get("/")
    assert r.status_code == 503 and '<meta http-equiv="refresh" content="5">' in r.text


def test_a_build_that_cannot_start_does_not_stay_building(unbuilt, monkeypatch):
    """A thread that cannot be started, or a step before npm that raises, ends as "failed";
    "building" would answer the splash for ever. MUTATIONS: no guard around the thread start;
    no guard around the build - red."""
    import threading

    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(threading, "Thread", _NoThread)
        assert ui_bundle._real_start_build_if_missing() is False
    assert ui_bundle.build_state()["state"] == "failed"
    monkeypatch.setitem(ui_bundle._build, "state", "idle")
    from vaf.core import node_runtime

    def _broken(*a, **k):
        raise OSError("no environment")
    monkeypatch.setattr(node_runtime, "child_env", _broken)
    assert ui_bundle._real_start_build_if_missing() is True
    assert _wait_for("failed")["state"] == "failed"


def test_a_failed_npm_ci_is_never_retried_with_install(unbuilt, tmp_path, monkeypatch):
    """npm install rewrites the lockfile, and a dirty lockfile stops every later `vaf update`.
    The half-installed node_modules a failed ci leaves goes, so the next start installs again
    instead of building against it. MUTATIONS: fall back to npm install; keep the partial
    node_modules; name "npm run build" in the hint, which cannot work without the packages -
    red."""
    import shutil
    import subprocess
    modules = ui_bundle.web_dir() / "node_modules"
    shutil.rmtree(modules)

    def _partial_ci(args, **kwargs):
        unbuilt["runs"].append(args[1:])
        (modules / "half-installed").mkdir(parents=True)
        return subprocess.CompletedProcess(args, 1, b"", b"npm error\n")

    monkeypatch.setattr(ui_bundle.subprocess, "run", _partial_ci)
    assert ui_bundle._real_start_build_if_missing() is True
    state = _wait_for("failed")
    assert unbuilt["runs"] == [["ci"]] and "npm ci" in state["cause"]
    assert not modules.exists()
    assert "npm run build" not in state["hint"] and "start VAF again" in state["hint"]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs a folder its owner cannot write: POSIX file modes, not root")
def test_a_half_install_that_cannot_be_removed_is_named(unbuilt, monkeypatch):
    """When the half-installed node_modules cannot be removed, the next start would build
    against it, so the hint names the folder to remove instead of promising a new install.
    MUTATION: keep the install hint whatever the removal left - red."""
    import shutil
    import subprocess
    modules = ui_bundle.web_dir() / "node_modules"
    shutil.rmtree(modules)
    locked = modules / "locked"

    def _partial_ci(args, **kwargs):
        unbuilt["runs"].append(args[1:])
        (locked / "pkg").mkdir(parents=True)
        locked.chmod(0o500)
        return subprocess.CompletedProcess(args, 1, b"", b"npm error\n")

    monkeypatch.setattr(ui_bundle.subprocess, "run", _partial_ci)
    try:
        assert ui_bundle._real_start_build_if_missing() is True
        state = _wait_for("failed")
        assert modules.is_dir()
        assert f"could not remove the half-installed folder {modules}; remove it" in state["hint"]
        assert "installs the packages anew" in state["hint"]
    finally:
        locked.chmod(0o700)


def test_the_window_waits_for_its_creation_and_falls_back_to_the_browser(monkeypatch):
    """The backend can answer before run_app created the window, and navigate() does nothing
    before that; without a window the browser opens the address. MUTATIONS: navigate without
    waiting; fall back to open_webui (which only shows the window) - red."""
    import urllib.request
    import webbrowser

    import vaf.tray as tray
    from vaf.harness import desktop_window

    class _Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=None: _Answer())
    navigated, opened, waited = [], [], []
    monkeypatch.setattr(desktop_window, "navigate", navigated.append)
    monkeypatch.setattr(desktop_window, "show", lambda: None)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(desktop_window, "wait_for_window",
                        lambda timeout_s: waited.append(timeout_s) or False)
    tray._open_window_when_served()
    assert waited == [tray.WINDOW_WAIT_S] and navigated == [] and opened == [tray._web_ui_url()]
    monkeypatch.setattr(desktop_window, "wait_for_window", lambda timeout_s: True)
    tray._open_window_when_served()
    assert navigated == [tray._web_ui_url()] and len(opened) == 1


def test_wait_for_window_sees_the_window(monkeypatch):
    from vaf.harness import desktop_window
    monkeypatch.setattr(desktop_window, "_window", None)
    assert desktop_window.wait_for_window(0.05) is False
    monkeypatch.setattr(desktop_window, "_window", object())
    assert desktop_window.wait_for_window(0.05) is True


# ── review round 2: the scanner's cost, the script end tag, weak validators ─────────


_SHAPES = {
    "unclosed-links": lambda n: b"<link " * n,
    "unclosed-rel": lambda n: b"<link rel=" * n,
    "one-tag-many-rel": lambda n: b"<link " + b"rel=aaaa " * n + b">",
    "links-in-a-link": lambda n: b"<link a=b " * n + b">",
    "long-name": lambda n: b"<link " + b"a" * (6 * n) + b">",
    "unclosed-scripts": lambda n: b"<script " * n,
    "unclosed-comments": lambda n: b"<!--" * n,
    "many-scripts": lambda n: b"<script>x</script>" * n,
    # The quote-aware reading of every tag.
    "quoted-tags": lambda n: b'<div title="<script>">' * n,
    "unclosed-quote": lambda n: b'<div title="' + b"<script>" * n,
    "quoted-gt": lambda n: b'<link title=">" as=script>' * n,
    "slash-equals": lambda n: b"<link rel/ = x/as=script>" * n,
    "leading-equals": lambda n: b"<link\t=\nas=SCRIPT>" * n,
    "many-quoted-values": lambda n: b"<link " + b"a='1' " * n + b">",
    "equals-runs": lambda n: b"<link " + b"= " * n + b">",
    "vertical-tabs": lambda n: b"<script\x0bsrc=x>" * n,
    "end-tags-with-values": lambda n: b'</a x=">">' * n,
    "text-elements": lambda n: b"<style>x</style><textarea><script></textarea>" * n,
    "unclosed-text-element": lambda n: b"<title>" + b"<script>" * n,
    "abrupt-comments": lambda n: b"<!-->" * n,
    "bogus-comments": lambda n: b"<!x></ y><?z>" * n,
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_nonce_scan_is_linear(shape):
    """Pinned by growth, the house form of a cost gate (tests/command_cost.py): four times
    the input costs at most eight times the time, between the linear ratio and the quadratic
    one. Each shape took seconds or never finished at 6,500 to 20,000 repeats when an unclosed
    `<link` searched to the end per occurrence and the rel pattern backtracked. MUTATIONS:
    copy only up to the link's name and go on scanning; read rel with the backtracking
    pattern - red."""
    from command_cost import best_cpu_time, cpu_clock_step
    build = _SHAPES[shape]
    short_page, long_page = build(2_500), build(10_000)
    assert ui_bundle.insert_nonce(long_page, "N").replace(b' nonce=N ', b"") == long_page
    short = max(best_cpu_time(lambda: ui_bundle.insert_nonce(short_page, "N")),
                4 * cpu_clock_step())
    long = best_cpu_time(lambda: ui_bundle.insert_nonce(long_page, "N"), bound=8 * short)
    assert long <= 8 * short, (shape, short, long)


def test_a_script_ends_only_at_its_own_end_tag():
    """`</scripture>` inside a script's text is data: the link after it is not stamped, and
    the string keeps its quotes. MUTATION: end the script text at any `</script` - red."""
    page = b'<script>const markup = "</scripture><link rel=modulepreload>";</script><p>x</p>'
    out = ui_bundle.insert_nonce(page, "N")
    assert out == page.replace(b"<script>", b'<script nonce=N >', 1)


def test_a_weak_validator_matches():
    """A browser may send the validator back as weak (`W/`). MUTATION: compare without
    stripping W/ - red."""
    assert ui_bundle._etag_matches('W/"abc"', '"abc"')
    assert ui_bundle._etag_matches('"x", W/"abc"', '"abc"')
    assert not ui_bundle._etag_matches('W/"abd"', '"abc"')


_VAF_COMMANDS = [
    ("/venv/bin/python -m vaf.main tray", True),
    ("/venv/bin/python3.13 -u -m vaf.main tray", True),
    ("/venv/bin/python3 -mvaf.main tray", True),
    ("/venv/bin/python -X utf8 -Wignore -m vaf.main tray", True),
    ("/venv/bin/python -um vaf.main tray", True),
    ("/usr/bin/python3 --check-hash-based-pycs always -m vaf.main tray", True),
    ("/opt/python/bin/python3.13t -m vaf.main tray", True),
    ("/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/"
     "Python -m vaf.main tray", True),
    # The console script as ps shows it: the kernel runs it through its shebang interpreter.
    ("/home/user/venv/bin/python /home/user/venv/bin/vaf run --web", True),
    ("/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/"
     "Python /Users/user/venv/bin/vaf tray", True),
    ("vaf tray", True),
    # The package folder, how VAF starts itself.
    ("/home/user/VAF/venv/bin/python /home/user/VAF/vaf tray --no-top", True),
    ("/home/user/VAF/venv/bin/python3 /home/user/VAF/vaf subagent run coding_agent", True),
    ("/usr/bin/python3 -X utf8 -u /home/user/VAF/vaf run", True),
    ("/usr/bin/python3 -c pass /home/user/VAF/vaf tray", False),
    ("/usr/bin/python3 /srv/tool.py /home/user/VAF/vaf tray", False),
    ("/usr/bin/python3 -W /home/user/VAF/vaf tray", False),
    ("/bin/bash /home/user/VAF/vaf tray", False),
    ("/usr/bin/python3 /home/user/VAF/vaf/main.py run", False),
    # `-m vaf.main` as an argument: behind another program, after a script, after -c, or the
    # value of -W.
    ("/usr/bin/ruby /srv/app.rb -m vaf.main", False),
    ("/usr/bin/node /srv/s.js -mvaf.main", False),
    ("/usr/bin/perl -e 1 -m vaf.main", False),
    ("/usr/bin/python3 /srv/other.py -m vaf.main", False),
    ("/usr/bin/python3 /srv/tool.py --relay -m vaf.main", False),
    ("/usr/bin/python3 -c pass -m vaf.main", False),
    ("/usr/bin/python3 -W -m vaf.main", False),
    ("/usr/bin/node /opt/python-bridge/s.js -m vaf.main", False),
    ("/usr/bin/ruby /srv/Python /srv/x.rb -m vaf.main", False),
    ("/home/user/python-projects/runner -m vaf.main", False),
    # A program whose name only starts with "python" is no interpreter.
    ("/usr/local/bin/python-bridge -m vaf.main", False),
    ("/usr/local/bin/pythonista /srv/vaf", False),
    # "vaf" or "vaf.main" inside a path or a word.
    ("/home/user/vafstuff/server.py", False),
    ("/usr/bin/node /home/user/vaf-site/server.js", False),
    ("python3 -m http.server 8005", False),
    ("/usr/bin/ruby /tmp/vaf.main-tools/server.rb", False),
    ("/usr/bin/python3 /srv/tools/vaf.main.py", False),
    ("/usr/bin/python3 -m vaf.mainline", False),
    ("/usr/bin/node /home/user/bin/vaf", False),
    ("/usr/bin/python3 /srv/run.py --config /home/user/vaf", False),
]
_CHECKOUT = "/home/user/My Apps/VAF"
# Arguments with a space in them, as (arguments, VAF by the exact ones, VAF by a joined line).
_VAF_ARGUMENTS = [(row.split(" "), vaf, vaf) for row, vaf in _VAF_COMMANDS] + [
    (["/usr/bin/python3", "/srv/vaf backup/run.py"], False, False),
    (["/usr/bin/python3", "-u", "/srv/tools/vaf old/serve.py", "8005"], False, False),
    (["/usr/bin/python3", "/srv/run.py", "a b /home/user/VAF/vaf tray"], False, False),
    (["/usr/bin/python3", "-W", "ignore -m vaf.main", "/srv/run.py"], False, True),
    # This checkout, with a space in its path, and what only looks like it.
    ([f"{_CHECKOUT}/venv/bin/python", f"{_CHECKOUT}/vaf", "tray"], True, True),
    (["/usr/bin/python3", f"{_CHECKOUT}/vaf", "run", "-p", "a * b"], True, True),
    ([f"{_CHECKOUT}/venv/bin/python", "-m", "vaf.main", "tray"], True, True),
    (["/usr/bin/python3", f"{_CHECKOUT}/tools/run.py", "tray"], False, False),
    (["/usr/bin/python3", "/srv/run.py", f"{_CHECKOUT}/vaf", "tray"], False, False),
    (["/usr/bin/vim", f"{_CHECKOUT}/vaf"], False, False),
    # Named boundary of the joined line (macOS): another checkout with a space in its path.
    (["/usr/bin/python3", "/home/user/Other Apps/VAF/vaf", "tray"], True, False),
    (["/Users/user/Library/Application Support/vaf/venv/bin/python", "-m", "vaf.main", "tray"],
     True, False),
]


def _bash():
    import shutil
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash on this machine")
    return bash


def _in_the_shells_words(folder: Path) -> str:
    """The path of `folder` as the shell itself writes it, asked the way vaf.sh finds its own
    folder (`cd ... && pwd`). Git's bash says /c/Users/... where Python says C:\\Users\\...,
    and the script rightly takes a word that does not begin with / for no absolute path."""
    import subprocess
    done = subprocess.run([_bash(), "-c", 'cd "$1" && pwd', "bash", folder.as_posix()],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.rstrip("\n")


def _vaf_sh_block(script: str, first: str, last: str) -> str:
    start = script.index(first)
    return script[start:script.index(last, start) + len(last)]


def _vaf_sh_readers(tmp_path, processes: dict, exact: bool) -> str:
    """vaf.sh's own reading of a process's arguments, over recorded ones ({pid: arguments}) in
    place of the process table. exact: each argument by itself, as Linux tells them. Else the
    joined line of `ps`, as on macOS, where every `.../vaf` the arguments name by itself
    exists (the package folder, or the console script in a bin folder)."""
    import shlex
    script = (ROOT / "vaf.sh").read_text(encoding="utf-8")
    code = _vaf_sh_block(script, "process_arguments() {", "vaf_python_pids() {")
    code += _vaf_sh_block(script, "vaf_python_pids() {", "\n}\n")[len("vaf_python_pids() {"):]
    table, lines, files = tmp_path / "proc", [], tmp_path / "files"
    files.mkdir()
    root = _in_the_shells_words(files)
    for pid, arguments in processes.items():
        if exact:
            (table / str(pid)).mkdir(parents=True)
            (table / str(pid) / "cmdline").write_bytes("".join(a + "\0" for a in arguments).encode())
            continue
        shown = []
        for argument in arguments:
            argument = argument.replace(_CHECKOUT, root + _CHECKOUT)
            if argument.startswith("/") and argument.endswith("/vaf") and " " not in argument:
                named = files / argument[1:]
                argument = root + argument
                if named.parent.name != "bin":
                    named = named / "__main__.py"
                named.parent.mkdir(parents=True, exist_ok=True)
                named.touch()
            shown.append(argument)
        lines.append(f'"args= {pid}") echo {shlex.quote(" ".join(shown))} ;;')
        lines.append(f'"comm= {pid}") echo {shlex.quote(arguments[0] if arguments else "")} ;;')
    package = files / _CHECKOUT[1:] / "vaf"
    package.mkdir(parents=True)
    (package / "__main__.py").touch()
    if exact:
        lines = [f'"comm= {pid}") echo {shlex.quote(a[0] if a else "")} ;;'
                 for pid, a in processes.items()]
    assert code.count("/proc/$1/cmdline") == 2
    code = code.replace("/proc/", f"{table}/")
    return (f"DIR={shlex.quote(root + _CHECKOUT)}\n"
            'ps() { case "$2 $4" in\n' + "\n".join(lines) + "\nesac; }\n"
            "ok() { :; }\nwarn() { echo \"$1\"; }\nsleep() { :; }\n" + code + "\n")


def _in_bash(tmp_path, code: str) -> str:
    """Run from a file: Windows takes no command line over 32767 characters, and Git's bash there
    ran only the first 8 KB of a script of 12.6 KB after `-c`: the text ended inside the line
    that defines `process_arguments`, which it then took for a command."""
    import subprocess
    script = tmp_path / "block.sh"
    script.write_bytes(code.encode("utf-8"))

    def run(*options, command=None):
        argv = [_bash(), *options, *(["-c", command] if command else [script.as_posix()])]
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              errors="backslashreplace", timeout=60)
        # Shown by pytest with a failure alone, a wrong answer included: the whole look there is
        # at a system nobody can sit at.
        print(f"{argv!r}\n  exit {done.returncode}, output {done.stdout[-3000:]!a}\n"
              f"  errors {done.stderr[-3000:]!a}")
        return done

    done = run("-eu")
    print(f"PATH={os.environ.get('PATH')!a}\n" + "\n".join(
        f"{no:4} {ascii(line)}" for no, line in enumerate(code.splitlines()[:260], 1)))
    if done.returncode:
        run("-n")                       # what it cannot read
        run("-eux")                     # and how far it came
        run(command="uname -a; bash --version; command -v seq sed cat")
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize("exact", [True, False], ids=["exact", "joined"])
def test_vaf_sh_stops_only_vafs_own_listeners(tmp_path, exact):
    """`vaf.sh stop` frees a port only from VAF's own listener (8005 may be another program's
    while VAF runs without TLS). Another program is left running and named by its executable
    (`ps -o comm=`), without a name when ps has none. The script's own port block runs over
    recorded arguments. MUTATIONS: decide by the joined line on Linux too; accept a script
    whose path merely begins like VAF's in the joined line; accept `-m vaf.main` behind any
    program or after a script; take any name starting with python for an interpreter; leave the
    program out of the message - red."""
    rows = _VAF_ARGUMENTS + [(["/opt/llama/llama-server", "-m", "model.gguf"], True, True),
                             ([], False, False)]
    block = _vaf_sh_block((ROOT / "vaf.sh").read_text(encoding="utf-8"),
                          'process_arguments "$PID_ON_PORT"', "\n            fi\n")
    code = _vaf_sh_readers(tmp_path, {pid: row[0] for pid, row in enumerate(rows, 100)}, exact)
    code += 'kill() { echo STOP; }\nPORT=8005\n'
    for pid in range(100, 100 + len(rows)):
        code += f"PID_ON_PORT={pid}\n{block}\n"
    said = _in_bash(tmp_path, code).splitlines()
    for pid, ((arguments, by_exact, by_line), line) in enumerate(zip(rows, said, strict=True), 100):
        if by_exact if exact else by_line:
            assert line == "STOP", arguments
        elif arguments:
            name = arguments[0].rsplit("/", 1)[-1]
            assert line == (f"Port 8005 is held by another program (PID {pid}, {name}), left "
                            "running"), arguments
        else:
            assert line == f"Port 8005 is held by another program (PID {pid}), left running"


@pytest.mark.parametrize("exact", [True, False], ids=["exact", "joined"])
def test_vaf_sh_stops_only_python_running_vaf(tmp_path, exact):
    """`vaf.sh stop` ends every Python running VAF (its package folder, the vaf script, the
    vaf.main module) and nothing else, whatever pgrep, which sees the joined line, proposes.
    The script's own block runs with recorded arguments and a recorded kill. MUTATIONS: end
    what pgrep names without looking at the arguments; the module form alone - red."""
    rows = _VAF_ARGUMENTS
    block = _vaf_sh_block((ROOT / "vaf.sh").read_text(encoding="utf-8"),
                          "    # 4. Stop any remaining VAF Python processes", "\n    fi\n")
    code = _vaf_sh_readers(tmp_path, {pid: row[0] for pid, row in enumerate(rows, 100)}, exact)
    code += (f'pgrep() {{ seq 100 {99 + len(rows)}; }}\n'
             'xargs() { echo "$*" $(cat); }\n' + block)
    expected = [str(pid) for pid, (arguments, by_exact, by_line) in enumerate(rows, 100)
                if (by_exact if exact else by_line) and arguments[0] != "vaf"]
    assert _in_bash(tmp_path, code).splitlines() == [
        " ".join(["kill", signal, *expected]) for signal in ("-TERM", "-KILL")]
    assert "pgrep -f vaf " in (ROOT / "vaf.sh").read_text(encoding="utf-8")


def test_the_mac_tray_matches_vafs_processes_by_whole_words():
    """The Mac tray's isVafProcess, read as text (no Swift compiler here): a Python
    interpreter as the program before `-m vaf.main` is looked for, only interpreter options
    between them, never `vaf.main` anywhere in the line; the package folder or the console
    script directly behind a Python interpreter. The quit's name-matching pkills carry their known-gap
    note. MUTATIONS: contains "vaf.main" again; look for `-m vaf.main` in any word; drop the
    interpreter arm - red."""
    source = (ROOT / "scripts" / "macos" / "VAFTray.swift").read_text(encoding="utf-8")
    body = source[source.index("func isVafProcess"):source.index("@objc func openWebUI")]
    assert 'contains("vaf.main")' not in body and 'contains("-mvaf.main")' not in body
    assert "zip(words" not in body
    guard = body.index("guard isInterpreter, words.count > 1 else { return false }")
    assert guard < body.index('words[1].hasSuffix("/vaf")') < body.index('if letter == "m"')
    assert 'let isInterpreter = name == "Python" || (name.hasPrefix("python")' in body
    assert '$0 == "." || ($0.isASCII && $0.isNumber)' in body
    assert 'guard word.hasPrefix("-"), word != "-", word != "--" else { return false }' in body
    assert 'guard letter == "W" || letter == "X" else { return false }' in body
    quit_body = source[source.index("@objc func quitApp"):]
    assert quit_body.index("Known gap:") < quit_body.index('"python.*vaf"')
