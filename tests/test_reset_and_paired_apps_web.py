# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The pages ask what becomes of paired Veyllo Apps: an administrator's reset
(web/components/settings/ResetAccountDialog.tsx), the own password (AccountSection.tsx) and a new
authenticator app (SecondFactorSection.tsx).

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
const events = [], kept = {}, waiting = [];
global.localStorage = {getItem: (k) => kept[k] ?? null, setItem: (k, v) => { kept[k] = v; }, removeItem: (k) => { delete kept[k]; }};
window.location = {origin: '', replace: (to) => events.push('goes to ' + to)};
const calls = [], left = {...input.server};
global.fetch = async (url, init = {}) => {
  const call = (init.method || 'GET') + ' ' + url.replace(/^.*\/api\//, '');
  calls.push([call, init.body ? JSON.parse(init.body) : null]);
  if (!(call in left)) throw new Error('not expected: ' + call);
  if (input.ends === call) events.push(own.staysHere() ? 'the page stays' : 'the page leaves');
  if ((input.slow || []).includes(call)) await new Promise((go) => waiting.push(go));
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
const own = load('lib/ownSignOut.ts', stubs);
stubs['@/lib/ownSignOut'] = own;
const component = load('components/settings/' + input.component, stubs).default;
const say = (word) => (x) => events.push(x === undefined ? word : [word, x]);
global.confirm = (text) => { events.push(['asked', text]); return input.yes; };
global.alert = (text) => events.push(['told', text]);
const shown = (props) => h(component, {key: props.user?.id, ...props, onClose: () => events.push('closed'), onDone: say('done'), onAppsGone: say('apps gone')});
const {host, render} = await mount(shown(input.props));
const settle = () => act(async () => { for (let i = 0; i < 40; i += 1) await Promise.resolve(); });
await settle();
const all = (n) => [n, ...[...n.childNodes].flatMap(all)];
const both = () => [...all(host), ...all(document.body)];
const look = () => ({text: host.textContent + document.body.textContent,
  disabled: both().filter((n) => n.nodeName === 'BUTTON' && n.getAttribute('disabled') !== null).map((n) => n.textContent.trim()),
  described: both().filter((n) => n.nodeType === 1 && n.getAttribute('role') === 'dialog').map((n) => (n.getAttribute('aria-describedby') || '')
    .split(' ').map((id) => both().find((o) => o.nodeType === 1 && o.getAttribute('id') === id)?.textContent ?? '').join(' ')),
  dialogs: both().filter((n) => n.nodeType === 1 && n.getAttribute('role') === 'dialog').map((n) => n.textContent),
  focus: document.activeElement?.textContent ?? '',
  alerts: both().filter((n) => n.nodeType === 1 && n.getAttribute('role') === 'alert').map((n) => n.textContent),
  chosen: both().filter((n) => n.nodeName === 'INPUT' && n.getAttribute('type') === 'radio' && n.checked).map((n) => n.getAttribute('value') ?? n.value)});
const seen = [look()];
for (const step of input.steps) {
  if (step === 'go on') await act(async () => { waiting.splice(0).forEach((go) => go()); });
  else if (step === 'gone') await render(null);
  else if (step.startsWith('user:')) { const [, id, username] = step.split(':'); await render(shown({user: {id, username}})); }
  else if (step === 'submit') await dispatch(both().filter((n) => n.nodeName === 'FORM').pop(), 'submit', {});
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
return {seen, calls, events, holds: own.staysHere()};
"""

DONE = {"temporary_password": "tmp-1", "apps_disconnected": 0}


def _reset(steps, *, paired=2, what="password", answer=(200, DONE), user=None, slow=()):
    """The list in the page says 0: what counts is what the server says when the dialog opens."""
    return run_dom(_PAGE, {"component": "ResetAccountDialog.tsx", "steps": steps, "slow": list(slow),
                           "props": {"user": {"id": "7", "username": "alice", "paired_apps": 0}, "what": what},
                           "server": {"GET users/7": user or [200, {"paired_apps": paired}],
                                      "POST users/7/reset-password": answer, "POST users/7/reset-2fa": answer}})


@pytest.mark.parametrize("what,route", [("password", "reset-password"), ("twofa", "reset-2fa")])
def test_an_administrator_is_asked_and_keep_is_chosen(what, route):
    """The number, never a name. MUTATIONS: "disconnect" preselected; send true whatever was chosen - red."""
    got = _reset(["reset"], what=what)
    assert got["seen"][0]["chosen"] == ["keep"] and 'paired{"count":2}' in got["seen"][0]["text"]
    assert "disconnectDesc" in got["seen"][0]["text"]
    assert got["calls"][1:] == [[f"POST users/7/{route}", {"disconnect_apps": False}]]
    assert got["events"] == [["done", DONE], "closed"]


def test_without_a_paired_app_nothing_is_asked():
    """Not known is not none: null, an answer without the number, an error, no answer at all.
    MUTATIONS: show the choice for 0; take the number of the list in the page - red."""
    for user in ([200, {"paired_apps": 0}], [200, {"paired_apps": None}], [200, {}], [500, {"paired_apps": 0}], [401, None]):
        got = _reset([], user=user)["seen"][0]
        asked = "question" in got["text"]
        assert asked is (user != [200, {"paired_apps": 0}]), user
        assert "unknown" in got["text"] if asked else got["chosen"] == []


def test_nothing_is_reset_before_the_answer_and_nothing_twice():
    """Too early the question is not there yet; a second click would reset again, and the password shown
    first would be dead. Meanwhile the dialog says that it reads. MUTATIONS: no such line; the button free before the number is here; free while it runs - red."""
    got = _reset(["reset", "go on"], slow=["GET users/7"])
    assert ["reset" in s["disabled"] for s in got["seen"]] == [True, True, False]
    assert ["loading" in s["text"] for s in got["seen"]] == [True, True, False]
    assert [call for call, _ in got["calls"]] == ["GET users/7"]
    got = _reset(["reset", "reset", "go on"], slow=["POST users/7/reset-password"])
    assert [set(s["disabled"]) for s in got["seen"]] == [set(), {"reset", "cancel"}, {"reset", "cancel"}, set()]
    assert [call for call, _ in got["calls"]] == ["GET users/7", "POST users/7/reset-password"]


def test_the_question_is_read_out_and_the_keyboard_is_not_lost():
    """MUTATIONS: no description; the focus left on a button that is gone - red."""
    got = _reset(["radio:disconnect", "reset"])
    (said,) = got["seen"][0]["described"]
    assert "confirmResetPassword" in said and "question" in said and "disconnectDesc" in said
    assert got["seen"][1]["focus"] != "close" and got["seen"][2]["focus"] == "close"


def test_disconnecting_says_how_many_went():
    """MUTATION: close without saying it - red."""
    got = _reset(["radio:disconnect", "reset", "close"], answer=(200, {**DONE, "apps_disconnected": 2}))
    assert got["calls"][1:] == [["POST users/7/reset-password", {"disconnect_apps": True}]]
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


def _own(steps, devices, answer=None, slow=()):
    return run_dom(_PAGE, {"component": "AccountSection.tsx", "props": {}, "steps": TYPED + steps, "slow": list(slow), "server": {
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
    assert "pairedOwn" in got["seen"][-1]["described"][0]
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


def test_the_form_waits_while_the_device_list_is_read():
    """MUTATION: not busy meanwhile - red."""
    seen = _own(["go on"], [200, {"devices": []}], slow=["GET app-link/devices"])["seen"]
    assert ["submit" in s["disabled"] for s in seen[3:]] == [False, True, True]     # the last: emptied
    assert "changed" not in seen[-2]["text"] and "changed" in seen[-1]["text"]


FACTOR = ["press:replace", "type:factor-current:old-password-12", "type:factor-code:123456", "submit"]
MOVE = "POST auth/second-factor/replace"
PHONES = [200, {"devices": [{"id": "1", "model": "Pixel 9"}]}]


def _factor(steps, devices=PHONES, answer=(200, {"ok": True, "apps_disconnected": 1}), **more):
    return run_dom(_PAGE, {"component": "SecondFactorSection.tsx", "props": {"username": "alice"}, "steps": FACTOR + steps,
                           "server": {"GET auth/second-factor": [200, {"set_up": True, "backup_codes_left": 9}],
                                      "GET app-link/devices": devices, MOVE: answer}, **more})


def test_a_new_authenticator_app_asks_and_disconnect_is_chosen():
    """MUTATIONS: "keep" preselected; the change before the answer; true whatever was chosen - red."""
    got = _factor([])
    assert _sent(got) == [] and got["seen"][-1]["chosen"] == ["disconnect"] and "Pixel 9" in got["seen"][-1]["text"]
    got = _factor(["press:replace"])
    assert _sent(got) == [True] and got["events"] == ["goes to /login"]
    got = _factor(["radio:keep", "press:replace"], answer=(200, {"ok": True, "apps_disconnected": 0}))
    assert _sent(got) == [False] and got["events"] == ["goes to /login"]
    got = _factor(["press:cancel"])
    assert _sent(got) == [] and got["events"] == [] and "question" not in got["seen"][-1]["text"]


def test_a_new_authenticator_app_without_a_paired_one_asks_nothing():
    """A list that cannot be read is asked about. MUTATIONS: ask for none; read no answer as none - red."""
    got = _factor([], devices=[200, {"devices": []}])
    assert _sent(got) == [True] and got["events"] == ["goes to /login"]
    for devices in ([200, {"devices": [], "unreadable": True}], [500, {}], None):
        got = _factor([], devices=devices)
        assert _sent(got) == [] and "unknown" in got["seen"][-1]["text"], devices


def test_apps_that_are_still_connected_are_said_before_the_sign_in():
    """The session is over, so the chat page would leave by itself meanwhile; it waits for the button.
    MUTATIONS: leave at once; do not hold the page; no button - red."""
    got = _factor(["press:replace", "press:signIn"], answer=(200, {"ok": True, "apps_disconnected": None}), ends=MOVE)
    assert got["seen"][-2]["alerts"] == ["failedSignedOut"] and "replaceDone" in got["seen"][-2]["text"]
    assert "failedSignedOut" in got["seen"][-2]["described"][0]
    assert got["events"] == ["the page stays", "goes to /login"]


def test_without_a_known_app_the_failure_does_not_claim_one():
    """One paired between the question and the change, or the list not readable: the server could not
    tell, so the page says just that. MUTATIONS: leave at once after a 0; "still connected" - red."""
    nobody_knows = (200, {"ok": True, "apps_disconnected": None})
    for devices, steps in (([200, {"devices": []}], []), ([500, {}], ["press:replace"])):
        got = _factor([*steps, "press:signIn"], devices=devices, answer=nobody_knows, ends=MOVE)
        assert got["seen"][-2]["alerts"] == ["unsureSignedOut"] and "replaceDone" in got["seen"][-2]["text"]
        assert got["events"] == ["the page stays", "goes to /login"]
    got = _factor(["radio:keep", "press:replace"], answer=nobody_knows)
    assert got["events"] == ["goes to /login"]


def test_the_form_of_a_new_app_waits_while_the_device_list_is_read():
    """MUTATION: not busy meanwhile - red."""
    got = _factor(["go on"], devices=[200, {"devices": []}], slow=["GET app-link/devices"])
    assert ["replace" in s["disabled"] for s in got["seen"][-3:-1]] == [False, True]
    assert got["events"] == ["goes to /login"] and _sent(got) == [True]


def test_the_settings_are_covered_while_the_change_runs():
    """Closed then, they would take along what is said afterwards. MUTATIONS: no dialog; one that Escape
    or a button closes; left standing after a refusal - red."""
    for devices, steps in ((PHONES, ["press:replace"]), ([200, {"devices": []}], [])):
        seen = _factor([*steps, "go on"], devices=devices, slow=[MOVE], answer=(401, {"code": "wrong_password", "detail": "x"}))["seen"]
        assert [s["dialogs"] for s in seen[-2:]] == [["replacesaving"], []]
    source = (ROOT / "web/components/settings/SecondFactorSection.tsx").read_bytes().decode("utf-8")
    moving = source[source.index("function Moving()"):source.index("function AppsLeft(")]
    assert "useEscapeLayer({ active: true, level: 90, onEscape: null })" in moving and "<button" not in moving


def test_a_section_that_is_gone_holds_nothing():
    """Taken away by something else than the person: nobody can read a sentence there, so the page leaves.
    MUTATIONS: hold on; show the sentence in the section that is gone - red."""
    nobody_knows = (200, {"ok": True, "apps_disconnected": None})
    got = _factor(["press:replace", "gone", "go on"], answer=nobody_knows, slow=[MOVE], ends=MOVE)
    assert got["events"] == ["the page stays", "goes to /login", "goes to /login"] and got["holds"] is False
    got = _factor(["press:replace", "gone", "go on"], answer=nobody_knows, slow=[MOVE])
    assert got["events"] == ["goes to /login"] and got["holds"] is False
    got = _factor(["press:replace", "gone"], answer=nobody_knows, ends=MOVE)
    assert got["events"] == ["the page stays", "goes to /login"] and got["holds"] is False


def test_a_refused_change_lets_the_page_go_again():
    """Where it wanted to leave meanwhile it does now: the answer got lost, not the change.
    MUTATION: hold on - red."""
    for answer in ((401, {"code": "wrong_password", "detail": "x"}), None):
        got = _factor(["press:replace"], answer=answer)
        assert got["events"] == [] and got["seen"][-1]["alerts"] != []
        got = _factor(["press:replace"], answer=answer, ends=MOVE)
        assert got["events"] == ["the page stays", "goes to /login?reason=ended"]


def test_the_chat_page_asks_before_it_leaves():
    """MUTATION: leave without asking, or after the page was taken down - red."""
    app = (ROOT / "web/app/page.tsx").read_bytes().decode("utf-8")
    closed = app[app.index("if (!opened) {"):]
    assert closed.index("if (staysHere()) return;") < closed.index("setIsAuthenticated(false);")


SIGN_OUT = "POST users/7/sign-out"


def _sign_out(steps, *, user=(200, {"paired_apps": 2}), answer=(200, {"ended": 3}), yes=True):
    return run_dom(_PAGE, {"component": "SignOutEverywhere.tsx", "steps": steps, "yes": yes, "slow": ["GET users/7"],
                           "props": {"user": {"id": "7", "username": "alice", "paired_apps": 0}},
                           "server": {"GET users/7": user, SIGN_OUT: answer}})


@pytest.mark.parametrize("user, stays", [((200, {"paired_apps": 2}), True), ((500, {}), True), ((200, {"paired_apps": 0}), False)])
def test_signing_out_everywhere_names_the_account_and_says_that_veyllo_apps_stay(user, stays):
    """Read when it is asked, like the reset; not known is not none. MUTATIONS: say it without an app;
    take the number of the list in the page; leave the name out - red."""
    got = _sign_out(["press:signOutEverywhere", "go on"], user=user)
    ((_, asked),) = got["events"]
    assert asked == 'confirmSignOutEverywhere{"username":"alice"}' + ("\n\nsignOutKeepsApps" if stays else "")
    assert [call for call, _ in got["calls"]] == ["GET users/7", SIGN_OUT]
    assert got["seen"][-1]["text"] == 'signedOutEverywhere{"count":3}'
    assert [s["disabled"] for s in got["seen"]] == [[], ["signOutEverywhere"], []]


def test_signing_out_everywhere_ends_nothing_without_a_yes():
    got = _sign_out(["press:signOutEverywhere", "go on"], yes=False)
    assert [call for call, _ in got["calls"]] == ["GET users/7"] and got["seen"][-1]["disabled"] == []


def test_a_question_goes_with_the_editor_it_belongs_to():
    """The editor closed, or another account's opened, while the number is read. MUTATION: ask all the
    same, or one button for every account; the name that is typed there - red."""
    for step in ("gone", "user:8:bob"):
        got = _sign_out(["press:signOutEverywhere", step, "go on"])
        assert got["events"] == [] and [call for call, _ in got["calls"]] == ["GET users/7"], step
    source = (ROOT / "web/components/SettingsModal.tsx").read_bytes().decode("utf-8")
    assert "<SignOutEverywhere key={editingUser.id} user={editingUser.stored} />" in source


def test_a_failed_sign_out_names_the_account():
    for answer, said in (((500, {"detail": "no database"}), "alice labelSeparator signOutFailed labelSeparator no database"),
                         (None, "alice labelSeparator signOutFailed")):
        got = _sign_out(["press:signOutEverywhere", "go on"], answer=answer)
        assert got["events"][-1] == ["told", said.replace(" labelSeparator ", "labelSeparator")]
        assert got["seen"][-1]["text"] == "signOutEverywhere"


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
        names = (m["settings"]["title"], m["settings"]["tabs"]["connections"], m["common"]["next"],
                 m["settings"]["veylloApp"]["allDevicesTitle"], "vaf devices list", "vaf devices remove ID")
        for name in names:
            assert name in own["failed"], (path.stem, name)
        assert m["account"]["devicesTitle"] in own["failedOwn"], path.stem
        for name in (m["settings"]["title"], m["settings"]["tabs"]["account"], m["account"]["devicesTitle"]):
            assert name in own["failedSignedOut"] and name in own["unsureSignedOut"], (path.stem, name)
        assert "Veyllo App" not in m["backupCodes"]["replaceHint"]           # asked, not announced
        editor = m["modals"]["editUser"]
        for name in ("Veyllo App", *names[:4]):
            assert name in editor["signOutKeepsApps"], (path.stem, name)
        assert "{username}" in editor["confirmSignOutEverywhere"], path.stem


def test_the_way_to_every_accounts_devices_is_two_times_next():
    """The sentence an administrator gets after a failure says so. MUTATION: another page between - red."""
    wizard = (ROOT / "web/components/connections/VeylloAppSetupWizard.tsx").read_bytes().decode("utf-8")
    assert re.search(r"const STEPS[^\n]*= \['intro', 'sees', 'code'", wizard)
    for page in (1, 2):
        assert f"<WizardNextButton onClick={{() => setIntroPage({page})}}>{{tCommon('next')}}" in wizard
    assert "{isAdmin && stepId === 'code' && <RelayAdminSection" in wizard and "t('allDevicesTitle')" in wizard


def test_the_question_speaks_of_all_when_there_are_several():
    """Disconnect takes every one of them. In the seven catalogues, as the page puts them together; a
    number that is not known reads like several."""
    got = run_dom(r"""
const {createTranslator} = req('use-intl/core');
return input.all.map(({locale, messages}) => [1, 2, 0].map((count) => ['question', 'keepDesc', 'disconnectDesc']
  .map((key) => createTranslator({locale, messages, namespace: 'appsAfterReset'})(key, {count}))));
""", {"all": [{"locale": p.stem, "messages": {"appsAfterReset": json.loads(p.read_bytes())["appsAfterReset"]}} for p in MESSAGES]})
    for path, (one, two, unknown) in zip(MESSAGES, got):
        assert one[1] != two[1] and one[2] != two[2] and two == unknown, path.stem
        assert not any("{" in text or "''" in text for text in (*one, *two)), path.stem


def test_the_editor_opens_the_dialog_and_the_device_list_is_read_again():
    """MUTATION: the browser's own confirm back, or the list not read again - red."""
    source = (ROOT / "web/components/SettingsModal.tsx").read_bytes().decode("utf-8")
    assert "confirmResetPassword" not in source and "confirmResetTwoFa" not in source
    assert len(re.findall(r"setResetting\(\{ user: editingUser\.stored, what: '(?:password|twofa)' \}\)", source)) == 2
    # A name that is typed and not saved is nobody's yet: every question names the stored account.
    assert source.count("setEditingUser({ ...user, stored: user })") == 1
    assert source.count("setDeletingUser(editingUser.stored)") == 1 and "(editingUser)" not in source
    assert "onAppsGone={() => setAppsGone(n => n + 1)}" in source and "<SessionsSection key={appsGone} />" in source
