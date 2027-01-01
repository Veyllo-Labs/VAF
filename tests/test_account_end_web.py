# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Deleting an account on the page: the choice, the answer, and the list of kept data
(web/components/settings/DeleteUserDialog.tsx, KeptAccountsSection.tsx, AccountLeftovers.tsx).

The real components run in node on the small document of tests/_web_dom.py against a server of the
test's own; the texts are their keys. Skipped without node and web/node_modules."""
import json
import re
from pathlib import Path

import pytest
from _web_dom import run_dom

ROOT = Path(__file__).resolve().parents[1]
MESSAGES = sorted((ROOT / "web" / "messages").glob("*.json"))

# `input.server` maps "METHOD path" to a list of answers ([status, body], or null for none), the
# last of which repeats. `input.steps` are pressed one after the other: a button's text or its
# aria-label, "radio:<value>", "escape", or "open" (the dialog closed and opened anew).
_PAGE = r"""
Element.prototype.querySelectorAll = () => [];
Object.defineProperty(Element.prototype, 'type', {configurable: true,      // React asks a radio button for it
  get() { return this.getAttribute('type'); }, set(v) { this.setAttribute('type', v); }});
const off = (n) => n.getAttribute('disabled') !== null || !!n.disabled;
const calls = [], left = {...input.server};
global.fetch = async (url, init = {}) => {
  const call = (init.method || 'GET') + ' ' + url.replace('/api/users/', '');
  calls.push(call + (init.body ? ' ' + init.body : ''));
  const answers = left[call];
  if (!answers) throw new Error('not expected: ' + call);
  const got = answers.length > 1 ? answers.shift() : answers[0];
  if (got === null) throw new TypeError('Failed to fetch');
  return {ok: got[0] < 400, status: got[0], json: async () => got[1]};
};
const t = (key, values) => key + (values ? JSON.stringify(values) : '');
const nothing = () => null; let layers = [];
const stubs = {'next-intl': {useTranslations: () => t, useLocale: () => 'en'},
  'lucide-react': new Proxy({}, {get: (_, n) => (n === '__esModule' ? true : nothing)}),
  '@/hooks/useDialogFocus': {useDialogFocus: nothing},
  '@/hooks/useEscapeLayer': {useEscapeLayer: (o) => { if (o.active) layers.push(o); }}};
const component = load('components/settings/' + input.component, stubs)[input.name || 'default'];
const events = [];
const say = (word) => () => events.push(word);
const props = {...input.props, onClose: say('closed'), onChanged: say('changed'), onRemoved: say('removed')};
let round = 0;
const page = () => h(component, {...props, key: round});
const {host, render} = await mount(page());
const settle = () => act(async () => { for (let i = 0; i < 30; i += 1) await Promise.resolve(); });
await settle();
const all = (n) => [n, ...[...n.childNodes].flatMap(all)];
const both = () => [...all(host), ...all(document.body)];
const look = () => { const nodes = both(); return {
  text: host.textContent + document.body.textContent,
  chosen: nodes.filter((n) => n.nodeName === 'INPUT' && n.checked).map((n) => n.getAttribute('value') ?? n.value),
  off: nodes.filter((n) => n.nodeName === 'INPUT' && off(n)).map((n) => n.getAttribute('value') ?? n.value),
  buttons: nodes.filter((n) => n.nodeName === 'BUTTON').map((n) => n.textContent.trim()),
  red: nodes.filter((n) => n.nodeName === 'BUTTON' && String(n.getAttribute('class')).includes('bg-red-600')).map((n) => n.textContent.trim())}; };
const seen = [look()];
for (const step of input.steps) {
  if (step === 'open') { round += 1; layers = []; await render(page()); }
  else if (step === 'escape') { const top = layers[layers.length - 1]; if (top.onEscape) await act(async () => top.onEscape()); }
  else {
    const hit = both().reverse().find((n) => step.startsWith('radio:') ? n.nodeName === 'INPUT' && (n.getAttribute('value') ?? n.value) === step.slice(6)
      : n.nodeName === 'BUTTON' && (n.textContent.trim() === step || n.getAttribute('aria-label') === step));
    if (!hit) throw new Error('nothing to press: ' + step + ' in ' + look().text);
    if (off(hit)) throw new Error('disabled: ' + step);
    if (hit.nodeName === 'INPUT') hit.checked = true;
    await dispatch(hit, 'click', {button: 0});
  }
  await settle();
  seen.push(look());
}
return {seen, calls, events};
"""

ALICE = {"id": "7", "username": "alice", "data_can_be_deleted": True}


def _dialog(*steps, answer=None, user=ALICE, server=None):
    return run_dom(_PAGE, {"component": "DeleteUserDialog", "props": {"user": user}, "steps": steps,
                           "server": {"DELETE 7?data=keep": [answer], **(server or {}),
                                      "DELETE 7?data=delete&name=alice": [answer]}})


def _row(**fields):
    return {"id": "e1", "name": "bob", "at": "2026-12-30T09:12:00Z", "state": "kept", "left": [],
            "can_be_deleted": True, "name_only": False, **fields}


def _kept(*steps, rows, server=None):
    lists = [[200, {"accounts": r}] for r in (rows if isinstance(rows[0], list) else [rows])]
    return run_dom(_PAGE, {"component": "KeptAccountsSection", "props": {"version": 0},
                           "steps": steps, "server": {"GET ended": lists, **(server or {})}})


def test_keep_stands_there_every_time():
    """Also after a deletion for good. MUTATION: remember the last choice outside the component,
    or begin with "delete" - red."""
    out = _dialog("radio:delete", "buttonDelete", "open",
                  answer=[200, {"data": "deleted", "left": []}])
    first, chosen, done, again = out["seen"]
    assert first["chosen"] == ["keep"] and "buttonKeep" in first["buttons"] and not first["red"]
    assert chosen["chosen"] == ["delete"] and chosen["red"] == ["buttonDelete"]
    assert "stays" in chosen["text"] and "backups" in chosen["text"] and "backups" not in first["text"]
    assert "doneDeleted" in done["text"] and out["calls"] == [
        "DELETE 7?data=delete&name=alice"]
    assert again["chosen"] == ["keep"] and not again["red"]


def test_the_untouched_dialog_keeps_the_data():
    """MUTATION: send no `data`, or "delete" - red."""
    out = _dialog("buttonKeep", "close", answer=[200, {"data": "kept", "left": [], "kept_id": "e"}])
    assert out["calls"] == ["DELETE 7?data=keep"] and "doneKept" in out["seen"][1]["text"]
    assert out["events"] == ["changed", "closed"]


def test_what_is_left_is_said_in_the_readers_words():
    """The kinds once each, what another account uses apart, the server's lines on demand.
    MUTATION: put the shared rows with the others, or drop the unknown kind's word - red."""
    left = [{"what": "the memories", "why": "no database", "part": "memories"},
            {"what": "a room", "why": "locked", "part": "rooms"},
            {"what": "the rooms", "why": "locked", "part": "rooms"},
            {"what": "the tickets", "why": "open", "part": "something new"},
            {"what": "the folder users/alice", "why": "used", "part": "files", "shared": True}]
    text = _dialog("radio:delete", "buttonDelete", answer=[200, {
        "data": "partly_deleted", "left": left}])["seen"][-1]["text"]
    assert "donePartly" in text and "leftAgain" in text
    assert 'left{"parts":"parts.memories, parts.rooms, parts.other"}' in text
    assert 'leftShared{"parts":"parts.files"}' in text and "the memories: no database" in text


def test_only_shared_things_ask_for_no_other_try():
    """MUTATION: show `leftAgain` for every row - red."""
    left = [{"what": "the folder users/alice", "why": "used", "part": "files", "shared": True}]
    text = _dialog("buttonKeep", answer=[200, {"data": "kept", "left": left}])["seen"][-1]["text"]
    assert "leftShared" in text and "leftAgain" not in text


def test_the_owners_data_is_no_choice():
    """MUTATION: ignore `data_can_be_deleted` - red."""
    (seen,) = _dialog(user={**ALICE, "data_can_be_deleted": False})["seen"]
    assert seen["off"] == ["delete"] and seen["chosen"] == ["keep"]
    assert "ownersData" in seen["text"] and "introOwner" in seen["text"]


@pytest.mark.parametrize("answer, said, changed", [
    ([400, {"code": "own_account", "detail": "x"}], "errOwn", []),
    ([400, {"code": "last_admin", "detail": "x"}], "errLastAdmin", []),
    ([400, {"code": "owners_data", "detail": "x"}], "ownersData", []),
    ([500, {"code": "end_not_recorded", "detail": "disk full"}], 'errOther{"detail":"disk full"}', []),
    ([500, {"code": "ended_accounts_unreadable", "file": "f.json"}],
     'addUser.errRecordUnreadable{"file":"f.json"}', []),
    (None, "noAnswer", ["changed"]),
    ([504, {"detail": "gateway"}], "noAnswer", ["changed"]),
])
def test_a_refusal_is_said_and_the_dialog_stays(answer, said, changed):
    """No answer claims nothing: the deletion may still run. MUTATION: take a 504 for a refusal,
    or close on one - red."""
    out = _dialog("buttonKeep", answer=answer)
    assert said in out["seen"][-1]["text"] and "buttonKeep" in out["seen"][-1]["buttons"]
    assert out["events"] == changed


def test_the_list_is_there_only_when_something_is_kept():
    """MUTATION: show the heading always - red."""
    assert _kept(rows=[[]])["seen"][0]["text"] == ""


def test_deleting_kept_data_asks_once_more():
    """And says once whose data is gone: the row is gone then. MUTATIONS: delete on the first press;
    show nothing afterwards - red."""
    out = _kept("deleteForGoodlabelSeparatorbob", "cancel", "deleteForGoodlabelSeparatorbob", "deleteForGood",
                rows=[[_row()], []], server={
                    "DELETE ended/e1?name=bob": [[200, {"data": "deleted", "left": []}]]})
    listed, asked, back, _again, done = out["seen"]
    assert "keptTitle" in listed["text"] and "bob" in listed["text"] and "keptAt" in listed["text"]
    assert 'confirmTitle{"name":"bob"}' in asked["text"] and asked["red"] == ["deleteForGood"]
    assert "confirmTitle" not in back["text"]
    assert out["calls"] == ["GET ended", "DELETE ended/e1?name=bob", "GET ended"]
    assert 'doneDeletedOf{"name":"bob"}' in done["text"]


@pytest.mark.parametrize("state, call, said", [("deleting", "DELETE ended/e1?name=bob", "stateDeleting"),
                                               ("ending", "POST ended/retry", "stateEnding")])
def test_an_unfinished_end_says_so_and_offers_another_try(state, call, said):
    """A try at the end of the access deletes no data. MUTATION: the same call for both - red."""
    left = [{"what": "the memories", "why": "no database", "part": "memories"}]
    out = _kept("retry", rows=[_row(state=state, left=left)],
                server={call: [[200, {"data": "partly_deleted", "left": left}]]})
    assert said in out["seen"][0]["text"] and "parts.memories" in out["seen"][0]["text"]
    assert out["calls"] == ["GET ended", call, "GET ended"]
    assert ("deleteForGood" in out["seen"][0]["buttons"]) == (state == "ending")
    assert "doneDeleted" not in out["seen"][1]["text"]


@pytest.mark.parametrize("answer, said", [(None, "noAnswerList"),
                                          ([500, {"code": "x", "detail": "disk"}], "errOther")])
def test_a_try_that_fails_is_said_above_what_is_left(answer, said):
    """The row can be long, and the line under it out of sight. In the list, "close this window"
    would point nowhere. MUTATIONS: put the error below the leftovers; use the dialog's text - red."""
    left = [{"what": "the memories", "why": "no database", "part": "memories"}]
    text = _kept("retry", rows=[_row(state="deleting", left=left)],
                 server={"DELETE ended/e1?name=bob": [answer]})["seen"][1]["text"]
    assert said in text and text.index(said) < text.index("parts.memories")


def test_a_connection_removed_in_the_dialog_is_not_shown_as_left():
    """The deletion that waited for it went on. MUTATION: only read the lists behind again - red."""
    entry = "github_config_by_user > alice"
    row = {"what": "stored passwords and keys", "why": "silent", "part": "sign_ins", "entries": [entry]}
    out = _dialog("radio:delete", "buttonDelete", f"removeEntrylabelSeparator{entry}", "removeEntry",
                  answer=[200, {"data": "partly_deleted", "left": [row], "kept_id": "e1"}],
                  server={"POST ended/forget-connection": [[200, {"unfinished": 0, "accounts": []}]]})
    before, after = out["seen"][2]["text"], out["seen"][-1]["text"]
    assert "donePartly" in before and "leftAgain" in before
    assert "doneDeleted" in after and "leftAgain" not in after and entry not in after


def test_the_owners_kept_data_has_no_button():
    """MUTATION: offer it - red."""
    (seen,) = _kept(rows=[_row(can_be_deleted=False)])["seen"]
    assert "deleteForGood" not in seen["buttons"] and "ownersKept" in seen["text"]


def test_an_account_deleted_by_an_earlier_version_promises_only_its_files():
    """MUTATION: the ordinary question for both - red."""
    out = _kept("deleteForGoodlabelSeparatorbob", rows=[_row(name_only=True, at="")])
    assert "nameOnly" in out["seen"][0]["text"] and "keptAtUnknown" in out["seen"][0]["text"]
    assert "confirmNameOnly" in out["seen"][1]["text"] and "confirmBody" not in out["seen"][1]["text"]


def test_a_list_that_cannot_be_read_is_not_an_empty_one():
    """MUTATION: show nothing on a refusal - red."""
    out = run_dom(_PAGE, {"component": "KeptAccountsSection", "props": {"version": 0},
                          "steps": ["reload"], "server": {"GET ended": [
                              [500, {"detail": "no"}], [200, {"accounts": [_row()]}]]}})
    assert "loadFailed" in out["seen"][0]["text"]
    assert "bob" in out["seen"][1]["text"] and "loadFailed" not in out["seen"][1]["text"]


def test_an_old_connection_can_be_removed_on_the_page():
    """In the dialog a new account's name leads to, and after a second question. MUTATION: remove
    on the first press, or send another entry - red."""
    entry = "github_config_by_user > alice"
    body = json.dumps({"entry": entry}, separators=(",", ":"))
    out = run_dom(_PAGE, {
        "component": "AccountLeftovers", "name": "SilentKeyringDialog",
        "props": {"refusal": {"entry": entry, "entries": [entry]}},
        "steps": [f"removeEntrylabelSeparator{entry}", "removeEntry"],
        "server": {"POST ended/forget-connection": [[200, {"unfinished": 0, "accounts": []}]]}})
    first, asked, done = out["seen"]
    assert "addUser.errKeyringSilent" in first["text"] and "confirmEntryBody" in asked["text"]
    assert out["calls"] == [f"POST ended/forget-connection {body}"] and out["events"] == ["removed"]
    assert "entryRemoved" in done["text"] and "removeEntry" not in done["buttons"]


def test_the_settings_page_leads_there():
    """The row's button and the editor's open the dialog, nothing asks in English any more, and a
    name an old connection blocks opens the way out. MUTATION: take one of the three away - red."""
    src = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert "onClick={() => setDeletingUser(user)}" in src
    assert "onClick={() => setDeletingUser(editingUser.stored)}" in src
    assert re.search(r"<DeleteUserDialog key=\{deletingUser\.id\} user=\{deletingUser\}", src)
    assert "if (err?.code === 'keyring_silent') { setSilentKeyring(err); return; }" in src
    # Usable while the network is off: outside of both greyed blocks.
    before, after = src.split("<KeptAccountsSection version={endedVersion} />")
    assert before.rstrip().endswith("*/}") and "</div>" in before[-400:]
    assert after.lstrip().startswith("<div className={cn(") and "grayscale" in after[:250]
    assert "{tAccountEnd('needsNetwork')}" in before
    assert src.count("tAccountEnd('errOwn')") == 2
    assert "Are you sure you want to delete user" not in src and "Failed to delete user" not in src


@pytest.mark.parametrize("path", MESSAGES, ids=lambda p: p.stem)
def test_the_texts_carry_their_values(path):
    texts = json.loads(path.read_bytes())["accountEnd"]
    for key, value in (("title", "{name}"), ("intro", "{name}"), ("introOwner", "{name}"),
                       ("confirmTitle", "{name}"), ("doneDeletedOf", "{name}"), ("left", "{parts}"), ("leftShared", "{parts}"),
                       ("keptAt", "{date}"), ("errOther", "{detail}")):
        assert value in texts[key], (path.stem, key)
    from vaf.auth import user_admin
    assert set(texts["parts"]) == {kind for _word, kind in user_admin._PARTS} | {"other"}
