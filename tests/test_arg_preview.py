# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Credential redaction in the approval preview, form by form.

The dialog is the control on the one lane that runs unsandboxed, so a secret it shows is a
secret handed to whoever looks at the screen, the event stream or events.jsonl. Measured
before this table existed, against the JSON form the preview is built from:

- `curl -u alice:secret`, `--user`, `lftp -u alice,secret`, `sshpass -p`, `mysql -psecret`,
  `Authorization: Basic`, `X-Api-Key`, `export FTP_PASS=...` were shown in full;
- `--password="s3cr3t"` showed the password AND reported it redacted - the value pattern
  stopped at the JSON escape and replaced only the backslash;
- `https://alice:p@ss@host` leaked the part of the password after its own `@`;
- `--password=secret` counted two secrets for one.

Every row runs through `build_preview`, the function the gate calls, so the table measures
what the dialog receives rather than what a regex does in isolation.
"""
import json
import os
import random
import re
import shlex

import pytest

from vaf.core.arg_preview import (REDACTED, SECRET_ASSIGNMENT, build_preview, mask_secret_args,
                                  redact, secret_values)

SECRET = "s3cr3tVALUE9"


def _preview(command):
    return build_preview("host_bash", {"command": command})


@pytest.mark.parametrize("command", [
    f"curl -u alice:{SECRET} ftp://h/",
    f"curl --user alice:{SECRET} ftp://h/",
    f"curl --user=alice:{SECRET} ftp://h/",
    f"curl -u 'alice:{SECRET}' ftp://h/",
    f'curl -u "alice:{SECRET}" ftp://h/',
    f"lftp -u alice,{SECRET} h",
    f"sshpass -p {SECRET} ssh h",
    f"mysql -u root -p{SECRET} db",
    f"wget --password {SECRET} http://h",
    f"wget --password={SECRET} http://h",
    f'mysql --password="{SECRET}" db',
    f"mysql --password='{SECRET}' db",
    f"curl -H 'Authorization: Basic YWxpY2U6{SECRET}' http://h",
    f"curl -H 'Authorization: Bearer abc{SECRET}' http://h",
    f"curl -H 'X-Api-Key: {SECRET}' http://h",
    f"export FTP_PASS={SECRET}",
    f"DB_PASSWORD={SECRET} ./run",
    f"curl 'http://h/x?api_key={SECRET}&q=1'",
    f"curl ftp://alice:{SECRET}@h/",
    f"curl ftp://alice:p@{SECRET}@h/",
])
def test_the_secret_never_reaches_the_dialog(command):
    pv = _preview(command)
    assert SECRET not in pv["text"], pv["text"]
    assert pv["redacted"] >= 1
    assert "[redacted]" in pv["text"]


@pytest.mark.parametrize("command", [
    f"cd /srv\nmysql -u root -p{SECRET} db",
    f"cd /srv\nsshpass -p {SECRET} ssh h",
    f"tool \\\n--password {SECRET}",
    f"mysql -u root -p'{SECRET}' db",
])
def test_the_dialog_reads_every_line_of_a_command(command):
    """A line break in the preview is the two characters `\\n`, and a word begins behind them.
    MUTATION: `_LINE` matches nothing - red."""
    pv = _preview(command)
    assert SECRET not in pv["text"] and pv["redacted"] == 1, pv["text"]


@pytest.mark.parametrize("command", [
    f"wget --password={SECRET} http://h",
    f'mysql --password="{SECRET}" db',
    f"curl -u alice:{SECRET} ftp://h/",
])
def test_one_secret_counts_once(command):
    assert _preview(command)["redacted"] == 1


def test_a_json_argument_named_like_a_secret_is_hidden():
    pv = build_preview("setup_mail", {"account": "alice@example.org", "password": SECRET})
    assert SECRET not in pv["text"]
    assert "alice@example.org" in pv["text"], "the reader must still see what was passed"


def test_the_reader_still_sees_what_was_passed():
    text = _preview(f"curl -u alice:{SECRET} ftp://h/")["text"]
    assert "curl -u alice:" in text and "ftp://h/" in text
    text = _preview(f"curl ftp://alice:{SECRET}@h/")["text"]
    assert "ftp://alice:" in text and "@h/" in text, "the user and host must stay readable"


@pytest.mark.parametrize("command", [
    "systemctl restart nginx",
    "ls -u /tmp",
    "git log --oneline -5",
    "curl -u $FTP_USER:$FTP_PASS ftp://h/",
    "echo the password is in the vault",
    "curl -H 'Authorization: Bearer $TOKEN' http://h",
])
def test_ordinary_commands_and_variable_references_stay_readable(command):
    pv = _preview(command)
    assert pv["redacted"] == 0, pv["text"]


@pytest.mark.parametrize("line,expected", [
    ("/ws?token=abc.def", "/ws?token=***"),
    ("/x?api_key=SECRET&q=hi", "/x?api_key=***&q=hi"),
    ("/x?q=hello&page=2", "/x?q=hello&page=2"),
])
def test_the_access_log_uses_the_same_assignment_rule(line, expected):
    from vaf.core.log_helper import _SECRET_QS_RE

    assert _SECRET_QS_RE is SECRET_ASSIGNMENT
    assert SECRET_ASSIGNMENT.sub(r"\1***", line) == expected


# ── a credential in the JSON body of a request, and behind a tab ─────────────────

@pytest.mark.parametrize("command", [
    """curl -d '{"password":"%s"}' http://h""",
    r"""curl -d "{\"password\":\"%s\"}" http://h""",
    """curl --data-raw '{"api_key": "%s"}' http://h""",
    r"""curl -s -d "{\"api_key\": \"%s\", \"n\": 1}" http://h""",
    """curl -d '{\n\t"password":\t"%s"\n}' http://h""",
    r"""http POST http://h "{\"password\":\"%s\"}" """,
    "sshpass\t-p\t%s ssh h",
    "mysql -u a\t-p%s db",
    "wget\t--password\t%s http://h",
    "curl\t-u\talice:%s http://h",
    "lftp\t-u\talice,%s h",
    'curl -H\t"X-Api-Key:\t%s" http://h',
    'curl -H "Authorization:\tBearer\t%s" http://h',
    """curl\t-d\t'{"password": "%s"}'\thttp://h""",
    """curl -d '{\r\n"password": "%s"}' http://h""",
    "cd /srv\tsshpass\t-p\t%s ssh h"])
def test_a_body_and_a_tab_hide_no_less(command):
    """For who decides, for a record of the call and in the text itself. What stands around the
    value stays readable. MUTATIONS: a row without its tab, `_JsonField` without the backslashes of
    its quote, the walk without the JSON of a body - red each."""
    if os.name == "nt" and ("'{" in command or r"\": " in command):
        pytest.skip("cmd.exe knows no such quotes: one word is hidden there")
    given = command % SECRET
    for text, count in ((_preview(given)["text"], _preview(given)["redacted"]),
                        redact(json.dumps({"command": given})), redact(given)):
        assert SECRET not in text and count == 1, text
    assert json.loads(_preview(given)["text"]) == {"command": command % REDACTED}
    assert redact(given)[0] == command % REDACTED


@pytest.mark.parametrize("text", [
    """curl -d '{"name": "alice", "n": 1}' http://h""", r"""curl -d "{\"name\": \"alice\"}" http://h""",
    """curl -d '{"password": ""}' http://h""", """curl -d '{"password": null}' http://h""",
    "sshpass\t-e\tssh h", "mysql\t-u\ta\t-p\tdb", "ls\t-u\t/tmp", r'{"a": "b\"token\" c"}'])
def test_a_body_without_a_credential_is_unchanged(text):
    for given in (text, json.dumps({"command": text})):
        assert redact(given) == (given, 0) == redact(given, to_decide=True)


def test_a_field_without_an_end_hides_one_word_and_shows_the_rest():
    """A text that was cut, and a quote inside another command's own. MUTATION: hide to the end of
    the text - red."""
    for text, shown in (('{"token": "%s' % SECRET, '{"token": "' + REDACTED),
                        ("""echo '"token": "' ; make x""",) * 2,
                        (r"""echo "\"token\": \"" ; make x""",) * 2,
                        (r"""echo "\"token\": \"%s" ; make x""" % SECRET,
                         r"""echo "\"token\": \"%s" ; make x""" % REDACTED)):
        assert redact(text)[0] == shown
        assert json.loads(redact(json.dumps({"command": text}))[0]) == {"command": shown}


def test_a_name_in_a_body_that_is_no_json_hides_no_other_name():
    """The quote after `--secret` ends no field there. MUTATION: `in_json=True` dropped - red."""
    command = """curl -d '{"token": "ab\ntool --secret "%s"'""" % SECRET
    shown = redact(json.dumps({"command": command}), to_decide=True)[0]
    assert "--secret" in shown and SECRET not in shown, shown


def test_random_bodies_keep_the_value_and_nothing_else_hidden():
    """What `json` and `shlex` read at the credential's place is the one thing that is gone. A
    record hides any value; who decides sees none of a plain one. VAF_FUZZ_DRAWS draws more."""
    rng = random.Random(716)
    plain = "abcdefXYZ0123456789#%^*,.!?+=~_-[]:"
    any_sign = plain + "\"\\\n\t ;&|<>(){}/$`'"
    for draw in range(int(os.environ.get("VAF_FUZZ_DRAWS", "500"))):
        decided = rng.random() < 0.5
        value = "Q7" + "".join(rng.choice(plain if decided else any_sign)
                               for _ in range(rng.randint(6, 30))) + "7Z"
        key = rng.choice(["password", "api_key", "DB_PASS", "accessToken", "client_secret"])
        named = rng.random() < 0.8
        body = {"user": "alice", key if named else "title": value, "n": rng.choice([1, None, "b c"])}
        text = json.dumps(body, indent=rng.choice([None, None, 1, "\t"]),
                          separators=rng.choice([(",", ":"), (", ", ": "), (",\t", ":\t"), (" , ", " : ")]))
        if rng.random() < 0.5 and "'" not in text:
            word = f"'{text}'"
        else:
            word = '"' + "".join("\\" + c if c in '"\\' else c for c in text) + '"'
        command = f"curl -s -d {word} http://h"
        assert json.loads(shlex.split(command)[3]) == body      # the draw is what it says
        for given, to_decide in ((command, False), (json.dumps({"command": command}), False),
                                 (json.dumps({"command": command}), True)):
            if to_decide and not (decided and os.name != "nt"):
                continue
            shown, count = redact(given, to_decide=to_decide)
            if not named:
                assert (shown, count) == (given, 0), (draw, command)
                continue
            assert count == 1, (draw, command, shown)
            if given is not command:
                shown = json.loads(shown)["command"]
            assert json.loads(shlex.split(shown)[3]) == {**body, key: REDACTED}, (draw, command, shown)


# ── what runs is shown ──────────────────────────────────────────────────────────

# Every way this table introduces a credential, in front of the value.
NAMES = ["--password ", "--password=", "--token ", "FTP_PASS=", "sshpass -p ", "mysql -p",
         "curl -u alice:", "lftp -u alice,", "curl ftp://alice:", "X-Api-Key: ", '"token": "',
         '\\"token\\":\\"', """curl -d '{"token": \"""", 'curl -d "{\\"token\\": \\"', "--password\t", "sshpass\t-p\t",
         "mysql\t-p", "curl\t-u\talice:", "X-Api-Key:\t"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("value", [
    "'ab$(make deploy)cd'", '"ab$(make deploy)cd"', "ab$(make deploy)cd", "'ab`make deploy`cd'",
    "ab`make deploy`cd", "$(make deploy)", "ab;make deploy", "ab|make deploy", "ab&&make deploy",
    "ab<(make deploy)", "ab<make deploy", "ab>make deploy", "ab(make deploy)", "ab{make deploy,x}",
    "ab'make deploy'", "ab>$(make deploy)", "ab${X:-`make deploy`}", "ab\nmake deploy",
    "'; make deploy; echo '", "' ; make deploy ; echo '", '"; make deploy; echo "'])
def test_what_runs_is_in_the_dialog(name, value):
    """The text alone does not say which quotes belong together, and a shell runs a substitution
    inside a value. MUTATIONS: read the dialog's text with the strict table - red; let `_WORD` run
    over any one of its characters - red."""
    text = _preview(f"echo '{name}{value} x@h")["text"]
    assert "make deploy" in text, text
    text = _preview(f"x {name}{value} x@h")["text"]
    assert "make deploy" in text, text


@pytest.mark.parametrize("command", [
    "sudo -p --token make deploy", "exec -a --password make deploy", "sudo -u bob -p --pass make x",
    "sudo -p 'a b' --token make x", "sudo -pass make x", "true\nsudo -p Bearer /home/user/bin/make x",
    "X=''--token make x", "X=Bearer /home/user/bin/make", "X=''X-Api-Key: make x",
    "GIT_ASKPASS=/home/user/bin/make git fetch", "PASSWORD_COMMAND='make x' tool",
    "tool -u https://h/make", "python3 -c 'api_token=make(1)'"])
def test_a_program_behind_such_a_name_is_in_the_dialog(command):
    """An option that takes any text, a word that ends before the name, a variable that names a
    program. MUTATION: drop `_LAUNCHED`, `_BEGINS`, `_NO_PROGRAM`, `_NO_CALL` or the `//` of the
    `-u` row - red."""
    assert "make" in _preview(command)["text"]


def test_only_the_value_goes_and_the_rest_is_read_on():
    """What follows the hidden word is searched like any other text. MUTATION: go on behind the
    whole quoted value - red."""
    assert _preview(f"tool --token 'ab$(curl -u x:{SECRET} h)'")["text"] == json.dumps(
        {"command": f"tool --token '{REDACTED}$(curl -u x:{REDACTED} h)'"})
    assert _preview(f"X_PASS={SECRET}|Y_PASS={SECRET}")["text"] == json.dumps(
        {"command": f"X_PASS={REDACTED}|Y_PASS={REDACTED}"})


WORDS = "S3cr;S3cr S3cr&S3cr|S3cr<S3cr $S3cr"


@pytest.mark.parametrize("command", [
    f'curl -s --password "{WORDS}" http://h', f'mysql -h h --password="{WORDS}" db',
    f'wget -q "http://h/a b" --password "{WORDS}"', f'sshpass -p "{WORDS}" ssh h'])
def test_a_quoted_value_of_a_known_client_is_hidden_whole(command):
    """The client hands its arguments to no shell, and the quotes are read from the start.
    MUTATION: drop `_client_passwords` - red."""
    pv = _preview(command)
    assert "S3cr" not in pv["text"] and pv["redacted"] == 1, pv["text"]
    single = _preview(command.replace('"', "'"))["text"]
    # cmd.exe knows no single quotes: what stands in them there is no single argument.
    assert ("S3cr" in single) is (os.name == "nt")


@pytest.mark.parametrize("command", [
    "true; curl --password \"a; make\"", "ssh h curl --password \"a; make\"",
    "curl x; ssh h y --password \"a; make\"", "curl \\\" --password \"a; make\"",
    "curl --password \"a$(make)\"", "sshpass -p x ssh h --password \"a; make\""])
def test_where_that_is_not_certain_one_word_is_hidden(command):
    """MUTATION: start at any command, or read on over an operator, an escape or a substitution
    in `_CLIENT_ARGUMENT` - red."""
    assert "make" in _preview(command)["text"]


def test_who_decides_nothing_sees_less():
    """A log, a crash report and what a person typed keep the strict reading: the quoted value is
    hidden whole, whatever it holds. MUTATION: `to_decide` for every reader - red."""
    text = json.dumps({"command": f"tool --token 'ab$(x {SECRET})'"})
    assert redact(text) == (json.dumps({"command": f"tool --token {REDACTED}"}), 1)
    assert SECRET in redact(text, to_decide=True)[0]
    assert secret_values(f"--token 'ab$(x {SECRET})'") == [f"'ab$(x {SECRET})'"]


def _for_the_gate(args):
    return mask_secret_args(args, to_decide=True)


def test_a_substitution_in_a_json_text_is_shown_to_who_decides():
    """The tool gets text, and a shell may read it. An argument of the tool's own that is named
    like a credential stays hidden whole. A record hides every one of them whole. MUTATIONS: hide
    the value in the text whole - red; show it in the argument - red; show it in a record - red."""
    deep = "[" * 120 + "]" * 120
    for value, shown in (("$(make deploy)", "$(make deploy)"), ("ab`make`cd", f"{REDACTED}`make`cd"),
                         ("ab${X:-1}", f"{REDACTED}${{X:-1}}"), ("ab $ cd; ef", REDACTED)):
        assert _for_the_gate({"password": value}) == {"password": REDACTED}
        assert _for_the_gate({"args": {"password": value}}) == {"args": {"password": REDACTED}}
        texts = [json.dumps({"token": value}), json.dumps([["token", value]]),
                 json.dumps({"steps": [{"args": json.dumps({"token": value})}]}),
                 json.dumps({"token": value})[:-1] + f', "d": {deep}}}']
        for text in texts:
            decided = json.dumps(_for_the_gate({"args": text}), ensure_ascii=False)
            recorded = json.dumps(mask_secret_args({"args": text}))
            assert shown in decided and "ab" not in decided
            assert REDACTED in recorded and "make" not in recorded and "${X" not in recorded
        assert _for_the_gate({"args": texts[-1]})["args"] == json.dumps(
            {"token": shown})[:-1] + f', "d": {deep}}}'
    # In text that is no JSON, one word at most.
    assert _for_the_gate({"args": 'x "token": "ab$(make)"'}) == {
        "args": f'x "token": "{REDACTED}$(make)"'}
    program = {"GIT_ASKPASS": "/home/user/ask"}
    assert _for_the_gate(program) == program
    assert mask_secret_args(program) == {"GIT_ASKPASS": REDACTED}


def test_a_wrapped_call_shows_what_runs():
    """Its text arguments get the patterns before the dialog does. MUTATION: `redact(shown)`
    without `to_decide` in `_masked_call_args` - red."""
    call = {"tool_uses": [{"recipient_name": "run",
                           "parameters": f"tool --token 'ab`make`' --token {SECRET}"}]}
    shown = json.dumps(_for_the_gate(call))
    assert "`make`" in shown and SECRET not in shown
    recorded = json.dumps(mask_secret_args(call))
    assert "make" not in recorded and SECRET not in recorded


def test_the_gate_shows_and_the_records_hide(monkeypatch):
    """One call through the real funnel: the dialog and its responder can read what runs, the
    event and the tool-use log keep nothing of the value. MUTATIONS: no `to_decide` at the gate -
    red; `to_decide` in `ToolCaller._preview` - red."""
    import vaf

    class Run(vaf.BaseTool):
        name = "zz_run"
        description = "probe"

        def run(self, **kwargs):
            return "ran"

    events, asked, logged = [], [], []
    monkeypatch.setattr("vaf.core.log_helper.log_tool_use",
                        lambda *a, **k: logged.append((a, k)))

    def decide(tool_name, reason, *, preview=None, args=None, **_kw):
        asked.append((preview, args))
        return "allow_once"

    caller = vaf.ToolCaller({"zz_run": Run()}, on_event=events.append, decide=decide,
                            authorize=lambda request: request.ask("look"), interactive=True)
    assert caller.call("zz_run", {"args": json.dumps({"token": f"{SECRET}`make`x"})}).result == "ran"
    ((preview, args),) = asked
    assert "`make`x" in preview["text"] and "`make`x" in repr(args) and SECRET not in repr(asked)
    start = next(e for e in events if e["type"] == "tool_start")
    assert "make" not in repr(start) and REDACTED in repr(start)
    assert "make" not in repr(logged) and SECRET not in repr((events, logged))


# ── one argument never hides another ─────────────────────────────────────────────

@pytest.mark.parametrize("opening", [
    "curl --password 'a", "curl --pass '", "sshpass -p 'a", "mysql -p'a", "curl -u 'x:a",
    "curl -H 'X-Api-Key: a", "lftp -u x,'a", "sudo -p 'a", "tool --token 'a"])
def test_a_quote_that_is_not_closed_ends_with_its_argument(opening):
    """MUTATION: a bare quote inside `_QUOTED`'s single-quoted form - red."""
    for closing in ("make clean #'", "'; make clean; echo '", "' make clean '"):
        for args in ({"note": opening, "command": closing}, {"steps": [opening, closing]},
                     {"note": opening, "args": [closing, "last"]}):
            shown = build_preview("run", args)["text"]
            assert "make clean" in shown, shown
            read = json.loads(shown)
            assert read.keys() == args.keys() and json.dumps(closing)[1:-1] in shown


@pytest.mark.parametrize("command, shown", [
    ("mysql -u root -p'{}' db", "mysql -u root -p'{}' db"),
    ("curl -s -u alice:'{}' http://h", "curl -s -u alice:'{}' http://h"),
    ("curl -u 'alice:{}' http://h", "curl -u 'alice:{}' http://h"),
    ("curl --user='alice:{}' http://h", "curl --user='alice:{}' http://h"),
    ("curl --proxy-user 'alice:{}' http://h", "curl --proxy-user 'alice:{}' http://h"),
    ("lftp -u bob,'{}' h", "lftp -u bob,'{}' h"), ("lftp -u 'bob,{}' h", "lftp -u 'bob,{}' h"),
    ("curl -H 'Accept: a b' -H 'X-Api-Key: {}' h", "curl -H 'Accept: a b' -H 'X-Api-Key: {}' h"),
    ("wget --header='Private-Token: {}' h", "wget --header='Private-Token: {}' h"),
    ("curl --password '{}' h", "curl --password '{}' h"),
    ("mysql --password='{}' db", "mysql --password='{}' db"),
    ("sshpass -p '{}' ssh h", "sshpass -p '{}' ssh h")])
def test_the_common_forms_of_a_client_hide_the_whole_value(command, shown):
    """And nothing but the value: the name, both quotes and the rest stay. MUTATIONS: drop a row
    of `_BEFORE_CREDENTIAL` - red; hide the quote too - red."""
    for quote in "'\"":
        there, wanted = (t.replace("'", quote) for t in (command, shown))
        for value in ("abc", "a b;c", "Q(6g6%&jCZ", "a|b <c> $d", "-x y"):
            got = redact(json.dumps({"command": there.format(value)}), to_decide=True)
            if quote == "'" and os.name == "nt":
                continue                        # cmd.exe knows no single quotes
            assert got == (json.dumps({"command": wanted.format(REDACTED)}), 1), there
        text = redact(json.dumps({"command": there.format("a$(make)")}), to_decide=True)[0]
        assert "$(make)" in text


@pytest.mark.parametrize("option, value", [
    ("-e", "-p'{}'"), ("-Be", "-p'{}'"), ("'-e'", "-p'{}'"), ("-'e'", "--password='{}'"),
    ("--execute", "--password='{}'"), ("--loose-execute", "--password '{}'"), ("--ex", "-p'{}'"),
    ("-uroot -N -e", "-p'{}'"), ("-N=e", "-p'{}'"), ("--unknown", "-p'{}'")])
def test_a_word_that_an_option_can_take_is_shown(option, value):
    """The client runs the word behind some of its options, whatever it looks like. MUTATION: ask
    nothing about the word before - red; look for it only right before the quote - red."""
    for quote in "'\"":
        given = f"mysql {option} " + f"{value} db".replace("'", quote)
        shown = redact(json.dumps({"command": given.format("!make x")}), to_decide=True)[0]
        assert shown == json.dumps({"command": given.format(f"{REDACTED} x")})
    for command in ("lftp -c -u bob,'!make x'", "lftp -e -u 'bob,!make x'",
                    "wget --use-askpass --password='./a b' h"):
        assert " x'" in _preview(command)["text"] or " b'" in _preview(command)["text"]


@pytest.mark.parametrize("word", [
    "{-B,-e}", "-e{x,}", "{=,-e}", "-e {,}", "*e", "[-]e", "x?", "~", "!x", "%OPT%", '"$OPT"', '"-$-"',
    '"x$-"y'])
def test_a_word_the_shell_makes_another_of_is_doubtful(word):
    """The client gets what the shell made of it, and that can be such an option. MUTATIONS: take
    any one character out of `_EXPANDS` - red; `_word_as_given` reads no quotes - red."""
    given = f'mysql {word} -p"!make x" db'
    text = redact(json.dumps({"command": given}), to_decide=True)[0]
    assert "x\\\" db" in text, text
    # In quotes a pattern is a word like any other.
    given = 'mysql -e "select * from {{a}} where b=\'~\' or c[1]?" -p"{}" db'
    assert redact(json.dumps({"command": given.format("a b")}), to_decide=True)[0] == json.dumps(
        {"command": given.format(REDACTED)})


@pytest.mark.parametrize("word", ["$OPT", "`opt`", "\\-e", "-\\e", "$'-e'", "'-'e", '-"e"', "'-e'"])
def test_a_word_in_escapes_or_quotes_is_read_as_the_shell_reads_it(word):
    """The walk ends at the first, and reads the others as the shell does. MUTATION: keep the quotes
    in the word - red."""
    text = redact(json.dumps({"command": f"mysql {word} -p'!make x' db"}), to_decide=True)[0]
    assert " x' db" in text, text


@pytest.mark.parametrize("args, shown", [
    ({"command": "echo '", "args": "mysql -p'; make x; ''"}, "; make x; ''"),
    ({"command": "eval", "args": "mysql -p'; make x'"}, "; make x'"),
    ({"command": "eval", "args": ["mysql -p'; make x'"]}, "; make x'"),
    ({"command": ["eval", "mysql -p'; make x'"]}, "; make x'"),
    ({"command": "eval", "args": "curl -u 'a:b; make x'"}, f"{REDACTED}; make x'"),
    ({"command": "eval", "args": "sshpass -p '; make x' ssh h"}, "; make x' ssh h"),
    ({"note": "mysql -p'; make x'"}, "; make x'")])
def test_only_the_command_itself_is_read_from_its_start(args, shown):
    """A tool can put another argument in front of these. MUTATION: `_CLIENT` at the start of any
    argument - red."""
    text = build_preview("run", args)["text"]
    assert json.dumps(shown)[1:-1] in text, text


@pytest.mark.parametrize("command, args, shown", [
    # A quote left open in the command: what it encloses is not known here, so all of it is shown.
    ("mysql -p'", "; make x; '", None), ("mysql -h 'a", "' -p'; make x'", None),
    ("mysql -p'a b' -e", "-p'! make x'", ("mysql -p'{}' -e", "-p'! make x'")),
    ("mysql -p'a b'", "; make x", ("mysql -p'{}'", "; make x")),
    ("mysql -p'a b'", "' make x '", ("mysql -p'{}'", "' make x '"))])
def test_what_follows_the_command_is_shown_and_changes_nothing_in_it(command, args, shown):
    """MUTATION: a bare quote inside `_DOUBLE_QUOTED` - red."""
    def with_args(first, second):
        first, second = first.replace("'", '"'), second.replace("'", '"')
        return [{"command": first, "args": second}, {"command": first, "args": [second]}]

    wanted = (command, args) if shown is None else (shown[0].format(REDACTED), shown[1])
    for given, want in zip(with_args(command, args), with_args(*wanted)):
        assert json.loads(build_preview("run", given)["text"]) == want


def test_a_no_break_space_separates_no_words():
    """For the shell the option takes all of it. MUTATION: `\\s` for the space in `_CLIENT_WORD` and
    ` -p$` - red."""
    for command in ("mysql -e x\u00a0-p'!make x'", "mysql -e\u00a0-p'!make x'"):
        text = redact(json.dumps({"command": command}, ensure_ascii=False), to_decide=True)[0]
        assert " x'" in text, text


@pytest.mark.parametrize("command", [
    'mysql -p"{}" -e "select 1"', 'mysql -uroot -p"{}"', 'mysql -N -B -h db.example.org -p"{}" db',
    'mysql --user=root --password="{}"', 'mysql -e "select 1" -p"{}"', 'mysql -h "a b" -p"{}"',
    'mysql -e"select 1"  -p"{}"', 'lftp -p 21 -u bob,"{}" h', 'curl -sS -o x -u "bob:{}" h',
    'wget -q --password "{}" h', 'mysqldump --opt -p"{}" db'])
def test_a_password_no_option_can_take_is_hidden_whole(command):
    """MUTATION: hide one word behind every option - red."""
    assert redact(json.dumps({"command": command.format("a b;c")}), to_decide=True) == (
        json.dumps({"command": command.format(REDACTED)}), 1)


def test_a_glued_password_keeps_its_opening_quote():
    """Also where the command does not begin with the client. MUTATION: `_SPLIT` without the
    quote - red."""
    for quote in "'\"":
        assert _preview(f"true; mysql -p{quote}abc{quote} db")["text"] == json.dumps(
            {"command": f"true; mysql -p{quote}{REDACTED}{quote} db"})


def test_no_quoted_password_of_a_client_is_readable():
    """Random passwords with every shell character, in the forms above. VAF_FUZZ_DRAWS draws more."""
    rng = random.Random(898)
    forms = ["mysql -p{} db", "mysql --password={} db", "curl -u alice:{} h", "curl --password {} h",
             "lftp -u bob,{} h", "sshpass -p {} ssh h", "wget --password={} h"]
    signs = "abcXYZ0189 !#%&()*+,-./:;<=>?@[]^_{|}~$"
    for _ in range(int(os.environ.get("VAF_FUZZ_DRAWS", "1500"))):
        quote = '"' if os.name == "nt" else rng.choice("'\"")
        value = "Q" + "".join(rng.choice(signs + ("\"\\" if quote == "'" else ""))
                              for _ in range(rng.randint(4, 22))) + "Z"
        if "$(" in value or "${" in value:
            continue
        form = rng.choice(forms)
        text, count = redact(json.dumps({"command": form.format(quote + value + quote)}),
                             to_decide=True)
        want = json.dumps({"command": form.format(quote + REDACTED + quote)})
        assert (text, count) == (want, 1), (form, value)


@pytest.mark.parametrize("command", [
    "echo x > --token make deploy", "echo x >> --password make x", "echo x 2> Bearer /home/user/make",
    "echo x >| X-Api-Key: make x", "cat <<- --token make x", "cat <<-Bearer /home/user/make",
    "echo x > \\\n --token make x", "echo x >\t--token make x", "sudo \\\n -p --token make x",
    "sudo\t-p --token make x", "sudo -u bob \\\n -p --pass make x", "< Bearer /home/user/bin/make", "$Bearer /home/user/bin/make"])
def test_the_program_behind_a_redirection_is_in_the_dialog(command):
    """The target of one can be any word, so the word after it may be the command. MUTATION: drop
    that half of `_LAUNCHED` - red."""
    assert "make" in _preview(command)["text"]


@pytest.mark.parametrize("command, shown", [
    ("curl 'https://h/?password=Winter(2026)Blue&x=1'", f"curl 'https://h/?password={REDACTED}&x=1'"),
    ("curl https://h/a?x=1&api_key=a(b)c", f"curl https://h/a?x=1&api_key={REDACTED}"),
    ("curl 'https://h/?token=ab$(make)'", f"curl 'https://h/?token={REDACTED}$(make)'"),
    ("[a](https://h/?token=ab)make x", f"[a](https://h/?token={REDACTED})make x"),
    ("f(https://h/?token=a(b)c&x=1)make x", f"f(https://h/?token={REDACTED}&x=1)make x"),
    ("python3 -c 'api_token=make(1)'", "python3 -c 'api_token=make(1)'"),
    ("f(a//b&token==make(1))", "f(a//b&token==make(1))")])
def test_a_parenthesis_belongs_to_the_value_only_in_a_url(command, shown):
    """MUTATIONS: drop `_url_query_passwords` - red; read it without the scheme - red."""
    assert redact(json.dumps({"command": command}), to_decide=True)[0] == json.dumps({"command": shown})


def test_random_commands_show_what_runs_and_no_credential():
    """Two questions about every draw: is each credential gone, is each program there? Programs
    stand wherever a shell would start one. VAF_FUZZ_DRAWS draws more of them."""
    rng = random.Random(897)
    plain = "abcdefXYZ0123456789#%^*,.!?+=~_-[]"
    forms = ["tool --password {}", "tool --token='{}' x", 'tool --secret "{}"', "FTP_PASS={} tool",
             'X_TOKEN="{}" tool', "sshpass -p {} ssh h", "mysql -u root -p{} db",
             "curl -H 'X-Api-Key: {}' h", "lftp -u bob,{} h", "sudo -u bob curl -u alice:{} h",
             "curl ftp://alice:{}@h/", "curl 'http://h/?api_key={}'", 'sh -c "tool --token \'{}\'"']
    starts = ["{};{}", "{} && {}", "{}|{}", "{}\n{}", "{}' ; {} ; echo '", "{}';{};echo '", "{}$({})",
              "'{}$({})'", "'{}`{}`'", '"{}`{}`"', "{}<({})", '"{}";{}', "'{} '| {} |x '"]
    for draw in range(int(os.environ.get("VAF_FUZZ_DRAWS", "1500"))):
        parts, secrets, programs = [], [], []
        for n in range(rng.randint(1, 4)):
            if rng.random() < 0.5:
                secrets.append("q" + "".join(rng.choice(plain) for _ in range(rng.randint(8, 20))))
                parts.append(rng.choice(forms).format(secrets[-1]))
            else:
                programs.append(f"make{n}run")
                name = rng.choice(NAMES)
                parts.append(name + rng.choice(starts).format("ab", programs[-1] + " it"))
        between = rng.choice([" ; ", " && ", "\n", " | "])
        command = rng.choice(["", "echo '", "true; "]) + between.join(parts)
        shown, _count = redact(json.dumps({"command": command}), to_decide=True)
        assert not [s for s in secrets if s[:6] in shown or s[-6:] in shown], (draw, command, shown)
        # A name in quotes of curl's own holds text curl sends, and nothing in it starts.
        gone = [p for p in programs if p not in shown]
        body = re.match(r"""curl -d ('[^']*'|"(?:[^"\\]|\\.)*")""", command)
        if body and os.name != "nt" and "$(" not in body[1] and "`" not in body[1]:
            gone = [p for p in gone if p not in body[1]]
        assert not gone, (draw, command, shown)


# Every form of this table up to its value, and what can stand between two words of a command.
_UP_TO_A_VALUE = [*NAMES, "Authorization: Basic", "Authorization:\tBasic", "-H Authorization: Basic", "Bearer",
                  "Authorization: Bearer", "X-Api-Key:", "--token", "--password", "--secret", "sshpass -p",
                  "mysql -p", "mysql -u root", "curl -u", "lftp -u", "-u alice:", "FTP_PASS=", "token="]
_BETWEEN = ["\n", "\n", "\n", " \n", "\n\t", "\r\n", "\\\n", "\\\\\n", "\t", " ", ";", " && ", "|", "\n\n", "#\n", ""]
# A command nobody has is written down by bash itself, and nothing else can start.
_ASK_BASH = """PATH=/nonexistent
command_not_found_handle() { builtin printf '%s\\0' "$1" >&9; }
for ((i = 0; i < $1; i++)); do
  ( cd "$i" && builtin eval "$(</dev/stdin)" ) <"$i.sh" >/dev/null 2>&1 9>"$i.ran"
done"""


def _what_bash_starts(tmp_path, commands):
    """For each command the unknown programs a real bash started for it."""
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if os.name == "nt" or not bash:
        pytest.skip("needs a bash")
    for i, command in enumerate(commands):
        (tmp_path / str(i)).mkdir()
        (tmp_path / f"{i}.sh").write_bytes(command.encode("utf-8"))
    subprocess.run([bash, "--norc", "--noprofile", "-c", _ASK_BASH, "ask", str(len(commands))],
                   cwd=tmp_path, env={**os.environ, "BASH_ENV": ""}, stdin=subprocess.DEVNULL, timeout=120, check=False)
    return [(tmp_path / f"{i}.ran").read_text(encoding="utf-8", errors="replace").split("\0")
            for i in range(len(commands))]


def test_what_a_real_bash_starts_is_in_the_dialog(tmp_path):
    """Each form of the table before each kind of blank or break, and random mixes of them with
    quotes. MUTATION: a plain line break as the blank of any row, `Authorization: Basic` among
    them - red. VAF_FUZZ_DRAWS draws more."""
    commands = [f"{start}{form}{between}marker77run x" for form in _UP_TO_A_VALUE
                for between in dict.fromkeys(_BETWEEN) for start in ("echo ", "")]
    rng = random.Random(1201)
    for _ in range(int(os.environ.get("VAF_FUZZ_DRAWS", "1500"))):
        parts = []
        for n in range(rng.randint(2, 5)):
            quote = rng.choice(["", "", "", "'", '"'])
            parts += [rng.choice(["echo ", "", "", "X=1 ", "curl -d ", "curl\t-H\t", ">f ", "2>&1 "]), quote,
                      rng.choice(_UP_TO_A_VALUE), rng.choice([quote, quote, ""]), rng.choice(_BETWEEN),
                      rng.choice(["", "", "'", '"']), rng.choice([f"marker{n}7run", "ab", "$(marker8run)"]),
                      rng.choice([" x", "", "'", '"']), rng.choice(_BETWEEN)]
        commands.append("".join(parts))
    started = 0
    for command, ran in zip(commands, _what_bash_starts(tmp_path, commands)):
        shown = redact(json.dumps({"command": command}), to_decide=True)[0]
        markers = {name for name in ran if re.fullmatch(r"marker\d+run", name)}
        started += len(markers)
        assert not [name for name in markers if name not in shown], f"{command!r}\n{shown}"
    assert started > len(commands) / 4, "the draws start too little to say anything"


@pytest.mark.parametrize("unit", ["pass", "token=a|", "--token '", "sudo -p ", "sudo -p 'a''a' ",
                                  "sudo -", "//a:b", "//a:b;c@", "$$", "mysql -p'", "curl ", "-u a:'b' ",
                                  "?token=a(", "https://h?token=a(&", "> --token ", "> \\\n", "-p'a' ", "-e -p'a' ", "https://h?token=(",
                                  "https://h?token=a(b)", "--token 'a' ", "pass_command", "token=a(", "X-Api-Key: ",
                                  '"', "\\", '\\"', '"pass":"', "-d '\"pass\": \"' ", "sshpass\t", "mysql\t-p"])
def test_reading_a_long_command_is_linear(unit):
    """MUTATIONS: read the arguments of every client's name anew, not only at the start of the
    command (`_CLIENT` without its quote); look for the end of a field at every backslash of a
    run - red each."""
    from command_cost import best_cpu_time, cpu_clock_step

    def read(size):
        text = json.dumps({"command": "curl " + unit * (size // len(unit))})
        cut = '{"pass":"' + "\\" * size
        return lambda: (redact(text, to_decide=True), redact(text), redact(cut))

    short = max(best_cpu_time(read(4_000)), 4 * cpu_clock_step())
    long = best_cpu_time(read(32_000), bound=24 * short)
    assert long <= 24 * short, f"{short:.4f} s became {long:.4f} s"
