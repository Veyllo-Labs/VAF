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
import subprocess
import sys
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
    """Containers and volumes by name. `down`: the daemon does not answer."""

    def __init__(self):
        self.containers, self.volumes, self.down, self.missing = {}, set(), False, False
        self.keeps = set()                      # volumes it refuses to remove

    def __call__(self, args, timeout=60, **_kw):
        if self.missing:
            raise FileNotFoundError("docker")
        if self.down:
            return self._answer(1, err="Cannot connect to the Docker daemon")
        verb, name = args[0], args[-1]
        if verb == "ps":
            wanted = next((a.split("owner=")[1] for a in args if "owner=" in a), None)
            return self._answer(0, "\n".join(
                "\t".join((n, "running", c["id"], c["owner"], "project", "none"))
                for n, c in self.containers.items() if c.get("owner") and c["owner"] == wanted))
        if verb == "inspect":
            return self._answer(0, "running") if args[1] in self.containers \
                else self._answer(1, err="Error: No such object")
        if verb == "rm":
            self.containers.pop(name, None)
            return self._answer(0)
        if args[:2] == ["volume", "rm"]:
            if name not in self.keeps:
                self.volumes.discard(name)
            return self._answer(0)
        if args[:2] == ["volume", "inspect"]:
            return self._answer(0, "[]") if name in self.volumes \
                else self._answer(1, err="Error: no such volume")
        return self._answer(0)

    @staticmethod
    def _answer(code, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)


@pytest.fixture
def house(world, monkeypatch, tmp_path):                                        # noqa: F811
    """`world` with everything a deletion for good reaches beyond files."""
    for name, root in data_stores.roots().items():
        assert str(root).startswith(str(tmp_path)), f"{name} lies outside the scratch folder"
    monkeypatch.setattr(subagent_ipc, "_ipc_instance", None)
    from vaf.core import browser_pool, environments, main_persistence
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


def _queue(w, name, scope, root):
    ipc = subagent_ipc.get_ipc()
    task = ipc.create_task("librarian_agent", _mark(name), session_id=f"cedar-{name}")
    ipc.store_task_payload(task, _mark(name))
    ordered = ipc.create_task("librarian_agent", _mark(name))
    ipc.mark_automation([ordered], {"id": "a1", "name": "x", "user_scope_id": scope})
    paused = ipc._read_json(ipc.paused_workflows_file)
    ipc._write_json(ipc.paused_workflows_file, paused + [{
        "workflow_id": f"w-{name}", "user_scope_id": scope, "outputs": {"1": _mark(name)}}])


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


def _delete(w, name, data="delete"):
    from vaf.api import user_routes
    dana = w.row("dana")
    answer = asyncio.run(user_routes.delete_user(str(w.row(name).id), data=data, admin={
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
    report = asyncio.run(user_admin.delete_kept_data(answer["kept_id"], by="dana"))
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
    """MUTATION: treat a missing docker client like a silent daemon - red."""
    house.add("alice")
    house.docker.missing = True
    assert _delete(house, "alice")["data"] == "deleted"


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


def test_the_same_eight_digits(house):
    """Two scopes can begin alike, and the project folder is named after the beginning.
    MUTATION: leave out the comparison in `_projects` - red."""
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
    assert answer["data"] == "partly_deleted" and work.exists()
    assert [r["what"] for r in answer["left"]] == ["the project folder"]


def test_a_chat_nobody_can_read_is_named(house):
    """MUTATION: skip it silently - red."""
    house.add("alice")
    (house.vaf / "sessions").mkdir(exist_ok=True)
    (house.vaf / "sessions" / "torn.json").write_text("{torn", "utf-8")
    answer = _delete(house, "alice")
    assert answer["data"] == "partly_deleted" and answer["left"][0]["what"] == "the chats"
    assert (house.vaf / "sessions" / "torn.json").exists()


@posix_only
def test_a_link_is_removed_itself(house, tmp_path):
    """MUTATION: remove what a link leads to - red."""
    house.add("alice")
    scope = house.scope("alice")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_text("not VAF's", "utf-8")
    for place in (house.data / "scopes" / scope,
                  Platform.documents_dir() / "VAF_Projects" / scope[:8]):
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(outside, target_is_directory=True)
    assert _delete(house, "alice")["data"] == "deleted"
    assert (outside / "f").read_text("utf-8") == "not VAF's"
    assert not (house.data / "scopes" / scope).is_symlink()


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
        asyncio.run(user_admin.delete_kept_data(entry["id"]))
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
    asyncio.run(user_admin.delete_kept_data(entry["id"]))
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
    for method, path, kw in (("GET", "ended", {}), ("DELETE", f"ended/{kept}", {}),
                             ("POST", "ended/retry", {}),
                             ("POST", "ended/forget-connection", {"json": body})):
        assert call(method, path, who="bob", **kw).status_code == 403, path
    listed = call("GET", "ended")
    assert scope not in listed.text and ".ended-" not in listed.text
    (row,) = listed.json()["accounts"]
    assert {**row, "at": ""} == {"id": kept, "name": "alice", "at": "", "state": "kept", "left": [],
                                 "can_be_deleted": True, "name_only": False}
    assert row["at"].endswith("Z") and "T" in row["at"]
    assert call("POST", "ended/retry").json()["unfinished"] == 0 and _traces(house, _mark("alice"))
    assert call("DELETE", "ended/nobody").status_code == 404
    assert call("DELETE", f"ended/{kept}").json() == {"data": "deleted", "left": []}
    assert call("GET", "ended").json() == {"accounts": []}
    assert call("DELETE", f"ended/{kept}").json()["code"] == "not_there"


@pytest.mark.parametrize("who, code", [("dana", "own_account"), ("bob", 403)])
def test_nobody_deletes_the_last_admin_or_their_own_account(house, call, who, code):
    """MUTATION: drop the guard in `user_admin.delete_account` - red."""
    answer = call("DELETE", f"{house.row('dana').id}?data=delete", who=who)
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


@pytest.mark.parametrize("data", ["keep", "delete"])
def test_what_another_account_uses_too_is_marked(house, data):
    """No other try changes it, so the page offers none. MUTATION: drop either ``shared`` of
    `_left_rows` - red."""
    house.add("Alice")
    house.add("alice")                          # from before names were compared folded
    (house.app_users / "Alice").mkdir(parents=True)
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
    """Memory switched off and the database out of reach is an application that has none.
    MUTATION: ignore the refused connection always - red."""
    house.memories_down = True
    end = account_end.begin_account_end(str(uuid.uuid4()), "zoe", True)
    assert end.finish([("bob", house.scope("bob"))])["data"] == "partly_deleted"
    _edit_config(lambda c: c.update(memory_enabled=False))
    assert account_end.resume_account_ends() == 0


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
