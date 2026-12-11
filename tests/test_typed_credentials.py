# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A credential the person types is found before the turn's first event, and observers get it
hidden while the chat keeps it.

The value becomes known to VAF only when the model stores it (store_credential); everything the
agent published before that carried it, the context gauge first. `user_secrets.typed_values`
reads the person's message when the turn starts: the approval dialog's credential syntax
(`arg_preview.secret_values`, the same table `redact` reads) and a phrase rule for how people
write it ("Passwort ist ...", "pw: ..."). `forget_secrets.hide` is the copy an observer gets.

MUTATIONS, each turns its test red: `typed_values` without the phrase rule (the positives);
without the class/length judgement ("my token is expired", "das passwort ist falsch"); judging
the value before its trailing punctuation is cut ("Passwort vergessen"); without the 32 cap (the
bounded-substring test); `secret_values` skipping a row of the table (the dialog corpus);
`hide` always copying, matching only the raw value and not its JSON forms, or hiding held values
before forgotten ones (the hide test); a word dropped from CREDENTIAL_WORDS (the router test);
an unbounded run back in arg_preview's name or mysql row (the growth test); enclosing markup
kept on the value, or a connector dropped (the corpus); the JSON body held only escaped (the
decoded test); held words replaced inside other words, structural fields masked, keys left
unmasked, or the ASCII-escaped forms dropped (their hide tests); the cap keeping the oldest
(the cap test); the open tail not held back (the tail tests).

The fuzz runs VAF_FUZZ_DRAWS draws per property (300 in the suite) from a fixed seed.
"""
import importlib.util
import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.forget_secrets as fs
from vaf.core.arg_preview import _SECRET_PATTERNS, REDACTED, redact, secret_values
from vaf.core.platform import Platform
from vaf.core.user_secrets import MAX_TYPED_VALUES, MIN_SCRUB_LENGTH, typed_values

DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
SEED = 7319


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})


# ── the corpus ──────────────────────────────────────────────────────────────────

POSITIVES = [
    ("Mein FTP-Passwort ist hunter2-geheim-2026, speicher es bitte", ["hunter2-geheim-2026"]),
    ("my password is Tr0ub4dor&3x, keep it", ["Tr0ub4dor&3x"]),
    ("Passwort: sommer2024!", ["sommer2024", "sommer2024!"]),
    ('pw: "a b c d"', ["a b c d"]),
    ("password Xk9mm2pQ", ["Xk9mm2pQ"]),
    ("pw: Xk9#mm2pQ", ["Xk9#mm2pQ"]),
    ("Kennwort lautet Blumen#Wiese7", ["Blumen#Wiese7"]),
    ("Das Passwort für den Server lautet: Zz8qqLm2", ["Zz8qqLm2"]),
    ("api key: sk-abcdef1234567890", ["abcdef1234567890"]),
    ("my api key is abcd1234efgh5678", ["abcd1234efgh5678"]),
    ("token=ghp_abcdefgh12345678", ["abcdefgh12345678"]),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9abc", ["eyJhbGciOiJIUzI1NiJ9abc"]),
    ("The access token would be 9f8e7d6c5b4a3210ffee", ["9f8e7d6c5b4a3210ffee"]),
    ("use curl -u alice:Secr3tPw ftp://host", ["Secr3tPw"]),
    ("Mein Passwort wäre Hallo123Welt", ["Hallo123Welt"]),
    ("passwd = 'my secret phrase'", ["my secret phrase"]),
    ("Here is the secret: correcthorsebatterystaple", ["correcthorsebatterystaple"]),
    ("PWD: Abc12345", ["Abc12345"]),
    ("my password is correcthorsebattery", ["correcthorsebattery"]),
    ("Zugangsdaten für den Shop: Shop!2026x", ["Shop!2026x"]),
    # Written inside quotes or markup, or joined by a dash, an arrow, a fullwidth colon or
    # "heißt" (the smallest inputs of a recall fuzz over 34 phrasings).
    ("pw: `aX69m`", ["aX69m"]),
    ("pw: **aX69m**", ["aX69m"]),
    ("pw ist „aX69m“", ["aX69m"]),
    ("pw is “aX69m”", ["aX69m"]),
    ("pw ist «aX69m»", ["aX69m"]),
    ("pw (aX69m)", ["aX69m"]),
    ("pw - aX69m", ["aX69m"]),
    ("pw – aX69m", ["aX69m"]),
    ("pw -> aX69m", ["aX69m"]),
    ("pw：aX69m", ["aX69m"]),
    ("Das pw heißt aX69m", ["aX69m"]),
    ("Das pw heisst aX69m", ["aX69m"]),
    ("Mein Passwort waere Hallo123Welt", ["Hallo123Welt"]),
]

NEGATIVES = [
    "my token is expired",
    "das passwort ist falsch",
    "how do I reset a password?",
    "the api key is in the settings",
    "mein passwort ist 1234",
    "the token api is great",
    "Passwort vergessen, was nun?",
    "Ich nutze einen Passwort Manager",
    "Das Passwort Feld ist leer",
    "Passwort - vergessen",
    # The named boundary: a short value of one kind of character after a verb.
    "password is letmein",
]


def _bounded(text, found):
    assert len(found) <= MAX_TYPED_VALUES
    assert len(found) == len(set(found)), "no repeats"
    for value in found:
        assert len(value) >= MIN_SCRUB_LENGTH, (text, value)
        assert value in text or json.dumps(value, ensure_ascii=False)[1:-1] in text \
            or json.dumps(value)[1:-1] in text, (text, value)


@pytest.mark.parametrize("text,expected", POSITIVES)
def test_the_corpus_finds_every_value(text, expected):
    found = typed_values(text)
    assert [v for v in expected if v not in found] == [], found
    _bounded(text, found)


@pytest.mark.parametrize("text", NEGATIVES)
def test_the_corpus_finds_nothing_where_no_value_is_handed_over(text):
    assert typed_values(text) == []


def test_a_value_written_inside_json_is_also_held_as_its_text():
    found = typed_values('{"password": "ab\\"cd1234"}')
    assert 'ab\\"cd1234' in found and 'ab"cd1234' in found, found


def test_every_result_is_a_bounded_substring():
    text = " ".join(f"pw: Ab1x{i:03d}" for i in range(40))
    found = typed_values(text)
    assert len(found) == MAX_TYPED_VALUES and found[0] == "Ab1x000"
    _bounded(text, found)
    assert typed_values(None) == [] and typed_values(42) == [] and typed_values("") == []


# ── the dialog's table, read a second way ──────────────────────────────────────

def _dialog_corpus():
    """The commands of tests/test_arg_preview.py whose secret the dialog must hide."""
    path = Path(__file__).with_name("test_arg_preview.py")
    spec = importlib.util.spec_from_file_location("_arg_preview_corpus", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mark = next(m for m in module.test_the_secret_never_reaches_the_dialog.pytestmark
                if m.name == "parametrize")
    return list(mark.args[1])


def _masked(text, values):
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return text


def _redact_as_before(text):
    """`redact` as it was before it shared its loop with `secret_values`."""
    if not text:
        return text, 0
    count = 0
    for pattern, keep in _SECRET_PATTERNS:
        text, n = pattern.subn(lambda m, k=keep: m.expand(k) + REDACTED, text)
        count += n
    return text, count


@pytest.mark.parametrize("command", _dialog_corpus())
def test_secret_values_cover_what_redact_hides(command):
    for text in (command, json.dumps({"command": command})):
        values = secret_values(text)
        # The raw form of a command with quotes is one the table does not read; the dialog
        # reads its JSON form, which every row of the corpus is caught in.
        assert bool(values) == bool(redact(text)[1]), text
        assert all(v in text and len(v) >= MIN_SCRUB_LENGTH for v in values)
        assert redact(_masked(text, values))[1] == 0, (text, values)
        assert redact(text) == _redact_as_before(text)
    assert secret_values(json.dumps({"command": command}))


@pytest.mark.parametrize("shape", [
    lambda n: '"' + "pass" * n,
    lambda n: "mysql " * n,
    lambda n: "secret" * n,
    lambda n: "password " * n,
    lambda n: "pw: " + "a" * n,
])
def test_the_detector_grows_linearly(shape):
    """The message is read whole and uncapped at the start of every turn, on a thread of the
    web server: a quadratic row would freeze every account. Pinned by growth, process time,
    best of three: four times the input costs at most eight times the time (quadratic: 16)."""
    from command_cost import best_cpu_time, cpu_clock_step
    short = max(best_cpu_time(lambda: typed_values(shape(2000))), 4 * cpu_clock_step())
    long = best_cpu_time(lambda: typed_values(shape(8000)), bound=8 * short)
    assert long <= 8 * short, (short, long)


# ── hide ────────────────────────────────────────────────────────────────────────

def test_hide_identity_forms_and_precedence():
    value = "Ab\\c1d9x"                              # a backslash: every JSON form differs
    nothing = {"a": f"x {value}"}
    assert fs.hide(nothing, "green123456") is nothing, "no copy for a chat that holds nothing"
    fs.hold_typed("green123456", f"pw: {value}")
    assert fs.held_values("green123456") == [value]
    obj = {
        "raw": f"x {value} y",
        "once": json.dumps({"k": value}),
        "twice": json.dumps({"s": json.dumps({"k": value})}),
        "list": [value, (f"({value})",)],
        "nested": {"d": [{"e": value}]},
        "n": 3,
    }
    before = json.dumps(obj)
    out = fs.hide(obj, "green123456")
    assert out is not obj and json.dumps(obj) == before, "a copy; the input is not touched"
    strings = json.dumps(out, ensure_ascii=False)
    assert all(form not in strings for form in fs.forms(value)), strings
    assert out["raw"] == "x [redacted] y" and out["list"][1] == ("([redacted])",)
    assert out["nested"]["d"][0]["e"] == "[redacted]" and out["n"] == 3
    assert "[redacted]" in out["once"] and "[redacted]" in out["twice"]
    fs.remember("green123456", {"VAF_SECRET_DB_PASS": value})
    assert fs.hide(f"x {value}", "green123456") == "x [VAF_SECRET_DB_PASS]", \
        "a value the agent stored shows as its name"
    assert fs.hide(f"x {value}", "red654321") == f"x {value}", "another chat is not touched"


def test_an_agent_without_a_chat_holds_its_own():
    agent, other = SimpleNamespace(), SimpleNamespace()
    assert fs.hold_typed(None, "my password is Tr0ub4dor&3x", agent=agent) == 1
    assert fs.hide("Tr0ub4dor&3x", None, agent=agent) == "[redacted]"
    assert fs.hide("Tr0ub4dor&3x", None, agent=other) == "Tr0ub4dor&3x"
    assert fs.hold_typed(None, "my password is Tr0ub4dor&3x") == 0, "no chat and no agent"


def test_a_chat_holds_at_most_its_cap_and_the_newest_wins():
    """A pasted configuration fills the cap: a password typed after it is still held."""
    for i in range(3):
        fs.hold_typed("green123456", " ".join(f"pw: Ab{i}x{j:03d}" for j in range(30)))
    assert len(fs.held_values("green123456")) == fs.MAX_HELD_PER_CHAT
    assert fs.hold_typed("green123456", "Mein Passwort ist Real#Pass2026") == 1
    held = fs.held_values("green123456")
    assert len(held) == fs.MAX_HELD_PER_CHAT and held[-1] == "Real#Pass2026"
    assert "Ab0x000" not in held, "the oldest went"
    assert fs.hide("x Real#Pass2026", "green123456") == "x [redacted]"


def test_a_held_plain_word_is_hidden_as_a_word_only():
    """"Passwort: bitte neu setzen" holds "bitte": a reply's "bitteschön" stays a word."""
    fs.hold_typed("green123456", "Passwort: bitte neu setzen")
    assert fs.held_values("green123456") == ["bitte"]
    out = fs.hide("Ja bitte, bitteschön. Bitte!", "green123456")
    assert out == "Ja [redacted], bitteschön. Bitte!", out


def test_a_held_word_never_changes_an_events_shape():
    """"password: user" holds "user": the role of every message and the type of every event
    stay what they are, the text does not carry it."""
    fs.hold_typed("green123456", "password: user")
    out = fs.hide({"type": "user", "role": "user", "subType": "user",
                   "history": [{"role": "user", "content": "the user was user"}]}, "green123456")
    assert out["type"] == out["role"] == out["subType"] == "user"
    assert out["history"][0] == {"role": "user", "content": "the [redacted] was [redacted]"}


def test_a_held_value_as_a_key_is_hidden_and_never_merges_two_keys():
    fs.hold_typed("green123456", "pw: Xk9mm2pQ")
    out = fs.hide({"result": {"Xk9mm2pQ": "accepted", "other": 1}}, "green123456")
    assert out == {"result": {"[redacted]": "accepted", "other": 1}}
    for clash in ({"Xk9mm2pQ": "a", "[redacted]": "b"}, {"[redacted]": "b", "Xk9mm2pQ": "a"}):
        assert fs.hide(clash, "green123456") == {"[redacted]": "b"}, \
            "the masked key is withheld, the clean one kept, in either order"
    fs.hold_typed("green123456", "password: content")
    assert fs.hide({"content": "x"}, "green123456") == {"content": "x"}, \
        "a held plain word does not rename a field"


def test_a_value_with_non_ascii_letters_is_hidden_in_ascii_json_too():
    fs.hold_typed("green123456", "pw: Müller#2024x")
    payload = {"arguments": json.dumps({"k": "Müller#2024x"}),
               "nested": json.dumps({"a": json.dumps({"k": "Müller#2024x"})})}
    out = json.dumps(fs.hide(payload, "green123456"))
    assert "00fcller" not in out and "Müller" not in out, out


def test_the_open_tail_of_a_growing_text():
    fs.hold_typed("green123456", "pw: Qx7#tiger-Long99")
    fs.remember("green123456", {"VAF_SECRET_DB": "Stored#Value77"})
    assert fs.open_tail("Das ist Qx7#tig", "green123456") == len("Qx7#tig")
    assert fs.open_tail("Das ist Q", "green123456") == 1
    assert fs.open_tail("Das ist Stored#Va", "green123456") == len("Stored#Va")
    assert fs.open_tail("Das ist Qx7#tiger-Long99", "green123456") == 0, "a whole value is hidden"
    assert fs.open_tail("Das ist fertig.", "green123456") == 0
    assert fs.open_tail("Das ist Qx7#tig", "red654321") == 0, "another chat holds nothing"


def test_a_growing_stream_never_shows_the_start_of_a_held_value():
    """The chat lane's stream emits throttled while the model writes: a value split across
    chunks reaches the browser only whole, and so hidden; nothing already sent is taken back,
    and the round's close sends everything."""
    from vaf.core import headless_runner as hr
    value = "Qx7#tiger-Long99"
    fs.hold_typed("green123456", f"pw: {value}")
    sent = []
    stream = hr._ChatTurnStream("green123456", emit=lambda text, n, a: sent.append(text),
                                clock=lambda: 1000.0, throttle=0.0)
    for chunk in ("Ich speichere Q", "x7#ti", "ger-Lo", "ng99 jetzt", " und fertig"):
        stream(chunk)
    shown = [fs.hide(text, "green123456") for text in sent]
    assert shown and all("Qx7" not in text and "Q" != text[-1:] for text in shown), shown
    assert all(sent[i + 1].startswith(sent[i]) for i in range(len(sent) - 1)), sent
    assert sent[-1] == f"Ich speichere {value} jetzt und fertig"


def test_a_held_back_tail_never_takes_back_what_was_sent():
    """A tail already shown stays shown: the hold-back never cuts below the round's last send."""
    from vaf.core import headless_runner as hr
    sent = []
    stream = hr._ChatTurnStream("green123456", emit=lambda text, n, a: sent.append(text),
                                clock=lambda: 1000.0, throttle=0.0)
    stream("Wir sehen uns um Q")
    fs.hold_typed("green123456", "pw: Qx7#tiger-Long99")
    stream("x7")
    assert sent == ["Wir sehen uns um Q", "Wir sehen uns um Q"], sent
    stream.on_event({"type": "round_start", "round": 2})
    assert sent[-1] == "Wir sehen uns um Qx7", "the round's close sends everything"


def test_hide_fails_closed(monkeypatch):
    fs.hold_typed("green123456", "pw: Xk9#mm2pQ")
    monkeypatch.setattr(fs, "_hidden_copy", lambda *a: 1 / 0)
    assert fs.hide("Xk9#mm2pQ", "green123456") == "[redacted]"
    assert fs.hide({"a": "Xk9#mm2pQ"}, "green123456") == {}


# ── the router ──────────────────────────────────────────────────────────────────

FROZEN_WORDS = ("passwort", "password", "kennwort", "zugangsdaten", "credential", "api key",
                "api-key", "apikey", "access token", "zugangstoken", "logindaten", "login-daten")


@pytest.fixture
def router_agent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    from vaf.core.agent import Agent
    a = Agent(register_signals=False, run_kind="chat",
              config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    a.current_session_id = "green123456"

    def backend(messages=None, **kw):
        yield "ssh"

    a.api_backend.chat_completion = backend
    return a


@pytest.mark.parametrize("word", FROZEN_WORDS)
def test_the_router_still_forces_store_credential(router_agent, word):
    assert "store_credential" in router_agent.tools
    assert router_agent._route_tools(f"Hier mein {word} für den Server")[0] == "store_credential"


def test_the_credential_words_have_one_home():
    src = (Path(__file__).resolve().parents[1] / "vaf" / "core" / "agent.py").read_text(
        encoding="utf-8")
    assert '"zugangsdaten"' not in src and '"login-daten"' not in src


# ── fuzz ────────────────────────────────────────────────────────────────────────

_PLAIN = ["hallo", "bitte", "server", "the", "for", "my", "neue", "mein", "fuer", "den",
          "shop", "and", "dann", "noch", "login", "danke", "here", "sag", "web"]
_VALUE_WORDS = ["passwort", "password", "kennwort", "zugangsdaten", "credential", "api key",
                "api-key", "apikey", "access token", "zugangstoken", "logindaten", "login-daten",
                "pass", "passwd", "pw", "pwd", "token", "secret"]
_CONNECTORS = [":", "=", " ist", " is", " lautet", " wäre", " waere", " would be", " ist:",
               " is:", " lautet:"]
_VERBS = [" ist", " is", " lautet", " wäre", " waere", " would be"]
_VALUE_CHARS = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&*-_+@$/"


def _case(rng, word):
    return "".join(c.upper() if rng.random() < 0.3 else c for c in word)


def _credential(rng):
    if rng.random() < 0.2:
        inner = " ".join("".join(rng.choice("abcdefgh") for _ in range(rng.randint(2, 6)))
                         for _ in range(rng.randint(2, 4)))
        return inner, f'"{inner}"'
    while True:
        value = "".join(rng.choice(_VALUE_CHARS) for _ in range(rng.randint(4, 40)))
        if (any(c.isdigit() for c in value) and any(c.isalpha() for c in value)
                and value[-1].isalnum()):
            return value, value


def _sentence(rng, value_text, connectors):
    prefix = " ".join(rng.choice(_PLAIN) for _ in range(rng.randint(0, 3)))
    filler = "".join(" " + rng.choice(_PLAIN) for _ in range(rng.randint(0, 4)))
    connector = rng.choice(connectors)
    suffix = rng.choice(["", ".", ",", "!", "?", ";", ")"]) + rng.choice(
        ["", " danke", " and thanks", " bitte speichern"])
    word = _case(rng, rng.choice(_VALUE_WORDS))
    return f"{prefix} {word}{filler}{connector} {value_text}{suffix}".strip()


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def test_fuzz_a_typed_credential_never_reaches_an_observer():
    rng = random.Random(SEED)
    for i in range(DRAWS):
        value, written = _credential(rng)
        text = _sentence(rng, written, _CONNECTORS)
        session = f"s{i}"
        fs.hold_typed(session, text)
        out = fs.hide({"m": text, "l": [text, json.dumps({"q": text})]}, session)
        assert [s for s in _strings(out) if value in s] == [], (text, fs.held_values(session))


def test_fuzz_a_plain_word_after_a_verb_is_no_credential():
    rng = random.Random(SEED + 1)
    for _ in range(DRAWS):
        value = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz")
                        for _ in range(rng.randint(4, 11)))
        text = _sentence(rng, value, _VERBS)
        assert typed_values(text) == [], text


def _unicode(rng, size):
    pools = [(0x20, 0x7E), (0x00, 0x1F), (0xA0, 0x24F), (0x590, 0x6FF), (0x200B, 0x202E),
             (0xD800, 0xDFFF), (0x4E00, 0x4E80), (0x1F300, 0x1F320)]
    out = []
    for _ in range(size):
        lo, hi = rng.choice(pools)
        out.append(chr(rng.randint(lo, hi)))
    return "".join(out)


def test_fuzz_arbitrary_text_never_raises_and_stays_bounded():
    rng = random.Random(SEED + 2)
    for _ in range(DRAWS):
        text = _unicode(rng, rng.randint(0, 2000))
        if rng.random() < 0.5:
            at = rng.randint(0, len(text))
            text = text[:at] + f" {rng.choice(_VALUE_WORDS)}: " + text[at:]
        _bounded(text, typed_values(text))
        values = secret_values(text)
        assert all(v in text and len(v) >= MIN_SCRUB_LENGTH for v in values)


def test_fuzz_secret_values_against_redact():
    """`redact` is the oracle: with every value `secret_values` returns masked, nothing is left
    for `redact` to hide; and `redact` answers as it did before the loop was shared."""
    rng = random.Random(SEED + 3)
    corpus = _dialog_corpus()
    for _ in range(DRAWS):
        parts = [_unicode(rng, rng.randint(0, 80))]
        for _ in range(rng.randint(1, 3)):
            parts.append(rng.choice(corpus))
            parts.append(_unicode(rng, rng.randint(0, 80)))
        text = " ".join(parts)
        for form in (text, json.dumps({"command": text}, ensure_ascii=False)):
            assert redact(form) == _redact_as_before(form)
            values = secret_values(form)
            assert redact(_masked(form, values))[1] == 0, (form, values)


def _nested(rng, depth, leaves):
    if depth <= 0 or rng.random() < 0.3:
        return rng.choice(leaves) if rng.random() < 0.8 else rng.randint(0, 9)
    if rng.random() < 0.5:
        return {f"k{j}": _nested(rng, depth - 1, leaves) for j in range(rng.randint(1, 3))}
    seq = [_nested(rng, depth - 1, leaves) for _ in range(rng.randint(1, 3))]
    return tuple(seq) if rng.random() < 0.2 else seq


def test_fuzz_hide_leaves_no_form_of_any_value():
    rng = random.Random(SEED + 4)
    for i in range(DRAWS):
        session = f"h{i}"
        held = [_credential(rng)[0] for _ in range(rng.randint(1, 3))]
        held = [h.replace("a", '"', 1).replace("b", "\\", 1) for h in held if " " not in h] \
            or ["Zz8#qq\\Lm2"]
        stored = "St0red\"Pw#" + str(i)
        with fs._lock:
            fs._held_by_session[session] = list(held)
        fs.remember(session, {"VAF_SECRET_X": stored})
        values = held + [stored]
        leaves = ["plain text"]
        for v in values:
            once = json.dumps(v)[1:-1]
            leaves += [v, f"pre {v} post", json.dumps({"a": v}),
                       json.dumps({"b": json.dumps({"c": v})}), f"x{once}y"]
        obj = {"root": _nested(rng, 6, leaves)}
        assert fs.hide(obj, f"nobody{i}") is obj
        out = fs.hide(obj, session)
        blob = list(_strings(out))
        for v in values:
            for form in fs.forms(v):
                assert [s for s in blob if form in s] == [], (v, form)
