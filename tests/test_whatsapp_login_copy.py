# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The copy of a WhatsApp login from before Baileys 7 (`whatsapp_auth.keep_login_copy`).

The first connection of Baileys 7 moves the login on, and Baileys 6 cannot read the result
(measured with the real packages on synthetic keys). So the folder is copied before the first
Node starts on it, WhatsApp does not start when that fails, and the copy goes as soon as it is
no way back any more, or when the login itself goes.

Fake processes, a scratch APP_DIR, a synthetic login. No Node, no keyring, no real store.
"""
import errno
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from fake_clock import only_on_thread
from vaf.api import whatsapp_bridge as wa
from vaf.api import whatsapp_routes as routes
from vaf.core import node_runtime, secure_store, whatsapp_auth
from vaf.core.config import Config
from vaf.core.platform import Platform

ALICE_SCOPE = "ab12cd34-0000-4000-8000-000000000001"
_FILES = {
    "creds.json": json.dumps({"me": {"id": "491700000099:7@s.whatsapp.net"}}),
    "session-491700000001.0.json": '{"n": 1}',
    "pre-key-7.json": '{"n": 2}',
}
_ME = "491700000099:7@s.whatsapp.net"
_MARK_FILE = "vaf-connected-7.json"
_MARK = {_MARK_FILE: json.dumps({"format": "waconnected-1-5b33ae", "me": _ME})}
posix_only = pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")


class FakeNode:
    """A Node double; `Popen` notes what lay beside the login when it was started."""
    started: list = []
    lines: list = []

    def __init__(self, cmd, **kwargs):
        login = Path(cmd[cmd.index("--auth-dir") + 1])
        FakeNode.started.append(_read(login.with_name("whatsapp.before-7")))
        self.stdout = [json.dumps(line) + "\n" for line in FakeNode.lines]
        self.stderr, self.pid, self.returncode = [], 4711, None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode


def _read(folder: Path):
    """{name: text} of a folder, or None when it is not there."""
    return {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()} if folder.is_dir() else None


@pytest.fixture
def login(monkeypatch, tmp_path):
    """Alice's linked login as Baileys 6 left it."""
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: default))
    for name in ("_processes", "_scope_by_user", "_connection_status", "_self_phone"):
        monkeypatch.setattr(wa, name, {})
    monkeypatch.setattr(wa, "_spawned_nodes", [])
    monkeypatch.setattr(wa, "_start_refusal", "")
    monkeypatch.setattr(wa, "_account_refusals", {})
    monkeypatch.setattr(wa, "_node_path", lambda: "node")
    for name in ("_qr_state", "_qr_procs", "_qr_flows"):
        monkeypatch.setattr(routes, name, {})
    monkeypatch.setattr(node_runtime, "child_env", lambda node, **k: {})
    monkeypatch.setattr(subprocess, "Popen", FakeNode)
    monkeypatch.setattr(FakeNode, "started", [])
    monkeypatch.setattr(FakeNode, "lines", [])
    return _make_login(tmp_path / "app" / "users" / "alice" / "whatsapp")


def _make_login(folder: Path) -> Path:
    folder.mkdir(parents=True)
    for name, text in _FILES.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def _copy(login: Path) -> Path:
    return login.with_name("whatsapp.before-7")


def _partial(login: Path) -> Path:
    return login.with_name("whatsapp.before-7.partial")


def _write(folder: Path, files: dict) -> None:
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")


def _spawn(login: Path):
    return wa.spawn_node_bridge("node", Path("wa-bridge.js"), login)


def _link_flow(monkeypatch):
    monkeypatch.setattr(wa, "ensure_bridge_deps", lambda *a, **k: (True, ""))
    from vaf.core import revocation
    monkeypatch.setattr(revocation, "account_stands", lambda scope: True)
    flow = object()
    key = wa._scope_key(ALICE_SCOPE)
    routes._qr_flows[key] = flow
    routes._run_qr_login("alice", ALICE_SCOPE, flow)
    return routes._qr_state[key]


def test_the_copy_is_whole_before_node_starts(login):
    """MUTATION: copy after `Popen` - Node started without a copy, red."""
    _spawn(login)
    assert FakeNode.started == [_FILES]
    assert _read(_copy(login)) == _read(login) == _FILES
    assert not _partial(login).exists()


@posix_only
def test_the_copy_is_as_protected_as_the_login(login, monkeypatch):
    """The folder is closed before the first key is in it, whatever the umask and the files'
    old modes. MUTATION: make the folder without a mode, or skip `harden_auth_dir` - red."""
    os.chmod(login, 0o755)
    (login / "pre-key-7.json").chmod(0o644)
    outside = login.parent / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    outside.chmod(0o644)
    (login / "linked.json").symlink_to(outside)
    seen = []
    real = shutil.copytree

    def copytree(src, dst, **kwargs):
        seen.append(os.stat(dst).st_mode & 0o777)
        return real(src, dst, **kwargs)
    monkeypatch.setattr(shutil, "copytree", copytree)
    old = os.umask(0o000)
    try:
        assert whatsapp_auth.keep_login_copy(login)
    finally:
        os.umask(old)
    copy = _copy(login)
    assert seen == [0o700] and copy.stat().st_mode & 0o777 == 0o700
    assert {(copy / n).stat().st_mode & 0o777 for n in _FILES} == {0o600}
    assert (copy / "linked.json").is_symlink(), "a link is copied as a link, never its target"
    assert outside.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("case", ["not linked", "no creds", "used by Baileys 7", "copy exists",
                                  "a copy nobody can place"])
def test_when_no_copy_is_made(login, case):
    """A copy of this login stays as it is, also when the login has changed since. MUTATION: drop
    one of the conditions - its row is red."""
    earlier = None
    if case == "not linked":
        (login / "creds.json").write_text("{}", encoding="utf-8")
    elif case == "no creds":
        (login / "creds.json").unlink()
    elif case == "used by Baileys 7":
        _write(login, _MARK)
    else:
        earlier = {"creds.json": _FILES["creds.json"] if case == "copy exists" else "{", "old.json": "1"}
        _copy(login).mkdir()
        _write(_copy(login), earlier)
    _spawn(login)
    assert FakeNode.started == [earlier] and _read(_copy(login)) == earlier


def test_the_copy_of_another_login_is_replaced(login, monkeypatch):
    """The account was linked anew under an older VAF: going back to the earlier login helps
    nobody. MUTATION: any copy that is there stays - red; remove it before the new one is whole
    - the refused copy leaves none, red."""
    other = {"creds.json": json.dumps({"me": {"id": "491700000088:3@s.whatsapp.net"}}), "old.json": "1"}
    _copy(login).mkdir()
    _write(_copy(login), other)
    with monkeypatch.context() as m:
        m.setattr(shutil, "copy2", _full_disk)
        with pytest.raises(whatsapp_auth.LoginCopyFailed):
            _spawn(login)
    assert _read(_copy(login)) == other
    _spawn(login)
    assert FakeNode.started == [_FILES] and _read(_copy(login)) == _FILES


@pytest.mark.parametrize("record", [
    {"format": "waconnected-1-5b33ae", "me": "491700000088:3@s.whatsapp.net"},
    {"me": _ME}, {"format": "waconnected-2-000000", "me": _ME}, _ME, [_ME], None],
    ids=["another login", "no format tag", "another format tag", "a bare id", "a list", "null"])
def test_a_record_that_does_not_name_this_login_in_its_format_does_not_count(login, record):
    """MUTATION: take any record; ignore the login it names; ignore the format tag - red."""
    _write(login, {_MARK_FILE: json.dumps(record)})
    _spawn(login)
    assert _copy(login).is_dir()


def test_what_an_interrupted_copy_left_does_not_end_up_in_the_next(login):
    """MUTATION: copy into the leftover - its file is in the copy, red."""
    _partial(login).mkdir()
    (_partial(login) / "half.json").write_text("{", encoding="utf-8")
    _spawn(login)
    assert _read(_copy(login)) == _FILES and not _partial(login).exists()


def test_a_folder_in_use_is_not_copied(login):
    """A running Node writes to it. MUTATION: copy before `_login_taken` - red."""
    running = _spawn(login)
    shutil.rmtree(_copy(login))
    with pytest.raises(wa.LoginInUse):
        _spawn(login)
    assert not _copy(login).exists() and running.poll() is None


def _full_disk(src, dst, **k):
    raise OSError(errno.ENOSPC, "No space left on device", str(dst))


@pytest.mark.parametrize("at", ["copy2", "rename"])
def test_without_the_copy_whatsapp_does_not_start_and_says_why(login, monkeypatch, at):
    """MUTATION: log the failure and go on - Node starts, red; keep the unfinished copy - red;
    describe what `copytree` raises (a list of texts) instead of the file's error - "copy2" red."""
    monkeypatch.setattr(shutil if at == "copy2" else os, at, _full_disk)
    assert wa._run_user_process("alice", login) is None
    reason = wa.start_refusal("alice")
    assert "could not make a copy of the login" in reason and os.strerror(errno.ENOSPC) in reason
    assert str(login) not in reason
    assert FakeNode.started == [] and _read(login) == _FILES
    assert not _copy(login).exists() and not _partial(login).exists()
    # The QR screen shows the same sentence.
    assert _link_flow(monkeypatch)["error"] == reason and FakeNode.started == []


def test_the_rename_waits_out_a_scanner_on_windows(login, monkeypatch):
    """Windows refuses to rename a folder while a scanner reads a file in it. MUTATION: a bare
    os.rename - red."""
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda s: None))
    real, tries = os.rename, []

    def rename(src, dst):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "The process cannot access the file", str(src))
        return real(src, dst)
    monkeypatch.setattr(os, "rename", rename)
    assert whatsapp_auth.keep_login_copy(login)
    assert len(tries) == 3 and _read(_copy(login)) == _FILES


# -- the copy goes ------------------------------------------------------------------------------

def _both(login: Path) -> list:
    assert whatsapp_auth.keep_login_copy(login)
    _partial(login).mkdir()
    return [_copy(login), _partial(login)]


def test_it_goes_when_whatsapp_is_connected(login):
    """The login is marked first. MUTATION: no `note_connected` in the dispatcher - red."""
    paths = _both(login)
    wa._dispatch_bridge_event("alice", ALICE_SCOPE, "connected", {"selfJid": "491700000099:7@s.whatsapp.net"})
    assert not any(p.exists() for p in paths) and _read(login) == {**_FILES, **_MARK}
    assert wa._connection_status["alice"] is True


def test_it_goes_when_the_link_flow_connected(login, monkeypatch):
    """MUTATION: no `note_connected` in the QR flow - red."""
    monkeypatch.setattr(FakeNode, "lines", [{"type": "connected", "selfJid": "491700000099:7@s.whatsapp.net"}])
    assert _link_flow(monkeypatch)["connected"] is True
    assert FakeNode.started == [_FILES], "it was there while the link Node started"
    assert not _copy(login).exists() and _read(login) == {**_FILES, **_MARK}


@pytest.mark.parametrize("lane", ["the bridge", "the link flow"])
@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOSPC])
def test_a_login_that_cannot_be_marked_is_connected_all_the_same(login, monkeypatch, caplog, lane, code):
    """The bridge handles the whole event, the link flow ends its Node and says connected.
    MUTATION: let the OSError out of `note_connected` - red."""
    def refuse(*a, **k):
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(secure_store, "atomic_write_bytes", refuse)
    if lane == "the bridge":
        paths = _both(login)
        wa._dispatch_bridge_event("alice", ALICE_SCOPE, "connected", {"selfJid": _ME})
        assert wa._connection_status["alice"] is True and wa._self_phone["alice"] == "+491700000099"
        assert not any(p.exists() for p in paths)
    else:
        monkeypatch.setattr(FakeNode, "lines", [{"type": "connected", "selfJid": _ME}])
        state = _link_flow(monkeypatch)
        assert state["connected"] is True and not state.get("error")
        assert [p.returncode for p in wa._spawned_nodes] == [-15] and not wa.login_in_use(login)
        assert not _copy(login).exists()
    assert "could not record" in caplog.text and _read(login) == _FILES


def test_it_goes_with_the_login(login):
    """Reset and account deletion. MUTATION: no `drop_login_copy` in `remove_login` - red."""
    paths = _both(login)
    assert whatsapp_auth.remove_login("alice") is True
    assert not any(p.exists() for p in [login, *paths])


@pytest.mark.parametrize("left", ["login and copy", "copy only"])
def test_a_new_account_of_that_name_inherits_no_copy(login, left):
    """MUTATION: remove the copies beside a login only - "copy only" is red; none - both red."""
    paths = _both(login)
    if left == "copy only":
        shutil.rmtree(login)
    moved = whatsapp_auth.set_aside_login_in(login.parent)
    assert (moved is not None) == (left == "login and copy")
    assert not any(p.exists() for p in paths)


@pytest.mark.parametrize("state, stays", [("connected", False), ("not connected", True), ("login gone", False)])
def test_the_next_start_removes_it_when_it_is_no_way_back(login, state, stays):
    """VAF ended before the removal, or an older VAF's reset removed the login only. Baileys 7
    stores its LID pairs while it still logs in, so they are no sign of a connection. MUTATION:
    drop one of the two conditions - its row is red; none - "not connected" is red; go by the
    `lid-mapping` files again - "not connected" is red."""
    paths = _both(login)
    _write(login, {"lid-mapping-491700000099.json": '"123456789012345"'})
    if state == "connected":
        _write(login, _MARK)
    elif state == "login gone":
        shutil.rmtree(login)
    whatsapp_auth.harden_linked_auth_dirs()
    assert [p.exists() for p in paths] == [stays] * 2


def test_a_copy_that_cannot_be_removed_stops_nothing_but_is_told(login, monkeypatch, caplog):
    """The connection stands; a deletion of the login is not reported as done. MUTATION: let
    the OSError out of `drop_login_copy` - red; ignore its answer in `remove_login` - red."""
    from vaf.core import verified_download
    copy = _both(login)[0]
    real = verified_download.remove_tree_or_link

    def remove(path):
        if path == os.fspath(copy):
            raise PermissionError(13, "Permission denied", path)
        real(path)
    monkeypatch.setattr(verified_download, "remove_tree_or_link", remove)
    wa._dispatch_bridge_event("alice", ALICE_SCOPE, "connected", {})
    assert wa._connection_status["alice"] is True and "could not be removed" in caplog.text
    assert whatsapp_auth.remove_login("alice") is False and not login.exists()


@posix_only
def test_a_link_in_its_place_is_unlinked_never_followed(login):
    elsewhere = _make_login(login.parent.parent / "bob" / "whatsapp")
    _copy(login).symlink_to(elsewhere, target_is_directory=True)
    _spawn(login)
    assert _copy(login).is_symlink(), "something is there: not overwritten"
    assert whatsapp_auth.drop_login_copy(login)
    assert not os.path.lexists(_copy(login)) and _read(elsewhere) == _FILES
