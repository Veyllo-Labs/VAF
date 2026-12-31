# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An ordinary account's settings save writes no shared setting, only what is its own.

THE DEFECT, measured: 88 of 399 keys passed the list of forbidden names, so one account's save
changed the memory, the length of answers or the queue's weights for everybody. A 12 MB value
from such a save was stored, and every read of the config then took a quarter of a second.

THE RULE: `config.json` is one file for the installation, so its keys are the administrator's.
Two things in it belong to an account: its channel switches (`connection_enabled_by_scope`) and
whether replies are read aloud (`tts_auto_speak_by_scope`, read and saved as `tts_auto_speak`).
Synthetic identities and a scratch config only.
"""
import copy
import json
import random
import re
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

from test_messenger_subkeys_route_owned import (LOCAL_ADMIN, LOCAL_ADMIN_SCOPE, NON_ADMIN, PAGE,
                                                SECOND_ADMIN, STORED, TENANT_SCOPE,
                                                _patch, _save, _ws_save, stored)  # noqa: F401 - a fixture
from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]
LANES = pytest.mark.parametrize("lane", ["patch", "ws"])
OTHER = {"role": "user", "user_scope_id": "ab12cd34-0000-4000-8000-000000000002", "username": "carol"}
OWN_KEYS = {"tts_auto_speak_by_scope", "connection_enabled_by_scope"}
ADMIN_CONTROLS = ("memory_rag_k", "memory_rag_threshold", "cross_chat_hint_k", "ux_auto_open_links",
                  "ux_auto_open_outputs", "ux_auto_open_max_tabs", "sub_agents_in_separate_terminals",
                  "speech_tts_enabled")


def _changed(value):
    """Another value of the same kind."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return value + "x"
    return ["changed"] if isinstance(value, list) or value is None else {**value, "changed": True}


def _difference(before: dict, after: dict) -> set:
    return {k for k in before.keys() | after.keys()
            if json.dumps(before.get(k, "-"), sort_keys=True) != json.dumps(after.get(k, "-"), sort_keys=True)}


def _view(user: dict) -> dict:
    return Config.config_for_user(Config.load(), user["user_scope_id"], user["role"], username=user["username"])


def _ws_view(monkeypatch, user: dict) -> dict:
    """The `config_update` a real `/ws` connection answers `get_config` with."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"sub": "7", "user_scope_id": user["user_scope_id"], "username": user["username"],
                        "role": user["role"]}, "s" * 32, algorithm="HS256")
    box = {}
    with TestClient(shared_app(), client=("127.0.0.1", 40000)).websocket_connect(f"/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "get_config"}))

        def pump():
            for _ in range(100):
                msg = ws.receive_json()
                if msg.get("type") == "config_update":
                    box["config"] = msg["config"]
                    return

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        reader.join(20)
    return box["config"]


# ── shared settings ────────────────────────────────────────────────────────────────────

@LANES
def test_an_ordinary_accounts_save_changes_no_shared_setting(stored, monkeypatch, lane):
    """Every key there is, with another value, and names nobody declared. MUTATION: keep one key
    of the body for a non-admin in `split_connection_toggles` - red."""
    before = Config.load()
    body = {k: _changed(v) for k, v in Config.DEFAULTS.items()}
    body |= {"vaf_home": "/tmp/elsewhere", "a_key_of_tomorrow": 1, "": 1}
    assert len(body) > 400
    _save(lane, monkeypatch, NON_ADMIN, body)
    after = stored.raw()
    assert _difference(before, after) == OWN_KEYS
    assert after["tts_auto_speak_by_scope"] == {TENANT_SCOPE: True}
    assert set(after["connection_enabled_by_scope"]) == {TENANT_SCOPE}


@LANES
@pytest.mark.parametrize("key", ADMIN_CONTROLS)
def test_the_administrator_still_changes_what_the_page_offers_him(stored, monkeypatch, lane, key):
    """MUTATION: drop the body of an admin's save too - red."""
    _save(lane, monkeypatch, LOCAL_ADMIN, {key: _changed(Config.DEFAULTS[key])})
    assert stored.raw()[key] == _changed(Config.DEFAULTS[key]) != Config.DEFAULTS[key]


@LANES
def test_the_own_switches_of_a_whole_page_save_still_work(stored, monkeypatch, lane):
    """MUTATION: empty the body before the switches are taken out - red."""
    others = {OTHER["user_scope_id"]: {"telegram": False}}
    stored.write({**copy.deepcopy(STORED), "connection_enabled_by_scope": others})
    before = Config.load()
    _save(lane, monkeypatch, NON_ADMIN, PAGE)
    after = stored.raw()
    own = after["connection_enabled_by_scope"].pop(TENANT_SCOPE)
    assert {own[channel] for channel in ("telegram", "whatsapp", "veyllo_app")} == {True}
    assert after["connection_enabled_by_scope"] == others
    assert _difference(before, after) <= OWN_KEYS


# ── reading aloud, each account's own ──────────────────────────────────────────────────

@LANES
@pytest.mark.parametrize("default", [False, True])
@pytest.mark.parametrize("who", [NON_ADMIN, LOCAL_ADMIN, SECOND_ADMIN], ids=["member", "local", "second"])
def test_reading_aloud_is_each_accounts_own_choice(stored, monkeypatch, lane, who, default):
    """One account's choice reaches nobody else, whoever makes it, and the stored value stays the
    default of the rest. MUTATIONS: write it into the shared key; leave the effective value out of
    `config_for_user`; answer an admin the shared value - each red."""
    stored.write({**copy.deepcopy(STORED), "tts_auto_speak": default})
    everybody = [NON_ADMIN, OTHER, LOCAL_ADMIN, SECOND_ADMIN]
    assert [_view(u)["tts_auto_speak"] for u in everybody] == [default] * 4
    _save(lane, monkeypatch, who, {"tts_auto_speak": not default})
    raw = stored.raw()
    assert raw["tts_auto_speak"] is default
    assert raw["tts_auto_speak_by_scope"] == {who["user_scope_id"]: not default}
    for user in everybody:
        view = _view(user)
        assert view["tts_auto_speak"] is ((not default) if user is who else default), user["username"]
        assert "tts_auto_speak_by_scope" not in view
    _save(lane, monkeypatch, who, {"tts_auto_speak": default})
    assert _view(who)["tts_auto_speak"] is default


def test_every_answer_carries_the_callers_own_value(stored, monkeypatch):
    """The answer of a save, `GET /api/config` and the socket's `config_update`. MUTATION: build
    one of them from the stored config - red."""
    import asyncio
    from types import SimpleNamespace

    from vaf.api.config_routes import get_config
    answer = _patch({"tts_auto_speak": True}, NON_ADMIN)
    answer = answer.get("config", answer)
    assert answer["tts_auto_speak"] is True and "tts_auto_speak_by_scope" not in answer
    for user, own in ((NON_ADMIN, True), (OTHER, False), (LOCAL_ADMIN, False)):
        got = asyncio.run(get_config(SimpleNamespace(state=SimpleNamespace(user=dict(user)))))
        pushed = _ws_view(monkeypatch, user)
        for view in (got, pushed):
            assert view["tts_auto_speak"] is own and "tts_auto_speak_by_scope" not in view


@LANES
@pytest.mark.parametrize("who", [NON_ADMIN, LOCAL_ADMIN], ids=["member", "admin"])
def test_only_a_choice_is_stored(stored, monkeypatch, lane, who):
    """A page sends its whole copy with every save: the value it was given is no choice. A value
    that is not true or false is none either, and the map is nobody's to send. MUTATIONS: write
    an unchanged value; take any truthy value; merge the map - each red."""
    before = stored.raw()
    for body in ({"tts_auto_speak": False}, {"tts_auto_speak": "yes"}, {"tts_auto_speak": 1},
                 {"tts_auto_speak": None}, {"tts_auto_speak_by_scope": {OTHER["user_scope_id"]: True}}):
        _save(lane, monkeypatch, who, body)
        after = stored.raw()
        assert not after.get("tts_auto_speak_by_scope"), body
        assert after["tts_auto_speak"] is before["tts_auto_speak"], body


def test_a_local_admin_without_a_scope_is_the_local_admin(stored):
    """The desktop app and the attached terminal carry no scope of their own. MUTATION: pass no
    scope on - red."""
    Config.apply_settings_save({"tts_auto_speak": True}, user_scope_id=None, is_admin=True)
    raw = stored.raw()
    assert raw["tts_auto_speak_by_scope"] == {LOCAL_ADMIN_SCOPE: True} and raw["tts_auto_speak"] is False
    assert Config.config_for_user(raw, None, "admin")["tts_auto_speak"] is True
    assert _view(SECOND_ADMIN)["tts_auto_speak"] is False
    Config.apply_settings_save({"tts_auto_speak": True}, user_scope_id=None, is_admin=False)
    assert stored.raw() == raw


# ── the size of a save ─────────────────────────────────────────────────────────────────

def _body_of(size: int) -> dict:
    # Two bytes a letter: the bound counts bytes, not letters.
    room = size - len(json.dumps({"theme": ""}))
    return {"theme": "\u00e9" * (room // 2) + "a" * (room % 2)}


@LANES
@pytest.mark.parametrize("who", [NON_ADMIN, LOCAL_ADMIN], ids=["member", "admin"])
def test_a_save_has_a_largest_size(stored, monkeypatch, lane, who):
    """MUTATIONS: no comparison in `require_save_body`; `>=` instead of `>`; letters counted
    instead of bytes - each red."""
    assert Config.MAX_SAVE_BYTES == 4 * 1024 * 1024
    before = stored.path.read_bytes()
    too_large = _body_of(Config.MAX_SAVE_BYTES + 1)
    if lane == "ws":
        frame = _ws_save(monkeypatch, who, too_large, expect="error")
        assert "at most 4 MB" in frame["error"] and frame["code"] == "invalid_command"
    else:
        with pytest.raises(HTTPException) as refused:
            _patch(too_large, who)
        assert refused.value.status_code == 422 and "at most 4 MB" in str(refused.value.detail)
    assert stored.path.read_bytes() == before
    fits = _body_of(Config.MAX_SAVE_BYTES)
    _save(lane, monkeypatch, who, fits)
    assert (stored.raw().get("theme") == fits["theme"]) is (who is LOCAL_ADMIN)


# ── the whole save, at random ──────────────────────────────────────────────────────────

def _random_value(rng: random.Random, depth: int = 0):
    kind = rng.randrange(9 if depth < 3 else 6)
    if kind < 6:
        return [True, False, None, rng.randint(-5, 5), rng.random(), rng.choice(["", "x", "true", TENANT_SCOPE])][kind]
    if kind == 6:
        return [_random_value(rng, depth + 1) for _ in range(rng.randrange(3))]
    return {rng.choice(["enabled", "whitelist", "bot_token", TENANT_SCOPE, OTHER["user_scope_id"], "z"]):
            _random_value(rng, depth + 1) for _ in range(rng.randrange(4))}


def _fuzz(draws: int, seed: int, monkeypatch) -> int:
    """Random saves of one account after each other. Stored before and after may differ only in
    that account's own switches and its own choice, which are what the body said."""
    from vaf.core import channel_secrets
    monkeypatch.setattr(channel_secrets, "may_hold_channel_secret", lambda *_a, **_k: False)
    rng, held = random.Random(seed), {"cfg": {**copy.deepcopy(STORED), **{"z": 1}}}
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: copy.deepcopy(held["cfg"])))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, cfg: held.update(cfg=copy.deepcopy(cfg))))
    names = sorted(Config.DEFAULTS) + ["vaf_home", "z", "", "signal_config"]
    blocks = sorted(Config.CONNECTION_CONFIG_KEYS)
    wrote = 0
    for draw in range(draws):
        body = {rng.choice(names): _random_value(rng) for _ in range(rng.randrange(12))}
        for key in rng.sample(blocks, rng.randrange(3)):
            body[key] = {"enabled": _random_value(rng), "bot_token": "t"}
        for key in OWN_KEYS | {"tts_auto_speak"}:
            if rng.random() < 0.4:
                body[key] = _random_value(rng)
        who = rng.choice([NON_ADMIN, OTHER])
        scope = who["user_scope_id"]
        before = copy.deepcopy(held["cfg"])
        Config.apply_settings_save(copy.deepcopy(body), user_scope_id=scope, is_admin=False)
        after = held["cfg"]
        told = (seed, draw, body)
        assert _difference(before, after) <= OWN_KEYS, told
        for key in OWN_KEYS:
            assert _difference(before.get(key) or {}, after.get(key) or {}) <= {scope}, told
        said = body.get("tts_auto_speak")
        expected = said if isinstance(said, bool) else Config.own_auto_speak(before, scope)
        assert Config.own_auto_speak(after, scope) is expected, told
        own = (after.get("connection_enabled_by_scope") or {}).get(scope) or {}
        assert all(isinstance(on, bool) for on in own.values()), told
        for key in blocks:
            if isinstance(body.get(key), dict) and "enabled" in body[key]:
                assert own[key[:-len("_config")]] is bool(body[key]["enabled"]), told
        wrote += before != after
    return wrote


def test_a_random_save_writes_only_what_is_its_own(stored, monkeypatch):
    """MUTATIONS: let one key through; write the choice under another account - each red."""
    assert _fuzz(300, 406, monkeypatch) > 50     # the draws reach the writes at all


# ── the page and the docs ──────────────────────────────────────────────────────────────

SETTINGS = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")


def _span(text: str, start: int) -> tuple:
    """From the bracket at `start` to the one that closes it."""
    pairs, depth = {"(": ")", "{": "}"}, 0
    opening = text[start]
    for at in range(start, len(text)):
        depth += (text[at] == opening) - (text[at] == pairs[opening])
        if not depth:
            return start, at
    raise AssertionError("unbalanced")


def _spans(gate: str) -> list:
    """The bracket each match of `gate` ends or starts with, to the one that closes it."""
    return [_span(SETTINGS, m.end() - 1 if m.group().endswith("? (") else m.start())
            for m in re.finditer(gate, SETTINGS)]


def test_the_page_offers_an_ordinary_account_no_control_it_cannot_change():
    """MUTATIONS: take the condition off the Automation section or off the memory numbers; put the
    voice output switch into the ordinary account's half - each red."""
    tabs = _spans(r"\{activeTab === '(persona|voice|interface)' && \(")
    assert len(tabs) == 3
    admin = _spans(r"\{currentUser\?\.role === 'admin' && \(")
    admin += _spans(r"currentUser\?\.role === 'admin'(?: && [^?()]+)? \? \(")
    voice_start, voice_end = [s for s in _spans(r"\{currentUser\?\.role !== 'admin' \? \(")
                              if "autoSpeak" in SETTINGS[slice(*s)]][0]
    whole = SETTINGS.rindex("{currentUser", 0, voice_start)
    admin.append((voice_end, _span(SETTINGS, whole)[1]))
    offered = {m.group(1) for m in re.finditer(r"handleChange\('(\w+)'", SETTINGS)
               if any(a < m.start() < b for a, b in tabs) and not any(a < m.start() < b for a, b in admin)}
    # The threshold is handed to a component that draws its control for an admin only.
    assert offered == {"tts_auto_speak", "speaker_id_threshold"}
    for key in ADMIN_CONTROLS:
        assert f"handleChange('{key}'" in SETTINGS, key
    member = SETTINGS[voice_start:voice_end]
    assert "handleChange('tts_auto_speak'" in member and "tVoice('managedByAdmin')" in member
    # The heading goes with its controls: nothing of the section is left without them.
    heading, = [m.start() for m in re.finditer(r"<Section title=\{tInterface\('automation'\)\}>", SETTINGS)]
    assert any(a < heading < b for a, b in admin)


def test_the_tab_limit_is_the_key_the_search_reads():
    """The field wrote `ux_auto_open_max`, which nobody reads. MUTATION: the old name in the page,
    or no fallback for an empty field - red."""
    for folder in ("app", "components", "lib", "hooks"):
        for path in (ROOT / "web" / folder).rglob("*.ts*"):
            assert not re.search(r"ux_auto_open_max\b", path.read_text(encoding="utf-8")), path
    assert "handleChange('ux_auto_open_max_tabs', Math.max(1, Math.min(20, parseInt(v) || 8)))" in SETTINGS
    assert "value={localConfig.ux_auto_open_max_tabs ?? 8}" in SETTINGS
    assert Config.DEFAULTS["ux_auto_open_max_tabs"] == 8
    assert '"ux_auto_open_max_tabs"' in (ROOT / "vaf" / "tools" / "search.py").read_text(encoding="utf-8")


def test_the_list_of_forbidden_names_is_gone():
    """Two rules for one question is how a key went missing from one of them. MUTATION: name one
    in a comment - red."""
    gone = re.compile(r"GLOBAL_CONFIG_KEY|MEMBER_CONFIG_KEYS|is_global_config_key|filter_for_non_admin")
    named = [str(path.relative_to(ROOT)) for folder, kind in (("vaf", "*.py"), ("tests", "*.py"), ("docs", "*.md"))
             for path in (ROOT / folder).rglob(kind)
             if path != Path(__file__).resolve() and "node_modules" not in path.parts
             and gone.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert named == []


def test_the_schema_says_whose_the_settings_are():
    """MUTATION: drop "Admin-only" from one row - red."""
    schema = (ROOT / "docs" / "setup" / "CONFIG_SCHEMA.md").read_text(encoding="utf-8")
    for key in ADMIN_CONTROLS:
        row, = re.findall(rf"^\| `{key}` \|.*$", schema, re.M)
        assert "admin-only" in row.lower(), key
    row, = re.findall(r"^\| `tts_auto_speak` \|.*$", schema, re.M)
    assert "Each account's own choice" in row and "Admin-only" not in row
