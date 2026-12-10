# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`mask_secret_args` on a tool call that wraps other tool calls.

`multi_tool_use.parallel` carries a list of calls, each naming its tool and carrying that
tool's arguments. The outer tool's declaration says nothing about them, so the rule has to
descend into the list and mask each wrapped call by its own tool's `secret_args`, with the
name rule on top, whether the arguments arrive as an object or as their JSON text.
"""
import json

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


def test_the_wrapper_and_the_masking_read_an_item_the_same_way():
    """One reading of a wrapped item, so the masked tool is the one that runs. MUTATION: give
    _run_multi_tool_use its own `recipient_name or tool or name` again - red."""
    import ast
    from pathlib import Path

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
    reads = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
             and isinstance(c.func, ast.Attribute) and c.func.attr == "get"
             and isinstance(c.func.value, ast.Name) and c.func.value.id == "item"
             and c.args and isinstance(c.args[0], ast.Constant)
             and c.args[0].value in ("recipient_name", "tool", "name", "parameters", "args")]
    assert "read_wrapped_call" in calls and reads == []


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
