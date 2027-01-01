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


def test_the_words_of_the_sign_in_part_are_the_servers():
    """Every route, body, answer, code and header the page names outside its tables, against the
    code that reads and writes it. MUTATIONS: rename `temp_token`, `qr_code_base64`,
    `sign_in_expired`, `Retry-After`, `/api/auth/me` or `VAF_WEB_UI_DEV_ORIGIN` in the page - red;
    name `GET /api/sessions` there, or drop a route from `HTTP_ROUTES` - red;
    "within 30 seconds" for a load - red."""
    import inspect

    from pydantic import BaseModel

    from server_app import shared_app
    from vaf.api import auth_routes
    from vaf.auth import rate_limit
    from vaf.network import binding
    text = _text()
    routes = {(method.upper(), path) for path, item in shared_app().openapi()["paths"].items()
              for method in item}
    promised = {tuple(route.split(" ")) for route in ws_protocol.HTTP_ROUTES}
    assert promised <= routes, promised - routes
    named = set(re.findall(r"`(GET|POST) (/api/[\w/-]+)`", text))
    assert "`/api/file?path=`" in text and named | {("GET", "/api/file")} == promised, named ^ promised
    # No other route in any spelling: what the page names is what the version covers.
    assert set(re.findall(r"/api/[\w/-]+", text)) == {path for _, path in promised}
    words = set(re.findall(r"\w+", text))
    for route, row in ws_protocol.HTTP_ROUTES.items():
        assert {*row["sends"], *row["answers"], *row["codes"]} <= words, route
    # What the reader sends, against the request models.
    bodies = {"/api/auth/login": auth_routes.LoginRequest,
              "/api/auth/verify-2fa": auth_routes.Verify2FARequest,
              "/api/auth/choose-password": auth_routes.ChoosePasswordRequest}
    for row in _table(_section("### If you want a sign-in page of your own")):
        path = re.search(r"(/api/[\w/-]+)", row[0]).group(1)
        if path in bodies:
            assert set(re.findall(r"\w+", row[1])) <= set(bodies[path].model_fields), row
            required = {n for n, f in bodies[path].model_fields.items() if f.is_required()}
            assert set(re.findall(r"\w+", row[1])) == required, row
    setup = re.search(r"`POST /api/auth/bootstrap` with `\{([^}]*)\}`", " ".join(text.split())).group(1)
    model = auth_routes.BootstrapRequest.model_fields
    assert set(re.findall(r"\w+", setup)) == {n for n, f in model.items() if f.is_required()}
    assert "with `setup_code` too when `setup_code_required` is true" in " ".join(text.split())
    assert "setup_code" in model
    # What comes back, against the source of the route that writes it.
    source = inspect.getsource(auth_routes) + inspect.getsource(rate_limit)
    for word in ("requires_2fa", "needs_2fa_setup", "temp_token", "qr_code_base64", "secret",
                 "needs_setup", "setup_code_required", "sign_in_expired", "code_spent",
                 "backup_code_spent", "password_change_required",
                 "Retry-After"):
        assert re.search(rf"[`{{ ,\"]{word}[`}}:,\"]", text), f"the page does not say {word}"
        assert f'"{word}"' in source, f"the server does not say {word}"
    fields = {name for model in vars(auth_routes).values()
              if inspect.isclass(model) and issubclass(model, BaseModel) for name in model.model_fields}
    for body in re.findall(r"`\{([^}]*)\}`|<(\w+)>", _section("### If you want a sign-in page of your own")):
        for word in set(re.findall(r"\w+", "".join(body))) - {"true"}:
            assert word in fields or f'"{word}"' in source, f"no route knows {word}"
    assert f"`{binding.WEB_UI_DEV_ORIGIN_ENV}`" in text
    seconds = int(re.search(r"const LOAD_TIMEOUT = (\d+);", APP.read_text(encoding="utf-8")).group(1))
    assert set(re.findall(r"after (\d+) seconds", text)) == {str(seconds // 1000)}


def test_the_page_and_the_example_keep_the_same_rules():
    """The rules a reader copies, said in the page and done in the example: the messages of
    another chat that count, a refused tool, a lasting permission. MUTATIONS: "These three
    types"; take `history_update` out of `anyChat`; offer unless `false` - red."""
    from vaf.core.tool_dispatch import FUNNEL_FAILURE_OPENERS
    text, app = " ".join(_text().split()), APP.read_text(encoding="utf-8")
    part = text[text.index("**One chat at a time.**"):text.index("**When the connection breaks.**")]
    exceptions = set(re.findall(r'"(\w+)"', re.search(r"const anyChat = new Set\(\[(.*?)\]\)", app).group(1)))
    assert {"three": 3, "four": 4, "five": 5}[re.search(r"These (\w+) types are the exceptions", part).group(1)] == len(exceptions)
    assert all(f"`{kind}`" in part for kind in exceptions), sorted(exceptions)
    assert "`[CANCELLED]`" in text and 'startsWith("[CANCELLED]")' in app
    assert any(opener.startswith("[CANCELLED]") for opener in FUNNEL_FAILURE_OPENERS)
    # Said here, measured in tests/test_own_web_ui.py's run through a chat page's whole life.
    for measured in ("sorted already, the newest chat first", "It does not come after a turn",
                     "drops the messages of this chat that wait in line",
                     "`isActive` is false and `messages` does not name that `turnId`, it was dropped"):
        assert measured in text, measured
    from vaf.core.task_queue import PLACES_COUNTED
    assert f"VAF stops counting at {PLACES_COUNTED}" in text
    assert "only when `offer_standing` is true" in text and "f.offer_standing === true" in app


def test_the_page_is_short_and_found_from_everywhere():
    """300 lines at most, or nobody reads it; linked from where a reader starts. MUTATIONS: add
    lines up to 301; take the README row out - red."""
    assert len(_text().splitlines()) <= 300
    for start in ("README.md", "docs/README.md", "docs/EMBEDDING.md", "docs/web-ui/WEB_UI.md",
                  "docs/web-ui/WEBUI_WEBSOCKET_FLOW.md", "examples/README.md"):
        assert "BUILD_YOUR_OWN_UI.md" in (ROOT / start).read_text(encoding="utf-8"), start
    assert "examples/own_web_ui" in _text()


def _anchors(path: Path) -> set:
    """The names GitHub gives the headings of a Markdown file."""
    text = re.sub(r"(?ms)^```.*?^```", "", path.read_text(encoding="utf-8"))
    return {re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
            for heading in re.findall(r"(?m)^#+ (.+)$", text)}


def test_a_visitor_finds_the_way_to_an_interface_of_their_own():
    """The README's section, the choice of a way, the example's own README and its picture are
    there and lead to the page, and every link from them into a section meets a heading, which
    scripts/check_doc_links.py does not look at. MUTATIONS: take the section out of the README;
    delete the picture; `#the-rule` in ARCHITECTURE.md; lead the FAQ to another page - red."""
    blob = "https://github.com/Veyllo-Labs/VAF/blob/main/"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n### Bring your own interface\n")[1].split("\n---\n")[0]
    ways = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    ways = ways.split("\n## How an interface connects\n")[1].split("\n---\n")[0]
    faq = (ROOT / "docs" / "FAQ.md").read_text(encoding="utf-8")
    faq = faq.split("**Can I use my own interface instead of VAF's?**\n")[1].split("\n\n")[0]
    example = (APP.parent / "README.md").read_text(encoding="utf-8")
    parts = [(ROOT / "README.md", section), (ROOT / "docs" / "ARCHITECTURE.md", ways),
             (ROOT / "docs" / "FAQ.md", faq), (APP.parent / "README.md", example)]
    into_a_section = 0
    for source, text in parts:
        assert re.search(r"\]\([^)\s]*BUILD_YOUR_OWN_UI\.md[)#]", text) and "own_web_ui" in text, text[:60]
        for link in re.findall(r"\]\(([^)\s]+)\)", text):
            base, target = (ROOT, link[len(blob):]) if link.startswith(blob) else (source.parent, link)
            name, _, anchor = target.partition("#")
            if target.startswith("http"):
                continue
            page = base / name if name else source      # `#section` alone: the same file
            assert page.exists(), link
            if anchor:
                assert anchor in _anchors(page), link
                into_a_section += 1
    assert into_a_section >= 12, "the links are not read any more"
    picture = ROOT / "docs" / "assets" / "own-web-ui.png"
    assert picture.stat().st_size < 100_000
    assert "/VAF/main/docs/assets/own-web-ui.png" in section and "docs/assets/own-web-ui.png" in example


def test_no_document_says_that_the_http_requests_have_no_version():
    """The number covers the requests the page names, and not the settings inside `config`.
    MUTATIONS: put one of the old sentences back; drop the sentence about the settings - red."""
    old = re.compile(r"not\s+versioned\s+yet|no\s+version\s+number\s+of\s+their\s+own\s+yet")
    found = [(path.name, hit.group()) for path in sorted((ROOT / "docs").rglob("*.md"))
             for hit in old.finditer(path.read_text(encoding="utf-8"))]
    assert found == []
    text = " ".join(_text().split())
    assert "the number covers the messages and the HTTP requests on this page" in text
    # A setting that becomes an administrator's locks no page out that was built before it.
    assert "keys inside `config`: they are settings, not message fields" in text
    assert "keys inside `config` (`config_update`, `save_config`) are settings, not fields of the message" in " ".join(
        FLOW.read_text(encoding="utf-8").split())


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
    assert {kind for kind, _ in sent} == {"get_sessions", "load_session", "new_session", "chat",
                                          "stop_generation", "gate_response"}
    for kind, fields in sent:
        keys = {field.split(":")[0].strip() for field in fields.split(",") if field.strip()}
        assert keys <= set(ws_protocol.CLIENT_FIELD_TYPES[kind]), (kind, sorted(keys))
    assert "socket.send(" in source and source.count("socket.send(") == 1


def test_the_example_stays_small_and_shows_text_only():
    """The page is three files; beside them lies only the README. MUTATIONS: `innerHTML` for the
    answer; a script from another server; a fourth file - red."""
    folder = APP.parent
    files = sorted(path.name for path in folder.iterdir() if path.name != "README.md")
    assert files == ["app.js", "index.html", "style.css"], files
    texts = {name: (folder / name).read_text(encoding="utf-8") for name in files}
    assert len(texts["app.js"].splitlines()) <= 460
    assert sum(len(text.splitlines()) for text in texts.values()) <= 650
    for name, text in texts.items():
        assert "SPDX-License-Identifier: AGPL-3.0-or-later" in text, name
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(", text), name
        assert not re.search(r"https?://|//cdn", text), name
