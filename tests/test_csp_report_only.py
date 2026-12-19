# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A script policy that only reports, first.

Pages carried `frame-ancestors 'none'` and nothing about scripts. Every page now carries a
report-only Content-Security-Policy with a fresh nonce, put on every script tag of the page by
the server that serves it (vaf/harness/ui_bundle.py; it was web/lib/csp.ts and web/proxy.ts
while a Next.js server rendered the pages), and what it would have blocked lands in the webui
log through POST /api/security/csp-report: deduplicated, capped, without query strings. It
blocks nothing yet; the reports are what an enforcing policy will be measured against.
"""
import json
import re
from pathlib import Path

import pytest

from auth_harness import Harness

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def test_pages_get_a_report_only_policy():
    """A fresh nonce per call, the directives and the report path.
    MUTATION: make the nonce once at module load - red."""
    from vaf.harness import ui_bundle
    a, b = ui_bundle.new_nonce(), ui_bundle.new_nonce()
    assert a != b and len(a) == 22 and re.fullmatch(r"[A-Za-z0-9_-]+", a)
    policy = ui_bundle.report_only_policy(a)
    directives = dict(d.split(" ", 1) for d in policy.split("; "))
    assert directives["script-src"] == f"'self' 'nonce-{a}' 'strict-dynamic'"
    assert "'unsafe-eval'" not in policy
    assert directives["style-src"] == "'self' 'unsafe-inline'"
    assert directives["object-src"] == "'none'" and directives["frame-ancestors"] == "'none'"
    assert directives["report-uri"] == "/api/security/csp-report"
    assert "ws://127.0.0.1:*" in directives["connect-src"] and "wss://localhost:*" in directives["connect-src"]


def test_the_page_policy_is_wired_report_only(tmp_path, monkeypatch):
    """A served page: the header is report-only, the nonce is made per page and stands on every
    script tag, the only enforcing policy is frame-ancestors, an API answer gets none, and a
    ran-out cookie says why. The web build renders once and carries no nonce of its own.
    MUTATION: name the header Content-Security-Policy; make the nonce once at module load;
    drop the reason from the redirect - red."""
    from starlette.testclient import TestClient

    from server_app import shared_app
    from ui_bundle_fixture import make_bundle, use_bundle
    use_bundle(monkeypatch, make_bundle(tmp_path / "out"))
    client = TestClient(shared_app(), client=("127.0.0.1", 50000))
    pages = [client.get("/login") for _ in range(2)]
    nonces = []
    for page in pages:
        policy = page.headers["content-security-policy-report-only"]
        nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
        # Every script tag; the fixture's '<script>' inside a script's text is data.
        assert page.text.count(f'<script nonce={nonce} ') == (
            page.text.count("<script") - page.text.count("'<script>'"))
        assert page.headers["content-security-policy"] == "frame-ancestors 'none'"
        nonces.append(nonce)
    assert nonces[0] != nonces[1], "a nonce per page"
    assert "content-security-policy-report-only" not in client.get("/api/version").headers
    r = client.get("/", headers={"Cookie": "vaf_token=a.b.c"}, follow_redirects=False)
    assert r.headers["location"] == "/login?reason=ended"
    layout = (WEB / "app" / "layout.tsx").read_text(encoding="utf-8")
    assert "export default function RootLayout" in layout
    assert "headers()" not in layout and "nonce=" not in layout
    for gone in ("proxy.ts", "lib/csp.ts"):
        assert not (WEB / gone).exists(), gone


@pytest.fixture
def sink(monkeypatch):
    """The report route behind the network layers, a signed-in browser, and the webui log."""
    import vaf.api.security_routes as security_routes
    import vaf.core.log_helper as log_helper
    lines = []
    monkeypatch.setattr(log_helper, "append_domain_log", lambda domain, message: lines.append((domain, message)))
    monkeypatch.setattr(security_routes, "_csp_day", {"day": "", "seen": set(), "dropped_said": False})
    h = Harness(monkeypatch)
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    app = h.app(extra_routes=[("/api/security/csp-report", security_routes.csp_report, ["POST"])])
    browser = h.client("192.168.94.1", app=app)
    h.sign_in(browser, "alice", "alice-password-1", None)
    return h, app, browser, lines


def _report(directive="script-src-elem", blocked="https://cdn.example/x.js", page="https://10.0.0.2:8443/"):
    return {"csp-report": {"effective-directive": directive, "blocked-uri": blocked, "document-uri": page,
                           "violated-directive": directive}}


def _post(client, body, **kw):
    return client.post("/api/security/csp-report", content=json.dumps(body),
                       headers={"Content-Type": "application/csp-report"}, **kw)


def test_the_report_sink_dedupes_caps_and_strips(sink):
    """MUTATION: no dedupe; keep the query; read a declared oversize body - red."""
    from vaf.api.security_routes import CSP_REPORT_DAILY_LINES
    h, app, browser, lines = sink
    for _ in range(3):
        assert _post(browser, _report()).status_code == 204
    assert lines == [("webui", '[CSP] reported by "alice": script-src-elem blocked '
                               "https://cdn.example/x.js on https://10.0.0.2:8443/")]
    _post(browser, _report(blocked="https://other.example/y.js?token=secret#frag",
                           page="https://10.0.0.2:8443/chat?id=1"))
    assert lines[-1] == ("webui", '[CSP] reported by "alice": script-src-elem blocked '
                                  "https://other.example/y.js on https://10.0.0.2:8443/chat")
    assert "secret" not in str(lines)
    # The Reporting API's shape is read too.
    _post(browser, [{"type": "csp-violation", "body": {"effectiveDirective": "img-src",
                                                         "blockedURL": "https://img.example/a.png",
                                                         "documentURL": "https://10.0.0.2:8443/"}}])
    assert lines[-1][1] == ('[CSP] reported by "alice": img-src blocked https://img.example/a.png '
                            "on https://10.0.0.2:8443/")
    # A body over 16 KiB, declared or sent in pieces, is refused and not written.
    before = len(lines)
    big = _report(blocked="https://cdn.example/" + "x" * 17 * 1024)
    assert _post(browser, big).status_code == 413
    pieces = iter([json.dumps(big).encode()[i:i + 4096] for i in range(0, 18 * 1024, 4096)])
    r = browser.post("/api/security/csp-report", content=pieces,
                     headers={"Content-Type": "application/csp-report"})
    assert r.status_code == 413 and len(lines) == before
    # The day's cap: then one line that says so, then nothing.
    n = 0
    while len(lines) < CSP_REPORT_DAILY_LINES:
        n += 1
        _post(browser, _report(blocked=f"https://cdn.example/{n}.js"))
    for k in range(3):
        _post(browser, _report(blocked=f"https://late.example/{k}.js"))
    assert len(lines) == CSP_REPORT_DAILY_LINES + 1
    assert "further CSP reports today are dropped" in lines[-1][1]


def test_a_stranger_cannot_write_reports(sink):
    h, app, _browser, lines = sink
    r = _post(h.client("192.168.94.9", app=app), _report())
    assert r.status_code == 401 and lines == []


def test_a_report_is_one_log_line(sink):
    """A line break in a field cannot forge a second line."""
    _h, _app, browser, lines = sink
    _post(browser, _report(blocked="https://cdn.example/a.js\n2026-01-01 [CSP] forged", directive="script-src\nx"))
    assert len(lines) == 1 and "\n" not in lines[0][1]


def test_a_report_keeps_no_credentials_and_names_who_sent_it(sink):
    """A URL in a report can carry `user:password@`; the line keeps origin and path only. Any
    signed-in account can write lines, so each names its reporter, and the machine itself is
    "this machine". MUTATION: rebuild the origin from netloc; drop the reporter - red."""
    h, app, browser, lines = sink
    _post(browser, _report(blocked="https://user:s3cret@evil.example:8080/p?q=1#f"))
    assert lines[-1][1] == ('[CSP] reported by "alice": script-src-elem blocked '
                            "https://evil.example:8080/p on https://10.0.0.2:8443/")
    assert "s3cret" not in str(lines)
    _post(h.client(None, app=app), _report())
    assert lines[-1][1].startswith("[CSP] reported by this machine: script-src-elem blocked")


def test_a_report_cannot_pose_as_another_reporter(sink):
    """The reporter comes first and the sender's fields hold no space, so text in a reported
    URL cannot read as the reporter. MUTATION: the reporter at the end again; keep spaces in
    a field - red."""
    _h, _app, browser, lines = sink
    _post(browser, _report(blocked="https://x.example/ (reported by this machine)",
                           directive="script-src-elem  'unsafe-inline'"))
    assert lines[-1][1] == ('[CSP] reported by "alice": script-src-elem blocked '
                            "https://x.example/%20(reported%20by%20this%20machine) on "
                            "https://10.0.0.2:8443/")
    assert lines[-1][1].count(" ") == 8


def test_a_url_the_parser_refuses_is_written_as_unknown_and_the_batch_goes_on(sink):
    """urlsplit raises on an unbalanced or non-IP bracketed host; one such field must not turn
    the route into a 500 and drop the rest of the batch. MUTATION: drop the ValueError guard
    around the parse - red."""
    _h, _app, browser, lines = sink
    r = _post(browser, [_report(blocked="https://[abc/x.js"), _report(page="//[x"),
                        _report(blocked="https://ok.example/y.js")])
    assert r.status_code == 204
    assert lines[0][1] == ('[CSP] reported by "alice": script-src-elem blocked - '
                           "on https://10.0.0.2:8443/")
    assert lines[-1][1].endswith("blocked https://ok.example/y.js on https://10.0.0.2:8443/")
