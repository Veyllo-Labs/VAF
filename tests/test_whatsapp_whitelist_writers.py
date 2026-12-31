# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The WhatsApp writers of the configuration lose no other write.

Each of them loads the whole configuration, changes its part and saves the whole. A setting saved
by somebody else between that load and that save was written back to its old value. Each now holds
`Config._locked()` from the load to the save, the way `channel_pairing` does.

A real configuration file in a scratch folder; the second writer is a thread, held by events.
"""
import asyncio
import json
import threading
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
def test_a_setting_saved_meanwhile_survives(config_file, monkeypatch, write, done):
    """After each load of the writer another thread saves a setting of its own. With the lock it
    has to wait; without it the writer's save puts the old value back. MUTATION: drop
    `with Config._locked()` from one of the three writers -> its row goes red."""
    load = Config.load.__func__
    writer, others = threading.current_thread(), []

    def other_save(key, saved):
        with Config._locked():
            cfg = Config.load()
            cfg[key] = True
            Config.save(cfg)
        saved.set()

    def load_then_let_the_other_in(cls):
        cfg = load(cls)
        if threading.current_thread() is writer:
            saved, key = threading.Event(), f"probe_{len(others)}"
            others.append(threading.Thread(target=other_save, args=(key, saved), daemon=True))
            others[-1].start()
            saved.wait(0.5)   # over at once without the lock; with it, the other one is waiting
        return cfg

    monkeypatch.setattr(Config, "load", classmethod(load_then_let_the_other_in))
    write()
    for other in others:
        other.join(15)
        assert not other.is_alive()
    stored = json.loads(config_file.read_text(encoding="utf-8"))
    assert done(stored["whatsapp_config"]), stored["whatsapp_config"]
    assert others and [i for i in range(len(others)) if not stored.get(f"probe_{i}")] == [], "a save was lost"
