# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The visibility picker and the custom tool editor speak the interface language throughout.

Every word of `web/components/settings/UserVisibilityPicker.tsx` (shared by the skill editor and
the custom tool editor) comes from `modals.visibilityPicker` and `common` (Cancel, Close); every
word of `CustomToolEditor.tsx` from `modals.tools.editor`, the window title beside it (also the
create button), the custom bundle's name `modals.tools.groups.custom` and `common` (Cancel,
Close, Saving, Save Changes). The wider scan of tests/_web_source.py finds only code and the
starting template in either file; every key of both namespaces is drawn; every value formats
with what the files pass; the picker, the skill editor around it and the tool editor render in
all seven languages with no English word left; the copy says what the code does (several admin
accounts exist, so the admin row is "Admins only", never "Only me"); and what both editors hand
back is the same data as before.

The tool editor's sidebar is vs-dark chrome in both themes. The picker inherits the theme's ink,
near-black in the light theme, so the tool editor tells it `surface="dark"` and it sets a light
ink there; in its default mode, the skill editor's, every class is the one it had before.

The node parts (the ICU probe and the server render) are skipped without node or
web/node_modules/typescript.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import (ICU_FORMAT_SCRIPT, NODE_RENDER_PRELUDE, english_words, english_words_in, keys_not_drawn,
                         reader_text, scan_copy, strip_js_comments, values_left_in_english)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PICKER = WEB / "components" / "settings" / "UserVisibilityPicker.tsx"
EDITOR = WEB / "components" / "settings" / "CustomToolEditor.tsx"
SKILLS = WEB / "components" / "settings" / "SkillsEditor.tsx"
_TS = WEB / "node_modules" / "typescript"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")
NAMESPACES = {"modals.visibilityPicker": PICKER, "modals.tools.editor": EDITOR}
_TRANSLATORS = {"modals.visibilityPicker": "tPicker", "modals.tools.editor": "tEditor"}
_KEY_COUNTS = {"modals.visibilityPicker": 15, "modals.tools.editor": 11}


def _src(path):
    return path.read_text(encoding="utf-8")


def _catalogue(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes())


def _dig(tree, dotted):
    for part in dotted.split("."):
        tree = tree[part]
    return tree


def _needs_node():
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")


# ── no English left ─────────────────────────────────────────────────────────────────

# The only literal text left in the two files, each with the reason it is not copy.
_ALLOWED = {
    PICKER: {
        "Escape",  # the key name the popup's own listener compares (`e.key === 'Escape'`)
    },
    EDITOR: {
        # `writeCategory`: the `category = "..."` line it writes into the Python source, once in
        # place of the old line and once under `description`.
        '0category = "0"',
        '0\\n0category = "0"',
        # The name field's placeholder: the name format the field accepts, typed as is.
        "my_custom_tool",
    },
}


def _template_is_the_rest(path, left):
    """`TOOL_TEMPLATE`, the Python source a new tool starts from: it stays English (the author
    edits it, and the model reads its `description` like every tool description)."""
    return path == EDITOR and len(left) == 1 and left[0].startswith("from vaf.tools.base import BaseTool ")


@pytest.mark.parametrize("path", [PICKER, EDITOR], ids=["picker", "editor"])
def test_no_english_copy_is_left_in_either_file(path):
    """MUTATIONS: restore `placeholder="Search users..."`, restore the `title` with "Turn off",
    or restore `placeholder="none (listed under Custom tools)"` - red."""
    found = scan_copy(_src(path))
    left = [text for text in found if text not in _ALLOWED[path]]
    if path == EDITOR:
        assert _template_is_the_rest(path, left), (
            f"{path.name} still writes copy outside the catalogue:\n" + "\n".join(left))
    else:
        assert not left, f"{path.name} still writes copy outside the catalogue:\n" + "\n".join(left)
    assert _ALLOWED[path] <= set(found), ("an allowlist entry is no longer found; drop it",
                                          sorted(_ALLOWED[path] - set(found)))


def test_the_template_is_the_one_english_text_and_is_dash_free():
    """The template keeps only its Python; its two dashes are gone. MUTATION: write the en dash
    back into "1 to 3 concrete examples" - red (here and in the hygiene guard)."""
    src = _src(EDITOR)
    template = src[src.index("const TOOL_TEMPLATE = `"):src.index("`;\n", src.index("const TOOL_TEMPLATE = `"))]
    assert "# Declarative contract: set these on every tool" in template
    assert "# Optional: 1 to 3 concrete examples shown to the agent" in template
    assert "\u2014" not in src and "\u2013" not in src
    assert "Deliberate: the template stays English in every interface language." in src


# ── every key shown ─────────────────────────────────────────────────────────────────

# Keys read outside the render: the name error, computed before the render draws it.
_HANDLER_ONLY = {"modals.visibilityPicker": set(), "modals.tools.editor": {"nameInvalid"}}


def test_every_key_of_both_namespaces_is_shown():
    """A key counts only inside the render with comments removed, so a key named elsewhere or a
    line commented out does not pass; the handler-only key must be the editor's own call.
    MUTATIONS: drop the `othersHeading` line, comment it out, or drop the `nameInvalid` call - red."""
    en = _catalogue("en")
    for namespace, path in NAMESPACES.items():
        src = _src(path)
        name = _TRANSLATORS[namespace]
        assert f"const {name} = useTranslations('{namespace}');" in src, namespace
        unused, undrawn = keys_not_drawn(src, list(_dig(en, namespace)), _HANDLER_ONLY[namespace])
        assert not unused, f"{namespace}: keys the file never names: {unused}"
        assert not undrawn, f"{namespace}: keys the file never draws: {undrawn}"
        stripped = strip_js_comments(src)
        for key in _HANDLER_ONLY[namespace]:
            assert f"{name}('{key}'" in stripped, (namespace, key)


def test_both_namespaces_have_their_keys_in_every_language():
    """Same keys in the same order, the same placeholders and the same tags in all seven.
    MUTATION: delete th `modals.visibilityPicker.selectedOfTotal` - red."""
    for namespace, count in _KEY_COUNTS.items():
        en = _dig(_catalogue("en"), namespace)
        assert len(en) == count, (namespace, len(en))
        for locale in LOCALES:
            keys = _dig(_catalogue(locale), namespace)
            assert list(keys) == list(en), (locale, namespace)
            for key, text in en.items():
                assert sorted(re.findall(r"\{(\w+)\}", keys[key])) == sorted(re.findall(r"\{(\w+)\}", text)), (
                    locale, namespace, key)
                assert sorted(re.findall(r"</?\w+>", keys[key])) == sorted(re.findall(r"</?\w+>", text)), (
                    locale, namespace, key)


# ── what the copy claims ────────────────────────────────────────────────────────────

def test_the_copy_says_what_the_code_does():
    """`shared_with: []` admits every admin account, and VAF has several, so no value says
    "Only me"; the name rule is spelled out as the editor checks it (`^[a-z][a-z0-9_]*$`), not
    named "snake_case"; the one admin row is the same in both editors, so the prop that let
    them word it differently is gone; and the bundle hint promises only what the loader does: a
    tool without a bundle shares the one `custom` bundle with the others, so no tool is promised
    a bundle of its own. MUTATIONS: restore "Only me (admin)" in en, or "Your tools always get a
    bundle of their own" - red."""
    en = _catalogue("en")
    for namespace in NAMESPACES:
        for key, text in _dig(en, namespace).items():
            assert not re.search(r"(?i)only me|snake_case|of their own", text), (namespace, key, text)
    assert "under a custom bundle" in _dig(en, "modals.tools.editor")["bundleHint"]
    # The editor writes "general" for an empty field; the loader moves both into the shared
    # custom bundle and a named one into the custom namespace.
    from vaf.core.tool_contract import namespaced_custom_category
    assert namespaced_custom_category("general") == namespaced_custom_category(None) == "custom"
    assert namespaced_custom_category("github") == "custom_github"
    assert _dig(en, "modals.visibilityPicker")["adminsOnly"] == "Admins only"
    for path in (PICKER, EDITOR, SKILLS):
        assert "adminOnlyLabel" not in _src(path), path.name
        assert "Only me" not in _src(path), path.name
    assert "return /^[a-z][a-z0-9_]*$/.test(name);" in _src(EDITOR)
    rule = _dig(en, "modals.tools.editor")["nameInvalid"]
    assert "lowercase letters a to z, digits and _" in rule and "start with a letter" in rule, rule
    assert "a bis z, Ziffern und _" in _dig(_catalogue("de"), "modals.tools.editor")["nameInvalid"]


# The words the reader types, which every language writes as they are.
_LITERALS = {"toolNameHint": ("my_tool", "_"), "nameInvalid": ("my_tool", "_")}


def test_the_identifiers_survive_in_every_language():
    """MUTATION: write "my-tool" into de `nameInvalid` - red."""
    for locale in LOCALES:
        editor = _dig(_catalogue(locale), "modals.tools.editor")
        for key, literals in _LITERALS.items():
            for literal in literals:
                assert literal in editor[key], (locale, key, literal)
            assert "my-tool" not in editor[key], (locale, key)


def test_the_disabled_hint_ends_as_its_language_writes_a_sentence():
    """The hint on the disabled "Specific users" button is an explanatory sentence: Japanese and
    Korean end one with a period (JA glossary rule 4, KO glossary rule 7), the other languages
    write it like a tooltip, without one. MUTATION: drop the period of ko `pickDisabledHint` - red."""
    ends = {"ja": "。", "ko": "."}
    for locale in LOCALES:
        hint = _dig(_catalogue(locale), "modals.visibilityPicker")["pickDisabledHint"]
        if locale in ends:
            assert hint.endswith(ends[locale]), (locale, hint)
        else:
            assert not hint.endswith((".", "。")), (locale, hint)


# ── names ───────────────────────────────────────────────────────────────────────────

def _tag_before(src, marker):
    """The `<button ...>` opening tag that holds `marker` as its content."""
    at = src.index(marker)
    return re.findall(r"<button\b(?:[^>]|(?<==)>)*>", src[:at])[-1]


def test_both_close_buttons_have_a_name_in_the_interface_language():
    """The picker's X and the tool editor's X are named by the catalogue's Close, not by their
    icon. MUTATION: drop `aria-label={tCommon('close')}` from the picker - red."""
    for path, icon, name in ((PICKER, "<X size={16} />", "tCommon"), (EDITOR, "<X size={20} />", "tc")):
        src = strip_js_comments(_src(path))
        assert src.count(icon) == 1, path.name
        assert f"aria-label={{{name}('close')}}" in _tag_before(src, icon), path.name


# ── the surface the picker sits on ──────────────────────────────────────────────────

def _picker_call(src):
    at = src.index("<UserVisibilityPicker")
    return src[at:src.index("/>", at)]


def test_the_tool_editor_tells_the_picker_its_surface_is_dark():
    """Only the tool editor's sidebar stays dark in both themes, so only it passes the dark
    surface; the skill editor keeps the default. MUTATION: drop `surface="dark"` - red."""
    assert 'surface="dark"' in _picker_call(strip_js_comments(_src(EDITOR)))
    assert "surface=" not in _picker_call(strip_js_comments(_src(SKILLS)))
    assert "bg-[#252526]" in _src(EDITOR)  # the sidebar it sits on


# ── what both editors hand back is unchanged ────────────────────────────────────────

def test_what_the_editors_hand_back_is_unchanged():
    """The tool editor saves and deletes with the same values as before and the picker answers
    with the bare `shared_with`; no translator call reaches any of them. MUTATION: pass a
    translated value into `onSave` - red."""
    editor = strip_js_comments(_src(EDITOR))
    assert editor.count("onSave({ name, code, sharedWith });") == 1
    assert editor.count("onClick={() => onDelete(toolName!)}") == 1
    save = editor[editor.index("function handleSave() {"):editor.index("\n  }", editor.index("function handleSave() {"))]
    assert not re.search(r"\bt[A-Za-z]*\(", save), save
    picker = strip_js_comments(_src(PICKER))
    for call in ("onChange(e.target.checked ? ['*'] : [])", "if (e.target.checked) onChange([]);",
                 "onChange(draft);"):
        assert picker.count(call) == 1, call
    assert len(re.findall(r"\bonChange\(", picker)) == 3


# ── ICU: every value formats with what the files pass ───────────────────────────────

_RICH = {"modals.visibilityPicker": [], "modals.tools.editor": ["deleteConfirm"]}


def _args(namespace, locale):
    """The values each file passes, the quoted labels in the locale's own words."""
    cat = _catalogue(locale)
    if namespace == "modals.visibilityPicker":
        return {"pickDisabledHint": {"option": _dig(cat, namespace)["everyone"]},
                "selectedCount": {"count": 2}, "selectedOfTotal": {"selected": 1, "total": 2}}
    return {"bundlePlaceholder": {"group": cat["modals"]["tools"]["groups"]["custom"]},
            "deleteConfirm": {"name": "my_tool"}}


def _formatted(namespace, locale):
    _needs_node()
    res = subprocess.run(["node", "-e", ICU_FORMAT_SCRIPT, str(WEB)],
                         input=json.dumps([[locale], namespace, _args(namespace, locale), _RICH[namespace], ["tool"]]),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)[locale]


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("namespace", list(NAMESPACES))
def test_every_value_formats_in_every_language(namespace, locale):
    """use-intl's own createTranslator formats every value with the values the files pass: no
    error, no raw placeholder or tag, each value passed in, and the `<tool>` part of the delete
    confirmation. MUTATION: write `'{count}'` into ja `selectedCount` - red."""
    out = _formatted(namespace, locale)
    assert not out["errors"], (locale, out["errors"])
    for key, text in out["shown"].items():
        assert "{" not in text and "<" not in text and namespace not in text, (locale, key, text)
    for key, values in _args(namespace, locale).items():
        for value in values.values():
            assert str(value) in out["shown"][key], (locale, key, value)
    if namespace == "modals.tools.editor":
        assert "[my_tool]" in out["shown"]["deleteConfirm"], locale


# ── the picker and both editors as the reader sees them ─────────────────────────────

# The popup, the sidebar and the delete confirmation are each the component's own state. The
# `react` stub answers `useState` with a chosen value at a numbered call of one render and
# checks that the call starts where the test expects it to, so a reordered or changed state
# makes the render fail loudly instead of drawing another state.
_RENDER_SCRIPT = NODE_RENDER_PRELUDE + r"""
const locale = process.argv[2];
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
let call = 0, chosen = {};
const reactStub = Object.assign({}, React, {
  useState(init) {
    const at = call++;
    const start = typeof init === 'function' ? init() : init;
    if (!(at in chosen)) return [start, () => {}];
    const [expected, value] = chosen[at];
    if (JSON.stringify(start) !== JSON.stringify(expected)) {
      throw new Error('useState #' + at + ' starts at ' + JSON.stringify(start) + ', not ' + JSON.stringify(expected));
    }
    delete chosen[at];
    return [value, () => {}];
  },
});
const stubs = {
  'react': reactStub,
  'next-intl': translatorStubs(locale, messages),
  'lucide-react': new Proxy({}, {get: (_, name) => (name === '__esModule' ? undefined : () => null)}),
  '@/lib/utils': {cn: (...a) => a.filter(Boolean).join(' ')},
  '@/hooks/useDialogFocus': {useDialogFocus: () => {}},
  '@/hooks/useEditShortcuts': {useEditShortcuts: () => ({undo: 'Ctrl+Z', redo: 'Ctrl+Y'})},
  '@/components/MonacoEditor': {__esModule: true, default: () => null},
  '@/lib/toolBundles': {TOOL_BUNDLE_ORDER: ['github', 'custom', 'general']},
};
stubs['./UserVisibilityPicker'] = load('components/settings/UserVisibilityPicker.tsx', stubs);
const picker = stubs['./UserVisibilityPicker'].default;
const tool = load('components/settings/CustomToolEditor.tsx', stubs).default;
const skills = load('components/settings/SkillsEditor.tsx', stubs).default;
const users = [{id: '1', username: 'alice', user_scope_id: 's1', role: 'user'},
               {id: '2', username: 'bob', user_scope_id: 's2', role: 'user'}];
function draw(C, props, states) {
  call = 0;
  chosen = Object.assign({}, states || {});
  const markup = renderToStaticMarkup(React.createElement(C, props));
  if (Object.keys(chosen).length) throw new Error('useState calls never reached: ' + Object.keys(chosen));
  return markup;
}
const onChange = () => {};
// The picker's own state: #0 open, #1 the draft, #2 the search. In the tool editor it follows
// the editor's six: #0 name, #1 code, #2 sharedWith, #3 the delete confirmation, #4 the sidebar.
const open = [false, true];
const out = {
  picker: [
    draw(picker, {value: ['*'], onChange}),
    draw(picker, {value: ['s1', 's2'], onChange, users}),
    draw(picker, {value: ['s1'], onChange, users}, {0: open, 1: [[], ['s1']]}),
    draw(picker, {value: [], onChange}, {0: open}),
    draw(picker, {value: [], onChange, users}, {0: open, 2: ['', 'zzz']}),
  ],
  pickerDark: draw(picker, {value: [], onChange, surface: 'dark'}),
  tool: [
    draw(tool, {toolName: null, users, onSave() {}, onClose() {}}, {0: ['', 'Bad-Name'], 4: [false, true]}),
    draw(tool, {toolName: 'my_tool', initialCode: 'x', users, onSave() {}, onClose() {}, onDelete() {}}),
    draw(tool, {toolName: 'my_tool', initialCode: 'x', users, onSave() {}, onClose() {}, onDelete() {}},
         {3: [false, true], 4: [false, true]}),
    draw(tool, {toolName: 'my_tool', initialCode: 'x', users, onSave() {}, onClose() {}, onDelete() {}, isSaving: true},
         {3: [false, true]}),
  ],
  skills: [draw(skills, {skillId: null, users, onSave() {}, onClose() {}})],
};
failOnIntlErrors();
process.stdout.write(JSON.stringify(out));
"""


def _render(locale):
    _needs_node()
    res = subprocess.run(["node", "-e", _RENDER_SCRIPT, str(WEB), locale],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# Words a language writes the same as English: German says "Tool", "Tools" and "Admins".
_SAME_WORD = {"Tool", "Tools", "Admins"}


def _reused(en):
    """The English values of the keys the two files reuse from beside their namespaces."""
    return [en["common"]["cancel"], en["common"]["close"], en["common"]["saving"], en["common"]["saveChanges"],
            en["modals"]["tools"]["editorCreateTitle"], en["modals"]["tools"]["editorEditTitle"],
            en["modals"]["tools"]["groups"]["custom"]]


def _english_words():
    """The English words of four letters or more the picker and the tool editor can show."""
    en = _catalogue("en")
    return english_words([value for namespace in NAMESPACES for value in _dig(en, namespace).values()] + _reused(en))


def _shown(markups, namespace, locale):
    """Every value of the namespace, formatted as the render passes it, is in the markups."""
    text = re.sub(r"\s+", "", " ".join(reader_text(markup) for markup in markups))
    for key, value in _formatted(namespace, locale)["shown"].items():
        # Compared without whitespace: the tag the value wraps (`<tool>`) is a gap in the text.
        value = re.sub(r"\s+", "", value.replace("[", "").replace("]", ""))
        assert value in text, (locale, namespace, key, value)


@pytest.mark.parametrize("locale", LOCALES)
def test_the_picker_and_both_editors_render_in_the_interface_language(locale):
    """Rendered by React from the real components with the real catalogue: the picker closed
    with Everyone, with named users and with Admins only, the popup with selected and other
    accounts, with no accounts and with no match; the tool editor creating with an invalid
    name and the sidebar open, editing, with the delete confirmation and while it deletes; the
    skill editor with the real picker inside. Every key the render draws is there as the
    locale writes it, both X buttons carry the locale's Close, the bundle placeholder names the
    custom bundle as the Tools panel does, and outside English none of the English values is
    left. MUTATION: write "Everyone" back as JSX text - red outside en."""
    out = _render(locale)
    cat = _catalogue(locale)
    common = cat["common"]
    _shown(out["picker"], "modals.visibilityPicker", locale)
    _shown(out["tool"], "modals.tools.editor", locale)
    close = f'aria-label="{common["close"]}"'
    assert close in out["picker"][2], locale
    assert close in out["tool"][0], locale
    tool_text = " ".join(reader_text(markup) for markup in out["tool"])
    for word in (common["cancel"], common["saving"], common["saveChanges"], cat["modals"]["tools"]["editorCreateTitle"]):
        assert word in tool_text, (locale, word)
    assert f'placeholder="{_formatted("modals.tools.editor", locale)["shown"]["bundlePlaceholder"]}"' in out["tool"][0]
    assert cat["modals"]["tools"]["groups"]["custom"] in tool_text, locale
    picker = _dig(cat, "modals.visibilityPicker")
    # The real picker, translated, inside both editors; the tool editor's sidebar row is dark.
    for markup in (out["skills"][0], out["tool"][0]):
        assert picker["everyone"] in markup and picker["adminsOnly"] in markup, locale
    assert '<div class="space-y-2 text-gray-200">' in out["tool"][0]
    assert '<div class="space-y-2">' in out["skills"][0]
    if locale != "en":
        text = " ".join(tool_text.split() + [reader_text(m) for m in out["picker"] + out["skills"]])
        left = english_words_in(text, _english_words(), _SAME_WORD)
        assert not left, (locale, left)


# Every class the picker draws in its default mode, in render order, as it drew them before the
# dark surface existed: closed with Everyone, then the popup with two users and one picked. The
# one addition is `text-left` on the button's two spans, so a label or count that wraps in a
# narrow column reads from the left rather than centred; a line that fits is as wide as its
# text, so it does not move.
_ROW = "flex items-center gap-2 cursor-pointer select-none"
_BUTTON = ("w-full flex items-center justify-between gap-2 px-3 py-2 rounded-md border border-black/10 "
           "dark:border-white/10 text-sm hover:bg-black/5 dark:hover:bg-white/5 disabled:opacity-40 "
           "disabled:cursor-not-allowed transition-colors")
_ACCENT = "accent-emerald-600 dark:accent-[#d9d9d9]"
_INLINE = ["space-y-2", _ROW, _ACCENT, "text-sm", _ROW, _ACCENT, "text-sm", _BUTTON,
           "flex items-center gap-2 text-left", "flex items-center gap-1 text-xs opacity-70 text-left"]
_POPUP = [
    "fixed inset-0 z-[95] flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm",
    "w-[26rem] max-w-full rounded-xl border border-black/10 dark:border-white/10 bg-white dark:bg-[#252526] "
    "shadow-2xl flex flex-col max-h-[80vh]",
    "flex items-center justify-between px-4 py-3 border-b border-black/10 dark:border-white/10",
    "text-sm font-semibold", "flex items-center gap-3", "text-xs opacity-70", "opacity-60 hover:opacity-100",
    "p-4 pb-2", "relative",
    "w-full h-9 pl-9 pr-3 rounded-md border border-black/10 dark:border-white/10 bg-transparent text-sm "
    "focus:outline-none focus:ring-2 focus:ring-emerald-500/40",
    "px-4 pb-2 overflow-y-auto",
    "text-[10px] uppercase tracking-wider opacity-50 mt-1 mb-1",
    "flex items-center gap-2 px-2 py-1.5 rounded-md cursor-pointer select-none bg-emerald-500/10", _ACCENT,
    "text-sm truncate",
    "text-[10px] uppercase tracking-wider opacity-50 mt-3 mb-1",
    "flex items-center gap-2 px-2 py-1.5 rounded-md cursor-pointer select-none hover:bg-black/5 dark:hover:bg-white/5",
    _ACCENT, "text-sm truncate",
    "flex items-center justify-between px-4 py-3 border-t border-black/10 dark:border-white/10",
    "text-xs opacity-60 hover:opacity-100 disabled:opacity-30 disabled:cursor-not-allowed",
    "flex items-center gap-2",
    "px-3 py-1.5 rounded-md border border-black/10 dark:border-white/10 text-sm hover:bg-black/5 dark:hover:bg-white/5",
    "px-3 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-medium",
]


def _classes(markup):
    return re.findall(r'class="([^"]*)"', markup)


def test_the_picker_keeps_its_classes_and_sets_a_light_ink_on_a_dark_surface():
    """In its default mode the picker draws every class it drew before (and `text-left` on the
    button's two spans), so the skill editor keeps its classes; the popup is the same in both
    modes. On the dark surface the rows carry a light ink that the theme does not fold
    (`text-gray-50..300`, `text-white`) and white hairlines.
    MUTATIONS: make the dark branch's ink `text-gray-900`, add a class to the popup panel, or drop
    `text-left` from the count - red."""
    out = _render("en")
    closed, popup = out["picker"][0], out["picker"][2]
    assert _classes(closed) == _INLINE, _classes(closed)
    assert _classes(popup) == _INLINE + _POPUP, _classes(popup)
    dark = _classes(out["pickerDark"])
    assert re.fullmatch(r"space-y-2 text-(?:white|gray-(?:50|100|200|300))", dark[0]), dark[0]
    button = dark[_INLINE.index(_BUTTON)]
    assert "border-white/10" in button.split() and "border-black/10" not in button and "bg-black" not in button, button
    # Only the root's ink and the button's hairlines differ.
    changed = (0, _INLINE.index(_BUTTON))
    assert len(dark) == len(_INLINE)
    assert [c for i, c in enumerate(dark) if i not in changed] == [c for i, c in enumerate(_INLINE) if i not in changed]


@pytest.mark.parametrize("locale", [loc for loc in LOCALES if loc != "en"])
def test_no_value_of_either_namespace_is_left_in_english(locale):
    """Every value, also those only a later state draws, holds no English word of the two
    namespaces and the keys they reuse; a value equal to its English one is refused too, apart
    from `_SAME_VALUE`. MUTATIONS: write "Delete tool" into de `deleteTool`, or "Done" into tr
    `done` - red."""
    cat, en = _catalogue(locale), _catalogue("en")
    left = {namespace: values_left_in_english(_dig(cat, namespace), _dig(en, namespace), _english_words(),
                                              _SAME_VALUE, _SAME_WORD)
            for namespace in NAMESPACES}
    assert not any(left.values()), (locale, left)


# Whole values a language writes exactly as English does. None today: every language words
# every value of both namespaces in its own way.
_SAME_VALUE: set[str] = set()


def test_every_same_value_is_still_written_as_english_somewhere():
    """An entry of `_SAME_VALUE` no language uses any more would let a later English value pass
    unseen; drop it when this turns red."""
    en = _catalogue("en")
    used = {value for locale in LOCALES if locale != "en" for namespace in NAMESPACES
            for key, value in _dig(_catalogue(locale), namespace).items() if value == _dig(en, namespace)[key]}
    assert _SAME_VALUE <= used, sorted(_SAME_VALUE - used)
