# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Deleting a deleted account's data for good (vaf/core/account_data.py).

THE RULE: every store that has something of the account loses it, nothing of anybody else changes
by one byte, and what could not be removed is named and tried again. `FILL` puts something into
every store the list in vaf/core/data_stores.py says an account has entries in, so a store that
is added without a remover fails here.

The scratch home, the keyring and the routes are the ones of tests/test_account_end.py; Docker is
a dictionary, the memory database a list. Nothing here may start with a root outside tmp_path.
"""
import asyncio
import contextlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import uuid
from types import SimpleNamespace

import pytest

from test_account_end import (Crash, _edit_config, _fill, _no_keyring,  # noqa: F401
                              _save_chat, world)
from vaf.auth import user_admin
from vaf.core import (account_data, account_end, containers, data_files, data_stores,
                      revocation, subagent_ipc, thinking_notes, tool_dispatch)
from vaf.core.a2a.room import (Room, conversation_key, derive_peer_id, participant_key)
from vaf.core.config import Config
from vaf.core.platform import Platform
from vaf.memory import rag, tag_links

OWNER = "ab12cd34-0000-4000-8000-0000000000aa"         # the machine owner's scope in `world`
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a link needs a privilege on Windows")


class Docker:
    """Containers and volumes by name, with the exit codes and words of the real client (what is
    refused or not there is no 0). `down`: the daemon does not answer."""

    def __init__(self):
        self.containers, self.volumes, self.down, self.missing = {}, set(), False, False
        self.keeps = set()                      # volumes and containers it refuses to remove
        self.owners = {}                        # the owner label of a volume

    def __call__(self, args, timeout=60, **_kw):
        if self.missing:
            raise FileNotFoundError("docker")
        if self.down:
            return self._answer(1, err="Cannot connect to the Docker daemon")
        verb, name = args[0], args[-1]
        if verb == "ps":
            wanted = next((a.split("owner=")[1] for a in args if "owner=" in a), None)
            return self._answer(0, "\n".join(
                "\t".join((n, c.get("state", "running"), c["id"], c["owner"], "project", "none"))
                for n, c in self.containers.items() if c.get("owner") and c["owner"] == wanted))
        if verb == "inspect":
            return self._answer(0, self.containers[args[1]].get("state", "running")) \
                if args[1] in self.containers \
                else self._answer(1, err="Error: No such object")
        if name in self.keeps and "rm" in args[:2]:
            return self._answer(1, err=f"Error response from daemon: remove {name}: in use")
        if verb == "rm":
            there = self.containers.pop(name, None) is not None
            return self._answer(0) if there else self._answer(1, err="Error: No such container")
        if args[:2] == ["volume", "rm"]:        # `-f` answers 0 for one that is not there
            there = name in self.volumes
            self.volumes.discard(name)
            return self._answer(0) if there or "-f" in args \
                else self._answer(1, err="Error: no such volume")
        if args[:2] == ["volume", "ls"]:
            wanted = next(a.split("owner=")[1] for a in args if "owner=" in a)
            return self._answer(0, "\n".join(v for v in sorted(self.volumes)
                                             if self.owners.get(v) == wanted))
        if args[:2] == ["network", "rm"]:
            return self._answer(1, err="Error response from daemon: network not found")
        if args[:2] == ["volume", "inspect"]:
            return self._answer(0, "[]") if name in self.volumes \
                else self._answer(1, err="Error: no such volume")
        raise AssertionError(f"not expected of docker: {args}")

    @staticmethod
    def _answer(code, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)


@pytest.fixture
def house(world, monkeypatch, tmp_path):                                        # noqa: F811
    """`world` with everything a deletion for good reaches beyond files."""
    for name, root in data_stores.roots().items():
        assert str(root).startswith(str(tmp_path)), f"{name} lies outside the scratch folder"
    monkeypatch.setattr(subagent_ipc, "_ipc_instance", None)
    from vaf.core import browser_pool, environments, log_helper, main_persistence
    log_helper.set_log_scope("")                # an earlier test can have left its account bound
    monkeypatch.setattr(main_persistence, "store_dir", lambda: world.vaf / "main")
    monkeypatch.setattr(environments, "_manager", environments.EnvironmentManager())
    monkeypatch.setattr(browser_pool, "_pool", browser_pool.BrowserPool(), raising=False)
    world.docker = Docker()
    monkeypatch.setattr(containers, "docker", world.docker)
    world.memories, world.memories_down = [], False

    async def forget(scope):
        if world.memories_down:
            raise ConnectionRefusedError("the database does not answer")
        before = len(world.memories)
        world.memories[:] = [m for m in world.memories if m != scope]
        return before - len(world.memories)
    monkeypatch.setattr(rag, "delete_account_memories", forget)
    return world


# ── something of an account in every store ────────────────────────────────────

def _file(rel, text="{mark} {scope}"):
    def fill(w, name, scope, root):
        path = root / rel.format(scope=scope, name=name, uid8=scope.replace("-", "")[:8])
        path.parent.mkdir(parents=True, exist_ok=True)
        data_files.write_bytes_atomic(path, text.format(mark=_mark(name), scope=scope).encode())
    return fill


def _by_scope_json(*names):
    def fill(w, name, scope, root):
        for file in names:
            path = root / file
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
            data[scope] = {"text": _mark(name)}
            path.write_text(json.dumps(data), encoding="utf-8")
    return fill


def _mark(name):
    return f"private-to-{name}-only"


def _notes(w, name, scope, root):
    thinking_notes.add_note(scope, _mark(name))


def _tags(w, name, scope, root):
    tag_links.add_link(_mark(name), "work", scope)


def _join(room, scope):
    key = participant_key("agent", scope)
    return room.join(display="somebody", scope_id=scope, participant_key=key,
                     peer_id=derive_peer_id(key, room.room_id))


def _rooms(w, name, scope, root):
    room = Room.create(owner_scope=scope, topic=_mark(name))
    me = _join(room, scope)
    room.ingest({"kind": "say", "body": {"text": _mark(name)}}, identity=me)
    folder = room.workspace_dir(create=True)
    (folder / "plan.md").write_text(_mark(name), encoding="utf-8")
    from vaf.core.main_persistence import MainPersistenceManager
    MainPersistenceManager(conversation=conversation_key(
        room.room_id, me.peer_id)).context_dir.joinpath("notes.md").write_text(_mark(name), "utf-8")
    w.rooms = {**getattr(w, "rooms", {}), name: room.room_id}


def _environment(w, name, scope, root):
    owner = containers.scope_hash(scope)
    folder = root / "environments"
    folder.mkdir(exist_ok=True)
    for env_id, runs in ((f"p-{name}", True), (f"q-{name}", False)):
        volume = f"vaf-env-vol-{env_id}"
        w.docker.volumes.add(volume)
        w.docker.owners[volume] = owner
        if runs:
            w.docker.containers[f"vaf-env-{env_id}"] = {"owner": owner, "id": env_id}
        (folder / f"{env_id}.json").write_text(json.dumps({
            "id": env_id, "kind": "project", "network": "none", "owner": owner,
            "container": f"vaf-env-{env_id}", "volume": volume, "note": _mark(name)}), "utf-8")


def _chats(w, name, scope, root):
    sid = f"cedar-{name}"
    _save_chat(sid, scope, name, _mark(name))
    archived = root / "sessions" / "archive" / scope
    for place in (archived / "maple.json", archived / "no-owner-2" / "maple.json"):
        place.parent.mkdir(parents=True, exist_ok=True)
        data_files.write_json_atomic(place, {
            "id": "maple", "messages": [{"role": "user", "content": _mark(name)}],
            "metadata": {} if "no-owner" in str(place) else {"user_scope_id": scope}})


def _deleted_chats(w, name, scope, root):
    for entry, sid in (("20270101T120000000000Z-3fa9c1", "birch"), ("20270102T120000000000Z-3fa9c2.gone", "elm")):
        place = root / "sessions" / "trash" / scope / entry / f"{sid}-{name}.json"
        place.parent.mkdir(parents=True, exist_ok=True)
        data_files.write_json_atomic(place, {
            "id": f"{sid}-{name}", "messages": [{"role": "user", "content": _mark(name)}],
            "metadata": {"user_scope_id": scope}})


def _queue(w, name, scope, root):
    ipc = subagent_ipc.get_ipc()
    task = ipc.create_task("librarian_agent", _mark(name), session_id=f"cedar-{name}")
    ipc.store_task_payload(task, _mark(name))
    ordered = ipc.create_task("librarian_agent", _mark(name))
    ipc.mark_automation([ordered], {"id": "a1", "name": "x", "user_scope_id": scope})
    paused = ipc._read_json(ipc.paused_workflows_file)
    ipc._write_json(ipc.paused_workflows_file, paused + [{
        "workflow_id": f"w-{name}", "user_scope_id": scope, "outputs": {"1": _mark(name)}}])
    from vaf.core.learn_ledger import LearnLedger
    LearnLedger(doc_tag=f"book-{name}", source_path=f"/books/{_mark(name)}.pdf", content_sha256="",
                user_scope_id=scope, session_id=f"cedar-{name}", total_pages=9, batch_pages=3,
                total_batches=3).save()


def _compaction(w, name, scope, root):
    path = root / "compaction_state.json"
    data = json.loads(path.read_text("utf-8")) if path.exists() else {}
    path.write_text(json.dumps({**data, f"cedar-{name}": 3}), "utf-8")


def _copies(w, name, scope, root):
    data_files.write_json_atomic(root / "context_archive" / f"context_{name}.json",
                                 {"chat": f"cedar-{name}", "history": [_mark(name)]})


def _by_name(w, name, scope, root):
    path = root / "users" / name / "note.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_mark(name), encoding="utf-8")


def _done_by_fill(w, name, scope, root):
    """tests/test_account_end.py `_fill` puts something here for the keys and lists."""


FILL = {
    ("app", "config.json"): _done_by_fill,
    ("app", "users"): _by_name,
    ("app", "users/*/whatsapp"): _done_by_fill,
    ("app", "users/*/whatsapp.previous-*"): _done_by_fill,
    ("app", "users/*/whatsapp.before-7*"): _done_by_fill,
    ("app", "users/*/whatsapp_avatars"): _done_by_fill,
    ("app", "user_profile_cache"): _file("user_profile_cache/{scope}.txt"),
    ("app", "tag_links.json"): _tags,
    ("app", "compaction_state.json"): _compaction,
    ("vaf", "sessions"): _chats,
    ("vaf", "sessions/trash"): _deleted_chats,
    ("vaf", "context_archive"): _copies,
    ("vaf", "handoff_bundles"): _file("handoff_bundles/{scope}/b.json"),
    ("vaf", "subagent_queue"): _queue,
    ("vaf", "automations"): _file("automations/{scope}/trash/a.json"),
    ("vaf", "automation_planner"): _file("automation_planner/{scope}/notes.json"),
    ("vaf", "reminders"): _file("reminders/{scope}.json"),
    ("vaf", "thinking_requests"): _file("thinking_requests/{scope}/requests.json"),
    ("vaf", "thinking_suggestions"): _file("thinking_suggestions/{scope}/s.json"),
    ("vaf", "thinking_mode_logs"): _file("thinking_mode_logs/{scope}/run.json"),
    ("vaf", "thinking_notes.db"): _done_by_fill,           # the place before the data folder's
    ("vaf", "a2a"): _rooms,
    ("vaf", "a2a/session"): _done_by_fill,
    ("vaf", "ssh"): _done_by_fill,
    ("vaf", "ftp"): _done_by_fill,
    ("vaf", "environments"): _environment,
    ("vaf", "app_link"): _done_by_fill,
    ("vaf", "browser_sessions"): _done_by_fill,
    ("vaf", "speaker_profiles"): _file("speaker_profiles/{scope}/voice.npy"),
    ("vaf", "speaker_confirm"): _file("speaker_confirm/{scope}.last"),
    ("vaf", "skills"): _done_by_fill,
    ("vaf", "autosuggest"): _file("autosuggest/{scope}.json"),
    ("vaf", "main"): _done_by_fill,                        # `_chats` and `_rooms`
    ("data", "*.enc"): _done_by_fill,
    ("data", "scopes"): _file("scopes/{scope}/mail.db"),
    ("data", "users"): _by_name,
    ("data", "users/*/cloud_sync"): _done_by_fill,
    ("data", "users/*/github_activity.json"): _done_by_fill,
    ("data", "workspaces"): _file("workspaces/{scope}/deep/note.md"),
    ("data", "spend"): _file("spend/{scope}.json.bak"),
    ("data", "notifications"): _file("notifications/{scope}.json"),
    ("data", "thinking_notes.db*"): _notes,
    ("data", "thinking_*.json"): _by_scope_json("thinking_mode_locks.json", "thinking_looked_at.json"),
    ("data", "last_interaction.json"): _by_scope_json("last_interaction.json"),
    ("data", "messaging_endpoints.json"): _done_by_fill,
    ("data", "custom_tools"): _done_by_fill,
    ("config", "trust"): _done_by_fill,
    ("projects", "*"): _file("{uid8}/report/deep/work.txt"),
}


def _everything(w, name, phone):
    scope = w.scope(name)
    _fill(w, name, scope, phone=phone)
    named = data_stores.roots()
    for (root, _pattern), fill in FILL.items():
        fill(w, name, scope, named[root])
    key = containers.scope_hash(scope)
    w.docker.volumes.add(f"vaf-browser-profile-{key}")
    w.docker.containers[f"vaf-browser-u-{key}"] = {}
    w.memories.append(scope)
    return scope


def _traces(w, *needles):
    """Every file or folder whose name or content still has one of the needles, the record of the
    ends and the logs left out. Read through the encrypted seam, so sealed files count."""
    found = set()
    for path in sorted(w.home.rglob("*")):
        rel = path.relative_to(w.home).as_posix()
        if "logs/" in rel + "/" and "thinking_mode_logs" not in rel or "ended_accounts" in rel:
            continue
        text = rel
        if path.is_file():
            try:
                text += data_files.read_bytes(path).decode("utf-8", "ignore")
            except Exception:                                             # noqa: BLE001
                text += path.read_bytes().decode("utf-8", "ignore")
        found |= {(rel, n) for n in needles if n.casefold() in text.casefold()}
    return found


def _needs_both_spellings(folder):
    """Skip where the file system takes "Alice" and "alice" for one name (macOS, Windows)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "PrObE").mkdir()
    one = (folder / "probe").exists()
    (folder / "PrObE").rmdir()
    if one:
        pytest.skip("this file system does not tell the two names apart")


def _delete(w, name, data="delete"):
    from vaf.api import user_routes
    dana = w.row("dana")
    answer = asyncio.run(user_routes.delete_user(str(w.row(name).id), data=data, name=name, admin={
        "user_id": str(dana.id), "username": "dana", "role": "admin",
        "user_scope_id": str(dana.user_scope_id)}))
    return answer if isinstance(answer, dict) else json.loads(answer.body)


def test_the_table_names_every_store():
    """MUTATION: add a store with entries of an account to `STORES` - red until it is filled here
    and removed there."""
    assert set(FILL) == {(s.root, s.pattern) for s in data_stores.STORES
                         if s.account not in ("none", "ages")}
    rows = {s.pattern for s in data_stores.STORES if s.account == "rows"}
    assert rows == {p for patterns in account_data.REMOVERS.values() for p in patterns}


def test_nothing_is_left(house):
    """MUTATIONS: leave out any one step of `remove_account_data`, any one of `_rows`, the
    `memories` of `_set_chats_aside`, or a row of `FILL`'s store in `_scope_entries` - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    needles = (scope, _mark("alice"), containers.scope_hash(scope), "cedar-alice",
               scope.replace("-", "")[:8])
    places = {rel for rel, _n in _traces(house, *needles)}
    for root, pattern in FILL:                  # the fill itself: every store has something
        if FILL[(root, pattern)] is not _done_by_fill and root != "projects":
            assert any(pattern.split("/")[0].split("*")[0] in p for p in places), pattern
    answer = _delete(house, "alice")
    assert answer["data"] == "deleted" and answer["left"] == [] and "kept_id" not in answer
    assert _traces(house, *needles) == set()
    assert not [p for p in house.home.rglob("*") if ".ended-" in p.name]
    assert house.memories == [] and not house.docker.volumes and not house.docker.containers
    assert account_end.ended_accounts() == []


def test_the_other_account_is_unchanged(house):
    """Bob and the machine owner keep every byte and every row. MUTATIONS: match a scope entry by a
    prefix (`startswith`), drop the owner check of a chat, a queue record or a room - red."""
    house.add("alice")
    bob = _everything(house, "bob", "4917000002")
    alice = _everything(house, "alice", "4917000001")
    # Names that begin like alice's scope, and the owner's entries.
    for rel in ("spend/{}0.json", "scopes/{}-old/mail.db", "spend/default.json"):
        path = house.data / rel.format(alice)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_mark("bob"), "utf-8")
    needles = (bob, _mark("bob"), containers.scope_hash(bob), "cedar-bob", _mark("olga"))
    _save_chat("cedar-olga", OWNER, "olga", _mark("olga"))
    # A room of an account nobody knows any more is nobody's to remove here.
    Room.create(owner_scope=str(uuid.uuid4()), topic=_mark("bob"))
    before = _traces(house, *needles)
    project = Platform.documents_dir() / "VAF_Projects" / bob[:8]
    hashes = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    assert _delete(house, "alice")["data"] == "deleted"
    assert _traces(house, *needles) == before
    assert {p: p.read_bytes() for p in hashes} == hashes
    assert house.memories == [bob]
    assert house.docker.volumes == {"vaf-env-vol-p-bob", "vaf-env-vol-q-bob",
                                    f"vaf-browser-profile-{containers.scope_hash(bob)}"}


def test_a_record_does_not_say_which_volume_goes(house):
    """A record is data from a file, a restored one among them; only the names VAF gives its id
    are removed. MUTATION: remove the volume the record names - red."""
    house.add("alice")
    _environment(house, "alice", house.scope("alice"), house.vaf)
    record = house.vaf / "environments" / "q-alice.json"
    record.write_text(json.dumps({**json.loads(record.read_text("utf-8")),
                                  "volume": "vaf-env-vol-q-bob"}), "utf-8")
    house.docker.volumes.add("vaf-env-vol-q-bob")
    assert _delete(house, "alice")["data"] == "deleted"
    assert house.docker.volumes == {"vaf-env-vol-q-bob"} and not record.exists()


def test_kept_data_can_go_later(house):
    """`delete_kept_data` removes what a deletion kept. MUTATION: let it only drop the entry - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    answer = _delete(house, "alice", data="keep")
    assert answer["data"] == "kept" and house.memories == [scope]
    assert _traces(house, _mark("alice"))
    report = asyncio.run(user_admin.delete_kept_data(answer["kept_id"], name="alice",
                                                      by="dana"))
    assert report == {"data": "deleted", "left": []}
    assert _traces(house, scope, _mark("alice"), "cedar-alice") == set()
    assert house.memories == [] and account_end.ended_accounts() == []
    detail = [f["detail"] for k, f in house.h.events if k == "account_deleted"][-1]
    assert detail == "deleted earlier, now data deleted for good, by dana"


def test_a_similar_name_is_free_again(house):
    """"al.ice" shares files with "alice" while alice's data is kept, and not any more once it is
    deleted. MUTATION: keep the entry after the removal - red."""
    house.add("alice")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    with pytest.raises(user_admin.UserAdminError):
        house.create("al.ice")
    account_end.delete_kept_data(kept)
    house.create("al.ice")


@pytest.mark.parametrize("what", ["docker", "database", "file", "volume"])
def test_what_could_not_be_removed_is_named_and_repeated(house, monkeypatch, what):
    """The entry stays with what is left, the rest is gone, and the next try finishes it.
    MUTATION: drop the entry although something is left - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    from vaf.core import verified_download
    real = verified_download.remove_tree_or_link
    if what == "docker":
        house.docker.down = True
    elif what == "volume":
        house.docker.keeps = {f"vaf-browser-profile-{containers.scope_hash(scope)}"}
    elif what == "database":
        house.memories_down = True
    else:
        def full(path):
            if os.path.join("scopes", "") in path:
                raise PermissionError(13, "Permission denied", path)
            return real(path)
        monkeypatch.setattr(verified_download, "remove_tree_or_link", full)
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted"
    named = {row["what"] for row in answer["left"]}
    assert named == {"docker": {"the sandbox environments", "the browser profile"},
                     "volume": {"the browser profile"},
                     "database": {"the memories"}, "file": {"scopes"}}[what]
    (entry,) = account_end.ended_accounts()
    assert entry["id"] == answer["kept_id"] and entry["state"] == "deleting"
    assert not (Platform.documents_dir() / "VAF_Projects" / scope[:8]).exists()
    assert account_end.resume_account_ends() == 1
    house.docker.down = house.memories_down = False
    house.docker.keeps = set()
    monkeypatch.setattr(verified_download, "remove_tree_or_link", real)
    assert account_end.resume_account_ends() == 0
    assert account_end.ended_accounts() == [] and house.memories == []
    assert _traces(house, scope, _mark("alice")) == set() and not house.docker.volumes


def test_a_machine_without_docker_has_nothing_there(house):
    """Unless VAF's services ran here once. MUTATIONS: treat a missing docker client like a silent
    daemon; answer "nothing there" always - red."""
    house.add("alice")
    house.docker.missing = True
    assert _delete(house, "alice")["data"] == "deleted"
    house.add("carol")
    (house.home / ".vaf" / "compose.env").write_text("REDIS_PASSWORD=x", "utf-8")
    answer = _delete(house, "carol")
    assert answer["data"] == "partly_deleted"
    assert [r["what"] for r in answer["left"]] == ["the browser profile"]


STEPS = ["_named_folders", "_rooms", "_chats", "_environments", "_browser", "_memories", "_rows",
         "_scope_entries", "_projects"]


@pytest.mark.parametrize("step", STEPS)
def test_a_crash_in_the_middle_is_finished_at_the_next_start(house, monkeypatch, step):
    """MUTATION: write the state `deleting` only after the removal - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    real = getattr(account_data, step)

    def crash(*a):
        real(*a)
        raise Crash()
    monkeypatch.setattr(account_data, step, crash)
    with pytest.raises(BaseException):
        _delete(house, "alice")
    monkeypatch.setattr(account_data, step, real)
    account_end._begun.clear()
    (entry,) = account_end.ended_accounts()
    assert entry["state"] == "deleting"
    assert account_end.resume_account_ends() == 0
    assert _traces(house, scope, _mark("alice"), "cedar-alice") == set()
    assert account_end.ended_accounts() == []


def test_kept_data_stays_at_the_start(house):
    """MUTATION: let the resume treat `kept` like `deleting` - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    _delete(house, "alice", data="keep")
    before = _traces(house, scope, _mark("alice"))
    assert account_end.resume_account_ends() == 0
    assert _traces(house, scope, _mark("alice")) == before and house.memories == [scope]


# ── what is somebody else's as well ───────────────────────────────────────────

def _shared_room(host, *guests):
    room = Room.create(owner_scope=host, topic="shared", multi_scope=True, tenants=list(guests))
    for who in (host, *guests):
        _join(room, who)
    (room.workspace_dir(create=True) / "joint.md").write_text("ours", "utf-8")
    return room


@pytest.mark.parametrize("bob_ends", ["stands", "kept", "deleted"])
def test_a_room_others_are_in_stays(house, bob_ends):
    """With its shared folder, which lies in the host's project folder. It goes with the last
    account that is in it. MUTATIONS: remove every room the account hosts; remove the project
    folder whole; count a kept account as gone - red."""
    house.add("alice")
    alice, bob = _everything(house, "alice", "4917000001"), house.scope("bob")
    room = _shared_room(alice, bob)
    joint = room.workspace_dir() / "joint.md"
    if bob_ends != "stands":
        _delete(house, "bob", data="keep" if bob_ends == "kept" else "delete")
        assert joint.exists() and Room.open(room.room_id).manifest
    assert _delete(house, "alice")["data"] == "deleted"
    assert joint.exists() == (bob_ends != "deleted")
    assert (room.store.root / "room.json").exists() == (bob_ends != "deleted")
    assert not (joint.parent.parent / "report").exists()
    if bob_ends == "kept":
        (entry,) = account_end.ended_accounts()
        assert account_end.delete_kept_data(entry["id"])["data"] == "deleted"
        assert not joint.exists() and not room.store.root.exists()


def test_a_room_that_cannot_be_read_keeps_the_folders(house):
    """Its shared folder may be in the account's project folder. MUTATION: skip such a room - red."""
    house.add("alice")
    alice = house.scope("alice")
    room = _shared_room(alice, house.scope("bob"))
    joint = room.workspace_dir() / "joint.md"
    room.store.manifest_path.write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted"
    assert [r["what"] for r in answer["left"]] == ["the rooms"] and joint.exists()


def test_a_chat_id_somebody_else_has_now(house):
    """A messenger chat's id is built from the messenger's own number, so it can be bob's by now:
    bob's chat, its working memory and its queued work stay. MUTATION: do not subtract the other
    accounts' ids in `_chats` - red."""
    house.add("alice")
    alice = _everything(house, "alice", "4917000001")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    sid = "telegram_4917000001"
    assert list((house.vaf / "sessions" / "archive" / alice).glob(f"{sid}.json"))
    _save_chat(sid, house.scope("bob"), "bob", _mark("bob"))
    subagent_ipc.get_ipc().create_task("librarian_agent", _mark("bob"), session_id=sid)
    before = _traces(house, _mark("bob"))
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert _traces(house, _mark("bob")) == before
    assert _traces(house, _mark("alice")) == set()


def test_the_same_eight_digits(house, real_account_folders):
    """Two scopes can begin alike, and the project folder is named after the beginning. One that
    nobody holds stays and is named. MUTATION: leave out `folder_shared_before` in `_projects` -
    red."""
    house.add("alice")
    alice = house.scope("alice")
    twin = alice[:8] + str(uuid.uuid4())[8:]
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(house.h.engine) as s:
        s.query(LocalUser).filter_by(username="bob").update({"user_scope_id": uuid.UUID(twin)})
        s.commit()
    work = Platform.documents_dir() / "VAF_Projects" / alice[:8] / "work.txt"
    work.parent.mkdir(parents=True)
    work.write_text("both", "utf-8")
    answer = _delete(house, "alice")
    assert work.exists()
    assert [(r["what"], r.get("shared")) for r in answer["left"]] == [
        (f"the folder VAF_Projects/{alice[:8]}", True)]


@pytest.mark.parametrize("first", ["bob", "alice"])
@pytest.mark.parametrize("data", ["keep", "delete"])
def test_only_that_accounts_folder_goes_whichever_name_it_has(house, real_account_folders, first, data):
    """Two accounts that begin alike: the first one's folder has the 8 digits, the other's the
    whole id. MUTATION: cut the id in `project_digits` by hand - red."""
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    from vaf.core.session import get_user_projects_root
    house.add("alice")
    alice = house.scope("alice")
    twin = alice[:8] + str(uuid.uuid4())[8:]
    with Session(house.h.engine) as s:
        s.query(LocalUser).filter_by(username="bob").update({"user_scope_id": uuid.UUID(twin)})
        s.commit()
    roots = {}
    for name in (first, *({"alice", "bob"} - {first})):
        roots[name] = get_user_projects_root(alice if name == "alice" else twin)
        roots[name].mkdir(parents=True)
        (roots[name] / "work.txt").write_text(name, "utf-8")
    assert sorted(len(r.name) for r in roots.values()) == [8, 32] and len(roots[first].name) == 8
    answer = _delete(house, "alice", data=data)
    assert answer["data"] == ("kept" if data == "keep" else "deleted"), answer
    assert roots["alice"].exists() is (data == "keep")
    assert (roots["bob"] / "work.txt").read_text("utf-8") == "bob"
    if data == "keep":
        assert account_end.delete_kept_data(answer["kept_id"])["data"] == "deleted"
        assert not roots["alice"].exists() and (roots["bob"] / "work.txt").exists()


def test_a_chat_nobody_can_read_is_named(house):
    """MUTATION: skip it silently - red."""
    house.add("alice")
    (house.vaf / "sessions").mkdir(exist_ok=True)
    (house.vaf / "sessions" / "torn.json").write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and answer["left"][0]["what"] == "the chats"
    assert (house.vaf / "sessions" / "torn.json").exists()


def test_a_deleted_chat_nobody_can_read_is_named_too(house):
    """Like one in the list: it may be the account's. MUTATION: do not look into the folder of the
    unreadable ones."""
    house.add("alice")
    torn = house.vaf / "sessions" / "trash" / "_unreadable" / "20270101T120000000000Z-3fa9c1" / "torn.json"
    torn.parent.mkdir(parents=True)
    torn.write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and answer["left"][0]["what"] == "the chats"
    assert torn.exists()


@posix_only
def test_a_link_to_another_place_is_named(house, tmp_path):
    """What lies at its other end is not VAF's to empty, and taking the link away would hide that
    it is still there. MUTATIONS: remove what a link leads to; remove the link itself - red."""
    house.add("alice")
    scope = house.scope("alice")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_text("not VAF's", "utf-8")
    for place in (house.data / "scopes" / scope,
                  Platform.documents_dir() / "VAF_Projects" / scope[:8]):
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(outside, target_is_directory=True)
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted"
    assert {(row["what"], "a link" in row["why"]) for row in answer["left"]} == {
        ("scopes", True), ("the project folder", True)}
    assert (outside / "f").read_text("utf-8") == "not VAF's"
    outside.rename(tmp_path / "elsewhere")      # a link to nothing, or to its neighbour, just goes
    (house.data / "scopes" / "beside").mkdir()
    (house.data / "scopes" / scope).unlink()
    (house.data / "scopes" / scope).symlink_to("beside", target_is_directory=True)
    assert account_end.resume_account_ends() == 0
    assert not (house.data / "scopes" / scope).is_symlink()
    assert (house.data / "scopes" / "beside").is_dir()


# ── what is never deleted ─────────────────────────────────────────────────────

def _owner_account(w):
    """An account that carries the machine owner's scope, as the first administrator does."""
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    w.add("olga", role="admin")
    with Session(w.h.engine) as s:
        s.query(LocalUser).filter_by(username="olga").update({"user_scope_id": uuid.UUID(OWNER)})
        s.commit()


def test_the_machine_owners_data_is_refused(house):
    """With the choice, and later from the list. MUTATIONS: drop either `_is_the_owners` - red."""
    _owner_account(house)
    _everything(house, "olga", "4917000003")
    before = _traces(house, _mark("olga"))
    answer = _delete(house, "olga")
    assert answer["code"] == "owners_data" and house.row("olga") is not None
    assert account_end.ended_accounts() == [] and _traces(house, _mark("olga")) == before
    assert _delete(house, "olga", data="keep")["data"] == "kept"
    (entry,) = asyncio.run(user_admin.ended_accounts_view())
    assert entry["can_be_deleted"] is False
    with pytest.raises(user_admin.UserAdminError) as refused:
        asyncio.run(user_admin.delete_kept_data(entry["id"], name="olga"))
    assert refused.value.code == "owners_data" and house.memories == [OWNER]


def test_an_earlier_scope_of_the_owner_is_refused(house):
    """The owner's files can still lie under it. MUTATION: ask for the present scope alone - red."""
    house.add("alice")
    _edit_config(lambda c: c.update(local_admin_former={
        "names": [], "scopes": [house.scope("alice")], "placeholder_taken": True}))
    with pytest.raises(account_end.OwnersData):
        account_end.begin_account_end(house.scope("alice"), "alice", True)


@pytest.mark.parametrize("who", ["stands", "nobody can say"])
def test_no_kept_data_goes_while_the_account_may_stand(house, monkeypatch, who):
    """MUTATION: leave out either look in `delete_kept_data` - red."""
    house.add("alice")
    scope = house.scope("alice")
    end = account_end.begin_account_end(scope, "alice")
    if who != "stands":
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    with pytest.raises(account_end.AccountEndError):
        account_end.delete_kept_data(end.id)
    assert not revocation.is_revoked(scope)
    with pytest.raises(account_end.NoSuchEnd):
        account_end.delete_kept_data("nobody")


def test_a_scope_that_is_a_word_of_the_stores(house):
    """"local" and "default" are the owner's entries in some stores. MUTATION: drop `_WORDS` - red."""
    (house.vaf / "reminders").mkdir(exist_ok=True)
    (house.vaf / "reminders" / "local.json").write_text("[]", "utf-8")
    end = account_end.begin_account_end("local", "alice", True)
    report = end.finish([("bob", house.scope("bob"))])
    assert report["data"] == "partly_deleted" and (house.vaf / "reminders" / "local.json").exists()


# ── an account an earlier version deleted ─────────────────────────────────────

def test_an_account_without_a_record_is_known_by_its_name(house):
    """Its folders and the chats that name it go; bob's and other people's stay.
    MUTATION: take every chat of the archive of nobody - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    house.drop_row("alice")
    for sid, name in (("telegram_77", "carol"), ("telegram_78", "alice")):
        _save_chat(sid, "", name, f"no owner, {name}")
    data_files.write_json_atomic(house.vaf / "sessions" / "archive" / "ended" / "no-owner" / "old.json", {
        "id": "old", "messages": [{"role": "user", "content": "no owner, carol"}],
        "metadata": {"username": "carol"}})
    house.create("alice")                       # frees the name: the record of the earlier one
    (entry,) = [e for e in account_end.ended_accounts() if not e["user_scope_id"]]
    bob = _everything(house, "bob", "4917000002")
    before = _traces(house, bob, _mark("bob"), "no owner, carol")
    asyncio.run(user_admin.delete_kept_data(entry["id"], name="alice"))
    assert _traces(house, bob, _mark("bob"), "no owner, carol") == before
    assert _traces(house, "no owner, alice") == set()
    assert not [n for users in (house.app_users, house.data_users)
                for n in users.iterdir() if ".previous-" in n.name]
    assert account_end.ended_accounts() == []
    from vaf.auth.user_workspace import UserWorkspace
    assert UserWorkspace("alice").get_user_identity() is not None


# ── a connection whose keyring never answers ──────────────────────────────────

def test_a_connection_without_a_keyring_can_be_taken_off_the_list(house, monkeypatch):
    """The end that waited for the keyring is finished by it. Entries of accounts that exist are
    refused. MUTATION: leave out `whose.stands` - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    bob = house.scope("bob")
    _edit_config(lambda c: (
        c["email_config_by_user"].update(bob={"accounts": [{"email": "b"}]}),
        c["email_config_by_scope"].update({bob: {"accounts": [{"email": "b"}]}})))
    _no_keyring(monkeypatch)
    answer = _delete(house, "alice")
    entries = [e for row in answer["left"] for e in row.get("entries") or ()]
    assert answer["data"] == "partly_deleted" and "email_config_by_user > alice" in entries
    for wrong in ("email_config_by_user > bob", f"email_config_by_scope > {bob}",
                  "email_config_by_user > carol", "whatsapp_config > alice", "email_config_by_user"):
        with pytest.raises(user_admin.UserAdminError):
            asyncio.run(user_admin.forget_connection(wrong))
    for entry in entries:
        last = asyncio.run(user_admin.forget_connection(entry, by="dana"))
    assert last == {"unfinished": 0, "accounts": []}
    assert list(Config.get("email_config_by_user")) == ["bob"]
    assert list(Config.get("email_config_by_scope")) == [bob]


def test_a_copy_of_a_long_chat_names_its_chat(house, monkeypatch):
    """What the shortening of a chat writes is what the deletion looks for.
    MUTATION: leave "chat" out of `_archive_history` - red."""
    from vaf.core.context import ContextManager
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", house.vaf / "context_archive")
    house.add("alice")
    _save_chat("cedar-alice", house.scope("alice"), "alice", "x")
    for sid in ("cedar-alice", "cedar-bob"):
        with subagent_ipc.session_context(sid):
            ContextManager(max_tokens=1000)._archive_history([{"role": "user", "content": sid}])
    assert _traces(house, "cedar-alice")
    assert _delete(house, "alice")["data"] == "deleted"
    assert _traces(house, "cedar-alice") == set() and _traces(house, "cedar-bob")


def test_a_copy_of_a_long_chat_names_its_account(house, monkeypatch):
    """So one is found whose chat was deleted before, or whose chat id another account has too.
    MUTATIONS: leave "user_scope_id" out of `_archive_history`; decide by the chat alone; count
    another account's among those nobody can attribute - red."""
    from vaf.core import log_helper
    from vaf.core.context import ContextManager
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", house.vaf / "context_archive")
    house.add("alice")
    _archived(house, house.scope("alice"), "telegram_55", "x")
    _archived(house, house.scope("bob"), "telegram_55", "x")
    before = log_helper.current_log_scope()
    try:
        for name in ("alice", "bob"):
            log_helper.set_log_scope(house.scope(name))
            for sid in ("maple-gone", "telegram_55", None):
                with subagent_ipc.session_context(sid):
                    ContextManager(max_tokens=1000)._archive_history(
                        [{"role": "user", "content": _mark(name)}])
    finally:
        log_helper.set_log_scope(before)
    assert len(_traces(house, _mark("alice"))) == 3
    answer = _delete(house, "alice")
    assert (answer["data"], answer["left"]) == ("deleted", [])
    assert _traces(house, _mark("alice")) == set() and len(_traces(house, _mark("bob"))) == 3


# ── the routes ────────────────────────────────────────────────────────────────

@pytest.fixture
def call(house):
    """The routes over HTTP, as `who` signed in."""
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from vaf.api import user_routes
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        row = house.row(request.headers["who"])
        request.state.user = {"user_id": str(row.id), "username": row.username, "role": row.role,
                              "user_scope_id": str(row.user_scope_id)}
        return await call_next(request)
    app.include_router(user_routes.router)
    client = TestClient(app)
    return lambda method, path, who="dana", **kw: client.request(
        method, f"/api/users/{path}", headers={"who": who}, **kw)


def test_the_choice_is_checked_first(house, call):
    """A choice nobody knows answers 422 and nothing happens; without one the data is kept.
    MUTATION: take any text for "delete" (or for "keep") - red."""
    house.add("alice")
    target = str(house.row("alice").id)
    for wrong in ("DELETE", "yes", ""):
        assert call("DELETE", f"{target}?data={wrong}").status_code == 422
    assert house.row("alice") is not None and account_end.ended_accounts() == []
    answer = call("DELETE", target).json()
    assert answer["data"] == "kept" and answer["kept_id"] and answer["message"]


def test_the_kept_list_is_an_admins(house, call):
    """Every route of it; the list names no scope and no folder. MUTATION: drop a
    `require_admin`, or answer with `ended_accounts` itself - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    kept = call("DELETE", str(house.row("alice").id)).json()["kept_id"]
    body = {"entry": "github_config_by_user > alice"}
    for method, path, kw in (("GET", "ended", {}), ("DELETE", f"ended/{kept}?name=alice", {}),
                             ("POST", "ended/retry", {}),
                             ("POST", "ended/forget-connection", {"json": body})):
        assert call(method, path, who="bob", **kw).status_code == 403, path
    listed = call("GET", "ended")
    assert scope not in listed.text and ".ended-" not in listed.text
    (row,) = listed.json()["accounts"]
    assert {**row, "at": ""} == {"id": kept, "name": "alice", "at": "", "state": "kept", "left": [],
                                 "can_be_deleted": True, "name_only": False}
    assert row["at"].endswith("Z") and "T" in row["at"]
    # Every end at once, so the answer says "deleted" of nobody.
    retried = call("POST", "ended/retry").json()
    assert set(retried) == {"unfinished", "accounts"}
    assert retried["unfinished"] == 0 and _traces(house, _mark("alice"))
    assert call("DELETE", "ended/nobody").status_code == 404
    assert call("DELETE", f"ended/{kept}?name=alice").json() == {"data": "deleted", "left": []}
    assert call("GET", "ended").json() == {"accounts": []}
    assert call("DELETE", f"ended/{kept}").json()["code"] == "not_there"


@pytest.mark.parametrize("who, code", [("dana", "own_account"), ("bob", 403)])
def test_nobody_deletes_the_last_admin_or_their_own_account(house, call, who, code):
    """MUTATION: drop the guard in `user_admin.delete_account` - red."""
    answer = call("DELETE", f"{house.row('dana').id}?data=delete&name=dana", who=who)
    assert code in (answer.status_code, answer.json().get("code"))
    assert house.row("dana") is not None and account_end.ended_accounts() == []


def test_the_last_admin_has_a_code_of_its_own(house):
    """The page words both. MUTATION: one code for both - red."""
    async def go(db):
        user = await user_admin.find_user(db, "dana")
        await user_admin.delete_account(db, user, caller=("", "nobody's"))
    with pytest.raises(user_admin.UserAdminError) as refused:
        house.h.run_db(go)
    assert refused.value.code == "last_admin" and house.row("dana") is not None


def test_the_list_of_users_says_whose_data_may_go(house, call):
    """The page offers no choice the route refuses. MUTATION: ask for nobody's scope - red."""
    house.add("alice")
    _owner_account(house)
    rows = {r["username"]: r["data_can_be_deleted"] for r in call("GET", "").json()}
    assert rows["alice"] is True and rows["olga"] is False


@posix_only
@pytest.mark.parametrize("data", ["keep", "delete"])
def test_what_another_account_uses_too_is_marked(house, data):
    """No other try changes it, so the page offers none. MUTATION: drop either ``shared`` of
    `_left_rows` - red."""
    house.add("Alice")
    house.add("alice")                          # from before names were compared folded
    (house.app_users / "Alice").mkdir(parents=True)
    _needs_both_spellings(house.app_users)
    os.symlink(house.app_users / "Alice", house.app_users / "alice")
    answer = _delete(house, "alice", data=data)
    assert answer["data"] == {"keep": "kept", "delete": "deleted"}[data]
    assert answer["left"] and {(row.get("shared"), row["part"]) for row in answer["left"]} == {
        (True, "files")}, answer
    if data == "keep":
        (entry,) = asyncio.run(user_admin.ended_accounts_view())
        assert entry["state"] == "kept" and entry["left"] == answer["left"]


def test_what_is_left_names_its_kind():
    """Every wording the engine has for something left has a kind the page can say in seven
    languages. MUTATION: drop a word of `_PARTS` - red."""
    import inspect
    import re
    from vaf.core import account_data
    said = set()
    for module in (account_end, account_data):
        said |= set(re.findall(r'(?:_left|attempt|stays|failed|remove)\(f?"([^"]+)"',
                               inspect.getsource(module)))
    said |= {what for what, _path in account_end._scope_folders("x")}
    kinds = {what: user_admin.left_part(what) for what in said}
    assert len(said) > 20
    assert {what for what, kind in kinds.items() if kind == "other"} == {
        "the shared tools and skills", "what lies under the account's name", "the queued work",
        "the notes of the background runs", "the tag links", "the data of the account"}
    assert kinds["stored passwords and keys"] == kinds["the FTP access"] == "sign_ins"
    assert kinds["the browser profile"] == "browser" and kinds["the browser logins"] == "sign_ins"
    assert kinds["the connections in the settings"] == "connections"
    assert kinds["the project folder"] == "projects" and kinds["the chats"] == "chats"


# ── the memory database ───────────────────────────────────────────────────────

def test_the_statement_names_the_account(monkeypatch):
    """MUTATION: drop the `where`, or open the session without the scope - red."""
    seen = []

    class Db:
        async def execute(self, statement):
            seen.append(statement)
            return SimpleNamespace(rowcount=4)

    @contextlib.asynccontextmanager
    async def get_db(user_scope_id=None):
        seen.append(user_scope_id)
        yield Db()
    monkeypatch.setattr(rag, "get_db", get_db)
    scope = str(uuid.uuid4())
    assert asyncio.run(rag.delete_account_memories(scope.upper())) == 4
    assert seen[0] == scope
    text = str(seen[1].compile(compile_kwargs={"literal_binds": True}))
    assert text.startswith("DELETE FROM memories WHERE") and uuid.UUID(scope).hex in text.replace("-", "")
    assert "user_scope_id" in text
    for nobody in (None, "", "  "):
        with pytest.raises(ValueError):
            asyncio.run(rag.delete_account_memories(nobody))
    assert asyncio.run(rag.delete_account_memories("no-uuid")) == 0 and len(seen) == 2


def test_an_application_without_the_database(house, monkeypatch):
    """Only one that never had it: memory switched off, the database's address the one VAF comes
    with, and VAF's services never started here. MUTATION: drop any of the three - red."""
    from vaf.core.service_stack import compose_env_file
    house.memories_down = True
    end = account_end.begin_account_end(str(uuid.uuid4()), "zoe", True)
    assert end.finish([("bob", house.scope("bob"))])["data"] == "partly_deleted"
    compose_env_file().write_text("REDIS_PASSWORD=x", "utf-8")
    _edit_config(lambda c: c.update(memory_enabled=False))
    assert account_end.resume_account_ends() == 1
    compose_env_file().unlink()
    _edit_config(lambda c: c.update(memory_db_url="postgresql://elsewhere/vaf"))
    assert account_end.resume_account_ends() == 1
    _edit_config(lambda c: c.pop("memory_db_url"))
    assert account_end.resume_account_ends() == 0


def test_memories_from_before_the_switch(house):
    """The memory was used and is switched off now: the rows go, and a silent database is named.
    MUTATION: do not ask the database while the memory is off - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    (house.home / ".vaf" / "compose.env").write_text("REDIS_PASSWORD=x", "utf-8")
    _edit_config(lambda c: c.update(memory_enabled=False))
    house.memories_down = True
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and [r["what"] for r in answer["left"]] == [
        "the memories"]
    house.memories_down = False
    assert account_end.resume_account_ends() == 0 and house.memories == []


# ── "deleted" only when everything is proven gone ─────────────────────────────

@pytest.mark.parametrize("state", ["running", "exited", "no container", "no record", "torn record"])
def test_a_sandbox_volume_docker_keeps(house, state):
    """Its record stays with it. MUTATIONS: ignore the answer of `volume rm` in `_remove`; ask for
    a volume only when the record names one; leave out the look at the labels - red."""
    house.add("alice")
    _environment(house, "alice", house.scope("alice"), house.vaf)
    volume, record = "vaf-env-vol-p-alice", house.vaf / "environments" / "p-alice.json"
    if state == "no container":
        house.docker.containers.clear()
    elif state == "no record":
        record.unlink()
        house.docker.containers.clear()
    elif state == "torn record":
        record.write_text("{torn", "utf-8")
    else:
        house.docker.containers["vaf-env-p-alice"]["state"] = state
    house.docker.keeps = {volume}
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and volume in house.docker.volumes
    assert [r["what"] for r in answer["left"]] == ["the sandbox environments"]
    assert "p-alice" in answer["left"][0]["why"]
    assert record.exists() == (state != "no record")
    assert account_end.resume_account_ends() == 1
    house.docker.keeps = set()
    assert account_end.resume_account_ends() == 0
    assert not house.docker.volumes and not record.exists()


def test_a_sandbox_record_nobody_can_read(house):
    """MUTATION: skip it silently - red."""
    house.add("alice")
    (house.vaf / "environments").mkdir(exist_ok=True)
    torn = house.vaf / "environments" / "p-ab12cd34.json"
    torn.write_text("{torn", "utf-8")
    assert _delete(house, "alice")["left"][0]["what"] == "the sandbox environments"
    torn.unlink()
    assert account_end.resume_account_ends() == 0


def test_the_account_list_falls_silent_before_the_removal(house, monkeypatch):
    """Nothing was removed, and the answer says so. MUTATION: return without a row - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    before = _traces(house, _mark("alice"))
    real = account_end._finish

    def finish(*a):
        done = real(*a)
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
        return done
    monkeypatch.setattr(account_end, "_finish", finish)
    resolver = tool_dispatch._account_directory_resolver
    report = account_end.delete_kept_data(kept)
    assert report["data"] == "partly_deleted" and "list of accounts" in report["left"][0]["why"]
    assert _traces(house, _mark("alice")) == before
    monkeypatch.setattr(account_end, "_finish", real)
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", resolver)
    assert account_end.resume_account_ends() == 0 and _traces(house, _mark("alice")) == set()


def test_nothing_goes_while_the_name_is_not_settled(house, monkeypatch):
    """The list of accounts was silent at the end and answers again at the removal: what lies under
    the name was not set aside, so the removal waits. MUTATION: drop the `listed` guard - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    end = account_end.begin_account_end(house.scope("alice"), "alice", True)
    house.drop_row("alice")
    real, resolver = account_end._standing, tool_dispatch._account_directory_resolver
    monkeypatch.setattr(account_end, "_standing", lambda *a: None)
    end.end_access()
    monkeypatch.setattr(account_end, "_standing", real)
    assert resolver
    before = _traces(house, _mark("alice"))
    assert end.remove_data()["data"] == "partly_deleted"
    assert _traces(house, _mark("alice")) == before
    assert account_end.resume_account_ends() == 0 and _traces(house, _mark("alice")) == set()


def test_the_account_is_stopped_before_its_kept_data_goes(house, monkeypatch):
    """A new process knows no revocation, and a job of the account could write into what is being
    removed. MUTATION: drop `revoke_account` in `delete_kept_data` - red."""
    house.add("alice")
    scope = house.scope("alice")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    monkeypatch.setattr(revocation, "_revoked", set())
    account_end.delete_kept_data(kept)
    assert revocation.is_revoked(scope)


def test_the_account_is_stopped_before_the_removal_goes_on(house, monkeypatch):
    """The same at the next start. MUTATION: drop `revoke_account` in `resume_account_ends` - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    house.docker.down = True
    assert _delete(house, "alice")["data"] == "partly_deleted"
    monkeypatch.setattr(revocation, "_revoked", set())
    account_end.resume_account_ends()
    assert revocation.is_revoked(scope)


@posix_only
def test_a_folder_set_aside_that_a_standing_account_opens(house):
    """MUTATION: drop `owner_of` in `_named_folders` - red."""
    house.add("alice")
    _by_name(house, "alice", "", house.app_users.parent)
    kept = _delete(house, "alice", data="keep")["kept_id"]
    (aside,) = [p for p in house.app_users.iterdir() if ".ended-" in p.name]
    (house.app_users / "bob").symlink_to(aside.name, target_is_directory=True)
    report = account_end.delete_kept_data(kept)
    assert report["data"] == "partly_deleted" and (aside / "note.md").exists()
    assert "another account uses this folder" in [r["why"] for r in report["left"]]


def test_a_store_that_stops_answering(house, monkeypatch):
    """`os.path.lexists` answers no for a disk error. MUTATION: ask it in `is_there` - red."""
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")
    real = os.lstat
    where = str(house.data / "scopes" / scope)

    def lstat(path, *a, **kw):
        if str(path) == where:
            raise OSError(5, "Input/output error", where)
        return real(path, *a, **kw)
    monkeypatch.setattr(os, "lstat", lstat)
    answer = _delete(house, "alice")
    monkeypatch.setattr(os, "lstat", real)
    assert answer["data"] == "partly_deleted" and [r["what"] for r in answer["left"]] == ["scopes"]
    assert account_end.resume_account_ends() == 0


def test_no_folder_of_this_machine_in_the_answer(house, monkeypatch, caplog):
    """Neither there, nor in the list, nor in the log. MUTATION: answer with `str(e)`, or let
    `describe_error` log what it withholds - red."""
    from vaf.core import verified_download
    house.add("alice")
    scope = _everything(house, "alice", "4917000001")

    def stuck(path):
        raise OSError(f"{path} could not be removed completely")
    monkeypatch.setattr(verified_download, "remove_tree_or_link", stuck)
    monkeypatch.setattr(thinking_notes, "forget_account",
                        lambda s: (_ for _ in ()).throw(RuntimeError(f"{house.home}/{s}/x")))
    monkeypatch.setattr(tag_links, "forget_account",
                        lambda s: (_ for _ in ()).throw(shutil.Error(f"{house.home}/{s}/y")))
    answer = _delete(house, "alice")
    said = json.dumps(answer) + json.dumps(asyncio.run(user_admin.ended_accounts_view()))
    assert answer["data"] == "partly_deleted" and "something in it" in said
    log = "\n".join(r.getMessage() for r in caplog.records
                    if ".account_" in r.name or r.name.endswith("path_jail"))
    assert "something in it" in log
    for text in (said, log):
        assert str(house.home) not in text and scope not in text


def test_a_queue_nobody_can_read(house):
    """MUTATION: take a torn queue file for an empty one - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    file = subagent_ipc.get_ipc().results_file
    file.write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and [r["what"] for r in answer["left"]] == [
        "the queued work"]
    file.write_text("[]", "utf-8")
    assert account_end.resume_account_ends() == 0


def test_a_ledger_of_somebody_elses_and_a_torn_one(house):
    """The name of a file is no account. MUTATIONS: go by the digits in the file's name; skip a torn
    one of these digits - red."""
    from vaf.core.learn_ledger import LearnLedger
    house.add("alice")
    alice = _everything(house, "alice", "4917000001")
    twin = alice[:8] + str(uuid.uuid4())[8:]
    LearnLedger("twin", "/b.pdf", "", twin, "s", 1, 1, 1).save()
    folder = LearnLedger._dir()
    torn = folder / f"torn__{alice[:8]}.json"
    torn.write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert [r["what"] for r in answer["left"]] == ["the records of learned files"]
    assert {p.name for p in folder.iterdir()} == {torn.name, LearnLedger._key("twin", twin)}
    torn.unlink()
    assert account_end.resume_account_ends() == 0


@pytest.mark.parametrize("what", ["a chat's copy", "a room's work", "a stop"])
def test_what_is_found_by_an_id_is_found_by_the_next_try(house, monkeypatch, what):
    """The chat and the room are gone then, and nothing else knows their ids.
    MUTATIONS: do not write the ids into the record; write them only at the end - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    ipc = subagent_ipc.get_ipc()
    room_task = ipc.create_task("librarian_agent", _mark("alice"))
    records = ipc._read_json(ipc.pending_file)
    for record in records:
        if record["task_id"] == room_task:
            record["room_id"] = house.rooms["alice"]
    ipc._write_json(ipc.pending_file, records)
    real_unlink, real_forget = os.unlink, subagent_ipc.SubAgentIPC.forget_account

    def unlink(path, *a, **kw):
        if "context_archive" in str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real_unlink(path, *a, **kw)

    def forget(*a, **kw):
        raise OSError(28, "No space left on device")
    if what != "a room's work":
        monkeypatch.setattr(os, "unlink", unlink)
    else:
        monkeypatch.setattr(subagent_ipc.SubAgentIPC, "forget_account", forget)
    if what == "a stop":
        real_step = account_data._environments
        monkeypatch.setattr(account_data, "_environments", lambda _w: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            _delete(house, "alice")
        monkeypatch.setattr(account_data, "_environments", real_step)
    else:
        assert _delete(house, "alice")["data"] == "partly_deleted"
    assert _traces(house, _mark("alice"))
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(subagent_ipc.SubAgentIPC, "forget_account", real_forget)
    assert account_end.resume_account_ends() == 0
    assert _traces(house, _mark("alice"), "cedar-alice") == set()


def _archived(w, scope, sid, text):
    data_files.write_json_atomic(w.vaf / "sessions" / "archive" / scope / f"{sid}.json", {
        "id": sid, "messages": [{"role": "user", "content": text}],
        "metadata": {"user_scope_id": scope}})


def test_a_copy_of_a_chat_two_accounts_have(house):
    """Both have an archived chat of one messenger id; a copy names the id alone. It stays while
    the other account's data does, is named, and goes with the last.
    MUTATION: look for the other's chats among those in use alone - red."""
    house.add("alice")
    ends = {}
    for name in ("alice", "bob"):
        scope = house.scope(name)
        (house.vaf / "sessions" / "archive" / scope).mkdir(parents=True)
        _archived(house, scope, "telegram_55", _mark(name))
        data_files.write_json_atomic(house.vaf / "context_archive" / f"context_{name}.json",
                                     {"chat": "telegram_55", "history": [_mark(name)]})
    ends["bob"] = _delete(house, "bob", data="keep")["kept_id"]
    answer = _delete(house, "alice")
    assert answer["data"] == "deleted"
    assert [(r["what"], r["shared"]) for r in answer["left"]] == [("the copies of long chats", True)]
    assert len(_traces(house, _mark("bob"))) == 2
    assert account_end.delete_kept_data(ends["bob"]) == {"data": "deleted", "left": []}
    assert _traces(house, _mark("bob"), _mark("alice")) == set()


def test_a_summary_state_nobody_can_read(house):
    """The chats are gone by the time it can be read again; the record still knows their ids.
    MUTATION: swallow the error in `forget_compaction_state` - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    path = house.vaf / "compaction_state.json"
    state = path.read_bytes()
    path.write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert [r["what"] for r in answer["left"]] == ["the summary state of the chats"]
    path.write_bytes(state)
    assert account_end.resume_account_ends() == 0
    assert "cedar-alice" not in path.read_text("utf-8")


def test_a_copy_that_names_another_account_stays(house):
    """alice has the messenger id that was bob's; the copy of his chat is still his.
    MUTATION: go by the chat id alone - red."""
    house.add("alice")
    _save_chat("telegram_55", house.scope("alice"), "alice", "x")
    copy = house.vaf / "context_archive" / "context_bob.json"
    data_files.write_json_atomic(copy, {"chat": "telegram_55", "history": [_mark("bob")],
                                        "user_scope_id": house.scope("bob")})
    assert _delete(house, "alice")["data"] == "deleted"
    assert copy.exists()


@pytest.mark.parametrize("chats", [True, False])
def test_a_copy_that_names_no_chat(house, chats):
    """It can be the account's until its age takes it, also of one that has no chat any more.
    MUTATIONS: skip it; look only for an account with chats - red."""
    house.add("alice")
    if chats:
        _everything(house, "alice", "4917000001")
    old = house.vaf / "context_archive" / "context_old.json"
    data_files.write_json_atomic(old, {"history": ["?"]})
    answer = _delete(house, "alice")
    assert [r["what"] for r in answer["left"]] == ["the copies of long chats"] and old.exists()
    old.unlink()
    assert account_end.resume_account_ends() == 0


@posix_only
def test_a_link_among_the_archived_chats_is_not_followed(house):
    """MUTATION: take a link for a folder in `folders_of` - red."""
    house.add("alice")
    alice = _everything(house, "alice", "4917000001")
    bobs = house.vaf / "sessions" / "archive" / house.scope("bob")
    bobs.mkdir(parents=True)
    (bobs / "torn.json").write_text("{torn", "utf-8")
    (house.vaf / "sessions" / "archive" / alice / "2").symlink_to(bobs, target_is_directory=True)
    _delete(house, "alice")
    assert (bobs / "torn.json").read_text("utf-8") == "{torn"


def test_a_stop_between_the_move_and_the_record(house, monkeypatch):
    """The working memory of a messenger chat has its new name, and the record not yet; bob has
    the messenger's number by the next start. MUTATIONS: write the names only after the chats;
    leave out `may_be_mine` - red."""
    house.add("alice")
    sid = "telegram_4917000001"
    _save_chat(sid, house.scope("alice"), "alice", _mark("alice"))
    memory = house.vaf / "main" / "sessions" / sid
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "notes.md").write_text(_mark("alice"), "utf-8")
    real, stopped = account_end._put, []

    def put(entry):
        if entry.get("memories") and not stopped:
            stopped.append(1)
            raise Crash()
        real(entry)
    monkeypatch.setattr(account_end, "_put", put)
    with pytest.raises(BaseException):
        _delete(house, "alice")
    account_end._begun.clear()
    assert stopped and not memory.exists()
    assert account_end.resume_account_ends() == 0
    assert _traces(house, _mark("alice")) == set()


def test_a_file_another_account_writes_at_the_same_time(house, monkeypatch):
    """One file holds every account's entry, and its writers and the removal hold one lock.
    MUTATION: drop the lock in `_drop_keys`, or the writer's - red."""
    import threading
    from vaf.core import last_interaction, secure_store
    house.add("alice")
    alice = house.scope("alice")
    last_interaction.update_last_interaction(alice, "web", _mark("alice"))
    real, writers = secure_store.atomic_write_bytes, []

    def write(path, *a, **kw):
        if path.name == "last_interaction.json" and not writers:
            writers.append(threading.Thread(target=last_interaction.update_last_interaction,
                                            args=(house.scope("bob"), "web", "hello")))
            writers[0].start()
            writers[0].join(0.5)                # it waits for the lock, or is through without one
        return real(path, *a, **kw)
    monkeypatch.setattr(secure_store, "atomic_write_bytes", write)
    assert _delete(house, "alice")["data"] == "deleted"
    writers[0].join()
    assert last_interaction.get_last_interaction(house.scope("bob"))["preview"] == "hello"
    assert last_interaction.get_last_interaction(alice) is None


def test_an_account_created_during_the_removal(house, monkeypatch):
    """The entry of an earlier version's deletion knows the name alone, and that name can be given
    again meanwhile. MUTATION: judge its chats by the accounts of the beginning - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    house.drop_row("alice")
    house.create("alice")
    house.drop_row("alice")
    (entry,) = [e for e in account_end.ended_accounts() if not e["user_scope_id"]]
    real = account_data._named_folders

    def folders(work):
        real(work)
        house.create("alice")
        scope = house.scope("alice")
        (house.vaf / "sessions" / "archive" / scope).mkdir(parents=True)
        data_files.write_json_atomic(house.vaf / "sessions" / "archive" / scope / "new.json", {
            "id": "new", "messages": [], "metadata": {"user_scope_id": scope, "username": "alice"}})
    monkeypatch.setattr(account_data, "_named_folders", folders)
    account_end.delete_kept_data(entry["id"])
    assert (house.vaf / "sessions" / "archive" / house.scope("alice") / "new.json").exists()


def test_two_at_once_and_one_keeps(house):
    """MUTATION: let the later choice win - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    scope = house.scope("alice")
    keeps = account_end.begin_account_end(scope, "alice", False)
    deletes = account_end.begin_account_end(scope, "alice", True)
    house.drop_row("alice")
    assert keeps.id == deletes.id
    assert deletes.finish()["data"] == "kept" and _traces(house, _mark("alice"))


def test_the_owners_connections_stay_on_the_list(house):
    """MUTATION: ask only for the accounts that stand - red."""
    former = str(uuid.uuid4())
    _edit_config(lambda c: c.update(
        local_admin_former={"names": [], "scopes": [former], "placeholder_taken": True},
        email_config_by_scope={who: {"accounts": []} for who in ("default", former, OWNER)}))
    for who in ("default", former, OWNER):
        with pytest.raises(account_end.AccountEndError):
            account_end.forget_connections(f"email_config_by_scope > {who}")
    assert set(Config.get("email_config_by_scope")) == {"default", former, OWNER}


def test_a_room_with_a_guest_stays(house):
    """Somebody on another machine has no account here, and nobody here is left to end the room: the
    answer names it. MUTATIONS: count accounts alone; leave out the row - red."""
    house.add("alice")
    alice = _everything(house, "alice", "4917000001")
    room = Room.create(owner_scope=alice, topic="with a guest")
    _join(room, alice)
    room.join(display="Guest", participant_key="remote:somebody-elsewhere",
              peer_id=derive_peer_id("remote:somebody-elsewhere", room.room_id))
    (room.workspace_dir(create=True) / "joint.md").write_text("ours", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "deleted" and [(r["what"], r["part"], r["shared"])
                                            for r in answer["left"]] == [
        ("a room with a guest", "rooms", True)]
    assert room.room_id in answer["left"][0]["why"]
    assert room.store.manifest_path.exists() and (room.workspace_dir() / "joint.md").exists()
    assert not (house.vaf / "a2a" / "rooms" / house.rooms["alice"]).exists()


_CUT_OFF = {
    "a store": ("data", ".tmp-ab12cd34.part"), "the settings": ("app", ".config-ab12cd34.json.tmp"),
    "the queue": ("vaf", "subagent_queue/.tmp-ab12cd34.part"),
    "a payload": ("vaf", "subagent_queue/task_payloads/.tmp-ab12cd34.part"),
    "a ledger": ("vaf", "subagent_queue/learn_ledgers/book-ab12cd34.json.tmp"),
    "a chat": ("vaf", "sessions/.cedar-alice.tmp"), "a reminder": ("vaf", "reminders/.x.json.tmp"),
    "an environment": ("vaf", "environments/p-alice.procs.tmp"),
    "the grants": ("config", "trust/x.json.tmp"), "a tool": ("data", "custom_tools/tmpab12cd34.tmp.py")}


def _cut_off(age=3600):
    """A file of every kind a stop leaves, with alice's data in it."""
    named, files = data_stores.roots(), []
    for root, rel in _CUT_OFF.values():
        files.append(named[root] / rel)
        files[-1].parent.mkdir(parents=True, exist_ok=True)
        files[-1].write_text(_mark("alice"), "utf-8")
        then = time.time() - age
        os.utime(files[-1], (then, then))
    return files


def test_the_copy_a_hard_stop_left(house):
    """Nothing but the deletion looks for it. A file somebody put there, and one in a project, stay.
    MUTATIONS: do not call `_cut_off_writes`; leave a pattern out of `_UNFINISHED`; go into the
    projects; take any `*.tmp` - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    left = _cut_off()
    project = data_stores.projects_dir() / "deadbeef" / "draft.json.tmp"
    beside = data_stores.projects_dir() / ".tmp-ab12cd34.part"
    own = data_stores.roots()["vaf"] / "notes.tmp"
    project.parent.mkdir(parents=True, exist_ok=True)
    for path in (project, beside, own):
        path.write_text("a person's", "utf-8")
        os.utime(path, (1, 1))
    assert _delete(house, "alice")["data"] == "deleted"
    assert [p for p in left if p.exists()] == []
    assert project.exists() and beside.exists() and own.exists()


@posix_only
def test_a_store_folder_that_is_a_link(house, tmp_path):
    """What lies at the other end can be somebody's own file; it stays and is named.
    MUTATIONS: follow the link; do not name it - red."""
    house.add("alice")
    own = tmp_path / "own"
    own.mkdir()
    (own / "work.json.tmp").write_text("mine", "utf-8")
    os.utime(own / "work.json.tmp", (1, 1))
    link = house.vaf / "skills"
    assert not link.exists()
    link.symlink_to(own, target_is_directory=True)
    answer = _delete(house, "alice")
    assert (own / "work.json.tmp").read_text("utf-8") == "mine"
    assert answer["data"] == "deleted"
    assert [(r["what"], r["shared"]) for r in answer["left"]] == [("an unfinished file", True)]


def test_a_write_that_may_still_be_running(house, monkeypatch):
    """Not removed under the writer's hands: it is named, and the next try takes it when it is old.
    MUTATIONS: go without the age; keep silent about a young one - red."""
    monkeypatch.setattr(account_data, "_RUNNING_WRITE_S", 0.2)
    house.add("alice")
    _everything(house, "alice", "4917000001")
    left = _cut_off(age=0)
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and all(p.exists() for p in left)
    assert [(r["what"], r["part"]) for r in answer["left"]] == [("an unfinished file", "files")]
    for path in left:
        os.utime(path, (1, 1))
    assert account_end.resume_account_ends() == 0
    assert _traces(house, _mark("alice")) == set()


def test_a_write_that_finishes_is_waited_for(house, monkeypatch):
    """MUTATION: name a young file at once - red."""
    monkeypatch.setattr(account_data, "_RUNNING_WRITE_S", 30)
    house.add("alice")
    running = data_stores.roots()["data"] / ".tmp-ab12cd34.part"
    running.write_text("bob's", "utf-8")
    real, looks = account_data.is_there, []

    def is_there(path):
        if path == running:
            looks.append(1)
            if len(looks) == 2:
                running.unlink()
        return real(path)
    monkeypatch.setattr(account_data, "is_there", is_there)
    assert _delete(house, "alice")["data"] == "deleted" and len(looks) == 2


def test_the_request_names_the_account(house, call):
    """Whoever deletes for good says whom. MUTATION: drop either `confirm_name` - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    target = str(house.row("alice").id)
    for query in ("", "&name=", "&name=bob"):
        answer = call("DELETE", f"{target}?data=delete{query}")
        assert (answer.status_code, answer.json()["code"]) == (400, "name_needed")
    assert house.row("alice") is not None and account_end.ended_accounts() == []
    kept = call("DELETE", target).json()["kept_id"]
    before = _traces(house, _mark("alice"))
    for query in ("", "?name=bob"):
        answer = call("DELETE", f"ended/{kept}{query}")
        assert (answer.status_code, answer.json()["code"]) == (400, "name_needed")
    assert _traces(house, _mark("alice")) == before
    assert call("DELETE", f"ended/{kept}?name=alice").json()["data"] == "deleted"


# ── names that look alike, in any order, with failures in between ─────────────

def _own_things(w, name, scope):
    """One thing of every way something is found, each with a text of its own."""
    mark = _mark(name)
    for root in (w.app_users, w.data_users):
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "own.md").write_text(f"{mark}:{root.parent.name}", "utf-8")
    sid = "cedar-" + scope[:8]
    _save_chat(sid, scope, name, f"{mark}:chat")
    _save_chat(f"telegram_{int(scope[:6], 16)}", "", name, f"{mark}:unowned")
    memory = w.vaf / "main" / "sessions" / sid
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "notes.md").write_text(f"{mark}:memory", "utf-8")
    (w.vaf / "sessions" / "archive" / scope).mkdir(parents=True)
    _archived(w, scope, "telegram_55", f"{mark}:archived")
    for chat in (sid, "telegram_55"):
        data_files.write_json_atomic(w.vaf / "context_archive" / f"context_{scope}{chat}.json", {
            "chat": chat, "history": [f"{mark}:{'copy' if chat == sid else 'both'}"]})
    ipc = subagent_ipc.get_ipc()
    ipc.store_task_payload(ipc.create_task("librarian_agent", "x", session_id=sid), f"{mark}:task")
    for rel in ("scopes/{}/mail.db", "spend/{}.json"):
        path = w.data / rel.format(scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{mark}:{rel[:5]}", "utf-8")
    (w.data / "notifications").mkdir(exist_ok=True)
    room = Room.create(owner_scope=scope, topic="mine")
    _join(room, scope)
    (room.workspace_dir(create=True) / "plan.md").write_text(f"{mark}:room", "utf-8")
    volume = f"vaf-env-vol-p-{scope[:8]}"
    w.docker.volumes.add(volume)
    w.docker.owners[volume] = containers.scope_hash(scope)
    w.memories.append(scope)


def _still(w, name, scope):
    """Which of `_own_things` are there."""
    mark, found = _mark(name) + ":", set()
    for path in w.home.rglob("*"):
        if path.is_file() and "ended_accounts" not in path.name:
            text = data_files.read_bytes(path).decode("utf-8", "ignore")
            found |= {part.split('"')[0].split("\\")[0] for part in text.split(mark)[1:]}
    found |= {"volume"} if f"vaf-env-vol-p-{scope[:8]}" in w.docker.volumes else set()
    return found | ({"memory rows"} if scope in w.memories else set())


# What may stay of a deleted account, and the row that names it then.
_NAMED = {"both": "the copies of long chats", "unowned": "messenger or mail chats"}


def _alike_round(w, monkeypatch, seed):
    from vaf.core import verified_download
    rng = random.Random(seed)
    names = rng.sample(["Alice", "alice", "ALICE", "al.ice", "al_ice", "Straße", "strasse"],
                       rng.randint(2, 4))
    scopes = {}
    for name in names:
        w.add(name)
        scopes[name] = w.scope(name)
        _own_things(w, name, scopes[name])
    whole = {n: _still(w, n, scopes[n]) for n in names}
    assert len(whole[names[0]]) == 14, whole[names[0]]
    real, real_unlink, real_write = (verified_download.remove_tree_or_link, os.unlink,
                                     subagent_ipc.SubAgentIPC._write_json)
    faulty = [False]

    def fails():
        return faulty[0] and rng.random() < 0.3

    def remove(path):
        if fails():
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    def unlink(path, *a, **kw):
        if ("context_" in str(path) or "task_payloads" in str(path)) and fails():
            raise PermissionError(13, "Permission denied", str(path))
        return real_unlink(path, *a, **kw)

    def write(self, *a, **kw):
        if fails():
            raise OSError(28, "No space left on device")
        return real_write(self, *a, **kw)
    monkeypatch.setattr(verified_download, "remove_tree_or_link", remove)
    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(subagent_ipc.SubAgentIPC, "_write_json", write)

    def trouble(on):
        faulty[0] = on
        w.memories_down = on and rng.random() < 0.3
        w.docker.down = on and rng.random() < 0.3
        w.docker.keeps = {v for v in w.docker.volumes if on and rng.random() < 0.3}

    gone, kept = set(), {}

    def look(name, answer):
        """After every single step: nothing of anybody else, and nothing of this one unsaid."""
        for other in names:
            if other not in gone:
                assert _still(w, other, scopes[other]) == whole[other], (seed, name, other)
        there = _still(w, name, scopes[name])
        if answer["data"] == "deleted":
            said = {r["what"] for r in answer["left"]}
            assert all(_NAMED.get(t) in said for t in there), (seed, name, there, answer)
        elif there and name in gone:
            assert answer["left"], (seed, name, there)

    for name in rng.sample(names, len(names)):
        fate = rng.choice(["stand", "keep", "delete", "keep then delete"])
        if fate == "stand":
            continue
        trouble(rng.random() < 0.6)
        gone |= {name} if fate == "delete" else set()
        answer = _delete(w, name, data="delete" if fate == "delete" else "keep")
        trouble(False)
        kept[name] = answer.get("kept_id")
        look(name, answer)
        if fate == "keep then delete":
            assert account_end.resume_account_ends() == 0, seed
            trouble(rng.random() < 0.6)
            gone.add(name)
            answer = account_end.delete_kept_data(kept[name])
            trouble(False)
            look(name, answer)
    assert account_end.resume_account_ends() == 0, (seed, account_end.ended_accounts())
    for name in names:
        rest = _still(w, name, scopes[name])
        assert rest <= set(_NAMED) if name in gone else rest == whole[name], (seed, name, rest)
    for entry in account_end.ended_accounts():
        assert account_end.delete_kept_data(entry["id"])["data"] == "deleted"
    for name in names:
        if name not in gone and w.row(name) is not None:
            _delete(w, name)
    left = {n: _still(w, n, scopes[n]) for n in names}
    assert not any(left.values()) and not account_end.ended_accounts(), (seed, left)
    monkeypatch.setattr(verified_download, "remove_tree_or_link", real)
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(subagent_ipc.SubAgentIPC, "_write_json", real_write)


def test_random_histories_of_names_that_look_alike(house, monkeypatch):
    """Keep and delete in any order, with failures at every step and another try afterwards: no
    byte of an account that stands or is kept is gone, and nothing of a deleted one stays unsaid.
    MUTATIONS: let `candidates` take a folder of another recorded end; forget the ids; remove a
    copy of a chat two accounts have - red."""
    _needs_both_spellings(house.app_users)
    first = int(os.environ.get("VAF_FUZZ_SEED", "0"))
    for seed in range(first, first + int(os.environ.get("VAF_FUZZ_ROUNDS", "6"))):
        _alike_round(house, monkeypatch, seed)


@pytest.mark.parametrize("first, second", [("Alice", "alice"), ("alice", "Alice")])
def test_a_kept_folder_is_not_the_look_alikes(house, first, second):
    """MUTATION: ask in `_Folders.owner_of` for the folded name alone - red."""
    _needs_both_spellings(house.app_users)
    for name in (first, second):
        house.add(name)
        _by_name(house, name, "", house.app_users.parent)
    kept = _delete(house, first, data="keep")
    assert kept["left"] == []
    assert _delete(house, second)["data"] == "deleted"
    (folder,) = [p for p in house.app_users.iterdir() if p.name.casefold().startswith("alice")]
    assert (folder / "note.md").read_text("utf-8") == _mark(first)
    assert account_end.delete_kept_data(kept["kept_id"]) == {"data": "deleted", "left": []}
    assert not folder.exists()


@pytest.mark.parametrize("first, second", [("Alice", "alice"), ("alice", "Alice")])
def test_a_kept_folder_that_could_not_be_moved_yet(house, monkeypatch, first, second):
    """Its account is gone and its name is only in the record: the look-alike's deletion leaves it.
    MUTATION: let `_Claims.named` answer nobody - red."""
    _needs_both_spellings(house.app_users)
    for name in (first, second):
        house.add(name)
        _by_name(house, name, "", house.app_users.parent)
    real = account_end._move_folder
    monkeypatch.setattr(account_end, "_move_folder",
                        lambda *_a: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
    assert _delete(house, first, data="keep")["left"]
    monkeypatch.setattr(account_end, "_move_folder", real)
    _delete(house, second)

    def notes():
        return [p.read_text("utf-8") for p in house.app_users.rglob("note.md")]
    assert notes() == [_mark(first)] and account_end.resume_account_ends() == 0
    assert notes() == [_mark(first)]


def test_a_folder_that_became_its_own_during_the_removal(house, monkeypatch):
    """"al.ice" reads one file in the folder of "alice". While its data goes, her account ends, and
    that file is written into its entry: this try did not look at it, so it is not the last.
    MUTATION: leave out what `came` in `_delete_data` - red."""
    for name in ("al.ice", "alice"):
        house.add(name)
    (house.app_users / "alice").mkdir(parents=True)
    (house.app_users / "alice" / "front_office.json").write_text('{"both": 1}', "utf-8")
    kept = _delete(house, "al.ice", data="keep")["kept_id"]
    real, ended = account_data._memories, []

    def meanwhile(work):
        if not ended:
            ended.append(_delete(house, "alice", data="keep")["kept_id"])
        real(work)
    monkeypatch.setattr(account_data, "_memories", meanwhile)
    report = account_end.delete_kept_data(kept)
    assert ended and report["data"] == "partly_deleted"
    assert "it was found only now" in [r["why"] for r in report["left"]]
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert account_end.delete_kept_data(ended[0])["data"] == "deleted"
    assert not list(house.app_users.rglob("front_office.json"))


@pytest.mark.parametrize("first, second", [("Alice", "alice"), ("alice", "Alice")])
def test_a_kept_folder_moved_right_before_a_stop(house, monkeypatch, first, second):
    """It has its new name and is in nobody's record; the look-alike's deletion comes first then.
    MUTATION: do not ask `_Claims` in `_adopt_moved` - red."""
    _needs_both_spellings(house.app_users)
    for name in (first, second):
        house.add(name)
        _by_name(house, name, "", house.app_users.parent)
    real = account_end._move_folder

    def stop(*args):
        real(*args)
        raise Crash()
    monkeypatch.setattr(account_end, "_move_folder", stop)
    with pytest.raises(Crash):
        _delete(house, first, data="keep")
    monkeypatch.setattr(account_end, "_move_folder", real)
    account_end._begun.clear()
    _delete(house, second)
    assert account_end.resume_account_ends() == 0
    assert [p.read_text("utf-8") for p in house.app_users.rglob("note.md")] == [_mark(first)]
    (kept,) = account_end.ended_accounts()
    assert kept["name"] == first and kept["folders"]


@pytest.mark.parametrize("fate", ["delete", "keep"])
def test_the_one_file_two_names_share(house, fate):
    """"al.ice" reads the Front Office file in the folder of "alice". Its data is kept, and that
    file with it when alice goes; the rest of her folder is not al.ice's.
    MUTATION: answer nobody in `_Claims.of_file` - red."""
    for name in ("al.ice", "alice"):
        house.add(name)
    _by_name(house, "alice", "", house.app_users.parent)
    (house.app_users / "alice" / "front_office.json").write_text('{"both": 1}', "utf-8")
    kept = _delete(house, "al.ice", data="keep")["kept_id"]
    other = _delete(house, "alice", data=fate)
    assert [p.read_text("utf-8") for p in house.app_users.rglob("front_office.json")] == [
        '{"both": 1}']
    assert bool(_traces(house, _mark("alice"))) == (fate == "keep")
    if fate == "keep":
        assert account_end.delete_kept_data(other["kept_id"])["data"] == "deleted"
        assert list(house.app_users.rglob("front_office.json"))
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert not list(house.app_users.rglob("front_office.json"))


@posix_only
@pytest.mark.parametrize("bob_first", [True, False])
def test_a_folder_two_ended_accounts_used(house, bob_first):
    """bob's folder is a link to alice's. Both ended, one kept: the folder stays for that one and
    goes with it. MUTATIONS: drop `whole` or the look at the other records in `_named_folders` - red."""
    house.add("alice")
    _by_name(house, "alice", "", house.app_users.parent)
    (house.app_users / "bob").symlink_to("alice", target_is_directory=True)
    (house.app_users / "alice" / "bobs.md").write_text(_mark("bob"), "utf-8")
    order = ("bob", "alice") if bob_first else ("alice", "bob")
    ends = {}
    for name in order:
        ends[name] = _delete(house, name, data="keep" if name == "bob" else "delete")
    assert _traces(house, _mark("bob")), "kept data is gone"
    assert ends["alice"]["data"] == "deleted" and ends["alice"]["left"]
    assert account_end.delete_kept_data(ends["bob"]["kept_id"])["data"] == "deleted"
    assert _traces(house, _mark("bob"), _mark("alice")) == set()


@posix_only
def test_a_folder_that_stood_and_cannot_be_moved_later(house, monkeypatch):
    """bob's link kept alice's folder in place; the link is gone when her data is deleted, and the
    move fails once. The next try looks at it again.
    MUTATION: leave `name_freed` as it is in `_finish` - red."""
    house.add("alice")
    _by_name(house, "alice", "", house.app_users.parent)
    link = house.app_users / "bob"
    link.symlink_to("alice", target_is_directory=True)
    kept = _delete(house, "alice", data="keep")["kept_id"]
    link.unlink()
    assert _traces(house, _mark("alice"))
    real = account_end._move_folder
    monkeypatch.setattr(account_end, "_move_folder",
                        lambda *_a: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
    assert account_end.delete_kept_data(kept)["data"] == "partly_deleted"
    monkeypatch.setattr(account_end, "_move_folder", real)
    assert account_end.delete_kept_data(kept) == {"data": "deleted", "left": []}
    assert _traces(house, _mark("alice")) == set()


def _late_chat(w, by):
    """A chat of "Alice" that is still in use after her account ended: one without an owner stays
    while "alice" stands, one with hers was written back by a turn that ran."""
    w.add("alice")
    scope = w.add("Alice")
    if by == "name":
        _save_chat("telegram_77", "", "Alice", _mark("Alice"))
    kept = _delete(w, "Alice", data="keep")["kept_id"]
    if by == "owner":
        _save_chat("telegram_77", scope, "Alice", _mark("Alice"))
    return kept


@pytest.mark.parametrize("by", ["name", "owner"])
def test_the_working_memory_goes_to_the_end_its_chat_goes_to(house, by):
    """The end of "alice" moves that chat to Alice's, whose data is kept, and the chat's memory with
    it. MUTATIONS: write the names into the entry that is running; look for the owner's end by the
    name alone - red."""
    kept = _late_chat(house, by)
    _delete(house, "alice")
    memories = (house.vaf / "main").rglob("notes.md")
    assert [p.read_text("utf-8") for p in memories] == [_mark("Alice")]
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert _traces(house, "-to-Alice-") == set()


def test_a_working_memory_that_became_its_own_during_the_removal(house, monkeypatch):
    """The same, while Alice's data is being deleted.
    MUTATION: leave out the memories that came in `_delete_data` - red."""
    kept = _late_chat(house, "name")
    real, ended = account_data._memories, []

    def meanwhile(work):
        if not ended:
            ended.append(_delete(house, "alice", data="keep"))
        real(work)
    monkeypatch.setattr(account_data, "_memories", meanwhile)
    report = account_end.delete_kept_data(kept)
    assert ended and report["data"] == "partly_deleted"
    assert "it was found only now" in [r["why"] for r in report["left"]]
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert _traces(house, "-to-Alice-") == set()


def _removal_lock(w):
    """The lock on the removal as another process takes it."""
    from vaf.core.secure_store import machine_lock
    return machine_lock(w.data / "ended_accounts.json.removing.lock", timeout=0.2)


def test_two_processes_do_not_remove_at_the_same_time(house, monkeypatch):
    """Another process removes something: this one leaves everything as it is, says so, and its entry
    stays for the next try. MUTATION: do not ask whether the lock is held - red."""
    house.add("alice")
    _everything(house, "alice", "4917000001")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    before = _traces(house, _mark("alice"))
    monkeypatch.setattr(account_end, "_LOCK_SECONDS", 0.2)
    with _removal_lock(house) as held:
        assert held
        report = account_end.delete_kept_data(kept)
        assert account_end.resume_account_ends() == 1
    assert report["data"] == "partly_deleted"
    assert [r["why"] for r in report["left"]] == [
        "another deletion is running right now, or its lock file cannot be used"]
    assert before and _traces(house, _mark("alice")) == before
    assert account_end.delete_kept_data(kept) == {"data": "deleted", "left": []}
    assert _traces(house, _mark("alice")) == set()


def test_the_lock_covers_the_removal_and_its_record(house, monkeypatch):
    """From the look at the record to its last write. MUTATIONS: hold it only for the removal of
    the data; release it before the record is written - red."""
    house.add("alice")
    kept = _delete(house, "alice", data="keep")["kept_id"]
    seen = {}

    def watched(name, real):
        def call(*args, **kwargs):
            if account_end._removing.locked():
                with _removal_lock(house) as free:
                    seen.setdefault(name, []).append(free)
            return real(*args, **kwargs)
        return call
    for name in ("_load", "_save"):
        monkeypatch.setattr(account_end, name, watched(name, getattr(account_end, name)))
    monkeypatch.setattr(account_data, "_memories", watched("removal", account_data._memories))
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert set(seen) == {"_load", "_save", "removal"} and not any(sum(seen.values(), []))


def test_a_second_file_of_one_chat_id(house):
    """An id can have a plain file and an older compressed one, each of another ended account. The
    memory lies beside the plain one, so it is that account's and is recorded once.
    MUTATION: do not note in `found_memories` what is recorded already - red."""
    import gzip
    kept = _late_chat(house, "name")
    old = house.vaf / "sessions" / "telegram_77.json.gz"
    with gzip.open(old, "wt", encoding="utf-8") as f:
        json.dump({"id": "telegram_77", "messages": [{"role": "user", "content": _mark("alice")}],
                   "metadata": {"user_scope_id": house.scope("alice"), "username": "alice"}}, f)
    _delete(house, "alice")
    assert not old.exists()
    memories = (house.vaf / "main").rglob("notes.md")
    assert [p.read_text("utf-8") for p in memories] == [_mark("Alice")]
    assert account_end.delete_kept_data(kept)["data"] == "deleted"
    assert _traces(house, "-to-Alice-") == set()


# ── fuzz ──────────────────────────────────────────────────────────────────────

def _fuzz_round(w, seed):
    """Some accounts, each ended in one way or another in a random order. The oracle: who chose
    the deletion has no trace left, and everybody else keeps every trace. Rooms two of them share
    are left out of the traces and asked on their own."""
    rng = random.Random(seed)
    names = [f"p{seed}x{i}" for i in range(rng.randint(2, 4))]
    scopes = {}
    for i, name in enumerate(names):
        w.add(name)
        scopes[name] = _everything(w, name, f"49{seed:04d}{i}")
    pairs = [(rng.sample(names, 2)) for _ in range(rng.randint(0, 3))]
    rooms = [(set(p), _shared_room(scopes[p[0]], scopes[p[1]])) for p in pairs]
    needles = {n: (_mark(n), f"cedar-{n}") for n in names}
    fate = {n: rng.choice(["stand", "keep", "delete", "keep then delete"]) for n in names}
    kept = {}
    for name in rng.sample(names, len(names)):
        if fate[name] != "stand":
            answer = _delete(w, name, data="delete" if fate[name] == "delete" else "keep")
            kept[name] = answer.get("kept_id")
            assert answer["left"] == [], (seed, answer)
    before = {n: _traces(w, *needles[n]) for n in names}
    for name in names:
        if fate[name] == "keep then delete":
            assert account_end.delete_kept_data(kept[name])["data"] == "deleted", seed
    gone = {n for n in names if fate[n].endswith("delete")}
    for name in names:
        assert _traces(w, *needles[name]) == (set() if name in gone else before[name]), (seed, name)
        assert (scopes[name] in w.memories) == (name not in gone), (seed, name)
    for people, room in rooms:
        there = room.store.root.exists() and (room.store.root / "room.json").exists()
        assert there == bool(people - gone), (seed, people, gone)
    for name in names:
        if fate[name] == "keep":
            account_end.delete_kept_data(kept[name])
        elif fate[name] == "stand":
            _delete(w, name)
    return len(names)


def test_fuzz_only_the_chosen_accounts_lose_their_data(house):
    """MUTATION: any of the ones above that take somebody else's entry."""
    for seed in range(int(os.environ.get("VAF_FUZZ_ROUNDS", "3"))):
        _fuzz_round(house, seed)
