# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Fuzz: the "request to another host" classifier behind render_check's report.

The page controls every URL it requests, so the classifier must answer any string. Two
oracles:

* generative, independent of ``urlsplit``: a URL is built from a drawn tuple (scheme, user
  info, host, port, path) and the expected answer is read from the tuple - a networked or
  file scheme, a host that is no loopback name, and a host that is not the page's own. The
  user info includes ``own.example@``, the hidden-host trap: the request goes to the host
  AFTER the ``@``, and user parts of about 2 KB, where the host lies past the parsed
  window and must count as another host. The line the report shows names the host
  without the user part, or says the host was not read;
* invariants on arbitrary text (unicode, control characters, lone brackets and percent
  signs): nothing raises, the answer is a bool, and upper-casing the ASCII letters of the
  request URL never changes it.

``VAF_FUZZ_DRAWS`` (default 2000) and ``VAF_FUZZ_SEED`` (default 722) size a larger run
outside the suite. A failing draw is reported with its seed and draw number, and its
input becomes a row of ``_REGRESSIONS``.
"""
import os
import random

import vaf.core.browser_render as br

_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "2000"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "722"))

# (request_url, page_host, expected) rows that once failed; replayed first on every run.
_REGRESSIONS: list = [
    # A user part longer than the parsed window put the parser on "localhost" while
    # Chromium sent the request to the host after the @ (a real XHR, measured).
    ("http://localhost:" + "x" * 2100 + "@evil-xhr.invalid/p", "", True),
    # A scheme that goes to no host stays one when its authority does not parse (an open
    # "[", also one the parsed window cut open): seed 722, draws 50082 and 105378.
    ("chrome-extension://[::1/a.js", "example.com", False),
    ("chrome-extension://localhost:" + "x" * 2040 + "@[::1]/a.js", "example.com", False),
]

_LOOPBACK = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
_NETWORKED = ("http", "https", "ws", "wss", "file")
_SCHEMES = ("http", "https", "ws", "wss", "HTTP", "Https", "file", "FILE",
            "data", "blob", "about", "chrome-extension", "javascript")
# (as written, as the browser would route it)
_HOSTS = (
    ("example.com", "example.com"), ("EXAMPLE.com", "example.com"),
    ("Cdn.Example.NET.", "cdn.example.net"), ("cdn.example.net", "cdn.example.net"),
    ("localhost", "localhost"), ("LocalHost.", "localhost"), ("127.0.0.1", "127.0.0.1"),
    ("0.0.0.0", "0.0.0.0"), ("::1", "::1"), ("a.localhost", "a.localhost"),
    ("x.y.LOCALHOST", "x.y.localhost"), ("host.docker.internal", "host.docker.internal"),
    ("192.168.1.5", "192.168.1.5"), ("xn--bcher-kva.example", "xn--bcher-kva.example"),
    ("localhost.example", "localhost.example"), ("evil-localhost", "evil-localhost"),
)
_PAGE_HOSTS = ("", "example.com", "cdn.example.net", "xn--bcher-kva.example",
               "192.168.1.5", "host.docker.internal")
_USERINFO = ("", "u@", "own.example@", "a:b@", "example.com@")
_PORTS = ("", ":80", ":8000", ":65535")
_PATH_CHARS = "ab/?#%@:;[]"


def _is_loopback(host):
    return host in _LOOPBACK or host.endswith(".localhost")


def _draw_generative(rng):
    """(url, page_host, expected, shown): shown is the line the report must list, None
    when the scheme goes to no host."""
    scheme = rng.choice(_SCHEMES)
    written, routed = rng.choice(_HOSTS)
    page = rng.choice(_PAGE_HOSTS)
    hostpart = f"[{written}]" if ":" in written else written
    path = "/" + "".join(rng.choice(_PATH_CHARS) for _ in range(rng.randint(0, 30)))
    if scheme.lower() in ("data", "blob", "about", "javascript"):
        return f"{scheme}:{hostpart}{path}", page, False, None
    user = rng.choice(_USERINFO)
    if rng.random() < 0.15:                         # straddles the parsed window
        user = rng.choice(("", "localhost:", "own.example:")) + "x" * rng.randint(2000, 2100) + "@"
    port = rng.choice(_PORTS)
    url = f"{scheme}://{user}{hostpart}{port}{path}"
    if len(f"{scheme}://{user}{hostpart}{port}") >= br._PARSE_MAX:
        # The authority never ends inside the window: the host is not read, so counted.
        return url, page, scheme.lower() in _NETWORKED, (
            f"{scheme.lower()}://[host not read: the address runs past {br._PARSE_MAX} characters]")
    expected = (scheme.lower() in _NETWORKED and not _is_loopback(routed) and routed != page)
    return url, page, expected, f"{scheme}://{hostpart}{port}{path}"[:200]


_ALPHABET = ("abcXYZ019 :/@.[]%#?;\\\t\n\x00\x7f" "\u00e9\u0130\u2014\uff0e\uff20\u3002\ud7ff")


def _draw_text(rng):
    prefix = rng.choice(("", "http://", "https://", "file://", "FILE:///", "ws://[", "data:",
                         "blob:", "http://[::1", "//", "http://%", "https://a@b@"))
    body = "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 40)))
    page = rng.choice(_PAGE_HOSTS + ("", "EXAMPLE.com", "\u0130x"))
    return prefix + body, page


def _ascii_upper(s):
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s)


def test_regression_rows_hold():
    for url, page, expected in _REGRESSIONS:
        assert br._goes_to_other_host(url, page) is expected, (url, page)


def test_an_unparseable_request_is_shown_not_hidden():
    # The browser sent it, so it went somewhere; a URL the parser refuses is listed.
    for url in ("http://[::1/x", "https://[cdn.example/a.js", "ws://[/"):
        assert br._goes_to_other_host(url, "") is True, url
    assert br._url_host("http://[::1/x") is None


def test_generative_oracle():
    bad = []
    for i in range(_DRAWS):
        rng = random.Random(f"{_SEED}:{i}")
        url, page, expected, shown = _draw_generative(rng)
        got = br._goes_to_other_host(url, page)
        if got is not expected:
            bad.append((i, url[:120], page, got, expected))
        elif shown is not None and br._shown_url(url) != shown:
            bad.append((i, url[:120], "shown", br._shown_url(url)[:120], shown[:120]))
    assert not bad, f"seed {_SEED}, {len(bad)} of {_DRAWS} draws: {bad[:5]}"


def test_arbitrary_text_never_raises_and_ignores_case():
    bad = []
    for i in range(_DRAWS):
        rng = random.Random(f"{_SEED}:text:{i}")
        url, page = _draw_text(rng)
        try:
            got = br._goes_to_other_host(url, page)
            again = br._goes_to_other_host(_ascii_upper(url), page)
        except Exception as e:                        # noqa: BLE001 - the oracle is "never"
            bad.append((i, url, page, repr(e)))
            continue
        if not isinstance(got, bool) or got is not again:
            bad.append((i, url, page, got, again))
    assert not bad, f"seed {_SEED}, {len(bad)} of {_DRAWS} draws: {bad[:5]}"


def test_parse_cost_is_bounded(monkeypatch):
    # The bound is what reaches the parser, pinned by count: a wall-clock limit cannot
    # tell, urlsplit reads 5 MB in milliseconds, so an unbounded parse would pass it.
    seen = []
    real = br.urlsplit
    monkeypatch.setattr(br, "urlsplit", lambda s, *a, **kw: (seen.append(len(s)), real(s, *a, **kw))[1])
    long_path = "https://cdn.example/" + "a" * 5_000_000
    assert br._goes_to_other_host(long_path, "") is True
    assert seen == [br._PARSE_MAX]
    # A host that runs past the window is not read at all, and still counted.
    long_host = "https://" + "a" * 5_000_000 + ".example/x"
    assert br._goes_to_other_host(long_host, "") is True
    assert br._shown_url(long_host).startswith("https://[host not read")
    assert all(n <= br._PARSE_MAX for n in seen)
