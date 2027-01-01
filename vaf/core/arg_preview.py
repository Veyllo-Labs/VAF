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
3. `redact` - credential material becomes a placeholder, and nothing that runs does: in a text
   a person decides on, a value ends where a shell would read on (`_WORD`).

Then the string is cut with a marker that fits INSIDE the limit, because the
event field is documented as at most 300 characters (docs/OBSERVABILITY.md).

Stdlib-only: this runs on the dispatch hot path, before any tool executes.
"""
from __future__ import annotations

import json
import os
import re
from collections import deque
from collections.abc import Iterator
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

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

# What a shell reads as a blank between two words, as the preview writes it.
_GAP = r"(?:\s|\\t|\\\\\\n)"
# The same and any line break, in both forms: this table reads the text itself and
# the JSON of a call that holds it.
_BLANK = r"(?:\s|\\[nrt])"
_BEGIN = r"(?:^|[\s\"']|\\[nrt])"


class _JsonField:
    r"""A JSON string whose name says it is a secret, hidden whole: `"password": "x"`, and the same
    inside a quoted text, where each quote carries backslashes (`\"password\":\"x\"`, and a
    preview of that `\\\"`). The name's own quote says how many there are; the value ends at the next
    quote that is not escaped once more. Is that the one that closes the text around it, or is
    there none, then this is a cut field or none at all, and one word is the value. ``in_json``:
    only a field JSON goes on behind, so no other credential's name is taken for a part of it.
    Linear: each character is read twice at most. `subn` is the one method `_scan` calls."""

    _NAME = (r'((?<!\\)(?P<quote>\\*")' + _SECRET_NAME + rf'(?P=quote){_BLANK}*:{_BLANK}*(?P=quote))')
    _FIELD = re.compile(_NAME + r"(?!\[redacted\])", re.IGNORECASE)
    _SPLIT = re.compile(_NAME + r".*", re.IGNORECASE | re.DOTALL)
    _QUOTE = re.compile(r'(?<!\\)(\\*)"')
    _CUT = re.compile(r"""[^\s"'\\]*""")
    _GOES_ON = re.compile(_BLANK + r"*(?:[,}\]]|$)")
    pattern = '"<name>": "<value>"'

    def __init__(self, in_json: bool = False):
        self._in_json = in_json

    def subn(self, repl, text: str):
        out, last, count = [], 0, 0
        while field := self._FIELD.search(text, last):
            depth = len(field["quote"])                 # the backslashes and the quote itself
            quote = next((q for q in self._QUOTE.finditer(text, field.end())
                          if len(q[1]) % (2 * depth) != 2 * depth - 1), None)
            if quote and len(quote[1]) % depth == depth - 1:
                end = quote.end() - depth
                if self._in_json and not self._GOES_ON.match(text, quote.end()):
                    end = field.end()
            else:
                end = self._CUT.match(text, field.end()).end()
            out.append(text[last:field.start()])
            if end > field.end():
                out.append(repl(self._SPLIT.fullmatch(text, field.start(), end)))
                count += 1
            else:
                out.append(field.group())
            last = max(end, field.end())
        out.append(text[last:])
        return "".join(out), count


_SECRET_PATTERNS = (
    # (regex, group to keep) - the keep group preserves the surrounding syntax
    # so the reader still sees WHAT was passed, only not its value.
    # A JSON field whose name says it is a secret: a tool argument like {"password": ...}.
    (_JsonField(), r"\1"),
    (re.compile(rf"(Bearer{_BLANK}+)(?!\$)[A-Za-z0-9._~+/=\-]{{8,}}", re.IGNORECASE), r"\1"),
    (re.compile(rf"(Authorization:{_BLANK}*Basic{_BLANK}+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1"),
    (re.compile(rf"((?:X-Api-Key|X-Auth-Token|X-Access-Token|Api-Key|Private-Token){_BLANK}*:{_BLANK}*)"
                + _VALUE, re.IGNORECASE), r"\1"),
    # URL userinfo: the user stays readable, the password goes, the @ and host stay. The
    # value runs to the LAST @ of the segment - a password may contain one.
    (re.compile(r'(//[^/\s:@"\\]+:)(?!\[redacted\])[^/\s"\\]*(?=@)'), r"\1"),
    # --password x / --password=x / --token ... on any command line.
    (re.compile("(" + _BEGIN + r"--?(?:password|passwd|pass|token|api[-_]?key|secret|"
                rf"client[-_]secret|access[-_]token)(?:=|{_BLANK}+))" + _VALUE, re.IGNORECASE), r"\1"),
    # curl/wget style user:password (-u, --user, --proxy-user), attached or quoted.
    (re.compile(rf"({_BEGIN}(?:-u|--user|--proxy-user)(?:=|{_BLANK}*)" r"(?:\\\"|')?[^\s:\"'\\,]+:)"
                r"(?!\[redacted\])(?!\$)[^\s\"'\\]+"), r"\1"),
    # lftp -u user,password
    (re.compile(rf"({_BEGIN}-u{_BLANK}+" r"(?:\\\"|')?[^\s:\"'\\,]+,)(?!\[redacted\])(?!\$)[^\s\"'\\]+"),
     r"\1"),
    (re.compile(rf"((?:\b|(?<=\\[nrt]))sshpass{_BLANK}+-p{_BLANK}*)" + _VALUE), r"\1"),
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

    _COMMANDS = r"(?:mysql|mysqldump|mysqladmin|mariadb)\b"
    _FLAG = re.compile(_GAP + r"-p(?!\[redacted\])(?!\$)(?=[^\s-])[^\s\"'\\]+")
    _BREAK = re.compile(r'[\n"]')
    # The match a replacement reads: group 1 runs from the command to the flag's "-p" and, where
    # the flag takes one, the quote that opens the value.
    _SPLIT = re.compile(rf"""(.*{_GAP}-p(?:\\"|')?).*""", re.DOTALL)
    pattern = "mysql-family command, then -p<value>"

    def __init__(self, flag: str | None = None, begin: str = r"\b"):
        self._COMMAND = re.compile(begin + self._COMMANDS)
        if flag is not None:
            self._FLAG = re.compile(flag)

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


# THE SAME ROWS FOR A TEXT A PERSON DECIDES ON (`redact(..., to_decide=True)`). `_VALUE` takes
# a quoted value whole, but the text alone does not say that a quote opens a value: it can be
# the end of a string, and then the "value" is a command between two strings. In a real value a
# substitution runs, and a quoted value handed on to another shell is read again there. So one
# word is hidden, and it ends at whatever a shell reads on at: a quote, a blank, an operator, a
# backtick, a backslash, an expansion ("$$" is only a number). The word is taken whole and
# never given back, as the name in _SECRET_NAME.
# NAMED BOUNDARY: one plain word after such a name is hidden, whatever the text uses it for.
def _word_chars(also: str = "") -> str:
    return rf"""(?:[^\s"'\\&;|<>(){{`${also}]|\$\$)+"""


_WORD = rf"(?!\[redacted\])(?=(?P<word>{_word_chars()}))(?P=word)"
_QUOTE = r"""(?:\\"|')?"""
# The value of such a name is the program that asks for the credential, not the credential.
_NO_PROGRAM = r"(?![A-Za-z0-9_]*(?:askpass|command|cmd)(?![A-Za-z0-9_]))"
# `token=make(` in code: what is called, not a value.
_NO_CALL = r"""(?!=*[^\s"'\\&;|<>(){`$=]*\()"""
# Whole quoted text without a substitution. Never past a bare quote: in the preview that is the end
# of an argument, and the next one would be hidden with it. A quote of the text's own is `\"`.
_DOUBLE_QUOTED = r'\\"(?:[^"\\`$]|\$(?![({]))*\\"'
_QUOTED = _DOUBLE_QUOTED + r"""|'(?:[^"'\\`$]|\\["\\]|\$(?![({]))*'"""
_OPTION = r"--?(?:password|passwd|pass|token|api[-_]?key|secret|client[-_]secret|access[-_]token)"
# What a word begins behind, where the preview writes it as two characters: a line break, also
# one that continues the line (`\\\n`), and a tab. Not the letter behind a backslash of the
# command's own (`\\n`): that one is inside a word.
_LINE = r"(?:(?<=(?<!\\)\\n)|(?<=(?<!\\)\\\\\\n)|(?<=(?<!\\)\\t))"
# These run the first word after their own options, and an option of theirs can take any text: in
# `sudo -p --token make` the program is `make`. So it is behind a redirection, whose target can be
# any word, and behind a variable that stands for a program. The word that may start stays readable.
_LAUNCHED = (rf"(?:(?<![\w-])|{_LINE})(?:sudo|doas|env|exec|xargs|nice|ionice|nohup|setsid|timeout|"
             r"sshpass|ssh|watch|strace|time|command|su|runuser|chroot)"
             rf"""(?:{_GAP}+-[ughpCDRTtUra]{_GAP}+(?!-)(?:{_QUOTED}|[^\s"'\\])+(?={_GAP})"""
             rf"""|{_GAP}+(?!{_OPTION}=)-[^\s"\\]+)+"""
             rf"""(?:{_GAP}+(?:Bearer|[\w-]+:))?{_GAP}+[^\s"]+"""
             rf"""|(?:[<>][|-]?{_GAP}*(?:Bearer|[\w-]+:|{_OPTION})|\$Bearer){_GAP}+[^\s"]+""")
# A word's begin, or the quote that opens it; not the quote that ends one (`X=''Api-Key: make`).
_BEGINS = rf"""(?:^|\s|{_LINE}(?:\\"|["'])?|-H|(?<![^\s\[({{,:=])(?:\\"|["']))"""
_HEADER = "(?:X-Api-Key|X-Auth-Token|X-Access-Token|Api-Key|Private-Token)"

_PATTERNS_TO_DECIDE = (
    (re.compile(r'("' + _NO_PROGRAM + _SECRET_NAME + r'"\s*:\s*")' + _WORD, re.IGNORECASE), r"\1"),
    # The same inside a quoted text, without a blank: then name and value are one word of the
    # command, and no word of it runs. With a blank only where the quotes are certain
    # (`_client_passwords`).
    (re.compile(rf"""((?<!\\)(?P<quote>\\+"){_NO_PROGRAM}{_SECRET_NAME}(?P=quote):(?P=quote)){_WORD}""",
                re.IGNORECASE), r"\1"),
    (re.compile(rf"{_LAUNCHED}|((?:(?<![\w=)`])|{_LINE})Bearer{_GAP}+)(?!\$)[A-Za-z0-9._~+/=\-]{{8,}}",
                re.IGNORECASE), r"\1"),
    (re.compile(rf"{_LAUNCHED}|(Authorization:{_GAP}*Basic{_GAP}+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1"),
    (re.compile(rf"{_LAUNCHED}|((?:{_BEGINS}{_HEADER}{_GAP}*:{_GAP}*|={_HEADER}:){_QUOTE}){_WORD}",
                re.IGNORECASE), r"\1"),
    # To the last @ of the segment, or to the character before it that ends a word.
    (re.compile(r'(//[^/\s:@"\\]+:)(?!\[redacted\])'
                rf"(?:{_word_chars('/')}(?=@)|(?=(?P<word>{_word_chars('/')}))(?P=word)"
                r"""(?=['&;|<>(){`$][^/\s"\\]*@))"""), r"\1"),
    # With a blank the value is a word of its own, so the option has to begin one: glued to the
    # quote that ends another word (`X=''--token make`) it does not, and `make` is what runs.
    (re.compile(rf"""{_LAUNCHED}|((?:(?:^|[\s"']|{_LINE}){_OPTION}="""
                rf"""|(?:^|\s|{_LINE}|(?<![^\s\[({{,:])"){_OPTION}{_GAP}+)"""
                rf"{_QUOTE}){_WORD}", re.IGNORECASE), r"\1"),
    # An address (`-u https://...`) is no user:password.
    (re.compile(rf"((?:^|[\s\"']|{_LINE})(?:-u|--user|--proxy-user)(?:=|{_GAP}*){_QUOTE}[^\s:\"'\\,]+:)"
                rf"(?!//){_WORD}"), r"\1"),
    (re.compile(rf"((?:^|[\s\"']|{_LINE})-u{_GAP}+{_QUOTE}[^\s:\"'\\,]+,){_WORD}"), r"\1"),
    (re.compile(rf"((?:\b|{_LINE})sshpass{_GAP}+-p{_GAP}*{_QUOTE}){_WORD}"), r"\1"),
    (_GluedMysqlPassword(rf"{_GAP}-p{_QUOTE}(?!-){_WORD}", rf"(?:\b|{_LINE})"), r"\1"),
    *_SECRET_PATTERNS[-3:-1],           # known token shapes: no character of theirs runs
    (re.compile(rf"((?:^|[^A-Za-z0-9_]){_NO_PROGRAM}{_SECRET_NAME}={_NO_CALL}{_QUOTE}){_WORD}",
                re.IGNORECASE), r"\1"),
)

# A quoted value of several words is hidden whole only where it is certain to be one: the text
# begins with a client that hands its credential to no shell, from there to the value nothing but
# plain words and whole quotes was read, and the option before the value is one: a word after an
# option can be that option's value, and some clients run it (`_RUNS_A_WORD`). Never one with a
# substitution. cmd.exe, which runs the commands on Windows, knows no single quotes.
# The other systems read a quote behind a backslash, a tab and a line break inside quotes as text.
_CERTAIN = _DOUBLE_QUOTED if os.name == "nt" else (
    r"""\\"(?:[^"\\`$]|\\\\\\"|\\[nrt]|\$(?![({]))*\\"|'(?:[^"'\\`$]|\\["\\nrt]|\$(?![({]))*'""")
# A blank is a space or a tab (`\t` in the preview; a backslash of the command's own is two there):
# a shell joins what a no-break space separates, and at a line break the walk ends.
# NAMED BOUNDARIES: a value with a backslash of its own in double quotes, and a body that comes to the
# client from a pipe or a here-document, stay readable to who decides; the records hide them.
# Only in the argument called `command`. A tool may put its arguments together for one shell, and
# text in front of another one (`command` before `args`) would pair its quotes differently. What
# follows `command` changes nothing in it: a shell reads from the left, and a quote left open at
# its end hides nothing here. NAMED BOUNDARY: a tool that puts another argument before `command`.
_CLIENT = re.compile(r'(?<="command": )" *(curl|wget|lftp|mysql|mysqldump|mysqladmin|mariadb|twine|'
                     r"sshpass(?= +-p))(?= |\\t)")
_CERTAIN_PIECE = re.compile(_CERTAIN)
_CLIENT_WORD = re.compile(rf"""(?P<quoted>{_CERTAIN})| |\\t|[^ "'\\`$&;|<>()^]+""")
# What stands before a quoted argument, and the start of it that is no part of the credential.
_USER = r" (?:-u|--user|--proxy-user)(?:=| *)"
_BEFORE_CREDENTIAL = {"": ((re.compile(rf" {_OPTION}(?:=| +)$", re.IGNORECASE), ""),)}
_BEFORE_CREDENTIAL["curl"] = (
    (re.compile(_USER + r"[^\s:\"'\\,]+:$", re.IGNORECASE), ""),
    (re.compile(_USER + "$", re.IGNORECASE), r"[^:/]+:(?!//)"),
    (re.compile(r" (?:-H|--header)(?:=| *)$"), _HEADER + r"\s*:\s*"))
_BEFORE_CREDENTIAL["wget"] = _BEFORE_CREDENTIAL["curl"][2:]
_BEFORE_CREDENTIAL["lftp"] = ((re.compile(r" -u *[^\s:\"'\\,]+,$"), ""),
                              (re.compile(r" -u *$"), "[^:,]+,"))
_BEFORE_CREDENTIAL.update(dict.fromkeys(("mysql", "mysqldump", "mysqladmin", "mariadb"),
                                        ((re.compile(r" -p$"), ""),)))
_SSHPASS_OWN = re.compile(rf" +-p *(?P<quoted>{_CERTAIN})")
# These have options that run the next word, whatever it looks like (`mysql -e`, `lftp -c`,
# `wget --use-askpass`). So the word before a credential's option must not be able to take it: it
# is no option, brings its value with it, or is one of the few that take none. Any other option
# leaves it open, and one word is hidden.
_RUNS_A_WORD = frozenset({"mysql", "mariadb", "lftp", "wget"})
_TAKES_NO_WORD = re.compile(r"(?!-)|--.*=|-[euhPDS].|-[ABCEHNXnqrstvw]+$", re.DOTALL)
# What the shell makes another word of before the client gets it: braces and patterns, which can
# also leave several words or none, a tilde and history outside quotes, a variable also in double
# quotes (`%NAME%` in cmd.exe). Unquoted variables, substitutions, escapes and `$'...'` end the walk.
_EXPANDS = re.compile(r"[{*?\[~!%$]")
_EXPANDS_IN_QUOTES = re.compile(r"[$%]" if os.name == "nt" else r"\$")
# These take a request's body and run nothing that is in it.
_SENDS_JSON = frozenset({"curl", "wget"})
_IN_A_BODY = ((_JsonField(in_json=True), r"\1"),)
_LONGEST_OPTION = 100          # characters read back from a quote: a short option and a user name


def _client_passwords(text: str) -> Tuple[str, int]:
    out, last, count = [], 0, 0
    for client in _CLIENT.finditer(text):
        name, pos = client.group(1), client.end()
        if name == "sshpass":
            # Only its own password. What it starts is another program, with its own arguments.
            own = _SSHPASS_OWN.match(text, pos)
            pieces = [(own, "")] if own else []
        else:
            pieces = _client_arguments(text, name, pos)
        for piece, visible in pieces:
            quote = 1 if piece["quoted"][0] == "'" else 2
            start, end = piece.start("quoted") + quote, piece.end("quoted") - quote
            if visible is None:
                shown, fields = _scan(text[start:end], patterns=_IN_A_BODY)
                if fields:
                    out += [text[last:start], shown]
                    last = end
                    count += fields
                continue
            kept = re.match(visible, text[start:end], re.IGNORECASE)
            if kept and start + kept.end() < end:
                out += [text[last:start + kept.end()], REDACTED]
                last = end
                count += 1
    return "".join(out) + text[last:], count


def _word_as_given(raw: str) -> str:
    """A word of the command as the client gets it, without its quotes; "-", an option nobody
    knows, when the shell makes something else of it."""
    outside = _CERTAIN_PIECE.sub("", raw)
    if _EXPANDS.search(outside) or any(piece[0] != "'" and _EXPANDS_IN_QUOTES.search(piece)
                                       for piece in _CERTAIN_PIECE.findall(raw)):
        return "-"
    return re.sub(r"""\\"|'""", "", raw)


def _client_arguments(text: str, name: str, pos: int) -> Iterator:
    """Each quoted argument of the client ``name`` that holds a credential, with the pattern of
    the start that stays readable; None for one that may hold JSON with such a field."""
    begin = word = pos                          # where the walk and the present word begin
    words = deque(maxlen=3)                     # the ones before it, each with its end
    known = _BEFORE_CREDENTIAL[""] + _BEFORE_CREDENTIAL.get(name, ())
    while piece := _CLIENT_WORD.match(text, pos):
        if piece["quoted"]:
            before = max(begin, pos - _LONGEST_OPTION)
            for option, visible in known:
                if found := option.search(text[before:pos]):
                    at = before + found.start()
                    previous = next((w for end, w in reversed(words) if end <= at), "")
                    if name not in _RUNS_A_WORD or _TAKES_NO_WORD.match(previous):
                        yield piece, visible
                    break
            else:
                if name in _SENDS_JSON:
                    yield piece, None
        elif piece.group() in (" ", r"\t"):
            if word < pos:
                words.append((pos, _word_as_given(text[word:pos])))
            word = piece.end()
        pos = piece.end()


# In the query of a URL a parenthesis belongs to the value: a shell makes no call of it, and code
# has no `https://host/?name=make(1)`. One that was not opened in the value ends it.
_URL = re.compile(r"""(?<=[A-Za-z]:)//[^\s"'\\;|<>{`$]+""")
_QUERY_VALUE = re.compile(rf"([?&]{_SECRET_NAME}=)(?!\[redacted\])(?:\([^&()]*\)|[^&)])+",
                          re.IGNORECASE)


def _url_query_passwords(text: str) -> Tuple[str, int]:
    count = 0

    def hide(url):
        nonlocal count
        shown, n = _QUERY_VALUE.subn(r"\1" + REDACTED, url.group())
        count += n
        return shown

    return _URL.sub(hide, text), count


REDACTED = "[redacted]"
# What a shell runs also inside a value.
_SUBSTITUTION = re.compile(r"`|\$[({]")


def _hidden(value: Any) -> str:
    """A credential inside a text as it is shown to who decides: hidden up to a substitution."""
    runs = _SUBSTITUTION.search(value) if isinstance(value, str) else None
    return value[runs.start():] if runs and not runs.start() else REDACTED + (
        value[runs.start():] if runs else "")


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
_SECRET_KEY_TO_DECIDE = re.compile(r"^" + _NO_PROGRAM + _SECRET_NAME + r"$", re.IGNORECASE)


class _For(NamedTuple):
    """Whom a masked copy is for. ``decides``: the gate, whose dialog and responder must be able to
    read what runs; everybody else keeps a record. ``in_text``: the receiver gets the value as
    text."""
    decides: bool = False
    in_text: bool = False

    def is_secret(self, name: Any) -> bool:
        return bool((_SECRET_KEY_TO_DECIDE if self.decides else _SECRET_KEY).match(str(name)))

    def hidden(self, value: Any) -> str:
        return _hidden(value) if self.decides and self.in_text else REDACTED


def secret_names(tool: Any) -> Dict[str, str]:
    """The names under which a call of ``tool`` may carry a credential, each with the declared
    argument it stands for: the arguments in ``secret_args``, and every synonym the tool accepts
    for one of them (``input_aliases``), which the schema repair renames only once the call is
    under way."""
    out = {name: name for name in getattr(tool, "secret_args", ()) or ()}
    aliases = getattr(tool, "input_aliases", None)
    for name in list(out) if isinstance(aliases, dict) else ():
        synonyms = aliases.get(name)
        if isinstance(synonyms, (list, tuple)):       # what the repair reads, nothing else
            for alias in synonyms:
                out.setdefault(alias, name)
    return out


def mask_secret_args(args: Any, declared: Iterable[str] = (), *,
                     tools: Any = None, to_decide: bool = False) -> Any:
    """A copy of a tool's arguments with every credential replaced by [redacted]: the
    arguments the tool DECLARES as secret (``declared``, from `secret_names`) and any key whose
    name says it is one (password, token, api_key, FTP_PASS, ...). For everything that records
    or shows a call - the tool-use log, the timeline, the event stream, the confirmation dialog.
    Everything else the tool receives is shown as it is.

    Lists are masked item by item, and what stands under ``parameters`` or ``args`` is read as an
    object, as its JSON text or as a list of (name, value) pairs. Whose secrets hide there
    depends on where it stands:

    - THE CALLS A WRAPPER CARRIES are the items of the arguments' own ``tool_uses`` list (what
      ``multi_tool_use.parallel`` runs). Each is masked by the secrets of the tool it names in
      ``tools`` (the registry, name -> tool) on top of the name rule, and what cannot be masked
      name by name is hidden whole. The name is read by ``tool_dispatch.read_wrapped_call``, the
      reading the wrapper runs the call by, so every spelling it accepts is covered.
    - The arguments themselves are never a call: a tool may have parameters called ``name`` and
      ``args``, and only the name rule applies to them.
    - Any other object that names a tool beside its ``args`` (a step of a workflow being built)
      is masked by that tool's secrets name by name, and never hidden whole.

    NAMED BOUNDARIES: in such an object a value under the very name of a secret of the tool it
    names is hidden whether or not the receiver treats it as a call, and a tool with a parameter
    of its own called ``tool_uses`` is read as a wrapper.

    Arguments given as a list of (name, value) pairs are masked as the dict the tool gets
    (``tool_dispatch.arguments_as_dict``). Under ``args`` the pairs stay pairs and only the
    values are masked: `args` is an ordinary parameter name too, and a command line shown as
    an object would not be what runs. Pairs INSIDE an argument value (``{"rows": [["passed",
    12]]}``) are data and stay as they are: nothing reads them as names, and the name rule
    would hide ordinary two-column tables from the person who approves them.

    ``to_decide``: the copy is for who allows the call (the gate alone sets it), so nothing that
    runs may be hidden with a credential. In a TEXT (JSON under ``args``) a shell may be the
    reader: there a substitution in a value and what follows it are shown, and an argument that
    names a program (``GIT_ASKPASS``) is shown. Any other argument named like a credential is
    hidden whole, the name being the tool's own. Without it (the events, the tool-use log, the
    timeline) every such value is hidden whole.

    Anything that is neither a dict nor a list (a tuple counts as one) comes back unchanged."""
    if isinstance(args, (list, tuple)) and args:
        read = _pairs_as_dict(args)
        args = args if read is None else read
    declared, reader = frozenset(declared or ()), _For(to_decide)
    uses = args.get("tool_uses") if isinstance(args, dict) else None
    if not isinstance(uses, (list, tuple)) or "tool_uses" in declared:
        return _masked(args, declared, tools, reader, named=frozenset())
    out = _masked({**args, "tool_uses": None}, declared, tools, reader, named=frozenset())
    out["tool_uses"] = [_masked(item, frozenset(), tools, reader, is_call=True) for item in uses]
    return out


def _masked(value: Any, declared: frozenset, tools: Any, reader: _For, *,
            named: frozenset | None = None, is_call: bool = False) -> Any:
    """``named``: the secrets of the tool whose arguments stand under ``args``; read from the
    object itself when not given. ``is_call``: a wrapper runs ``value`` as a call."""
    if isinstance(value, (list, tuple)):
        return [_masked(item, frozenset(), tools, reader) for item in value]
    if not isinstance(value, dict):
        return value
    from vaf.core.tool_dispatch import WRAPPED_CALL_ARGS_KEYS
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if item not in (None, "") and (key in declared or reader.is_secret(key)):
            out[key] = reader.hidden(item)
        elif key in WRAPPED_CALL_ARGS_KEYS:
            if named is None:
                named = _named_secrets(value, tools)
            out[key] = _masked_call_args(item, named, tools, reader, is_call)
        elif isinstance(item, _Earlier):
            if named is None:
                named = _named_secrets(value, tools)
            out[key] = [_masked(entry, declared, tools, reader, named=named) for entry in item]
        elif isinstance(item, (dict, list, tuple)):
            out[key] = _masked(item, frozenset(), tools, reader)
        else:
            out[key] = item
    return out


def _named_secrets(value: dict, tools: Any) -> frozenset:
    """The secrets of the tool an object names, by the reading the wrapper runs a call by. Empty
    for a name that is missing or names no known tool: the name rule still applies."""
    try:
        from vaf.core.tool_dispatch import read_wrapped_call
        _raw, name, _arguments = read_wrapped_call(value)
        return frozenset(secret_names((tools or {}).get(name)) if name else ())
    except Exception:
        return frozenset()


def _masked_call_args(item: Any, declared: frozenset, tools: Any, reader: _For,
                      is_call: bool) -> Any:
    """What stands under ``args`` or ``parameters``, masked by the name rule and ``declared``.

    JSON text is masked as the object, or the list of pairs, it decodes to; text inside text is
    decoded too, because the wrapper decodes once and the funnel once more. A text without a
    credential comes back as it was written.

    Text that makes no object, or nests too deep to be read, is shown as text without the values
    of credential-like names (`_redact_fields`): the tool receives it, so the person has to see
    it. NAMED BOUNDARY: in such a text an object or list under a credential-like name is shown,
    and in text that is no JSON at all, what follows the first word of a value. The text patterns
    are left to the dialog, which applies them to every argument alike.

    Only the arguments of a call a wrapper runs (``is_call``) get the text patterns here as well,
    and are replaced whole when its tool declares a secret: the patterns know names like
    `password` and not the declared `login`."""
    if isinstance(item, str):
        from vaf.core.nesting import nesting_depth
        from vaf.core.tool_dispatch import MAX_ARGUMENT_DEPTH
        repeated = []

        def _object(pairs):
            made = dict(pairs)
            earlier = [{name: value} for name, value in pairs if made[name] is not value]
            if earlier:
                repeated.append(True)
                if not is_call:
                    # A wrapper runs the last value of a name; any other receiver gets the
                    # text with all of them.
                    label = "(repeated)"
                    while label in made:
                        label += "+"
                    made[label] = _Earlier(earlier)
            return made

        value = item
        try:
            while isinstance(value, str):
                value = json.loads(value.strip(), object_pairs_hook=_object)
            read = value if isinstance(value, dict) else _pairs_as_dict(value)
            # The masking stays inside this try: each text is held to the depth limit on its
            # own, but a text in a text in a text adds up to more than the interpreter's stack.
            if read is not None and nesting_depth(read, MAX_ARGUMENT_DEPTH) <= MAX_ARGUMENT_DEPTH:
                shown = _masked_object(value, read, declared, tools,
                                       reader._replace(in_text=not is_call), is_call)
                return item if shown == value and not (is_call and repeated) else shown
        except Exception:                                         # noqa: BLE001
            pass
        if is_call and declared:
            return REDACTED
        shown = _redact_fields(item, reader._replace(in_text=True))
        return redact(shown, to_decide=reader.decides)[0] if is_call else shown
    read = item if isinstance(item, dict) else _pairs_as_dict(item)
    if read is not None:
        return _masked_object(item, read, declared, tools, reader, is_call)
    return REDACTED if is_call and declared else _masked(item, frozenset(), tools, reader)


class _Earlier(list):
    """The values a JSON text gave a name before its last one, each as ``{name: value}``."""


_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.DOTALL)
_COLON = re.compile(r"\s*:\s*")
_NUMBER_OR_BOOL = re.compile(r"-?[0-9][0-9.eE+-]*|true|false")
# In text that is no JSON nobody can say where a quoted value ends, so one word is taken.
_FIELD_WORD = re.compile(r'("' + _SECRET_NAME + r'\\*"\s*:\s*\\*")(?!\[redacted\])(?!\$)'
                         r"""[^\s"'\\&;]+""", re.IGNORECASE)
_FIELD_WORD_TO_DECIDE = re.compile(
    r'("' + _NO_PROGRAM + _SECRET_NAME + r'\\*"\s*:\s*\\*")' + _WORD, re.IGNORECASE)


def _redact_fields(text: str, reader: _For = _For(in_text=True)) -> str:
    """``text`` with the values of credential-like names hidden and nothing else changed.

    JSON is read string by string, exactly and without recursion into its nesting: the string or
    number that belongs to such a name is hidden (for who decides, up to a substitution), and a
    string that holds JSON itself is read the same way and written back only when something in it
    was hidden. JSON too deep for the decoder counts as JSON. In any other text only the one
    word after ``"name": "`` is hidden, because what follows it is a command or a sentence as
    likely as the rest of a value.

    Linear in the text for each layer of text inside text, and a layer costs its backslashes
    twice over, so there are few."""
    try:
        json.loads(text.strip(), strict=False, parse_int=str)
    except RecursionError:
        pass
    except ValueError:
        fields = _FIELD_WORD_TO_DECIDE if reader.decides else _FIELD_WORD
        return fields.sub(r"\1" + REDACTED, text)
    out, last, pos = [], 0, 0
    while True:
        found = _JSON_STRING.match(text, start) if (start := text.find('"', pos)) >= 0 else None
        if found is None:
            break
        pos = found.end()
        colon = _COLON.match(text, pos)
        if colon:
            pos = colon.end()
            if not reader.is_secret(_decoded(found.group())):
                continue
            found = _JSON_STRING.match(text, pos) or _NUMBER_OR_BOOL.match(text, pos)
            if found is None or found.group() == '""':
                continue
            pos = found.end()
            shown = REDACTED
            if found.group()[0] == '"':
                value = _decoded(found.group())
                hidden = reader.hidden(value)
                if hidden == value:
                    continue
                shown = json.dumps(hidden, ensure_ascii=found.group().isascii())
        else:
            inner = _decoded(found.group())
            if not inner.lstrip().startswith(("{", "[", '"')):
                continue
            masked = _redact_fields(inner, reader)
            if masked == inner:
                continue
            shown = json.dumps(masked, ensure_ascii=found.group().isascii())
        out += [text[last:found.start()], shown]
        last = found.end()
    return "".join(out) + text[last:] if out else text


def _decoded(string: str) -> str:
    """A JSON string literal as the text it stands for."""
    if "\\" not in string:
        return string[1:-1]
    try:
        return json.loads(string, strict=False)
    except ValueError:                      # only in text too deep to be checked as a whole
        return string[1:-1]


def _pairs_as_dict(value: Any) -> dict | None:
    """The dict a list of (name, value) pairs makes, or None. A list that holds a one-shot
    iterator is left alone: reading it here would take the values away from the tool."""
    from vaf.core.tool_dispatch import arguments_as_dict
    if not isinstance(value, (list, tuple)) or any(isinstance(e, Iterator) for e in value):
        return None
    return arguments_as_dict(value)


def _masked_object(value: Any, read: dict, declared: frozenset, tools: Any, reader: _For,
                   is_call: bool) -> Any:
    if isinstance(value, dict):
        return _masked(value, declared, tools, reader)
    return _masked_pairs(value, read, declared, tools, reader, is_call)


def _masked_pairs(pairs: Any, read: dict, declared: frozenset, tools: Any, reader: _For,
                  is_call: bool) -> list:
    """``pairs`` with every value masked that the dict they make (``read``) would mask, and
    nothing else changed: a pair a later one replaces is still shown, masked by its own name.

    ``dict()`` also reads an object with two keys as a pair, the first key as the name and the
    SECOND KEY as the value. So in a call a wrapper runs, an object is masked by its own keys,
    and under a secret's name the second key is hidden as well, never what it holds. Any other
    receiver gets the objects themselves, and their keys are shown."""
    # A pair may itself carry the arguments of a tool; whose, the pair with its name says.
    named = _named_secrets(read, tools)
    out = []
    for element in pairs:
        key, item = element
        shown = _masked({key: item}, declared, tools, reader, named=named)[key]
        if isinstance(element, (list, tuple)):
            out.append([key, shown])
        elif isinstance(element, dict):
            own = _masked(element, declared, tools, reader)
            out.append({key: own[key], REDACTED: own[item]} if is_call and shown is REDACTED
                       else own)
        else:
            out.append(REDACTED if shown is REDACTED else element)
    return out


def _scan(text: str, found: Optional[List[str]] = None,
          patterns: tuple = _SECRET_PATTERNS) -> Tuple[str, int]:
    """The one pass over a pattern table: `text` with every value replaced, and how many.
    With `found`, each replaced value is appended to it as the pattern saw it (the pass works
    on the text the earlier rows already replaced, so a value may contain a placeholder)."""
    count = 0
    for pattern, keep in patterns:
        def _replace(m, k=keep):
            nonlocal count
            if m.group(1) is None:                  # what a launcher starts (`_LAUNCHED`)
                return m.group(0)
            count += 1
            kept = m.expand(k)
            if found is not None:
                found.append(m.group(0)[len(kept):])
            return kept + REDACTED
        text, _n = pattern.subn(_replace, text)
    return text, count


def redact(text: str, *, to_decide: bool = False) -> Tuple[str, int]:
    """Replace credential material with a placeholder. Returns (text, count).

    ``to_decide``: a person decides by this text whether something runs, so nothing that runs may
    be hidden with a credential; see `_WORD`. Without it (a log, a crash report, what a model is
    shown) a quoted value is hidden whole, whatever it holds."""
    if not text:
        return text, 0
    if not to_decide:
        return _scan(text)
    text, quoted = _client_passwords(text)
    text, queries = _url_query_passwords(text)
    text, words = _scan(text, patterns=_PATTERNS_TO_DECIDE)
    return text, quoted + queries + words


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

    The gate hands over arguments that `mask_secret_args` has been through; here only the text
    patterns are applied. Returns {"text", "truncated", "neutralized", "redacted"}. Never raises: a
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
    text, n_secret = redact(text, to_decide=True)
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
