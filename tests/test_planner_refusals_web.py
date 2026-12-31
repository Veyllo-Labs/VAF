# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A refused note or to-do is said in the calendar window, and what was typed stays: the state the
page keeps (`web/lib/plannerAnswer.ts`, run through node), the real window on the small document of
tests/_web_dom.py, and where the page uses them. Skipped without node and web/node_modules.
"""
import json
import re
import subprocess
from pathlib import Path

import pytest
from _web_dom import run_dom
from test_live_view_web import _transpiled
from _web_source import strip_js_comments

WEB = Path(__file__).resolve().parents[1] / "web"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")

_SCRIPT = ("const mod = {exports: {}}; new Function('module', 'exports', process.argv[1])(mod, mod.exports);"
           "const {plannerAnswer, NO_PLANNER_ANSWER} = mod.exports;"
           "const out = []; let s = NO_PLANNER_ANSWER;"
           "for (const f of JSON.parse(process.argv[2])) { s = plannerAnswer(s, f); out.push(s); }"
           "process.stdout.write(JSON.stringify(out));")


def _states(*frames):
    res = subprocess.run(["node", "-e", _SCRIPT, _transpiled(WEB / "lib" / "plannerAnswer.ts"), json.dumps(frames)],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_a_refusal_stands_until_that_kind_works():
    """A list that arrives clears a list's refusal and not one a change left; notes and to-dos do
    not clear each other, and a list refused after a change does not take its place. MUTATIONS: let
    any list clear it; keep one refusal for both kinds; one place for a change and the list - red."""
    notes_refused = {"type": "automation_notes_list", "notes": [], "error": "x", "code": "failed"}
    add_refused = {"type": "create_automation_todo_result", "ok": False, "error": "x", "code": "busy"}
    states = _states(notes_refused, {"type": "automation_todos_list", "todos": []}, add_refused,
                     {"type": "automation_todos_list", "todos": []}, {"type": "automation_notes_list", "notes": []},
                     {**notes_refused, "type": "automation_todos_list"}, {"type": "automation_todos_list", "todos": []},
                     {"type": "create_automation_todo_result", "ok": True, "client_id": "i"})
    of_list, of_add = {"code": "failed", "ofList": True}, {"code": "busy", "ofList": False}
    assert [s["errors"] for s in states] == [{"notesList": of_list}, {"notesList": of_list},
                                             {"notesList": of_list, "todos": of_add},
                                             {"notesList": of_list, "todos": of_add}, {"todos": of_add},
                                             {"todos": of_add, "todosList": of_list}, {"todos": of_add}, {}]
    assert [s.get("reply") for s in states[1:3]] == [None, {"ok": False}]
    assert states[-1]["reply"] == {"ok": True, "clientId": "i"}


def test_a_change_that_works_clears_the_refusal_of_the_list_too():
    """The file was read for it. MUTATION: clear only the change's own - red."""
    states = _states({"type": "automation_notes_list", "notes": [], "error": "x", "code": "failed"},
                     {"type": "delete_automation_note_result", "ok": True, "id": "a"})
    assert states[-1]["errors"] == {}


def test_the_page_reads_all_seven_answers():
    """MUTATION: ask for `ok === true` in the branch of any `*_result` again - red."""
    src = strip_js_comments((WEB / "app" / "page.tsx").read_text(encoding="utf-8"))
    for frame in ("automation_notes_list", "automation_todos_list", "create_automation_note_result",
                  "create_automation_todo_result", "update_automation_todo_result",
                  "delete_automation_note_result", "delete_automation_todo_result"):
        assert re.search(r"else if \(data\.type === '" + frame + r"'\) \{\s*"
                         r"setPlannerState\(prev => plannerAnswer\(prev, data\)\);", src), frame
    assert src.count("plannerState={plannerState}") == 2
    assert src.count("onSendPlannerMessage={sendPlannerMessage}") == 2
    settings = (WEB / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert settings.count("plannerState={plannerState}") == 1


def test_a_list_that_was_refused_leaves_the_shown_one():
    """MUTATION: set the list of the page from a frame with an `error` - red."""
    src = strip_js_comments((WEB / "app" / "page.tsx").read_text(encoding="utf-8"))
    for name in ("Notes", "Todos"):
        kind = name.lower()
        assert re.findall(r"(.*)setAutomation" + name + r"\(Array", src) == ["                    if (!data.error) "]
        assert f"if (!data.error) setAutomation{name}(Array.isArray(data.{kind}) ? data.{kind} : []);" in src


# Plays ``input.steps`` in the window: what a person does and what the server answers. `answer`
# names the entry it is for by the number of its sending. Returns, after each step, the texts in
# the popup's fields (null without a popup), the lines of the notices and whether Add can be pressed.
_WINDOW = r"""
const timers = new Map(); let ids = 0;
window.setTimeout = (fn) => { timers.set(++ids, fn); return ids; };
window.clearTimeout = (id) => timers.delete(id);
window.setInterval = () => 0; window.clearInterval = () => {};
global.fetch = async () => ({ok: true, status: 200, json: async () => ({events: [], accounts: [], settings: {}})});
const nothing = () => null;
const icons = new Proxy({}, {get: (_, name) => (name === '__esModule' ? true : nothing)});
const t = Object.assign((key) => key, {rich: (key) => key, has: () => true});
const stubs = {'next-intl': {useTranslations: () => t, useLocale: () => 'en'}, 'lucide-react': icons,
  '@/lib/utils': {cn: (...c) => c.filter(Boolean).join(' '), getApiBase: () => ''},
  '@/hooks/useIsMobile': {useIsMobile: () => false}, '@/hooks/useEscapeLayer': {useEscapeLayer: nothing},
  '@/components/ui/ConfirmDialog': {__esModule: true, default: nothing},
  './CreateAutomationPopup': {__esModule: true, default: nothing}};
const {plannerAnswer, NO_PLANNER_ANSWER} = load('lib/plannerAnswer');
const Window = load('components/AutomationCalendarModal', stubs).default;
let state = NO_PLANNER_ANSWER, open = true, online = true; const sent = [];
const props = () => ({isOpen: open, onClose: nothing, plannerState: state,
  onSendPlannerMessage: (m) => { if (online) sent.push(m); return online; }});
const view = await mount(h(Window, props()));
const draw = () => view.render(h(Window, props()));
const all = (n, test) => [...(test(n) ? [n] : []), ...n.childNodes.flatMap((c) => all(c, test))];
const attr = (n, k) => (n.getAttribute ? n.getAttribute(k) : null);
const popup = () => all(view.host, (n) => (attr(n, 'class') || '').includes('max-w-md'))[0] || null;
const fields = () => all(popup(), (n) => n.tagName === 'INPUT' || n.tagName === 'TEXTAREA');
const press = (root, text) => dispatch(all(root, (n) => n.tagName === 'BUTTON' && n.textContent.trim() === text)[0], 'click', {button: 0});
const propsOf = (n) => n[Object.keys(n).find((k) => k.startsWith('__reactProps'))];
const seen = [];
for (const [what, arg] of input.steps) {
  if (what === 'open') await press(view.host, arg + '.add');
  else if (what === 'type') await act(async () => { for (const f of fields()) if (propsOf(f).placeholder.endsWith(arg[0])) propsOf(f).onChange({target: {value: arg[1]}}); });
  else if (what === 'add') await press(popup(), 'add');
  else if (what === 'cancel') await press(popup(), 'createPopup.cancel');
  else if (what === 'wait') await act(async () => { for (const [id, fn] of [...timers]) { timers.delete(id); fn(); } });
  else if (what === 'online') online = arg;
  else if (what === 'shown') { open = arg; await draw(); }
  else if (what === 'answer') { const m = sent[arg.to]; state = plannerAnswer(state, {type: m.type + '_result', client_id: m.client_id, ...arg}); await draw(); }
  else if (what === 'frame') { state = plannerAnswer(state, arg); await draw(); }
  const lines = [...new Set(all(view.host, (n) => attr(n, 'role') === 'alert').flatMap((n) => n.childNodes.map((p) => p.textContent)))];
  const locked = popup() ? [...new Set(fields().map((f) => !!propsOf(f).readOnly))].join() : null;
  seen.push({locked, text: popup() ? fields().map((f) => propsOf(f).value).join('|') : null,
    lines, free: popup() ? !propsOf(all(popup(), (n) => n.tagName === 'BUTTON' && n.textContent.trim() === 'add')[0]).disabled : null});
}
return {seen, sent};
"""


def _play(*steps):
    return run_dom(_WINDOW, {"steps": steps}, packages=("react-dom",))


NOTE = [["open", "notes"], ["type", ["contentPlaceholder", "milk"]], ["add", None]]
TODO = [["open", "todo"], ["type", ["textPlaceholder", "milk"]], ["add", None]]
OK, REFUSED = {"to": 0, "ok": True}, {"to": 0, "ok": False, "error": "x", "code": "failed"}


@pytest.mark.parametrize("steps, text", [(NOTE, "|milk"), (TODO, "milk|")])
def test_the_popup_closes_on_the_answer_and_not_on_sending(steps, text):
    """And a refusal keeps the text. MUTATIONS, for either popup: close it right after sending;
    never close it on `ok`; close it on a refusal; let the text be edited while waiting - red."""
    out = _play(*steps, ["answer", OK])["seen"]
    assert out[-2] == {"text": text, "lines": [], "free": False, "locked": "true"}
    assert out[-1]["text"] is None
    out = _play(*steps, ["answer", REFUSED])["seen"][-1]
    assert out == {"text": text, "lines": ["plannerFailed"], "free": True, "locked": "false"}


def test_an_answer_belongs_to_the_entry_it_names():
    """The first note is given up and a second one sent. MUTATION: compare no `client_id` in the
    window - red."""
    again = [["cancel", None], ["open", "notes"], ["type", ["contentPlaceholder", "bread"]], ["add", None]]
    out = _play(*NOTE, *again, ["answer", OK], ["answer", {**OK, "to": 1}])
    assert [s["text"] for s in out["seen"][-2:]] == ["|bread", None]
    assert out["seen"][-2]["free"] is False
    assert len({m["client_id"] for m in out["sent"]}) == 2


def test_after_ten_seconds_the_popup_says_that_no_answer_came():
    """Not that VAF is busy: nobody knows. The late answer closes the popup, but not over a text
    edited since. MUTATIONS: say `busy`; keep waiting after an edit - red."""
    out = _play(*NOTE, ["wait", None], ["answer", OK])["seen"]
    assert out[-2] == {"text": "|milk", "lines": ["plannerNoAnswer"], "free": True, "locked": "false"}
    assert out[-1]["text"] is None
    out = _play(*NOTE, ["wait", None], ["type", ["contentPlaceholder", "milk, eggs"]], ["answer", OK])["seen"]
    assert out[-1] == {"text": "|milk, eggs", "lines": [], "free": True, "locked": "false"}


def test_a_retry_that_cannot_be_sent_keeps_waiting_for_the_first():
    """The first sending may still be saved: that is what the popup says, and its answer closes the
    unchanged popup and leaves no notice. MUTATIONS: stop waiting when the retry is not sent; keep
    `plannerUnsent` after the answer; say beside it that nothing was changed - red."""
    retry = [*NOTE, ["wait", None], ["online", False], ["add", None]]
    out = _play(*retry, ["answer", OK])["seen"]
    assert out[-2] == {"text": "|milk", "lines": ["plannerNoAnswer"], "free": True, "locked": "false"}
    assert (out[-1]["text"], out[-1]["lines"]) == (None, [])


def test_an_old_copy_that_stays_is_named_as_the_reason():
    """MUTATION: drop `old_copy_left` from the causes the window names - red."""
    refused = {"type": "delete_automation_note_result", "ok": False, "error": "x", "code": "old_copy_left"}
    assert _play(["frame", refused])["seen"][-1]["lines"] == ["old_copy_left"]


def test_what_could_not_be_sent_is_said_and_stays():
    """MUTATION: drop `setPlannerUnsent(!sent)` - red."""
    out = _play(["online", False], *NOTE)["seen"][-1]
    assert out == {"text": "|milk", "lines": ["plannerFailed"], "free": True, "locked": "false"}


@pytest.mark.parametrize("reopen", [
    [["cancel", None], ["open", "notes"]], [["cancel", None], ["open", "todo"]],
    [["cancel", None], ["shown", False], ["shown", True]]])
@pytest.mark.parametrize("refusal", [[["online", False], *NOTE], [*NOTE, ["answer", REFUSED]]])
def test_opening_the_calendar_or_a_popup_starts_without_the_old_refusal(refusal, reopen):
    """Also after an unrelated answer. MUTATIONS: forget it at only two of the three places; forget
    only one of the two kinds; copy the refusals that stand in `plannerAnswer` - red."""
    out = _play(*refusal, *reopen, ["frame", {"type": "automation_todos_list", "todos": []}])["seen"]
    assert out[len(refusal) - 1]["lines"] == ["plannerFailed"] and out[-1]["lines"] == []


def test_a_list_that_cannot_be_read_is_still_said_after_opening():
    """It is no answer to something the person did. MUTATION: forget the refusals of a list too - red."""
    refused = {"type": "automation_notes_list", "notes": [], "error": "x", "code": "failed"}
    out = _play(["frame", refused], ["open", "notes"])["seen"]
    assert [s["lines"] for s in out] == [["plannerFailed"]] * 2


def test_the_servers_own_wording_is_not_shown():
    """MUTATION: show `error` of a frame in the window - red."""
    src = strip_js_comments((WEB / "components" / "AutomationCalendarModal.tsx").read_text(encoding="utf-8"))
    assert src.count("{plannerNotice('mb-4')}") == 2 and src.count("{plannerNotice('mx-4 mt-3')}") == 1
    assert not re.search(r"\b(e|data|frame)\.error\b", src)


@pytest.mark.parametrize("key", ["plannerFailed", "plannerNoAnswer"])
def test_the_sentence_exists_in_every_language(key):
    """MUTATION: leave the English sentence in one of them - red."""
    said = {loc: json.loads((WEB / "messages" / f"{loc}.json").read_bytes())["settings"]["automations"][key]
            for loc in LOCALES}
    assert len(set(said.values())) == len(LOCALES)
    assert not [text for text in said.values() if re.search(r"json|server|\.vaf", text, re.I)]
