# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""render_check names every request a page sends to another host.

The protocol half (`_render_via_cdp`) runs here against a fake CDP client that
replays requestWillBeSent events in the shape a real Chromium sends them
(measured: the main frame's id is its target's id, a redirect is a second
Document request on that frame carrying `redirectResponse`, an iframe is a
Document on another frame, a protocol-relative script on a file page arrives
as a file URL WITH a host, data: URLs fire no request at all).

Mutations each test was seen red under:
- either answer dict loses `remote_requests` -> every_answer_carries;
- the snapshot into `res` is removed -> a_file_page_reports;
- only http/https are classified (file:// with a host goes) -> a_file_page_reports;
- the loopback check, or its *.localhost half, is removed -> a_file_page_reports;
- the frame check is dropped (the iframe passes as the page) -> a_file_page_reports;
- the main-frame branch is removed, or the page host stays the navigated one,
  or the final URL is not taken over -> same_host_any_port;
- dedupe, cap or the 200-character cut removed -> distinct_and_capped;
- the environment's answer loses its None -> test_sandbox_preview;
- None printed as "none", the "more" line dropped, the block moved below
  Console -> report_line_for_each_state;
- a remote request rendered as a page error -> never_block_the_green_verify;
- the planner sentence deleted or carrying a host -> website_planning_rule;
- either advertised text reverted -> advertised_texts.
"""
import contextlib
import re
from pathlib import Path

import pytest

import vaf.core.browser_render as br

_REPO = Path(__file__).resolve().parents[1]
_PAGE = "file:///home/browser/Workspace/p/index.html"


# ── a CDP client that replays scripted events ────────────────────────────────

class _Domain:
    def __init__(self, client, name):
        self._client, self._name = client, name

    def __getattr__(self, method):
        async def _call(params=None, session_id=None):
            return self._client._answer(self._name, method, params or {})
        return _call


class _Register:
    def __init__(self, client, name):
        self._client, self._name = client, name

    def __getattr__(self, event):
        def _reg(cb):
            self._client.handlers[(self._name, event)] = cb
        return _reg


class _Ns:
    def __init__(self, client, kind):
        self._client, self._kind = client, kind

    def __getattr__(self, name):
        return self._kind(self._client, name)


class _FakeCDP:
    events: list = []
    pages = [{"type": "page", "targetId": "T1"}]

    def __init__(self, ws_url):
        self.handlers = {}
        self.send = _Ns(self, _Domain)
        self.register = _Ns(self, _Register)

    async def start(self):
        return None

    async def stop(self):
        return None

    def _answer(self, domain, method, params):
        if (domain, method) == ("Target", "getTargets"):
            return {"targetInfos": list(type(self).pages)}
        if (domain, method) == ("Target", "attachToTarget"):
            return {"sessionId": "S1"}
        if (domain, method) == ("Runtime", "evaluate"):
            return {"result": {"value": '{"t":"T","x":"hi"}'}}
        if (domain, method) == ("Page", "captureScreenshot"):
            return {"data": ""}
        if (domain, method) == ("Page", "navigate") and params.get("url") != "about:blank":
            on_req = self.handlers[("Network", "requestWillBeSent")]
            for ev in type(self).events:
                on_req(ev)
            self.handlers[("Page", "loadEventFired")]({})
        return {}


def _req(url, type_="Script", frame="T1", rid=None, redirect=False):
    ev = {"requestId": rid or url, "type": type_, "frameId": frame, "request": {"url": url}}
    if redirect:
        ev["redirectResponse"] = {"status": 302}
    return ev


@pytest.fixture
def cdp(monkeypatch):
    import cdp_use.client as cc

    import vaf.core.browser_interactive as bi

    class _Client(_FakeCDP):
        events = []

    monkeypatch.setattr(cc, "CDPClient", _Client)
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", lambda base: "ws://fake")

    def _render(url, events):
        _Client.events = events
        return br._render_via_cdp("http://x", url, wait_ms=0, max_text=100)
    _render.client = _Client
    return _render


# ── criterion 1: the key is always there ─────────────────────────────────────

class _Manager:
    def __init__(self, busy=False):
        self.busy = busy

    def cdp_base(self):
        return "http://127.0.0.1:9222"

    @contextlib.contextmanager
    def hold_for_probe(self, scope):
        yield not self.busy

    def sync_workspace(self, scope):
        return []


def _manager(monkeypatch, busy=False):
    import vaf.core.browser_interactive as bi
    import vaf.core.browser_pool as bp

    class _NoPool:
        def resolve(self, scope):
            return None
    monkeypatch.setattr(bi, "get_interactive_manager", lambda: _Manager(busy))
    monkeypatch.setattr(bp, "get_browser_pool", lambda: _NoPool())


def test_every_answer_carries_remote_requests(monkeypatch, cdp):
    import vaf.core.session as sess
    monkeypatch.setattr(sess, "get_user_projects_root", lambda scope: None)
    _manager(monkeypatch)
    early = br.render_page("not/a/page.html", user_scope_id="s1")
    assert not early["ok"] and early["error"].startswith("Not renderable")
    assert early["remote_requests"] == []

    _manager(monkeypatch, busy=True)
    busy = br.render_page("https://example.com/", user_scope_id="s1")
    assert busy["busy"] and busy["remote_requests"] == []

    # The protocol half's own early return (no page to render into).
    cdp.client.pages = []
    try:
        none = cdp(_PAGE, [])
    finally:
        cdp.client.pages = [{"type": "page", "targetId": "T1"}]
    assert not none["ok"] and none["remote_requests"] == []

    rendered = cdp(_PAGE, [_req(_PAGE, "Document")])
    assert rendered["ok"] and rendered["remote_requests"] == []


# ── criterion 2: a file page ─────────────────────────────────────────────────

def test_a_file_page_reports_what_it_loads_from_other_hosts(cdp):
    events = [
        _req(_PAGE, "Document"),
        _req("https://fonts.x.example/css2?family=Inter", "Stylesheet"),
        _req("file:///home/browser/Workspace/p/styles.css", "Stylesheet"),
        _req("file://cdn.x.example/lib.js", "Script"),
        _req("http://localhost:9/x.png", "Image"),
        _req("http://127.0.0.1:9/y.png", "Image"),
        _req("http://[::1]:8000/z.png", "Image"),
        _req("http://host.docker.internal:8000/api", "Fetch"),
        _req("http://a.localhost/q.png", "Image"),
        _req("https://video.x.example/embed", "Document", frame="F2"),
        _req("blob:file:///0b1c2d3e", "Other"),
        _req("data:image/png;base64,AAAA", "Image"),
        _req("chrome-extension://abcdefgh/inject.js", "Script"),
        _req("https://api.x.example/v1", "Fetch"),
    ]
    out = cdp(_PAGE, events)
    assert out["ok"]
    assert out["remote_requests"] == [
        "https://fonts.x.example/css2?family=Inter",
        "file://cdn.x.example/lib.js",
        "https://video.x.example/embed",
        "https://api.x.example/v1",
    ]
    assert out["url"] == _PAGE


# ── criterion 3: same host on any port, and a redirect moves the page ────────

def test_same_host_any_port_is_own_and_a_redirect_moves_the_page(cdp):
    start = "http://host.docker.internal:3000/"
    events = [
        _req(start, "Document", rid="nav"),
        _req("https://www.site.example/", "Document", rid="nav", redirect=True),
        _req("https://www.site.example/styles.css", "Stylesheet"),
        _req("http://www.site.example:8443/api", "Fetch"),
        _req("https://WWW.Site.Example./live", "Fetch"),
        _req("http://host.docker.internal:8000/api", "XHR"),
        _req("https://cdn.other.example/x.js", "Script"),
    ]
    out = cdp(start, events)
    assert out["remote_requests"] == ["https://cdn.other.example/x.js"]
    assert out["url"] == "https://www.site.example/"


# ── criterion 4: distinct, capped, cut ───────────────────────────────────────

def test_remote_requests_are_distinct_and_capped(cdp):
    urls = [f"https://h{i}.x.example/a.js" for i in range(39)]
    urls.insert(0, "https://long.x.example/" + "a" * 500)
    events = [_req(_PAGE, "Document")]
    for u in urls[:5]:                       # five repeats, early, while slots are free
        events += [_req(u, rid=u + "#1"), _req(u, rid=u + "#2")]
    events += [_req(u) for u in urls[5:]]
    out = cdp(_PAGE, events)
    got = out["remote_requests"]
    assert len(got) == 30
    assert len(set(got)) == len(got)
    assert all(len(u) <= 200 for u in got)
    assert got[0] == urls[0][:200]


# ── criterion 5: the report line ─────────────────────────────────────────────

def _report(**kw):
    from vaf.tools.render_check import RenderCheckTool
    r = {"ok": True, "url": "file:///p/index.html", "title": "T", "text": "hi",
         "console": [], "page_errors": [], "failed_requests": [], "screenshot_b64": ""}
    r.update(kw)
    return RenderCheckTool()._format(r)


def test_report_line_for_each_state():
    out = _report(remote_requests=[])
    assert "Requests to other hosts: none" in out
    assert out.index("Failed requests: none") < out.index("Requests to other hosts") \
        < out.index("Console: quiet")

    many = [f"https://h{i}.x.example/a.js" for i in range(12)]
    out = _report(remote_requests=many)
    assert ("Requests to other hosts (12) - loaded from another server; a page you build "
            "should load these only if the task asks for them:") in out
    for u in many[:10]:
        assert f"  - {u}\n" in out
    assert many[10] not in out and many[11] not in out
    assert "  - ... and 2 more\n" in out
    assert out.index("Failed requests") < out.index("Requests to other hosts (12)") \
        < out.index("... and 2 more") < out.index("Console")

    out = _report(remote_requests=None)
    assert "Requests to other hosts: not measured in this mode" in out
    assert "Requests to other hosts: none" not in out

    assert "Requests to other hosts" not in _report()


# ── criterion 6: a report, never a block ─────────────────────────────────────

def test_remote_requests_never_block_the_green_verify():
    src = (_REPO / "vaf" / "tools" / "coder.py").read_bytes().decode("utf-8")
    rule = 'if result_str.startswith("Rendered:") and "Page errors: none" in result_str:'
    assert rule in src, "the coder's green rule changed: re-check that a remote request cannot block it"
    result_str = _report(remote_requests=["https://cdn.x.example/lib.js"])
    assert "Requests to other hosts (1)" in result_str
    assert result_str.startswith("Rendered:") and "Page errors: none" in result_str


# ── criterion 7: the planner is told ─────────────────────────────────────────

_SENTENCE = ("Load nothing from another host unless the task asks for it (no web fonts, CDN "
             "scripts or CDN stylesheets): use the system font stack and files inside the project.")


def test_the_website_planning_rule_says_load_nothing_remote():
    src = (_REPO / "vaf" / "tools" / "coder.py").read_bytes().decode("utf-8")
    assert src.count("<planning_rules>") == 1
    rules = src.split("<planning_rules>", 1)[1].split("</planning_rules>", 1)[0]
    [line] = [ln for ln in rules.splitlines() if ln.startswith("- **Website / HTML tasks")]
    assert _SENTENCE in line
    assert "http" not in line and "://" not in line and "\u2014" not in line
    # No host name either: a name in the prompt is one the model may copy.
    assert not re.search(r"\b[\w-]+\.(com|net|org|io|dev|app|googleapis)\b", line), line
    # Its neighbours stay as they were.
    assert "write CSS in a separate `styles.css` file and reference it from `index.html`" in line
    assert "NEVER put large blocks of CSS inline in HTML: this causes output truncation." in line
    # The task-context prompt stays small: the render_check report speaks there.
    fresh = src.split('fresh_system_prompt = f"""', 1)[1].split('"""', 1)[0]
    assert "another host" not in fresh


# ── criterion 8: what the tool says it reports ───────────────────────────────

def test_the_advertised_texts_name_requests_to_other_hosts():
    from vaf.tools.render_check import RenderCheckTool
    assert "failed network requests (HTTP >= 400), requests to other hosts," \
        in RenderCheckTool.description
    src = (_REPO / "vaf" / "tools" / "coder.py").read_bytes().decode("utf-8")
    joined = re.sub(r'"\s*\n\s*"', "", src)          # adjacent string literals, joined
    assert ("developer's report: page errors, console output, failed requests, requests "
            "to other hosts, and the rendered text.") in joined
    assert "(failed requests and requests to other hosts are not measured there)" in joined

