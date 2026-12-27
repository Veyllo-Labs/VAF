# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`mask_secret_args` on a tool call that wraps other tool calls.

`multi_tool_use.parallel` carries a list of calls, each naming its tool and carrying that
tool's arguments. The outer tool's declaration says nothing about them, so the rule has to
descend into the list and mask each wrapped call by its own tool's `secret_args`, with the
name rule on top, whether the arguments arrive as an object or as their JSON text.
"""
import ast
import json
from pathlib import Path

import pytest

from vaf.core.arg_preview import REDACTED, mask_secret_args


class _Login:
    secret_args = ("login",)


TOOLS = {"zz_login": _Login()}


def _wrapped(params, name="functions.zz_login", name_key="recipient_name", args_key="parameters"):
    return {"tool_uses": [{name_key: name, args_key: params}]}


def test_a_wrapped_call_is_masked_by_its_own_tools_declaration():
    """MUTATION: ignore the named tool's secret_args - red."""
    out = mask_secret_args(_wrapped({"login": "hunter2", "host": "h"}), tools=TOOLS)
    assert out["tool_uses"][0]["parameters"] == {"login": REDACTED, "host": "h"}
    assert out["tool_uses"][0]["recipient_name"] == "functions.zz_login"


def test_every_spelling_the_wrapper_accepts():
    """Including an empty or missing key in front of the name the wrapper runs: the wrapper
    takes the first NON-EMPTY name. MUTATION: let the masker pick its own name (the first
    string, say) instead of read_wrapped_call's - red on the empty-name shapes."""
    for name_key in ("recipient_name", "tool", "name"):
        for args_key in ("parameters", "args"):
            out = mask_secret_args(_wrapped({"login": "x"}, "zz_login", name_key, args_key),
                                   tools=TOOLS)
            assert out["tool_uses"][0][args_key] == {"login": REDACTED}, (name_key, args_key)
    for item in ({"recipient_name": "", "name": "zz_login", "parameters": {"login": "S3cr"}},
                 {"recipient_name": "", "tool": "functions.zz_login", "args": {"login": "S3cr"}},
                 {"recipient_name": None, "tool": "", "name": " zz_login ",
                  "parameters": json.dumps({"login": "S3cr"})},
                 {"tool": "zz_login", "parameters": "", "args": {"login": "S3cr"}}):
        assert "S3cr" not in json.dumps(mask_secret_args({"tool_uses": [item]}, tools=TOOLS)), item


def _own_reads_of_an_item(fn) -> list:
    """Every read of a wrapped call's keys off ``item`` in ``fn``: `item.get("name")` and
    `item["name"]`."""
    keys = ("recipient_name", "tool", "name", "parameters", "args")

    def _reads_item(owner, key) -> bool:
        return (isinstance(owner, ast.Name) and owner.id == "item"
                and isinstance(key, ast.Constant) and key.value in keys)

    return [n for n in ast.walk(fn)
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get" and n.args and _reads_item(n.func.value, n.args[0]))
            or (isinstance(n, ast.Subscript) and _reads_item(n.value, n.slice))]


@pytest.mark.parametrize("line, count", [
    ('item["recipient_name"]', 1), ("item['args']", 1), ('item.get("tool")', 1),
    ('item["tool"] or item.get("name")', 2), ('item["success"]', 0), ('other["name"]', 0)])
def test_the_guard_sees_both_ways_of_reading_an_item(line, count):
    """MUTATION: drop the ast.Subscript case of `_own_reads_of_an_item` - red."""
    assert len(_own_reads_of_an_item(ast.parse(f"def f(item, other):\n    return {line}"))) == count


def test_the_wrapper_and_the_masking_read_an_item_the_same_way():
    """One reading of a wrapped item, so the masked tool is the one that runs. MUTATION: give
    _run_multi_tool_use its own `recipient_name or tool or name` again - red."""
    from vaf.core.tool_dispatch import read_wrapped_call
    assert read_wrapped_call({"recipient_name": "", "tool": "functions.x", "args": "{}"}) == (
        "functions.x", "x", "{}")
    assert read_wrapped_call({"name": 5, "parameters": {"a": 1}}) == (5, None, {"a": 1})
    assert read_wrapped_call({}) == (None, None, {})
    source = (Path(__file__).resolve().parents[1] / "vaf" / "core" / "agent.py").read_text(
        encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(source))
              if isinstance(n, ast.FunctionDef) and n.name == "_run_multi_tool_use")
    calls = {c.func.id for c in ast.walk(fn) if isinstance(c, ast.Call)
             and isinstance(c.func, ast.Name)}
    assert "read_wrapped_call" in calls and _own_reads_of_an_item(fn) == []


def test_an_item_without_a_known_name_is_still_masked_by_the_name_rule():
    """Fail closed: no name, an empty one or an unknown one, and the arguments are still
    decoded and masked by the name rule."""
    for item in ({"parameters": json.dumps({"password": "S3cr"})},
                 {"recipient_name": "", "args": json.dumps({"token": "S3cr"})},
                 {"name": "nobody_knows", "parameters": {"api_key": "S3cr"}}):
        assert "S3cr" not in json.dumps(mask_secret_args({"tool_uses": [item]}, tools=TOOLS)), item


def test_arguments_that_cannot_be_masked_as_an_object_are_hidden_whole_for_a_declared_secret():
    """Deeper than any call may nest, or no object at all: the text patterns would let the
    declared `login` through, so the whole argument goes. MUTATION: fall back to the text
    patterns for a tool that declares a secret - red."""
    deep = json.dumps({"login": "S3cr", "d": json.loads("[" * 120 + "]" * 120)})
    for params in (deep, json.dumps([{"login": "S3cr"}]), [{"login": "S3cr"}]):
        out = mask_secret_args(_wrapped(params), tools=TOOLS)
        assert out["tool_uses"][0]["parameters"] == REDACTED, params
    # A tool without a declared secret keeps what the text patterns allow.
    out = mask_secret_args(_wrapped(json.dumps([{"note": "keep"}]), "plain_tool"), tools=TOOLS)
    assert out["tool_uses"][0]["parameters"] == json.dumps([{"note": "keep"}])


def test_lists_are_masked_by_the_name_rule_without_a_registry():
    """MUTATION: stop descending into lists - red."""
    out = mask_secret_args({"items": [{"password": "p", "keep": 1}, "plain"]})
    assert out == {"items": [{"password": REDACTED, "keep": 1}, "plain"]}
    out = mask_secret_args(_wrapped({"api_key": "k", "login": "x"}))
    assert out["tool_uses"][0]["parameters"] == {"api_key": REDACTED, "login": "x"}


def test_json_text_arguments_are_masked_as_the_object_they_decode_to():
    out = mask_secret_args(_wrapped(json.dumps({"login": "hunter2"})), tools=TOOLS)
    assert out["tool_uses"][0]["parameters"] == {"login": REDACTED}


def test_text_that_is_no_object_keeps_only_what_the_text_patterns_allow():
    """For a tool that declares no secret (a declared one is hidden whole, see below)."""
    out = mask_secret_args(_wrapped('{"password": "hunter2"', "plain_tool"), tools=TOOLS)
    assert "hunter2" not in json.dumps(out)                                  # cut short
    deep = "[" * 500 + "]" * 500
    out = mask_secret_args(_wrapped(deep, "plain_tool"), tools=TOOLS)
    assert out["tool_uses"][0]["parameters"] == deep


def test_the_outer_declaration_and_the_input_stay_as_they_were():
    args = _wrapped({"login": "x"})
    before = json.dumps(args)
    assert mask_secret_args(args, ("tool_uses",)) == {"tool_uses": REDACTED}
    mask_secret_args(args, tools=TOOLS)
    assert json.dumps(args) == before, "the caller's arguments were edited"


def test_the_tool_caller_preview_masks_a_wrapped_call():
    """The event stream and the tool-use log read ToolCaller._preview. MUTATION: drop the
    registry there - red."""
    import vaf
    caller = vaf.ToolCaller({"zz_login": _Login()})
    preview = caller._preview("multi_tool_use.parallel", _wrapped({"login": "hunter2"}))
    assert "hunter2" not in json.dumps(preview)


# Arguments written as a list of (name, value) pairs.

@pytest.mark.parametrize("as_pairs", [
    lambda d: [[k, v] for k, v in d.items()],
    lambda d: [(k, v) for k, v in d.items()],
    lambda d: tuple([k, v] for k, v in d.items()),
], ids=["lists", "tuples", "tuple of lists"])
def test_a_call_handed_over_as_pairs_shows_no_credential_anywhere(monkeypatch, as_pairs):
    """The tool runs with both values; the log, the event stream, the gate and the responder
    see neither. MUTATION: read the pairs only in `ToolCaller._dispatch` - red."""
    import vaf
    from vaf.core import log_helper

    monkeypatch.setenv("VAF_NONINTERACTIVE", "0")
    runs, events, requests, asked, logged = [], [], [], [], []
    monkeypatch.setattr(log_helper, "log_tool_use",
                        lambda *a, **kw: logged.append((a, kw)))

    class _Probe(vaf.BaseTool):
        name = "zz_pairs_probe"
        description = "probe"
        parameters = {"type": "object", "properties": {
            k: {"type": "string"} for k in ("login", "token", "host")}}
        secret_args = ("login",)

        def run(self, **kwargs):
            runs.append(kwargs)
            return "ran"

    def authorize(request):
        requests.append(request)
        return request.ask("needs a look")

    def decide(tool_name, reason, *, preview=None, args=None, event=None, **_kw):
        asked.append((preview, args, event))
        return "allow_once"

    caller = vaf.ToolCaller({"zz_pairs_probe": _Probe()}, on_event=events.append,
                            authorize=authorize, decide=decide, interactive=True)
    secret = {"token": "S3cr", "login": "L0gin", "host": "h"}
    outcome = caller.call("zz_pairs_probe", as_pairs(secret))
    assert outcome.dispatched and outcome.result == "ran", outcome.result
    assert runs == [secret]
    assert requests[0].args == secret and type(requests[0].args) is dict
    shown = {"token": REDACTED, "login": REDACTED, "host": "h"}
    assert [e["args"] for e in events if e["type"] == "tool_start"] == [shown]
    assert asked[0][1] == shown
    assert len(logged) == 1 and "[redacted]" in repr(logged)
    seen = repr((events, asked, logged))
    assert "S3cr" not in seen and "L0gin" not in seen


def test_pairs_are_masked_as_the_dict_they_make():
    """For a caller that hands them to the masking itself (the wrapper's own tool_start).
    MUTATION: drop the pair branch in mask_secret_args - red."""
    pairs = [["login", "x"], ("password", "y"), ["host", "h"], ["host", "later"]]
    assert mask_secret_args(pairs, ("login",)) == {
        "login": REDACTED, "password": REDACTED, "host": "later"}
    assert mask_secret_args([1, 2]) == [1, 2] and mask_secret_args([]) == []


@pytest.mark.parametrize("params, shown", [
    ([["login", "S3cr"], ["host", "h"]], [["login", REDACTED], ["host", "h"]]),
    ([("password", "S3cr"), ("host", "h")], [["password", REDACTED], ["host", "h"]]),
    ((("login", "S3cr"),), [["login", REDACTED]]),
    (json.dumps([["login", "S3cr"], ["token", "S3cr"], ["n", 1]]),
     [["login", REDACTED], ["token", REDACTED], ["n", 1]]),
    # A pair a later one replaces does not run, and is not shown in clear either.
    ([["password", "S3cr"], ["password", ""]], [["password", REDACTED], ["password", ""]]),
    # dict() reads the two keys of an object as a pair.
    ([{"password": 1, "S3cr": 2}], [REDACTED]),
    # The wrapper decodes text once and the funnel once more, so this runs too.
    (json.dumps(json.dumps({"login": "S3cr", "host": "h"})), {"login": REDACTED, "host": "h"}),
    # A nested call written as pairs, whose arguments are its own tool's.
    ([["name", "zz_login"], ["args", {"login": "S3cr"}]],
     [["name", "zz_login"], ["args", {"login": REDACTED}]]),
    ([["args", {"login": "S3cr"}], ["args", {}], ["name", "zz_login"]],
     [["args", {"login": REDACTED}], ["args", {}], ["name", "zz_login"]]),
], ids=["lists", "tuples", "tuple", "json text", "replaced", "object", "text in text",
        "nested", "nested replaced"])
def test_a_wrapped_call_written_as_pairs_is_masked(params, shown):
    """MUTATIONS: drop the list branch of _masked_call_args, decode text only to an object,
    decode it only once - each red."""
    out = mask_secret_args(_wrapped(params), tools=TOOLS)
    assert out["tool_uses"][0]["parameters"] == shown


def test_double_text_of_a_tool_without_a_declaration_is_masked_by_the_name_rule():
    """The text patterns do not see a name whose quotes are escaped. MUTATION: decode once - red."""
    params = json.dumps(json.dumps({"password": "S3cr"}))
    assert "S3cr" not in json.dumps(mask_secret_args(_wrapped(params, "plain_tool"), tools=TOOLS))


def test_an_ordinary_args_parameter_is_shown_as_it_runs():
    """`args` and `parameters` are ordinary parameter names as well, and `dict()` reads far more
    than pairs: ["-l", "-a"] makes {"-": "a"}. The person who approves such a call must read
    what runs. MUTATION: return the dict in _masked_call_args - red."""
    for value in (["-l", "-a"], ["ls", "-a"], [["--flag", "a"], ["--flag", "b"]],
                  [{"name": "city", "value": "Berlin"}, {"name": "unit", "value": "C"}]):
        for key in ("args", "parameters"):
            assert mask_secret_args({"command": "run", key: value}) == {
                "command": "run", key: value}


def test_a_secret_inside_a_tuple_is_masked():
    """The gate passes arguments that were not made JSON-serializable. MUTATION: let _masked
    descend into lists only - red."""
    assert mask_secret_args({"x": ({"password": "S3cr"},)}) == {"x": [{"password": REDACTED}]}


def test_pairs_inside_an_argument_value_are_data():
    """MUTATION: apply the name rule to nested pairs - red."""
    table = {"rows": [["passed", 12], ["token", 3]]}
    assert mask_secret_args(table) == table
