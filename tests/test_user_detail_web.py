# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The account window of the user manager says what is stored.

It used to list six tools and three workflows that exist nowhere, with switches that did nothing, a
made-up "24.5 MB" and an access level that was always empty. It reads the two stored lists with the
picker's own rules now (`web/lib/accessPresets.ts`). Here the real component, cut out of
SettingsModal.tsx as it stands, is rendered with the real message files. Skipped without node or
web/node_modules; the last two tests always run.
"""
import json
import re
from html import unescape

import pytest
from _web_source import strip_js_comments
from test_user_access_picker_web import SETTINGS, WEB, _lf, _node, _source

LOCALES = sorted(f.stem for f in (WEB / "messages").glob("*.json"))
WORKFLOWS = [{"id": "wf_morning", "name": "Morning <brief>"}, {"id": "wf_other", "name": "Other"}]


def _messages(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes().decode("utf-8"))["modals"]


def _component(text):
    text = _lf(text)
    start = text.index("function StoredAccess(")
    return text[start:text.index("\n}\n", start) + 3]


_RENDER = r"""
const src = "import React from 'react';\nimport { useTranslations } from 'next-intl';\n" +
  "import { Cpu, Workflow } from 'lucide-react';\n" +
  "import { emptyListMeaning, ticked } from '@/lib/accessPresets';\nexport " + input.component;
const {renderToStaticMarkup} = req('react-dom/server');
return input.cases.map(([locale, role, tools, workflows, sealed]) => {
  const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
  const t = (ns) => (key) => {
    const value = key.split('.').reduce((o, k) => (o || {})[k], messages[ns]);
    if (typeof value !== 'string') throw new Error('missing message ' + ns + '.' + key);
    return value;
  };
  const section = load(src, {'next-intl': {useTranslations: t}, '@/lib/accessPresets': lib,
    'lucide-react': {Cpu: () => null, Workflow: () => null}});
  return renderToStaticMarkup(h(section.StoredAccess,
    {role, sealed: sealed !== false, storedTools: tools, storedWorkflows: workflows, workflows: input.workflows}));
});
"""


def _shown(*cases):
    """Per case: the headings, the names and the sentences a person reads."""
    pages = _node(_RENDER, {"component": _component(_source(SETTINGS)), "cases": cases, "workflows": WORKFLOWS})

    def texts(tag, page):
        return [unescape(re.sub("<[^>]+>", "", m)).strip() for m in re.findall(f"<{tag}[ >].*?</{tag}>", page)]

    assert not any(re.search("<(button|input|select)|role=", page) for page in pages), "nothing is set here"
    return [[texts(tag, page) for tag in ("h4", "li", "p")] for page in pages]


@pytest.mark.parametrize("locale", LOCALES)
def test_the_window_says_what_is_stored(locale):
    """MUTATIONS: show the stored list without `ticked`; a workflow by its id; the sentence for no
    limit in place of the one for nothing; the lists for an administrator; a record changed outside
    VAF shown like any other - red each."""
    said, own = _messages(locale)["addUser"], _messages(locale)["userDetail"]
    heads = [own["authorizedTools"], own["activeWorkflows"]]
    names, free, nothing, blank, admin, shouting = _shown(
        (locale, "User", ["web_search", "mcp_notes_read"], ["wf_morning", "wf_gone"]),
        (locale, "User", [], []),
        (locale, "User", ["!none"], ["!none"]),
        (locale, "Guest", ["web", " ", "!none"], [""]),
        (locale, "admin", ["web_search"], []),
        (locale, "Admin", ["!none"], ["!none"]))
    [broken] = _shown((locale, "User", ["web_search"], [], False))
    assert broken == [heads, ["web_search"], [own["notInEffect"], said["noWorkflowLimit"]]]
    assert names == [heads, ["web_search", "mcp_notes_read", "Morning <brief>", "wf_gone"], []]
    assert free == [heads, [], [said["noToolLimit"], said["noWorkflowLimit"]]]
    assert nothing == [heads, [], [said["noToolsChosen"], said["noWorkflowsChosen"]]]
    assert blank == [heads, ["web"], [said["noWorkflowsChosen"]]]
    assert admin == shouting == [[], [], [own["adminUnlimited"]]]


def test_the_window_invents_nothing():
    """MUTATION: the old tile or one of the old lists back - red."""
    code = strip_js_comments(_source(SETTINGS))
    window = code[code.index("{selectedUser && ("):]
    window = window[:window.index("\n            )}\n")]
    assert window.count("<StoredAccess") == 1
    call = window.split("<StoredAccess")[1].split("/>")[0]
    for given in ("role={selectedUser.role}", "storedTools={selectedUser.tools}",
                  "storedWorkflows={selectedUser.workflows}", "workflows={workflows}",
                  "sealed={selectedUser.sealed !== false}"):
        assert given in call
    assert "<Switch" not in window and "selectedUser.access}" not in window
    assert not re.search(r"\d MB|\['", window), "a figure or a list written into the window"


def test_no_language_keeps_a_word_of_what_is_gone():
    assert len(LOCALES) == 7
    for locale in LOCALES:
        own = _messages(locale)["userDetail"]
        assert set(own) == {"lastActive", "activeAccount", "authorizedTools", "activeWorkflows",
                            "adminUnlimited", "notInEffect", "editUser"}, locale
        assert all(own.values())
        if locale != "en":
            english = _messages("en")["userDetail"]
            assert all(own[key] != english[key] for key in own), locale


def _between(code, start, end):
    window = code[code.index(start):]
    return window[:window.index(end)]


def test_a_long_name_keeps_the_close_button_inside():
    """Up to 50 characters without a break: the name wraps, the header grows, the avatar and the
    close button keep their size, the badges move to a second line. Measured in a browser at 320,
    390 and 1280 px; without these classes the close button was outside the window at each.
    MUTATIONS: one of the classes gone, or the fixed height back - red each."""
    code = strip_js_comments(_source(SETTINGS))
    for opener, name, badges in (("{selectedUser && (", "{selectedUser.username}</h2>", True),
                                 ("{editingUser && (", "{editingUser.username}</p>", False)):
        window = _between(code, opener, "\n            )}\n")
        header = window[:window.index("<X size")]
        before = header[:header.index(name)]
        assert "[overflow-wrap:anywhere]" in re.findall(r'className="([^"]*)"', before)[-1].split()
        assert before.count('<div className="min-w-0">') == 1, "the text block may shrink"
        assert re.search(r'gap-\d min-w-0">', before), "the row around it may shrink"
        assert re.search(r'"w-1\d h-1\d shrink-0 rounded-full', before)
        assert "shrink-0" in re.findall(r'<button [^\n]*className="([^"]*)"', header)[-1].split()
        assert "h-20" not in " ".join(re.findall(r'className="([^"]*)"', header)).split(), "the header grows with the name"
        if badges:
            assert "flex-wrap" in re.search(r'</h2>\s*<div className="([^"]*)"', header)[1].split()


def test_the_buttons_at_the_bottom_wrap_on_a_phone():
    """MUTATIONS: `flex-wrap` gone from one of the two rows, the fixed height back, `mr-auto` gone - red each."""
    code = strip_js_comments(_source(SETTINGS))
    account = _between(code, "{selectedUser && (", "\n            )}\n")
    editor = _between(code, "{editingUser && (", "\n            )}\n")
    for window in (account, editor):
        footer = re.findall(r'<div className="([^"]*border-t [^"]*)"', window)[-1].split()
        assert "flex-wrap" in footer and "h-20" not in footer
    delete = re.search(r'setDeletingUser\(editingUser\.stored\)[^\n]*className="([^"]*)"', editor)[1].split()
    assert "mr-auto" in delete, "delete stands apart from cancel and save"
