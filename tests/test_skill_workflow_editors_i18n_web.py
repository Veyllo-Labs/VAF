# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The skill and workflow editors speak the interface language throughout.

Every word of `web/components/settings/SkillsEditor.tsx` and `WorkflowCreator.tsx` comes from
`modals.skills.editor`, `modals.workflows.editor`, the window titles beside them and `common`
(Cancel, Close, Save Changes). The wider scan of tests/_web_source.py finds only identifiers and
code values in either file; every key of both namespaces is drawn or read by a handler; every
value formats with what the editors pass; the editors render in all seven languages with no
English word left; the copy says what the code does; and the workflow the editor saves or
exports is the same data as before (the stored `Step N` fallback stays English, the outputs
stay `step_N_output`).

`UserVisibilityPicker.tsx`, drawn inside the skill editor, is its own file shared with the
custom tool editor and is not covered here; it is stubbed out of the render.

The node parts (the ICU probe and the server render) are skipped without node or
web/node_modules/typescript.
"""
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import ICU_FORMAT_SCRIPT, NODE_RENDER_PRELUDE, keys_not_drawn, scan_copy, strip_js_comments

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SKILLS = WEB / "components" / "settings" / "SkillsEditor.tsx"
WORKFLOWS = WEB / "components" / "settings" / "WorkflowCreator.tsx"
_TS = WEB / "node_modules" / "typescript"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")
NAMESPACES = {"modals.skills.editor": SKILLS, "modals.workflows.editor": WORKFLOWS}
_KEY_COUNTS = {"modals.skills.editor": 24, "modals.workflows.editor": 32}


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

# The only literal text left in the two editors, each with the reason it is not copy.
_ALLOWED = {
    SKILLS: {
        # The ID format the editor accepts, as the ID field's placeholder and the fallback of
        # `nameToId`; the reader types it as is.
        "my_skill",
    },
    WORKFLOWS: {
        "my_workflow",  # the same, for a workflow ID
        "Enter",  # the key name the trigger field compares (`e.key === 'Enter'`)
        # `storedStepDescription`: the description written into the workflow file for a step
        # left without one. It is shared data the engine prints, not something the editor draws.
        "Step 0",
    },
}


@pytest.mark.parametrize("path", [SKILLS, WORKFLOWS], ids=["skills", "workflows"])
def test_no_english_copy_is_left_in_either_editor(path):
    """MUTATIONS: restore `placeholder="Type phrase and press Enter"`, restore
    `title="Remove step"`, or write a third `` `Step ${i + 1}` `` into WorkflowCreator - red."""
    found = scan_copy(_src(path))
    left = [text for text in found if text not in _ALLOWED[path]]
    assert not left, f"{path.name} still writes copy outside the catalogue:\n" + "\n".join(left)
    assert _ALLOWED[path] <= set(found), ("an allowlist entry is no longer found; drop it",
                                          sorted(_ALLOWED[path] - set(found)))
    assert found.count("Step 0") == (1 if path == WORKFLOWS else 0), found


# ── every key shown ─────────────────────────────────────────────────────────────────

# Keys a handler reads (the error banner's sentences) rather than the render.
_HANDLER_ONLY = {
    "modals.skills.editor": {"nameRequired", "descriptionRequired", "idInvalid", "zipReadFailed"},
    "modals.workflows.editor": {"nameRequired", "idInvalid", "stepPromptRequired", "invalidFile", "parseFailed"},
}


def test_every_key_of_both_namespaces_is_shown():
    """A key counts only inside the render with comments removed, so a key named elsewhere or
    a line commented out does not pass; a handler-only key must be the editor's own call.
    MUTATIONS: drop the `builtinNote` line, comment it out, or drop the `zipReadFailed` call - red."""
    en = _catalogue("en")
    for namespace, path in NAMESPACES.items():
        src = _src(path)
        assert f"const tEditor = useTranslations('{namespace}');" in src, namespace
        unused, undrawn = keys_not_drawn(src, list(_dig(en, namespace)), _HANDLER_ONLY[namespace])
        assert not unused, f"{namespace}: keys the editor never names: {unused}"
        assert not undrawn, f"{namespace}: keys the editor never draws: {undrawn}"
        stripped = strip_js_comments(src)
        for key in _HANDLER_ONLY[namespace]:
            assert f"setLocalError(tEditor('{key}'" in stripped, (namespace, key)


def test_both_namespaces_have_their_keys_in_every_language():
    """Same keys in the same order, the same placeholders and the same tags in all seven.
    MUTATION: delete th `modals.workflows.editor.removeTrigger` - red."""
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
    """A saved shipped skill lands in the one install-wide skills folder and replaces the
    shipped version for every account, so no value calls it "your own copy"; the description
    decides when VAF suggests the skill, said without "router"; and both ID errors spell out
    the rule the editor checks. MUTATION: restore "Saving stores your own copy" in en - red."""
    en = _catalogue("en")
    for namespace in NAMESPACES:
        for key, text in _dig(en, namespace).items():
            assert not re.search(r"(?i)your own copy|router", text), (namespace, key, text)
    assert "your own copy" not in _src(SKILLS)
    for namespace, path in NAMESPACES.items():
        assert "!/^[a-z][a-z0-9_]*$/.test(finalId)" in _src(path), path.name
        rule = _dig(en, namespace)["idInvalid"]
        assert "lowercase letters a to z, digits and _" in rule and "start with a letter" in rule, rule
        assert "a bis z, Ziffern und _" in _dig(_catalogue("de"), namespace)["idInvalid"]


# The words the reader types or looks for, which every language writes as they are.
_LITERALS = {
    "modals.skills.editor": {
        "uploadHint": ("SKILL.md", ".zip"), "bodyPlaceholder": ("SKILL.md", ".zip"),
        "uploadZip": (".zip",), "zipReadFailed": (".zip",), "instructions": ("Markdown",),
        "idInvalid": ("my_skill", "_"),
    },
    "modals.workflows.editor": {
        "importTitle": (".json",), "exportTitle": (".json",), "parseFailed": ("JSON",),
        "invalidFile": ("steps",), "idInvalid": ("my_workflow", "_"),
    },
}


def test_the_identifiers_survive_in_every_language():
    """MUTATION: write "Schritte" for `steps` in de `invalidFile` - red."""
    for locale in LOCALES:
        cat = _catalogue(locale)
        for namespace, keys in _LITERALS.items():
            for key, literals in keys.items():
                for literal in literals:
                    assert literal in _dig(cat, namespace)[key], (locale, namespace, key, literal)


# ── names ───────────────────────────────────────────────────────────────────────────

def _opening_tags(src, needle):
    """Every `<button ...>` opening tag holding `needle`; the `>` of an arrow (`=>`) is no end."""
    return [tag for tag in re.findall(r"<button\b(?:[^>]|(?<==)>)*>", src) if needle in tag]


def _tag_before(src, marker):
    """The `<button ...>` opening tag that holds `marker` as its content."""
    at = src.index(marker)
    return re.findall(r"<button\b(?:[^>]|(?<==)>)*>", src[:at])[-1]


def test_the_icon_buttons_have_a_name_in_the_interface_language():
    """The X of both editors, each trigger chip's X and the step's trash button are named by
    a catalogue word, not by their icon. MUTATION: drop `aria-label={tEditor('removeStep')}` - red."""
    for path in (SKILLS, WORKFLOWS):
        src = strip_js_comments(_src(path))
        assert src.count("<X size={20} />") == 1, path.name
        close = _tag_before(src, "<X size={20} />")
        assert "onClick={onClose}" in close and "aria-label={tCommon('close')}" in close, (path.name, close)
    src = strip_js_comments(_src(WORKFLOWS))
    chip = _opening_tags(src, "onClick={() => setTriggers(prev => prev.filter(x => x !== t))}")
    assert len(chip) == 1 and "aria-label={tEditor('removeTrigger', { phrase: t })}" in chip[0], chip
    trash = _opening_tags(src, "onClick={() => removeStep(step._id)}")
    assert len(trash) == 1, trash
    assert "aria-label={tEditor('removeStep')}" in trash[0] and "title={tEditor('removeStep')}" in trash[0], trash


# ── mobile layout ───────────────────────────────────────────────────────────────────

# The desktop classes of the footer as they were; below `md` it may grow, wrap the left column
# onto a row of its own (the shipped-skill note, the delete confirmation) and keep the buttons
# on the right. At 390 px the note took 109 px (en) to 157 px (de) of a 64 px footer, and the
# German delete confirmation pushed the save button off the screen.
_FOOTER_DESKTOP = "h-16 border-t border-gray-100 flex items-center justify-between px-6 shrink-0 bg-gray-50/50"
_FOOTER_MOBILE = "max-md:h-auto max-md:min-h-16 max-md:flex-wrap max-md:gap-y-2 max-md:py-2"
# `empty:hidden` stays behind `max-md:`: on a desktop an empty left column has to keep its
# place, or the buttons of the create mode move to the left.
_FOOTER_LEFT = '<div className="max-md:w-full max-md:empty:hidden">'
_FOOTER_RIGHT = '<div className="flex items-center gap-3 max-md:ml-auto">'


def test_the_footer_and_header_fit_a_phone_and_keep_the_desktop():
    """The footers of both editors and the workflow header's Import and Export labels: the
    footer keeps its desktop classes and adds only `max-md:` ones, and the two labels are
    screen-reader only below `md` (the buttons keep their `title`).
    MUTATIONS: drop `max-md:flex-wrap`, or write `empty:hidden` without its prefix, or drop the
    `max-md:sr-only` span of Export - red."""
    for path in (SKILLS, WORKFLOWS):
        src = _src(path)
        footer = f'<div className="{_FOOTER_DESKTOP} {_FOOTER_MOBILE}">'
        assert src.count(footer) == 1, path.name
        after = src[src.index(footer) + len(footer):]
        assert after.lstrip("\n ").split("\n")[0 if path == SKILLS else 1].strip() == _FOOTER_LEFT, path.name
        assert src.count(_FOOTER_RIGHT) == 1, path.name
        assert "className=\"empty:hidden" not in src and " empty:hidden" not in src, path.name
    src = _src(WORKFLOWS)
    for icon, key in (("Upload", "import"), ("Download", "export")):
        assert f"<{icon} size={{14}} /> <span className=\"max-md:sr-only\">{{tEditor('{key}')}}</span>" in src, key
        assert f"title={{tEditor('{key}Title')}}" in src, key


# ── the saved workflow is the same data ─────────────────────────────────────────────

def _block(src, start, end):
    at = src.index(start)
    return src[at:src.index(end, at)]


def test_the_saved_and_exported_workflow_is_unchanged():
    """The description stored for a step left without one stays `Step N` in English: the
    workflow file is shared by every account and the engine prints it in its English progress
    lines. One helper writes it at save and at export; no translator call reaches either
    object, and the outputs stay `step_N_output`. MUTATION: pass `tEditor('stepLabel', ...)`
    as the stored description - red."""
    src = strip_js_comments(_src(WORKFLOWS))
    assert src.count("function storedStepDescription(i: number): string {\n  return `Step ${i + 1}`;\n}") == 1
    assert src.count("description: s.description.trim() || storedStepDescription(i),") == 2
    assert src.count("output:      `step_${i + 1}_output`,") == 2
    for start, end in (("onSave({", "\n    });"), ("const wf = {", "\n    };")):
        payload = _block(src, start, end)
        assert "storedStepDescription(i)" in payload and "tEditor(" not in payload and "tCommon(" not in payload, start
    engine = (ROOT / "vaf" / "workflows" / "engine.py").read_text(encoding="utf-8")
    assert "step_desc = step.description if step.description else step.tool" in engine


# ── a failed render reports every error ─────────────────────────────────────────────

_MANY_ERRORS_SCRIPT = NODE_RENDER_PRELUDE + r"""
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', 'en.json'), 'utf8'));
const t = translatorStubs('en', messages).useTranslations('modals.skills.editor');
for (let i = 0; i < 5000; i++) t('missingKeyNumber' + i);
failOnIntlErrors();
process.stdout.write('not reached');
"""


def test_a_failed_render_reports_every_use_intl_error():
    """`failOnIntlErrors()` writes every message before it exits 3. An asynchronous stderr write
    on a pipe was cut at 65536 bytes by `process.exit()` (1041 of 5000 lines arrived).
    MUTATION: write with `process.stderr.write` again - red."""
    _needs_node()
    res = subprocess.run(["node", "-e", _MANY_ERRORS_SCRIPT, str(WEB)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert res.returncode == 3 and res.stdout == "", (res.returncode, res.stdout[:200])
    assert res.stderr.startswith("use-intl reported:\n"), res.stderr[:200]
    assert len(re.findall(r"missingKeyNumber\d+", res.stderr)) == 5000
    assert "missingKeyNumber4999" in res.stderr


# ── ICU: every value formats with what the editors pass ─────────────────────────────

_ARGS = {
    "modals.skills.editor": {"reupload": {"filename": "bundle.zip"}},
    "modals.workflows.editor": {
        "removeTrigger": {"phrase": "abc"}, "stepLabel": {"number": 2}, "promptPlaceholder": {"number": 2},
        "stepPromptRequired": {"number": 3}, "promptHint": {"example": "{variable}"},
    },
}
_RICH = {"modals.skills.editor": ["uploadHint"], "modals.workflows.editor": []}


def _formatted(namespace, locales=LOCALES):
    _needs_node()
    res = subprocess.run(["node", "-e", ICU_FORMAT_SCRIPT, str(WEB)],
                         input=json.dumps([list(locales), namespace, _ARGS[namespace], _RICH[namespace], ["mono"]]),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.parametrize("namespace", list(NAMESPACES))
def test_every_value_formats_in_every_language(namespace):
    """use-intl's own createTranslator formats every value with the values the editors pass:
    no error, no raw placeholder or tag, the `<mono>` part of the upload hint, and the
    `{variable}` syntax the prompt hint shows exactly once (it arrives as a value, so no
    catalogue escapes a brace). MUTATION: write `'{number}'` into ja `stepLabel` - red."""
    out = _formatted(namespace)
    for locale in LOCALES:
        assert not out[locale]["errors"], (locale, out[locale]["errors"])
        for key, text in out[locale]["shown"].items():
            if key == "promptHint":
                assert text.count("{variable}") == 1, (locale, key, text)
                text = text.replace("{variable}", "")
            assert "{" not in text and "<" not in text and namespace not in text, (locale, key, text)
        for key, values in _ARGS[namespace].items():
            for value in values.values():
                assert str(value) in out[locale]["shown"][key], (locale, key)
        for key in _RICH[namespace]:
            assert "[.zip]" in out[locale]["shown"][key], (locale, key)


# ── the editors as the reader sees them ─────────────────────────────────────────────

_RENDER_SCRIPT = NODE_RENDER_PRELUDE + r"""
const locale = process.argv[2];
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
const stubs = {
  'next-intl': translatorStubs(locale, messages),
  'lucide-react': new Proxy({}, {get: (_, name) => (name === '__esModule' ? undefined : () => null)}),
  '@/lib/utils': {cn: (...a) => a.filter(Boolean).join(' ')},
  '@/hooks/useDialogFocus': {useDialogFocus: () => {}},
  './UserVisibilityPicker': {__esModule: true, default: () => null},
};
const skills = load('components/settings/SkillsEditor.tsx', stubs).default;
const workflows = load('components/settings/WorkflowCreator.tsx', stubs).default;
const base = {onSave() {}, onClose() {}};
const draw = (C, props) => renderToStaticMarkup(React.createElement(C, {...base, ...props}));
const out = {
  skills: [
    draw(skills, {skillId: null, onUploadZip() {}, backendError: 'x', scanBlocked: true}),
    draw(skills, {skillId: 'my_skill', builtin: true, initialData: {name: 'A', description: 'd', source: ''}}),
    draw(skills, {skillId: 'my_skill', onDelete() {}, initialData: {name: 'A', description: 'd', source: ''}}),
  ],
  workflows: [
    draw(workflows, {workflowId: null, availableTools: [],
                     initialData: {triggers: ['abc'], steps: [{input: 'a'}, {input: 'b'}]}}),
    draw(workflows, {workflowId: 'my_workflow', availableTools: [], onDelete() {}, initialData: {name: 'W'}}),
  ],
};
failOnIntlErrors();
process.stdout.write(JSON.stringify(out));
"""

# Keys only a later state draws: the delete confirmation and the re-upload button, which
# appears after an upload the scan refused.
_STATE_ONLY = {"deleteConfirm", "delete", "reupload"}
# Words a language writes the same as English: product and format names, the key name, and
# words German shares with English ("Name", "optional", "Skill", "Workflow").
_SAME_WORD = {"Name", "Skill", "Workflow", "Markdown", "SKILL", "Enter", "optional", "JSON", "json"}


def _english_words():
    """The English words of four letters or more the two editors can show: every value of both
    namespaces and the window titles and `common` words they reuse."""
    en = _catalogue("en")
    texts = [value for namespace in NAMESPACES for value in _dig(en, namespace).values()]
    texts += [en["common"]["cancel"], en["common"]["close"], en["common"]["saveChanges"],
              en["modals"]["skills"]["editorCreateTitle"], en["modals"]["workflows"]["editorCreateTitle"]]
    return set(re.findall(r"[A-Za-z]{4,}", " ".join(texts)))


_ATTRIBUTE = re.compile(r'\b(?:placeholder|title|aria-label)="([^"]*)"')


def _reader_text(markup):
    """What the reader sees or hears: the text between tags and the copy attributes."""
    parts = [re.sub(r"<[^>]+>", " ", markup)] + _ATTRIBUTE.findall(markup)
    return " ".join(" ".join(html.unescape(part).split()) for part in parts)


def _render(locale):
    _needs_node()
    res = subprocess.run(["node", "-e", _RENDER_SCRIPT, str(WEB), locale],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.parametrize("locale", LOCALES)
def test_the_editors_render_in_the_interface_language(locale):
    """Both editors in create and edit mode, rendered by React from the real components with
    the real catalogue: every key the render draws is there as the locale writes it, both X
    buttons carry the locale's Close, and outside English none of the English values is left.
    MUTATION: write `Visibility` back as JSX text - red outside en."""
    out = _render(locale)
    common = _catalogue(locale)["common"]
    shown = {"modals.skills.editor": _formatted("modals.skills.editor", [locale])[locale]["shown"],
             "modals.workflows.editor": _formatted("modals.workflows.editor", [locale])[locale]["shown"]}
    texts = {}
    for namespace, renders in (("modals.skills.editor", out["skills"]), ("modals.workflows.editor", out["workflows"])):
        text = " ".join(_reader_text(markup) for markup in renders)
        texts[namespace] = text
        for key, value in shown[namespace].items():
            if key in _HANDLER_ONLY[namespace] or key in _STATE_ONLY:
                continue
            # Compared without whitespace: a tag the value wraps (`<mono>`) is a gap in the text.
            value = re.sub(r"\s+", "", value.replace("[", "").replace("]", ""))
            assert value in re.sub(r"\s+", "", text), (locale, namespace, key, value)
        assert f'aria-label="{common["close"]}"' in "".join(renders), (locale, namespace)
        assert common["cancel"] in text and common["saveChanges"] in text, (locale, namespace)
    if locale != "en":
        seen = set(re.findall(r"[A-Za-z]{4,}", re.sub(r"\b\w*_\w*\b", " ", " ".join(texts.values()))))
        left = (seen & _english_words()) - _SAME_WORD
        assert not left, (locale, sorted(left))


# The file's `steps` key, which `invalidFile` names in every language.
_IDENTIFIER_WORDS = {"steps"}
# Whole values a language writes exactly as English does: the ID label, German "Name" and
# "(optional)". A value that equals its English one is otherwise left untranslated, whatever
# the length of its words (a Turkish "Add" has no word of four letters).
_SAME_VALUE = {"ID", "Name", "(optional)"}


@pytest.mark.parametrize("locale", [loc for loc in LOCALES if loc != "en"])
def test_no_value_of_either_namespace_is_left_in_english(locale):
    """Every value, also those no first render draws (the delete confirmation, the re-upload
    button, the nine error sentences), holds no English word of the two namespaces. Placeholders
    and tags are left out, and the words a language writes as English does (`_SAME_WORD`, the
    `steps` key) are allowed. A value equal to its English one is refused too, apart from
    `_SAME_VALUE`, which catches the short words the word check skips. MUTATIONS: write "Delete
    this skill?" into de `deleteConfirm`, the English sentence into th `nameRequired`, or "Add"
    into tr `addTrigger` - red."""
    cat, en = _catalogue(locale), _catalogue("en")
    left = {}
    for namespace in NAMESPACES:
        english = _dig(en, namespace)
        for key, value in _dig(cat, namespace).items():
            if value == english[key] and value not in _SAME_VALUE:
                left[f"{namespace}.{key}"] = value
                continue
            text = re.sub(r"\{\w+\}|</?\w+>|\b\w*_\w*\b", " ", value)
            words = (set(re.findall(r"[A-Za-z]{4,}", text)) & _english_words()) - _SAME_WORD - _IDENTIFIER_WORDS
            if words:
                left[f"{namespace}.{key}"] = sorted(words)
    assert not left, (locale, left)


def test_every_same_value_is_still_written_as_english_somewhere():
    """An entry of `_SAME_VALUE` no language uses any more would let a later English value pass
    unseen; drop it when this turns red."""
    en = _catalogue("en")
    used = {value for locale in LOCALES if locale != "en" for namespace in NAMESPACES
            for key, value in _dig(_catalogue(locale), namespace).items() if value == _dig(en, namespace)[key]}
    assert _SAME_VALUE <= used, sorted(_SAME_VALUE - used)
