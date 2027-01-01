# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Arguments written as anything `dict()` might read, against `dict()` itself.

The funnel reads a value that is no text by `tool_dispatch.arguments_as_dict`, and the masking
hides by the same reading. Oracle: Python's own `dict(value)`. Where it succeeds, the call shows
exactly what the same call with the dict handed over shows; where it raises, no tool runs. In
every draw a value under a declared or credential-like name appears in no event, log line or
confirmation. The reverse holds as well: everything else the tool receives is shown.

Seeded; `VAF_FUZZ_DRAWS` runs more outside the suite.
"""
import json
import os
import random
import re

import pytest

import vaf
from vaf.core.arg_preview import mask_secret_args
from vaf.core.tool_dispatch import make_json_serializable

DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "2000"))
SECRET = "S3cr3t"       # starts both
MARK = "S3cr3tMark"     # under a name that says so
LOGIN = "S3cr3tLogin"   # under the name only the probe's own declaration makes a secret
KEY = "S3cr3tKey"       # a KEY, which a wrapped call hands over as the value
SEEN = "seen-"          # starts every value that is no credential, each one unique
SECRET_NAMES = ("login", "password", "api_key", "FTP_PASS", "token")
PLAIN_NAMES = ("host", "n", "rows", "args", "name", "parameters", "a", "")
ODD_NAMES = (1, None, 2.5, True, ("t", 1), ["unhashable"], {"un": "hashable"})


class _Probe(vaf.BaseTool):
    name = "zz_pairs"
    description = "probe"
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}}
    secret_args = ("login",)

    def __init__(self):
        super().__init__()
        self.runs = []

    def run(self, **kwargs):
        self.runs.append(kwargs)
        return "ran"


def _seen(rng):
    return f"{SEEN}{rng.randrange(10 ** 9)}"


def _visible(value):
    """Every value in ``value`` that is no credential, keys included."""
    return set(re.findall(SEEN + r"[0-9]+", repr(value)))


def _plain(rng, depth=0):
    kind = rng.randrange(9 if depth < 3 else 5)
    if kind < 5:
        return (rng.randrange(99), _seen(rng), "", None, rng.random() < 0.5)[kind]
    if kind == 5:
        return [_plain(rng, depth + 1) for _ in range(rng.randrange(3))]
    if kind == 6:
        return {rng.choice(SECRET_NAMES[1:]): MARK, "k": _plain(rng, depth + 1)}
    if kind == 7:
        return ({"token": MARK},)
    return {"name": "zz_pairs", "args": rng.choice(({"login": LOGIN}, [["login", LOGIN]]))}


def _element(rng):
    """One element of the list, and whether it is a pair at all."""
    kind = rng.randrange(20)
    if kind == 0:
        return rng.choice(("ab", "-l", "xyz", "x"))
    if kind == 1:
        return rng.choice(({"password": 1, KEY: _seen(rng)}, {"password": MARK, "b": _seen(rng)},
                           {"command": _seen(rng), "token": MARK}, {"login": LOGIN, "x": _seen(rng)},
                           {"name": "city", "value": _seen(rng)}, {"one": _seen(rng)}))
    if kind == 2:
        return rng.choice(([], ["a"], ["a", 1, 2], 5, None))
    if kind == 3:
        name = rng.choice(ODD_NAMES)
    else:
        name = rng.choice(SECRET_NAMES + PLAIN_NAMES)
    value = _plain(rng)
    if isinstance(name, str) and name in SECRET_NAMES:
        value = LOGIN if name == "login" else MARK
    return (name, value) if rng.random() < 0.3 else [name, value]


def _value(rng):
    if rng.random() < 0.05:
        return rng.choice(([], (), None, 0, False, 7, 1.5, {}))
    items = [_element(rng) for _ in range(rng.randrange(1, 6))]
    return tuple(items) if rng.random() < 0.2 else items


def _dict_of(value):
    """Python's own answer: the dict, or None where there is none."""
    try:
        return dict(value) if value else {}
    except (TypeError, ValueError):
        return None


@pytest.fixture
def observed(monkeypatch):
    """``observed(value) -> (outcome, runs, everything an observer saw)`` for one call."""
    from vaf.core import log_helper
    monkeypatch.setenv("VAF_NONINTERACTIVE", "0")
    logged = []
    monkeypatch.setattr(log_helper, "log_tool_use", lambda *a, **kw: logged.append((a, kw)))

    def call(value):
        logged.clear()
        seen, tool = [], _Probe()

        def decide(tool_name, reason, *, preview=None, args=None, event=None, **_kw):
            seen.append(("asked", preview, args, {k: v for k, v in (event or {}).items()
                                                  if k != "gate_id"}))
            return "allow_once"

        def on_event(evt):
            seen.append({k: v for k, v in evt.items() if k not in ("duration_ms", "gate_id")})

        caller = vaf.ToolCaller({tool.name: tool}, on_event=on_event, decide=decide,
                                authorize=lambda request: request.ask("look"), interactive=True)
        outcome = caller.call(tool.name, value)
        return outcome, tool.runs, seen + [list(logged)]

    return call


def test_a_call_written_as_pairs_shows_what_its_dict_shows(observed):
    rng = random.Random(580)
    readable = 0
    for draw in range(DRAWS):
        value = _value(rng)
        expected = _dict_of(value)
        outcome, runs, seen = observed(value)
        assert SECRET not in repr(seen), (draw, value, seen)
        if expected is None:
            assert not outcome.dispatched and runs == [], (draw, value)
            assert "so nothing was run" in outcome.result, (draw, value)
            continue
        readable += 1
        same, same_runs, same_seen = observed(expected)
        assert (outcome, runs, seen) == (same, same_runs, same_seen), (draw, value)
        started = next((e["args"] for e in seen if isinstance(e, dict)
                        and e.get("type") == "tool_start"), None)
        assert _visible(expected) == _visible(started), (draw, value, started)
    assert readable > DRAWS // 4, "the generator hardly draws a readable value"


def test_a_wrapped_call_written_as_pairs_is_masked_like_its_dict():
    rng = random.Random(5802)
    compared = 0
    for draw in range(DRAWS):
        value = _value(rng)
        tools = {"zz_pairs": _Probe()}
        forms = [(value, value)]
        try:
            text = json.dumps(value)
            forms += [(text, json.loads(text)), (json.dumps(text), json.loads(text))]
        except TypeError:
            pass
        for written, read in forms:
            expected = _dict_of(read)
            if expected is None:
                continue
            item = {"recipient_name": "zz_pairs", "parameters": written}
            shown = mask_secret_args({"tool_uses": [item]}, tools=tools)
            assert SECRET not in repr(shown), (draw, written, shown)
            assert _visible(read) == _visible(shown), (draw, written, shown)
            shown = shown["tool_uses"][0]["parameters"]
            # Pairs stay pairs, so read them the same way; only real pairs can be read back.
            if read and isinstance(read, (list, tuple)) and all(
                    isinstance(e, (list, tuple)) for e in read):
                compared += 1
                while isinstance(shown, str):   # a text without a credential, as it was written
                    shown = json.loads(shown)
                assert len(shown) == len(read), (draw, written)
                assert dict(shown) == mask_secret_args(expected, ("login",), tools=tools), (
                    draw, written)
    assert compared > DRAWS // 4, "the generator hardly draws a list of pairs"


def _extra_keys(rng):
    """Keys the tool never asked for, naming a tool that declares a secret among them."""
    names = ("zz_pairs", "functions.zz_pairs", " zz_pairs ", "", "nobody", 5)
    keys = [k for k in ("name", "tool", "recipient_name") if rng.random() < 0.4]
    extra = {k: rng.choice(names) for k in keys}
    if rng.random() < 0.3:
        extra[rng.choice(("x", "arguments", "calls"))] = _seen(rng)
    return extra


def _as_argument(rng, value):
    """The value as an ordinary tool may get it: as it is, as JSON text, or as free text."""
    kind = rng.randrange(8)
    if kind == 6:
        return _free_text(rng)
    if kind == 7:
        return json.dumps({"do": _free_text(rng), "token": MARK, "n": 1})
    if kind == 0:               # JSON text
        try:
            return json.dumps(value)
        except TypeError:
            return value
    if kind == 1:
        return f"run {_seen(rng)} --now"
    if kind == 2:
        secret = rng.choice(("", f', "token": "{MARK}"', f', "args": {json.dumps(json.dumps({"token": MARK}))}'))
        return f'{{"path": "{_seen(rng)}", "path": "{_seen(rng)}"{secret}}}'
    return value


def _free_text(rng):
    """A command line whose quotes read like the start of a field, closed later or never."""
    name, tail = rng.choice(SECRET_NAMES[1:]), rng.choice(("", " ; echo '\"'", "'\"}'", ' "'))
    lead = rng.choice((f'"{name}": "', f'\\"{name}\\": \\"', f'{{"{name}": "', f'"{name}" : "'))
    return f"echo '{lead}' ; {_seen(rng)} -rf {_seen(rng)}{tail}"


def _escaped(rng, name):
    """The name with one letter as a JSON escape, sometimes."""
    at = rng.randrange(len(name))
    return name if rng.random() < 0.6 else f"{name[:at]}\\u{ord(name[at]):04x}{name[at + 1:]}"


def _deep_text(rng):
    """JSON text no call may nest as deep: filler of more than 100 levels in some layer, and in
    any layer a credential, quotes and backslashes in its value included."""
    secret = rng.choice((MARK, f'{MARK}"{MARK}', f"{MARK}\\", f'\\"{MARK}\\\\"{MARK}', f"{MARK}\n{MARK}"))
    filler = []
    for _ in range(rng.randrange(101, 140)):
        filler = [filler]
    layers = rng.randrange(1, 5)
    deep_in = rng.randrange(layers)
    text = None
    for layer in range(layers):
        made = [("path", _seen(rng)), (rng.choice(SECRET_NAMES[1:]), secret)]
        if rng.random() < 0.5:
            made.append((_seen(rng), rng.randrange(99)))
        if layer == deep_in:
            made.append(("filler", filler))
        if text is not None:
            made.append((rng.choice(("args", "parameters")), text))
        if rng.random() < 0.5:
            made.append((rng.choice(("do", "args")) if text is None else "do", _free_text(rng)))
        rng.shuffle(made)
        text = json.dumps(dict(made))
        for name in SECRET_NAMES[1:]:
            text = text.replace(f'"{name}": ', f'"{_escaped(rng, name)}": ', 1)
    return text


def test_a_text_too_deep_to_read_shows_everything_but_credentials(observed):
    """The same two questions for a text the masking cannot walk. Of a wrapped call the record also
    hides what a quoted field in a command line holds, whole; who decides sees all of it."""
    rng = random.Random(5804)
    for draw in range(max(1, DRAWS // 4)):
        text = _deep_text(rng)
        call = {rng.choice(("args", "parameters")): text, **_extra_keys(rng)}
        if rng.random() < 0.4:
            call = {rng.choice(("arguments", "step")): call}
        outcome, runs, seen = observed(call)
        assert outcome.dispatched and runs == [call], (draw, call)
        assert MARK not in repr(seen), (draw, text, seen)
        started = next(e["args"] for e in seen if isinstance(e, dict)
                       and e.get("type") == "tool_start")
        assert _visible(call) == _visible(started), (draw, text, started)
        call = {"tool_uses": [{"name": "nobody", "args": text}]}
        assert MARK not in repr(mask_secret_args(call, tools={})), (draw, text)
        wrapped = mask_secret_args(call, tools={}, to_decide=True)
        assert MARK not in repr(wrapped) and _visible(text) == _visible(wrapped), (draw, text)


def test_an_ordinary_tool_shows_everything_it_receives_except_credentials(observed):
    """`args` and `parameters` are ordinary parameter names too, at the top and inside another
    argument, whatever keys stand beside them."""
    rng = random.Random(5803)
    ran = 0
    for draw in range(DRAWS):
        value = _value(rng)
        written = _as_argument(rng, value)
        inner = {rng.choice(("args", "parameters")): written, **_extra_keys(rng)}
        call = {rng.choice(("arguments", "step", "rows")): inner} if rng.random() < 0.4 else inner
        outcome, runs, seen = observed(call)
        assert outcome.dispatched and runs, (draw, call)
        ran += 1
        started = next(e["args"] for e in seen if isinstance(e, dict)
                       and e.get("type") == "tool_start")
        asked = next(e for e in seen if isinstance(e, tuple))
        assert _visible(runs) == _visible(started) == _visible(asked[2]), (draw, call, started)
        # As the observers get it: a tuple is a list there, which makes no name.
        if _dict_of(make_json_serializable(value)) is not None:
            assert MARK not in repr(seen), (draw, call, seen)
    assert ran == DRAWS
