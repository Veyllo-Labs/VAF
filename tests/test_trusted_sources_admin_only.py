# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The installation's one list of trusted sources: who changes it, and what is stored.

Every account's trusted-only search reads the list, so only an administrator changes it, over
the real `/ws` handler. What is stored of an address is its host name and nothing else, because
the search writes it into a query as `site:<domain>`. The old code took the leading characters
`w` and `.` away instead of the prefix `www.`, so `web.de` became `eb.de`.

`VAF_FUZZ_DRAWS` (default 500) and `VAF_FUZZ_SEED` (default 418) size a larger run of the
address fuzz outside the suite.
"""
import json
import os
import random
from urllib.parse import urlsplit

import pytest

from vaf.core.config import Config

ROOT = "ab12cd34-0000-4000-8000-0000000000aa"
SECOND_ADMIN = {"user_scope_id": "ab12cd34-0000-4000-8000-0000000000bb", "username": "bob",
                "role": "admin"}
MEMBER = {"user_scope_id": "ab12cd34-0000-4000-8000-00000000000a", "username": "alice",
          "role": "user"}

STORED = {
    "local_admin_scope_id": ROOT,
    "trusted_sources_custom": {
        "Team": [{"name": "Example", "url": "https://example.org", "domains": ["example.org"],
                  "trust_score": 6}]},
    "trusted_sources_disabled": ["example.net"],
}
WRITES = {
    "add_trusted_source": {"category_id": "Team", "name": "Web", "url": "https://web.de"},
    "create_trusted_category": {"name": "Mine"},
    "delete_trusted_category": {"category_id": "Team"},
    "remove_trusted_source": {"domain": "example.org", "is_custom": True},
}


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    from vaf.core import migrations
    path = tmp_path / "config.json"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    path.write_text(json.dumps({"config_format_version": migrations.CONFIG_FORMAT_VERSION,
                                **STORED}), encoding="utf-8")
    return path


def _ask(monkeypatch, user, *commands):
    """The answers to these commands over one real `/ws` connection with a signed token."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", **user}, "s" * 32, algorithm="HS256")
    answers = []
    with TestClient(shared_app(), client=("127.0.0.1", 40000)).websocket_connect(
            f"/ws?token={token}") as ws:
        for command in commands:
            ws.send_text(json.dumps(command))
            for _ in range(100):
                frame = ws.receive_json()
                if frame.get("type") in ("trusted_source_updated", "trusted_sources_list"):
                    answers.append(frame)
                    break
            else:
                pytest.fail(f"no answer to {command}")
    return answers


def _stored(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw["trusted_sources_custom"], raw["trusted_sources_disabled"]


@pytest.mark.parametrize("command", sorted(WRITES))
def test_a_member_changes_nothing(config_file, monkeypatch, command):
    """Refused with the documented code, and the stored settings stay byte for byte; reading
    the list stays open. MUTATIONS: take the command out of `TRUSTED_SOURCE_WRITES`; remove the
    gate - red."""
    _ask(monkeypatch, MEMBER, {"type": "get_trusted_sources"})      # settle a first load
    before = config_file.read_bytes()
    refused, listed = _ask(monkeypatch, MEMBER, {"type": command, **WRITES[command]},
                           {"type": "get_trusted_sources"})
    assert refused == {"type": "trusted_source_updated", "ok": False, "code": "admin_required",
                       "error": "Admin permission required to change trusted sources."}
    assert config_file.read_bytes() == before
    assert "Team" in [c["id"] for c in listed["categories"]]


def test_every_command_that_changes_the_list_is_gated():
    """The gate names what the handler answers with `trusted_source_updated`, all of it.
    MUTATION: take one name out of `TRUSTED_SOURCE_WRITES` - red."""
    from vaf.harness import web_server, ws_protocol
    assert set(web_server.TRUSTED_SOURCE_WRITES) == set(WRITES)
    assert {t for t in ws_protocol.CLIENT_TYPES if "trusted" in t} == {
        *WRITES, "get_trusted_sources"}


def test_an_admin_changes_the_list(config_file, monkeypatch):
    """Any administrator, not only the machine's owner. MUTATION: refuse everybody - red."""
    answers = _ask(
        monkeypatch, SECOND_ADMIN,
        {"type": "create_trusted_category", "name": "Mine"},
        {"type": "add_trusted_source", "category_id": "Mine", "name": "Web",
         "url": "https://www.web.de/x"},
        {"type": "remove_trusted_source", "domain": "example.org", "is_custom": True},
        {"type": "remove_trusted_source", "domain": "bbc.com"},
        {"type": "delete_trusted_category", "category_id": "Team"},
        {"type": "get_trusted_sources"})
    assert [a["ok"] for a in answers[:-1]] == [True] * 5, answers
    custom, disabled = _stored(config_file)
    assert custom == {"Mine": [{"name": "Web", "url": "https://www.web.de/x",
                                "domains": ["web.de"], "trust_score": 6}]}
    assert disabled == ["example.net", "bbc.com"]
    assert "Mine" in [c["id"] for c in answers[-1]["categories"]]


@pytest.mark.parametrize("command, fields", [*sorted(WRITES.items()),
                                             ("remove_trusted_source", {"domain": "bbc.com"})])
def test_a_change_waits_for_the_settings_off_the_event_loop(config_file, monkeypatch, command,
                                                            fields):
    """The settings lock can take ten seconds, and on the event loop every connection would wait
    with it. MUTATION: call the writer without `asyncio.to_thread` - red."""
    import asyncio
    save, on_loop = Config.save.__func__, []

    def watched(cls, config):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        save(cls, config)

    monkeypatch.setattr(Config, "save", classmethod(watched))
    (answer,) = _ask(monkeypatch, SECOND_ADMIN, {"type": command, **fields})
    assert answer["ok"] is True and on_loop == [False]


@pytest.mark.parametrize("command, stored", [
    ({"type": "add_trusted_source", "category_id": "Team", "name": "Web", "url": "web.de"},
     lambda custom, off: [s["name"] for s in custom["Team"]] == ["Example", "Web"]),
    ({"type": "create_trusted_category", "name": "Mine"}, lambda custom, off: "Mine" in custom),
    ({"type": "delete_trusted_category", "category_id": "Team"},
     lambda custom, off: "Team" not in custom),
    ({"type": "remove_trusted_source", "domain": "example.org", "is_custom": True},
     lambda custom, off: custom["Team"] == []),
    ({"type": "remove_trusted_source", "domain": "bbc.com"},
     lambda custom, off: off == ["example.net", "bbc.com"]),
], ids=lambda v: v["type"] if isinstance(v, dict) else "")
def test_two_administrators_lose_nothing_of_each_other(config_file, monkeypatch, command, stored):
    """While one change has read the settings and not saved yet, another one starts: it waits,
    and both are stored. MUTATION: drop `Config._locked()` from the writer - red."""
    import threading

    from vaf.harness import web_server
    _ask(monkeypatch, SECOND_ADMIN, {"type": "get_trusted_sources"})     # settle a first load
    save, other = Config.save.__func__, []

    def slow_save(cls, config):
        if not other:
            other.append(threading.Thread(target=web_server._create_trusted_category,
                                          args=("From elsewhere",)))
            other[0].start()
            other[0].join(0.5)      # done by now, unless it waits for the lock
        save(cls, config)

    monkeypatch.setattr(Config, "save", classmethod(slow_save))
    (answer,) = _ask(monkeypatch, SECOND_ADMIN, command)
    other[0].join(20)
    assert answer["ok"] is True and not other[0].is_alive(), answer
    custom, disabled = _stored(config_file)
    assert "From elsewhere" in custom and stored(custom, disabled), (custom, disabled)


def test_an_address_that_names_no_host_is_refused_and_not_stored(config_file, monkeypatch):
    """MUTATION: drop the host pattern - red."""
    before = _stored(config_file)
    for url in ("bbc.com OR site:evil.example", 'https://a"b.example', "https://(x).example"):
        (answer,) = _ask(monkeypatch, SECOND_ADMIN,
                         {"type": "add_trusted_source", "name": "X", "url": url})
        assert (answer["ok"], answer["code"], answer["error"]) == (
            False, "invalid_command", "This is not a web address."), url
    (answer,) = _ask(monkeypatch, SECOND_ADMIN,
                     {"type": "add_trusted_source", "name": "X", "url": " "})
    assert answer["error"] == "name and url required"
    assert _stored(config_file) == before


@pytest.mark.parametrize("url, domain", [
    ("web.de", "web.de"),
    ("https://www.web.de/x", "web.de"),
    ("wired.com", "wired.com"),
    ("http://WWW.Wired.com:8080/a?b=c#d", "wired.com"),
    ("https://user:secret@www.example.org/", "example.org"),
    ("https://www.www.example.org", "www.example.org"),
    ("https://www.de", "www.de"),                   # the site, never the whole country
    ("www.com/path", "www.com"),
    ("https://www.gov.uk/x", "www.gov.uk"),         # the site, never every authority
    ("www.co.uk", "www.co.uk"),
    ("www.com.au", "www.com.au"),
    ("www.gov.br", "www.gov.br"),
    ("www.org.uk", "www.org.uk"),
    ("www.net.au", "www.net.au"),
    ("www.ac.at", "www.ac.at"),
    ("www.edu.au", "www.edu.au"),
    ("www.gob.mx", "www.gob.mx"),
    ("www.gouv.fr", "www.gouv.fr"),
    ("www.go.jp", "www.go.jp"),
    ("www.or.jp", "www.or.jp"),
    ("www.ne.jp", "www.ne.jp"),
    ("www.govt.nz", "www.govt.nz"),
    ("www.gv.at", "www.gv.at"),
    ("www.bbc.co.uk", "bbc.co.uk"),                 # below the registry again a site
    ("www.web.gov.uk", "web.gov.uk"),
    ("www.com.example", "com.example"),
    ("https://example.com\\@evil.example", None),   # a browser opens example.com
    ("https://example.com/a\\b", None),
    ("site:foo.com", None),                         # an operator, not a host and its port
    ("https://web.de:99999", None),
    ("https://web.de:", "web.de"),
    ("192.0.2.7", "192.0.2.7"),
    ("https://m\u00fcnchen.example/", "xn--mnchen-3ya.example"),
    ("https://www.m\u00fcnchen.example/", "xn--mnchen-3ya.example"),
    ("https://\u212aelvin.example/", None),          # KELVIN SIGN is not a k
    ("https://\uff57eb.example/", None),             # a full-width w is not a w
    ("https://[2001:db8::1]/", None),
    ("https://[broken/", None),
    ("https://a b.example", None),
    ("https://a'b.example", None),
    ("https://a%22b.example", None),
    ("https://-a.example", None),
    ("https://" + "a" * 254, None),
    ("https://" + "\u00fc" * 5000, None),
    ("https://", None),
    ("", None),
])
def test_the_stored_domain_is_the_host_of_the_address(url, domain):
    """MUTATIONS: `lstrip("www.")` back; drop the pattern; take `www.` off without asking what
    is left, or without the registries; drop the NFKC question, the backslash or the port -
    red."""
    from vaf.harness.web_server import _trusted_source_domain
    assert _trusted_source_domain(url) == domain


# Addresses that once failed the oracle below; replayed first on every run.
_REGRESSIONS: list = ["https://www.de", "https://www.gov.uk", "a@b@www.gov..7/"]
_REGISTRIES = ("ac", "co", "com", "edu", "go", "gob", "gouv", "gov", "govt", "gv", "ne", "net", "or",
               "org")

_LABELS = ("www", "web", "co", "gov", "uk", "de", "wired", "w", "ww", "wwww", "a", "xn--mnchen-3ya", "m\u00fcnchen",
           "\u4f8b\u3048", "\u212a", "\u00df", "a b", 'a"b', "a(b)", "-a", "a-", "a_b", "",
           "\x00", "\t", "\u200b", "OR site:evil", "A" * 64, "7")


def _address(rng):
    host = ".".join(rng.choice(_LABELS) for _ in range(rng.randint(1, 5)))
    if rng.random() < 0.5:
        host = "www." * rng.randint(1, 3) + host
    if rng.random() < 0.05:
        host = rng.choice(("[::1]", "[2001:db8::1]", "[", "[::1", "]"))
    text = (rng.choice(("", "", "https://", "http://", "HTTPS://", "ftp://", "://", "//", " "))
            + rng.choice(("", "", "", "user@", "user:pw@", "@", "a@b@"))
            + host + rng.choice(("", "", ":443", ":99999", ":x", ":"))
            + rng.choice(("", "/", "/a b", "?q=1", "#x", "\\x")))
    if rng.random() < 0.1:
        at = rng.randint(0, len(text))
        text = text[:at] + chr(rng.choice((0, 9, 10, 13, 32, 34, 0x7f, 0xa0, 0x2028))) + text[at:]
    return text


def _check(url):
    """None, or the host the standard library reads, in ASCII, without one leading `www.`
    where a domain of its own is left behind it."""
    import idna

    from vaf.core.ssh import _HOST_RE
    from vaf.harness.web_server import _trusted_source_domain
    got = _trusted_source_domain(url)
    if got is None:
        return False
    assert _HOST_RE.fullmatch(got) and "\\" not in url, (url, got)
    parts = urlsplit(url if "://" in url else "https://" + url)
    assert parts.port is None or 0 <= parts.port <= 65535
    host = parts.hostname
    host = host if host.isascii() else idna.encode(host).decode("ascii")
    left = host.split(".")[1:] if host.startswith("www.") else []
    registry = len(left) == 2 and left[0] in _REGISTRIES and len(left[1]) == 2 and left[1].isalpha()
    assert got == (".".join(left) if len(left) > 1 and not registry else host), (url, got)
    return True


def test_every_drawn_address_gives_its_host_or_nothing():
    """MUTATIONS: `lstrip("www.")` back; drop the pattern - red."""
    for url in _REGRESSIONS:
        assert _check(url), url
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "500"))
    rng = random.Random(int(os.environ.get("VAF_FUZZ_SEED", "418")))
    accepted = sum(_check(_address(rng)) for _ in range(draws))
    assert draws // 20 < accepted < draws, accepted
