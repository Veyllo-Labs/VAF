# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The WhatsApp writers of the configuration lose no other write.

Each of them loads the whole configuration, changes its part and saves the whole. A setting saved
by somebody else between that load and that save was written back to its old value. Each now holds
`Config._locked()` from the load to the save, the way `channel_pairing` does.

A real configuration file in a scratch folder.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from vaf.api import whatsapp_bridge as wa
from vaf.api import whatsapp_routes as routes
from vaf.core.config import Config
from vaf.core.platform import Platform

ADM = "ab12cd34-0000-4000-8000-0000000000aa"
ALI = "ab12cd34-0000-4000-8000-000000000001"
PHONE = "+4917000000011"
LID = "100000000000042@lid"


@pytest.fixture
def config_file(monkeypatch, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", app)
    monkeypatch.setattr(Config, "CONFIG_FILE", app / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    monkeypatch.setattr(wa, "is_bridge_running", lambda: False)
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: None)
    monkeypatch.setattr(routes, "log_security_event", lambda *a, **k: None)
    (app / "config.json").write_text(json.dumps({
        "local_admin_scope_id": ADM, "local_admin_username": "admin",
        "whatsapp_config": {"enabled": True, "whitelist": [
            {"phone_number": PHONE, "user_scope_id": ALI, "vaf_username": "alice"}]}}), encoding="utf-8")
    return app / "config.json"


def _request():
    return SimpleNamespace(state=SimpleNamespace(
        user={"username": "alice", "role": "user", "user_scope_id": ALI}))


def _remove():
    asyncio.run(routes.remove_whitelist_entry(_request(), routes.WhitelistAddRequest(phone_number=PHONE)))


def _assign():
    asyncio.run(routes.assign_lid_to_number(_request(), routes.LidAssignRequest(lid_jid=LID, phone_number=PHONE)))


def _drop_self():
    wa._drop_self_number_from_whitelist("alice", ALI, PHONE)


@pytest.mark.parametrize("write, done", [
    (_remove, lambda wc: wc["whitelist"] == []),
    (_assign, lambda wc: wc["lid_to_e164_by_scope"] == {ALI: {LID: PHONE}}),
    (_drop_self, lambda wc: wc["whitelist"] == []),
], ids=["whitelist-remove", "lid-assign", "drop-self-number"])
def test_the_writer_holds_the_lock_from_the_load_to_the_save(config_file, monkeypatch, write, done):
    """The configuration it saves was loaded inside the same hold of the lock, so nobody else
    can have saved in between. Read off the lock itself, not off a race. MUTATION: drop
    `with Config._locked()` from one of the three writers -> its row goes red."""
    from contextlib import contextmanager
    locked, load, save = Config._locked.__func__, Config.load.__func__, Config.save.__func__
    hold = {"depth": 0, "number": 0}
    loaded, saved = {}, []

    def now():
        return hold["number"] if hold["depth"] else None

    @contextmanager
    def counted(cls):
        with locked(cls):
            assert cls._filelock.is_locked
            hold["depth"] += 1
            hold["number"] += hold["depth"] == 1
            try:
                yield
            finally:
                hold["depth"] -= 1

    def spy_load(cls):
        cfg = load(cls)
        loaded[id(cfg)] = (cfg, now())
        return cfg

    def spy_save(cls, cfg, *a, **k):
        saved.append((now(), loaded[id(cfg)][1]))
        return save(cls, cfg, *a, **k)

    monkeypatch.setattr(Config, "_locked", classmethod(counted))
    monkeypatch.setattr(Config, "load", classmethod(spy_load))
    monkeypatch.setattr(Config, "save", classmethod(spy_save))
    write()
    [(at_save, at_load)] = saved
    assert at_save is not None and at_save == at_load
    assert done(json.loads(config_file.read_text(encoding="utf-8"))["whatsapp_config"])
