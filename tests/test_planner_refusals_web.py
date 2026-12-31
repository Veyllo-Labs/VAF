# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A refused note or to-do is said in the calendar window, and what was typed stays: the state the
page keeps (`web/lib/plannerAnswer.ts`, run through node) and where the page and the window use it.
"""
import json
import re
import subprocess
from pathlib import Path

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
    not clear each other. MUTATIONS: let any list clear it; keep one refusal for both kinds - red."""
    notes_refused = {"type": "automation_notes_list", "notes": [], "error": "x", "code": "failed"}
    add_refused = {"type": "create_automation_todo_result", "ok": False, "error": "x", "code": "busy"}
    states = _states(notes_refused, {"type": "automation_todos_list", "todos": []}, add_refused,
                     {"type": "automation_todos_list", "todos": []}, {"type": "automation_notes_list", "notes": []},
                     {"type": "create_automation_todo_result", "ok": True})
    of_list, of_add = {"code": "failed", "ofList": True}, {"code": "busy", "ofList": False}
    assert [s["errors"] for s in states] == [{"notes": of_list}, {"notes": of_list},
                                             {"notes": of_list, "todos": of_add},
                                             {"notes": of_list, "todos": of_add}, {"todos": of_add}, {}]
    assert [s.get("reply") for s in states[1:3]] == [None, {"type": "create_automation_todo_result", "ok": False}]
    assert states[-1]["reply"]["ok"] is True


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


def test_the_popup_closes_on_the_answer_and_not_on_sending():
    """MUTATION: close a popup right after sending - red."""
    src = strip_js_comments((WEB / "components" / "AutomationCalendarModal.tsx").read_text(encoding="utf-8"))
    for send in re.findall(r"onClick=\{\(\) => \{[^}]*sendPlanner\(\{ type: 'create_.*?\n\s*\}\}", src, re.S):
        assert "close" not in send, send
    assert src.count("sendPlanner({ type: 'create_automation_") == 2
    assert src.count("disabled={adds}") == 2
    assert "if (!plannerReply.ok) setAdding(null);" in src
    assert src.count("{plannerNotice('mb-4')}") == 2 and src.count("{plannerNotice('mx-4 mt-3')}") == 1
    assert not re.search(r"\b(e|data|frame)\.error\b", src), "the server's own wording is not for the person"


def test_the_sentence_exists_in_every_language():
    """MUTATION: leave the English sentence in one of them - red."""
    said = {loc: json.loads((WEB / "messages" / f"{loc}.json").read_bytes())["settings"]["automations"]["plannerFailed"]
            for loc in LOCALES}
    assert len(set(said.values())) == len(LOCALES)
    assert not [text for text in said.values() if re.search(r"json|server|\.vaf", text, re.I)]
