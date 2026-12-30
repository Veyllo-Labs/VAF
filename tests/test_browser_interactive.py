# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The interactive-browser lease and its login lane, tested without a container.

Everything network-shaped (CDP resolution, cookie transfer, tab parking) is
patched at the module seam, so these tests pin the DECISIONS: who gets the
lease, when a ticket dies, what an agent run does to a person's session, and
that the storage-state file format round-trips unchanged between the export
and the load side (the agent's persistent sessions read the same files).
"""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from _value_types import assert_conforms
from fake_clock import only_on_thread
import vaf.core.browser_interactive as bi


@pytest.fixture
def mgr(monkeypatch, tmp_path):
    """A fresh manager with every network seam stubbed and HOME sandboxed."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("VAF_USER_SCOPE_ID", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_BROWSER_SCRUB", raising=False)
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", lambda base: "ws://stub/devtools/browser/x")
    monkeypatch.setattr(bi, "park_browser_idle", lambda base: None)
    monkeypatch.setattr(bi, "_current_page", lambda base: None)
    monkeypatch.delenv("VAF_BROWSER_DOWNLOADS", raising=False)
    dl_policy = []
    monkeypatch.setattr(bi, "_set_download_behavior",
                        lambda base, allow: dl_policy.append(allow))
    dl_purges = []
    monkeypatch.setattr(bi, "_purge_container_downloads",
                        lambda name: dl_purges.append(name))
    dl_sweeps = []
    monkeypatch.setattr(bi, "_sweep_container_downloads",
                        lambda name, scope: (dl_sweeps.append((name, scope)) or []))
    ws_syncs = []
    monkeypatch.setattr(bi, "_sync_workspace_to_container",
                        lambda name, scope, prev: (ws_syncs.append((name, scope)) or (("sig",), [])))
    cookie_calls = []

    def fake_cookie_op(base, op, cookies=None):
        cookie_calls.append((op, cookies))
        if op == "get":
            return [{"name": "exported", "value": "1", "domain": "example.com", "path": "/",
                     "expires": 123.0, "httpOnly": True, "secure": True, "sameSite": "Strict"}]
        return None

    monkeypatch.setattr(bi, "_cookie_op", fake_cookie_op)
    # The cross-scope handover is a VERIFIED profile wipe now, and every first
    # start() in a test IS a scope change (each test starts with an empty
    # cross-process owner record, see conftest `_isolated_browser_jar`).
    # Without this stub the whole lease matrix would shell out to docker.
    wipes = []
    monkeypatch.setattr(bi, "verified_profile_wipe",
                        lambda name, cdp_base="": (wipes.append(name) or True))
    m = bi.InteractiveBrowserManager()
    emitted = []
    m._emit = lambda payload, session_id: emitted.append((dict(payload), session_id))
    # No janitor thread in unit tests: its 5s cadence would outlive the test.
    m._ensure_janitor = lambda: None
    m._test_cookie_calls = cookie_calls
    m._test_dl_policy = dl_policy
    m._test_dl_purges = dl_purges
    m._test_dl_sweeps = dl_sweeps
    m._test_ws_syncs = ws_syncs
    m._test_emitted = emitted
    m._test_wipes = wipes
    return m


def _no_ipc_tasks(monkeypatch):
    class _FakeIPC:
        def get_active_tasks(self, session_id=None):
            return []

        def get_pending_tasks(self, session_id=None):
            return []

    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: _FakeIPC())


# ── lease matrix ──────────────────────────────────────────────────────────

def test_free_lease_is_taken_and_ticket_validates(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    assert r["status"] == "active"
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    assert mgr.validate_ticket(ticket) is not None
    assert mgr.validate_ticket("forged") is None


def test_same_window_start_updates_settings_and_keeps_ticket(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    t1 = mgr.start("scope-a", "sess-1")["streamPath"]
    r = mgr.start("scope-a", "sess-1", save=True)
    assert r["status"] == "active" and r["saving"] is True
    # Same window: the running iframe must not lose its ticket over a toggle.
    assert r["streamPath"] == t1


def test_same_scope_other_window_supersedes_with_fresh_ticket(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    t1 = mgr.start("scope-a", "sess-1")["streamPath"]
    old_ticket = t1.split("/t/")[1].split("/")[0]
    r = mgr.start("scope-a", "sess-2")
    assert r["status"] == "active"
    assert r["streamPath"] != t1
    assert mgr.validate_ticket(old_ticket) is None
    # The losing window was told why its stream died.
    assert any(p.get("reason") == "superseded" and sid == "sess-1"
               for p, sid in mgr._test_emitted)


def test_foreign_scope_is_busy_without_owner_details(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    r = mgr.start("scope-b", "sess-9")
    assert r["status"] == "busy"
    # The refusal must not leak who holds the lease.
    assert "scope-a" not in json.dumps(r)


def test_admin_evicts_foreign_lease(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    r = mgr.start("scope-b", "sess-9", is_admin=True)
    assert r["status"] == "active"
    assert mgr._lease.user_scope_id == "scope-b"


def test_stop_by_non_owner_refused_by_owner_allowed(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    assert mgr.stop("user", requester_scope="scope-b")["status"] == "busy"
    assert mgr.validate_ticket(ticket) is not None
    assert mgr.stop("user", requester_scope="scope-a")["status"] == "stopped"
    assert mgr.validate_ticket(ticket) is None


# ── the bytes of every lease state ────────────────────────────────────────

def _lease_state_log(mgr, monkeypatch):
    """Drives every lease state the manager builds, in one fixed sequence, and records each
    one as the browser gets it: `emit <session> <json>` for the port, `return <json>` for the
    answer the web server spreads into its direct reply. Tickets are counted (`tk<n>`), so
    the stream paths are fixed too."""
    _no_ipc_tasks(monkeypatch)
    counter = iter(range(1, 1000))
    monkeypatch.setattr(bi.secrets, "token_urlsafe", lambda n=None: f"tk{next(counter)}")
    log = []
    mgr._emit = lambda payload, session_id: log.append(
        f"emit {session_id} {json.dumps(dict(payload))}")

    def ret(payload):
        log.append(f"return {json.dumps(payload)}")

    # A fresh lease, then the same scope from another window (the old one is told).
    ret(mgr.start("scope-a", "sess-1"))
    ret(mgr.start("scope-a", "sess-2"))
    # A foreign scope is refused without owner details.
    ret(mgr.start("scope-b", "sess-9"))
    # The viewer's first real frame, then its socket closing.
    ticket = mgr._lease.ticket
    mgr.stream_connected(ticket)
    mgr.stream_bytes(ticket, 49132)
    mgr.stream_disconnected(ticket)
    # A stop by another scope, by the owner, and with no lease at all.
    ret(mgr.stop("user", requester_scope="scope-b"))
    ret(mgr.stop("user", requester_scope="scope-a"))
    ret(mgr.stop("user"))
    # An agent run takes the browser over and hands it back (resumable).
    ret(mgr.start("scope-a", "sess-1"))
    mgr.stop_for_agent_run()
    ret(mgr.start("scope-a", "sess-1"))                  # no watch grant yet
    mgr.agent_stream_started("sess-1")
    ret(mgr.start("scope-a", "sess-1"))                  # the run's own window watches
    mgr.agent_run_ended()
    # A run that evicted nobody tells the last window the browser is free.
    ret(mgr.start("scope-a", "sess-5"))
    ret(mgr.stop("user", requester_scope="scope-a"))
    mgr.stop_for_agent_run()
    mgr.agent_run_ended()
    # A run on another browser evicted this lease and gives it back.
    ret(mgr.start("scope-a", "sess-1"))
    mgr.evict_for_run_elsewhere()
    mgr.give_back_elsewhere()
    # The container does not answer.
    monkeypatch.setattr(bi, "resolve_cdp_ws_url",
                        lambda base: (_ for _ in ()).throw(RuntimeError("down")))
    ret(mgr.start("scope-a", "sess-1"))
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", lambda base: "ws://stub/devtools/browser/x")
    # The cross-process record refuses: another lease, a run, an unreadable record.
    from vaf.core.browser_jar import KIND_LEASE, KIND_RUN
    for kind in (KIND_LEASE, KIND_RUN, "unknown"):
        mgr._claim_shared = (lambda k: lambda *a, **kw: (None, {"kind": k}))(kind)
        ret(mgr.start("scope-a", "sess-1"))
    del mgr._claim_shared
    # The jar handover refuses: a transfer still runs, or the wipe failed.
    mgr._jar_holds = lambda scope: (False, "inst")
    for error in (bi.BrowserTransferRunning("busy"), bi.BrowserHandoverError("wipe")):
        def take(scope, lane, instance, error=error):
            raise error
        mgr._take_jar = take
        ret(mgr.start("scope-a", "sess-1"))
    del mgr._jar_holds, mgr._take_jar
    # A revoked account, at the top of start() and at the lease install.
    monkeypatch.setattr(bi, "_scope_revoked", lambda scope: True)
    ret(mgr.start("scope-a", "sess-1"))
    asked = iter([False, True])
    monkeypatch.setattr(bi, "_scope_revoked", lambda scope: next(asked))
    ret(mgr.start("scope-a", "sess-1"))
    monkeypatch.setattr(bi, "_scope_revoked", lambda scope: False)
    # A truthy save that is no bool: the lease state reports it as the stop sees it.
    ret(mgr.start("scope-a", "sess-1", save=1))
    ret(mgr.stop("user", requester_scope="scope-a"))
    return log


def test_every_lease_state_keeps_its_bytes(mgr, monkeypatch):
    """Every state of the hand-driven browser's lease, byte for byte, and the session each
    one is emitted to. MUTATIONS: swap `reason` and `saving` in the builder's literal - red;
    coerce `saving=bool(saving)` in the builder - red (the `save=1` stop row); drop
    `viewer_connected=` from `_payload` - red (the error rows); emit the superseded state to
    the new session - red. Every state keeps the value types `browser_interactive_state`
    declares (tests/_value_types.py), except the two rows of the `save=1` stop: `start` types
    `save` as a bool, every caller hands one, and the stop reports what it was handed. The
    types are read before the bytes are compared. MUTATION: `viewer_connected=int(...)` in
    `_payload` - red (the value types)."""
    log = _lease_state_log(mgr, monkeypatch)
    handed = [line for line in log if '"saving": 1,' in line]
    assert len(handed) == 2 and all("stopped" in line for line in handed), handed
    for line in log:
        if line not in handed:
            assert_conforms(json.loads(line.split(" ", 2)[-1] if line.startswith("emit ")
                                       else line.split(" ", 1)[1]), "browser_interactive_state")
    assert log == _LEASE_STATE_BYTES


# Captured before the states had one builder; the order of the keys is the wire's.
_LEASE_STATE_BYTES = [
    'emit sess-1 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk1/index.html?path=api/browser-vnc/t/tk1/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk1/index.html?path=api/browser-vnc/t/tk1/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'emit sess-1 {"status": "stopped", "reason": "superseded", "saving": false,'
    ' "streamPath": ""}',
    'emit sess-2 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk2/index.html?path=api/browser-vnc/t/tk2/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk2/index.html?path=api/browser-vnc/t/tk2/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "busy", "reason": "other_user", "saving": false, "streamPath": ""}',
    'emit sess-2 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk2/index.html?path=api/browser-vnc/t/tk2/websockify&resize=remote",'
    ' "viewerConnected": true}',
    'emit sess-2 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk2/index.html?path=api/browser-vnc/t/tk2/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "busy", "reason": "not_owner", "saving": false, "streamPath": ""}',
    'emit sess-2 {"status": "stopped", "reason": "user", "saving": true,'
    ' "streamPath": ""}',
    'return {"status": "stopped", "reason": "user", "saving": true, "streamPath": ""}',
    'return {"status": "stopped", "reason": "user", "saving": false, "streamPath": ""}',
    'emit sess-1 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk3/index.html?path=api/browser-vnc/t/tk3/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk3/index.html?path=api/browser-vnc/t/tk3/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'emit sess-1 {"status": "stopped", "reason": "agent_takeover", "saving": true,'
    ' "streamPath": ""}',
    'return {"status": "agent_active", "reason": "agent_run", "saving": false,'
    ' "streamPath": "", "viewerConnected": false}',
    'emit sess-1 {"status": "agent_active", "reason": "agent_run", "saving": false,'
    ' "streamPath": "/api/browser-vnc/t/tk4/index.html?path=api/browser-vnc/t/tk4/websockify&resize=remote&view_only=1",'
    ' "viewerConnected": false}',
    'return {"status": "agent_active", "reason": "agent_run", "saving": false,'
    ' "streamPath": "/api/browser-vnc/t/tk4/index.html?path=api/browser-vnc/t/tk4/websockify&resize=remote&view_only=1",'
    ' "viewerConnected": false}',
    'emit sess-1 {"status": "stopped", "reason": "agent_done", "saving": false,'
    ' "streamPath": "", "resumable": true}',
    'emit sess-5 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk5/index.html?path=api/browser-vnc/t/tk5/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk5/index.html?path=api/browser-vnc/t/tk5/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'emit sess-5 {"status": "stopped", "reason": "user", "saving": true,'
    ' "streamPath": ""}',
    'return {"status": "stopped", "reason": "user", "saving": true, "streamPath": ""}',
    'emit sess-5 {"status": "stopped", "reason": "agent_done", "saving": false,'
    ' "streamPath": "", "resumable": false}',
    'emit sess-1 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk6/index.html?path=api/browser-vnc/t/tk6/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk6/index.html?path=api/browser-vnc/t/tk6/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'emit sess-1 {"status": "stopped", "reason": "agent_takeover", "saving": true,'
    ' "streamPath": ""}',
    'emit sess-1 {"status": "stopped", "reason": "agent_done", "saving": false,'
    ' "streamPath": "", "resumable": true}',
    'return {"status": "error", "reason": "browser_unavailable", "saving": false,'
    ' "streamPath": "", "viewerConnected": false}',
    'return {"status": "busy", "reason": "in_use", "saving": false, "streamPath": ""}',
    'return {"status": "agent_active", "reason": "agent_run", "saving": false,'
    ' "streamPath": "", "viewerConnected": false}',
    'return {"status": "error", "reason": "handover_failed", "saving": false,'
    ' "streamPath": "", "viewerConnected": false}',
    'return {"status": "busy", "reason": "transfer_running", "saving": false,'
    ' "streamPath": ""}',
    'return {"status": "error", "reason": "handover_failed", "saving": false,'
    ' "streamPath": "", "viewerConnected": false}',
    'return {"status": "stopped", "reason": "account_revoked", "saving": false,'
    ' "streamPath": ""}',
    'return {"status": "stopped", "reason": "account_revoked", "saving": false,'
    ' "streamPath": ""}',
    'emit sess-1 {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk7/index.html?path=api/browser-vnc/t/tk7/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'return {"status": "active", "reason": "", "saving": true,'
    ' "streamPath": "/api/browser-vnc/t/tk7/index.html?path=api/browser-vnc/t/tk7/websockify&resize=remote",'
    ' "viewerConnected": false}',
    'emit sess-1 {"status": "stopped", "reason": "user", "saving": 1, "streamPath": ""}',
    'return {"status": "stopped", "reason": "user", "saving": 1, "streamPath": ""}',
]


# ── agent coordination ────────────────────────────────────────────────────

def test_agent_takeover_evicts_and_blocks_until_run_ends(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    mgr.stop_for_agent_run()
    assert mgr.validate_ticket(ticket) is None
    assert mgr.start("scope-a", "sess-1")["status"] == "agent_active"
    mgr.agent_run_ended()
    assert mgr.start("scope-a", "sess-1")["status"] == "active"


def test_takeover_skips_tab_parking(mgr, monkeypatch):
    """Parking on takeover would close the very tabs the agent is about to use."""
    _no_ipc_tasks(monkeypatch)
    parked = []
    monkeypatch.setattr(bi, "park_browser_idle", lambda base: parked.append(base))
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    assert parked == []
    mgr.agent_run_ended()
    mgr.start("scope-a", "sess-1")
    mgr.stop("user", requester_scope="scope-a")
    assert len(parked) == 1


def test_spawned_child_task_counts_as_agent_active(mgr, monkeypatch):
    class _Task:
        agent_type = "browser_agent"

    class _FakeIPC:
        def get_active_tasks(self, session_id=None):
            return [_Task()]

        def get_pending_tasks(self, session_id=None):
            return []

    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: _FakeIPC())
    assert mgr.is_agent_active() is True
    assert mgr.start("scope-a", "sess-1")["status"] == "agent_active"


def test_other_subagent_types_do_not_block(mgr, monkeypatch):
    class _Task:
        agent_type = "coding_agent"

    class _FakeIPC:
        def get_active_tasks(self, session_id=None):
            return [_Task()]

        def get_pending_tasks(self, session_id=None):
            return []

    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: _FakeIPC())
    assert mgr.is_agent_active() is False


# ── cookie jar handover and the login lane ────────────────────────────────

def test_foreign_handover_wipes_the_profile_before_loading(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop("user", requester_scope="scope-a")
    before_wipes = len(mgr._test_wipes)
    before = len(mgr._test_cookie_calls)
    mgr.start("scope-b", "sess-2")
    # A scope change is a VERIFIED profile wipe (cookies, localStorage,
    # history, saved passwords all die with the profile) plus the cookie
    # clear as the belt behind it - never the same-scope quick scrub.
    assert len(mgr._test_wipes) == before_wipes + 1, \
        "a scope change must never inherit the previous user's state"
    ops = [op for op, _ in mgr._test_cookie_calls[before:]]
    assert "clear_cookies" in ops


def test_first_start_after_process_boot_wipes_the_unknown_jar(mgr, monkeypatch):
    """With no record vouching for the owner the container may still hold
    anyone's state; trusting that gap is how residue crosses users. The same
    scope refreshing afterwards keeps its state."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    assert len(mgr._test_wipes) == 1
    mgr.start("scope-a", "sess-1")
    assert len(mgr._test_wipes) == 1


def test_save_exports_to_the_scope_file_on_stop(mgr, monkeypatch, tmp_path):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1", save=True)
    mgr.stop("user", requester_scope="scope-a")
    path = bi.browser_storage_state_path("scope-a", "default")
    # Through the at-rest reader: the store is encrypted on disk now.
    from vaf.core import data_files
    state = data_files.read_json(path)
    assert [c["name"] for c in state["cookies"]] == ["exported"]
    assert state["origins"] == []


def test_stop_without_save_exports_nothing(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1", save=False)
    mgr.stop("user", requester_scope="scope-a")
    assert not any(op == "get" for op, _ in mgr._test_cookie_calls)


# ── storage-state format round-trip (shared with the agent lane) ──────────

def test_cookie_roundtrip_preserves_the_playwright_shape(tmp_path):
    cdp_cookies = [
        {"name": "keep", "value": "v", "domain": ".example.com", "path": "/p",
         "expires": 1900000000.0, "httpOnly": True, "secure": True, "sameSite": "None"},
        {"name": "session_cookie", "value": "s", "domain": "example.com", "path": "/"},
    ]
    path = str(tmp_path / "state.json")
    bi._export_storage_cookies(path, cdp_cookies)

    # Through the at-rest reader: the store is encrypted on disk now.
    from vaf.core import data_files
    state = data_files.read_json(path)
    assert set(state.keys()) == {"cookies", "origins"}
    # Exactly the 8 fields the agent lane's export writes, defaults included.
    assert state["cookies"][1] == {
        "name": "session_cookie", "value": "s", "domain": "example.com", "path": "/",
        "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax",
    }

    loaded = bi._load_storage_cookies(path)
    by_name = {c["name"]: c for c in loaded}
    # A stored session cookie (expires -1) must be loaded WITHOUT the expires
    # key: CDP rejects -1, which is why the agent lane's restore drops it too.
    assert "expires" not in by_name["session_cookie"]
    assert by_name["keep"]["expires"] == 1900000000.0
    assert by_name["keep"]["sameSite"] == "None"


def test_load_tolerates_missing_or_broken_file(tmp_path):
    assert bi._load_storage_cookies(str(tmp_path / "absent.json")) == []
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert bi._load_storage_cookies(str(broken)) == []


# ── stream presence bookkeeping ───────────────────────────────────────────

def test_stream_connection_counting(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    assert mgr.stream_connected(ticket) is True
    assert mgr.stream_connected("forged") is False
    assert mgr._lease.stream_connections == 1
    before = mgr._lease.last_disconnect
    mgr.stream_disconnected(ticket)
    assert mgr._lease.stream_connections == 0
    assert mgr._lease.last_disconnect >= before


def test_helpers_never_raise_without_a_manager(monkeypatch):
    """The browser_agent hooks run on every tool call; they must be inert on error."""
    monkeypatch.setattr(bi, "get_interactive_manager",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    bi.stop_for_agent_run()
    bi.agent_stream_started("sess-1")
    bi.agent_run_ended()


# ── the run's watch-only stream grant ─────────────────────────────────────

def test_agent_watch_grant_lifecycle(mgr, monkeypatch):
    """The grant's ticket validates for the duration of the run and dies with it."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    mgr.stop_for_agent_run()
    mgr.agent_stream_started("sess-run")
    payload, sid = mgr._test_emitted[-1]
    assert sid == "sess-run"
    assert payload["status"] == "agent_active"
    assert "view_only=1" in payload["streamPath"]
    ticket = payload["streamPath"].split("/t/")[1].split("/")[0]
    assert mgr.validate_ticket(ticket) is not None
    mgr.agent_run_ended()
    assert mgr.validate_ticket(ticket) is None


def test_watch_stream_goes_only_to_the_runs_session(mgr, monkeypatch):
    """A start() during a run hands the stream to the run's own session and the
    bare refusal to everyone else - the ticket is the capability."""
    _no_ipc_tasks(monkeypatch)
    mgr.stop_for_agent_run()
    mgr.agent_stream_started("sess-run")
    own = mgr.start("scope-a", "sess-run")
    assert own["status"] == "agent_active" and "view_only=1" in own["streamPath"]
    other = mgr.start("scope-b", "sess-other")
    assert other["status"] == "agent_active" and other["streamPath"] == ""
    mgr.agent_run_ended()


def test_watch_grant_viewer_connected_waits_for_pixels(mgr, monkeypatch):
    """The connecting cover works for the watch grant exactly as for a lease."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    mgr.stop_for_agent_run()
    mgr.agent_stream_started("sess-run")
    assert mgr._test_emitted[-1][0]["viewerConnected"] is False
    ticket = mgr._test_emitted[-1][0]["streamPath"].split("/t/")[1].split("/")[0]
    assert mgr.stream_connected(ticket)
    assert mgr.stream_bytes(ticket, 45) is False           # handshake-sized
    assert mgr.stream_bytes(ticket, 49132) is True         # a real frame
    payload, sid = mgr._test_emitted[-1]
    assert sid == "sess-run" and payload["viewerConnected"] is True
    mgr.agent_run_ended()


def test_no_watch_grant_inside_a_spawned_child(mgr, monkeypatch):
    """In the child the singleton is not the one the proxy validates against:
    a grant made there would be a link to a 403, so the helper stands down."""
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    mgr.agent_stream_started("sess-run")
    assert mgr._agent_stream is None and mgr._test_emitted == []


# ── the give-back after an agent takeover ─────────────────────────────────

def test_takeover_remembers_the_holder_and_run_end_says_resumable(mgr, monkeypatch):
    """The run only borrows the browser: the evicted holder's session is told
    resumable on run end, exactly once."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    mgr.agent_run_ended()
    resumable = [(p, sid) for p, sid in mgr._test_emitted
                 if p.get("reason") == "agent_done" and p.get("resumable")]
    assert resumable == [({"status": "stopped", "reason": "agent_done",
                           "saving": False, "streamPath": "", "resumable": True},
                          "sess-1")]
    # Consumed: a second run that evicted nobody offers nobody a give-back.
    mgr.stop_for_agent_run()
    mgr.agent_run_ended()
    assert [1 for p, _ in mgr._test_emitted if p.get("resumable")] == [1]


def test_a_queued_run_keeps_the_give_back_for_the_last_runs_end(mgr, monkeypatch):
    """A second run queues while the first drives (no lease left to evict): the person the
    first run evicted gets the browser back when the LAST run ends, once, and nobody is told
    the browser is free while a run is still queued. MUTATION: clear the holder on every
    eviction call, or give back on every run's end - red."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()             # run A evicts the person
    mgr.stop_for_agent_run()             # run B queues behind it
    mgr.agent_run_ended()                # A ends, B drives next
    assert not [p for p, _ in mgr._test_emitted if p.get("reason") == "agent_done"], (
        "the browser was announced free while a run was still queued")
    mgr.agent_run_ended()                # B ends
    resumable = [sid for p, sid in mgr._test_emitted
                 if p.get("reason") == "agent_done" and p.get("resumable")]
    assert resumable == ["sess-1"], "the evicted person did not get the browser back"


def test_a_queued_run_that_leaves_without_driving_settles_the_give_back(mgr, monkeypatch):
    """The run ahead ended while a second was queued, then the second gave up at the gate:
    it is the last counted run, so its leaving gives the evicted person the browser back.
    MUTATION: no settlement in agent_run_abandoned - red."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()             # run A evicts the person
    mgr.stop_for_agent_run()             # run B queues behind it
    mgr.agent_run_ended()                # A ends; the give-back waits for B
    mgr.agent_run_abandoned()            # B times out at the gate
    resumable = [sid for p, sid in mgr._test_emitted
                 if p.get("reason") == "agent_done" and p.get("resumable")]
    assert resumable == ["sess-1"]


def test_an_abandoned_run_behind_a_driving_one_settles_nothing(mgr, monkeypatch):
    """A queued run that leaves while the run ahead still drives: the give-back stays that
    run's to settle."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    mgr.stop_for_agent_run()
    mgr.agent_run_abandoned()
    assert not [p for p, _ in mgr._test_emitted if p.get("reason") == "agent_done"]
    mgr.agent_run_ended()
    assert [sid for p, sid in mgr._test_emitted if p.get("resumable")] == ["sess-1"]


def test_a_spawned_run_counted_last_settles_a_deferred_give_back(mgr, monkeypatch):
    """An in-process run ends while a spawned run is still counted, then the spawned run's
    parent hands over to its child (notify=False) as the last counted run: the child runs in
    another process and can never settle this manager's holder, so this end gives the
    browser back, and announces no "free" browser. MUTATION: let the spawned end clear
    the deferred flag - red."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()             # in-process run A evicts the person
    mgr.stop_for_agent_run()             # spawned run S is counted
    mgr.agent_run_ended()                # A ends: deferred
    mgr.agent_run_ended(notify=False)    # S hands over to its child
    done = [(sid, p.get("resumable")) for p, sid in mgr._test_emitted
            if p.get("reason") == "agent_done"]
    assert done == [("sess-1", True)]


def test_no_lease_means_no_give_back(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.stop_for_agent_run()
    mgr.agent_run_ended()
    assert not any(p.get("resumable") for p, _ in mgr._test_emitted)


def test_the_takeover_hook_touches_no_jar(mgr, monkeypatch):
    """It fires at the top of run(), before the concurrency gate, so a scrub in
    there lands on a browser another run may still be driving: that run would
    be logged out of every site mid-task, and in full mode its Chromium killed.
    The eviction (and its cookie EXPORT) is all this hook may do."""
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setenv("VAF_BROWSER_SCRUB", "full")
    wipes = mgr._test_wipes
    mgr.start("scope-a", "sess-1", save=True)
    before = len(mgr._test_cookie_calls)
    wipes.clear()                    # the lease start did its own handover
    mgr.stop_for_agent_run()
    ops = [op for op, _ in mgr._test_cookie_calls[before:]]
    assert "scrub" not in ops and wipes == []
    assert "get" in ops              # the evicted holder's cookies are saved
    mgr.agent_run_ended()


def test_agent_run_hands_the_jar_to_the_runs_scope(mgr, monkeypatch):
    """The agent lane shares the one jar (browser_use works in the default
    context, measured), so a run of a different scope must scrub the previous
    holder's residue before it browses - after the gate, via this hook."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1", save=True)
    mgr.stop_for_agent_run()                     # exports scope-a's cookies
    before = len(mgr._test_cookie_calls)
    before_wipes = len(mgr._test_wipes)
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=True)
    # A scope change is the verified wipe plus the cookie-clear belt.
    assert len(mgr._test_wipes) == before_wipes + 1
    assert "clear_cookies" in [op for op, _ in mgr._test_cookie_calls[before:]]
    assert mgr._last_cookie_scope == "scope-b"
    # Ordering across the two hooks: the export happened before the wipe.
    all_ops = [op for op, _ in mgr._test_cookie_calls]
    assert all_ops.index("get") < len(all_ops) - 1
    mgr.agent_run_ended()


def test_non_persistent_run_starts_clean_even_for_the_same_scope(mgr, monkeypatch):
    """"Starts with a clean browser" is the tool's documented promise; a
    persistent run of the same scope keeps its own state instead."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop("user", requester_scope="scope-a")
    before = len(mgr._test_cookie_calls)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False)
    assert "scrub" in [op for op, _ in mgr._test_cookie_calls[before:]]
    before = len(mgr._test_cookie_calls)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
    assert "scrub" not in [op for op, _ in mgr._test_cookie_calls[before:]]


def test_scope_changes_always_wipe_and_full_mode_deepens_same_scope_starts(mgr, monkeypatch):
    """A change of hands is ALWAYS the verified profile wipe (not a mode).
    VAF_BROWSER_SCRUB=full's one remaining meaning: a same-scope clean start
    deepens from the quick scrub to a profile wipe too (verified, but a failed
    confirmation does not refuse the run)."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    assert len(mgr._test_wipes) == 1             # unknown jar counts as a change
    mgr.stop("user", requester_scope="scope-a")
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=True)
    assert len(mgr._test_wipes) == 2             # verified, mode-independent
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=False)
    assert len(mgr._test_wipes) == 2             # same scope: quick
    monkeypatch.setenv("VAF_BROWSER_SCRUB", "full")
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=False)
    assert len(mgr._test_wipes) == 3             # full deepens the clean start
    ops = [op for op, _ in mgr._test_cookie_calls]
    assert ops[-1] == "scrub"
    # An unconfirmed wipe is logged, the quick scrub still runs, the run goes on.
    monkeypatch.setattr(bi, "verified_profile_wipe", lambda name, cdp_base="": False)
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=False)
    assert [op for op, _ in mgr._test_cookie_calls][-1] == "scrub"


def test_takeover_hands_the_persons_page_to_the_runs_scope(mgr, monkeypatch):
    """A takeover of a live session is a HANDOVER: the run learns where the
    person was, once, and only the run of the same scope."""
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "_current_page",
                        lambda base: {"url": "https://shop.example/cart", "title": "Cart"})
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    # A foreign scope learns nothing - and does not consume it either.
    assert mgr.take_agent_handover("scope-b") is None
    h = mgr.take_agent_handover("scope-a")
    assert h is not None and h["url"] == "https://shop.example/cart"
    # Consume-once: a later unrelated run must not inherit "continue here".
    assert mgr.take_agent_handover("scope-a") is None
    mgr.agent_run_ended()


def test_handover_expires_and_an_idle_takeover_has_none(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    # No lease: nobody handed anything over.
    mgr.stop_for_agent_run()
    assert mgr.take_agent_handover("scope-a") is None
    mgr.agent_run_ended()
    monkeypatch.setattr(bi, "_current_page",
                        lambda base: {"url": "https://shop.example/", "title": ""})
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    with mgr._lock:
        mgr._handover["at"] -= mgr.HANDOVER_TTL_S + 1
    assert mgr.take_agent_handover("scope-a") is None
    mgr.agent_run_ended()


def test_the_person_returning_outdates_the_handover(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "_current_page",
                        lambda base: {"url": "https://shop.example/", "title": ""})
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    mgr.agent_run_ended()
    mgr.start("scope-a", "sess-1")      # the person came back themselves
    mgr.stop("user", requester_scope="scope-a")
    mgr.stop_for_agent_run()            # an idle takeover much later
    assert mgr.take_agent_handover("scope-a") is None
    mgr.agent_run_ended()


def test_a_continuing_run_never_scrubs_the_session_it_was_handed(mgr, monkeypatch):
    """The clean-start promise yields to the handover: a run that takes over a
    live session must not log out the very session it is continuing."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    before = len(mgr._test_cookie_calls)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False, continuing=True)
    assert "scrub" not in [op for op, _ in mgr._test_cookie_calls[before:]]
    mgr.agent_run_ended()


def test_give_back_keeps_the_browser_unparked_until_claimed(mgr, monkeypatch):
    """The person continues where the agent stopped, in BOTH directions: the
    run's end-of-task parking stands down while a give-back is pending, and
    the fallback parker fires only if nobody claims the browser."""
    _no_ipc_tasks(monkeypatch)
    parked = []
    monkeypatch.setattr(bi, "park_browser_idle", lambda base: parked.append(base))
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    assert mgr.give_back_pending() is True        # the run's parking must skip
    mgr.agent_run_ended()
    assert mgr.give_back_pending() is False       # consumed with the give-back
    # Unclaimed: nobody took the browser back -> the fallback parks it.
    assert mgr._park_if_unclaimed() is True and len(parked) == 1
    # Claimed: the person's window resumed -> their state stays untouched.
    mgr.start("scope-a", "sess-1")
    assert mgr._park_if_unclaimed() is False and len(parked) == 1
    mgr.stop("user", requester_scope="scope-a")


# ── downloads: the container is a hand-off point, not storage ─────────────

def test_downloads_flow_to_the_holder_and_die_on_a_scope_change(mgr, monkeypatch):
    """The person's finished downloads leave with THEM (janitor tick, lease
    end, takeover), and a scope change purges the folder instead of delivering
    a previous holder's files into the next person's workspace."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    assert mgr._test_dl_policy[-1] is True          # downloads allowed by default
    mgr.stop("user", requester_scope="scope-a")
    assert ("vaf-browser", "scope-a") in mgr._test_dl_sweeps
    before = len(mgr._test_dl_purges)
    mgr.start("scope-b", "sess-2")                  # different scope takes over
    assert len(mgr._test_dl_purges) == before + 1
    mgr.stop("user", requester_scope="scope-b")
    # Same-scope refresh purges nothing - their own files are on their way.
    before = len(mgr._test_dl_purges)
    mgr.start("scope-b", "sess-2")
    assert len(mgr._test_dl_purges) == before
    mgr.stop("user", requester_scope="scope-b")


def test_a_runs_downloads_reach_the_runs_own_scope(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=True)
    assert mgr._test_dl_policy[-1] is True
    mgr.agent_run_ended()
    assert ("vaf-browser", "scope-b") in mgr._test_dl_sweeps


def test_downloads_off_denies_in_the_browser_and_never_sweeps(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setenv("VAF_BROWSER_DOWNLOADS", "off")
    mgr.start("scope-a", "sess-1")
    assert mgr._test_dl_policy[-1] is False         # deny, enforced browser-side
    mgr.stop("user", requester_scope="scope-a")
    assert mgr._test_dl_sweeps == []


def test_workspace_mirrors_in_at_lease_start_and_resets_on_scope_change(mgr, monkeypatch):
    """The reverse lane: the holder's files appear in the browser from the
    first moment, the mirror belongs to the jar owner, and a scope change
    starts it over (after the purge) instead of trusting a stale signature."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    assert ("vaf-browser", "scope-a") in mgr._test_ws_syncs
    assert mgr._ws_sig == ("sig",)
    mgr.stop("user", requester_scope="scope-a")
    mgr.start("scope-b", "sess-2")                  # change of hands
    # The reset happened before the new sync stored its own signature.
    assert ("vaf-browser", "scope-b") in mgr._test_ws_syncs
    mgr.stop("user", requester_scope="scope-b")


class _MirroredContainer:
    """The browser container's Workspace folder and the wipe protocol around it.

    `_wipe_exec` is the real verified wipe's docker seam: the marker is consumed
    (and the folder deleted, as entrypoint.sh does strictly before it removes the
    marker) only after `consume_after` polls; `on_poll` runs at a poll before
    that, which is the window in which another sync can run. `sync` stands in for
    `_sync_workspace_to_container`: it copies the host's files when the
    signature differs from `prev`, and `in_flight` runs between its copy and
    its return, the window in which a wipe can land under a sync."""

    def __init__(self, monkeypatch, consume_after=3, consume=True):
        self.files = set()
        self.host = {"report.pdf"}
        self.host_version = 1
        self.polls = 0
        self.consume_after = consume_after
        self.consume = consume
        self.on_poll = None
        self.in_flight = None
        self.marker = False
        monkeypatch.setattr(bi, "verified_profile_wipe", bi._real_verified_profile_wipe)
        monkeypatch.setattr(bi, "_wipe_exec", self.wipe_exec)
        monkeypatch.setattr(bi, "_sync_workspace_to_container", self.sync)
        monkeypatch.setattr(bi.time, "sleep", only_on_thread(lambda s: None))

    def wipe_exec(self, name, cmd, timeout=20):
        if cmd.startswith("touch"):
            self.marker, self.polls = True, 0
            return 0
        if cmd.startswith("pkill"):
            return 0
        if cmd.startswith("test ! -f"):
            self.polls += 1
            if self.consume and self.marker and self.polls >= self.consume_after:
                self.files.clear()            # rm -rf ... Workspace, then the marker
                self.marker = False
            elif self.on_poll is not None:
                hook, self.on_poll = self.on_poll, None
                hook()
            return 1 if self.marker else 0
        if cmd.startswith("rm -f"):
            # The supervisor got to the marker while it was being defused.
            self.files.clear()
            self.marker = False
            return 0
        return 0

    def sync(self, name, scope, prev):
        sig = ("sig", self.host_version)
        if sig != prev:
            self.files |= self.host
        if self.in_flight is not None:
            hook, self.in_flight = self.in_flight, None
            hook()
        return sig, sorted(self.host)


def test_a_full_scrub_mirrors_the_workspace_again_after_the_wipe_is_confirmed(mgr, monkeypatch):
    """VAF_BROWSER_SCRUB=full wipes the profile on a same-scope clean start, and the
    wipe deletes the mirrored Workspace folder at Chromium's relaunch, seconds after
    it is requested. A sync in that window (the run's own mirror right after the
    handover, a janitor tick) copies the files and stores their signature, and the
    wipe then deletes them: every later sync skipped them. The signature is dropped
    once the wipe is CONFIRMED. MUTATION: drop it before the wipe, as at the request
    (red); drop the reset altogether (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _MirroredContainer(monkeypatch)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)    # takes the jar
    mgr.sync_workspace("scope-a")
    assert box.files == {"report.pdf"}
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False)   # quick: no wipe
    assert box.files == {"report.pdf"}

    monkeypatch.setenv("VAF_BROWSER_SCRUB", "full")
    box.on_poll = lambda: mgr.sync_workspace("scope-a")              # inside the window
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False)
    assert box.polls >= 3 and box.on_poll is None
    assert box.files == set()                                         # the wipe ran
    mgr.sync_workspace("scope-a")
    assert box.files == {"report.pdf"}, "the mirror kept a signature for wiped files"


def test_a_sync_in_flight_across_a_wipe_does_not_store_its_signature(mgr, monkeypatch):
    """A sync copies outside the lock. One that read its signature before a wipe and
    returns after it would store the signature of files the wipe deleted. It stores
    nothing then, and the next sync copies again. MUTATION: store the signature
    without the wipe-generation check (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _MirroredContainer(monkeypatch)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
    mgr.sync_workspace("scope-a")
    monkeypatch.setenv("VAF_BROWSER_SCRUB", "full")
    box.host_version = 2                                              # a new file arrives
    box.in_flight = lambda: mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False)
    mgr.sync_workspace("scope-a")                                     # copy, wipe, return
    assert box.files == set()
    mgr.sync_workspace("scope-a")
    assert box.files == {"report.pdf"}, "an in-flight sync stored a pre-wipe signature"


def test_an_unconfirmed_full_scrub_still_lets_the_mirror_copy_again(mgr, monkeypatch):
    """A clean start stays best-effort: a wipe that is not confirmed in time is logged
    and the run goes on with the quick scrub. The supervisor may still have consumed
    the marker while it was being defused, so the folder may be gone, and the
    signature is dropped anyway. MUTATION: drop the signature only on a confirmed
    wipe (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _MirroredContainer(monkeypatch)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
    mgr.sync_workspace("scope-a")
    clock = [1000.0]

    def tick():
        clock[0] += 5.0
        return clock[0]

    monkeypatch.setattr(bi.time, "time", tick)
    box.consume = False                                               # never confirmed
    monkeypatch.setenv("VAF_BROWSER_SCRUB", "full")
    before = len(mgr._test_cookie_calls)
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=False)
    assert "scrub" in [op for op, _ in mgr._test_cookie_calls[before:]]
    assert box.files == set()
    mgr.sync_workspace("scope-a")
    assert box.files == {"report.pdf"}


class _SharedContainer:
    """The shared browser's two transfer folders, with a slow mirror and a hook.

    `workspace` holds (owner scope, file) pairs, `downloads` the (owner scope,
    file) pairs waiting in the container's Downloads, `delivered` what the sweep
    handed to each scope. The handover's purge empties both folders. A mirror for
    `slow_sync_for` signals `entered` and then waits for `release` before its files
    land, which is a tar stream still running; `sweep_hook` runs once at the start
    of a sweep. A sweep for `slow_sweep_for` lists the folder, then waits, then
    copies out and deletes whatever now sits under the listed NAMES, as the real
    sweep's `find` and its later `docker cp` and `rm` do. `jar` is the browser's
    cookie jar; a `get` while `slow_get` is set reads it only after `release`."""

    def __init__(self, monkeypatch):
        self.workspace = set()
        self.downloads = []
        self.delivered = {}
        self.slow_sync_for = None
        self.slow_sweep_for = None
        self.slow_get = False
        self.jar = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.sweep_hook = None
        monkeypatch.setattr(bi, "_purge_container_downloads", self.purge)
        monkeypatch.setattr(bi, "_sync_workspace_to_container", self.sync)
        monkeypatch.setattr(bi, "_sweep_container_downloads", self.sweep)
        monkeypatch.setattr(bi, "_cookie_op", self.cookie_op)

    def cookie_op(self, base, op, cookies=None):
        if op == "get":
            if self.slow_get:
                self.slow_get = False
                self.entered.set()
                self.release.wait(10)
            return [dict(c) for c in self.jar]
        if op == "set":
            self.jar = [dict(c) for c in (cookies or [])]
        elif op in ("clear_cookies", "scrub"):
            self.jar = []
        return None

    def purge(self, name):
        self.workspace.clear()
        self.downloads.clear()

    def sync(self, name, scope, prev):
        if scope == self.slow_sync_for:
            self.slow_sync_for = None
            self.entered.set()
            self.release.wait(10)
        self.workspace.add((scope, f"{scope}.pdf"))
        return ("sig", scope), [f"/home/browser/Workspace/{scope}.pdf"]

    def sweep(self, name, scope):
        if self.sweep_hook is not None:
            hook, self.sweep_hook = self.sweep_hook, None
            hook()
        listed = [n for _o, n in self.downloads]
        if scope == self.slow_sweep_for:
            self.slow_sweep_for = None
            self.entered.set()
            self.release.wait(10)
        got = [d for d in self.downloads if d[1] in listed]
        self.downloads = [d for d in self.downloads if d[1] not in listed]
        self.delivered.setdefault(scope, []).extend(got)
        return [n for _o, n in got]

    def foreign_files_for(self, holder):
        return {(s, f) for s, f in self.workspace if s != holder}


class _JanitorDone(Exception):
    pass


def _one_janitor_tick(mgr, monkeypatch):
    """Run the real janitor loop for exactly one tick in its own thread: its first
    sleep returns at once, the next one ends the loop. Other threads sleep as usual."""
    state = {"calls": 0}

    def sleep(s):
        state["calls"] += 1
        if state["calls"] > 1:
            raise _JanitorDone()

    def run():
        try:
            mgr._janitor_loop()
        except _JanitorDone:
            pass

    t = threading.Thread(target=run, daemon=True)
    monkeypatch.setattr(bi.time, "sleep", only_on_thread(sleep, thread=t))
    t.start()
    return t


def _start_b_once_a_lets_go(mgr, first):
    if first["status"] != "active":
        first = mgr.start("scope-b", "sess-b")
    assert first["status"] == "active", first
    assert mgr._lease.user_scope_id == "scope-b"


def _in_thread(fn):
    """Run fn in a thread; answers (thread, result dict) - result["value"] once done."""
    result = {}
    t = threading.Thread(target=lambda: result.__setitem__("value", fn()))
    t.start()
    return t, result


def _claim_as_another_process(scope, kind=None):
    """A claim on the shared browser's holder record, as a second VAF process
    makes it (the record tells processes apart by pid and start time). A lease
    unless `kind` says otherwise."""
    import os
    from vaf.core import browser_jar
    other = os.getppid()
    real = browser_jar._own_identity
    browser_jar._own_identity = lambda: (other, float(browser_jar._process_started(other) or 0.0))
    try:
        return browser_jar.record_for("vaf-browser").claim(kind or browser_jar.KIND_LEASE, scope)
    finally:
        browser_jar._own_identity = real


def test_a_janitor_mirror_in_flight_never_lands_in_the_next_holders_browser(mgr, monkeypatch):
    """The janitor read A's lease, and its mirror of A's files is still streaming
    into the shared browser when A closes and B opens. B's handover purges and
    wipes; A's files must not land after that, inside B's file picker. A's release
    waits for the transfer before it gives up its holder entry, so B is busy until
    then and its purge comes after the last of A's files. MUTATION: release the
    entry without waiting (red); run the janitor's mirror unguarded (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    mgr._lease.stream_connections = 1            # a window is watching
    box.workspace.clear()
    box.slow_sync_for = "scope-a"
    janitor = _one_janitor_tick(mgr, monkeypatch)
    assert box.entered.wait(5)
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    closer.join(0.5)
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b"))
    opener.join(0.5)
    box.release.set()
    for t in (closer, janitor, opener):
        t.join(5)
    _start_b_once_a_lets_go(mgr, b_start["value"])
    assert box.foreign_files_for("scope-b") == set(), box.workspace
    # B's lease claimed the entry A was still releasing (one lease entry per
    # process); A's late release must not have taken it from B.
    token, _other = _claim_as_another_process("scope-c")
    assert token is None, "B holds the browser without an entry in the holder record"


def test_a_holder_that_let_go_moves_no_more_files(mgr, monkeypatch):
    """Files move only for the scope that holds the browser now: after a lease's
    stop and after a run's end, a transfer for that scope does not even start.
    MUTATION: keep the scope after the stop (red); after the run's end (red)."""
    _no_ipc_tasks(monkeypatch)
    _SharedContainer(monkeypatch)
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    assert mgr._held_transfer("scope-a", lambda: "ran", "refused") == "ran"
    assert mgr._held_transfer("scope-b", lambda: "ran", "refused") == "refused"
    mgr.stop("user", requester_scope="scope-a")
    assert mgr._held_transfer("scope-a", lambda: "ran", "refused") == "refused"
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
    assert mgr._held_transfer("scope-a", lambda: "ran", "refused") == "ran"
    mgr.agent_run_ended()
    assert mgr._held_transfer("scope-a", lambda: "ran", "refused") == "refused"


def test_another_process_cannot_take_the_browser_while_a_transfer_runs(mgr, monkeypatch):
    """The holder record keeps a holder of ANOTHER process out, and only while the
    entry stands. A's release must not give it up while the janitor is still
    moving A's files, or a second VAF process (a coder child's page check, a
    spawned run, the terminal app) purges and wipes under the transfer. MUTATION:
    release the entry without waiting for the transfer (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    mgr._lease.stream_connections = 1
    box.slow_sync_for = "scope-a"
    janitor = _one_janitor_tick(mgr, monkeypatch)
    assert box.entered.wait(5)
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    closer.join(0.5)
    token, other = _claim_as_another_process("scope-b")
    assert token is None and other["kind"] == "lease", "another process got the browser mid-transfer"
    box.release.set()
    closer.join(5)
    janitor.join(5)
    token, other = _claim_as_another_process("scope-b")
    assert token is not None, other
    from vaf.core import browser_jar
    browser_jar.record_for("vaf-browser").release(token)


def test_the_janitor_never_drains_the_next_holders_downloads_to_the_last_one(mgr, monkeypatch):
    """The mirror image: the janitor read A's lease, and by the time its sweep lists
    the Downloads folder, A has closed and B has opened and downloaded a file. That
    file is B's and must never be delivered into A's workspace. The sweep runs only
    while A holds the browser, and A's release waits for it. MUTATION: run the
    janitor's sweep unguarded (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    mgr._lease.stream_connections = 1
    switched = {}

    def a_leaves_b_downloads():
        def switch():
            mgr.stop("user", requester_scope="scope-a")
            switched["b"] = mgr.start("scope-b", "sess-b")
            if switched["b"]["status"] == "active":
                box.downloads.append(("scope-b", "b-statement.pdf"))
        t = threading.Thread(target=switch)
        switched["thread"] = t
        t.start()
        t.join(0.5)

    box.sweep_hook = a_leaves_b_downloads
    janitor = _one_janitor_tick(mgr, monkeypatch)
    janitor.join(5)
    switched["thread"].join(5)
    _start_b_once_a_lets_go(mgr, switched["b"])
    assert ("scope-b", "b-statement.pdf") not in box.delivered.get("scope-a", []), box.delivered


def test_a_stopped_runs_mirror_never_lands_in_the_next_holders_browser(mgr, monkeypatch):
    """The run lane: the run mirrors its owner's files from an executor thread, which
    a Stop does not wait for. The run's end must not give up its holder entry while
    that mirror is still streaming, or the next holder's handover purges and wipes
    under it. MUTATION: run `sync_workspace_for_run` unguarded (red)."""
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "_manager", mgr)
    box = _SharedContainer(monkeypatch)
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
    box.workspace.clear()
    box.slow_sync_for = "scope-a"
    mirror = threading.Thread(target=lambda: bi.sync_workspace_for_run(user_scope_id="scope-a"))
    mirror.start()
    assert box.entered.wait(5)
    ender = threading.Thread(target=mgr.agent_run_ended)
    ender.start()
    ender.join(0.5)
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b"))
    opener.join(0.5)
    box.release.set()
    for t in (ender, mirror, opener):
        t.join(5)
    _start_b_once_a_lets_go(mgr, b_start["value"])
    assert box.foreign_files_for("scope-b") == set(), box.workspace


def test_a_transfer_that_outlives_the_wait_keeps_the_browser_held(mgr, monkeypatch):
    """The release waits a bounded time. A transfer still running after that keeps
    the holder entry: the release returns, the browser stays busy for everyone
    else, and the last transfer gives the entry up when it ends. MUTATION: release
    the entry when the wait runs out (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    monkeypatch.setattr(mgr, "TRANSFER_DRAIN_S", 0.2)
    monkeypatch.setattr(mgr, "HANDOVER_WAIT_S", 0.2)
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    mgr._lease.stream_connections = 1
    box.workspace.clear()
    box.slow_sync_for = "scope-a"
    janitor = _one_janitor_tick(mgr, monkeypatch)
    assert box.entered.wait(5)
    mgr.stop("user", requester_scope="scope-a")  # returns after the bounded wait
    token, _other = _claim_as_another_process("scope-b")
    assert token is None, "the entry was given up while the transfer still ran"
    # In this process the handover waits, and answers busy when the wait runs out:
    # nothing was wiped or refused for safety, so no security event either.
    events = []
    import vaf.core.security_events as sev
    monkeypatch.setattr(sev, "log_security_event", lambda kind, **kw: events.append(kind))
    refused = mgr.start("scope-b", "sess-b")
    assert (refused["status"], refused["reason"]) == ("busy", "transfer_running"), refused
    assert events == []
    # That refused start claimed the entry A's release is holding back (one lease
    # entry per process) and must not give it up on its way out.
    token, _other = _claim_as_another_process("scope-b")
    assert token is None, "a refused start released the entry a running transfer holds"
    box.release.set()
    janitor.join(5)
    token, other = _claim_as_another_process("scope-b")
    assert token is not None, other                # released by the transfer's end
    from vaf.core import browser_jar
    browser_jar.record_for("vaf-browser").release(token)
    assert mgr.start("scope-b", "sess-b")["status"] == "active"
    assert box.foreign_files_for("scope-b") == set(), box.workspace


@pytest.mark.parametrize("holder", ["lease", "run"])
def test_a_holders_own_sweep_never_takes_the_next_holders_same_named_download(mgr, monkeypatch,
                                                                               holder):
    """A lease's stop and a run's end drain A's downloads on the way out: the sweep
    lists the folder, then copies each listed name out and deletes it. If B gets the
    browser in between (a start in this process needs no entry of its own) and
    downloads a file of the same name, A's sweep would deliver B's file to A and
    delete B's copy. That tail counts as a transfer, so B's handover waits for it.
    MUTATION: do not count the stop's tail (red: lease); the run end's (red: run)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    if holder == "lease":
        assert mgr.start("scope-a", "sess-a", save=False)["status"] == "active"
        let_go = lambda: mgr.stop("user", requester_scope="scope-a")   # noqa: E731
    else:
        mgr.stop_for_agent_run()
        mgr.hand_jar_to_run(user_scope_id="scope-a", persistent=True)
        let_go = mgr.agent_run_ended
    box.downloads.append(("scope-a", "invoice.pdf"))
    box.slow_sweep_for = "scope-a"
    closer = threading.Thread(target=let_go)
    closer.start()
    assert box.entered.wait(5)
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b", save=False))
    opener.join(0.5)
    if not opener.is_alive() and b_start["value"]["status"] == "active":
        box.downloads.append(("scope-b", "invoice.pdf"))   # B downloads its own
    box.release.set()
    for t in (closer, opener):
        t.join(10)
    _start_b_once_a_lets_go(mgr, b_start["value"])
    if ("scope-b", "invoice.pdf") not in box.downloads:
        box.downloads.append(("scope-b", "invoice.pdf"))
    assert all(owner == "scope-a" for owner, _n in box.delivered.get("scope-a", [])), box.delivered
    assert ("scope-b", "invoice.pdf") in box.downloads


def test_a_stops_cookie_export_never_saves_the_next_holders_cookies(mgr, monkeypatch):
    """A's stop exports A's cookies to A's storage file. If B's handover clears the
    jar and restores B's cookies before that export reads the jar, A's file stores
    B's logins. A's stop tail counts as a transfer, so B's handover waits for it -
    before the handover mutex, so B's own start gets the browser once A is done
    instead of a busy answer. MUTATION: do not count the stop's tail (red); do not
    wait before the mutex (red: B is answered busy)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    secret = {"name": "session", "value": "B-SECRET", "domain": "bank.example", "path": "/",
              "expires": 2000000000.0, "httpOnly": True, "secure": True, "sameSite": "Lax"}
    bi._export_storage_cookies(bi.browser_storage_state_path("scope-b", "default"), [secret])
    assert mgr.start("scope-a", "sess-a")["status"] == "active"
    box.jar = [dict(secret, value="A-OWN", domain="shop.example")]
    box.slow_get = True
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    assert box.entered.wait(5)
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b"))
    opener.join(0.5)
    box.release.set()
    for t in (closer, opener):
        t.join(10)
    assert b_start["value"]["status"] == "active", b_start["value"]
    _start_b_once_a_lets_go(mgr, b_start["value"])
    saved = bi._load_storage_cookies(bi.browser_storage_state_path("scope-a", "default"))
    assert [c["value"] for c in saved] == ["A-OWN"], saved


def test_a_release_and_a_claim_of_the_same_entry_never_cross(mgr, monkeypatch):
    """A lease claim of this process answers with the existing entry's token. A's
    release checks that no lease of this process has claimed it again and then
    gives it up; a claim landing between that check and the release took the token
    and lost its entry with A's release, leaving B's lease open to another process.
    The check and the release are one step with the claim. MUTATION: drop the claim
    mutex around the check and the release (red)."""
    _no_ipc_tasks(monkeypatch)
    _SharedContainer(monkeypatch)
    assert mgr.start("scope-a", "sess-a", save=False)["status"] == "active"
    real_release = mgr._release_shared
    in_release, go_on = threading.Event(), threading.Event()

    def paused_release(token):
        if not in_release.is_set():
            in_release.set()
            go_on.wait(5)
        return real_release(token)

    monkeypatch.setattr(mgr, "_release_shared", paused_release)
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    assert in_release.wait(5)
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b", save=False))
    opener.join(0.5)
    go_on.set()
    for t in (closer, opener):
        t.join(10)
    _start_b_once_a_lets_go(mgr, b_start["value"])
    token, _other = _claim_as_another_process("scope-c")
    assert token is None, "B holds the browser without an entry in the holder record"


def test_a_claim_and_its_install_are_one_step_against_a_release(mgr, monkeypatch):
    """The other half: B's claim answers with A's entry (still in the record), and
    A's release must not look at `_lease_token` between that answer and B's
    install of it, or it sees no lease holding the entry and gives it up under B.
    The claim and the install are one step under the claim mutex. MUTATION: install
    the token after the claim step (red)."""
    _no_ipc_tasks(monkeypatch)
    _SharedContainer(monkeypatch)
    from vaf.core import browser_jar
    assert mgr.start("scope-a", "sess-a", save=False)["status"] == "active"
    a_at_release, a_go = threading.Event(), threading.Event()
    b_claimed, b_go = threading.Event(), threading.Event()
    real_release = mgr._release_unless_reclaimed
    real_claim = browser_jar.JarRecord.claim

    def a_release(token, **kw):
        a_at_release.set()
        a_go.wait(5)
        return real_release(token, **kw)

    def b_claim(self, kind, scope):
        out = real_claim(self, kind, scope)
        if scope == "scope-b":
            b_claimed.set()
            b_go.wait(5)
        return out

    monkeypatch.setattr(mgr, "_release_unless_reclaimed", a_release)
    monkeypatch.setattr(browser_jar.JarRecord, "claim", b_claim)
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    assert a_at_release.wait(5)                     # A's tail is done, its release next
    opener, b_start = _in_thread(lambda: mgr.start("scope-b", "sess-b", save=False))
    assert b_claimed.wait(5)                        # B holds A's entry, not yet installed
    a_go.set()                                      # A's release looks now
    closer.join(0.5)
    b_go.set()
    for t in (closer, opener):
        t.join(10)
    _start_b_once_a_lets_go(mgr, b_start["value"])
    token, _other = _claim_as_another_process("scope-c")
    assert token is None, "B holds the browser without an entry in the holder record"


def test_workspace_sync_off_mirrors_nothing(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setenv("VAF_BROWSER_WORKSPACE_SYNC", "off")
    mgr.start("scope-a", "sess-1")
    assert mgr._test_ws_syncs == []
    mgr.stop("user", requester_scope="scope-a")


def test_workspace_mirror_walk_caps_and_signature(monkeypatch, tmp_path):
    """The module half: hidden files stay out, oversized files stay out, the
    total cap stops the walk, an unchanged tree costs no copy, and the paths
    list (the agent's upload whitelist) is answered either way. Without the
    mgr fixture - it stubs this very function."""
    monkeypatch.setenv("HOME", str(tmp_path))
    import types as _types
    import vaf.core.browser_pool as bp
    import vaf.core.session as session_mod

    root = tmp_path / "P" / "ab12cd34"
    (root / "sub").mkdir(parents=True)
    (root / "report.pdf").write_bytes(b"x" * 100)
    (root / "sub" / "notes.txt").write_bytes(b"y" * 50)
    (root / ".hidden").write_bytes(b"z")
    big = root / "huge.bin"
    big.write_bytes(b"0")
    import os as _os
    _os.truncate(big, bi._WS_SYNC_FILE_MAX + 1)

    calls = []

    def fake_docker(args, timeout=60):
        calls.append(list(args))
        return _types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("vaf.core.containers.docker", fake_docker)
    # The copy lane is a tar extracted INSIDE the container as the browser
    # user (docker cp + root chown died with cap_drop ALL); the seam records.
    tars = []
    monkeypatch.setattr(bi, "_tar_stream_to_container",
                        lambda name, tar_path: (tars.append((name, tar_path)) or 0))
    monkeypatch.setattr(session_mod, "get_user_projects_root", lambda scope: root)

    sig, paths = bi._sync_workspace_to_container("vaf-browser", "scope-a", None)
    assert sorted(paths) == ["/home/browser/Workspace/report.pdf",
                             "/home/browser/Workspace/sub/notes.txt"]
    assert len(tars) == 1
    # Unchanged tree: the signature short-circuits, no second copy.
    tars.clear()
    sig2, paths2 = bi._sync_workspace_to_container("vaf-browser", "scope-a", sig)
    assert sig2 == sig and sorted(paths2) == sorted(paths)
    assert tars == []
    # A new file changes the signature and triggers a copy again.
    (root / "new.md").write_bytes(b"n" * 10)
    sig3, paths3 = bi._sync_workspace_to_container("vaf-browser", "scope-a", sig)
    assert sig3 != sig and "/home/browser/Workspace/new.md" in paths3
    assert len(tars) == 1


def test_mirror_relatives_are_posix_even_on_a_windows_host(monkeypatch, tmp_path):
    """The pinned str(PurePath) serialization class, at this lane's seam:
    os.path.relpath answers with backslashes on a Windows host, and these
    relatives become CONTAINER paths (the upload whitelist) - a Linux run can
    never reproduce it because os.sep is already the slash, so the Windows
    shape is injected through the seam (the Windows CI leg caught the live
    instance; this makes the class fail here instead)."""
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "notes.txt").write_bytes(b"x")
    real_relpath = bi.os.path.relpath
    monkeypatch.setattr(bi.os.path, "relpath",
                        lambda full, base: real_relpath(full, base).replace("/", "\\"))
    monkeypatch.setattr(bi.os, "sep", "\\", raising=False)
    files = bi._eligible_workspace_files(root)
    rels = [rel for rel, *_ in files]
    assert rels == ["sub/notes.txt"], rels


def test_the_run_hands_browser_use_the_upload_whitelist():
    """Static wiring: the run mirrors the owner's files and hands their
    container paths to browser-use as available_file_paths - upload_file
    refuses everything else, so a missing wire means no uploads at all."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "tools"
           / "browser_agent.py").read_text(encoding="utf-8")
    body = src.split("async def _run_browser", 1)[1]
    assert "sync_workspace_for_run(" in body
    assert body.index("sync_workspace_for_run(") < body.index("agent = Agent(")
    assert "available_file_paths=_ws_files or None" in body


def test_sweep_delivers_through_the_threat_funnel(monkeypatch, tmp_path):
    """The module half, with the docker seam faked: a finished file is copied
    out, asked past inspect_upload_file, and lands sanitized in the owner's
    VAF_Projects Downloads; a blocked file goes nowhere - and in BOTH cases
    the container copy is deleted. Deliberately WITHOUT the mgr fixture: it
    stubs this very function for the manager-level tests. The real function is
    `_real_sweep_container_downloads`: the suite stubs the name itself (conftest
    `_no_command_in_a_real_container`)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    import types as _types
    import vaf.core.browser_pool as bp
    import vaf.core.session as session_mod
    import vaf.core.threat_db as threat_mod

    calls = []
    payload = b"%PDF-1.4 test"

    def fake_docker(args, timeout=60):
        calls.append(list(args))
        if args[0] == "exec" and "find" in args[-1]:
            return _types.SimpleNamespace(returncode=0, stdout=(
                f"{len(payload)}\t/home/browser/Downloads/böse datei?.pdf\n"
                "999\t/home/browser/Downloads/loading.crdownload-not-really\n"), stderr="")
        if args[0] == "cp":
            with open(args[-1], "wb") as f:
                f.write(payload)
            return _types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return _types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("vaf.core.containers.docker", fake_docker)
    monkeypatch.setattr(session_mod, "get_user_projects_root",
                        lambda scope: tmp_path / "VAF_Projects" / "ab12cd34")
    blocked = {"value": False}
    monkeypatch.setattr(threat_mod, "inspect_upload_file",
                        lambda p, **kw: _types.SimpleNamespace(blocked=blocked["value"]))

    delivered = bi._real_sweep_container_downloads("vaf-browser", "scope-a")
    target = tmp_path / "VAF_Projects" / "ab12cd34" / "Downloads"
    assert delivered and (target / delivered[0]).exists()
    assert "?" not in delivered[0]                  # sanitized name
    find_arg = next(c[-1] for c in calls if c[0] == "exec" and "find" in c[-1])
    assert "*.crdownload" in find_arg               # in-progress files excluded
    assert any(c[:3] == ["exec", "vaf-browser", "rm"] for c in calls)

    # Second file of the same name gets a collision suffix, not an overwrite.
    delivered2 = bi._real_sweep_container_downloads("vaf-browser", "scope-a")
    assert delivered2 and delivered2[0] != delivered[0]

    # Blocked verdict: nothing lands, the container copy still dies.
    calls.clear()
    blocked["value"] = True
    existing = sorted(target.iterdir())
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == []
    assert sorted(target.iterdir()) == existing
    assert any(c[:3] == ["exec", "vaf-browser", "rm"] for c in calls)


def _sweep_lab(monkeypatch, tmp_path, name="report.pdf", payload=b"%PDF-1.4 sweep",
               names=None, on_cp=None):
    """The docker seam faked with finished downloads (``names``, or the one ``name``), each
    holding ``payload``; ``on_cp(i)`` runs inside the i-th container copy, the slow step a
    holder can watch. Returns the account root, a folder outside it and the docker calls."""
    import vaf.core.session as session_mod
    import vaf.core.threat_db as threat_mod

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))      # what Windows reads as the home
    calls = []
    names = names or [name]
    copies = []

    def fake_docker(args, timeout=60):
        calls.append(list(args))
        if args[0] == "exec" and "find" in args[-1]:
            return SimpleNamespace(returncode=0, stdout="".join(
                f"{len(payload)}\t/home/browser/Downloads/{n}\n" for n in names), stderr="")
        if args[0] == "cp":
            copies.append(args[-1])
            if on_cp:
                on_cp(len(copies) - 1)
            with open(args[-1], "wb") as f:
                f.write(payload)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    root = tmp_path / "Documents" / "VAF_Projects" / "ab12cd34"
    root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr("vaf.core.containers.docker", fake_docker)
    monkeypatch.setattr(session_mod, "get_user_projects_root", lambda scope: root)
    monkeypatch.setattr(threat_mod, "inspect_upload_file",
                        lambda p, **kw: SimpleNamespace(blocked=False))
    return root, outside, calls


def _symlink_or_skip(link, target):
    import os
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")


def test_sweep_refuses_a_linked_downloads_folder(monkeypatch, tmp_path):
    """The holder can write their own root, so Downloads can be a link to any folder, another
    account's included. Nothing is delivered and the container copy stays for the next
    sweep. MUTATION: back to ``target_dir = root / "Downloads"`` with its mkdir - red (the
    download lands in the outside folder)."""
    root, outside, calls = _sweep_lab(monkeypatch, tmp_path)
    _symlink_or_skip(root / "Downloads", outside)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == []
    assert list(outside.iterdir()) == []
    assert not any(c[:3] == ["exec", "vaf-browser", "rm"] for c in calls)


def test_sweep_never_writes_through_a_link_at_the_name(monkeypatch, tmp_path):
    """A dangling link at the download's name. Across filesystems shutil.move fell back to
    copy2, which followed it, and the chmod after it went through it too (the rename is made
    to fail here to take that branch). MUTATION: back to ``while dest.exists()`` and
    ``shutil.move`` - red (the link's target is written). MUTATION: ``dest.exists()`` alone
    - red (the link's name is chosen and the download is not delivered)."""
    import errno
    import os
    root, outside, _calls = _sweep_lab(monkeypatch, tmp_path)
    downloads = root / "Downloads"
    downloads.mkdir()
    _symlink_or_skip(downloads / "report.pdf", outside / "planted.pdf")
    real_rename = os.rename

    def cross_device(src, dst, *a, **k):
        if str(dst).startswith(str(downloads)):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst, *a, **k)

    monkeypatch.setattr(os, "rename", cross_device)
    delivered = bi._real_sweep_container_downloads("vaf-browser", "scope-a")
    assert delivered == ["report-1.pdf"]
    assert (downloads / "report-1.pdf").read_bytes() == b"%PDF-1.4 sweep"
    assert not (outside / "planted.pdf").exists()
    assert (downloads / "report.pdf").is_symlink()


def test_sweep_delivers_into_an_ordinary_folder_owner_only(monkeypatch, tmp_path):
    """The ordinary case: delivered, the staged copy gone, the file readable by its owner
    only. MUTATION: drop the fchmod - red on POSIX."""
    import os
    import stat
    root, _outside, calls = _sweep_lab(monkeypatch, tmp_path)
    staged = []
    import tempfile
    real_mkstemp = tempfile.mkstemp

    def recording_mkstemp(*a, **k):
        fd, path = real_mkstemp(*a, **k)
        staged.append(path)
        return fd, path

    monkeypatch.setattr(tempfile, "mkstemp", recording_mkstemp)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == ["report.pdf"]
    dest = root / "Downloads" / "report.pdf"
    assert dest.read_bytes() == b"%PDF-1.4 sweep"
    assert staged and not any(os.path.exists(p) for p in staged)
    assert any(c[:3] == ["exec", "vaf-browser", "rm"] for c in calls)
    if os.name != "nt":
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600


def _removed(calls, name):
    return any(c[:3] == ["exec", "vaf-browser", "rm"] and c[-1].endswith("/" + name)
               for c in calls)


def test_sweep_refuses_a_folder_swapped_between_two_downloads(monkeypatch, tmp_path):
    """Measured before this was fixed: the folder was checked once, at the first delivered
    file, and the holder swapped it for a link while the next container copy ran, so the
    second file landed in another account's chat folder. MUTATION: the sweep as it was
    (one folder answer for all files, no expect_folder) - red."""
    bob = tmp_path / "Documents" / "VAF_Projects" / "cd34ef56" / "web_chat"

    def swap(i):
        if i == 1:
            downloads = tmp_path / "Documents" / "VAF_Projects" / "ab12cd34" / "Downloads"
            downloads.rename(downloads.with_name("Downloads.old"))
            _symlink_or_skip(downloads, bob)

    root, _outside, calls = _sweep_lab(monkeypatch, tmp_path, names=["big.pdf", "notes.md"],
                                       on_cp=swap)
    bob.mkdir(parents=True)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == ["big.pdf"]
    assert list(bob.iterdir()) == []
    assert (root / "Downloads.old" / "big.pdf").exists()
    assert _removed(calls, "big.pdf") and not _removed(calls, "notes.md")


def test_sweep_refuses_a_folder_swapped_after_its_answer(monkeypatch, tmp_path):
    """The swap lands right after the per-file folder answer, before the open: only the
    open's expect_folder refuses it. MUTATION: no expect_folder in the sweep - red (the file
    is created in the other folder)."""
    import vaf.core.session as session_mod
    root, outside, calls = _sweep_lab(monkeypatch, tmp_path)
    real_answer = session_mod.get_user_downloads_dir

    def answer_then_swap(scope):
        folder = real_answer(scope)
        folder.rename(folder.with_name("Downloads.old"))
        _symlink_or_skip(folder, outside)
        return folder

    monkeypatch.setattr(session_mod, "get_user_downloads_dir", answer_then_swap)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == []
    assert list(outside.iterdir()) == []
    assert not _removed(calls, "report.pdf")


def test_sweep_asks_for_the_folder_before_every_file(monkeypatch, tmp_path):
    """An answer from the first file is old after the next container copy: a Downloads
    folder removed meanwhile is made again and the second file lands, instead of failing
    the rest of the sweep. MUTATION: one folder answer for all files - red."""
    import shutil as _shutil

    def remove(i):
        if i == 1:
            _shutil.rmtree(tmp_path / "Documents" / "VAF_Projects" / "ab12cd34" / "Downloads")

    root, _outside, _calls = _sweep_lab(monkeypatch, tmp_path, names=["a.pdf", "b.pdf"],
                                        on_cp=remove)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == ["a.pdf", "b.pdf"]
    assert (root / "Downloads" / "b.pdf").exists()


def test_sweep_makes_the_file_owner_only_before_the_first_byte(monkeypatch, tmp_path):
    """MUTATION: the fchmod after the copy - red (the bytes are written at 0o666 & ~umask)."""
    import os
    import shutil as _shutil
    import stat
    if os.name == "nt" or not hasattr(os, "fchmod"):
        # Owner-only mode bits are POSIX. Windows has os.fchmod from Python 3.13, and there it
        # sets only the read-only flag, so the mode reads 0o666 whatever was asked for.
        pytest.skip("owner-only mode bits are POSIX")
    _sweep_lab(monkeypatch, tmp_path)
    modes = []
    real_copy = _shutil.copyfileobj

    def spying_copy(src, dst, *a, **k):
        modes.append(stat.S_IMODE(os.fstat(dst.fileno()).st_mode))
        return real_copy(src, dst, *a, **k)

    monkeypatch.setattr(_shutil, "copyfileobj", spying_copy)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == ["report.pdf"]
    assert modes == [0o600]


def test_a_failed_copy_leaves_no_partial_file_and_the_sweep_goes_on(monkeypatch, tmp_path):
    """A full disk in the middle of one file: that file is removed again (in the folder it
    was opened in), its container copy stays for the next sweep, and the next file is still
    delivered. MUTATION: drop the discard_written call - red (a partial a.pdf stays).
    MUTATION: re-raise instead of going on - red (b.pdf is not delivered)."""
    import errno
    import shutil as _shutil
    root, _outside, calls = _sweep_lab(monkeypatch, tmp_path, names=["a.pdf", "b.pdf"])
    real_copy = _shutil.copyfileobj
    seen = []

    def full_disk_once(src, dst, *a, **k):
        seen.append(dst)
        if len(seen) == 1:
            dst.write(b"half")
            dst.flush()
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_copy(src, dst, *a, **k)

    monkeypatch.setattr(_shutil, "copyfileobj", full_disk_once)
    assert bi._real_sweep_container_downloads("vaf-browser", "scope-a") == ["b.pdf"]
    assert sorted(p.name for p in (root / "Downloads").iterdir()) == ["b.pdf"]
    assert not _removed(calls, "a.pdf") and _removed(calls, "b.pdf")


def test_the_run_wires_the_handover_into_its_task_and_its_jar_decision():
    """The manager half above is useless unless the tool consumes it: the run
    must take the handover, let it veto the clean-start scrub (continuing=),
    and hand the enriched task to the AGENT while the live view keeps showing
    the person's own words. Static, because the wiring lives deep inside the
    async run path; each assert names the revert it catches."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "tools"
           / "browser_agent.py").read_text(encoding="utf-8")
    assert "take_agent_handover(" in src
    assert "continuing=_handover is not None" in src
    body = src.split("async def _run_browser", 1)[1]
    # consume BEFORE the jar decision, or continuing can never be true
    assert body.index("take_agent_handover(") < body.index("hand_jar_to_run(")
    assert "[Session handover]" in body
    assert "task=_agent_task" in body, (
        "the enriched task must reach the Agent; the plain task stays for the live view"
    )
    # The return direction: end-of-run parking must ask give_back_pending and
    # stand down, or the person resumes into a blanked browser.
    assert "give_back_pending(" in body
    assert body.index("give_back_pending(") < body.index("self._park_browser_idle")
    assert "if not _skip_park:" in body


def test_fresh_lease_clears_a_pending_give_back(mgr, monkeypatch):
    """Spawn lane: the holder survives the marker return (notify=False), but a
    lease the person starts by hand supersedes it - the browser has an owner
    again, and the eventual run end must not re-offer it."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop_for_agent_run()
    mgr.agent_run_ended(notify=False)      # marker returned, child still starting
    mgr.start("scope-a", "sess-1")         # person re-opens by hand mid-run
    mgr.stop("user", requester_scope="scope-a")
    mgr.agent_run_ended()
    assert not any(p.get("resumable") for p, _ in mgr._test_emitted)


def test_run_hook_evicts_lease_and_clears_flag_on_spawn(monkeypatch, tmp_path):
    """The spawn lane returns its marker immediately; the in-process flag must
    not outlive run() there, or the interactive browser stays blocked forever
    (the IPC scan of the spawned task is the truth from that point on). Pins
    the hook ORDER in BrowserAgentTool.run(): evict before the spawn branch,
    clear-without-notify on the marker return."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VAF_SPAWN_BROWSER_SUBAGENT", "1")
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", lambda base: "ws://stub")
    monkeypatch.setattr(bi, "park_browser_idle", lambda base: None)
    monkeypatch.setattr(bi, "_cookie_op", lambda *a, **k: None)
    # The eviction reads the person's page over the DevTools port; no test dials it.
    monkeypatch.setattr(bi, "_current_page", lambda base: None)
    _no_ipc_tasks(monkeypatch)
    # A fresh singleton for this test; run() reaches it via get_interactive_manager.
    mgr = bi.InteractiveBrowserManager()
    mgr._ensure_janitor = lambda: None
    mgr._emit = lambda payload, session_id: None
    monkeypatch.setattr(bi, "_manager", mgr)

    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]

    class _Spawned:
        marker = "[SUBAGENT_ASYNC:stub]"

    import vaf.core.subagent_spawn as spawn_mod
    monkeypatch.setattr(spawn_mod, "spawn_subagent", lambda *a, **k: _Spawned())

    from vaf.tools.browser_agent import BrowserAgentTool
    result = BrowserAgentTool().run(task="look something up")
    assert result == _Spawned.marker
    # The person's lease is gone (the agent won)...
    assert mgr.validate_ticket(ticket) is None
    # ...and the in-process flag did not outlive run(): with no IPC task either,
    # the browser is startable again.
    assert mgr.start("scope-a", "sess-1")["status"] == "active"
    mgr.stop("user", requester_scope="scope-a")


def test_snapshot_context_only_for_the_leaseholding_session(mgr, monkeypatch):
    """The browser context may only ride along for the chat that drives the
    browser; every other session gets None BEFORE any network is touched."""
    _no_ipc_tasks(monkeypatch)
    calls = []
    monkeypatch.setattr(bi, "resolve_cdp_ws_url",
                        lambda base: calls.append(base) or (_ for _ in ()).throw(RuntimeError("net")))
    assert mgr.snapshot_context("sess-1") is None          # no lease at all
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", lambda base: "ws://stub")
    mgr.start("scope-a", "sess-1")
    monkeypatch.setattr(bi, "resolve_cdp_ws_url",
                        lambda base: calls.append(base) or (_ for _ in ()).throw(RuntimeError("net")))
    assert mgr.snapshot_context("sess-OTHER") is None      # foreign session
    assert calls == [], "the lease gate must refuse before any CDP resolution"
    # The leaseholder reaches the network lane; a dead network answers None, not a raise.
    assert mgr.snapshot_context("sess-1") is None
    assert calls, "the leaseholder is allowed through to the CDP resolution"
    mgr.stop("user", requester_scope="scope-a")


def test_storage_path_is_scope_segmented(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    p1 = bi.browser_storage_state_path("scope/../evil", "sess/../../name")
    assert ".." not in p1
    assert "browser_sessions" in p1
    p2 = bi.browser_storage_state_path("other", "default")
    assert p1 != p2


# ── the stream URL contract (three live defects came from this one string) ──

def test_stream_path_is_relative_and_carries_the_socket_path(mgr, monkeypatch):
    """Same-origin document + an explicit socket path, both load-bearing.

    RELATIVE: the document must ride the front door the page is already on. An
    absolute http:// URL was measured returning nothing at all, because the
    backend port speaks HTTPS whenever LAN hosting with TLS is on.

    ?path=: the KasmVNC client builds its socket url from SETTINGS
    (ws://<host>:<port>/ + the `path` setting), not relative to its own
    directory, so without this it dials a ticketless /websockify that exists
    nowhere and the viewer never connects.
    """
    _no_ipc_tasks(monkeypatch)
    sp = mgr.start("scope-a", "sess-1")["streamPath"]
    assert sp.startswith("/api/browser-vnc/t/"), "must be relative, not absolute"
    assert "://" not in sp, "no scheme may be baked in here"
    ticket = sp.split("/t/")[1].split("/")[0]
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(sp).query)
    assert q["path"] == [f"api/browser-vnc/t/{ticket}/websockify"]
    # No leading slash: the client appends "/" itself, so one here yields "//…".
    assert not q["path"][0].startswith("/")


def test_https_proxy_relays_the_stream_socket():
    """The LAN lane needs BOTH gates, and the second one hides behind the first.

    The path starts with /api, so the proxy's catch-all API route looks like it
    covers it - it does not, because that route matches HTTP scopes only, and a
    websocket upgrade came back as HTTP 403 with the backend never reached. So
    a WebSocketRoute must exist AND the allowlist must accept the path.
    """
    import secrets
    from starlette.routing import WebSocketRoute
    from vaf.network.https_proxy import _WS_ALLOWED, create_proxy_app

    ticket = secrets.token_urlsafe(24)
    good = f"/api/browser-vnc/t/{ticket}/websockify"
    assert _WS_ALLOWED.match(good), "allowlist must accept a real lease ticket"
    for bad in ("/api/browser-vnc/t/../../etc/websockify",
                "/api/browser-vnc/t//websockify",
                "/api/browser-vnc/t/short/websockify",
                f"/api/browser-vnc/t/{ticket}/other"):
        assert not _WS_ALLOWED.match(bad), f"allowlist must refuse {bad}"
    assert _WS_ALLOWED.match("/ws"), "the WebUI socket must keep working"
    assert _WS_ALLOWED.match("/ws/a2a/room-abc"), "rooms must keep working"

    inner = create_proxy_app()
    while not hasattr(inner, "routes"):       # unwrap the admission doors and the access log
        inner = getattr(inner, "network", None) or inner.app
    ws_routes = [r for r in inner.routes if isinstance(r, WebSocketRoute)]
    assert any("browser-vnc" in r.path for r in ws_routes), (
        "no WebSocketRoute for the stream: the /api catch-all is HTTP-only, so the "
        "upgrade is refused at the handshake and the allowlist is never consulted"
    )


def test_only_the_stream_viewer_may_be_framed():
    """X-Frame-Options: the viewer is framed BY the web UI, everything else is not.

    The blanket DENY on every backend response is why the interactive browser
    loaded (200 in the access log) and then showed nothing: the browser fetched
    the viewer and refused to paint it inside the window. SAMEORIGIN rather than
    no header at all - the viewer travels the same front door as the UI framing
    it, so a foreign embedder is still refused.
    """
    from vaf.harness.web_server import _SecurityHeadersMiddleware as M

    assert M._FRAMEABLE_PREFIX == "/api/browser-vnc/"
    frameable = ["/api/browser-vnc/t/abc/index.html", "/api/browser-vnc/t/abc/assets/x.js"]
    denied = ["/api/version", "/api/sessions", "/", "/api/browser-vnc-other",
              "/login", "/api/memory/search"]
    for p in frameable:
        assert p.startswith(M._FRAMEABLE_PREFIX), p
    for p in denied:
        assert not p.startswith(M._FRAMEABLE_PREFIX), f"{p} must keep DENY"


def test_viewer_connected_waits_for_pixels_not_for_the_socket(mgr, monkeypatch):
    """An open socket is not a picture, and the difference was visible.

    The viewer opens its websocket immediately and then shows its OWN branded
    splash for the whole protocol handshake. Announcing the accept as "connected"
    therefore lifted the window's cover at the exact moment that splash appeared,
    and the person saw it - the cover was correct, its trigger was not.

    Measured against the container: the entire handshake is 45 bytes (greeting 12,
    security types 2, result 4, ServerInit 27); the first framebuffer update is
    49132. The threshold sits between them by two orders of magnitude.
    """
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    assert r["viewerConnected"] is False

    mgr._test_emitted.clear()
    assert mgr.stream_connected(ticket) is True
    assert mgr._test_emitted == [], (
        "accepting the socket must announce nothing: the splash starts here"
    )

    # The handshake: real sizes, and none of them may flip it.
    for n in (12, 2, 4, 27):
        assert mgr.stream_bytes(ticket, n) is False, f"{n} bytes is handshake, not a picture"
    assert mgr._test_emitted == []
    assert mgr._payload("active")["viewerConnected"] is False

    # The first framebuffer update does.
    assert mgr.stream_bytes(ticket, 49132) is True
    assert [p["viewerConnected"] for p, _ in mgr._test_emitted] == [True], (
        "the picture must announce itself exactly once"
    )

    mgr._test_emitted.clear()
    assert mgr.stream_bytes(ticket, 49132) is True, "already up: the caller may stop reporting"
    assert mgr._test_emitted == [], "a running stream is not a state change"

    mgr._test_emitted.clear()
    assert mgr.stream_bytes("forged", 49132) is True, "a foreign ticket reports nothing"
    assert mgr._test_emitted == []


def test_a_viewer_leaving_makes_the_next_one_wait_for_its_own_picture(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    mgr.stream_connected(ticket)
    mgr.stream_bytes(ticket, 49132)
    assert mgr._payload("active")["viewerConnected"] is True

    mgr._test_emitted.clear()
    mgr.stream_connected(ticket)                 # a second viewer joins
    mgr.stream_disconnected(ticket)              # one of two leaves
    assert mgr._payload("active")["viewerConnected"] is True, "someone is still watching"

    mgr.stream_disconnected(ticket)              # the last one leaves
    assert mgr._payload("active")["viewerConnected"] is False, (
        "the next viewer draws its own picture and shows its own splash while doing so"
    )
    assert [p["viewerConnected"] for p, _ in mgr._test_emitted] == [False]


def test_disconnect_before_the_picture_announces_nothing(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    mgr.stream_connected(ticket)
    mgr.stream_bytes(ticket, 45)                 # handshake only
    mgr._test_emitted.clear()
    mgr.stream_disconnected(ticket)
    assert [p["viewerConnected"] for p, _ in mgr._test_emitted] == [False], (
        "leaving before the picture is still a state report, and it says: not up"
    )
def test_parking_empties_the_window_instead_of_replacing_it(monkeypatch):
    """The browser window is launched in app mode - no tab strip, no toolbar - and
    ONLY that first window is one. A tab created through CDP comes up as an ordinary
    browser window with all its chrome, so parking must never create one: it did,
    and closed the app window along with it (its data: URL is not "about:blank"),
    which is how re-opening the browser showed a browser inside the browser."""
    calls = []
    navigated = []

    class _Resp:
        def __init__(self, body): self._b = body
        def read(self): return self._b.encode()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    listing = json.dumps([
        {"type": "page", "id": "APP", "url": "https://example.com/",
         "webSocketDebuggerUrl": "ws://stub/app"},
        {"type": "page", "id": "EXTRA", "url": "https://other.test/",
         "webSocketDebuggerUrl": "ws://stub/extra"},
        {"type": "background_page", "id": "BG", "url": "chrome://bg"},
    ])

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        return _Resp(listing if url.endswith("/json/list") else "{}")

    import urllib.request as _req
    monkeypatch.setattr(_req, "urlopen", fake_urlopen)
    monkeypatch.setattr(bi, "_navigate_blank", lambda ws: navigated.append(ws))

    bi.park_browser_idle("http://stub:9222")

    assert not any("/json/new" in c for c in calls), (
        "parking must not create a tab - a CDP-made tab is an ordinary window"
    )
    assert any("/json/close/EXTRA" in c for c in calls), "extra pages must be closed"
    assert not any("/json/close/APP" in c for c in calls), "the kept window must survive"
    assert navigated == ["ws://stub/app"], "the kept window is emptied by navigating"


def test_parking_creates_a_tab_only_when_there_is_none(monkeypatch):
    calls = []

    class _Resp:
        def __init__(self, body): self._b = body
        def read(self): return self._b.encode()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        return _Resp("[]" if url.endswith("/json/list") else "{}")

    import urllib.request as _req
    monkeypatch.setattr(_req, "urlopen", fake_urlopen)
    bi.park_browser_idle("http://stub:9222")
    assert any("/json/new" in c for c in calls), (
        "with no page at all the next run needs one to attach to"
    )


def test_the_browser_context_block_says_what_can_be_done_with_it():
    """State of the world plus the action it enables, in the SAME block.

    The per-turn injection named the page and the selection and stopped there.
    Measured live: asked to open a page and wait, the agent neither knew the
    person was in the browser nor that browser_agent drives that very browser -
    facts without an affordance taught it nothing. Kept per-turn rather than in
    the standing prompt, so it is present exactly when it is true.
    """
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "core"
           / "headless_runner.py").read_text(encoding="utf-8")
    block_start = src.index("--- USER IS IN THE INTERACTIVE BROWSER ---")
    block = src[block_start:block_start + 2000]
    assert "browser_agent" in block, (
        "the block must name the tool that can act, or it is a fact with no affordance"
    )
    assert "takes over" in block and "hands control back" in block, (
        "the hand-over must be stated: the model has to know the user loses and regains "
        "control, or it cannot judge whether acting is appropriate"
    )
    assert "CONTINUES" in block, (
        "the block must say a takeover continues the user's session on their page - "
        "without it the model phrases tasks as opening the site fresh, and the run "
        "ignores the tab the person handed over (measured live on a marketplace session)"
    )


def test_reopening_waits_for_its_own_picture(mgr, monkeypatch):
    """Every handout starts the wait again, however the window was closed.

    The count was only reset when the LAST viewer disconnected. A lease that
    survived the close - same person, same chat, so start() reuses it - came
    back carrying the previous viewer's count, so the very first payload said
    "picture is up" before a pixel had arrived and the cover never went up. The
    foreign splash was then visible on every open after the first, which is
    exactly what the live test showed.
    """
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    mgr.stream_connected(ticket)
    mgr.stream_bytes(ticket, 49132)
    assert mgr._payload("active")["viewerConnected"] is True

    # The window is closed in a way that leaves the lease standing (no stop, no
    # disconnect - a chat switch, a dropped socket, a race on the way out).
    again = mgr.start("scope-a", "sess-1")
    assert again["status"] == "active"
    assert again["viewerConnected"] is False, (
        "a handed-out stream has shown nothing yet, whatever the last one managed"
    )
    assert mgr._payload("active")["viewerConnected"] is False


def test_a_new_window_of_the_same_person_also_waits(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    r = mgr.start("scope-a", "sess-1")
    ticket = r["streamPath"].split("/t/")[1].split("/")[0]
    mgr.stream_connected(ticket)
    mgr.stream_bytes(ticket, 49132)
    assert mgr._payload("active")["viewerConnected"] is True
    r2 = mgr.start("scope-a", "sess-2")          # same person, different chat
    assert r2["viewerConnected"] is False


def _second_manager(monkeypatch, container_name):
    """A second manager, registered under a pool container name.

    The pool resolves a scope to an instance TWICE and at different moments: once
    when the person opens the browser (web_server -> get_manager_for_scope) and
    again when a run starts (browser_agent -> get_browser_pool().resolve). Between
    those two the answer can change - the instance was idle-stopped or reaped, the
    capacity gate sent the run elsewhere - and then the run pins a different
    manager than the one holding the person's lease. This builds that second
    manager so the divergence can be reproduced without docker.
    """
    other = bi.InteractiveBrowserManager()
    other._emit = lambda payload, session_id: other._test_emitted.append((dict(payload), session_id))
    other._test_emitted = []
    other._ensure_janitor = lambda: None
    monkeypatch.setitem(bi._pool_managers, container_name, other)
    return other


def test_a_lease_on_another_manager_still_gets_its_give_back(mgr, monkeypatch):
    """The person opened the browser, so SOMEBODY holds a lease. When the run then
    pins a different manager than the lease sits on, the give-back must still reach
    the person.

    Before the fix nothing reached them at all, and silently: the run's manager has
    no lease, so `_pre_agent_holder` is None (browser_interactive.py:835), and the
    fallback branch needs `_last_session_id`, which is "" on a manager that never
    served an interactive start. Both branches fall through, no event is emitted,
    and the person's window waits forever in the agent view - the reported symptom,
    on macOS and Linux alike.

    "One person drives at a time" is a statement about the browser as a whole, not
    about one manager instance, so the lease has to be found wherever it lives.
    """
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "get_interactive_manager", lambda: mgr)

    # The person opens the browser: the lease lands on the shared manager.
    mgr.start("scope-a", "sess-1")
    assert mgr._lease is not None

    # The run resolves the pool differently and pins a POOL instance instead.
    other = _second_manager(monkeypatch, "vaf-browser-u-deadbeef")
    bi.stop_for_agent_run(container_name="vaf-browser-u-deadbeef")
    bi.agent_run_ended(container_name="vaf-browser-u-deadbeef")

    # Wherever it was recorded, the person must be told they can resume.
    resumable = [(p, sid)
                 for p, sid in (mgr._test_emitted + other._test_emitted)
                 if p.get("reason") == "agent_done" and p.get("resumable")]
    assert resumable, (
        "no give-back reached the lease holder: the run pinned a manager without "
        "the lease, so neither the holder branch nor the last-session fallback fired"
    )
    assert resumable[0][1] == "sess-1", f"give-back went to the wrong session: {resumable}"


# ── fail-closed cross-scope handover (the banking round) ──────────────────

def test_a_failed_wipe_refuses_the_lease_and_emits_a_security_event(mgr, monkeypatch):
    """The cross-scope handover is fail-closed: no confirmed wipe, no lease.
    Mutation proof: restoring the old log-and-continue behaviour turns the
    refusal into an active lease and this test red."""
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "verified_profile_wipe", lambda name, cdp_base="": False)
    events = []
    import vaf.core.security_events as sev
    monkeypatch.setattr(sev, "log_security_event",
                        lambda kind, **kw: events.append((kind, kw)))
    res = mgr.start("scope-a", "sess-1")
    assert res["status"] == "error" and res["reason"] == "handover_failed"
    assert mgr._lease is None
    assert [k for k, _ in events] == ["browser_handover_failed"]
    # The cause stays readable in the security log: a failed wipe is a failed wipe.
    assert events[0][1].get("detail") == "profile wipe not confirmed", events
    # Neither the tracker nor the cross-process record names a new owner, so
    # the next attempt re-enters the wipe branch instead of trusting the jar.
    assert mgr._last_cookie_scope is None


def test_a_confirmed_wipe_grants_the_lease_even_if_the_restore_fails(mgr, monkeypatch):
    """The lenient half stays lenient: once the jar is verifiably clean, a
    failing cookie restore costs comfort, not isolation."""
    _no_ipc_tasks(monkeypatch)

    def broken_set(base, op, cookies=None):
        if op == "set":
            raise RuntimeError("cdp hiccup")
        return mgr._test_cookie_calls.append((op, cookies))

    monkeypatch.setattr(bi, "_cookie_op", broken_set)
    res = mgr.start("scope-a", "sess-1", save=True)
    assert res["status"] in ("active",)
    assert mgr._lease is not None


def test_agent_cross_scope_wipe_failure_raises_and_is_not_swallowed(mgr, monkeypatch):
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop("user", requester_scope="scope-a")
    monkeypatch.setattr(bi, "verified_profile_wipe", lambda name, cdp_base="": False)
    import pytest as _pytest
    with _pytest.raises(bi.BrowserHandoverError):
        mgr.hand_jar_to_run(user_scope_id="scope-b", persistent=True)
    # The tracker keeps the OLD scope: the refusal must not claim the jar.
    assert mgr._last_cookie_scope == "scope-a"


def test_module_hand_jar_wrapper_propagates_the_refusal(mgr, monkeypatch):
    """The old wrapper swallowed every exception ("Never raises"), which is
    exactly how a refused handover would have turned into a run browsing over
    a stranger's logins."""
    _no_ipc_tasks(monkeypatch)
    mgr.start("scope-a", "sess-1")
    mgr.stop("user", requester_scope="scope-a")
    monkeypatch.setattr(bi, "verified_profile_wipe", lambda name, cdp_base="": False)
    monkeypatch.setattr(bi, "_manager_for_run", lambda name: mgr)
    import pytest as _pytest
    with _pytest.raises(bi.BrowserHandoverError):
        bi.hand_jar_to_run(user_scope_id="scope-b", persistent=True)


def test_same_scope_scrub_never_uses_the_wildcard_origin():
    """Chromium 151 answers Storage.clearDataForOrigin(origin="*") with
    -32603 (measured live), so the wildcard must never come back; the quick
    scrub enumerates origins from the jar instead."""
    import pathlib
    src = pathlib.Path(bi.__file__).read_text(encoding="utf-8")
    assert '"origin": "*"' not in src and "origin='*'" not in src


def test_overlapping_starts_are_serialized_by_the_handover_mutex(mgr, monkeypatch):
    """Two interleaving handovers used to be able to each restore their own
    cookies into the shared jar; the mutex makes busy-check, wipe and restore
    one atomic story, so the loser sees the winner's lease and answers busy."""
    import threading

    _no_ipc_tasks(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_wipe(name, cdp_base=""):
        calls.append(name)
        entered.set()
        assert release.wait(5), "test wiring: wipe never released"
        return True

    monkeypatch.setattr(bi, "verified_profile_wipe", slow_wipe)
    results = {}

    def start_a():
        results["a"] = mgr.start("scope-a", "sess-1")

    def start_b():
        results["b"] = mgr.start("scope-b", "sess-2")

    ta = threading.Thread(target=start_a, daemon=True)
    ta.start()
    assert entered.wait(5)
    tb = threading.Thread(target=start_b, daemon=True)
    tb.start()
    tb.join(0.3)
    assert tb.is_alive(), "the second start must wait for the first handover"
    assert len(calls) == 1
    release.set()
    ta.join(5)
    tb.join(5)
    assert results["a"]["status"] == "active"
    assert results["b"]["status"] == "busy" and results["b"]["reason"] == "other_user"


# ── verified_profile_wipe unit behaviour (docker seam stubbed) ────────────

class _WipeExecScript:
    """Scriptable _wipe_exec: answers per command substring, records calls."""

    def __init__(self, marker_set_rc=0, pkill_rc=0, absent_after_polls=1):
        self.calls = []
        self.polls = 0
        self.marker_set_rc = marker_set_rc
        self.pkill_rc = pkill_rc
        self.absent_after_polls = absent_after_polls

    def __call__(self, name, cmd, as_root=False, timeout=20):
        self.calls.append(cmd)
        if "touch" in cmd:
            return self.marker_set_rc
        if "pkill" in cmd:
            return self.pkill_rc
        if "test ! -f" in cmd:
            self.polls += 1
            return 0 if self.polls >= self.absent_after_polls else 1
        if "rm -f" in cmd:
            return 0
        return 0


def test_verified_wipe_confirms_via_the_marker(monkeypatch):
    script = _WipeExecScript(absent_after_polls=2)
    monkeypatch.setattr(bi, "_wipe_exec", script)
    assert bi._real_verified_profile_wipe("vaf-browser", "", deadline_s=5) is True
    assert script.polls == 2


def test_verified_wipe_tolerates_pkill_rc_1(monkeypatch):
    """pkill answers 1 when Chromium happened to be down (a crash window);
    the marker was still dropped and the supervisor still consumes it."""
    script = _WipeExecScript(pkill_rc=1)
    monkeypatch.setattr(bi, "_wipe_exec", script)
    assert bi._real_verified_profile_wipe("vaf-browser", "", deadline_s=5) is True


def test_verified_wipe_refuses_when_the_marker_cannot_be_set(monkeypatch):
    script = _WipeExecScript(marker_set_rc=1)
    monkeypatch.setattr(bi, "_wipe_exec", script)
    assert bi._real_verified_profile_wipe("vaf-browser", "", deadline_s=5) is False
    assert script.polls == 0


def test_verified_wipe_defuses_a_lingering_marker_on_timeout(monkeypatch):
    """An unconsumed marker would wipe the profile at some unrelated future
    relaunch, surprising whoever holds the browser then - on failure it is
    removed best-effort."""
    script = _WipeExecScript(absent_after_polls=10 ** 6)
    monkeypatch.setattr(bi, "_wipe_exec", script)
    assert bi._real_verified_profile_wipe("vaf-browser", "", deadline_s=0.1) is False
    assert any("rm -f" in c for c in script.calls)


def test_the_suite_cannot_run_a_command_in_a_real_container():
    """Counter-proof for conftest `_no_command_in_a_real_container`, written without
    any fixture of its own so it sees what every test sees: the browser helpers
    that act inside the container are stubs, and the docker seam refuses to run a
    command in one. The container name does not exist, so even without the guard
    nothing real is touched; with it, docker is never asked.

    MUTATIONS: remove the guard's seam half (red); leave the stop escalation's
    docker restart unstubbed (red)."""
    import warnings

    from vaf.core import containers

    assert bi._purge_container_downloads is not bi._real_purge_container_downloads
    assert bi._sweep_container_downloads is not bi._real_sweep_container_downloads
    from vaf.tools.browser_agent import BrowserAgentTool
    assert (BrowserAgentTool.__dict__["_restart_browser_container"]
            is not BrowserAgentTool.__dict__["_real_restart_browser_container"]), (
        "the stop escalation's docker restart reaches the real container")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        r = containers.docker(["exec", "vaf-test-no-such-container", "true"], timeout=10)
    assert r.returncode == 1 and "refused under test" in (r.stderr or "")
    assert any("refused under test" in str(w.message) for w in caught)


# ── an open stream socket lives exactly as long as its grant ──────────────
#
# The real relay route runs over this file's manager (installed as the shared
# browser's), with a fake KasmVNC socket in place of the container's. Every wait
# is bounded - the viewer is read on a thread of its own and joined with a
# timeout - so a mutation fails instead of hanging.

class _FakeVncUpstream:
    """The container's stream socket. TALKING yields a frame every 10 ms, each
    labelled with whether the socket's grant still stood when it was made; QUIET
    never yields. Both record what the relay forwarded to the browser."""

    def __init__(self, talking, label):
        self.talking = talking
        self.label = label
        self.sent = []
        self.n = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, data):
        self.sent.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.talking:
            await asyncio.Event().wait()        # until the relay cancels it
        await asyncio.sleep(0.01)
        self.n += 1
        return f"{self.label()} frame {self.n}".encode()


def _wait_until(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _ticket_of(payload):
    return payload["streamPath"].split("/t/")[1].split("/")[0]


@pytest.fixture
def relay(mgr, monkeypatch):
    """The stream route over `mgr`, dialling a fake upstream instead of a container."""
    _no_ipc_tasks(monkeypatch)
    monkeypatch.setattr(bi, "_manager", mgr)
    monkeypatch.setattr(bi, "_pool_managers", {})
    monkeypatch.setattr(bi, "_VNC_SECRET_CACHE", "", raising=False)
    monkeypatch.setattr(bi, "browser_vnc_secret", lambda: "test-stream-secret")
    state = SimpleNamespace(mgr=mgr, talking=True, grant=None, upstreams=[])

    def label():
        # Read straight from the manager's two fields, not through grant_current:
        # the label must stay true while grant_current is the thing under test.
        g = state.grant
        return "live" if g is not None and (mgr._lease is g or mgr._agent_stream is g) else "ENDED"

    def connect(uri, **kw):
        up = _FakeVncUpstream(state.talking, label)
        state.upstreams.append(up)
        return up

    import websockets.asyncio.client as wsc
    monkeypatch.setattr(wsc, "connect", connect)
    from fastapi.testclient import TestClient
    from server_app import shared_app
    app = shared_app()
    # Without `with`: that would run the server's startup and its background loops.
    # On this machine's address, as the stream-credential tests do.
    state.client = TestClient(app, client=("127.0.0.1", 50000))
    return state


class _Viewer:
    """One viewer socket on the relay, read on a thread of its own: `frames` as
    they arrive, then `code` and `closed` when the server closes it."""

    def __init__(self, relay, ticket):
        self.frames = []
        self.code = None
        self.closed = threading.Event()
        relay.grant = relay.mgr.validate_ticket(ticket)
        self._cm = relay.client.websocket_connect(f"/api/browser-vnc/t/{ticket}/websockify")

    def __enter__(self):
        self.ws = self._cm.__enter__()
        threading.Thread(target=self._read, daemon=True).start()
        return self

    def __exit__(self, *a):
        return self._cm.__exit__(*a)

    def _read(self):
        from starlette.websockets import WebSocketDisconnect
        try:
            while True:
                self.frames.append(self.ws.receive_bytes().decode())
        except WebSocketDisconnect as e:
            self.code = e.code
        except Exception as e:
            self.code = repr(e)
        finally:
            self.closed.set()


def _end_by_user(m):
    m.stop("user", requester_scope="scope-a")


def _end_by_a_run(m):
    m.stop_for_agent_run()


def _end_by_a_run_elsewhere(m):
    m.evict_for_run_elsewhere()


def _end_by_an_admin(m):
    assert m.start("scope-b", "sess-b", is_admin=True)["status"] == "active"


def _end_by_a_newer_window(m):
    assert m.start("scope-a", "sess-2")["status"] == "active"


def _end_by_the_janitor(m):
    m.stop("viewer_gone", force=True)


def _end_by_a_restarted_browser(m):
    m.stop("browser_restarted", force=True)


def _end_by_revocation(m):
    from vaf.core.revocation import revoke_account
    revoke_account("scope-a")


@pytest.mark.parametrize("end", [
    _end_by_user, _end_by_a_run, _end_by_a_run_elsewhere, _end_by_an_admin,
    _end_by_a_newer_window, _end_by_the_janitor, _end_by_a_restarted_browser,
    _end_by_revocation,
], ids=lambda f: f.__name__[len("_end_by_"):])
def test_a_lease_socket_is_closed_with_4403_when_the_lease_ends(relay, end):
    """Measured before the fix, for every one of these ends: the open socket kept
    streaming (every frame after the end showed the next holder's browser) and its
    input reached that browser. MUTATION: `grant_current` answers True always (red
    for every end)."""
    from vaf.core.revocation import restore_account
    ticket = _ticket_of(relay.mgr.start("scope-a", "sess-1"))
    try:
        with _Viewer(relay, ticket) as v:
            assert _wait_until(lambda: len(v.frames) >= 3), "the relay never streamed"
            end(relay.mgr)
            assert v.closed.wait(3.0), "the socket outlived its lease"
            assert v.code == 4403
    finally:
        restore_account("scope-a")


@pytest.mark.parametrize("end", ["run_end", "next_grant"])
def test_a_watch_socket_is_closed_with_4403_when_its_grant_ends(relay, end):
    """A run's watch socket ends with the run, and with a newer watch grant that
    replaces it - measured before the fix, a finished run's watch socket showed the
    next person's browser. MUTATION: `grant_current` answers True always (red)."""
    m = relay.mgr
    m.stop_for_agent_run()
    m.agent_stream_started("sess-run")
    with _Viewer(relay, m._agent_stream.ticket) as v:
        assert _wait_until(lambda: len(v.frames) >= 3), "the relay never streamed"
        if end == "run_end":
            m.agent_run_ended()
        else:
            m.agent_stream_started("sess-other")
        assert v.closed.wait(3.0), "the watch socket outlived its grant"
        assert v.code == 4403
    m.agent_run_ended()


def test_no_frame_made_after_the_end_reaches_the_viewer(relay, monkeypatch):
    """Per frame, not per interval: with the watchdog parked at 30 s, a frame the
    container produced after the lease's end (it shows the next holder) must still
    never be sent. MUTATION: drop the grant check in `_to_client` (red: the labelled
    frames arrive and the socket stays open)."""
    monkeypatch.setattr(bi.InteractiveBrowserManager, "STREAM_RECHECK_S", 30.0)
    ticket = _ticket_of(relay.mgr.start("scope-a", "sess-1"))
    with _Viewer(relay, ticket) as v:
        assert _wait_until(lambda: len(v.frames) >= 3), "the relay never streamed"
        relay.mgr.stop("user", requester_scope="scope-a")
        v.closed.wait(2.0)
        after = [f for f in v.frames if f.startswith("ENDED")]
        assert after == [], f"{len(after)} frames made after the end reached the viewer"
        assert v.code == 4403


def test_no_input_sent_after_the_end_reaches_the_browser(relay, monkeypatch):
    """Per message, not per interval: with a quiet container and the watchdog parked
    at 30 s, input the viewer sends after the lease's end must never be forwarded -
    it would type into the next holder's browser. MUTATION: drop the grant check in
    `_to_upstream` (red: the key is forwarded and the socket stays open)."""
    monkeypatch.setattr(bi.InteractiveBrowserManager, "STREAM_RECHECK_S", 30.0)
    relay.talking = False
    ticket = _ticket_of(relay.mgr.start("scope-a", "sess-1"))
    with _Viewer(relay, ticket) as v:
        up = relay.upstreams[-1]
        v.ws.send_bytes(b"key while the lease stands")
        assert _wait_until(lambda: up.sent == [b"key while the lease stands"])
        relay.mgr.stop("user", requester_scope="scope-a")
        v.ws.send_bytes(b"key after the end")
        v.closed.wait(2.0)
        assert up.sent == [b"key while the lease stands"], "input after the end was forwarded"
        assert v.code == 4403


def test_a_quiet_socket_is_closed_within_two_seconds(relay):
    """No frame and no input either way (a still page, a viewer that sends
    nothing): the watchdog closes the socket, at the default interval. MUTATION:
    drop the `_grant_watch` task (red: the socket stays open)."""
    relay.talking = False
    ticket = _ticket_of(relay.mgr.start("scope-a", "sess-1"))
    with _Viewer(relay, ticket) as v:
        t0 = time.monotonic()
        relay.mgr.stop("user", requester_scope="scope-a")
        assert v.closed.wait(2.0), "a quiet socket outlived its lease"
        assert time.monotonic() - t0 < 2.0
        assert v.code == 4403


def test_the_same_windows_refresh_keeps_its_socket(relay):
    """A repeat start from the same window refreshes the lease in place - same
    object, same ticket - so its open socket must keep streaming and keep its
    input. MUTATION: `_start_locked` installs a fresh lease object for the same
    window (red: the socket is closed)."""
    r1 = relay.mgr.start("scope-a", "sess-1")
    ticket = _ticket_of(r1)
    with _Viewer(relay, ticket) as v:
        assert _wait_until(lambda: len(v.frames) >= 3), "the relay never streamed"
        assert _ticket_of(relay.mgr.start("scope-a", "sess-1")) == ticket
        n = len(v.frames)
        time.sleep(3 * bi.InteractiveBrowserManager.STREAM_RECHECK_S)
        assert not v.closed.is_set(), f"the refresh closed the socket ({v.code})"
        assert len(v.frames) > n
        v.ws.send_bytes(b"key after the refresh")
        assert _wait_until(lambda: b"key after the refresh" in relay.upstreams[-1].sent)


def test_a_lease_socket_is_not_kept_when_a_watch_grant_replaces_the_lease(relay, monkeypatch):
    """A takeover and the run's watch grant for the very same window: the window's
    lease socket is closed, never carried over - it is not watch-only, so its input
    would drive the browser the run is driving. Quiet container and parked watchdog,
    so only the check on the viewer's own message can close it. MUTATION:
    `grant_current` answers "is there any grant" (red: the key is forwarded)."""
    monkeypatch.setattr(bi.InteractiveBrowserManager, "STREAM_RECHECK_S", 30.0)
    relay.talking = False
    m = relay.mgr
    ticket = _ticket_of(m.start("scope-a", "sess-1"))
    with _Viewer(relay, ticket) as v:
        up = relay.upstreams[-1]
        m.stop_for_agent_run()
        m.agent_stream_started("sess-1")
        v.ws.send_bytes(b"key into the run's browser")
        v.closed.wait(2.0)
        assert up.sent == [], "the old lease socket drove the run's browser"
        assert v.code == 4403
    m.agent_run_ended()


def test_a_watch_socket_forwards_nothing_while_its_grant_stands(relay):
    """The behavioural half of the static watch-only guard in test_browser_pool.py:
    the picture flows, the viewer's input does not, and the socket stays open."""
    m = relay.mgr
    m.stop_for_agent_run()
    m.agent_stream_started("sess-run")
    with _Viewer(relay, m._agent_stream.ticket) as v:
        assert _wait_until(lambda: len(v.frames) >= 3), "the relay never streamed"
        v.ws.send_bytes(b"key on a watch grant")
        time.sleep(0.3)
        assert relay.upstreams[-1].sent == []
        assert not v.closed.is_set()
    m.agent_run_ended()


def test_a_ticket_that_died_since_the_lookup_is_refused_before_dialling(relay, monkeypatch):
    """The grant is taken again after the manager lookup; one that ended in between
    gets 4403 and nothing is dialled. MUTATION: refuse only when no manager was
    found (red: the container is dialled)."""
    from starlette.websockets import WebSocketDisconnect

    class _DeadTicket:
        STREAM_RECHECK_S = 0.5

        def vnc_base(self):
            return "http://127.0.0.1:16901"

        def validate_ticket(self, ticket):
            return None

        def grant_current(self, grant):
            return False

        def stream_connected(self, ticket):
            return False

        def stream_disconnected(self, ticket):
            return None

    monkeypatch.setattr(bi, "get_manager_by_ticket", lambda ticket: _DeadTicket())
    with relay.client.websocket_connect("/api/browser-vnc/t/tkt/websockify") as ws:
        with pytest.raises(WebSocketDisconnect) as refused:
            ws.receive_bytes()
    assert refused.value.code == 4403
    assert relay.upstreams == [], "the container was dialled for a dead ticket"


def test_a_grant_ends_before_its_holder_entry_is_released(mgr, monkeypatch):
    """Why the close can hang on this process's grant alone: another process can
    claim the shared browser only once the holder entry is released, and by then the
    grant must already be gone - else that process's page streams to the old socket
    until its next check. MUTATION: in `stop()` (or `agent_run_ended`) drop the grant
    below `_release_shared` (red)."""
    _no_ipc_tasks(monkeypatch)
    seen = []
    held = {}
    real_release = mgr._release_shared

    def release(token):
        if token:
            seen.append(mgr.grant_current(held["grant"]))
        return real_release(token)

    monkeypatch.setattr(mgr, "_release_shared", release)
    mgr.start("scope-a", "sess-1")
    held["grant"] = mgr._lease
    mgr.stop("user", requester_scope="scope-a")
    assert seen == [False], "the lease's holder entry was released while its grant stood"
    seen.clear()
    run = mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-b", run=run)
    mgr.agent_stream_started("sess-run")
    held["grant"] = mgr._agent_stream
    mgr.agent_run_ended(run=run)
    assert seen == [False], "the run's holder entry was released while its watch grant stood"


def test_revoking_an_account_stops_its_leases_on_every_browser_and_no_other(mgr, monkeypatch):
    """The revocation listener reaches the shared browser and every pooled one, and
    only the revoked scope's lease; it is registered by the managers themselves,
    once however many exist. MUTATION: drop the registration in the manager's
    constructor (red)."""
    from vaf.core import revocation
    _no_ipc_tasks(monkeypatch)
    revocation.remove_revocation_listener(bi._on_account_revoked)
    monkeypatch.setattr(bi, "_manager", None)
    monkeypatch.setattr(bi, "_pool_managers", {})
    shared = bi.get_interactive_manager()
    inst = SimpleNamespace(user_scope_id="scope-a", container_name="vaf-browser-u-aaa",
                           cdp_base="http://127.0.0.1:41111", vnc_base="http://127.0.0.1:42222")
    pooled = bi._manager_for_instance(inst)
    assert bi._manager_for_instance(inst) is pooled
    for m in (shared, pooled):
        m._emit = lambda payload, session_id: None
        m._ensure_janitor = lambda: None
    assert [fn for fn in revocation._listeners if fn is bi._on_account_revoked] == [
        bi._on_account_revoked]
    assert pooled.start("scope-a", "sess-a")["status"] == "active"
    assert shared.start("scope-b", "sess-b")["status"] == "active"
    try:
        revocation.revoke_account("scope-a")
        assert pooled._lease is None, "the revoked account kept its browser"
        assert shared._lease is not None and shared._lease.user_scope_id == "scope-b"
        revocation.revoke_account("scope-b")
        assert shared._lease is None, "the shared browser was not reached"
    finally:
        revocation.restore_account("scope-a")
        revocation.restore_account("scope-b")


def test_a_demotion_or_narrowing_leaves_the_browser_alone(relay):
    """`stop_account_work` without a revocation (a demotion, a narrowed allowlist)
    reaches the same listener, and the lease stays: it carries neither the role nor
    the allowlist. The revocation that follows does end it, so the first half is not
    vacuous. MUTATION: drop the `is_revoked` gate in the listener (red)."""
    from vaf.core import revocation
    m = relay.mgr
    m.start("scope-a", "sess-1")
    try:
        revocation.stop_account_work("scope-a")
        assert m._lease is not None, "a narrowing took the person's browser"
        revocation.revoke_account("scope-a")
        assert m._lease is None
    finally:
        revocation.restore_account("scope-a")


def test_an_account_revoked_during_its_start_gets_no_lease(mgr, monkeypatch):
    """A revocation that lands while the account's start is in its wipe: the listener
    found no lease to stop, so the install refuses and the start's claim goes back to
    the record. MUTATION: drop the revocation check at the install (red)."""
    from vaf.core import revocation
    released = []
    real_release = mgr._release_shared
    monkeypatch.setattr(mgr, "_release_shared",
                        lambda token: (released.append(token), real_release(token))[1])

    def wipe_then_revoke(name, cdp_base=""):
        revocation.revoke_account("scope-a")
        return True

    monkeypatch.setattr(bi, "verified_profile_wipe", wipe_then_revoke)
    try:
        out = mgr.start("scope-a", "sess-a")
        assert (out["status"], out["reason"]) == ("stopped", "account_revoked")
        assert mgr._lease is None, "a revoked account got a live ticket"
        assert released and released[-1] is not None, "the start's claim stayed in the record"
    finally:
        revocation.restore_account("scope-a")


def test_a_revoked_account_cannot_start_the_browser_and_others_can(mgr):
    """MUTATION: drop both revocation checks in start (red)."""
    from vaf.core import revocation
    revocation.revoke_account("scope-a")
    try:
        out = mgr.start("scope-a", "sess-a")
        assert (out["status"], out["reason"]) == ("stopped", "account_revoked")
        assert mgr._lease is None
        assert mgr.start("scope-b", "sess-b")["status"] == "active"
    finally:
        revocation.restore_account("scope-a")


# ── the run's watch grant exists only once the run holds the browser ──────

@pytest.fixture
def real_run(mgr, monkeypatch):
    """BrowserAgentTool.run for real, on `mgr` as the shared browser, with scope-y's
    lease standing so the run's handover is a change of hands. Stopped at the
    browse phase by `sync_workspace_for_run`, which a test replaces."""
    pytest.importorskip("browser_use", exc_type=ImportError)
    _no_ipc_tasks(monkeypatch)
    monkeypatch.delenv("VAF_SPAWN_BROWSER_SUBAGENT", raising=False)
    monkeypatch.setattr(bi, "_manager", mgr)
    monkeypatch.setattr(bi, "_pool_managers", {})
    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_current_session_id", lambda: "sess-b")
    assert mgr.start("scope-y", "sess-y")["status"] == "active"
    from vaf.tools.browser_agent import BrowserAgentTool
    return BrowserAgentTool()


class _BrowsePhaseReached(RuntimeError):
    pass


def test_the_runs_watch_grant_is_minted_after_its_handover(real_run, mgr, monkeypatch):
    """Measured before the fix: the grant was minted right after the concurrency
    gate, so the run's own watch socket streamed the evicted person's page (and,
    across processes, another user's page check) for as long as the handover took.
    MUTATION: call `agent_stream_started` in `run()` before the run's loop (red)."""
    seen = {}
    real_hand = bi.hand_jar_to_run

    def hand(*a, **kw):
        seen["at_handover"] = mgr._agent_stream
        return real_hand(*a, **kw)

    def browse_phase(user_scope_id=None, container_name=None):
        stream = mgr._agent_stream
        seen["at_browse"] = stream.session_id if stream is not None else None
        raise _BrowsePhaseReached("the test stops the run here")

    monkeypatch.setattr(bi, "hand_jar_to_run", hand)
    monkeypatch.setattr(bi, "sync_workspace_for_run", browse_phase)
    out = real_run.run(task="read the page", user_scope_id="scope-b")
    assert "_BrowsePhaseReached" in out, out
    assert seen["at_handover"] is None, \
        "the run's watch grant existed while the browser still held the previous holder"
    assert seen["at_browse"] == "sess-b"
    assert mgr._agent_stream is None            # and it died with the run


def test_a_refused_handover_mints_no_watch_grant(real_run, mgr, monkeypatch):
    """The cross-user handover cannot be made safe, so the run is refused - and no
    window may watch a browser that still holds the previous user's state.
    MUTATION: as above (red)."""
    grants = []
    monkeypatch.setattr(bi, "verified_profile_wipe", lambda name, cdp_base="": False)
    monkeypatch.setattr(bi, "agent_stream_started", lambda *a, **kw: grants.append(a))
    out = real_run.run(task="read the page", user_scope_id="scope-b")
    assert "could not be cleaned" in out, out
    assert grants == []


def test_the_window_names_a_running_transfer_in_every_language():
    """A start refused while the previous holder's files are still moving answers
    busy/transfer_running, and the window says exactly that, in every locale, not
    "another user is driving" and not the failed-wipe text. MUTATION: drop the
    window's transfer_running branch (red); drop the key from a locale (red)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    src = (root / "vaf" / "core" / "browser_interactive.py").read_text(encoding="utf-8")
    assert 'lease_state("busy", "transfer_running")' in src
    window = (root / "web" / "components" / "SubAgentWindow.tsx").read_text(encoding="utf-8")
    assert "interactive.reason === 'transfer_running'" in window
    assert "tMain('browserTransferRunning')" in window
    for locale in ("en", "de", "tr", "zh", "ja", "ko", "th"):
        catalog = json.loads((root / "web" / "messages" / f"{locale}.json").read_bytes())
        assert catalog["main"].get("browserTransferRunning", "").strip(), locale


def test_a_refused_start_never_releases_an_entry_whose_release_is_waiting(mgr, monkeypatch):
    """The two waits as they really relate: a change of hands gives up after
    HANDOVER_WAIT_S, well before a release stops waiting (TRANSFER_DRAIN_S). A start
    of this process that gives up in that window claims the entry A's release is
    still waiting with (one lease entry per process) and is refused; on its way
    out it must not give that entry up, or another process purges and wipes under
    A's transfer. The entry is marked as held back BEFORE the release waits, and
    only the last transfer gives it up. MUTATION: mark it only after the wait (red)."""
    _no_ipc_tasks(monkeypatch)
    box = _SharedContainer(monkeypatch)
    monkeypatch.setattr(mgr, "HANDOVER_WAIT_S", 0.1)
    monkeypatch.setattr(mgr, "TRANSFER_DRAIN_S", 2.0)
    assert mgr.start("scope-a", "sess-a", save=False)["status"] == "active"
    mgr._lease.stream_connections = 1
    box.slow_sync_for = "scope-a"
    janitor = _one_janitor_tick(mgr, monkeypatch)
    assert box.entered.wait(5)
    closer = threading.Thread(target=lambda: mgr.stop("user", requester_scope="scope-a"))
    closer.start()
    closer.join(0.2)
    assert closer.is_alive(), "A's release did not wait for the transfer"
    refused = mgr.start("scope-b", "sess-b", save=False)        # gives up after 0.1 s
    assert (refused["status"], refused["reason"]) == ("busy", "transfer_running"), refused
    assert closer.is_alive(), "the test ran past A's release wait"
    token, _other = _claim_as_another_process("scope-c")
    assert token is None, "the refused start released the entry A's release waits with"
    box.release.set()
    closer.join(10)
    janitor.join(10)
    token, other = _claim_as_another_process("scope-c")
    assert token is not None, other                              # released once, at the end
    from vaf.core import browser_jar
    browser_jar.record_for("vaf-browser").release(token)
    assert mgr._release_when_drained == []


# -- a handover whose run has ended stops waiting ------------------------------
# The run's handover runs in an executor thread a Stop does not wait for. The run
# arms bounded_run.cancel_when with its own end around it; every wait inside then
# ends within about 0.1 s. Each test pins one wait, what the cut leaves behind
# (no claim, owner record untouched, nothing wiped), and that the next holder of
# another scope still wipes first.

def _owned_by_scope_a(mgr):
    """A finished run of scope-a: the record names scope-a as the profile's owner."""
    from vaf.core import browser_jar
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-a")
    mgr.agent_run_ended()
    instance = browser_jar.container_instance("vaf-browser")
    assert browser_jar.record_for("vaf-browser").owner_is("scope-a", instance)
    return instance


def _stopped_handover(mgr, stop_after_s=0.3):
    """scope-b's run starts its handover in a thread, armed with its own end, and
    ends after `stop_after_s`. Returns (seconds the thread stayed after the end,
    the exception it raised)."""
    from vaf.core.bounded_run import cancel_when
    run = mgr.stop_for_agent_run()
    ended = threading.Event()
    box = {}

    def _handover():
        try:
            with cancel_when(ended.is_set):
                mgr.hand_jar_to_run(user_scope_id="scope-b", run=run)
        except BaseException as e:  # noqa: BLE001 - asserted by the caller
            box["error"] = e
        box["left"] = time.monotonic()

    t = threading.Thread(target=_handover, daemon=True)
    t.start()
    time.sleep(stop_after_s)
    ended.set()
    stop = time.monotonic()
    t.join(2.0)
    assert not t.is_alive(), "the stopped run's handover thread is still waiting"
    mgr.agent_run_ended(run=run)
    return box["left"] - stop, box.get("error")


def _cut_left_nothing_and_the_next_holder_wipes(mgr, instance, wipes_before):
    from vaf.core import browser_jar
    assert mgr._handover_mutex.acquire(timeout=0.5), "the stopped handover still holds the mutex"
    mgr._handover_mutex.release()
    assert len(mgr._test_wipes) == wipes_before, "the stopped handover wiped"
    assert browser_jar.record_for("vaf-browser").owner_is("scope-a", instance), \
        "the stopped handover changed the owner record"
    token, other = _claim_as_another_process("scope-x")
    assert token is not None, f"the stopped handover left a claim in the record: {other}"
    browser_jar.record_for("vaf-browser").release(token)
    # The next holder of another scope still goes through the verified wipe first.
    cookies_before = len(mgr._test_cookie_calls)
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-c")
    mgr.agent_run_ended()
    assert len(mgr._test_wipes) == wipes_before + 1
    assert "clear_cookies" in [op for op, _ in mgr._test_cookie_calls[cookies_before:]]
    assert browser_jar.record_for("vaf-browser").owner_is("scope-c", instance)


def test_a_stopped_handover_leaves_the_probe_wait_without_a_claim(mgr, monkeypatch):
    """MUTATION: drop the cancel check from the wait loop of `_claim_shared` (the
    thread waits out the probe, 60 s, holding the mutex). MUTATION: drop the
    caller's `token is None and cancel_requested()` branch (the stop reads as
    "held elsewhere")."""
    from vaf.core import browser_jar
    _no_ipc_tasks(monkeypatch)
    instance = _owned_by_scope_a(mgr)
    wipes = len(mgr._test_wipes)
    probe, _ = _claim_as_another_process("scope-p", browser_jar.KIND_PROBE)
    assert probe is not None
    try:
        stayed, error = _stopped_handover(mgr)
    finally:
        browser_jar.record_for("vaf-browser").release(probe)
    assert stayed < 0.5, f"the handover sat in the probe wait {stayed:.2f} s after its run ended"
    assert isinstance(error, bi.BrowserHandoverError) and "ended" in str(error), error
    _cut_left_nothing_and_the_next_holder_wipes(mgr, instance, wipes)


def test_a_stopped_handover_stops_waiting_for_the_previous_holders_transfer(mgr, monkeypatch):
    """MUTATION: drop the cancel check from `_transfers_drained` (the thread waits
    the full HANDOVER_WAIT_S, 30 s)."""
    _no_ipc_tasks(monkeypatch)
    instance = _owned_by_scope_a(mgr)
    wipes = len(mgr._test_wipes)
    with mgr._lock:
        mgr._xfers += 1           # the previous holder's file transfer, still running
    try:
        stayed, error = _stopped_handover(mgr)
    finally:
        mgr._transfer_done()
    assert stayed < 0.5, f"the handover waited for the transfer {stayed:.2f} s after its run ended"
    assert isinstance(error, bi.BrowserHandoverError), error
    _cut_left_nothing_and_the_next_holder_wipes(mgr, instance, wipes)


def test_a_stopped_handover_does_not_queue_for_the_mutex(mgr, monkeypatch):
    """MUTATION: acquire the handover mutex with a plain blocking `with` again (the
    thread queues for the holder's whole turn)."""
    _no_ipc_tasks(monkeypatch)
    instance = _owned_by_scope_a(mgr)
    wipes = len(mgr._test_wipes)
    release = threading.Event()

    def _another_handover():
        with mgr._handover_mutex:
            release.wait(5.0)

    holder = threading.Thread(target=_another_handover, daemon=True)
    holder.start()
    time.sleep(0.05)
    try:
        stayed, error = _stopped_handover(mgr)
    finally:
        release.set()
        holder.join(5.0)
    assert stayed < 0.5, f"the handover queued for the mutex {stayed:.2f} s after its run ended"
    assert isinstance(error, bi.BrowserHandoverError), error
    _cut_left_nothing_and_the_next_holder_wipes(mgr, instance, wipes)


def test_a_handover_whose_run_already_ended_starts_nothing(mgr, monkeypatch):
    """The run's own end signal decides: the run's ticket is still live here
    (nothing ended it), only the run's end signal is set.
    MUTATION: drop the cancel check on entry of `_handover_unless_cancelled`."""
    from vaf.core.bounded_run import cancel_when
    _no_ipc_tasks(monkeypatch)
    instance = _owned_by_scope_a(mgr)
    wipes = len(mgr._test_wipes)
    run = mgr.stop_for_agent_run()
    with cancel_when(lambda: True):
        with pytest.raises(bi.BrowserHandoverError):
            mgr.hand_jar_to_run(user_scope_id="scope-b", run=run)
    mgr.agent_run_ended(run=run)
    _cut_left_nothing_and_the_next_holder_wipes(mgr, instance, wipes)


# The real resolver, taken before the `mgr` fixture replaces it with a stub.
_real_resolve_cdp_ws_url = bi.resolve_cdp_ws_url


def _cross_user_handover_events(mgr, monkeypatch, *, wipe_confirms, clear_cookies):
    """scope-b's run hands the browser over from scope-a inside a cancel scope that is
    set the moment the wipe starts (the run ends during the user change). Returns the
    security events as (kind, detail)."""
    from vaf.core.bounded_run import cancel_when
    _no_ipc_tasks(monkeypatch)
    _owned_by_scope_a(mgr)
    events = []
    import vaf.core.security_events as se
    monkeypatch.setattr(se, "log_security_event",
                        lambda kind, **kw: events.append((kind, kw.get("detail"))))
    ended = threading.Event()

    def _wipe(name, cdp_base=""):
        ended.set()
        return wipe_confirms

    monkeypatch.setattr(bi, "verified_profile_wipe", _wipe)
    monkeypatch.setattr(bi, "_cookie_op", clear_cookies)
    run = mgr.stop_for_agent_run()
    with cancel_when(ended.is_set):
        with pytest.raises(bi.BrowserHandoverError):
            mgr.hand_jar_to_run(user_scope_id="scope-b", run=run)
    mgr.agent_run_ended(run=run)
    return events


def test_a_cross_user_handover_whose_run_ended_says_so_in_the_security_log(mgr, monkeypatch):
    """The refusal stays a security event, but its detail names the run's end instead of
    a browser failure. The cookie clear waits for DevTools through the real resolver,
    which gives up with CdpWaitAbandoned, without a dial, because the run has ended.
    MUTATION: log `str(e)` as the detail again. MUTATION: let resolve_cdp_ws_url raise
    a plain RuntimeError again (the ended run can no longer be told from a failure)."""
    def _clear_cookies_over_devtools(base, op, cookies=None):
        _real_resolve_cdp_ws_url(base)

    events = _cross_user_handover_events(mgr, monkeypatch, wipe_confirms=True,
                                         clear_cookies=_clear_cookies_over_devtools)
    assert events == [("browser_handover_failed", bi._HANDOVER_ENDED_DETAIL)], events
    assert bi._HANDOVER_ENDED_DETAIL.startswith("the run ended during the user change")


def test_a_real_failure_keeps_its_cause_when_the_run_ends_at_the_same_time(mgr, monkeypatch):
    """The wipe is not confirmed while the run's end arrives (the marker poll cannot be
    cut): the security event must carry the real failure, not the run's end.
    MUTATION: choose the detail by the run's cancel flag (`cancel_requested()`)."""
    events = _cross_user_handover_events(mgr, monkeypatch, wipe_confirms=False,
                                         clear_cookies=lambda *a, **k: None)
    assert events == [("browser_handover_failed", "profile wipe not confirmed")], events


def test_a_run_that_ends_during_the_wipes_readiness_wait_is_an_unconfirmed_wipe(mgr, monkeypatch):
    """Pins a deliberate choice. The verified wipe is never cut or special-cased: a run
    that ends while the wipe waits for the relaunched browser makes the wipe report
    "not confirmed", fail-closed, and the security event says so ("profile wipe not
    confirmed"), not "the run ended". The owner record stays cleared, so the next
    holder of another account wipes first. Real verified_profile_wipe (its docker seam
    scripted) and the real resolver, which gives up without a dial.
    MUTATION: re-raise CdpWaitAbandoned from the wipe's readiness wait."""
    from vaf.core import browser_jar
    from vaf.core.bounded_run import cancel_when
    _no_ipc_tasks(monkeypatch)
    instance = _owned_by_scope_a(mgr)
    recording_wipe = bi.verified_profile_wipe
    events = []
    import vaf.core.security_events as se
    monkeypatch.setattr(se, "log_security_event",
                        lambda kind, **kw: events.append((kind, kw.get("detail"))))
    ended = threading.Event()

    class _EndsAtConfirmation(_WipeExecScript):
        def __call__(self, name, cmd, as_root=False, timeout=20):
            rc = super().__call__(name, cmd, as_root=as_root, timeout=timeout)
            if "test ! -f" in cmd and rc == 0:
                ended.set()          # the run ends while the relaunch is awaited
            return rc

    monkeypatch.setattr(bi, "_wipe_exec", _EndsAtConfirmation())
    monkeypatch.setattr(bi, "verified_profile_wipe", bi._real_verified_profile_wipe)
    monkeypatch.setattr(bi, "resolve_cdp_ws_url", _real_resolve_cdp_ws_url)
    run = mgr.stop_for_agent_run()
    with cancel_when(ended.is_set):
        with pytest.raises(bi.BrowserHandoverError, match="profile wipe not confirmed"):
            mgr.hand_jar_to_run(user_scope_id="scope-b", run=run)
    mgr.agent_run_ended(run=run)
    assert ended.is_set(), "the run's end never landed in the readiness wait"
    assert events == [("browser_handover_failed", "profile wipe not confirmed")], events
    assert not browser_jar.record_for("vaf-browser").owner_is("scope-b", instance)
    assert not browser_jar.record_for("vaf-browser").owner_is("scope-a", instance)
    # The next holder of another account still goes through the wipe first.
    monkeypatch.setattr(bi, "verified_profile_wipe", recording_wipe)
    wipes = len(mgr._test_wipes)
    mgr.stop_for_agent_run()
    mgr.hand_jar_to_run(user_scope_id="scope-c")
    mgr.agent_run_ended()
    assert len(mgr._test_wipes) == wipes + 1
    assert browser_jar.record_for("vaf-browser").owner_is("scope-c", instance)
