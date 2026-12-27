# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Build the argument preview a human approves a tool call by.

An approval dialog is a security control only while the rendered text equals
the text that will execute. Measured before this module existed: a U+202E in a
`host_bash` command reached the browser unchanged (and a `<pre>` applies bidi,
so the visible order reverses), an `Authorization: Bearer sk-...` was rendered
in full, and the 300-character cut left no trace - a truncated command looked
exactly like a short one. That matters most on the one lane docs/security/
SANDBOXING.md deliberately leaves unsandboxed BECAUSE the human approval is the
control.

Three transformations, in this order:
1. `sanitize_args` (vaf/core/subagent_debug.py) - the funnel's existing heavy
   field stripper, so a 2 MB file body never becomes a preview.
2. `neutralize` - characters that change how text READS without changing what
   it MEANS become visible markers.
3. `redact` - credential material becomes a placeholder.

Then the string is cut with a marker that fits INSIDE the limit, because the
event field is documented as at most 300 characters (docs/OBSERVABILITY.md).

Stdlib-only: this runs on the dispatch hot path, before any tool executes.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

# Bidi controls, zero-width characters and invisible separators: the set is
# shared with the skill scanner (vaf/skills/scanner.py), which flags the same
# codepoints as "smuggled instructions".
HIDDEN_CHARS = frozenset({
    0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF,          # zero width
    0x200E, 0x200F, 0x061C,                          # directional marks
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,          # embedding / override
    0x2066, 0x2067, 0x2068, 0x2069,                  # isolates
    0x00AD,                                          # soft hyphen
})

# A secret VALUE as it appears in the preview. The preview is JSON text, so a quote the
# command carried arrives escaped (\"...\"); the old bare-word pattern stopped at that
# backslash and "redacted" nothing but the backslash, while the dialog claimed a secret
# had been hidden. Never a value that is already the placeholder (two rules must not
# count one secret twice), and never a $VARIABLE, which names a secret without being one.
_VALUE = r"""(?!\[redacted\])(?!\$)(?:\\"(?:[^"\\]|\\[^"])*\\"|'[^']*'|[^\s"'\\&;]+)"""

# Names that carry a secret, in an assignment (DB_PASSWORD=..., ?token=...) or as a JSON
# key ("password": "..."). "pass" also catches FTP_PASS and passwd. The whole name is read,
# at any length, in linear time: a lookahead finds the secret fragment inside the name, and
# the name itself is taken whole and never given back (`(?=(?P<n>...))(?P=n)`, the atomic
# group Python 3.10 has no syntax for). The obvious form, a lazy run, the fragment and a
# greedy run, retried every split of a long name: measured 13 s for a word of 64,000
# repeated "pass", and this table also reads what a person types (user_secrets.typed_values).
_SECRET_NAME = (r"(?=[A-Za-z0-9_]*?(?:pass|secret|token|api_?key|access_?key|private_?key))"
                r"(?=(?P<secret_name>[A-Za-z0-9_]+))(?P=secret_name)")

# Shared with the access-log filter (vaf/core/log_helper.py), which masks the same
# assignments in request lines: group 1 is kept, the value after it is the secret.
SECRET_ASSIGNMENT = re.compile(r"((?:^|[^A-Za-z0-9_])" + _SECRET_NAME + r"=)" + _VALUE,
                               re.IGNORECASE)

_SECRET_PATTERNS = (
    # (regex, group to keep) - the keep group preserves the surrounding syntax
    # so the reader still sees WHAT was passed, only not its value.
    # A JSON field whose name says it is a secret: a tool argument like {"password": ...}.
    (re.compile(r'("' + _SECRET_NAME + r'"\s*:\s*")(?!\[redacted\])(?:[^"\\]|\\.)+(?=")',
                re.IGNORECASE), r"\1"),
    (re.compile(r"(Bearer\s+)(?!\$)[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE), r"\1"),
    (re.compile(r"(Authorization:\s*Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1"),
    (re.compile(r"((?:X-Api-Key|X-Auth-Token|X-Access-Token|Api-Key|Private-Token)\s*:\s*)"
                + _VALUE, re.IGNORECASE), r"\1"),
    # URL userinfo: the user stays readable, the password goes, the @ and host stay. The
    # value runs to the LAST @ of the segment - a password may contain one.
    (re.compile(r'(//[^/\s:@"\\]+:)(?!\[redacted\])[^/\s"\\]*(?=@)'), r"\1"),
    # --password x / --password=x / --token ... on any command line.
    (re.compile(r"((?:^|[\s\"'])--?(?:password|passwd|pass|token|api[-_]?key|secret|"
                r"client[-_]secret|access[-_]token)(?:=|\s+))" + _VALUE, re.IGNORECASE), r"\1"),
    # curl/wget style user:password (-u, --user, --proxy-user), attached or quoted.
    (re.compile(r"((?:^|[\s\"'])(?:-u|--user|--proxy-user)(?:=|\s*)(?:\\\"|')?[^\s:\"'\\,]+:)"
                r"(?!\[redacted\])(?!\$)[^\s\"'\\]+"), r"\1"),
    # lftp -u user,password
    (re.compile(r"((?:^|[\s\"'])-u\s+(?:\\\"|')?[^\s:\"'\\,]+,)(?!\[redacted\])(?!\$)[^\s\"'\\]+"),
     r"\1"),
    (re.compile(r"(\bsshpass\s+-p\s*)" + _VALUE), r"\1"),
    # mysql -psecret: the password is glued to the flag (a bare -p prompts instead). A
    # scan, not a pattern: see _GluedMysqlPassword.
    (None, r"\1"),
    (re.compile(r"\b(sk-|rk-|pk_live_|ghp_|gho_|ghu_|ghs_|ghr_|xox[baprs]-)"
                r"[A-Za-z0-9_\-]{8,}"), r"\1"),
    (re.compile(r"\b(AKIA)[0-9A-Z]{12,}"), r"\1"),
    (SECRET_ASSIGNMENT, r"\1"),
)


class _GluedMysqlPassword:
    r"""`mysql ... -psecret`: the value glued to `-p` after a mysql-family command on the same
    line, with no `"` between them. It answers exactly as the pattern
    `(\b(?:mysql|...)\b[^\n"]*?\s-p)(?!\[redacted\])(?!\$)(?=[^\s-])[^\s"'\\]+` does (the
    leftmost command, the first flag after it that carries a value, then on after that value),
    but in linear time: that pattern retried every command word up to the end of its line, which
    is quadratic on a long line of them (8 s for 64,000 "mysql "). So the flags and the commands
    are each found once, and a flag is paired with the leftmost command before it that no line
    break or quote separates from it. `subn` is the one method `_scan` calls."""

    _COMMAND = re.compile(r"\b(?:mysql|mysqldump|mysqladmin|mariadb)\b")
    _FLAG = re.compile(r"\s-p(?!\[redacted\])(?!\$)(?=[^\s-])[^\s\"'\\]+")
    _BREAK = re.compile(r'[\n"]')
    # The match a replacement reads: group 1 runs from the command to the flag's "-p".
    _SPLIT = re.compile(r"(.*\s-p).*", re.DOTALL)
    pattern = "mysql-family command, then -p<value>"

    def subn(self, repl, text: str):
        commands = [(m.start(), m.end()) for m in self._COMMAND.finditer(text)]
        breaks = [m.start() for m in self._BREAK.finditer(text)]
        out, last, count, ci, bi = [], 0, 0, 0, 0
        for flag in self._FLAG.finditer(text):
            if flag.start() < last:
                continue
            # The last line break or quote before the flag's whitespace.
            while bi < len(breaks) and breaks[bi] < flag.start():
                bi += 1
            barrier = breaks[bi - 1] if bi else -1
            # The leftmost command after the previous match whose gap to the flag is clear.
            while ci < len(commands) and (commands[ci][0] < last or commands[ci][1] <= barrier):
                ci += 1
            if ci >= len(commands) or commands[ci][1] > flag.start():
                continue
            match = self._SPLIT.fullmatch(text, commands[ci][0], flag.end())
            out.append(text[last:commands[ci][0]])
            out.append(repl(match))
            last = flag.end()
            count += 1
        out.append(text[last:])
        return "".join(out), count


_SECRET_PATTERNS = tuple((_GluedMysqlPassword() if pattern is None else pattern, keep)
                         for pattern, keep in _SECRET_PATTERNS)

REDACTED = "[redacted]"
TRUNCATION_MARK = "... [cut]"


def neutralize(text: str) -> Tuple[str, int]:
    """Replace invisible/direction-changing characters with visible markers.

    Returns (text, count). A dialog that renders the result cannot be made to
    read differently from what runs.
    """
    if not text:
        return text, 0
    out = []
    count = 0
    for ch in text:
        if ord(ch) in HIDDEN_CHARS:
            out.append(f"[U+{ord(ch):04X}]")
            count += 1
        else:
            out.append(ch)
    return "".join(out), count


_SECRET_KEY = re.compile(r"^" + _SECRET_NAME + r"$", re.IGNORECASE)



def mask_secret_args(args: Any, declared: Tuple[str, ...] | list = (), *,
                     tools: Any = None) -> Any:
    """A copy of a tool's arguments with every credential replaced by [redacted]: the
    arguments the tool DECLARES as secret (BaseTool.secret_args) and any key whose name says
    it is one (password, token, api_key, FTP_PASS, ...). For everything that records or shows
    a call - the tool-use log, the timeline, the event stream, the confirmation dialog.

    Lists are masked item by item, and a tool call nested in the arguments (an object with
    its arguments in ``parameters`` or ``args``, as an object or as its JSON text: what
    ``multi_tool_use.parallel`` carries) is masked by the same rule, with the own
    ``secret_args`` of the tool it names when ``tools`` (the registry, name -> tool) is given.
    The name is read by ``tool_dispatch.read_wrapped_call``, the reading the wrapper runs the
    call by, so every spelling it accepts is covered; an item whose name names no known tool
    still has its arguments decoded and masked by the name rule. The outer tool's
    declaration says nothing about the calls it wraps, so the wrapper's arguments used to
    reach every observer in clear.

    Arguments given as a list of (name, value) pairs are masked as the dict the tool gets
    (``tool_dispatch.arguments_as_dict``). In a nested call the pairs stay pairs and only the
    values are masked: `args` is an ordinary parameter name too, and a command line shown as
    an object would not be what runs. Pairs INSIDE an argument value (``{"rows": [["passed",
    12]]}``) are data and stay as they are: nothing reads them as names, and the name rule
    would hide ordinary two-column tables from the person who approves them.

    Anything that is neither a dict nor a list (a tuple counts as one) comes back unchanged."""
    if isinstance(args, (list, tuple)) and args:
        from vaf.core.tool_dispatch import arguments_as_dict
        read = arguments_as_dict(args)
        args = args if read is None else read
    return _masked(args, frozenset(declared or ()), tools)


def _masked(value: Any, declared: frozenset, tools: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_masked(item, frozenset(), tools) for item in value]
    if not isinstance(value, dict):
        return value
    inner = _nested_call_secrets(value, tools)
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if item not in (None, "") and (key in declared or _SECRET_KEY.match(str(key))):
            out[key] = REDACTED
        elif inner is not None and key in _wrapped_args_keys():
            out[key] = _masked_call_args(item, inner, tools)
        elif isinstance(item, (dict, list, tuple)):
            out[key] = _masked(item, frozenset(), tools)
        else:
            out[key] = item
    return out


def _wrapped_args_keys() -> tuple:
    from vaf.core.tool_dispatch import WRAPPED_CALL_ARGS_KEYS
    return WRAPPED_CALL_ARGS_KEYS


def _nested_call_secrets(value: dict, tools: Any) -> frozenset | None:
    """The declared secrets of the tool a nested call names, or None when ``value`` carries no
    call arguments. Fails closed: an item whose name is missing, empty or names no known tool
    is still a call, masked by the name rule (an empty set here)."""
    if not any(k in value for k in _wrapped_args_keys()):
        return None
    try:
        from vaf.core.tool_dispatch import read_wrapped_call
        _raw, name, _arguments = read_wrapped_call(value)
        tool = (tools or {}).get(name) if name else None
        return frozenset(getattr(tool, "secret_args", ()) or ())
    except Exception:
        return frozenset()


def _masked_call_args(item: Any, declared: frozenset, tools: Any) -> Any:
    """A nested call's arguments, masked with its own tool's declaration. Its JSON text is
    masked as the object, or the list of pairs, it decodes to; text inside text is decoded
    too, because the wrapper decodes once and the funnel once more. Arguments that make no
    object (text that does not decode to one, or decodes deeper than any call may nest, or
    another value) are replaced whole when the tool declares a secret, because the text
    patterns know names like `password` and not the declared `login`; otherwise they keep
    only what those patterns let through."""
    from vaf.core.nesting import nesting_depth
    from vaf.core.tool_dispatch import MAX_ARGUMENT_DEPTH, arguments_as_dict
    value = item
    if isinstance(item, str):
        try:
            while isinstance(value, str):
                value = json.loads(value.strip())
            if nesting_depth(arguments_as_dict(value), MAX_ARGUMENT_DEPTH) > MAX_ARGUMENT_DEPTH:
                value = None
        except Exception:
            value = None
    if isinstance(value, dict):
        return _masked(value, declared, tools)
    if isinstance(value, (list, tuple)):
        read = arguments_as_dict(value)
        if read is not None:
            return _masked_pairs(value, read, declared, tools)
    if declared:
        return REDACTED
    return redact(item)[0] if isinstance(item, str) else _masked(item, frozenset(), tools)


def _masked_pairs(pairs: Any, read: dict, declared: frozenset, tools: Any) -> list:
    """``pairs`` with every value masked that the dict they make (``read``) would mask, and
    nothing else changed: a pair a later one replaces is still shown, masked by its own name.
    An element that is no list or tuple but makes a pair all the same (``dict()`` reads the two
    keys of an object, or a two-character string, as name and value) keeps its form, or is
    hidden whole when its name is a secret's."""
    from vaf.core.tool_dispatch import read_wrapped_call
    # A pair may itself carry a nested call's arguments; whose, the pair with its name says.
    raw_name = read_wrapped_call(read)[0]
    named = {"name": raw_name} if isinstance(raw_name, str) else {}
    out = []
    for element in pairs:
        key, item = element
        shown = _masked({**named, key: item}, declared, tools)[key]
        if isinstance(element, (list, tuple)):
            out.append([key, shown])
        else:
            out.append(REDACTED if shown is REDACTED else _masked(element, frozenset(), tools))
    return out


def _scan(text: str, found: Optional[List[str]] = None) -> Tuple[str, int]:
    """The one pass over `_SECRET_PATTERNS`: `text` with every value replaced, and how many.
    With `found`, each replaced value is appended to it as the pattern saw it (the pass works
    on the text the earlier rows already replaced, so a value may contain a placeholder)."""
    count = 0
    for pattern, keep in _SECRET_PATTERNS:
        def _replace(m, k=keep):
            kept = m.expand(k)
            if found is not None:
                found.append(m.group(0)[len(kept):])
            return kept + REDACTED
        text, n = pattern.subn(_replace, text)
        count += n
    return text, count


def redact(text: str) -> Tuple[str, int]:
    """Replace credential material with a placeholder. Returns (text, count)."""
    if not text:
        return text, 0
    return _scan(text)


def secret_values(text: str) -> List[str]:
    """The values `redact` would replace in `text`, read from the same table in the same order:
    for a free text that is no tool argument (what a person typed), where the value itself has
    to be known so it can be hidden wherever it appears later. Every value is a substring of
    `text` at least `user_secrets.MIN_SCRUB_LENGTH` long; a value an earlier row had already
    shortened is returned as the pieces around that row's placeholder. In order, without
    repeats. Never raises."""
    from vaf.core.user_secrets import MIN_SCRUB_LENGTH
    if not isinstance(text, str) or not text:
        return []
    found: List[str] = []
    try:
        _scan(text, found)
    except Exception:
        return []
    # A dict keeps the order and finds a repeat in constant time: a list lookup per value was
    # quadratic in the number of values (a pasted .env of a few thousand lines, seconds).
    out: Dict[str, None] = {}
    for value in found:
        for piece in value.split(REDACTED):
            if len(piece) >= MIN_SCRUB_LENGTH:
                out.setdefault(piece)
    return list(out)


def build_preview(tool_name: str, args: Dict[str, Any] | None,
                  limit: int = 300) -> Dict[str, Any]:
    """The preview plus what had to be done to it.

    Returns {"text", "truncated", "neutralized", "redacted"}. Never raises: a
    preview is a convenience, and an argument that cannot be encoded must not
    turn a security decision into an exception.
    """
    result = {"text": "", "truncated": False, "neutralized": 0, "redacted": 0}
    try:
        from vaf.core.subagent_debug import sanitize_args
        from vaf.core.tool_dispatch import make_json_serializable
        payload = make_json_serializable(args or {})
        # sanitize_args replaces a field with len/sha256/preview. That is right
        # for a log, wrong for a dialog: the human is approving THIS command and
        # must read it. So only the fields that are actually oversized go
        # through it; short ones stay verbatim and get neutralized/redacted.
        if isinstance(payload, dict) and any(
            isinstance(v, (str, bytes)) and len(v) > limit for v in payload.values()
        ):
            payload = sanitize_args(tool_name, payload)
        text = json.dumps(payload, ensure_ascii=False)
    except Exception:
        try:
            text = str(args or {})
        except Exception:
            return result

    text, n_hidden = neutralize(text)
    text, n_secret = redact(text)
    if len(text) > limit:
        # The marker lives INSIDE the limit: the field is documented as at most
        # `limit` characters, and a dialog must be able to tell a short command
        # from a cut one.
        text = text[: max(0, limit - len(TRUNCATION_MARK))] + TRUNCATION_MARK
        result["truncated"] = True
    result["text"] = text
    result["neutralized"] = n_hidden
    result["redacted"] = n_secret
    return result


def preview_notes(preview: Dict[str, Any]) -> str:
    """One human line for what the preview had to change, or ''."""
    bits = []
    if preview.get("neutralized"):
        n = preview["neutralized"]
        bits.append(f"{n} hidden character{'s' if n != 1 else ''} made visible")
    if preview.get("redacted"):
        n = preview["redacted"]
        bits.append(f"{n} secret{'s' if n != 1 else ''} redacted")
    if preview.get("truncated"):
        bits.append("arguments truncated")
    return "; ".join(bits)
