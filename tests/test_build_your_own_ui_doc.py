# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""docs/BUILD_YOUR_OWN_UI.md and examples/own_web_ui say what the wire does.

Somebody who builds a web interface on VAF reads that page and that example and nothing else, so
a wrong field name there is a page that does not work. Both are compared with the declared
tables (vaf/harness/ws_protocol.py), which tests/test_own_web_ui.py ties to a running server.
"""
import json
import re
from pathlib import Path

import pytest

from _value_types import conformance_problems, frame_types, undeclared_keys
from _web_source import strip_js_comments
from test_ws_protocol import CHAT_PAGE_FRAMES

from vaf.harness import ws_protocol

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "BUILD_YOUR_OWN_UI.md"
APP = ROOT / "examples" / "own_web_ui" / "app.js"
FLOW = ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md"

_WORDS = {"str": "string", "int": "number", "float": "number", "bool": "true or false",
          "list": "list", "dict": "object", "null": "null"}
# How the page names a field that holds rows of another table.
_NESTED = {("session_list", "sessions"): "list of chat rows",
           ("history_update", "messages"): "list of stored messages",
           ("history_update", "chatWait"): "object or null",
           ("history_message", "images"): "list", ("history_message", "files"): "list"}
# Fields the page leaves out, with the reason.
_LEFT_OUT = {
    # What VAF's own page adds to a message: its open windows and its editor.
    "chat": {"atFiles", "workFolder", "codeViewerFile", "editorDocument", "editorSelections",
             "imageViewerContext", "markedRegion", "sidebarDocuments", "subAgentWindow",
             "subAgentWindowDetail"},
    # Rooms and the Veyllo App, whose rows the page tells the reader to leave out.
    "session_row": {"appRoom", "closed", "expiresAt", "invitationId", "invited", "invitedBy",
                    "members", "role", "roomId", "roomKind", "unread"},
    "history_message": {"roundAnswer", "toolId"},
}


def _text() -> str:
    return PAGE.read_text(encoding="utf-8")


def _section(heading: str) -> str:
    text = _text()
    start = text.index(f"\n{heading}\n")
    level = heading.split(" ")[0]
    end = re.search(rf"\n#{{2,{len(level)}}} ", text[start + len(heading):])
    return text[start:start + len(heading) + end.start()] if end else text[start:]


def _table(part: str) -> list:
    """The body rows of the first table of `part`, each a list of its cells."""
    lines = re.search(r"(?m)(^\|.*\n)+", part).group(0).splitlines()
    return [[cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]] for line in lines[2:]]


def _said(owner: str, field: str, token: str) -> str:
    """The words the page has for a value type."""
    if (owner, field) in _NESTED:
        return _NESTED[owner, field]
    parts = [f'"{part[1:-1]}"' if part.startswith("'") else _WORDS[part]
             for part in token.split("|")]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]


def _fields(cell: str) -> dict:
    if cell == "none":
        return {}
    found = {}
    for item in cell.split("; "):
        match = re.fullmatch(r"`(\w+)` (.+)", item)
        assert match, f"not a field with its type: {item!r}"
        found[match.group(1)] = match.group(2)
    return found


def _same_words(said: str, expected: str) -> bool:
    """The order of a closed set is the page's own."""
    def _parts(text):
        return sorted(re.split(r", | or ", text)) if '"' in text else [text]
    return _parts(said) == _parts(expected)


@pytest.mark.parametrize("heading,declared", [
    ("### You send", ws_protocol.CLIENT_FIELD_TYPES),
    ("### You receive", {kind: frame_types()[kind] for kind in CHAT_PAGE_FRAMES}),
])
def test_every_message_has_a_row_with_its_fields_and_types(heading, declared):
    """One row per type a chat page sends or handles, every declared field in it with the words
    of its value type, and no other. MUTATIONS: write `session_id` in a row; `round` string;
    delete the row of `gate_expired` - red."""
    rows = {row[0].strip("`"): _fields(row[1]) for row in _table(_section(heading))}
    assert set(rows) == set(declared), sorted(set(rows) ^ set(declared))
    for kind, fields in rows.items():
        wanted = set(declared[kind]) - _LEFT_OUT.get(kind, set())
        assert set(fields) == wanted, (kind, sorted(set(fields) ^ wanted))
        for field, said in fields.items():
            expected = _said(kind, field, declared[kind][field])
            assert _same_words(said, expected), f"{kind}.{field}: {said!r}, not {expected!r}"


@pytest.mark.parametrize("intro,shape", [("One chat row:", "session_row"),
                                         ("One stored message:", "history_message")])
def test_the_rows_of_a_list_are_the_declared_shapes(intro, shape):
    """MUTATION: rename `messageCount` in the table - red."""
    text = _text()
    part = text[text.index(intro):]
    types = {**ws_protocol.CHAT_SHAPE_TYPES, **ws_protocol.PAYLOAD_SHAPE_TYPES}[shape]
    rows = {row[0].strip("`"): row[1] for row in _table(part)}
    assert set(rows) == set(types) - _LEFT_OUT[shape], sorted(set(rows) ^ set(types))
    for field, said in rows.items():
        assert _same_words(said, _said(shape, field, types[field])), (field, said)


def test_the_conversation_is_made_of_declared_messages():
    """Every line is one message with declared fields of the declared types, and the types it
    shows are the ones of a turn with a question. MUTATIONS: `"round": "1"`; `"tool_id"` - red."""
    lines = re.search(r"```text\n(.*?)```", _section("### One conversation"), re.DOTALL).group(1)
    kinds = []
    for line in lines.strip().splitlines():
        way, frame = line[:2], json.loads(line[2:])
        assert way in ("> ", "< "), line
        kinds.append(frame["type"])
        if way == "< ":
            assert undeclared_keys(frame) == [] and conformance_problems(frame) == [], line
            continue
        types = ws_protocol.CLIENT_FIELD_TYPES[frame.pop("type")]
        assert set(frame) <= set(types), line
        for field, value in frame.items():
            assert f"'{value}'" in types[field] or (types[field] == "str" and isinstance(value, str))
    assert kinds[0] == "chat" and kinds[-2:] == ["message_complete", "turn_left_queue"]
    assert {"chat_queued", "tool_update", "gate_required", "gate_response"} <= set(kinds)


def test_the_page_states_the_limits_the_code_has():
    """The numbers the page gives a reader, against the constants. MUTATION: write "ten minutes"
    for the question - red."""
    from vaf.api.auth_routes import TEMP_TOKEN_HOURS
    from vaf.core.confirmation_store import CONFIRMATION_WAIT_SECONDS
    text = " ".join(_text().split())
    assert CONFIRMATION_WAIT_SECONDS == 300 and "waits five minutes" in text
    assert TEMP_TOKEN_HOURS * 60 == 15 and "within 15 minutes" in text
    assert f"This page describes version {ws_protocol.PROTOCOL_VERSION}." in text
    assert f"const PROTOCOL = {ws_protocol.PROTOCOL_VERSION};" in APP.read_text(encoding="utf-8")
    for code in re.search(r"The codes a chat page can meet: (.*?)\n\n", _text(), re.DOTALL).group(1).split("`")[1::2]:
        assert code in ws_protocol.ERROR_CODES, code


def test_the_page_is_short_and_found_from_everywhere():
    """300 lines at most, or nobody reads it; linked from where a reader starts. MUTATIONS: add
    lines up to 301; take the README row out - red."""
    assert len(_text().splitlines()) <= 300
    for start in ("README.md", "docs/README.md", "docs/EMBEDDING.md", "docs/web-ui/WEB_UI.md",
                  "docs/web-ui/WEBUI_WEBSOCKET_FLOW.md", "examples/README.md"):
        assert "BUILD_YOUR_OWN_UI.md" in (ROOT / start).read_text(encoding="utf-8"), start
    assert "examples/own_web_ui" in _text()


def test_no_document_lets_a_browser_in_without_a_sign_in():
    """A socket without a cookie is refused, also from this machine (vaf/harness/web_server.py,
    measured: HTTP 403 with Local Network off and on); only an expired token from this machine
    counts as the owner. MUTATION: restore "a tokenless localhost socket falls back" - red."""
    text = " ".join(FLOW.read_text(encoding="utf-8").split())
    for wrong in ("tokenless localhost socket falls back", "tokenless localhost lane",
                  "as a tokenless localhost socket already did"):
        assert wrong not in text, wrong
    source = (ROOT / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    assert "on the tokenless\n" not in source
    assert "also in a browser on the machine VAF runs on" in " ".join(_text().split())


# ── the example, read ─────────────────────────────────────────────────────────────

def _app() -> str:
    """The script without its comments."""
    return strip_js_comments(APP.read_text(encoding="utf-8"))


def _handlers(source: str) -> dict:
    """Message type -> the body of its method of `on`."""
    start = source.index("const on = {")
    part = source[start:source.index("\n};", start)]
    heads = list(re.finditer(r"(?m)^  (\w+)\((\w*)\) \{", part))
    ends = [head.start() for head in heads[1:]] + [len(part)]
    assert all(head.group(2) == "f" for head in heads)
    return {head.group(1): part[head.end():end] for head, end in zip(heads, ends)}


def test_the_example_reads_and_sends_declared_fields_only():
    """Every `send("type", {...})` and every `f.name` of a handler, a row's `row.name` and a
    stored message's `m.name`, against the tables, and every message a chat page handles has its
    handler. MUTATIONS: read `f.titel`; send `load_session` with `session`; destructure
    `const { round } = f` - red."""
    source = _app()
    handlers = _handlers(source)
    assert set(handlers) == CHAT_PAGE_FRAMES, sorted(set(handlers) ^ CHAT_PAGE_FRAMES)
    declared = frame_types()
    for kind, body in handlers.items():
        read = set(re.findall(r"\bf\.(\w+)", body))
        assert read <= set(declared[kind]) | ws_protocol.ROUTING_KEYS, (kind, sorted(read))
        # Only `f.name`: `f` is handed to nobody and never taken apart.
        assert not re.search(r"\bf\b(?!\.\w)", body), kind
    for name, shape in (("row", ws_protocol.CHAT_SHAPE_TYPES["session_row"]),
                        ("m", ws_protocol.PAYLOAD_SHAPE_TYPES["history_message"])):
        read = set(re.findall(rf"\b{name}\.(\w+)", source))
        assert read and read <= set(shape), (name, sorted(read - set(shape)))
    sent = re.findall(r'\bsend\("(\w+)"(?:, \{([^}]*)\})?\)', source)
    assert len(sent) == len(re.findall(r"(?<!\.)\bsend\(", source)) - 1, "a send in another form"
    assert {kind for kind, _ in sent} == {"load_session", "new_session", "chat",
                                          "stop_generation", "gate_response"}
    for kind, fields in sent:
        keys = {field.split(":")[0].strip() for field in fields.split(",") if field.strip()}
        assert keys <= set(ws_protocol.CLIENT_FIELD_TYPES[kind]), (kind, sorted(keys))
    assert "socket.send(" in source and source.count("socket.send(") == 1


def test_the_example_stays_small_and_shows_text_only():
    """MUTATIONS: `innerHTML` for the answer; a script from another server - red."""
    folder = APP.parent
    files = sorted(path.name for path in folder.iterdir())
    assert files == ["app.js", "index.html", "style.css"], files
    texts = {name: (folder / name).read_text(encoding="utf-8") for name in files}
    assert len(texts["app.js"].splitlines()) <= 420
    assert sum(len(text.splitlines()) for text in texts.values()) <= 650
    for name, text in texts.items():
        assert "SPDX-License-Identifier: AGPL-3.0-or-later" in text, name
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(", text), name
        assert not re.search(r"https?://|//cdn", text), name
