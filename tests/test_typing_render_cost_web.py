# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A letter in the chat's message box draws the box and nothing else, and drawing the page does
not build the conversation again.

MEASURED BEFORE (scripts/typing_latency_probe.py, a chat whose last eight turns hold 305 tool
cards): 125 ms for each key, whatever stood in the box. Somebody who types ten keys a second is
therefore overtaken by their own keys: after 5 s of writing the letters came 1.1 s late, after
25 s 8.1 s late. The typed text was state of the page, and every render of the page parsed the
markdown of every message again, read the layout once per turn and set every picture up again.

The components are the web's real ones, mounted in node on the small DOM of tests/_web_dom.py.
"""
import re
from pathlib import Path

from _web_dom import run_dom
from _web_source import strip_js_comments

WEB = Path(__file__).resolve().parents[1] / "web"
PAGE = strip_js_comments((WEB / "app" / "page.tsx").read_bytes().decode("utf-8").replace("\r\n", "\n"))

_FIELD = r"""
const icons = {Send: () => null};
const stubs = {'lucide-react': icons};
const store = load('lib/composerStore', stubs);
const {ComposerField, ComposerSendButton} = load('components/chat/ComposerField', stubs);
const asked = [], changed = [];
const ask = (q) => asked.push(q);
const refs = {current: null};
const field = (extra) => h(ComposerField, {inputRef: refs, placeholder: 'Ask anything...', disabled: false,
  askSuggestion: ask, onTextChange: (t) => changed.push(t), onKeyDown: () => {}, ...extra});
const pause = (ms) => act(() => new Promise((r) => setTimeout(r, ms)));
"""


def _between(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]


def test_a_keystroke_renders_only_the_composer():
    """MUTATION: hold the text in the page (`useState` beside the field, or a page selector on
    `s.text`) - red, one page render per key."""
    out = run_dom(_FIELD + r"""
let pages = 0;
const Page = () => { pages += 1; return h('form', null, field(), h(ComposerSendButton, {label: 'Send', disabled: false})); };
const view = await mount(h(Page));
const box = find(view.host, 'textarea'), button = find(view.host, 'button');
const off = 'disabled' in button.attributes;
let text = '';
for (const c of 'twenty keys, no page') { text += c; await type(box, text); }
return {pages, text, shown: box.value, mirror: find(view.host, 'span').textContent, stored: store.composerText(),
        changed: changed.length, off, on: 'disabled' in button.attributes};
""")
    assert out["pages"] == 1, "a key rendered the page"
    assert out["shown"] == out["stored"] == out["mirror"] == out["text"] == "twenty keys, no page"
    assert out["changed"] == 20
    # The mobile send button follows the text by itself.
    assert (out["off"], out["on"]) == (True, False)


def test_page_holds_no_composer_text_state():
    """MUTATION: `const [input, setInput] = useState('')` or the `<textarea` back in page.tsx, or
    a hook of the page on the store's text or suggestion - red."""
    assert not re.search(r"\[(?:input|suggestion), \w+\] = useState", PAGE)
    assert "<textarea" not in PAGE
    assert "setComposerText as setInput" in PAGE
    assert not re.search(r"useComposerStore\((?!\))", PAGE), "the page subscribes to the message box"


def test_an_unsent_message_does_not_wait_for_the_next_person():
    """The page ends while its first message still waits for a chat: the socket's cleanup puts the
    message back into the box, after the box was emptied. The store outlives the page, so the
    next page in the same document showed it. Neither that message nor what stood in the box may
    be there, between the pages or in the next one. The page's own effect and function run here,
    in its order. MUTATIONS: let `setText` write while the box is closed; close with
    the text left in it; `() => setInput('')` in the page again - red."""
    begins = re.search(r"useEffect\([^;]*(?:setInput\(''\)|openComposer)[^;]*;", PAGE).group(0)
    forget = _between(PAGE, "const forgetSocketAnswers = () => {", "sttViewsRef.current = [];") + "};"
    assert PAGE.index(begins) < PAGE.index("const forgetSocketAnswers")
    out = run_dom(_FIELD + r"""
const js = ts.transpileModule(input.begins + input.forget, opts).outputText;
const page = new Function('useEffect', 'useRef', 'setInput', 'openComposer', 'pending', 'on', `
  const pendingSendRef = useRef(pending), pendingSessionRequestRef = useRef(false), currentSessionIdRef = useRef(null);
  const setMessages = () => {}, setLoading = setMessages, setIsGenerating = setMessages;
  ${js}
  useEffect(() => { on.push('open'); return () => { forgetSocketAnswers(); on.push('closed'); }; }, []);`);
const Page = ({pending, on}) => { page(React.useEffect, React.useRef, give, store.openComposer, pending, on);
  return h('div', null, field()); };
const on = [], given = [];
const give = (next) => { if (typeof next === 'function') given.push(next('')); store.setComposerText(next); };
const view = await mount(h(Page, {pending: {text: 'for my chat only'}, on, key: 'alice'}));
await type(find(view.host, 'textarea'), 'half a sentence');
await view.render(null);
const between = store.composerText(), unsent = given.pop();
await view.render(h(Page, {pending: null, on, key: 'bob'}));
const box = find(view.host, 'textarea'), seen = box.value;
await type(box, 'mine');
return {unsent, between, seen, stored: store.composerText(), typed: box.value, on};
""", {"begins": begins, "forget": forget})
    assert out["on"] == ["open", "closed", "open"]
    assert out["unsent"] == "for my chat only", "the socket's cleanup gave nothing back"
    assert out["between"] == "" and out["seen"] == "", "the next person reads the message"
    assert out["stored"] == out["typed"] == "mine", "the next page has no working box"


def test_a_dropped_connection_still_gives_the_message_back():
    """The other end of the same function: the page stays, so the text returns to its box.
    MUTATION: close the box with the socket - red."""
    forget = _between(PAGE, "const forgetSocketAnswers = () => {", "sttViewsRef.current = [];") + "};"
    out = run_dom(_FIELD + r"""
store.openComposer();
const js = ts.transpileModule(input, opts).outputText;
new Function('setInput', 'pendingSendRef', 'pendingSessionRequestRef', 'currentSessionIdRef', 'setMessages',
  'setLoading', 'setIsGenerating', js + '\nforgetSocketAnswers();')(store.setComposerText,
  {current: {text: 'not sent'}}, {current: true}, {current: 'chat-1'}, () => {}, () => {}, () => {});
return store.composerText();
""", forget)
    assert out == "not sent"


def test_a_letter_that_leaves_the_list_as_it_is_sets_no_page_state():
    """The `/` and `@` list: the real handler, cut out of the page. MUTATION: set the list
    unconditionally, ask for the tools with every letter of the word, or compare without the
    description the popup shows - red."""
    handler = _between(PAGE, "const showSuggestionList = (", "const handleSuggestionClick")
    out = run_dom(r"""
const js = ts.transpileModule(input, opts).outputText;
const state = {list: [], kind: null, index: 0}, sets = [], sent = [];
let flows = [{id: 'daily', name: 'Daily', description: 'old'}];
const names = ['suggestionList', 'suggestionType', 'selectedSuggestionIndex', 'setSuggestionList', 'setSuggestionType',
  'setSelectedSuggestionIndex', 'roomView', 'ws', 'WebSocket', 'roomTypingSentRef', 'tNav', 'tools', 'workflows'];
const change = (text) => { sets.length = 0; sent.length = 0;
  new Function(...names, 'text', js + '\nonComposerChange(text);')(state.list, state.kind, state.index,
    (v) => { sets.push('list'); state.list = v; }, (v) => { sets.push('type'); state.kind = v; },
    (v) => { sets.push('index'); state.index = v; }, null, {readyState: 1, send: (t) => sent.push(JSON.parse(t).type)},
    {OPEN: 1}, {current: 0}, (k) => k, [{name: 'read_file', description: ''}, {name: 'web_search', description: ''}],
    flows, text);
  return {sets: [...sets], sent: [...sent], shown: state.list.map((i) => i.name),
          about: state.list.map((i) => i.description)}; };
const steps = ['Ha', 'Hal', 'Hal /', 'Hal /w', 'Hal /we', 'Hal /web/x', 'Hal /web/xy', 'Hal /web/xy ', 'Hal @d', 'Hal @da', 'Hal'].map(change);
change('Hal @d');
flows = [{id: 'daily', name: 'Daily', description: 'new'}];
return [...steps, change('Hal @da')];
""", handler)
    by = dict(zip(("Ha", "Hal", "/", "/w", "/we", "/web/x", "/web/xy", "end", "@d", "@da", "gone",
                   "described"), out))
    assert by["Ha"]["sets"] == by["Hal"]["sets"] == [], "a plain letter set page state"
    assert by["/"]["sent"] == ["get_mcp_servers"] and "read_file" in by["/"]["shown"]
    assert by["/we"]["shown"] == ["web_search"]
    assert by["/web/x"]["shown"] == [] and by["/web/xy"]["sets"] == [], "a typed path set state with every letter"
    assert all(by[k]["sent"] == [] for k in by if k != "/"), "asked again with the next letter"
    assert by["end"]["sets"] == ["list", "type"], "the list did not close"
    assert by["@d"]["shown"] == ["Daily"] and by["@da"]["sets"] == []
    assert by["gone"]["shown"] == []
    assert by["described"]["about"] == ["new"], "the popup kept a description that has changed"


def test_the_ask_waits_for_a_pause():
    """MUTATION: drop the `clearTimeout`, or let a page render start the pause again (a new
    `askSuggestion` on every render) - red."""
    out = run_dom(_FIELD + r"""
const view = await mount(field());
const box = find(view.host, 'textarea');
let text = '';
for (let i = 0; i < 10; i += 1) { text += 'a'; await type(box, text); await pause(40); }
const early = asked.length;
await pause(150); await view.render(field()); await pause(200);
const once = [...asked];
await type(box, 'a'); await pause(350);
return {early, once, one: asked.length};
""")
    assert out == {"early": 0, "once": ["a" * 10], "one": 1}, "asked too early, too often, or for one letter"
    # The page's own function is the same one until the connection changes.
    assert re.search(r"const askSuggestion = useMemo\([^;]*, \[ws, status\]\);", PAGE)


def test_a_stale_suggestion_is_dropped():
    """MUTATION: drop the comparison in `offerSuggestion` - red. An answer without `text` belongs
    to no text we know."""
    out = run_dom(_FIELD + r"""
const view = await mount(field());
const box = find(view.host, 'textarea');
const ghost = () => box.parentNode.childNodes[0].textContent;
const answer = (q, s) => act(async () => { store.useComposerStore.getState().offerSuggestion(q, s); });
const seen = {};
await type(box, 'gut'); await answer('gu', 'STALE'); seen.stale = ghost();
await answer(undefined, 'NAMELESS'); seen.nameless = ghost();
await answer('gut', 'en'); seen.fits = ghost();
await type(box, 'gute'); seen.typedOn = ghost();
await type(box, 'gut'); await answer('gut', 'en'); await act(async () => store.setComposerText('')); seen.sent = ghost();
return seen;
""")
    assert out == {"stale": "gut", "nameless": "gut", "fits": "guten", "typedOn": "gute", "sent": ""}
    branch = _between(PAGE, "data.type === 'autosuggest_result'", "else if (")
    assert re.sub(r"\s+", " ", branch).count("offerSuggestion(data.text, data.suggestion || '')") == 1
    assert "set" not in branch.replace("offerSuggestion", ""), "an answer sets page state"


def test_only_the_last_words_are_asked_for():
    """MUTATION: send the whole text - red. An answer for the end still fits the whole text."""
    out = run_dom(_FIELD + r"""
const q = store.suggestionQuery;
const long = 'wort '.repeat(1000) + 'zum Schluss';
store.setComposerText(long);
store.useComposerStore.getState().offerSuggestion(q(long), 'x');
return {short: q('kurz'), long: q(long), one: q('a'.repeat(500)), fits: store.useComposerStore.getState().suggestion};
""")
    assert out["short"] == "kurz" and out["fits"] == "x" and out["one"] == ""
    assert len(out["long"]) <= 200 and out["long"].endswith(" zum Schluss")


def test_chat_markdown_parses_once_per_content():
    """MUTATION: drop the `memo`, or build the components in the render - red."""
    out = run_dom(r"""
let renders = 0; const seen = new Set();
const {ChatMarkdown} = load('components/chat/ChatMarkdown', {'@/components/Markdown': {
  Markdown: ({children, components}) => { renders += 1; seen.add(components); return h('p', null, children); }}});
const page = (n, text) => h('div', {title: String(n)}, h(ChatMarkdown, null, text), h(ChatMarkdown, {dark: true}, 'a\nb'));
const view = await mount(page(0, 'one'));
for (let i = 1; i <= 10; i += 1) await view.render(page(i, 'one'));
const same = renders;
await view.render(page(11, 'two'));
return {same, changed: renders, components: seen.size, text: view.host.textContent};
""")
    assert out == {"same": 2, "changed": 3, "components": 2, "text": "twoa  \nb"}


_TIMELINE = r"""
const {TurnActionsTimeline} = load('components/TurnActionsTimeline', {
  'next-intl': {useTranslations: () => (k) => k}, 'lucide-react': {ChevronRight: () => null},
  '@/components/AgentAvatar': {AgentAvatar: () => null}, '@/hooks/useIsMobile': {useIsMobile: () => false},
  '@/lib/utils': {cn: (...c) => c.filter(Boolean).join(' ')}});
const steps = (n) => Array.from({length: n}, (_, i) => ({key: 's' + i, kind: 'tool', state: 'done', node: null}));
const turn = (n, extra) => h(TurnActionsTimeline, {actions: steps(n), avatarMode: 'idle', isLive: true, expanded: true,
  onToggle: () => {}, ...extra});
"""


def test_the_timeline_reads_the_layout_only_when_its_steps_change():
    """MUTATION: `useLayoutEffect(reflow)` without its list - red. MUTATION: drop
    `actions.length` from it - red (a finished turn's rail would not grow). MUTATION: empty the
    list of `reflow` itself - red (an opened rail keeps the height of the closed one, the avatar
    stays at the step that is done)."""
    out = run_dom(_TIMELINE + r"""
const view = await mount(turn(3));
const mounted = counters.rects;
for (let i = 0; i < 10; i += 1) await view.render(turn(3));
const same = counters.rects;
await view.render(turn(4));
const grown = counters.rects;
await view.render(turn(4, {isLive: false})); const ended = counters.rects;
await view.render(turn(5, {isLive: false}));
const more = counters.rects - ended > 0;
// The rail and the avatar, on a layout where every step lies 40 px below the one before it.
const lay = (node) => { node.childNodes.forEach(lay);
  if ((node.attributes || {}).class !== 'relative') return;
  const top = node.parentNode.childNodes.indexOf(node) * 40;
  node.offsetTop = top; node.getBoundingClientRect = () => ({left: 0, top, width: 100, height: 30}); };
const live = (pending, extra) => turn(3, {actions: steps(3).map((s, i) => (i === pending ? {...s, state: 'pending'} : s)), ...extra});
const walk = await mount(live(0, {expanded: false}));
lay(walk.host);
const row = walk.host.childNodes[0].childNodes[0], avatar = row.childNodes[0];
const rails = (node) => [node, ...node.childNodes.flatMap(rails)];
const rail = rails(walk.host).find((n) => ((n.attributes || {}).class || '').includes('w-[2px]'));
const at = () => [rail.style.height, avatar.style.transform];
const closed = at();
await walk.render(live(0)); const opened = at();
await walk.render(live(2)); const moved = at();
await walk.render(live(2, {expanded: false})); const folded = at();
return {mounted: mounted > 0, idle: same - mounted, grown: grown - same > 0, more, closed, opened, moved, folded};
""")
    assert out.pop("idle") == 0 and out.pop("mounted") and out.pop("grown") and out.pop("more")
    assert out == {"closed": ["0px", "translateY(0)"], "opened": ["80px", "translateY(1px)"],
                   "moved": ["80px", "translateY(81px)"], "folded": ["0px", "translateY(0)"]}


def test_chat_image_is_not_remounted():
    """MUTATION: declare ChatImage inside a component - red."""
    out = run_dom(r"""
const {ChatImage} = load('components/chat/ChatImage');
const page = (n) => h('div', {title: String(n)}, h(ChatImage, {src: '/api/file?path=a.png', alt: 'a'}));
const view = await mount(page(0));
const img = find(view.host, 'img');
for (let i = 1; i <= 5; i += 1) await view.render(page(i));
return {same: find(view.host, 'img') === img, src: img.attributes.src};
""")
    assert out == {"same": True, "src": "/api/file?path=a.png"}


def test_chat_image_shows_a_new_picture_that_cannot_be_converted():
    """The blob address of the picture before is gone by then. MUTATION: set the address only
    after the conversion - red."""
    out = run_dom(r"""
const {ChatImage} = load('components/chat/ChatImage');
const gone = [];
URL.createObjectURL = () => 'blob:first'; URL.revokeObjectURL = (u) => gone.push(u);
global.fetch = async (u) => { if (u.endsWith('BAD')) throw new Error('no picture'); return {blob: async () => ({})}; };
const settle = () => act(() => new Promise((r) => setTimeout(r, 5)));
const view = await mount(h(ChatImage, {src: 'data:image/png,ONE', alt: 'a'}));
await settle();
const img = find(view.host, 'img'), first = img.attributes.src;
await view.render(h(ChatImage, {src: 'data:image/png,BAD', alt: 'a'}));
await settle();
return {first, gone, now: img.attributes.src};
""")
    assert out == {"first": "blob:first", "gone": ["blob:first"], "now": "data:image/png,BAD"}


def test_the_page_defines_no_component_in_its_body():
    """A component defined in the page's body is a new one on every render: what it drew is taken
    down and set up again. MUTATION: `const ChatImage = (...) => {` back in the page - red."""
    body = PAGE[PAGE.index("function VAFDashboardContent("):]
    inner = re.findall(r"^    (?:const|function) ([A-Z][a-z]\w*)\s*(?:=\s*(?:\(|function)|\()", body, flags=re.M)
    assert not [name for name in inner if f"<{name}" in body], inner


def test_the_conversation_is_built_from_what_it_shows():
    """MUTATION: build the rows in the page's markup again, or give the memo no list - red. The
    list itself is what react-hooks/exhaustive-deps checks."""
    memo = _between(PAGE, "const transcript = useMemo(() => {", "if (authChecking)")
    assert "visibleMessages.map(" in memo and PAGE.count("{transcript}") == 1
    names = re.split(r"[,\s]+", memo[memo.rindex("}, [") + 4:memo.rindex("]")].strip(" ,\n"))
    assert "messages" in names and "tokenStats" not in names and "volume" not in names
    # A handler of the page is a new function on every render; the rows get the lasting ones.
    for made in ("handleSpeak", "handleStopSpeech", "openSubAgentWindow", "closeSubAgentWindow",
                 "preserveChatScroll", "sendMessage"):
        assert f"useLatestCallback({made})" in PAGE and made not in names
        assert not re.search(rf"\b{made}\b", memo), made


def test_a_lasting_handler_runs_its_newest_version():
    """MUTATION: keep the first function - red; return a new function - red."""
    out = run_dom(r"""
const {useLatestCallback} = load('hooks/useLatestCallback');
const got = [];
const Page = ({n}) => { got.push(useLatestCallback((x) => n + x)); return null; };
const view = await mount(h(Page, {n: 1}));
await view.render(h(Page, {n: 10}));
return {same: got[0] === got[got.length - 1], value: got[0](5)};
""")
    assert out == {"same": True, "value": 15}
