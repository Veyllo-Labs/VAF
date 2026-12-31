# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The one folder several accounts share, and the invariant it has to pass.

A room's shared folder lives in the tree of the account that opened it. For every
other member that path looks exactly like somebody else's data - which it is, and
which is why the file jail's hard cross-account invariant denies it before any
allow-list is consulted. Admitting the members of a shared room is therefore a
clause INSIDE that invariant, not a root beside it.

What is pinned here: the exception reaches exactly the rooms an account was admitted
to, it does not widen anything else by a single path, and an account that is in no
shared room is affected in no way at all.
"""
from pathlib import Path

import pytest

import vaf.core.a2a.store as store_mod
import vaf.tools.filesystem as fs
from vaf.core.a2a.room import Room, derive_peer_id, participant_key


@pytest.fixture()
def rooms(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "rooms_root",
                        lambda base=None: Path(base) if base else tmp_path)
    fs._shared_room_roots_cache.clear()
    yield tmp_path
    fs._shared_room_roots_cache.clear()


# Real scope shapes, because the hard invariant only fires on a path segment that
# looks like one: `uid8` is the first eight characters of the account id with the
# dashes stripped, and a made-up name like "tenant-a" never produces eight hex
# digits - so a synthetic id would walk past the very rule under test.
OWNER = "aaaaaaaa-1111-4222-8333-444444444444"
GUEST = "bbbbbbbb-1111-4222-8333-444444444444"
OUTSIDER = "cccccccc-1111-4222-8333-444444444444"


def _shared_room(base, owner=OWNER, guest=GUEST, room_id="room-shared"):
    room = Room.create(kind="round", owner_scope=owner, base=base, room_id=room_id,
                       multi_scope=True, tenants=[guest])
    room.join(display="Nobel", scope_id=owner,
              peer_id=derive_peer_id(participant_key("agent", owner), room_id))
    room.join(display="Iris", scope_id=guest,
              peer_id=derive_peer_id(participant_key("agent", guest), room_id))
    return room


def test_a_member_of_a_shared_room_reaches_its_folder(rooms, monkeypatch, tmp_path):
    """MUTATION: add the folder to allowed_roots and stop there.

    The hard invariant returns BEFORE the allow-list is read, so a root alone changes
    nothing: the folder sits under `VAF_Projects/<the owner's uid8>/`, and to any other
    account that is the shape of somebody else's data. The exception has to be inside
    the invariant, and this is the test that tells the two apart.
    """
    room = _shared_room(rooms)
    folder = room.workspace_dir(create=True)
    assert folder is not None

    jail = fs.compute_user_jail(GUEST, None, mode="write")
    assert jail["is_admin"] is False
    assert folder in jail["shared_roots"], "the room the account was admitted to"
    assert folder in jail["allowed_roots"], "and it has to pass the positive list too"

    token = fs.set_librarian_scope(jail)
    try:
        assert fs._librarian_jail_ok(folder / "notes.md") is True
        # Everything else in the owner's tree stays exactly as closed as before.
        assert fs._librarian_jail_ok(folder.parent / "some-other-room" / "x.md") is False
        assert fs._librarian_jail_ok(folder.parent.parent / "ffffffff" / "x.md") is False
    finally:
        fs.reset_librarian_scope(token)


def test_an_account_in_no_shared_room_gains_nothing(rooms):
    """MUTATION: hand out every room's folder, or every folder of a room on disk.

    A room that belongs to one account keeps its folder inside that account's own tree,
    where the ordinary jail already reaches it - there is nothing to grant. An account
    that was never admitted anywhere must come out of this exactly as it went in.
    """
    private = Room.create(kind="round", owner_scope=OWNER, base=rooms,
                          room_id="room-private")
    # The owner is really IN it - a room nobody joined would come out empty whatever
    # the rule says, and prove nothing.
    private.join(display="Nobel", scope_id=OWNER,
                 peer_id=derive_peer_id(participant_key("agent", OWNER), "room-private"))
    _shared_room(rooms, room_id="room-shared-2")

    outsider = fs.compute_user_jail(OUTSIDER, None, mode="write")
    assert outsider["shared_roots"] == [], "an account nobody admitted was let in"

    owner = fs.compute_user_jail(OWNER, None, mode="write")
    assert [r for r in owner["shared_roots"] if "room-private" in str(r)] == [], (
        "a room with one account needs no exception at all")
    assert any("room-shared-2" in str(r) for r in owner["shared_roots"]), (
        "the shared room it opened is still shared")


def test_the_lookup_is_not_repeated_on_every_tool_call(rooms, monkeypatch):
    """MUTATION: drop the cache.

    Answering this means opening every room on the machine and decrypting each
    manifest, and it is asked once per tool call. The window is short and deliberate:
    an account removed from a shared room keeps the folder for at most that long, which
    is stated rather than hidden.
    """
    _shared_room(rooms)
    calls = []
    real = fs._shared_room_roots.__wrapped__ if hasattr(fs._shared_room_roots, "__wrapped__") else None
    assert real is None, "the cache is hand-rolled on purpose; see the TTL constant"

    import vaf.core.a2a.room as room_mod
    original = room_mod.joined_rooms

    def counting(key, base=None):
        calls.append(key)
        return original(key, base=base)

    monkeypatch.setattr(room_mod, "joined_rooms", counting)
    fs._shared_room_roots_cache.clear()
    for _ in range(5):
        fs.compute_user_jail(GUEST, None, mode="write")
    assert len(calls) == 2, (
        f"expected one scan per lane, cached after that; got {len(calls)}")


def test_the_download_lane_lets_a_member_fetch_what_it_put_there():
    """MUTATION: leave /api/file keying on the account prefix alone.

    Then a member of a shared room can WRITE a file into the folder with its own
    tools and be refused when it clicks the link to it - the two halves of the same
    permission answered by two different rules. The file lane keeps its fail-closed
    shape; the exception is the same one the tools got, taken from the same function
    so the two cannot drift.
    """
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1] / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    # The file routes ask the tools' own rule (vaf.jail_allows), which carries the room
    # exception; behaviour pinned in test_file_read_routes_ownership and
    # test_file_routes_account_jail.
    assert "if not _may_have_file(target, request, mode):" in src
    block = src.split("def _may_have_file(", 1)[1].split("\ndef ", 1)[0]
    assert "jail_allows(" in block, (
        "the download lane no longer asks the tools' rule, the one that knows the rooms")
    assert "_shared_room_roots" not in src, (
        "a second copy of the room exception is back in the web server; it drifted before")


STAYS = ("Source Error: this is the shared folder of a room and stays where its members find it. "
         "Move the files and folders in it instead.")


@pytest.fixture()
def home(rooms, monkeypatch):
    """A home folder of this one test."""
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(rooms / "home"))
    (rooms / "home" / "Documents").mkdir(parents=True)
    return rooms / "home"


def _move(src, dst, scope=OWNER, role="user"):
    return fs.MoveFileTool().run(src=str(src), dst=str(dst), user_scope_id=scope, user_role=role)


@pytest.mark.parametrize("who", ["opener", "member", "administrator"])
def test_a_rooms_folder_stays_and_its_content_moves(rooms, home, who):
    """MUTATION, one each - red: the question in `MoveFileTool.run` left out, or asked only for an
    account that did not open the room; every folder of a room refused, also what lies in it."""
    folder = _shared_room(rooms).workspace_dir(create=True)
    (folder / "plans").mkdir()
    (folder / "plans" / "a.txt").write_bytes(b"mine")
    scope, role = {"opener": (OWNER, "user"), "member": (GUEST, "user"),
                   "administrator": (OUTSIDER, "admin")}[who]
    away = home / "Documents" / "VAF_Projects" / scope[:8] / "away"
    away.parent.mkdir(parents=True, exist_ok=True)
    for dst in (away, folder / "plans", folder.with_name("renamed")):
        said = _move(folder, dst, scope, role)
        # Another member may not write beside the folder, and is told that first.
        assert said == STAYS or who == "member" and said.startswith("Dest Error: "), said
        assert (folder / "plans" / "a.txt").read_bytes() == b"mine"
    assert _move(folder, away, scope, role) == STAYS

    assert _move(folder / "plans" / "a.txt", folder / "b.txt", scope, role).startswith("Moved ")
    assert _move(folder / "plans", folder / "ideas", scope, role).startswith("Moved ")
    assert _move(folder / "ideas", away, scope, role).startswith("Moved ")
    assert (folder / "b.txt").read_bytes() == b"mine" and away.is_dir()


def test_only_the_folder_of_a_room_that_is_here_stays(rooms, home, monkeypatch):
    """MUTATION, one each - red: the name alone decides; the name as given and not as the disk has it; the names compared with their case; a
    link counted as the folder; a room that cannot be read counted as none."""
    import vaf.core.a2a.room as room_mod
    room = _shared_room(rooms)
    folder = room.workspace_dir(create=True)
    ordinary = folder.parent / "chat1" / room.room_id
    ordinary.mkdir(parents=True)
    way, note = folder.parent / "way", folder.parent / "note"
    note.write_bytes(b"x")
    assert room_mod.is_room_folder(folder) is True
    for path in (ordinary, folder.parent, folder.parent.parent, note, folder / "gone"):
        assert room_mod.is_room_folder(path) is False, path
    try:
        way.symlink_to(folder, target_is_directory=True)
        (ordinary.parent / "x").mkdir()
        (ordinary.parent / "x" / room.room_id).symlink_to(folder, target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    else:
        assert room_mod.is_room_folder(ordinary.parent / "x" / room.room_id) is False

    # A disk that ignores case finds the same folder under both spellings.
    other_case = folder.parent / room.room_id.upper()
    other_case.mkdir(exist_ok=True)
    with monkeypatch.context() as mp:
        mp.setattr(room_mod.os.path, "samefile", lambda a, b: True)
        assert room_mod.is_room_folder(other_case) is True

    # A short name is the folder the disk calls something else. NTFS gives the room's folder
    # this one by itself.
    from vaf.core import path_jail
    short = folder.parent / "ROOM-S~1"
    short.mkdir(exist_ok=True)
    with monkeypatch.context() as mp:
        mp.setattr(path_jail, "real_folder", lambda path: str(folder))
        mp.setattr(room_mod.os.path, "samefile", lambda a, b: True)
        assert room_mod.is_room_folder(short) is True

    opened = []
    real = Room.open.__func__
    with monkeypatch.context() as mp:
        mp.setattr(Room, "open", classmethod(
            lambda cls, *a, **k: (opened.append(a), real(cls, *a, **k))[1]))
        assert room_mod.is_room_folder(folder.parent) is False
    assert opened == [], "an ordinary folder opens no room"

    (rooms / room.room_id / "room.json").write_bytes(b"")
    assert room_mod.is_room_folder(folder) is True
    assert _move(folder, folder.with_name("away")) == STAYS

    def unreadable(_base=None):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(room_mod, "list_rooms", unreadable)
    assert room_mod.is_room_folder(folder.parent / "chat1") is True
    assert room_mod.is_room_folder(note) is False
