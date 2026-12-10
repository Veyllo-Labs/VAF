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
    for name_key in ("recipient_name", "tool", "name"):
        for args_key in ("parameters", "args"):
            out = mask_secret_args(_wrapped({"login": "x"}, "zz_login", name_key, args_key),
                                   tools=TOOLS)
            assert out["tool_uses"][0][args_key] == {"login": REDACTED}, (name_key, args_key)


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
    out = mask_secret_args(_wrapped('{"password": "hunter2"'), tools=TOOLS)   # cut short
    assert "hunter2" not in json.dumps(out)
    deep = "[" * 500 + "]" * 500
    assert mask_secret_args(_wrapped(deep), tools=TOOLS)["tool_uses"][0]["parameters"] == deep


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
