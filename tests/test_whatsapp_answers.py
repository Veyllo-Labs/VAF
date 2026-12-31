# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the WhatsApp routes refuse carries a code and its values, next to the English sentence.

THE DEFECT, measured on the code before this change: a refusal was an English sentence and
nothing else, so an interface in another language could only show that sentence, and none could
tell "the phone is linked, one process is left over" from "the login was rejected". The setup
window offered to remove the login after both.

THE RULE: `vaf/api/whatsapp_answers.py` lists every code with its English sentence; the seven
catalogues hold the same codes under `settings.whatsappAnswers`; status, `detail`, `error` and
`message` stay what they were. Requests go through the real router; Node is a fake.
"""
import ast
import json
import random
import re
from pathlib import Path

import pytest

from vaf.api import whatsapp_answers as answers
from vaf.api import whatsapp_bridge as wa
from vaf.api import whatsapp_routes as routes

from test_whatsapp_account_process import (  # noqa: F401 - `world` is a fixture
    ADMIN, ADMIN_SCOPE, ALICE, ALICE_SCOPE, BOB_SCOPE, Unkillable, _client, _refusing, world,
)
from test_whatsapp_one_node_per_login import QRNode, _run_flow

ROOT = Path(__file__).resolve().parents[1]
CATALOGUES = sorted((ROOT / "web" / "messages").glob("*.json"))
CHAT = "491701234567"


@pytest.fixture
def api(world, monkeypatch):  # noqa: F811 - the imported fixture
    for name in ("_qr_state", "_qr_procs", "_qr_flows"):
        monkeypatch.setattr(routes, name, {})
    return world


def _answers_with(monkeypatch, name, value):
    monkeypatch.setattr(wa, name, lambda *a, **k: value)


def _running(monkeypatch):
    _answers_with(monkeypatch, "has_process_for_user", True)


def _sent(result):
    def prepare(monkeypatch):
        _running(monkeypatch)
        monkeypatch.setattr("vaf.core.whatsapp_send.send_with_confirmation", lambda *a, **k: result)
    return prepare


def _older(result):
    def prepare(monkeypatch):
        _running(monkeypatch)
        _answers_with(monkeypatch, "fetch_older_messages", result)
    return prepare


def _composer(enabled):
    return lambda mp: mp.setattr("vaf.core.composer_lane.settings", lambda: {"enabled": enabled})


def _linked_as(phone):
    return lambda mp: mp.setattr("vaf.core.whatsapp_auth.get_linked_phone", lambda name: phone)


def _full_lane(monkeypatch):
    monkeypatch.setattr(routes, "LID_BINDINGS_PER_ACCOUNT", 0)


def _not_sent():
    from vaf.core.whatsapp_send import NOT_TAKEN, failure_text
    return failure_text(NOT_TAKEN)


def _unconfirmed():
    from vaf.core.whatsapp_send import SEND_UNCONFIRMED
    return SEND_UNCONFIRMED


# (id, who asks, preparation, method, path, body, status, code, params)
WINDOW = [
    ("history id", ALICE, None, "get", "session/other/history", None, 400, "bad_request", {}),
    ("history of somebody else", ALICE, None, "get", "session/whatsapp_bob_1/history", None, 403, "no_access", {}),
    ("chat id", ALICE, None, "get", "chat-messages?chat_id=", None, 400, "bad_request", {}),
    ("avatar id", ALICE, None, "get", "avatar?chat_id=", None, 400, "bad_request", {}),
    ("no avatar", ALICE, lambda mp: _answers_with(mp, "get_avatar", None), "get", f"avatar?chat_id={CHAT}", None,
     404, "not_found", {}),
    ("names without a process", ALICE, None, "post", "contacts/resync", None, 503, "no_process", {}),
    ("sync without a process", ALICE, None, "post", "sync-chats", None, 503, "no_process", {}),
    ("names", ALICE, lambda mp: (_running(mp), _answers_with(mp, "resync_contacts", (False, "timed out"))), "post",
     "contacts/resync", None, 502, "names_not_fetched", {"reason": "timed out"}),
    ("older", ALICE, _older({"ok": False, "error": "timed out"}), "post", "chat-messages/older", {"chat_id": CHAT},
     502, "older_not_fetched", {"reason": "timed out"}),
    ("older, bridge gone", ALICE,
     _older({"ok": False, "error": answers.answer("no_process", "WhatsApp bridge is not running.")}),
     "post", "chat-messages/older", {"chat_id": CHAT}, 502, "no_process", {}),
    ("older without a chat", ALICE, None, "post", "chat-messages/older", {"chat_id": " "}, 400, "bad_request", {}),
    ("number of somebody else", ALICE, None, "post", "whitelist/add",
     {"phone_number": "+" + CHAT, "vaf_username": "bob"}, 403, "own_number_only", {}),
    ("unknown account", ADMIN, None, "post", "whitelist/add",
     {"phone_number": "+" + CHAT, "vaf_username": "Nobody Here"}, 404, "unknown_account", {"name": "Nobody Here"}),
    ("scope of somebody else", ADMIN, None, "post", "whitelist/add",
     {"phone_number": "+" + CHAT, "vaf_username": "bob", "user_scope_id": ALICE_SCOPE}, 400, "bad_request", {}),
    ("the agent's number", ALICE, _linked_as("+" + CHAT), "post", "whitelist/add", {"phone_number": "+" + CHAT},
     400, "agents_own_number", {}),
    ("no number", ALICE, None, "post", "whitelist/add", {"phone_number": " "}, 400, "bad_request", {}),
    ("no number to remove", ALICE, None, "post", "whitelist/remove", {"phone_number": " "}, 400, "bad_request", {}),
    ("lid", ALICE, None, "post", "lid-assign", {"lid_jid": "x", "phone_number": CHAT}, 400, "lid_not_valid", {}),
    ("lid's number", ALICE, None, "post", "lid-assign", {"lid_jid": "12@lid", "phone_number": "12"}, 400,
     "phone_not_valid", {}),
    ("lid is the number", ALICE, None, "post", "lid-assign", {"lid_jid": CHAT + "@lid", "phone_number": "+" + CHAT},
     400, "lid_is_the_number", {}),
    ("too many", ALICE, _full_lane, "post", "lid-assign", {"lid_jid": "123456789012345@lid", "phone_number": "+" + CHAT},
     409, "too_many_assigned", {"limit": 0}),
    ("composer off", ALICE, _composer(False), "post", "composer", {"chat_id": CHAT}, 403, "composer_off", {}),
    ("composer mode", ALICE, _composer(True), "post", "composer", {"chat_id": CHAT, "mode": "x"}, 422, "bad_request", {}),
    ("nothing to rewrite", ALICE, _composer(True), "post", "composer", {"chat_id": CHAT, "mode": "rewrite"}, 422,
     "bad_request", {}),
    ("composer chat", ALICE, _composer(True), "post", "composer", {"chat_id": " "}, 400, "bad_request", {}),
    ("send no chat", ALICE, None, "post", "send", {"chat_id": " ", "text": "x"}, 400, "bad_request", {}),
    ("send no text", ALICE, None, "post", "send", {"chat_id": CHAT, "text": " "}, 400, "bad_request", {}),
    ("send too long", ALICE, None, "post", "send", {"chat_id": CHAT, "text": "x" * 20001}, 413, "message_too_long",
     {"limit": 20000}),
    ("send, no process", ALICE, None, "post", "send", {"chat_id": CHAT, "text": "x"}, 503, "no_process", {}),
    ("send refused", ALICE, _sent("[ERROR] WhatsApp delivery failed: not on WhatsApp"), "post", "send",
     {"chat_id": CHAT, "text": "x"}, 502, "send_failed", None),
    ("send unconfirmed", ALICE, lambda mp: _sent(_unconfirmed())(mp), "post", "send", {"chat_id": CHAT, "text": "x"},
     502, "send_unconfirmed", {}),
    ("send not taken", ALICE, lambda mp: _sent(_not_sent())(mp), "post", "send", {"chat_id": CHAT, "text": "x"},
     502, "send_not_taken", {}),
]


@pytest.mark.parametrize("who, prepare, method, path, body, status, code, params",
                         [row[1:] for row in WINDOW], ids=[row[0] for row in WINDOW])
def test_a_refusal_of_the_window_has_its_code(api, monkeypatch, who, prepare, method, path, body, status, code, params):
    """MUTATION: raise a plain `HTTPException` in one of these places; create the router without
    `route_class=CodedRoute` - red."""
    if prepare:
        prepare(monkeypatch)
    res = _client(who).request(method, f"/api/whatsapp/{path}", **({"json": body} if body else {}))
    got = res.json()
    assert (res.status_code, got.get("code")) == (status, code), got
    assert set(got) == {"detail", "code", "params"} and got["detail"].strip()
    if params is not None:
        assert got["params"] == params
    assert set(answers.value_names(code)) <= set(got["params"])


@pytest.mark.parametrize("method, path", [
    ("post", "qr/reset"), ("post", "qr/start"), ("post", "start"), ("put", "switch"), ("get", "status")])
def test_a_sign_in_without_an_account_has_its_code(api, method, path):
    """MUTATION: drop the wrapper around `user_routes.request_account` - red."""
    from vaf.api.user_routes import UNLINKED_SIGN_IN
    res = _client({"username": "alice", "role": "user"}).request(
        method, f"/api/whatsapp/{path}", **({"json": {"enabled": True}} if method == "put" else {}))
    assert (res.status_code, res.json()) == (400, {"detail": UNLINKED_SIGN_IN, "code": "sign_in_again", "params": {}})
    assert answers.ANSWERS["sign_in_again"] == UNLINKED_SIGN_IN


def test_the_poll_gives_a_sign_in_without_an_account_inside_a_200_answer(api):
    """An interface that polls reads `status`, so this case stays an error in the answer; the code
    tells it from a broken link flow. MUTATION: drop the `except WhatsAppRefused` in the poll
    (`internal_error`), let it raise (400), or leave `code` out - red."""
    from vaf.api.user_routes import UNLINKED_SIGN_IN
    res = _client({"username": "alice", "role": "user"}).get("/api/whatsapp/qr")
    assert (res.status_code, res.json()) == (200, {
        "status": "error", "error": UNLINKED_SIGN_IN, "code": "sign_in_again", "params": {}})
    assert res.headers["cache-control"] == "no-store"


def test_the_reason_of_a_failed_send_is_whatsapps_own_words(api, monkeypatch):
    """The prefix is the sentence's, so the reason does not repeat it. MUTATION: pass the whole
    result as the reason - red."""
    from vaf.core.whatsapp_send import failure_text
    _sent(failure_text("the number is not on WhatsApp"))(monkeypatch)
    got = _client(ALICE).post("/api/whatsapp/send", json={"chat_id": CHAT, "text": "x"}).json()
    assert got["params"] == {"reason": "the number is not on WhatsApp"}
    assert got["detail"] == failure_text("the number is not on WhatsApp")


# -- start, stop, restart, switch -------------------------------------------------------------------

ACCOUNT_REFUSALS = [("NOT_STARTABLE", 400, "not_startable"), ("BRIDGE_STOPPING", 400, "bridge_stopping"),
                    ("START_CANCELLED", 400, "start_cancelled"), ("STOP_FAILED", 500, "stop_failed"),
                    ("PREVIOUS_NOT_ENDED", 500, "previous_not_ended"),
                    ("START_FAILED", 500, "start_failed_ask_admin")]


@pytest.mark.parametrize("constant, status, code", ACCOUNT_REFUSALS, ids=[c for c, _, _ in ACCOUNT_REFUSALS])
@pytest.mark.parametrize("path", ["start", "restart", "switch"])
def test_an_accounts_refused_start_has_its_code(api, monkeypatch, path, constant, status, code):
    """MUTATION: `_account_start_answer` puts the message into an f-string - red."""
    message = getattr(wa, constant)
    _answers_with(monkeypatch, "start_account", (False, message))
    _answers_with(monkeypatch, "restart_account", (False, message))
    client = _client(ALICE)
    res = (client.put("/api/whatsapp/switch", json={"enabled": True}) if path == "switch"
           else client.post(f"/api/whatsapp/{path}"))
    assert (res.status_code, res.json()["code"]) == (status, code), res.text
    assert res.json()["detail"] == (answers.ANSWERS[code])


def test_a_stop_that_did_not_end_the_process_has_its_code(api, monkeypatch):
    _answers_with(monkeypatch, "stop_account", False)
    client = _client(ALICE)
    for res in (client.post("/api/whatsapp/stop"), client.put("/api/whatsapp/switch", json={"enabled": False})):
        assert (res.status_code, res.json()["code"]) == (500, "stop_failed")


def test_an_admins_refused_start_of_the_whole_bridge_has_its_code(api, monkeypatch):
    """Nobody linked; then Node missing; then a restart whose old process did not end."""
    client = _client(ADMIN)
    for path in ("start", "restart"):
        res = client.post(f"/api/whatsapp/{path}")
        assert (res.status_code, res.json()["code"]) == (400, "nobody_to_run"), res.text
    api.link("admin")
    monkeypatch.setattr(wa, "_node_path", lambda: "")
    for path in ("start", "restart"):
        res = client.post(f"/api/whatsapp/{path}")
        assert res.status_code == 500 and res.json()["code"] in ("node_missing", "node_too_old"), res.text
        assert res.json()["params"]["needed"] == wa.BRIDGE_NODE_MAJOR
    _answers_with(monkeypatch, "restart_bridge_result", (False, wa.SHUTDOWN_OVERRAN, []))
    res = client.post("/api/whatsapp/restart")
    assert (res.status_code, res.json()["code"]) == (500, "restart_overran")


def _copy_refused(monkeypatch, world):  # noqa: F811
    """A login that cannot be copied, as `whatsapp_auth` raises it: a sentence and the reason."""
    from vaf.core.whatsapp_auth import LoginCopyFailed
    reasons = _refusing(world, monkeypatch)
    spawn = wa.spawn_node_bridge

    def spawn_node(*args):
        try:
            return spawn(*args)
        except LoginCopyFailed as e:
            raise LoginCopyFailed(answers.ANSWERS["login_copy_failed"].format(reason=e), str(e))
    monkeypatch.setattr(wa, "spawn_node_bridge", spawn_node)
    return reasons


@pytest.mark.parametrize("path", ["start", "restart"])
def test_every_account_left_out_has_its_own_code(api, monkeypatch, path):
    """Two accounts are refused: with nobody running that is the refusal, with the admin
    running it is a success with `refused_accounts`. MUTATION: leave `refused_accounts` out;
    keep only the text of an account's refusal - red."""
    _copy_refused(monkeypatch, api).update(alice="the disk is full", bob="permission denied")
    for name, scope in (("alice", ALICE_SCOPE), ("bob", BOB_SCOPE)):
        api.link(name)
        api.own_switch(scope, True)
    accounts = [{"name": name, "detail": answers.ANSWERS["login_copy_failed"].format(reason=reason),
                 "code": "login_copy_failed", "params": {"reason": reason}}
                for name, reason in (("alice", "the disk is full"), ("bob", "permission denied"))]
    client = _client(ADMIN)
    res = client.post(f"/api/whatsapp/{path}")
    assert (res.status_code, res.json()["code"]) == (500, "accounts_not_started"), res.text
    assert res.json()["params"] == {"accounts": accounts}
    api.link("admin")
    res = client.post(f"/api/whatsapp/{path}")
    assert res.status_code == 200 and res.json()["refused_accounts"] == accounts, res.text


def test_a_restart_that_starts_nobody_names_the_skipped_and_the_refused(api, monkeypatch):
    """Alice's old process survived and Bob's new one is refused, and nobody runs. MUTATION:
    join the two texts without the accounts - red."""
    reasons = _copy_refused(monkeypatch, api)
    for name, scope in (("alice", ALICE_SCOPE), ("bob", BOB_SCOPE)):
        api.link(name)
        api.own_switch(scope, True)
    client = _client(ADMIN)
    assert client.post("/api/whatsapp/start").status_code == 200
    survivor = Unkillable("alice")
    wa._processes["alice"] = survivor
    reasons["bob"] = "the disk is full"
    try:
        res = client.post("/api/whatsapp/restart")
        assert (res.status_code, res.json()["code"]) == (500, "accounts_not_started"), res.text
        assert [(a["name"], a["code"]) for a in res.json()["params"]["accounts"]] == [
            ("alice", "previous_not_ended"), ("bob", "login_copy_failed")]
        assert "Press Restart WhatsApp again" in res.json()["detail"], "the English text is the one from before"
    finally:
        survivor.returncode = -9


# -- the link flow ----------------------------------------------------------------------------------

RESETS = [("lock", 409, "flow_busy"), ("stop", 500, "stop_failed"), ("in use", 409, "previous_not_ended"),
          ("name", 500, "login_name_unusable"), ("remove", 500, "login_not_removed")]


@pytest.mark.parametrize("where, status, code", RESETS, ids=[r[0] for r in RESETS])
def test_a_refused_reset_has_its_code(api, monkeypatch, where, status, code):
    if where == "lock":
        monkeypatch.setattr(routes, "_take_flow_lock", lambda scope: None)
    _answers_with(monkeypatch, "stop_account", where != "stop")
    _answers_with(monkeypatch, "login_in_use", where == "in use")
    monkeypatch.setattr("vaf.core.whatsapp_auth.is_one_folder_name", lambda name: where != "name")
    monkeypatch.setattr("vaf.core.whatsapp_auth.remove_login", lambda name: where != "remove")
    res = _client(ALICE).post("/api/whatsapp/qr/reset")
    assert (res.status_code, res.json()["code"], res.json()["detail"]) == (status, code, answers.ANSWERS[code])


@pytest.mark.parametrize("began, code", [("in_use", "login_in_use"), ("busy", "flow_busy")])
def test_a_refused_link_start_has_its_code(api, monkeypatch, began, code):
    monkeypatch.setattr(routes, "_begin_link_flow", lambda name, scope: began)
    res = _client(ALICE).post("/api/whatsapp/qr/start")
    assert (res.status_code, res.json()["code"]) == (409, code)


def _poll():
    got = _client(ALICE).get("/api/whatsapp/qr").json()
    return {k: got.get(k) for k in ("status", "code", "params")}, got


NODE_LINES = [
    ({"code": "logged_out", "message": "Logged out."}, "logged_out", {}),
    ({"code": "login_rejected", "message": "Login failed."}, "login_rejected", {}),
    ({"code": "connection_closed", "params": {"status": 515}, "message": "Closed (515)."}, "connection_closed",
     {"status": 515}),
    ({"code": "library_mismatch", "params": {"installed": "6.7", "needed": 7}, "message": "Wrong library."},
     "library_mismatch", {"installed": "6.7", "needed": 7}),
    # A code that is not Node's to give, one without its value, and none at all.
    ({"code": "link_process_survived", "message": "text"}, "bridge_error", {"reason": "text"}),
    ({"code": "connection_closed", "message": "text"}, "bridge_error", {"reason": "text"}),
    ({"code": ["logged_out"], "params": 7, "message": "text"}, "bridge_error", {"reason": "text"}),
    ({"message": "text"}, "bridge_error", {"reason": "text"}),
]


@pytest.mark.parametrize("line, code, params", NODE_LINES)
def test_an_error_of_the_link_node_reaches_the_poll_with_its_code(api, monkeypatch, line, code, params):
    """MUTATION: store `str(node_answer(obj))`; accept any code Node names - red."""
    _run_flow(monkeypatch, "alice", ALICE_SCOPE, [{"type": "error", **line}])
    short, got = _poll()
    assert short == {"status": "error", "code": code, "params": params}
    assert got["error"] == line["message"], "the English text stays Node's"


def test_every_other_end_of_a_link_flow_has_its_code(api, monkeypatch):
    """The outcomes the server itself reports, one after another."""
    from vaf.api import auth_routes
    from vaf.core import revocation, whatsapp_auth

    seen = {}

    def outcome(name, prepare, lines=()):
        """One flow over a fake Node that prints `lines`, with one thing changed by `prepare`."""
        with monkeypatch.context() as mp:
            mp.setattr(routes, "_qr_state", {})
            mp.setattr(routes, "_qr_procs", {})
            node = QRNode(list(lines))
            mp.setattr(wa, "spawn_node_bridge", lambda *a, **k: node)
            prepare(mp)
            token = object()
            routes._qr_flows[wa._scope_key(ALICE_SCOPE)] = token
            routes._run_qr_login("alice", ALICE_SCOPE, token)
            seen[name] = _poll()[0]

    def raising(target, name, error):
        def fail(*a, **k):
            raise error
        return lambda mp: mp.setattr(target, name, fail)

    outcome("folder", raising(whatsapp_auth, "harden_auth_dir", PermissionError(13, "Permission denied")))
    outcome("no node", lambda mp: mp.setattr(wa, "_node_path", lambda: ""))
    outcome("packages", lambda mp: mp.setattr(
        wa, "ensure_bridge_deps", lambda: (False, answers.answer("packages_failed", "It failed.", reason="E404"))))
    outcome("ended account", lambda mp: mp.setattr(revocation, "account_stands", lambda scope: False))
    outcome("in use", raising(wa, "spawn_node_bridge", wa.LoginInUse("runs")))
    outcome("no copy", raising(wa, "spawn_node_bridge", whatsapp_auth.LoginCopyFailed("No copy.", "disk full")))
    outcome("not drawn", raising(auth_routes, "qr_png_base64", ValueError("x")),
            [{"type": "qr", "qr": "CODE"}])
    outcome("survivor", lambda mp: mp.setattr(wa, "_terminate", lambda proc: False),
            [{"type": "connected", "selfJid": "491700000099:7@s.whatsapp.net"}])
    outcome("own error", raising(wa, "spawn_node_bridge", RuntimeError("broken")))
    ended = QRNode([])
    ended.returncode = 3
    outcome("no word", lambda mp: mp.setattr(wa, "spawn_node_bridge", lambda *a, **k: ended))
    assert seen["no word"]["params"] == {"status": 3}
    codes = {name: got["code"] for name, got in seen.items()}
    # Which of the two depends on the Node of the machine the test runs on.
    assert codes.pop("no node") in ("node_missing", "node_too_old")
    assert codes == {
        "folder": "login_folder_failed", "packages": "packages_failed",
        "ended account": "account_ended", "in use": "login_in_use", "no copy": "login_copy_failed",
        "not drawn": "qr_not_drawn", "survivor": "link_process_survived", "own error": "internal_error",
        "no word": "link_process_ended"}
    assert seen["packages"]["params"] == {"reason": "E404"} and seen["no copy"]["params"] == {"reason": "disk full"}
    for got in seen.values():
        assert got["status"] == "error" and set(answers.value_names(got["code"])) <= set(got["params"])


def test_waiting_has_a_code(api, monkeypatch):
    """Before the flow has said anything, and while the packages are installed."""
    assert _poll()[1] == {"status": "waiting", "message": answers.ANSWERS["waiting"], "code": "waiting", "params": {}}
    polled = []
    monkeypatch.setattr(wa, "ensure_bridge_deps", lambda: (polled.append(_poll()[0]), (False, "x"))[1])
    monkeypatch.setattr(wa, "_node_path", lambda: "node")
    token = object()
    routes._qr_flows[wa._scope_key(ALICE_SCOPE)] = token
    routes._run_qr_login("alice", ALICE_SCOPE, token)
    assert polled == [{"status": "waiting", "code": "preparing", "params": {}}]


# -- the table --------------------------------------------------------------------------------------

def test_the_routes_raise_coded_refusals_only():
    """MUTATION: `raise HTTPException(400, "...")` anywhere in the routes - red."""
    tree = ast.parse(Path(routes.__file__).read_text(encoding="utf-8"))
    called = {getattr(node.func, "id", getattr(node.func, "attr", "")) for node in ast.walk(tree)
              if isinstance(node, ast.Call)}
    assert "refused" in called and "HTTPException" not in called
    used = {node.args[-1].value for node in ast.walk(tree)
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "refused" and len(node.args) == 3}
    used |= {node.args[0].value for path in (routes.__file__, wa.__file__)
             for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8")))
             if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "answer"
             and isinstance(node.args[0], ast.Constant)}
    assert used <= set(answers.ANSWERS), used - set(answers.ANSWERS)


def test_the_catalogues_have_the_words_for_every_code():
    """The same codes in the table and in all seven languages, and every sentence uses only
    values its code carries. MUTATION: remove one key in th.json; rename a value - red."""
    assert len(CATALOGUES) == 7
    for path in CATALOGUES:
        words = json.loads(path.read_text(encoding="utf-8"))["settings"]["whatsappAnswers"]
        assert set(words) == set(answers.ANSWERS), (path.name, set(words) ^ set(answers.ANSWERS))
        for code, sentence in words.items():
            assert sentence.strip(), (path.name, code)
            assert set(re.findall(r"\{(\w+)", sentence)) == set(answers.value_names(code)), (path.name, code)


def test_the_node_names_exactly_the_codes_the_server_accepts():
    script = (ROOT / "vaf" / "whatsapp_node" / "wa-bridge.js").read_text(encoding="utf-8")
    assert set(re.findall(r'\bcode: "([a-z_]+)"', script)) == set(answers.NODE_CODES)


# -- the pieces -------------------------------------------------------------------------------------

def test_an_answer_is_its_sentence_and_a_plain_text_gets_a_code():
    got = answers.answer("node_too_old", needed=20, version="v18.1")
    assert got == "WhatsApp needs Node.js 20 or newer; this machine runs v18.1. Install a current Node.js, then start WhatsApp again."
    assert (got.code, got.params) == ("node_too_old", {"needed": 20, "version": "v18.1"})
    assert answers.coded("The disk is full") == {"code": "failed", "params": {"reason": "The disk is full"}}
    assert answers.coded("") == {"code": "failed", "params": {"reason": ""}}
    long = answers.answer("packages_failed", reason="x" * 5000)
    assert len(long.params["reason"]) == answers.VALUE_LIMIT


def test_another_error_and_a_refused_sign_in_are_answered_as_before(api):
    """Only this router's refusals change shape: a body FastAPI rejects keeps its list."""
    res = _client(ALICE).put("/api/whatsapp/switch", json={"enabled": "yes"})
    assert res.status_code == 422 and isinstance(res.json()["detail"], list) and "code" not in res.json()


def test_node_lines_fuzz():
    """Lines a child process may print. Whatever they hold, the answer has a code of Node's own
    set or `bridge_error`, exactly the values its sentence needs, as text or number, and the text
    of the line. MUTATION: accept any code; take the values unchecked - red."""
    rng = random.Random(475)
    values = [None, 0, 7, -1, "", "x", "y" * 999, [], {}, ["logged_out"], {"status": 1}, 1.5, "\u202e{status}"]
    codes = [*answers.ANSWERS, *answers.NODE_CODES * 5, "", "a.b", None, 7, ["logged_out"], {}]
    kept = 0
    for _ in range(3000):
        line = {"type": "error"}
        if rng.random() < 0.9:
            line["code"] = rng.choice(codes)
        if rng.random() < 0.8:
            line["params"] = ({k: rng.choice(values) for k in rng.sample(["status", "installed", "needed", "reason", "x"],
                                                                         rng.randint(0, 5))}
                              if rng.random() < 0.9 else rng.choice(values))
        if rng.random() < 0.9:
            line["message"] = rng.choice(values)
        got = answers.node_answer(line)
        assert got.code in (*answers.NODE_CODES, "bridge_error"), line
        assert set(got.params) == set(answers.value_names(got.code)), line
        assert all(isinstance(v, (str, int)) and len(str(v)) <= answers.VALUE_LIMIT for v in got.params.values()), line
        assert got == str(line.get("message") or "Unknown error")
        given = line.get("params") if isinstance(line.get("params"), dict) else {}
        valid = isinstance(line.get("code"), str) and line["code"] in answers.NODE_CODES and all(
            isinstance(given.get(n), (str, int)) for n in answers.value_names(line["code"]))
        assert (got.code != "bridge_error") == valid, line
        kept += valid
    assert kept > 200, "the draws hardly reach the accepted codes"
