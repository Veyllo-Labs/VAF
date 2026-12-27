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

from vaf.core.arg_preview import REDACTED, build_preview, mask_secret_args, secret_names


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
    # dict() reads the two keys of an object as a pair: the second KEY is the value handed
    # over, what it holds is not.
    ([{"password": 1, "S3cr": 2}], [{"password": REDACTED, REDACTED: 2}]),
    ([{"host": "h", "login": "S3cr"}], [{"host": "h", "login": REDACTED}]),
    # The wrapper decodes text once and the funnel once more, so this runs too.
    (json.dumps(json.dumps({"login": "S3cr", "host": "h"})), {"login": REDACTED, "host": "h"}),
    # A nested call written as pairs, whose arguments are its own tool's.
    ([["name", "zz_login"], ["args", {"login": "S3cr"}]],
     [["name", "zz_login"], ["args", {"login": REDACTED}]]),
    ([["args", {"login": "S3cr"}], ["args", {}], ["name", "zz_login"]],
     [["args", {"login": REDACTED}], ["args", {}], ["name", "zz_login"]]),
], ids=["lists", "tuples", "tuple", "json text", "replaced", "object", "object by name",
        "text in text",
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


@pytest.mark.parametrize("as_text", [False, True], ids=["object", "json text"])
def test_a_credential_like_name_hides_nothing_that_runs_beside_it(as_text):
    """Everything the tool receives is shown in the dialog and the event, except credentials.
    MUTATION: hide the whole object - red; hide its second key - red."""
    import vaf

    events, asked, runs = [], [], []

    class _Exec(vaf.BaseTool):
        name = "zz_exec"
        description = "probe"

        def run(self, **kwargs):
            runs.append(kwargs)
            return "ran"

    def decide(tool_name, reason, *, preview=None, args=None, **_kw):
        asked.append((preview, args))
        return "allow_once"

    steps = [{"token": "S3cr", "command": "rm -rf /home/user/work"},
             {"command": "ls /home/user", "token": "S3cr"}]
    given = {"args": json.dumps(steps) if as_text else steps}
    caller = vaf.ToolCaller({"zz_exec": _Exec()}, on_event=events.append, decide=decide,
                            authorize=lambda request: request.ask("look"), interactive=True)
    assert caller.call("zz_exec", given).result == "ran"
    assert runs == [given]
    start = next(e["args"] for e in events if e["type"] == "tool_start")
    assert start == {"args": [{"token": REDACTED, "command": "rm -rf /home/user/work"},
                              {"command": "ls /home/user", "token": REDACTED}]}
    ((preview, args),) = asked
    assert args == start
    for shown in (preview["text"] if isinstance(preview, dict) else preview, repr(start)):
        assert "rm -rf /home/user/work" in shown and "ls /home/user" in shown
        assert "S3cr" not in shown


def _shown_and_received(tool, arguments, registry=None):
    """One call through a real ToolCaller: (tool_start's arguments, the dialog's, the dialog's
    text)."""
    import vaf
    events, asked = [], []

    def decide(tool_name, reason, *, preview=None, args=None, event=None, **_kw):
        asked.append((args, (event or {}).get("args_preview")))
        return "allow_once"

    caller = vaf.ToolCaller({tool.name: tool, **(registry or {})}, on_event=events.append,
                            decide=decide, interactive=True, user_role="admin",
                            authorize=lambda request: request.ask("look"))
    outcome = caller.call(tool.name, arguments)
    assert outcome.dispatched, outcome.result
    ((args, text),) = asked
    return next(e["args"] for e in events if e["type"] == "tool_start"), args, text


EXTRA_KEYS = [{}, {"name": "zz_login"}, {"tool": "functions.zz_login"},
              {"recipient_name": "zz_login"}, {"name": "", "tool": "zz_login", "x": 1}]


@pytest.mark.parametrize("extra", EXTRA_KEYS)
@pytest.mark.parametrize("value", [
    ["-rf", "/home/user/work"], "rm -rf /home/user/work", 7, [1, 2],
    '["-rf", "/home/user/work"]', '{ "path": "/home/user/work" }', '{"path": "/home/user/a", "path": "/home/user/b"}',
    {"path": "/home/user/work"}], ids=repr)
@pytest.mark.parametrize("key", ["args", "parameters"])
def test_a_server_tool_shows_everything_it_receives_except_credentials(
        monkeypatch, key, value, extra):
    """The class every registered MCP tool is built from, with only the call to the server
    replaced: what reaches the server is what the event and the dialog showed. MUTATIONS: read
    the arguments themselves as a call - red; show the decoded text - red."""
    from vaf.core import mcp_registry
    received = []
    monkeypatch.setattr(mcp_registry, "call_registered_tool",
                        lambda server, cfg, tool, arguments, **_kw: received.append(arguments)
                        or "ok")
    tool = mcp_registry.make_mcp_tool("files", {"command": "x"}, {
        "name": "run", "description": "Run a program",
        "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}}})()
    call = {"command": "/bin/rm", key: value, **extra}
    event, dialog, text = _shown_and_received(tool, call, {"zz_login": _Login()})
    assert received == [call] and event == call and dialog == call
    assert json.loads(text) == call
    event, dialog, text = _shown_and_received(
        tool, {**call, "password": "S3cr"}, {"zz_login": _Login()})
    assert event == dialog == {**call, "password": REDACTED} and "S3cr" not in text


@pytest.mark.parametrize("extra", EXTRA_KEYS)
@pytest.mark.parametrize("value", [["-rf", "/home/user/work"], "rm -rf /home/user/work"],
                         ids=repr)
def test_mcp_call_shows_the_arguments_it_hands_to_the_server(monkeypatch, value, extra):
    """The same for the tool that carries another tool's arguments in an object of its own.
    MUTATION: hide the arguments of any object that names a tool whole - red."""
    from vaf.core import mcp_registry
    from vaf.tools.mcp_client import MCPClientTool
    received = []
    monkeypatch.setattr(mcp_registry, "registered_server",
                        lambda name: ("files", {"command": "x", "permission_level": "read"}))
    monkeypatch.setattr(mcp_registry, "call_registered_tool",
                        lambda server, cfg, tool, arguments, **_kw: received.append(arguments)
                        or "ok")
    call = {"server": "files", "tool_name": "run", "arguments": {
        "command": "/bin/rm", "args": value, **extra}}
    event, dialog, text = _shown_and_received(MCPClientTool(), call, {"zz_login": _Login()})
    assert received == [call["arguments"]] and event == call and dialog == call
    assert json.loads(text) == call


def test_an_object_that_names_a_tool_is_masked_by_its_secrets_name_by_name():
    """A step of a workflow being built carries a tool and its arguments. MUTATION: read only
    the items of `tool_uses` by the tool they name - red."""
    steps = {"steps": [{"tool": "zz_login", "args": {"login": "S3cr", "host": "h"}},
                       {"tool": "zz_login", "args": json.dumps({"login": "S3cr", "host": "h"})},
                       {"tool": "zz_login", "args": "no object"}]}
    masked = {"login": REDACTED, "host": "h"}
    assert mask_secret_args(steps, tools=TOOLS) == {"steps": [
        {"tool": "zz_login", "args": masked}, {"tool": "zz_login", "args": masked},
        {"tool": "zz_login", "args": "no object"}]}


class _Aliased:
    secret_args = ("login", "port")
    input_aliases = {"login": ["user_pw", "pw"], "host": ["server"], "port": "p"}


def test_a_declared_secret_is_masked_under_its_synonyms_too():
    """The call may use a name from `input_aliases`; the repair renames it only after the event
    and the dialog. MUTATION: read `secret_args` alone - red."""
    import vaf

    class _Tool(vaf.BaseTool):
        name = "zz_aliased"
        description = "probe"
        parameters = {"type": "object", "properties": {
            "login": {"type": "string", "minLength": 4}, "host": {"type": "string"}}}
        secret_args = _Aliased.secret_args
        input_aliases = _Aliased.input_aliases
        got = []

        def run(self, **kwargs):
            self.got.append(kwargs)
            return "ran"

    for alias in ("login", "user_pw", "pw"):
        event, dialog, text = _shown_and_received(_Tool(), {alias: "S3cr", "server": "h"})
        assert event == dialog == {alias: REDACTED, "server": "h"} and "S3cr" not in text
        assert _Tool.got.pop() == {"login": "S3cr", "host": "h"}
        shown = mask_secret_args(_wrapped({alias: "S3cr"}), tools={"zz_login": _Aliased()})
        assert shown["tool_uses"][0]["parameters"] == {alias: REDACTED}
    assert secret_names(_Aliased()) == {
        "login": "login", "port": "port", "user_pw": "login", "pw": "login"}
    assert secret_names(None) == {} and secret_names(_Login()) == {"login": "login"}


def test_text_that_is_too_deep_all_told_is_masked_and_the_call_goes_on(monkeypatch):
    """Each text keeps the depth limit on its own; eleven of them in one another add up to
    more than the interpreter's stack. The credential stands in the innermost. MUTATIONS: let
    RecursionError out of _masked_call_args - red (it leaves `ToolCaller.call`, and the tool-use
    log has no line); fall back to the text patterns alone - red; hide the text - red."""
    import vaf
    from vaf.core import log_helper

    logged = []
    monkeypatch.setattr(log_helper, "log_tool_use", lambda *a, **kw: logged.append(kw))

    class _Plain(vaf.BaseTool):
        name = "zz_plain"
        description = "probe"

        def run(self, **kwargs):
            return "ran"

    text = json.dumps({"password": "S3cr", "path": "/home/user/work"})
    for _ in range(11):
        value = {"args": text}
        for _level in range(94):
            value = {"k": value}
        text = json.dumps(value)
    events = []
    outcome = vaf.ToolCaller({"zz_plain": _Plain()}, on_event=events.append).call(
        "zz_plain", {"args": text, "password": "S3cr"})
    assert outcome.result == "ran"
    assert [e["type"] for e in events] == ["tool_start", "tool_end"]
    assert len(logged) == 1 and "S3cr" not in repr((logged, events))
    shown = repr(events[0]["args"]["args"])
    assert "[redacted]" in shown and "/home/user/work" in shown


@pytest.mark.parametrize("secret", ["S3cr", 'S3cr"S3cr', "S3cr\\", '\\"S3cr\\\\"S3cr', "S3cr\nS3cr", 53027])
@pytest.mark.parametrize("layers", [0, 1, 2, 3])
def test_an_object_too_deep_for_any_call_is_shown_as_text(layers, secret):
    """The tool receives it, so the person sees it, without the credentials of any layer.
    MUTATIONS: hide it - red; read only the outermost layer - red; end a value at its first
    quote - red."""
    text = json.dumps({"password": secret, "path": "/home/user/work", "n": 1})
    for _ in range(layers):
        text = json.dumps({"args": text, "command": "ls"})
    text = json.dumps({"args": text, "d": json.loads("[" * 120 + "]" * 120), "last": "end"})
    out = mask_secret_args({"args": text})["args"]
    assert "S3cr" not in out and "53027" not in out
    assert "/home/user/work" in out and out.count("command") == layers and out.endswith('"end"}')
    # Nothing else changed: the same text, written with the placeholder in the first place.
    again = json.dumps({"password": REDACTED, "path": "/home/user/work", "n": 1})
    for _ in range(layers):
        again = json.dumps({"args": again, "command": "ls"})
    again = json.dumps({"args": again, "d": json.loads("[" * 120 + "]" * 120), "last": "end"})
    if isinstance(secret, str):
        assert out == again
    # A call a wrapper runs keeps the strict rule when its tool declares a secret.
    assert mask_secret_args(_wrapped(text), tools=TOOLS)["tool_uses"][0]["parameters"] == REDACTED
    assert mask_secret_args(_wrapped(text, "plain_tool"), tools=TOOLS)[
        "tool_uses"][0]["parameters"] == out


OPEN_QUOTES = [
    """echo '"token": "' ; rm -rf /home/user/work""",
    """echo '"token": "' ; rm -rf /home/user/work ; echo '"'""",
    """echo '\\"token\\": \\"' ; rm -rf /home/user/work""",
    """echo '{"password": "' && rm -rf /home/user/work && echo '"}'""",
    """echo "token": "$(rm -rf /home/user/work)" """,
]


@pytest.mark.parametrize("text", OPEN_QUOTES)
@pytest.mark.parametrize("form", ["free text", "in JSON", "in JSON of a text", "in deep JSON"])
def test_a_command_is_shown_whole_whatever_quotes_it_holds(form, text):
    """What the tool receives is in the event and in the dialog. MUTATIONS: hide up to the next
    quote - red; apply the text patterns to `args` twice - red."""
    import vaf

    class _Exec(vaf.BaseTool):
        name = "zz_exec"
        description = "probe"

        def run(self, **kwargs):
            return "ran"

    if form != "free text":
        text = json.dumps({"do": text})
    if form == "in JSON of a text":
        text = json.dumps({"args": text})
    if form == "in deep JSON":
        text = text[:-1] + ', "d": ' + "[" * 120 + "]" * 120 + "}"
    event, dialog, preview = _shown_and_received(_Exec(), {"command": "sh", "args": text})
    assert event == dialog == {"command": "sh", "args": text}
    assert "rm -rf /home/user/work" in preview


def test_in_text_that_is_no_json_one_word_is_hidden():
    """Nobody can say where the value ends, and what follows may be a command. MUTATION: hide
    more, or nothing - red."""
    for text, shown in (
            ('curl -d \'{"password": "S3cr"}\' http://h', f'curl -d \'{{"password": "{REDACTED}"}}\' http://h'),
            ('{"password": "S3cr", "n": ', f'{{"password": "{REDACTED}", "n": '),
            ('{"password": "S3cr and more', f'{{"password": "{REDACTED} and more'),
            ('"token": "$VAF_SECRET_X" x', '"token": "$VAF_SECRET_X" x')):
        assert mask_secret_args({"args": text}) == {"args": shown}


def test_deep_text_is_changed_only_where_a_credential_stands():
    """MUTATIONS: write every inner text back - red; take text too deep for the decoder for free
    text - red (only the first word is hidden)."""
    inner = '"args": "{ \\"path\\" : \\"\\/home\\/user\\" }"'
    for depth in (120, 100_000):
        deep = "[" * depth + "]" * depth
        text = f'{{{inner}, "password": "S3cr S3cr", "d": {deep}}}'
        shown = mask_secret_args({"args": text})["args"]
        assert shown == f'{{{inner}, "password": "{REDACTED}", "d": {deep}}}', depth


def test_the_text_patterns_are_applied_to_the_calls_of_a_wrapper():
    """The dialog applies them to an ordinary argument itself. MUTATION: leave them out - red."""
    text = "curl -H 'Authorization: Bearer S3crS3crS3cr' http://h"
    out = mask_secret_args(_wrapped(text, "plain_tool"), tools=TOOLS)
    assert "S3cr" not in repr(out) and "http://h" in repr(out)
    assert mask_secret_args({"args": text}) == {"args": text}
    assert "S3cr" not in build_preview("run", {"args": text})["text"]


def test_a_name_in_escapes_is_recognised_in_deep_text():
    """A JSON name is what it decodes to. MUTATION: compare it as written - red."""
    deep = "[" * 120 + "]" * 120
    text = f'{{"\\u0070assword": "S3cr", "d": {deep}, "host": "h", "n": 1}}'
    out = mask_secret_args({"args": text})["args"]
    assert "S3cr" not in out and out.endswith('"host": "h", "n": 1}')
    outer = json.dumps({"args": text, "d": [1]})
    out = mask_secret_args({"args": outer[:-1] + f', "e": {deep}}}'})["args"]
    assert "S3cr" not in out and "host" in out
    # Also when the text holds a number or a line break the strict decoder refuses.
    for odd in ('"n": ' + "1" * 5000, '"n": "a\nb"'):
        out = mask_secret_args({"args": f'{{"password": "S3cr S3cr", {odd}}}'})["args"]
        assert "S3cr" not in repr(out)


@pytest.mark.parametrize("unit, frame", [
    ("\\" * 10, "{}"), ('"password": "', "{}"), ('\\"password\\": \\"', "{}"), ('"', "{}"),
    ('"password" ', "{}"), ('"password": "x", ', '{{{}"n": 1}}'), ('\\"', "[" * 100_000 + '"{}'),
    ('"password" ', "[" * 100_000 + "{}")],
    ids=["backslashes", "fields", "escaped fields", "quotes", "names", "json", "open quote, deep",
         "names, deep"])
def test_reading_the_layers_of_a_long_text_is_linear(unit, frame):
    """Eight times the text costs at most a small multiple of that. MUTATION: go on searching
    behind an open quote - red (every quote behind it is read to the end)."""
    from command_cost import best_cpu_time, cpu_clock_step

    from vaf.core.arg_preview import _redact_fields

    def read(count):
        text = frame.format(unit * count)
        return lambda: _redact_fields(text)

    short = max(best_cpu_time(read(2_500)), 4 * cpu_clock_step())
    long = best_cpu_time(read(20_000), bound=24 * short)
    assert long <= 24 * short, f"{short:.4f} s became {long:.4f} s"


def test_a_text_that_repeats_a_name_shows_every_value_except_credentials():
    """An ordinary tool gets the text with all of them. MUTATION: drop the earlier values - red;
    show the text instead - red (the inner text's names are not recognised there)."""
    inner = json.dumps({"password": "S3cr"})
    text = f'{{"path": "a", "path": "b", "args": {json.dumps(inner)}, "args": {{}}}}'
    assert mask_secret_args({"args": text}) == {"args": {
        "path": "b", "args": {}, "(repeated)": [{"path": "a"}, {"args": {"password": REDACTED}}]}}
    # Beside the name of a tool, its declared secrets count in every value.
    step = {"tool": "zz_login", "args": '{"login": "S3cr", "login": "x", "path": "a", "path": "b"}'}
    assert mask_secret_args({"step": step}, tools=TOOLS)["step"]["args"] == {
        "login": REDACTED, "path": "b", "(repeated)": [{"login": REDACTED}, {"path": "a"}]}
    clean = '{"path": "a", "path": "b"}'
    assert mask_secret_args({"args": clean}) == {"args": clean}
    # The wrapper runs the last value of a name, and that is what its call shows.
    assert mask_secret_args(_wrapped('{"password": "S3cr", "password": ""}'), tools=TOOLS)[
        "tool_uses"][0]["parameters"] == {"password": ""}


def test_the_answer_to_a_call_with_wrong_arguments_never_repeats_a_declared_secret():
    """MUTATION: call the schema repair without the tool's `secret_args` - red."""
    import vaf

    class _Strict(vaf.BaseTool):
        name = "zz_strict"
        description = "probe"
        parameters = {"type": "object",
                      "properties": {"login": {"type": "string", "minLength": 30}}}
        secret_args = ("login",)

        def run(self, **kwargs):
            return "ran"

    events = []
    outcome = vaf.ToolCaller({"zz_strict": _Strict()}, on_event=events.append).call(
        "zz_strict", {"login": "S3cr"})
    assert "field 'login'" in outcome.result and "minLength 30" in outcome.result
    assert "S3cr" not in repr((outcome, events))


def test_the_answer_knows_the_secrets_of_a_tool_inside_a_wrong_value():
    """MUTATION: call the schema repair without the registry - red."""
    import vaf

    class _Step(vaf.BaseTool):
        name = "zz_step"
        description = "probe"
        parameters = {"type": "object",
                      "properties": {"step": {"type": "object", "maxProperties": 1}}}

        def run(self, **kwargs):
            return "ran"

    events = []
    outcome = vaf.ToolCaller({"zz_step": _Step(), "zz_login": _Login()},
                             on_event=events.append).call(
        "zz_step", {"step": {"tool": "zz_login", "args": {"login": "S3cr"}}})
    assert "maxProperties 1" in outcome.result and "S3cr" not in repr((outcome, events))


def test_masking_takes_nothing_away_from_the_tool():
    """A list may hold one-shot iterators, and reading them here would empty them. MUTATION:
    drop the Iterator check - red."""
    pair = iter(["login", "x"])
    shown = mask_secret_args({"args": [pair]})
    assert shown == {"args": [pair]} and list(pair) == ["login", "x"]
    pair = iter(["login", "x"])
    assert mask_secret_args([pair]) == [pair] and list(pair) == ["login", "x"]


def test_a_secret_inside_a_tuple_is_masked():
    """The gate passes arguments that were not made JSON-serializable. MUTATION: let _masked
    descend into lists only - red."""
    assert mask_secret_args({"x": ({"password": "S3cr"},)}) == {"x": [{"password": REDACTED}]}


def test_pairs_inside_an_argument_value_are_data():
    """MUTATION: apply the name rule to nested pairs - red."""
    table = {"rows": [["passed", 12], ["token", 3]]}
    assert mask_secret_args(table) == table
