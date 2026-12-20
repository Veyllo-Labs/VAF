# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Keyboard focus in the web UI's dialogs (web/lib/dialogFocus.ts, web/hooks/useDialogFocus.ts).

`aria-modal="true"` tells assistive technology that focus is held inside a dialog, so an
overlay claims it only together with the shared primitive: focus moves in on open, Tab and
Shift+Tab stay inside, focus moved outside comes back, and closing gives it back. Two rules
keep it from fighting: DOM nesting decides which registered dialog owns the keyboard, and a
dialog it does not own (registered or not) is never pulled from or wrapped.

The primitive runs in headless Chromium with real key presses (the app's TypeScript
transpiles it; skipped without node, Playwright or a browser). Where each overlay uses it,
and the dialog titles that name them, are pinned at the source and run everywhere.
"""
import json
import os
import random
import re
from pathlib import Path

import pytest

from test_live_view_web import _between, _launch_chromium, _transpiled

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
LIB = WEB / "lib" / "dialogFocus.ts"
HOOK = WEB / "hooks" / "useDialogFocus.ts"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")

# The overlays that carry `role="dialog"` and are named by their title (Settings, the editors,
# the wizards, the automation form), and the ones that already claimed `aria-modal`.
_THIRTEEN = ("components/SettingsModal.tsx", "components/CreateAutomationPopup.tsx",
             "components/SoulWizard.tsx", "components/settings/McpServerEditor.tsx",
             "components/settings/CustomToolEditor.tsx", "components/settings/SkillsEditor.tsx",
             "components/settings/WorkflowCreator.tsx",
             "components/connections/CalendarSetupWizard.tsx",
             "components/connections/GitHubSetupWizard.tsx",
             "components/connections/DiscordSetupWizard.tsx",
             "components/connections/TelegramSetupWizard.tsx",
             "components/connections/CloudSetupWizard.tsx",
             "components/connections/WhatsAppSetupWizard.tsx")
_ALREADY_MODAL = ("components/ui/ConfirmDialog.tsx", "components/ui/PickerDialog.tsx",
                  "components/connections/SetupWizardShell.tsx", "components/AnnouncementModal.tsx",
                  "app/page.tsx", "components/SpreadsheetViewer.tsx")


# ── the primitive in a real browser ────────────────────────────────────────────────────────

_LOAD = """([js, wrap]) => {
    if (wrap) {
        window.__listeners = {keydown: 0, focusin: 0};
        const add = document.addEventListener.bind(document);
        const remove = document.removeEventListener.bind(document);
        document.addEventListener = (type, fn, opts) => {
            if (type in window.__listeners) window.__listeners[type] += 1;
            return add(type, fn, opts);
        };
        document.removeEventListener = (type, fn, opts) => {
            if (type in window.__listeners) window.__listeners[type] -= 1;
            return remove(type, fn, opts);
        };
    }
    const mod = {exports: {}};
    new Function('module', 'exports', 'require', js)(mod, mod.exports, () => ({}));
    window.df = mod.exports;
    window.$ = (id) => document.getElementById(id);
    window.at = () => (document.activeElement && document.activeElement.id) || document.activeElement.tagName;
}"""


@pytest.fixture(scope="module")
def browser_page():
    js = _transpiled(LIB)
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        browser = _launch_chromium(pw)
        try:
            page = browser.new_page()

            def fresh(html, wrap=False):
                page.goto("about:blank")
                page.set_content("<!doctype html><html><body>" + html + "</body></html>")
                page.evaluate(_LOAD, [js, wrap])
                return page
            yield fresh
        finally:
            browser.close()


def _do(page, code):
    """Run statements in the page. Wrapped in a function on purpose: Playwright calls a
    script's completion value when it is a function, which would unregister a dialog the
    moment `window.off = df.registerDialog(...)` stored it."""
    page.evaluate("() => { " + code + " }")


def _keys(page, *presses):
    """Press each key and return where focus is after each."""
    out = []
    for key in presses:
        page.keyboard.press(key)
        out.append(page.evaluate("at()"))
    return out


_ONE = ("<button id='opener'>o</button>"
        "<div id='d' role='dialog' tabindex='-1'><button id='a'>a</button><input id='b'>"
        "<textarea id='c'></textarea></div><button id='after'>z</button>")


def test_dialog_focus_in_a_real_browser(browser_page):
    """Every clause, with real key presses: focus moves in (to the container, or to
    `initialFocus`, never away from a field already focused inside); Tab and Shift+Tab wrap
    and never leave (a textarea included); focus moved outside comes back to where it was
    inside; Tab a handler already took is left alone; an unregistered other dialog is neither
    pulled from nor wrapped; nested dialogs give the keyboard to the inner one whatever the
    registration order; closing gives focus back to the opener, or to `returnFocus` when the
    opener left the DOM, and takes nothing that is somewhere else.
    MUTATIONS: drop the wrap at the last element - red; owner by registration order only - red;
    drop the "another dialog" exception - red; skip the `defaultPrevented` check - red;
    restore to the opener only - red; restore unconditionally - red."""
    page = browser_page(_ONE)
    _do(page, "$('opener').focus(); window.off = df.registerDialog($('d'));")
    assert page.evaluate("at()") == "d"
    assert _keys(page, "Tab", "Tab", "Tab", "Tab") == ["a", "b", "c", "a"]
    assert _keys(page, "Shift+Tab", "Shift+Tab") == ["c", "b"]
    _do(page, "$('d').focus()")
    assert _keys(page, "Shift+Tab") == ["c"]
    _do(page, "$('b').focus(); $('after').focus()")
    assert page.evaluate("at()") == "b", "focus moved outside comes back to where it was"
    _do(page, "off()")
    assert page.evaluate("at()") == "opener", "closing gives focus back to what opened the dialog"

    # Moving in respects a field already focused, and `initialFocus`.
    page = browser_page(_ONE)
    _do(page, "$('b').focus(); window.off = df.registerDialog($('d'), {initialFocus: $('c')})")
    assert page.evaluate("at()") == "b"
    _do(page, "off(); $('opener').focus(); window.off = df.registerDialog($('d'), {initialFocus: () => $('c')})")
    assert page.evaluate("at()") == "c"
    _do(page, "off()")

    # A handler that takes Tab itself (the grid, the code editor) keeps it.
    page = browser_page("<div id='d' role='dialog' tabindex='-1'><button id='a'>a</button>"
                        "<div id='grid' tabindex='0'>g</div></div><button id='after'>z</button>")
    _do(page, "$('grid').addEventListener('keydown', e => { if (e.key === 'Tab') e.preventDefault(); });"
                  "window.off = df.registerDialog($('d')); $('grid').focus();")
    assert _keys(page, "Tab", "Tab") == ["grid", "grid"]
    _do(page, "off()")

    # Another dialog: never pulled from, never wrapped; and closing takes nothing from it.
    page = browser_page("<button id='opener'>o</button>"
                        "<div id='d' role='dialog' tabindex='-1'><button id='a'>a</button></div>"
                        "<div id='o' role='dialog'><button id='o1'>1</button><button id='o2'>2</button></div>"
                        "<button id='out'>z</button>")
    _do(page, "$('opener').focus(); window.off = df.registerDialog($('d')); $('o1').focus()")
    assert page.evaluate("at()") == "o1"
    assert _keys(page, "Tab") == ["o2"]
    _do(page, "$('out').focus()")
    assert page.evaluate("at()") == "d"
    _do(page, "$('o1').focus(); off()")
    assert page.evaluate("at()") == "o1"

    # Nested: the inner one owns the keyboard, also when the outer one registers last.
    page = browser_page("<div id='outer' role='dialog' tabindex='-1'><button id='x1'>x</button>"
                        "<div id='inner' role='dialog' tabindex='-1'><button id='i1'>1</button>"
                        "<button id='i2'>2</button></div><button id='x2'>y</button></div>"
                        "<button id='out'>z</button>")
    _do(page, "window.offInner = df.registerDialog($('inner')); window.offOuter = df.registerDialog($('outer'));")
    assert page.evaluate("at()") == "inner"
    assert _keys(page, "Tab", "Tab", "Tab") == ["i1", "i2", "i1"]
    assert _keys(page, "Shift+Tab") == ["i2"]
    _do(page, "$('x1').focus()")
    assert page.evaluate("at()") == "i2", "the outer dialog is not another dialog for the inner one"
    _do(page, "offInner()")
    # The outer one owns the keyboard now: focus was inside the inner one and nothing opened
    # it, so it goes to the outer container, and Tab runs through the outer one.
    assert _keys(page, "Tab", "Tab", "Tab", "Tab", "Tab") == ["x1", "i1", "i2", "x2", "x1"]
    _do(page, "offOuter()")

    # The opener left the DOM: `returnFocus` takes it.
    page = browser_page(_ONE + "<span id='slot'></span>")
    _do(page, "$('opener').focus(); window.off = df.registerDialog($('d'), {returnFocus: () => $('toggle')});"
                  "$('opener').remove(); const t = document.createElement('button'); t.id = 'toggle';"
                  "t.textContent = 't'; $('slot').appendChild(t); $('d').remove(); off();")
    assert page.evaluate("at()") == "toggle"

    # Nothing to reach inside: focus stays on the container.
    page = browser_page("<button id='opener'>o</button><div id='d' role='dialog' tabindex='-1'>text</div>")
    _do(page, "$('opener').focus(); window.off = df.registerDialog($('d'))")
    assert _keys(page, "Tab", "Shift+Tab") == ["d", "d"]
    _do(page, "off()")


def test_focus_moved_in_before_registering_still_finds_the_opener(browser_page):
    """A dialog whose own effect focuses a field before the hook registers it (the custom tool
    editor's name field, opened from Settings): the opener is what held focus before that move,
    as the dialog around it saw it, and closing gives focus back there, not to the container
    around it. Without a dialog around it nothing saw the move; then focus stays where the
    close leaves it. MUTATION: take the focused field as the opener - red; keep the outer
    dialog's place on the removed field - red."""
    page = browser_page("<div id='outer' role='dialog' tabindex='-1'><button id='other'>x</button>"
                        "<button id='open'>new tool</button><div id='slot'></div></div>")
    _do(page, "window.offOuter = df.registerDialog($('outer')); $('other').focus(); $('open').focus();"
              "const ed = document.createElement('div'); ed.id = 'editor'; ed.setAttribute('role', 'dialog');"
              "ed.tabIndex = -1; ed.innerHTML = \"<input id='name'><button id='save'>s</button>\";"
              "$('slot').appendChild(ed); $('name').focus();"
              "window.offEditor = df.registerDialog(ed);")
    assert page.evaluate("at()") == "name"
    assert _keys(page, "Tab", "Tab") == ["save", "name"]
    _do(page, "$('editor').remove(); offEditor();")
    assert page.evaluate("at()") == "open"
    _do(page, "offOuter()")

    # Closed while focus is in another dialog: nothing is given back, and the outer dialog's
    # place to come back to is the opener, not the field that left with the editor.
    page = browser_page("<div id='outer' role='dialog' tabindex='-1'><button id='open'>new tool</button>"
                        "<div id='slot'></div></div><div role='dialog'><button id='o1'>1</button></div>"
                        "<button id='out'>z</button>")
    _do(page, "window.offOuter = df.registerDialog($('outer')); $('open').focus();"
              "const ed = document.createElement('div'); ed.id = 'editor'; ed.setAttribute('role', 'dialog');"
              "ed.tabIndex = -1; ed.innerHTML = \"<input id='name'>\"; $('slot').appendChild(ed);"
              "$('name').focus(); window.offEditor = df.registerDialog(ed);")
    _do(page, "$('o1').focus(); $('editor').remove(); offEditor();")
    assert page.evaluate("at()") == "o1"
    _do(page, "$('out').focus()")
    assert page.evaluate("at()") == "open"
    _do(page, "offOuter()")


_NEST = ("const add = (parent, id, html) => { const d = document.createElement('div'); d.id = id;"
         " d.setAttribute('role', 'dialog'); d.tabIndex = -1; d.innerHTML = html; parent.appendChild(d); return d; };")


def test_three_dialogs_that_focus_before_registering_give_focus_back_in_turn(browser_page):
    """Settings opens an editor, the editor opens a confirmation, each focusing its first field
    before it registers: the field each one found focused is its own place, so closing the
    innermost gives focus back to the middle one's field, not to its container. MUTATION: do
    not seed the new dialog's place with the field already focused inside it - red; seed it
    also with focus inside a nested dialog registered first - red (the nested case of
    test_dialog_focus_in_a_real_browser)."""
    page = browser_page("<div id='a' role='dialog' tabindex='-1'><button id='openB'>b</button></div>")
    _do(page, _NEST + "window.offA = df.registerDialog($('a')); $('openB').focus();"
                      "const b = add($('a'), 'b', \"<input id='bf'><button id='openC'>c</button>\");"
                      "$('bf').focus(); window.offB = df.registerDialog(b);"
                      "const c = add(b, 'c', \"<input id='cf'>\"); $('cf').focus(); window.offC = df.registerDialog(c);")
    assert page.evaluate("at()") == "cf"
    _do(page, "$('c').remove(); offC();")
    assert page.evaluate("at()") == "bf"
    _do(page, "$('b').remove(); offB();")
    assert page.evaluate("at()") == "openB"
    _do(page, "offA()")


def test_an_opener_that_left_the_page_is_passed_over(browser_page):
    """The newest element the outer dialog saw focused left the page before the editor
    registered (a button rendered anew): the opener is the newest one still in the page.
    MUTATION: drop the `isConnected` filter of the trail lookup - red."""
    page = browser_page("<div id='a' role='dialog' tabindex='-1'><button id='x'>x</button>"
                        "<button id='open'>new</button><div id='slot'></div></div>")
    _do(page, _NEST + "window.offA = df.registerDialog($('a')); $('x').focus(); $('open').focus();"
                      "$('open').remove(); const ed = add($('slot'), 'editor', \"<input id='name'>\");"
                      "$('name').focus(); window.offEd = df.registerDialog(ed);")
    _do(page, "$('editor').remove(); offEd();")
    assert page.evaluate("at()") == "x"
    _do(page, "offA()")


def test_a_dialog_that_mounts_with_its_child_open_keeps_the_opener(browser_page):
    """The outer dialog mounts with a child already open, so the child registers first and
    records the opener outside: the opener moves to the outermost dialog. Closing the child
    keeps focus inside the outer one, closing the outer one gives it back; also three deep.
    MUTATION: leave the opener with the child - red; copy it to the outer one without clearing
    it on the child (focus flashes outside before it is pulled back) - red."""
    page = browser_page("<button id='opener'>o</button><div id='outer' role='dialog' tabindex='-1'>"
                        "<button id='ob'>b</button><div id='child' role='dialog' tabindex='-1'>"
                        "<button id='cb'>c</button><div id='grand' role='dialog' tabindex='-1'>"
                        "<button id='gb'>g</button></div></div></div>")
    _do(page, "$('opener').focus(); window.offGrand = df.registerDialog($('grand'));"
              "window.offChild = df.registerDialog($('child')); window.offOuter = df.registerDialog($('outer'));"
              "window.__outside = 0; $('opener').addEventListener('focus', () => { window.__outside += 1; });")
    assert page.evaluate("at()") == "grand"
    _do(page, "$('grand').remove(); offGrand();")
    assert page.evaluate("at()") == "child"
    _do(page, "$('child').remove(); offChild();")
    assert page.evaluate("at()") == "outer"
    # The inner ones gave their opener away: closing them never sent focus outside first.
    assert page.evaluate("window.__outside") == 0
    _do(page, "$('outer').remove(); offOuter();")
    assert page.evaluate("at()") == "opener"


def test_a_target_that_refuses_focus_falls_back(browser_page):
    """A remembered place that was disabled since (the automation form's submit button while
    it sends), a disabled `initialFocus` and a disabled `returnFocus` refuse focus while still in
    the page: focus goes to the next candidate, never stays outside. MUTATIONS: trust a
    connected place - red; trust a connected `initialFocus` - red; stop at a connected
    `returnFocus` - red."""
    page = browser_page("<div id='d' role='dialog' tabindex='-1'><input id='f'><button id='sub'>s</button></div>"
                        "<textarea id='composer'></textarea>")
    _do(page, "window.off = df.registerDialog($('d')); $('sub').focus(); $('sub').disabled = true;"
              "$('composer').focus();")
    assert page.evaluate("at()") == "d", "focus pulled back lands in the dialog, not on the composer"
    _do(page, "off()")
    page = browser_page("<button id='o'>o</button><div id='d' role='dialog' tabindex='-1'>"
                        "<button id='x' disabled>x</button><button id='y'>y</button></div><button id='t' disabled>t</button>")
    _do(page, "$('o').focus(); window.off = df.registerDialog($('d'), {initialFocus: $('x'), returnFocus: $('t')})")
    assert page.evaluate("at()") == "d"
    _do(page, "$('y').focus(); $('d').remove(); off();")
    assert page.evaluate("at()") == "o"


def test_a_confirmation_over_a_dialog_owns_the_keyboard(browser_page):
    """A confirmation registered over a dialog beside it (the chat deletion over the
    sub-agent palette; a confirmation in Settings over the MCP editor, with the stacking on
    its wrapper) owns the keyboard because it registered last, whatever the z-index: it gets
    the first focus, Tab stays in it, and closing it gives focus back into the dialog
    underneath. An unregistered overlay would lose its focus to the dialog underneath, which
    is why the chat deletion registers."""
    page = browser_page("<div id='pal' role='dialog' tabindex='-1' style='position:fixed;z-index:85'>"
                        "<button id='p1'>p</button></div><div id='wrap' style='position:fixed;z-index:90'></div>")
    _do(page, "df.registerDialog($('pal')); $('p1').focus();"
              "$('wrap').innerHTML = \"<div id='cf' role='dialog' tabindex='-1'><button id='keep'>k</button>"
              "<button id='del'>d</button></div>\"; window.off = df.registerDialog($('cf'), {initialFocus: $('keep')});")
    assert page.evaluate("at()") == "keep"
    assert _keys(page, "Tab", "Tab", "Shift+Tab") == ["del", "keep", "del"]
    _do(page, "$('cf').remove(); off();")
    assert page.evaluate("at()") == "p1"
    page = browser_page("<div id='pal' role='dialog' tabindex='-1'><button id='p1'>p</button></div>"
                        "<div id='conf'><button id='keep'>k</button></div>")
    _do(page, "df.registerDialog($('pal')); $('keep').focus();")
    assert page.evaluate("at()") == "pal", "the control: an unregistered overlay loses its focus"


_REACT_APP = r"""
const h = React.createElement;
function App() {
  const [expanded, setExpanded] = React.useState(false);
  const [editing, setEditing] = React.useState(false);
  const [col, setCol] = React.useState(0);
  const fs = React.useRef(null), toggle = React.useRef(null), grid = React.useRef(null);
  useDialogFocus(fs, expanded, { returnFocus: toggle });
  const btn = h('button', { id: expanded ? 'toggle-fs' : 'toggle-inline', ref: toggle, onClick: () => setExpanded(v => !v) }, 't');
  if (!expanded) return h('div', null, btn);
  // The viewer's two handlers, reduced: the grid takes the arrows and not Tab
  // (gridKeyCommand); the cell editor stops its event and commits and moves on Tab
  // (onEditKeyDown, editKeyCommand).
  const onGrid = (e) => { if (e.key.startsWith('Arrow')) { e.preventDefault(); setCol(c => c + 1); } };
  const onEdit = (e) => {
    e.stopPropagation();
    if (e.key === 'Tab') { e.preventDefault(); window.__commits += 1; setEditing(false); grid.current.focus(); setCol(c => c + 1); }
  };
  return h('div', null, ReactDOM.createPortal(
    h('div', { id: 'fs', ref: fs, role: 'dialog', 'aria-modal': 'true', tabIndex: -1 },
      btn, h('div', { id: 'grid', ref: grid, tabIndex: 0, onKeyDown: onGrid, 'data-col': col }, 'grid'),
      editing ? h('textarea', { id: 'cell', onKeyDown: onEdit, autoFocus: true }) : null,
      h('button', { id: 'edit', onClick: () => setEditing(true) }, 'e')), document.body));
}
window.__commits = 0;
ReactDOM.createRoot(document.getElementById('root')).render(h(App));
"""


def test_the_spreadsheet_full_screen_keeps_its_keys_and_finds_the_new_toggle(browser_page):
    """The real hook under the real React (the app's own copy) with the viewer's handlers
    reduced to their key logic: in full screen the grid keeps its arrows and lets Tab move
    focus, the cell editor's Tab commits and moves exactly once with focus back on the grid,
    and leaving gives focus to the inline toggle, a node rendered anew (the hook reads
    `returnFocus` when the dialog closes, after React attached it). MUTATION: read
    `returnFocus` when the dialog opens - red."""
    umd = WEB / "node_modules" / "react" / "umd" / "react.development.js"
    if not umd.is_file():
        pytest.skip("web/node_modules/react has no UMD build")
    page = browser_page("<div id='root'></div>")
    page.add_script_tag(path=str(umd))
    page.add_script_tag(path=str(WEB / "node_modules" / "react-dom" / "umd" / "react-dom.development.js"))
    page.evaluate("""(hook) => {
        const m = {exports: {}};
        new Function('module', 'exports', 'require', hook)(m, m.exports, (n) => n === 'react' ? window.React : window.df);
        window.useDialogFocus = m.exports.useDialogFocus;
    }""", _transpiled(HOOK))
    page.add_script_tag(content=_REACT_APP)
    col = lambda: page.evaluate("document.getElementById('grid').dataset.col")
    page.click("#toggle-inline")
    assert page.evaluate("at()") == "fs"
    page.focus("#grid")
    page.keyboard.press("ArrowRight")
    assert (page.evaluate("at()"), col()) == ("grid", "1")
    page.keyboard.press("Tab")
    assert (page.evaluate("at()"), col()) == ("edit", "1")
    page.click("#edit")
    assert page.evaluate("at()") == "cell"
    page.keyboard.press("Tab")
    assert (page.evaluate("at()"), col(), page.evaluate("window.__commits")) == ("grid", "2", 1)
    page.click("#toggle-fs")
    assert page.evaluate("at()") == "toggle-inline"


def test_listeners_exist_only_while_a_dialog_is_registered(browser_page):
    """With no dialog registered the document carries neither listener; two dialogs share
    one of each. MUTATION: never unbind - red."""
    page = browser_page(_ONE, wrap=True)
    counts = page.evaluate("""() => {
        const seen = [JSON.stringify(window.__listeners)];
        const one = df.registerDialog($('d'));
        seen.push(JSON.stringify(window.__listeners));
        const two = df.registerDialog($('a'));
        seen.push(JSON.stringify(window.__listeners));
        one();
        seen.push(JSON.stringify(window.__listeners));
        two();
        two();
        seen.push(JSON.stringify(window.__listeners));
        return seen.map(s => JSON.parse(s));
    }""")
    none, once = {"keydown": 0, "focusin": 0}, {"keydown": 1, "focusin": 1}
    assert counts == [none, once, once, once, none]


# The fuzz builds random pages of up to four dialogs (nested and side by side, registered or
# not, registered in random order) with up to five buttons each, and checks after every step
# that focus is inside the owner, or inside another dialog it was allowed to be in.
_FUZZ_JS = """([spec]) => {
    document.body.innerHTML = '';
    const lead = document.createElement('button'); lead.id = 'lead'; lead.textContent = 'l';
    document.body.appendChild(lead);
    const els = [];
    spec.dialogs.forEach((d, i) => {
        const el = document.createElement('div');
        el.id = 'd' + i; el.setAttribute('role', 'dialog'); el.tabIndex = -1;
        for (let k = 0; k < d.buttons; k++) {
            const b = document.createElement('button'); b.id = `d${i}b${k}`; b.textContent = 'b';
            el.appendChild(b);
        }
        const parent = d.parent === null ? document.body : els[d.parent];
        // Nested ones may come before their parent's buttons; the page keeps a button first
        // and last, so Tab never leaves the document from another dialog.
        if (d.first && d.parent !== null && parent.firstChild) parent.insertBefore(el, parent.firstChild);
        else parent.appendChild(el);
        if (d.parent === null) {
            const gap = document.createElement('button'); gap.id = 'gap' + i; gap.textContent = 'g';
            document.body.appendChild(gap);
        }
        els.push(el);
    });
    const tail = document.createElement('button'); tail.id = 'tail'; tail.textContent = 't';
    document.body.appendChild(tail);
    window.__order = spec.order;
    window.__offs = spec.order.map(i => df.registerDialog(els[i]));
    window.__targets = Array.from(document.querySelectorAll('button')).map(b => b.id);
    return window.__targets;
}"""

_CLASSIFY_JS = """() => {
    const regs = window.__order.map(i => document.getElementById('d' + i));
    let owner = null, best = -1;
    regs.forEach((el, n) => {
        if (regs.some(o => o !== el && el.contains(o))) return;
        if (n > best) { best = n; owner = el; }
    });
    const a = document.activeElement;
    if (owner && a && owner.contains(a)) return 'owner';
    const d = a && a.closest ? a.closest('[role="dialog"]') : null;
    if (d && owner && !(d === owner || owner.contains(d) || d.contains(owner))) return 'other';
    return 'outside:' + ((a && a.id) || (a && a.tagName));
}"""


def _fuzz(page, seed, trees, steps):
    rng = random.Random(seed)
    mismatches = []
    for tree in range(trees):
        dialogs = []
        for i in range(rng.randint(1, 4)):
            parent = None if i == 0 or rng.random() < 0.5 else rng.randrange(i)
            dialogs.append({"parent": parent, "buttons": rng.randint(0, 5), "first": rng.random() < 0.3,
                            "registered": rng.random() < 0.7})
        if not any(d["registered"] for d in dialogs):
            dialogs[rng.randrange(len(dialogs))]["registered"] = True
        order = [i for i, d in enumerate(dialogs) if d["registered"]]
        rng.shuffle(order)
        targets = page.evaluate(_FUZZ_JS, [{"dialogs": dialogs, "order": order}])
        where = page.evaluate(_CLASSIFY_JS)
        if where != "owner":
            mismatches.append((tree, -1, "open", where, dialogs, order))
        for step in range(steps):
            kind = rng.choice(["Tab", "Shift+Tab", "focus"])
            target = rng.choice(targets) if kind == "focus" else None
            before = where
            if target is None:
                page.keyboard.press(kind)
            else:
                page.evaluate("id => document.getElementById(id).focus()", target)
            where = page.evaluate(_CLASSIFY_JS)
            allowed = where == "owner" or (where == "other" and (before == "other" or target is not None))
            if not allowed:
                mismatches.append((tree, step, kind, target, before, where, dialogs, order))
        page.evaluate("window.__offs.forEach(off => off())")
    return mismatches


def test_the_focus_owner_holds_under_fuzz(browser_page):
    """Seeded: 40 random pages, 20 steps each (Tab, Shift+Tab, a programmatic focus anywhere).
    The larger run (VAF_DIALOG_FOCUS_FUZZ_TREES) is made outside the suite."""
    page = browser_page("")
    trees = int(os.environ.get("VAF_DIALOG_FOCUS_FUZZ_TREES", "40"))
    assert _fuzz(page, 679, trees, 20) == []


# ── where it is used ───────────────────────────────────────────────────────────────────────

def _opening_tag(src, index):
    """The JSX opening tag around `index`: from the `<` before it to its closing `>`, braces
    and strings skipped (an attribute may hold `=>`)."""
    start = src.rindex("<", 0, index)
    depth, quote, i = 0, None, start + 1
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ">" and depth == 0:
            return src[start:i + 1]
        i += 1
    raise AssertionError("unterminated tag")


def test_every_dialog_holds_its_focus():
    """The thirteen overlays and the six that claimed `aria-modal` already: each `role="dialog"`
    element carries `aria-modal="true"`, `tabIndex={-1}` and the ref it hands to
    `useDialogFocus`. Anywhere in web/, a file that claims `aria-modal="true"` calls the hook;
    none of the thirteen binds an Escape layer (Escape stayed as it was).
    MUTATIONS: remove `aria-modal` from one root - red; remove the hook call from one wizard -
    red; a new component claiming aria-modal without the hook - red; the chat deletion without
    its registration - red; its title id renamed away from its `aria-labelledby` - red."""
    for rel in _THIRTEEN + _ALREADY_MODAL:
        src = (WEB / rel).read_text(encoding="utf-8")
        assert "import { useDialogFocus } from '@/hooks/useDialogFocus';" in src, rel
        sites = [m.start() for m in re.finditer(r'role="dialog"', src)]
        # page.tsx has two: the sub-agent palette and the chat deletion, which opens from a
        # server answer and so can come up over the palette.
        assert len(sites) == (2 if rel == "app/page.tsx" else 1), rel
        for site in sites:
            tag = _opening_tag(src, site)
            assert 'aria-modal="true"' in tag and "tabIndex={-1}" in tag, (rel, tag)
            ref = re.search(r"\bref=\{(\w+)\}", tag)
            assert ref, (rel, tag)
            assert re.search(r"useDialogFocus\(%s, " % ref.group(1), src), (rel, ref.group(1))
            # A dialog named by its title points at an id that exists, once.
            for label in re.findall(r'aria-labelledby="([^"]+)"', tag):
                assert src.count(f'id="{label}"') == 1, (rel, label)
    page = (WEB / "app" / "page.tsx").read_text(encoding="utf-8")
    assert "useDialogFocus(chatDeleteRef, !!chatToDelete, { initialFocus: chatDeleteCancelRef });" in page
    for rel in _THIRTEEN:
        assert "useEscapeLayer" not in (WEB / rel).read_text(encoding="utf-8"), rel
    claims = []
    for path in sorted(list(WEB.glob("components/**/*.tsx")) + list(WEB.glob("app/**/*.tsx"))):
        src = path.read_text(encoding="utf-8")
        if 'aria-modal="true"' in src and "useDialogFocus(" not in src:
            claims.append(path.relative_to(WEB).as_posix())
    assert claims == [], claims


def _block_end(src, open_index):
    """The index just past the `}` that closes the `{` at `open_index`. Strings, template
    literals and comments are skipped, so a brace inside them does not count; a quote with no
    partner on its line is JSX text (an apostrophe), not a string."""
    depth, i = 0, open_index
    while i < len(src):
        ch = src[i]
        if src.startswith("//", i):
            i = src.find("\n", i)
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 1
        elif ch in "'\"":
            j, line_end = i + 1, src.find("\n", i)
            while j < line_end and src[j] != ch:
                j += 2 if src[j] == "\\" else 1
            if j < line_end:
                i = j
        elif ch == "`":
            j = i + 1
            while src[j] != "`":
                j += 2 if src[j] == "\\" else 1
            i = j
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced block")


_EFFECT = re.compile(r"\buse(?:Layout)?Effect\(\s*\(\)\s*=>\s*\{")
_FUNCTION = re.compile(r"\b(?:const|let)\s+(\w+)\s*=\s*(?:useCallback\(\s*)?(?:async\s*)?\([^()]*\)\s*=>\s*"
                       r"|\bfunction\s+(\w+)\s*\([^()]*\)\s*")


def _focus_helpers(src):
    """Functions of the file whose body focuses something: an arrow with a block or an
    expression body, or a function declaration."""
    names = set()
    for m in _FUNCTION.finditer(src):
        name, at = m.group(1) or m.group(2), m.end()
        if src.startswith("{", at):
            body = src[at:_block_end(src, at)]
        else:
            body = src[at:src.find("\n", at)]
        if ".focus(" in body:
            names.add(name)
    return names


def test_every_dialog_registers_before_it_focuses():
    """A component's effects run in order, so the hook stands above any effect or layout effect
    of the same component that focuses something, directly anywhere in its body or through a
    function of the same file that does: registered first, the dialog sees what opened it.
    (A dialog nested in a registered one copes with the other order too, see the browser case.)
    Named boundary: a focus reached through a function imported from another file, or through
    a child component's own effect, is not followed. MUTATIONS, each in the custom tool editor
    above its hook: the name-field effect - red; the same with the focus inside a nested
    block - red; as a useLayoutEffect - red; through a local helper - red."""
    # page.tsx is left out: its hook serves the sub-agent palette, which focuses nothing of its
    # own, while the page's other effects belong to other features.
    for rel in _THIRTEEN + tuple(r for r in _ALREADY_MODAL if r != "app/page.tsx"):
        src = (WEB / rel).read_text(encoding="utf-8")
        hook = src.index("useDialogFocus(")
        helpers = _focus_helpers(src)
        early = []
        for m in _EFFECT.finditer(src, 0, hook):
            body = src[m.end() - 1:_block_end(src, m.end() - 1)]
            if ".focus(" in body or any(re.search(r"\b%s\(" % re.escape(h), body) for h in helpers):
                early.append(src[m.start():m.start() + 90])
        assert early == [], (rel, early)


def test_the_hook_follows_the_element_and_releases_it():
    """`useDialogFocus` registers the element while active, checks after every render whether
    the element changed, reads its options through a ref, and releases on unmount. The comment
    in socketAccount.ts says the overlays claim aria-modal because of it."""
    hook = HOOK.read_text(encoding="utf-8")
    assert hook.startswith("// SPDX-FileCopyrightText: ")
    assert "import { registerDialog } from '@/lib/dialogFocus';" in hook
    body = _between(hook, "export function useDialogFocus(", "\n}\n")
    assert "const el = active ? ref.current : null;" in body
    assert "if (held.current?.el === el) return;" in body
    assert "held.current?.release();" in body and "release: registerDialog(el, {" in body
    assert "useEffect(() => () => {\n        held.current?.release();" in body
    lib = LIB.read_text(encoding="utf-8")
    assert "import " not in lib, "the primitive is DOM only, so a browser test can load it alone"


# ── the titles that name the dialogs ───────────────────────────────────────────────────────

_TITLE_KEYS = {
    "settings.telegramWizard": [f"step{s}{p}" for s in ("Intro", "Create", "Token", "Verify", "Whitelist", "Complete")
                                for p in ("Title", "Subtitle")],
    "settings.discordWizard": [f"step{s}{p}" for s in ("Intro", "Create", "Invite", "Token", "Verify", "Complete")
                               for p in ("Title", "Subtitle")],
    "settings.cloudWizard": [f"step{s}{p}" for s in ("Intro", "Connect", "Complete") for p in ("Title", "Subtitle")],
    "settings.calendar": ["setupTitle"],
    "modals.tools": ["editorCreateTitle", "editorEditTitle"],
    "modals.skills": ["editorCreateTitle", "editorEditTitle"],
    "modals.workflows": ["editorCreateTitle", "editorEditTitle"],
}

# The title element of each of the seven, and what it renders now.
_TITLES = {
    "components/connections/TelegramSetupWizard.tsx": ('<h2 id="telegram-setup-title"', "{stepWords[STEPS[currentStep].id][0]}"),
    "components/connections/DiscordSetupWizard.tsx": ('<h2 id="discord-setup-title"', "{stepWords[STEPS[currentStep].id][0]}"),
    "components/connections/CloudSetupWizard.tsx": ('<h2 id="cloud-setup-title"', "{stepWords[STEPS[currentStep].id][0]}"),
    "components/connections/CalendarSetupWizard.tsx": ('<h2 id="calendar-setup-title"', "{t('setupTitle')}"),
    "components/settings/CustomToolEditor.tsx": ('id="custom-tool-editor-title"',
                                                 "tTools('editorEditTitle', { name: toolName ?? '' }) : tTools('editorCreateTitle')"),
    "components/settings/SkillsEditor.tsx": ('<h2 id="skills-editor-title"',
                                             "tSkills('editorEditTitle', { name: name || skillId || '' }) : tSkills('editorCreateTitle')"),
    "components/settings/WorkflowCreator.tsx": ('<h2 id="workflow-creator-title"',
                                                "tWorkflows('editorEditTitle', { name: initialData?.name || workflowId || '' }) : tWorkflows('editorCreateTitle')"),
}


def _dig(tree, dotted):
    for part in dotted.split("."):
        tree = tree[part]
    return tree


def test_dialog_titles_come_from_the_catalogue():
    """The seven titles that were English (three wizards' step titles and subtitles, the
    calendar setup, the tool, skill and workflow editors) come from catalogue keys present in
    all seven languages with the same placeholders, and none of the English literals is left
    in a title. MUTATIONS: put 'Create Skill' back in the title - red; drop
    `settings.cloudWizard.stepConnectTitle` from th.json - red."""
    for rel, (start, renders) in _TITLES.items():
        src = (WEB / rel).read_text(encoding="utf-8")
        title = _between(src, start, "</h")
        assert renders in title, (rel, title)
    for rel in list(_TITLES)[:3]:
        steps = _between((WEB / rel).read_text(encoding="utf-8"), "const STEPS = [", "] as const;")
        assert "title" not in steps and "subtitle" not in steps, rel
    for rel, literal in (("components/connections/CalendarSetupWizard.tsx", "Connect Calendar"),
                         ("components/settings/CustomToolEditor.tsx", "Create Custom Tool"),
                         ("components/settings/CustomToolEditor.tsx", "Edit Tool:"),
                         ("components/connections/TelegramSetupWizard.tsx", "Telegram Bot Setup"),
                         ("components/connections/DiscordSetupWizard.tsx", "Discord Bot Setup"),
                         ("components/connections/CloudSetupWizard.tsx", "Sync files with your cloud")):
        assert literal not in (WEB / rel).read_text(encoding="utf-8"), (rel, literal)
    catalogues = {loc: json.loads((WEB / "messages" / f"{loc}.json").read_text(encoding="utf-8"))
                  for loc in LOCALES}
    for namespace, keys in _TITLE_KEYS.items():
        for key in keys:
            words = {loc: _dig(cat, namespace).get(key) for loc, cat in catalogues.items()}
            assert all(isinstance(w, str) and w.strip() for w in words.values()), (namespace, key, words)
            holes = {loc: sorted(re.findall(r"\{(\w+)\}", w)) for loc, w in words.items()}
            assert len({tuple(h) for h in holes.values()}) == 1, (namespace, key, holes)
    for namespace in ("modals.tools", "modals.skills", "modals.workflows"):
        assert "{name}" in _dig(catalogues["en"], namespace)["editorEditTitle"]
