# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The pages ask what becomes of paired Veyllo Apps: an administrator's reset
(web/components/settings/ResetAccountDialog.tsx) and the own password (AccountSection.tsx).

The real components run in node on the small document of tests/_web_dom.py against a server of the
test's own; the texts are their keys. Skipped without node and web/node_modules."""
import json
import re

import pytest
from _web_dom import run_dom
from test_account_end_web import MESSAGES, ROOT

_PAGE = r"""
Element.prototype.querySelectorAll = () => [];
Object.defineProperty(Element.prototype, 'type', {configurable: true,      // React asks a radio button for it
  get() { return this.getAttribute('type'); }, set(v) { this.setAttribute('type', v); }});
document.location = {origin: ''};
const calls = [], left = {...input.server};
global.fetch = async (url, init = {}) => {
  const call = (init.method || 'GET') + ' ' + url.replace(/^.*\/api\//, '');
  calls.push([call, init.body ? JSON.parse(init.body) : null]);
  if (!(call in left)) throw new Error('not expected: ' + call);
  const got = left[call];
  if (got === null) throw new TypeError('Failed to fetch');
  return {ok: got[0] < 400, status: got[0], json: async () => got[1]};
};
const t = (key, values) => key + (values ? JSON.stringify(values) : '');
t.has = () => false; t.raw = () => null;
const nothing = () => null;
const stubs = {'next-intl': {useTranslations: () => t, useLocale: () => 'en'},
  'lucide-react': new Proxy({}, {get: (_, n) => (n === '__esModule' ? true : nothing)}),
  '@/hooks/useDialogFocus': {useDialogFocus: nothing}, '@/hooks/useEscapeLayer': {useEscapeLayer: nothing}};
const component = load('components/settings/' + input.component, stubs).default;
const events = [];
const say = (word) => (x) => events.push(x === undefined ? word : [word, x]);
const {host} = await mount(h(component, {...input.props, onClose: () => events.push('closed'), onDone: say('done'), onAppsGone: say('apps gone')}));
const settle = () => act(async () => { for (let i = 0; i < 40; i += 1) await Promise.resolve(); });
await settle();
const all = (n) => [n, ...[...n.childNodes].flatMap(all)];
const both = () => [...all(host), ...all(document.body)];
const look = () => ({text: host.textContent + document.body.textContent,
  alerts: both().filter((n) => n.nodeType === 1 && n.getAttribute('role') === 'alert').map((n) => n.textContent),
  chosen: both().filter((n) => n.nodeName === 'INPUT' && n.getAttribute('type') === 'radio' && n.checked).map((n) => n.getAttribute('value') ?? n.value)});
const seen = [look()];
for (const step of input.steps) {
  if (step === 'submit') await dispatch(both().find((n) => n.nodeName === 'FORM'), 'submit', {});
  else if (step.startsWith('type:')) {
    const [, id, text] = step.split(':'); const box = both().find((n) => n.nodeName === 'INPUT' && n.getAttribute('id') === id);
    const key = Object.keys(box).find((k) => k.startsWith('__reactProps'));
    await act(async () => box[key].onChange({target: {value: text}}));
  } else {
    const hit = both().reverse().find((n) => step.startsWith('radio:') ? n.nodeName === 'INPUT' && (n.getAttribute('value') ?? n.value) === step.slice(6)
      : n.nodeName === 'BUTTON' && n.textContent.trim() === step.replace('press:', ''));
    if (!hit) throw new Error('nothing to press: ' + step + ' in ' + look().text);
    if (hit.nodeName === 'INPUT') hit.checked = true;
    await dispatch(hit, 'click', {button: 0});
  }
  await settle();
  seen.push(look());
}
return {seen, calls, events};
"""

DONE = {"temporary_password": "tmp-1", "apps_disconnected": 0}


def _reset(steps, *, paired=2, what="password", answer=(200, DONE)):
    return run_dom(_PAGE, {"component": "ResetAccountDialog.tsx", "steps": steps,
                           "props": {"user": {"id": "7", "username": "alice", "paired_apps": paired}, "what": what},
                           "server": {"POST users/7/reset-password": answer, "POST users/7/reset-2fa": answer}})


@pytest.mark.parametrize("what,route", [("password", "reset-password"), ("twofa", "reset-2fa")])
def test_an_administrator_is_asked_and_keep_is_chosen(what, route):
    """The number, never a name. MUTATIONS: "disconnect" preselected; send true whatever was chosen - red."""
    got = _reset(["reset"], what=what)
    assert got["seen"][0]["chosen"] == ["keep"] and 'paired{"count":2}' in got["seen"][0]["text"]
    assert "disconnectDesc" in got["seen"][0]["text"]
    assert got["calls"] == [[f"POST users/7/{route}", {"disconnect_apps": False}]]
    assert got["events"] == [["done", DONE], "closed"]


def test_without_a_paired_app_nothing_is_asked():
    """MUTATION: show the choice for 0, or for an older server without the number - red."""
    for paired in (0, None):
        got = _reset([], paired=paired)["seen"][0]
        asked = "question" in got["text"]
        assert asked is (paired is None)                 # null: the list could not be read
        assert "unknown" in got["text"] if asked else got["chosen"] == []


def test_disconnecting_says_how_many_went():
    """MUTATION: close without saying it - red."""
    got = _reset(["radio:disconnect", "reset", "close"], answer=(200, {**DONE, "apps_disconnected": 2}))
    assert got["calls"] == [["POST users/7/reset-password", {"disconnect_apps": True}]]
    assert 'disconnected{"count":2}' in got["seen"][2]["text"] and got["seen"][2]["alerts"] == []
    assert got["events"][-1] == "closed" and got["events"][0][0] == "done"


def test_a_failed_disconnect_is_said_and_the_reset_stands():
    """MUTATION: read null as 0 - red."""
    got = _reset(["radio:disconnect", "reset"], answer=(200, {**DONE, "apps_disconnected": None}))
    assert got["seen"][2]["alerts"] == ["failed"] and "passwordResetDone" in got["seen"][2]["text"]
    assert got["events"] == [["done", {**DONE, "apps_disconnected": None}]]


def test_a_refused_reset_says_so_and_changes_nothing():
    for answer, said in (((500, {"detail": "no database"}), "no database"), (None, "resetPasswordFailed")):
        got = _reset(["reset"], answer=answer)
        assert got["seen"][1]["alerts"] == [said] and got["events"] == []


TYPED = ["type:acct-current:old-password-12", "type:acct-new:new-password-34", "type:acct-repeat:new-password-34", "submit"]


def _own(steps, devices, answer=None):
    return run_dom(_PAGE, {"component": "AccountSection.tsx", "props": {}, "steps": TYPED + steps, "server": {
        "GET app-link/devices": devices,
        "POST auth/change-password": [200, answer or {"ok": True, "apps_disconnected": 0}]}})


def _sent(got):
    return [body["disconnect_apps"] for call, body in got["calls"] if call.startswith("POST")]


def test_your_own_password_asks_with_the_names():
    """MUTATION: change the password before the answer, or keep not preselected - red."""
    phones = [200, {"devices": [{"id": "1", "model": "Pixel 9"}, {"id": "2", "model": "Tablet"}]}]
    got = _own([], phones)
    assert _sent(got) == [] and got["seen"][-1]["chosen"] == ["keep"]
    assert 'pairedOwn{"count":2} Pixel 9, Tablet' in got["seen"][-1]["text"]
    got = _own(["press:submit"], phones)
    assert _sent(got) == [False] and got["events"] == [] and "changed" in got["seen"][-1]["text"]
    got = _own(["press:cancel"], phones)
    assert _sent(got) == [] and "question" not in got["seen"][-1]["text"]


def test_your_own_password_says_what_became_of_the_apps():
    """MUTATIONS: read null as 0; do not tell the device list below - red."""
    phones = [200, {"devices": [{"id": "1", "model": "Pixel 9"}]}]
    got = _own(["radio:disconnect", "press:submit"], phones, {"ok": True, "apps_disconnected": 1})
    assert _sent(got) == [True] and got["events"] == ["apps gone"]
    assert 'changed disconnected{"count":1}' in got["seen"][-1]["text"] and got["seen"][-1]["alerts"] == []
    got = _own(["radio:disconnect", "press:submit"], phones, {"ok": True, "apps_disconnected": None})
    assert got["events"] == [] and got["seen"][-1]["alerts"] == ["failedOwn"]
    assert "changed" in got["seen"][-1]["text"]


def test_your_own_password_without_an_app_changes_at_once():
    """MUTATION: ask anyway - red."""
    got = _own([], [200, {"devices": []}])
    assert _sent(got) == [False] and "question" not in got["seen"][-1]["text"] and got["events"] == []


def test_your_own_password_asks_when_the_list_cannot_be_read():
    """MUTATION: read an unreadable list, or no answer, as none - red."""
    for devices in ([200, {"devices": [], "unreadable": True}], [500, {}], None):
        got = _own([], devices)
        assert _sent(got) == [] and "unknown" in got["seen"][-1]["text"], devices


def test_every_language_has_every_sentence_and_names_the_veyllo_app():
    assert len(MESSAGES) == 7
    english = json.loads((ROOT / "web/messages/en.json").read_bytes())
    for path in MESSAGES:
        m = json.loads(path.read_bytes())
        own = m["appsAfterReset"]
        assert set(own) == set(english["appsAfterReset"]) and all(own.values()), path.stem
        assert "Veyllo App" in own["question"] and "Handy" not in json.dumps(own, ensure_ascii=False)
        for key in ("paired", "pairedOwn", "disconnected"):
            assert "{count, plural," in own[key], (path.stem, key)
        # Where it says to go is what the page calls that place.
        assert m["settings"]["tabs"]["connections"] in own["failed"], path.stem
        assert m["account"]["devicesTitle"] in own["failedOwn"], path.stem
        assert "vaf devices remove" in own["failed"]


def test_the_editor_opens_the_dialog_and_the_device_list_is_read_again():
    """MUTATION: the browser's own confirm back, or the list not read again - red."""
    source = (ROOT / "web/components/SettingsModal.tsx").read_bytes().decode("utf-8")
    assert "confirmResetPassword" not in source and "confirmResetTwoFa" not in source
    assert len(re.findall(r"setResetting\(\{ user: editingUser, what: '(?:password|twofa)' \}\)", source)) == 2
    assert "onAppsGone={() => setAppsGone(n => n + 1)}" in source and "<SessionsSection key={appsGone} />" in source
