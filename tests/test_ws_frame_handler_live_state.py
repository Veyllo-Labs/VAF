# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web socket's frame handler reads live state, never the render it was built in.

`handleFrame` in web/app/page.tsx is created once per connect inside the socket effect, so
every `useState` value it names is frozen at the render that opened the socket: `ws` is null
there and `config` is `{}` on the first connect. A send through `ws` silently does nothing and
a condition on `config` is never true (automatic read-aloud never fired). The handler reads
state through refs and sends through `wsSocketRef`; these tests pin that at the source.

Static: the file is read as text (the pattern of tests/test_live_view_web.py), comments and
the contents of string, template and regex literals are blanked first, line numbers kept.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"

COMPONENT_START = "function VAFDashboardContent() {"
HANDLER_START = "        const handleFrame = (data: any) => {"
HANDLER_END = "        socket.onmessage = (event) => {"
SOCKET_DEPS = "    }, [reconnectAttempt, isAuthenticated, authChecking]);"
# State names the handler may declare as its own locals. Pinned, not computed: a local that
# shadows a state name would hide every frozen read of that name from the scan below, so a
# new one has to be added here on purpose.
ALLOWED_LOCAL_SHADOWS = {"status"}

_STATE_DECL = re.compile(r"\bconst\s*\[\s*(\w+)\s*,\s*set\w+\s*\]\s*=\s*useState\b")
# A `/` starts a regex literal (not a division) after one of these, or at the start.
_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_KEYWORDS = ("return", "typeof", "case", "in", "of", "void", "delete", "throw")


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _strip(src: str) -> str:
    """Blank comments and literal contents with spaces; keep newlines and code in `${}`."""
    out = list(src)
    n = len(src)
    i = 0
    # Each entry is the brace depth at which a template's `${` was opened.
    template_stack: list[int] = []
    depth = 0

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def prev_significant(pos: int) -> str:
        k = pos - 1
        while k >= 0 and out[k] in " \t\r\n":
            k -= 1
        if k < 0:
            return ""
        if out[k].isalnum() or out[k] in "_$":
            j = k
            while j >= 0 and (out[j].isalnum() or out[j] in "_$"):
                j -= 1
            word = "".join(out[j + 1:k + 1])
            return "kw" if word in _REGEX_KEYWORDS else "id"
        return out[k]

    def scan_template(pos: int) -> int:
        """Blank a template body from `pos` (after the backtick) up to `${` or the end."""
        k = pos
        while k < n:
            c = src[k]
            if c == "\\":
                k += 2
                continue
            if c == "`":
                blank(pos, k)
                return k + 1
            if c == "$" and k + 1 < n and src[k + 1] == "{":
                blank(pos, k)
                template_stack.append(depth)
                return k + 2
            k += 1
        blank(pos, n)
        return n

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "'\"":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            blank(i + 1, j)
            i = j + 1
        elif c == "`":
            i = scan_template(i + 1)
        elif c == "/" and (prev_significant(i) in _REGEX_PRECEDERS or prev_significant(i) in ("", "kw")):
            j = i + 1
            in_class = False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            blank(i + 1, j)
            i = j + 1
        elif c == "{":
            depth += 1
            i += 1
        elif c == "}":
            if template_stack and template_stack[-1] == depth:
                template_stack.pop()
                i = scan_template(i + 1)
            else:
                depth -= 1
                i += 1
        else:
            i += 1
    return "".join(out)


def _component(src: str) -> str:
    start = src.index(COMPONENT_START)
    end = src.index("\n}\n", start)
    return src[start:end]


def _handler(src: str) -> tuple[str, int]:
    """The handler slice and the 1-based line it starts on."""
    start = src.index(HANDLER_START)
    end = src.index(HANDLER_END, start)
    return src[start:end], src.count("\n", 0, start) + 1


def _state_names(src: str) -> set[str]:
    return set(_STATE_DECL.findall(_strip(_component(src))))


def _local_names(code: str) -> set[str]:
    """Names the handler declares itself (variables, destructuring, parameters)."""
    names = set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", code))
    for group in re.findall(r"\b(?:const|let|var)\s*[{\[]([^}\]=]*)[}\]]\s*=", code):
        names.update(re.findall(r"([A-Za-z_$][\w$]*)\s*(?=,|$)", group.strip()))
    names.update(re.findall(r"([A-Za-z_$][\w$]*)\s*=>", code))
    for params in re.findall(r"\(([^()]*)\)\s*(?::\s*[\w<>\[\]| ]+)?\s*=>", code):
        names.update(re.findall(r"([A-Za-z_$][\w$]*)\s*(?:[:,=]|$)", params.strip()))
    names.update(re.findall(r"\bcatch\s*\(\s*([A-Za-z_$][\w$]*)", code))
    names.update(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)", code))
    return names


def _bare_reads(code: str, name: str) -> list[int]:
    """Offsets where `name` is read as a bare identifier (not `.name`, not an object key)."""
    hits = []
    for m in re.finditer(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])", code):
        after = code[m.end():]
        before = code[:m.start()].rstrip()
        is_key = re.match(r"\s*:(?!:)", after) and before[-1:] in ("{", ",")
        if not is_key:
            hits.append(m.start())
    return hits


def test_the_scan_sees_the_handler():
    """MUTATION: point the slice at an end marker that comes first - red, not a silent green."""
    src = _page()
    names = _state_names(src)
    assert {"config", "ws", "playingMessageId", "loadingMessageId",
            "subAgentState", "currentSessionId"} <= names
    handler, _ = _handler(src)
    assert handler.count("\n") > 2000


def test_frame_handler_reads_no_render_state():
    """MUTATION: `config.tts_auto_speak` back in the auto-read line, `subAgentState.isOpen`
    back in a log branch, `currentSessionId` back in editor_apply_edit, or a
    `const config = 1;` that would hide a frozen config read - each red."""
    src = _page()
    handler, first_line = _handler(src)
    code = _strip(handler)
    states = _state_names(src)
    assert states & _local_names(code) == ALLOWED_LOCAL_SHADOWS
    frozen = states - ALLOWED_LOCAL_SHADOWS
    found = []
    for name in sorted(frozen):
        for off in _bare_reads(code, name):
            found.append(f"page.tsx:{first_line + code.count(chr(10), 0, off)}: {name}")
    assert not found, (
        "handleFrame is built once per connect; read these through a ref instead:\n"
        + "\n".join(found))


def test_frame_handler_sends_through_the_socket_ref():
    """MUTATION: one `ws?.send` back (e.g. get_config after config_saved), or
    `sendMessage(undefined, newValue)` back in the dictation auto-send - red."""
    handler, first_line = _handler(_page())
    code = _strip(handler)
    bad = [f"page.tsx:{first_line + code.count(chr(10), 0, m.start())}: {m.group(0)}"
           for m in re.finditer(r"(?<![\w$.])(?:ws\??\.send\b|sendMessage\s*\()", code)]
    assert not bad, "\n".join(bad)
    assert "wsSocketRef.current?.send(" in code
    assert "sendMessageRef.current(undefined, newValue)" in code


def test_auto_read_uses_live_config_and_socket():
    """MUTATION: drop `!data.replay`, or swap `playingMessageIdRef.current` for null - red."""
    handler, _ = _handler(_page())
    branch = handler[handler.index("data.type === 'message_complete'"):]
    branch = branch[:branch.index("else if (data.type === 'session_delete_result')")]
    cond = ("if (completeIsActiveSession && !data.replay && configRef.current.tts_auto_speak"
            " && configRef.current.speech_tts_enabled && data.content) {")
    assert cond in branch
    tail = branch[branch.index(cond):]
    idle = "if (playingMessageIdRef.current === null && loadingMessageIdRef.current === null) {"
    assert idle in tail
    after_idle = tail[tail.index(idle):]
    send = after_idle.index("wsSocketRef.current?.send(")
    assert send < after_idle.index("type: 'speak'")


def test_the_refs_follow_their_state():
    """MUTATION: delete the configRef sync effect (auto-read would see `{}` forever) - red."""
    component = _strip(_component(_page()))
    for name in ("config", "playingMessageId", "loadingMessageId", "sendMessage"):
        effect = (f"useEffect(() => {{ {name}Ref.current = {name}; }}, [{name}]);")
        assert component.count(effect) == 1, effect
        assert re.search(rf"\bconst {name}Ref = useRef\b", component), name


def test_the_socket_effect_deps_are_unchanged():
    """MUTATION: add `config` to the socket effect's deps (a reconnect on every save) - red."""
    assert _page().count(SOCKET_DEPS + "\n") == 1


def _branch(handler: str, frame: str) -> str:
    start = handler.index(f"data.type === '{frame}'")
    return handler[start:handler.index("else if (data.type ===", start + 1)]


def test_dictation_is_sent_only_into_the_view_it_was_spoken_in():
    """A transcript can arrive seconds after the recording, and a room can hold other
    accounts. MUTATION: drop the view check inside the timer, take the view from the open
    one instead of the queue, or let a `box` landing start the timer - each red."""
    handler, _ = _handler(_page())
    branch = _branch(handler, "stt_result")
    assert "const origin = sttViewsRef.current.shift();" in branch
    assert "dictationLanding(origin, openView())" in branch
    timer = branch[branch.index("if (landing === 'send') {"):]
    timer = timer[:timer.index("}, 500);")]
    assert "pendingSttSendRef.current = setTimeout(" in timer
    check = timer.index("if (!sameView(origin, openView())) return;")
    assert check < timer.index("sendMessageRef.current(undefined, newValue);")
    assert branch.count("setTimeout(") == 1
    # every answer takes its place in the queue, the error too
    assert "sttViewsRef.current.shift();" in _branch(handler, "stt_error")


def test_every_dictation_records_its_view():
    """The view is the one the recording STARTED in: the send follows the pause that ends
    the recording, the WAV conversion and the file read, and a room opened in that time is
    not where the person spoke. MUTATION: push `openView()` at send time, take the view
    after the first await of startRecording, send without pushing it, or a second
    sender - red."""
    src = _component(_page())
    assert src.count("type: 'process_audio'") == 1
    helper = src[src.index("const sendDictationAudio = "):]
    helper = helper[:helper.index("\n    };\n")]
    assert helper.startswith("const sendDictationAudio = (spokenIn: OpenView, ")
    assert "openView()" not in helper
    push = helper.index("sttViewsRef.current.push(spokenIn);")
    assert push < helper.index("sock.send(")
    assert "sock.readyState !== WebSocket.OPEN) return;" in helper
    start = src[src.index("const startRecording = async () => {"):]
    start = start[:start.index("\n    };\n")]
    taken = start.index("const spokenIn = openView();")
    assert taken < start.index("await ")
    # One send for both paths (the WAV conversion and its fallback), through `readAndSend`.
    calls = re.findall(r"sendDictationAudio\(([^,)]*)", src)
    assert calls == ["spokenIn"], calls


def test_a_view_change_cancels_the_pending_dictation_send():
    """MUTATION: drop the room or the chat from the cancel effect's deps, or the call in
    handleSessionSwitch - red."""
    component = _component(_page())
    assert "const openRoomId = roomView?.room.roomId ?? null;" in component
    assert component.count(
        "useEffect(() => { cancelDictationAutoSend(); }, [currentSessionId, openRoomId]);") == 1
    switch = component[component.index("const handleSessionSwitch = (id: string) => {"):]
    assert switch[:300].count("cancelDictationAutoSend();") == 1


def test_a_closed_socket_forgets_what_waited_on_it():
    """The queued first message must not go out into whichever chat is created next.
    MUTATION: drop the call from onclose or the cleanup, or one reset from the helper - red."""
    component = _component(_page())
    helper = component[component.index("const forgetSocketAnswers = () => {"):]
    helper = helper[:helper.index("\n    };\n")]
    for reset in ("pendingSendRef.current = null;", "pendingSessionRequestRef.current = false;",
                  "sttViewsRef.current = [];",
                  # a dictation in flight would otherwise keep the mic and call buttons
                  # disabled until a reload: only stt_result / stt_error reset them
                  "setIsProcessingAudio(false);", "setSttWait(null);"):
        assert reset in helper, reset
    # the queued message's own bubble and the loader go only while still no chat is open,
    # so a real message of the same words in another chat is never taken out
    nochat = helper[helper.index("if (!currentSessionIdRef.current) {"):]
    for reset in ("setMessages(prev =>", "setLoading(false);", "setIsGenerating(false);"):
        assert reset in nochat, reset
    onclose = component[component.index("socket.onclose = () => {"):]
    onclose = onclose[:onclose.index("socket.onerror")]
    assert "forgetSocketAnswers();" in onclose
    end = component.index(SOCKET_DEPS)
    cleanup = component[component.rindex("cancelled = true;", 0, end):end]
    assert "forgetSocketAnswers();" in cleanup
