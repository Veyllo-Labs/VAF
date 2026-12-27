# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Arguments written as anything `dict()` might read, against `dict()` itself.

The funnel reads a value that is no text by `tool_dispatch.arguments_as_dict`, and the masking
hides by the same reading. Oracle: Python's own `dict(value)`. Where it succeeds, the call shows
exactly what the same call with the dict handed over shows; where it raises, no tool runs. In
every draw a value under a declared or credential-like name appears in no event, log line or
confirmation.

Seeded; `VAF_FUZZ_DRAWS` runs more outside the suite.
"""
import json
import os
import random

import pytest

import vaf
from vaf.core.arg_preview import mask_secret_args

DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "2000"))
MARK = "S3cr3tMark"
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


def _plain(rng, depth=0):
    kind = rng.randrange(9 if depth < 3 else 5)
    if kind < 5:
        return (rng.randrange(99), "text", "", None, rng.random() < 0.5)[kind]
    if kind == 5:
        return [_plain(rng, depth + 1) for _ in range(rng.randrange(3))]
    if kind == 6:
        return {rng.choice(SECRET_NAMES[1:]): MARK, "k": _plain(rng, depth + 1)}
    if kind == 7:
        return ({"token": MARK},)
    return {"name": "zz_pairs", "args": rng.choice(({"login": MARK}, [["login", MARK]]))}


def _element(rng):
    """One element of the list, and whether it is a pair at all."""
    kind = rng.randrange(20)
    if kind == 0:
        return rng.choice(("ab", "-l", "xyz", "x"))
    if kind == 1:
        return rng.choice(({"password": 1, MARK: 2}, {"password": MARK, "b": 2},
                           {"name": "city", "value": 1}, {"one": 1}))
    if kind == 2:
        return rng.choice(([], ["a"], ["a", 1, 2], 5, None))
    if kind == 3:
        name = rng.choice(ODD_NAMES)
    else:
        name = rng.choice(SECRET_NAMES + PLAIN_NAMES)
    value = MARK if isinstance(name, str) and name in SECRET_NAMES else _plain(rng)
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
        assert MARK not in repr(seen), (draw, value, seen)
        if expected is None:
            assert not outcome.dispatched and runs == [], (draw, value)
            assert "so nothing was run" in outcome.result, (draw, value)
            continue
        readable += 1
        same, same_runs, same_seen = observed(expected)
        assert (outcome, runs, seen) == (same, same_runs, same_seen), (draw, value)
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
            assert MARK not in repr(shown), (draw, written, shown)
            shown = shown["tool_uses"][0]["parameters"]
            # Pairs stay pairs, so read them the same way; only real pairs can be read back.
            if read and isinstance(read, (list, tuple)) and all(
                    isinstance(e, (list, tuple)) for e in read):
                compared += 1
                assert len(shown) == len(read), (draw, written)
                assert dict(shown) == mask_secret_args(expected, ("login",), tools=tools), (
                    draw, written)
    assert compared > DRAWS // 4, "the generator hardly draws a list of pairs"
