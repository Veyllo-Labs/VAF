# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The update dialog while an update runs: how long it waits, and what it says when the files did
not arrive (web/components/settings/UpdateRepairModal.tsx, web/lib/updateWait.ts).

The real component runs in node on the small document of tests/_web_dom.py, with a server and a
clock of the test's own, so nothing here waits. Skipped without node and web/node_modules."""
import json
import re
from pathlib import Path

import pytest
from _web_dom import run_dom

from vaf.core import update_check as uc

ROOT = Path(__file__).resolve().parents[1]
MESSAGES = sorted((ROOT / "web" / "messages").glob("*.json"))

# Opens the dialog with an update that began at minute 0 and plays ``input.steps``: the minute,
# the version the server answers with (null: no answer) and the last result it reports. Returns
# what the dialog shows after each step.
_DIALOG = r"""
let clock = 1_800_000_000_000; const T0 = clock; Date.now = () => clock;
const store = {vaf_update_pending: JSON.stringify({from: '1.0.0', to: '9.9.9', startedAt: T0,
  serverStartedAt: new Date(T0).toISOString()})};
global.sessionStorage = {getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
  removeItem: (k) => { delete store[k]; }};
const ticks = new Map(); let ids = 0;
global.setInterval = (fn, ms) => { ticks.set(++ids, [fn, ms]); return ids; };
global.clearInterval = (id) => ticks.delete(id);
global.setTimeout = () => 0; global.clearTimeout = () => {};
let server = {version: '1.0.0', result: null};
const answer = (body) => ({ok: true, status: 200, json: async () => body});
global.fetch = async (url) => {
  if (server.version === null) throw new TypeError('Failed to fetch');
  if (url.endsWith('/api/version')) return answer({version: server.version});
  if (url.endsWith('/update/check')) return answer({latest: '9.9.9', relevant: true, can_apply: true});
  if (url.endsWith('/update/apply')) return {ok: false, status: 409, json: async () => input.refusal};
  if (url.endsWith('/api/system/update')) return answer({can_apply: true, last_result: server.result});
  return {ok: false, status: 503, json: async () => ({})};      // the services half, not looked at here
};
const t = (key, values) => key + (values ? JSON.stringify(values) : '');
const nothing = () => null;
const icons = new Proxy({}, {get: (_, name) => (name === '__esModule' ? true : nothing)});
const copies = [];
const stubs = {'@/lib/clipboard': {copyText: async (text) => { copies.push(text); return true; }}, 'next-intl': {useTranslations: () => t}, 'reactflow/dist/style.css': {}, 'lucide-react': icons,
  reactflow: {default: nothing, Background: nothing, Controls: nothing, Position: {},
    useNodesState: () => [[], nothing, nothing], useEdgesState: () => [[], nothing, nothing]},
  '@/lib/utils': {getApiBase: () => ''}, '@/lib/themeStore': {useThemeStore: (f) => f({theme: 'light'})}};
if (input.pending) store.vaf_update_pending = input.pending;
if (input.refusal) delete store.vaf_update_pending;
const Dialog = load('components/settings/UpdateRepairModal', stubs).default;
const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); });
const goTo = (step) => {
  clock = T0 + step.at * 60_000;
  server = {version: step.version, result: step.result
    ? {finished_at: new Date(clock).toISOString(), ...step.result} : null};
};
if (input.late) goTo(input.steps[0]);
const {host} = await mount(h(Dialog, {currentUser: {role: 'admin'}, onClose: nothing}));
await settle();
const seen = [];
for (const step of input.steps) {
  goTo(step);
  for (let i = 0; i < 2; i += 1) {
    await act(async () => { for (const [fn, ms] of [...ticks.values()]) if (ms === 2500) await fn(); });
    await settle();
  }
  if (step.press) {
    const button = (n) => (n.tagName === 'BUTTON' && (n.textContent.trim() || n.getAttribute('title')) === step.press ? n
      : [...n.childNodes].map(button).find(Boolean));
    await dispatch(button(host), 'click', {button: 0});
    await settle();
  }
  seen.push(host.textContent);
}
const all = (n, tag) => [...(n.tagName === tag ? [n] : []), ...[...n.childNodes].flatMap((c) => all(c, tag))];
return {seen, pending: 'vaf_update_pending' in store, stored: store.vaf_update_pending ?? null,
  commands: all(host, 'PRE').map((n) => n.textContent), copies};
"""


def _play(*steps, late=False, pending=None, refusal=None):
    steps = [{"version": "1.0.0", "result": None, **s} for s in steps]
    return run_dom(_DIALOG, {"steps": steps, "late": late, "pending": pending, "refusal": refusal}, packages=("react-dom",))


def test_the_dialog_waits_as_long_as_vaf_answers():
    """The old version downloads for 55 minutes, then it is stopped and the new one comes back.
    MUTATION: count ten minutes from the start - red."""
    out = _play({"at": 9}, {"at": 25}, {"at": 55}, {"at": 58, "version": None}, {"at": 59, "version": "9.9.9"})
    assert all("waitingBody" in text for text in out["seen"][:4]), out["seen"]
    assert "doneTitle" in out["seen"][4]


def test_the_dialog_stops_ten_minutes_after_the_last_answer():
    """MUTATION: never look at the time since the last answer - red."""
    out = _play({"at": 20}, {"at": 29, "version": None}, {"at": 31, "version": None})
    assert "waitingBody" in out["seen"][1] and "timeoutTitle" in out["seen"][2]
    assert out["pending"] is False


def test_the_dialog_stops_after_an_hour_all_the_same():
    """MUTATION: drop the limit of the whole wait - red."""
    out = _play({"at": 59}, {"at": 61})
    assert "waitingBody" in out["seen"][0] and "timeoutTitle" in out["seen"][1]


def test_a_dialog_opened_late_shows_how_the_run_ended():
    """MUTATION: look at the time before asking the server - red."""
    out = _play({"at": 90, "result": {"outcome": "failed", "error": "x", "error_code": "package_download"}},
                late=True)
    assert "failedPackageDownload" in out["seen"][0]


@pytest.mark.parametrize("code, key", [
    ("package_checksum", "failedPackageChecksum"), ("package_unavailable", "failedPackageUnavailable"),
    ("package_download", "failedPackageDownload"), (None, None), ("a_later_one", None),
    ("constructor", None)])
@pytest.mark.parametrize("outcome, line", [("failed", "failedNotStarted"), ("rolled_back", "failedRolledBack")])
def test_a_reason_is_a_sentence_and_anything_else_the_updaters_text(code, key, outcome, line):
    """MUTATION: remove one code from the map; show the text beside the sentence - red."""
    result = {"outcome": outcome, "error": "TEXT OF THE UPDATER"}
    out = _play({"at": 1, "result": {**result, "error_code": code} if code else result})["seen"][0]
    assert line in out and "failedLogHint" in out
    assert ("TEXT OF THE UPDATER" in out) is (key is None)
    assert re.findall(r"failedPackage\w+?(?=failedLogHint)", out) == ([key] if key else [])


def test_each_command_to_type_has_a_box_of_its_own():
    """Below the folder it is typed in, and a headline that does not say that all is well.
    MUTATION: keep the headline; one box for all; the folder last; the text of the result
    instead; copy another one than the button's - red."""
    left = {"reason": "WHY", "commands": ["vaf stop", "python -I x", "vaf start"], "folder": "/f", "powershell": True,
            "solve_first": True}
    result = {"outcome": "rolled_back", "error": "TEXT", "error_code": None}
    out = _play({"at": 1, "result": {**result, "by_hand": left}, "press": "copy"},
                {"at": 1, "result": {**result, "by_hand": left}, "press": "copy"})
    text = out["seen"][0]
    assert out["commands"] == left["commands"]
    order = ["failedRolledBackIncomplete", "WHY", "failedCommandsFirst", "failedCommandsLead",
             'failedCommandsFolder{"folder":"/f"}', "1.vaf stop", "2.python -I x", "3.vaf start",
             "failedCommandsPowershell"]
    assert [text.index(part) for part in order] == sorted(text.index(part) for part in order)
    assert "TEXT" not in text
    # The button of the copied one says so, so the next "copy" is the second's.
    assert out["copies"] == ["vaf stop", "python -I x"]
    out = _play({"at": 1, "result": {**result, "outcome": "failed", "by_hand": {
        **left, "powershell": False, "solve_first": False}}})
    assert "failedNotStarted" in out["seen"][0] and "failedCommandsPowershell" not in out["seen"][0]
    assert "failedCommandsFirst" not in out["seen"][0]
    for older in ({}, {"by_hand": None}, {"by_hand": {"commands": []}}):
        out = _play({"at": 1, "result": {**result, **older}})
        assert "TEXT" in out["seen"][0] and out["commands"] == [] and "Incomplete" not in out["seen"][0]


def test_going_on_waiting_outlives_the_dialog():
    """The run of the start counts, whatever is opened when. MUTATION: do not store the wait; take
    its start for the run's - red."""
    first = _play({"at": 59}, {"at": 61, "press": "keepWaiting"})
    assert "waitingBody" in first["seen"][1]
    # The failure came before the button was pressed; the clock of the page is all there is.
    stored = json.dumps({**json.loads(first["stored"]), "serverStartedAt": None})
    early = {"outcome": "failed", "error": "x", "finished_at": "2027-01-15T08:30:00+00:00"}
    again = _play({"at": 70, "result": early}, late=True, pending=stored)
    assert "failedNotStarted" in again["seen"][0]


def test_the_texts_name_the_whole_version():
    """MUTATION: show major.minor, which is the same for both - red."""
    out = _play({"at": 1}, {"at": 2, "result": {"outcome": "rolled_back", "error": "x"}})
    assert 'waitingTitle{"from":"v1.0.0","to":"v9.9.9"}' in out["seen"][0]
    assert 'failedRolledBack{"from":"v1.0.0","to":"v9.9.9"}' in out["seen"][1]
    out = _play({"at": 1, "version": "9.9.9"})
    assert 'doneBody{"version":"v9.9.9"}' in out["seen"][0]
    source = (ROOT / "web/components/settings/UpdateRepairModal.tsx").read_text(encoding="utf-8")
    assert "tM('newVersion', { version: fullVersion(" in source
    assert "tM('updateFinished', { version: fullVersion(" in source


@pytest.mark.parametrize("code, said", [
    ("update_running", "applyAlreadyRunning"), (None, 'applyFailed{"message":"ENGLISH"}')])
def test_a_second_update_is_refused_in_the_persons_language(code, said):
    """MUTATION: show the sentence of the server - red."""
    refusal = {"detail": "ENGLISH", **({"code": code} if code else {})}
    out = _play({"at": 1, "press": "checkForUpdates"}, {"at": 1, "press": "updateNow"},
                {"at": 1, "press": "confirmUpdate"}, refusal=refusal)
    assert said in out["seen"][-1] and ("ENGLISH" in out["seen"][-1]) is (code is None)


def test_every_reason_code_has_a_sentence_in_every_language():
    """The codes are the updater's. MUTATION: add a code there, or drop a sentence - red."""
    source = (ROOT / "web" / "lib" / "updateWait.ts").read_text(encoding="utf-8")
    keys = dict(re.findall(r"\['(package_\w+)', '(\w+)'\]", source))
    assert set(keys) == set(uc.DOWNLOAD_ERROR_CODES.values())
    assert len(MESSAGES) == 7
    for path in MESSAGES:
        texts = json.loads(path.read_text(encoding="utf-8"))["modals"]["updateRepair"]
        sentences = [texts[key] for key in keys.values()]
        assert all(sentences) and len(set(sentences)) == 3, path.name
        assert texts["applyAlreadyRunning"] and texts["failedCommandsFirst"], path.name
        assert not re.search("attack|tamper|angriff|manipul|saldırı|攻击|攻撃|공격|โจมตี", " ".join(sentences), re.I), path.name
